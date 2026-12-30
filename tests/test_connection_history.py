import csv
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.connection_history import CONNECTION_HISTORY_FILES, build_connection_history, write_connection_history
from customer_statistic.exporter import ExportError

IDENTITY = "customer-one"
START = datetime(2026, 12, 1, tzinfo=timezone.utc)


def stamp(minutes=0):
    return (START+timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def record(minutes=0, device="device-a", connected=False, last_update=None, **extra):
    last_update = int((START+timedelta(minutes=minutes)).timestamp()) if last_update is None else last_update
    text = "UpdateDeviceConnectionState: (True, True, False)"
    row = {"record_kind": "connection", "event_id": 2100, "customer_identity": IDENTITY,
           "device_id": device, "connected": connected, "logged_at_utc": stamp(minutes),
           "event_timestamp_utc": stamp(minutes), "item_count": 1,
           "raw_message": f"[{IDENTITY}], {device}: 1 (DeviceConnection) {str(connected).lower()} | {last_update} | {text}",
           "custom_dimensions": {"prop__collectionId": IDENTITY, "prop__deviceId": device, "prop__connected": str(connected).lower(), "prop__lastUpdate": last_update, "prop__messages": text}}
    row.update(extra)
    return row


class ConnectionHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.customer = Path(self.temporary.name)/"customer"
        self.customer.mkdir()
        (self.customer/"customer.json").write_text(json.dumps({"customer_identity": IDENTITY}), encoding="utf-8")

    def source(self, windows):
        entries = {}
        for index, rows in enumerate(windows):
            raw = self.customer/"raw"/"run-current"/f"{index}.jsonl"
            connection = self.customer/"connection"/"run-current"/f"{index}.jsonl"
            raw.parent.mkdir(parents=True, exist_ok=True)
            connection.parent.mkdir(parents=True, exist_ok=True)
            raw.write_bytes(b"")
            connection.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
            entries[str(index)] = {"status": "complete", "start_utc": stamp(index*60), "end_utc": stamp((index+1)*60), "path": raw.relative_to(self.customer).as_posix(), "sha256": hashlib.sha256(b"").hexdigest(), "row_count": 0,
                                   "connection_path": connection.relative_to(self.customer).as_posix(), "connection_sha256": hashlib.sha256(connection.read_bytes()).hexdigest(), "connection_row_count": len(rows), "source_record_count": len(rows), "non_dynamic_count": 0, "unparsed_count": 0}
        total = sum(len(rows) for rows in windows)
        manifest = {"customer_identity": IDENTITY, "run_id": "run-current", "status": "complete", "start_utc": stamp(), "end_utc": stamp(len(windows)*60), "slices": entries,
                    "row_count": 0, "connection_row_count": total, "source_record_count": total, "non_dynamic_count": 0, "unparsed_count": 0}
        self.save_manifest(manifest)
        return manifest

    def save_manifest(self, manifest):
        (self.customer/"export_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def build(self):
        return build_connection_history(self.customer, IDENTITY)

    def test_all_devices_duplicates_and_repeated_states_survive(self):
        repeated = record(10, device="connection-only-device", item_count=7)
        self.source([[record(20, connected=True, operation_id="operation-one"), repeated, repeated.copy(), record(15, device="connection-only-device")], [record(65, device="another-device")]])
        history = self.build()
        self.assertTrue(history["available"])
        self.assertEqual(history["retained_event_count"], 5)
        self.assertEqual(history["retained_device_count"], 3)
        self.assertEqual(history["sampling_weighted_rows"], 2)
        self.assertEqual([row["source_line_number"] for row in history["events"][:2]], [2, 3])
        self.assertFalse(history["deduplication_applied"])
        self.assertEqual(history["export_run_id"], "run-current")
        self.assertEqual(history["source_manifest_sha256"], hashlib.sha256((self.customer/"export_manifest.json").read_bytes()).hexdigest())

    def test_zero_numeric_string_and_original_timestamp_precision_are_preserved(self):
        early = record(0, last_update="0")
        early["logged_at_utc"] = "2026-12-01T00:00:00.1000001Z"
        later = record(0, last_update=0, connected=True)
        later["logged_at_utc"] = "2026-12-01T00:00:00.1Z"
        self.source([[early, later]])
        events = self.build()["events"]
        self.assertEqual(events[0]["logged_at_utc"], later["logged_at_utc"])
        self.assertEqual(events[1]["logged_at_utc"], early["logged_at_utc"])
        self.assertEqual(events[0]["lastUpdate"], 0)
        self.assertEqual(events[1]["lastUpdate"], "0")
        self.assertEqual(events[1]["last_update_utc"], "1970-01-01T00:00:00Z")

    def test_invalid_last_update_never_uses_event_or_logged_time_as_fallback(self):
        row = record(5, last_update="not-numeric", raw_message="unknown trace")
        row["event_timestamp_utc"] = stamp(5)
        milliseconds = record(6, last_update="1790000000000")
        self.source([[row, milliseconds]])
        history = self.build()
        self.assertIsNone(history["events"][0]["lastUpdate"])
        self.assertIsNone(history["events"][0]["last_update_utc"])
        self.assertEqual(history["events"][1]["lastUpdate"], "1790000000000")
        self.assertIsNone(history["events"][1]["last_update_utc"])
        self.assertEqual(history["missing_or_invalid_last_update_rows"], 2)

    def test_dimension_aliases_and_missing_operation_are_honest(self):
        row = record(5)
        row["custom_dimensions"] = {"prop_CollectionId": IDENTITY, "DeviceId": "device-a", "Connected": "false", "prop__LastUpdate": "0", "prop__OperationId": "retained-operation"}
        self.source([[row, record(6)]])
        history = self.build()
        self.assertEqual(history["events"][0]["operation_id"], "retained-operation")
        self.assertEqual(history["events"][0]["lastUpdate"], "0")
        self.assertEqual(history["events"][1]["operation_id"], "")
        self.assertEqual(history["missing_operation_id_rows"], 1)

    def test_unsafe_envelopes_are_not_published_and_recognized_tuple_is_allowlisted(self):
        row = record(5, raw_message="AUTHORIZATION DO-NOT-EXPORT-SECRET")
        row["custom_dimensions"]["password"] = "DO-NOT-EXPORT-SECRET"
        self.source([[row, record(6)]])
        history = self.build()
        self.assertNotIn("raw_message", history["events"][0])
        self.assertIn("sql_result_tuple_text", history["events"][0])
        self.assertIn("raw_message", history["events"][1])
        self.assertNotIn("DO-NOT-EXPORT-SECRET", json.dumps(history))
        self.assertNotIn("custom_dimensions", json.dumps(history))

    def test_checksum_count_customer_event_and_window_corruption_fail_closed(self):
        for corruption in ("hash", "count", "customer", "event", "state", "window"):
            with self.subTest(corruption=corruption):
                row = record(5)
                if corruption == "customer":
                    row["customer_identity"] = "foreign"
                elif corruption == "event":
                    row["event_id"] = 2000
                elif corruption == "state":
                    row["connected"] = "false"
                elif corruption == "window":
                    row["logged_at_utc"] = stamp(60)
                manifest = self.source([[row]])
                entry = manifest["slices"]["0"]
                if corruption == "hash":
                    (self.customer/entry["connection_path"]).write_text("{}\n", encoding="utf-8")
                elif corruption == "count":
                    entry["connection_row_count"] = 2
                    entry["source_record_count"] = 2
                    manifest["connection_row_count"] = manifest["source_record_count"] = 2
                    self.save_manifest(manifest)
                with self.assertRaises(ExportError):
                    self.build()

    def test_missing_file_path_alias_incomplete_and_overlapping_windows_are_rejected(self):
        for corruption in ("missing", "escape", "incomplete", "overlap", "foreign_binding"):
            with self.subTest(corruption=corruption):
                manifest = self.source([[record(5)], [record(65)]])
                if corruption == "missing":
                    (self.customer/manifest["slices"]["0"]["connection_path"]).unlink()
                elif corruption == "escape":
                    manifest["slices"]["0"]["connection_path"] = "../outside.jsonl"
                elif corruption == "incomplete":
                    manifest["status"] = "incomplete"
                elif corruption == "overlap":
                    manifest["slices"]["1"]["start_utc"] = stamp(59)
                else:
                    manifest["customer_identity"] = "foreign"
                self.save_manifest(manifest)
                with self.assertRaises(ExportError):
                    self.build()

    def test_split_parent_is_ignored_but_zero_current_evidence_is_available(self):
        manifest = self.source([[]])
        manifest["slices"]["parent"] = {"status": "split", "start_utc": stamp(), "end_utc": stamp(60)}
        self.save_manifest(manifest)
        result = self.build()
        self.assertTrue(result["available"])
        self.assertEqual(result["retained_event_count"], 0)

    def test_legacy_absent_connection_evidence_is_unavailable_not_inferred(self):
        manifest = self.source([[]])
        manifest.pop("connection_row_count")
        for entry in manifest["slices"].values():
            for field in ("connection_path", "connection_sha256", "connection_row_count"):
                entry.pop(field)
        self.save_manifest(manifest)
        history = self.build()
        self.assertFalse(history["available"])
        self.assertEqual(history["events"], [])
        self.assertIn("legacy", history["unavailable_reason"])

    def test_csv_jsonl_quality_are_safe_and_match_all_rows(self):
        self.source([[record(5, device="=SUM(A1:A2)", last_update="0"), record(6, item_count=3)]])
        history = self.build()
        history["DO-NOT-EXPORT"] = "SECRET"
        history["events"][0]["private_data"] = "DO-NOT-EXPORT-SECRET"
        stage = self.customer/".stage-test"
        self.assertEqual(write_connection_history(stage, history), list(CONNECTION_HISTORY_FILES))
        self.assertTrue((stage/CONNECTION_HISTORY_FILES[0]).read_bytes().startswith(b"\xef\xbb\xbf"))
        with (stage/CONNECTION_HISTORY_FILES[0]).open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["device_id"], "'=SUM(A1:A2)")
        self.assertEqual(rows[0]["lastUpdate"], "0")
        jsonl = [json.loads(line) for line in (stage/CONNECTION_HISTORY_FILES[1]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(jsonl), 2)
        self.assertIs(jsonl[0]["connected"], False)
        quality = json.loads((stage/CONNECTION_HISTORY_FILES[2]).read_text(encoding="utf-8"))
        self.assertNotIn("events", quality)
        self.assertEqual(quality["retained_event_count"], 2)
        self.assertEqual(quality["sampling_weighted_rows"], 1)
        self.assertEqual(quality["files"][1]["sha256"], hashlib.sha256((stage/CONNECTION_HISTORY_FILES[1]).read_bytes()).hexdigest())
        for path in stage.iterdir():
            self.assertNotIn("SECRET", path.read_text(encoding="utf-8-sig"))

    def test_writer_rejects_nested_values_in_allowed_scalar_fields(self):
        self.source([[record(5)]])
        history = self.build()
        history["events"][0]["operation_id"] = {"private": "secret"}
        with self.assertRaises(ExportError):
            write_connection_history(self.customer/".stage", history)
