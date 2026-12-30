from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from customer_statistic.group_hierarchy import GroupHierarchyError, enrich_group_catalog
from customer_statistic.queries import utc_text


IDENTITY = "customer-test"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
END = NOW - timedelta(days=1)
START = END - timedelta(days=30)


def group(number, name):
    return {"group_id": number, "group_name": name, "group_uuid": f"group-{number}", "status_id": 1}


class GroupHierarchyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.customer = Path(self.temporary.name) / "customer"
        (self.customer / "metadata").mkdir(parents=True)
        self.descriptor = {
            "customer_identity": IDENTITY, "run_id": "current", "start_utc": utc_text(START), "end_utc": utc_text(END),
            "devices": [{"device_id": "device-A", "record_count": 3, "group_name": "Old manual store",
                         "metadata_source": {"group_name": {"kind": "manual_csv", "source": "metadata/devices.csv"}}}],
        }
        (self.customer / "customer.json").write_text(json.dumps({"customer_identity": IDENTITY}))
        (self.customer / "export_manifest.json").write_text(json.dumps({
            "customer_identity": IDENTITY, "run_id": "current", "start_utc": utc_text(START), "end_utc": utc_text(END),
        }))
        self.snapshot = {
            "schema_version": 1, "customer_identity": IDENTITY, "customer_id": 195,
            "snapshot_id": "snapshot-1", "observed_at_utc": utc_text(NOW), "source": "sql",
            "snapshot_kind": "current_inventory", "complete": True, "verified": True,
            "devices": [{"device_id": "device-A", "node_id": 1, "device_name": "Current SQL POS", "model_id": 8, "state_id": 1}],
            "groups": [group(1, "MAIN"), group(2, "Ely S0836"), group(3, "Checkout")],
            "memberships": [{"device_id": "device-A", "group_id": 3}],
            "relationships": [{"parent_group_id": 1, "child_group_id": 2}, {"parent_group_id": 2, "child_group_id": 3}],
        }

    def run_enrichment(self, snapshot=True):
        if snapshot:
            (self.customer / "metadata/sql_inventory.json").write_text(json.dumps(self.snapshot), encoding="utf-8")
        return enrich_group_catalog(self.customer, self.descriptor, IDENTITY)

    def test_full_path_and_sql_provenance_preserve_input_and_raw_catalog_fields(self):
        before = deepcopy(self.descriptor)
        result = self.run_enrichment()
        row = result["devices"][0]
        self.assertEqual(self.descriptor, before)
        self.assertEqual(row["group_paths"], ["MAIN / Ely S0836 / Checkout"])
        self.assertEqual(row["group_ids"], [3])
        self.assertEqual(row["group_ancestor_ids"], [1, 2, 3])
        self.assertEqual(row["group_name"], "Checkout")
        self.assertEqual(row["historical_group_name"], "Old manual store")
        self.assertEqual(row["record_count"], 3)
        self.assertEqual(row["inventory_status"], "present_in_current_sql")
        self.assertTrue(row["current_sql_present"])
        self.assertEqual(row["metadata_source"]["group_name"]["kind"], "sql_current")
        self.assertEqual(row["metadata_sources"]["group_name"]["observed_at_utc"], utc_text(NOW))
        self.assertEqual(row["current_sql_device_name"], "Current SQL POS")
        self.assertTrue(result["group_hierarchy"]["available"])

    def test_multiple_parents_preserve_all_paths(self):
        self.snapshot["groups"] = [group(1, "MAIN"), group(2, "Second root"), group(3, "Shared store")]
        self.snapshot["relationships"] = [{"parent_group_id": 1, "child_group_id": 3}, {"parent_group_id": 2, "child_group_id": 3}]
        result = self.run_enrichment()
        self.assertEqual(result["devices"][0]["group_paths"], ["MAIN / Shared store", "Second root / Shared store"])
        self.assertEqual(result["group_hierarchy"]["roots"], [1, 2])

    def test_sql_registration_keeps_stored_timezone_unknown_and_does_not_set_enrollment(self):
        stamp = "2026-05-28T16:42:31.450000"
        self.snapshot["devices"][0]["registered_at_sql"] = stamp
        self.descriptor["devices"][0].update(enrolled_at_utc="", cohort="enrollment_unknown")
        before = deepcopy(self.descriptor)
        row = self.run_enrichment()["devices"][0]
        self.assertEqual(row["sql_registered_at"], stamp)
        self.assertEqual(row["registered_at_sql"], stamp)
        self.assertEqual(row["sql_registered_at_timezone"], "unconfirmed")
        self.assertEqual(row["enrolled_at_utc"], "")
        self.assertEqual(row["cohort"], "enrollment_unknown")
        source = row["metadata_source"]["sql_registered_at"]
        self.assertEqual(source["field_path"], "ViperNode.RegisterDate")
        self.assertEqual(source["timezone_status"], "unconfirmed")
        self.assertEqual(source["kind"], "sql_current")
        self.assertEqual(self.descriptor, before)

    def test_missing_or_unavailable_current_sql_date_does_not_reuse_old_date(self):
        for available in (True, False):
            with self.subTest(available=available):
                self.descriptor["devices"][0].update(sql_registered_at="2020-01-01T00:00:00", registered_at_sql="2020-01-01T00:00:00")
                self.descriptor["devices"][0]["metadata_source"]["sql_registered_at"] = {"kind": "sql_current"}
                if not available:
                    self.snapshot["complete"] = False
                row = self.run_enrichment()["devices"][0]
                self.assertIsNone(row["sql_registered_at"])
                self.assertIsNone(row["registered_at_sql"])
                self.assertIsNone(row["sql_registered_at_timezone"])
                self.assertEqual(row["metadata_source"]["sql_registered_at"]["kind"], "unknown")

    def test_multiple_memberships_and_duplicate_names_remain_id_distinct(self):
        self.snapshot["groups"] = [group(1, "MAIN"), group(2, "Store"), group(3, "Store")]
        self.snapshot["relationships"] = [{"parent_group_id": 1, "child_group_id": 2}, {"parent_group_id": 1, "child_group_id": 3}]
        self.snapshot["memberships"] = [{"device_id": "device-A", "group_id": 2}, {"device_id": "device-A", "group_id": 3}]
        result = self.run_enrichment()
        row = result["devices"][0]
        self.assertEqual(row["group_ids"], [2, 3])
        self.assertEqual(row["group_names"], ["Store", "Store"])
        self.assertEqual([item["group_ids"] for item in row["group_path_entries"]], [[1, 2], [1, 3]])
        self.assertEqual(row["group_paths"], ["MAIN / Store", "MAIN / Store"])
        root = next(item for item in result["group_hierarchy"]["groups"] if item["group_id"] == 1)
        self.assertEqual(root["raw_descendant_device_count"], 1)

    def test_empty_groups_and_sql_only_devices_are_retained(self):
        self.snapshot["groups"].append(group(4, "Empty group"))
        self.snapshot["groups"].append(group(5, "SQL-only group"))
        self.snapshot["relationships"] += [{"parent_group_id": 1, "child_group_id": 4}, {"parent_group_id": 1, "child_group_id": 5}]
        self.snapshot["devices"].append({"device_id": "not-in-raw-data", "node_id": 2})
        self.snapshot["memberships"].append({"device_id": "not-in-raw-data", "group_id": 5})
        result = self.run_enrichment()
        nodes = {item["group_id"]: item for item in result["group_hierarchy"]["groups"]}
        self.assertEqual(len(nodes), 5)
        self.assertEqual(nodes[4]["raw_device_count"], 0)
        self.assertEqual(nodes[4]["sql_device_count"], 0)
        self.assertEqual(nodes[5]["sql_device_count"], 1)
        self.assertEqual(nodes[5]["raw_device_count"], 0)
        self.assertEqual(nodes[1]["sql_descendant_device_count"], 2)
        self.assertEqual(len(result["devices"]), 1)

    def test_absent_sql_device_is_preserved_without_invented_unenrollment_date(self):
        self.descriptor["devices"].append({"device_id": "removed-device", "record_count": 99, "group_name": "Historical store"})
        result = self.run_enrichment()
        row = next(item for item in result["devices"] if item["device_id"] == "removed-device")
        self.assertEqual(row["inventory_status"], "not_in_current_sql")
        self.assertEqual(row["inventory_status_label"], "Unenrolled (not in current SQL)")
        self.assertFalse(row["current_sql_present"])
        self.assertEqual(row["group_name"], "")
        self.assertEqual(row["group_paths"], [])
        self.assertEqual(row["historical_group_name"], "Historical store")
        self.assertIsNone(row["unenrolled_at_utc"])
        self.assertEqual(row["record_count"], 99)
        self.assertEqual(result["group_hierarchy"]["not_in_current_sql_count"], 1)

    def test_present_device_without_membership_is_unassigned_not_unenrolled(self):
        self.snapshot["memberships"] = []
        result = self.run_enrichment()
        row = result["devices"][0]
        self.assertEqual(row["inventory_status"], "present_unassigned")
        self.assertTrue(row["current_sql_present"])
        self.assertEqual(row["group_name"], "")
        self.assertEqual(result["group_hierarchy"]["unassigned_device_count"], 1)

    def test_verified_empty_inventory_can_establish_sql_absence(self):
        self.snapshot.update(devices=[], memberships=[], groups=[], relationships=[])
        result = self.run_enrichment()
        self.assertTrue(result["group_hierarchy"]["available"])
        self.assertEqual(result["devices"][0]["inventory_status"], "not_in_current_sql")

    def test_missing_snapshot_is_unknown_not_unenrolled(self):
        result = self.run_enrichment(snapshot=False)
        self.assertFalse(result["group_hierarchy"]["available"])
        row = result["devices"][0]
        self.assertEqual(row["inventory_status"], "sql_inventory_unavailable")
        self.assertIsNone(row["current_sql_present"])
        self.assertEqual(row["group_name"], "")
        self.assertEqual(row["historical_group_name"], "Old manual store")
        self.assertEqual(result["group_hierarchy"]["not_in_current_sql_count"], 0)

    def test_incomplete_foreign_or_failed_snapshot_never_means_unenrolled(self):
        initial = deepcopy(self.snapshot)
        for updates in ({"complete": False}, {"verified": False}, {"customer_identity": "another"},
                        {"source": "manual"}, {"stale": True}, {"refresh_failed": True}, {"schema_version": 2}):
            with self.subTest(updates=updates):
                self.snapshot = {**deepcopy(initial), **updates}
                result = self.run_enrichment()
                self.assertEqual(result["devices"][0]["inventory_status"], "sql_inventory_unavailable")
                self.assertEqual(result["group_hierarchy"]["not_in_current_sql_count"], 0)

    def test_snapshot_older_than_export_end_is_stale_for_current_inference(self):
        self.snapshot["observed_at_utc"] = utc_text(END - timedelta(seconds=1))
        result = self.run_enrichment()
        self.assertFalse(result["group_hierarchy"]["available"])
        self.assertIn("predates", result["group_hierarchy"]["warnings"][0])

    def test_future_snapshot_time_is_not_accepted(self):
        self.snapshot["observed_at_utc"] = utc_text(NOW + timedelta(days=1))
        self.assertFalse(self.run_enrichment()["group_hierarchy"]["available"])

    def test_casefold_match_requires_unique_sql_identity(self):
        self.descriptor["devices"][0]["device_id"] = "DEVICE-A"
        self.snapshot["devices"][0]["device_id"] = "device-a"
        self.snapshot["memberships"][0]["device_id"] = "device-a"
        result = self.run_enrichment()
        row = result["devices"][0]
        self.assertEqual(row["device_id"], "DEVICE-A")
        self.assertEqual(row["sql_device_id"], "device-a")
        self.assertTrue(row["sql_device_id_case_normalized"])
        self.assertEqual(row["group_paths"], ["MAIN / Ely S0836 / Checkout"])

    def test_ambiguous_casefold_identity_is_unknown_not_absent(self):
        self.descriptor["devices"][0]["device_id"] = "DeViCe-A"
        self.snapshot["devices"] = [{"device_id": "device-a"}, {"device_id": "DEVICE-A"}]
        self.snapshot["memberships"] = []
        result = self.run_enrichment()
        self.assertEqual(result["devices"][0]["inventory_status"], "sql_inventory_unavailable")
        self.assertIsNone(result["devices"][0]["current_sql_present"])
        self.assertEqual(result["group_hierarchy"]["unknown_count"], 1)
        self.assertEqual(result["group_hierarchy"]["not_in_current_sql_count"], 0)

    def test_exact_case_match_is_known_but_sql_case_collision_remains_visible(self):
        self.descriptor["devices"][0]["device_id"] = "device-a"
        self.snapshot["devices"] = [{"device_id": "device-a"}, {"device_id": "DEVICE-A"}]
        self.snapshot["memberships"] = []
        result = self.run_enrichment()
        self.assertTrue(result["devices"][0]["current_sql_present"])
        self.assertEqual(result["group_hierarchy"]["casefold_collision_groups"], [["DEVICE-A", "device-a"]])
        self.assertTrue(any("letter case" in item for item in result["group_hierarchy"]["warnings"]))

    def test_cycles_remain_visible_without_an_invented_root_path(self):
        self.snapshot["groups"].append(group(4, "Below cycle"))
        self.snapshot["relationships"] = [{"parent_group_id": 2, "child_group_id": 3},
                                           {"parent_group_id": 3, "child_group_id": 2},
                                           {"parent_group_id": 3, "child_group_id": 4}]
        self.snapshot["memberships"] = [{"device_id": "device-A", "group_id": 4}]
        result = self.run_enrichment()
        hierarchy = result["group_hierarchy"]
        self.assertEqual(hierarchy["cycle_group_ids"], [2, 3])
        self.assertEqual(hierarchy["roots"], [1])
        self.assertEqual(result["devices"][0]["group_paths"], [])
        self.assertTrue(result["devices"][0]["current_sql_present"])
        self.assertEqual(len(hierarchy["groups"]), 4)

    def test_orphan_parent_retains_node_without_inventing_MAIN_path(self):
        self.snapshot["relationships"] = [{"parent_group_id": 999, "child_group_id": 2}, {"parent_group_id": 2, "child_group_id": 3}]
        result = self.run_enrichment()
        hierarchy = result["group_hierarchy"]
        self.assertEqual(hierarchy["missing_group_ids"], [999])
        self.assertEqual(hierarchy["orphan_group_ids"], [2])
        self.assertEqual(result["devices"][0]["group_paths"], [])
        self.assertEqual(hierarchy["roots"], [1])

    def test_missing_membership_group_is_not_unassigned_or_unenrolled(self):
        self.snapshot["memberships"] = [{"device_id": "device-A", "group_id": 999}]
        result = self.run_enrichment()
        row = result["devices"][0]
        self.assertEqual(row["inventory_status"], "present_in_current_sql")
        self.assertEqual(row["group_ids"], [999])
        self.assertEqual(row["group_hierarchy_status"], "unresolved_membership")
        self.assertEqual(result["group_hierarchy"]["missing_group_ids"], [999])

    def test_duplicate_edges_are_collapsed_with_a_visible_warning(self):
        self.snapshot["relationships"].append(deepcopy(self.snapshot["relationships"][0]))
        result = self.run_enrichment()
        self.assertEqual(len(result["group_hierarchy"]["edges"]), 2)
        self.assertTrue(any("duplicate" in warning for warning in result["group_hierarchy"]["warnings"]))

    def test_path_budget_does_not_drop_nodes_or_devices(self):
        self.snapshot["groups"].append(group(4, "Deep group"))
        self.snapshot["relationships"].append({"parent_group_id": 3, "child_group_id": 4})
        self.snapshot["memberships"] = [{"device_id": "device-A", "group_id": 4}]
        with patch("customer_statistic.group_hierarchy.MAX_PATH_DEPTH", 2):
            result = self.run_enrichment()
        self.assertEqual(result["group_hierarchy"]["path_limited_group_ids"], [3, 4])
        self.assertEqual(len(result["group_hierarchy"]["groups"]), 4)
        self.assertEqual(len(result["devices"]), 1)
        self.assertEqual(result["devices"][0]["group_paths"], [])

    def test_changed_manual_group_is_retained_as_reference(self):
        first = self.run_enrichment()
        self.descriptor = first
        self.descriptor["devices"][0]["group_name"] = "Updated manual store"
        self.descriptor["devices"][0]["metadata_source"]["group_name"] = {"kind": "manual_csv"}
        result = self.run_enrichment()
        self.assertEqual(result["devices"][0]["historical_group_name"], "Updated manual store")
        self.assertEqual(result["devices"][0]["group_name"], "Checkout")

    def test_invalid_sql_device_membership_disables_absence_inference(self):
        self.snapshot["memberships"].append({"device_id": "missing-from-sql-devices", "group_id": 2})
        result = self.run_enrichment()
        self.assertFalse(result["group_hierarchy"]["available"])
        self.assertEqual(result["devices"][0]["inventory_status"], "sql_inventory_unavailable")

    def test_stale_or_foreign_raw_catalog_is_rejected(self):
        self.descriptor["run_id"] = "old-run"
        with self.assertRaises(GroupHierarchyError):
            self.run_enrichment()
        self.descriptor["run_id"] = "current"
        self.descriptor["customer_identity"] = "foreign-customer"
        with self.assertRaises(GroupHierarchyError):
            self.run_enrichment()


if __name__ == "__main__":
    unittest.main()

