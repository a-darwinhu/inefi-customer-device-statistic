"""Build a portable internal RD view alongside the canonical diagnostic evidence."""

from __future__ import annotations

from copy import deepcopy
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import tempfile
from typing import Callable
import uuid

from .exporter import ExportError, customer_lock, file_hash, safe_path, write_bytes, write_json
from .pm_workspace import (
    EVIDENCE_FILES, GROUP_EVIDENCE_FILES, MONGODB_EVIDENCE_FILES, CONNECTION_EVIDENCE_FILES,
    _catalog_context, _group_catalog, _read_context, _remove_owned_stage,
    _same_window, _write_group_evidence, _write_mongodb_evidence, _write_connection_evidence,
    _verify_static_occurrence_source,
)
from .queries import utc_text
from .ai_workspace import write_ai_evidence
from .dashboard_versions import stage_dashboard_versions


RD_FILES = (
    "rd_context.json", "rd_export.json", "rd_workspace_manifest.json",
    "current_inventory.json", "current_inventory.csv", "device_summary_current.csv",
    "README_RD.md", "report.html", "index.html",
)
RAW_SUPPORT = (
    "raw_dynamic_data/index.csv", "raw_dynamic_data/field_dictionary.csv",
    "raw_dynamic_data/README.txt", "raw_dynamic_data/export_info.json",
    "pm_raw_dynamic_data.zip",
)


def _object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (OSError, ValueError):
        raise ExportError("A required RD workspace metadata file is missing or invalid.") from None


def _real(parent: Path, relative: str) -> Path:
    path = safe_path(parent, relative)
    if path != (parent / relative).absolute():
        raise ExportError("An RD workspace input or output is an alias; refresh was stopped.")
    return path


def _csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    def cell(value):
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({key: cell(row.get(key)) for key in fields} for row in rows)


def _current_inventory(directory: Path, descriptor: dict) -> dict:
    """Current SQL universe plus retained raw devices absent from that universe."""
    hierarchy = descriptor.get("group_hierarchy", {})
    rows = deepcopy(descriptor["devices"])
    raw_ids = {row["device_id"] for row in rows}
    if hierarchy.get("available"):
        sql = _object(_real(directory, "metadata/sql_inventory.json"))
        if sql.get("snapshot_id") != hierarchy.get("snapshot_id"):
            raise ExportError("The SQL snapshot changed during RD workspace preparation.")
        matched = {row.get("sql_device_id") for row in rows if row.get("current_sql_present") is True}
        for device in sql["devices"]:
            if device["device_id"] not in matched and device["device_id"] not in raw_ids:
                rows.append({"device_id": device["device_id"], "device_name": device.get("device_name", ""),
                             "model": device.get("model", ""), "record_count": 0})
        extended = {**descriptor, "devices": rows, "device_count": len(rows)}
        rows = _group_catalog(directory, extended, descriptor["customer_identity"])["devices"]
        sql_by_id = {row["device_id"]: row for row in sql["devices"]}
    else:
        sql_by_id = {}
    inventory = []
    fields = ("device_id", "device_name", "model", "sql_device_id", "current_sql_device_name",
              "current_sql_present", "inventory_status", "inventory_status_label", "group_ids",
              "group_names", "group_paths", "group_path", "group_hierarchy_status",
              "historical_group_name", "unenrolled_at_utc", "inventory_warning")
    for row in rows:
        item = {key: row.get(key) for key in fields}
        sql_row = sql_by_id.get(row.get("sql_device_id"), {})
        item.update(has_raw_dynamic_data=row["device_id"] in raw_ids,
                    raw_record_count=row.get("record_count", 0), raw_csv_path=row.get("relative_path"),
                    sql_node_id=sql_row.get("node_id"), sql_model=sql_row.get("model"),
                    sql_registered_at=sql_row.get("registered_at_sql"), sql_last_update=sql_row.get("last_update_sql"),
                    sql_state_id=sql_row.get("state_id"), sql_state_name=sql_row.get("state_name"),
                    sql_snapshot_id=hierarchy.get("snapshot_id"), observed_at_utc=hierarchy.get("observed_at_utc"))
        inventory.append(item)
    return {"schema_version": 1, "available": hierarchy.get("available") is True,
            "customer_identity": descriptor["customer_identity"], "customer_name": descriptor["customer_name"],
            "sql_snapshot_id": hierarchy.get("snapshot_id"), "observed_at_utc": hierarchy.get("observed_at_utc"),
            "scope": "Current SQL inventory plus retained raw-export devices; current paths are not historical membership.",
            "device_count": len(inventory), "raw_device_count": descriptor["device_count"],
            "sql_device_count": hierarchy.get("sql_device_count"), "devices": inventory,
            "limitations": ["SQL-only devices have no invented raw CSV or historical health readings.",
                            "SQL register/update values retain their source timezone semantics; no UTC conversion is assumed.",
                            "Absence from MongoDB does not establish unenrollment. Unenrollment dates remain unknown."]}


