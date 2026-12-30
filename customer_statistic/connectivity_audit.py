"""Export a portable, local connection-log case without exposing value bags."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import shutil
from typing import Any
import uuid

from .exporter import ExportError, custom_value, file_hash, safe_path, write_json
from .pm_export import _manifest, _verified_rows
from .pm_workspace import _analysis_header
from .queries import parse_utc, utc_text


class ConnectivityAuditError(ExportError):
    """The saved evidence cannot safely be joined or published."""


DEFAULT_GROUPS = ("Ely S0836", "Foss Island S0609")
DEFAULT_EXAMPLE_DEVICE = "0060ef430c01-bebf272fb1c93e07"
DEFAULT_EXAMPLE_START = "2026-12-22T04:22:39Z"
DEFAULT_EXAMPLE_END = "2026-12-22T09:48:44Z"
IDENTITY_FIELDS = ("device_id", "sql_device_id", "device_name", "group_ids", "group_names")
EVENT_FIELDS = (*IDENTITY_FIELDS, "connected", "logged_at_utc", "event_timestamp_utc",
                "effective_timestamp_utc", "timestamp_source", "lastUpdate", "item_count",
                "sql_result_tuple_text", "sql_result_boolean_1", "sql_result_boolean_2", "sql_result_boolean_3",
                "raw_message", "raw_message_status", "safe_message", "operation_id", "invocation_id",
                "azure_function_invocation_id", "function_name", "source_path", "source_line_number",
                "event_id", "sequence_number", "previous_connected", "previous_effective_timestamp_utc",
                "previous_source_path", "previous_source_line_number", "change_kind", "observed_change",
                "same_event_timestamp_as_previous", "in_report_week_by_effective_time", "in_report_week_by_log_time",
                "in_export_by_effective_time")
INTERVAL_FIELDS = (*IDENTITY_FIELDS, "source_label", "source_group_name", "start_utc", "end_utc",
                   "estimated_offline_minutes", "business_hours_offline_minutes", "left_censored", "right_censored",
                   "conflicting_dynamic_telemetry", "dynamic_samples_during_interval", "timestamp_basis",
                   "interval_source_path", "interval_source_line_number")
DYNAMIC_FIELDS = (*IDENTITY_FIELDS, "logged_at_utc", "device_timestamp_utc", "msgTimestamp",
                  "system_uptime_seconds", "system_uptime_raw", "uptime_value_status", "estimated_boot_at_utc",
                  "device_to_log_delay_seconds", "item_count", "operation_id", "source_path", "source_line_number",
                  "event_id", "payload_integrity", "in_example_interval")
TUPLE = re.compile(r"UpdateDeviceConnectionState:\s*(\((true|false),\s*(true|false),\s*(true|false)\))", re.I)


def _stamp(value: Any) -> datetime | None:
    try:
        return parse_utc(value) if isinstance(value, str) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _scalar_number(value: Any) -> Any:
    """Keep numeric source types/strings, never unexpected free-form payload text."""
    return value if isinstance(value, bool) or _number(value) is not None else None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _object(path: Path) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (OSError, ValueError):
        raise ConnectivityAuditError("A required saved audit metadata file is missing or malformed.") from None


def _csv(path: Path, fields: tuple[str, ...] | list[str], rows: list[dict]) -> None:
    def cell(value):
        if value is None:
            return ""
        if isinstance(value, (dict, list, bool)):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r"))):
            return "'" + value
        return value

    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({key: cell(row.get(key)) for key in fields} for row in rows)


def _jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            portable = {**row, "source_ref": {"path": row["source_path"], "line_number": row["source_line_number"],
                                             "event_id": row["event_id"], "operation_id": row["operation_id"]}}
            handle.write(json.dumps(portable, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


def _selection(directory: Path, identity: str, manifest: dict, names: tuple[str, ...], expected: int | None):
    path = safe_path(directory, "metadata/sql_inventory.json")
    snapshot = _object(path)
    observed = _stamp(snapshot.get("observed_at_utc"))
    if (snapshot.get("schema_version") != 1 or snapshot.get("customer_identity") != identity
            or snapshot.get("complete") is not True or snapshot.get("verified") is not True
            or snapshot.get("source") != "sql" or snapshot.get("snapshot_kind") != "current_inventory"
            or snapshot.get("stale") is True or snapshot.get("refresh_failed") is True
            or not observed or observed < parse_utc(manifest["end_utc"])
            or not isinstance(snapshot.get("snapshot_id"), str) or not snapshot["snapshot_id"]):
        raise ConnectivityAuditError("The audit requires a verified complete, customer-bound current SQL snapshot no older than the export end.")
    for key in ("devices", "groups", "memberships"):
        if not isinstance(snapshot.get(key), list) or any(not isinstance(row, dict) for row in snapshot[key]):
            raise ConnectivityAuditError("The SQL inventory has an invalid device/group ledger.")
    groups = {}
    for name in names:
        found = [row for row in snapshot["groups"] if row.get("group_name") == name]
        if len(found) != 1 or type(found[0].get("group_id")) is not int:
            raise ConnectivityAuditError("An audit group name is missing or ambiguous in the saved SQL snapshot.")
        groups[found[0]["group_id"]] = name
    sql = {}
    for row in snapshot["devices"]:
        device = row.get("device_id")
        if not isinstance(device, str) or not device or device in sql:
            raise ConnectivityAuditError("The SQL inventory has missing or duplicate device identifiers.")
        sql[device] = row
    memberships = defaultdict(set)
    for row in snapshot["memberships"]:
        if row.get("group_id") in groups:
            if row.get("device_id") not in sql:
                raise ConnectivityAuditError("A selected SQL membership has no matching device.")
            memberships[row["device_id"]].add(row["group_id"])
    if not memberships or expected is not None and len(memberships) != expected:
        raise ConnectivityAuditError("The selected current SQL membership count differs from the requested audit scope.")
    selected = {}
    for device, ids in memberships.items():
        selected[device] = {"sql_device_id": device, "device_name": _text(sql[device].get("device_name")),
                            "group_ids": sorted(ids), "group_names": [groups[number] for number in sorted(ids)]}
    folded = defaultdict(list)
    for device in selected:
        folded[device.casefold()].append(device)
    if any(len(values) != 1 for values in folded.values()):
        raise ConnectivityAuditError("Selected SQL identifiers collide without letter case; audit joins are ambiguous.")
    return selected, {key: value[0] for key, value in folded.items()}, snapshot, path, file_hash(path), groups


def _metadata(device: str, selected: dict, folded: dict) -> dict | None:
    sql_id = device if device in selected else folded.get(device.casefold())
    return {"device_id": device, **selected[sql_id]} if sql_id else None


def _connection(row: dict, metadata: dict, relative: str, line: int, low: datetime, week: datetime, high: datetime) -> dict:
    if row.get("event_id") != 2100 or row.get("record_kind", "connection") != "connection":
        raise ConnectivityAuditError("A connection-manifest source contains an unexpected event type.")
    dimensions = row.get("custom_dimensions", {})
    if not isinstance(dimensions, dict):
        raise ConnectivityAuditError("A connection source contains malformed trace dimensions.")
    logged = parse_utc(row["logged_at_utc"])
    reported = _stamp(row.get("event_timestamp_utc"))
    effective = reported or logged
    message = _text(row.get("raw_message"))
    tuple_match = TUPLE.search(message) or TUPLE.search(_text(custom_value(dimensions, "messages")))
    tuple_text = tuple_match.group(1) if tuple_match else ""
    raw_pattern = (r"\[" + re.escape(row["customer_identity"]) + r"\],\s*" + re.escape(row["device_id"])
                   + r":\s*\d+\s*\(DeviceConnection\)\s*(?:true|false)\s*\|\s*-?\d+(?:\.\d+)?\s*\|\s*"
                   + r"UpdateDeviceConnectionState:\s*\((?:true|false),\s*(?:true|false),\s*(?:true|false)\)\s*")
    safe_raw = bool(re.fullmatch(raw_pattern, message, re.I))
    update = _scalar_number(custom_value(dimensions, "lastUpdate"))
    result = {**metadata, "connected": row["connected"], "logged_at_utc": row["logged_at_utc"],
              "event_timestamp_utc": row.get("event_timestamp_utc") if reported else None,
              "effective_timestamp_utc": utc_text(effective), "timestamp_source": _text(row.get("timestamp_source")),
              "lastUpdate": update, "item_count": _scalar_number(row.get("item_count")),
              "sql_result_tuple_text": tuple_text,
              "raw_message": message if safe_raw else "",
              "raw_message_status": "unaltered_recognized_connection_template" if safe_raw else "not_exported_unrecognized_template",
              "operation_id": _text(row.get("operation_id")) or _text(custom_value(dimensions, "operationId")) or _text(custom_value(dimensions, "operation_Id")),
              "invocation_id": _text(custom_value(dimensions, "InvocationId")),
              "azure_function_invocation_id": _text(custom_value(dimensions, "AzureFunctions_InvocationId")),
              "function_name": _text(custom_value(dimensions, "AzureFunctions_FunctionName")),
              "source_path": relative, "source_line_number": line, "event_id": 2100,
              "in_report_week_by_effective_time": week <= effective < high,
              "in_report_week_by_log_time": week <= logged < high, "in_export_by_effective_time": low <= effective < high}
    for index in range(1, 4):
        result[f"sql_result_boolean_{index}"] = tuple_match.group(index + 1).casefold() == "true" if tuple_match else None
    result["safe_message"] = json.dumps({"device_id": row["device_id"], "connected": row["connected"],
                                        "lastUpdate": update, "sql_result_tuple_text": tuple_text}, separators=(",", ":"))
    return result


def _sequence(rows: list[dict]) -> None:
    rows.sort(key=lambda row: (row["sql_device_id"], parse_utc(row["effective_timestamp_utc"]),
                               parse_utc(row["logged_at_utc"]), row["source_path"], row["source_line_number"]))
    previous, counts = {}, Counter()
    for row in rows:
        identity = row["sql_device_id"]
        before = previous.get(identity)
        counts[identity] += 1
        row.update(sequence_number=counts[identity], previous_connected=before["connected"] if before else None,
                   previous_effective_timestamp_utc=before["effective_timestamp_utc"] if before else None,
                   previous_source_path=before["source_path"] if before else None,
                   previous_source_line_number=before["source_line_number"] if before else None,
                   change_kind="initial_observation" if not before else "repeated_observation" if before["connected"] == row["connected"] else "observed_change",
                   observed_change=before["connected"] != row["connected"] if before else None,
                   same_event_timestamp_as_previous=bool(before and before["effective_timestamp_utc"] == row["effective_timestamp_utc"]))
        previous[identity] = row


def _intervals(directory: Path, filename: str, selected: dict, folded: dict, low: datetime, high: datetime):
    path = safe_path(directory, "publish/" + filename)
    if not path.is_file():
        return None, None
    digest, result = file_hash(path), []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not {"device_id", "start_utc", "end_utc", "conflicting_dynamic_telemetry"} <= set(reader.fieldnames or []):
            raise ConnectivityAuditError("A saved connection-interval CSV has an invalid schema.")
        for line, row in enumerate(reader, 2):
            metadata = _metadata(row.get("device_id", ""), selected, folded)
            if metadata is None:
                continue
            start, end = _stamp(row.get("start_utc")), _stamp(row.get("end_utc"))
            if start is None or end is None or not low <= start <= end <= high:
                raise ConnectivityAuditError("A selected saved interval falls outside its bound analysis period.")
            item = {**metadata, **{key: row.get(key) for key in INTERVAL_FIELDS if key not in IDENTITY_FIELDS},
                    "source_label": row.get("label", ""), "source_group_name": row.get("group_name", ""),
                    "interval_source_path": "publish/" + filename, "interval_source_line_number": line}
            for key in ("left_censored", "right_censored", "conflicting_dynamic_telemetry"):
                raw = str(row.get(key, "")).casefold()
                item[key] = raw == "true" if raw in {"true", "false"} else None
            for key in ("estimated_offline_minutes", "business_hours_offline_minutes", "dynamic_samples_during_interval"):
                item[key] = _number(row.get(key))
            result.append(item)
    if file_hash(path) != digest:
        raise ConnectivityAuditError("Saved connection intervals changed while the audit was being prepared.")
    return result, {"path": "publish/" + filename, "sha256": digest}


def _dynamic(row: dict, metadata: dict, relative: str, line: int) -> dict:
    payload = row["dynamic_data"]
    normalized = {re.sub(r"[^a-z0-9]", "", str(key).casefold()): value for key, value in payload.items()}
    uptime_raw = normalized.get("systemuptime", normalized.get("uptime"))
    if uptime_raw is None and isinstance(normalized.get("devicestatus"), dict):
        nested = {re.sub(r"[^a-z0-9]", "", str(key).casefold()): value for key, value in normalized["devicestatus"].items()}
        uptime_raw = nested.get("systemuptime", nested.get("uptime"))
    uptime = _number(uptime_raw)
    valid = uptime is not None and uptime >= 0
    device = _stamp(row.get("device_timestamp_utc"))
    if device is None:
        seconds = _number(normalized.get("msgtimestamp"))
        try:
            device = datetime.fromtimestamp(seconds, timezone.utc) if seconds is not None and seconds >= 0 else None
        except (ValueError, OverflowError, OSError):
            device = None
    boot = None
    if valid and device:
        try:
            boot = utc_text(device - timedelta(seconds=uptime))
        except (OverflowError, ValueError):
            pass
    logged = parse_utc(row["logged_at_utc"])
    return {**metadata, "logged_at_utc": row["logged_at_utc"], "device_timestamp_utc": utc_text(device) if device else None,
            "msgTimestamp": _scalar_number(normalized.get("msgtimestamp")), "system_uptime_seconds": uptime if valid else None,
            "system_uptime_raw": _scalar_number(uptime_raw), "uptime_value_status": "valid_nonnegative_seconds" if valid else "missing_or_invalid",
            "estimated_boot_at_utc": boot, "device_to_log_delay_seconds": round((logged-device).total_seconds(), 6) if device else None,
            "item_count": _scalar_number(row.get("item_count")), "operation_id": _text(row.get("operation_id")),
            "source_path": relative, "source_line_number": line, "event_id": 11005,
            "payload_integrity": _text(row.get("payload_integrity")), "in_example_interval": True}


def export_connectivity_audit(customer_dir: Path, *, customer_identity: str, output_dir: Path | None = None,
                              group_names: tuple[str, ...] = DEFAULT_GROUPS, expected_device_count: int | None = 11,
                              example_device_id: str | None = DEFAULT_EXAMPLE_DEVICE,
                              example_start_utc: str = DEFAULT_EXAMPLE_START, example_end_utc: str = DEFAULT_EXAMPLE_END) -> dict:
    """Export verified retained Event2100 rows, scoped intervals and one conflict case.

    No network request is made. Existing audit output is preserved as a sibling
    backup only after every source hash, row count and binding has been checked.
    """
    directory = Path(customer_dir).resolve()
    manifest, leaves, manifest_hash = _manifest(directory, customer_identity)
    low, high = parse_utc(manifest["start_utc"]), parse_utc(manifest["end_utc"])
    header_path = safe_path(directory, "publish/analysis.json")
    header = _analysis_header(header_path)
    window = header.get("window", {})
    if (header.get("customer_identity") != customer_identity or _stamp(window.get("start_utc")) != low
            or _stamp(window.get("end_utc")) != high or header.get("summary", {}).get("records_used") != manifest["row_count"]):
        raise ConnectivityAuditError("The saved analysis is not bound to the current customer/export window.")
    week = _stamp(window.get("report_start_utc"))
    if week is None or not low <= week < high:
        raise ConnectivityAuditError("The saved analysis has an invalid report-week boundary.")
    selected, folded, sql, sql_path, sql_hash, groups = _selection(directory, customer_identity, manifest, group_names, expected_device_count)
    weekly, weekly_source = _intervals(directory, "connection_incidents.csv", selected, folded, week, high)
    full, full_source = _intervals(directory, "connection_incidents_full_window.csv", selected, folded, low, high)
    if weekly is None:
        raise ConnectivityAuditError("The bound weekly connection-interval CSV is required for the conflict audit.")
    example_start, example_end = _stamp(example_start_utc), _stamp(example_end_utc)
    example_interval = None
    if example_device_id is not None:
        if (_metadata(example_device_id, selected, folded) is None or example_start is None or example_end is None
                or not low <= example_start < example_end <= high):
            raise ConnectivityAuditError("The requested example device/range is outside the bound selected audit scope.")
        matches = [row for row in weekly if row["device_id"].casefold() == example_device_id.casefold()
                   and _stamp(row["start_utc"]) == example_start and _stamp(row["end_utc"]) == example_end
                   and row["conflicting_dynamic_telemetry"] is True]
        if len(matches) != 1:
            raise ConnectivityAuditError("The requested example must exactly match one saved conflicting weekly interval.")
        example_interval = matches[0]
    events, dynamic, verified = [], [], []
    for entry in leaves:
        for line, row in _verified_rows(directory, entry, customer_identity, "connection"):
            metadata = _metadata(row["device_id"], selected, folded)
            if metadata is not None:
                events.append(_connection(row, metadata, entry["connection_path"], line, low, week, high))
        if entry.get("connection_path"):
            verified.append({"path": entry["connection_path"], "sha256": entry["connection_sha256"], "row_count": entry["connection_row_count"], "kind": "connection"})
        if example_interval is not None and parse_utc(entry["start_utc"]) < example_end and parse_utc(entry["end_utc"]) > example_start:
            for line, row in _verified_rows(directory, entry, customer_identity, "dynamic"):
                if row["device_id"].casefold() == example_device_id.casefold() and example_start <= parse_utc(row["logged_at_utc"]) < example_end:
                    if row.get("event_id", 11005) != 11005:
                        raise ConnectivityAuditError("An example dynamic source contains an unexpected event type.")
                    dynamic.append(_dynamic(row, _metadata(row["device_id"], selected, folded), entry["path"], line))
            verified.append({"path": entry["path"], "sha256": entry["sha256"], "row_count": entry["row_count"], "kind": "dynamic_example_source"})
    _sequence(events)
    dynamic.sort(key=lambda row: (parse_utc(row["logged_at_utc"]), row["source_path"], row["source_line_number"]))
    week_events = [row for row in events if row["in_report_week_by_effective_time"]]
    per_device = []
    for sql_id, metadata in selected.items():
        rows = [row for row in events if row["sql_device_id"] == sql_id]
        intervals = [row for row in weekly if row["sql_device_id"] == sql_id]
        per_device.append({"device_id": sql_id, **metadata, "raw_events_30d": len(rows),
                           "raw_events_week": sum(row["in_report_week_by_effective_time"] for row in rows),
                           "observed_changes_30d": sum(row["observed_change"] is True for row in rows),
                           "repeated_observations_30d": sum(row["change_kind"] == "repeated_observation" for row in rows),
                           "weekly_intervals": len(intervals), "weekly_conflicting_intervals": sum(row["conflicting_dynamic_telemetry"] is True for row in intervals),
                           "sampling_weighted_event_rows": sum((_number(row["item_count"]) or 0) > 1 for row in rows)})
    per_device.sort(key=lambda row: (-row["weekly_conflicting_intervals"], -row["weekly_intervals"], row["device_id"]))
    group_summary = [{"group_id": group_id, "group_name": name,
                      "device_count": sum(group_id in row["group_ids"] for row in per_device),
                      "weekly_intervals": sum(row["weekly_intervals"] for row in per_device if group_id in row["group_ids"]),
                      "weekly_conflicting_intervals": sum(row["weekly_conflicting_intervals"] for row in per_device if group_id in row["group_ids"])} for group_id, name in groups.items()]
    quality = {"schema_version": 1, "audit_type": "connection_raw_case_evidence", "customer_identity": customer_identity,
               "customer_name": manifest.get("customer_name", ""), "generated_at_utc": utc_text(datetime.now(timezone.utc)),
               "export_run_id": manifest["run_id"], "source_manifest_sha256": manifest_hash,
               "window": {"start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"], "report_start_utc": window["report_start_utc"]},
               "sql_membership": {"snapshot_id": sql["snapshot_id"], "observed_at_utc": sql["observed_at_utc"], "sha256": sql_hash,
                                  "scope": "Current membership at the saved SQL snapshot, not historical assignment at each log time.", "groups": group_summary},
               "counts": {"selected_devices": len(selected), "raw_connection_events_30d": len(events), "raw_connection_events_week": len(week_events),
                          "weekly_intervals": len(weekly), "weekly_conflicting_intervals": sum(row["conflicting_dynamic_telemetry"] is True for row in weekly),
                          "full_window_intervals": len(full) if full is not None else None,
                          "full_window_conflicting_intervals": sum(row["conflicting_dynamic_telemetry"] is True for row in full) if full is not None else None,
                          "sampling_weighted_connection_rows": sum((_number(row["item_count"]) or 0) > 1 for row in events),
                          "unrecognized_raw_messages_not_ported": sum(row["raw_message_status"] != "unaltered_recognized_connection_template" for row in events),
                          "same_event_timestamp_ties": sum(row["same_event_timestamp_as_previous"] for row in events), "example_dynamic_rows": len(dynamic)},
               "example": {"device_id": example_device_id, "start_utc": example_start_utc, "end_utc": example_end_utc,
                           "saved_interval": example_interval, "raw_dynamic_rows": len(dynamic),
                           "raw_count_matches_saved_analysis_count": len(dynamic) == example_interval["dynamic_samples_during_interval"] if example_interval else None},
               "analysis_header": header, "interval_sources": [row for row in (weekly_source, full_source) if row],
               "verified_raw_sources": verified,
               "limitations": ["Every retained selected connection row is preserved, including repeated states and exact duplicates. The first retained observation is not a transition from UNKNOWN.",
                               "30-day raw rows use the manifest's log-time window. The week subset and sequence use event_timestamp_utc when valid, otherwise logged_at_utc. lastUpdate is function processing time, not an original IoT Hub physical transition time.",
                               "Sequence ties are ordered by log time and source reference; equal effective timestamps can leave physical order uncertain.",
                               "Trace sampling, retention and pipeline loss can omit events. item_count=1 does not prove complete delivery; sampling weights do not reconstruct missing events.",
                               "SQL tuple Boolean positions are exported without assigning undocumented meanings. They are not a physical availability verdict.",
                               "Recognized Event2100 template messages are copied unaltered. Unrecognized message text and full custom-dimension/dynamic-payload bags are omitted from portable artifacts; original customer files remain unchanged.",
                               "Connection intervals are copied from the bound saved analysis CSVs, not reclassified as confirmed outages. Device-to-log delay is a clock comparison, not proven network latency.",
                               "Dynamic example rows preserve raw retained observations and sampling weights. Source payloads/credentials are not included, and a raw row count may differ from deduplicated analytical sample counts."]}
    publish = safe_path(directory, "publish")
    requested = Path(output_dir).absolute() if output_dir is not None else publish / "connectivity_audit"
    target = requested.resolve()
    if (publish != directory / "publish" or target != requested or not target.is_relative_to(publish)
            or target == publish or target.parent != publish):
        raise ConnectivityAuditError("Audit output must be a direct subfolder of this customer's real publish directory.")
    if target.exists() and (not target.is_dir() or any(target.iterdir()) and _object(target / "quality.json").get("audit_type") != quality["audit_type"]):
        raise ConnectivityAuditError("The requested output is not an owned audit directory; it was not replaced.")
    stage = safe_path(publish, ".connectivity-audit-stage-" + uuid.uuid4().hex)
    stage.mkdir()
    backup = None
    try:
        _csv(stage / "connection_events_30d.csv", EVENT_FIELDS, events)
        _jsonl(stage / "connection_events_30d.jsonl", events)
        _csv(stage / "connection_events_week.csv", EVENT_FIELDS, week_events)
        _csv(stage / "connection_intervals_week.csv", INTERVAL_FIELDS, weekly)
        priority = sorted(weekly, key=lambda row: (row["conflicting_dynamic_telemetry"] is not True, -(_number(row["dynamic_samples_during_interval"]) or 0), row["device_id"], row["start_utc"]))
        _csv(stage / "connection_intervals_priority.csv", INTERVAL_FIELDS, priority)
        if full is not None:
            _csv(stage / "connection_intervals_30d.csv", INTERVAL_FIELDS, full)
        _csv(stage / "targeted_example_dynamic_evidence.csv", DYNAMIC_FIELDS, dynamic)
        _jsonl(stage / "targeted_example_dynamic_evidence.jsonl", dynamic)
        _csv(stage / "device_priority.csv", (*IDENTITY_FIELDS, "raw_events_30d", "raw_events_week", "observed_changes_30d", "repeated_observations_30d", "weekly_intervals", "weekly_conflicting_intervals", "sampling_weighted_event_rows"), per_device)
        write_json(stage / "selected_devices.json", {"sql_snapshot_id": sql["snapshot_id"], "devices": per_device})
        (stage / "README.md").write_text("# Local connectivity audit\n\nThis package contains retained connection logs, not confirmed physical online/offline history.\n\n"
            "- connection_events_30d.csv/jsonl: every retained selected Event2100 row; repeats and duplicates remain. JSONL preserves scalar types and unmodified recognized messages.\n"
            "- connection_events_week.csv: effective-event-time subset; its previous state can come from the earlier part of the same retained export.\n"
            "- connection_intervals_week.csv and connection_intervals_priority.csv: bound saved interval evidence; priority puts conflicts with Dynamic Data first. connection_intervals_30d.csv exists only when full-window interval evidence was available.\n"
            "- targeted_example_dynamic_evidence.csv/jsonl: allowlisted dynamic observations logged inside the exact selected conflict interval. system_uptime_seconds is machine runtime in seconds. A boot estimate requires the device timestamp; no log-time substitution is made.\n"
            "- device_priority.csv and selected_devices.json: current SQL membership/name context and evidence counts. Current membership is not historical group movement.\n"
            "- quality.json: frozen bounds, input hashes, counts, example join and capture limitations.\n\n"
            "SQL result Boolean fields retain positional values without undocumented semantics. safe_message contains only named device/state/lastUpdate/tuple fields. Full custom dimensions and dynamic payloads are intentionally absent. Source file and physical line identify the existing original local JSONL.\n\n"
            "CSV uses UTF-8 BOM; import DeviceID as text to retain leading zeros. Formula-like text is prefixed with an apostrophe for spreadsheets; JSONL retains the allowlisted original text. All boundaries are UTC, start inclusive and end exclusive.\n", encoding="utf-8")
        quality["files"] = {path.name: {"sha256": file_hash(path), "size_bytes": path.stat().st_size} for path in stage.iterdir() if path.is_file()}
        write_json(stage / "quality.json", quality)
        if file_hash(safe_path(directory, "export_manifest.json")) != manifest_hash or file_hash(sql_path) != sql_hash or _analysis_header(header_path) != header:
            raise ConnectivityAuditError("The export, SQL snapshot or analysis binding changed while the audit was being prepared.")
        for source in quality["interval_sources"]:
            if file_hash(safe_path(directory, source["path"])) != source["sha256"]:
                raise ConnectivityAuditError("The source interval evidence changed before publication.")
        for source in verified:
            if file_hash(safe_path(directory, source["path"])) != source["sha256"]:
                raise ConnectivityAuditError("A verified raw source changed before audit publication.")
        if target.exists():
            backup = safe_path(publish, "." + target.name + ".previous-" + uuid.uuid4().hex)
            target.rename(backup)
        try:
            stage.rename(target)
        except BaseException:
            if backup is not None:
                backup.rename(target)
            raise
    finally:
        # Only this run's freshly created, verified stage can be cleaned up.
        if stage.exists() and stage.resolve().parent == publish.resolve() and stage.name.startswith(".connectivity-audit-stage-") and not stage.is_symlink():
            shutil.rmtree(stage)
    return {"output_dir": str(target), "previous_output": str(backup) if backup else None,
            "counts": quality["counts"], "paths": {path.name: str(path) for path in target.iterdir() if path.is_file()}, "quality": quality}
