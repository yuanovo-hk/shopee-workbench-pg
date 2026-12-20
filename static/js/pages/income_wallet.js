/* ---------- 進帳報表（Summary 列表 + 點擊看摘要） ---------- */
const INC={items:[],months:[],cur:null,ts:"",totalShops:0};

function _incRule(){
  document.getElementById("incRule").innerHTML=renderRuleCard(
    "勾稽檢核規則（5 條）",
    ["營業額總計 ＝ 購買總金額 ＋ 優惠碼＆回饋金",
     "總花費 ＝ 賣家運費總支付 ＋ 成交＆金流手續費",
     "全部入帳金額 ＝ Σ Income.錢包入帳金額",
     "服務費拆項合計 ＝ Income.其他服務費",
     "Adjustment 明細合計 ＝ 累計帳款調整"],
    "大計取 Summary 的存值／公式值，明細由 Income、Service Fee Details、Adjustment 即時加總。點任一列可查看驗算過程。");
}

async function loadIncomeList(force){
  const apply=(d)=>{
    INC.items=d.items||[];INC.months=d.months||[];INC.ts=d.ts;INC.totalShops=d.total_shops||0;
    _incRule(); fillIncPickers(); renderIncList(); _ovRefresh();
  };
  if(!force){                       // 先渲染本機快取，開頁立即可見
    const c=cacheLoad("income-list");
    if(c) apply(c);
  }
  try{
    const res=await fetch(API_BASE+"/api/income-list"+(force?"?force=1":""),{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    apply(d);
    cacheSave("income-list",d);
    return d;
  }catch(e){console.error("income list failed",e);return null;}
}

let _incYearInit=false;
function fillIncPickers(){
  const years=[...new Set(INC.months.map(m=>m.slice(0,4)))].sort().reverse();
  const y=document.getElementById("incYear");
  const prev=_incYearInit?y.value:(years[0]||"");
  if(years.length)_incYearInit=true;
  y.innerHTML='<option value="">全部年度</option>'+
    years.map(v=>`<option value="${v}">${v} 年</option>`).join("");
  y.value=(prev===""||years.includes(prev))?prev:(years[0]||"");
  fillIncMonths();
}

function fillIncMonths(){
  const y=document.getElementById("incYear").value;
  const mo=document.getElementById("incMonth");
  const cur=mo.value||"";
  if(!y){
    mo.innerHTML='<option value="">全部月份</option>';
    mo.value="";
    return;
  }
  const ms=INC.months.filter(m=>m.startsWith(y)).map(m=>m.slice(4)).sort();
  mo.innerHTML='<option value="">全年</option>'+
    ms.map(v=>`<option value="${v}">${v} 月</option>`).join("");
  mo.value=ms.includes(cur)?cur:(ms.length?ms[ms.length-1]:"");
}

function incFiltered(){
  const y=document.getElementById("incYear").value;
  const m=document.getElementById("incMonth").value;
  const tp=document.getElementById("incType")?.value||"";
  const q=document.getElementById("incQ").value.trim().toLowerCase();
  return INC.items.filter(x=>{
    if(y&&!x.ym.startsWith(y))return false;
    if(m&&x.ym.slice(4)!==m)return false;
    if(tp&&x.type!==tp)return false;
    if(q&&!(x.acct+" "+x.bank+" "+x.holder).toLowerCase().includes(q))return false;
    return true;
  });
}

/* 進帳報表 KPI：依目前篩選結果，將個人戶（營業額總計）與公司戶（全部入帳金額）分開統計 */
function renderIncKpis(rs){
  const el=document.getElementById("incKpis");
  if(!el)return;
  const sumOf=(arr,k)=>arr.reduce((a,b)=>a+(Number(b[k])||0),0);
  const pers=rs.filter(r=>r.type==="個人");
  const comp=rs.filter(r=>r.type==="公司");
  const base=INC.totalShops||0;
  const uniq=new Set(rs.map(r=>r.acct).filter(Boolean)).size;
  const cov=base?`已收 ${uniq} / ${base} 家（${Math.round(uniq/base*100)}%）`:`共 ${uniq} 家`;
  const bad=rs.filter(r=>r.ck_ok===false).length;
  el.innerHTML=
    kpiCard({ttl:"進帳報表",c:"#3B82F6",s:"#EAF2FE",ic:KIC.doc,val:rs.length?kpiNum(rs.length)+" 份":"—",pc:"b",pill:"篩選後",
      side:rs.length?`個人 ${pers.length} 份 · 公司 ${comp.length} 份<br>${cov}${bad?` · 未過 ${bad}`:""}`:"尚無資料（可能尚未載入或篩選為空）"})
   +kpiCard({ttl:"個人戶｜營業額總計",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.turn,vc:"var(--brand-deep)",val:kpiVal(sumOf(pers,"rev"),pers.length),pc:"p",pill:`個人戶 ${pers.length} 份`,
      side:"個人戶依「營業額總計」計入"})
   +kpiCard({ttl:"公司戶｜全部入帳金額",c:"#0891B2",s:"#E6F7FA",ic:KIC.coin,vc:"var(--cyan)",val:kpiVal(sumOf(comp,"net"),comp.length),pc:"b",pill:`公司戶 ${comp.length} 份`,
      side:"公司戶依「全部入帳金額」計入"})
   +kpiCard({ttl:"總花費",c:"#DC3B2E",s:"#FDECEA",ic:KIC.act,vc:"var(--red-ink)",val:kpiVal(sumOf(rs,"cost"),rs.length),pc:"r",pill:"合計",
      side:rs.length?`個人 ${fmt(sumOf(pers,"cost"))}<br>公司 ${fmt(sumOf(comp,"cost"))}`:"負數為支出"});
}
function renderIncList(){
  const rs=incFiltered();
  const tb=document.getElementById("tbIncList");
  const {part}=pgSlice("inc",rs,{unit:"份"});
  tb.innerHTML=part.map(r=>{
    const isPers=r.type==="個人", isComp=r.type==="公司";
    const typeTag=isPers?'<span class="tag p">個人</span>':(isComp?'<span class="tag b">公司</span>':(esc(r.type)||"—"));
    const revTxt=r.rev?(isPers?`<b style="color:var(--brand-deep)">${fmt0(r.rev)}</b>`:fmt0(r.rev)):"—";
    const netTxt=r.net?(isComp?`<b style="color:var(--cyan)">${fmt0(r.net)}</b>`:(isPers?fmt0(r.net):`<b>${fmt0(r.net)}</b>`)):"—";
    return `<tr data-rid="${esc(r.rid)}" class="${r.rid===INC.cur?"on":""}">
      <td class="mono">${esc(r.acct)}</td>
      <td class="mono">${esc(r.start)}</td><td class="mono">${esc(r.end)}</td>
      <td>${typeTag}</td>
      <td style="font-size:12px">${esc(r.bank)||"—"}</td>
      <td style="font-size:12px">${esc(r.holder)||"—"}</td>
      <td class="num">${revTxt}</td>
      <td class="num">${r.cost?fmt0(r.cost):"—"}</td>
      <td class="num">${netTxt}</td>
      <td class="num">${r.adj?fmt0(r.adj):"—"}</td>
      <td>${r._att_url
        ? `<button class="att-btn" data-open="${esc(r._att_url)}"
                     title="用本機 Excel 開啟 ${esc(r._att)}" onclick="event.stopPropagation();openInExcel(this)">
               <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor"
                    stroke-width="1.4"><path d="M3.5 1.5h6L13 5v9.5h-9.5z"/><path d="M9.5 1.5V5H13"/></svg>
               <span>開啟</span></button>`
        : `<span class="na-s">未附</span>`}</td>
      <td>${ckCell(r)}</td>
      <td><span class="tag b">查看</span></td>
    </tr>`;
  }).join("");
  document.getElementById("emIncList").style.display=rs.length?"none":"block";
  document.getElementById("incCount").textContent=`${rs.length} 份報表`;
  renderIncKpis(rs);

  const q=document.getElementById("incQ").value.trim();
  const ym=(document.getElementById("incYear").value||"")+(document.getElementById("incMonth").value||"");
  const uniq=new Set(rs.map(r=>r.acct).filter(Boolean)).size;
  const cov=document.getElementById("incCov");
  if(q){cov.textContent=`搜尋「${q}」：${rs.length} 份（${uniq} 家）`;}
  else if(ym.length===6){
    const base=INC.totalShops||0;
    cov.textContent=`已收 ${uniq}${base?" / "+base:" 家"}${base?`（${Math.round(uniq/base*100)}%）`:""}`;
  }else{cov.textContent="全年模式：請選月份縮小範圍";}
  tb.querySelectorAll("tr").forEach(el=>{
    el.onclick=()=>selectIncome(el.dataset.rid);
    // 滑鼠停留 180ms 才預抓抽屜資料，避免快速掃過多列引發請求風暴
    el.onmouseenter=()=>_schedulePrefetch(prefetchIncome,el.dataset.rid);
    el.onmouseleave=_cancelPrefetch;
  });
}

/* 金額顯示：0 顯示 0（仿原件），非 0 加千分位 */
const _prefetching={};
let _prefetchTimer=null;
function _schedulePrefetch(fn,rid){
  clearTimeout(_prefetchTimer);
  _prefetchTimer=setTimeout(()=>fn(rid),180);
}
function _cancelPrefetch(){
  clearTimeout(_prefetchTimer);
  _prefetchTimer=null;
}
function prefetchIncome(rid){
  if(!rid)return;
  const ck="income-report:"+rid;
  if(_prefetching[ck]||cacheLoad(ck))return;
  _prefetching[ck]=1;
  fetch(API_BASE+"/api/income-report?rid="+encodeURIComponent(rid))
    .then(r=>r.json())
    .then(d=>{ if(d&&d.ok) cacheSave(ck,d); })
    .catch(()=>{})
    .finally(()=>{ delete _prefetching[ck]; });
}
function prefetchWallet(rid){
  if(!rid)return;
  const ck="wallet-detail:"+rid;
  if(_prefetching[ck]||cacheLoad(ck))return;
  _prefetching[ck]=1;
  fetch(API_BASE+"/api/wallet-detail?rid="+encodeURIComponent(rid))
    .then(r=>r.json())
    .then(d=>{ if(d&&d.ok) cacheSave(ck,d); })
    .catch(()=>{})
    .finally(()=>{ delete _prefetching[ck]; });
}

/* 點列 → 抽屜顯示 Excel 層級摘要 */
function _renderIncomeReport(r){
  document.getElementById("drTitle").textContent="收入摘要";
  document.getElementById("drSub").textContent=`${r.acct}　${r.ym}　${r.orders} 筆訂單`;
  document.getElementById("drNote").textContent="金額來源：大計取 Summary、明細由 Income／Service Fee／Adjustment 加總";
  const diffOrders=r.fee_diff_orders||[];
  const diffHtml=diffOrders.length?`
    <div style="margin:10px 0 12px;padding:12px 14px;border:1px solid #F5C2C0;background:#FFF7F6;border-radius:10px">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px">
        <b style="color:var(--up);font-size:13px">差異訂單定位（共 ${diffOrders.length} 筆）</b>
        <span style="font-size:11.5px;color:var(--ink3)">比對 Income「其他服務費」與 Service Fee 副表拆項加總</span>
      </div>
      <div style="overflow-x:auto">
        <table class="tight" style="width:100%;font-size:12px;background:#fff;border-radius:6px">
          <thead><tr>
            <th>訂單編號</th>
            <th class="num">Income 其他服務費</th>
            <th>Service Fee 拆項明細</th>
            <th class="num">副表合計</th>
            <th class="num">差額</th>
          </tr></thead>
          <tbody>${diffOrders.map(o=>`<tr>
            <td class="mono"><b>${esc(o.order_no)}</b></td>
            <td class="num">${fmt0(o.income_fee)}</td>
            <td style="font-size:11.5px;color:var(--ink2)">${(o.breakdown||[]).map(b=>`${esc(b.name)} ${fmt0(b.amt)}`).join("<br>")||"—"}</td>
            <td class="num">${fmt0(o.detail_fee)}</td>
            <td class="num"><b style="color:var(--up)">${o.diff>0?"+":""}${fmt0(o.diff)}</b></td>
          </tr>`).join("")}</tbody>
        </table>
      </div>
    </div>`:"";
  const ack=r.ack||{};
  let ackHtml="";
  if(ack.ok){
    ackHtml=`
      <div style="margin:0 0 12px;padding:10px 14px;border:1px solid #B7E4C7;background:#F1FBF4;border-radius:10px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
        <div style="font-size:12.5px;color:#1B6E3A">
          <b>✓ 已核可為蝦皮原檔差異並放行</b>
          ${ack.at?`<span style="color:var(--ink3);margin-left:6px">${esc(ack.at)}</span>`:""}
          ${ack.note?`<div style="margin-top:3px;color:var(--ink2)">備註：${esc(ack.note)}</div>`:""}
        </div>
        <button class="btn" style="font-size:12px;padding:4px 10px" onclick="ackIncomeReport('${esc(r.rid)}',false)">撤銷核可</button>
      </div>`;
  }else if(r.can_ack){
    ackHtml=`
      <div style="margin:0 0 12px;padding:10px 14px;border:1px solid var(--line);background:var(--bg2,#F8FAFC);border-radius:10px">
        <div style="font-size:12px;color:var(--ink2);margin-bottom:6px">
          本報表核心入帳金額已全數勾稽吻合，僅「服務費拆項」副表與實扣金額存在蝦皮原檔差異。確認無誤後可核可放行（原檔數字不會被改動）：
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <input id="incAckNote" value="確認為蝦皮預購服務費副表原檔差異，實收金額無誤" style="flex:1;min-width:220px;padding:6px 10px;border:1px solid var(--line);border-radius:6px;font-size:12.5px" placeholder="核可備註（選填）">
          <button class="btn pri" style="font-size:12.5px" onclick="ackIncomeReport('${esc(r.rid)}',true)">確認為蝦皮原檔差異並放行</button>
        </div>
      </div>`;
  }
  const sysHtml=`
      <div class="inc-meta">
        <span>期間 <b>${esc(r.start)} ~ ${esc(r.end)}</b></span>
        <span>銀行 <b>${esc(r.bank)||"—"}</b></span>
        <span>戶名 <b>${esc(r.holder)||"—"}</b></span>
        <span>全部入帳金額 <b>${fmt(r.apply||0)}</b></span>
      </div>
      <table class="inc-tb" style="width:100%">
        <thead><tr><th>科目</th><th>來源</th><th class="num">金額 (NT$)</th></tr></thead>
        <tbody>${r.lines.map(L=>{
          const pad=(L.lv>=4)?44:((L.lv===3)?22:0);
          const cls=L.kind==="標題"?"sec":L.kind==="大計"?"tot":L.kind==="小計"?"sum":L.kind==="拆項"?"sub4":"leaf";
          const bad=(L.diff!==null&&L.diff!==undefined&&Math.abs(L.diff)>=0.01);
          const amt=(L.amt===null||L.amt===undefined)?"":fmt0(L.amt);
          return `<tr class="${cls}${bad?" diff":""}"><td><span class="inc-name" style="padding-left:${pad}px">${esc(L.name)}</span></td>
            <td class="src">${esc(L.src||"")}</td><td class="num">${amt}</td></tr>`;
        }).join("")}</tbody></table>`;

  document.getElementById("drBody").innerHTML=`
      ${renderChecks(r.checks)}
      ${diffHtml}
      ${ackHtml}
      <div class="xlsx-mode-bar">
        <div class="xlsx-seg">
          <button type="button" class="on" id="drModeXlsx">📄 原件 Excel 樣式</button>
          <button type="button" id="drModeSys">🔍 系統對帳檢視</button>
        </div>
        <span class="xlsx-fn" id="drXlsxFn">正在載入原件…</span>
      </div>
      <div id="drPaneXlsx"><div class="empty">正在渲染蝦皮原始 Excel 報表…</div></div>
      <div id="drPaneSys" style="display:none">${sysHtml}</div>`;
  _mountXlsxDrawer("Summary", r.rid);
}

async function ackIncomeReport(rid, ack){
  if(!rid) return;
  const noteEl=document.getElementById("incAckNote");
  const note=ack?(noteEl?noteEl.value.trim():""):"";
  try{
    const res=await fetch(API_BASE+"/api/income-report/ack",{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({record_id:rid, ack:!!ack, note}),
      cache:"no-store"
    });
    const d=await res.json();
    if(!d.ok) throw new Error(d.error||"核可操作失敗");
    try{
      localStorage.removeItem(_CK+"income-report:"+rid);
      localStorage.removeItem(_CK+"income-list");
    }catch(_){}
    toast(ack?"已核可為蝦皮原檔差異並放行":"已撤銷原檔差異核可");
    await Promise.all([loadIncomeList(true), selectIncome(rid)]);
  }catch(e){
    toast("操作失敗："+e.message,true);
  }
}

async function selectIncome(rid){
  INC.cur=rid;
  document.querySelectorAll("#tbIncList tr").forEach(el=>
    el.classList.toggle("on",el.dataset.rid===rid));
  // 先渲染本機快取：同一份報表再看一次不必等 2 秒
  const ck="income-report:"+rid;
  const c=cacheLoad(ck);
  if(c&&c.report){ openDrawer("收入摘要","","",null); _renderIncomeReport(c.report); }
  else openDrawer("收入摘要","載入中…",'<div class="empty">讀取中…</div>');
  document.getElementById("drawer").classList.add("wide");
  const seq=_drSeq;
  try{
    const res=await fetch(API_BASE+"/api/income-report?rid="+encodeURIComponent(rid),{cache:"no-store"});
    const d=await res.json();
    if(seq!==_drSeq||!document.getElementById("drawer").classList.contains("on"))return;
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    _renderIncomeReport(d.report);
    cacheSave(ck,d);
  }catch(e){
    if(seq!==_drSeq||!document.getElementById("drawer").classList.contains("on"))return;
    document.getElementById("drSub").textContent="讀取失敗";
    document.getElementById("drBody").innerHTML=`<div class="empty">${esc(e.message)}</div>`;
  }
}

document.getElementById("incYear").onchange=()=>{fillIncMonths();renderIncList();};
document.getElementById("incType").onchange=()=>{renderIncList();};
document.getElementById("incMonth").onchange=()=>renderIncList();
document.getElementById("incQ").oninput=()=>renderIncList();
pgBind("inc",renderIncList);

/* ---------- 錢包報表（Transaction Report 列表 + 交易明細） ---------- */
const WLT={items:[],months:[],cur:null,totalShops:0};

function _wltRule(){
  document.getElementById("wltRule").innerHTML=renderRuleCard(
    "勾稽檢核規則（2 條）",
    ["明細加總 ＝ 進帳總計 ＋ 支出總計（Transaction Detail 金額合計）",
     "支出筆數 ＝ Transaction Detail 列數"],
    "點任一列可在抽屜查看實際驗算過程。");
}

async function loadWalletList(force){
  const apply=(d)=>{
    WLT.items=d.items||[];WLT.months=d.months||[];WLT.totalShops=d.total_shops||0;
    _wltRule(); fillWltPickers(); renderWltList(); _ovRefresh();
  };
  if(!force){                       // 先渲染本機快取，開頁立即可見
    const c=cacheLoad("wallet-list");
    if(c) apply(c);
  }
  try{
    const res=await fetch(API_BASE+"/api/wallet-list"+(force?"?force=1":""),{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    apply(d);
    cacheSave("wallet-list",d);
    return d;
  }catch(e){console.error("wallet list failed",e);return null;}
}

let _wltYearInit=false;
function fillWltPickers(){
  const years=[...new Set(WLT.months.map(m=>m.slice(0,4)))].sort().reverse();
  const y=document.getElementById("wltYear");
  const prev=_wltYearInit?y.value:(years[0]||"");
  if(years.length)_wltYearInit=true;
  y.innerHTML='<option value="">全部年度</option>'+
    years.map(v=>`<option value="${v}">${v} 年</option>`).join("");
  y.value=(prev===""||years.includes(prev))?prev:(years[0]||"");
  fillWltMonths();
}

function fillWltMonths(){
  const y=document.getElementById("wltYear").value;
  const mo=document.getElementById("wltMonth");
  const cur=mo.value||"";
  if(!y){
    mo.innerHTML='<option value="">全部月份</option>';
    mo.value="";
    return;
  }
  const ms=WLT.months.filter(m=>m.startsWith(y)).map(m=>m.slice(4)).sort();
  mo.innerHTML='<option value="">全年</option>'+ms.map(v=>`<option value="${v}">${v} 月</option>`).join("");
  mo.value=ms.includes(cur)?cur:(ms.length?ms[ms.length-1]:"");
}

function wltFiltered(){
  const y=document.getElementById("wltYear").value;
  const m=document.getElementById("wltMonth").value;
  const q=document.getElementById("wltQ").value.trim().toLowerCase();
  return WLT.items.filter(x=>{
    if(y&&!x.ym.startsWith(y))return false;
    if(m&&x.ym.slice(4)!==m)return false;
    if(q&&!x.acct.toLowerCase().includes(q))return false;
    return true;
  });
}

/* 錢包報表 KPI：依目前篩選結果加總 */
function renderWltKpis(rs){
  const el=document.getElementById("wltKpis");
  if(!el)return;
  const sum=k=>rs.reduce((a,b)=>a+(Number(b[k])||0),0);
  const base=WLT.totalShops||0;
  const uniq=new Set(rs.map(r=>r.acct).filter(Boolean)).size;
  const cov=base?`已收 ${uniq} / ${base} 家（${Math.round(uniq/base*100)}%）`:`共 ${uniq} 家`;
  const bad=rs.filter(r=>r.ck_ok===false).length;
  el.innerHTML=
    kpiCard({ttl:"錢包報表",c:"#3B82F6",s:"#EAF2FE",ic:KIC.doc,val:rs.length?kpiNum(rs.length)+" 份":"—",pc:"b",pill:"篩選後",
      side:rs.length?cov:"尚無資料（可能尚未載入或篩選為空）"})
   +kpiCard({ttl:"進帳總計",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.turn,vc:"var(--brand-deep)",val:kpiVal(sum("inc"),rs.length),pc:"p",pill:"合計",
      side:"各報表進帳加總"})
   +kpiCard({ttl:"支出總計",c:"#DC3B2E",s:"#FDECEA",ic:KIC.act,vc:"var(--red-ink)",val:kpiVal(sum("exp"),rs.length),pc:"r",pill:"合計",
      side:"負數為支出"})
   +kpiCard({ttl:"支出筆數",c:"#F79009",s:"#FFF6E5",ic:KIC.tag,vc:"var(--orange-ink)",val:kpiVal(sum("n_exp"),rs.length," 筆"),pc:"w",pill:"合計",
      side:rs.length?`勾稽未過 ${bad} 份`:"尚無資料（可能尚未載入或篩選為空）"});
}
function renderWltList(){
  const rs=wltFiltered();
  const tb=document.getElementById("tbWltList");
  const {part}=pgSlice("wlt",rs,{unit:"份"});
  tb.innerHTML=part.map(r=>`<tr data-rid="${esc(r.rid)}" class="${r.rid===WLT.cur?"on":""}">
      <td class="mono">${esc(r.acct)}</td>
      <td class="mono">${esc(r.start)}</td><td class="mono">${esc(r.end)}</td>
      <td>${esc(r.batch)||"—"}</td><td>${esc(r.cur)||"—"}</td>
      <td class="num">${r.inc?fmt0(r.inc):"—"}</td>
      <td class="num"><b>${r.exp?fmt0(r.exp):"—"}</b></td>
      <td class="num">${r.n_exp||"—"}</td>
      <td>${r._att_url
        ? `<button class="att-btn" data-open="${esc(r._att_url)}"
                   title="用本機 Excel 開啟 ${esc(r._att)}" onclick="event.stopPropagation();openInExcel(this)">
             <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor"
                  stroke-width="1.4"><path d="M3.5 1.5h6L13 5v9.5h-9.5z"/><path d="M9.5 1.5V5H13"/></svg>
             <span>開啟</span></button>`
        : `<span class="na-s">未附</span>`}</td>
      <td>${ckCell(r)}</td>
      <td><span class="tag b">查看</span></td>
    </tr>`).join("");
  document.getElementById("emWltList").style.display=rs.length?"none":"block";
  document.getElementById("wltCount").textContent=`${rs.length} 份報表`;
  renderWltKpis(rs);

  const q=document.getElementById("wltQ").value.trim();
  const ym=(document.getElementById("wltYear").value||"")+(document.getElementById("wltMonth").value||"");
  const uniq=new Set(rs.map(r=>r.acct).filter(Boolean)).size;
  const cov=document.getElementById("wltCov");
  if(q){cov.textContent=`搜尋「${q}」：${rs.length} 份（${uniq} 家）`;}
  else if(ym.length===6){
    const base=WLT.totalShops||0;
    cov.textContent=`已收 ${uniq}${base?" / "+base:" 家"}${base?`（${Math.round(uniq/base*100)}%）`:""}`;
  }else{cov.textContent="全年模式：請選月份縮小範圍";}
  tb.querySelectorAll("tr").forEach(el=>{
    el.onclick=()=>selectWallet(el.dataset.rid);
    el.onmouseenter=()=>_schedulePrefetch(prefetchWallet,el.dataset.rid);
    el.onmouseleave=_cancelPrefetch;
  });
}

function _renderWalletDetail(r){
  document.getElementById("drTitle").textContent="交易明細";
  document.getElementById("drSub").textContent=`${r.acct}　${r.start}~${r.end}　${r.rows} 筆`;
  document.getElementById("drNote").textContent="資料來自 PostgreSQL「Transaction Detail」，金額為蝦皮錢包原始值";
  const types=(r.by_type||[]).map(t=>`<span class="ck"><span class="cl">${esc(t.type)}</span>
      <span class="cv">${fmt0(t.amt)}</span></span>`).join("");
  const sysHtml=`
      <div class="inc-meta">
        <span>期間 <b>${esc(r.start)} ~ ${esc(r.end)}</b></span>
        <span>批次 <b>${esc(r.batch)||"—"}</b></span>
        <span>幣值 <b>${esc(r.cur)||"—"}</b></span>
        <span>進帳總計 <b>${fmt(r.inc||0)}</b></span>
        <span>支出總計 <b>${fmt(r.exp||0)}</b></span>
      </div>
      <div class="inc-checks">${types}</div>
      <table class="inc-tb" style="width:100%">
        <thead><tr><th>交易日期</th><th>交易類型</th><th>描述</th><th>訂單編號</th>
          <th>進帳/支出</th><th class="num">金額</th><th>狀態</th>
          <th class="num">損益</th><th class="num">待調整</th></tr></thead>
        <tbody>${r.details.map(x=>`<tr class="leaf">
            <td class="mono">${esc(x.date)}</td><td>${esc(x.type)||"—"}</td>
            <td>${esc(x.desc)||"—"}</td><td class="mono">${esc(x.order)||"—"}</td>
            <td>${esc(x.io)||"—"}</td>
            <td class="num">${x.amt===null||x.amt===undefined?"":fmt0(x.amt)}</td>
            <td>${esc(x.status)||"—"}</td>
            <td class="num">${x.pnl?fmt0(x.pnl):"—"}</td>
            <td class="num">${x.adj?fmt0(x.adj):"—"}</td></tr>`).join("")}
          <tr class="tot"><td colspan="5">合計</td>
            <td class="num">${fmt0(r.sum)}</td><td colspan="3"></td></tr>
        </tbody></table>`;

  document.getElementById("drBody").innerHTML=`
      ${renderChecks(r.checks)}
      <div class="xlsx-mode-bar">
        <div class="xlsx-seg">
          <button type="button" class="on" id="drModeXlsx">📄 原件 Excel 樣式</button>
          <button type="button" id="drModeSys">🔍 系統明細檢視</button>
        </div>
        <span class="xlsx-fn" id="drXlsxFn">正在載入原件…</span>
      </div>
      <div id="drPaneXlsx"><div class="empty">正在渲染蝦皮原始錢包報表…</div></div>
      <div id="drPaneSys" style="display:none">${sysHtml}</div>`;
  _mountXlsxDrawer("Transaction Report", r.rid);
}

/* 掛載 1:1 原件 Excel 預覽（支援多工作表分頁、大表分頁與系統檢視切換） */
function _mountXlsxDrawer(tableName, rid){
  const seq=_drSeq;
  const bX=document.getElementById("drModeXlsx"), bS=document.getElementById("drModeSys");
  const pX=document.getElementById("drPaneXlsx"), pS=document.getElementById("drPaneSys");
  const fnEl=document.getElementById("drXlsxFn");
  if(!bX||!bS||!pX||!pS)return;

  const setMode=m=>{
    bX.classList.toggle("on",m==="xlsx");
    bS.classList.toggle("on",m==="sys");
    pX.style.display=m==="xlsx"?"":"none";
    pS.style.display=m==="sys"?"":"none";
  };
  bX.onclick=()=>setMode("xlsx");
  bS.onclick=()=>setMode("sys");

  let curSheet="", curOffset=0;
  const PAGE_SIZE=250;

  async function loadSheet(sheet="", offset=0){
    curSheet=sheet; curOffset=offset;
    pX.innerHTML=`<div class="empty">正在讀取原件工作表…</div>`;
    try{
      const qs=new URLSearchParams({
        table:tableName, rid:rid||"", sheet:sheet||"",
        offset:String(offset), limit:String(PAGE_SIZE)
      });
      const res=await fetch(`${API_BASE}/api/xlsx-preview?${qs.toString()}`,{cache:"no-store"});
      const d=await res.json();
      if(seq!==_drSeq)return;
      if(!d.ok){
        if(d.no_file){
          if(fnEl)fnEl.textContent="此筆尚無本機 Excel 原件，已自動切換系統檢視";
          setMode("sys");
          return;
        }
        throw new Error(d.error||"原件載入失敗");
      }
      if(fnEl)fnEl.textContent=`原件：${d.filename}（${d.active_sheet} · 共 ${d.total_rows} 列）`;
      const tabsHtml=(d.sheets||[]).map(s=>`
        <button type="button" class="xlsx-tab${s.name===d.active_sheet?" on":""}" data-xs="${esc(s.name)}">
          ${esc(s.name)} <span style="opacity:.65;font-weight:400">(${s.rows})</span>
        </button>`).join("");
      const needPager=d.total_rows>PAGE_SIZE;
      const pagerHtml=needPager?`
        <div class="xlsx-pager">
          <button type="button" class="btn sm" id="xsPrev" ${d.offset<=0?"disabled":""}>← 上一頁</button>
          <span>第 ${d.rendered_from}–${d.rendered_to} 列 / 共 ${d.total_rows} 列</span>
          <button type="button" class="btn sm" id="xsNext" ${!d.has_more?"disabled":""}>下一頁 →</button>
        </div>`:"";
      pX.innerHTML=`
        <div class="xlsx-frame">
          <div class="xlsx-wrap">${d.html}</div>
          <div class="xlsx-tabs">
            <div class="xlsx-tab-list">${tabsHtml}</div>
            ${pagerHtml}
          </div>
        </div>`;
      pX.querySelectorAll(".xlsx-tab").forEach(btn=>{
        btn.onclick=()=>{if(btn.dataset.xs!==d.active_sheet)loadSheet(btn.dataset.xs,0);};
      });
      const prev=document.getElementById("xsPrev"), next=document.getElementById("xsNext");
      if(prev)prev.onclick=()=>loadSheet(d.active_sheet,Math.max(0,curOffset-PAGE_SIZE));
      if(next)next.onclick=()=>loadSheet(d.active_sheet,curOffset+PAGE_SIZE);
    }catch(e){
      if(seq!==_drSeq)return;
      if(fnEl)fnEl.textContent="原件預覽失敗";
      pX.innerHTML=`<div class="empty" style="color:var(--red)">${esc(e.message)}</div>`;
    }
  }
  loadSheet("",0);
}

async function selectWallet(rid){
  WLT.cur=rid;
  document.querySelectorAll("#tbWltList tr").forEach(el=>
    el.classList.toggle("on",el.dataset.rid===rid));
  const ck="wallet-detail:"+rid;
  const c=cacheLoad(ck);
  if(c&&c.report){ openDrawer("交易明細","","",null); _renderWalletDetail(c.report); }
  else openDrawer("交易明細","載入中…",'<div class="empty">讀取中…</div>');
  document.getElementById("drawer").classList.add("wide");
  const seq=_drSeq;
  try{
    const res=await fetch(API_BASE+"/api/wallet-detail?rid="+encodeURIComponent(rid),{cache:"no-store"});
    const d=await res.json();
    if(seq!==_drSeq||!document.getElementById("drawer").classList.contains("on"))return;
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    _renderWalletDetail(d.report);
    cacheSave(ck,d);
  }catch(e){
    if(seq!==_drSeq||!document.getElementById("drawer").classList.contains("on"))return;
    document.getElementById("drSub").textContent="讀取失敗";
    document.getElementById("drBody").innerHTML=`<div class="empty">${esc(e.message)}</div>`;
  }
}

document.getElementById("wltYear").onchange=()=>{fillWltMonths();renderWltList();};
document.getElementById("wltMonth").onchange=()=>renderWltList();
document.getElementById("wltQ").oninput=()=>renderWltList();
pgBind("wlt",renderWltList);
