import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from customer_statistic.connectivity_audit import ConnectivityAuditError, export_connectivity_audit
from customer_statistic.exporter import ExportError, file_hash, write_json
from customer_statistic.queries import parse_utc


IDENTITY = "audit-customer"
LOW, WEEK, HIGH = "2026-12-01T00:00:00Z", "2026-12-24T00:00:00Z", "2026-12-31T00:00:00Z"
EXAMPLE_START, EXAMPLE_END = "2026-12-24T04:00:00Z", "2026-12-24T06:00:00Z"


def event(device, stamp, connected, *, weight=1, message=None):
    update = int(parse_utc(stamp).timestamp())
    raw = message if message is not None else f"[{IDENTITY}], {device}: 1 (DeviceConnection) {str(connected).lower()} | {update} | UpdateDeviceConnectionState: (True, True, False)"
    return {"customer_identity": IDENTITY, "device_id": device, "record_kind": "connection", "event_id": 2100,
            "logged_at_utc": stamp, "event_timestamp_utc": stamp, "timestamp_source": "lastUpdate_processing_time",
            "connected": connected, "item_count": weight, "raw_message": raw, "operation_id": "operation-1",
            "custom_dimensions": {"lastUpdate": update, "InvocationId": "invocation-1",
                                  "AzureFunctions_InvocationId": "azure-invocation-1",
                                  "AzureFunctions_FunctionName": "Function1", "APP_SECRET": "DO-NOT-EXPORT-DIMENSION"}}


def dynamic(stamp, device_stamp, uptime, device="device-A"):
    return {"customer_identity": IDENTITY, "device_id": device, "record_kind": "dynamic", "event_id": 11005,
            "data_type": 1, "logged_at_utc": stamp, "device_timestamp_utc": device_stamp, "item_count": 2,
            "operation_id": "dynamic-operation", "payload_integrity": "structured_chunks",
            "raw_message": "DO-NOT-EXPORT-DYNAMIC-MESSAGE", "custom_dimensions": {"APP_SECRET": "DO-NOT-EXPORT-DIMENSION"},
            "dynamic_data": {"DataType": 1, "systemUpTime": uptime, "msgTimestamp": int(parse_utc(device_stamp).timestamp()),
                             "private_setting": "DO-NOT-EXPORT-PAYLOAD"}}


def fixture(root):
    customer = Path(root) / "customer"
    for name in ("raw/run", "connection/run", "metadata", "publish"):
        (customer / name).mkdir(parents=True)
    write_json(customer / "customer.json", {"customer_identity": IDENTITY, "customer_name": "test"})
    connections = [event("device-A", LOW, False, weight=9), event("device-A", EXAMPLE_START, False),
                   event("device-A", EXAMPLE_START, False), event("device-A", EXAMPLE_END, True),
                   event("device-A", "2026-12-25T00:00:00Z", True, message="DO-NOT-EXPORT-UNRECOGNIZED-SECRET"),
                   event("device-B", "2026-12-25T01:00:00Z", False), event("outside-device", WEEK, False)]
    dynamics = [dynamic("2026-12-24T05:00:00Z", "2026-12-24T04:59:00Z", 0),
                dynamic("2026-12-24T05:30:00Z", "2026-12-24T05:30:00Z", 1800),
                dynamic("2026-12-24T05:10:00Z", "2026-12-24T05:10:00Z", 7, "outside-device")]
    for relative, rows in (("raw/run/data.jsonl", dynamics), ("connection/run/events.jsonl", connections)):
        (customer / relative).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    entry = {"status": "complete", "start_utc": LOW, "end_utc": HIGH, "path": "raw/run/data.jsonl",
             "sha256": file_hash(customer / "raw/run/data.jsonl"), "row_count": len(dynamics),
             "connection_path": "connection/run/events.jsonl", "connection_sha256": file_hash(customer / "connection/run/events.jsonl"),
             "connection_row_count": len(connections), "source_record_count": len(connections) + len(dynamics),
             "non_dynamic_count": 0, "unparsed_count": 0}
    write_json(customer / "export_manifest.json", {"customer_identity": IDENTITY, "customer_name": "test", "run_id": "run",
               "status": "complete", "start_utc": LOW, "end_utc": HIGH, "row_count": len(dynamics),
               "connection_row_count": len(connections), "source_record_count": len(connections) + len(dynamics),
               "non_dynamic_count": 0, "unparsed_count": 0, "slices": {"one": entry}})
    write_json(customer / "metadata/sql_inventory.json", {"schema_version": 1, "customer_identity": IDENTITY,
               "snapshot_id": "sql-snapshot", "observed_at_utc": "2026-12-31T01:00:00Z", "source": "sql",
               "snapshot_kind": "current_inventory", "complete": True, "verified": True,
               "devices": [{"device_id": "device-A", "device_name": "=formula-like-name"},
                           {"device_id": "device-B", "device_name": "Second"}],
               "groups": [{"group_id": 1, "group_name": "Ely S0836"}, {"group_id": 2, "group_name": "Foss Island S0609"}],
               "memberships": [{"device_id": "device-A", "group_id": 1}, {"device_id": "device-B", "group_id": 2}]})
    write_json(customer / "publish/analysis.json", {"customer_identity": IDENTITY, "customer_name": "test",
               "generated_at_utc": "2026-12-31T02:00:00Z", "export_status": "complete",
               "window": {"start_utc": LOW, "report_start_utc": WEEK, "end_utc": HIGH}, "summary": {"records_used": len(dynamics)}})
    fields = ["device_id", "label", "group_name", "start_utc", "end_utc", "estimated_offline_minutes",
              "business_hours_offline_minutes", "left_censored", "right_censored", "conflicting_dynamic_telemetry",
              "dynamic_samples_during_interval", "timestamp_basis"]
    intervals = [{"device_id": "device-A", "start_utc": EXAMPLE_START, "end_utc": EXAMPLE_END,
                  "estimated_offline_minutes": 120, "left_censored": False, "right_censored": False,
                  "conflicting_dynamic_telemetry": True, "dynamic_samples_during_interval": 2, "timestamp_basis": "saved processing-time bounds"},
                 {"device_id": "device-B", "start_utc": "2026-12-25T01:00:00Z", "end_utc": "2026-12-25T02:00:00Z",
                  "estimated_offline_minutes": 60, "conflicting_dynamic_telemetry": False, "dynamic_samples_during_interval": 0}]
    for name in ("connection_incidents.csv", "connection_incidents_full_window.csv"):
        with (customer / "publish" / name).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(intervals)
    return customer, connections


