// The Performance tab's record of what the cards said (domain/signal_log.py): each group's
// return over SPY once 3, 6 and 12 months have passed, and the readings moved off the card
// (the old Action, Rank, Stage) per holding.
async function loadSigTrack(){
  const el=document.getElementById('sigTrackBody'); if(!el)return;
  try{const r=await fetch('/api/signal-track'); el.innerHTML=sigTrackHTML(await r.json(),(window.__last||{}).rows||[]);}
  catch(e){el.innerHTML='<div class="banner tone t-bear">&#9888; โหลดผลติดตามคำแนะนำไม่ได้ ('+esc(String(e))+')</div>';}
}
function sigCell(h){return h?`<span class="${upcls(h.mean)}">${sgn(h.mean*100,1)}</span> <span class="note">ชนะ ${h.beat}/${h.n}</span>`:'<span class="note">รอข้อมูล</span>';}
function sigVerdict(g){return g.done?(g.m12.mean>0?'<span class="up">ดีกว่า SPY</span>':'<span class="down">แย่กว่า SPY</span>'):'<span class="note">ยังสรุปไม่ได้</span>';}
function sigHolding(x){
  const c=x.checklist||{}, m=x.momentum_v2||{}, st=(m.stage||{}).stage;
  const adv=pp2pct(x.advice||'').split('|').map(s=>s.trim()).filter(Boolean);
  return `<tr><th scope="row" class="l num">${esc(x.ticker)}</th><td class="l">${x.checklist?chkLevelTag(c):MUTED_DASH}</td><td class="l">${x.checklist?chkGateTag(c):MUTED_DASH}</td>
    <td class="l">${dispAction(x)}</td><td class="l">${m.mom_bucket?esc(m.mom_bucket):MUTED_DASH}</td><td class="l">${st?chip(`Stage ${st} ${STAGE_SHORT[st]}`,STAGE_TOK[st]):MUTED_DASH}</td>
    <td class="l" style="white-space:normal;min-width:240px"><details><summary>คำแนะนำเดิมและ Stage</summary><ul class="lines" style="gap:6px;margin:8px 0">${adv.map(a=>`<li style="grid-template-columns:1fr"><span>${esc(a)}</span></li>`).join('')}</ul>${stagePanel(x)}</details></td></tr>`;
}
function sigTrackHTML(d,rows){
  const g=(d&&d.groups)||[];
  const head=`<div class="phead" style="margin-top:20px"><h2 style="font-size:var(--t-lg)">ติดตามผลคำแนะนำ <span class="note">ผลตอบแทนหลัง 3, 6 และ 12 เดือน ลบผลตอบแทนของ SPY · บันทึกเองทุกครั้งที่ refresh</span></h2></div>`;
  if(!d||!d.since)return head+'<div class="empty">ยังไม่มีประวัติ — แอปเริ่มบันทึกเมื่อกด Run Daily หรือ Run Fundamental Refresh ครั้งถัดไป</div>';
  const body=g.map(r=>`<tr><th scope="row" class="l">${esc(r.label)}</th><td class="n">${r.now}</td><td class="n">${sigCell(r.m3)}</td><td class="n">${sigCell(r.m6)}</td><td class="n">${sigCell(r.m12)}</td><td class="l" style="white-space:nowrap">${sigVerdict(r)}</td></tr>`).join('');
  return head+`<div class="tw" tabindex="0" role="region" aria-label="ผลของคำแนะนำแต่ละกลุ่ม"><table><thead><tr><th scope="col" class="l">กลุ่ม</th><th scope="col" class="n">หุ้นตอนนี้</th><th scope="col" class="n">3 เดือน</th><th scope="col" class="n">6 เดือน</th><th scope="col" class="n">12 เดือน</th><th scope="col" class="l">สรุป</th></tr></thead><tbody>${body}</tbody></table></div>
    <p class="note">เริ่มบันทึก ${esc(d.since)} · นับสถานะของหุ้นแต่ละตัว ณ ต้นเดือน · รวมปันผลทั้งสองฝั่ง · ยังสรุปไม่ได้จนกว่าจะครบ 12 เดือน</p>
    <details class="pnl" style="margin-top:12px"><summary><b>รายหุ้น: Action เดิม, Rank และ Stage</b> <span class="note">ย้ายมาจากหน้าการ์ด รอผลจริง 12 เดือน</span></summary>
      <div class="tw" style="margin-top:10px" tabindex="0" role="region" aria-label="Action, Rank และ Stage รายหุ้น"><table><thead><tr><th scope="col" class="l">หุ้น</th><th scope="col" class="l">ธุรกิจ</th><th scope="col" class="l">ราคา</th><th scope="col" class="l">Action เดิม</th><th scope="col" class="l">Rank</th><th scope="col" class="l">Stage</th><th scope="col" class="l">รายละเอียด</th></tr></thead><tbody>${rows.map(sigHolding).join('')}</tbody></table></div></details>`;
}
