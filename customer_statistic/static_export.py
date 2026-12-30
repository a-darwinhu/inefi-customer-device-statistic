"""Resumable DataType 0 export for the frozen customer telemetry window."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import uuid

from .azure import AzureError, SplitRequired
from .config import Settings
from .exporter import (ExportError, custom_value, customer_lock, file_hash, initialize_customer,
                       payload_from_trace, safe_path, segment_windows, write_bytes, write_json)
from .queries import parse_utc, utc_text

STATIC_QUERY_VERSION = "telemetry-11005-static-zero-v1"


def build_static_query(identity: str, start: datetime, end: datetime, *, count_only: bool = False) -> str:
    if start >= end:
        raise ValueError("Static start must be earlier than end.")
    # Reassemble structured chunks rather than relying on a possibly truncated
    # message or assuming the dataType property fits within the first chunk.
    query = rf'''let targetCustomer = {json.dumps(identity, ensure_ascii=True)};
let getCD = (cd:dynamic, key:string) {{
    let pascalKey = strcat(toupper(substring(key, 0, 1)), substring(key, 1));
    coalesce(tostring(cd[strcat("prop__", key)]), tostring(cd[strcat("prop_", key)]),
        tostring(cd[key]), tostring(cd[strcat("prop__", pascalKey)]), tostring(cd[pascalKey]),
        tostring(cd[strcat("prop__", tolower(key))]), tostring(cd[tolower(key)]))
}};
traces
| where timestamp >= datetime({utc_text(start)}) and timestamp < datetime({utc_text(end)})
| where toint(coalesce(customDimensions["EventId"], customDimensions["eventId"], customDimensions["eventid"])) == 11005
| where coalesce(getCD(customDimensions, "customerId"), getCD(customDimensions, "collectionId")) == targetCustomer
| mv-apply chunk_key = bag_keys(customDimensions) to typeof(string) on (
    extend chunk_index = toint(extract(@"(?i)^(?:prop_+)?viperdata([0-9]+)$", 1, chunk_key))
    | where isnotnull(chunk_index)
    | summarize piece = take_any(tostring(customDimensions[chunk_key])) by chunk_index
    | order by chunk_index asc
    | summarize payload_chunks = make_list(piece)
)
| extend payload_text = iff(array_length(payload_chunks) > 0, strcat_array(payload_chunks, ""),
    strcat_array(array_slice(split(message, "|"), 1, -1), ""))
| extend payload = parse_json(payload_text)
| where coalesce(toint(payload.DataType), toint(payload.dataType)) == 0
'''
    if count_only:
        return query + "| summarize record_count = count()\n"
    return query + '''| project logged_at_utc = timestamp, customer_identity = targetCustomer,
    customer_name = getCD(customDimensions, "customerName"),
    device_id = getCD(customDimensions, "deviceId"), raw_message = message,
    custom_dimensions = customDimensions, item_count = itemCount, operation_id = operation_Id
'''


def normalize_static_source(row: dict, identity: str) -> dict:
    dimensions = row.get("custom_dimensions", {})
    if isinstance(dimensions, str):
        dimensions = json.loads(dimensions)
    if not isinstance(dimensions, dict):
        raise ExportError("Static custom dimensions are malformed.")
    recorded_identity = row.get("customer_identity") or custom_value(dimensions, "customerId") or custom_value(dimensions, "collectionId")
    if recorded_identity != identity:
        raise ExportError("A static source record belongs to another customer.")
    message = row.get("raw_message", "")
    if not isinstance(message, str):
        raise ExportError("Static trace message is malformed.")
    payload, integrity = payload_from_trace(message, dimensions)
    raw_type = payload.get("dataType", payload.get("DataType"))
    if isinstance(raw_type, bool):
        raise ExportError("Static dataType must be numeric zero, not a boolean.")
    try:
        if float(raw_type) != 0:
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        raise ExportError("The static query returned a payload that is not DataType 0.") from None
    device = row.get("device_id") or custom_value(dimensions, "deviceId") or payload.get("deviceId", payload.get("DeviceID", ""))
    if not isinstance(device, str) or not device.endswith("-" + identity):
        raise ExportError("A static source has a foreign or missing device customer suffix.")
    for key, value in payload.items():
        if str(key).casefold() == "deviceid" and value and value != device:
            raise ExportError("Static payload device identity conflicts with its trace device.")
        if str(key).casefold() == "customer" and value and value != identity:
            raise ExportError("Static payload customer identity conflicts with its trace customer.")
    logged = row.get("logged_at_utc")
    if not isinstance(logged, str):
        raise ExportError("Static timestamp is missing.")
    parse_utc(logged)
    device_timestamp = None
    try:
        value = float(payload.get("msgTimestamp", payload.get("MsgTimestamp")))
        if value >= 0:
            device_timestamp = utc_text(datetime.fromtimestamp(value, timezone.utc))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return {
        "record_kind": "static", "event_id": 11005, "data_type": 0,
        "logged_at_utc": logged, "device_timestamp_utc": device_timestamp,
        "customer_identity": identity,
        "customer_name": row.get("customer_name") or custom_value(dimensions, "customerName") or "",
        "device_id": device, "static_data": payload, "raw_message": message,
        "custom_dimensions": dimensions, "item_count": row.get("item_count", 1),
        "operation_id": row.get("operation_id", ""), "payload_integrity": integrity,
    }


class StaticExporter:
    def __init__(self, settings: Settings, client, *, progress=print):
        self.settings, self.client, self.progress = settings, client, progress
        self.directory = initialize_customer(settings)
        self.path = safe_path(self.directory, "static_manifest.json")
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
        count = 0
        try:
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    row = json.loads(line)
                    if (row.get("customer_identity") != self.settings.customer_identity or row.get("data_type") != 0
                            or not row.get("device_id", "").endswith("-" + self.settings.customer_identity)
                            or not isinstance(row.get("static_data"), dict)
                            or not start <= parse_utc(row["logged_at_utc"]) < end):
                        return False
                    for key, value in row["static_data"].items():
                        if str(key).casefold() == "deviceid" and value and value != row["device_id"]:
                            return False
                        if str(key).casefold() == "customer" and value and value != self.settings.customer_identity:
                            return False
                    count += 1
        except (ValueError, TypeError, KeyError, AttributeError):
            return False
        return count == entry["row_count"]

    def export(self, *, slice_hours: float = 24, new_window: bool = False) -> dict:
        if not 1/60 <= slice_hours <= 24:
            raise ExportError("Static slice hours must be between 1/60 and 24.")
        with customer_lock(self.directory):
            parent_path = safe_path(self.directory, "export_manifest.json")
            if not parent_path.exists():
                raise ExportError("Export the main customer window before exporting static data.")
            parent = json.loads(parent_path.read_text(encoding="utf-8"))
            if parent.get("customer_identity") != self.settings.customer_identity:
                raise ExportError("The main export belongs to another customer.")
            application = self.client.resolve_application()
            if application != parent.get("app_insights_app_id"):
                raise ExportError("Static data and the main export must use the same telemetry application.")
            start, end = parse_utc(parent["start_utc"]), parse_utc(parent["end_utc"])
            previous = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else None
            compatible = bool(previous and previous.get("parent_run_id") == parent.get("run_id")
                and previous.get("query_version") == STATIC_QUERY_VERSION and previous.get("customer_identity") == self.settings.customer_identity
                and previous.get("app_insights_app_id") == application and previous.get("start_utc") == utc_text(start)
                and previous.get("end_utc") == utc_text(end))
            if compatible and not new_window:
                self.manifest = previous
                slice_hours = previous["slice_hours"]
                self.progress("Resuming static data for the saved main export window.")
            else:
                if previous:
                    write_json(safe_path(self.directory, f"manifests/static_{previous['run_id']}.json"), previous)
                self.manifest = {
                    "schema_version": 1, "query_version": STATIC_QUERY_VERSION,
                    "run_id": end.strftime("%Y%m%d") + "_" + uuid.uuid4().hex[:12], "parent_run_id": parent.get("run_id"),
                    "app_insights_app_id": application, "customer_identity": self.settings.customer_identity,
                    "customer_name": self.settings.customer_name, "start_utc": utc_text(start), "end_utc": utc_text(end),
                    "slice_hours": slice_hours, "status": "running", "slices": {},
                    "source": "Application Insights Event11005; DataType/dataType 0; structured payload chunks",
                    "expected_static_interval_minutes": 60,
                    "limitations": ["Retained static snapshots only; sampling and pipeline limits can omit transmissions.",
                                    "Snapshot/update time is not Portal enrollment date; group membership is not inferred from machine names."],
                }
            self.manifest["status"] = "running"
            self._save()
            write_bytes(safe_path(self.directory, "queries/static_window.kql"), build_static_query(self.settings.customer_identity, start, end).encode())
            try:
                for begin, finish in segment_windows(start, end, slice_hours):
                    self._window(begin, finish)
            except (AzureError, ExportError, OSError, ValueError, TypeError) as exc:
                self.manifest["status"] = "failed"
                self.manifest["failure"] = str(exc) if isinstance(exc, (AzureError, ExportError)) else type(exc).__name__
                self._save()
                raise
            leaves = [item for item in self.manifest["slices"].values() if item.get("status") == "complete"]
            self.manifest["row_count"] = sum(item["row_count"] for item in leaves)
            self.manifest["static_row_count"] = self.manifest["row_count"]
            self.manifest["source_record_count"] = sum(item["source_record_count"] for item in leaves)
            self.manifest["status"] = "complete"
            self.manifest.pop("failure", None)
            self._save()
            return self.manifest

    def _window(self, start: datetime, end: datetime):
        key = start.strftime("%Y%m%dT%H%M%S%fZ") + "_" + end.strftime("%Y%m%dT%H%M%S%fZ")
        old = self.manifest["slices"].get(key, {})
        if self._valid_cache(old, start, end):
            self.progress(f"Verified cached static window {utc_text(start)} ({old['row_count']} records).")
            return
        if old.get("status") == "split":
            middle = parse_utc(old["split_at_utc"])
            if not start < middle < end:
                raise ExportError("Saved static data has an invalid split boundary.")
            self._window(start, middle); self._window(middle, end)
            return
        entry = {"start_utc": utc_text(start), "end_utc": utc_text(end), "status": "running"}
        self.manifest["slices"][key] = entry
        self._save()
        self.progress(f"Querying static DataType 0: {entry['start_utc']} to {entry['end_utc']}...")
        try:
            counts = self.client.query(build_static_query(self.settings.customer_identity, start, end, count_only=True))
            if len(counts) != 1 or type(counts[0].get("record_count")) is not int or counts[0]["record_count"] < 0:
                raise SplitRequired("Static source count could not be validated.")
            count = counts[0]["record_count"]
            if count > self.settings.max_rows:
                raise SplitRequired("Static window exceeds the configured row budget.")
            source = self.client.query(build_static_query(self.settings.customer_identity, start, end)) if count else []
            if len(source) != count:
                raise SplitRequired("Static source count differs from returned records.")
        except SplitRequired as exc:
            if (end-start).total_seconds() < self.settings.min_slice_seconds*2:
                entry.update(status="failed", reason=str(exc)); self._save()
                raise ExportError("A minimum-size static window remains incomplete; no partial rows were accepted.") from None
            middle = start+(end-start)/2
            entry.update(status="split", split_at_utc=utc_text(middle), reason=str(exc)); self._save()
            self.progress("Splitting static window after a size, timeout or count limit.")
            self._window(start, middle); self._window(middle, end)
            return
        records = [normalize_static_source(row, self.settings.customer_identity) for row in source]
        if any(not start <= parse_utc(row["logged_at_utc"]) < end for row in records):
            raise ExportError("An out-of-window static record was returned.")
        relative = f"static/{self.manifest['run_id']}/{key}.jsonl"
        path = safe_path(self.directory, relative)
        write_bytes(path, "".join(json.dumps(row, ensure_ascii=False, allow_nan=False)+"\n" for row in records).encode())
        integrity = Counter(row["payload_integrity"] for row in records)
        entry.update(status="complete", path=relative, sha256=file_hash(path), row_count=len(records),
                     source_record_count=count, payload_integrity_counts=dict(integrity))
        self._save()
        self.progress(f"Saved {len(records)} static snapshots.")

