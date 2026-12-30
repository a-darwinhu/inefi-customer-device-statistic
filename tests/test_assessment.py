import unittest

from customer_statistic.assessment import TARGET_IDENTITY, assess_requirements


class RequirementAssessmentTests(unittest.TestCase):
    def base(self):
        return {
            "customer_identity": TARGET_IDENTITY, "export_status": "complete",
            "window": {"report_start_utc": "2026-12-22T00:00:00Z", "end_utc": "2026-12-29T00:00:00Z"},
            "summary": {"records_used": 100, "connection_records_used": 10, "connection_offline_episodes": 4,
                        "action_candidates": 2, "peripheral_fault_episodes": 2},
            "data_quality": {"devices_without_group_mapping": 1, "connection_intervals_with_conflicting_telemetry": 3},
            "rules": {"cpu_usage_threshold": None, "cpu_temperature_threshold": None},
            "devices": [{"device_id": "device-1", "report_samples": 10, "group_name": "",
                         "cpu_usage_samples": 10, "cpu_temperature_samples": 0,
                         "latest_peripheral_count": 0, "latest_peripheral_observed_utc": "2026-12-28T00:00:00Z",
                         "latest_peripheral_in_report_window": True,
                         "latest_peripheral_observation_status": "latest_record_valid"}],
        }

    def test_complete_export_is_not_complete_ticket(self):
        rows = {row["id"]: row for row in assess_requirements(self.base(), {"status": "complete", "non_dynamic_count": 500})}
        self.assertEqual(rows["weekly_dynamic"]["status"], "met")
        for key in ("target_groups", "static_data", "enrollment", "business_hours", "time_saved"):
            self.assertEqual(rows[key]["status"], "blocked")
        self.assertEqual(rows["connection_times"]["status"], "partial")
        self.assertIn("3 intervals", rows["connection_times"]["evidence"])
        self.assertNotIn("500 static", rows["static_data"]["evidence"])

    def test_no_temperature_readings_are_unavailable_not_success(self):
        rows = {row["id"]: row for row in assess_requirements(self.base())}
        self.assertEqual(rows["cpu_temperature"]["status"], "blocked")
        self.assertEqual(rows["cpu_usage"]["status"], "met")
        self.assertEqual(rows["peripheral_counts"]["status"], "met")

    def test_observed_group_mappings_do_not_prove_group_inventory_complete(self):
        result = self.base()
        result["devices"] = [{"group_name": name, "report_samples": 1} for name in ("Ely S0836", "Foss Island S0609")]
        rows = {row["id"]: row for row in assess_requirements(result)}
        self.assertEqual(rows["target_groups"]["status"], "partial")
        self.assertIn("complete device-to-group inventory", rows["target_groups"]["gap"])

    def test_another_customer_does_not_inherit_bm_ticket_requirements(self):
        result = self.base(); result["customer_identity"] = "another-customer"
        self.assertTrue(all(row["status"] == "not_applicable" for row in assess_requirements(result)))

    def test_stale_peripheral_count_is_partial_and_phase_two_is_not_a_blocker(self):
        result = self.base()
        result["devices"][0]["latest_peripheral_in_report_window"] = False
        rows = {row["id"]: row for row in assess_requirements(result)}
        self.assertEqual(rows["peripheral_counts"]["status"], "partial")
        self.assertEqual(rows["helpdesk_phase_two"]["status"], "not_applicable")

    def test_recorded_status_history_does_not_establish_unlogged_causes(self):
        result = self.base()
        result["device_status_history"] = {"available": True, "quality": {"export_status": "complete"},
            "summary": {"observations": 100, "state_changes": 3, "explicit_reason_changes": 0}}
        rows = {row["id"]: row for row in assess_requirements(result)}
        self.assertEqual(rows["recorded_health_changes"]["status"], "met")
        self.assertEqual(rows["recorded_health_causes"]["status"], "blocked")

    def test_confirmed_policy_and_criterion_results_improve_evidence_without_proving_exact_cause(self):
        result = self.base()
        result["device_status_history"] = {"criteria_policy": {"historical_policy_confirmed": True},
            "summary": {"explicit_reason_changes": 0, "recorded_criterion_result_changes": 2,
                        "confirmed_template_comparison_changes": 1}}
        row = {r["id"]: r for r in assess_requirements(result)}["recorded_health_causes"]
        self.assertEqual(row["status"], "partial")
        self.assertIn("2 have correlated recorded criterion evidence", row["evidence"])
        self.assertIn("Previous per-device criterion state and occurrence counters remain unknown", row["gap"])

    def test_replay_reports_likely_possible_and_unresolved_without_claiming_exact_causes(self):
        result = self.base()
        result["device_status_history"] = {"criteria_policy": {"historical_policy_confirmed": True},
            "consecutive_replay": {"available": True}, "state_changes": [
                {"current_status": "ERROR", "evidence": {"replay": {"status": "likely"}}},
                {"current_status": "WARNING", "evidence": {"replay": {"status": "possible"}}},
                {"current_status": "ERROR", "evidence": {"replay": {"status": "unresolved"}}},
                {"current_status": "GOOD", "evidence": {}}]}
        row = {r["id"]: r for r in assess_requirements(result)}["recorded_health_causes"]
        self.assertEqual(row["status"], "partial")
        self.assertIn("1 with likely contributors, 1 with possible contributors, 1 unresolved", row["evidence"])
        self.assertIn("not saved runtime counters", row["evidence"])
        self.assertIn("sampling and missing checks", row["gap"])

    def static_inventory(self, status="complete", observed="2026-12-28T00:00:00Z"):
        return {"available": True, "export_status": status, "records": 24,
                "devices": [{"device_id": "device-1", "has_static_snapshot": True,
                             "static_observed_at_utc": observed, "label": "POS", "model": "Actual Model",
                             "group_name": "", "enrolled_at_utc": ""}],
                "field_catalog": [{"field_path": "machineName", "records_present": 24},
                                  {"field_path": "productName", "records_present": 24}]}

    def test_verified_static_supplement_updates_static_and_catalog_coverage_without_filling_groups_or_enrollment(self):
        result = self.base()
        result["static_inventory"] = self.static_inventory()
        rows = {row["id"]: row for row in assess_requirements(result, {"static_row_count": 999, "non_dynamic_count": 500})}
        self.assertEqual(rows["static_data"]["status"], "met")
        self.assertEqual(rows["field_catalog"]["status"], "met")
        self.assertIn("24 retained DataType 0 records", rows["static_data"]["evidence"])
        self.assertNotIn("999", rows["static_data"]["evidence"])
        self.assertIn("static_field_catalog.csv", rows["field_catalog"]["evidence"])
        self.assertIn("field's provenance", rows["field_catalog"]["evidence"])
        self.assertEqual(rows["target_groups"]["status"], "blocked")
        self.assertEqual(rows["enrollment"]["status"], "blocked")
        self.assertIn("hourly", rows["static_data"]["evidence"])
        self.assertIn("five minutes", rows["weekly_dynamic"]["evidence"])
        self.assertIn("does not establish device health", rows["weekly_dynamic"]["gap"])

    def test_static_partial_stale_or_missing_device_coverage_is_not_met(self):
        for inventory in (self.static_inventory(status="partial"),
                          self.static_inventory(observed="2026-12-01T00:00:00Z"),
                          {**self.static_inventory(), "devices": []}):
            result = self.base()
            result["static_inventory"] = inventory
            rows = {row["id"]: row for row in assess_requirements(result)}
            self.assertEqual(rows["static_data"]["status"], "partial")
        result = self.base()
        result["static_inventory"] = self.static_inventory(status="partial")
        rows = {row["id"]: row for row in assess_requirements(result)}
        self.assertEqual(rows["field_catalog"]["status"], "partial")

    def test_unavailable_static_supplement_cannot_be_replaced_by_legacy_counts_or_manual_names(self):
        result = self.base()
        result["static_inventory"] = {**self.static_inventory(), "available": False, "export_status": "unavailable"}
        rows = {row["id"]: row for row in assess_requirements(result, {"static_row_count": 1000})}
        self.assertEqual(rows["static_data"]["status"], "blocked")
        self.assertEqual(rows["field_catalog"]["status"], "partial")
        self.assertIn("0 retained DataType 0 records", rows["static_data"]["evidence"])

    def test_static_field_catalog_is_required_even_when_snapshots_exist(self):
        result = self.base()
        result["static_inventory"] = {**self.static_inventory(), "field_catalog": []}
        rows = {row["id"]: row for row in assess_requirements(result)}
        self.assertEqual(rows["static_data"]["status"], "met")
        self.assertEqual(rows["field_catalog"]["status"], "partial")


if __name__ == "__main__":
    unittest.main()

