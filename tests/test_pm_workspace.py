from datetime import datetime, timezone
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from customer_statistic.dashboard import render_dashboard
from customer_statistic.exporter import ExportError, file_hash, write_json
from customer_statistic.pm_workspace import _catalog_context, build_pm_workspace, refresh_pm_workspace


IDENTITY = "pm-test-customer"
START, END = "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z"


def fixture(root: Path, *, context_identity=IDENTITY) -> Path:
    customer = root / "example"
    (customer / "raw").mkdir(parents=True)
    write_json(customer / "customer.json", {"customer_identity": IDENTITY, "customer_name": "example"})
    rows = [{
        "customer_identity": IDENTITY, "customer_name": "example", "device_id": "device-1",
        "logged_at_utc": stamp, "device_timestamp_utc": stamp, "data_type": 1,
        "record_kind": "dynamic", "event_id": 11005, "item_count": 1,
        "dynamic_data": {"DataType": 1, "systemUpTime": uptime, "peripheral": [{"id": "p1", "status": "Good"}]},
        "raw_message": "Original logged message", "custom_dimensions": {},
    } for stamp, uptime in [("2026-12-01T12:00:00Z", 120), ("2026-12-01T11:00:00Z", 60)]]
    source = customer / "raw/current.jsonl"
    source.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    entry = {"status": "complete", "start_utc": START, "end_utc": END,
             "path": "raw/current.jsonl", "sha256": file_hash(source), "row_count": 2,
             "connection_row_count": 0, "source_record_count": 2, "non_dynamic_count": 0, "unparsed_count": 0}
    manifest = {"run_id": "test-run", "status": "complete", "customer_identity": IDENTITY,
                "customer_name": "example", "start_utc": START, "end_utc": END,
                "row_count": 2, "connection_row_count": 0, "source_record_count": 2,
                "non_dynamic_count": 0, "unparsed_count": 0, "slices": {"one": entry}}
    write_json(customer / "export_manifest.json", manifest)
    context = {"customer_identity": context_identity, "customer_name": "example", "export_status": "complete",
               "generated_at_utc": "2026-12-02T01:00:00Z", "window": {"start_utc": START, "end_utc": END, "report_start_utc": START},
               "summary": {"records_used": 2, "report_devices": 1}, "data_quality": {},
               "devices": [{"device_id": "device-1", "report_samples": 2}]}
    publish = customer / "publish"
    publish.mkdir()
    write_json(publish / "analysis.json", context)
    (publish / "report.html").write_text(render_dashboard(context), encoding="utf-8")
    (publish / "device_summary.csv").write_text("device_id,report_samples\ndevice-1,2\n", encoding="utf-8")
    return customer


def snapshot(directory: Path) -> dict:
    return {p.name: (p.stat().st_mtime_ns, file_hash(p)) for p in directory.iterdir() if p.is_file()}


