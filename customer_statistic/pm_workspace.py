"""Build a portable PM workspace from the current local customer export."""

from __future__ import annotations

from datetime import datetime, timezone
import csv
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Callable
import uuid

from .exporter import ExportError, customer_lock, file_hash, safe_path, write_bytes, write_json
from .queries import parse_utc, utc_text
from .ai_workspace import AI_FILES, write_ai_evidence
from .dashboard_versions import stage_dashboard_versions


CONNECTION_EVIDENCE_FILES = (
    "device_connection_events.csv", "device_connection_events.jsonl",
    "device_connection_events_quality.json",
    "connectivity_evidence_v1_5.json", "connectivity_evidence_v1_5_quality.json",
    "connectivity_dynamic_evidence_v1_5.csv",
    "static_occurrences_v1_5_1.json", "static_occurrences_v1_5_1_quality.json",
    "static_data_occurrences_v1_5_1.csv",
)


def _write_connection_evidence(customer_dir: Path, stage: Path, context: dict, identity: str,
                               *, source_manifest_sha256: str) -> list[str]:
    """Refresh bound connection evidence and all saved telemetry occurrence inputs."""
    from .connection_history import build_connection_history, write_connection_history
    from .connectivity_evidence import build_connectivity_evidence, write_connectivity_evidence
    from .static_occurrences import build_static_occurrences, write_static_occurrences

    context.pop("connection_history", None)
    context.pop("connectivity_evidence", None)
    context.pop("static_occurrences", None)
    history = build_connection_history(customer_dir, identity)
    if history.get("source_manifest_sha256") != source_manifest_sha256:
        raise ExportError("Connection history and the raw-data catalog belong to different source manifests.")
    context["connection_history"] = history
    evidence = build_connectivity_evidence(customer_dir, identity, connection_history=history)
    if evidence.get("source_manifest_sha256") != source_manifest_sha256:
        raise ExportError("Combined connectivity evidence and the raw-data catalog use different source manifests.")
    context["connectivity_evidence"] = evidence
    static = build_static_occurrences(customer_dir, identity,
                                      expected_parent_manifest_sha256=source_manifest_sha256)
    context["static_occurrences"] = static
    return (write_connection_history(stage, history) + write_connectivity_evidence(stage, evidence)
            + write_static_occurrences(stage, static))


def _verify_static_occurrence_source(customer_dir: Path, context: dict) -> None:
    path = safe_path(customer_dir, "static_manifest.json")
    actual = file_hash(path) if path.is_file() else None
    if actual != context.get("static_occurrences", {}).get("static_manifest_sha256"):
        raise ExportError("The static occurrence manifest changed during preparation; no workspace was replaced.")


EVIDENCE_FILES = (
    "device_summary.csv", "peripheral_incidents.csv", "connection_incidents.csv",
    "device_period_metrics.csv", "peripheral_incidents_full_window.csv", "connection_incidents_full_window.csv",
    "count_reduction_candidates.csv", "recommended_actions.csv",
    "field_catalog.csv", "requirements_assessment.csv", "requirements_assessment.json",
    "device_status_changes.csv", "device_status_observations.csv",
    "device_status_quality.json", "data_quality.json", "report.md",
    "device_inventory.csv", "device_inventory.json", "static_field_catalog.csv",
    "device_criterion_events.csv", "device_criterion_quality.json",
    "criteria_template_policy.json",
    "health_consecutive_replay.csv", "health_consecutive_replay_quality.json",
    "key_provisioning.csv", "key_provisioning_quality.json",
    "reboot_events.csv", "reboot_quality.json",
)

