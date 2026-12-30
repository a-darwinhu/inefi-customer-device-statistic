import unittest
from pathlib import Path
import tempfile

from customer_statistic.pm_readme import render_pm_readme
from customer_statistic.pm_workspace import EVIDENCE_FILES, GROUP_EVIDENCE_FILES, MONGODB_EVIDENCE_FILES


DESCRIPTOR = {
    "start_utc": "2026-11-29T03:58:34.024487Z", "end_utc": "2026-12-29T03:58:34.024487Z",
    "device_count": 56, "total_records": 183279, "run_id": "saved-run",
    "group_hierarchy": {"available": True, "observed_at_utc": "2026-12-29T06:49:00Z"},
}
BASE_FILES = ["index.html", "README.md", "analysis.json", "pm_export.json", "workspace_manifest.json",
              "pm_raw_dynamic_data.zip", "raw_dynamic_data/index.csv", "raw_dynamic_data/field_dictionary.csv",
              "raw_dynamic_data/export_info.json", "raw_dynamic_data/README.txt",
              "raw_dynamic_data/devices/device-1.csv", "raw_dynamic_data/devices/device-2.csv"]
AI_FILES = ["ai_summary.md", "ai_summary.facts.json", "ai_summary.metadata.json"]


class PmReadmeTests(unittest.TestCase):
    def render(self, files=None, descriptor=None, available=True, customer="ricohbm"):
        return render_pm_readme(customer, DESCRIPTOR if descriptor is None else descriptor,
                                available_files=BASE_FILES if files is None else files,
                                analysis_context_available=available)

    def test_every_known_generated_file_has_an_individual_meaning(self):
        files = BASE_FILES + list(EVIDENCE_FILES) + list(GROUP_EVIDENCE_FILES) + list(MONGODB_EVIDENCE_FILES) + AI_FILES
        text = self.render(files)
        for name in set(files) - {"raw_dynamic_data/devices/device-1.csv", "raw_dynamic_data/devices/device-2.csv"}:
            with self.subTest(name=name):
                self.assertIn(f"| `{name}` |", text)
        self.assertNotIn("Additional local file", text)
        self.assertEqual(text.count("| `raw_dynamic_data/devices/*.csv` |"), 1)
        self.assertIn("not the full internal RD analysis file", text)
        self.assertIn("not a reconstruction of the full 30-day change history", text)
        self.assertIn("source_file and source_line", text)
        self.assertIn("source JSONL files are not included", text)

    def test_quickstart_and_period_distinguish_raw_window_from_context_week(self):
        text = self.render()
        self.assertIn("open **index.html** in Chrome or Edge", text)
        self.assertIn("work offline", text)
        self.assertIn("Extract the complete folder", text)
        self.assertIn("2026-11-29T03:58:34.024487Z inclusive to 2026-12-29T03:58:34.024487Z exclusive", text)
        self.assertIn("**56**", text)
        self.assertIn("**183,279**", text)
        self.assertIn("shorter context week", text)
        self.assertIn("does not contain the interactive UI", text)
        self.assertIn("in seconds", text)
        self.assertIn("canonical JSON fields preserve original values", text)

    def test_unknown_user_file_is_described_without_interpreting_or_running_it(self):
        text = self.render(BASE_FILES + ["PM notes.txt", "future[check]|<script>`new`.csv"])
        self.assertIn("PM notes.txt", text)
        self.assertIn("future\\[check\\]\\|&lt;script&gt;\\`new\\`.csv", text)
        self.assertNotIn("<script>", text)
        self.assertIn("Ask its author for its purpose", text)
        self.assertNotIn("python main.py", text)
        self.assertNotIn("settings_local.py", text)

    def test_only_present_optional_files_are_listed(self):
        text = self.render(["index.html", "analysis.json"])
        self.assertIn("| `analysis.json` |", text)
        self.assertNotIn("| `mongodb_comparison.csv` |", text)
        self.assertNotIn("| `ai_summary.md` |", text)
        self.assertNotIn("Use **ai_summary.md**", text)
        self.assertNotIn("| `raw_dynamic_data/devices/*.csv` |", text)

    def test_missing_context_and_zero_observations_do_not_claim_health_or_inventory(self):
        text = self.render(["index.html", "analysis.json"],
                           {"device_count": 0, "total_records": 0, "group_hierarchy": {"available": False}}, available=False)
        self.assertIn("Device CSVs: **0**", text)
        self.assertIn("Retained Dynamic Data rows: **0**", text)
        self.assertIn("health-analysis context is unavailable", text)
        self.assertIn("do not mean the devices are healthy", text)
        self.assertIn("Unknown SQL information is not proof of unenrollment", text)
        self.assertIn("complete UTC raw-data window is not listed", text)
        self.assertNotIn("Matching saved health-analysis context is included", text)

    def test_naive_window_is_not_silently_assumed_utc_and_offsets_are_converted(self):
        text = self.render(descriptor={"start_utc": "2026-12-01T00:00:00", "end_utc": "2026-12-02T00:00:00"})
        self.assertIn("complete UTC raw-data window is not listed", text)
        text = self.render(descriptor={"start_utc": "2026-12-01T08:00:00+08:00", "end_utc": "2026-12-02T08:00:00+08:00"})
        self.assertIn("2026-12-01T00:00:00Z inclusive to 2026-12-02T00:00:00Z exclusive", text)

    def test_names_are_escaped_and_outside_paths_are_not_exposed(self):
        text = self.render(["index.html", "../private-settings.txt", "C:\\private\\secret.txt", "/private/file", "raw_dynamic_data\\index.csv"], customer="<PM> [team]|notes")
        self.assertIn("&lt;PM&gt; \\[team\\]\\|notes", text)
        self.assertNotIn("private-settings", text)
        self.assertNotIn("secret.txt", text)
        self.assertNotIn("/private/file", text)
        self.assertIn("| `raw_dynamic_data/index.csv` |", text)

    def test_empty_file_inventory_does_not_invent_an_entry_page(self):
        text = self.render([], {}, available=False)
        self.assertIn("does not list an index.html page", text)
        self.assertIn("No package file inventory was supplied", text)
        self.assertNotIn("open **index.html**", text)

    def test_refresh_regenerates_reader_guide_and_preserves_pm_notes(self):
        from customer_statistic.pm_workspace import build_pm_workspace, refresh_pm_workspace
        from test_pm_workspace import IDENTITY, fixture
        with tempfile.TemporaryDirectory() as directory:
            customer = fixture(Path(directory))
            build_pm_workspace(customer, IDENTITY, "example", progress=None)
            pm = customer / "PM"
            (pm / "README.md").write_text("Old generated guide", encoding="utf-8")
            (pm / "PM notes.txt").write_text("Customer discussion notes", encoding="utf-8")
            refresh_pm_workspace(customer, IDENTITY, "example", progress=None)
            text = (pm / "README.md").read_text(encoding="utf-8")
            self.assertIn("## Start here", text)
            self.assertIn("| `workspace_manifest.json` |", text)
            self.assertIn("| `raw_dynamic_data/export_info.json` |", text)
            self.assertIn("| `raw_dynamic_data/devices/*.csv` |", text)
            self.assertIn("PM notes.txt", text)
            self.assertEqual((pm / "PM notes.txt").read_text(encoding="utf-8"), "Customer discussion notes")


if __name__ == "__main__":
    unittest.main()
