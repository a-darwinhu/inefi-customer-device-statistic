"""Raw connection evidence must stay bound to the saved export in both workspaces."""

import csv
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from customer_statistic.exporter import ExportError, file_hash, write_json
from customer_statistic.pm_workspace import (
    _DashboardData, build_pm_workspace, refresh_pm_workspace,
)
from customer_statistic.publish_workspace import refresh_publish_workspace
from test_pm_workspace import IDENTITY, fixture


def add_connections(customer: Path) -> None:
    stamp = "2026-12-01T12:00:00Z"
    unix = int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
    row = {
        "record_kind": "connection", "event_id": 2100, "customer_identity": IDENTITY,
        "device_id": "connection-only-device", "connected": False,
        "logged_at_utc": stamp, "event_timestamp_utc": stamp,
        "timestamp_source": "lastUpdate_processing_time", "item_count": 3,
        "raw_message": f"[{IDENTITY}], connection-only-device: 1 (DeviceConnection) false | {unix} | UpdateDeviceConnectionState: (True, True, False)",
        "custom_dimensions": {"lastUpdate": unix, "secret": "PRIVATE-CONNECTION-DIMENSION"},
    }
    path = customer / "connection/current.jsonl"
    path.parent.mkdir(exist_ok=True)
    # Identical retained rows are intentional; neither the ledger nor the UI may collapse them.
    path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
    manifest = json.loads((customer / "export_manifest.json").read_text(encoding="utf-8"))
    manifest["connection_row_count"] = 2
    manifest["source_record_count"] += 2
    entry = manifest["slices"]["one"]
    entry.update(connection_path="connection/current.jsonl", connection_sha256=file_hash(path),
                 connection_row_count=2, source_record_count=entry["source_record_count"] + 2)
    write_json(customer / "export_manifest.json", manifest)


def data(path: Path) -> dict:
    parser = _DashboardData()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.close()
    return json.loads("".join(parser.parts))


def add_static_occurrences(customer: Path) -> Path:
    manifest_path = customer / "export_manifest.json"
    parent = json.loads(manifest_path.read_text())
    parent["app_insights_app_id"] = "test-resource"
    write_json(manifest_path, parent)
    row = {"record_kind": "static", "event_id": 11005, "data_type": 0,
           "customer_identity": IDENTITY, "device_id": "static-only-" + IDENTITY,
           "logged_at_utc": "2026-12-01T12:00:00.1234567Z",
           "device_timestamp_utc": "2026-12-01T11:59:59Z", "item_count": 3,
           "static_data": {"dataType": 0, "machineName": "Private source name"},
           "payload_integrity": "structured_chunks", "custom_dimensions": {"secret": "PRIVATE-STATIC-DIMENSION"}}
    source = customer / "static/current.jsonl"
    source.parent.mkdir(exist_ok=True)
    source.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n")
    entry = {"status": "complete", "start_utc": parent["start_utc"], "end_utc": parent["end_utc"],
             "path": "static/current.jsonl", "sha256": file_hash(source), "row_count": 2, "source_record_count": 2}
    write_json(customer / "static_manifest.json", {"status": "complete", "run_id": "static-test-run",
               "parent_run_id": parent["run_id"], "customer_identity": IDENTITY,
               "app_insights_app_id": "test-resource", "start_utc": parent["start_utc"],
               "end_utc": parent["end_utc"], "row_count": 2, "source_record_count": 2,
               "slices": {"one": entry}})
    return source


def fingerprints(directory: Path) -> dict:
    return {path.relative_to(directory).as_posix(): (path.stat().st_mtime_ns, file_hash(path))
            for path in directory.rglob("*") if path.is_file()}


