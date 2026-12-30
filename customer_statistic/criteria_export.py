"""Supplemental assignment/peripheral logs for explaining recorded health states."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid

from .azure import AzureError, SplitRequired
from .exporter import ExportError, custom_value, customer_lock, file_hash, initialize_customer, safe_path, segment_windows, write_bytes, write_json
from .queries import parse_utc, utc_text

EVENT_IDS = frozenset({2200, 2300, 2400, 2500, 2600, 2700, 2800, 3000})
QUERY_VERSION = "criteria-support-2200-2800-3000-v1"


def build_criteria_query(identity: str, start: datetime, end: datetime, *, count_only: bool = False) -> str:
    if start >= end:
        raise ValueError("Criterion query requires an increasing UTC window.")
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
| where event_id in (2200, 2300, 2400, 2500, 2600, 2700, 2800, 3000)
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


def normalize_criteria_source(row: dict, identity: str) -> dict:
    if not isinstance(row, dict):
        raise ExportError("Criterion trace must be a JSON object.")
    dims = row.get("custom_dimensions", {})
    if isinstance(dims, str):
        dims = json.loads(dims)
    if not isinstance(dims, dict) or not isinstance(row.get("raw_message", ""), str):
        raise ExportError("Criterion trace dimensions/message are malformed.")
    device = row.get("device_id") or custom_value(dims, "deviceId")
    if not isinstance(device, str) or not device.endswith("-" + identity):
        raise ExportError("Criterion trace has a foreign or missing device identity.")
    dimension_device = custom_value(dims, "deviceId")
    if dimension_device and dimension_device != device:
        raise ExportError("Criterion trace device identity conflicts with its dimensions.")
    original_identity = row.get("recorded_customer_identity")
    if original_identity is None:
        original_identity = custom_value(dims, "customerId") or custom_value(dims, "collectionId") or ""
    if original_identity and original_identity != identity:
        raise ExportError("Criterion trace customer conflicts with its device identity.")
    dimension_identity = custom_value(dims, "customerId") or custom_value(dims, "collectionId")
    if dimension_identity and dimension_identity != identity:
        raise ExportError("Criterion trace dimensions belong to another customer.")
    if row.get("customer_identity") not in (None, "", identity):
        raise ExportError("Criterion trace belongs to another customer.")
    try:
        event = int(row.get("event_id"))
        parse_utc(row["logged_at_utc"])
    except (ValueError, KeyError, TypeError):
        raise ExportError("Criterion trace event/timestamp is invalid.") from None
    if event not in EVENT_IDS:
        raise ExportError("Unexpected event in criterion support export.")
    return {"record_kind": "criterion_source", "customer_identity": identity,
            "recorded_customer_identity": original_identity, "device_id": device,
            "event_id": event, "logged_at_utc": row["logged_at_utc"],
            "raw_message": row.get("raw_message", ""), "custom_dimensions": dims,
            "item_count": row.get("item_count", 1), "operation_id": row.get("operation_id", ""),
            "operation_parent_id": row.get("operation_parent_id", "")}


class CriteriaExporter:
    def __init__(self, settings, client, *, progress=print):
        self.settings, self.client, self.progress = settings, client, progress
        self.directory = initialize_customer(settings)
        self.path = safe_path(self.directory, "criteria_manifest.json")
        self.manifest = {}

    def _save(self):
        self.manifest["updated_at_utc"] = utc_text(datetime.now(timezone.utc))
        write_json(self.path, self.manifest)

    def _valid_cache(self, entry, low, high):
        if (entry.get("status") != "complete" or entry.get("start_utc") != utc_text(low)
                or entry.get("end_utc") != utc_text(high) or type(entry.get("row_count")) is not int
                or entry.get("row_count") != entry.get("source_record_count")
                or not entry.get("path") or not entry.get("sha256")):
            return False
        path = safe_path(self.directory, entry["path"])
        if not path.is_file() or file_hash(path) != entry["sha256"]:
            return False
        count = 0
        try:
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    row = json.loads(line)
                    if not isinstance(row, dict) or row.get("customer_identity") != self.settings.customer_identity:
                        return False
                    normalize_criteria_source(row, self.settings.customer_identity)
                    if not low <= parse_utc(row["logged_at_utc"]) < high:
                        return False
                    count += 1
        except (ValueError, KeyError, TypeError, ExportError):
            return False
        return count == entry["row_count"]

    def export(self, *, slice_hours=24, new_window=False):
        if not 1/60 <= slice_hours <= 24:
            raise ExportError("Criterion slice hours must be between 1/60 and 24.")
        with customer_lock(self.directory):
            parent = json.loads(safe_path(self.directory, "export_manifest.json").read_text(encoding="utf-8"))
            application = self.client.resolve_application()
            if parent.get("customer_identity") != self.settings.customer_identity or application != parent.get("app_insights_app_id"):
                raise ExportError("Criterion export must match the main customer and Application Insights resource.")
            low, high = parse_utc(parent["start_utc"]), parse_utc(parent["end_utc"])
            previous = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else None
            binding = {"parent_run_id": parent.get("run_id"), "customer_identity": self.settings.customer_identity,
                       "app_insights_app_id": application, "start_utc": utc_text(low), "end_utc": utc_text(high),
                       "query_version": QUERY_VERSION}
            if previous and all(previous.get(key) == value for key, value in binding.items()) and not new_window:
                self.manifest = previous
                slice_hours = previous["slice_hours"]
            else:
                if previous:
                    write_json(safe_path(self.directory, f"manifests/criteria_{previous['run_id']}.json"), previous)
                self.manifest = {**binding, "schema_version": 1,
                    "run_id": high.strftime("%Y%m%d")+"_"+uuid.uuid4().hex[:12],
                    "customer_name": self.settings.customer_name, "slice_hours": slice_hours, "slices": {},
                    "source": "Assignment/peripheral criterion support logs; event IDs 2200-2800 and 3000",
                    "limitations": ["Source-reported criterion evidence is not an explicit aggregate-cause record or independent physical outcome.",
                                    "Agent results may be logged as Event2500; payload type disambiguation is required."]}
            self.manifest["status"] = "running"
            self._save()
            write_bytes(safe_path(self.directory, "queries/criteria_window.kql"), build_criteria_query(self.settings.customer_identity, low, high).encode())
            try:
                for begin, finish in segment_windows(low, high, slice_hours):
                    self._window(begin, finish)
            except (AzureError, ExportError, OSError, ValueError, TypeError) as exc:
                self.manifest.update(status="failed", failure=str(exc) if isinstance(exc, (AzureError, ExportError)) else type(exc).__name__)
                self._save()
                raise
            leaves = [v for v in self.manifest["slices"].values() if v.get("status") == "complete"]
            self.manifest.update(status="complete", row_count=sum(v["row_count"] for v in leaves), source_record_count=sum(v["source_record_count"] for v in leaves))
            self.manifest.pop("failure", None)
            self._save()
            return self.manifest

    def _window(self, low, high):
        key = low.strftime("%Y%m%dT%H%M%S%fZ")+"_"+high.strftime("%Y%m%dT%H%M%S%fZ")
        old = self.manifest["slices"].get(key, {})
        if self._valid_cache(old, low, high):
            self.progress(f"Verified cached criterion window {utc_text(low)} ({old['row_count']} records).")
            return
        if old.get("status") == "split":
            middle = parse_utc(old["split_at_utc"])
            if not low < middle < high:
                raise ExportError("Invalid saved criterion split boundary.")
            self._window(low, middle)
            self._window(middle, high)
            return
        entry = {"start_utc": utc_text(low), "end_utc": utc_text(high), "status": "running"}
        self.manifest["slices"][key] = entry
        self._save()
        self.progress(f"Querying criterion support logs: {utc_text(low)} to {utc_text(high)}...")
        try:
            counts = self.client.query(build_criteria_query(self.settings.customer_identity, low, high, count_only=True))
            if len(counts) != 1 or type(counts[0].get("record_count")) is not int or counts[0]["record_count"] < 0:
                raise SplitRequired("Criterion count could not be validated.")
            count = counts[0]["record_count"]
            if count > self.settings.max_rows:
                raise SplitRequired("Criterion window exceeds the row budget.")
            source = self.client.query(build_criteria_query(self.settings.customer_identity, low, high)) if count else []
            if len(source) != count:
                raise SplitRequired("Criterion source count differs from returned records.")
        except SplitRequired as exc:
            if (high-low).total_seconds() < self.settings.min_slice_seconds*2:
                raise ExportError("A minimum criterion window remains incomplete; partial rows were not accepted.") from None
            middle = low+(high-low)/2
            entry.update(status="split", split_at_utc=utc_text(middle), reason=str(exc))
            self._save()
            self._window(low, middle)
            self._window(middle, high)
            return
        rows = [normalize_criteria_source(row, self.settings.customer_identity) for row in source]
        if any(not low <= parse_utc(row["logged_at_utc"]) < high for row in rows):
            raise ExportError("Criterion query returned an out-of-window row.")
        relative = f"criteria/{self.manifest['run_id']}/{key}.jsonl"
        path = safe_path(self.directory, relative)
        write_bytes(path, "".join(json.dumps(row, ensure_ascii=False, allow_nan=False)+"\n" for row in rows).encode())
        entry.update(status="complete", path=relative, sha256=file_hash(path), row_count=len(rows), source_record_count=count)
        self._save()
        self.progress(f"Saved {len(rows)} criterion source records.")
