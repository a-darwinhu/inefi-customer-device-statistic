"""Conservative, local-only device health analysis of a completed or partial export.

Logged timestamps define report membership. Device timestamps and uptime provide
estimates, never proof of physical uptime, root cause, or operator time saved.
"""
from __future__ import annotations

import csv
import html
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
DEFAULT_RULES = {
    "expected_interval_minutes": 5,
    "persistence_minutes": 15,
    "cpu_usage_threshold": None,
    "cpu_temperature_threshold": None,
}


def _dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            result = datetime.fromtimestamp(value, UTC)
        except (ValueError, OverflowError, OSError):
            return None
    elif isinstance(value, str) and value.strip():
        try:
            result = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    # Enrollment and source timestamps must carry an explicit timezone.
    return None if result.tzinfo is None else result.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _get(data: Any, *names: str, default: Any = None) -> Any:
    if not isinstance(data, dict):
        return default
    wanted = {_key(name) for name in names}
    for key, value in data.items():
        if _key(str(key)) in wanted and value is not None:
            return value
    return default


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, dict):
        value = _get(value, "amount", "value", "seconds", "temperature")
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _percentile(values: list[float], quantile: float = .95) -> float | None:
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * quantile
    lower, upper = math.floor(position), math.ceil(position)
    return round(values[lower] + (values[upper] - values[lower]) * (position - lower), 3)


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    def safe(value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: safe(row.get(field)) for field in fields})


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _catalog(data: Any, path: str, found: dict[str, set[str]]) -> None:
    kind = "null" if data is None else "boolean" if isinstance(data, bool) else "number" if isinstance(data, (int, float)) else "object" if isinstance(data, dict) else "array" if isinstance(data, list) else "string"
    found.setdefault(path or "$", set()).add(kind)
    if isinstance(data, dict):
        for key, value in data.items():
            _catalog(value, f"{path}.{key}" if path else str(key), found)
    elif isinstance(data, list):
        for value in data:
            _catalog(value, path + "[]", found)


def _peripherals(payload: dict[str, Any]) -> tuple[dict[str, dict[str, str]], bool, int]:
    raw = _get(payload, "peripheral", "peripherals")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    if not isinstance(raw, list):
        return {}, False, 0
    result, missing_ids = {}, 0
    for peripheral in raw:
        if not isinstance(peripheral, dict):
            missing_ids += 1
            continue
        identity = _get(peripheral, "nodeId", "peripheralId", "id", "serialNumber", "serial")
        if identity is None or not str(identity).strip():
            missing_ids += 1
            continue
        state = str(_get(peripheral, "status", "message", default="Unknown"))
        normalized = _key(state)
        online = _get(peripheral, "isOnline", "connected", "communication")
        if isinstance(online, str):
            online = True if _key(online) in {"true", "connected", "online"} else False if _key(online) in {"false", "disconnected", "offline"} else None
        if normalized in {"unknown", "", "null", "none", "na", "unsupported"}:
            category = "unknown"
        elif normalized in {"disconnected", "disconnect", "offline", "notconnected"}:
            category = "disconnected"
        elif normalized in {"norespond", "noresponse", "notresponding", "error", "bad", "failed", "failure", "fault", "warning", "paperjam", "paperout", "outofpaper"} or any(term in normalized for term in ("error", "fail", "norespond", "noresponse")):
            category = "error"
        elif online is False:
            category = "disconnected"
        elif normalized in {"good", "ok", "normal", "healthy", "connected", "online", "ready", "working"} or online is True:
            category = "healthy"
        else:
            category = "unknown"
        result[str(identity)] = {
            "category": category, "status": state,
            "type": str(_get(peripheral, "type", default="")),
            "model": str(_get(peripheral, "model", default="")),
        }
    return result, True, missing_ids


def _sample(row: dict[str, Any], payload: dict[str, Any], logged: datetime) -> dict[str, Any]:
    cpu = _get(payload, "cpu", default={})
    usage = _number(_get(cpu, "usageInPercent", "usage", "utilization"))
    if usage is None:
        usage = _number(_get(payload, "cpuUsage"))
    if usage is not None and not 0 <= usage <= 100:
        usage = None
    temperatures = []
    direct_temperature = _number(_get(cpu, "tempInCelc", "temperature", "temperatureInCelsius"))
    if direct_temperature is not None:
        temperatures.append(direct_temperature)
    cores = _get(cpu, "coreTempInCelc", "core", default=[])
    if isinstance(cores, list):
        for core in cores:
            value = _number(core)
            if value is not None:
                temperatures.append(value)
    invalid_temperatures = sum(value < -273.15 for value in temperatures)
    temperatures = [value for value in temperatures if value >= -273.15]
    peripherals, has_peripherals, missing_ids = _peripherals(payload)
    uptime_raw = _get(payload, "systemUpTime", "uptime")
    if uptime_raw is None:
        uptime_raw = _get(_get(payload, "deviceStatus", default={}), "systemUpTime", "uptime")
    uptime = _number(uptime_raw)
    invalid_uptime = "missing" if uptime_raw is None else "boolean" if isinstance(uptime_raw, bool) else "not_finite_or_numeric" if uptime is None else "negative" if uptime < 0 else None
    if uptime is not None and uptime < 0:
        uptime = None
    device_time = _dt(row.get("device_timestamp_utc")) or _dt(_get(payload, "msgTimestamp"))
    return {
        "time": logged, "device_time": device_time,
        "cpu_usage": usage, "cpu_temperature": max(temperatures) if temperatures else None,
        "invalid_cpu_temperature_values": invalid_temperatures,
        "peripherals": peripherals, "has_peripherals": has_peripherals,
        "missing_peripheral_ids": missing_ids, "uptime_seconds": uptime,
        "uptime_raw": uptime_raw if isinstance(uptime_raw, (str, int, bool)) or uptime_raw is None or isinstance(uptime_raw, float) and math.isfinite(uptime_raw) else str(uptime_raw)[:200],
        "uptime_invalid_reason": invalid_uptime,
        "source_ref": row.get("_source_ref"), "operation_id": row.get("operation_id", ""), "item_count": row.get("item_count", 1),
        "payload_fingerprint": hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
    }


def _daily_bucket() -> dict[str, Any]:
    return {"records": 0, "devices": set(), "connection_events": 0,
            "error": 0, "disconnected": 0, "unknown": 0,
            "cpu_usage": [], "cpu_temperature": [], "uptime_max_seconds": None,
            "peripheral_count_min": None, "peripheral_count_max": None,
            "possible_restart_candidates": 0}


def _add_daily_sample(bucket: dict[str, Any], sample: dict[str, Any], device_id: str) -> None:
    bucket["records"] += 1
    bucket["devices"].add(device_id)
    for metric in ("cpu_usage", "cpu_temperature"):
        if sample[metric] is not None:
            bucket[metric].append(sample[metric])
    if sample["uptime_seconds"] is not None:
        previous = bucket["uptime_max_seconds"]
        bucket["uptime_max_seconds"] = sample["uptime_seconds"] if previous is None else max(previous, sample["uptime_seconds"])
    if sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0:
        count = len(sample["peripherals"])
        for bound, operation in (("min", min), ("max", max)):
            key = "peripheral_count_" + bound
            bucket[key] = count if bucket[key] is None else operation(bucket[key], count)
    for peripheral in sample["peripherals"].values():
        category = peripheral["category"]
        if category in {"error", "disconnected", "unknown"}:
            bucket[category] += 1


def _dashboard_series(daily: dict[str, dict[str, Any]], device_daily: dict[str, dict[str, dict[str, Any]]], device_ids: list[str], start: datetime, end: datetime, verified_windows: list[tuple[datetime, datetime]]) -> dict[str, Any]:
    """Return calendar-bounded aggregates; unknown source coverage is never zero."""
    rollup, by_device = [], {device: [] for device in device_ids}
    current = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while current < end:
        following = current + timedelta(days=1)
        low, high = max(start, current), min(end, following)
        date = current.date().isoformat()
        known = _source_interval_covered(low, high, verified_windows)
        bucket = daily.get(date) or _daily_bucket()
        row = {"date_utc": date, "period_start_utc": _iso(low), "period_end_utc": _iso(high), "coverage_known": known,
               "dynamic_records": bucket["records"] if known else None,
               "reporting_devices": len(bucket["devices"]) if known else None,
               "connection_events": bucket["connection_events"] if known else None,
               "peripheral_error_samples": bucket["error"] if known else None,
               "peripheral_disconnected_samples": bucket["disconnected"] if known else None,
               "peripheral_unknown_samples": bucket["unknown"] if known else None,
               "cpu_usage_p95": _percentile(bucket["cpu_usage"]) if known else None,
               "cpu_temperature_p95": _percentile(bucket["cpu_temperature"]) if known else None,
               "possible_restart_candidates": bucket["possible_restart_candidates"] if known else None}
        rollup.append(row)
        for device in device_ids:
            sample_bucket = device_daily.get(device, {}).get(date) or _daily_bucket()
            by_device[device].append({"date_utc": date, "coverage_known": known,
                "records": sample_bucket["records"] if known else None,
                "cpu_usage_p95": _percentile(sample_bucket["cpu_usage"]) if known else None,
                "cpu_temperature_p95": _percentile(sample_bucket["cpu_temperature"]) if known else None,
                "uptime_max_seconds": sample_bucket["uptime_max_seconds"] if known else None,
                "peripheral_count_min": sample_bucket["peripheral_count_min"] if known else None,
                "peripheral_count_max": sample_bucket["peripheral_count_max"] if known else None})
        current = following
    return {"daily_rollup": rollup, "device_series": by_device,
            "series_basis": "UTC calendar dates clipped to the export window; retained valid exported rows before observation deduplication. Counts are observations, not health or incident counts.",
            "peripheral_state_basis": "Individual identified peripheral status readings; multiple peripherals in one dynamic record contribute separately.",
            "coverage_basis": "Zero counts are shown only for covered, checksum/count-verified leaf windows. Null means source coverage or the measurement is unavailable; retained-export completeness does not prove complete device transmission capture.",
            "temperature_basis": "Celsius readings below absolute zero (-273.15) are invalid and excluded; raw telemetry remains unchanged."}


def _source_interval_covered(low: datetime, high: datetime, verified_windows: list[tuple[datetime, datetime]]) -> bool:
    cursor = low
    for window_start, window_end in sorted(verified_windows):
        if window_end <= low or window_start >= high:
            continue
        window_start, window_end = max(low, window_start), min(high, window_end)
        if window_start != cursor:
            return False
        cursor = window_end
    return cursor == high


def _cpu_statistics(values: dict[str, list[float]]) -> dict[str, Any]:
    """Pool individual validated readings; never combine existing percentiles."""
    result = {}
    for metric in ("cpu_usage", "cpu_temperature"):
        observations = values[metric]
        result.update({metric+"_p95": _percentile(observations), metric+"_max": max(observations) if observations else None, metric+"_samples": len(observations)})
    return result


