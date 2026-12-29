// Value blocks on a holding card: anchor fair value, upside, the price-vs-value scale, the
// pre-profit (S20) panel, the reverse-DCF "priced-in" line and the valuation cross-checks
// (scenarios, story Monte Carlo, relative valuation) drawn as charts.

function methodShort(m){return (m||'').replace('Terminal-Anchored Reverse DCF','RevDCF').replace('Young-Company DCF (failure-adjusted)','YoungDCF').replace('Future Value Projection','FVP').replace('Fundamental PEG','PEG').replace('Justified PEG','PEG').replace('Excess Return Model','ExRet').replace('FCFF DCF','DCF')}
// what the FCFF DCF assumed, for the hover on its value
function dcfTip(x){
  const k=x.key_metrics||{}, s=(x.dcf||{}).sources||{};
  const gp=k.dcf_growth_path_pct&&k.dcf_growth_path_pct.length?k.dcf_growth_path_pct:[k.dcf_growth_pct??'?'];
  const parts=['FCFF DCF (Damodaran): revenue growth '+gp.join('%, ')+'% (ปีที่ 1'+(gp.length>1?'–'+gp.length:'')+') แล้วลดเป็นเส้นตรงสู่ g ระยะยาวในปีที่ '+(s.total_years||10)+(s.growth?' ('+s.growth+')':''),
    'operating margin เป้าหมาย '+(k.dcf_margin_target_pct??'?')+'%',
    'sales-to-capital '+(k.dcf_sales_to_capital??'?')+(s.sales_to_capital?' ('+s.sales_to_capital+')':''),
    'terminal value = '+(k.dcf_terminal_share_pct??'?')+'% ของมูลค่า'];
  if(s.moat_period)parts.push(s.moat_period+(s.value_at_5_5!=null?' (ถ้าใช้ 5 + 5 ปี = $'+s.value_at_5_5+')':''));
  if(k.crp_pct!=null)parts.push('country risk +'+k.crp_pct+'% ('+(k.crp_basis||'')+')');
  if(k.company_type&&k.company_type!=='standard')parts.push('model: '+k.company_type);
  return pp2pct(parts.join(' · '));
}
// "Ambitious — needs 31%/y ..." -> "Ambitious"
function verdictHead(v){return (v||'').split('—')[0].trim();}

// forward-EPS blend: source count, plus the min–max range when there is more than one
function consensusBadge(x){
  const n=x.forward_eps_n||0; if(!n||x.forward_eps==null)return '';
  const src=x.forward_eps_sources?Object.keys(x.forward_eps_sources).join(', '):'';
  const rng=(x.forward_eps_low!=null&&x.forward_eps_high!=null&&n>1)
    ? ` range $${x.forward_eps_low}–$${x.forward_eps_high} (${x.forward_eps_spread_pct}% spread)` : '';
  const tip=`fwd EPS $${x.forward_eps} · ${n} source${n>1?'s':''}: ${src}${rng}`;
  const tok=n>=2?(x.forward_eps_spread_pct!=null&&x.forward_eps_spread_pct>25?'--bear':'--bull'):'--muted';
  return ` ${chip('EPS×'+n,tok,esc(tip))}`;
}
// where the consensus came from, field by field (FMP primary, import file fallback /
// cross-check; the other way round when FMP answers in a non-USD currency), plus a warning chip when FMP and the import file are >5% apart
function srcName(p){
  const s=String(p||'');
  if(!s)return '–';
  const m=s.match(/^consensus-blend\((.*)\)$/);
  if(m)return m[1].split('+').map(srcName).join('+');
  if(s==='import')return 'Bigdata (นำเข้า)';
  if(/^(yahoo|alphavantage)\+/.test(s)){const i=s.indexOf('+');return srcName(s.slice(0,i))+' + '+srcName(s.slice(i+1));}
  if(/^import:/.test(s))return /bigdata/i.test(s)?'Bigdata (นำเข้า)':s.replace(/^import:/,'')+' (นำเข้า)';
  if(/fmp/.test(s))return 'FMP';
  if(/yahoo/.test(s))return 'Yahoo';
  if(/alphavantage|alpha vantage/i.test(s))return 'Alpha Vantage';
  if(/last-good/.test(s))return 'ค่ารอบก่อน';
  return s;
}
function consensusSourceChip(x){
  const c=x.consensus_sources; if(!c||!c.fields)return '';
  const f=c.fields, main=`รายได้ ${srcName(f.revenue)} · EPS ${srcName(f.eps)}`;
  const lines=[`รายได้: ${f.revenue||'–'}`,`EPS: ${f.eps||'–'}`,`EBIT: ${f.ebit||'–'}`];
  if(c.cross_check)lines.push(`ตรวจซ้ำกับ ${c.cross_check}`);
  (c.refusals||[]).forEach(r=>lines.push(`${r.source} ไม่ได้ใช้: ${r.reason}`));
  const tok=/^import:/.test(String(f.revenue||''))?'--warn':'--muted';
  let out=` ${chip(`consensus: ${esc(main)}`,tok,esc(lines.join(' · ')))}`;
  const d=c.disagreements||[];
  if(d.length)out+=` ${chip(`FMP ≠ ไฟล์นำเข้า ${d.length} จุด (>5%)`,'--bear',esc(`ใช้ค่า ${srcName(c.chosen)} ไม่ได้แทนที่ · `+d.map(z=>z.text).join(' · ')))}`;
  return out;
}
// the fair value's growth comes from history, not from an analyst path (Yahoo / FMP missing)
function noConsensusBadge(x){
  const k=x.key_metrics||{}; if(!k.no_consensus||x.anchor_value==null)return '';
  // D24: a row without an analyst path carries one notch more uncertainty
  return ` ${chip('ไม่มี consensus รองรับ','--warn',esc('growth ของ FCFF DCF มาจากประวัติของบริษัท ไม่มีประมาณการรายได้จากนักวิเคราะห์ (Yahoo / FMP / ไฟล์นำเข้า) รองรับ — ความไม่แน่นอนเลื่อนขึ้น 1 ขั้น จึงต้องการ MoS มากขึ้นก่อนเป็น BUY · '+(((x.dcf||{}).sources||{}).growth||'')))}`;
}
// the primary FV sits more than 40% from the median of the other methods (display only)
function fvOutlierBadge(x){
  const o=(x.key_metrics||{}).fv_outlier; if(!o||!o.flag||x.anchor_value==null)return '';
  return ` ${chip('ค่าหลักต่างจากวิธีเทียบอื่นมาก ตรวจสมมติฐาน','--warn',esc(`FV ${usd(x.anchor_value)} vs median ${usd(o.median)} ของ ${o.methods.join(', ')} (${o.gap_pct>0?'+':''}${nf(o.gap_pct,1)}%)`))}`;
}
// Every computed method (DCF / ExRet, FVP, PEG); ★ marks the anchor behind Upside. When the two are
// far apart the low–high span is a method conflict, not a confidence band, so say so.
function fvMethods(x){
  const alts=[];
  if(x.fv_dcf!=null){const bad=(x.dcf||{}).discarded;
    alts.push([bad?'DCF✗':'DCF',x.fv_dcf,bad?'ตัดทิ้ง: '+bad+' — น่าจะมาจาก input ที่ผิดปกติ (เช่น EBIT ที่มีรายการพิเศษ) ไม่ได้ใช้คิด upside และไม่อยู่ในช่วง low–high · '+dcfTip(x):dcfTip(x)]);}
  if(x.fv_excess_return!=null)alts.push(['ExRet',x.fv_excess_return,'Excess-return model (ธนาคาร/ประกัน): book equity + PV ของ (ROE − Ke) × book equity']);
  if(x.fv_fvp!=null)alts.push(['FVP',x.fv_fvp,'Future Value Projection']);
  if(x.fv_peg!=null)alts.push(['PEG',x.fv_peg,'Justified PEG']);
  return alts;
}
function fvClash(x){
  const dx=(x.key_metrics||{}).fv_disagreement_x;
  return dx?` <span class="warnc" style="font-weight:700;cursor:help" title="${esc('สองวิธีให้คำตอบห่างกัน '+dx+' เท่า — ช่วง low–high นี้คือ "วิธีไม่ตรงกัน" ไม่ใช่ "ช่วงความมั่นใจ" ให้ยึดวิธีหลัก (★) และอ่าน flag ประกอบ')}">&#9888; ต่างกัน ${dx}&times;</span>`:'';
}
// Margin of safety (V − P)/V, the one definition the score, gauge, advice and Risk Desk
// share; upside (V − P)/P is the return if price converges, shown underneath.
function mosOf(x){return x.mos_pct!=null?x.mos_pct:(x.upside_pct!=null&&x.upside_pct>-100?Math.round(x.upside_pct/(100+x.upside_pct)*1000)/10:null);}
function upsideCell(x){
  if(x.upside_pct!=null){
    const net=(x.net_upside_pct!=null)?` · net ${signed(x.net_upside_pct)}%`:'';
    return `<span title="Margin of safety = (Fair value − ราคา) / Fair value · บวก = ราคาต่ำกว่ามูลค่า">${upDownPct(mosOf(x))}</span>`
      +`<div class="note" title="upside = (FV − ราคา)/ราคา = ผลตอบแทนถ้าราคาวิ่งถึง FV · net = หลังค่าเทรด + ภาษี (Damodaran S6)">upside ${signed(x.upside_pct)}%${net}</div>`;
  }
  // "no upside" and "we cannot value this" are different answers: a pre-profit name
  // whose S20 DCF was not promoted to the anchor says why
  const yb=(x.young_dcf&&!x.young_dcf.promote)?x.young_dcf.blocked_reason:null;
  if(yb){
    return `<span title="${esc('Young-Company DCF (S20) ran but is informational only: '+yb)}" class="warnc" style="cursor:help">ตีมูลค่าไม่ได้ &#9432;</span>`
      +`<div class="note">${x.rev_verdict?esc(verdictHead(x.rev_verdict)):''}</div>`;
  }
  if(x.rev_verdict){
    // actual revenue growth next to the market-implied CAGR: performance vs expectation
    const act=(x.rev_actual_1y!=null)
      ? `<div class="note" title="Revenue growth ที่ทำได้จริงล่าสุด (1y) เทียบกับ implied CAGR ที่ตลาด price-in">actual ${signed(x.rev_actual_1y)}%/y${x.rev_implied_cagr!=null?` vs ${x.rev_implied_cagr}%`:''}</div>`:'';
    return `<span title="${esc(x.rev_verdict)}" class="muted">${verdictHead(x.rev_verdict)||'priced-in'}</span>${act}`;
  }
  return MUTED_DASH;
}

