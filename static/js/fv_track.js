// The Performance tab's fair-value tracking (D16, domain/fv_track.py): each holding's FV per
// refresh against its price, and the FV moves that no input explains (a silent error).
async function loadFvTrack(){
  const el=document.getElementById('fvTrackBody'); if(!el)return;
  try{const r=await fetch('/api/fv-track'); el.innerHTML=fvTrackHTML(await r.json());}
  catch(e){el.innerHTML='<div class="banner tone t-bear">&#9888; โหลดประวัติ Fair Value ไม่ได้ ('+esc(String(e))+')</div>';}
}
// FV (solid) and price (dashed) on one small chart, both on the same $ scale
function fvSpark(series){
  const pts=(series||[]).filter(p=>p[1]!=null||p[2]!=null); if(pts.length<2)return '<span class="note">—</span>';
  const vs=pts.flatMap(p=>[p[1],p[2]]).filter(v=>v!=null), lo=Math.min(...vs), hi=Math.max(...vs);
  const X=i=>(i/(pts.length-1)*116+2).toFixed(1), Y=v=>(hi===lo?14:26-(v-lo)/(hi-lo)*24).toFixed(1);
  const line=(k,dash,col)=>{const p=pts.map((q,i)=>q[k]==null?null:X(i)+','+Y(q[k])).filter(Boolean);return p.length>1?`<polyline fill="none" stroke="var(${col})" stroke-width="1.5"${dash?' stroke-dasharray="3 2"':''} points="${p.join(' ')}"/>`:'';};
  return `<svg viewBox="0 0 120 28" width="120" height="28" role="img" aria-label="Fair Value เทียบราคา ${pts.length} ครั้ง">${line(2,true,'--muted')}${line(1,false,'--accent')}</svg>`;
}
function fvChg(d,k){return d&&d[k]!=null?`<span class="${upcls(d[k])}">${sgn(d[k],1)}</span>`:'–';}
function fvGap(d){if(!d||d.gap_closed==null)return '–';return d.gap_closed?'<span class="up">แคบลง</span>':'<span class="down">กว้างขึ้น</span>';}
function fvMove(r){
  const m=r.unexplained||r.last_move; if(!m)return '<span class="note">ครั้งแรก</span>';
  const head=m.fv_change_pct==null?'':`FV ${sgn(m.fv_change_pct,1)} (${esc(m.from)} → ${esc(m.to)})`;
  if(m.unexplained)return `<span class="down"><b>&#9888; ${head}</b> ไม่มี input ไหนเปลี่ยน</span>`;
  return `${head}${m.drivers.length?' · '+esc(m.drivers.slice(0,3).join(' · '))+(m.drivers.length>3?` · อีก ${m.drivers.length-3}`:''):''}`;
}
function fvTrackHTML(d){
  const rows=(d&&d.rows)||[], gc=d&&d.gap_closed_90d, un=(d&&d.unexplained_names)||[];
  const head=`<div class="phead" style="margin-top:20px"><h2 style="font-size:var(--t-lg)">ติดตาม Fair Value <span class="note">FV ทุกครั้งที่ refresh เทียบราคา · เตือนเมื่อ FV ขยับ ≥ ${nf((d||{}).jump_pct||10,0)}% โดยไม่มี input เปลี่ยน</span></h2></div>`;
  if(!rows.length)return head+'<div class="empty">ยังไม่มีประวัติ Fair Value — แอปเริ่มบันทึกเมื่อกด Run Fundamental Refresh ครั้งถัดไป</div>';
  const kpi=kpisHTML([['หุ้นที่มีประวัติ',String(rows.length)],
    ['FV ขยับโดยไม่มีสาเหตุ',un.length?`<span class="down">${un.length} ตัว</span>`:'<span class="up">ไม่มี</span>','',un.map(esc).join(', ')],
    ['ช่องว่างราคา–FV แคบลงใน 90 วัน',gc?`${gc.closed} / ${gc.of}`:'–','',gc?'':'ต้องมีประวัติอย่างน้อย 90 วัน']]);
  const body=rows.map(r=>`<tr><th scope="row" class="l num">${esc(r.ticker)}</th><td>${fvSpark(r.series)}</td>
    <td class="n">${usd(r.fv)}</td><td class="n">${usd(r.price)}</td><td class="n ${upcls(r.mos_pct)}">${r.mos_pct==null?'–':sgn(r.mos_pct,1)}</td>
    <td class="n">${fvChg(r.d30,'fv_change_pct')}</td><td class="n">${fvChg(r.d30,'price_change_pct')}</td>
    <td class="n">${fvChg(r.d90,'fv_change_pct')}</td><td class="n">${fvGap(r.d90)}</td>
    <td class="l" style="white-space:normal">${fvMove(r)}</td></tr>`).join('');
  return head+kpi+`<div class="tw" tabindex="0" role="region" aria-label="ประวัติ Fair Value รายหุ้น"><table><thead><tr>
    <th scope="col" class="l">หุ้น</th><th scope="col" class="l">FV กับราคา</th><th scope="col" class="n">FV ล่าสุด</th><th scope="col" class="n">ราคา</th><th scope="col" class="n">MoS</th>
    <th scope="col" class="n">FV 30 วัน</th><th scope="col" class="n">ราคา 30 วัน</th><th scope="col" class="n">FV 90 วัน</th><th scope="col" class="n">ช่องว่าง 90 วัน</th><th scope="col" class="l">การเปลี่ยนล่าสุด</th>
    </tr></thead><tbody>${body}</tbody></table></div><p class="note">เส้นทึบ = Fair Value · เส้นประ = ราคา · เก็บวันละ 1 ครั้งต่อหุ้น ย้อนหลังสูงสุด 260 ครั้ง</p>`;
}
