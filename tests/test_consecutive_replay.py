import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.consecutive_replay import replay_consecutive_history

UTC = timezone.utc


class ConsecutiveReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "metadata").mkdir()
        (self.root / "raw" / "run").mkdir(parents=True)
        self.start = datetime(2026, 11, 29, tzinfo=UTC)
        self.end = self.start+timedelta(days=30)
        self.first = self.start+timedelta(hours=1)
        self.device = "device-target"
        self.rules = [self.rule("diskUtilization", "ASCENDING", 80, 90, 1),
            self.rule("cpuUtilization", "ASCENDING", 80, 90, 5),
            self.rule("memoryUtilization", "ASCENDING", 80, 90, 5),
            self.rule("cpuTemperature", "ASCENDING", 80, 90, 5),
            self.rule("batteryPercentage", "DESCENDING", 50, 20, 1),
            self.rule("peripheral", "FLAT", 0, 0, 1),
            self.rule("installationPlaylist", "FLAT", 0, 0, 1, False),
            self.rule("installApplicationStatus", "FLAT", 0, 0, 1)]
        self.write_policy()

    def rule(self, name, mode, warning, error, consecutive, enabled=True):
        return {"criteriaType": name, "compareType": mode, "boundWarning": warning, "boundError": error, "consecutive": consecutive, "enable": enabled}

    def write_policy(self):
        path = self.root / "metadata" / "criteria_template.json"
        path.write_text(json.dumps({"version": "14", "id": "template", "ignoreDisconnect": False, "device": self.rules}), encoding="utf-8")
        provenance = {"customer_identity": "target", "historical_policy_confirmed": True, "confirmed_start_utc": self.start.isoformat(), "confirmed_end_utc": self.end.isoformat(), "confirmation_source": "user confirmation", "template_version": "14", "template_id": "template", "criteria_template_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        (self.root / "metadata" / "criteria_template_provenance.json").write_text(json.dumps(provenance), encoding="utf-8")

    def metric(self, index, *, minutes=None, operation=None, weight=1, **overrides):
        stamp = self.first+timedelta(minutes=index*5 if minutes is None else minutes)
        operation = operation or "operation-"+str(index)
        return {"time": stamp, "device_id": self.device, "operation_id": operation, "item_count": weight,
                "metrics": {"diskUtilization": 20, "cpuUtilization": 20, "memoryUtilization": 20, "cpuTemperature": 30, "batteryUtilization": 100, "peripheral": 1, **overrides},
                "source_ref": {"path": "status/run/rows.jsonl", "line_number": index+1, "event_id": 2000, "operation_id": operation}}

    def raw(self, metric):
        return {"logged_at_utc": (metric["time"]-timedelta(seconds=1)).isoformat(), "device_timestamp_utc": "1990-01-01T00:00:00Z", "data_type": 1, "device_id": self.device, "customer_identity": "target", "operation_id": metric["operation_id"], "item_count": metric.get("item_count", 1), "dynamic_data": {"cpu": {"usageInPercent": 0, "coreTempInCelc": [999]}}}

    def aggregate(self, metric, status, previous="GOOD", kind="analysis_conclusion"):
        return {"device_id": self.device, "logged_at_utc": (metric["time"]+timedelta(milliseconds=1)).isoformat(), "operation_id": metric["operation_id"], "current_status": status, "previous_status": previous, "source_kind": kind,
                "evidence": {"cause_basis": "correlated_metrics_only", "correlated_metric_source_ref": metric["source_ref"]}}

    def history(self, metrics, statuses):
        initial = {"device_id": self.device, "logged_at_utc": (self.first-timedelta(minutes=1)).isoformat(), "operation_id": "initial", "current_status": "GOOD", "previous_status": None, "source_kind": "analysis_conclusion", "evidence": {"cause_basis": "not_recorded"}}
        observations, changes, previous = [initial], [], "GOOD"
        for metric, status in zip(metrics, statuses):
            row = self.aggregate(metric, status, previous)
            observations.append(row)
            if status != previous:
                changes.append(row)
            previous = status
        return {"available": True, "observations": observations, "state_changes": changes, "initial_observations": [initial], "latest_by_device": {self.device: observations[-1]}, "quality": {"export_status": "complete"}}

    def run_replay(self, metrics, history, raws=None):
        raws = [self.raw(metric) for metric in metrics] if raws is None else raws
        path = self.root / "raw" / "run" / "dynamic.jsonl"
        path.write_text("".join(json.dumps(row)+"\n" for row in raws), encoding="utf-8")
        manifest = {"customer_identity": "target", "run_id": "run", "app_insights_app_id": "app", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "status": "complete", "slices": {"one": {"status": "complete", "start_utc": self.start.isoformat(), "end_utc": self.end.isoformat(), "path": "raw/run/dynamic.jsonl", "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "row_count": len(raws)}}}
        (self.root / "export_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        before = [(row["logged_at_utc"], row["current_status"], row.get("previous_status"), row["evidence"].get("cause_basis")) for row in history["observations"]]
        result = replay_consecutive_history(self.root, history, "target", self.start, self.end, metric_events=metrics)
        after = [(row["logged_at_utc"], row["current_status"], row.get("previous_status"), row["evidence"].get("cause_basis")) for row in result["observations"]]
        self.assertEqual(before, after)
        return result

    def cpu(self, replay):
        return next(row for row in replay["criteria"] if row["criterion_type"] == "cpuUtilization")

    def test_full_retained_history_counts_warning_error_continuity_and_uses_backend_values(self):
        metrics = [self.metric(i, cpuUtilization=value) for i, value in enumerate((81, 95, 82, 96, 94))]
        result = self.run_replay(metrics, self.history(metrics, ["GOOD"]*4+["ERROR"]))
        replay = result["state_changes"][-1]["evidence"]["replay"]
        cpu = self.cpu(replay)
        self.assertEqual(cpu["modeled_occurrence"], 5)
        self.assertEqual(cpu["contiguous_observed_run"], 5)
        self.assertEqual(cpu["previous_criterion_status"], "ERROR")
        self.assertEqual([point["criterion_status"] for point in cpu["sequence_evidence"]], ["WARNING", "ERROR", "WARNING", "ERROR", "ERROR"])
        self.assertEqual(replay["status"], "likely")
        self.assertEqual(cpu["integer_value"], 94)
        self.assertTrue(replay["matches_recorded"])

    def test_weighted_sample_demotes_five_check_run_but_does_not_rewrite_backend_counter(self):
        metrics = [self.metric(i, cpuUtilization=95, weight=6 if i == 2 else 1) for i in range(5)]
        result = self.run_replay(metrics, self.history(metrics, ["GOOD"]*4+["ERROR"]))
        replay = result["state_changes"][-1]["evidence"]["replay"]
        self.assertEqual(self.cpu(replay)["modeled_occurrence"], 5)
        self.assertEqual(replay["status"], "possible")
        self.assertLess(self.cpu(replay)["contiguous_observed_run"], 5)

    def test_gap_does_not_reset_modeled_source_counter_but_breaks_observed_continuity(self):
        metrics = [self.metric(i, minutes=minute, cpuUtilization=95) for i, minute in enumerate((0, 5, 20, 25, 30))]
        result = self.run_replay(metrics, self.history(metrics, ["GOOD"]*4+["ERROR"]))
        replay = result["state_changes"][-1]["evidence"]["replay"]
        self.assertEqual(self.cpu(replay)["modeled_occurrence"], 5)
        self.assertEqual(self.cpu(replay)["contiguous_observed_run"], 3)
        self.assertEqual(replay["status"], "possible")
        self.assertEqual(result["consecutive_replay"]["quality"]["gap_threshold_minutes"], 7.5)

    def test_fresh_n1_peripheral_qualifies_despite_prior_gap_and_sampling(self):
        metrics = [self.metric(0), self.metric(1, minutes=30, peripheral=-1, weight=6)]
        result = self.run_replay(metrics, self.history(metrics, ["GOOD", "ERROR"]))
        replay = result["state_changes"][-1]["evidence"]["replay"]
        self.assertEqual(replay["status"], "likely")
        peripheral = next(row for row in replay["likely_contributors"] if row["criterion_type"] == "peripheral")
        self.assertEqual(peripheral["modeled_occurrence"], 1)
        self.assertEqual(peripheral["qualification_basis"], "fresh_single_check")

    def test_missing_raw_health_check_is_acceptance_unknown_and_does_not_increment_counter(self):
        metrics = [self.metric(i, cpuUtilization=95) for i in range(5)]
        extra = self.raw(self.metric(99, minutes=7, operation="unverified-input"))
        result = self.run_replay(metrics, self.history(metrics, ["GOOD"]*4+["ERROR"]), [*[self.raw(metric) for metric in metrics], extra])
        replay = result["state_changes"][-1]["evidence"]["replay"]
        self.assertEqual(self.cpu(replay)["modeled_occurrence"], 5)
        self.assertEqual(result["consecutive_replay"]["quality"]["raw_updates_without_verified_health_check"], 1)
        self.assertEqual(replay["status"], "possible")

    def test_plain_unknown_keeps_counter_and_next_update_bypasses_consecutive(self):
        metrics = [self.metric(0, cpuUtilization=95), self.metric(1, cpuUtilization=95)]
        history = self.history(metrics, ["GOOD", "ERROR"])
        unknown = {"device_id": self.device, "logged_at_utc": (self.first+timedelta(minutes=1)).isoformat(), "current_status": "UNKNOWN", "previous_status": "GOOD", "source_kind": "data_upsert", "evidence": {}}
        history["observations"].insert(2, unknown)
        result = self.run_replay(metrics, history)
        replay = result["state_changes"][-1]["evidence"]["replay"]
        cpu = self.cpu(replay)
        self.assertEqual(cpu["previous_criterion_status"], "ERROR")
        self.assertTrue(replay["previous_UNKNOWN_bypass"])
        self.assertEqual(replay["forced_first_criterion"], "cpuUtilization")
        self.assertEqual(cpu["modeled_occurrence"], 5)
        self.assertEqual(cpu["contiguous_observed_run"], 2)

    def test_explicit_expiry_resets_all_modeled_criteria_while_plain_unknown_does_not(self):
        metrics = [self.metric(0, cpuUtilization=95), self.metric(1, cpuUtilization=95)]
        history = self.history(metrics, ["GOOD", "ERROR"])
        reset = {"device_id": self.device, "logged_at_utc": (self.first+timedelta(minutes=1)).isoformat(), "current_status": "UNKNOWN", "source_kind": "expiry_reset", "evidence": {}}
        history["observations"].insert(2, reset)
        result = self.run_replay(metrics, history)
        cpu = self.cpu(result["state_changes"][-1]["evidence"]["replay"])
        self.assertEqual(cpu["previous_criterion_status"], "UNKNOWN")
        self.assertEqual(cpu["contiguous_observed_run"], 1)
        self.assertEqual(result["consecutive_replay"]["quality"]["recorded_expiry_reset_anchors"], 1)

    def test_initial_snapshot_does_not_invent_previous_unknown_bypass(self):
        metric = self.metric(0, cpuUtilization=95)
        row = self.aggregate(metric, "ERROR", previous=None)
        history = {"available": True, "observations": [row], "state_changes": [row], "quality": {"export_status": "complete"}}
        result = self.run_replay([metric], history)
        replay = result["state_changes"][0]["evidence"]["replay"]
        self.assertFalse(replay["previous_UNKNOWN_bypass"])
        self.assertEqual(self.cpu(replay)["modeled_occurrence"], 1)
        self.assertEqual(replay["status"], "unresolved")

    def test_same_operation_distinct_updates_join_raw_one_to_one(self):
        metrics = [self.metric(0, operation="shared", peripheral=1), self.metric(1, minutes=1, operation="shared", peripheral=-1)]
        result = self.run_replay(metrics, self.history(metrics, ["GOOD", "ERROR"]))
        quality = result["consecutive_replay"]["quality"]
        self.assertEqual(quality["metric_updates"], 2)
        self.assertEqual(quality["matched_raw_dynamic_updates"], 2)
        self.assertEqual(quality.get("raw_updates_without_verified_health_check", 0), 0)

    def test_exact_raw_and_metric_duplicates_are_not_two_checks_and_alias_target_reference_works(self):
        first = self.metric(0, peripheral=-1)
        duplicate = {**first, "source_ref": {**first["source_ref"], "line_number": 2}, "source_record_fingerprint": "identical-full-source"}
        first["source_record_fingerprint"] = "identical-full-source"
        history = self.history([duplicate], ["ERROR"])
        result = self.run_replay([first, duplicate], history, [self.raw(first), self.raw(first)])
        quality = result["consecutive_replay"]["quality"]
        self.assertEqual(quality["metric_updates"], 1)
        self.assertEqual(quality["duplicate_metric_records"], 1)
        self.assertEqual(quality["duplicate_raw_dynamic_records"], 1)
        self.assertEqual(quality.get("raw_updates_without_verified_health_check", 0), 0)
        replay = result["state_changes"][0]["evidence"]["replay"]
        self.assertIsNotNone(replay["metric_source_ref"])
        self.assertEqual(replay["status"], "possible")

    def test_model_log_severity_conflict_demotes_other_matching_criteria(self):
        metric = self.metric(0, diskUtilization=95, peripheral=2)
        result = self.run_replay([metric], self.history([metric], ["WARNING"]))
        replay = result["state_changes"][0]["evidence"]["replay"]
        self.assertEqual(replay["modeled_aggregate"], "ERROR")
        self.assertFalse(replay["matches_recorded"])
        self.assertEqual(replay["status"], "possible")
        self.assertIn("modeled_aggregate_differs_from_recorded", replay["coverage_flags"])

    def test_disabled_criterion_is_not_a_contributor_and_pending_assignment_is_not_cleared(self):
        self.rules[0]["enable"] = False
        self.write_policy()
        metric = self.metric(0, diskUtilization=95)
        result = self.run_replay([metric], self.history([metric], ["ERROR"]))
        replay = result["state_changes"][0]["evidence"]["replay"]
        self.assertEqual(replay["status"], "unresolved")
        self.assertFalse(any(row["criterion_type"] == "diskUtilization" for row in replay["likely_contributors"]+replay["possible_contributors"]))
        self.assertIn("installApplicationStatus", replay["unknown_stored_assignment_criteria"])

    def test_policy_edit_invalidates_replay_without_changing_recorded_state(self):
        metric = self.metric(0, peripheral=-1)
        path = self.root / "metadata" / "criteria_template.json"
        document = json.loads(path.read_text(encoding="utf-8")); document["device"][0]["boundError"] = 99
        path.write_text(json.dumps(document), encoding="utf-8")
        result = self.run_replay([metric], self.history([metric], ["ERROR"]))
        self.assertFalse(result["consecutive_replay"]["available"])
        self.assertEqual(result["state_changes"][0]["evidence"]["replay"]["status"], "unresolved")


if __name__ == "__main__":
    unittest.main()
