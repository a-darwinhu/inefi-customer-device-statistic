from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import tempfile
import unittest

from customer_statistic.azure import SplitRequired
from customer_statistic.config import Settings
from customer_statistic.exporter import ExportError, initialize_customer
from customer_statistic.static_export import StaticExporter, build_static_query, normalize_static_source

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
IDENTITY = "customer-test"


def source(at=START, payload=None):
    body = payload if payload is not None else {"dataType": 0, "machineName": "Till|01", "productName": "Edge 19"}
    raw = json.dumps(body)
    return {"logged_at_utc": at.isoformat(), "device_id": "machine-"+IDENTITY,
            "customer_identity": IDENTITY, "raw_message": "prefix|"+raw,
            "custom_dimensions": {"viperdata1": raw}, "item_count": 1}


class FakeStaticClient:
    def __init__(self, rows, split=False):
        self.rows, self.split, self.calls = rows, split, []
    def resolve_application(self):
        return "test-app"
    def query(self, query):
        self.calls.append(query)
        start, end = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in re.findall(r"datetime\((.*?)\)", query)]
        if self.split and end-start > timedelta(hours=1):
            raise SplitRequired("test timeout")
        rows = [row for row in self.rows if start <= datetime.fromisoformat(row["logged_at_utc"]) < end]
        return [{"record_count": len(rows)}] if "record_count = count()" in query else rows


class StaticExportTests(unittest.TestCase):
    def test_conflicting_payload_device_or_customer_is_rejected(self):
        for payload in ({"dataType": 0, "deviceId": "other-customer-test"}, {"dataType": 0, "customer": "another-customer"}):
            with self.assertRaisesRegex(Exception, "conflict"):
                normalize_static_source(source(payload=payload), IDENTITY)

    def settings(self, root):
        settings = Settings(root=Path(root), customer_identity=IDENTITY, customer_name="customer")
        directory = initialize_customer(settings)
        (directory/"export_manifest.json").write_text(json.dumps({
            "customer_identity": IDENTITY, "run_id": "main-1", "app_insights_app_id": "test-app",
            "start_utc": START.isoformat(), "end_utc": (START+timedelta(hours=2)).isoformat(), "status": "complete"}))
        return settings

    def test_query_reassembles_chunks_and_filters_static_zero(self):
        query = build_static_query(IDENTITY, START, START+timedelta(days=1))
        self.assertIn("mv-apply chunk_key", query)
        self.assertIn("order by chunk_index asc", query)
        self.assertIn("toint(payload.dataType)) == 0", query)
        self.assertIn("take_any", query)  # Alias duplicates are grouped by numeric chunk index.
        self.assertNotIn("| take ", query)

    def test_numeric_chunks_preserve_pipe_and_static_payload(self):
        row = source()
        raw = row["custom_dimensions"]["viperdata1"]
        row["custom_dimensions"] = {f"prop__viperdata{i+1}": char for i, char in enumerate(raw)}
        result = normalize_static_source(row, IDENTITY)
        self.assertEqual(result["data_type"], 0)
        self.assertEqual(result["static_data"]["machineName"], "Till|01")
        self.assertEqual(result["payload_integrity"], "structured_chunks")

    def test_nonstatic_or_foreign_rows_are_rejected(self):
        for payload in ({"dataType": 1}, {"DataType": False}, {}):
            with self.assertRaises(ExportError):
                normalize_static_source(source(payload=payload), IDENTITY)
        foreign = source(); foreign["customer_identity"] = "foreign"
        with self.assertRaises(ExportError):
            normalize_static_source(foreign, IDENTITY)

    def test_split_export_resume_and_main_manifest_preservation(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            original = (settings.customer_dir/"export_manifest.json").read_bytes()
            result = StaticExporter(settings, FakeStaticClient([source()], split=True), progress=lambda _:None).export(slice_hours=2)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["static_row_count"], 1)
            self.assertEqual((settings.customer_dir/"export_manifest.json").read_bytes(), original)
            cached = FakeStaticClient([])
            resumed = StaticExporter(settings, cached, progress=lambda _:None).export()
            self.assertEqual(resumed["row_count"], 1)
            self.assertEqual(cached.calls, [])

    def test_fresh_main_run_archives_static_and_preserves_snapshots(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            old = StaticExporter(settings, FakeStaticClient([source()]), progress=lambda _:None).export()
            path=settings.customer_dir/"export_manifest.json"; parent=json.loads(path.read_text());parent["run_id"]="main-2";path.write_text(json.dumps(parent))
            fresh=StaticExporter(settings, FakeStaticClient([source()]), progress=lambda _:None).export()
            self.assertNotEqual(old["run_id"],fresh["run_id"])
            self.assertTrue(list((settings.customer_dir/"manifests").glob("static_*.json")))
            old_path=settings.customer_dir/next(row["path"] for row in old["slices"].values() if row["status"]=="complete")
            self.assertTrue(old_path.exists())


if __name__ == "__main__":
    unittest.main()

