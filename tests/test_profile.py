import json
from pathlib import Path

import pytest

from bmc_audit_core.audit import Redfish, collect, collect_ipmi
from bmc_audit_core.profile import evaluate, validate_profile

ROOT = Path(__file__).resolve().parents[1]


def config():
    return json.loads((ROOT / "demo/custom.json").read_text(encoding="utf-8-sig"))


def fixture():
    return json.loads((ROOT / "demo/redfish.json").read_text(encoding="utf8"))


def test_custom_fields_alert_and_requests():
    spec = validate_profile(config())
    client = Redfish(fixture=fixture())
    calls = []
    original = client.get

    def get(path):
        calls.append(path)
        return original(path)

    client.get = get
    rows = collect(client, "demo", "2026-01-01T00:00:00Z", profile=spec)
    assert any(r["field"] == "maker" and r["value"] == "Demo Vendor" for r in rows)
    assert any(r["field"] == "reading" and r["state"] == "anomaly"
               and r["value"] == 31 and r["reason"] == "温度超过 30 °C" for r in rows)
    assert not any("Storage" in p or "LogServices" in p or "PowerSubsystem" in p or "ThermalSubsystem" in p for p in calls)
    assert not any(r["field"] == "health" for r in rows)
    assert all(r["state"] in ("observed", "anomaly", "unknown", "failed", "unsupported") for r in rows)


def test_sensor_selector_and_unit_mismatch():
    spec = validate_profile(config())
    spec["rules"][0]["unit"] = "RPM"
    rows = collect(Redfish(fixture=fixture()), "demo", profile=spec)
    assert next(r for r in rows if r["component"] == "sensor" and r["field"] == "reading")["state"] == "observed"
    spec["rules"][0]["unit"] = "Cel"
    spec["rules"][0]["name"] = "Other"
    rows = collect(Redfish(fixture=fixture()), "demo", profile=spec)
    assert next(r for r in rows if r["component"] == "sensor" and r["field"] == "reading")["state"] == "observed"


def test_missing_failure_and_scalar_threshold():
    spec = validate_profile(config())
    data = fixture()
    data["/redfish/v1/Chassis/1/Sensors/1"] = {"Name": "Demo Temperature", "ReadingUnits": "Cel"}
    rows = collect(Redfish(fixture=data), "demo", profile=spec)
    assert any(r["field"] == "reading" and r["state"] == "unknown" and r["value"] is None for r in rows)
    data["/redfish/v1/Chassis/1/Sensors/1"] = {"_http_status": 401}
    rows = collect(Redfish(fixture=data), "demo", profile=spec)
    assert any(r["component"] == "sensor" and r["state"] == "failed" for r in rows)
    assert evaluate(spec, "sensor", "reading", "bad", None, "", {"Name": "Demo Temperature", "ReadingUnits": "Cel"}) == (None, "unknown", "threshold_requires_number")


def test_allowed_equals_range():
    spec = {"version": "1", "checks": {"system": ["model", "health", "serial_number"]},
            "rules": [{"component": "system", "field": "model", "allowed": ["A"], "reason": "unapproved"},
                      {"component": "system", "field": "health", "equals": "Bad", "reason": "bad"},
                      {"component": "system", "field": "serial_number", "min": 3, "max": 5, "reason": "range"}]}
    validate_profile(spec)
    assert evaluate(spec, "system", "model", "B", None, "")[1:] == ("anomaly", "unapproved")
    assert evaluate(spec, "system", "health", "Bad", None, "")[1:] == ("anomaly", "bad")
    assert evaluate(spec, "system", "serial_number", 6, None, "")[1:] == ("anomaly", "range")
    assert evaluate(spec, "system", "serial_number", 5, None, "")[1] is None


@pytest.mark.parametrize("change", [
    {"version": "2"}, {"checks": {"system": ["bogus"]}}, {"checks": {"system": ["model", "model"]}},
    {"fields": {"system": {"maker": "Message"}}}, {"fields": {"system": {"maker": "/redfish/v1/"}}},
    {"rules": [{"component": [], "field": "model", "max": 3, "reason": "x"}]},
    {"rules": [{"component": "sensor", "field": "reading", "max": float("nan"), "reason": "x"}]},
    {"rules": [{"component": "sensor", "field": "reading", "min": 5, "max": 4, "reason": "x"}]},
    {"rules": [{"component": "sensor", "field": "reading", "max": 3}]},
    {"command": "anything"},
])
def test_invalid_profiles(change):
    spec = config()
    spec.update(change)
    with pytest.raises(ValueError):
        validate_profile(spec)


