"""Lossless, local per-device CSV copies of the current frozen dynamic export.

The CSVs are observations, not the cleaned or deduplicated health analysis. Arrays
remain JSON text. Canonical JSON columns retain nulls, types and original values.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Callable, Iterator
import uuid
import zipfile

from .exporter import ExportError, file_hash, safe_path, write_json
from .queries import parse_utc, utc_text

EXPORT_VERSION = "pm-raw-device-csv-v1"
BASE_COLUMNS = [
    "logged_at_utc", "device_timestamp_utc", "device_id", "customer_identity",
    "customer_name", "record_kind", "data_type", "event_id", "item_count",
    "operation_id", "payload_integrity", "source_file", "source_line",
    "source_window_start_utc", "source_window_end_utc", "dynamic_data_json",
    "raw_message", "custom_dimensions_json", "source_record_json",
]
ENVELOPE_KEYS = {
    "logged_at_utc", "device_timestamp_utc", "device_id", "customer_identity",
    "customer_name", "record_kind", "data_type", "event_id", "item_count",
    "operation_id", "payload_integrity", "dynamic_data", "raw_message",
    "custom_dimensions",
}
METADATA_FIELDS = ("label", "device_name", "model", "manufacturer", "group_name", "enrolled_at_utc")
SNAPSHOT_FIELDS = ("static_observed_at_utc", "static_age_days_at_window_end", "static_age_hours_at_window_end",
                   "expected_static_interval_minutes", "static_snapshot_older_than_expected_interval",
                   "static_observation_period")


class PmExportError(ExportError):
    """Safe local export error; never includes a source record's contents."""


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _read_object(path: Path) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise PmExportError(f"Cannot read valid export metadata: {path.name}.") from None
    if not isinstance(result, dict):
        raise PmExportError(f"Expected an object in {path.name}.")
    return result


def _count(value, label: str) -> int:
    if type(value) is not int or value < 0:
        raise PmExportError(f"Invalid nonnegative count in {label}.")
    return value


def _stamp(value, label: str) -> datetime:
    if not isinstance(value, str):
        raise PmExportError(f"Missing UTC timestamp in {label}.")
    try:
        return parse_utc(value)
    except ValueError:
        raise PmExportError(f"Invalid timezone-aware timestamp in {label}.") from None


def _segment(key: str) -> str:
    # The escape is reversible; literal a.b differs from object a -> b.
    return str(key).replace("\\", "\\\\").replace(".", "\\.")


def _flatten(payload: dict, prefix: str = "dynamic") -> dict:
    result = {}
    for key, value in payload.items():
        path = prefix + "." + _segment(key)
        if isinstance(value, dict) and value:
            result.update(_flatten(value, path))
        else:
            result[path] = value
    return result


def _type(value) -> str:
    return ("null" if value is None else "boolean" if isinstance(value, bool)
            else "number" if isinstance(value, (int, float)) else "object" if isinstance(value, dict)
            else "array" if isinstance(value, list) else "string")


