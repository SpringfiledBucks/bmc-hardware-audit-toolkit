# User guide

[中文手册](usage.md) · [Project README](../README.en.md)

## Run the local fixture batch

```bash
python bmc_audit.py --inventory demo/targets.csv --config demo/custom.json --workers 3 --output output/batch
```

Open the HTML report, inspect report.csv, devices.csv (one row per target) and observations.json (observed fields and states).

## Inventory and profile

Copy [targets.csv](../demo/targets.csv) and [custom.json](../demo/custom.json).

| Section | Purpose |
| --- | --- |
| inventory | Unique asset_id, provider, target, per-target timeout and max_requests. Workers bound concurrency. |
| checks | Select system, sensor, fan, power, disk, event or FRU components and fields as supported by the provider. |
| fields | Map custom field names to approved public properties of a component. |
| rules | Evaluate obtained values using min/max, equals or allowed values. Optional sensor name and unit conditions restrict which observations are checked. Values equal to min/max boundaries are allowed. |
| report | Define columns, filters and grouping independently of the observation data. |

A missing value remains unknown rather than healthy; unsupported resources and failed collection are represented separately. The exact supported keys and component properties are documented in [profile.md](profile.md) and [profile.py](../bmc_audit_core/profile.py). Report layout is documented in [report-template.md](report-template.md).

## Authorized live collection

Use only devices you explicitly own or are authorized to audit. A live target must be selected explicitly: redfish for a known HTTPS origin or ipmi for a known device hostname/address with ipmitool installed. Supply credentials through BMC_USER and BMC_PASSWORD and require the explicit --allow-live option. For safety, keep TLS certificate validation enabled and use a trusted management network. Do not use live data for a public sample. The current acceptance record marks live hardware access as not verified.

See [verification.json](verification.json) for the recorded checks and [report screenshot](screenshots/custom-report.png) for the fixture results.
