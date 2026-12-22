let STL=[];
let STD=[];
let STL_STATS=null;
/* ---------- 對帳單彙總 ---------- */
let stlSort="no";
function numf(x){const n=parseFloat(x);return isNaN(n)?0:n;}
function rowsStl(){
  const q=document.getElementById("stlQ").value.trim().toLowerCase();
  const y=document.getElementById("stlYm").value;
  let r=STL.filter(s=>{
    if(q&&![s.賣場帳號,s.銷帳序號].some(x=>String(x).toLowerCase().includes(q)))return false;
    if(y&&s.銷帳序號!==y)return false;
    return true;
  });
  return stlSort==="amt"?r.slice().sort((a,b)=>numf(b.應開立發票金額)-numf(a.應開立發票金額))
                        :r.slice().sort((a,b)=>String(a.銷帳序號).localeCompare(String(b.銷帳序號)));
}
/* KPI 補算：份數／期間／明細筆數（render 後呼叫，避免只更新金額） */
function refreshKpi(){
  try{
    const el=document.getElementById("stlCount");
    if(el) el.textContent=STL.length+" 份";
    const per=document.getElementById("stlPeriod");
    if(per){
      const ds=[...new Set(STL.map(x=>String(x.對帳區間||"").trim()).filter(Boolean))].sort();
      per.textContent=ds.length?(ds[0]===ds[ds.length-1]?ds[0]:`${ds[0]} ~ ${ds[ds.length-1]}`):"—";
    }
    const c2=document.getElementById("stdCount");
    if(c2) c2.textContent=STD.length+" 筆";
    const s2=document.getElementById("stdSub2");
    if(s2) s2.textContent=`來自 ${new Set(STD.map(d=>d._parent).filter(Boolean)).size} 份對帳單`;
  }catch(e){console.warn("refreshKpi",e);}
}

/* 對帳單四條金額勾稽：驗算過程（給抽屜用） */
function stlChecks(s){
  const n=k=>numf(s[k]);
  const A=n("買家支付商品金額A"),B=n("買家支付運費金額B"),C=n("買家退款金額C"),
        D=n("賣場優惠券D"),E=n("非當月個案調整E");
  const tot=n("合計總金額"),inv=n("應開立發票金額"),net=n("銷售金額未稅"),vat=n("營業稅");
  const c=[
    {label:"合計總金額",expr:"A ＋ B ＋ C ＋ D",reported:tot,calc:A+B+C+D,
     parts:[{n:"A 商品金額",v:A},{n:"B 運費",v:B},{n:"C 退款",v:C},{n:"D 優惠券",v:D}],
     ok:s.檢核1_合計==="PASS"},
    {label:"應開立發票金額",expr:"合計總金額 ＋ E",reported:inv,calc:tot+E,
     parts:[{n:"合計總金額",v:tot},{n:"E 非當月調整",v:E}],
     ok:s.檢核2_應開==="PASS"},
    {label:"應開立發票金額",expr:"銷售金額未稅 ＋ 營業稅",reported:inv,calc:net+vat,
     parts:[{n:"銷售金額未稅",v:net},{n:"營業稅",v:vat}],
     ok:s.檢核3_未稅營業稅==="PASS"},
    {label:"營業稅",expr:"應開立發票金額 − ROUND(應開立發票金額 ÷ 1.05)",reported:vat,calc:inv-Math.round(inv/1.05),
     parts:[{n:"含稅 ÷ 1.05 → ROUND",v:Math.round(inv/1.05)},{n:"含稅 − 未稅",v:inv-Math.round(inv/1.05)}],
     ok:s.檢核4_營業稅率==="PASS"},
  ];
  c.forEach(x=>{x.diff=Math.round((x.reported-x.calc)*100)/100;});
  return c;
}
const STL_CK=["檢核1_合計","檢核2_應開","檢核3_未稅營業稅","檢核4_營業稅率"];
function stlDots(s){
  // 檢核結果：全部通過只顯示一個對勾；未通過才顯示待確認與未過條數
  if(!s.檢核結果) return '<span class="na-s">—</span>';
  if(s.檢核結果==="已歸檔")
    return '<span title="四條檢核全部通過" style="color:var(--down);font-weight:500">✓ 已歸檔</span>';
  const bad=STL_CK.filter(k=>s[k]!=="PASS").map((k,i)=>`檢核${STL_CK.indexOf(k)+1}：${s[k]||"—"}`).join("　");
  const n=STL_CK.filter(k=>s[k]!=="PASS").length;
  return `<span class="tag w" title="${esc(bad)}">待確認（${n}/4 未過）</span>`;
}

