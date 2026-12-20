/* ==========================================================================
   匯率參數管理（t_rate：檢視、篩選、新增、修改、刪除，即時連動批次提領與雜支）
   ========================================================================== */
let RATES_DATA=null, RATE_PAGE=1;

async function loadRates(force=false){
  try{
    const res=await fetch(`${API_BASE}/api/rates${force?"?force=1":""}`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"載入匯率參數失敗");
    RATES_DATA=d;
    const ymSel=document.getElementById("rateYm");
    if(ymSel){
      const cur=ymSel.value;
      ymSel.innerHTML=`<option value="">全部結算年月</option>`+(d.yms||[]).map(m=>`<option value="${esc(m)}">${esc(ymLabel(m))}</option>`).join("");
      ymSel.value=cur;
    }
    renderRates();
  }catch(e){toast(e.message,true);}
}

function renderRates(){
  if(!RATES_DATA)return;
  const ym=document.getElementById("rateYm")?.value||"";
  const q=(document.getElementById("rateQ")?.value||"").trim().toLowerCase();
  const all=RATES_DATA.items||[];
  const list=all.filter(x=>{
    if(ym&&x.ym!==ym)return false;
    if(q){
      const hay=`${x.no_str} ${x.ym} ${x.start} ${x.end} ${x.rate_str} ${x.note} ${x.creator}`.toLowerCase();
      if(!hay.includes(q))return false;
    }
    return true;
  });
  const cntEl=document.getElementById("rateCount");
  if(cntEl)cntEl.textContent=`共 ${all.length} 筆`;
  const fdEl=document.getElementById("rateFound");
  if(fdEl)fdEl.textContent=`顯示 ${list.length} / ${all.length} 筆`;

  const kpis=document.getElementById("rateKpis");
  if(kpis){
    const lt=RATES_DATA.latest;
    const qVal=(lt&&lt.quoted_rate>0)?esc(lt.quoted_str):"—";
    const sVal=(lt&&lt.rate>0)?esc(lt.rate_str):"—";
    const spanVal=(lt&&lt.start&&lt.end)?`${esc(lt.start)} ~ ${esc(lt.end)}`:"—";
    kpis.innerHTML=
      kpiCard({ttl:"即期牌告匯率",c:"#3B82F6",s:"#EAF2FE",ic:KIC.coin,vc:"var(--blue-ink)",val:qVal,pc:"b",pill:"台新現金賣出",
        side:lt&&lt.quoted_rate>0?`最新牌告（#${esc(lt.no_str)}）`:"尚未抓取台新牌告（可點右上角抓取）"})
     +kpiCard({ttl:"實際結算匯率",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.turn,vc:"var(--brand-deep)",val:sVal,pc:"p",pill:"最新生效",
        side:lt&&lt.rate>0?`1 RMB = ${esc(lt.rate_str)} TWD（連動批次提領與雜支）`:"尚無有效結算匯率"})
     +kpiCard({ttl:"匯率生效區間",c:"#0E8A5F",s:"#E7F7EF",ic:KIC.doc,vc:"var(--ink)",val:`<span style="font-size:17px">${spanVal}</span>`,pc:"g",pill:lt&&lt.ym?ymLabel(lt.ym):"最新時段",
        side:`全表共 ${all.length} 筆（涵蓋 ${(RATES_DATA.yms||[]).length} 個月）`});
  }

  const tb=document.getElementById("tbRate"), em=document.getElementById("emRate");
  if(!tb)return;
  const pageSize=Number(document.getElementById("rateSize")?.value||20);
  const total=list.length;
  const totalPages=Math.max(1,Math.ceil(total/pageSize));
  if(RATE_PAGE>totalPages)RATE_PAGE=totalPages;
  if(RATE_PAGE<1)RATE_PAGE=1;
  const startIdx=(RATE_PAGE-1)*pageSize;
  const pageRows=list.slice(startIdx,startIdx+pageSize);

  const pgEl=document.getElementById("ratePage"), rgEl=document.getElementById("rateRange"),
        prevEl=document.getElementById("ratePrev"), nextEl=document.getElementById("rateNext");
  if(pgEl)pgEl.textContent=`第 ${RATE_PAGE} / ${totalPages} 頁`;
  if(rgEl)rgEl.textContent=total?`顯示第 ${startIdx+1}–${Math.min(startIdx+pageRows.length,total)} 筆，共 ${total} 筆`:"共 0 筆";
  if(prevEl)prevEl.disabled=RATE_PAGE<=1;
  if(nextEl)nextEl.disabled=RATE_PAGE>=totalPages;

  if(!pageRows.length){tb.innerHTML="";if(em)em.style.display="block";return;}
  if(em)em.style.display="none";
  tb.innerHTML=pageRows.map(x=>{
    const zeroTag=x.rate<=0?` <span class="tag w">未填</span>`:"";
    const qTxt=x.quoted_rate>0?esc(x.quoted_str):`<span style="color:var(--ink3)">—</span>`;
    return `<tr>
      <td class="mono">#${esc(x.no_str||"—")}</td>
      <td class="mono"><b>${esc(x.ym?ymLabel(x.ym):"—")}</b></td>
      <td class="mono">${esc(x.start||"—")}</td>
      <td class="mono">${esc(x.end||"—")}</td>
      <td class="num">${qTxt}</td>
      <td class="num"><b style="color:${x.rate>0?"var(--ink)":"var(--ink3)"}">${esc(x.rate_str)}</b>${zeroTag}</td>
      <td style="font-size:12.5px;color:var(--ink2)">${esc(x.note||"—")}</td>
      <td class="mono" style="font-size:12px;color:var(--ink3)">${esc(x.updated_at||"—")}</td>
      <td style="white-space:nowrap">
        <button type="button" class="btn sm" onclick="openRateForm('${esc(x._rid)}')">編輯</button>
        <button type="button" class="btn sm" style="color:#DC2626" onclick="deleteRateAction('${esc(x._rid)}','${esc(x.start)}~${esc(x.end)}')">刪除</button>
      </td>
    </tr>`;
  }).join("");
}

