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
      <div class="form">
        <label>起算日<span class="req">*</span></label>
        <input type="date" id="rfStart" value="${esc(defStart)}">
        <label>結算日<span class="req">*</span></label>
        <input type="date" id="rfEnd" value="${esc(defEnd)}">
        <label>結算年月 KEY</label>
        <input type="text" id="rfYm" value="${esc(defYm)}" placeholder="YYYYMM，例如 202612" maxlength="6">
        <label>即期牌告匯率</label>
        <input type="text" id="rfQuoted" class="ro" readonly value="${esc(defQuoted)}" placeholder="請點擊上方抓取台新匯率（自動帶入）" tabindex="-1">
        <label>實際結算匯率<span class="req">*</span></label>
        <input type="number" id="rfRate" step="0.0001" min="0.0001" value="${esc(defRate)}" placeholder="例如 4.9721（1 RMB = ? TWD）">
        <label>換算預覽</label>
        <div id="rfPreview" style="padding:8px 12px;border-radius:8px;background:var(--brand-soft);color:var(--brand-deep);font-size:12.5px;line-height:1.5"></div>
        <label>備註</label>
        <input type="text" id="rfNote" value="${esc(defNote)}" placeholder="例如：台新銀行現金賣出價／12 月第一批結算">
      </div>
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

/* ==========================================================================
   營運商匯差管理（固定加點歷史規則 ＋ 歷史雜支回溯重算）
   ========================================================================== */
let SPREADS_DATA=null, RATE_TAB="base";

function switchRateTab(tab){
  RATE_TAB=tab==="spread"?"spread":"base";
  document.querySelectorAll("#rateTabs [data-rtab]").forEach(b=>{
    b.classList.toggle("on",b.dataset.rtab===RATE_TAB);
  });
  const pb=document.getElementById("ratePaneBase");
  const ps=document.getElementById("ratePaneSpread");
  if(pb)pb.style.display=RATE_TAB==="base"?"":"none";
  if(ps)ps.style.display=RATE_TAB==="spread"?"":"none";
  if(RATE_TAB==="spread")loadSpreads(false);
}
document.querySelectorAll("#rateTabs [data-rtab]").forEach(b=>{
  b.addEventListener("click",()=>switchRateTab(b.dataset.rtab));
});

async function loadSpreads(force=false){
  try{
    const res=await fetch(`${API_BASE}/api/rates/spreads${force?"?force=1":""}`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"載入營運商匯差失敗");
    SPREADS_DATA=d;
    renderSpreads();
  }catch(e){toast(e.message,true);}
}

function _fmtSpread(v){
  const n=Number(v||0);
  if(!n)return `<span style="color:var(--ink3)">0</span>`;
  const txt=n>0?`+${n}`:String(n);
  return `<b style="color:${n>0?"#B45309":"#0E8A5F"}">${esc(txt)}</b>`;
}