// S20 pre-profit valuation: going concern, minus failure risk, banded by Monte Carlo.
// Failure risk is its own probability, never folded into the discount rate.
function youngPanel(x){
  const y=x.young_dcf; if(!y)return '';
  const surv=Math.round((y.p_survival||0)*100);
  return `<div class="box">`+youngHeader(y,surv)+youngBand(y,y.monte_carlo||{},x.price)+youngChain(y,surv)+youngSurvivalRange(y)+youngSensitivity(y)+youngYearControl(x)
    +((!y.promote||y.uncertain)?`<div class="note warnc">${y.promote?'ใช้เป็น FV หลักแต่ไม่แน่นอน (P ไม่เกินกลาง): ':''}${esc(y.blocked_reason||'')}</div>`:'')
    +pricedInLine(x)+`</div>`;
}
function youngHeader(y,surv){
  const inp=y.inputs||{};
  const tipInputs=['Inputs (derive จากงบที่ยื่นจริงทั้งหมด):',
    `• growth ปีแรก ${inp.g_high_pct}% — ${inp.g_high_src||''}`,
    `• margin ${inp.current_margin_pct}% → ${inp.target_margin_pct}% ภายในปีที่ ${inp.margin_year??10} — ${inp.target_margin_src||''}`,
    `• sales-to-capital ${inp.sales_to_capital} — ${inp.sales_to_capital_src||''}`,
    `• survival ${surv}% — ${inp.p_survival_src||''}`,
    `• SBC dilution ${inp.annual_dilution_pct}%/ปี (อยู่ใน margin GAAP แล้ว ไม่หักซ้ำ) · WACC ${inp.wacc_pct}% · ROIC ปลายทาง ${inp.roic_stable_pct}%`,
    `• terminal = ${y.terminal_share_of_value_pct}% ของมูลค่า`].join('\n');
  return `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
    <h3>Pre-profit forward value (S20)</h3>
    ${chip(`survival ${surv}% &#9432;`,'--accent',esc(tipInputs))}
    ${y.promote?(y.uncertain?chip('ไม่แน่นอน &#9432;','--warn',esc('Fair Value หลักแต่ช่วงกว้าง/ติดลบ — คะแนน Price ไม่เกินกลาง: '+(y.blocked_reason||''))):''):chip('ข้อมูลเสริม &#9432;','--warn',esc('ยังไม่ใช้เป็น Fair Value หลัก: '+(y.blocked_reason||'')))}</div>`;
}
// distress (floor) -> p10 -> p50 -> p90 -> going concern (ceiling), with the price marked
function youngBand(y,mc,px){
  if(!(mc.p10!=null&&mc.p90!=null&&mc.p90>mc.p10))return '';
  const lo=Math.min(mc.p10,y.distress_per_share||0,px||mc.p10);
  const hi=Math.max(mc.p90,y.going_concern_per_share||0,px||mc.p90);
  const at=v=>Math.max(0,Math.min(100,((v-lo)/(hi-lo))*100));
  const l=at(mc.p10), r=at(mc.p90), m=at(mc.p50);
  const mark=(v,cls,lbl)=>v==null?'':`<div class="${cls}" title="${esc(lbl)}" style="left:${at(v).toFixed(1)}%"></div>`;
  return `<div class="scale" role="img" aria-label="${esc('ช่วงมูลค่า Monte Carlo p10 $'+mc.p10+' p50 $'+mc.p50+' p90 $'+mc.p90+' เทียบราคา $'+px)}" title="${esc('ช่วงมูลค่าจาก Monte Carlo 1000 รอบ (สุ่ม target margin, sales-to-capital, growth, survival)\np10 $'+mc.p10+' · p50 $'+mc.p50+' · p90 $'+mc.p90+'\nพื้นล่างสุด = distress $'+y.distress_per_share+' (เงินสดสุทธิ ถ้ากิจการมีค่าศูนย์)')}">
      <div class="tr"></div><div class="band" style="left:${l.toFixed(1)}%;width:${Math.max(1,r-l).toFixed(1)}%;background:var(--accent)"></div>
      <div class="tick" style="left:${m.toFixed(1)}%;background:var(--accent)"></div>
      ${mark(px,'pm','ราคาปัจจุบัน $'+px)}${mark(y.distress_per_share,'tick','distress floor $'+y.distress_per_share)}</div>
    <div class="scalelab"><span>p10 <b>$${mc.p10}</b></span><span>p50 <b>$${mc.p50}</b></span><span>p90 <b>$${mc.p90}</b></span>${px!=null?`<span><i class="lg px"></i>ราคา <b>$${px}</b></span>`:''}</div>`;
}
// p_survival is an assumption (a runway table, not his sector failure statistics), so
// the card shows what the value is if it is 20 points off either way.
const RUNWAY_TABLE='ตาราง runway → survival: ไม่เผาเงิน 90% · ≥5 ปี 85% · ≥3 ปี 75% · ≥2 ปี 65% · ≥1 ปี 50% · <1 ปี 30% · ไม่มีเงินสด 25% · รายได้ ≥$5B +5 จุด';
function youngSurvivalRange(y){
  const p=y.p_survival, gc=y.going_concern_per_share, d=y.distress_per_share||0;
  if(p==null||gc==null)return '';
  const at=q=>{q=Math.max(0,Math.min(1,q));return {q:Math.round(q*100),v:(q*gc+(1-q)*d).toFixed(2)}};
  const lo=at(p-0.2), hi=at(p+0.2);
  return `<div class="note warnc" title="${esc('survival เป็นสมมติฐาน ไม่ใช่ข้อมูลที่ยื่น — Damodaran ใช้สถิติการล้มของ sector ปรับด้วย runway; ที่นี่ใช้ runway อย่างเดียว\n'+RUNWAY_TABLE)}">
    &#9888; survival ${Math.round(p*100)}% = สมมติฐาน (จาก cash runway) · ถ้า ${lo.q}% → <b>$${lo.v}</b> · ถ้า ${hi.q}% → <b>$${hi.v}</b> &#9432;</div>`;
}
// B3: when the margin reaches its target is a story input, so the card shows the value
// against that year (columns) and against the target margin (rows); the base cell is the
// point value above. U8: the base cell, row and column are named for screen readers, not
// marked by bold alone. U13: a dropped +5% row (above a cyclical's peak margin) is explained.
const SENS_BASE_SR='<span class="sr"> (ค่าที่ใช้)</span>', SENS_NOW_SR='<span class="sr"> (ปัจจุบัน)</span>';
function youngSensitivity(y){
  const t=y.sensitivity; if(!t||!(t.margin_years||[]).length||!(t.rows||[]).length)return '';
  const bold=b=>b?' style="font-weight:700"':'';
  const cell=(v,b)=>`<td class="n"${bold(b)}>${v==null?MUTED_DASH:usd(v)}${b?SENS_BASE_SR:''}</td>`;
  const body=t.rows.map(r=>`<tr><th scope="row" class="l" style="font-size:var(--t-sm);font-weight:${r.base?700:400}">${nf(r.target_margin_pct,1)}%${r.base?SENS_NOW_SR:''}</th>${r.values.map((v,i)=>cell(v,r.base&&t.margin_years[i]===t.base_year)).join('')}</tr>`).join('');
  const base=t.rows.find(r=>r.base);
  // the engine leaves out only a row ABOVE the margin cap (young_dcf.sensitivity)
  const dropped=base&&!t.rows.some(r=>r.target_margin_pct>base.target_margin_pct)
    ?'<div class="note">แถว margin เป้า +5% ไม่แสดง: เกินเพดาน margin รอบพีคของวัฏจักร (มูลค่าไม่โตตามพีค)</div>':'';
  return `<div class="tw" tabindex="0" role="region" aria-label="ความไวของมูลค่าต่อปีที่ margin ถึงเป้า"><table><caption>มูลค่าต่อหุ้น ตามปีที่ margin ถึงเป้า (คอลัมน์) และ margin เป้า (แถว)</caption>
    <thead><tr><th scope="col" class="l">margin เป้า</th>${t.margin_years.map(n=>`<th scope="col" class="n">ปี ${n}${n===t.base_year?SENS_NOW_SR:''}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>${dropped}`;
}
// C17: the year the margin reaches its target is the user's input. It is kept per ticker in
// the store and applied at every refresh, so a refresh never drops it. The line says which
// year the value above used and where it came from; a setting saved since the last refresh
// is shown as waiting for the next one. Only a holding row (x.overrides is set by the
// server) gets the control: a watchlist refresh does not apply overrides yet. The reason
// field has a visible label (round 4, review W4), not only its placeholder.
function youngYearSrcText(inp){
  const s=inp.margin_year_src||{}, yr=inp.margin_year??10;
  if(s.kind==='override')return `ปี ${yr} · ตั้งเองเมื่อ ${esc(s.set_on||'?')}${s.reason?' — '+esc(s.reason):''}`;
  if(s.kind==='facts')return `ปี ${yr} · จากข้อมูลบริษัท`;
  return `ปี ${yr} · ค่าเริ่ม${s.refused?` (ค่า ${esc(s.refused)} ใช้ไม่ได้)`:''}`;
}
function youngYearPending(inp,ov){
  const used=inp.margin_year_src||{};
  if(ov&&!(used.kind==='override'&&used.set_on===ov.set_on&&inp.margin_year===ov.value))
    return `ตั้งไว้ปี ${ov.value} (${esc(ov.set_on||'')}) · มีผลเมื่อกด Run Fundamental Refresh ครั้งถัดไป`;
  if(!ov&&used.kind==='override')return 'ล้างค่าที่ตั้งเองแล้ว · ปี 10 มีผลเมื่อกด Run Fundamental Refresh ครั้งถัดไป';
  return '';
}
function youngYearControl(x){
  const inp=((x.young_dcf||{}).inputs)||{}, cur=youngYearSrcText(inp);
  if(x.overrides==null)return `<div class="note">ปีที่ margin ถึงเป้า: ${cur}</div>`;
  const ov=(x.overrides||{}).young_margin_year||null;
  const sid=String(x.ticker).replace(/[^A-Za-z0-9_-]/g,'_'), pick=ov?ov.value:null;
  const opts=[['','ค่าเริ่ม (ปี 10)'],...[1,2,3,4,5,6,7,8,9,10].map(n=>[String(n),'ปี '+n])]
    .map(([v,l])=>`<option value="${v}"${String(pick??'')===v?' selected':''}>${l}</option>`).join('');
  return `<div role="group" aria-labelledby="ymyl-${sid}" style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:var(--t-sm)">
    <span id="ymyl-${sid}">ปีที่ margin ถึงเป้า: <b>${cur}</b></span>
    <label class="sr" for="ymys-${sid}">ตั้งปีที่ margin ถึงเป้าของ ${esc(x.ticker)}</label><select id="ymys-${sid}" class="inp">${opts}</select>
    <label class="muted" for="ymyr-${sid}">เหตุผล</label><input id="ymyr-${sid}" class="inp" style="flex:1 1 140px;min-width:0" maxlength="200" placeholder="เหตุผล (ไม่บังคับ)" value="${esc(ov?ov.reason:'')}">
    <button type="button" class="btn sm" aria-label="บันทึกปีที่ margin ถึงเป้าของ ${esc(x.ticker)}" onclick="saveYoungYear('${esc(x.ticker)}','${sid}')">บันทึก</button>
    <span class="note" id="ymyn-${sid}" role="status" aria-live="polite">${youngYearPending(inp,ov)}</span></div>`;
}
async function saveYoungYear(t,sid){
  const sel=document.getElementById('ymys-'+sid), rs=document.getElementById('ymyr-'+sid), note=document.getElementById('ymyn-'+sid);
  if(!sel||!note)return;
  const fail=m=>{note.textContent=m;note.classList.add('warnc');};
  note.classList.remove('warnc'); note.textContent='กำลังบันทึก…';
  try{
    const r=await fetch('/api/override/young_margin_year?ticker='+encodeURIComponent(t)+'&year='+encodeURIComponent(sel.value)
      +'&reason='+encodeURIComponent(rs?rs.value:''),{method:'POST'});
    const d=await r.json().catch(()=>null);
    if(!r.ok||!d||!d.ok)return fail((d&&d.error)||'บันทึกไม่สำเร็จ');
    // keep the card's row in step, so a redraw shows the same waiting setting
    for(const x of (typeof CARD_ROWS!=='undefined'?Object.values(CARD_ROWS):[])){
      if(x.ticker!==t||x.overrides==null)continue;
      if(d.override)x.overrides.young_margin_year=d.override; else delete x.overrides.young_margin_year;
    }
    note.textContent=d.override?`บันทึกแล้ว: ปี ${d.override.value} · ${d.note}`:`ล้างแล้ว: กลับไปใช้ปี 10 · ${d.note}`;
  }catch(e){fail('บันทึกไม่สำเร็จ (เชื่อมต่อเซิร์ฟเวอร์ไม่ได้)');}
}
// value = p_survival × going concern + (1 − p_survival) × distress
function youngChain(y,surv){
  return `<div style="font-size:var(--t-sm)" title="${esc('Damodaran S20: failure risk ต้องเป็นความน่าจะเป็นแยกต่างหาก ห้ามยัดเข้า discount rate (เขาเรียกว่า blunt instrument)\nvalue = p_survival × going-concern + (1−p_survival) × distress')}">
    <span class="muted">ถ้ารอด</span> <b class="num">$${y.going_concern_per_share}</b>
    <span class="muted">&times; ${surv}%</span>
    <span class="muted">+ ถ้าไม่รอด</span> <b class="num">$${y.distress_per_share}</b>
    <span class="muted">&times; ${100-surv}% =</span> <b class="num">$${y.failure_adjusted_per_share}</b></div>`;
}

// ---- Value drivers (plan step 4): each FCFF DCF driver's automatic sources, the DCF value
// each gives, and a pick per ticker. No typed numbers: a pick is a source, kept in the
// store and applied at the next Fundamental Refresh (watchlist: Run watchlist).
const DRIVER_ROWS=[["growth","การเติบโตของรายได้ (ปีแรก)",'pct'],["margin","Operating margin เป้าหมาย",'pct'],
  ["s2c","Sales-to-capital",'x'],["roic","Terminal ROIC",'pct'],["acq","ผู้ซื้อกิจการต่อเนื่อง (E5)",'acq']];
function driversOf(x){return (((x.dcf||{}).sources||{}).drivers)||null;}
function driverVal(v,kind,o){
  if(kind==='acq')return (!o||o.key==='rule')?'–':`+${nf(v*100,1)}% margin · ซื้อกิจการ ${nf((o.acq_rate||0)*100,1)}% ของรายได้`;
  return v==null?'–':kind==='x'?nf(v,2)+'x':nf(v*100,1)+'%';}
// the card's FV chip when the value rests on a source the user picked
function driverBadge(x){
  const dr=driversOf(x); if(!dr||x.anchor_method!=='FCFF DCF')return '';
  const mine=DRIVER_ROWS.filter(([k])=>dr[k]&&dr[k].used!==dr[k].default);
  if(!mine.length)return '';
  const what=mine.map(([k,name])=>{const o=(dr[k].options||[]).find(q=>q.key===dr[k].used)||{};return `${name}: ${o.label||dr[k].used}`;}).join(' · ');
  return ` ${chip('แหล่งที่คุณเลือก','--info',esc('FV นี้ใช้แหล่งที่คุณเลือก · '+what))}`;
}
// the stored pick still waits for a refresh when it is not what the value used
function driverPending(d,ov){
  if(ov&&ov.value!==d.used)return `เลือกไว้ ${esc(ov.set_on||'')} · มีผลเมื่อ Refresh ครั้งถัดไป`;
  if(!ov&&d.used!==d.default)return 'ล้างแล้ว · กลับไปใช้ค่าตั้งต้นเมื่อ Refresh ครั้งถัดไป';
  return '';
}
function driverPanel(x){
  const dr=driversOf(x); if(!dr)return '';
  const sid=String(x.ticker).replace(/[^A-Za-z0-9_-]/g,'_'), can=x.overrides!=null, ovs=x.overrides||{};
  const cur=(x.dcf||{}).per_share;
  const rows=DRIVER_ROWS.filter(([k])=>dr[k]).map(([k,name,kind])=>{
    const d=dr[k], ov=ovs['driver_'+k]||null, chosen=ov?ov.value:d.used, lock=!!d.lock||!can||(d.options||[]).length<2;
    const opts=(d.options||[]).map(o=>{
      const gap=(cur&&o.fv!=null)?(o.fv/cur-1)*100:null;
      const id=`vd-${sid}-${k}-${o.key}`;
      return `<label class="vd-opt" for="${id}"><input type="radio" id="${id}" name="vd-${sid}-${k}" value="${o.key}"${o.key===chosen?' checked':''}${lock?' disabled':''}>
        <span class="vd-src">${esc(o.label)}${o.key===d.default?' <span class="muted">(ค่าตั้งต้น)</span>':''}${o.key===d.used?' <span class="muted">· ใช้อยู่</span>':''}</span>
        <b class="num">${driverVal(o.value,kind,o)}</b>
        <span class="num vd-fv">FV ${o.fv==null?'–':usd(o.fv)}${gap!=null&&Math.abs(gap)>=0.05?` <span class="${upcls(gap)}">(${sgn(gap,0)})</span>`:''}</span></label>`;}).join('');
    const pend=can?driverPending(d,ov):'';
    const stale=d.stale?`<p class="note warnc" role="note" style="margin:0">เลือกไว้ก่อนงบปีล่าสุด ลองทบทวนว่ายังใช้ได้</p>`:'';
    return `<fieldset class="vd"><legend>${name}</legend>${opts}
      ${d.lock?`<p class="note" style="margin:0">${esc(d.lock)}</p>`:''}${stale}
      <p class="note vd-pend" id="vdp-${sid}-${k}" style="margin:0">${pend}</p></fieldset>`;}).join('');
  const notDcf=x.anchor_method&&x.anchor_method!=='FCFF DCF'
    ?`<p class="note" style="margin:0">FV หลักของหุ้นนี้มาจาก ${esc(methodShort(x.anchor_method)||x.anchor_method)} แผงนี้เปลี่ยนเฉพาะค่า DCF</p>`:'';
  const save=can?`<div class="vd-save"><label class="muted" for="vdr-${sid}">เหตุผล</label><input id="vdr-${sid}" class="inp" maxlength="200" placeholder="เหตุผล (ไม่บังคับ)">
      <button type="button" class="btn sm" aria-label="บันทึกแหล่งที่เลือกของ ${esc(x.ticker)}" onclick="saveDrivers('${esc(x.ticker)}','${sid}')">บันทึกแหล่งที่เลือก</button>
      <span class="note" id="vdn-${sid}" role="status" aria-live="polite"></span></div>`:'';
  return `<div class="box"><h3>Value drivers ของ DCF <span class="note">เลือกแหล่งของแต่ละตัว ไม่ต้องพิมพ์ตัวเลข</span></h3>
    ${notDcf}<p class="note" style="margin:0">FV ในวงเล็บ = ถ้าเปลี่ยนเฉพาะตัวนั้น เทียบกับ FV ของ DCF ตอนนี้ ${cur==null?'–':usd(cur)}</p>
    <div class="vd-grid">${rows}</div>${save}</div>`;
}
async function saveDrivers(t,sid){
  const note=document.getElementById('vdn-'+sid), rs=document.getElementById('vdr-'+sid);
  if(!note)return;
  const row=(typeof CARD_ROWS!=='undefined'?Object.values(CARD_ROWS):[]).find(x=>x.ticker===t&&x.overrides!=null);
  const dr=row?driversOf(row):null; if(!dr)return;
  const fail=m=>{note.textContent=m;note.classList.add('warnc');};
  note.classList.remove('warnc'); note.textContent='กำลังบันทึก…';
  let n=0;
  try{
    for(const [k] of DRIVER_ROWS){
      if(!dr[k])continue;
      const el=document.querySelector(`input[name="vd-${sid}-${k}"]:checked`); if(!el||el.disabled)continue;
      const ov=(row.overrides||{})['driver_'+k]||null, want=el.value===dr[k].default?'':el.value;
      if((ov?ov.value:'')===want)continue;
      const r=await fetch('/api/override/driver?ticker='+encodeURIComponent(t)+'&driver='+k+'&source='+encodeURIComponent(want)
        +'&reason='+encodeURIComponent(rs?rs.value:''),{method:'POST'});
      const d=await r.json().catch(()=>null);
      if(!r.ok||!d||!d.ok)return fail((d&&d.error)||'บันทึกไม่สำเร็จ');
      for(const x of Object.values(CARD_ROWS)){
        if(x.ticker!==t||x.overrides==null)continue;
        if(d.override)x.overrides['driver_'+k]=d.override; else delete x.overrides['driver_'+k];
      }
      const p=document.getElementById(`vdp-${sid}-${k}`); if(p)p.textContent=driverPending(dr[k],d.override);
      n++;
    }
    note.textContent=n?`บันทึกแล้ว ${n} ตัว · มีผลเมื่อกด Run Fundamental Refresh ครั้งถัดไป (watchlist: Run watchlist)`:'ไม่มีอะไรเปลี่ยน';
  }catch(e){fail('บันทึกไม่สำเร็จ (เชื่อมต่อเซิร์ฟเวอร์ไม่ได้)');}
}

// Pricing (reverse DCF: the growth the price implies) beside the S20 valuation; they
// answer different questions, so the line stays even when the young DCF anchors.
// actual = FY-over-FY revenue growth, as the company reports it. For a loss-maker the
// implied CAGR rests on an assumed terminal margin (±5% points moves it ~7%), so it is
// never shown without its band. When no growth rate reaches the price, the verdict says so.
function pricedInLine(x){
  const imp=x.rev_implied_cagr;
  const head=`<div class="cap" title="Reverse DCF = เกม pricing (ตลาดคาดอะไร) ไม่ใช่ valuation — ใช้เป็นตัวเทียบกับมูลค่าข้างบน">ราคาปัจจุบัน price-in (10y)</div>`;
  if(imp==null){
    const vd=x.rev_verdict; if(!vd) return '';
    return `<div class="box" style="gap:2px">${head}<div class="warnc" style="font-size:var(--t-sm)">หา CAGR ที่รองรับราคานี้ไม่ได้ — ${esc(vd)}</div></div>`;
  }
  const act=x.rev_actual_1y, s=x.rev_sensitivity||{};
  const both=s.bull!=null&&s.bear!=null;
  const lo=both?Math.min(s.bull,s.bear):null, hi=both?Math.max(s.bull,s.bear):null;
  const bandTxt=(lo!=null&&hi!=null&&hi>lo)
    ? ` <span class="note">(${lo}–${hi}% ถ้า margin ±5%)</span>`:'';
  const warn=x.terminal_margin_anchored?'' : ` <span title="${esc('terminal margin ของหุ้นขาดทุนวัดจากงบไม่ได้ จึงเป็นสมมติฐาน — implied CAGR ตัวเดียวจึงเชื่อไม่ได้ ต้องอ่านคู่กับช่วง ±5%\n'+(x.terminal_margin_label||''))}" class="warnc" style="cursor:help;font-size:var(--t-xs)">margin สมมติ &#9432;</span>`;
  const gap=(act!=null)
    ? `<div class="note">ทำได้จริงล่าสุด <b>${signed(act)}%</b>/ปี &middot; ${imp<=act?'ตลาดคิดต่ำกว่าที่ทำได้':'ตลาดคิดสูงกว่าที่ทำได้'}</div>`:'';
  return `<div class="box" style="gap:2px">${head}<div style="font-size:var(--t-sm)">โต <b>${imp}%</b>/ปี${bandTxt} ${warn}</div>${gap}</div>`;
}

