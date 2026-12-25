/* ---------- 稅單上傳 ---------- */
let TAX=[];

/* 稅單明細 KPI：PostgreSQL 即時彙總全表（或全部符合篩選條件）的四張總計卡 */
function renderTaxKpis(rows){
  const el=document.getElementById("taxKpis");
  if(!el)return;
  const rs=rows||[];
  const sum=k=>rs.reduce((a,b)=>a+(Number(b[k])||0),0);
  const S=(typeof TX_PAGE!=="undefined"&&TX_PAGE&&TX_PAGE.summary)||null;
  const cnt=S?S.count:rs.length;
  const allN=S?S.total_all:((typeof TX_PAGE!=="undefined"&&TX_PAGE&&TX_PAGE.total!=null)?TX_PAGE.total:null);
  const okc=S?S.ok_count:rs.filter(t=>t.result==="已歸檔").length;
  const totAmt=S?S.sum_total:sum("total");
  const vatAmt=S?S.sum_vat:sum("vat");
  const baseAmt=S?S.sum_base:sum("base");
  const pill=S?(S.filtered?"符合篩選":"全表"):"本頁";
  const subTxt=S
    ?(S.filtered?`全表 ${kpiNum(S.total_all)} 筆 · 符合 ${kpiNum(S.count)} 筆 · 本頁 ${rs.length} 筆`:`全表 ${kpiNum(S.total_all)} 筆 · 本頁 ${rs.length} 筆`)
    :(rs.length?`本頁 ${rs.length} 筆`:"尚無資料（可能尚未載入）");
  el.innerHTML=
    kpiCard({ttl:"稅單",c:"#3B82F6",s:"#EAF2FE",ic:KIC.doc,
      val:cnt?kpiNum(cnt)+" 筆":(allN!=null?kpiNum(allN)+" 筆":"—"),pc:"b",pill,
      side:subTxt})
   +kpiCard({ttl:"稅費合計",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.coin,vc:"var(--brand-deep)",val:kpiVal(totAmt,cnt),pc:"p",pill,
      side:"進口稅 ＋ 推廣貿易服務費 ＋ 營業稅"})
   +kpiCard({ttl:"營業稅",c:"#F79009",s:"#FFF6E5",ic:KIC.act,vc:"var(--orange-ink)",val:kpiVal(vatAmt,cnt),pc:"w",pill,
      side:"稅基 × 5%（容許海關 +1 元進位）"})
   +kpiCard({ttl:"稅基",c:"#0891B2",s:"#E6F7FA",ic:KIC.turn,val:kpiVal(baseAmt,cnt),pc:"b",pill,
      side:cnt?`${pill}已歸檔 ${kpiNum(okc)} · 待確認 ${kpiNum(cnt-okc)}`:"尚無資料（可能尚未載入）"});
}
function renderTax(){
  const tb=document.getElementById("taxBody");
  const rows=TAX;   // 後端已做篩選與分頁
  renderTaxKpis(rows);
  if(!TAX.length){
    tb.innerHTML='<tr><td colspan="11" style="text-align:center;color:var(--ink3);padding:24px">尚無資料</td></tr>';
    document.getElementById("taxCount").textContent="0 筆";
    document.getElementById("txFound").textContent="";
    txPagerRender(0);
    return;
  }
  if(!rows.length){
    tb.innerHTML='<tr><td colspan="11" style="text-align:center;color:var(--ink3);padding:24px">沒有符合條件的稅單</td></tr>';
    document.getElementById("taxCount").textContent="0 筆";
    document.getElementById("txFound").textContent="0 筆";
    txPagerRender(0);
    return;
  }
  const sum=(k)=>rows.reduce((a,b)=>a+(Number(b[k])||0),0);
  tb.innerHTML=rows.map(t=>{
    const pass=t.result==="已歸檔";
    // 檢核結果：全部通過只顯示一個對勾；未通過顯示待確認與未過條數
    const cs=[t.c1,t.c2,t.c3,t.c4];
    const badN=cs.filter(c=>c!=="PASS").length;
    const badTip=cs.map((c,i)=>`檢核${i+1}：${c||"—"}`).join("　");
    const chk=pass
      ? '<span title="四條檢核全部通過" style="color:var(--down);font-weight:500">✓ 已歸檔</span>'
      : `<span class="tag w" title="${esc(badTip)}">待確認（${badN}/4 未過）</span>`;
    return `<tr data-tax="${esc(t._rid||'')}">
      <td style="font-family:var(--font-mono,monospace);font-size:12px">${esc(t.no)||'—'}</td>
      <td>${esc(t.tax_id)||'—'}</td>
      <td class="ell" title="${esc(t.name||'')}">${esc(t.name)||'—'}</td>
      <td>${esc(t.date)||'—'}</td>
      <td class="num">${fmtTax(t.it)}</td>
      <td class="num">${fmtTax(t.pf)}</td>
      <td class="num">${fmtTax(t.vat)}</td>
      <td class="num">${fmtTax(t.total)}</td>
      <td class="num">${fmtTax(t.base)}</td>
      <td>${t.att_url
        ? `<a class="att-btn" href="${esc(t.att_url)}" target="_blank" rel="noopener"
                  title="在新視窗預覽 ${esc(t.att||'稅單PDF')}"
                  onclick="event.stopPropagation()">
             <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor"
                  stroke-width="1.4"><path d="M3.5 1.5h6L13 5v9.5h-9.5z"/><path d="M9.5 1.5V5H13"/></svg>
             <span>查看</span></a>`
        : `<span class="na-s">未附</span>`}</td>
      <td style="white-space:nowrap">${chk}</td>
    </tr>`;
  }).join("");
  const S=TX_PAGE.summary||null;
  const cnt=S?S.count:rows.length;
  const okc=S?S.ok_count:rows.filter(t=>t.result==="已歸檔").length;
  const scopeTxt=S?(S.filtered?`符合 ${kpiNum(cnt)} 筆（全表 ${kpiNum(S.total_all)} 筆）`:`全表 ${kpiNum(S.total_all)} 筆`):`本頁 ${rows.length} 筆`;
  document.getElementById("taxCount").textContent=
    `${scopeTxt} · 已歸檔 ${kpiNum(okc)} · 待確認 ${kpiNum(cnt-okc)}`;
  txPagerRender(rows.length);
  tb.querySelectorAll("tr[data-tax]").forEach(tr=>{
    if(tr.dataset.tax)tr.onclick=()=>showTaxDetail(tr.dataset.tax);
  });
}