GROUP_EVIDENCE_FILES = (
    "groups.csv", "group_relationships.csv", "device_group_memberships.csv",
    "devices_with_groups.csv", "group_hierarchy.json",
)
MONGODB_EVIDENCE_FILES = ("mongodb_comparison.json", "mongodb_comparison.csv")
GROUP_DEVICE_FIELDS = (
    "group_ids", "group_names", "group_paths", "group_path", "group_path_entries", "group_ancestor_ids",
    "group_hierarchy_status", "group_membership_scope", "group_membership_observed_at_utc",
    "inventory_status", "inventory_status_label", "current_sql_present", "sql_device_id",
    "current_sql_device_name", "sql_state_id", "sql_model_id", "unenrolled_at_utc",
    "sql_registered_at", "registered_at_sql", "sql_registered_at_timezone",
    "historical_group_name", "historical_group_note", "inventory_warning", "sql_device_id_case_normalized",
)


def _write_mongodb_evidence(customer_dir: Path, stage: Path, context: dict, identity: str) -> list[str]:
    """Copy only a bound latest-value comparison; raw Mongo payload stays private."""
    from .mongodb_inventory import load_mongodb_comparison

    context.pop("mongodb_comparison", None)
    try:
        comparison = load_mongodb_comparison(customer_dir, identity)
    except ExportError:
        context["mongodb_comparison"] = {
            "available": False,
            "note": "The saved MongoDB comparison no longer matches the verified source files. Run sync-mongodb to rebuild it.",
        }
        return []
    if comparison is None:
        return []
    context["mongodb_comparison"] = comparison
    names = list(MONGODB_EVIDENCE_FILES)
    for name in names:
        shutil.copy2(safe_path(customer_dir, "metadata/" + name), stage / name)
    return names


def _group_catalog(customer_dir: Path, descriptor: dict, identity: str) -> dict:
    from .group_hierarchy import enrich_group_catalog
    return enrich_group_catalog(customer_dir, descriptor, identity)


def _write_group_evidence(stage: Path, descriptor: dict) -> None:
    """Export current SQL mapping separately from immutable historical raw CSVs."""
    hierarchy = descriptor.get("group_hierarchy", {})
    groups = hierarchy.get("groups", [])
    by_id = {row["group_id"]: row for row in groups}
    observed = hierarchy.get("observed_at_utc")
    snapshot = hierarchy.get("snapshot_id")
    write_json(stage / "group_hierarchy.json", hierarchy)

    def text(value):
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    def save(name: str, columns: list[str], rows: list[dict]):
        with (stage / name).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: text(row.get(key)) for key in columns})

    group_rows = [{**row, "sql_snapshot_id": snapshot, "sql_snapshot_observed_at_utc": observed} for row in groups]
    save("groups.csv", ["group_id", "group_name", "parent_group_ids", "paths", "hierarchy_status",
                        "raw_device_count", "raw_descendant_device_count", "sql_device_count", "sql_descendant_device_count",
                        "sql_snapshot_id", "sql_snapshot_observed_at_utc"], group_rows)
    edges = [{**row, "parent_group_name": by_id.get(row["parent_group_id"], {}).get("group_name", ""),
              "child_group_name": by_id.get(row["child_group_id"], {}).get("group_name", ""),
              "sql_snapshot_id": snapshot, "sql_snapshot_observed_at_utc": observed}
             for row in hierarchy.get("edges", [])]
    save("group_relationships.csv", ["parent_group_id", "parent_group_name", "child_group_id", "child_group_name",
                                     "sql_snapshot_id", "sql_snapshot_observed_at_utc"], edges)
    memberships, devices = [], []
    for device in descriptor.get("devices", []):
        base = {"device_id": device["device_id"], "device_name": device.get("device_name", ""),
                "sql_device_id": device.get("sql_device_id"), "current_sql_device_name": device.get("current_sql_device_name"),
                "sql_registered_at": device.get("sql_registered_at"),
                "sql_registered_at_timezone": device.get("sql_registered_at_timezone"),
                "inventory_status": device.get("inventory_status"), "inventory_status_label": device.get("inventory_status_label"),
                "current_sql_present": device.get("current_sql_present"), "historical_group_name": device.get("historical_group_name", ""),
                "unenrolled_at_utc": device.get("unenrolled_at_utc"),
                "sql_snapshot_id": snapshot, "sql_snapshot_observed_at_utc": observed}
        devices.append({**base, "group_ids": device.get("group_ids", []), "group_names": device.get("group_names", []),
                        "group_paths": device.get("group_paths", []), "group_path": device.get("group_path", ""),
                        "record_count": device.get("record_count"), "raw_csv_path": device.get("relative_path")})
        entries = device.get("group_path_entries", [])
        ids = device.get("group_ids", [])
        for group_id in ids or [None]:
            paths = [entry.get("path", "") for entry in entries if entry.get("group_id") == group_id]
            if not paths and group_id in by_id:
                paths = by_id[group_id].get("paths", [])
            for path in paths or [""]:
                memberships.append({**base, "group_id": group_id,
                                    "group_name": by_id.get(group_id, {}).get("group_name", ""),
                                    "group_path": path, "group_hierarchy_status": device.get("group_hierarchy_status")})
    save("device_group_memberships.csv", ["device_id", "sql_device_id", "device_name", "group_id", "group_name", "group_path",
                                          "group_hierarchy_status", "inventory_status", "inventory_status_label", "current_sql_present",
                                          "historical_group_name", "sql_registered_at", "sql_registered_at_timezone", "unenrolled_at_utc", "sql_snapshot_id", "sql_snapshot_observed_at_utc"], memberships)
    save("devices_with_groups.csv", ["device_id", "device_name", "sql_device_id", "current_sql_device_name", "group_ids", "group_names",
                                     "group_paths", "group_path", "inventory_status", "inventory_status_label", "current_sql_present",
                                     "historical_group_name", "sql_registered_at", "sql_registered_at_timezone", "unenrolled_at_utc", "record_count", "raw_csv_path",
                                     "sql_snapshot_id", "sql_snapshot_observed_at_utc"], devices)