class ConnectionWorkspaceTests(unittest.TestCase):
    def test_static_occurrences_survive_build_and_both_refreshes_without_exposing_payloads(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            source = add_static_occurrences(customer)
            protected = {path: file_hash(path) for path in (source, customer / "static_manifest.json",
                         customer / "export_manifest.json", customer / "publish/analysis.json")}
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
            refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            for output in (customer / "publish", customer / "PM"):
                context = data(output / "index.html")
                static = context["static_occurrences"]
                self.assertTrue(static["available"])
                self.assertEqual(static["summary"]["retained_static_observations"], 2)
                self.assertEqual(len(static["observations"]), 2)
                self.assertEqual([row[5] for row in static["observations"]], [1, 2])
                self.assertEqual(static["source_manifest_sha256"], protected[customer / "export_manifest.json"])
                for name in ("static_occurrences_v1_5_1.json", "static_occurrences_v1_5_1_quality.json",
                             "static_data_occurrences_v1_5_1.csv"):
                    self.assertIn(name, context["pm_available_evidence"])
                    self.assertTrue((output / name).is_file())
                self.assertNotIn("PRIVATE-STATIC-DIMENSION", (output / "index.html").read_text(encoding="utf-8"))
            self.assertEqual(protected, {path: file_hash(path) for path in protected})

    def test_tampered_static_source_leaves_both_installed_workspaces_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            source = add_static_occurrences(customer)
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
            before = {name: fingerprints(customer / name) for name in ("publish", "PM")}
            with source.open("a") as handle:
                handle.write("{}\n")
            for refresh in (refresh_pm_workspace, refresh_publish_workspace):
                with self.subTest(refresh=refresh.__name__), self.assertRaises(ExportError):
                    refresh(customer, IDENTITY, "example", progress=None)
                self.assertEqual(before, {name: fingerprints(customer / name) for name in ("publish", "PM")})

    def test_static_manifest_changed_after_render_prevents_install(self):
        from customer_statistic.dashboard import render_pm_dashboard
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            add_static_occurrences(customer)
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            before = fingerprints(customer / "PM")
            def change_manifest(*args, **kwargs):
                result = render_pm_dashboard(*args, **kwargs)
                with (customer / "static_manifest.json").open("a") as handle:
                    handle.write("\n")
                return result
            with patch("customer_statistic.dashboard.render_pm_dashboard", change_manifest), self.assertRaises(ExportError):
                refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual(before, fingerprints(customer / "PM"))

    def test_build_and_both_refreshes_embed_all_verified_events_and_portable_downloads(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            add_connections(customer)
            manifest_hash = file_hash(customer / "export_manifest.json")
            canonical_hash = file_hash(customer / "publish/analysis.json")
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            pm = customer / "PM"
            protected = [path for path in (pm / "raw_dynamic_data").rglob("*") if path.is_file()]
            protected.append(pm / "pm_raw_dynamic_data.zip")
            before = {path.relative_to(pm).as_posix(): file_hash(path) for path in protected}
            for output in (pm, customer / "publish"):
                audit = output / "connectivity_audit"
                audit.mkdir()
                (audit / "notes.txt").write_text("Preserve this prior scoped investigation.")
            refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
            refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            for output in (pm, customer / "publish"):
                context = data(output / "index.html")
                history = context["connection_history"]
                combined = context["connectivity_evidence"]
                self.assertTrue(combined["available"])
                self.assertEqual(combined["source_manifest_sha256"], manifest_hash)
                self.assertEqual(combined["summary"]["retained_dynamic_observations"], 2)
                self.assertEqual(combined["summary"]["eligible_dynamic_observations"], 2)
                self.assertEqual(combined["policy"]["freshness_seconds"], 300)
                self.assertEqual(combined["policy"]["future_tolerance_seconds"], 60)
                for filename in ("connectivity_evidence_v1_5.json", "connectivity_evidence_v1_5_quality.json",
                                 "connectivity_dynamic_evidence_v1_5.csv"):
                    self.assertTrue((output / filename).is_file())
                    self.assertIn(filename, context["pm_available_evidence"])
                self.assertTrue(history["available"])
                self.assertEqual(history["retained_event_count"], 2)
                self.assertEqual(len(history["events"]), 2)
                self.assertEqual([row["connected"] for row in history["events"]], [False, False])
                self.assertEqual({row["device_id"] for row in history["events"]}, {"connection-only-device"})
                with (output / "device_connection_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                    records = list(csv.DictReader(handle))
                self.assertEqual(len(records), 2)
                self.assertEqual(records[0]["connected"].casefold(), "false")
                self.assertTrue((output / "device_connection_events.jsonl").is_file())
                quality = json.loads((output / "device_connection_events_quality.json").read_text(encoding="utf-8"))
                self.assertEqual(quality["source_manifest_sha256"], manifest_hash)
                self.assertNotIn("PRIVATE-CONNECTION-DIMENSION", (output / "index.html").read_text(encoding="utf-8"))
                self.assertTrue((output / "connectivity_audit/notes.txt").is_file())
            self.assertEqual(before, {path.relative_to(pm).as_posix(): file_hash(path) for path in protected})
            self.assertEqual(manifest_hash, file_hash(customer / "export_manifest.json"))
            self.assertEqual(canonical_hash, file_hash(customer / "publish/analysis.json"))

    def test_raw_connection_history_remains_available_without_matching_health_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary), context_identity="wrong-customer")
            add_connections(customer)
            built = build_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertFalse(built["analysis_context_available"])
            context = data(customer / "PM/index.html")
            self.assertTrue(context["connection_history"]["available"])
            self.assertEqual(len(context["connection_history"]["events"]), 2)
            self.assertTrue((customer / "PM/device_connection_events.csv").is_file())

    def test_tampered_connection_source_prevents_refresh_without_changing_installed_workspaces(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            add_connections(customer)
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
            before = {name: fingerprints(customer / name) for name in ("publish", "PM")}
            with (customer / "connection/current.jsonl").open("a", encoding="utf-8") as handle:
                handle.write("{}\n")
            for refresh in (refresh_pm_workspace, refresh_publish_workspace):
                with self.subTest(refresh=refresh.__name__), self.assertRaises(ExportError):
                    refresh(customer, IDENTITY, "example", progress=None)
                self.assertEqual(before, {name: fingerprints(customer / name) for name in ("publish", "PM")})
            self.assertFalse((customer / ".export.lock").exists())


if __name__ == "__main__":
    unittest.main()
