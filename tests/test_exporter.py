import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from customer_statistic.azure import AzureError, SplitRequired, decode_tables
from customer_statistic.config import ConfigError, Settings, read_private_settings, validate_customer_name
from customer_statistic.exporter import ExportError, Exporter, customer_lock, initialize_customer, normalize_trace, segment_windows, write_bytes
from customer_statistic.queries import build_query


START = datetime(2026, 12, 1, tzinfo=timezone.utc)
IDENTITY = "test-customer"


def trace(at=START, payload=None):
    payload = payload or {"DataType": 1, "MsgTimestamp": int(at.timestamp()), "systemUpTime": 120, "note": "a|b"}
    raw = json.dumps(payload)
    return {"logged_at_utc": at.isoformat(), "customer_identity": IDENTITY, "customer_name": "test",
            "device_id": "device-1", "raw_message": "prefix| " + raw,
            "custom_dimensions": {"prop__viperdata1": raw}, "item_count": 1}


class FakeClient:
    def __init__(self, rows=None, split_large=False, mismatch=False, fail=False):
        self.rows = rows if rows is not None else [trace()]
        self.split_large = split_large
        self.mismatch = mismatch
        self.fail = fail
        self.calls = []

    def resolve_application(self):
        return "test-app"

    def query(self, query):
        import re
        self.calls.append(query)
        if self.fail:
            raise AzureError("Simulated API failure")
        bounds = re.findall(r"datetime\((.*?)\)", query)
        start, end = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in bounds]
        if self.split_large and end - start > timedelta(hours=1):
            raise SplitRequired("Simulated timeout")
        rows = [row for row in self.rows if start <= datetime.fromisoformat(row["logged_at_utc"]) < end]
        if "record_count = count()" in query:
            return [{"record_count": len(rows) + (1 if self.mismatch else 0)}]
        return rows


