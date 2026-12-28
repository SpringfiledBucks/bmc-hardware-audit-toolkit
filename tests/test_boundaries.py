import json
import subprocess
import sys
from pathlib import Path

import pytest

from bmc_audit_core.audit import CollectionError, Redfish, collect, collect_ipmi, ipmi_read

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "demo/redfish.json").read_text(encoding="utf-8"))


def test_resource_identity_and_no_query():
    rows = collect(Redfish(fixture=FIXTURE), "demo-server-01")
    assert {r["resource_id"] for r in rows if r["component"] == "system"} >= {
        "/redfish/v1/Systems/1", "/redfish/v1/Systems/2"}
    assert all("?" not in r["resource_id"] for r in rows)
    assert any(r["resource_id"] == "/redfish/v1/Chassis/1/Drives/1" for r in rows)


def test_invalid_next_link_and_missing_arrays():
    fixture = dict(FIXTURE)
    fixture["/redfish/v1/Systems"] = {"Members": [], "Members@odata.nextLink": ["invalid"]}
    fixture["/redfish/v1/Chassis/1/ThermalSubsystem/Fans"] = {"Members": None}
    rows = collect(Redfish(fixture=fixture), "demo")
    assert any(r["reason"] == "invalid_next_link" for r in rows)
    assert any(r["component"] == "fan" and r["state"] == "failed" for r in rows)
    assert any(r["component"] == "power" and r["state"] == "observed" for r in rows)


def test_manager_log_services_and_legacy_missing_arrays():
    fixture = {
        "/redfish/v1/": {"Managers": {"@odata.id": "/redfish/v1/Managers"}},
        "/redfish/v1/Managers": {"Members": [{"@odata.id": "/redfish/v1/Managers/1"}]},
        "/redfish/v1/Managers/1": {"LogServices": {"@odata.id": "/redfish/v1/Logs"}},
        "/redfish/v1/Logs": {"Members": [{"@odata.id": "/redfish/v1/Log/1"}]},
        "/redfish/v1/Log/1": {"Entries": {"@odata.id": "/redfish/v1/Entries"}},
        "/redfish/v1/Entries": {"Members": [{"@odata.id": "/redfish/v1/Entry/1"}]},
        "/redfish/v1/Entry/1": {"Severity": "Critical", "Message": "sensitive"},
    }
    rows = collect(Redfish(fixture=fixture), "demo")
    assert any(r["component"] == "event" and r["state"] == "anomaly" for r in rows)
    assert "sensitive" not in json.dumps(rows)


def test_ipmi_sensor_reading_and_timeout(monkeypatch):
    monkeypatch.setenv("BMC_USER", "demo")
    monkeypatch.setenv("BMC_PASSWORD", "secret-test")

    def run(args, **kwargs):
        if args[-2:] == ["fru", "print"]:
            raise subprocess.TimeoutExpired(args, 1)
        if args[-2:] == ["sdr", "elist"]:
            return subprocess.CompletedProcess(args, 0, b"Temp | 01h | ok | 7.1 | 31 degrees C\nFan | 02h | cr | 7.2 | 0 RPM\nUnknown | 03h | na | 7.3 | \n", b"")
        return subprocess.CompletedProcess(args, 0, b"", b"")
    monkeypatch.setattr(subprocess, "run", run)
    rows = collect_ipmi("192.0.2.1", "demo")
    assert any(r["reason"] == "timeout" for r in rows)
    assert any(r["field"] == "reading" and r["value"] == "31 degrees C" for r in rows)
    assert any(r["field"] == "reading" and r["state"] == "anomaly" for r in rows)
    assert any(r["field"] == "reading" and r["state"] == "unknown" for r in rows)
    with pytest.raises(ValueError):
        ipmi_read("host;anything", "fru")


def test_real_target_requires_asset_id():
    result = subprocess.run([sys.executable, "bmc_audit.py", "--redfish", "https://bmc.example"],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 2
    assert "require --asset-id" in result.stderr


def test_proxy_disabled_and_no_redirect():
    client = Redfish("https://bmc.example")
    import urllib.request
    from bmc_audit_core.audit import NoRedirect
    assert any(isinstance(h, NoRedirect) for h in client.opener.handlers)
    proxy = [h for h in client.opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert not proxy
