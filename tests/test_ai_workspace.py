"""Explicit AI generation must remain bound, aggregate-only and output-only."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from customer_statistic.ai_workspace import (
    AI_FILES, generate_ai_summary, load_ai_summary, source_hashes, write_ai_evidence,
)
from customer_statistic.exporter import ExportError, file_hash
from customer_statistic.integrations import IntegrationError
from customer_statistic.pm_workspace import build_pm_workspace
from customer_statistic.publish_workspace import refresh_publish_workspace
from test_pm_groups_integration import sql_snapshot
from test_pm_workspace import IDENTITY, fixture


RESPONSE = {"content": [{"type": "text", "text": "## Executive conclusion\nTwo retained readings support a review."}],
            "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 8}}


def fingerprint(paths):
    return {str(path): (path.stat().st_mtime_ns, file_hash(path)) for path in paths}


class AiWorkspaceTests(unittest.TestCase):
    def prepare(self, directory):
        customer = fixture(Path(directory))
        sql_snapshot(customer)
        build_pm_workspace(customer, IDENTITY, "example", progress=None)
        refresh_publish_workspace(customer, IDENTITY, "example", progress=None)
        settings = SimpleNamespace(customer_dir=customer, customer_identity=IDENTITY, customer_name="example",
                                   anthropic_key="private-anthropic-key", anthropic_model="configured-model",
                                   anthropic_workspace_id="private-workspace")
        return customer, settings

    def generate(self, settings, **kwargs):
        with patch("customer_statistic.integrations._request_json", return_value=RESPONSE) as request:
            path = generate_ai_summary(settings, progress=None, **kwargs)
        return path, request

    def test_generation_uses_bound_aggregates_and_leaves_historical_and_pm_data_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            customer, settings = self.prepare(directory)
            paths = [customer / "publish/analysis.json", customer / "publish/device_summary.csv"]
            paths += [path for path in (customer / "PM").rglob("*") if path.is_file()]
            before = fingerprint(paths)
            binding = source_hashes(customer)
            path, request = self.generate(settings)
            self.assertEqual(path, customer / "publish/ai_summary.md")
            self.assertEqual(fingerprint(paths), before)
            metadata = json.loads(path.with_suffix(".metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["source_binding"], binding)
            self.assertEqual(metadata["facts_sha256"], file_hash(path.with_suffix(".facts.json")))
            self.assertEqual(metadata["summary_sha256"], file_hash(path))
            facts = json.loads(path.with_suffix(".facts.json").read_text(encoding="utf-8"))
            self.assertEqual(facts["current_sql"]["sql_device_count"], 2)
            self.assertEqual(facts["current_sql"]["raw_device_count"], 1)
            self.assertEqual(facts["latest_mongodb"], {"available": False})
            self.assertIn("Executive conclusion", request.call_args.args[3]["system"])
            request_body = json.dumps(request.call_args.args[3])
            for private in (IDENTITY, "device-1", "sql-only-device", "Current SQL terminal", "Ely S0836",
                            "Original logged message", "private-anthropic-key", "private-workspace"):
                self.assertNotIn(private, request_body)
            self.assertTrue(load_ai_summary(customer, IDENTITY)["available"])
            self.assertFalse((customer / ".export.lock").exists())

    def test_generation_reads_report_context_without_loading_canonical_analysis_json(self):
        with tempfile.TemporaryDirectory() as directory:
            customer, settings = self.prepare(directory)
            analysis = (customer / "publish/analysis.json").resolve()
            original = Path.read_text
            original_open = Path.open

            class HeaderOnly:
                def __init__(self, handle):
                    self.handle, self.read_bytes = handle, 0

                def __enter__(self):
                    self.handle.__enter__()
                    return self

                def __exit__(self, *args):
                    return self.handle.__exit__(*args)

                def read(self, size=-1):
                    if size < 0 or self.read_bytes + size > 65536:
                        raise AssertionError("Only a bounded analysis header may be read as text")
                    self.read_bytes += size
                    return self.handle.read(size)

                def __getattr__(self, name):
                    return getattr(self.handle, name)

            def bounded_read(path, *args, **kwargs):
                if path.resolve() == analysis:
                    raise AssertionError("Full canonical analysis JSON must not be read into memory")
                return original(path, *args, **kwargs)

            def bounded_open(path, *args, **kwargs):
                handle = original_open(path, *args, **kwargs)
                mode = args[0] if args else kwargs.get("mode", "r")
                return HeaderOnly(handle) if path.resolve() == analysis and "b" not in mode else handle

            with patch.object(Path, "read_text", autospec=True, side_effect=bounded_read), \
                 patch.object(Path, "open", autospec=True, side_effect=bounded_open):
                path, _ = self.generate(settings)
            self.assertTrue(path.is_file())

    def test_pm_evidence_contains_only_three_generated_data_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            customer, settings = self.prepare(directory)
            self.generate(settings)
            stage = customer / "ai-output-stage"
            stage.mkdir()
            context = {}
            copied = write_ai_evidence(customer, stage, context, IDENTITY)
            self.assertEqual(set(copied), set(AI_FILES))
            self.assertEqual({path.name for path in stage.iterdir()}, set(AI_FILES))
            self.assertEqual(context["ai_summary"]["audience"], "pm")
            self.assertIn("Executive conclusion", context["ai_summary"]["text"])
            for name in AI_FILES:
                self.assertEqual((stage / name).read_bytes(), (customer / "publish" / name).read_bytes())
                encoded = (stage / name).read_text(encoding="utf-8")
                self.assertNotIn("private-anthropic-key", encoded)
                self.assertNotIn("private-workspace", encoded)
            metadata = json.loads((stage / "ai_summary.metadata.json").read_text(encoding="utf-8"))
            self.assertNotIn("system_prompt", metadata)
            self.assertTrue(metadata["system_prompt_sha256"])
            self.assertFalse(list(stage.glob("*.py")))

    def test_changed_or_incomplete_ai_pack_is_omitted_instead_of_reusing_old_context(self):
        for target in ("ai_summary.md", "ai_summary.facts.json", "ai_summary.metadata.json", "missing-facts", "truncated-response"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                customer, settings = self.prepare(directory)
                self.generate(settings)
                if target == "truncated-response":
                    path = customer / "publish/ai_summary.metadata.json"
                    metadata = json.loads(path.read_text(encoding="utf-8"))
                    metadata["stop_reason"] = "max_tokens"
                    path.write_text(json.dumps(metadata), encoding="utf-8")
                elif target == "missing-facts":
                    (customer / "publish/ai_summary.facts.json").unlink()
                elif target == "ai_summary.metadata.json":
                    path = customer / "publish" / target
                    metadata = json.loads(path.read_text(encoding="utf-8"))
                    metadata["source_binding"]["analysis_sha256"] = "0" * 64
                    path.write_text(json.dumps(metadata), encoding="utf-8")
                else:
                    with (customer / "publish" / target).open("ab") as handle:
                        handle.write(b"\nchanged")
                with self.assertRaises(ExportError):
                    load_ai_summary(customer, IDENTITY)
                stage = customer / "ai-output-stage"
                stage.mkdir()
                context = {"ai_summary": {"text": "old stale draft"}}
                self.assertEqual(write_ai_evidence(customer, stage, context, IDENTITY), [])
                self.assertNotIn("ai_summary", context)
                self.assertEqual(list(stage.iterdir()), [])

    def test_changed_deterministic_source_invalidates_draft_and_customer_identity_is_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            customer, settings = self.prepare(directory)
            self.generate(settings)
            with self.assertRaisesRegex(ExportError, "customer binding"):
                load_ai_summary(customer, "another-customer")
            with (customer / "metadata/sql_inventory.json").open("ab") as handle:
                handle.write(b"\n")
            with self.assertRaisesRegex(ExportError, "stale or changed"):
                load_ai_summary(customer, IDENTITY)

    def test_upstream_error_preserves_previous_complete_ai_pack(self):
        with tempfile.TemporaryDirectory() as directory:
            customer, settings = self.prepare(directory)
            self.generate(settings)
            paths = [customer / "publish" / name for name in AI_FILES]
            before = fingerprint(paths)
            with patch("customer_statistic.integrations._request_json", side_effect=IntegrationError("Anthropic request failed with HTTP 429.")):
                with self.assertRaises(IntegrationError):
                    generate_ai_summary(settings, progress=None)
            self.assertEqual(fingerprint(paths), before)
            self.assertTrue(load_ai_summary(customer, IDENTITY)["available"])
            self.assertFalse((customer / ".export.lock").exists())

    def test_source_change_during_generation_is_not_accepted_as_a_current_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            customer, settings = self.prepare(directory)

            def changing_source(*args, **kwargs):
                with (customer / "metadata/sql_inventory.json").open("ab") as handle:
                    handle.write(b"\n")
                return RESPONSE

            with patch("customer_statistic.integrations._request_json", side_effect=changing_source):
                with self.assertRaisesRegex(IntegrationError, "Sources changed"):
                    generate_ai_summary(settings, progress=None)
            with self.assertRaises(ExportError):
                load_ai_summary(customer, IDENTITY)
            self.assertFalse((customer / ".export.lock").exists())

    def test_missing_settings_or_analysis_prevent_provider_call(self):
        with tempfile.TemporaryDirectory() as directory:
            customer, settings = self.prepare(directory)
            with patch("customer_statistic.integrations._request_json") as request:
                settings.anthropic_model = ""
                with self.assertRaisesRegex(IntegrationError, "ANTHROPIC_MODEL"):
                    generate_ai_summary(settings, progress=None)
                settings.anthropic_model = "configured-model"
                (customer / "publish/report.html").write_text("No matching analysis context", encoding="utf-8")
                with self.assertRaisesRegex(IntegrationError, "matching deterministic analysis"):
                    generate_ai_summary(settings, progress=None)
                request.assert_not_called()
            self.assertFalse((customer / ".export.lock").exists())


if __name__ == "__main__":
    unittest.main()
