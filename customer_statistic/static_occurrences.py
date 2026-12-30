"""All retained Static Data occurrences for the separate V1.5.1 timeline.

This reads the frozen supplement directly. It never calls latest-inventory
generation and never treats a Static Data occurrence as connectivity evidence.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

from .connectivity_evidence import _epoch
from .exporter import ExportError, file_hash, safe_path
from .pm_export import _read_object


STATIC_OCCURRENCE_FILES = (
    "static_occurrences_v1_5_1.json",
    "static_occurrences_v1_5_1_quality.json",
    "static_data_occurrences_v1_5_1.csv",
)
COLUMNS = ("device_index", "logged_at_utc", "device_timestamp_utc", "item_count", "source_file_index", "source_line_number", "flags")
FLAG_DEFINITIONS = {1: "sampling_weighted_observation", 2: "missing_or_invalid_device_clock", 4: "unverified_payload_reconstruction"}
LIMITATIONS = [
    "These are all retained DataType 0 occurrences in the bound static supplement, including repeated or duplicate rows. They are not latest-only inventory snapshots or a complete transmission history.",
    "Function/Application Insights logged UTC positions each occurrence on the timeline. Device timestamps are retained for reference only; Static Data never establishes or closes a connectivity state in V1.5.1.",
    "Sampling weights identify retained weighted observations; they do not identify omitted timestamps or justify multiplying occurrence counts. item_count=1 does not prove complete capture.",
    "Missing or invalid device clocks and explicitly unverified payload reconstruction are flagged while the retained static log occurrence remains visible. No device-clock fallback is fabricated.",
]


def _count(value, name):
    if type(value) is not int or value < 0:
        raise ExportError(f"Invalid static occurrence count: {name}.")
    return value


def _identities(row: dict, identity: str, device: str) -> None:
    payload, dimensions = row.get("static_data"), row.get("custom_dimensions", {})
    if not isinstance(payload, dict) or not isinstance(dimensions, dict) or not isinstance(row.get("raw_message", ""), str):
        raise ExportError("A static occurrence has an invalid source envelope or unparsed payload.")
    for key, value in payload.items():
        key = str(key).casefold()
        if key == "customer" and value not in (None, "", identity):
            raise ExportError("A static payload has conflicting customer identity.")
        if key == "deviceid" and value not in (None, "", device):
            raise ExportError("A static payload has conflicting device identity.")
        if key == "datatype":
            try:
                valid = not isinstance(value, bool) and float(value) == 0
            except (ValueError, TypeError, OverflowError):
                valid = False
            if not valid:
                raise ExportError("A static payload declares a non-static data type.")
    for key, value in dimensions.items():
        key = re.sub(r"^prop_+", "", str(key), flags=re.I).casefold()
        expected = identity if key in {"customerid", "collectionid"} else device if key == "deviceid" else None
        if expected is not None and value not in (None, "", expected):
            raise ExportError("A static trace has conflicting structured customer/device identity.")


def _observation(row, identity, low, high):
    if not isinstance(row, dict) or row.get("customer_identity") != identity:
        raise ExportError("A static occurrence belongs to a missing or foreign customer.")
    device = row.get("device_id")
    if not isinstance(device, str) or not device.endswith("-"+identity) or device == "-"+identity:
        raise ExportError("A static occurrence has a missing or foreign device identity.")
    if (type(row.get("data_type")) is not int or row["data_type"] != 0
            or type(row.get("event_id", 11005)) is not int or row.get("event_id", 11005) != 11005
            or row.get("record_kind", "static") != "static"):
        raise ExportError("A non-static source row was referenced as a Static Data occurrence.")
    logged = _epoch(row.get("logged_at_utc"))
    if not low <= logged < high:
        raise ExportError("A static occurrence lies outside its frozen source window.")
    _identities(row, identity, device)
    weight = row.get("item_count", 1)
    try:
        valid_weight = weight is None or type(weight) in {int, float} and math.isfinite(weight) and weight >= 1
    except OverflowError:
        valid_weight = False
    if not valid_weight:
        raise ExportError("A static occurrence has an invalid sampling weight.")
    flags = 1 if weight is not None and weight > 1 else 0
    device_time = row.get("device_timestamp_utc")
    try:
        if _epoch(device_time) <= 0:
            flags |= 2
    except ExportError:
        device_time = None
        flags |= 2
    integrity = row.get("payload_integrity")
    if integrity is not None and (not isinstance(integrity, str) or integrity not in {"structured_chunks", "message_json"}):
        flags |= 4
    return device, row["logged_at_utc"], device_time, weight, flags


def build_static_occurrences(customer_dir: Path, customer_identity: str, *, expected_parent_manifest_sha256: str | None = None) -> dict:
    """Verify the frozen supplement and return every retained static occurrence."""
    customer_dir = Path(customer_dir).resolve()
    binding = _read_object(safe_path(customer_dir, "customer.json"))
    parent_path = safe_path(customer_dir, "export_manifest.json")
    parent = _read_object(parent_path)
    digest = file_hash(parent_path)
    if (binding.get("customer_identity") != customer_identity or parent.get("customer_identity") != customer_identity
            or parent.get("status") != "complete" or not isinstance(parent.get("run_id"), str) or not parent["run_id"]):
        raise ExportError("Static occurrences require a complete current customer-bound export.")
    if expected_parent_manifest_sha256 is not None and (not isinstance(expected_parent_manifest_sha256, str) or expected_parent_manifest_sha256.casefold() != digest):
        raise ExportError("Static occurrences do not match the expected parent manifest checksum.")
    low, high = _epoch(parent.get("start_utc")), _epoch(parent.get("end_utc"))
    if low >= high:
        raise ExportError("Static occurrences require a valid frozen export window.")
    result = {"schema_version": 1, "model_version": "1.5.1", "available": False, "event_id": 11005, "data_type": 0,
              "customer_identity": customer_identity, "parent_run_id": parent["run_id"], "export_run_id": None,
              "app_insights_app_id": parent.get("app_insights_app_id"), "source_manifest_sha256": digest, "static_manifest_sha256": None,
              "start_utc": parent["start_utc"], "end_utc": parent["end_utc"], "device_ids": [], "source_files": [], "columns": list(COLUMNS),
              "observations": [], "summary": {"retained_static_observations": 0, "devices_with_static_observations": 0, "sampling_weighted_rows": 0},
              "flag_definitions": FLAG_DEFINITIONS.copy(), "limitations": LIMITATIONS.copy()}
    path = safe_path(customer_dir, "static_manifest.json")
    if not path.exists():
        result["unavailable_reason"] = "No frozen Static Data supplement is available; latest inventory is not substituted for occurrence history."
        return result
    manifest = _read_object(path)
    static_digest = file_hash(path)
    if (manifest.get("customer_identity") != customer_identity or manifest.get("parent_run_id") != parent["run_id"]
            or not isinstance(parent.get("app_insights_app_id"), str) or not parent["app_insights_app_id"]
            or manifest.get("app_insights_app_id") != parent["app_insights_app_id"]
            or _epoch(manifest.get("start_utc")) != low or _epoch(manifest.get("end_utc")) != high):
        raise ExportError("Static occurrence supplement does not match the current customer/run/resource/window.")
    if manifest.get("status") != "complete" or not isinstance(manifest.get("run_id"), str) or not manifest["run_id"]:
        raise ExportError("Static occurrences require a complete frozen static export with a run ID.")
    source = manifest.get("slices")
    entries = list(source.values()) if isinstance(source, dict) else source
    if not isinstance(entries, list) or not entries or any(not isinstance(entry, dict) or entry.get("status") not in {"complete", "split"} for entry in entries):
        raise ExportError("Static occurrences have an incomplete or invalid source-window ledger.")
    leaves = sorted((entry for entry in entries if entry["status"] == "complete"), key=lambda entry: (_epoch(entry.get("start_utc")), _epoch(entry.get("end_utc"))))
    cursor, total, paths = low, 0, set()
    for entry in leaves:
        begin, finish = _epoch(entry.get("start_utc")), _epoch(entry.get("end_utc"))
        if begin != cursor or finish <= begin or finish > high:
            raise ExportError("Static source windows have a gap, overlap, or out-of-range boundary.")
        cursor = finish
        count = _count(entry.get("row_count"), "source window")
        if _count(entry.get("source_record_count"), "source record count") != count:
            raise ExportError("Static source counts do not reconcile.")
        total += count
        relative, expected_hash = entry.get("path"), entry.get("sha256")
        if not isinstance(relative, str) or not relative or not isinstance(expected_hash, str) or re.fullmatch(r"[a-fA-F0-9]{64}", expected_hash) is None:
            raise ExportError("A static source path or checksum is missing or invalid.")
        resolved = safe_path(customer_dir, relative)
        if resolved in paths or not resolved.is_file():
            raise ExportError("A static source file is missing or referenced more than once.")
        paths.add(resolved)
    if cursor != high or _count(manifest.get("row_count"), "manifest rows") != total or _count(manifest.get("source_record_count"), "manifest source rows") != total:
        raise ExportError("Static source coverage/counts do not reconcile with the frozen manifest.")
    if "static_row_count" in manifest and _count(manifest["static_row_count"], "static rows") != total:
        raise ExportError("The static row total differs from the saved occurrence count.")
    observations, devices, counters = [], {}, Counter()
    try:
        for source_index, entry in enumerate(leaves):
            result["source_files"].append({key: entry[key] for key in ("path", "sha256", "row_count", "start_utc", "end_utc")})
            begin, finish = _epoch(entry["start_utc"]), _epoch(entry["end_utc"])
            source_hash, count = hashlib.sha256(), 0
            with safe_path(customer_dir, entry["path"]).open("rb") as handle:
                for line, raw in enumerate(handle, 1):
                    source_hash.update(raw)
                    try:
                        row = json.loads(raw.decode("utf-8-sig" if line == 1 else "utf-8"))
                    except (ValueError, UnicodeError):
                        raise ExportError("A static source JSONL occurrence is malformed or blank.") from None
                    device, logged, device_time, weight, flags = _observation(row, customer_identity, begin, finish)
                    index = devices.setdefault(device, len(devices))
                    observations.append([index, logged, device_time, weight, source_index, line, flags])
                    counters["retained_static_observations"] += 1
                    for bit, name in FLAG_DEFINITIONS.items():
                        counters[name] += bool(flags & bit)
                    count += 1
            if source_hash.hexdigest().casefold() != entry["sha256"].casefold() or count != entry["row_count"]:
                raise ExportError("A static source checksum/count differs from the frozen occurrence manifest.")
    except OSError:
        raise ExportError("A frozen static source file could not be read.") from None
    if len(observations) != total or file_hash(parent_path) != digest or file_hash(path) != static_digest:
        raise ExportError("Static occurrence binding changed during verification.")
    observations.sort(key=lambda row: (_epoch(row[1]), row[0], row[4], row[5]))
    summary = {key: counters[key] for key in ("retained_static_observations", *FLAG_DEFINITIONS.values())}
    summary.update(devices_with_static_observations=len(devices), sampling_weighted_rows=counters["sampling_weighted_observation"])
    result.update(available=True, export_run_id=manifest["run_id"], static_manifest_sha256=static_digest,
                  observations=observations, device_ids=list(devices), summary=summary)
    return result


def write_static_occurrences(stage: Path, data: dict) -> list[str]:
    """Write portable occurrence-only artifacts into the caller-owned stage."""
    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    for name in STATIC_OCCURRENCE_FILES:
        target = stage/name
        if target.is_symlink() or target.resolve().parent != stage.resolve():
            raise ExportError("A static occurrence output path is an alias.")
    rows = data.get("observations", [])
    if not isinstance(rows, list) or len(rows) != data.get("summary", {}).get("retained_static_observations"):
        raise ExportError("Static occurrence output count is invalid.")
    try:
        serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError):
        raise ExportError("Static occurrences cannot be represented as safe JSON.") from None
    (stage/STATIC_OCCURRENCE_FILES[0]).write_text(serialized+"\n", encoding="utf-8")
    fields = ("device_id", "logged_at_utc", "device_timestamp_utc", "item_count", "flags", "flag_names", "source_path", "source_line_number")
    with (stage/STATIC_OCCURRENCE_FILES[2]).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            device, logged, device_time, weight, source, line, flags = row
            values = (data["device_ids"][device], logged, device_time, weight, flags, ";".join(name for bit, name in FLAG_DEFINITIONS.items() if flags & bit), data["source_files"][source]["path"], line)
            writer.writerow({field: "'"+value if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r"))) else value for field, value in zip(fields, values)})
    quality = {key: value for key, value in data.items() if key != "observations"}
    quality["files"] = [{"path": name, "sha256": file_hash(stage/name), "row_count": len(rows)} for name in (STATIC_OCCURRENCE_FILES[0], STATIC_OCCURRENCE_FILES[2])]
    (stage/STATIC_OCCURRENCE_FILES[1]).write_text(json.dumps(quality, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return list(STATIC_OCCURRENCE_FILES)