// Value first (S5/S12-13): the card's lead block. MoS against fair value with the
// Bear–Bull band and the price marked, or, with no fair value, the growth the market
// prices in against the growth actually delivered.
function valueGauge(x){
  if(x.upside_pct!=null&&x.anchor_value!=null)return priceVsValueGauge(x);
  if(x.rev_implied_cagr!=null)return impliedVsActualBars(x);
  return '';
}
// The uncertainty rating (domain/engine/uncertainty.py) and the MoS the Price pillar
// asked for on it: a wider value range needs a deeper discount.
function uncertaintyNote(x){
  const u=x.uncertainty; if(!u||!u.bands_pct)return '';
  // E184 (K9d verify 1): with a remembered consensus FV in force P cut on the record's
  // edges (p_bands_rating: its stored rating, or the strictest edges); the line names that
  // rating and where it came from, also when the history model is Unrated
  const pb=u.p_bands_rating;
  if(!pb&&(!u.rating||u.rating==='Unrated'))return '';
  const shown=pb?(pb==='strictest'?'เกณฑ์เข้มที่สุด':pb):u.rating;
  const src=pb?` (จาก FV ที่จำไว้${u.p_bands_memory_date?' '+u.p_bands_memory_date:''}${pb==='strictest'?' ที่ไม่มีระดับบันทึกไว้':''}; โมเดลประวัติ ${u.rating||'Unrated'})`:'';
  // E164: without consensus the edges are already shifted +10 pts and the 0-5 score is
  // scaled to 0-3.5, so the tooltip must not promise a 5
  const nc=u.no_consensus_shift_pct!=null, pm=u.no_consensus_p_max!=null?u.no_consensus_p_max:3.5;
  const rule=nc
    ?`ไม่มี consensus: เกณฑ์เลื่อนขึ้น ${nf(u.no_consensus_shift_pct,0)} จุด — ขั้น 5/4/3/2 ที่ MoS ≥ ${nf(u.bands_pct[0],0)}% / ${nf(u.bands_pct[1],0)}% / ${nf(u.bands_pct[2],0)}% / ${nf(u.bands_pct[3],0)}% แล้วย่อคะแนน 0–5 เป็น 0–${nf(pm,1)} (Price สูงสุด ${nf(pm,1)} = ขั้น 5)`
    :`เกณฑ์แบบ Morningstar: คะแนน Price 5 ที่ MoS ≥ ${nf(u.bands_pct[0],0)}%, 4 ที่ ≥ ${nf(u.bands_pct[1],0)}%`;
  return `<div class="note" title="ความกว้างช่วงมูลค่า ${u.width!=null?nf(u.width*100,0)+'%':''} (${esc(u.basis||'')}) · ${esc(rule)}">ความไม่แน่นอน ${esc(shown)} · ต้องการ MoS ≥ ${nf(u.bands_pct[1],0)}%${esc(src)}</div>`;
}
// The return the price offers if the anchor DCF's cash flows arrive, against Ke.
function impliedReturnNote(x){
  const e=x.expected_return; if(!e||e.equity_irr_pct==null)return '';
  return `<div class="note" title="${esc(e.basis||'')} · return on the firm ${nf(e.firm_irr_pct,1)}% vs WACC ${nf(e.wacc_pct,1)}% · ผลตอบแทนต่อปีระยะยาว ไม่ใช่เป้าราคา 12 เดือน">ผลตอบแทนคาดหวัง ${nf(e.equity_irr_pct,1)}%/ปี vs Ke ${nf(e.ke_pct,1)}% (${sgn(e.excess_pct,1)})</div>`;
}
function priceVsValueGauge(x){
  const c=((x.scenarios||{}).cases)||null, mos=mosOf(x), meth=methodShort(x.anchor_method);
  const bear=c?c[0].value:x.range_low, base=x.anchor_value, bull=c?c[c.length-1].value:x.range_high;
  const sc=null;
  const hi=Math.max(x.price||0,bull||0,base||0,sc||0)*1.08||1, at=v=>Math.max(0,Math.min(100,(v||0)/hi*100));
  const lo=Math.min(bear??base,bull??base), up=Math.max(bear??base,bull??base);
  const ratio=x.price&&(sc||base)?x.price/(sc||base):null;
  const scLine='';
  return `<div class="value">
      <div><div class="cap">Margin of safety</div><div class="mosbig ${upcls(mos)}" title="(Fair value − ราคา) / Fair value${mos!=null?' = '+sgn(mos,1):''}">${mos==null?'–':mos<-100?'&lt; −100%':sgn(mos,1)}</div>${uncertaintyNote(x)}</div>
      <div class="fvbox"><div class="cap">Fair value · ${esc(meth)}</div><b>${usd(base)}</b>${consensusBadge(x)}${consensusSourceChip(x)}${noConsensusBadge(x)}${driverBadge(x)}${fvOutlierBadge(x)}${scLine}
        <div class="note" title="upside = (FV − ราคา)/ราคา · net = หลังค่าเทรด ~0.2% + ภาษี capital gains ที่ตั้งไว้ (0%) — ตัดสินใจด้วย net เสมอ (Damodaran S6)">upside ${sgn(x.upside_pct)} · net ${sgn(x.net_upside_pct)}${mos!=null&&mos<-100&&ratio?` · ราคา ${nf(ratio,1)}× FV`:''}</div>${impliedReturnNote(x)}</div></div>
    <div class="scale" role="img" aria-label="${esc(`ราคา ${usd(x.price)} เทียบช่วงมูลค่า Bear ${usd(bear)} ถึง Bull ${usd(bull)} และ Fair value ${usd(base)}`)}">
      <div class="tr"></div><div class="band" style="left:${at(lo)}%;width:${Math.max(.8,at(up)-at(lo))}%"></div>
      <div class="tick" style="left:${at(base)}%" title="Fair value ${usd(base)}"></div>
      <div class="pm" style="left:${at(x.price)}%" title="ราคา ${usd(x.price)}"></div></div>
    <div class="scalelab"><span><i class="lg band"></i>${c?'Bear':'low'} <b>${usd(bear,0)}</b> – ${c?'Bull':'high'} <b>${usd(bull,0)}</b></span><span><i class="lg fv"></i>FV <b>${usd(base,0)}</b></span><span><i class="lg px"></i>ราคา <b>${usd(x.price,0)}</b></span></div>${(x.scenarios||{}).growth_destroys_value?`<div class="note warnc">Bear สูงกว่า Base: ที่ margin นี้ยิ่งโตยิ่งเสียมูลค่า (ใช้เงินลงทุนมากกว่าที่สร้าง)</div>`:''}`;
}
const VERDICT_TOK={Plausible:'--bull',Ambitious:'--warn',Aggressive:'--bear',Exceptional:'--bear'};
function impliedVsActualBars(x){
  const imp=x.rev_implied_cagr, act=x.rev_actual_1y, mx=Math.max(imp||0,act||0,1);
  const bar=(v,tok)=>`<span class="t" style="flex:1;height:9px"><span class="f" style="width:${Math.max(3,Math.min(100,v/mx*100)).toFixed(0)}%;background:var(${tok})"></span></span>`;
  const verd=verdictHead(x.rev_verdict);
  return `<div class="box" style="gap:4px"><div class="cap" title="Reverse DCF: ราคาปัจจุบัน price-in การเติบโตรายได้กี่ %/ปี (10 ปี) เทียบที่ทำได้จริงล่าสุด">Market prices-in vs ทำได้จริง (10y CAGR)</div>
      <div style="display:flex;align-items:center;gap:8px;font-size:var(--t-sm)"><span style="width:7em;flex:none">implied <b class="num">${imp}%</b></span>${bar(imp,'--bear')}</div>
      ${act!=null?`<div style="display:flex;align-items:center;gap:8px;font-size:var(--t-sm)"><span style="width:7em;flex:none">actual <b class="num">${act}%</b>/y</span>${bar(act,'--bull')}</div>`:''}
      <div>${chip(esc(verd||'priced-in'),VERDICT_TOK[verd]||'--muted',esc(x.rev_verdict||''))} <span class="note">ช่องว่างระหว่างแท่ง = ศรัทธาที่ตลาดจ่ายล่วงหน้า</span></div></div>`;
}

