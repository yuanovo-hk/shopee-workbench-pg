/* 工作台更新（已整合進「系統設定 → 檢查更新」分頁），離線時仍可使用原版。 */
(()=>{
  const el=id=>document.getElementById(id), state=el("wbState"),
        install=el("wbInstall"), check=el("wbCheck");
  let running=false, checking=false, candidate="", candidateCommit="", current="", supervised=false;
  const get=async path=>{
    const res=await fetch(API_BASE+"/api/update/"+path,{cache:"no-store"});
    if(res.status===404)throw Error("請重新執行「啟動PostgreSQL與工作台.bat」以載入更新功能。");
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"暫時無法取得版本。");
    return d;
  };
  async function inspect(force=false){
    if(checking||running)return;
    checking=true;if(check)check.disabled=true;if(install)install.hidden=true;
    if(state)state.textContent="正在檢查版本…";
    try{
      const local=await get("version");
      if(typeof local.local_desktop==="boolean") SERVER_LOCAL_DESKTOP=IS_LOCAL_HOST&&Boolean(local.local_desktop);
      current=local.version;supervised=local.supervised;
      if(el("wbCurrent"))el("wbCurrent").textContent=current||"—";
      if(current)document.title="蝦皮帳務工作台 — PostgreSQL "+current;
      const d=await get("check"+(force?"?force=1":""));
      candidate=d.latest;candidateCommit=d.commit||"";
      if(el("wbLatest"))el("wbLatest").textContent=candidate||current||"—";
      if(el("wbHint"))el("wbHint").textContent=d.available?"發現新版本可更新":"目前已是最新";
      if(el("sideUpdBadge"))el("sideUpdBadge").style.display=d.available?"inline-block":"none";
      if(state)state.textContent=d.available?`目前 ${current}　→　新版 ${candidate}`:
        (d.latest===current?`目前已是最新版本 ${current}`:`本機 ${current}，已發布版本 ${candidate}`);
      if(el("wbNotes"))el("wbNotes").textContent=d.notes||"（尚無版本更新說明）";
      if(install)install.hidden=!d.available||!supervised;
      if(d.available&&!supervised&&state)state.textContent+="　（請於群暉 NAS 使用 Git 部署以啟用一鍵更新）";
    }catch(e){
      if(el("wbHint"))el("wbHint").textContent="離線或檢查失敗";
      if(el("sideUpdBadge"))el("sideUpdBadge").style.display="none";
      if(state)state.textContent=e.message;
    }finally{checking=false;if(check)check.disabled=false;}
  }
  window._wbCheckUpdate=inspect;
  if(check)check.onclick=()=>inspect(true);
  if(install)install.onclick=async()=>{
    if(running||checking||!candidate)return;
    if(upQ.busy||upFiles.length||trHistory.running||trHistory.applying||trUploads.applying||
       el("drawer").classList.contains("on")){
      if(state)state.textContent="請先完成上傳、表單編輯或稅單差異確認，避免重新啟動後遺失進度。";return;
    }
    running=true;install.disabled=true;if(check)check.disabled=true;
    if(state)state.textContent="正在從 GitHub 下載更新…";
    try{
      const res=await fetch(API_BASE+"/api/update/install",{method:"POST",headers:{"Content-Type":"application/json","X-Workbench-Update":"confirm"},body:JSON.stringify({tag:candidate})});
      const d=await res.json();
      if(!d.ok)throw Error(d.error||"更新未完成，請重新檢查。");
      if(state)state.textContent="更新完成，正在重新啟動工作台…";
      let old=0;
      for(let i=0;i<75;i++){
        await new Promise(r=>setTimeout(r,1000));
        try{
          const next=await get("version");
          if(next.restarting)continue;
          if((candidateCommit&&next.commit&&next.commit===candidateCommit)||next.version===candidate){location.reload();return;}
          if(next.version===current&&++old>=10)break;
        }catch(_){}
      }
      throw Error("尚未確認新版啟動，請重新整理網頁。");
    }catch(e){if(state)state.textContent=e.message;}
    finally{running=false;install.disabled=false;if(check)check.disabled=false;}
  };
  inspect();
})();

/* ==========================================================================
   功能 4 & 5：資金滯留警報 / 錢包提款一鍵轉提領 / 關帳鎖定・稽核・備份
   ========================================================================== */
let WC_DATA=null, WC_SEL=new Set();
let GOV_TAB="closing", AU_OFFSET=0, AU_LAST=null;
/* ---------- 4A. 錢包自動提款一鍵帶入「16 提領明細」 ---------- */
async function openWltConvertModal(presetAcct=""){
  const dlg=document.getElementById("wltConvertDlg");
  if(!dlg)return;
  WC_SEL.clear();
  if(presetAcct!==undefined){
    const qEl=document.getElementById("wcQ");
    if(qEl)qEl.value=presetAcct||"";
  }
  if(!dlg.open)dlg.showModal();
  await loadWltCandidates(true);
}

