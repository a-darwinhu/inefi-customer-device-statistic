# inefi-customer-device-statistic

Export a customer's retained Application Insights telemetry in resumable segments, then produce a local weekly device-health report. Change customer settings to reuse the same project for another customer. No device commands, Notion writes, email or automatic external publishing are performed.

Python 3.11 or later is required. Export and core analysis use the Python standard library. The optional business-hours calculation uses IANA timezone data; `requirements.txt` supplies `tzdata` for Windows installations without a timezone database.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\Activate.ps1
```

The local virtual environment is already created. If PowerShell prevents activation, use `.\.venv\Scripts\python.exe` in place of `python` in the commands below.

## Private configuration

Copy `settings_example.py` to `settings_local.py` if the private file does not already exist. Do not overwrite an existing private file. Every setting must be a quoted string, including numeric options; Python `#` comments are supported. A blank local string reads the same-named environment variable. Credentials belong in `settings_local.py` or the environment, never in the tracked example.

The private file is ignored by Git, along with every generated customer directory. Inspect `git status` before committing changes. The provided local file selects customer `ricohbm`; the tracked example has blank customer and credential fields.

| Setting | Purpose |
| --- | --- |
| `CUSTOMER_IDENTITY` | Telemetry tenant identity, for example the known Ricoh B&M identity. This is not SQL CustomerId 195. |
| `CUSTOMER_NAME` | Safe folder name for this customer. Output is written directly below this project in that folder. |
| `SUB`, `TENANT_ID` | Azure subscription and tenant for authentication/resource discovery. |
| `APP_REGISTRATION_CLIENT_ID`, `APP_REGISTRATION_CLIENT_SECRET` | Service principal with read access to the target Application Insights resource. The default authentication mode requires the secret. |
| `AUTH_MODE` | `client-secret` by default. Use `azure-cli` explicitly to use an existing `az login` identity. An empty secret never silently switches identities. |
| `APP_INSIGHTS_APP_ID` | Application Insights application ID. This is a different value from the app-registration client ID. |
| `APP_INSIGHTS_RESOURCE_NAME` | Used with subscription discovery when the Application Insights app ID is blank. The local Ricoh B&M setup was verified against `FLYPRDVIPFUN001`; the sandbox resource had no matching customer records. |
| `EXPORT_DAYS`, `EXPORT_SLICE_HOURS` | Default rolling range of 30 days, initially divided into six-hour slices. |
| `EXPORT_MIN_SLICE_SECONDS`, `EXPORT_MAX_ROWS` | Adaptive subdivision floor and conservative per-response row budget. |
| `HTTP_TIMEOUT_SECONDS` | Per-request timeout. Transient errors are retried; repeated timeout/size/partial-result failures trigger smaller slices. |
| `NOTION_API_TOKEN`, `NOTION_REQUIREMENTS_PAGE_ID` | Optional read-only refresh of the source meeting into local metadata. |
| `ANTHROPIC_MODEL`, `ANTHROPIC_API_KEY`, `ANTHROPIC_WORKSPACE_ID` | Optional aggregate-only AI summary. No model is chosen automatically. A provided workspace ID is sent using the supported workspace header; key/workspace permissions still apply. |
| `SQL_CONNECTION_STRING` | Private ODBC or common Azure SQL/ADO.NET connection string. Takes priority over the separate SQL server/database/login fields. |
| `SQL_SERVER`, `SQL_DATABASE`, `SQL_USERNAME`, `SQL_PASSWORD` | Alternative settings for a read-only SQL login. Leave blank when using the connection string. |
| `SQL_AUTH_MODE`, `SQL_ODBC_DRIVER`, `SQL_PORT`, `SQL_TIMEOUT_SECONDS` | SQL login, existing Entra service principal, or Windows authentication; installed ODBC driver and bounded timeouts. The local machine uses installed Driver 17. |
| `MONGODB_CONNECTION_STRING`, `MONGODB_DATABASE`, `MONGODB_COLLECTION`, `MONGODB_TIMEOUT_SECONDS` | Optional read-only MongoDB latest-snapshot comparison. Blank database uses `contents`; blank collection uses the SQL-verified customer name. The bounded timeout defaults to 30 seconds. |

Run commands from this directory:

```powershell
python main.py init
python main.py check
python main.py check --live
```

`check` validates configuration without contacting Azure; `check --live` runs a small read-only query. If using Azure CLI, first choose `AUTH_MODE = "azure-cli"` and log in to the intended tenant yourself. The service principal's reader permission must cover the resource being queried. Successful configuration validation alone does not prove live access.

## Export and analyze