/* 對帳單彙總 KPI（四格：未篩選時優先採 PostgreSQL 全表統計，篩選時即時加總符合項目） */
function renderStlKpis(rowsArg){
  const el=document.getElementById("stlKpis");
  if(!el)return;
  const q=(document.getElementById("stlQ")?.value||"").trim();
  const ym=(document.getElementById("stlYm")?.value||"");
  const filtered=!!(q||ym);
  const rs=rowsArg||rowsStl();
  const useFull=!filtered&&STL_STATS&&STL_STATS.total_count!=null;
  const cnt=useFull?STL_STATS.total_count:rs.length;
  const passN=useFull?STL_STATS.ok_count:rs.filter(x=>STL_CK.every(k=>x[k]==="PASS")).length;
  const sumInv=useFull?STL_STATS.sum_inv:rs.reduce((a,b)=>a+numf(b["應開立發票金額"]),0);
  const sumTot=useFull?STL_STATS.sum_tot:rs.reduce((a,b)=>a+numf(b["合計總金額"]),0);
  const sumCnt=useFull?STL_STATS.sum_cnt:rs.reduce((a,b)=>a+numf(b["發票筆數"]),0);
  const ds=[...new Set(rs.map(x=>String(x.對帳區間||"").trim()).filter(Boolean))].sort();
  const period=ds.length?(ds[0]===ds[ds.length-1]?ds[0]:`${ds[0]} ~ ${ds[ds.length-1]}`):"—";
  const pill=filtered?"符合篩選":"全表";
  el.innerHTML=
    kpiCard({ttl:"對帳單",c:"#3B82F6",s:"#EAF2FE",ic:KIC.doc,val:cnt?kpiNum(cnt)+" 份":"—",pc:"b",pill,
      side:cnt?`對帳區間 ${esc(period)}`:"尚無資料（可能尚未載入）"})
   +kpiCard({ttl:"應開立發票金額",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.coin,vc:"var(--brand-deep)",val:kpiVal(sumInv,cnt),pc:"p",pill,
      side:"合計總金額 ＋ E 非當月調整"})
   +kpiCard({ttl:"合計總金額",c:"#0891B2",s:"#E6F7FA",ic:KIC.turn,val:kpiVal(sumTot,cnt),pc:"b",pill,
      side:"A 買家商品 ＋ B 運費 ＋ C 退款 ＋ D 優惠券"})
   +kpiCard({ttl:"發票筆數",c:"#F79009",s:"#FFF6E5",ic:KIC.tag,vc:"var(--orange-ink)",val:kpiVal(sumCnt,cnt," 筆"),pc:"w",pill,
      side:cnt?`四條勾稽全過 ${passN} 份 · 待確認 ${cnt-passN} 份`:"尚無資料（可能尚未載入）"});
}
function stlPagerExtra(){
  return (STL_PG.offset>0||STL_PG.hasMore)
    ?`（本批載入第 ${STL_PG.offset+1}–${STL_PG.offset+STL.length} 份${STL_PG.hasMore?"，後面還有":""}）`:"";
}
function renderStl(){
  const rows=rowsStl();
  const tb=document.getElementById("tbStl");
  const _st=pgState("stl");
  const _pages=Math.max(1,Math.ceil(rows.length/_st.size));
  const {part}=pgSlice("stl",rows,{extra:stlPagerExtra(),
    prevDisabled:!(Math.min(_st.page,_pages-1)>0||STL_PG.offset>0),
    nextDisabled:!(Math.min(_st.page,_pages-1)<_pages-1||STL_PG.hasMore),
    emptyText:STL_PG.hasMore?"本批無符合資料，可按下一頁載入更多":"共 0 筆"});
  tb.innerHTML=part.map(s=>`<tr data-stl="${esc(s._rid)}">
    <td class="mono">${esc(s.賣場帳號)}</td>
    <td>${esc(s.對帳區間)}</td>
    <td class="num">${fmt0(numf(s.買家支付商品金額A))}</td>
    <td class="num">${fmt0(numf(s.買家支付運費金額B))}</td>
    <td class="num" style="color:var(--up)">${fmt0(numf(s.買家退款金額C))}</td>
    <td class="num" style="color:var(--up)">${fmt0(numf(s.賣場優惠券D))}</td>
    <td class="num">${fmt0(numf(s.非當月個案調整E))}</td>
    <td class="num">${fmt0(numf(s.服務費總金額))}</td>
    <td class="num"><b>${fmt0(numf(s.合計總金額))}</b></td>
    <td class="num"><b>${fmt0(numf(s.應開立發票金額))}</b></td>
    <td class="num">${fmt0(numf(s.營業稅))}</td>
    <td class="num">${esc(s.發票筆數)||"—"}</td>
    <td>${s._att_url
      ? `<a class="att-btn" href="${esc(s._att_url)}" target="_blank" rel="noopener"
                title="在新視窗預覽 ${esc(s.來源檔案)}"
                onclick="event.stopPropagation()">
           <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor"
                stroke-width="1.4"><path d="M3.5 1.5h6L13 5v9.5h-9.5z"/><path d="M9.5 1.5V5H13"/></svg>
           <span>查看</span></a>`
      : `<span class="na-s">未附</span>`}</td>
    <td>${stlDots(s)}</td>
    <td><span class="tag b">${s._detail_n} 筆</span></td></tr>`).join("");
  document.getElementById("emStl").style.display=rows.length?"none":"block";
  document.getElementById("stlFound").textContent=`符合 ${rows.length} 筆`;
  document.getElementById("stlSub").textContent=
    (stlSort==="amt"?"依應開發票金額排序":"依銷帳序號排序")+` · ${rows.length} 筆`;
  // KPI（篩選時即時重算，未篩選時採全表彙總）
  renderStlKpis(rows);
  tb.querySelectorAll("tr").forEach(tr=>tr.onclick=()=>showStlDetail(tr.dataset.stl));
  const totN=(STL_STATS&&STL_STATS.total_count!=null)?STL_STATS.total_count:STL.length;
  const passN=(STL_STATS&&STL_STATS.ok_count!=null)?STL_STATS.ok_count:STL.filter(x=>STL_CK.every(k=>x[k]==="PASS")).length;
  document.getElementById("stlRule").innerHTML=renderRuleCard(
    "四條金額勾稽檢核（全數通過才標記「已歸檔」）",
    ["合計總金額 ＝ A 買家商品 ＋ B 運費 ＋ C 退款 ＋ D 優惠券",
     "應開立發票金額 ＝ 合計總金額 ＋ E 非當月個案調整",
     "應開立發票金額 ＝ 銷售金額未稅 ＋ 營業稅",
     "營業稅 ＝ 應開立發票金額 − ROUND(應開立發票金額 ÷ 1.05)"],
    `目前全表 ${totN} 份中，${passN} 份四條全過、${totN-passN} 份待確認。`+
    `四條皆為系統公式即時計算；點任一列可查看驗算過程。`);
  // 份數／期間這類 KPI 只有 refreshKpi 會算，render 後一併更新，避免只更新金額沒更新筆數
  refreshKpi();
}
function showStlDetail(rid){
  const s=STL.find(x=>x._rid===rid);if(!s)return;
  document.getElementById("drawer").classList.add("wide");
  const ds=STD.filter(d=>d._parent===rid);
  const abcde=numf(s.買家支付商品金額A)+numf(s.買家支付運費金額B)+numf(s.買家退款金額C)
            +numf(s.賣場優惠券D)+numf(s.非當月個案調整E);
  const inv=numf(s.應開立發票金額);
  const diff=abcde-inv;
  const taxChk=numf(s.銷售金額未稅)+numf(s.營業稅)-inv;
  document.getElementById("drTitle").textContent="對帳單 "+s.賣場帳號;
  document.getElementById("drSub").textContent=s.賣場帳號+" · "+s.對帳區間;
  document.getElementById("drBody").innerHTML=`
    ${renderChecks(stlChecks(s))}
    <div class="doc doc-stl">
      <div class="stl-logo">蝦皮購物</div>
      <div class="stl-ym">${esc(s.銷帳序號||"")}</div>
      <div class="stl-h">
        <div class="stl-co">新加坡商蝦皮娛樂電商有限公司台灣分公司</div>
        <div class="stl-ti">${esc(s.銷帳序號||"")}代收轉付開立發票對帳單</div>
      </div>

      <div class="stl-box"><table>
        <tr><td class="k">蝦皮使用者帳號/會員編號</td>
            <td>${esc(s.賣場帳號||"—")}/${esc(s.會員編號||"—")}</td></tr>
        <tr><td class="k">銷帳序號</td><td>${esc(s.銷帳序號||"—")}</td></tr>
        <tr><td class="k">對帳區間</td><td>${esc(s.對帳區間||"—")}</td></tr>
        <tr><td class="k">發票收件截止日(請假日順延)</td><td>${esc(s.發票收件截止日||"—")}</td></tr>
        <tr><td class="k">發票寄送收件人/發票寄送地址</td>
            <td class="na" style="color:#b0b7c3;font-style:italic">原件有此欄位，未解析</td></tr>
      </table></div>

      <div class="sec-t">※訂單彙總明細<span>詳細帳務明細請參考以下「附件」</span></div>
      <table class="tb">
        <thead><tr><th>項目</th><th>金額</th></tr></thead>
        <tbody>
          <tr><td>買家支付商品金額【A】<span class="hint">（商品原價+賣場商品促銷折扣）</span></td>
              <td class="num">${money(s.買家支付商品金額A)}</td></tr>
          <tr><td>買家支付運費金額【B】</td>
              <td class="num">${money(s.買家支付運費金額B)}</td></tr>
          <tr><td>買家退款金額【C】</td>
              <td class="num">${money(s.買家退款金額C)}</td></tr>
          <tr><td>賣場優惠券【D】<span class="hint">（買家負擔優惠券+賣家負擔共資券）</span></td>
              <td class="num">${money(s.賣場優惠券D)}</td></tr>
          <tr class="sum"><td>合計總金額(核至進帳報表)</td>
              <td class="num">${money(s.合計總金額)}</td></tr>
          <tr><td>非當月個案調整【E】</td>
              <td class="num">${money(s.非當月個案調整E)}</td></tr>
          <tr class="sum"><td>銷售金額(未稅)</td>
              <td class="num">NT$${money(s.銷售金額未稅)}</td></tr>
          <tr class="sum"><td>營業稅(未稅金額*5%)</td>
              <td class="num">NT$${money(s.營業稅)}</td></tr>
          <tr class="tot"><td>貴司應開立發票金額(含稅)【A+B+C+D+E】</td>
              <td class="num">NT$${money(s.應開立發票金額)}</td></tr>
        </tbody>
      </table>

      <div class="sec-t">※服務費用<span>單價每 2.5 元，訂單筆數乘單價後四捨五入計算</span></div>
      <table class="tb">
        <thead><tr><th>代收轉付開立發票筆數</th><th>服務費用總金額</th></tr></thead>
        <tbody><tr><td class="num" style="text-align:center">${esc(s.發票筆數||"—")}</td>
          <td class="num" style="text-align:center">${money(s.服務費總金額)}</td></tr></tbody>
      </table>

      <div class="stl-sign">
        <b>買家確認_${esc(s.銷帳序號||"")}</b>
        <div>（請蓋公司發票章）</div>
        <div style="margin-top:6px;color:#b0b7c3;font-style:italic;font-size:12px">
          公司名稱／統一編號：原件有此欄位，未解析</div>
      </div>
      <div class="stl-foot">對帳單與「我的進帳報表」金額不符或其他帳務問題，請洽<b>「帳務部客服」</b>，謝謝！</div>
    </div>

    <div class="sec">訂單明細（已解析 ${ds.length} 筆）</div>
    ${ds.length?`<table class="mini"><thead><tr><th>訂單編號</th><th>類型</th>
      <th class="num">退款</th><th class="num">優惠券</th></tr></thead><tbody>
      ${ds.map(d=>`<tr class="static"><td class="mono" style="font-size:12px">${esc(d.訂單編號)}</td>
        <td>${esc(d.類型)}</td><td class="num">${fmt0(numf(d.買家退款金額))}</td>
        <td class="num">${fmt0(numf(d.賣場優惠券))}</td></tr>`).join("")}
      </tbody></table>
      <div style="font-size:12px;color:var(--ink3);margin-top:6px">
        原件第 2–3 頁為全部訂單明細，此處僅顯示已解析的異常訂單。</div>`
      :`<div class="na" style="font-size:13px">${(STD_PG.hasMore||STD_PG.offset>0)?"目前載入的明細頁無對應訂單，可至「對帳單明細」翻頁查看":"此對帳單無已解析的訂單明細"}</div>`}
  `;
  openDrawer("對帳單 "+s.賣場帳號,s.賣場帳號+" · "+s.對帳區間,
    document.getElementById("drBody").innerHTML,null);
  document.getElementById("drawer").classList.add("wide");   // 仿原件版面需較寬
}

