import json
import subprocess
import sys
from pathlib import Path

import pytest

from bmc_audit_core.audit import CollectionError, Redfish, collect, collect_ipmi, ipmi_read

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "demo/redfish.json").read_text(encoding="utf-8"))


def test_fixture_discovers_pages_and_all_components():
    rows = collect(Redfish(fixture=FIXTURE), "demo-server-01", "2026-01-01T00:00:00+00:00")
    assert {r["component"] for r in rows} >= {"system", "sensor", "fan", "power", "disk", "event"}
    assert any(r["field"] == "serial_number" and r["value"] == "DEMO-SN-001" for r in rows)
    assert any(r["state"] == "anomaly" and r["value"] == "Warning" for r in rows)
    assert any(r["field"] == "serial_number" and r["state"] == "unknown" for r in rows)
    assert all(r["asset_id"] == "demo-server-01" and r["collected_at"] for r in rows)
    assert "Synthetic warning" not in json.dumps(rows)


def test_bad_member_does_not_hide_siblings():
    fixture = dict(FIXTURE)
    fixture["/redfish/v1/Systems/1"] = {"_http_status": 401}
    rows = collect(Redfish(fixture=fixture), "demo")
    assert any(r["state"] == "failed" and r["reason"] == "authentication" for r in rows)
    assert any(r["value"] == "Demo Server B" for r in rows)


def test_pagination_cycle_and_request_limit():
    fixture = dict(FIXTURE)
    fixture["/redfish/v1/Systems?page=2"] = {"Members": [], "Members@odata.nextLink": "/redfish/v1/Systems"}
    assert any(r["reason"] == "pagination_cycle" for r in collect(Redfish(fixture=fixture), "demo"))
    assert any(r["reason"] == "request_limit" for r in collect(Redfish(fixture=FIXTURE, max_requests=2), "demo"))


@pytest.mark.parametrize("path", ["https://other.example/redfish/v1/Systems", "//other.example/redfish/v1/",
                                  "/redfish/v1/../secret", "/redfish/v1/%2e%2e/secret", "/elsewhere"])
def test_reject_links_before_network(path):
    client = Redfish("https://bmc.example")
    with pytest.raises(CollectionError):
        client.get(path)


@pytest.mark.parametrize("origin", ["http://bmc.example", "https://user:pass@bmc.example",
                                    "https://bmc.example/path", "https://bmc.example/?q=1"])
def test_invalid_origins(origin):
    with pytest.raises(ValueError):
        Redfish(origin)


def test_legacy_chassis():
    fixture = {
        "/redfish/v1/": {"Chassis": {"@odata.id": "/redfish/v1/Chassis"}},
        "/redfish/v1/Chassis": {"Members": [{"@odata.id": "/redfish/v1/Chassis/1"}]},
        "/redfish/v1/Chassis/1": {"Thermal": {"@odata.id": "/redfish/v1/Chassis/1/Thermal"},
                                   "Power": {"@odata.id": "/redfish/v1/Chassis/1/Power"}},
        "/redfish/v1/Chassis/1/Thermal": {"Fans": [{"Name": "Fan", "Reading": 1000}],
                                        "Temperatures": [{"ReadingCelsius": 25}]},
        "/redfish/v1/Chassis/1/Power": {"PowerSupplies": [{"Name": "PSU", "PowerCapacityWatts": 500}]},
    }
    rows = collect(Redfish(fixture=fixture), "demo")
    assert any(r["component"] == "fan" and r["value"] == 1000 for r in rows)
    assert any(r["component"] == "power" and r["value"] == 500 for r in rows)


def test_ipmi_fixed_readonly_no_password_in_args(monkeypatch):
    monkeypatch.setenv("BMC_USER", "demo")
    monkeypatch.setenv("BMC_PASSWORD", "secret-test")
    seen = []

    def run(args, **kwargs):
        seen.append(args)
        assert "secret-test" not in args
        assert kwargs["env"]["IPMI_PASSWORD"] == "secret-test"
        return subprocess.CompletedProcess(args, 0, b"Product Serial : DEMO-SN-001\n", b"")

    monkeypatch.setattr(subprocess, "run", run)
    rows = collect_ipmi("192.0.2.1", "demo")
    assert [args[-2:] for args in seen] == [["fru", "print"], ["sdr", "elist"], ["sel", "elist"]]
    assert any(r["value"] == "DEMO-SN-001" for r in rows)
    with pytest.raises(ValueError):
        ipmi_read("192.0.2.1", "reset")


def test_cli(tmp_path):
    result = subprocess.run([sys.executable, "bmc_audit.py", "--fixture", "demo/redfish.json",
                             "--output", str(tmp_path)], cwd=ROOT, capture_output=True, text=True, check=True)
    data = json.loads((tmp_path / "observations.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == "1.0"
    assert json.loads(result.stdout)["observations"] == len(data["observations"])