```powershell
# Export the frozen rolling 30-day window, then analyze it locally.
python main.py run

# Or export each source and analyze separately.
python main.py export --days 30 --slice-hours 6
python main.py export-static --slice-hours 24
python main.py export-status --slice-hours 24
python main.py export-criteria --slice-hours 24
python main.py analyze

# Build the separate PM workspace from existing downloaded data (no Azure calls).
python main.py export-csv

# Refresh PM metadata/UI after analysis, preserving existing raw CSVs and ZIP.
python main.py refresh-pm

# Refresh the portable RD report and current-inventory sidecars offline.
python main.py refresh-publish

# Override the customer for a single invocation without editing settings.
python main.py init --customer-identity "TARGET_IDENTITY" --customer-name "TARGET_NAME"
python main.py run --customer-identity "TARGET_IDENTITY" --customer-name "TARGET_NAME"

# A reproducible UTC range, inclusive start and exclusive end.
python main.py export --start "2026-11-29T00:00:00Z" --end "2026-12-29T00:00:00Z"

# Display the generated telemetry KQL without executing it.
python main.py query --days 30
```

An export freezes its start/end timestamps in the manifest. Re-running the same customer resumes that window and verifies completed files rather than silently shifting the end time. Start a fresh rolling window explicitly with `--new-window`; the previous manifest is archived and prior raw files remain in their run-specific folders. Exported data from different customers is kept separate.

A per-customer `.export.lock` prevents overlapping exports to the same manifest. After a forced crash, verify that no export process is still running before removing a stale lock.

The exporter retrieves telemetry EventId 11005 for the requested customer and exports dynamic `DataType`/`dataType = 1`, preserving the source message and dimensions. Other parsed data types are counted separately; unclassified records are retained for review. It also exports the separate connection EventId 2100 using the legacy `collectionId` tenant field. Each segment is checked against server-side counts. Oversized, truncated, partial or timed-out responses are divided recursively; a segment that still fails at the minimum interval fails visibly instead of being marked complete.

The project does not guarantee every device transmission. Ingestion sampling, retention, ingestion delay and missing messages can affect stored data before an export runs. `itemCount` is a sampling signal, not a reconstruction of missing payloads. Inspect the manifest and data-quality report before calling an export complete.

`DataType = 0` is Static Data; `DataType = 1` is Dynamic Data. `run` includes both. `export-static` adds all retained static snapshots for the existing frozen window without downloading Dynamic Data again. It reconstructs the structured payload chunks, checks each window against server-side counts, and subdivides 24-hour queries when necessary. The separate static manifest is bound to the main run and Application Insights resource. Confirmed reporting cadence is hourly for static snapshots and every five minutes for dynamic snapshots; sampling can reduce retained observations.

The generated device inventory uses the latest server-logged static snapshot per device: `machineName`/`MachineName` supplies device name and `productName`/`ProductName` supplies model. It records source file, line, field and observation time. Snapshot age is measured at the frozen export end, with observations older than one expected hourly interval flagged for freshness review. This is not a device-health conclusion. Portal group and true enrollment date are unavailable in the verified agent static schema; they remain blank unless confirmed metadata supplies them. First telemetry and OS installation dates are not enrollment dates.

`run` also exports recorded device-health states and their metric context, using the same frozen date window and a separate `status_manifest.json`. `export-status` can add this history to an existing export without downloading Dynamic Data again. Its initial 24-hour windows are subdivided when limits or timeouts occur. The status manifest is bound to the main run and Application Insights resource; old supplemental history is not reused after a different main run.

## Customer files

```text
<CUSTOMER_NAME>/
  export_manifest.json
  raw/<run_id>/              dynamic JSONL segments
  connection/<run_id>/       connection-state JSONL segments
  static/<run_id>/           all retained DataType 0 static snapshots
  static_manifest.json
  status/<run_id>/           recorded health-state sources and metric snapshots
  status_manifest.json
  criteria/<run_id>/         assignment/peripheral criterion support logs
  criteria_manifest.json
  unclassified/<run_id>/     retained parse/schema exceptions, if any
  manifests/                 archived export manifests
  queries/                   generated export KQL
  metadata/                  optional inventory, schedules, rules and Notion snapshot
  publish/
    report.md
    report.html
    analysis.json
    device_summary.csv
    device_period_metrics.csv
    count_reduction_candidates.csv
    recommended_actions.csv
    device_inventory.csv
    device_inventory.json
    static_field_catalog.csv
    peripheral_incidents.csv
    peripheral_incidents_full_window.csv
    connection_incidents.csv
    connection_incidents_full_window.csv
    data_quality.json
    field_catalog.csv
    requirements_assessment.json
    requirements_assessment.csv
    device_status_changes.csv
    device_status_observations.csv
    device_status_quality.json
    device_criterion_events.csv
    device_criterion_quality.json
    criteria_template_policy.json
    health_consecutive_replay.csv
    health_consecutive_replay_quality.json
    reboot_events.csv
    reboot_quality.json
    key_provisioning.csv
    key_provisioning_quality.json
```