function renderSpreads(){
  if(!SPREADS_DATA)return;
  const d=SPREADS_DATA;
  const kpis=document.getElementById("spreadKpis");
  if(kpis){
    const configured=(d.overview||[]).filter(x=>x.rule_id);
    const sps=configured.map(x=>Number(x.spread||0));
    const rangeTxt=sps.length
      ? `${Math.min(...sps)>0?"+":""}${Math.min(...sps)} ~ ${Math.max(...sps)>0?"+":""}${Math.max(...sps)}`
      : "—";
    kpis.innerHTML=
      kpiCard({ttl:"當前實際結算匯率",c:"#3B82F6",s:"#EAF2FE",ic:KIC.coin,vc:"var(--blue-ink)",
        val:d.base_rate>0?esc(String(d.base_rate)):"—",pc:"b",pill:"公用匯率",
        side:esc(d.base_source||"—")})
     +kpiCard({ttl:"已設匯差營運商",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.turn,vc:"var(--brand-deep)",
        val:`${d.configured_count||0} / ${d.operator_count||0}`,pc:"p",pill:"固定加點",
        side:`歷史規則共 ${(d.rules||[]).length} 筆（未設定者預設 0）`})
     +kpiCard({ttl:"當前匯差區間",c:"#0E8A5F",s:"#E7F7EF",ic:KIC.doc,vc:"var(--ink)",
        val:esc(rangeTxt),pc:"g",pill:`生效日 ${esc(d.as_of||"")}`,
        side:"真實結算匯率 = 實際結算匯率 + 匯差"});
  }

  // 營運商總覽表
  const q=(document.getElementById("spreadQ")?.value||"").trim().toLowerCase();
  const ovAll=d.overview||[];
  const ov=ovAll.filter(x=>{
    if(!q)return true;
    return `${x.op_name} ${x.rule_note} ${x.source}`.toLowerCase().includes(q);
  });
  const fd=document.getElementById("spreadFound");
  if(fd)fd.textContent=`顯示 ${ov.length} / ${ovAll.length} 位營運商`;

  const tbOv=document.getElementById("tbSpreadOv"), emOv=document.getElementById("emSpreadOv");
  if(tbOv){
    if(!ov.length){tbOv.innerHTML="";if(emOv)emOv.style.display="block";}
    else{
      if(emOv)emOv.style.display="none";
      tbOv.innerHTML=ov.map(x=>{
        const span=x.rule_id
          ? `${esc(x.effective_from)} ~ ${esc(x.effective_to||"至今")}`
          : `<span style="color:var(--ink3)">未設定（預設 0）</span>`;
        const srcBadge=x.source==="主檔"
          ? `<span class="tag p">主檔</span>`
          : `<span class="tag">${esc(x.source||"—")}</span>`;
        return `<tr>
          <td><b>${esc(x.op_name)}</b>${x.rule_count?` <span style="font-size:11.5px;color:var(--ink3)">(${x.rule_count}筆)</span>`:""}</td>
          <td>${srcBadge}</td>
          <td class="num mono">${x.base_rate>0?esc(String(x.base_rate)):"—"}</td>
          <td class="num mono">${_fmtSpread(x.spread)}</td>
          <td class="num mono"><b style="color:var(--brand-deep)">${x.effective_rate>0?esc(String(x.effective_rate)):"—"}</b></td>
          <td class="mono" style="font-size:12.5px">${span}</td>
          <td style="font-size:12.5px;color:var(--ink2)">${esc(x.rule_note||"—")}</td>
          <td style="white-space:nowrap">
            <button type="button" class="btn sm pri" onclick="openSpreadForm('','${esc(x.op_name)}')">調整匯差</button>
            <button type="button" class="btn sm" onclick="openSpreadHistDrawer('${esc(x.op_name)}')">歷史</button>
          </td>
        </tr>`;
      }).join("");
    }
  }
}

