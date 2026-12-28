/* ---------- 新增提領（提領明細 CRUD） ---------- */
const WD={items:[],yms:[],batches:[],ops:[],banks:[],maxNo:0,page:0,size:20,loaded:false};
const WD_BANKS_DEFAULT=[
  "臺灣銀行","元大商業銀行","玉山商業銀行","臺灣土地銀行","合作金庫商業銀行","中華郵政",
  "華南商業銀行","台新國際商業銀行","第一商業銀行","彰化商業銀行","中國信託商業銀行",
  "台中商業銀行","永豐商業銀行","台北富邦商業銀行","臺灣中小企業銀行","臺灣新光商業銀行",
  "兆豐國際商業銀行","國泰世華商業銀行","高雄銀行","王道商銀","聯邦商業銀行"
];

function fillWdFilters(){
  _fillSel("wdYm","全部年月",WD.yms);
  _fillSel("wdBatch","全部批次",WD.batches);
  _fillSel("wdOp","全部營運商",WD.ops);
}

function wdFiltered(){
  const q=(document.getElementById("wdQ")?.value||"").trim().toLowerCase();
  const ym=document.getElementById("wdYm")?.value||"";
  const b=document.getElementById("wdBatch")?.value||"";
  const op=document.getElementById("wdOp")?.value||"";
  return WD.items.filter(x=>{
    if(ym&&x.ym!==ym)return false;
    if(b&&x.batch!==b)return false;
    if(op&&x.op!==op)return false;
    if(q){
      const hay=[x.id,x.acct,x.holder,x.bank_acct,x.bank,x.op].join(" ").toLowerCase();
      if(!hay.includes(q))return false;
    }
    return true;
  });
}

function renderWdKpis(rs){
  const el=document.getElementById("wdKpis");
  if(!el)return;
  const rows=rs||[];
  const uniq=new Set(rows.map(x=>x.acct).filter(Boolean)).size;
  const sumAmt=rows.reduce((a,b)=>a+(Number(b.amt)||0),0);
  const sumFee=rows.reduce((a,b)=>a+(Number(b.fee)||0),0);
  const has=rows.length>0;
  el.innerHTML=
    kpiCard({ttl:"提領筆數",c:"#0E8A5F",s:"#E7F7EF",ic:KIC.doc,val:has?kpiNum(rows.length)+" 筆":"—",pc:"g",pill:"篩選後",
      side:has?`涵蓋 ${uniq} 家賣場（全表共 ${WD.items.length} 筆）`:"尚無符合條件的提領明細"})
   +kpiCard({ttl:"提款金額合計",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.wd,vc:"var(--brand-deep)",val:kpiVal(sumAmt,has),pc:"p",pill:"合計",
      side:"「提領明細.提款金額」加總"})
   +kpiCard({ttl:"手續費合計",c:"#F79009",s:"#FFF6E5",ic:KIC.tag,vc:"var(--orange-ink)",val:kpiVal(sumFee,has),pc:"w",pill:"合計",
      side:"跨行轉帳／匯費加總"})
   +kpiCard({ttl:"已提領總額",c:"#3B82F6",s:"#EAF2FE",ic:KIC.coin,vc:"var(--ink)",val:kpiVal(sumAmt+sumFee,has),pc:"b",pill:"含手續費",
      side:"提款金額 ＋ 手續費（與批次提領一致）"});
}

function renderWithdraw(){
  const rs=wdFiltered();
  renderWdKpis(rs);
  const tb=document.getElementById("tbWd");
  const em=document.getElementById("emWd");
  const total=rs.length, size=WD.size;
  const pages=Math.max(1,Math.ceil(total/size));
  if(WD.page>=pages)WD.page=pages-1;
  if(WD.page<0)WD.page=0;
  const start=WD.page*size, part=rs.slice(start,start+size);
  tb.innerHTML=part.map(x=>`<tr data-rid="${esc(x._rid)}">
      <td class="mono">${esc(x.id)||"—"}</td>
      <td class="mono">${esc(x.acct)}</td>
      <td class="mono">${esc(x.date)}</td>
      <td class="mono">${esc(x.ym)}</td>
      <td>${x.batch?`<span class="tag p">${esc(x.batch)}</span>`:B}</td>
      <td class="num">${money(x.amt)}</td>
      <td class="num">${x.fee?fmt0(x.fee):"—"}</td>
      <td>${esc(x.bank)||B}</td>
      <td>${esc(x.holder)||B}</td>
      <td class="mono">${esc(x.bank_acct)||B}</td>
      <td>${esc(x.op)||B}</td>
      <td style="white-space:nowrap">
        <button class="btn sm wd-edit" data-rid="${esc(x._rid)}">編輯</button>
        <button class="btn sm danger wd-del" data-rid="${esc(x._rid)}" style="margin-left:4px">刪除</button>
      </td>
    </tr>`).join("");
  if(em)em.style.display=part.length?"none":"block";
  const cnt=document.getElementById("wdCount");
  if(cnt)cnt.textContent=`共 ${WD.items.length} 筆`;
  const fnd=document.getElementById("wdFound");
  if(fnd)fnd.textContent=`符合 ${total} 筆`;
  const pg=document.getElementById("wdPage"), rg=document.getElementById("wdRange"),
        pv=document.getElementById("wdPrev"), nx=document.getElementById("wdNext");
  if(pg)pg.textContent=total?`第 ${WD.page+1} / ${pages} 頁`:"—";
  if(rg)rg.textContent=total?`顯示第 ${start+1}–${start+part.length} 筆，共 ${total} 筆`:"";
  if(pv)pv.disabled=!total||WD.page<=0;
  if(nx)nx.disabled=!total||WD.page>=pages-1;

  tb.querySelectorAll("tr[data-rid]").forEach(tr=>{
    tr.onclick=()=>{
      const it=WD.items.find(x=>x._rid===tr.dataset.rid);
      if(it)openWithdrawDrawer(it);
    };
  });
  tb.querySelectorAll(".wd-edit").forEach(btn=>btn.onclick=e=>{
    e.stopPropagation();
    const it=WD.items.find(x=>x._rid===btn.dataset.rid);
    if(it)openWithdrawDrawer(it);
  });
  tb.querySelectorAll(".wd-del").forEach(btn=>btn.onclick=e=>{
    e.stopPropagation();
    const it=WD.items.find(x=>x._rid===btn.dataset.rid);
    if(it)deleteWithdraw(it,false);
  });
}

