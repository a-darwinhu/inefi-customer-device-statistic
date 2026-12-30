"""Recorded device-status history, with explicit reasons separated from correlation.

Final health states come from explicit AnalysisDeviceStatus/ResetStatus/upsert
messages. Event 2000 is measurement context only, never a final health state.
"""
from __future__ import annotations

import bisect
import csv
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc
STATES = ("GOOD", "WARNING", "ERROR", "UNKNOWN")
ENUM_STATUS = {1: "GOOD", 2: "WARNING", -1: "ERROR", 0: "UNKNOWN"}
METRIC_FIELDS = ("diskUtilization", "cpuUtilization", "memoryUtilization", "cpuTemperature", "batteryUtilization", "peripheral", "networkSent", "networkReceived", "wifiSent", "wifiRecv", "systemUpTime", "messages", "dataTs")
STATE_PATTERNS = (
    ("analysis_conclusion", re.compile(r"AnalysisDeviceStatusAsync(?:_v2)?\s*:\s*\(deviceStatus\)\s*deviceId\s*:\s*(?P<device>[^,\s]+)\s*,\s*status\s*:\s*(?P<status>GOOD|WARNING|ERROR|UNKNOWN)\b", re.I)),
    ("expiry_reset", re.compile(r"\(ResetStatus\)\s*DeviceId\s*:\s*(?P<device>[^,\s]+)\s+to\s+(?P<status>UNKNOWN)\b(?P<reason>.*)", re.I)),
    ("data_upsert", re.compile(r"Data\s*Upsert\s*:\s*\(deviceStatus\)\s*DeviceId\s*:\s*(?P<device>[^,\s]+)\s*,\s*(?:status\s*:\s*)?(?P<status>GOOD|WARNING|ERROR|UNKNOWN)\b", re.I)),
)


def _dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return result.astimezone(UTC) if result.tzinfo is not None else None


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _value(dimensions: dict, name: str) -> Any:
    normalized = {re.sub(r"^prop_+", "", str(key), flags=re.I).casefold(): value for key, value in dimensions.items()}
    return normalized.get(name.casefold())


def _numeric(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    try:
        number = float(value)
        return int(number) if math.isfinite(number) and number.is_integer() else number if math.isfinite(number) else str(value)
    except (ValueError, TypeError):
        return value


def _csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            output = {}
            for field in fields:
                value = row.get(field)
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False, allow_nan=False)
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    value = "'" + value
                output[field] = value
            writer.writerow(output)


def _unavailable(reason: str) -> dict:
    return {"available": False, "observations": [], "state_changes": [], "initial_observations": [], "latest_by_device": {},
            "summary": {"observations": 0, "state_changes": 0, "initial_observations": 0, "devices_with_status": 0},
            "quality": {"export_status": "unavailable", "warnings": [reason]}, "limitations": [reason]}