/* 稅單詳情：四條檢核的實際驗算過程 */
function showTaxDetail(rid, rowObj){
  const t=rowObj||TAX.find(x=>x._rid===rid)||TQ_ROWS.find(x=>x._rid===rid);
  if(!t)return;
  document.getElementById("drawer").classList.add("wide");
  const it=Number(t.it)||0, pf=Number(t.pf)||0, vat=Number(t.vat)||0;
  const total=Number(t.total)||0, base=Number(t.base)||0;
  const sum3=it+pf+vat;
  const base5=Math.round(base*5);
  const vatLo=Math.floor(base5/100), vatHi=Math.ceil(base5/100);
  const vatOk=(vat>=vatLo && vat<=vatHi);
  const vatRange=vatLo===vatHi?fmt0(vatLo):`${fmt0(vatLo)} ～ ${fmt0(vatHi)}`;
  const eqClass=(v,exp)=>Math.abs(v-exp)<0.5?"ok":"bad";
  const mark=v=>v==="PASS"?'<span class="tag g">PASS</span>':'<span class="tag r">FAIL</span>';

  const chkHtml=`
    <div class="sec">檢核1　稅費合計</div>
    <div class="eq"><span>進口稅</span><span class="op">+</span><span>推廣貿易服務費</span>
      <span class="op">+</span><span>營業稅</span><span class="op">=</span>
      <span class="res ${eqClass(sum3,total)}">${fmt0(sum3)}</span></div>
    <div style="font-size:12px;color:var(--ink3);margin-top:6px">
      實際稅費合計 ${fmt0(total)}　差額
      <b style="color:${Math.abs(sum3-total)<0.5?"var(--down)":"var(--up)"}">
      ${Math.abs(sum3-total)<0.5?"0（吻合）":fmt0(sum3-total)}</b>　${mark(t.c1)}</div>

    <div class="sec">檢核2　營業稅 ∈ [floor(稅基 × 5%), ceil(稅基 × 5%)]</div>
    <div class="eq"><span>稅基 ${fmt0(base)}</span><span class="op">×</span><span>5%</span>
      <span class="op">=</span><span>${(base5/100).toLocaleString("en-US")}</span><span class="op">→ 合法區間</span>
      <span class="res ${vatOk?"ok":"bad"}">${vatRange}</span></div>
    <div style="font-size:12px;color:var(--ink3);margin-top:6px">
      實際營業稅 ${fmt0(vat)}　${vatOk?(vat===vatLo?"吻合":"吻合（海關多項計稅 +1 元進位）"):`差額 ${fmt0(vat-vatLo)}`}　${mark(t.c2)}</div>

    <div class="sec">檢核3　稅單號碼格式</div>
    <div class="kv" style="display:flex;gap:10px;align-items:center">
      <code style="font-family:var(--font-mono,monospace)">${esc(t.no||"—")}</code>
      <span style="font-size:12px;color:var(--ink3)">應符合 A[XY]I + 11 碼</span>
      <span style="margin-left:auto">${mark(t.c3)}</span></div>

    <div class="sec">檢核4　統一編號存在於 01 公司</div>
    <div class="kv" style="display:flex;gap:10px;align-items:center">
      <code style="font-family:var(--font-mono,monospace)">${esc(t.tax_id||"—")}</code>
      <span style="margin-left:auto">${mark(t.c4)}</span></div>`;
  const ckAll=[t.c1,t.c2,t.c3,t.c4];
  const ckBad=ckAll.filter(x=>x!=="PASS").length;
  const html=`
    <details class="ck-box"${ckBad?" open":""}>
      <summary>四條自動檢核<span class="ck-sum">${
        ckBad?`<span style="color:var(--up)">${ckBad} 條未通過</span>`
             :`<span style="color:var(--down)">全部通過</span>`}</span></summary>
      <div class="ck-list">${chkHtml}</div>
    </details>
    <div class="doc doc-tax">
      <div class="doc-h">
        <div class="doc-title">海關進口快遞貨物稅費繳納證明</div>
        <div class="doc-no">稅單號碼：<b>${esc(t.no||"—")}</b></div>
      </div>
      <table>
        <colgroup><col style="width:21%"><col style="width:27%"><col style="width:28%"><col style="width:24%"></colgroup>
        <tr>
          <td colspan="2" class="inl"><span class="lb">納稅義務人</span><span class="val">${esc(t.name||"—")}</span></td>
          <td colspan="2" class="inl"><span class="lb">統一編號：</span><span class="val">${esc(t.tax_id||"—")}</span></td>
        </tr>
        <tr>
          <td><div class="lb">進口貨物日期</div><div class="val">${esc(t.date||"—")}</div></td>
          <td><div class="lb">船(機)名及呼號(班次)</div><div class="val">${esc(t.vessel||"—")}</div></td>
          <td class="fee-h">稅費項目</td><td class="fee-h">金額(新臺幣：元)</td>
        </tr>
        <tr>
          <td><div class="lb">報關行箱號</div><div class="val">${esc(t.box_no||"—")}</div></td>
          <td><div class="lb">提裝貨單號碼</div><div class="val">${esc(t.bl||"—")}</div></td>
          <td class="fee-lb">進口稅</td><td class="fee-v">${money(t.it)}</td>
        </tr>
        <tr>
          <td><div class="lb">報單號碼</div><div class="val">${esc(t.decl_no||"—")}</div></td>
          <td><div class="lb">貨名</div><div class="val">${esc(t.goods||"—")}</div></td>
          <td class="fee-lb">推廣貿易服務費</td><td class="fee-v">${money(t.pf)}</td>
        </tr>
        <tr>
          <td class="inl"><span class="lb">件數</span><span class="val">${esc(t.pcs||"—")}</span></td>
          <td class="inl"><span class="lb">列印者代號</span><span class="val">${esc(t.printer||"—")}</span></td>
          <td class="fee-lb">&nbsp;</td><td class="fee-v">&nbsp;</td>
        </tr>
        <tr>
          <td><div class="lb">快遞業者</div><div class="val">${esc(t.carrier||"—")}</div></td>
          <td><div class="lb">填發日期（繳款日期）</div><div class="val">${esc(t.issue_date||"—")}</div></td>
          <td class="fee-lb">營業稅</td><td class="fee-v">${money(t.vat)}</td>
        </tr>
        <tr>
          <td><div class="lb">核發機關</div><div class="val na">QR Code（原件影像）</div></td>
          <td><div class="lb">填發關員</div><div class="val">${esc(t.issue_officer||"—")}</div></td>
          <td class="fee-lb">稅費合計</td><td class="fee-v">${money(t.total)}</td>
        </tr>
        <tr>
          <td colspan="2" class="na">&nbsp;</td>
          <td class="fee-lb">營業稅稅基</td><td class="fee-v">${money(t.base)}</td>
        </tr>
      </table>
      <div class="doc-note">備註：${esc(t.note||"—")}</div>
      <div class="doc-sep"></div>
      <div class="doc-copy">
        <span>第一聯收據聯：交繳款人收執作為納稅憑證</span>
        <b>（請勿持向銀行繳款）</b>
      </div>
    </div>
  `;
  openDrawer(t.no||"稅單詳情", (t.name||"")+" · "+(t.date||""), html, null);
  document.getElementById("drawer").classList.add("wide");   // 仿原件版面需較寬
}

