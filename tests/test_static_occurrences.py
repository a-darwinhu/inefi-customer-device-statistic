import csv
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from customer_statistic.exporter import ExportError
from customer_statistic.static_occurrences import COLUMNS, STATIC_OCCURRENCE_FILES, build_static_occurrences, write_static_occurrences


IDENTITY = "customer-one"
START = datetime(2026, 12, 1, tzinfo=timezone.utc)


def stamp(seconds=0):
    return (START+timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def record(seconds=60, device="device-a-customer-one", **extra):
    row = {"record_kind": "static", "event_id": 11005, "data_type": 0,
           "customer_identity": IDENTITY, "device_id": device, "logged_at_utc": stamp(seconds),
           "device_timestamp_utc": stamp(seconds-2), "item_count": 1, "payload_integrity": "structured_chunks",
           "static_data": {"customer": IDENTITY, "deviceId": device, "dataType": 0, "machineName": "DO-NOT-EXPORT"},
           "raw_message": "DO-NOT-EXPORT", "custom_dimensions": {"prop__customerId": IDENTITY, "private": "DO-NOT-EXPORT"}}
    row.update(extra)
    return row


class StaticOccurrencesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.customer = Path(self.temporary.name)/"customer"
        self.customer.mkdir()
        (self.customer/"customer.json").write_text(json.dumps({"customer_identity": IDENTITY}), encoding="utf-8")
        self.parent = {"customer_identity": IDENTITY, "run_id": "main-current", "app_insights_app_id": "app-current", "status": "complete", "start_utc": stamp(), "end_utc": stamp(7200)}
        self.save_parent()

    def save_parent(self):
        (self.customer/"export_manifest.json").write_text(json.dumps(self.parent), encoding="utf-8")

    def source(self, windows):
        entries = {}
        size = 7200/len(windows)
        for index, rows in enumerate(windows):
            path = self.customer/"static"/"static-current"/f"{index}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
            entries[str(index)] = {"status": "complete", "start_utc": stamp(index*size), "end_utc": stamp((index+1)*size),
                                   "path": path.relative_to(self.customer).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                   "row_count": len(rows), "source_record_count": len(rows)}
        total = sum(map(len, windows))
        manifest = {"customer_identity": IDENTITY, "parent_run_id": "main-current", "run_id": "static-current", "app_insights_app_id": "app-current", "status": "complete",
                    "start_utc": stamp(), "end_utc": stamp(7200), "row_count": total, "static_row_count": total, "source_record_count": total, "slices": entries}
        self.save_manifest(manifest)
        return manifest

    def save_manifest(self, manifest):
        (self.customer/"static_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def build(self, **kwargs):
        return build_static_occurrences(self.customer, IDENTITY, **kwargs)

    def test_preserves_all_occurrences_duplicates_devices_and_source_locations(self):
        duplicate = record(70, item_count=5)
        self.source([[record(90), duplicate, deepcopy(duplicate)], [record(3600, device="device-b-customer-one")]])
        result = self.build()
        self.assertTrue(result["available"])
        self.assertEqual(result["summary"]["retained_static_observations"], 4)
        self.assertEqual(result["summary"]["sampling_weighted_rows"], 2)
        self.assertEqual(result["summary"]["devices_with_static_observations"], 2)
        self.assertEqual([row[5] for row in result["observations"][:3]], [2, 3, 1])
        self.assertEqual(result["observations"][0][3], 5)
        self.assertEqual(result["observations"][-1][4:6], [1, 1])
        self.assertNotIn("connectivity", result["columns"])
        self.assertNotIn("DO-NOT-EXPORT", json.dumps(result))
        self.assertNotIn("static_data", json.dumps(result))

    def test_exact_log_precision_and_optional_device_clock_preserved_without_fallback(self):
        first = record(0)
        first["logged_at_utc"] = "2026-12-01T00:00:00.1000001Z"
        first["device_timestamp_utc"] = "2026-12-01T00:00:00.0000001Z"
        second = record(0, device_timestamp_utc=None)
        second["logged_at_utc"] = "2026-12-01T00:00:00.1Z"
        third = record(1, device_timestamp_utc="unparseable")
        self.source([[first, second, third]])
        rows = self.build()["observations"]
        self.assertEqual([row[5] for row in rows], [2, 1, 3])
        self.assertEqual(rows[1][1:3], [first["logged_at_utc"], first["device_timestamp_utc"]])
        self.assertIsNone(rows[0][2])
        self.assertIsNone(rows[2][2])
        self.assertEqual(rows[0][6] & 2, 2)
        self.assertEqual(rows[2][6] & 2, 2)

    def test_unverified_reconstruction_retained_as_occurrence_only_and_flagged(self):
        self.source([[record(payload_integrity="legacy_message_join_unverified")]])
        result = self.build()
        self.assertEqual(result["summary"]["retained_static_observations"], 1)
        self.assertEqual(result["observations"][0][6] & 4, 4)
        self.assertNotIn("eligible", result["columns"])
        self.assertIn("never establishes", result["limitations"][1])

    def test_missing_legacy_supplement_unavailable_no_inventory_substitution_or_writes(self):
        publish = self.customer/"publish"
        publish.mkdir()
        inventory = publish/"device_inventory.json"
        inventory.write_text('{"records":999,"private":"DO-NOT-EXPORT"}', encoding="utf-8")
        before = inventory.read_bytes()
        result = self.build()
        self.assertFalse(result["available"])
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["summary"]["retained_static_observations"], 0)
        self.assertEqual(inventory.read_bytes(), before)
        self.assertEqual(list(publish.iterdir()), [inventory])
        self.assertNotIn("DO-NOT-EXPORT", json.dumps(result))

    def test_parent_expected_checksum_and_supplement_binding_must_match(self):
        for corruption in ("expected_checksum", "customer", "run", "resource", "window", "incomplete"):
            with self.subTest(corruption=corruption):
                manifest = self.source([[record()]])
                kwargs = {}
                if corruption == "expected_checksum": kwargs["expected_parent_manifest_sha256"] = "0"*64
                elif corruption == "customer": manifest["customer_identity"] = "foreign"
                elif corruption == "run": manifest["parent_run_id"] = "old-run"
                elif corruption == "resource": manifest["app_insights_app_id"] = "old-app"
                elif corruption == "window": manifest["end_utc"] = stamp(7201)
                else: manifest["status"] = "running"
                self.save_manifest(manifest)
                with self.assertRaises(ExportError): self.build(**kwargs)

    def test_payload_dimension_canonical_and_suffix_customer_device_identities_checked(self):
        for corruption in ("canonical", "suffix", "payload_customer", "payload_device", "dimension_customer", "dimension_collection", "dimension_device"):
            with self.subTest(corruption=corruption):
                row = record()
                if corruption == "canonical": row["customer_identity"] = "foreign"
                elif corruption == "suffix": row["device_id"] = "device-foreign"
                elif corruption == "payload_customer": row["static_data"]["Customer"] = "foreign"
                elif corruption == "payload_device": row["static_data"]["DeviceID"] = "foreign"
                elif corruption == "dimension_customer": row["custom_dimensions"]["CustomerId"] = "foreign"
                elif corruption == "dimension_collection": row["custom_dimensions"]["prop__collectionId"] = "foreign"
                else: row["custom_dimensions"]["prop__deviceId"] = "foreign"
                self.source([[row]])
                with self.assertRaises(ExportError): self.build()

    def test_nonstatic_types_bad_weights_and_endexclusive_rows_rejected(self):
        for corruption in ("type", "bool_type", "payload_type", "kind", "event", "weight", "end"):
            with self.subTest(corruption=corruption):
                row = record()
                if corruption == "type": row["data_type"] = 1
                elif corruption == "bool_type": row["data_type"] = False
                elif corruption == "payload_type": row["static_data"]["dataType"] = 1
                elif corruption == "kind": row["record_kind"] = "dynamic"
                elif corruption == "event": row["event_id"] = 2100
                elif corruption == "weight": row["item_count"] = True
                else: row["logged_at_utc"] = stamp(7200)
                self.source([[row]])
                with self.assertRaises(ExportError): self.build()

    def test_hash_count_source_count_missing_file_and_unsafe_path_fail_closed(self):
        for corruption in ("hash", "count", "source_count", "missing", "path", "blank"):
            with self.subTest(corruption=corruption):
                manifest = self.source([[record()]])
                entry = manifest["slices"]["0"]
                path = self.customer/entry["path"]
                if corruption == "hash": path.write_text("{}\n", encoding="utf-8")
                elif corruption == "count":
                    for key in ("row_count", "source_record_count"): entry[key] = 2
                    for key in ("row_count", "source_record_count", "static_row_count"): manifest[key] = 2
                elif corruption == "source_count": entry["source_record_count"] = 2
                elif corruption == "missing": path.unlink()
                elif corruption == "path": entry["path"] = "../outside.jsonl"
                else:
                    path.write_text("\n", encoding="utf-8")
                    entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                self.save_manifest(manifest)
                with self.assertRaises(ExportError): self.build()

    def test_leaf_coverage_split_parent_and_zero_row_current_supplement(self):
        manifest = self.source([[], []])
        manifest["slices"]["parent"] = {"status": "split", "start_utc": stamp(), "end_utc": stamp(7200)}
        self.save_manifest(manifest)
        result = self.build()
        self.assertTrue(result["available"])
        self.assertEqual(result["observations"], [])
        for corruption in ("gap", "overlap", "incomplete"):
            with self.subTest(corruption=corruption):
                manifest = self.source([[], []])
                if corruption == "incomplete": manifest["slices"]["1"]["status"] = "failed"
                else: manifest["slices"]["1"]["start_utc"] = stamp(3601 if corruption == "gap" else 3599)
                self.save_manifest(manifest)
                with self.assertRaises(ExportError): self.build()

    def test_portable_writer_bom_csv_formula_escape_and_quality_hashes(self):
        self.source([[record(device="=formula-customer-one"), record(61, item_count=3)]])
        digest = hashlib.sha256((self.customer/"export_manifest.json").read_bytes()).hexdigest()
        result = self.build(expected_parent_manifest_sha256=digest)
        stage = self.customer/".test-stage"
        self.assertEqual(write_static_occurrences(stage, result), list(STATIC_OCCURRENCE_FILES))
        loaded = json.loads((stage/STATIC_OCCURRENCE_FILES[0]).read_text(encoding="utf-8"))
        self.assertEqual(loaded["columns"], list(COLUMNS))
        self.assertEqual(len(loaded["observations"]), 2)
        self.assertTrue((stage/STATIC_OCCURRENCE_FILES[2]).read_bytes().startswith(b"\xef\xbb\xbf"))
        with (stage/STATIC_OCCURRENCE_FILES[2]).open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["device_id"], "'=formula-customer-one")
        self.assertEqual(rows[1]["item_count"], "3")
        quality = json.loads((stage/STATIC_OCCURRENCE_FILES[1]).read_text(encoding="utf-8"))
        self.assertNotIn("observations", quality)
        self.assertEqual(quality["files"][1]["sha256"], hashlib.sha256((stage/STATIC_OCCURRENCE_FILES[2]).read_bytes()).hexdigest())
        for path in stage.iterdir(): self.assertNotIn("DO-NOT-EXPORT", path.read_text(encoding="utf-8-sig"))