async function fetchTaishinLive(){
  const res=await fetch(`${API_BASE}/api/rates/taishin-live`,{cache:"no-store"});
  const d=await res.json();
  if(!d.ok)throw Error(d.error||"無法取得台新銀行即時匯率");
  return d;
}

function openRateForm(rid="", tsPrefill=null){
  const item=rid?((RATES_DATA?.items||[]).find(x=>x._rid===rid)||null):null;
  const isEdit=Boolean(item);
  const today=new Date();
  const y=today.getFullYear(), m=String(today.getMonth()+1).padStart(2,"0");
  const lastDay=new Date(y,today.getMonth()+1,0).getDate();
  const defStart=item?.start||`${y}-${m}-01`;
  const defEnd=item?.end||`${y}-${m}-${String(lastDay).padStart(2,"0")}`;
  const defYm=item?.ym||`${y}${m}`;
  const defQuoted=tsPrefill?String(tsPrefill.cash_sell):(item?.quoted_str||"");
  const defRate=tsPrefill?String(tsPrefill.cash_sell):(item?(item.rate>0?item.rate_str:""):(RATES_DATA?.latest?.rate_str||""));
  const defNote=tsPrefill?`台新銀行現金賣出價（牌告 ${tsPrefill.quoted_at}）`:(item?.note||"");

  const html=`
    <div style="display:grid;gap:12px">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;border-radius:10px;background:#F8FAFC;border:1px solid var(--line)">
        <div style="font-size:12.5px;color:var(--ink2)" id="rfTsInfo">${tsPrefill?`台新銀行 CNY 現金賣出 <b>${tsPrefill.cash_sell}</b>（即期賣出 ${tsPrefill.spot_sell} · 牌告 ${esc(tsPrefill.quoted_at)}）`:"可一鍵抓取台新銀行最新人民幣（CNY）現金賣出價"}</div>
        <button type="button" class="btn sm" id="rfFetchTsBtn" style="white-space:nowrap">⚡ 抓取台新匯率</button>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <label style="display:flex;flex-direction:column;gap:4px;font-size:13px">
          <span>起算日 <b style="color:#DC2626">*</b></span>
          <input type="date" id="rfStart" value="${esc(defStart)}" style="height:36px;padding:0 10px;border:1px solid var(--line);border-radius:8px">
        </label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:13px">
          <span>結算日 <b style="color:#DC2626">*</b></span>
          <input type="date" id="rfEnd" value="${esc(defEnd)}" style="height:36px;padding:0 10px;border:1px solid var(--line);border-radius:8px">
        </label>
      </div>
      <label style="display:flex;flex-direction:column;gap:4px;font-size:13px">
        <span>結算年月 KEY（YYYYMM）</span>
        <input type="text" id="rfYm" value="${esc(defYm)}" placeholder="例如 202612" maxlength="6" style="height:36px;padding:0 10px;border:1px solid var(--line);border-radius:8px">
      </label>
      <label style="display:flex;flex-direction:column;gap:4px;font-size:13px">
        <span>即期牌告匯率（台新現金賣出 · 自動帶入不可編輯）</span>
        <input type="text" id="rfQuoted" value="${esc(defQuoted)}" readonly placeholder="請點擊上方抓取台新匯率" style="height:36px;padding:0 10px;border:1px solid var(--line);border-radius:8px;background:#F4F5F8;color:var(--ink2);cursor:not-allowed">
      </label>
      <label style="display:flex;flex-direction:column;gap:4px;font-size:13px">
        <span>實際結算匯率（1 RMB = ? TWD）<b style="color:#DC2626">*</b></span>
        <input type="number" id="rfRate" step="0.0001" min="0.0001" value="${esc(defRate)}" placeholder="例如 4.9721" style="height:36px;padding:0 10px;border:1px solid var(--line);border-radius:8px">
      </label>
      <div id="rfPreview" style="padding:10px 12px;border-radius:8px;background:var(--brand-soft);color:var(--brand-deep);font-size:13px"></div>
      <label style="display:flex;flex-direction:column;gap:4px;font-size:13px">
        <span>備註（選填）</span>
        <input type="text" id="rfNote" value="${esc(defNote)}" placeholder="例如：台新銀行現金賣出價／12 月第一批結算" style="height:36px;padding:0 10px;border:1px solid var(--line);border-radius:8px">
      </label>
    </div>`;

  openDrawer(isEdit?`編輯匯率 #${item.no_str}`:"新增時段匯率",
    "儲存後即時生效於「批次提領」與「雜支帳本」的台幣／人民幣結算換算",
    html,
    async()=>{
      const rec={
        start:document.getElementById("rfStart")?.value||"",
        end:document.getElementById("rfEnd")?.value||"",
        ym:document.getElementById("rfYm")?.value||"",
        quoted_rate:document.getElementById("rfQuoted")?.value||"",
        rate:document.getElementById("rfRate")?.value||"",
        note:document.getElementById("rfNote")?.value||""
      };
      const url=isEdit?`${API_BASE}/api/rates/update`:`${API_BASE}/api/rates/create`;
      const payload=isEdit?{record_id:item._rid,record:rec}:{record:rec};
      const res=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      const d=await res.json();
      if(!d.ok){toast(d.error||"儲存失敗",true);return false;}
      toast(isEdit?`✓ 已更新匯率（實際結算 ${rec.rate}）`:`✓ 已新增匯率 #${d.no}（實際結算 ${rec.rate}）`);
      await loadRates(true);
      try{BATCH=null;}catch(_){}
      return true;
    }
  );

  // 即時換算預覽、起算日連動與抽屜內抓取台新匯率
  const updPrev=()=>{
    const r=parseFloat(document.getElementById("rfRate")?.value||"0");
    const pv=document.getElementById("rfPreview");
    if(!pv)return;
    if(r>0){
      const rmb=(10000/r).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
      pv.innerHTML=`換算預覽：<b>NT$ 10,000 ÷ ${r} ≈ ¥ ${rmb} RMB</b>　｜　<b>¥ 1,000 RMB × ${r} = NT$ ${(1000*r).toLocaleString("en-US",{maximumFractionDigits:2})}</b>`;
    }else{
      pv.textContent="請輸入大於 0 的實際結算匯率（例如 4.9721）";
    }
  };
  document.getElementById("rfRate")?.addEventListener("input",updPrev);
  document.getElementById("rfStart")?.addEventListener("change",e=>{
    const s=e.target.value||"";
    const ymEl=document.getElementById("rfYm");
    if(s.length>=7&&ymEl)ymEl.value=s.slice(0,7).replace("-","");
  });
  document.getElementById("rfFetchTsBtn")?.addEventListener("click",async()=>{
    const b=document.getElementById("rfFetchTsBtn"), info=document.getElementById("rfTsInfo");
    b.disabled=true;b.textContent="抓取中…";
    try{
      const ts=await fetchTaishinLive();
      document.getElementById("rfQuoted").value=ts.cash_sell;
      document.getElementById("rfRate").value=ts.cash_sell;
      const nEl=document.getElementById("rfNote");
      if(nEl&&(!nEl.value||nEl.value.startsWith("台新銀行")))nEl.value=`台新銀行現金賣出價（牌告 ${ts.quoted_at}）`;
      if(info)info.innerHTML=`台新銀行 CNY 現金賣出 <b>${ts.cash_sell}</b>（即期賣出 ${ts.spot_sell} · 牌告 ${esc(ts.quoted_at)}）`;
      updPrev();
      toast(`✓ 已帶入台新銀行現金賣出價 ${ts.cash_sell}`);
    }catch(e){toast(e.message,true);}
    finally{b.disabled=false;b.textContent="⚡ 抓取台新匯率";}
  });
  updPrev();
}

