"""Read-only hardware audit from a local fixture, one endpoint or an explicit CSV inventory."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path

from bmc_audit_core.batch import Target, check_target, inspect_one, read_inventory, run_batch, write_summary
from bmc_audit_core.report_view import validate_report, write_report

REPORT_FIELDS = {"asset_id", "collected_at", "source", "component", "field", "value",
                 "state", "reason", "resource_id"}


def _unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("配置键重复")
        data[key] = value
    return data


def read_config(path):
    from bmc_audit_core.profile import validate_profile
    config = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(config, dict):
        raise ValueError("配置应为 JSON 对象")
    validate_profile(config)
    if "report" in config:
        validate_report(config["report"], REPORT_FIELDS)
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    targets = parser.add_mutually_exclusive_group(required=True)
    targets.add_argument("--fixture", type=Path, help="synthetic Redfish response map")
    targets.add_argument("--redfish", help="explicit authorized HTTPS origin")
    targets.add_argument("--ipmi", help="explicit authorized IPMI host")
    targets.add_argument("--inventory", type=Path, help="CSV inventory, fixture rows by default")
    parser.add_argument("--allow-live", action="store_true", help="enable real rows in an authorized CSV")
    parser.add_argument("--workers", type=int, default=4, help="concurrent batch targets (1..32)")
    parser.add_argument("--config", type=Path, help="JSON checks, fields, rules and report")
    parser.add_argument("--asset-id")
    parser.add_argument("--output", type=Path, default=Path("output"))
    parser.add_argument("--timeout", type=int, default=8)
    parser.add_argument("--max-requests", type=int, default=200)
    args = parser.parse_args(argv)
    if args.inventory and args.asset_id is not None:
        parser.error("清单内已指定 asset_id")
    if not args.inventory and not args.fixture and not args.asset_id:
        parser.error("real targets require --asset-id")
    if not 1 <= args.timeout <= 120 or not 1 <= args.max_requests <= 10000 or not 1 <= args.workers <= 32:
        parser.error("invalid limits")
    try:
        config = read_config(args.config) if args.config else None
        devices = None
        if args.inventory:
            items = read_inventory(args.inventory, args.timeout, args.max_requests, args.allow_live)
        else:
            provider = "fixture" if args.fixture else ("ipmi" if args.ipmi is not None else "redfish")
            target = str(args.fixture) if args.fixture else getattr(args, provider)
            items = [check_target(Target(args.asset_id or "demo-server-01", provider, target,
                                         args.timeout, args.max_requests))]
        inputs = {p.resolve() for p in (args.inventory, args.config, args.fixture) if p}
        inputs.update(Path(t.target).resolve() for t in items if t.provider == "fixture")
        if any((args.output / name).resolve() in inputs for name in
               ("observations.json", "devices.csv", "summary.json", "report.csv", "report.html")):
            raise ValueError("输出路径与输入冲突")
        if args.inventory:
            rows, devices = run_batch(items, config, args.workers)
        else:
            rows = inspect_one(items[0], config)
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "observations.json").write_text(
            json.dumps({"schema_version": "1.0", "observations": rows}, indent=2,
                       ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        if config and "report" in config:
            write_report(args.output, config["report"], rows)
        summary = {"observations": len(rows), "states": dict(Counter(r["state"] for r in rows))}
        if devices is not None:
            summary.update(write_summary(args.output, devices))
        print(json.dumps(summary))
        return 0
    except (OSError, UnicodeError, csv.Error, json.JSONDecodeError):
        parser.exit(2, "无法读取输入、解析文件或写入输出。\n")
    except ValueError as exc:
        parser.exit(2, f"参数错误 · {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