The raw records preserve the original trace message and custom dimensions. The export manifest records slice boundaries, counts and completion state. Analysis reads completed manifest slices, compares the latest seven days with the earlier part of the export as a baseline, and publishes files locally.

The standalone HTML uses the local cost dashboard's navy navigation, cards and chart style. It includes fleet trends, peripheral evidence, workload/runtime views, searchable and sortable devices, device drilldowns, recorded health-status history, and an explicit requirements/data-quality assessment. No external scripts, fonts or data requests are needed to open it. Charts distinguish the report week from the historical baseline; unknown coverage remains a gap. Health-state history covers the full exported period and can be searched, filtered and paged; the complete CSV is downloadable.

The shared statistics-period selector switches dynamic reading counts, peripheral fault episodes, inferred reboot events, CPU usage and temperature statistics, connectivity evidence and machine-runtime statistics between the report week and full saved export. It displays the selected UTC bounds; the end is exclusive. The same period applies to those device columns, CPU/temperature charts, connectivity tables, rankings and evidence views. Other measurements retain their stated periods. The reading counts use the same exact-observation deduplication in both periods; they are not sums of the raw daily chart counts. Full-period peripheral episodes are grouped across the complete sequence, so a run crossing the report-week boundary counts once. Reboots are assigned by estimated boot time, with unsupported anomalies excluded from accepted-event totals.

CPU usage and temperature p95, maximum and valid-reading counts are calculated from each period's valid retained observations after exact duplicate removal. Fleet percentiles pool those observations across devices; they are not averages of device or daily percentiles. CPU daily series are recomputed for the selected period, including partial boundary days, instead of reusing the full calendar day's percentile. Missing or invalid readings remain unavailable and do not become zero. CPU temperature follows the existing per-reading maximum of valid CPU temperature sensors.

Connectivity is rebuilt for each selected period from the retained connection-state sequence. The last earlier event can seed the initial recorded state; without that evidence, time remains unknown until the first event. Intervals are clipped to the period, repeated states collapse, and conflicts count selected dynamic observations inside those bounds. Connection-event counts use the reported event timestamp when valid, otherwise the log timestamp. Known-state minutes describe retained event evidence, not physical availability. Missing or invalid business-hours metadata leaves the corresponding overlap unavailable. Fleet duration totals represent device-minutes and can exceed one period's wall-clock duration; unavailable device measures are not silently treated as zero.

Runtime statistics use valid machine `systemUpTime` values observed inside the selected period: the latest reading in log order, maximum reading, valid-reading count and observation timestamps. The boot estimate subtracts that reading's uptime from its device timestamp and remains unavailable if the device timestamp is missing. A counter can exceed the selected period's duration; it is not accumulated time online. Telemetry gaps longer than twice the configured cadence are counted separately, bounded by the selected period and any verified enrollment start. SQL registration dates do not supply that enrollment boundary.

`device_period_metrics.csv` contains both periods' per-device counts, CPU/temperature statistics, connectivity evidence, gaps and runtime statistics. `peripheral_incidents.csv` and `connection_incidents.csv` keep their report-week scopes; the corresponding `_full_window.csv` files provide full-period evidence. The selector changes the displayed view locally; it does not query Azure or rewrite the raw exports. Older saved analysis without both period calculations offers only the report-week view until `python main.py analyze` is run again. Full-period CPU, connectivity or runtime values stay unavailable when their period calculations are missing; weekly values are not reused as full-period results.

Peripheral count-reduction candidates and recommended actions also follow the selected period. The weekly reference remains the earlier portion of the saved export. The full-window reference comes from an independent earlier export, ending at the full-window start and using the same lookback length (at least seven days). A 30-day saved export therefore uses a 23-day earlier reference for each view. Run `python main.py sync-peripheral-reference` once to retrieve or resume that reference, then `python main.py analyze` and `python main.py refresh-pm`. Reference data is stored separately under `<CUSTOMER_NAME>/reference/pre_full_window`; the main 30-day export is preserved. Only this explicit synchronization command queries Azure; changing the dashboard selector stays offline.

Reference modal counts use valid peripheral arrays with unique device-local identifiers, the same observation deduplication as the analysis, and the smaller count on a frequency tie. A valid empty array means zero; missing arrays or missing identifiers are unavailable. Earlier modal counts remain observations rather than verified expected equipment. The dashboard shows the reference dates, sample count, mode share and missing-reference coverage. Unavailable reference data produces an unavailable candidate count, not a zero. Candidate persistence uses the existing observed span rounded to three decimal minutes before comparison with the configured threshold, and raw timestamps remain in the evidence.

