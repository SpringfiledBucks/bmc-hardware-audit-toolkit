"""Explicit single targets and deterministic, bounded BMC inventory batches."""
from __future__ import annotations

import csv
import ipaddress
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .audit import CollectionError, Redfish, collect, collect_ipmi

STATES = ("observed", "anomaly", "unknown", "unsupported", "failed")
COLUMNS = ("asset_id", "provider", "target", "timeout", "max_requests")


@dataclass(frozen=True)
class Target:
    asset_id: str
    provider: str
    target: str
    timeout: int
    max_requests: int


def _host(value):
    if not value:
        raise ValueError("需要明确的主机地址")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        if (len(value) > 253 or re.fullmatch(r"[0-9.]+", value) or any(
                not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                for part in value.split("."))):
            raise ValueError("主机名或地址无效")


def check_target(item):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", item.asset_id):
        raise ValueError("资产编号无效")
    if not 1 <= item.timeout <= 120 or not 1 <= item.max_requests <= 10000:
        raise ValueError("timeout 需为 1–120，max_requests 需为 1–10000")
    if item.provider == "redfish":
        try:
            url = urlsplit(item.target)
            if (url.scheme != "https" or "@" in url.netloc or url.port == 0 or url.path not in ("", "/")
                    or url.query or url.fragment or "%" in url.netloc or any(c.isspace() for c in item.target)):
                raise ValueError()
            _host(url.hostname)
        except ValueError:
            raise ValueError("Redfish 需要 HTTPS 主机地址，可指定端口") from None
    elif item.provider == "ipmi":
        _host(item.target)
        if ":" in item.target:
            raise ValueError("IPMI 使用 IPv4 或主机名")
    elif item.provider != "fixture" or not item.target:
        raise ValueError("provider 应为 fixture、redfish 或 ipmi，且 target 不能为空")
    return item


def read_inventory(path, timeout=8, max_requests=200, allow_live=False):
    """Validate every row before the first request. Resolve fixtures beside the CSV."""
    directory = path.resolve().parent
    targets, ids = [], set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        headers = reader.fieldnames or []
        if not set(COLUMNS[:3]) <= set(headers) <= set(COLUMNS) or len(headers) != len(set(headers)):
            raise ValueError("清单需含 asset_id,provider,target，可选 timeout,max_requests")
        for line, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f"清单第 {line} 行列数不符")
            data = {k: v.strip() for k, v in row.items()}
            asset, provider, value = (data[k] for k in COLUMNS[:3])
            if asset.casefold() in ids:
                raise ValueError(f"清单第 {line} 行资产编号重复")
            if provider in {"redfish", "ipmi"} and not allow_live:
                raise ValueError("实机清单需显式指定 --allow-live")
            if provider == "fixture":
                rel = Path(value)
                if rel.anchor or ":" in value or ".." in rel.parts or rel.suffix.lower() != ".json" or "\\" in value:
                    raise ValueError(f"清单第 {line} 行使用清单目录内的相对 JSON 路径，用 / 分隔")
                fixture = (directory / rel).resolve()
                if directory not in fixture.parents:
                    raise ValueError(f"清单第 {line} 行样例路径越界")
                value = str(fixture)
            try:
                target = Target(asset, provider, value, int(data.get("timeout") or timeout),
                                int(data.get("max_requests") or max_requests))
                targets.append(check_target(target))
            except ValueError:
                raise ValueError(f"清单第 {line} 行设备、协议或限额不正确") from None
            ids.add(asset.casefold())
    if not targets:
        raise ValueError("清单为空")
    return targets


def inspect_one(item, profile):
    kwargs = {"profile": profile} if profile is not None else {}
    if item.provider == "ipmi":
        return collect_ipmi(item.target, item.asset_id, item.timeout, **kwargs)
    fixture = None
    if item.provider == "fixture":
        fixture = json.loads(Path(item.target).read_text(encoding="utf-8-sig"))
        if not isinstance(fixture, dict):
            raise ValueError("样例应为 JSON 对象")
    client = Redfish(None if fixture is not None else item.target, fixture, item.timeout, item.max_requests)
    return collect(client, item.asset_id, **kwargs)


def _unavailable(item, reason, state="failed"):
    return [dict(asset_id=item.asset_id, source="bmc-hardware-audit-toolkit",
                 collected_at=datetime.now(timezone.utc).isoformat(), component="service",
                 field="collection", state=state, reason=reason, value=None)]


def _isolated(item, profile):
    try:
        return inspect_one(item, profile) or _unavailable(item, "no_observations", "unknown")
    except CollectionError as exc:
        return _unavailable(item, exc.reason, exc.state)
    except TimeoutError:
        return _unavailable(item, "timeout")
    except (OSError, ValueError):
        return _unavailable(item, "fixture_error" if item.provider == "fixture" else "collection_error")
    except Exception:
        # Do not put raw device responses, command lines or exception text into a batch report.
        return _unavailable(item, "provider_error")


def run_batch(targets, profile=None, workers=4):
    if type(workers) is not int or not 1 <= workers <= 32 or not targets:
        raise ValueError("需要非空清单及 1–32 个并发任务")
    rows, devices = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for item, result in zip(targets, pool.map(lambda t: _isolated(t, profile), targets)):
            rows.extend(result)
            counts = Counter(r["state"] for r in result)
            usable = counts["observed"] + counts["anomaly"]
            if counts["failed"]:
                status = "PARTIAL" if usable else "FAILED"
            elif counts["unsupported"] or counts["unknown"]:
                status = "PARTIAL" if usable else "NO_DATA"
            else:
                status = "OK"
            devices.append(dict(asset_id=item.asset_id, provider=item.provider, status=status,
                                **{state: counts[state] for state in STATES}))
    return rows, devices


def write_summary(folder, devices):
    with (folder / "devices.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["asset_id", "provider", "status", *STATES])
        writer.writeheader()
        writer.writerows(devices)
    summary = {"targets": len(devices), "status_counts": dict(Counter(d["status"] for d in devices)),
               "devices_with_alerts": sum(d["anomaly"] > 0 for d in devices),
               "states": {key: sum(d[key] for d in devices) for key in STATES}}
    (folder / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
