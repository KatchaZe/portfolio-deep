// The My Portfolio tab: loading, the quota badge, the render entry point and the
// add / remove / refresh / daily actions. The card itself lives in card.js.

async function load(){
  try{
    const r=await fetch('/api/portfolio');
    if(r.status===401){document.getElementById('p1').innerHTML='<div class="empty"><b>This app is protected by a token.</b><span>Open <b>/?token=YOUR_APP_TOKEN</b> once (the APP_TOKEN you set on the server) — it will be remembered after that.</span></div>';return;}
    const d=await r.json();
    document.getElementById('ver').textContent='v'+(d.version||'7.3');
    renderQuota(d.quota); renderPortfolio(d);
  }catch(e){document.getElementById('p1').innerHTML='<div class="banner tone t-bear">&#9888; Could not load the portfolio ('+esc(String(e))+') — server may be cold-starting; retry in a few seconds.</div>';}
}
// "used N" and "FMP refused at HH:MM" are told apart: a refusal can come before the cap
function quotaText(q){
  const reset=q.reset_bkk?` · รีเซ็ต ${q.reset_bkk} น. เวลาไทย`:'';
  if(q.exhausted){
    const when=q.refused_at?`FMP ปฏิเสธเมื่อ ${q.refused_at} น.`:'FMP ปฏิเสธวันนี้';
    const sent=q.used>=q.cap?`ส่งไปครบ ${q.used} ครั้ง`:`ส่งไปแล้ว ${q.used} ครั้ง (ยังไม่ถึง ${q.cap})`;
    return `⛔ ${when} · ${sent} · refresh จะใช้ Yahoo/ข้อมูลรอบก่อน${reset}`;
  }
  return `FMP วันนี้ใช้ไป ${q.used}/${q.cap} ครั้ง (${q.pct}%)${reset} · holdings ${q.holdings} · เหลือ ${q.headroom_calls} ครั้ง ≈ ${q.headroom_tickers} หุ้น`
    +(q.per_ticker?` (${q.per_ticker} ครั้ง/หุ้น`+(q.reserved?`, กันไว้ ${q.reserved}`:'')+')':'')
    +(q.warn?' · ⚠ ใกล้ครบโควตา: เพิ่มหุ้นน้อยลงหรือ refresh ทีหลัง':'');
}
// the FMP plan-refusal cache and skipped sources, after the quota figures
function sourceNoteText(q){
  const parts=[];
  if(q.plan_refusals)parts.push(`แพ็กเกจ FMP ไม่ครอบคลุม ${q.plan_refusals} รายการ (จำไว้ ${q.plan_refusal_days} วัน ไม่ส่งซ้ำ) · วันนี้ประหยัด ${q.plan_saved_today||0} ครั้ง`);
  (q.source_notes||[]).forEach(n=>parts.push(n));
  // Alpha Vantage calls today (2026-12-16): the free 25/day ran out before the quarterly statements
  if(q.av){const k=Object.entries(q.av.by_kind||{}).map(([n,c])=>`${n} ${c}`).join(', ');
    parts.push(`Alpha Vantage วันนี้ ${q.av.n}/${q.av.cap} ครั้ง`+(q.av.refused_by_av?' (AV ปฏิเสธก่อนครบ หยุดส่งจนรีเซ็ตเที่ยงคืนเวลานิวยอร์ก = 12:00 น. ไทยช่วงนี้)':'')+(k?` (${k})`:'')+(q.av.last_refusal?` · ล่าสุดถูกปฏิเสธ: ${q.av.last_refusal}`:''));}
  return parts.length?' · '+parts.join(' · '):'';
}
function renderQuota(q){
  if(!q)return; const el=document.getElementById('quota');
  el.className='quota'+(q.warn?' warn':'');
  el.textContent=quotaText(q)+sourceNoteText(q);
}

function renderPortfolio(d){
  // Allocation and the Risk Desk read this for Portfolio MoS, the story and the cash stance
  const rows=d.rows||[], t=d.totals||{};
  rows.forEach(r=>{r._w=t.market_value&&r.market_value!=null?r.market_value/t.market_value*100:null;});
  window.__last={rows,market:d.market,benchmark:d.benchmark,philosophy:d.philosophy,totals:t};
  renderMomBanner(d.momentum_meta);
  renderAssumptions(d.market);
  renderMarket(d.market);
  renderBenchmark(d.benchmark,d.performance);
  renderPhilosophy(d.philosophy);
  renderSynth(d);
  const p1=document.getElementById('p1');
  if(!rows.length){p1.innerHTML='<div class="empty"><b>ยังไม่มีหุ้นในพอร์ต</b><span>เปิด "เครื่องมือ" ด้านบนแล้วเพิ่ม ticker + จำนวนหุ้น + ต้นทุน</span></div>';return;}
  p1.innerHTML=summaryBand(rows,t,d.benchmark,d.philosophy)+cardToolbar(rows.length);
  drawCards();
}
async function saveCash(){
  const v=document.getElementById('cashIn').value, sp=document.getElementById('spCash'), msg=document.getElementById('addMsg');
  if(v===''||Number(v)<0){msg.textContent='ใส่ยอด cash เป็น USD (0 ขึ้นไป)';return;}
  sp.style.display='inline-block';
  try{
    const r=await fetch('/api/cash?usd='+encodeURIComponent(v),{method:'POST'}); const d=await r.json();
    if(!r.ok){msg.textContent='✗ '+((d&&(d.detail||d.error))||r.status);return;}
    renderPortfolio(d.view); __riskCache=null; msg.textContent='✓ cash $'+Number(v).toLocaleString()+' saved';
    document.getElementById('cashIn').value='';
  }catch(e){msg.textContent='✗ '+e}finally{sp.style.display='none'}
}

