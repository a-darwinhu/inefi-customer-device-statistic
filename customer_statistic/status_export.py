"""Supplementary recorded health states and metric context, preserving the original export."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import uuid

from .azure import AzureError, SplitRequired
from .config import Settings
from .exporter import (ExportError, custom_value, customer_lock, file_hash, initialize_customer,
                       safe_path, segment_windows, write_bytes, write_json)
from .queries import parse_utc, utc_text

STATUS_QUERY_VERSION = "recorded-health-11001-11006-metrics-2000-v1"


def build_status_query(identity: str, start: datetime, end: datetime, *, count_only: bool = False) -> str:
    if start >= end:
        raise ValueError("Status start must be earlier than end.")
    query = rf'''let targetCustomer = {json.dumps(identity, ensure_ascii=True)};
let getCD = (cd:dynamic, key:string) {{
    let pascalKey = strcat(toupper(substring(key, 0, 1)), substring(key, 1));
    coalesce(tostring(cd[strcat("prop__", key)]), tostring(cd[strcat("prop_", key)]),
        tostring(cd[key]), tostring(cd[strcat("prop__", pascalKey)]), tostring(cd[pascalKey]),
        tostring(cd[strcat("prop__", tolower(key))]), tostring(cd[tolower(key)]))
}};
traces
| where timestamp >= datetime({utc_text(start)}) and timestamp < datetime({utc_text(end)})
| extend event_id = toint(coalesce(customDimensions["EventId"], customDimensions["eventId"], customDimensions["eventid"]))
| where event_id in (2000, 11001, 11006)
| where event_id == 2000
    or (message contains "AnalysisDeviceStatusAsync" and message contains "(deviceStatus)")
    or message contains "(ResetStatus)"
    or (message contains "Data Upsert:" and message contains "(deviceStatus)")
| extend device_id = coalesce(getCD(customDimensions, "deviceId"),
    extract(@"(?i)\bdeviceId\s*:\s*([^,\s]+)", 1, message))
| where device_id endswith_cs strcat("-", targetCustomer)
| extend recorded_customer_identity = coalesce(getCD(customDimensions, "customerId"), getCD(customDimensions, "collectionId"))
'''
    if count_only:
        return query + "| summarize record_count = count()\n"
    return query + '''| project logged_at_utc = timestamp, event_id, device_id,
    customer_identity = targetCustomer, recorded_customer_identity,
    raw_message = message, custom_dimensions = customDimensions,
    item_count = itemCount, operation_id = operation_Id, operation_parent_id = operation_ParentId
'''


def normalize_status_source(row: dict, identity: str) -> dict:
    dimensions = row.get("custom_dimensions", {})
    if isinstance(dimensions, str):
        dimensions = json.loads(dimensions)
    if not isinstance(dimensions, dict):
        raise ExportError("Status source custom dimensions are malformed; no partial window was accepted.")
    message = row.get("raw_message", "")
    if not isinstance(message, str):
        raise ExportError("Status source message is malformed.")
    device = row.get("device_id") or custom_value(dimensions, "deviceId")
    if not device:
        match = re.search(r"\bdeviceId\s*:\s*([^,\s]+)", message, re.I)
        device = match.group(1) if match else ""
    if not isinstance(device, str) or not device.endswith("-" + identity):
        raise ExportError("A status source record has a foreign or missing device customer suffix.")
    stamp = row.get("logged_at_utc")
    if not isinstance(stamp, str):
        raise ExportError("Status source timestamp is missing.")
    parse_utc(stamp)
    try:
        event = int(row.get("event_id"))
    except (ValueError, TypeError):
        raise ExportError("Status source event ID is invalid.") from None
    if event not in {2000, 11001, 11006}:
        raise ExportError("Unexpected event in the status export.")
    original_identity = row.get("recorded_customer_identity")
    if original_identity is None:
        original_identity = custom_value(dimensions, "customerId") or custom_value(dimensions, "collectionId") or ""
    return {
        "record_kind": "health_metrics" if event == 2000 else "health_status_source",
        "event_id": event, "logged_at_utc": stamp, "customer_identity": identity,
        "recorded_customer_identity": str(original_identity),
        "identity_basis": "logged_customer" if original_identity == identity else "device_id_suffix",
        "device_id": device, "raw_message": message, "custom_dimensions": dimensions,
        "item_count": row.get("item_count", 1), "operation_id": row.get("operation_id", ""),
        "operation_parent_id": row.get("operation_parent_id", ""),
    }


class StatusExporter:
    def __init__(self, settings: Settings, client, *, progress=print):
        self.settings, self.client, self.progress = settings, client, progress
        self.directory = initialize_customer(settings)
        self.path = safe_path(self.directory, "status_manifest.json")
        self.manifest: dict = {}

    def _save(self):
        self.manifest["updated_at_utc"] = utc_text(datetime.now(timezone.utc))
        write_json(self.path, self.manifest)

    def _valid_cache(self, entry: dict, start: datetime, end: datetime) -> bool:
        if (entry.get("status") != "complete" or entry.get("start_utc") != utc_text(start)
                or entry.get("end_utc") != utc_text(end) or type(entry.get("row_count")) is not int
                or entry["row_count"] < 0 or not entry.get("path") or not entry.get("sha256")):
            return False
        path = safe_path(self.directory, entry["path"])
        if not path.is_file() or file_hash(path) != entry["sha256"]:
            return False
        actual = 0
        try:
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    row = json.loads(line)
                    if (row.get("customer_identity") != self.settings.customer_identity
                            or not row.get("device_id", "").endswith("-" + self.settings.customer_identity)
                            or row.get("event_id") not in {2000, 11001, 11006}
                            or not start <= parse_utc(row["logged_at_utc"]) < end):
                        return False
                    actual += 1
        except (ValueError, TypeError, KeyError, AttributeError):
            return False
        return actual == entry["row_count"]

    def export(self, *, slice_hours: float = 24, new_window: bool = False) -> dict:
        if not 1/60 <= slice_hours <= 24:
            raise ExportError("Status slice hours must be between 1/60 and 24.")
        with customer_lock(self.directory):
            parent_path = safe_path(self.directory, "export_manifest.json")
            if not parent_path.exists():
                raise ExportError("Export the main customer window before exporting status history.")
            parent = json.loads(parent_path.read_text(encoding="utf-8"))
            if parent.get("customer_identity") != self.settings.customer_identity:
                raise ExportError("The main export belongs to another customer.")
            application = self.client.resolve_application()
            if application != parent.get("app_insights_app_id"):
                raise ExportError("Status history and the main export must use the same telemetry application.")
            start, end = parse_utc(parent["start_utc"]), parse_utc(parent["end_utc"])
            existing = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else None
            compatible = bool(existing and existing.get("parent_run_id") == parent.get("run_id")
                              and existing.get("query_version") == STATUS_QUERY_VERSION
                              and existing.get("customer_identity") == self.settings.customer_identity
                              and existing.get("app_insights_app_id") == application
                              and existing.get("start_utc") == utc_text(start) and existing.get("end_utc") == utc_text(end))
            if compatible and not new_window:
                self.manifest = existing
                slice_hours = existing["slice_hours"]
                self.progress("Resuming recorded status history for the saved main export window.")
            else:
                if existing:
                    write_json(safe_path(self.directory, f"manifests/status_{existing['run_id']}.json"), existing)
                self.manifest = {
                    "schema_version": 1, "query_version": STATUS_QUERY_VERSION,
                    "run_id": end.strftime("%Y%m%d") + "_" + uuid.uuid4().hex[:12],
                    "parent_run_id": parent.get("run_id"), "app_insights_app_id": application,
                    "customer_identity": self.settings.customer_identity, "customer_name": self.settings.customer_name,
                    "start_utc": utc_text(start), "end_utc": utc_text(end), "slice_hours": slice_hours,
                    "status": "running", "slices": {},
                    "source": "Recorded/calculated health state logs 11001/11006 and metric context 2000",
                    "limitations": [
                        "Sampling and retention can hide intermediate status changes.",
                        "The first retained state is an initial observation, not a fabricated change from UNKNOWN.",
                        "State messages precede persistence. They do not prove the database write or a physical fault.",
                        "Full historical criteria, enabled flags, thresholds and occurrence counters are not logged.",
                        "Metric correlation is supporting context, not a recorded causal explanation.",
                    ],
                }
            self.manifest["status"] = "running"
            self._save()
            write_bytes(safe_path(self.directory, "queries/status_window.kql"), build_status_query(self.settings.customer_identity, start, end).encode())
            try:
                for begin, finish in segment_windows(start, end, slice_hours):
                    self._window(begin, finish)
            except (AzureError, ExportError, OSError, ValueError, TypeError) as exc:
                self.manifest["status"] = "failed"
                self.manifest["failure"] = str(exc) if isinstance(exc, (AzureError, ExportError)) else type(exc).__name__
                self._save()
                raise
            leaves = [entry for entry in self.manifest["slices"].values() if entry.get("status") == "complete"]
            for key in ("row_count", "status_source_record_count", "metrics_record_count", "device_suffix_identity_rows"):
                self.manifest[key] = sum(entry.get(key, 0) for entry in leaves)
            self.manifest["source_record_count"] = self.manifest["row_count"]
            self.manifest["status"] = "complete"
            self.manifest.pop("failure", None)
            self._save()
            return self.manifest

    def _window(self, start: datetime, end: datetime):
        key = start.strftime("%Y%m%dT%H%M%S%fZ") + "_" + end.strftime("%Y%m%dT%H%M%S%fZ")
        old = self.manifest["slices"].get(key, {})
        if self._valid_cache(old, start, end):
            self.progress(f"Verified cached status window {utc_text(start)} ({old['row_count']} records).")
            return
        if old.get("status") == "split":
            middle = parse_utc(old["split_at_utc"])
            if not start < middle < end:
                raise ExportError("Saved status history has an invalid split boundary.")
            self._window(start, middle); self._window(middle, end)
            return
        entry = {"start_utc": utc_text(start), "end_utc": utc_text(end), "status": "running"}
        self.manifest["slices"][key] = entry
        self._save()
        self.progress(f"Querying recorded health states {entry['start_utc']} to {entry['end_utc']}...")
        try:
            counts = self.client.query(build_status_query(self.settings.customer_identity, start, end, count_only=True))
            if len(counts) != 1 or type(counts[0].get("record_count")) is not int or counts[0]["record_count"] < 0:
                raise SplitRequired("Status source count could not be validated.")
            count = counts[0]["record_count"]
            if count > self.settings.max_rows:
                raise SplitRequired("Recorded status window exceeds the configured row budget.")
            source = self.client.query(build_status_query(self.settings.customer_identity, start, end)) if count else []
            if len(source) != count:
                raise SplitRequired("Status source count differs from returned record count.")
        except SplitRequired as exc:
            if (end-start).total_seconds() < self.settings.min_slice_seconds * 2:
                entry.update(status="failed", reason=str(exc)); self._save()
                raise ExportError("A minimum-size status window remains incomplete; no partial rows were accepted.") from None
            middle = start + (end-start)/2
            entry.update(status="split", split_at_utc=utc_text(middle), reason=str(exc)); self._save()
            self.progress("Splitting recorded status window after a limit, timeout or count mismatch.")
            self._window(start, middle); self._window(middle, end)
            return
        records = [normalize_status_source(row, self.settings.customer_identity) for row in source]
        if any(not start <= parse_utc(row["logged_at_utc"]) < end for row in records):
            raise ExportError("An out-of-window health status record was returned.")
        relative = f"status/{self.manifest['run_id']}/{key}.jsonl"
        path = safe_path(self.directory, relative)
        write_bytes(path, "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in records).encode())
        stats = Counter(row["event_id"] for row in records)
        entry.update(status="complete", path=relative, sha256=file_hash(path), row_count=len(records),
                     source_record_count=count, metrics_record_count=stats[2000],
                     status_source_record_count=stats[11001] + stats[11006],
                     device_suffix_identity_rows=sum(row["identity_basis"] == "device_id_suffix" for row in records))
        self._save()
        self.progress(f"Saved {entry['status_source_record_count']} recorded state sources and {stats[2000]} metric snapshots.")

