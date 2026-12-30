import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.criteria_evidence import assignment_category, compare_template_value, enrich_status_evidence, parse_criterion_event

UTC = timezone.utc


class CriteriaEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "metadata").mkdir()
        (self.root / "criteria" / "run").mkdir(parents=True)
        self.start = datetime(2026, 11, 29, tzinfo=UTC)
        self.end = self.start+timedelta(days=30)
        self.stamp = self.start+timedelta(days=1)
        self.device = "device-target"
        self.parent = {"customer_identity": "target", "run_id": "run-one", "app_insights_app_id": "app-one"}
        (self.root / "export_manifest.json").write_text(json.dumps(self.parent), encoding="utf-8")

    def rule(self, criterion, mode="FLAT", warning=0, error=0, consecutive=1, enabled=True):
        return {"criteriaType": criterion, "compareType": mode, "boundWarning": warning, "boundError": error, "consecutive": consecutive, "enable": enabled}

    def policy(self, version="14"):
        document = {"id": "template-id", "version": version, "ignoreDisconnect": False, "device": [
            self.rule("cpuUtilization", "ASCENDING", 80, 90, 5), self.rule("batteryPercentage", "DESCENDING", 50, 20),
            self.rule("peripheral"), self.rule("installationPlaylist", enabled=False), self.rule("installationProfile"),
            self.rule("installApplicationStatus"), self.rule("upgradeFirmwareStatus"), self.rule("installAgentStatus")]}
        path = self.root / "metadata" / "criteria_template.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        provenance = {"customer_identity": "target", "historical_policy_confirmed": True, "confirmed_start_utc": self.start.isoformat(), "confirmed_end_utc": self.end.isoformat(), "confirmation_source": "user confirmation", "template_version": version, "template_id": "template-id", "criteria_template_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        (self.root / "metadata" / "criteria_template_provenance.json").write_text(json.dumps(provenance), encoding="utf-8")

    def row(self, event=3000, seconds=-1, operation="trace-operation", **dimensions):
        return {"event_id": event, "record_kind": "criterion_source", "logged_at_utc": (self.stamp+timedelta(seconds=seconds)).isoformat(),
                "device_id": self.device, "customer_identity": "target", "recorded_customer_identity": "target", "operation_id": operation,
                "custom_dimensions": {"prop__deviceId": self.device, "prop__customerId": "target", **dimensions}, "raw_message": "preserved raw support log", "item_count": 1}

    def peripheral(self, status=-1):
        return self.row(Message=json.dumps([{"nodeId": "ESDPRT001", "status": status, "isOnline": status == 1, "message": "ASB_ERROR" if status == -1 else "Good", "model": "Printer|Model"}]))

    def history(self, metrics=None):
        initial = {"device_id": self.device, "logged_at_utc": (self.start+timedelta(minutes=1)).isoformat(), "operation_id": "initial-op", "current_status": "GOOD", "previous_status": None, "evidence": {"cause_basis": "not_recorded", "metrics": {}, "explanation": "Cause not recorded."}}
        changed = {"device_id": self.device, "logged_at_utc": self.stamp.isoformat(), "operation_id": "trace-operation", "current_status": "ERROR", "previous_status": "GOOD", "evidence": {"cause_basis": "correlated_metrics_only" if metrics else "not_recorded", "metrics": metrics or {}, "explanation": "Historical enabled criteria, thresholds and consecutive-occurrence state are unavailable."}}
        return {"observations": [initial, changed], "state_changes": [changed], "initial_observations": [initial], "latest_by_device": {self.device: changed}, "summary": {}, "quality": {"warnings": ["Historical enabled criteria, thresholds, previous criteria values and consecutive-occurrence counters are not available."]}, "limitations": ["Historical enabled criteria, thresholds, previous criteria values and consecutive-occurrence counters are not available."]}

    def run_enrichment(self, rows, history=None, **overrides):
        path = self.root / "criteria" / "run" / "one.jsonl"
        path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
        manifest = {"customer_identity": "target", "parent_run_id": "run-one", "app_insights_app_id": "app-one", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "status": "complete", "slices": {"one": {"status": "complete", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "path": "criteria/run/one.jsonl", "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "row_count": len(rows), "source_record_count": len(rows)}}}
        manifest.update(overrides)
        (self.root / "criteria_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return enrich_status_evidence(self.root, self.history() if history is None else history, "target", self.start, self.end)

    def test_assignment_numeric_categories_and_known_boundaries(self):
        values = {-1: "Invalid", 0: "Progress", 999: "Progress", 1000: "Success", 1999: "Success", 2000: "Failed", 2999: "Failed", 3000: "CancelledOrSkipped", 3999: "CancelledOrSkipped", 4000: "Reserved", 2147483647: "Reserved"}
        for value, expected in values.items():
            self.assertEqual(assignment_category(value), expected)
        self.assertEqual(assignment_category(True), "Invalid")
        self.assertEqual(assignment_category("1000.5"), "Invalid")

    def test_false_boolean_and_agent_2500_legacy_firmware_are_not_confused(self):
        legacy = parse_criterion_event(self.row(2500, value="false", assignPackage="firmware-file"))
        agent = parse_criterion_event(self.row(2500, dataType="210", status="2000", value="agent-version"))
        application = parse_criterion_event(self.row(2700, dataType="4", status="1001", value="app"))
        kiosk = parse_criterion_event(self.row(2700, dataType="310", status="2000", value="media"))
        self.assertEqual((legacy["criterion_type"], legacy["criterion_status"]), ("upgradeFirmwareStatus", "ERROR"))
        self.assertEqual(legacy["result_scope"], "package_item")
        self.assertEqual(agent["result_scope"], "package_item")
        self.assertEqual((agent["criterion_type"], agent["category"]), ("installAgentStatus", "Failed"))
        self.assertEqual(application["criterion_status"], "GOOD")
        self.assertIsNone(kiosk["criterion_type"])

    def test_profile_hardcoded_true_is_not_verified_command_success(self):
        parsed = parse_criterion_event(self.row(2200, value="true", assignPackage='["SET_VALUE"]'))
        self.assertEqual(parsed["criterion_status"], "GOOD")
        self.assertIn("hardcodes", parsed["interpretation"])
        self.assertIn("not verification", parsed["interpretation"])
        unexpected_false = parse_criterion_event(self.row(2200, value="false"))
        self.assertIsNone(unexpected_false["criterion_status"])

    def test_peripheral_numbered_chunks_preserve_literal_pipes_and_require_contiguous_numbers(self):
        text = json.dumps([{"nodeId": "ESDPRT001", "status": -1, "model": "Printer|Model", "detail": "x"*700}])
        parts = [text[index:index+40] for index in range(0, len(text), 40)]
        chunks = {"prop__Message"+str(index+1): part for index, part in reversed(list(enumerate(parts)))}
        parsed = parse_criterion_event(self.row(**chunks))
        self.assertEqual(parsed["criterion_status"], "ERROR")
        self.assertEqual(parsed["peripheral_items"][0]["model"], "Printer|Model")
        del chunks["prop__Message2"]
        with self.assertRaisesRegex(ValueError, "Missing peripheral"):
            parse_criterion_event(self.row(**chunks))

    def test_exact_compare_boundaries_truncation_and_unknown_sentinel(self):
        ascending = {"compare_type": "ASCENDING", "bound_warning": 80, "bound_error": 90}
        descending = {"compare_type": "DESCENDING", "bound_warning": 50, "bound_error": 20}
        flat = {"compare_type": "FLAT", "bound_warning": 0, "bound_error": 0}
        for value, expected in ((79.9, "GOOD"), (80, "WARNING"), (89.9, "WARNING"), (90, "ERROR"), (-1, "GOOD"), (-999, "UNKNOWN")):
            self.assertEqual(compare_template_value(value, ascending)[0], expected)
        for value, expected in ((51, "GOOD"), (50, "WARNING"), (21, "WARNING"), (20, "ERROR")):
            self.assertEqual(compare_template_value(value, descending)[0], expected)
        for value, expected in ((1, "GOOD"), (2, "WARNING"), (-1, "ERROR"), (0, "UNKNOWN")):
            self.assertEqual(compare_template_value(value, flat)[0], expected)

    def test_confirmed_policy_comparison_is_explained_with_actual_value_and_unknown_counter(self):
        self.policy()
        result = self.run_enrichment([], self.history({"cpuUtilization": 95, "peripheral": -1}))
        evidence = result["state_changes"][0]["evidence"]
        self.assertEqual(evidence["cause_basis"], "confirmed_template_comparison")
        cpu = next(row for row in evidence["template_comparisons"] if row["criterion_type"] == "cpuUtilization")
        self.assertEqual(cpu["comparison_result"], "ERROR")
        self.assertEqual(cpu["required_consecutive"], 5)
        self.assertFalse(cpu["counter_state_known"])
        self.assertIn("cpuUtilization=95", evidence["explanation"])
        self.assertIn("counter unknown", evidence["explanation"])
        self.assertFalse(any("Historical enabled criteria" in text for text in result["limitations"]))

    def test_disabled_playlist_result_is_preserved_but_never_attributed_as_enabled_cause(self):
        self.policy()
        result = self.run_enrichment([self.row(2300, value="false", assignPackage="playlist-op")])
        evidence = result["state_changes"][0]["evidence"]
        self.assertEqual(evidence["cause_basis"], "not_recorded")
        self.assertFalse(evidence["criterion_results"][0]["enabled"])
        self.assertFalse(evidence["criterion_results"][0]["eligible_for_aggregate"])
        self.assertEqual(evidence["criterion_results"][0]["criterion_status"], "ERROR")

    def test_strict_trace_operation_device_and_preceding_120_second_window(self):
        self.policy()
        for row, expected in ((self.peripheral(), 1), (self.row(Message='[]', seconds=-120), 1), (self.row(Message='[]', seconds=-121), 0), (self.row(Message='[]', seconds=1), 0), (self.row(Message='[]', operation="other-trace"), 0)):
            result = self.run_enrichment([row])
            self.assertEqual(len(result["state_changes"][0]["evidence"]["criterion_results"]), expected)

    def test_template_confirmation_is_pinned_to_hash_id_version_and_can_use_another_confirmed_version(self):
        self.policy()
        path = self.root / "metadata" / "criteria_template.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["device"][0]["boundError"] = 99
        path.write_text(json.dumps(document), encoding="utf-8")
        result = self.run_enrichment([], self.history({"cpuUtilization": 95}))
        self.assertFalse(result["criteria_policy"]["historical_policy_confirmed"])
        self.assertIn("criteria_template_sha256", result["criteria_policy"]["confirmation_binding_mismatches"])
        self.assertEqual(result["state_changes"][0]["evidence"]["template_comparisons"], [])
        self.policy(version="15")
        result = self.run_enrichment([], self.history({"cpuUtilization": 95}))
        self.assertTrue(result["criteria_policy"]["historical_policy_confirmed"])
        self.assertIn("Template 15", result["state_changes"][0]["evidence"]["explanation"])

    def test_no_last_successful_package_can_overwrite_a_failed_item_into_one_criterion_comparison(self):
        self.policy()
        rows = [self.row(2700, seconds=-2, dataType=4, status=2000, value="bad-app"), self.row(2700, seconds=-1, dataType=4, status=1000, value="good-app")]
        result = self.run_enrichment(rows)
        evidence = result["state_changes"][0]["evidence"]
        self.assertEqual([row["criterion_status"] for row in evidence["criterion_results"]], ["ERROR", "GOOD"])
        self.assertFalse(any(row["criterion_type"] == "installApplicationStatus" for row in evidence["template_comparisons"]))
        self.assertIn("Application package items reported ERROR, GOOD", evidence["explanation"])

    def test_stale_binding_and_foreign_dimension_identity_cannot_supply_evidence(self):
        self.policy()
        result = self.run_enrichment([self.peripheral()], parent_run_id="old-run")
        self.assertFalse(result["criteria_evidence"]["available"])
        self.assertEqual(result["state_changes"][0]["evidence"]["criterion_results"], [])
        row = self.peripheral()
        row["custom_dimensions"]["prop__customerId"] = "other"
        with self.assertRaisesRegex(ValueError, "dimension customer identity"):
            self.run_enrichment([row])

    def test_actual_event_counts_and_missing_assignment_coverage_do_not_clear_stored_criteria(self):
        self.policy()
        result = self.run_enrichment([self.peripheral(1)], self.history({"cpuUtilization": 30}))
        evidence = result["state_changes"][0]["evidence"]
        self.assertIn("No matching ERROR", evidence["explanation"])
        self.assertEqual(result["criteria_evidence"]["quality"]["event_id_counts"]["3000"], 1)
        self.assertEqual(result["criteria_evidence"]["quality"]["event_id_counts"]["2200"], 0)
        self.assertIn("installApplicationStatus", result["criteria_evidence"]["quality"]["assignment_coverage_unavailable"])
        self.assertEqual(result["state_changes"][0]["current_status"], "ERROR")
        for name in ("device_criterion_events.csv", "device_criterion_quality.json", "criteria_template_policy.json"):
            self.assertTrue((self.root / "publish" / name).exists())


if __name__ == "__main__":
    unittest.main()