/* 進口年月與統一編號下拉：使用全庫 PostgreSQL 統計清單，不再只限第一頁 20 筆 */
let TX_ALL_YMS=[], TX_ALL_IDS=[];
function fillTaxYm(){
  const sel=document.getElementById("txYm");
  if(!sel)return;
  const cur=sel.value;
  const years=[...new Set(TX_ALL_YMS.map(y=>String(y||"").slice(0,4)).filter(y=>/^\d{4}$/.test(y)))].sort().reverse();
  const opts=['<option value="">全部進口年月</option>'];
  if(years.length){
    opts.push('<optgroup label="依年度">'+years.map(y=>`<option value="${esc(y)}">${esc(y)} 年（全年）</option>`).join("")+'</optgroup>');
  }
  if(TX_ALL_YMS.length){
    opts.push('<optgroup label="依月份">'+TX_ALL_YMS.map(y=>`<option value="${esc(y)}">${esc(y)}</option>`).join("")+'</optgroup>');
  }
  sel.innerHTML=opts.join("");
  if(cur&&(years.includes(cur)||TX_ALL_YMS.includes(cur)))sel.value=cur;
}
function fillTaxIds(){
  const list=TX_ALL_IDS.length
    ? TX_ALL_IDS
    : [...new Set(TAX.map(t=>t.tax_id).filter(Boolean))].sort().map(i=>({tax_id:i,name:"",cnt:0}));
  ["txId","tqId"].forEach(sel=>{
    const el=document.getElementById(sel);
    if(!el)return;
    const cur=el.value;
    el.innerHTML='<option value="">全部統一編號</option>'+
      list.map(x=>{
        const lbl=x.name?`${x.tax_id} · ${x.name}${x.cnt?`（${x.cnt}）`:""}`:x.tax_id;
        return `<option value="${esc(x.tax_id)}">${esc(lbl)}</option>`;
      }).join("");
    if(list.some(x=>x.tax_id===cur))el.value=cur;
  });
}

function fmtTax(v){
  if(v===null||v===undefined||v==="")return "—";
  const n=Number(v);
  return isNaN(n)?esc(v):n.toLocaleString("en-US");
}

/* 明細分頁狀態：大表時只載當前頁，避免一次取全部（每頁上限 200） */
const TX_PAGE={offset:0,limit:20,hasMore:false,total:null};

function txPagerRender(n){
  const page=Math.floor(TX_PAGE.offset/TX_PAGE.limit);
  pgRender("tx",{start:TX_PAGE.offset,shown:n,total:n?TX_PAGE.offset+n:0,page,pages:0,
    extra:TX_PAGE.hasMore?"，後面還有":"",
    prevDisabled:TX_PAGE.offset<=0,nextDisabled:!TX_PAGE.hasMore,
    emptyText:TX_PAGE.offset>0?`第 ${page+1} 頁無資料`:"共 0 筆"});
  const rg=document.getElementById("txRange");
  if(rg&&n)rg.textContent=`顯示第 ${TX_PAGE.offset+1}–${TX_PAGE.offset+n} 筆${TX_PAGE.hasMore?"，後面還有":"（已到底）"}`;
}