def _cell(value) -> tuple[str, bool]:
    if value is None:
        return "", False
    if isinstance(value, (dict, list, bool)):
        return _json(value), False
    text = str(value)
    if isinstance(value, str) and (text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r"))):
        return "'" + text, True
    return text, False


def device_csv_filename(device_id: str) -> str:
    # Lowercase slug plus a digest remains unique on case-insensitive Windows paths.
    slug = re.sub(r"[^a-z0-9_-]+", "_", device_id.casefold()).strip("_-")[:48] or "device"
    digest = hashlib.sha256(device_id.encode("utf-8")).hexdigest()[:16]
    return f"device_{slug}_{digest}.csv"


def _manifest(customer_dir: Path, identity: str) -> tuple[dict, list[dict], str]:
    binding = _read_object(safe_path(customer_dir, "customer.json"))
    if binding.get("customer_identity") != identity:
        raise PmExportError("Customer folder identity does not match the requested customer.")
    manifest_path = safe_path(customer_dir, "export_manifest.json")
    manifest = _read_object(manifest_path)
    manifest_digest = file_hash(manifest_path)
    if manifest.get("customer_identity") != identity:
        raise PmExportError("Current export manifest belongs to another customer.")
    if manifest.get("status") != "complete":
        raise PmExportError("A complete current export is required for the PM raw-data package.")
    low, high = _stamp(manifest.get("start_utc"), "manifest"), _stamp(manifest.get("end_utc"), "manifest")
    if low >= high or not isinstance(manifest.get("run_id"), str) or not manifest["run_id"]:
        raise PmExportError("Current export has an invalid frozen window or run ID.")
    source = manifest.get("slices")
    entries = list(source.values()) if isinstance(source, dict) else source
    if not isinstance(entries, list) or not entries or any(not isinstance(entry, dict) for entry in entries):
        raise PmExportError("Current export has no valid completed leaf-window ledger.")
    if any(entry.get("status") not in {"complete", "split"} for entry in entries):
        raise PmExportError("The current export contains an incomplete window.")
    leaves = [entry for entry in entries if entry.get("status") == "complete"]
    leaves.sort(key=lambda entry: (_stamp(entry.get("start_utc"), "slice"), _stamp(entry.get("end_utc"), "slice")))
    cursor, totals, paths = low, Counter(), set()
    for entry in leaves:
        begin, end = _stamp(entry.get("start_utc"), "slice"), _stamp(entry.get("end_utc"), "slice")
        if begin != cursor or end <= begin or end > high:
            raise PmExportError("Completed export windows have a gap, overlap, or out-of-range boundary.")
        cursor = end
        for key in ("row_count", "connection_row_count", "source_record_count", "non_dynamic_count", "unparsed_count"):
            totals[key] += _count(entry.get(key), key)
        if entry["source_record_count"] != entry["row_count"] + entry["connection_row_count"] + entry["non_dynamic_count"] + entry["unparsed_count"]:
            raise PmExportError("A source window's record counts do not reconcile.")
        if entry["unparsed_count"]:
            raise PmExportError("Unclassified source records require review before a complete PM raw-data package can be produced.")
        for path_key, count_key in (("path", "row_count"), ("connection_path", "connection_row_count")):
            relative = entry.get(path_key)
            if not relative and count_key == "connection_row_count" and entry[count_key] == 0:
                continue
            if not isinstance(relative, str) or not relative:
                raise PmExportError("A completed export window is missing its source-file reference.")
            resolved = safe_path(customer_dir, relative)
            if resolved in paths:
                raise PmExportError("The export manifest repeats a source-file reference.")
            paths.add(resolved)
    if cursor != high:
        raise PmExportError("Completed export windows do not cover the full frozen export range.")
    for key, value in totals.items():
        if _count(manifest.get(key), "manifest " + key) != value:
            raise PmExportError("The manifest total differs from its completed source-window counts.")
    return manifest, leaves, manifest_digest


def _verified_rows(customer_dir: Path, entry: dict, identity: str, kind: str) -> Iterator[tuple[int, dict]]:
    path_key, hash_key, count_key = (("path", "sha256", "row_count") if kind == "dynamic"
                                    else ("connection_path", "connection_sha256", "connection_row_count"))
    relative = entry.get(path_key)
    if not relative:
        if kind == "connection" and entry.get(count_key) == 0:
            return
        raise PmExportError("A source file is missing from the current export manifest.")
    path = safe_path(customer_dir, relative)
    expected_hash = entry.get(hash_key)
    if not path.is_file() or not isinstance(expected_hash, str) or len(expected_hash) != 64:
        raise PmExportError("A current source file or its checksum is missing.")
    digest, count = hashlib.sha256(), 0
    begin, end = _stamp(entry["start_utc"], "slice"), _stamp(entry["end_utc"], "slice")
    with path.open("rb") as handle:
        for line_number, raw in enumerate(handle, 1):
            digest.update(raw)
            if not raw.strip():
                raise PmExportError("A source JSONL file contains a blank record.")
            try:
                row = json.loads(raw.decode("utf-8-sig" if line_number == 1 else "utf-8"))
            except (ValueError, UnicodeError):
                raise PmExportError("A source JSONL record is malformed.") from None
            if not isinstance(row, dict) or row.get("customer_identity") != identity:
                raise PmExportError("A source row has a missing or foreign customer identity.")
            if not isinstance(row.get("device_id"), str) or not row["device_id"]:
                raise PmExportError("A source row is missing its device ID.")
            stamp = _stamp(row.get("logged_at_utc"), "source row")
            if not begin <= stamp < end:
                raise PmExportError("A source row is outside its recorded source window.")
            if kind == "dynamic":
                if type(row.get("data_type")) is not int or row["data_type"] != 1 or not isinstance(row.get("dynamic_data"), dict):
                    raise PmExportError("The dynamic source contains a non-dynamic or unparsed record.")
                if row.get("record_kind", "dynamic") != "dynamic":
                    raise PmExportError("A non-dynamic record was referenced as dynamic data.")
                if not isinstance(row.get("custom_dimensions", {}), dict) or not isinstance(row.get("raw_message", ""), str):
                    raise PmExportError("A dynamic source row has an invalid original trace envelope.")
            elif type(row.get("connected")) is not bool:
                raise PmExportError("The connection source contains an invalid state.")
            count += 1
            yield line_number, row
    if digest.hexdigest().casefold() != expected_hash.casefold():
        raise PmExportError("A source file's checksum differs from the current export manifest.")
    if count != entry[count_key]:
        raise PmExportError("A source file's record count differs from the current export manifest.")


def _metadata(customer_dir: Path) -> dict[str, dict]:
    path = safe_path(customer_dir, "metadata/devices.csv")
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["device_id"]: row for row in csv.DictReader(handle) if row.get("device_id")}