`count_reduction_candidates.csv` carries selected-period episodes and their reference evidence; `recommended_actions.csv` carries the selected-period ranked investigation suggestions. Recommendations are regenerated from each period's observed peripheral faults, connection evidence, sustained count reductions, configured CPU threshold runs and verified enrollment records. They do not reuse the weekly action list in the full view or establish completed repairs, exact causes or support time saved. The original weekly summary and narrative remain available as saved evidence.

The HTML itself contains the dashboard's chart and status-change data. Share the `publish` folder together when recipients also need the adjacent CSV/JSON evidence downloads, including the full status-observation ledger.

## V1.5.1 Dynamic and Static Data occurrence tracks

The Connectivity chart adds distinct **Dynamic Data** and **Static Data** tracks beneath the Connected/Disconnected levels. Each visible device track draws every retained timestamp occurrence on the same Function log UTC axis. Exact coincident timestamps share a glyph with an explicit retained-row count; source rows are preserved. Dense marks can overlap at wide zoom. Select a track to inspect an actual timestamp and use Previous/Next occurrence to visit each group and its original source references. Both tracks are visible by default and can be toggled independently.

All retained Dynamic Data rows are shown, including stale or otherwise recovery-ineligible observations. Static Data comes from every verified row of the bound frozen supplement, rather than latest-only inventory. Static occurrences do not seed or close connectivity state; the V1.5 connection-evidence rule is unchanged. Markers follow device/search filters, timeline window/zoom and the UTC review view. Observed occurrences do not establish complete transmission capture.

New portable artifacts are `static_occurrences_v1_5_1.json`, `static_occurrences_v1_5_1_quality.json` and `static_data_occurrences_v1_5_1.csv`. Both workspaces publish `index_V1.5.1.html`, preserve V1.5/V1.4, and keep `index.html` as the latest entry point.

## V1.5 observed connectivity and version comparison

V1.5 combines retained EventId 2100 events with qualified Dynamic Data on a single **Function log UTC** timeline. A `false` event starts a **Possible disconnection period**. A later `true` event or eligible Dynamic Data reading ends it. Repeated `false` events retain the original start; silence never creates a disconnection. This is a receipt-based evidence model, not a reconstruction of exact physical outages or Table Storage history. SQL previous-state tuples remain diagnostic context and do not override its state boundaries.

Dynamic Data qualifies only with a valid, consistent device timestamp and a log-minus-device age between -60 and 300 seconds inclusive. These clock tolerances are explicit analysis policies, not verified device clock accuracy. Missing/invalid clocks, conflicting timestamps, excessive delay and excessive future time are excluded from recovery evidence and retained in the quality exports. A reading generated before the latest `false` event can still end a receipt-based period when logged, with an ordering caveat. Exact-time mixed connection evidence has ambiguous ordering.

The Connectivity timeline preserves raw Event2100 markers and shows Dynamic Data state-boundary evidence, source file/line, device timestamp and clock checks. Review schedules, week/full-window selection, zoom and device pagination remain available. Original connection incident/period-metric CSVs remain historical evidence; V1.5 inputs and qualification are exported separately as `connectivity_evidence_v1_5.json`, `connectivity_evidence_v1_5_quality.json` and `connectivity_dynamic_evidence_v1_5.csv`.

Both `publish` and `PM` contain `index_V1.4.html` and `index_V1.5.html` for comparison. `index.html` opens the latest build. Refreshes update the current named version together with `index.html`; older named versions are preserved, including across a PM rebuild. `dashboard_versions.json` records hashes and available source bindings. Older HTML keeps its embedded chart data, but relative evidence-download links use adjacent files and may reflect a later refresh. Keep the complete folder when sharing.

## V1.4 connection timeline (preserved release)

Connectivity includes a multi-device timeline with one DeviceID lane and connected/disconnected levels on a shared UTC axis. Select devices or search by name/group, then use the ledger period, timeline zoom (full range, seven days, 24 hours or six hours), time navigation and eight-device pages. The raw event table below has independent pagination.

The timeline reconstructs both Boolean values before applying display highlighting. Filtering the raw table to `false` therefore does not erase the `true` events needed to bound a candidate span. Repeated same-state reports share a visual run; original observations remain available as markers and raw records. Dashed carries are inferred, grey regions have no prior retained evidence, and hatching flags contradictions or overlapping saved Dynamic Data conflicts. Prior-window seeds and clipped/open-ended spans are labeled explicitly. The timeline uses log time; `lastUpdate` remains a separate Function processing timestamp.

