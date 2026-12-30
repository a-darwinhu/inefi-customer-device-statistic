"""Source-level criterion evidence and confirmed-policy comparisons.

These support review of a recorded aggregate status. They never reconstruct
unknown stored criterion state/counters or relabel correlation as an exact cause.
"""
from __future__ import annotations

import bisect
import csv
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from .status_history import _dt, _iso

ALLOWED = {2200, 2300, 2400, 2500, 2600, 2700, 2800, 3000}
STATES = {1: "GOOD", 2: "WARNING", -1: "ERROR", 0: "UNKNOWN"}
ALIASES = {"installationPackage": "installApplicationStatus", "installationFirmware": "upgradeFirmwareStatus"}
METRICS = {"diskUtilization": "diskUtilization", "cpuUtilization": "cpuUtilization", "memoryUtilization": "memoryUtilization", "cpuTemperature": "cpuTemperature", "batteryUtilization": "batteryPercentage", "peripheral": "peripheral"}


def _integer(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        result = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        result = int(value)
    elif isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        result = int(value)
    else:
        return None
    return result if -(2**31) <= result < 2**31 else None


def _boolean(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().casefold() in {"true", "false"}:
        return value.strip().casefold() == "true"
    return None


def assignment_category(value):
    code = _integer(value)
    if code is None or code < 0:
        return "Invalid"
    if code <= 999:
        return "Progress"
    if code <= 1999:
        return "Success"
    if code <= 2999:
        return "Failed"
    if code <= 3999:
        return "CancelledOrSkipped"
    return "Reserved"


def _dimensions(dimensions):
    return {re.sub(r"^prop_+", "", str(key), flags=re.I).casefold(): value for key, value in dimensions.items()}


def _peripheral_payload(dimensions):
    chunks = {}
    plain = None
    for original, value in dimensions.items():
        key = re.sub(r"^prop_+", "", str(original), flags=re.I)
        if key.casefold() == "message":
            if not isinstance(value, str) or plain is not None and plain != value:
                raise ValueError("Conflicting or non-string Message field")
            plain = value
        match = re.fullmatch(r"Message(\d+)", key, flags=re.I)
        if match:
            number = int(match.group(1))
            if not isinstance(value, str) or number in chunks and chunks[number] != value:
                raise ValueError("Conflicting or non-string Message chunk")
            chunks[number] = value
    joined = None
    if chunks:
        if sorted(chunks) != list(range(1, max(chunks)+1)):
            raise ValueError("Missing peripheral Message chunk")
        joined = "".join(chunks[number] for number in sorted(chunks))
    if plain is not None and joined is not None and plain != joined:
        raise ValueError("Message and numbered Message chunks disagree")
    text = plain if plain is not None else joined
    if text is None:
        raise ValueError("No peripheral JSON Message property")
    value = json.loads(text)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError("Peripheral Message must contain an array of objects")
    return value


def parse_criterion_event(row):
    """Parse structured custom dimensions without splitting literal payload pipes."""
    event = _integer(row.get("event_id"))
    if event not in ALLOWED:
        raise ValueError("Unsupported criterion EventId")
    original = row.get("custom_dimensions") or {}
    if not isinstance(original, dict):
        raise ValueError("Criterion dimensions must be an object")
    dimensions = _dimensions(original)
    canonical_device = str(row.get("device_id") or "").strip()
    dimension_device = str(dimensions.get("deviceid") or "").strip()
    if canonical_device and dimension_device and canonical_device != dimension_device:
        raise ValueError("Criterion device identities disagree")
    result = {"device_id": canonical_device or dimension_device, "event_id": event,
              "logged_at_utc": row.get("logged_at_utc"), "trace_operation_id": str(row.get("operation_id") or ""),
              "assignment_operation_id": dimensions.get("operationid"), "package_id": dimensions.get("packageid"),
              "reported_value": dimensions.get("value"), "reported_status": dimensions.get("status"),
              "messages": dimensions.get("messages", ""), "data_ts": dimensions.get("datats"),
              "criterion_type": None, "criterion_status": None, "criterion_value": None, "category": None,
              "result_scope": "criterion_support",
              "interpretation": "Recorded support log; physical or business outcome is not established."}
    if event == 3000:
        items = _peripheral_payload(original)
        normalized = []
        for item in items:
            fields = {str(key).casefold(): value for key, value in item.items()}
            code = _integer(fields.get("status"))
            normalized.append({"nodeId": fields.get("nodeid", fields.get("id")), "manufacturer": fields.get("manufacturer"),
                "model": fields.get("model"), "type": fields.get("type"), "isOnline": fields.get("isonline"),
                "status": code, "status_name": STATES.get(code), "message": fields.get("message"), "detail": fields.get("detail")})
        codes = {item["status"] for item in normalized}
        code = -1 if -1 in codes else 2 if 2 in codes else 1 if 1 in codes else -999
        result.update(criterion_type="peripheral", criterion_status=STATES.get(code, "UNKNOWN"), criterion_value=code,
                      result_scope="peripheral_snapshot",
                      peripheral_items=normalized, reported_status=code, interpretation="Per-peripheral backend classifications were recorded; the aggregate criterion is summarized with ERROR > WARNING > GOOD. Device-local identifiers do not establish physical unit identity across devices.")
    elif event in {2200, 2300}:
        boolean = _boolean(dimensions.get("value"))
        result["reported_status"] = dimensions.get("value")
        result["reported_value"] = dimensions.get("assignpackage")
        result["criterion_type"] = "installationProfile" if event == 2200 else "installationPlaylist"
        result["result_scope"] = "profile_method_list" if event == 2200 else "playlist_report"
        if event == 2200:
            if boolean is True:
                result.update(criterion_status="GOOD", criterion_value=1)
            result["interpretation"] = "The profile helper hardcodes GOOD and logs true after listing profile methods. This is not verification that every profile command succeeded; an unexpected false is preserved without inventing a result."
        elif boolean is not None:
            result.update(criterion_status="GOOD" if boolean else "ERROR", criterion_value=1 if boolean else -1,
                          interpretation="The playlist helper maps the Agent's reported boolean to a criterion result. It does not prove end-to-end playback or repair.")
    elif dimensions.get("status") is not None and dimensions.get("datatype") is not None:
        data_type = _integer(dimensions.get("datatype"))
        expected = {210: "installAgentStatus", 4: "installApplicationStatus", 2: "upgradeFirmwareStatus"}
        result["data_type"] = data_type
        result["category"] = assignment_category(dimensions.get("status"))
        result["criterion_type"] = expected.get(data_type)
        result["result_scope"] = "package_item" if result["criterion_type"] else "other_assignment_item"
        if result["criterion_type"] is not None:
            category = result["category"]
            if category in {"Success", "Failed"}:
                result.update(criterion_status="GOOD" if category == "Success" else "ERROR", criterion_value=1 if category == "Success" else -1)
            elif data_type == 2:
                result.update(criterion_status="UNKNOWN", criterion_value=0)
        result["interpretation"] = "This is a package-item result, not a reconstructed whole-assignment criterion or business outcome. Status is classified by numeric range, not Boolean conversion. Agent dataType 210 may be logged as Event2500 due to the current logger mapping. Progress/cancelled/reserved/invalid application/Agent states are not terminal criterion failures; firmware logs can retain them. PackageId is the PackageItem.operationId field. Other dataTypes (including kiosk310) are not attributed to the application criterion."
    elif event in {2400, 2500}:
        boolean = _boolean(dimensions.get("value"))
        result.update(criterion_type="installApplicationStatus" if event == 2400 else "upgradeFirmwareStatus",
                      result_scope="package_item",
                      reported_status=dimensions.get("value"), reported_value=dimensions.get("assignpackage"))
        if boolean is not None:
            result.update(criterion_status="GOOD" if boolean else "ERROR", criterion_value=1 if boolean else -1, category="Success" if boolean else "Failed")
        result["interpretation"] = "Legacy terminal package-item result: the logged value is a reported success/failure boolean. A package item is not a whole-assignment criterion; earlier failed and later successful items can coexist. It does not establish physical recovery, business impact or time saved."
    return result


def _policy(customer_dir, identity, start, end):
    policy = {"historical_policy_confirmed": False, "version": None, "criteria": [], "ignoreDisconnect": None,
              "limitations": ["Previous per-device criterion states and occurrence counters are unknown. Missing logs can hide updates; no exact aggregate cause is reconstructed."]}
    template_path = customer_dir / "metadata" / "criteria_template.json"
    provenance_path = customer_dir / "metadata" / "criteria_template_provenance.json"
    if not template_path.exists() or not provenance_path.exists():
        policy["limitations"].append("No confirmed historical template/provenance pair is available for this window.")
        return policy
    template = json.loads(template_path.read_text(encoding="utf-8-sig"))
    provenance = json.loads(provenance_path.read_text(encoding="utf-8-sig"))
    digest = hashlib.sha256(template_path.read_bytes()).hexdigest()
    pin_mismatches = []
    if provenance.get("template_version") is not None and str(provenance["template_version"]) != str(template.get("version")):
        pin_mismatches.append("template_version")
    if provenance.get("template_id") is not None and provenance["template_id"] != template.get("id"):
        pin_mismatches.append("template_id")
    if provenance.get("criteria_template_sha256") is not None and str(provenance["criteria_template_sha256"]).casefold() != digest.casefold():
        pin_mismatches.append("criteria_template_sha256")
    low, high = _dt(provenance.get("confirmed_start_utc")), _dt(provenance.get("confirmed_end_utc"))
    policy.update(version=str(template.get("version", "")), template_id=template.get("id"), criteria_template_sha256=digest,
                  confirmation_binding_mismatches=pin_mismatches, confirmation_source=provenance.get("confirmation_source"),
                  confirmed_start_utc=provenance.get("confirmed_start_utc"), confirmed_end_utc=provenance.get("confirmed_end_utc"),
                  ignoreDisconnect=_boolean(template.get("ignoreDisconnect")))
    raw = template.get("device", template.get("detail", []))
    if isinstance(raw, dict):
        raw = raw.get("criteria", [])
    valid = isinstance(raw, list) and bool(raw)
    for index, item in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(item, dict) or not item.get("criteriaType"):
            valid = False
            continue
        enabled = True if item.get("enable") is None else _boolean(item.get("enable"))
        compare = str(item.get("compareType", "")).upper()
        warning, error, consecutive = (_integer(item.get(key)) for key in ("boundWarning", "boundError", "consecutive"))
        if enabled is None or compare not in {"ASCENDING", "DESCENDING", "FLAT"} or warning is None or error is None or consecutive is None or consecutive < 0:
            valid = False
        policy["criteria"].append({"criterion_type": ALIASES.get(item["criteriaType"], item["criteriaType"]), "enabled": enabled,
            "compare_type": compare, "bound_warning": warning, "bound_error": error, "required_consecutive": consecutive,
            "source_ref": f"metadata/criteria_template.json#device[{index}]"})
    policy["historical_policy_confirmed"] = bool(valid and str(template.get("version", "")).strip() and not pin_mismatches and provenance.get("customer_identity") == identity and provenance.get("historical_policy_confirmed") is True and low and high and low <= start and end <= high and provenance.get("confirmation_source"))
    if not policy["historical_policy_confirmed"]:
        policy["limitations"].append("The supplied template does not have valid customer/window/version/ID/hash confirmation; historical comparisons were not applied.")
    else:
        policy["limitations"].append("User confirmation establishes enabled criteria and bounds for this saved window. Template occurrence/criteriaStatus defaults are not historical runtime counters or a per-device state snapshot.")
    return policy


def compare_template_value(value, rule):
    """Match Criteria.checkStatus(int), including truncation and -999 sentinel."""
    if isinstance(value, bool):
        return None, None
    try:
        number = float(value)
        if not math.isfinite(number) or not -(2**31) <= number < 2**31:
            return None, None
        number = int(number)
    except (ValueError, TypeError):
        return None, None
    if number == -999:
        return "UNKNOWN", number
    mode = rule["compare_type"]
    warning, error = rule["bound_warning"], rule["bound_error"]
    if mode == "ASCENDING":
        return ("GOOD" if number < warning else "WARNING" if number < error else "ERROR"), number
    if mode == "DESCENDING":
        return ("GOOD" if number > warning else "WARNING" if number > error else "ERROR"), number
    return STATES.get(number, "UNKNOWN"), number


def _csv_value(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        value = "'"+value
    return value


def _explanation(row, results, comparisons, policy):
    aggregate = row.get("current_status")
    signals, seen = [], set()
    names = {"peripheral": "Peripheral", "installationProfile": "Profile", "installationPlaylist": "Playlist", "installAgentStatus": "Agent assignment", "installApplicationStatus": "Application assignment", "upgradeFirmwareStatus": "Firmware assignment"}
    candidates = []
    package_names = {"installAgentStatus": "Agent package item", "installApplicationStatus": "Application package item", "upgradeFirmwareStatus": "Firmware package item"}
    package_states = defaultdict(set)
    for item in results:
        if item.get("criterion_type") in package_names and item.get("criterion_status") and item.get("enabled") is not False:
            package_states[item["criterion_type"]].add(item["criterion_status"])
    handled_packages = set()
    for item in results:
        status = item.get("criterion_status")
        if item.get("enabled") is False or not status:
            continue
        criterion = item.get("criterion_type")
        if criterion in package_names:
            if criterion in handled_packages:
                continue
            handled_packages.add(criterion)
            states = sorted(package_states[criterion], key=lambda state: {"ERROR": 0, "WARNING": 1, "GOOD": 2, "UNKNOWN": 3}.get(state, 4))
            mixed = len(states) > 1
            text = package_names[criterion] + ("s" if mixed else "") + " reported " + ", ".join(states)
            if mixed:
                text += " (mixed observed items; full assignment criterion not reconstructed)"
            candidates.append((criterion, states[0], text, mixed))
            continue
        note = " (profile helper hardcodes this result)" if criterion == "installationProfile" else ""
        candidates.append((criterion, status, f"{names.get(criterion, criterion)} recorded {status}{note}", False))
    for item in comparisons:
        if item.get("enabled") is not True or item.get("comparison_result") is None:
            continue
        criterion, status = item["criterion_type"], item["comparison_result"]
        if item["compare_type"] == "FLAT":
            bounds = "FLAT status mapping"
        else:
            bounds = f"{item['compare_type']} warning {item['bound_warning']}/error {item['bound_error']}"
        candidates.append((criterion, status, f"{criterion}={item['integer_value']} compares {status} ({bounds}; requires {item['required_consecutive']}, counter unknown)", False))
    candidates.sort(key=lambda item: (not item[3], item[1] != aggregate, {"ERROR": 0, "WARNING": 1, "GOOD": 2, "UNKNOWN": 3}.get(item[1], 4)))
    for criterion, status, text, mixed in candidates:
        if criterion not in seen:
            seen.add(criterion)
            signals.append(text)
        if len(signals) == 3:
            break
    if not signals:
        return "Related logs do not establish an enabled criterion result for this aggregate state; disabled criteria are excluded. Prior stored criterion state and counters remain unknown."
    prefix = f"No matching {aggregate} criterion result was recorded in this operation. " if aggregate in {"ERROR", "WARNING"} and not any(item[1] == aggregate for item in candidates) else ""
    suffix = f" Template {policy['version']} is confirmed;" if policy["historical_policy_confirmed"] else " Historical policy is unconfirmed;"
    return prefix + "Supporting evidence: " + "; ".join(signals) + "." + suffix + " prior stored state/counters are unknown, so this is not the exact aggregate cause or verified physical recovery."


def _load_events(customer_dir, identity, start, end, selected_keys):
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    fields = ["device_id", "logged_at_utc", "event_id", "criterion_type", "result_scope", "category", "criterion_status", "criterion_value", "reported_status", "reported_value", "assignment_operation_id", "package_id", "messages", "trace_operation_id", "interpretation", "peripheral_items", "source_ref"]
    quality = Counter()
    event_counts, criterion_counts = Counter(), Counter()
    index = defaultdict(list)
    manifest_path = customer_dir / "criteria_manifest.json"
    reason = None
    manifest = None
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if manifest.get("customer_identity") != identity:
            raise ValueError("Criterion manifest customer identity does not match the target.")
        parent_path = customer_dir / "export_manifest.json"
        if parent_path.exists():
            parent = json.loads(parent_path.read_text(encoding="utf-8-sig"))
            if parent.get("customer_identity") not in (None, "", identity):
                raise ValueError("Current export manifest customer identity differs from criterion target.")
            for own, parent_key in (("parent_run_id", "run_id"), ("app_insights_app_id", "app_insights_app_id")):
                if parent.get(parent_key) and manifest.get(own) != parent[parent_key]:
                    quality["binding_mismatches"] += 1
        if _dt(manifest.get("start_utc")) != start or _dt(manifest.get("end_utc")) != end:
            quality["manifest_window_mismatch"] += 1
        if quality["binding_mismatches"] or quality["manifest_window_mismatch"]:
            reason = "Criterion source export is stale or does not match the current run/resource/window; it was not used."
    else:
        reason = "Criterion source logs have not been exported for this window. Missing assignment logs do not establish healthy stored assignment criteria."
    with (publish / "device_criterion_events.csv").open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        if reason is None:
            entries = manifest.get("slices", {})
            entries = list(entries.values()) if isinstance(entries, dict) else entries
            if not isinstance(entries, list):
                raise ValueError("Criterion export slices must be a list or mapping.")
            windows = []
            for entry in entries:
                if entry.get("status") == "split":
                    continue
                if entry.get("status") != "complete":
                    quality["incomplete_slices"] += 1
                    continue
                if type(entry.get("source_record_count")) is not int or entry.get("source_record_count") != entry.get("row_count"):
                    quality["source_record_count_mismatches"] += 1
                low, high = _dt(entry.get("start_utc")), _dt(entry.get("end_utc"))
                if low is None or high is None or high <= low:
                    quality["invalid_slice_windows"] += 1
                else:
                    windows.append((low, high))
                path = (customer_dir / str(entry.get("path", ""))).resolve()
                if not path.is_relative_to(customer_dir):
                    raise ValueError("Criterion export path escapes its customer directory.")
                if not path.is_file():
                    quality["missing_files"] += 1
                    continue
                digest = hashlib.sha256()
                with path.open("rb") as binary:
                    for chunk in iter(lambda: binary.read(1024*1024), b""):
                        digest.update(chunk)
                if not entry.get("sha256") or digest.hexdigest().casefold() != str(entry["sha256"]).casefold():
                    quality["checksum_mismatches"] += 1
                    continue
                count = 0
                with path.open(encoding="utf-8-sig") as handle:
                    for line_number, line in enumerate(handle, 1):
                        if not line.strip():
                            continue
                        count += 1
                        quality["raw_rows"] += 1
                        try:
                            row = json.loads(line)
                        except ValueError:
                            quality["malformed_rows"] += 1
                            continue
                        if not isinstance(row, dict):
                            quality["malformed_rows"] += 1
                            continue
                        if row.get("customer_identity") != identity:
                            raise ValueError("A criterion row has missing or foreign customer identity.")
                        dimensions = row.get("custom_dimensions") or {}
                        normalized = _dimensions(dimensions) if isinstance(dimensions, dict) else {}
                        recorded_identity = row.get("recorded_customer_identity")
                        dimension_identity = normalized.get("customerid") or normalized.get("collectionid")
                        if recorded_identity not in (None, "", identity) or dimension_identity not in (None, "", identity):
                            raise ValueError("Criterion recorded/dimension customer identity conflicts with its target.")
                        stamp = _dt(row.get("logged_at_utc"))
                        if stamp is None or not start <= stamp < end:
                            quality["invalid_or_outside_timestamps"] += 1
                            continue
                        try:
                            parsed = parse_criterion_event(row)
                        except (ValueError, TypeError):
                            quality["unparsed_rows"] += 1
                            continue
                        if not parsed["device_id"].endswith("-"+identity):
                            quality["foreign_device_rows"] += 1
                            continue
                        parsed["source_ref"] = {"path": str(entry["path"]), "line_number": line_number, "event_id": parsed["event_id"],
                            "operation_id": parsed["trace_operation_id"], "recorded_customer_identity": row.get("recorded_customer_identity"), "identity_basis": row.get("identity_basis")}
                        event_counts[str(parsed["event_id"])] += 1
                        criterion_counts[parsed["criterion_type"] or "unattributed"] += 1
                        quality["parsed_events"] += 1
                        if isinstance(row.get("item_count"), (int, float)) and row["item_count"] > 1:
                            quality["sampling_weighted_rows"] += 1
                        writer.writerow({field: _csv_value(parsed.get(field)) for field in fields})
                        key = parsed["device_id"], parsed["trace_operation_id"]
                        if parsed["trace_operation_id"] and key in selected_keys:
                            parsed["_time"] = stamp
                            index[key].append(parsed)
                if type(entry.get("row_count")) is not int or count != entry["row_count"]:
                    quality["row_count_mismatches"] += 1
            cursor = start
            for low, high in sorted(windows):
                if low != cursor:
                    quality["coverage_gaps_or_overlaps"] += 1
                if low < start or high > end:
                    quality["windows_outside_requested_range"] += 1
                cursor = max(cursor, high)
            if cursor < end:
                quality["coverage_gaps_or_overlaps"] += 1
    for values in index.values():
        values.sort(key=lambda value: value["_time"])
    bad = ("binding_mismatches", "manifest_window_mismatch", "incomplete_slices", "invalid_slice_windows", "missing_files", "checksum_mismatches", "malformed_rows", "invalid_or_outside_timestamps", "unparsed_rows", "foreign_device_rows", "row_count_mismatches", "source_record_count_mismatches", "coverage_gaps_or_overlaps", "windows_outside_requested_range")
    status = "unavailable" if reason else "complete" if manifest.get("status") in {"complete", "completed"} and not any(quality[key] for key in bad) else "partial"
    missing_assignments = [name for name in ("installationProfile", "installationPlaylist", "installAgentStatus", "installApplicationStatus", "upgradeFirmwareStatus") if not criterion_counts[name]]
    warnings = [reason] if reason else []
    warnings += ["Criterion events are supporting recorded results, not proof of the exact aggregate cause, physical recovery or business success.", "Absent assignment logs do not clear previously stored assignment criteria or prove that no assignment occurred."]
    if missing_assignments:
        warnings.append("No retained source events for: " + ", ".join(missing_assignments) + ".")
    result = {**dict(quality), "export_status": status, "event_id_counts": {str(event): event_counts[str(event)] for event in sorted(ALLOWED)}, "criterion_event_counts": dict(criterion_counts), "assignment_coverage_unavailable": missing_assignments, "warnings": warnings}
    return index, result


def enrich_status_evidence(customer_dir, history, identity, start, end):
    """Enrich bounded ledger rows while preserving all original status semantics."""
    customer_dir = Path(customer_dir).resolve()
    start, end = _dt(start), _dt(end)
    if start is None or end is None or end <= start:
        raise ValueError("Criterion evidence requires a timezone-aware saved window.")
    policy = _policy(customer_dir, identity, start, end)
    history["criteria_policy"] = policy
    rules = {row["criterion_type"]: row for row in policy["criteria"]}
    selected, seen = [], set()
    for row in [*history.get("state_changes", []), *history.get("initial_observations", []), *history.get("latest_by_device", {}).values()]:
        if id(row) not in seen:
            seen.add(id(row))
            selected.append(row)
    keys = {(row["device_id"], str(row.get("operation_id") or "")) for row in selected}
    index, quality = _load_events(customer_dir, identity, start, end, keys)
    times = {key: [item["_time"] for item in values] for key, values in index.items()}
    matched_count = 0
    for row in selected:
        stamp = _dt(row.get("logged_at_utc"))
        evidence = row.setdefault("evidence", {})
        results = []
        key = row["device_id"], str(row.get("operation_id") or "")
        if stamp is not None and key[1] and key in index:
            high = bisect.bisect_right(times[key], stamp)
            low = bisect.bisect_left(times[key], stamp-timedelta(seconds=120))
            for item in index[key][low:high]:
                result = {name: value for name, value in item.items() if not name.startswith("_")}
                rule = rules.get(result["criterion_type"])
                enabled = rule["enabled"] if policy["historical_policy_confirmed"] and rule else None
                result.update(enabled=enabled, eligible_for_aggregate=enabled is True, aggregate_cause_confirmed=False,
                              required_consecutive=rule["required_consecutive"] if policy["historical_policy_confirmed"] and rule else None,
                              counter_state_known=False)
                results.append(result)
        matched_count += len(results)
        evidence["criterion_results"] = results
        comparisons = []
        if policy["historical_policy_confirmed"]:
            metrics = evidence.get("metrics") or {}
            values = {criterion: (value, "correlated_Event2000") for metric, criterion in METRICS.items() if (value := metrics.get(metric)) is not None}
            for item in results:
                # Assignment logs are per item, not a complete assignment state.
                # Never let a last successful item overwrite an earlier failure.
                if item.get("criterion_type") == "peripheral" and item.get("criterion_value") is not None:
                    values[item["criterion_type"]] = item["criterion_value"], "recorded_criterion_event"
            for criterion, (value, value_source) in values.items():
                rule = rules.get(criterion)
                if rule is None:
                    continue
                ambiguous_peripheral = criterion == "peripheral" and value_source == "correlated_Event2000" and _integer(value) == -1
                classification, integer_value = (None, None) if ambiguous_peripheral else compare_template_value(value, rule)
                comparisons.append({**rule, "value": value, "integer_value": integer_value, "value_source": value_source,
                    "comparison_result": classification, "counter_state_known": False, "aggregate_cause_confirmed": False,
                    "explanation": "Event2000 peripheral -1 can be an uncomputed default; no criterion result was inferred without a matching peripheral log." if ambiguous_peripheral else "Confirmed template comparison only. Disabled criteria are excluded from aggregation. Previous criterion state, occurrence counter and retained prior assignment criteria are unknown; this does not reconstruct the exact aggregate cause."})
        evidence["template_comparisons"] = comparisons
        explicit = evidence.get("cause_basis") == "explicit_log_reason"
        eligible = [item for item in results if item.get("criterion_status") and item.get("criterion_type") and (not policy["historical_policy_confirmed"] or item["enabled"] is True)]
        applicable_comparisons = [item for item in comparisons if item["enabled"] is True and item["comparison_result"] is not None]
        if not explicit:
            if eligible:
                evidence["cause_basis"] = "recorded_criterion_result"
                evidence["explanation"] = "Matching criterion results were logged for this device and trace operation within 120 seconds before the aggregate state. They are supporting evidence, not an exact aggregate cause or verified physical/business outcome; stored prior criteria and counters remain unknown."
            elif applicable_comparisons:
                evidence["cause_basis"] = "confirmed_template_comparison"
                evidence["explanation"] = f"Observed backend measurements were compared with template {policy['version']}, confirmed by the user for this saved window. This supports review but does not reconstruct previous criterion state, occurrence counters or the exact aggregate cause."
            elif results and policy["historical_policy_confirmed"]:
                evidence["explanation"] = "Related results were logged, but no confirmed enabled criterion can be attributed from them. Disabled playlist results are excluded; no exact aggregate cause is inferred."
            if eligible or applicable_comparisons:
                evidence["explanation"] = _explanation(row, results, comparisons, policy)
    if policy["historical_policy_confirmed"]:
        replacement = f"Template {policy['version']} enabled criteria and bounds are confirmed for this saved window; previous per-device criterion state and occurrence counters remain unknown."
        for row in history.get("observations", []):
            evidence = row.get("evidence", {})
            explanation = evidence.get("explanation", "")
            if "historical enabled criteria" in explanation.casefold() or "historical criteria" in explanation.casefold():
                evidence["explanation"] = replacement + " Correlated measurements remain supporting evidence, not an exact aggregate cause."
        for container in (history.get("quality", {}), history):
            key = "warnings" if container is history.get("quality") else "limitations"
            if isinstance(container.get(key), list):
                container[key] = [replacement if "Historical enabled criteria" in text else text for text in container[key]]
    summary = history.setdefault("summary", {})
    if history.get("observations"):
        observation_bases = Counter(row.get("evidence", {}).get("cause_basis", "not_recorded") for row in history["observations"])
        status_quality = history.setdefault("quality", {})
        for key in list(status_quality):
            if key.startswith("cause_basis_"):
                del status_quality[key]
        status_quality.update({"cause_basis_"+key: value for key, value in observation_bases.items()})
    basis_counts = Counter(row.get("evidence", {}).get("cause_basis", "not_recorded") for row in history.get("state_changes", []))
    summary.update(explicit_reason_changes=basis_counts["explicit_log_reason"], correlated_metrics_changes=basis_counts["correlated_metrics_only"], cause_not_recorded_changes=basis_counts["not_recorded"],
                   recorded_criterion_result_changes=basis_counts["recorded_criterion_result"], confirmed_template_comparison_changes=basis_counts["confirmed_template_comparison"])
    history["criteria_evidence"] = {"available": quality["export_status"] != "unavailable", "export_status": quality["export_status"], "events_count": quality.get("parsed_events", 0), "matched_event_count": matched_count,
        "events_csv": "device_criterion_events.csv", "quality_json": "device_criterion_quality.json", "quality": quality,
        "summary": {"state_change_cause_basis_counts": dict(basis_counts), "enriched_rows": len(selected)}}
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    for filename, value in (("device_criterion_quality.json", quality), ("criteria_template_policy.json", policy)):
        (publish / filename).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return history
