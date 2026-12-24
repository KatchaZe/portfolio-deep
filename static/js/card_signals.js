// Chips and cells on a holding card: momentum, rank, earnings dots, quality badges, guards.

// a small rounded label in a theme tone; `title` must already be attribute-safe
function chip(text,tok,title){
  return `<span class="tag" style="${tone(tok)}"${title?` title="${title}"`:''}>${text}</span>`;
}

// D12: a GARP candidate has a moat (wide/narrow) AND a MoS at least what its uncertainty asks
function garpBadge(x){
  const g=x.garp; if(!g||!g.candidate)return '';
  return chip('GARP','--bull',`GARP candidate (Damodaran S13/S19): moat ${g.moat} และ MoS ${g.mos_pct}% ≥ ที่ต้องการ ${g.req_mos_pct}% (เกิน ${g.gap_pp} จุด)`);
}

// The composite (momentum_v2) is the signal; RSI / MACD / DBBMV only appear in the tooltip.
function momCell(x){
  const m=x.momentum_v2;
  const sec=`RSI ${x.rsi_signal||'—'} (${fixed(x.rsi,0)}) · MACD ${x.macd_signal||'—'} · DBBMV ${x.dbbmv_signal||'—'}`;
  if(!m||!m.mom_label){
    return `<td title="No momentum yet — run Daily (price/momentum). Secondary: ${sec}">${MUTED_DASH}</td>`;
  }
  const splitOnly=m.dividend_adjusted===false;
  // only a dividend payer is hurt by a split-only price series
  const divWarn=(m.div_warn!==undefined)?m.div_warn:splitOnly;
  const s={divWarn,splitOnly,stale:m.stale===true,crash:m.crash_guard===true,rev:!!(m.reversal&&m.reversal.risk===true)};
  const rank=m.mom_bucket?` · rank ${m.mom_bucket}`:'';
  return `<td title="${momTooltip(m,s,sec)}">${tag(m.mom_label,MOMV2_COLOR[m.mom_label])}${momMarks(s)}`
    +`<div class="note">6M ${ratioPct(m.roc_6m)}${rank}</div></td>`;
}
function momTooltip(m,s,sec){
  const c=m.components||{}, ck=k=>c[k]===true?'✓':c[k]===false?'✗':'·';
  const q=m.quality||{}, dropped=(q.dropped_nonpos||0)+(q.dropped_spikes||0);
  const warn=s.divWarn?` ⚠ split-only price (${m.src||'stooq'}) — 12M may understate dividends`
                      :(s.splitOnly?` · split-only price (${m.src||'stooq'}), non-payer — accurate`:'');
  const cleaned=dropped?` · cleaned ${dropped} bad bar(s)`:'';
  const staleTxt=s.stale?` · STALE ${m.age_days}d old — run Daily`:'';
  const crashTxt=s.crash?' · ⚠ S9 crash guard: market risk-off, momentum crash-prone':'';
  const revTxt=s.rev?` · ↻ S9 reversal risk (3y ${ratioPct(m.reversal.cum_return)}, near top)`:'';
  return (`Composite ${m.mom_label} (${m.mom_score}/${m.mom_n} positive)`
    +` · 12-1 ${ratioPct(m.mom_12_1)} · 6M ${ratioPct(m.roc_6m)} · 12M ${ratioPct(m.roc_12m)}`
    +` · ${m.above_sma200===true?'above':m.above_sma200===false?'below':'?'} SMA200 · RSI ${fixed(m.rsi,0)}`
    +` · vs SPY ${m.excess_12_1!=null?signed(Math.round(m.excess_12_1*100))+'%':'?'}`
    +`  ||  12-1>0 ${ck('mom_12_1_pos')}  6M>0 ${ck('roc_6m_pos')}  >SMA200 ${ck('above_sma200')}  beats SPY ${ck('beats_mkt_12_1')}`
    +` · source ${m.src||'?'} · ${q.bars||'?'} bars · as of ${m.as_of||'?'}${warn}${cleaned}${staleTxt}${crashTxt}${revTxt}  ||  secondary: ${sec}`).replace(/"/g,'&quot;');
}
function momMarks(s){
  return (s.divWarn?` <span class="warnc" title="split-only price, dividend payer — 12M may understate">&#9888;</span>`:'')
    +(s.stale?` ${chip('stale','--warn','stale momentum — run Daily')}`:'')
    +(s.crash?` <span class="down" title="S9 crash guard: market risk-off (S&P below 200-DMA) — momentum crash-prone">&#9888;</span>`:'')
    +(s.rev?` <span style="color:color-mix(in srgb,var(--violet) 80%,var(--ink))" title="S9 long-horizon reversal: ~3y run extreme and near top — reversal-prone">&#8635;</span>`:'');
}
// cross-sectional momentum rank (Top / Mid / Bottom by vol-adjusted 12-1)
function rankCell(x){
  const m=x.momentum_v2;
  if(!m||!m.mom_bucket){return `<td>${MUTED_DASH}</td>`;}
  const pctile=(m.mom_rank_pct!=null)?Math.round(m.mom_rank_pct*100):null;
  const xs=m.excess_12_1!=null?` · vs SPY ${signed(Math.round(m.excess_12_1*100))}%`:'';
  const sub=pctile!=null?`<div class="note">${pctile} %ile${xs}</div>`:'';
  return `<td title="Rank by 12-1 ÷ volatility vs the other names on this tab${pctile!=null?` — ${pctile}th percentile (higher = stronger)`:''}. vs SPY = 12-1 minus SPY over the same dates (same on every tab)">`
    +`${tag(m.mom_bucket,RANK_COLOR[m.mom_bucket])}${sub}</td>`;
}
// Weinstein stage (domain/stage.py, plan 5b phase A): a readout beside momentum. It changes
// no Action. Tones: 1 base = muted, 2 advance = bull, 3 top = warn, 4 decline = bear.
const STAGE_TOK={1:'--muted',2:'--bull',3:'--warn',4:'--bear'};
const STAGE_SHORT={1:'ฐาน',2:'ขาขึ้น',3:'ยอด',4:'ขาลง'};
// stage and the momentum composite point opposite ways: '' when they agree
function stageConflict(st,label){
  if(!st||!st.stage||!label)return '';
  if(st.stage===2&&(label==='Weak'||label==='Negative'))return `Stage 2 ขาขึ้น แต่ momentum รวมเป็น ${label} — สัญญาณยังไม่ตรงกัน`;
  if(st.stage===4&&(label==='Positive'||label==='Strong'))return `Stage 4 ขาลง แต่ momentum รวมเป็น ${label} — สัญญาณยังไม่ตรงกัน`;
  return '';
}
// weeks in the current stage; held for the whole history window means at least that long
function stageWeeks(st){return st.since_weeks>=(st.history||[]).length?`${st.since_weeks}+`:`${st.since_weeks}`;}
function stageTip(st){
  if(!st.stage)return st.reason||'ยังไม่มี stage';
  return [`${st.name} มา ${stageWeeks(st)} สัปดาห์ (ณ ${st.as_of})`].concat(st.reasons||[]).concat([st.basis||'']).filter(Boolean).join(' · ');
}
// the chip on a card's signal row; '' when the row has no stage field yet
function stageChip(x){
  const m=x.momentum_v2||{}, st=m.stage;
  if(!st)return '';
  if(!st.stage)return `<span>Stage ${chip('&mdash;','--muted',esc(st.reason||'ประวัติราคาไม่พอ'))}</span>`;
  const why=stageConflict(st,m.mom_label);
  const mark=why?` <span class="warnc" title="${esc(why)}" aria-hidden="true">&#8644;</span><span class="sr">${esc(why)}</span>`:'';
  return `<span>${chip(`Stage ${st.stage} · ${stageWeeks(st)} สัปดาห์`,STAGE_TOK[st.stage],esc(stageTip(st)))}${mark}</span>`;
}
// 52 weekly stages as a colour strip; the text alternative counts the runs
function stageStrip(hist){
  if(!hist||!hist.length)return '';
  const runs=[]; hist.forEach(s=>{const r=runs[runs.length-1]; if(r&&r.s===s)r.n++; else runs.push({s,n:1});});
  const alt=runs.map(r=>`Stage ${r.s} ${r.n} สัปดาห์`).join(', ');
  return `<div class="stg-strip" role="img" aria-label="Stage ย้อนหลัง ${hist.length} สัปดาห์ เก่าไปใหม่: ${esc(alt)}">`
    +hist.map(s=>`<i style="background:var(${STAGE_TOK[s]||'--line'})"></i>`).join('')+`</div>`
    +`<div class="stg-axis note" aria-hidden="true"><span>${hist.length} สัปดาห์ก่อน</span><span>ล่าสุด</span></div>`
    +`<p class="note stg-runs" aria-hidden="true">${runs.length>3?'… → ':''}${runs.slice(-3).map(r=>`Stage ${r.s} ${r.n} สัปดาห์`).join(' → ')}</p>`
    +`<ul class="stg-key note" aria-hidden="true">${[1,2,3,4].map(s=>`<li><i style="background:var(${STAGE_TOK[s]})"></i>${s} ${STAGE_SHORT[s]}</li>`).join('')}</ul>`;
}
// the drawer box: stage, why, breakout, RS, history
function stagePanel(x){
  const m=x.momentum_v2||{}, st=m.stage;
  if(!st)return '';
  if(!st.stage)return `<div class="box"><h3>Stage (Weinstein)</h3><p class="note" style="margin:0">${esc(st.reason||'ยังไม่มี stage')}</p></div>`;
  const why=stageConflict(st,m.mom_label);
  const bo=st.breakout;
  const boTxt=!bo?'ไม่มีใน 8 สัปดาห์ล่าสุด'
    :`${bo.kind==='new_high'?'high ใหม่ 52 สัปดาห์':'ข้ามเส้น 30 สัปดาห์'} ${esc(bo.date)}`+(bo.vol_ratio==null?' · ไม่มี volume':` · volume ${nf(bo.vol_ratio,1)} เท่า${bo.vol_ok?'':' (ต่ำกว่าเกณฑ์)'}`);
  return `<div class="box"><h3>Stage (Weinstein) ${chip(`Stage ${st.stage} ${STAGE_SHORT[st.stage]}`,STAGE_TOK[st.stage])}</h3>
    ${why?`<p class="note warn" role="note" style="margin:0">&#8644; ${esc(why)}</p>`:''}
    <ul class="lines">
      <li><span>อยู่ใน stage นี้</span><b>${stageWeeks(st)} สัปดาห์</b></li>
      <li><span>ราคาเทียบเส้น 30 สัปดาห์</span><b class="${upcls(st.dist_pct)}">${sgn(st.dist_pct,1)}</b></li>
      <li><span>ความชันเส้น 30 สัปดาห์ (10 สัปดาห์)</span><b class="${upcls(st.slope_pct)}">${sgn(st.slope_pct,1)}</b></li>
      <li><span>แรงเทียบ SPY (Mansfield)</span><b class="${upcls(st.rs_mansfield_pct)}">${st.rs_mansfield_pct==null?'–':sgn(st.rs_mansfield_pct,1)}</b></li>
      <li><span>ห่างจาก high 52 สัปดาห์</span><b>${sgn(st.high52_dist_pct,1)}</b></li>
      <li><span>Breakout</span><b>${boTxt}</b></li></ul>
    ${stageStrip(st.history)}
    ${(st.reasons||[]).length?`<ul class="note stg-why">${st.reasons.map(r=>`<li>${esc(r)}</li>`).join('')}</ul>`:''}
    <p class="note" style="margin:0">ณ สัปดาห์ ${esc(st.as_of||'')}${st.partial_week_dropped?' · ตัดสัปดาห์นี้ที่ยังไม่ครบออก':''} · ใช้อ่านประกอบเท่านั้น ไม่เปลี่ยน Action · ${esc(st.basis||'')}</p></div>`;
}
function flagIcon(x){const fl=x.flags||[];if(!fl.length)return '';return ` <span class="tag" style="${tone('--warn')};cursor:help" title="${esc(fl.map(pp2pct).join('\n'))}">&#9873; ${fl.length}</span>`}
// a ticker the last refresh skipped (FMP quota): say so on the card, not only in a toast
function skippedBadge(x){if(!x.skipped)return '';return ` ${chip('ข้อมูลรอบก่อน','--warn',esc((x.flags||[])[0]||''))}`}

const EARN_TOK={beat:'--bull',meet:'--base',miss:'--bear',expand:'--bull',flat:'--base',contract:'--bear'};
const EARN_GLYPH={beat:'B',meet:'M',miss:'X',expand:'+',flat:'=',contract:'−'};
function earnDots(list,kind){
  return `<span class="dots">${(list||[]).map(e=>{
    const tip=kind==='mgn'?marginDotTip(e):surpriseDotTip(e,kind);
    return `<i class="ecirc" style="background:var(${EARN_TOK[e.grade]||'--muted'})" title="${esc(tip)}">${EARN_GLYPH[e.grade]||'?'}</i>`;
  }).join('')}</span>`;
}
function marginDotTip(e){
  const m=e.op_margin==null?'—':(e.op_margin*100).toFixed(1)+'%';
  const my=e.op_margin_yoy==null?'—':(e.op_margin_yoy*100).toFixed(1)+'%';
  const dp=e.delta_pp==null?'n/a':signed(e.delta_pp)+'%';
  return `${e.quarter||''} · ${(e.grade||'').toUpperCase()} ${dp} YoY\nOp margin ${m} vs yr-ago ${my}`;
}
function surpriseDotTip(e,kind){
  const sp=e.surprise_pct==null?'n/a':signed(e.surprise_pct)+'%';
  const act=kind==='eps'?(e.eps_actual??'—'):billions(e.rev_actual);
  const est=kind==='eps'?(e.eps_estimate??'—'):billions(e.rev_estimate);
  return `${e.quarter||''}${e.reported?' (ประกาศ '+e.reported+')':''} · ${(e.grade||'').toUpperCase()} ${sp}\n${kind.toUpperCase()} act ${act} vs est ${est}`;
}
// Says why an earnings row is empty instead of leaving it blank:
//   refresh -> old data schema, a Fundamental Refresh will fill it
//   n/a     -> primary AND fallback sources had no data
function earnMiss(st,k){
  const s=(st||{})[k]||{};
  const stale=s.reason==='stale-facts';
  const tip=s.detail||'ไม่มีข้อมูล — แหล่งหลักและสำรองไม่ตอบ';
  return `<span title="${esc(tip)}" class="${stale?'warnc':'muted'}" style="font-size:var(--t-xs);cursor:help">${stale?'&#10227; refresh':'n/a'}</span>`;
}
function earnRow(label,title,body){return `<div class="el"><span class="cap" title="${title}">${label}</span>${body}</div>`;}
// the card's three status rows: last four quarters as dots, then the latest result in words
function earnLine(label,list,kind,st,L){
  const last=list&&list.length?list[list.length-1]:null;
  const val=!last?'':kind==='mgn'?(last.delta_pp!=null?sgn(last.delta_pp,1):''):(last.surprise_pct!=null?sgn(last.surprise_pct,1):'');
  const grade=last?`<b style="color:color-mix(in srgb,var(${EARN_TOK[last.grade]||'--muted'}) 72%,var(--ink))">${esc(last.grade||'')}</b> <span class="num">${val}</span> <span class="note">${esc((L||qlab)(last.quarter))}</span>`:'';
  return `<div class="el"><span class="cap">${label}</span>${list&&list.length?earnDots(list.slice(-4),kind):earnMiss(st,kind)}<span class="elv">${grade}</span></div>`;
}
// A period end -> the calendar quarter holding most of that period: the date 45 days
// before it. '2026-06-30' -> "Q2'26"; a 52/53-week end in a quarter's first days
// (2026-10-03) -> Q3'26; NVDA's Jul 27 - Oct 25 quarter -> Q3'26. Anything else is shown
// as given (E147). Alone it can repeat: COST's 12-week quarters ending 2026-02-15 and
// 2026-05-10 both read Q1'26 (E149), so a card labels through qlabMap.
function qlab(q){const m=String(q||'').match(/^(\d{4})-(\d{2})-(\d{2})$/);if(!m)return q||'';const d=new Date(Date.UTC(+m[1],+m[2]-1,+m[3])-45*864e5);return `Q${Math.floor(d.getUTCMonth()/3)+1}'${String(d.getUTCFullYear()).slice(2)}`;}
// One filer's period ends -> {end: label}, distinct and in date order: oldest first, each end takes qlab's quarter or, if that is not past the previous label by the quarters elapsed (days / 91.3, at least 1), that many quarters on (E149)
function qlabMap(dates){const ds=[...new Set((dates||[]).filter(q=>/^\d{4}-\d{2}-\d{2}$/.test(String(q))))].sort(),out={};let pi=null,pt=null;for(const q of ds){const[y,m,d]=q.split('-').map(Number),t=Date.UTC(y,m-1,d),b=new Date(t-45*864e5);let i=b.getUTCFullYear()*4+Math.floor(b.getUTCMonth()/3);if(pi!==null)i=Math.max(i,pi+Math.max(1,Math.round((t-pt)/864e5/91.31)));out[q]=`Q${i%4+1}'${String(Math.floor(i/4)).slice(2)}`;pi=i;pt=t;}return out;}
// The label function for one card: the row's quarter_labels (each end from its own fiscal quarter in the SEC fiscal year, E159); qlabMap over every period end its EPS, REV and MGN rows name only where the row has none
function qlabsOf(x){const s=(x||{}).quarter_labels||{},m=qlabMap([...((x||{}).earnings_surprises||[]),...((x||{}).rev_surprises||[]),...((x||{}).margin_trend||[])].map(e=>e&&e.quarter));return q=>s[q]||m[q]||qlab(q);}
function earnCircles(x){
  const eps=x.earnings_surprises||[], rev=x.rev_surprises||[], mgn=x.margin_trend||[];
  const st=x.earn_status, L=qlabsOf(x);
  if(!eps.length && !rev.length && !mgn.length && !st)return MUTED_DASH;
  return `<div class="earn3" aria-label="ผลงบเทียบ consensus ไตรมาสล่าสุด">${earnLine('EPS',eps,'eps',st,L)}${earnLine('Rev',rev,'rev',st,L)}${earnLine('Mgn',mgn,'mgn',st,L)}</div>`;
}
// post-earnings drift, spelled out so it reads without hovering
function peadRow(pd){
  if(!pd.bias||pd.bias==='neutral')return '';
  const up=pd.bias==='up', strong=pd.strength==='strong';
  const q=pd.quarter?` &middot; ${esc(pd.quarter)}`:'';
  return earnRow('PEAD','Damodaran S25 (PEAD): ราคามักไหลตามทิศ earnings surprise ล่าสุดต่ออีกหลายสัปดาห์ — ใช้ประกอบจังหวะ ไม่ใช่เหตุผลหลัก',
    chip(`drift ${up?'&#8593;':'&#8595;'} ${strong?'strong':'mild'}${q}`,up?'--bull':'--bear',esc(pd.note||'')));
}
function eqBadge(x){
  if(!x.eq_verdict)return '';
  const m={CLEAN:'--bull',REVIEW:'--warn',LOW:'--bear'};
  return chip('EQ '+esc(x.eq_verdict),m[x.eq_verdict]||'--muted','Earnings quality (cash conversion / accruals / SBC)');
}
// the backend's value -> quality -> timing synthesis
function adviceLine(x){
  if(!x.advice)return '';
  return `<div class="advice" title="สังเคราะห์จากทุกค่าบน card ตามลำดับ Damodaran: มูลค่า → คุณภาพ → จังหวะ">${esc(pp2pct(x.advice))}</div>`;
}
// only the Action clause of the advice, for the collapsed card
function adviceAction(x){
  const a=pp2pct(x.advice||''); if(!a)return '';
  const i=a.lastIndexOf('Action:');
  return `<div class="advice" title="${esc(a)}">${esc(i>=0?a.slice(i+7).trim():a.split('|').pop().trim())}</div>`;
}
// D5: one moat, the engine's class (5-year ROIC vs WACC history), shown everywhere
function moatClass(x){return (((x.key_metrics||{}).labels||{}).moat||{}).value||null;}
function moatRank(x){return {wide:3,narrow:2,none:1}[moatClass(x)]||0;}
const MOAT_SHOW={wide:['Moat กว้าง','--bull'],narrow:['Moat แคบ','--base'],none:['ไม่มี moat','--bear']};
function moatChip(x){
  const c=moatClass(x), m=MOAT_SHOW[c]; if(!m)return '';
  const km=x.key_metrics||{}, s=km.spread_pct, l=PP_LABEL[moatLabel(x)];
  return ' '+chip(`${m[0]}${moatArrow(x)}`,m[1],`${esc(pp2pct((km.labels.moat||{}).text||''))}${s!=null?' · ROIC−WACC วันนี้ '+signed(s)+'%':''}${l?' · ลูกศร = แนวโน้ม moat '+l[0]+' (แท็บ คู่แข่ง & Moat)':''}`);
}
// The server decides the Action once (domain/advice.py), so the cell and the advice
// line always agree. In RISK-OFF it never reads BUY (S9 crash guard).
function dispAction(x){
  if(!x.action)return MUTED_DASH;
  const crash=((x.momentum_v2||{}).crash_guard)===true;
  const t=x.action==='ACCUMULATE'&&crash?'S9 crash guard: ตลาด RISK-OFF — momentum บวกไม่นับเป็นแรงหนุน จึงไม่ขึ้น BUY':'ดูเหตุผลในบรรทัด advice';
  return `<span title="${t}">${tag(esc(x.action),ACT_COLOR[x.action])}</span>`;
}
function guardBadges(x){
  const m=x.momentum_v2||{}; let h='';
  if(m.crash_guard===true)
    h+=`<div class="guard tone t-bear">&#9888; <b>S9 crash guard:</b> ตลาด RISK-OFF (S&amp;P ใต้ 200-DMA) — สัญญาณ momentum เชื่อไม่ได้ชั่วคราว ห้ามไล่ราคา</div>`;
  const rv=m.reversal||{};
  if(rv.risk===true)
    h+=`<div class="guard tone t-warn">&#9888; <b>S9 reversal:</b> วิ่งสะสม ~3 ปี ${ratioPct(rv.cum_return)} และอยู่ใกล้ยอดของช่วง — โซนกลับตัวระยะยาว อย่าไล่ราคา</div>`;
  return h;
}
// S3 bonds / S40-41 pricing assets. Must mirror config.ASSET_CLASS_MAP.
const ASSET_CLASS={"TLT":"bond","IEF":"bond","SHY":"bond","AGG":"bond","BND":"bond","LQD":"bond","TIP":"bond","GOVT":"bond","GLD":"gold","IAU":"gold","BTC-USD":"crypto","ETH-USD":"crypto","IBIT":"crypto"};
function pricingBadge(ac){
  if(ac==='bond')return chip('BOND &middot; rate risk (S3)','--info','Damodaran S3: ตราสารหนี้ — ความเสี่ยงหลักคืออัตราดอกเบี้ย (duration) ไม่ใช้ FV แบบหุ้น');
  return chip('PRICING ASSET (S40-41)','--violet','Damodaran S40-41: ไม่มีกระแสเงินสด → ตีมูลค่า (valuation) ไม่ได้ ได้แต่ตีราคา (pricing) — จำกัดน้ำหนัก อย่าปนกับส่วน value');
}