async function loadWltCandidates(force=false){
  const ym=document.getElementById("wcYm")?.value||"";
  const batch=document.getElementById("wcBatch")?.value||"";
  const status=document.getElementById("wcStatus")?.value||"";
  const q=document.getElementById("wcQ")?.value.trim()||"";
  const onlyU=document.getElementById("wcOnlyUnlinked")?.checked?1:0;
  const bar=document.getElementById("wcBar");
  if(bar)bar.textContent="正在查詢錢包提款明細…";
  try{
    const qs=new URLSearchParams({ym,batch,status,acct:q,only_unlinked:String(onlyU),force:force?"1":"0"});
    const res=await fetch(`${API_BASE}/api/wallet-withdraw-candidates?${qs.toString()}`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"查詢失敗");
    WC_DATA=d;
    // 填充下拉選項（保留已選值）
    const fillSel=(id,arr,allLbl)=>{
      const s=document.getElementById(id);if(!s)return;
      const cur=s.value;
      s.innerHTML=`<option value="">${allLbl}</option>`+(arr||[]).map(x=>`<option value="${esc(x)}">${esc(id==="wcYm"?ymLabel(x):x)}</option>`).join("");
      s.value=cur;
    };
    fillSel("wcYm",d.yms,"全部年月");
    fillSel("wcBatch",d.batches,"全部批次");
    fillSel("wcStatus",d.statuses,"全部錢包狀態");
    renderWltCandidates();
  }catch(e){
    if(bar)bar.innerHTML=`<span style="color:var(--err)">查詢失敗：${esc(e.message)}</span>`;
  }
}

function _updateWcSelState(){
  const items=(WC_DATA?.items)||[];
  const byRid=new Map(items.map(x=>[x._rid,x]));
  let cnt=0,amt=0;
  for(const rid of WC_SEL){
    const it=byRid.get(rid);
    if(it&&!it.linked){cnt++;amt+=Number(it.amt||0);}
  }
  const hint=document.getElementById("wcSelHint");
  const btn=document.getElementById("wcCommitBtn");
  if(hint)hint.innerHTML=`已勾選 <b>${cnt}</b> 筆 · 合計 <b>${fmt(amt)}</b>`;
  if(btn){
    btn.disabled=cnt===0;
    btn.textContent=`確認批次轉入提領明細（${cnt} 筆）`;
  }
}

function renderWltCandidates(){
  const tb=document.getElementById("tbWc"), em=document.getElementById("emWc"), bar=document.getElementById("wcBar");
  if(!tb||!WC_DATA)return;
  const s=WC_DATA.summary||{};
  if(bar){
    bar.innerHTML=`<span>全庫待核銷：<b>${s.unlinked_count||0} 筆</b>（${fmt(s.unlinked_amt||0)}）</span>`
      +`<span>已核銷：<b>${s.linked_count||0} 筆</b></span>`
      +`<span>目前篩選符合：<b>${s.filtered_count||0} 筆</b>（${fmt(s.filtered_amt||0)}）</span>`;
  }
  const items=WC_DATA.items||[];
  const show=items.slice(0,300);
  if(!show.length){
    tb.innerHTML="";
    if(em)em.style.display="block";
    _updateWcSelState();
    return;
  }
  if(em)em.style.display="none";
  tb.innerHTML=show.map(x=>{
    const chk=x.linked?"":`<input type="checkbox" class="wc-chk" data-rid="${esc(x._rid)}" ${WC_SEL.has(x._rid)?"checked":""}>`;
    const stTag=x.status==="已轉入錢包"?`<span class="tag g">${esc(x.status)}</span>`:`<span class="tag w">${esc(x.status||x.desc||"—")}</span>`;
    const lkTag=x.linked?`<span class="tag g">✓ 已核銷 ${esc(x.linked_wd_id)}</span>`:`<span class="tag n">未轉換</span>`;
    return `<tr style="${x.linked?"opacity:.58":""}">
      <td>${chk}</td>
      <td class="mono"><b>${esc(x.acct)}</b></td>
      <td>${esc(ymLabel(x.ym))}</td>
      <td>${esc(x.batch)}</td>
      <td>${esc(x.date||"—")}</td>
      <td class="num"><b>${fmt(x.amt)}</b></td>
      <td>${stTag}</td>
      <td style="font-size:12px;color:var(--ink2)">${esc(x.op||"—")}${x.bank?` · ${esc(x.bank)}`:""}</td>
      <td>${lkTag}</td>
    </tr>`;
  }).join("");
  if(items.length>show.length){
    tb.innerHTML+=`<tr><td colspan="9" style="text-align:center;color:var(--ink3);font-size:12px">尚有 ${items.length-show.length} 筆未展開，請用年月／批次／帳號縮小篩選範圍</td></tr>`;
  }
  _updateWcSelState();
}