def _current_summary(output: Path, stage: Path, context: dict, descriptor: dict, inventory: dict) -> None:
    source = _real(output, "device_summary.csv")
    if source.is_file():
        with source.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fields, rows = list(reader.fieldnames or []), list(reader)
    else:
        rows = [{"device_id": row["device_id"]} for row in context.get("devices", [])]
        fields = ["device_id"]
    metadata = {row["device_id"]: row for row in inventory["devices"]}
    additions = ["current_sql_present", "inventory_status", "current_sql_device_name", "current_group_ids",
                 "current_group_names", "current_group_paths", "current_group_path", "current_sql_snapshot_id",
                 "current_sql_observed_at_utc", "unenrolled_at_utc"]
    hierarchy = descriptor.get("group_hierarchy", {})
    for row in rows:
        device = metadata.get(row.get("device_id"), {})
        row.update(current_sql_present=device.get("current_sql_present"), inventory_status=device.get("inventory_status"),
                   current_sql_device_name=device.get("current_sql_device_name"),
                   current_group_ids=device.get("group_ids", []), current_group_names=device.get("group_names", []),
                   current_group_paths=device.get("group_paths", []), current_group_path=device.get("group_path", ""),
                   current_sql_snapshot_id=hierarchy.get("snapshot_id"),
                   current_sql_observed_at_utc=hierarchy.get("observed_at_utc"), unenrolled_at_utc=None)
    _csv(stage / "device_summary_current.csv", rows, list(dict.fromkeys(fields + additions)))


