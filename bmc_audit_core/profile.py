"""Validate declarative BMC checks and evaluate scalar thresholds."""
import math
import re

# Only public inventory and measurement properties are available for extraction.
PROPERTIES = {
    "system": {"SerialNumber", "Model", "Manufacturer", "Status.Health", "PowerState", "BiosVersion", "HostName"},
    "sensor": {"Name", "Id", "Reading", "ReadingUnits", "Status.Health", "ReadingType"},
    "fan": {"Name", "Id", "Reading", "SpeedPercent.Reading", "ReadingUnits", "Status.Health"},
    "power": {"Name", "Id", "PowerCapacityWatts", "Status.Health", "LineInputVoltage"},
    "disk": {"SerialNumber", "CapacityBytes", "Model", "Name", "Status.Health", "MediaType"},
    "event": {"Severity"},
    "fru": {"Product Serial", "Product Name", "Product Manufacturer"},
}
STANDARD = {
    "system": {"serial_number", "model", "manufacturer", "health"},
    "sensor": {"name", "reading", "units", "health"},
    "fan": {"name", "reading", "health"},
    "power": {"name", "capacity_watts", "health"},
    "disk": {"serial_number", "capacity_bytes", "health"},
    "event": {"severity", "count"},
    "fru": {"serial_number", "model", "manufacturer"},
}
ID = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


def numeric(value):
    try:
        return (type(value) is float and math.isfinite(value)) or type(value) is int
    except OverflowError:
        return False


def validate_profile(config):
    if (not isinstance(config, dict) or set(config) - {"version", "checks", "fields", "rules", "report"}
            or config.get("version") != "1"):
        raise ValueError("Expected profile version 1")
    checks = config.get("checks")
    fields = config.get("fields", {})
    rules = config.get("rules", [])
    if not isinstance(checks, dict) or not checks or set(checks) - set(STANDARD):
        raise ValueError("Invalid checks")
    if not isinstance(fields, dict) or set(fields) - set(checks):
        raise ValueError("Invalid custom fields")
    if not isinstance(rules, list) or len(rules) > 256:
        raise ValueError("Invalid rules")
    if "report" in config and not isinstance(config["report"], dict):
        raise ValueError("Invalid report")
    for component, selection in checks.items():
        custom = fields.get(component, {})
        if not isinstance(custom, dict):
            raise ValueError("Invalid field mapping")
        for name, prop in custom.items():
            if (not isinstance(name, str) or not ID.fullmatch(name) or name in STANDARD[component]
                    or not isinstance(prop, str) or prop not in PROPERTIES[component]):
                raise ValueError("Invalid property mapping")
        if (not isinstance(selection, list) or not selection
                or any(not isinstance(x, str) or x not in STANDARD[component] | set(custom) for x in selection)
                or len(set(selection)) != len(selection)):
            raise ValueError("Invalid check fields")
    for rule in rules:
        if (not isinstance(rule, dict) or set(rule) - {"component", "field", "min", "max", "equals", "allowed", "reason", "unit", "name"}
                or not isinstance(rule.get("component"), str) or rule["component"] not in checks
                or not isinstance(rule.get("field"), str) or rule["field"] not in checks[rule["component"]]
                or not isinstance(rule.get("reason"), str) or not rule["reason"].strip()):
            raise ValueError("Invalid rule target or reason")
        if not set(rule) & {"min", "max", "equals", "allowed"}:
            raise ValueError("Rule needs a condition")
        if any(not numeric(rule[k]) for k in ("min", "max") if k in rule):
            raise ValueError("Thresholds must be finite numbers")
        if "min" in rule and "max" in rule and rule["min"] > rule["max"]:
            raise ValueError("Invalid threshold range")
        if "equals" in rule and (type(rule["equals"]) not in (str, bool, int, float) or
                                  type(rule["equals"]) in (int, float) and not numeric(rule["equals"])):
            raise ValueError("Invalid equality condition")
        if "allowed" in rule and (not isinstance(rule["allowed"], list) or not rule["allowed"]
                or any(type(v) not in (str, bool, int, float) or type(v) in (int, float) and not numeric(v)
                       for v in rule["allowed"])):
            raise ValueError("Invalid allowed values")
        if any(not isinstance(rule[k], str) or not rule[k].strip() for k in ("unit", "name") if k in rule):
            raise ValueError("Invalid selector")
    return config


def selected(profile, component, field=None):
    if profile is None:
        return True
    checks = profile["checks"]
    return component in checks and (field is None or field in checks[component] or field == "collection")


def evaluate(profile, component, field, value, state, reason, obj=None):
    if profile is None or state not in (None, "observed") or value is None:
        return value, state, reason
    obj = obj or {}
    for rule in profile.get("rules", []):
        if rule["component"] != component or rule["field"] != field:
            continue
        if "name" in rule and rule["name"] not in (obj.get("Name"), obj.get("Id")):
            continue
        if "unit" in rule and rule["unit"] != obj.get("ReadingUnits"):
            continue
        failed = False
        if "min" in rule or "max" in rule:
            if not numeric(value):
                return None, "unknown", "threshold_requires_number"
            failed |= "min" in rule and value < rule["min"]
            failed |= "max" in rule and value > rule["max"]
        if "equals" in rule:
            failed |= value == rule["equals"]
        if "allowed" in rule:
            failed |= value not in rule["allowed"]
        if failed:
            reason = rule["reason"]
            for key in ("min", "max", "equals"):
                if key in rule:
                    reason = reason.replace("{" + key + "}", str(rule[key]))
            return value, "anomaly", reason.replace("{value}", str(value))
    return value, state, reason