def _period_cpu_statistics(samples_by_device: dict[str, list[dict[str, Any]]], start: datetime, end: datetime, verified_windows: list[tuple[datetime, datetime]]) -> dict[str, Any]:
    def empty():
        return {"cpu_usage": [], "cpu_temperature": []}
    pooled, daily = empty(), defaultdict(empty)
    device_daily, devices = {}, {}
    for device_id, samples in samples_by_device.items():
        values, by_date = empty(), defaultdict(empty)
        for sample in samples:
            if not start <= sample["time"] < end:
                continue
            date = sample["time"].date().isoformat()
            for metric in ("cpu_usage", "cpu_temperature"):
                value = sample[metric]
                if value is not None:
                    values[metric].append(value)
                    pooled[metric].append(value)
                    daily[date][metric].append(value)
                    by_date[date][metric].append(value)
        devices[device_id], device_daily[device_id] = _cpu_statistics(values), by_date
    summary = _cpu_statistics(pooled)
    for metric in ("cpu_usage", "cpu_temperature"):
        summary["devices_with_"+metric] = sum(row[metric+"_samples"] > 0 for row in devices.values())
    rollup, series = [], {device_id: [] for device_id in devices}
    current = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while current < end:
        following = current+timedelta(days=1)
        low, high = max(start, current), min(end, following)
        date = current.date().isoformat()
        known = _source_interval_covered(low, high, verified_windows)
        bounds = {"date_utc": date, "period_start_utc": _iso(low), "period_end_utc": _iso(high), "coverage_known": known}
        statistics = _cpu_statistics(daily.get(date, empty()))
        rollup.append({**bounds, **{key: value if known else None for key, value in statistics.items()}})
        for device_id in devices:
            statistics = _cpu_statistics(device_daily[device_id].get(date, empty()))
            series[device_id].append({**bounds, **{key: value if known else None for key, value in statistics.items()}})
        current = following
    return {"devices": devices, "summary": summary, "cpu_statistics_available": True, "cpu_daily_rollup": rollup, "cpu_device_series": series}


def _episodes(observations: list[tuple[datetime, str | None, dict[str, Any]]], gap: timedelta, report_start: datetime, report_end: datetime) -> list[dict[str, Any]]:
    """Consecutive equal non-null observations form one bounded observed episode."""
    episodes: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None
    for stamp, state, details in observations:
        if active and (state != active["state"] or stamp - active["last"] > gap):
            active["recovery_observed"] = state is None and details.get("recovery_eligible", False) and stamp - active["last"] <= gap
            episodes.append(active)
            active = None
        if state is not None:
            if active is None:
                active = {"start": stamp, "last": stamp, "state": state, "samples": 0, "details": details, "recovery_observed": False}
            active["last"] = stamp
            active["samples"] += 1
    if active:
        episodes.append(active)
    result = []
    for episode in episodes:
        if episode["last"] < report_start or episode["start"] >= report_end:
            continue
        start, last = max(episode["start"], report_start), min(episode["last"], report_end)
        result.append({
            "first_observed_utc": _iso(start), "last_observed_utc": _iso(last),
            "observed_span_minutes": round(max(0, (last - start).total_seconds() / 60), 3),
            "category": episode["state"], "sample_count": episode["samples"],
            "recovery_observed": episode["recovery_observed"],
            "left_censored": episode["start"] < report_start,
            **episode["details"],
        })
    return result


def _business_minutes(start: datetime, end: datetime, group: str, hours: list[dict[str, str]], warnings: set[str]) -> float | None:
    rules = [row for row in hours if row.get("group_name", "") == group]
    if not rules:
        return None
    intervals = []
    try:
        for rule in rules:
            weekday = int(rule["weekday"])
            if not 0 <= weekday <= 6:
                raise ValueError("weekday must be 0 through 6")
            opened_time, closed_time = time.fromisoformat(rule["open"]), time.fromisoformat(rule["close"])
            if opened_time == closed_time or opened_time.tzinfo is not None or closed_time.tzinfo is not None:
                raise ValueError("Opening and closing times must be distinct local wall times")
            zone = UTC if rule["timezone"] in {"UTC", "Etc/UTC"} else ZoneInfo(rule["timezone"])
            first = start.astimezone(zone).date() - timedelta(days=1)
            last = end.astimezone(zone).date()
            day = first
            while day <= last:
                if day.weekday() == weekday:
                    opened = datetime.combine(day, opened_time, zone)
                    closed = datetime.combine(day, closed_time, zone)
                    if closed <= opened:
                        closed += timedelta(days=1)
                    low, high = max(start, opened.astimezone(UTC)), min(end, closed.astimezone(UTC))
                    if high > low:
                        intervals.append((low, high))
                day += timedelta(days=1)
    except (ValueError, KeyError, ZoneInfoNotFoundError):
        warnings.add("Some business-hours metadata or timezone data is invalid/unavailable; affected overlap measures are unavailable.")
        return None
    merged: list[list[datetime]] = []
    for low, high in sorted(intervals):
        if merged and low <= merged[-1][1]:
            merged[-1][1] = max(high, merged[-1][1])
        else:
            merged.append([low, high])
    return round(sum((high-low).total_seconds() for low, high in merged)/60, 3)


def _connection_intervals(events: list[dict[str, Any]], report_start: datetime, report_end: datetime, group: str, hours: list[dict[str, str]], warnings: set[str]) -> tuple[list[dict[str, Any]], float, float]:
    events = sorted(events, key=lambda event: (event["time"], event["logged"]))
    state, opened, seeded = None, report_start, False
    output, unknown_minutes, known_minutes = [], 0., 0.
    for event in events:
        stamp, connected = event["time"], event["connected"]
        if stamp < report_start:
            state, seeded = connected, True
            continue
        if stamp >= report_end:
            break
        if state is None:
            unknown_minutes += (stamp - opened).total_seconds()/60
            opened, state, seeded = stamp, connected, False
            continue
        if connected == state:
            continue
        known_minutes += (stamp - opened).total_seconds()/60
        if state is False:
            output.append({"start_utc": _iso(opened), "end_utc": _iso(stamp), "estimated_offline_minutes": round((stamp-opened).total_seconds()/60, 3), "business_hours_offline_minutes": _business_minutes(opened, stamp, group, hours, warnings), "left_censored": seeded, "right_censored": False, "timestamp_basis": "logged/processing-time connection state events; not exact physical transition time"})
        opened, state, seeded = stamp, connected, False
    if state is None:
        unknown_minutes += (report_end - opened).total_seconds()/60
    else:
        known_minutes += (report_end - opened).total_seconds()/60
        if state is False:
            output.append({"start_utc": _iso(opened), "end_utc": _iso(report_end), "estimated_offline_minutes": round((report_end-opened).total_seconds()/60, 3), "business_hours_offline_minutes": _business_minutes(opened, report_end, group, hours, warnings), "left_censored": seeded, "right_censored": True, "timestamp_basis": "logged/processing-time connection state events; not exact physical transition time"})
    return output, round(unknown_minutes, 3), round(known_minutes, 3)


def _period_connectivity_runtime(samples_by_device: dict[str, list[dict[str, Any]]], connections: dict[str, list[dict[str, Any]]], metadata: dict[str, dict[str, Any]], start: datetime, end: datetime, hours: list[dict[str, str]], gap_limit: timedelta) -> dict[str, Any]:
    """Recompute explicit state spans and observed runtime for one exact range."""
    devices, incidents, warnings = {}, [], set()
    for device_id, all_samples in samples_by_device.items():
        meta = metadata.get(device_id, {})
        group, enrolled = meta.get("group_name", ""), _dt(meta.get("enrolled_at_utc"))
        observation_start = min(end, max(start, enrolled)) if enrolled else start
        samples = sorted((sample for sample in all_samples if start <= sample["time"] < end), key=lambda sample: sample["time"])
        events = connections.get(device_id, [])
        if observation_start < end:
            intervals, unknown, known = _connection_intervals(events, observation_start, end, group, hours, warnings)
            intervals = [interval for interval in intervals if _dt(interval["end_utc"]) > _dt(interval["start_utc"])]
        else:
            intervals, unknown, known = [], 0., 0.
        for interval in intervals:
            low, high = _dt(interval["start_utc"]), _dt(interval["end_utc"])
            conflicts = sum(low <= sample["time"] < high for sample in samples)
            interval.update(device_id=device_id, group_name=group, label=meta.get("label", ""), dynamic_samples_during_interval=conflicts, conflicting_dynamic_telemetry=conflicts > 0,
                            timestamp_basis="reported event_timestamp_utc when valid, otherwise logged_at_utc; processing/log-time state evidence, not exact physical transitions")
        incidents.extend(intervals)
        state_available = any(event["time"] < end for event in events)
        business_window = _business_minutes(observation_start, end, group, hours, warnings)
        offline = round(sum(interval["estimated_offline_minutes"] for interval in intervals), 3) if state_available else None
        business = round(sum(interval["business_hours_offline_minutes"] for interval in intervals), 3) if intervals and all(interval["business_hours_offline_minutes"] is not None for interval in intervals) else 0. if state_available and business_window is not None and not intervals else None
        gaps, cursor = [], observation_start
        for sample in samples:
            if sample["time"] < observation_start:
                continue
            if sample["time"]-cursor > gap_limit:
                gaps.append((cursor, sample["time"]))
            cursor = sample["time"]
        if end-cursor > gap_limit:
            gaps.append((cursor, end))
        runtime = [sample for sample in samples if sample["uptime_seconds"] is not None]
        latest = runtime[-1] if runtime else None
        boot = None
        if latest and latest["device_time"] is not None:
            try:
                boot = latest["device_time"]-timedelta(seconds=latest["uptime_seconds"])
            except (ValueError, OverflowError):
                warnings.add("Some runtime readings cannot be represented as estimated boot timestamps; no arrival-time fallback is used.")
        conflicts = sum(interval["conflicting_dynamic_telemetry"] for interval in intervals)
        devices[device_id] = {
            "observation_start_utc": _iso(observation_start),
            "connection_records_used": sum(start <= event["time"] < end for event in events),
            "connection_offline_episodes": len(intervals),
            "connection_intervals_with_conflicting_telemetry": conflicts, "conflicting_connection_intervals": conflicts,
            "estimated_offline_minutes": offline, "business_hours_offline_minutes": business,
            "unknown_connection_minutes": unknown, "known_connection_minutes": known,
            "observation_device_minutes": round((end-observation_start).total_seconds()/60, 3),
            "unobserved_gap_count": len(gaps), "unobserved_gap_minutes": round(sum((high-low).total_seconds()/60 for low, high in gaps), 3),
            "latest_uptime_seconds": latest["uptime_seconds"] if latest else None,
            "max_uptime_seconds": max(sample["uptime_seconds"] for sample in runtime) if runtime else None,
            "estimated_boot_at_utc": _iso(boot), "runtime_samples": len(runtime),
            "runtime_observed_at_utc": _iso(latest["time"]) if latest else None,
            "runtime_device_timestamp_utc": _iso(latest["device_time"]) if latest else None,
        }
    additive = ("connection_records_used", "connection_offline_episodes", "connection_intervals_with_conflicting_telemetry", "conflicting_connection_intervals", "unknown_connection_minutes", "known_connection_minutes", "observation_device_minutes", "unobserved_gap_count", "unobserved_gap_minutes", "runtime_samples")
    summary = {field: round(sum(row[field] for row in devices.values()), 3) if field.endswith("minutes") else sum(row[field] for row in devices.values()) for field in additive}
    for field in ("estimated_offline_minutes", "business_hours_offline_minutes"):
        summary[field] = round(sum(row[field] for row in devices.values()), 3) if devices and all(row[field] is not None for row in devices.values()) else None
    summary["devices_with_runtime"] = sum(row["runtime_samples"] > 0 for row in devices.values())
    summary["devices_with_connection_evidence"] = sum(row["estimated_offline_minutes"] is not None for row in devices.values())
    maxima = [row["max_uptime_seconds"] for row in devices.values() if row["max_uptime_seconds"] is not None]
    summary["max_uptime_seconds"] = max(maxima) if maxima else None
    return {"devices": devices, "summary": summary, "connectivity_runtime_available": True, "connection_incidents": incidents, "connectivity_runtime_warnings": sorted(warnings)}


