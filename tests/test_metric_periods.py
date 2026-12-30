import csv
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.analysis import analyze_customer

UTC = timezone.utc


class MetricPeriodTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.customer = Path(self.temporary.name)
        for directory in ("raw", "connection", "metadata"):
            (self.customer/directory).mkdir()
        self.start = datetime(2026, 11, 29, tzinfo=UTC)
        self.end = self.start+timedelta(days=30)
        self.week = self.end-timedelta(days=7)

    def row(self, stamp, status="Good", device="device-a", uptime=None, cpu=None, peripheral_count=None):
        payload = {"peripheral": [{"nodeId": "printer-1", "status": status}]}
        if peripheral_count is not None:
            payload["peripheral"] = [{"nodeId": f"printer-{index+1}", "status": status} for index in range(peripheral_count)]
        if uptime is not None:
            payload["systemUpTime"] = uptime
        if cpu is not None:
            payload["cpu"] = cpu
        return {"customer_identity": "test-customer", "device_id": device, "data_type": 1, "logged_at_utc": stamp.isoformat(), "device_timestamp_utc": stamp.isoformat(), "dynamic_data": payload, "item_count": 1}

    def connection(self, stamp, connected, effective=None, device="device-a"):
        return {"record_kind": "connection", "customer_identity": "test-customer", "device_id": device, "logged_at_utc": stamp.isoformat(), "event_timestamp_utc": (effective or stamp).isoformat(), "connected": connected, "item_count": 1, "event_id": 2100}

    def analyze(self, rows, status="complete", connections=()):
        raw = self.customer/"raw"/"all.jsonl"
        raw.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
        connection_path = self.customer/"connection"/"all.jsonl"
        connection_path.write_text("".join(json.dumps(row)+"\n" for row in connections), encoding="utf-8")
        manifest = {"customer_identity": "test-customer", "run_id": "test-run", "app_insights_app_id": "test-app", "status": status, "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "slices": {"all": {"status": "complete", "path": "raw/all.jsonl", "row_count": len(rows), "sha256": hashlib.sha256(raw.read_bytes()).hexdigest(), "connection_path": "connection/all.jsonl", "connection_row_count": len(connections), "connection_sha256": hashlib.sha256(connection_path.read_bytes()).hexdigest(), "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat()}}}
        (self.customer/"export_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return analyze_customer(self.customer, "test-customer", "Test customer")

    def count_reference(self, rows=None, **changes):
        from customer_statistic.queries import build_query
        reference_start = self.start-max(timedelta(days=7), max(self.start, self.end-timedelta(days=7))-self.start)
        source = self.customer/"reference"/"pre_full_window"/"export_manifest.json"
        source.parent.mkdir(parents=True, exist_ok=True)
        source_manifest = {"customer_identity": "test-customer", "app_insights_app_id": "test-app", "start_utc": reference_start.isoformat(), "end_utc": self.start.isoformat(), "status": "complete"}
        source.write_text(json.dumps(source_manifest), encoding="utf-8")
        rows = rows if rows is not None else [{"device_id": "device-a", "baseline_count": 4, "valid_samples": 5, "mode_share": 0.8}]
        document = {"schema_version": 1, "status": "complete", "customer_identity": "test-customer", "parent_run_id": "test-run", "app_insights_app_id": "test-app", "analysis_start_utc": self.start.isoformat(), "analysis_end_utc": self.end.isoformat(), "reference_start_utc": reference_start.isoformat(), "reference_end_utc": self.start.isoformat(), "method": "retained_preperiod_mode", "source_resource": "TESTRESOURCE", "source_manifest": "reference/pre_full_window/export_manifest.json", "source_manifest_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "query_sha256": hashlib.sha256(build_query("test-customer", reference_start, self.start).encode("utf-8")).hexdigest(), "results_sha256": hashlib.sha256(json.dumps(rows, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(), "devices": rows, **changes}
        (self.customer/"metadata"/"peripheral_count_reference.json").write_text(json.dumps(document), encoding="utf-8")
        return document

    def test_unique_readings_use_saved_boundaries_and_existing_dedup_not_daily_sums(self):
        repeated = self.row(self.week, "No Respond")
        rows = [self.row(self.start-timedelta(microseconds=1)), self.row(self.start), self.row(self.week-timedelta(minutes=5), "No Respond"), repeated, repeated.copy(), self.row(self.week+timedelta(minutes=5), "Unknown"), self.row(self.end, "Error")]
        result = self.analyze(rows)
        periods = result["metric_periods"]["periods"]
        week, full = periods["report_week"], periods["full_window"]
        self.assertEqual(week["summary"]["device_readings"], 2)
        self.assertEqual(full["summary"]["device_readings"], 4)
        self.assertEqual(full["summary"]["reporting_devices"], 1)
        self.assertEqual(result["data_quality"]["duplicate_dynamic_observations"], 1)
        self.assertEqual(sum(row["dynamic_records"] for row in result["dashboard"]["daily_rollup"]), 5)
        device = result["devices"][0]
        self.assertEqual(week["devices"]["device-a"]["device_readings"], device["report_samples"])
        self.assertEqual(full["devices"]["device-a"]["device_readings"], device["report_samples"]+device["baseline_samples"])
        self.assertEqual(week["summary"]["peripheral_fault_episodes"], result["summary"]["peripheral_fault_episodes"])
        self.assertEqual(week["summary"]["peripheral_unknown_episodes"], 1)
        self.assertEqual(full["end_utc"], self.end.isoformat().replace("+00:00", "Z"))

    def test_full_episode_grouping_preserves_one_run_crossing_week_boundary(self):
        prior = self.start+timedelta(days=1)
        rows = [self.row(prior, "Error"), self.row(prior+timedelta(minutes=5), "Good"), self.row(prior+timedelta(days=1), "Unknown"), self.row(prior+timedelta(days=1, minutes=5), "Good")]
        rows += [self.row(self.week+timedelta(minutes=minute), "No Respond") for minute in (-10, -5, 0, 5)]
        result = self.analyze(rows)
        periods = result["metric_periods"]["periods"]
        self.assertEqual(periods["report_week"]["summary"]["peripheral_fault_episodes"], 1)
        self.assertEqual(periods["full_window"]["summary"]["peripheral_fault_episodes"], 2)
        self.assertEqual(periods["full_window"]["summary"]["peripheral_unknown_episodes"], 1)
        weekly_episode = result["peripheral_incidents"][0]
        self.assertTrue(weekly_episode["left_censored"])
        self.assertEqual(weekly_episode["observed_span_minutes"], 5)
        full_episode = next(row for row in result["metric_periods"]["peripheral_incidents_full_window"] if row["sample_count"] == 4)
        self.assertEqual(full_episode["observed_span_minutes"], 15)
        self.assertFalse(full_episode["left_censored"])
        self.assertEqual(full_episode["first_observed_utc"], (self.week-timedelta(minutes=10)).isoformat().replace("+00:00", "Z"))

    def test_reboot_periods_use_estimated_event_time_and_do_not_double_count_copies(self):
        rows = [self.row(self.week-timedelta(minutes=5), uptime=3600), self.row(self.week+timedelta(minutes=5), uptime=400), self.row(self.week+timedelta(minutes=10), uptime=700), self.row(self.week+timedelta(minutes=15), uptime=1000), self.row(self.week+timedelta(minutes=20), uptime=100), self.row(self.week+timedelta(minutes=25), uptime=400), self.row(self.week+timedelta(minutes=30), uptime=700)]
        rows.insert(2, rows[1].copy())
        result = self.analyze(rows)
        periods = result["metric_periods"]["periods"]
        self.assertEqual(periods["full_window"]["summary"]["reboot_events"], 2)
        self.assertEqual(periods["report_week"]["summary"]["reboot_events"], 1)
        self.assertEqual(periods["report_week"]["summary"]["reboot_events"], result["summary"]["possible_restarts"])
        self.assertEqual(periods["full_window"]["summary"]["reboot_events"], result["reboot_history"]["summary"]["full_window_events"])

    def test_zero_reading_inventory_devices_remain_explicit_in_both_period_maps(self):
        (self.customer/"metadata"/"devices.csv").write_text("device_id,label\ndevice-empty,Empty POS\n", encoding="utf-8")
        result = self.analyze([self.row(self.start), self.row(self.week, device="device-b")], status="incomplete")
        metric_periods = result["metric_periods"]
        self.assertTrue(metric_periods["available"])
        for period in metric_periods["periods"].values():
            device = period["devices"]["device-empty"]
            self.assertEqual({key: device[key] for key in ("device_readings", "peripheral_fault_episodes", "peripheral_unknown_episodes", "reboot_events")}, {"device_readings": 0, "peripheral_fault_episodes": 0, "peripheral_unknown_episodes": 0, "reboot_events": 0})
            self.assertEqual(device["cpu_usage_samples"], 0)
            self.assertIsNone(device["cpu_temperature_p95"])
            self.assertIsNone(period["summary"]["cpu_usage_p95"])
            self.assertEqual(period["summary"]["cpu_usage_samples"], 0)
            self.assertEqual(period["summary"]["devices_with_cpu_temperature"], 0)
        self.assertEqual(metric_periods["periods"]["report_week"]["summary"]["reporting_devices"], 1)
        self.assertEqual(metric_periods["periods"]["full_window"]["summary"]["reporting_devices"], 2)
        self.assertTrue(any("partial" in text and "computed" in text for text in metric_periods["limitations"]))

    def test_period_csv_and_full_incident_csv_match_computed_contract(self):
        result = self.analyze([self.row(self.start, "Error"), self.row(self.week, "Unknown")])
        with (self.customer/"publish"/"device_period_metrics.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 2)
        by_period = {row["period"]: row for row in rows}
        self.assertEqual(int(by_period["full_window"]["device_readings"]), 2)
        self.assertEqual(int(by_period["report_week"]["device_readings"]), 1)
        self.assertEqual(by_period["report_week"]["start_utc"], result["window"]["report_start_utc"])
        with (self.customer/"publish"/"peripheral_incidents_full_window.csv").open(encoding="utf-8-sig", newline="") as handle:
            incidents = list(csv.DictReader(handle))
        self.assertEqual(len(incidents), 2)
        self.assertEqual({row["category"] for row in incidents}, {"error", "unknown"})
        self.assertEqual(set(incidents[0]), set(next(csv.DictReader((self.customer/"publish"/"peripheral_incidents.csv").read_text(encoding="utf-8-sig").splitlines()))))

    def test_cpu_percentiles_pool_selected_dedup_readings_not_device_or_day_percentiles(self):
        high = self.row(self.week-timedelta(days=1), device="device-b", cpu={"usageInPercent": 100, "tempInCelc": 80})
        rows = [high, high.copy(), high.copy()]
        rows += [self.row(self.week+timedelta(minutes=5*index), cpu={"usageInPercent": 0, "tempInCelc": 20}) for index in range(19)]
        result = self.analyze(rows)
        full, week = (result["metric_periods"]["periods"][key] for key in ("full_window", "report_week"))
        self.assertTrue(full["cpu_statistics_available"])
        self.assertEqual(full["summary"]["cpu_usage_samples"], 20)
        self.assertEqual(full["summary"]["cpu_usage_p95"], 5)
        self.assertEqual(full["summary"]["cpu_temperature_p95"], 23)
        self.assertEqual(full["summary"]["cpu_usage_max"], 100)
        self.assertEqual(full["summary"]["devices_with_cpu_usage"], 2)
        self.assertEqual(full["summary"]["devices_with_cpu_temperature"], 2)
        self.assertEqual(week["summary"]["cpu_usage_p95"], 0)
        self.assertEqual(week["summary"]["cpu_usage_samples"], 19)
        self.assertEqual(week["summary"]["devices_with_cpu_usage"], 1)
        self.assertEqual(full["devices"]["device-a"]["cpu_usage_p95"], 0)
        self.assertEqual(full["devices"]["device-b"]["cpu_usage_p95"], 100)
        self.assertIsNone(week["devices"]["device-b"]["cpu_usage_p95"])
        high_date = (self.week-timedelta(days=1)).date().isoformat()
        high_day = next(row for row in full["cpu_device_series"]["device-b"] if row["date_utc"] == high_date)
        self.assertEqual(high_day["cpu_usage_samples"], 1)
        for device in result["devices"]:
            self.assertEqual(week["devices"][device["device_id"]]["cpu_usage_p95"], device["cpu_usage_p95"])
            self.assertEqual(week["devices"][device["device_id"]]["cpu_temperature_samples"], device["cpu_temperature_samples"])

    def test_cpu_series_recompute_partial_utc_days_at_selected_bounds(self):
        self.start += timedelta(hours=12)
        self.end += timedelta(hours=12)
        self.week += timedelta(hours=12)
        rows = [self.row(self.start-timedelta(microseconds=1), cpu={"usageInPercent": 99}), self.row(self.start, cpu={"usageInPercent": 10, "tempInCelc": 30}), self.row(self.week-timedelta(minutes=1), cpu={"usageInPercent": 90, "tempInCelc": 80}), self.row(self.week, cpu={"usageInPercent": 20, "tempInCelc": 40}), self.row(self.week+timedelta(hours=1), cpu={"usageInPercent": 40, "tempInCelc": 60}), self.row(self.end-timedelta(microseconds=1), cpu={"usageInPercent": 0, "tempInCelc": 0}), self.row(self.end, cpu={"usageInPercent": 100})]
        result = self.analyze(rows)
        full, week = (result["metric_periods"]["periods"][key] for key in ("full_window", "report_week"))
        self.assertEqual(full["summary"]["cpu_usage_samples"], 5)
        self.assertEqual(week["summary"]["cpu_usage_samples"], 3)
        self.assertEqual(len(full["cpu_daily_rollup"]), 31)
        first = week["cpu_daily_rollup"][0]
        self.assertEqual(first["period_start_utc"], self.week.isoformat().replace("+00:00", "Z"))
        self.assertEqual(first["cpu_usage_p95"], 39)
        self.assertEqual(first["cpu_temperature_p95"], 59)
        self.assertEqual(first["cpu_usage_samples"], 2)
        original_day = next(row for row in result["dashboard"]["daily_rollup"] if row["date_utc"] == first["date_utc"])
        self.assertNotEqual(first["cpu_usage_p95"], original_day["cpu_usage_p95"])
        device_first = week["cpu_device_series"]["device-a"][0]
        self.assertEqual(device_first["period_start_utc"], first["period_start_utc"])
        self.assertEqual(device_first["cpu_usage_p95"], 39)
        self.assertEqual(full["cpu_daily_rollup"][-1]["period_end_utc"], self.end.isoformat().replace("+00:00", "Z"))
        self.assertEqual(week["cpu_daily_rollup"][-1]["cpu_usage_p95"], 0)

    def test_cpu_missing_invalid_and_zero_readings_keep_distinct_meanings(self):
        rows = [self.row(self.week, cpu={"usageInPercent": 0, "tempInCelc": 0}), self.row(self.week+timedelta(minutes=5), cpu={"usageInPercent": -999, "tempInCelc": -999}), self.row(self.week+timedelta(minutes=10), cpu={"usageInPercent": 101, "tempInCelc": -999, "coreTempInCelc": [-999, 40]}), self.row(self.week+timedelta(minutes=15))]
        result = self.analyze(rows)
        for period in result["metric_periods"]["periods"].values():
            stats = period["summary"]
            self.assertEqual(stats["cpu_usage_samples"], 1)
            self.assertEqual(stats["cpu_usage_p95"], 0)
            self.assertEqual(stats["cpu_temperature_samples"], 2)
            self.assertEqual(stats["cpu_temperature_p95"], 38)
            empty = next(row for row in period["cpu_daily_rollup"] if row["cpu_usage_samples"] == 0)
            self.assertIsNone(empty["cpu_usage_p95"])
            self.assertIsNone(empty["cpu_temperature_max"])

    def test_cpu_daily_unknown_coverage_is_null_but_summary_retains_observed_values(self):
        self.analyze([self.row(self.week, cpu={"usageInPercent": 0, "tempInCelc": 0})])
        path = self.customer/"export_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["slices"]["all"].pop("sha256")
        path.write_text(json.dumps(manifest), encoding="utf-8")
        result = analyze_customer(self.customer, "test-customer", "Test customer")
        for period in result["metric_periods"]["periods"].values():
            self.assertEqual(period["summary"]["cpu_usage_samples"], 1)
            self.assertEqual(period["summary"]["cpu_usage_p95"], 0)
            for row in period["cpu_daily_rollup"]:
                self.assertFalse(row["coverage_known"])
                self.assertIsNone(row["cpu_usage_p95"])
                self.assertIsNone(row["cpu_usage_samples"])

    def test_cpu_statistics_are_in_period_csv_and_both_device_series_metrics(self):
        result = self.analyze([self.row(self.start, cpu={"usageInPercent": 100, "tempInCelc": 80}), self.row(self.week, cpu={"usageInPercent": 0, "tempInCelc": 20})])
        with (self.customer/"publish"/"device_period_metrics.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = {row["period"]: row for row in csv.DictReader(handle)}
        self.assertEqual(float(rows["full_window"]["cpu_usage_p95"]), 95)
        self.assertEqual(float(rows["full_window"]["cpu_temperature_p95"]), 77)
        self.assertEqual(int(rows["report_week"]["cpu_usage_samples"]), 1)
        series = result["metric_periods"]["periods"]["report_week"]["cpu_device_series"]["device-a"]
        self.assertEqual(series[0]["cpu_usage_p95"], 0)
        self.assertEqual(series[0]["cpu_temperature_p95"], 20)

    def test_connectivity_cross_week_seed_repeats_and_unique_conflict_clipping(self):
        rows = [self.row(self.week-timedelta(minutes=5)), self.row(self.week), self.row(self.week), self.row(self.week+timedelta(minutes=10))]
        events = [self.connection(self.week-timedelta(minutes=10), False), self.connection(self.week+timedelta(minutes=5), False), self.connection(self.week+timedelta(minutes=10), True)]
        result = self.analyze(rows, connections=events)
        week, full = (result["metric_periods"]["periods"][key] for key in ("report_week", "full_window"))
        self.assertTrue(week["connectivity_runtime_available"])
        self.assertEqual(week["summary"]["connection_records_used"], 2)
        self.assertEqual(full["summary"]["connection_records_used"], 3)
        self.assertEqual(week["summary"]["connection_offline_episodes"], 1)
        self.assertEqual(week["summary"]["estimated_offline_minutes"], 10)
        self.assertEqual(full["summary"]["estimated_offline_minutes"], 20)
        self.assertEqual(week["connection_incidents"][0]["dynamic_samples_during_interval"], 1)
        self.assertEqual(full["connection_incidents"][0]["dynamic_samples_during_interval"], 2)
        self.assertTrue(week["connection_incidents"][0]["left_censored"])
        self.assertEqual(week["summary"]["unknown_connection_minutes"], 0)
        self.assertGreater(full["summary"]["unknown_connection_minutes"], 0)
        self.assertIsNone(week["summary"]["business_hours_offline_minutes"])
        legacy = result["devices"][0]
        for field in ("connection_offline_episodes", "estimated_offline_minutes", "unknown_connection_minutes", "known_connection_minutes", "unobserved_gap_count", "unobserved_gap_minutes"):
            self.assertEqual(week["devices"]["device-a"][field], legacy[field])

    def test_effective_time_boundaries_seed_and_end_exclusive(self):
        midnight = self.week
        self.start, self.end = midnight+timedelta(minutes=10), midnight+timedelta(minutes=40)
        rows = [self.row(midnight+timedelta(minutes=minute)) for minute in (10, 20, 30, 40)]
        events = [self.connection(midnight+timedelta(minutes=11), False, midnight+timedelta(minutes=5)), self.connection(midnight+timedelta(minutes=15), False), self.connection(midnight+timedelta(minutes=20), True), self.connection(midnight+timedelta(minutes=30), False), self.connection(midnight+timedelta(minutes=39), True, midnight+timedelta(minutes=40))]
        result = self.analyze(rows, connections=events)
        period = result["metric_periods"]["periods"]["full_window"]
        self.assertEqual(period["summary"]["connection_records_used"], 3)
        self.assertEqual(period["summary"]["connection_offline_episodes"], 2)
        self.assertEqual(period["summary"]["estimated_offline_minutes"], 20)
        self.assertEqual(period["summary"]["known_connection_minutes"], 30)
        self.assertEqual(period["summary"]["unknown_connection_minutes"], 0)
        self.assertEqual(period["summary"]["unobserved_gap_minutes"], 0)
        first, last = period["connection_incidents"]
        self.assertTrue(first["left_censored"])
        self.assertTrue(last["right_censored"])
        self.assertEqual(first["dynamic_samples_during_interval"], 1)
        self.assertEqual(last["dynamic_samples_during_interval"], 1)

    def test_unknown_state_and_no_events_do_not_become_zero_offline(self):
        result = self.analyze([self.row(self.week), self.row(self.week, device="device-b")], connections=[self.connection(self.week+timedelta(minutes=10), True)])
        week = result["metric_periods"]["periods"]["report_week"]
        a, b = week["devices"]["device-a"], week["devices"]["device-b"]
        self.assertEqual(a["unknown_connection_minutes"], 10)
        self.assertEqual(a["estimated_offline_minutes"], 0)
        self.assertIsNone(b["estimated_offline_minutes"])
        self.assertEqual(b["unknown_connection_minutes"], 7*24*60)
        self.assertIsNone(week["summary"]["estimated_offline_minutes"])
        self.assertEqual(week["summary"]["devices_with_connection_evidence"], 1)
        self.assertEqual(week["summary"]["known_connection_minutes"]+week["summary"]["unknown_connection_minutes"], week["summary"]["observation_device_minutes"])

    def test_zero_duration_boundary_spans_are_removed_without_changing_legacy_intervals(self):
        events = [self.connection(self.week-timedelta(minutes=1), False), self.connection(self.week, True), self.connection(self.week+timedelta(minutes=5), False), self.connection(self.week+timedelta(minutes=5), True)]
        result = self.analyze([self.row(self.week)], connections=events)
        week = result["metric_periods"]["periods"]["report_week"]
        self.assertEqual(week["summary"]["connection_records_used"], 3)
        self.assertEqual(week["summary"]["connection_offline_episodes"], 0)
        self.assertEqual(week["connection_incidents"], [])
        self.assertEqual(week["summary"]["estimated_offline_minutes"], 0)
        self.assertEqual(result["summary"]["connection_offline_episodes"], 2)

    def test_runtime_uses_latest_logged_valid_zero_and_only_its_device_time_for_boot(self):
        baseline = self.row(self.week-timedelta(days=1), uptime=5000)
        zero = self.row(self.week+timedelta(minutes=5), uptime=0)
        zero["device_timestamp_utc"] = (self.week+timedelta(minutes=2)).isoformat()
        rows = [baseline, self.row(self.week, uptime=1000), zero, self.row(self.week+timedelta(minutes=10), uptime=-999)]
        result = self.analyze(rows)
        week, full = (result["metric_periods"]["periods"][key] for key in ("report_week", "full_window"))
        runtime = week["devices"]["device-a"]
        self.assertEqual(runtime["latest_uptime_seconds"], 0)
        self.assertEqual(runtime["runtime_samples"], 2)
        self.assertEqual(runtime["max_uptime_seconds"], 1000)
        self.assertEqual(runtime["estimated_boot_at_utc"], (self.week+timedelta(minutes=2)).isoformat().replace("+00:00", "Z"))
        self.assertEqual(runtime["runtime_observed_at_utc"], (self.week+timedelta(minutes=5)).isoformat().replace("+00:00", "Z"))
        self.assertEqual(full["summary"]["runtime_samples"], 3)
        self.assertEqual(full["summary"]["max_uptime_seconds"], 5000)
        self.assertEqual(week["summary"]["devices_with_runtime"], 1)
        self.assertEqual(runtime["latest_uptime_seconds"], result["devices"][0]["latest_uptime_seconds"])

    def test_runtime_baseline_only_and_missing_device_time_never_use_arrival_boot(self):
        missing_time = self.row(self.week, device="device-b", uptime=100)
        missing_time["device_timestamp_utc"] = None
        result = self.analyze([self.row(self.start, uptime=1000), missing_time])
        week, full = (result["metric_periods"]["periods"][key] for key in ("report_week", "full_window"))
        self.assertIsNone(week["devices"]["device-a"]["latest_uptime_seconds"])
        self.assertEqual(week["devices"]["device-a"]["runtime_samples"], 0)
        self.assertEqual(full["devices"]["device-a"]["latest_uptime_seconds"], 1000)
        self.assertEqual(week["devices"]["device-b"]["runtime_samples"], 1)
        self.assertIsNone(week["devices"]["device-b"]["estimated_boot_at_utc"])
        self.assertIsNone(week["devices"]["device-b"]["runtime_device_timestamp_utc"])

    def test_gap_and_connection_device_minutes_clip_at_verified_enrollment(self):
        enrollment = self.end-timedelta(minutes=30)
        (self.customer/"metadata"/"devices.csv").write_text(f"device_id,enrolled_at_utc,RegisterDate\ndevice-a,{enrollment.isoformat()},2020-01-01\n", encoding="utf-8")
        rows = [self.row(enrollment+timedelta(minutes=10)), self.row(enrollment+timedelta(minutes=20, seconds=1))]
        result = self.analyze(rows)
        for period in result["metric_periods"]["periods"].values():
            device = period["devices"]["device-a"]
            self.assertEqual(device["observation_start_utc"], enrollment.isoformat().replace("+00:00", "Z"))
            self.assertEqual(device["unknown_connection_minutes"], 30)
            self.assertEqual(device["unobserved_gap_count"], 1)
            self.assertAlmostEqual(device["unobserved_gap_minutes"], 10.017, places=3)
            self.assertEqual(period["summary"]["observation_device_minutes"], 30)

    def test_full_connection_csv_and_period_runtime_csv_export_selected_evidence(self):
        result = self.analyze([self.row(self.week, uptime=0)], connections=[self.connection(self.week, False), self.connection(self.week+timedelta(minutes=5), True)])
        with (self.customer/"publish"/"connection_incidents_full_window.csv").open(encoding="utf-8-sig", newline="") as handle:
            intervals = list(csv.DictReader(handle))
        self.assertEqual(len(intervals), 1)
        self.assertEqual(float(intervals[0]["estimated_offline_minutes"]), 5)
        self.assertIn("reported event_timestamp_utc", intervals[0]["timestamp_basis"])
        with (self.customer/"publish"/"device_period_metrics.csv").open(encoding="utf-8-sig", newline="") as handle:
            periods = {row["period"]: row for row in csv.DictReader(handle)}
        self.assertEqual(int(periods["report_week"]["connection_records_used"]), 2)
        self.assertEqual(float(periods["full_window"]["latest_uptime_seconds"]), 0)
        self.assertEqual(int(periods["report_week"]["runtime_samples"]), 1)
        self.assertEqual(periods["report_week"]["runtime_observed_at_utc"], result["metric_periods"]["periods"]["report_week"]["devices"]["device-a"]["runtime_observed_at_utc"])

    def test_invalid_event_time_falls_back_to_log_and_registration_is_not_enrollment(self):
        (self.customer/"metadata"/"devices.csv").write_text("device_id,group_name,RegisterDate\ndevice-a,store,2026-12-28T12:00:00\n", encoding="utf-8")
        (self.customer/"metadata"/"business_hours.csv").write_text(f"group_name,timezone,weekday,open,close\nstore,UTC,{self.week.weekday()},09:00,17:00\n", encoding="utf-8")
        disconnected = self.connection(self.week+timedelta(hours=8), False)
        disconnected["event_timestamp_utc"] = "invalid"
        result = self.analyze([self.row(self.week, uptime=1000), self.row(self.week, device="device-b", uptime=2000)], connections=[disconnected, self.connection(self.week+timedelta(hours=10), True)])
        week = result["metric_periods"]["periods"]["report_week"]
        device = week["devices"]["device-a"]
        self.assertEqual(device["observation_start_utc"], self.week.isoformat().replace("+00:00", "Z"))
        self.assertEqual(device["connection_records_used"], 2)
        self.assertEqual(device["estimated_offline_minutes"], 120)
        self.assertEqual(device["business_hours_offline_minutes"], 60)
        self.assertEqual(device["unknown_connection_minutes"], 8*60)
        self.assertEqual(week["summary"]["max_uptime_seconds"], 2000)
        self.assertEqual(week["summary"]["runtime_samples"], 2)
        self.assertEqual(week["summary"]["devices_with_runtime"], 2)
        self.assertIsNone(week["summary"]["estimated_offline_minutes"])

    def test_full_count_reductions_need_independent_reference_and_keep_weekly_legacy(self):
        rows = [self.row(self.start+timedelta(minutes=5*index), peripheral_count=3) for index in range(2)]
        rows += [self.row(self.week+timedelta(minutes=5*index), peripheral_count=2) for index in range(4)]
        missing = self.analyze(rows)
        full = missing["metric_periods"]["periods"]["full_window"]
        self.assertTrue(full["count_reduction_actions_available"])
        self.assertIsNone(full["devices"]["device-a"]["peripheral_baseline_count"])
        self.assertIsNone(full["summary"]["shortage_candidate_episodes"])
        self.assertEqual(full["summary"]["known_shortage_candidate_episodes"], 0)
        self.assertEqual(full["shortage_candidates"], [])
        self.count_reference()
        bound = self.analyze(rows)
        week, full = (bound["metric_periods"]["periods"][key] for key in ("report_week", "full_window"))
        self.assertEqual(week["devices"]["device-a"]["peripheral_baseline_count"], 3)
        self.assertEqual(full["devices"]["device-a"]["peripheral_baseline_count"], 4)
        self.assertEqual(week["summary"]["shortage_candidate_episodes"], 1)
        self.assertEqual(full["summary"]["shortage_candidate_episodes"], 1)
        self.assertEqual(bound["devices"][0]["shortage_candidate_episodes"], missing["devices"][0]["shortage_candidate_episodes"])
        self.assertEqual(bound["action_candidates"], missing["action_candidates"])
        candidate = full["shortage_candidates"][0]
        self.assertEqual(candidate["reference_sample_count"], 5)
        self.assertEqual(candidate["reference_mode_share"], 0.8)
        self.assertEqual(full["devices"]["device-a"]["latest_peripheral_count"], 2)

    def test_count_reference_rejects_stale_customer_resource_run_and_corruption(self):
        rows = [self.row(self.week, peripheral_count=2)]
        changes = [{"customer_identity": "foreign"}, {"parent_run_id": "stale-run"}, {"app_insights_app_id": "foreign-app"}, {"analysis_start_utc": (self.start-timedelta(days=1)).isoformat()}, {"reference_end_utc": (self.start+timedelta(days=1)).isoformat()}, {"query_sha256": "0"*64}, {"results_sha256": "0"*64}, {"source_manifest_sha256": "0"*64}, {"source_manifest": "../foreign_manifest.json"}]
        for change in changes:
            with self.subTest(change=change):
                self.count_reference(**change)
                full = self.analyze(rows)["metric_periods"]["periods"]["full_window"]
                self.assertEqual(full["count_reduction_reference"]["status"], "invalid")
                self.assertIsNone(full["devices"]["device-a"]["shortage_candidate_episodes"])

    def test_count_reference_coverage_is_nullable_and_zero_baseline_is_valid(self):
        self.count_reference(rows=[{"device_id": "device-a", "baseline_count": 0, "valid_samples": 10, "mode_share": 1.0}])
        rows = [self.row(self.week, peripheral_count=0), self.row(self.week, device="device-b", peripheral_count=2)]
        full = self.analyze(rows)["metric_periods"]["periods"]["full_window"]
        a, b = full["devices"]["device-a"], full["devices"]["device-b"]
        self.assertEqual(a["peripheral_baseline_count"], 0)
        self.assertEqual(a["shortage_candidate_episodes"], 0)
        self.assertEqual(a["latest_peripheral_count"], 0)
        self.assertIsNone(b["shortage_candidate_episodes"])
        self.assertEqual(full["summary"]["devices_with_count_reference"], 1)
        self.assertEqual(full["summary"]["devices_without_count_reference"], 1)
        self.assertEqual(full["summary"]["count_reference_coverage"], 0.5)
        self.assertIsNone(full["summary"]["shortage_candidate_episodes"])

    def test_weekly_count_mode_tie_and_boundary_grouping_preserve_legacy(self):
        rows = [self.row(self.start, peripheral_count=3), self.row(self.start+timedelta(minutes=5), peripheral_count=4)]
        rows += [self.row(self.week+timedelta(minutes=minute), peripheral_count=2) for minute in (-5, 5, 10, 15)]
        result = self.analyze(rows)
        week = result["metric_periods"]["periods"]["report_week"]
        self.assertEqual(week["devices"]["device-a"]["peripheral_baseline_count"], 2)
        # The count2 pre-week observation joins the modal sample counts; explicit
        # tie between2/3/4 selects2, so no false shortage is inferred.
        self.assertEqual(week["devices"]["device-a"]["peripheral_baseline_mode_share"], 0.3333)
        rows.insert(1, self.row(self.start+timedelta(minutes=1), peripheral_count=3))
        result = self.analyze(rows)
        week = result["metric_periods"]["periods"]["report_week"]
        self.assertEqual(week["devices"]["device-a"]["peripheral_baseline_count"], 3)
        self.assertEqual(week["summary"]["shortage_candidate_episodes"], 1)
        self.assertTrue(week["shortage_candidates"][0]["left_censored"])
        self.assertEqual(week["shortage_candidates"][0]["observed_span_minutes"], 15)
        self.assertEqual(week["summary"]["shortage_candidate_episodes"], result["summary"]["shortage_candidate_episodes"])

    def test_count_and_cpu_persistence_use_existing_three_decimal_minutes(self):
        self.count_reference()
        (self.customer/"metadata"/"analysis_rules.json").write_text(json.dumps({"cpu_usage_threshold": 80}), encoding="utf-8")
        rows = [self.row(self.start, peripheral_count=3)]
        offsets = (timedelta(), timedelta(minutes=5), timedelta(minutes=10), timedelta(minutes=15, microseconds=-6804))
        rows += [self.row(self.week+offset, peripheral_count=2, cpu={"usageInPercent": 90}) for offset in offsets]
        result = self.analyze(rows)
        for period in result["metric_periods"]["periods"].values():
            self.assertEqual(period["summary"]["shortage_candidate_episodes"], 1)
            self.assertEqual(period["summary"]["cpu_threshold_candidate_episodes"], 1)
            candidate = period["shortage_candidates"][0]
            self.assertEqual(candidate["observed_span_minutes"], 15)
            self.assertEqual(candidate["last_observed_utc"], (self.week+offsets[-1]).isoformat().replace("+00:00", "Z"))

    def test_scoped_actions_are_regenerated_from_selected_evidence_not_weekly_actions(self):
        earlier = self.start+timedelta(days=1)
        rows = [self.row(earlier+timedelta(minutes=5*index), status="Error", device="device-old", cpu={"usageInPercent": 90}) for index in range(4)]
        rows += [self.row(self.week+timedelta(minutes=5*index), device="device-a", cpu={"usageInPercent": 10}) for index in range(4)]
        (self.customer/"metadata"/"analysis_rules.json").write_text(json.dumps({"cpu_usage_threshold": 80}), encoding="utf-8")
        events = [self.connection(earlier, False, device="device-old"), self.connection(earlier+timedelta(minutes=5), True, device="device-old")]
        result = self.analyze(rows, connections=events)
        week, full = (result["metric_periods"]["periods"][key] for key in ("report_week", "full_window"))
        self.assertEqual(week["action_candidates"], [])
        full_issues = {action["issue"] for action in full["action_candidates"]}
        self.assertIn("Peripheral fault/disconnection", full_issues)
        self.assertIn("Configured CPU threshold exceeded", full_issues)
        self.assertIn("Connection-state evidence needs review", full_issues)
        self.assertEqual(result["action_candidates"], [])
        self.assertEqual(full["summary"]["action_candidates"], len(full["action_candidates"]))
        for action in full["action_candidates"]:
            self.assertEqual(action["period"], "full_window")
            self.assertEqual(action["start_utc"], full["start_utc"])

    def test_latest_peripheral_fields_never_borrow_an_observation_outside_selected_period(self):
        missing = self.row(self.week)
        missing["dynamic_data"].pop("peripheral")
        result = self.analyze([self.row(self.start, peripheral_count=3), missing])
        week, full = (result["metric_periods"]["periods"][key] for key in ("report_week", "full_window"))
        self.assertIsNone(week["devices"]["device-a"]["latest_peripheral_count"])
        self.assertEqual(week["devices"]["device-a"]["latest_peripheral_observation_status"], "no_valid_observation")
        self.assertEqual(full["devices"]["device-a"]["latest_peripheral_count"], 3)
        self.assertEqual(full["devices"]["device-a"]["latest_peripheral_observation_status"], "latest_record_unavailable")
        self.assertEqual(full["devices"]["device-a"]["latest_peripheral_observed_utc"], self.start.isoformat().replace("+00:00", "Z"))

    def test_reduction_and_recommended_action_csv_include_scope_and_reference(self):
        self.count_reference()
        rows = [self.row(self.start, peripheral_count=3)]+[self.row(self.week+timedelta(minutes=5*index), peripheral_count=2) for index in range(4)]
        result = self.analyze(rows)
        with (self.customer/"publish"/"count_reduction_candidates.csv").open(encoding="utf-8-sig", newline="") as handle:
            reductions = list(csv.DictReader(handle))
        self.assertEqual({row["period"] for row in reductions}, {"report_week", "full_window"})
        full = next(row for row in reductions if row["period"] == "full_window")
        self.assertEqual(int(full["baseline_count"]), 4)
        self.assertEqual(full["reference_end_utc"], self.start.isoformat().replace("+00:00", "Z"))
        with (self.customer/"publish"/"recommended_actions.csv").open(encoding="utf-8-sig", newline="") as handle:
            actions = list(csv.DictReader(handle))
        self.assertEqual(len(actions), sum(value["summary"]["action_candidates"] for value in result["metric_periods"]["periods"].values()))
        self.assertEqual({row["period"] for row in actions}, {"report_week", "full_window"})

    def test_count_reference_requires_exact_lookback_and_preserves_observed_bounds(self):
        from customer_statistic.analysis import _load_count_reference
        from customer_statistic.queries import build_query
        document = self.count_reference(rows=[{"device_id": "device-a", "baseline_count": 3, "valid_samples": 10, "mode_share": 1.0, "first_observed_at_utc": (self.start-timedelta(days=22)).isoformat(), "last_observed_at_utc": (self.start-timedelta(minutes=5)).isoformat()}])
        result = self.analyze([self.row(self.week)])
        reference = result["metric_periods"]["periods"]["full_window"]["devices"]["device-a"]["count_reduction_reference"]
        self.assertEqual(reference["first_observed_at_utc"], (self.start-timedelta(days=22)).isoformat().replace("+00:00", "Z"))
        self.assertEqual(reference["last_observed_at_utc"], (self.start-timedelta(minutes=5)).isoformat().replace("+00:00", "Z"))
        # Even a fully matching manifest/hash for a one-hour reference must not
        # replace the agreed23-day baseline interval for a30-day analysis.
        wrong_start = self.start-timedelta(hours=1)
        document["reference_start_utc"] = wrong_start.isoformat()
        document["query_sha256"] = hashlib.sha256(build_query("test-customer", wrong_start, self.start).encode("utf-8")).hexdigest()
        source = self.customer/document["source_manifest"]
        source_manifest = json.loads(source.read_text(encoding="utf-8"))
        source_manifest["start_utc"] = wrong_start.isoformat()
        source.write_text(json.dumps(source_manifest), encoding="utf-8")
        document["source_manifest_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
        (self.customer/"metadata"/"peripheral_count_reference.json").write_text(json.dumps(document), encoding="utf-8")
        loaded = _load_count_reference(self.customer, "test-customer", self.start, self.end, {"run_id": "test-run", "app_insights_app_id": "test-app"}, ["device-a"])
        self.assertEqual(loaded["status"], "invalid")
        self.assertEqual(loaded["devices"], {})


if __name__ == "__main__":
    unittest.main()
