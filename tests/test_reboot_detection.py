import csv
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.reboot_detection import analyze_reboots, detect_reboot_candidates

UTC = timezone.utc


class RebootDetectionTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 11, 29, tzinfo=UTC)
        self.end = self.start + timedelta(days=30)
        self.week = self.end - timedelta(days=7)
        self.base = self.week + timedelta(hours=12)

    def sample(self, seconds, uptime, *, logged_seconds=None, device_time=True, fingerprint=None, item_count=1, line=None):
        stamp = self.base + timedelta(seconds=seconds)
        return {"time": self.base + timedelta(seconds=seconds+1 if logged_seconds is None else logged_seconds),
                "device_time": stamp if device_time else None, "uptime_seconds": uptime,
                "payload_fingerprint": fingerprint or f"measurement-{seconds}-{uptime}",
                "item_count": item_count, "source_ref": {"path": "raw/synthetic.jsonl", "line_number": line or seconds+1}}

    def detect(self, samples, **rules):
        return detect_reboot_candidates({"device-a": samples}, self.start, self.end, rules=rules)

    def accepted(self, result):
        return [event for event in result["events"] if event["accepted_reboot_candidate"]]

    def test_two_clean_followups_support_conditional_high_confidence(self):
        result = self.detect([self.sample(0, 3600), self.sample(300, 100), self.sample(600, 400), self.sample(900, 700)])
        self.assertEqual(result["summary"]["report_week_events"], 1)
        event = self.accepted(result)[0]
        self.assertEqual((event["assessment"], event["confidence"], event["corroborating_readings"]), ("likely", "high", 2))
        self.assertIn("not a confirmed OS boot", event["confidence_scope"])
        self.assertEqual(event["estimated_boot_at_utc"], (self.base+timedelta(seconds=200)).isoformat().replace("+00:00", "Z"))

    def test_long_gap_reboot_can_have_greater_current_uptime(self):
        self.base = datetime(2026, 12, 23, 10, 39, tzinfo=UTC)
        result = self.detect([self.sample(0, 118, item_count=14), self.sample(1247, 122), self.sample(1847, 722)])
        event = self.accepted(result)[0]
        self.assertFalse(event["uptime_decreased"])
        self.assertEqual(event["estimated_boot_at_utc"], "2026-12-23T10:57:45Z")
        self.assertEqual(event["assessment"], "possible")
        self.assertIn("sampling_weighted_observation", event["quality_flags"])
        self.assertEqual(event["corroborating_readings"], 1)

    def test_delayed_arrival_with_stable_boot_is_diagnostic_only(self):
        result = self.detect([self.sample(300, 3900, logged_seconds=301), self.sample(0, 3600, logged_seconds=302)])
        self.assertEqual(result["summary"]["report_week_events"], 0)
        self.assertEqual(result["quality"]["arrival_order_counter_drops_report_week"], 1)
        self.assertEqual(result["events"][0]["reason_code"], "delayed_arrival_stable_boot_epoch")

    def test_recent_boot_at_first_observation_is_not_reboot_between_observations(self):
        result = self.detect([self.sample(0, 30)])
        self.assertEqual(result["events"], [])
        self.assertIsNotNone(result["latest_by_device"]["device-a"]["estimated_boot_at_utc"])

    def test_single_missing_device_time_after_valid_point_is_unknown_time_only(self):
        result = self.detect([self.sample(0, 3600), self.sample(300, 100, device_time=False)])
        event = self.accepted(result)[0]
        self.assertEqual(event["confidence"], "low")
        self.assertIsNone(event["estimated_boot_at_utc"])
        self.assertEqual(event["period"], "event_time_unknown")
        self.assertEqual(result["summary"]["report_week_events"], 0)
        self.assertEqual(result["summary"]["unknown_event_time_candidates"], 1)

    def test_missing_time_diagnostics_do_not_pair_across_intervening_valid_point(self):
        result = self.detect([self.sample(0, 1000, device_time=False), self.sample(300, 100), self.sample(600, 200, device_time=False)])
        unknown = [event for event in result["events"] if event["reason_code"] == "counter_drop_without_device_timestamp"]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0]["current_uptime_seconds"], 100)

    def test_invalid_uptime_values_do_not_become_boot_events(self):
        result = self.detect([self.sample(index*300, value) for index, value in enumerate((-1, float("nan"), float("inf"), True, None))])
        self.assertEqual(result["events"], [])
        self.assertEqual(result["quality"]["invalid_or_missing_uptime"], 5)

    def test_payload_retransmits_cannot_supply_independent_corroboration(self):
        samples = [self.sample(0, 3600), self.sample(300, 100), self.sample(600, 400, fingerprint="same", line=3), self.sample(600, 400, logged_seconds=650, fingerprint="same", line=4)]
        result = self.detect(samples)
        event = self.accepted(result)[0]
        self.assertEqual(event["corroborating_readings"], 1)
        self.assertEqual(event["assessment"], "possible")
        self.assertEqual(result["quality"]["duplicate_physical_observations"], 1)
        followup = next(point for point in event["sequence_evidence"] if point["system_uptime_seconds"] == 400)
        self.assertEqual(followup["alias_source_refs"][0]["line_number"], 4)

    def test_conflicting_uptime_at_same_device_time_is_ambiguous(self):
        result = self.detect([self.sample(0, 3600), self.sample(0, 100)])
        self.assertEqual(result["summary"]["full_window_events"], 0)
        self.assertEqual(result["events"][0]["assessment"], "not_supported")
        self.assertIn("ambiguous_device_timestamp_order", result["events"][0]["quality_flags"])

    def test_large_clock_offset_change_prevents_high_confidence(self):
        result = self.detect([self.sample(0, 3600), self.sample(300, 100, logged_seconds=1000), self.sample(600, 400, logged_seconds=1300), self.sample(900, 700, logged_seconds=1600)])
        event = self.accepted(result)[0]
        self.assertEqual((event["assessment"], event["confidence"]), ("possible", "low"))
        self.assertIn("device_log_offset_changed", event["quality_flags"])

    def test_later_return_to_old_boot_overrules_earlier_followup(self):
        result = self.detect([self.sample(0, 3600), self.sample(300, 100), self.sample(600, 400), self.sample(900, 4500)])
        self.assertEqual(result["summary"]["full_window_events"], 0)
        event = next(event for event in result["events"] if event["reason_code"] == "boot_epoch_shift_not_sustained")
        self.assertEqual(len(event["sequence_evidence"]), 4)
        self.assertEqual(event["assessment"], "not_supported")

    def test_followup_fitting_both_epoch_clusters_is_not_corroboration(self):
        result = self.detect([self.sample(0, 200), self.sample(300, 100), self.sample(600, 600)])
        event = self.accepted(result)[0]
        self.assertEqual(event["assessment"], "possible")
        self.assertEqual(event["corroborating_readings"], 0)
        self.assertIn("followup_fits_both_boot_epoch_clusters", event["quality_flags"])

    def test_uptime_drop_with_boot_before_prior_sample_is_not_counted(self):
        result = self.detect([self.sample(0, 1000), self.sample(60, 100)])
        self.assertEqual(result["summary"]["report_week_events"], 0)
        self.assertEqual(result["quality"]["arrival_order_counter_drops_report_week"], 1)
        self.assertEqual(result["events"][0]["reason_code"], "estimated_boot_not_between_observations")

    def test_estimated_boot_controls_week_membership_not_arrival(self):
        self.base = self.week-timedelta(minutes=5)
        result = self.detect([self.sample(0, 3600), self.sample(600, 400)])
        event = self.accepted(result)[0]
        self.assertEqual(event["period"], "baseline")
        self.assertEqual(result["summary"]["full_window_events"], 1)
        self.assertEqual(result["summary"]["report_week_events"], 0)
        self.assertEqual(result["quality"]["arrival_order_counter_drops_report_week"], 1)

    def test_exported_method_quality_and_csv_are_reproducible(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = Path(temporary)
            manifest = {"customer_identity": "customer-one", "run_id": "run-123"}
            manifest_bytes = json.dumps(manifest).encode("utf-8")
            (customer/"export_manifest.json").write_bytes(manifest_bytes)
            result = analyze_reboots(customer, {"=unsafe-device": [self.sample(0, 3600), self.sample(300, 100)]}, self.start, self.end)
            saved = json.loads((customer/"publish"/"reboot_quality.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["quality"]["method_version"], "device-time-boot-epoch-v1")
            self.assertEqual(saved["window"], result["window"])
            self.assertEqual(saved["quality"]["source_binding"]["source_manifest_sha256"], hashlib.sha256(manifest_bytes).hexdigest())
            self.assertEqual(saved["quality"]["source_binding"]["export_run_id"], "run-123")
            self.assertEqual(saved["quality"]["rules"]["reboot_boot_epoch_tolerance_seconds"], 300)
            with (customer/"publish"/"reboot_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(rows[0]["device_id"], "'=unsafe-device")


if __name__ == "__main__":
    unittest.main()
