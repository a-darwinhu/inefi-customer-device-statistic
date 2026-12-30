'use strict';
const assert = require('node:assert/strict');

module.exports = async function ({evaluate,route,screenshot,viewport,checks}) {
  await route('connectivity');
  const expected=await evaluate(`(() => {
    const r=JSON.parse(document.getElementById('report-data').textContent),h=r.connection_history,events=h.events;
    const id=events.some(e=>e.device_id==='0060ef430c01-bebf272fb1c93e07')?'0060ef430c01-bebf272fb1c93e07':events[0].device_id;
    const own=events.filter(e=>e.device_id===id),start=r.window.report_start_utc,end=r.window.end_utc;
    const within=(row,a,b)=>Date.parse(row.logged_at_utc)>=Date.parse(a)&&Date.parse(row.logged_at_utc)<Date.parse(b);
    const evidence=r.connectivity_evidence,dynamic=(evidence?.observations||[]).filter(row=>row[4]===true&&evidence.device_ids[row[0]]===id).map(row=>({logged_at_utc:row[1],source:'dynamic'}));
    const key=value=>new Date(value).toISOString().slice(0,19)+'.'+(value.match(/\\.(\\d+)Z$/)?.[1]||'').padEnd(16,'0');
    const prior=[...own,...dynamic].filter(e=>key(e.logged_at_utc)<key(start)).sort((a,b)=>key(a.logged_at_utc).localeCompare(key(b.logged_at_utc)));
    const week=own.filter(e=>within(e,start,end)),seed=prior.at(-1);
    return {id,manifest:h.source_manifest_sha256,fullStart:h.start_utc,fullEnd:h.end_utc,start,end,
      devices:new Set(events.map(e=>e.device_id)).size,total:own.length,falseCount:own.filter(e=>!e.connected).length,
      week,seed,own};
  })()`);
  const choose=(id,value,type='change')=>evaluate(`(() => {const n=document.getElementById(${JSON.stringify(id)});n.value=${JSON.stringify(value)};n.dispatchEvent(new Event(${JSON.stringify(type)},{bubbles:true}));})()`);
  const click=id=>evaluate(`document.getElementById(${JSON.stringify(id)}).click()`);
  const clear=()=>click('connection-history-clear');
  const laneIds=()=>evaluate(`Array.from(document.querySelectorAll('#connection-history-timeline .connection-timeline-row')).map(n=>n.dataset.deviceId)`);
  const axis=()=>evaluate(`(() => {const s=document.querySelector('#connection-history-timeline svg[data-start-utc]');return {start:s.dataset.startUtc,end:s.dataset.endUtc}})()`);
  const markers=()=>evaluate(`Array.from(document.querySelectorAll('#connection-history-timeline circle[data-state][data-logged-at]')).map(n=>({state:n.dataset.state,time:n.dataset.loggedAt,count:Number(n.dataset.retainedCount),opacity:n.getAttribute('opacity')}))`);
  const spans=()=>evaluate(`Array.from(document.querySelectorAll('#connection-history-timeline g[data-kind]')).map(n=>({kind:n.dataset.kind,state:n.dataset.state,start:n.dataset.startUtc,end:n.dataset.endUtc,flags:n.dataset.flags,uncertain:n.dataset.uncertain,left:n.dataset.leftCensored,right:n.dataset.rightCensored}))`);
  const scrollTimeline=()=>evaluate(`(() => {const n=document.getElementById('connection-history-timeline-zoom'),h=document.querySelector('.top');scrollTo(0,scrollY+n.getBoundingClientRect().top-h.getBoundingClientRect().height-16)})()`);
  await clear();
  await choose('connection-history-timeline-zoom','full');
  assert.equal(await evaluate(`document.querySelector('.dashboard-version').textContent`),'V1.5.1');
  assert.equal(await evaluate(`document.getElementById('connection-history-daily-chart')===null&&document.getElementById('connection-history-observation-chart')===null`),true,'Obsolete charts must be removed');
  assert.deepEqual(await axis(),{start:expected.fullStart,end:expected.fullEnd});
  if(expected.manifest==='07c931450bea138d8413f5788ab4ba21a1364c3dd4ee407440aa2c81abbe6d18'){
    const totals=()=>evaluate(`(() => {const n=document.getElementById('connection-history-timeline-summary');return {periods:Number(n.dataset.possiblePeriods),minutes:Number(n.dataset.possibleDeviceMinutes),fresh:Number(n.dataset.freshDynamicObservations)}})()`);
    let full=await totals();
    assert.equal(full.periods,10054);assert.equal(full.fresh,182977);assert(Math.abs(full.minutes-32965.31650201)<1e-6,'Full-fleet span sum differs from independent Decimal calculation');
    await choose('metric-period-filter','report_week');await choose('connection-history-scope','selected_period');
    const week=await totals();assert.equal(week.periods,2592);assert.equal(week.fresh,46317);assert(Math.abs(week.minutes-13182.831563)<1e-6,'Week span sum differs from independent Decimal calculation');
    await choose('connection-history-scope','full_window');
  }
  const firstPage=await laneIds();
  assert.equal(firstPage.length,Math.min(8,expected.devices));
  if(expected.devices>8){
    await click('connection-history-timeline-next-devices');
    const secondPage=await laneIds();
    assert(secondPage.every(id=>!firstPage.includes(id)),'Device pagination repeated the same lanes');
    await click('connection-history-timeline-prev-devices');
  }
  await scrollTimeline();
  await screenshot('connection-device-timelines.png');
  await viewport(390,1000);
  await scrollTimeline();
  assert.equal(await evaluate(`document.body.scrollWidth<=innerWidth+2`),true,'Timeline causes outer mobile overflow');
  await screenshot('connection-device-timelines-mobile.png');
  await viewport(1440,1050);

  await choose('connection-history-device',expected.id);
  assert.deepEqual(await laneIds(),[expected.id]);
  const fullMarkers=await markers();
  assert.equal(fullMarkers.reduce((sum,p)=>sum+p.count,0),expected.total,'Duplicate rows must remain in marker counts');
  assert(fullMarkers.every(p=>expected.own.some(e=>e.logged_at_utc===p.time&&String(e.connected)===p.state)),'A timeline marker was invented');
  const originalSpans=await spans();
  await choose('connection-history-state','false');
  assert.deepEqual(await spans(),originalSpans,'Boolean filtering must not erase reconnection boundaries');
  assert.equal((await markers()).reduce((sum,p)=>sum+p.count,0),expected.total);
  assert.equal(await evaluate(`Number(document.getElementById('connection-history-count').textContent.split(' matching')[0].replaceAll(',',''))`),expected.falseCount);
  assert((await markers()).filter(p=>p.state==='true').every(p=>Number(p.opacity)<.5),'Nonselected states should be dimmed, not removed');
  await choose('connection-history-order','oldest');
  assert.deepEqual(await spans(),originalSpans,'Raw-table order changed the timeline');
  await choose('connection-history-state','');
  await choose('connection-history-order','newest');
  if(expected.total>100){
    await click('connection-history-next');
    assert.deepEqual(await spans(),originalSpans,'Raw-row pagination changed the device timeline');
    await click('connection-history-prev');
  }

  await choose('metric-period-filter','report_week');
  await choose('connection-history-scope','selected_period');
  assert.deepEqual(await axis(),{start:expected.start,end:expected.end});
  const weekMarkers=await markers();
  assert.equal(weekMarkers.reduce((sum,p)=>sum+p.count,0),expected.week.length);
  if(expected.seed){
    const seeds=await evaluate(`Array.from(document.querySelectorAll('#connection-history-timeline [data-seeded="true"]')).map(n=>n.dataset.loggedAt)`);
    assert.deepEqual(seeds,[expected.seed.logged_at_utc]);
  }
  if(expected.manifest==='07c931450bea138d8413f5788ab4ba21a1364c3dd4ee407440aa2c81abbe6d18'){
    assert.equal(expected.week.length,142);
    const caseSpans=await spans(),a='2026-12-22T04:22:39.2693007Z',b='2026-12-22T06:30:20.6033588Z',c='2026-12-22T09:48:17.4676319Z',d='2026-12-22T09:48:44.69688Z';
    const covers=(s,start,end)=>Date.parse(s.start)<=Date.parse(start)&&Date.parse(s.end)>=Date.parse(end);
    for(const [start,end] of [[a,'2026-12-22T04:27:56.4610234Z'],[b,'2026-12-22T06:33:14.1903254Z'],[c,'2026-12-22T09:48:18.1294995Z']]){
      assert(caseSpans.some(s=>s.kind==='possible_disconnection'&&s.state==='false'&&s.start===start&&s.end===end),'Possible period did not close at the first qualified Dynamic Data log');
    }
    assert(caseSpans.some(s=>s.start===c&&s.flags.includes('dynamic_payload_precedes_opening_false')),'Subsecond receipt recovery must retain its payload-ordering caveat');
    assert(!caseSpans.some(s=>s.state==='false'&&covers(s,a,d)),'The old 326-minute case must not become one continuous false span');
    assert(!weekMarkers.some(p=>p.state==='true'&&[a,b,c].includes(p.time)),'SQL previous=True must not fabricate a True marker');
    await evaluate(`(() => {const n=Array.from(document.querySelectorAll('#connection-history-timeline g[data-kind="possible_disconnection"]')).find(n=>n.dataset.startUtc===${JSON.stringify(a)});n.dispatchEvent(new Event('click',{bubbles:true}));})()`);
    const evidence=await evaluate(`document.getElementById('connection-history-timeline-evidence').textContent`);
    assert(evidence.includes('2026-12-22T04:27:56.4610234Z')&&evidence.includes('Dynamic'),'Period inspection must identify its Dynamic Data recovery source');
  }
  await choose('connection-history-timeline-zoom','24h');
  const latest=await axis();
  assert(Date.parse(latest.end)-Date.parse(latest.start)<=86400000);
  const maxSteps=Math.ceil((Date.parse(expected.end)-Date.parse(expected.start))/86400000)-1;
  for(let i=0;i<maxSteps;i++)await click('connection-history-timeline-prev-window');
  const earliest=await axis();
  assert.equal(earliest.start,expected.start);
  const zoomRows=expected.own.filter(e=>Date.parse(e.logged_at_utc)>=Date.parse(earliest.start)&&Date.parse(e.logged_at_utc)<Date.parse(earliest.end));
  assert.equal((await markers()).reduce((sum,p)=>sum+p.count,0),zoomRows.length);
  await scrollTimeline();
  await screenshot('connection-device-timeline-detail.png');
  if(maxSteps>0){await click('connection-history-timeline-next-window');assert.notEqual((await axis()).start,earliest.start)}
  await choose('connection-history-timeline-zoom','6h');
  const six=await axis();
  assert(Date.parse(six.end)-Date.parse(six.start)<=21600000);
  await choose('connection-history-timeline-zoom','full');
  await choose('connection-history-search','__no_timeline_device__','input');
  assert.equal((await laneIds()).length,0);
  await clear();
  await choose('metric-period-filter','report_week');
  await choose('connection-history-timeline-zoom','full');
  assert((await evaluate(`document.querySelector('.connection-timeline-value').textContent`)).includes('visibility'));
  checks.push('V1.5 combines Event2100 and qualified Dynamic Data without losing raw markers, preserves shared UTC zoom/paging and seeds, closes T08 periods at verified fresh readings, and flags payload-before-False ordering');
};