class PmWorkspaceTests(unittest.TestCase):
    def test_current_sql_registration_overlays_context_without_changing_enrollment_cohort(self):
        stamp = "2026-05-28T16:42:31.450000"
        context = {"devices": [{"device_id": "device-1", "enrolled_at_utc": "",
                                "cohort": "enrollment_unknown", "report_samples": 5}]}
        descriptor = {"devices": [{"device_id": "device-1", "sql_registered_at": stamp,
                                   "registered_at_sql": stamp, "sql_registered_at_timezone": "unconfirmed",
                                   "metadata_source": {"sql_registered_at": {"kind": "sql_current"}}}]}
        result = _catalog_context(context, descriptor)["devices"][0]
        self.assertEqual(result["sql_registered_at"], stamp)
        self.assertEqual(result["registered_at_sql"], stamp)
        self.assertEqual(result["sql_registered_at_timezone"], "unconfirmed")
        self.assertEqual(result["metadata_source"]["sql_registered_at"]["kind"], "sql_current")
        self.assertEqual(result["enrolled_at_utc"], "")
        self.assertEqual(result["cohort"], "enrollment_unknown")
        self.assertEqual(result["report_samples"], 5)
        self.assertNotIn("sql_registered_at", context["devices"][0])

    def test_html_refresh_joins_bound_inventory_without_rewriting_raw_csv_or_zip(self):
        with tempfile.TemporaryDirectory() as root:
            customer = fixture(Path(root))
            built = build_pm_workspace(customer, IDENTITY, "example", progress=None)
            pm = customer / "PM"
            notes = pm / "pm-notes.txt"
            notes.write_text("PM-authored notes")
            raw_files = [p for p in (pm / "raw_dynamic_data").rglob("*") if p.is_file()] + [pm / "pm_raw_dynamic_data.zip", notes]
            before = {str(p.relative_to(pm)): (p.stat().st_mtime_ns, file_hash(p)) for p in raw_files}
            inventory = {"customer_identity": IDENTITY, "parent_run_id": "test-run", "start_utc": START, "end_utc": END,
                         "devices": [{"device_id": "device-1", "label": "Real static name", "model": "Real product model",
                                      "group_name": "", "enrolled_at_utc": "", "metadata_source": {
                                          "label": {"kind": "static_snapshot", "field_path": "machineName"},
                                          "model": {"kind": "static_snapshot", "field_path": "productName"}}}]}
            write_json(customer / "publish/device_inventory.json", inventory)
            # V1.5 verifies saved JSONL to refresh combined connectivity evidence;
            # the existing per-device CSV package must still never be rebuilt.
            with patch("customer_statistic.pm_export.export_device_csvs", side_effect=AssertionError("Raw CSV rebuild forbidden")):
                refreshed = refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertTrue(refreshed["raw_csv_package_reused"])
            self.assertEqual(refreshed["archive_sha256"], built["archive_sha256"])
            after = {str(p.relative_to(pm)): (p.stat().st_mtime_ns, file_hash(p)) for p in raw_files}
            self.assertEqual(before, after)
            catalog = json.loads((pm / "pm_export.json").read_text(encoding="utf-8"))
            self.assertEqual(catalog["devices"][0]["device_name"], "Real static name")
            self.assertEqual(catalog["devices"][0]["model"], "Real product model")
            context = json.loads((pm / "analysis.json").read_text(encoding="utf-8"))
            self.assertEqual(context["devices"][0]["label"], "Real static name")
            self.assertEqual(context["devices"][0]["enrolled_at_utc"], "")
            self.assertTrue(Path(refreshed["previous_workspace"]).joinpath("index.html").is_file())
            self.assertFalse((customer / ".export.lock").exists())

    def test_html_refresh_rejects_changed_cached_data_without_replacing_workspace(self):
        for target in ("csv", "zip"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as root:
                customer = fixture(Path(root))
                built = build_pm_workspace(customer, IDENTITY, "example", progress=None)
                pm = customer / "PM"
                path = pm / built["devices"][0]["relative_path"] if target == "csv" else pm / "pm_raw_dynamic_data.zip"
                with path.open("ab") as handle:
                    handle.write(b"tampered")
                before = snapshot(pm)
                with self.assertRaises(ExportError):
                    refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
                self.assertEqual(before, snapshot(pm))
                self.assertFalse((customer / ".export.lock").exists())

    def test_failed_html_refresh_restores_previous_owned_files(self):
        with tempfile.TemporaryDirectory() as root:
            customer = fixture(Path(root))
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            pm = customer / "PM"
            (pm / "pm-notes.txt").write_text("Preserve PM notes")
            before = snapshot(pm)
            replace = Path.replace
            failed = []

            def fail_html_once(source, target):
                if source.name == "index.html" and source.parent.name.startswith(".pm-stage-") and not failed:
                    failed.append(True)
                    raise PermissionError("simulated HTML replacement failure")
                return replace(source, target)

            with patch.object(Path, "replace", autospec=True, side_effect=fail_html_once):
                with self.assertRaises(PermissionError):
                    refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual(before, snapshot(pm))
            self.assertFalse((customer / ".export.lock").exists())
            self.assertFalse(list(customer.glob(".pm-stage-*")))

    def test_current_data_builds_portable_workspace_without_changing_publish(self):
        with tempfile.TemporaryDirectory() as root:
            customer = fixture(Path(root))
            before = snapshot(customer / "publish")
            result = build_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual(result["total_records"], 2)
            self.assertEqual(result["device_count"], 1)
            self.assertTrue(result["analysis_context_available"])
            self.assertEqual(before, snapshot(customer / "publish"))
            pm = customer / "PM"
            self.assertTrue((pm / "index.html").is_file())
            self.assertTrue((pm / "pm_raw_dynamic_data.zip").is_file())
            self.assertTrue((pm / "device_summary.csv").is_file())
            self.assertNotIn("../publish", (pm / "index.html").read_text(encoding="utf-8"))
            with (pm / result["devices"][0]["relative_path"]).open(encoding="utf-8-sig", newline="") as handle:
                records = list(csv.DictReader(handle))
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0]["logged_at_utc"], "2026-12-01T11:00:00Z")
            self.assertEqual(json.loads(records[0]["dynamic_data_json"])["systemUpTime"], 60)
            self.assertFalse(list(customer.glob(".pm-stage-*")))

    def test_foreign_analysis_is_not_copied_into_customer_pm_workspace(self):
        with tempfile.TemporaryDirectory() as root:
            customer = fixture(Path(root), context_identity="another-customer")
            result = build_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertFalse(result["analysis_context_available"])
            self.assertFalse((customer / "PM/device_summary.csv").exists())
            manifest = json.loads((customer / "PM/workspace_manifest.json").read_text())
            self.assertEqual(manifest["copied_evidence_files"], [])
            self.assertEqual(result["total_records"], 2)

    def test_failed_source_verification_preserves_existing_pm_and_publish(self):
        with tempfile.TemporaryDirectory() as root:
            customer = fixture(Path(root))
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            (customer / "PM/pm-notes.txt").write_text("PM original notes")
            before_pm, before_publish = snapshot(customer / "PM"), snapshot(customer / "publish")
            with (customer / "raw/current.jsonl").open("a") as handle:
                handle.write("{}\n")
            with self.assertRaises(ExportError):
                build_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual(before_pm, snapshot(customer / "PM"))
            self.assertEqual(before_publish, snapshot(customer / "publish"))
            self.assertFalse(list(customer.glob(".pm-stage-*")))
            self.assertFalse((customer / ".export.lock").exists())

    def test_refresh_preserves_previous_pm_generation(self):
        with tempfile.TemporaryDirectory() as root:
            customer = fixture(Path(root))
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            (customer / "PM/pm-notes.txt").write_text("previous PM notes")
            result = build_pm_workspace(customer, IDENTITY, "example", progress=None)
            backup = Path(result["previous_workspace"])
            self.assertTrue(backup.is_relative_to(customer / "manifests"))
            self.assertEqual((backup / "pm-notes.txt").read_text(), "previous PM notes")
            self.assertTrue((customer / "PM/index.html").is_file())

    def test_interrupt_during_workspace_swap_restores_previous_pm(self):
        with tempfile.TemporaryDirectory() as root:
            customer = fixture(Path(root))
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            (customer / "PM/pm-notes.txt").write_text("PM notes must survive interruption")
            before = snapshot(customer / "PM")
            original = Path.rename
            def interrupt_install(source, destination):
                if source.name.startswith(".pm-stage-") and Path(destination).name == "PM":
                    raise KeyboardInterrupt()
                return original(source, destination)
            with patch.object(Path, "rename", autospec=True, side_effect=interrupt_install):
                with self.assertRaises(KeyboardInterrupt):
                    build_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual(before, snapshot(customer / "PM"))
            self.assertFalse(list(customer.glob(".pm-stage-*")))
            self.assertFalse((customer / ".export.lock").exists())


if __name__ == "__main__":
    unittest.main()

