"""RD publishing must preserve historical evidence and the separate PM package."""

from contextlib import redirect_stderr, redirect_stdout
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from customer_statistic.cli import main
from customer_statistic.config import Settings
from customer_statistic.exporter import ExportError, file_hash, write_json
from customer_statistic.mongodb_inventory import MongoInventoryError
from customer_statistic.pm_workspace import build_pm_workspace
from test_pm_groups_integration import add_removed_raw_device, sql_snapshot
from test_pm_workspace import END, IDENTITY, fixture


def refresh(customer: Path, **kwargs):
    from customer_statistic.publish_workspace import refresh_publish_workspace
    return refresh_publish_workspace(customer, IDENTITY, "example", progress=None, **kwargs)


def fingerprints(directory: Path) -> dict:
    if not directory.exists():
        return {}
    return {path.relative_to(directory).as_posix(): (path.stat().st_mtime_ns, file_hash(path))
            for path in directory.rglob("*") if path.is_file()}


def records(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def json_object(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def add_historical_evidence(customer: Path) -> dict:
    publish = customer / "publish"
    (publish / "device_summary.csv").write_text(
        "device_id,group_name,report_samples\n"
        "device-1,Historical supplied store,2\n"
        "removed-device,Previous removed store,1\n", encoding="utf-8")
    (publish / "peripheral_incidents.csv").write_text(
        "device_id,group_name,status\ndevice-1,Historical supplied store,Error\n", encoding="utf-8")
    (publish / "device_status_observations.csv").write_text(
        "device_id,status\ndevice-1,GOOD\n", encoding="utf-8")
    (publish / "rd-notes.txt").write_text("RD-authored investigation notes", encoding="utf-8")
    names = ("analysis.json", "device_summary.csv", "peripheral_incidents.csv",
             "device_status_observations.csv", "rd-notes.txt")
    return {name: (publish.joinpath(name).stat().st_mtime_ns, file_hash(publish / name)) for name in names}


def mongo_fixture(customer: Path) -> dict:
    metadata = customer / "metadata"
    metadata.mkdir(exist_ok=True)
    comparison = {"schema_version": 1, "available": True, "customer_identity": IDENTITY,
                  "snapshot_id": "mongo-rd-snapshot", "observed_at_utc": END,
                  "export_run_id": "test-run", "device_count": 1,
                  "summary": {"mongo_newer_observation": 1, "devices_with_metric_differences": 1},
                  "devices": [{"device_id": "device-1", "status": "mongo_newer_observation",
                               "export_logged_at_utc": "2026-12-01T12:00:00Z",
                               "mongodb_lastupdate_utc": END, "changed_fields": ["uptime_seconds"],
                               "export_uptime_seconds": 120, "mongo_uptime_seconds": 180,
                               "uptime_seconds_delta": 60}],
                  "limitations": ["Latest stored documents, not reconstructed history."]}
    write_json(metadata / "mongodb_comparison.json", comparison)
    (metadata / "mongodb_comparison.csv").write_text(
        "device_id,status\ndevice-1,mongo_newer_observation\n", encoding="utf-8-sig")
    (metadata / "mongodb_inventory.json").write_text(
        '{"raw_private_payload":"DO-NOT-COPY-RAW-MONGO-DOCUMENTS"}', encoding="utf-8")
    return comparison


class PublishWorkspaceTests(unittest.TestCase):
    def prepare(self, directory: str, *, include_removed=True):
        customer = fixture(Path(directory))
        if include_removed:
            add_removed_raw_device(customer)
        sql_snapshot(customer)
        historical = add_historical_evidence(customer)
        built = build_pm_workspace(customer, IDENTITY, "example", progress=None)
        (customer / "PM/pm-notes.txt").write_text("PM-owned notes", encoding="utf-8")
        return customer, historical, built

    def assert_historical_unchanged(self, customer: Path, before: dict):
        publish = customer / "publish"
        after = {name: (publish.joinpath(name).stat().st_mtime_ns, file_hash(publish / name)) for name in before}
        self.assertEqual(before, after)

    def test_rd_workspace_is_portable_and_preserves_pm_and_historical_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer, historical, built = self.prepare(temporary)
            pm_before = fingerprints(customer / "PM")
            refreshed = refresh(customer)
            publish = customer / "publish"
            self.assert_historical_unchanged(customer, historical)
            self.assertEqual(pm_before, fingerprints(customer / "PM"))
            expected = ("report.html", "index.html", "rd_context.json", "rd_export.json",
                        "rd_workspace_manifest.json", "groups.csv", "group_relationships.csv",
                        "device_group_memberships.csv", "devices_with_groups.csv", "group_hierarchy.json",
                        "current_inventory.csv", "current_inventory.json", "device_summary_current.csv")
            self.assertTrue(all((publish / name).is_file() for name in expected))
            catalog = json_object(publish / "rd_export.json")
            self.assertEqual(catalog["device_count"], 2)
            self.assertEqual(catalog["total_records"], 3)
            self.assertEqual(catalog["archive_sha256"], built["archive_sha256"])
            for row in catalog["devices"]:
                relative = row["relative_path"]
                self.assertTrue((publish / relative).is_file())
                self.assertEqual(file_hash(publish / relative), file_hash(customer / "PM" / relative))
                self.assertFalse(os.path.samefile(publish / relative, customer / "PM" / relative))
            self.assertEqual(file_hash(publish / catalog["archive_path"]), built["archive_sha256"])
            self.assertFalse(os.path.samefile(publish / catalog["archive_path"], customer / "PM" / catalog["archive_path"]))
            html = (publish / "report.html").read_text(encoding="utf-8")
            self.assertIn("RD data workspace", html)
            self.assertNotIn("../PM", html)
            self.assertNotIn("pm-notes.txt", html)
            self.assertNotIn("PM/", html)
            self.assertEqual(refreshed["device_count"], 2)
            self.assertFalse((customer / ".export.lock").exists())

    def test_current_inventory_includes_sql_only_and_retained_removed_devices(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer, _, _ = self.prepare(temporary)
            refresh(customer)
            publish = customer / "publish"
            inventory = json_object(publish / "current_inventory.json")
            current = {row["device_id"]: row for row in inventory["devices"]}
            self.assertEqual(set(current), {"device-1", "removed-device", "sql-only-device"})
            self.assertEqual(inventory["device_count"], 3)
            self.assertEqual(inventory["raw_device_count"], 2)
            self.assertEqual(inventory["sql_device_count"], 2)
            self.assertEqual(current["device-1"]["group_paths"], ["MAIN / Ely S0836 / Checkout"])
            self.assertEqual(current["sql-only-device"]["group_paths"], ["MAIN / SQL-only group"])
            self.assertEqual(current["removed-device"]["inventory_status"], "not_in_current_sql")
            self.assertIsNone(current["removed-device"].get("unenrolled_at_utc"))
            self.assertEqual(len(records(publish / "current_inventory.csv")), 3)
            raw_catalog = json_object(publish / "rd_export.json")
            self.assertEqual({row["device_id"] for row in raw_catalog["devices"]}, {"device-1", "removed-device"})
            self.assertEqual({row["device_id"] for row in json_object(publish / "rd_context.json")["devices"]},
                             {"device-1", "removed-device"})
            current_summary = {row["device_id"]: row for row in records(publish / "device_summary_current.csv")}
            self.assertEqual(current_summary["device-1"]["group_name"], "Historical supplied store")
            self.assertEqual(current_summary["device-1"]["current_group_path"], "MAIN / Ely S0836 / Checkout")
            self.assertEqual(json.loads(current_summary["device-1"]["current_group_paths"]), ["MAIN / Ely S0836 / Checkout"])
            self.assertEqual(current_summary["removed-device"]["group_name"], "Previous removed store")
            self.assertEqual(current_summary["removed-device"]["current_group_paths"], "[]")
            self.assertNotIn("sql-only-device", current_summary)

    def test_current_summary_joins_sql_only_rows_already_in_historical_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer, _, _ = self.prepare(temporary)
            summary = customer / "publish/device_summary.csv"
            with summary.open("a", encoding="utf-8") as handle:
                handle.write("sql-only-device,Historical SQL-only store,0\n")
            before = (summary.stat().st_mtime_ns, file_hash(summary))
            refresh(customer)
            current = {row["device_id"]: row for row in records(customer / "publish/device_summary_current.csv")}
            self.assertEqual(current["sql-only-device"]["group_name"], "Historical SQL-only store")
            self.assertEqual(current["sql-only-device"]["current_sql_present"], "True")
            self.assertEqual(current["sql-only-device"]["current_group_path"], "MAIN / SQL-only group")
            self.assertEqual(current["sql-only-device"]["report_samples"], "0")
            self.assertEqual(before, (summary.stat().st_mtime_ns, file_hash(summary)))
            self.assertNotIn("sql-only-device", {row["device_id"] for row in json_object(customer / "publish/rd_export.json")["devices"]})

    def test_refresh_can_reuse_published_package_after_pm_is_removed(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer, historical, _ = self.prepare(temporary)
            refresh(customer)
            (customer / "PM").rename(customer / "PM-retained-outside-source-path")
            before = fingerprints(customer / "publish/raw_dynamic_data")
            with patch("customer_statistic.pm_export._verified_rows", side_effect=AssertionError("Raw rebuild forbidden")):
                refreshed = refresh(customer)
            self.assertEqual(refreshed["device_count"], 2)
            self.assertEqual(before, fingerprints(customer / "publish/raw_dynamic_data"))
            self.assert_historical_unchanged(customer, historical)

    def test_publish_without_pm_builds_from_verified_local_raw_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            sql_snapshot(customer)
            historical = add_historical_evidence(customer)
            refreshed = refresh(customer)
            self.assertEqual(refreshed["device_count"], 1)
            self.assertEqual(refreshed["total_records"], 2)
            self.assertFalse((customer / "PM").exists())
            self.assertTrue((customer / "publish/pm_raw_dynamic_data.zip").is_file())
            self.assert_historical_unchanged(customer, historical)

    def test_invalid_manifest_or_existing_catalog_preserves_publish(self):
        for target in ("identity", "window", "pm_csv", "pm_zip"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                customer, _, built = self.prepare(temporary)
                if target in {"identity", "window"}:
                    catalog_path = customer / "PM/pm_export.json"
                    catalog = json_object(catalog_path)
                    catalog["customer_identity" if target == "identity" else "start_utc"] = (
                        "another-customer" if target == "identity" else "2026-11-30T00:00:00Z")
                    write_json(catalog_path, catalog)
                else:
                    relative = built["devices"][0]["relative_path"] if target == "pm_csv" else built["archive_path"]
                    with (customer / "PM" / relative).open("ab") as handle:
                        handle.write(b"modified")
                before = fingerprints(customer / "publish")
                with self.assertRaises(ExportError):
                    refresh(customer)
                self.assertEqual(before, fingerprints(customer / "publish"))
                self.assertFalse((customer / ".export.lock").exists())

    def test_changed_published_package_stops_without_falling_back_to_pm(self):
        for target in ("csv", "zip"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                customer, _, _ = self.prepare(temporary)
                refresh(customer)
                catalog = json_object(customer / "publish/rd_export.json")
                relative = catalog["devices"][0]["relative_path"] if target == "csv" else catalog["archive_path"]
                with (customer / "publish" / relative).open("ab") as handle:
                    handle.write(b"modified published package")
                before, pm_before = fingerprints(customer / "publish"), fingerprints(customer / "PM")
                with self.assertRaises(ExportError):
                    refresh(customer)
                self.assertEqual(before, fingerprints(customer / "publish"))
                self.assertEqual(pm_before, fingerprints(customer / "PM"))
                self.assertFalse((customer / ".export.lock").exists())

    def test_missing_or_stale_sql_does_not_label_unknown_inventory_unenrolled(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer, historical, _ = self.prepare(temporary)
            refresh(customer)
            sql_path = customer / "metadata/sql_inventory.json"
            stale = json_object(sql_path)
            stale["observed_at_utc"] = "2026-12-01T00:00:00Z"
            write_json(sql_path, stale)
            pm_before = fingerprints(customer / "PM")
            refresh(customer)
            publish = customer / "publish"
            self.assertFalse(json_object(publish / "group_hierarchy.json")["available"])
            catalog = json_object(publish / "rd_export.json")
            for row in catalog["devices"]:
                self.assertEqual(row["inventory_status"], "sql_inventory_unavailable")
                self.assertEqual(row["group_paths"], [])
                self.assertIsNone(row["current_sql_present"])
            self.assertEqual(pm_before, fingerprints(customer / "PM"))
            self.assert_historical_unchanged(customer, historical)

    def test_only_bound_mongo_comparison_is_copied_and_stale_downloads_retire(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer, historical, _ = self.prepare(temporary)
            comparison = mongo_fixture(customer)
            with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison", return_value=comparison):
                refresh(customer)
            publish = customer / "publish"
            for suffix in ("json", "csv"):
                name = "mongodb_comparison." + suffix
                self.assertEqual((publish / name).read_bytes(), (customer / "metadata" / name).read_bytes())
            self.assertFalse((publish / "mongodb_inventory.json").exists())
            self.assertNotIn("DO-NOT-COPY-RAW-MONGO-DOCUMENTS", (publish / "report.html").read_text(encoding="utf-8"))
            with patch("customer_statistic.mongodb_inventory.load_mongodb_comparison",
                       side_effect=MongoInventoryError("Saved comparison is stale.")):
                refresh(customer)
            self.assertFalse((publish / "mongodb_comparison.csv").exists())
            self.assertFalse((publish / "mongodb_comparison.json").exists())
            self.assertFalse(json_object(publish / "rd_context.json")["mongodb_comparison"]["available"])
            self.assert_historical_unchanged(customer, historical)

    def test_failure_during_report_install_rolls_back_all_owned_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer, _, _ = self.prepare(temporary)
            refresh(customer)
            publish = customer / "publish"
            before = fingerprints(publish)
            pm_before = fingerprints(customer / "PM")
            original, failures = Path.replace, []

            def fail_report_once(source, target):
                if source.name == "report.html" and "stage" in source.parent.name and not failures:
                    failures.append(True)
                    raise PermissionError("simulated report install failure")
                return original(source, target)

            with patch.object(Path, "replace", autospec=True, side_effect=fail_report_once):
                with self.assertRaises(PermissionError):
                    refresh(customer)
            self.assertEqual(len(failures), 1)
            self.assertEqual(before, fingerprints(publish))
            self.assertEqual(pm_before, fingerprints(customer / "PM"))
            self.assertFalse((customer / ".export.lock").exists())
            self.assertFalse(list(customer.glob(".pm-stage-*")))
            self.assertFalse(list(customer.glob(".rd-stage-*")))

    def test_analyze_cli_releases_analysis_lock_before_rd_refresh(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            settings = Settings(root=customer.parent, customer_identity=IDENTITY, customer_name="example")
            context, calls = json_object(customer / "publish/analysis.json"), []

            def analyze(directory, identity, name):
                self.assertEqual((directory, identity, name), (customer, IDENTITY, "example"))
                self.assertTrue((customer / ".export.lock").is_file())
                calls.append("analyze")
                return context

            def publish(directory, identity, name, *, analysis_context):
                self.assertEqual((directory, identity, name), (customer, IDENTITY, "example"))
                self.assertIs(analysis_context, context)
                self.assertFalse((customer / ".export.lock").exists())
                calls.append("publish")
                return {"index_html": str(customer / "publish/index.html")}

            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.analysis.analyze_customer", side_effect=analyze), \
                 patch("customer_statistic.publish_workspace.refresh_publish_workspace", side_effect=publish), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(main(["analyze"]), 0)
            self.assertEqual(calls, ["analyze", "publish"])
            self.assertFalse((customer / ".export.lock").exists())

    def test_failed_analysis_does_not_publish_rd_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            settings = Settings(root=customer.parent, customer_identity=IDENTITY, customer_name="example")
            publisher = Mock()
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.analysis.analyze_customer", side_effect=ExportError("Invalid saved export.")), \
                 patch("customer_statistic.publish_workspace.refresh_publish_workspace", publisher), \
                 redirect_stderr(io.StringIO()):
                self.assertEqual(main(["analyze"]), 2)
            publisher.assert_not_called()
            self.assertFalse((customer / ".export.lock").exists())

    def test_refresh_publish_cli_dispatch_is_offline(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            settings = Settings(root=customer.parent, customer_identity=IDENTITY, customer_name="example")
            publisher = Mock(return_value={"index_html": str(customer / "publish/index.html")})
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.cli.AzureQueryClient", side_effect=AssertionError("Azure request forbidden")), \
                 patch("customer_statistic.publish_workspace.refresh_publish_workspace", publisher), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(main(["refresh-publish"]), 0)
            publisher.assert_called_once_with(customer, IDENTITY, "example")


if __name__ == "__main__":
    unittest.main()