document.getElementById("wltConvertBtn")?.addEventListener("click",()=>openWltConvertModal(""));
document.getElementById("wdFromWltBtn")?.addEventListener("click",()=>openWltConvertModal(""));
document.getElementById("wcClose")?.addEventListener("click",()=>document.getElementById("wltConvertDlg").close());
document.getElementById("wcCancelBtn")?.addEventListener("click",()=>document.getElementById("wltConvertDlg").close());
document.getElementById("wcReloadBtn")?.addEventListener("click",()=>loadWltCandidates(true));
["wcYm","wcBatch","wcStatus","wcOnlyUnlinked"].forEach(id=>{
  document.getElementById(id)?.addEventListener("change",()=>loadWltCandidates(false));
});
document.getElementById("wcQ")?.addEventListener("keydown",e=>{if(e.key==="Enter")loadWltCandidates(false);});
document.getElementById("tbWc")?.addEventListener("change",e=>{
  const cb=e.target.closest(".wc-chk");if(!cb)return;
  if(cb.checked)WC_SEL.add(cb.dataset.rid);else WC_SEL.delete(cb.dataset.rid);
  _updateWcSelState();
});
document.getElementById("wcCheckAll")?.addEventListener("change",e=>{
  const on=e.target.checked;
  document.querySelectorAll("#tbWc .wc-chk").forEach(cb=>{
    cb.checked=on;
    if(on)WC_SEL.add(cb.dataset.rid);else WC_SEL.delete(cb.dataset.rid);
  });
  _updateWcSelState();
});
document.getElementById("wcSelectAllBtn")?.addEventListener("click",()=>{
  (WC_DATA?.items||[]).forEach(x=>{if(!x.linked)WC_SEL.add(x._rid);});
  renderWltCandidates();
});
document.getElementById("wcClearSelBtn")?.addEventListener("click",()=>{
  WC_SEL.clear();
  const all=document.getElementById("wcCheckAll");if(all)all.checked=false;
  renderWltCandidates();
});
document.getElementById("wcCommitBtn")?.addEventListener("click",async()=>{
  const rids=[...WC_SEL];
  if(!rids.length)return;
  const btn=document.getElementById("wcCommitBtn");
  btn.disabled=true;btn.textContent="正在批次寫入提領明細…";
  try{
    const res=await fetch(`${API_BASE}/api/wallet-withdraw-convert`,{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({record_ids:rids})
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"轉入失敗");
    toast(`✓ 已成功轉入 ${d.created} 筆提領明細（合計 ${fmt(d.total_amt||0)}）${d.skipped?`，略過 ${d.skipped} 筆已存在`:""}`);
    WC_SEL.clear();
    await loadWltCandidates(true);
    try{loadWithdrawList(true);loadFundAlerts(true);}catch(_){}
  }catch(e){
    toast(e.message,true);
  }finally{
    _updateWcSelState();
  }
});

/* ---------- 5A & 5B. 系統治理：月度關帳鎖定・操作稽核紀錄・資料庫一鍵備份 ---------- */
function switchGovTab(tab){
  GOV_TAB=tab||"closing";
  document.querySelectorAll("#govTabs .gov-tab").forEach(b=>b.classList.toggle("on",b.dataset.gov===GOV_TAB));
  document.querySelectorAll("#v-gov .gov-pane").forEach(p=>p.classList.toggle("on",p.id==="govPane-"+GOV_TAB));
  loadGovActiveTab(false);
}
function loadGovActiveTab(force=false){
  if(GOV_TAB==="closing")loadClosingStatus();
  else if(GOV_TAB==="audit")loadAuditLogs(false);
  else if(GOV_TAB==="backup")loadBackupStatus(force);
  else if(GOV_TAB==="notify")loadPhoneNotifyConfig();
  else if(GOV_TAB==="update"&&window._wbCheckUpdate)window._wbCheckUpdate(force);
}
document.getElementById("govTabs")?.addEventListener("click",e=>{
  const b=e.target.closest(".gov-tab");if(b)switchGovTab(b.dataset.gov);
});
document.getElementById("govRefreshBtn")?.addEventListener("click",()=>loadGovActiveTab(true));
document.getElementById("sideBackupPill")?.addEventListener("click",()=>{
  go("gov");switchGovTab("backup");
});

/* -- Tab 1: 月度關帳鎖定 -- */
async function loadClosingStatus(){
  const tb=document.getElementById("tbClosing"), em=document.getElementById("emClosing"), kpis=document.getElementById("clKpis");
  try{
    const res=await fetch(`${API_BASE}/api/closing/status`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"載入關帳狀態失敗");
    const items=d.items||[];
    if(kpis){
      const lockedTxt=(d.locked_yms||[]).map(ymLabel).join("、");
      kpis.innerHTML=
        kpiCard({ttl:"已關帳鎖定月份",c:"#0E8A5F",s:"#E7F7EF",ic:KIC.chk,vc:d.locked_count?"var(--green-ink)":"var(--ink)",
          val:`${d.locked_count||0} 個月`,pc:d.locked_count?"g":"n",pill:d.locked_count?"已鎖定保護":"尚未鎖定",
          side:lockedTxt||"尚未鎖定任何月份"})
       +kpiCard({ttl:"帳庫總月份數",c:"#3B82F6",s:"#EAF2FE",ic:KIC.doc,vc:"var(--ink)",
          val:`${items.length} 個月`,pc:"b",pill:"單一連續帳庫",
          side:"所有年份皆存於同一資料庫"})
       +kpiCard({ttl:"受保護帳務表",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.tag,vc:"var(--brand-deep)",
          val:`${(d.protected_tables||[]).length} 張`,pc:"p",pill:"鎖帳自動攔截",
          side:"進帳／錢包／提領／收支／舊雜支／稅單／對帳單"});
    }
    if(!items.length){tb.innerHTML="";if(em)em.style.display="block";return;}
    if(em)em.style.display="none";
    tb.innerHTML=items.map(x=>{
      const st=x.locked?`<span class="tag g">🔒 已關帳鎖定</span>`:`<span class="tag n">🔓 開放異動</span>`;
      const info=x.locked?`${esc(x.locked_at)}${x.note?`<br><span style="color:var(--ink3);font-size:12px">${esc(x.note)}</span>`:""}`:"—";
      const act=x.locked
        ?`<button type="button" class="btn sm" onclick="unlockMonthAction('${esc(x.ym)}')">🔓 解鎖</button>`
        :`<button type="button" class="btn pri sm" onclick="lockMonthAction('${esc(x.ym)}')">🔒 關帳鎖定</button>`;
      return `<tr>
        <td class="mono"><b>${esc(x.label)}</b></td>
        <td>${st}</td>
        <td class="num">${x.income_n}</td>
        <td class="num">${x.wallet_n}</td>
        <td class="num">${x.withdraw_n}</td>
        <td class="num">${x.cashflow_n ?? 0}</td>
        <td class="num">${x.expense_n ?? 0}</td>
        <td class="num">${x.tax_n}</td>
        <td class="num">${x.settlement_n}</td>
        <td style="font-size:12.5px">${info}</td>
        <td>${act}</td>
      </tr>`;
    }).join("");
  }catch(e){
    toast(e.message,true);
  }
}

async function lockMonthAction(ym){
  const resIn=await uiConfirm({
    title:`關帳鎖定「${ymLabel(ym)}」`,
    msg:`鎖定後將禁止對 ${ymLabel(ym)} 的進帳、錢包、提領、收支、稅單與對帳單進行新增、修改或刪除。`,
    okText:"🔒 確認鎖定",
    icon:"🔒",
    inputLabel:"關帳備註（選填）",
    inputDefault:"核帳結清"
  });
  if(resIn===null)return;
  const note=resIn;
  try{
    const res=await fetch(`${API_BASE}/api/closing/lock`,{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({ym,note})
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"鎖定失敗");
    toast(`🔒 已關帳鎖定 ${ymLabel(d.ym)}`);
    loadClosingStatus();
  }catch(e){toast(e.message,true);}
}

async function unlockMonthAction(ym){
  const resIn=await uiConfirm({
    title:`解鎖已關帳月份「${ymLabel(ym)}」`,
    msg:`解鎖後將恢復該月份的資料編輯權限，此次解鎖行為會自動寫入操作稽核紀錄。`,
    okText:"🔓 確認解鎖",
    danger:true,
    icon:"🔓",
    inputLabel:"解鎖原因",
    inputDefault:"補帳調整"
  });
  if(resIn===null)return;
  const note=resIn;
  try{
    const res=await fetch(`${API_BASE}/api/closing/unlock`,{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({ym,note,confirm:true})
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"解鎖失敗");
    toast(`🔓 已解鎖月份 ${ymLabel(d.ym)}`);
    loadClosingStatus();
  }catch(e){toast(e.message,true);}
}

document.getElementById("clManualLockBtn")?.addEventListener("click",()=>{
  const raw=(document.getElementById("clManualYm")?.value||"").replace(/[^0-9]/g,"").slice(0,6);
  if(raw.length!==6){toast("請輸入 6 碼年月（例如 202611）",true);return;}
  lockMonthAction(raw);
});

/* -- Tab 2: 操作稽核紀錄 -- */
async function loadAuditLogs(resetOffset=false){
  if(resetOffset)AU_OFFSET=0;
  const table=document.getElementById("auTable")?.value||"";
  const action=document.getElementById("auAction")?.value||"";
  const ym=document.getElementById("auYm")?.value.trim()||"";
  const q=document.getElementById("auQ")?.value.trim()||"";
  const limit=50;
  try{
    const qs=new URLSearchParams({limit:String(limit),offset:String(AU_OFFSET),table,action,ym,q});
    const res=await fetch(`${API_BASE}/api/audit-logs?${qs.toString()}`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"載入稽核紀錄失敗");
    AU_LAST=d;
    const tSel=document.getElementById("auTable");
    if(tSel&&d.tables){
      const cur=tSel.value;
      tSel.innerHTML=`<option value="">全部資料表</option>`+d.tables.map(t=>`<option value="${esc(t)}">${esc(t)}</option>`).join("");
      tSel.value=cur;
    }
    const tb=document.getElementById("tbAudit"), em=document.getElementById("emAudit");
    const items=d.items||[];
    document.getElementById("auFound").textContent=`共 ${d.total||0} 筆`;
    document.getElementById("auPage").textContent=`第 ${Math.floor(AU_OFFSET/limit)+1} 頁`;
    document.getElementById("auPrev").disabled=AU_OFFSET<=0;
    document.getElementById("auNext").disabled=(AU_OFFSET+limit)>=(d.total||0);
    if(!items.length){tb.innerHTML="";if(em)em.style.display="block";return;}
    if(em)em.style.display="none";
    const actMap={
      CREATE:["g","新增"],UPDATE:["p","修改"],DELETE:["r","刪除"],
      LOCK_MONTH:["w","關帳鎖定"],UNLOCK_MONTH:["w","解鎖月份"],
      BACKUP:["g","建立備份"],DELETE_BACKUP:["r","刪除備份"]
    };
    tb.innerHTML=items.map((x,idx)=>{
      const [cls,lbl]=actMap[x.action]||["n",x.action];
      const hasDiff=x.before_data||x.after_data;
      return `<tr>
        <td class="mono" style="font-size:12px;white-space:nowrap">${esc(x.created_at)}</td>
        <td><span class="tag ${cls}">${esc(lbl)}</span></td>
        <td>${esc(x.table_name)}</td>
        <td class="mono">${esc(x.ym_key?ymLabel(x.ym_key):"—")}</td>
        <td>${esc(x.operator||"—")}</td>
        <td style="max-width:380px">${esc(x.summary)}</td>
        <td>${hasDiff?`<button type="button" class="btn sm" onclick="showAuditDetail(${idx})">查看前後值</button>`:"—"}</td>
      </tr>`;
    }).join("");
  }catch(e){toast(e.message,true);}
}

function showAuditDetail(idx){
  const item=(AU_LAST?.items||[])[idx];
  if(!item)return;
  const b=item.before_data||{}, a=item.after_data||{};
  const keys=[...new Set([...Object.keys(b),...Object.keys(a)])].sort();
  const fmtV=v=>v===undefined||v===null?"（無）":(typeof v==="object"?JSON.stringify(v,null,2):String(v));
  const rows=keys.map(k=>`<tr>
    <td><b>${esc(k)}</b></td>
    <td class="diff-old">${esc(fmtV(b[k]))}</td>
    <td class="diff-new">${esc(fmtV(a[k]))}</td>
  </tr>`).join("");
  openDrawer(`稽核詳情 #${item.id}`,`${item.created_at} · ${item.table_name} · ${item.action}`,`
    <div style="margin-bottom:10px;font-size:13px"><b>異動摘要：</b>${esc(item.summary)}</div>
    <div style="margin-bottom:8px;font-size:12px;color:var(--ink3)">紀錄 ID：<span class="mono">${esc(item.record_id||"—")}</span>　｜　操作者：${esc(item.operator||"—")}</div>
    <table class="diff-tbl">
      <thead><tr><th style="width:28%">欄位</th><th style="width:36%">修改前（Before）</th><th style="width:36%">修改後（After）</th></tr></thead>
      <tbody>${rows||`<tr><td colspan="3" style="text-align:center;color:var(--ink3)">無欄位細節</td></tr>`}</tbody>
    </table>
  `,null);
  document.getElementById("drawer").classList.add("wide");
}

document.getElementById("auSearchBtn")?.addEventListener("click",()=>loadAuditLogs(true));
["auTable","auAction"].forEach(id=>document.getElementById(id)?.addEventListener("change",()=>loadAuditLogs(true)));
document.getElementById("auResetBtn")?.addEventListener("click",()=>{
  ["auTable","auAction","auYm","auQ"].forEach(id=>{const e=document.getElementById(id);if(e)e.value="";});
  loadAuditLogs(true);
});
document.getElementById("auPrev")?.addEventListener("click",()=>{AU_OFFSET=Math.max(0,AU_OFFSET-50);loadAuditLogs(false);});
document.getElementById("auNext")?.addEventListener("click",()=>{AU_OFFSET+=50;loadAuditLogs(false);});

/* -- Tab 3: 資料庫一鍵備份 & 側邊欄備份狀態燈號 -- */
async function loadBackupStatus(force=false){
  try{
    const res=await fetch(`${API_BASE}/api/backup/status${force?"?force=1":""}`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"讀取備份狀態失敗");
    // 更新側邊欄狀態膠囊
    const pill=document.getElementById("sideBackupPill");
    const ptxt=document.getElementById("sideBackupTxt");
    if(pill&&ptxt){
      pill.classList.remove("ok","warn","danger","never");
      pill.classList.add(d.level||"never");
      ptxt.textContent=`備份：${d.label||"未知"}`;
    }
    // 更新備份頁 KPI 與清單
    const kpis=document.getElementById("bkpKpis");
    if(kpis){
      const isOk=d.level==="ok", isWarn=d.level==="warn";
      const lvColor=isOk?"var(--green-ink)":(isWarn?"var(--orange-ink)":"var(--red-ink)");
      const lvC=isOk?"#0E8A5F":(isWarn?"#F79009":"#DC3B2E");
      const lvS=isOk?"#E7F7EF":(isWarn?"#FFF6E5":"#FDECEA");
      const lvPc=isOk?"g":(isWarn?"w":"r");
      kpis.innerHTML=
        kpiCard({ttl:"備份健康狀態",c:lvC,s:lvS,ic:KIC.chk,vc:lvColor,
          val:`<span style="font-size:18px">${esc(d.label)}</span>`,pc:lvPc,pill:isOk?"正常":"需注意",
          side:d.days_since!=null?`距上次約 ${d.hours_since} 小時`:"建議立即建立第一份備份"})
       +kpiCard({ttl:"最新備份時間",c:"#3B82F6",s:"#EAF2FE",ic:KIC.doc,vc:"var(--ink)",
          val:`<span style="font-size:16px">${esc(d.last_backup_at||"—")}</span>`,pc:"b",pill:"SQL.GZ",
          side:esc(d.last_backup_file||"尚無備份檔")})
       +kpiCard({ttl:"資料庫備份檔案",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.coin,vc:"var(--brand-deep)",
          val:`${d.backup_count||0} 份`,pc:"p",pill:"backups/",
          side:`累計佔用 ${esc(d.total_size_text||"0 B")}`})
       +kpiCard({ttl:"PDF／Excel 原件庫",c:"#0891B2",s:"#E6F6FA",ic:KIC.tag,vc:"var(--cyan)",
          val:`${(d.attachments_count||0).toLocaleString()} 份`,pc:"b",pill:"storage/",
          side:`共 ${esc(d.attachments_size_text||"0 B")}（獨立於資料庫外）`});
    }
    const dirTxt=document.getElementById("bkpDirTxt");
    if(dirTxt&&d.backup_dir)dirTxt.textContent=`存放路徑：${d.backup_dir}`;
    const tb=document.getElementById("tbBackups"), em=document.getElementById("emBackups");
    const files=d.files||[];
    if(tb){
      if(!files.length){tb.innerHTML="";if(em)em.style.display="block";}
      else{
        if(em)em.style.display="none";
        tb.innerHTML=files.map(f=>`<tr>
          <td class="mono"><b>${esc(f.name)}</b></td>
          <td class="mono" style="font-size:12.5px">${esc(f.created_at)}</td>
          <td class="num">${esc(f.size_text)}</td>
          <td style="display:flex;gap:6px">
            <a class="btn sm" href="${API_BASE}/api/backup/download?file=${encodeURIComponent(f.name)}" download="${esc(f.name)}">⬇ 下載</a>
            <button type="button" class="btn sm" style="color:#DC2626" onclick="deleteBackupFileAction('${esc(f.name)}')">刪除</button>
          </td>
        </tr>`).join("");
      }
    }
  }catch(e){
    const ptxt=document.getElementById("sideBackupTxt");
    if(ptxt)ptxt.textContent="備份狀態讀取失敗";
  }
}

document.getElementById("bkpRunBtn")?.addEventListener("click",async()=>{
  const btn=document.getElementById("bkpRunBtn");
  btn.disabled=true;btn.textContent="⏳ 正在備份資料庫…";
  try{
    const res=await fetch(`${API_BASE}/api/backup/run`,{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({operator:"管理者"})
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"備份失敗");
    toast(`✓ 備份完成：${d.file}（${d.size_text}，耗時 ${d.elapsed_sec}s）`);
    await loadBackupStatus(true);
  }catch(e){
    toast(e.message,true);
  }finally{
    btn.disabled=false;btn.textContent="💾 立即備份資料庫";
  }
});

async function deleteBackupFileAction(fn){
  const ok=await uiConfirm({
    title:"刪除備份檔案",
    msg:`確定要刪除備份檔「${fn}」嗎？\n此操作無法復原。`,
    okText:"確認刪除",
    danger:true,
    icon:"🗑"
  });
  if(!ok)return;
  try{
    const res=await fetch(`${API_BASE}/api/backup/delete`,{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({file:fn})
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"刪除失敗");
    toast(`已刪除備份檔 ${fn}`);
    loadBackupStatus(true);
  }catch(e){toast(e.message,true);}
}

/* -- Tab 4: 門號到期提醒（Lark／飛書群組機器人） -- */
function _renderNotifyLogs(logs){
  const tb=document.getElementById("tbNotifyLogs");
  const em=document.getElementById("emNotifyLogs");
  if(!tb)return;
  const rows=logs||[];
  if(!rows.length){
    tb.innerHTML="";
    if(em)em.style.display="block";
    return;
  }
  if(em)em.style.display="none";
  const modeMap={schedule:"每日排程",manual:"手動推播",test:"測試連線"};
  const stMap={
    sent:{t:"已發送",c:"g"},
    skipped:{t:"無需通知",c:"n"},
    failed:{t:"失敗",c:"r"},
  };
  tb.innerHTML=rows.map(x=>{
    const st=stMap[x.status]||{t:x.status||"—",c:"n"};
    const detail=x.error_msg?`<span style="color:var(--red-ink)">${esc(x.error_msg)}</span>`:esc(x.summary||"—");
    return `<tr>
      <td class="mono" style="font-size:12.5px">${esc(x.created_at||"—")}</td>
      <td><span class="tag b">${esc(modeMap[x.trigger_mode]||x.trigger_mode||"—")}</span></td>
      <td><span class="tag ${st.c}">${esc(st.t)}</span></td>
      <td class="num">${x.overdue_cnt||0}</td>
      <td class="num">${x.soon_cnt||0}</td>
      <td style="font-size:12.5px">${detail}</td>
    </tr>`;
  }).join("");
}

function _applyNotifyState(d){
  const cfg=d.config||{};
  const scan=d.scan||{};
  const logs=d.logs||[];
  window._phoneAlertDays={
    advance:Number(cfg.advance_days||7),
    urgent:Number(cfg.urgent_days??3),
  };
  if(typeof window.updatePhoneAlertChrome==="function")window.updatePhoneAlertChrome();

  const setVal=(id,v)=>{const el=document.getElementById(id);if(el)el.value=v;};
  const setChk=(id,b)=>{const el=document.getElementById(id);if(el)el.checked=!!b;};
  setChk("nfyEnabled",cfg.enabled);
  setVal("nfyAdvanceDays",cfg.advance_days??7);
  setVal("nfyUrgentDays",cfg.urgent_days??3);
  setVal("nfySendTime",cfg.send_time||"09:00");
  setChk("nfyBoundOnly",cfg.bound_only);
  setChk("nfyAtAll",cfg.at_all);
  setChk("nfyIncludeNoDate",cfg.include_nodate);
  setVal("nfyWebhook","");
  setVal("nfySecret","");
  setChk("nfyClearWebhook",false);
  setChk("nfyClearSecret",false);

  const whBadge=document.getElementById("nfyWebhookBadge");
  const whHelp=document.getElementById("nfyWebhookHelp");
  const whClr=document.getElementById("nfyClearWhWrap");
  if(whBadge){
    whBadge.className="tag "+(d.has_webhook?"g":"n");
    whBadge.textContent=d.has_webhook?(d.secret_from_env?"環境變數已設定":"已設定"):"未設定";
  }
  if(whHelp){
    whHelp.textContent=d.has_webhook
      ?`目前已儲存：${d.webhook_masked}（留空代表維持現有網址，輸入新網址即可覆蓋）`
      :"同時支援 Lark 國際版（open.larksuite.com）與飛書（open.feishu.cn）。";
  }
  if(whClr)whClr.style.display=(d.has_webhook&&!d.secret_from_env)?"inline-flex":"none";

  const secBadge=document.getElementById("nfySecretBadge");
  const secClr=document.getElementById("nfyClearSecWrap");
  if(secBadge){
    secBadge.className="tag "+(d.has_secret?"g":"n");
    secBadge.textContent=d.has_secret?"已啟用簽名":"未設定";
  }
  if(secClr)secClr.style.display=(d.has_secret&&!d.secret_from_env)?"inline-flex":"none";

  const kpis=document.getElementById("nfyKpis");
  if(kpis){
    const last=logs[0]||null;
    const lastTxt=last?`${last.created_at}`:"尚未推播過";
    const lastSub=last?(last.error_msg||last.summary||"—"):"可先按「發送測試訊息」驗證連線";
    const lastPc=last?(last.status==="sent"?"g":(last.status==="failed"?"r":"n")):"n";
    const lastPill=last?(last.status==="sent"?"最近成功":(last.status==="failed"?"最近失敗":"無需通知")):"待設定";
    kpis.innerHTML=
      kpiCard({ttl:"Lark 每日排程狀態",c:cfg.enabled?"#0E8A5F":"#64748B",s:cfg.enabled?"#E7F7EF":"#F1F5F9",
        ic:KIC.chk,vc:cfg.enabled?"var(--green-ink)":"var(--ink2)",
        val:cfg.enabled?`每日 ${cfg.send_time||"09:00"}`:"尚未啟用",pc:cfg.enabled?"g":"n",
        pill:d.has_webhook?"Webhook 已設定":"尚未設定 Webhook",
        side:`提前 ${cfg.advance_days??7} 天提醒 · 急件門檻 ${cfg.urgent_days??3} 天`})
     +kpiCard({ttl:"目前需儲值門號",c:(scan.overdue_count||0)?"#DC3B2E":"#F79009",
        s:(scan.overdue_count||0)?"#FDECEB":"#FFF6E5",ic:KIC.act,
        vc:(scan.overdue_count||0)?"var(--red-ink)":((scan.due_count||0)?"var(--orange-ink)":"var(--green-ink)"),
        val:`${scan.due_count||0} 支`,pc:(scan.overdue_count||0)?"r":((scan.due_count||0)?"w":"g"),
        pill:`逾期 ${scan.overdue_count||0} · 即將到期 ${scan.soon_count||0}`,
        side:`使用中 ${scan.active_total||0} 支 · 已綁賣場急需 ${scan.bound_need_count||0} 支`})
     +kpiCard({ttl:"最近推播紀錄",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.doc,vc:"var(--ink)",
        val:lastTxt,pc:lastPc,pill:lastPill,side:lastSub});
  }
  _renderNotifyLogs(logs);
}

async function loadPhoneNotifyConfig(silent=false){
  try{
    const res=await fetch(`${API_BASE}/api/notify/phone-due/config`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"讀取門號通知設定失敗");
    _applyNotifyState(d);
  }catch(e){
    if(!silent)toast(e.message,true);
  }
}

document.getElementById("nfySaveBtn")?.addEventListener("click",async()=>{
  const btn=document.getElementById("nfySaveBtn");
  btn.disabled=true;
  try{
    const body={
      enabled:!!document.getElementById("nfyEnabled")?.checked,
      advance_days:Number(document.getElementById("nfyAdvanceDays")?.value||7),
      urgent_days:Number(document.getElementById("nfyUrgentDays")?.value??3),
      send_time:(document.getElementById("nfySendTime")?.value||"09:00").trim(),
      bound_only:!!document.getElementById("nfyBoundOnly")?.checked,
      at_all:!!document.getElementById("nfyAtAll")?.checked,
      include_nodate:!!document.getElementById("nfyIncludeNoDate")?.checked,
      webhook_url:(document.getElementById("nfyWebhook")?.value||"").trim(),
      secret:(document.getElementById("nfySecret")?.value||"").trim(),
      clear_webhook:!!document.getElementById("nfyClearWebhook")?.checked,
      clear_secret:!!document.getElementById("nfyClearSecret")?.checked,
    };
    const res=await fetch(`${API_BASE}/api/notify/phone-due/config`,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
    });
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"儲存失敗");
    _applyNotifyState(d);
    if(typeof renderPhone==="function")renderPhone();
    if(typeof _ovRefresh==="function")_ovRefresh();
    toast("✓ 已儲存門號提醒設定");
  }catch(e){
    toast(e.message,true);
  }finally{
    btn.disabled=false;
  }
});

document.getElementById("nfyTestBtn")?.addEventListener("click",async()=>{
  const btn=document.getElementById("nfyTestBtn");
  btn.disabled=true;
  try{
    const body={
      webhook_url:(document.getElementById("nfyWebhook")?.value||"").trim(),
      secret:(document.getElementById("nfySecret")?.value||"").trim(),
    };
    const res=await fetch(`${API_BASE}/api/notify/phone-due/test`,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
    });
    const d=await res.json();
    if(d.logs)_renderNotifyLogs(d.logs);
    if(!d.ok)throw Error(d.error||"測試發送失敗");
    toast("✓ "+(d.message||"已發送測試訊息到 Lark 群組"));
  }catch(e){
    toast(e.message,true);
  }finally{
    btn.disabled=false;
  }
});

document.getElementById("nfySendNowBtn")?.addEventListener("click",async()=>{
  const btn=document.getElementById("nfySendNowBtn");
  btn.disabled=true;
  try{
    const res=await fetch(`${API_BASE}/api/notify/phone-due/send-now`,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({})
    });
    const d=await res.json();
    if(d.logs)_renderNotifyLogs(d.logs);
    if(!d.ok)throw Error(d.error||"推播失敗");
    toast("✓ "+(d.message||"已推播門號到期清單到 Lark 群組"));
    loadPhoneNotifyConfig(true);
  }catch(e){
    toast(e.message,true);
  }finally{
    btn.disabled=false;
  }
});

// 啟動時靜默同步門號提醒門檻（提前天數／急件天數），確保紅點與緊急橫幅與設定同步
loadPhoneNotifyConfig(true);
