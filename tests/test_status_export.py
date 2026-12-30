from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import tempfile
import unittest

from customer_statistic.azure import SplitRequired
from customer_statistic.config import Settings
from customer_statistic.exporter import ExportError, initialize_customer
from customer_statistic.status_export import StatusExporter, build_status_query, normalize_status_source

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
IDENTITY = "customer-test"


def source(at=START, event=11001):
    return {"event_id": event, "logged_at_utc": at.isoformat(), "device_id": "machine-" + IDENTITY,
            "raw_message": "(NoSqlWrapper) AnalysisDeviceStatusAsync_v2: (deviceStatus) deviceId: machine-" + IDENTITY + ", status: GOOD",
            "custom_dimensions": {}, "recorded_customer_identity": "", "item_count": 1,
            "operation_id": "invocation-1"}


class FakeStatusClient:
    def __init__(self, rows, split=False, mismatch=False):
        self.rows, self.split, self.mismatch, self.calls = rows, split, mismatch, []
    def resolve_application(self):
        return "test-app"
    def query(self, query):
        self.calls.append(query)
        start, end = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in re.findall(r"datetime\((.*?)\)", query)]
        if self.split and end-start > timedelta(hours=1):
            raise SplitRequired("test limit")
        rows = [row for row in self.rows if start <= datetime.fromisoformat(row["logged_at_utc"]) < end]
        return [{"record_count": len(rows) + int(self.mismatch)}] if "record_count = count()" in query else rows


class StatusExportTests(unittest.TestCase):
    def setup_export(self, root, hours=2):
        settings = Settings(root=Path(root), customer_identity=IDENTITY, customer_name="customer")
        directory = initialize_customer(settings)
        (directory/"export_manifest.json").write_text(json.dumps({
            "customer_identity": IDENTITY, "run_id": "main-1", "app_insights_app_id": "test-app",
            "start_utc": START.isoformat(), "end_utc": (START+timedelta(hours=hours)).isoformat(),
            "status": "complete"}))
        return settings

    def test_query_filters_suffix_and_specific_status_patterns(self):
        query = build_status_query(IDENTITY, START, START+timedelta(days=1))
        self.assertIn('endswith_cs strcat("-", targetCustomer)', query)
        self.assertIn('message contains "(ResetStatus)"', query)
        self.assertIn('message contains "AnalysisDeviceStatusAsync"', query)
        self.assertIn(r'\bdeviceId\s*:', query)
        self.assertNotIn("\b", query)  # No Python backspace escape in the KQL regex.
        self.assertNotIn("| take", query)

    def test_empty_timer_customer_identity_uses_exact_device_suffix(self):
        row = normalize_status_source(source(), IDENTITY)
        self.assertEqual(row["customer_identity"], IDENTITY)
        self.assertEqual(row["recorded_customer_identity"], "")
        self.assertEqual(row["identity_basis"], "device_id_suffix")
        bad = source(); bad["device_id"] = "foreign-other-customer"
        with self.assertRaises(ExportError):
            normalize_status_source(bad, IDENTITY)

    def test_message_device_id_fallback_and_logged_identity_provenance(self):
        row = source(); row.pop("device_id"); row["recorded_customer_identity"] = IDENTITY
        result = normalize_status_source(row, IDENTITY)
        self.assertEqual(result["device_id"], "machine-"+IDENTITY)
        self.assertEqual(result["identity_basis"], "logged_customer")

    def test_counted_split_export_and_resume_preserve_main_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.setup_export(root)
            original = (settings.customer_dir/"export_manifest.json").read_bytes()
            client = FakeStatusClient([source(), source(START+timedelta(minutes=30),2000)], split=True)
            result = StatusExporter(settings, client, progress=lambda _:None).export(slice_hours=2)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["row_count"], 2)
            self.assertEqual(result["metrics_record_count"], 1)
            self.assertEqual(result["status_source_record_count"], 1)
            self.assertEqual((settings.customer_dir/"export_manifest.json").read_bytes(), original)
            cached = FakeStatusClient([])
            StatusExporter(settings, cached, progress=lambda _:None).export()
            self.assertEqual(cached.calls, [])

    def test_changed_parent_window_starts_separate_status_run(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.setup_export(root)
            old = StatusExporter(settings, FakeStatusClient([source()]), progress=lambda _:None).export()
            path = settings.customer_dir/"export_manifest.json"; parent=json.loads(path.read_text()); parent["run_id"]="main-2";path.write_text(json.dumps(parent))
            new = StatusExporter(settings, FakeStatusClient([source()]), progress=lambda _:None).export()
            self.assertNotEqual(old["run_id"],new["run_id"])
            self.assertTrue(list((settings.customer_dir/"manifests").glob("status_*.json")))
            old_file=settings.customer_dir/next(v["path"] for v in old["slices"].values() if v["status"]=="complete")
            self.assertTrue(old_file.exists())


if __name__ == "__main__":
    unittest.main()

