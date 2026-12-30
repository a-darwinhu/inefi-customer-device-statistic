from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import tempfile
import unittest

from customer_statistic.config import Settings
from customer_statistic.criteria_export import CriteriaExporter, build_criteria_query, normalize_criteria_source
from customer_statistic.exporter import ExportError, initialize_customer
from customer_statistic.azure import SplitRequired

START = datetime(2026, 12, 1, tzinfo=timezone.utc)


def source(at=START):
    return {"event_id": 3000, "logged_at_utc": at.isoformat(), "device_id": "device-target",
            "custom_dimensions": {"deviceId": "device-target", "Message": "[]"}, "raw_message": "prefix|[]",
            "operation_id": "trace-op", "recorded_customer_identity": "target"}


class Client:
    def __init__(self, rows, split=False):
        self.rows, self.calls, self.split = rows, 0, split
    def resolve_application(self):
        return "app"
    def query(self, query):
        self.calls += 1
        low, high = [datetime.fromisoformat(v.replace('Z','+00:00')) for v in re.findall(r'datetime\(([^)]+)\)', query)]
        if self.split and high-low > timedelta(hours=1):
            raise SplitRequired("simulated size limit")
        rows = [r for r in self.rows if low <= datetime.fromisoformat(r['logged_at_utc']) < high]
        return [{"record_count": len(rows)}] if 'summarize record_count' in query else rows


class CriteriaExportTests(unittest.TestCase):
    def test_query_includes_agent_firmware_ambiguity_and_exact_tenant_suffix(self):
        query = build_criteria_query('target', START, START+timedelta(days=1))
        self.assertIn('(2200, 2300, 2400, 2500, 2600, 2700, 2800, 3000)', query)
        self.assertIn('endswith_cs strcat("-", targetCustomer)', query)
        self.assertNotIn('| take ', query)

    def test_source_rejects_conflicting_customer_device_and_unexpected_event(self):
        for changes in ({"recorded_customer_identity":"foreign"}, {"device_id":"foreign-target"}, {"event_id":2000}, {"custom_dimensions":{"deviceId":"device-target","customerId":"foreign"}}):
            with self.assertRaises(ExportError):
                normalize_criteria_source({**source(), **changes}, 'target')
        with self.assertRaises(ExportError):
            normalize_criteria_source([], 'target')

    def test_counted_split_resume_preserves_main_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = Settings(root=Path(temp), customer_identity='target', customer_name='test', max_rows=100, min_slice_seconds=60)
            directory = initialize_customer(settings)
            parent = {"customer_identity":"target","app_insights_app_id":"app","run_id":"main","start_utc":START.isoformat(),"end_utc":(START+timedelta(hours=2)).isoformat()}
            path = directory/'export_manifest.json'; path.write_text(json.dumps(parent))
            before = path.read_bytes()
            client = Client([source(), source(START+timedelta(hours=1))], split=True)
            result = CriteriaExporter(settings, client, progress=lambda _:None).export(slice_hours=2)
            self.assertEqual(result['status'], 'complete')
            self.assertEqual(result['row_count'], 2)
            self.assertEqual(result['source_record_count'], 2)
            self.assertEqual(path.read_bytes(), before)
            previous_calls = client.calls
            CriteriaExporter(settings, client, progress=lambda _:None).export()
            self.assertEqual(client.calls, previous_calls)


if __name__ == '__main__':
    unittest.main()