// ---- detail tab "มูลค่า": the methods table and the cross-checks on the primary model
// (domain/engine/scenarios.py). None of them moves Anchor FV or the Price pillar.
const SCEN_TOK={Bear:'--bear',Base:'--base',Bull:'--bull'};
function pricedInWhy(note){
  return note==='above'?'เกินช่วงที่โมเดลหา (margin 80% / growth สูงสุด)':note==='below'?'ต่ำกว่าช่วงที่หา':note==='decreasing'?'ยิ่งโตยิ่งเสียมูลค่า (ผลตอบแทนเงินลงทุนใหม่ต่ำกว่าต้นทุนเงินทุน)':'คำนวณไม่ได้';
}
function vsPrice(v,px){if(v==null||!px)return '–';const d=(v-px)/px*100;return `<span class="${upcls(d)}">${sgn(d,0)}</span>`;}
function valueMethodsTable(x){
  const m=methodShort(x.anchor_method), r=x.relative||{}, ind=r.industry||{}, sc=x.scenarios||{};
  const rows=[];
  if(x.anchor_value!=null)rows.push(['Anchor · '+m,x.anchor_value,true,esc(x.anchor_method||'')]);
  fvMethods(x).forEach(a=>{if(a[0]!==m||x.anchor_value==null)rows.push([a[0],a[1],false,esc(a[2]||'')]);});
  if(r.value_regression!=null)rows.push(['Relative · peer regression',r.value_regression,false,'']);
  if(r.value_median!=null)rows.push(['Relative · peer median',r.value_median,false,'']);
  if(ind.value_avg!=null)rows.push(['อุตสาหกรรม '+(ind.industry||''),ind.value_avg,false,'']);
  if(sc.expected!=null)rows.push(['Scenario 25/50/25',sc.expected,false,'']);
  if(sc.story_mc&&sc.story_mc.p50!=null)rows.push(['Story Monte Carlo p50',sc.story_mc.p50,false,'']);
  if(!rows.length)return '';
  return `<div class="box"><div class="tw" tabindex="0" role="region" aria-label="ตารางมูลค่าต่อหุ้น"><table><caption>มูลค่าต่อหุ้นจากแต่ละวิธี ${fvClash(x)}</caption>
    <thead><tr><th scope="col" class="l">วิธี</th><th scope="col" class="n">มูลค่า</th><th scope="col" class="n">เทียบราคา</th></tr></thead><tbody>
    ${rows.map(([n,v,p,t])=>`<tr${p?' class="tot"':''}><th scope="row" class="l" style="color:var(--ink);font-size:var(--t-sm);font-weight:${p?700:400}"${t?` title="${t}"`:''}>${esc(n)}${p?' <span class="note">(ใช้ตัดสิน)</span>':''}</th><td class="n">${usd(v)}</td><td class="n">${vsPrice(v,x.price)}</td></tr>`).join('')}
    </tbody></table></div><p class="note" style="margin:0">ช่วง ${usd(x.range_low)} – ${usd(x.range_high)} · ทุกวิธีนอกจาก Anchor เป็น cross-check ไม่เปลี่ยน FV และคะแนน P</p></div>`;
}
// cyclical normalization (domain/company_type.Cycle): why the firm is cyclical, the normal
// margin, the revenue base and the Bear basis the DCF and the scenarios run on
function cyclePanel(x){
  const c=(x.key_metrics||{}).cycle, pi=x.priced_in||{}; if(!c)return '';
  const why=c.basis==='firm'?'ตรวจจากงบของบริษัทเอง: '+c.reason:c.reason;
  const cons=c.consensus_years?`<div class="note">consensus รายได้ ${c.consensus_revenue_years ?? c.consensus_years} ปี margin ถึงปีที่ ${c.consensus_years} แล้วกลับสู่ค่าปกติของรอบ: ${c.consensus_revenue_years ?? c.consensus_years} ปีแรกใช้รายได้ของนักวิเคราะห์ margin เริ่มต้นคงไว้ ${c.margin_hold_years ?? c.consensus_years} ปี (ตามสัดส่วนที่ margin อยู่เหนือค่าปกติ) แล้ว margin และอัตราโตกลับสู่ค่าปกติ</div>`:'';
  const rev=`DCF เริ่มจากรายได้วันนี้ <b class="num">$${nf(c.revenue_now/1e9,1)}B</b> × margin ปกติ (Damodaran) · โตต่อ <b>${nf(c.growth_pct,1)}%/ปี</b> <span class="note">(${esc(c.growth_source||'')})</span>`;
  const checks=((x.scenarios||{}).cycle_checks||[]).map(k=>`<div style="font-size:var(--t-sm)">${esc(k.label)}: <b class="num">${usd(k.value)}</b> (${vsPrice(k.value,x.price)} vs ราคา)</div>`).join('');
  const peak=c.at_peak?`<div class="note">margin วันนี้เกิน 1.5× ของปกติ (จุดพีค): DCF เริ่มที่ <b class="num">${nf(c.start_margin_pct,1)}%</b> (เส้นพีค ${nf(c.peak_line_pct,1)}% = 1.5× ปกติ) ไม่ใช่ margin วันนี้ · ROIC ของ Economics วัดบนเส้นเดียวกัน · FV เดียวทั้งบนการ์ด คะแนน Price และเพดาน MoS</div>`:'';
  const mc=c.mc_margin_pct?`<div class="note">Monte Carlo ใช้ margin ${nf(c.mc_margin_pct[0],1)}% (ต่ำสุดของรอบ) ถึง ${nf(c.mc_margin_pct[1],1)}% (Bull)</div>`:'';
  const turn=pi.cycle_verdict?`<div class="warnc" style="font-size:var(--t-sm)">${esc(pi.cycle_verdict)}: ที่รายได้วันนี้ ราคาจ่ายให้ margin <b>${pi.margin_at_revenue_now_pct}%</b> เทียบ ${pi.margin_now_pct}% วันนี้</div>`:'';
  return `<div class="box" style="gap:4px"><h3>วัฏจักร (cyclical) ${chip(c.basis==='firm'?'จากงบบริษัท':'จากอุตสาหกรรม','--warn',esc(why))}</h3>
    <div style="font-size:var(--t-sm)">${esc(why)}</div>
    <div style="font-size:var(--t-sm)">margin ปกติ <b>${nf(c.normal_margin_pct,1)}%</b> = median ${c.years} ปีงบ${c.short_window?' <span class="warnc">(ไม่ถึง 7 ปี: อาจไม่ครบหนึ่งรอบ)</span>':''} · margin เข้าหาค่านี้ใน 3 ปี</div>
    <div style="font-size:var(--t-sm)">${rev}</div>${peak}${cons}
    <div style="font-size:var(--t-sm)">Bear ใช้ margin <b>${nf(c.bear_margin_pct,1)}%</b> (ควอไทล์ล่างของ ${c.years} ปี รวมปีขาลง, ไม่สูงกว่าวันนี้, ไม่ต่ำกว่า 2%) · Bull ${nf(c.bull_margin_pct,1)}% (ควอไทล์บน)</div>${mc}${checks}${turn}</div>`;
}
function scenarioPanel(x){
  const sc=x.scenarios, pi=x.priced_in; if(!sc||!sc.cases)return '';
  const px=x.price, vals=sc.cases.map(c=>c.value), hi=Math.max(px||0,sc.expected||0,...vals)*1.1||1;
  const at=v=>Math.max(0,Math.min(100,v/hi*100));
  const rows=sc.cases.map(c=>`<div class="sbar" title="${esc(c.name+': margin '+c.margin_pct+'% · growth ปีแรก '+c.growth_y1_pct+'%')}">
      <span style="color:color-mix(in srgb,var(${SCEN_TOK[c.name]}) 80%,var(--ink));font-weight:700">${c.name}</span>
      <span class="t"><span class="f" style="width:${at(c.value).toFixed(1)}%;background:var(${SCEN_TOK[c.name]});opacity:.85"></span>${px?`<span class="m" style="left:${at(px).toFixed(1)}%"></span>`:''}</span>
      <span class="num" style="text-align:right">${usd(c.value)}</span></div>`).join('');
  const pb=sc.implied_bull_prob;
  const pbTxt=pb!=null?(pb===0?'Bear + Base ก็คุ้มราคาแล้ว':`ราคาเท่ากับโอกาส Bull <b>${Math.round(pb*100)}%</b> (ตั้งไว้ 25%)`):'ทุก scenario ต่ำกว่าราคา';
  const mos=sc.mos!=null?`${sc.mos>=0?'+':''}${Math.round(sc.mos*100)}%`:'–';
  let piLine='';
  if(pi){
    const m=pi.margin_pct!=null?`margin <b>${pi.margin_pct}%</b> <span class="note">(ตอนนี้ ${pi.margin_now_pct}% · โมเดล ${pi.margin_model_pct}%)</span>`:`margin: ${pricedInWhy(pi.margin_note)}`;
    const g=pi.growth_pct!=null?`หรือรายได้โต <b>${pi.growth_pct}%</b>/ปี 5 ปี → ปีที่ 10 = <b>${pi.rev10_x}×</b> ของวันนี้`:`growth: ${pricedInWhy(pi.growth_note)}`;
    piLine=`<div style="font-size:var(--t-sm)" title="${esc('ใช้โมเดลเดียวกับ Anchor FV แล้วแก้สมการหาตัวแปรเดียวที่ทำให้มูลค่าเท่าราคา ตัวแปรอื่นคงเดิม')}">ราคาต้องการ ${m} · ${g}</div>`;
  }
  const destroy=sc.growth_destroys_value?`<div class="note warnc">โตช้ากว่ากลับได้มูลค่ามากกว่า: ที่ margin นี้การโตใช้เงินลงทุนมากกว่าที่สร้าง</div>`:'';
  return `<div class="box"><h3>Scenario &amp; price-in <span class="note">คาดหวัง ${usd(sc.expected)} · MoS ${mos}</span></h3>${piLine}
    <div style="display:grid;gap:4px">${rows}</div>
    <div style="font-size:var(--t-sm)">25/50/25 → คาดหวัง <b class="num">${usd(sc.expected)}</b> · ${pbTxt}</div>${destroy}
    <p class="note" style="margin:0">ขีดดำ = ราคา · ${esc(pp2pct(sc.basis))} · cross-check เท่านั้น ไม่เปลี่ยน FV และคะแนน P</p></div>`;
}

