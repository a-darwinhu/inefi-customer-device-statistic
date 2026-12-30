"""Latest retained static snapshots and generated, explicitly sourced inventory.

Static agent payloads identify machine/product names, not Portal groups or
enrollment dates. OS install dates and first-seen telemetry are never enrollment.
"""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .status_history import _csv, _dt, _iso

FIELDS = ("label", "model", "manufacturer", "group_name", "enrolled_at_utc")
SOURCE_ALIASES = {"label": ("machineName", "deviceName"), "model": ("productName",), "manufacturer": ("manufacturer",)}


def _get(payload: dict, aliases: tuple[str, ...]) -> tuple[str, str]:
    for alias in aliases:
        for key, value in payload.items():
            if str(key).casefold() == alias.casefold() and isinstance(value, str) and value.strip():
                return value.strip(), str(key)
    return "", ""


def _catalog(value: Any, path: str, found: dict[str, set[str]]) -> None:
    kind = "null" if value is None else "boolean" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else "object" if isinstance(value, dict) else "array" if isinstance(value, list) else "string"
    found.setdefault(path or "$", set()).add(kind)
    if isinstance(value, dict):
        for key, child in value.items():
            _catalog(child, f"{path}.{key}" if path else str(key), found)
    elif isinstance(value, list):
        for child in value:
            _catalog(child, path+"[]", found)


def _manual(customer_dir: Path) -> dict[str, dict]:
    path = customer_dir / "metadata" / "devices.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["device_id"]: row for row in csv.DictReader(handle) if row.get("device_id")}


def _source(kind: str, source: str | None, field_path: str | None, stamp: str | None = None, line: int | None = None) -> dict:
    return {"kind": kind, "source": source, "field_path": field_path, "observed_at_utc": stamp, "line_number": line}