async function addHolding(){
  const t=document.getElementById('t').value.trim().toUpperCase();
  const sh=document.getElementById('sh').value, ac=document.getElementById('ac').value;
  if(!t)return; const sp=document.getElementById('spA'),msg=document.getElementById('addMsg');
  sp.style.display='inline-block'; msg.textContent='Fetching '+t+'…';
  try{
    let u='/api/holding?ticker='+encodeURIComponent(t);
    if(sh!=='')u+='&shares='+encodeURIComponent(sh);
    if(ac!=='')u+='&avg_cost='+encodeURIComponent(ac);
    const r=await fetch(u,{method:'POST'}); const d=await r.json().catch(()=>null);
    if(r.status===401){msg.textContent='🔒 unauthorized — open /?token=YOUR_APP_TOKEN';return;}
    if(!r.ok||!d){msg.textContent='✗ '+((d&&(d.detail||d.error))||r.status);return;}
    renderPortfolio(d.view||d); if(d.quota)renderQuota(d.quota);
    const errs=(d.result&&d.result.errors)||[];
    msg.textContent=errs.length?('⚠ '+t+': '+errs.join('; ')):('✓ '+t+' added/updated');
    document.getElementById('t').value='';document.getElementById('sh').value='';document.getElementById('ac').value='';
  }catch(e){msg.textContent='✗ '+e}finally{sp.style.display='none'}
}
async function removeHolding(t){if(!confirm('Remove '+t+'?'))return;await fetch('/api/holding/remove?ticker='+encodeURIComponent(t),{method:'POST'});load();}

// a header run button: disabled with its spinner on while `work` runs; the summary line
// shows the busy text, then what `work` returns, or the error
async function runFromHeader(btnId,spinId,busyText,work){
  const b=document.getElementById(btnId),sp=document.getElementById(spinId),out=document.getElementById('summary');
  b.disabled=true;sp.style.display='inline-block';out.textContent=busyText;
  try{out.textContent=await work();}
  catch(e){out.textContent='Error: '+e}finally{b.disabled=false;sp.style.display='none'}
}
function refresh(){
  return runFromHeader('btnRefresh','spR','Refreshing fundamentals (SEC + FMP + Yahoo)…',async()=>{
    const d=await (await fetch('/api/refresh',{method:'POST'})).json();
    const rs=d.result||{};const rfWarn=rs.rf_live===false?' ⚠ Rf fallback (live 10Y yield unavailable)':'';
    const text=`Refreshed ${(rs.refreshed||[]).length}, errors ${(rs.errors||[]).length}, FMP calls ${rs.fmp_calls} (Rf ${rs.rf_pct}%${rfWarn}). ${(rs.errors||[]).join('; ')}`;
    renderPortfolio(d.view);renderQuota(d.quota);__riskCache=null;
    return text;
  });
}
// the line after Run Daily: which close is on file and whether it is a new one
function dailyText(r){
  if(!r||!r.total)return 'Run Daily เสร็จ · ยังไม่มีหุ้นในพอร์ต';
  if(!r.close_date)return '⚠ Run Daily ดึงราคาไม่ได้เลย — ลองใหม่อีกครั้ง';
  const day=r.close_date.slice(8,10)+'/'+r.close_date.slice(5,7);
  const miss=r.behind.length?` · ⚠ ยังไม่ได้ราคาวันนั้น: ${r.behind.join(', ')}`:'';
  return r.new_close?`✓ ราคาปิดล่าสุด ${day} · อัปเดต ${r.on_close}/${r.total} ตัว${miss}`
    :`ยังไม่มีราคาปิดใหม่ · ล่าสุด ${day} (ตลาดยังไม่ปิด วันหยุด หรือแหล่งราคายังไม่ส่ง)${miss}`;
}
function daily(){
  return runFromHeader('btnDaily','spD','Updating price + momentum (Yahoo)…',async()=>{
    const resp=await fetch('/api/daily',{method:'POST'});
    if(!resp.ok)throw new Error('HTTP '+resp.status);
    const d=await resp.json();
    renderPortfolio(d);__riskCache=null;
    return dailyText(d.daily);
  });
}
