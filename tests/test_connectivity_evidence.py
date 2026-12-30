import csv
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.connection_history import build_connection_history
from customer_statistic.connectivity_evidence import (
    COLUMNS, CONNECTIVITY_EVIDENCE_FILES, build_connectivity_evidence,
    write_connectivity_evidence,
)
from customer_statistic.exporter import ExportError


IDENTITY = "customer-one"
START = datetime(2026, 12, 1, tzinfo=timezone.utc)


def stamp(seconds=0):
    return (START+timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def dynamic(seconds=60, age=5, device="device-a", **extra):
    message_time = START+timedelta(seconds=seconds-age)
    row = {"record_kind": "dynamic", "event_id": 11005, "customer_identity": IDENTITY,
           "device_id": device, "logged_at_utc": stamp(seconds), "data_type": 1,
           "device_timestamp_utc": message_time.isoformat().replace("+00:00", "Z"),
           "item_count": 1, "payload_integrity": "structured_chunks",
           "dynamic_data": {"customer": IDENTITY, "deviceId": device, "msgTimestamp": str(int(message_time.timestamp())), "dataType": 1},
           "custom_dimensions": {"prop__customerId": IDENTITY, "prop__deviceId": device, "private": "DO-NOT-EXPORT"},
           "raw_message": "DO-NOT-EXPORT"}
    row.update(extra)
    return row


def connection(seconds=50, connected=False, device="device-a"):
    return {"record_kind": "connection", "event_id": 2100, "customer_identity": IDENTITY,
            "device_id": device, "connected": connected, "logged_at_utc": stamp(seconds),
            "event_timestamp_utc": stamp(seconds), "item_count": 1, "raw_message": "",
            "custom_dimensions": {"prop__collectionId": IDENTITY, "prop__deviceId": device,
                                  "prop__connected": str(connected).lower(), "prop__lastUpdate": int((START+timedelta(seconds=seconds)).timestamp())}}


class ConnectivityEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.customer = Path(self.temporary.name)/"customer"
        self.customer.mkdir()
        (self.customer/"customer.json").write_text(json.dumps({"customer_identity": IDENTITY}), encoding="utf-8")

    def source(self, rows, connections=None):
        connections = [] if connections is None else connections
        raw = self.customer/"raw"/"run-current"/"0.jsonl"
        conn = self.customer/"connection"/"run-current"/"0.jsonl"
        for path, records in ((raw, rows), (conn, connections)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(row)+"\n" for row in records), encoding="utf-8")
        entry = {"status": "complete", "start_utc": stamp(), "end_utc": stamp(3600),
                 "path": raw.relative_to(self.customer).as_posix(), "sha256": hashlib.sha256(raw.read_bytes()).hexdigest(), "row_count": len(rows),
                 "connection_path": conn.relative_to(self.customer).as_posix(), "connection_sha256": hashlib.sha256(conn.read_bytes()).hexdigest(), "connection_row_count": len(connections),
                 "source_record_count": len(rows)+len(connections), "non_dynamic_count": 0, "unparsed_count": 0}
        manifest = {"customer_identity": IDENTITY, "run_id": "run-current", "status": "complete", "start_utc": stamp(), "end_utc": stamp(3600), "slices": {"0": entry},
                    **{key: entry[key] for key in ("row_count", "connection_row_count", "source_record_count", "non_dynamic_count", "unparsed_count")}}
        self.save_manifest(manifest)
        return manifest

    def save_manifest(self, manifest):
        (self.customer/"export_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def build(self, **kwargs):
        return build_connectivity_evidence(self.customer, IDENTITY, **kwargs)

    def unpack(self, result):
        return [dict(zip(COLUMNS, row)) for row in result["observations"]]

    def test_age_boundaries_inclusive_and_seventh_fraction_not_lost(self):
        rows = [dynamic(300, 300), dynamic(300, -60), dynamic(300, 300), dynamic(300, -60)]
        rows[2]["logged_at_utc"] = "2026-12-01T00:05:00.0000001Z"
        rows[3]["dynamic_data"]["msgTimestamp"] = str(int(START.timestamp())+360)+".0000001"
        rows[3]["device_timestamp_utc"] = "2026-12-01T00:06:00.0000001Z"
        self.source(rows)
        result = self.build()
        by_line = {row["source_line_number"]: row for row in self.unpack(result)}
        self.assertIs(by_line[1]["eligible"], True)
        self.assertIs(by_line[2]["eligible"], True)
        self.assertIs(by_line[3]["eligible"], False)
        self.assertIs(by_line[4]["eligible"], False)
        self.assertEqual(by_line[3]["logged_at_utc"], rows[2]["logged_at_utc"])
        self.assertEqual(by_line[3]["flags"] & 2, 2)
        self.assertEqual(by_line[4]["flags"] & 4, 4)
        self.assertEqual(result["summary"]["eligible_dynamic_observations"], 2)

    def test_missing_zero_invalid_and_millisecond_clocks_never_use_log_fallback(self):
        rows = []
        for value in (None, "0", "not-a-clock", "1790000000000", True, "NaN"):
            row = dynamic()
            row["device_timestamp_utc"] = None
            row["dynamic_data"]["msgTimestamp"] = value
            rows.append(row)
        self.source(rows)
        result = self.build()
        self.assertEqual(result["summary"]["excluded_dynamic_observations"], 6)
        self.assertTrue(all(not row[4] and row[7] & 1 for row in result["observations"]))
        self.assertTrue(all(row[2] is None and row[3] is None for row in result["observations"]))

    def test_clock_conflict_and_unverified_payload_are_ineligible(self):
        conflict = dynamic()
        conflict["device_timestamp_utc"] = stamp(40)
        untrusted = dynamic(70, payload_integrity="legacy_message_join_unverified")
        self.source([conflict, untrusted])
        result = self.build()
        first, second = self.unpack(result)
        self.assertFalse(first["eligible"])
        self.assertEqual(first["flags"] & 32, 32)
        self.assertFalse(second["eligible"])
        self.assertEqual(second["flags"] & 128, 128)
        self.assertEqual(result["summary"]["unverified_payload_reconstruction"], 1)

    def test_receipt_recovery_before_false_device_clock_is_diagnostic_not_exclusion(self):
        self.source([dynamic(60, 20), dynamic(70, 20), dynamic(80, 10)],
                    [connection(50), connection(70), connection(80, True)])
        result = self.build()
        rows = self.unpack(result)
        self.assertTrue(all(row["eligible"] for row in rows))
        self.assertEqual(rows[0]["flags"] & 8, 8)
        self.assertEqual(rows[1]["flags"] & 64, 64)
        self.assertEqual(rows[1]["flags"] & 8, 8)
        self.assertEqual(rows[2]["flags"] & 64, 0)
        self.assertEqual(result["summary"]["eligible_exact_false_log_ties"], 1)
        self.assertIn("not exact Table", result["limitations"][0])

    def test_all_copies_sampling_and_all_device_ids_are_retained_without_payloads(self):
        row = dynamic(item_count=7, device="dynamic-only")
        self.source([row, deepcopy(row), dynamic(90, device="device-b")], [connection(device="connection-only")])
        result = self.build()
        self.assertEqual(result["summary"]["retained_dynamic_observations"], 3)
        self.assertEqual(result["summary"]["sampling_weighted_rows"], 2)
        self.assertEqual(result["device_ids"], ["dynamic-only", "device-b"])
        self.assertEqual([row[6] for row in result["observations"]], [1, 2, 3])
        self.assertNotIn("DO-NOT-EXPORT", json.dumps(result))
        self.assertNotIn("dynamic_data", json.dumps(result))
        self.assertNotIn("custom_dimensions", json.dumps(result))

    def test_each_declared_identity_event_and_sample_window_are_checked(self):
        for corruption in ("payload_customer", "payload_device", "dimension_customer", "dimension_collection", "dimension_device", "event", "window", "canonical"):
            with self.subTest(corruption=corruption):
                row = dynamic()
                if corruption == "payload_customer": row["dynamic_data"]["customer"] = "foreign"
                elif corruption == "payload_device": row["dynamic_data"]["deviceId"] = "foreign"
                elif corruption == "dimension_customer": row["custom_dimensions"]["prop__customerId"] = "foreign"
                elif corruption == "dimension_collection": row["custom_dimensions"]["prop__collectionId"] = "foreign"
                elif corruption == "dimension_device": row["custom_dimensions"]["prop__deviceId"] = "foreign"
                elif corruption == "event": row["event_id"] = 2100
                elif corruption == "window": row["logged_at_utc"] = stamp(3600)
                else: row["customer_identity"] = "foreign"
                self.source([row])
                with self.assertRaises(ExportError): self.build()

    def test_source_hash_count_incomplete_and_supplied_history_binding_fail_closed(self):
        for corruption in ("hash", "count", "incomplete", "foreign_history", "stale_history", "false_unavailable"):
            with self.subTest(corruption=corruption):
                manifest = self.source([dynamic()], [connection()])
                history = build_connection_history(self.customer, IDENTITY)
                if corruption == "hash":
                    (self.customer/manifest["slices"]["0"]["path"]).write_text("{}\n", encoding="utf-8")
                elif corruption == "count":
                    manifest["row_count"] = manifest["slices"]["0"]["row_count"] = 2
                    manifest["source_record_count"] = manifest["slices"]["0"]["source_record_count"] = 3
                    self.save_manifest(manifest)
                elif corruption == "incomplete":
                    manifest["status"] = "incomplete"
                    self.save_manifest(manifest)
                elif corruption == "foreign_history": history["customer_identity"] = "foreign"
                elif corruption == "stale_history": history["export_run_id"] = "old-run"
                else: history["available"] = False
                with self.assertRaises(ExportError): self.build(connection_history=history)

    def test_legacy_absence_unavailable_but_stale_unavailable_history_rejected(self):
        manifest = self.source([])
        manifest.pop("connection_row_count")
        for key in ("connection_row_count", "connection_path", "connection_sha256"):
            manifest["slices"]["0"].pop(key)
        self.save_manifest(manifest)
        history = build_connection_history(self.customer, IDENTITY)
        result = self.build(connection_history=history)
        self.assertFalse(result["available"])
        self.assertEqual(result["observations"], [])
        history["export_run_id"] = "stale"
        with self.assertRaises(ExportError): self.build(connection_history=history)

    def test_writer_portable_json_bom_csv_hashes_and_formula_escape(self):
        self.source([dynamic(device="=SUM(A1:A2)")])
        result = self.build()
        stage = self.customer/".stage-test"
        self.assertEqual(write_connectivity_evidence(stage, result), list(CONNECTIVITY_EVIDENCE_FILES))
        loaded = json.loads((stage/CONNECTIVITY_EVIDENCE_FILES[0]).read_text(encoding="utf-8"))
        self.assertEqual(loaded["summary"]["retained_dynamic_observations"], len(loaded["observations"]))
        self.assertTrue((stage/CONNECTIVITY_EVIDENCE_FILES[2]).read_bytes().startswith(b"\xef\xbb\xbf"))
        with (stage/CONNECTIVITY_EVIDENCE_FILES[2]).open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["device_id"], "'=SUM(A1:A2)")
        self.assertEqual(rows[0]["source_line_number"], "1")
        quality = json.loads((stage/CONNECTIVITY_EVIDENCE_FILES[1]).read_text(encoding="utf-8"))
        self.assertNotIn("observations", quality)
        self.assertEqual(quality["files"][1]["sha256"], hashlib.sha256((stage/CONNECTIVITY_EVIDENCE_FILES[2]).read_bytes()).hexdigest())
        for path in stage.iterdir(): self.assertNotIn("DO-NOT-EXPORT", path.read_text(encoding="utf-8-sig"))

    def test_policy_override_uses_selected_frozen_sample_not_wall_time(self):
        self.source([dynamic(600, 301), dynamic(610, -61)])
        result = self.build(freshness_seconds=301, future_tolerance_seconds=61)
        self.assertTrue(all(row[4] for row in result["observations"]))
        for value in (-1, True, float("nan")):
            with self.subTest(value=value), self.assertRaises(ExportError): self.build(freshness_seconds=value)
