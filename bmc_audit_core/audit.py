"""Read-only BMC inventory. Network access requires an explicit target."""
from __future__ import annotations

import json
import math
import re
from http.client import HTTPException
import os
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from .profile import PROPERTIES, evaluate, selected


class CollectionError(Exception):
    def __init__(self, state, reason):
        self.state, self.reason = state, reason
        super().__init__(reason)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Redfish:
    def __init__(self, base=None, fixture=None, timeout=8, max_requests=200):
        if not 1 <= timeout <= 120 or not 1 <= max_requests <= 10000:
            raise ValueError("invalid limits")
        self.fixture = fixture
        self.timeout, self.remaining = timeout, max_requests
        self.base = None
        self.opener = None
        if fixture is None:
            parsed = urllib.parse.urlsplit(base or "")
            if (parsed.scheme != "https" or not parsed.hostname or "@" in parsed.netloc
                    or parsed.port == 0 or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                    or any(c.isspace() or c in "\\%" for c in parsed.netloc)):
                raise ValueError("target must be an HTTPS origin")
            self.base = f"https://{parsed.netloc}"
            self.origin = (parsed.scheme, parsed.netloc.lower())
            self.opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    def get(self, path):
        if self.remaining <= 0:
            raise CollectionError("failed", "request_limit")
        self.remaining -= 1
        if not isinstance(path, str) or not path:
            raise CollectionError("failed", "invalid_link")
        try:
            parsed = urllib.parse.urlsplit(path)
        except ValueError:
            raise CollectionError("failed", "invalid_link") from None
        if parsed.scheme or parsed.netloc:
            if self.fixture is not None or (parsed.scheme, parsed.netloc.lower()) != self.origin:
                raise CollectionError("failed", "cross_origin_link")
        if parsed.fragment or not parsed.path.startswith("/redfish/v1/") or ".." in urllib.parse.unquote(parsed.path).split("/"):
            raise CollectionError("failed", "invalid_link")
        if self.fixture is not None:
            data = self.fixture.get(path)
            if data is None:
                raise CollectionError("unsupported", "resource_unavailable")
            if isinstance(data, dict) and "_http_status" in data:
                self.http_error(data["_http_status"])
            if not isinstance(data, dict):
                raise CollectionError("failed", "invalid_json")
            return data
        headers = {"Accept": "application/json"}
        user, password = os.getenv("BMC_USER"), os.getenv("BMC_PASSWORD")
        if user and password:
            import base64
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        try:
            req = urllib.request.Request(urllib.parse.urljoin(self.base, path), headers=headers, method="GET")
            with self.opener.open(req, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise CollectionError("failed", "response_limit")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except urllib.error.HTTPError as exc:
            self.http_error(exc.code)
        except TimeoutError:
            raise CollectionError("failed", "timeout") from None
        except urllib.error.URLError as exc:
            reason = "timeout" if isinstance(exc.reason, TimeoutError) else "transport_or_json_error"
            raise CollectionError("failed", reason) from None
        except (OSError, ValueError, HTTPException, RecursionError):
            raise CollectionError("failed", "transport_or_json_error") from None

    @staticmethod
    def http_error(code):
        if code in (404, 405, 501):
            raise CollectionError("unsupported", "resource_unavailable")
        raise CollectionError("failed", "authentication" if code in (401, 403) else "http_error")

    def members(self, path):
        seen = set()
        while path:
            if not isinstance(path, str):
                raise CollectionError("failed", "invalid_next_link")
            if path in seen:
                raise CollectionError("failed", "pagination_cycle")
            seen.add(path)
            page = self.get(path)
            items = page.get("Members")
            if not isinstance(items, list):
                raise CollectionError("failed", "invalid_collection")
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("@odata.id"), str):
                    yield item["@odata.id"]
                else:
                    yield None  # Report a malformed member and continue with siblings.
            path = page.get("Members@odata.nextLink")
            if path is not None and (not isinstance(path, str) or not path):
                raise CollectionError("failed", "invalid_next_link")


