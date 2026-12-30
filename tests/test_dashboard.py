from __future__ import annotations

from html.parser import HTMLParser
import json
import re
import shutil
import subprocess
import unittest

from customer_statistic.dashboard import render_dashboard, render_pm_dashboard, render_rd_dashboard


class Document(HTMLParser):
    def __init__(self, source: str):
        super().__init__()
        self.scripts: list[dict] = []
        self.tags: list[tuple[str, dict]] = []
        self.current_script = None
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.tags.append((tag, values))
        if tag == "script":
            self.current_script = {"attrs": values, "text": ""}
            self.scripts.append(self.current_script)

    def handle_data(self, data):
        if self.current_script is not None:
            self.current_script["text"] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.current_script = None


def report() -> dict:
    return {
        "customer_name": "Example customer", "export_status": "complete",
        "summary": {"report_devices": 2, "records_used": 25,
                    "peripheral_fault_episodes": 3, "possible_restarts": 1,
                    "conflicting_connection_intervals": 7, "connection_offline_episodes": 9},
        "window": {"start_utc": "2026-11-29T00:00:00Z", "report_start_utc": "2026-12-22T00:00:00Z",
                   "end_utc": "2026-12-29T00:00:00Z"},
        "data_quality": {"sampling_detected": True, "sampling_weighted_rows": 4,
                         "device_metadata_count": 0, "business_hours_metadata_present": False},
        "devices": [{"device_id": "device-1", "cohort": "established", "peripheral_fault_episodes": 3}],
    }


def ai_summary() -> dict:
    return {"available": True, "text": "Draft findings\n\nReview the retained observations before sharing.",
            "model": "claude-test-model", "generated_at_utc": "2026-12-29T08:00:00Z",
            "audience": "pm", "facts_sha256": "a" * 64}


def connection_history() -> dict:
    events = []
    for index, (device, stamp, connected) in enumerate((
            ("device-1", "2026-12-28T12:00:00.1234561Z", True),
            ("connection-only", "2026-12-28T12:00:00.1234562Z", False),
            ("connection-only", "2026-12-28T12:00:00.1234562Z", False),
            ("device-1", "2026-12-28T12:00:00.1234563Z", True),
            ("connection-only", "2026-12-28T12:00:00.1234564Z", False),
            ("device-1", "2026-12-01T00:00:00Z", False),
            ("connection-only", None, False)), 1):
        events.append({"device_id": device, "connected": connected, "logged_at_utc": stamp,
                       "lastUpdate": 0, "last_update_utc": "1970-01-01T00:00:00Z", "item_count": 9 if index == 1 else 1,
                       "operation_id": "", "source_path": "connection/run/file.jsonl", "source_line_number": index,
                       "raw_message": "Retained connection log", "sql_result_tuple_text": "UpdateDeviceConnectionState: (True, True, False)"})
    return {"available": True, "event_id": 2100, "customer_identity": "example", "export_run_id": "run-1",
            "source_manifest_sha256": "a" * 64, "start_utc": report()["window"]["start_utc"],
            "end_utc": report()["window"]["end_utc"], "retained_event_count": len(events),
            "sampling_weighted_rows": 1, "events": events}


def pm_export() -> dict:
    return {
        "available": True, "customer_identity": "example", "run_id": "run-1",
        "start_utc": "2026-11-29T00:00:00Z", "end_utc": "2026-12-29T00:00:00Z",
        "total_records": 25, "device_count": 2,
        "archive_path": "pm_raw_dynamic_data.zip", "index_path": "raw_dynamic_data/index.csv",
        "field_dictionary_path": "raw_dynamic_data/field_dictionary.csv",
        "devices": [
            {"device_id": "device-1", "relative_path": "raw_dynamic_data/devices/device-1.csv",
             "file_name": "device-1.csv", "record_count": 15, "size_bytes": 4500,
             "first_logged_at_utc": "2026-11-29T01:00:00Z", "last_logged_at_utc": "2026-12-28T01:00:00Z"},
            {"device_id": "device-2", "relative_path": "raw_dynamic_data/devices/device-2.csv",
             "file_name": "device-2.csv", "record_count": 10, "size_bytes": 3500,
             "first_logged_at_utc": "2026-11-30T01:00:00Z", "last_logged_at_utc": "2026-12-28T02:00:00Z"},
        ],
    }


def connectivity_evidence() -> dict:
    history = connection_history()
    rows = [[0, "2026-12-28T12:02:00.1234567Z", "2026-12-28T11:58:00.1234567Z", 240, True, 0, 1, 8],
            [1, "2026-12-28T12:03:00Z", "2026-12-28T12:03:00Z", 0, True, 0, 2, 0]]
    return {"available": True, "schema_version": 1, "model_version": "1.5",
            "customer_identity": "example", "export_run_id": "run-1", "source_manifest_sha256": "a" * 64,
            "start_utc": history["start_utc"], "end_utc": history["end_utc"],
            "policy": {"freshness_seconds": 300, "future_tolerance_seconds": 60, "timeline_clock": "Function logged UTC"},
            "device_ids": ["device-1", "dynamic-only"],
            "source_files": [{"path": "raw/run/dynamic.jsonl", "sha256": "b" * 64, "row_count": 2}],
            "columns": ["device_index", "logged_at_utc", "device_timestamp_utc", "age_seconds", "eligible", "source_file_index", "source_line_number", "flags"],
            "observations": rows, "summary": {"retained_dynamic_observations": 2, "eligible_dynamic_observations": 2, "excluded_dynamic_observations": 0},
            "flag_definitions": {"8": "Device clock precedes nearest prior false"}}


def static_occurrences() -> dict:
    history = connection_history()
    observations = [[0, "2026-12-28T09:00:00.1234567Z", "2026-12-28T08:59:00Z", 1, 0, 1, 0],
                    [0, "2026-12-28T09:00:00.1234567Z", "2026-12-28T08:59:00Z", 1, 0, 2, 0],
                    [0, "2026-12-28T09:01:00Z", None, 5, 0, 3, 3],
                    [1, "2026-12-28T08:59:59.9999999Z", None, 1, 0, 4, 2]]
    return {"available": True, "schema_version": 1, "model_version": "1.5.1", "customer_identity": "example",
            "parent_run_id": "run-1", "export_run_id": "static-run-1", "source_manifest_sha256": "a" * 64,
            "static_manifest_sha256": "c" * 64, "start_utc": history["start_utc"], "end_utc": history["end_utc"],
            "device_ids": ["static-only", "device-00"],
            "source_files": [{"path": "static/static-run-1/static.jsonl", "sha256": "d" * 64, "row_count": 4}],
            "columns": ["device_index", "logged_at_utc", "device_timestamp_utc", "item_count", "source_file_index", "source_line_number", "flags"],
            "observations": observations, "summary": {"retained_static_observations": 4},
            "flag_definitions": {"1": "Sampling", "2": "Missing or invalid device clock", "4": "Unverified payload"}}


def period_report() -> dict:
    source = report()
    source["devices"] = [{"device_id": "device-1", "report_samples": 3,
                          "peripheral_fault_episodes": 1, "possible_restart_candidates": 1,
                          "cpu_usage_p95": 80, "shortage_candidate_episodes": 2,
                          "cohort": "enrollment_unknown"},
                         {"device_id": "device-2", "report_samples": 0}]
    source["window"] = {"start_utc": "2026-11-29T00:00:00.024487Z",
                        "report_start_utc": "2026-12-22T00:00:00.024487Z",
                        "end_utc": "2026-12-29T00:00:00.024487Z"}
    source["peripheral_incidents"] = [{"device_id": "device-1", "category": "error", "sample_count": 9}]
    periods = {}
    for key, readings, faults, unknown, reboots, reporting in (("report_week", 3, 1, 1, 1, 1), ("full_window", 10, 4, 2, 2, 2)):
        periods[key] = {"label": key, "start_utc": source["window"]["report_start_utc" if key == "report_week" else "start_utc"],
                        "end_utc": source["window"]["end_utc"],
                        "summary": {"device_readings": readings, "peripheral_fault_episodes": faults,
                                    "peripheral_unknown_episodes": unknown, "reboot_events": reboots,
                                    "reporting_devices": reporting},
                        "devices": {"device-1": {"device_readings": readings, "peripheral_fault_episodes": faults,
                                                 "peripheral_unknown_episodes": unknown, "reboot_events": reboots},
                                    "device-2": {"device_readings": 0, "peripheral_fault_episodes": 0,
                                                 "peripheral_unknown_episodes": 0, "reboot_events": 0}}}
    source["metric_periods"] = {"schema_version": 1, "available": True, "periods": periods,
                                "limitations": [],
                                "peripheral_incidents_full_window": [{"device_id": "device-1", "category": "error", "sample_count": 12},
                                                                     {"device_id": "device-2", "category": "unknown", "sample_count": 1}]}
    return source


def cpu_period_report() -> dict:
    source = period_report()
    source["dashboard"] = {"daily_rollup": [{"date_utc": "2026-12-24", "cpu_usage_p95": 999}],
                           "device_series": {"device-1": [{"date_utc": "2026-12-24", "cpu_usage_p95": 999}]}}
    for key, usage, maximum, temperature, temperature_maximum, samples in (("report_week", 80, 90, 40, 45, 3),
                                                                         ("full_window", 25, 100, 10, 70, 10)):
        period = source["metric_periods"]["periods"][key]
        metrics = {"cpu_usage_p95": usage, "cpu_usage_max": maximum, "cpu_usage_samples": samples,
                   "cpu_temperature_p95": temperature, "cpu_temperature_max": temperature_maximum,
                   "cpu_temperature_samples": samples - 1}
        period.update(cpu_statistics_available=True)
        period["devices"]["device-1"].update(metrics)
        period["devices"]["device-2"].update(cpu_usage_p95=0, cpu_usage_max=0, cpu_usage_samples=1,
                                           cpu_temperature_p95=0, cpu_temperature_max=0, cpu_temperature_samples=1)
        period["devices"]["device-2"]["device_readings"] = 1
        period["summary"]["device_readings"] += 1
        period["summary"]["reporting_devices"] = 2
        period["summary"].update(metrics, devices_with_cpu_usage=2, devices_with_cpu_temperature=2)
        row = {"date_utc": period["start_utc"][:10], "period_start_utc": period["start_utc"],
               "period_end_utc": period["end_utc"], "coverage_known": True, **metrics}
        period["cpu_daily_rollup"] = [row]
        period["cpu_device_series"] = {"device-1": [dict(row)],
                                        "device-2": [{**row, "cpu_usage_p95": 0, "cpu_temperature_p95": 0}]}
    return source


def connection_runtime_period_report() -> dict:
    source = cpu_period_report()
    source["summary"]["connection_records_used"] = 99999
    source["connection_incidents"] = [{"device_id": "device-1", "legacy_weekly": True}]
    source["devices"][0].update(latest_uptime_seconds=99999, max_uptime_seconds=999999,
                                connection_offline_episodes=999, conflicting_connection_intervals=999)
    for key, events, intervals, conflicts, span, unknown, known, gaps, gap_minutes, maximum, samples in (
            ("report_week", 2, 1, 1, 10, 20, 100, 1, 15, 7200, 3),
            ("full_window", 9, 4, 2, 60, 40, 300, 3, 45, 10800, 10)):
        period = source["metric_periods"]["periods"][key]
        values = {"observation_start_utc": period["start_utc"], "connection_records_used": events,
                  "connection_offline_episodes": intervals, "connection_intervals_with_conflicting_telemetry": conflicts,
                  "conflicting_connection_intervals": conflicts, "estimated_offline_minutes": span,
                  "business_hours_offline_minutes": None, "unknown_connection_minutes": unknown,
                  "known_connection_minutes": known, "unobserved_gap_count": gaps, "unobserved_gap_minutes": gap_minutes,
                  "latest_uptime_seconds": 3600, "max_uptime_seconds": maximum, "runtime_samples": samples,
                  "estimated_boot_at_utc": "2026-12-28T22:00:00Z",
                  "runtime_observed_at_utc": "2026-12-28T23:05:00Z", "runtime_device_timestamp_utc": "2026-12-28T23:00:00Z"}
        period["connectivity_runtime_available"] = True
        period["devices"]["device-1"].update(values)
        empty = {field: 0 for field in values if field not in {"observation_start_utc", "estimated_boot_at_utc", "runtime_observed_at_utc", "runtime_device_timestamp_utc", "business_hours_offline_minutes"}}
        empty.update(observation_start_utc=period["start_utc"], business_hours_offline_minutes=None,
                     latest_uptime_seconds=0 if key == "full_window" else None,
                     max_uptime_seconds=0 if key == "full_window" else None,
                     runtime_samples=1 if key == "full_window" else 0,
                     runtime_observed_at_utc="2026-12-01T00:05:00Z" if key == "full_window" else None,
                     runtime_device_timestamp_utc="2026-12-01T00:00:00Z" if key == "full_window" else None,
                     estimated_boot_at_utc="2026-12-01T00:00:00Z" if key == "full_window" else None)
        period["devices"]["device-2"].update(empty)
        period["summary"].update(values, devices_with_runtime=2 if key == "full_window" else 1,
                                 runtime_samples=samples + (1 if key == "full_window" else 0),
                                 observation_device_minutes=known + unknown)
        period["connection_incidents"] = [{"device_id": "device-1", "interval_start_utc": period["start_utc"],
                                             "interval_end_utc": period["end_utc"], "seeded_from_before_period": index == 0}
                                            for index in range(intervals)]
    return source


def count_action_period_report() -> dict:
    source = connection_runtime_period_report()
    source["action_candidates"] = [{"device_id": "device-1", "issue": "Old weekly only action"}]
    for key, baseline, count, reference_start, reference_end in (
            ("report_week", 3, 1, source["window"]["start_utc"], source["window"]["report_start_utc"]),
            ("full_window", 4, 2, "2026-11-06T00:00:00.024487Z", source["window"]["start_utc"])):
        period = source["metric_periods"]["periods"][key]
        reference = {"start_utc": reference_start, "end_utc": reference_end, "status": "reference_available",
                     "source": "Earlier retained reference supplement" if key == "full_window" else "Earlier retained export",
                     "method": "observed_count_mode", "provenance": {"manifest_path": "reference/manifest.json"}, "warnings": []}
        candidates = [{"device_id": "device-1", "period": key, "baseline_count": baseline, "observed_count": 1,
                       "first_observed_utc": "2026-12-24T00:00:00Z", "last_observed_utc": "2026-12-24T00:20:00Z",
                       "observed_span_minutes": 20, "sample_count": 5, "recovery_observed": False}
                      for _ in range(count)]
        period.update(count_reduction_actions_available=True, count_reduction_reference=reference,
                      shortage_candidates=candidates,
                      action_candidates=[{"device_id": "device-1", "period": key,
                                          "issue": "Full selected recommendation" if key == "full_window" else "Week selected recommendation",
                                          "evidence": "Selected-period retained evidence", "suggested_action": "Verify local conditions"}])
        period["devices"]["device-1"].update(shortage_candidate_episodes=count, shortage_candidates=candidates,
                                            peripheral_baseline_count=baseline, cpu_threshold_candidate_episodes=count,
                                            count_reduction_reference={**reference, "available": True, "sample_count": 10, "mode_share": .8},
                                            latest_peripheral_count=1, latest_peripheral_observed_utc="2026-12-28T12:00:00Z",
                                            latest_peripheral_ids=["device-local-port"], latest_peripheral_observation_status="latest_record_valid",
                                            latest_peripheral_in_selected_period=True)
        second_available = key == "full_window"
        period["devices"]["device-2"].update(shortage_candidate_episodes=0 if second_available else None,
                                            shortage_candidates=[], peripheral_baseline_count=0 if second_available else None,
                                            cpu_threshold_candidate_episodes=0,
                                            count_reduction_reference={**reference, "available": second_available,
                                                                       "status": "reference_available" if second_available else "no_reference_observations",
                                                                       "sample_count": 2 if second_available else 0, "mode_share": 1 if second_available else None},
                                            latest_peripheral_count=0 if second_available else None,
                                            latest_peripheral_observed_utc="2026-12-01T00:00:00Z" if second_available else None,
                                            latest_peripheral_ids=[], latest_peripheral_observation_status="latest_record_valid" if second_available else "no_valid_observation",
                                            latest_peripheral_in_selected_period=second_available)
        period["summary"].update(shortage_candidate_episodes=count if second_available else None,
                                 known_shortage_candidate_episodes=count, devices_with_count_reference=2 if second_available else 1,
                                 devices_without_count_reference=0 if second_available else 1, action_candidates=1,
                                 cpu_threshold_candidate_episodes=count)
    return source


def embedded(document: str) -> dict:
    parsed = Document(document)
    return json.loads(next(s["text"] for s in parsed.scripts if s["attrs"].get("id") == "report-data"))


