import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest

from customer_statistic.config import Settings
from customer_statistic.exporter import ExportError
from customer_statistic.queries import parse_utc
from customer_statistic.reference_export import reference_device_counts, sync_peripheral_reference


class ReferenceExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.identity = "testcustomer"
        self.device = "device-a-"+self.identity

    def row(self, peripherals, *, usage=10, stamp="2026-11-06T00:00:00Z"):
        return {"customer_identity": self.identity, "device_id": self.device, "data_type": 1,
                "logged_at_utc": stamp, "device_timestamp_utc": stamp,
                "dynamic_data": {"deviceId": self.device, "cpu": {"usageInPercent": usage}, "peripheral": peripherals}}

    def manifest(self, rows):
        path = self.root/"source.jsonl"
        path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
        return {"start_utc": "2026-11-06T00:00:00Z", "end_utc": "2026-11-07T00:00:00Z",
                "slices": {"day": {"status": "complete", "start_utc": "2026-11-06T00:00:00Z",
                                   "end_utc": "2026-11-07T00:00:00Z", "path": path.name,
                                   "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "row_count": len(rows)}}}

    def test_reference_uses_analysis_fingerprint_and_unique_peripheral_ids(self):
        row = self.row([{"nodeId": "one", "status": "Good"}, {"nodeId": "one", "status": "Good"}])
        rows = [row, row.copy(), self.row(row["dynamic_data"]["peripheral"], usage=20)]
        result, quality = reference_device_counts(self.root, self.manifest(rows), self.identity)
        self.assertEqual(result[0]["baseline_count"], 1)
        self.assertEqual(result[0]["valid_samples"], 2)
        self.assertEqual(quality["duplicate_observations"], 1)

    def test_empty_is_valid_zero_missing_ids_are_unknown_and_mode_ties_choose_smaller(self):
        rows = [self.row([], usage=10), self.row([{"nodeId": "one"}], usage=20), self.row([{"status": "Good"}], usage=30)]
        result, quality = reference_device_counts(self.root, self.manifest(rows), self.identity)
        self.assertEqual(result[0]["baseline_count"], 0)
        self.assertEqual(result[0]["valid_samples"], 2)
        self.assertEqual(result[0]["mode_share"], .5)
        self.assertEqual(quality["unusable_peripheral_observations"], 1)

    def test_foreign_suffix_or_payload_identity_cannot_become_reference(self):
        for change in (lambda row: row.update(device_id="foreign-device"),
                       lambda row: row["dynamic_data"].update(deviceId="foreign-device"),
                       lambda row: row["dynamic_data"].update(customer="foreigncustomer")):
            with self.subTest(change=change):
                row = self.row([])
                change(row)
                manifest = self.manifest([row])
                with self.assertRaises(ExportError):
                    reference_device_counts(self.root, manifest, self.identity)

    def test_source_integrity_row_count_and_window_partition_are_required(self):
        for key, value in (("sha256", "0"*64), ("row_count", 99), ("start_utc", "2026-11-06T00:01:00Z")):
            with self.subTest(key=key):
                manifest = self.manifest([self.row([])])
                manifest["slices"]["day"][key] = value
                with self.assertRaises(ExportError):
                    reference_device_counts(self.root, manifest, self.identity)

    def test_sync_preserves_main_window_and_binds_independent_reference(self):
        settings = Settings(root=self.root, customer_identity=self.identity, customer_name="example",
                            app_id="11111111-1111-1111-1111-111111111111", resource_name="EXAMPLE")
        directory = settings.customer_dir
        directory.mkdir()
        main = {"customer_identity": self.identity, "run_id": "main-run", "app_insights_app_id": settings.app_id,
                "start_utc": "2026-11-29T00:00:00.000000Z", "end_utc": "2026-12-29T00:00:00.000000Z"}
        main_bytes = json.dumps(main).encode()
        (directory/"export_manifest.json").write_bytes(main_bytes)
        row = self.row([{"nodeId": "one", "status": "Good"}])
        payload = {**row["dynamic_data"], "DataType": 1}
        trace = {"event_id": 11005, "logged_at_utc": row["logged_at_utc"], "device_id": self.device,
                 "customer_identity": self.identity, "custom_dimensions": {"customerId": self.identity, "deviceId": self.device, "viperdata1": json.dumps(payload)},
                 "raw_message": "", "item_count": 1, "operation_id": "test-operation"}

        class Client:
            def resolve_application(client):
                return settings.app_id

            def query(client, query):
                low, high = [parse_utc(value) for value in re.findall(r"datetime\(([^)]+)\)", query)[:2]]
                rows = [trace] if low <= parse_utc(trace["logged_at_utc"]) < high else []
                return [{"record_count": len(rows)}] if "summarize record_count" in query else rows

        reference = sync_peripheral_reference(settings, client=Client(), progress=lambda _: None)
        self.assertEqual((directory/"export_manifest.json").read_bytes(), main_bytes)
        self.assertEqual(reference["reference_start_utc"], "2026-11-06T00:00:00.000000Z")
        self.assertEqual(reference["reference_end_utc"], main["start_utc"])
        self.assertEqual(reference["parent_run_id"], "main-run")
        self.assertEqual(reference["devices"][0]["baseline_count"], 1)
        source = directory/reference["source_manifest"]
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), reference["source_manifest_sha256"])
        self.assertEqual(hashlib.sha256(json.dumps(reference["devices"], ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest(), reference["results_sha256"])
        self.assertTrue((directory/"metadata/peripheral_count_reference.json").is_file())


if __name__ == "__main__":
    unittest.main()