def collect(client, asset_id, timestamp=None, *, profile=None):
    stamp = timestamp or datetime.now(timezone.utc).isoformat()
    rows = []
    current = ["/redfish/v1/"]
    active = [{}]

    def needed(*components):
        return any(selected(profile, c) for c in components)

    def extras(component, obj):
        if profile is None:
            return
        for field, prop in profile.get("fields", {}).get(component, {}).items():
            if not selected(profile, component, field) or prop not in PROPERTIES[component]:
                continue
            value = obj
            for key in prop.split("."):
                value = value.get(key) if isinstance(value, dict) else None
            emit(component, field, value)

    def emit(component, field, value=None, state=None, reason=""):
        if not selected(profile, component, field):
            return
        if isinstance(value, (list, dict)) or isinstance(value, float) and not math.isfinite(value):
            value, state, reason = None, "failed", "invalid_field_type"
        if isinstance(value, str) and not value.strip():
            value = None
        if value is None and state in ("observed", "anomaly"):
            state, reason = "unknown", "missing_value"
        value, state, reason = evaluate(profile, component, field, value, state, reason, active[0])
        if state is None:
            state = "unknown" if value is None else "observed"
            if value is None:
                reason = "missing_value"
        rows.append(dict(asset_id=asset_id, collected_at=stamp, source="bmc-hardware-audit-toolkit",
                         component=component, field=field, value=value, state=state, reason=reason,
                         resource_id=urllib.parse.urlsplit(current[0]).path))

    def failure(component, exc):
        affected = {
            "service": ("system", "sensor", "fan", "power", "disk", "event"),
            "system": ("system", "disk", "event"),
            "chassis": ("sensor", "fan", "power"),
            "manager": ("event",), "log_service": ("event",), "storage": ("disk",),
        }.get(component, (component,)) if profile is not None else (component,)
        for target in affected:
            emit(target, "collection", state=exc.state, reason=exc.reason)

    def health(component, obj):
        status = obj.get("Status")
        value = status.get("Health") if isinstance(status, dict) else None
        if value in ("Warning", "Critical"):
            emit(component, "health", value, "anomaly", "reported_unhealthy")
        else:
            emit(component, "health", value)

    def resource(path, component):
        try:
            return client.get(path)
        except CollectionError as exc:
            failure(component, exc)
            return None

    def collection(path, component, visit):
        if not isinstance(path, str):
            failure(component, CollectionError("unsupported", "link_absent"))
            return
        try:
            for link in client.members(path):
                if not link:
                    failure(component, CollectionError("failed", "invalid_member"))
                    continue
                if client.remaining == 0:
                    raise CollectionError("failed", "request_limit")
                obj = resource(link, component)
                if obj is not None:
                    previous = current[0]
                    current[0] = link
                    previous_obj = active[0]
                    active[0] = obj
                    try:
                        visit(obj)
                    finally:
                        current[0] = previous
                        active[0] = previous_obj
        except CollectionError as exc:
            failure(component, exc)

    def link(obj, key):
        item = obj.get(key)
        return item.get("@odata.id") if isinstance(item, dict) else None

    def sensor(obj):
        extras("sensor", obj)
        name = obj.get("Name") or obj.get("Id") or "sensor"
        emit("sensor", "name", name)
        emit("sensor", "reading", obj.get("Reading"))
        emit("sensor", "units", obj.get("ReadingUnits"))
        health("sensor", obj)

    def fan(obj):
        extras("fan", obj)
        emit("fan", "name", obj.get("Name") or obj.get("Id"))
        speed = obj.get("SpeedPercent")
        reading = speed.get("Reading") if isinstance(speed, dict) else obj.get("Reading")
        emit("fan", "reading", reading)
        health("fan", obj)

    def power(obj):
        extras("power", obj)
        emit("power", "name", obj.get("Name") or obj.get("Id"))
        emit("power", "capacity_watts", obj.get("PowerCapacityWatts"))
        health("power", obj)

    def disk(obj):
        extras("disk", obj)
        emit("disk", "serial_number", obj.get("SerialNumber"))
        emit("disk", "capacity_bytes", obj.get("CapacityBytes"))
        health("disk", obj)

    def event(obj):
        extras("event", obj)
        # Do not export message text, which may contain sensitive information.
        emit("event", "severity", obj.get("Severity"),
             "anomaly" if obj.get("Severity") in ("Warning", "Critical") else None,
             "reported_event" if obj.get("Severity") in ("Warning", "Critical") else "")

    def logs(obj):
        path = link(obj, "Entries")
        if profile is not None and selected(profile, "event", "count") and path:
            # A partial walk is not a reliable count. Prefer the collection total.
            try:
                page = client.get(path)
                count = page.get("Members@odata.count")
                if type(count) is int and count >= 0:
                    emit("event", "count", count)
                elif isinstance(page.get("Members"), list) and "Members@odata.nextLink" not in page:
                    emit("event", "count", len(page["Members"]))
                else:
                    emit("event", "count", state="unknown", reason="missing_total")
            except CollectionError as exc:
                failure("event", exc)
                return
            if profile["checks"]["event"] == ["count"]:
                return
        collection(path, "event", event)

    def storage(obj):
        drives = obj.get("Drives")
        if not isinstance(drives, list):
            emit("disk", "collection", state="unsupported" if drives is None else "failed", reason="invalid_or_missing_list")
            return
        for item in drives:
            if client.remaining == 0:
                raise CollectionError("failed", "request_limit")
            if isinstance(item, dict) and isinstance(item.get("@odata.id"), str):
                drive = resource(item["@odata.id"], "disk")
                if drive is not None:
                    previous = current[0]
                    current[0] = item["@odata.id"]
                    try:
                        previous_obj = active[0]
                        active[0] = drive
                        try:
                            disk(drive)
                        finally:
                            active[0] = previous_obj
                    finally:
                        current[0] = previous
            else:
                emit("disk", "collection", state="failed", reason="invalid_member")

    def thermal(obj):
        collection(link(obj, "Fans"), "fan", fan)

    def entries(obj, key, component, visit):
        items = obj.get(key)
        if not isinstance(items, list):
            emit(component, "collection", state="unsupported" if items is None else "failed", reason="invalid_or_missing_list")
            return
        for index, entry in enumerate(items):
            if isinstance(entry, dict):
                previous = current[0]
                current[0] = urllib.parse.urlsplit(previous).path + f"/{key}/{index}"
                previous_obj = active[0]
                active[0] = entry
                try:
                    visit(entry)
                finally:
                    current[0] = previous
                    active[0] = previous_obj
            else:
                emit(component, "collection", state="failed", reason="invalid_member")

    def chassis(obj):
        if needed("sensor"):
            collection(link(obj, "Sensors"), "sensor", sensor)
        if not needed("fan", "sensor", "power"):
            return
        therm = resource(link(obj, "ThermalSubsystem"), "fan") if needed("fan") and link(obj, "ThermalSubsystem") else None
        if therm is not None:
            thermal(therm)
        elif needed("fan", "sensor") and isinstance(obj.get("Thermal"), dict):
            legacy = resource(link(obj, "Thermal"), "fan")
            if legacy:
                entries(legacy, "Fans", "fan", fan)
                def temperature(entry):
                    active[0] = {**entry, "ReadingUnits": "Cel", "Reading": entry.get("ReadingCelsius")}
                    extras("sensor", active[0])
                    if profile is not None:
                        emit("sensor", "units", "Cel")
                        emit("sensor", "name", entry.get("Name") or entry.get("Id"))
                    emit("sensor", "reading", entry.get("ReadingCelsius"))
                    health("sensor", entry)
                entries(legacy, "Temperatures", "sensor", temperature)
        elif needed("fan"):
            emit("fan", "collection", state="unsupported", reason="link_absent")
        if not needed("power"):
            return
        ps = link(obj, "PowerSubsystem")
        if ps:
            data = resource(ps, "power")
            if data is not None:
                collection(link(data, "PowerSupplies"), "power", power)
        elif link(obj, "Power"):
            legacy = resource(link(obj, "Power"), "power")
            if legacy:
                entries(legacy, "PowerSupplies", "power", power)
        else:
            emit("power", "collection", state="unsupported", reason="link_absent")

    def system(obj):
        extras("system", obj)
        emit("system", "serial_number", obj.get("SerialNumber"))
        emit("system", "model", obj.get("Model"))
        emit("system", "manufacturer", obj.get("Manufacturer"))
        health("system", obj)
        if needed("disk"):
            collection(link(obj, "Storage"), "storage", storage)
        if needed("event"):
            collection(link(obj, "LogServices"), "log_service", logs)

    if profile is not None and "fru" in profile["checks"]:
        emit("fru", "collection", state="unsupported", reason="ipmi_only")
        if len(profile["checks"]) == 1:
            return rows
    root = resource("/redfish/v1/", "service")
    if root is not None:
        if profile is not None and "count" in profile["checks"].get("event", []):
            emit("event", "count", state="unsupported", reason="ipmi_only")
        if needed("system", "disk", "event"):
            collection(link(root, "Systems"), "system", system)
        if needed("sensor", "fan", "power"):
            collection(link(root, "Chassis"), "chassis", chassis)
        if needed("event"):
            collection(link(root, "Managers"), "manager", lambda obj: collection(link(obj, "LogServices"), "log_service", logs))
    return rows


