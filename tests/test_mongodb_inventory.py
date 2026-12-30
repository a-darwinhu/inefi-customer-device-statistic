from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bson import ObjectId
from pymongo.errors import OperationFailure

from customer_statistic.config import ConfigError
from customer_statistic.exporter import ExportError, file_hash, write_json
from customer_statistic.mongodb_inventory import (
    MongoInventoryError, compare_mongodb_snapshot, import_mongodb_snapshot, load_mongodb_comparison,
)


IDENTITY = "customer123"
DEVICE = "aabbcc-" + IDENTITY
OTHER_DEVICE = "ddeeff-" + IDENTITY
START = "2026-12-01T00:00:00Z"
END = "2026-12-02T00:00:00Z"
LOGGED = "2026-12-01T12:00:00Z"
UNIX = int(datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp())
URI = "mongodb://user:never-expose-password@localhost:27017/?tls=true"


class Cursor:
    def __init__(self, documents, failure=None):
        self.documents, self.failure = documents, failure
        self.bound = self.batch = None
        self.closed = False

    def limit(self, number):
        self.bound = number
        return self

    def batch_size(self, number):
        self.batch = number
        return self

    def __iter__(self):
        for document in self.documents[:self.bound]:
            yield document
        if self.failure:
            raise self.failure

    def close(self):
        self.closed = True


class Client:
    def __init__(self, documents=None, failure=None):
        self.cursor = Cursor(documents or [], failure)
        self.lookups, self.calls = [], []
        self.closed = False

    def __getitem__(self, name):
        self.lookups.append(name)
        return self

    def find(self, query, **kwargs):
        self.calls.append((query, kwargs))
        return self.cursor

    def close(self):
        self.closed = True


def fixture(root, *, sql_devices=None, raw_rows=None):
    customer = Path(root) / "example"
    customer.mkdir()
    write_json(customer / "customer.json", {"customer_identity": IDENTITY})
    write_json(customer / "metadata/sql_inventory.json", {
        "source": "sql", "snapshot_kind": "current_inventory", "snapshot_id": "sql-one",
        "verified": True, "complete": True, "customer_identity": IDENTITY,
        "customer_id": 195, "customer_name": "local-folder", "sql_customer_name": "real-collection",
        "devices": [{"device_id": item} for item in (sql_devices if sql_devices is not None else [DEVICE])],
    })
    rows = raw_rows if raw_rows is not None else [raw()]
    raw_path = customer / "raw/run1/one.jsonl"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
    leaf = {"start_utc": START, "end_utc": END, "status": "complete", "path": "raw/run1/one.jsonl",
            "sha256": file_hash(raw_path), "row_count": len(rows), "source_record_count": len(rows),
            "connection_row_count": 0, "non_dynamic_count": 0, "unparsed_count": 0}
    manifest = {"customer_identity": IDENTITY, "run_id": "run1", "start_utc": START, "end_utc": END,
                "status": "complete", "row_count": len(rows), "source_record_count": len(rows),
                "connection_row_count": 0, "non_dynamic_count": 0, "unparsed_count": 0, "slices": {"one": leaf}}
    write_json(customer / "export_manifest.json", manifest)
    devices = []
    for index, device in enumerate(sorted({row["device_id"] for row in rows})):
        relative = f"raw_dynamic_data/devices/{index}.csv"
        path = customer / "PM" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("device_id\n" + device + "\n", encoding="utf-8")
        devices.append({"device_id": device, "relative_path": relative, "record_count": sum(row["device_id"] == device for row in rows),
                        "size_bytes": path.stat().st_size, "sha256": file_hash(path)})
    write_json(customer / "PM/pm_export.json", {
        "customer_identity": IDENTITY, "run_id": "run1", "start_utc": START, "end_utc": END,
        "manifest_sha256": file_hash(customer / "export_manifest.json"), "total_records": len(rows),
        "device_count": len(devices), "devices": devices,
    })
    return SimpleNamespace(customer_dir=customer, customer_identity=IDENTITY, customer_name="example",
                           mongodb_connection_string=URI, mongodb_database="", mongodb_collection="", mongodb_timeout=30)