async function loadTax(force,offset){
  if(offset!==undefined)TX_PAGE.offset=offset;
  const q=(document.getElementById("txQ")?.value||"").trim();
  const ym=(document.getElementById("txYm")?.value||"").trim();
  const st=(document.getElementById("txStat")?.value||"");
  const noFilter=!q&&!ym&&!st&&TX_PAGE.offset===0;   // 只有「無篩選、第一頁」才值得快取
  const ckKey="tax:0:"+TX_PAGE.limit;
  const applyMeta=(d)=>{
    const yms=d.all_yms||(d.summary&&d.summary.all_yms)||[];
    const ids=d.all_tax_ids||(d.summary&&d.summary.all_tax_ids)||[];
    if(yms.length)TX_ALL_YMS=yms;
    if(ids.length)TX_ALL_IDS=ids;
    fillTaxYm();
    fillTaxIds();
  };
  if(noFilter&&!force){
    const c=cacheLoad(ckKey);
    if(c){ TAX=c.items||[]; TX_PAGE.hasMore=!!c.has_more; if(c.total!=null)TX_PAGE.total=c.total; if(c.filtered_total!=null)TX_PAGE.filtered=c.filtered_total; if(c.summary)TX_PAGE.summary=c.summary; applyMeta(c); renderTax(); _ovRefresh(); }
  }
  const qs=[];
  if(force)qs.push("force=1");
  qs.push(`limit=${TX_PAGE.limit}`,"offset="+TX_PAGE.offset);
  if(q)qs.push("q="+encodeURIComponent(q));
  if(ym)qs.push("ym="+encodeURIComponent(ym));
  if(st)qs.push("stat="+encodeURIComponent(st));
  try{
    const r=await fetch(API_BASE+"/api/tax?"+qs.join("&"),{cache:"no-store"});
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    TAX=d.items||[];
    TX_PAGE.hasMore=!!d.has_more;
    TX_PAGE.total=d.total!=null?d.total:null;
    TX_PAGE.filtered=d.filtered_total!=null?d.filtered_total:null;
    TX_PAGE.summary=d.summary||null;
    applyMeta(d);
    renderTax();
    _ovRefresh();
    if(noFilter) cacheSave(ckKey,d);
    return d;
  }catch(e){
    document.getElementById("taxCount").textContent="載入失敗："+e.message;
    return null;
  }
}

