import csv
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.analysis import analyze_customer

UTC = timezone.utc


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.customer = Path(self.temp.name)
        (self.customer / "raw").mkdir()
        (self.customer / "connection").mkdir()
        (self.customer / "metadata").mkdir()
        self.end = datetime(2026, 12, 29, tzinfo=UTC)
        self.week = self.end - timedelta(days=7)
        self.start = self.end - timedelta(days=30)

    def row(self, stamp, peripherals=None, **payload):
        if peripherals is not None:
            payload["peripheral"] = peripherals
        return {"logged_at_utc": stamp.isoformat(), "device_timestamp_utc": stamp.isoformat(), "device_id": "device-a", "customer_identity": "tenant-one", "customer_name": "Customer", "data_type": 1, "dynamic_data": payload, "item_count": 1}

    def peripheral(self, state="Good", identity="printer-1"):
        return {"nodeId": identity, "status": state, "isOnline": state == "Good", "type": "Printer"}

    def connection(self, stamp, connected, device="device-a"):
        return {"record_kind": "connection", "event_id": 2100, "logged_at_utc": stamp.isoformat(), "event_timestamp_utc": stamp.isoformat(), "connected": connected, "device_id": device, "customer_identity": "tenant-one", "item_count": 1, "timestamp_source": "lastUpdate_processing_time"}

    def run_analysis(self, rows, connections=(), status="complete", customer_name="Customer", extra_slices=None):
        (self.customer / "raw" / "data.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        (self.customer / "connection" / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in connections), encoding="utf-8")
        slices = {"one": {"status": "complete", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "path": "raw/data.jsonl", "connection_path": "connection/events.jsonl", "row_count": len(rows), "connection_row_count": len(connections), "sha256": hashlib.sha256((self.customer / "raw" / "data.jsonl").read_bytes()).hexdigest(), "connection_sha256": hashlib.sha256((self.customer / "connection" / "events.jsonl").read_bytes()).hexdigest()}}
        slices.update(extra_slices or {})
        manifest = {"customer_identity": "tenant-one", "status": status, "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "slices": slices}
        (self.customer / "export_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return analyze_customer(self.customer, "tenant-one", customer_name)

    def test_repeated_fault_samples_are_one_episode_and_gap_splits(self):
        rows = [self.row(self.week + timedelta(minutes=minute), [self.peripheral("No Respond")]) for minute in (0, 5, 10, 60, 65)]
        result = self.run_analysis(rows)
        self.assertEqual(result["summary"]["peripheral_fault_episodes"], 2)
        self.assertEqual(result["peripheral_incidents"][0]["observed_span_minutes"], 10)
        self.assertEqual(result["peripheral_incidents"][0]["sample_count"], 3)
        self.assertFalse(result["peripheral_incidents"][0]["recovery_observed"])

    def test_disconnected_and_unknown_are_separate_categories(self):
        rows = [self.row(self.week + timedelta(minutes=5 * index), [self.peripheral(state)]) for index, state in enumerate(("Disconnected", "Disconnected", "Unknown", "Good"))]
        result = self.run_analysis(rows)
        self.assertEqual(result["summary"]["peripheral_fault_episodes"], 1)
        self.assertEqual(result["summary"]["peripheral_unknown_episodes"], 1)
        self.assertEqual([item["category"] for item in result["peripheral_incidents"]], ["disconnected", "unknown"])

    def test_missing_telemetry_is_unknown_not_offline(self):
        result = self.run_analysis([self.row(self.week)])
        device = result["devices"][0]
        self.assertGreater(device["unobserved_gap_minutes"], 0)
        self.assertIsNone(device["estimated_offline_minutes"])
        self.assertEqual(device["known_connection_minutes"], 0)
        self.assertEqual(device["unknown_connection_minutes"], 7 * 24 * 60)
        self.assertEqual(result["connection_incidents"], [])

    def test_baseline_shortage_requires_persistence_and_own_history(self):
        baseline = [self.row(self.week - timedelta(days=1) + timedelta(minutes=5*i), [self.peripheral(identity="one"), self.peripheral(identity="two")]) for i in range(4)]
        short = [self.row(self.week + timedelta(minutes=5*i), [self.peripheral(identity="one")]) for i in range(4)]
        result = self.run_analysis(baseline + short)
        self.assertEqual(result["devices"][0]["peripheral_baseline_count"], 2)
        self.assertEqual(result["summary"]["shortage_candidate_episodes"], 1)
        result = self.run_analysis(baseline + short[:2])
        self.assertEqual(result["summary"]["shortage_candidate_episodes"], 0)

    def test_v1_v2_cpu_and_uptime_seconds_with_drop_candidate(self):
        rows = [self.row(self.week, SystemUpTime=86400, CPU={"Core": [{"temperature": 41}, {"temperature": 45}]}, CpuUsage={"amount": 8}), self.row(self.week + timedelta(minutes=5), systemUpTime=100, cpu={"tempInCelc": 43, "coreTempInCelc": [47, 49], "usageInPercent": 38})]
        result = self.run_analysis(rows)
        device = result["devices"][0]
        self.assertEqual(device["latest_uptime_seconds"], 100)
        self.assertEqual(device["max_uptime_seconds"], 86400)
        self.assertEqual(device["latest_uptime_duration"], "0:01:40")
        self.assertEqual(device["cpu_usage_max"], 38)
        self.assertEqual(device["cpu_temperature_max"], 49)
        self.assertEqual(len(device["uptime_counter_drop_candidates"]), 1)
        self.assertEqual(device["estimated_boot_at_utc"], (self.week + timedelta(minutes=5, seconds=-100)).isoformat().replace("+00:00", "Z"))
        self.assertEqual(device["cpu_threshold_candidate_episodes"], 0)

    def test_configured_cpu_threshold_requires_persistence(self):
        (self.customer / "metadata" / "analysis_rules.json").write_text(json.dumps({"cpu_usage_threshold": 80, "persistence_minutes": 15}), encoding="utf-8")
        rows = [self.row(self.week + timedelta(minutes=5*i), cpu={"usageInPercent": 90}) for i in range(4)]
        result = self.run_analysis(rows)
        self.assertEqual(result["devices"][0]["cpu_threshold_candidate_episodes"], 1)

    def test_connection_duplicate_states_and_initial_unknown(self):
        events = [self.connection(self.week + timedelta(hours=1), False), self.connection(self.week + timedelta(hours=1, minutes=5), False), self.connection(self.week + timedelta(hours=2), True), self.connection(self.week + timedelta(hours=3), True)]
        result = self.run_analysis([], events)
        self.assertEqual(len(result["connection_incidents"]), 1)
        self.assertEqual(result["connection_incidents"][0]["estimated_offline_minutes"], 60)
        self.assertEqual(result["devices"][0]["unknown_connection_minutes"], 60)
        self.assertFalse(result["connection_incidents"][0]["right_censored"])

    def test_connection_pre_week_seed_and_right_censor(self):
        result = self.run_analysis([], [self.connection(self.week - timedelta(hours=1), False)])
        interval = result["connection_incidents"][0]
        self.assertEqual(interval["estimated_offline_minutes"], 7*24*60)
        self.assertTrue(interval["left_censored"])
        self.assertTrue(interval["right_censored"])
        self.assertIsNone(interval["business_hours_offline_minutes"])

    def test_business_hours_overlap_and_night_exclusion(self):
        (self.customer / "metadata" / "devices.csv").write_text("device_id,label,group_name,enrolled_at_utc,model\ndevice-a,POS,store,,\n", encoding="utf-8")
        (self.customer / "metadata" / "business_hours.csv").write_text("group_name,timezone,weekday,open,close\nstore,UTC,1,09:00,17:00\n", encoding="utf-8")
        events = [self.connection(self.week + timedelta(hours=8), False), self.connection(self.week + timedelta(hours=10), True)]
        result = self.run_analysis([], events)
        self.assertEqual(result["connection_incidents"][0]["business_hours_offline_minutes"], 60)

    def test_inventory_new_enrollment_not_first_telemetry_and_html_escape(self):
        enrolled = (self.week + timedelta(hours=1)).isoformat()
        (self.customer / "metadata" / "devices.csv").write_text(f"device_id,label,group_name,enrolled_at_utc,model\ndevice-new,<script>alert(1)</script>,shop,{enrolled},POS\n", encoding="utf-8")
        result = self.run_analysis([self.row(self.week)], customer_name="<script>alert(2)</script>")
        by_id = {device["device_id"]: device for device in result["devices"]}
        self.assertEqual(by_id["device-new"]["cohort"], "newly_enrolled")
        self.assertEqual(by_id["device-a"]["cohort"], "enrollment_unknown")
        self.assertEqual(result["summary"]["newly_enrolled_devices"], 1)
        report = (self.customer / "publish" / "report.html").read_text(encoding="utf-8")
        self.assertTrue("<script>alert(2)</script>" not in report, "Customer text must not become executable script markup")
        self.assertIn("&lt;script&gt;", report)
        for name in ("analysis.json", "device_summary.csv", "peripheral_incidents.csv", "connection_incidents.csv", "field_catalog.csv", "data_quality.json", "report.md"):
            self.assertTrue((self.customer / "publish" / name).exists())

    def test_partial_export_and_sampling_are_explicit(self):
        row = self.row(self.week)
        row["item_count"] = 4
        result = self.run_analysis([row], status="incomplete", extra_slices={"pending": {"status": "pending"}})
        self.assertEqual(result["export_status"], "partial")
        self.assertTrue(result["data_quality"]["sampling_detected"])
        self.assertIn("PARTIAL EXPORT", result["limitations"][0])

    def test_split_parent_is_not_incomplete_but_leaf_gap_is(self):
        result = self.run_analysis([], extra_slices={"parent": {"status": "split", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat()}})
        self.assertEqual(result["export_status"], "complete")
        path = self.customer / "export_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["slices"]["one"]["end_utc"] = self.week.isoformat()
        path.write_text(json.dumps(manifest))
        result = analyze_customer(self.customer, "tenant-one", "Customer")
        self.assertEqual(result["export_status"], "partial")
        self.assertEqual(result["data_quality"]["export_window_gaps"], 1)

    def test_changed_export_file_fails_checksum_verification(self):
        self.run_analysis([self.row(self.week)])
        (self.customer / "raw" / "data.jsonl").write_text("{}\n", encoding="utf-8")
        result = analyze_customer(self.customer, "tenant-one", "Customer")
        self.assertEqual(result["export_status"], "partial")
        self.assertEqual(result["data_quality"]["export_checksum_mismatches"], 1)
        self.assertEqual(result["summary"]["records_used"], 0)

    def test_naive_enrollment_is_not_assumed_utc(self):
        (self.customer / "metadata" / "devices.csv").write_text("device_id,label,group_name,enrolled_at_utc,model\ndevice-a,POS,store,2026-12-23T12:00:00,\n", encoding="utf-8")
        result = self.run_analysis([self.row(self.week)])
        self.assertEqual(result["devices"][0]["cohort"], "enrollment_unknown")
        self.assertEqual(result["data_quality"]["invalid_enrollment_timestamps"], 1)

    def test_invalid_business_hours_are_unavailable_not_zero(self):
        (self.customer / "metadata" / "devices.csv").write_text("device_id,label,group_name,enrolled_at_utc,model\ndevice-a,POS,store,,\n", encoding="utf-8")
        hours = self.customer / "metadata" / "business_hours.csv"
        for weekday, opening, closing in ((7, "09:00", "17:00"), (1, "00:00", "00:00")):
            hours.write_text(f"group_name,timezone,weekday,open,close\nstore,UTC,{weekday},{opening},{closing}\n", encoding="utf-8")
            result = self.run_analysis([], [self.connection(self.week, False)])
            self.assertIsNone(result["devices"][0]["business_hours_offline_minutes"])
            self.assertTrue(any("invalid/unavailable" in text for text in result["data_quality"]["warnings"]))

    def test_new_device_unobserved_window_starts_at_enrollment(self):
        enrolled = self.end - timedelta(hours=1)
        (self.customer / "metadata" / "devices.csv").write_text(f"device_id,label,group_name,enrolled_at_utc,model\ndevice-a,POS,store,{enrolled.isoformat()},\n", encoding="utf-8")
        result = self.run_analysis([])
        device = result["devices"][0]
        self.assertEqual(device["unobserved_gap_minutes"], 60)
        self.assertEqual(device["unknown_connection_minutes"], 60)
        self.assertIn("Unknown connection minutes", (self.customer / "publish" / "report.md").read_text(encoding="utf-8"))
        self.assertIn("Unknown connection minutes", (self.customer / "publish" / "report.html").read_text(encoding="utf-8"))

    def test_telemetry_inside_disconnected_interval_is_conflict_not_reconnect(self):
        events = [self.connection(self.week, False), self.connection(self.week + timedelta(hours=1), True)]
        result = self.run_analysis([self.row(self.week + timedelta(minutes=30))], events)
        interval = result["connection_incidents"][0]
        self.assertEqual(interval["estimated_offline_minutes"], 60)
        self.assertTrue(interval["conflicting_dynamic_telemetry"])
        self.assertEqual(interval["dynamic_samples_during_interval"], 1)
        self.assertEqual(result["data_quality"]["connection_intervals_with_conflicting_telemetry"], 1)

    def test_restart_count_and_action_names_impacted_peripheral(self):
        rows = [self.row(self.week, [self.peripheral("No Respond", "customer-printer")], systemUpTime=3600), self.row(self.week + timedelta(minutes=5), [self.peripheral("No Respond", "customer-printer")], systemUpTime=120)]
        result = self.run_analysis(rows)
        self.assertEqual(result["devices"][0]["possible_restart_candidates"], 1)
        self.assertEqual(result["summary"]["possible_restarts"], 1)
        action = next(action for action in result["action_candidates"] if action["issue"] == "Peripheral fault/disconnection")
        self.assertIn("customer-printer (Printer)", action["evidence"])
        markdown = (self.customer / "publish" / "report.md").read_text(encoding="utf-8")
        self.assertIn("customer-printer", markdown)
        self.assertIn("Time saved: unavailable", markdown)
        self.assertIn("Enrollment analysis: unavailable", markdown)
        self.assertIn("Business-hours downtime: unavailable", markdown)
        self.assertIn("Possible restarts", markdown)

    def test_conflicting_connection_report_has_prominent_quality_notice_and_diagnostic_action(self):
        row = self.row(self.week + timedelta(minutes=30))
        row["item_count"] = 4
        events = [self.connection(self.week, False), self.connection(self.week + timedelta(hours=1), True)]
        result = self.run_analysis([row], events)
        self.assertEqual(result["devices"][0]["conflicting_connection_intervals"], 1)
        self.assertEqual(result["summary"]["conflicting_connection_intervals"], 1)
        action = result["action_candidates"][0]
        self.assertEqual(action["issue"], "Connection-state evidence needs review")
        self.assertIn("1/1", action["evidence"])
        self.assertIn("physical outage is not confirmed", action["evidence"])
        self.assertIn("event delivery", action["suggested_action"])
        for name in ("report.md", "report.html"):
            report = (self.customer / "publish" / name).read_text(encoding="utf-8")
            if name.endswith(".md"):
                self.assertLess(report.index("Data quality notice"), report.index("Suggested checks"))
                self.assertIn("Sampling detected", report)
                self.assertIn("1/1 recorded disconnected-state intervals", report)
                self.assertIn("does not prove physical availability", report)
            else:
                self.assertLess(report.index('aria-label="Data quality notice"'), report.index('id="top-actions"'))
                notice = report.split('aria-label="Data quality notice"', 1)[1].split("</aside>", 1)[0]
                self.assertTrue("Sampling detected" in notice and "1 exported" in notice, "Prominent notice must disclose the weighted source row")
                self.assertTrue("1 of 1 recorded disconnected-state intervals" in notice)
                self.assertTrue("not confirmed physical outages" in notice)
            self.assertTrue("Devices with Dynamic Data this week" in report, "Headline must identify the Dynamic Data reporting population")

    def test_daily_rollup_uses_utc_dates_observed_counts_and_valid_temperature_distribution(self):
        rows = [self.row(self.week - timedelta(minutes=1), [self.peripheral("No Respond")], cpu={"usageInPercent": 20, "tempInCelc": -999, "coreTempInCelc": [40, 50]}, systemUpTime=1000), self.row(self.week + timedelta(minutes=2), [self.peripheral("Disconnected")], cpu={"usageInPercent": 80, "tempInCelc": -999}, systemUpTime=100)]
        events = [self.connection(self.week, False)]
        result = self.run_analysis(rows, events)
        daily = {item["date_utc"]: item for item in result["dashboard"]["daily_rollup"]}
        before, after = (self.week - timedelta(minutes=1)).date().isoformat(), self.week.date().isoformat()
        self.assertEqual(daily[before]["dynamic_records"], 1)
        self.assertEqual(daily[before]["peripheral_error_samples"], 1)
        self.assertEqual(daily[before]["cpu_temperature_p95"], 50)
        self.assertEqual(daily[after]["dynamic_records"], 1)
        self.assertEqual(daily[after]["reporting_devices"], 1)
        self.assertEqual(daily[after]["connection_events"], 1)
        self.assertEqual(daily[after]["peripheral_disconnected_samples"], 1)
        self.assertIsNone(daily[after]["cpu_temperature_p95"])
        self.assertEqual(daily[after]["possible_restart_candidates"], 1)
        self.assertEqual(result["data_quality"]["invalid_cpu_temperature_values"], 2)
        self.assertIsNone(result["devices"][0]["cpu_temperature_max"])
        device_daily = {item["date_utc"]: item for item in result["dashboard"]["device_series"]["device-a"]}
        self.assertEqual(device_daily[before]["uptime_max_seconds"], 1000)
        self.assertEqual(device_daily[after]["uptime_max_seconds"], 100)
        empty_date = self.start.date().isoformat()
        self.assertTrue(daily[empty_date]["coverage_known"])
        self.assertEqual(daily[empty_date]["dynamic_records"], 0)
        self.assertIsNone(daily[empty_date]["cpu_temperature_p95"])
        self.assertEqual(result["connection_incidents"][0]["estimated_offline_minutes"], 7*24*60)

    def test_unverified_daily_coverage_is_null_not_zero(self):
        self.run_analysis([])
        (self.customer / "raw" / "data.jsonl").write_text("{}\n", encoding="utf-8")
        result = analyze_customer(self.customer, "tenant-one", "Customer")
        for item in result["dashboard"]["daily_rollup"]:
            self.assertFalse(item["coverage_known"])
            self.assertIsNone(item["dynamic_records"])
            self.assertIsNone(item["connection_events"])

    def test_reboot_day_and_week_follow_estimated_boot_not_arrival(self):
        rows = [self.row(self.week-timedelta(minutes=5), systemUpTime=3600), self.row(self.week+timedelta(minutes=5), systemUpTime=400)]
        result = self.run_analysis(rows)
        self.assertEqual(result["summary"]["possible_restarts"], 0)
        self.assertEqual(result["summary"]["reboot_events_full_window"], 1)
        self.assertEqual(result["devices"][0]["arrival_order_uptime_drop_count"], 1)
        self.assertEqual(result["devices"][0]["possible_restart_candidates"], 0)
        daily = {item["date_utc"]: item for item in result["dashboard"]["daily_rollup"]}
        self.assertEqual(daily[(self.week-timedelta(days=1)).date().isoformat()]["possible_restart_candidates"], 1)
        self.assertEqual(daily[self.week.date().isoformat()]["possible_restart_candidates"], 0)
        event = result["reboot_history"]["events"][0]
        self.assertEqual(event["period"], "baseline")
        self.assertEqual(event["source_ref"]["path"], "raw/data.jsonl")
        self.assertEqual(event["source_ref"]["line_number"], 2)

    def test_invalid_nonfinite_uptime_remains_diagnostic_and_json_safe(self):
        result = self.run_analysis([self.row(self.week, systemUpTime=float("nan"))])
        self.assertEqual(result["summary"]["possible_restarts"], 0)
        self.assertEqual(result["reboot_history"]["quality"]["invalid_or_missing_uptime"], 1)
        self.assertIsNone(result["devices"][0]["latest_uptime_seconds"])
        json.dumps(result, allow_nan=False)

    def test_rolling_thirty_days_keeps_partial_utc_edge_dates(self):
        self.start += timedelta(hours=12)
        self.end += timedelta(hours=12)
        self.week += timedelta(hours=12)
        result = self.run_analysis([self.row(self.start), self.row(self.end - timedelta(microseconds=1))])
        daily = result["dashboard"]["daily_rollup"]
        self.assertEqual(len(daily), 31)
        self.assertEqual(daily[0]["dynamic_records"], 1)
        self.assertEqual(daily[-1]["dynamic_records"], 1)
        self.assertEqual(daily[0]["period_start_utc"], self.start.isoformat().replace("+00:00", "Z"))
        self.assertEqual(daily[-1]["period_end_utc"], self.end.isoformat().replace("+00:00", "Z"))

    def test_latest_peripheral_count_distinguishes_missing_field_empty_list_and_stale_observation(self):
        result = self.run_analysis([self.row(self.week)])
        self.assertIsNone(result["devices"][0]["latest_peripheral_count"])
        self.assertEqual(result["devices"][0]["latest_peripheral_observation_status"], "no_valid_observation")
        result = self.run_analysis([self.row(self.week, [])])
        self.assertEqual(result["devices"][0]["latest_peripheral_count"], 0)
        self.assertEqual(result["devices"][0]["latest_peripheral_observation_status"], "latest_record_valid")
        old = self.week - timedelta(days=1)
        result = self.run_analysis([self.row(old, [self.peripheral(identity="ESDPRT001")]), self.row(self.week)])
        device = result["devices"][0]
        self.assertEqual(device["latest_peripheral_count"], 1)
        self.assertEqual(device["latest_peripheral_observed_utc"], old.isoformat().replace("+00:00", "Z"))
        self.assertEqual(device["latest_peripheral_ids"], ["ESDPRT001"])
        self.assertEqual(device["latest_peripheral_observation_status"], "latest_record_unavailable")
        self.assertFalse(device["latest_peripheral_in_report_window"])
        self.assertTrue(any("device-local port" in text for text in result["limitations"]))

    def test_temperature_normalizer_excludes_below_absolute_zero_and_preserves_raw_values(self):
        from customer_statistic.analysis import _sample
        payload = {"cpu": {"tempInCelc": -999, "coreTempInCelc": [-999, 42]}}
        sample = _sample(self.row(self.week), payload, self.week)
        self.assertEqual(sample["cpu_temperature"], 42)
        self.assertEqual(sample["invalid_cpu_temperature_values"], 2)
        self.assertEqual(payload["cpu"]["tempInCelc"], -999)
        self.assertEqual(payload["cpu"]["coreTempInCelc"], [-999, 42])
        sample = _sample(self.row(self.week), {"CPU": {"Core": [{"temperature": -999}]}}, self.week)
        self.assertIsNone(sample["cpu_temperature"])
        self.assertEqual(sample["invalid_cpu_temperature_values"], 1)

    def test_foreign_or_missing_customer_identity_stops_analysis(self):
        row = self.row(self.week)
        row["customer_identity"] = "another-tenant"
        with self.assertRaisesRegex(ValueError, "foreign customer identity"):
            self.run_analysis([row])

    def test_absent_peripheral_is_not_confirmed_recovery(self):
        result = self.run_analysis([self.row(self.week, [self.peripheral("No Respond")]), self.row(self.week + timedelta(minutes=5), [])])
        self.assertFalse(result["peripheral_incidents"][0]["recovery_observed"])


if __name__ == "__main__":
    unittest.main()