def raw(*, device=DEVICE, logged=LOGGED, usage=10, uptime=100, peripherals=None):
    return {"customer_identity": IDENTITY, "device_id": device, "logged_at_utc": logged,
            "device_timestamp_utc": logged, "data_type": 1, "record_kind": "dynamic",
            "dynamic_data": {"cpu": {"usageInPercent": usage, "tempInCelc": 42}, "systemUpTime": uptime,
                             "peripheral": peripherals if peripherals is not None else [{"id": "printer", "status": "healthy"}]},
            "custom_dimensions": {}, "raw_message": ""}


def document(*, device=DEVICE, timestamp=UNIX, kind="dynamicData", usage=20, uptime=200, peripherals=None):
    return {"_id": ObjectId(), "id": "document", "deviceId": device, "contentType": kind,
            "lastupdate": timestamp, "received": datetime(2026, 12, 1, tzinfo=timezone.utc),
            "viperdata": {"cpu": {"usageInPercent": usage, "tempInCelc": 43}, "systemUpTime": uptime,
                          "peripheral": peripherals if peripherals is not None else [{"id": "printer", "status": "error"}]}}


class MongoInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.settings = fixture(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def capture(self, documents=None, **kwargs):
        client = Client(documents, kwargs.pop("failure", None))
        calls = []
        def factory(uri, **options):
            calls.append((uri, options))
            return client
        result = import_mongodb_snapshot(self.settings, client_factory=factory, **kwargs)
        return result, client, calls

    def test_read_only_scope_default_collection_tls_and_bson(self):
        snapshot, client, calls = self.capture([document()])
        self.assertEqual(client.lookups, ["contents", "real-collection"])
        self.assertEqual(client.calls[0][0], {"deviceId": {"$in": [DEVICE]},
                                            "contentType": {"$in": ["dynamicData", "staticData", "deviceStatus"]}})
        self.assertEqual(client.calls[0][1], {"max_time_ms": 30000})
        self.assertTrue(calls[0][1]["tls"])
        self.assertFalse(calls[0][1]["tlsAllowInvalidCertificates"])
        self.assertFalse(calls[0][1]["tlsAllowInvalidHostnames"])
        self.assertEqual(client.cursor.bound, 21)
        self.assertTrue(client.closed and client.cursor.closed)
        saved = snapshot["devices"][0]["documents"]["dynamicData"]
        self.assertIn("$oid", saved["_id"])
        self.assertIn("$date", saved["received"])
        self.assertEqual(saved["lastupdate"], {"$numberInt": str(UNIX)})
        text = (self.settings.customer_dir / "metadata/mongodb_inventory.json").read_text()
        self.assertNotIn("never-expose", text)
        self.assertNotIn("mongodb://", text)
        self.assertEqual(len(list((self.settings.customer_dir / "metadata/mongodb_inventory_history").glob("*.json"))), 1)

    def test_explicit_database_collection_override(self):
        self.settings.mongodb_database, self.settings.mongodb_collection = "custom", "override"
        _, client, _ = self.capture([])
        self.assertEqual(client.lookups, ["custom", "override"])

    def test_latest_numeric_timestamp_and_all_document_types(self):
        snapshot, _, _ = self.capture([document(timestamp=UNIX + 1, usage=50), document(timestamp=UNIX, usage=10),
                                      document(kind="staticData"), document(kind="deviceStatus")])
        self.assertEqual(snapshot["latest_document_count"], 3)
        self.assertEqual(snapshot["documents_examined"], 4)
        self.assertEqual(snapshot["devices"][0]["documents"]["dynamicData"]["viperdata"]["cpu"]["usageInPercent"], {"$numberInt": "50"})

    def test_no_documents_means_unknown_not_unenrolled(self):
        snapshot, _, _ = self.capture([])
        self.assertEqual(snapshot["devices"][0]["mongo_presence"], "no_documents_observed")
        comparison = compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)
        self.assertEqual(comparison["devices"][0]["status"], "mongo_dynamic_not_observed")
        self.assertIsNone(comparison["devices"][0]["mongo_uptime_seconds"])
        self.assertNotIn("unenrolled", comparison["devices"][0]["status"])

    def test_scope_unions_sql_devices_and_retained_unenrolled_devices(self):
        path = self.settings.customer_dir / "metadata/sql_inventory.json"
        sql = json.loads(path.read_text())
        sql["devices"] = [{"device_id": OTHER_DEVICE}]
        write_json(path, sql)
        snapshot, client, _ = self.capture([document()])
        self.assertEqual(set(client.calls[0][0]["deviceId"]["$in"]), {DEVICE, OTHER_DEVICE})
        self.assertEqual(snapshot["target_device_count"], 2)

    def test_sql_case_normalization_preserves_pm_spelling(self):
        path = self.settings.customer_dir / "metadata/sql_inventory.json"
        sql = json.loads(path.read_text())
        sql["devices"][0]["device_id"] = DEVICE.upper()
        write_json(path, sql)
        snapshot, client, _ = self.capture([document(device=DEVICE.upper())])
        self.assertEqual(snapshot["devices"][0]["device_id"], DEVICE)
        self.assertEqual(snapshot["latest_document_count"], 1)
        self.assertEqual(set(client.calls[0][0]["deviceId"]["$in"]), {DEVICE, DEVICE.upper()})

    def test_invalid_customer_binding_blocks_database_call(self):
        path = self.settings.customer_dir / "customer.json"
        write_json(path, {"customer_identity": "foreign"})
        factory = unittest.mock.Mock()
        with self.assertRaises(ExportError):
            import_mongodb_snapshot(self.settings, client_factory=factory)
        factory.assert_not_called()

    def test_unverified_sql_and_foreign_device_block_database_call(self):
        path = self.settings.customer_dir / "metadata/sql_inventory.json"
        original = json.loads(path.read_text())
        for update in ({"complete": False}, {"customer_identity": "foreign"}, {"devices": [{"device_id": "bad-foreign"}]}):
            with self.subTest(update=update):
                write_json(path, dict(original, **update))
                factory = unittest.mock.Mock()
                with self.assertRaises(MongoInventoryError):
                    import_mongodb_snapshot(self.settings, client_factory=factory)
                factory.assert_not_called()

    def test_changed_pm_csv_blocks_database_call(self):
        (self.settings.customer_dir / "PM/raw_dynamic_data/devices/0.csv").write_text("changed")
        factory = unittest.mock.Mock()
        with self.assertRaises(MongoInventoryError):
            import_mongodb_snapshot(self.settings, client_factory=factory)
        factory.assert_not_called()

    def test_insecure_uri_settings_block_connection(self):
        for option in ("tls=false", "ssl=false", "tlsAllowInvalidCertificates=true", "tlsAllowInvalidHostnames=true", "tlsInsecure=true"):
            with self.subTest(option=option):
                self.settings.mongodb_connection_string = URI.split("?")[0] + "?" + option
                factory = unittest.mock.Mock()
                with self.assertRaises(ConfigError) as error:
                    import_mongodb_snapshot(self.settings, client_factory=factory)
                factory.assert_not_called()
                self.assertNotIn("never-expose", str(error.exception))

    def test_provider_error_redacted_and_old_snapshot_preserved(self):
        self.capture([document()])
        path = self.settings.customer_dir / "metadata/mongodb_inventory.json"
        before = path.read_bytes()
        for use_factory_failure in (False, True):
            with self.subTest(factory=use_factory_failure):
                client = Client(failure=RuntimeError(URI))
                def factory(*args, **kwargs):
                    if use_factory_failure:
                        raise RuntimeError(URI)
                    return client
                with self.assertRaises(MongoInventoryError) as error:
                    import_mongodb_snapshot(self.settings, client_factory=factory)
                self.assertNotIn("never-expose", str(error.exception))
                self.assertNotIn("mongodb://", str(error.exception))
                self.assertEqual(path.read_bytes(), before)

    def test_foreign_device_and_content_type_return_rejected(self):
        for bad in (document(device="aa-foreign"), document(device="not-target-" + IDENTITY), document(kind="arbitrary")):
            with self.subTest(device=bad["deviceId"], kind=bad["contentType"]):
                with self.assertRaises(MongoInventoryError):
                    self.capture([bad])
        self.assertFalse((self.settings.customer_dir / "metadata/mongodb_inventory.json").exists())

    def test_provider_failure_reports_only_safe_class_and_code(self):
        with self.assertRaises(MongoInventoryError) as error:
            self.capture([], failure=OperationFailure(URI, code=13))
        self.assertIn("OperationFailure; code 13", str(error.exception))
        self.assertNotIn("never-expose", str(error.exception))

    def test_source_metadata_changed_during_read_blocks_publish(self):
        path = self.settings.customer_dir / "metadata/sql_inventory.json"
        client = Client([document()])
        def factory(*args, **kwargs):
            path.write_bytes(path.read_bytes() + b"\n")
            return client
        with self.assertRaisesRegex(MongoInventoryError, "changed during"):
            import_mongodb_snapshot(self.settings, client_factory=factory)
        self.assertFalse((self.settings.customer_dir / "metadata/mongodb_inventory.json").exists())

    def test_bounded_documents_stop_without_snapshot(self):
        with self.assertRaisesRegex(MongoInventoryError, "bounded document limit"):
            self.capture([document() for _ in range(21)])
        self.assertFalse((self.settings.customer_dir / "metadata/mongodb_inventory.json").exists())

    def test_invalid_numeric_timestamp_rejected(self):
        for stamp in ("now", float("nan"), True, None):
            with self.subTest(stamp=stamp):
                with self.assertRaises(MongoInventoryError):
                    self.capture([document(timestamp=stamp)])

    def test_comparison_dates_metrics_and_csv_binding(self):
        self.capture([document(timestamp=UNIX + 60)])
        comparison = compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)
        row = comparison["devices"][0]
        self.assertEqual(row["status"], "mongo_newer_observation")
        self.assertEqual(row["export_cpu_usage"], 10)
        self.assertEqual(row["mongo_cpu_usage"], 20)
        self.assertEqual(row["cpu_usage_delta"], 10)
        self.assertEqual(row["export_uptime_seconds"], 100)
        self.assertEqual(row["mongo_uptime_seconds"], 200)
        self.assertEqual(row["peripheral_error_count_delta"], 1)
        self.assertEqual(row["peripheral_healthy_count_delta"], -1)
        self.assertIn("uptime_seconds", row["changed_fields"])
        self.assertEqual(comparison["raw_rows_verified"], 1)
        with patch("customer_statistic.mongodb_inventory._verified_rows", side_effect=AssertionError("must not rescan")):
            self.assertEqual(load_mongodb_comparison(self.settings.customer_dir, IDENTITY), comparison)

    def test_older_and_equal_timestamps(self):
        for stamp, expected in ((UNIX - 60, "mongo_older_observation"), (UNIX, "same_observation_timestamp")):
            self.capture([document(timestamp=stamp)])
            comparison = compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)
            self.assertEqual(comparison["devices"][0]["status"], expected)

    def test_latest_export_row_selected_not_last_file_row(self):
        with tempfile.TemporaryDirectory() as temporary:
            self.settings = fixture(temporary, raw_rows=[raw(logged="2026-12-01T13:00:00Z", usage=33), raw(usage=10)])
            self.capture([document()])
            comparison = compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)
            self.assertEqual(comparison["devices"][0]["export_cpu_usage"], 33)

    def test_missing_metrics_remain_unknown_not_zero(self):
        doc = document()
        doc["viperdata"] = {"peripheral": [{"status": "error"}]}
        self.capture([doc])
        row = compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)["devices"][0]
        self.assertIsNone(row["mongo_cpu_usage"])
        self.assertIsNone(row["mongo_peripheral_count"])
        self.assertIsNone(row["cpu_usage_delta"])
        self.assertNotIn("cpu_usage", row["changed_fields"])

    def test_raw_corruption_preserves_prior_comparison(self):
        self.capture([document()])
        compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)
        comparison = self.settings.customer_dir / "metadata/mongodb_comparison.json"
        before = comparison.read_bytes()
        raw_path = self.settings.customer_dir / "raw/run1/one.jsonl"
        raw_path.write_text(raw_path.read_text().replace('"usageInPercent": 10', '"usageInPercent": 11'))
        with self.assertRaises(ExportError):
            compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)
        self.assertEqual(comparison.read_bytes(), before)

    def test_saved_comparison_detects_changed_snapshots_and_csv(self):
        self.capture([document()])
        compare_mongodb_snapshot(self.settings.customer_dir, IDENTITY)
        for relative in ("metadata/sql_inventory.json", "metadata/mongodb_inventory.json", "metadata/mongodb_comparison.csv"):
            with self.subTest(path=relative):
                path = self.settings.customer_dir / relative
                previous = path.read_bytes()
                path.write_bytes(previous + b"\n")
                with self.assertRaises(MongoInventoryError):
                    load_mongodb_comparison(self.settings.customer_dir, IDENTITY)
                path.write_bytes(previous)


if __name__ == "__main__":
    unittest.main()
