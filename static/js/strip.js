// shown only while momentum is stale or missing
function renderMomBanner(mm){
  const el=document.getElementById('momBanner'); if(!el)return;
  if(!mm||!mm.stale){el.style.display='none';return;}
  const age=mm.age_days==null?'':` (${mm.age_days} days old)`;
  const asof=mm.as_of?`as of <b>${mm.as_of}</b>${age}`:'<b>not yet computed</b>';
  const extra=mm.stale_count>1?` · ${mm.stale_count} holdings outdated`:'';
  el.className='banner tone t-warn'; el.style.display='block';
  el.innerHTML=`&#9888; Momentum ${asof}${extra} — click <b>&#9654; Run Daily (price/momentum)</b> to refresh.`;
}
// Command strip: four tiles (regime S9, market value S32/33, vs S&P S16/S35, philosophy
// S1/S42) and one line that turns them into today's action.
// tok = the tile's tone ('--bull' ...); the value is coloured by it, the edge shows it
// basis = a short line under the value that stays on phones (the sub-line hides at <=720px)
function stripTile(label,val,sub,tok,basis){const t=tok||'--line';return `<div class="stile" style="border-left-color:var(${t})"><div class="cap">${label}</div><b style="${tok?`color:color-mix(in srgb,var(${tok}) 75%,var(--ink))`:''}">${val}</b>${basis?`<div class="sub basis">${basis}</div>`:''}<div class="sub">${sub||''}</div></div>`;}
// the strip slot for one renderer: reveals the strip, lets the tiles join its grid
function stripSlot(id){
  const el=document.getElementById(id); if(!el)return null;
  const w=document.getElementById('cmdStrip'); if(w){w.style.display='';w.hidden=false;}
  el.style.cssText='display:contents';
  return el;
}
// plan 5b: SPY, gold and bitcoin Weinstein stages as one line in the Regime tile (no 5th tile)
const MKT_STAGE_SHORT={'SPY':'SPY','GLD':'ทอง','BTC-USD':'BTC'};
function marketStageLine(stages){
  if(!stages)return '';
  const parts=Object.keys(MKT_STAGE_SHORT).filter(k=>stages[k]).map(k=>{
    const st=stages[k], name=MKT_STAGE_SHORT[k];
    if(!st.stage)return `<span title="${esc((st.label||name)+': '+(st.reason||'ยังไม่มี stage'))}">${name} Stage &mdash;</span>`;
    return `<span title="${esc((st.label||name)+': '+stageTip(st))}">${name} <b style="color:color-mix(in srgb,var(${STAGE_TOK[st.stage]}) 75%,var(--ink))">Stage ${st.stage}</b></span>`;
  });
  return parts.length?`<span class="stg-mkt">${parts.join(' · ')}</span>`:'';
}
function renderMarket(mk){
  const el=stripSlot('mktRegime'); if(!el)return;
  if(!mk||!mk.regime){el.innerHTML=stripTile('Regime (S9)','&mdash;','กด &#9654; Run Daily เพื่อคำนวณ')+stripTile('Market value (S32/33)','&mdash;','ต้องมี regime ก่อน');return;}
  const off=mk.regime==='risk_off';
  const dist=(mk.dist_pct!=null)?`${signed(mk.dist_pct)}% vs 200-DMA`:'';
  const t1=stripTile('Regime (S9)',off?'&#9888; RISK-OFF':'&#9679; RISK-ON',
    dist+(off?' · momentum crash-prone — อย่าไล่ราคา':' · สัญญาณ momentum เชื่อถือได้ขึ้น'),
    off?'--bear':'--bull',marketStageLine(mk.stages));
  const v=mk.valuation||{}; let t2;
  if(v.regime){
    const col={cheap:'--bull',fair:'--muted',expensive:'--bear'}[v.regime]||'--muted';
    t2=stripTile('Market value (S32/33)',v.regime.toUpperCase(),
      `implied ERP ${v.implied_erp_pct}% · E/P ${v.earnings_yield_pct}% · Fed spread ${v.fed_spread_pct}% &rarr; ${esc(v.tilt||'')} (tilt ไม่ใช่สวิตช์เข้าออก)`
      +(v.rf_live===false?` <span class="warnc" style="font-weight:700" title="ดึงอัตรา 10Y ไม่ได้ จึงใช้ค่าสำรอง ${v.rf_pct}% — Fed spread อาจคลาดจากวันนี้">&#9888; Rf สำรอง ${v.rf_pct}%</span>`:''),
      col);
  }else t2=stripTile('Market value (S32/33)','&mdash;','ERP/PE ยังคำนวณไม่ได้ — เช็ค config');
  el.innerHTML=t1+t2;
}
// Which SPY return the realized comparison uses (pipeline/performance.view), said in a few
// words wherever "vs SPY" is shown (review C6/U4, round 3 V2): the basis that covers most
// of the calendar days leads, the price-return part follows in brackets. The longer notes
// (withholding, from which date, the newest days without a level, unlogged dividends) are
// on the Performance tab only (spyNotes).
const TH_MON=['ม.ค.','ก.พ.','มี.ค.','เม.ย.','พ.ค.','มิ.ย.','ก.ค.','ส.ค.','ก.ย.','ต.ค.','พ.ย.','ธ.ค.'];
// "2026-12-15" -> "15 ธ.ค."; the year only when it is not the year of `ref`
function thDay(d,ref){
  const m=/^(\d{4})-(\d{2})-(\d{2})/.exec(String(d||'')); if(!m)return esc(d||'');
  return `${+m[3]} ${TH_MON[+m[2]-1]}`+(ref&&String(ref).slice(0,4)!==m[1]?` ${m[1]}`:'');
}
function spyBasis(p){
  if(p.benchmark==='total_return')return 'SPY รวมปันผล';
  if(p.benchmark!=='mixed'||!p.benchmark_tr_from)return 'SPY ราคาอย่างเดียว';
  const ref=p.end, from=thDay(p.benchmark_tr_from,ref), head=!!p.start&&p.benchmark_tr_from>p.start, n=p.benchmark_tail||0;
  if(p.benchmark_tr_share>=0.5)
    return 'SPY รวมปันผล (ราคา'+[head?`ก่อน ${from}`:'',n?` ${n} วันล่าสุด`:''].filter(Boolean).join(' และ')+')';
  if(!n)return `SPY ราคา→รวมปันผล (ตั้งแต่ ${from})`;
  const to=p.benchmark_tr_to||'', same=to.slice(0,7)===p.benchmark_tr_from.slice(0,7);
  return `SPY ราคา (รวมปันผล ${same?+p.benchmark_tr_from.slice(8,10):from}–${thDay(to,ref)})`;
}
// the Performance tab's notes under the TWR card, one line each (server text, escaped)
function spyNotes(p){
  const out=[], w=p.benchmark_withholding;
  if(p.benchmark==='price_return')out.push('SPY ราคาอย่างเดียว = ไม่รวมปันผล'+(p.benchmark_note?' — '+p.benchmark_note:''));
  else{
    if(w)out.push(`SPY รวมปันผล = ปันผลของ SPY ลงทุนต่อหลังหักภาษี ${Math.round(w*100)}% เท่ากับที่ ledger หักปันผลหุ้นสหรัฐของคุณ`);
    if(p.benchmark_note)out.push(p.benchmark_note);
  }
  if(p.dividend_note)out.push(p.dividend_note);
  return out.map(esc);
}
function renderBenchmark(b,perf){
  const el=stripSlot('benchmark'); if(!el)return;
  const p=perf||{};
  if(p.status==='ok'&&p.spy_pct!=null){       // realized, deposits netted out (pipeline/performance.py)
    const te=p.tracking_error_pct!=null?` · TE ${nf(p.tracking_error_pct,1)}% · IR ${nf(p.information_ratio,2)}`:` · ${esc(p.note||'')}`;
    el.innerHTML=stripTile('ผลจริง vs SPY (TWR)',signed(p.active_pp)+'%',
      `พอร์ต ${signed(p.twr_pct)}% vs SPY ${signed(p.spy_pct)}% ตั้งแต่ ${esc(p.start)} (${p.days} วัน)${te}`,
      p.active_pp<0?'--warn':'--bull','vs '+spyBasis(p));
    return;
  }
  if(!b||(b.portfolio_12m==null&&b.market_12m==null)){el.innerHTML=stripTile('vs S&P 12M (S16/S35)','&mdash;','กด &#9654; Run Daily เพื่อคำนวณ');return;}
  const fmt=v=>v==null?'—':signed(v)+'%';
  const ex=b.excess_pp, lag=ex!=null&&ex<0;
  el.innerHTML=stripTile('vs S&P 12M (S16/S35)',ex==null?'&mdash;':signed(ex)+'%',
    `พอร์ต ${fmt(b.portfolio_12m)} vs S&amp;P ${fmt(b.market_12m)} · MV-weighted, illustrative — active ส่วนใหญ่แพ้ index หลังหัก cost/tax${p.note?' · ผลจริง: '+esc(p.note):''}`,
    lag?'--warn':'--bull');
}
function renderPhilosophy(p){
  const el=stripSlot('philosophy'); if(!el)return;
  if(!p||!p.running){el.innerHTML=stripTile('Philosophy (S1/S42)','&mdash;','ยังไม่มีข้อมูลพอร์ต');return;}
  const pr=p.profile||{};
  const sub=`ต่ำกว่ามูลค่า ${p.value_pct??'—'}% ของตัว · momentum ${p.strong_momentum_pct}% · GARP ${p.garp_candidates} — profile <b>${esc(pr.role||'?')}</b>/${esc(pr.horizon||'?')}/${esc(pr.tax_status||'?')}`
    +((p.notes&&p.notes.length)?` · <span class="down">${esc(p.notes.join(' · '))}</span>`:'')
    +` (แก้ profile: data/philosophy_profile.json)`;
  el.innerHTML=stripTile('Philosophy (S1/S42)',(p.fit_ok?'&#10003; ':'&#9888; ')+esc(p.running),sub,p.fit_ok?'--violet':'--bear');
}
// S42: the four tiles read as one sentence, "what to do today"
function renderSynth(d){
  const el=document.getElementById('stripSynth'); if(!el)return;
  const mk=(d&&d.market)||{}, v=mk.valuation||{}, b=(d&&d.benchmark)||{}, p=(d&&d.philosophy)||{};
  if(!mk.regime && !p.running){el.style.display='none';return;}
  const parts=[];
  if(mk.regime)parts.push(mk.regime==='risk_off'?'<b>ตลาด RISK-OFF</b> — crash guard เปิด ห้ามไล่ราคา':'ตลาด RISK-ON');
  if(v.regime==='fair')parts.push('valuation FAIR &rarr; <b>ไม่มี tilt</b>');
  else if(v.regime==='cheap')parts.push('<b>ตลาดถูก</b> &rarr; '+esc(v.tilt||''));
  else if(v.regime==='expensive')parts.push('<b>ตลาดแพง</b> &rarr; '+esc(v.tilt||''));
  if(p.running)parts.push(p.fit_ok?'พอร์ตตรงปรัชญา &rarr; เดินตามสัญญาณ DEEP ปกติ':'<b>&#9888; พอร์ตเพี้ยนจาก profile</b> — ทบทวนก่อนเทรดใหม่ (S42)');
  if(b.excess_pp!=null)parts.push('vs index '+signed(b.excess_pp)+'%'+(b.excess_pp<0?' — อย่าเพิ่ม turnover เพื่อไล่ตาม (S6/S35)':''));
  el.className='synth'; el.style.display='block';
  el.innerHTML='<b>วันนี้:</b> '+parts.join(' · ');
}
