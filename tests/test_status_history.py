import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.status_history import analyze_status_history

UTC = timezone.utc


class StatusHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        (self.directory / "status" / "run").mkdir(parents=True)
        self.start = datetime(2026, 11, 29, tzinfo=UTC)
        self.end = self.start + timedelta(days=30)
        self.device = "device-target"

    def row(self, minute, state="GOOD", event=11001, operation="op", **extra):
        row = {"logged_at_utc": (self.start + timedelta(minutes=minute)).isoformat(), "event_id": event, "customer_identity": "target", "device_id": self.device,
               "raw_message": f"(NoSqlWrapper) AnalysisDeviceStatusAsync_v2: (deviceStatus) deviceId: {self.device}, status: {state}", "custom_dimensions": {}, "operation_id": operation, "operation_parent_id": "", "item_count": 1}
        row.update(extra)
        return row

    def run_history(self, rows, status="complete"):
        path = self.directory / "status" / "run" / "one.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        manifest = {"customer_identity": "target", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "status": status,
                    "slices": {"one": {"status": "complete", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "path": "status/run/one.jsonl", "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "row_count": len(rows)}}}
        (self.directory / "status_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return analyze_status_history(self.directory, "target", self.start, self.end)

    def test_initial_snapshot_is_not_unknown_transition_and_repeats_collapse(self):
        result = self.run_history([self.row(0), self.row(5), self.row(10, "WARNING"), self.row(15, "ERROR"), self.row(20, "GOOD")])
        self.assertEqual(result["summary"]["observations"], 5)
        self.assertEqual(result["summary"]["state_changes"], 3)
        self.assertEqual(len(result["initial_observations"]), 1)
        self.assertIsNone(result["initial_observations"][0]["previous_status"])
        self.assertEqual(result["observations"][1]["change_kind"], "repeated_observation")
        self.assertEqual(result["latest_by_device"][self.device]["current_status"], "GOOD")

    def test_explicit_expiry_unknown_reason_is_preserved_without_gap_inference(self):
        reset = self.row(2000, "UNKNOWN", raw_message=f"(TaskMongo) (ResetStatus) DeviceId: {self.device} to UNKNOWN, expiredMinute: -21")
        result = self.run_history([self.row(0), reset])
        self.assertEqual(len(result["state_changes"]), 1)
        self.assertEqual(result["state_changes"][0]["current_status"], "UNKNOWN")
        self.assertEqual(result["state_changes"][0]["evidence"]["cause_basis"], "explicit_log_reason")
        self.assertIn("expiredMinute: -21", result["state_changes"][0]["evidence"]["explicit_reason"])
        self.assertIn("persistence is not verified", result["state_changes"][0]["evidence"]["explanation"])
        result = self.run_history([self.row(0), self.row(2000)])
        self.assertEqual(result["state_changes"], [])

    def test_metrics_are_context_not_final_state_or_cause_and_default_minus_one_ambiguous(self):
        metric = self.row(0, event=2000, raw_message="(DeviceStatus) 70|99|-1", custom_dimensions={"prop__cpuUtilization": "5", "cpuUtilization": "99", "prop__peripheral": "-1", "prop__systemUpTime": "123"})
        result = self.run_history([metric, self.row(1, "GOOD")])
        self.assertEqual(result["summary"]["observations"], 1)
        self.assertEqual(result["latest_by_device"][self.device]["current_status"], "GOOD")
        evidence = result["observations"][0]["evidence"]
        self.assertEqual(evidence["cause_basis"], "correlated_metrics_only")
        self.assertEqual(evidence["metrics"]["cpuUtilization"], 99)
        self.assertEqual(evidence["metrics"]["systemUpTime"], 123)
        self.assertTrue(evidence["peripheral_code_context"]["ambiguous_default"])
        self.assertIn("not the recorded cause", evidence["explanation"])

    def test_metric_correlation_requires_same_operation_device_and_preceding_120_seconds(self):
        metric = self.row(0, event=2000, custom_dimensions={"cpuUtilization": 99})
        for status in (self.row(3, "ERROR"), self.row(1, "ERROR", operation="other"), self.row(1, "ERROR", device_id="second-target", raw_message="AnalysisDeviceStatusAsync: (deviceStatus) deviceId: second-target, status: ERROR")):
            result = self.run_history([metric, status])
            self.assertEqual(result["observations"][0]["evidence"]["cause_basis"], "not_recorded")
        result = self.run_history([self.row(1, "ERROR"), self.row(2, event=2000, custom_dimensions={"cpuUtilization": 99})])
        self.assertEqual(result["observations"][0]["evidence"]["cause_basis"], "not_recorded")

    def test_raw_device_identity_suffix_allows_timer_context_mismatch_with_audit(self):
        row = self.row(0, "UNKNOWN", raw_message=f"(ResetStatus) DeviceId: {self.device} to UNKNOWN, expiredMinute: -21", device_id="", recorded_customer_identity="other", identity_basis="device_id_suffix")
        result = self.run_history([row])
        self.assertEqual(result["observations"][0]["source_ref"]["recorded_customer_identity"], "other")
        self.assertEqual(result["observations"][0]["device_id"], self.device)

    def test_missing_manifest_is_unavailable_and_outputs_no_fabricated_states(self):
        result = analyze_status_history(self.directory, "target", self.start, self.end)
        self.assertFalse(result["available"])
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["state_changes"], [])
        self.assertTrue((self.directory / "publish" / "device_status_quality.json").exists())

    def test_hash_mismatch_is_partial_and_foreign_identity_stops_analysis(self):
        self.run_history([self.row(0)])
        (self.directory / "status" / "run" / "one.jsonl").write_text("{}\n", encoding="utf-8")
        result = analyze_status_history(self.directory, "target", self.start, self.end)
        self.assertEqual(result["quality"]["export_status"], "partial")
        self.assertEqual(result["summary"]["observations"], 0)
        with self.assertRaisesRegex(ValueError, "foreign customer identity"):
            self.run_history([self.row(0, customer_identity="another")])

    def test_data_upsert_and_sampling_keep_recorded_semantics(self):
        row = self.row(0, raw_message=f"(TaskMongo) DataUpsert: (deviceStatus) DeviceId: {self.device}, WARNING", event=11006, item_count=3)
        result = self.run_history([row])
        self.assertEqual(result["initial_observations"][0]["current_status"], "WARNING")
        self.assertEqual(result["initial_observations"][0]["source_kind"], "data_upsert")
        self.assertTrue(result["quality"]["sampling_detected"])
        self.assertEqual(result["initial_observations"][0]["evidence"]["cause_basis"], "not_recorded")
        self.assertEqual(result["summary"]["state_changes"], 0)

    def test_data_upsert_with_source_space_is_recognized(self):
        row = self.row(0, raw_message=f"(TaskMongo) Data Upsert: (deviceStatus) DeviceId: {self.device}, ERROR", event=11006)
        result = self.run_history([row])
        self.assertEqual(result["observations"][0]["current_status"], "ERROR")
        self.assertEqual(result["observations"][0]["source_kind"], "data_upsert")
        self.assertEqual(result["quality"]["export_status"], "complete")

    def test_foreign_message_suffix_or_dimension_identity_disagreement_is_rejected(self):
        foreign = self.row(0, raw_message="AnalysisDeviceStatusAsync: (deviceStatus) deviceId: device-another, status: ERROR", identity_basis="logged_customer")
        result = self.run_history([foreign])
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["quality"]["foreign_device_message_rows"], 1)
        self.assertEqual(result["quality"]["export_status"], "partial")
        conflict = self.row(0, custom_dimensions={"prop__deviceId": "different-target"})
        result = self.run_history([conflict])
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["quality"]["rejected_device_identity_rows"], 1)
        self.assertEqual(result["quality"]["export_status"], "partial")

    def test_stale_parent_run_or_resource_binding_does_not_reuse_status_history(self):
        self.run_history([self.row(0)])
        manifest_path = self.directory / "status_manifest.json"
        supplemental = json.loads(manifest_path.read_text(encoding="utf-8"))
        supplemental.update(parent_run_id="run-original", app_insights_app_id="app-original")
        manifest_path.write_text(json.dumps(supplemental), encoding="utf-8")
        for run, app, mismatch in (("run-new", "app-original", "parent_run_id"), ("run-original", "app-new", "app_insights_app_id")):
            (self.directory / "export_manifest.json").write_text(json.dumps({"customer_identity": "target", "run_id": run, "app_insights_app_id": app}), encoding="utf-8")
            result = analyze_status_history(self.directory, "target", self.start, self.end)
            self.assertFalse(result["available"])
            self.assertEqual(result["state_changes"], [])
            self.assertEqual(result["observations"], [])
            self.assertIn(mismatch, result["quality"]["binding_mismatches"])
            self.assertEqual(result["quality"]["export_status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