document.getElementById("taxGoUpload").onclick=()=>goUpload("tax");
/* 稅單歷史重讀與重傳，所有勾選只對應後端暫存的比對結果。 */
const trEl=id=>document.getElementById(id);
const trNew=()=>({items:[],selected:new Set(),page:0,total:0,offset:0,scan:"",running:false,applying:false,info:""});
let trHistory=trNew(),trUploads=trNew(),trView=trHistory;
const trReady=item=>item.ticket&&!item.error&&!item.done;
function trBadge(){
  const n=trUploads.items.filter(trReady).length;
  const btn=trEl("upTaxReview");
  btn.hidden=!trUploads.items.length;
  btn.textContent=n?`查看差異（${n} 筆）`:"查看更新結果";
}
function trReset(){
  trHistory.pause=true;
  trHistory=trNew();trUploads=trNew();trView=trHistory;trBadge();
  trEl("taxReview").close();
}
function trOpen(view){
  if(view===trHistory&&view.pageIds&&view.pageIds!==JSON.stringify(TAX.map(r=>r._rid))){
    view=trHistory=trNew();
  }
  trView=view;
  trEl("trScope").options[0].textContent=`目前這一頁（${TAX.length} 筆）`;
  trEl("trScope").options[1].textContent="全部稅單";
  trDraw();
  trEl("taxReview").showModal();
}
function trControls(){
  const s=trView, n=s.selected.size, count=s.items.filter(trReady).length;
  const busy=s.running||s.applying;
  trEl("trAll").checked=n>0&&n===count;
  trEl("trAll").indeterminate=n>0&&n<count;
  trEl("trAll").disabled=trEl("trSelect").disabled=busy||!count;
  trEl("trSelect").textContent=n&&n===count?"取消全選":`全選差異（${count} 筆）`;
  trEl("trApply").disabled=busy||!n;
  trEl("trApply").textContent=s.applying?(s.applyTotal?`更新中（${s.applyDone||0} / ${s.applyTotal}）`:"更新中…"):`確認更新（${n} 筆）`;
}
function trDraw(){
  const s=trView, hist=s===trHistory, busy=s.running||s.applying;
  const ready=s.items.filter(trReady).length, failed=s.items.filter(x=>x.error).length;
  const done=s.items.filter(x=>x.done).length, more=s.scan&&s.offset<s.total;
  trEl("trTitle").textContent=hist?"重新識別稅單":"重傳稅單差異";
  trEl("trSettings").hidden=!hist;
  trEl("trHelp").textContent=(trEl("trScope").value==="year"?"全部稅單包含所有頁，不受搜尋條件限制。":"只比對目前表格中的稅單。")+
    (trEl("trMode").value==="name"?"依統編查「01 公司」，無需下載 PDF。":"逐份讀取已歸檔的 PDF，可暫停後繼續。");
  trEl("trStart").disabled=trEl("trMode").disabled=trEl("trScope").disabled=busy;
  trEl("trStart").textContent=s.running?"比對中…":s.scan?"重新比對":"開始比對";
  trEl("trClose").disabled=s.applying;
  trEl("trPause").hidden=!s.running&&!more;
  trEl("trPause").disabled=s.applying||(s.running&&s.pause);
  trEl("trPause").textContent=s.running?(s.pause?"暫停中…":"暫停"):"繼續比對";
  trEl("trSummary").textContent=(hist?(s.scan?`已比對 ${s.offset} / ${s.total} 筆　·　一致 ${s.offset-s.items.length} 筆　·　`:s.running?"正在讀取稅單清單…":"選擇範圍後開始比對"):"")+
    (hist&&!s.scan?"":`待確認 ${ready} 筆　·　需核對 ${failed} 筆　·　已更新 ${done} 筆`);
  trEl("trProgress").hidden=!s.running&&!s.applying&&!more;
  if(s.applying){
    trEl("trProgress").max=s.applyTotal||1;
    trEl("trProgress").value=s.applyDone||0;
  }else{
    trEl("trProgress").max=s.total||1;
    if(s.scan)trEl("trProgress").value=s.offset;else trEl("trProgress").removeAttribute("value");
  }
  trEl("trInfo").textContent=s.info;
  trEl("trList").hidden=!s.items.length;
  const size=40, pages=Math.max(1,Math.ceil(s.items.length/size));
  trEl("trPages").hidden=pages===1;
  trEl("trPrev").disabled=s.page===0;
  trEl("trNext").disabled=s.page+1>=pages;
  trEl("trPage").textContent=`${s.page+1} / ${pages}`;
  trEl("trRows").innerHTML=s.items.slice(s.page*size,(s.page+1)*size).map((x,i)=>{
    const changes=x.changes||[], note=x.error||x.note||"";
    const span=Math.max(1,changes.length)+(note&&changes.length?1:0);
    const check=trReady(x)?`<input type="checkbox" data-tr="${i+s.page*size}" aria-label="選取 ${esc(x.no)}" ${s.selected.has(x.ticket)?"checked":""} ${busy?"disabled":""}>`:"";
    const id=`<td rowspan="${span}" style="text-align:center">${check}</td><td rowspan="${span}" class="tr-id">${esc(x.no||"無稅單號碼")}<small>${esc(x.code||"無統編")}</small><small>${esc(x.file)}</small>${x.done?'<span class="tag g">已更新</span>':""}</td>`;
    return changes.map((c,j)=>`<tr>${j?"":id}<td>${esc(c.field)}</td><td>${esc(c.old||"（空白）")}</td><td class="tr-new">${esc(c.new)}</td></tr>`).join("")+
      (note?`<tr>${changes.length?"":id}<td colspan="3" class="tr-error">${esc(note)}</td></tr>`:"");
  }).join("");
  trControls();
}
async function trRequest(data){
  const r=await api("/api/tax-review","POST",data);
  if(!r.ok)throw new Error(r.error==="not found"?"請先重新啟動工作台後端":r.error||"稅單比對失敗");
  return r;
}
async function trScan(resume){
  if(trHistory.running||trHistory.applying)return;
  if(!resume){
    const ids=TAX.map(r=>r._rid).filter(Boolean);
    if(trEl("trScope").value==="page"&&!ids.length){trHistory.info="當頁沒有可比對的稅單";trDraw();return;}
    trView=trHistory=trNew();
    if(trEl("trScope").value==="page")trHistory.pageIds=JSON.stringify(ids);
  }
  const s=trHistory;
  s.running=true;s.pause=false;s.info="比對期間不會寫入資料庫。關閉視窗會在本批完成後暫停。";trDraw();
  try{
    if(!resume){
      const d=await trRequest({action:"start",scope:trEl("trScope").value,
        ids:TAX.map(r=>r._rid),mode:trEl("trMode").value});
      s.total=d.total;s.scan=d.scan;
    }
    while(!s.pause&&s.offset<s.total){
      if(trView===s)trDraw();
      const d=await trRequest({action:"step",scan:s.scan,offset:s.offset});
      if(d.offset<=s.offset)throw new Error("比對進度異常，請重新比對");
      s.items.push(...d.items);s.offset=d.offset;
    }
    s.info=s.offset<s.total?"已暫停，可繼續比對。":s.items.length?"未勾選的稅單會保留原值。":"比對完成，沒有需要更新的資料。";
  }catch(e){s.info=e.message;}
  finally{s.running=false;if(trView===s)trDraw();}
}
async function trApply(){
  const s=trView;
  if(s.applying||s.running||!s.selected.size)return;
  const tickets=[...s.selected];
  const byTicket=new Map(s.items.filter(x=>x.ticket).map(x=>[x.ticket,x]));
  const chunkSize=100;
  let updatedTotal=0, processed=0;
  const nextSel=new Set(tickets);
  s.applying=true;s.applyTotal=tickets.length;s.applyDone=0;
  s.info=`正在更新勾選的稅單：0 / ${tickets.length} 筆（0%）…`;trDraw();
  try{
    for(let pos=0;pos<tickets.length;pos+=chunkSize){
      const chunk=tickets.slice(pos,pos+chunkSize);
      const d=await trRequest({action:"apply",confirmed:true,tickets:chunk});
      const retryable=new Set(d.retryable||[]);
      updatedTotal+=(d.updated||0);
      for(const tk of chunk){
        const x=byTicket.get(tk);
        if(!x)continue;
        if(d.results[tk]===""){x.done=true;x.note="";nextSel.delete(tk);}
        else if(retryable.has(tk)){x.note=d.results[tk]||"尚未送出，可直接重試";}
        else{x.note="";x.error=d.results[tk]||"結果未確認，請重新比對";nextSel.delete(tk);}
      }
      processed+=chunk.length;
      s.applyDone=processed;
      const pct=Math.round((processed/tickets.length)*100);
      s.info=`正在更新勾選的稅單：${processed} / ${tickets.length} 筆（${pct}%）…`;
      if(trView===s)trDraw();
      if(retryable.size)break;
    }
    s.selected=nextSel;
    const remain=nextSel.size;
    s.info=`已更新 ${updatedTotal} 筆，未確認或未更新 ${tickets.length-updatedTotal} 筆`+(remain?`（其中 ${remain} 筆尚未送出，可直接再按「確認更新」重試）。`:"。");
    try{for(const key of Object.keys(localStorage))if(key.startsWith(_CK+"tax:"))localStorage.removeItem(key);}catch(_){}
    await loadTax(true);
    if(document.querySelector("#v-taxstat.on"))await loadTaxStat(true);
  }catch(e){
    s.selected=nextSel;
    s.info=e.message+"，請先核對原資料再重試。";
  }
  finally{s.applying=false;s.applyDone=0;s.applyTotal=0;trBadge();if(trView===s)trDraw();}
}
trEl("taxRecheck").onclick=()=>trOpen(trHistory);
trEl("upTaxReview").onclick=()=>trOpen(trUploads);
trEl("trStart").onclick=()=>trScan(false);
trEl("trPause").onclick=()=>{if(trHistory.running){trHistory.pause=true;trDraw();}else trScan(true);};
trEl("trScope").onchange=trEl("trMode").onchange=()=>{trView=trHistory=trNew();trDraw();};
trEl("trClose").onclick=()=>trEl("taxReview").close();
trEl("taxReview").oncancel=e=>{if(trView.applying)e.preventDefault();};
trEl("taxReview").onclose=()=>{if(trView.running)trView.pause=true;};
trEl("trPrev").onclick=()=>{trView.page--;trDraw();trEl("trList").scrollTop=0;};
trEl("trNext").onclick=()=>{trView.page++;trDraw();trEl("trList").scrollTop=0;};
trEl("trRows").onchange=e=>{
  const item=trView.items[Number(e.target.dataset.tr)];
  if(!item||!trReady(item))return;
  if(e.target.checked)trView.selected.add(item.ticket);else trView.selected.delete(item.ticket);
  trControls();
};
trEl("trAll").onchange=trEl("trSelect").onclick=()=>{
  const values=trView.items.filter(trReady).map(x=>x.ticket);
  trView.selected=new Set(trView.selected.size===values.length?[]:values);trDraw();
};
trEl("trApply").onclick=trApply;


