"""Verified, allowlisted retained Event2100 ledger for an entire frozen export.

Rows remain observations: no deduplication, state collapse, SQL-catalog filter,
or inference of missing physical connection transitions is applied here.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .exporter import ExportError, custom_value, file_hash, safe_path
from .pm_export import _manifest, _read_object, _stamp, _verified_rows

CONNECTION_HISTORY_FILES = ("device_connection_events.csv", "device_connection_events.jsonl", "device_connection_events_quality.json")
FIELDS = ("device_id", "connected", "lastUpdate", "last_update_utc", "logged_at_utc", "item_count", "operation_id", "source_path", "source_line_number", "raw_message", "sql_result_tuple_text")
_TUPLE = r"UpdateDeviceConnectionState:\s*\((?:True|False),\s*(?:True|False),\s*(?:True|False)\)"
_MESSAGE = re.compile(r"\A\[(?P<identity>[^\]\r\n]+)\],\s*(?P<device>[^:\s]+):\s*[0-9]+\s*\(DeviceConnection\)\s*(?P<state>true|false)\s*\|\s*(?P<last>[+-]?[0-9]+(?:\.[0-9]+)?)\s*\|\s*(?P<tuple>"+_TUPLE+r")\s*\Z", re.I)
_SQL_TUPLE = re.compile(_TUPLE, re.I)
_NUMERIC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
LIMITATIONS = [
    "This ledger contains retained exported Event2100 observations, including repeated states and duplicate rows. It is not an unsampled or complete inventory of original IoT Hub transitions.",
    "lastUpdate is the original recorded Unix-seconds scalar when numeric. last_update_utc derives only from that value, including zero; no millisecond heuristic or logged-time fallback is applied.",
    "The inspected producer stamps lastUpdate with processing UtcNow after Table/SQL work and possible awaited reassignment. Neither lastUpdate nor the Application Insights logged timestamp proves the original physical connect/disconnect time.",
    "The SQL tuple is (updateStatus, previousConnectionState, isSame), not three physical connection results. Repeated or failed updates can still produce a trace.",
    "Sampling weights are retained as item_count; a weighted row does not identify the omitted states or prove that a particular transition occurred. item_count=1 does not establish complete capture.",
    "Missing operation IDs or source fields are left unavailable. The ledger does not reconstruct information omitted by an older canonical exporter.",
]


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _last_update(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None, None
    if isinstance(value, str) and _NUMERIC.fullmatch(value.strip()) is None:
        return None, None
    try:
        numeric = float(value)
        if not math.isfinite(numeric):
            return None, None
    except (ValueError, TypeError, OverflowError):
        return None, None
    try:
        stamp = _iso(datetime.fromtimestamp(numeric, timezone.utc))
    except (ValueError, OverflowError, OSError):
        stamp = None
    return value, stamp


def _order(event):
    # datetime has microsecond precision; the additional exact fraction resolves
    # the seventh Azure timestamp digit without changing the exported string.
    fraction = re.search(r"[T ]\d\d:\d\d:\d\d\.([0-9]+)", event["logged_at_utc"])
    remainder = Decimal("0."+fraction[1]) if fraction else Decimal(0)
    return (_stamp(event["logged_at_utc"], "connection event"), remainder, event["device_id"], event["source_path"], event["source_line_number"])


def build_connection_history(customer_dir: Path, customer_identity: str) -> dict:
    """Validate all current connection leaves before returning any ledger."""
    customer_dir = Path(customer_dir).resolve()
    manifest_path = safe_path(customer_dir, "export_manifest.json")
    manifest = _read_object(manifest_path)
    binding = _read_object(safe_path(customer_dir, "customer.json"))
    if binding.get("customer_identity") != customer_identity or manifest.get("customer_identity") != customer_identity:
        raise ExportError("Connection-history customer identity does not match its frozen export.")
    low, high = _stamp(manifest.get("start_utc"), "manifest"), _stamp(manifest.get("end_utc"), "manifest")
    if low >= high or manifest.get("status") != "complete" or not isinstance(manifest.get("run_id"), str) or not manifest["run_id"]:
        raise ExportError("Connection history requires a complete, bound frozen export window and run ID.")
    source = manifest.get("slices")
    entries = list(source.values()) if isinstance(source, dict) else source
    if not isinstance(entries, list) or not entries or any(not isinstance(entry, dict) for entry in entries):
        raise ExportError("Connection history has no valid source-window ledger.")
    digest = file_hash(manifest_path)
    base = {"schema_version": 1, "available": False, "event_id": 2100, "customer_identity": customer_identity, "export_run_id": manifest["run_id"], "source_manifest_sha256": digest,
            "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"], "retained_event_count": 0, "sampling_weighted_rows": 0, "events": [], "source_files": [], "limitations": LIMITATIONS.copy(),
            "deduplication_applied": False, "repeated_states_preserved": True, "missing_operation_id_rows": 0, "missing_or_invalid_last_update_rows": 0, "unrecognized_raw_message_rows": 0}
    evidence_keys = {"connection_row_count", "connection_path", "connection_sha256"}
    if not evidence_keys.intersection(manifest) and not any(evidence_keys.intersection(entry) for entry in entries):
        if any(entry.get("status") not in {"complete", "split"} for entry in entries):
            raise ExportError("A legacy connection-history export has an incomplete source window.")
        cursor = low
        for entry in sorted((entry for entry in entries if entry["status"] == "complete"), key=lambda entry: _stamp(entry.get("start_utc"), "slice")):
            begin, end = _stamp(entry.get("start_utc"), "slice"), _stamp(entry.get("end_utc"), "slice")
            if begin != cursor or end <= begin or end > high:
                raise ExportError("A legacy connection-history source window has a gap or overlap.")
            cursor = end
        if cursor != high:
            raise ExportError("Legacy source windows do not cover the frozen export range.")
        base["unavailable_reason"] = "This legacy export does not contain a connection-evidence ledger. No connection events are inferred from Dynamic Data."
        return base
    manifest, leaves, verified_digest = _manifest(customer_dir, customer_identity)
    if verified_digest != digest:
        raise ExportError("The source manifest changed during connection-history verification.")
    events = []
    try:
        for entry in leaves:
            relative = entry.get("connection_path")
            if relative:
                base["source_files"].append({"path": relative, "sha256": entry["connection_sha256"], "row_count": entry["connection_row_count"], "start_utc": entry["start_utc"], "end_utc": entry["end_utc"]})
            for line, row in _verified_rows(customer_dir, entry, customer_identity, "connection"):
                if type(row.get("event_id")) is not int or row["event_id"] != 2100 or row.get("record_kind", "connection") != "connection":
                    raise ExportError("A non-Event2100 record was found in the connection evidence.")
                dimensions, message = row.get("custom_dimensions", {}), row.get("raw_message", "")
                if not isinstance(dimensions, dict) or not isinstance(message, str):
                    raise ExportError("A connection record has an invalid original envelope.")
                customer = custom_value(dimensions, "customerId") or custom_value(dimensions, "collectionId")
                device = custom_value(dimensions, "deviceId")
                if (customer and customer != customer_identity) or (device and device != row["device_id"]):
                    raise ExportError("A connection record's structured identity conflicts with its canonical envelope.")
                original_state = custom_value(dimensions, "connected")
                if original_state is not None and (str(original_state).casefold() not in {"true", "false"} or (str(original_state).casefold() == "true") != row["connected"]):
                    raise ExportError("A connection record's structured state conflicts with its canonical envelope.")
                match = _MESSAGE.fullmatch(message)
                if match and (match["identity"] != customer_identity or match["device"] != row["device_id"] or (match["state"].casefold() == "true") != row["connected"]):
                    raise ExportError("A recognized connection message conflicts with its bound device, customer or state.")
                raw_last = row.get("lastUpdate", custom_value(dimensions, "lastUpdate"))
                if raw_last is None and match:
                    raw_last = match["last"]
                last_update, last_update_utc = _last_update(raw_last)
                weight = row.get("item_count", 1)
                try:
                    valid_weight = weight is None or type(weight) in {int, float} and math.isfinite(weight) and weight >= 1
                except OverflowError:
                    valid_weight = False
                if not valid_weight:
                    raise ExportError("A connection record contains an invalid sampling weight.")
                operation = row.get("operation_id") or custom_value(dimensions, "operationId") or custom_value(dimensions, "operation_Id") or ""
                if not isinstance(operation, str) or len(operation) > 256 or any(ord(character) < 32 for character in operation):
                    operation = ""
                tuple_value = match["tuple"] if match else None
                if tuple_value is None:
                    details = custom_value(dimensions, "messages")
                    found = _SQL_TUPLE.search(details) if isinstance(details, str) else None
                    tuple_value = found[0] if found else None
                event = {"device_id": row["device_id"], "connected": row["connected"], "lastUpdate": last_update, "last_update_utc": last_update_utc,
                         "logged_at_utc": row["logged_at_utc"], "item_count": weight, "operation_id": operation, "source_path": relative, "source_line_number": line}
                if match:
                    event["raw_message"] = message
                else:
                    base["unrecognized_raw_message_rows"] += 1
                if tuple_value:
                    event["sql_result_tuple_text"] = tuple_value
                events.append(event)
                base["sampling_weighted_rows"] += weight is not None and weight > 1
                base["missing_operation_id_rows"] += not bool(operation)
                base["missing_or_invalid_last_update_rows"] += last_update_utc is None
    except OSError:
        raise ExportError("A connection source file could not be read; the existing workspace was not replaced.") from None
    if len(events) != manifest["connection_row_count"] or file_hash(manifest_path) != digest:
        raise ExportError("Connection-history totals or source-manifest binding changed during verification.")
    events.sort(key=_order)
    base.update(available=True, retained_event_count=len(events), retained_device_count=len({event["device_id"] for event in events}), events=events)
    return base


def write_connection_history(stage: Path, history: dict) -> list[str]:
    """Write sidecars only into the caller-owned stage; return fixed file names."""
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    for name in CONNECTION_HISTORY_FILES:
        target = stage/name
        if target.is_symlink() or target.resolve().parent != stage.resolve():
            raise ExportError("A connection-history output path is an alias; no sidecars were written.")
    events = history.get("events", [])
    if not isinstance(events, list) or len(events) != history.get("retained_event_count"):
        raise ExportError("Connection-history event counts do not match; no sidecars were written.")
    safe = []
    for event in events:
        if not isinstance(event, dict) or type(event.get("connected")) is not bool or not isinstance(event.get("device_id"), str) or not event["device_id"] or not isinstance(event.get("logged_at_utc"), str) or type(event.get("source_line_number")) is not int or event["source_line_number"] < 1:
            raise ExportError("Connection-history event fields have invalid types; no sidecars were written.")
        selected = {field: event[field] for field in FIELDS if field in event}
        if any(value is not None and not isinstance(value, (str, int, float, bool)) for value in selected.values()):
            raise ExportError("Connection-history event fields must be allowlisted JSON scalar values.")
        safe.append(selected)
    try:
        serialized = [json.dumps(event, ensure_ascii=False, separators=(",", ":"), allow_nan=False) for event in safe]
    except (TypeError, ValueError):
        raise ExportError("Connection-history fields are not safe JSON scalar values.") from None
    with (stage/CONNECTION_HISTORY_FILES[0]).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for event in safe:
            writer.writerow({field: "'"+value if isinstance((value := event.get(field)), str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r"))) else value for field in FIELDS})
    (stage/CONNECTION_HISTORY_FILES[1]).write_text("".join(line+"\n" for line in serialized), encoding="utf-8")
    quality_fields = {"schema_version", "available", "event_id", "customer_identity", "export_run_id", "source_manifest_sha256", "start_utc", "end_utc", "retained_event_count", "retained_device_count", "sampling_weighted_rows", "source_files", "limitations", "deduplication_applied", "repeated_states_preserved", "missing_operation_id_rows", "missing_or_invalid_last_update_rows", "unrecognized_raw_message_rows", "unavailable_reason"}
    quality = {key: value for key, value in history.items() if key in quality_fields}
    quality["files"] = [{"path": name, "sha256": file_hash(stage/name), "row_count": len(events)} for name in CONNECTION_HISTORY_FILES[:2]]
    (stage/CONNECTION_HISTORY_FILES[2]).write_text(json.dumps(quality, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return list(CONNECTION_HISTORY_FILES)
