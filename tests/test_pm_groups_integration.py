"""SQL group joins must refresh PM evidence without rewriting raw observations."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import csv
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from customer_statistic.cli import main
from customer_statistic.dashboard import render_dashboard
from customer_statistic.exporter import ExportError, file_hash, write_json
from customer_statistic.pm_workspace import GROUP_EVIDENCE_FILES, build_pm_workspace, refresh_pm_workspace
from customer_statistic.queries import parse_utc, utc_text
from test_pm_workspace import END, IDENTITY, fixture, snapshot


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def sql_snapshot(customer: Path, *, multiple_parents: bool = False) -> dict:
    (customer / "metadata").mkdir(exist_ok=True)
    groups = [{"group_id": key, "group_name": name, "status_id": 1}
              for key, name in ((1, "MAIN"), (2, "Ely S0836"), (3, "Checkout"), (4, "Empty group"), (5, "SQL-only group"))]
    edges = [{"parent_group_id": parent, "child_group_id": child}
             for parent, child in ((1, 2), (2, 3), (1, 4), (1, 5))]
    if multiple_parents:
        groups.append({"group_id": 6, "group_name": "Second root", "status_id": 1})
        edges.append({"parent_group_id": 6, "child_group_id": 3})
    value = {"schema_version": 1, "customer_identity": IDENTITY, "customer_id": 195,
             "snapshot_id": "sql-integration-snapshot", "source": "sql", "snapshot_kind": "current_inventory",
             "observed_at_utc": utc_text(datetime.now(timezone.utc)), "complete": True, "verified": True,
             "devices": [{"device_id": "device-1", "node_id": 1, "device_name": "Current SQL terminal", "model_id": 8, "state_id": 1},
                         {"device_id": "sql-only-device", "node_id": 90, "device_name": "Not observed in raw period"}],
             "groups": groups, "relationships": edges,
             "memberships": [{"device_id": "device-1", "group_id": 3}, {"device_id": "sql-only-device", "group_id": 5}]}
    write_json(customer / "metadata/sql_inventory.json", value)
    return value


def add_removed_raw_device(customer: Path) -> None:
    """Add one retained historical row whose device no longer exists in SQL."""
    source = customer / "raw/current.jsonl"
    first = json.loads(source.read_text().splitlines()[0])
    first.update(device_id="removed-device", logged_at_utc="2026-12-01T13:00:00Z")
    with source.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(first) + "\n")
    manifest_path = customer / "export_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest.update(row_count=3, source_record_count=3)
    manifest["slices"]["one"].update(row_count=3, source_record_count=3, sha256=file_hash(source))
    write_json(manifest_path, manifest)
    context_path = customer / "publish/analysis.json"
    context = json.loads(context_path.read_text())
    context["summary"]["records_used"] = 3
    context["devices"].append({"device_id": "removed-device", "report_samples": 1})
    write_json(context_path, context)
    (customer / "publish/report.html").write_text(render_dashboard(context), encoding="utf-8")
    (customer / "metadata").mkdir(exist_ok=True)
    (customer / "metadata/devices.csv").write_text(
        "device_id,label,group_name,enrolled_at_utc,model\n"
        "device-1,PM label,Historical supplied store,,\n"
        "removed-device,Removed POS,Previous removed store,,\n", encoding="utf-8")


def raw_fingerprint(customer: Path) -> dict:
    pm = customer / "PM"
    paths = [path for path in (pm / "raw_dynamic_data").rglob("*") if path.is_file()]
    paths.append(pm / "pm_raw_dynamic_data.zip")
    return {path.relative_to(pm).as_posix(): (path.stat().st_mtime_ns, file_hash(path)) for path in paths}


class PmGroupsIntegrationTests(unittest.TestCase):
    def test_sql_refresh_writes_five_evidence_files_and_preserves_raw_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            add_removed_raw_device(customer)
            built = build_pm_workspace(customer, IDENTITY, "example", progress=None)
            pm = customer / "PM"
            (pm / "pm-notes.txt").write_text("PM-authored notes")
            original_raw, original_publish = raw_fingerprint(customer), snapshot(customer / "publish")
            expected = sql_snapshot(customer)
            with patch("customer_statistic.pm_export.export_device_csvs", side_effect=AssertionError("Raw rebuild forbidden")), \
                 patch("customer_statistic.pm_export._verified_rows", side_effect=AssertionError("Raw reparse forbidden")):
                refreshed = refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertTrue(refreshed["raw_csv_package_reused"])
            self.assertEqual(refreshed["archive_sha256"], built["archive_sha256"])
            self.assertEqual(original_raw, raw_fingerprint(customer))
            self.assertEqual(original_publish, snapshot(customer / "publish"))
            self.assertEqual((pm / "pm-notes.txt").read_text(), "PM-authored notes")
            self.assertEqual(len(GROUP_EVIDENCE_FILES), 5)
            self.assertTrue(all((pm / name).is_file() for name in GROUP_EVIDENCE_FILES))
            catalog = json.loads((pm / "pm_export.json").read_text())
            by_device = {row["device_id"]: row for row in catalog["devices"]}
            self.assertEqual(set(by_device), {"device-1", "removed-device"})
            self.assertEqual(by_device["device-1"]["group_paths"], ["MAIN / Ely S0836 / Checkout"])
            self.assertEqual(by_device["device-1"]["historical_group_name"], "Historical supplied store")
            self.assertEqual(by_device["removed-device"]["inventory_status"], "not_in_current_sql")
            self.assertEqual(by_device["removed-device"]["group_paths"], [])
            self.assertEqual(by_device["removed-device"]["group_name"], "")
            self.assertIsNone(by_device["removed-device"]["unenrolled_at_utc"])
            self.assertEqual(by_device["removed-device"]["historical_group_name"], "Previous removed store")
            nodes = {int(row["group_id"]): row for row in read_csv(pm / "groups.csv")}
            self.assertEqual(len(nodes), 5)
            self.assertEqual(nodes[4]["sql_device_count"], "0")
            self.assertEqual(nodes[5]["sql_device_count"], "1")
            self.assertEqual(nodes[5]["raw_device_count"], "0")
            self.assertEqual(len(read_csv(pm / "group_relationships.csv")), 4)
            mapping = {row["device_id"]: row for row in read_csv(pm / "devices_with_groups.csv")}
            self.assertEqual(json.loads(mapping["device-1"]["group_paths"]), ["MAIN / Ely S0836 / Checkout"])
            self.assertEqual(mapping["removed-device"]["unenrolled_at_utc"], "")
            self.assertEqual(mapping["removed-device"]["inventory_status"], "not_in_current_sql")
            self.assertEqual(mapping["removed-device"]["sql_snapshot_id"], expected["snapshot_id"])
            hierarchy = json.loads((pm / "group_hierarchy.json").read_text())
            self.assertTrue(hierarchy["available"])
            self.assertEqual(hierarchy["not_in_current_sql_count"], 1)
            self.assertEqual(hierarchy["sql_device_count"], 2)
            context = json.loads((pm / "analysis.json").read_text())
            context_devices = {row["device_id"]: row for row in context["devices"]}
            self.assertEqual(context_devices["device-1"]["group_paths"], by_device["device-1"]["group_paths"])
            self.assertEqual(context_devices["removed-device"]["inventory_status"], "not_in_current_sql")
            self.assertEqual(context_devices["removed-device"]["metadata_source"]["group_name"]["kind"], "sql_current")
            self.assertTrue(set(GROUP_EVIDENCE_FILES) <= set(context["pm_available_evidence"]))

    def test_current_membership_csv_preserves_each_parent_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            sql_snapshot(customer, multiple_parents=True)
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            rows = read_csv(customer / "PM/device_group_memberships.csv")
            self.assertEqual(len(rows), 2)
            self.assertEqual({row["group_path"] for row in rows}, {"MAIN / Ely S0836 / Checkout", "Second root / Checkout"})
            self.assertEqual({row["group_id"] for row in rows}, {"3"})
            self.assertEqual(len(read_csv(customer / "PM/devices_with_groups.csv")), 1)

    def test_missing_or_stale_sql_snapshot_clears_current_mapping_without_unenrollment_claim(self):
        for remove in (True, False):
            with self.subTest(remove=remove), tempfile.TemporaryDirectory() as tmp:
                customer = fixture(Path(tmp))
                sql_snapshot(customer)
                build_pm_workspace(customer, IDENTITY, "example", progress=None)
                before = raw_fingerprint(customer)
                source = customer / "metadata/sql_inventory.json"
                if remove:
                    source.unlink()
                else:
                    document = json.loads(source.read_text())
                    document["observed_at_utc"] = utc_text(parse_utc(END) - timedelta(seconds=1))
                    write_json(source, document)
                refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
                self.assertEqual(before, raw_fingerprint(customer))
                hierarchy = json.loads((customer / "PM/group_hierarchy.json").read_text())
                self.assertFalse(hierarchy["available"])
                self.assertEqual(hierarchy["not_in_current_sql_count"], 0)
                row = read_csv(customer / "PM/devices_with_groups.csv")[0]
                self.assertEqual(row["inventory_status"], "sql_inventory_unavailable")
                self.assertEqual(json.loads(row["group_paths"]), [])
                self.assertEqual(read_csv(customer / "PM/groups.csv"), [])
                self.assertEqual(read_csv(customer / "PM/group_relationships.csv"), [])

    def test_sync_sql_cli_refreshes_only_after_import_lock_is_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            (customer / "PM").mkdir()
            (customer / "PM/pm_export.json").write_text("{}")
            settings = SimpleNamespace(customer_identity=IDENTITY, customer_name="example",
                                       validate_customer=Mock(), validate_sql=Mock())
            def imported(*args, **kwargs):
                self.assertTrue((customer / ".export.lock").exists())
                return {"devices": [{}], "groups": [{}], "relationships": []}
            def refreshed(*args, **kwargs):
                self.assertFalse((customer / ".export.lock").exists())
                return {"index_html": str(customer / "PM/index.html")}
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.cli.initialize_customer", return_value=customer), \
                 patch("customer_statistic.sql_inventory.import_sql_inventory", side_effect=imported) as importer, \
                 patch("customer_statistic.pm_workspace.refresh_pm_workspace", side_effect=refreshed) as refresh, \
                 patch("customer_statistic.cli.AzureQueryClient", side_effect=AssertionError("Azure query forbidden")), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sync-sql"]), 0)
            importer.assert_called_once()
            refresh.assert_called_once_with(customer, IDENTITY, "example")

    def test_sync_sql_cli_no_refresh_flag_saves_snapshot_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            settings = SimpleNamespace(customer_identity=IDENTITY, customer_name="example",
                                       validate_customer=Mock(), validate_sql=Mock())
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.cli.initialize_customer", return_value=customer), \
                 patch("customer_statistic.sql_inventory.import_sql_inventory", return_value={"devices": [], "groups": [], "relationships": []}) as importer, \
                 patch("customer_statistic.pm_workspace.refresh_pm_workspace") as refresh, redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sync-sql", "--no-refresh-pm"]), 0)
            importer.assert_called_once()
            refresh.assert_not_called()
            self.assertFalse((customer / ".export.lock").exists())

    def test_failed_sql_import_does_not_refresh_pm(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer = fixture(Path(tmp))
            settings = SimpleNamespace(customer_identity=IDENTITY, customer_name="example",
                                       validate_customer=Mock(), validate_sql=Mock())
            with patch("customer_statistic.cli.load_settings", return_value=settings), \
                 patch("customer_statistic.cli.initialize_customer", return_value=customer), \
                 patch("customer_statistic.sql_inventory.import_sql_inventory", side_effect=ExportError("Safe SQL import failure")), \
                 patch("customer_statistic.pm_workspace.refresh_pm_workspace") as refresh, \
                 redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["sync-sql"]), 2)
            refresh.assert_not_called()
            self.assertFalse((customer / ".export.lock").exists())


if __name__ == "__main__":
    unittest.main()