// SVG helpers shared by the card charts and the Allocation / Correlation tabs
function niceStep(raw){const p=Math.pow(10,Math.floor(Math.log10(raw||1))),f=raw/p;return (f<1.5?1:f<3?2:f<7?5:10)*p}
function svgChart(w,h,label,body){return `<svg class="ch" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(label)}">${body}</svg>`;}
// labels nudged up/down until they stop overlapping each other or the given boxes; a moved
// label gets a leader line back to its point
function placeLabels(list,obs){
  const placed=[...(obs||[])],cw=6.6,h=12;let out='';
  list.forEach(l=>{const w=String(l.t).length*cw;let y=l.y,tries=0;
    const box=yy=>{const x0=l.a==='end'?l.x-w:l.x;return [x0,yy-h+2,x0+w,yy+2]};
    const hit=b=>placed.some(p=>b[0]<p[2]&&b[2]>p[0]&&b[1]<p[3]&&b[3]>p[1]);
    while(hit(box(y))&&tries<8){tries++;y=l.y+(tries%2?1:-1)*Math.ceil(tries/2)*h}
    const bx=box(y);placed.push(bx);
    if(y!==l.y&&l.px!=null){const lx=l.a==='end'?bx[2]+1:bx[0]-1;out+=`<line x1="${l.px}" y1="${l.py}" x2="${lx}" y2="${y-4}" stroke="var(--muted)" stroke-width=".8"/>`;}
    out+=`<text x="${l.x}" y="${y}" text-anchor="${l.a}" class="${l.c||''}">${esc(l.t)}</text>`;});
  return out;
}