IPMI_COMMANDS = {"fru": ("fru", "print"), "sensors": ("sdr", "elist"), "events": ("sel", "elist")}


def ipmi_read(target, section, timeout=8):
    """Return bounded output to the parser only. Never include command stderr in reports."""
    if (section not in IPMI_COMMANDS or not isinstance(target, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", target)
            or ".." in target or not 1 <= timeout <= 120):
        raise ValueError("invalid IPMI request")
    user, password = os.getenv("BMC_USER"), os.getenv("BMC_PASSWORD")
    if not user or not password:
        raise CollectionError("failed", "credentials_missing")
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "LANG", "LC_ALL") if k in os.environ}
    env["IPMI_PASSWORD"] = password
    try:
        result = subprocess.run(["ipmitool", "-I", "lanplus", "-H", target, "-U", user, "-E",
                                 *IPMI_COMMANDS[section]], capture_output=True, timeout=timeout,
                                env=env, check=False)
    except subprocess.TimeoutExpired:
        raise CollectionError("failed", "timeout") from None
    except OSError:
        raise CollectionError("failed", "tool_unavailable") from None
    if result.returncode:
        raise CollectionError("failed", "ipmi_command_failed")
    if len(result.stdout) > 2_000_000:
        raise CollectionError("failed", "response_limit")
    return result.stdout.decode("utf-8", errors="replace")