def _catalog_context(context: dict, descriptor: dict) -> dict:
    """Overlay fresh bound inventory fields without changing health observations."""
    from .pm_export import METADATA_FIELDS, SNAPSHOT_FIELDS

    result = dict(context)
    inventory = {row["device_id"]: row for row in descriptor.get("devices", []) if isinstance(row, dict) and row.get("device_id")}
    devices = []
    for row in context.get("devices", []):
        if not isinstance(row, dict):
            continue
        item = dict(row)
        metadata = inventory.get(row.get("device_id"))
        if metadata:
            for field in (*METADATA_FIELDS, *SNAPSHOT_FIELDS, "metadata_source", "metadata_sources", *GROUP_DEVICE_FIELDS):
                if field in metadata:
                    item[field] = metadata[field]
        devices.append(item)
    result["devices"] = devices
    return result


def _write_pm_readme(stage: Path, descriptor: dict, customer_name: str, has_context: bool,
                     previous_output: Path | None = None) -> None:
    from .pm_readme import render_pm_readme
    names = {"README.md", "workspace_manifest.json"}
    if previous_output is not None:
        names.update(path.relative_to(previous_output).as_posix()
                     for path in previous_output.rglob("*") if path.is_file())
        for name in (*CONNECTION_EVIDENCE_FILES, *MONGODB_EVIDENCE_FILES, *AI_FILES):
            if not (stage / name).is_file():
                names.discard(name)
    names.update(path.relative_to(stage).as_posix() for path in stage.rglob("*") if path.is_file())
    text = render_pm_readme(customer_name, descriptor, available_files=sorted(names),
                            analysis_context_available=has_context)
    text += ("\nNamed dashboard releases (index_V*.html) let you compare UI versions. Older releases retain "
             "their embedded chart data; their relative download links use adjacent workspace evidence and may reflect "
             "later refreshes. The current named release refreshes with index.html. dashboard_versions.json records "
             "version hashes and source bindings. Keep this complete folder for offline use.\n")
    write_bytes(stage / "README.md", text.encode("utf-8"))