const _taxRefresh=document.getElementById("taxRefresh");
if(_taxRefresh)_taxRefresh.onclick=()=>withBtnLock("taxRefresh",()=>loadTax(true),"載入中…");

/* ---------- 稅費統計（公司×月交叉表） ---------- */
let TS_METRIC="total";
const TS_LABEL={total:"稅費合計",base:"營業稅稅基",vat:"營業稅"};

/* 年度篩選：rows 已是「公司×月」聚合列，筆數小，前端過濾即可即時切換 */
let TS_YEAR="";
let TS_YEAR_INIT=false;
function fillTaxYears(){
  const sel=document.getElementById("tsYear");
  if(!sel)return;
  const rows=(TS_DATA&&TS_DATA.rows)||[];
  const ys=[...new Set(rows.map(r=>String(r.ym||"").slice(0,4))
                              .filter(y=>/^\d{4}$/.test(y)))].sort().reverse();
  sel.innerHTML='<option value="">全部年度</option>'
    +ys.map(y=>`<option value="${y}">${y} 年</option>`).join("");
  if(!TS_YEAR_INIT){
    // 首次載入預設最新年度：交叉表只有 12 個月欄，跨年同月相加會失真
    TS_YEAR=ys.length?ys[0]:"";
    TS_YEAR_INIT=true;
  }else if(TS_YEAR&&!ys.includes(TS_YEAR)){
    TS_YEAR=ys.length?ys[0]:"";   // 資料更新後該年度消失，退回最新年度
  }
  sel.value=TS_YEAR;
  const info=document.getElementById("tsYearInfo");
  if(info)info.textContent=ys.length>1?`共 ${ys.length} 個年度：${ys.join("、")}`:"";
}

/* 稅費統計：資料由 /api/tax/stat 透過 PostgreSQL SQL GROUP BY 聚合 */
let TS_DATA=null;
async function loadTaxStat(force){
  try{
    const r=await fetch(API_BASE+"/api/tax/stat"+(force?"?force=1":""),{cache:"no-store"});
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    TS_DATA=d;
    fillTaxYears();
    renderTaxStat();
  }catch(e){
    document.getElementById("tsCount").textContent="載入失敗："+e.message;
  }
}

