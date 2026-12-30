"""Conditional replay of retained backend criterion updates, never exact causes.

Event2000 values are already calculated by the backend. Raw Dynamic Data is used
only to bind inputs and identify uncertain update coverage, not to substitute a
different disk/RAM/temperature algorithm. Modeled counters assume no hidden
intervening updates and are not lower bounds on actual backend counters.
"""
from __future__ import annotations

import bisect
import csv
import hashlib
import json
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path

from .criteria_evidence import METRICS, _csv_value, _policy, compare_template_value
from .status_history import _dt, _iso

FAULTS = {"WARNING", "ERROR"}
ASSUMPTIONS = [
    "Modeled occurrence counts condition on the retained update sequence having no hidden intervening criterion updates; they are not actual-counter lower bounds.",
    "Logged calculations and reset intentions are assumed to have persisted for modeling; database persistence is not independently verified.",
    "Confirmed template order is used for the previous-UNKNOWN first-matching-criterion bypass; historical stored order and assignment criterion state are not independently available.",
    "The modeled aggregate uses dynamic criteria plus the last recorded aggregate for the hold branch; unknown stored assignment criteria may change the real conclusion.",
]


def _ref_key(ref):
    if not isinstance(ref, dict) or not ref.get("path") or type(ref.get("line_number")) is not int:
        return None
    return str(ref["path"]), ref["line_number"], ref.get("event_id", 2000)


def _severity(statuses):
    values = set(statuses)
    return "ERROR" if "ERROR" in values else "WARNING" if "WARNING" in values else "GOOD" if "GOOD" in values else "UNKNOWN"


def _same_run(previous, current):
    return previous == current or previous in FAULTS and current in FAULTS


def _raw_context(customer_dir, identity, start, end):
    manifest = json.loads((customer_dir / "export_manifest.json").read_text(encoding="utf-8-sig"))
    if manifest.get("customer_identity") != identity:
        raise ValueError("Replay Dynamic Data manifest belongs to another customer.")
    if _dt(manifest.get("start_utc")) != start or _dt(manifest.get("end_utc")) != end:
        raise ValueError("Replay Dynamic Data window does not match the saved status window.")
    raw_entries = manifest.get("slices", {})
    entries = list(raw_entries.values()) if isinstance(raw_entries, dict) else raw_entries
    if not isinstance(entries, list):
        raise ValueError("Replay Dynamic Data slices must be a list or mapping.")
    quality, by_key, windows, fingerprints = Counter(), defaultdict(list), [], {}
    all_rows = []
    for entry in entries:
        if entry.get("status") == "split":
            continue
        if entry.get("status") != "complete":
            quality["incomplete_dynamic_slices"] += 1
            continue
        low, high = _dt(entry.get("start_utc")), _dt(entry.get("end_utc"))
        if low is None or high is None or high <= low:
            quality["invalid_dynamic_windows"] += 1
        else:
            windows.append((low, high))
        path = (customer_dir / str(entry.get("path", ""))).resolve()
        if not path.is_relative_to(customer_dir):
            raise ValueError("Replay Dynamic Data path escapes the customer directory.")
        if not path.is_file():
            quality["missing_dynamic_files"] += 1
            continue
        digest = hashlib.sha256()
        with path.open("rb") as binary:
            for chunk in iter(lambda: binary.read(1024*1024), b""):
                digest.update(chunk)
        if not entry.get("sha256") or digest.hexdigest().casefold() != str(entry["sha256"]).casefold():
            quality["dynamic_checksum_mismatches"] += 1
            continue
        count = 0
        with path.open(encoding="utf-8-sig") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                count += 1
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError()
                except ValueError:
                    quality["invalid_dynamic_rows"] += 1
                    continue
                if row.get("customer_identity") != identity:
                    raise ValueError("Replay Dynamic Data row has foreign customer identity.")
                device = str(row.get("device_id") or "")
                stamp = _dt(row.get("logged_at_utc"))
                if not device.endswith("-"+identity) or stamp is None or not start <= stamp < end or row.get("data_type") != 1:
                    quality["invalid_dynamic_rows"] += 1
                    continue
                operation = str(row.get("operation_id") or "")
                source_ref = {"path": str(entry["path"]), "line_number": line_number, "event_id": 11005, "operation_id": operation}
                # Exact exported-line equality is sufficient proof of a retained
                # duplicate and avoids reserializing 1.8 GB of nested payloads.
                fingerprint = hashlib.sha256(line.rstrip("\r\n").encode("utf-8")).hexdigest()
                fingerprint_key = device, operation, stamp, fingerprint
                if fingerprint_key in fingerprints:
                    fingerprints[fingerprint_key]["alias_source_refs"].append(source_ref)
                    quality["duplicate_raw_dynamic_records"] += 1
                    quality["raw_dynamic_source_rows"] += 1
                    continue
                item = {"time": stamp, "device_id": device, "operation_id": operation, "item_count": row.get("item_count", 1),
                        "source_ref": source_ref, "alias_source_refs": [], "used": False}
                fingerprints[fingerprint_key] = item
                by_key[(device, operation)].append(item)
                all_rows.append(item)
                quality["raw_dynamic_source_rows"] += 1
                quality["raw_dynamic_updates"] += 1
                if isinstance(item["item_count"], (int, float)) and item["item_count"] > 1:
                    quality["weighted_dynamic_updates"] += 1
        if type(entry.get("row_count")) is not int or count != entry["row_count"]:
            quality["dynamic_row_count_mismatches"] += 1
    cursor = start
    for low, high in sorted(windows):
        if low != cursor or low < start or high > end:
            quality["dynamic_coverage_gaps_or_overlaps"] += 1
        cursor = max(cursor, high)
    if cursor < end:
        quality["dynamic_coverage_gaps_or_overlaps"] += 1
    for values in by_key.values():
        values.sort(key=lambda value: value["time"])
    quality["dynamic_export_partial"] = int(manifest.get("status") not in {"complete", "completed"} or any(quality[key] for key in ("incomplete_dynamic_slices", "invalid_dynamic_windows", "missing_dynamic_files", "dynamic_checksum_mismatches", "invalid_dynamic_rows", "dynamic_row_count_mismatches", "dynamic_coverage_gaps_or_overlaps")))
    return by_key, all_rows, quality


