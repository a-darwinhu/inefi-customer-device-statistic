"""Stage named dashboard releases with the same transactional install as index.html."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil

from .exporter import ExportError, file_hash, safe_path, write_bytes, write_json
from .queries import utc_text


VERSION_CATALOG = "dashboard_versions.json"
_VERSION = r"V\d+\.\d+(?:\.\d+)?"
_NAMED = re.compile(r"index_(" + _VERSION + r")\.html\Z")


def _number(version: str) -> tuple[int, int, int]:
    parts = [int(part) for part in version[1:].split(".")]
    return tuple((parts + [0])[:3])


def _file(directory: Path, name: str) -> Path:
    path = safe_path(directory, name)
    if path != (directory / name).absolute() or (path.exists() and not path.is_file()):
        raise ExportError("A dashboard version target is an alias or non-file; no dashboard was replaced.")
    return path


def _index_version(path: Path) -> str | None:
    if not path.is_file():
        return None
    with path.open("r", encoding="utf-8-sig") as handle:
        header = handle.read(131072)
    match = re.search(r'aria-label="Dashboard version (' + _VERSION + r')"', header)
    return match.group(1) if match else None


def stage_dashboard_versions(output: Path, stage: Path, html: bytes, version: str,
                             binding: dict, *, carry_forward: bool = False) -> dict:
    """Freeze older releases; update the current named release on each refresh.

    Only staging files are written. Callers install returned names alongside index
    using their existing rollback transaction. Full-folder PM builds must request
    carry_forward so older named releases remain directly accessible.
    """
    if not re.fullmatch(_VERSION, version):
        raise ExportError("The dashboard version is not a supported filename version.")
    current_name = f"index_{version}.html"
    catalog_path = _file(output, VERSION_CATALOG)
    recorded, catalog_version = {}, None
    if catalog_path.is_file():
        try:
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            recorded = {entry["filename"]: entry for entry in catalog["versions"]}
            catalog_version = catalog["current_version"]
            if (catalog["schema_version"] != 1 or not re.fullmatch(_VERSION, catalog_version)
                    or any(not _NAMED.fullmatch(name) for name in recorded)
                    or any(not isinstance(entry.get("binding", {}), dict) for entry in recorded.values())
                    or any(entry.get("binding", {}).get("customer_identity") not in
                           (None, binding.get("customer_identity")) for entry in recorded.values())):
                raise ValueError()
        except (OSError, ValueError, TypeError, KeyError):
            raise ExportError("The dashboard version catalog is invalid or belongs to another customer.") from None
    for name in recorded:
        if not _file(output, name).is_file():
            raise ExportError("A recorded dashboard release is missing; restore it before refreshing.")
    entries, install = {}, []
    if output.is_dir():
        for candidate in sorted(output.glob("index_V*.html")):
            match = _NAMED.fullmatch(candidate.name)
            if not match:
                continue
            source = _file(output, candidate.name)
            digest = file_hash(source)
            prior = recorded.get(source.name, {})
            if source.name != current_name and prior.get("sha256", digest) != digest:
                raise ExportError("An older named dashboard changed; preserve or restore it before refreshing.")
            entries[source.name] = {**prior, "version": match.group(1), "filename": source.name,
                                    "sha256": digest}
            if not prior:
                entries[source.name]["binding_note"] = "Preserved existing named HTML; original source binding was not recorded."
            if carry_forward and source.name != current_name:
                shutil.copy2(source, stage / source.name)
                install.append(source.name)
    index = _file(output, "index.html")
    previous = _index_version(index)
    known = [entry["version"] for entry in entries.values()] + [value for value in (previous, catalog_version) if value]
    if known and _number(version) < max(map(_number, known)):
        raise ExportError("An older dashboard build cannot overwrite a newer release or its frozen comparison pages.")
    if previous and previous != version:
        previous_name = f"index_{previous}.html"
        previous_hash = file_hash(index)
        if previous_name in entries:
            if entries[previous_name]["sha256"] != previous_hash:
                raise ExportError("The previous index differs from its named release; no snapshot was overwritten.")
        else:
            shutil.copy2(index, stage / previous_name)
            install.append(previous_name)
            entries[previous_name] = {"version": previous, "filename": previous_name,
                                      "sha256": previous_hash,
                                      "binding_note": "Captured from the existing index; original source binding was not recorded."}
    write_bytes(stage / current_name, html)
    install.append(current_name)
    entries[current_name] = {"version": version, "filename": current_name,
                            "sha256": hashlib.sha256(html).hexdigest(), "binding": binding}
    write_json(stage / VERSION_CATALOG, {
        "schema_version": 1, "current_version": version, "latest_filename": "index.html",
        "current_version_filename": current_name,
        "generated_at_utc": utc_text(datetime.now(timezone.utc)),
        "scope": "Older named HTML preserves embedded chart data. Relative evidence downloads use adjacent workspace files and may reflect a later refresh. The current named release is refreshed together with index.html.",
        "versions": [entries[name] for name in sorted(entries, key=lambda item: _number(entries[item]["version"]))],
    })
    install.append(VERSION_CATALOG)
    return {"current_version": version, "versioned_html": current_name,
            "version_catalog": VERSION_CATALOG, "install_files": install,
            "versions": [entries[name] for name in sorted(entries, key=lambda item: _number(entries[item]["version"]))]}