def _finish(customer_dir: Path, manual: dict[str, dict], snapshots: dict[str, dict], start: datetime, end: datetime, records: int, catalog: list[dict], quality: dict, available: bool, binding: dict) -> dict:
    devices = []
    for device_id in sorted(set(manual) | set(snapshots)):
        snapshot = snapshots.get(device_id)
        row = {"device_id": device_id, **{field: "" for field in FIELDS}, "metadata_source": {field: _source("unknown", None, None) for field in FIELDS}}
        if snapshot:
            for field, aliases in SOURCE_ALIASES.items():
                value, field_path = _get(snapshot["payload"], aliases)
                if value:
                    row[field] = value
                    row["metadata_source"][field] = _source("static_snapshot", snapshot["path"], field_path, _iso(snapshot["time"]), snapshot["line"])
        for field in FIELDS:
            value = manual.get(device_id, {}).get(field)
            if value is not None and str(value).strip():
                row[field] = str(value).strip()
                row["metadata_source"][field] = _source("manual_csv", "metadata/devices.csv", field)
        row["static_observed_at_utc"] = _iso(snapshot["time"]) if snapshot else None
        row["device_name"] = row["label"]
        row["static_age_days_at_window_end"] = round((end-snapshot["time"]).total_seconds()/86400, 3) if snapshot else None
        row["static_age_hours_at_window_end"] = round((end-snapshot["time"]).total_seconds()/3600, 3) if snapshot else None
        row["expected_static_interval_minutes"] = 60
        row["static_snapshot_older_than_expected_interval"] = (end-snapshot["time"]).total_seconds() > 3600 if snapshot else None
        row["static_observation_period"] = "report_week" if snapshot and snapshot["time"] >= max(start, end-timedelta(days=7)) else "baseline_only" if snapshot else None
        row["has_static_snapshot"] = snapshot is not None
        row["static_device_timestamp_utc"] = snapshot.get("device_timestamp_utc") if snapshot else None
        for field in FIELDS:
            info = row["metadata_source"][field]
            row[field+"_source"] = info["kind"] + (":" + str(info["source"]) + ":" + str(info["field_path"]) if info["source"] else "")
        row["device_name_source"] = row["label_source"]
        devices.append(row)
    limitations = [
        "Latest means latest server-logged static snapshot within this frozen export window; it is not an assertion that the hardware metadata is current outside that observation.",
        "Nonblank manual metadata/devices.csv fields override generated static values. The manual file is never changed.",
        "Verified agent Static Data supplies machineName/MachineName and productName/ProductName. Hardware manufacturer is read only from the explicit top-level manufacturer field; v1 CompanyName is not assumed to be hardware manufacturer.",
        "Portal group and enrollment-date semantics are not present in the verified agent static schemas. They remain unknown unless explicitly supplied in manual metadata. OS installation dates and first-seen telemetry are not enrollment dates.",
        "Retained static snapshots are observed device metadata, not proof of complete customer inventory. Sampling and retention can omit snapshots.",
        "The customer-provided cadence is 60 minutes for Static Data and 5 minutes for Dynamic Data. Snapshot age is measured at the frozen export end; exceeding one expected interval describes retained-data freshness, not device health or a proven missed transmission.",
    ]
    result = {"available": available, "export_status": quality["export_status"], "records": records, "devices": devices,
              "static_device_count": len(snapshots), "manual_device_count": len(manual), "field_catalog": catalog,
              "start_utc": _iso(start), "end_utc": _iso(end), "quality": quality, "limitations": limitations,
              "expected_static_interval_minutes": 60, "expected_dynamic_interval_minutes": 5, **binding}
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    (publish / "device_inventory.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    fields = ["device_id", "device_name", *FIELDS, "static_observed_at_utc", "static_age_days_at_window_end", "static_age_hours_at_window_end", "expected_static_interval_minutes", "static_snapshot_older_than_expected_interval", "static_observation_period", "has_static_snapshot", "device_name_source", *[field+"_source" for field in FIELDS]]
    _csv(publish / "device_inventory.csv", devices, fields)
    _csv(publish / "static_field_catalog.csv", catalog, ["field_path", "json_types", "records_present", "coverage_percent"])
    return result


def load_static_inventory(customer_dir: Path, customer_identity: str, start: datetime, end: datetime, manual_metadata: dict[str, dict] | None = None) -> dict:
    """Load verified static snapshots, merge manual fields and save generated files."""
    customer_dir = Path(customer_dir).resolve()
    start, end = _dt(start), _dt(end)
    if start is None or end is None or end <= start:
        raise ValueError("Static inventory requires a timezone-aware export window.")
    manual = _manual(customer_dir) if manual_metadata is None else manual_metadata
    binding = {"customer_identity": customer_identity}
    parent_path = customer_dir / "export_manifest.json"
    parent = json.loads(parent_path.read_text(encoding="utf-8-sig")) if parent_path.exists() else {}
    if parent.get("customer_identity") not in (None, "", customer_identity):
        raise ValueError("Current export manifest customer identity does not match the requested customer.")
    if parent:
        binding.update(parent_run_id=parent.get("run_id"), app_insights_app_id=parent.get("app_insights_app_id"))
    path = customer_dir / "static_manifest.json"
    def unavailable(message: str, extra: dict | None = None) -> dict:
        quality = {"export_status": "unavailable", "warnings": [message], **(extra or {})}
        return _finish(customer_dir, manual, {}, start, end, 0, [], quality, False, binding)
    if not path.exists():
        return unavailable("Static Data has not been exported for this customer/window. Manual inventory values remain available where supplied.")
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    if manifest.get("customer_identity") != customer_identity:
        raise ValueError("Static manifest customer identity does not match the requested customer.")
    if parent:
        mismatches = [field for field, parent_field in (("parent_run_id", "run_id"), ("app_insights_app_id", "app_insights_app_id")) if parent.get(parent_field) and manifest.get(field) != parent[parent_field]]
        if mismatches:
            return unavailable("Static metadata belongs to a different or unbound run/resource; stale snapshots were not reused.", {"binding_mismatches": mismatches})
    if _dt(manifest.get("start_utc")) != start or _dt(manifest.get("end_utc")) != end:
        return unavailable("Static export window does not match the frozen analysis window; re-export before using these snapshots.", {"manifest_window_mismatch": True})
    raw_slices = manifest.get("slices", {})
    slices = list(raw_slices.values()) if isinstance(raw_slices, dict) else raw_slices
    if not isinstance(slices, list):
        raise ValueError("Static export slices must be a mapping or list.")
    quality: Counter[str] = Counter()
    snapshots: dict[str, dict] = {}
    field_count: Counter[str] = Counter()
    field_types: dict[str, set[str]] = {}
    windows = []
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
        file_path = (customer_dir / str(entry.get("path", ""))).resolve()
        if not file_path.is_relative_to(customer_dir):
            raise ValueError("Static export file escapes the customer directory.")
        if not file_path.is_file():
            quality["missing_files"] += 1
            continue
        digest = hashlib.sha256()
        with file_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024*1024), b""):
                digest.update(chunk)
        if not entry.get("sha256"):
            quality["files_without_checksum"] += 1
        elif digest.hexdigest().casefold() != str(entry["sha256"]).casefold():
            quality["checksum_mismatches"] += 1
            continue
        count = 0
        with file_path.open(encoding="utf-8-sig") as handle:
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                count += 1
                quality["raw_rows"] += 1
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError()
                except ValueError:
                    quality["malformed_rows"] += 1
                    continue
                if row.get("customer_identity") != customer_identity:
                    raise ValueError("A static row has missing or foreign customer identity.")
                device_id = str(row.get("device_id") or "").strip()
                if not device_id.endswith("-"+customer_identity):
                    quality["foreign_device_rows"] += 1
                    continue
                stamp = _dt(row.get("logged_at_utc"))
                if stamp is None or not start <= stamp < end:
                    quality["invalid_or_outside_window_rows"] += 1
                    continue
                if isinstance(row.get("data_type"), bool) or row.get("data_type") not in (0, "0"):
                    quality["non_static_rows"] += 1
                    continue
                payload = row.get("static_data")
                if not isinstance(payload, dict):
                    quality["unparsed_payload_rows"] += 1
                    continue
                payload_customer, _ = _get(payload, ("customer",))
                if payload_customer and payload_customer != customer_identity:
                    raise ValueError("Static payload customer identity disagrees with the requested customer.")
                payload_device, _ = _get(payload, ("deviceId",))
                if payload_device and payload_device != device_id:
                    raise ValueError("Static payload device identity disagrees with its trace device.")
                if isinstance(row.get("item_count"), (int, float)) and row["item_count"] > 1:
                    quality["sampling_weighted_rows"] += 1
                quality["records_used"] += 1
                found: dict[str, set[str]] = {}
                _catalog(payload, "", found)
                for field, kinds in found.items():
                    field_count[field] += 1
                    field_types.setdefault(field, set()).update(kinds)
                if device_id not in snapshots or stamp >= snapshots[device_id]["time"]:
                    snapshots[device_id] = {"time": stamp, "payload": payload, "path": str(entry["path"]), "line": number, "device_timestamp_utc": row.get("device_timestamp_utc")}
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
    records = quality["records_used"]
    catalog = [{"field_path": field, "json_types": ",".join(sorted(field_types[field])), "records_present": count, "coverage_percent": round(count/max(1,records)*100, 3)} for field, count in sorted(field_count.items())]
    bad_keys = ("incomplete_slices", "invalid_slice_windows", "missing_files", "files_without_checksum", "checksum_mismatches", "malformed_rows", "foreign_device_rows", "invalid_or_outside_window_rows", "non_static_rows", "unparsed_payload_rows", "row_count_mismatches", "coverage_gaps", "coverage_overlaps", "windows_outside_requested_range")
    complete = manifest.get("status") in {"complete", "completed"} and not any(quality[key] for key in bad_keys)
    warnings = ["Static agent snapshots do not supply verified Portal group or enrollment dates. Manual metadata is required for those fields."]
    if quality["sampling_weighted_rows"]:
        warnings.append("Sampling is visible in weighted static rows; the latest retained snapshot may not be the last actual device report.")
    if not complete:
        warnings.append("Static export is partial or unverified; generated values are only the latest among the valid retained snapshots, not a complete inventory.")
    quality_result = {**dict(quality), "export_status": "complete" if complete else "partial", "sampling_detected": quality["sampling_weighted_rows"] > 0, "warnings": warnings}
    return _finish(customer_dir, manual, snapshots, start, end, records, catalog, quality_result, True, binding)
