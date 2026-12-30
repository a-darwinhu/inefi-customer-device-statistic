"""Bounded, resumable exports with count and file-integrity validation."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import uuid
from typing import Callable

from .azure import AzureError, SplitRequired
from .config import ConfigError, Settings
from .queries import QUERY_VERSION, build_query, parse_utc, utc_text


class ExportError(RuntimeError):
    pass


def safe_path(parent: Path, relative: str) -> Path:
    root = parent.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ExportError("A generated file path escapes the customer directory.")
    return target


def write_json(path: Path, value: object) -> None:
    write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def write_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".writing-", delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(value)
    try:
        # Windows indexers can briefly hold an existing manifest open during replace.
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.1 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def initialize_customer(settings: Settings) -> Path:
    settings.validate_customer()
    directory = settings.customer_dir
    if directory.resolve().parent != settings.root.resolve() or directory.is_symlink() or directory.resolve() != directory.absolute():
        raise ExportError("The customer folder must be directly inside this project, without a symlink escape.")
    directory.mkdir(parents=True, exist_ok=True)
    identity_file = safe_path(directory, "customer.json")
    if identity_file.exists():
        binding = json.loads(identity_file.read_text(encoding="utf-8"))
        if binding.get("customer_identity") != settings.customer_identity:
            raise ExportError("CUSTOMER_NAME already belongs to another identity. Choose a different customer folder name.")
    else:
        try:
            with identity_file.open("x", encoding="utf-8") as handle:
                json.dump({"customer_identity": settings.customer_identity, "customer_name": settings.customer_name}, handle)
        except FileExistsError:
            binding = json.loads(identity_file.read_text(encoding="utf-8"))
            if binding.get("customer_identity") != settings.customer_identity:
                raise ExportError("CUSTOMER_NAME was concurrently assigned to another identity.") from None
    for relative in ("raw", "connection", "unclassified", "metadata", "publish", "queries", "manifests"):
        safe_path(directory, relative).mkdir(parents=True, exist_ok=True)
    for name in ("devices.csv", "business_hours.csv", "analysis_rules.json"):
        example = settings.root / "metadata_examples" / name
        destination = safe_path(directory, f"metadata/{name}")
        if example.exists() and not destination.exists():
            shutil.copyfile(example, destination)
    return directory


@contextmanager
def customer_lock(directory: Path):
    path = safe_path(directory, ".export.lock")
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise ExportError("This customer already has an export lock. Wait for that export; after a forced crash, verify no export is running before removing .export.lock.") from None
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "created_at_utc": utc_text(datetime.now(timezone.utc))}, handle)
        yield
    finally:
        path.unlink(missing_ok=True)


def custom_value(dimensions: dict, name: str):
    for key in ("prop__" + name, "prop_" + name, name):
        if key in dimensions and dimensions[key] is not None:
            return dimensions[key]
    normalized = {re.sub(r"^prop_+", "", str(key), flags=re.I).casefold(): value for key, value in dimensions.items()}
    return normalized.get(name.casefold())


def payload_from_trace(message: str, dimensions: dict) -> tuple[dict, str]:
    chunks = {}
    for key, value in dimensions.items():
        match = re.fullmatch(r"(?:prop_+)?viperdata(\d+)", str(key), flags=re.I)
        if match:
            number = int(match.group(1))
            if number in chunks and chunks[number] != value:
                raise ValueError("conflicting_payload_chunks")
            if not isinstance(value, str):
                raise ValueError("invalid_payload_chunk")
            chunks[number] = value
    if chunks:
        if sorted(chunks) != list(range(1, max(chunks) + 1)):
            raise ValueError("missing_payload_chunk")
        raw = "".join(chunks[number] for number in sorted(chunks))
        method = "structured_chunks"
    else:
        # First try direct JSON, then the logger prefix followed by its payload.
        candidates = [message]
        if "|" in message:
            candidates.append(message.split("|", 1)[1].lstrip())
        for candidate in candidates:
            try:
                result = json.loads(candidate)
                if isinstance(result, dict):
                    return result, "message_json"
            except (ValueError, UnicodeError):
                pass
        # Legacy logger splits JSON into message segments. Original message remains preserved.
        if "|" not in message:
            raise ValueError("unparseable_payload")
        raw = "".join(message.split("|")[1:])
        method = "legacy_message_join_unverified"
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("payload_is_not_an_object")
    return result, method


def normalize_trace(trace: dict, identity: str) -> tuple[dict | None, str | None]:
    dimensions = trace.get("custom_dimensions", {})
    if isinstance(dimensions, str):
        dimensions = json.loads(dimensions)
    if not isinstance(dimensions, dict):
        raise ValueError("invalid_custom_dimensions")
    found_identity = trace.get("customer_identity") or custom_value(dimensions, "customerId") or custom_value(dimensions, "collectionId")
    if str(found_identity or "") != identity:
        raise ExportError("The query returned a different customer identity; the window was rejected.")
    message = trace.get("raw_message", "")
    if not isinstance(message, str):
        raise ValueError("invalid_message")
    event_id = int(trace.get("event_id", 11005))
    if event_id == 2100:
        connected_raw = str(custom_value(dimensions, "connected")).casefold()
        if connected_raw not in {"true", "false"}:
            raise ValueError("invalid_connection_state")
        logged_at = trace.get("logged_at_utc")
        if not isinstance(logged_at, str):
            raise ValueError("missing_log_timestamp")
        parse_utc(logged_at)
        last_update = custom_value(dimensions, "lastUpdate")
        event_timestamp, timestamp_source = logged_at, "log_time"
        try:
            if float(last_update) >= 0:
                event_timestamp = utc_text(datetime.fromtimestamp(float(last_update), timezone.utc))
                timestamp_source = "lastUpdate_processing_time"
        except (ValueError, TypeError, OverflowError, OSError):
            pass
        return {
            "record_kind": "connection", "event_id": 2100,
            "logged_at_utc": logged_at, "event_timestamp_utc": event_timestamp,
            "timestamp_source": timestamp_source,
            "customer_identity": identity, "customer_name": trace.get("customer_name", ""),
            "device_id": trace.get("device_id") or custom_value(dimensions, "deviceId") or "",
            "connected": connected_raw == "true", "raw_message": message,
            "custom_dimensions": dimensions, "item_count": trace.get("item_count", 1),
        }, None
    if event_id != 11005:
        raise ValueError("unexpected_event_id")
    payload, integrity = payload_from_trace(message, dimensions)
    data_type_raw = payload.get("DataType", payload.get("dataType"))
    try:
        numeric_type = float(data_type_raw)
        if not numeric_type.is_integer():
            raise ValueError
        data_type = int(numeric_type)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("missing_or_invalid_data_type") from None
    if data_type != 1:
        return None, "non_dynamic"
    timestamp = trace.get("logged_at_utc")
    if not isinstance(timestamp, str) or not timestamp:
        raise ValueError("missing_log_timestamp")
    parse_utc(timestamp)
    msg_ts = payload.get("MsgTimestamp", payload.get("msgTimestamp"))
    device_timestamp = None
    try:
        if msg_ts is not None and float(msg_ts) >= 0:
            device_timestamp = utc_text(datetime.fromtimestamp(float(msg_ts), timezone.utc))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return {
        "record_kind": "dynamic", "event_id": 11005,
        "logged_at_utc": timestamp, "device_timestamp_utc": device_timestamp,
        "customer_identity": identity,
        "customer_name": trace.get("customer_name") or custom_value(dimensions, "customerName") or "",
        "device_id": trace.get("device_id") or custom_value(dimensions, "deviceId") or payload.get("DeviceID", payload.get("deviceId", "")),
        "data_type": 1, "dynamic_data": payload, "raw_message": message,
        "custom_dimensions": dimensions, "item_count": trace.get("item_count", 1),
        "operation_id": trace.get("operation_id", ""), "payload_integrity": integrity,
    }, None


def segment_windows(start: datetime, end: datetime, hours: float):
    step = timedelta(hours=hours)
    if start >= end or step <= timedelta(0):
        raise ValueError("A positive window and slice duration are required.")
    cursor = start
    while cursor < end:
        following = min(cursor + step, end)
        yield cursor, following
        cursor = following


def _slice_id(start: datetime, end: datetime) -> str:
    return start.strftime("%Y%m%dT%H%M%S%fZ") + "_" + end.strftime("%Y%m%dT%H%M%S%fZ")


class Exporter:
    def __init__(self, settings: Settings, client, *, progress: Callable[[str], None] = print):
        self.settings = settings
        self.client = client
        self.progress = progress
        self.directory = initialize_customer(settings)
        self.manifest_path = safe_path(self.directory, "export_manifest.json")
        self.manifest: dict = {}

    def _save(self):
        self.manifest["updated_at_utc"] = utc_text(datetime.now(timezone.utc))
        write_json(self.manifest_path, self.manifest)

    def _verified(self, entry: dict, start: datetime, end: datetime) -> bool:
        if entry.get("status") != "complete":
            return False
        if entry.get("start_utc") != utc_text(start) or entry.get("end_utc") != utc_text(end):
            return False
        counts = [entry.get(key) for key in ("row_count", "connection_row_count", "source_record_count", "non_dynamic_count", "unparsed_count")]
        if any(type(value) is not int or value < 0 for value in counts):
            return False
        if entry["source_record_count"] != entry["row_count"] + entry["connection_row_count"] + entry["non_dynamic_count"] + entry["unparsed_count"]:
            return False
        for path_key, hash_key in (("path", "sha256"), ("connection_path", "connection_sha256"),
                                   ("unclassified_path", "unclassified_sha256")):
            if path_key in {"unclassified_path", "connection_path"} and not entry.get(path_key):
                if path_key == "connection_path" and entry.get("connection_row_count", 0):
                    return False
                if path_key == "unclassified_path" and entry.get("unparsed_count", 0):
                    return False
                continue
            if not entry.get(path_key) or not entry.get(hash_key):
                return False
            path = safe_path(self.directory, entry[path_key])
            if not path.is_file() or file_hash(path) != entry[hash_key]:
                return False
            count_key = {"path": "row_count", "connection_path": "connection_row_count", "unclassified_path": "unparsed_count"}[path_key]
            try:
                actual_count = 0
                with path.open(encoding="utf-8") as handle:
                    for line in handle:
                        row = json.loads(line)
                        actual_count += 1
                        if path_key != "unclassified_path":
                            if row.get("customer_identity") != self.settings.customer_identity:
                                return False
                            if not start <= parse_utc(row["logged_at_utc"]) < end:
                                return False
                            if path_key == "path" and row.get("data_type") != 1:
                                return False
                            if path_key == "connection_path" and type(row.get("connected")) is not bool:
                                return False
                if actual_count != entry[count_key]:
                    return False
            except (ValueError, KeyError, TypeError, AttributeError):
                return False
        return True

    def export(self, *, start: datetime | None = None, end: datetime | None = None,
               days: int | None = None, slice_hours: float | None = None, new_window: bool = False) -> dict:
        with customer_lock(self.directory):
            return self._export(start=start, end=end, days=days, slice_hours=slice_hours, new_window=new_window)

    def _export(self, *, start: datetime | None, end: datetime | None,
                days: int | None, slice_hours: float | None, new_window: bool) -> dict:
        app_id = self.client.resolve_application()
        existing = json.loads(self.manifest_path.read_text(encoding="utf-8")) if self.manifest_path.exists() else None
        if existing and not new_window:
            if (existing.get("customer_identity") != self.settings.customer_identity
                    or existing.get("app_insights_app_id") != app_id or existing.get("query_version") != QUERY_VERSION):
                raise ExportError("Existing export uses another customer, resource, or query version. Use --new-window to start a separate export.")
            old_start, old_end = parse_utc(existing["start_utc"]), parse_utc(existing["end_utc"])
            if ((start is not None and start != old_start) or (end is not None and end != old_end)
                    or (days is not None and timedelta(days=days) != old_end - old_start)):
                raise ExportError("The requested dates differ from the saved window. Use --new-window; existing data will be retained.")
            start, end = old_start, old_end
            self.manifest = existing
            slice_hours = float(existing["slice_hours"])
            self.progress("Resuming the saved UTC window; use --new-window to refresh the latest 30 days.")
        else:
            if end is None:
                end = datetime.now(timezone.utc)
            if start is None:
                start = end - timedelta(days=days or self.settings.days)
            if start >= end:
                raise ExportError("The export start must be earlier than its end.")
            if end > datetime.now(timezone.utc) + timedelta(minutes=1):
                raise ExportError("The export end cannot be in the future.")
            slice_hours = slice_hours or self.settings.slice_hours
            # Short, unique directories also keep Windows paths below common limits.
            run_id = end.strftime("%Y%m%d") + "_" + uuid.uuid4().hex[:12]
            if existing:
                archive = safe_path(self.directory, f"manifests/{existing['run_id']}.json")
                write_json(archive, existing)
            self.manifest = {
                "schema_version": 1, "query_version": QUERY_VERSION, "run_id": run_id,
                "customer_identity": self.settings.customer_identity, "customer_name": self.settings.customer_name,
                "app_insights_app_id": app_id, "start_utc": utc_text(start), "end_utc": utc_text(end),
                "slice_hours": slice_hours, "slices": {}, "status": "running",
                "source": "Application Insights traces: EventId 11005 / payload DataType 1; connection EventId 2100",
                "completeness_scope": "Retained query records only. Sampling, retention, ingestion and logger field limits may omit device transmissions.",
            }
        self.manifest["status"] = "running"
        self._save()
        write_bytes(safe_path(self.directory, "queries/export_window.kql"), build_query(self.settings.customer_identity, start, end).encode())
        try:
            for begin, finish in segment_windows(start, end, slice_hours):
                self._export_window(begin, finish)
        except (AzureError, ExportError, OSError, ValueError) as exc:
            self.manifest["status"] = "failed"
            self.manifest["failure"] = str(exc) if isinstance(exc, (AzureError, ExportError)) else type(exc).__name__
            self._save()
            raise
        leaves = [entry for entry in self.manifest["slices"].values() if entry.get("status") == "complete"]
        for name in ("row_count", "connection_row_count", "source_record_count", "non_dynamic_count", "unparsed_count"):
            self.manifest[name] = sum(entry.get(name, 0) for entry in leaves)
        self.manifest["status"] = "complete_with_warnings" if self.manifest["unparsed_count"] else "complete"
        self.manifest.pop("failure", None)
        self._save()
        return self.manifest

    def _export_window(self, start: datetime, end: datetime):
        identifier = _slice_id(start, end)
        entries = self.manifest["slices"]
        entry = entries.get(identifier, {})
        if self._verified(entry, start, end):
            self.progress(f"Verified cached window {utc_text(start)} ({entry['row_count']} dynamic records).")
            return
        if entry.get("status") == "split":
            middle = parse_utc(entry["split_at_utc"])
            if not start < middle < end:
                raise ExportError("The saved manifest has an invalid split boundary. Preserve it for review and start a --new-window export.")
            self._export_window(start, middle)
            self._export_window(middle, end)
            return
        entry = {"start_utc": utc_text(start), "end_utc": utc_text(end), "status": "running"}
        entries[identifier] = entry
        self._save()
        self.progress(f"Querying {entry['start_utc']} to {entry['end_utc']}...")
        try:
            counts = self.client.query(build_query(self.settings.customer_identity, start, end, count_only=True))
            if len(counts) != 1 or "record_count" not in counts[0]:
                raise SplitRequired("The source record count could not be validated.")
            expected = int(counts[0]["record_count"])
            if expected < 0:
                raise SplitRequired("Azure returned an invalid source count.")
            if expected > self.settings.max_rows:
                raise SplitRequired("The source record count exceeds the configured window budget.")
            rows = self.client.query(build_query(self.settings.customer_identity, start, end)) if expected else []
            if len(rows) != expected:
                raise SplitRequired("Fetched record count differs from the source count (limit or changing source).")
        except SplitRequired as exc:
            seconds = (end - start).total_seconds()
            if seconds < self.settings.min_slice_seconds * 2:
                entry.update(status="failed", reason=str(exc))
                self._save()
                raise ExportError("A minimum-size window is still incomplete. No partial window was accepted. Adjust slice limits or investigate Azure; resume after resolving it.") from None
            middle = start + (end - start) / 2
            entry.update(status="split", split_at_utc=utc_text(middle), reason=str(exc))
            self._save()
            self.progress("Splitting the window after a timeout, size limit, or count mismatch.")
            self._export_window(start, middle)
            self._export_window(middle, end)
            return
        normalized, connections, unparsed = [], [], []
        quality = Counter()
        for row in rows:
            try:
                record, classification = normalize_trace(row, self.settings.customer_identity)
                if record is not None:
                    if not start <= parse_utc(record["logged_at_utc"]) < end:
                        raise ExportError("An out-of-window record was returned; the window was rejected.")
                    if record.get("record_kind") == "connection":
                        connections.append(record)
                    else:
                        normalized.append(record)
                        quality[record["payload_integrity"]] += 1
                else:
                    quality[classification] += 1
            except (ValueError, TypeError, KeyError):
                # Retain all unclassified source records so malformed dynamic data is reviewable.
                unparsed.append({"reason": "payload_or_schema_could_not_be_classified", "trace": row})
        run_id = self.manifest["run_id"]
        relative = f"raw/{run_id}/{identifier}.jsonl"
        path = safe_path(self.directory, relative)
        content = "".join(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n" for record in normalized).encode("utf-8")
        write_bytes(path, content)
        entry.update(status="complete", path=relative, sha256=file_hash(path), row_count=len(normalized),
                     source_record_count=expected, non_dynamic_count=quality["non_dynamic"],
                     connection_row_count=len(connections), unparsed_count=len(unparsed), payload_integrity_counts=dict(quality))
        connection_relative = f"connection/{run_id}/{identifier}.jsonl"
        connection_file = safe_path(self.directory, connection_relative)
        write_bytes(connection_file, "".join(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n" for record in connections).encode("utf-8"))
        entry.update(connection_path=connection_relative, connection_sha256=file_hash(connection_file))
        if unparsed:
            unparsed_relative = f"unclassified/{run_id}/{identifier}.jsonl"
            unparsed_file = safe_path(self.directory, unparsed_relative)
            write_bytes(unparsed_file, "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in unparsed).encode("utf-8"))
            entry.update(unclassified_path=unparsed_relative, unclassified_sha256=file_hash(unparsed_file))
        self._save()
        self.progress(f"Saved {len(normalized)} dynamic and {len(connections)} connection records; {len(unparsed)} unclassified records retained.")