/* ---------- 對帳單明細 ---------- */
function rowsStd(){
  const q=document.getElementById("stdQ").value.trim().toLowerCase();
  const t=document.getElementById("stdTypeSel").value;
  const y=document.getElementById("stdYm").value;
  const f=document.getElementById("stdFile").value;
  return STD.filter(d=>{
    if(q&&![d.訂單編號,d.蝦皮帳號].some(x=>String(x).toLowerCase().includes(q)))return false;
    if(t&&d.類型!==t)return false;
    if(y&&d.對帳月份!==y)return false;
    if(f&&d.來源檔案!==f)return false;
    return true;
  });
}
function renderStd(){
  const rows=rowsStd();
  const _st=pgState("std");
  const _pages=Math.max(1,Math.ceil(rows.length/_st.size));
  const {part}=pgSlice("std",rows,{
    extra:(STD_PG.offset>0||STD_PG.hasMore)?`（本批載入第 ${STD_PG.offset+1}–${STD_PG.offset+STD.length} 筆${STD_PG.hasMore?"，後面還有":""}）`:"",
    prevDisabled:!(Math.min(_st.page,_pages-1)>0||STD_PG.offset>0),
    nextDisabled:!(Math.min(_st.page,_pages-1)<_pages-1||STD_PG.hasMore),
    emptyText:STD_PG.hasMore?"本批無符合資料，可按下一頁載入更多":"共 0 筆"});
  document.getElementById("tbStd").innerHTML=part.map(d=>`<tr>
    <td class="mono">${esc(d.訂單編號)}</td><td class="mono" style="font-size:12px">${esc(d.蝦皮帳號)}</td>
    <td>${esc(d.對帳月份)}</td>
    <td>${d.類型?`<span class="tag ${d.類型.includes("退")?"r":"n"}">${esc(d.類型)}</span>`:B}</td>
    <td class="num">${fmt0(numf(d.買家支付商品金額))}</td>
    <td class="num">${fmt0(numf(d.買家支付運費金額))}</td>
    <td class="num" style="color:var(--up)">${fmt0(numf(d.買家退款金額))}</td>
    <td class="num">${fmt0(numf(d.賣場優惠券))}</td>
    <td class="mono" style="font-size:12px">${esc(d.來源檔案)}</td></tr>`).join("");
  document.getElementById("emStd").style.display=rows.length?"none":"block";
  document.getElementById("stdFound").textContent=`符合 ${rows.length} 筆`;
  document.getElementById("stdSub").textContent=`顯示 ${rows.length} / 共 ${STD.length} 筆`;
  document.getElementById("stdRef").textContent=fmt(STD.reduce((a,b)=>a+numf(b.買家退款金額),0));
  document.getElementById("stdCpn").textContent=fmt(STD.reduce((a,b)=>a+numf(b.賣場優惠券),0));
  const tc={};STD.forEach(d=>{tc[d.類型||"未填"]=(tc[d.類型||"未填"]||0)+1;});
  document.getElementById("stdType").textContent=
    Object.entries(tc).map(([k,v])=>`${k} ${v}`).join(" · ");
  // 明細筆數／所屬對帳單份數由 refreshKpi 計算，render 後一併更新
  refreshKpi();
}
/* 載入對帳單，回傳是否成功（不更新 UI，供 boot 用） */
/* 對帳單分頁：後端只回一頁，避免資料量大時全量拉取（成本≈頁數×1.2秒） */
const STL_PG={offset:0,limit:200,hasMore:false};
const STD_PG={offset:0,limit:200,hasMore:false};