def collect_ipmi(target, asset_id, timeout=8, *, profile=None):
    stamp = datetime.now(timezone.utc).isoformat()
    rows = []
    resource_id = ["ipmi"]

    def emit(component, field, value=None, state="observed", reason=""):
        row = dict(asset_id=asset_id, collected_at=stamp, source="bmc-hardware-audit-toolkit",
                   component=component, field=field, value=value, state=state, reason=reason)
        if profile is not None:
            row["resource_id"] = resource_id[0]
        rows.append(row)
    if profile is not None:
        for component in ("system", "fan", "power", "disk"):
            if selected(profile, component):
                emit(component, "collection", state="unsupported", reason="ipmi_component_unavailable")
    for section in IPMI_COMMANDS:
        component = {"fru": "fru", "sensors": "sensor", "events": "event"}[section]
        if not selected(profile, component):
            continue
        if section == "events" and not selected(profile, "event", "count"):
            continue
        resource_id[0] = "ipmi/" + section
        try:
            raw = ipmi_read(target, section, timeout)
            if section == "fru":
                found = False
                blocks = raw.split("FRU Device Description")
                if len(blocks) > 2:
                    builtin = [block for block in blocks[1:] if block.strip().startswith(": Builtin FRU Device (ID 0)")]
                    if len(builtin) != 1:
                        emit("fru", "collection", state="failed", reason="ambiguous_fru")
                        continue
                    raw = builtin[0]
                for line in raw.splitlines():
                    key, sep, value = line.partition(":")
                    field = {"Product Serial": "serial_number", "Product Name": "model",
                             "Product Manufacturer": "manufacturer"}.get(key.strip())
                    if sep and field and value.strip():
                        emit("fru", field, value.strip())
                        found = True
                if not found:
                    emit("fru", "collection", state="unknown", reason="unrecognized_fru")
            elif section == "sensors":
                if not raw.strip():
                    emit("sensor", "collection", state="unknown", reason="no_sensor_data")
                for line in raw.splitlines():
                    parts = [part.strip() for part in line.split("|")]
                    if len(parts) >= 5:
                        sensor_id = parts[1].lower() if re.fullmatch(r"[0-9a-fA-F]{2}h", parts[1]) else "unknown"
                        resource_id[0] = "ipmi/sensors/" + sensor_id
                        reading = parts[4] or None
                        status = parts[2].lower()
                        emit("sensor", "name", parts[0] or None, "observed" if parts[0] else "unknown",
                             "" if parts[0] else "missing_value")
                        alert = status in ("cr", "nr", "nc")
                        if profile is not None:
                            health_value = {"ok": "OK", "cr": "Critical", "nr": "Critical", "nc": "Warning"}.get(status)
                            health_state = "anomaly" if status in ("cr", "nr", "nc") else ("observed" if health_value else "unknown")
                            emit("sensor", "health", health_value, health_state,
                                 "reported_unhealthy" if health_state == "anomaly" else ("" if health_value else "missing_value"))
                            unit_match = re.fullmatch(r"\s*[-+]?(?:\d+(?:\.\d*)?|\.\d+)\s*(.*?)\s*", reading or "")
                            unit = unit_match.group(1) if unit_match else ""
                            unit = {"degrees C": "Cel"}.get(unit, unit)
                            emit("sensor", "units", unit or None, "observed" if unit else "unknown",
                                 "" if unit else "missing_value")
                        if alert and not reading:
                            emit("sensor", "status", status, "anomaly", "reported_unhealthy")
                        if not reading or status in ("na", "ns", "no"):
                            emit("sensor", "reading", state="unknown", reason="missing_value")
                        elif alert:
                            emit("sensor", "reading", reading, "anomaly", "reported_unhealthy")
                        else:
                            emit("sensor", "reading", reading)
                    elif line.strip():
                        emit("sensor", "collection", state="unknown", reason="unrecognized_sensor")
            else:
                lines = [line for line in raw.splitlines() if line.strip()]
                if not lines or raw.strip().lower() == "sel has no entries":
                    emit("event", "count", 0)
                elif all(line.count("|") >= 3 for line in lines):
                    emit("event", "count", len(lines))
                else:
                    emit("event", "count", state="unknown", reason="unrecognized_event_format")
        except CollectionError as exc:
            emit(component if profile is not None else section, "collection", state=exc.state, reason=exc.reason)
    if profile is None:
        return rows
    output = []
    unsupported = []
    if selected(profile, "event") and "severity" in profile["checks"]["event"]:
        unsupported.append(dict(asset_id=asset_id, collected_at=stamp, source="bmc-hardware-audit-toolkit",
                                component="event", field="collection", value=None, state="unsupported",
                                reason="ipmi_severity_unavailable", resource_id="ipmi/events"))
    output.extend(unsupported)
    sensor_name = None
    fru_seen = set()
    for row in rows:
        component, field = row["component"], row["field"]
        if component == "sensor" and field == "name":
            sensor_name = row["value"]
        obj = {"Name": sensor_name} if component == "sensor" else {}
        value = row["value"]
        if component == "sensor" and field == "units":
            obj["ReadingUnits"] = value
        if component == "sensor" and field == "reading" and isinstance(value, str):
            match = re.fullmatch(r"\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(.*?)\s*", value)
            if match:
                value = float(match.group(1))
                if not math.isfinite(value):
                    value = None
                    row = dict(row, state="failed", reason="invalid_field_type")
                obj["ReadingUnits"] = {"degrees C": "Cel", "RPM": "RPM"}.get(match.group(2), match.group(2))
        aliases = []
        if component == "fru" and field in {"serial_number", "model", "manufacturer"}:
            fru_seen.add(field)
            prop = {"serial_number": "Product Serial", "model": "Product Name", "manufacturer": "Product Manufacturer"}[field]
            aliases = [name for name, target in profile.get("fields", {}).get("fru", {}).items()
                       if target == prop and selected(profile, "fru", name)]
        if component == "sensor":
            prop = {"name": "Name", "reading": "Reading", "units": "ReadingUnits", "health": "Status.Health"}.get(field)
            aliases = [name for name, target in profile.get("fields", {}).get("sensor", {}).items()
                       if target == prop and selected(profile, "sensor", name)]
        for target in [field, *aliases]:
            if not selected(profile, component, target):
                continue
            v, state, reason = evaluate(profile, component, target, value, row["state"], row["reason"], obj)
            output.append(dict(row, field=target, value=v, state=state, reason=reason))
    if selected(profile, "fru"):
        failed = any(r["component"] == "fru" and r["field"] == "collection" for r in rows)
        if not failed:
            for field in profile["checks"]["fru"]:
                prop = profile.get("fields", {}).get("fru", {}).get(field)
                standard = {"Product Serial": "serial_number", "Product Name": "model",
                            "Product Manufacturer": "manufacturer"}.get(prop, field)
                if standard not in fru_seen:
                    output.append(dict(asset_id=asset_id, collected_at=stamp, source="bmc-hardware-audit-toolkit",
                                       component="fru", field=field, value=None, state="unknown",
                                       reason="missing_value", resource_id="ipmi/fru"))
    for component in ("sensor", "event"):
        if not selected(profile, component):
            continue
        supported = {"sensor": {"name", "reading", "units", "health"}, "event": {"count"}}[component]
        supported_props = {"sensor": {"Name", "Reading", "ReadingUnits", "Status.Health"}, "event": set()}[component]
        for field in profile["checks"][component]:
            prop = profile.get("fields", {}).get(component, {}).get(field)
            if field in supported or prop in supported_props or component == "event" and field == "severity":
                continue
            output.append(dict(asset_id=asset_id, collected_at=stamp, source="bmc-hardware-audit-toolkit",
                               component=component, field=field, value=None, state="unsupported",
                               reason="ipmi_field_unavailable", resource_id="ipmi/" + component))
    return output