def run(customer, **kwargs):
    return export_connectivity_audit(customer, customer_identity=IDENTITY, expected_device_count=2,
                                     example_device_id="device-A", example_start_utc=EXAMPLE_START,
                                     example_end_utc=EXAMPLE_END, **kwargs)


def rows(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class ConnectivityAuditTests(unittest.TestCase):
    def test_preserves_repeat_rows_initial_states_tuple_sampling_and_target_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            customer, connections = fixture(root)
            # Unlisted files cannot enter the audit, even if their contents are invalid.
            (customer / "connection/stray.jsonl").write_text("not json")
            result = run(customer)
            self.assertEqual(result["counts"]["selected_devices"], 2)
            self.assertEqual(result["counts"]["raw_connection_events_30d"], 6)
            self.assertEqual(result["counts"]["raw_connection_events_week"], 5)
            self.assertEqual(result["counts"]["weekly_intervals"], 2)
            self.assertEqual(result["counts"]["weekly_conflicting_intervals"], 1)
            self.assertEqual(result["counts"]["example_dynamic_rows"], 2)
            self.assertTrue(result["quality"]["example"]["raw_count_matches_saved_analysis_count"])
            parsed = [json.loads(line) for line in Path(result["paths"]["connection_events_30d.jsonl"]).read_text(encoding="utf-8").splitlines()]
            first = parsed[0]
            self.assertIsNone(first["previous_connected"])
            self.assertIsNone(first["observed_change"])
            self.assertEqual(first["change_kind"], "initial_observation")
            self.assertEqual(first["raw_message"], connections[0]["raw_message"])
            self.assertEqual(first["item_count"], 9)
            self.assertEqual([first[f"sql_result_boolean_{index}"] for index in (1, 2, 3)], [True, True, False])
            self.assertEqual(first["operation_id"], "operation-1")
            self.assertEqual(first["invocation_id"], "invocation-1")
            self.assertEqual(sum(row["change_kind"] == "repeated_observation" for row in parsed), 3)
            self.assertEqual(sum(row["observed_change"] is True for row in parsed), 1)
            self.assertEqual(sum(row["same_event_timestamp_as_previous"] for row in parsed), 1)
            evidence = rows(result["paths"]["targeted_example_dynamic_evidence.csv"])
            self.assertEqual(evidence[0]["system_uptime_seconds"], "0.0")
            self.assertEqual(evidence[0]["device_to_log_delay_seconds"], "60.0")
            self.assertEqual(evidence[0]["estimated_boot_at_utc"], "2026-12-24T04:59:00.000000Z")
            self.assertEqual(evidence[0]["source_path"], "raw/run/data.jsonl")
            self.assertEqual(evidence[0]["source_line_number"], "1")
            self.assertTrue(rows(result["paths"]["connection_events_30d.csv"])[0]["device_name"].startswith("'="))
            portable = "\n".join(Path(path).read_text(encoding="utf-8-sig") for path in result["paths"].values())
            for forbidden in ("DO-NOT-EXPORT-DIMENSION", "DO-NOT-EXPORT-PAYLOAD", "DO-NOT-EXPORT-DYNAMIC-MESSAGE", "DO-NOT-EXPORT-UNRECOGNIZED-SECRET"):
                self.assertNotIn(forbidden, portable)

    def test_source_checksum_failure_keeps_previous_package_and_report_intact(self):
        with tempfile.TemporaryDirectory() as root:
            customer, _ = fixture(root)
            first = run(customer)
            output = Path(first["output_dir"])
            (output / "REPORT.md").write_text("Human-authored case report")
            before = {path.name: file_hash(path) for path in output.iterdir()}
            with (customer / "connection/run/events.jsonl").open("a") as handle:
                handle.write("{}\n")
            with self.assertRaises(ExportError):
                run(customer)
            self.assertEqual(before, {path.name: file_hash(path) for path in output.iterdir()})
            self.assertFalse(list((customer / "publish").glob(".connectivity-audit-stage-*")))

    def test_verified_rebuild_archives_existing_audit_with_human_report(self):
        with tempfile.TemporaryDirectory() as root:
            customer, _ = fixture(root)
            first = run(customer)
            (Path(first["output_dir"]) / "REPORT.md").write_text("Preserve this report")
            second = run(customer)
            self.assertEqual((Path(second["previous_output"]) / "REPORT.md").read_text(), "Preserve this report")
            self.assertTrue(Path(second["paths"]["quality.json"]).is_file())

    def test_rejects_foreign_sql_stale_analysis_wrong_scope_and_output_escape(self):
        for change in ("sql", "analysis", "scope", "output"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as root:
                customer, _ = fixture(root)
                if change == "sql":
                    path = customer / "metadata/sql_inventory.json"
                    data = json.loads(path.read_text())
                    data["customer_identity"] = "someone-else"
                    write_json(path, data)
                elif change == "analysis":
                    path = customer / "publish/analysis.json"
                    data = json.loads(path.read_text())
                    data["window"]["end_utc"] = "2027-01-01T00:00:00Z"
                    write_json(path, data)
                with self.assertRaises(ExportError):
                    if change == "scope":
                        export_connectivity_audit(customer, customer_identity=IDENTITY)
                    elif change == "output":
                        run(customer, output_dir=Path(root) / "outside")
                    else:
                        run(customer)
                self.assertFalse((customer / "publish/connectivity_audit").exists())

    def test_effective_time_week_subset_does_not_relabel_log_time(self):
        with tempfile.TemporaryDirectory() as root:
            customer, _ = fixture(root)
            path = customer / "connection/run/events.jsonl"
            source = [json.loads(line) for line in path.read_text().splitlines()]
            source[1]["event_timestamp_utc"] = "2026-12-23T23:59:59Z"
            source[1]["timestamp_source"] = "lastUpdate_processing_time"
            path.write_text("".join(json.dumps(row) + "\n" for row in source))
            manifest_path = customer / "export_manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["slices"]["one"]["connection_sha256"] = file_hash(path)
            write_json(manifest_path, manifest)
            result = run(customer)
            self.assertEqual(result["counts"]["raw_connection_events_week"], 4)
            parsed = [json.loads(line) for line in Path(result["paths"]["connection_events_30d.jsonl"]).read_text().splitlines()]
            found = next(row for row in parsed if row["source_line_number"] == 2)
            self.assertFalse(found["in_report_week_by_effective_time"])
            self.assertTrue(found["in_report_week_by_log_time"])

    def test_unique_case_insensitive_sql_join_keeps_one_retained_sequence(self):
        with tempfile.TemporaryDirectory() as root:
            customer, _ = fixture(root)
            path = customer / "connection/run/events.jsonl"
            source = [json.loads(line) for line in path.read_text().splitlines()]
            source[1] = event("DEVICE-A", EXAMPLE_START, False)
            path.write_text("".join(json.dumps(row) + "\n" for row in source))
            manifest_path = customer / "export_manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["slices"]["one"]["connection_sha256"] = file_hash(path)
            write_json(manifest_path, manifest)
            result = run(customer)
            parsed = [json.loads(line) for line in Path(result["paths"]["connection_events_30d.jsonl"]).read_text().splitlines()]
            found = next(row for row in parsed if row["source_line_number"] == 2)
            self.assertEqual(found["device_id"], "DEVICE-A")
            self.assertEqual(found["sql_device_id"], "device-A")
            self.assertEqual(found["sequence_number"], 2)
            self.assertFalse(found["previous_connected"])
            self.assertEqual(found["change_kind"], "repeated_observation")


if __name__ == "__main__":
    unittest.main()
