// Real-browser smoke checks using installed Chrome and Node's built-in CDP client.
// No npm dependencies, personal browser profile, server, or external requests.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const { spawn } = require('node:child_process');
const { pathToFileURL } = require('node:url');

const root = path.resolve(__dirname, '..');
const report = path.resolve(process.argv[2] || path.join(root, 'ricohbm/PM/index.html'));
const reference = process.argv[3] ? path.resolve(process.argv[3]) : null;
const qa = path.join(root, '.qa', /[\\/]publish[\\/]/i.test(report) ? 'rd' : 'pm');
fs.mkdirSync(qa, { recursive: true });
const profile = fs.mkdtempSync(path.join(qa, 'chrome-'));
const executable = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(fs.existsSync);
if (!executable) throw new Error('Install Chrome or Edge for optional browser validation.');
const browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run',
  '--disable-extensions', '--disable-background-networking', '--disable-sync',
  '--disable-component-update', '--remote-debugging-port=0', '--user-data-dir=' + profile,
  'about:blank'], { windowsHide: true, stdio: 'ignore' });
const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
const errors = [], externalRequests = [], checks = [];
let socket, sequence = 0;
const pending = new Map();

async function until(action, message, timeout = 20000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try { const value = await action(); if (value) return value; } catch {}
    await pause(100);
  }
  throw new Error(message);
}
function call(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('CDP timeout: ' + method)); }, 15000);
    pending.set(id, { resolve, reject, timer });
    socket.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const response = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (response.exceptionDetails) throw new Error(response.exceptionDetails.text || 'Browser evaluation failed');
  return response.result.value;
}
async function navigate(filename, ready) {
  await call('Page.navigate', { url: pathToFileURL(filename).href });
  await until(() => evaluate(ready), 'Dashboard did not finish rendering');
  await pause(120);
}
async function viewport(width, height) {
  await call('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
  await pause(120);
}
async function screenshot(name) {
  const captured = await call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  fs.writeFileSync(path.join(qa, name), Buffer.from(captured.data, 'base64'));
}
async function route(name) {
  await evaluate(`document.querySelector('[data-page="${name}"]').click()`);
  await until(() => evaluate(`!document.getElementById('page-${name}').hidden`), 'Route failed: ' + name);
}

(async () => {
  const active = path.join(profile, 'DevToolsActivePort');
  await until(() => fs.existsSync(active), 'Chrome did not expose its isolated debugging port');
  const port = fs.readFileSync(active, 'utf8').split(/\r?\n/)[0];
  const target = await until(async () => {
    const pages = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
    return pages.find(page => page.type === 'page');
  }, 'Chrome page target unavailable');
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true });
    socket.addEventListener('error', reject, { once: true });
  });
  socket.addEventListener('message', event => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      const waiting = pending.get(message.id); pending.delete(message.id); clearTimeout(waiting.timer);
      if (message.error) waiting.reject(new Error(message.error.message)); else waiting.resolve(message.result || {});
    }
    if (message.method === 'Runtime.exceptionThrown') errors.push(message.params.exceptionDetails.text);
    if (message.method === 'Log.entryAdded' && message.params.entry.level === 'error') errors.push(message.params.entry.text);
    if (message.method === 'Network.requestWillBeSent') {
      const url = message.params.request.url;
      if (!/^(file:|data:|blob:|about:)/.test(url)) externalRequests.push(url);
    }
  });
  await Promise.all([call('Page.enable'), call('Runtime.enable'), call('Log.enable'), call('Network.enable')]);
  await viewport(1440, 1050);
  if (reference) {
    await navigate(reference, `document.body.innerText.includes('Executive Summary')`);
    await screenshot('reference-desktop.png');
    errors.length = 0;
    externalRequests.length = 0;
  }
  await navigate(report, `document.querySelectorAll('#pm-device-table tbody tr').length > 0`);
  const catalog = await evaluate(`JSON.parse(document.getElementById('report-data').textContent).pm_raw_export`);
  const workspaceKind = await evaluate(`JSON.parse(document.getElementById('report-data').textContent).workspace_kind || 'pm'`);
  const releaseVersion=await evaluate(`document.querySelector('.dashboard-version').textContent`);
  assert.equal(releaseVersion,'V1.5.1');
  const releaseDirectory=path.dirname(report),releaseCatalog=JSON.parse(fs.readFileSync(path.join(releaseDirectory,'dashboard_versions.json'),'utf8'));
  assert.equal(releaseCatalog.current_version,releaseVersion);
  assert(fs.existsSync(path.join(releaseDirectory,'index_V1.4.html')),'Missing preserved comparison page');
  assert(fs.existsSync(path.join(releaseDirectory,'index_V1.5.html')),'Missing preserved V1.5 comparison page');
  function digestFile(filename){const fd=fs.openSync(filename,'r'),hash=createHash('sha256'),buffer=Buffer.alloc(1024*1024);try{let count;while((count=fs.readSync(fd,buffer,0,buffer.length,null))>0)hash.update(buffer.subarray(0,count));return hash.digest('hex')}finally{fs.closeSync(fd)}}
  for(const release of releaseCatalog.versions)assert.equal(digestFile(path.join(releaseDirectory,release.filename)),release.sha256,'Named release differs from its recorded bytes');
  assert.equal(digestFile(path.join(releaseDirectory,'index_V1.5.1.html')),digestFile(path.join(releaseDirectory,'index.html')));
  checks.push('V1.5.1 header and current named HTML match index.html; preserved V1.4/V1.5 and all release hashes match the version catalog');
  assert(catalog.available && catalog.devices.length > 0, 'Expected a verified PM raw-data catalog');
  assert.equal(await evaluate(`document.getElementById('page-${workspaceKind==='rd'?'overview':'pmraw'}').hidden`), false, 'Workspace opened at the wrong default page');
  assert.equal(await evaluate(`document.querySelectorAll('#pm-device-table tbody tr').length`), catalog.devices.length);
  assert((await evaluate(`document.querySelector('h1').textContent`)).includes(workspaceKind==='rd'?'RD data workspace':'PM data workspace'));
  await route('pmraw');
  assert.equal(catalog.devices.reduce((sum, item) => sum + item.record_count, 0), catalog.total_records);
  const metadataHeaders = await evaluate(`Array.from(document.querySelectorAll('#pm-device-table th')).slice(0,5).map(x=>x.textContent.trim().toLowerCase())`);
  assert(metadataHeaders[0].startsWith('deviceid'));
  assert.deepEqual([metadataHeaders[1], metadataHeaders[2], metadataHeaders[4]], ['device name','model','registered date']);
  assert(metadataHeaders[3].includes('group'));
  assert.equal(await evaluate(`(() => {const rows=JSON.parse(document.getElementById('report-data').textContent).pm_raw_export.devices;return Array.from(document.querySelectorAll('#pm-device-table tbody tr')).every(tr=>{const cells=tr.querySelectorAll('td'),id=tr.querySelector('.pm-device-id')?.textContent.trim(),d=rows.find(x=>x.device_id===id);return d&&(!(d.device_name||d.label)||cells[1].textContent.includes(d.device_name||d.label))&&(!d.model||cells[2].textContent.includes(d.model));});})()`), true, 'PM metadata does not match the bound inventory catalog');
  checks.push('Full DeviceID, device name and model match the bound inventory catalog');
  await screenshot('pm-desktop.png');
  checks.push('PM opens at the full-period raw-data catalog with reconciled device/record counts');

  const needle = catalog.devices[0].device_id;
  await evaluate(`(() => {const s=document.getElementById('pm-device-search');s.value=${JSON.stringify(needle)};s.dispatchEvent(new Event('input',{bubbles:true}));})()`);
  assert.equal(await evaluate(`document.querySelectorAll('#pm-device-table tbody tr').length`), 1);
  await evaluate(`(() => {const s=document.getElementById('pm-device-search');s.value='__no_matching_device__';s.dispatchEvent(new Event('input',{bubbles:true}));})()`);
  assert.equal(await evaluate(`document.querySelectorAll('#pm-device-table tbody a[download]').length`), 0);
  assert((await evaluate(`document.getElementById('pm-catalog-count').textContent`)).startsWith('0 of '));
  await evaluate(`(() => {const s=document.getElementById('pm-device-search');s.value='';s.dispatchEvent(new Event('input',{bubbles:true}));})()`);
  assert.equal(await evaluate(`document.querySelectorAll('#pm-device-table tbody tr').length`), catalog.devices.length);
  const sorts = await evaluate(`Array.from(document.getElementById('pm-sort').options).map(o=>o.value)`);
  for (const sort of sorts) {
    await evaluate(`(() => {const s=document.getElementById('pm-sort');s.value=${JSON.stringify(sort)};s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    assert.equal(await evaluate(`document.querySelectorAll('#pm-device-table tbody tr').length`), catalog.devices.length);
  }
  checks.push('Device catalog search, empty state and every sorting option work');

  if (catalog.group_hierarchy?.available) {
    const hierarchy = catalog.group_hierarchy;
    assert((await evaluate(`document.querySelectorAll('#pm-group-tree [data-group-id]').length`)) >= hierarchy.groups.length,
      'The group tree must retain empty and unresolved groups');
    const rootGroup = [...hierarchy.groups].sort((a,b)=>(b.raw_descendant_device_count||0)-(a.raw_descendant_device_count||0))[0];
    const descendantIds = new Set([rootGroup.group_id]);
    let expanded = true;
    while (expanded) {
      expanded = false;
      for (const edge of hierarchy.edges || []) {
        if (descendantIds.has(edge.parent_group_id) && !descendantIds.has(edge.child_group_id)) {
          descendantIds.add(edge.child_group_id); expanded = true;
        }
      }
    }
    const descendants = catalog.devices.filter(d => (d.group_ids || []).some(id=>descendantIds.has(id))).length;
    const direct = catalog.devices.filter(d => (d.group_ids || []).includes(rootGroup.group_id)).length;
    await evaluate(`(() => {const s=document.getElementById('pm-group-filter');s.value='group:${rootGroup.group_id}';s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    assert((await evaluate(`document.getElementById('pm-catalog-count').textContent`)).startsWith(descendants.toLocaleString('en-GB')+' of '));
    await evaluate(`(() => {const s=document.getElementById('pm-include-descendants');s.checked=false;s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    assert((await evaluate(`document.getElementById('pm-catalog-count').textContent`)).startsWith(direct.toLocaleString('en-GB')+' of '));
    await evaluate(`document.getElementById('pm-clear-filters').click()`);
    const missingSql = catalog.devices.filter(d => d.inventory_status === 'not_in_current_sql').length;
    const absentOption = await evaluate(`Array.from(document.getElementById('pm-inventory-filter').options).find(o=>o.value==='not_in_current_sql'&&/unenrolled/i.test(o.textContent))?.value`);
    assert(absentOption, 'Unenrolled devices need a selectable inventory category, even when its count is zero');
    await evaluate(`(() => {const s=document.getElementById('pm-inventory-filter');s.value=${JSON.stringify(absentOption)};s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    assert((await evaluate(`document.getElementById('pm-catalog-count').textContent`)).startsWith(missingSql.toLocaleString('en-GB')+' of '));
    await evaluate(`document.getElementById('pm-clear-filters').click()`);
    const leaf = hierarchy.groups.find(g => (g.raw_device_count || 0) > 0);
    await evaluate(`document.querySelector('#pm-group-tree [data-group-id="${leaf.group_id}"]').click()`);
    assert.equal(await evaluate(`document.getElementById('pm-group-filter').value`), 'group:'+leaf.group_id);
    await screenshot('pm-group-tree.png');
    await evaluate(`document.getElementById('pm-clear-filters').click()`);
    assert.equal(await evaluate(`document.querySelectorAll('#pm-device-table tbody tr').length`), catalog.devices.length);
    checks.push('SQL group tree, group-ID filters, descendants, empty groups and unenrolled inventory category work');
  }

  const mongo = await evaluate(`JSON.parse(document.getElementById('report-data').textContent).mongodb_comparison`);
  if (mongo?.available) {
    assert.equal(await evaluate(`document.getElementById('pm-mongo-table').querySelector('table').tBodies[0].rows.length`), mongo.devices.length);
    await evaluate(`(() => {const s=document.getElementById('pm-mongo-search');s.value=${JSON.stringify(mongo.devices[0].device_id)};s.dispatchEvent(new Event('input',{bubbles:true}));})()`);
    assert.equal(await evaluate(`document.getElementById('pm-mongo-table').querySelector('table').tBodies[0].rows.length`), 1);
    await evaluate(`document.getElementById('pm-mongo-clear').click()`);
    await evaluate(`(() => {const s=document.getElementById('pm-mongo-change-filter');s.value='differences';s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    assert.equal(await evaluate(`document.getElementById('pm-mongo-table').querySelector('table').tBodies[0].rows.length`), mongo.devices.filter(d=>d.changed_fields.length).length);
    await evaluate(`document.getElementById('pm-mongo-clear').click()`);
    for (const status of [...new Set(mongo.devices.map(d=>d.status))]) {
      await evaluate(`(() => {const s=document.getElementById('pm-mongo-status-filter');s.value=${JSON.stringify(status)};s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
      assert.equal(await evaluate(`document.getElementById('pm-mongo-table').querySelector('table').tBodies[0].rows.length`), mongo.devices.filter(d=>d.status===status).length);
    }
    await evaluate(`document.getElementById('pm-mongo-clear').click()`);
    assert.equal(await evaluate(`document.querySelectorAll('#pm-mongo-downloads a[download]').length`), 2);
    await evaluate(`document.getElementById('pm-mongo-panel').scrollIntoView()`);
    await screenshot('pm-mongodb-comparison.png');
    await evaluate(`window.scrollTo(0,0)`);
    checks.push('Mongo latest-value comparison reconciles all scoped devices, search, metric differences, observation status and local downloads');
  }

  const base = path.dirname(report);
  const ai = await evaluate(`JSON.parse(document.getElementById('report-data').textContent).ai_summary`);
  if (ai?.available) {
    await route('overview');
    assert.equal(await evaluate(`document.getElementById('workspace-ai-text').textContent`), ai.text);
    assert.equal(await evaluate(`document.querySelectorAll('#workspace-ai-downloads a[download]').length`), 3);
    await evaluate(`document.getElementById('workspace-ai-summary').scrollIntoView()`);
    await screenshot('ai-summary.png');
    await evaluate(`window.scrollTo(0,0)`);
    checks.push('Claude PM advisory draft, model/source provenance and three generated downloads are visible');
    await route('pmraw');
  }
  for (const item of catalog.devices) {
    const file = path.resolve(base, item.relative_path);
    assert(file.startsWith(base + path.sep), 'CSV path leaves the portable PM folder');
    assert(fs.existsSync(file), 'Missing per-device raw CSV');
    assert.equal(fs.statSync(file).size, item.size_bytes, 'Per-device CSV size differs from catalog');
  }
  for (const relative of [catalog.archive_path, catalog.index_path, catalog.field_dictionary_path]) {
    assert(fs.existsSync(path.resolve(base, relative)), 'Missing PM download: ' + relative);
  }
  const archiveHref = await evaluate(`document.getElementById('pm-download-all').getAttribute('href')`);
  assert.equal(archiveHref, catalog.archive_path);
  checks.push('ZIP, dictionary, index and all per-device CSV links resolve inside PM');

  const pages = ['pmraw', 'overview', 'connectivity', 'peripherals', 'devices', 'status', 'evidence'];
  for (const name of pages) {
    await route(name);
    assert.equal(await evaluate(`document.querySelectorAll('.page:not([hidden])').length`), 1);
    assert.equal(await evaluate(`document.body.scrollWidth <= innerWidth + 2`), true, 'Desktop overflow: ' + name);
  }
  await route('devices');
  await evaluate(`document.querySelector('#device-table tbody .device-link').click()`);
  assert.equal(await evaluate(`document.getElementById('device-dialog').open`), true);
  assert(await evaluate(`Array.from(document.querySelectorAll('#device-dialog a[download]')).some(a=>a.getAttribute('href').startsWith('raw_dynamic_data/devices/'))`));
  await screenshot('pm-device-detail.png');
  await evaluate(`document.getElementById('close-dialog').click()`);
  checks.push('Existing context sections and per-device drilldown retain raw CSV access');
  await require('./connection_history_browser.cjs')({evaluate,route,screenshot,checks});
  await require('./connection_timeline_browser.cjs')({evaluate,route,screenshot,viewport,checks});
  await require('./connection_occurrences_browser.cjs')({evaluate,route,screenshot,viewport,checks});
  await require('./connection_business_hours_browser.cjs')({evaluate,route,screenshot,viewport,checks});
  await require('./metric_period_browser.cjs')({evaluate,route,screenshot,checks});

  const downloads = await evaluate(`Array.from(document.querySelectorAll('a[download][href]')).map(a=>a.getAttribute('href'))`);
  for (const link of downloads.filter(link => !link.startsWith('blob:'))) {
    assert(!/^https?:|^javascript:|^data:/.test(link), 'Download unexpectedly leaves local files');
    assert(fs.existsSync(path.resolve(base, link)), 'Missing evidence download: ' + link);
  }
  for (const width of [1024, 390, 320]) {
    await viewport(width, 1000);
    for (const name of pages) {
      await route(name);
      assert.equal(await evaluate(`document.body.scrollWidth <= innerWidth + 2`), true, width + 'px overflow: ' + name);
    }
    if (width === 390) { await route('pmraw'); await screenshot('pm-mobile.png'); }
  }
  assert.equal(await evaluate(`document.querySelectorAll('.js-error').length`), 0, 'Dashboard reported an initialization error');
  assert.deepEqual(errors, [], 'Browser console errors');
  assert.deepEqual(externalRequests, [], 'PM workspace made an external request');
  checks.push('All tabs remain usable at 1024/390/320px with no external requests or script errors');
  const result = {passed:true, workspace_kind:workspaceKind, device_csvs:catalog.devices.length, raw_records:catalog.total_records, checks,
    external_requests:externalRequests.length, console_errors:errors.length,
    screenshots:['pm-desktop.png','pm-mobile.png','pm-device-detail.png','pm-group-tree.png',...(mongo?.available?['pm-mongodb-comparison.png']:[])]};
  fs.writeFileSync(path.join(qa, 'browser-results.json'), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
})().catch(async error => {
  console.error(error.stack || error.message);
  if (socket?.readyState === WebSocket.OPEN) {
    try {
      console.error('Visible dashboard errors:', await evaluate(`Array.from(document.querySelectorAll('.js-error')).map(n=>n.textContent)`));
      console.error('Runtime errors:', JSON.stringify(errors));
      console.error('Page overflow:', await evaluate(`Array.from(document.querySelectorAll('.page:not([hidden]) .filters>*')).map(n=>({id:n.id,tag:n.tagName,right:Math.round(n.getBoundingClientRect().right),width:Math.round(n.getBoundingClientRect().width)})).filter(n=>n.right>innerWidth)`));
      await screenshot('pm-failure.png');
    } catch {}
  }
  process.exitCode = 1;
}).finally(async () => {
  if (socket?.readyState === WebSocket.OPEN) {
    try {await call('Browser.close');} catch {}
    socket.close();
  }
  if (browser.exitCode === null) browser.kill();
  for (const waiting of pending.values()) clearTimeout(waiting.timer);
});

