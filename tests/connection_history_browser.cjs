'use strict';
const assert = require('node:assert/strict');

module.exports = async function ({evaluate, route, screenshot, checks}) {
  await route('connectivity');
  const expected = await evaluate(`(() => {
    const report=JSON.parse(document.getElementById('report-data').textContent),h=report.connection_history,events=h?.events||[],week=Date.parse(report.window.report_start_utc),end=Date.parse(report.window.end_utc);
    const key=value=>new Date(value).toISOString().slice(0,19)+'.'+(value.match(/\\.(\\d+)Z$/)?.[1]||'').padEnd(16,'0');
    const newest=[...events].sort((a,b)=>key(b.logged_at_utc).localeCompare(key(a.logged_at_utc))||a.device_id.localeCompare(b.device_id)||a.source_path.localeCompare(b.source_path)||a.source_line_number-b.source_line_number);
    return {available:h?.available,total:events.length,declared:h?.retained_event_count,
      devices:new Set(events.map(e=>e.device_id)).size,connected:events.filter(e=>e.connected===true).length,
      week:events.filter(e=>Date.parse(e.logged_at_utc)>=week&&Date.parse(e.logged_at_utc)<end).length,
      first:newest[0],oldest:events[0]};
  })()`);
  assert.equal(expected.available, true, 'Expected verified Event2100 history');
  assert.equal(expected.total, expected.declared, 'Connection history was truncated');
  assert.equal(await evaluate(`document.getElementById('connection-history-scope').value`), 'full_window');
  assert.equal(await evaluate(`document.getElementById('connection-history-device').options.length`), expected.devices + 1);
  const count = () => evaluate(`Number(document.getElementById('connection-history-count').textContent.split(' matching')[0].replaceAll(',',''))`);
  const outerRows = `document.querySelector('#connection-history-table table').tBodies[0].rows`;
  const choose = (id, value, type = 'change') => evaluate(`(() => {const control=document.getElementById(${JSON.stringify(id)});control.value=${JSON.stringify(value)};control.dispatchEvent(new Event(${JSON.stringify(type)},{bubbles:true}));})()`);
  const clear = () => evaluate(`document.getElementById('connection-history-clear').click()`);
  assert.equal(await count(), expected.total);
  assert.equal(await evaluate(`${outerRows}.length`), Math.min(100, expected.total));
  const headers = await evaluate(`Array.from(document.querySelector('#connection-history-table table').tHead.rows[0].cells).map(c=>c.textContent)`);
  assert(headers.includes('Device connected'));
  assert(headers.includes('lastUpdate (Unix seconds)'));
  assert(headers.includes('lastUpdate processing time (UTC)'));
  assert(headers.includes('Logged at (UTC)'));
  assert((await evaluate(`document.getElementById('connection-history-notice').textContent`)).includes('peripheral.isOnline'));

  if (expected.first) {
    const text = await evaluate(`${outerRows}[0].textContent`);
    assert(text.includes(expected.first.device_id), 'Newest event DeviceID is incomplete');
    assert(text.includes(expected.first.logged_at_utc), 'Log timestamp lost its recorded precision');
    assert(text.includes('connected: ' + expected.first.connected));
    assert(text.includes(String(expected.first.lastUpdate)), 'Raw lastUpdate is missing');
    await choose('connection-history-device', expected.first.device_id);
    assert(await count() > 0);
    assert.equal(await evaluate(`Array.from(${outerRows}).every(row=>row.textContent.includes(${JSON.stringify(expected.first.device_id)}))`), true);
  }
  await clear();
  await choose('connection-history-state', 'true');
  assert.equal(await count(), expected.connected);
  await choose('connection-history-state', 'false');
  assert.equal(await count(), expected.total - expected.connected);
  await clear();
  await choose('connection-history-search', '__no_matching_connection_event__', 'input');
  assert.equal(await count(), 0);
  await clear();
  if (expected.total > 100) {
    await evaluate(`document.getElementById('connection-history-next').click()`);
    assert((await evaluate(`document.getElementById('connection-history-pagination').textContent`)).startsWith('101'));
    assert.equal(await evaluate(`document.getElementById('connection-history-prev').disabled`), false);
    await evaluate(`document.getElementById('connection-history-prev').click()`);
  }
  await choose('connection-history-order', 'oldest');
  assert.equal(await evaluate(`${outerRows}[0].textContent.includes(${JSON.stringify(expected.oldest.logged_at_utc)})`), true);
  await clear();

  // The full raw ledger must not silently follow the report-week summary selection.
  await choose('metric-period-filter', 'report_week');
  assert.equal(await count(), expected.total);
  await choose('connection-history-scope', 'selected_period');
  assert.equal(await count(), expected.week);
  await choose('metric-period-filter', 'full_window');
  assert.equal(await count(), expected.total);
  await choose('metric-period-filter', 'report_week');
  await clear();
  const downloads = await evaluate(`Array.from(document.querySelectorAll('#connection-history-downloads a')).map(a=>a.getAttribute('href')).sort()`);
  assert.deepEqual(downloads, ['connectivity_dynamic_evidence_v1_5.csv','connectivity_evidence_v1_5.json','connectivity_evidence_v1_5_quality.json','device_connection_events.csv','device_connection_events.jsonl','device_connection_events_quality.json','static_data_occurrences_v1_5_1.csv','static_occurrences_v1_5_1.json','static_occurrences_v1_5_1_quality.json']);
  await evaluate(`document.querySelector('#connection-history-table .connection-history-evidence').open=true`);
  await screenshot('connection-events-ledger.png');
  checks.push('Full-window Event2100 ledger preserves counts, timestamps, filters and source evidence; raw-ledger, qualification and Static Data occurrence downloads resolve locally and remain separate from peripheral isOnline');
};