def _same_window(value: dict, manifest: dict) -> bool:
    try:
        return all(_stamp(value.get(key), "metadata") == _stamp(manifest.get(key), "manifest")
                   for key in ("start_utc", "end_utc"))
    except PmExportError:
        return False


def _provenance(value: object) -> dict:
    output = {}
    if not isinstance(value, dict):
        return output
    for field in METADATA_FIELDS:
        entry = value.get(field)
        if not isinstance(entry, dict):
            continue
        selected = {key: entry[key] for key in ("kind", "source", "field_path", "observed_at_utc")
                    if isinstance(entry.get(key), str)}
        if type(entry.get("line_number")) is int and entry["line_number"] > 0:
            selected["line_number"] = entry["line_number"]
        output[field] = selected
    return output


def _device_metadata(customer_dir: Path, identity: str, manifest: dict,
                     analysis_context: dict | None = None) -> tuple[dict[str, dict], dict]:
    """Join only metadata bound to this customer and frozen export; never read raw data."""
    generated = None
    audit = {"source": "manual_only", "binding_verified": False, "warnings": []}
    inventory_path = safe_path(customer_dir, "publish/device_inventory.json")
    if inventory_path.is_file():
        try:
            candidate = _read_object(inventory_path)
            bound = (candidate.get("customer_identity") == identity
                     and candidate.get("parent_run_id") == manifest.get("run_id")
                     and _same_window(candidate, manifest)
                     and (not manifest.get("app_insights_app_id")
                          or candidate.get("app_insights_app_id") == manifest["app_insights_app_id"]))
            if bound and isinstance(candidate.get("devices"), list):
                generated = candidate["devices"]
                audit.update(source="publish/device_inventory.json", binding_verified=True)
            else:
                audit["warnings"].append("Generated inventory customer/run/resource/window binding did not match; its metadata was not reused.")
        except PmExportError:
            audit["warnings"].append("Generated inventory could not be read; its metadata was not reused.")
    if generated is None and isinstance(analysis_context, dict):
        window = analysis_context.get("window")
        bound = (analysis_context.get("customer_identity") == identity and isinstance(window, dict)
                 and _same_window(window, manifest)
                 and isinstance(analysis_context.get("summary"), dict)
                 and analysis_context["summary"].get("records_used") == manifest.get("row_count"))
        parent = analysis_context.get("parent_run_id", analysis_context.get("run_id"))
        if parent is not None and parent != manifest.get("run_id"):
            bound = False
        nested = analysis_context.get("static_inventory")
        if isinstance(nested, dict) and nested.get("parent_run_id") not in (None, manifest.get("run_id")):
            bound = False
        if bound and isinstance(analysis_context.get("devices"), list):
            generated = analysis_context["devices"]
            audit.update(source="matching_analysis_context", binding_verified=True)
        elif analysis_context:
            audit["warnings"].append("Analysis customer/window binding did not match; its metadata was not reused.")
    metadata: dict[str, dict] = {}
    for item in generated or []:
        if not isinstance(item, dict) or not isinstance(item.get("device_id"), str) or not item["device_id"]:
            continue
        identity_key = item["device_id"]
        if identity_key in metadata:
            raise PmExportError("Generated inventory repeats a device ID; catalog metadata was not refreshed.")
        row = {field: str(item[field]).strip() if isinstance(item.get(field), str) else "" for field in METADATA_FIELDS}
        row["metadata_source"] = _provenance(item.get("metadata_source"))
        # A removed manual override must not survive from an older generated inventory.
        for field in METADATA_FIELDS:
            if row["metadata_source"].get(field, {}).get("kind") == "manual_csv":
                row[field] = ""
                row["metadata_source"][field] = {"kind": "unknown"}
        for field in SNAPSHOT_FIELDS:
            value = item.get(field)
            if isinstance(value, str) or type(value) is bool or (type(value) in (int, float) and math.isfinite(value)):
                row[field] = value
        metadata[identity_key] = row
    for device, manual in _metadata(customer_dir).items():
        row = metadata.setdefault(device, {field: "" for field in METADATA_FIELDS})
        sources = row.setdefault("metadata_source", {})
        for field in METADATA_FIELDS:
            value = manual.get(field)
            if isinstance(value, str) and value.strip():
                row[field] = value.strip()
                sources[field] = {"kind": "manual_csv", "source": "metadata/devices.csv", "field_path": field}
        if isinstance(manual.get("label"), str) and manual["label"].strip() and not str(manual.get("device_name") or "").strip():
            row["device_name"] = manual["label"].strip()
            sources["device_name"] = dict(sources["label"])
    for row in metadata.values():
        row["device_name"] = row.get("device_name") or row.get("label", "")
        if row.get("device_name") and "device_name" not in row["metadata_source"]:
            row["metadata_source"]["device_name"] = dict(row["metadata_source"].get("label", {"kind": "unknown"}))
        if row.get("enrolled_at_utc"):
            try:
                row["enrolled_at_utc"] = utc_text(_stamp(row["enrolled_at_utc"], "enrollment metadata"))
            except PmExportError:
                row["enrolled_at_utc"] = ""
                row["metadata_source"]["enrolled_at_utc"] = {"kind": "unknown"}
                audit["warnings"].append("An enrollment value lacked a valid timezone-aware timestamp and was omitted.")
    return metadata, audit