function openSpreadHistDrawer(initialOp=""){
  if(!SPREADS_DATA){toast("匯差資料尚未載入",true);return;}
  let curOp=initialOp||"";
  const ops=[...new Set((SPREADS_DATA.overview||[]).map(x=>x.op_name))].sort();

  const html=`
    <div style="display:grid;gap:12px">
      <div class="filters" style="border:1px solid var(--line2);border-radius:10px;padding:10px 12px">
        <select id="shOp">
          <option value="">全部營運商</option>
          ${ops.map(o=>`<option value="${esc(o)}"${o===curOp?" selected":""}>${esc(o)}</option>`).join("")}
        </select>
        <button type="button" class="btn pri sm" id="shAddBtn">＋ 新增匯差規則</button>
        <span class="found" id="shFound"></span>
      </div>
      <div id="shBody"></div>
    </div>`;

  openDrawer(
    curOp?`歷史匯差紀錄 · ${curOp}`:"全部營運商歷史匯差紀錄",
    "檢視、編輯或刪除各營運商的固定加點匯差生效區間",
    html,
    null
  );
  document.getElementById("drawer")?.classList.add("wide");

  const renderHist=()=>{
    const titleEl=document.getElementById("drTitle");
    if(titleEl)titleEl.textContent=curOp?`歷史匯差紀錄 · ${curOp}`:"全部營運商歷史匯差紀錄";
    const rAll=SPREADS_DATA?.rules||[];
    const list=curOp?rAll.filter(x=>x.op_name===curOp):rAll;
    const fd=document.getElementById("shFound");
    if(fd)fd.textContent=`共 ${list.length} 筆`;
    const body=document.getElementById("shBody");
    if(!body)return;
    if(!list.length){
      body.innerHTML=`<div class="empty" style="display:block;border:1px dashed var(--line);border-radius:10px">${curOp?`「${esc(curOp)}」`:""}尚未建立任何匯差規則；未設定者預設匯差為 0（直接採用實際結算匯率）。</div>`;
      return;
    }
    const showOp=!curOp;
    body.innerHTML=`<div class="tw" style="border:1px solid var(--line2);border-radius:10px"><table>
      <thead><tr>
        ${showOp?"<th>營運商</th>":""}
        <th>生效起日</th><th>生效迄日</th><th class="num">匯差（加點）</th>
        <th>備註</th><th>更新人</th><th>更新時間</th><th>操作</th>
      </tr></thead>
      <tbody>
        ${list.map(x=>`<tr>
          ${showOp?`<td><b>${esc(x.op_name)}</b></td>`:""}
          <td class="mono">${esc(x.effective_from||"—")}</td>
          <td class="mono">${x.effective_to?esc(x.effective_to):`<span class="tag g">至今有效</span>`}</td>
          <td class="num mono">${_fmtSpread(x.spread)}</td>
          <td style="font-size:12.5px;color:var(--ink2)">${esc(x.note||"—")}</td>
          <td style="font-size:12.5px;color:var(--ink3)">${esc(x.updated_by||"—")}</td>
          <td class="mono" style="font-size:12px;color:var(--ink3)">${esc(x.updated_at||"—")}</td>
          <td style="white-space:nowrap">
            <button type="button" class="btn sm" onclick="openSpreadForm('${esc(x.record_id)}','')">編輯</button>
            <button type="button" class="btn sm" style="color:#DC2626" onclick="deleteSpreadAction('${esc(x.record_id)}','${esc(x.op_name)} ${esc(x.effective_from)} ${esc(x.spread_str)}','${esc(curOp)}')">刪除</button>
          </td>
        </tr>`).join("")}
      </tbody>
    </table></div>`;
  };

  document.getElementById("shOp")?.addEventListener("change",e=>{
    curOp=e.target.value||"";
    renderHist();
  });
  document.getElementById("shAddBtn")?.addEventListener("click",()=>openSpreadForm("",curOp));
  renderHist();
}

