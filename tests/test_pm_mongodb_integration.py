"""Optional Mongo latest-value evidence must not alter the retained PM raw data."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from customer_statistic.cli import main
from customer_statistic.exporter import ExportError, file_hash, write_json
from customer_statistic.mongodb_inventory import MongoInventoryError
from customer_statistic.pm_workspace import (
    _write_mongodb_evidence, build_pm_workspace, refresh_pm_workspace,
)
from test_pm_workspace import IDENTITY, fixture, snapshot


COMPARISON_FILES = ("mongodb_comparison.json", "mongodb_comparison.csv")
PRIVATE_MARKER = "synthetic-private-mongo-payload-do-not-publish"


def comparison_files(customer: Path, *, snapshot_id="mongo-one") -> dict:
    """Make sanitized adapter output; no database or private settings are read."""
    value = {
        "available": True, "schema_version": 1, "snapshot_id": snapshot_id,
        "customer_identity": IDENTITY, "export_run_id": "test-run",
        "observed_at_utc": "2026-12-03T00:00:00Z",
        "scope": "Latest stored document versus retained export; not history.",
        "device_count": 1, "summary": {"mongo_newer_observation": 1},
        "devices": [{"device_id": "device-1", "status": "mongo_newer_observation",
                     "export_logged_at_utc": "2026-12-01T12:00:00Z",
                     "mongodb_lastupdate_utc": "2026-12-03T00:00:00Z",
                     "export_uptime_seconds": 120, "mongo_uptime_seconds": 240,
                     "uptime_seconds_delta": 120, "changed_fields": ["uptime_seconds"]}],
        "limitations": ["These observations do not reconstruct a change history."],
    }
    metadata = customer / "metadata"
    metadata.mkdir(exist_ok=True)
    write_json(metadata / "mongodb_comparison.json", value)
    (metadata / "mongodb_comparison.csv").write_text(
        "device_id,status,export_uptime_seconds,mongo_uptime_seconds\n"
        "device-1,mongo_newer_observation,120,240\n", encoding="utf-8")
    write_json(metadata / "mongodb_inventory.json", {
        "raw_document": {"viperdata": PRIVATE_MARKER},
        "connection_string": "mongodb://fake:" + PRIVATE_MARKER + "@invalid/",
    })
    (metadata / "mongodb_inventory_history").mkdir(exist_ok=True)
    (metadata / "mongodb_inventory_history/private.json").write_text(PRIVATE_MARKER)
    return value


def raw_fingerprint(customer: Path) -> dict:
    pm = customer / "PM"
    paths = [p for p in (pm / "raw_dynamic_data").rglob("*") if p.is_file()]
    paths.append(pm / "pm_raw_dynamic_data.zip")
    return {p.relative_to(pm).as_posix(): (p.stat().st_mtime_ns, file_hash(p)) for p in paths}


class PmMongoDbIntegrationTests(unittest.TestCase):
    def test_optional_missing_comparison_removes_stale_context_without_copying(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            stage = customer / "stage"
            stage.mkdir()
            context = {"mongodb_comparison": {"available": True, "snapshot_id": "old"}}
            result = _write_mongodb_evidence(customer, stage, context, IDENTITY)
            self.assertEqual(result, [])
            self.assertNotIn("mongodb_comparison", context)
            self.assertEqual(list(stage.iterdir()), [])

    def test_only_valid_comparison_is_copied_and_private_mongo_payload_stays_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            comparison = comparison_files(customer)
            stage = customer / "stage"
            stage.mkdir()
            context = {}
            with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", return_value=comparison) as loader:
                result = _write_mongodb_evidence(customer, stage, context, IDENTITY)
            loader.assert_called_once_with(customer, IDENTITY)
            self.assertEqual(set(result), set(COMPARISON_FILES))
            self.assertEqual(context["mongodb_comparison"], comparison)
            self.assertEqual({p.name for p in stage.iterdir()}, set(COMPARISON_FILES))
            for name in COMPARISON_FILES:
                self.assertEqual((stage / name).read_bytes(), (customer / "metadata" / name).read_bytes())
                self.assertNotIn(PRIVATE_MARKER, (stage / name).read_text())
            self.assertNotIn(PRIVATE_MARKER, json.dumps(context))

    def test_aliased_metadata_is_optional_unavailable_and_does_not_copy_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            alias = customer / "private-metadata"
            alias.mkdir()
            (alias / "mongodb_comparison.json").write_text(PRIVATE_MARKER)
            stage = customer / "stage"
            stage.mkdir()
            context = {}
            # Simulate safe_path resolving the metadata name to another real
            # location. This exercises the adapter's alias check on Windows
            # without requiring elevated symbolic-link creation privileges.
            with patch("customer_statistic.mongodb_inventory.safe_path", return_value=alias):
                result = _write_mongodb_evidence(customer, stage, context, IDENTITY)
            self.assertEqual(result, [])
            self.assertFalse(context["mongodb_comparison"]["available"])
            self.assertIn("sync-mongodb", context["mongodb_comparison"]["note"])
            self.assertNotIn(PRIVATE_MARKER, json.dumps(context))
            self.assertEqual(list(stage.iterdir()), [])

    def test_invalid_comparison_is_optional_and_provider_detail_is_not_published(self):
        # An alias outside the customer can fail in safe_path with the base
        # ExportError before the adapter has raised its narrower error type.
        for error in (MongoInventoryError(PRIVATE_MARKER), ExportError(PRIVATE_MARKER)):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as tmp:
                customer = fixture(Path(tmp))
                stage = customer / "stage"
                stage.mkdir()
                context = {"mongodb_comparison": {"snapshot_id": "old"}}
                with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", side_effect=error):
                    result = _write_mongodb_evidence(customer, stage, context, IDENTITY)
                self.assertEqual(result, [])
                self.assertFalse(context["mongodb_comparison"]["available"])
                self.assertIn("sync-mongodb", context["mongodb_comparison"]["note"])
                self.assertNotIn("snapshot_id", context["mongodb_comparison"])
                self.assertNotIn(PRIVATE_MARKER, json.dumps(context))
                self.assertEqual(list(stage.iterdir()), [])

    def test_comparison_refresh_preserves_raw_csv_zip_and_source_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            built = build_pm_workspace(customer, IDENTITY, "example", progress=None)
            pm = customer / "PM"
            (pm / "pm-notes.txt").write_text("PM-authored analysis")
            comparison = comparison_files(customer)
            raw_before, source_before = raw_fingerprint(customer), snapshot(customer / "metadata")
            publish_before = snapshot(customer / "publish")
            with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", return_value=comparison), \
                 patch("customer_statistic.pm_export.export_device_csvs", side_effect=AssertionError("Raw rebuild forbidden")), \
                 patch("customer_statistic.pm_export._verified_rows", side_effect=AssertionError("Raw reparse forbidden")):
                refreshed = refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertTrue(refreshed["raw_csv_package_reused"])
            self.assertEqual(built["archive_sha256"], refreshed["archive_sha256"])
            self.assertEqual(raw_before, raw_fingerprint(customer))
            self.assertEqual(source_before, snapshot(customer / "metadata"))
            self.assertEqual(publish_before, snapshot(customer / "publish"))
            self.assertEqual((pm / "pm-notes.txt").read_text(), "PM-authored analysis")
            context = json.loads((pm / "analysis.json").read_text())
            self.assertEqual(context["mongodb_comparison"], comparison)
            self.assertTrue(set(COMPARISON_FILES) <= set(context["pm_available_evidence"]))
            workspace = json.loads((pm / "workspace_manifest.json").read_text())
            self.assertEqual(workspace["mongodb_snapshot_id"], comparison["snapshot_id"])
            self.assertFalse(workspace["source_queries_executed"])
            for name in COMPARISON_FILES:
                self.assertEqual((pm / name).read_bytes(), (customer / "metadata" / name).read_bytes())
            self.assertFalse((pm / "mongodb_inventory.json").exists())
            self.assertFalse((pm / "mongodb_inventory_history").exists())
            for name in ("analysis.json", "index.html", *COMPARISON_FILES):
                self.assertNotIn(PRIVATE_MARKER, (pm / name).read_text(encoding="utf-8"))
            with ZipFile(pm / "pm_raw_dynamic_data.zip") as archive:
                self.assertFalse(any("mongodb" in name.lower() for name in archive.namelist()))

    def test_missing_or_stale_comparison_retires_old_pm_downloads_without_blocking_refresh(self):
        for result in (None, MongoInventoryError("Stale source fingerprint")):
            with self.subTest(missing=result is None), tempfile.TemporaryDirectory() as tmp:
                customer = fixture(Path(tmp))
                comparison = comparison_files(customer)
                with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", return_value=comparison):
                    build_pm_workspace(customer, IDENTITY, "example", progress=None)
                raw_before = raw_fingerprint(customer)
                options = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
                with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", **options):
                    refreshed = refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
                pm = customer / "PM"
                self.assertEqual(raw_before, raw_fingerprint(customer))
                context = json.loads((pm / "analysis.json").read_text())
                self.assertFalse(context.get("mongodb_comparison", {}).get("available", False))
                self.assertFalse(set(COMPARISON_FILES) & set(context["pm_available_evidence"]))
                self.assertFalse(any((pm / name).exists() for name in COMPARISON_FILES))
                self.assertTrue(all((Path(refreshed["previous_workspace"]) / name).is_file() for name in COMPARISON_FILES))
                self.assertIsNone(json.loads((pm / "workspace_manifest.json").read_text())["mongodb_snapshot_id"])
                if isinstance(result, Exception):
                    self.assertIn("sync-mongodb", context["mongodb_comparison"]["note"])

    def test_failed_refresh_restores_retired_comparison_downloads_with_old_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            comparison = comparison_files(customer)
            with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", return_value=comparison):
                build_pm_workspace(customer, IDENTITY, "example", progress=None)
            before, raw_before = snapshot(customer / "PM"), raw_fingerprint(customer)
            replace = Path.replace
            failed = []
            def fail_final_html_once(source, target):
                if source.name == "index.html" and source.parent.name.startswith(".pm-stage-") and not failed:
                    failed.append(True)
                    raise PermissionError("Simulated final HTML install failure")
                return replace(source, target)
            with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", return_value=None), \
                 patch.object(Path, "replace", autospec=True, side_effect=fail_final_html_once):
                with self.assertRaises(PermissionError):
                    refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual(before, snapshot(customer / "PM"))
            self.assertEqual(raw_before, raw_fingerprint(customer))
            self.assertFalse((customer / ".export.lock").exists())
            self.assertFalse(list(customer.glob(".pm-stage-*")))

    def test_sync_mongodb_cli_imports_and_compares_under_lock_then_refreshes(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            settings = SimpleNamespace(customer_identity=IDENTITY, customer_name="example", validate_customer=Mock())
            sequence = []
            def imported(*args, **kwargs):
                self.assertTrue((customer / ".export.lock").exists())
                sequence.append("import")
                return {"latest_document_count": 3, "target_device_count": 1}
            def compared(*args, **kwargs):
                self.assertTrue((customer / ".export.lock").exists())
                sequence.append("compare")
                return {"device_count": 1}
            def refreshed(*args, **kwargs):
                self.assertFalse((customer / ".export.lock").exists())
                sequence.append("refresh")
                return {"index_html": str(customer / "PM/index.html")}
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.cli.initialize_customer", return_value=customer), \
                 patch("customer_statistic.mongodb_inventory.import_mongodb_snapshot", side_effect=imported) as importer, \
                 patch("customer_statistic.mongodb_inventory.compare_mongodb_snapshot", side_effect=compared) as comparer, \
                 patch("customer_statistic.pm_workspace.refresh_pm_workspace", side_effect=refreshed) as refresh, \
                 patch("customer_statistic.cli.AzureQueryClient", side_effect=AssertionError("Azure query forbidden")), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sync-mongodb"]), 0)
            self.assertEqual(sequence, ["import", "compare", "refresh"])
            importer.assert_called_once()
            comparer.assert_called_once_with(customer, IDENTITY)
            refresh.assert_called_once_with(customer, IDENTITY, "example")
            self.assertFalse((customer / ".export.lock").exists())

    def test_sync_mongodb_cli_no_refresh_flag_still_saves_and_compares(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            settings = SimpleNamespace(customer_identity=IDENTITY, customer_name="example", validate_customer=Mock())
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.cli.initialize_customer", return_value=customer), \
                 patch("customer_statistic.mongodb_inventory.import_mongodb_snapshot",
                       return_value={"latest_document_count": 0, "target_device_count": 1}) as importer, \
                 patch("customer_statistic.mongodb_inventory.compare_mongodb_snapshot", return_value={"device_count": 1}) as comparer, \
                 patch("customer_statistic.pm_workspace.refresh_pm_workspace") as refresh, \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sync-mongodb", "--no-refresh-pm"]), 0)
            importer.assert_called_once()
            comparer.assert_called_once_with(customer, IDENTITY)
            refresh.assert_not_called()
            self.assertFalse((customer / ".export.lock").exists())

    def test_failed_mongo_comparison_releases_lock_and_does_not_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            settings = SimpleNamespace(customer_identity=IDENTITY, customer_name="example", validate_customer=Mock())
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.cli.initialize_customer", return_value=customer), \
                 patch("customer_statistic.mongodb_inventory.import_mongodb_snapshot",
                       return_value={"latest_document_count": 0, "target_device_count": 1}), \
                 patch("customer_statistic.mongodb_inventory.compare_mongodb_snapshot",
                       side_effect=MongoInventoryError("Safe comparison failure")), \
                 patch("customer_statistic.pm_workspace.refresh_pm_workspace") as refresh, \
                 redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sync-mongodb"]), 2)
            refresh.assert_not_called()
            self.assertFalse((customer / ".export.lock").exists())


if __name__ == "__main__":
    unittest.main()