def enrich_device_catalog(customer_dir: Path, descriptor: dict, customer_identity: str, *,
                          analysis_context: dict | None = None) -> dict:
    """Return an enriched catalog without changing CSV files, ZIPs or generated output."""
    directory = Path(customer_dir).resolve()
    manifest, _, _ = _manifest(directory, customer_identity)
    if (not isinstance(descriptor, dict) or descriptor.get("customer_identity") != customer_identity
            or descriptor.get("run_id") != manifest.get("run_id") or not _same_window(descriptor, manifest)
            or descriptor.get("total_records") != manifest.get("row_count")
            or not isinstance(descriptor.get("devices"), list)):
        raise PmExportError("The PM catalog does not match the current customer/run/window.")
    metadata, audit = _device_metadata(directory, customer_identity, manifest, analysis_context)
    output = deepcopy(descriptor)
    for row in output["devices"]:
        if not isinstance(row, dict) or not isinstance(row.get("device_id"), str):
            raise PmExportError("The PM catalog contains an invalid device row.")
        values = metadata.get(row["device_id"], {})
        row.update({field: values.get(field, "") for field in METADATA_FIELDS})
        row["metadata_source"] = values.get("metadata_source", {})
        for field in SNAPSHOT_FIELDS:
            row.pop(field, None)
            if field in values:
                row[field] = values[field]
    output["metadata_join"] = audit
    return output


