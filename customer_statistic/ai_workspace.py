"""Generate and distribute bound AI output; implementation stays outside PM."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

from .exporter import ExportError, customer_lock, file_hash, safe_path
from .integrations import IntegrationError, summarize_with_anthropic


AI_FILES = ("ai_summary.md", "ai_summary.metadata.json", "ai_summary.facts.json")
SOURCE_FILES = {
    "export_manifest_sha256": "export_manifest.json",
    "analysis_sha256": "publish/analysis.json",
    "sql_inventory_sha256": "metadata/sql_inventory.json",
    "mongodb_inventory_sha256": "metadata/mongodb_inventory.json",
    "mongodb_comparison_sha256": "metadata/mongodb_comparison.json",
    "mongodb_comparison_csv_sha256": "metadata/mongodb_comparison.csv",
}


def _real(directory: Path, relative: str) -> Path:
    path = safe_path(directory, relative)
    if path != (directory / relative).absolute():
        raise ExportError("AI evidence must use real customer files without aliases.")
    return path


def _object(path: Path) -> dict:
    if not path.is_file() or path.stat().st_size > 512 * 1024:
        raise ExportError("A saved AI evidence file is missing or exceeds the local size limit.")
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, OSError):
        raise ExportError("A saved AI evidence file is invalid.") from None


def source_hashes(directory: Path) -> dict:
    result = {}
    for key, relative in SOURCE_FILES.items():
        path = _real(directory, relative)
        if path.is_file():
            result[key] = file_hash(path)
    return result


def load_ai_summary(customer_dir: Path, identity: str) -> dict | None:
    """Read only a complete AI draft tied to the current deterministic sources."""
    directory = Path(customer_dir).absolute()
    manifest = _object(_real(directory, "export_manifest.json"))
    if manifest.get("customer_identity") != identity:
        raise ExportError("AI summary customer binding does not match the current export.")
    output = _real(directory, "publish")
    paths = [_real(output, name) for name in AI_FILES]
    if not paths[0].is_file():
        return None
    metadata = _object(paths[1])
    _object(paths[2])
    if (paths[0].stat().st_size > 256 * 1024
            or metadata.get("source_binding") != source_hashes(directory)
            or metadata.get("facts_sha256") != file_hash(paths[2])
            or metadata.get("summary_sha256") != file_hash(paths[0])
            or metadata.get("stop_reason") not in {"end_turn", "stop_sequence"}
            or metadata.get("audience") != "pm"):
        raise ExportError("The saved AI draft is stale or changed; regenerate it before sharing.")
    return {"available": True, "audience": "pm", "text": paths[0].read_text(encoding="utf-8"),
            "model": metadata.get("model", ""), "generated_at_utc": metadata.get("generated_at_utc", ""),
            "facts_sha256": metadata["facts_sha256"]}


def write_ai_evidence(customer_dir: Path, stage: Path, context: dict, identity: str) -> list[str]:
    context.pop("ai_summary", None)
    try:
        summary = load_ai_summary(customer_dir, identity)
    except ExportError:
        return []
    if summary is None:
        return []
    context["ai_summary"] = summary
    for name in AI_FILES:
        shutil.copy2(_real(Path(customer_dir).absolute(), "publish/" + name), stage / name)
    return list(AI_FILES)


def generate_ai_summary(settings, *, audience: str = "pm", progress=print) -> Path:
    """Explicit Claude call using a bounded fact pack and source-hash provenance."""
    from .mongodb_inventory import load_mongodb_comparison
    from .pm_export import existing_device_catalog
    from .pm_workspace import _catalog_context, _group_catalog, _read_context
    from .publish_workspace import refresh_publish_workspace

    if audience not in {"pm", "rd"}:
        raise IntegrationError("AI audience must be pm or rd.")
    if not settings.anthropic_key or not settings.anthropic_model:
        raise IntegrationError("Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL in settings_local.py.")
    directory, identity = Path(settings.customer_dir).absolute(), settings.customer_identity
    output = _real(directory, "publish")
    if not _real(output, "rd_export.json").is_file():
        refresh_publish_workspace(directory, identity, settings.customer_name, progress=progress)
    with customer_lock(directory):
        manifest = _object(_real(directory, "export_manifest.json"))
        context, available = _read_context(directory, manifest, identity, settings.customer_name)
        if not available:
            raise IntegrationError("A matching deterministic analysis is required before generating the AI conclusion.")
        descriptor = existing_device_catalog(directory, identity, analysis_context=context,
                                             output_dir=output, catalog_name="rd_export.json")
        descriptor = _group_catalog(directory, descriptor, identity)
        context = _catalog_context(context, descriptor)
        context["pm_raw_export"] = descriptor
        context["group_hierarchy"] = descriptor.get("group_hierarchy", {})
        try:
            context["mongodb_comparison"] = load_mongodb_comparison(directory, identity) or {"available": False}
        except ExportError:
            context["mongodb_comparison"] = {"available": False}
        binding = source_hashes(directory)
        if progress:
            progress("Sending the verified aggregate evidence pack to the configured Claude model.")
        path = summarize_with_anthropic(settings.anthropic_key, settings.anthropic_model, context,
            output / ("ai_summary.md" if audience == "pm" else "ai_summary_rd.md"),
            workspace_id=settings.anthropic_workspace_id, audience=audience, source_binding=binding)
        if source_hashes(directory) != binding:
            raise IntegrationError("Sources changed while Claude generated the draft. The saved draft needs regeneration.")
    return path
