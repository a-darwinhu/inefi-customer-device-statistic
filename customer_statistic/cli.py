from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from .azure import AzureError, AzureQueryClient
from .config import ConfigError, load_settings
from .integrations import IntegrationError
from .exporter import ExportError, Exporter, customer_lock, initialize_customer, safe_path
from .queries import build_query, parse_utc


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Export retained customer dynamic telemetry and publish local health reports.")
    sub = result.add_subparsers(dest="command", required=True)
    for command in ("init", "check", "query", "export", "export-static", "export-status", "export-criteria", "export-csv", "refresh-pm", "refresh-publish", "sync-sql", "sync-mongodb", "sync-keygen", "sync-peripheral-reference", "analyze", "run", "refresh-requirements", "ai-summary"):
        child = sub.add_parser(command)
        child.add_argument("--customer-identity", help="Override CUSTOMER_IDENTITY for this invocation.")
        child.add_argument("--customer-name", help="Override CUSTOMER_NAME; must be a safe folder name.")
        if command == "check":
            child.add_argument("--live", action="store_true", help="Authenticate and test a small read-only Azure query.")
        if command == "ai-summary":
            child.add_argument("--audience", choices=("pm", "rd"), default="pm", help="Audience for the generated advisory draft; default pm also publishes generated output to PM.")
        if command in {"sync-sql", "sync-mongodb"}:
            child.add_argument("--no-refresh-pm", action="store_true", help="Save the current source snapshot without refreshing the PM workspace.")
            child.add_argument("--no-refresh-publish", action="store_true", help="Save the source snapshot without refreshing an existing internal RD workspace.")
        if command in {"export", "run", "query"}:
            child.add_argument("--days", type=int)
            child.add_argument("--slice-hours", type=float)
            child.add_argument("--start", help="Inclusive ISO timestamp with Z/UTC offset.")
            child.add_argument("--end", help="Exclusive ISO timestamp with Z/UTC offset.")
            child.add_argument("--new-window", action="store_true", help="Archive the previous manifest and start a fresh rolling window.")
        if command == "export-status":
            child.add_argument("--slice-hours", type=float, default=24, help="Initial health-history slice length; default 24 hours with adaptive subdivision.")
            child.add_argument("--new-window", action="store_true", help="Refresh status history for the frozen main window, preserving the prior status export.")
        if command == "export-static":
            child.add_argument("--slice-hours", type=float, default=24, help="Initial static-data slice length; default 24 hours with adaptive subdivision.")
            child.add_argument("--new-window", action="store_true", help="Refresh DataType 0 snapshots for the frozen main window, preserving the prior static export.")
        if command == "export-criteria":
            child.add_argument("--slice-hours", type=float, default=24)
            child.add_argument("--new-window", action="store_true", help="Refresh criterion support logs for the saved main window.")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    root = Path(__file__).resolve().parent.parent
    try:
        overrides = {key: value for key, value in (("CUSTOMER_IDENTITY", args.customer_identity),
                                                  ("CUSTOMER_NAME", args.customer_name)) if value is not None}
        settings = load_settings(root, overrides)
        settings.validate_customer()
        for attribute, minimum, maximum in (("days", 1, 365), ("slice_hours", 1/60, 24)):
            value = getattr(args, attribute, None)
            if value is not None and not minimum <= value <= maximum:
                raise ConfigError(f"--{attribute.replace('_', '-')} must be between {minimum} and {maximum}.")
        if args.command == "check":
            settings.validate_azure()
            print(f"Customer: {settings.customer_name}; identity: {settings.customer_identity}")
            print(f"Output: {settings.customer_dir}")
            print(f"Authentication: {settings.auth_mode}; credentials configured (values hidden).")
            if args.live:
                client = AzureQueryClient(settings)
                client.resolve_application()
                # Validate telemetry table and customer filter without returning device payloads.
                from datetime import timedelta
                end = datetime.now(timezone.utc)
                count = client.query(build_query(settings.customer_identity, end - timedelta(minutes=5), end, count_only=True))
                print(f"Live read-only query succeeded. Retained telemetry records in last 5 minutes: {count[0]['record_count']}.")
            else:
                print("Offline configuration check passed; no Azure API call was made.")
            return 0
        if args.command == "query":
            from datetime import timedelta
            end = parse_utc(args.end) if args.end else datetime.now(timezone.utc)
            start = parse_utc(args.start) if args.start else end - timedelta(days=args.days or settings.days)
            print(build_query(settings.customer_identity, start, end))
            return 0
        directory = initialize_customer(settings)
        if args.command == "init":
            print(f"Initialized {directory}. Add optional metadata to {directory / 'metadata'}.")
            return 0
        if args.command == "sync-keygen":
            from dataclasses import replace
            import hashlib
            from .key_provisioning import SOURCE_RESOURCE, FIELDS, LIMITATIONS, build_keygen_query
            from .exporter import write_json, write_bytes
            from .queries import utc_text
            settings.validate_azure()
            client = AzureQueryClient(replace(settings, app_id="", resource_name=SOURCE_RESOURCE))
            application = client.resolve_application()
            end = datetime.now(timezone.utc)
            start = datetime(1970, 1, 1, tzinfo=timezone.utc)
            query = build_keygen_query(settings.customer_identity, start, end)
            rows = client.query(query)
            if any(not isinstance(row, dict) or set(row) != set(FIELDS) or not str(row.get("device_id", "")).endswith("-"+settings.customer_identity) for row in rows):
                raise ExportError("Key-history response does not match the safe customer aggregate schema.")
            with customer_lock(directory):
                write_json(safe_path(directory, "metadata/key_provisioning.json"), {
                    "schema_version": 1, "customer_identity": settings.customer_identity,
                    "source_resource": SOURCE_RESOURCE, "app_insights_app_id": application,
                    "search_start_utc": utc_text(start), "search_end_utc": utc_text(end),
                    "observed_at_utc": utc_text(end), "status": "complete", "devices": rows,
                    "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
                    "results_sha256": hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
                    "limitations": LIMITATIONS,
                })
                write_bytes(safe_path(directory, "queries/keygen_first_success.kql"), query.encode())
            print(f"Saved retained key-success markers for {len(rows)} device IDs. Run analyze to refresh derived evidence; these are not enrollment dates.")
            return 0
        if args.command == "sync-sql":
            from .sql_inventory import import_sql_inventory
            settings.validate_sql()
            with customer_lock(directory):
                snapshot = import_sql_inventory(settings, progress=print)
            print(f"Current SQL snapshot: {len(snapshot['devices'])} devices, {len(snapshot['groups'])} groups, {len(snapshot['relationships'])} parent-child links.")
            if not args.no_refresh_pm and safe_path(directory, "PM/pm_export.json").is_file():
                from .pm_workspace import refresh_pm_workspace
                descriptor = refresh_pm_workspace(directory, settings.customer_identity, settings.customer_name)
                print(f"Open PM UI: {descriptor['index_html']}")
            elif not args.no_refresh_pm:
                print("SQL snapshot saved. Run export-csv to create the PM workspace from the existing raw data.")
            if not args.no_refresh_publish and safe_path(directory, "publish/rd_export.json").is_file():
                from .publish_workspace import refresh_publish_workspace
                refresh_publish_workspace(directory, settings.customer_identity, settings.customer_name)
            return 0
        if args.command == "sync-mongodb":
            from .mongodb_inventory import import_mongodb_snapshot, compare_mongodb_snapshot
            with customer_lock(directory):
                snapshot = import_mongodb_snapshot(settings, progress=print)
                comparison = compare_mongodb_snapshot(directory, settings.customer_identity)
            print(f"MongoDB latest snapshots: {snapshot['latest_document_count']} documents across {snapshot['target_device_count']} scoped devices.")
            print(f"Compared latest values for {comparison['device_count']} devices; this does not reconstruct history.")
            if not args.no_refresh_pm:
                from .pm_workspace import refresh_pm_workspace
                descriptor = refresh_pm_workspace(directory, settings.customer_identity, settings.customer_name)
                print(f"Open PM UI: {descriptor['index_html']}")
            if not args.no_refresh_publish and safe_path(directory, "publish/rd_export.json").is_file():
                from .publish_workspace import refresh_publish_workspace
                refresh_publish_workspace(directory, settings.customer_identity, settings.customer_name)
            return 0
        if args.command == "export-csv":
            from .pm_workspace import build_pm_workspace
            descriptor = build_pm_workspace(directory, settings.customer_identity, settings.customer_name)
            print(f"PM raw CSVs: {descriptor['device_count']} devices; {descriptor['total_records']} records.")
            print(f"Open PM UI: {descriptor['index_html']}")
            return 0
        if args.command == "sync-peripheral-reference":
            from .reference_export import sync_peripheral_reference
            result = sync_peripheral_reference(settings)
            print(f"Earlier observed count reference: {len(result['devices'])} devices. Run analyze to rebuild period statistics.")
            return 0
        if args.command == "refresh-pm":
            from .pm_workspace import refresh_pm_workspace
            descriptor = refresh_pm_workspace(directory, settings.customer_identity, settings.customer_name)
            print(f"Open PM UI: {descriptor['index_html']}")
            return 0
        if args.command == "refresh-publish":
            from .publish_workspace import refresh_publish_workspace
            descriptor = refresh_publish_workspace(directory, settings.customer_identity, settings.customer_name)
            print(f"Open internal RD UI: {descriptor['index_html']}")
            return 0
        if args.command in {"export", "run"}:
            manifest = Exporter(settings, AzureQueryClient(settings)).export(
                start=parse_utc(args.start) if args.start else None,
                end=parse_utc(args.end) if args.end else None, days=args.days,
                slice_hours=args.slice_hours, new_window=args.new_window,
            )
            print(f"Export status: {manifest['status']}; dynamic records: {manifest['row_count']}; connection records: {manifest['connection_row_count']}; unclassified: {manifest['unparsed_count']}.")
            if args.command == "export":
                return 0
        if args.command in {"export-static", "run"}:
            from .static_export import StaticExporter
            static = StaticExporter(settings, AzureQueryClient(settings)).export(
                slice_hours=args.slice_hours if args.command == "export-static" else 24,
                new_window=args.new_window if args.command == "export-static" else False,
            )
            print(f"Static DataType 0 export: {static['status']}; snapshots: {static['row_count']}.")
            if args.command == "export-static":
                return 0
        if args.command in {"export-status", "run"}:
            from .status_export import StatusExporter
            history = StatusExporter(settings, AzureQueryClient(settings)).export(
                slice_hours=args.slice_hours if args.command == "export-status" else 24,
                new_window=args.new_window if args.command == "export-status" else False,
            )
            print(f"Recorded health history export: {history['status']}; state source rows: {history['status_source_record_count']}; metric snapshots: {history['metrics_record_count']}.")
            if args.command == "export-status":
                return 0
        if args.command in {"export-criteria", "run"}:
            from .criteria_export import CriteriaExporter
            support = CriteriaExporter(settings, AzureQueryClient(settings)).export(
                slice_hours=args.slice_hours if args.command == "export-criteria" else 24,
                new_window=args.new_window if args.command == "export-criteria" else False,
            )
            print(f"Criterion support export: {support['status']}; source records: {support['row_count']}.")
            if args.command == "export-criteria":
                return 0
        if args.command in {"analyze", "run"}:
            from .analysis import analyze_customer
            if not safe_path(directory, "export_manifest.json").is_file():
                raise ConfigError("No customer export exists yet. Run export or run before analyze.")
            with customer_lock(directory):
                analysis = analyze_customer(directory, settings.customer_identity, settings.customer_name)
            from .publish_workspace import refresh_publish_workspace
            refresh_publish_workspace(directory, settings.customer_identity, settings.customer_name, analysis_context=analysis)
            print(f"Local reports: {directory / 'publish'}")
            return 0
        if args.command == "refresh-requirements":
            from .integrations import refresh_requirements
            if not settings.notion_token or not settings.notion_page_id:
                raise ConfigError("Set NOTION_API_TOKEN and NOTION_REQUIREMENTS_PAGE_ID for the optional read-only Notion refresh.")
            refresh_requirements(settings.notion_token, settings.notion_page_id,
                                 safe_path(directory, "metadata/notion_requirements"))
            print("Saved a local Notion requirements snapshot. No Notion content was changed.")
            return 0
        if args.command == "ai-summary":
            from .ai_workspace import generate_ai_summary
            if not settings.anthropic_key or not settings.anthropic_model:
                raise ConfigError("Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL for the optional AI summary.")
            analysis_path = safe_path(directory, "publish/analysis.json")
            if not analysis_path.exists():
                raise ConfigError("Run analyze before ai-summary.")
            path = generate_ai_summary(settings, audience=args.audience)
            from .publish_workspace import refresh_publish_workspace
            refresh_publish_workspace(directory, settings.customer_identity, settings.customer_name)
            if args.audience == "pm" and safe_path(directory, "PM/pm_export.json").is_file():
                from .pm_workspace import refresh_pm_workspace
                refresh_pm_workspace(directory, settings.customer_identity, settings.customer_name)
            print(f"AI summary saved: {path}")
            return 0
    except (ConfigError, ExportError, AzureError, IntegrationError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        filename = str(exc.filename) if exc.filename else "local project file"
        print(f"Error: {type(exc).__name__} accessing {filename}. Check file permissions or locks; private contents were not logged.", file=sys.stderr)
        return 2
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"Error: {type(exc).__name__}. Check file formats, UTC dates, paths, and permissions; sensitive file contents were not logged.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Completed export windows remain resumable.", file=sys.stderr)
        return 130
    return 0