def _weekly_count_reference(samples_by_device: dict[str, list[dict[str, Any]]], start: datetime, end: datetime) -> dict[str, Any]:
    devices = {}
    for device_id, samples in samples_by_device.items():
        valid = [sample for sample in samples if start <= sample["time"] < end and sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0]
        counts = Counter(len(sample["peripherals"]) for sample in valid)
        if counts:
            baseline = min(counts, key=lambda value: (-counts[value], value))
            devices[device_id] = {"baseline_count": baseline, "valid_samples": sum(counts.values()), "mode_share": round(counts[baseline]/sum(counts.values()), 4), "first_observed_at_utc": _iso(valid[0]["time"]), "last_observed_at_utc": _iso(valid[-1]["time"])}
    return {"start_utc": _iso(start), "end_utc": _iso(end), "status": "available" if devices else "unavailable", "source": "retained earlier telemetry in the current export", "method": "retained_preperiod_mode", "provenance": {"observation_basis": "same unique observations used by report_samples; smaller count wins mode ties"}, "warnings": [], "devices": devices}


def _load_count_reference(customer_dir: Path, identity: str, start: datetime, end: datetime, manifest: dict[str, Any], device_ids: list[str]) -> dict[str, Any]:
    """Load a source-bound pre-window reference; selected data is never its baseline."""
    result = {"start_utc": None, "end_utc": _iso(start), "status": "unavailable", "source": "metadata/peripheral_count_reference.json", "method": "retained_preperiod_mode", "provenance": {}, "warnings": [], "devices": {}}
    path = customer_dir / "metadata" / "peripheral_count_reference.json"
    if not path.exists():
        result["warnings"].append("Independent pre-window peripheral-count reference is unavailable; full-window reductions cannot be evaluated.")
        return result
    try:
        source_bytes = path.read_bytes()
        data = json.loads(source_bytes.decode("utf-8-sig"))
        if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data.get("schema_version") != 1 or data.get("status") != "complete" or data.get("method") != result["method"]:
            raise ValueError("Peripheral-count reference schema, status or method is invalid.")
        reference_start, reference_end = _dt(data.get("reference_start_utc")), _dt(data.get("reference_end_utc"))
        if data.get("customer_identity") != identity or _dt(data.get("analysis_start_utc")) != start or _dt(data.get("analysis_end_utc")) != end:
            raise ValueError("Peripheral-count reference belongs to another customer or frozen analysis window.")
        expected_reference_start = start-max(timedelta(days=7), max(start, end-timedelta(days=7))-start)
        if reference_start != expected_reference_start or reference_end != start:
            raise ValueError("Peripheral-count reference must use the configured pre-window lookback and end exactly at the full analysis start.")
        app_id = data.get("app_insights_app_id")
        if not isinstance(app_id, str) or not app_id or manifest.get("app_insights_app_id") and app_id != manifest["app_insights_app_id"]:
            raise ValueError("Peripheral-count reference Application Insights resource does not match.")
        if manifest.get("run_id") and data.get("parent_run_id") != manifest["run_id"]:
            raise ValueError("Peripheral-count reference parent export run does not match.")
        resource = data.get("source_resource")
        if not isinstance(resource, str) or re.fullmatch(r"[A-Za-z0-9_.-]+", resource) is None:
            raise ValueError("Peripheral-count reference source resource is missing or invalid.")
        from .queries import build_query
        query_hash = hashlib.sha256(build_query(identity, reference_start, reference_end).encode("utf-8")).hexdigest()
        if data.get("query_sha256") != query_hash:
            raise ValueError("Peripheral-count reference logical query hash does not match.")
        rows = data.get("devices")
        if not isinstance(rows, list) or data.get("results_sha256") != hashlib.sha256(json.dumps(rows, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest():
            raise ValueError("Peripheral-count reference aggregate results checksum does not match.")
        relative = data.get("source_manifest")
        if not isinstance(relative, str) or not relative:
            raise ValueError("Peripheral-count reference source manifest is missing.")
        source_path = (customer_dir / relative).resolve()
        if not source_path.is_relative_to((customer_dir / "reference").resolve()) or source_path.name != "export_manifest.json":
            raise ValueError("Peripheral-count reference source manifest path escapes its permitted directory.")
        manifest_bytes = source_path.read_bytes()
        if hashlib.sha256(manifest_bytes).hexdigest() != data.get("source_manifest_sha256"):
            raise ValueError("Peripheral-count reference source manifest checksum does not match.")
        source_manifest = json.loads(manifest_bytes.decode("utf-8-sig"))
        if not isinstance(source_manifest, dict) or source_manifest.get("status") not in {"complete", "completed"} or source_manifest.get("customer_identity") != identity or source_manifest.get("app_insights_app_id") != app_id or _dt(source_manifest.get("start_utc")) != reference_start or _dt(source_manifest.get("end_utc")) != reference_end:
            raise ValueError("Peripheral-count reference source manifest is incomplete or bound to another source/window.")
        known, seen, rejected = set(device_ids), set(), 0
        for row in rows:
            if not isinstance(row, dict):
                rejected += 1
                continue
            device_id, count, samples, share = row.get("device_id"), row.get("baseline_count"), row.get("valid_samples"), _number(row.get("mode_share"))
            if isinstance(device_id, str) and device_id in seen:
                raise ValueError("Peripheral-count reference has duplicate device aggregates; the baseline is ambiguous.")
            if not isinstance(device_id, str) or not device_id or type(count) is not int or count < 0 or type(samples) is not int or samples <= 0 or isinstance(row.get("mode_share"), bool) or not isinstance(row.get("mode_share"), (int, float)) or share is None or not 0 <= share <= 1:
                rejected += 1
                continue
            first, last = _dt(row.get("first_observed_at_utc")), _dt(row.get("last_observed_at_utc"))
            if any(field in row and (stamp is None or not reference_start <= stamp < reference_end) for field, stamp in (("first_observed_at_utc", first), ("last_observed_at_utc", last))) or first is not None and last is not None and first > last:
                rejected += 1
                continue
            seen.add(device_id)
            if device_id in known:
                result["devices"][device_id] = {"baseline_count": count, "valid_samples": samples, "mode_share": share, "first_observed_at_utc": _iso(first) if first else None, "last_observed_at_utc": _iso(last) if last else None}
        result.update(start_utc=_iso(reference_start), end_utc=_iso(reference_end), status="partial" if rejected else "available", provenance={"customer_identity": identity, "parent_run_id": data.get("parent_run_id"), "app_insights_app_id": app_id, "source_resource": resource, "source_manifest": relative, "source_manifest_sha256": data["source_manifest_sha256"], "query_sha256": query_hash, "results_sha256": data["results_sha256"], "metadata_sha256": hashlib.sha256(source_bytes).hexdigest()})
        if rejected:
            result["warnings"].append(f"{rejected} malformed or duplicate reference rows were rejected; coverage is partial.")
    except (ValueError, TypeError, OSError) as error:
        result.update(status="invalid", devices={})
        result["warnings"].append(str(error))
    return result


def _period_count_actions(period: str, samples_by_device: dict[str, list[dict[str, Any]]], selected: dict[str, Any], reference: dict[str, Any], metadata: dict[str, dict[str, Any]], rules: dict[str, Any], gap_limit: timedelta) -> dict[str, Any]:
    start, end = _dt(selected["start_utc"]), _dt(selected["end_utc"])
    incident_source = selected["peripheral_incidents"]
    actions, reductions, devices = [], [], {}
    for device_id, all_samples in samples_by_device.items():
        samples = [sample for sample in all_samples if start <= sample["time"] < end]
        meta = metadata.get(device_id, {})
        group = meta.get("group_name", "")
        baseline = reference.get("devices", {}).get(device_id)
        baseline_count = baseline["baseline_count"] if baseline else None
        ref = {"available": baseline is not None, "status": "available" if baseline else "no_valid_reference_samples" if reference["status"] in {"available", "partial"} else reference["status"],
               "start_utc": reference["start_utc"], "end_utc": reference["end_utc"], "source": reference["source"], "method": reference["method"],
               "sample_count": baseline["valid_samples"] if baseline else 0, "mode_share": baseline["mode_share"] if baseline else None, "first_observed_at_utc": baseline.get("first_observed_at_utc") if baseline else None, "last_observed_at_utc": baseline.get("last_observed_at_utc") if baseline else None, "provenance": reference["provenance"]}
        shortage = []
        if baseline is not None:
            observations = []
            for sample in all_samples if period == "report_week" else samples:
                reliable = sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0
                short = reliable and len(sample["peripherals"]) < baseline_count
                observations.append((sample["time"], "candidate_shortage" if short else None, {"observed_count": len(sample["peripherals"]), "baseline_count": baseline_count, "recovery_eligible": reliable and not short}))
            shortage = [episode for episode in _episodes(observations, gap_limit, start, end) if episode["observed_span_minutes"] >= rules["persistence_minutes"]]
            for episode in shortage:
                episode.update(period=period, scope=selected["label"], device_id=device_id, group_name=group, label=meta.get("label", ""), reference_start_utc=ref["start_utc"], reference_end_utc=ref["end_utc"], reference_source=ref["source"], reference_sample_count=ref["sample_count"], reference_mode_share=ref["mode_share"])
        reductions.extend(shortage)
        stress = []
        for metric, threshold in (("cpu_usage", rules["cpu_usage_threshold"]), ("cpu_temperature", rules["cpu_temperature_threshold"])):
            if threshold is not None:
                observations = [(sample["time"], metric if sample[metric] is not None and sample[metric] >= threshold else None, {"metric": metric, "threshold": threshold, "recovery_eligible": sample[metric] is not None and sample[metric] < threshold}) for sample in samples]
                stress.extend(episode for episode in _episodes(observations, gap_limit, start, end) if episode["observed_span_minutes"] >= rules["persistence_minutes"])
        valid_peripheral_samples = [sample for sample in samples if sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0]
        latest = valid_peripheral_samples[-1] if valid_peripheral_samples else None
        devices[device_id] = {
            "shortage_candidate_episodes": len(shortage) if baseline is not None else None, "shortage_candidates": shortage,
            "peripheral_baseline_count": baseline_count, "peripheral_baseline_sample_count": ref["sample_count"], "peripheral_baseline_mode_share": ref["mode_share"], "count_reduction_reference": ref,
            "count_reduction_reference_start_utc": ref["start_utc"], "count_reduction_reference_end_utc": ref["end_utc"], "count_reduction_reference_source": ref["source"], "count_reduction_reference_status": ref["status"],
            "cpu_threshold_candidate_episodes": len(stress),
            "latest_peripheral_count": len(latest["peripherals"]) if latest else None, "latest_peripheral_observed_utc": _iso(latest["time"]) if latest else None,
            "latest_peripheral_ids": sorted(latest["peripherals"]) if latest else [],
            "latest_peripheral_observation_status": "no_valid_observation" if latest is None else "latest_record_valid" if latest is samples[-1] else "latest_record_unavailable",
            "latest_peripheral_in_selected_period": latest is not None,
        }
        connection = selected["devices"][device_id]
        if connection["connection_offline_episodes"]:
            conflicts, count = connection["conflicting_connection_intervals"], connection["connection_offline_episodes"]
            if conflicts:
                actions.append({"device_id": device_id, "group_name": group, "issue": "Connection-state evidence needs review", "evidence": f"{conflicts}/{count} recorded disconnected-state intervals conflict with logged Dynamic Data; physical outage is not confirmed", "suggested_action": "Validate event delivery, processing timestamps, late telemetry and planned shutdowns before dispatch.", "priority_score": 5})
            else:
                actions.append({"device_id": device_id, "group_name": group, "issue": "Recorded disconnected state", "evidence": f"{count} recorded disconnected-state interval(s); processing/log-time estimate, not confirmed physical outage duration", "suggested_action": "Validate event timing and planned shutdowns, then check local power and network before dispatch.", "priority_score": 30+count})
        faults = [episode for episode in incident_source if episode["device_id"] == device_id and episode["category"] in {"error", "disconnected"}]
        if faults:
            affected = {}
            for fault in faults:
                identity = fault["peripheral_id"]
                attributes = " / ".join(value for value in (fault.get("peripheral_type"), fault.get("peripheral_model")) if value)
                affected[identity] = identity+(f" ({attributes})" if attributes else "")
            identities = sorted(affected)
            evidence = "; ".join(affected[identity] for identity in identities[:3])
            if len(identities) > 3:
                evidence += f"; +{len(identities)-3} more peripheral(s)"
            actions.append({"device_id": device_id, "group_name": group, "issue": "Peripheral fault/disconnection", "evidence": f"{len(faults)} observed episode(s). Affected: {evidence}", "suggested_action": "Inspect listed peripheral(s), cables and power; validate recovery after any supported reset.", "priority_score": 20+len(faults)})
        if shortage:
            actions.append({"device_id": device_id, "group_name": group, "issue": "Candidate peripheral count reduction", "evidence": f"{len(shortage)} sustained observed episode(s); prior observed baseline {baseline_count} from {ref['sample_count']} valid reference samples", "suggested_action": "Confirm which peripherals are expected and whether removal was intentional.", "priority_score": 10+len(shortage)})
        if stress:
            actions.append({"device_id": device_id, "group_name": group, "issue": "Configured CPU threshold exceeded", "evidence": f"{len(stress)} sustained observed episode(s)", "suggested_action": "Review workload and cooling; validate model-specific thresholds.", "priority_score": 10+len(stress)})
        enrolled = _dt(meta.get("enrolled_at_utc"))
        if enrolled is not None and start <= enrolled < end and not samples:
            actions.append({"device_id": device_id, "group_name": group, "issue": "New enrollment without observed dynamic data", "evidence": "Enrollment metadata present; no matching selected-period telemetry", "suggested_action": "Verify enrollment, Agent operation and telemetry collection.", "priority_score": 20})
    actions.sort(key=lambda action: (-action["priority_score"], action["device_id"], action["issue"]))
    for action in actions:
        action.update(period=period, scope=selected["label"], start_utc=selected["start_utc"], end_utc=selected["end_utc"])
    covered = sum(row["count_reduction_reference"]["available"] for row in devices.values())
    known = sum(row["shortage_candidate_episodes"] or 0 for row in devices.values())
    summary = {"shortage_candidate_episodes": known if covered == len(devices) and devices else None, "known_shortage_candidate_episodes": known, "devices_with_count_reference": covered, "devices_without_count_reference": len(devices)-covered, "count_reference_coverage": round(covered/len(devices), 4) if devices else None, "action_candidates": len(actions), "cpu_threshold_candidate_episodes": sum(row["cpu_threshold_candidate_episodes"] for row in devices.values())}
    return {"devices": devices, "summary": summary, "count_reduction_actions_available": True, "count_reduction_reference": {key: value for key, value in reference.items() if key != "devices"}, "action_candidates": actions, "shortage_candidates": reductions}


def analyze_customer(customer_dir: Path, customer_identity: str, customer_name: str, start_utc: datetime | None = None, end_utc: datetime | None = None) -> dict[str, Any]:
    """Create reviewable local report artifacts. Never call external services."""
    customer_dir = Path(customer_dir).resolve()
    manifest = json.loads((customer_dir / "export_manifest.json").read_text(encoding="utf-8-sig"))
    if manifest.get("customer_identity") not in (None, "", customer_identity):
        raise ValueError("Manifest customer identity does not match the requested customer.")
    raw_slices = manifest.get("slices", [])
    slices = list(raw_slices.values()) if isinstance(raw_slices, dict) else raw_slices
    if not isinstance(slices, list):
        raise ValueError("Manifest slices must be a mapping or list.")
    rules = DEFAULT_RULES.copy()
    rules_path = customer_dir / "metadata" / "analysis_rules.json"
    if rules_path.exists():
        supplied_rules = json.loads(rules_path.read_text(encoding="utf-8-sig"))
        if not isinstance(supplied_rules, dict):
            raise ValueError("analysis_rules.json must contain an object.")
        rules.update({key: supplied_rules[key] for key in DEFAULT_RULES if key in supplied_rules})
    for name in ("expected_interval_minutes", "persistence_minutes"):
        value = _number(rules[name])
        if value is None or value <= 0:
            raise ValueError(f"{name} must be a positive number.")
        rules[name] = value
    for name in ("cpu_usage_threshold", "cpu_temperature_threshold"):
        if rules[name] is not None:
            value = _number(rules[name])
            if value is None or (name == "cpu_usage_threshold" and not 0 <= value <= 100):
                raise ValueError(f"Invalid {name}.")
            rules[name] = value
    metadata = {row["device_id"]: row for row in _read_csv(customer_dir / "metadata" / "devices.csv") if row.get("device_id")}
    hours = _read_csv(customer_dir / "metadata" / "business_hours.csv")
    quality: Counter[str] = Counter()
    warnings: set[str] = set()
    devices: dict[str, list[dict[str, Any]]] = defaultdict(list)
    connections: dict[str, list[dict[str, Any]]] = defaultdict(list)
    field_counts: Counter[str] = Counter()
    field_types: dict[str, set[str]] = defaultdict(set)
    stamps: list[datetime] = []
    daily: dict[str, dict[str, Any]] = defaultdict(_daily_bucket)
    device_daily: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: defaultdict(_daily_bucket))
    verified_windows: list[tuple[datetime, datetime]] = []
    manifest_start = _dt(manifest.get("start_utc"))
    manifest_end = _dt(manifest.get("end_utc"))
    selected_start, selected_end = _dt(start_utc) or manifest_start, _dt(end_utc) or manifest_end
    incomplete = [item for item in slices if item.get("status") not in {"complete", "split"}]
    complete_slices = [item for item in slices if item.get("status") == "complete"]
    complete_windows = []
    for item in complete_slices:
        low, high = _dt(item.get("start_utc")), _dt(item.get("end_utc"))
        if low is not None and high is not None and low < high:
            complete_windows.append((low, high))
        else:
            quality["slices_missing_valid_window"] += 1
    if manifest_start and manifest_end and not quality["slices_missing_valid_window"]:
        cursor = manifest_start
        for low, high in sorted(complete_windows):
            if low > cursor:
                quality["export_window_gaps"] += 1
            elif low < cursor:
                quality["export_window_overlaps"] += 1
            if low < manifest_start or high > manifest_end:
                quality["export_windows_outside_manifest"] += 1
            cursor = max(cursor, high)
        if cursor < manifest_end:
            quality["export_window_gaps"] += 1
    else:
        warnings.add("Completed leaf-window coverage cannot be fully verified from this manifest.")
    quality["unparsed_source_records"] = int(_number(manifest.get("unparsed_count")) or sum(_number(item.get("unparsed_count")) or 0 for item in complete_slices))
    if not hours:
        warnings.add("Business-hours metadata is missing; business-hours downtime is unavailable.")

    def read_rows(relative: str, kind: str, expected_hash: str | None = None, expected_count: int | None = None):
        path = (customer_dir / relative).resolve()
        if not path.is_relative_to(customer_dir):
            raise ValueError("Manifest file path escapes the customer directory.")
        if not path.is_file():
            quality["missing_export_files"] += 1
            return
        if expected_hash:
            digest = hashlib.sha256()
            with path.open("rb") as binary:
                for chunk in iter(lambda: binary.read(1024*1024), b""):
                    digest.update(chunk)
            if digest.hexdigest().casefold() != str(expected_hash).casefold():
                quality["export_checksum_mismatches"] += 1
                warnings.add("One or more export file checksums do not match the manifest; integrity is unverified.")
                return
        else:
            quality["export_files_without_checksum"] += 1
        physical_rows = 0
        with path.open(encoding="utf-8-sig") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                physical_rows += 1
                quality[f"{kind}_rows_read"] += 1
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError()
                except ValueError:
                    quality["malformed_json_rows"] += 1
                    continue
                if row.get("customer_identity") != customer_identity:
                    raise ValueError("An export row has missing or foreign customer identity; analysis stopped.")
                stamp = _dt(row.get("logged_at_utc"))
                if stamp is None or not row.get("device_id"):
                    quality["rows_missing_device_or_timestamp"] += 1
                    continue
                if selected_start and stamp < selected_start or selected_end and stamp >= selected_end:
                    quality["rows_outside_window"] += 1
                    continue
                if (_number(row.get("item_count")) or 1) > 1:
                    quality["sampling_weighted_rows"] += 1
                stamps.append(stamp)
                row["_source_ref"] = {"path": relative, "line_number": line_number, "event_id": 11005 if kind == "dynamic" else 2100, "operation_id": row.get("operation_id", "")}
                yield row, stamp
        if expected_count is not None and physical_rows != expected_count:
            quality["export_row_count_mismatches"] += 1
            warnings.add("One or more export row counts do not match the manifest.")

    for item in slices:
        if item.get("status") != "complete":
            continue
        integrity_keys = ("missing_export_files", "export_checksum_mismatches", "export_row_count_mismatches", "malformed_json_rows", "rows_missing_device_or_timestamp", "unparsed_dynamic_payloads", "non_dynamic_rows", "invalid_connection_rows", "export_files_without_checksum")
        integrity_before = tuple(quality[key] for key in integrity_keys)
        if item.get("path"):
            for row, stamp in read_rows(item["path"], "dynamic", item.get("sha256"), item.get("row_count")):
                if _number(row.get("data_type")) != 1:
                    quality["non_dynamic_rows"] += 1
                    continue
                payload = row.get("dynamic_data")
                if isinstance(payload, str):
                    try:
                        payload = json.loads(payload)
                    except ValueError:
                        payload = None
                if not isinstance(payload, dict):
                    quality["unparsed_dynamic_payloads"] += 1
                    continue
                sample = _sample(row, payload, stamp)
                device_id = str(row["device_id"])
                devices[device_id].append(sample)
                date = stamp.date().isoformat()
                _add_daily_sample(daily[date], sample, device_id)
                _add_daily_sample(device_daily[device_id][date], sample, device_id)
                quality["dynamic_records_used"] += 1
                quality["invalid_cpu_temperature_values"] += sample["invalid_cpu_temperature_values"]
                quality["peripherals_without_stable_id"] += sample["missing_peripheral_ids"]
                found: dict[str, set[str]] = {}
                _catalog(payload, "", found)
                for path, types in found.items():
                    field_counts[path] += 1
                    field_types[path].update(types)
        if item.get("connection_path"):
            for row, stamp in read_rows(item["connection_path"], "connection", item.get("connection_sha256"), item.get("connection_row_count")):
                if not isinstance(row.get("connected"), bool):
                    quality["invalid_connection_rows"] += 1
                    continue
                event_time = _dt(row.get("event_timestamp_utc")) or stamp
                connections[str(row["device_id"])].append({"time": event_time, "logged": stamp, "connected": row["connected"]})
                daily[stamp.date().isoformat()]["connection_events"] += 1
                quality["connection_records_used"] += 1
        low, high = _dt(item.get("start_utc")), _dt(item.get("end_utc"))
        if low and high and low < high and item.get("path") and item.get("connection_path") and not item.get("unparsed_count") and integrity_before == tuple(quality[key] for key in integrity_keys):
            verified_windows.append((low, high))

    selected_start = selected_start or (min(stamps) if stamps else None)
    selected_end = selected_end or ((max(stamps) + timedelta(microseconds=1)) if stamps else None)
    if selected_start is None or selected_end is None or selected_end <= selected_start:
        raise ValueError("A valid export start/end window is required, including for an empty export.")
    manual_metadata = metadata
    from .static_data import load_static_inventory
    static_inventory = load_static_inventory(customer_dir, customer_identity, selected_start, selected_end, manual_metadata=manual_metadata)
    metadata = {row["device_id"]: row for row in static_inventory["devices"]}
    warnings.update(static_inventory["quality"].get("warnings", []))
    if not metadata:
        warnings.add("Device inventory metadata is missing; devices without any exported event cannot be enumerated and enrollment dates are unavailable.")
    report_start = max(selected_start, selected_end - timedelta(days=7))
    from .reboot_detection import analyze_reboots
    reboot_history = analyze_reboots(customer_dir, devices, selected_start, selected_end, rules={"expected_interval_minutes": rules["expected_interval_minutes"]})
    for event in reboot_history["events"]:
        if event["accepted_reboot_candidate"] and event["period"] in {"report_week", "baseline"}:
            daily[_dt(event["estimated_boot_at_utc"]).date().isoformat()]["possible_restart_candidates"] += 1
    gap_limit = timedelta(minutes=rules["expected_interval_minutes"] * 2)
    device_summaries, incident_rows, connection_rows, actions = [], [], [], []
    full_window_incidents, full_window_metrics, unique_device_samples = [], {}, {}
    for device_id in sorted(set(devices) | set(connections) | set(metadata)):
        meta = metadata.get(device_id, {})
        group = meta.get("group_name", "")
        enrolled = _dt(meta.get("enrolled_at_utc"))
        observation_start = min(selected_end, max(report_start, enrolled)) if enrolled else report_start
        samples = sorted(devices.get(device_id, []), key=lambda sample: sample["time"])
        unique, seen = [], set()
        for sample in samples:
            fingerprint = (sample["time"], sample["device_time"], sample["cpu_usage"], sample["cpu_temperature"], sample["uptime_seconds"], sample["has_peripherals"], json.dumps(sample["peripherals"], sort_keys=True))
            if fingerprint in seen:
                quality["duplicate_dynamic_observations"] += 1
            else:
                seen.add(fingerprint)
                unique.append(sample)
        samples = unique
        unique_device_samples[device_id] = samples
        recent = [sample for sample in samples if report_start <= sample["time"] < selected_end]
        baseline = [sample for sample in samples if selected_start <= sample["time"] < report_start]
        baseline_counts = Counter(len(sample["peripherals"]) for sample in baseline if sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0)
        baseline_count = min(baseline_counts, key=lambda count: (-baseline_counts[count], count)) if baseline_counts else None
        valid_peripheral_samples = [sample for sample in samples if sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0]
        latest_peripheral_sample = valid_peripheral_samples[-1] if valid_peripheral_samples else None
        peripheral_ids = sorted({identity for sample in samples for identity in sample["peripherals"]})
        full_device_incidents = []
        for identity in peripheral_ids:
            observations = []
            for sample in samples:
                peripheral = sample["peripherals"].get(identity)
                # An absent peripheral is not an explicitly reported fault state.
                if peripheral is None:
                    observations.append((sample["time"], None, {"recovery_eligible": False}))
                else:
                    category = peripheral["category"]
                    observations.append((sample["time"], category if category != "healthy" else None, {"peripheral_id": identity, "peripheral_type": peripheral["type"], "peripheral_model": peripheral["model"], "status": peripheral["status"], "recovery_eligible": category == "healthy"}))
            for episode in _episodes(observations, gap_limit, report_start, selected_end):
                episode.update(device_id=device_id, group_name=group, label=meta.get("label", ""))
                incident_rows.append(episode)
            for episode in _episodes(observations, gap_limit, selected_start, selected_end):
                episode.update(device_id=device_id, group_name=group, label=meta.get("label", ""))
                full_device_incidents.append(episode)
        full_window_incidents.extend(full_device_incidents)
        full_window_metrics[device_id] = {
            "device_readings": len(samples),
            "peripheral_fault_episodes": sum(episode["category"] in {"error", "disconnected"} for episode in full_device_incidents),
            "peripheral_unknown_episodes": sum(episode["category"] == "unknown" for episode in full_device_incidents),
            "reboot_events": reboot_history["by_device"].get(device_id, {}).get("full_window_events", 0),
        }
        device_incidents = [item for item in incident_rows if item["device_id"] == device_id]
        faults = [item for item in device_incidents if item["category"] in {"error", "disconnected"}]
        unknowns = [item for item in device_incidents if item["category"] == "unknown"]
        shortage = []
        if baseline_count is not None:
            count_observations = []
            for sample in samples:
                reliable = sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0
                short = reliable and len(sample["peripherals"]) < baseline_count
                count_observations.append((sample["time"], "candidate_shortage" if short else None, {"observed_count": len(sample["peripherals"]), "baseline_count": baseline_count, "recovery_eligible": reliable and not short}))
            shortage = [item for item in _episodes(count_observations, gap_limit, report_start, selected_end) if item["observed_span_minutes"] >= rules["persistence_minutes"]]
        unobserved = []
        cursor = observation_start
        for sample in recent:
            if sample["time"] < observation_start:
                continue
            if sample["time"] - cursor > gap_limit:
                unobserved.append((cursor, sample["time"]))
            cursor = sample["time"]
        if selected_end - cursor > gap_limit:
            unobserved.append((cursor, selected_end))
        cpu_usage = [sample["cpu_usage"] for sample in recent if sample["cpu_usage"] is not None]
        cpu_temperature = [sample["cpu_temperature"] for sample in recent if sample["cpu_temperature"] is not None]
        stress = []
        for metric, threshold_name in (("cpu_usage", "cpu_usage_threshold"), ("cpu_temperature", "cpu_temperature_threshold")):
            threshold = rules[threshold_name]
            if threshold is not None:
                observations = [(sample["time"], metric if sample[metric] is not None and sample[metric] >= threshold else None, {"metric": metric, "threshold": threshold, "recovery_eligible": sample[metric] is not None and sample[metric] < threshold}) for sample in samples]
                stress.extend(item for item in _episodes(observations, gap_limit, report_start, selected_end) if item["observed_span_minutes"] >= rules["persistence_minutes"])
        uptime_samples = [sample for sample in recent if sample["uptime_seconds"] is not None]
        drops = []
        previous = None
        for sample in samples:
            if sample["uptime_seconds"] is None:
                continue
            if previous and report_start <= sample["time"] < selected_end and sample["uptime_seconds"] < previous["uptime_seconds"]:
                drops.append({"observed_at_utc": _iso(sample["time"]), "previous_uptime_seconds": previous["uptime_seconds"], "uptime_seconds": sample["uptime_seconds"], "observation_gap_minutes": round((sample["time"]-previous["time"]).total_seconds()/60, 3), "gap_exceeds_expected_cadence": sample["time"]-previous["time"] > gap_limit, "interpretation": "Arrival-order uptime decrease; diagnostic only, not a detected reboot."})
            previous = sample
        latest_uptime = uptime_samples[-1] if uptime_samples else None
        boot_estimate = None
        if latest_uptime and latest_uptime["device_time"]:
            try:
                boot_estimate = latest_uptime["device_time"] - timedelta(seconds=latest_uptime["uptime_seconds"])
            except (ValueError, OverflowError):
                warnings.add("Some uptime values could not be converted to estimated boot timestamps.")
        if meta.get("enrolled_at_utc") and enrolled is None:
            quality["invalid_enrollment_timestamps"] += 1
        if not enrolled:
            quality["devices_without_enrollment_date"] += 1
        if not group:
            quality["devices_without_group_mapping"] += 1
        cohort = "newly_enrolled" if enrolled and report_start <= enrolled < selected_end else "established" if enrolled and enrolled < report_start else "enrollment_unknown"
        connection_incidents, unknown_connection, known_connection = _connection_intervals(connections.get(device_id, []), observation_start, selected_end, group, hours, warnings)
        group_business_window = _business_minutes(report_start, selected_end, group, hours, warnings)
        for interval in connection_incidents:
            interval.update(device_id=device_id, group_name=group, label=meta.get("label", ""))
            low, high = _dt(interval["start_utc"]), _dt(interval["end_utc"])
            conflicts = sum(low <= sample["time"] < high for sample in recent)
            interval["dynamic_samples_during_interval"] = conflicts
            interval["conflicting_dynamic_telemetry"] = conflicts > 0
            if conflicts:
                quality["connection_intervals_with_conflicting_telemetry"] += 1
            connection_rows.append(interval)
        summary = {
            "device_id": device_id, "label": meta.get("label", ""), "group_name": group,
            "device_name": meta.get("device_name", meta.get("label", "")),
            "device_name_source": meta.get("label_source", "unknown"),
            "model": meta.get("model", ""), "cohort": cohort, "enrolled_at_utc": _iso(enrolled),
            "manufacturer": meta.get("manufacturer", ""),
            "metadata_source": meta.get("metadata_source", {}),
            "static_observed_at_utc": meta.get("static_observed_at_utc"),
            "static_age_days_at_window_end": meta.get("static_age_days_at_window_end"),
            "static_age_hours_at_window_end": meta.get("static_age_hours_at_window_end"),
            "expected_static_interval_minutes": meta.get("expected_static_interval_minutes"),
            "static_snapshot_older_than_expected_interval": meta.get("static_snapshot_older_than_expected_interval"),
            "static_observation_period": meta.get("static_observation_period"),
            **{field+"_source": meta.get(field+"_source", "unknown") for field in ("label", "model", "manufacturer", "group_name", "enrolled_at_utc")},
            "observation_start_utc": _iso(observation_start),
            "report_samples": len(recent), "baseline_samples": len(baseline),
            "first_seen_utc": _iso(samples[0]["time"]) if samples else None,
            "last_seen_utc": _iso(samples[-1]["time"]) if samples else None,
            "cpu_usage_max": max(cpu_usage) if cpu_usage else None,
            "cpu_usage_p95": _percentile(cpu_usage),
            "cpu_temperature_max": max(cpu_temperature) if cpu_temperature else None,
            "cpu_temperature_p95": _percentile(cpu_temperature),
            "cpu_usage_samples": len(cpu_usage), "cpu_temperature_samples": len(cpu_temperature),
            "cpu_threshold_candidate_episodes": len(stress),
            "peripheral_baseline_count": baseline_count,
            "latest_peripheral_count": len(latest_peripheral_sample["peripherals"]) if latest_peripheral_sample is not None else None,
            "latest_peripheral_observed_utc": _iso(latest_peripheral_sample["time"]) if latest_peripheral_sample is not None else None,
            "latest_peripheral_ids": sorted(latest_peripheral_sample["peripherals"]) if latest_peripheral_sample is not None else [],
            "latest_peripheral_observation_status": "no_valid_observation" if latest_peripheral_sample is None else "latest_record_valid" if latest_peripheral_sample is samples[-1] else "latest_record_unavailable",
            "latest_peripheral_in_report_window": latest_peripheral_sample["time"] >= report_start if latest_peripheral_sample is not None else None,
            "peripheral_baseline_sample_count": sum(baseline_counts.values()),
            "peripheral_baseline_mode_share": round(baseline_counts[baseline_count]/sum(baseline_counts.values()), 4) if baseline_counts else None,
            "peripheral_fault_episodes": len(faults), "peripheral_unknown_episodes": len(unknowns),
            "shortage_candidate_episodes": len(shortage), "shortage_candidates": shortage,
            "unobserved_gap_count": len(unobserved),
            "unobserved_gap_minutes": round(sum((end-start).total_seconds()/60 for start, end in unobserved), 3),
            "latest_uptime_seconds": latest_uptime["uptime_seconds"] if latest_uptime else None,
            "latest_uptime_duration": str(timedelta(seconds=latest_uptime["uptime_seconds"])) if latest_uptime and latest_uptime["uptime_seconds"] < 86400*365000 else None,
            "max_uptime_seconds": max(sample["uptime_seconds"] for sample in uptime_samples) if uptime_samples else None,
            "estimated_boot_at_utc": _iso(boot_estimate), "uptime_counter_drop_candidates": drops,
            "possible_restart_candidates": reboot_history["by_device"].get(device_id, {}).get("report_week_events", 0),
            "reboot_events_full_window": reboot_history["by_device"].get(device_id, {}).get("full_window_events", 0),
            "arrival_order_uptime_drop_count": reboot_history["by_device"].get(device_id, {}).get("arrival_order_counter_drops_report_week", 0),
            "arrival_order_uptime_drop_count_full_window": reboot_history["by_device"].get(device_id, {}).get("arrival_order_counter_drops_full_window", 0),
            "connection_offline_episodes": len(connection_incidents),
            "connection_intervals_with_conflicting_telemetry": sum(item["conflicting_dynamic_telemetry"] for item in connection_incidents),
            "conflicting_connection_intervals": sum(item["conflicting_dynamic_telemetry"] for item in connection_incidents),
            "estimated_offline_minutes": round(sum(item["estimated_offline_minutes"] for item in connection_incidents), 3) if connections.get(device_id) else None,
            "business_hours_offline_minutes": round(sum(item["business_hours_offline_minutes"] for item in connection_incidents), 3) if connection_incidents and all(item["business_hours_offline_minutes"] is not None for item in connection_incidents) else 0. if connections.get(device_id) and group_business_window is not None and not connection_incidents else None,
            "unknown_connection_minutes": unknown_connection,
            "known_connection_minutes": known_connection,
        }
        device_summaries.append(summary)
        if connection_incidents:
            conflicts = summary["conflicting_connection_intervals"]
            if conflicts:
                actions.append({"device_id": device_id, "group_name": group, "issue": "Connection-state evidence needs review", "evidence": f"{conflicts}/{len(connection_incidents)} recorded disconnected-state intervals conflict with logged Dynamic Data; physical outage is not confirmed", "suggested_action": "Validate event delivery, processing timestamps, late telemetry and planned shutdowns before dispatch.", "priority_score": 5})
            else:
                actions.append({"device_id": device_id, "group_name": group, "issue": "Recorded disconnected state", "evidence": f"{len(connection_incidents)} recorded disconnected-state interval(s); processing/log-time estimate, not confirmed physical outage duration", "suggested_action": "Validate event timing and planned shutdowns, then check local power and network before dispatch.", "priority_score": 30 + len(connection_incidents)})
        if faults:
            affected = {}
            for fault in faults:
                identity = fault["peripheral_id"]
                attributes = " / ".join(value for value in (fault.get("peripheral_type"), fault.get("peripheral_model")) if value)
                affected[identity] = identity + (f" ({attributes})" if attributes else "")
            identities = sorted(affected)
            peripheral_evidence = "; ".join(affected[identity] for identity in identities[:3])
            if len(identities) > 3:
                peripheral_evidence += f"; +{len(identities)-3} more peripheral(s)"
            actions.append({"device_id": device_id, "group_name": group, "issue": "Peripheral fault/disconnection", "evidence": f"{len(faults)} observed episode(s). Affected: {peripheral_evidence}", "suggested_action": "Inspect listed peripheral(s), cables and power; validate recovery after any supported reset.", "priority_score": 20 + len(faults)})
        if shortage:
            actions.append({"device_id": device_id, "group_name": group, "issue": "Candidate peripheral count reduction", "evidence": f"{len(shortage)} sustained observed episode(s); baseline {baseline_count}", "suggested_action": "Confirm which peripherals are expected and whether removal was intentional.", "priority_score": 10 + len(shortage)})
        if stress:
            actions.append({"device_id": device_id, "group_name": group, "issue": "Configured CPU threshold exceeded", "evidence": f"{len(stress)} sustained observed episode(s)", "suggested_action": "Review workload and cooling; validate model-specific thresholds.", "priority_score": 10 + len(stress)})
        if cohort == "newly_enrolled" and not recent:
            actions.append({"device_id": device_id, "group_name": group, "issue": "New enrollment without observed dynamic data", "evidence": "Enrollment metadata present; no matching report-period telemetry", "suggested_action": "Verify enrollment, Agent operation and telemetry collection.", "priority_score": 20})
    actions.sort(key=lambda action: (-action["priority_score"], action["device_id"], action["issue"]))
    manifest_status = str(manifest.get("status", "unknown"))
    export_status = "partial" if incomplete or quality["missing_export_files"] or manifest_status not in {"complete", "completed"} else "complete"
    if any(quality[key] for key in ("malformed_json_rows", "rows_missing_device_or_timestamp", "unparsed_dynamic_payloads", "slices_missing_valid_window", "export_window_gaps", "export_window_overlaps", "export_windows_outside_manifest", "export_checksum_mismatches", "export_row_count_mismatches", "unparsed_source_records")):
        export_status = "partial"
    if quality["export_files_without_checksum"]:
        warnings.add("Some export files have no manifest checksum; file integrity cannot be fully verified.")
    if quality["devices_without_enrollment_date"]:
        warnings.add("Some devices lack a valid enrollment timestamp with explicit timezone; their enrollment cohort is unknown.")
    if quality["devices_without_group_mapping"]:
        warnings.add("Some devices lack a store/group mapping; store-level and business-hours analysis is unavailable for them.")
    if quality["connection_intervals_with_conflicting_telemetry"]:
        warnings.add("Dynamic telemetry was logged during some explicit disconnected-state intervals. Missing transitions or delayed telemetry can explain this conflict; the report does not infer an exact reconnect time.")
    if quality["invalid_cpu_temperature_values"]:
        warnings.add("Physically invalid CPU temperature readings below -273.15 Celsius (including unsupported-value sentinels) were excluded from temperature statistics and trends; raw telemetry is unchanged.")
    quality_data = {
        **dict(quality), "export_status": export_status,
        "manifest_status": manifest_status, "incomplete_slice_count": len(incomplete),
        "sampling_detected": quality["sampling_weighted_rows"] > 0,
        "sampling_absence_proven": False,
        "business_hours_metadata_present": bool(hours), "device_metadata_count": len(metadata),
        "manual_device_metadata_count": len(manual_metadata), "static_device_metadata_count": static_inventory["static_device_count"],
        "inventory_completeness_proven": False,
        "warnings": sorted(warnings),
    }
    limitations = [
        "This report describes retained exported records. Sampling, retention and pipeline loss can omit events; item_count=1 does not prove complete capture.",
        "Connection intervals use explicit Event2100 states and processing/log timestamps, not exact physical transition times. Repeated identical states are collapsed; missing transitions can distort estimates.",
        "Missing dynamic telemetry is unobserved time, never proof of disconnection. Initial connection state is unknown until an explicit event or a pre-period state is available.",
        "Peripheral episodes describe observed bounds, not proven continuous fault duration. Status changes, absent readings and long observation gaps end episodes.",
        "Peripheral count reductions are candidates against each device's earlier modal observed count, not a verified inventory or root-cause diagnosis.",
        "Reported peripheral identifiers can be device-local port identifiers (for example ESDPRT001). Repeated identifiers across devices do not establish the same physical peripheral; cross-device tracking requires a stable hardware serial or equivalent identity.",
        "Uptime is machine-running duration in seconds. Reboot KPIs count accepted conditional device-time boot-epoch events; arrival-order counter decreases are separate diagnostics, not reboot counts or confirmed OS boot events.",
        "Enrollment dates require metadata. The first retained telemetry record is not an enrollment date.",
        "CPU threshold warnings require configured thresholds; summary maxima and percentiles alone do not establish an anomaly.",
        "Reset success, operator time saved, customer engagement and root cause cannot be established from these telemetry exports alone.",
    ]
    if export_status != "complete":
        limitations.insert(0, "PARTIAL EXPORT: incomplete/missing slices or rejected records can bias all counts; this is not a complete customer report.")
    result = {
        "schema_version": 1, "customer_identity": customer_identity, "customer_name": customer_name,
        "generated_at_utc": _iso(datetime.now(UTC)), "export_status": export_status,
        "window": {"start_utc": _iso(selected_start), "end_utc": _iso(selected_end), "report_start_utc": _iso(report_start), "baseline_start_utc": _iso(selected_start), "baseline_end_utc": _iso(report_start)},
        "rules": rules,
        "summary": {"devices_observed": sum(bool(devices.get(row["device_id"])) for row in device_summaries), "inventory_devices": len(metadata), "report_devices": sum(row["report_samples"] > 0 for row in device_summaries), "records_used": quality["dynamic_records_used"], "connection_records_used": quality["connection_records_used"], "peripheral_fault_episodes": sum(row["peripheral_fault_episodes"] for row in device_summaries), "peripheral_unknown_episodes": sum(row["peripheral_unknown_episodes"] for row in device_summaries), "shortage_candidate_episodes": sum(row["shortage_candidate_episodes"] for row in device_summaries), "connection_offline_episodes": len(connection_rows), "newly_enrolled_devices": sum(row["cohort"] == "newly_enrolled" for row in device_summaries), "action_candidates": len(actions)},
        "devices": device_summaries, "peripheral_incidents": incident_rows, "connection_incidents": connection_rows,
        "action_candidates": actions, "limitations": limitations, "data_quality": quality_data,
        "static_inventory": static_inventory,
        "reboot_history": reboot_history,
    }
    result["summary"]["static_records"] = static_inventory["records"]
    result["summary"]["devices_with_static_snapshot"] = static_inventory["static_device_count"]
    result["summary"]["possible_restarts"] = sum(row["possible_restart_candidates"] for row in device_summaries)
    result["summary"]["reboot_events_full_window"] = reboot_history["summary"]["full_window_events"]
    result["summary"]["arrival_order_uptime_drop_count"] = reboot_history["quality"].get("arrival_order_counter_drops_report_week", 0)
    result["summary"]["conflicting_connection_intervals"] = sum(row["conflicting_connection_intervals"] for row in device_summaries)
    weekly_metrics = {row["device_id"]: {"device_readings": row["report_samples"], "peripheral_fault_episodes": row["peripheral_fault_episodes"], "peripheral_unknown_episodes": row["peripheral_unknown_episodes"], "reboot_events": row["possible_restart_candidates"]} for row in device_summaries}
    count_references = {"report_week": _weekly_count_reference(unique_device_samples, selected_start, report_start), "full_window": _load_count_reference(customer_dir, customer_identity, selected_start, selected_end, manifest, list(unique_device_samples))}
    periods = {}
    for period, label, low, metrics in (("report_week", "Report week", report_start, weekly_metrics), ("full_window", "Full export window", selected_start, full_window_metrics)):
        periods[period] = {"label": label, "start_utc": _iso(low), "end_utc": _iso(selected_end), "summary": {field: sum(row[field] for row in metrics.values()) for field in ("device_readings", "peripheral_fault_episodes", "peripheral_unknown_episodes", "reboot_events")}, "devices": metrics}
        periods[period]["summary"]["reporting_devices"] = sum(row["device_readings"] > 0 for row in metrics.values())
        cpu = _period_cpu_statistics(unique_device_samples, low, selected_end, verified_windows)
        periods[period]["summary"].update(cpu["summary"])
        for device_id, statistics in cpu["devices"].items():
            metrics[device_id].update(statistics)
        periods[period].update({key: cpu[key] for key in ("cpu_statistics_available", "cpu_daily_rollup", "cpu_device_series")})
        connectivity = _period_connectivity_runtime(unique_device_samples, connections, metadata, low, selected_end, hours, gap_limit)
        periods[period]["summary"].update(connectivity["summary"])
        for device_id, statistics in connectivity["devices"].items():
            metrics[device_id].update(statistics)
        periods[period].update({key: connectivity[key] for key in ("connectivity_runtime_available", "connection_incidents", "connectivity_runtime_warnings")})
        count_actions = _period_count_actions(period, unique_device_samples, {**periods[period], "peripheral_incidents": incident_rows if period == "report_week" else full_window_incidents}, count_references[period], metadata, rules, gap_limit)
        periods[period]["summary"].update(count_actions["summary"])
        for device_id, statistics in count_actions["devices"].items():
            metrics[device_id].update(statistics)
        periods[period].update({key: count_actions[key] for key in ("count_reduction_actions_available", "count_reduction_reference", "action_candidates", "shortage_candidates")})
    result["metric_periods"] = {
        "schema_version": 1, "available": True, "periods": periods,
        "peripheral_incidents_full_window": full_window_incidents,
        "limitations": [
            "Periods use start-inclusive, end-exclusive saved UTC boundaries. Device readings use the same per-device observation deduplication as report_samples, not raw daily-series sums.",
            "Peripheral episodes are grouped independently over the full saved sequence and clipped to each period's observed first/last bounds; a run crossing the week boundary counts once in each overlapping period, not twice in the full window.",
            "Fault episodes include error and disconnected categories; unknown episodes are separate. Missing readings and zero observed counts do not establish health or complete transmission capture.",
            "Reboot counts include accepted likely/possible candidates by estimated device boot timestamp within the selected period. Unknown event times, rejected counter diagnostics and outside-window estimates are excluded.",
            "CPU and temperature period percentiles pool valid individual selected deduplicated observations. Fleet percentiles are not averages of device or daily percentiles. Daily UTC rows are recomputed for the exact selected boundaries; unverified source coverage leaves daily statistics unavailable.",
            "Connectivity uses explicit reported event timestamps when valid, otherwise log time; repeated states collapse into intervals, while retained event counts include repeats. Pre-period state can seed the selected interval; otherwise time before the first state remains unknown. Conflicting Dynamic Data does not establish an exact reconnect.",
            "Connection and unobserved-gap device-minutes clip to the selected range and an explicit valid enrolled_at_utc when present. SQL registration dates are not used as enrollment. Fleet offline/business minutes remain unavailable if any device lacks that measure; known and unknown device-minutes remain separate.",
            "Runtime summaries use valid uptime observations in selected logged-time order, including zero. Estimated boot uses that latest reading's device timestamp only; no arrival-time fallback is used. The fleet maximum is a maximum machine-runtime reading, not summed runtime or proven availability.",
            "Count-reduction references strictly precede the selected period: the report week uses the earlier retained portion of this export; the full window requires a separately bound pre-window supplement. Missing reference means unavailable, not a zero baseline or proof that no reduction occurred. Modal counts are observed history, not confirmed expected inventory.",
            "Count-reduction and scoped CPU-threshold persistence use observed_span_minutes rounded to three decimal places, matching the existing report precision. Raw observed timestamps remain available. Weekly count-reduction grouping preserves prior context before clipping; scoped CPU-threshold actions use selected observations only. First observed counts in a shortage episode may differ from later readings within it.",
            "Scoped actions are recomputed from selected faults, connection evidence, count reductions, configured CPU thresholds and explicit enrollment metadata. They are review candidates, not root-cause diagnoses or confirmed savings; missing rules or reference data do not establish health.",
            f"Source export status is {export_status}; sampling, retention, rejected records and gaps can bias every period's retained-observation totals. Period availability means metrics were computed, not that source coverage is complete.",
        ],
    }
    result["dashboard"] = _dashboard_series(daily, device_daily, [row["device_id"] for row in device_summaries], selected_start, selected_end, verified_windows)
    from .status_history import analyze_status_history
    result["device_status_history"] = analyze_status_history(customer_dir, customer_identity, selected_start, selected_end)
    recorded_changes = Counter(row["device_id"] for row in result["device_status_history"]["state_changes"])
    for device in device_summaries:
        latest_status = result["device_status_history"]["latest_by_device"].get(device["device_id"])
        device["recorded_device_status"] = latest_status["current_status"] if latest_status else None
        device["recorded_device_status_at_utc"] = latest_status["logged_at_utc"] if latest_status else None
        device["recorded_status_change_count"] = recorded_changes[device["device_id"]] if result["device_status_history"]["available"] else None
    result["summary"]["recorded_status_changes"] = result["device_status_history"]["summary"]["state_changes"]
    result["summary"]["devices_with_recorded_status"] = result["device_status_history"]["summary"]["devices_with_status"]
    from .key_provisioning import load_key_provisioning
    result["key_provisioning"] = load_key_provisioning(customer_dir, customer_identity, [device["device_id"] for device in device_summaries])
    for device in device_summaries:
        key_history = result["key_provisioning"]["by_device"].get(device["device_id"], {})
        device["first_keygen_success_at_utc"] = key_history.get("first_keygen_success_at_utc")
        device["last_keygen_success_at_utc"] = key_history.get("last_keygen_success_at_utc")
        device["keygen_source"] = key_history.get("keygen_source")
        device["keygen_observed_at_utc"] = result["key_provisioning"].get("observed_at_utc") if key_history else None
    result["summary"]["devices_with_retained_keygen_success"] = len(result["key_provisioning"]["devices"])
    from .assessment import assess_requirements
    result["requirements_assessment"] = assess_requirements(result, manifest)
    publish = customer_dir / "publish"
    publish.mkdir(parents=True, exist_ok=True)
    _write_json(publish / "analysis.json", result)
    _write_json(publish / "data_quality.json", quality_data)
    _write_json(publish / "requirements_assessment.json", result["requirements_assessment"])
    _write_csv(publish / "requirements_assessment.csv", ["id", "requirement", "status", "evidence", "gap", "source_url"], result["requirements_assessment"])
    device_fields = [key for key in device_summaries[0] if key not in {"shortage_candidates", "uptime_counter_drop_candidates", "latest_peripheral_ids", "metadata_source", "keygen_source"}] if device_summaries else ["device_id", "label", "group_name", "cohort", "report_samples"]
    _write_csv(publish / "device_summary.csv", device_fields, device_summaries)
    _write_csv(publish / "peripheral_incidents.csv", ["device_id", "label", "group_name", "peripheral_id", "peripheral_type", "peripheral_model", "category", "status", "first_observed_utc", "last_observed_utc", "observed_span_minutes", "sample_count", "recovery_observed", "left_censored"], incident_rows)
    _write_csv(publish / "peripheral_incidents_full_window.csv", ["device_id", "label", "group_name", "peripheral_id", "peripheral_type", "peripheral_model", "category", "status", "first_observed_utc", "last_observed_utc", "observed_span_minutes", "sample_count", "recovery_observed", "left_censored"], full_window_incidents)
    period_rows = [{"period": period, "device_id": device_id, "start_utc": value["start_utc"], "end_utc": value["end_utc"], **metrics} for period, value in periods.items() for device_id, metrics in value["devices"].items()]
    _write_csv(publish / "device_period_metrics.csv", ["period", "device_id", "start_utc", "end_utc", "device_readings", "peripheral_fault_episodes", "peripheral_unknown_episodes", "reboot_events", "cpu_usage_p95", "cpu_usage_max", "cpu_usage_samples", "cpu_temperature_p95", "cpu_temperature_max", "cpu_temperature_samples", "observation_start_utc", "connection_records_used", "connection_offline_episodes", "connection_intervals_with_conflicting_telemetry", "conflicting_connection_intervals", "estimated_offline_minutes", "business_hours_offline_minutes", "unknown_connection_minutes", "known_connection_minutes", "observation_device_minutes", "unobserved_gap_count", "unobserved_gap_minutes", "latest_uptime_seconds", "max_uptime_seconds", "estimated_boot_at_utc", "runtime_samples", "runtime_observed_at_utc", "runtime_device_timestamp_utc", "shortage_candidate_episodes", "peripheral_baseline_count", "peripheral_baseline_sample_count", "peripheral_baseline_mode_share", "count_reduction_reference_start_utc", "count_reduction_reference_end_utc", "count_reduction_reference_source", "count_reduction_reference_status", "cpu_threshold_candidate_episodes", "latest_peripheral_count", "latest_peripheral_observed_utc", "latest_peripheral_observation_status"], period_rows)
    reduction_rows = [episode for value in periods.values() for episode in value["shortage_candidates"]]
    _write_csv(publish / "count_reduction_candidates.csv", ["period", "scope", "device_id", "group_name", "label", "first_observed_utc", "last_observed_utc", "observed_span_minutes", "sample_count", "baseline_count", "observed_count", "recovery_observed", "left_censored", "reference_start_utc", "reference_end_utc", "reference_source", "reference_sample_count", "reference_mode_share"], reduction_rows)
    _write_csv(publish / "recommended_actions.csv", ["period", "scope", "start_utc", "end_utc", "device_id", "group_name", "issue", "evidence", "suggested_action", "priority_score"], [action for value in periods.values() for action in value["action_candidates"]])
    _write_csv(publish / "connection_incidents.csv", ["device_id", "label", "group_name", "start_utc", "end_utc", "estimated_offline_minutes", "business_hours_offline_minutes", "left_censored", "right_censored", "conflicting_dynamic_telemetry", "dynamic_samples_during_interval", "timestamp_basis"], connection_rows)
    _write_csv(publish / "connection_incidents_full_window.csv", ["device_id", "label", "group_name", "start_utc", "end_utc", "estimated_offline_minutes", "business_hours_offline_minutes", "left_censored", "right_censored", "conflicting_dynamic_telemetry", "dynamic_samples_during_interval", "timestamp_basis"], periods["full_window"]["connection_incidents"])
    _write_csv(publish / "field_catalog.csv", ["field_path", "json_types", "records_present", "coverage_percent"], [{"field_path": path, "json_types": ",".join(sorted(field_types[path])), "records_present": count, "coverage_percent": round(count/max(1, quality["dynamic_records_used"])*100, 3)} for path, count in sorted(field_counts.items())])
    _write_reports(publish, result)
    return result


def _write_reports(publish: Path, result: dict[str, Any]) -> None:
    def md(value: Any) -> str:
        return html.escape(str(value if value is not None else "Unavailable")).replace("|", "\\|").replace("\n", " ")
    summary, window = result["summary"], result["window"]
    sampling_text = (f"Sampling detected in {result['data_quality'].get('sampling_weighted_rows', 0)} weighted exported row(s)." if result["data_quality"]["sampling_detected"] else "Sampling was not detected from item_count; complete event capture is not proven.")
    quality_notice = ("Data quality notice: " + sampling_text + f" {summary['conflicting_connection_intervals']}/{summary['connection_offline_episodes']} recorded disconnected-state intervals contain Dynamic Data logged within them. " + "Conflicts require timestamp and event-delivery review. A complete retained-record export does not prove physical availability or exact outage duration.")
    availability = ["Time saved: unavailable; reset outcomes and a measured support-effort baseline were not provided."]
    if not result["data_quality"]["device_metadata_count"] or result["data_quality"].get("devices_without_enrollment_date", 0):
        availability.append("Enrollment analysis: unavailable for devices without an explicit valid enrollment date; device names/models in Static Data do not supply enrollment. A zero detected-new-device count does not establish that no devices enrolled.")
    if not result["data_quality"]["business_hours_metadata_present"]:
        availability.append("Business-hours downtime: unavailable; confirmed store opening hours and timezone metadata were not provided.")
    lines = [f"# {md(result['customer_name'])} weekly device health report", "", f"Export status: **{result['export_status'].upper()}**", "", f"> **{md(quality_notice)}**", "", f"Report: {window['report_start_utc']} to {window['end_utc']} (end exclusive, UTC).", f"Baseline: {window['baseline_start_utc']} to {window['baseline_end_utc']}.", "", f"Devices with Dynamic Data this week: **{summary['report_devices']}**. Dynamic records in export: **{summary['records_used']}**.", f"Peripheral fault/disconnection episodes: **{summary['peripheral_fault_episodes']}**; unknown-status episodes: **{summary['peripheral_unknown_episodes']}**.", f"Recorded disconnected-state intervals: **{summary['connection_offline_episodes']}**. Durations are processing/log-time estimates.", "", "## Suggested checks", "", "These are evidence-based candidates for review, not root-cause diagnoses.", "", "| Device | Group | Observed issue | Evidence | Suggested action |", "| --- | --- | --- | --- | --- |"]
    for action in result["action_candidates"]:
        lines.append("| " + " | ".join(md(action.get(key)) for key in ("device_id", "group_name", "issue", "evidence", "suggested_action")) + " |")
    if not result["action_candidates"]:
        lines.append("| — | — | No configured candidate rule matched | This does not prove all devices are healthy | Review collection coverage and missing metadata |")
    reboot = result["reboot_history"]
    lines += ["", f"Possible restarts in the report week: **{summary['possible_restarts']}** ({reboot['summary']['report_week_likely']} likely, {reboot['summary']['report_week_possible']} possible). Counts use estimated device boot time, not server arrival time; these are conditional telemetry candidates, not confirmed OS boots or reboot commands.", f"Full saved window: **{reboot['summary']['full_window_events']}** accepted reboot candidates. Arrival-order uptime decreases are separate diagnostics: **{reboot['quality'].get('arrival_order_counter_drops_report_week', 0)}** in the report week; they are not reboot counts.", "", "[Reboot evidence CSV](reboot_events.csv) · [Reboot method and quality](reboot_quality.json)", ""] + availability
    inventory = result.get("static_inventory", {})
    lines += ["", "## Device inventory", "", f"Static DataType 0: **{inventory.get('export_status', 'unavailable')}**; {inventory.get('records', 0):,} retained snapshots for {inventory.get('static_device_count', 0)} observed devices. Dynamic Data is DataType 1.", "", "Names and models use the latest retained server-logged static snapshot. Expected static cadence is hourly; age is measured at the frozen export end and describes data freshness, not physical health. Group and enrollment dates require confirmed metadata; missing values remain unavailable.", "", "[Inventory CSV](device_inventory.csv) · [Inventory provenance JSON](device_inventory.json) · [Static field catalog](static_field_catalog.csv)", "", "| DeviceID | Device name | Model | Group | Enroll date | Static observed UTC | Snapshot age hours |", "| --- | --- | --- | --- | --- | --- | ---: |"]
    for device in result["devices"]:
        lines.append("| " + " | ".join(md(device.get(key) if device.get(key) not in (None, "") else "Unavailable") for key in ("device_id", "device_name", "model", "group_name", "enrolled_at_utc", "static_observed_at_utc", "static_age_hours_at_window_end")) + " |")
    lines += ["", "## Device observations", "", "| Device | Group | Cohort | Samples | CPU max % | Temperature max C | Latest uptime seconds | Possible restarts | Estimated offline minutes | Unknown connection minutes | Unobserved telemetry minutes |", "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for device in result["devices"]:
        lines.append("| " + " | ".join(md(device.get(key)) for key in ("device_id", "group_name", "cohort", "report_samples", "cpu_usage_max", "cpu_temperature_max", "latest_uptime_seconds", "possible_restart_candidates", "estimated_offline_minutes", "unknown_connection_minutes", "unobserved_gap_minutes")) + " |")
    lines += ["", "## Interpretation and missing evidence", ""] + ["- " + md(limitation) for limitation in result["limitations"]]
    lines += ["", "## Data quality", "", "```json", json.dumps(result["data_quality"], ensure_ascii=False, indent=2), "```", "", "Detailed evidence: analysis.json, device_summary.csv, peripheral_incidents.csv, connection_incidents.csv and field_catalog.csv.", ""]
    markdown = "\n".join(lines)
    (publish / "report.md").write_text(markdown, encoding="utf-8")
    from .dashboard import render_dashboard
    (publish / "report.html").write_text(render_dashboard(result), encoding="utf-8")