// Story Monte Carlo: the same story inputs sampled between Bear and Bull (1,000 draws,
// seeded). The bars are the value histogram; the dark line is the price.
function storyMcBlock(mc,px){
  if(!mc||!mc.bins||!mc.bins.length)return '';
  const W=460,H=190,L=10,R=10,B=158,T=34, w=mc.bin_width||1, span=w*mc.bins.length, hiX=Math.max(span,px||0)*1.04;
  const x=v=>L+(W-L-R)*v/hiX, top=Math.max(...mc.bins)||1;
  let s=mc.bins.map((c,i)=>{const h=(B-T)*c/top;return `<rect x="${(x(i*w)+.5).toFixed(1)}" y="${(B-h).toFixed(1)}" width="${Math.max(1,x((i+1)*w)-x(i*w)-1).toFixed(1)}" height="${h.toFixed(1)}" fill="var(--accent)" opacity="${(i+.5)*w>=(px||0)?.9:.45}"/>`}).join('');
  s+=`<line x1="${L}" x2="${W-R}" y1="${B}" y2="${B}" stroke="var(--line)"/>`;
  const st=niceStep(hiX/5); for(let t=0;t<=hiX;t+=st)s+=`<text x="${x(t)}" y="${B+14}" text-anchor="middle">${usd(t,0)}</text>`;
  if(mc.p10!=null&&mc.p90!=null)s+=`<rect x="${x(mc.p10)}" y="${B+2}" width="${Math.max(1,x(mc.p90)-x(mc.p10))}" height="3" fill="var(--bull)" opacity=".55"/>`;
  if(mc.p50!=null){const a=x(mc.p50)>W*0.6?'end':'start';s+=`<line x1="${x(mc.p50)}" x2="${x(mc.p50)}" y1="${T}" y2="${B}" stroke="var(--bull)" stroke-dasharray="4 3" stroke-width="1.5"/><text x="${x(mc.p50)+(a==='end'?-5:5)}" y="${T-6}" text-anchor="${a}" class="bull">p50 ${usd(mc.p50)}</text>`;}
  if(px){const a=x(px)>W*0.7?'end':'start';s+=`<line x1="${x(px)}" x2="${x(px)}" y1="${T-22}" y2="${B}" stroke="var(--mark)" stroke-width="2.5"/><text x="${x(px)+(a==='end'?-5:5)}" y="${T-22}" text-anchor="${a}" class="strong">ราคา ${usd(px)}</text>`;}
  const share=Math.round((mc.prob_above_price||0)*100);
  const story=mc.story||{}, mg=story.margin_pct||[];
  return `<div class="box"><h3>Story Monte Carlo <span class="note">${nf(mc.n||1000,0)} แบบ</span></h3>
    ${svgChart(W,H+4,`ฮิสโทแกรมมูลค่าต่อหุ้น p10 ${usd(mc.p10)} p50 ${usd(mc.p50)} p90 ${usd(mc.p90)} เทียบราคา ${usd(px)}`,s)}
    <div style="font-size:var(--t-sm)">p10 <b class="num">${usd(mc.p10)}</b> · p50 <b class="num">${usd(mc.p50)}</b> · p90 <b class="num">${usd(mc.p90)}</b> · story ที่คุ้มราคา <b class="num">${share}%</b></div>
    <p class="note" style="margin:0">แท่งเข้ม = มูลค่าสูงกว่าราคา · แถบเขียวใต้แกน = ช่วง p10–p90${mg.length?` · สุ่ม margin ${mg.join(' / ')}%`:''}${story.growth?' · growth '+esc(pp2pct(story.growth)):''}${story.sales_to_capital?' · S2C '+esc(story.sales_to_capital):''}${story.wacc?' · WACC '+esc(pp2pct(story.wacc)):''}${story.survival?' · survival '+esc(story.survival):''} · ไม่ใช่ช่วงความคลาดเคลื่อนของ FV หลัก</p></div>`;
}

