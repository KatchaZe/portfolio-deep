// The pre-buy checklist on the card (domain/checklist.py): is the business good, and does the
// price allow adding. Two answers, never one verdict. Display only.
const CHK_LEVEL={strong:['แข็งแรง','--bull'],middle:['กลาง','--base'],weak:['อ่อน','--bear']};
const CHK_GATE={ok:['ซื้อเพิ่มได้','--bull','ไม่ใช่คำแนะนำให้ซื้อ'],
  hold:['ถือได้ แต่ยังไม่ควรซื้อเพิ่ม','--warn',''],
  expensive:['แพงเกินด่าน','--bear','ห้ามซื้อเพิ่ม ถือต่อได้'],
  unrated:['ยังไม่มี rating','--muted','ห้ามซื้อเพิ่มจนกว่าจะประเมินได้']};
const CHK_NEAR=.01;   // a value this close to its line is marked: next quarter may flip it
function chkPct(v,plus,why){return v==null?(why?'ไม่ใช้':'ไม่มีข้อมูล'):(v<0?'−':plus&&v>0?'+':'')+nf(Math.abs(v)*100,1)+'%';}
function chkLevelTag(c){const l=CHK_LEVEL[c.level]||[c.why?'ไม่ตัดสิน':'ข้อมูลไม่พอ','--muted'];return tag(l[0],l[1]);}
function chkGateTag(c){const g=CHK_GATE[c.gate];return g?tag(g[0],g[1]):MUTED_DASH;}
// the newest quarter against the change usual for this firm, in standard deviations
function chkTrend(z){return z==null?'<span class="note">ประวัติไม่พอ</span>':z>.5?'<span class="up">ดีกว่า</span>':z<-.5?'<span class="down">อ่อนกว่า</span>':'ตามเดิม';}
function chkRow(c,k,label,value,line){
  const p=c.passes[k], near=line&&c.values[k]!=null&&Math.abs(c.values[k]-c.lines[k])<CHK_NEAR;
  return `<li class="${p==null?'na':p?'y':'n'}"><i aria-hidden="true">${p==null?'?':p?'✓':'✗'}</i>
    <span>${label}${near?' <span class="note warnc">ใกล้เส้น</span>':''}<span class="sr"> ${p==null?'ไม่มีข้อมูล':p?'ผ่าน':'ไม่ผ่าน'}</span></span>
    <span class="vl"><b>${value}</b>${line?`<span class="note">เส้น ${line}</span>`:''}</span></li>`;
}
function chkTiming(x){
  const m=x.momentum_v2||{};
  return `<div class="ch"><span class="cap">จังหวะ</span>${m.mom_label?tag(m.mom_label,MOMV2_COLOR[m.mom_label]):MUTED_DASH}<span class="note">momentum ไม่นับคะแนน</span></div>`;
}
function cardChecklist(x){
  const c=x.checklist;
  if(!c)return `<section class="chk"><p class="note" style="margin:0">ยังไม่มี checklist: วิเคราะห์หุ้นนี้ใหม่อีกครั้ง</p>${chkTiming(x)}</section>`;
  const v=c.values, l=c.lines, judged=v.fcf!=null||v.earnings_quality!=null, g=CHK_GATE[c.gate];
  const year=c.fcf_year?` <span class="note">(งบปี ${esc(String(c.fcf_year).slice(0,4))})</span>`:'';
  const e=(x.key_metrics||{}).moat_edge, weak=(((x.key_metrics||{}).labels||{}).health||{}).value==='weak';
  return `<section class="chk" aria-label="Checklist ก่อนซื้อ ${esc(x.ticker)}">
    <div class="ch"><span class="cap">ธุรกิจ</span>${chkLevelTag(c)}<span class="note">${c.known?`ผ่าน ${c.passed} จาก ${c.known}${c.known<3?' ค่าที่มีข้อมูล':''}`:'ยังไม่มีงบพอให้ตัดสิน'}</span></div>
    ${c.why?`<div class="note">${esc(c.why)}</div>`:''}
    <ul>${chkRow(c,'moat','Moat กว้าง',moatReading(x),'')}${chkRow(c,'fcf','FCF หลัง SBC'+year,chkPct(v.fcf,false,c.why),judged?chkPct(l.fcf):'')}${chkRow(c,'earnings_quality','เงินสดเทียบกำไร',chkPct(v.earnings_quality,true,c.why),judged?chkPct(l.earnings_quality,true):'')}</ul>
    ${judged?`<div class="note">เส้น = ${l.fixed?`8% / 4% เพราะกลุ่ม ${esc(c.industry||'นี้')} มีไม่ถึง 5 บริษัท`:`ค่ากลางของ ${esc(c.industry)} ${l.n} บริษัท`}</div>`:''}
    ${e?`<div class="guard tone t-warn">&#9888; moat ใกล้เส้นมาก: ถ้า WACC ขึ้นอีก ${nf(e.points,1)} จุด จะอ่านเป็น "แคบ"${e.fv_narrow!=null?` และ FV จะเหลือราว ${usd(e.fv_narrow)}`:''}</div>`:''}
    ${weak?`<div class="guard tone t-warn">&#9888; <b>สุขภาพการเงินอ่อน</b> ในอดีตกลุ่มนี้ราคาตก 30% ขึ้นไปใน 1 ปีบ่อยกว่ากลุ่มแข็งแรงราว 2 เท่า</div>`:''}
    <div class="ch"><span class="cap">ราคา</span>${chkGateTag(c)}<span class="note">${esc(c.gate_reason||g[2])}</span></div>
    ${chkTiming(x)}
    <div class="ch"><span class="cap">เทียบแนวโน้ม</span>${c.rev==null&&c.eps==null?'<span class="note">ไม่มีงบรายไตรมาสพอให้เทียบ</span>':`<span>รายได้ ${chkTrend(c.rev)} · EPS ${chkTrend(c.eps)}</span><span class="note">ไม่นับคะแนน</span>`}</div>
  </section>`;
}
