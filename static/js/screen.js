// The GARP screen on the Allocation tab: a quadrant map and a ranked table.
async function loadScreen(){
  const el=document.getElementById('garpScreen'); if(!el)return;
  try{const r=await fetch('/api/screen'); const d=await r.json(); renderScreen(d.items||[]);}catch(e){el.innerHTML='';}
}
// GARP map (D12): columns = the engine's moat class (D5), height = MoS minus the MoS
// its uncertainty asks for to BUY. Candidates sit in the shaded corner: a moat AND a
// gap at or above zero. Labels are nudged apart (with a leader line), not overprinted.
const GARP_CLIP=50;
function garpQuadrant(items){
  const pts=(items||[]).filter(i=>!i.unscreenable);
  if(!pts.length)return '';
  const W=420,H=336,L=44,R=12,T=24,B=284, cols={none:0,narrow:1,wide:2}, colW=(W-L-R)/3;
  const X=(m,k,n)=>L+colW*cols[m]+colW*(n>1?0.2+0.6*k/(n-1):0.5), Y=v=>B-(Math.max(-GARP_CLIP,Math.min(GARP_CLIP,v))+GARP_CLIP)/(2*GARP_CLIP)*(B-T);
  let s=`<rect x="${L+colW}" y="${T}" width="${2*colW}" height="${Y(0)-T}" fill="var(--bull)" opacity=".12"/>`;
  [-50,-25,0,25,50].forEach(v=>{s+=`<line x1="${L}" x2="${W-R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"${v===0?' stroke-dasharray="4 3" style="stroke:var(--muted)"':''}/><text x="${L-6}" y="${Y(v)+3}" text-anchor="end">${v>0?'+':''}${v}</text>`;});
  ['ไม่มี moat','Moat แคบ','Moat กว้าง'].forEach((t,k)=>{s+=`<line x1="${L+colW*k}" x2="${L+colW*k}" y1="${T}" y2="${B}" stroke="var(--line)"/><text x="${L+colW*(k+0.5)}" y="${B+40}" text-anchor="middle">${t}</text>`;});
  s+=`<text x="${W-R-4}" y="${T+12}" text-anchor="end" class="bull strong">มี moat × ต่ำกว่ามูลค่าพอ</text>`;
  s+=`<text x="12" y="${(T+B)/2}" text-anchor="middle" transform="rotate(-90 12 ${(T+B)/2})">MoS − MoS ที่ต้องการ (จุด %) →</text>`;
  const by={none:[],narrow:[],wide:[]}; pts.forEach(p=>by[p.moat].push(p));
  const labs=[], obs=[[W-R-150,T,W-R,T+16]];
  Object.keys(by).forEach(m=>{const g=by[m].sort((a,b)=>a.gap_pp-b.gap_pp); g.forEach((p,k)=>{
    const cx=X(m,k,g.length), cy=Y(p.gap_pp), c=p.candidate;
    s+=`<circle cx="${cx}" cy="${cy}" r="${c?6.5:5}" fill="${c?'var(--bull)':'var(--surface)'}" stroke="${c?'var(--bull)':'var(--muted)'}" stroke-width="1.8"><title>${esc(p.ticker)} — moat ${esc(p.moat)} · MoS ${p.mos_pct}% vs ที่ต้องการ ${p.req_mos_pct}% (${p.gap_pp>0?'+':''}${p.gap_pp} จุด)${Math.abs(p.gap_pp)>GARP_CLIP?' · ตัดที่ ±'+GARP_CLIP:''}${c?' · GARP candidate':''}</title></circle>`;
    obs.push([cx-7,cy-7,cx+7,cy+7]); labs.push({x:cx+9,y:cy+4,px:cx,py:cy,a:'start',t:p.ticker,c:c?'strong':''});});});
  s+=placeLabels(labs.sort((a,b)=>(b.c?1:0)-(a.c?1:0)),obs);
  const cand=pts.filter(i=>i.candidate).map(i=>i.ticker);
  return svgChart(W,H,`GARP map: แกนนอน moat แกนตั้ง MoS เทียบที่ต้องการ · ${cand.length} candidate${cand.length?': '+cand.join(', '):''}`,s);
}
// Rows the screen cannot place are listed greyed, not dropped: "not shown" must never
// read as "not attractive".
const MOAT_TH={wide:'กว้าง',narrow:'แคบ',none:'ไม่มี'};
function screenRow(it){
  const un=it.unscreenable;
  const cand=it.candidate?chip('candidate','--bull','GARP candidate: มี moat และ MoS ≥ ที่ต้องการ')
    :(un?`<span class="note" style="cursor:help" title="${esc('วัดไม่ได้: '+un+' — ไม่ได้แปลว่าไม่ดี แปลว่าข้อมูลไม่พอจะจัดอันดับ')}">วัดไม่ได้ &#9432;</span>`:MUTED_DASH);
  const pc=v=>v==null?'&mdash;':(v>0?'+':'')+v;
  return `<tr${un?' class="muted" style="background:var(--sunken)"':''}>`
    +`<th scope="row" class="l num" style="color:var(--ink)">${esc(it.ticker||'')}</th>`
    +`<td class="l muted">${esc(it.sector||'')}</td>`
    +`<td class="l">${it.moat?MOAT_TH[it.moat]:'&mdash;'}</td><td class="n">${it.mos_pct==null?'&mdash;':it.mos_pct+'%'}</td><td class="n">${it.req_mos_pct==null?'&mdash;':it.req_mos_pct+'%'}</td>`
    +`<td class="n"><b>${pc(it.gap_pp)}</b></td><td>${cand}</td>`
    +`<td class="l">${recoPill(it.recommendation)}</td></tr>`;
}
function renderScreen(items){
  const el=document.getElementById('garpScreen'); if(!el)return;
  const dv=document.getElementById('garpDiv'); if(!items||!items.length){el.innerHTML=''; if(dv)dv.style.display='none'; return;} if(dv)dv.style.display='block';
  const cands=items.filter(x=>x.candidate).length;
  const nUn=items.filter(x=>x.unscreenable).length;
  const rows=items.map(screenRow).join('');
  el.innerHTML=secHTML('G','GARP screen — moat &times; ต่ำกว่ามูลค่า',`Damodaran S13/S19 · ${cands} candidate(s)`,
    `<p class="note" style="margin:0 0 6px">candidate = มี moat (แคบหรือกว้าง) <b>และ</b> MoS ≥ MoS ที่ความไม่แน่นอนของตัวนั้นต้องการสำหรับ BUY`
    +(nUn?` &middot; <b class="warnc">${nUn} ตัววัดไม่ได้</b> (แสดงสีจางท้ายตาราง — ขาดข้อมูล ไม่ได้แปลว่าแย่)`:'')+`</p>`
    +`<div class="dgrid"><div style="max-width:560px">${garpQuadrant(items)}<p class="note" style="margin:4px 0 0">จุดทึบ = candidate · แกนตั้งตัดที่ ±${GARP_CLIP} จุด (ค่าจริงใน tooltip และตาราง)</p></div><div class="tw" tabindex="0" role="region" aria-label="ตาราง GARP"><table><caption class="sr">GARP screen ทุกตัว</caption><thead><tr>`
    +`<th scope="col" class="l">Ticker</th><th scope="col" class="l">Sector</th>`
    +`<th scope="col" class="l">Moat</th><th scope="col" class="n">MoS</th><th scope="col" class="n" title="MoS ที่ความไม่แน่นอนต้องการสำหรับ BUY">ต้องการ</th>`
    +`<th scope="col" class="n">ส่วนต่าง (จุด %)</th><th scope="col" class="l">Candidate</th>`
    +`<th scope="col" class="l">Rating</th></tr></thead><tbody>${rows}</tbody></table></div></div>`);
}