def test_ipmi_skips_sections_and_evaluates(monkeypatch):
    from bmc_audit_core import audit
    calls = []

    def read(target, section, timeout):
        calls.append(section)
        return "Temp | 01h | ok | 7.1 | 31 degrees C\nFan | 02h | ok | 7.2 | 500 RPM"

    monkeypatch.setattr(audit, "ipmi_read", read)
    spec = validate_profile({"version": "1", "checks": {"sensor": ["reading"]},
                             "rules": [{"component": "sensor", "field": "reading", "max": 30,
                                        "unit": "Cel", "name": "Temp", "reason": "hot"}]})
    rows = collect_ipmi("demo.example", "demo", profile=spec)
    assert calls == ["sensors"]
    assert [(r["value"], r["state"]) for r in rows] == [(31.0, "anomaly"), (500.0, "observed")]

def test_protocol_mismatch_and_ipmi_failure(monkeypatch):
    from bmc_audit_core import audit
    spec = validate_profile({"version": "1", "checks": {"system": ["model"], "sensor": ["reading"],
                                                        "fru": ["serial_number"]}})
    monkeypatch.setattr(audit, "ipmi_read", lambda *a: (_ for _ in ()).throw(audit.CollectionError("failed", "timeout")))
    rows = collect_ipmi("demo.example", "demo", profile=spec)
    assert any(r["component"] == "system" and r["state"] == "unsupported" for r in rows)
    assert any(r["component"] == "sensor" and r["reason"] == "timeout" for r in rows)
    rows = collect(Redfish(fixture=fixture()), "demo", profile=spec)
    assert any(r["component"] == "fru" and r["state"] == "unsupported" for r in rows)


def test_empty_critical_event_is_unknown():
    data = fixture()
    data["/redfish/v1/Systems/1/LogServices/1/Entries/1"] = {"Severity": ""}
    spec = validate_profile({"version": "1", "checks": {"event": ["severity"]}})
    rows = collect(Redfish(fixture=data), "demo", profile=spec)
    assert all(r["value"] is not None for r in rows if r["state"] in ("observed", "anomaly"))


def test_ipmi_custom_fru_and_sensor_fields(monkeypatch):
    from bmc_audit_core import audit
    monkeypatch.setattr(audit, "ipmi_read", lambda target, section, timeout:
                        {"fru": "Product Manufacturer : Demo Vendor",
                         "sensors": "Temp | 01h | cr | 7.1 | 31 degrees C"}[section])
    spec = validate_profile({"version": "1", "checks": {"fru": ["maker"], "sensor": ["health", "units"]},
                             "fields": {"fru": {"maker": "Product Manufacturer"}}})
    rows = collect_ipmi("demo.example", "demo", profile=spec)
    assert any(r["field"] == "maker" and r["value"] == "Demo Vendor" for r in rows)
    assert any(r["field"] == "health" and r["state"] == "anomaly" for r in rows)
    assert any(r["field"] == "units" and r["value"] == "Cel" for r in rows)


def test_count_rule_uses_log_total_and_rejects_partial_count():
    data = fixture()
    spec = validate_profile({"version": "1", "checks": {"event": ["count"]},
                             "rules": [{"component": "event", "field": "count", "max": 0,
                                        "reason": "events {value} exceed {max}"}]})
    rows = collect(Redfish(fixture=data), "demo", profile=spec)
    assert any(r["value"] == 1 and r["reason"] == "events 1 exceed 0" for r in rows)
    data["/redfish/v1/Systems/1/LogServices/1/Entries"]["Members@odata.nextLink"] = "/redfish/v1/other"
    rows = collect(Redfish(fixture=data), "demo", profile=spec)
    assert any(r["reason"] == "missing_total" and r["value"] is None for r in rows)
