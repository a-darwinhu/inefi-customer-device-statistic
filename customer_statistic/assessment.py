"""Evidence coverage against the B&M request, not a claim of customer acceptance.

Criteria were read from Jira and Notion on 2026-12-29. This module performs no
remote calls. A complete retained-record export does not close the Jira task.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any


JIRA_URL = "https://inefi.atlassian.net/browse/INEFI-1646"
NOTION_URL = "https://app.notion.com/p/44445e6b4a168133adf0c9ad2df4a602"
CRITERIA_VERSION = "2026-12-29"
TARGET_IDENTITY = "bebf272fb1c93e07"
TARGET_GROUPS = ("Ely S0836", "Foss Island S0609")


def _integer(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def _stamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else None
    except ValueError:
        return None


def assess_requirements(result: dict, manifest: dict | None = None) -> list[dict[str, str]]:
    """Return a repeatable coverage checklist based only on supplied evidence.

    'Met' describes the named data deliverable within retained observations.
    It never means a physical fault, recovery, business saving or fleet inventory
    was independently verified. Other customers do not inherit this Jira scope.
    """
    manifest = manifest or {}
    summary = result.get("summary", {})
    quality = result.get("data_quality", {})
    rules = result.get("rules", {})
    devices = [row for row in result.get("devices", []) if isinstance(row, dict)]
    active = [row for row in devices if _integer(row.get("report_samples")) > 0]
    rows: list[dict[str, str]] = []
    applicable = result.get("customer_identity") == TARGET_IDENTITY

    def add(identifier: str, requirement: str, status: str, evidence: str, gap: str,
            source_url: str = JIRA_URL) -> None:
        rows.append({
            "id": identifier, "requirement": requirement,
            "status": status if applicable else "not_applicable",
            "evidence": evidence if applicable else "These source requirements name Ricoh B&M; this report targets another customer.",
            "gap": gap if applicable else "Confirm this customer's own reporting scope and acceptance criteria.",
            "source_url": source_url,
        })

    report_start = _stamp(result.get("window", {}).get("report_start_utc"))
    report_end = _stamp(result.get("window", {}).get("end_utc"))
    full_week = bool(report_start and report_end and report_end - report_start == timedelta(days=7))
    count = _integer(summary.get("records_used"))
    complete = result.get("export_status") == "complete"
    groups = {str(row.get("group_name", "")).strip().casefold() for row in devices if row.get("group_name")}
    mapped_targets = [name for name in TARGET_GROUPS if name.casefold() in groups]
    missing_groups = _integer(quality.get("devices_without_group_mapping"))
    add("target_groups", "All devices in Ely S0836 and Foss Island S0609 under MAIN",
        "partial" if len(mapped_targets) == 2 else "blocked",
        f"{len(mapped_targets)}/2 requested groups identified; {missing_groups} observed devices lack a group mapping. The export covers the whole customer.",
        "Supply complete device-to-group inventory, verify MAIN membership, then produce a group-scoped package. A mapping of observed devices alone does not prove all group devices are present.")
    add("weekly_dynamic", "Seven days of Dynamic Data",
        "met" if count and full_week and complete else "partial" if count else "blocked",
        f"{count:,} retained dynamic records; latest report period is {result.get('window', {}).get('report_start_utc', 'unknown')} to {result.get('window', {}).get('end_utc', 'unknown')}. A longer export supplies the historical baseline. Expected Dynamic Data cadence is approximately every five minutes; this is reporting provenance, not measured capture completeness.",
        "Group-specific completeness is assessed separately. Sampling and retention prevent a claim that every expected transmission was captured; cadence alone does not establish device health.")
    static_inventory = result.get("static_inventory") or {}
    static_available = static_inventory.get("available") is True
    static_count = _integer(static_inventory.get("records")) if static_available else 0
    static_complete = static_available and (static_inventory.get("export_status") or static_inventory.get("quality", {}).get("export_status")) == "complete"
    static_devices = [row for row in static_inventory.get("devices", []) if isinstance(row, dict) and row.get("has_static_snapshot") is True] if static_available else []
    static_ids = {str(row["device_id"]) for row in static_devices if row.get("device_id")}
    fresh_static_ids = {str(row["device_id"]) for row in static_devices if row.get("device_id") and (observed := _stamp(row.get("static_observed_at_utc"))) is not None and report_start is not None and report_end is not None and report_start <= observed < report_end}
    active_ids = {str(row["device_id"]) for row in active if row.get("device_id")}
    covered_report_devices = len(active_ids & fresh_static_ids)
    static_met = bool(static_count and static_complete and active_ids and active_ids <= fresh_static_ids)
    static_status = "met" if static_met else "partial" if static_count else "blocked"
    static_gap = (
        "Requested-group membership and complete fleet inventory remain separate checks. A latest retained snapshot and expected hourly cadence do not prove every original device transmission was captured."
        if static_met else
        "Run or verify the current-run DataType 0 supplement and provide a report-week snapshot for each report device; older-only snapshots remain explicitly dated metadata. Main-export other-type counts do not identify static records."
    )
    add("static_data", "Static device data alongside Dynamic Data",
        static_status,
        f"{static_count:,} retained DataType 0 records from the bound Static Data supplement; {len(static_ids)} devices have retained static snapshots and {covered_report_devices}/{len(active_ids)} report devices have a report-week snapshot. Supplement status: {static_inventory.get('export_status', 'unavailable')}. Expected Static Data cadence is approximately hourly; this describes intended reporting, not device health or complete capture.",
        static_gap)
    static_catalog = [row for row in static_inventory.get("field_catalog", []) if isinstance(row, dict) and row.get("field_path") and _integer(row.get("records_present")) > 0] if static_available else []
    catalogs_present = bool(count and static_count and static_catalog)
    catalog_status = "met" if catalogs_present and complete and static_complete else "partial" if count or static_count else "blocked"
    catalog_gap = (
        "Catalogs describe fields observed in supplied records, not a guarantee that every device exposes every field. Target-group and fleet completeness are assessed separately."
        if catalog_status == "met" else
        "Provide and verify both source exports and their field catalogs. Missing fields remain unavailable; a field path or device name does not establish Portal group or enrollment semantics."
    )
    add("field_catalog", "Field list for supplied static and dynamic data", catalog_status,
        f"field_catalog.csv describes observed dynamic JSON paths, types and coverage. static_field_catalog.csv contains {len(static_catalog)} observed static paths from the supplemental export; generated device_inventory.json/csv records each selected metadata field's provenance.",
        catalog_gap)
    add("peripheral_states", "Peripheral connection states and change times", "partial" if count else "blocked",
        f"{_integer(summary.get('peripheral_fault_episodes')):,} observed error/disconnection episodes and {_integer(summary.get('peripheral_unknown_episodes')):,} unknown-state episodes are available with first/last observed timestamps.",
        "These are sampled observation bounds, not exact physical transition times. Missing readings do not establish recovery or a separate physical failure.")
    latest_counts = sum(
        type(row.get("latest_peripheral_count")) is int
        and row.get("latest_peripheral_in_report_window") is True
        and row.get("latest_peripheral_observation_status") == "latest_record_valid"
        for row in active
    )
    historical_counts = sum(type(row.get("latest_peripheral_count")) is int for row in active)
    add("peripheral_counts", "Per-device observed peripheral counts",
        "met" if active and latest_counts == len(active) else "partial" if historical_counts else "blocked",
        f"{latest_counts}/{len(active)} report devices have a latest reliable observed count and timestamp; historical per-device baselines are also calculated.",
        "The reported list is an observation, not an independently verified expected inventory. Missing list fields must not be treated as zero attached peripherals.")
    add("recurring_errors", "Feasibility of detecting recurring peripheral errors", "partial" if count else "blocked",
        "Consecutive fault readings are grouped into bounded observed episodes, separated from unknown states and long observation gaps.",
        "Validate candidate rules with known incidents and hardware-specific states. Observed episodes cannot establish an exact physical error count or root cause.")
    connections = _integer(summary.get("connection_records_used"))
    conflicts = _integer(quality.get("connection_intervals_with_conflicting_telemetry"))
    add("connection_times", "Device online/offline observations", "partial" if connections else "blocked",
        f"{connections:,} retained connection events; {_integer(summary.get('connection_offline_episodes')):,} recorded disconnected-state intervals, including {conflicts:,} intervals with conflicting Dynamic Data.",
        "The trigger logs processing timestamps. Sampling, delayed telemetry and missing transitions limit physical outage timing and availability calculations.")
    add("business_hours", "Unexpected disconnections during business hours",
        "partial" if quality.get("business_hours_metadata_present") else "blocked",
        "Confirmed weekly opening-hour metadata is present." if quality.get("business_hours_metadata_present") else "No confirmed opening-hour schedule is supplied.",
        "Provide device-to-store mappings, local timezone, opening hours, holiday closures and planned shutdowns; resolve event conflicts before treating estimated intervals as business outages.")
    for key, label in (("cpu_usage", "CPU usage measurements"), ("cpu_temperature", "CPU temperature measurements")):
        available = sum(_integer(row.get(key + "_samples")) > 0 for row in active)
        add(key, label,
            "met" if active and available == len(active) else "partial" if available else "blocked",
            f"{available}/{len(active)} report devices have valid {label.lower()}; summaries and daily trends use valid observed measurements.",
            "Missing or invalid sensor readings are unavailable, not zero. CPU temperature values below absolute zero are excluded; raw exports remain unchanged.")
    configured = sum(rules.get(name) is not None for name in ("cpu_usage_threshold", "cpu_temperature_threshold"))
    add("cpu_warnings", "Validated device-stress warning rules", "partial" if count else "blocked",
        f"{configured}/2 CPU thresholds are configured. Distributions are available independently of anomaly labels.",
        "Confirm suitable model/workload thresholds and persistence, then validate false positives against customer incidents.", NOTION_URL)
    enrollments = sum(bool(row.get("enrolled_at_utc")) for row in devices)
    add("enrollment", "Enrollment dates and newly enrolled device readiness",
        "partial" if enrollments else "blocked",
        f"{enrollments}/{len(devices)} observed/inventory devices have confirmed enrollment dates.",
        "Supply enrollment inventory. Earliest retained telemetry is not enrollment, and zero known new enrollments does not prove there were none.")
    add("peripheral_shortage", "Feasibility of detecting persistent peripheral-count reductions", "partial" if count else "blocked",
        f"{_integer(summary.get('shortage_candidate_episodes')):,} candidate reductions against each device's earlier modal count; short observations are filtered using the configured persistence rule.",
        "Validate expected peripherals, baseline stability and intentional removals. This is a candidate rule, not a confirmed fault diagnosis.")
    add("reset_feasibility", "Automatic and scheduled peripheral Reset feasibility", "partial",
        "Repository code contains peripheral RESET payload and scheduling paths. No reset was executed by this report project.",
        "Confirm supported customer models, physical peripheral identity, authorization, trigger conditions, retry limits and recovery evidence. A command acknowledgement alone does not prove physical recovery.")
    add("time_saved", "Reset outcomes and defensible time saved", "blocked",
        "No validated operation-outcome history or support-effort baseline is supplied.",
        "Join commands, execution/physical recovery, recurrence and measured support effort. Label assumptions explicitly if reporting estimated savings.")
    add("cross_device_peripherals", "Follow the same physical peripheral across device moves", "blocked",
        "Reported identifiers such as ESDPRT001 may be device-local ports shared by unrelated physical peripherals.",
        "Supply serial/hardware identity mapping. A repeated port/node identifier is not proof of the same physical unit.", NOTION_URL)
    add("recommended_checks", "Weekly device-specific recommended checks",
        "met" if count else "blocked",
        f"{_integer(summary.get('action_candidates')):,} evidence-based check candidates are available with device/peripheral context. Conflicting connection evidence is labeled for validation.",
        "Recommendations are review candidates; they do not establish root cause or authorize automatic device actions.", NOTION_URL)
    history = result.get("device_status_history", {})
    history_summary = history.get("summary", {})
    history_available = bool(history.get("available")) and _integer(history_summary.get("observations")) > 0
    add("recorded_health_changes", "Recorded GOOD / WARNING / ERROR / UNKNOWN history",
        "met" if history_available and history.get("quality", {}).get("export_status") == "complete" else "partial" if history_available else "blocked",
        f"{_integer(history_summary.get('observations')):,} backend state observations and {_integer(history_summary.get('state_changes')):,} changes between retained snapshots. Initial observations are distinct from changes.",
        "Sampling can hide intermediate changes. Recorded calculations/reset intentions do not prove successful persistence or a physical fault.", "")
    explicit_reasons = _integer(history_summary.get("explicit_reason_changes"))
    criterion_evidence = _integer(history_summary.get("recorded_criterion_result_changes"))
    policy_comparisons = _integer(history_summary.get("confirmed_template_comparison_changes"))
    policy_confirmed = history.get("criteria_policy", {}).get("historical_policy_confirmed") is True
    replay_available = history.get("consecutive_replay", {}).get("available") is True
    replay_targets = [row for row in history.get("state_changes", []) if row.get("current_status") in {"WARNING", "ERROR"}]
    replay_counts = {status: sum(row.get("evidence", {}).get("replay", {}).get("status") == status for row in replay_targets) for status in ("likely", "possible", "unresolved")}
    replay_evidence = (f" Consecutive replay of WARNING/ERROR changes: {replay_counts['likely']:,} with likely contributors, {replay_counts['possible']:,} with possible contributors, {replay_counts['unresolved']:,} unresolved. Counts are modeled from retained updates, not saved runtime counters." if replay_available else "")
    add("recorded_health_causes", "Recorded cause for each health-state change",
        "partial" if explicit_reasons or criterion_evidence or policy_comparisons or replay_available and replay_targets else "blocked",
        f"{explicit_reasons:,} retained changes have an explicit logged reason; {criterion_evidence:,} have correlated recorded criterion evidence; {policy_comparisons:,} have confirmed-policy comparisons. Criterion evidence and comparisons remain separate from explicit aggregate causes." + replay_evidence,
        ("Historical policy enabled flags and bounds are confirmed for this saved window. Previous per-device criterion state and occurrence counters remain unknown; retained criterion results support review without proving the unique aggregate cause." + (" Replay estimates depend on continuity assumptions; sampling and missing checks can hide counter resets or retained assignment faults." if replay_available else "")
         if policy_confirmed else "Historical policy is not confirmed for this window. Prior criterion state and occurrence counters are not preserved; current rules and nearby measurements cannot reconstruct an exact historical cause."), "")
    add("weekly_sections", "Weekly report: connectivity, peripherals, time saved and actions", "partial" if count else "blocked",
        "The local report presents connection evidence, peripheral observations, recommended checks, and an explicit unavailable-savings assessment.",
        "Validated business-hour impact, savings and stakeholder review remain outstanding. A local dashboard is not evidence of report delivery or customer adoption.", NOTION_URL)
    add("engagement", "MVP report engagement measurements", "blocked",
        "Device telemetry contains no email clicks, Portal visits, Helpdesk workflow outcomes or customer feedback.",
        "Agree on engagement measurements and instrument report delivery and Portal interactions separately.", NOTION_URL)
    add("helpdesk_phase_two", "Helpdesk integration after the weekly-report pilot", "not_applicable",
        "The meeting defers repair-workflow integration until the customer finds the weekly report useful.",
        "Later phase; not a blocker for the initial device-data research package.", NOTION_URL)
    add("availability_date", "Respond with the data availability date", "partial",
        f"Local export status: {manifest.get('status', 'unknown')}; last manifest update: {manifest.get('updated_at_utc', 'unknown')}.",
        "The local data exists, but a delivery-date response to the ticket/PM and the complete two-group static/dynamic package are not recorded here.")
    return rows