document.getElementById("rateFetchTsBtn")?.addEventListener("click",async()=>{
  const b=document.getElementById("rateFetchTsBtn");
  b.disabled=true;b.textContent="⏳ 抓取台新匯率中…";
  try{
    const ts=await fetchTaishinLive();
    toast(`✓ 已取得台新銀行現金賣出價 ${ts.cash_sell}（牌告 ${ts.quoted_at}）`);
    openRateForm("",ts);
  }catch(e){toast(e.message,true);}
  finally{b.disabled=false;b.textContent="⚡ 抓取台新銀行即時匯率";}
});

async function deleteRateAction(rid,lbl){
  const ok=await uiConfirm({
    title:"刪除匯率紀錄",
    msg:`確定要刪除時段「${lbl}」的匯率紀錄嗎？\n刪除後將同步重新計算該月份的結算匯率。`,
    okText:"確認刪除",
    danger:true,
    icon:"🗑"
  });
  if(!ok)return;
  try{
    const res=await fetch(`${API_BASE}/api/rates/delete`,{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({record_id:rid})
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"刪除失敗");
    toast("✓ 已刪除該筆匯率紀錄");
    await loadRates(true);
  }catch(e){toast(e.message,true);}
}
document.getElementById("rateAddBtn")?.addEventListener("click",()=>openRateForm(""));
document.getElementById("rateYm")?.addEventListener("change",()=>{RATE_PAGE=1;renderRates();});
document.getElementById("rateQ")?.addEventListener("input",()=>{RATE_PAGE=1;renderRates();});
document.getElementById("rateSize")?.addEventListener("change",()=>{RATE_PAGE=1;renderRates();});
document.getElementById("ratePrev")?.addEventListener("click",()=>{if(RATE_PAGE>1){RATE_PAGE--;renderRates();}});
document.getElementById("rateNext")?.addEventListener("click",()=>{RATE_PAGE++;renderRates();});
document.getElementById("rateReset")?.addEventListener("click",()=>{
  const a=document.getElementById("rateYm"), b=document.getElementById("rateQ");
  if(a)a.value="";if(b)b.value="";
  RATE_PAGE=1;
  renderRates();
});