async function loadWithdrawList(force){
  const apply=(d)=>{
    WD.items=d.items||[]; WD.yms=d.yms||[]; WD.batches=d.batches||[];
    WD.ops=d.ops||[]; WD.banks=d.banks||[]; WD.maxNo=Number(d.max_no||0);
    WD.loaded=true;
    fillWdFilters();
    renderWithdraw();
    _ovRefresh();
  };
  if(!force){
    const c=cacheLoad("withdraw-detail");
    if(c) apply(c);
  }
  try{
    const res=await fetch(API_BASE+"/api/withdraw-detail"+(force?"?force=1":""),{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    apply(d);
    cacheSave("withdraw-detail",d);
    return d;
  }catch(e){
    console.error("withdraw list failed",e);
    toast("讀取提領明細失敗："+e.message,true);
    return null;
  }
}

async function deleteWithdraw(item,fromDrawer){
  if(!item||!item._rid){toast("此筆缺少資料庫記錄 ID，請先重新整理",true);return;}
  const msg=`賣場帳號：${item.acct}\n提款日期：${item.date}\n提款金額：${money(item.amt)}\n\n此操作會同步從 PostgreSQL「提領明細」刪除！`;
  const ok=await uiConfirm({
    title:`刪除提領明細「${item.id||item._rid}」`,
    msg,
    okText:"確認刪除",
    danger:true,
    icon:"🗑"
  });
  if(!ok)return;
  try{
    const res=await api("/api/withdraw-detail/delete","POST",{record_id:item._rid});
    if(!res.ok)throw new Error(res.error||"刪除失敗");
    try{localStorage.removeItem(_CK+"withdraw-detail");}catch(_){}
    BATCH=null; OV_BATCH=null;
    if(fromDrawer)closeDrawer();
    toast("已刪除提領明細："+(item.id||item.acct));
    await loadWithdrawList(true);
  }catch(e){
    toast("刪除失敗："+e.message,true);
  }
}

function openWithdrawDrawer(item,prefill){
  const isEdit=!!(item&&item._rid);
  const pf=(!isEdit&&prefill)?prefill:null;
  const excludeRid=isEdit?(item._rid||""):"";
  const td=new Date();
  const todayISO=`${td.getFullYear()}-${String(td.getMonth()+1).padStart(2,"0")}-${String(td.getDate()).padStart(2,"0")}`;
  const defaultYm=todayISO.slice(0,4)+todayISO.slice(5,7);
  const dateVal=isEdit?String(item.date||"").slice(0,10).replace(/\//g,"-"):todayISO;
  const ymVal=isEdit?(item.ym||""):((pf&&pf.ym)||defaultYm);
  const batchVal=isEdit?(item.batch||"第一批"):((pf&&pf.batch)||"第一批");
  const batchOpts=[...new Set(["第一批","第二批","第三批","整月",...WD.batches,batchVal].filter(Boolean))];
  // 新增時由後端產生識別碼。編輯舊紀錄保留當時的銀行資訊。
  let bankInfo=isEdit?{bank:item.bank||"",holder:item.holder||"",bank_acct:item.bank_acct||""}
                     :{bank:"",holder:"",bank_acct:""};

  // 一級營運商選項：02 人.角色=營運商 ∪ 05 賣場營運商 ∪ 提領明細歷史營運商
  const shopOps=SHOP.flatMap(s=>String(s.op||"").split("、").map(x=>x.trim())).filter(Boolean);
  const opOpts=[...new Set([
    ...PERSON.filter(p=>p.role==="營運商").map(p=>p.name),
    ...shopOps,
    ...WD.ops,
    isEdit?(item.op||""):((pf&&pf.op)||"")
  ].filter(Boolean))].sort();

  const opShopCount={};
  SHOP.forEach(s=>{
    String(s.op||"").split("、").map(x=>x.trim()).filter(Boolean).forEach(op=>{
      opShopCount[op]=(opShopCount[op]||0)+1;
    });
  });

  const initAcct=isEdit?(item.acct||""):((pf&&pf.acct)||"");
  const initShop=initAcct?SHOP.find(s=>s.acct===initAcct):null;
  const initOp=isEdit
    ?((item.op||"").trim()||(initShop?String(initShop.op||"").split("、")[0].trim():""))
    :(((pf&&pf.op)||"").trim()||(initShop?String(initShop.op||"").split("、")[0].trim():""));
  const initAmt=isEdit?String(item.amt??""):(pf&&pf.amt!==""&&pf.amt!==undefined?String(pf.amt):"");

  const dangerHtml=isEdit?`
    <div class="dr-danger">
      <div style="font-size:12.5px;color:var(--ink3)">刪除後會從 PostgreSQL 永久移除此筆記錄</div>
      <button type="button" class="btn danger" id="wf_del">刪除這筆提領</button>
    </div>`:"";

  let availData=null, availLoading=false, availSeq=0;
  let ymTouched=isEdit||!!(pf&&pf.ym);
  let batchTouched=isEdit||!!(pf&&pf.batch);

  const curBatchInfo=()=>{
    const b=(document.getElementById("wf_batch")?.value||"").trim();
    const d=availData;
    const bi=(d&&d.batches&&d.batches[b])||{wlt:0,in:0,wd:0,avail:0,remain:0};
    return {
      b,
      inAmt:Number(bi.in||0),
      wdAmt:Number(bi.wd||0),
      batchAvail:Number(bi.avail||0),
      opening:Number((d&&d.opening)||0),
      openYm:(d&&d.open_ym)||"",
      rolledMonths:Number((d&&d.rolled_months)||0),
      totalIn:Number((d&&d.total_in)||0),
      totalWd:Number((d&&d.total_wd)||0),
      totalAvail:Number((d&&d.total_avail)||0),
    };
  };

  const validateAmt=()=>{
    const acct=(document.getElementById("wf_acct")?.value||"").trim();
    const ym=(document.getElementById("wf_ym")?.value||"").trim();
    const amtEl=document.getElementById("wf_amt");
    const feeEl=document.getElementById("wf_fee");
    const msgEl=document.getElementById("wf_amt_msg");
    const ackBox=document.getElementById("wf_over_ack");
    const ackChk=document.getElementById("wf_over_chk");
    const fillBtn=document.getElementById("wf_fill_avail");
    const saveBtn=document.getElementById("drSave");
    if(!amtEl||!msgEl||!ackBox||!ackChk)return {ok:true,forceOver:false};

    amtEl.classList.remove("invalid");
    if(!acct){
      msgEl.className="wd-amt-msg";
      msgEl.textContent="";
      ackBox.style.display="none";
      ackChk.checked=false;
      if(fillBtn)fillBtn.disabled=true;
      if(saveBtn)saveBtn.disabled=false;
      return {ok:true,forceOver:false};
    }
    if(availLoading||!availData||availData.acct!==acct){
      msgEl.className="wd-amt-msg";
      msgEl.textContent="正在查詢可提領金額…";
      if(fillBtn)fillBtn.disabled=true;
      return {ok:false,err:"正在查詢可提領金額，請稍候",forceOver:false};
    }

    const info=curBatchInfo();
    if(fillBtn)fillBtn.disabled=(info.batchAvail<=0.005&&info.totalAvail<=0.005);
    const amtRaw=amtEl.value.trim();
    const feeRaw=(feeEl?.value||"").trim();
    const fee=feeRaw===""?0:Number(feeRaw);

    if(!amtRaw){
      ackBox.style.display="none";
      ackChk.checked=false;
      if(saveBtn)saveBtn.disabled=false;
      if(info.inAmt<=0.005&&info.totalAvail<=0.005){
        msgEl.className="wd-amt-msg warn";
        msgEl.textContent=`此賣場在 ${ym}「${info.b}」尚無錢包入款（可提 0）；若為銀行實匯請輸入金額並勾選確認`;
      }else{
        msgEl.className="wd-amt-msg";
        msgEl.textContent=`本批可提上限 ${fmt0(info.batchAvail)} · 當月累計可提 ${fmt0(info.totalAvail)}`;
      }
      return {ok:true,forceOver:false};
    }

    const amt=Number(amtRaw);
    if(isNaN(amt)||amt<=0){
      amtEl.classList.add("invalid");
      msgEl.className="wd-amt-msg err";
      msgEl.textContent="提款金額須大於 0";
      ackBox.style.display="none";
      ackChk.checked=false;
      if(saveBtn)saveBtn.disabled=true;
      return {ok:false,err:"提款金額須大於 0",forceOver:false};
    }
    if(isNaN(fee)||fee<0){
      msgEl.className="wd-amt-msg err";
      msgEl.textContent="手續費不可為負數";
      ackBox.style.display="none";
      ackChk.checked=false;
      if(saveBtn)saveBtn.disabled=true;
      return {ok:false,err:"手續費不可為負數",forceOver:false};
    }

    const need=Math.round((amt+fee)*100)/100;
    const isRed=(info.inAmt<=0.005&&info.totalAvail<=0.005)||(need>info.totalAvail+0.005);
    if(isRed){
      amtEl.classList.add("invalid");
      msgEl.className="wd-amt-msg err";
      if(info.totalAvail<=0.005){
        msgEl.textContent=`此賣場在 ${ym} 尚無可用錢包餘額（當月可提 0），本次提款＋手續費合計 ${fmt0(need)}`;
      }else{
        const over=Math.round((need-info.totalAvail)*100)/100;
        msgEl.textContent=`超出當月累計可提領金額！上限 ${fmt0(info.totalAvail)}，本次合計 ${fmt0(need)}（超出 ${fmt0(over)}）`;
      }
      ackBox.style.display="block";
      const allowed=!!ackChk.checked;
      if(saveBtn)saveBtn.disabled=!allowed;
      return {ok:allowed,err:msgEl.textContent,forceOver:allowed};
    }

    ackBox.style.display="none";
    ackChk.checked=false;
    if(saveBtn)saveBtn.disabled=false;

    if(need>info.batchAvail+0.005){
      const overB=Math.round((need-info.batchAvail)*100)/100;
      msgEl.className="wd-amt-msg warn";
      msgEl.textContent=`⚠ 超出本批剩餘（${fmt0(info.batchAvail)}）共 ${fmt0(overB)}，但在當月累計可提（${fmt0(info.totalAvail)}）內（含期初餘額／取整／跨批領取）`;
      return {ok:true,forceOver:false};
    }

    const left=Math.max(0,Math.round((info.batchAvail-need)*100)/100);
    msgEl.className="wd-amt-msg ok";
    msgEl.textContent=`✓ 符合本批上限（提款＋手續費合計 ${fmt0(need)}，提領後本批剩餘 ${fmt0(left)}）`;
    return {ok:true,forceOver:false};
  };

  openDrawer(
    isEdit?("編輯提領 · "+(item.id||item.acct)):(pf?("新增提領 · "+pf.acct):"新增提領"),
    isEdit?"提領明細 · 修改後同步寫入 PostgreSQL":"提領明細 · 輸入銀行帳號即可自動帶出銀行、戶名、賣場與營運商",
    `<div class="sec" style="display:flex;align-items:center;justify-content:space-between;gap:8px">
       <span>銀行資訊（輸入銀行帳號自動帶出）</span>
       <button type="button" class="btn sm" id="wf_bank_sync" hidden>帶入賣場最新銀行資訊</button>
     </div>
     <div class="form">
       <label for="wf_bank_acct">銀行帳號</label>
       <div class="wd-acct-picker">
         <input id="wf_bank_acct" role="combobox" aria-autocomplete="list"
           aria-controls="wf_bank_list" aria-expanded="false" autocomplete="off" spellcheck="false"
           value="${esc(bankInfo.bank_acct)}" placeholder="輸入或選擇銀行帳號（自動帶出銀行、戶名、賣場與營運商）">
         <div id="wf_bank_list" class="wd-acct-list" role="listbox" aria-label="銀行帳號" hidden></div>
       </div>
       <div id="wf_bank_hint" class="wd-bank-hint" style="display:none"></div>
       <label for="wf_bank">銀行名稱</label>
       <input id="wf_bank" class="wd-auto" readonly value="${esc(bankInfo.bank)}" placeholder="輸入銀行帳號或選取賣場後自動帶入">
       <label for="wf_holder">銀行戶名</label>
       <input id="wf_holder" class="wd-auto" readonly value="${esc(bankInfo.holder)}" placeholder="輸入銀行帳號或選取賣場後自動帶入">
     </div>
     <div class="sec">提領基本資料</div>
     <div class="form">
       <label for="wf_id">提領識別碼</label>
       <input id="wf_id" class="wd-auto" readonly value="${esc(isEdit?(item.id||""):"")}" placeholder="儲存時自動產生">
       <label>營運商</label>
       <select id="wf_op">
         <option value="">全部營運商（共 ${SHOP.length} 家賣場）</option>
         ${opOpts.map(op=>{
           const cnt=opShopCount[op]||0;
           const lbl=cnt?`${op}（${cnt} 家）`:op;
           return `<option value="${esc(op)}" ${op===initOp?"selected":""}>${esc(lbl)}</option>`;
         }).join("")}
       </select>
       <label for="wf_acct_search">賣場帳號<span class="req">*</span></label>
       <div class="wd-acct-picker">
         <input id="wf_acct" type="hidden">
         <input id="wf_acct_search" role="combobox" aria-required="true" aria-autocomplete="list"
           aria-controls="wf_acct_list" aria-expanded="false" autocomplete="off" spellcheck="false">
         <div id="wf_acct_list" class="wd-acct-list" role="listbox" aria-label="賣場帳號" hidden></div>
       </div>
       <label>提款日期<span class="req">*</span></label>
       <input id="wf_date" type="date" value="${esc(dateVal)}">
       <label>結算年月KEY<span class="req">*</span></label>
       <input id="wf_ym" value="${esc(ymVal)}" placeholder="YYYYMM，例：202611" maxlength="6">
       <label>批次選擇<span class="req">*</span></label>
       <select id="wf_batch">
         ${batchOpts.map(b=>`<option value="${esc(b)}" ${b===batchVal?"selected":""}>${esc(b)}</option>`).join("")}
       </select>
       <div id="wf_avail_box" class="wd-avail-box">請先輸入銀行帳號或選擇賣場帳號，系統將自動顯示該批與當月可提領金額。</div>
       <label>提款金額<span class="req">*</span></label>
       <div style="display:flex;gap:6px;align-items:center">
         <input id="wf_amt" type="number" step="0.01" value="${esc(initAmt)}" placeholder="輸入實匯金額" style="flex:1">
         <button type="button" class="btn sm" id="wf_fill_avail" title="自動填入本批剩餘可提金額（已扣除手續費）" disabled>填入可提</button>
       </div>
       <div id="wf_amt_msg" class="wd-amt-msg"></div>
       <div id="wf_over_ack" class="wd-over-ack">
         <label><input type="checkbox" id="wf_over_chk">確認此筆為銀行實匯（含期初餘額／取整／預支／跨期調整），仍要寫入</label>
       </div>
       <label>手續費</label>
       <input id="wf_fee" type="number" step="0.01" value="${esc(isEdit?String(item.fee??0):"0")}" placeholder="預設 0（例：15）">
     </div>
     ${dangerHtml}`,
    async ()=>{
      const acct=document.getElementById("wf_acct").value.trim();
      const date=document.getElementById("wf_date").value.trim();
      const ym=document.getElementById("wf_ym").value.trim();
      const batch=document.getElementById("wf_batch").value.trim();
      const amtRaw=document.getElementById("wf_amt").value.trim();
      const feeRaw=document.getElementById("wf_fee").value.trim();
      if(!acct){toast("請先輸入銀行帳號或選擇賣場帳號",true);return false;}
      if(!date){toast("提款日期必填",true);return false;}
      if(!/^\d{6}$/.test(ym)){toast("結算年月KEY 須為 6 碼數字（例如 202611）",true);return false;}
      if(!batch){toast("批次選擇必填",true);return false;}
      if(!amtRaw||isNaN(Number(amtRaw))){toast("提款金額必填且須為數字",true);return false;}
      if(feeRaw!==""&&isNaN(Number(feeRaw))){toast("手續費須為數字",true);return false;}

      const chk=validateAmt();
      if(!chk.ok){toast(chk.err||"金額檢核未通過，請確認",true);return false;}

      const typedBankAcct=(document.getElementById("wf_bank_acct")?.value||"").trim();
      const payload={
        acct, date, ym, batch,
        amt:Number(amtRaw),
        fee:feeRaw===""?0:Number(feeRaw),
        bank:bankInfo.bank||"",
        holder:bankInfo.holder||"",
        bank_acct:typedBankAcct||bankInfo.bank_acct||"",
        op:document.getElementById("wf_op").value.trim()
      };
      try{
        const url=isEdit?"/api/withdraw-detail/update":"/api/withdraw-detail/create";
        const body=isEdit
          ?{record_id:item._rid,record:payload,force_over:chk.forceOver}
          :{record:payload,force_over:chk.forceOver};
        const res=await api(url,"POST",body);
        if(!res.ok)throw new Error(res.error||"儲存失敗");
        try{localStorage.removeItem(_CK+"withdraw-detail");}catch(_){}
        BATCH=null; OV_BATCH=null;
        toast(isEdit?("已更新提領明細 "+item.id):("已新增提領明細 "+(res.id||"")));
        await loadWithdrawList(true);
        if(document.querySelector(".view.on")?.id==="v-batch"){
          loadBatchWithdraw(true);
        }
        return true;
      }catch(e){
        toast((isEdit?"更新失敗：":"新增失敗：")+e.message,true);
        return false;
      }
    }
  );

  // 二級聯動下拉：一級營運商 -> 二級賣場帳號；選賣場後自動帶入銀行資訊並即時查詢可提領金額
  const opEl=document.getElementById("wf_op");
  const acctEl=document.getElementById("wf_acct");
  const ymEl=document.getElementById("wf_ym");
  const batchEl=document.getElementById("wf_batch");
  const amtEl=document.getElementById("wf_amt");
  const feeEl=document.getElementById("wf_fee");
  const boxEl=document.getElementById("wf_avail_box");
  const fillBtn=document.getElementById("wf_fill_avail");
  const ackChk=document.getElementById("wf_over_chk");

  const renderAvailBox=()=>{
    if(!boxEl)return;
    const acct=(acctEl?.value||"").trim();
    const ym=(ymEl?.value||"").trim();
    if(!acct){
      boxEl.innerHTML="請先輸入銀行帳號或選擇賣場帳號，系統將自動顯示該批與當月可提領金額。";
      validateAmt();
      return;
    }
    if(availLoading){
      boxEl.innerHTML=`正在查詢 <b>${esc(acct)}</b>（${esc(ym||"最新")}）的可提領金額…`;
      validateAmt();
      return;
    }
    if(!availData||!availData.ok){
      boxEl.innerHTML=`<span style="color:var(--red-ink)">無法查詢可提領金額，請稍後重試。</span>`;
      validateAmt();
      return;
    }
    const info=curBatchInfo();
    const bCls=info.batchAvail>0.005?"wd-av-hi":"wd-av-zero";
    const tCls=info.totalAvail>0.005?"wd-av-hi":"wd-av-zero";
    const bChips=(availData.batch_order||[]).map(b=>{
      const x=availData.batches[b]||{};
      const on=b===info.b?" on":"";
      return `<button type="button" class="wd-chip-btn${on}" data-pick-batch="${esc(b)}">${esc(b)} 可提 ${fmt0(x.avail||0)}</button>`;
    }).join("");
    const ymChips=(info.totalIn<=0.005&&(availData.avail_yms||[]).length)
      ?`<div class="wd-avail-chips"><span style="color:var(--ink3);line-height:26px">已有錢包資料年月：</span>`
        +availData.avail_yms.map(y=>`<button type="button" class="wd-chip-btn" data-pick-ym="${esc(y)}">${esc(y)}</button>`).join("")
        +`</div>`:"";
    const openLine=(Math.abs(info.opening)>0.005||info.openYm)
      ?`<div><b>上期結轉（期初餘額）</b>：<b style="color:${info.opening>=0?'var(--brand-deep)':'var(--red-ink)'}">${fmt0(info.opening)}</b>${info.openYm?` <span style="color:var(--ink3)">（基準 ${esc(info.openYm)}${info.rolledMonths?`，含前期 ${info.rolledMonths} 期滾動`:""}）</span>`:(info.rolledMonths?` <span style="color:var(--ink3)">（含前期 ${info.rolledMonths} 期滾動）</span>`:"")}</div>`
      :"";
    boxEl.innerHTML=
      openLine+
      `<div><b>本批（${esc(ym)} ${esc(info.b)}）</b>：錢包入款 <b>${fmt0(info.inAmt)}</b> · 已提領 <b>${fmt0(info.wdAmt)}</b> · 剩餘可提 <span class="${bCls}">${fmt0(info.batchAvail)}</span></div>`+
      `<div><b>當月累計（${esc(ym)}）</b>：${Math.abs(info.opening)>0.005?`期初 <b>${fmt0(info.opening)}</b> ＋ `:""}當月入款 <b>${fmt0(info.totalIn)}</b> · 已提領 <b>${fmt0(info.totalWd)}</b> · 當月剩餘可提 <span class="${tCls}">${fmt0(info.totalAvail)}</span></div>`+
      (bChips?`<div class="wd-avail-chips">${bChips}</div>`:"")+
      ymChips;
    boxEl.querySelectorAll("[data-pick-batch]").forEach(btn=>{
      btn.onclick=()=>{
        const b=btn.dataset.pickBatch;
        batchTouched=true;
        if(batchEl){
          if(![...batchEl.options].some(o=>o.value===b)){
            const opt=document.createElement("option");opt.value=b;opt.textContent=b;batchEl.appendChild(opt);
          }
          batchEl.value=b;
        }
        renderAvailBox();
      };
    });
    boxEl.querySelectorAll("[data-pick-ym]").forEach(btn=>{
      btn.onclick=()=>{
        ymTouched=true;
        batchTouched=false;
        if(ymEl)ymEl.value=btn.dataset.pickYm;
        refreshAvail(true);
      };
    });
    validateAmt();
  };

  const refreshAvail=async (allowAutoPick)=>{
    const seq=++availSeq;
    const acct=(acctEl?.value||"").trim();
    const ym=(ymEl?.value||"").trim();
    if(!acct){
      availData=null;availLoading=false;renderAvailBox();return;
    }
    availLoading=true;
    renderAvailBox();
    try{
      const qs=`acct=${encodeURIComponent(acct)}&ym=${encodeURIComponent(ym)}`+(excludeRid?`&exclude_rid=${encodeURIComponent(excludeRid)}`:"");
      const r=await fetch(API_BASE+"/api/withdraw-avail?"+qs,{cache:"no-store"});
      const d=await r.json();
      if(seq!==availSeq||!acctEl.isConnected)return;
      availLoading=false;
      if(!d.ok){availData=null;renderAvailBox();return;}
      // 智慧自動帶入有錢包資料的最新年月與第一個有餘額批次（避免預設年月空白誤輸）
      if(allowAutoPick&&!isEdit){
        if(!ymTouched&&Number(d.total_in||0)<=0.005&&(d.avail_yms||[]).length&&d.avail_yms[0]!==ym){
          if(ymEl)ymEl.value=d.avail_yms[0];
          return refreshAvail(true);
        }
        if(!batchTouched&&(d.batch_order||[]).length&&batchEl){
          const curB=batchEl.value;
          const curAv=Number(((d.batches||{})[curB]||{}).avail||0);
          if(curAv<=0.005){
            const pick=d.batch_order.find(b=>Number(((d.batches||{})[b]||{}).avail||0)>0.005)||d.batch_order[0];
            if(pick){
              if(![...batchEl.options].some(o=>o.value===pick)){
                const opt=document.createElement("option");opt.value=pick;opt.textContent=pick;batchEl.appendChild(opt);
              }
              batchEl.value=pick;
            }
          }
        }
      }
      availData=d;
      renderAvailBox();
    }catch(e){
      if(seq!==availSeq||!acctEl.isConnected)return;
      availLoading=false;availData=null;renderAvailBox();
    }
  };

  // 編輯搜尋文字時立即取消原選項。只有選定清單帳號才會查詢餘額或送出。
  const searchEl=document.getElementById("wf_acct_search");
  const listEl=document.getElementById("wf_acct_list");
  let accounts=[], matches=[], active=-1;
  const closeAccounts=()=>{
    listEl.hidden=true;
    searchEl.setAttribute("aria-expanded","false");
    searchEl.removeAttribute("aria-activedescendant");
    active=-1;
  };
  const highlight=(i)=>{
    listEl.children[active]?.classList.remove("active");
    active=i;
    const row=listEl.children[i];
    if(!row){searchEl.removeAttribute("aria-activedescendant");return;}
    row.classList.add("active");
    searchEl.setAttribute("aria-activedescendant",row.id);
    row.scrollIntoView({block:"nearest"});
  };
  const showAccounts=()=>{
    const query=acctEl.value?"":searchEl.value.trim().toLowerCase();
    matches=accounts.filter(a=>a.toLowerCase().includes(query));
    listEl.innerHTML=matches.length?matches.map((a,i)=>
      '<div role="option" id="wf_choice_'+i+'" data-index="'+i+'" aria-selected="'+(a===acctEl.value)+'">'+esc(a)+'</div>'
    ).join(""):'<div class="wd-acct-empty" role="status">查無符合的賣場帳號</div>';
    listEl.hidden=false;
    listEl.scrollTop=0;
    searchEl.setAttribute("aria-expanded","true");
    const exact=matches.findIndex(a=>a.toLowerCase()===(acctEl.value||query).toLowerCase());
    highlight(exact>=0?exact:(query&&matches.length?0:-1));
  };
  const selectAccount=acct=>{
    closeAccounts();
    searchEl.value=acct;
    if(acctEl.value===acct)return;
    acctEl.value=acct;
    ackChk.checked=false;
    bankAutoLinkedShop="";
    fillBankByAcct(acct);
    refreshAvail(true);
  };
  searchEl.onfocus=()=>{showAccounts();searchEl.select();};
  searchEl.onclick=()=>{if(listEl.hidden){showAccounts();searchEl.select();}};
  searchEl.oninput=()=>{
    if(acctEl.value){
      acctEl.value="";
      fillBankByAcct("");
      refreshAvail(false);
    }
    showAccounts();
  };
  searchEl.onkeydown=e=>{
    if(e.isComposing)return;
    if(e.key==="Escape"&&!listEl.hidden){
      e.preventDefault();e.stopPropagation();closeAccounts();searchEl.value=acctEl.value;
    }else if(e.key==="ArrowDown"||e.key==="ArrowUp"){
      e.preventDefault();
      if(listEl.hidden)showAccounts();
      if(!matches.length)return;
      const step=e.key==="ArrowDown"?1:-1;
      highlight(active<0?(step===1?0:matches.length-1):(active+step+matches.length)%matches.length);
    }else if(e.key==="Enter"&&!listEl.hidden){
      e.preventDefault();
      if(matches[active])selectAccount(matches[active]);
    }
  };
  listEl.onmousedown=e=>e.preventDefault();
  listEl.onclick=e=>{
    const row=e.target.closest("[data-index]");
    if(row)selectAccount(matches[Number(row.dataset.index)]);
  };
  searchEl.onblur=()=>{
    const typed=searchEl.value.trim().toLowerCase();
    const exact=accounts.filter(a=>a.toLowerCase()===typed);
    if(!acctEl.value&&exact.length===1)selectAccount(exact[0]);
    else{searchEl.value=acctEl.value;closeAccounts();}
  };


  const renderShopSelect=(selectedOp,selectedAcct)=>{
    if(!acctEl)return;
    let accts;
    if(selectedOp){
      accts=SHOP.filter(s=>String(s.op||"").split("、").map(x=>x.trim()).includes(selectedOp))
        .map(s=>s.acct).filter(Boolean);
    }else{
      accts=[...new Set([...SHOP.map(s=>s.acct),...WD.items.map(x=>x.acct)].filter(Boolean))];
    }
    accts=[...new Set(accts)].sort();
    if(selectedAcct&&!accts.includes(selectedAcct))accts.unshift(selectedAcct);
    accounts=accts;
    closeAccounts();
    acctEl.value=searchEl.value=selectedAcct||"";
    searchEl.placeholder="搜尋或選擇賣場帳號（共 "+accounts.length+" 家）";
  };

  const shopBankOf=(acct)=>{
    const s=acct?SHOP.find(x=>x.acct===acct):null;
    const fb=acct?BANK.find(b=>Array.isArray(b.shops)&&b.shops.includes(acct)):null;
    return {
      bank:(s?.bank||"").split("、")[0].trim()||(fb?.bank||"").trim(),
      holder:s?.bank_holder||fb?.holder||"",
      bank_acct:s?.bank_acct||fb?.acct||""
    };
  };

  // 建立「銀行帳號 → {銀行名稱, 銀行戶名, 銀行帳號, 關聯賣場[]}」對照表（忽略空白與連字號）
  const normBankKey=v=>String(v||"").replace(/[\s\-]/g,"").toLowerCase();
  const bankEntryMap=new Map();
  const addBankEntry=(acct,bank,holder,shops)=>{
    const a=String(acct||"").trim();
    const k=normBankKey(a);
    if(!k)return;
    let e=bankEntryMap.get(k);
    if(!e){
      e={key:k,bank_acct:a,bank:String(bank||"").trim(),holder:String(holder||"").trim(),shops:[]};
      bankEntryMap.set(k,e);
    }else{
      if(!e.bank&&bank)e.bank=String(bank).trim();
      if(!e.holder&&holder)e.holder=String(holder).trim();
    }
    for(const sh of (shops||[])){
      const sn=String(sh||"").trim();
      if(sn&&!e.shops.includes(sn))e.shops.push(sn);
    }
  };
  BANK.forEach(b=>addBankEntry(b.acct,b.bank,b.holder,Array.isArray(b.shops)?b.shops:[]));
  SHOP.forEach(s=>{
    if(s.bank_acct){
      addBankEntry(s.bank_acct,(s.bank||"").split("、")[0].trim(),s.bank_holder,[s.acct]);
    }
  });
  const bankEntries=[...bankEntryMap.values()].sort((a,b)=>a.bank_acct.localeCompare(b.bank_acct));

  const bankAcctEl=document.getElementById("wf_bank_acct");
  const bankListEl=document.getElementById("wf_bank_list");
  const bankHintEl=document.getElementById("wf_bank_hint");
  let bankMatches=[], bankActive=-1, bankAutoLinkedShop="";

  const setBankHint=(html,cls)=>{
    if(!bankHintEl)return;
    if(!html){
      bankHintEl.style.display="none";
      bankHintEl.className="wd-bank-hint";
      bankHintEl.innerHTML="";
      return;
    }
    bankHintEl.style.display="block";
    bankHintEl.className="wd-bank-hint"+(cls?" "+cls:"");
    bankHintEl.innerHTML=html;
  };

  const syncBankBtn=document.getElementById("wf_bank_sync");
  const updateBankSyncBtn=(acct)=>{
    if(!syncBankBtn)return;
    if(!isEdit||!acct){syncBankBtn.hidden=true;return;}
    const latest=shopBankOf(acct);
    const hasLatest=!!(latest.bank||latest.holder||latest.bank_acct);
    const diff=latest.bank!==bankInfo.bank||latest.holder!==bankInfo.holder||latest.bank_acct!==bankInfo.bank_acct;
    syncBankBtn.hidden=!(hasLatest&&diff);
  };
  const applyBankInputs=(acct,keepBankAcctInput=false)=>{
    for(const key of ["bank","holder"]){
      const field=document.getElementById("wf_"+key);
      if(!field)continue;
      field.value=bankInfo[key]||"";
      field.placeholder=acct?"未設定":"輸入銀行帳號或選取賣場後自動帶入";
    }
    if(bankAcctEl&&!keepBankAcctInput){
      bankAcctEl.value=bankInfo.bank_acct||"";
    }
    updateBankSyncBtn(acct);
  };

  const bindShopAndOp=(shopAcct,fromBankEntry)=>{
    const s=shopAcct?SHOP.find(x=>x.acct===shopAcct):null;
    const firstOp=s&&s.op?String(s.op).split("、")[0].trim():"";
    if(opEl){
      opEl.value=(firstOp&&[...opEl.options].some(o=>o.value===firstOp))?firstOp:"";
    }
    renderShopSelect(opEl?opEl.value:"",shopAcct);
    ackChk.checked=false;
    bankAutoLinkedShop=fromBankEntry?shopAcct:"";
    if(fromBankEntry){
      updateBankSyncBtn(shopAcct);
    }
    refreshAvail(true);
    return firstOp;
  };

  const applyMatchedBankEntry=(entry,{updateInput=true,autoSelectShop=true}={})=>{
    bankInfo={bank:entry.bank||"",holder:entry.holder||"",bank_acct:entry.bank_acct||""};
    applyBankInputs(acctEl?.value||"",!updateInput);
    if(!autoSelectShop)return;
    const linked=entry.shops.filter(Boolean);
    if(linked.length===1){
      const sh=linked[0];
      const opName=bindShopAndOp(sh,true);
      setBankHint(
        `✓ 已帶出賣場 <b>${esc(sh)}</b>${opName?`（營運商：<b>${esc(opName)}</b>）`:""}`,
        "ok"
      );
    }else if(linked.length>1){
      const ops=[...new Set(linked.map(sh=>{
        const s=SHOP.find(x=>x.acct===sh);
        return s&&s.op?String(s.op).split("、")[0].trim():"";
      }).filter(Boolean))];
      const sharedOp=(ops.length===1&&opEl&&[...opEl.options].some(o=>o.value===ops[0]))?ops[0]:"";
      const curAcct=(acctEl?.value||"").trim();
      const keepAcct=linked.includes(curAcct)?curAcct:"";
      if(opEl)opEl.value=sharedOp;
      renderShopSelect(sharedOp,keepAcct);
      bankAutoLinkedShop=keepAcct;
      if(!keepAcct)refreshAvail(false);
      else updateBankSyncBtn(keepAcct);
      const chips=linked.map(sh=>
        `<button type="button" class="wd-chip-btn${sh===keepAcct?" on":""}" data-pick-bank-shop="${esc(sh)}">${esc(sh)}</button>`
      ).join("");
      setBankHint(
        `此銀行帳號關聯 ${linked.length} 家賣場，請點選賣場帳號：<span class="wd-bank-picked-op"></span><div class="wd-avail-chips">${chips}</div>`,
        "warn"
      );
      bankHintEl?.querySelectorAll("[data-pick-bank-shop]").forEach(btn=>{
        btn.onclick=()=>{
          const sh=btn.dataset.pickBankShop;
          const opName=bindShopAndOp(sh,true);
          bankHintEl.querySelectorAll("[data-pick-bank-shop]").forEach(b=>b.classList.toggle("on",b.dataset.pickBankShop===sh));
          if(opName){
            const curNote=bankHintEl.querySelector(".wd-bank-picked-op");
            if(curNote)curNote.textContent=`（已選 ${sh} · 營運商：${opName}）`;
          }
        };
      });
    }else{
      if(!isEdit&&bankAutoLinkedShop&&acctEl.value===bankAutoLinkedShop){
        if(opEl)opEl.value="";
        renderShopSelect("","");
        bankAutoLinkedShop="";
        refreshAvail(false);
      }
      setBankHint("已帶出銀行名稱與戶名，但此銀行帳號尚未關聯賣場，請於下方選取賣場帳號。","warn");
    }
  };

  const closeBankList=()=>{
    if(!bankListEl||!bankAcctEl)return;
    bankListEl.hidden=true;
    bankAcctEl.setAttribute("aria-expanded","false");
    bankAcctEl.removeAttribute("aria-activedescendant");
    bankActive=-1;
  };
  const highlightBank=(i)=>{
    if(!bankListEl||!bankAcctEl)return;
    bankListEl.children[bankActive]?.classList.remove("active");
    bankActive=i;
    const row=bankListEl.children[i];
    if(!row){bankAcctEl.removeAttribute("aria-activedescendant");return;}
    row.classList.add("active");
    bankAcctEl.setAttribute("aria-activedescendant",row.id);
    row.scrollIntoView({block:"nearest"});
  };
  const showBankList=()=>{
    if(!bankListEl||!bankAcctEl)return;
    const raw=bankAcctEl.value.trim();
    const qNorm=normBankKey(raw);
    const qLow=raw.toLowerCase();
    const curKey=normBankKey(bankInfo.bank_acct);
    // 若輸入值等於目前精準命中的帳號且剛點開，列出全部方便切換；否則依輸入篩選
    const filterActive=raw&&!(curKey&&qNorm===curKey&&document.activeElement===bankAcctEl&&bankListEl.hidden);
    bankMatches=filterActive?bankEntries.filter(e=>{
      return e.key.includes(qNorm)
        ||e.bank.toLowerCase().includes(qLow)
        ||e.holder.toLowerCase().includes(qLow)
        ||e.shops.some(sh=>sh.toLowerCase().includes(qLow));
    }):bankEntries;
    bankListEl.innerHTML=bankMatches.length?bankMatches.map((e,i)=>{
      const meta=[e.bank,e.holder,e.shops.length?("賣場："+e.shops.join("、")):""].filter(Boolean).join(" · ");
      return `<div role="option" id="wf_bank_choice_${i}" data-bidx="${i}" aria-selected="${e.key===curKey}">`
        +`<div class="wd-bank-opt-main">${esc(e.bank_acct)}</div>`
        +(meta?`<div class="wd-bank-opt-sub">${esc(meta)}</div>`:"")
        +`</div>`;
    }).join(""):'<div class="wd-acct-empty" role="status">查無符合的銀行帳號</div>';
    bankListEl.hidden=false;
    bankListEl.scrollTop=0;
    bankAcctEl.setAttribute("aria-expanded","true");
    const exactIdx=bankMatches.findIndex(e=>e.key===qNorm);
    highlightBank(exactIdx>=0?exactIdx:(qNorm&&bankMatches.length?0:-1));
  };

  if(bankAcctEl&&bankListEl){
    bankAcctEl.onfocus=()=>{showBankList();bankAcctEl.select();};
    bankAcctEl.onclick=()=>{if(bankListEl.hidden){showBankList();bankAcctEl.select();}};
    bankAcctEl.oninput=()=>{
      const raw=bankAcctEl.value.trim();
      const key=normBankKey(raw);
      const exact=key?bankEntryMap.get(key):null;
      if(exact){
        applyMatchedBankEntry(exact,{updateInput:false,autoSelectShop:true});
        const others=bankEntries.some(e=>e.key!==exact.key&&e.key.includes(key));
        if(others)showBankList();
        else closeBankList();
        return;
      }
      // 未完整匹配時清空唯讀的銀行名稱與戶名，避免殘留舊帳號資料
      bankInfo={bank:"",holder:"",bank_acct:raw};
      applyBankInputs(acctEl?.value||"",true);
      if(!raw&&bankAutoLinkedShop&&acctEl.value===bankAutoLinkedShop){
        if(opEl)opEl.value="";
        renderShopSelect("","");
        bankAutoLinkedShop="";
        refreshAvail(false);
      }
      showBankList();
      if(raw&&!bankMatches.length){
        setBankHint(`查無符合「${esc(raw)}」的銀行帳號（「03 銀行帳戶」無此帳號）`,"warn");
      }else{
        setBankHint("");
      }
    };
    bankAcctEl.onkeydown=e=>{
      if(e.isComposing)return;
      if(e.key==="Escape"&&!bankListEl.hidden){
        e.preventDefault();e.stopPropagation();closeBankList();
      }else if(e.key==="ArrowDown"||e.key==="ArrowUp"){
        e.preventDefault();
        if(bankListEl.hidden)showBankList();
        if(!bankMatches.length)return;
        const step=e.key==="ArrowDown"?1:-1;
        highlightBank(bankActive<0?(step===1?0:bankMatches.length-1):(bankActive+step+bankMatches.length)%bankMatches.length);
      }else if(e.key==="Enter"&&!bankListEl.hidden){
        e.preventDefault();
        if(bankMatches[bankActive]){
          applyMatchedBankEntry(bankMatches[bankActive],{updateInput:true,autoSelectShop:true});
          closeBankList();
        }
      }
    };
    bankListEl.onmousedown=e=>e.preventDefault();
    bankListEl.onclick=e=>{
      const row=e.target.closest("[data-bidx]");
      if(row&&bankMatches[Number(row.dataset.bidx)]){
        applyMatchedBankEntry(bankMatches[Number(row.dataset.bidx)],{updateInput:true,autoSelectShop:true});
        closeBankList();
      }
    };
    bankAcctEl.onblur=()=>{
      const raw=bankAcctEl.value.trim();
      const key=normBankKey(raw);
      const exact=key?bankEntryMap.get(key):null;
      if(exact){
        const needShop=!acctEl.value||(exact.shops.length===1&&acctEl.value!==exact.shops[0]&&!bankInfo.bank);
        applyMatchedBankEntry(exact,{updateInput:true,autoSelectShop:needShop});
      }
      closeBankList();
    };
  }

  if(syncBankBtn){
    syncBankBtn.onclick=()=>{
      const acct=(acctEl?.value||"").trim();
      if(!acct)return;
      bankInfo=shopBankOf(acct);
      applyBankInputs(acct);
      setBankHint("");
      toast("已帶入賣場最新銀行資訊，請按儲存套用");
    };
  }
  const fillBankByAcct=(acct)=>{
    const s=acct?SHOP.find(x=>x.acct===acct):null;
    // 若使用者剛透過多賣場共用銀行帳號選中該賣場，保留該銀行帳號資訊
    const curKey=normBankKey(bankInfo.bank_acct);
    const curEntry=curKey?bankEntryMap.get(curKey):null;
    if(acct&&curEntry&&curEntry.shops.includes(acct)){
      bankInfo={bank:curEntry.bank||"",holder:curEntry.holder||"",bank_acct:curEntry.bank_acct||""};
    }else{
      bankInfo=isEdit&&acct===initAcct
        ?{bank:item.bank||"",holder:item.holder||"",bank_acct:item.bank_acct||""}
        :shopBankOf(acct);
      setBankHint("");
    }
    applyBankInputs(acct);
    if(opEl&&!opEl.value&&s&&s.op){
      const firstOp=String(s.op).split("、")[0].trim();
      if(firstOp&&[...opEl.options].some(o=>o.value===firstOp)){
        opEl.value=firstOp;
        renderShopSelect(firstOp,acct);
      }
    }
  };

  renderShopSelect(initOp,initAcct);
  if(pf&&initAcct)fillBankByAcct(initAcct);
  else if(isEdit)updateBankSyncBtn(initAcct);
  if(initAcct)refreshAvail(!isEdit&&!pf);
  else renderAvailBox();

  if(opEl){
    opEl.onchange=()=>{
      bankAutoLinkedShop="";
      renderShopSelect(opEl.value,"");
      fillBankByAcct("");
      refreshAvail(false);
    };
  }
  if(ymEl){
    ymEl.onchange=()=>{
      ymTouched=true;
      refreshAvail(false);
    };
  }
  if(batchEl){
    batchEl.onchange=()=>{
      batchTouched=true;
      renderAvailBox();
    };
  }
  if(amtEl)amtEl.oninput=validateAmt;
  if(feeEl)feeEl.oninput=validateAmt;
  if(ackChk)ackChk.onchange=validateAmt;
  if(fillBtn){
    fillBtn.onclick=()=>{
      const info=curBatchInfo();
      const target=info.batchAvail>0.005?info.batchAvail:info.totalAvail;
      const fee=Number((feeEl?.value||"").trim()||0);
      const val=Math.max(0,Math.round((target-fee)*100)/100);
      if(amtEl)amtEl.value=String(val);
      validateAmt();
    };
  }
  const delBtn=document.getElementById("wf_del");
  if(delBtn&&item) delBtn.onclick=()=>deleteWithdraw(item,true);
}

document.getElementById("wdAdd").onclick=()=>openWithdrawDrawer(null);
const _wdReload=document.getElementById("wdReload");
if(_wdReload)_wdReload.onclick=()=>withBtnLock("wdReload",()=>loadWithdrawList(true),"載入中…");
document.getElementById("wdQ").oninput=()=>{WD.page=0;renderWithdraw();};
["wdYm","wdBatch","wdOp"].forEach(id=>document.getElementById(id).onchange=()=>{WD.page=0;renderWithdraw();});
document.getElementById("wdReset").onclick=()=>{
  ["wdQ","wdYm","wdBatch","wdOp"].forEach(id=>document.getElementById(id).value="");
  WD.page=0;renderWithdraw();
};
document.getElementById("wdPrev").onclick=()=>{WD.page=Math.max(0,WD.page-1);renderWithdraw();};
document.getElementById("wdNext").onclick=()=>{WD.page++;renderWithdraw();};
document.getElementById("wdSize").onchange=e=>{WD.size=Number(e.target.value)||20;WD.page=0;renderWithdraw();};