def existing_device_catalog(customer_dir: Path, customer_identity: str, *,
                            analysis_context: dict | None = None,
                            output_dir: Path | None = None,
                            catalog_name: str | None = None) -> dict:
    """Verify a PM or published package and enrich its UI catalog without writes.

    The default remains ``PM/pm_export.json``. A caller may select the customer's
    real ``publish`` folder and ``rd_export.json`` for a self-contained RD copy.
    Other folder/catalog combinations and aliased paths are not accepted.
    """
    directory = Path(customer_dir).resolve()
    lexical = Path(output_dir).absolute() if output_dir is not None else directory / "PM"
    output = lexical.resolve()
    names = {directory / "PM": "pm_export.json", directory / "publish": "rd_export.json"}
    if output != lexical or output not in names:
        raise PmExportError("Existing raw packages must use the real customer PM or publish folder.")
    selected_name = names[output] if catalog_name is None else catalog_name
    if selected_name != names[output]:
        raise PmExportError("The raw package folder and catalog name do not match.")

    def package_path(relative: str) -> Path:
        path = output / relative
        if path.resolve() != path.absolute():
            raise PmExportError("An existing raw-package file is an alias; verification was stopped.")
        return safe_path(output, relative)

    descriptor = _read_object(package_path(selected_name))
    manifest, _, digest = _manifest(directory, customer_identity)
    if (not isinstance(descriptor.get("devices"), list)
            or descriptor.get("export_version") != EXPORT_VERSION or descriptor.get("manifest_sha256") != digest
            or descriptor.get("device_count") != len(descriptor.get("devices", []))
            or descriptor.get("customer_identity") != customer_identity
            or descriptor.get("run_id") != manifest.get("run_id") or not _same_window(descriptor, manifest)
            or descriptor.get("total_records") != manifest.get("row_count")):
        raise PmExportError("Existing PM files do not match the verified current export. Build the CSV package first.")
    total, paths, identifiers = 0, set(), set()
    for item in descriptor.get("devices", []):
        if not isinstance(item, dict) or not isinstance(item.get("relative_path"), str):
            raise PmExportError("An existing PM device reference is invalid.")
        relative = item["relative_path"]
        if not re.fullmatch(r"raw_dynamic_data/devices/[A-Za-z0-9][A-Za-z0-9._-]*\.csv", relative):
            raise PmExportError("An existing PM CSV path is outside the device package.")
        device_id = item.get("device_id")
        if not isinstance(device_id, str) or not device_id or device_id in identifiers:
            raise PmExportError("The existing raw catalog repeats or omits a device ID.")
        identifiers.add(device_id)
        path = package_path(relative)
        if path in paths:
            raise PmExportError("The existing raw catalog repeats a CSV path.")
        paths.add(path)
        if (not path.is_file() or path.stat().st_size != item.get("size_bytes")
                or file_hash(path) != item.get("sha256")):
            raise PmExportError("An existing device CSV changed or is missing; HTML refresh was stopped.")
        total += _count(item.get("record_count"), "existing device catalog")
    if total != manifest.get("row_count"):
        raise PmExportError("Existing PM device counts do not match the current export.")
    archive = package_path("pm_raw_dynamic_data.zip")
    if (descriptor.get("archive_path") != "pm_raw_dynamic_data.zip" or not archive.is_file()
            or archive.stat().st_size != descriptor.get("archive_size_bytes")
            or file_hash(archive) != descriptor.get("archive_sha256")):
        raise PmExportError("The existing raw CSV archive changed or is missing; HTML refresh was stopped.")
    supporting = ("raw_dynamic_data/index.csv", "raw_dynamic_data/field_dictionary.csv",
                  "raw_dynamic_data/README.txt", "raw_dynamic_data/export_info.json")
    for relative in supporting:
        if not package_path(relative).is_file():
            raise PmExportError("An existing raw-package supporting file is missing; refresh was stopped.")
    try:
        with zipfile.ZipFile(archive) as bundle:
            members = bundle.namelist()
            expected = {item["relative_path"] for item in descriptor["devices"]} | set(supporting)
            if len(members) != len(set(members)) or set(members) != expected:
                raise PmExportError("The existing raw archive has missing, repeated, or unexpected members.")
            archived_info = json.loads(bundle.read("raw_dynamic_data/export_info.json").decode("utf-8-sig"))
            if not isinstance(archived_info, dict):
                raise PmExportError("The archived raw catalog is invalid.")
            for key in ("export_version", "customer_identity", "run_id", "manifest_sha256",
                        "start_utc", "end_utc", "device_count", "total_records"):
                if archived_info.get(key) != descriptor.get(key):
                    raise PmExportError("The raw archive and current catalog do not describe the same export.")
            archived_devices = archived_info.get("devices")
            if (not isinstance(archived_devices, list) or len(archived_devices) != len(descriptor["devices"])
                    or any(not isinstance(item, dict) or not isinstance(item.get("relative_path"), str)
                           for item in archived_devices)):
                raise PmExportError("The archived raw device catalog is invalid.")
            archived_by_path = {item["relative_path"]: item for item in archived_devices}
            if len(archived_by_path) != len(archived_devices):
                raise PmExportError("The archived raw catalog repeats a device file.")
            for item in descriptor["devices"]:
                archived = archived_by_path.get(item["relative_path"], {})
                if any(archived.get(key) != item.get(key) for key in (
                        "device_id", "relative_path", "record_count", "size_bytes", "sha256")):
                    raise PmExportError("The raw archive and current device catalog differ.")
                digest = hashlib.sha256()
                with bundle.open(item["relative_path"]) as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
                if digest.hexdigest() != item["sha256"]:
                    raise PmExportError("An archived device CSV differs from its verified catalog.")
            for relative in supporting:
                digest = hashlib.sha256()
                with bundle.open(relative) as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
                if digest.hexdigest() != file_hash(package_path(relative)):
                    raise PmExportError("A raw-package supporting file differs from the archive.")
    except PmExportError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError, KeyError, RuntimeError):
        raise PmExportError("The existing raw archive could not be verified.") from None
    return enrich_device_catalog(directory, descriptor, customer_identity, analysis_context=analysis_context)


def _sort_key(item: tuple[int, dict]):
    line, row = item
    # Keep fractional digits beyond datetime's microseconds in their original order.
    fraction = re.search(r"\.(\d+)(?:Z|[+-]\d\d:\d\d)$", row["logged_at_utc"])
    extra = fraction.group(1)[6:] if fraction else ""
    return (_stamp(row["logged_at_utc"], "source row"), extra.ljust(12, "0"), line)


def _cleanup_stage(path: Path, output_dir: Path) -> None:
    resolved = path.resolve()
    if resolved.parent != output_dir.resolve() or not resolved.name.startswith(".csv-stage-"):
        raise PmExportError("Refusing to remove an unexpected staging path.")
    if resolved.exists():
        shutil.rmtree(resolved)


