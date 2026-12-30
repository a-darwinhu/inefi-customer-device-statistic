"""Collect an independent, resumable pre-export peripheral-count reference."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from .config import Settings
from .exporter import ExportError, Exporter, customer_lock, file_hash, safe_path, write_bytes, write_json
from .queries import build_query, parse_utc, utc_text


def reference_device_counts(directory: Path, manifest: dict, identity: str) -> tuple[list[dict], dict]:
    """Apply the analysis observation fingerprint to verified reference rows."""
    from .analysis import _dt, _sample

    start, end = parse_utc(manifest["start_utc"]), parse_utc(manifest["end_utc"])
    histograms, seen = defaultdict(Counter), defaultdict(set)
    totals = Counter()
    observed = {}
    leaves = [entry for entry in manifest.get("slices", {}).values() if entry.get("status") == "complete"]
    cursor = start
    for entry in sorted(leaves, key=lambda row: row["start_utc"]):
        low, high = parse_utc(entry["start_utc"]), parse_utc(entry["end_utc"])
        if low != cursor or high <= low or high > end:
            raise ExportError("Reference leaf windows do not exactly partition the saved reference period.")
        cursor = high
        path = safe_path(directory, entry["path"])
        if file_hash(path) != entry.get("sha256"):
            raise ExportError("A reference source checksum does not match its manifest.")
        physical_rows = 0
        with path.open(encoding="utf-8-sig") as handle:
            for line in handle:
                physical_rows += 1
                row = json.loads(line)
                stamp = _dt(row.get("logged_at_utc"))
                payload, device_id = row.get("dynamic_data"), row.get("device_id")
                if (row.get("customer_identity") != identity or row.get("data_type") != 1
                        or stamp is None or not low <= stamp < high or not isinstance(payload, dict)
                        or not isinstance(device_id, str) or not device_id.endswith("-"+identity)):
                    raise ExportError("A reference source record failed customer, type or time validation.")
                for key, value in payload.items():
                    normalized = str(key).casefold()
                    if normalized == "deviceid" and value and value != device_id:
                        raise ExportError("A reference payload device conflicts with its trace device.")
                    if normalized in {"customer", "customeridentity", "customerid", "collectionid"} and value and value != identity:
                        raise ExportError("A reference payload customer conflicts with its trace customer.")
                sample = _sample(row, payload, stamp)
                fingerprint = (sample["time"], sample["device_time"], sample["cpu_usage"], sample["cpu_temperature"],
                               sample["uptime_seconds"], sample["has_peripherals"], json.dumps(sample["peripherals"], sort_keys=True))
                totals["retained_dynamic_rows"] += 1
                if fingerprint in seen[device_id]:
                    totals["duplicate_observations"] += 1
                    continue
                seen[device_id].add(fingerprint)
                if not sample["has_peripherals"] or sample["missing_peripheral_ids"]:
                    totals["unusable_peripheral_observations"] += 1
                    continue
                histograms[device_id][len(sample["peripherals"])] += 1
                totals["valid_peripheral_observations"] += 1
                first, last = observed.get(device_id, (stamp, stamp))
                observed[device_id] = min(first, stamp), max(last, stamp)
        if physical_rows != entry.get("row_count"):
            raise ExportError("A reference source row count does not match its manifest.")
    if cursor != end:
        raise ExportError("Reference leaf windows do not cover the saved reference period.")
    rows = []
    for device_id, histogram in sorted(histograms.items()):
        count = min(histogram, key=lambda value: (-histogram[value], value))
        valid = sum(histogram.values())
        rows.append({"device_id": device_id, "baseline_count": count, "valid_samples": valid,
                     "mode_share": round(histogram[count]/valid, 6),
                     "first_observed_at_utc": utc_text(observed[device_id][0]),
                     "last_observed_at_utc": utc_text(observed[device_id][1])})
    return rows, dict(totals)


def sync_peripheral_reference(settings: Settings, *, client=None, progress=print) -> dict:
    """Use the existing trace exporter in a separate cache; never replace the main export."""
    from .azure import AzureQueryClient

    directory = settings.customer_dir
    main_path = safe_path(directory, "export_manifest.json")
    main_sha = file_hash(main_path)
    main = json.loads(main_path.read_text(encoding="utf-8-sig"))
    if main.get("customer_identity") != settings.customer_identity:
        raise ExportError("The main export belongs to another customer.")
    start, end = parse_utc(main["start_utc"]), parse_utc(main["end_utc"])
    report_start = max(start, end-timedelta(days=7))
    lookback = max(timedelta(days=7), report_start-start)
    low, high = start-lookback, start
    reference_settings = replace(settings, root=safe_path(directory, "reference"), customer_name="pre_full_window",
                                 app_id=main["app_insights_app_id"])
    source_client = client or AzureQueryClient(reference_settings)
    exporter = Exporter(reference_settings, source_client, progress=progress)
    old = json.loads(exporter.manifest_path.read_text(encoding="utf-8-sig")) if exporter.manifest_path.is_file() else None
    changed = bool(old and (old.get("start_utc") != utc_text(low) or old.get("end_utc") != utc_text(high)))
    progress(f"Independent reference: {utc_text(low)} to {utc_text(high)} (end exclusive).")
    reference = exporter.export(start=low, end=high, slice_hours=24, new_window=changed)
    if reference.get("status") != "complete" or reference.get("unparsed_count"):
        raise ExportError("The reference export is incomplete or has rejected source rows; no reference metadata was published.")
    devices, quality = reference_device_counts(exporter.directory, reference, settings.customer_identity)
    query = build_query(settings.customer_identity, low, high)
    source_manifest = exporter.manifest_path.relative_to(directory).as_posix()
    metadata = {"schema_version": 1, "status": "complete", "customer_identity": settings.customer_identity,
                "parent_run_id": main["run_id"], "app_insights_app_id": main["app_insights_app_id"],
                "analysis_start_utc": main["start_utc"], "analysis_end_utc": main["end_utc"],
                "reference_start_utc": utc_text(low), "reference_end_utc": utc_text(high),
                "method": "retained_preperiod_mode", "source_resource": settings.resource_name or main["app_insights_app_id"],
                "observed_at_utc": utc_text(datetime.now(timezone.utc)), "source_manifest": source_manifest,
                "source_manifest_sha256": file_hash(exporter.manifest_path),
                "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
                "devices": devices, "quality": quality,
                "limitations": ["Earlier observed modal counts are reference observations, not verified expected inventory.",
                                "Counts use retained observations and exact analysis deduplication, not itemCount expansion.",
                                "Query retrieval completeness does not establish retention coverage or complete device transmissions."]}
    metadata["results_sha256"] = hashlib.sha256(json.dumps(devices, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with customer_lock(directory):
        if file_hash(main_path) != main_sha:
            raise ExportError("The main export changed while preparing reference data; no metadata was published.")
        write_bytes(safe_path(directory, "queries/peripheral_count_reference.kql"), query.encode())
        write_json(safe_path(directory, "metadata/peripheral_count_reference.json"), metadata)
    progress(f"Independent count reference saved for {len(devices)} retained devices; {quality.get('valid_peripheral_observations', 0)} valid observations.")
    return metadata