def _package(directory: Path, output: Path, stage: Path, identity: str, name: str,
             manifest: dict, context: dict, tell: Callable[[str], None]) -> tuple[dict, str, bool]:
    from .pm_export import enrich_device_catalog, existing_device_catalog, export_device_csvs
    source = None
    for folder, catalog in ((output, "rd_export.json"), (_real(directory, "PM"), "pm_export.json")):
        catalog_path = _real(folder, catalog)
        if catalog_path.is_file():
            header = _object(catalog_path)
            if header.get("customer_identity") != identity:
                raise ExportError("An existing raw-data workspace belongs to another customer.")
            if header.get("run_id") == manifest["run_id"]:
                descriptor = existing_device_catalog(directory, identity, analysis_context=context,
                                                     output_dir=folder, catalog_name=catalog)
                source = folder
                break
    if source is None:
        tell("Building RD raw CSVs from the verified local export; no source query will run.")
        descriptor = export_device_csvs(directory, identity, name, output_dir=stage, progress=tell)
        descriptor = enrich_device_catalog(directory, descriptor, identity, analysis_context=context)
        return descriptor, "local_raw_export", False
    if source == output:
        return descriptor, "existing_publish", True
    tell("Copying the verified raw CSV package into publish for portable RD downloads.")
    for relative in [row["relative_path"] for row in descriptor["devices"]] + list(RAW_SUPPORT):
        path = _real(source, relative)
        target = _real(stage, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        if file_hash(path) != file_hash(target):
            raise ExportError("A copied raw package file changed; RD refresh was stopped.")
    return descriptor, "verified_pm_copy", False


def refresh_publish_workspace(customer_dir: Path, customer_identity: str, customer_name: str,
                              progress: Callable[[str], None] | None = print, *,
                              analysis_context: dict | None = None) -> dict:
    """Refresh RD HTML/current sidecars while preserving historical diagnostics and PM."""
    from .dashboard import DASHBOARD_VERSION, render_rd_dashboard
    directory = Path(customer_dir).absolute()
    if directory.resolve() != directory:
        raise ExportError("The RD customer directory must be a real folder without aliases.")
    tell = progress or (lambda _: None)
    output = _real(directory, "publish")
    with customer_lock(directory):
        manifest_path = _real(directory, "export_manifest.json")
        manifest, binding = _object(manifest_path), _object(_real(directory, "customer.json"))
        if manifest.get("customer_identity") != customer_identity or binding.get("customer_identity") != customer_identity:
            raise ExportError("The RD export or customer-folder binding belongs to another customer.")
        manifest_sha = file_hash(manifest_path)
        output.mkdir(parents=True, exist_ok=True)
        if analysis_context is None:
            context, available = _read_context(directory, manifest, customer_identity, customer_name)
        else:
            if (analysis_context.get("customer_identity") != customer_identity
                    or not _same_window(analysis_context.get("window"), manifest)
                    or analysis_context.get("summary", {}).get("records_used") != manifest.get("row_count")):
                raise ExportError("The supplied RD analysis does not match the current customer export.")
            context, available = dict(analysis_context), True
        analysis_path = _real(output, "analysis.json")
        analysis_sha = file_hash(analysis_path) if analysis_path.is_file() else None
        sql_path = _real(directory, "metadata/sql_inventory.json")
        sql_sha = file_hash(sql_path) if sql_path.is_file() else None
        stage = Path(tempfile.mkdtemp(prefix=".pm-stage-rd-", dir=directory)).absolute()
        backup = None
        try:
            descriptor, package_source, raw_reused = _package(directory, output, stage, customer_identity,
                                                            customer_name, manifest, context, tell)
            descriptor = _group_catalog(directory, descriptor, customer_identity)
            context = _catalog_context(context, descriptor)
            inventory = _current_inventory(directory, descriptor)
            write_json(stage / "current_inventory.json", inventory)
            inventory_fields = list(inventory["devices"][0]) if inventory["devices"] else ["device_id", "current_sql_present", "group_paths"]
            _csv(stage / "current_inventory.csv", inventory["devices"], inventory_fields)
            _current_summary(output, stage, context, descriptor, inventory)
            _write_group_evidence(stage, descriptor)
            connection_files = _write_connection_evidence(directory, stage, context, customer_identity,
                                                           source_manifest_sha256=descriptor["manifest_sha256"])
            mongo_files = _write_mongodb_evidence(directory, stage, context, customer_identity)
            ai_files = write_ai_evidence(directory, stage, context, customer_identity)
            context["pm_raw_export"], context["pm_context_available"] = descriptor, available
            diagnostic_files = [name for name in EVIDENCE_FILES if _real(output, name).is_file()]
            context["pm_available_evidence"] = diagnostic_files + list(GROUP_EVIDENCE_FILES) + connection_files + mongo_files + ai_files + list(RD_FILES) + (["analysis.json"] if analysis_sha else [])
            binding = {"customer_identity": customer_identity, "customer_name": customer_name,
                       "export_run_id": manifest["run_id"], "source_manifest_sha256": manifest_sha,
                       "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                       "analysis_generated_at_utc": context.get("generated_at_utc"), "source_analysis_sha256": analysis_sha,
                       "sql_snapshot_id": descriptor.get("group_hierarchy", {}).get("snapshot_id"),
                       "sql_inventory_sha256": sql_sha,
                       "mongodb_snapshot_id": context.get("mongodb_comparison", {}).get("snapshot_id"),
                       "static_occurrence_run_id": context["static_occurrences"].get("export_run_id"),
                       "static_manifest_sha256": context["static_occurrences"].get("static_manifest_sha256")}
            write_json(stage / "rd_context.json", {"schema_version": 1, "audience": "rd_internal", "binding": binding,
                "scope": "Current inventory and latest Mongo comparison overlaid on saved historical diagnostics; canonical analysis.json is unchanged.",
                "devices": descriptor["devices"], "group_hierarchy": descriptor.get("group_hierarchy", {}),
                "mongodb_comparison": context.get("mongodb_comparison", {"available": False})})
            write_json(stage / "rd_export.json", descriptor)
            html = render_rd_dashboard(context, descriptor).encode("utf-8")
            write_bytes(stage / "report.html", html)
            write_bytes(stage / "index.html", html)
            versions = stage_dashboard_versions(output, stage, html, DASHBOARD_VERSION, binding)
            write_json(stage / "rd_workspace_manifest.json", {"schema_version": 1, "audience": "rd_internal", **binding,
                "generated_at_utc": utc_text(datetime.now(timezone.utc)), "analysis_context_available": available,
                "device_count": descriptor["device_count"], "total_records": descriptor["total_records"],
                "current_inventory_device_count": inventory["device_count"], "raw_package_source": package_source,
                "raw_package_reused_in_place": raw_reused, "source_queries_executed": False,
                "archive_sha256": descriptor["archive_sha256"], "connection_evidence_files": connection_files,
                "dashboard_version": DASHBOARD_VERSION, "versioned_html": versions["versioned_html"],
                "dashboard_version_catalog": versions["version_catalog"],
                "owned_files": list(RD_FILES) + list(GROUP_EVIDENCE_FILES) + list(CONNECTION_EVIDENCE_FILES) + mongo_files + versions["install_files"]})
            write_bytes(stage / "README_RD.md", (
                f"# {customer_name} internal RD workspace\n\nOpen index.html or report.html in Chrome or Edge. "
                "Copy this entire publish folder, preserving its subfolders, for offline use.\n\n"
                f"Compare named releases with index_V*.html; the current release is {versions['versioned_html']}. "
                "Older HTML keeps its embedded chart data. Its relative download links use adjacent workspace files and may reflect later refreshes. "
                "The current named release refreshes together with index.html; dashboard_versions.json records hashes and source bindings.\n\n"
                "- analysis.json and existing diagnostic CSV/JSON files: canonical saved historical evidence.\n"
                "- rd_context.json: bound current inventory/Mongo overlay, separate from historical observations.\n"
                "- current_inventory.csv / .json: all current SQL devices plus retained devices absent from SQL; SQL-only devices have no invented raw readings.\n"
                "- device_summary_current.csv: historical device summary with additional current SQL/path columns.\n"
                "- groups.csv, group_relationships.csv, device_group_memberships.csv, devices_with_groups.csv, group_hierarchy.json: current group graph and raw-device mapping.\n"
                "- mongodb_comparison.csv / .json, when available: latest stored Mongo metrics versus latest retained export readings. Stored values can be old; this is not a full change history.\n"
                "- device_connection_events.csv / .jsonl / _quality.json: retained EventId 2100 device-to-IoT Hub events for the frozen export. Connectivity opens on the full raw window; lastUpdate is Function processing time, separate from log time, device msgTimestamp and peripheral isOnline. Repeated states are preserved; sampling can omit events.\n"
                "- static_occurrences_v1_5_1.json / _quality.json and static_data_occurrences_v1_5_1.csv: every retained Static Data occurrence, including duplicates, with frozen supplement binding and source references. Separate Dynamic/Static tracks show arrivals without changing the V1.5 connectivity model.\n"
                "- raw_dynamic_data/: verified per-device raw CSVs, catalog, dictionary and provenance; systemUpTime is seconds.\n"
                "- pm_raw_dynamic_data.zip: unchanged shared raw-data bundle; its compatibility filename does not change the RD audience.\n"
                "- rd_export.json / rd_workspace_manifest.json: file checksums, run/window and source snapshot bindings.\n\n"
                "Current SQL membership does not establish membership at each historical reading. Missing Mongo documents do not mean unenrolled. "
                "Unenrollment dates are not inferred. Sampling, missing telemetry and conflicting connection-state logs remain explicit limitations.\n\n"
                "Refresh locally with python main.py refresh-publish after updating saved sources. This command makes no database or Azure query. "
                "Connection settings are excluded from this folder.\n").encode("utf-8"))
            if file_hash(manifest_path) != manifest_sha or (file_hash(sql_path) if sql_path.is_file() else None) != sql_sha:
                raise ExportError("An RD source manifest or SQL snapshot changed during preparation; no output was replaced.")
            if analysis_path.is_file() and file_hash(analysis_path) != analysis_sha:
                raise ExportError("Canonical analysis changed during RD preparation; no output was replaced.")
            _verify_static_occurrence_source(directory, context)
            names = list(RD_FILES) + list(GROUP_EVIDENCE_FILES) + list(CONNECTION_EVIDENCE_FILES) + list(MONGODB_EVIDENCE_FILES) + versions["install_files"]
            if not raw_reused:
                names += ["raw_dynamic_data", "pm_raw_dynamic_data.zip"]
            for name in names:
                target = _real(output, name)
                if target.exists() and (target.is_dir() != (name == "raw_dynamic_data")):
                    raise ExportError("An RD output target has an unexpected file type; refresh was stopped.")
            history = _real(directory, "manifests")
            backup = _real(history, "RD-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8])
            backup.mkdir(parents=True)
            old, installed = [], []
            try:
                for name in names:
                    target = output / name
                    if target.exists():
                        target.replace(backup / name)
                        old.append(name)
                    if (stage / name).exists():
                        (stage / name).replace(target)
                        installed.append(name)
            except BaseException:
                for name in reversed(installed):
                    (output / name).replace(stage / name)
                for name in reversed(old):
                    (backup / name).replace(output / name)
                raise
        finally:
            _remove_owned_stage(stage, directory)
        tell(f"Internal RD workspace ready: {output / 'index.html'}")
        return {**descriptor, "workspace_path": str(output), "index_html": str(output / "index.html"),
                "versioned_html": str(output / versions["versioned_html"]),
                "report_html": str(output / "report.html"), "analysis_context_available": available,
                "previous_workspace": str(backup), "current_inventory_device_count": inventory["device_count"]}
