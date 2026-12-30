'use strict';

const assert = require('node:assert/strict');

module.exports = async function verifyMetricPeriods({evaluate, route, screenshot, checks}) {
  assert(await evaluate(`Boolean(document.getElementById('metric-period-filter'))`), 'Metric-period selector is missing');
  const available = await evaluate(`JSON.parse(document.getElementById('report-data').textContent).metric_periods?.available===true`);
  if (!available) {
    assert(await evaluate(`document.querySelector('#metric-period-filter option[value="full_window"]').disabled`), 'An uncomputed full period must be unavailable');
    return;
  }
  await evaluate(`globalThis.__qaMetricPeriods=JSON.parse(document.getElementById('report-data').textContent).metric_periods`);
  const selectPeriod = async period => evaluate(`(() => {const select=document.getElementById('metric-period-filter');select.value=${JSON.stringify(period)};select.dispatchEvent(new Event('change',{bubbles:true}));})()`);
  const displayedDeviceMetrics = async () => evaluate(`Array.from(document.querySelectorAll('#device-table > .tablewrap > table > tbody > tr')).filter(tr=>tr.querySelector('.device-link')).map(tr=>{const cells=tr.querySelectorAll(':scope > td'),number=i=>Number(cells[i].textContent.replace(/[,\\s]/g,''));return {device_id:tr.querySelector('.device-link').textContent.trim(),device_readings:number(5),peripheral_fault_episodes:number(6),candidate_text:cells[7].textContent,reboot_events:number(11),cpu_text:cells[8].textContent,temperature_text:cells[9].textContent,runtime_text:cells[10].textContent,boot_text:cells[12].textContent}})`);
  const formatStatistic = (value, unit) => typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('en-GB', {maximumFractionDigits:1}) + unit : 'Unavailable';
  const number = (value, digits=0) => typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('en-GB', {maximumFractionDigits:digits}) : 'Unavailable';
  const duration = value => typeof value !== 'number' || !Number.isFinite(value) ? 'Unavailable'
    : value>=86400 ? number(value/86400,1)+' days' : value>=3600 ? number(value/3600,1)+' h'
    : value>=60 ? number(value/60,1)+' min' : number(value)+' s';
  const minutes = value => typeof value === 'number' ? duration(value*60) : 'Unavailable';
  const deviceMinutes = value => typeof value === 'number' && Number.isFinite(value) ? number(value,3)+' device-min' : 'Unavailable';
  const actionRows = async selector => evaluate(`Array.from(document.querySelectorAll('${selector} article.action')).map(row=>{const copy=row.querySelector('strong').parentElement;return {device_id:row.querySelector('.device-link').textContent.trim(),issue:copy.querySelector('strong').textContent,evidence:copy.querySelectorAll('p')[0].textContent,suggested_action:copy.querySelectorAll('p')[1].textContent}})`);
  const actionEvidence = rows => rows.map(({device_id,issue,evidence,suggested_action})=>({device_id,issue,evidence,suggested_action}));
  const verifyDrawerCounts = async (period, deviceId) => {
    const expected = await evaluate(`__qaMetricPeriods.periods[${JSON.stringify(period)}]`);
    if(expected.count_reduction_actions_available!==true)return;
    const source=expected.devices[deviceId];
    const observations=await evaluate(`Array.from(document.querySelector('#peripheral-count-detail table').tBodies[0].rows).map(row=>[row.cells[0].textContent,row.cells[1].textContent])`);
    assert.equal(observations.find(row=>row[0]==='Independent reference count')?.[1],number(source.peripheral_baseline_count));
    assert.equal(observations.find(row=>row[0].startsWith('Count-reduction candidates'))?.[1],number(source.shortage_candidate_episodes));
    assert.equal(observations.find(row=>row[0].startsWith('Latest valid observed count'))?.[1],number(source.latest_peripheral_count));
    assert.equal(observations.find(row=>row[0]==='Observed at')?.[1],source.latest_peripheral_observed_utc||'Not supplied');
    assert.deepEqual(await actionRows('#device-dialog-body .actionlist'),actionEvidence(expected.action_candidates.filter(row=>row.device_id===deviceId).slice(0,8)),period+': device recommendations used the wrong evidence');
  };
  const verifyDrawerRuntime = async (period, deviceId) => {
    const expected = await evaluate(`__qaMetricPeriods.periods[${JSON.stringify(period)}]`);
    if (expected.connectivity_runtime_available !== true) return;
    const source = expected.devices[deviceId];
    for (const [id, value] of [
      ['runtime-latest', duration(source.latest_uptime_seconds)], ['runtime-maximum', duration(source.max_uptime_seconds)],
      ['runtime-sample-count', number(source.runtime_samples)], ['runtime-observed-at', source.runtime_observed_at_utc || 'Not supplied'],
      ['runtime-device-time', source.runtime_device_timestamp_utc || 'Not supplied'], ['runtime-boot-estimate', source.estimated_boot_at_utc || 'Not supplied'],
    ]) {
      const fact = await evaluate(`(() => {const node=document.getElementById('${id}');return {value:node?.querySelector('b')?.textContent,label:node?.querySelector('small')?.textContent}})()`);
      assert.equal(fact.value, value, period + ': device runtime evidence ' + id);
      assert.match(fact.label, period === 'report_week' ? /report week/i : /full export/i);
    }
  };
  const verifyDrawerCPU = async (period, deviceId) => {
    const expected = await evaluate(`__qaMetricPeriods.periods[${JSON.stringify(period)}]`);
    if (expected.cpu_statistics_available !== true) return;
    const source = expected.devices[deviceId];
    const facts = await evaluate(`Array.from(document.querySelectorAll('#device-dialog-body .facts > .fact')).map(node=>({label:node.querySelector('small')?.textContent,value:node.querySelector('b')?.textContent}))`);
    for (const [label, value] of [
      ['CPU usage p95 / max', formatStatistic(source.cpu_usage_p95,'%') + ' / ' + formatStatistic(source.cpu_usage_max,'%')],
      ['Temperature p95 / max', formatStatistic(source.cpu_temperature_p95,' °C') + ' / ' + formatStatistic(source.cpu_temperature_max,' °C')],
      ['Valid CPU usage readings', source.cpu_usage_samples.toLocaleString('en-GB')],
      ['Valid temperature readings', source.cpu_temperature_samples.toLocaleString('en-GB')],
    ]) {
      const fact = facts.find(item=>item.label?.startsWith(label));
      assert(fact, 'Missing selected CPU/temperature evidence: ' + label);
      assert.equal(fact.value, value, period + ': open device detail ' + label);
      assert.match(fact.label, period === 'report_week' ? /report week/i : /full export/i);
    }
  };

  for (const period of ['report_week', 'full_window', 'report_week']) {
    await selectPeriod(period);
    await route('devices');
    const expected = await evaluate(`__qaMetricPeriods.periods[${JSON.stringify(period)}]`);
    const displayed = await displayedDeviceMetrics();
    assert(displayed.length > 0, 'Selected-period device rows are empty');
    for (const row of displayed) {
      const source = expected.devices[row.device_id];
      assert(source, 'Displayed device lacks computed period metrics: ' + row.device_id);
      for (const field of ['device_readings', 'peripheral_fault_episodes', 'reboot_events']) {
        assert.equal(row[field], source[field], period + ': ' + row.device_id + ' ' + field);
      }
      if(expected.count_reduction_actions_available===true)assert.equal(row.candidate_text,number(source.shortage_candidate_episodes),period+': reduction candidates for '+row.device_id);
      if (expected.cpu_statistics_available === true) {
        assert.equal(row.cpu_text, formatStatistic(source.cpu_usage_p95,'%') + ' / ' + formatStatistic(source.cpu_usage_max,'%'), period + ': CPU statistics for ' + row.device_id);
        assert.equal(row.temperature_text, formatStatistic(source.cpu_temperature_p95,' °C') + ' / ' + formatStatistic(source.cpu_temperature_max,' °C'), period + ': temperature statistics for ' + row.device_id);
      }
      if (expected.connectivity_runtime_available === true) {
        assert.equal(row.runtime_text, duration(source.latest_uptime_seconds), period + ': latest runtime for ' + row.device_id);
        if (source.estimated_boot_at_utc) {
          assert.equal(Date.parse(row.boot_text), Math.floor(Date.parse(source.estimated_boot_at_utc)/1000)*1000, period + ': runtime boot estimate for ' + row.device_id);
        } else assert.match(row.boot_text, /not recorded|unavailable/i);
      }
    }
    for (const field of ['device_readings', 'peripheral_fault_episodes', 'reboot_events']) {
      assert.equal(displayed.reduce((sum, row) => sum + row[field], 0), expected.summary[field], period + ': fleet ' + field);
    }
    assert.equal(await evaluate(`document.getElementById('metric-period-filter').value`), period);
    const headers = await evaluate(`Array.from(document.querySelectorAll('#device-table th')).map(th=>th.textContent.toLowerCase())`);
    for (const index of [5, 6, 11, ...(expected.count_reduction_actions_available===true?[7]:[]), ...(expected.cpu_statistics_available === true ? [8, 9] : []), ...(expected.connectivity_runtime_available === true ? [10, 12] : [])]) {
      assert.match(headers[index], period === 'report_week' ? /report week/ : /full/i, 'A targeted column kept the wrong period label');
    }
    if (expected.connectivity_runtime_available === true) {
      const runtimeSummary = await evaluate(`document.getElementById('runtime-period-summary').textContent`);
      assert(runtimeSummary.includes(number(expected.summary.runtime_samples)) && runtimeSummary.includes(duration(expected.summary.max_uptime_seconds)), 'Fleet runtime summary kept the wrong period');
      await route('connectivity');
      const stats = await evaluate(`Array.from(document.querySelectorAll('#connection-stats > div')).map(node=>({label:node.querySelector('small').textContent,value:node.querySelector('b').textContent}))`);
      assert.equal(stats.length,8,'Period switching duplicated connection statistic cards');
      const expectedValues = [number(expected.summary.connection_offline_episodes),number(expected.summary.conflicting_connection_intervals),number(expected.summary.connection_records_used),deviceMinutes(expected.summary.estimated_offline_minutes),deviceMinutes(expected.summary.known_connection_minutes),deviceMinutes(expected.summary.unknown_connection_minutes),number(expected.summary.unobserved_gap_count),deviceMinutes(expected.summary.unobserved_gap_minutes)];
      assert.deepEqual(stats.map(stat=>stat.value), expectedValues, period + ': selected connection statistic totals');
      assert(stats.every(stat=>(period==='report_week'?/report week/i:/full export/i).test(stat.label)));
      const actualRows = await evaluate(`Array.from(document.querySelector('#connection-table table').tBodies[0].rows).filter(row=>row.querySelector('.device-link')).map(row=>{const cells=row.querySelectorAll(':scope > td');return {device_id:row.querySelector('.device-link').textContent.trim(),intervals:Number(cells[5].textContent.replace(/[,\\s]/g,'')),conflicts:Number(cells[6].textContent.replace(/[,\\s]/g,'')),span:cells[7].textContent,events:Number(cells[8].textContent.replace(/[,\\s]/g,''))}})`);
      for (const row of actualRows) {
        const source=expected.devices[row.device_id];
        assert.deepEqual([row.intervals,row.conflicts,row.span,row.events],[source.connection_offline_episodes,source.conflicting_connection_intervals,minutes(source.estimated_offline_minutes),source.connection_records_used],period+': connection evidence for '+row.device_id);
      }
      assert.equal(actualRows.reduce((sum,row)=>sum+row.intervals,0), expected.summary.connection_offline_episodes);
      const expectedPercent = expected.summary.connection_offline_episodes>0 ? formatStatistic(expected.summary.conflicting_connection_intervals/expected.summary.connection_offline_episodes*100,'%') : 'Unavailable';
      assert.equal(await evaluate(`document.getElementById('conflict-pct').textContent`),expectedPercent);
      assert.equal(await evaluate(`document.getElementById('connection-evidence-download').getAttribute('href')`),period==='full_window'?'connection_incidents_full_window.csv':'connection_incidents.csv');
      const notice=await evaluate(`document.getElementById('global-data-quality-message').textContent`);
      assert(notice.includes(number(expected.summary.conflicting_connection_intervals))&&notice.includes(number(expected.summary.connection_offline_episodes)), 'Global connection warning retained the wrong period');
      const fleetNote=await evaluate(`document.getElementById('connection-fleet-duration-note').textContent`);
      assert(fleetNote.includes(number(expected.summary.observation_device_minutes,3))&&/wall.clock/i.test(fleetNote)&&/physical downtime/i.test(fleetNote),'Fleet evidence durations lack their device-time aggregation scope');
      if(expected.summary.business_hours_offline_minutes===null)assert.match(await evaluate(`document.getElementById('business-hours').textContent`),/unavailable/i);
      if(period==='full_window'&&screenshot)await screenshot('connectivity-full.png');
      await route('devices');
    }
    if (expected.cpu_statistics_available === true) {
      for (const [container, field, summaryId, countField] of [['cpu-chart','cpu_usage_p95','cpu-stat-summary','cpu_usage_samples'], ['temperature-chart','cpu_temperature_p95','temperature-stat-summary','cpu_temperature_samples']]) {
        const plottedDays = await evaluate(`document.querySelectorAll('#${container} svg g.hit').length`);
        const expectedDays = expected.cpu_daily_rollup.filter(row=>row.coverage_known!==false && typeof row[field]==='number').length;
        assert.equal(plottedDays, expectedDays, period + ': plotted CPU/temperature days in ' + container);
        const caption = await evaluate(`document.querySelector('#${container} svg')?.getAttribute('aria-label') || document.getElementById('${container}').textContent`);
        if (expectedDays > 0) assert.match(caption, period === 'report_week' ? /report week/i : /full export/i);
        const summary = await evaluate(`document.getElementById('${summaryId}').textContent`);
        assert(summary.includes(expected.summary[countField].toLocaleString('en-GB')), period + ': valid sample count in ' + summaryId);
      }
      for (const [column, field] of [...(expected.count_reduction_actions_available===true?[[7,'shortage_candidate_episodes']]:[]),[8,'cpu_usage_p95'], [9,'cpu_temperature_p95']]) {
        await evaluate(`document.querySelectorAll('#device-table th button')[${column}].click()`);
        if (await evaluate(`document.querySelectorAll('#device-table th')[${column}].getAttribute('aria-sort')==='ascending'`)) {
          await evaluate(`document.querySelectorAll('#device-table th button')[${column}].click()`);
        }
        const ids = (await displayedDeviceMetrics()).map(row=>row.device_id);
        const values = ids.map(id=>expected.devices[id][field]).filter(value=>typeof value==='number');
        assert(values.every((value,index)=>index===0||values[index-1]>=value), period + ': statistics sorted using the wrong period');
      }
    }
    const recordCounter = await evaluate(`document.getElementById('reboot-record-count').textContent`);
    const expectedLedgerCount = await evaluate(`JSON.parse(document.getElementById('report-data').textContent).reboot_history.events.filter(row=>${period === 'report_week' ? "row.period==='report_week'" : "['report_week','baseline'].includes(row.period)"}).length`);
    assert(recordCounter.startsWith(expectedLedgerCount.toLocaleString('en-GB')), 'Reboot ledger did not follow the shared period');
    for (const [container, field] of [['restart-ranks','reboot_events'], ['peripheral-ranks','peripheral_fault_episodes']]) {
      const actualRanks = await evaluate(`Array.from(document.querySelectorAll('#${container} .barrow')).map(row=>({device_id:row.querySelector('.device-link').textContent.trim(),value:Number(row.querySelector('.barvalue').textContent.replace(/[,\\s]/g,''))}))`);
      const expectedRanks = await evaluate(`(() => {const data=JSON.parse(document.getElementById('report-data').textContent),metrics=__qaMetricPeriods.periods[${JSON.stringify(period)}].devices;return data.devices.map(device=>({device_id:device.device_id,value:metrics[device.device_id]?.[${JSON.stringify(field)}]||0})).filter(row=>row.value>0).sort((a,b)=>b.value-a.value).slice(0,8)})()`);
      assert.deepEqual(actualRanks, expectedRanks, period + ': wrong ranking in ' + container);
    }

    await route('peripherals');
    const kpis = await evaluate(`Array.from(document.querySelectorAll('#peripheral-kpis > .kpi strong')).map(node=>Number(node.textContent.replace(/[,\\s]/g,'')))`);
    assert.equal(kpis.length, 4, 'Period switching duplicated peripheral KPI cards');
    assert.equal(kpis[0], expected.summary.peripheral_fault_episodes);
    assert.equal(kpis[1], expected.summary.peripheral_unknown_episodes);
    if(expected.count_reduction_actions_available===true){
      assert.equal(await evaluate(`document.querySelectorAll('#peripheral-kpis > .kpi strong')[2].textContent`),number(expected.summary.shortage_candidate_episodes));
      assert.equal(await evaluate(`document.querySelector('#count-reduction-table table').tBodies[0].rows.length`),Math.max(1,Math.min(150,expected.shortage_candidates.length)));
      const candidateIds=await evaluate(`Array.from(document.querySelector('#count-reduction-table table').tBodies[0].rows).filter(row=>row.querySelector('.device-link')).map(row=>row.querySelector('.device-link').textContent.trim())`);
      assert.deepEqual(candidateIds,expected.shortage_candidates.slice(0,150).map(row=>row.device_id));
      const notice=await evaluate(`document.getElementById('count-reference-notice').textContent`),ref=expected.count_reduction_reference;
      if(ref.start_utc)assert(notice.includes(ref.start_utc)&&notice.includes(ref.end_utc),'Earlier count reference is not visible');
      assert((await evaluate(`document.getElementById('count-reduction-count').textContent`)).startsWith(number(expected.summary.shortage_candidate_episodes)));
      const downloadNames=await evaluate(`Array.from(document.querySelectorAll('#count-actions-downloads a')).map(node=>node.getAttribute('href'))`);
      assert.deepEqual(downloadNames,['count_reduction_candidates.csv','recommended_actions.csv']);
      if(period==='full_window'&&screenshot){await evaluate(`document.getElementById('count-reduction-panel').scrollIntoView({block:'start'})`);await screenshot('count-reductions-full.png');}
      await route('overview');
      assert.deepEqual(await actionRows('#top-actions'),actionEvidence(expected.action_candidates.slice(0,6)),period+': overview recommendations used the wrong evidence');
      const scope=await evaluate(`document.getElementById('top-actions-scope').textContent`);
      assert(scope.includes(number(expected.summary.action_candidates))&&(period==='report_week'?/report week/i:/full export/i).test(scope));
      await route('peripherals');
    }
    await evaluate(`(() => {const select=document.getElementById('peripheral-category');select.value='fault';select.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    assert.equal(await evaluate(`document.querySelector('#peripheral-table table').tBodies[0].rows.length`), Math.max(1, Math.min(150, expected.summary.peripheral_fault_episodes)));
    const episodeIds = await evaluate(`Array.from(document.querySelector('#peripheral-table table').tBodies[0].rows).filter(tr=>tr.querySelector('.device-link')).map(tr=>tr.querySelector('.device-link').textContent.trim())`);
    const expectedEpisodeIds = await evaluate(`(() => {const data=JSON.parse(document.getElementById('report-data').textContent),rows=${period === 'full_window' ? 'data.metric_periods.peripheral_incidents_full_window' : 'data.peripheral_incidents'};return rows.filter(row=>['error','disconnected'].includes(row.category)).slice(0,150).map(row=>row.device_id)})()`);
    assert.deepEqual(episodeIds, expectedEpisodeIds, 'Peripheral evidence rows kept the wrong period');
    assert.equal(await evaluate(`document.getElementById('peripheral-episodes-download').getAttribute('href')`), period === 'full_window' ? 'peripheral_incidents_full_window.csv' : 'peripheral_incidents.csv');
    if (period === 'full_window' && screenshot) {
      await route('devices');
      await screenshot('metric-period-full.png');
      if (expected.cpu_statistics_available === true) {
        await evaluate(`document.getElementById('cpu-stat-summary').scrollIntoView({block:'center'})`);
        await screenshot('cpu-temperature-full.png');
        await evaluate(`window.scrollTo(0,0)`);
      }
    }
  }

  await route('devices');
  const candidateDevice=await evaluate(`Object.keys(__qaMetricPeriods.periods.report_week.devices).find(id=>(__qaMetricPeriods.periods.report_week.devices[id].shortage_candidate_episodes||0)>0||(__qaMetricPeriods.periods.full_window.devices[id]?.shortage_candidate_episodes||0)>0)`);
  const runtimeComparisons = await evaluate(`(() => {const week=__qaMetricPeriods.periods.report_week,full=__qaMetricPeriods.periods.full_window;return week.connectivity_runtime_available&&full.connectivity_runtime_available?Object.keys(week.devices).map(id=>({device_id:id,week:week.devices[id].max_uptime_seconds,full:full.devices[id]?.max_uptime_seconds})):[]})()`);
  const deviceId = candidateDevice||runtimeComparisons.find(row=>typeof row.week==='number'&&typeof row.full==='number'&&duration(row.week)!==duration(row.full))?.device_id
    || await evaluate(`document.querySelector('#device-table tbody .device-link').textContent.trim()`);
  await evaluate(`(() => {const search=document.getElementById('device-search');search.value=${JSON.stringify(deviceId)};search.dispatchEvent(new Event('input',{bubbles:true}));})()`);
  await selectPeriod('full_window');
  let displayed = await displayedDeviceMetrics();
  assert.equal(displayed.length, 1, 'Changing period lost the device search');
  assert.equal(displayed[0].device_readings, await evaluate(`__qaMetricPeriods.periods.full_window.devices[${JSON.stringify(deviceId)}].device_readings`));
  await evaluate(`document.querySelector('#device-table tbody .device-link').click()`);
  await verifyDrawerCPU('full_window', deviceId);
  await verifyDrawerRuntime('full_window', deviceId);
  await verifyDrawerCounts('full_window',deviceId);
  await selectPeriod('report_week');
  assert.equal(await evaluate(`document.getElementById('device-dialog').open`), true, 'Changing period unexpectedly closed the device evidence');
  await verifyDrawerCPU('report_week', deviceId);
  await verifyDrawerRuntime('report_week', deviceId);
  await verifyDrawerCounts('report_week',deviceId);
  const drawerText = await evaluate(`document.getElementById('device-dialog-body').textContent`);
  assert.match(drawerText, /report week/i);
  await evaluate(`document.getElementById('close-dialog').click();document.getElementById('clear-filters').click()`);
  assert.equal(await evaluate(`document.getElementById('metric-period-filter').value`), 'report_week');
  checks.push('Shared report-week/full-export selection updates count reductions, reference evidence and recommendations, connectivity/runtime evidence, CPU/temperature statistics and charts, device readings, fault/reboot counts, and rankings; round-trip switching preserves device search and open evidence');
};
