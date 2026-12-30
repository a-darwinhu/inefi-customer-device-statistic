"""V1.5 receipt-clock connectivity evidence, derived offline from verified leaves.

Qualification is not a physical-liveness test. The UI state machine may use an
eligible dynamic observation as connected evidence at Function logged UTC; device
msgTimestamp is only a freshness/clock-quality check, never the timeline clock.
"""
from __future__ import annotations

import bisect
import csv
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .connection_history import build_connection_history
from .exporter import ExportError, custom_value, file_hash
from .pm_export import _manifest, _stamp, _verified_rows

CONNECTIVITY_EVIDENCE_FILES = ("connectivity_evidence_v1_5.json", "connectivity_evidence_v1_5_quality.json", "connectivity_dynamic_evidence_v1_5.csv")
COLUMNS = ("device_index", "logged_at_utc", "device_timestamp_utc", "age_seconds", "eligible", "source_file_index", "source_line_number", "flags")
FLAG_DEFINITIONS = {
    1: "missing_or_invalid_device_clock", 2: "older_than_freshness_limit", 4: "beyond_future_clock_tolerance",
    8: "device_clock_precedes_nearest_prior_false", 16: "sampling_weighted_observation",
    32: "canonical_and_message_clock_conflict", 64: "coincident_false_evidence",
    128: "unverified_payload_reconstruction",
}
LIMITATIONS = [
    "V1.5 is a separate inferred backend-observed connectivity model, not exact Table deviceList write history or proof of physical network availability/downtime.",
    "Function/Application Insights logged UTC is the receipt/processing timeline clock, not ingestion_time() and not the device clock. msgTimestamp is used only for quality: eligible when logged minus device time is between -60 and 300 seconds inclusive under the default policy.",
    "An eligible fresh observation may close a candidate disconnection at its Function logged time even if its device timestamp precedes the False log. That ordering is explicitly flagged; buffered delivery, processing delays and clock offsets remain possible.",
    "Late, missing, zero, unparsable, conflicting or excessively future device clocks do not qualify dynamic recovery. Numeric msgTimestamp uses declared Unix seconds only; milliseconds are never guessed.",
    "Explicitly unverified or unknown payload reconstruction methods cannot qualify dynamic recovery; original payloads remain unchanged in the source export.",
    "All retained dynamic observations, copies and sampling weights are preserved as evidence. Sampling/retention can omit additional states. Neither log silence nor SQL previous-state hints creates an inferred False event.",
    "The consumer must preserve the first opening False across repeats, close only on True or eligible dynamic evidence, and treat exact-log mixed positive/False evidence as ambiguous rather than inventing event order or zero-duration physical outages.",
]


def _epoch(text: str) -> Decimal:
    stamp = _stamp(text, "connectivity evidence")
    fraction = re.search(r"[T ]\d\d:\d\d:\d\d\.([0-9]+)", text)
    return Decimal(int(stamp.replace(microsecond=0).timestamp()))+(Decimal("0."+fraction[1]) if fraction else Decimal(0))