class _DashboardData(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.parts: list[str] = []
        self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "report-data":
            self.active = True
            self.count += 1

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def _analysis_header(path: Path) -> dict:
    """Read generated top-level provenance without loading a large observation ledger."""
    with path.open(encoding="utf-8-sig") as handle:
        prefix = handle.read(65536)
    decoder = json.JSONDecoder()
    header = {}
    for key in ("customer_identity", "customer_name", "generated_at_utc", "export_status", "window", "summary"):
        match = re.search(r'^  "' + key + r'"\s*:\s*', prefix, re.MULTILINE)
        if match:
            try:
                header[key], _ = decoder.raw_decode(prefix, match.end())
            except ValueError:
                pass
    return header


def _same_window(window: object, manifest: dict) -> bool:
    if not isinstance(window, dict):
        return False
    try:
        return all(parse_utc(window[key]) == parse_utc(manifest[key]) for key in ("start_utc", "end_utc"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def _read_context(customer_dir: Path, manifest: dict, identity: str, name: str) -> tuple[dict, bool]:
    """Reuse only a matching saved dashboard; otherwise show a raw-data-only workspace."""
    publish = safe_path(customer_dir, "publish")
    analysis_path = safe_path(publish, "analysis.json")
    report_path = safe_path(publish, "report.html")
    if analysis_path.is_file() and report_path.is_file():
        try:
            header = _analysis_header(analysis_path)
            if header.get("customer_identity") != identity or not _same_window(header.get("window"), manifest):
                raise ValueError("Analysis context belongs to another customer or window.")
            parsed = _DashboardData()
            with report_path.open(encoding="utf-8-sig") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), ""):
                    parsed.feed(chunk)
            parsed.close()
            if parsed.count != 1:
                raise ValueError("Expected exactly one saved dashboard data block.")
            result = json.loads("".join(parsed.parts))
            if (not isinstance(result, dict) or not _same_window(result.get("window"), manifest)
                    or result.get("generated_at_utc") != header.get("generated_at_utc")
                    or result.get("summary", {}).get("records_used") != manifest.get("row_count")):
                raise ValueError("Saved dashboard context does not match the current export.")
            result["customer_identity"] = identity
            result["customer_name"] = name
            return result, True
        except (ValueError, OSError, TypeError, AttributeError):
            # Raw data remains usable even when old derived analysis cannot be reused.
            pass
    return {
        "customer_identity": identity, "customer_name": name,
        "generated_at_utc": utc_text(datetime.now(timezone.utc)),
        "export_status": "partial",  # Derived health context is unavailable, not fabricated.
        "window": {"start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                   "report_start_utc": None, "baseline_start_utc": None, "baseline_end_utc": None},
        "summary": {"records_used": manifest.get("row_count", 0)},
        "data_quality": {"warnings": ["Matching saved health-analysis context is unavailable. Raw CSVs remain available for PM analysis."]},
        "devices": [], "action_candidates": [], "requirements_assessment": [],
        "limitations": ["This workspace contains retained raw observations. They do not prove complete device reporting or physical availability."],
    }, False


def _remove_owned_stage(stage: Path, customer_dir: Path):
    resolved = stage.resolve()
    if (resolved.parent != customer_dir.resolve() or not stage.name.startswith(".pm-stage-")
            or resolved != stage.absolute()):
        raise ExportError("Refusing to clean a PM staging path outside the customer folder.")
    if stage.exists():
        shutil.rmtree(stage)


def build_pm_workspace(customer_dir: Path, customer_identity: str, customer_name: str,
                       progress: Callable[[str], None] | None = print) -> dict:
    """Produce PM/index.html, one raw CSV per device, and a raw-data ZIP offline."""
    from .dashboard import DASHBOARD_VERSION, render_pm_dashboard
    from .pm_export import enrich_device_catalog, export_device_csvs

    customer_dir = Path(customer_dir).resolve()
    tell = progress or (lambda _: None)
    manifest_path = safe_path(customer_dir, "export_manifest.json")
    if not manifest_path.is_file():
        raise ExportError("No local customer export exists. Download the data before building the PM workspace.")
    with customer_lock(customer_dir):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if manifest.get("customer_identity") != customer_identity:
            raise ExportError("The saved customer export belongs to another identity.")
        binding_path = safe_path(customer_dir, "customer.json")
        if binding_path.exists() and json.loads(binding_path.read_text(encoding="utf-8-sig")).get("customer_identity") != customer_identity:
            raise ExportError("The customer-folder binding does not match this customer.")
        output = safe_path(customer_dir, "PM")
        if output != customer_dir / "PM":
            raise ExportError("PM must be a real folder inside this customer, without aliases to other output.")
        if output.exists() and not output.is_dir():
            raise ExportError("PM already exists as a file. Preserve that file before creating the PM workspace folder.")
        archive_root = safe_path(customer_dir, "manifests")
        if archive_root != customer_dir / "manifests":
            raise ExportError("PM history must use the real manifests folder, without aliases into other output.")
        tell("Preparing a PM workspace from the saved export; no Azure query is needed.")
        context, has_context = _read_context(customer_dir, manifest, customer_identity, customer_name)
        stage = Path(tempfile.mkdtemp(prefix=".pm-stage-", dir=customer_dir)).resolve()
        backup = None
        try:
            descriptor = export_device_csvs(customer_dir, customer_identity, customer_name,
                                            progress=tell, output_dir=stage)
            descriptor = enrich_device_catalog(customer_dir, descriptor, customer_identity, analysis_context=context)
            descriptor = _group_catalog(customer_dir, descriptor, customer_identity)
            context = _catalog_context(context, descriptor)
            if (descriptor.get("run_id") != manifest.get("run_id")
                    or descriptor.get("customer_identity") != customer_identity
                    or not _same_window(descriptor, manifest)
                    or descriptor.get("total_records") != manifest.get("row_count")
                    or descriptor.get("device_count") != len(descriptor.get("devices", []))):
                raise ExportError("The PM CSV catalog does not match the current export run.")
            for device in descriptor["devices"]:
                csv_path = safe_path(stage, device["relative_path"])
                if not csv_path.is_file() or csv_path.suffix.lower() != ".csv":
                    raise ExportError("The PM device catalog references a missing CSV file.")
            # Only this compact, already-reviewed dashboard context is embedded/copied;
            # the potentially very large full state-observation JSON stays in publish.
            context["pm_raw_export"] = descriptor
            context["pm_context_available"] = has_context
            copied = []
            if has_context:
                for name in EVIDENCE_FILES:
                    source = safe_path(customer_dir, "publish/" + name)
                    if source.is_file():
                        shutil.copy2(source, stage / name)
                        copied.append(name)
            _write_group_evidence(stage, descriptor)
            connection_files = _write_connection_evidence(customer_dir, stage, context, customer_identity,
                                                           source_manifest_sha256=descriptor["manifest_sha256"])
            mongo_files = _write_mongodb_evidence(customer_dir, stage, context, customer_identity)
            ai_files = write_ai_evidence(customer_dir, stage, context, customer_identity)
            context["pm_available_evidence"] = copied + list(GROUP_EVIDENCE_FILES) + connection_files + mongo_files + ai_files + ["analysis.json"]
            write_json(stage / "analysis.json", context)
            write_json(stage / "pm_export.json", descriptor)
            html = render_pm_dashboard(context, descriptor).encode("utf-8")
            write_bytes(stage / "index.html", html)
            versions = stage_dashboard_versions(output, stage, html, DASHBOARD_VERSION, {
                "customer_identity": customer_identity, "export_run_id": manifest["run_id"],
                "source_manifest_sha256": descriptor["manifest_sha256"],
                "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                "static_manifest_sha256": context["static_occurrences"].get("static_manifest_sha256"),
            }, carry_forward=True)
            _write_pm_readme(stage, descriptor, customer_name, has_context)
            write_json(stage / "workspace_manifest.json", {
                "schema_version": 1, "customer_identity": customer_identity, "customer_name": customer_name,
                "run_id": manifest["run_id"], "generated_at_utc": utc_text(datetime.now(timezone.utc)),
                "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                "total_records": descriptor["total_records"], "device_count": descriptor["device_count"],
                "analysis_context_available": has_context, "copied_evidence_files": copied,
                "connection_evidence_files": connection_files,
                "dashboard_version": DASHBOARD_VERSION, "versioned_html": versions["versioned_html"],
                "dashboard_version_catalog": versions["version_catalog"],
                "static_occurrence_run_id": context["static_occurrences"].get("export_run_id"),
                "static_manifest_sha256": context["static_occurrences"].get("static_manifest_sha256"),
                "source_manifest_sha256": file_hash(manifest_path),
                "source_queries_executed": False,
                "sql_group_snapshot_id": descriptor.get("group_hierarchy", {}).get("snapshot_id"),
                "mongodb_snapshot_id": context.get("mongodb_comparison", {}).get("snapshot_id"),
                "ai_facts_sha256": context.get("ai_summary", {}).get("facts_sha256"),
            })
            if file_hash(manifest_path) != descriptor["manifest_sha256"]:
                raise ExportError("The source export changed during PM preparation; no workspace was replaced.")
            _verify_static_occurrence_source(customer_dir, context)
            try:
                if output.exists():
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    backup = safe_path(customer_dir, f"manifests/PM-{stamp}-{uuid.uuid4().hex[:8]}")
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    output.rename(backup)
                stage.rename(output)
            except BaseException:
                if backup is not None and backup.exists() and not output.exists():
                    backup.rename(output)
                raise
        finally:
            _remove_owned_stage(stage, customer_dir)
        tell(f"PM workspace ready: {output / 'index.html'}")
        return {**descriptor, "workspace_path": str(output), "index_html": str(output / "index.html"),
                "versioned_html": str(output / versions["versioned_html"]),
                "analysis_context_available": has_context, "previous_workspace": str(backup) if backup else None}


def refresh_pm_workspace(customer_dir: Path, customer_identity: str, customer_name: str,
                         progress: Callable[[str], None] | None = print) -> dict:
    """Refresh HTML/catalog metadata while leaving every raw CSV and ZIP unchanged.

    Existing raw artifacts must still match their recorded size/hash and current
    manifest. Use build_pm_workspace only when the raw package needs rebuilding.
    """
    from .dashboard import DASHBOARD_VERSION, render_pm_dashboard
    from .pm_export import existing_device_catalog

    directory = Path(customer_dir).resolve()
    tell = progress or (lambda _: None)
    output = safe_path(directory, "PM")
    if output != directory / "PM" or not output.is_dir():
        raise ExportError("Build the customer PM raw package before refreshing its HTML.")
    with customer_lock(directory):
        manifest_path = safe_path(directory, "export_manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        context, has_context = _read_context(directory, manifest, customer_identity, customer_name)
        tell("Verifying existing per-device CSVs and archive; no raw-data export will run.")
        descriptor = existing_device_catalog(directory, customer_identity, analysis_context=context)
        descriptor = _group_catalog(directory, descriptor, customer_identity)
        context = _catalog_context(context, descriptor)
        context["pm_raw_export"], context["pm_context_available"] = descriptor, has_context
        stage = Path(tempfile.mkdtemp(prefix=".pm-stage-", dir=directory)).resolve()
        backup = None
        try:
            copied = []
            if has_context:
                for name in EVIDENCE_FILES:
                    source = safe_path(directory, "publish/" + name)
                    if source.is_file():
                        shutil.copy2(source, stage / name)
                        copied.append(name)
            _write_group_evidence(stage, descriptor)
            connection_files = _write_connection_evidence(directory, stage, context, customer_identity,
                                                           source_manifest_sha256=descriptor["manifest_sha256"])
            mongo_files = _write_mongodb_evidence(directory, stage, context, customer_identity)
            ai_files = write_ai_evidence(directory, stage, context, customer_identity)
            context["pm_available_evidence"] = copied + list(GROUP_EVIDENCE_FILES) + connection_files + mongo_files + ai_files + ["analysis.json"]
            write_json(stage / "analysis.json", context)
            write_json(stage / "pm_export.json", descriptor)
            html = render_pm_dashboard(context, descriptor).encode("utf-8")
            write_bytes(stage / "index.html", html)
            versions = stage_dashboard_versions(output, stage, html, DASHBOARD_VERSION, {
                "customer_identity": customer_identity, "export_run_id": manifest["run_id"],
                "source_manifest_sha256": descriptor["manifest_sha256"],
                "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                "static_manifest_sha256": context["static_occurrences"].get("static_manifest_sha256"),
            })
            write_json(stage / "workspace_manifest.json", {
                "schema_version": 1, "customer_identity": customer_identity, "customer_name": customer_name,
                "run_id": manifest["run_id"], "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                "generated_at_utc": utc_text(datetime.now(timezone.utc)),
                "total_records": descriptor["total_records"], "device_count": descriptor["device_count"],
                "analysis_context_available": has_context, "copied_evidence_files": copied,
                "connection_evidence_files": connection_files,
                "dashboard_version": DASHBOARD_VERSION, "versioned_html": versions["versioned_html"],
                "dashboard_version_catalog": versions["version_catalog"],
                "static_occurrence_run_id": context["static_occurrences"].get("export_run_id"),
                "static_manifest_sha256": context["static_occurrences"].get("static_manifest_sha256"),
                "source_manifest_sha256": descriptor["manifest_sha256"], "source_queries_executed": False,
                "raw_csv_package_reused": True,
                "sql_group_snapshot_id": descriptor.get("group_hierarchy", {}).get("snapshot_id"),
                "mongodb_snapshot_id": context.get("mongodb_comparison", {}).get("snapshot_id"),
                "ai_facts_sha256": context.get("ai_summary", {}).get("facts_sha256"),
                "raw_package_metadata_note": "Raw CSVs, archive and archived catalog are unchanged; the workspace catalog joins current bound inventory metadata.",
            })
            if file_hash(manifest_path) != descriptor["manifest_sha256"]:
                raise ExportError("The current export changed during PM HTML preparation; no HTML was replaced.")
            _verify_static_occurrence_source(directory, context)
            _write_pm_readme(stage, descriptor, customer_name, has_context, previous_output=output)
            history = safe_path(directory, "manifests")
            if history != directory / "manifests":
                raise ExportError("PM HTML history must use the real customer manifests folder.")
            backup = safe_path(directory, "manifests/PM-html-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8])
            names = [name for name in copied + list(GROUP_EVIDENCE_FILES) + ["analysis.json", "pm_export.json", "workspace_manifest.json", "README.md"] if (stage / name).is_file()] + list(CONNECTION_EVIDENCE_FILES) + list(MONGODB_EVIDENCE_FILES) + list(AI_FILES) + versions["install_files"] + ["index.html"]
            # Preflight every target before moving any file. CSVs, raw folders,
            # ZIPs and PM-authored notes are never among these owned files.
            for name in names:
                target = output / name
                if target.resolve() != target.absolute() or (target.exists() and not target.is_file()):
                    raise ExportError("A PM HTML/evidence target is an alias or non-file; refresh was stopped.")
            backup.mkdir(parents=True)
            old, installed = [], []
            try:
                for name in names:
                    target = output / name
                    if target.exists():
                        target.replace(backup / name)
                        old.append(name)
                    if (stage / name).is_file():
                        (stage / name).replace(target)
                        installed.append(name)
            except BaseException:
                for name in reversed(installed):
                    target = output / name
                    if target.is_file():
                        target.unlink()
                for name in reversed(old):
                    (backup / name).replace(output / name)
                raise
        finally:
            _remove_owned_stage(stage, directory)
        tell(f"PM HTML and inventory catalog refreshed; original CSVs/ZIP preserved: {output / 'index.html'}")
        return {**descriptor, "workspace_path": str(output), "index_html": str(output / "index.html"),
                "versioned_html": str(output / versions["versioned_html"]),
                "analysis_context_available": has_context, "raw_csv_package_reused": True,
                "previous_workspace": str(backup) if backup else None}