class DashboardTests(unittest.TestCase):
    def test_v151_static_occurrences_are_bound_allowlisted_and_state_neutral_in_every_view(self):
        source = {**report(), "customer_identity": "example", "connection_history": connection_history(),
                  "connectivity_evidence": connectivity_evidence(), "static_occurrences": static_occurrences()}
        source["static_occurrences"]["source_files"][0]["custom_dimensions"] = {"secret": "DO-NOT-EMBED-STATIC-OCCURRENCES"}
        source["static_occurrences"]["private_settings"] = "DO-NOT-EMBED-STATIC-OCCURRENCES"
        for render in (lambda: render_dashboard(source), lambda: render_pm_dashboard(source, pm_export()), lambda: render_rd_dashboard(source, pm_export())):
            document = render()
            projected = embedded(document)["static_occurrences"]
            self.assertTrue(projected["available"])
            self.assertEqual(len(projected["observations"]), 4)
            self.assertNotIn("DO-NOT-EMBED-STATIC-OCCURRENCES", document)
            self.assertIn('Dashboard version V1.5.1', document)
            self.assertEqual(projected["device_ids"][0], "static-only")
            self.assertEqual(projected["columns"][3], "item_count")
        for field, value in (("customer_identity", "foreign"), ("parent_run_id", "foreign-run"),
                             ("source_manifest_sha256", "f" * 64), ("static_manifest_sha256", "invalid"),
                             ("end_utc", "2026-12-30T00:00:00Z"), ("columns", [])):
            with self.subTest(field=field):
                changed = {**source["static_occurrences"], field: value}
                self.assertFalse(embedded(render_dashboard({**source, "static_occurrences": changed}))["static_occurrences"]["available"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for complete occurrence grouping and source navigation")
    def test_occurrence_tracks_keep_stale_rows_exact_duplicates_submillisecond_order_and_source_rows(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        evidence = connectivity_evidence()
        evidence["device_ids"] = ["device-1"]
        evidence["source_files"][0]["row_count"] = 6
        evidence["observations"] = [[0, stamp, "2026-12-28T08:50:00Z", 600, False, 0, line, 2]
                                    for line, stamp in enumerate(("2026-12-28T09:00:00.1234561Z", "2026-12-28T09:00:00.1234562Z",
                                                                 "2026-12-28T09:00:00.1234562Z", "2026-12-28T09:00:00.1234563Z",
                                                                 "2026-12-28T09:00:00.1234564Z", None), 1)]
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),c={R:{connectivity_evidence:input.dynamic,static_occurrences:input.static},D:[],W:{},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null};vm.createContext(c);vm.runInContext(input.script,c);const range={start_utc:'2026-12-28T09:00:00.1234562Z',end_utc:'2026-12-28T09:00:00.1234564Z'},groups=c.connectionHistoryOccurrenceGroups('dynamic','device-1',range),full=c.connectionHistoryOccurrenceGroups('dynamic','device-1',{start_utc:'2026-12-28T00:00:00Z',end_utc:'2026-12-29T00:00:00Z'}),stat=c.connectionHistoryOccurrenceGroups('static','static-only',{start_utc:'2026-12-28T00:00:00Z',end_utc:'2026-12-29T00:00:00Z'}),neutral=c.connectionHistoryTimelineModel([],{start_utc:'2026-12-28T00:00:00Z',end_utc:'2026-12-29T00:00:00Z',dynamic_device_ids:['static-only']});console.log(JSON.stringify({groups,full,stat,record:c.connectionHistoryOccurrenceRecord('dynamic',0),staticRecord:c.connectionHistoryOccurrenceRecord('static',2),nearest:c.connectionHistoryOccurrenceNearest(groups.groups,'2026-12-28T09:00:00.12345629Z'),neutral}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "dynamic": evidence, "static": static_occurrences()}), capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["groups"]["retained_count"], 3)
        self.assertEqual([group["indices"] for group in actual["groups"]["groups"]], [[1, 2], [3]])
        self.assertEqual(actual["full"]["retained_count"], 5)
        self.assertEqual(actual["full"]["missing_time_count"], 1)
        self.assertEqual(len(actual["full"]["groups"]), 4)
        self.assertEqual(actual["nearest"], 1)
        self.assertEqual(actual["stat"]["retained_count"], 3)
        self.assertEqual(len(actual["stat"]["groups"]), 2)
        self.assertIn("excluded", actual["record"]["state_effect"])
        self.assertEqual(actual["record"]["source_line_number"], 1)
        self.assertEqual(actual["staticRecord"]["item_count"], 5)
        self.assertIn("Never", actual["staticRecord"]["state_effect"])
        self.assertEqual(actual["neutral"]["possible_periods"], 0)
        self.assertIsNone(actual["neutral"]["lanes"][0]["seed"])
        self.assertEqual(actual["neutral"]["lanes"][0]["segments"][0]["kind"], "unknown")

    def test_v15_compact_connectivity_evidence_is_bound_allowlisted_and_script_safe(self):
        source = {**report(), "customer_identity": "example", "connection_history": connection_history()}
        evidence = connectivity_evidence()
        attack = '</script><img src=x onerror="alert(1)">'
        evidence["source_files"][0].update(path=attack, custom_dimensions={"secret": "DO-NOT-EMBED-DYNAMIC-BAG"})
        evidence["APP_SECRET"] = "DO-NOT-EMBED-DYNAMIC-SECRET"
        source["connectivity_evidence"] = evidence
        for render in (lambda: render_dashboard(source), lambda: render_pm_dashboard(source, pm_export()), lambda: render_rd_dashboard(source, pm_export())):
            document = render()
            projected = embedded(document)["connectivity_evidence"]
            self.assertTrue(projected["available"])
            self.assertEqual(len(projected["observations"]), 2)
            self.assertEqual(projected["source_files"][0]["path"], attack)
            self.assertNotIn("DO-NOT-EMBED-DYNAMIC", document)
            self.assertFalse(any(tag == "img" for tag, _ in Document(document).tags))
            self.assertIn('Dashboard version V1.5', document)
            legacy = next(attrs for tag, attrs in Document(document).tags if attrs.get("id") == "saved-v1-4-connectivity")
            self.assertNotIn("open", legacy)
        for field, value in (("customer_identity", "foreign"), ("export_run_id", "foreign-run"),
                             ("source_manifest_sha256", "f" * 64), ("start_utc", "2026-11-28T00:00:00Z"),
                             ("columns", evidence["columns"] + ["private_payload"])):
            with self.subTest(field=field):
                self.assertFalse(embedded(render_dashboard({**source, "connectivity_evidence": {**evidence, field: value}}))["connectivity_evidence"]["available"])
        configurable = {**evidence, "policy": {**evidence["policy"], "freshness_seconds": 600, "future_tolerance_seconds": 30}}
        self.assertTrue(embedded(render_dashboard({**source, "connectivity_evidence": configurable}))["connectivity_evidence"]["available"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for V1.5 merged connectivity state validation")
    def test_v15_fresh_dynamic_closes_periods_without_sql_or_silence_overrides(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        raw = [{"device_id": "a", "logged_at_utc": f"2026-12-22T{stamp}Z", "connected": state,
                "sql_result_tuple_text": "(True, True, False)", "source_line_number": index + 1}
               for index, (stamp, state) in enumerate((("01:00:00", False), ("01:02:00", False), ("01:10:00", True),
                                                        ("01:20:00", False), ("01:30:00", False), ("01:40:00", False)))]
        dynamic = []
        for logged, device, eligible, trusted, flags in (
                ("01:03:00", "00:59:00", True, True, 8), ("01:21:00", "01:00:00", False, True, 2),
                ("01:22:00", "01:22:00", True, True, 32), ("01:23:00", None, True, True, 0),
                ("01:24:00", "01:25:01", True, True, 0), ("01:25:00", "01:26:00", True, True, 0),
                ("01:35:00", "01:30:00", True, True, 0), ("01:45:00.0000001", "01:40:00", True, True, 0),
                ("01:46:00", "01:46:00", True, True, 128), ("01:47:00", "01:47:00", True, False, 0)):
            dynamic.append({"device_id": "a", "logged_at_utc": f"2026-12-22T{logged}Z",
                            "device_timestamp_utc": f"2026-12-22T{device}Z" if device else None,
                            "eligible": eligible, "trusted": trusted, "flags": flags})
        dynamic.append({"device_id": "dynamic-only", "logged_at_utc": "2026-12-22T00:50:00Z",
                        "device_timestamp_utc": "2026-12-22T00:49:00Z", "eligible": True, "trusted": True, "flags": 0})
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),c={R:{},D:[],W:{},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null};vm.createContext(c);vm.runInContext(input.script,c);const options={start_utc:'2026-12-22T01:00:00Z',end_utc:'2026-12-22T02:00:00Z',dynamic_rows:input.dynamic,dynamic_device_ids:['unknown']},model=c.connectionHistoryTimelineModel(input.raw,options),filtered=c.connectionHistoryTimelineModel(input.raw,{...options,state:'false'}),tie=c.connectionHistoryTimelineModel([{device_id:'tie',connected:false,logged_at_utc:'2026-12-22T00:50:00Z'},{device_id:'tie',connected:false,logged_at_utc:'2026-12-22T01:00:00Z'},{device_id:'tie',connected:true,logged_at_utc:'2026-12-22T01:10:00Z'}],{start_utc:'2026-12-22T00:45:00Z',end_utc:'2026-12-22T02:00:00Z',dynamic_rows:[{device_id:'tie',logged_at_utc:'2026-12-22T01:00:00Z',device_timestamp_utc:'2026-12-22T01:00:00Z',eligible:true,trusted:true,flags:64}]});console.log(JSON.stringify({model,filtered,tie}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "raw": raw, "dynamic": dynamic}), capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        a = next(lane for lane in actual["model"]["lanes"] if lane["device_id"] == "a")
        periods = [span for span in a["segments"] if span["state"] is False]
        self.assertEqual(len(periods), 4)
        self.assertEqual([span["end_utc"] for span in periods], ["2026-12-22T01:03:00Z", "2026-12-22T01:25:00Z", "2026-12-22T01:35:00Z", "2026-12-22T02:00:00Z"])
        self.assertEqual(periods[0]["original_start_utc"], "2026-12-22T01:00:00Z")
        self.assertEqual(periods[0]["close_by"], "fresh_dynamic")
        self.assertTrue(periods[0]["dynamic_ordering_caveat"])
        self.assertEqual(a["fresh_dynamic_observations"], 3)
        self.assertAlmostEqual(a["possible_period_minutes"], 33)
        self.assertTrue(periods[-1]["open_ended"])
        self.assertEqual(actual["model"]["lanes"], actual["filtered"]["lanes"])
        self.assertEqual(next(lane for lane in actual["model"]["lanes"] if lane["device_id"] == "dynamic-only")["possible_periods"], 0)
        self.assertEqual(next(lane for lane in actual["model"]["lanes"] if lane["device_id"] == "unknown")["segments"][0]["kind"], "unknown")
        tie = actual["tie"]["lanes"][0]
        self.assertEqual(tie["possible_periods"], 1)
        tie_period = next(span for span in tie["segments"] if span["state"] is False)
        self.assertEqual(tie_period["end_utc"], "2026-12-22T01:00:00Z")
        self.assertEqual(tie_period["close_by"], "ambiguous_positive_false_tie")
        self.assertEqual(next(span for span in tie["segments"] if span["start_utc"] == "2026-12-22T01:00:00Z")["kind"], "ambiguous")

    def test_connection_history_is_allowlisted_bound_and_script_safe_in_every_view(self):
        source = report()
        source["customer_identity"] = "example"
        history = connection_history()
        attack = '</script><img src=x onerror="alert(1)">\u2028&'
        history["events"][0].update(raw_message=attack, sql_result_tuple_text=attack,
                                     custom_dimensions={"secret": "DO-NOT-EMBED-CONNECTION-DIMENSIONS"})
        history["SQL_PASSWORD"] = "DO-NOT-EMBED-CONNECTION-SECRET"
        source["connection_history"] = history
        for render in (lambda: render_dashboard(source), lambda: render_pm_dashboard(source, pm_export()), lambda: render_rd_dashboard(source, pm_export())):
            rendered = render()
            parsed = Document(rendered)
            data = embedded(rendered)["connection_history"]
            self.assertTrue(data["available"])
            self.assertEqual(len(data["events"]), 7)
            self.assertEqual(data["events"][0]["lastUpdate"], 0)
            self.assertEqual(data["events"][0]["raw_message"], attack)
            self.assertEqual(data["events"][0]["sql_result_tuple_text"], attack)
            self.assertNotIn("DO-NOT-EMBED-CONNECTION", rendered)
            self.assertFalse(any(tag == "img" for tag, _ in parsed.tags))
            self.assertEqual(len(parsed.scripts), 2)
            self.assertEqual(sum(attrs.get("id") == "connection-history-ledger" for _, attrs in parsed.tags), 1)
        for field, value in (("customer_identity", "another-customer"), ("end_utc", "2027-01-01T00:00:00Z"),
                             ("retained_event_count", 6), ("event_id", 11005)):
            with self.subTest(field=field):
                changed = {**history, field: value}
                self.assertFalse(embedded(render_dashboard({**source, "connection_history": changed}))["connection_history"]["available"])

    def test_raw_only_workspaces_keep_only_independent_connection_navigation_and_copied_downloads(self):
        source = {**report(), "customer_identity": "example", "pm_context_available": False,
                  "connection_history": connection_history(), "pm_available_evidence": ["device_connection_events.csv", "device_connection_events_quality.json"]}
        for render in (render_pm_dashboard, render_rd_dashboard):
            document = render(source, pm_export())
            parsed = Document(document)
            routes = {attrs["data-page"] for tag, attrs in parsed.tags if tag == "button" and "data-page" in attrs}
            self.assertEqual(routes, {"pmraw", "connectivity"})
            self.assertIn('#page-connectivity>:not(#connection-history-ledger){display:none!important}', document)
            data = embedded(document)
            self.assertTrue(data["connection_history"]["available"])
            self.assertEqual(data["pm_available_evidence"], ["device_connection_events.csv", "device_connection_events_quality.json"])
        source.pop("connection_history")
        self.assertNotIn("connectivity", {attrs["data-page"] for tag, attrs in Document(render_pm_dashboard(source, pm_export())).tags if tag == "button" and "data-page" in attrs})

    @unittest.skipUnless(shutil.which("node"), "Node is required for precise connection-log filtering validation")
    def test_connection_history_keeps_repeats_fraction_order_boundaries_and_connection_only_devices(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R={connection_history:input.history},before=JSON.stringify(R),c={R,D:[{device_id:'device-1',device_name:'Ely terminal',group_name:'MAIN / Ely S0836'}],W:{report_start_utc:'2026-12-28T12:00:00.1234562Z',end_utc:'2026-12-28T12:00:00.1234564Z'},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null,metricPeriodExactDate:value=>value};
vm.createContext(c);vm.runInContext(input.script,c);const lines=filters=>c.connectionHistoryRows(filters).map(row=>row.source_line_number),list=c.connectionHistoryRows(),pages=Array.from({length:203},(_,index)=>index);
console.log(JSON.stringify({full:lines({}),oldest:lines({order:'oldest'}),selected:lines({scope:'selected_period'}),only:lines({device:'connection-only'}),falseRows:lines({state:'false'}),search:lines({query:'Ely S0836'}),onlySearch:lines({query:'connection-only'}),rawZero:c.connectionHistoryRaw(0),rawNull:c.connectionHistoryRaw(null),exact:c.connectionHistoryTime(list[1].logged_at_utc),page:c.connectionHistoryPage(pages,1),last:c.connectionHistoryPage(pages,99),unchanged:before===JSON.stringify(R)}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "history": connection_history()}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["full"], [5, 4, 2, 3, 1, 6, 7])
        self.assertEqual(actual["oldest"], [6, 1, 2, 3, 4, 5, 7])
        self.assertEqual(actual["selected"], [4, 2, 3])
        self.assertEqual(actual["only"], [5, 2, 3, 7])
        self.assertEqual(actual["falseRows"], [5, 2, 3, 6, 7])
        self.assertEqual(actual["search"], [4, 1, 6])
        self.assertEqual(actual["onlySearch"], [5, 2, 3, 7])
        self.assertEqual(actual["rawZero"], "0")
        self.assertEqual(actual["rawNull"], "Unavailable")
        self.assertEqual(actual["exact"], "2026-12-28T12:00:00.1234563Z")
        self.assertEqual(actual["page"]["rows"], list(range(100, 200)))
        self.assertEqual(actual["last"]["rows"], [200, 201, 202])
        self.assertEqual(actual["last"]["start"], 201)
        self.assertEqual(actual["last"]["end"], 203)
        self.assertTrue(actual["unchanged"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for connection-ledger DOM validation")
    def test_connection_ledger_initializes_once_and_handles_raw_only_and_unavailable_context(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
class Element {constructor(text=''){this.text=String(text);this.children=[];this.events={};this.value='';this.style={};this.attrs={}}setAttribute(name,value){this.attrs[name]=String(value)}append(...children){this.children.push(...children)}replaceChildren(){this.text='';this.children=[]}addEventListener(name,handler){(this.events[name]||=[]).push(handler)}get textContent(){return this.text+this.children.map(node=>node.textContent||'').join('')}set textContent(value){this.text=String(value);this.children=[]}}
const output=[];for(const available of [true,false]){const nodes=new Map(),get=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id)},R={connection_history:available?input.history:{available:false},pm_context_available:false,pm_available_evidence:['device_connection_events.csv','device_connection_events_quality.json']};get('connection-history-device').append(new Element('All retained event devices'));
const c={R,D:[],W:{report_start_utc:null,end_utc:input.history.end_utc},document:{createElementNS:()=>new Element()},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null,metricPeriodExactDate:value=>value,metricPeriodRange:()=>'',num:value=>typeof value==='number'&&Number.isFinite(value),nf:String,$:get,el:(_,cls,text)=>new Element(text??''),append:(node,...children)=>{node.append(...children);return node},clear:node=>{node.replaceChildren();return node},badge:value=>new Element(value),empty:(node,value)=>{node.replaceChildren();node.append(new Element(value));return node},table:(headers,rows)=>({headers,rows,textContent:'table'}),deviceIdentityHeaders:()=>['DeviceID','Device name','Model','Group','Registered date'],deviceIdentityCells:(row,options)=>[options?.idNode||row.device_id,'','','','']};vm.createContext(c);vm.runInContext(input.script,c);c.renderConnectionHistory();c.renderConnectionHistory();if(available){get('connection-history-state').value='false';get('connection-history-state').events.change[0]()}output.push({available,count:get('connection-history-count').textContent,scope:get('connection-history-scope').value,disabled:get('connection-history-selected-option').disabled,options:get('connection-history-device').children.map(node=>node.value).filter(Boolean),handlers:get('connection-history-search').events.input?.length||0,tableCount:get('connection-history-table').children.length,zero:available?get('connection-history-table').children[0].rows[0][7]:null,downloads:get('connection-history-downloads').children.map(node=>node.href),unavailable:get('connection-history-table').textContent,timeline:get('connection-history-timeline').textContent,previousDisabled:get('connection-history-prev').disabled,nextDisabled:get('connection-history-next').disabled})}console.log(JSON.stringify(output));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "history": connection_history()}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        available, missing = json.loads(completed.stdout)
        self.assertEqual(available["scope"], "full_window")
        self.assertEqual(available["count"], "5 matching / 7 retained rows")
        self.assertTrue(available["disabled"])
        self.assertEqual(available["options"], ["connection-only", "device-1"])
        self.assertEqual(available["handlers"], 1)
        self.assertEqual(available["tableCount"], 1)
        self.assertEqual(available["zero"], "0")
        self.assertEqual(available["downloads"], ["device_connection_events.csv", "device_connection_events_quality.json"])
        self.assertIn("Static occurrence history unavailable", available["timeline"])
        self.assertIn("Dynamic occurrence history unavailable", available["timeline"])
        self.assertEqual(missing["count"], "Ledger unavailable")
        self.assertIn("Missing history is not interpreted as no connection events", missing["unavailable"])
        self.assertTrue(missing["previousDisabled"])
        self.assertTrue(missing["nextDisabled"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for connection timeline evidence reconstruction")
    def test_connection_timeline_keeps_sql_diagnostics_without_overriding_periods_and_retains_ties(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        history = connection_history()
        base = history["events"][0]
        events = []
        for device, stamp, state, sql in (
            ("a", "2026-12-21T23:00:00.1234567Z", True, None),
            ("a", "2026-12-22T01:00:00.1234567Z", False, "(True, True, False)"),
            ("a", "2026-12-22T02:00:00.1234567Z", False, "(True, True, False)"),
            ("a", "2026-12-22T03:00:00.1234567Z", False, "(True, False, True)"),
            ("a", "2026-12-22T04:00:00.1234567Z", True, "(True, False, False)"),
            ("a", "2026-12-22T05:00:00.1234567Z", True, "(True, True, True)"),
            ("a", "2026-12-22T06:00:00.1234567Z", True, None),
            ("a", "2026-12-22T06:00:00.1234567Z", False, None),
            ("a", "2026-12-22T07:00:00.1234567Z", False, "(True, True, False)"),
            ("a", "2026-12-22T08:00:00.1234567Z", False, "(False, False, True)"),
            ("b", "2026-12-22T02:00:00Z", True, None),
            ("b", "2026-12-22T04:00:00Z", True, None),
            ("c", None, False, None),
            ("d", "2026-12-22T01:00:00.1000001Z", False, None),
            ("d", "2026-12-22T01:00:00.1000002Z", True, None),
        ):
            events.append({**base, "device_id": device, "logged_at_utc": stamp, "connected": state,
                           "sql_result_tuple_text": sql, "source_line_number": len(events) + 1})
        history["events"] = events
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),c={R:{connection_history:input.history},D:[],W:{},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null};vm.createContext(c);vm.runInContext(input.script,c);
const options={start_utc:'2026-12-22T00:00:00.1234567Z',end_utc:'2026-12-23T00:00:00.1234567Z',conflicts:[{device_id:'a',start_utc:'2026-12-22T02:30:00Z',end_utc:'2026-12-22T03:30:00Z',conflicting_dynamic_telemetry:true,dynamic_samples_during_interval:30}]},full=c.connectionHistoryTimelineModel(input.history.events,options),filtered=c.connectionHistoryTimelineModel(input.history.events,{...options,state:'false'}),zoom=c.connectionHistoryTimelineModel(input.history.events,{start_utc:'2026-12-22T01:15:00Z',end_utc:'2026-12-22T01:45:00Z'});console.log(JSON.stringify({full,filtered,zoom,empty:c.connectionHistoryTimelineModel([],{start_utc:null,end_utc:null})}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "history": history}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        full, filtered = actual["full"], actual["filtered"]
        self.assertEqual(full["retained_events"], 13)
        self.assertEqual(full["missing_time_rows"], 1)
        self.assertEqual(full["ambiguous_observations"], 1)
        self.assertEqual(full["lanes"], filtered["lanes"])
        lanes = {lane["device_id"]: lane for lane in full["lanes"]}
        a = lanes["a"]
        self.assertEqual((a["retained_events"], len(a["markers"])), (9, 8))
        self.assertEqual(a["seed"]["logged_at_utc"], "2026-12-21T23:00:00.1234567Z")
        first = a["segments"][0]
        self.assertTrue(first["left_censored"])
        self.assertTrue(first["state"])
        period = next(span for span in a["segments"] if span["start_utc"] == "2026-12-22T01:00:00.1234567Z")
        self.assertFalse(period["state"])
        self.assertEqual(period["kind"], "possible_disconnection")
        self.assertEqual(period["end_utc"], "2026-12-22T04:00:00.1234567Z")
        self.assertIn("sql_previous_state_mismatch", period["flags"])
        self.assertEqual(period["observation_count"], 3)
        self.assertIn("saved_v1_4_conflict_overlap", period["flags"])
        self.assertEqual(len({row["start_utc"] for row in period["conflicts"]}), 1)
        ambiguous = next(span for span in a["segments"] if span["start_utc"] == "2026-12-22T06:00:00.1234567Z")
        self.assertIsNone(ambiguous["state"])
        self.assertEqual(ambiguous["kind"], "ambiguous")
        failed = a["segments"][-1]
        self.assertFalse(failed["state"])
        self.assertIn("sql_update_failed", failed["flags"])
        self.assertTrue(failed["open_ended"])
        self.assertEqual(lanes["b"]["segments"][0]["kind"], "unknown")
        self.assertEqual(lanes["c"]["segments"][0]["kind"], "unknown")
        self.assertFalse(any(group["ambiguous"] for group in lanes["d"]["markers"]))
        zoom_a = next(lane for lane in actual["zoom"]["lanes"] if lane["device_id"] == "a")
        self.assertEqual(zoom_a["retained_events"], 0)
        self.assertEqual(zoom_a["segments"][0]["kind"], "possible_disconnection")
        self.assertTrue(zoom_a["segments"][0]["right_clipped"])
        self.assertFalse(zoom_a["segments"][0]["open_ended"])
        self.assertEqual(zoom_a["segments"][0]["next_group"]["logged_at_utc"], "2026-12-22T04:00:00.1234567Z")
        self.assertFalse(actual["empty"]["range"]["valid"])
        self.assertEqual(actual["empty"]["lanes"], [])

    @unittest.skipUnless(shutil.which("node"), "Node is required for symmetric connection contradictions and precise zoom")
    def test_connection_timeline_symmetric_contradictions_and_zoom_keep_exact_bounds(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        history = connection_history()
        history.update(start_utc="2026-11-29T03:58:34.024487Z", end_utc="2026-12-29T03:58:34.024487Z")
        history["events"] = [
            {**history["events"][0], "device_id": "x", "logged_at_utc": "2026-12-22T00:00:00Z", "connected": True, "sql_result_tuple_text": None},
            {**history["events"][0], "device_id": "x", "logged_at_utc": "2026-12-22T01:00:00Z", "connected": True, "sql_result_tuple_text": "(True, False, False)"},
        ]
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),c={R:{connection_history:input.history},D:[],W:{},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null};vm.createContext(c);vm.runInContext(input.script,c);const base=c.connectionHistoryTimelineRange(),window=c.connectionHistoryTimelineWindow(base,'24h',0),previous=c.connectionHistoryTimelineWindow(base,'24h',1),earliest=c.connectionHistoryTimelineWindow(base,'7d',999),model=c.connectionHistoryTimelineModel(input.history.events,{start_utc:'2026-12-22T00:00:00Z',end_utc:'2026-12-22T02:00:00Z'}),page=c.connectionHistoryTimelinePage(Array.from({length:19},(_,index)=>index),1);console.log(JSON.stringify({base,window,previous,earliest,model,page}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "history": history}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["window"]["end_utc"], history["end_utc"])
        self.assertEqual(actual["window"]["start_utc"], "2026-12-28T03:58:34.024487Z")
        self.assertEqual(actual["previous"]["end_utc"], actual["window"]["start_utc"])
        self.assertEqual(actual["earliest"]["start_utc"], history["start_utc"])
        self.assertEqual(actual["earliest"]["offset"], actual["earliest"]["max_offset"])
        self.assertEqual(actual["model"]["lanes"][0]["segments"][0]["kind"], "observed_connectivity")
        self.assertTrue(actual["model"]["lanes"][0]["segments"][0]["state"])
        self.assertIn("sql_previous_state_mismatch", actual["model"]["lanes"][0]["segments"][0]["flags"])
        self.assertEqual(actual["page"]["rows"], list(range(8, 16)))
        self.assertEqual(actual["page"]["pageCount"], 3)

    @unittest.skipUnless(shutil.which("node"), "Node is required for UTC review schedule boundaries")
    def test_review_schedule_validates_utc_weekdays_clips_edges_and_preserves_precise_overlap(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),c={R:{connection_history:input.history},D:[],W:{},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null};vm.createContext(c);vm.runInContext(input.script,c);
const schedule={start:'09:00',end:'18:00',weekdays:[1,2,3,4,5]},before=JSON.stringify(schedule),range={start_utc:'2026-12-25T08:00:00Z',end_utc:'2026-12-28T10:15:00.1234567Z'},windows=c.connectionHistoryReviewWindows(range,schedule),testTimes=['2026-12-25T08:59:59.9999999Z','2026-12-25T09:00:00Z','2026-12-25T17:59:59.9999999Z','2026-12-25T18:00:00Z','2026-12-26T12:00:00Z','2026-12-27T12:00:00Z','2026-12-28T10:15:00.1234566Z','2026-12-28T10:15:00.1234567Z'],invalid=[{start:'25:00',end:'18:00',weekdays:[1]},{start:'09:60',end:'18:00',weekdays:[1]},{start:'18:00',end:'09:00',weekdays:[1]},{start:'09:00',end:'09:00',weekdays:[1]},{start:'09:00',end:'18:00',weekdays:[]},{start:'09:00',end:'18:00',weekdays:[7]}].map(value=>c.connectionHistoryReviewScheduleValidate(value)),fine=c.connectionHistoryReviewWindows({start_utc:'2026-12-22T00:00:00Z',end_utc:'2026-12-23T00:00:00Z'},schedule),clipped=c.connectionHistoryReviewWindows({start_utc:'2026-12-28T09:30:00.1234567Z',end_utc:'2026-12-28T10:00:00.2345678Z'},schedule);let rejected=false;try{c.connectionHistoryReviewWindows(range,{...schedule,weekdays:[]})}catch(error){rejected=true}
console.log(JSON.stringify({windows,clipped,membership:testTimes.map(value=>c.connectionHistoryReviewContains(value,windows)),invalid,rejected,unchanged:before===JSON.stringify(schedule),weekend:c.connectionHistoryReviewWindows({start_utc:'2026-12-26T00:00:00Z',end_utc:'2026-12-28T00:00:00Z'},schedule),overlap:c.connectionHistoryReviewOverlap('2026-12-25T17:30:00Z','2026-12-28T09:30:00Z',windows),candidate:c.connectionHistoryReviewOverlap('2026-12-22T09:48:17.4676319Z','2026-12-22T09:48:44.69688Z',fine),uncertain:c.connectionHistoryReviewOverlap('2026-12-22T04:22:39.2693007Z','2026-12-22T09:48:17.4676319Z',fine)}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "history": connection_history()}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual([row["date_utc"] for row in actual["windows"]], ["2026-12-25", "2026-12-28"])
        self.assertEqual(actual["windows"][-1]["end_utc"], "2026-12-28T10:15:00.1234567Z")
        self.assertEqual(actual["clipped"][0]["start_utc"], "2026-12-28T09:30:00.1234567Z")
        self.assertEqual(actual["clipped"][0]["end_utc"], "2026-12-28T10:00:00.2345678Z")
        self.assertEqual(actual["membership"], [False, True, True, False, False, False, True, False])
        self.assertTrue(all(not result["valid"] and result["error"] for result in actual["invalid"]))
        self.assertTrue(actual["rejected"])
        self.assertTrue(actual["unchanged"])
        self.assertEqual(actual["weekend"], [])
        self.assertEqual(actual["overlap"], 60)
        self.assertAlmostEqual(actual["candidate"], 0.4538208016666667, places=11)
        self.assertAlmostEqual(actual["uncertain"], 48.29112719833333, places=10)

    @unittest.skipUnless(shutil.which("node"), "Node is required for raw connection timeline DOM validation")
    def test_connection_timeline_uses_all_states_pages_and_safe_dom_with_independent_device_paging(self):
        from customer_statistic.dashboard import _CONNECTION_HISTORY_SCRIPT

        history = connection_history()
        history.update(start_utc="2026-12-27T12:00:00.1234567Z", end_utc="2026-12-29T12:00:00.1234567Z")
        history["events"] = [{**history["events"][0], "device_id": f"device-{index % 10:02d}", "connected": index % 2 == 0,
                              "logged_at_utc": ("2026-12-28T08:00:00.1234567Z" if index == 0 else f"2026-12-28T09:{index // 60:02d}:{index % 60:02d}.1234567Z"),
                              "source_line_number": index + 1, "item_count": 200} for index in range(203)]
        history["retained_event_count"] = 203
        evidence = connectivity_evidence()
        evidence["device_ids"] = ["device-00"]
        evidence["observations"] = [[0, "2026-12-28T07:59:00Z", "2026-12-28T07:58:00Z", 60, True, 0, 1, 0]]
        evidence["summary"] = {"retained_dynamic_observations": 1, "eligible_dynamic_observations": 1, "excluded_dynamic_observations": 0}
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
class Element {constructor(tag='div',text=''){this.tag=tag;this.text=String(text);this.children=[];this.events={};this.value='';this.style={};this.attrs={}}setAttribute(key,value){this.attrs[key]=String(value)}append(...children){this.children.push(...children)}replaceChildren(){this.children=[];this.text=''}addEventListener(key,handler){(this.events[key]||=[]).push(handler)}set innerHTML(value){throw Error('Unsafe innerHTML')}get textContent(){return this.text+this.children.map(node=>node.textContent||'').join('')}set textContent(value){this.text=String(value);this.children=[]}}
const nodes=new Map(),get=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id)},walk=node=>[node,...node.children.flatMap(child=>typeof child==='object'&&child.children?walk(child):[])],c={R:{connection_history:input.history,connectivity_evidence:input.evidence,static_occurrences:input.static},D:[],W:{report_start_utc:'2026-12-28T00:00:00Z',end_utc:'2026-12-29T00:00:00Z'},document:{createElementNS:(_,tag)=>new Element(tag)},metricTimestamp:value=>typeof value==='string'&&Number.isFinite(Date.parse(value))?Date.parse(value):null,metricPeriodExactDate:value=>value,metricPeriodRange:()=>'',num:value=>typeof value==='number'&&Number.isFinite(value),nf:String,$:get,el:(tag,cls,text)=>new Element(tag,text??''),append:(node,...children)=>{node.append(...children);return node},clear:node=>{node.replaceChildren();return node},badge:value=>new Element('b',value),empty:(node,value)=>{node.replaceChildren();node.append(new Element('p',value));return node},table:(headers,rows)=>({headers,rows,textContent:'table'}),deviceIdentityHeaders:()=>['DeviceID','Device name','Model','Group','Registered date'],deviceIdentityCells:(row,options)=>[options?.idNode||row.device_id,'','','','']};vm.createContext(c);vm.runInContext(input.script,c);let modelBuilds=0;const originalModel=c.connectionHistoryTimelineModel;c.connectionHistoryTimelineModel=(...args)=>{modelBuilds++;return originalModel(...args)};
const snapshot=()=>{const svg=walk(get('connection-history-timeline')).filter(node=>node.tag==='svg'&&node.attrs['data-device-id']),spans=walk(get('connection-history-timeline')).filter(node=>node.tag==='g'&&node.attrs['data-kind']),points=walk(get('connection-history-timeline')).filter(node=>node.tag==='circle'&&node.attrs['data-state']);return {occurrences:walk(get('connection-history-timeline')).filter(node=>node.tag==='path'&&node.attrs?.['data-occurrence-type']).map(node=>node.attrs),dynamicMarkers:walk(get('connection-history-timeline')).filter(node=>node.attrs?.['data-dynamic-marker']==='true').map(node=>node.attrs),modelBuilds,review:{...get('connection-history-review-summary').attrs},reviewText:get('connection-history-review-summary').textContent,error:get('connection-history-review-error').textContent,errorHidden:get('connection-history-review-error').hidden,summary:get('connection-history-graph-summary').textContent,timelineSummary:get('connection-history-timeline-summary').textContent,lanes:svg.map(node=>node.attrs),spans:spans.map(node=>node.attrs),points:points.map(node=>node.attrs),tableRows:get('connection-history-table').children[0].rows.length,note:get('connection-history-timeline-note').textContent,range:get('connection-history-timeline-range').textContent,text:get('connection-history-timeline').textContent,paging:get('connection-history-timeline-pagination').textContent}};
c.renderConnectionHistory();const first=snapshot();walk(get('connection-history-timeline')).find(node=>node.attrs?.['data-dynamic-marker']==='true').events.click[0]();const dynamicInspection={text:get('connection-history-timeline-evidence').textContent,tables:get('connection-history-timeline-evidence').children.filter(node=>node.headers).map(node=>({headers:node.headers,rows:node.rows}))};get('connection-history-next').events.click[0]();const rawSecond=snapshot();get('connection-history-timeline-next-devices').events.click[0]();const devicesSecond=snapshot();const staticTrack=walk(get('connection-history-timeline')).find(node=>node.tag==='g'&&node.attrs?.['data-occurrence-track']==='true'&&node.attrs['data-occurrence-type']==='static'&&node.attrs['data-device-id']==='static-only');staticTrack.events.focus[0]();const occurrenceFirst={position:get('connection-history-occurrence-position').textContent,tables:get('connection-history-occurrence-evidence').children.filter(node=>node.headers).map(node=>node.rows)};get('connection-history-occurrence-next').events.click[0]();const occurrenceNext={position:get('connection-history-occurrence-position').textContent,tables:get('connection-history-occurrence-evidence').children.filter(node=>node.headers).map(node=>node.rows)};get('connection-history-occurrence-prev').events.click[0]();const occurrenceBack=get('connection-history-occurrence-position').textContent;get('connection-history-show-static').checked=false;get('connection-history-show-static').events.change[0]();const hideStatic=snapshot();get('connection-history-show-static').checked=true;get('connection-history-show-static').events.change[0]();get('connection-history-show-dynamic').checked=false;get('connection-history-show-dynamic').events.change[0]();const hideDynamic=snapshot();get('connection-history-show-dynamic').checked=true;get('connection-history-show-dynamic').events.change[0]();get('connection-history-state').value='false';get('connection-history-state').events.change[0]();const filtered=snapshot();get('connection-history-timeline-prev-devices').events.click[0]();get('connection-history-review-focus').checked=true;get('connection-history-review-focus').events.change[0]();const focus=snapshot();get('connection-history-review-start').value='10:00';get('connection-history-review-end').value='11:00';get('connection-history-review-apply').events.click[0]();const custom=snapshot();get('connection-history-review-end').value='09:00';get('connection-history-review-apply').events.click[0]();const invalid=snapshot();get('connection-history-review-reset').events.click[0]();const reset=snapshot();get('connection-history-timeline-zoom').value='24h';get('connection-history-timeline-zoom').events.change[0]();const zoom=snapshot();get('connection-history-timeline-prev-window').events.click[0]();const earlier=snapshot();get('connection-history-search').value='no-match';get('connection-history-search').events.input[0]();const empty=snapshot();const short=c.connectionHistoryTimelineModel([{device_id:'short',connected:false,logged_at_utc:'2026-12-22T01:00:00Z'},{device_id:'short',connected:true,logged_at_utc:'2026-12-22T01:00:27Z'}],{start_utc:'2026-12-01T00:00:00Z',end_utc:'2026-12-31T00:00:00Z'});c.connectionHistoryTimelineDraw(get('short'),short,c.connectionHistoryTimelinePage(short.lanes));const shortWidths=walk(get('short')).filter(node=>node.tag==='g'&&node.attrs['data-state']==='false').flatMap(node=>node.children.filter(child=>child.tag==='rect').map(child=>Number(child.attrs.width)));console.log(JSON.stringify({first,dynamicInspection,rawSecond,devicesSecond,occurrenceFirst,occurrenceNext,occurrenceBack,hideStatic,hideDynamic,filtered,focus,custom,invalid,reset,zoom,earlier,empty,shortWidths}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _CONNECTION_HISTORY_SCRIPT, "history": history, "evidence": evidence, "static": static_occurrences()}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        first, raw_second, devices_second, filtered, zoom, earlier, empty = (actual[key] for key in ("first", "rawSecond", "devicesSecond", "filtered", "zoom", "earlier", "empty"))
        self.assertEqual(first["tableRows"], 100)
        self.assertEqual(len(first["dynamicMarkers"]), 1)
        self.assertNotIn("data-state", first["dynamicMarkers"][0])
        self.assertEqual(first["dynamicMarkers"][0]["data-dynamic-logged-at"], "2026-12-28T07:59:00Z")
        self.assertIn("Freshness is a policy", actual["dynamicInspection"]["text"])
        self.assertTrue(any("Device msgTimestamp (UTC)" in table["headers"] for table in actual["dynamicInspection"]["tables"]))
        self.assertEqual(len(first["lanes"]), 8)
        self.assertEqual(first["lanes"], raw_second["lanes"])
        self.assertEqual(first["points"], raw_second["points"])
        self.assertIn("203 retained logs", first["timelineSummary"])
        self.assertEqual(len(devices_second["lanes"]), 3)
        self.assertEqual({lane["data-device-id"] for lane in devices_second["lanes"]}, {"device-08", "device-09", "static-only"})
        static_track = next(track for track in devices_second["occurrences"] if track["data-occurrence-type"] == "static" and track["data-device-id"] == "static-only")
        self.assertEqual(static_track["data-retained-count"], "3")
        self.assertEqual(static_track["data-group-count"], "2")
        self.assertEqual(static_track["data-symbol"], "square")
        static_states = [span for span in devices_second["spans"] if span["data-device-id"] == "static-only"]
        self.assertEqual({span["data-state"] for span in static_states}, {"unknown"})
        self.assertEqual(actual["hideStatic"]["spans"], devices_second["spans"])
        self.assertEqual(actual["hideDynamic"]["spans"], devices_second["spans"])
        self.assertFalse(any(track["data-occurrence-type"] == "static" for track in actual["hideStatic"]["occurrences"]))
        self.assertFalse(any(track["data-occurrence-type"] == "dynamic" for track in actual["hideDynamic"]["occurrences"]))
        self.assertIn("2 retained rows", actual["occurrenceFirst"]["position"])
        self.assertEqual(len(actual["occurrenceFirst"]["tables"][0]), 2)
        self.assertIn("1 retained rows", actual["occurrenceNext"]["position"])
        self.assertEqual(actual["occurrenceBack"], actual["occurrenceFirst"]["position"])
        self.assertTrue(all("Never" in row[3] for row in actual["occurrenceFirst"]["tables"][0]))
        self.assertIn("Excluded from raw table", filtered["summary"])
        self.assertIn("203 retained logs", filtered["timelineSummary"])
        self.assertEqual({point["data-state"] for point in filtered["points"]}, {"true", "false"})
        self.assertEqual([(point["data-logged-at"], point["data-state"]) for point in filtered["points"]],
                         [(point["data-logged-at"], point["data-state"]) for point in devices_second["points"]])
        self.assertIn("both Boolean states", filtered["timelineSummary"])
        self.assertEqual(first["review"]["data-connected-true"], "101")
        self.assertEqual(first["review"]["data-connected-false"], "101")
        self.assertEqual(filtered["review"], first["review"])
        self.assertEqual(actual["focus"]["review"], first["review"])
        self.assertTrue(any(point["data-review-focus-dimmed"] == "true" for point in actual["focus"]["points"]))
        self.assertEqual(actual["custom"]["review"]["data-connected-true"], "0")
        self.assertEqual(actual["custom"]["review"]["data-connected-false"], "0")
        self.assertIn("Not applied", actual["invalid"]["error"])
        self.assertFalse(actual["invalid"]["errorHidden"])
        self.assertEqual(actual["invalid"]["review"], actual["custom"]["review"])
        self.assertEqual(actual["reset"]["review"], first["review"])
        self.assertTrue(actual["reset"]["errorHidden"])
        self.assertEqual([actual[key]["modelBuilds"] for key in ("first", "rawSecond", "devicesSecond", "filtered", "focus", "custom", "invalid", "reset")], [1] * 8)
        self.assertIn("both states", first["reviewText"])
        self.assertIn("2026-12-28T12:00:00.1234567Z", zoom["range"])
        self.assertIn("2026-12-27T12:00:00.1234567Z", earlier["range"])
        self.assertEqual(empty["lanes"], [])
        self.assertIn("0 matching devices", empty["text"])
        self.assertIn("only dims", filtered["note"])
        self.assertIn("not confirmed physical downtime", filtered["note"])
        self.assertEqual(len(actual["shortWidths"]), 1)
        self.assertAlmostEqual(actual["shortWidths"][0], 27 / (30 * 86400) * 908, places=8)

    @unittest.skipUnless(shutil.which("node"), "Node is required for missing-reference and legacy-action validation")
    def test_missing_full_reference_or_old_flag_never_invents_count_baseline_or_reuses_weekly_actions(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT

        source = count_action_period_report()
        full = source["metric_periods"]["periods"]["full_window"]
        full["count_reduction_reference"].update(status="reference_supplement_unavailable", warnings=["Earlier retained reference is unavailable."])
        full["summary"].update(shortage_candidate_episodes=None, known_shortage_candidate_episodes=0,
                               devices_with_count_reference=0, devices_without_count_reference=2)
        for row in full["devices"].values():
            row["count_reduction_reference"]["available"] = False
            row["shortage_candidate_episodes"] = None
        full["shortage_candidates"] = []
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,c={R,S:R.summary,W:R.window,D:R.devices,A:R.action_candidates,P:R.peripheral_incidents,num:value=>typeof value==='number'&&Number.isFinite(value),nf:String,empty:(node,message)=>node.textContent=message,actionsList:(node,rows)=>node.textContent=rows.map(row=>row.issue).join(' | ')};vm.createContext(c);vm.runInContext(input.script,c);vm.runInContext("selectedMetricPeriod='full_window'",c);const node={};c.renderMetricPeriodActions(node);const missing={devices:c.metricPeriodDevices(),summary:c.metricPeriodCountSummary(),actions:node.textContent,reference:c.countReferenceDescription(c.metricPeriodCountReference())};delete R.metric_periods.periods.full_window.count_reduction_actions_available;c.renderMetricPeriodActions(node);console.log(JSON.stringify({missing,old:{devices:c.metricPeriodDevices(),actions:c.metricPeriodActions(),candidates:c.metricPeriodShortageCandidates(),message:node.textContent}}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT, "report": source}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertIsNone(actual["missing"]["summary"]["shortage_candidate_episodes"])
        self.assertEqual(actual["missing"]["summary"]["known_shortage_candidate_episodes"], 0)
        self.assertTrue(all(row["peripheral_baseline_count"] is None for row in actual["missing"]["devices"]))
        self.assertTrue(all(row["shortage_candidate_episodes"] is None for row in actual["missing"]["devices"]))
        self.assertEqual(actual["missing"]["devices"][1]["latest_peripheral_count"], 0)
        self.assertEqual(actual["missing"]["actions"], "Full selected recommendation")
        self.assertIn("Earlier retained reference is unavailable", actual["missing"]["reference"])
        self.assertEqual(actual["old"]["actions"], [])
        self.assertEqual(actual["old"]["candidates"], [])
        self.assertIn("Weekly recommendations are not substituted", actual["old"]["message"])
        self.assertTrue(all(row["peripheral_baseline_count"] is None for row in actual["old"]["devices"]))
        self.assertTrue(all(row["latest_peripheral_count"] is None for row in actual["old"]["devices"]))

    @unittest.skipUnless(shutil.which("node"), "Node is required for scoped count-reduction/action rendering validation")
    def test_count_candidates_reference_windows_and_recommendations_follow_shared_period(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT, _SCRIPT

        peripherals = re.search(r"function renderPeripherals\(\)\{[\s\S]*?\n\}", _SCRIPT).group(0)
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,before=JSON.stringify(R);
class Element {constructor(text=''){this.text=String(text);this.children=[];this.events={};this.value='all'}append(...children){this.children.push(...children)}replaceChildren(){this.text='';this.children=[]}addEventListener(name,handler){(this.events[name]||=[]).push(handler)}get textContent(){return this.text+this.children.map(node=>node.textContent||'').join('')}set textContent(value){this.text=String(value);this.children=[]}}
const nodes=new Map(),get=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id)},el=(_,cls,text)=>new Element(text??''),append=(node,...children)=>{node.append(...children);return node},clear=node=>{node.replaceChildren();return node};
const c={R,S:R.summary,W:R.window,D:R.devices,A:R.action_candidates,P:R.peripheral_incidents,REBOOT:{available:true},num:value=>typeof value==='number'&&Number.isFinite(value),nf:value=>typeof value==='number'?String(value):'Unavailable',pct:value=>typeof value==='number'?value+'%':'Unavailable',minutes:value=>typeof value==='number'?value+' min':'Unavailable',statusTime:String,dt:String,$:get,el,append,clear,badge:value=>new Element(value),title:(value,description)=>new Element(value+' '+description),empty:(node,value)=>append(clear(node),new Element(value)),table:(headers,rows)=>({headers,rows,textContent:'table'}),deviceIdentityHeaders:()=>['DeviceID','Device name','Model','Group','Registered date'],deviceIdentityCells:device=>[device.device_id,'name','model','group','date'],ranking:()=>{},actionsList:(node,rows)=>{clear(node);rows.forEach(row=>append(node,new Element(row.issue)))}};
vm.createContext(c);vm.runInContext(input.script,c);
const snapshot=()=>{c.renderMetricPeriodOverview();c.renderPeripherals();c.renderPeripherals();const detail=new Element();c.appendMetricPeriodPeripheralDetail(detail,c.metricPeriodDevices()[1]);return {devices:c.metricPeriodDevices(),summary:c.metricPeriodCountSummary(),reference:c.metricPeriodCountReference(),actions:c.metricPeriodActions(),top:get('top-actions').textContent,cards:get('peripheral-kpis').children.map(node=>node.textContent),notice:get('count-reference-notice').textContent,count:get('count-reduction-count').textContent,table:get('count-reduction-table').children[0],tableCount:get('count-reduction-table').children.length,downloads:get('count-actions-downloads').children.map(node=>node.href),handlers:get('peripheral-category').events.change.length,detail:detail.children[0].children.find(node=>node.rows)?.rows}};
const week=snapshot();vm.runInContext("selectedMetricPeriod='full_window'",c);const full=snapshot();vm.runInContext("selectedMetricPeriod='report_week'",c);const back=snapshot();console.log(JSON.stringify({week,full,back,unchanged:before===JSON.stringify(R)}));
"""
        source = count_action_period_report()
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT + "\n" + peripherals, "report": source}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["back"], actual["week"])
        self.assertEqual([row["shortage_candidate_episodes"] for row in actual["week"]["devices"]], [1, None])
        self.assertEqual([row["shortage_candidate_episodes"] for row in actual["full"]["devices"]], [2, 0])
        self.assertEqual([row["peripheral_baseline_count"] for row in actual["full"]["devices"]], [4, 0])
        self.assertIsNone(actual["week"]["summary"]["shortage_candidate_episodes"])
        self.assertEqual(actual["full"]["summary"]["shortage_candidate_episodes"], 2)
        self.assertEqual(actual["week"]["top"], "Week selected recommendation")
        self.assertEqual(actual["full"]["top"], "Full selected recommendation")
        self.assertNotIn("Old weekly only action", actual["full"]["top"])
        self.assertIn("2026-11-06T00:00:00.024487Z", actual["full"]["notice"])
        self.assertIn("2026-11-29T00:00:00.024487Z", actual["full"]["notice"])
        self.assertIn("not verified expected inventory", actual["full"]["notice"])
        self.assertIn("1 devices with a reference; 1 without one", actual["week"]["notice"])
        self.assertIn("2 candidates · full export", actual["full"]["count"])
        self.assertEqual(len(actual["full"]["cards"]), 4)
        self.assertEqual(actual["full"]["tableCount"], 1)
        self.assertEqual(len(actual["full"]["table"]["rows"]), 2)
        self.assertEqual(actual["full"]["table"]["rows"][0][5:7], ["4", "1"])
        self.assertEqual(actual["full"]["downloads"], ["count_reduction_candidates.csv", "recommended_actions.csv"])
        self.assertEqual(actual["full"]["handlers"], 1)
        self.assertIn(["Latest valid observed count · full export", "0"], actual["full"]["detail"])
        self.assertIn(["Latest valid observed count · report week", "Unavailable"], actual["week"]["detail"])
        self.assertTrue(actual["unchanged"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for selected connectivity/runtime rendering validation")
    def test_connectivity_runtime_switches_bounded_values_and_clears_repeated_rendering(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT, _SCRIPT

        connectivity = re.search(r"function renderConnectivity\(\)\{[\s\S]*?\n\}", _SCRIPT).group(0)
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,before=JSON.stringify(R);
class Element {constructor(text=''){this.text=String(text);this.children=[];this.style={};this.hidden=false}append(...children){this.children.push(...children)}replaceChildren(){this.text='';this.children=[]}get textContent(){return this.text+this.children.map(node=>node.textContent||'').join('')}set textContent(value){this.text=String(value);this.children=[]}}
const nodes=new Map(),get=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id)},el=(_,cls,text)=>new Element(text??''),append=(node,...children)=>{node.append(...children);return node},clear=node=>{node.replaceChildren();return node};
const c={R,S:R.summary,W:R.window,D:R.devices,P:R.peripheral_incidents,C:R.connection_incidents,Q:R.data_quality,num:value=>typeof value==='number'&&Number.isFinite(value),nf:value=>typeof value==='number'?String(value):'Unavailable',pct:value=>typeof value==='number'?value+'%':'Unavailable',minutes:value=>typeof value==='number'?value+' min':'Unavailable',dur:value=>typeof value==='number'?value+' s':'Unavailable',$:get,el,append,clear,badge:label=>new Element(label),stat:(node,label,value)=>append(node,new Element(label+' '+value)),fact:(label,value)=>new Element(label+' '+value),title:(label,description)=>new Element(label+' '+description),empty:(node,value)=>append(clear(node),new Element(value)),table:(headers,rows)=>({headers,rows,textContent:'table'}),deviceIdentityHeaders:()=>['DeviceID','Device name','Model','Group','Registered date'],deviceIdentityCells:device=>[device.device_id,'name','model','group','date'],renderDeviceMetricGuide:()=>{}};
vm.createContext(c);vm.runInContext(input.script,c);
const snapshot=()=>{c.updateMetricPeriodLabels();c.renderConnectivity();c.renderConnectivity();const detail=new Element();c.appendMetricPeriodRuntimeDetail(detail,c.metricPeriodDevices()[1]);const found={};const walk=node=>{if(node.id)found[node.id]=node.textContent;(node.children||[]).forEach(walk)};walk(detail);return {summary:c.metricPeriodConnectivitySummary(),devices:c.metricPeriodDevices(),incidents:c.metricPeriodConnections(),cards:get('connection-stats').children.map(node=>node.textContent),bar:get('conflict-bar').children.length,tableCount:get('connection-table').children.length,table:get('connection-table').children[0],business:get('business-hours').textContent,notice:get('global-data-quality-message').textContent,fleetNote:get('connection-fleet-duration-note').textContent,link:get('connection-evidence-download').href,hidden:get('connection-evidence-download').hidden,range:get('connection-period-range').textContent,detail:found}};
const week=snapshot();vm.runInContext("selectedMetricPeriod='full_window'",c);const full=snapshot();vm.runInContext("selectedMetricPeriod='report_week'",c);const back=snapshot();console.log(JSON.stringify({week,full,back,unchanged:before===JSON.stringify(R)}));
"""
        source = connection_runtime_period_report()
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT + "\n" + connectivity, "report": source}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["back"], actual["week"])
        self.assertEqual(actual["week"]["summary"]["connection_records_used"], 2)
        self.assertEqual(actual["full"]["summary"]["connection_records_used"], 9)
        self.assertEqual(actual["full"]["summary"]["business_hours_offline_minutes"], None)
        self.assertEqual(actual["full"]["summary"]["runtime_samples"], 11)
        self.assertEqual(actual["full"]["summary"]["max_uptime_seconds"], 10800)
        self.assertEqual(actual["full"]["devices"][0]["latest_uptime_seconds"], 3600)
        self.assertEqual(actual["full"]["devices"][1]["latest_uptime_seconds"], 0)
        self.assertEqual(actual["full"]["devices"][0]["runtime_observed_at_utc"], "2026-12-28T23:05:00Z")
        self.assertEqual(actual["full"]["incidents"], source["metric_periods"]["periods"]["full_window"]["connection_incidents"])
        self.assertEqual(actual["full"]["table"]["headers"][5:9], ["Recorded intervals", "Conflicting intervals", "Recorded disconnected span", "Connection events"])
        self.assertEqual(actual["full"]["table"]["rows"][0][5], "4")
        self.assertEqual(actual["full"]["table"]["rows"][0][7:9], ["60 min", "9"])
        self.assertEqual(len(actual["full"]["cards"]), 8)
        self.assertIn("Known connection minutes · full export 300 device-min", actual["full"]["cards"])
        self.assertIn("Recorded disconnected span · full export 60 device-min", actual["full"]["cards"])
        self.assertIn("340 device-min across 2 devices", actual["full"]["fleetNote"])
        self.assertIn("not one period’s wall-clock duration or confirmed physical downtime", actual["full"]["fleetNote"])
        self.assertEqual(actual["full"]["bar"], 2)
        self.assertEqual(actual["full"]["tableCount"], 1)
        self.assertIn("Unavailable", actual["full"]["business"])
        self.assertIn("Full export: 2 of 4", actual["full"]["notice"])
        self.assertEqual(actual["week"]["link"], "connection_incidents.csv")
        self.assertEqual(actual["full"]["link"], "connection_incidents_full_window.csv")
        self.assertFalse(actual["full"]["hidden"])
        self.assertIn("2026-11-29T00:00:00.024487Z", actual["full"]["range"])
        self.assertIn("0 s", actual["full"]["detail"]["runtime-latest"])
        self.assertIn("2026-12-01T00:05:00Z", actual["full"]["detail"]["runtime-observed-at"])
        self.assertIn("2026-12-01T00:00:00Z", actual["full"]["detail"]["runtime-device-time"])
        self.assertTrue(actual["unchanged"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for legacy connectivity/runtime fallback validation")
    def test_missing_connectivity_runtime_flag_never_labels_weekly_values_as_full_period(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT

        source = period_report()
        source["summary"]["connection_records_used"] = 99999
        source["devices"][0].update(latest_uptime_seconds=0, max_uptime_seconds=500,
                                    estimated_boot_at_utc="2026-12-28T00:00:00Z", unknown_connection_minutes=5)
        source["connection_incidents"] = [{"device_id": "device-1", "legacy_weekly": True}]
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,c={R,S:R.summary,W:R.window,D:R.devices,P:R.peripheral_incidents,C:R.connection_incidents,Q:R.data_quality,num:value=>typeof value==='number'&&Number.isFinite(value),nf:String};vm.createContext(c);vm.runInContext(input.script,c);const week={runtime:c.metricPeriodDevices()[0].latest_uptime_seconds,eventCount:c.metricPeriodConnectivitySummary().connection_records_used,incidents:c.metricPeriodConnections()};vm.runInContext("selectedMetricPeriod='full_window'",c);console.log(JSON.stringify({week,device:c.metricPeriodDevices()[0],summary:c.metricPeriodConnectivitySummary(),incidents:c.metricPeriodConnections()}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT, "report": source}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["week"], {"runtime": 0, "eventCount": None, "incidents": source["connection_incidents"]})
        for key in ("connection_records_used", "connection_offline_episodes", "unknown_connection_minutes", "known_connection_minutes",
                    "unobserved_gap_count", "unobserved_gap_minutes", "latest_uptime_seconds", "max_uptime_seconds", "estimated_boot_at_utc"):
            self.assertIsNone(actual["device"][key])
            self.assertIsNone(actual["summary"][key])
        self.assertEqual(actual["incidents"], [])

    @unittest.skipUnless(shutil.which("node"), "Node is required for selected CPU and temperature validation")
    def test_cpu_temperature_period_statistics_and_runtime_charts_use_exact_backend_series(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT, _SCRIPT

        runtime = re.search(r"function renderRuntime\(\)\{[\s\S]*?\n\}", _SCRIPT).group(0)
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,before=JSON.stringify(R),nodes=new Map(),plots=[];
const get=id=>{if(!nodes.has(id))nodes.set(id,{id,textContent:'',children:[]});return nodes.get(id)},c={R,S:R.summary,W:R.window,D:R.devices,P:R.peripheral_incidents,C:[],Q:{},H:{},REBOOT:{available:false},num:value=>typeof value==='number'&&Number.isFinite(value),nf:value=>typeof value==='number'?String(value):'Unavailable',pct:value=>typeof value==='number'?value+'%':'Unavailable',temp:value=>typeof value==='number'?value+' C':'Unavailable',dur:value=>typeof value==='number'?value+' s':'Unavailable',$:get,clear:node=>{node.children=[];return node},stat:(node,label,value)=>node.children.push([label,value]),chart:(node,rows,series,caption,options)=>plots.push({id:node.id,rows,caption,options}),renderRebootLedger:()=>{},ranking:()=>{}};
vm.createContext(c);vm.runInContext(input.script,c);
const snapshot=()=>({device:c.metricPeriodDevices()[0],zero:c.metricPeriodDevices()[1],summary:c.metricPeriodCpuSummary(),deviceSeries:c.metricPeriodCpuSeries('device-1'),cpu:get('cpu-stat-summary').textContent,temperature:get('temperature-stat-summary').textContent,stats:get('runtime-stats').children});
c.renderRuntime();const week=snapshot();vm.runInContext("selectedMetricPeriod='full_window'",c);c.renderRuntime();const full=snapshot();vm.runInContext("selectedMetricPeriod='report_week'",c);c.renderRuntime();const back=snapshot();
console.log(JSON.stringify({week,full,back,plots,unchanged:before===JSON.stringify(R)}));
"""
        source = cpu_period_report()
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT + "\n" + runtime, "report": source}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["week"]["device"]["cpu_usage_p95"], 80)
        self.assertEqual(actual["full"]["device"]["cpu_usage_p95"], 25)
        self.assertEqual(actual["full"]["device"]["cpu_usage_max"], 100)
        self.assertEqual(actual["full"]["device"]["cpu_usage_samples"], 10)
        self.assertEqual(actual["full"]["device"]["cpu_temperature_p95"], 10)
        self.assertEqual(actual["full"]["device"]["cpu_temperature_max"], 70)
        self.assertEqual(actual["full"]["device"]["cpu_temperature_samples"], 9)
        self.assertEqual(actual["full"]["zero"]["cpu_usage_p95"], 0)
        self.assertEqual(actual["full"]["zero"]["cpu_temperature_p95"], 0)
        self.assertEqual(actual["full"]["summary"]["cpu_usage_p95"], 25)
        self.assertEqual(actual["full"]["deviceSeries"], source["metric_periods"]["periods"]["full_window"]["cpu_device_series"]["device-1"])
        self.assertEqual(actual["back"], actual["week"])
        self.assertIn("p95 25% / max 100%; 10 valid readings", actual["full"]["cpu"])
        self.assertIn("p95 10 C / max 70 C; 9 valid readings", actual["full"]["temperature"])
        self.assertIn(["Devices with valid temperature p95 · full export", "2"], actual["full"]["stats"])
        for index, key in ((0, "report_week"), (2, "full_window"), (4, "report_week")):
            self.assertEqual(actual["plots"][index]["id"], "cpu-chart")
            self.assertEqual(actual["plots"][index + 1]["id"], "temperature-chart")
            for plot in actual["plots"][index:index + 2]:
                self.assertEqual(plot["rows"], source["metric_periods"]["periods"][key]["cpu_daily_rollup"])
                self.assertIn(source["metric_periods"]["periods"][key]["start_utc"], plot["caption"])
        self.assertTrue(actual["plots"][3]["options"]["allowNegative"])
        self.assertTrue(actual["unchanged"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for older CPU-period fallback validation")
    def test_count_only_periods_leave_full_cpu_unknown_and_do_not_clip_old_daily_percentiles(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT

        source = period_report()
        source["dashboard"] = {"daily_rollup": [{"cpu_usage_p95": 999}], "device_series": {"device-1": [{"cpu_usage_p95": 999}]}}
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,c={R,S:R.summary,W:R.window,D:R.devices,P:R.peripheral_incidents,num:value=>typeof value==='number'&&Number.isFinite(value),nf:String};vm.createContext(c);vm.runInContext(input.script,c);const week={cpu:c.metricPeriodDevices()[0].cpu_usage_p95,series:c.metricPeriodCpuSeries(),deviceSeries:c.metricPeriodCpuSeries('device-1')};vm.runInContext("selectedMetricPeriod='full_window'",c);console.log(JSON.stringify({week,full:c.metricPeriodDevices()[0],summary:c.metricPeriodCpuSummary(),series:c.metricPeriodCpuSeries(),deviceSeries:c.metricPeriodCpuSeries('device-1')}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT, "report": source}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["week"], {"cpu": 80, "series": [], "deviceSeries": []})
        for key in ("cpu_usage_p95", "cpu_usage_max", "cpu_usage_samples", "cpu_temperature_p95", "cpu_temperature_max", "cpu_temperature_samples"):
            self.assertIsNone(actual["full"][key])
            self.assertIsNone(actual["summary"][key])
        self.assertIsNone(actual["summary"]["devices_with_cpu_temperature"])
        self.assertEqual(actual["series"], [])
        self.assertEqual(actual["deviceSeries"], [])

    def test_period_metrics_and_download_contract_survive_all_report_renderers(self):
        source = period_report()
        source["pm_available_evidence"] = ["device_period_metrics.csv", "peripheral_incidents.csv", "peripheral_incidents_full_window.csv"]
        for render in (lambda: render_dashboard(source), lambda: render_pm_dashboard(source, pm_export()), lambda: render_rd_dashboard(source, pm_export())):
            rendered = render()
            self.assertEqual(embedded(rendered)["metric_periods"], source["metric_periods"])
            self.assertIn('id="metric-period-filter"', rendered)
            self.assertIn('id="peripheral-episodes-download"', rendered)
            self.assertIn("Whole-run readings", rendered)
            self.assertIn('id="temperature-chart"', rendered)
            self.assertIn("Statistics period", rendered)
            self.assertIn('id="count-reference-notice"', rendered)
        self.assertEqual(embedded(render_pm_dashboard(source, pm_export()))["pm_available_evidence"],
                         ["device_period_metrics.csv", "peripheral_incidents.csv", "peripheral_incidents_full_window.csv"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for period-switch behavior validation")
    def test_shared_period_switch_updates_exact_counts_dates_links_and_only_binds_once(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT

        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,before=JSON.stringify(R);
class Element {constructor(text=''){this.text=text;this.children=[];this.value='';this.events={};this.open=false}append(...nodes){this.children.push(...nodes)}replaceChildren(){this.text='';this.children=[]}addEventListener(name,handler){(this.events[name]||=[]).push(handler)}get textContent(){return this.text+this.children.map(node=>typeof node==='string'?node:node.textContent).join('')}set textContent(value){this.text=String(value);this.children=[]}}
const nodes=new Map(),get=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id)},downloads=[new Element()],calls=[];
const c={R,S:R.summary,W:R.window,D:R.devices,P:R.peripheral_incidents,A:R.action_candidates||[],REBOOT:{available:true},num:value=>typeof value==='number'&&Number.isFinite(value),nf:value=>typeof value==='number'?String(value):'Unavailable',$:get,el:(_,cls,text)=>new Element(text||''),append:(node,...children)=>{node.append(...children);return node},clear:node=>{node.replaceChildren();return node},document:{querySelectorAll:()=>downloads},empty:(node,value)=>{node.replaceChildren();node.append(new Element(value));return node},actionsList:(node,rows)=>{node.replaceChildren();rows.forEach(row=>node.append(new Element(row.issue)));return node},renderDeviceMetricGuide:()=>{},renderConnectivity:()=>calls.push(['connectivity',c.metricPeriodLabel()]),renderPeripherals:()=>calls.push(['peripherals',c.metricPeriodIncidents().length]),renderRuntime:()=>calls.push(['runtime',c.metricPeriod().summary.reboot_events]),renderDeviceTable:()=>calls.push(['devices',c.metricPeriodDevices()[0].report_samples]),openDevice:id=>calls.push(['dialog',id])};
vm.createContext(c);vm.runInContext(input.script,c);c.setupMetricPeriodSelector();c.setupMetricPeriodSelector();
const snapshot=()=>({label:c.metricPeriodLabel(),counts:c.metricPeriodDevices().map(row=>[row.report_samples,row.peripheral_fault_episodes,row.possible_restart_candidates]),fixed:[c.metricPeriodDevices()[0].cpu_usage_p95,c.metricPeriodDevices()[0].shortage_candidate_episodes,c.metricPeriodDevices()[0].cohort],range:get('metric-period-range').textContent,href:get('peripheral-episodes-download').href,cards:get('overview-kpis').children.length,incidents:c.metricPeriodIncidents().length});
c.renderMetricPeriodOverview();const week=snapshot();get('device-dialog').open=true;vm.runInContext("openDeviceId='device-1'",c);get('metric-period-filter').value='full_window';get('metric-period-filter').events.change[0]();const full=snapshot();get('metric-period-filter').value='report_week';get('metric-period-filter').events.change[0]();const back=snapshot();
console.log(JSON.stringify({week,full,back,options:get('metric-period-filter').children.map(node=>({value:node.value,label:node.textContent,disabled:node.disabled})),handlers:get('metric-period-filter').events.change.length,downloads:downloads[0].children.map(node=>node.href),announcement:get('live').textContent,calls,unchanged:JSON.stringify(R)===before}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT, "report": period_report()}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        actual = json.loads(completed.stdout)
        self.assertEqual(actual["week"]["counts"], [[3, 1, 1], [0, 0, 0]])
        self.assertEqual(actual["full"]["counts"], [[10, 4, 2], [0, 0, 0]])
        self.assertEqual(actual["back"], actual["week"])
        self.assertEqual(actual["full"]["fixed"], [None, None, "enrollment_unknown"])
        self.assertIn("2026-11-29T00:00:00.024487Z", actual["full"]["range"])
        self.assertIn("end exclusive", actual["full"]["range"])
        self.assertEqual(actual["week"]["href"], "peripheral_incidents.csv")
        self.assertEqual(actual["full"]["href"], "peripheral_incidents_full_window.csv")
        self.assertEqual(actual["full"]["cards"], 4)
        self.assertEqual(actual["handlers"], 1)
        self.assertEqual(actual["options"][1], {"value": "full_window", "label": "Full export · 30 days", "disabled": False})
        self.assertEqual(actual["downloads"], ["device_period_metrics.csv", "peripheral_incidents_full_window.csv"])
        self.assertIn("CPU and temperature statistics and charts updated", actual["announcement"])
        self.assertEqual(actual["calls"], [["connectivity", "Full export"], ["peripherals", 2], ["runtime", 2], ["devices", 10], ["dialog", "device-1"],
                                           ["connectivity", "Report week"], ["peripherals", 1], ["runtime", 1], ["devices", 3], ["dialog", "device-1"]])
        self.assertTrue(actual["unchanged"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for selected-period reboot validation")
    def test_reboot_period_intersects_evidence_filters_and_excludes_unknown_or_end_boundary(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT, _REBOOT_SCRIPT

        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,c={R,S:R.summary,W:R.window,D:R.devices,P:[],num:value=>typeof value==='number'&&Number.isFinite(value),nf:String};vm.createContext(c);vm.runInContext(input.script,c);
const rows=[{device_id:'device-1',period:'report_week',estimated_boot_at_utc:'2026-12-23T00:00:00Z',assessment:'possible',confidence:'high'},{device_id:'device-1',period:'baseline',estimated_boot_at_utc:'2026-12-01T00:00:00Z',assessment:'likely',confidence:'medium'},{device_id:'device-2',period:'report_week',estimated_boot_at_utc:R.window.report_start_utc,assessment:'possible',confidence:'low'},{device_id:'device-1',period:'report_week',estimated_boot_at_utc:R.window.end_utc,assessment:'possible',confidence:'high'},{device_id:'device-1',period:'event_time_unknown',assessment:'possible',confidence:'unresolved'},{device_id:'device-1',period:'outside_window',estimated_boot_at_utc:'2026-11-01T00:00:00Z',assessment:'not_supported',confidence:'unresolved'},{device_id:'device-1',period:'baseline',estimated_boot_at_utc:'2026-12-02T00:00:00Z',assessment:'not_supported',confidence:'low'}],before=JSON.stringify(rows),choose=filters=>rows.flatMap((row,index)=>c.rebootRowMatches(row,filters)?[index]:[]);
const week=choose({});vm.runInContext("selectedMetricPeriod='full_window'",c);console.log(JSON.stringify({week,full:choose({}),device:choose({device:'device-2'}),high:choose({confidence:'high'}),unsupported:choose({assessment:'not_supported'}),unknown:choose({scope:'event_time_unknown'}),outside:choose({scope:'outside_window'}),unchanged:before===JSON.stringify(rows)}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT + "\n" + _REBOOT_SCRIPT, "report": period_report()}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        self.assertEqual(json.loads(completed.stdout), {"week": [0, 2], "full": [0, 1, 2, 6], "device": [2],
                                                        "high": [0], "unsupported": [6], "unknown": [4], "outside": [5], "unchanged": True})

    @unittest.skipUnless(shutil.which("node"), "Node is required for old-analysis period fallback validation")
    def test_old_analysis_keeps_weekly_counts_and_never_substitutes_raw_history(self):
        from customer_statistic.dashboard import _METRIC_PERIOD_SCRIPT

        source = report()
        source["summary"]["records_used"] = 9000
        source["devices"] = [{"device_id": "device-1", "report_samples": 4}]
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),R=input.report,c={R,S:R.summary,W:R.window,D:R.devices,P:[],num:value=>typeof value==='number'&&Number.isFinite(value),nf:String};vm.createContext(c);vm.runInContext(input.script,c);console.log(JSON.stringify({available:c.fullMetricPeriodAvailable(),readings:c.metricPeriod('full_window').summary.device_readings,device:c.metricPeriodDevices()[0].report_samples,label:c.metricPeriodLabel()}));
"""
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _METRIC_PERIOD_SCRIPT, "report": source}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        self.assertEqual(json.loads(completed.stdout), {"available": False, "readings": 4, "device": 4, "label": "Report week"})

    def test_devices_page_contains_runtime_charts_and_reboot_ledger_without_duplicate_table(self):
        class Layout(HTMLParser):
            def __init__(self, source):
                super().__init__()
                self.sections, self.ancestors, self.nav_pages = [], {}, []
                self.in_nav = False
                self.feed(source)

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "section":
                    self.sections.append(attrs.get("id"))
                if attrs.get("id"):
                    self.ancestors[attrs["id"]] = list(self.sections)
                if tag == "nav":
                    self.in_nav = True
                if tag == "button" and self.in_nav and attrs.get("data-page"):
                    self.nav_pages.append(attrs["data-page"])

            def handle_endtag(self, tag):
                if tag == "section":
                    self.sections.pop()
                if tag == "nav":
                    self.in_nav = False

        html = render_dashboard(report())
        layout = Layout(html)
        self.assertEqual(layout.nav_pages, ["overview", "connectivity", "peripherals", "status", "devices", "evidence"])
        self.assertNotIn("page-runtime", layout.ancestors)
        self.assertNotIn("runtime-table", layout.ancestors)
        for identity in ("device-table", "runtime-stats", "cpu-chart", "restart-ranks", "reboot-ledger", "reboot-table"):
            self.assertIn("page-devices", layout.ancestors[identity])
        self.assertEqual(html.count('id="device-table"'), 1)

    @unittest.skipUnless(shutil.which("node"), "Node is required for shared identity-column validation")
    def test_shared_identity_columns_keep_sql_registration_as_stored_and_separate_from_enrollment(self):
        from customer_statistic.dashboard import _DEVICE_IDENTITY_SCRIPT

        command = """
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const id='0060ef430b10-bebf272fb1c93e07',stamp='2026-05-28T16:42:31.450000',device={device_id:id,device_name:'Ely terminal',model:'V5',enrolled_at_utc:'2026-12-01T00:00:00Z',first_keygen_success_at_utc:'2026-12-20T00:00:00Z',APP_REGISTRATION_CLIENT_SECRET:'DO-NOT-DISPLAY'},before=JSON.stringify(device),catalog={...device,group_paths:['MAIN / Ely S0836'],sql_registered_at:stamp};
const context={R:{pm_raw_export:{devices:[catalog],group_hierarchy:{available:true}}},D:[device],el:(tag,cls,text)=>({tag,cls,text,children:[]}),append:(node,...children)=>{node.children.push(...children);return node},badge:(text)=>({text}),deviceButton:(value)=>({text:value}),metadataBadge:()=>({text:'Static snapshot'}),metadataText:(d,k)=>d[k]||'Not available',metadataCell:(d,k)=>({text:d[k]||'Not available'}),metadataTooltip:()=>'',metadataValue:(d,k)=>d[k]||'',deviceName:d=>d.device_name,pmGroupCell:row=>({text:row.group_paths[0],children:[]}),statusTime:value=>value};
vm.runInNewContext(input.script,context);
const flatten=node=>[node?.text||'',...(node?.children||[]).flatMap(flatten)].join(' '),cells=context.deviceIdentityCells(device);
const alias=context.deviceRegistrationCell({registered_at_sql:stamp}),missing=context.deviceRegistrationCell(device);
catalog.sql_registered_at=null;catalog.registered_at_sql=null;device.sql_registered_at='2020-01-01T00:00:00';const cleared=context.deviceIdentityCells(device);delete device.sql_registered_at;
process.stdout.write(JSON.stringify({headers:context.deviceIdentityHeaders(),count:cells.length,id:flatten(cells[0]),name:flatten(cells[1]),model:flatten(cells[2]),group:flatten(cells[3]),registered:flatten(cells[4]),alias:flatten(alias),missing:flatten(missing),cleared:flatten(cleared[4]),limit:cells[4].title,unchanged:JSON.stringify(device)===before,all:cells.map(flatten).join(' ')}));
"""
        result = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _DEVICE_IDENTITY_SCRIPT}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        actual = json.loads(result.stdout)
        self.assertEqual(actual["headers"], ["DeviceID", "Device name", "Model", "Group", "Registered date"])
        self.assertEqual(actual["count"], 5)
        self.assertIn("0060ef430b10-bebf272fb1c93e07", actual["id"])
        self.assertIn("Ely terminal", actual["name"])
        self.assertIn("V5", actual["model"])
        self.assertIn("MAIN / Ely S0836", actual["group"])
        self.assertIn("not historical membership", actual["group"])
        self.assertIn("2026-05-28T16:42:31.450000", actual["registered"])
        self.assertIn("SQL", actual["registered"])
        self.assertIn("Timezone as stored / unconfirmed", actual["registered"])
        self.assertEqual(actual["registered"], actual["alias"])
        self.assertIn("Not available", actual["missing"])
        self.assertIn("Not available", actual["cleared"])
        self.assertNotIn("2020-01-01", actual["cleared"])
        self.assertIn("record creation time as stored", actual["limit"])
        self.assertIn("before activation", actual["limit"])
        self.assertIn("not proof of their completion", actual["limit"])
        self.assertNotIn("Key success first seen", actual["registered"])
        self.assertNotIn("2026-12-01", actual["registered"])
        self.assertNotIn("DO-NOT-DISPLAY", actual["all"])
        self.assertTrue(actual["unchanged"])

    def test_untrusted_customer_and_nested_values_cannot_escape_script_or_markup(self):
        value = report()
        attack = '</script><img src=x onerror="alert(1)"><script>window.exfiltrate=1</script>\u2028\u2029&'
        value["customer_name"] = attack
        value["devices"][0]["label"] = attack
        value["action_candidates"] = [{"evidence": attack}]
        value["requirements_assessment"] = [{"requirement": attack, "source_url": "javascript:alert(1)"}]
        html = render_dashboard(value)
        parsed = Document(html)
        self.assertEqual(len(parsed.scripts), 2)
        self.assertFalse(any(tag == "img" for tag, _ in parsed.tags))
        self.assertNotIn(attack, html)
        payload = next(s["text"] for s in parsed.scripts if s["attrs"].get("id") == "report-data")
        decoded = json.loads(payload)
        self.assertEqual(decoded["customer_name"], attack)
        self.assertEqual(decoded["devices"][0]["label"], attack)
        self.assertNotIn("<", payload)
        self.assertNotIn(">", payload)
        self.assertNotIn("&", payload)
        self.assertNotIn("\u2028", payload)
        self.assertNotIn("\u2029", payload)

    def test_template_tokens_in_customer_data_are_not_reprocessed(self):
        value = report()
        value["customer_name"] = "__DATA__ __SCRIPT__ __CUSTOMER__"
        document = Document(render_dashboard(value))
        payload = next(s["text"] for s in document.scripts if s["attrs"].get("id") == "report-data")
        self.assertEqual(json.loads(payload)["customer_name"], value["customer_name"])
        self.assertEqual(len(document.scripts), 2)

    def test_visible_banner_distinguishes_retained_records_from_physical_availability(self):
        html = render_dashboard(report())
        before_actions = html.split('id="top-actions"')[0]
        self.assertIn("Sampling detected in 4 exported readings", before_actions)
        self.assertIn("7 of 9 recorded disconnected-state intervals", before_actions)
        self.assertIn("not confirmed physical outages", before_actions)
        self.assertIn("does not prove physical availability", before_actions)
        self.assertIn("Devices with Dynamic Data this week", before_actions)
        self.assertIn("Report week", before_actions)
        self.assertIn("Export history", before_actions)

    def test_partial_export_warning_and_missing_daily_values_are_preserved(self):
        value = report()
        value["export_status"] = "partial"
        value["dashboard"] = {"daily_rollup": [{"date_utc": "2026-12-01", "coverage_known": False,
                                               "dynamic_records": None, "reporting_devices": None}]}
        value["devices"][0]["cpu_temperature_p95"] = float("nan")
        html = render_dashboard(value)
        self.assertIn("Partial export: the report may omit records", html)
        parsed = Document(html)
        payload = json.loads(next(s["text"] for s in parsed.scripts if s["attrs"].get("id") == "report-data"))
        self.assertIsNone(payload["dashboard"]["daily_rollup"][0]["dynamic_records"])
        self.assertIsNone(payload["devices"][0]["cpu_temperature_p95"])

    def test_report_is_self_contained_and_downloads_are_local(self):
        parsed = Document(render_dashboard(report()))
        csp = next(attrs["content"] for tag, attrs in parsed.tags
                   if tag == "meta" and attrs.get("http-equiv") == "Content-Security-Policy")
        self.assertIn("connect-src 'none'", csp)
        self.assertTrue(all("src" not in item["attrs"] for item in parsed.scripts))
        links = [attrs["href"] for tag, attrs in parsed.tags if tag == "a" and "download" in attrs]
        self.assertIn("device_summary.csv", links)
        self.assertIn("connection_incidents.csv", links)
        self.assertTrue(all(":" not in path and not path.startswith("/") for path in links))
        self.assertFalse(any(tag in {"iframe", "object"} for tag, _ in parsed.tags))

    def test_empty_legacy_result_renders_without_live_data_or_assumed_counts(self):
        html = render_dashboard({})
        self.assertIn("Unavailable", html)
        self.assertIn("Assessment not supplied", html)
        self.assertEqual(len(Document(html).scripts), 2)

    def test_status_history_embeds_complete_change_ledger_without_repeated_observation_payload(self):
        value = report()
        first = {"device_id": "device-1", "logged_at_utc": "2026-11-29T01:00:00Z",
                 "previous_status": None, "current_status": "GOOD", "change_kind": "initial_observation"}
        change = {"device_id": "device-1", "logged_at_utc": "2026-12-01T01:00:00Z",
                  "previous_status": "GOOD", "current_status": "WARNING", "change_kind": "state_change",
                  "evidence": {"cause_basis": "correlated_metrics_only", "metrics": {"peripheral": -1}},
                  "source_ref": {"event_id": 11001, "path": "status/source.jsonl", "line_number": 4}}
        value["device_status_history"] = {
            "available": True, "observations": [first, {"raw_unneeded_text": "repeated-observation-payload"}, change],
            "state_changes": [change], "initial_observations": [first], "latest_by_device": {"device-1": change},
            "summary": {"observation_count": 3}, "quality": {},
        }
        html = render_dashboard(value)
        parsed = Document(html)
        payload = json.loads(next(s["text"] for s in parsed.scripts if s["attrs"].get("id") == "report-data"))
        history = payload["device_status_history"]
        self.assertEqual(history["state_changes"], [change])
        self.assertEqual(history["initial_observations"], [first])
        self.assertEqual(history["observation_count"], 3)
        self.assertNotIn("observations", history)
        self.assertNotIn("repeated-observation-payload", html)
        self.assertIn('data-page="status"', html)
        self.assertIn('id="page-status"', html)
        self.assertIn("not a change from UNKNOWN", html)

    def test_status_reason_and_metrics_cannot_inject_script_content(self):
        attack = '</script><script>window.leaked=true</script>'
        value = report()
        change = {"device_id": "device-1", "current_status": "ERROR", "previous_status": "GOOD",
                  "change_kind": "state_change", "evidence": {"explanation": attack,
                  "cause_basis": "explicit_log_reason", "metrics": {"reported_text": attack}}}
        value["device_status_history"] = {"available": True, "state_changes": [change],
                                           "latest_by_device": {"device-1": change}}
        html = render_dashboard(value)
        parsed = Document(html)
        self.assertEqual(len(parsed.scripts), 2)
        self.assertNotIn(attack, html)
        payload = json.loads(next(s["text"] for s in parsed.scripts if s["attrs"].get("id") == "report-data"))
        self.assertEqual(payload["device_status_history"]["state_changes"][0]["evidence"]["explanation"], attack)

    def test_missing_status_export_is_explicitly_unavailable_not_zero_changes(self):
        parsed = Document(render_dashboard(report()))
        payload = json.loads(next(s["text"] for s in parsed.scripts if s["attrs"].get("id") == "report-data"))
        self.assertFalse(payload["device_status_history"]["available"])
        self.assertEqual(payload["device_status_history"]["summary"], {})

    def test_reboot_history_keeps_full_window_evidence_separate_from_weekly_kpi_and_escapes_text(self):
        source = report()
        source["summary"]["possible_restarts"] = 1
        attack = '</script><img src=x onerror="alert(1)">'
        event = {"event_id": "candidate-1", "device_id": "device-1", "assessment": "possible",
                 "confidence": "low", "period": "report_week", "observed_at_utc": "2026-12-24T12:05:00Z",
                 "estimated_boot_at_utc": "2026-12-24T12:00:00Z", "previous_uptime_seconds": 10000,
                 "current_uptime_seconds": 300, "observation_gap_minutes": 5,
                 "explanation": attack, "source_ref": {"path": "raw/window.jsonl", "line_number": 12},
                 "sequence_evidence": [{"logged_at_utc": "2026-12-24T12:05:00Z", "system_uptime_seconds": 300}]}
        source["reboot_history"] = {"available": True, "window": source["window"], "events": [event],
                                    "summary": {"full_window_events": 2, "report_week_events": 1, "not_supported": 0},
                                    "quality": {}, "limitations": ["Conditional uptime inference"],
                                    "raw_observations": ["DO-NOT-EMBED-ALL-UPTIME-READINGS"]}
        html = render_dashboard(source)
        data = embedded(html)
        self.assertEqual(data["summary"]["possible_restarts"], 1)
        self.assertEqual(data["reboot_history"]["summary"]["full_window_events"], 2)
        self.assertEqual(data["reboot_history"]["events"][0]["assessment"], "possible")
        self.assertEqual(data["reboot_history"]["events"][0]["confidence"], "low")
        self.assertEqual(data["reboot_history"]["events"][0]["explanation"], attack)
        self.assertNotIn(attack, html)
        self.assertNotIn("DO-NOT-EMBED-ALL-UPTIME-READINGS", html)
        self.assertEqual(len(Document(html).scripts), 2)
        self.assertIn('id="reboot-ledger"', html)
        self.assertIn("Report-week event candidates; inference, not command proof", html)

    @unittest.skipUnless(shutil.which("node"), "Node is required for reboot ledger filter validation")
    def test_reboot_filters_keep_assessment_confidence_and_event_time_scope_distinct(self):
        from customer_statistic.dashboard import _REBOOT_SCRIPT

        command = """
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const context={R:{},D:[{device_id:'full-device-identity',device_name:'Ely terminal'}]};vm.runInNewContext(input.script,context);
const rows=[{device_id:'full-device-identity',assessment:'possible',confidence:'high',period:'report_week'},{device_id:'full-device-identity',assessment:'likely',confidence:'medium',period:'baseline'},{device_id:'other-device',assessment:'not_supported',confidence:'unresolved',period:'outside_window'},{device_id:'other-device',assessment:'possible',confidence:'low',period:'event_time_unknown'}],before=JSON.stringify(rows);
const indices=filters=>rows.flatMap((row,i)=>context.rebootRowMatches(row,filters)?[i]:[]);
process.stdout.write(JSON.stringify({defaultScope:indices({}),all:indices({scope:'all'}),week:indices({scope:'report_week'}),unknown:indices({scope:'event_time_unknown'}),assessment:indices({assessment:'possible'}),confidence:indices({confidence:'high'}),search:indices({query:'Ely terminal'}),device:indices({device:'full-device-identity'}),labels:[context.rebootAssessment(rows[0].assessment),context.rebootConfidence(rows[0].confidence)],unchanged:before===JSON.stringify(rows)}));
"""
        result = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _REBOOT_SCRIPT}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        actual = json.loads(result.stdout)
        self.assertEqual(actual["defaultScope"], [0])
        self.assertEqual(actual["all"], [0])
        self.assertEqual(actual["week"], [0])
        self.assertEqual(actual["unknown"], [3])
        self.assertEqual(actual["assessment"], [0])
        self.assertEqual(actual["confidence"], [0])
        self.assertEqual(actual["search"], [0])
        self.assertEqual(actual["device"], [0])
        self.assertEqual(actual["labels"], ["Possible reboot", "High"])
        self.assertTrue(actual["unchanged"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for reboot download validation")
    def test_reboot_downloads_require_saved_ledger_and_copied_local_evidence(self):
        from customer_statistic.dashboard import _REBOOT_SCRIPT

        match = re.search(r"function rebootDownloads\([^\n]*\)\{[\s\S]*?\n\}", _REBOOT_SCRIPT)
        self.assertIsNotNone(match)
        for available, evidence, expected in ((True, None, ["reboot_events.csv", "reboot_quality.json"]),
                                              (True, ["reboot_quality.json"], ["reboot_quality.json"]),
                                              (True, [], []), (False, None, [])):
            with self.subTest(available=available, evidence=evidence):
                r = {} if evidence is None else {"pm_available_evidence": evidence}
                command = ("const R=" + json.dumps(r) + ";const REBOOT={available:" + str(available).lower() + "};"
                           "function el(tag,cls,text){return {tag,cls,text}};function append(node,...children){node.push(...children)};\n"
                           + match.group(0) + "\nconst links=[];rebootDownloads(links);console.log(JSON.stringify(links.map(x=>x.href)));\n")
                result = subprocess.run([shutil.which("node")], input=command, text=True, encoding="utf-8", capture_output=True, check=True)
                self.assertEqual(json.loads(result.stdout), expected)

    def test_criterion_evidence_and_confirmed_policy_are_preserved_without_changing_final_state(self):
        value = report()
        attack = '</script><img src=x onerror="alert(1)">'
        observation = {"device_id": "device-1", "logged_at_utc": "2026-12-01T00:00:00Z",
                       "previous_status": "GOOD", "current_status": "WARNING", "change_kind": "state_change",
                       "evidence": {"cause_basis": "recorded_criterion_result", "explanation": "Criterion evidence was recorded.",
                                    "criterion_results": [{"criterion_type": "CPU", "enabled": True,
                                                           "criterion_status": "WARNING", "messages": attack,
                                                           "source_ref": {"path": "criteria/window.jsonl", "line_number": 8}}],
                                    "template_comparisons": [{"criterion_type": "CPU", "value": 90,
                                                              "bound_warning": 80, "bound_error": 95,
                                                              "required_consecutive": 3, "enabled": True,
                                                              "counter_state_known": False}]}}
        policy = {"historical_policy_confirmed": True, "version": 14,
                  "confirmation_source": "User confirmed the policy was unchanged for the full window"}
        value["device_status_history"] = {"available": True, "state_changes": [observation],
                                           "latest_by_device": {"device-1": observation}, "criteria_policy": policy,
                                           "criteria_evidence": {"available": True, "export_status": "complete", "events_count": 2}}
        html = render_dashboard(value)
        data = embedded(html)["device_status_history"]
        self.assertEqual(data["criteria_policy"], policy)
        self.assertEqual(data["criteria_evidence"]["events_count"], 2)
        self.assertEqual(data["state_changes"][0]["current_status"], "WARNING")
        self.assertEqual(data["state_changes"][0]["evidence"]["template_comparisons"][0]["required_consecutive"], 3)
        self.assertEqual(len(Document(html).scripts), 2)
        self.assertNotIn(attack, html)
        self.assertIn('value="recorded_criterion_result"', html)
        self.assertIn('value="confirmed_template_comparison"', html)

    @unittest.skipUnless(shutil.which("node"), "Node is required for evidence-category display validation")
    def test_status_display_uses_stronger_evidence_without_overwriting_recorded_states(self):
        from customer_statistic.dashboard import _STATUS_SCRIPT

        command = """
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),context={};
vm.runInNewContext(input.script,context);
const bases=['recorded_criterion_result','confirmed_template_comparison','correlated_metrics_only','not_recorded'];
const rows=bases.map(cause_basis=>context.normalizeStatus({current_status:'WARNING',previous_status:'GOOD',evidence:{cause_basis,explanation:'Recorded evidence explanation.'}}));
const output=rows.map(row=>({state:row.current_status,basis:context.statusBasis(row),reason:context.statusReason(row)}));
const explicit=context.normalizeStatus({current_status:'UNKNOWN',evidence:{cause_basis:'explicit_log_reason',explicit_reason:'expiry exceeded',explanation:'Reset intended; persistence unverified'}});
output.push({state:explicit.current_status,basis:context.statusBasis(explicit),reason:context.statusReason(explicit)});
process.stdout.write(JSON.stringify(output));
"""
        result = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _STATUS_SCRIPT}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        rows = json.loads(result.stdout)
        self.assertEqual([row["state"] for row in rows], ["WARNING", "WARNING", "WARNING", "WARNING", "UNKNOWN"])
        self.assertEqual(rows[0]["basis"], "Recorded criterion evidence")
        self.assertEqual(rows[1]["basis"], "Confirmed policy comparison")
        self.assertEqual(rows[0]["reason"], "Recorded evidence explanation.")
        self.assertEqual(rows[1]["reason"], "Recorded evidence explanation.")
        self.assertEqual(rows[2]["reason"], "Measurements retained; criterion result was not logged.")
        self.assertEqual(rows[3]["reason"], "Cause not logged")
        self.assertEqual(rows[4]["reason"], "expiry exceeded")

    def test_replay_evidence_is_embedded_as_estimate_without_changing_recorded_status_or_cause(self):
        value = report()
        attack = '</script><img src=x onerror="alert(1)">'
        contributor = {"criterion_type": "cpuUtilization", "value": 90.5, "integer_value": 90,
                       "criterion_status": "ERROR", "previous_criterion_status": "WARNING",
                       "modeled_occurrence": 4, "contiguous_observed_run": 4, "required_consecutive": 3,
                       "modeled_qualified": True, "contiguous_qualified": True,
                       "coverage_flags": ["sampling_may_hide_reset"],
                       "sequence_evidence": [{"logged_at_utc": "2026-12-01T00:00:00Z", "value": attack}]}
        row = {"device_id": "device-1", "previous_status": "WARNING", "current_status": "ERROR",
               "change_kind": "state_change", "evidence": {"cause_basis": "recorded_criterion_result",
                 "replay": {"status": "likely", "likely_contributors": [contributor], "possible_contributors": [],
                            "criteria": [contributor], "modeled_aggregate": "ERROR", "matches_recorded": True,
                            "coverage_flags": ["sampling_may_hide_reset"], "assumptions": [attack]}}}
        value["device_status_history"] = {"available": True, "state_changes": [row], "latest_by_device": {"device-1": row},
                                           "consecutive_replay": {"available": True, "policy_version": 14, "summary": {"likely": 1}}}
        rendered = render_dashboard(value)
        saved = embedded(rendered)["device_status_history"]
        self.assertEqual(saved["state_changes"][0]["current_status"], "ERROR")
        self.assertEqual(saved["state_changes"][0]["evidence"]["cause_basis"], "recorded_criterion_result")
        self.assertEqual(saved["consecutive_replay"]["policy_version"], 14)
        self.assertEqual(saved["state_changes"][0]["evidence"]["replay"]["likely_contributors"][0]["modeled_occurrence"], 4)
        self.assertEqual(len(Document(rendered).scripts), 2)
        self.assertNotIn(attack, rendered)
        self.assertIn('id="status-replay-filter"', rendered)

    @unittest.skipUnless(shutil.which("node"), "Node is required for replay display and filter validation")
    def test_replay_filter_targets_only_bad_changes_and_preserves_modeled_count_progress(self):
        from customer_statistic.dashboard import _REPLAY_SCRIPT

        command = """
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const context={num:v=>typeof v==='number'&&Number.isFinite(v),nf:v=>String(v)};
vm.runInNewContext(input.script,context);
const base={current_status:'ERROR',previous_status:'WARNING',change_kind:'observed_change',evidence:{cause_basis:'recorded_criterion_result',replay:{status:'likely'}}},original=JSON.stringify(base);
const rows=[base,{...base,current_status:'WARNING',evidence:{replay:{status:'possible'}}},{...base,evidence:{replay:{status:'unresolved'}}},{...base,evidence:{}},{...base,current_status:'GOOD'},{...base,current_status:'UNKNOWN'},{...base,change_kind:'initial_observation'}];
const result={classes:rows.map(context.replayClass),likely:rows.map(r=>context.replayFilterMatch(r,'likely')),possible:rows.map(r=>context.replayFilterMatch(r,'possible')),unresolved:rows.map(r=>context.replayFilterMatch(r,'unresolved')),all:rows.every(r=>context.replayFilterMatch(r,'')),progress:context.replayCountProgress({modeled_occurrence:4,contiguous_observed_run:4,required_consecutive:3}),friendly:context.replayName('cpuUtilization'),unchanged:original===JSON.stringify(base)};
process.stdout.write(JSON.stringify(result));
"""
        result = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _REPLAY_SCRIPT}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        actual = json.loads(result.stdout)
        self.assertEqual(actual["classes"], ["likely", "possible", "unresolved", "unavailable", "not_applicable", "not_applicable", "not_applicable"])
        self.assertEqual(actual["likely"], [True, False, False, False, False, False, False])
        self.assertEqual(actual["possible"], [False, True, False, False, False, False, False])
        self.assertEqual(actual["unresolved"], [False, False, True, True, False, False, False])
        self.assertTrue(actual["all"])
        self.assertEqual(actual["progress"], "Modeled 4 / 3 required · contiguous observed 4")
        self.assertEqual(actual["friendly"], "CPU usage")
        self.assertTrue(actual["unchanged"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for contributor-role validation")
    def test_replay_cards_distinguish_possible_ram_from_likely_peripheral_and_context(self):
        from customer_statistic.dashboard import _REPLAY_SCRIPT

        command = """
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),context={};
vm.runInNewContext(input.script,context);
const peripheral={criterion_type:'peripheral',criterion_status:'ERROR'},ram={criterion_type:'memoryUtilization',criterion_status:'WARNING'},cpu={criterion_type:'cpuUtilization',criterion_status:'WARNING'},replay={likely_contributors:[peripheral],possible_contributors:[ram],criteria:[peripheral,ram,cpu]};
process.stdout.write(JSON.stringify(replay.criteria.map(item=>{const role=context.replayMembership(item,replay);return {role,label:context.replayMembershipLabel(role)}})));
"""
        result = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _REPLAY_SCRIPT}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), [
            {"role": "likely", "label": "Likely contributor"},
            {"role": "possible", "label": "Possible contributor"},
            {"role": "modeled", "label": "Modeled criterion state · context only"},
        ])

    @unittest.skipUnless(shutil.which("node"), "Node is required for pending-criterion validation")
    def test_unresolved_pending_context_matches_recorded_severity_without_promotion(self):
        from customer_statistic.dashboard import _REPLAY_SCRIPT

        command = """
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8')),context={num:v=>typeof v==='number'&&Number.isFinite(v),nf:v=>String(v)};
vm.runInNewContext(input.script,context);
const ram={criterion_type:'memoryUtilization',criterion_status:'WARNING',enabled:true,modeled_occurrence:2,required_consecutive:5,contiguous_observed_run:2},unrelated={criterion_type:'peripheral',criterion_status:'ERROR',enabled:true},disabled={criterion_type:'cpuUtilization',criterion_status:'WARNING',enabled:false};
const replay={status:'unresolved',likely_contributors:[],possible_contributors:[],pending_criteria:[unrelated,disabled,ram]},row={current_status:'WARNING',change_kind:'observed_change',evidence:{replay}},original=JSON.stringify(row);
const pending=context.replayPendingCriteria(replay,row.current_status),fallback=context.replayPendingCriteria({criteria:[unrelated,ram]},row.current_status);
process.stdout.write(JSON.stringify({pending:pending.map(x=>x.criterion_type),fallback:fallback.map(x=>x.criterion_type),progress:context.replayCountProgress(pending[0]),classification:context.replayClass(row),unchanged:original===JSON.stringify(row),noMatch:context.replayPendingCriteria({criteria:[unrelated]},row.current_status).length}));
"""
        result = subprocess.run([shutil.which("node"), "-e", command], input=json.dumps({"script": _REPLAY_SCRIPT}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), {
            "pending": ["memoryUtilization"], "fallback": ["memoryUtilization"],
            "progress": "Modeled 2 / 5 required · contiguous observed 2",
            "classification": "unresolved", "unchanged": True, "noMatch": 0,
        })

    def test_static_identity_and_per_field_provenance_survive_safe_pm_catalog(self):
        catalog = pm_export()
        metadata = {"device_name": "Ely terminal 1", "label": "Ely terminal 1", "model": "V5",
                    "group_name": "Ely S0836", "enrolled_at_utc": "2026-12-01T08:00:00Z",
                    "sql_registered_at": "2026-05-28T16:42:31.450000", "registered_at_sql": "2026-05-28T16:42:31.450000",
                    "sql_registered_at_timezone": "unconfirmed",
                    "static_observed_at_utc": "2026-12-20T08:00:00Z",
                    "static_age_days_at_window_end": 8.8, "static_observation_period": "baseline_only",
                    "static_age_hours_at_window_end": 211.2, "expected_static_interval_minutes": 60,
                    "static_snapshot_older_than_expected_interval": True,
                    "metadata_source": {
                        "label": {"kind": "static_snapshot", "source": "static/run/part.jsonl",
                                  "field_path": "machineName", "observed_at_utc": "2026-12-20T08:00:00Z",
                                  "line_number": 2, "raw_payload": "DO-NOT-EMBED-RAW"},
                        "model": {"kind": "static_snapshot", "field_path": "productName"},
                        "group_name": {"kind": "manual_csv", "source": "metadata/devices.csv"},
                        "enrolled_at_utc": {"kind": "manual_csv", "source": "metadata/devices.csv"},
                        "sql_registered_at": {"kind": "sql_current", "source": "metadata/sql_inventory.json",
                                              "field_path": "ViperNode.RegisterDate", "timezone_status": "unconfirmed",
                                              "raw_request": "DO-NOT-EMBED-REQUEST"},
                        "private_key": {"kind": "unknown", "raw_payload": "DO-NOT-EMBED-KEY"},
                    }}
        catalog["devices"][0].update(metadata)
        html = render_pm_dashboard(report(), catalog)
        row = embedded(html)["pm_raw_export"]["devices"][0]
        for field in ("device_name", "model", "group_name", "enrolled_at_utc", "sql_registered_at", "registered_at_sql", "sql_registered_at_timezone", "static_observed_at_utc", "static_age_days_at_window_end",
                      "static_age_hours_at_window_end", "expected_static_interval_minutes", "static_snapshot_older_than_expected_interval"):
            self.assertEqual(row[field], metadata[field])
        self.assertEqual(row["metadata_source"]["label"]["kind"], "static_snapshot")
        self.assertNotIn("raw_payload", row["metadata_source"]["label"])
        self.assertNotIn("private_key", row["metadata_source"])
        self.assertEqual(row["metadata_source"]["sql_registered_at"]["field_path"], "ViperNode.RegisterDate")
        self.assertEqual(row["metadata_source"]["sql_registered_at"]["timezone_status"], "unconfirmed")
        self.assertNotIn("raw_request", row["metadata_source"]["sql_registered_at"])
        self.assertNotIn("DO-NOT-EMBED-RAW", html)
        self.assertNotIn("DO-NOT-EMBED-KEY", html)
        self.assertNotIn("DO-NOT-EMBED-REQUEST", html)

    def test_explicit_missing_current_sql_registration_survives_pm_sanitizing(self):
        catalog = pm_export()
        catalog["devices"][0].update(sql_registered_at=None, registered_at_sql=None, sql_registered_at_timezone=None)
        row = embedded(render_pm_dashboard(report(), catalog))["pm_raw_export"]["devices"][0]
        for field in ("sql_registered_at", "registered_at_sql", "sql_registered_at_timezone"):
            self.assertIn(field, row)
            self.assertIsNone(row[field])

    def test_metadata_display_does_not_invent_model_or_enrollment_and_respects_field_sources(self):
        import shutil
        import subprocess
        from customer_statistic.dashboard import _METADATA_SCRIPT

        node = shutil.which("node")
        if not node:
            self.skipTest("Node is unavailable for metadata display behavior validation")
        script = """
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const context={num:v=>typeof v==='number'&&Number.isFinite(v),Intl,Date,statusTime:v=>v};
vm.runInNewContext(input.script,context);
const device={label:'Terminal name',manufacturer:'Manufacturer is not a model',first_seen_utc:'2026-12-01T00:00:00Z',metadata_source:{label:{kind:'static_snapshot',field_path:'machineName'},group_name:{kind:'manual_csv',source:'metadata/devices.csv'}}};
process.stdout.write(JSON.stringify({name:context.metadataText(device,'device_name'),model:context.metadataText(device,'model'),enroll:context.metadataText(device,'enrolled_at_utc'),group:context.metadataText(device,'group_name'),nameSource:context.metadataProvenance(device,'device_name').kind,groupSource:context.metadataProvenance(device,'group_name').kind,invalidDate:context.metadataText({enrolled_at_utc:'2026-12-01T00:00:00'},'enrolled_at_utc')}));
"""
        completed = subprocess.run([node, "-e", script], input=json.dumps({"script": _METADATA_SCRIPT}),
                                   capture_output=True, text=True, encoding="utf-8", check=True)
        observed = json.loads(completed.stdout)
        self.assertEqual(observed, {"name": "Terminal name", "model": "Not available",
                                   "enroll": "Not available", "group": "Not available",
                                   "nameSource": "static_snapshot", "groupSource": "manual_csv",
                                   "invalidDate": "Not available"})

    def test_pm_workspace_exposes_complete_export_scope_and_local_download_catalog(self):
        source = report()
        html = render_pm_dashboard(source, pm_export())
        parsed = Document(html)
        self.assertIn("PM data workspace", html)
        self.assertIn('id="page-pmraw"', html)
        self.assertIn('data-page="pmraw" aria-current="page"', html)
        self.assertIn("not weekly summaries", html.replace("rather than weekly summaries", "not weekly summaries"))
        self.assertIn("read-only", html)
        links = [attrs["href"] for tag, attrs in parsed.tags if tag == "a" and "download" in attrs]
        self.assertIn("pm_raw_dynamic_data.zip", links)
        self.assertIn("raw_dynamic_data/index.csv", links)
        self.assertIn("raw_dynamic_data/field_dictionary.csv", links)
        self.assertTrue(all(":" not in href and not href.startswith("/") and ".." not in href for href in links))
        catalog = embedded(html)["pm_raw_export"]
        self.assertEqual(catalog["total_records"], 25)
        self.assertEqual(sum(row["record_count"] for row in catalog["devices"]), 25)
        self.assertEqual(catalog["start_utc"], source["window"]["start_utc"])
        self.assertNotIn("pm_raw_export", source)

    def test_pm_workspace_does_not_embed_raw_payloads_or_private_extra_fields(self):
        catalog = pm_export()
        catalog["raw_records"] = [{"raw_message": "RAW-TELEMETRY-MUST-NOT-EMBED"}]
        catalog["APP_REGISTRATION_CLIENT_SECRET"] = "PRIVATE-SECRET-MUST-NOT-EMBED"
        catalog["devices"][0]["raw_payloads"] = "DEVICE-PAYLOAD-MUST-NOT-EMBED"
        source = report()
        source["APP_REGISTRATION_CLIENT_SECRET"] = "ROOT-SECRET-MUST-NOT-EMBED"
        html = render_pm_dashboard(source, catalog)
        for marker in ("RAW-TELEMETRY-MUST-NOT-EMBED", "PRIVATE-SECRET-MUST-NOT-EMBED", "DEVICE-PAYLOAD-MUST-NOT-EMBED", "ROOT-SECRET-MUST-NOT-EMBED"):
            self.assertNotIn(marker, html)
        self.assertNotIn("raw_payloads", embedded(html)["pm_raw_export"]["devices"][0])

    def test_pm_unavailable_catalog_does_not_offer_nonexistent_raw_downloads(self):
        html = render_pm_dashboard(report(), {})
        parsed = Document(html)
        self.assertFalse(embedded(html)["pm_raw_export"]["available"])
        self.assertIn("Raw device CSVs have not been generated", html)
        self.assertIn("python main.py export-csv", html)
        links = [attrs.get("href", "") for tag, attrs in parsed.tags if tag == "a"]
        self.assertNotIn("pm_raw_dynamic_data.zip", links)
        self.assertNotIn("raw_dynamic_data/README.txt", links)

    def test_pm_invalid_or_external_download_paths_are_rejected(self):
        attacks = ("javascript:alert(1)", "https://example.org/file.csv", "../outside.csv",
                   "raw_dynamic_data/devices/../../outside.csv", "raw_dynamic_data/devices/%2e%2e.csv",
                   "raw_dynamic_data/devices/a\\b.csv")
        for path in attacks:
            with self.subTest(path=path):
                catalog = pm_export()
                catalog["devices"][0]["relative_path"] = path
                self.assertFalse(embedded(render_pm_dashboard(report(), catalog))["pm_raw_export"]["available"])
        catalog = pm_export()
        catalog["archive_path"] = "https://example.org/export.zip"
        self.assertFalse(embedded(render_pm_dashboard(report(), catalog))["pm_raw_export"]["available"])

    def test_pm_catalog_rejects_foreign_customer_or_out_of_window_file_metadata(self):
        source = report()
        source["customer_identity"] = "expected-customer"
        self.assertFalse(embedded(render_pm_dashboard(source, pm_export()))["pm_raw_export"]["available"])
        catalog = pm_export()
        catalog["devices"][0]["last_logged_at_utc"] = "2026-12-30T00:00:00Z"
        self.assertFalse(embedded(render_pm_dashboard(report(), catalog))["pm_raw_export"]["available"])
        catalog = pm_export()
        catalog["start_utc"] = "2026-11-29T00:00:00"
        self.assertFalse(embedded(render_pm_dashboard(report(), catalog))["pm_raw_export"]["available"])

    def test_pm_device_text_cannot_escape_markup_and_count_mismatches_are_not_ready(self):
        attack = '</script><img src=x onerror="alert(1)"><script>window.leak=1</script>'
        catalog = pm_export()
        catalog["devices"][0]["device_id"] = attack
        html = render_pm_dashboard(report(), catalog)
        self.assertEqual(len(Document(html).scripts), 2)
        self.assertNotIn(attack, html)
        self.assertEqual(embedded(html)["pm_raw_export"]["devices"][0]["device_id"], attack)
        catalog["total_records"] = 999
        self.assertFalse(embedded(render_pm_dashboard(report(), catalog))["pm_raw_export"]["available"])

    def test_normal_customer_report_has_no_pm_workspace_or_catalog(self):
        source = report()
        source["pm_raw_export"] = pm_export()
        html = render_dashboard(source)
        self.assertNotIn('id="page-pmraw"', html)
        self.assertNotIn("pm_raw_export", embedded(html))
        self.assertIn('data-page="overview" aria-current="page"', html)

    def test_rd_workspace_opens_overview_with_shared_raw_and_inventory_tools(self):
        source = report()
        source["mongodb_comparison"] = mongo_comparison()
        source["pm_available_evidence"] = ["groups.csv", "mongodb_comparison.csv", "mongodb_comparison.json", "analysis.json"]
        document = render_rd_dashboard(source, grouped_export())
        parsed = Document(document)
        nodes = {attrs["id"]: attrs for _, attrs in parsed.tags if "id" in attrs}
        payload = embedded(document)
        self.assertIn("RD data workspace", document)
        self.assertIn("RD internal device evidence", document)
        self.assertIn("internal investigation", document)
        self.assertIn('data-page="overview" aria-current="page"', document)
        self.assertIn('data-page="pmraw">Raw data</button>', document)
        self.assertNotIn("hidden", nodes["page-overview"])
        self.assertIn("hidden", nodes["page-pmraw"])
        self.assertEqual(payload["workspace_kind"], "rd")
        self.assertTrue(payload["pm_raw_export"]["group_hierarchy"]["available"])
        self.assertTrue(payload["mongodb_comparison"]["available"])
        for identifier in ("page-status", "page-evidence", "pm-group-tree", "pm-context-inventory-filter", "pm-mongo-table"):
            self.assertIn(identifier, nodes)
        self.assertNotIn("_rd_workspace", source)
        self.assertNotIn("_pm_workspace", source)

    def test_rd_audience_copy_does_not_rewrite_customer_values_or_embed_private_fields(self):
        source = report()
        source["customer_name"] = "PM data workspace PM's own calculations __CUSTOMER__"
        source["devices"][0]["label"] = "PM raw data"
        source["SQL_CONNECTION_STRING"] = "RD-PRIVATE-CONNECTION-MUST-NOT-EMBED"
        catalog = grouped_export()
        catalog["devices"][0]["device_name"] = "PM data workspace"
        catalog["devices"][0]["raw_payload"] = "RD-RAW-PAYLOAD-MUST-NOT-EMBED"
        document = render_rd_dashboard(source, catalog)
        payload = embedded(document)
        self.assertEqual(payload["customer_name"], source["customer_name"])
        self.assertEqual(payload["devices"][0]["label"], source["devices"][0]["label"])
        self.assertEqual(payload["pm_raw_export"]["devices"][0]["device_name"], "PM data workspace")
        self.assertNotIn("RD-PRIVATE-CONNECTION-MUST-NOT-EMBED", document)
        self.assertNotIn("RD-RAW-PAYLOAD-MUST-NOT-EMBED", document)
        # Explicit wrappers select their audience even if their input is reused.
        source["_rd_workspace"] = True
        self.assertNotIn("workspace_kind", embedded(render_pm_dashboard(source, catalog)))

    def test_rd_without_matching_analysis_uses_raw_only_fallback(self):
        source = report()
        source["pm_context_available"] = False
        document = render_rd_dashboard(source, pm_export())
        parsed = Document(document)
        navigation = [attrs.get("data-page") for tag, attrs in parsed.tags if tag == "button" and "data-page" in attrs]
        self.assertEqual(navigation, ["pmraw"])
        self.assertIn('data-page="pmraw" aria-current="page">RD raw data', document)
        self.assertIn("Context analysis is unavailable for this exact export", document)
        self.assertNotIn("They do not replace PM's own analysis", document)
        downloads = [attrs["href"] for tag, attrs in parsed.tags if tag == "a" and "download" in attrs]
        self.assertTrue(all(path == "pm_raw_dynamic_data.zip" or path.startswith("raw_dynamic_data/") for path in downloads))

    def test_rd_inventory_and_provenance_downloads_require_exact_supplied_names(self):
        source = report()
        current_files = {"current_inventory.csv", "current_inventory.json", "device_summary_current.csv",
                         "rd_context.json", "rd_export.json", "rd_workspace_manifest.json"}
        source["pm_available_evidence"] = sorted(current_files) + ["../settings_local.py", "https://example.org/secret.json", "settings_local.py"]
        document = render_rd_dashboard(source, pm_export())
        links = {attrs["href"] for tag, attrs in Document(document).tags if tag == "a" and "download" in attrs}
        self.assertTrue(current_files.issubset(links))
        self.assertTrue(current_files.issubset(set(embedded(document)["pm_available_evidence"])))
        self.assertIn('id="rd-current-evidence"', document)
        self.assertIn("Historical group fields remain in the original reports", document)
        self.assertFalse(any(path.startswith(("../", "http")) or "settings_local" in path for path in links))
        pm_document = render_pm_dashboard(source, pm_export())
        self.assertNotIn('id="rd-current-evidence"', pm_document)
        self.assertFalse(current_files.intersection(embedded(pm_document)["pm_available_evidence"]))
        self.assertFalse(current_files.intersection({attrs["href"] for tag, attrs in Document(pm_document).tags if tag == "a" and "download" in attrs}))
        source["pm_available_evidence"] = ["current_inventory.csv"]
        links = {attrs["href"] for tag, attrs in Document(render_rd_dashboard(source, pm_export())).tags if tag == "a" and "download" in attrs}
        self.assertEqual(current_files.intersection(links), {"current_inventory.csv"})
        self.assertNotIn('id="rd-current-evidence"', render_rd_dashboard(report(), pm_export()))

    def test_workspace_ai_draft_is_optional_and_excluded_from_normal_reports(self):
        for renderer in (render_pm_dashboard, render_rd_dashboard):
            with self.subTest(renderer=renderer.__name__):
                self.assertNotIn('id="workspace-ai-summary"', renderer(report(), pm_export()))
                source = report()
                source["ai_summary"] = ai_summary()
                document = renderer(source, pm_export())
                self.assertIn('id="workspace-ai-summary"', document)
                self.assertIn("Advisory draft · PM review required", document)
                self.assertIn("not verified root causes or confirmed outcomes", document)
                self.assertEqual(embedded(document)["ai_summary"], source["ai_summary"])
        self.assertNotIn('id="workspace-ai-summary"', render_dashboard(source))
        self.assertNotIn("ai_summary", embedded(render_dashboard(source)))

    def test_workspace_ai_draft_keeps_only_inert_text_and_known_metadata(self):
        source = report()
        attack = '</script><img src=x onerror="alert(1)"><script>window.exfiltrate=1</script>'
        source["ai_summary"] = {**ai_summary(), "text": attack, "model": attack,
                                "raw_payload": "AI-RAW-MUST-NOT-EMBED", "ANTHROPIC_API_KEY": "AI-SECRET-MUST-NOT-EMBED",
                                "download_path": "https://example.org/private.md"}
        document = render_pm_dashboard(source, pm_export())
        parsed = Document(document)
        self.assertEqual(len(parsed.scripts), 2)
        self.assertFalse(any(tag == "img" for tag, _ in parsed.tags))
        self.assertNotIn(attack, document)
        self.assertEqual(embedded(document)["ai_summary"]["text"], attack)
        self.assertEqual(embedded(document)["ai_summary"]["model"], attack)
        self.assertNotIn("AI-RAW-MUST-NOT-EMBED", document)
        self.assertNotIn("AI-SECRET-MUST-NOT-EMBED", document)
        self.assertNotIn("https://example.org/private.md", document)
        script = next(s["text"] for s in parsed.scripts if s["attrs"].get("type") != "application/json")
        self.assertIn("$('workspace-ai-text').textContent=draft.text", script)
        self.assertNotIn("innerHTML", script)

    def test_workspace_invalid_ai_metadata_does_not_create_a_panel(self):
        for update in ({"available": False}, {"text": ""}, {"model": ""}, {"audience": "customer"},
                       {"facts_sha256": "not-a-hash"}, {"generated_at_utc": "2026-12-29T08:00:00"},
                       {"generated_at_utc": "invalid"}, {"text": "x" * 200001}):
            with self.subTest(fields=list(update)):
                source = report()
                source["ai_summary"] = {**ai_summary(), **update}
                document = render_pm_dashboard(source, pm_export())
                self.assertNotIn('id="workspace-ai-summary"', document)
                self.assertNotIn("ai_summary", embedded(document))

    @unittest.skipUnless(shutil.which("node"), "Node is required for AI draft download validation")
    def test_workspace_ai_downloads_offer_only_supplied_fixed_files(self):
        from customer_statistic.dashboard import _WORKSPACE_AI_SCRIPT
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const output=[];
for(const supplied of input.cases){
 const nodes={'workspace-ai-summary':{},'workspace-ai-source':{},'workspace-ai-text':{},'workspace-ai-downloads':[]};
 const context={R:{ai_summary:input.draft,pm_available_evidence:supplied},$:id=>nodes[id],dt:value=>value,el:(tag,cls,label)=>({tag,cls,label}),append:(node,child)=>node.push(child)};
 vm.runInNewContext(input.script,context);context.setupWorkspaceAi();output.push(nodes['workspace-ai-downloads'].map(node=>node.href));
}
process.stdout.write(JSON.stringify(output));
"""
        cases = [None, [], ["ai_summary.md"], ["../ai_summary.md", "https://example.org/ai_summary.md", "settings_local.py"],
                 ["ai_summary.metadata.json", "ai_summary.facts.json"]]
        completed = subprocess.run([shutil.which("node"), "-e", command],
                                   input=json.dumps({"script": _WORKSPACE_AI_SCRIPT, "draft": ai_summary(), "cases": cases}),
                                   text=True, encoding="utf-8", capture_output=True, check=True)
        self.assertEqual(json.loads(completed.stdout), [[], [], ["ai_summary.md"], [], ["ai_summary.metadata.json", "ai_summary.facts.json"]])

    def test_pm_raw_only_workspace_has_no_unavailable_context_navigation_or_downloads(self):
        source = report()
        source["pm_context_available"] = False
        html = render_pm_dashboard(source, pm_export())
        parsed = Document(html)
        navigation = [attrs.get("data-page") for tag, attrs in parsed.tags if tag == "button" and "data-page" in attrs]
        self.assertEqual(navigation, ["pmraw"])
        downloads = [attrs["href"] for tag, attrs in parsed.tags if tag == "a" and "download" in attrs]
        self.assertTrue(downloads)
        self.assertTrue(all(path == "pm_raw_dynamic_data.zip" or path.startswith("raw_dynamic_data/") for path in downloads))
        self.assertIn("Context analysis is unavailable for this exact export", html)
        self.assertFalse(embedded(html)["pm_context_available"])
        self.assertNotIn("0 of 0 recorded disconnected", html)

    def test_pm_context_downloads_only_offer_supplied_evidence_when_catalog_is_present(self):
        source = report()
        source["pm_available_evidence"] = ["device_summary.csv", "analysis.json", "https://example.org/leak.csv"]
        html = render_pm_dashboard(source, pm_export())
        parsed = Document(html)
        links = [attrs["href"] for tag, attrs in parsed.tags if tag == "a" and "download" in attrs]
        allowed = {"device_summary.csv", "analysis.json", "pm_raw_dynamic_data.zip",
                   "raw_dynamic_data/index.csv", "raw_dynamic_data/field_dictionary.csv", "raw_dynamic_data/README.txt"}
        self.assertTrue(set(links).issubset(allowed))
        self.assertIn("device_summary.csv", links)
        self.assertIn("analysis.json", links)
        self.assertNotIn("connection_incidents.csv", links)
        self.assertEqual(embedded(html)["pm_available_evidence"], ["analysis.json", "device_summary.csv"])
        legacy = Document(render_pm_dashboard(report(), pm_export()))
        self.assertIn("connection_incidents.csv", [attrs.get("href") for tag, attrs in legacy.tags if tag == "a" and "download" in attrs])

    @unittest.skipUnless(shutil.which("node"), "Node is required for dynamic download validation")
    def test_pm_dynamic_status_downloads_respect_actual_evidence_files(self):
        parsed = Document(render_pm_dashboard(report(), pm_export()))
        script = next(s["text"] for s in parsed.scripts if s["attrs"].get("type") != "application/json")
        functions = []
        for name in ("statusDownloads", "pmEvidenceAvailable"):
            match = re.search(r"function " + name + r"\([^\n]*\)\{[\s\S]*?\n\}", script)
            self.assertIsNotNone(match)
            functions.append(match.group(0))
        helpers = "\n".join(functions)
        for available, expected in ((["device_status_quality.json"], ["device_status_quality.json"]),
                                    ([], []), (None, ["device_status_changes.csv", "device_status_observations.csv", "device_status_quality.json"])):
            data = {} if available is None else {"pm_available_evidence": available}
            command = ("const R=" + json.dumps(data) + ";const H={available:true};"
                       "function el(tag,cls,text){return {tag,cls,text}};function append(node,...children){node.push(...children);return node};\n"
                       + helpers + "\nconst output=[];statusDownloads(output);console.log(JSON.stringify(output.map(row=>row.href).filter(Boolean)));\n")
            result = subprocess.run(["node"], input=command, text=True, encoding="utf-8", capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), expected)

    @unittest.skipUnless(shutil.which("node"), "Node is required for dynamic criterion-download validation")
    def test_pm_criterion_and_policy_downloads_respect_copied_evidence(self):
        parsed = Document(render_pm_dashboard(report(), pm_export()))
        script = next(s["text"] for s in parsed.scripts if s["attrs"].get("type") != "application/json")
        functions = []
        for name in ("statusDownloads", "pmEvidenceAvailable"):
            match = re.search(r"function " + name + r"\([^\n]*\)\{[\s\S]*?\n\}", script)
            self.assertIsNotNone(match)
            functions.append(match.group(0))
        command = ("const R={pm_available_evidence:['device_criterion_quality.json']};"
                   "const H={available:true,criteria_evidence:{available:true},criteria_policy:{historical_policy_confirmed:true}};"
                   "function el(tag,cls,text){return {tag,cls,text}};function append(node,...children){node.push(...children);return node};\n"
                   + "\n".join(functions) + "\nconst output=[];statusDownloads(output);console.log(JSON.stringify(output.map(row=>row.href).filter(Boolean)));\n")
        result = subprocess.run([shutil.which("node")], input=command, text=True, encoding="utf-8", capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), ["device_criterion_quality.json"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for replay-download validation")
    def test_pm_replay_downloads_only_offer_copied_artifacts(self):
        parsed = Document(render_pm_dashboard(report(), pm_export()))
        script = next(s["text"] for s in parsed.scripts if s["attrs"].get("type") != "application/json")
        functions = []
        for name in ("statusDownloads", "pmEvidenceAvailable"):
            match = re.search(r"function " + name + r"\([^\n]*\)\{[\s\S]*?\n\}", script)
            self.assertIsNotNone(match)
            functions.append(match.group(0))
        command = ("const R={pm_available_evidence:['health_consecutive_replay_quality.json']};"
                   "const H={available:true,consecutive_replay:{available:true}};"
                   "function el(tag,cls,text){return {tag,cls,text}};function append(node,...children){node.push(...children);return node};\n"
                   + "\n".join(functions) + "\nconst output=[];statusDownloads(output);console.log(JSON.stringify(output.map(row=>row.href).filter(Boolean)));\n")
        result = subprocess.run([shutil.which("node")], input=command, text=True, encoding="utf-8", capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), ["health_consecutive_replay_quality.json"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript syntax validation")
    def test_pm_javascript_remains_valid_with_all_context_views(self):
        document = Document(render_pm_dashboard(report(), pm_export()))
        script = next(s["text"] for s in document.scripts if s["attrs"].get("type") != "application/json")
        result = subprocess.run(["node", "--check"], input=script, text=True, encoding="utf-8", capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node is required for saved-page initialization validation")
    def test_rendered_pages_initialize_status_replay_and_pm_groups_together(self):
        source = report()
        source["mongodb_comparison"] = mongo_comparison()
        source["ai_summary"] = ai_summary()
        source["pm_available_evidence"] = ["mongodb_comparison.csv", "mongodb_comparison.json", "ai_summary.md", "ai_summary.metadata.json", "ai_summary.facts.json"]
        row = {"device_id": "device-1", "previous_status": "WARNING", "current_status": "ERROR",
               "change_kind": "observed_change", "logged_at_utc": "2026-12-28T01:00:00Z",
               "evidence": {"replay": {"status": "likely", "likely_contributors": [],
                                         "possible_contributors": [], "criteria": []}}}
        source["device_status_history"] = {
            "available": True, "state_changes": [row], "latest_by_device": {"device-1": row},
            "quality": {"export_status": "complete"},
            "consecutive_replay": {"available": True, "policy_version": 14},
        }
        # Execute the actual emitted IIFE. Syntax-only and isolated replay-helper checks
        # do not detect missing helpers in the assembled saved page's lexical scope.
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
class Element {
 constructor(tag,attrs={}){this.tagName=tag;this.nodeType=tag==='#text'?3:1;this.children=[];this.style={};this.dataset={};this.attributes={...attrs};this.className=attrs.class||'';this.value=attrs.value||'';this.checked=Object.hasOwn(attrs,'checked');this.hidden=Object.hasOwn(attrs,'hidden');this._text='';this.events={};this.classList={add:(...names)=>{this.className=[...new Set([...this.className.split(/\s+/),...names])].filter(Boolean).join(' ')}};for(const [name,value] of Object.entries(attrs)){if(name.startsWith('data-'))this.dataset[name.slice(5).replace(/-([a-z])/g,(_,v)=>v.toUpperCase())]=value}}
 append(...nodes){this.children.push(...nodes)}
 prepend(...nodes){this.children.unshift(...nodes)}
 replaceChildren(...nodes){this._text='';this.children=[...nodes]}
 set textContent(value){this._text=String(value);this.children=[]}
 get textContent(){return this._text+this.children.map(node=>node.textContent||'').join('')}
 setAttribute(name,value){this.attributes[name]=String(value)}
 removeAttribute(name){delete this.attributes[name]}
 addEventListener(name,handler){this.events[name]=handler}
 querySelectorAll(){return []}
 querySelector(){return null}
}
const nodes=new Map(input.tags.filter(([,attrs])=>attrs.id).map(([tag,attrs])=>[attrs.id,new Element(tag,attrs)]));
nodes.get('report-data').textContent=JSON.stringify(input.report);
const main=new Element('main'),document={getElementById:id=>nodes.get(id)||null,createElement:tag=>new Element(tag),createElementNS:(_,tag)=>new Element(tag),createDocumentFragment:()=>new Element('#fragment'),createTextNode:value=>{const n=new Element('#text');n.textContent=value;return n},querySelector:selector=>selector==='main'?main:null,querySelectorAll:()=>[]};
vm.runInNewContext(input.script,{document,window:{scrollTo(){},print(){}},Intl,console},{timeout:5000});
const errors=main.children.filter(node=>node.className.split(/\s+/).includes('js-error')).map(node=>node.textContent);
process.stdout.write(JSON.stringify({errors,replay:nodes.get('status-policy-summary').textContent,status:nodes.get('status-record-count').textContent,pmCount:nodes.get('pm-catalog-count')?.textContent,groupTree:nodes.get('pm-group-tree')?.textContent,mongoCount:nodes.get('pm-mongo-count')?.textContent,mongoTable:nodes.get('pm-mongo-table')?.textContent,inventoryOptions:nodes.get('pm-inventory-filter')?.children.map(node=>({value:node.value,label:node.textContent})),aiText:nodes.get('workspace-ai-text')?.textContent,aiSource:nodes.get('workspace-ai-source')?.textContent,aiDownloads:nodes.get('workspace-ai-downloads')?.children.map(node=>node.href),live:nodes.get('live').textContent}));
"""
        for audience in ("customer", "pm", "rd"):
            with self.subTest(audience=audience):
                renderer = {"customer": lambda: render_dashboard(source), "pm": lambda: render_pm_dashboard(source, grouped_export()),
                            "rd": lambda: render_rd_dashboard(source, grouped_export())}[audience]
                parsed = Document(renderer())
                script = next(s["text"] for s in parsed.scripts if s["attrs"].get("type") != "application/json")
                data = json.loads(next(s["text"] for s in parsed.scripts if s["attrs"].get("id") == "report-data"))
                result = subprocess.run([shutil.which("node"), "-e", command],
                                        input=json.dumps({"script": script, "report": data, "tags": parsed.tags}),
                                        text=True, encoding="utf-8", capture_output=True, check=True)
                actual = json.loads(result.stdout)
                self.assertEqual(actual["errors"], [])
                self.assertIn("Observed-sequence replay", actual["replay"])
                self.assertIn("1 WARNING/ERROR changes", actual["replay"])
                self.assertIn("1Likely contributors0Possible contributors", actual["replay"])
                self.assertIn("1", actual["status"])
                if audience in {"pm", "rd"}:
                    self.assertIn("3 of 3 device files", actual["pmCount"])
                    self.assertIn("Empty store", actual["groupTree"])
                    self.assertIn("5 of 5 device comparisons", actual["mongoCount"])
                    self.assertIn("MongoDB dynamic not observed", actual["mongoTable"])
                    self.assertIn("-500 s", actual["mongoTable"])
                    self.assertEqual(next(option["value"] for option in actual["inventoryOptions"] if "unenrolled" in option["label"].lower()), "not_in_current_sql")
                    self.assertEqual(actual["inventoryOptions"][0], {"value": "", "label": "All devices (3)"})
                    self.assertEqual(actual["aiText"], source["ai_summary"]["text"])
                    self.assertIn(source["ai_summary"]["model"], actual["aiSource"])
                    self.assertIn(source["ai_summary"]["facts_sha256"], actual["aiSource"])
                    self.assertEqual(actual["aiDownloads"], ["ai_summary.md", "ai_summary.metadata.json", "ai_summary.facts.json"])
                    self.assertEqual(actual["live"], ("overview" if audience == "rd" else "pmraw") + " section opened")




def grouped_export() -> dict:
    catalog = pm_export()
    catalog['devices'][0].update(group_ids=[3], group_names=['Store'], group_paths=['MAIN / Region / Store'],
        group_name='Store', inventory_status='present_in_current_sql', current_sql_present=True,
        metadata_source={'group_name': {'kind':'sql_current', 'source':'metadata/sql_inventory.json',
                                      'observed_at_utc':'2026-12-30T00:00:00Z'}})
    catalog['devices'][1].update(group_ids=[], group_names=[], group_paths=[], group_name='',
        historical_group_name='Previous Region', inventory_status='not_in_current_sql', current_sql_present=False)
    third = dict(catalog['devices'][0], device_id='device-3', relative_path='raw_dynamic_data/devices/device-3.csv',
                 file_name='device-3.csv', record_count=4, group_ids=[4], group_paths=['MAIN / Store'])
    catalog['devices'].append(third)
    catalog.update(device_count=3, total_records=29)
    catalog['group_hierarchy'] = {
        'available':True, 'scope':'current', 'source':'sql', 'snapshot_id':'sql-snapshot-1',
        'observed_at_utc':'2026-12-30T00:00:00Z', 'roots':[1], 'not_in_current_sql_count':1,
        'groups':[
            {'group_id':1,'group_name':'MAIN','parent_group_ids':[], 'paths':['MAIN'], 'hierarchy_status':'valid','raw_device_count':0,'raw_descendant_device_count':2,'sql_device_count':0},
            {'group_id':2,'group_name':'Region','parent_group_ids':[1], 'paths':['MAIN / Region'],'hierarchy_status':'valid','raw_device_count':0,'sql_device_count':0},
            {'group_id':3,'group_name':'Store','parent_group_ids':[2], 'paths':['MAIN / Region / Store'],'hierarchy_status':'valid','raw_device_count':1,'sql_device_count':1},
            {'group_id':4,'group_name':'Store','parent_group_ids':[1], 'paths':['MAIN / Store'],'hierarchy_status':'valid','raw_device_count':1,'sql_device_count':1},
            {'group_id':5,'group_name':'Empty store','parent_group_ids':[1], 'paths':['MAIN / Empty store'],'hierarchy_status':'valid','raw_device_count':0,'sql_device_count':2},
            {'group_id':6,'group_name':'Cycle A','parent_group_ids':[7], 'paths':[],'hierarchy_status':'cycle','raw_device_count':0,'sql_device_count':0},
            {'group_id':7,'group_name':'Cycle B','parent_group_ids':[6], 'paths':[],'hierarchy_status':'cycle','raw_device_count':0,'sql_device_count':0},
        ],
        'edges':[{'parent_group_id':a,'child_group_id':b} for a,b in [(1,2),(2,3),(1,4),(1,5),(6,7),(7,6)]],
        'warnings':['Cycle branches need review.'],
    }
    return catalog


def mongo_comparison() -> dict:
    metrics = {"cpu_usage": 20, "cpu_temperature": 38.5, "uptime_seconds": 1000,
               "peripheral_count": 2, "peripheral_error_count": 0,
               "peripheral_disconnected_count": 0, "peripheral_unknown_count": 0,
               "peripheral_healthy_count": 2}
    statuses = ["mongo_newer_observation", "mongo_dynamic_not_observed", "same_observation_timestamp",
                "export_dynamic_not_observed", "mongo_older_observation"]
    rows = []
    for index, status in enumerate(statuses, 1):
        row = {"device_id": f"device-{index}", "status": status, "changed_fields": [],
               "export_logged_at_utc": None if index == 4 else "2026-12-28T01:00:00Z",
               "mongodb_lastupdate_utc": (None if index == 2 else "2026-12-28T01:00:00Z" if index == 3
                                          else "2026-12-27T01:00:00Z" if index == 5 else "2026-12-30T02:00:00Z")}
        for key, value in metrics.items():
            before, after = (None if index == 4 else value), (None if index == 2 else value)
            if index == 1 and key == "uptime_seconds":
                after = 500
            if index == 5 and key == "cpu_temperature":
                after = 40.5
            row["export_" + key], row["mongo_" + key] = before, after
            row[key + "_delta"] = after - before if before is not None and after is not None else None
            if before is not None and after is not None and before != after:
                row["changed_fields"].append(key)
        rows.append(row)
    return {"available": True, "customer_identity": "example", "snapshot_id": "mongo-snapshot-1",
            "observed_at_utc": "2026-12-30T03:00:00Z", "scope": "Latest stored values only; no reconstructed history.",
            "export_run_id": "run-1", "device_count": len(rows), "devices": rows,
            "summary": {**{status: 1 for status in statuses}, "devices_with_comparable_metrics": 3,
                        "devices_with_metric_differences": 2},
            "limitations": ["Missing MongoDB documents do not establish unenrollment."]}


class SqlGroupDashboardTests(unittest.TestCase):
    def test_context_filters_have_separate_labels_instead_of_nested_controls(self):
        class Labels(HTMLParser):
            def __init__(self):
                super().__init__()
                self.stack, self.controls, self.nested = [], [], 0

            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if tag == "label":
                    self.nested += bool(self.stack)
                    controls = []
                    self.controls.append(controls)
                    self.stack.append(controls)
                elif tag in {"input", "select"} and self.stack:
                    self.stack[-1].append(values.get("id"))

            def handle_endtag(self, tag):
                if tag == "label" and self.stack:
                    self.stack.pop()

        labels = Labels()
        labels.feed(render_pm_dashboard(report(), grouped_export()))
        self.assertEqual(labels.nested, 0, "Nested labels combine independent filters into an oversized mobile item")
        expected = ["group-filter", "pm-context-inventory-filter", "pm-context-descendants"]
        actual = [controls for controls in labels.controls if any(control in expected for control in controls)]
        self.assertEqual(actual, [[control] for control in expected])

    @unittest.skipUnless(shutil.which("node"), "Node is required for zero-count inventory category validation")
    def test_inventory_options_keep_zero_count_unenrolled_selectable_and_default_all_devices(self):
        from customer_statistic.dashboard import _PM_GROUP_SCRIPT

        catalog = embedded(render_pm_dashboard(report(), grouped_export()))["pm_raw_export"]
        for row in catalog["devices"]:
            row["inventory_status"] = "present_in_current_sql"
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const context={PM:input.catalog,PMD:input.catalog.devices,R:{},D:[],nf:String,el:(tag,cls,text)=>({tag,textContent:text}),clear:node=>{node.children=[];return node},append:(node,child)=>{node.children.push(child);return node}};
vm.runInNewContext(input.script,context);
const select={value:'',children:[]};context.pmSetupInventoryFilter(select);
const options=select.children,absent=options.find(option=>/unenrolled/i.test(option.textContent));
select.value=absent.value;const missing=context.pmCatalogRows(input.catalog.devices,{inventory:select.value}).length;
select.value='';const restored=context.pmCatalogRows(input.catalog.devices,{inventory:select.value}).length;
process.stdout.write(JSON.stringify({options,absent:absent.value,missing,restored}));
"""
        result = subprocess.run([shutil.which("node"), "-e", command],
                                input=json.dumps({"script": _PM_GROUP_SCRIPT, "catalog": catalog}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        actual = json.loads(result.stdout)
        self.assertEqual(actual["absent"], "not_in_current_sql")
        self.assertEqual(actual["missing"], 0)
        self.assertEqual(actual["restored"], 3)
        self.assertEqual([option["value"] for option in actual["options"]],
                         ["", "present", "not_in_current_sql", "present_unassigned", "sql_inventory_unavailable"])
        self.assertEqual(actual["options"][2]["textContent"], "Unenrolled / not in current SQL (0)")
        self.assertTrue(all(actual["options"][index]["textContent"].endswith("(0)") for index in (2, 3, 4)))

    def test_current_sql_tree_paths_and_unenrolled_files_remain_in_safe_catalog(self):
        catalog = grouped_export()
        html = render_pm_dashboard(report(), catalog)
        data = embedded(html)['pm_raw_export']
        self.assertEqual(data['device_count'], 3)
        self.assertEqual(len(data['devices']), 3)
        self.assertEqual(data['devices'][1]['inventory_status'], 'not_in_current_sql')
        self.assertEqual(data['devices'][1]['relative_path'], 'raw_dynamic_data/devices/device-2.csv')
        self.assertEqual(data['devices'][0]['group_paths'], ['MAIN / Region / Store'])
        self.assertEqual(data['devices'][0]['metadata_source']['group_name']['kind'], 'sql_current')
        self.assertEqual(data['group_hierarchy']['observed_at_utc'], '2026-12-30T00:00:00Z')
        self.assertIn('pm-group-tree', html)
        self.assertIn('id="pm-inventory-filter"', html)
        self.assertIn('id="pm-include-descendants"', html)
        self.assertIn('id="pm-context-inventory-filter"', html)
        self.assertIn('id="pm-context-descendants"', html)
        self.assertIn('does not reconstruct', html)
        self.assertIn('no unenrollment date is inferred', html)
        names=[row['group_name'] for row in data['group_hierarchy']['groups']]
        self.assertEqual(names.count('Store'), 2)
        self.assertIn('Empty store', names)

    def test_sql_group_names_are_data_and_connection_credentials_are_not_embedded(self):
        catalog = grouped_export()
        attack='</script><img src=x onerror="alert(1)"><script>window.stolen=1</script>'
        catalog['group_hierarchy']['groups'][0]['group_name']=attack
        catalog['group_hierarchy']['groups'][0]['paths']=[attack]
        catalog['group_hierarchy']['SQL_PASSWORD']='DO-NOT-EMBED-SQL-PASSWORD'
        catalog['group_hierarchy']['connection_string']='DO-NOT-EMBED-CONNECTION'
        catalog['devices'][0]['SQL_USERNAME']='DO-NOT-EMBED-SQL-USER'
        result=render_pm_dashboard(report(), catalog)
        self.assertEqual(len(Document(result).scripts), 2)
        self.assertNotIn(attack, result)
        self.assertEqual(embedded(result)['pm_raw_export']['group_hierarchy']['groups'][0]['group_name'],attack)
        for marker in ('DO-NOT-EMBED-SQL-PASSWORD','DO-NOT-EMBED-CONNECTION','DO-NOT-EMBED-SQL-USER'):
            self.assertNotIn(marker, result)

    def test_missing_or_invalid_sql_snapshot_does_not_claim_unenrollment(self):
        catalog=pm_export()
        data=embedded(render_pm_dashboard(report(), catalog))['pm_raw_export']
        self.assertFalse(data['group_hierarchy']['available'])
        self.assertEqual(len(data['devices']),2)
        self.assertTrue(all('inventory_status' not in row for row in data['devices']))
        catalog=grouped_export()
        catalog['group_hierarchy']['groups'][1]['group_id']=True
        data=embedded(render_pm_dashboard(report(),catalog))['pm_raw_export']
        self.assertTrue(data['available'])
        self.assertFalse(data['group_hierarchy']['available'])

    def test_non_pm_report_omits_sql_group_tree_and_catalog(self):
        source=report()
        source['pm_raw_export']=grouped_export()
        html=render_dashboard(source)
        self.assertNotIn('pm-group-tree',html)
        self.assertNotIn('pm-inventory-filter',html)
        self.assertNotIn('group_hierarchy',embedded(html))

    @unittest.skipUnless(shutil.which('node'),'Node is required for group-filter behavior validation')
    def test_group_filters_are_id_based_include_descendants_and_preserve_removed_devices(self):
        from customer_statistic.dashboard import _PM_GROUP_SCRIPT
        catalog=embedded(render_pm_dashboard(report(),grouped_export()))['pm_raw_export']
        command=r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const controls={'pm-context-descendants':{checked:true},'pm-context-inventory-filter':{value:''}};
const context={PM:input.catalog,PMD:input.catalog.devices,R:{pm_context_available:false},D:[],$:id=>controls[id]};
vm.runInNewContext(input.script,context);
const ids=opts=>context.pmCatalogRows(input.catalog.devices,opts).map(row=>row.device_id);
const output={all:ids({}),root:ids({selectedGroup:'group:1'}),region:ids({selectedGroup:'group:2'}),directRoot:ids({selectedGroup:'group:1',includeDescendants:false}),store3:ids({selectedGroup:'group:3'}),store4:ids({selectedGroup:'group:4'}),unenrolled:ids({inventory:'not_in_current_sql'}),present:ids({inventory:'present'}),pathSearch:ids({query:'MAIN / Region'}),cycle:[...context.pmGroupSet('group:6',true)],sqlSource:context.metadataProvenance(input.catalog.devices[0],'group_name').kind,contextParent:context.pmContextGroupMatches(input.catalog.devices[0],'group:1')};
controls['pm-context-descendants'].checked=false;output.contextDirect= context.pmContextGroupMatches(input.catalog.devices[0],'group:1');
controls['pm-context-inventory-filter'].value='not_in_current_sql';output.contextRemoved=context.pmContextInventoryMatches(input.catalog.devices[1]);
process.stdout.write(JSON.stringify(output));
"""
        result=subprocess.run([shutil.which('node'),'-e',command],input=json.dumps({'script':_PM_GROUP_SCRIPT,'catalog':catalog}),text=True,encoding='utf-8',capture_output=True,check=True)
        data=json.loads(result.stdout)
        self.assertEqual(data['all'],['device-1','device-2','device-3'])
        self.assertEqual(data['root'],['device-1','device-3'])
        self.assertEqual(data['region'],['device-1'])
        self.assertEqual(data['directRoot'],[])
        self.assertEqual(data['store3'],['device-1'])
        self.assertEqual(data['store4'],['device-3'])
        self.assertEqual(data['unenrolled'],['device-2'])
        self.assertEqual(data['present'],['device-1','device-3'])
        self.assertEqual(data['pathSearch'],['device-1'])
        self.assertEqual(set(data['cycle']),{6,7})
        self.assertEqual(data['sqlSource'],'sql_current')
        self.assertTrue(data['contextParent'])
        self.assertFalse(data['contextDirect'])
        self.assertTrue(data['contextRemoved'])

    @unittest.skipUnless(shutil.which('node'),'Node is required for missing-SQL filter validation')
    def test_unavailable_sql_keeps_every_device_unknown_instead_of_unenrolled(self):
        from customer_statistic.dashboard import _PM_GROUP_SCRIPT
        catalog=embedded(render_pm_dashboard(report(),pm_export()))['pm_raw_export']
        command="const vm=require('node:vm'),fs=require('node:fs'),i=JSON.parse(fs.readFileSync(0,'utf8')),c={PM:i.catalog,PMD:i.catalog.devices,R:{pm_context_available:false},D:[]};vm.runInNewContext(i.script,c);console.log(JSON.stringify({all:c.pmCatalogRows(i.catalog.devices,{}).length,unknown:c.pmCatalogRows(i.catalog.devices,{inventory:'sql_inventory_unavailable'}).length,unenrolled:c.pmCatalogRows(i.catalog.devices,{inventory:'not_in_current_sql'}).length}));"
        result=subprocess.run([shutil.which('node'),'-e',command],input=json.dumps({'script':_PM_GROUP_SCRIPT,'catalog':catalog}),text=True,encoding='utf-8',capture_output=True,check=True)
        self.assertEqual(json.loads(result.stdout),{'all':2,'unknown':2,'unenrolled':0})

    @unittest.skipUnless(shutil.which('node'),'Node is required for SQL group-download validation')
    def test_group_downloads_are_local_allowlisted_and_need_actual_evidence(self):
        from customer_statistic.dashboard import _PM_GROUP_SCRIPT
        catalog=embedded(render_pm_dashboard(report(),grouped_export()))['pm_raw_export']
        command="const vm=require('node:vm'),fs=require('node:fs'),i=JSON.parse(fs.readFileSync(0,'utf8')),c={PM:i.catalog,PMD:i.catalog.devices,R:{pm_available_evidence:['groups.csv','group_hierarchy.json']},el:()=>({})};vm.runInNewContext(i.script,c);console.log(JSON.stringify({groups:c.pmGroupDownload('groups.csv','groups')?.href,hierarchy:c.pmGroupDownload('group_hierarchy.json','hierarchy')?.href,missing:c.pmGroupDownload('group_relationships.csv','missing'),external:c.pmGroupDownload('https://example.org/secret','bad')}));"
        result=subprocess.run([shutil.which('node'),'-e',command],input=json.dumps({'script':_PM_GROUP_SCRIPT,'catalog':catalog}),text=True,encoding='utf-8',capture_output=True,check=True)
        self.assertEqual(json.loads(result.stdout),{'groups':'groups.csv','hierarchy':'group_hierarchy.json','missing':None,'external':None})

class MongoComparisonDashboardTests(unittest.TestCase):
    def test_pm_comparison_is_whitelisted_and_keeps_all_observations_separate(self):
        source = report()
        comparison = mongo_comparison()
        comparison["raw_documents"] = {"connection_string": "DO-NOT-EMBED-URI"}
        comparison["summary"]["private_secret"] = "DO-NOT-EMBED-SUMMARY"
        comparison["devices"][0]["viperdata"] = {"password": "DO-NOT-EMBED-PAYLOAD"}
        comparison["devices"][0]["changed_fields"].append("DO-NOT-EMBED-FIELD")
        comparison["devices"][0]["mongo_cpu_usage"] = float("nan")
        source["mongodb_comparison"] = comparison
        html = render_pm_dashboard(source, grouped_export())
        data = embedded(html)
        saved = data["mongodb_comparison"]
        self.assertTrue(saved["available"])
        self.assertEqual(saved["device_count"], 5)
        self.assertEqual(saved["devices"][0]["uptime_seconds_delta"], -500)
        self.assertIsNone(saved["devices"][0]["mongo_cpu_usage"])
        self.assertEqual(saved["devices"][0]["changed_fields"], ["uptime_seconds"])
        self.assertEqual(data["pm_raw_export"]["device_count"], 3)
        for private in ("DO-NOT-EMBED-URI", "DO-NOT-EMBED-SUMMARY", "DO-NOT-EMBED-PAYLOAD", "DO-NOT-EMBED-FIELD"):
            self.assertNotIn(private, html)
        self.assertIn('id="pm-mongo-panel"', html)
        self.assertIn("A decrease alone does not prove a reboot", html)
        self.assertIn("Missing MongoDB data does not establish unenrollment", html)
        self.assertEqual(saved["observed_at_utc"], "2026-12-30T03:00:00Z")
        self.assertEqual(data["pm_raw_export"]["end_utc"], "2026-12-29T00:00:00Z")

    def test_untrusted_comparison_text_cannot_escape_data_or_markup(self):
        source = report()
        attack = '</script><img src=x onerror="alert(1)">'
        source["mongodb_comparison"] = mongo_comparison()
        source["mongodb_comparison"]["snapshot_id"] = attack
        source["mongodb_comparison"]["limitations"].append(attack)
        html = render_pm_dashboard(source, pm_export())
        self.assertNotIn(attack, html)
        self.assertEqual(len(Document(html).scripts), 2)
        self.assertEqual(embedded(html)["mongodb_comparison"]["snapshot_id"], attack)
        ordinary = render_dashboard(source)
        self.assertNotIn('id="pm-mongo-panel"', ordinary)
        self.assertNotIn("mongodb_comparison", embedded(ordinary))

    def test_missing_stale_or_mismatched_comparison_fails_closed(self):
        for change in (None, {"available": False, "note": "Saved comparison changed. Run sync-mongodb."},
                       {"export_run_id": "another-run"}, {"customer_identity": "another-customer"},
                       {"device_count": 100}, {"devices": []}):
            with self.subTest(change=change):
                source = report()
                comparison = mongo_comparison()
                if change is None:
                    source.pop("mongodb_comparison", None)
                else:
                    comparison.update(change)
                    source["mongodb_comparison"] = comparison
                saved = embedded(render_pm_dashboard(source, pm_export()))["mongodb_comparison"]
                self.assertFalse(saved["available"])
                self.assertIn("sync-mongodb", saved["note"])
                self.assertNotIn("devices", saved)

    @unittest.skipUnless(shutil.which("node"), "Node is required for MongoDB comparison behavior validation")
    def test_comparison_filters_and_downloads_preserve_missing_observations(self):
        from customer_statistic.dashboard import _PM_MONGO_SCRIPT

        source = report()
        source["mongodb_comparison"] = mongo_comparison()
        source["pm_available_evidence"] = ["mongodb_comparison.csv", "https://example.org/leak.json"]
        source["pm_context_available"] = False
        data = embedded(render_pm_dashboard(source, grouped_export()))
        self.assertEqual(data["pm_available_evidence"], ["mongodb_comparison.csv"])
        command = r"""
const fs=require('node:fs'),vm=require('node:vm'),input=JSON.parse(fs.readFileSync(0,'utf8'));
const context={R:input.data,PMD:input.data.pm_raw_export.devices,D:[],num:value=>typeof value==='number'&&Number.isFinite(value),nf:String,pmGroupPaths:row=>row.group_paths||[],el:()=>({})};
vm.runInNewContext(input.script,context);
const rows=input.data.mongodb_comparison.devices,select=options=>context.pmMongoRows(rows,options).map(row=>row.device_id);
process.stdout.write(JSON.stringify({all:select({}),differences:select({change:'differences'}),unchanged:select({change:'unchanged'}),missing:select({change:'missing'}),path:select({query:'MAIN / Region'}),newer:select({status:'mongo_newer_observation'}),absent:select({query:'device-4'}),negativeRuntime:context.pmMongoNumber(-500,'s',true),missingValue:context.pmMongoNumber(null,'s'),csv:context.pmMongoDownload('mongodb_comparison.csv','CSV')?.href,json:context.pmMongoDownload('mongodb_comparison.json','JSON'),external:context.pmMongoDownload('https://example.org/leak.json','bad'),traversal:context.pmMongoDownload('../mongodb_comparison.csv','bad')}));
"""
        result = subprocess.run([shutil.which("node"), "-e", command],
                                input=json.dumps({"script": _PM_MONGO_SCRIPT, "data": data}),
                                text=True, encoding="utf-8", capture_output=True, check=True)
        actual = json.loads(result.stdout)
        self.assertEqual(actual["all"], [f"device-{index}" for index in range(1, 6)])
        self.assertEqual(actual["differences"], ["device-1", "device-5"])
        self.assertEqual(actual["unchanged"], ["device-3"])
        self.assertEqual(actual["missing"], ["device-2", "device-4"])
        self.assertEqual(actual["path"], ["device-1"])
        self.assertEqual(actual["newer"], ["device-1"])
        self.assertEqual(actual["absent"], ["device-4"])
        self.assertEqual(actual["negativeRuntime"], "-500 s")
        self.assertEqual(actual["missingValue"], "Not observed")
        self.assertEqual(actual["csv"], "mongodb_comparison.csv")
        self.assertTrue(all(actual[key] is None for key in ("json", "external", "traversal")))


if __name__ == "__main__":
    unittest.main()
