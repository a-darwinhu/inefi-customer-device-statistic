'use strict';
const assert=require('node:assert/strict');

module.exports=async function({evaluate,route,screenshot,viewport,checks}){
  await route('connectivity');
  const golden=await evaluate(`(() => {
    const r=JSON.parse(document.getElementById('report-data').textContent);
    window.__occurrenceQa={dynamic:r.connectivity_evidence,static:r.static_occurrences};
    const q=window.__occurrenceQa,stale=q.dynamic.observations.find(row=>row[4]===false),same=new Map();
    q.static.observations.forEach(row=>{const key=row[0]+'|'+row[1];if(!same.has(key))same.set(key,[]);same.get(key).push(row)});
    const duplicate=Array.from(same.values()).find(rows=>rows.length>1);
    return {dynamic:q.dynamic.observations.length,static:q.static.observations.length,
      stale:{id:q.dynamic.device_ids[stale[0]],time:stale[1],line:stale[6]},
      duplicate:{id:q.static.device_ids[duplicate[0][0]],time:duplicate[0][1],count:duplicate.length,lines:duplicate.map(row=>row[5])},
      id:q.dynamic.device_ids[0]};
  })()`);
  assert.equal(golden.dynamic,183279);assert.equal(golden.static,25710);
  const choose=(id,value,type='change')=>evaluate(`(() => {const n=document.getElementById(${JSON.stringify(id)});n.value=${JSON.stringify(value)};n.dispatchEvent(new Event(${JSON.stringify(type)},{bubbles:true}));})()`);
  const click=id=>evaluate(`document.getElementById(${JSON.stringify(id)}).click()`);
  const toggle=(kind,value)=>evaluate(`(() => {const n=document.getElementById('connection-history-show-'+${JSON.stringify(kind)});n.checked=${value};n.dispatchEvent(new Event('change',{bubbles:true}));})()`);
  const spans=()=>evaluate(`Array.from(document.querySelectorAll('#connection-history-timeline g[data-kind]')).map(n=>[n.dataset.deviceId,n.dataset.kind,n.dataset.startUtc,n.dataset.endUtc,n.dataset.flags])`);
  const verify=()=>evaluate(`(() => {
    const q=window.__occurrenceQa,key=value=>new Date(value).toISOString().slice(0,19)+'.'+(value.match(/\\.(\\d+)Z$/)?.[1]||'').padEnd(16,'0'),out={};
    document.querySelectorAll('#connection-history-timeline g[data-occurrence-track="true"]').forEach(track=>{
      const kind=track.dataset.occurrenceType,id=track.dataset.deviceId,source=q[kind],low=key(track.dataset.startUtc),high=key(track.dataset.endUtc);
      const rows=source.observations.filter(row=>source.device_ids[row[0]]===id&&key(row[1])>=low&&key(row[1])<high),groups=new Set(rows.map(row=>key(row[1])));
      const paths=Array.from(track.querySelectorAll('path[data-occurrence-glyphs]'));
      const retained=paths.reduce((sum,path)=>sum+Number(path.dataset.retainedCount),0),glyphs=paths.reduce((sum,path)=>sum+(path.getAttribute('d').match(/M/g)||[]).length,0);
      if(Number(track.dataset.occurrenceCount)!==rows.length||retained!==rows.length||Number(track.dataset.occurrenceGroups)!==groups.size||glyphs!==groups.size)throw Error('Occurrence loss: '+kind+' '+id);
      if(paths.some(path=>path.dataset.symbol!==(kind==='static'?'square':'tick')))throw Error('Occurrence shapes must differ');
      out[kind]=(out[kind]||0)+rows.length;
    });return out;
  })()`);
  const inspect=(kind,time)=>evaluate(`(() => {
    const track=document.querySelector('#connection-history-timeline g[data-occurrence-track="true"][data-occurrence-type="${kind}"]'),svg=track.closest('svg'),rect=svg.getBoundingClientRect(),a=Date.parse(track.dataset.startUtc),b=Date.parse(track.dataset.endUtc),x=32+(Date.parse(${JSON.stringify(time)})-a)/(b-a)*(960-32-20);
    const event=new MouseEvent('click',{bubbles:true,clientX:rect.left+x/960*rect.width,clientY:rect.top+100});track.dispatchEvent(event);
    const source=window.__occurrenceQa[${JSON.stringify(kind)}],rows=source.observations.filter(row=>source.device_ids[row[0]]===track.dataset.deviceId&&Date.parse(row[1])>=a&&Date.parse(row[1])<b),times=Array.from(new Set(rows.map(row=>row[1]))).sort();
    const actualPointerTime=a+Math.max(0,Math.min(1,((event.clientX-rect.left)/rect.width*960-32)/(960-32-20)))*(b-a);
    const nearest=times.reduce((best,stamp)=>Math.abs(Date.parse(stamp)-actualPointerTime)<Math.abs(Date.parse(best)-actualPointerTime)?stamp:best,times[0]);
    const chosen=document.querySelector('#connection-history-occurrence-evidence table').tBodies[0].rows[0].cells[1].textContent;
    if(!chosen.includes(nearest))throw Error('Track hit testing did not select the nearest real occurrence');
    // A month of timestamps can share pixels. The inspector steps to every
    // exact group even when an integer pointer coordinate lands beside it.
    const from=times.findIndex(stamp=>chosen.includes(stamp)),to=times.indexOf(${JSON.stringify(time)});
    if(from<0||to<0)throw Error('Requested occurrence missing from its source track');
    const button=document.getElementById(to>=from?'connection-history-occurrence-next':'connection-history-occurrence-prev');for(let n=0;n<Math.abs(to-from);n++)button.click();
  })()`);
  const evidence=()=>evaluate(`document.getElementById('connection-history-occurrence-evidence').textContent`);
  const keys=key=>evaluate(`(() => {const track=document.querySelector('#connection-history-timeline g[data-occurrence-track="true"][data-occurrence-type="static"]');track.dispatchEvent(new KeyboardEvent('keydown',{key:${JSON.stringify(key)},bubbles:true}));})()`);

  await click('connection-history-clear');await click('connection-history-review-reset');
  assert.equal(await evaluate(`document.getElementById('connection-history-show-dynamic').checked&&document.getElementById('connection-history-show-static').checked`),true);
  const totals={dynamic:0,static:0};
  for(;;){const page=await verify();for(const kind of Object.keys(totals))totals[kind]+=page[kind]||0;
    if(await evaluate(`document.getElementById('connection-history-timeline-next-devices').disabled`))break;
    await click('connection-history-timeline-next-devices');
  }
  assert.deepEqual(totals,{dynamic:golden.dynamic,static:golden.static},'All device pages must account for every retained source row');
  await choose('connection-history-device',golden.id);
  const original=await spans(),before=await verify();
  await toggle('dynamic',false);assert.equal(await evaluate(`document.querySelectorAll('g[data-occurrence-track="true"][data-occurrence-type="dynamic"]').length`),0);
  assert.equal((await verify()).static,before.static);assert.deepEqual(await spans(),original);
  await toggle('dynamic',true);await toggle('static',false);assert.equal(await evaluate(`document.querySelectorAll('g[data-occurrence-track="true"][data-occurrence-type="static"]').length`),0);
  assert.deepEqual(await spans(),original);await toggle('static',true);
  await choose('connection-history-state','false');assert.deepEqual(await verify(),before);assert.deepEqual(await spans(),original);await choose('connection-history-state','');
  await choose('metric-period-filter','report_week');await choose('connection-history-scope','selected_period');await verify();
  await choose('connection-history-timeline-zoom','24h');await verify();await choose('connection-history-timeline-zoom','6h');await verify();
  await click('connection-history-clear');await choose('connection-history-device',golden.stale.id);
  await inspect('dynamic',golden.stale.time);
  assert((await evidence()).includes(golden.stale.time),'Stale Dynamic Data must be inspectable');
  assert.equal(await evaluate(`document.querySelector('#connection-history-occurrence-evidence table').tBodies[0].rows[0].cells[3].textContent.includes('Occurrence only')`),true);
  await choose('connection-history-device',golden.duplicate.id);await inspect('static',golden.duplicate.time);
  assert((await evidence()).includes(golden.duplicate.time));
  assert.equal(await evaluate(`document.querySelector('#connection-history-occurrence-evidence table').tBodies[0].rows.length`),golden.duplicate.count,'Duplicate source rows were collapsed in the inspector');
  for(const line of golden.duplicate.lines)assert((await evidence()).includes(' : '+line));
  assert.equal(await evaluate(`Array.from(document.querySelector('#connection-history-occurrence-evidence table').tBodies[0].rows).every(n=>n.cells[3].textContent.includes('Never'))`),true);
  const selected=await evaluate(`document.getElementById('connection-history-occurrence-position').textContent`);
  await click('connection-history-occurrence-next');assert.notEqual(await evaluate(`document.getElementById('connection-history-occurrence-position').textContent`),selected);
  await click('connection-history-occurrence-prev');assert.equal(await evaluate(`document.getElementById('connection-history-occurrence-position').textContent`),selected);
  await keys('Home');assert.equal(await evaluate(`document.getElementById('connection-history-occurrence-prev').disabled`),true);
  await keys('End');assert.equal(await evaluate(`document.getElementById('connection-history-occurrence-next').disabled`),true);
  await keys('ArrowLeft');assert.equal(await evaluate(`document.getElementById('connection-history-occurrence-next').disabled`),false);
  await evaluate(`(() => {const n=document.getElementById('connection-history-review-focus');n.checked=true;n.dispatchEvent(new Event('change',{bubbles:true}));})()`);
  await verify();assert.equal(await evaluate(`document.querySelectorAll('path[data-occurrence-glyphs][data-review-focus-dimmed="true"]').length>0`),true);
  await choose('connection-history-timeline-zoom','24h');await verify();
  const scroll=()=>evaluate(`(() => {const n=document.getElementById('connection-history-timeline'),h=document.querySelector('.top');scrollTo(0,scrollY+n.getBoundingClientRect().top-h.getBoundingClientRect().height-12)})()`);
  await scroll();await screenshot('connection-all-occurrences.png');
  await viewport(390,1000);await scroll();assert.equal(await evaluate(`document.body.scrollWidth<=innerWidth+2`),true);await screenshot('connection-all-occurrences-mobile.png');
  await viewport(1440,1050);await click('connection-history-review-reset');await click('connection-history-clear');
  await choose('metric-period-filter','report_week');await evaluate(`delete window.__occurrenceQa`);
  checks.push('V1.5.1 draws all183279 Dynamic and25710 Static rows as exact-time tick/square groups across device pages, keeps stale/duplicate records inspectable, supports source details and keyboard stepping, and preserves connectivity under toggles, scope, zoom and UTC focus');
};
