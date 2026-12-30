"""Conditional reboot candidates from device-time and reported machine uptime.

Boot epoch is device_timestamp - systemUpTime(seconds). A recent first sample,
an arrival-order counter decrease, or a clock correction alone is not a reboot.
No OS boot identifier or verified operating-system boot event is available here.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
METHOD_VERSION = "device-time-boot-epoch-v1"
DEFAULTS = {
    "expected_interval_minutes": 5.,
    "reboot_gap_threshold_multiple": 1.5,
    "reboot_boot_epoch_tolerance_seconds": 300.,
    "reboot_min_boot_shift_seconds": 300.,
    "reboot_boundary_tolerance_seconds": 2.,
    "reboot_clock_offset_limit_seconds": 900.,
    "reboot_clock_offset_change_seconds": 300.,
    "reboot_followup_limit": 3,
}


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
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _point(sample, order, rules):
    logged = _dt(sample.get("time", sample.get("logged_at_utc")))
    device_time = _dt(sample.get("device_time", sample.get("device_timestamp_utc")))
    uptime = _number(sample.get("uptime_seconds", sample.get("system_uptime_seconds")))
    flags = []
    if logged is None:
        flags.append("invalid_logged_timestamp")
    if device_time is None:
        flags.append("missing_or_invalid_device_timestamp")
    if uptime is None:
        flags.append("invalid_or_missing_uptime")
    boot = None
    if device_time is not None and uptime is not None:
        try:
            boot = device_time-timedelta(seconds=uptime)
            if boot < datetime(1970, 1, 1, tzinfo=UTC):
                flags.append("estimated_boot_before_unix_epoch")
        except (ValueError, OverflowError):
            flags.append("invalid_boot_epoch")
    offset = (logged-device_time).total_seconds() if logged and device_time else None
    if offset is not None and abs(offset) > rules["reboot_clock_offset_limit_seconds"]:
        flags.append("large_device_log_time_offset")
    weight = sample.get("item_count", 1)
    if isinstance(weight, (int, float)) and not isinstance(weight, bool) and weight > 1:
        flags.append("sampling_weighted_observation")
    return {"logged": logged, "device_time": device_time, "uptime": uptime, "boot": boot, "offset": offset,
            "source_ref": sample.get("source_ref"), "operation_id": sample.get("operation_id", ""),
            "payload_fingerprint": sample.get("payload_fingerprint"), "flags": flags,
            "alias_source_refs": [], "order": order, "raw_uptime": sample.get("uptime_raw"),
            "uptime_invalid_reason": sample.get("uptime_invalid_reason")}


def _evidence(point):
    return {"logged_at_utc": _iso(point["logged"]), "device_timestamp_utc": _iso(point["device_time"]),
            "system_uptime_seconds": point["uptime"], "estimated_boot_at_utc": _iso(point["boot"]),
            "device_log_offset_seconds": point["offset"], "source_ref": point["source_ref"],
            "alias_source_refs": point["alias_source_refs"], "quality_flags": point["flags"]}


def _event(device, previous, current, *, assessment, confidence, reason, flags, sequence, boot=None):
    gap = (current["device_time"]-previous["device_time"]).total_seconds() if current["device_time"] and previous["device_time"] else (current["logged"]-previous["logged"]).total_seconds() if current["logged"] and previous["logged"] else None
    shift = (current["boot"]-previous["boot"]).total_seconds() if current["boot"] and previous["boot"] else None
    basis = f"{device}|{_iso(current['device_time'])}|{current['uptime']}|{reason}"
    return {"event_id": "reboot-"+hashlib.sha256(basis.encode("utf-8")).hexdigest()[:20], "device_id": device,
            "assessment": assessment, "confidence": confidence, "confidence_scope": "conditional telemetry evidence; not a confirmed OS boot",
            "observed_at_utc": _iso(current["logged"]), "device_timestamp_utc": _iso(current["device_time"]),
            "previous_device_timestamp_utc": _iso(previous["device_time"]), "estimated_boot_at_utc": _iso(boot),
            "previous_estimated_boot_at_utc": _iso(previous["boot"]), "previous_uptime_seconds": previous["uptime"],
            "current_uptime_seconds": current["uptime"], "observation_gap_minutes": round(gap/60, 3) if gap is not None else None,
            "boot_epoch_shift_seconds": round(shift, 3) if shift is not None else None,
            "uptime_decreased": current["uptime"] < previous["uptime"] if current["uptime"] is not None and previous["uptime"] is not None else None,
            "reason_code": reason, "quality_flags": sorted(set(flags)), "source_ref": current["source_ref"],
            "previous_source_ref": previous["source_ref"], "sequence_evidence": [_evidence(item) for item in sequence]}


def detect_reboot_candidates(samples_by_device, start_utc, end_utc, *, rules=None):
    """Pure detector over normalized samples; no filesystem writes or raw edits."""
    start, end = _dt(start_utc), _dt(end_utc)
    if start is None or end is None or end <= start:
        raise ValueError("Reboot detection requires an explicit aware saved window.")
    settings = DEFAULTS.copy()
    for name, value in (rules or {}).items():
        if name in settings:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"Invalid reboot detection rule: {name}")
            settings[name] = float(value)
    settings["reboot_followup_limit"] = int(settings["reboot_followup_limit"])
    if settings["reboot_followup_limit"] < 1 or settings["reboot_followup_limit"] > 20:
        raise ValueError("reboot_followup_limit must be between 1 and 20")
    tolerance = settings["reboot_boot_epoch_tolerance_seconds"]
    min_shift = max(tolerance, settings["reboot_min_boot_shift_seconds"])
    boundary = settings["reboot_boundary_tolerance_seconds"]
    gap_limit = settings["expected_interval_minutes"]*60*settings["reboot_gap_threshold_multiple"]
    report_start = max(start, end-timedelta(days=7))
    quality, events, latest_by_device, per_device = Counter(), [], {}, {}
    for device, samples in sorted(samples_by_device.items()):
        points = [_point(sample, index, settings) for index, sample in enumerate(samples)]
        points = [point for point in points if point["logged"] and start <= point["logged"] < end]
        quality["input_observations"] += len(points)
        for point in points:
            for flag in point["flags"]:
                quality[flag] += 1
        arrivals = sorted(points, key=lambda point: (point["logged"], point["order"]))
        prior_arrival, arrival_drops, weekly_arrival_drops = None, 0, 0
        delayed_stable = []
        for point in arrivals:
            if point["uptime"] is None:
                continue
            if prior_arrival and point["uptime"] < prior_arrival["uptime"]:
                arrival_drops += 1
                weekly_arrival_drops += point["logged"] >= report_start
                if point["device_time"] and prior_arrival["device_time"] and point["device_time"] < prior_arrival["device_time"] and point["boot"] and prior_arrival["boot"] and abs((point["boot"]-prior_arrival["boot"]).total_seconds()) <= tolerance:
                    delayed_stable.append((prior_arrival, point))
            prior_arrival = point
        quality["arrival_order_counter_drops_full_window"] += arrival_drops
        quality["arrival_order_counter_drops_report_week"] += weekly_arrival_drops
        valid = [point for point in points if point["device_time"] and point["uptime"] is not None and point["boot"] and "estimated_boot_before_unix_epoch" not in point["flags"] and "invalid_boot_epoch" not in point["flags"]]
        fingerprints, physical = {}, []
        for point in sorted(valid, key=lambda point: (point["device_time"], point["logged"], point["order"])):
            key = point["device_time"], point["uptime"], point["payload_fingerprint"]
            if key in fingerprints:
                fingerprints[key]["alias_source_refs"].append(point["source_ref"])
                quality["duplicate_physical_observations"] += 1
                continue
            fingerprints[key] = point
            physical.append(point)
        grouped = defaultdict(list)
        for point in physical:
            grouped[point["device_time"]].append(point)
        ambiguous_times = {stamp for stamp, group in grouped.items() if len({item["uptime"] for item in group}) > 1}
        for stamp in sorted(ambiguous_times):
            group = grouped[stamp]
            quality["conflicting_uptime_at_same_device_timestamp"] += 1
            candidate = _event(device, group[0], group[-1], assessment="not_supported", confidence="unresolved", reason="conflicting_uptime_at_same_device_timestamp", flags=["ambiguous_device_timestamp_order"], sequence=group[:4])
            candidate["explanation"] = "Different uptime values share the same device timestamp. Their order is ambiguous; this is not counted as a reboot."
            events.append(candidate)
        physical = [point for point in physical if point["device_time"] not in ambiguous_times]
        quality["unique_device_time_observations"] += len(physical)
        for previous, current in delayed_stable:
            quality["arrival_drop_excluded_stable_boot_epoch"] += 1
            candidate = _event(device, previous, current, assessment="not_supported", confidence="unresolved", reason="delayed_arrival_stable_boot_epoch", flags=["arrival_order_reversal"], sequence=[previous, current])
            candidate["explanation"] = "The apparent counter drop is a delayed earlier device reading. Device-time ordering and a stable estimated boot epoch do not support a new reboot."
            events.append(candidate)
        for index in range(1, len(physical)):
            previous, current = physical[index-1], physical[index]
            elapsed = (current["device_time"]-previous["device_time"]).total_seconds()
            shift = (current["boot"]-previous["boot"]).total_seconds()
            if abs(shift) <= min_shift:
                quality["boot_epoch_changes_within_noise_tolerance"] += 1
                if current["uptime"] < previous["uptime"]:
                    quality["device_order_counter_drops_within_noise_tolerance"] += 1
                continue
            flags = list(previous["flags"])+list(current["flags"])
            if previous["logged"] > current["logged"]:
                flags.append("arrival_order_reversal")
            if elapsed > gap_limit:
                flags.append("long_observation_gap_before_candidate")
            offset_change = current["offset"]-previous["offset"] if current["offset"] is not None and previous["offset"] is not None else None
            if offset_change is not None and abs(offset_change) > settings["reboot_clock_offset_change_seconds"]:
                flags.append("device_log_offset_changed")
            if shift < 0:
                quality["backward_boot_epoch_changes"] += 1
                if current["uptime"] >= previous["uptime"]:
                    continue
            plausible = shift > min_shift and previous["device_time"]-timedelta(seconds=boundary) <= current["boot"] <= current["device_time"]
            if not plausible:
                quality["counter_discontinuities_not_supporting_reboot"] += 1
                candidate = _event(device, previous, current, assessment="not_supported", confidence="unresolved", reason="estimated_boot_not_between_observations", flags=flags, sequence=[previous, current], boot=current["boot"])
                candidate["explanation"] = "The reported boot epoch changed, but it does not place a new boot between the device-time observations. A counter/clock correction is not counted as a reboot."
                events.append(candidate)
                continue
            followups, reviewed_followups, seen_followups, contradicted = [], [], set(), False
            for following_index in range(index+1, len(physical)):
                following = physical[following_index]
                followup_key = following["device_time"], following["uptime"]
                if following["device_time"] <= current["device_time"] or followup_key in seen_followups:
                    continue
                seen_followups.add(followup_key)
                reviewed_followups.append(following)
                preceding_time = reviewed_followups[-2]["device_time"] if len(reviewed_followups) > 1 else current["device_time"]
                if (following["device_time"]-preceding_time).total_seconds() > gap_limit:
                    flags.append("long_gap_before_corroborating_reading")
                follow_elapsed = (following["device_time"]-current["device_time"]).total_seconds()
                boot_residual = abs((following["boot"]-current["boot"]).total_seconds())
                prior_residual = abs((following["boot"]-previous["boot"]).total_seconds())
                growth_residual = abs((following["uptime"]-current["uptime"])-follow_elapsed)
                if boot_residual <= tolerance and prior_residual <= tolerance:
                    flags.append("followup_fits_both_boot_epoch_clusters")
                elif prior_residual <= tolerance:
                    contradicted = True
                    break
                elif boot_residual <= tolerance and following["uptime"] > current["uptime"] and growth_residual <= tolerance:
                    followups.append(following)
                    flags += following["flags"]
                    if following["offset"] is not None and current["offset"] is not None and abs(following["offset"]-current["offset"]) > settings["reboot_clock_offset_change_seconds"]:
                        flags.append("device_log_offset_changed")
                elif following["boot"] > current["boot"]+timedelta(seconds=min_shift):
                    # A further distinct boot may hide corroboration of this one.
                    if not followups:
                        flags.append("another_boot_epoch_shift_before_corroboration")
                    break
                else:
                    flags.append("followup_not_compatible_with_new_boot_epoch")
                if len(reviewed_followups) >= settings["reboot_followup_limit"]:
                    break
            if contradicted:
                quality["boot_epoch_shift_not_sustained"] += 1
                candidate = _event(device, previous, current, assessment="not_supported", confidence="unresolved", reason="boot_epoch_shift_not_sustained", flags=flags+["later_reading_returns_to_prior_boot_epoch"], sequence=[previous, current, *reviewed_followups], boot=current["boot"])
                candidate["explanation"] = "A later device-time reading returns to the earlier boot epoch. The isolated shift is not counted as a supported reboot."
            else:
                if not followups:
                    flags.append("no_corroborating_followup")
                elif len(followups) < 2:
                    flags.append("single_corroborating_followup")
                assessment = "likely" if len(followups) >= 2 and not flags else "possible"
                confidence = "high" if assessment == "likely" else "low" if any(flag in flags for flag in ("large_device_log_time_offset", "device_log_offset_changed", "arrival_order_reversal")) else "medium"
                candidate = _event(device, previous, current, assessment=assessment, confidence=confidence, reason="corroborated_boot_epoch_shift" if followups else "uncorroborated_boot_epoch_shift", flags=flags, sequence=[previous, current, *reviewed_followups], boot=current["boot"])
                candidate["explanation"] = "A later estimated boot epoch lies between device-time observations" + (", and a subsequent independent reading shows compatible uptime growth and a stable new boot epoch." if followups else "; no independent follow-up corroborates it yet.") + " This is conditional reboot/counter-reset evidence, not a confirmed OS boot."
                candidate["corroborating_readings"] = len(followups)
            candidate["device_log_offset_change_seconds"] = offset_change
            events.append(candidate)
        for previous, current in zip(arrivals, arrivals[1:]):
            if previous["device_time"] is not None and current["device_time"] is not None:
                continue
            if previous["uptime"] is None or current["uptime"] is None or current["uptime"] >= previous["uptime"]:
                continue
            quality["missing_timestamp_counter_drop_diagnostics"] += 1
            candidate = _event(device, previous, current, assessment="possible", confidence="low", reason="counter_drop_without_device_timestamp", flags=["missing_or_invalid_device_timestamp", "event_time_unknown"], sequence=[previous, current])
            candidate["explanation"] = "Uptime decreased, but device timestamps are unavailable. Arrival time is not promoted to a boot time; this low-confidence candidate is excluded from event-time weekly counts."
            events.append(candidate)
        if physical:
            latest = physical[-1]
            latest_by_device[device] = {**_evidence(latest), "basis": "latest valid device-time observation; not a first-sample reboot claim"}
        per_device[device] = {"arrival_order_counter_drops_full_window": arrival_drops, "arrival_order_counter_drops_report_week": weekly_arrival_drops}
    for event in events:
        boot = _dt(event["estimated_boot_at_utc"])
        event["period"] = "event_time_unknown" if boot is None else "outside_window" if not start <= boot < end else "report_week" if boot >= report_start else "baseline"
        event["accepted_reboot_candidate"] = event["assessment"] in {"likely", "possible"}
        event["event_time_basis"] = "device timestamp minus reported uptime seconds" if boot else "unknown; arrival time is not substituted"
        if boot and any(abs((boot-bound).total_seconds()) <= tolerance for bound in (start, report_start, end)):
            event["quality_flags"] = sorted(set(event["quality_flags"]+["estimated_event_time_near_reporting_boundary"]))
    events.sort(key=lambda event: (event["estimated_boot_at_utc"] or event["observed_at_utc"] or "", event["device_id"], event["event_id"]))
    counts = Counter()
    for event in events:
        counts["observed_"+event["assessment"]] += 1
        if event["assessment"] == "not_supported":
            counts["not_supported"] += 1
        device = per_device[event["device_id"]]
        if event["accepted_reboot_candidate"]:
            if event["period"] in {"report_week", "baseline"}:
                counts["full_window_events"] += 1
                counts[event["assessment"]] += 1
                device["full_window_events"] = device.get("full_window_events", 0)+1
            if event["period"] == "report_week":
                counts["report_week_events"] += 1
                counts["report_week_"+event["assessment"]] += 1
                device["report_week_events"] = device.get("report_week_events", 0)+1
                device["report_week_"+event["assessment"]] = device.get("report_week_"+event["assessment"], 0)+1
            if event["period"] == "event_time_unknown":
                counts["unknown_event_time_candidates"] += 1
    summary = {key: counts[key] for key in ("full_window_events", "report_week_events", "likely", "possible", "not_supported", "unknown_event_time_candidates", "report_week_likely", "report_week_possible", "observed_likely", "observed_possible")}
    summary["devices_with_events"] = sum(value.get("full_window_events", 0) > 0 for value in per_device.values())
    quality_result = {**dict(quality), "method_version": METHOD_VERSION, "rules": settings, "count_scope": "Accepted likely/possible candidates are counted by estimated device boot time inside the frozen window; unknown or outside-window event times are excluded from those KPIs.",
                      "invalid_or_missing_device_time_never_high_confidence": True, "raw_values_unchanged": True}
    limitations = [
        "All confidence labels are conditional on reported systemUpTime representing OS machine-running duration and device timestamps being trustworthy. No OS boot IDs or verified boot-event logs are available.",
        "First-observation boot estimates are startup diagnostics, not evidence of a reboot between observations.",
        "Sampling, unobserved gaps and retransmissions can hide additional restarts. Candidate count is not a complete count of physical OS boots.",
        "Clock corrections, cached uptime values and counter resets can resemble reboot epochs. Configurable tolerances and follow-up checks reduce ambiguity but do not prove a unique cause.",
        "Week and day counts use estimated device boot time, separately from server arrival time. Events near reporting boundaries have uncertain period assignment.",
    ]
    return {"available": True, "window": {"start_utc": _iso(start), "end_utc": _iso(end), "report_start_utc": _iso(report_start)}, "summary": summary,
            "quality": quality_result, "events": events, "latest_by_device": latest_by_device, "by_device": per_device, "limitations": limitations}


def analyze_reboots(customer_dir, samples_by_device, start_utc, end_utc, *, rules=None):
    """Create local ledgers; callers supply already-read normalized observations."""
    customer_dir = Path(customer_dir)
    configured = dict(rules or {})
    path = customer_dir / "metadata" / "analysis_rules.json"
    if path.exists():
        values = json.loads(path.read_text(encoding="utf-8-sig"))
        configured.update({key: value for key, value in values.items() if key in DEFAULTS})
    result = detect_reboot_candidates(samples_by_device, start_utc, end_utc, rules=configured)
    source = customer_dir / "export_manifest.json"
    if source.exists():
        source_bytes = source.read_bytes()
        manifest = json.loads(source_bytes.decode("utf-8-sig"))
        result["quality"]["source_binding"] = {"customer_identity": manifest.get("customer_identity"), "export_run_id": manifest.get("run_id"), "app_insights_app_id": manifest.get("app_insights_app_id"), "manifest_start_utc": manifest.get("start_utc"), "manifest_end_utc": manifest.get("end_utc"), "source_manifest_sha256": hashlib.sha256(source_bytes).hexdigest()}
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    fields = ["event_id", "device_id", "assessment", "confidence", "confidence_scope", "period", "estimated_boot_at_utc", "observed_at_utc", "device_timestamp_utc", "previous_device_timestamp_utc", "previous_uptime_seconds", "current_uptime_seconds", "observation_gap_minutes", "boot_epoch_shift_seconds", "uptime_decreased", "corroborating_readings", "quality_flags", "reason_code", "explanation", "source_ref", "previous_source_ref", "sequence_evidence"]
    with (publish / "reboot_events.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for event in result["events"]:
            row = {}
            for field in fields:
                value = event.get(field)
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False, allow_nan=False)
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    value = "'"+value
                row[field] = value
            writer.writerow(row)
    (publish / "reboot_quality.json").write_text(json.dumps({"summary": result["summary"], "quality": result["quality"], "limitations": result["limitations"], "window": result["window"]}, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return result