async function loadSettlements(force,opt){
  const o=opt||{};
  if(o.offset!==undefined)STL_PG.offset=o.offset;
  if(o.doffset!==undefined)STD_PG.offset=o.doffset;
  const qs=[];
  if(force)qs.push("force=1");
  qs.push("limit="+STL_PG.limit,"offset="+STL_PG.offset,
          "dlimit="+STD_PG.limit,"doffset="+STD_PG.offset);
  const url=API_BASE+"/api/settlements?"+qs.join("&");
  const useCache=!force&&STL_PG.offset===0&&STD_PG.offset===0;
  // 先渲染本機快取：開頁立即可見，隨後由 PostgreSQL 最新查詢結果覆蓋
  if(useCache){
    const c=cacheLoad("settlements");
    if(c){
      STL.length=0;(c.summary||[]).forEach(x=>STL.push(x));
      STD.length=0;(c.detail||[]).forEach(x=>STD.push(x));
      STL_STATS=c.stats||null;
      STL_PG.hasMore=!!c.has_more; STD_PG.hasMore=!!c.detail_has_more;
      refreshStlFilters();renderStl();renderStd();_ovRefresh();
    }
  }
  try{
    const res=await fetch(url,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    STL.length=0; d.summary.forEach(x=>STL.push(x));
    STD.length=0; d.detail.forEach(x=>STD.push(x));
    STL_STATS=d.stats||null;
    STL_PG.hasMore=!!d.has_more; STD_PG.hasMore=!!d.detail_has_more;
    refreshStlFilters();renderStl();renderStd();_ovRefresh();
    if(STL_PG.offset===0&&STD_PG.offset===0)cacheSave("settlements",d);
    return d;
  }catch(e){
    console.error("settlements failed",e);
    return null;
  }
}
function refreshStlFilters(){
  _fillSel("stlYm","全部銷帳序號",[...new Set(STL.map(s=>s.銷帳序號).filter(Boolean))].sort().reverse());
  _fillSel("stdTypeSel","全部類型",[...new Set(STD.map(d=>d.類型).filter(Boolean))].sort());
  _fillSel("stdYm","全部對帳月份",[...new Set(STD.map(d=>d.對帳月份).filter(Boolean))].sort().reverse());
  _fillSel("stdFile","全部來源檔案",[...new Set(STD.map(d=>d.來源檔案).filter(Boolean))].sort());
}
refreshStlFilters();
renderStl();renderStd();
/* 對帳單彙總／明細：前端分頁（每頁 N 筆）＋ 後端批次載入（每批 200 筆）。
   翻到本批最後一頁再按「下一頁」→ 自動載入下一批；在第一頁按「上一頁」→ 載回上一批的最後一頁。 */
function _hybridPager(key,PGX,rowsFn,render,force){
  const st=pgState(key);
  pgBind(key,render,{
    prev:()=>{
      if(st.page>0){st.page--;render();return;}
      if(PGX.offset<=0)return;
      PGX.offset=Math.max(0,PGX.offset-PGX.limit);
      st.page=1e9;          // 載回上一批後停在最後一頁（render 會自動夾回範圍內）
      loadSettlements(force);
    },
    next:()=>{
      const pages=Math.max(1,Math.ceil(rowsFn().length/st.size));
      if(st.page<pages-1){st.page++;render();return;}
      if(!PGX.hasMore)return;
      PGX.offset+=PGX.limit;
      st.page=0;
      loadSettlements(force);
    }
  });
}
_hybridPager("stl",STL_PG,rowsStl,renderStl,true);
_hybridPager("std",STD_PG,rowsStd,renderStd,false);