def _unix_clock(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        seconds = Decimal(str(value))
        if not seconds.is_finite() or seconds <= 0:
            return None
        stamp = datetime.fromtimestamp(float(seconds), timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError, InvalidOperation):
        return None
    return seconds, stamp.isoformat().replace("+00:00", "Z")


def _clock(row: dict, payload: dict):
    canonical = row.get("device_timestamp_utc")
    canonical_clock = None
    if canonical is not None:
        if not isinstance(canonical, str):
            return None, None, 1
        try:
            value = _epoch(canonical)
            if value > 0:
                canonical_clock = value, canonical
        except ExportError:
            pass
    raw = custom_value(payload, "msgTimestamp")
    if raw is not None:
        parsed = _unix_clock(raw)
        if parsed is None:
            return None, None, 1
        seconds, text = parsed
        conflict = canonical is not None and (canonical_clock is None or abs(canonical_clock[0]-seconds) > Decimal("0.000001"))
        return seconds, canonical_clock[1] if canonical_clock and not conflict else text, 32 if conflict else 0
    if canonical_clock is not None:
        # The canonical export's declared device timestamp is the normalized
        # message timestamp retained by older exporters; it is not a log fallback.
        return canonical_clock[0], canonical_clock[1], 0
    return None, None, 1


def build_connectivity_evidence(customer_dir: Path, customer_identity: str, *, connection_history: dict | None = None, freshness_seconds: float = 300, future_tolerance_seconds: float = 60) -> dict:
    for name, value in (("freshness_seconds", freshness_seconds), ("future_tolerance_seconds", future_tolerance_seconds)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ExportError(f"Invalid connectivity-evidence policy: {name}.")
    customer_dir = Path(customer_dir).resolve()
    history = connection_history if connection_history is not None else build_connection_history(customer_dir, customer_identity)
    if not isinstance(history, dict):
        raise ExportError("Combined connectivity evidence requires a verified connection-history object.")
    if connection_history is not None and not history.get("available"):
        # Do not accept a caller-supplied stale/foreign unavailable object as a
        # shortcut around current manifest validation. This is cheap for legacy
        # exports and also rejects a current schema incorrectly marked absent.
        current = build_connection_history(customer_dir, customer_identity)
        fields = ("customer_identity", "export_run_id", "source_manifest_sha256", "start_utc", "end_utc", "available")
        if current.get("available") or any(history.get(key) != current.get(key) for key in fields):
            raise ExportError("Unavailable connectivity evidence does not match the current frozen export.")
        history = current
    result = {"schema_version": 1, "model_version": "1.5", "available": False, "customer_identity": customer_identity,
              "export_run_id": history.get("export_run_id"), "source_manifest_sha256": history.get("source_manifest_sha256"), "start_utc": history.get("start_utc"), "end_utc": history.get("end_utc"),
              "policy": {"freshness_seconds": freshness_seconds, "future_tolerance_seconds": future_tolerance_seconds, "timeline_clock": "Function logged UTC", "device_clock_role": "freshness and ordering diagnostics only", "bounds_inclusive": True},
              "columns": list(COLUMNS), "device_ids": [], "source_files": [], "observations": [], "flag_definitions": FLAG_DEFINITIONS.copy(), "summary": {}, "limitations": LIMITATIONS.copy()}
    if not history.get("available"):
        result["unavailable_reason"] = "The current export has no verified connection-evidence schema; V1.5 combined evidence is unavailable."
        return result
    manifest, leaves, digest = _manifest(customer_dir, customer_identity)
    if (history.get("customer_identity") != customer_identity or history.get("export_run_id") != manifest["run_id"] or history.get("source_manifest_sha256") != digest
            or history.get("start_utc") != manifest["start_utc"] or history.get("end_utc") != manifest["end_utc"] or history.get("retained_event_count") != manifest["connection_row_count"]
            or not isinstance(history.get("events"), list) or len(history["events"]) != manifest["connection_row_count"]):
        raise ExportError("Combined connectivity evidence does not match the verified connection history/customer/run/window.")
    false_times = defaultdict(list)
    for event in history["events"]:
        if type(event.get("connected")) is not bool or not isinstance(event.get("device_id"), str):
            raise ExportError("The supplied connection history contains an invalid event.")
        if not event["connected"]:
            false_times[event["device_id"]].append(_epoch(event["logged_at_utc"]))
    for times in false_times.values():
        times.sort()
    maximum, future = Decimal(str(freshness_seconds)), Decimal(str(future_tolerance_seconds))
    observations, devices, counters = [], {}, Counter()
    try:
        for source_index, entry in enumerate(leaves):
            result["source_files"].append({"path": entry["path"], "sha256": entry["sha256"], "row_count": entry["row_count"], "start_utc": entry["start_utc"], "end_utc": entry["end_utc"]})
            for line, row in _verified_rows(customer_dir, entry, customer_identity, "dynamic"):
                if type(row.get("event_id", 11005)) is not int or row.get("event_id", 11005) != 11005:
                    raise ExportError("A non-dynamic event was referenced as connectivity Dynamic Data.")
                device, payload, dimensions = row["device_id"], row["dynamic_data"], row.get("custom_dimensions", {})
                declared_customer = custom_value(payload, "customer")
                declared_device = custom_value(payload, "deviceId")
                trace_customers = (custom_value(dimensions, "customerId"), custom_value(dimensions, "collectionId"))
                trace_device = custom_value(dimensions, "deviceId")
                if ((declared_customer is not None and declared_customer != customer_identity) or (declared_device is not None and declared_device != device)
                        or any(value is not None and value != "" and value != customer_identity for value in trace_customers)
                        or (trace_device and trace_device != device)):
                    raise ExportError("Dynamic connectivity evidence contains conflicting source customer/device identities.")
                logged = _epoch(row["logged_at_utc"])
                clock, device_text, flags = _clock(row, payload)
                integrity = row.get("payload_integrity")
                if integrity is not None and (not isinstance(integrity, str) or integrity not in {"structured_chunks", "message_json"}):
                    flags |= 128
                age = logged-clock if clock is not None else None
                if age is not None:
                    if age > maximum:
                        flags |= 2
                    if age < -future:
                        flags |= 4
                weight = row.get("item_count", 1)
                try:
                    valid_weight = weight is None or type(weight) in {int, float} and math.isfinite(weight) and weight >= 1
                except OverflowError:
                    valid_weight = False
                if not valid_weight:
                    raise ExportError("Dynamic connectivity evidence contains an invalid sampling weight.")
                if weight is not None and weight > 1:
                    flags |= 16
                previous_false = false_times.get(device, [])
                previous_index = bisect.bisect_right(previous_false, logged)-1
                if previous_index >= 0:
                    false_time = previous_false[previous_index]
                    if clock is not None and clock < false_time:
                        flags |= 8
                    if logged == false_time:
                        flags |= 64
                eligible = flags & (1 | 2 | 4 | 32 | 128) == 0
                device_index = devices.setdefault(device, len(devices))
                observations.append([device_index, row["logged_at_utc"], device_text, float(age) if age is not None else None, eligible, source_index, line, flags])
                counters["retained_dynamic_observations"] += 1
                counters["eligible_dynamic_observations" if eligible else "excluded_dynamic_observations"] += 1
                for bit, name in FLAG_DEFINITIONS.items():
                    if flags & bit:
                        counters[name] += 1
                if eligible and flags & 8:
                    counters["eligible_ordering_diagnostic_observations"] += 1
                if eligible and flags & 64:
                    counters["eligible_exact_false_log_ties"] += 1
    except OSError:
        raise ExportError("A dynamic source file could not be read while deriving V1.5 connectivity evidence.") from None
    if len(observations) != manifest["row_count"] or file_hash(customer_dir/"export_manifest.json") != digest:
        raise ExportError("Dynamic evidence totals or manifest binding changed during V1.5 verification.")
    # Chronological ordering retains the seventh Azure fraction digit and stable
    # source-location tie breaks. Mixed ties remain flagged, never resolved here.
    observations.sort(key=lambda row: (_epoch(row[1]), row[0], row[5], row[6]))
    summary = {name: counters[name] for name in ("retained_dynamic_observations", "eligible_dynamic_observations", "excluded_dynamic_observations", *FLAG_DEFINITIONS.values(), "eligible_ordering_diagnostic_observations", "eligible_exact_false_log_ties")}
    summary.update(source_connection_events=manifest["connection_row_count"], devices_with_dynamic_observations=len(devices))
    summary["sampling_weighted_rows"] = counters["sampling_weighted_observation"]
    result.update(available=True, export_run_id=manifest["run_id"], source_manifest_sha256=digest, device_ids=list(devices), observations=observations, summary=summary)
    return result


def write_connectivity_evidence(stage: Path, evidence: dict) -> list[str]:
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    for name in CONNECTIVITY_EVIDENCE_FILES:
        target = stage/name
        if target.is_symlink() or target.resolve().parent != stage.resolve():
            raise ExportError("A V1.5 connectivity output path is an alias; no evidence files were written.")
    rows = evidence.get("observations", [])
    if not isinstance(rows, list) or evidence.get("available") and len(rows) != evidence.get("summary", {}).get("retained_dynamic_observations"):
        raise ExportError("V1.5 connectivity evidence count is invalid.")
    try:
        serialized = json.dumps(evidence, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError):
        raise ExportError("V1.5 connectivity evidence cannot be represented as safe JSON.") from None
    (stage/CONNECTIVITY_EVIDENCE_FILES[0]).write_text(serialized+"\n", encoding="utf-8")
    csv_fields = ("device_id", "logged_at_utc", "device_timestamp_utc", "age_seconds", "eligible", "flags", "flag_names", "source_path", "source_line_number")
    with (stage/CONNECTIVITY_EVIDENCE_FILES[2]).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=csv_fields)
        writer.writeheader()
        for row in rows:
            device, logged, device_time, age, eligible, source, line, flags = row
            values = (evidence["device_ids"][device], logged, device_time, age, eligible, flags, ";".join(name for bit, name in FLAG_DEFINITIONS.items() if flags & bit), evidence["source_files"][source]["path"], line)
            writer.writerow({field: "'"+value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value for field, value in zip(csv_fields, values)})
    quality = {key: value for key, value in evidence.items() if key != "observations"}
    quality["files"] = [{"path": name, "sha256": file_hash(stage/name), "row_count": len(rows)} for name in (CONNECTIVITY_EVIDENCE_FILES[0], CONNECTIVITY_EVIDENCE_FILES[2])]
    (stage/CONNECTIVITY_EVIDENCE_FILES[1]).write_text(json.dumps(quality, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return list(CONNECTIVITY_EVIDENCE_FILES)