class ExportTests(unittest.TestCase):
    def settings(self, root, **extra):
        return Settings(root=Path(root), customer_identity=IDENTITY, customer_name="test", **extra)

    def test_segment_boundaries_are_half_open_and_cover_exact_range(self):
        end = START + timedelta(hours=13)
        windows = list(segment_windows(START, end, 6))
        self.assertEqual(len(windows), 3)
        self.assertEqual(windows[0][0], START)
        self.assertEqual(windows[-1][1], end)
        self.assertTrue(all(a[1] == b[0] for a, b in zip(windows, windows[1:])))
        kql = build_query('customer" | take 1 //', START, end)
        self.assertIn('customer\\" | take 1 //', kql)
        self.assertIn("timestamp < datetime(", kql)
        self.assertNotIn("arg_max", kql)

    def test_structured_chunks_preserve_pipes_and_numeric_order(self):
        row = trace()
        raw = row["custom_dimensions"]["prop__viperdata1"]
        row["custom_dimensions"] = {f"prop__viperdata{i+1}": char for i, char in enumerate(raw)}
        record, _ = normalize_trace(row, IDENTITY)
        self.assertEqual(record["dynamic_data"]["note"], "a|b")
        self.assertEqual(record["payload_integrity"], "structured_chunks")
        self.assertEqual(record["dynamic_data"]["systemUpTime"], 120)

    def test_foreign_customer_rejected(self):
        row = trace()
        row["customer_identity"] = "different-customer"
        with self.assertRaises(ExportError):
            normalize_trace(row, IDENTITY)

    def test_missing_chunks_not_silently_reconstructed(self):
        row = trace()
        row["custom_dimensions"] = {"viperdata1": '{"DataType":', "viperdata3": "1}"}
        with self.assertRaises(ValueError):
            normalize_trace(row, IDENTITY)

    def test_connection_event_uses_collection_identity_and_processing_timestamp(self):
        row = {"event_id": 2100, "logged_at_utc": START.isoformat(), "device_id": "device-1",
               "raw_message": "connection event", "custom_dimensions": {
                   "prop__collectionId": IDENTITY, "prop__connected": "false",
                   "prop__lastUpdate": int(START.timestamp())}}
        record, _ = normalize_trace(row, IDENTITY)
        self.assertEqual(record["record_kind"], "connection")
        self.assertFalse(record["connected"])
        self.assertEqual(record["timestamp_source"], "lastUpdate_processing_time")

    def test_connection_and_dynamic_records_reconcile_source_count(self):
        row = trace(START + timedelta(minutes=1))
        row.update(event_id=2100, custom_dimensions={"connected": "true", "lastUpdate": int(START.timestamp())})
        with tempfile.TemporaryDirectory() as root:
            result = Exporter(self.settings(root), FakeClient([trace(), row]), progress=lambda _: None).export(start=START, end=START+timedelta(hours=1))
            self.assertEqual(result["source_record_count"], 2)
            self.assertEqual(result["row_count"], 1)
            self.assertEqual(result["connection_row_count"], 1)

    def test_timeout_splits_and_resume_avoids_completed_queries(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            client = FakeClient(split_large=True)
            exporter = Exporter(settings, client, progress=lambda _: None)
            result = exporter.export(start=START, end=START+timedelta(hours=2), slice_hours=2)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["row_count"], 1)
            self.assertEqual(sum(e["status"] == "split" for e in result["slices"].values()), 1)
            cached = FakeClient(fail=True)
            resumed = Exporter(settings, cached, progress=lambda _: None).export()
            self.assertEqual(resumed["row_count"], 1)
            self.assertEqual(cached.calls, [])

    def test_count_mismatch_never_commits_partial_window(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root, min_slice_seconds=60)
            with self.assertRaises(ExportError):
                Exporter(settings, FakeClient(mismatch=True), progress=lambda _: None).export(start=START, end=START+timedelta(seconds=60))
            manifest = json.loads((settings.customer_dir / "export_manifest.json").read_text())
            self.assertEqual(manifest["status"], "failed")
            self.assertEqual(list(settings.customer_dir.glob("raw/**/*.jsonl")), [])

    def test_unclassified_preserved_and_non_dynamic_accounted_for(self):
        bad = trace(START + timedelta(minutes=1))
        bad["raw_message"] = "bad message"
        bad["custom_dimensions"] = {}
        static = trace(START + timedelta(minutes=2), {"DataType": 0})
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            result = Exporter(settings, FakeClient([trace(), bad, static]), progress=lambda _: None).export(start=START, end=START+timedelta(hours=1))
            self.assertEqual(result["status"], "complete_with_warnings")
            self.assertEqual(result["source_record_count"], 3)
            self.assertEqual(result["row_count"], 1)
            self.assertEqual(result["unparsed_count"], 1)
            self.assertEqual(result["non_dynamic_count"], 1)
            self.assertEqual(len(list(settings.customer_dir.glob("unclassified/**/*.jsonl"))), 1)

    def test_damaged_cached_file_is_downloaded_again(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            result = Exporter(settings, FakeClient(), progress=lambda _: None).export(start=START, end=START+timedelta(hours=1))
            entry = next(e for e in result["slices"].values() if e["status"] == "complete")
            (settings.customer_dir / entry["path"]).write_text("damaged")
            client = FakeClient()
            result = Exporter(settings, client, progress=lambda _: None).export()
            self.assertEqual(result["row_count"], 1)
            self.assertEqual(len(client.calls), 2)

    def test_new_customer_cannot_reuse_another_identity_folder(self):
        with tempfile.TemporaryDirectory() as root:
            initialize_customer(self.settings(root))
            with self.assertRaises(ExportError):
                initialize_customer(Settings(root=Path(root), customer_identity="other", customer_name="test"))

    def test_concurrent_customer_export_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            directory = initialize_customer(self.settings(root))
            with customer_lock(directory):
                with self.assertRaises(ExportError):
                    with customer_lock(directory):
                        self.fail("A second lock was granted")
            self.assertFalse((directory / ".export.lock").exists())

    def test_new_window_archives_manifest_and_preserves_old_raw(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            old = Exporter(settings, FakeClient(), progress=lambda _: None).export(start=START, end=START+timedelta(hours=1))
            path = settings.customer_dir / next(iter(old["slices"].values()))["path"]
            Exporter(settings, FakeClient(), progress=lambda _: None).export(start=START, end=START+timedelta(hours=2), new_window=True)
            self.assertTrue(path.exists())
            self.assertEqual(len(list((settings.customer_dir / "manifests").glob("*.json"))), 1)

    def test_same_dates_fresh_export_has_distinct_immutable_raw_paths(self):
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            old = Exporter(settings, FakeClient(), progress=lambda _: None).export(start=START, end=START+timedelta(hours=1))
            fresh = Exporter(settings, FakeClient(), progress=lambda _: None).export(start=START, end=START+timedelta(hours=1), new_window=True)
            self.assertNotEqual(old["run_id"], fresh["run_id"])
            old_path = settings.customer_dir / next(iter(old["slices"].values()))["path"]
            fresh_path = settings.customer_dir / next(iter(fresh["slices"].values()))["path"]
            self.assertTrue(old_path.exists())
            self.assertTrue(fresh_path.exists())

    def test_resume_repairs_manifest_missing_unclassified_reference(self):
        bad = trace(); bad.update(raw_message="bad", custom_dimensions={})
        with tempfile.TemporaryDirectory() as root:
            settings = self.settings(root)
            result = Exporter(settings, FakeClient([bad]), progress=lambda _: None).export(start=START, end=START+timedelta(hours=1))
            entry = next(iter(result["slices"].values()))
            entry.pop("unclassified_path")
            (settings.customer_dir / "export_manifest.json").write_text(json.dumps(result))
            client = FakeClient([bad])
            repaired = Exporter(settings, client, progress=lambda _: None).export()
            self.assertEqual(len(client.calls), 2)
            self.assertIn("unclassified_path", next(iter(repaired["slices"].values())))

    def test_atomic_write_retries_transient_windows_permission_error(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "manifest.json"
            path.write_bytes(b"old")
            original = Path.replace
            attempts = []
            def transient(source, destination):
                attempts.append(1)
                if len(attempts) == 1:
                    raise PermissionError("simulated temporary file lock")
                return original(source, destination)
            with patch.object(Path, "replace", autospec=True, side_effect=transient), patch("customer_statistic.exporter.time.sleep"):
                write_bytes(path, b"new")
            self.assertEqual(path.read_bytes(), b"new")
            self.assertEqual(len(attempts), 2)


class ResponseTests(unittest.TestCase):
    def test_http_200_partial_error_is_not_success(self):
        with self.assertRaises(SplitRequired):
            decode_tables({"error": {"code": "PartialError"}, "tables": [{"rows": [[1]]}]})

    def test_query_status_failure_is_not_success(self):
        with self.assertRaises(SplitRequired):
            decode_tables({"tables": [{"name": "PrimaryResult", "columns": [{"name": "x"}], "rows": [[1]]},
                                     {"name": "QueryStatus", "columns": [{"name": "Severity"}], "rows": [[2]]}]})

    def test_invalid_and_missing_result_table_rejected(self):
        for value in ({}, {"tables": []}, {"tables": [{"columns": [{"name": "x"}], "rows": [[]]}]},
                      {"tables": [{"name": "QueryStatus", "columns": [{"name": "Severity"}], "rows": [[5]]}]}):
            with self.assertRaises(SplitRequired):
                decode_tables(value)

    def test_primary_result_decodes_and_duplicate_columns_rejected(self):
        self.assertEqual(decode_tables({"tables": [{"name": "PrimaryResult", "columns": [{"name": "x"}], "rows": [[1]]}]}), [{"x": 1}])
        with self.assertRaises(SplitRequired):
            decode_tables({"tables": [{"name": "PrimaryResult", "columns": [{"name": "x"}, {"name": "x"}], "rows": [[1, 2]]}]})

    def test_malformed_status_metadata_is_controlled_failure(self):
        with self.assertRaises(SplitRequired):
            decode_tables({"tables": [{"name": "QueryStatus", "columns": [1], "rows": [[5]]}]})


class PrivateConfigTests(unittest.TestCase):
    def test_settings_are_not_executed(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "settings_local.py"
            path.write_text('import os\nCUSTOMER_NAME = "test"\n')
            with self.assertRaises(ConfigError):
                read_private_settings(path)
            path.write_text('CUSTOMER_NAME = "test"\nAPP_REGISTRATION_CLIENT_SECRET = "secret"\n')
            self.assertEqual(read_private_settings(path)["CUSTOMER_NAME"], "test")

    def test_folder_traversal_and_project_folder_collisions_rejected(self):
        for value in ("../other", "a/b", "CON", "aux.txt", "customer_statistic", "tests", "a..b", "a."):
            with self.assertRaises(ConfigError, msg=value):
                validate_customer_name(value)

    def test_secret_not_in_settings_representation(self):
        settings = Settings(root=Path("."), customer_identity=IDENTITY, customer_name="test", client_secret="super-private", anthropic_key="also-private")
        self.assertNotIn("super-private", repr(settings))
        self.assertNotIn("also-private", repr(settings))


if __name__ == "__main__":
    unittest.main()

