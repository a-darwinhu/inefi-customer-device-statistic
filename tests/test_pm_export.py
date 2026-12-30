import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from customer_statistic.pm_export import (
    PmExportError, device_csv_filename, enrich_device_catalog,
    existing_device_catalog, export_device_csvs,
)


IDENTITY = "test-identity"
START = datetime(2026, 12, 1, tzinfo=timezone.utc)


def stamp(minutes=0):
    return (START + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def record(device="device-A", minutes=0, payload=None, **extra):
    result = {
        "logged_at_utc": stamp(minutes), "device_timestamp_utc": stamp(minutes),
        "device_id": device, "customer_identity": IDENTITY, "customer_name": "customer",
        "record_kind": "dynamic", "data_type": 1, "event_id": 11005, "item_count": 1,
        "operation_id": "test-operation", "payload_integrity": "structured_chunks",
        "dynamic_data": payload if payload is not None else {"DataType": 1, "systemUpTime": 3600},
        "raw_message": "original trace message", "custom_dimensions": {"source": "test"},
    }
    result.update(extra)
    return result


def source(root, windows):
    customer = Path(root) / "customer"
    customer.mkdir()
    (customer / "customer.json").write_text(json.dumps({"customer_identity": IDENTITY, "customer_name": "customer"}))
    entries = {}
    for i, rows in enumerate(windows):
        raw = customer / "raw" / "current" / f"window{i}.jsonl"
        raw.parent.mkdir(parents=True, exist_ok=True)
        data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()
        raw.write_bytes(data)
        connection = customer / "connection" / "current" / f"window{i}.jsonl"
        connection.parent.mkdir(parents=True, exist_ok=True)
        connection.write_bytes(b"")
        entries[str(i)] = {
            "status": "complete", "start_utc": stamp(i*60), "end_utc": stamp((i+1)*60),
            "path": raw.relative_to(customer).as_posix(), "sha256": hashlib.sha256(data).hexdigest(),
            "row_count": len(rows), "connection_path": connection.relative_to(customer).as_posix(),
            "connection_sha256": hashlib.sha256(b"").hexdigest(), "connection_row_count": 0,
            "source_record_count": len(rows), "non_dynamic_count": 0, "unparsed_count": 0,
        }
    count = sum(len(rows) for rows in windows)
    manifest = {"customer_identity": IDENTITY, "customer_name": "customer", "run_id": "current",
                "status": "complete", "start_utc": stamp(), "end_utc": stamp(len(windows)*60),
                "row_count": count, "connection_row_count": 0, "source_record_count": count,
                "non_dynamic_count": 0, "unparsed_count": 0, "slices": entries}
    (customer / "export_manifest.json").write_text(json.dumps(manifest))
    return customer, manifest


def csv_rows(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def published_package(customer):
    stage = customer / ".pm-stage-rd-test"
    descriptor = export_device_csvs(customer, IDENTITY, "customer", output_dir=stage)
    publish = customer / "publish"
    publish.mkdir(exist_ok=True)
    for name in ("raw_dynamic_data", "pm_raw_dynamic_data.zip"):
        (stage / name).replace(publish / name)
    stage.rmdir()
    (publish / "rd_export.json").write_text(json.dumps(descriptor), encoding="utf-8")
    return publish, descriptor


class PmExportTests(unittest.TestCase):
    def test_existing_published_package_is_verified_without_pm_or_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record(), record("device-B", 3)]])
            publish, descriptor = published_package(customer)
            self.assertFalse((customer / "PM").exists())
            before = {str(path.relative_to(customer)): (path.stat().st_mtime_ns, path.read_bytes())
                      for path in customer.rglob("*") if path.is_file()}
            result = existing_device_catalog(customer, IDENTITY, output_dir=publish)
            for actual, original in zip(result["devices"], descriptor["devices"]):
                self.assertEqual({key: actual[key] for key in original}, original)
            self.assertEqual(result["total_records"], 2)
            self.assertFalse((customer / "PM").exists())
            after = {str(path.relative_to(customer)): (path.stat().st_mtime_ns, path.read_bytes())
                     for path in customer.rglob("*") if path.is_file()}
            self.assertEqual(before, after)

    def test_existing_pm_default_remains_read_only_and_uses_pm_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record()]])
            descriptor = export_device_csvs(customer, IDENTITY, "customer")
            (customer / "PM/pm_export.json").write_text(json.dumps(descriptor), encoding="utf-8")
            result = existing_device_catalog(customer, IDENTITY)
            self.assertEqual(result["archive_sha256"], descriptor["archive_sha256"])
            for actual, original in zip(result["devices"], descriptor["devices"]):
                self.assertEqual({key: actual[key] for key in original}, original)

    def test_existing_package_folder_and_catalog_pairs_are_fixed(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record()]])
            publish, _ = published_package(customer)
            cases = [(publish, "pm_export.json"), (publish, "../rd_export.json"),
                     (customer / "PM", "rd_export.json"), (customer / "raw", None),
                     (publish / "child", "rd_export.json"), (Path(tmp), "rd_export.json")]
            for folder, name in cases:
                with self.subTest(folder=folder, name=name), self.assertRaises(PmExportError):
                    existing_device_catalog(customer, IDENTITY, output_dir=folder, catalog_name=name)

    def test_existing_package_aliases_are_rejected(self):
        for alias_name in ("folder", "rd_export.json", "raw_dynamic_data/index.csv",
                           "pm_raw_dynamic_data.zip", "device_csv"):
            with self.subTest(alias=alias_name), tempfile.TemporaryDirectory() as tmp:
                customer, _ = source(tmp, [[record()]])
                publish, descriptor = published_package(customer)
                aliased = publish if alias_name == "folder" else publish / (
                    descriptor["devices"][0]["relative_path"] if alias_name == "device_csv" else alias_name)
                resolve = Path.resolve

                def alias(path, *args, **kwargs):
                    if path == aliased:
                        return customer / "different-target"
                    return resolve(path, *args, **kwargs)

                with patch.object(Path, "resolve", autospec=True, side_effect=alias):
                    with self.assertRaises(PmExportError):
                        existing_device_catalog(customer, IDENTITY, output_dir=publish)

    def test_existing_supporting_files_must_match_the_archive(self):
        for name in ("index.csv", "field_dictionary.csv", "README.txt", "export_info.json"):
            with self.subTest(file=name), tempfile.TemporaryDirectory() as tmp:
                customer, _ = source(tmp, [[record()]])
                publish, _ = published_package(customer)
                path = publish / "raw_dynamic_data" / name
                path.write_bytes(path.read_bytes() + b"tampered")
                with self.assertRaises(PmExportError):
                    existing_device_catalog(customer, IDENTITY, output_dir=publish)
                self.assertTrue(path.read_bytes().endswith(b"tampered"))

    def test_existing_device_hash_cannot_be_changed_independently_of_zip_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record()]])
            publish, descriptor = published_package(customer)
            row = descriptor["devices"][0]
            path = publish / row["relative_path"]
            path.write_bytes(path.read_bytes() + b"\r\n")
            row["size_bytes"] = path.stat().st_size
            row["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            (publish / "rd_export.json").write_text(json.dumps(descriptor), encoding="utf-8")
            with self.assertRaises(PmExportError):
                existing_device_catalog(customer, IDENTITY, output_dir=publish)

    def test_existing_corrupt_zip_is_rejected_even_if_outer_hash_is_updated(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record()]])
            publish, descriptor = published_package(customer)
            archive = publish / "pm_raw_dynamic_data.zip"
            archive.write_bytes(b"not a zip archive")
            descriptor["archive_size_bytes"] = archive.stat().st_size
            descriptor["archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
            (publish / "rd_export.json").write_text(json.dumps(descriptor), encoding="utf-8")
            with self.assertRaises(PmExportError):
                existing_device_catalog(customer, IDENTITY, output_dir=publish)

    def test_bound_static_inventory_and_current_manual_fields_enrich_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, manifest = source(tmp, [[record()]])
            publish = customer / "publish"
            publish.mkdir()
            inventory = {"customer_identity": IDENTITY, "parent_run_id": manifest["run_id"],
                         "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                         "devices": [{"device_id": "device-A", "label": "Static terminal", "device_name": "Static terminal", "model": "Product V5",
                                      "manufacturer": "Manufacturer is separate", "group_name": "", "enrolled_at_utc": "",
                                      "static_observed_at_utc": stamp(2), "static_age_hours_at_window_end": 1.1,
                                      "expected_static_interval_minutes": 60, "static_snapshot_older_than_expected_interval": True,
                                      "metadata_source": {"label": {"kind": "static_snapshot", "field_path": "machineName"},
                                                          "model": {"kind": "static_snapshot", "field_path": "productName"}}}]}
            (publish / "device_inventory.json").write_text(json.dumps(inventory))
            (customer / "metadata").mkdir()
            (customer / "metadata/devices.csv").write_text(
                "device_id,label,group_name,enrolled_at_utc\ndevice-A,Manual name,Ely S0836,2026-11-15T08:00:00Z\n")
            result = export_device_csvs(customer, IDENTITY, "customer")
            row = result["devices"][0]
            self.assertEqual(row["device_name"], "Manual name")
            self.assertEqual(row["model"], "Product V5")
            self.assertEqual(row["group_name"], "Ely S0836")
            self.assertEqual(datetime.fromisoformat(row["enrolled_at_utc"].replace("Z", "+00:00")),
                             datetime(2026, 11, 15, 8, tzinfo=timezone.utc))
            self.assertEqual(row["metadata_source"]["label"]["kind"], "manual_csv")
            self.assertEqual(row["metadata_source"]["model"]["kind"], "static_snapshot")
            self.assertTrue(row["static_snapshot_older_than_expected_interval"])
            index = csv_rows(customer / "PM/raw_dynamic_data/index.csv")[0]
            self.assertEqual(index["model"], "Product V5")
            self.assertEqual(index["device_name"], "Manual name")
            raw = csv_rows(customer / "PM" / row["relative_path"])[0]
            self.assertNotIn("enrolled_at_utc", raw)

    def test_foreign_stale_and_unbound_inventory_are_not_reused(self):
        for mismatch in ("customer_identity", "parent_run_id", "start_utc", "missing_identity"):
            with self.subTest(mismatch=mismatch), tempfile.TemporaryDirectory() as tmp:
                customer, manifest = source(tmp, [[record()]])
                inventory = {"customer_identity": IDENTITY, "parent_run_id": manifest["run_id"],
                             "start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"],
                             "devices": [{"device_id": "device-A", "label": "MUST-NOT-REUSE", "model": "MUST-NOT-REUSE"}]}
                if mismatch == "missing_identity":
                    inventory.pop("customer_identity")
                else:
                    inventory[mismatch] = "other-customer" if mismatch == "customer_identity" else "other-run" if mismatch == "parent_run_id" else stamp(-60)
                (customer / "publish").mkdir()
                (customer / "publish/device_inventory.json").write_text(json.dumps(inventory))
                result = export_device_csvs(customer, IDENTITY, "customer")
                self.assertEqual(result["devices"][0]["label"], "")
                self.assertEqual(result["devices"][0]["model"], "")
                self.assertFalse(result["metadata_join"]["binding_verified"])

    def test_catalog_enrichment_is_read_only_and_can_use_matching_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, manifest = source(tmp, [[record()]])
            descriptor = export_device_csvs(customer, IDENTITY, "customer")
            before = {str(p.relative_to(customer)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                      for p in customer.rglob("*") if p.is_file()}
            context = {"customer_identity": IDENTITY, "window": {"start_utc": manifest["start_utc"], "end_utc": manifest["end_utc"]},
                       "summary": {"records_used": 1}, "devices": [{"device_id": "device-A", "label": "Context name", "model": "Context model"}]}
            enriched = enrich_device_catalog(customer, descriptor, IDENTITY, analysis_context=context)
            self.assertEqual(enriched["devices"][0]["device_name"], "Context name")
            self.assertEqual(enriched["devices"][0]["model"], "Context model")
            self.assertEqual(descriptor["devices"][0]["label"], "")
            after = {str(p.relative_to(customer)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                     for p in customer.rglob("*") if p.is_file()}
            self.assertEqual(before, after)
            context["window"]["end_utc"] = stamp(120)
            rejected = enrich_device_catalog(customer, descriptor, IDENTITY, analysis_context=context)
            self.assertEqual(rejected["devices"][0]["label"], "")

    def test_every_record_and_duplicate_preserved_in_sorted_per_device_files(self):
        duplicate = record(minutes=2)
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[duplicate, record("device-B", 3), record(minutes=1), duplicate], [record(minutes=70)]])
            # An old run must not be discovered by scanning the raw directory.
            stale = customer / "raw" / "unlisted.jsonl"
            stale.write_text(json.dumps(record("old-device")) + "\n")
            result = export_device_csvs(customer, IDENTITY, "customer")
            self.assertEqual(result["total_records"], 5)
            self.assertEqual(result["device_count"], 2)
            a = next(item for item in result["devices"] if item["device_id"] == "device-A")
            rows = csv_rows(customer / "PM" / a["relative_path"])
            self.assertEqual(len(rows), 4)
            self.assertEqual([row["logged_at_utc"] for row in rows], [stamp(1), stamp(2), stamp(2), stamp(70)])
            self.assertEqual([row["source_line"] for row in rows[:3]], ["3", "1", "4"])
            self.assertTrue((customer / "PM" / a["relative_path"]).read_bytes().startswith(b"\xef\xbb\xbf"))
            all_headers = [list(csv_rows(customer / "PM" / item["relative_path"])[0]) for item in result["devices"]]
            self.assertEqual(all_headers[0], all_headers[1])
            self.assertNotIn("old-device", [item["device_id"] for item in result["devices"]])

    def test_nested_arrays_future_fields_raw_placeholders_and_formula_originals(self):
        payload = {"DataType": 1, "systemUpTime": 7200, "CPU": {"temperature": -999},
                   "a.b": {"c": 1}, "a": {"b": {"c": 2}}, "a\\b": 3,
                   "peripheral": [{"name": "印表機,一\nsecond line", "message": "=unsafe"}],
                   "note": "=HYPERLINK(\"https://invalid\")", "null": None, "empty": ""}
        row = record(payload=payload, raw_message="=untrusted source message", new_envelope_field={"future": True})
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[row]])
            result = export_device_csvs(customer, IDENTITY, "customer")
            output = csv_rows(customer / "PM" / result["devices"][0]["relative_path"])[0]
            self.assertEqual(output["dynamic.a\\.b.c"], "1")
            self.assertEqual(output["dynamic.a.b.c"], "2")
            self.assertEqual(output["dynamic.a\\\\b"], "3")
            self.assertEqual(output["dynamic.CPU.temperature"], "-999")
            self.assertEqual(output["dynamic.systemUpTime"], "7200")
            self.assertTrue(output["dynamic.note"].startswith("'="))
            self.assertTrue(output["raw_message"].startswith("'="))
            self.assertEqual(json.loads(output["dynamic_data_json"]), payload)
            self.assertEqual(json.loads(output["dynamic.peripheral"]), payload["peripheral"])
            self.assertEqual(json.loads(output["source_record_json"]), row)
            self.assertEqual(json.loads(output["custom_dimensions_json"]), row["custom_dimensions"])
            self.assertGreater(result["formula_protected_cells"], 0)
            self.assertIn("SECONDS", (customer / "PM/raw_dynamic_data/README.txt").read_text())

    def test_distinct_windows_safe_device_filenames_and_stage_output(self):
        ids = ["../device", "..\\device", "Case", "case", "CON", "=unsafe", "裝置"]
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record(device, i) for i, device in enumerate(ids)]])
            stage = customer / ".pm-stage-test"
            result = export_device_csvs(customer, IDENTITY, "customer", output_dir=stage)
            names = [item["file_name"] for item in result["devices"]]
            self.assertEqual(len(set(name.casefold() for name in names)), len(ids))
            self.assertTrue(all("/" not in name and "\\" not in name and name.startswith("device_") for name in names))
            self.assertTrue(all((stage / item["relative_path"]).is_file() for item in result["devices"]))
            self.assertFalse((customer / "PM").exists())

    def test_hash_mismatch_keeps_existing_pm_and_publish_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, manifest = source(tmp, [[record()]])
            pm = customer / "PM"
            (pm / "raw_dynamic_data").mkdir(parents=True)
            sentinel = pm / "raw_dynamic_data/sentinel.txt"
            sentinel.write_text("previous PM generation")
            archive = pm / "pm_raw_dynamic_data.zip"
            archive.write_bytes(b"previous archive")
            publish = customer / "publish"
            publish.mkdir()
            report = publish / "report.html"
            report.write_text("existing report")
            (customer / manifest["slices"]["0"]["path"]).write_text(json.dumps(record(minutes=1)) + "\n")
            with self.assertRaises(PmExportError):
                export_device_csvs(customer, IDENTITY, "customer")
            self.assertEqual(sentinel.read_text(), "previous PM generation")
            self.assertEqual(archive.read_bytes(), b"previous archive")
            self.assertEqual(report.read_text(), "existing report")
            self.assertFalse((pm / ".csv-export.lock").exists())
            self.assertEqual(list(pm.glob(".csv-stage-*")), [])

    def test_current_source_counts_coverage_and_customer_are_strict(self):
        for problem in ("wrong_customer", "missing_window", "count_mismatch", "partial"):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as tmp:
                customer, manifest = source(tmp, [[record()], [record(minutes=70)]])
                if problem == "wrong_customer":
                    manifest["customer_identity"] = "other"
                elif problem == "missing_window":
                    manifest["slices"].pop("0")
                elif problem == "count_mismatch":
                    manifest["row_count"] += 1
                else:
                    manifest["status"] = "failed"
                (customer / "export_manifest.json").write_text(json.dumps(manifest))
                with self.assertRaises(PmExportError):
                    export_device_csvs(customer, IDENTITY, "customer")

    def test_zip_has_every_data_file_and_matching_info_and_index_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record(), record("device-B", 1)]])
            result = export_device_csvs(customer, IDENTITY, "customer")
            base = customer / "PM"
            with zipfile.ZipFile(base / result["archive_path"]) as bundle:
                self.assertIsNone(bundle.testzip())
                expected = {path.relative_to(base).as_posix() for path in (base / "raw_dynamic_data").rglob("*") if path.is_file()}
                self.assertEqual(set(bundle.namelist()), expected)
                self.assertEqual(bundle.read("raw_dynamic_data/export_info.json"), (base / "raw_dynamic_data/export_info.json").read_bytes())
            index = csv_rows(base / result["index_path"])
            self.assertEqual(sum(int(row["record_count"]) for row in index), result["total_records"])

    def test_output_cannot_target_publish_source_data_or_customer_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record()]])
            for target in (customer, customer / "publish", customer / "raw", Path(tmp) / "external"):
                with self.subTest(target=target), self.assertRaises(PmExportError):
                    export_device_csvs(customer, IDENTITY, "customer", output_dir=target)

    def test_failed_final_zip_install_rolls_back_existing_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[record()]])
            pm = customer / "PM"
            (pm / "raw_dynamic_data").mkdir(parents=True)
            (pm / "raw_dynamic_data/old.txt").write_text("original")
            (pm / "pm_raw_dynamic_data.zip").write_bytes(b"old archive")
            original = Path.replace
            failed = []
            def fail_once(source_path, destination):
                if source_path.name == "pm_raw_dynamic_data.zip" and source_path.parent.name.startswith(".csv-stage-") and not failed:
                    failed.append(True)
                    raise PermissionError("simulated final rename failure")
                return original(source_path, destination)
            with patch.object(Path, "replace", autospec=True, side_effect=fail_once):
                with self.assertRaises(PermissionError):
                    export_device_csvs(customer, IDENTITY, "customer")
            self.assertEqual((pm / "raw_dynamic_data/old.txt").read_text(), "original")
            self.assertEqual((pm / "pm_raw_dynamic_data.zip").read_bytes(), b"old archive")

    def test_output_alias_preflight_preserves_both_old_targets(self):
        for alias_name in ("pm_raw_dynamic_data.zip", ".csv-history"):
            with self.subTest(alias=alias_name), tempfile.TemporaryDirectory() as tmp:
                customer, _ = source(tmp, [[record()]])
                pm = customer / "PM"
                (pm / "raw_dynamic_data").mkdir(parents=True)
                (pm / "raw_dynamic_data/old.txt").write_text("original")
                (pm / "pm_raw_dynamic_data.zip").write_bytes(b"old archive")
                original = Path.resolve
                def alias(path, *args, **kwargs):
                    if path == pm / alias_name:
                        return pm / "other-target"
                    return original(path, *args, **kwargs)
                with patch.object(Path, "resolve", autospec=True, side_effect=alias):
                    with self.assertRaises(PmExportError):
                        export_device_csvs(customer, IDENTITY, "customer")
                self.assertEqual((pm / "raw_dynamic_data/old.txt").read_text(), "original")
                self.assertEqual((pm / "pm_raw_dynamic_data.zip").read_bytes(), b"old archive")

    def test_valid_empty_export_produces_zero_device_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            customer, _ = source(tmp, [[]])
            result = export_device_csvs(customer, IDENTITY, "customer")
            self.assertEqual(result["total_records"], 0)
            self.assertEqual(result["device_count"], 0)
            self.assertTrue((customer / "PM/pm_raw_dynamic_data.zip").is_file())


if __name__ == "__main__":
    unittest.main()

