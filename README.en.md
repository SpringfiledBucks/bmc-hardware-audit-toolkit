# BMC Hardware Audit Toolkit

[简体中文](README.md)

A read-only hardware audit toolkit for server management controllers. Redfish HTTPS, IPMI and local fixtures produce a common observation model for inventory and component health, distinguishing anomalies, unknown values and failed collection.

## Quick start

Python 3.10+; the core implementation uses only the standard library. The sample uses local fixtures, not live devices.

```bash
python bmc_audit.py --inventory demo/targets.csv --config demo/custom.json --workers 3 --output output/batch
```

Open `output/batch/report.html` (currently in Chinese). The demo also writes `devices.csv`, `report.csv` and `observations.json`.

## Architecture

```text
CSV targets ──► Redfish / IPMI / fixture ──► observations ──► profile ──► reports
```

- [`bmc_audit_core/audit.py`](bmc_audit_core/audit.py) implements Redfish, IPMI and fixture collection. Live targets are explicit; Redfish access is bounded to HTTPS same-origin resources, request counts and timeouts. No power control or firmware changes are performed.
- [`bmc_audit_core/batch.py`](bmc_audit_core/batch.py) validates the inventory, bounds thread-pool concurrency, isolates individual target errors and derives device status from available observations and failure states.
- [`bmc_audit_core/profile.py`](bmc_audit_core/profile.py) validates component, field and threshold rules using selected public properties. Observations distinguish observed, anomaly, unknown, unsupported and failed; [`report_view.py`](bmc_audit_core/report_view.py) renders the report view.

## Example

In the three-target fixture, `demo-server-01` reports 31 °C against a 30 °C upper limit, `demo-server-02` has collection failures, and `demo-server-04` remains at the allowed 30 °C boundary.

![Sample report](docs/screenshots/custom-report.png)

## Tests and documentation

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

The [recorded verification](docs/verification.json) reports 70 passing tests. Acceptance covers fixtures, batch boundaries, thresholds, exports and execution after wheel installation. Live-device access has not been verified.

- [User guide](docs/usage.en.md)
- [Observation profile and alert rules](docs/profile.md) (Chinese)
- [Report templates](docs/report-template.md) (Chinese)
