import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.static_data import load_static_inventory

UTC = timezone.utc


class StaticDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "static" / "run").mkdir(parents=True)
        (self.root / "metadata").mkdir()
        self.start = datetime(2026, 11, 29, tzinfo=UTC)
        self.end = self.start + timedelta(days=30)
        self.device = "device-target"
        self.parent = {"customer_identity": "target", "run_id": "run-one", "app_insights_app_id": "app-one"}
        (self.root / "export_manifest.json").write_text(json.dumps(self.parent), encoding="utf-8")

    def row(self, day, **payload):
        stamp = (self.start+timedelta(days=day)).isoformat()
        return {"logged_at_utc": stamp, "device_timestamp_utc": stamp, "data_type": 0, "customer_identity": "target", "device_id": self.device, "static_data": payload, "item_count": 1}

    def run_inventory(self, rows, **manifest_overrides):
        path = self.root / "static" / "run" / "data.jsonl"
        path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
        manifest = {"customer_identity": "target", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "status": "complete", "parent_run_id": "run-one", "app_insights_app_id": "app-one", "slices": {"one": {"status": "complete", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "path": "static/run/data.jsonl", "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "row_count": len(rows)}}}
        manifest.update(manifest_overrides)
        (self.root / "static_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return load_static_inventory(self.root, "target", self.start, self.end)

    def test_latest_server_observation_supplies_name_product_and_manufacturer_only(self):
        early = self.row(1, MachineName="old-name", ProductName="old-model", CompanyName="AOPEN")
        latest = self.row(28, machineName="POS-0836", productName="RetailModel", manufacturer="HardwareMaker", os={"installDate": "2025-01-01"}, groupName="unverified-agent-value", enrollDate="2025-01-01")
        latest["device_timestamp_utc"] = (self.start-timedelta(days=2)).isoformat()
        result = self.run_inventory([latest, early])
        device = result["devices"][0]
        self.assertEqual(device["label"], "POS-0836")
        self.assertEqual(device["device_name"], "POS-0836")
        self.assertEqual(device["device_name_source"], device["label_source"])
        self.assertEqual(device["model"], "RetailModel")
        self.assertEqual(device["manufacturer"], "HardwareMaker")
        self.assertEqual(device["static_observed_at_utc"], latest["logged_at_utc"].replace("+00:00", "Z"))
        self.assertEqual(device["group_name"], "")
        self.assertEqual(device["enrolled_at_utc"], "")
        self.assertEqual(device["metadata_source"]["model"]["field_path"], "productName")
        self.assertEqual(device["metadata_source"]["group_name"]["kind"], "unknown")
        self.assertEqual(result["customer_identity"], "target")
        self.assertEqual(result["parent_run_id"], "run-one")
        self.assertEqual(result["app_insights_app_id"], "app-one")
        self.assertEqual(device["static_age_hours_at_window_end"], 48)
        self.assertTrue(device["static_snapshot_older_than_expected_interval"])

    def test_hourly_freshness_is_measured_at_frozen_end_and_conflicting_device_is_rejected(self):
        recent = self.row(29+23.5/24, machineName="Recent POS", deviceId=self.device)
        result = self.run_inventory([recent])
        self.assertEqual(result["devices"][0]["static_age_hours_at_window_end"], 0.5)
        self.assertFalse(result["devices"][0]["static_snapshot_older_than_expected_interval"])
        with self.assertRaisesRegex(ValueError, "device identity"):
            self.run_inventory([self.row(1, deviceId="other-target")])

    def test_v1_company_name_is_not_assumed_hardware_manufacturer(self):
        result = self.run_inventory([self.row(1, MachineName="legacy", ProductName="Legacy Model", CompanyName="Brand")])
        device = result["devices"][0]
        self.assertEqual(device["label"], "legacy")
        self.assertEqual(device["model"], "Legacy Model")
        self.assertEqual(device["manufacturer"], "")
        self.assertEqual(device["static_observation_period"], "baseline_only")

    def test_manual_nonblank_overrides_static_without_changing_original_file(self):
        path = self.root / "metadata" / "devices.csv"
        original = b'device_id,label,group_name,enrolled_at_utc,model\ndevice-target,My POS,Ely S0836,2026-12-24T10:00:00Z,\n'
        path.write_bytes(original)
        result = self.run_inventory([self.row(20, machineName="auto-name", productName="Auto Model", manufacturer="Maker")])
        device = result["devices"][0]
        self.assertEqual(device["label"], "My POS")
        self.assertEqual(device["model"], "Auto Model")
        self.assertEqual(device["group_name"], "Ely S0836")
        self.assertEqual(device["enrolled_at_utc"], "2026-12-24T10:00:00Z")
        self.assertEqual(device["metadata_source"]["label"]["kind"], "manual_csv")
        self.assertEqual(device["metadata_source"]["model"]["kind"], "static_snapshot")
        self.assertEqual(path.read_bytes(), original)
        for name in ("device_inventory.csv", "device_inventory.json", "static_field_catalog.csv"):
            self.assertTrue((self.root / "publish" / name).exists())

    def test_missing_static_manifest_preserves_manual_inventory_and_marks_unavailable(self):
        result = load_static_inventory(self.root, "target", self.start, self.end, {self.device: {"label": "Manual", "model": "M"}})
        self.assertFalse(result["available"])
        self.assertEqual(result["devices"][0]["label"], "Manual")
        self.assertEqual(result["records"], 0)
        self.assertIsNone(result["devices"][0]["static_observed_at_utc"])
        self.assertEqual(result["parent_run_id"], "run-one")

    def test_binding_mismatch_and_window_mismatch_do_not_reuse_static_values(self):
        for overrides in ({"parent_run_id": "old-run"}, {"app_insights_app_id": "other-app"}, {"start_utc": (self.start-timedelta(days=1)).isoformat()}):
            result = self.run_inventory([self.row(1, machineName="wrong-run")], **overrides)
            self.assertFalse(result["available"])
            self.assertEqual(result["devices"], [])
            self.assertEqual(result["export_status"], "unavailable")

    def test_corrupt_hash_is_partial_and_foreign_customer_stops(self):
        self.run_inventory([self.row(1, machineName="POS")])
        (self.root / "static" / "run" / "data.jsonl").write_text("{}\n", encoding="utf-8")
        result = load_static_inventory(self.root, "target", self.start, self.end)
        self.assertEqual(result["export_status"], "partial")
        self.assertEqual(result["records"], 0)
        row = self.row(1)
        row["customer_identity"] = "another"
        with self.assertRaisesRegex(ValueError, "foreign customer identity"):
            self.run_inventory([row])

    def test_latest_snapshot_missing_field_does_not_reuse_older_name_and_catalog_covers_all(self):
        result = self.run_inventory([self.row(1, machineName="Old name", productName="Model"), self.row(28, productName="Model2")])
        self.assertEqual(result["devices"][0]["label"], "")
        self.assertEqual(result["devices"][0]["metadata_source"]["label"]["kind"], "unknown")
        fields = {row["field_path"]: row for row in result["field_catalog"]}
        self.assertEqual(fields["machineName"]["records_present"], 1)
        self.assertEqual(fields["machineName"]["coverage_percent"], 50)
        self.assertEqual(result["export_status"], "complete")

    def test_analysis_enriches_static_and_manual_metadata_before_cohort_calculation(self):
        from customer_statistic.analysis import analyze_customer
        enrolled = self.end-timedelta(days=2)
        (self.root / "metadata" / "devices.csv").write_text(f"device_id,label,group_name,enrolled_at_utc,model\n{self.device},Manual POS,Ely S0836,{enrolled.isoformat()},\n", encoding="utf-8")
        self.run_inventory([self.row(27, machineName="Auto POS", productName="Actual Model", manufacturer="Maker")])
        (self.root / "raw").mkdir()
        (self.root / "connection").mkdir()
        for relative in ("raw/empty.jsonl", "connection/empty.jsonl"):
            (self.root / relative).write_bytes(b"")
        digest = hashlib.sha256(b"").hexdigest()
        parent = {**self.parent, "status": "complete", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "slices": {"one": {"status": "complete", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "path": "raw/empty.jsonl", "connection_path": "connection/empty.jsonl", "sha256": digest, "connection_sha256": digest, "row_count": 0, "connection_row_count": 0}}}
        (self.root / "export_manifest.json").write_text(json.dumps(parent), encoding="utf-8")
        result = analyze_customer(self.root, "target", "Customer")
        device = result["devices"][0]
        self.assertEqual(device["label"], "Manual POS")
        self.assertEqual(device["model"], "Actual Model")
        self.assertEqual(device["group_name"], "Ely S0836")
        self.assertEqual(device["cohort"], "newly_enrolled")
        self.assertEqual(device["metadata_source"]["model"]["kind"], "static_snapshot")
        self.assertEqual(result["summary"]["static_records"], 1)
        self.assertEqual(result["summary"]["devices_with_static_snapshot"], 1)


if __name__ == "__main__":
    unittest.main()