For customer discussions, this demonstrates centralized device visibility and specific devices/time windows for follow-up. Confirmed actions and outcomes are needed to measure operational benefit; retained logs alone do not establish prevented outages, completed fixes or saved support time. The existing daily-count and single-device scatter charts have been replaced by this timeline.

The timeline also has an editable **UTC review schedule**, defaulting to the example Monday–Friday, 09:00–18:00. Apply different same-day hours or weekdays to highlight eligible windows, focus the display, count retained reports in those hours and inspect a selected span's schedule overlap. The schedule does not remove boundary events or rewrite raw records, stored opening-hours metadata or historical CSV values. It is a review assumption, not confirmed store hours or an availability/SLA calculation; the weekday rule does not infer public-holiday exceptions.

## PM raw data workspace

`export-csv` creates `<CUSTOMER_NAME>/PM/index.html` using the requested cost-dashboard `v2.3.1` visual style. This separate workspace starts with a searchable device-data catalog, individual raw CSV downloads and a download-all ZIP. It reuses the frozen local export and does not query Azure or change `publish`.

```text
<CUSTOMER_NAME>/PM/
  index.html                       offline PM UI
  README.md                        usage and interpretation notes
  pm_export.json                   current device CSV catalog
  workspace_manifest.json          source run and generation provenance
  pm_raw_dynamic_data.zip          all raw per-device CSVs and their definitions
  raw_dynamic_data/
    devices/<device>.csv            every retained Dynamic Data row for one device
    index.csv                      filenames, row counts and checksums
    field_dictionary.csv           column definitions and units
    export_info.json               frozen period and fidelity checks
    README.txt                     Excel import and raw-value notes
  *.csv / *.json / report.md        matching saved analysis evidence for reference
```

Each device CSV covers the full frozen export period, preserves repeated observations, and uses the same column layout. Payload objects have readable `dynamic.*` columns; arrays remain JSON text. Canonical payload/dimensions JSON and the logged message retain detail that flat columns cannot represent. Raw placeholders are preserved, including values excluded from derived health charts. `systemUpTime` is machine runtime in seconds.

Files use UTF-8 with BOM for Excel. Import with **Data > From Text/CSV** and keep identifiers/text columns as text to avoid automatic number/date conversion. Formula-like scalar text is escaped for spreadsheet safety; canonical JSON preserves original values. Long JSON cells may exceed Excel's display/import limits, so use a CSV/JSON reader for their complete contents. The field dictionary and raw-data README describe these rules.

PM can use the raw files in their own analysis and use the saved charts/history as context. These observations can be sampled and do not establish complete physical availability, root causes or measured savings. Missing store hours and enrollment metadata remain unavailable.

Keep the entire `PM` folder together for the UI and evidence links to work offline. The ZIP is a data-only bundle. A refreshed PM workspace is built in staging; previous PM generations are preserved under `manifests/PM-*`, and a failed build leaves the current workspace intact.

## Current SQL group paths and inventory

Fill `SQL_CONNECTION_STRING` in the ignored private settings file. ODBC strings with a driver and common Azure SQL/ADO.NET strings (`Server`, `Initial Catalog`, `User ID`, `Password`) are supported. A missing driver uses `SQL_ODBC_DRIVER`. Use a read-only database account, encryption, and certificate validation (`Encrypt=True;TrustServerCertificate=False`). Connection strings are never logged or copied to PM output. Use a raw Python string such as `r"..."` if the value contains backslashes. An Azure Monitoring Reader role does not itself grant SQL database access.

```powershell
# Import a new current SQL snapshot and update PM paths/tree/filters.
python main.py sync-sql

# Import only, without changing the PM workspace.
python main.py sync-sql --no-refresh-pm --no-refresh-publish

# Reapply the last saved snapshot offline, preserving raw CSVs and ZIP.
python main.py refresh-pm
```

The fixed, parameterized SELECT queries resolve the customer ID from `CUSTOMER_IDENTITY`, then read current `ViperNode` rows, memberships, `ViperGroup` nodes, and `ViperGroup2GroupRelationship` edges. All current SQL devices and empty groups are included in the snapshot. Inspect the generated `queries/sql_inventory_*.sql` files. The local snapshot is `metadata/sql_inventory.json`; older successful snapshots are archived under `metadata/sql_inventory_history`.

The PM group tree shows full paths, group-ID filters, optional descendants, and raw/SQL device counts. `groups.csv`, `group_relationships.csv`, `device_group_memberships.csv`, `devices_with_groups.csv` and `group_hierarchy.json` are separate current-inventory downloads. They can be joined to raw CSVs by device ID; the original historical raw CSVs and their ZIP are not rewritten during refresh.

