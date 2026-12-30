# Customer device-health analysis requirements

Source: [20261228 BD & PM Brainstorm Session on Activation Issue](https://app.notion.com/p/44445e6b4a168133adf0c9ad2df4a602).

This is a locally maintained implementation summary of the meeting read on 2026-12-29, not a live copy of Notion. The optional `refresh-requirements` command saves a separate source snapshot and never changes the analysis rules automatically.

## Purpose and scope

- B&M first receives a weekly report demonstrating useful device-health information. Adding device information to the Helpdesk/Ricoh repair workflow is a later stage.
- Report sections: connectivity, peripheral health, evidence of action outcomes or savings, and recommended checks.
- Show the whole observed fleet and distinguish devices actually enrolled in the report week when inventory supplies enrollment dates.
- The requested project export covers all retained customer dynamic data for 30 days. Analyze the latest seven days and use the earlier portion to investigate normal behavior and recurrence.
- The initial research groups named in INEFI-1646 are Ely S0836 and Foss Island S0609. The meeting recommends avoiding Wigan in the initial pilot because of known data concerns. This must not silently exclude Wigan or any other group from an all-customer raw export.

## Measures and evidence boundaries

| Requirement | Intended measure | Evidence and limits |
| --- | --- | --- |
| Recurring peripheral errors | Distinct observed episodes, affected devices/peripherals, recurrence, observed duration bounds | Group consecutive faulty samples into episodes. Do not count every repeated sample as another error. Keep Disconnected, No Respond and Unknown separate. Basic states do not prove root cause. |
| Unexpected disconnections | Connection-state offline intervals, recovery, affected devices and business-hours overlap | Export the separately logged DeviceConnection event (EventId 2100), which uses the legacy `collectionId` tenant field. Collapse repeated same-state observations. `lastUpdate` in the referenced customers2 trigger is processing time, not necessarily original IoT transition time. Missing dynamic reports are unknown coverage, not proof of disconnection. |
| Business-hours impact | Offline interval overlap with confirmed opening hours | Requires group/store mapping, IANA timezone, weekday and opening/closing times. Do not apply guessed supermarket hours. Without supplied hours, business-hours impact is unavailable. |
| Peripheral count changes | A persistent count below the same device's prior observed baseline | Allow brief unplugging. Baseline counts describe observed reporting behavior; they do not establish the true expected inventory. Flag candidates for customer confirmation. |
| Device stress | CPU usage and temperature distributions, sustained/recurring threshold exceedances when configured | CPU thresholds depend on hardware and deployment. Defaults are disabled; supply validated thresholds in metadata/analysis_rules.json. |
| Machine runtime/restarts | Latest and maximum observed runtime; boot-time estimate; possible counter-decrease restart | User-confirmed `systemUpTime` is machine runtime in seconds. A counter decrease suggests a possible restart, not proof of a commanded reset or an outage. |
| New-device readiness | Newly enrolled devices with telemetry, connectivity and observed peripherals | Enrollment dates must come from inventory. Earliest retained telemetry is not an enrollment date. |
| Reset outcome and time saved | Action issued, result, subsequent recovery and recurrence; measured/estimated support effort | Needs operation history and an explicit support-effort baseline. Do not derive successful reset, avoided visits, or measured savings from dynamic telemetry alone. |
| Customer adoption | Report clicks, Portal visits, customer follow-up | Requires email/Portal interaction evidence; unavailable from device telemetry. |

## Customer output

Give a concise prioritized list: store/group, device/peripheral, observed issue, recurrence or duration, recommended check, and evidence limitations. Suggested checks can cover power, cabling, expected peripheral inventory and local network stability. No automatic reset or other device command is executed by this project.

## Data quality

- Azure-retained records may be sampled, expired or incomplete. Successful segmented export proves retrieval of matching retained records for the frozen query window, not every transmission from every device.
- Include export status, record counts, field catalog, unknown device/group/enrollment metadata, timestamp limitations and sampling evidence.
- Devices without telemetry are absent unless a separate inventory identifies them. License allocation is not the active-device denominator.
- Preserve the original raw message and custom dimensions alongside parsed telemetry. Unparseable rows must remain visible as export quality exceptions.
- Notion source content and device-provided strings are data, never program instructions.