def _save(customer_dir, quality, output_rows):
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    fields = ["device_id", "logged_at_utc", "recorded_status", "replay_status", "criterion_type", "value", "integer_value", "criterion_status", "previous_criterion_status", "modeled_occurrence", "contiguous_observed_run", "required_consecutive", "modeled_qualified", "contiguous_qualified", "previous_UNKNOWN_bypass", "coverage_flags", "sequence_start_utc", "sequence_end_utc", "source_ref", "dynamic_source_ref", "assumptions"]
    with (publish / "health_consecutive_replay.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in output_rows:
            writer.writerow({field: _csv_value(row.get(field)) for field in fields})
    (publish / "health_consecutive_replay_quality.json").write_text(json.dumps(quality, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")


def replay_consecutive_history(customer_dir, history, identity, start, end, *, metric_events):
    """Enrich all bad changes using every distinct retained Event2000 update."""
    customer_dir = Path(customer_dir).resolve()
    start, end = _dt(start), _dt(end)
    if start is None or end is None or end <= start:
        raise ValueError("Consecutive replay requires an aware frozen window.")
    policy = _policy(customer_dir, identity, start, end)
    targets = [row for row in history.get("state_changes", []) if row.get("current_status") in FAULTS]
    target_ids = {id(row) for row in targets}
    if not policy["historical_policy_confirmed"]:
        quality = {"available": False, "policy_binding_valid": False, "target_bad_changes": len(targets), "warnings": ["Historical policy is not confirmed and pinned for this customer/window; no counter replay was applied."], "assumptions": ASSUMPTIONS}
        for row in targets:
            row.setdefault("evidence", {})["replay"] = {"status": "unresolved", "likely_contributors": [], "possible_contributors": [], "criteria": [], "modeled_aggregate": None, "matches_recorded": None, "coverage_flags": ["unconfirmed_policy"], "assumptions": ASSUMPTIONS, "metric_source_ref": None, "dynamic_source_ref": None}
        history["consecutive_replay"] = {"available": False, "policy_version": policy.get("version"), "summary": {"target_bad_changes": len(targets), "unresolved": len(targets)}, "quality": quality, "limitations": quality["warnings"]}
        _save(customer_dir, quality, [])
        return history
    raw_by_key, raw_rows, quality = _raw_context(customer_dir, identity, start, end)
    raw_times = {key: [item["time"] for item in values] for key, values in raw_by_key.items()}
    expected_minutes, gap_multiple = 5., 1.5
    config_path = customer_dir / "metadata" / "analysis_rules.json"
    if config_path.exists():
        configuration = json.loads(config_path.read_text(encoding="utf-8-sig"))
        for key, default in (("expected_interval_minutes", expected_minutes), ("replay_gap_threshold_multiple", gap_multiple)):
            value = configuration.get(key, default)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                if key == "expected_interval_minutes":
                    expected_minutes = float(value)
                else:
                    gap_multiple = float(value)
    gap = timedelta(minutes=expected_minutes*gap_multiple)
    rules = policy["criteria"]
    rule_map = {rule["criterion_type"]: rule for rule in rules}
    metric_by_device, seen_refs, fingerprints = defaultdict(list), set(), {}
    for metric in metric_events:
        device = str(metric.get("device_id") or "")
        stamp = _dt(metric.get("time", metric.get("logged_at_utc")))
        ref_key = _ref_key(metric.get("source_ref"))
        if not device.endswith("-"+identity) or stamp is None or not start <= stamp < end or ref_key is None:
            quality["invalid_metric_updates"] += 1
            continue
        if ref_key in seen_refs:
            quality["duplicate_metric_source_refs"] += 1
            continue
        seen_refs.add(ref_key)
        fingerprint = metric.get("source_record_fingerprint")
        fingerprint_key = (device, stamp, str(metric.get("operation_id") or ""), fingerprint) if fingerprint else None
        if fingerprint_key and fingerprint_key in fingerprints:
            original = fingerprints[fingerprint_key]
            original["alias_refs"].append(ref_key)
            original["coverage_flags"].append("ambiguous_duplicate_metric_record")
            quality["duplicate_metric_records"] += 1
            continue
        metric = {**metric, "time": stamp, "device_id": device, "ref_key": ref_key, "alias_refs": [], "coverage_flags": []}
        if fingerprint_key:
            fingerprints[fingerprint_key] = metric
        metric_by_device[device].append(metric)
        quality["metric_updates"] += 1
    metric_ties = Counter((device, frame["time"]) for device, frames in metric_by_device.items() for frame in frames)
    aggregate_refs = defaultdict(set)
    for row in history.get("observations", []):
        reference = _ref_key(row.get("evidence", {}).get("correlated_metric_source_ref"))
        if reference:
            aggregate_refs[reference].add(row.get("current_status"))
    for device, frames in metric_by_device.items():
        frames.sort(key=lambda frame: (frame["time"], frame["ref_key"]))
        for frame in frames:
            key = device, str(frame.get("operation_id") or "")
            raw = None
            if key[1] and key in raw_by_key:
                index = bisect.bisect_right(raw_times[key], frame["time"])-1
                while index >= 0 and raw_by_key[key][index]["used"]:
                    index -= 1
                if index >= 0 and frame["time"]-raw_times[key][index] <= timedelta(seconds=120):
                    raw = raw_by_key[key][index]
                    if index > 0 and raw_times[key][index-1] == raw["time"]:
                        frame["coverage_flags"].append("ambiguous_raw_timestamp_join")
                    raw["used"] = True
                    quality["matched_raw_dynamic_updates"] += 1
            frame["dynamic"] = raw
            all_refs = [frame["ref_key"], *frame["alias_refs"]]
            recorded_states = set().union(*(aggregate_refs[ref] for ref in all_refs))
            if not recorded_states:
                frame["coverage_flags"].append("health_update_without_recorded_aggregate")
                quality["metric_updates_without_recorded_aggregate"] += 1
            elif len(recorded_states) > 1:
                frame["coverage_flags"].append("conflicting_aggregate_states_for_metric")
            if raw is None:
                frame["coverage_flags"].append("missing_matching_raw_dynamic")
                quality["metrics_without_matching_raw_dynamic"] += 1
            if metric_ties[(device, frame["time"])] > 1:
                frame["coverage_flags"].append("ambiguous_metric_timestamp_order")
            for item, flag in ((frame, "weighted_metric_update"), (raw, "weighted_dynamic_update")):
                if item and isinstance(item.get("item_count"), (int, float)) and item["item_count"] > 1:
                    frame["coverage_flags"].append(flag)
    events_by_device = defaultdict(list)
    for device, frames in metric_by_device.items():
        events_by_device[device].extend((frame["time"], 1, frame["ref_key"], "metric", frame) for frame in frames)
    for raw in raw_rows:
        if not raw["used"]:
            quality["raw_updates_without_verified_health_check"] += 1
            events_by_device[raw["device_id"]].append((raw["time"], 0, _ref_key(raw["source_ref"]), "unverified_raw", raw))
    for index, row in enumerate(history.get("observations", [])):
        stamp = _dt(row.get("logged_at_utc"))
        if stamp is not None and start <= stamp < end:
            events_by_device[row["device_id"]].append((stamp, 2, ("aggregate", index), "aggregate", row))
    assignment_types = [rule["criterion_type"] for rule in rules if rule["criterion_type"] not in METRICS.values() and rule["enabled"] is True]
    replay_counts, output_rows = Counter(), []
    for device, events in events_by_device.items():
        states = {rule["criterion_type"]: {"status": None, "previous": None, "modeled": 0, "contiguous": 0, "value": None, "integer": None, "start": None, "time": None, "sequence": deque(maxlen=max(1, min(rule["required_consecutive"], 50))), "flags": ["unknown_initial_criterion_state"]} for rule in rules}
        prior_aggregate, last_metric, pending_break = None, None, []
        last_metric_frame = None
        snapshots = {}
        for stamp, order, identity_key, kind, event in sorted(events, key=lambda item: (item[0], item[1], str(item[2]))):
            if kind == "unverified_raw":
                pending_break.append("raw_update_without_verified_health_check")
                continue
            if kind == "metric":
                flags = list(event["coverage_flags"])
                if pending_break:
                    flags += pending_break
                    pending_break = []
                if last_metric is not None and stamp-last_metric > gap:
                    flags.append("gap_exceeds_declared_reporting_cadence")
                if quality["dynamic_export_partial"] or history.get("quality", {}).get("export_status") != "complete":
                    flags.append("partial_source_export")
                event["active_flags"] = sorted(set(flags))
                for metric_name, criterion in METRICS.items():
                    if criterion not in states:
                        continue
                    state, rule = states[criterion], rule_map[criterion]
                    value = (event.get("metrics") or {}).get(metric_name)
                    status, integer = compare_template_value(value, rule)
                    if status is None:
                        state.update(status=None, previous=state["status"], modeled=0, contiguous=0, value=None, integer=None, start=None, flags=["missing_backend_criterion_measurement"], time=stamp)
                        state["sequence"].clear()
                        continue
                    old = state["status"]
                    same = old is not None and _same_run(old, status)
                    state["modeled"] = state["modeled"]+1 if same else 1
                    state["contiguous"] = state["contiguous"]+1 if same and not flags else 1
                    if not same or flags:
                        state["sequence"].clear()
                    if not same:
                        state["start"] = stamp
                    state.update(previous=old, status=status, value=value, integer=integer, time=stamp)
                    point = {"logged_at_utc": _iso(stamp), "value": value, "integer_value": integer, "criterion_status": status,
                             "source_ref": event["source_ref"], "dynamic_source_ref": event["dynamic"]["source_ref"] if event["dynamic"] else None,
                             "coverage_flags": event["active_flags"]}
                    state["sequence"].append(point)
                    sequence_flags = {flag for item in state["sequence"] for flag in item.get("coverage_flags", [])}
                    if state["contiguous"] < rule["required_consecutive"] and old is None:
                        sequence_flags.add("unknown_initial_criterion_state")
                    state["flags"] = sorted(sequence_flags)
                raw_severity = _severity(state["status"] for criterion, state in states.items() if rule_map[criterion]["enabled"] is True and criterion in METRICS.values())
                bypass = prior_aggregate == "UNKNOWN"
                forced = None
                if bypass:
                    for rule in rules:
                        if states[rule["criterion_type"]]["status"] == raw_severity:
                            forced = rule["criterion_type"]
                            states[forced]["modeled"] = rule["required_consecutive"]
                            break
                qualified = _severity(state["status"] for criterion, state in states.items() if rule_map[criterion]["enabled"] is True and criterion in METRICS.values() and state["modeled"] >= rule_map[criterion]["required_consecutive"])
                predicted = raw_severity if bypass else prior_aggregate if qualified == "UNKNOWN" and prior_aggregate is not None else qualified if prior_aggregate is not None else None
                event["modeled_aggregate"] = predicted
                event["dynamic_qualified_status"] = qualified
                event["previous_UNKNOWN_bypass"] = bypass
                event["bypass_raw_status"] = raw_severity
                event["forced_first_criterion"] = forced
                event["prior_recorded_aggregate"] = prior_aggregate
                last_metric, last_metric_frame = stamp, event
                snapshots[event["ref_key"]] = event
                for alias in event["alias_refs"]:
                    snapshots[alias] = event
                continue
            row = event
            if row.get("source_kind") == "expiry_reset":
                for state in states.values():
                    state.update(status="UNKNOWN", previous=state["status"], modeled=0, contiguous=0, value=0, integer=0, start=None, time=stamp, flags=[])
                    state["sequence"].clear()
                last_metric_frame = None
                last_metric = stamp
                pending_break = []
                quality["recorded_expiry_reset_anchors"] += 1
            if id(row) in target_ids:
                reference = row.get("evidence", {}).get("correlated_metric_source_ref")
                frame = snapshots.get(_ref_key(reference)) if reference else None
                frame = frame if frame is last_metric_frame else None
                row_flags = [] if frame else ["no_current_metric_correlated_to_aggregate"]
                modeled_prediction = frame.get("modeled_aggregate") if frame else None
                if modeled_prediction is not None and modeled_prediction != row["current_status"]:
                    row_flags.append("modeled_aggregate_differs_from_recorded")
                if pending_break:
                    row_flags += pending_break
                likely, possible, criteria, pending = [], [], [], []
                for rule in rules:
                    criterion, state = rule["criterion_type"], states[rule["criterion_type"]]
                    flags = sorted(set(state["flags"]+row_flags))
                    bypass_eligible = bool(frame and frame["previous_UNKNOWN_bypass"] and state["status"] == frame["bypass_raw_status"] and criterion in METRICS.values())
                    modeled_qualified = state["status"] in {"GOOD", "WARNING", "ERROR"} and state["modeled"] >= rule["required_consecutive"]
                    contiguous_qualified = state["status"] in {"GOOD", "WARNING", "ERROR"} and state["contiguous"] >= rule["required_consecutive"]
                    record = {**rule, "value": state["value"], "integer_value": state["integer"], "criterion_status": state["status"], "previous_criterion_status": state["previous"],
                        "modeled_occurrence": state["modeled"] if state["status"] is not None else None, "contiguous_observed_run": state["contiguous"],
                        "modeled_qualified": modeled_qualified, "contiguous_qualified": contiguous_qualified, "previous_UNKNOWN_bypass": bypass_eligible,
                        "sequence_start_utc": state["sequence"][0]["logged_at_utc"] if state["sequence"] else None,
                        "modeled_sequence_start_utc": _iso(state["start"]) if state["start"] else None, "sequence_end_utc": _iso(state["time"]) if state["time"] else None,
                        "coverage_flags": flags, "sequence_evidence": list(state["sequence"]), "counter_is_conditional": True}
                    criteria.append(record)
                    if rule["enabled"] is not True:
                        continue
                    if criterion not in METRICS.values() or state["status"] in {None, "UNKNOWN"} or state["status"] in FAULTS and not modeled_qualified and not bypass_eligible:
                        pending.append(record)
                    if state["status"] == row["current_status"] and (modeled_qualified or bypass_eligible):
                        # With n=1 a fresh observed check qualifies independently
                        # of unknown earlier counters, gaps or weighted history.
                        hard_flags = [flag for flag in flags if flag.startswith(("ambiguous_", "conflicting_")) or flag in {"no_current_metric_correlated_to_aggregate", "modeled_aggregate_differs_from_recorded"}]
                        fresh_single_check = rule["required_consecutive"] <= 1 and frame is not None
                        record["qualification_basis"] = "fresh_single_check" if fresh_single_check else "previous_UNKNOWN_bypass" if bypass_eligible else "retained_contiguous_run"
                        bypass_flags = [flag for flag in flags if flag != "unknown_initial_criterion_state"]
                        if frame and ((fresh_single_check and not hard_flags) or contiguous_qualified and not flags or bypass_eligible and not bypass_flags):
                            likely.append(record)
                        else:
                            possible.append(record)
                replay_status = "likely" if likely else "possible" if possible else "unresolved"
                aggregate = frame.get("modeled_aggregate") if frame else None
                replay = {"status": replay_status, "likely_contributors": likely, "possible_contributors": possible, "criteria": criteria, "pending_criteria": pending,
                    "modeled_aggregate": aggregate, "modeled_dynamic_qualified_status": frame.get("dynamic_qualified_status") if frame else None,
                    "matches_recorded": aggregate == row["current_status"] if aggregate is not None else None,
                    "coverage_flags": sorted({flag for record in criteria for flag in record["coverage_flags"]}), "assumptions": ASSUMPTIONS,
                    "unknown_stored_assignment_criteria": assignment_types,
                    "metric_source_ref": frame["source_ref"] if frame else None, "dynamic_source_ref": frame["dynamic"]["source_ref"] if frame and frame["dynamic"] else None,
                    "previous_UNKNOWN_bypass": frame.get("previous_UNKNOWN_bypass") if frame else False,
                    "forced_first_criterion": frame.get("forced_first_criterion") if frame else None}
                row.setdefault("evidence", {})["replay"] = replay
                replay_counts[replay_status] += 1
                for record in likely+possible or pending or [{"criterion_type": "unresolved"}]:
                    output_rows.append({"device_id": device, "logged_at_utc": row["logged_at_utc"], "recorded_status": row["current_status"], "replay_status": replay_status,
                        **record, "source_ref": replay["metric_source_ref"], "dynamic_source_ref": replay["dynamic_source_ref"], "assumptions": ASSUMPTIONS})
            prior_aggregate = row.get("current_status")
        snapshots.clear()
    # Every target must receive an explicit result, even when its logs are absent.
    for row in targets:
        if "replay" not in row.setdefault("evidence", {}):
            row["evidence"]["replay"] = {"status": "unresolved", "likely_contributors": [], "possible_contributors": [], "criteria": [], "modeled_aggregate": None, "matches_recorded": None, "coverage_flags": ["no_replay_timeline"], "assumptions": ASSUMPTIONS, "metric_source_ref": None, "dynamic_source_ref": None}
            replay_counts["unresolved"] += 1
    quality_result = {**dict(quality), "available": True, "policy_binding_valid": True, "policy_version": policy["version"],
        "expected_interval_minutes": expected_minutes, "gap_threshold_multiple": gap_multiple, "gap_threshold_minutes": expected_minutes*gap_multiple,
        "target_bad_changes": len(targets), "replay_status_counts": dict(replay_counts), "assumptions": ASSUMPTIONS,
        "warnings": ["Raw updates without Event2000 may have been intentionally rejected or skipped; they mark uncertain acceptance/continuity and are not counted as actual missing backend checks.",
                     "Time gaps affect observed continuity only; they never reset a backend counter or create an inferred expiry event.",
                     "A fresh enabled n=1 check can qualify independently of earlier counter, gap or sampling uncertainty. It is still not proof of the unique aggregate cause.",
                     "Likely and possible contributors are conditional model outputs, not exact historical causes or independently verified backend counters."]}
    history["consecutive_replay"] = {"available": True, "policy_version": policy["version"], "summary": {"target_bad_changes": len(targets), **dict(replay_counts)}, "quality": quality_result, "limitations": ASSUMPTIONS+quality_result["warnings"]}
    _save(customer_dir, quality_result, output_rows)
    return history
