import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.key_provisioning import build_keygen_query, load_key_provisioning

UTC = timezone.utc


class KeyProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.customer = Path(self.temporary.name)
        (self.customer / "metadata").mkdir()
        self.identity = "customer9"
        self.device = "0060ef430ece-"+self.identity
        self.start = datetime(1970, 1, 1, tzinfo=UTC)
        self.end = datetime(2026, 12, 29, tzinfo=UTC)

    def row(self, **changes):
        return {"device_id": self.device, "first_keygen_success_at_utc": "2026-11-01T10:00:00Z", "last_keygen_success_at_utc": "2026-12-20T10:00:00Z", "retained_success_rows": 4, "weighted_rows": 1, "first_operation_id": "operation-1", "first_invocation_id": "invocation-1", **changes}

    def metadata(self, rows=None, **changes):
        document = {"customer_identity": self.identity, "source_resource": "FLYPRDVIPFUN004", "app_insights_app_id": "license-resource-id", "search_start_utc": self.start.isoformat(), "search_end_utc": self.end.isoformat(), "observed_at_utc": self.end.isoformat(), "status": "complete", "devices": rows if rows is not None else [self.row()], "query_sha256": hashlib.sha256(build_keygen_query(self.identity, self.start, self.end).encode("utf-8")).hexdigest(), **changes}
        (self.customer / "metadata" / "key_provisioning.json").write_text(json.dumps(document), encoding="utf-8")

    def load(self, known=None):
        return load_key_provisioning(self.customer, self.identity, [self.device] if known is None else known)

    def test_query_filters_success_before_extracting_allowlisted_aggregates(self):
        query = build_keygen_query(self.identity, self.start, self.end)
        self.assertIn("event_id == 41000", query)
        self.assertIn('== "VIPERKEYGEN"', query)
        self.assertIn('message has_cs "FuncEndSuccess"', query)
        self.assertLess(query.index('message has_cs "FuncEndSuccess"'), query.index("extend successMessage"))
        self.assertIn(r'^\s*deviceId:\s*([0-9A-Fa-f]{12}-[A-Za-z0-9]+)\s*$', query)
        self.assertNotIn("\b", query)  # An actual backspace must never enter KQL.
        projection = query.split("| project", 1)[1].split("| order", 1)[0]
        for unsafe in ("customDimensions", "successMessage", "raw_message", "body", "password", "clientIp", "symmetricKey"):
            self.assertNotIn(unsafe, projection)
        self.assertNotIn("FuncStart", query)
        self.assertIn("datetime(1970-01-01T00:00:00Z)", query)

    def test_query_rejects_injection_naive_dates_and_reversed_window(self):
        for identity in ("", 'x"; traces', "customer-other", "customer9\n"):
            with self.assertRaises(ValueError):
                build_keygen_query(identity, self.start, self.end)
        with self.assertRaises(ValueError):
            build_keygen_query(self.identity, datetime(2026, 1, 1), self.end)
        with self.assertRaises(ValueError):
            build_keygen_query(self.identity, self.end, self.start)

    def test_valid_marker_is_retained_history_without_enrollment(self):
        self.metadata()
        result = self.load()
        self.assertTrue(result["available"])
        self.assertEqual(result["quality"]["status"], "complete")
        row = result["by_device"][self.device]
        self.assertEqual(row["first_keygen_success_at_utc"], "2026-11-01T10:00:00Z")
        self.assertEqual(row["keygen_source"]["event_id"], 41000)
        self.assertNotIn("enrolled_at_utc", row)
        self.assertTrue(any("not the first event ever" in text for text in result["limitations"]))
        self.assertTrue((self.customer / "publish" / "key_provisioning.csv").exists())

    def test_missing_metadata_produces_unavailable_not_a_fake_date(self):
        result = self.load()
        self.assertFalse(result["available"])
        self.assertEqual(result["by_device"], {})
        self.assertEqual(result["quality"]["status"], "unavailable")

    def test_foreign_customer_resource_or_edited_query_is_rejected(self):
        for changes in ({"customer_identity": "another9"}, {"source_resource": "OTHER"}, {"query_sha256": "0"*64}, {"status": "partial"}):
            self.metadata(**changes)
            result = self.load()
            self.assertFalse(result["available"])
            self.assertEqual(result["devices"], [])
            self.assertEqual(result["quality"]["status"], "invalid")

    def test_only_exact_known_device_markers_merge_without_expanding_fleet(self):
        self.metadata([self.row(), self.row(device_id="0060ef430ecf-"+self.identity), self.row(device_id="0060ef430ece-other"), self.row(device_id="0060ef430ece-"+self.identity+"more"), self.row(device_id="0060ef43-"+self.identity)])
        result = self.load()
        self.assertEqual(list(result["by_device"]), [self.device])
        self.assertEqual(result["quality"]["unknown_device_rows_ignored"], 1)
        self.assertEqual(result["quality"]["rejected_rows"], 3)

    def test_bad_dates_counts_and_duplicate_aggregates_are_rejected(self):
        invalid = [self.row(first_keygen_success_at_utc="2026-11-01T10:00:00"), self.row(first_keygen_success_at_utc="1969-01-01T00:00:00Z"), self.row(last_keygen_success_at_utc="2027-01-01T00:00:00Z"), self.row(weighted_rows=5), self.row(retained_success_rows=True)]
        self.metadata([*invalid, self.row(), self.row()])
        result = self.load()
        self.assertEqual(len(result["devices"]), 1)
        self.assertEqual(result["quality"]["rejected_rows"], 6)

    def test_metadata_unknown_fields_and_secrets_never_reach_outputs(self):
        self.metadata([self.row(raw_message="DO-NOT-EXPORT-SECRET", custom_dimensions={"password": "DO-NOT-EXPORT-SECRET"})], request_body="DO-NOT-EXPORT-SECRET", client_secret="DO-NOT-EXPORT-SECRET")
        result = self.load()
        self.assertNotIn("DO-NOT-EXPORT-SECRET", json.dumps(result))
        for path in (self.customer / "publish").iterdir():
            self.assertNotIn("DO-NOT-EXPORT-SECRET", path.read_text(encoding="utf-8-sig"))

    def test_full_analysis_adds_marker_without_overwriting_enrollment_or_expanding_fleet(self):
        from customer_statistic.analysis import analyze_customer
        self.metadata([self.row(), self.row(device_id="0060ef430ecf-"+self.identity)])
        (self.customer / "raw").mkdir()
        (self.customer / "connection").mkdir()
        raw = self.customer / "raw" / "one.jsonl"
        week = self.end-timedelta(days=7)
        enrollment = (week+timedelta(hours=1)).isoformat()
        (self.customer / "metadata" / "devices.csv").write_text(f"device_id,label,enrolled_at_utc\n{self.device},POS,{enrollment}\n", encoding="utf-8")
        raw.write_text(json.dumps({"customer_identity": self.identity, "device_id": self.device, "logged_at_utc": week.isoformat(), "device_timestamp_utc": week.isoformat(), "data_type": 1, "dynamic_data": {"systemUpTime": 1000}, "item_count": 1})+"\n", encoding="utf-8")
        connection = self.customer / "connection" / "one.jsonl"
        connection.write_text("", encoding="utf-8")
        start = (self.end-timedelta(days=30)).isoformat()
        manifest = {"customer_identity": self.identity, "status": "complete", "start_utc": start, "end_utc": self.end.isoformat(), "slices": {"one": {"status": "complete", "path": "raw/one.jsonl", "row_count": 1, "sha256": hashlib.sha256(raw.read_bytes()).hexdigest(), "connection_path": "connection/one.jsonl", "connection_row_count": 0, "connection_sha256": hashlib.sha256(b"").hexdigest(), "start_utc": start, "end_utc": self.end.isoformat()}}}
        (self.customer / "export_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        result = analyze_customer(self.customer, self.identity, "Customer")
        self.assertEqual(len(result["devices"]), 1)
        device = result["devices"][0]
        self.assertEqual(device["first_keygen_success_at_utc"], "2026-11-01T10:00:00Z")
        self.assertEqual(device["enrolled_at_utc"], enrollment.replace("+00:00", "Z"))
        self.assertEqual(device["cohort"], "newly_enrolled")
        self.assertEqual(result["key_provisioning"]["quality"]["unknown_device_rows_ignored"], 1)


if __name__ == "__main__":
    unittest.main()