function openSpreadForm(rid="", prefillOp=""){
  const rules=SPREADS_DATA?.rules||[];
  const item=rid?(rules.find(x=>x.record_id===rid)||null):null;
  const isEdit=Boolean(item);
  const ops=[...new Set((SPREADS_DATA?.overview||[]).map(x=>x.op_name))].sort();
  const baseR=Number(SPREADS_DATA?.base_rate||0);
  const today=new Date();
  const defFrom=item?.effective_from||`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,"0")}-${String(today.getDate()).padStart(2,"0")}`;
  const defTo=item?.effective_to||"";
  const defOp=item?.op_name||prefillOp||"";
  const curOv=defOp?(SPREADS_DATA?.overview||[]).find(x=>x.op_name===defOp):null;
  const defSpread=isEdit?String(item.spread):(curOv&&curOv.rule_id?String(curOv.spread):"");
  const defNote=item?.note||"";

  const opOpts=[...new Set([...ops,defOp].filter(Boolean))].sort();
  const html=`
    <div style="display:grid;gap:12px">
      <div class="form">
        <label>營運商<span class="req">*</span></label>
        <select id="sfOp">
          <option value="">請選擇營運商</option>
          ${opOpts.map(o=>`<option value="${esc(o)}"${o===defOp?" selected":""}>${esc(o)}</option>`).join("")}
        </select>
        <label>生效起日<span class="req">*</span></label>
        <input type="date" id="sfFrom" value="${esc(defFrom)}">
        <label>生效迄日</label>
        <input type="date" id="sfTo" value="${esc(defTo)}" title="留空代表至今有效">
        <label>匯差（加點）<span class="req">*</span></label>
        <input type="number" id="sfSpread" step="0.0001" value="${esc(defSpread)}" placeholder="例如 0.03 或 -0.01">
        <label>真實匯率試算</label>
        <div id="sfPreview" style="padding:8px 12px;border-radius:8px;background:var(--brand-soft);color:var(--brand-deep);font-size:12.5px;line-height:1.5"></div>
        <label>備註</label>
        <input type="text" id="sfNote" value="${esc(defNote)}" placeholder="例如：2026/12 起調漲 +0.02">
      </div>
      ${!isEdit?`<label style="display:flex;align-items:center;gap:8px;font-size:12.5px;color:var(--ink2);padding-left:2px">
        <input type="checkbox" id="sfAutoClose" checked>
        <span>若未填生效迄日，自動將該營運商原本「至今有效」的舊規則迄日設為新起日前一天</span>
      </label>`:""}
    </div>`;

  openDrawer(
    isEdit?`編輯匯差規則 · ${item.op_name}`:(prefillOp?`調整匯差 · ${prefillOp}`:"新增營運商匯差規則"),
    "真實結算匯率 = 實際結算匯率 + 固定加點匯差",
    html,
    async()=>{
      const rec={
        op_name:(document.getElementById("sfOp")?.value||"").trim(),
        effective_from:document.getElementById("sfFrom")?.value||"",
        effective_to:document.getElementById("sfTo")?.value||"",
        spread:document.getElementById("sfSpread")?.value||"0",
        note:(document.getElementById("sfNote")?.value||"").trim(),
        auto_close_prev:isEdit?false:Boolean(document.getElementById("sfAutoClose")?.checked),
      };
      if(!rec.op_name){toast("請選擇營運商",true);return false;}
      if(!rec.effective_from){toast("請選擇生效起日",true);return false;}
      if(rec.spread===""||isNaN(Number(rec.spread))){toast("請輸入有效的匯差數字",true);return false;}
      const url=isEdit?`${API_BASE}/api/rates/spreads/update`:`${API_BASE}/api/rates/spreads/create`;
      const payload=isEdit?{record_id:item.record_id,record:rec}:{record:rec};
      const res=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      const d=await res.json();
      if(!d.ok){toast(d.error||"儲存失敗",true);return false;}
      toast(isEdit?`✓ 已更新「${rec.op_name}」匯差規則`:`✓ 已新增「${rec.op_name}」匯差規則（${Number(rec.spread)>0?"+":""}${rec.spread}）`);
      await loadSpreads(true);
      try{BATCH=null;localStorage.removeItem(_CK+"expenses");}catch(_){}
      return true;
    }
  );

  const updPrev=()=>{
    const pv=document.getElementById("sfPreview");
    const sv=document.getElementById("sfSpread")?.value;
    if(!pv)return;
    const sp=sv===""?NaN:Number(sv);
    if(isNaN(sp)){pv.textContent="請輸入固定加點匯差（例如 0.03、0.05、-0.01）";return;}
    const spTxt=sp===0?"0":(sp>0?`+${sp}`:String(sp));
    if(baseR>0){
      const eff=Math.round((baseR+sp)*10000)/10000;
      pv.innerHTML=`實際結算匯率 ${baseR} ${spTxt} = <b>真實結算匯率 ${eff}</b>`;
    }else{
      pv.innerHTML=`固定加點匯差：<b>${spTxt}</b>（目前尚無實際結算匯率）`;
    }
  };
  document.getElementById("sfSpread")?.addEventListener("input",updPrev);
  updPrev();
}