function renderTaxStat(){
  const head=document.getElementById("tsHead");
  const body=document.getElementById("tsBody");
  const yrTxt=TS_YEAR?`${TS_YEAR} 年`:"全部年度";
  document.getElementById("tsTitle").textContent=(TS_LABEL[TS_METRIC]||"稅費合計")+" · "+yrTxt;

  // 年度篩選：ym 形如 "2025-04"，取前 4 碼
  const rowsAll=(TS_DATA&&TS_DATA.rows)||[];
  const rows0=TS_YEAR?rowsAll.filter(r=>String(r.ym||"").slice(0,4)===TS_YEAR):rowsAll;
  // 上方三張指標卡採用與全站統一的 kpiCard 金額樣式，點擊可切換下方表格指標
  const tsKpisEl=document.getElementById("tsKpis");
  if(tsKpisEl){
    const sTot=rows0.reduce((a,r)=>a+(Number(r.total)||0),0);
    const sBase=rows0.reduce((a,r)=>a+(Number(r.base)||0),0);
    const sVat=rows0.reduce((a,r)=>a+(Number(r.vat)||0),0);
    const has=rows0.length>0;
    const cards=[
      {m:"total",ttl:"稅費合計",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.coin,vc:"var(--brand-deep)",val:kpiVal(sTot,has),pc:"p",pill:yrTxt,side:"各月稅費合計總金額（點擊切換）"},
      {m:"base",ttl:"營業稅稅基",c:"#0891B2",s:"#E6F7FA",ic:KIC.turn,vc:"var(--ink)",val:kpiVal(sBase,has),pc:"b",pill:yrTxt,side:"各月營業稅稅基總金額（點擊切換）"},
      {m:"vat",ttl:"營業稅",c:"#F79009",s:"#FFF6E5",ic:KIC.act,vc:"var(--orange-ink)",val:kpiVal(sVat,has),pc:"w",pill:yrTxt,side:"各月營業稅總金額（點擊切換）"},
    ];
    tsKpisEl.innerHTML=cards.map(o=>`<div class="kpi${TS_METRIC===o.m?" on":""}" data-metric="${o.m}">
      <div class="ktop"><span class="kic" style="--c:${o.c};--s:${o.s}">${o.ic}</span><span class="kttl">${o.ttl}</span></div>
      <div class="kval num" style="color:${o.vc}">${o.val}</div>
      <div class="kfoot"><span class="tag ${o.pc}">${o.pill}</span></div>
      <div class="kside">${o.side}</div>
    </div>`).join("");
  }
  if(!rows0.length){
    head.innerHTML="";
    body.innerHTML=`<tr><td style="text-align:center;color:var(--ink3);padding:24px">${TS_YEAR?TS_YEAR+" 年尚無資料":"尚無資料"}</td></tr>`;
    document.getElementById("tsCount").textContent="0 筆";
    pgSlice("ts",[]);
    return;
  }
  // rows 是「公司 × 月」的聚合列，這裡組交叉表
  // 分組鍵仍為「統編＋名稱」（後端 data-query 已按此分組，與 Excel 一致）
  const months=Array.from({length:12},(_,i)=>i+1);
  const map=new Map();
  rows0.forEach(r=>{
    const key=(r.tid||"")+"||"+(r.nm||"");
    if(!map.has(key))map.set(key,{id:r.tid||"(未填統編)",name:r.nm||"",m:new Array(12).fill(0),sum:0,n:0});
    const row=map.get(key);
    const mo=parseInt(String(r.ym||"").slice(5,7),10);
    const val=Number(r[TS_METRIC])||0;
    if(mo>=1&&mo<=12)row.m[mo-1]+=val;
    row.sum+=val;
    row.n+=Number(r.cnt)||0;
  });

  head.innerHTML="<tr><th>統一編號</th><th>納稅義務人</th>"
    + months.map(m=>`<th class="num">${m}月</th>`).join("")
    + '<th class="num">合計</th><th class="num">筆數</th></tr>';

  const rows=[...map.entries()].sort((a,b)=>b[1].sum-a[1].sum);
  let totN=0;
  rows.forEach(([,r])=>{ totN+=r.n; });
  const {part:rowsPage}=pgSlice("ts",rows,{unit:"家公司"});
  body.innerHTML=rowsPage.map(([,r])=>{
    return `<tr>
      <td style="font-family:var(--font-mono,monospace);font-size:12px">${esc(r.id)}</td>
      <td class="ell" title="${esc(r.name)}">${esc(r.name)||"—"}</td>
      ${r.m.map(v=>`<td class="num">${v?fmtTax(v):"—"}</td>`).join("")}
      <td class="num"><b>${fmtTax(r.sum)}</b></td>
      <td class="num">${r.n}</td>
    </tr>`;
  }).join("");

  const nrec=(!TS_YEAR&&TS_DATA.record_total!=null)?` · 全表 ${TS_DATA.record_total} 張`:"";
  document.getElementById("tsCount").textContent=`${rows.length} 家公司 · ${totN} 張稅單${nrec}`;
}

const _tsKpis=document.getElementById("tsKpis");
if(_tsKpis)_tsKpis.onclick=e=>{
  const card=e.target.closest("[data-metric]");
  if(!card)return;
  TS_METRIC=card.dataset.metric;
  pgState("ts").page=0;
  renderTaxStat();
};
pgBind("ts",renderTaxStat);
const _taxstatRefresh=document.getElementById("taxstatRefresh");
if(_taxstatRefresh)_taxstatRefresh.onclick=()=>withBtnLock("taxstatRefresh",()=>loadTaxStat(true),"載入中…");
document.getElementById("tsYear").onchange=e=>{TS_YEAR=e.target.value;renderTaxStat();};

