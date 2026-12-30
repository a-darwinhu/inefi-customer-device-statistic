"""Named releases survive refresh, version bumps and whole-folder PM builds."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from customer_statistic.dashboard_versions import stage_dashboard_versions
from customer_statistic.exporter import ExportError, file_hash
from customer_statistic.pm_workspace import build_pm_workspace, refresh_pm_workspace
from customer_statistic.publish_workspace import refresh_publish_workspace
from test_pm_workspace import fixture, IDENTITY


def page(version, body=""):
    return f'<small aria-label="Dashboard version {version}">{version}</small>{body}'.encode()


class DashboardVersionTests(unittest.TestCase):
    def test_stage_archives_exact_previous_bytes_and_refreshes_only_current_named_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output, stage = root / "output", root / "stage"
            output.mkdir()
            stage.mkdir()
            before = page("V1.4", "OLD EMBEDDED DATA")
            (output / "index.html").write_bytes(before)
            current = page("V1.5", "NEW")
            result = stage_dashboard_versions(output, stage, current, "V1.5", {"customer_identity": "test"})
            self.assertEqual((stage / "index_V1.4.html").read_bytes(), before)
            self.assertEqual((stage / "index_V1.5.html").read_bytes(), current)
            for name in result["install_files"]:
                (stage / name).replace(output / name)
            (output / "index.html").write_bytes(current)
            digest = file_hash(output / "index_V1.4.html")
            changed = page("V1.5", "SAME VERSION REFRESH")
            refreshed = stage_dashboard_versions(output, stage, changed, "V1.5", {"customer_identity": "test"})
            self.assertNotIn("index_V1.4.html", refreshed["install_files"])
            self.assertEqual(file_hash(output / "index_V1.4.html"), digest)
            self.assertEqual((stage / "index_V1.5.html").read_bytes(), changed)
            self.assertEqual((output / "index.html").read_bytes(), current, "Staging must not mutate installed files")

    def test_conflicting_previous_archive_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output, stage = root / "output", root / "stage"
            output.mkdir()
            stage.mkdir()
            (output / "index.html").write_bytes(page("V1.4", "original"))
            (output / "index_V1.4.html").write_bytes(page("V1.4", "different"))
            with self.assertRaises(ExportError):
                stage_dashboard_versions(output, stage, page("V1.5"), "V1.5", {})
            self.assertEqual((output / "index_V1.4.html").read_bytes(), page("V1.4", "different"))

    def test_non_file_named_target_and_unsafe_version_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output, stage = root / "output", root / "stage"
            output.mkdir()
            stage.mkdir()
            (output / "index_V1.4.html").mkdir()
            for version in ("V1.5", "../../escape"):
                with self.subTest(version=version), self.assertRaises(ExportError):
                    stage_dashboard_versions(output, stage, page("V1.5"), version, {})

    def test_stale_build_cannot_overwrite_an_older_frozen_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output, stage = root / "output", root / "stage"
            output.mkdir()
            stage.mkdir()
            (output / "index.html").write_bytes(page("V1.10"))
            (output / "index_V1.9.html").write_bytes(page("V1.9", "frozen"))
            with self.assertRaises(ExportError):
                stage_dashboard_versions(output, stage, page("V1.9", "stale build"), "V1.9", {})
            self.assertEqual((output / "index_V1.9.html").read_bytes(), page("V1.9", "frozen"))

    def test_missing_recorded_comparison_release_stops_refresh(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output, stage = root / "output", root / "stage"
            output.mkdir()
            stage.mkdir()
            result = stage_dashboard_versions(output, stage, page("V1.4"), "V1.4", {})
            for name in result["install_files"]:
                (stage / name).replace(output / name)
            (output / "index_V1.4.html").unlink()
            with self.assertRaises(ExportError):
                stage_dashboard_versions(output, stage, page("V1.5"), "V1.5", {})

    def test_both_workspaces_keep_previous_release_and_pm_rebuild_carries_versions_forward(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            with patch("customer_statistic.dashboard.DASHBOARD_VERSION", "V1.4"):
                build_pm_workspace(customer, IDENTITY, "example", progress=None)
                refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
            old = {name: file_hash(customer / name / "index.html") for name in ("publish", "PM")}
            with patch("customer_statistic.dashboard.DASHBOARD_VERSION", "V1.5"):
                refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
                refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
                for name in ("publish", "PM"):
                    output = customer / name
                    self.assertEqual(file_hash(output / "index_V1.4.html"), old[name])
                    self.assertEqual(file_hash(output / "index_V1.5.html"), file_hash(output / "index.html"))
                    catalog = json.loads((output / "dashboard_versions.json").read_text())
                    self.assertEqual(catalog["current_version"], "V1.5")
                    self.assertEqual(len(catalog["versions"]), 2)
                    self.assertEqual(catalog["versions"][1]["binding"]["export_run_id"], "test-run")
                build_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual(file_hash(customer / "PM/index_V1.4.html"), old["PM"])

    def test_failed_refresh_rolls_back_latest_named_release_and_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            with patch("customer_statistic.dashboard.DASHBOARD_VERSION", "V1.4"):
                build_pm_workspace(customer, IDENTITY, "example", progress=None)
            pm = customer / "PM"
            names = ("index.html", "index_V1.4.html", "dashboard_versions.json", "workspace_manifest.json")
            before = {name: file_hash(pm / name) for name in names}
            original = Path.replace
            def fail_final_index(path, target):
                if path.name == "index.html" and path.parent.name.startswith(".pm-stage-"):
                    raise OSError("simulated final install failure")
                return original(path, target)
            with patch("customer_statistic.dashboard.DASHBOARD_VERSION", "V1.5"), patch.object(Path, "replace", fail_final_index):
                with self.assertRaises(OSError):
                    refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            self.assertEqual({name: file_hash(pm / name) for name in names}, before)
            self.assertFalse((pm / "index_V1.5.html").exists())

    def test_patch_release_preserves_v14_and_v15_in_both_workspaces_and_pm_rebuild(self):
        with tempfile.TemporaryDirectory() as temporary:
            customer = fixture(Path(temporary))
            expected = {}
            for version in ("V1.4", "V1.5", "V1.5.1"):
                with patch("customer_statistic.dashboard.DASHBOARD_VERSION", version):
                    if not (customer / "PM").exists():
                        build_pm_workspace(customer, IDENTITY, "example", progress=None)
                    else:
                        refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
                    refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
                for area in ("PM", "publish"):
                    expected[f"{area}/index_{version}.html"] = file_hash(customer / area / "index.html")
            with patch("customer_statistic.dashboard.DASHBOARD_VERSION", "V1.5.1"):
                build_pm_workspace(customer, IDENTITY, "example", progress=None)
            for path, digest in expected.items():
                self.assertEqual(file_hash(customer / path), digest)
            for area in ("PM", "publish"):
                catalog = json.loads((customer / area / "dashboard_versions.json").read_text())
                self.assertEqual([entry["version"] for entry in catalog["versions"]], ["V1.4", "V1.5", "V1.5.1"])


if __name__ == "__main__":
    unittest.main()