Current membership is a snapshot at the displayed SQL observation time, not proof of the group assigned to each historical telemetry event. Multiple memberships and multiple hierarchy paths remain separate. Cycles, missing parents and ambiguous device IDs are reported rather than silently selecting a path.

Every raw-data device remains visible. A device absent from a verified complete current SQL snapshot is labeled **Unenrolled (not in current SQL)**, with an unknown unenrollment date. A missing, failed or invalid SQL import means **SQL inventory unavailable**, not unenrolled. A SQL-present device without a group is **unassigned**. Devices present in SQL but absent from the frozen raw export contribute to SQL counts; no raw CSV is invented for them.

## Latest MongoDB values

Fill the private MongoDB connection string, with an account limited to read access. The source function stores latest `staticData`, `dynamicData` and `deviceStatus` documents by device, using database `contents` and a collection named for the SQL-resolved customer. Override the database/collection only when the configured deployment uses another layout. TLS and certificate validation are required.

```powershell
# Requires a verified SQL inventory and the existing PM raw-data package.
python main.py sync-mongodb

# Save latest snapshots/comparison without changing PM output.
python main.py sync-mongodb --no-refresh-pm --no-refresh-publish
```

The query is restricted to the union of current SQL device IDs and verified PM raw-export device IDs, and to those three content types. It performs no writes, database enumeration or change-stream subscription. Private settings and full Mongo documents are excluded from the PM page. Latest raw BSON documents are preserved as Canonical Extended JSON in `metadata/mongodb_inventory.json`; successful snapshots have versioned local history.

`metadata/mongodb_comparison.csv` and `.json` compare the latest stored Dynamic Data with the last retained export observation for each device. PM receives a bound copy and a separate latest-values panel. CPU, peripheral counts and uptime may naturally differ between observations. `lastupdate` is a server update timestamp; an uptime decrease alone is not proof of a reboot. Missing Mongo documents do not mean unenrolled, and older Mongo values do not override SQL enrollment or group membership.

These documents do not reconstruct the complete 30-day change history. Future snapshots can establish differences between captured values, while event-by-event history requires retained historical records. `sync-sql` and `refresh-pm` make no MongoDB query. Changing the SQL snapshot or export invalidates an older comparison until `sync-mongodb` is run again.

## Portable internal RD workspace

`python main.py refresh-publish` applies the saved SQL group hierarchy and verified MongoDB comparison to the internal report in `<CUSTOMER_NAME>/publish`. It copies verified raw CSVs and their ZIP into that folder using ordinary files and relative links. RD can copy the entire folder and open `index.html` or `report.html` offline. `analyze` and `run` also rebuild this view after deterministic analysis; source synchronization refreshes an existing RD view unless `--no-refresh-publish` is supplied.

The RD view opens Overview, with the raw catalog, group tree, current-inventory filters, Mongo comparison and recorded-health/replay evidence available. `current_inventory.csv/.json` covers all current SQL devices plus retained devices absent from SQL. SQL-only devices have no invented raw CSV. `device_summary_current.csv` retains historical summary columns and adds explicit `current_*` SQL paths and timestamps.

`analysis.json` and the historical diagnostic CSVs keep their original evidence. `rd_context.json` contains the current inventory/comparison overlay; `rd_export.json` contains the verified raw catalog; `rd_workspace_manifest.json` binds sources and snapshots. Earlier generated RD HTML/sidecars are archived under `manifests/RD-*`. The separate PM folder contains generated deliverables only; all query, analysis, prompt and export implementation remains under `customer_statistic`, with credentials in the ignored private settings file.

## Recorded device-health states and causes

The customers2 `UpdateDeviceStatus` calculation is represented by aggregate status messages in Event 11001 (active NoSqlWrapper path) or Event 11006 (alternative TaskMongo path). Event 2000 is a measurement snapshot, not the final GOOD/WARNING/ERROR/UNKNOWN state. Expiry-reset messages may lack a customer field, so selection validates the explicit device ID's customer suffix and preserves the original logging identity for audit.

The first retained state is an initial observation. Later differences are changes between retained snapshots; repeated same-state readings are not counted as additional changes. Sampling can hide intermediate transitions, so this is not an exhaustive physical-state audit.

Only an explicit logged reason, such as an expiry reset, is presented as an explicit aggregate cause. Same-operation, same-device metrics and criterion logs recorded up to 120 seconds before a state are supporting evidence. `export-criteria` retrieves profile, playlist, application, firmware, agent and peripheral logs (EventIds 2200–2800 and 3000) for the frozen window, with count/checksum verification and adaptive segmentation.

