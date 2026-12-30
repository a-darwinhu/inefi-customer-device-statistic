// Real-browser smoke checks using installed Chrome and Node's built-in CDP client.
// No npm dependencies, personal browser profile, server, or external requests.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { pathToFileURL } = require('node:url');

const root = path.resolve(__dirname, '..');
const report = path.resolve(process.argv[2] || path.join(root, 'ricohbm/publish/report.html'));
const reference = process.argv[3] ? path.resolve(process.argv[3]) : null;
const qa = path.join(root, '.qa');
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
  const targets = await until(async () => {
    const response = await fetch('http://127.0.0.1:' + port + '/json/list');
    const pages = await response.json(); return pages.find(page => page.type === 'page');
  }, 'Chrome page target unavailable');
  socket = new WebSocket(targets.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.addEventListener('open', resolve, { once: true }); socket.addEventListener('error', reject, { once: true }); });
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
  }
  await navigate(report, `document.querySelectorAll('#device-table tbody tr').length > 0`);
  assert.equal(await evaluate(`document.querySelector('#page-overview').hidden`), false);
  const devices = await evaluate(`JSON.parse(document.getElementById('report-data').textContent).devices.length`);
  assert(devices > 0, 'Expected observed device data');
  await screenshot('dashboard-desktop.png');
  checks.push('Standalone report opens with live observed data');

  for (const name of ['overview', 'connectivity', 'peripherals', 'devices', 'status', 'evidence']) {
    await route(name);
    assert.equal(await evaluate(`document.querySelectorAll('main .page:not([hidden])').length || document.querySelectorAll('.page:not([hidden])').length`), 1);
    assert.equal(await evaluate(`document.body.scrollWidth <= innerWidth + 2`), true, 'Desktop overflow: ' + name);
  }
  checks.push('All dashboard sections navigate without overflow');
  await route('devices');
  assert.equal(await evaluate(`document.querySelectorAll('#device-table tbody tr').length`), devices);
  assert.deepEqual(await evaluate(`Array.from(document.querySelectorAll('#device-table th')).slice(0,5).map(x=>x.textContent.replace(/[↕↑↓]/g,'').trim().toLowerCase())`), ['deviceid','device name','model','group','registered date']);
  assert.equal(await evaluate(`document.querySelector('[data-page="runtime"]')===null&&document.getElementById('page-runtime')===null&&document.getElementById('page-devices').contains(document.getElementById('cpu-chart'))&&document.getElementById('page-devices').contains(document.getElementById('reboot-ledger'))`), true, 'CPU/runtime and reboot views were not merged into Devices');
  assert.equal(await evaluate(`(() => {const rows=JSON.parse(document.getElementById('report-data').textContent).devices;return Array.from(document.querySelectorAll('#device-table tbody tr')).every(tr=>{const cells=tr.querySelectorAll('td'),id=tr.querySelector('.device-link')?.textContent.trim(),d=rows.find(x=>x.device_id===id);return d&&(!d.label||cells[1].textContent.includes(d.label))&&(!d.model||cells[2].textContent.includes(d.model));});})()`), true, 'Device metadata does not match the embedded inventory');
  checks.push('Full DeviceID and sourced device name/model columns match the inventory');
  await evaluate(`(() => { const rows=JSON.parse(document.getElementById('report-data').textContent).devices; const input=document.getElementById('device-search'); input.value=rows[0].device_id; input.dispatchEvent(new Event('input',{bubbles:true})); })()`);
  assert.equal(await evaluate(`document.querySelectorAll('#device-table tbody tr').length`), 1);
  await evaluate(`document.getElementById('clear-filters').click()`);
  assert.equal(await evaluate(`document.querySelectorAll('#device-table tbody tr').length`), devices);
  await evaluate(`document.querySelector('#device-table th button').click()`);
  assert.equal(await evaluate(`document.querySelectorAll('#device-table tbody tr').length`), devices);
  checks.push('Device search, clear and table sorting work');
  await evaluate(`document.querySelector('#device-table tbody .device-link').click()`);
  assert.equal(await evaluate(`document.getElementById('device-dialog').open`), true);
  assert(await evaluate(`document.getElementById('device-dialog-body').innerText.length > 100`));
  await screenshot('device-detail.png');
  await evaluate(`document.getElementById('close-dialog').click()`);
  assert.equal(await evaluate(`document.getElementById('device-dialog').open`), false);
  checks.push('Device drilldown opens with evidence and closes');
  await require('./metric_period_browser.cjs')({evaluate,route,screenshot,checks});
  await evaluate(`globalThis.__qaReboot=JSON.parse(document.getElementById('report-data').textContent).reboot_history`);
  if (await evaluate(`__qaReboot?.available===true`)) {
    await evaluate(`globalThis.__qaRebootRangeRows=__qaReboot.events.filter(r=>globalThis.__qaMetricPeriods?r.period==='report_week':r.period!=='outside_window')`);
    const defaultRebootCount = await evaluate(`__qaRebootRangeRows.length`);
    assert.equal(await evaluate(`document.querySelectorAll('#reboot-table > .tablewrap > table > tbody > tr').length`), Math.min(defaultRebootCount,100));
    assert.deepEqual(await evaluate(`Array.from(document.querySelectorAll('#reboot-table th')).slice(0,5).map(x=>x.textContent.trim().toLowerCase())`), ['deviceid','device name','model','group','registered date']);
    if (defaultRebootCount > 100) {
      const firstReboot = await evaluate(`document.querySelector('#reboot-table tbody tr').textContent`);
      await evaluate(`document.getElementById('reboot-next').click()`);
      assert.notEqual(await evaluate(`document.querySelector('#reboot-table tbody tr').textContent`), firstReboot);
      await evaluate(`document.getElementById('reboot-prev').click()`);
    }
    for (const confidence of ['high','medium','low','unresolved']) {
      const expected = await evaluate(`__qaRebootRangeRows.filter(r=>r.confidence===${JSON.stringify(confidence)}).length`);
      await evaluate(`(() => {const s=document.getElementById('reboot-confidence-filter');s.value=${JSON.stringify(confidence)};s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
      assert((await evaluate(`document.getElementById('reboot-record-count').textContent`)).startsWith(expected.toLocaleString('en-GB')), 'Reboot confidence count mismatch: '+confidence);
    }
    await evaluate(`document.getElementById('reboot-clear-filters').click()`);
    const rebootDevice = await evaluate(`__qaRebootRangeRows[0]?.device_id`);
    if (rebootDevice) {
      await evaluate(`(() => {const s=document.getElementById('reboot-device-filter');s.value=${JSON.stringify(rebootDevice)};s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
      const expected = await evaluate(`__qaRebootRangeRows.filter(r=>r.device_id===${JSON.stringify(rebootDevice)}).length`);
      assert((await evaluate(`document.getElementById('reboot-record-count').textContent`)).startsWith(expected.toLocaleString('en-GB')));
      await evaluate(`document.querySelector('#reboot-table tbody details').open=true;document.querySelector('#reboot-table tbody details').scrollIntoView({block:'start'})`);
      assert(await evaluate(`document.querySelector('#reboot-table tbody details').innerText.includes('Conditional confidence')`));
      await screenshot('reboot-evidence.png');
      await evaluate(`document.getElementById('reboot-clear-filters').click();window.scrollTo(0,0)`);
    }
    checks.push('Selected-period reboot ledger, confidence/device filters, pagination and evidence work in Devices');
  }
  await route('status');
  await evaluate(`globalThis.__qaHistory=JSON.parse(document.getElementById('report-data').textContent).device_status_history`);
  const statusChanges = await evaluate(`__qaHistory?.state_changes?.length || 0`);
  if (await evaluate(`Boolean(__qaHistory?.available)`)) {
    assert(statusChanges > 0, 'Expected retained status changes in the live validation report');
    const first = await evaluate(`document.querySelector('#status-table tbody tr')?.innerText`);
    assert(first, 'Health status ledger is empty');
    if (statusChanges > 100) {
      await evaluate(`document.getElementById('status-next').click()`);
      assert.notEqual(await evaluate(`document.querySelector('#status-table tbody tr')?.innerText`), first);
      await evaluate(`document.getElementById('status-prev').click()`);
    }
    await evaluate(`(() => { const s=document.getElementById('status-kind-filter'); s.value='observed_change'; s.dispatchEvent(new Event('change',{bubbles:true})); })()`);
    const expectedErrors = await evaluate(`__qaHistory.state_changes.filter(x=>x.current_status==='ERROR').length`);
    await evaluate(`(() => { const s=document.getElementById('status-state-filter'); s.value='ERROR'; s.dispatchEvent(new Event('change',{bubbles:true})); })()`);
    const statusCounter = await evaluate(`document.getElementById('status-record-count').innerText`);
    assert(statusCounter.includes(expectedErrors.toLocaleString('en-GB')), 'ERROR filter count does not match retained status data');
    await evaluate(`(() => { const s=document.getElementById('status-state-filter'); s.value=''; s.dispatchEvent(new Event('change',{bubbles:true})); const input=document.getElementById('status-search'); input.value=__qaHistory.state_changes[0].device_id; input.dispatchEvent(new Event('input',{bubbles:true})); })()`);
    assert(await evaluate(`document.querySelectorAll('#status-table tbody tr').length > 0`));
    await evaluate(`(() => { const input=document.getElementById('status-search'); input.value=''; input.dispatchEvent(new Event('input',{bubbles:true})); const s=document.getElementById('status-cause-filter'); s.value='explicit_log_reason'; s.dispatchEvent(new Event('change',{bubbles:true})); })()`);
    const expectedExplicit = await evaluate(`__qaHistory.state_changes.filter(x=>x.evidence?.cause_basis==='explicit_log_reason').length`);
    assert((await evaluate(`document.getElementById('status-record-count').innerText`)).includes(expectedExplicit.toLocaleString('en-GB')));
    for (const basis of ['recorded_criterion_result', 'confirmed_template_comparison', 'correlated_metrics_only']) {
      await evaluate(`(() => {const s=document.getElementById('status-cause-filter');s.value=${JSON.stringify(basis)};s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
      const expected = await evaluate(`__qaHistory.state_changes.filter(x=>x.evidence?.cause_basis===${JSON.stringify(basis)}).length`);
      assert((await evaluate(`document.getElementById('status-record-count').innerText`)).includes(expected.toLocaleString('en-GB')), 'Cause-evidence filter count mismatch: '+basis);
      if (expected && basis !== 'correlated_metrics_only') {
        await evaluate(`document.querySelector('#status-table tbody details').open=true`);
        assert(await evaluate(`document.querySelectorAll('#status-table tbody details[open] .criterion-card').length>0`), 'Criterion evidence cards are missing');
        await evaluate(`document.querySelector('#status-table tbody details[open]').scrollIntoView({block:'center'})`);
        await screenshot('criterion-evidence.png');
        await evaluate(`window.scrollTo(0,0)`);
      }
    }
    await evaluate(`(() => { const s=document.getElementById('status-cause-filter'); s.value=''; s.dispatchEvent(new Event('change',{bubbles:true})); })()`);
    if (await evaluate(`__qaHistory.consecutive_replay?.available===true`)) {
      assert.equal(await evaluate(`__qaHistory.state_changes.filter(r=>['WARNING','ERROR'].includes(r.current_status)).every(r=>['likely','possible','unresolved'].includes(r.evidence?.replay?.status))`), true, 'A WARNING/ERROR change has no replay assessment');
      for (const replayStatus of ['likely','possible','unresolved']) {
        const expected = await evaluate(`__qaHistory.state_changes.filter(r=>['WARNING','ERROR'].includes(r.current_status)&&r.evidence?.replay?.status===${JSON.stringify(replayStatus)}).length`);
        await evaluate(`(() => {const s=document.getElementById('status-replay-filter');s.value=${JSON.stringify(replayStatus)};s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
        assert((await evaluate(`document.getElementById('status-record-count').innerText`)).includes(expected.toLocaleString('en-GB')), 'Replay filter count mismatch: '+replayStatus);
        if (expected && replayStatus !== 'unresolved') {
          await evaluate(`document.querySelector('#status-table tbody .replay-cell button').click()`);
          assert(await evaluate(`document.querySelector('#status-table tbody details').open`), 'Replay evidence did not open');
          assert(await evaluate(`document.querySelector('#status-table tbody .replay-detail').innerText.includes('Modeled count / required')`), 'Replay count progress is missing');
          await evaluate(`document.querySelector('#status-table tbody .replay-detail').scrollIntoView({block:'start'})`);
          await screenshot('consecutive-replay.png');
          await evaluate(`window.scrollTo(0,0)`);
        }
      }
      await evaluate(`(() => {const s=document.getElementById('status-replay-filter');s.value='';s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
      checks.push('Consecutive replay covers every WARNING/ERROR change; filters and evidence match saved results');
    }
    await screenshot('status-history.png');
    checks.push('Health status pagination, ERROR/device filters and explicit-cause filter match retained data');
  }
  await route('evidence');
  assert(await evaluate(`document.querySelectorAll('#requirements-list .requirement').length > 0`));
  assert(await evaluate(`document.getElementById('requirements-list').innerText.includes('Static device data')`));
  await screenshot('requirements.png');
  const links = await evaluate(`Array.from(document.querySelectorAll('a[download]')).map(a=>a.getAttribute('href'))`);
  for (const link of links.filter(link => !link.startsWith('blob:'))) {
    assert(!/^https?:/.test(link), 'Evidence download unexpectedly points outside this report');
    assert(fs.existsSync(path.resolve(path.dirname(report), link)), 'Missing evidence file: ' + link);
  }
  checks.push('Requirement gaps and evidence downloads are available');
  for (const width of [1024, 390, 320]) {
    await viewport(width, 1000);
    for (const name of ['overview', 'connectivity', 'peripherals', 'devices', 'status', 'evidence']) {
      await route(name);
      assert.equal(await evaluate(`document.body.scrollWidth <= innerWidth + 2`), true, width + 'px overflow: ' + name);
    }
    if (width === 390) { await route('overview'); await screenshot('dashboard-mobile.png'); }
  }
  checks.push('Responsive layouts verified at 1024px, 390px and 320px');
  await viewport(1440, 1050);
  await route('overview');
  const invalidSvg = await evaluate(`Array.from(document.querySelectorAll('svg')).some(s=>/NaN|Infinity/.test(s.outerHTML))`);
  assert.equal(invalidSvg, false);
  assert.deepEqual(errors, [], 'Browser console errors');
  assert.deepEqual(externalRequests, [], 'Standalone dashboard made an external request');
  const result = { passed: true, checks, observed_devices: devices, observed_status_changes: statusChanges,
    external_requests: 0, console_errors: 0,
    screenshots: ['dashboard-desktop.png', 'dashboard-mobile.png', 'device-detail.png', 'status-history.png', 'requirements.png'] };
  fs.writeFileSync(path.join(qa, 'browser-results.json'), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
})().catch(error => { console.error(error.message); process.exitCode = 1; }).finally(async () => {
  if (socket?.readyState === WebSocket.OPEN) {
    try { await call('Browser.close'); } catch {}
    socket.close();
  }
  if (browser.exitCode === null) browser.kill();
  for (const waiting of pending.values()) clearTimeout(waiting.timer);
});
