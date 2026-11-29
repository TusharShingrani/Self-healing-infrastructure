"""Single-page live dashboard for the demo (no external assets)."""
PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HAProxy Self-Healing Demo</title>
<style>
:root{--bg:#0d1117;--panel:#151b23;--raised:#1c2430;--line:#2b3644;--text:#e6edf3;--muted:#8b9bb0;
--accent:#58a6ff;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--violet:#a371f7;--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
button{font:inherit;cursor:pointer;border-radius:6px;border:1px solid var(--line);background:var(--raised);color:var(--text);padding:7px 11px}
button:hover{border-color:var(--accent)}button.primary{background:var(--accent);color:#04121f;border-color:transparent;font-weight:600}
button.danger{border-color:#6e2a2a}button:disabled{opacity:.45;cursor:not-allowed}
h1{font-size:18px;margin:0}h2{font-size:13px;margin:0 0 10px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);font-weight:600}
.wrap{max-width:1480px;margin:0 auto;padding:16px}
header{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;margin-bottom:14px}
.sub{color:var(--muted);font-size:12px}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{border:0;border-radius:0;background:transparent;padding:7px 12px}.seg button.on{background:var(--accent);color:#04121f;font-weight:600}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-weight:600;font-size:12px;border:1px solid var(--line)}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.info{color:var(--accent)}.vio{color:var(--violet)}.mut{color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-bottom:12px}
.kpi,.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px}
.kpi{padding:12px 14px}.kpi .v{font:600 24px var(--mono)}.kpi .l{color:var(--muted);font-size:12px}
.grid{display:grid;grid-template-columns:minmax(0,2fr) minmax(300px,1fr);gap:12px}
.panel{padding:14px;margin-bottom:12px;min-width:0}
canvas{width:100%;height:220px;display:block}
.legend{display:flex;flex-wrap:wrap;gap:12px;font-size:12px;color:var(--muted);margin-top:6px}.legend i{display:inline-block;width:10px;height:3px;margin-right:5px;vertical-align:middle}
.servers{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:8px}
.srv{background:var(--raised);border:1px solid var(--line);border-radius:8px;padding:10px;font-size:12px}
.srv .n{display:flex;justify-content:space-between;align-items:center;font-weight:600;font-size:13px;margin-bottom:6px}
.badge{font-size:10px;padding:2px 6px;border-radius:4px;border:1px solid var(--line);color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.row{display:flex;justify-content:space-between;color:var(--muted)}.row b{color:var(--text);font:500 12px var(--mono)}
.bar{height:6px;background:#0b0f14;border-radius:3px;overflow:hidden;margin-top:3px}.bar i{display:block;height:100%;background:var(--accent)}
.chaos{display:grid;grid-template-columns:1fr 1fr;gap:6px}.chaos button{text-align:left;font-size:12px;padding:8px}
.chaos small{display:block;color:var(--muted);font-size:11px}
.inc{background:var(--raised);border:1px solid var(--line);border-radius:10px;padding:12px;margin-bottom:10px}
.inc-h{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;align-items:baseline}
.inc-h b{font-size:15px}
.steps{display:flex;gap:4px;margin:10px 0;flex-wrap:wrap}
.step{flex:1;min-width:76px;text-align:center;font-size:11px;padding:5px 4px;border-radius:5px;background:#0b0f14;color:var(--muted);border:1px solid var(--line)}
.step.done{color:var(--ok);border-color:#22502c}.step.now{color:#04121f;background:var(--accent);border-color:var(--accent);font-weight:700}
.step.fail{color:var(--bad);border-color:#6e2a2a}
.ev{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.ev span{font:11px var(--mono);background:#0b0f14;border:1px solid var(--line);border-radius:4px;padding:2px 6px;color:#c9d6e3}
.opt{display:grid;grid-template-columns:22px 1fr;gap:6px;padding:6px 0;border-top:1px dashed var(--line);font-size:12px}
.opt .t{font-weight:600}.opt .r{color:var(--muted)}
.log{max-height:420px;overflow:auto;font-size:12px}
.log div{display:grid;grid-template-columns:64px 78px 1fr;gap:8px;padding:4px 0;border-bottom:1px solid #1d2632}
.log time{color:var(--muted);font-family:var(--mono)}.stage{font:600 10px var(--mono);text-transform:uppercase;letter-spacing:.04em}
table{width:100%;border-collapse:collapse;font-size:12px}th,td{text-align:left;padding:6px;border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:500}
.empty{color:var(--muted);font-size:13px;padding:6px 0}
.story{font-size:12px;color:var(--muted);margin-top:8px}
.toast{position:fixed;bottom:16px;right:16px;background:var(--raised);border:1px solid var(--line);padding:10px 14px;border-radius:8px;max-width:420px;display:none}
@media (max-width:980px){.grid{grid-template-columns:1fr}.kpis{grid-template-columns:repeat(2,1fr)}}
</style></head><body><div class="wrap">
<header>
  <div><h1>HAProxy self-healing <span class="sub" id="env">live demo &middot; real HAProxy, real replicas, real traffic</span></h1>
  <div class="sub">Monitor &rarr; Analyse &rarr; Plan &rarr; Execute &rarr; Verify &rarr; Learn. Inject a fault and watch the loop close.</div></div>
  <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
    <span id="status" class="pill mut"><span class="dot"></span>connecting</span>
    <div class="seg" id="modes">
      <button data-mode="observe" title="Diagnose and plan, execute nothing">Observe</button>
      <button data-mode="assist" title="Low-risk repairs run; others ask you">Assist</button>
      <button data-mode="auto" title="Reviewed low and medium risk repairs run automatically">Auto</button>
    </div>
  </div>
</header>
<section class="kpis">
  <div class="kpi"><div class="l">User success (3 s)</div><div class="v" id="k-success">-</div></div>
  <div class="kpi"><div class="l">p95 latency</div><div class="v" id="k-p95">-</div></div>
  <div class="kpi"><div class="l">Throughput</div><div class="v" id="k-rps">-</div></div>
  <div class="kpi"><div class="l">Replicas (max)</div><div class="v" id="k-rep">-</div></div>
  <div class="kpi"><div class="l">Repairs in budget window</div><div class="v" id="k-budget">-</div></div>
</section>
<div class="grid">
<main>
  <section class="panel"><h2>What users experience</h2><canvas id="chart" height="220"></canvas>
    <div class="legend"><span><i style="background:var(--ok)"></i>success %</span><span><i style="background:var(--violet)"></i>p95 ms</span>
    <span><i style="background:var(--muted)"></i>SLO</span><span><i style="background:var(--bad)"></i>chaos</span><span><i style="background:var(--accent)"></i>repair</span>
    <span><i style="background:var(--ok);height:8px;width:3px"></i>verified</span><span><i style="background:var(--warn)"></i>rollback / revert</span></div></section>
  <section class="panel"><h2>Incidents being healed</h2><div id="incidents"></div></section>
  <section class="panel"><h2>Backend as HAProxy sees it (plus direct probes)</h2><div class="servers" id="servers"></div></section>
  <section class="panel"><h2>Reasoning log</h2><div class="log" id="log"></div></section>
</main>
<aside>
  <section class="panel" id="env-note" hidden><h2>Fault injection</h2><p class="sub" id="env-text" style="margin:0"></p></section>
  <section class="panel" id="tour-panel"><h2>Guided tour</h2>
    <p class="sub" style="margin-top:0">Runs every scenario in order: inject, heal, verify, revert, then the next one.</p>
    <button class="primary" id="tour">Run the guided tour</button> <span id="tour-status" class="sub"></span>
    <div id="results"></div></section>
  <section class="panel" id="chaos-panel"><h2>Chaos: inject a fault</h2><div class="chaos" id="chaos"></div>
    <div style="margin-top:8px"><button id="clear">Clear all injected faults</button></div>
    <div class="story" id="story"></div></section>
  <section class="panel"><h2>What it has learned</h2><div id="knowledge"></div></section>
  <section class="panel"><h2>Recently closed</h2><div id="closed"></div></section>
  <section class="panel"><h2>Repair ladders</h2><div id="ladders" class="sub"></div></section>
</aside>
</div></div>
<div class="toast" id="toast"></div>
<div id="login" style="position:fixed;inset:0;background:rgba(5,8,12,.85);display:none;place-items:center">
<form class="panel" style="width:min(360px,92vw)" onsubmit="signIn(event)"><h2>Sign in</h2>
<p class="sub">Paste the private operator token.</p><input id="token" type="password" autocomplete="off" style="width:100%;padding:8px;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:6px">
<div style="margin-top:10px"><button class="primary">Sign in</button></div></form></div>
<script>
const $=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const STAGE={monitor:'info',analyse:'vio',plan:'info',execute:'info',verify:'ok',rollback:'warn',escalate:'bad',knowledge:'mut',chaos:'bad'};
const FAULT_NAMES={replica_down:'Replica down',error_storm:'Error storm',slow_replica:'Slow replica',capacity_saturation:'Capacity saturation',
 source_port_exhaustion:'Source-port exhaustion',shared_dependency_failure:'Shared dependency failure',unexplained_degradation:'Unexplained degradation',
 health_check_mismatch:'Health-check mismatch',telemetry_unavailable:'Telemetry unavailable'};
let state=null,stories={};
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
 const d=await r.json().catch(()=>({}));toast(r.ok?(d.message||'Done'):(d.error||'Refused'),!r.ok);return d}
function toast(t,bad){const e=$('toast');e.textContent=t;e.style.borderColor=bad?'var(--bad)':'var(--line)';e.style.display='block';clearTimeout(e._t);e._t=setTimeout(()=>e.style.display='none',3500)}
const fmtT=t=>new Date(t*1000).toLocaleTimeString([], {hour12:false});
function stagesFor(i){
 const s=i.state, failed=(i.attempts||[]).some(a=>a.outcome==='rolled_back'||a.outcome==='failed');
 const order=['Detect','Confirm','Plan','Act','Verify','Recovered'];
 const at={confirming:1,planning:2,queued:2,awaiting_approval:2,observing:2,verifying:4,mitigated:5,resolved:6,escalated:-1}[s]??1;
 return order.map((n,k)=>{let c='';if(at===-1){c=k<3?'done':(k===3&&failed?'fail':'')} else if(k<at)c='done'; else if(k===at)c='now';
  if(n==='Recovered'&&s==='mitigated')n='Recovered (lease held)';return `<div class="step ${c}">${n}</div>`}).join('')}
function stateLabel(i){return {confirming:['Confirming','info'],planning:['Planning','info'],queued:['Queued: one change at a time','mut'],
 awaiting_approval:['Needs your approval','warn'],observing:['Observe mode: plan only','mut'],verifying:['Verifying recovery','info'],
 mitigated:['Recovered, temporary repair held','ok'],escalated:['Escalated to a person','bad']}[i.state]||[i.state,'mut']}
function renderIncident(i){
 const [label,cls]=stateLabel(i), f=i.finding||{}, plan=i.plan||{};
 const ev=Object.entries(f.evidence||{}).map(([k,v])=>`<span>${esc(k)}=${esc(typeof v==='object'?JSON.stringify(v):v)}</span>`).join('');
 const opts=(plan.options||[]).map(o=>{const mark={chosen:'<span class="info">&#9654;</span>',fallback:'<span class="mut">&#9675;</span>',blocked:'<span class="bad">&#10005;</span>',tried:'<span class="warn">&#8635;</span>'}[o.status]||'';
  const rec=o.record&&o.record.attempts?` &middot; history ${o.record.successes}/${o.record.attempts} verified`:'';
  return `<div class="opt"><div>${mark}</div><div><span class="t">${esc(o.action)}</span> <span class="badge">${esc(o.risk)} risk</span> <span class="r">${esc(o.status)}${rec}</span>
  <div class="r">${esc(o.status==='chosen'?(o.why||''):o.reason||'')}</div>${o.status==='chosen'&&o.reason?`<div class="r">Safety check: ${esc(o.reason)}</div>`:''}
  ${o.learned?`<div class="warn">Learned: ${esc(o.learned)}</div>`:''}${o.params?`<div class="ev"><span>${esc(JSON.stringify(o.params))}</span></div>`:''}</div></div>`}).join('');
 const atts=(i.attempts||[]).map(a=>`<div class="r" style="font-size:12px">&bull; ${esc(a.action)}: <b class="${a.outcome==='verified'?'ok':a.outcome==='running'?'info':'warn'}">${esc(a.outcome)}</b> ${esc(a.detail||'')}</div>`).join('');
 const btns=i.state==='awaiting_approval'?`<button class="primary" onclick="post('/api/approve',{id:${i.id}})">Approve ${esc(plan.action)}</button> <button onclick="post('/api/decline',{id:${i.id}})">Decline, try next option</button>`
  :i.state==='escalated'?`<button onclick="post('/api/acknowledge',{id:${i.id}})">Acknowledge</button>`:'';
 const last=(i.timeline||[]).slice(-1)[0];
 return `<div class="inc"><div class="inc-h"><div><b>#${i.id} ${esc(FAULT_NAMES[i.fault]||i.fault)}</b> <span class="sub">on ${esc(i.subject)}</span></div><span class="pill ${cls}"><span class="dot"></span>${esc(label)}</span></div>
 <div class="steps">${stagesFor(i)}</div><div>${esc(f.summary)}</div><div class="ev">${ev}</div>
 ${opts?`<div style="margin-top:6px"><div class="sub">Ranked repair options (least disruptive first, reordered by what has worked here)</div>${opts}</div>`:''}
 ${atts?`<div style="margin-top:6px">${atts}</div>`:''}${last?`<div class="story">Latest: ${esc(last.text)}</div>`:''}<div style="margin-top:8px">${btns}</div></div>`}
function renderServers(obs){
 if(!obs||!obs.servers.length){$('servers').innerHTML='<div class="empty">No telemetry</div>';return}
 $('servers').innerHTML=obs.servers.map(s=>{const st=s.admin!=='ready'?(s.admin==='drain'?['DRAIN','warn']:['MAINT','mut']):s.status.startsWith('UP')?['UP','ok']:['DOWN','bad'];
  const d=s.direct||{};const pool=s.pool_size?Math.max(0,s.pool_used)/s.pool_size:0;
  return `<div class="srv"><div class="n"><span>${esc(s.name)}</span><span class="pill ${st[1]}" style="padding:1px 7px"><span class="dot"></span>${st[0]}</span></div>
  <div class="row"><span>role</span><span class="badge">${esc(s.role)}</span></div>
  <div class="row"><span>check</span><b>${esc(s.check||'-')}</b></div>
  <div class="row"><span>direct probe</span><b class="${d.ok?'':'bad'}">${d.ok?Math.round(d.latency_ms)+' ms':esc(d.error||'failed')}</b></div>
  <div class="row"><span>workers busy / queued</span><b>${d.ok?`${d.busy}/${d.workers} &middot; ${d.waiting}`:'-'}</b></div>
  <div class="row"><span>sessions</span><b>${s.scur}</b></div>
  <div class="row"><span>5xx / conn err (total)</span><b>${s.hrsp_5xx} / ${s.econ}</b></div>
  <div class="row"><span>source ports</span><b>${s.pool_used<0?'n/a':s.pool_used}/${s.pool_size}</b></div>
  <div class="bar"><i style="width:${Math.round(pool*100)}%;background:${pool>=.9?'var(--bad)':pool>.6?'var(--warn)':'var(--accent)'}"></i></div></div>`}).join('')}
function drawChart(){
 const c=$('chart'),dpr=window.devicePixelRatio||1,w=c.clientWidth,h=220;c.width=w*dpr;c.height=h*dpr;const g=c.getContext('2d');g.scale(dpr,dpr);g.clearRect(0,0,w,h);
 const pts=(state.series||[]).filter(p=>p.requests>0);if(pts.length<2)return;
 const t1=state.time,t0=t1-Math.min(300,Math.max(60,t1-pts[0].t)),X=t=>40+(w-80)*(t-t0)/(t1-t0),pad=14,H=h-pad*2;
 const pmax=Math.max(state.slo.p95_ms*2,...pts.map(p=>p.p95))*1.05;
 g.font='11px system-ui';g.fillStyle='#8b9bb0';g.strokeStyle='#2b3644';g.lineWidth=1;
 [0,.5,1].forEach(f=>{const y=pad+H*(1-f);g.beginPath();g.moveTo(40,y);g.lineTo(w-40,y);g.stroke();g.fillText(Math.round(f*100)+'%',4,y+4);g.fillText(Math.round(f*pmax)+'ms',w-38,y+4)});
 const ys=v=>pad+H*(1-v),yp=v=>pad+H*(1-v/pmax);
 g.setLineDash([4,4]);g.strokeStyle='#8b9bb0';g.beginPath();g.moveTo(40,ys(state.slo.success));g.lineTo(w-40,ys(state.slo.success));g.stroke();
 g.beginPath();g.moveTo(40,yp(state.slo.p95_ms));g.lineTo(w-40,yp(state.slo.p95_ms));g.stroke();g.setLineDash([]);
 for(const e of state.events){if(e.t<t0)continue;let col=null;
  if(e.stage==='chaos')col='#f85149';else if(e.stage==='execute'&&e.text.startsWith('Running'))col='#58a6ff';else if(e.stage==='verify'&&e.text.startsWith('Verified'))col='#3fb950';else if(e.stage==='rollback')col='#d29922';else if(e.stage==='escalate')col='#f85149';
  if(!col)continue;g.strokeStyle=col;g.globalAlpha=.75;g.lineWidth=e.stage==='verify'?3:1.5;g.beginPath();g.moveTo(X(e.t),pad);g.lineTo(X(e.t),h-pad);g.stroke();g.globalAlpha=1;g.lineWidth=1}
 const line=(f,col,wd)=>{g.strokeStyle=col;g.lineWidth=wd;g.beginPath();pts.forEach((p,k)=>{if(p.t<t0)return;const x=X(p.t),y=f(p);k?g.lineTo(x,y):g.moveTo(x,y)});g.stroke()};
 line(p=>yp(p.p95),'#a371f7',1.5);line(p=>ys(p.success),'#3fb950',2.2)}
function render(){
 const s=state,o=s.observation,c=o?o.client:null;
 const local=Object.keys(s.faults||{}).length>0;$('chaos-panel').hidden=!local;$('tour-panel').hidden=!local;
 if(s.environment){$('env').textContent=s.environment.name;$('env-note').hidden=false;$('env-text').textContent=s.environment.note}
 document.querySelectorAll('#modes button').forEach(b=>b.classList.toggle('on',b.dataset.mode===s.mode));
 const needs=s.incidents.some(i=>i.state==='awaiting_approval'||i.state==='escalated'),healing=s.incidents.some(i=>i.state!=='mitigated');
 const st=$('status');st.className='pill '+(needs?'bad':healing?'warn':s.leases.length?'info':'ok');
 st.innerHTML='<span class="dot"></span>'+(needs?'Needs you':healing?'Healing':s.leases.length?'Healthy (temporary repair held)':'Healthy');
 if(c&&c.requests){$('k-success').textContent=(c.success_rate*100).toFixed(1)+'%';$('k-success').className='v '+(c.success_rate>=s.slo.success?'ok':'bad');
  $('k-p95').textContent=Math.round(c.p95_ms)+' ms';$('k-p95').className='v '+(c.p95_ms<=s.slo.p95_ms?'ok':'bad');$('k-rps').textContent=Math.round(c.rps)+' rps'}
 else{$('k-success').textContent='no traffic';$('k-success').className='v bad'}
 if(o){const reps=new Set(o.servers.map(x=>x.replica));$('k-rep').textContent=reps.size+' ('+o.max_replicas+')'}
 $('k-budget').textContent=s.budget.used+' / '+s.budget.limit;
 $('incidents').innerHTML=s.incidents.length?s.incidents.map(renderIncident).join(''):'<div class="empty">No open incidents. Inject a fault from the chaos panel, or run the guided tour.</div>';
 renderServers(o);
 $('log').innerHTML=s.events.slice().reverse().map(e=>`<div><time>${fmtT(e.t)}</time><span class="stage ${STAGE[e.stage]||''}">${esc(e.stage)}${e.incident?' #'+e.incident:''}</span><span>${esc(e.text)}</span></div>`).join('');
 $('knowledge').innerHTML=s.knowledge.length?`<table><tr><th>Fault</th><th>Repair</th><th>Verified</th><th>Mean recovery</th></tr>${s.knowledge.map(k=>`<tr><td>${esc(FAULT_NAMES[k.fault]||k.fault)}</td><td>${esc(k.action)}</td><td>${k.successes}/${k.attempts}</td><td>${k.successes?(k.recovery_seconds/k.successes).toFixed(1)+' s':'-'}</td></tr>`).join('')}</table>`:'<div class="empty">Nothing yet. Every verified or failed repair is recorded and changes how the ladder is ordered.</div>';
 $('closed').innerHTML=s.closed.length?s.closed.slice(0,8).map(i=>`<div style="padding:4px 0;border-bottom:1px solid var(--line);font-size:12px"><b>#${i.id} ${esc(FAULT_NAMES[i.fault]||i.fault)}</b> <span class="sub">${esc(i.subject)} &middot; ${esc(i.state)}</span><div class="sub">${esc(i.outcome)}</div></div>`).join(''):'<div class="empty">None yet</div>';
 $('ladders').innerHTML=Object.entries(s.ladders).map(([f,l])=>`<div><b style="color:var(--text)">${esc(FAULT_NAMES[f]||f)}</b>: ${l.map(esc).join(' &rarr; ')} &rarr; escalate</div>`).join('')+'<div style="margin-top:4px"><b style="color:var(--text)">Shared dependency / unexplained</b>: no automatic repair; escalate with evidence</div>';
 const sc=s.scenario;$('tour').disabled=sc.status!=='idle'||!!sc.name&&sc.status!=='idle';$('tour-status').textContent=sc.status!=='idle'?`${sc.name}: ${sc.status}`:'';
 $('results').innerHTML=sc.results.length?`<table style="margin-top:8px"><tr><th>Scenario</th><th>Repairs</th><th>Recovered</th><th></th></tr>${sc.results.map(r=>`<tr><td>${esc(r.title)}</td><td>${esc(r.actions.map(a=>a[0]+' ('+a[1]+')').join(', ')||(r.escalated?'escalated':'-'))}</td><td>${r.recovered_s==null?'-':r.recovered_s+' s'}</td><td class="${r.passed?'ok':'bad'}">${r.passed?'pass':'fail'}</td></tr>`).join('')}</table>`:'';
 if(local&&!$('chaos').childElementCount){stories=Object.fromEntries(s.scenarios.map(x=>[x.fault,x.story]));
  $('chaos').innerHTML=Object.entries(s.faults).map(([k,v])=>`<button data-fault="${esc(k)}">${esc(v)}<small>${esc(k)}</small></button>`).join('');
  $('chaos').querySelectorAll('button').forEach(b=>{b.onclick=()=>post('/api/fault',{kind:b.dataset.fault});b.onmouseenter=()=>$('story').textContent=stories[b.dataset.fault]||''})}
 drawChart()}
async function signIn(e){e.preventDefault();const r=await fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:$('token').value})});
 if(r.ok){$('login').style.display='none';$('token').value=''}else toast('Invalid token',true)}
async function poll(){try{const r=await fetch('/api/state');if(r.status===401){$('login').style.display='grid';setTimeout(poll,1500);return}state=await r.json();render()}catch(e){const st=$('status');st.className='pill bad';st.innerHTML='<span class="dot"></span>disconnected'}setTimeout(poll,1000)}
document.querySelectorAll('#modes button').forEach(b=>b.onclick=()=>post('/api/mode',{mode:b.dataset.mode}));
$('clear').onclick=()=>post('/api/clear');$('tour').onclick=()=>post('/api/tour');window.onresize=()=>state&&drawChart();poll();
</script></body></html>'''