For confirmed historical policy comparisons, place the supplied policy in `metadata/criteria_template.json` and its customer/window confirmation in `metadata/criteria_template_provenance.json`. Ricohbm's supplied version 14 is confirmed by the user for this saved 30-day window; its confirmation includes the customer identity, period, version, template ID and checksum. Do not reuse that confirmation for a different policy, customer or later period. Template default occurrence/status fields do not establish historical per-device counters.

The dashboard separates explicit log reasons, correlated criterion results, confirmed-policy comparisons, measurements only, and unavailable evidence. CPU/memory/temperature rules require five qualifying occurrences; WARNING-to-ERROR transitions can continue the counter. Prior persisted criterion states, skip handling and counters can affect the aggregate, so matching a threshold is supporting evidence rather than proof of the complete historical decision. Disabled playlist criteria are excluded even if playlist logs exist.

Assignment log semantics follow the source. Profile `true` is hardcoded by its helper. Numeric assignment ranges distinguish progress, success, failure, cancelled/skipped and reserved values. This customers2 checkout logs agent results under Event2500 with dataType210, so event ID alone cannot identify firmware versus agent results. Event2000 peripheral `-1` can be an uncomputed default when the criterion was not executed. For a verified dynamic health check under the confirmed applicable v14 policy, it is an ERROR input; Event3000 per-node results supply further context. Status messages precede the Mongo write and do not prove persistence or physical failure.

The consecutive-occurrence replay uses the full frozen history, including repeated states between changes. It pairs raw DataType 1 records with the backend's Event2000 criterion inputs and applies the confirmed policy in server processing order. Each health check is counted once. WARNING-to-ERROR and ERROR-to-WARNING continue the occurrence run; other criterion-status changes reset it to one. Sampling weights are never expanded into extra occurrences. A plain aggregate UNKNOWN record does not reset all criterion counters, and a telemetry gap does not imply an expiry reset.

Reboot detection uses a separate device-measurement timeline across the full export. It compares estimated boot times (`device timestamp - systemUpTime seconds`) and checks whether a new boot fits between observations. Later readings can corroborate the new boot epoch. This can find a reboot after a long reporting gap even when the new uptime exceeds the previous reading. Duplicate retransmissions do not count as independent follow-up evidence. Arrival-order drops, clock/delivery discontinuities, invalid values and unsupported boot shifts remain diagnostics rather than confirmed reboots.

The reboot ledger separates likely/possible/not-supported assessments from conditional high/medium/low/unresolved confidence. It preserves source references, input timestamps, before/after uptime, the observation gap and follow-up evidence. The complete ledger covers the saved 30-day export; weekly restart KPIs count accepted events whose estimated boot lies in the report week. Unknown or out-of-window event times remain separately labeled. OS boot events or identifiers are required for independent confirmation; runtime evidence does not prove whether a user, command, power loss or crash caused the startup.

Run `python main.py analyze` to recalculate locally, then `python main.py refresh-publish` for the internal RD workspace and `python main.py refresh-pm` for the separate PM view. Refreshes preserve existing raw exports. Saved AI drafts tied to the old analysis are withheld by provenance checks until explicitly regenerated.

Devices combines the identity, CPU/runtime charts and reboot ledger in one tab. Device-centric tables use a consistent identity prefix. Registered date comes from the saved SQL `ViperNode.RegisterDate` value, displayed as stored with its timezone status. This is creation of the current Portal record: pre-enrollment can create an inactive row before activation, ordinary reboot/key requests do not reset it, and deletion/recreation can produce a later date. It is not silently converted into confirmed DPS/IoT Hub enrollment or a UTC enrollment cohort.

Optional `python main.py sync-keygen` reads only successful ViperKeyGen aggregate markers from FLYPRDVIPFUN004 into customer-local metadata. The query returns device IDs, first/last retained success times, counts and nonsecret operation references; request bodies and key values are excluded. Run analyze afterward to include the evidence. Retention and repeat requests prevent treating its timestamp as first-ever enrollment. It remains separate from Registered date and confirmed enrollment.

WARNING/ERROR changes show likely or possible dynamic contributors, modeled count versus the required count, and the contiguous retained sequence. These counts are conditional on the retained inputs and stated initialization assumptions. Missing, sampled, unmatched or ambiguously ordered updates can hide a real counter reset. Prior assignment-criterion state is unavailable, so the replay cannot establish a unique aggregate cause or replace the recorded health state. The replay CSV and quality JSON preserve coverage and unresolved cases.

Refresh the analysis and PM view from the existing downloaded data with `python main.py analyze`, followed by `python main.py refresh-pm`. These commands make no Azure query. A changed customer, export window or policy requires its own verified inputs and historical-policy confirmation.

## Analysis metadata and limits

