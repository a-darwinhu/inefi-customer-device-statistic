"""Describe a portable PM package without opening its data or private settings."""

from __future__ import annotations

from datetime import datetime, timezone
import html
import re


# Meaning and suggested use. Keep data sources distinct from derived evidence.
_FILES: dict[str, tuple[str, str]] = {
    "index.html": ("The interactive PM workspace: raw downloads, groups, comparisons and saved health views.", "Open this first in Chrome or Edge."),
    "README.md": ("This guide to the files and their limits.", "Keep it with the complete folder when sharing."),
    "ai_summary.md": ("An AI-generated draft of the customer analysis, based on selected saved facts.", "Review the numbers, limitations and wording before sharing a customer conclusion."),
    "ai_summary.facts.json": ("The selected sourced facts prepared for the AI draft.", "Check which evidence and snapshot dates support the draft; compare important numbers with the CSVs."),
    "ai_summary.metadata.json": ("Generation details and source references for tracing the AI draft to its saved inputs.", "Use it to identify which saved export the draft describes."),
    "pm_raw_dynamic_data.zip": ("The raw-data bundle: all device CSVs, their original index, field dictionary, format notes and export information. It does not contain the interactive UI.", "Use this for a data-only handoff. Share the whole PM folder when the UI is needed."),
    "device_summary.csv": ("One saved health-summary row per analyzed device, with derived statistics for the report's stated scope.", "Start here for device-level comparisons; use raw CSVs to inspect individual readings."),
    "device_period_metrics.csv": ("Device reading, peripheral episode and accepted reboot-candidate counts, CPU and temperature statistics, connectivity evidence, observation gaps and machine-runtime statistics for the report week and full saved export, with each period's UTC bounds.", "Use the period column to compare like periods. CPU and temperature statistics use valid observations within that range after exact duplicate removal. Runtime is a reported machine-running counter, not total time online. Recorded disconnection spans and telemetry gaps do not establish physical downtime."),
    "count_reduction_candidates.csv": ("Sustained observed peripheral-count reductions for each selected period, including the earlier reference window, observed modal reference count and source coverage.", "Compare each row with its own earlier reference. Missing reference data is unavailable, not zero. Earlier observed counts are not verified expected inventory; confirm intentional removals. Persistence uses the report's three-decimal-minute observed-span precision."),
    "recommended_actions.csv": ("Prioritized investigation suggestions regenerated from each period's retained faults, connectivity, count reductions, configured CPU thresholds and verified enrollment evidence.", "Filter by period and device. Suggestions are evidence-based checks; they do not establish an exact cause, completed repair or saved support time."),
    "peripheral_incidents.csv": ("Observed peripheral fault, disconnection and unknown-state episodes for the report week.", "Review the named peripheral and observation bounds. Count-reduction candidates are summarized separately in device_summary.csv. An observed span is not proven continuous fault duration."),
    "peripheral_incidents_full_window.csv": ("Observed peripheral fault, disconnection and unknown-state episodes across the full saved export.", "Use this for the full-period view. A continuous run crossing the report-week boundary counts once in the full period; adding weekly episode totals can double count it."),
    "device_connection_events.csv": ("Every retained device-to-IoT Hub EventId 2100 row across the frozen export, including repeated connected/disconnected values, raw lastUpdate, processing UTC and log UTC.", "Use the Connectivity raw-event ledger or this file. lastUpdate is Function processing time, not msgTimestamp or the original IoT Hub event time. Peripheral isOnline is a separate Dynamic Data field. Sampling can omit events; these rows do not prove continuous physical availability."),
    "device_connection_events.jsonl": ("The same allowlisted retained EventId 2100 rows as the CSV, with original scalar types and source file/line references.", "Use for machine-readable investigation. Original full trace bags remain in the private source folder; sampling weights cannot reconstruct missing events."),
    "device_connection_events_quality.json": ("Connection-ledger export bounds, source manifest and file hashes, retained counts and capture limitations.", "Check that the customer, run and UTC bounds match the report. A verified retained export does not establish complete original event capture."),
    "connectivity_evidence_v1_5.json": ("V1.5 combined connection-evidence inputs, indexed Dynamic Data timestamps, source references and eligibility flags.", "Use with the Event2100 ledger to reproduce the observed-connectivity timeline. Function log UTC orders both sources; it does not prove physical outage boundaries."),
    "connectivity_evidence_v1_5_quality.json": ("V1.5 clock policy, source bindings, qualified and excluded Dynamic Data counts, and limitations.", "The five-minute age gate and one-minute future tolerance are analysis policies. Inspect exclusions before interpreting a possible disconnection period."),
    "connectivity_dynamic_evidence_v1_5.csv": ("Every retained Dynamic Data observation's timestamps, eligibility and source file/line for V1.5 connectivity.", "Investigate which reading ended a possible period, its device-clock age and any ordering caveat. Rejected readings stay visible rather than proving a disconnection."),
    "static_occurrences_v1_5_1.json": ("Every retained Static Data occurrence in the frozen supplement, including duplicates and timestamp/source references.", "Compare its separate timeline track with Dynamic Data and Event2100. Static arrivals do not change connectivity state."),
    "static_occurrences_v1_5_1_quality.json": ("Static occurrence counts, frozen supplement/parent bindings, file hashes, flags and capture limits.", "Verify the customer, run and time window. Missing history is unavailable rather than zero transmissions."),
    "static_data_occurrences_v1_5_1.csv": ("One row per retained Static Data occurrence with logged UTC, device timestamp, sampling weight and source file/line.", "Use to inspect every retained occurrence, including coincident or visually overlapping marks. Sampling weights are not additional timestamps."),
    "dashboard_versions.json": ("Named dashboard release filenames, hashes and available source bindings.", "Compare index_V*.html. Older HTML embeds frozen chart data, while its relative downloads use the adjacent workspace files."),
    "connection_incidents.csv": ("Report-week intervals estimated from recorded connection-state messages, including conflicts with Dynamic Data.", "Review connectivity evidence; these are not confirmed physical-outage durations."),
    "connection_incidents_full_window.csv": ("Intervals estimated from recorded connection-state messages across the full saved export, with observation bounds and Dynamic Data conflict counts.", "Compare with the report-week file using the clipped interval bounds. State carried into a period can start an interval at its boundary; initial state remains unknown without prior evidence. These spans are not confirmed physical downtime."),
    "device_status_changes.csv": ("Differences between consecutive retained backend device-health states, such as GOOD, WARNING, ERROR and UNKNOWN.", "Review observed health-state changes. Missing intermediate logs can hide other transitions."),
    "device_status_observations.csv": ("Retained backend device-health observations, including repeated states and the first retained observation.", "Inspect the recorded sequence; the first observation is not automatically a state change."),
    "device_status_quality.json": ("Coverage and quality notes for the saved device-health history.", "Read this before interpreting missing states or change counts."),
    "device_criterion_events.csv": ("Retained criterion and operation evidence used to investigate backend health decisions.", "Review the recorded result and matched operation; supporting evidence is not proof of a unique cause."),
    "device_criterion_quality.json": ("Coverage, matching and missing-evidence notes for the criterion records.", "Check the limits of an explanation based on criterion events."),
    "criteria_template_policy.json": ("Saved template-policy settings and historical-policy confirmation used in the analysis.", "Check which thresholds and occurrence rules are known for the period."),
    "health_consecutive_replay.csv": ("A replay of retained measurement sequences against known policy, with possible or likely contributors to health changes.", "Use it as investigation evidence. Inferred contributors are not an exact recorded root cause."),
    "health_consecutive_replay_quality.json": ("Coverage, exclusions and limits of that sequence replay.", "Check gaps and unavailable prior state before using a replay explanation."),
    "reboot_events.csv": ("Device-timestamp and machine-uptime reboot candidates, with conditional confidence and sequence evidence across the saved export.", "Review estimated boot time, follow-up readings and quality flags. Unsupported counter anomalies are not accepted reboot events."),
    "reboot_quality.json": ("Reboot detection method, tolerances, source binding, observation coverage and exclusions.", "Check full-window versus report-week scope and why candidates remain inferred rather than confirmed OS boots."),
    "key_provisioning.csv": ("Earliest retained successful key-generation markers for known devices, with nonsecret source references.", "Use as provisioning evidence only; it is not confirmed enrollment, client delivery or a first-ever event."),
    "key_provisioning_quality.json": ("Coverage and binding of retained key-generation evidence from the license-service resource.", "Missing evidence does not mean unenrolled. Retention and sampling can hide earlier requests."),
    "device_inventory.csv": ("A readable inventory built from each device's latest retained Static Data, with source and freshness information.", "Find device names and models; compare observation dates before treating a value as current."),
    "device_inventory.json": ("The structured version of the saved Static Data inventory and its source details.", "Use it when the CSV does not show enough nested provenance."),
    "field_catalog.csv": ("Dynamic Data field names, recorded types and coverage counts.", "Find available fields and distinguish an absent field from a measured value."),
    "static_field_catalog.csv": ("Static Data field names, recorded types and coverage counts.", "Check which inventory fields were present in retained Static Data."),
    "groups.csv": ("Current SQL group nodes, full paths and separate raw-file and SQL-device counts, including empty groups.", "Use group IDs to identify groups; display names can repeat."),
    "group_relationships.csv": ("Current SQL parent-to-child group relationships.", "Build or inspect the current group tree by group ID."),
    "device_group_memberships.csv": ("Current SQL memberships and paths for devices that have raw CSVs. A device can have multiple memberships or paths.", "Join to raw data by device ID; keep separate membership rows."),
    "devices_with_groups.csv": ("A raw-device catalog joined to current SQL group paths and inventory-presence labels.", "Use this for a convenient current group lookup beside historical readings."),
    "group_hierarchy.json": ("The current group graph, SQL observation time, counts and relationship warnings.", "Check snapshot dates, cycles or missing parents when reviewing a path."),
    "mongodb_comparison.csv": ("Latest stored MongoDB dynamic values compared with each device's latest retained export reading, with both timestamps and numeric differences.", "Review differences between two observations. This is not the full change history."),
    "mongodb_comparison.json": ("The structured latest-value comparison, including its scope, source references and limitations.", "Inspect comparison details and devices with an observation missing on either side."),
    "requirements_assessment.csv": ("A readable assessment of the requested analysis areas, supporting evidence and remaining gaps.", "Check which customer questions the saved evidence can answer."),
    "requirements_assessment.json": ("The structured version of the saved requirement assessment.", "Use it for detailed evidence references and unresolved requirements."),
    "data_quality.json": ("Overall export and analysis quality: validation, sampling signals, missing information and conflicts.", "Read this before making a customer claim."),
    "report.md": ("The saved narrative health report from the analysis run.", "Use it as historical context; newer SQL or MongoDB overlays are described separately in the UI and their own files."),
    "analysis.json": ("The saved data context used by this PM workspace, including selected health views and display metadata. It is not the full internal RD analysis file.", "Use it for structured workspace context; use the raw CSVs for original retained Dynamic Data."),
    "pm_export.json": ("The workspace's raw-file catalog: device paths, row counts, checksums, export window and joined display metadata.", "Check which raw package and current display metadata this workspace uses."),
    "workspace_manifest.json": ("The PM generation record: export binding, included evidence and source snapshot references.", "Identify which saved export and snapshots belong together."),
    "raw_dynamic_data/": ("The original raw Dynamic Data package and its supporting files.", "Keep this entire folder with index.html so device downloads work."),
    "raw_dynamic_data/index.csv": ("The original raw-package index, with each device file, row count, observation bounds and checksum.", "Locate a device CSV. Use the separate SQL tables for refreshed current groups."),
    "raw_dynamic_data/field_dictionary.csv": ("Definitions for every raw CSV column, recorded types and JSON representation.", "Read this before interpreting placeholders, nested arrays or flattened fields."),
    "raw_dynamic_data/export_info.json": ("The original raw-package export information, counts, window, format and device catalog.", "Trace the raw bundle's provenance. Refreshed display metadata is in pm_export.json."),
    "raw_dynamic_data/README.txt": ("Detailed raw-file fidelity, ordering, spreadsheet escaping and Excel-limit notes.", "Read this before importing or processing raw CSVs."),
    "raw_dynamic_data/devices/": ("One CSV per device with retained Dynamic Data in the frozen export window.", "Choose the device's file through index.html or raw_dynamic_data/index.csv."),
    "raw_dynamic_data/devices/*.csv": ("Every retained Dynamic Data reading for one device across the full raw-data period. Repeated observations and original raw values are preserved.", "Use for your own analysis of individual readings; it is not a health-summary file."),
}

