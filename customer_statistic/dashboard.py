"""Standalone, offline customer health dashboard. No external assets or requests."""
from __future__ import annotations

from datetime import datetime, timezone
import html
import json
import math
import re
from typing import Any


DASHBOARD_VERSION = "V1.5.1"


_PM_EVIDENCE_FILES = frozenset({
    "report.md", "device_summary.csv", "peripheral_incidents.csv", "connection_incidents.csv",
    "field_catalog.csv", "analysis.json", "data_quality.json", "requirements_assessment.json",
    "requirements_assessment.csv", "device_status_changes.csv", "device_status_observations.csv",
    "device_status_quality.json",
    "device_inventory.csv", "device_inventory.json", "static_field_catalog.csv",
    "device_criterion_events.csv", "device_criterion_quality.json",
    "criteria_template_policy.json",
    "health_consecutive_replay.csv", "health_consecutive_replay_quality.json",
    "reboot_events.csv", "reboot_quality.json",
    "device_period_metrics.csv", "peripheral_incidents_full_window.csv",
    "connection_incidents_full_window.csv",
    "count_reduction_candidates.csv", "recommended_actions.csv",
    "device_connection_events.csv", "device_connection_events.jsonl", "device_connection_events_quality.json",
    "connectivity_evidence_v1_5.json", "connectivity_evidence_v1_5_quality.json", "connectivity_dynamic_evidence_v1_5.csv",
    "static_occurrences_v1_5_1.json", "static_occurrences_v1_5_1_quality.json", "static_data_occurrences_v1_5_1.csv",
    "groups.csv", "group_relationships.csv", "device_group_memberships.csv",
    "devices_with_groups.csv", "group_hierarchy.json",
    "mongodb_comparison.csv", "mongodb_comparison.json",
    "ai_summary.md", "ai_summary.metadata.json", "ai_summary.facts.json",
})

_RD_EVIDENCE_DOWNLOADS = (
    ("current_inventory.csv", "Current inventory CSV ↓"),
    ("current_inventory.json", "Current inventory JSON ↓"),
    ("device_summary_current.csv", "Device summary with current groups CSV ↓"),
    ("rd_context.json", "Current inventory overlay JSON ↓"),
    ("rd_export.json", "Raw catalog JSON ↓"),
    ("rd_workspace_manifest.json", "RD workspace provenance JSON ↓"),
)

_PM_MONGO_METRICS = (
    "cpu_usage", "cpu_temperature", "uptime_seconds", "peripheral_count",
    "peripheral_error_count", "peripheral_disconnected_count", "peripheral_unknown_count",
    "peripheral_healthy_count",
)
_PM_MONGO_STATUSES = (
    "mongo_newer_observation", "mongo_older_observation", "same_observation_timestamp",
    "mongo_dynamic_not_observed", "export_dynamic_not_observed",
)


def _safe_json(value: Any) -> str:
    """Prevent data from terminating an HTML script element, including nested strings."""
    return (json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _n(value: Any) -> str:
    return f"{value:,.0f}" if isinstance(value, (int, float)) and math.isfinite(value) else "Unavailable"


def _date(value: Any) -> str:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    except (ValueError, TypeError, OverflowError):
        return "Not supplied"


def _card(label: str, value: str, note: str, tone: str = "blue") -> str:
    return (f'<article class="kpi {tone}"><span class="eyebrow">{html.escape(label)}</span>'
            f'<strong>{html.escape(value)}</strong><span class="kfoot">{html.escape(note)}</span></article>')


def _pm_metadata_source(value: Any) -> Any:
    """Copy provenance fields only; metadata must not become a raw-payload channel."""
    if isinstance(value, str):
        return value if value in {"manual_csv", "static_snapshot", "sql_current", "unknown"} else "unknown"
    if not isinstance(value, dict):
        return {}
    output = {}
    for field in ("device_name", "label", "model", "manufacturer", "group_name", "enrolled_at_utc", "sql_registered_at", "registered_at_sql"):
        source = value.get(field)
        if isinstance(source, str):
            output[field] = _pm_metadata_source(source)
        elif isinstance(source, dict):
            entry = {key: source[key] for key in ("kind", "source", "field_path", "observed_at_utc", "snapshot_id", "timezone_status")
                     if isinstance(source.get(key), str)}
            if type(source.get("line_number")) is int and source["line_number"] > 0:
                entry["line_number"] = source["line_number"]
            output[field] = entry
    return output


def _pm_group_hierarchy(source: Any) -> dict:
    """Keep only current, displayable SQL hierarchy facts, never connection settings."""
    unavailable = {"available": False, "scope": "current", "source": "sql"}
    if not isinstance(source, dict) or source.get("available") is not True:
        return unavailable
    rows, edges = source.get("groups"), source.get("edges")
    if not isinstance(rows, list) or not isinstance(edges, list) or len(rows) > 10000:
        return unavailable
    groups, identifiers = [], set()
    valid_status = {"valid", "cycle", "orphan", "unresolved", "partial", "path_limit"}
    for row in rows:
        if (not isinstance(row, dict) or type(row.get("group_id")) is not int
                or row["group_id"] <= 0 or row["group_id"] in identifiers
                or not isinstance(row.get("group_name"), str)):
            return unavailable
        identifiers.add(row["group_id"])
        group = {"group_id": row["group_id"], "group_name": row["group_name"]}
        group["parent_group_ids"] = [value for value in row.get("parent_group_ids", [])
                                     if type(value) is int and value > 0] if isinstance(row.get("parent_group_ids"), list) else []
        group["paths"] = [value for value in row.get("paths", []) if isinstance(value, str)] if isinstance(row.get("paths"), list) else []
        group["hierarchy_status"] = row.get("hierarchy_status") if row.get("hierarchy_status") in valid_status else "unresolved"
        for key in ("raw_device_count", "raw_descendant_device_count", "sql_device_count", "sql_descendant_device_count"):
            if type(row.get(key)) is int and row[key] >= 0:
                group[key] = row[key]
        if isinstance(row.get("warnings"), list):
            group["warnings"] = [value for value in row["warnings"] if isinstance(value, str)]
        groups.append(group)
    relationships = []
    for edge in edges:
        if (not isinstance(edge, dict) or any(type(edge.get(key)) is not int or edge[key] <= 0
                                            for key in ("parent_group_id", "child_group_id"))):
            return unavailable
        relationships.append({key: edge[key] for key in ("parent_group_id", "child_group_id")})
    result = {"available": True, "scope": "current", "source": "sql", "groups": groups, "edges": relationships,
              "roots": [value for value in source.get("roots", []) if type(value) is int and value in identifiers]
              if isinstance(source.get("roots"), list) else []}
    for key in ("snapshot_id", "observed_at_utc"):
        if isinstance(source.get(key), str):
            result[key] = source[key]
    for key in ("not_in_current_sql_count", "unassigned_device_count", "unknown_count", "current_sql_device_count", "sql_device_count"):
        if type(source.get(key)) is int and source[key] >= 0:
            result[key] = source[key]
    for key in ("warnings", "limitations"):
        if isinstance(source.get(key), list):
            result[key] = [value for value in source[key] if isinstance(value, str)]
    return result


def _pm_catalog(source: Any) -> dict:
    """Only a small, local download catalog is embedded, never raw records."""
    unavailable = {"available": False}
    if not isinstance(source, dict) or source.get("available") is not True:
        return unavailable
    if any(not isinstance(source.get(key), str) or not source[key] for key in ("customer_identity", "run_id", "start_utc", "end_utc")):
        return unavailable
    try:
        start = datetime.fromisoformat(source["start_utc"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(source["end_utc"].replace("Z", "+00:00"))
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            return unavailable
    except (ValueError, TypeError):
        return unavailable
    fixed_paths = {
        "archive_path": "pm_raw_dynamic_data.zip",
        "index_path": "raw_dynamic_data/index.csv",
        "field_dictionary_path": "raw_dynamic_data/field_dictionary.csv",
    }
    if any(source.get(key) != path for key, path in fixed_paths.items()):
        return unavailable
    rows = source.get("devices")
    if not isinstance(rows, list):
        return unavailable
    devices = []
    seen_paths, seen_devices = set(), set()
    for row in rows:
        if not isinstance(row, dict):
            return unavailable
        path = row.get("relative_path")
        identity = row.get("device_id")
        if (not isinstance(path, str) or ".." in path
                or not re.fullmatch(r"raw_dynamic_data/devices/[A-Za-z0-9][A-Za-z0-9._-]*\.csv", path)
                or not isinstance(identity, str) or not identity
                or path.casefold() in seen_paths or identity in seen_devices):
            return unavailable
        if any(type(row.get(key)) is not int or row[key] < 0 for key in ("record_count", "size_bytes")):
            return unavailable
        if row["record_count"]:
            try:
                first = datetime.fromisoformat(str(row.get("first_logged_at_utc", "")).replace("Z", "+00:00"))
                last = datetime.fromisoformat(str(row.get("last_logged_at_utc", "")).replace("Z", "+00:00"))
                if first.tzinfo is None or last.tzinfo is None or not start <= first <= last < end:
                    return unavailable
            except (ValueError, TypeError):
                return unavailable
        seen_paths.add(path.casefold())
        seen_devices.add(identity)
        entry = {key: row[key] for key in ("device_id", "relative_path", "record_count", "size_bytes")}
        for key in ("label", "device_name", "model", "group_name", "enrolled_at_utc", "sql_registered_at", "registered_at_sql", "sql_registered_at_timezone", "first_keygen_success_at_utc", "keygen_source", "metadata_source",
                    "static_observed_at_utc", "static_observation_period", "metadata_observed_at_utc", "file_name", "first_logged_at_utc", "last_logged_at_utc"):
            if isinstance(row.get(key), str):
                entry[key] = _pm_metadata_source(row[key]) if key == "metadata_source" else row[key]
        for key in ("metadata_source", "metadata_sources", "metadata_observed_at_utc"):
            if isinstance(row.get(key), dict):
                entry[key] = (_pm_metadata_source(row[key]) if key != "metadata_observed_at_utc" else
                              {field: stamp for field, stamp in row[key].items()
                                if field in {"device_name", "label", "model", "group_name", "enrolled_at_utc", "sql_registered_at", "registered_at_sql"} and isinstance(stamp, str)})
        # An explicit missing current SQL value must clear an older context value.
        for key in ("sql_registered_at", "registered_at_sql", "sql_registered_at_timezone"):
            if key in row:
                entry[key] = row[key] if isinstance(row[key], str) else None
        for key in ("static_age_days_at_window_end", "static_age_hours_at_window_end", "expected_static_interval_minutes"):
            value = row.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
                entry[key] = value
        if type(row.get("static_snapshot_older_than_expected_interval")) is bool:
            entry["static_snapshot_older_than_expected_interval"] = row["static_snapshot_older_than_expected_interval"]
        if isinstance(row.get("keygen_source"), dict):
            entry["keygen_source"] = {key: value for key, value in row["keygen_source"].items()
                                      if key in {"kind", "source", "path", "field_path", "observed_at_utc", "logged_at_utc", "line_number", "event_id", "operation_id", "scope", "identity_basis"}
                                      and (isinstance(value, str) or type(value) is int)}
        for key in ("group_names", "group_paths"):
            if isinstance(row.get(key), list):
                entry[key] = [value for value in row[key] if isinstance(value, str)]
        if isinstance(row.get("group_ids"), list):
            entry["group_ids"] = list(dict.fromkeys(value for value in row["group_ids"] if type(value) is int and value > 0))
        for key in ("group_path", "historical_group_name", "inventory_status_label", "group_snapshot_at_utc", "sql_device_id", "current_sql_device_name"):
            if isinstance(row.get(key), str):
                entry[key] = row[key]
        inventory_states = {"present_in_current_sql", "present_unassigned", "not_in_current_sql", "sql_inventory_unavailable"}
        if row.get("inventory_status") in inventory_states:
            entry["inventory_status"] = row["inventory_status"]
        if type(row.get("current_sql_present")) is bool or row.get("current_sql_present") is None:
            entry["current_sql_present"] = row.get("current_sql_present")
        devices.append(entry)
    if (type(source.get("total_records")) is not int or source["total_records"] < 0
            or type(source.get("device_count")) is not int
            or source.get("device_count") != len(devices)
            or sum(row["record_count"] for row in devices) != source["total_records"]):
        return unavailable
    result = {"available": True, **fixed_paths, "devices": devices,
              "device_count": len(devices), "total_records": source["total_records"]}
    for key in ("customer_identity", "run_id", "start_utc", "end_utc"):
        if isinstance(source.get(key), str):
            result[key] = source[key]
    result["group_hierarchy"] = _pm_group_hierarchy(source.get("group_hierarchy"))
    return result


def _pm_mongodb_comparison(source: Any, catalog: dict, customer_identity: Any = None) -> dict:
    """Embed comparison facts only; raw MongoDB documents and settings stay local."""
    unavailable = {"available": False, "note": "A latest MongoDB comparison is unavailable for this saved export. Run sync-mongodb to create or rebuild it."}
    if not isinstance(source, dict) or source.get("available") is not True:
        if isinstance(source, dict) and isinstance(source.get("note"), str):
            unavailable["note"] = source["note"]
        return unavailable
    identity = customer_identity or catalog.get("customer_identity")
    if ((identity and source.get("customer_identity") and source["customer_identity"] != identity)
            or (catalog.get("run_id") and source.get("export_run_id") != catalog["run_id"])):
        return unavailable
    rows = source.get("devices")
    if (not isinstance(rows, list) or len(rows) > 10000
            or type(source.get("device_count")) is not int or source["device_count"] != len(rows)):
        return unavailable
    devices, identifiers = [], set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("device_id"), str)
                or not row["device_id"] or row["device_id"] in identifiers
                or row.get("status") not in _PM_MONGO_STATUSES):
            return unavailable
        identifiers.add(row["device_id"])
        entry = {"device_id": row["device_id"], "status": row["status"],
                 "changed_fields": [key for key in row.get("changed_fields", []) if key in _PM_MONGO_METRICS]
                 if isinstance(row.get("changed_fields"), list) else []}
        for key in ("export_logged_at_utc", "mongodb_lastupdate_utc"):
            entry[key] = row[key] if isinstance(row.get(key), str) else None
        for metric in _PM_MONGO_METRICS:
            for key in ("export_" + metric, "mongo_" + metric, metric + "_delta"):
                value = row.get(key)
                entry[key] = value if type(value) in (int, float) and math.isfinite(value) else None
        devices.append(entry)
    summary = source.get("summary") if isinstance(source.get("summary"), dict) else {}
    output = {"available": True, "device_count": len(devices), "devices": devices,
              "summary": {key: summary[key] for key in (*_PM_MONGO_STATUSES, "devices_with_comparable_metrics", "devices_with_metric_differences")
                          if type(summary.get(key)) is int and summary[key] >= 0}}
    for key in ("snapshot_id", "observed_at_utc", "scope", "export_run_id"):
        if isinstance(source.get(key), str):
            output[key] = source[key]
    if isinstance(source.get("limitations"), list):
        output["limitations"] = [value for value in source["limitations"] if isinstance(value, str)]
    return output


def _workspace_ai_summary(source: Any) -> dict | None:
    """Keep an already-bound advisory draft as inert text and source metadata."""
    if not isinstance(source, dict) or source.get("available") is not True:
        return None
    if (not isinstance(source.get("text"), str) or not source["text"].strip() or len(source["text"]) > 200000
            or not isinstance(source.get("model"), str) or not source["model"].strip()
            or source.get("audience") not in {"pm", "rd"}
            or not isinstance(source.get("facts_sha256"), str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", source["facts_sha256"])):
        return None
    try:
        stamp = datetime.fromisoformat(source["generated_at_utc"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
    except (KeyError, ValueError, TypeError, AttributeError):
        return None
    return {"available": True, **{key: source[key] for key in (
        "text", "model", "generated_at_utc", "audience", "facts_sha256")}}


def _connectivity_evidence(source: Any, result: dict, connection_history: dict) -> dict:
    """Project the fixed, bound telemetry schema; payloads and custom bags stay out."""
    unavailable = {"available": False, "observations": [], "device_ids": [], "source_files": []}
    columns = ["device_index", "logged_at_utc", "device_timestamp_utc", "age_seconds",
               "eligible", "source_file_index", "source_line_number", "flags"]
    if (not isinstance(source, dict) or source.get("available") is not True
            or source.get("schema_version") != 1 or source.get("model_version") != "1.5"
            or source.get("columns") != columns):
        return unavailable
    policy = source.get("policy")
    if (not isinstance(policy, dict)
            or any(type(policy.get(key)) not in (int, float) or not math.isfinite(policy[key]) or policy[key] < 0
                   for key in ("freshness_seconds", "future_tolerance_seconds"))
            or policy.get("timeline_clock") != "Function logged UTC"):
        return unavailable
    catalog = result.get("pm_raw_export") or {}
    for key, expected in (("customer_identity", result.get("customer_identity") or connection_history.get("customer_identity")),
                          ("export_run_id", catalog.get("run_id") or connection_history.get("export_run_id")),
                          ("source_manifest_sha256", connection_history.get("source_manifest_sha256"))):
        if expected and source.get(key) != expected:
            return unavailable
    try:
        bounds = []
        for key in ("start_utc", "end_utc"):
            stamp = datetime.fromisoformat(str(source[key]).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return unavailable
            expected = connection_history.get(key) or (result.get("window") or {}).get(key)
            if expected and stamp != datetime.fromisoformat(str(expected).replace("Z", "+00:00")):
                return unavailable
            bounds.append(stamp)
        if bounds[0] >= bounds[1]:
            return unavailable
    except (KeyError, ValueError, TypeError):
        return unavailable
    devices, files, rows, summary = (source.get(key) for key in ("device_ids", "source_files", "observations", "summary"))
    if (not isinstance(devices, list) or any(not isinstance(value, str) or not value for value in devices)
            or len(set(devices)) != len(devices) or not isinstance(files, list)
            or not isinstance(rows, list) or not isinstance(summary, dict)
            or type(summary.get("retained_dynamic_observations")) is not int
            or summary["retained_dynamic_observations"] != len(rows)):
        return unavailable
    sources = []
    for row in files:
        if (not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"]
                or not isinstance(row.get("sha256"), str) or not re.fullmatch(r"[0-9a-fA-F]{64}", row["sha256"])
                or type(row.get("row_count")) is not int or row["row_count"] < 0):
            return unavailable
        sources.append({key: row[key] for key in ("path", "sha256", "row_count")})
        sources[-1].update({key: row.get(key) if isinstance(row.get(key), str) else None for key in ("start_utc", "end_utc")})
    observations = []
    for row in rows:
        if (not isinstance(row, list) or len(row) != 8 or type(row[0]) is not int or not 0 <= row[0] < len(devices)
                or row[1] is not None and not isinstance(row[1], str)
                or row[2] is not None and not isinstance(row[2], str)
                or row[3] is not None and (type(row[3]) not in (int, float) or not math.isfinite(row[3]))
                or type(row[4]) is not bool or type(row[5]) is not int or not 0 <= row[5] < len(sources)
                or type(row[6]) is not int or row[6] < 1 or type(row[7]) is not int or row[7] < 0):
            return unavailable
        observations.append(row[:])
    return {"available": True, "schema_version": 1, "model_version": "1.5", "columns": columns,
            **{key: source.get(key) for key in ("customer_identity", "export_run_id", "source_manifest_sha256", "start_utc", "end_utc")},
            "policy": {key: policy[key] for key in ("freshness_seconds", "future_tolerance_seconds", "timeline_clock")},
            "device_ids": devices[:], "source_files": sources, "observations": observations,
            "summary": {key: summary[key] for key in ("retained_dynamic_observations", "eligible_dynamic_observations", "excluded_dynamic_observations")
                        if type(summary.get(key)) is int and summary[key] >= 0},
            "flag_definitions": {key: value for key, value in (source.get("flag_definitions") or {}).items()
                                 if str(key) in {"1", "2", "4", "8", "16", "32", "64", "128"} and isinstance(value, str)}
            if isinstance(source.get("flag_definitions"), dict) else {},
            "limitations": [value for value in source.get("limitations", []) if isinstance(value, str)]
            if isinstance(source.get("limitations"), list) else []}


def _static_occurrences(source: Any, result: dict, connection_history: dict) -> dict:
    """Keep static receipt occurrences separate from the connectivity state model."""
    unavailable = {"available": False, "observations": [], "device_ids": [], "source_files": []}
    columns = ["device_index", "logged_at_utc", "device_timestamp_utc", "item_count", "source_file_index", "source_line_number", "flags"]
    if (not isinstance(source, dict) or source.get("available") is not True
            or source.get("schema_version") != 1 or source.get("model_version") != "1.5.1"
            or source.get("columns") != columns):
        return unavailable
    catalog = result.get("pm_raw_export") or {}
    for key, expected in (("customer_identity", result.get("customer_identity") or connection_history.get("customer_identity")),
                          ("parent_run_id", catalog.get("run_id") or connection_history.get("export_run_id")),
                          ("source_manifest_sha256", connection_history.get("source_manifest_sha256"))):
        if expected and source.get(key) != expected:
            return unavailable
    if (not isinstance(source.get("export_run_id"), str) or not source["export_run_id"]
            or not isinstance(source.get("static_manifest_sha256"), str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", source["static_manifest_sha256"])):
        return unavailable
    try:
        bounds = []
        for key in ("start_utc", "end_utc"):
            stamp = datetime.fromisoformat(str(source[key]).replace("Z", "+00:00"))
            expected = connection_history.get(key) or (result.get("window") or {}).get(key)
            if stamp.tzinfo is None or expected and stamp != datetime.fromisoformat(str(expected).replace("Z", "+00:00")):
                return unavailable
            bounds.append(stamp)
        if bounds[0] >= bounds[1]:
            return unavailable
    except (KeyError, ValueError, TypeError):
        return unavailable
    devices, files, rows, summary = (source.get(key) for key in ("device_ids", "source_files", "observations", "summary"))
    if (not isinstance(devices, list) or any(not isinstance(value, str) or not value for value in devices)
            or len(set(devices)) != len(devices) or not isinstance(files, list) or not isinstance(rows, list)
            or not isinstance(summary, dict) or type(summary.get("retained_static_observations")) is not int
            or summary["retained_static_observations"] != len(rows)):
        return unavailable
    sources = []
    for row in files:
        if (not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"]
                or not isinstance(row.get("sha256"), str) or not re.fullmatch(r"[0-9a-fA-F]{64}", row["sha256"])
                or type(row.get("row_count")) is not int or row["row_count"] < 0):
            return unavailable
        sources.append({key: row[key] for key in ("path", "sha256", "row_count")})
        sources[-1].update({key: row.get(key) if isinstance(row.get(key), str) else None for key in ("start_utc", "end_utc")})
    observations = []
    for row in rows:
        if (not isinstance(row, list) or len(row) != 7 or type(row[0]) is not int or not 0 <= row[0] < len(devices)
                or row[1] is not None and not isinstance(row[1], str)
                or row[2] is not None and not isinstance(row[2], str)
                or row[3] is not None and (type(row[3]) not in (int, float) or not math.isfinite(row[3]) or row[3] < 1)
                or type(row[4]) is not int or not 0 <= row[4] < len(sources)
                or type(row[5]) is not int or row[5] < 1 or type(row[6]) is not int or row[6] < 0):
            return unavailable
        observations.append(row[:])
    return {"available": True, "schema_version": 1, "model_version": "1.5.1", "columns": columns,
            **{key: source.get(key) for key in ("customer_identity", "parent_run_id", "export_run_id", "source_manifest_sha256", "static_manifest_sha256", "start_utc", "end_utc")},
            "device_ids": devices[:], "source_files": sources, "observations": observations,
            "summary": {"retained_static_observations": len(observations)},
            "flag_definitions": {key: value for key, value in (source.get("flag_definitions") or {}).items()
                                 if str(key) in {"1", "2", "4"} and isinstance(value, str)}
            if isinstance(source.get("flag_definitions"), dict) else {},
            "limitations": [value for value in source.get("limitations", []) if isinstance(value, str)]
            if isinstance(source.get("limitations"), list) else []}


def render_pm_dashboard(result: dict, pm_raw_export: dict) -> str:
    """Render a separate PM workspace; the ordinary customer report is unchanged."""
    workspace = dict(result)
    workspace["_pm_workspace"] = True
    workspace["_rd_workspace"] = False
    workspace["pm_raw_export"] = pm_raw_export
    return render_dashboard(workspace)


def render_rd_dashboard(result: dict, raw_export: dict) -> str:
    """Render the internal RD report with the shared portable evidence tools."""
    workspace = dict(result)
    workspace["_pm_workspace"] = False
    workspace["_rd_workspace"] = True
    workspace["pm_raw_export"] = raw_export
    return render_dashboard(workspace)


def render_dashboard(result: dict) -> str:
    """Return a self-contained HTML report; all customer-provided values are data."""
    data = _clean({key: result.get(key, {}) if key in {"summary", "window", "rules", "data_quality", "dashboard"}
                   else result.get(key, []) if key in {"devices", "action_candidates", "peripheral_incidents", "connection_incidents", "limitations", "requirements_assessment"}
                   else result.get(key, "") for key in (
        "customer_name", "generated_at_utc", "export_status", "summary", "window", "rules", "data_quality",
        "dashboard", "devices", "action_candidates", "peripheral_incidents", "connection_incidents", "limitations",
        "requirements_assessment")})
    reboot = result.get("reboot_history")
    data["reboot_history"] = _clean({key: reboot.get(key) for key in
        ("available", "window", "summary", "quality", "events", "latest_by_device", "limitations")}) if isinstance(reboot, dict) else {"available": False, "events": []}
    periods = result.get("metric_periods")
    data["metric_periods"] = _clean({key: periods.get(key) for key in
        ("schema_version", "available", "periods", "peripheral_incidents_full_window", "limitations")}) if isinstance(periods, dict) else {"available": False}
    connections = result.get("connection_history")
    data["connection_history"] = {"available": False, "event_id": 2100, "events": []}
    if isinstance(connections, dict) and connections.get("available") is True and connections.get("event_id") == 2100:
        rows = connections.get("events")
        valid = (isinstance(rows, list) and type(connections.get("retained_event_count")) is int
                 and connections["retained_event_count"] == len(rows)
                 and all(isinstance(row, dict) and isinstance(row.get("device_id"), str) and row["device_id"]
                         and type(row.get("connected")) is bool for row in rows))
        if result.get("customer_identity") and connections.get("customer_identity") != result["customer_identity"]:
            valid = False
        catalog = result.get("pm_raw_export")
        if isinstance(catalog, dict) and catalog.get("run_id") and connections.get("export_run_id") != catalog["run_id"]:
            valid = False
        try:
            bounds = []
            for key in ("start_utc", "end_utc"):
                source_time = datetime.fromisoformat(str(connections[key]).replace("Z", "+00:00"))
                bounds.append(source_time)
                if source_time.tzinfo is None:
                    valid = False
                expected = (result.get("window") or {}).get(key)
                if expected and source_time != datetime.fromisoformat(str(expected).replace("Z", "+00:00")):
                    valid = False
            if bounds[0] >= bounds[1]:
                valid = False
        except (ValueError, KeyError, TypeError):
            valid = False
        if valid:
            data["connection_history"] = _clean({key: connections.get(key) for key in
                ("available", "event_id", "customer_identity", "export_run_id", "source_manifest_sha256", "start_utc", "end_utc", "retained_event_count", "sampling_weighted_rows")})
            events = []
            for row in rows:
                item = {"device_id": row["device_id"], "connected": row["connected"]}
                for key in ("last_update_utc", "logged_at_utc"):
                    item[key] = row.get(key) if isinstance(row.get(key), str) else None
                for key in ("operation_id", "source_path", "raw_message", "sql_result_tuple_text"):
                    item[key] = row.get(key) if isinstance(row.get(key), str) else ""
                for key in ("lastUpdate", "item_count"):
                    value = row.get(key)
                    item[key] = value if type(value) in (str, int, float) else None
                item["source_line_number"] = row.get("source_line_number") if type(row.get("source_line_number")) is int else None
                events.append(item)
            data["connection_history"]["events"] = _clean(events)
    data["connectivity_evidence"] = _clean(_connectivity_evidence(result.get("connectivity_evidence"), result, data["connection_history"]))
    data["static_occurrences"] = _clean(_static_occurrences(result.get("static_occurrences"), result, data["connection_history"]))
    if isinstance(result.get("static_inventory"), dict):
        inventory = result["static_inventory"]
        data["static_inventory"] = _clean({key: inventory[key] for key in ("available", "summary", "quality") if key in inventory})
    history = result.get("device_status_history")
    if isinstance(history, dict):
        # Full observations are downloadable as CSV. Embedding the smaller complete
        # change ledger keeps large 30-day reports usable in an offline browser.
        data["device_status_history"] = _clean({
            "available": bool(history.get("available")),
            "state_changes": history.get("state_changes", []),
            "initial_observations": history.get("initial_observations", list(history.get("first_by_device", {}).values()) if isinstance(history.get("first_by_device"), dict) else []),
            "latest_by_device": history.get("latest_by_device", {}),
            "summary": history.get("summary", {}), "quality": history.get("quality", {}),
            "limitations": history.get("limitations", []),
            "criteria_policy": history.get("criteria_policy", {}),
            "policy_context": history.get("policy_context", history.get("criteria_policy", history.get("policy", {}))),
            "criteria_evidence": history.get("criteria_evidence", {}),
            "consecutive_replay": history.get("consecutive_replay", {}),
            "observation_count": len(history.get("observations", [])) if isinstance(history.get("observations"), list) else None,
        })
    else:
        data["device_status_history"] = {"available": False, "state_changes": [], "latest_by_device": {}, "summary": {}, "quality": {}}
    pm_workspace = result.get("_pm_workspace") is True
    rd_workspace = result.get("_rd_workspace") is True
    if pm_workspace or rd_workspace:
        data["pm_raw_export"] = _pm_catalog(result.get("pm_raw_export"))
        if (data["pm_raw_export"].get("available") and result.get("customer_identity")
                and data["pm_raw_export"].get("customer_identity") != result["customer_identity"]):
            data["pm_raw_export"] = {"available": False}
        data["pm_context_available"] = result.get("pm_context_available") is not False
        if rd_workspace:
            data["workspace_kind"] = "rd"
        data["mongodb_comparison"] = _pm_mongodb_comparison(result.get("mongodb_comparison"), data["pm_raw_export"], result.get("customer_identity"))
        ai_summary = _workspace_ai_summary(result.get("ai_summary"))
        if ai_summary is not None:
            data["ai_summary"] = ai_summary
        if "pm_available_evidence" in result:
            provided = result.get("pm_available_evidence")
            allowed = _PM_EVIDENCE_FILES | {name for name, _ in _RD_EVIDENCE_DOWNLOADS} if rd_workspace else _PM_EVIDENCE_FILES
            data["pm_available_evidence"] = sorted({name for name in provided if isinstance(name, str) and name in allowed}) if isinstance(provided, list) else []
    summary = data.get("summary") or {}
    quality = data.get("data_quality") or {}
    window = data.get("window") or {}
    customer = html.escape(str(data.get("customer_name") or "Customer"))
    conflicts = summary.get("conflicting_connection_intervals", quality.get("connection_intervals_with_conflicting_telemetry", 0)) or 0
    intervals = summary.get("connection_offline_episodes", 0) or 0
    weighted = quality.get("sampling_weighted_rows", 0) or 0
    sampling = (f"Sampling detected in {_n(weighted)} exported readings." if quality.get("sampling_detected")
                else "Complete capture of device transmissions is not proven.")
    warning = (f"{sampling} Saved V1.4 reference: {_n(conflicts)} of {_n(intervals)} recorded disconnected-state intervals contain dynamic readings. "
               "These intervals are evidence to review, not confirmed physical outages. A complete retained export does not prove physical availability.")
    if data.get("export_status") != "complete":
        warning = "Partial export: the report may omit records. " + warning
    report_dates = html.escape(f"{_date(window.get('report_start_utc'))} — {_date(window.get('end_utc'))}")
    export_dates = html.escape(f"{_date(window.get('start_utc'))} — {_date(window.get('end_utc'))}")
    cards = "".join([
        _card("Devices with Dynamic Data this week", _n(summary.get("report_devices")), "Observed devices; full inventory not assumed"),
        _card("Peripheral fault episodes · report week", _n(summary.get("peripheral_fault_episodes")), "Fault / disconnection episodes in the report week", "amber"),
        _card("Possible reboot events" if data["reboot_history"].get("available") else "Runtime counter decreases",
              _n(summary.get("possible_restarts")),
              "Report-week event candidates; inference, not command proof" if data["reboot_history"].get("available") else "Legacy report-week diagnostic; not a reboot-event count", "teal"),
        _card("Retained dynamic readings", _n(summary.get("records_used")), "All exported history, not only the report week"),
    ])
    template, script, style = _HTML, _SCRIPT, _STYLE
    if pm_workspace or rd_workspace:
        template = _pm_template(template, data["pm_raw_export"], data["pm_context_available"], data.get("pm_available_evidence"),
                                audience="rd" if rd_workspace else "pm", ai_summary_available="ai_summary" in data,
                                connection_history_available=data["connection_history"].get("available") is True)
        initial_page = "overview" if rd_workspace and data["pm_context_available"] else "pmraw"
        script = _pm_script(script, initial_page=initial_page)
        style += _PM_STYLE
        if not data["pm_context_available"]:
            style += (".page:not(#page-pmraw):not(#page-connectivity){display:none!important}#page-connectivity>:not(#connection-history-ledger){display:none!important}.metric-period-panel{display:none!important}"
                      if data["connection_history"].get("available") is True else ".page:not(#page-pmraw){display:none!important}")
    replacements = {"STYLE": style, "SCRIPT": script, "CUSTOMER": customer,
                    "VERSION": html.escape(DASHBOARD_VERSION),
                    "REPORT_DATES": report_dates, "EXPORT_DATES": export_dates,
                    "GENERATED": html.escape(_date(data.get("generated_at_utc"))),
                    "WARNING": html.escape(warning), "CARDS": cards, "DATA": _safe_json(data)}
    return re.sub(r"__(STYLE|SCRIPT|CUSTOMER|VERSION|REPORT_DATES|EXPORT_DATES|GENERATED|WARNING|CARDS|DATA)__",
                  lambda match: replacements[match.group(1)], template)


_STYLE = r"""
:root{--navy:#102f50;--navdeep:#092342;--blue:#2361d9;--ink:#19354e;--sub:#5b7088;--line:#dce5ef;--bg:#f3f6fa;--teal:#078879;--amber:#94600c;--red:#ad3e43;--radius:13px}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}button,input,select{font:inherit}button,a,input,select,summary{touch-action:manipulation}button{cursor:pointer}button:focus-visible,a:focus-visible,summary:focus-visible,input:focus-visible,select:focus-visible,[tabindex]:focus-visible{outline:3px solid #6da4ff;outline-offset:3px}button{border:0;background:none;color:inherit}a{color:#1e57b9;text-underline-offset:3px}p,h1,h2,h3{margin:0}h1{font-size:29px;line-height:1.2;letter-spacing:-.8px;color:var(--navy)}h2{font-size:17px;letter-spacing:-.3px;color:var(--navy)}h3{font-size:15px;color:var(--navy)}small{font-size:12px}.top{background:var(--navy);color:#fff;position:sticky;top:0;z-index:20;box-shadow:0 3px 14px #0923421a}.topin{max-width:1480px;margin:auto;display:flex;align-items:center;gap:22px;padding:14px 28px;flex-wrap:wrap}.brand{display:flex;align-items:center;gap:13px;color:#fff;white-space:nowrap}.brand b{font-size:24px;letter-spacing:-1.3px;color:#84d3ed}.brand span{border-left:1px solid #ffffff44;padding-left:13px;font-size:14px;font-weight:600}.nav{display:flex;gap:3px;border-radius:10px;background:var(--navdeep);padding:3px;border:1px solid #ffffff24;flex-wrap:wrap}.nav button{color:#cdddf0;padding:7px 11px;border-radius:7px;font-size:12.5px;font-weight:600;white-space:nowrap}.nav button[aria-current=page]{background:#2c5987;color:white;box-shadow:inset 0 0 0 1px #ffffff28}.nav button:hover{background:#346190;color:white}.offline{margin-left:auto;font-size:11px;color:#c2d6eb;display:flex;align-items:center;gap:6px;white-space:nowrap}.dot{width:6px;height:6px;border-radius:50%;background:#5ccbb1}.print{color:#e1ebf7;border:1px solid #ffffff35;padding:5px 9px;border-radius:7px;font-size:12px}.wrap{max-width:1450px;margin:auto;padding:28px}.heading{display:flex;gap:20px;align-items:flex-start;justify-content:space-between;margin-bottom:20px;flex-wrap:wrap}.heading p{margin-top:8px;color:var(--sub);font-size:13px}.eyebrow{font-size:10.5px;font-weight:750;letter-spacing:1.2px;text-transform:uppercase;color:var(--sub)}.heading .eyebrow{display:block;margin-bottom:7px;color:var(--blue)}.periods{min-width:310px;max-width:500px;border:1px solid var(--line);background:#fff;border-radius:10px;padding:11px 14px;display:grid;gap:7px}.periods div{display:grid;grid-template-columns:98px 1fr;gap:8px;font-size:11.5px;color:var(--sub)}.periods b{color:var(--navy);font-size:12px}.notice{border:1px solid #ecd5aa;border-left:4px solid #b98020;background:#fff8eb;color:#79531d;border-radius:10px;padding:12px 15px;margin-bottom:20px;font-size:12.5px;line-height:1.6}.notice strong{display:block;font-size:13px;margin-bottom:2px}.notice a{color:#79531d;font-weight:650}.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-bottom:20px}.kpi{background:#fff;border:1px solid var(--line);border-radius:var(--radius);padding:18px 20px;min-width:0;box-shadow:0 2px 4px #19396005;border-top:3px solid #5989e9;display:grid;gap:8px}.kpi strong{font-size:34px;line-height:1.15;letter-spacing:-1px;color:var(--navy);font-variant-numeric:tabular-nums}.kpi.amber{border-top-color:#cc9b49}.kpi.teal{border-top-color:#48a99d}.kfoot{font-size:11.5px;color:var(--sub);line-height:1.5}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;margin:20px 0}.panel{background:#fff;border:1px solid var(--line);border-radius:var(--radius);padding:20px;min-width:0;box-shadow:0 2px 4px #19396005}.panel+.panel.stack{margin-top:18px}.ptitle{display:flex;align-items:center;justify-content:space-between;gap:15px;margin-bottom:6px;flex-wrap:wrap}.desc{color:var(--sub);font-size:12.5px;line-height:1.6;margin:5px 0 14px}.insight{background:white;border:1px solid var(--line);border-radius:var(--radius);display:grid;grid-template-columns:minmax(210px,24%) 1fr;overflow:hidden;margin-bottom:20px}.keysum{background:#fff5e3;color:#87550c;border-left:4px solid #b98226;padding:19px 23px;display:flex;flex-direction:column;justify-content:center;gap:5px}.keysum small{font-size:10px;font-weight:750;letter-spacing:1.2px;text-transform:uppercase}.keysum strong{font-size:32px;line-height:1.1;letter-spacing:-1px}.keysum span{font-size:12px}.insight-text{padding:19px 25px;align-self:center}.insight-text strong{display:block;font-size:18px;color:var(--navy);margin-bottom:5px;letter-spacing:-.3px}.insight-text p{color:#526b83;font-size:13px;max-width:100ch}.pill,.badge{display:inline-flex;align-items:center;border-radius:999px;font-size:10.5px;font-weight:650;line-height:1.4;padding:4px 8px;white-space:nowrap;background:#edf3fb;color:#335a88}.badge.amber{background:#fff2d8;color:#855610}.badge.red{background:#fff0ef;color:#a34241}.badge.teal,.badge.met{background:#eaf7f3;color:#08776a}.badge.blocked{background:#fff0ee;color:#a04342}.badge.partial{background:#fff3df;color:#875913}.badge.not_applicable{background:#edf1f5;color:#5b6e81}.seg{display:inline-flex;gap:2px;background:#f0f4f8;border:1px solid var(--line);padding:3px;border-radius:8px}.seg button{padding:4px 9px;font-size:11.5px;border-radius:5px;color:var(--sub)}.seg button[aria-pressed=true]{background:white;color:#2456a4;box-shadow:0 1px 3px #16385b16;font-weight:650}.plot{min-height:220px}.plot svg{display:block;width:100%;height:auto;overflow:visible}.plot svg text{font-family:inherit;fill:#687d93;font-size:10px}.plot .hit{cursor:pointer}.plot .hit:hover circle,.plot .hit:focus-visible circle{r:5;stroke-width:2}.chart-readout{font-size:11.5px;color:var(--sub);min-height:24px;margin-top:8px;display:flex;gap:10px;flex-wrap:wrap;align-items:center}.legend{display:flex;gap:14px;align-items:center;flex-wrap:wrap;font-size:11px;color:var(--sub);margin-top:3px}.legend i{width:18px;border-top:3px solid #2461d9;display:inline-block;margin-right:5px}.empty{padding:38px 15px;border:1px dashed var(--line);border-radius:9px;text-align:center;color:var(--sub);font-size:12px;margin-top:16px}.actionlist{display:grid;gap:10px;margin-top:15px}.action{display:grid;grid-template-columns:28px minmax(140px,24%) 1fr auto;gap:12px;align-items:start;border-bottom:1px solid #edf1f6;padding:8px 0 14px}.action:last-child{border-bottom:0;padding-bottom:0}.rank{border-radius:8px;width:25px;height:25px;display:grid;place-items:center;background:#eef4ff;color:#235bbe;font-weight:700;font-size:12px}.action strong{font-size:12.5px;color:var(--navy)}.action p{font-size:12px;color:var(--sub);margin-top:3px}.device-link{color:#245eb8;font-weight:650;text-align:left;padding:0;overflow-wrap:anywhere;text-decoration:underline;text-decoration-color:#b6cdf1;text-underline-offset:3px;font-size:12px}.subtle{color:var(--sub);font-size:11px}.textbtn{color:#235dc0;font-weight:650;font-size:12px;padding:5px 0}.workflow{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:16px}.step{background:#f7f9fc;border:1px solid #e5ebf3;border-radius:10px;padding:14px}.step .num{font-size:11px;color:var(--blue);font-weight:750;letter-spacing:1px}.step h3{margin:7px 0 5px;font-size:13px}.step p{font-size:11.5px;color:var(--sub)}.filters{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:17px 0 12px}.filters input,.filters select,.metricselect{background:#fff;border:1px solid #d2dfed;color:var(--ink);padding:8px 10px;border-radius:8px;font-size:12px}.filters input{min-width:220px;flex:1}.filters label{font-size:11px;color:var(--sub);display:flex;align-items:center;gap:6px}.tablewrap{overflow:auto;max-height:610px;border:1px solid #e3eaf3;border-radius:9px;margin-top:14px}table{border-collapse:collapse;width:100%;font-size:12px;font-variant-numeric:tabular-nums}th{text-align:left;background:#f4f7fb;color:#58718b;font-size:10px;letter-spacing:.4px;text-transform:uppercase;font-weight:700;position:sticky;top:0;z-index:2}td,th{padding:11px 12px;border-bottom:1px solid #e8eef5;vertical-align:top;white-space:nowrap}td:first-child{white-space:normal;min-width:165px}td.wrapcell{white-space:normal;min-width:210px;max-width:420px;line-height:1.55}tbody tr:hover{background:#f7faff}th button{font:inherit;color:inherit;padding:0;white-space:nowrap}td small{display:block;font-size:10.5px;color:var(--sub);margin-top:3px}td.num{text-align:right}th.num{text-align:right}.fold{border-top:1px solid var(--line);padding-top:13px;margin-top:16px}.fold summary{cursor:pointer;font-size:12px;color:#245cb7;font-weight:650}.fold[open] summary{margin-bottom:12px}.fold p,.fold li{font-size:12px;color:var(--sub);line-height:1.65}.fold ul{padding-left:18px}.bars{display:grid;gap:14px;margin-top:20px}.barrow{display:grid;grid-template-columns:minmax(130px,37%) 1fr 40px;gap:10px;align-items:center}.barrow .device-link{font-size:11px}.track{height:8px;background:#edf2f8;border-radius:5px;overflow:hidden}.fill{height:100%;background:#6092e9;border-radius:5px}.barvalue{font-size:12px;text-align:right;font-weight:650}.statline{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:15px;margin:18px 0}.statline>div{border-left:3px solid #d5e4fa;padding-left:13px}.statline small{display:block;color:var(--sub);font-size:11px}.statline b{display:block;margin-top:3px;font-size:23px;color:var(--navy);letter-spacing:-.6px}.qualitygrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:17px}.qualitytile{background:#f6f9fc;padding:14px;border-radius:9px;border:1px solid #e5ebf4}.qualitytile b{display:block;font-size:14px;margin-bottom:4px}.qualitytile span{font-size:11.5px;color:var(--sub)}.requirement{padding:17px 0;border-bottom:1px solid #e9eef4}.requirement:last-child{border-bottom:0}.requirement .ptitle{justify-content:flex-start;gap:10px}.requirement p{color:var(--sub);font-size:12px;margin-top:6px;line-height:1.6}.requirement a{font-size:11px}.downloadgrid{display:flex;flex-wrap:wrap;gap:8px;margin-top:15px}.download{padding:8px 11px;border:1px solid #cfdced;border-radius:8px;text-decoration:none;font-size:12px;background:#fff;color:#235bb1;font-weight:600}.download:hover{background:#edf4ff}.footer{padding-top:26px;display:flex;justify-content:space-between;gap:15px;font-size:11px;color:#73869a;flex-wrap:wrap}.page[hidden]{display:none}.sectionlabel{margin:24px 0 12px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:1.1px;color:#5e7893}.contentlist{list-style:none;padding:0;margin:12px 0 0}.contentlist li{padding:10px 0;border-bottom:1px solid #edf1f6;color:var(--sub);font-size:12px}.contentlist li:last-child{border:0}.dialog{width:min(1100px,calc(100vw - 30px));max-height:92vh;overflow:auto;border:1px solid #d7e3f0;border-radius:16px;padding:0;color:var(--ink);background:var(--bg);box-shadow:0 24px 90px #0b294744}.dialog::backdrop{background:#102f5077}.dialog-head{padding:20px 24px;background:white;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:start;gap:20px;position:sticky;top:0;z-index:5}.dialog-head h2{font-size:20px;overflow-wrap:anywhere}.dialog-head p{font-size:12px;color:var(--sub);margin-top:4px}.close{background:#edf2f8;border-radius:8px;width:32px;height:32px;font-size:22px;flex-shrink:0;line-height:1}.dialog-body{padding:20px 24px}.facts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:15px 0}.fact{padding:13px 14px;background:#fff;border:1px solid var(--line);border-radius:9px}.fact small{display:block;color:var(--sub);font-size:10.5px}.fact b{font-size:17px;display:block;margin-top:3px}.conflictbar{display:flex;height:12px;background:#e8eef5;border-radius:7px;overflow:hidden;margin:18px 0 9px}.conflictbar span{background:#d4a455;height:100%}.conflictbar span+span{background:#84a7de}.number{font-variant-numeric:tabular-nums}.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}.danger{color:#a74440}.muted{color:var(--sub)}.js-error{background:#fff0ec;color:#913b31;border:1px solid #efc6ba;padding:16px;border-radius:9px;margin:15px}.report-tag{display:inline-block;font-size:10px;color:#087b70;background:#e9f7f2;padding:3px 8px;border-radius:20px;margin-left:8px}
@media(max-width:1160px){.topin{gap:13px;padding:13px 22px}.brand span{display:none}.offline{display:none}.nav button{padding:7px 9px}.wrap{padding:23px}.action{grid-template-columns:25px minmax(130px,25%) 1fr}.action>.textbtn{display:none}}
@media(max-width:850px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.grid{grid-template-columns:1fr}.workflow{grid-template-columns:repeat(2,minmax(0,1fr))}.qualitygrid{grid-template-columns:repeat(2,minmax(0,1fr))}.topin{justify-content:space-between}.nav{order:3;flex-basis:100%;justify-content:space-between}.nav button{flex:1}.heading{gap:15px}.periods{max-width:none;min-width:0;width:100%}.insight{grid-template-columns:minmax(175px,28%) 1fr}.keysum,.insight-text{padding:17px}.facts{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){.wrap{padding:18px 13px}.topin{padding:10px 13px;gap:9px}.nav{gap:1px}.nav button{font-size:10px;padding:6px 5px}.brand b{font-size:22px}.print{font-size:11px}.heading h1{font-size:24px}.periods div{grid-template-columns:76px 1fr;font-size:10px}.kpis{gap:10px}.kpi{padding:14px 13px;gap:7px}.kpi strong{font-size:29px}.eyebrow{font-size:9px;letter-spacing:.7px}.kfoot{font-size:10.5px}.insight{grid-template-columns:1fr}.keysum{display:grid;grid-template-columns:1fr auto;align-items:center;gap:5px;padding:13px 15px}.keysum small{grid-column:1/-1}.keysum strong{font-size:28px}.keysum span{font-size:11px}.insight-text{padding:14px 15px}.insight-text strong{font-size:16px}.panel{padding:16px 13px}.workflow{gap:8px}.step{padding:12px}.statline{gap:8px}.statline b{font-size:20px}.qualitygrid{grid-template-columns:1fr}.action{grid-template-columns:24px 1fr;gap:9px}.action>div:nth-child(3){grid-column:2}.filters input{min-width:100%;width:100%}.filters label{flex:1;min-width:130px}.filters select{width:100%;max-width:220px}.barrow{grid-template-columns:minmax(110px,42%) 1fr 30px}.dialog-body{padding:15px}.dialog-head{padding:16px}.dialog-head h2{font-size:17px}.facts{gap:8px}.fact{padding:10px}.fact b{font-size:15px}.notice{font-size:11px}.legend{gap:10px}}
@media print{.top,.filters,.seg,.textbtn,.print,.dialog{display:none!important}.wrap{padding:0;max-width:none}.page[hidden]{display:block!important}.page{break-before:page}.page:first-of-type{break-before:auto}.panel,.kpi,.insight{box-shadow:none;break-inside:avoid}.tablewrap{max-height:none;overflow:visible}body{background:#fff;font-size:11px}.footer{font-size:9px}.plot{min-height:0}.notice{font-size:10px}.grid{grid-template-columns:1fr 1fr}.kpis{grid-template-columns:repeat(4,1fr)}}
"""


_STYLE += "\n.brand .dashboard-version{font-size:14px;font-weight:600;margin-left:-5px}.brand .dashboard-version::before{content:'\u00b7';margin-right:8px}@media(max-width:1160px){.brand .dashboard-version{font-size:12px;margin-left:0;border-left:1px solid #ffffff44;padding-left:10px}.brand .dashboard-version::before{content:none}}\n"


_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'">
<title>__CUSTOMER__ · Device health | inefi</title><style>__STYLE__</style></head><body>
<header class="top"><div class="topin"><div class="brand"><b>inefi</b><span>Device health</span><small class="dashboard-version" aria-label="Dashboard version __VERSION__">__VERSION__</small></div>
<nav class="nav" aria-label="Report sections"><button data-page="overview" aria-current="page">Overview</button><button data-page="connectivity">Connectivity</button><button data-page="peripherals">Peripherals</button><button data-page="status">Health status</button><button data-page="devices">Devices</button><button data-page="evidence">Evidence &amp; scope</button></nav>
<span class="offline"><i class="dot"></i>Saved customer report</span><button class="print" id="print">Print / PDF</button></div></header>
<main class="wrap"><div class="heading"><div><span class="eyebrow">Customer device intelligence</span><h1>__CUSTOMER__ <span class="muted">/</span> Device health</h1><p>Find recurring issues, inspect the evidence, and decide what to check next.</p></div>
<div class="periods"><div><b>Report week</b><span>__REPORT_DATES__</span></div><div><b>Export history</b><span>__EXPORT_DATES__</span></div></div></div>
<section class="metric-period-panel" aria-label="Metric time range"><label for="metric-period-filter">Statistics period <select id="metric-period-filter"><option value="report_week">Report week</option><option value="full_window" disabled>Full export · unavailable</option></select></label><p id="metric-period-range" class="metric-period-range"></p><p id="metric-period-scope" class="desc">Changes dynamic reading counts, peripheral episodes, inferred reboot events, CPU and temperature statistics, and their daily charts. Connection intervals, event counts, runtime observations and telemetry gaps also follow the selected range. Count-reduction candidates and recommendations also follow the selected range, using an independent earlier reference where needed. Other daily charts and Health status retain the full saved history; current SQL metadata retains its snapshot time.</p></section>
<aside class="notice" aria-label="Data quality notice"><strong>Data quality notice</strong><span id="global-data-quality-message">__WARNING__</span> <button class="textbtn" data-page="evidence">Review evidence &amp; scope →</button></aside>
<noscript><p class="notice">Interactive sections need JavaScript. Read <a href="report.md">report.md</a> or download the CSV files alongside this report.</p></noscript>
<section class="page" id="page-overview" aria-label="Overview"><div id="overview-kpis" class="kpis">__CARDS__</div><aside id="scope-summary" class="notice" hidden></aside>
<section class="insight"><div class="keysum"><small id="focus-period">Report-week focus</small><strong id="focus-count">Review</strong><span>devices with peripheral fault episodes</span></div><div class="insight-text"><strong>Start with recurring peripheral issues</strong><p id="focus-copy">Use the action list to identify a device and peripheral, then confirm local conditions before dispatch. Recorded disconnected states need additional validation.</p></div></section>
<section class="panel"><div class="ptitle"><h2>What to check first</h2><button class="textbtn" data-page="devices">Explore all devices →</button></div><p class="desc" id="top-actions-scope">Prioritized candidates use the selected period. These are suggested checks, not root-cause diagnoses.</p><div id="top-actions" class="actionlist"></div></section>
<div class="grid"><section class="panel"><div class="ptitle"><h2>Observed fleet over time</h2><select id="fleet-metric" class="metricselect" aria-label="Fleet chart metric"><option value="reporting_devices">Reporting devices</option><option value="dynamic_records">Dynamic readings</option><option value="connection_events">Connection events</option></select></div><p class="desc">Daily observed records. The shaded area marks the report week; missing coverage stays blank.</p><div id="fleet-chart" class="plot"></div></section><section class="panel"><div class="ptitle"><h2>Peripheral status readings</h2><span class="badge">Samples, not incidents</span></div><p class="desc">Daily non-healthy state samples show when to investigate. Repeated readings can belong to one episode.</p><div id="peripheral-chart" class="plot"></div></section></div>
<section class="panel"><div class="ptitle"><h2>From observations to customer action</h2><button class="textbtn" data-page="evidence">Requirements coverage →</button></div><div class="workflow"><article class="step"><span class="num">01 / OBSERVE</span><h3>Know the reporting fleet</h3><p>Retained readings and connection events establish what was seen. Missing inventory limits the population.</p></article><article class="step"><span class="num">02 / UNDERSTAND</span><h3>Find recurring patterns</h3><p>Compare the report week with earlier observations. Keep missing readings and unknown states explicit.</p></article><article class="step"><span class="num">03 / PRIORITIZE</span><h3>Inspect specific devices</h3><p>Review recurring peripheral faults and count changes, with device-level evidence and suggested checks.</p></article><article class="step"><span class="num">04 / VERIFY</span><h3>Measure the outcome</h3><p>Confirm actions and recovery with operation history. Time saved needs a support-effort baseline.</p></article></div></section><section class="panel stack"><div class="ptitle"><h2>Actions and time saved</h2><span class="badge blocked">Outcome evidence needed</span></div><p class="desc">Reset success, avoided site visits and support time saved are unavailable from this export. Add confirmed operation outcomes and a support-effort baseline before claiming savings.</p></section></section>
<section class="page" id="page-connectivity" aria-label="Connectivity" hidden><section class="insight"><div class="keysum"><small>Evidence consistency</small><strong id="conflict-pct">—</strong><span>of recorded intervals need validation</span></div><div class="insight-text"><strong>Recorded disconnected states are not confirmed outages</strong><p>Dynamic readings can arrive during a disconnected-state interval. Check event timing, delivery and planned shutdowns before making an availability or dispatch decision.</p></div></section><div class="grid"><section class="panel"><h2>Saved V1.4 connection-event assessment</h2><p id="connection-period-range" class="desc"></p><p id="connection-fleet-duration-note" class="desc"></p><div id="connection-stats" class="statline"></div><div id="conflict-bar" class="conflictbar" aria-hidden="true"></div><div class="legend"><span><i style="border-color:#d4a455"></i>Conflicting dynamic readings</span><span><i style="border-color:#84a7de"></i>No observed conflict; still an estimate</span></div><p class="desc" id="connection-note"></p><details class="fold"><summary>How connection intervals are interpreted</summary><p>Intervals use explicit connection states and the reported event timestamp when valid, otherwise the processing/log timestamp. Bounds are clipped to the selected range and a retained prior event can seed its initial state. Repeated identical states are collapsed. Missing transitions, delayed messages and trace sampling can distort the estimated bounds. A gap in dynamic telemetry is never treated as an outage.</p></details></section><section class="panel"><h2>Saved business-hours assessment</h2><div id="business-hours"></div><p class="desc">This saved assessment requires confirmed store mapping, timezone and opening hours. For a browser-only review, use the <a href="#connection-history-review-schedule">editable UTC review schedule in the connectivity timeline</a>; its example hours do not replace confirmed store metadata.</p><div class="downloadgrid"><a id="connection-evidence-download" class="download" href="connection_incidents.csv" download>Report-week connection evidence CSV ↓</a></div></section></div><section class="panel"><div class="ptitle"><h2>Saved V1.4 device connection assessment</h2><span class="badge amber">Review before dispatch</span></div><div id="connection-table"></div></section></section>
<section class="page" id="page-peripherals" aria-label="Peripheral health" hidden><div id="peripheral-kpis" class="kpis"></div><div class="grid"><section class="panel"><h2>Recurring fault / disconnection episodes</h2><p class="desc" id="peripheral-ranks-period">Devices ranked by observed report-week episodes. Select a device to inspect the named peripherals.</p><div id="peripheral-ranks" class="bars"></div></section><section class="panel"><h2>What these patterns tell you</h2><ul class="contentlist"><li><strong>Recurring fault:</strong> inspect the specific peripheral, cabling and power. Basic state reporting does not identify root cause.</li><li><strong>Unknown state:</strong> validate integration and reporting before treating it as a physical fault.</li><li><strong>Lower observed count:</strong> compare with expected equipment and intentional removal. A historical mode is an observed baseline, not a verified inventory.</li></ul><details class="fold"><summary>Episode and baseline method</summary><p>Consecutive faulty observations are grouped into an episode. A state change, missing peripheral reading or long observation gap ends the observed episode. Duration is an observed span, not proof of uninterrupted failure. Shortages must persist under the configured rules before becoming candidates.</p></details></section></div><section class="panel"><div class="ptitle"><h2>Peripheral episode evidence</h2><select id="peripheral-category" class="metricselect" aria-label="Peripheral episode category"><option value="fault">Fault / disconnection</option><option value="unknown">Unknown states</option><option value="all">All recorded episodes</option></select></div><p class="desc" id="peripheral-table-period">The first 150 matching episodes are shown; download the CSV for the complete evidence.</p><div id="peripheral-table"></div><div class="downloadgrid metric-period-downloads"></div><div class="downloadgrid"><a id="peripheral-episodes-download" class="download" href="peripheral_incidents.csv" download>Report-week peripheral episodes CSV ↓</a></div></section><section class="panel stack" id="count-reduction-panel"><div class="ptitle"><h2>Peripheral count-reduction candidates</h2><span class="badge" id="count-reduction-count"></span></div><p class="desc" id="count-reduction-scope"></p><aside class="notice" id="count-reference-notice"></aside><p class="desc">The first 150 candidate episodes are shown. Whole-run readings may include observations before the selected range. An observed reduction is not proof that physical equipment is missing.</p><div id="count-reduction-table"></div><div id="count-actions-downloads" class="downloadgrid"></div></section></section>
<section class="page" id="page-status" aria-label="Recorded device health status" hidden><aside class="notice"><strong>Recorded states, not reconstructed causes</strong>This ledger uses the full saved export history, not only the report week. Sampling and missing logs mean only retained observations and observed state differences are available. A first retained observation is not a change from UNKNOWN. Correlated CPU or peripheral metrics are context, never proof of why the backend chose a status.</aside><div id="status-kpis" class="kpis"></div><section class="panel"><div class="ptitle"><h2>Recorded health-status history</h2><span id="status-record-count" class="badge"></span></div><p class="desc" id="status-scope">GOOD, WARNING, ERROR and UNKNOWN are backend-recorded states. Current dashboard thresholds are not used to reconstruct historic status decisions.</p><div id="status-summary-note"></div><div id="status-policy-summary"></div><details class="fold"><summary>Reason evidence categories</summary><ul class="contentlist"><li><strong>Explicit log reason:</strong> the final-status log includes a direct reason.</li><li><strong>Recorded criterion evidence:</strong> criterion results were recorded for the matched operation. They are evidence, not proof of the unique aggregate cause.</li><li><strong>Confirmed policy comparison:</strong> measurements are compared with the policy confirmed for this period. Prior criterion state and occurrence counters may be missing.</li><li><strong>Metrics context only:</strong> measurements were retained without a logged criterion result.</li></ul></details><div class="filters"><input id="status-search" type="search" placeholder="Search device, label, reason or operation" aria-label="Search status history"><label>Recorded state <select id="status-state-filter"><option value="">All states</option><option>GOOD</option><option>WARNING</option><option>ERROR</option><option>UNKNOWN</option></select></label><label>Observation <select id="status-kind-filter"><option value="">All observations</option><option value="observed_change">Observed change</option><option value="initial_observation">First retained observation</option></select></label><label>Cause evidence <select id="status-cause-filter"><option value="">All evidence</option><option value="explicit_log_reason">Explicit log reason</option><option value="recorded_criterion_result">Recorded criterion evidence</option><option value="confirmed_template_comparison">Confirmed policy comparison</option><option value="correlated_metrics_only">Metrics context only</option><option value="not_recorded">Cause not logged</option></select></label><label>Sequence replay <select id="status-replay-filter"><option value="">All changes / observations</option><option value="likely">Likely contributors</option><option value="possible">Possible contributors</option><option value="unresolved">Unresolved / unavailable</option></select></label><label>Order <select id="status-order"><option value="newest">Newest first</option><option value="oldest">Oldest first</option></select></label></div><div id="status-table"></div><div class="filters"><span id="status-pagination" class="subtle"></span><button id="status-prev" class="textbtn">← Previous</button><button id="status-next" class="textbtn">Next →</button></div><div id="status-downloads" class="downloadgrid"></div><details class="fold"><summary>What a recorded change can establish</summary><p>A change compares consecutive retained final-status observations for one device. Missing intermediate observations can conceal other transitions. The recorded time is the log timestamp, not a guaranteed exact physical or policy-change time. Event2000 contains metrics before the final status is chosen and is not used as a final-state record. Exact cause is shown only when an explicit final-status log reason exists. Recorded criterion logs and confirmed policy comparisons are shown as separate evidence; missing prior state and occurrence counters remain explicit.</p></details></section></section>
<section class="page" id="page-devices" aria-label="Device explorer" hidden><section class="panel"><div class="ptitle"><h2>Device explorer</h2><span class="badge" id="device-count"></span></div><p class="desc">Search, filter or sort the table, then select a device for its evidence and suggested checks. Filters apply to this table; fleet headline totals remain unchanged.</p><div class="filters"><input id="device-search" type="search" placeholder="Search device, label, group or model" aria-label="Search devices"><label>Group <select id="group-filter"><option value="">All groups</option></select></label><button id="clear-filters" class="textbtn">Clear filters</button></div><div id="device-table"></div><div class="downloadgrid metric-period-downloads"></div><div class="downloadgrid"><a class="download" href="device_summary.csv" download>All device observations CSV ↓</a></div></section><div class="sectionlabel">Workload, runtime and reboot evidence</div><section class="panel"><div class="ptitle"><h2>Workload, temperature and machine runtime</h2><span class="badge" id="cpu-rule-status">Thresholds not supplied</span></div><p class="desc">CPU percentiles summarize observed workload. Optional dashboard review rules are separate from the backend health policy shown in Health status. Runtime is the machine's reported running duration in seconds.</p><div id="runtime-stats" class="statline"></div><p id="runtime-period-summary" class="desc"></p></section><div class="grid"><section class="panel"><div class="ptitle"><h2>CPU usage over time</h2><span class="badge">Daily p95</span></div><p id="cpu-stat-summary" class="desc"></p><div id="cpu-chart" class="plot" aria-describedby="cpu-stat-summary"></div></section><section class="panel"><div class="ptitle"><h2>Temperature over time</h2><span class="badge">Daily p95</span></div><p id="temperature-stat-summary" class="desc"></p><div id="temperature-chart" class="plot" aria-describedby="temperature-stat-summary"></div></section></div><section class="panel stack"><h2 id="restart-ranking-title">Report-week reboot candidates</h2><p class="desc">Recalculated event candidates use uptime-sequence evidence. They do not prove a reset command, a physical outage or saved support time. The full-history ledger is below.</p><div id="restart-ranks" class="bars"></div></section><section class="panel stack" id="reboot-ledger"><div class="ptitle"><h2 id="reboot-ledger-title">Reboot evidence · report week</h2><span id="reboot-record-count" class="badge">Ledger unavailable</span></div><p id="reboot-window" class="desc"></p><aside class="notice"><strong>Inferred events, not command confirmation</strong>Boot estimates come from retained machine-uptime sequences. They do not prove a reboot command, successful reset, exact physical reboot time or device availability. Late readings, duplicates, clock changes and observation gaps must be considered.</aside><div id="reboot-summary"></div><div class="filters"><input id="reboot-search" type="search" placeholder="Search DeviceID, name or explanation" aria-label="Search reboot evidence"><label>Device <select id="reboot-device-filter"><option value="">All devices</option></select></label><label>Assessment <select id="reboot-assessment-filter"><option value="">All assessments</option></select></label><label>Time scope <select id="reboot-scope-filter"><option value="selected">Selected period · timed checks</option><option value="event_time_unknown">Unknown-time diagnostics · full history</option><option value="outside_window">Outside-export diagnostics</option></select></label><label>Confidence <select id="reboot-confidence-filter"><option value="">All confidence levels</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option><option value="unresolved">Unresolved</option></select></label><button id="reboot-clear-filters" class="textbtn">Clear filters</button></div><div id="reboot-table"></div><div class="filters"><span id="reboot-pagination" class="subtle"></span><button id="reboot-prev" class="textbtn">← Previous</button><button id="reboot-next" class="textbtn">Next →</button></div><div id="reboot-downloads" class="downloadgrid"></div></section></section>
<section class="page" id="page-evidence" aria-label="Evidence and requirements scope" hidden><section class="panel"><div class="ptitle"><h2>Requirements coverage</h2><span class="badge" id="requirements-count"></span></div><p class="desc">What the saved evidence supports today, what remains partial, and which customer inputs are needed. A status describes analytical coverage, not completion of a customer action.</p><div id="requirements-list"></div></section><section class="panel stack"><h2>Data quality at a glance</h2><div id="quality-tiles" class="qualitygrid"></div><div id="quality-warnings"></div><details class="fold"><summary>Interpretation and method details</summary><ul id="limitations-list"></ul><p id="rules-copy"></p></details><details class="fold"><summary>Report and export scope</summary><p>The seven-day customer report uses the latest part of the saved export. Earlier observations provide a baseline; they do not establish expected inventory or healthy behavior. The full export contains all customer devices with retained matching records. Group-scoped and enrollment requirements need independent inventory metadata.</p><p>Static metadata is supplied by a separate, bound DataType0 supplement. Its machine name and product model may be shown with source and observation time; the dynamic CSV package remains unchanged. Group mapping and enrollment dates require explicit inventory metadata. Software-version checks, support effort and command outcomes need additional sources.</p></details></section><section class="panel stack"><h2>Download the supporting evidence</h2><p class="desc">Files alongside this offline dashboard. The readable report and CSVs remain available without an internet connection.</p><div class="downloadgrid"><a class="download" href="report.md" download>Readable report ↓</a><a class="download" href="device_summary.csv" download>Devices CSV ↓</a><a class="download" href="peripheral_incidents.csv" download>Peripheral episodes CSV ↓</a><a class="download" href="connection_incidents.csv" download>Connection intervals CSV ↓</a><a class="download" href="field_catalog.csv" download>Field coverage CSV ↓</a><a class="download" href="analysis.json" download>Analysis JSON ↓</a><a class="download" href="data_quality.json" download>Data quality JSON ↓</a><a class="download" href="device_inventory.csv" download>Device inventory CSV ↓</a><a class="download" href="device_inventory.json" download>Inventory provenance JSON ↓</a><a class="download" href="static_field_catalog.csv" download>Static field coverage CSV ↓</a></div></section></section>
<footer class="footer"><span>inefi · Customer device health · Saved report, no live network requests</span><span>Generated __GENERATED__ · Times shown in UTC</span></footer></main>
<dialog id="device-dialog" class="dialog" aria-labelledby="device-dialog-title"><div class="dialog-head"><div><span class="eyebrow">Device evidence</span><h2 id="device-dialog-title"></h2><p id="device-dialog-subtitle"></p></div><button id="close-dialog" class="close" aria-label="Close device details">×</button></div><div id="device-dialog-body" class="dialog-body"></div></dialog><div id="live" class="sr" aria-live="polite"></div>
<script id="report-data" type="application/json">__DATA__</script><script>__SCRIPT__</script></body></html>"""


_SCRIPT = r"""
(()=>{'use strict';
const R=JSON.parse(document.getElementById('report-data').textContent),S=R.summary||{},Q=R.data_quality||{},W=R.window||{},D=Array.isArray(R.devices)?R.devices:[],A=Array.isArray(R.action_candidates)?R.action_candidates:[],P=Array.isArray(R.peripheral_incidents)?R.peripheral_incidents:[],C=Array.isArray(R.connection_incidents)?R.connection_incidents:[],roll=R.dashboard?.daily_rollup||[];
const H=R.device_status_history||{},statusSourceRows=[...(Array.isArray(H.state_changes)?H.state_changes:[]),...(Array.isArray(H.initial_observations)?H.initial_observations:[])];
const $=id=>document.getElementById(id),num=v=>typeof v==='number'&&Number.isFinite(v),nf=(v,d=0)=>num(v)?v.toLocaleString('en-GB',{maximumFractionDigits:d}):'Unavailable',pct=v=>num(v)?nf(v,1)+'%':'Unavailable',temp=v=>num(v)&&v>=-273.15?nf(v,1)+' °C':'Unavailable',dur=v=>!num(v)?'Unavailable':v>=86400?nf(v/86400,1)+' days':v>=3600?nf(v/3600,1)+' h':v>=60?nf(v/60,1)+' min':nf(v)+' s',minutes=v=>num(v)?dur(v*60):'Unavailable',short=id=>String(id||'Unknown device').split('-')[0],deviceName=d=>d?.device_name||d?.label||short(d?.device_id),group=d=>d?.group_name||'Group not supplied';
function dt(v,withTime=false){const d=new Date(v);if(!v||Number.isNaN(d.getTime()))return'Not supplied';return new Intl.DateTimeFormat('en-GB',{day:'numeric',month:'short',...(withTime?{hour:'2-digit',minute:'2-digit'}:{}),timeZone:'UTC'}).format(d)+(withTime?' UTC':'')}
function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined&&text!==null)n.textContent=String(text);return n}function append(n,...kids){kids.flat().forEach(k=>{if(k!==null&&k!==undefined)n.append(k?.nodeType?k:document.createTextNode(String(k)))});return n}function clear(n){n.replaceChildren();return n}function badge(text,tone=''){return el('span','badge '+tone,text)}function empty(n,text){append(clear(n),el('div','empty',text))}function deviceButton(id,label){const b=el('button','device-link',String(id||'Unknown device'));if(label&&label!==id)b.title=String(label);b.type='button';b.addEventListener('click',()=>openDevice(id));return b}function title(text,desc){const f=document.createDocumentFragment();append(f,el('h3','',text));if(desc)append(f,el('p','desc',desc));return f}function table(headers,rows){const box=el('div','tablewrap'),t=el('table'),thead=el('thead'),tr=el('tr');headers.forEach(h=>append(tr,el('th','',h)));append(thead,tr);append(t,thead);const body=el('tbody');rows.forEach(cells=>{const row=el('tr');cells.forEach((value,i)=>{const td=el('td',i>0&&typeof value==='string'&&value.length>60?'wrapcell':'');append(td,value??'Unavailable');append(row,td)});append(body,row)});if(!rows.length){const td=el('td','muted','No matching observations.');td.colSpan=headers.length;append(body,append(el('tr'),td))}append(t,body);return append(box,t)}
function showPage(page){if(!$('page-'+page))return;document.querySelectorAll('.page').forEach(n=>n.hidden=n.id!=='page-'+page);document.querySelectorAll('.nav button').forEach(n=>{if(n.dataset.page===page)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current')});$('live').textContent=page+' section opened';window.scrollTo({top:0,behavior:'instant'})}document.querySelectorAll('[data-page]').forEach(b=>b.addEventListener('click',()=>showPage(b.dataset.page)));$('print').addEventListener('click',()=>window.print());
function actionsList(node,actions,limit=6){clear(node);if(!actions.length)return empty(node,'No action candidates were produced from the available evidence. This does not establish that every device is healthy.');actions.slice(0,limit).forEach((a,i)=>{const row=el('article','action'),identity=el('div'),copy=el('div');append(identity,deviceButton(a.device_id,deviceName(D.find(d=>d.device_id===a.device_id))),el('p','',a.group_name||'Group not supplied'));append(copy,el('strong','',a.issue),el('p','',a.evidence),el('p','',a.suggested_action));const view=el('button','textbtn','Inspect →');view.addEventListener('click',()=>openDevice(a.device_id));append(row,el('span','rank',i+1),identity,copy,view);append(node,row)})}
function chart(node,rows,series,caption,options={}){rows=rows.map(r=>r.coverage_known===false?Object.assign({},r,...series.map(s=>({[s.key]:null}))):r);clear(node);const usable=rows.some(r=>series.some(s=>num(r[s.key])));if(!rows.length||!usable)return empty(node,'No valid daily readings are available for this chart. Missing data is not plotted as zero.');const svgNS='http://www.w3.org/2000/svg',svg=document.createElementNS(svgNS,'svg'),width=720,height=240,left=54,right=18,top=18,bottom=34,base=height-bottom,highs=rows.flatMap(r=>series.map(s=>r[s.key]).filter(num)),max=Math.max(1,...highs)*1.12,min=options.allowNegative?Math.min(0,...highs):0,span=max-min||1,X=i=>left+(width-left-right)*i/Math.max(1,rows.length-1),Y=v=>base-(v-min)/span*(base-top);svg.setAttribute('viewBox',`0 0 ${width} ${height}`);svg.setAttribute('role','img');svg.setAttribute('aria-label',caption+'; daily UTC observations. Keyboard focus on chart points for details.');const titleNode=document.createElementNS(svgNS,'title');titleNode.textContent=caption;svg.append(titleNode);function se(tag,attrs,text){const n=document.createElementNS(svgNS,tag);Object.entries(attrs||{}).forEach(([k,v])=>n.setAttribute(k,String(v)));if(text!==undefined)n.textContent=text;return n}let reportIndex=rows.findIndex(r=>r.date_utc>=String(W.report_start_utc||'').slice(0,10));if(reportIndex>=0){const edge=Math.max(left,X(reportIndex)-(width-left-right)/Math.max(1,rows.length-1)/2);svg.append(se('rect',{x:edge,y:8,width:width-right-edge,height:base-8,rx:5,fill:'#eef8f5'}));svg.append(se('text',{x:width-right-5,y:17,'text-anchor':'end',style:'fill:#4d8d80;font-size:9px'},'REPORT WEEK'))}for(let i=0;i<=4;i++){const v=min+(max-min)*i/4,y=Y(v);svg.append(se('line',{x1:left,y1:y,x2:width-right,y2:y,stroke:'#e1e9f2','stroke-dasharray':'3 4'}));svg.append(se('text',{x:left-8,y:y+3,'text-anchor':'end'},Math.abs(v)>=1000?nf(v/1000,1)+'k':nf(v,max<20?1:0)))}const readout=el('div','chart-readout','Select or focus a point to inspect a UTC day.');series.forEach(s=>{let path='';rows.forEach((row,i)=>{if(!num(row[s.key]))return;path+=(i>0&&num(rows[i-1][s.key])?'L':'M')+X(i)+','+Y(row[s.key])+' '});svg.append(se('path',{d:path,fill:'none',stroke:s.color,'stroke-width':2.5,'stroke-linejoin':'round','stroke-linecap':'round'}));rows.forEach((row,i)=>{const v=row[s.key];if(!num(v))return;const g=se('g',{class:'hit',tabindex:0,role:'button','aria-label':dt(row.date_utc)+' · '+s.label+' '+(s.format||nf)(v)}),circle=se('circle',{cx:X(i),cy:Y(v),r:rows.length>20?2.5:3.5,fill:'white',stroke:s.color,'stroke-width':1.8}),hit=se('rect',{x:X(i)-8,y:Y(v)-9,width:16,height:18,fill:'transparent'});append(g,hit,circle);const t=se('title',{},dt(row.date_utc)+' · '+s.label+': '+(s.format||nf)(v));g.append(t);const inspect=()=>{readout.textContent=dt(row.date_utc)+' UTC · '+series.map(p=>p.label+': '+(num(row[p.key])?(p.format||nf)(row[p.key]):'Not observed')).join('  /  ')+(row.period_start_utc&&row.period_end_utc?' · '+metricPeriodExactDate(row.period_start_utc)+' to '+metricPeriodExactDate(row.period_end_utc)+' (end exclusive)':'')};g.addEventListener('mouseenter',inspect);g.addEventListener('focus',inspect);g.addEventListener('click',inspect);g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();inspect()}});svg.append(g)})});const labelStep=Math.max(1,Math.ceil(rows.length/7));rows.forEach((row,i)=>{if(i%labelStep===0||i===rows.length-1)svg.append(se('text',{x:X(i),y:height-10,'text-anchor':i===0?'start':i===rows.length-1?'end':'middle'},dt(row.date_utc)))});append(node,svg);const legend=el('div','legend');series.forEach(s=>{const label=el('span'),line=el('i');line.style.borderColor=s.color;append(label,line,s.label);append(legend,label)});append(node,legend,readout)}
function ranking(node,key,color='#6092e9',filter=d=>true){clear(node);const rows=metricPeriodDevices().filter(filter).filter(d=>num(d[key])&&d[key]>0).sort((a,b)=>b[key]-a[key]).slice(0,8),max=rows[0]?.[key]||1;if(!rows.length)return empty(node,'No candidates in the selected-period observations.');rows.forEach(d=>{const track=el('div','track'),fill=el('div','fill');fill.style.width=Math.max(2,d[key]/max*100)+'%';fill.style.background=color;append(track,fill);append(node,append(el('div','barrow'),deviceButton(d.device_id,deviceName(d)),track,el('span','barvalue',nf(d[key]))))})}
function fact(label,value){return append(el('div','fact'),el('small','',label),el('b','',value))}function stat(node,label,value){append(node,append(el('div'),el('small','',label),el('b','',value)))}
function renderOverview(){
 setupMetricPeriodSelector();renderMetricPeriodOverview();
 const req=Array.isArray(R.requirements_assessment)?R.requirements_assessment:[],gaps=req.filter(row=>row.status==='partial'||row.status==='blocked'),scope=clear($('scope-summary'));
 scope.hidden=!gaps.length;if(gaps.length){append(scope,el('strong','','Original request coverage is not yet fulfilled'),gaps.length+' of '+req.length+' requirement areas remain partial or need more evidence. The retained-record export is available; group scope, inventory, static data and outcome evidence must be assessed separately. ');const button=el('button','textbtn','Review coverage →');button.addEventListener('click',()=>showPage('evidence'));append(scope,button)}
 const metrics={reporting_devices:'Reporting devices',dynamic_records:'Dynamic readings',connection_events:'Connection events'},fleet=()=>{const key=$('fleet-metric').value;chart($('fleet-chart'),roll,[{key,label:metrics[key],color:'#2765df'}],metrics[key])};
 if(!fleetMetricSetup){$('fleet-metric').addEventListener('change',fleet);fleetMetricSetup=true}fleet();
 chart($('peripheral-chart'),roll,[{key:'peripheral_error_samples',label:'Error',color:'#b95456'},{key:'peripheral_disconnected_samples',label:'Disconnected',color:'#d59a34'},{key:'peripheral_unknown_samples',label:'Unknown',color:'#8c81b9'}],'Peripheral status sample counts');
}
function renderConnectivity(){
 const summary=metricPeriodConnectivitySummary(),devices=metricPeriodDevices(),intervals=summary.connection_offline_episodes,conflicts=summary.conflicting_connection_intervals,label=metricPeriodLabel().toLowerCase(),usable=metricPeriodConnectivityAvailable()||selectedMetricPeriod==='report_week';
 ['connection-stats','conflict-bar','business-hours','connection-table'].forEach(id=>clear($(id)));
 $('connection-period-range').textContent=metricPeriodRange();$('connection-fleet-duration-note').textContent='Combined observation-window span: '+fleetDeviceMinutes(summary.observation_device_minutes)+' across '+nf(devices.length)+' devices. Fleet durations sum device time across those devices; they are not one period’s wall-clock duration or confirmed physical downtime.';$('conflict-pct').textContent=num(intervals)&&intervals>0&&num(conflicts)?pct(conflicts/intervals*100):'Unavailable';
 [['Recorded intervals · '+label,nf(intervals)],['With conflicting readings · '+label,nf(conflicts)],['Connection events · '+label,nf(summary.connection_records_used)],['Recorded disconnected span · '+label,fleetDeviceMinutes(summary.estimated_offline_minutes)],['Known connection minutes · '+label,fleetDeviceMinutes(summary.known_connection_minutes)],['Unknown connection minutes · '+label,fleetDeviceMinutes(summary.unknown_connection_minutes)],['Telemetry gaps · '+label,nf(summary.unobserved_gap_count)],['Unobserved telemetry time · '+label,fleetDeviceMinutes(summary.unobserved_gap_minutes)]].forEach(([name,value])=>stat($('connection-stats'),name,value));
 if(num(intervals)&&intervals>0&&num(conflicts)){const one=el('span'),two=el('span');one.style.width=Math.max(0,Math.min(100,conflicts/intervals*100))+'%';two.style.width=Math.max(0,Math.min(100,(intervals-conflicts)/intervals*100))+'%';append($('conflict-bar'),one,two)}
 $('connection-note').textContent=usable?nf(conflicts)+' / '+nf(intervals)+' '+label+' intervals have dynamic telemetry inside their clipped bounds. Connection-event counts use the reported event timestamp when valid, otherwise the log timestamp. A prior retained event can seed the range; time before the first known event stays unknown. These are evidence bounds, not confirmed physical outages.':'Selected-period connection/runtime statistics are unavailable in this saved analysis; weekly evidence is not reused as full-period evidence.';
 const businessDevices=devices.filter(device=>num(device.business_hours_offline_minutes));if(num(summary.business_hours_offline_minutes))append($('business-hours'),fact('Business-hours overlap · '+label,fleetDeviceMinutes(summary.business_hours_offline_minutes)));else append($('business-hours'),el('div','empty','Unavailable for the complete selected population: confirmed store mapping, local timezone and opening hours are needed.'));
 if(businessDevices.length)append($('business-hours'),fact('Devices with calculable overlap · '+label,nf(businessDevices.length)),el('p','desc','Overlap follows selected recorded-state bounds and supplied opening hours. Conflicts still require validation.'));
 if(!usable)empty($('connection-table'),'Connection evidence is unavailable for this selected period.');else{const rows=devices.filter(device=>(device.connection_offline_episodes||0)>0||(device.unknown_connection_minutes||0)>0||(device.connection_records_used||0)>0).sort((a,b)=>(b.conflicting_connection_intervals||0)-(a.conflicting_connection_intervals||0));append($('connection-table'),table([...deviceIdentityHeaders(),'Recorded intervals','Conflicting intervals','Recorded disconnected span','Connection events','Known connection minutes','Unknown connection minutes','Business-hours overlap','Telemetry gaps','Unobserved telemetry time'],rows.map(device=>[...deviceIdentityCells(device),nf(device.connection_offline_episodes),badge(nf(device.conflicting_connection_intervals),(device.conflicting_connection_intervals||0)>0?'amber':''),minutes(device.estimated_offline_minutes),nf(device.connection_records_used),minutes(device.known_connection_minutes),minutes(device.unknown_connection_minutes),minutes(device.business_hours_offline_minutes),nf(device.unobserved_gap_count),minutes(device.unobserved_gap_minutes)])))}
 renderMetricPeriodQualityNotice(summary);if(typeof renderConnectionHistory==='function')renderConnectionHistory();
}
function renderPeripherals(){
 const holder=clear($('peripheral-kpis')),summary=metricPeriod().summary,label=metricPeriodLabel().toLowerCase();
 [['Peripheral fault episodes · '+label,summary.peripheral_fault_episodes,'Observed error / disconnected runs per peripheral','amber'],['Unknown-state episodes · '+label,summary.peripheral_unknown_episodes,'Reporting state needs validation',''],['Count-reduction candidates · '+label,metricPeriodCountSummary().shortage_candidate_episodes,'Independent earlier reference required; unavailable is not zero','teal'],['Devices with fault episodes · '+label,metricPeriodDevices().filter(device=>(device.peripheral_fault_episodes||0)>0).length,'Select a device for its peripheral evidence','']].forEach(([name,value,note,tone])=>append(holder,append(el('article','kpi '+tone),el('span','eyebrow',name),el('strong','',nf(value)),el('span','kfoot',note))));
 ranking($('peripheral-ranks'),'peripheral_fault_episodes');
 const show=()=>{const category=$('peripheral-category').value,rows=metricPeriodIncidents().filter(row=>category==='all'||(category==='unknown'?row.category==='unknown':row.category!=='unknown')).slice(0,150);append(clear($('peripheral-table')),table([...deviceIdentityHeaders(),'Peripheral','Status','First observed','Observed span','Whole-run readings','Recovery observation'],rows.map(row=>{const peripheral=el('div','',String(row.peripheral_id||'ID unavailable')+(row.peripheral_model?' · '+row.peripheral_model:''));return[...deviceIdentityCells({device_id:row.device_id}),peripheral,badge(row.status||row.category||'Unknown',row.category==='unknown'?'':'amber'),dt(row.first_observed_utc,true),minutes(row.observed_span_minutes),nf(row.sample_count),row.recovery_observed?'Later healthy state observed':'Not observed / unresolved']})))};
 if(!peripheralCategorySetup){$('peripheral-category').addEventListener('change',show);peripheralCategorySetup=true}show();renderCountReductionPanel();
}
function renderRuntime(){
 renderRebootLedger();clear($('runtime-stats'));const rules=R.rules||{},configured=num(rules.cpu_usage_threshold)||num(rules.cpu_temperature_threshold),stats=metricPeriodCpuSummary(),series=metricPeriodCpuSeries(),label=metricPeriodLabel().toLowerCase();
 $('cpu-rule-status').textContent=configured?'Dashboard review thresholds applied':H.criteria_policy?.historical_policy_confirmed?'Backend policy confirmed; review thresholds unset':'Dashboard review thresholds unset';
 stat($('runtime-stats'),'Devices with valid temperature p95 · '+label,nf(stats.devices_with_cpu_temperature));
 stat($('runtime-stats'),REBOOT.available?'Possible reboot events · '+label:'Legacy uptime decreases · report week',nf(metricPeriod().summary.reboot_events));
 stat($('runtime-stats'),'New enrollments · report week',Q.devices_without_enrollment_date?'Enrollment dates unavailable':nf(S.newly_enrolled_devices));
 const runtime=metricPeriodConnectivitySummary();$('runtime-period-summary').textContent='Runtime observations · '+label+': '+nf(runtime.runtime_samples)+' valid readings across '+nf(runtime.devices_with_runtime)+' devices. Longest observed machine runtime: '+dur(runtime.max_uptime_seconds)+'. Samples follow source log time; machine uptimes are not added across devices.';
 const seriesNote=metricPeriodCpuAvailable()?nf(series.length)+' UTC days, with edge days clipped to the selected range. Percentiles use valid retained readings directly; they are not averages of daily or device percentiles.':'Selected-period daily CPU and temperature series are unavailable in this saved analysis. Full-period statistics never reuse weekly values.';
 $('cpu-stat-summary').textContent='CPU usage · '+label+': p95 '+pct(stats.cpu_usage_p95)+' / max '+pct(stats.cpu_usage_max)+'; '+nf(stats.cpu_usage_samples)+' valid readings across '+nf(stats.devices_with_cpu_usage)+' devices. '+seriesNote;
 $('temperature-stat-summary').textContent='Temperature · '+label+': p95 '+temp(stats.cpu_temperature_p95)+' / max '+temp(stats.cpu_temperature_max)+'; '+nf(stats.cpu_temperature_samples)+' valid readings across '+nf(stats.devices_with_cpu_temperature)+' devices. '+seriesNote;
 chart($('cpu-chart'),series,[{key:'cpu_usage_p95',label:'CPU usage p95',color:'#2765df',format:pct}],'Daily CPU usage p95 · '+metricPeriodRange());
 chart($('temperature-chart'),series,[{key:'cpu_temperature_p95',label:'Temperature p95',color:'#c07839',format:temp}],'Daily temperature p95 · '+metricPeriodRange(),{allowNegative:true});
 ranking($('restart-ranks'),'possible_restart_candidates','#42a89a');
}

let sortKey='peripheral_fault_episodes',sortDir=-1;function renderDeviceTable(){renderDeviceMetricGuide();const query=$('device-search').value.toLowerCase(),g=$('group-filter').value,rows=metricPeriodDevices().filter(d=>!query||[d.device_id,d.device_name,d.label,d.group_name,d.model,d.sql_registered_at,d.registered_at_sql].some(v=>String(v||'').toLowerCase().includes(query))).filter(d=>!g||(g==='__missing__'?!d.group_name:d.group_name===g)).sort((a,b)=>{const av=sortKey==='device_name'?a.device_name||a.label:sortKey==='sql_registered_at'?registrationStoredValue(deviceIdentityData(a)):a[sortKey],bv=sortKey==='device_name'?b.device_name||b.label:sortKey==='sql_registered_at'?registrationStoredValue(deviceIdentityData(b)):b[sortKey];return(num(av)&&num(bv)?av-bv:String(av??'').localeCompare(String(bv??'')))*sortDir});$('device-count').textContent=nf(rows.length)+' / '+nf(D.length)+' devices';const headers=DEVICE_IDENTITY_COLUMNS.map(pair=>pair.slice()).concat([['report_samples','Dynamic readings · '+metricPeriodLabel().toLowerCase()],['peripheral_fault_episodes','Peripheral fault episodes · '+metricPeriodLabel().toLowerCase()],['shortage_candidate_episodes','Count candidates · '+metricPeriodLabel().toLowerCase()],['cpu_usage_p95','CPU p95 / max · '+metricPeriodLabel().toLowerCase()],['cpu_temperature_p95','Temperature p95 / max · '+metricPeriodLabel().toLowerCase()],['latest_uptime_seconds','Latest runtime · '+metricPeriodLabel().toLowerCase()],['possible_restart_candidates','Reboot events · '+metricPeriodLabel().toLowerCase()],['estimated_boot_at_utc','Runtime boot estimate · '+metricPeriodLabel().toLowerCase()]]);const t=table(headers.map(([,label])=>label),rows.map(d=>{const id=el('div');append(id,deviceButton(d.device_id,deviceName(d)),metadataBadge(d));return[...deviceIdentityCells(d,{idNode:id}),nf(d.report_samples),nf(d.peripheral_fault_episodes),nf(d.shortage_candidate_episodes),pct(d.cpu_usage_p95)+' / '+pct(d.cpu_usage_max),temp(d.cpu_temperature_p95)+' / '+temp(d.cpu_temperature_max),dur(d.latest_uptime_seconds),nf(d.possible_restart_candidates||0),statusTime(d.estimated_boot_at_utc)]}));t.querySelectorAll('th').forEach((th,i)=>{const [key,label]=headers[i],button=el('button','',label+(sortKey===key?(sortDir===1?' ↑':' ↓'):' ↕'));button.setAttribute('aria-label','Sort by '+label);const help=$(({report_samples:'device-readings-help',peripheral_fault_episodes:'device-faults-help',cpu_usage_p95:'device-cpu-help',cpu_temperature_p95:'device-cpu-help',shortage_candidate_episodes:'device-count-help'})[key]);if(help){button.title=help.textContent;button.setAttribute('aria-describedby',help.id)}button.addEventListener('click',()=>{sortDir=sortKey===key?-sortDir:['device_id','device_name','model','group_name','sql_registered_at'].includes(key)?1:-1;sortKey=key;renderDeviceTable()});clear(th);append(th,button);if(sortKey===key)th.setAttribute('aria-sort',sortDir===1?'ascending':'descending')});append(clear($('device-table')),t)}
function setupDevices(){[...new Set(D.map(d=>d.group_name).filter(Boolean))].sort().forEach(g=>{const o=el('option','',g);o.value=g;$('group-filter').append(o)});if(D.some(d=>!d.group_name)){const o=el('option','','Group not supplied');o.value='__missing__';$('group-filter').append(o)};['device-search','group-filter'].forEach(id=>$(id).addEventListener(id==='device-search'?'input':'change',renderDeviceTable));$('clear-filters').addEventListener('click',()=>{['device-search','group-filter'].forEach(id=>$(id).value='');renderDeviceTable()});renderDeviceTable()}
function openDevice(id){const d=metricPeriodDevice(D.find(x=>x.device_id===id)||(H.latest_by_device?.[id]?{device_id:id}:null));if(!d)return;openDeviceId=id;const dialog=$('device-dialog'),body=clear($('device-dialog-body'));$('device-dialog-title').textContent=deviceName(d);$('device-dialog-subtitle').textContent=d.device_id+' · '+group(d);if((d.conflicting_connection_intervals||0)>0)append(body,el('aside','notice',nf(d.conflicting_connection_intervals)+' recorded disconnected-state intervals contain dynamic readings. Physical outage and exact duration are not confirmed.'));appendMetadataDetail(body,d);appendStatusDetail(body,id);appendRebootDetail(body,id);appendMetricPeriodRuntimeDetail(body,d);const facts=el('div','facts');[['Dynamic readings · '+metricPeriodLabel().toLowerCase(),nf(d.report_samples)],['Peripheral fault episodes · '+metricPeriodLabel().toLowerCase(),nf(d.peripheral_fault_episodes)],['CPU usage p95 / max · '+metricPeriodLabel().toLowerCase(),pct(d.cpu_usage_p95)+' / '+pct(d.cpu_usage_max)],['Valid CPU usage readings · '+metricPeriodLabel().toLowerCase(),nf(d.cpu_usage_samples)],['Temperature p95 / max · '+metricPeriodLabel().toLowerCase(),temp(d.cpu_temperature_p95)+' / '+temp(d.cpu_temperature_max)],['Valid temperature readings · '+metricPeriodLabel().toLowerCase(),nf(d.cpu_temperature_samples)],['CPU review-threshold episodes · '+metricPeriodLabel().toLowerCase(),nf(d.cpu_threshold_candidate_episodes)],[R.reboot_history?.available?'Possible reboot events · '+metricPeriodLabel().toLowerCase():'Legacy uptime decreases · report week',nf(d.possible_restart_candidates||0)]].forEach(([label,value])=>append(facts,fact(label,value)));append(body,facts);const checks=el('section','panel'),list=el('div','actionlist');append(checks,title('Recommended checks · '+metricPeriodLabel().toLowerCase(),'Selected-period retained evidence supports these review candidates; they are not a diagnosis.'),list);renderMetricPeriodActions(list,id,8);append(body,checks);const series=R.dashboard?.device_series?.[id]||[],cpuSeries=metricPeriodCpuSeries(id),plots=el('div','grid'),cpuPanel=el('section','panel'),cpuPlot=el('div','plot'),temperaturePanel=el('section','panel'),temperaturePlot=el('div','plot'),countPanel=el('section','panel'),countPlot=el('div','plot');append(cpuPanel,title('Daily CPU usage · '+metricPeriodLabel().toLowerCase(),'Valid retained readings in the selected range; edge-day bins are clipped to its exact UTC bounds.'),cpuPlot);append(temperaturePanel,title('Daily temperature · '+metricPeriodLabel().toLowerCase(),'Valid retained temperatures in the selected range. Missing readings remain blank.'),temperaturePlot);append(countPanel,title('Observed peripheral count · full saved history','Daily minimum and maximum retain the full export scope. These are observed counts, not verified inventory.'),countPlot);countPanel.style.gridColumn='1 / -1';append(plots,cpuPanel,temperaturePanel,countPanel);append(body,plots);chart(cpuPlot,cpuSeries,[{key:'cpu_usage_p95',label:'CPU usage p95',color:'#2765df',format:pct}],'Device daily CPU usage · '+metricPeriodRange());chart(temperaturePlot,cpuSeries,[{key:'cpu_temperature_p95',label:'Temperature p95',color:'#c07839',format:temp}],'Device daily temperature · '+metricPeriodRange(),{allowNegative:true});chart(countPlot,series,[{key:'peripheral_count_min',label:'Minimum',color:'#2a69d7'},{key:'peripheral_count_max',label:'Maximum',color:'#28a18f'}],'Device peripheral count range · full saved history');appendMetricPeriodPeripheralDetail(body,d);const observation=el('section','panel stack');append(observation,title('Identity and export observation bounds'),table(['Observation','Value'],[['Device name',metadataText(d,'device_name')],['Store / group',metadataText(d,'group_name')],['Device model',metadataText(d,'model')],['Registered date',registrationStoredValue(deviceIdentityData(d))||'Not available'],['First seen in export',dt(d.first_seen_utc,true)],['Last seen in export',dt(d.last_seen_utc,true)],['Observed baseline peripheral count',nf(d.peripheral_baseline_count)]]));append(body,observation);const incidents=metricPeriodIncidents().filter(p=>p.device_id===id).slice(0,60),evidence=el('section','panel stack');append(evidence,title('Peripheral episode evidence · '+metricPeriodLabel().toLowerCase(),'Up to 60 selected-period episodes for this device. Complete evidence is in the period-specific CSV.'),table(['Peripheral','Status','First observed','Observed span'],incidents.map(p=>[String(p.peripheral_id||'Unknown')+(p.peripheral_model?' · '+p.peripheral_model:''),p.status||p.category,dt(p.first_observed_utc,true),minutes(p.observed_span_minutes)])));append(body,evidence);if(!dialog.open)dialog.showModal();body.scrollTop=0;$('close-dialog').focus()}
$('close-dialog').addEventListener('click',()=>$('device-dialog').close());$('device-dialog').addEventListener('click',e=>{if(e.target===$('device-dialog')){const r=e.target.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.target.close()}});
function renderEvidence(){const requirements=Array.isArray(R.requirements_assessment)?R.requirements_assessment:[],labels={met:'Supported',partial:'Partly supported',blocked:'Needs more evidence',not_applicable:'Outside this report'};$('requirements-count').textContent=requirements.length?requirements.filter(x=>x.status==='met').length+' / '+requirements.length+' supported':'Assessment not supplied';if(!requirements.length)empty($('requirements-list'),'No saved requirements assessment was supplied. Missing assessment is not treated as completed coverage.');requirements.forEach(req=>{const item=el('article','requirement'),head=el('div','ptitle'),status=Object.hasOwn(labels,req.status)?req.status:'blocked';append(head,el('h3','',req.requirement||req.id||'Requirement'),badge(labels[status],status));append(item,head);if(req.evidence)append(item,el('p','',String(req.evidence)));if(req.gap)append(item,append(el('p'),el('strong','','Still needed: '),String(req.gap)));try{const url=new URL(req.source_url);if(url.protocol==='https:'){const link=el('a','','Requirement source ↗');link.href=url.href;link.target='_blank';link.rel='noopener noreferrer';append(item,el('p'),link)}}catch{}append($('requirements-list'),item)});const conflict=S.conflicting_connection_intervals||0,tiles=[['Exported record retrieval',R.export_status==='complete'?'Complete retained export':'Partial / unverified export','Retrieval completeness does not establish every original transmission.'],['Capture quality',Q.sampling_detected?'Sampling detected':'Complete capture not proven',nf(Q.sampling_weighted_rows||0)+' weighted rows; missing messages cannot be reconstructed.'],['Saved V1.4 connection consistency · report week',nf(conflict)+' conflicting intervals','Dynamic readings inside logged disconnected-state bounds require validation.'],['Store and inventory',nf(Q.device_metadata_count||0)+' metadata devices',nf(Q.devices_without_group_mapping||0)+' devices lack a group mapping.'],['Enrollment readiness',Q.devices_without_enrollment_date?'Enrollment dates missing':nf(S.newly_enrolled_devices)+' known new enrollments','Zero known new enrollments does not establish none occurred.'],['Saved business-hours assessment',Q.business_hours_metadata_present?'Hours supplied':'Opening hours missing','Use confirmed local opening hours and store timezone.']];tiles.forEach(([label,value,note])=>append($('quality-tiles'),append(el('div','qualitytile'),el('span','eyebrow',label),el('b','',value),el('span','',note))));const warnings=Array.isArray(Q.warnings)?Q.warnings:[];if(warnings.length){const list=el('ul','contentlist');warnings.forEach(w=>append(list,el('li','',w)));append($('quality-warnings'),list)}(Array.isArray(R.limitations)?R.limitations:[]).forEach(t=>append($('limitations-list'),el('li','',t)));const rules=R.rules||{};$('rules-copy').textContent='Analysis rules: expected reporting interval '+nf(rules.expected_interval_minutes)+' min; candidate persistence '+nf(rules.persistence_minutes)+' min. CPU usage threshold '+(num(rules.cpu_usage_threshold)?pct(rules.cpu_usage_threshold):'not configured')+'; temperature threshold '+temp(rules.cpu_temperature_threshold)+'.'}
try{renderOverview();renderConnectivity();renderPeripherals();renderRuntime();setupDevices();renderEvidence();renderStatus()}catch(error){const warning=el('div','js-error','Some interactive views could not be displayed. The saved CSV and JSON files remain available. '+String(error.message||''));document.querySelector('main').prepend(warning)}
})();
"""


_STATUS_SCRIPT = r"""
function normalizeStatus(row){
 const evidence=row&&typeof row.evidence==='object'&&row.evidence!==null?row.evidence:{},source=row?.source_ref||{};
 return {...row,device_id:String(row.device_id||''),current_status:String(row.current_status||'').toUpperCase(),
  previous_status:row.previous_status===null||row.previous_status===undefined?null:String(row.previous_status).toUpperCase(),
  change_kind:row.change_kind==='state_change'?'observed_change':row.change_kind,
  reason:String(row.reason||evidence.display_reason||evidence.explanation||evidence.explicit_reason||''),cause_basis:row.cause_basis||evidence.cause_basis||'not_recorded',
  metrics:row.metrics||evidence.metrics||{},source_event_id:row.source_event_id??row.event_id??source.event_id,
  operation_id:row.operation_id||source.operation_id||'',source_ref:source,evidence};
}
function statusTime(value){const d=new Date(value);return !value||Number.isNaN(d.getTime())?'Not recorded':new Intl.DateTimeFormat('en-GB',{year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',timeZone:'UTC'}).format(d)+' UTC'}
function statusBadge(value){const status=String(value||'').toUpperCase(),tone={GOOD:'teal',WARNING:'amber',ERROR:'red',UNKNOWN:''}[status];return badge(status||'Not recorded',tone||'')}
function statusReason(row){if(row.cause_basis==='explicit_log_reason')return String(row.evidence?.explicit_reason||row.reason||'Explicit reason text unavailable');if(row.cause_basis==='recorded_criterion_result')return row.reason||'Criterion results were logged for this operation; aggregate cause is not uniquely established.';if(row.cause_basis==='confirmed_template_comparison')return row.reason||'Recorded measurements were compared with the confirmed policy; prior state and occurrence counters remain unknown.';if(row.cause_basis==='correlated_metrics_only')return 'Measurements retained; criterion result was not logged.';return 'Cause not logged'}
function statusBasis(row){return ({explicit_log_reason:'Explicit log reason',recorded_criterion_result:'Recorded criterion evidence',confirmed_template_comparison:'Confirmed policy comparison',correlated_metrics_only:'Metrics context only',not_recorded:'Cause not logged'})[row.cause_basis]||'Cause not logged'}
function statusRows(){return statusSourceRows.filter(r=>r&&typeof r==='object').map(normalizeStatus).sort((a,b)=>String(a.logged_at_utc||'').localeCompare(String(b.logged_at_utc||'')))}
function statusDownloads(node,deviceId=''){
 if(!H.available)return;
 [['device_status_changes.csv','All observed status changes CSV ↓'],['device_status_observations.csv','All recorded status observations CSV ↓'],['device_status_quality.json','Status evidence quality JSON ↓']].forEach(([href,label])=>{const a=el('a','download',label);a.href=href;a.download='';append(node,a)});
 if(H.criteria_evidence&&typeof H.criteria_evidence==='object'&&Object.keys(H.criteria_evidence).length)[['device_criterion_events.csv','Recorded criterion events CSV ↓'],['device_criterion_quality.json','Criterion evidence quality JSON ↓']].forEach(([href,label])=>{const a=el('a','download',label);a.href=href;a.download='';append(node,a)});
 if(H.criteria_policy?.historical_policy_confirmed)[['criteria_template_policy.json','Confirmed policy JSON ↓']].forEach(([href,label])=>{const a=el('a','download',label);a.href=href;a.download='';append(node,a)});
 if(H.consecutive_replay&&typeof H.consecutive_replay==='object'&&Object.keys(H.consecutive_replay).length)[['health_consecutive_replay.csv','Consecutive-sequence replay CSV ↓'],['health_consecutive_replay_quality.json','Replay coverage quality JSON ↓']].forEach(([href,label])=>{const a=el('a','download',label);a.href=href;a.download='';append(node,a)});
 if(deviceId)append(node,el('span','subtle','Downloads contain the complete customer export; filter by this device ID.'));
}
function statusEvidence(row){
 const fold=el('details','fold'),list=el('ul','contentlist');fold.style.marginTop='0';fold.style.paddingTop='0';fold.style.borderTop='0';
 append(fold,el('summary','','View logged evidence'));
 [['Source event',row.source_event_id??'Not recorded'],['Operation',row.operation_id||'Not recorded'],['Source file',row.source_ref?.path||'Not recorded'],['Source line',row.source_ref?.line_number??'Not recorded']].forEach(([label,value])=>append(list,el('li','',label+': '+value)));
 append(fold,list);
 if(row.cause_basis==='explicit_log_reason'&&row.reason)append(fold,el('p','','Explicit message: '+row.reason));
 if(row.metrics&&typeof row.metrics==='object'&&Object.keys(row.metrics).length){
  append(fold,el('p','','Correlated metrics are context only; they do not establish why this state was chosen.'));
  const metrics=el('ul','contentlist');Object.entries(row.metrics).slice(0,30).forEach(([key,value])=>append(metrics,el('li','',key+': '+(value!==null&&typeof value==='object'?JSON.stringify(value):String(value??'Not recorded')))));append(fold,metrics);
 }else append(fold,el('p','','No correlated metrics were retained for this observation.'));
 appendCriterionEvidence(fold,row);appendReplayDetail(fold,row);if(!(Array.isArray(row.evidence?.criterion_results)&&row.evidence.criterion_results.length)&&!(Array.isArray(row.evidence?.template_comparisons)&&row.evidence.template_comparisons.length))append(fold,el('p','','No matched criterion result or confirmed policy comparison was retained for this observation.'));
 return fold;
}
function statusTable(rows,includeDevice=true){
 const headings=[...(includeDevice?deviceIdentityHeaders():[]),'Logged time','From','To','Likely contributors','Explanation','Cause evidence','Source evidence'];
 return table(headings,rows.map(row=>{
  const first=row.change_kind==='initial_observation',from=first?el('span','subtle','First retained observation; prior state not observed'):row.previous_status?statusBadge(row.previous_status):el('span','subtle','Prior state not recorded'),to=el('div');append(to,statusBadge(row.current_status));
  if(first)append(to,el('small','','Initial observation'));
  const reason=el('div','',statusReason(row));reason.style.whiteSpace='normal';reason.style.minWidth='180px';reason.style.maxWidth='340px';
  const device=D.find(d=>d.device_id===row.device_id),basis=badge(statusBasis(row),row.cause_basis==='explicit_log_reason'?'teal':'');
  return [...(includeDevice?deviceIdentityCells(device||{device_id:row.device_id}):[]),statusTime(row.logged_at_utc),from,to,replayContributorCell(row),reason,basis,statusEvidence(row)];
 }));
}
let statusPage=0;
function renderStatusLedger(reset=false){
 if(reset)statusPage=0;
 const search=$('status-search').value.toLowerCase(),state=$('status-state-filter').value,kind=$('status-kind-filter').value,cause=$('status-cause-filter').value,replay=$('status-replay-filter').value,order=$('status-order').value;
 const rows=statusRows().filter(row=>!state||row.current_status===state).filter(row=>!kind||row.change_kind===kind).filter(row=>!cause||row.cause_basis===cause).filter(row=>replayFilterMatch(row,replay)).filter(row=>{
  const d=D.find(d=>d.device_id===row.device_id);return !search||[row.device_id,d?.label,d?.group_name,statusReason(row),row.operation_id].some(v=>String(v||'').toLowerCase().includes(search));
 });
 if(order==='newest')rows.reverse();
 const size=100,pages=Math.max(1,Math.ceil(rows.length/size));statusPage=Math.min(statusPage,pages-1);
 append(clear($('status-table')),statusTable(rows.slice(statusPage*size,(statusPage+1)*size)));
 $('status-record-count').textContent=nf(rows.length)+' matching ledger entries';
 $('status-pagination').textContent=rows.length?nf(statusPage*size+1)+'–'+nf(Math.min(rows.length,(statusPage+1)*size))+' of '+nf(rows.length)+' entries · full export history':'No matching retained status entries';
 $('status-prev').disabled=statusPage===0;$('status-next').disabled=statusPage>=pages-1;
}
function renderStatus(){
 const all=statusRows(),latest=H.latest_by_device&&typeof H.latest_by_device==='object'?Object.values(H.latest_by_device).map(normalizeStatus):[],counts={GOOD:0,WARNING:0,ERROR:0,UNKNOWN:0};
 latest.forEach(row=>{if(Object.hasOwn(counts,row.current_status))counts[row.current_status]++});
 Object.entries(counts).forEach(([state,count])=>{const tile=el('article','kpi '+({GOOD:'teal',WARNING:'amber',ERROR:'amber',UNKNOWN:'blue'}[state]));append(tile,el('span','eyebrow','Latest recorded '+state),el('strong','',H.available?nf(count):'Unavailable'),el('span','kfoot','Latest retained state per observed device; not live status'));append($('status-kpis'),tile)});
 if(!H.available){empty($('status-table'),'Final health-status observations have not been exported for this customer. Dynamic telemetry and Event2000 metrics are not a substitute for recorded final states.');$('status-record-count').textContent='Not available';$('status-pagination').textContent='No saved final-status evidence';$('status-prev').disabled=true;$('status-next').disabled=true;return}
 if(H.quality?.export_status!=='complete')append($('status-summary-note'),el('aside','notice','Status-history coverage is partial or unverified. Counts and observed transitions may omit retained source records; do not interpret this ledger as a complete physical history.'));
 const changed=all.filter(row=>row.change_kind==='observed_change').length,summary=H.summary||{},observations=summary.observations??summary.observation_count??summary.valid_status_observations??H.observation_count;
 append($('status-summary-note'),el('p','desc',nf(changed)+' observed state changes across the saved history; '+nf(latest.length)+' devices have a latest retained status. '+(num(observations)?nf(observations)+' retained status observations are available in the CSV. ':'')+'First observations are labeled separately and are not counted as changes.'));
 if(Array.isArray(H.quality?.warnings)&&H.quality.warnings.length){const fold=el('details','fold'),list=el('ul','contentlist');append(fold,el('summary','','How to read this history / evidence limits'));H.quality.warnings.forEach(w=>append(list,el('li','',w)));append(fold,list);append($('status-summary-note'),fold)}
 renderStatusPolicy();statusDownloads($('status-downloads'));
 ['status-search','status-state-filter','status-kind-filter','status-cause-filter','status-replay-filter','status-order'].forEach(id=>$(id).addEventListener(id==='status-search'?'input':'change',()=>renderStatusLedger(true)));
 $('status-prev').addEventListener('click',()=>{statusPage--;renderStatusLedger()});$('status-next').addEventListener('click',()=>{statusPage++;renderStatusLedger()});renderStatusLedger();
}
function appendStatusDetail(body,id){
 const section=el('section','panel'),latest=H.latest_by_device?.[id]?normalizeStatus(H.latest_by_device[id]):null;
 append(section,title('Recorded device health status','Full export history. These are retained backend states; current dashboard thresholds do not reconstruct the historic decision.'));
 if(!H.available||!latest){append(section,el('p','desc','No retained final-status observation is available for this device. Missing evidence is not a recorded UNKNOWN state.'));append(body,section);return}
 const latestBox=el('div','facts');append(latestBox,fact('Latest retained state',latest.current_status||'Not recorded'),fact('Logged at',statusTime(latest.logged_at_utc)),fact('Cause evidence',statusBasis(latest)));append(section,latestBox,el('p','desc',statusReason(latest)));
 const latestEvidence=el('details','fold');append(latestEvidence,el('summary','','Latest status reason evidence'));appendCriterionEvidence(latestEvidence,latest);appendReplayDetail(latestEvidence,latest);append(section,latestEvidence);const rows=statusRows().filter(row=>row.device_id===id).reverse().slice(0,20);
 append(section,el('h3','','Most recent retained changes / first observation'));
 if(rows.length)append(section,statusTable(rows,false));else append(section,el('p','desc','No difference between retained final-state observations was found. This does not establish that the physical state never changed.'));
 const downloads=el('div','downloadgrid');statusDownloads(downloads,id);append(section,downloads);append(body,section);
}
"""

_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _STATUS_SCRIPT + "\nfunction renderEvidence(){")


_PM_STYLE = r"""
.pm-hero{display:flex;align-items:center;justify-content:space-between;gap:24px;padding:25px 27px;background:linear-gradient(115deg,#fff 55%,#eef5ff);border:1px solid var(--line);border-radius:var(--radius);box-shadow:0 2px 5px #19396006;margin-bottom:20px}.pm-hero h2{font-size:24px;letter-spacing:-.6px;margin:5px 0 8px;color:var(--navy)}.pm-hero p{margin:0;color:var(--sub);max-width:680px;font-size:13px}.pm-primary{display:inline-flex;align-items:center;justify-content:center;gap:9px;padding:12px 19px;border-radius:9px;background:var(--blue);color:#fff;font-weight:700;font-size:13px;text-decoration:none;white-space:nowrap;box-shadow:0 3px 8px #2361d92b}.pm-primary:hover{background:#174fc0}.pm-kpis{grid-template-columns:repeat(3,minmax(0,1fr))}.pm-catalog-note{display:flex;align-items:center;justify-content:space-between;gap:15px;color:var(--sub);font-size:11.5px;margin-top:12px}.pm-schema-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin-top:18px}.pm-schema-grid article{border-left:3px solid #d5e4fa;padding-left:14px}.pm-schema-grid h3{font-size:13px;margin:0 0 6px}.pm-schema-grid p{font-size:12px;color:var(--sub);margin:0;line-height:1.65}.pm-context-note{background:#f6f9fc;border:1px solid #e4ecf6;border-radius:9px;padding:14px 16px;margin-top:17px;color:var(--sub);font-size:12px}.pm-context-note strong{color:var(--ink)}.pm-device-download{border-color:#cdddF7;background:#f7faff}.pm-device-download .downloadgrid{margin-top:12px}.pm-row-download{font-size:11px;padding:5px 8px}.pm-device-id{font-size:11px;overflow-wrap:anywhere}.pm-format-tag{font-size:10px;color:#526b88;letter-spacing:.7px;text-transform:uppercase}.pm-unavailable{background:#f8fafc;border:1px dashed #c4d3e4;border-radius:10px;padding:24px;color:var(--sub)}.pm-unavailable strong{display:block;color:var(--ink);font-size:15px;margin-bottom:7px}.pm-owner-code{display:inline-block;margin-top:8px;padding:9px 12px;background:#edf2f8;border-radius:6px;color:#254768}.pm-readme{font-size:12px;font-weight:600;color:#245cb7}
@media(max-width:850px){.pm-hero{align-items:flex-start;flex-direction:column;padding:20px}.pm-schema-grid{grid-template-columns:1fr}.pm-kpis{grid-template-columns:repeat(3,minmax(0,1fr))}.pm-hero h2{font-size:22px}}
@media(max-width:560px){.pm-kpis{grid-template-columns:1fr}.pm-catalog-note{align-items:flex-start;flex-direction:column}.pm-primary{width:100%}.pm-hero{padding:18px}.pm-hero h2{font-size:21px}}
"""


_PM_HTML = r"""<section class="page" id="page-pmraw" aria-label="PM raw Dynamic Data workspace">
<section class="pm-hero"><div><span class="eyebrow">PM data workspace / full saved history</span><h2>Every device. Every retained reading.</h2><p>Download one CSV per device for your own analysis and customer reports. These files contain the recorded Dynamic Data, rather than weekly summaries or inferred health conclusions.</p></div><div id="pm-hero-download">__PM_PRIMARY__</div></section>
<div class="kpis pm-kpis">__PM_CARDS__</div>
__PM_GROUP_PANEL__
<section class="panel"><div class="ptitle"><div><span class="pm-format-tag">CSV / UTF-8 / nested JSON preserved</span><h2>Raw Dynamic Data by device</h2></div><span class="badge teal" id="pm-file-count">CSV catalog</span></div>
<p class="desc"><strong>CSV export period:</strong> __PM_PERIOD__. This catalog covers the full saved export window. Searches only filter the file list; a downloaded device CSV still contains that device's complete exported history.</p>
<div id="pm-unavailable" hidden></div><div id="pm-ready">
<div class="filters"><input id="pm-device-search" type="search" placeholder="Search device ID, label or group" aria-label="Search raw device CSVs"><label>Group <select id="pm-group-filter" aria-label="Filter raw CSVs by group"><option value="">All groups</option></select></label><label>Inventory <select id="pm-inventory-filter" aria-label="Filter by current SQL inventory"><option value="">All devices</option><option value="present">Present in current SQL</option><option value="not_in_current_sql">Unenrolled / not in current SQL</option><option value="present_unassigned">Current SQL, no assigned group</option><option value="sql_inventory_unavailable">SQL inventory unavailable</option></select></label><label class="pm-descendant-toggle"><input id="pm-include-descendants" type="checkbox" checked>Include subgroups</label><label>Sort <select id="pm-sort" aria-label="Sort raw device CSVs"><option value="device_asc">Device ID A–Z</option><option value="rows_desc">Most readings</option><option value="latest_desc">Latest reading</option><option value="earliest_asc">Earliest reading</option></select></label><button class="textbtn" id="pm-clear-filters" type="button">Clear filters</button></div>
<div id="pm-group-selection" class="pm-group-selection" aria-live="polite"></div><div id="pm-device-table"></div><div class="pm-catalog-note"><span id="pm-catalog-count" aria-live="polite"></span><span>Times are UTC. CSV rows are individual retained reports, including repeated observations.</span></div>
<div class="downloadgrid" id="pm-catalog-downloads">__PM_DOWNLOADS__</div></div>
<div class="pm-context-note"><strong>Context views are read-only.</strong> The other tabs show generated trends, state history and evidence to help you explore the data. They do not replace PM's own analysis. Sampling or missing messages can omit transmissions; an absence of rows does not prove a device was offline.</div></section>
__PM_MONGO_PANEL__
<section class="panel stack"><div class="ptitle"><h2>What is inside a device CSV?</h2><a class="pm-readme" id="pm-format-notes" href="raw_dynamic_data/README.txt" download>Format notes ↓</a></div><div class="pm-schema-grid"><article><h3>One reading per row</h3><p>Each retained Dynamic Data message keeps its log time, device time, device ID and source information. Original reported values stay available for PM's own calculations.</p></article><article><h3>Every recorded field</h3><p>CPU, machine runtime, peripherals and other payload fields are included. Object fields use named columns; lists and nested structures remain JSON text inside a quoted CSV cell.</p></article><article><h3>Traceable source detail</h3><p>Full payload JSON and the original logged message remain available alongside readable columns. Use the field dictionary and format notes for units, spreadsheet handling and source limitations.</p></article></div></section></section>"""


def _pm_downloads(catalog: dict, *, primary: bool = False) -> str:
    if not catalog.get("available"):
        return ""
    if primary:
        return ('<a class="pm-primary" id="pm-download-all" href="pm_raw_dynamic_data.zip" download>'
                f'Download all {_n(catalog["device_count"])} device CSVs <span aria-hidden="true">↓</span></a>')
    return ('<a class="download" href="pm_raw_dynamic_data.zip" download>All device CSVs (.zip) ↓</a>'
            '<a class="download" href="raw_dynamic_data/index.csv" download>Device file index CSV ↓</a>'
            '<a class="download" href="raw_dynamic_data/field_dictionary.csv" download>Field dictionary CSV ↓</a>')


def _pm_template(template: str, catalog: dict, context_available: bool = True,
                 available_evidence: list[str] | None = None, *, audience: str = "pm",
                 ai_summary_available: bool = False, connection_history_available: bool = False) -> str:
    # Audience copy is applied only to trusted templates, before customer data
    # is inserted. The shared PM helpers keep one set of filtering/download rules.
    rd = audience == "rd"
    name = "RD data workspace" if rd else "PM data workspace"
    audience_label = "RD" if rd else "PM"
    available = catalog.get("available") is True
    cards = "".join([
        _card("Retained Dynamic Data rows", _n(catalog.get("total_records")), "Full export history; repeated observations kept"),
        _card("Device CSV files", _n(catalog.get("device_count")), "A separate file for each observed device", "teal"),
        _card("Data format", "CSV + JSON", "Readable columns with complete nested payloads"),
    ])
    period = (html.escape(f"{_date(catalog.get('start_utc'))} — {_date(catalog.get('end_utc'))}")
              if available else "Not generated for this workspace")
    page_template = (_PM_HTML
                     .replace('aria-label="PM raw Dynamic Data workspace"', f'aria-label="{audience_label} raw Dynamic Data workspace"', 1)
                     .replace('PM data workspace / full saved history', f'{name} / full saved history', 1)
                     .replace('for your own analysis and customer reports',
                              'for internal diagnosis and evidence review' if rd else 'for your own analysis and customer reports', 1)
                     .replace("They do not replace PM's own analysis.",
                              "Use the retained evidence to investigate and validate device behavior." if rd else "They do not replace PM's own analysis.", 1)
                     .replace("for PM's own calculations.", f"for {audience_label}'s own calculations.", 1))
    page = (page_template.replace("__PM_CARDS__", cards)
            .replace("__PM_PERIOD__", period)
            .replace("__PM_DOWNLOADS__", _pm_downloads(catalog))
            .replace("__PM_PRIMARY__", _pm_downloads(catalog, primary=True))
            .replace("__PM_GROUP_PANEL__", _PM_GROUP_PANEL)
            .replace("__PM_MONGO_PANEL__", _PM_MONGO_PANEL))
    template = template.replace('<span>Device health</span>', f'<span>{name}</span>', 1)
    template = template.replace('Device health</h1>', f'{name}</h1>', 1)
    template = template.replace('<title>__CUSTOMER__ · Device health | inefi</title>',
                                f'<title>__CUSTOMER__ · {name} | inefi</title>', 1)
    template = template.replace('Find recurring issues, inspect the evidence, and decide what to check next.',
                                'Inspect retained telemetry, SQL membership and latest stored MongoDB values for internal investigation.' if rd
                                else 'Explore the saved evidence, download the original readings, and build your own customer analysis.', 1)
    template = template.replace('<button id="clear-filters"',
                                '<label>Inventory <select id="pm-context-inventory-filter" aria-label="Filter context devices by SQL inventory"><option value="">All SQL inventory states</option><option value="present">Present in current SQL</option><option value="not_in_current_sql">Unenrolled / not in SQL</option><option value="present_unassigned">Current SQL, no group</option><option value="sql_inventory_unavailable">SQL unavailable</option></select></label><label class="pm-descendant-toggle"><input id="pm-context-descendants" type="checkbox" checked>Include subgroups</label><button id="clear-filters"', 1)
    if not rd:
        template = template.replace('<b>Report week</b>', '<b>Context week</b>', 1)
    template = template.replace('Saved customer report', f'Saved {audience_label} workspace', 1)
    if rd and context_available:
        page = page.replace('<section class="page" id="page-pmraw"', '<section class="page" id="page-pmraw" hidden', 1)
        navigation = '<button data-page="overview" aria-current="page">Overview</button><button data-page="pmraw">Raw data</button>'
        overview = '<section class="page" id="page-overview"'
    else:
        navigation = f'<button data-page="pmraw" aria-current="page">{audience_label} raw data</button><button data-page="overview">Overview</button>'
        overview = '<section class="page" id="page-overview" hidden'
    template = template.replace('<button data-page="overview" aria-current="page">Overview</button>', navigation, 1)
    template = template.replace('<section class="page" id="page-overview"', page + '\n' + overview, 1)
    if ai_summary_available and context_available:
        template = template.replace('<div id="overview-kpis" class="kpis">__CARDS__</div>',
                                    '<div id="overview-kpis" class="kpis">__CARDS__</div>' + _WORKSPACE_AI_HTML, 1)
    if rd:
        template = template.replace('inefi · Customer device health · Saved report, no live network requests',
                                    'inefi · RD internal device evidence · Saved report, no live network requests', 1)
    template = template.replace('<h2>Download the supporting evidence</h2>',
                                '<h2>Download the supporting evidence</h2><div class="downloadgrid">' + _pm_downloads(catalog) + '</div>', 1)
    if rd and context_available:
        supplied = set(available_evidence or [])
        rd_links = ''.join(f'<a class="download" href="{path}" download>{label}</a>'
                           for path, label in _RD_EVIDENCE_DOWNLOADS if path in supplied)
        if rd_links:
            template = template.replace('<h2>Download the supporting evidence</h2>',
                                        '<h2>Download the supporting evidence</h2>'
                                        '<div id="rd-current-evidence"><p class="desc">Internal RD inventory and provenance: current SQL membership is a separate snapshot. Historical group fields remain in the original reports.</p>'
                                        '<div class="downloadgrid">' + rd_links + '</div></div>', 1)
    if not available:
        template = template.replace('<a class="pm-readme" id="pm-format-notes" href="raw_dynamic_data/README.txt" download>Format notes ↓</a>', '')
    # A raw-only workspace remains useful even when the saved derived analysis is
    # absent or belongs to a different export. Never offer missing evidence files.
    if not context_available:
        hidden_pages = "overview|peripherals|runtime|status|devices|evidence" if connection_history_available else "overview|connectivity|peripherals|runtime|status|devices|evidence"
        template = re.sub(r'<button\b[^>]*data-page="(?:' + hidden_pages + r')"[^>]*>.*?</button>', '', template)
        template = re.sub(
            r'<a\b[^>]*href="([^"]+)"[^>]*download[^>]*>.*?</a>',
            lambda match: match.group(0) if match.group(1) == "pm_raw_dynamic_data.zip" or match.group(1).startswith("raw_dynamic_data/") else '',
            template,
        )
        template = re.sub(
            r'<aside class="notice" aria-label="Data quality notice">.*?</aside>',
            f'<aside class="notice" aria-label="Data quality notice"><strong>Raw retained readings</strong>Sampling or missing messages can affect coverage. Generated context analysis is unavailable for this exact export; the CSV files remain available for {audience_label}\'s own analysis.</aside>',
            template,
        )
        template = template.replace(
            '<strong>Context views are read-only.</strong> The other tabs show generated trends, state history and evidence to help you explore the data. '
            + ('Use the retained evidence to investigate and validate device behavior.' if rd else 'They do not replace PM\'s own analysis.'),
            '<strong>Context analysis is unavailable for this exact export.</strong> Use the CSV files for your own analysis; this workspace does not reuse conclusions from another saved window.',
        )
    if available_evidence is not None:
        supplied_files = set(available_evidence) if context_available else set()
        template = re.sub(
            r'<a\b[^>]*href="([^"]+)"[^>]*download[^>]*>.*?</a>',
            lambda match: match.group(0) if match.group(1) == "pm_raw_dynamic_data.zip" or match.group(1).startswith("raw_dynamic_data/") or match.group(1) in supplied_files else '',
            template,
        )
    noscript = ('<noscript><p class="notice">The searchable catalog needs JavaScript. '
                + (_pm_downloads(catalog) if available else 'Raw CSV files have not been generated for this workspace.')
                + '</p></noscript>')
    template = re.sub(r'<noscript>.*?</noscript>', lambda _: noscript, template)
    return template


_PM_SCRIPT = r"""
const PM=R.pm_raw_export||{},PMD=PM.available&&Array.isArray(PM.devices)?PM.devices:[];
function pmEvidenceAvailable(path){
 if(R.pm_context_available===false)return false;
 return !Array.isArray(R.pm_available_evidence)||R.pm_available_evidence.includes(path);
}
function pmSafePath(value){
 if(typeof value!=='string'||value.includes('..')||value.includes('\\')||value.includes('%'))return false;
 return ['pm_raw_dynamic_data.zip','raw_dynamic_data/index.csv','raw_dynamic_data/field_dictionary.csv','raw_dynamic_data/README.txt'].includes(value)||/^raw_dynamic_data\/devices\/[A-Za-z0-9][A-Za-z0-9._-]*\.csv$/.test(value);
}
function pmDownload(path,label,cls='download'){
 if(!PM.available||!pmSafePath(path))return null;
 const link=el('a',cls,label);link.href=path;link.download='';return link;
}
function pmDeviceLink(id,label='Download raw CSV ↓'){
 const row=PMD.find(row=>row.device_id===id);return row?pmDownload(row.relative_path,label,'download pm-row-download'):null;
}
function pmSize(value){return !num(value)?'Unavailable':value>=1024*1024?nf(value/(1024*1024),1)+' MiB':nf(value/1024,1)+' KiB'}
function appendPmDeviceDownload(body,id){
 const row=PMD.find(row=>row.device_id===id);if(!row)return;
 const section=el('section','panel pm-device-download');
 append(section,title('Original Dynamic Data for this device','The CSV contains all retained readings in the saved export period, not only the context week.'));
 const facts=el('div','facts');append(facts,fact('Raw CSV readings',nf(row.record_count)),fact('First logged reading',dt(row.first_logged_at_utc,true)),fact('Last logged reading',dt(row.last_logged_at_utc,true)));
 append(section,facts,append(el('div','downloadgrid'),pmDeviceLink(id)),el('p','desc','Use the recorded values for your own analysis. Sampling and missing messages can limit the retained history.'));
 append(body,section);
}
function renderPmCatalog(){
 const selectedGroup=$('pm-group-filter').value,inventory=$('pm-inventory-filter').value,includeDescendants=$('pm-include-descendants').checked;
 const rows=pmCatalogRows(PMD,{query:$('pm-device-search').value,selectedGroup,inventory,includeDescendants}),sort=$('pm-sort').value;
 rows.sort((a,b)=>sort==='rows_desc'?(b.record_count-a.record_count)||a.device_id.localeCompare(b.device_id):sort==='latest_desc'?String(b.last_logged_at_utc||'').localeCompare(String(a.last_logged_at_utc||'')):sort==='earliest_asc'?String(a.first_logged_at_utc||'').localeCompare(String(b.first_logged_at_utc||'')):a.device_id.localeCompare(b.device_id));
 const contents=rows.map(row=>{
  const device=el('div'),context=R.pm_context_available!==false&&D.find(d=>d.device_id===row.device_id),metadata=pmMetadata(row),actions=el('div','downloadgrid');
  append(device,el('b','pm-device-id',row.device_id),pmInventoryBadge(row),metadataBadge(metadata));
  append(actions,pmDeviceLink(row.device_id,'CSV ↓'));if(context){const button=el('button','textbtn','View context');button.type='button';button.addEventListener('click',()=>openDevice(row.device_id));append(actions,button)}
  return [...deviceIdentityCells(metadata,{idNode:device,groupNode:pmGroupCell(row)}),nf(row.record_count),dt(row.first_logged_at_utc,true),dt(row.last_logged_at_utc,true),pmSize(row.size_bytes),actions];
 });
 append(clear($('pm-device-table')),table([...deviceIdentityHeaders(),'CSV readings','First logged (UTC)','Last logged (UTC)','CSV size','Download / context'],contents));
 $('pm-catalog-count').textContent=nf(rows.length)+' of '+nf(PMD.length)+' device files · '+nf(rows.reduce((count,row)=>count+row.record_count,0))+' retained readings in these files';
 renderPmGroupSelection(selectedGroup,includeDescendants);
}
function setupPmRaw(){
 if(!$('page-pmraw'))return;
 setupWorkspaceAi();
 setupPmMongo();
 if(!PM.available){
  $('pm-ready').hidden=true;$('pm-file-count').textContent='CSV export unavailable';const node=$('pm-unavailable');node.hidden=false;node.className='pm-unavailable';
  append(node,el('strong','','Raw device CSVs have not been generated for this workspace.'),el('p','','Ask the data owner to generate the PM export. Existing context tabs remain available, but they are not the original per-reading data.'));
  const owner=el('details','fold');append(owner,el('summary','','Export owner instructions'),el('p','','Run the local CSV export command and regenerate the PM workspace.'),el('code','pm-owner-code','python main.py export-csv'));append(node,owner);return;
 }
 $('pm-file-count').textContent=nf(PMD.length)+' device files';
 setupPmGroups();
 ['pm-device-search','pm-group-filter','pm-inventory-filter','pm-include-descendants','pm-sort'].forEach(id=>$(id).addEventListener(id==='pm-device-search'?'input':'change',renderPmCatalog));
 $('pm-clear-filters').addEventListener('click',()=>{$('pm-device-search').value='';$('pm-group-filter').value='';$('pm-inventory-filter').value='';$('pm-include-descendants').checked=true;$('pm-sort').value='device_asc';renderPmCatalog()});
 renderPmCatalog();
}
"""


def _pm_script(script: str, *, initial_page: str = "pmraw") -> str:
    if initial_page not in {"pmraw", "overview"}:
        raise ValueError("Unsupported workspace initial page.")
    script = script.replace("function renderEvidence(){", _PM_SCRIPT + "\nfunction renderEvidence(){", 1)
    script = script.replace("appendStatusDetail(body,id);", "appendPmDeviceDownload(body,id);appendStatusDetail(body,id);", 1)
    script = script.replace("appendMetadataDetail(body,d);", "appendMetadataDetail(body,pmMetadata(PMD.find(row=>row.device_id===id)||d));appendPmGroupDetail(body,id);", 1)
    script = script.replace(
        "].forEach(([href,label])=>{const a=el('a','download',label);a.href=href;a.download='';append(node,a)});",
        "].forEach(([href,label])=>{if(!pmEvidenceAvailable(href))return;const a=el('a','download',label);a.href=href;a.download='';append(node,a)});",
    )
    script = script.replace("return[...deviceIdentityCells(d,{idNode:id})",
                            "const csv=pmDeviceLink(d.device_id,'Raw CSV ↓');if(csv)append(id,el('br'),csv);return[...deviceIdentityCells(d,{idNode:id})", 1)
    script = script.replace(
        "try{renderOverview();renderConnectivity();renderPeripherals();renderRuntime();setupDevices();renderEvidence();renderStatus()}",
        "try{if(R.pm_context_available!==false){renderOverview();renderConnectivity();renderPeripherals();renderRuntime();setupDevices();renderEvidence();renderStatus()}if(R.pm_context_available===false&&R.connection_history?.available===true)renderConnectionHistory();setupPmRaw();showPage('" + initial_page + "')}",
        1,
    )
    script = script.replace(".filter(d=>!g||(g==='__missing__'?!d.group_name:d.group_name===g))", ".filter(d=>pmContextGroupMatches(d,g))", 1)
    script = script.replace(".filter(d=>pmContextGroupMatches(d,g)).sort", ".filter(d=>pmContextGroupMatches(d,g)).filter(d=>pmContextInventoryMatches(d)).sort", 1)
    script = script.replace("[d.device_id,d.device_name,d.label,d.group_name,d.model,d.sql_registered_at,d.registered_at_sql].some", "[d.device_id,d.device_name,d.label,d.group_name,d.model,d.sql_registered_at,d.registered_at_sql,...pmGroupPaths(PMD.find(row=>row.device_id===d.device_id)||d)].some", 1)
    script = script.replace("setupDevices();renderEvidence()", "setupPmContextDevices();renderEvidence()", 1)
    return script


_METADATA_SCRIPT = r"""
function metadataValue(device,key){
 const value=key==='device_name'?(device?.device_name||device?.label):device?.[key];
 return typeof value==='string'?value.trim():'';
}
function metadataText(device,key,detailed=false){
 const value=metadataValue(device,key);if(!value)return 'Not available';
 if(key==='enrolled_at_utc'){
  const parsed=new Date(value);
  if(!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)||Number.isNaN(parsed.getTime()))return 'Not available';
  return detailed?statusTime(value):new Intl.DateTimeFormat('en-GB',{day:'numeric',month:'short',year:'numeric',timeZone:'UTC'}).format(parsed);
 }
 return value;
}
function metadataProvenance(device,key){
 const field=key==='device_name'?'label':key,container=device?.metadata_source||device?.metadata_sources;
 let entry=container&&typeof container==='object'?(container[key]||container[field]):container;
 if(entry&&typeof entry==='object')entry={...entry};else entry={kind:typeof entry==='string'?entry:'unknown'};
 const kind=['manual_csv','static_snapshot','sql_current'].includes(entry.kind)?entry.kind:'unknown';
 const observed=entry.observed_at_utc||(kind==='static_snapshot'?device?.static_observed_at_utc:null);
 return {...entry,kind,observed_at_utc:observed||null};
}
function metadataSourceLabel(source){return ({manual_csv:'Manual inventory',static_snapshot:'Static snapshot',sql_current:'Current SQL inventory',unknown:'Source unknown'})[source.kind]||'Source unknown'}
function metadataTooltip(device,key){
 const source=metadataProvenance(device,key),parts=[metadataSourceLabel(source)];
 if(key==='sql_registered_at'||key==='registered_at_sql')parts.push(SQL_REGISTRATION_LIMIT);
 if(!metadataValue(device,key))parts.push('Field not available');
 if(source.observed_at_utc)parts.push('Observed '+statusTime(source.observed_at_utc));
 if(source.kind==='static_snapshot'&&device?.static_snapshot_older_than_expected_interval===true)parts.push('Observation older than the expected '+nf(device.expected_static_interval_minutes||60)+'-minute static reporting interval; this is metadata freshness, not physical health');
 if(source.field_path)parts.push('Field: '+source.field_path);
 if(source.source)parts.push('Source: '+source.source+(source.line_number?' · line '+source.line_number:''));
 return parts.join(' · ');
}
function metadataCell(device,key){
 const span=el('span','metadata-cell',metadataText(device,key));span.title=metadataTooltip(device,key);return span;
}
function metadataBadge(device){
 const keys=['device_name','model','group_name','sql_registered_at','enrolled_at_utc'],kinds=new Set(keys.filter(key=>metadataValue(device,key)).map(key=>metadataProvenance(device,key).kind));
 const names=[];if(kinds.has('sql_current'))names.push('SQL current');if(kinds.has('manual_csv'))names.push('manual');if(kinds.has('static_snapshot'))names.push('static');
 const span=badge(names.length?names.join(' + '):'Source unknown',kinds.has('sql_current')||kinds.has('static_snapshot')?'teal':'');span.classList.add('metadata-badge');span.title=keys.map(key=>({device_name:'Device name',model:'Model',group_name:'Group',sql_registered_at:'Registered date',enrolled_at_utc:'Confirmed enrollment date'})[key]+': '+metadataTooltip(device,key)).join('\n');return span;
}
function appendMetadataDetail(body,device){
 if(typeof deviceIdentityData==='function')device=deviceIdentityData(device);
 const section=el('section','panel metadata-detail'),rows=[['DeviceID',String(device.device_id||'Not available'),'Exact recorded device identifier']];
 [['device_name','Device name'],['model','Model'],['group_name','Group']].forEach(([key,label])=>rows.push([label,metadataText(device,key,true),metadataTooltip(device,key)]));
 rows.push(['Registered date',registrationStoredValue(device)||'Not available',SQL_REGISTRATION_LIMIT]);
 if(metadataText(device,'enrolled_at_utc',true)!=='Not available')rows.push(['Confirmed enrollment date',metadataText(device,'enrolled_at_utc',true),metadataTooltip(device,'enrolled_at_utc')]);
 if(keygenFirstSeen(device))rows.push(['Key success first seen',statusTime(device.first_keygen_success_at_utc),'First retained FuncEndSuccess41000 evidence of reaching the key-return path; not confirmed enrollment or delivery.']);
 append(section,title('Device identity and inventory','Registered date is SQL ViperNode record creation time as stored, with timezone unconfirmed. Inactive pre-enrollment records may have this date before activation, DPS registration or IoT Hub enrollment. Names and hardware model retain their own sources.'),table(['Field','Recorded value','Source / observation'],rows));
 if(keygenFirstSeen(device))append(section,el('p','desc',KEYGEN_FIRST_SEEN_LIMIT));
 if(device.static_observed_at_utc){
  const age=num(device.static_age_days_at_window_end)?' · '+nf(device.static_age_days_at_window_end,1)+' days before the export end':'';
  append(section,el('p','desc','Latest retained static snapshot: '+statusTime(device.static_observed_at_utc)+age+'. This is a historical observation, not a live inventory check.'));
  if(num(device.expected_static_interval_minutes)){
   const hours=num(device.static_age_hours_at_window_end)?nf(device.static_age_hours_at_window_end,1)+' hours before the export end':'an unavailable age';
   append(section,el('p','desc','Expected static reporting interval: '+nf(device.expected_static_interval_minutes)+' minutes. Latest retained snapshot: '+hours+'.'));
   if(device.static_snapshot_older_than_expected_interval===true)append(section,el('aside','notice','Metadata observation is older than the expected static reporting interval. This describes snapshot freshness only; it is not a physical device-health warning.'));
  }
  if(device.static_observation_period==='baseline_only')append(section,el('aside','notice','Static metadata was last observed in the baseline period. No newer static snapshot was retained in the report week; displayed static fields may need confirmation.'));
 }else append(section,el('p','desc','Static snapshot time: Not available. Manual fields and unknown fields retain their own source labels above.'));
 append(body,section);
}
function pmMetadata(row){
 const context=R.pm_context_available!==false?D.find(d=>d.device_id===row.device_id):null;
 if(!context)return row;
 const merged={...row,...context};
 ['device_name','label','model','group_name','enrolled_at_utc','sql_registered_at','registered_at_sql','sql_registered_at_timezone','first_keygen_success_at_utc','keygen_source','metadata_source','metadata_sources','static_observed_at_utc','static_age_days_at_window_end','static_age_hours_at_window_end','expected_static_interval_minutes','static_snapshot_older_than_expected_interval','static_observation_period'].forEach(key=>{if(merged[key]===undefined||merged[key]===null||merged[key]==='')merged[key]=row[key]});
 return merged;
}
"""

_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _METADATA_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n.metadata-cell{display:block;min-width:105px;max-width:200px;white-space:normal;overflow-wrap:anywhere}.metadata-badge{display:table;margin-top:6px;font-size:9px}.metadata-detail{margin-bottom:18px}.metadata-detail td:last-child{white-space:normal;min-width:180px;max-width:440px}.metadata-detail td:nth-child(2){white-space:normal;min-width:180px;max-width:370px;overflow-wrap:anywhere}\n"


_CRITERIA_SCRIPT = r"""
function evidenceValue(value){
 if(value===null||value===undefined)return 'Not recorded';
 if(typeof value==='boolean')return value?'Yes':'No';
 if(typeof value==='object')return JSON.stringify(value);
 return String(value);
}
function evidencePairs(value,prefix='',depth=0){
 if(!value||typeof value!=='object'||Array.isArray(value))return [[prefix||'Value',evidenceValue(value)]];
 const rows=[];
 Object.entries(value).forEach(([key,item])=>{
  const path=prefix?prefix+'.'+key:key;
  if(item&&typeof item==='object'&&!Array.isArray(item)&&depth<3)rows.push(...evidencePairs(item,path,depth+1));
  else rows.push([path,evidenceValue(item)]);
 });
 return rows;
}
function evidenceCard(item,kind){
 const section=el('section','criterion-card'),recorded=kind==='recorded',name=item&&typeof item==='object'?(item.criterion_type||item.criterion||item.criterion_name||item.name||item.metric||'Criterion'):String(item||'Criterion');
 const head=el('div','ptitle');append(head,el('h3','',String(name)),badge(recorded?'Recorded criterion evidence':'Confirmed policy comparison',recorded?'teal':'amber'));append(section,head);
 append(section,el('p','desc',recorded?'This matched criterion log is recorded evidence. It does not by itself establish the unique aggregate status cause.':'This comparison uses the policy confirmed for the report period. Missing prior criterion state and occurrence counters prevent an exact replay of the historical decision.'));
 const pairs=evidencePairs(item);append(section,table(['Evidence field','Recorded / compared value'],pairs));
 return section;
}
function appendCriterionEvidence(node,row){
 const evidence=row.evidence||{},results=Array.isArray(evidence.criterion_results)?evidence.criterion_results:[],comparisons=Array.isArray(evidence.template_comparisons)?evidence.template_comparisons:[];
 if(evidence.explanation&&row.cause_basis!=='explicit_log_reason')append(node,el('p','desc',evidence.explanation));
 results.forEach(item=>append(node,evidenceCard(item,'recorded')));
 comparisons.forEach(item=>append(node,evidenceCard(item,'comparison')));
 if(!results.length&&!comparisons.length)append(node,el('p','desc','No matched criterion log or confirmed-policy comparison is available for this retained status observation.'));
}
function renderStatusPolicy(){
 const node=$('status-policy-summary');if(!node)return;
 const policy=H.criteria_policy&&Object.keys(H.criteria_policy).length?H.criteria_policy:H.policy_context||{},criteria=H.criteria_evidence||{},summary=H.summary||{};
 const countRows=statusRows(),recorded=countRows.filter(r=>Array.isArray(r.evidence?.criterion_results)&&r.evidence.criterion_results.length).length,compared=countRows.filter(r=>Array.isArray(r.evidence?.template_comparisons)&&r.evidence.template_comparisons.length).length;
 const facts=el('div','qualitygrid');
 [['Recorded criterion evidence',nf(recorded)+' ledger entries','Matched criterion results are distinguished from exact aggregate causes.'],['Confirmed policy comparisons',nf(compared)+' ledger entries','Prior state and occurrence counters may still be unknown.'],['Policy provenance',policy.historical_policy_confirmed===true?'Version '+String(policy.version??'not recorded')+' confirmed':Object.keys(policy).length?'Policy context supplied':'No separate policy context','Source details are available below when retained.']].forEach(([label,value,note])=>append(facts,append(el('div','qualitytile'),el('span','eyebrow',label),el('b','',value),el('span','',note))));
 append(node,facts);
 if(['partial','unavailable','failed'].includes(criteria.export_status))append(node,el('aside','notice','Criterion-log coverage is '+criteria.export_status+'. Only retained matched criterion evidence is shown; confirmed-policy comparisons remain separate and cannot recover missing counters or prior state.'));
 const details=el('details','fold');append(details,el('summary','','Policy confirmation and criterion-source coverage'));
 if(policy&&typeof policy==='object'&&Object.keys(policy).length)append(details,title('Policy confirmation'),table(['Policy field','Value'],evidencePairs(policy)));
 if(criteria&&typeof criteria==='object'&&Object.keys(criteria).length)append(details,title('Criterion evidence coverage'),table(['Coverage field','Value'],evidencePairs(criteria)));
 if(!Object.keys(policy).length&&!Object.keys(criteria).length)append(details,el('p','desc','No separate policy or criterion-source coverage summary was supplied. Row-level evidence is still shown where present.'));
 append(details,el('p','desc','The original final status remains unchanged. A comparison result does not replace a backend-recorded GOOD, WARNING, ERROR or UNKNOWN state.'));
 append(node,details);renderReplaySummary(node);
}
"""

_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _CRITERIA_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n.criterion-card{background:#f8fafc;border:1px solid #dce6f1;border-radius:9px;padding:13px;margin:12px 0}.criterion-card h3{font-size:12px}.criterion-card .desc{font-size:11px;margin:7px 0}.criterion-card td{white-space:normal;min-width:120px;max-width:400px;overflow-wrap:anywhere}.criterion-card .tablewrap{max-height:360px}.criterion-card .badge{font-size:9px}\n"


# PM-only group exploration. Ordinary customer reports do not include these views.
_PM_GROUP_PANEL = r"""<section class="panel pm-group-panel" aria-label="Current SQL group hierarchy">
<div class="ptitle"><div><span class="eyebrow">Current SQL inventory / separate from historical telemetry</span><h2>Groups and device membership</h2></div><span class="badge" id="pm-group-snapshot-badge">SQL snapshot unavailable</span></div>
<p class="desc">Explore the current group tree, then filter the raw-device catalog. Current SQL membership does not reconstruct where a device belonged during the saved export period. A device missing from current SQL remains downloadable; no unenrollment date is inferred.</p>
<div id="pm-group-summary" class="statline"></div><div id="pm-group-availability" aria-live="polite"></div>
<div class="pm-group-layout" id="pm-group-layout" hidden><div><div class="pm-tree-controls"><button type="button" class="lightbtn" id="pm-expand-groups">Expand tree</button><button type="button" class="lightbtn" id="pm-collapse-groups">Collapse tree</button><button type="button" class="textbtn" id="pm-reset-group">Clear group selection</button></div><div id="pm-group-tree" class="pm-group-tree" aria-label="SQL groups"></div></div><div><h3>How to use current membership</h3><ul class="contentlist"><li>Select <strong>Filter</strong> beside a group to show its raw-device files. Subgroups are included by default.</li><li>Groups with no saved Dynamic Data remain in this tree. The SQL count is current inventory; the CSV count is retained historical data.</li><li><strong>Unenrolled / not in current SQL</strong> devices remain in All devices and have their own inventory filter.</li><li>Names can repeat: group IDs and full paths distinguish them. Multiple memberships remain separate paths.</li></ul><div id="pm-group-warnings"></div><div id="pm-group-downloads" class="downloadgrid"></div></div></div>
</section>"""

_PM_GROUP_STYLE = r"""
.pm-group-panel{margin-bottom:20px}#pm-group-summary{grid-template-columns:repeat(4,minmax(0,1fr))}.pm-group-layout{display:grid;grid-template-columns:minmax(250px,44%) minmax(0,1fr);gap:25px;margin-top:17px}.pm-group-layout[hidden]{display:none}.pm-tree-controls{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px}.pm-group-tree{max-height:410px;overflow:auto;border:1px solid var(--line);border-radius:10px;background:#f9fbfe;padding:9px}.pm-tree-branch{margin-left:13px;border-left:1px solid #d7e2ef;padding-left:8px}.pm-tree-node{padding:3px 0;min-width:0}.pm-tree-node>summary{cursor:pointer;list-style-position:inside;color:var(--navy);font-size:12px;line-height:1.6}.pm-tree-line{display:inline-flex;align-items:center;flex-wrap:wrap;gap:7px;max-width:94%;vertical-align:middle;padding:4px 0}.pm-tree-line .name{font-weight:650;overflow-wrap:anywhere}.pm-tree-line small{color:var(--sub);font-size:10px}.pm-tree-pick{border:1px solid #cbdcf1;background:#fff;color:#2158ad;border-radius:6px;padding:2px 7px;font-size:10px;font-weight:650}.pm-tree-pick[aria-pressed="true"]{background:#215fc4;color:#fff;border-color:#215fc4}.pm-tree-warning{color:#936115;font-size:11px;padding:7px}.pm-group-selection{background:#f1f6fe;border:1px solid #dae6f8;border-radius:8px;color:#345579;padding:10px 12px;margin-bottom:11px;font-size:12px;overflow-wrap:anywhere}.pm-group-path{white-space:normal;min-width:170px;max-width:320px;overflow-wrap:anywhere}.pm-group-path>div+div{border-top:1px dashed #dce5ef;margin-top:5px;padding-top:5px}.pm-group-path small{color:var(--sub);display:block;margin-top:4px;line-height:1.5}.pm-inventory-badge{display:table;margin-top:5px;white-space:normal;font-size:9px}.pm-descendant-toggle{max-width:160px;line-height:1.35}.pm-descendant-toggle input{min-width:0;flex:0;width:auto}.pm-group-detail{margin:16px 0}.pm-group-detail .facts{margin:13px 0}.pm-group-metadata{white-space:normal;overflow-wrap:anywhere}.pm-tree-unresolved{border-top:1px solid #e2d7bd;margin-top:12px;padding-top:11px}
@media(max-width:850px){#pm-group-summary{grid-template-columns:repeat(2,minmax(0,1fr))}.pm-group-layout{grid-template-columns:1fr}.pm-group-tree{max-height:330px}}@media(max-width:560px){#pm-group-summary{grid-template-columns:1fr}.pm-group-panel .statline{grid-template-columns:1fr}.pm-group-panel .ptitle{align-items:flex-start;flex-wrap:wrap}.pm-descendant-toggle{max-width:none}.pm-group-selection{font-size:11px}.pm-tree-branch{margin-left:8px;padding-left:6px}}
"""

_PM_GROUP_SCRIPT = r"""
const GH=PM.group_hierarchy||{available:false},PMG=new Map((Array.isArray(GH.groups)?GH.groups:[]).map(group=>[group.group_id,group])),PMEDGES=Array.isArray(GH.edges)?GH.edges:[];
function pmInventoryState(row){
 const states=['present_in_current_sql','present_unassigned','not_in_current_sql','sql_inventory_unavailable'];
 return states.includes(row?.inventory_status)?row.inventory_status:'sql_inventory_unavailable';
}
function pmInventoryLabel(row){return ({present_in_current_sql:'Present in current SQL',present_unassigned:'Current SQL, no assigned group',not_in_current_sql:'Unenrolled (not in current SQL)',sql_inventory_unavailable:'Current SQL inventory unavailable'})[pmInventoryState(row)]}
function pmInventoryOptions(rows=PMD){
 const count=states=>rows.filter(row=>states.includes(pmInventoryState(row))).length;
 return [{value:'',label:'All devices',count:rows.length},{value:'present',label:'Present in current SQL',count:count(['present_in_current_sql','present_unassigned'])},{value:'not_in_current_sql',label:'Unenrolled / not in current SQL',count:count(['not_in_current_sql'])},{value:'present_unassigned',label:'Current SQL, no assigned group',count:count(['present_unassigned'])},{value:'sql_inventory_unavailable',label:'SQL inventory unavailable',count:count(['sql_inventory_unavailable'])}];
}
function pmSetupInventoryFilter(select,rows=PMD){
 if(!select)return;const selected=select.value,options=pmInventoryOptions(rows);clear(select);options.forEach(item=>{const option=el('option','',item.label+' ('+nf(item.count)+')');option.value=item.value;append(select,option)});select.value=options.some(item=>item.value===selected)?selected:'';
}
function pmGroupIds(row){return Array.isArray(row?.group_ids)?[...new Set(row.group_ids.filter(value=>Number.isSafeInteger(value)&&value>0))]:[]}
function pmGroupPaths(row){return Array.isArray(row?.group_paths)?row.group_paths.filter(value=>typeof value==='string'&&value.trim()):[]}
function pmGroupSet(value,includeDescendants=true){
 if(!GH.available||typeof value!=='string'||!/^group:\d+$/.test(value))return null;
 const id=Number(value.slice(6));if(!PMG.has(id))return new Set();
 const found=new Set([id]),queue=[id];
 if(includeDescendants)while(queue.length){const parent=queue.shift();PMEDGES.forEach(edge=>{if(edge.parent_group_id===parent&&PMG.has(edge.child_group_id)&&!found.has(edge.child_group_id)){found.add(edge.child_group_id);queue.push(edge.child_group_id)}})}
 return found;
}
function pmCatalogRows(input,options={}){
 const query=String(options.query||'').trim().toLowerCase(),selected=options.selectedGroup||'',inventory=options.inventory||'',ids=pmGroupSet(selected,options.includeDescendants!==false);
 return input.filter(row=>{
  const metadata=pmMetadata(row),state=pmInventoryState(row),paths=pmGroupPaths(row);
  const search=[row.device_id,metadata.device_name,metadata.label,metadata.model,metadata.group_name,metadata.sql_registered_at,metadata.registered_at_sql,row.historical_group_name,...paths,...(Array.isArray(row.group_names)?row.group_names:[])];
  if(query&&!search.some(value=>String(value||'').toLowerCase().includes(query)))return false;
  if(inventory==='present'&&!['present_in_current_sql','present_unassigned'].includes(state))return false;
  if(inventory&&inventory!=='present'&&state!==inventory)return false;
  if(!selected)return true;
  if(ids)return pmGroupIds(row).some(id=>ids.has(id));
  if(selected==='__unassigned__')return state==='present_unassigned';
  if(selected==='__missing__')return !metadata.group_name;
  return metadata.group_name===selected;
 });
}
function pmInventoryBadge(row){const state=pmInventoryState(row),node=badge(pmInventoryLabel(row),state==='not_in_current_sql'?'amber':state==='sql_inventory_unavailable'?'':'teal');node.classList.add('pm-inventory-badge');node.title=state==='not_in_current_sql'?'Absent from the complete current SQL snapshot. Historical raw data is retained; unenrollment date is not available.':'Current SQL inventory state is separate from the saved telemetry period.';return node}
function pmGroupCell(row){
 const node=el('div','pm-group-path'),paths=pmGroupPaths(row),state=pmInventoryState(row);
 if(paths.length)paths.forEach(path=>append(node,el('div','',path)));
 else if(state==='not_in_current_sql')append(node,el('div','','Not in current SQL'));
 else if(state==='present_unassigned')append(node,el('div','','No current group assigned'));
 else if(GH.available&&pmGroupIds(row).length)append(node,el('div','','Current membership path unresolved'),el('small','',(row.group_names||[]).join(' · ')));
 else append(node,el('div','','Current SQL path unavailable'));
 if(!paths.length&&row.historical_group_name)append(node,el('small','','Historical supplied/static group: '+row.historical_group_name+' (not verified current membership)'));
 else if(!GH.available&&row.group_name)append(node,el('small','','Supplied/static group: '+row.group_name+' (SQL not verified)'));
 return node;
}
function renderPmGroupSelection(value,includeDescendants){
 const target=$('pm-group-selection');if(!target)return;
 const ids=pmGroupSet(value,includeDescendants),id=typeof value==='string'&&value.startsWith('group:')?Number(value.slice(6)):null,group=PMG.get(id);
 target.textContent=group?(group.paths?.length?group.paths.join(' | '):group.group_name+' [ID '+id+']')+' · '+(includeDescendants?'including subgroups':'direct members only')+' · current SQL mapping':value==='__unassigned__'?'Current SQL devices without an assigned group':value?'Group filter: '+value:'All groups · all retained raw-device files remain available, including unenrolled devices';
 document.querySelectorAll('.pm-tree-pick').forEach(button=>button.setAttribute('aria-pressed',String(Number(button.dataset.groupId)===id)));
}
function selectPmGroup(id){const control=$('pm-group-filter');control.value='group:'+id;renderPmCatalog();$('pm-group-selection')?.scrollIntoView({behavior:'smooth',block:'nearest'})}
function pmGroupDownload(path,label){
 if(!GH.available||!['groups.csv','group_relationships.csv','device_group_memberships.csv','devices_with_groups.csv','group_hierarchy.json'].includes(path))return null;
 if(Array.isArray(R.pm_available_evidence)&&!R.pm_available_evidence.includes(path))return null;
 const node=el('a','download',label);node.href=path;node.download='';return node;
}
function renderPmGroupTree(){
 const target=clear($('pm-group-tree')),rendered=new Set(),ordered=[...PMG.values()].sort((a,b)=>a.group_name.localeCompare(b.group_name)||a.group_id-b.group_id),children=new Map();let items=0,limited=false;
 PMEDGES.forEach(edge=>{if(!PMG.has(edge.parent_group_id)||!PMG.has(edge.child_group_id))return;const list=children.get(edge.parent_group_id)||[];if(!list.includes(edge.child_group_id))list.push(edge.child_group_id);children.set(edge.parent_group_id,list)});
 children.forEach(list=>list.sort((a,b)=>PMG.get(a).group_name.localeCompare(PMG.get(b).group_name)||a-b));
 function branch(id,ancestors=new Set(),depth=0){
  if(items>=5000||depth>100){limited=true;return el('p','pm-tree-warning','This branch exceeds the display limit. All groups remain available in the group selector and CSV downloads.')}
  items++;const group=PMG.get(id);rendered.add(id);const cycle=ancestors.has(id),next=new Set(ancestors);next.add(id);const ids=cycle?[]:(children.get(id)||[]),line=el('span','pm-tree-line'),name=el('span','name',group.group_name),pick=el('button','pm-tree-pick','Filter');pick.type='button';pick.dataset.groupId=String(id);pick.setAttribute('aria-pressed','false');pick.setAttribute('aria-label','Filter group '+group.group_name+' ID '+id);pick.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();selectPmGroup(id)});
  const note=nf(group.raw_device_count||0)+' CSV direct · '+nf(group.raw_descendant_device_count??group.raw_device_count??0)+' with subgroups · '+nf(group.sql_device_count||0)+' SQL direct';
  append(line,name,el('small','','#'+id),pick);const container=el(ids.length?'details':'div','pm-tree-node');if(ids.length){container.open=depth<1;const summary=el('summary');append(summary,line);append(container,summary)}else append(container,line);append(container,el('small','subtle',note));
  if(cycle||group.hierarchy_status&&group.hierarchy_status!=='valid')append(container,el('p','pm-tree-warning',cycle?'Cycle encountered; traversal stopped.':'Relationship needs review: '+group.hierarchy_status));
  if(ids.length){const child=el('div','pm-tree-branch');ids.forEach(value=>append(child,branch(value,next,depth+1)));append(container,child)}return container;
 }
 const roots=Array.isArray(GH.roots)?GH.roots.filter(id=>PMG.has(id)):[];roots.forEach(id=>append(target,branch(id)));
 const unresolved=ordered.filter(group=>!rendered.has(group.group_id));if(unresolved.length){const panel=el('div','pm-tree-unresolved');append(panel,el('strong','','Unresolved / disconnected group branches'),el('p','desc','These nodes are not asserted to be valid roots. Review orphaned relationships, cycles or missing parents.'));unresolved.forEach(group=>{if(!rendered.has(group.group_id))append(panel,branch(group.group_id))});append(target,panel)}
 if(!ordered.length)empty(target,'The current SQL snapshot contains no groups.');if(limited)append(target,el('p','pm-tree-warning','The tree display was limited. Use the full group CSVs and ID-based filters for the complete stored graph.'));
}
function setupPmGroups(){
 pmSetupInventoryFilter($('pm-inventory-filter'));
 const filter=$('pm-group-filter'),descendants=$('pm-include-descendants'),summary=clear($('pm-group-summary')),notice=clear($('pm-group-availability'));$('pm-group-layout').hidden=!GH.available;
 if(!GH.available){
  $('pm-group-snapshot-badge').textContent='Current SQL inventory unavailable';descendants.disabled=true;
  append(notice,el('aside','notice','Current SQL group relationships have not been loaded or verified for this customer. Devices are not labeled unenrolled from a missing SQL connection. Supplied/static group names remain historical context.'));
  [...new Set(PMD.map(row=>pmMetadata(row).group_name).filter(Boolean))].sort().forEach(name=>{const option=el('option','',name+' (supplied/static)');option.value=name;append(filter,option)});
  if(PMD.some(row=>!pmMetadata(row).group_name)){const option=el('option','','Group not available');option.value='__missing__';append(filter,option)}return;
 }
 $('pm-group-snapshot-badge').textContent='SQL snapshot · '+dt(GH.observed_at_utc,true);
 const counts=[['SQL groups',PMG.size],['Current SQL devices',GH.sql_device_count??GH.current_sql_device_count],['Raw-device files',PMD.length],['Unenrolled / not in SQL',PMD.filter(row=>pmInventoryState(row)==='not_in_current_sql').length]];counts.forEach(([label,value])=>append(summary,append(el('div'),el('small','',label),el('b','',nf(value)))));
 const presentSqlIds=new Set(PMD.filter(row=>['present_in_current_sql','present_unassigned'].includes(pmInventoryState(row))).map(row=>String(row.sql_device_id||row.device_id).toLowerCase()));if(num(GH.sql_device_count)&&GH.sql_device_count>presentSqlIds.size)append(notice,el('p','desc',nf(GH.sql_device_count-presentSqlIds.size)+' current SQL device(s) have no matching raw Dynamic Data CSV in this export. They remain represented in SQL group counts; no empty or invented raw CSV files are created.'));
 const groups=[...PMG.values()].sort((a,b)=>(a.paths?.[0]||a.group_name).localeCompare(b.paths?.[0]||b.group_name)||a.group_id-b.group_id);groups.forEach(group=>{const option=el('option','',(group.paths?.length?group.paths.join(' | '):group.group_name+' (path unresolved)')+' [ID '+group.group_id+']');option.value='group:'+group.group_id;append(filter,option)});
 if(PMD.some(row=>pmInventoryState(row)==='present_unassigned')){const option=el('option','','Current SQL, no assigned group');option.value='__unassigned__';append(filter,option)}
 const warnings=clear($('pm-group-warnings'));(Array.isArray(GH.warnings)?GH.warnings:[]).forEach(warning=>append(warnings,el('p','desc',warning)));
 const downloads=clear($('pm-group-downloads'));[['groups.csv','Current groups CSV ↓'],['group_relationships.csv','Group relationships CSV ↓'],['device_group_memberships.csv','Device memberships CSV ↓'],['devices_with_groups.csv','Device paths and inventory CSV ↓'],['group_hierarchy.json','Group hierarchy JSON ↓']].forEach(([path,label])=>{const link=pmGroupDownload(path,label);if(link)append(downloads,link)});
 renderPmGroupTree();$('pm-expand-groups').addEventListener('click',()=>document.querySelectorAll('#pm-group-tree details').forEach(node=>node.open=true));$('pm-collapse-groups').addEventListener('click',()=>document.querySelectorAll('#pm-group-tree details').forEach(node=>node.open=false));$('pm-reset-group').addEventListener('click',()=>{filter.value='';renderPmCatalog()});
}
function appendPmGroupDetail(body,id){
 const row=PMD.find(row=>row.device_id===id);if(!row)return;const section=el('section','panel pm-group-detail');append(section,title('Current SQL group membership','This snapshot is current metadata, not historical group movement during the exported telemetry window.'));
 append(section,pmInventoryBadge(row));const facts=el('div','facts');append(facts,fact('SQL snapshot',GH.available?dt(GH.observed_at_utc,true):'Unavailable'),fact('Unenrollment date','Not available / not inferred'));append(section,facts,pmGroupCell(row));
 if(row.sql_device_id&&row.sql_device_id!==row.device_id)append(section,el('p','desc','Current SQL device ID: '+row.sql_device_id+' (uniquely matched without case).'));
 if(pmInventoryState(row)==='not_in_current_sql')append(section,el('aside','notice','This device is absent from the complete current SQL inventory. Its historical Dynamic Data and raw CSV are retained. The latest retained reading is not an unenrollment timestamp.'));
 append(body,section);
}
function pmMetadata(row){
 const context=R.pm_context_available!==false&&typeof D!=='undefined'?D.find(device=>device.device_id===row.device_id):null,merged=context?{...row,...context}:{...row};
 ['device_name','label','model','enrolled_at_utc','first_keygen_success_at_utc','keygen_source','metadata_source','metadata_sources','static_observed_at_utc','static_age_days_at_window_end','static_age_hours_at_window_end','expected_static_interval_minutes','static_snapshot_older_than_expected_interval','static_observation_period'].forEach(key=>{if(merged[key]===undefined||merged[key]===null||merged[key]==='')merged[key]=row[key]});
 ['group_ids','group_names','group_paths','group_path','historical_group_name','inventory_status','inventory_status_label','current_sql_present','sql_device_id','group_snapshot_at_utc','sql_registered_at','registered_at_sql','sql_registered_at_timezone'].forEach(key=>{if(row[key]!==undefined)merged[key]=row[key]});
 ['metadata_source','metadata_sources'].forEach(key=>{['group_name','sql_registered_at'].forEach(name=>{const field=row[key]?.[name];if(field&&typeof field==='object')merged[key]={...(merged[key]&&typeof merged[key]==='object'?merged[key]:{}),[name]:{...field}}})});
 if(pmInventoryState(row)!=='sql_inventory_unavailable'||GH.available)merged.group_name=pmGroupPaths(row).join(' | ')||'';
 else if(row.group_name!==undefined)merged.group_name=row.group_name;
 return merged;
}
function pmContextGroupMatches(device,value){
 if(!value)return true;const row=PMD.find(item=>item.device_id===device.device_id)||device,ids=pmGroupSet(value,$('pm-context-descendants')?.checked!==false);
 if(ids)return pmGroupIds(row).some(id=>ids.has(id));if(value==='__unassigned__')return pmInventoryState(row)==='present_unassigned';
 const metadata=pmMetadata(row);return value==='__missing__'?!metadata.group_name:metadata.group_name===value;
}
function pmContextInventoryMatches(device){const value=$('pm-context-inventory-filter')?.value||'',row=PMD.find(item=>item.device_id===device.device_id)||device,state=pmInventoryState(row);return !value||(value==='present'?['present_in_current_sql','present_unassigned'].includes(state):state===value)}
function setupPmContextDevices(){
 pmSetupInventoryFilter($('pm-context-inventory-filter'),D.map(device=>PMD.find(row=>row.device_id===device.device_id)||device));
 const select=$('group-filter');
 if(GH.available){[...PMG.values()].sort((a,b)=>(a.paths?.[0]||a.group_name).localeCompare(b.paths?.[0]||b.group_name)||a.group_id-b.group_id).forEach(group=>{const node=el('option','',(group.paths?.length?group.paths.join(' | '):group.group_name+' (path unresolved)')+' [ID '+group.group_id+']');node.value='group:'+group.group_id;append(select,node)});if(D.some(device=>pmInventoryState(PMD.find(row=>row.device_id===device.device_id)||device)==='present_unassigned')){const node=el('option','','Current SQL, no assigned group');node.value='__unassigned__';append(select,node)}}
 else{[...new Set(D.map(device=>pmMetadata(PMD.find(row=>row.device_id===device.device_id)||device).group_name).filter(Boolean))].sort().forEach(name=>{const node=el('option','',name+' (supplied/static)');node.value=name;append(select,node)});if(D.some(device=>!pmMetadata(PMD.find(row=>row.device_id===device.device_id)||device).group_name)){const node=el('option','','Group not available');node.value='__missing__';append(select,node)}$('pm-context-descendants').disabled=true}
 ['device-search','group-filter','pm-context-inventory-filter','pm-context-descendants'].forEach(id=>$(id).addEventListener(id==='device-search'?'input':'change',renderDeviceTable));
 $('clear-filters').addEventListener('click',()=>{['device-search','group-filter','pm-context-inventory-filter'].forEach(id=>$(id).value='');$('pm-context-descendants').checked=true;renderDeviceTable()});renderDeviceTable();
}
function metadataProvenance(device,key){
 const field=key==='device_name'?'label':key,container=device?.metadata_source||device?.metadata_sources;let entry=container&&typeof container==='object'?(container[key]||container[field]):container;
 if(entry&&typeof entry==='object')entry={...entry};else entry={kind:typeof entry==='string'?entry:'unknown'};
 const kind=['manual_csv','static_snapshot','sql_current'].includes(entry.kind)?entry.kind:'unknown',observed=entry.observed_at_utc||(kind==='static_snapshot'?device?.static_observed_at_utc:null);
 return {...entry,kind,observed_at_utc:observed||null};
}
function metadataSourceLabel(source){return ({manual_csv:'Manual inventory',static_snapshot:'Static snapshot',sql_current:'Current SQL inventory',unknown:'Source unknown'})[source.kind]||'Source unknown'}
function metadataBadge(device){
 const keys=['device_name','model','group_name','sql_registered_at','enrolled_at_utc'],kinds=new Set(keys.filter(key=>metadataValue(device,key)).map(key=>metadataProvenance(device,key).kind));
 const names=[];if(kinds.has('sql_current'))names.push('SQL current');if(kinds.has('manual_csv'))names.push('manual');if(kinds.has('static_snapshot'))names.push('static');
 const node=badge(names.length?names.join(' + '):'Source unknown',kinds.has('sql_current')||kinds.has('static_snapshot')?'teal':'');node.classList.add('metadata-badge');node.title=keys.map(key=>({device_name:'Device name',model:'Model',group_name:'Group',sql_registered_at:'Registered date',enrolled_at_utc:'Confirmed enrollment date'})[key]+': '+metadataTooltip(device,key)).join('\n');return node;
}
"""
_PM_SCRIPT += "\n" + _PM_GROUP_SCRIPT
_PM_STYLE += "\n" + _PM_GROUP_STYLE
_PM_STYLE += r"""
#page-devices .filters{min-width:0;max-width:100%;align-items:flex-end}#page-devices .filters>*{min-width:0;max-width:100%}#page-devices .filters>input[type=search]{flex:1 1 240px;min-width:0}#page-devices .filters>label{flex:1 1 200px;min-width:0;max-width:100%}#page-devices .filters select{flex:1 1 auto;min-width:0;max-width:100%;width:auto}#page-devices .filters>label.pm-descendant-toggle{flex:0 1 160px}#page-devices .filters .pm-descendant-toggle input{flex:none;min-width:0;width:auto}#page-devices #device-table{min-width:0;max-width:100%}#page-devices .tablewrap{max-width:100%}
@media(max-width:560px){#page-devices .filters{align-items:stretch}#page-devices .filters>input[type=search],#page-devices .filters>label{flex:1 1 100%;width:100%;min-width:0;max-width:100%}#page-devices .filters>label:not(.pm-descendant-toggle){display:grid;grid-template-columns:78px minmax(0,1fr)}#page-devices .filters select{width:100%;max-width:100%;min-width:0}#page-devices .filters>label.pm-descendant-toggle{flex-basis:100%;display:flex;gap:8px}#page-devices .filters>button{align-self:flex-start}}
"""


_PM_MONGO_PANEL = r"""<section class="panel pm-mongo-panel" id="pm-mongo-panel" aria-label="Latest MongoDB comparison">
<div class="ptitle"><div><span class="eyebrow">Latest stored values / outside the saved history</span><h2>Latest MongoDB comparison</h2></div><span class="badge" id="pm-mongo-badge">Optional snapshot</span></div>
<p class="desc">Compare each device's latest retained export reading with its latest stored MongoDB dynamic document. This is a comparison of two observations, not reconstructed history. MongoDB <code>lastupdate</code> is a processing/update time; the export uses the retained trace time.</p>
<div id="pm-mongo-unavailable" class="pm-unavailable" hidden></div><div id="pm-mongo-ready" hidden>
<p class="desc" id="pm-mongo-snapshot"></p><div class="statline" id="pm-mongo-summary"></div>
<aside class="pm-mongo-note">Machine runtime (<code>systemUpTime</code>) and its delta are in seconds. A decrease alone does not prove a reboot. Missing MongoDB data does not establish unenrollment or current connectivity; the SQL inventory above is separate. Differences do not by themselves establish a fault.</aside>
<div class="filters"><input id="pm-mongo-search" type="search" placeholder="Search device ID, name or group path" aria-label="Search MongoDB comparisons"><label>Comparison <select id="pm-mongo-change-filter"><option value="">All devices</option><option value="differences">Metric differences</option><option value="unchanged">Comparable, no numeric differences</option><option value="missing">Missing observation on either side</option></select></label><label>Observation order <select id="pm-mongo-status-filter"><option value="">All observation pairs</option><option value="mongo_newer_observation">MongoDB update is newer</option><option value="mongo_older_observation">Export trace is newer</option><option value="same_observation_timestamp">Same timestamp</option><option value="mongo_dynamic_not_observed">MongoDB dynamic not observed</option><option value="export_dynamic_not_observed">Export dynamic not observed</option></select></label><button type="button" class="textbtn" id="pm-mongo-clear">Clear filters</button></div>
<p class="desc">Every pair is labeled <b>Export</b> and <b>MongoDB</b>. Delta is MongoDB minus export. Blank or nonnumeric values are shown as not observed; they are never replaced with zero.</p>
<div id="pm-mongo-table"></div><p class="pm-catalog-note" id="pm-mongo-count" aria-live="polite"></p><div class="downloadgrid" id="pm-mongo-downloads"></div>
<details class="fold"><summary>Comparison scope and limitations</summary><div id="pm-mongo-limitations"></div></details></div></section>"""

_PM_MONGO_SCRIPT = r"""
const MONGO=R.mongodb_comparison||{available:false},MONGOD=MONGO.available&&Array.isArray(MONGO.devices)?MONGO.devices:[];
const MONGO_METRICS=[['cpu_usage','CPU usage','%','pp'],['cpu_temperature','CPU temperature','°C','°C'],['uptime_seconds','Machine runtime','s','s'],['peripheral_count','Peripheral count','',''],['peripheral_error_count','Peripheral error count','',''],['peripheral_disconnected_count','Peripheral disconnected count','',''],['peripheral_unknown_count','Peripheral unknown count','',''],['peripheral_healthy_count','Peripheral healthy count','','']];
const MONGO_STATUS={mongo_newer_observation:'MongoDB update is newer',mongo_older_observation:'Export trace is newer',same_observation_timestamp:'Same timestamp',mongo_dynamic_not_observed:'MongoDB dynamic not observed',export_dynamic_not_observed:'Export dynamic not observed'};
function pmMongoMetadata(row){return PMD.find(device=>device.device_id===row.device_id)||D.find(device=>device.device_id===row.device_id)||row}
function pmMongoComparable(row){return MONGO_METRICS.some(([key])=>num(row['export_'+key])&&num(row['mongo_'+key]))}
function pmMongoRows(input,options={}){
 const query=String(options.query||'').trim().toLowerCase(),change=options.change||'',status=options.status||'';
 return input.filter(row=>{const metadata=pmMongoMetadata(row);return (!query||[row.device_id,metadata.device_name,metadata.label,metadata.model,...pmGroupPaths(metadata)].some(value=>String(value||'').toLowerCase().includes(query)))&&(!status||row.status===status)&&(change==='differences'?row.changed_fields.length>0:change==='unchanged'?pmMongoComparable(row)&&!row.changed_fields.length:change==='missing'?['mongo_dynamic_not_observed','export_dynamic_not_observed'].includes(row.status):true)});
}
function pmMongoNumber(value,unit='',delta=false){return num(value)?(delta&&value>0?'+':'')+nf(value,2)+(unit?' '+unit:''):'Not observed'}
function pmMongoMetricCell(row,key){
 const metric=MONGO_METRICS.find(item=>item[0]===key),node=el('div','pm-mongo-metric');
 [['Export',row['export_'+key],metric[2],false],['MongoDB',row['mongo_'+key],metric[2],false],['Δ',row[key+'_delta'],metric[3],true]].forEach(([label,value,unit,delta])=>append(node,append(el('div',delta?'pm-mongo-delta':''),el('small','',label),el('span','',pmMongoNumber(value,unit,delta)))));
 return node;
}
function pmMongoDownload(path,label){
 if(MONGO.available!==true||!['mongodb_comparison.csv','mongodb_comparison.json'].includes(path)||!Array.isArray(R.pm_available_evidence)||!R.pm_available_evidence.includes(path))return null;
 const link=el('a','download',label);link.href=path;link.download='';return link;
}
function renderPmMongo(){
 const rows=pmMongoRows(MONGOD,{query:$('pm-mongo-search').value,change:$('pm-mongo-change-filter').value,status:$('pm-mongo-status-filter').value});
 const contents=rows.map(row=>{
  const identity=el('div','pm-mongo-identity'),metadata=pmMongoMetadata(row);append(identity,el('b','pm-device-id',row.device_id));
  const csv=pmDeviceLink(row.device_id,'Export raw CSV');if(csv)append(identity,csv);
  const observations=el('div','pm-mongo-observations');append(observations,badge(MONGO_STATUS[row.status]||'Unavailable'),el('small','','Export: '+dt(row.export_logged_at_utc,true)),el('small','','MongoDB: '+dt(row.mongodb_lastupdate_utc,true)));
  const differences=el('div','pm-mongo-differences'),names=row.changed_fields.map(key=>MONGO_METRICS.find(metric=>metric[0]===key)?.[1]).filter(Boolean);append(differences,el('span','',names.length?names.join(', '):pmMongoComparable(row)?'No numeric differences':'No comparable numeric metrics'));
  const detail=el('details','fold');append(detail,el('summary','','All metric pairs'),table(['Metric','Latest retained export','Latest stored MongoDB','Delta: MongoDB − export'],MONGO_METRICS.map(([key,label,unit,deltaUnit])=>[label,pmMongoNumber(row['export_'+key],unit),pmMongoNumber(row['mongo_'+key],unit),pmMongoNumber(row[key+'_delta'],deltaUnit,true)])));append(differences,detail);
  return [...deviceIdentityCells(metadata,{idNode:identity}),observations,differences,pmMongoMetricCell(row,'cpu_usage'),pmMongoMetricCell(row,'cpu_temperature'),pmMongoMetricCell(row,'uptime_seconds'),pmMongoMetricCell(row,'peripheral_count')];
 });
 append(clear($('pm-mongo-table')),table([...deviceIdentityHeaders(),'Observation timestamps (UTC)','Numeric differences / all metrics','CPU usage','CPU temperature','Machine runtime (seconds)','Peripherals'],contents));
 $('pm-mongo-count').textContent=nf(rows.length)+' of '+nf(MONGOD.length)+' device comparisons. Filters do not change the downloaded comparison files.';
}
function setupPmMongo(){
 const panel=$('pm-mongo-panel');if(!panel)return;
 if(MONGO.available!==true){const node=$('pm-mongo-unavailable');node.hidden=false;append(node,el('strong','','Latest comparison unavailable'),el('p','',MONGO.note||'No verified latest MongoDB comparison is available for this saved export.'),el('p','','The data owner can run sync-mongodb, then regenerate this PM workspace.'));$('pm-mongo-badge').textContent='Not captured / needs refresh';return}
 $('pm-mongo-ready').hidden=false;$('pm-mongo-badge').textContent='Latest snapshot · '+nf(MONGOD.length)+' devices';
 $('pm-mongo-snapshot').textContent='MongoDB read observed: '+dt(MONGO.observed_at_utc,true)+' · snapshot '+String(MONGO.snapshot_id||'not supplied')+' · compared with saved export '+String(MONGO.export_run_id||'not supplied')+'. Values can be outside the CSV export window.';
 const summary=MONGO.summary||{};[['Devices compared',MONGOD.length],['MongoDB update newer',summary.mongo_newer_observation||0],['Numeric metric differences',summary.devices_with_metric_differences||0],['Comparable numeric metrics',summary.devices_with_comparable_metrics||0],['MongoDB dynamic not observed',summary.mongo_dynamic_not_observed||0],['Export dynamic not observed',summary.export_dynamic_not_observed||0]].forEach(([label,value])=>stat($('pm-mongo-summary'),label,nf(value)));
 append($('pm-mongo-downloads'),pmMongoDownload('mongodb_comparison.csv','Latest comparison CSV ↓'),pmMongoDownload('mongodb_comparison.json','Latest comparison JSON ↓'));
 const limitations=$('pm-mongo-limitations');if(MONGO.scope)append(limitations,el('p','desc',MONGO.scope));const list=el('ul','contentlist');(Array.isArray(MONGO.limitations)?MONGO.limitations:[]).forEach(value=>append(list,el('li','',value)));append(limitations,list);
 ['pm-mongo-search','pm-mongo-change-filter','pm-mongo-status-filter'].forEach(id=>$(id).addEventListener(id==='pm-mongo-search'?'input':'change',renderPmMongo));$('pm-mongo-clear').addEventListener('click',()=>{['pm-mongo-search','pm-mongo-change-filter','pm-mongo-status-filter'].forEach(id=>$(id).value='');renderPmMongo()});renderPmMongo();
}
"""
_PM_SCRIPT += "\n" + _PM_MONGO_SCRIPT

_WORKSPACE_AI_HTML = r"""<section class="panel workspace-ai-panel" id="workspace-ai-summary" aria-label="Claude analysis draft">
<div class="ptitle"><h2>Claude analysis draft</h2><span class="badge amber">Advisory draft · PM review required</span></div>
<p class="desc">Review the evidence, dates and limitations before using this draft in a customer report. Generated interpretations are not verified root causes or confirmed outcomes.</p>
<p class="desc workspace-ai-source" id="workspace-ai-source"></p><div class="workspace-ai-text" id="workspace-ai-text"></div><div class="downloadgrid" id="workspace-ai-downloads"></div></section>"""

_WORKSPACE_AI_SCRIPT = r"""
function setupWorkspaceAi(){
 const panel=$('workspace-ai-summary'),draft=R.ai_summary;if(!panel||!draft||draft.available!==true)return;
 $('workspace-ai-source').textContent='Model: '+draft.model+' · Generated '+dt(draft.generated_at_utc,true)+' · '+String(draft.audience||'').toUpperCase()+' audience · Evidence SHA-256: '+draft.facts_sha256;
 $('workspace-ai-text').textContent=draft.text;
 const files=[['ai_summary.md','Analysis draft Markdown ↓'],['ai_summary.metadata.json','Draft source metadata JSON ↓'],['ai_summary.facts.json','Evidence facts JSON ↓']];
 files.forEach(([path,label])=>{if(!Array.isArray(R.pm_available_evidence)||!R.pm_available_evidence.includes(path))return;const link=el('a','download',label);link.href=path;link.download='';append($('workspace-ai-downloads'),link)});
}
"""
_PM_SCRIPT += "\n" + _WORKSPACE_AI_SCRIPT
_PM_STYLE += "\n.workspace-ai-panel{margin-bottom:20px;border-top:3px solid #c69a4b}.workspace-ai-source{overflow-wrap:anywhere}.workspace-ai-text{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;line-height:1.7;color:var(--ink);max-height:650px;overflow:auto;padding:14px;background:#f7f9fc;border:1px solid var(--line);border-radius:9px}.workspace-ai-panel .downloadgrid{margin-top:15px}\n"
_PM_STYLE += r"""
.pm-mongo-panel .pm-mongo-note{font-size:11.5px;line-height:1.7;background:#f5f8fc;border-left:3px solid #87a9db;padding:11px 14px;margin:14px 0 18px;color:var(--sub)}.pm-mongo-panel .statline{flex-wrap:wrap}.pm-mongo-panel .statline>div{min-width:130px}.pm-mongo-panel .filters{margin-top:18px}.pm-mongo-panel .tablewrap{max-height:650px}.pm-mongo-panel td{vertical-align:top}.pm-mongo-identity{display:flex;flex-direction:column;gap:7px;min-width:155px;max-width:220px;white-space:normal}.pm-mongo-identity small{color:var(--sub)}.pm-mongo-observations{display:flex;flex-direction:column;gap:8px;min-width:190px}.pm-mongo-observations .badge{align-self:flex-start;white-space:normal}.pm-mongo-observations small{font-size:10px}.pm-mongo-differences{min-width:180px;max-width:270px;white-space:normal;font-size:11px}.pm-mongo-differences .fold{margin-top:10px}.pm-mongo-differences .tablewrap{max-width:650px}.pm-mongo-differences td{min-width:100px;white-space:normal}.pm-mongo-metric{min-width:115px;font-size:11px;display:flex;flex-direction:column;gap:7px}.pm-mongo-metric>div{display:flex;justify-content:space-between;gap:10px}.pm-mongo-metric small{font-size:9.5px;color:var(--sub)}.pm-mongo-delta{border-top:1px solid var(--line);padding-top:6px;color:#365c8e}.pm-mongo-panel .downloadgrid{margin:15px 0}.pm-mongo-panel .pm-unavailable{margin-top:18px}@media(max-width:560px){.pm-mongo-panel .filters label{width:100%}.pm-mongo-panel .filters select{width:100%}.pm-mongo-panel .statline>div{min-width:110px}}
"""


_REPLAY_SCRIPT = r"""
function replayClass(row){
 if(!['WARNING','ERROR'].includes(row.current_status)||!['observed_change','state_change'].includes(row.change_kind))return 'not_applicable';
 const status=row.evidence?.replay?.status;
 return ['likely','possible','unresolved','not_applicable'].includes(status)?status:'unavailable';
}
function replayFilterMatch(row,filter){
 if(!filter)return true;
 const status=replayClass(row);
 return filter==='unresolved'?status==='unresolved'||status==='unavailable':status===filter;
}
function replayName(value){
 const raw=String(value||'Criterion'),key=raw.replace(/[^a-z0-9]/gi,'').toLowerCase();
 return ({cpuutilization:'CPU usage',cpuusage:'CPU usage',cputemperature:'CPU temperature',diskutilization:'Disk usage',memoryutilization:'Memory usage',batteryutilization:'Battery usage',peripheral:'Peripheral status',systemuptime:'Machine runtime'})[key]||raw.replace(/_/g,' ').replace(/([a-z])([A-Z])/g,'$1 $2');
}
function replayCountProgress(item){
 const modeled=num(item.modeled_occurrence)?nf(item.modeled_occurrence):'unknown',required=num(item.required_consecutive)?nf(item.required_consecutive):'unknown',continuous=num(item.contiguous_observed_run)?nf(item.contiguous_observed_run):'unknown';
 return 'Modeled '+modeled+' / '+required+' required · contiguous observed '+continuous;
}
function replayFlagText(value){return String(value||'').replace(/_/g,' ')}
function replayPendingCriteria(replay,recordedStatus){
 const source=Array.isArray(replay?.pending_criteria)?replay.pending_criteria:Array.isArray(replay?.criteria)?replay.criteria:[];
 return source.filter(item=>item&&item.enabled===true&&['WARNING','ERROR'].includes(item.criterion_status)&&item.criterion_status===recordedStatus);
}
function replayContributorCell(row){
 const status=replayClass(row),node=el('div','replay-cell');
 if(status==='not_applicable'){append(node,el('span','subtle','—'));node.title='Consecutive replay is assessed for recorded WARNING/ERROR changes only.';return node}
 const replay=row.evidence?.replay||{},likely=Array.isArray(replay.likely_contributors)?replay.likely_contributors:[],possible=Array.isArray(replay.possible_contributors)?replay.possible_contributors:[],items=likely.length?likely:possible;
 append(node,badge(status==='likely'?'Likely contributors':status==='possible'?'Possible contributors':status==='unavailable'?'Replay unavailable':'Unresolved',status==='likely'?'teal':'amber'));
 items.slice(0,3).forEach(item=>{const line=el('div','replay-mini');append(line,el('b','',replayName(item.criterion_type)+(item.criterion_status?' · '+item.criterion_status:'')),el('small','',replayCountProgress(item)));append(node,line)});
 if(items.length>3)append(node,el('small','subtle','+'+nf(items.length-3)+' other criteria; see evidence'));
 if(!items.length){const pending=replayPendingCriteria(replay,row.current_status);if(pending.length){pending.slice(0,3).forEach(item=>{const line=el('div','replay-mini');append(line,el('b','','Pending: '+replayName(item.criterion_type)+' · '+item.criterion_status),el('small','',replayCountProgress(item)),el('small','subtle','Pending modeled criterion · context only'));append(node,line)});if(pending.length>3)append(node,el('small','subtle','+'+nf(pending.length-3)+' pending criteria; see evidence'))}else append(node,el('small','subtle',status==='unavailable'?'No saved replay assessment.':'No likely contributor established from the retained sequence.'))};
 const flags=Array.isArray(replay.coverage_flags)?replay.coverage_flags:[];
 append(node,el('small','replay-qualifier','Conditional estimate; not an exact cause'+(flags.length?' · '+flags.slice(0,2).map(replayFlagText).join(' · '):'')));
 if(replay.matches_recorded===false)append(node,el('small','danger','Modeled aggregate differs from the recorded state.'));
 const more=el('button','textbtn','Replay evidence');more.addEventListener('click',()=>{const fold=more.closest('tr')?.querySelector('td:last-child details');if(fold){fold.open=true;fold.scrollIntoView({block:'nearest'})}});append(node,more);
 return node;
}
function replayMembership(item,replay){
 const key=value=>String(value?.criterion_type||'')+'|'+String(value?.criterion_status||''),target=key(item);
 if(Array.isArray(replay?.likely_contributors)&&replay.likely_contributors.some(value=>key(value)===target))return 'likely';
 if(Array.isArray(replay?.possible_contributors)&&replay.possible_contributors.some(value=>key(value)===target))return 'possible';
 return 'modeled';
}
function replayMembershipLabel(role){return role==='likely'?'Likely contributor':role==='possible'?'Possible contributor':'Modeled criterion state · context only'}
function replayCriterionCard(item,role='modeled'){
 const card=el('section','criterion-card replay-card'),head=el('div','ptitle');
 append(head,el('h3','',replayName(item.criterion_type)),badge(replayMembershipLabel(role),role==='likely'?'teal':role==='possible'?'amber':''),badge(item.criterion_status||'State not recorded',item.criterion_status==='ERROR'?'red':'amber'));append(card,head);
 const facts=el('div','replay-facts');[['Modeled count / required',(num(item.modeled_occurrence)?nf(item.modeled_occurrence):'Unknown')+' / '+(num(item.required_consecutive)?nf(item.required_consecutive):'Unknown')],['Contiguous observed run',num(item.contiguous_observed_run)?nf(item.contiguous_observed_run):'Unknown'],['Value / integer comparison',evidenceValue(item.value)+' / '+evidenceValue(item.integer_value)],['Enabled criterion',evidenceValue(item.enabled)],['Modeled qualification',evidenceValue(item.modeled_qualified)],['Contiguous qualification',evidenceValue(item.contiguous_qualified)]].forEach(([label,value])=>append(facts,fact(label,value)));append(card,facts);
 const bounds=[];[['compare_type','Comparison'],['bound_warning','Warning bound'],['bound_error','Error bound'],['previous_criterion_status','Previous criterion state'],['sequence_start_utc','Sequence start'],['sequence_end_utc','Sequence end']].forEach(([key,label])=>{if(item[key]!==undefined&&item[key]!==null)bounds.push([label,key.endsWith('_utc')?statusTime(item[key]):evidenceValue(item[key])])});
 if(bounds.length)append(card,table(['Rule / sequence','Value'],bounds));
 const sequence=Array.isArray(item.sequence_evidence)?item.sequence_evidence.slice(-5):[];
 if(sequence.length){append(card,el('p','desc','Latest '+nf(sequence.length)+' retained values in this evidence sequence:'),table(['Logged time','Value','Integer value','Criterion state'],sequence.map(point=>[statusTime(point.logged_at_utc),evidenceValue(point.value),evidenceValue(point.integer_value),point.criterion_status||'Not recorded'])))}
 const flags=Array.isArray(item.coverage_flags)?item.coverage_flags:[];if(flags.length)append(card,el('p','replay-qualifier',flags.map(replayFlagText).join(' · ')));
 const refs=el('details','fold');append(refs,el('summary','','Technical source references'));
 const referenceRows=[];sequence.forEach((point,index)=>{[['source_ref','Metric'],['dynamic_source_ref','Dynamic']].forEach(([key,label])=>{if(point[key])evidencePairs(point[key]).forEach(([field,value])=>referenceRows.push([String(index+1)+' · '+label+' · '+field,value]))})});
 if(referenceRows.length)append(refs,table(['Reference','Value'],referenceRows));else append(refs,el('p','desc','No per-value source reference was supplied.'));append(card,refs);
 return card;
}
function appendReplayDetail(node,row){
 const status=replayClass(row);if(status==='not_applicable')return;
 const replay=row.evidence?.replay;if(!replay||typeof replay!=='object'){append(node,el('p','desc','No saved consecutive-sequence replay is available for this WARNING/ERROR change.'));return}
 const section=el('section','replay-detail');append(section,title('Observed-sequence contributor replay','Conditional replay under the confirmed policy. Counts are modeled from retained observations, not actual backend counters or exact causes. WARNING↔ERROR continues a bad run; sampling can hide a counter reset.'));
 const facts=el('div','replay-facts');append(facts,fact('Replay assessment',status),fact('Modeled aggregate',replay.modeled_aggregate??'Unknown'),fact('Matches recorded state',evidenceValue(replay.matches_recorded)));append(section,facts);
 const likely=Array.isArray(replay.likely_contributors)?replay.likely_contributors:[],possible=Array.isArray(replay.possible_contributors)?replay.possible_contributors:[],all=Array.isArray(replay.criteria)?replay.criteria:[],items=likely.length||possible.length?[...likely,...possible]:all;
 const used=new Set();items.forEach(item=>{const key=String(item.criterion_type||'')+'|'+String(item.criterion_status||'');if(!used.has(key)){used.add(key);append(section,replayCriterionCard(item,replayMembership(item,replay)))}});
 if(!items.length)append(section,el('p','desc','No criterion contributor could be resolved from the retained inputs.'));
 if(all.length){const others=el('details','fold');append(others,el('summary','','All modeled criteria and count progress'),table(['Criterion','Replay role','Modeled state','Enabled','Count / required','Contiguous run','Modeled qualified'],all.map(item=>[replayName(item.criterion_type),replayMembershipLabel(replayMembership(item,replay)),item.criterion_status||'Unknown',evidenceValue(item.enabled),(num(item.modeled_occurrence)?nf(item.modeled_occurrence):'Unknown')+' / '+(num(item.required_consecutive)?nf(item.required_consecutive):'Unknown'),num(item.contiguous_observed_run)?nf(item.contiguous_observed_run):'Unknown',evidenceValue(item.modeled_qualified)])));append(section,others)};
 const flags=[...(Array.isArray(replay.coverage_flags)?replay.coverage_flags:[]),...(Array.isArray(replay.assumptions)?replay.assumptions:[])];
 if(flags.length){const list=el('ul','contentlist');flags.forEach(flag=>append(list,el('li','',replayFlagText(flag))));append(section,list)}
 const source=el('details','fold');append(source,el('summary','','Replay input source references'));const pairs=[];[['metric_source_ref','Metric input'],['dynamic_source_ref','Dynamic input']].forEach(([key,label])=>{if(replay[key])evidencePairs(replay[key]).forEach(([field,value])=>pairs.push([label+' · '+field,value]))});
 if(pairs.length)append(source,table(['Reference','Value'],pairs));else append(source,el('p','desc','No replay input reference supplied.'));append(section,source);append(node,section);
}
function renderReplaySummary(node){
 const replay=H.consecutive_replay||{},targets=statusRows().filter(row=>['WARNING','ERROR'].includes(row.current_status)&&['observed_change','state_change'].includes(row.change_kind)),counts={likely:0,possible:0,unresolved:0};
 targets.forEach(row=>{const status=replayClass(row);if(status==='likely'||status==='possible')counts[status]++;else counts.unresolved++});
 const strip=el('section','replay-summary'),top=el('div','ptitle');append(top,el('h3','','Observed-sequence replay'),badge(nf(targets.length)+' WARNING/ERROR changes'));append(strip,top);
 const facts=el('div','replay-counts');[['Likely contributors',counts.likely],['Possible contributors',counts.possible],['Unresolved / unavailable',counts.unresolved]].forEach(([label,count])=>append(facts,append(el('div'),el('b','',nf(count)),el('span','',label))));append(strip,facts);
 append(strip,el('p','desc','Modeled count progress under policy '+String(replay.policy_version??'confirmation')+'. A replay match is a likely contributor, not a unique historical cause. WARNING↔ERROR keeps a bad run; missing or sampled observations can conceal a counter reset.'));
 if(replay.available!==true)append(strip,el('p','replay-qualifier','The saved consecutive replay is unavailable or has not been computed for this export.'));
 const details=el('details','fold');append(details,el('summary','','Replay assumptions, coverage and summary'));
 if(replay.summary&&typeof replay.summary==='object')append(details,table(['Summary field','Value'],evidencePairs(replay.summary)));
 if(replay.quality&&typeof replay.quality==='object')append(details,table(['Coverage field','Value'],evidencePairs(replay.quality)));
 if(Array.isArray(replay.limitations)){const list=el('ul','contentlist');replay.limitations.forEach(text=>append(list,el('li','',text)));append(details,list)}
 append(strip,details);append(node,strip);
}
"""

_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _REPLAY_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n.replay-cell{white-space:normal;min-width:235px;max-width:310px}.replay-mini{margin-top:8px}.replay-mini b{font-size:11.5px;display:block}.replay-mini small{font-size:10.5px;line-height:1.5}.replay-qualifier{display:block;font-size:10.5px;line-height:1.6;color:#886326;margin-top:7px}.replay-detail{margin-top:18px;padding-top:15px;border-top:1px solid var(--line)}.replay-detail .desc{font-size:11px}.replay-facts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:10px 0}.replay-facts .fact{padding:10px}.replay-facts .fact b{font-size:13px;overflow-wrap:anywhere}.replay-facts .fact small{font-size:9.5px}.replay-summary{border-top:1px solid var(--line);padding-top:15px;margin-top:15px}.replay-counts{display:flex;gap:22px;flex-wrap:wrap;margin-top:10px}.replay-counts>div{display:flex;align-items:baseline;gap:7px}.replay-counts b{font-size:19px;color:var(--navy)}.replay-counts span{font-size:11px;color:var(--sub)}@media(max-width:650px){.replay-facts{grid-template-columns:repeat(2,minmax(0,1fr))}.replay-counts{gap:10px 20px}.replay-cell{min-width:215px}}\n"


_REBOOT_SCRIPT = r"""
const REBOOT=R.reboot_history&&typeof R.reboot_history==='object'?R.reboot_history:{available:false},REBOOT_EVENTS=Array.isArray(REBOOT.events)?REBOOT.events:[];
let rebootPage=0,rebootLedgerSetup=false;
function rebootAssessment(value){return ({likely:'Likely reboot',possible:'Possible reboot',not_supported:'Not supported / counter anomaly'})[value]||'Unresolved assessment'}
function rebootConfidence(value){return ({high:'High',medium:'Medium',low:'Low',unresolved:'Unresolved'})[value]||'Not supplied'}
function rebootPeriod(value){return ({report_week:'Report week',baseline:'Baseline',outside_window:'Outside export window',event_time_unknown:'Unknown event time'})[value]||'Scope not supplied'}
function rebootUptime(value){return num(value)?dur(value)+' · '+nf(value,2)+' s':'Unavailable'}
function rebootRows(){return REBOOT_EVENTS.filter(row=>row&&typeof row==='object').slice().sort((a,b)=>String(b.estimated_boot_at_utc||b.observed_at_utc||'').localeCompare(String(a.estimated_boot_at_utc||a.observed_at_utc||'')))}
function rebootRowMatches(row,filters={}){
 if(filters.assessment&&row.assessment!==filters.assessment)return false;
 if(filters.confidence&&row.confidence!==filters.confidence)return false;
 if(filters.device&&row.device_id!==filters.device)return false;
 const scope=filters.scope||'selected';
 if(['selected','window','all'].includes(scope)){
  if(['outside_window','event_time_unknown'].includes(row.period))return false;
  if(typeof metricPeriodContains==='function'?!metricPeriodContains(row.estimated_boot_at_utc):row.period!=='report_week')return false;
 }else if(row.period!==scope)return false;
 if(filters.query){const d=D.find(item=>item.device_id===row.device_id),text=String(filters.query).toLowerCase();if(![row.device_id,d?.device_name,d?.label,row.explanation,row.event_id].some(value=>String(value||'').toLowerCase().includes(text)))return false}
 return true;
}
function rebootDownloads(node,deviceId=''){
 if(REBOOT.available!==true)return;
 [['reboot_events.csv','Full reboot evidence CSV ↓'],['reboot_quality.json','Reboot evidence quality JSON ↓']].forEach(([path,label])=>{if(Array.isArray(R.pm_available_evidence)&&!R.pm_available_evidence.includes(path))return;const a=el('a','download',label);a.href=path;a.download='';append(node,a)});
 if(deviceId)append(node,el('span','subtle','Downloads cover the complete customer; filter the CSV by this full DeviceID.'));
}
function rebootEvidence(row){
 const fold=el('details','fold');fold.style.marginTop='0';fold.style.paddingTop='0';fold.style.borderTop='0';append(fold,el('summary','','Sequence and source evidence'),el('p','desc',row.explanation||'No event explanation was retained.'));
 append(fold,el('p','replay-qualifier','Assessment and confidence are conditional on retained uptime observations; this is not confirmation of a reboot command or physical recovery.'));
 const facts=[['Assessment',rebootAssessment(row.assessment)],['Conditional confidence',rebootConfidence(row.confidence)],['Estimated boot',statusTime(row.estimated_boot_at_utc)],['Observed at',statusTime(row.observed_at_utc)],['Previous uptime',rebootUptime(row.previous_uptime_seconds)],['Current uptime',rebootUptime(row.current_uptime_seconds)],['Observation gap',minutes(row.observation_gap_minutes)],['Time scope',rebootPeriod(row.period)]];
 if(num(row.boot_epoch_shift_seconds))facts.push(['Boot-epoch shift',nf(row.boot_epoch_shift_seconds,2)+' s']);
 append(fold,table(['Evidence','Value'],facts));
 const sequence=Array.isArray(row.sequence_evidence)?row.sequence_evidence.slice(-5):[];
 if(sequence.length)append(fold,el('p','desc','Up to five retained sequence readings:'),table(['Logged time','Device time','Machine uptime','Estimated boot'],sequence.map(point=>[statusTime(point.logged_at_utc),statusTime(point.device_timestamp_utc),rebootUptime(point.system_uptime_seconds),statusTime(point.estimated_boot_at_utc)])));
 else append(fold,el('p','desc','No additional sequence readings were retained for this candidate.'));
 if(Array.isArray(row.quality_flags)&&row.quality_flags.length){const list=el('ul','contentlist');row.quality_flags.forEach(flag=>append(list,el('li','',String(flag).replace(/_/g,' '))));append(fold,list)};
 const refs=el('details','fold'),pairs=[];append(refs,el('summary','','Technical source references'));
 [['source_ref','Current observation'],['previous_source_ref','Previous observation']].forEach(([key,label])=>{if(row[key])evidencePairs(row[key]).forEach(([field,value])=>pairs.push([label+' · '+field,value]))});
 sequence.forEach((point,index)=>{if(point.source_ref)evidencePairs(point.source_ref).forEach(([field,value])=>pairs.push(['Sequence '+String(index+1)+' · '+field,value]))});
 if(pairs.length)append(refs,table(['Reference','Value'],pairs));else append(refs,el('p','desc','No source references were supplied.'));append(fold,refs);return fold;
}
function rebootTable(rows,includeDevice=true){
 return table([...(includeDevice?deviceIdentityHeaders():[]),'Estimated boot (UTC)','Observed at (UTC)','Previous uptime','Current uptime','Observation gap','Assessment','Conditional confidence','Time scope','Explanation / evidence'],rows.map(row=>{
  const device=D.find(d=>d.device_id===row.device_id),assessment=badge(rebootAssessment(row.assessment),row.assessment==='likely'?'teal':row.assessment==='possible'?'amber':''),confidence=badge(rebootConfidence(row.confidence));confidence.title='Conditional evidence confidence; not physical or command verification.';
  const explanation=el('div','reboot-explanation');append(explanation,el('p','',row.explanation||'No retained explanation.'),rebootEvidence(row));
  return [...(includeDevice?deviceIdentityCells(device||{device_id:row.device_id}):[]),statusTime(row.estimated_boot_at_utc),statusTime(row.observed_at_utc),rebootUptime(row.previous_uptime_seconds),rebootUptime(row.current_uptime_seconds),minutes(row.observation_gap_minutes),assessment,confidence,badge(rebootPeriod(row.period),row.period==='outside_window'?'amber':''),explanation];
 }));
}
function renderRebootTable(reset=false){
 if(reset)rebootPage=0;
 const filters={query:$('reboot-search').value,device:$('reboot-device-filter').value,assessment:$('reboot-assessment-filter').value,confidence:$('reboot-confidence-filter').value,scope:$('reboot-scope-filter').value};
 const rows=rebootRows().filter(row=>rebootRowMatches(row,filters)),size=100,pages=Math.max(1,Math.ceil(rows.length/size));rebootPage=Math.min(rebootPage,pages-1);
 append(clear($('reboot-table')),rebootTable(rows.slice(rebootPage*size,(rebootPage+1)*size)));
 $('reboot-record-count').textContent=nf(rows.length)+' matching candidate / counter checks'+(filters.scope==='selected'?' · '+metricPeriodLabel().toLowerCase():' · diagnostic scope');
 $('reboot-pagination').textContent=rows.length?nf(rebootPage*size+1)+'–'+nf(Math.min(rows.length,(rebootPage+1)*size))+' of '+nf(rows.length)+' retained checks':'No matching retained checks';
 $('reboot-prev').disabled=rebootPage===0;$('reboot-next').disabled=rebootPage>=pages-1;
}
function renderRebootLedger(){
 $('reboot-window').textContent=metricPeriodRange()+'. Accepted-event KPIs include only likely / possible candidates with an estimated boot in this selected range. Unknown-time and outside-export checks require an explicit diagnostic scope.';
 if(REBOOT.available!==true){empty($('reboot-table'),'A reboot-event ledger has not been generated for this saved export. Legacy runtime decreases are diagnostics, not a validated count of reboot events.');$('reboot-record-count').textContent='Ledger unavailable';$('reboot-prev').disabled=true;$('reboot-next').disabled=true;return}
 const selected=rebootRows().filter(row=>rebootRowMatches(row,{scope:'selected'})),holder=clear($('reboot-summary')),strip=el('div','replay-counts');
 [['Accepted events · '+metricPeriodLabel().toLowerCase(),metricPeriod().summary.reboot_events,'reboot-selected-count'],['Likely inferred events',selected.filter(row=>row.assessment==='likely').length],['Possible inferred events',selected.filter(row=>row.assessment==='possible').length],['Unsupported checks · selected period',selected.filter(row=>row.assessment==='not_supported').length]].forEach(([label,value,id])=>{const count=el('b','',nf(value));if(id)count.id=id;append(strip,append(el('div'),count,el('span','',label)))});append(holder,strip);
 append(holder,el('p','desc','Likely and possible candidates remain inferred events. Unsupported counter anomalies are shown for review and excluded from accepted-event KPIs. The shared period filter applies to timed checks; separate diagnostic scopes never change the selected-period totals.'));
 const method=el('details','fold');append(method,el('summary','','Reboot method, coverage and limitations'));if(REBOOT.quality&&typeof REBOOT.quality==='object')append(method,table(['Quality field','Value'],evidencePairs(REBOOT.quality)));if(Array.isArray(REBOOT.limitations)){const list=el('ul','contentlist');REBOOT.limitations.forEach(item=>append(list,el('li','',item)));append(method,list)}append(holder,method);
 if(!rebootLedgerSetup){
  rebootLedgerSetup=true;[...new Set(REBOOT_EVENTS.map(row=>row.assessment).filter(Boolean))].sort().forEach(value=>{const option=el('option','',rebootAssessment(value));option.value=value;$('reboot-assessment-filter').append(option)});
  [...new Set(REBOOT_EVENTS.map(row=>row.device_id).filter(Boolean))].sort().forEach(value=>{const device=D.find(row=>row.device_id===value),option=el('option','',value+(device?.device_name||device?.label?' · '+(device.device_name||device.label):''));option.value=value;$('reboot-device-filter').append(option)});
  ['reboot-search','reboot-device-filter','reboot-assessment-filter','reboot-confidence-filter','reboot-scope-filter'].forEach(id=>$(id).addEventListener(id==='reboot-search'?'input':'change',()=>renderRebootTable(true)));
  $('reboot-clear-filters').addEventListener('click',()=>{['reboot-search','reboot-device-filter','reboot-assessment-filter','reboot-confidence-filter'].forEach(id=>$(id).value='');$('reboot-scope-filter').value='selected';renderRebootTable(true)});
  $('reboot-prev').addEventListener('click',()=>{rebootPage--;renderRebootTable()});$('reboot-next').addEventListener('click',()=>{rebootPage++;renderRebootTable()});
  rebootDownloads(clear($('reboot-downloads')));
 }
 renderRebootTable(true);
}
function appendRebootDetail(body,id){
 if(REBOOT.available!==true)return;
 const rows=rebootRows().filter(row=>row.device_id===id&&rebootRowMatches(row,{scope:'selected'})),section=el('section','panel stack');append(section,title('Reboot evidence · '+metricPeriodLabel().toLowerCase(),'Latest 20 retained timed event/counter checks for this device in the selected range. Estimated boot times and confidence are conditional; they do not prove a reboot command or physical recovery.'));
 const accepted=rows.filter(row=>['likely','possible'].includes(row.assessment));
 append(section,el('p','desc',nf(accepted.length)+' accepted candidates in the selected range. Unknown-time or outside-export diagnostics are available in the full customer CSV and are excluded from this count.'));
 if(rows.length)append(section,rebootTable(rows.slice(0,20),false));else append(section,el('p','desc','No retained timed reboot candidates were identified in this selected range. This does not establish that no physical reboot occurred.'));
 const downloads=el('div','downloadgrid');rebootDownloads(downloads,id);append(section,downloads);append(body,section);
}
"""

_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _REBOOT_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n#reboot-ledger{margin-bottom:20px}.reboot-explanation{white-space:normal;min-width:220px;max-width:420px;font-size:11.5px;line-height:1.6}.reboot-explanation .fold{margin-top:10px}.reboot-explanation .tablewrap{max-height:340px}.reboot-explanation td{white-space:normal;min-width:125px;max-width:340px;overflow-wrap:anywhere}#reboot-device-filter{max-width:390px}@media(max-width:560px){#reboot-device-filter{max-width:240px}}\n"


_DEVICE_IDENTITY_SCRIPT = r"""
const DEVICE_IDENTITY_COLUMNS=[['device_id','DeviceID'],['device_name','Device name'],['model','Model'],['group_name','Group'],['sql_registered_at','Registered date']];
const SQL_REGISTRATION_LIMIT='SQL ViperNode.RegisterDate: the ViperNode record creation time as stored; timezone unconfirmed. Inactive pre-enrollment and bundle records can receive this date before activation. It may predate activation, DPS registration or IoT Hub enrollment and is not proof of their completion.';
const KEYGEN_FIRST_SEEN_LIMIT='The timestamp is the earliest retained FuncEndSuccess41000 key-return-path log in the saved search range, before response/delivery. This path can repeat on reboot. It is not proof of first-ever enrollment, response delivery, DPS registration or IoT Hub completion.';
function keygenFirstSeen(device){const value=device?.first_keygen_success_at_utc;if(typeof value!=='string'||!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value))return false;return !Number.isNaN(new Date(value).getTime())}
function registrationStoredValue(device){const value=device?.sql_registered_at||device?.registered_at_sql;return typeof value==='string'&&value.trim()?value:''}
function deviceRegistrationCell(device){
 const value=registrationStoredValue(device),node=el('div','identity-registration');node.title=SQL_REGISTRATION_LIMIT;
 append(node,el('span','metadata-cell',value||'Not available'));
 if(value){append(node,badge('SQL','teal'),el('small','identity-scope','Timezone as stored / unconfirmed'))}
 return node;
}
function deviceIdentityHeaders(){return DEVICE_IDENTITY_COLUMNS.map(pair=>pair[1])}
function deviceIdentityData(value){
 const supplied=value&&typeof value==='object'?value:{device_id:String(value||'')},id=String(supplied.device_id||''),saved=D.find(item=>item.device_id===id)||{},catalog=Array.isArray(R.pm_raw_export?.devices)?R.pm_raw_export.devices.find(item=>item.device_id===id):null;
 const merged={...saved,...(catalog||{}),...supplied,device_id:id};
 ['device_name','label','model','group_name','enrolled_at_utc','first_keygen_success_at_utc'].forEach(key=>{if(typeof merged[key]!=='string'||!merged[key].trim())merged[key]=[supplied[key],catalog?.[key],saved[key]].find(item=>typeof item==='string'&&item.trim())||''});
 ['sql_registered_at','registered_at_sql','sql_registered_at_timezone'].forEach(key=>{
  if(catalog&&('sql_registered_at' in catalog||'registered_at_sql' in catalog))merged[key]=typeof catalog[key]==='string'?catalog[key]:'';
  else if(typeof merged[key]!=='string'||!merged[key].trim())merged[key]=[supplied[key],saved[key]].find(item=>typeof item==='string'&&item.trim())||'';
 });
 if(!merged.metadata_source||typeof merged.metadata_source!=='object'||!Object.keys(merged.metadata_source).length)merged.metadata_source=catalog?.metadata_source||saved.metadata_source||{};
 return merged;
}
function deviceIdentityGroup(device,providedNode){
 const catalog=Array.isArray(R.pm_raw_export?.devices)?R.pm_raw_export.devices.find(item=>item.device_id===device.device_id):null,current=R.pm_raw_export?.group_hierarchy?.available===true;
 if(providedNode||(catalog&&typeof pmGroupCell==='function')){
  const node=providedNode||pmGroupCell(catalog);if(current)append(node,el('small','identity-scope','Current SQL snapshot; not historical membership'));return node;
 }
 const node=el('div','identity-group'),paths=Array.isArray(device.group_paths)?device.group_paths.filter(value=>typeof value==='string'&&value):[];
 if(paths.length){paths.forEach(path=>append(node,el('div','',path)));append(node,el('small','identity-scope','Current supplied snapshot; not historical membership'))}
 else{append(node,metadataCell(device,'group_name'));if(metadataValue(device,'group_name'))append(node,el('small','identity-scope','Supplied mapping; time scope not verified'))};
 return node;
}
function deviceIdentityCells(value,options={}){
 const device=deviceIdentityData(value),id=options.idNode||el('div');
 if(!options.idNode)append(id,deviceButton(device.device_id,deviceName(device)),metadataBadge(device));
 return [id,metadataCell(device,'device_name'),metadataCell(device,'model'),deviceIdentityGroup(device,options.groupNode),deviceRegistrationCell(device)];
}
"""

_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _DEVICE_IDENTITY_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n.identity-scope{display:block;margin-top:5px;font-size:9.5px;line-height:1.45;color:var(--sub);font-weight:400}.identity-group{min-width:130px;max-width:245px;white-space:normal;overflow-wrap:anywhere}#page-devices>.sectionlabel{margin-top:26px}#page-devices>.panel+#reboot-ledger{margin-top:20px}\n"


_DEVICE_METRIC_HELP_HTML = """
<p id="device-report-period" class="desc"></p>
<div class="device-metric-guide" aria-label="Device column definitions">
 <div><h3 id="device-readings-title">Dynamic readings · report week</h3><p id="device-readings-help"></p></div>
 <div><h3 id="device-faults-title">Peripheral fault episodes · report week</h3><p id="device-faults-help"></p></div>
</div>
<p id="device-cpu-help" class="desc"></p><p id="device-count-help" class="desc"></p>
"""

_DEVICE_METRIC_HELP_SCRIPT = r"""
function renderDeviceMetricGuide(){
 $('device-report-period').textContent=metricPeriodRange()+'. Dynamic reading, peripheral episode and reboot counts use this selection. CPU and temperature statistics and charts follow the selected range. Runtime, boot estimates, connection evidence and telemetry gaps also follow the selected range. Count candidates and recommended actions use the selected range with an independent earlier count reference.';
 $('device-readings-title').textContent='Dynamic readings · '+metricPeriodLabel().toLowerCase();$('device-faults-title').textContent='Peripheral fault episodes · '+metricPeriodLabel().toLowerCase();
 $('device-readings-help').textContent='Retained dynamic-data observations logged in the selected range, after exact duplicate removal. Missing readings alone do not prove downtime.';
 const cadence=R.rules?.expected_interval_minutes,gap=num(cadence)&&cadence>0?nf(cadence*2)+' minutes':'twice the expected reporting interval';
 $('device-faults-help').textContent='Consecutive error or disconnected observations for one peripheral form one episode. A category change, healthy reading, missing peripheral or gap over '+gap+' ends the run. Episodes are recomputed for the selected range and include runs observed into it that began earlier. Whole-run sample counts can include earlier retained readings. Unknown states are separate; continuous downtime is not confirmed.';
 $('device-cpu-help').textContent='CPU and temperature p95 / max follow the '+metricPeriodLabel().toLowerCase()+'. Percentiles are calculated from valid retained readings in that range, not averages of daily or device percentiles. Exact duplicate removal does not establish complete capture; sampling and missing telemetry still apply.'+(metricPeriodCpuAvailable()?'':selectedMetricPeriod==='full_window'?' This saved analysis has no full-period CPU statistics; those cells and charts remain unavailable.':' Legacy weekly scalar statistics are shown where recorded; selected-period daily series are unavailable.');
 $('device-count-help').textContent='Count-reduction candidates use an independent earlier reference, never the selected range itself. Missing reference evidence leaves counts unavailable, not zero. '+countReferenceDescription(metricPeriodCountReference());
}
"""

_HTML = _HTML.replace('<div id="device-table"></div><div class="downloadgrid metric-period-downloads"></div>', _DEVICE_METRIC_HELP_HTML + '<div id="device-table"></div><div class="downloadgrid metric-period-downloads"></div>', 1)
_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _DEVICE_METRIC_HELP_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n.device-metric-guide{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px;margin:12px 0 18px;padding:15px;background:#f6f9fd;border:1px solid var(--line);border-radius:9px}.device-metric-guide h3{font-size:12px;margin-bottom:5px}.device-metric-guide p{font-size:11.5px;line-height:1.6;color:var(--sub)}@media(max-width:900px){.device-metric-guide{grid-template-columns:1fr}}\n"


_METRIC_PERIOD_SCRIPT = r"""
const MP=R.metric_periods&&typeof R.metric_periods==='object'?R.metric_periods:{available:false};
let selectedMetricPeriod='report_week',metricPeriodSetup=false,peripheralCategorySetup=false,fleetMetricSetup=false,openDeviceId='';
function metricTimestamp(value){if(typeof value!=='string'||!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value))return null;const stamp=new Date(value).getTime();return Number.isFinite(stamp)?stamp:null}
function validMetricPeriod(key){
 const period=MP.periods?.[key],start=metricTimestamp(period?.start_utc),end=metricTimestamp(period?.end_utc);
 if(MP.available!==true||MP.schema_version!==1||!period||start===null||end===null||start>=end||!period.devices||typeof period.devices!=='object'||Array.isArray(period.devices))return false;
 if(!['device_readings','peripheral_fault_episodes','peripheral_unknown_episodes','reboot_events','reporting_devices'].every(field=>num(period.summary?.[field])&&period.summary[field]>=0))return false;
 const expectedStart=metricTimestamp(key==='full_window'?W.start_utc:W.report_start_utc),expectedEnd=metricTimestamp(W.end_utc);
 return (expectedStart===null||start===expectedStart)&&(expectedEnd===null||end===expectedEnd);
}
function fullMetricPeriodAvailable(){return validMetricPeriod('report_week')&&validMetricPeriod('full_window')&&Array.isArray(MP.peripheral_incidents_full_window)}
function metricPeriod(key=selectedMetricPeriod){
 if(validMetricPeriod(key)&&(key!=='full_window'||fullMetricPeriodAvailable()))return MP.periods[key];
 const readings=D.length&&D.every(device=>num(device.report_samples))?D.reduce((sum,device)=>sum+device.report_samples,0):null;
 return {start_utc:W.report_start_utc,end_utc:W.end_utc,summary:{device_readings:readings,peripheral_fault_episodes:S.peripheral_fault_episodes,peripheral_unknown_episodes:S.peripheral_unknown_episodes,reboot_events:S.possible_restarts,reporting_devices:S.report_devices},devices:null};
}
function metricPeriodLabel(){return selectedMetricPeriod==='full_window'?'Full export':'Report week'}
function metricPeriodDays(period){const start=metricTimestamp(period.start_utc),end=metricTimestamp(period.end_utc);return start===null||end===null?'':nf((end-start)/86400000,1)+' days'}
function metricPeriodExactDate(value){const stamp=metricTimestamp(value);if(stamp===null)return 'Not supplied';return /Z$/i.test(value)?value:new Date(stamp).toISOString().replace('.000Z','Z')}
function metricPeriodRange(){const period=metricPeriod();return metricPeriodLabel()+': '+metricPeriodExactDate(period.start_utc)+' to '+metricPeriodExactDate(period.end_utc)+' · UTC, start inclusive / end exclusive'}
function metricPeriodContains(value){const stamp=metricTimestamp(value),period=metricPeriod(),start=metricTimestamp(period.start_utc),end=metricTimestamp(period.end_utc);return stamp!==null&&start!==null&&end!==null&&stamp>=start&&stamp<end}
function metricPeriodCpuAvailable(){return validMetricPeriod(selectedMetricPeriod)&&metricPeriod().cpu_statistics_available===true}
function cpuStatistic(value,key){return num(value)&&value>=(key.startsWith('cpu_temperature')&&!key.endsWith('_samples')?-273.15:0)?value:null}
function metricPeriodCpuFields(source){
 const fields={};['cpu_usage_p95','cpu_usage_max','cpu_usage_samples','cpu_temperature_p95','cpu_temperature_max','cpu_temperature_samples'].forEach(key=>fields[key]=cpuStatistic(source?.[key],key));return fields;
}
function metricPeriodCpuSummary(){
 if(metricPeriodCpuAvailable()){const summary=metricPeriod().summary;return {...metricPeriodCpuFields(summary),devices_with_cpu_usage:cpuStatistic(summary.devices_with_cpu_usage,'devices_with_cpu_usage'),devices_with_cpu_temperature:cpuStatistic(summary.devices_with_cpu_temperature,'devices_with_cpu_temperature')}}
 if(selectedMetricPeriod==='full_window')return {...metricPeriodCpuFields(null),devices_with_cpu_usage:null,devices_with_cpu_temperature:null};
 return {...metricPeriodCpuFields(S),devices_with_cpu_usage:D.filter(device=>cpuStatistic(device.cpu_usage_p95,'cpu_usage_p95')!==null).length,devices_with_cpu_temperature:D.filter(device=>cpuStatistic(device.cpu_temperature_p95,'cpu_temperature_p95')!==null).length};
}
function metricPeriodCpuSeries(deviceId=''){
 if(!metricPeriodCpuAvailable())return [];
 const period=metricPeriod(),rows=deviceId?period.cpu_device_series?.[deviceId]:period.cpu_daily_rollup;
 return Array.isArray(rows)?rows.filter(row=>row&&typeof row==='object').map(row=>({...row,cpu_usage_p95:cpuStatistic(row.cpu_usage_p95,'cpu_usage_p95'),cpu_temperature_p95:cpuStatistic(row.cpu_temperature_p95,'cpu_temperature_p95')})):[];
}
const CONNECTION_RUNTIME_NUMBERS=['connection_records_used','connection_offline_episodes','connection_intervals_with_conflicting_telemetry','conflicting_connection_intervals','estimated_offline_minutes','business_hours_offline_minutes','unknown_connection_minutes','known_connection_minutes','unobserved_gap_count','unobserved_gap_minutes','latest_uptime_seconds','max_uptime_seconds','runtime_samples'];
function metricPeriodConnectivityAvailable(){return validMetricPeriod(selectedMetricPeriod)&&metricPeriod().connectivity_runtime_available===true}
function metricPeriodCountActionsAvailable(){return validMetricPeriod(selectedMetricPeriod)&&metricPeriod().count_reduction_actions_available===true}
function metricPeriodActions(){return metricPeriodCountActionsAvailable()?(Array.isArray(metricPeriod().action_candidates)?metricPeriod().action_candidates:[]):selectedMetricPeriod==='report_week'?A:[]}
function metricPeriodShortageCandidates(deviceId=''){
 const rows=metricPeriodCountActionsAvailable()?(Array.isArray(metricPeriod().shortage_candidates)?metricPeriod().shortage_candidates:[]):selectedMetricPeriod==='report_week'?D.flatMap(device=>(Array.isArray(device.shortage_candidates)?device.shortage_candidates:[]).map(row=>({...row,device_id:device.device_id}))):[];
 return deviceId?rows.filter(row=>row.device_id===deviceId):rows;
}
function metricPeriodCountFields(device,metrics){
 const source=metricPeriodCountActionsAvailable()?metrics:selectedMetricPeriod==='report_week'?device:null,fields={};
 ['shortage_candidate_episodes','peripheral_baseline_count','cpu_threshold_candidate_episodes'].forEach(key=>fields[key]=num(source?.[key])&&source[key]>=0?source[key]:null);
 if(metricPeriodCountActionsAvailable()&&source?.count_reduction_reference?.available===false)fields.peripheral_baseline_count=null;
 if(fields.peripheral_baseline_count===null)fields.shortage_candidate_episodes=null;
 fields.shortage_candidates=Array.isArray(source?.shortage_candidates)?source.shortage_candidates:[];
 const observed=source?.latest_peripheral_observed_utc,hasObservation=metricPeriodContains(observed);
 fields.latest_peripheral_count=hasObservation&&num(source?.latest_peripheral_count)&&source.latest_peripheral_count>=0?source.latest_peripheral_count:null;
 fields.latest_peripheral_observed_utc=hasObservation?observed:null;
 fields.latest_peripheral_ids=hasObservation&&Array.isArray(source?.latest_peripheral_ids)?source.latest_peripheral_ids.filter(value=>typeof value==='string'):[];
 fields.latest_peripheral_observation_status=hasObservation&&typeof source?.latest_peripheral_observation_status==='string'?source.latest_peripheral_observation_status:'no_valid_observation';
 fields.latest_peripheral_in_selected_period=hasObservation;
 fields.count_reduction_reference=source?.count_reduction_reference&&typeof source.count_reduction_reference==='object'?source.count_reduction_reference:null;
 return fields;
}
function metricPeriodCountSummary(){
 if(metricPeriodCountActionsAvailable()){const summary=metricPeriod().summary,fields={};['shortage_candidate_episodes','known_shortage_candidate_episodes','devices_with_count_reference','devices_without_count_reference','action_candidates','cpu_threshold_candidate_episodes'].forEach(key=>fields[key]=num(summary[key])&&summary[key]>=0?summary[key]:null);return fields}
 if(selectedMetricPeriod==='full_window')return {shortage_candidate_episodes:null,known_shortage_candidate_episodes:null,devices_with_count_reference:null,devices_without_count_reference:null,action_candidates:null,cpu_threshold_candidate_episodes:null};
 const devices=D.map(device=>metricPeriodCountFields(device,{})),known=devices.filter(device=>device.peripheral_baseline_count!==null),knownTotal=known.every(device=>num(device.shortage_candidate_episodes))?known.reduce((total,device)=>total+device.shortage_candidate_episodes,0):null;
 return {shortage_candidate_episodes:known.length===devices.length?knownTotal:null,known_shortage_candidate_episodes:knownTotal,devices_with_count_reference:known.length,devices_without_count_reference:devices.length-known.length,action_candidates:A.length,cpu_threshold_candidate_episodes:devices.every(device=>num(device.cpu_threshold_candidate_episodes))?devices.reduce((total,device)=>total+device.cpu_threshold_candidate_episodes,0):null};
}
function metricPeriodCountReference(device=null){
 if(metricPeriodCountActionsAvailable()){const source=device?.count_reduction_reference||(!device?metricPeriod().count_reduction_reference:null);return source&&typeof source==='object'?source:{status:'reference_unavailable'}}
 if(selectedMetricPeriod==='full_window')return {status:'reference_unavailable'};
 return {available:device?num(device.peripheral_baseline_count):undefined,status:'legacy_weekly_reference',start_utc:W.baseline_start_utc||W.start_utc,end_utc:W.baseline_end_utc||W.report_start_utc,source:'Earlier retained export observations',method:'Earlier-window observed count mode',sample_count:device?.peripheral_baseline_sample_count,mode_share:device?.peripheral_baseline_mode_share};
}
function countReferenceDescription(reference){
 const start=metricTimestamp(reference?.start_utc),end=metricTimestamp(reference?.end_utc),window=start!==null&&end!==null?metricPeriodExactDate(reference.start_utc)+' to '+metricPeriodExactDate(reference.end_utc)+' (UTC, end exclusive)':'Reference-window bounds unavailable';
 const warnings=Array.isArray(reference?.warnings)?reference.warnings.filter(value=>typeof value==='string').slice(0,3):[];
 return window+'. '+(typeof reference?.source==='string'?reference.source+'. ':'')+'Status: '+String(reference?.status||'unknown').replace(/_/g,' ')+'. The observed count mode is not verified expected inventory.'+(warnings.length?' '+warnings.join(' '):'');
}
function renderMetricPeriodActions(node,deviceId='',limit=6){
 if(selectedMetricPeriod==='full_window'&&!metricPeriodCountActionsAvailable())return empty(node,'Selected full-period recommendations are unavailable in this saved analysis. Weekly recommendations are not substituted.');
 const actions=metricPeriodActions();actionsList(node,deviceId?actions.filter(action=>action.device_id===deviceId):actions,limit);
}
function renderCountReductionPanel(){
 const summary=metricPeriodCountSummary(),reference=metricPeriodCountReference(),label=metricPeriodLabel().toLowerCase();
 $('count-reduction-scope').textContent=metricPeriodRange()+'. Count reductions require an independent reference ending before the selected range; the selected range is never used as its own expected inventory.';
 $('count-reference-notice').textContent=countReferenceDescription(reference)+' Reference coverage: '+nf(summary.devices_with_count_reference)+' devices with a reference; '+nf(summary.devices_without_count_reference)+' without one. Known candidates: '+nf(summary.known_shortage_candidate_episodes)+'. An unavailable total does not mean zero reductions.';
 const rows=metricPeriodShortageCandidates().slice(0,150);
 append(clear($('count-reduction-table')),table([...deviceIdentityHeaders(),'Reference count','Observed count','First observed','Last observed','Observed span','Whole-run readings','Recovery observation'],rows.map(row=>{const device=metricPeriodDevices().find(item=>item.device_id===row.device_id);return [...deviceIdentityCells({device_id:row.device_id}),nf(row.baseline_count??device?.peripheral_baseline_count),nf(row.observed_count),statusTime(row.first_observed_utc),statusTime(row.last_observed_utc),minutes(row.observed_span_minutes),nf(row.sample_count),row.recovery_observed?'Later count at or above reference observed':'Not observed / unresolved']})));
 $('count-reduction-count').textContent=nf(summary.shortage_candidate_episodes)+' candidates · '+label;countActionsDownloads(clear($('count-actions-downloads')));
}
function appendMetricPeriodPeripheralDetail(body,device){
 const section=el('section','panel stack'),label=metricPeriodLabel().toLowerCase(),reference=metricPeriodCountReference(device);
 section.id='peripheral-count-detail';
 append(section,title('Peripheral count evidence · '+label,'Device-local peripheral IDs identify reported ports or endpoints, not the same physical peripheral across different devices.'),el('p','desc',countReferenceDescription(reference)),table(['Observation','Recorded value'],[['Independent reference count',nf(device.peripheral_baseline_count)],['Reference observations',nf(reference.sample_count)],['Reference mode share',num(reference.mode_share)?pct(reference.mode_share*100):'Unavailable'],['Count-reduction candidates · '+label,nf(device.shortage_candidate_episodes)],['Latest valid observed count · '+label,nf(device.latest_peripheral_count)],['Observed at',metricPeriodExactDate(device.latest_peripheral_observed_utc)],['Observation status',device.latest_peripheral_observation_status==='latest_record_valid'?'Latest selected reading has a valid peripheral observation':device.latest_peripheral_observation_status==='latest_record_unavailable'?'Older valid selected observation; the latest selected reading has no valid peripheral list':'No valid peripheral observation in the selected range'],['Reported peripheral IDs',device.latest_peripheral_ids.length?device.latest_peripheral_ids.join(', '):device.latest_peripheral_count===0?'Valid empty peripheral list':'Not supplied']]));
 const rows=metricPeriodShortageCandidates(device.device_id).slice(-20);if(rows.length)append(section,title('Count-reduction candidate evidence','Latest up to 20 selected-period candidates; all rows remain in the CSV.'),table(['Reference count','Observed count','First observed','Last observed','Observed span'],rows.map(row=>[nf(row.baseline_count??device.peripheral_baseline_count),nf(row.observed_count),statusTime(row.first_observed_utc),statusTime(row.last_observed_utc),minutes(row.observed_span_minutes)])));
 append(body,section);
}
function countActionsDownloads(node){
 if(!['report_week','full_window'].some(key=>validMetricPeriod(key)&&MP.periods[key].count_reduction_actions_available===true))return;
 [['count_reduction_candidates.csv','Count-reduction candidates by period CSV ↓'],['recommended_actions.csv','Recommended actions by period CSV ↓']].forEach(([path,label])=>{if(Array.isArray(R.pm_available_evidence)&&!R.pm_available_evidence.includes(path))return;const link=el('a','download',label);link.href=path;link.download='';append(node,link)});
}
function fleetDeviceMinutes(value){return num(value)?nf(value,3)+' device-min':'Unavailable'}
function metricPeriodConnectivityFields(source){
 const fields={};CONNECTION_RUNTIME_NUMBERS.forEach(key=>fields[key]=num(source?.[key])&&source[key]>=0?source[key]:null);
 ['observation_start_utc','estimated_boot_at_utc','runtime_observed_at_utc','runtime_device_timestamp_utc'].forEach(key=>fields[key]=metricTimestamp(source?.[key])!==null?source[key]:null);
 const conflicts=fields.conflicting_connection_intervals??fields.connection_intervals_with_conflicting_telemetry;fields.conflicting_connection_intervals=conflicts;fields.connection_intervals_with_conflicting_telemetry=conflicts;return fields;
}
function metricPeriodConnectivitySummary(){
 if(metricPeriodConnectivityAvailable()){const summary=metricPeriod().summary;return {...metricPeriodConnectivityFields(summary),devices_with_runtime:num(summary.devices_with_runtime)?summary.devices_with_runtime:null,observation_device_minutes:num(summary.observation_device_minutes)?summary.observation_device_minutes:null}}
 if(selectedMetricPeriod==='full_window')return {...metricPeriodConnectivityFields(null),devices_with_runtime:null,observation_device_minutes:null};
 const sum=key=>D.length&&D.every(device=>num(device[key])&&device[key]>=0)?D.reduce((total,device)=>total+device[key],0):null,fields=metricPeriodConnectivityFields(S);
 ['estimated_offline_minutes','business_hours_offline_minutes','unknown_connection_minutes','known_connection_minutes','unobserved_gap_count','unobserved_gap_minutes','runtime_samples'].forEach(key=>fields[key]=sum(key));
 fields.connection_records_used=null;fields.connection_offline_episodes=num(S.connection_offline_episodes)?S.connection_offline_episodes:C.length;
 fields.conflicting_connection_intervals=num(S.conflicting_connection_intervals)?S.conflicting_connection_intervals:num(Q.connection_intervals_with_conflicting_telemetry)?Q.connection_intervals_with_conflicting_telemetry:C.filter(row=>row.conflicting_dynamic_telemetry===true).length;fields.connection_intervals_with_conflicting_telemetry=fields.conflicting_connection_intervals;
 const uptimes=D.map(device=>device.max_uptime_seconds).filter(value=>num(value)&&value>=0);fields.max_uptime_seconds=uptimes.length?Math.max(...uptimes):null;
 return {...fields,devices_with_runtime:D.filter(device=>num(device.latest_uptime_seconds)&&device.latest_uptime_seconds>=0).length,observation_device_minutes:null};
}
function metricPeriodConnections(){return metricPeriodConnectivityAvailable()?(Array.isArray(metricPeriod().connection_incidents)?metricPeriod().connection_incidents:[]):selectedMetricPeriod==='report_week'?C:[]}
function renderMetricPeriodQualityNotice(summary){
 const node=$('global-data-quality-message');if(!node)return;
 const sampling=Q.sampling_detected?'Sampling detected in '+nf(Q.sampling_weighted_rows||0)+' exported-history readings. ':'Complete capture of device transmissions is not proven. ',scope=metricPeriodLabel()+': ',conflicts=summary.conflicting_connection_intervals,intervals=summary.connection_offline_episodes;
 node.textContent='Saved V1.4 connection-event assessment. '+(R.export_status!=='complete'?'Partial export: the report may omit records. ':'')+sampling+scope+(num(conflicts)&&num(intervals)?nf(conflicts)+' of '+nf(intervals)+' recorded disconnected-state intervals contain dynamic readings. ':'connection counts are unavailable in this saved analysis. ')+'These intervals need review; they are not confirmed physical outages. A complete retained export does not prove physical availability.';
}
function appendMetricPeriodRuntimeDetail(body,device){
 const section=el('section','panel stack'),label=metricPeriodLabel().toLowerCase(),facts=el('div','facts');
 append(section,title('Runtime and saved V1.4 connection evidence · '+label,metricPeriodRange()+'. Runtime is the reported machine running duration, not availability or proof of a reboot command. Connection fields retain the historical EventId 2100-only assessment; use the V1.5 timeline for combined-evidence possible periods.'));
 [['Latest machine runtime · '+label,dur(device.latest_uptime_seconds),'runtime-latest'],['Maximum observed runtime · '+label,dur(device.max_uptime_seconds),'runtime-maximum'],['Valid runtime readings · '+label,nf(device.runtime_samples),'runtime-sample-count'],['Runtime observed at · '+label,metricPeriodExactDate(device.runtime_observed_at_utc),'runtime-observed-at'],['Runtime device time · '+label,metricPeriodExactDate(device.runtime_device_timestamp_utc),'runtime-device-time'],['Runtime boot estimate · '+label,metricPeriodExactDate(device.estimated_boot_at_utc),'runtime-boot-estimate']].forEach(([name,value,id])=>{const node=fact(name,value);node.id=id;append(facts,node)});
 append(section,facts,el('p','desc','Runtime samples are selected by their log timestamp. A runtime-derived boot estimate requires the source device timestamp. Machine uptimes are never added across devices.'),table(['Selected-period connection / observation measure','Recorded value'],[['Observation starts',metricPeriodExactDate(device.observation_start_utc)],['Connection events',nf(device.connection_records_used)],['Recorded disconnected intervals',nf(device.connection_offline_episodes)],['Intervals with conflicting Dynamic Data',nf(device.conflicting_connection_intervals)],['Recorded disconnected-state span',minutes(device.estimated_offline_minutes)],['Business-hours overlap',minutes(device.business_hours_offline_minutes)],['Known connection minutes',minutes(device.known_connection_minutes)],['Unknown connection minutes',minutes(device.unknown_connection_minutes)],['Telemetry gaps',nf(device.unobserved_gap_count)],['Unobserved telemetry time',minutes(device.unobserved_gap_minutes)+' · not proof of downtime']]));
 if(!metricPeriodConnectivityAvailable())append(section,el('p','desc',selectedMetricPeriod==='full_window'?'Selected full-period connection and runtime statistics are unavailable in this saved analysis. Weekly values are not substituted.':'Legacy weekly measures are shown where retained; bounded connection-event counts and runtime observation timestamps may be unavailable.'));
 append(body,section);
}
function metricPeriodDevice(device){
 if(!device)return device;const period=metricPeriod(),metrics=period.devices?.[device.device_id]||{},cpu=metricPeriodCpuAvailable()?metricPeriodCpuFields(metrics):metricPeriodCpuFields(selectedMetricPeriod==='report_week'?device:null),connection=metricPeriodConnectivityFields(metricPeriodConnectivityAvailable()?metrics:selectedMetricPeriod==='report_week'?device:null),counts=metricPeriodCountFields(device,metrics);
 if(!metricPeriodConnectivityAvailable())connection.connection_records_used=null;
 if(!period.devices)return {...device,...cpu,...connection,...counts};
 const value=key=>num(metrics[key])&&metrics[key]>=0?metrics[key]:null;
 return {...device,...cpu,...connection,...counts,report_samples:value('device_readings'),peripheral_fault_episodes:value('peripheral_fault_episodes'),peripheral_unknown_episodes:value('peripheral_unknown_episodes'),possible_restart_candidates:value('reboot_events')};
}
function metricPeriodDevices(){return D.map(metricPeriodDevice)}
function metricPeriodIncidents(){return selectedMetricPeriod==='full_window'&&fullMetricPeriodAvailable()?MP.peripheral_incidents_full_window:P}
function metricPeriodDownloads(node){
 if(!validMetricPeriod('report_week'))return;
 const files=[['device_period_metrics.csv','Device statistics by period CSV ↓'],['peripheral_incidents_full_window.csv','Full-export peripheral episodes CSV ↓']];if(validMetricPeriod('full_window')&&MP.periods.full_window.connectivity_runtime_available===true)files.push(['connection_incidents_full_window.csv','Full-export connection evidence CSV ↓']);
 files.forEach(([path,label])=>{if(Array.isArray(R.pm_available_evidence)&&!R.pm_available_evidence.includes(path))return;const link=el('a','download',label);link.href=path;link.download='';append(node,link)});
}
function renderMetricPeriodOverview(){
 const summary=metricPeriod().summary,label=metricPeriodLabel().toLowerCase(),holder=$('overview-kpis');clear(holder);
 [['Devices with Dynamic Data · '+label,summary.reporting_devices,'Observed devices; full inventory not assumed',''],['Peripheral fault episodes · '+label,summary.peripheral_fault_episodes,'Observed error / disconnection episodes','amber'],[REBOOT.available?'Possible reboot events · '+label:'Legacy runtime decreases · report week',summary.reboot_events,REBOOT.available?'Likely / possible inferred events; no command proof':'Legacy diagnostic; not a reboot-event count','teal'],['Dynamic readings · '+label,summary.device_readings,'Retained observations after exact duplicate removal','']].forEach(([name,value,note,tone])=>append(holder,append(el('article','kpi '+tone),el('span','eyebrow',name),el('strong','',nf(value)),el('span','kfoot',note))));
 const faults=metricPeriodDevices().filter(device=>(device.peripheral_fault_episodes||0)>0);$('focus-count').textContent=nf(faults.length);$('focus-period').textContent=metricPeriodLabel()+' focus';$('focus-copy').textContent=nf(faults.length)+' devices have observed peripheral fault or disconnection episodes in the '+label+'. Open Peripherals for the selected-period ranking and episode evidence. Suggested actions below use selected-period evidence.';
 renderMetricPeriodActions($('top-actions'));$('top-actions-scope').textContent=metricPeriodLabel()+': '+nf(metricPeriodCountSummary().action_candidates)+' recommendation candidates from selected-period evidence. Missing count references can leave count-reduction coverage incomplete; these are suggested checks, not diagnoses.';
}
function updateMetricPeriodLabels(){
 $('metric-period-range').textContent=metricPeriodRange()+(fullMetricPeriodAvailable()?'':' · Full-export counts are unavailable in this saved analysis; weekly evidence remains available.');
 const labels={'peripheral-ranks-period':'Devices ranked by observed episodes in the '+metricPeriodLabel().toLowerCase()+'. Select a device for named peripheral evidence.','peripheral-table-period':'The first 150 matching '+metricPeriodLabel().toLowerCase()+' episodes are shown. Episode totals use recomputed sequences, not daily prorating. Whole-run reading counts may include observations before the selected range.','restart-ranking-title':'Reboot candidates · '+metricPeriodLabel().toLowerCase(),'reboot-ledger-title':'Reboot evidence · '+metricPeriodLabel().toLowerCase()};
 Object.entries(labels).forEach(([id,text])=>{const node=$(id);if(node)node.textContent=text});
 const link=$('peripheral-episodes-download');if(link){link.href=selectedMetricPeriod==='full_window'?'peripheral_incidents_full_window.csv':'peripheral_incidents.csv';link.textContent=metricPeriodLabel()+' peripheral episodes CSV ↓'}
 const connectionLink=$('connection-evidence-download');if(connectionLink){connectionLink.hidden=selectedMetricPeriod==='full_window'&&!metricPeriodConnectivityAvailable();connectionLink.href=selectedMetricPeriod==='full_window'?'connection_incidents_full_window.csv':'connection_incidents.csv';connectionLink.textContent=metricPeriodLabel()+' connection evidence CSV ↓'}
 renderDeviceMetricGuide();
}
function changeMetricPeriod(value){
 const next=value==='full_window'&&fullMetricPeriodAvailable()?'full_window':'report_week';selectedMetricPeriod=next;$('metric-period-filter').value=next;$('reboot-scope-filter').value='selected';
 updateMetricPeriodLabels();renderMetricPeriodOverview();renderConnectivity();renderPeripherals();renderRuntime();renderDeviceTable();
 if($('device-dialog').open&&openDeviceId)openDevice(openDeviceId);
 $('live').textContent=metricPeriodLabel()+' selected. Reading, peripheral episode and reboot counts, CPU and temperature statistics and charts updated. Connection evidence, runtime observations, telemetry gaps, count-reduction candidates and recommendations updated.';
}
function setupMetricPeriodSelector(){
 if(metricPeriodSetup)return;metricPeriodSetup=true;const select=$('metric-period-filter');clear(select);
 [['report_week','Report week · '+metricPeriodDays(metricPeriod('report_week')),false],['full_window',fullMetricPeriodAvailable()?'Full export · '+metricPeriodDays(metricPeriod('full_window')):'Full export · unavailable',!fullMetricPeriodAvailable()]].forEach(([value,label,disabled])=>{const option=el('option','',label);option.value=value;option.disabled=disabled;append(select,option)});
 select.value='report_week';select.addEventListener('change',()=>changeMetricPeriod(select.value));updateMetricPeriodLabels();
 document.querySelectorAll('.metric-period-downloads').forEach(node=>{clear(node);metricPeriodDownloads(node)});
}
"""

_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _METRIC_PERIOD_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n.metric-period-panel{background:#fff;border:1px solid var(--line);border-left:4px solid var(--blue);border-radius:10px;padding:13px 16px;margin-bottom:20px}.metric-period-panel label{display:flex;gap:12px;align-items:center;flex-wrap:wrap;font-size:12px;font-weight:650;color:var(--navy)}.metric-period-panel select{border:1px solid #cbd9e9;border-radius:8px;padding:7px 10px;background:#f6f9fd;color:var(--navy);font-weight:650}.metric-period-range{font-size:11.5px;color:var(--sub);margin-top:9px;overflow-wrap:anywhere}.metric-period-panel .desc{font-size:11px;margin:7px 0 0}\n"


_CONNECTION_HISTORY_HTML = r"""
<section class="panel stack" id="connection-history-ledger" aria-label="Raw device-to-IoT-Hub connection events">
 <div class="ptitle"><h2>Device → IoT Hub connection event logs</h2><span id="connection-history-count" class="badge">Ledger unavailable</span></div>
 <p id="connection-history-window" class="desc"></p>
 <aside class="notice" id="connection-history-notice"><strong>Raw retained events, including repeats</strong>Each row is an EventId 2100 connection log. The connected Boolean describes device-to-IoT-Hub connection reporting; it is separate from peripheral.isOnline and backend health status. Repeated states and exact duplicates remain. These logs do not establish complete physical connection history.</aside>
 <p class="desc">lastUpdate is the connection function’s Unix-seconds processing timestamp. It is not the dynamic payload’s msgTimestamp or the original IoT Hub event time. Logged at is the trace timestamp. Sampling weights cannot reconstruct missing events.</p>
 <div class="filters">
  <input id="connection-history-search" type="search" placeholder="Search full DeviceID, name, model or group" aria-label="Search raw connection events">
  <label>Device <select id="connection-history-device"><option value="">All retained event devices</option></select></label>
  <label>Connected <select id="connection-history-state"><option value="">Both Boolean values</option><option value="true">true</option><option value="false">false</option></select></label>
  <label>Ledger period <select id="connection-history-scope"><option value="full_window">Full saved window · independent</option><option id="connection-history-selected-option" value="selected_period">Selected Statistics period · log time</option></select></label>
  <label>Order <select id="connection-history-order"><option value="newest">Newest log first</option><option value="oldest">Oldest log first</option></select></label>
  <button id="connection-history-clear" class="textbtn" type="button">Clear ledger filters</button>
 </div>
 <p id="connection-history-filter-scope" class="desc"></p>
 <div class="connection-history-graphs">
  <div id="connection-history-graph-summary" class="statline" aria-live="polite"></div>
  <section class="connection-history-chart-card" aria-label="Device connectivity overview">
   <div class="ptitle"><h3>Possible disconnection periods</h3><span class="subtle">Observed connectivity · Function log time, UTC</span></div>
   <p class="desc">A reported false opens a possible disconnection period. A later reported true or qualifying fresh Dynamic Data record closes it. Repeated false logs retain the original start; silence does not create a disconnection. Dashed spans remain evidence for follow-up, not confirmed physical downtime.</p>
   <p id="connection-history-combined-policy" class="desc"></p>
   <div class="filters connection-timeline-controls"><label>Timeline zoom <select id="connection-history-timeline-zoom"><option value="full">Full ledger range</option><option value="7d">7 days</option><option value="24h">24 hours</option><option value="6h">6 hours</option></select></label><button id="connection-history-timeline-prev-window" class="textbtn" type="button">← Earlier</button><button id="connection-history-timeline-next-window" class="textbtn" type="button">Later →</button><span id="connection-history-timeline-range" class="desc"></span></div>
   <fieldset id="connection-history-review-schedule" class="connection-review-schedule"><legend>UTC review schedule <span class="badge">Browser only · example default</span></legend><p class="desc">Highlight a schedule for investigation. The default Mon–Fri 09:00–18:00 UTC is an example, not confirmed store opening hours. Changes affect this browser view only; saved assessments and CSVs remain unchanged.</p><div class="filters"><label>Start (UTC) <input id="connection-history-review-start" type="time" value="09:00" step="60"></label><label>End (UTC) <input id="connection-history-review-end" type="time" value="18:00" step="60"></label><button id="connection-history-review-apply" class="textbtn" type="button">Apply schedule</button><button id="connection-history-review-reset" class="textbtn" type="button">Reset example</button></div><div class="connection-review-weekdays" role="group" aria-label="UTC review weekdays"><label><input id="connection-history-review-weekday-1" type="checkbox" checked>Mon</label><label><input id="connection-history-review-weekday-2" type="checkbox" checked>Tue</label><label><input id="connection-history-review-weekday-3" type="checkbox" checked>Wed</label><label><input id="connection-history-review-weekday-4" type="checkbox" checked>Thu</label><label><input id="connection-history-review-weekday-5" type="checkbox" checked>Fri</label><label><input id="connection-history-review-weekday-6" type="checkbox">Sat</label><label><input id="connection-history-review-weekday-0" type="checkbox">Sun</label></div><label class="connection-review-focus"><input id="connection-history-review-focus" type="checkbox">Business-hours focus · dim out-of-schedule evidence</label><p id="connection-history-review-error" class="connection-review-error" role="alert" hidden></p><p id="connection-history-review-summary" class="desc" aria-live="polite"></p></fieldset>
   <div class="filters connection-occurrence-toggles"><label><input id="connection-history-show-dynamic" type="checkbox" checked>Show every Dynamic Data occurrence · tick</label><label><input id="connection-history-show-static" type="checkbox" checked>Show every Static Data occurrence · square</label></div>
   <div class="connection-timeline-legend"><span class="connected">C · Observed connectivity</span><span class="disconnected">D · Possible disconnection</span><span class="uncertain">Diagnostic / ordering caveat</span><span class="unknown">No prior evidence / exact-time ambiguity</span><span class="marker">● Retained EventId 2100 marker</span><span class="dynamic-marker">◆ Fresh Dynamic Data boundary</span><span class="occurrence-dynamic">│ Dynamic occurrences · all clocks</span><span class="occurrence-static">□ Static occurrences · state-neutral</span><span class="review-window">UTC review windows · example</span></div>
   <p id="connection-history-timeline-summary" class="desc" aria-live="polite"></p>
   <div id="connection-history-timeline" class="connection-timeline-viewport" tabindex="0" aria-label="Scrollable device connectivity timeline"></div>
   <div class="filters"><span id="connection-history-timeline-pagination" class="subtle"></span><button id="connection-history-timeline-prev-devices" class="textbtn" type="button">← Previous devices</button><button id="connection-history-timeline-next-devices" class="textbtn" type="button">Next devices →</button></div>
   <div id="connection-history-timeline-evidence" class="connection-timeline-evidence" aria-live="polite">Select or focus a marker or dashed span to inspect its evidence.</div>
   <section class="connection-occurrence-inspector" aria-label="Dynamic and Static occurrence inspection"><div class="ptitle"><h3>Data occurrence evidence</h3><span id="connection-history-occurrence-position" class="subtle">Select a Dynamic tick or Static square</span></div><div class="filters"><button id="connection-history-occurrence-prev" class="textbtn" type="button" disabled>← Previous occurrence</button><button id="connection-history-occurrence-next" class="textbtn" type="button" disabled>Next occurrence →</button></div><div id="connection-history-occurrence-evidence" aria-live="polite">Select or focus a data track, then use Previous/Next or the arrow keys to inspect every timestamp group and its retained source rows.</div></section>
   <p id="connection-history-timeline-note" class="desc"></p>
   <aside class="connection-timeline-value"><strong>How inefi helps</strong><span>Centralized device visibility helps focus follow-up on where and when issues were reported. Link confirmed actions and outcomes to measure the operational benefit.</span></aside>
  </section>
 </div>
 <div id="connection-history-table"></div>
 <div class="filters"><span id="connection-history-pagination" class="subtle" aria-live="polite"></span><button id="connection-history-prev" class="textbtn" type="button">← Previous</button><button id="connection-history-next" class="textbtn" type="button">Next →</button></div>
 <div class="downloadgrid" id="connection-history-downloads"></div>
</section>
"""

_CONNECTION_HISTORY_SCRIPT = r"""
const CONNECTION_HISTORY=R.connection_history&&typeof R.connection_history==='object'?R.connection_history:{available:false},CONNECTION_HISTORY_EVENTS=Array.isArray(CONNECTION_HISTORY.events)?CONNECTION_HISTORY.events:[];
const CONNECTION_HISTORY_INDEX=CONNECTION_HISTORY_EVENTS.map((row,index)=>({row,index,timeKey:connectionHistoryTimeKey(row.logged_at_utc)}));
let connectionHistorySetup=false,connectionHistoryPageNumber=0;
const connectionHistoryMetadataCache=new Map();
function connectionHistoryMetadata(deviceId){
 if(!connectionHistoryMetadataCache.has(deviceId)){const value=typeof deviceIdentityData==='function'?deviceIdentityData({device_id:deviceId}):(D.find(device=>device.device_id===deviceId)||{device_id:deviceId});connectionHistoryMetadataCache.set(deviceId,value)}
 return connectionHistoryMetadataCache.get(deviceId);
}
function connectionHistoryTime(value){return metricTimestamp(value)===null?'Unavailable':metricPeriodExactDate(value)}
function connectionHistoryRaw(value){return value===null||value===undefined?'Unavailable':String(value)}
function connectionHistoryTimeKey(value){
 const stamp=metricTimestamp(value);if(stamp===null)return null;
 const fraction=String(value).match(/\.(\d+)(?:Z|[+-]\d{2}:?\d{2})$/i)?.[1]||'';
 return new Date(stamp).toISOString().slice(0,19)+'.'+fraction.padEnd(16,'0');
}
function connectionHistoryInSelectedPeriod(value){
 if(R.pm_context_available===false)return false;
 const period=typeof metricPeriod==='function'?metricPeriod():{start_utc:W.report_start_utc,end_utc:W.end_utc},stamp=connectionHistoryTimeKey(value),start=connectionHistoryTimeKey(period.start_utc),end=connectionHistoryTimeKey(period.end_utc);
 return stamp!==null&&start!==null&&end!==null&&stamp>=start&&stamp<end;
}
function connectionHistoryRows(filters={}){
 const query=String(filters.query||'').trim().toLowerCase();
 return CONNECTION_HISTORY_INDEX.filter(({row})=>{
  if(filters.device&&row.device_id!==filters.device)return false;
  if(filters.state==='true'&&row.connected!==true||filters.state==='false'&&row.connected!==false)return false;
  if(filters.scope==='selected_period'&&!connectionHistoryInSelectedPeriod(row.logged_at_utc))return false;
  if(query){const metadata=connectionHistoryMetadata(row.device_id),values=[row.device_id,metadata.device_name,metadata.label,metadata.model,metadata.group_name,...(Array.isArray(metadata.group_paths)?metadata.group_paths:[]),...(Array.isArray(metadata.group_names)?metadata.group_names:[])];if(!values.some(value=>String(value||'').toLowerCase().includes(query)))return false}
  return true;
 }).sort((left,right)=>{
  const a=left.timeKey,b=right.timeKey;
  if(a===null&&b!==null)return 1;if(a!==null&&b===null)return -1;
  if(a!==null&&b!==null&&a!==b)return a.localeCompare(b)*(filters.order==='oldest'?1:-1);
  return String(left.row.device_id).localeCompare(String(right.row.device_id))||String(left.row.source_path||'').localeCompare(String(right.row.source_path||''))||(Number(left.row.source_line_number)||0)-(Number(right.row.source_line_number)||0)||left.index-right.index;
 }).map(value=>value.row);
}
function connectionHistoryPage(rows,page=0,size=100){
 const pageCount=Math.max(1,Math.ceil(rows.length/size)),index=Math.min(Math.max(0,page),pageCount-1),start=index*size;
 return {rows:rows.slice(start,start+size),page:index,pageCount,total:rows.length,start:rows.length?start+1:0,end:Math.min(rows.length,start+size)};
}
function connectionHistoryDownloads(node){
 if(CONNECTION_HISTORY.available!==true)return;
 [['device_connection_events.csv','All retained connection events CSV ↓'],['device_connection_events.jsonl','Allowlisted raw connection events JSONL ↓'],['device_connection_events_quality.json','Connection event provenance and quality JSON ↓'],...(R.connectivity_evidence?.available===true?[['connectivity_evidence_v1_5.json','V1.5 compact Dynamic Data evidence JSON ↓'],['connectivity_evidence_v1_5_quality.json','V1.5 Dynamic Data evidence quality JSON ↓'],['connectivity_dynamic_evidence_v1_5.csv','All retained Dynamic Data clock evidence CSV ↓']]:[]),...(R.static_occurrences?.available===true?[['static_occurrences_v1_5_1.json','All retained Static occurrences JSON ↓'],['static_occurrences_v1_5_1_quality.json','Static occurrence provenance and quality JSON ↓'],['static_data_occurrences_v1_5_1.csv','All retained Static Data occurrences CSV ↓']]:[])].forEach(([path,label])=>{if(Array.isArray(R.pm_available_evidence)&&!R.pm_available_evidence.includes(path))return;const link=el('a','download',label);link.href=path;link.download='';append(node,link)});
}
function connectionHistoryEvidence(row){
 const fold=el('details','fold connection-history-evidence');append(fold,el('summary','','Message and source evidence'));
 if(typeof row.raw_message==='string'&&row.raw_message)append(fold,el('pre','connection-history-message',row.raw_message));else append(fold,el('p','desc','Original message unavailable or omitted by the portable evidence allowlist.'));
 const pairs=[['EventId','2100'],['Operation ID',connectionHistoryRaw(row.operation_id||null)],['Source JSONL',connectionHistoryRaw(row.source_path)],['Physical source line',connectionHistoryRaw(row.source_line_number)]];
 if(row.sql_result_tuple_text)pairs.push(['Logged SQL result tuple',String(row.sql_result_tuple_text)]);
 append(fold,table(['Recorded field','Value'],pairs),el('p','desc','Source references identify the existing local JSONL. SQL tuple positions are retained text; they are not a physical connection diagnosis.'));
 return fold;
}
function connectionHistoryTable(rows){
 return table([...deviceIdentityHeaders(),'Logged at (UTC)','Device connected','lastUpdate (Unix seconds)','lastUpdate processing time (UTC)','Sampling item_count','Evidence'],rows.map(row=>{
  const metadata=connectionHistoryMetadata(row.device_id),knownContext=D.some(device=>device.device_id===row.device_id),identity=knownContext?deviceIdentityCells(metadata):deviceIdentityCells(metadata,{idNode:el('span','connection-history-device-id',row.device_id)}),state=badge('connected: '+String(row.connected),row.connected?'teal':'amber'),weight=el('span','',connectionHistoryRaw(row.item_count));
  state.title='Logged device-to-IoT-Hub connected Boolean; separate from peripheral.isOnline and backend health status.';
  if(num(Number(row.item_count))&&Number(row.item_count)>1)weight.title='Sampling weight exceeds one. Missing original events are not reconstructed.';
  return [...identity,connectionHistoryTime(row.logged_at_utc),state,connectionHistoryRaw(row.lastUpdate),connectionHistoryTime(row.last_update_utc),weight,connectionHistoryEvidence(row)];
 }));
}
let connectionHistoryTimelineZoom='full',connectionHistoryTimelineOffset=0,connectionHistoryTimelineDevicePage=0,connectionHistoryTimelineSignature='',connectionHistoryTimelineEvidenceSignature='';
const CONNECTION_HISTORY_REVIEW_DEFAULT={start:'09:00',end:'18:00',weekdays:[1,2,3,4,5]};
let connectionHistoryReviewSchedule={...CONNECTION_HISTORY_REVIEW_DEFAULT,weekdays:[...CONNECTION_HISTORY_REVIEW_DEFAULT.weekdays]},connectionHistoryReviewFocus=false,connectionHistoryReviewActiveWindows=[],connectionHistoryConflictCache=null;
const connectionHistoryTimelineModelCache={key:null,value:null};
function connectionHistoryReviewScheduleValidate(input){
 const validTime=value=>typeof value==='string'&&/^\d{2}:\d{2}$/.test(value)&&Number(value.slice(0,2))<24&&Number(value.slice(3))<60;
 if(!input||!validTime(input.start)||!validTime(input.end))return {valid:false,error:'Enter valid UTC start and end times in HH:mm format.'};
 if(input.end<=input.start)return {valid:false,error:'End must be later than start on the same UTC day. Equal times and overnight schedules are not supported.'};
 if(!Array.isArray(input.weekdays)||!input.weekdays.length||input.weekdays.some(value=>!Number.isInteger(value)||value<0||value>6))return {valid:false,error:'Select at least one valid UTC weekday.'};
 return {valid:true,schedule:{start:input.start,end:input.end,weekdays:[...new Set(input.weekdays)].sort((a,b)=>a-b)}};
}
function connectionHistoryReviewWindows(range,schedule){
 const validation=connectionHistoryReviewScheduleValidate(schedule);if(!validation.valid)throw new Error(validation.error);const start=connectionHistoryTimeKey(range.start_utc),end=connectionHistoryTimeKey(range.end_utc),windows=[];if(start===null||end===null||start>=end)return windows;
 let day=new Date(start.slice(0,10)+'T00:00:00Z');while(day.toISOString().slice(0,19)+'.0000000000000000'<end){const date=day.toISOString().slice(0,10);if(validation.schedule.weekdays.includes(day.getUTCDay())){const a=date+'T'+schedule.start+':00Z',b=date+'T'+schedule.end+':00Z',aKey=connectionHistoryTimeKey(a),bKey=connectionHistoryTimeKey(b),low=aKey<start?start:aKey,high=bKey>end?end:bKey;if(low<high)windows.push({date_utc:date,start:low,end:high,start_utc:aKey<start?range.start_utc:a,end_utc:bKey>end?range.end_utc:b})}day=new Date(day.getTime()+86400000)}return windows;
}
function connectionHistoryReviewKeyContains(key,windows){return key!==null&&windows.some(window=>key>=window.start&&key<window.end)}
function connectionHistoryReviewContains(timestamp,windows){return connectionHistoryReviewKeyContains(connectionHistoryTimeKey(timestamp),windows)}
function connectionHistoryReviewOutsideWindows(range,windows){
 const start=connectionHistoryTimeKey(range.start_utc),end=connectionHistoryTimeKey(range.end_utc);if(start===null||end===null||start>=end)return [];const gaps=[];let key=start,stamp=range.start_utc;windows.forEach(window=>{if(key<window.start)gaps.push({start_utc:stamp,end_utc:window.start_utc});key=window.end;stamp=window.end_utc});if(key<end)gaps.push({start_utc:stamp,end_utc:range.end_utc});return gaps;
}
function connectionHistoryReviewKeyMinutes(start,end){return ((Date.parse(end.slice(0,19)+'Z')-Date.parse(start.slice(0,19)+'Z'))/1000+Number('0.'+end.split('.')[1])-Number('0.'+start.split('.')[1]))/60}
function connectionHistoryReviewOverlap(start_utc,end_utc,windows){
 const start=connectionHistoryTimeKey(start_utc),end=connectionHistoryTimeKey(end_utc);if(start===null||end===null||start>=end)return null;return windows.reduce((sum,window)=>{const a=start>window.start?start:window.start,b=end<window.end?end:window.end;return sum+(a<b?connectionHistoryReviewKeyMinutes(a,b):0)},0);
}
function connectionHistoryReviewDescription(schedule){const names=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];return schedule.weekdays.map(day=>names[day]).join(', ')+' · '+schedule.start+'–'+schedule.end+' UTC'}
function connectionHistoryReviewApply(reset=false){
 const input=reset?CONNECTION_HISTORY_REVIEW_DEFAULT:{start:$('connection-history-review-start').value,end:$('connection-history-review-end').value,weekdays:[0,1,2,3,4,5,6].filter(day=>$('connection-history-review-weekday-'+day).checked)},validation=connectionHistoryReviewScheduleValidate(input),error=$('connection-history-review-error');
 if(!validation.valid){error.hidden=false;error.textContent='Not applied. '+validation.error+' The last applied review schedule remains in use.';return false}
 connectionHistoryReviewSchedule=validation.schedule;error.hidden=true;error.textContent='';if(reset){$('connection-history-review-start').value=input.start;$('connection-history-review-end').value=input.end;[0,1,2,3,4,5,6].forEach(day=>$('connection-history-review-weekday-'+day).checked=input.weekdays.includes(day));connectionHistoryReviewFocus=false;$('connection-history-review-focus').checked=false}renderConnectionHistoryTable();return true;
}
function connectionHistoryReviewSummary(model,windows){
 let connected=0,disconnected=0;model.lanes.forEach(lane=>lane.markers.forEach(group=>{if(connectionHistoryReviewKeyContains(group.key,windows)){connected+=group.rows.filter(row=>row.connected===true).length;disconnected+=group.rows.filter(row=>row.connected===false).length}}));
 const node=$('connection-history-review-summary');node.setAttribute('data-connected-true',connected);node.setAttribute('data-connected-false',disconnected);node.setAttribute('data-window-count',windows.length);node.textContent=model.range.valid?'Applied browser-only UTC review schedule: '+connectionHistoryReviewDescription(connectionHistoryReviewSchedule)+' · '+nf(connected)+' reported true / '+nf(disconnected)+' reported false retained logs inside the highlighted windows (both states, all matching devices and device pages). Repeats count separately; these are log counts, not outage counts.':'UTC review counts are unavailable because the saved timeline range is invalid.';
 return {connected_true:connected,connected_false:disconnected,window_count:windows.length};
}
function connectionHistoryTimelineRange(filters={}){
 const chosen=filters.scope==='selected_period'?(typeof metricPeriod==='function'?metricPeriod():{start_utc:W.report_start_utc,end_utc:W.end_utc}):{start_utc:CONNECTION_HISTORY.start_utc,end_utc:CONNECTION_HISTORY.end_utc},start=connectionHistoryTimeKey(chosen.start_utc),end=connectionHistoryTimeKey(chosen.end_utc);
 return {start_utc:chosen.start_utc,end_utc:chosen.end_utc,start,end,valid:start!==null&&end!==null&&start<end};
}
function connectionHistoryShiftTime(value,milliseconds){
 const stamp=metricTimestamp(value);if(stamp===null)return null;const fraction=String(value).match(/\.(\d+)(?:Z|[+-]\d{2}:?\d{2})$/i)?.[1]||'';return new Date(stamp+milliseconds).toISOString().slice(0,19)+(fraction?'.'+fraction:'')+'Z';
}
function connectionHistoryTimelineWindow(range,zoom='full',offset=0){
 if(!range.valid)return {...range,zoom,offset:0,max_offset:0};const duration={'7d':604800000,'24h':86400000,'6h':21600000}[zoom],low=metricTimestamp(range.start_utc),high=metricTimestamp(range.end_utc);if(!duration||high-low<=duration)return {...range,zoom,offset:0,max_offset:0};
 const maxOffset=Math.max(0,Math.ceil((high-low)/duration)-1),index=Math.min(maxOffset,Math.max(0,Math.floor(offset))),end=connectionHistoryShiftTime(range.end_utc,-index*duration),proposed=connectionHistoryShiftTime(end,-duration),start=connectionHistoryTimeKey(proposed)<range.start?range.start_utc:proposed;
 return {start_utc:start,end_utc:end,start:connectionHistoryTimeKey(start),end:connectionHistoryTimeKey(end),valid:true,zoom,offset:index,max_offset:maxOffset};
}
function connectionHistorySqlTuple(row){
 const match=String(row.sql_result_tuple_text||'').match(/\(\s*(true|false)\s*,\s*(true|false)\s*,\s*(true|false)\s*\)/i);return match?{update_status:match[1].toLowerCase()==='true',previous_state:match[2].toLowerCase()==='true',is_same:match[3].toLowerCase()==='true'}:null;
}
function connectionHistoryConflictEvidence(){
 if(connectionHistoryConflictCache!==null)return connectionHistoryConflictCache;const full=R.metric_periods?.periods?.full_window,source=full?.connectivity_runtime_available===true&&Array.isArray(full.connection_incidents)?full.connection_incidents:(Array.isArray(R.connection_incidents)?R.connection_incidents:[]);
 connectionHistoryConflictCache=source.filter(row=>row.conflicting_dynamic_telemetry===true).map(row=>({...row,connection_start_key:connectionHistoryTimeKey(row.start_utc),connection_end_key:connectionHistoryTimeKey(row.end_utc)})).filter(row=>row.connection_start_key!==null&&row.connection_end_key!==null);return connectionHistoryConflictCache;
}
let connectivityDynamicIndexCache=null;
function connectivityDynamicPolicy(){const source=R.connectivity_evidence?.policy||{},valid=value=>typeof value==='number'&&Number.isFinite(value)&&value>=0;return {freshness_seconds:valid(source.freshness_seconds)?source.freshness_seconds:300,future_tolerance_seconds:valid(source.future_tolerance_seconds)?source.future_tolerance_seconds:60}}
function connectivityDynamicQualify(row,policy=connectivityDynamicPolicy()){
 if(!row||row.trusted!==true||row.eligible!==true||typeof row.device_id!=='string'||!row.device_id||((Number(row.flags)||0)&167)!==0)return null;
 const key=connectionHistoryTimeKey(row.logged_at_utc),deviceKey=connectionHistoryTimeKey(row.device_timestamp_utc);if(key===null||deviceKey===null)return null;const calculated=connectionHistoryReviewKeyMinutes(deviceKey,key)*60,age=typeof row.age_seconds==='number'&&Number.isFinite(row.age_seconds)?row.age_seconds:calculated;if(Math.abs(age-calculated)>.001||age < -policy.future_tolerance_seconds||age > policy.freshness_seconds)return null;
 return {...row,key,device_key:deviceKey,age_seconds:age,qualification_checked:true,source_kind:'dynamic'};
}
function connectivityDynamicIndex(){
 if(connectivityDynamicIndexCache!==null)return connectivityDynamicIndexCache;const source=R.connectivity_evidence,byDevice=new Map(),all=[];if(source?.available===true&&Array.isArray(source.observations)){source.observations.forEach(row=>{if(row[4]!==true)return;const file=source.source_files[row[5]],value=connectivityDynamicQualify({device_id:source.device_ids[row[0]],logged_at_utc:row[1],device_timestamp_utc:row[2],age_seconds:row[3],eligible:row[4],trusted:true,source_path:file?.path||'',source_sha256:file?.sha256||'',source_line_number:row[6],flags:row[7]});if(!value)return;if(!byDevice.has(value.device_id))byDevice.set(value.device_id,[]);byDevice.get(value.device_id).push(value);all.push(value)})}connectivityDynamicIndexCache={byDevice,all};return connectivityDynamicIndexCache;
}
function connectionHistoryDeviceMatches(deviceId,filters={}){
 if(filters.device&&deviceId!==filters.device)return false;const query=String(filters.query||'').trim().toLowerCase();if(!query)return true;const metadata=connectionHistoryMetadata(deviceId);return [deviceId,metadata.device_name,metadata.label,metadata.model,metadata.group_name,...(Array.isArray(metadata.group_paths)?metadata.group_paths:[]),...(Array.isArray(metadata.group_names)?metadata.group_names:[])].some(value=>String(value||'').toLowerCase().includes(query));
}
let connectionHistoryShowDynamic=true,connectionHistoryShowStatic=true,connectionHistoryOccurrenceSelection=null,connectionHistoryOccurrenceSignature='';
const connectionHistoryOccurrenceCaches=new Map();
function connectionHistoryOccurrenceIndex(kind){
 if(connectionHistoryOccurrenceCaches.has(kind))return connectionHistoryOccurrenceCaches.get(kind);const source=kind==='static'?R.static_occurrences:R.connectivity_evidence,byDevice=new Map(),keys=[];
 if(source?.available===true&&Array.isArray(source.observations))source.observations.forEach((row,index)=>{const id=source.device_ids[row[0]],key=connectionHistoryTimeKey(row[1]);keys[index]=key;if(!byDevice.has(id))byDevice.set(id,{indices:[],missing:[]});byDevice.get(id)[key===null?'missing':'indices'].push(index)});
 byDevice.forEach(value=>value.indices.sort((a,b)=>keys[a].localeCompare(keys[b])||a-b));const result={available:source?.available===true,source,byDevice,keys};connectionHistoryOccurrenceCaches.set(kind,result);return result;
}
function connectionHistoryOccurrenceLowerBound(indices,keys,key){let low=0,high=indices.length;while(low<high){const middle=(low+high)>>1;if(keys[indices[middle]]<key)low=middle+1;else high=middle}return low}
function connectionHistoryOccurrenceGroups(kind,deviceId,range){
 const index=connectionHistoryOccurrenceIndex(kind),device=index.byDevice.get(deviceId),start=connectionHistoryTimeKey(range.start_utc),end=connectionHistoryTimeKey(range.end_utc),groups=[];if(!device||start===null||end===null||start>=end)return {groups,retained_count:0,missing_time_count:device?.missing.length||0,available:index.available};
 const low=connectionHistoryOccurrenceLowerBound(device.indices,index.keys,start),high=connectionHistoryOccurrenceLowerBound(device.indices,index.keys,end);for(let position=low;position<high;position++){const rowIndex=device.indices[position],key=index.keys[rowIndex];let group=groups.at(-1);if(!group||group.key!==key){group={key,logged_at_utc:index.source.observations[rowIndex][1],indices:[]};groups.push(group)}group.indices.push(rowIndex)}return {groups,retained_count:high-low,missing_time_count:device.missing.length,available:index.available};
}
function connectionHistoryOccurrenceNearest(groups,timestamp){
 if(!groups.length)return -1;const key=connectionHistoryTimeKey(timestamp);if(key===null)return 0;let low=0,high=groups.length;while(low<high){const middle=(low+high)>>1;if(groups[middle].key<key)low=middle+1;else high=middle}if(low===0)return 0;if(low===groups.length)return groups.length-1;return Math.abs(connectionHistoryReviewKeyMinutes(groups[low-1].key,key))<=Math.abs(connectionHistoryReviewKeyMinutes(key,groups[low].key))?low-1:low;
}
function connectionHistoryOccurrenceRecord(kind,rowIndex){
 const source=connectionHistoryOccurrenceIndex(kind).source,row=source.observations[rowIndex],isStatic=kind==='static',file=source.source_files[row[isStatic?4:5]],value={device_id:source.device_ids[row[0]],logged_at_utc:row[1],device_timestamp_utc:row[2],flags:row[isStatic?6:7],source_path:file.path,source_sha256:file.sha256,source_line_number:row[isStatic?5:6]};
 if(isStatic)return {...value,item_count:row[3],state_effect:'Never · Static occurrence only'};const dynamic={...value,age_seconds:row[3],eligible:row[4],trusted:true};return {...dynamic,state_effect:connectivityDynamicQualify(dynamic)?'Qualifying fresh positive evidence':'Occurrence only · excluded from connectivity state'};
}
function connectionHistoryOccurrenceFlagText(kind,flags){const definitions=connectionHistoryOccurrenceIndex(kind).source?.flag_definitions||{},fallback=kind==='static'?{1:'sampling',2:'missing/invalid device timestamp',4:'unverified payload'}:{1:'missing/invalid device clock',2:'stale',4:'future beyond policy',8:'device clock before prior false',16:'sampling',32:'clock conflict',64:'coincident false',128:'unverified payload'},labels=Object.keys(fallback).filter(bit=>(flags&Number(bit))!==0).map(bit=>definitions[bit]||fallback[bit]);return String(flags)+(labels.length?' · '+labels.join('; '):' · no source flags')}
function connectionHistoryOccurrenceReset(){connectionHistoryOccurrenceSelection=null;$('connection-history-occurrence-evidence').textContent='Select or focus a Dynamic or Static data track. Previous/Next and arrow keys inspect every timestamp group; exact-coincident rows remain listed separately.';$('connection-history-occurrence-position').textContent='No occurrence selected';$('connection-history-occurrence-prev').disabled=true;$('connection-history-occurrence-next').disabled=true}
function connectionHistoryOccurrenceSelect(kind,deviceId,groups,position){
 if(!groups.length)return;const at=Math.min(groups.length-1,Math.max(0,position));if(connectionHistoryOccurrenceSelection?.groups===groups&&connectionHistoryOccurrenceSelection.index===at)return;connectionHistoryOccurrenceSelection={kind,device_id:deviceId,groups,index:at};const group=groups[at],node=clear($('connection-history-occurrence-evidence')),label=kind==='static'?'Static Data':'Dynamic Data',records=group.indices.map(index=>connectionHistoryOccurrenceRecord(kind,index));
 $('connection-history-occurrence-position').textContent=label+' timestamp group '+nf(at+1)+' / '+nf(groups.length)+' · '+nf(records.length)+' retained rows';$('connection-history-occurrence-prev').disabled=at===0;$('connection-history-occurrence-next').disabled=at===groups.length-1;
 append(node,el('strong','',label+' · '+deviceId),el('p','desc',connectionHistoryTime(group.logged_at_utc)+' · '+nf(records.length)+' retained occurrence'+(records.length===1?'':'s')+' at this exact Function-log UTC timestamp. Exact duplicates remain separate rows below. Static Data never opens, closes or seeds connection state; excluded/stale Dynamic Data is visible as occurrence evidence only.'));
 append(node,table(['Data type','Function logged at (UTC)','Device timestamp (UTC)','Connectivity effect','Age / sampling','Source JSONL / physical line','Flags','Source SHA-256'],records.map(row=>[label,connectionHistoryTime(row.logged_at_utc),connectionHistoryTime(row.device_timestamp_utc),row.state_effect,kind==='static'?'item_count: '+connectionHistoryRaw(row.item_count):'age: '+connectionHistoryRaw(row.age_seconds)+' s'+(row.flags&16?' · sampling flag':''),row.source_path+' : '+row.source_line_number,connectionHistoryOccurrenceFlagText(kind,row.flags),row.source_sha256])),el('p','desc','Markers show retained receipt occurrences, not outage durations or physical availability. The raw source and evidence CSVs retain all rows. Dense points may overlap on screen; use zoom or Previous/Next to inspect every timestamp group.'));
}
function connectionHistoryOccurrenceDraw(svg,lane,model,X,width,left,right){
 [['dynamic',connectionHistoryShowDynamic,101,'#426bb0','Dyn'],['static',connectionHistoryShowStatic,125,'#a34981','Sta']].forEach(([kind,show,y,color,label])=>{
  if(!show)return;const data=connectionHistoryOccurrenceGroups(kind,lane.device_id,model.range),groups=data.groups;svg.append(connectionHistorySvg('line',{x1:left,y1:y,x2:width-right,y2:y,stroke:'#e2e7ef','stroke-dasharray':'2 5'}),connectionHistorySvg('text',{x:5,y:y+3,fill:color},label));
  if(!data.available){svg.append(connectionHistorySvg('text',{x:left+7,y:y+3,fill:'#73869a','data-occurrence-unavailable':kind},(kind==='static'?'Static':'Dynamic')+' occurrence history unavailable'));return}
  const track=connectionHistorySvg('g',{'data-occurrence-track':'true','data-occurrence-type':kind,'data-device-id':lane.device_id,'data-occurrence-count':data.retained_count,'data-occurrence-groups':groups.length,'data-missing-log-time':data.missing_time_count,'data-start-utc':model.range.start_utc,'data-end-utc':model.range.end_utc,tabindex:0,role:'button','aria-label':label+' occurrence track; '+nf(data.retained_count)+' retained rows in '+nf(groups.length)+' exact UTC timestamp groups. Use arrow keys to inspect every group.'});
  track.append(connectionHistorySvg('rect',{x:left,y:y-9,width:width-left-right,height:18,fill:'transparent'}));
  const paths=new Map();groups.forEach(group=>{const x=X(group.logged_at_utc),inside=connectionHistoryReviewKeyContains(group.key,model.review_windows||[]),dim=!!model.review_focus&&!inside,key=dim?'dim':'normal',command=kind==='static'?`M${x-2},${y-2}h4v4h-4Z`:`M${x},${y-3}v6`;if(!paths.has(key))paths.set(key,{d:'',count:0,groups:0});const path=paths.get(key);path.d+=command;path.count+=group.indices.length;path.groups++;if(group.indices.length>1)track.append(connectionHistorySvg('text',{x:x+3,y:y-4,fill:color,'data-duplicate-count':group.indices.length},'×'+group.indices.length))});
  paths.forEach((path,key)=>track.append(connectionHistorySvg('path',{d:path.d,fill:kind==='static'?'white':'none',stroke:color,'stroke-width':kind==='static'?1.25:1.15,opacity:key==='dim' ? .22 : .85,'data-occurrence-glyphs':kind,'data-occurrence-type':kind,'data-device-id':lane.device_id,'data-group-count':path.groups,'data-start-utc':model.range.start_utc,'data-end-utc':model.range.end_utc,'data-symbol':kind==='static'?'square':'tick','data-glyph-count':path.groups,'data-retained-count':path.count,'data-review-focus-dimmed':key==='dim'})));
  function inspect(event){if(!groups.length)return;let timestamp=model.range.start_utc;if(event&&Number.isFinite(event.clientX)&&typeof svg.getBoundingClientRect==='function'){const rect=svg.getBoundingClientRect(),x=(event.clientX-rect.left)/Math.max(1,rect.width)*width,fraction=Math.max(0,Math.min(1,(x-left)/(width-left-right)));timestamp=new Date(metricTimestamp(model.range.start_utc)+(metricTimestamp(model.range.end_utc)-metricTimestamp(model.range.start_utc))*fraction).toISOString()}connectionHistoryOccurrenceSelect(kind,lane.device_id,groups,connectionHistoryOccurrenceNearest(groups,timestamp))}
  track.addEventListener('click',inspect);track.addEventListener('mousemove',inspect);track.addEventListener('focus',()=>inspect());track.addEventListener('keydown',event=>{const current=connectionHistoryOccurrenceSelection?.groups===groups?connectionHistoryOccurrenceSelection.index:0;let next=current;if(event.key==='ArrowRight'||event.key==='ArrowDown')next++;else if(event.key==='ArrowLeft'||event.key==='ArrowUp')next--;else if(event.key==='Home')next=0;else if(event.key==='End')next=groups.length-1;else if(event.key==='Enter'||event.key===' ')next=current;else return;event.preventDefault();connectionHistoryOccurrenceSelect(kind,lane.device_id,groups,next)});svg.append(track);
 });
}
function connectionHistoryTimelineModel(rows,options={}){
 const range={start_utc:options.start_utc,end_utc:options.end_utc,start:connectionHistoryTimeKey(options.start_utc),end:connectionHistoryTimeKey(options.end_utc)},byDevice=new Map(),conflictMap=new Map();range.valid=range.start!==null&&range.end!==null&&range.start<range.end;
 (options.conflicts||[]).forEach(row=>{const start=row.connection_start_key||connectionHistoryTimeKey(row.start_utc),end=row.connection_end_key||connectionHistoryTimeKey(row.end_utc);if(start===null||end===null)return;if(!conflictMap.has(row.device_id))conflictMap.set(row.device_id,[]);conflictMap.get(row.device_id).push({row,start,end})});
 function device(id){if(!byDevice.has(id))byDevice.set(id,{connections:[],dynamic:[]});return byDevice.get(id)}
 rows.forEach((row,index)=>device(row.device_id).connections.push({row,index,key:connectionHistoryTimeKey(row.logged_at_utc)}));
 (options.dynamic_device_ids||[]).forEach(id=>device(id));(options.dynamic_rows||[]).forEach(row=>{const value=row.qualification_checked===true?row:connectivityDynamicQualify(row);if(value)device(value.device_id).dynamic.push(value)});
 let visibleCount=0,missingCount=0,ambiguousCount=0,dynamicCount=0,possibleCount=0,possibleMinutes=0;
 const lanes=[...byDevice].sort(([a],[b])=>String(a).localeCompare(String(b))).map(([deviceId,entries])=>{
  const valid=entries.connections.filter(item=>item.key!==null).sort((a,b)=>a.key.localeCompare(b.key)||String(a.row.source_path||'').localeCompare(String(b.row.source_path||''))||(Number(a.row.source_line_number)||0)-(Number(b.row.source_line_number)||0)||a.index-b.index),rawGroups=[],combinedMap=new Map();let missing=entries.connections.length-valid.length;missingCount+=missing;
  valid.forEach(({row,key})=>{let group=rawGroups.at(-1);if(!group||group.key!==key){group={key,logged_at_utc:row.logged_at_utc,rows:[],state:null,ambiguous:false,flags:[],dynamic_rows:[]};rawGroups.push(group)}group.rows.push(row)});
  let priorRaw=null;rawGroups.forEach(group=>{const states=new Set(group.rows.map(row=>row.connected));group.ambiguous=states.size!==1;group.state=group.ambiguous?null:group.rows[0].connected;if(group.ambiguous)group.flags.push('mixed_boolean_same_log_time');if(group.rows.some(row=>{const tuple=connectionHistorySqlTuple(row);return tuple&&!tuple.update_status}))group.flags.push('sql_update_failed');if(priorRaw?.state!==null&&priorRaw&&group.rows.some(row=>{const tuple=connectionHistorySqlTuple(row);return tuple?.update_status&&tuple.previous_state!==priorRaw.state}))group.flags.push('sql_previous_state_mismatch');priorRaw=group;combinedMap.set(group.key,{...group,rows:group.rows,dynamic_rows:[]})});
  entries.dynamic.forEach(value=>{let group=combinedMap.get(value.key);if(!group){group={key:value.key,logged_at_utc:value.logged_at_utc,rows:[],dynamic_rows:[],state:true,ambiguous:false,flags:[]};combinedMap.set(value.key,group)}group.dynamic_rows.push(value)});
  const combined=[...combinedMap.values()].sort((a,b)=>a.key.localeCompare(b.key));combined.forEach(group=>{group.positive=group.rows.some(row=>row.connected===true)||group.dynamic_rows.length>0;group.negative=group.rows.some(row=>row.connected===false);group.ambiguous=group.positive&&group.negative;group.state=group.ambiguous?null:group.positive?true:false;if(group.ambiguous)group.flags=[...new Set([...group.flags,'coincident_positive_false_evidence'])]});
  const full=[],dynamicBoundaries=[];let active=null;
  function begin(group,state,kind){return {start:group.key,start_utc:group.logged_at_utc,original_start_utc:group.logged_at_utc,end:null,end_utc:null,state,candidate_state:state,kind,flags:[...group.flags],source_group:group,next_group:null,groups:group.rows.length?[group]:[],dynamic_rows:group.dynamic_rows.length?[group.dynamic_rows[0]]:[],dynamic_count:group.dynamic_rows.length,conflicts:[],close_by:null,dynamic_ordering_caveat:false}}
  function finish(group,closing){if(!active)return;active.end=group.key;active.end_utc=group.logged_at_utc;active.next_group=group;active.close_by=closing;if(active.state===false&&group.dynamic_rows.length&&!group.rows.some(row=>row.connected===true)){const ordering=group.dynamic_rows.some(value=>value.device_key<active.start);if(ordering){active.flags.push('dynamic_payload_precedes_opening_false');active.dynamic_ordering_caveat=true}}if(group.ambiguous)active.flags.push('ambiguous_exact_time_end');if(active.start<active.end)full.push(active);active=null}
  combined.forEach(group=>{
   if(group.ambiguous){finish(group,'ambiguous_positive_false_tie');active=begin(group,null,'ambiguous');if(group.dynamic_rows.length)dynamicBoundaries.push({...group,dynamic_boundary:'exact_time_ambiguity'});return}
   const positive=group.positive,changed=!active||active.state!==positive;if(changed){finish(group,positive?(group.rows.some(row=>row.connected===true)?'connection_true':'fresh_dynamic'):'connection_false');active=begin(group,positive,positive?'observed_connectivity':'possible_disconnection');if(positive&&group.dynamic_rows.length)dynamicBoundaries.push({...group,dynamic_boundary:'connectivity_established_or_period_closed'})}
   else{if(group.rows.length)active.groups.push(group);active.flags.push(...group.flags);active.dynamic_count+=group.dynamic_rows.length;if(group.dynamic_rows.length){if(active.dynamic_rows.length===0)active.dynamic_rows.push(group.dynamic_rows[0]);if(active.dynamic_rows.length===1)active.dynamic_rows.push(group.dynamic_rows.at(-1));else active.dynamic_rows[1]=group.dynamic_rows.at(-1)}}
  });if(active)full.push(active);
  const markers=range.valid?rawGroups.filter(group=>group.key>=range.start&&group.key<range.end):[],fresh=range.valid?entries.dynamic.filter(value=>value.key>=range.start&&value.key<range.end):[],dynamicMarkers=range.valid?dynamicBoundaries.filter(group=>group.key>=range.start&&group.key<range.end):[],seed=range.valid?combined.filter(group=>group.key<range.start).at(-1)||null:null,segments=[];
  if(range.valid){const first=full.find(segment=>segment.end===null||segment.end>range.start);if(!first||first.start>range.start){const end=first&&first.start<range.end?first.start:range.end;if(range.start<end)segments.push({start:range.start,end,start_utc:range.start_utc,end_utc:first&&first.start<range.end?first.start_utc:range.end_utc,state:null,candidate_state:null,kind:'unknown',flags:['no_prior_retained_evidence'],left_censored:true,right_censored:!first,right_clipped:false,open_ended:!first,groups:[],dynamic_rows:[],source_group:null,next_group:first?.source_group||null,conflicts:[],observation_count:0})}
   full.forEach(segment=>{if(segment.start>=range.end||segment.end!==null&&segment.end<=range.start)return;const start=segment.start<range.start?range.start:segment.start,end=segment.end===null||segment.end>range.end?range.end:segment.end;if(start>=end)return;const conflicts=segment.state===false?(conflictMap.get(deviceId)||[]).filter(item=>item.start<end&&item.end>start).map(item=>item.row):[],flags=[...new Set([...segment.flags,...(conflicts.length?['saved_v1_4_conflict_overlap']:[])])].sort();segments.push({...segment,start,end,start_utc:segment.start<range.start?range.start_utc:segment.start_utc,end_utc:segment.end===null||segment.end>range.end?range.end_utc:segment.end_utc,flags,conflicts,left_censored:segment.start<range.start,right_censored:segment.end===null||segment.end>=range.end,right_clipped:segment.end!==null&&segment.end>=range.end,open_ended:segment.end===null,observation_count:segment.groups.reduce((sum,group)=>sum+(group.key>=range.start&&group.key<range.end?group.rows.length:0),0)});
   });
  }
  const possible=segments.filter(segment=>segment.state===false),minutes=possible.reduce((sum,segment)=>sum+connectionHistoryReviewKeyMinutes(segment.start,segment.end),0);visibleCount+=markers.reduce((sum,group)=>sum+group.rows.length,0);dynamicCount+=fresh.length;possibleCount+=possible.length;possibleMinutes+=minutes;ambiguousCount+=combined.filter(group=>group.ambiguous&&range.valid&&group.key>=range.start&&group.key<range.end).length;
  return {device_id:deviceId,markers,dynamic_markers:dynamicMarkers,seed,segments,possible_periods:possible.length,possible_period_minutes:minutes,fresh_dynamic_observations:fresh.length,retained_events:markers.reduce((sum,group)=>sum+group.rows.length,0),connected_true:markers.reduce((sum,group)=>sum+group.rows.filter(row=>row.connected===true).length,0),connected_false:markers.reduce((sum,group)=>sum+group.rows.filter(row=>row.connected===false).length,0),missing_time_rows:missing};
 });
 return {range,lanes,retained_events:visibleCount,fresh_dynamic_observations:dynamicCount,possible_periods:possibleCount,possible_period_minutes:possibleMinutes,missing_time_rows:missingCount,ambiguous_observations:ambiguousCount,state_filter:options.state||''};
}
function connectionHistoryTimelinePage(lanes,page=0,size=8){return connectionHistoryPage(lanes,page,size)}
function connectionHistorySvg(tag,attrs={},text){const node=document.createElementNS('http://www.w3.org/2000/svg',tag);Object.entries(attrs).forEach(([key,value])=>node.setAttribute(key,String(value)));if(text!==undefined)node.textContent=text;return node}
function connectionHistoryDynamicFlags(value){const labels=[];if(value.flags&8)labels.push('device msgTimestamp precedes nearest prior false (ordering only)');if(value.flags&16)labels.push('sampling detected');if(value.flags&64)labels.push('coincident false evidence');if(value.age_seconds<0)labels.push('device clock ahead within allowed tolerance');return labels.join('; ')||'No additional source flag'}
function connectionHistoryTimelineInspect(value,deviceId){
 const node=clear($('connection-history-timeline-evidence')),isGroup=Array.isArray(value.rows),groups=isGroup?[value]:value.groups||[],flags=value.flags||[],dynamicGroup=isGroup&&value.dynamic_rows?.length,heading=isGroup?(dynamicGroup?'Fresh Dynamic Data / connection evidence':'Retained EventId 2100 observation'):'Possible disconnection / observed connectivity evidence';append(node,el('strong','',heading+' · '+deviceId));
 if(isGroup)append(node,el('p','desc',connectionHistoryTime(value.logged_at_utc)+' · '+(value.ambiguous?'Positive and false evidence share this exact Function-log timestamp; their order is unresolved.':value.dynamic_rows?.length?'Qualifying fresh Dynamic Data is positive connectivity evidence at receipt time.':'connected: '+String(value.state))+' · '+nf(value.rows.length)+' retained EventId 2100 rows'+(value.dynamic_rows?.length?' / '+nf(value.dynamic_rows.length)+' qualifying Dynamic Data observations':'')+'.'));
 else{const explanation=value.kind==='unknown'?'No prior qualifying evidence; silence does not create a disconnection.':value.kind==='ambiguous'?'Exact-time positive and false evidence leave the outgoing state unresolved.':value.state===false?'A retained false opened this possible disconnection. Repeated false observations preserve its original start; the next true or qualifying fresh Dynamic Data closes it.':'Positive connectivity evidence was observed; the dashed carry does not prove continuous physical availability.';append(node,el('p','desc',connectionHistoryTime(value.start_utc)+' to '+connectionHistoryTime(value.end_utc)+' (end exclusive) · '+explanation+(value.original_start_utc&&value.original_start_utc!==value.start_utc?' Original evidence start: '+connectionHistoryTime(value.original_start_utc)+'.':'')+(value.close_by?' Closing evidence: '+value.close_by.replaceAll('_',' ')+'.':'')+(value.left_censored?' Clipped/seeded at the left view boundary; not a new transition.':'')+(value.open_ended?' Open after the retained evidence; later physical state is unverified.':value.right_clipped?' Clipped by this view; a known later state boundary exists outside it.':'')))}
 if(flags.length)append(node,el('p','desc','Diagnostic / ordering flags: '+flags.join(', ')+'. SQL results and saved V1.4 conflicts do not override V1.5 period boundaries.'));
 if(value.dynamic_ordering_caveat)append(node,el('p','desc','Ordering caveat: the closing Dynamic Data msgTimestamp is earlier than the opening false log. It still passes the configured freshness policy at Function receipt, but buffering or clock differences may explain the order; physical recovery time is not established.'));
 if(isGroup)append(node,el('p','desc',(connectionHistoryReviewContains(value.logged_at_utc,connectionHistoryReviewActiveWindows)?'Inside':'Outside')+' the browser-only UTC review windows.'));
 else{const overlap=connectionHistoryReviewOverlap(value.start_utc,value.end_utc,connectionHistoryReviewActiveWindows);append(node,el('p','desc','UTC review-schedule overlap: '+(overlap===null?'Unavailable':nf(overlap,3)+' min')+' · '+connectionHistoryReviewDescription(connectionHistoryReviewSchedule)+'. This is overlap with an inferred/ambiguous evidence span, not confirmed downtime or SLA impact.'))}
 if(!isGroup&&value.conflicts?.length)append(node,el('p','desc','Related saved V1.4 evidence: '+nf(new Set(value.conflicts).size)+' historical connection-event intervals overlap this span. Their processing/reported-time bounds and total Dynamic Data counts are historical diagnostics, not V1.5 period measurements.'));
 const rows=groups.flatMap(group=>group.rows),ending=!isGroup&&value.next_group?value.next_group.rows:[],all=[...new Set([...rows,...ending])],dynamic=[...new Set([...(isGroup?value.dynamic_rows||[]:value.dynamic_rows||[]),...(!isGroup&&value.next_group?value.next_group.dynamic_rows||[]:[])])];
 if(all.length)append(node,table(['EventId 2100 logged at (UTC)','connected','lastUpdate (Unix seconds)','Processing time (UTC)','item_count','SQL (updateStatus, previousConnectionState, isSame)'],all.map(row=>[connectionHistoryTime(row.logged_at_utc),String(row.connected),connectionHistoryRaw(row.lastUpdate),connectionHistoryTime(row.last_update_utc),connectionHistoryRaw(row.item_count),connectionHistoryRaw(row.sql_result_tuple_text)])));
 if(dynamic.length)append(node,table(['Fresh Dynamic Data · Function logged UTC','Device msgTimestamp (UTC)','Age at receipt (seconds)','Source JSONL / physical line','Source flags'],dynamic.map(row=>[connectionHistoryTime(row.logged_at_utc),connectionHistoryTime(row.device_timestamp_utc),nf(row.age_seconds,6),row.source_path+' : '+connectionHistoryRaw(row.source_line_number),connectionHistoryDynamicFlags(row)])),el('p','desc','Dynamic Data evidence above shows actual state-boundary and first/latest supporting source observations; all eligible observations contribute to the model and remain in the downloadable evidence CSV. Freshness is a policy, not proof of physical availability.'));
 const sources=el('details','fold');append(sources,el('summary','','Original EventId 2100 messages and source references ('+nf(all.length)+' rows)'));all.forEach(row=>append(sources,connectionHistoryEvidence(row)));append(node,sources);
}
function connectionHistoryTimelineDraw(node,model,page){
 clear(node);if(!model.range.valid)return empty(node,'A valid saved UTC window is unavailable for the timeline.');if(!page.total)return empty(node,'0 matching devices / retained logs. This does not establish connection availability.');
 const width=960,left=32,right=20,low=metricTimestamp(model.range.start_utc),high=metricTimestamp(model.range.end_utc),X=value=>left+Math.max(0,Math.min(1,(metricTimestamp(value)-low)/Math.max(1,high-low)))*(width-left-right),grid=el('div','connection-timeline-grid'),header=el('div','connection-timeline-axis-row'),head=el('div','connection-timeline-label connection-timeline-label-head','Device / connectivity evidence'),axis=connectionHistorySvg('svg',{viewBox:`0 0 ${width} 52`,width,height:52,role:'img','aria-label':'Shared Function logged UTC timeline axis; '+connectionHistoryTime(model.range.start_utc)+' to '+connectionHistoryTime(model.range.end_utc)+' (end exclusive)','data-start-utc':model.range.start_utc,'data-end-utc':model.range.end_utc});
 const reviewWindows=model.review_windows||[],outsideWindows=model.review_focus?connectionHistoryReviewOutsideWindows(model.range,reviewWindows):[];reviewWindows.forEach(window=>axis.append(connectionHistorySvg('rect',{x:X(window.start_utc),y:0,width:Math.max(0,X(window.end_utc)-X(window.start_utc)),height:52,fill:'#e3efff','data-review-window':'true','data-start-utc':window.start_utc,'data-end-utc':window.end_utc})));for(let index=0;index<=6;index++){const stamp=new Date(low+(high-low)*index/6).toISOString(),x=left+(width-left-right)*index/6;axis.append(connectionHistorySvg('text',{x,y:20,'text-anchor':index===0?'start':index===6?'end':'middle'},stamp.slice(5,10)),connectionHistorySvg('text',{x,y:36,'text-anchor':index===0?'start':index===6?'end':'middle'},stamp.slice(11,16)+' UTC'))}append(header,head,axis);append(grid,header);
 page.rows.forEach((lane,index)=>{const metadata=connectionHistoryMetadata(lane.device_id),row=el('div','connection-timeline-row'),label=el('div','connection-timeline-label'),name=metadata.device_name||metadata.label||lane.device_id;append(label,el('strong','',name),el('span','connection-timeline-full-id',lane.device_id),el('small','',nf(lane.retained_events)+' EventId 2100 logs · '+nf(lane.fresh_dynamic_observations||0)+' fresh Dynamic Data · '+nf(lane.possible_periods||0)+' possible periods'));label.setAttribute('data-device-id',lane.device_id);
   const svg=connectionHistorySvg('svg',{viewBox:`0 0 ${width} 144`,width,height:144,role:'img','aria-label':name+' · '+lane.device_id+'; EventId 2100 plus fresh Dynamic Data connectivity evidence; '+nf(lane.possible_periods||0)+' possible disconnection periods','data-device-id':lane.device_id,'data-retained-events':lane.retained_events,'data-marker-groups':lane.markers.length,'data-fresh-dynamic-observations':lane.fresh_dynamic_observations||0,'data-possible-periods':lane.possible_periods||0}),patternId='connection-timeline-hatch-'+index,defs=connectionHistorySvg('defs'),pattern=connectionHistorySvg('pattern',{id:patternId,width:6,height:6,patternUnits:'userSpaceOnUse',patternTransform:'rotate(45)'});pattern.append(connectionHistorySvg('line',{x1:0,y1:0,x2:0,y2:6,stroke:'#b28a43','stroke-width':2,opacity:.42}));defs.append(pattern);svg.append(defs);const Y=state=>state===true?25:state===false?66:45;
  reviewWindows.forEach(window=>svg.append(connectionHistorySvg('rect',{x:X(window.start_utc),y:0,width:Math.max(0,X(window.end_utc)-X(window.start_utc)),height:144,fill:'#eaf3ff','data-review-window':'true','data-start-utc':window.start_utc,'data-end-utc':window.end_utc})));[true,false].forEach(state=>{const y=Y(state);svg.append(connectionHistorySvg('line',{x1:left,y1:y,x2:width-right,y2:y,stroke:'#e1e9f2','stroke-dasharray':'2 5'}),connectionHistorySvg('text',{x:7,y:y+3},state?'C':'D'))});
  function bind(target,value){target.setAttribute('tabindex','0');target.setAttribute('role','button');const inspect=()=>connectionHistoryTimelineInspect(value,lane.device_id);['mouseenter','focus','click'].forEach(event=>target.addEventListener(event,inspect));target.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();inspect()}})}
  lane.segments.forEach(segment=>{const start=X(segment.start_utc),end=X(segment.end_utc),unknown=segment.state===null,flagged=segment.flags.some(flag=>flag!=='no_prior_retained_evidence'),dim=!!model.state_filter&&segment.state!==null&&String(segment.state)!==model.state_filter,color=unknown?'#8794a5':segment.state?'#078879':'#b26b10',group=connectionHistorySvg('g',{'data-kind':segment.kind,'data-state':segment.state===null?'unknown':String(segment.state),'data-start-utc':segment.start_utc,'data-end-utc':segment.end_utc,'data-left-censored':segment.left_censored,'data-right-censored':segment.right_censored,'data-right-clipped':!!segment.right_clipped,'data-open-ended':!!segment.open_ended,'data-flags':segment.flags.join(','),'data-original-start-utc':segment.original_start_utc||segment.start_utc,'data-close-by':segment.close_by||'','data-dynamic-ordering-caveat':!!segment.dynamic_ordering_caveat,opacity:dim ? .18 : 1,'aria-label':(unknown?'Uncertain / unknown':segment.state?'Observed connectivity evidence carry':'Possible disconnection period')+'; '+connectionHistoryTime(segment.start_utc)+' to '+connectionHistoryTime(segment.end_utc)+'; inferred, not physical confirmation'});
   group.setAttribute('data-device-id',lane.device_id);group.setAttribute('data-uncertain',unknown||flagged);if(unknown)group.append(connectionHistorySvg('rect',{x:start,y:12,width:Math.max(0,end-start),height:67,fill:segment.kind==='unknown'?'#e8edf3':'#faf1db',opacity:.85}));else if(segment.state===false)group.append(connectionHistorySvg('rect',{x:start,y:57,width:Math.max(0,end-start),height:18,fill:'#f4c875',opacity:.3}));
   if(flagged)group.append(connectionHistorySvg('rect',{x:start,y:unknown?12:segment.state?17:57,width:Math.max(0,end-start),height:unknown?67:18,fill:'url(#'+patternId+')'}));
   group.append(connectionHistorySvg('line',{x1:start,y1:Y(segment.state),x2:end,y2:Y(segment.state),stroke:color,'stroke-width':segment.state===false?3:2,'stroke-dasharray':'5 4'}));if(segment.right_censored&&end>=width-right-.1)group.append(connectionHistorySvg('text',{x:end-8,y:Y(segment.state)-7,fill:color},'›'));bind(group,segment);svg.append(group);
  });
  outsideWindows.forEach(window=>svg.append(connectionHistorySvg('rect',{x:X(window.start_utc),y:0,width:Math.max(0,X(window.end_utc)-X(window.start_utc)),height:144,fill:'#f0f2f6',opacity:.7,'pointer-events':'none','data-review-outside':'true','data-start-utc':window.start_utc,'data-end-utc':window.end_utc})));
  lane.markers.forEach(group=>{const dim=!!model.state_filter&&!group.ambiguous&&String(group.state)!==model.state_filter,inReview=connectionHistoryReviewKeyContains(group.key,reviewWindows),reviewDim=!!model.review_focus&&!inReview,states=group.ambiguous?[true,false]:[group.state];states.forEach(state=>{const point=connectionHistorySvg('circle',{cx:X(group.logged_at_utc),cy:Y(state),r:group.rows.length>1?4:2.8,fill:state?'#078879':'#b26b10',stroke:group.ambiguous?'#7a5a24':'white','stroke-width':group.ambiguous?1.5:.6,opacity:Math.max(.16,(dim ? .2 : .9)*(reviewDim ? .32 : 1)),'data-review-schedule':inReview?'inside':'outside','data-review-focus-dimmed':reviewDim,'data-state':String(state),'data-logged-at':group.logged_at_utc,'data-retained-count':group.rows.filter(row=>row.connected===state).length,'data-ambiguous':group.ambiguous,'data-source-path':group.rows[0]?.source_path||'','data-source-line':group.rows[0]?.source_line_number??'','aria-label':connectionHistoryTime(group.logged_at_utc)+' · connected: '+String(state)+' · '+nf(group.rows.length)+' retained rows'+(group.ambiguous?' · mixed Boolean timestamp':'' )});point.append(connectionHistorySvg('title',{},connectionHistoryTime(group.logged_at_utc)+' · '+nf(group.rows.length)+' retained rows'));bind(point,group);svg.append(point)})});
  (lane.dynamic_markers||[]).forEach(group=>{const value=group.dynamic_rows[0],x=X(group.logged_at_utc),y=Y(true),inReview=connectionHistoryReviewKeyContains(group.key,reviewWindows),reviewDim=!!model.review_focus&&!inReview,point=connectionHistorySvg('path',{d:`M${x},${y-5} L${x+5},${y} L${x},${y+5} L${x-5},${y} Z`,fill:'#5864bb',stroke:group.ambiguous?'#b26b10':'white','stroke-width':1,opacity:Math.max(.16,(model.state_filter==='false' ? .35 : .95)*(reviewDim ? .32 : 1)),'data-review-schedule':inReview?'inside':'outside','data-review-focus-dimmed':reviewDim,'data-dynamic-marker':'true','data-source-kind':'dynamic','data-dynamic-logged-at':value.logged_at_utc,'data-dynamic-device-time':value.device_timestamp_utc,'data-dynamic-age-seconds':value.age_seconds,'data-dynamic-boundary':group.dynamic_boundary,'data-source-path':value.source_path,'data-source-line':value.source_line_number,'aria-label':'Fresh Dynamic Data boundary at Function logged '+connectionHistoryTime(value.logged_at_utc)+'; device msgTimestamp '+connectionHistoryTime(value.device_timestamp_utc)});bind(point,group);svg.append(point)});
  if(lane.seed){const source=lane.seed.dynamic_rows?.length?(lane.seed.rows.length?'mixed':'dynamic'):'connection',seed=connectionHistorySvg('circle',{cx:left,cy:Y(lane.seed.state),r:4.5,fill:'white',stroke:'#526d8a','stroke-width':1.6,'data-seeded':'true','data-seed-source':source,'data-seed-device-time':lane.seed.dynamic_rows?.[0]?.device_timestamp_utc||'','data-logged-at':lane.seed.logged_at_utc,'aria-label':'Prior '+source+' evidence seed from '+connectionHistoryTime(lane.seed.logged_at_utc)+'; clipped carry, not a new event'});bind(seed,lane.seed);svg.append(seed)}
  connectionHistoryOccurrenceDraw(svg,lane,model,X,width,left,right);row.setAttribute('data-device-id',lane.device_id);append(row,label,svg);append(grid,row);
 });append(node,grid);
}
function renderConnectionHistoryTimeline(rows,filters={}){
 const base=connectionHistoryTimelineRange(filters),signature=JSON.stringify([filters.device||'',filters.query||'',filters.scope||'',base.start_utc,base.end_utc]);if(signature!==connectionHistoryTimelineSignature){connectionHistoryTimelineSignature=signature;connectionHistoryTimelineOffset=0;connectionHistoryTimelineDevicePage=0}
 const range=connectionHistoryTimelineWindow(base,connectionHistoryTimelineZoom,connectionHistoryTimelineOffset);connectionHistoryTimelineOffset=range.offset;
 const modelKey=JSON.stringify([signature,range.start_utc,range.end_utc]);if(connectionHistoryTimelineModelCache.key!==modelKey){const bothRows=connectionHistoryRows({...filters,state:'',scope:'full_window',order:'oldest'}),dynamic=connectivityDynamicIndex(),dynamicIds=(R.connectivity_evidence?.available===true?R.connectivity_evidence.device_ids:[]).filter(id=>connectionHistoryDeviceMatches(id,filters)),dynamicRows=dynamicIds.flatMap(id=>dynamic.byDevice.get(id)||[]),staticIds=(R.static_occurrences?.available===true?R.static_occurrences.device_ids:[]).filter(id=>connectionHistoryDeviceMatches(id,filters));connectionHistoryTimelineModelCache.value=connectionHistoryTimelineModel(bothRows,{...range,conflicts:connectionHistoryConflictEvidence(),dynamic_rows:dynamicRows,dynamic_device_ids:[...new Set([...dynamicIds,...staticIds])]});connectionHistoryTimelineModelCache.key=modelKey}const reviewWindows=connectionHistoryReviewWindows(range,connectionHistoryReviewSchedule),model={...connectionHistoryTimelineModelCache.value,state_filter:filters.state||'',review_windows:reviewWindows,review_focus:connectionHistoryReviewFocus},page=connectionHistoryTimelinePage(model.lanes,connectionHistoryTimelineDevicePage);connectionHistoryTimelineDevicePage=page.page;connectionHistoryReviewActiveWindows=reviewWindows;connectionHistoryReviewSummary(model,reviewWindows);
 const evidenceSignature=JSON.stringify([signature,range.start_utc,range.end_utc,filters.state,page.page,connectionHistoryReviewSchedule,connectionHistoryReviewFocus]);if(evidenceSignature!==connectionHistoryTimelineEvidenceSignature){connectionHistoryTimelineEvidenceSignature=evidenceSignature;$('connection-history-timeline-evidence').textContent='Select or focus a marker or dashed span to inspect its evidence.'}
 const occurrenceSignature=JSON.stringify([evidenceSignature,connectionHistoryShowDynamic,connectionHistoryShowStatic]);if(occurrenceSignature!==connectionHistoryOccurrenceSignature){connectionHistoryOccurrenceSignature=occurrenceSignature;connectionHistoryOccurrenceReset()}
 const summary=clear($('connection-history-graph-summary')),trueCount=rows.filter(row=>row.connected===true).length,falseCount=rows.filter(row=>row.connected===false).length;
 [['retained-events','Raw table matching logs',nf(rows.length)],['connected-true','connected: true',filters.state==='false'?'Excluded from raw table':nf(trueCount)],['connected-false','connected: false',filters.state==='true'?'Excluded from raw table':nf(falseCount)],['unique-devices','Raw table DeviceIDs',nf(new Set(rows.map(row=>row.device_id)).size)]].forEach(([key,label,value])=>{const item=el('div');item.setAttribute('data-stat',key);if(key==='connected-true'||key==='connected-false'){item.setAttribute('data-state',key==='connected-true'?'true':'false');item.setAttribute('data-count',value==='Excluded from raw table'?'':key==='connected-true'?trueCount:falseCount)}append(item,el('span','',label),el('b','',value));append(summary,item)});
 connectionHistoryTimelineDraw($('connection-history-timeline'),model,page);$('connection-history-timeline-range').textContent=connectionHistoryTime(range.start_utc)+' to '+connectionHistoryTime(range.end_utc)+' · UTC, end exclusive';const timelineSummary=$('connection-history-timeline-summary');timelineSummary.setAttribute('data-possible-periods',model.possible_periods);timelineSummary.setAttribute('data-possible-device-minutes',model.possible_period_minutes);timelineSummary.setAttribute('data-fresh-dynamic-observations',model.fresh_dynamic_observations);timelineSummary.textContent=nf(model.possible_periods)+' possible disconnection periods overlapping this window · '+nf(model.possible_period_minutes,3)+' candidate device-minutes across '+nf(model.lanes.length)+' matching devices (not confirmed downtime). '+nf(model.retained_events)+' retained logs (EventId 2100), both Boolean states · '+nf(model.fresh_dynamic_observations)+' qualifying fresh Dynamic Data observations. Device lanes and raw table have independent pagination.';const policy=connectivityDynamicPolicy();$('connection-history-combined-policy').textContent=(R.connectivity_evidence?.available===true?'Combined V1.5 evidence is available. ':'Fresh Dynamic Data evidence is unavailable in this saved context; periods use EventId 2100 alone. ')+'Freshness policy: device msgTimestamp no more than '+nf(policy.freshness_seconds)+' seconds before Function logged time, with '+nf(policy.future_tolerance_seconds)+' seconds future tolerance. Missing, untrusted or ineligible clocks do not close a period. This is a configurable analysis policy, not proof of physical availability.'+(R.connectivity_evidence?.available===true&&num(R.connectivity_evidence.summary?.excluded_dynamic_observations)?' Full saved export window: '+nf(R.connectivity_evidence.summary.excluded_dynamic_observations)+' Dynamic Data observations excluded from positive connectivity evidence; they remain in the downloadable clock evidence.':'');
 $('connection-history-timeline-prev-window').disabled=!range.valid||range.offset>=range.max_offset;$('connection-history-timeline-next-window').disabled=!range.valid||range.offset===0;$('connection-history-timeline-prev-devices').disabled=page.page===0;$('connection-history-timeline-next-devices').disabled=page.page>=page.pageCount-1;$('connection-history-timeline-pagination').textContent=page.total?'Devices '+nf(page.start)+'–'+nf(page.end)+' of '+nf(page.total)+' · 8 lanes per page':'No matching device lanes';
 $('connection-history-timeline-note').textContent='V1.5 reconstructs all hours and BOTH EventId 2100 Boolean values plus qualifying fresh Dynamic Data before display filters. Connected only dims the other state here while filtering the raw table. A false opens a possible period; repeated false keeps its original start; true or fresh Dynamic Data closes it on Function logged UTC. Silence never creates a false period. SQL tuple mismatches, failed SQL updates and saved V1.4 intervals are diagnostics, not boundary overrides. Exact-time false plus positive evidence closes an incoming period with an ordering caveat and leaves the outgoing state unknown. Dynamic msgTimestamp before the opening false is flagged as a receipt-order caveat. Fresh Dynamic diamonds show state-establishing/closing observations. The separate Dyn tick and Sta square tracks show EVERY retained Dynamic/Static receipt inside this view, including stale/ineligible Dynamic Data. Static never changes C/D state. Only exact coincident timestamps are grouped (×N); no time/pixel buckets or sampling weights expand occurrence counts. Dense glyphs may overlap; click a track or use Previous/Next and arrow keys to inspect every timestamp group and all its source rows. Grey means no prior evidence or exact-time ambiguity; hatching marks diagnostic/ordering caveats. Hollow seeds may come from connection or Dynamic Data evidence, not new events. View-clipped and open tails are distinguished. lastUpdate remains connection-function processing time, not msgTimestamp. Sampling can hide transitions; these are possible follow-up periods, not confirmed physical downtime.'+(model.missing_time_rows?' '+nf(model.missing_time_rows)+' EventId 2100 rows lack valid log times and remain in the raw evidence, not the timeline.':'');
 return model;
}
function renderConnectionHistoryTable(reset=false){
 if(reset)connectionHistoryPageNumber=0;
 const filters={query:$('connection-history-search').value,device:$('connection-history-device').value,state:$('connection-history-state').value,scope:$('connection-history-scope').value,order:$('connection-history-order').value},rows=connectionHistoryRows(filters),page=connectionHistoryPage(rows,connectionHistoryPageNumber);connectionHistoryPageNumber=page.page;
 renderConnectionHistoryTimeline(rows,filters);append(clear($('connection-history-table')),connectionHistoryTable(page.rows));
 $('connection-history-count').textContent=nf(rows.length)+' matching / '+nf(CONNECTION_HISTORY_EVENTS.length)+' retained rows';
 $('connection-history-pagination').textContent=page.total?nf(page.start)+'–'+nf(page.end)+' of '+nf(page.total)+' rows · 100 per page':'No matching retained events';
 $('connection-history-prev').disabled=page.page===0;$('connection-history-next').disabled=page.page>=page.pageCount-1;
 $('connection-history-filter-scope').textContent=filters.scope==='selected_period'?'Ledger filter: '+metricPeriodRange()+'. Filtering uses Logged at; lastUpdate is displayed without changing the event selection.':'Ledger filter: full saved log-time window. Changing the Statistics period does not trim this ledger. Repeats and duplicates remain.';
}
function renderConnectionHistory(){
 if(!$('connection-history-ledger'))return;
 if(CONNECTION_HISTORY.available!==true){empty($('connection-history-table'),'Raw EventId 2100 connection history is unavailable in this saved context. Refresh from the verified local connection export to add it. Missing history is not interpreted as no connection events.');empty($('connection-history-timeline'),'Connection history is unavailable. No connectivity pattern is inferred.');$('connection-history-count').textContent='Ledger unavailable';['connection-history-prev','connection-history-next','connection-history-timeline-zoom','connection-history-timeline-prev-window','connection-history-timeline-next-window','connection-history-timeline-prev-devices','connection-history-timeline-next-devices'].forEach(id=>$(id).disabled=true);return}
 $('connection-history-window').textContent='Full frozen log window: '+connectionHistoryTime(CONNECTION_HISTORY.start_utc)+' to '+connectionHistoryTime(CONNECTION_HISTORY.end_utc)+' · UTC, start inclusive / end exclusive. Default ledger scope is independent of Statistics period.';
 const weighted=CONNECTION_HISTORY.sampling_weighted_rows,notice=clear($('connection-history-notice'));append(notice,el('strong','','Raw retained events, including repeats'),(num(weighted)&&weighted>0?'Sampling detected in '+nf(weighted)+' retained event rows. ':'Complete capture of original connection events is not proven. ')+'All retained EventId 2100 rows remain, including repeated Boolean states and exact duplicates. These are device-to-IoT-Hub connection logs, separate from peripheral.isOnline and backend health status; they do not prove complete physical connection history.');
 if(!connectionHistorySetup){
  connectionHistorySetup=true;$('connection-history-scope').value='full_window';$('connection-history-order').value='newest';
  [...new Set([...CONNECTION_HISTORY_EVENTS.map(row=>row.device_id),...(R.connectivity_evidence?.available===true?R.connectivity_evidence.device_ids:[]),...(R.static_occurrences?.available===true?R.static_occurrences.device_ids:[])])].sort().forEach(id=>{const metadata=connectionHistoryMetadata(id),name=metadata.device_name||metadata.label,option=el('option','',id+(name&&name!==id?' · '+name:''));option.value=id;append($('connection-history-device'),option)});
  const selected=$('connection-history-selected-option');if(selected)selected.disabled=R.pm_context_available===false||metricTimestamp(W.report_start_utc)===null||metricTimestamp(W.end_utc)===null;
   ['connection-history-search','connection-history-device','connection-history-state','connection-history-scope','connection-history-order'].forEach(id=>$(id).addEventListener(id==='connection-history-search'?'input':'change',()=>renderConnectionHistoryTable(true)));
   $('connection-history-timeline-zoom').value='full';$('connection-history-timeline-zoom').addEventListener('change',()=>{connectionHistoryTimelineZoom=$('connection-history-timeline-zoom').value;connectionHistoryTimelineOffset=0;renderConnectionHistoryTable()});
   $('connection-history-show-dynamic').checked=true;$('connection-history-show-static').checked=true;$('connection-history-show-dynamic').addEventListener('change',()=>{connectionHistoryShowDynamic=$('connection-history-show-dynamic').checked;renderConnectionHistoryTable()});$('connection-history-show-static').addEventListener('change',()=>{connectionHistoryShowStatic=$('connection-history-show-static').checked;renderConnectionHistoryTable()});$('connection-history-occurrence-prev').addEventListener('click',()=>{const selected=connectionHistoryOccurrenceSelection;if(selected)connectionHistoryOccurrenceSelect(selected.kind,selected.device_id,selected.groups,selected.index-1)});$('connection-history-occurrence-next').addEventListener('click',()=>{const selected=connectionHistoryOccurrenceSelection;if(selected)connectionHistoryOccurrenceSelect(selected.kind,selected.device_id,selected.groups,selected.index+1)});
   $('connection-history-review-start').value=connectionHistoryReviewSchedule.start;$('connection-history-review-end').value=connectionHistoryReviewSchedule.end;[0,1,2,3,4,5,6].forEach(day=>$('connection-history-review-weekday-'+day).checked=connectionHistoryReviewSchedule.weekdays.includes(day));$('connection-history-review-focus').checked=false;
   $('connection-history-review-apply').addEventListener('click',()=>connectionHistoryReviewApply());$('connection-history-review-reset').addEventListener('click',()=>connectionHistoryReviewApply(true));$('connection-history-review-focus').addEventListener('change',()=>{connectionHistoryReviewFocus=$('connection-history-review-focus').checked;renderConnectionHistoryTable()});
   $('connection-history-timeline-prev-window').addEventListener('click',()=>{connectionHistoryTimelineOffset++;renderConnectionHistoryTable()});$('connection-history-timeline-next-window').addEventListener('click',()=>{connectionHistoryTimelineOffset--;renderConnectionHistoryTable()});
   $('connection-history-timeline-prev-devices').addEventListener('click',()=>{connectionHistoryTimelineDevicePage--;renderConnectionHistoryTable()});$('connection-history-timeline-next-devices').addEventListener('click',()=>{connectionHistoryTimelineDevicePage++;renderConnectionHistoryTable()});
   $('connection-history-clear').addEventListener('click',()=>{['connection-history-search','connection-history-device','connection-history-state'].forEach(id=>$(id).value='');$('connection-history-scope').value='full_window';$('connection-history-order').value='newest';connectionHistoryTimelineZoom='full';connectionHistoryTimelineOffset=0;connectionHistoryTimelineDevicePage=0;$('connection-history-timeline-zoom').value='full';renderConnectionHistoryTable(true)});
  $('connection-history-prev').addEventListener('click',()=>{connectionHistoryPageNumber--;renderConnectionHistoryTable()});$('connection-history-next').addEventListener('click',()=>{connectionHistoryPageNumber++;renderConnectionHistoryTable()});
  connectionHistoryDownloads(clear($('connection-history-downloads')));
 }
 renderConnectionHistoryTable($('connection-history-scope').value==='selected_period');
}
"""

_HTML = _HTML.replace('<section class="page" id="page-connectivity" aria-label="Connectivity" hidden>', '<section class="page" id="page-connectivity" aria-label="Connectivity" hidden><details class="fold legacy-connection-assessment" id="saved-v1-4-connectivity"><summary>Saved V1.4 connection-event assessment · historical metrics and CSVs</summary>', 1)
_HTML = _HTML.replace('<div id="connection-table"></div></section></section>', '<div id="connection-table"></div></section></details>' + _CONNECTION_HISTORY_HTML + '</section>', 1)
_SCRIPT = _SCRIPT.replace("function renderEvidence(){", _CONNECTION_HISTORY_SCRIPT + "\nfunction renderEvidence(){", 1)
_STYLE += "\n#connection-history-ledger{margin-top:20px}#connection-history-ledger .tablewrap{max-height:650px}#connection-history-device{max-width:350px}.connection-history-device-id{display:block;overflow-wrap:anywhere;font-size:12px;font-weight:650}.connection-history-evidence{margin-top:0;padding-top:0;border-top:0;white-space:normal;min-width:180px;max-width:430px}.connection-history-message{white-space:pre-wrap;overflow-wrap:anywhere;font:11px/1.6 ui-monospace,Consolas,monospace;padding:11px;background:#f3f7fb;border-radius:8px;max-height:240px;overflow:auto}.connection-history-evidence td{white-space:normal;max-width:380px;overflow-wrap:anywhere}@media(max-width:560px){#connection-history-device{max-width:230px}}\n"
_STYLE += "\n.connection-history-graphs{min-width:0;max-width:100%;margin:18px 0 23px;padding:18px;background:#f7faff;border:1px solid #e0e9f3;border-radius:11px}.connection-history-graphs .statline{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:13px;margin-bottom:19px}.connection-history-graphs .statline>div{padding:10px 13px;border-left:3px solid #d4e2f1;background:#fff;border-radius:5px;min-width:0}.connection-history-graphs .statline span{display:block;font-size:11px;color:var(--sub)}.connection-history-graphs .statline b{display:block;font-size:24px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.connection-history-chart-card{padding:15px;background:#fff;border:1px solid #e1e9f2;border-radius:9px;margin-top:13px;min-width:0}.connection-history-chart-card h3{overflow-wrap:anywhere}.connection-timeline-controls{margin-top:14px}.connection-timeline-controls .desc{flex-basis:100%;overflow-wrap:anywhere}.connection-timeline-legend{display:flex;flex-wrap:wrap;gap:9px 18px;margin:11px 0;font-size:11px;color:var(--sub)}.connection-timeline-legend span::before{content:'';display:inline-block;width:19px;margin-right:6px;vertical-align:middle;border-top:3px dashed #078879}.connection-timeline-legend .disconnected::before{border-color:#b26b10}.connection-timeline-legend .uncertain::before{height:10px;border:0;background:repeating-linear-gradient(45deg,#eed9af,#eed9af 2px,#faf1db 2px,#faf1db 5px)}.connection-timeline-legend .unknown::before{height:10px;border:0;background:#e8edf3}.connection-timeline-legend .marker::before{display:none}.connection-timeline-viewport{max-width:100%;min-width:0;max-height:645px;overflow:auto;border:1px solid #d9e4ef;border-radius:8px;background:#fff;margin-top:13px;isolation:isolate}.connection-timeline-grid{width:1200px;min-width:1200px}.connection-timeline-row,.connection-timeline-axis-row{display:grid;grid-template-columns:240px 960px}.connection-timeline-row{border-top:1px solid #e1e9f2;min-height:144px}.connection-timeline-axis-row{position:sticky;top:0;z-index:3;background:#f0f5fb;box-shadow:0 1px 0 #d9e4ef}.connection-timeline-label{position:sticky;left:0;z-index:2;background:#fff;border-right:1px solid #d9e4ef;padding:12px 13px;display:flex;flex-direction:column;gap:4px;justify-content:center;min-width:0}.connection-timeline-label strong{font-size:12px;line-height:1.35;overflow-wrap:anywhere}.connection-timeline-full-id{font:10.5px/1.35 ui-monospace,Consolas,monospace;overflow-wrap:anywhere;color:var(--sub)}.connection-timeline-label small{font-size:10px;color:var(--sub)}.connection-timeline-label-head{background:#f0f5fb;z-index:4;font-size:11px;font-weight:650}.connection-timeline-row svg{width:960px;height:144px;display:block}.connection-timeline-axis-row svg{width:960px;height:52px;display:block}.connection-timeline-row svg text,.connection-timeline-axis-row svg text{font:10.5px 'Segoe UI',sans-serif;fill:#526b84}.connection-timeline-evidence{margin:12px 0 0;padding:12px 14px;border-left:3px solid #a7c2df;background:#f5f8fc;border-radius:6px;overflow-wrap:anywhere;font-size:12px}.connection-timeline-evidence>.tablewrap{max-height:240px!important}.connection-timeline-evidence .connection-history-evidence{max-width:none}.connection-timeline-value{display:flex;gap:12px;padding:12px 14px;background:#edf7f4;border:1px solid #d3e9e2;border-radius:8px;margin-top:15px;font-size:11.5px;color:#315c52}.connection-timeline-value strong{white-space:nowrap}.connection-history-graphs>.desc{margin-top:13px;font-size:11px}@media(max-width:650px){.connection-history-graphs{padding:10px}.connection-history-graphs .statline{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}.connection-history-graphs .statline b{font-size:20px}.connection-history-chart-card{padding:9px}.connection-timeline-grid{width:1090px;min-width:1090px}.connection-timeline-row,.connection-timeline-axis-row{grid-template-columns:130px 960px}.connection-timeline-label{padding:10px}.connection-timeline-label strong{font-size:11px}.connection-timeline-full-id{font-size:10px}.connection-timeline-value{display:block}.connection-timeline-value strong{display:block;margin-bottom:5px}.connection-timeline-controls>label{min-width:0;flex-basis:100%}}\n"
_STYLE += "\n.connection-review-schedule{margin:16px 0;padding:12px 14px;border:1px solid #cbdcf0;border-radius:8px;background:#f6faff;min-width:0}.connection-review-schedule legend{padding:0 6px;font-size:12px;font-weight:650;color:var(--navy)}.connection-review-schedule legend .badge{margin-left:7px;font-size:9px}.connection-review-schedule .filters{margin-top:10px;margin-bottom:10px}.connection-review-schedule input[type=time]{min-width:0;width:112px;padding:6px 8px;border:1px solid #c8d8e9;border-radius:6px;background:#fff;color:var(--ink)}.connection-review-weekdays{display:flex;gap:7px;flex-wrap:wrap;margin:10px 0}.connection-review-weekdays label{display:flex;align-items:center;gap:4px;border:1px solid #d5e2f0;background:#fff;padding:5px 8px;border-radius:6px;font-size:11px;cursor:pointer}.connection-review-schedule input[type=checkbox]{width:auto;min-width:0;accent-color:#2361d9}.connection-review-focus{display:flex;gap:7px;align-items:center;font-size:11px;margin:11px 0}.connection-review-error{color:#9d353d;border-left:3px solid #c67a7f;padding:7px 10px;background:#fff2f2;font-size:11px;margin-top:9px}.connection-review-error[hidden]{display:none}.connection-timeline-legend .review-window::before{height:10px;border:1px solid #c7dcf8;background:#e3efff}.connection-review-schedule>.desc{font-size:11px;margin-top:8px;overflow-wrap:anywhere}@media(max-width:650px){.connection-review-schedule{padding:10px}.connection-review-schedule .filters>label{min-width:0;flex-basis:100%}.connection-review-schedule .filters input[type=time]{width:110px;min-width:0}.connection-review-weekdays{gap:5px}.connection-review-schedule legend .badge{display:block;margin:4px 0}.connection-review-focus{align-items:flex-start}}\n"


_STYLE += "\n.connection-timeline-legend .dynamic-marker::before{display:none}.legacy-connection-assessment{margin-bottom:20px}.legacy-connection-assessment>summary{font-size:13px;color:#546d85}\n"

_STYLE += "\n.connection-occurrence-toggles label{font-size:11px;display:flex;align-items:center;gap:7px}.connection-occurrence-toggles input[type=checkbox]{width:auto;min-width:0;accent-color:#426bb0}.connection-timeline-legend .occurrence-dynamic::before,.connection-timeline-legend .occurrence-static::before{display:none}.connection-timeline-legend .occurrence-dynamic{color:#426bb0}.connection-timeline-legend .occurrence-static{color:#a34981}.connection-occurrence-inspector{padding:12px 14px;margin-top:13px;border:1px solid #d9e4ef;border-radius:8px;background:#f8fbff;min-width:0}.connection-occurrence-inspector .ptitle{gap:8px;align-items:flex-start;flex-wrap:wrap}.connection-occurrence-inspector h3{font-size:13px}.connection-occurrence-inspector .tablewrap{max-height:260px!important}.connection-occurrence-inspector td{white-space:normal;overflow-wrap:anywhere;max-width:270px}.connection-occurrence-inspector .filters{margin-top:8px}.connection-occurrence-inspector #connection-history-occurrence-evidence{font-size:12px;overflow-wrap:anywhere}@media(max-width:650px){.connection-occurrence-toggles{display:block}.connection-occurrence-toggles label{margin:8px 0;min-width:0}.connection-occurrence-inspector{padding:10px}}\n"