Copy the header-only CSV templates from `metadata_examples` into `<CUSTOMER_NAME>/metadata` and populate them with confirmed customer information. Templates deliberately contain no invented customer devices or opening hours.

- `devices.csv`: `device_id,label,group_name,enrolled_at_utc,model`. Use actual enrollment dates with an explicit UTC offset. Earliest retained telemetry is not an enrollment date.
- `business_hours.csv`: `group_name,timezone,weekday,open,close`. Use an IANA timezone such as `Europe/London`; weekday is 0 for Monday through 6 for Sunday; times use `HH:mm`. Add one row per confirmed opening interval; closing earlier than opening denotes an overnight interval. Omitted hours mean business-hours impact is unavailable. On Windows, ensure Python can access IANA timezone data (install the `tzdata` package if the interpreter reports a missing timezone).
- `analysis_rules.json`: copy the example and adjust only validated values. Expected reporting cadence defaults to five minutes and candidate persistence to fifteen minutes. CPU usage and temperature thresholds default to `null`, so the report describes observed distributions until suitable thresholds are supplied.

The report separates repeated peripheral fault episodes, unknown states, sustained peripheral-count shortage candidates, CPU summaries, telemetry coverage gaps, enrollment cohorts and machine-runtime observations. User-confirmed `systemUpTime` is machine runtime in seconds. A counter decrease flags a possible restart; it does not prove a reset command or downtime.

Latest reliable peripheral counts include the observation timestamp and a stale/unavailable indicator. Reported node IDs can be device-local port names; they do not identify the same physical peripheral across devices. CPU Celsius readings below absolute zero (including `-999` placeholders) are excluded from derived temperature summaries and charts, while raw exports remain unchanged.

Connection-state events support observed offline intervals. Repeated identical states are collapsed. The referenced customers2 trigger writes `lastUpdate` as processing time, not necessarily the original IoT transition time; sampling or missing transition events can also distort interval estimates. Business-hours overlap requires confirmed metadata. A gap in dynamic telemetry is always unknown coverage, never automatically an outage.

The initial B&M research groups are Ely S0836 and Foss Island S0609. The meeting recommends excluding Wigan from the initial pilot study; the all-customer raw export does not silently exclude it. Validate group membership from inventory before selecting a pilot subset.

The report cannot infer peripheral root cause, successful commanded resets, avoided site visits, measured time saved or report engagement without additional evidence. See [the requirements summary](requirements/customer_health_report.md) for the full evidence boundaries.

## Optional integrations

```powershell
# Read the configured Notion page and save its blocks under customer metadata.
python main.py refresh-requirements

# Explicitly send allowlisted aggregate counts to Anthropic and save a local draft.
python main.py ai-summary --audience pm
```

Neither command is part of `run`. Notion refresh is read-only and paginates nested block children; linked pages, databases and attachments are recorded as references rather than traversed. Refreshed text does not automatically modify analysis logic or execute instructions.

The AI command sends recognized aggregate fleet/health totals, explicit metric time scopes, current SQL group/inventory counts, latest MongoDB comparison/freshness counts and fixed limitations. Customer/device identifiers, row lists, raw payloads and credentials are excluded. It uses only the configured `ANTHROPIC_MODEL` and API key; a workspace ID is passed when provided (organization-scoped keys require one).

The PM audience writes `publish/ai_summary.md`, `ai_summary.facts.json` (the exact aggregate evidence) and `ai_summary.metadata.json` (model, prompt version/hash, usage and source/output hashes). Generated copies and the draft panel are refreshed in the PM output folder. Current-source changes make an older draft unavailable until regenerated. `--audience rd` saves a separate `ai_summary_rd.md` draft for RD. Review AI conclusions against the evidence before sharing. Anthropic usage can incur API charges. All implementation and prompts stay in the project source; generated customer folders contain deliverables only.

API references: [Notion block children](https://developers.notion.com/reference/get-block-children), [Notion versioning](https://developers.notion.com/reference/versioning), [Anthropic API overview](https://platform.claude.com/docs/en/api/overview), [Anthropic versioning](https://platform.claude.com/docs/en/api/versioning).

## Validation

```powershell
python -m unittest discover -s tests -v
```

Offline tests validate behavior using synthetic data and mocked responses. They do not establish live Azure access, full 30-day data availability, Notion permissions or model availability.

For an optional real-browser smoke test, use Node 24 or later and an installed Chrome/Edge:

```powershell
node tests/dashboard_browser.cjs ricohbm/publish/report.html
```

The browser test uses an isolated `.qa` profile, exercises navigation/search/sorting/drilldown and responsive widths, verifies evidence links and checks for console errors or external requests. Screenshots and results remain under the Git-ignored `.qa` directory.