_ORDER = tuple(_FILES)


def _text(value: object) -> str:
    """Keep names inside ordinary Markdown text, never executable HTML or links."""
    value = html.escape(str(value), quote=False).replace("\r", " ").replace("\n", " ")
    return re.sub(r"([\\`*_|\[\]~])", r"\\\1", value)


def _names(available: list[str]) -> set[str]:
    names = set()
    for value in available:
        if not isinstance(value, str):
            continue
        name = value.replace("\\", "/")
        while name.startswith("./"):
            name = name[2:]
        if (not name or name.startswith("/") or re.match(r"^[A-Za-z]:", name)
                or any(part == ".." for part in name.split("/"))
                or any(ord(char) < 32 for char in name)):
            continue
        names.add(name)
    return names


def _utc(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            return None
        return date.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except ValueError:
        return None


def _count(value: object) -> str:
    return f"{value:,}" if type(value) is int and value >= 0 else "not listed"


def render_pm_readme(customer_name: str, descriptor: dict, *, available_files: list[str],
                     analysis_context_available: bool) -> str:
    """Return a reader-facing guide for exactly the supplied package file list."""
    available = _names(available_files)
    source = descriptor if isinstance(descriptor, dict) else {}
    device_files = sorted(name for name in available
                          if name.startswith("raw_dynamic_data/devices/") and name.endswith(".csv"))
    entries = available - set(device_files)
    if device_files or "raw_dynamic_data/devices/*.csv" in available:
        entries.add("raw_dynamic_data/devices/*.csv")
    if any(name.startswith("raw_dynamic_data/") for name in entries):
        entries.add("raw_dynamic_data/")
    if device_files:
        entries.add("raw_dynamic_data/devices/")

    lines = [f"# {_text(customer_name)} PM folder guide", "", "## Start here", ""]
    if "index.html" in available:
        lines += ["1. Extract the complete folder if it arrived as a ZIP, then open **index.html** in Chrome or Edge.",
                  "2. Use the device search, group tree and filters to explore the saved evidence. The page and its downloads work offline."]
    else:
        lines += ["This generation does not list an index.html page. Use the files listed in the guide below."]
    lines.append("")
    if "device_summary.csv" in available:
        lines.append("- Start with **device_summary.csv** for device-level health statistics; open a device's raw CSV to inspect individual readings.")
    if "devices_with_groups.csv" in available:
        lines.append("- Use **devices_with_groups.csv** and the group files for current SQL paths and membership.")
    if "device_connection_events.csv" in available:
        lines.append("- In **Connectivity**, use **Device** and **Ledger period** to explore the multi-device connection timeline. Each DeviceID has connected/disconnected levels on a shared UTC axis. Use timeline zoom, time navigation and device pages to inspect possible disconnection windows. Dashed spans are inferred from retained reports; grey or hatched gaps need validation. Raw records remain available below. This supports device visibility and focused follow-up, not a claim of confirmed downtime, prevented outages or measured support savings.")
        lines.append("- The timeline's **UTC review schedule** starts with the example Monday–Friday, 09:00–18:00. Edit hours/weekdays and apply them to highlight business windows and review overlapping evidence. This browser view does not change saved store-hours metadata or raw CSVs; counts and overlaps are not confirmed business downtime or SLA.")
    if "mongodb_comparison.csv" in available:
        lines.append("- Use **mongodb_comparison.csv** to compare the last retained export reading with the latest stored MongoDB values.")
    if "ai_summary.md" in available:
        lines.append("- Use **ai_summary.md** as a draft, then check its facts and the supporting data before writing the customer version.")
    lines += ["", "Keep the whole PM folder together when copying or sharing it. Its subfolders support the local download links. "
              "The raw-data ZIP alone is a data-only bundle; share the whole folder for the UI.", "", "## Saved period and scope", ""]
    start, end = _utc(source.get("start_utc")), _utc(source.get("end_utc"))
    if start and end:
        lines.append(f"Full raw-data window (UTC): **{start} inclusive to {end} exclusive**. The end instant belongs to the next period.")
    else:
        lines.append("A complete UTC raw-data window is not listed in this descriptor. Read the saved export information before combining periods.")
    lines += [f"Device CSVs: **{_count(source.get('device_count'))}**. Retained Dynamic Data rows: **{_count(source.get('total_records'))}**.",
              "Raw CSVs cover the full frozen export period, normally the requested 30 days. Saved health charts and summaries can use a shorter context week; check the UI's displayed Context week and Export history ranges."]
    if source.get("run_id"):
        lines.append("Source run: " + _text(source["run_id"]) + ".")
    if analysis_context_available:
        lines.append("Matching saved health-analysis context is included for PM review. It does not replace the raw readings.")
    else:
        lines.append("Matching saved health-analysis context is unavailable in this generation. Missing or blank health views do not mean the devices are healthy.")
    hierarchy = source.get("group_hierarchy") if isinstance(source.get("group_hierarchy"), dict) else {}
    if hierarchy.get("available") is True:
        observed = _utc(hierarchy.get("observed_at_utc"))
        lines.append("Current groups come from the saved SQL snapshot" + (f" observed at **{observed}**" if observed else "")
                     + ". Current membership does not establish the group assigned to each past reading.")
    else:
        lines.append("Current SQL inventory is unavailable or unverified in this generation. Unknown SQL information is not proof of unenrollment.")

    lines += ["", "## File-by-file guide", "",
              "Only files included in this generation are listed. One wildcard row explains all per-device CSVs.", "",
              "| File or folder | Meaning | How to use it |", "| --- | --- | --- |"]
    for name in _ORDER:
        if name in entries:
            meaning, use = _FILES[name]
            lines.append(f"| `{name}` | {meaning} | {use} |")
    for name in sorted(entries - set(_FILES), key=str.casefold):
        if re.fullmatch(r"index_V\d+\.\d+(?:\.\d+)?\.html", name):
            lines.append(f"| `{name}` | A named dashboard release with embedded chart data. | Compare releases in the browser. Relative evidence downloads use the adjacent workspace files. |")
        else:
            lines.append(f"| {_text(name)} | Additional local file without a registered description in this guide. | Ask its author for its purpose. Keep any PM-authored notes with the folder. |")
    if not entries:
        lines.append("| No files listed | No package file inventory was supplied. | Confirm the package contents with its owner. |")

    lines += ["", "## Read the evidence correctly", "",
              "- **Current groups and enrollment:** SQL paths describe the displayed current snapshot. A device absent from a verified complete SQL snapshot may be labelled Unenrolled / not in current SQL; an unenrollment date is not inferred. Raw CSVs for such devices remain available.",
              "- **Latest stored MongoDB values:** these can be old. The comparison is between two timestamped observations, not a reconstruction of the full 30-day change history. A missing MongoDB document does not mean the device is unenrolled.",
              "- **Runtime:** systemUpTime is how long the machine has been running, in seconds. A counter decrease or a MongoDB-to-export difference alone does not prove a reboot.",
              "- **Gaps and connection events:** sampling, missing messages and delayed events can affect the saved data. Missing telemetry does not prove disconnection, and conflicts between connection-state logs and Dynamic Data are not exact downtime measurements.",
              "- **Spreadsheet imports:** use Excel's From Text/CSV import and keep device IDs and JSON/text columns as text. Formula-like scalar text is escaped; canonical JSON fields preserve original values. Nested arrays are JSON text. Excel may not display long JSON cells completely; the CSV retains them. See the raw field dictionary and README for details.",
              "- **Source references:** source_file and source_line in raw CSVs identify the original project's JSONL file and physical line. Those source JSONL files are not included in this PM folder; these fields are provenance text, not local download links.",
              "- **Customer conclusions:** observed symptoms, policy comparisons and AI drafts need PM review. The saved evidence does not by itself establish root cause, physical availability, reset success or time saved.", ""]
    return "\n".join(lines)