// Relative valuation on the firm's own peers (weekly fit, target side every refresh):
// EV/Sales regressed on operating margin (+ growth when n >= 8), peers from
// Damodaran's company list (FMP fills in below 5), plus the industry multiple.
function relativeIndustry(x){
  const d=x.relative&&x.relative.industry; if(!d)return '';
  const px=x.price, pct=v=>v==null?'–':`${(v*100).toFixed(1)}%`;
  const vs=v=>v&&px?` <span class="note">(${v>=px?'+':''}${Math.round((v-px)/px*100)}%)</span>`:'';
  const fl=(d.flags||[]).map(f=>`<div class="note warnc">${esc(f)}</div>`).join('');
  const other=/app industry mapping/.test(d.basis||'')?' · ใช้อุตสาหกรรมของแอป (ไม่อยู่ในรายชื่อตลาด US ของ Damodaran)':'';
  return `<div style="font-size:var(--t-sm)" title="${esc('EV/Sales รวมของอุตสาหกรรม (Damodaran psdata) × รายได้ของหุ้นนี้ − หนี้สุทธิ · ปรับ margin เฉพาะเมื่อ margin ห่างจากอุตสาหกรรม 0.5–2 เท่า')}">
    อุตสาหกรรม <b>${esc(d.industry)}</b> <span class="note">(${d.n!=null?Math.round(d.n):'?'} บริษัท · Damodaran ${esc(d.as_of||'')}${other})</span><br>
    ${d.ev_sales}× (margin ${pct(d.margin)}) → <b class="num">${d.value_avg!=null?usd(d.value_avg):'–'}</b>${vs(d.value_avg)}${d.value_margin_adj!=null?` · ปรับ margin ×${d.margin_ratio} → <b class="num">${usd(d.value_margin_adj)}</b>${vs(d.value_margin_adj)}`:''}</div>${fl}`;
}
function relativeScatter(x){
  const r=x.relative||{}, m=r.model; if(!m||!(m.peers||[]).length||r.target_margin==null)return '';
  const pts=m.peers.filter(p=>p.margin!=null&&p.ev_sales!=null);
  const ms=[...pts.map(p=>p.margin),r.target_margin], vs=[...pts.map(p=>p.ev_sales),r.target_ev_sales||0,r.implied_ev_sales||0];
  const mn=Math.min(0,...ms),mx=Math.max(...ms),vmx=Math.max(...vs)*1.12||1;
  const W=460,H=230,L=40,R=14,T=10,B=196, X=v=>L+(v-mn)/((mx-mn)||1)*(W-L-R), Y=v=>B-v/vmx*(B-T);
  let s='';
  const ys=niceStep(vmx/4); for(let v=0;v<=vmx;v+=ys)s+=`<line x1="${L}" x2="${W-R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${L-6}" y="${Y(v)+3}" text-anchor="end">${nf(v,v<10?1:0)}×</text>`;
  const xs=niceStep((mx-mn)/4); for(let t=Math.ceil(mn/xs)*xs;t<=mx+1e-9;t+=xs)s+=`<text x="${X(t)}" y="${B+14}" text-anchor="middle">${Math.round(t*100)}%</text>`;
  s+=`<text x="${W-R}" y="${H-2}" text-anchor="end">operating margin (TTM)</text>`;
  const c=m.coef||[], hasG=(m.terms||[]).includes('growth');
  const line=v=>(c[0]||0)+(c[1]||0)*v+(hasG?(c[2]||0)*(r.target_growth||0):0), clipY=v=>Math.max(T,Math.min(B,Y(v)));
  if(c.length)s+=`<line x1="${X(mn)}" y1="${clipY(line(mn))}" x2="${X(mx)}" y2="${clipY(line(mx))}" stroke="var(--accent)" stroke-dasharray="5 4" stroke-width="1.5"/>`;
  const labs=[];
  pts.forEach(p=>{const e=X(p.margin)>W-70;s+=`<circle cx="${X(p.margin)}" cy="${Y(p.ev_sales)}" r="4" fill="var(--muted)"><title>${esc(p.symbol)} · margin ${(p.margin*100).toFixed(1)}% · EV/Sales ${p.ev_sales.toFixed(2)}×</title></circle>`;labs.push({x:X(p.margin)+(e?-6:6),y:Y(p.ev_sales)+4,px:X(p.margin),py:Y(p.ev_sales),a:e?'end':'start',t:p.symbol});});
  // a fit read outside the peers' range (r.extrapolated) gives no group level: no circle, no premium
  const ext=!!r.extrapolated||(r.flags||[]).some(f=>/extrapolated/.test(f));
  if(!ext&&r.implied_ev_sales!=null&&r.target_ev_sales!=null)s+=`<line x1="${X(r.target_margin)}" x2="${X(r.target_margin)}" y1="${Y(r.implied_ev_sales)}" y2="${Y(r.target_ev_sales)}" stroke="var(--ink)" stroke-dasharray="2 2"/><circle cx="${X(r.target_margin)}" cy="${Y(r.implied_ev_sales)}" r="5" fill="none" stroke="var(--accent)" stroke-width="2"/>`;
  if(r.target_ev_sales!=null){const e=X(r.target_margin)>W-70;s+=`<circle cx="${X(r.target_margin)}" cy="${Y(r.target_ev_sales)}" r="6.5" fill="var(--accent)"/>`;labs.unshift({x:X(r.target_margin)+(e?-10:10),y:Y(r.target_ev_sales)+4,a:e?'end':'start',t:x.ticker,c:'strong'});}
  s+=placeLabels(labs);
  const gap=!ext&&r.implied_ev_sales&&r.target_ev_sales?(r.target_ev_sales/r.implied_ev_sales-1)*100:null;
  return svgChart(W,H,`กราฟกระจาย EV/Sales กับ operating margin ของ peer ${pts.length} ตัว เทียบ ${x.ticker}`,s)
    +(ext?`<div style="font-size:var(--t-sm)">${esc(x.ticker)} ซื้อขายที่ EV/Sales <b class="num">${nf(r.target_ev_sales,2)}×</b> ที่ margin <span class="num">${nf(r.target_margin*100,1)}%</span>${hasG?` และ growth <span class="num">${nf((r.target_growth||0)*100,1)}%</span>`:''} · <span class="warnc">อยู่นอกช่วงของ peer เส้นกลุ่มจึงใช้เทียบราคาไม่ได้</span></div>`:`<div style="font-size:var(--t-sm)">กลุ่มให้ EV/Sales <b class="num">${nf(r.implied_ev_sales,2)}×</b> ที่ margin <span class="num">${nf(r.target_margin*100,1)}%</span>${hasG?` และ growth <span class="num">${nf((r.target_growth||0)*100,1)}%</span>`:''} → ราคาเทียบกลุ่ม <b class="num">${usd(r.value_regression)}</b> · ${esc(x.ticker)} ซื้อขายที่ <b class="num">${nf(r.target_ev_sales,2)}×</b>${gap!=null?` <span class="${upcls(-gap)}">(${gap>=0?'แพงกว่า':'ถูกกว่า'}กลุ่ม ${nf(Math.abs(gap),0)}%)</span>`:''}</div>`)
    +`<p class="note" style="margin:0">จุดทึบ = ${esc(x.ticker)} ตอนนี้ ·${ext?'':' วงกลม = ระดับที่เส้นกลุ่มให้ ·'} เส้นประ = ถดถอยของ peer${hasG?' ที่ growth ของ '+esc(x.ticker):''}</p>`;
}
function relativePanel(x){
  const r=x.relative; if(!r)return '';
  const pct=v=>v==null?'–':`${(v*100).toFixed(1)}%`;
  const exc=(r.excluded||[]).map(e=>`${esc(e.symbol)}: ${esc(e.reason)}`).join(' · ');
  const notes=(r.notes||[]).filter(Boolean).map(esc).join(' · ');
  const m=r.model, ind=relativeIndustry(x), d=r.industry;
  const headVal=m&&r.value_regression!=null?usd(r.value_regression):(d&&d.value_avg!=null?usd(d.value_avg)+' (อุตสาหกรรม)':'–');
  const foot=`${exc?'ตัดออก: '+exc+' · ':''}${notes?notes+' · ':''}cross-check เท่านั้น ไม่เปลี่ยน FV และคะแนน P`;
  if(!m) return `<div class="box"><h3>Relative (peers) <span class="note">${headVal}</span></h3>${ind}<p class="note" style="margin:0">peer regression: ไม่ได้คำนวณ · ${foot}</p></div>`;
  const px=x.price, vr=r.value_regression, vm=r.value_median;
  const vs=v=>v&&px?` <span class="note">(${v>=px?'+':''}${Math.round((v-px)/px*100)}% vs ราคา)</span>`:'';
  const eq=`EV/Sales = ${m.coef[0]} ${m.coef[1]>=0?'+':'−'} ${Math.abs(m.coef[1])}×margin${m.terms.includes('growth')?` ${m.coef[2]>=0?'+':'−'} ${Math.abs(m.coef[2])}×growth`:''}`;
  const weak=m.weak?` ${chip('fit อ่อน','--warn','R² ต่ำ หรือ peer น้อย — อ่านอย่างระวัง')}`:'';
  const rowsP=(m.peers||[]).map(p=>`<tr title="${esc((p.source==='fmp'?'จากรายชื่อ FMP · ':'จากรายชื่อ Damodaran · ')+(p.sic?'SIC '+p.sic[0]+' '+(p.sic[1]||''):'SIC ไม่ทราบ')+(p.addback?' · บวกคืนรายการพิเศษ '+(p.addback*100).toFixed(1)+'% ของรายได้':''))}"><td class="l">${esc(p.symbol)}${p.addback?'*':''}${p.source==='fmp'?'<sup>f</sup>':''}</td><td class="n">${p.ev_sales.toFixed(1)}×</td><td class="n">${pct(p.margin)}</td><td class="n">${pct(p.growth)}</td></tr>`).join('');
  const tgt=r.target_ev_sales!=null?`<tr class="tot"><td class="l">${esc(x.ticker)}</td><td class="n">${r.target_ev_sales.toFixed(1)}×${r.extrapolated||(r.flags||[]).some(f=>/extrapolated/.test(f))||r.implied_ev_sales==null?'':` <span class="note">→ ${r.implied_ev_sales}×</span>`}</td><td class="n">${pct(r.target_margin)}</td><td class="n">${pct(r.target_growth)}</td></tr>`:'';
  const flags=(r.flags||[]).concat(r.target_excluded?[r.target_excluded]:[]).concat(m.industry_note?[m.industry_note]:[]).map(f=>`<div class="note warnc">${esc(f)}</div>`).join('');
  return `<div class="box"><h3>Relative · EV/Sales เทียบ margin ของกลุ่ม <span class="note">n=${m.n} · R² ${m.r2??'–'}</span>${weak}</h3>
    ${relativeScatter(x)}
    <div style="font-size:var(--t-sm)">regression <b class="num">${vr!=null?usd(vr):'–'}</b>${vs(vr)} · peer median ${m.peer_median_ev_sales}× → <b class="num">${vm!=null?usd(vm):'–'}</b>${vs(vm)}</div>
    ${ind}${flags}
    <details><summary class="note" style="cursor:pointer">สมการและ peer ทั้ง ${m.n} ตัว</summary>
      <div class="note" title="${esc('R² = ส่วนที่ margin/growth อธิบาย EV/Sales ของ peer ได้ · LOO = ทำนายทีละตัวจากตัวที่เหลือ แล้ววัดความคลาดเคลื่อน')}">${esc(eq)} · R² ${m.r2??'–'} · n ${m.n} · LOO คลาด ${m.loo_median_err!=null?Math.round(m.loo_median_err*100)+'%':'–'}</div>
      <div class="tw"><table style="margin-top:4px"><thead><tr><th class="l">Ticker</th><th class="n">EV/Sales</th><th class="n">margin</th><th class="n">โต FY</th></tr></thead><tbody>${tgt}${rowsP}</tbody></table></div>
      <div class="note">peer fit ${esc(m.as_of)}${r.peer_list_as_of?' · รายชื่อ FMP '+esc(r.peer_list_as_of):''} · <sup>f</sup> = เติมจาก FMP</div></details>
    <p class="note" style="margin:0">${foot}</p></div>`;
}
