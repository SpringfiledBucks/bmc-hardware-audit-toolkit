import csv
import json
import threading
import time
from pathlib import Path

import pytest

import bmc_audit
from bmc_audit_core import batch

DEMO = Path(__file__).resolve().parents[1] / "demo"


def test_cli_batch_custom(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert bmc_audit.main(["--inventory", str(DEMO / "targets.csv"), "--workers", "2",
                           "--config", str(DEMO / "custom.json"), "--output", "run"]) == 0
    folder = tmp_path / "run"
    with (folder / "devices.csv").open(encoding="utf-8-sig") as stream:
        devices = list(csv.DictReader(stream))
    assert [d["asset_id"] for d in devices] == ["demo-server-01", "demo-server-02", "demo-server-04"]
    assert [d["status"] for d in devices] == ["PARTIAL", "FAILED", "OK"]
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["devices_with_alerts"] == 1 and summary["targets"] == 3
    rows = json.loads((folder / "observations.json").read_text(encoding="utf8"))["observations"]
    assert sum(summary["states"].values()) == len(rows)
    assert [(r["asset_id"], r["value"]) for r in rows if r["state"] == "anomaly"] == [("demo-server-01", 31)]
    assert any(r["field"] == "maker" and r["value"] == "Demo Vendor B" for r in rows)
    html = (folder / "report.html").read_text(encoding="utf8")
    assert "温度超过" in html and "demo-server-04" not in html
    assert "demo-server-02" in (folder / "report.csv").read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("record", ["x,fixture,../demo.json", "x,fixture,https://bmc.example/secret.json",
                                    "x,ipmi,192.0.2.0/24", "x,ipmi,-v", "x,redfish,http://host.example",
                                    "x,redfish,https://host.example/test", "x,redfish,https://u@host.example",
                                    "x,fixture,ok.json\nX,fixture,ok.json", "x,other,demo.json",
                                    "x,fixture,x.json,extra", "=1,ipmi,host.example"])
def test_reject_malformed_csv_before_collection(tmp_path, record, monkeypatch):
    inventory = tmp_path / "list.csv"
    inventory.write_text("asset_id,provider,target\nfirst,fixture,demo.json\n" + record, encoding="utf8")
    monkeypatch.setattr(batch, "inspect_one", lambda *args: pytest.fail("unexpected collection"))
    with pytest.raises(SystemExit) as err:
        bmc_audit.main(["--inventory", str(inventory), "--allow-live", "--output", str(tmp_path / "result")])
    assert err.value.code == 2
    assert not (tmp_path / "result").exists()


def test_live_rows_must_be_explicit_and_use_individual_limits(tmp_path, monkeypatch):
    inventory = tmp_path / "list.csv"
    inventory.write_text("asset_id,provider,target,timeout,max_requests\n"
                         "one,redfish,https://bmc.example,1,6\ntwo,ipmi,192.0.2.7,4,\n", encoding="utf8")
    with pytest.raises(ValueError, match="allow-live"):
        batch.read_inventory(inventory)
    called = []
    def fake_redfish(origin, fixture, timeout, limit):
        called.append((origin, timeout, limit))
        return object()
    monkeypatch.setattr(batch, "Redfish", fake_redfish)
    monkeypatch.setattr(batch, "collect", lambda client, asset: [{"state": "observed", "asset_id": asset}])
    def fake_ipmi(host, asset, timeout):
        called.append((host, timeout))
        raise TimeoutError()
    monkeypatch.setattr(batch, "collect_ipmi", fake_ipmi)
    targets = batch.read_inventory(inventory, allow_live=True)
    rows, devices = batch.run_batch(targets, workers=1)
    assert called == [("https://bmc.example", 1, 6), ("192.0.2.7", 4)]
    assert rows[1]["reason"] == "timeout"
    assert [d["status"] for d in devices] == ["OK", "FAILED"]


def test_200_devices_bound_order_and_failure_isolation(monkeypatch):
    items = [batch.Target(f"demo-{i}", "fixture", "local.json", 3, 20) for i in range(200)]
    lock = threading.Lock()
    active = peak = 0
    def inspect(item, profile):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(.003)
            if item.asset_id == "demo-1":
                raise RuntimeError("sensitive provider details")
            return [{"asset_id": item.asset_id, "state": "observed"}]
        finally:
            with lock:
                active -= 1
    monkeypatch.setattr(batch, "inspect_one", inspect)
    rows, devices = batch.run_batch(items, workers=5)
    assert 1 < peak <= 5
    assert len(devices) == len(rows) == 200
    assert [r["asset_id"] for r in rows] == [i.asset_id for i in items]
    assert devices[1]["status"] == "FAILED" and devices[-1]["status"] == "OK"
    assert "sensitive" not in json.dumps(rows)
    with pytest.raises(ValueError):
        batch.run_batch(items, workers=33)


def test_invalid_template_stops_before_collection(tmp_path, monkeypatch):
    cfg = tmp_path / "bad.json"
    cfg.write_text('{"version":"1","checks":{"sensor":["reading"]},"report":{"columns":{"typo":"X"}}}')
    monkeypatch.setattr(bmc_audit, "run_batch", lambda *a: pytest.fail("unexpected collection"))
    with pytest.raises(SystemExit) as exc:
        bmc_audit.main(["--inventory", str(DEMO / "targets.csv"), "--config", str(cfg)])
    assert exc.value.code == 2


def test_missing_fixture_isolated_in_local_mode(tmp_path):
    targets = [batch.Target("bad", "fixture", str(tmp_path / "missing.json"), 1, 40),
               batch.Target("good", "fixture", str(DEMO / "redfish.json"), 1, 40)]
    rows, summary = batch.run_batch(targets)
    assert rows[0]["reason"] == "fixture_error"
    assert summary[1]["observed"] > 0
