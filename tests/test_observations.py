import json
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from bmc_audit_core import audit


def test_malformed_member_and_non_scalar_field_do_not_hide_siblings():
    fixture = {
        "/redfish/v1/": {"Systems": {"@odata.id": "/redfish/v1/Systems"}},
        "/redfish/v1/Systems": {"Members": [None, {"@odata.id": "/redfish/v1/Systems/1"}]},
        "/redfish/v1/Systems/1": {"SerialNumber": {"invalid": "private"}, "Model": "Example"},
    }
    rows = audit.collect(audit.Redfish(fixture=fixture), "demo")
    assert {"invalid_member", "invalid_field_type"} <= {row["reason"] for row in rows}
    assert "private" not in json.dumps(rows)
    assert any(row["value"] == "Example" for row in rows)


def test_redfish_get_only_and_timeout_without_network(monkeypatch):
    calls = []
    def read(request, timeout):
        calls.append((request.get_method(), request.full_url, timeout))
        raise URLError(TimeoutError())

    client = audit.Redfish("https://bmc.example", timeout=2)
    monkeypatch.setattr(client, "opener", SimpleNamespace(open=read))
    rows = audit.collect(client, "demo")
    assert calls == [("GET", "https://bmc.example/redfish/v1/", 2)]
    assert rows[0]["reason"] == "timeout"


def test_large_paginated_collection_and_budget():
    fixture = {"/redfish/v1/": {"Systems": {"@odata.id": "/redfish/v1/Systems?page=0"}}}
    for page in range(20):
        page_data = {"Members": []}
        fixture[f"/redfish/v1/Systems?page={page}"] = page_data
        if page < 19:
            page_data["Members@odata.nextLink"] = f"/redfish/v1/Systems?page={page+1}"
        for i in range(50):
            serial = f"DEMO-{page*50+i}"
            path = f"/redfish/v1/Systems/{serial}"
            page_data["Members"].append({"@odata.id": path})
            fixture[path] = {"SerialNumber": serial}
    rows = audit.collect(audit.Redfish(fixture=fixture, max_requests=1021), "demo")
    assert len({r["value"] for r in rows if r["field"] == "serial_number"}) == 1000
    rows = audit.collect(audit.Redfish(fixture=fixture, max_requests=4), "demo")
    assert len([r for r in rows if r["field"] == "serial_number"]) == 2
    assert any(r["reason"] == "request_limit" for r in rows)


def test_empty_critical_sensor_and_unparseable_event_count(monkeypatch):
    responses = {"fru": "Product Name : Demo", "sensors": " | 01h | cr | 3.1 | ", "events": "unexpected"}
    monkeypatch.setattr(audit, "ipmi_read", lambda host, section, timeout: responses[section])
    rows = audit.collect_ipmi("bmc.example", "demo")
    assert any(r["field"] == "status" and r["state"] == "anomaly" for r in rows)
    assert any(r["field"] == "reading" and r["state"] == "unknown" for r in rows)
    assert any(r["field"] == "count" and r["state"] == "unknown" for r in rows)
    for r in rows:
        assert (r["state"] in ("observed", "anomaly")) == (r["value"] is not None)
        assert r["state"] == "observed" or r["reason"]


@pytest.mark.parametrize("origin", ["https://@bmc.example", "https://bmc.example:99999"])
def test_invalid_authority(origin):
    with pytest.raises(ValueError):
        audit.Redfish(origin)