async function deleteSpreadAction(rid, lbl, reopenHistOp=null){
  const ok=await uiConfirm({
    title:"刪除營運商匯差規則",
    msg:`確定要刪除「${lbl}」這筆匯差規則嗎？\n刪除後批次提領會即時重算；歷史雜支如需重算請點「試算並回溯修正歷史雜支」。`,
    okText:"確認刪除",
    danger:true,
    icon:"🗑"
  });
  if(!ok)return;
  try{
    const res=await fetch(`${API_BASE}/api/rates/spreads/delete`,{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({record_id:rid})
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"刪除失敗");
    toast("✓ 已刪除匯差規則");
    await loadSpreads(true);
    try{BATCH=null;localStorage.removeItem(_CK+"expenses");}catch(_){}
    if(reopenHistOp!==null)openSpreadHistDrawer(reopenHistOp);
  }catch(e){toast(e.message,true);}
}

function openRecalcDrawer(prefillOp=""){
  const ops=[...new Set((SPREADS_DATA?.overview||[]).map(x=>x.op_name))].sort();
  const html=`
    <div style="display:grid;gap:12px">
      <div style="font-size:12.5px;color:var(--ink2);line-height:1.6;padding:10px 12px;background:#F8FAFC;border:1px solid var(--line);border-radius:8px">
        依「匯率參數（<b>實際結算匯率</b>）」與「<b>營運商匯差</b>歷史規則」，重新試算並修正 <b>17 雜支帳本</b> 中幣別為 <b>TW（新台幣）</b> 的「真實結算匯率」與「折合RMB」。<br>
        已關帳鎖定的月份會自動跳過保護。
      </div>
      <div class="form">
        <label>營運商</label>
        <select id="rcOp">
          <option value="">全部營運商</option>
          ${ops.map(o=>`<option value="${esc(o)}"${o===prefillOp?" selected":""}>${esc(o)}</option>`).join("")}
        </select>
        <label>起始年月</label>
        <input id="rcFrom" maxlength="6" placeholder="YYYYMM（留空＝最早）">
        <label>結束年月</label>
        <input id="rcTo" maxlength="6" placeholder="YYYYMM（留空＝最新）">
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <button type="button" class="btn pri" id="rcPreviewBtn">🔍 預覽影響差異</button>
        <button type="button" class="btn" id="rcApplyBtn" disabled style="border-color:#DC2626;color:#DC2626">✓ 確認套用回溯修正</button>
      </div>
      <div id="rcResult" style="min-height:80px;font-size:12.5px;color:var(--ink3)">點擊「預覽影響差異」以檢視將被更新的筆數與金額變化。</div>
    </div>`;

  openDrawer("試算並回溯修正歷史雜支匯率","17 雜支帳本 · 台幣（TW）紀錄批次重算",html,null);
  document.getElementById("drawer")?.classList.add("wide");

  let lastPreviewParams=null;
  const pvBtn=document.getElementById("rcPreviewBtn");
  const apBtn=document.getElementById("rcApplyBtn");
  const resBox=document.getElementById("rcResult");

  const getParams=()=>({
    op:document.getElementById("rcOp")?.value||"",
    ym_from:(document.getElementById("rcFrom")?.value||"").trim(),
    ym_to:(document.getElementById("rcTo")?.value||"").trim(),
  });

  const renderPreview=(d)=>{
    const lockWarn=d.locked_skipped_count>0
      ? `<div style="margin:8px 0;padding:8px 10px;border-radius:8px;background:#FEF3C7;color:#92400E">⚠ 有 ${d.locked_skipped_count} 筆位於已關帳月份（${esc((d.locked_yms||[]).join("、"))}），將自動跳過不修改。</div>`
      : "";
    const sumRows=(d.summary_by_ym_op||[]).map(x=>`<tr>
      <td class="mono">${esc(ymLabel(x.ym))}</td>
      <td>${esc(x.op)}</td>
      <td class="num">${x.count}</td>
      <td class="num mono">${esc(String(x.sample_old_rate))} → <b>${esc(String(x.sample_new_rate))}</b></td>
      <td class="num mono">${x.sample_spread>0?"+":""}${esc(String(x.sample_spread))}</td>
      <td class="num mono">${Number(x.old_rmb).toLocaleString("en-US",{minimumFractionDigits:2})}</td>
      <td class="num mono">${Number(x.new_rmb).toLocaleString("en-US",{minimumFractionDigits:2})}</td>
      <td class="num mono" style="color:${x.diff_rmb>0?"#B45309":(x.diff_rmb<0?"#0E8A5F":"var(--ink3)")}"><b>${x.diff_rmb>0?"+":""}${Number(x.diff_rmb).toLocaleString("en-US",{minimumFractionDigits:2})}</b></td>
    </tr>`).join("");
    resBox.innerHTML=`
      <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:10px">
        <div style="padding:8px 10px;border:1px solid var(--line);border-radius:8px"><div style="font-size:11.5px;color:var(--ink3)">掃描 TW 筆數</div><b style="font-size:16px">${d.scanned_count}</b></div>
        <div style="padding:8px 10px;border:1px solid var(--line);border-radius:8px"><div style="font-size:11.5px;color:var(--ink3)">需更新筆數</div><b style="font-size:16px;color:var(--brand-deep)">${d.changed_count}</b></div>
        <div style="padding:8px 10px;border:1px solid var(--line);border-radius:8px"><div style="font-size:11.5px;color:var(--ink3)">原折合 RMB 總計</div><b style="font-size:15px">${Number(d.total_old_rmb).toLocaleString("en-US",{minimumFractionDigits:2})}</b></div>
        <div style="padding:8px 10px;border:1px solid var(--line);border-radius:8px"><div style="font-size:11.5px;color:var(--ink3)">新折合 RMB（差異）</div><b style="font-size:15px">${Number(d.total_new_rmb).toLocaleString("en-US",{minimumFractionDigits:2})}</b> <span style="font-size:12px">(${d.diff_rmb>0?"+":""}${Number(d.diff_rmb).toLocaleString("en-US",{minimumFractionDigits:2})})</span></div>
      </div>
      ${lockWarn}
      ${sumRows
        ? `<div class="tw" style="max-height:320px;overflow:auto"><table>
            <thead><tr><th>年月</th><th>營運商</th><th class="num">筆數</th><th class="num">匯率變化(例)</th><th class="num">匯差</th><th class="num">原 RMB</th><th class="num">新 RMB</th><th class="num">差異 RMB</th></tr></thead>
            <tbody>${sumRows}</tbody>
          </table></div>`
        : `<div style="padding:16px;text-align:center;color:var(--ink3);border:1px dashed var(--line);border-radius:8px">所有符合條件的雜支紀錄皆已與現行規則一致，無須更新。</div>`}`;
  };

  pvBtn.onclick=async()=>{
    const params=getParams();
    pvBtn.disabled=true;pvBtn.textContent="試算中…";apBtn.disabled=true;
    try{
      const res=await fetch(`${API_BASE}/api/rates/spreads/recalc-preview`,{
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(params)
      });
      const d=await res.json();
      if(!d.ok)throw Error(d.error||"試算失敗");
      lastPreviewParams=params;
      renderPreview(d);
      if(d.changed_count>0){
        apBtn.disabled=false;
        apBtn.textContent=`✓ 確認套用回溯修正（${d.changed_count} 筆）`;
      }else{
        apBtn.textContent="✓ 無須修正";
      }
    }catch(e){toast(e.message,true);}
    finally{pvBtn.disabled=false;pvBtn.textContent="🔍 預覽影響差異";}
  };

  apBtn.onclick=async()=>{
    if(!lastPreviewParams)return;
    const ok=await uiConfirm({
      title:"確認回溯修正歷史雜支匯率",
      msg:`確定要將預覽中的歷史台幣（TW）雜支紀錄更新為「真實結算匯率（實際結算匯率 + 匯差）」並重算折合 RMB 嗎？\n（更新紀錄會完整寫入操作稽核紀錄。）`,
      okText:"確認套用",
      danger:true,
      icon:"🔄"
    });
    if(!ok)return;
    apBtn.disabled=true;apBtn.textContent="更新中…";
    try{
      const res=await fetch(`${API_BASE}/api/rates/spreads/recalc-apply`,{
        method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({...lastPreviewParams, confirm:true})
      });
      const d=await res.json();
      if(!d.ok)throw Error(d.error||"套用失敗");
      toast(`✓ 已回溯更新 ${d.updated_count} 筆雜支匯率（折合 RMB 差異 ${d.diff_rmb>0?"+":""}${Number(d.diff_rmb).toLocaleString("en-US",{minimumFractionDigits:2})}）`);
      renderPreview(d);
      apBtn.textContent="✓ 已完成套用";
      try{BATCH=null;localStorage.removeItem(_CK+"expenses");}catch(_){}
    }catch(e){toast(e.message,true);apBtn.disabled=false;apBtn.textContent="✓ 確認套用回溯修正";}
  };
}

document.getElementById("spreadQ")?.addEventListener("input",renderSpreads);
document.getElementById("spreadAllHistBtn")?.addEventListener("click",()=>openSpreadHistDrawer(""));
document.getElementById("spreadAddBtn")?.addEventListener("click",()=>openSpreadForm("",""));
document.getElementById("spreadRecalcBtn")?.addEventListener("click",()=>openRecalcDrawer(""));