def _install(stage: Path, output_dir: Path) -> None:
    """Swap the raw-data directory and ZIP with rollback; leave other PM files alone."""
    names = ("raw_dynamic_data", "pm_raw_dynamic_data.zip")
    for name in (*names, ".csv-history"):
        lexical = output_dir / name
        if lexical.resolve() != lexical.absolute():
            raise PmExportError("An existing PM data/history target is an alias; no output was replaced.")
    history = safe_path(output_dir, ".csv-history/" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8])
    moved_old, moved_new = [], []
    try:
        for name in names:
            target = safe_path(output_dir, name)
            if target.exists():
                history.mkdir(parents=True, exist_ok=True)
                target.replace(history / name)
                moved_old.append(name)
        for name in names:
            (stage / name).replace(safe_path(output_dir, name))
            moved_new.append(name)
    except BaseException:
        for name in reversed(moved_new):
            safe_path(output_dir, name).replace(stage / name)
        for name in reversed(moved_old):
            (history / name).replace(safe_path(output_dir, name))
        raise


def export_device_csvs(customer_dir: Path, customer_identity: str, customer_name: str,
                       progress: Callable[[str], None] | None = None, *, output_dir: Path | None = None) -> dict:
    """Create a verified PM package using existing current-run files only.

    ``output_dir`` can be a caller-owned staging directory beneath this customer.
    All returned links are relative to that directory's eventual ``index.html``.
    """
    directory = Path(customer_dir).resolve()
    lexical_destination = Path(output_dir).absolute() if output_dir is not None else directory / "PM"
    destination = lexical_destination.resolve()
    if (destination != lexical_destination or destination.parent != directory
            or not (destination.name.casefold() == "pm" or destination.name.startswith(".pm-stage-"))):
        raise PmExportError("PM output must be the customer PM folder or a direct caller-owned .pm-stage-* folder, without aliases.")
    destination.mkdir(parents=True, exist_ok=True)
    lock_path = safe_path(destination, ".csv-export.lock")
    try:
        lock = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise PmExportError("A CSV export already holds this PM output folder.") from None
    os.close(lock)
    stage = Path(tempfile.mkdtemp(prefix=".csv-stage-", dir=destination))
    handles: OrderedDict[str, tuple] = OrderedDict()
    emit = progress or (lambda text: None)
    try:
        manifest, leaves, manifest_digest = _manifest(directory, customer_identity)
        fields: dict[str, set[str]] = {}
        present = Counter()
        device_counts = Counter()
        total, sampled = 0, 0
        emit(f"Verifying {len(leaves)} current export windows and discovering raw CSV fields...")
        for index, entry in enumerate(leaves, 1):
            for _, row in _verified_rows(directory, entry, customer_identity, "dynamic"):
                for path, value in _flatten(row["dynamic_data"]).items():
                    fields.setdefault(path, set()).add(_type(value))
                    present[path] += 1
                device_counts[row["device_id"]] += 1
                total += 1
                try:
                    sampled += float(row.get("item_count") or 1) > 1
                except (TypeError, ValueError):
                    pass
            for _ in _verified_rows(directory, entry, customer_identity, "connection"):
                pass
            if index % 10 == 0 or index == len(leaves):
                emit(f"Verified {index}/{len(leaves)} windows; {total:,} dynamic records.")
        if total != manifest["row_count"]:
            raise PmExportError("Dynamic source totals differ from the current manifest.")
        payload_columns = sorted(fields)
        columns = BASE_COLUMNS + payload_columns
        raw_dir = stage / "raw_dynamic_data"
        device_dir = raw_dir / "devices"
        device_dir.mkdir(parents=True)
        filenames = {device: device_csv_filename(device) for device in sorted(device_counts)}
        if len({name.casefold() for name in filenames.values()}) != len(filenames):
            raise PmExportError("Device CSV filenames are not unique.")
        metadata, metadata_audit = _device_metadata(directory, customer_identity, manifest)
        stats = {device: {"device_id": device, "file_name": filenames[device],
                         "relative_path": "raw_dynamic_data/devices/" + filenames[device],
                         "record_count": 0, "first_logged_at_utc": None, "last_logged_at_utc": None,
                         **metadata.get(device, {field: "" for field in METADATA_FIELDS})} for device in filenames}
        protected, long_cells = 0, 0

        def writer_for(device: str):
            if device in handles:
                handle, writer = handles.pop(device)
                handles[device] = (handle, writer)
                return writer
            if len(handles) >= 64:
                _, (old, _) = handles.popitem(last=False)
                old.close()
            path = device_dir / filenames[device]
            exists = path.exists()
            handle = path.open("a" if exists else "w", encoding="utf-8" if exists else "utf-8-sig", newline="")
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="raise")
            if not exists:
                writer.writeheader()
            handles[device] = (handle, writer)
            return writer

        emit(f"Writing {len(filenames)} device CSVs with {len(columns)} shared columns...")
        written = 0
        for index, entry in enumerate(leaves, 1):
            rows = sorted(_verified_rows(directory, entry, customer_identity, "dynamic"), key=_sort_key)
            for line_number, row in rows:
                values = {key: row.get(key) for key in BASE_COLUMNS if key in ENVELOPE_KEYS}
                values.update({"source_file": entry["path"], "source_line": line_number,
                               "source_window_start_utc": entry["start_utc"], "source_window_end_utc": entry["end_utc"],
                               "dynamic_data_json": _json(row["dynamic_data"]),
                               "custom_dimensions_json": _json(row.get("custom_dimensions", {})),
                               "raw_message": row.get("raw_message", "")})
                values.update(_flatten(row["dynamic_data"]))
                rendered, changed = {}, False
                for column in columns:
                    value, escaped = _cell(values.get(column))
                    rendered[column] = value
                    changed = changed or escaped
                    protected += escaped
                    long_cells += len(value) > 32767
                if changed or set(row) - ENVELOPE_KEYS:
                    rendered["source_record_json"] = _json(row)
                    long_cells += len(rendered["source_record_json"]) > 32767
                writer_for(row["device_id"]).writerow(rendered)
                info = stats[row["device_id"]]
                info["record_count"] += 1
                if info["first_logged_at_utc"] is None:
                    info["first_logged_at_utc"] = row["logged_at_utc"]
                info["last_logged_at_utc"] = row["logged_at_utc"]
                written += 1
            if index % 10 == 0 or index == len(leaves):
                emit(f"Wrote {written:,}/{total:,} raw records ({index}/{len(leaves)} windows).")
        for handle, _ in handles.values():
            handle.close()
        handles.clear()
        if written != total or any(stats[device]["record_count"] != device_counts[device] for device in stats):
            raise PmExportError("Generated per-device record counts do not match the verified source.")
        for device in stats:
            path = device_dir / filenames[device]
            stats[device].update(size_bytes=path.stat().st_size, sha256=file_hash(path))
        devices = list(stats.values())

        def write_csv(path: Path, names: list[str], rows: list[dict]):
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=names, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow({key: _cell(row.get(key))[0] for key in names})

        write_csv(raw_dir / "index.csv", ["device_id", "device_name", "label", "model", "manufacturer", "group_name", "enrolled_at_utc",
                                          "static_observed_at_utc", "metadata_source", "record_count", "first_logged_at_utc",
                                          "last_logged_at_utc", "relative_path", "size_bytes", "sha256"], devices)
        dictionary = []
        descriptions = {
            "dynamic_data_json": "Complete original parsed Dynamic Data object. Retains nulls, types, arrays and original scalar values.",
            "raw_message": "Original retained trace message, with Excel-safe escaping if needed.",
            "custom_dimensions_json": "Complete original custom dimensions object, including recorded payload chunks.",
            "source_record_json": "Complete source record only when an escaped scalar or unknown envelope field needs exact recovery; otherwise blank.",
            "source_line": "One-based physical source JSONL line. Duplicate observations remain separate rows.",
            "source_file": "Current-manifest source JSONL file, relative to the customer folder.",
            "logged_at_utc": "Server log timestamp; row order is chronological by this field.",
            "device_timestamp_utc": "Device-reported timestamp if available; not a guaranteed accurate device clock.",
            "item_count": "Recorded sampling weight, not a reconstruction of missing payloads.",
        }
        for name in columns:
            note = descriptions.get(name, "Original source metadata value.")
            if name.startswith("dynamic."):
                note = "Original payload field. Objects are flattened; arrays and empty objects are JSON text. Raw values are not cleaned."
                if re.sub(r"[^a-z]", "", name.casefold()).endswith("systemuptime"):
                    note += " Machine runtime in seconds (user-confirmed contract)."
            dictionary.append({"column": name, "json_types": ",".join(sorted(fields.get(name, set()))),
                               "records_present": present.get(name, total if name in BASE_COLUMNS else 0), "meaning": note})
        write_csv(raw_dir / "field_dictionary.csv", ["column", "json_types", "records_present", "meaning"], dictionary)
        descriptor = {
            "available": True, "export_version": EXPORT_VERSION, "customer_identity": customer_identity,
            "customer_name": customer_name, "run_id": manifest["run_id"],
            "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
            "generated_at_utc": utc_text(datetime.now(timezone.utc)), "manifest_sha256": manifest_digest,
            "total_records": total, "device_count": len(devices), "column_count": len(columns),
            "index_path": "raw_dynamic_data/index.csv", "archive_path": "pm_raw_dynamic_data.zip",
            "field_dictionary_path": "raw_dynamic_data/field_dictionary.csv", "readme_path": "raw_dynamic_data/README.txt",
            "devices": devices, "sampling_weighted_records": sampled, "formula_protected_cells": protected,
            "metadata_join": metadata_audit,
            "cells_exceeding_excel_text_limit": long_cells, "duplicates_preserved": True,
            "scope": "All retained current-run dynamic records. Not every original device transmission; sampling, retention and pipeline loss remain possible.",
            "encoding": "UTF-8 with BOM", "csv_delimiter": ",", "array_encoding": "JSON text",
            "flattening": "Dotted paths escape literal backslashes as \\\\ and literal dots as \\.; arrays are not exploded.",
            "source_record_json_policy": "Populated only for Excel-protected scalar values or unrecognized source-envelope fields; canonical payload and dimensions JSON are always included.",
        }
        write_json(raw_dir / "export_info.json", descriptor)
        readme = f"""PM RAW DYNAMIC DATA\nCustomer: {customer_name}\nRun: {manifest['run_id']}\nWindow: {manifest['start_utc']} inclusive to {manifest['end_utc']} exclusive (UTC)\nRecords: {total:,}; devices: {len(devices)}\n\nEach devices/*.csv contains every retained current-run dynamic observation for one device. These are raw observations, NOT health summaries. Duplicates are preserved. No new Azure query was made. index.csv lists the files, counts and checksums; field_dictionary.csv explains columns. All device files use the same headers.\n\nRows are chronological by logged_at_utc, with source file/line providing stable ties. Scalars and nested object fields have readable dynamic.* columns. Literal dots and backslashes in object keys are escaped with backslashes to prevent path collisions. Arrays remain JSON text. dynamic_data_json retains the complete original payload, including nulls and types; custom_dimensions_json retains original dimensions, and raw_message retains the logged message. Empty scalar cells can mean null, empty string, or an absent field: use the canonical JSON columns to distinguish them.\n\nsystemUpTime is machine-running duration in SECONDS. Raw CPU placeholders and all other source values remain unchanged in the canonical JSON. Derived health-analysis cleaning is not applied here. Trace sampling is present when item_count > 1, but item_count=1 does not prove complete capture.\n\nEXCEL: Files are UTF-8 with BOM and correctly quoted for commas/newlines. Import with Data > From Text/CSV and set device/customer identifiers, timestamps and JSON/text columns to Text before loading. Opening by double-click can remove leading zeros or round numeric-looking identifiers longer than 15 digits. Potential formula strings in scalar cells are prefixed with an apostrophe for safety; the original complete record is supplied in source_record_json for those rows, or when an unknown source-envelope field needs preservation. JSON-valued cells preserve the original strings. Excel has a 32,767-character cell display/import limit; {long_cells} exported cells exceed that limit. The CSV itself retains the complete text, which a CSV/JSON parser can read. Excel also has a 1,048,576-row worksheet limit.\n\nThese files describe retained logs, not confirmed physical availability, root causes, or every original transmission. Connection-state history and generated health summaries are separate evidence.\n"""
        (raw_dir / "README.txt").write_text(readme, encoding="utf-8")
        emit("Compressing the verified per-device CSV package...")
        archive = stage / "pm_raw_dynamic_data.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as bundle:
            for path in sorted(raw_dir.rglob("*")):
                if path.is_file():
                    bundle.write(path, path.relative_to(stage).as_posix())
        # Keep export_info.json identical inside and outside the ZIP. Archive metadata
        # belongs in the returned UI descriptor to avoid a self-referential hash.
        descriptor["archive_size_bytes"] = archive.stat().st_size
        descriptor["archive_sha256"] = file_hash(archive)
        with zipfile.ZipFile(archive) as bundle:
            expected_members = {path.relative_to(stage).as_posix() for path in raw_dir.rglob("*") if path.is_file()}
            if set(bundle.namelist()) != expected_members:
                raise PmExportError("The raw CSV archive is missing expected members.")
            if bundle.testzip() is not None:
                raise PmExportError("The raw CSV archive failed a CRC integrity check.")
        if file_hash(safe_path(directory, "export_manifest.json")) != manifest_digest:
            raise PmExportError("The current export manifest changed during CSV generation; no PM package was replaced.")
        _install(stage, destination)
        emit(f"PM package ready: {total:,} records across {len(devices)} per-device CSVs.")
        return descriptor
    finally:
        for handle, _ in handles.values():
            handle.close()
        _cleanup_stage(stage, destination)
        lock_path.unlink(missing_ok=True)