/* ---------- 稅單查詢 ---------- */
let TQ_ROWS=[], TQ_ID="";
async function runTaxQuery(){
  const id=document.getElementById("tqId").value;
  const f=document.getElementById("tqFrom").value;
  const t=document.getElementById("tqTo").value;
  const qs=[];
  if(id)qs.push("tax_id="+encodeURIComponent(id));
  if(f)qs.push("from="+f);
  if(t)qs.push("to="+t);
  const body=document.getElementById("tqBody");
  document.getElementById("tqCount").textContent="查詢中…";
  pgState("tq").page=0;
  let rows=[];
  try{
    const r=await fetch(API_BASE+"/api/tax/query"+(qs.length?"?"+qs.join("&"):""),{cache:"no-store"});
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    rows=d.items||[];
  }catch(e){
    TQ_ROWS=[];
    body.innerHTML='<tr><td colspan="11" style="text-align:center;color:var(--up);padding:24px">查詢失敗：'+esc(e.message)+'</td></tr>';
    document.getElementById("tqCount").textContent="查詢失敗";
    pgSlice("tq",[]);
    return;
  }
  TQ_ROWS=rows; TQ_ID=id;
  renderTaxQuery();
}
function renderTaxQuery(){
  const rows=TQ_ROWS, id=TQ_ID;
  const body=document.getElementById("tqBody");
  if(!rows.length){
    body.innerHTML='<tr><td colspan="11" style="text-align:center;color:var(--ink3);padding:24px">沒有符合條件的稅單</td></tr>';
    document.getElementById("tqCount").textContent="查詢結果 0 筆";
    document.getElementById("tqHit").textContent="0 筆";
    pgSlice("tq",[]);
    return;
  }
  const sum=(k)=>rows.reduce((a,b)=>a+(Number(b[k])||0),0);
  const {part}=pgSlice("tq",rows);
  body.innerHTML=part.map(x=>`<tr data-tq="${esc(x._rid||'')}">
      <td style="font-family:var(--font-mono,monospace);font-size:12px">${esc(x.no)||'—'}</td>
      <td>${esc(x.tax_id)||'—'}</td>
      <td class="ell" title="${esc(x.name||'')}">${esc(x.name||'')||'—'}</td>
      <td>${esc(x.date)||'—'}</td>
      <td>${esc(x.bl)||'—'}</td>
      <td>${esc(x.carrier)||'—'}</td>
      <td class="num">${fmtTax(x.it)}</td>
      <td class="num">${fmtTax(x.pf)}</td>
      <td class="num">${fmtTax(x.vat)}</td>
      <td class="num">${fmtTax(x.total)}</td>
      <td class="num">${fmtTax(x.base)}</td>
    </tr>`).join("")
  + `<tr style="font-weight:500;background:var(--hover)">
      <td colspan="6">合計 ${rows.length} 筆</td>
      <td class="num">${fmtTax(sum('it'))}</td>
      <td class="num">${fmtTax(sum('pf'))}</td>
      <td class="num">${fmtTax(sum('vat'))}</td>
      <td class="num">${fmtTax(sum('total'))}</td>
      <td class="num">${fmtTax(sum('base'))}</td>
    </tr>`;
  body.querySelectorAll("tr[data-tq]").forEach(tr=>{
    if(tr.dataset.tq)tr.onclick=()=>{
      const item=TQ_ROWS.find(x=>x._rid===tr.dataset.tq);
      if(item)showTaxDetail(item._rid,item);
    };
  });
  document.getElementById("tqCount").textContent=
    `查詢結果 ${rows.length} 筆 · ${id?("統編 "+id):"全部統編"}`;
  document.getElementById("tqHit").textContent=`${rows.length} 筆`;
}

function exportTaxQueryCsv(){
  if(!TQ_ROWS.length){toast("請先執行查詢，有結果後再匯出",true);return;}
  const q=v=>'"'+String(v==null?"":v).replace(/"/g,'""')+'"';
  const hdr=["稅單號碼","統一編號","納稅義務人","進口貨物日期","進口年月","提裝貨單號","快遞業者","進口稅","推廣貿易服務費","營業稅","稅費合計","營業稅稅基","檢核結果"];
  const lines=[hdr.map(q).join(",")];
  TQ_ROWS.forEach(x=>lines.push([x.no,x.tax_id,x.name,x.date,x.ym,x.bl,x.carrier,x.it,x.pf,x.vat,x.total,x.base,x.result].map(q).join(",")));
  const blob=new Blob(["\uFEFF"+lines.join("\r\n")],{type:"text/csv;charset=utf-8"});
  const a=document.createElement("a");a.href=URL.createObjectURL(blob);
  a.download=`海關稅單查詢_${TQ_ID||"全部統編"}.csv`;
  document.body.appendChild(a);a.click();
  setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove();},500);
  toast(`已匯出 ${TQ_ROWS.length} 筆稅單 CSV`);
}

document.getElementById("tqRun").onclick=runTaxQuery;
const _tqExport=document.getElementById("tqExport");
if(_tqExport)_tqExport.onclick=exportTaxQueryCsv;
pgBind("tq",renderTaxQuery,{noAutoReset:true});
document.getElementById("tqClear").onclick=()=>{
  ["tqId","tqFrom","tqTo"].forEach(i=>document.getElementById(i).value="");
  TQ_ROWS=[];
  document.getElementById("tqBody").innerHTML="";
  document.getElementById("tqCount").textContent="尚未查詢";
  document.getElementById("tqHit").textContent="";
  pgSlice("tq",[]);
};
let txTimer=null;
document.getElementById("txQ").oninput=()=>{
  clearTimeout(txTimer);
  txTimer=setTimeout(()=>loadTax(false,0),350);   // 輸入停頓後才查，避免每鍵都跑
};
const _txYm=document.getElementById("txYm");
if(_txYm)_txYm.onchange=()=>loadTax(false,0);
document.getElementById("txStat").onchange=()=>loadTax(false,0);
document.getElementById("txPrev").onclick=()=>loadTax(false,Math.max(0,TX_PAGE.offset-TX_PAGE.limit));
document.getElementById("txNext").onclick=()=>loadTax(false,TX_PAGE.offset+TX_PAGE.limit);
document.getElementById("txSize").value=String(TX_PAGE.limit);
document.getElementById("txSize").onchange=e=>{TX_PAGE.limit=Number(e.target.value)||20;loadTax(false,0);};
document.getElementById("txReset").onclick=()=>{
  document.getElementById("txQ").value="";
  if(_txYm)_txYm.value="";
  document.getElementById("txStat").value="";
  loadTax(false,0);
};