def _save(customer_dir: Path, result: dict) -> None:
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    fields = ["device_id", "logged_at_utc", "previous_status", "current_status", "change_kind", "period", "event_id", "source_kind", "operation_id", "item_count", "evidence", "source_ref", "raw_message"]
    _csv(publish / "device_status_observations.csv", result["observations"], fields)
    _csv(publish / "device_status_changes.csv", result["state_changes"], fields)
    (publish / "device_status_quality.json").write_text(json.dumps(result["quality"], ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def analyze_status_history(customer_dir: Path, customer_identity: str, start: datetime, end: datetime) -> dict:
    """Read a supplemental local export and write complete observed status ledgers."""
    customer_dir = Path(customer_dir).resolve()
    manifest_path = customer_dir / "status_manifest.json"
    start, end = _dt(start), _dt(end)
    if start is None or end is None or end <= start:
        raise ValueError("Status analysis requires timezone-aware start and end timestamps.")
    if not manifest_path.exists():
        result = _unavailable("Supplemental recorded-status logs have not been exported. Dynamic data and Event2000 measurements do not supply final health states.")
        _save(customer_dir, result)
        return result
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if manifest.get("customer_identity") != customer_identity:
        raise ValueError("Status manifest customer identity does not match the requested customer.")
    parent_path = customer_dir / "export_manifest.json"
    if parent_path.exists():
        parent = json.loads(parent_path.read_text(encoding="utf-8-sig"))
        if parent.get("customer_identity") not in (None, "", customer_identity):
            raise ValueError("Current export manifest customer identity does not match the requested customer.")
        binding_failures = []
        if parent.get("run_id") and manifest.get("parent_run_id") != parent["run_id"]:
            binding_failures.append("parent_run_id")
        if parent.get("app_insights_app_id") and manifest.get("app_insights_app_id") != parent["app_insights_app_id"]:
            binding_failures.append("app_insights_app_id")
        if binding_failures:
            result = _unavailable("Supplemental status history does not match the current export binding (" + ", ".join(binding_failures) + "). Re-export status logs for the current run and Application Insights resource; stale status observations were not reused.")
            result["quality"]["binding_mismatches"] = binding_failures
            _save(customer_dir, result)
            return result
    raw_slices = manifest.get("slices", {})
    slices = list(raw_slices.values()) if isinstance(raw_slices, dict) else raw_slices
    if not isinstance(slices, list):
        raise ValueError("Status manifest slices must be a mapping or list.")
    quality: Counter[str] = Counter()
    metrics: dict[tuple[str, str], list[dict]] = defaultdict(list)
    candidates: list[dict] = []
    windows = []
    sequence = 0
    for entry in slices:
        if entry.get("status") == "split":
            continue
        if entry.get("status") != "complete":
            quality["incomplete_slices"] += 1
            continue
        low, high = _dt(entry.get("start_utc")), _dt(entry.get("end_utc"))
        if low is None or high is None or high <= low:
            quality["invalid_slice_windows"] += 1
        else:
            windows.append((low, high))
        path = (customer_dir / str(entry.get("path", ""))).resolve()
        if not path.is_relative_to(customer_dir):
            raise ValueError("Status export path escapes the customer directory.")
        if not path.is_file():
            quality["missing_files"] += 1
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024*1024), b""):
                digest.update(chunk)
        if not entry.get("sha256"):
            quality["files_without_checksum"] += 1
        elif digest.hexdigest().casefold() != str(entry["sha256"]).casefold():
            quality["checksum_mismatches"] += 1
            continue
        count = 0
        with path.open(encoding="utf-8-sig") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                count += 1
                sequence += 1
                quality["raw_rows"] += 1
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError()
                except ValueError:
                    quality["malformed_rows"] += 1
                    continue
                if row.get("customer_identity") != customer_identity:
                    raise ValueError("A supplemental status row has missing or foreign customer identity.")
                stamp = _dt(row.get("logged_at_utc"))
                if stamp is None:
                    quality["invalid_timestamps"] += 1
                    continue
                if not start <= stamp < end:
                    quality["rows_outside_window"] += 1
                    continue
                try:
                    event_id = int(row.get("event_id"))
                except (ValueError, TypeError):
                    quality["invalid_event_ids"] += 1
                    continue
                dimensions = row.get("custom_dimensions") or {}
                if not isinstance(dimensions, dict):
                    quality["invalid_dimensions"] += 1
                    dimensions = {}
                # Normalize once per source row. Iteration order deliberately
                # retains _value's last-normalized-alias-wins behavior.
                normalized_dimensions = {re.sub(r"^prop_+", "", str(key), flags=re.I).casefold(): value for key, value in dimensions.items()}
                operation = str(row.get("operation_id") or "")
                canonical_device = str(row.get("device_id") or "").strip()
                dimension_device = str(normalized_dimensions.get("deviceid") or "").strip()
                device = canonical_device or dimension_device
                message = str(row.get("raw_message") or "")
                item_count = _numeric(row.get("item_count", 1))
                if isinstance(item_count, (int, float)) and item_count > 1:
                    quality["sampling_weighted_rows"] += 1
                ref = {"path": str(entry["path"]), "line_number": line_number, "event_id": event_id, "operation_id": operation,
                       "recorded_customer_identity": row.get("recorded_customer_identity", normalized_dimensions.get("customerid")),
                       "identity_basis": row.get("identity_basis", "canonical_customer_identity")}
                if event_id == 2000:
                    if canonical_device and dimension_device and canonical_device != dimension_device:
                        quality["rejected_device_identity_rows"] += 1
                        continue
                    if device and operation:
                        values = {}
                        for field in METRIC_FIELDS:
                            value = normalized_dimensions.get(field.casefold())
                            if value is not None:
                                values[field] = _numeric(value)
                        fingerprint = hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
                        metrics[(operation, device)].append({"time": stamp, "metrics": values, "source_ref": ref, "item_count": item_count,
                                                            "source_record_fingerprint": fingerprint})
                    else:
                        quality["metric_rows_without_join_identity"] += 1
                    quality["metric_rows"] += 1
                    continue
                if event_id not in {11001, 11006}:
                    quality["unsupported_event_rows"] += 1
                    continue
                matched = None
                for source_kind, pattern in STATE_PATTERNS:
                    match = pattern.search(message)
                    if match:
                        matched = source_kind, match
                        break
                if matched is None:
                    quality["unrecognized_status_rows"] += 1
                    continue
                source_kind, match = matched
                explicit_device = match.group("device").strip()
                if not explicit_device.endswith("-" + customer_identity):
                    quality["foreign_device_message_rows"] += 1
                    continue
                if any(value and value != explicit_device for value in (canonical_device, dimension_device)):
                    quality["rejected_device_identity_rows"] += 1
                    continue
                device = explicit_device
                reason = ""
                if source_kind == "expiry_reset":
                    reason = (match.groupdict().get("reason") or "").strip(" ,")
                else:
                    reason_match = re.search(r"\b(?:reason|cause)\s*[:=]\s*(.+)", message[match.end():], re.I)
                    if reason_match:
                        reason = reason_match.group(1).strip()
                candidates.append({"device_id": device, "logged_at_utc": _iso(stamp), "current_status": match.group("status").upper(),
                    "event_id": event_id, "source_kind": source_kind, "source_ref": ref, "operation_id": operation,
                    "operation_parent_id": str(row.get("operation_parent_id") or ""), "item_count": item_count,
                    "raw_message": message, "explicit_reason": reason, "_time": stamp, "_sequence": sequence})
        if type(entry.get("row_count")) is not int or count != entry["row_count"]:
            quality["row_count_mismatches"] += 1
    cursor = start
    for low, high in sorted(windows):
        if low > cursor:
            quality["coverage_gaps"] += 1
        elif low < cursor:
            quality["coverage_overlaps"] += 1
        if low < start or high > end:
            quality["windows_outside_requested_range"] += 1
        cursor = max(cursor, high)
    if cursor < end:
        quality["coverage_gaps"] += 1
    if _dt(manifest.get("start_utc")) != start or _dt(manifest.get("end_utc")) != end:
        quality["manifest_window_mismatch"] += 1
    metric_times = {}
    for key, values in metrics.items():
        values.sort(key=lambda value: value["time"])
        metric_times[key] = [value["time"] for value in values]
    observations, changes, initials, latest = [], [], [], {}
    report_start = max(start, end-timedelta(days=7))
    for row in sorted(candidates, key=lambda row: (row["_time"], row["_sequence"])):
        stamp = row.pop("_time")
        row.pop("_sequence")
        previous = latest.get(row["device_id"])
        row["previous_status"] = previous["current_status"] if previous else None
        row["change_kind"] = "initial_observation" if previous is None else "state_change" if previous["current_status"] != row["current_status"] else "repeated_observation"
        row["period"] = "report_week" if stamp >= report_start else "baseline"
        key = row["operation_id"], row["device_id"]
        correlated = None
        if row["operation_id"] and key in metrics:
            index = bisect.bisect_right(metric_times[key], stamp) - 1
            if index >= 0 and stamp - metric_times[key][index] <= timedelta(seconds=120):
                correlated = metrics[key][index]
        explicit_reason = row.pop("explicit_reason")
        if explicit_reason:
            explanation = ("The log records an intended reset to UNKNOWN with expiry reason: " + explicit_reason + ". Database persistence is not verified." if row["source_kind"] == "expiry_reset" else "Explicit reason recorded in the status log: " + explicit_reason)
            basis = "explicit_log_reason"
        elif correlated:
            explanation = "Measurements from the same operation and device were logged no more than 120 seconds before this status. They are correlated evidence, not the recorded cause; historical enabled criteria, thresholds and consecutive-occurrence state are unavailable."
            basis = "correlated_metrics_only"
        else:
            explanation = "The final recorded state is available, but its cause was not recorded in these exported logs. No current thresholds or missing-telemetry inference were applied."
            basis = "not_recorded"
        evidence = {"cause_basis": basis, "explanation": explanation, "explicit_reason": explicit_reason or None,
                    "metrics": correlated["metrics"] if correlated else {},
                    "correlated_metric_timestamp_utc": _iso(correlated["time"]) if correlated else None,
                    "correlated_metric_source_ref": correlated["source_ref"] if correlated else None}
        if correlated and "peripheral" in correlated["metrics"]:
            code = correlated["metrics"]["peripheral"]
            evidence["peripheral_code_context"] = {"raw_value": code, "possible_enum_status": ENUM_STATUS.get(code) if isinstance(code, (int, float)) else None,
                "ambiguous_default": code == -1, "note": "Criteria.STATUS defines GOOD=1, WARNING=2, ERROR=-1, UNKNOWN=0. The metric's -1 is also its initial/uncomputed default; -999 is Common.VALUE_UNKNOWN. This does not identify an enabled failing criterion or establish causation."}
        row["evidence"] = evidence
        if previous and previous["logged_at_utc"] == row["logged_at_utc"] and previous["current_status"] != row["current_status"]:
            quality["different_states_at_same_timestamp"] += 1
        observations.append(row)
        latest[row["device_id"]] = row
        quality["cause_basis_" + basis] += 1
        if row["change_kind"] == "initial_observation":
            initials.append(row)
        elif row["change_kind"] == "state_change":
            changes.append(row)
    warnings = ["States are recorded conclusions or reset/upsert messages, not independent verification that MongoDB persisted the state.",
                "Sampling, retention and missing log events can omit intermediate transitions. A change compares consecutive retained states; the first retained state is an initial observation, never a fabricated UNKNOWN-to-state transition.",
                "Event2000 contains measurements, not final GOOD/WARNING/ERROR/UNKNOWN state. Metric matches require the same operation and device and a timestamp 0–120 seconds before the status log; correlation does not establish cause.",
                "Historical enabled criteria, thresholds, previous criteria values and consecutive-occurrence counters are not available. Current criteria are not replayed to invent historical causes."]
    partial_keys = ("incomplete_slices", "invalid_slice_windows", "missing_files", "files_without_checksum", "checksum_mismatches", "malformed_rows", "invalid_timestamps", "invalid_event_ids", "unrecognized_status_rows", "rejected_device_identity_rows", "foreign_device_message_rows", "row_count_mismatches", "coverage_gaps", "coverage_overlaps", "windows_outside_requested_range", "manifest_window_mismatch")
    complete = manifest.get("status") in {"complete", "completed"} and not any(quality[key] for key in partial_keys)
    if quality["sampling_weighted_rows"]:
        warnings.append("Sampling is visible in weighted supplemental rows; exact counts of all real-world transitions are not recoverable.")
    if quality["different_states_at_same_timestamp"]:
        warnings.append("Some different retained states share a timestamp; their order follows source-row order and must not be treated as exact physical transition ordering.")
    if quality["rejected_device_identity_rows"] or quality["foreign_device_message_rows"]:
        warnings.append("Rows with a foreign explicit device target or disagreeing canonical/dimension device identity were rejected; partial status coverage must not be treated as a complete ledger.")
    quality_result = {**dict(quality), "export_status": "complete" if complete else "partial", "sampling_detected": quality["sampling_weighted_rows"] > 0, "warnings": warnings}
    result = {"available": True, "start_utc": _iso(start), "end_utc": _iso(end), "report_start_utc": _iso(report_start),
              "observations": observations, "state_changes": changes, "initial_observations": initials, "latest_by_device": latest,
              "summary": {"observations": len(observations), "state_changes": len(changes), "initial_observations": len(initials), "devices_with_status": len(latest),
                          "repeated_observations": len(observations)-len(changes)-len(initials), "report_week_state_changes": sum(row["period"] == "report_week" for row in changes),
                          "latest_status_counts": dict(Counter(row["current_status"] for row in latest.values())),
                          "explicit_reason_changes": sum(row["evidence"]["cause_basis"] == "explicit_log_reason" for row in changes),
                          "correlated_metrics_changes": sum(row["evidence"]["cause_basis"] == "correlated_metrics_only" for row in changes),
                          "cause_not_recorded_changes": sum(row["evidence"]["cause_basis"] == "not_recorded" for row in changes)},
              "quality": quality_result, "limitations": warnings}
    from .criteria_evidence import enrich_status_evidence
    result = enrich_status_evidence(customer_dir, result, customer_identity, start, end)
    from .consecutive_replay import replay_consecutive_history
    result = replay_consecutive_history(customer_dir, result, customer_identity, start, end,
        metric_events=({**frame, "operation_id": operation, "device_id": device}
                       for (operation, device), frames in metrics.items() for frame in frames))
    _save(customer_dir, result)
    return result
