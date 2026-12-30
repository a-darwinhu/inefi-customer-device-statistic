"""Allowlisted key-return-path evidence, kept separate from enrollment metadata.

Only successful VIPERKEYGEN Event41000 records are aggregated. Request and
response bodies, keys, raw trace messages and dimension bags are never exported.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

UTC = timezone.utc
SOURCE_RESOURCE = "FLYPRDVIPFUN004"
LIMITATIONS = [
    "First key-generation success means the earliest retained Event41000 VIPERKEYGEN FuncEndSuccess evidence of reaching the key-return path, not the first event ever.",
    "This does not prove the client received a response, DPS registration, IoT Hub enrollment, first activation or device enrollment. enrolled_at_utc is unchanged.",
    "The search covers the specified available-history interval in the license-service resource, separately from the frozen telemetry window; retention and sampling can hide earlier successes.",
]
FIELDS = ("device_id", "first_keygen_success_at_utc", "last_keygen_success_at_utc", "retained_success_rows", "weighted_rows", "first_operation_id", "first_invocation_id")


def _dt(value):
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return result.astimezone(UTC) if result.tzinfo is not None else None


def _iso(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _identity(identity):
    if not isinstance(identity, str) or re.fullmatch(r"[A-Za-z0-9]+", identity) is None:
        raise ValueError("Customer identity must be a nonempty alphanumeric identifier.")
    return identity


def build_keygen_query(identity, start, end):
    """Build an aggregate-only KQL query; callers choose the explicit history end."""
    identity = _identity(identity)
    start, end = _dt(start), _dt(end)
    if start is None or end is None or start >= end:
        raise ValueError("Key history requires an explicit aware start/end interval.")
    # Raw strings keep regex escapes intact; an ordinary '\b' becomes backspace.
    return rf'''let targetCustomer = {json.dumps(identity)};
let getCD = (cd:dynamic, key:string) {{
    let pascalKey = strcat(toupper(substring(key, 0, 1)), substring(key, 1));
    coalesce(tostring(cd[strcat("prop__", key)]), tostring(cd[strcat("prop_", key)]),
             tostring(cd[key]), tostring(cd[tolower(key)]),
             tostring(cd[strcat("prop__", pascalKey)]), tostring(cd[pascalKey]),
             tostring(cd[strcat("prop__", tolower(key))]))
}};
traces
| where timestamp >= datetime({_iso(start)}) and timestamp < datetime({_iso(end)})
| extend event_id = toint(coalesce(customDimensions["EventId"], customDimensions["eventId"], customDimensions["eventid"]))
| where event_id == 41000
| where getCD(customDimensions, "function") == "VIPERKEYGEN"
| where message has_cs "FuncEndSuccess"
| extend successMessage = coalesce(getCD(customDimensions, "successMessage"), getCD(customDimensions, "Message"))
| extend device_id = extract(@"^\s*deviceId:\s*([0-9A-Fa-f]{{12}}-[A-Za-z0-9]+)\s*$", 1, successMessage)
| where isnotempty(device_id) and device_id endswith_cs strcat("-", targetCustomer)
| extend safe_operation_id = tostring(operation_Id), safe_invocation_id = getCD(customDimensions, "InvocationId"), sampling_weight = tolong(coalesce(itemCount, 1))
| summarize retained_success_rows = count(), weighted_rows = countif(sampling_weight > 1),
    last_keygen_success_at_utc = max(timestamp), arg_min(timestamp, safe_operation_id, safe_invocation_id) by device_id
| project device_id, first_keygen_success_at_utc = timestamp, last_keygen_success_at_utc,
    retained_success_rows, weighted_rows, first_operation_id = safe_operation_id, first_invocation_id = safe_invocation_id
| order by device_id asc
'''


def load_key_provisioning(customer_dir, identity, known_device_ids):
    """Validate safe aggregates and return markers only for already-known devices.

    This loader never creates fleet devices or interprets a key log as enrollment.
    Unknown metadata fields are ignored rather than copied into published output.
    """
    customer_dir = Path(customer_dir)
    path = customer_dir / "metadata" / "key_provisioning.json"
    known = set(known_device_ids)
    result = {"available": False, "customer_identity": identity, "source_resource": SOURCE_RESOURCE,
              "devices": [], "by_device": {}, "quality": {"status": "unavailable", "matched_known_devices": 0, "unknown_device_rows_ignored": 0, "rejected_rows": 0, "warnings": []}, "limitations": LIMITATIONS.copy()}
    quality = result["quality"]
    if path.exists():
        try:
            _identity(identity)
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("Metadata must be an object.")
            start, end, observed = (_dt(data.get(field)) for field in ("search_start_utc", "search_end_utc", "observed_at_utc"))
            app_id = data.get("app_insights_app_id")
            if data.get("customer_identity") != identity or data.get("source_resource") != SOURCE_RESOURCE:
                raise ValueError("Customer or source-resource binding does not match.")
            if start is None or end is None or observed is None or start >= end or end > observed:
                raise ValueError("Search and observation timestamps must be valid explicit UTC intervals.")
            if not isinstance(app_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,100}", app_id):
                raise ValueError("A source Application Insights resource identifier is required.")
            expected_hash = hashlib.sha256(build_keygen_query(identity, start, end).encode("utf-8")).hexdigest()
            if data.get("query_sha256") != expected_hash:
                raise ValueError("The metadata query hash does not match the safe aggregate query.")
            if data.get("status") != "complete" or not isinstance(data.get("devices"), list):
                raise ValueError("Key history metadata is incomplete or has no aggregate device list.")
            provenance = {"kind": "retained_keygen_success", "source": SOURCE_RESOURCE, "path": "metadata/key_provisioning.json", "event_id": 41000,
                          "observed_at_utc": _iso(observed), "scope": "earliest retained key-return-path success; not enrollment", "identity_basis": "exact full device ID marker"}
            seen = set()
            for raw in data["devices"]:
                if not isinstance(raw, dict):
                    quality["rejected_rows"] += 1
                    continue
                device_id = raw.get("device_id")
                first, last = _dt(raw.get("first_keygen_success_at_utc")), _dt(raw.get("last_keygen_success_at_utc"))
                retained, weighted = raw.get("retained_success_rows"), raw.get("weighted_rows")
                valid_id = isinstance(device_id, str) and re.fullmatch(r"[0-9A-Fa-f]{12}-"+re.escape(identity), device_id) is not None
                valid_counts = type(retained) is int and type(weighted) is int and retained > 0 and 0 <= weighted <= retained
                valid_refs = all(isinstance(raw.get(field, ""), str) and len(raw.get(field, "")) <= 256 and not any(ord(character) < 32 for character in raw.get(field, "")) for field in ("first_operation_id", "first_invocation_id"))
                if not valid_id or device_id in seen or first is None or last is None or not start <= first <= last < end or not valid_counts or not valid_refs:
                    quality["rejected_rows"] += 1
                    continue
                seen.add(device_id)
                if device_id not in known:
                    quality["unknown_device_rows_ignored"] += 1
                    continue
                row = {field: raw.get(field, "") for field in FIELDS}
                row["first_keygen_success_at_utc"], row["last_keygen_success_at_utc"] = _iso(first), _iso(last)
                row["keygen_source"] = {**provenance, "logged_at_utc": _iso(first), "operation_id": row["first_operation_id"]}
                result["devices"].append(row)
                result["by_device"][device_id] = row
            result.update(available=True, app_insights_app_id=app_id, search_start_utc=_iso(start), search_end_utc=_iso(end), observed_at_utc=_iso(observed), query_sha256=expected_hash)
            quality.update(status="partial" if quality["rejected_rows"] else "complete", matched_known_devices=len(result["devices"]), weighted_success_rows=sum(row["weighted_rows"] for row in result["devices"]))
            if quality["rejected_rows"]:
                quality["warnings"].append("Invalid or duplicate key-history aggregate rows were rejected; the remaining markers are partial evidence.")
        except (ValueError, TypeError, OSError) as error:
            quality["status"] = "invalid"
            quality["warnings"].append(str(error))
    else:
        quality["warnings"].append("Key-generation history metadata is unavailable; no key-success or enrollment timestamp is inferred.")
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    with (publish / "key_provisioning.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in result["devices"]:
            writer.writerow({field: "'"+value if isinstance((value := row.get(field)), str) and value.lstrip().startswith(("=", "+", "-", "@")) else value for field in FIELDS})
    safe_quality = {key: value for key, value in result.items() if key not in {"devices", "by_device"}}
    (publish / "key_provisioning_quality.json").write_text(json.dumps(safe_quality, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return result
