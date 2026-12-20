/* ---------- 資料（取自 Lark Base v3.0 實際內容的代表性樣本） ---------- */
let COMPANY=[];  // 由 loadDimensions() 從 Lark Base 載入

let PERSON=[];  // 由 loadDimensions() 從 Lark Base 載入

let BANK=[];  // 由 loadDimensions() 從 Lark Base 載入

let PHONE=[];  // 由 loadDimensions() 從 Lark Base 載入

let SHOP=[];   // 由 loadDimensions() 從 Lark Base 載入（05 賣場 171 筆）

/* ---------- 工具 ---------- */
const _fmtInt=n=>Math.round(Number(n||0)).toLocaleString("en-US");
const fmt=n=>n===null||n===undefined||n===""?"—":"NT$ "+_fmtInt(n);
const fmt0=n=>n===0?"—":_fmtInt(n);
const B='<span class="blank">空白</span>';
const v=x=>x===""||x===null||x===undefined?B:esc(x);
const esc=s=>String(s==null?"":s).replace(/[&<>'"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

function relBtn(kind,arr){
  if(!arr||!arr.length)return '<span class="relbtn none">無</span>';
  if(arr.length===1){
    const label=typeof arr[0]==="string"?arr[0]:(arr[0].num||arr[0].id||arr[0].holder);
    return `<button class="relbtn" data-rel="${kind}" data-val="${esc(label)}">${esc(label)}</button>`;
  }
  return `<button class="relbtn" data-rel="${kind}" data-val="__ALL__" data-idx="${arr.length}">${arr.length} 個 ▾</button>`;
}

/* 關聯檢視：點按鈕展開清單 */
function showRel(kind,val,srcLabel){
  let title="",rows=[],cap="";
  if(kind==="shop"){
    title="關聯賣場";
    const list=val==="__ALL__"?findRelShops(srcLabel):[val];
    cap=`共 ${list.length} 個賣場`;
    rows=list.map(s=>{
      const o=SHOP.find(x=>x.acct===s);
      const rt=o?`${o.no?o.no+" · ":""}${o.stat||"未填狀態"} · ${o.full?"五維齊全":o.dim}`:"賣場主檔查無此賣場";
      return `<div class="rel-row"><div class="rm">
        <div class="mono">${esc(s)}</div>
        <div class="rt">${esc(rt)}</div>
      </div>${o&&o.full?'<span class="tag g">齊全</span>':'<span class="tag w">待補</span>'}</div>`;
    });
  }else if(kind==="bank"){
    title="關聯銀行帳戶";
    const b=BANK.find(x=>x.id===val||x.holder===val);
    cap=b?`${b.bank} · ${b.holder}`:"";
    if(b)rows=[`<div class="rel-row"><div class="rm">
      <div class="mono">${esc(b.acct||"（帳號待補）")}</div>
      <div class="rt">${esc(b.bank)}（${esc(b.code)}）· 戶名 ${esc(b.holder)} · ${esc(b.type||"類別未填")}</div>
    </div><span class="tag n">${esc(b.comp||"—")}</span></div>`];
  }else if(kind==="phone"){
    title="關聯門號";
    const p=PHONE.find(x=>x.num===val);
    cap=p?`${p.name} · ${p.tel}`:"";
    if(p)rows=[`<div class="rel-row"><div class="rm">
      <div class="mono">${esc(p.num)}</div>
      <div class="rt">${esc(p.tel)} · ${esc(p.type)} · ${esc(p.mode)}${p.fee?" · 月租 "+esc(p.fee):""}</div>
    </div><span class="tag ${p.stat==="使用中"?"g":"r"}">${esc(p.stat)}</span></div>`];
  }else if(kind==="comp"){
    title="所屬公司";
    const c=COMPANY.find(x=>val.startsWith(x.id));
    cap=c?`${c.id} ${c.name}`:val;
    if(c)rows=[`<div class="rel-row"><div class="rm">
      <div>${esc(c.name)}</div>
      <div class="rt">${esc(c.type||"類別未填")} · 統編 ${esc(c.tax||"未填")} · 負責人 ${esc(c.boss||"未填")}</div>
    </div><span class="tag ${c.stat==="YES"?"g":c.stat?"w":"n"}">${esc(c.stat||"狀態未填")}</span></div>`];
  }
  openDrawer(title,srcLabel||"",`<div class="rel-cap">${esc(cap)}</div><div class="rel-list">${rows.join("")}</div>`,null);
}
function findRelShops(srcLabel){
  const c=COMPANY.find(x=>x.id===srcLabel||x.name===srcLabel);
  if(c)return c.shops||[];
  const b=BANK.find(x=>x.id===srcLabel||x.holder===srcLabel);
  if(b)return b.shops||[];
  const p=PHONE.find(x=>x.num===srcLabel||x.name===srcLabel);
  if(p)return p.shops||[];
  const pe=PERSON.find(x=>x.id===srcLabel||x.name===srcLabel);
  if(pe)return [...(pe.shopsOp||[]),...(pe.shopsSales||[])];
  return [];
}

let toastT=null;
function toast(msg,err){
  const t=document.getElementById("toast");
  t.textContent=msg;t.className="toast on"+(err?" err":"");
  clearTimeout(toastT);toastT=setTimeout(()=>t.className="toast",2600);
}

/* ---------- 統一分頁器（← 上一頁｜第 X / Y 頁｜下一頁 →｜每頁 N 筆｜顯示第 a–b 筆，共 N 筆） ---------- */
const PGS={};
function pgState(key,def){
  if(!PGS[key])PGS[key]={page:0,size:def||20};
  return PGS[key];
}
function pgRender(key,o){
  const g=id=>document.getElementById(key+id);
  const pg=g("Page"),rg=g("Range"),pv=g("Prev"),nx=g("Next");
  if(pg)pg.textContent=o.total?(o.pages?`第 ${o.page+1} / ${o.pages} 頁`:`第 ${o.page+1} 頁`):"—";
  if(rg)rg.textContent=o.total
    ?`顯示第 ${o.start+1}–${o.start+o.shown} 筆，共 ${o.total} ${o.unit||"筆"}${o.extra||""}`
    :(o.emptyText||"共 0 筆");
  if(pv)pv.disabled=o.prevDisabled!==undefined?o.prevDisabled:(!o.total||o.page<=0);
  if(nx)nx.disabled=o.nextDisabled!==undefined?o.nextDisabled:(!o.total||o.page>=(o.pages||1)-1);
}
/* 用 PGS[key] 對陣列做前端分頁，回傳當頁資料 */
function pgSlice(key,rows,extra){
  const st=pgState(key);
  const total=rows.length, pages=Math.max(1,Math.ceil(total/st.size));
  if(st.page>pages-1)st.page=pages-1;
  if(st.page<0)st.page=0;
  const start=st.page*st.size, part=rows.slice(start,start+st.size);
  pgRender(key,Object.assign({start,shown:part.length,total,page:st.page,pages},extra||{}));
  return {part,start};
}
/* 綁定上一頁／下一頁／每頁筆數；篩選條件（input/change/清除）一改就回第 1 頁 */
function pgBind(key,render,opt){
  const o=opt||{};
  const st=o.state||pgState(key);
  const g=id=>document.getElementById(key+id);
  const pv=g("Prev"),nx=g("Next"),sz=g("Size");
  if(pv)pv.onclick=()=>{ if(o.prev)return o.prev(); st.page--; render(); };
  if(nx)nx.onclick=()=>{ if(o.next)return o.next(); st.page++; render(); };
  if(sz){
    sz.value=String(st.size||20);
    sz.onchange=e=>{ st.size=Number(e.target.value)||20; st.page=0; if(o.size)return o.size(); render(); };
  }
  const pager=g("Pager");
  const scope=o.scope||(pager&&pager.closest(".card"));
  if(scope&&!o.noAutoReset){
    const reset=e=>{
      if(pager&&pager.contains(e.target))return;
      if(e.type==="click"&&!(e.target.closest&&e.target.closest(".reset")))return;
      st.page=0;
    };
    ["input","change","click"].forEach(t=>scope.addEventListener(t,reset,true));
  }
}

/* ---------- 表格渲染（維度表共用分頁） ---------- */
function makeTable(key,rows,renderRow,emptyId,tbId){
  const st=state[key];
  const size=st.size||20;
  const pages=Math.max(1,Math.ceil(rows.length/size));
  if(st.page>pages-1)st.page=pages-1;
  if(st.page<0)st.page=0;
  const start=st.page*size,part=rows.slice(start,start+size);
  document.getElementById(tbId).innerHTML=part.map(renderRow).join("");
  document.getElementById(emptyId).style.display=rows.length?"none":"block";
  pgRender(key,{start,shown:part.length,total:rows.length,page:st.page,pages});
  const cnt=document.getElementById(key+"Count");
  if(cnt)cnt.textContent=`符合 ${rows.length} 筆`;
}
function bindPager(key,getRows){
  pgBind(key,getRows,{state:state[key]});
}
const state={co:{page:0,size:20},pe:{page:0,size:20},bk:{page:0,size:20},ph:{page:0,size:20},sh:{page:0,size:20}};
/* ---------- Lark Base 即時同步 ---------- */
const API_BASE=(()=>{
  // 1) URL 參數 ?api=（僅允許本機 loopback HTTP 位址，防外部導流）  2) 預設同源或 127.0.0.1:8766
  const q=new URLSearchParams(location.search).get("api");
  if(q){
    try{
      const u=new URL(q);
      if(u.protocol==="http:"&&["127.0.0.1","localhost","[::1]"].includes(u.hostname))
        return u.origin;
    }catch(_){}
  }
  return (location.protocol==="http:"||location.protocol==="https:")?location.origin:"http://127.0.0.1:8766";
})();
/* ---------- 本機快取（stale-while-revalidate） ----------
   從 Lark 冷取一次要 4~8 秒（lark-cli 每次呼叫都會起一個 node 進程）。
   做法：開頁先用手上這份資料立即出畫面，再由網路請求覆蓋掉。
   只快取 ok 的回應；格式壞掉就當作沒有，不影響功能。 */
let _ACTIVE_BASE="default";
let _ACTIVE_YEAR="";
let _BASES=[];
let _CK="wb_pg_v1_default_";
const _CK_TTL=24*3600*1000;
const _CK_DETAIL_MAX=25;
function _pruneDetailCache(maxKeep){
  try{
    const list=[];
    for(let i=0;i<localStorage.length;i++){
      const k=localStorage.key(i);
      if(!k||(!k.startsWith(_CK+"income-report:")&&!k.startsWith(_CK+"wallet-detail:")))continue;
      let ts=0;
      try{ ts=(JSON.parse(localStorage.getItem(k)||"{}")).t||0; }catch(_){}
      list.push({k,ts});
    }
    if(list.length<=maxKeep)return;
    list.sort((a,b)=>a.ts-b.ts);
    for(let i=0;i<list.length-maxKeep;i++) localStorage.removeItem(list[i].k);
  }catch(_){}
}
function cacheLoad(key){
  try{
    const raw=localStorage.getItem(_CK+key);
    if(!raw)return null;
    const o=JSON.parse(raw);
    if(!o||!o.d||!o.d.ok)return null;
    if(o.t&&(Date.now()-o.t>_CK_TTL)){
      try{localStorage.removeItem(_CK+key);}catch(_){}
      return null;
    }
    return o.d;
  }catch(e){return null;}
}
function cacheSave(key,d){
  if(!d||!d.ok)return;
  const val=JSON.stringify({t:Date.now(),d:d});
  const isDetail=key.startsWith("income-report:")||key.startsWith("wallet-detail:");
  if(isDetail)_pruneDetailCache(_CK_DETAIL_MAX-1);
  try{
    localStorage.setItem(_CK+key,val);
  }catch(e){
    _pruneDetailCache(0);
    try{localStorage.setItem(_CK+key,val);}catch(_){}
  }
}

async function api(path,method,body){
  const opt={method:method||"GET",headers:{"Content-Type":"application/json"}};
  if(body)opt.body=JSON.stringify(body);
  const r=await fetch(API_BASE+path,opt);
  return await r.json();
}

async function writeRecord(tableKey,mode,record,rid){
  try{
    const body={table:tableKey,mode:mode,record:record};
    if(rid)body.record_id=rid;
    const r=await api("/api/write","POST",body);
    if(!r.ok)throw new Error(r.error||"寫入失敗");
    toast("已寫入 PostgreSQL");
    return r;
  }catch(e){
    toast("寫入資料庫失敗："+e.message,true);
    return null;
  }
}

function go(v){
  document.querySelectorAll(".nav").forEach(x=>{x.classList.remove("on");x.removeAttribute("aria-current");});
  const b=document.querySelector(`.nav[data-view="${v}"]`);
  if(b){
    b.classList.add("on");
    b.setAttribute("aria-current","page");
    const grp=document.getElementById("crumbGroup");
    const pg=document.getElementById("crumbPage");
    if(grp)grp.textContent=b.dataset.group||"工作台";
    if(pg)pg.textContent=(b.querySelector(".nav-t")?.textContent||b.title||b.textContent||"").trim();
  }
  document.querySelectorAll(".view").forEach(x=>x.classList.remove("on"));
  const target=document.getElementById("v-"+v);
  if(target)target.classList.add("on");
  document.body.classList.remove("side-mobile-open");
  const mp=document.getElementById("mainPane");
  if(mp)mp.scrollTop=0;
  // 切頁先渲染一次 KPI（2026-12-11）：否則載入失敗／未完成時 KPI 會整塊空白，
  // 看不出是「沒資料」還是「還沒載入」。空態會顯示「—」與原因。
  try{
    if(v==="tax")renderTaxKpis(TAX);
    if(v==="stl")renderStlKpis();
    if(v==="inc")renderIncKpis(incFiltered());
    if(v==="wlt")renderWltKpis(wltFiltered());
    if(v==="withdraw")renderWdKpis(wdFiltered());
  }catch(e){console.warn("kpi pre-render",e);}
  // 切到稅單相關頁時自動取最新（15 秒快取內不重讀，不會卡）
  if(v==="overview"){renderOverview();if(!OV_BATCH)loadOverviewBatch(false);loadFundAlerts(false);}
  if(v==="tax")loadTax();
  if(v==="taxstat")loadTaxStat();
  if(v==="taxquery")loadTax();
  if(v==="inc")loadIncomeList(false);    // 切頁先走快取（由背景刷新），避免每次重拉全表
  if(v==="wlt")loadWalletList(false);
  if(v==="batch")loadBatchWithdraw(false);
  if(v==="withdraw")loadWithdrawList(false);
  if(v==="expense")loadExpenses(false);
  if(v==="rate")loadRates(false);
  if(v==="gov"){loadGovActiveTab(false);}
}
/* ================================================================
   G v2 · 銀行色塊（名稱「前綴」比對，不是帳號模糊比對）
   回傳 {abbr,color}；24px 圓角磚內放兩字簡稱
   ================================================================ */
const BANK_MAP=[
  ["玉山","玉山","#2C5AC4"],["元大","元大","#5B4BD6"],["華南","華南","#0E7C86"],
  ["第一","第一","#1E7A46"],["彰化","彰銀","#A05A00"],["彰銀","彰銀","#A05A00"],
  ["國泰","國泰","#3B4A6B"],["台新","台新","#B32B36"],["兆豐","兆豐","#C4661F"],
  ["臺灣","臺銀","#B33A3A"],["台灣","臺銀","#B33A3A"],["中華郵政","郵局","#6B7280"]
];
function bankBadge(name){
  const t=String(name||"").trim();
  if(!t)return {abbr:"—",color:"#6B7280"};
  for(let i=0;i<BANK_MAP.length;i++){const[k,abbr,color]=BANK_MAP[i];if(t.indexOf(k)===0)return{abbr,color};}
  for(let i=0;i<BANK_MAP.length;i++){const[k,abbr,color]=BANK_MAP[i];if(t.indexOf(k)>=0)return{abbr,color};}
  return {abbr:"其他",color:"#6B7280"};
}
/* 銀行欄：色塊 + 銀行名 + 代碼/帳號/戶名（v1.0 的 bank 是「銀行-代碼-帳號-戶名」單一字串） */
function bankCell(bank){
  const raw=String(bank||"");
  if(!raw)return '<span class="na-s">—</span>';
  const p=raw.split("-");
  const name=p[0]||raw, rest=p.slice(1).filter(Boolean).join("-");
  const b=bankBadge(name);
  return `<span class="bkt" style="background:${b.color}">${esc(b.abbr)}</span>`
    +`<span class="bank-nm">${esc(name)}</span>`
    +(rest?`<span class="bank-dt">${esc(rest)}</span>`:"");
}
/* 帳號類型標籤（renderBatch 與抽屜共用） */
function typeTagOf(r){
  const t=r.acct_type||"";
  if(r.type_unknown)return `<span class="tag w" title="資料庫查不到帳號類型，暫依 Excel 預設以個人戶計">未設定</span>`;
  if(r.mixed_type)return `<span class="tag w" title="同帳號同年月同時有個人戶與公司戶記錄，已各自依類型加總">混合</span>`;
  return t?`<span class="tag ${t==="公司"?"b":"n"}">${esc(t)}</span>`:`<span class="na-s">—</span>`;
}

/* ================================================================
   KPI 小方塊（共用元件；2026-12-11 由批次提領抽出，供各頁面共用）
   用法：kpiCard({ttl,c,s,ic,vc,val,pc,pill,side})
     c/s  = 圖標磚的字色／底色；ic = KIC 內的圖示；pc = pill 的 tag class
   ================================================================ */
const KIC={
  turn:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.4 10.6 6 6.9l2.4 2.4L13.6 4"/><path d="M10.4 4h3.2v3.2"/></svg>',
  act:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.6v6.2"/><path d="M5.2 6.2 8 9l2.8-2.8"/><path d="M3 12.8h10"/></svg>',
  wd:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-linejoin="round"><rect x="2" y="3.4" width="12" height="9.2" rx="2.2"/><path d="M2 6.4h12"/><path d="M4.6 9.6h2.2"/></svg>',
  rem:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.6"/><path d="M8 4.6V8l2.3 1.5"/></svg>',
  doc:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 1.8h5.2l3.4 3.4v9H4z"/><path d="M9.2 1.8v3.4h3.4"/><path d="M6 8.4h4.4M6 11h4.4"/></svg>',
  coin:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.6"/><path d="M8 4.6v6.8M6.3 6.5h2.7a1.5 1.5 0 0 1 0 3H6.3"/></svg>',
  chk:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M8 1.8 13.4 4v4c0 3-2.3 5.2-5.4 6.2C4.9 13.2 2.6 11 2.6 8V4z"/><path d="M5.8 8.1 7.4 9.7l3-3.2"/></svg>',
  tag:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.4 8.6V3.2h5.4l5.8 5.8-5.4 5.4z"/><circle cx="5.3" cy="5.9" r="1"/></svg>'
};
function kpiNum(n){return _fmtInt(n);}
/* 2026-12-11：無資料時顯示「—」而非 0。
   0 會被讀成「真的是 0」，但實際可能只是沒載入（Lark 授權過期）或篩選為空 → 不製造假精度。 */
function kpiVal(n,has,suffix){return has?kpiNum(n)+(suffix||""):"—";}
function kpiCard(o){
  return `<div class="kpi">
      <div class="ktop"><span class="kic" style="--c:${o.c};--s:${o.s}">${o.ic}</span>
        <span class="kttl">${o.ttl}</span></div>
      <div class="kval num" style="color:${o.vc||"var(--ink)"}">${o.val}</div>
      <div class="kfoot"><span class="tag ${o.pc}">${o.pill}</span></div>
      <div class="kside">${o.side||""}</div>
    </div>`;
}
async function withBtnLock(id,fn,busy){
  const b=document.getElementById(id);
  const txt=b?b.textContent:"";
  if(b){b.disabled=true;b.textContent=busy||"處理中…";}
  try{ return await fn(); }
  finally{ if(b){b.disabled=false;b.textContent=txt;} }
}
function money(v){
  const n=Number(v);
  if(!isFinite(n)) return "—";
  return _fmtInt(n);
}

/* 列表的檢核結果欄：全過顯示一個對勾，已核可原檔差異顯示綠標，否則顯示叉號與失敗項目 */
function ckCell(r){
  if(r.ck_ok===undefined) return '<span class="na-s">—</span>';
  if(r.ck_ack){
    const tip=`已核可（原檔差異）：${r.ack_note||"確認為蝦皮原檔差異"}${r.ack_at?"（"+r.ack_at+"）":""}`;
    return `<span class="tag g" title="${esc(tip)}" style="cursor:help">✓ 已核可（原檔差異）</span>`;
  }
  if(r.ck_ok){
    return `<span title="勾稽全部通過" style="color:var(--down);font-size:15px;font-weight:600">✓</span>`;
  }
  const bad=(r.ck_bad||[]).join("、");
  const tip=(r.ck_agree===false&&r.lark_note)?`未通過：${bad}（公式：${r.lark_note}）`:`未通過：${bad}`;
  return `<span title="${esc(tip)}" style="color:var(--up);font-size:13px;font-weight:600;cursor:help">✗</span>`+
         `<span title="${esc(tip)}" style="font-size:12px;color:var(--up);margin-left:4px">${esc(bad)}</span>`;
}

/* 勾稽檢核：折疊 + 驗算過程（等式／分項／報表值 vs 計算值／差額） */
function renderChecks(checks){
  if(!checks||!checks.length) return "";
  const bad=checks.filter(c=>!c.ok).length;
  const sum=bad
    ? `<span style="color:var(--up)">${bad} 條未通過</span>`
    : `<span style="color:var(--down)">全部通過</span>`;
  const rows=checks.map((c,i)=>{
    const parts=(c.parts||[]).map(p=>`${esc(p.n)} ${fmt0(p.v)}`).join("　＋　");
    const eq=parts?`${parts}　＝　${fmt0(c.calc)}`:`計算值 ${fmt0(c.calc)}`;
    const diff=Math.abs(c.diff)<0.01?"0":fmt0(c.diff);
    return `<div class="ck-row">
      <div class="ck-h"><span class="ck-n">${i+1}</span><b>${esc(c.label)}</b>
        <span class="ck-e">${esc(c.expr||"")}</span>
        <span class="tag ${c.ok?"g":"r"}" style="margin-left:auto">${c.ok?"PASS":"FAIL"}</span></div>
      <div class="ck-b">${eq}</div>
      <div class="ck-f">報表值 ${fmt0(c.lark)}　計算值 ${fmt0(c.calc)}　差額
        <b style="color:${c.ok?"var(--down)":"var(--up)"}">${diff}</b></div>
    </div>`;
  }).join("");
  return `<details class="ck-box"${bad?" open":""}>
    <summary>勾稽檢核 ${checks.length} 條<span class="ck-sum">${sum}</span></summary>
    <div class="ck-list">${rows}</div></details>`;
}

/* 勾稽規則說明卡（頁面層級，折疊） */
function renderRuleCard(title,rules,note){
  const li=rules.map((r,i)=>`<div><b>檢核${i+1}</b>　${esc(r)}</div>`).join("");
  return `<details class="ck-rule"><summary>${esc(title)}</summary>
    <div class="r-list">${li}${note?`<div style="margin-top:6px;color:var(--ink3)">${esc(note)}</div>`:""}</div></details>`;
}

const IS_LOCAL_HOST=(location.protocol==="file:"||["127.0.0.1","localhost","[::1]"].includes(location.hostname));
let SERVER_LOCAL_DESKTOP=IS_LOCAL_HOST;

/* 用本機 Excel 開啟來源檔案（本機桌面走 POST /open-excel；遠端或 NAS/Docker 改由瀏覽器直接下載後開啟） */
async function openInExcel(el){
  const url=el.dataset.open||"";
  if(!url){toast("沒有來源檔案",true);return;}
  if(el.disabled)return;
  if(!SERVER_LOCAL_DESKTOP){
    const p=new URL(url,API_BASE).searchParams;
    p.set("dl","1");
    const a=document.createElement("a");
    a.href=API_BASE+"/att?"+p.toString();
    a.download=p.get("n")||"report.xlsx";
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast("已開始下載報表，請在本機以 Excel 開啟");
    return;
  }
  const label=el.querySelector("span");
  const old=label?label.textContent:"";
  el.disabled=true;
  if(label)label.textContent="開啟中…";
  try{
    const p=new URL(url,API_BASE).searchParams;
    const r=await fetch(API_BASE+"/open-excel",{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({t:p.get("t")||"",r:p.get("r")||"",f:p.get("f")||"",n:p.get("n")||""}),
      cache:"no-store"
    });
    const d=await r.json();
    if(d.ok) toast("已用 Excel 開啟："+(d.file||"").split(/[\\/]/).pop());
    else toast("開啟失敗："+(d.error||"未知"),true);
  }catch(e){ toast("開啟失敗："+e.message,true); }
  finally{ el.disabled=false; if(label)label.textContent=old||"開啟"; }
}

/* 抽屜預取：滑鼠移到列上就先把資料抓好並寫進本機快取。
   進帳／錢包抽屜每筆冷取約 1.5~1.9 秒（表頭 1 次 + 明細三表並行 1 次），
   預取能把「點擊後的等待」提前到「滑過去的那一兩秒」。 */
document.querySelectorAll("[data-go]").forEach(b=>b.onclick=()=>{
  const k=b.dataset.kind;
  if(b.dataset.go==="upload")goUpload(k);else go(b.dataset.go);
});
function _fillSel(id,defLabel,vals){
  const el=document.getElementById(id);
  if(!el)return;
  const cur=el.value;
  el.innerHTML=`<option value="">${esc(defLabel)}</option>`+
    vals.map(v=>`<option value="${esc(v)}">${esc(v)}</option>`).join("");
  if(cur&&vals.includes(cur))el.value=cur;
}
/* ---------- 關聯按鈕事件（委派，優先於列點擊） ---------- */
document.addEventListener("click",e=>{
  const b=e.target.closest(".relbtn");
  if(!b||b.classList.contains("none"))return;
  e.stopPropagation();
  const tr=b.closest("tr");
  let src="";
  if(tr){
    const co=tr.dataset.co,pe=tr.dataset.pe,bk=tr.dataset.bk,ph=tr.dataset.ph;
    if(co)src=co;else if(pe)src=pe;else if(bk)src=bk;else if(ph)src=ph;
  }
  showRel(b.dataset.rel,b.dataset.val,src);
},true);

/* ---------- 抽屜 ---------- */
let saveFn=null,_drSeq=0;
function openDrawer(title,sub,html,onSave){
  _drSeq++;
  document.getElementById("drawer").classList.remove("wide");
  document.getElementById("drTitle").textContent=title;
  document.getElementById("drSub").textContent=sub;
  document.getElementById("drBody").innerHTML=html;
  saveFn=onSave||null;
  document.getElementById("drSave").style.display=onSave?"":"none";
  document.getElementById("drCancel").textContent=onSave?"取消":"關閉";
  document.getElementById("drNote").textContent=onSave?"儲存後會寫入 PostgreSQL":"";
  document.getElementById("mask").classList.add("on");
  document.getElementById("drawer").classList.add("on");
}
function closeDrawer(){_drSeq++;document.getElementById("mask").classList.remove("on");
  document.getElementById("drawer").classList.remove("on");
  const sb=document.getElementById("drSave");if(sb)sb.disabled=false;
  saveFn=null;}
document.getElementById("drX").onclick=closeDrawer;
document.getElementById("drCancel").onclick=closeDrawer;
document.getElementById("mask").onclick=closeDrawer;
document.getElementById("drSave").onclick=async ()=>{
  if(!saveFn)return;
  const b=document.getElementById("drSave"),txt=b.textContent;
  b.disabled=true;b.textContent="儲存中…";
  try{
    const ok=await saveFn();
    if(ok!==false)closeDrawer();
  }finally{
    b.disabled=false;b.textContent=txt;
  }
};
/* 鍵盤可及：Esc 關閉抽屜 */
document.addEventListener("keydown",(e)=>{
  if(e.key==="Escape"&&document.getElementById("drawer").classList.contains("on"))closeDrawer();
});

/* ---------- 導覽與篩選綁定 ---------- */
document.querySelectorAll(".nav[data-view]").forEach(b=>b.onclick=()=>{
  go(b.dataset.view);   // 交給 go() 處理：切換視圖 + 觸發該頁資料載入
});
/* ---------- 多年度 Base 管理與切換 ---------- */
function applyBaseInfo(info){
  if(!info||!info.ok)return;
  if(_ACTIVE_BASE!=="default"&&info.active_base!==_ACTIVE_BASE)trReset();
  _ACTIVE_YEAR=info.active_year||"";
  _ACTIVE_BASE=info.active_base||"default";
  _BASES=info.bases||[];
  _CK="wb_pg_v1_"+_ACTIVE_BASE+"_";
  const sel=document.getElementById("yearSel");
  if(sel){
    sel.innerHTML=_BASES.map(b=>`<option value="${esc(b.year)}" ${b.year===_ACTIVE_YEAR?"selected":""}>${esc(b.label||b.year)}</option>`).join("");
  }
  const foot=document.getElementById("sideBaseInfo");
  if(foot){
    foot.textContent="本地數據庫";
    foot.title=`PostgreSQL (${_ACTIVE_YEAR||""})`;
  }
}

async function loadBases(){
  try{
    const r=await fetch(API_BASE+"/api/bases",{cache:"no-store"});
    const d=await r.json();
    if(d&&d.ok)applyBaseInfo(d);
  }catch(e){console.warn("loadBases",e);}
}

async function switchYear(year){
  if(!year||year===_ACTIVE_YEAR)return;
  const sel=document.getElementById("yearSel");
  if(sel)sel.disabled=true;
  toast(`正在切換至 ${year} 年度 Base…`);
  try{
    const res=await api("/api/bases/switch","POST",{year});
    if(!res.ok)throw new Error(res.error||"切換失敗");
    applyBaseInfo(res);
    // 重置跨頁記憶體狀態，避免殘留舊年度資料
    BATCH=null; OV_BATCH=null; INC_LIST=null; WLT_LIST=null; WD.items=[]; WD.loaded=false;
    EXP.items=[]; EXP.matrix=[]; EXP.loaded=false;
    STL.length=0; STD.length=0; TAX.length=0;
    await syncAll(true);
    loadTax(true);
    loadOverviewBatch(true);
    toast(`已切換至 ${res.active_label||year}（共 ${res.table_count||0} 張表）`);
  }catch(e){
    toast("切換年度失敗："+e.message,true);
    if(sel)sel.value=_ACTIVE_YEAR;
  }finally{
    if(sel)sel.disabled=false;
  }
}

function openAddYearDrawer(){
  const nextYr=String((parseInt(_ACTIVE_YEAR,10)||new Date().getFullYear())+1);
  openDrawer(
    "新增年度帳套",
    "掛載新年度複製出來的 Base，掛載後可隨時於側欄切換年度",
    `<div class="sec">新年度帳套設定（PostgreSQL）</div>
     <div class="form">
       <label>年度代號<span class="req">*</span></label>
       <input id="by_year" value="${esc(nextYr)}" placeholder="例如：2027">
       <label>顯示名稱</label>
       <input id="by_lbl" value="${esc(nextYr)} 年度" placeholder="例：2027 年度">
       <label>立即切換</label>
       <label style="display:flex;align-items:center;gap:8px;cursor:pointer;font-size:13px;color:var(--ink2)">
         <input type="checkbox" id="by_act" style="width:16px;height:16px;margin:0;accent-color:var(--brand)">
         建立完成後立即切換到此年度帳套
       </label>
     </div>
     <div class="wd-ref-box" style="margin-top:12px">
       <b>PostgreSQL 多年度帳套</b>：<br>
       直接建立新年度即可使用，無需設定外部 Base Token，單表無 2 萬筆上限。
     </div>`,
    async ()=>{
      const year=document.getElementById("by_year").value.trim();
      const label=document.getElementById("by_lbl").value.trim();
      const activate=!!document.getElementById("by_act").checked;
      if(!year){toast("請填寫年度代號（例：2027）",true);return false;}
      try{
        const res=await api("/api/bases/add","POST",{year,base_token:year,label,activate});
        if(!res.ok)throw new Error(res.error||"新增失敗");
        applyBaseInfo(res);
        toast(`已建立 ${year} 年度帳套`);
        if(activate){
          BATCH=null; OV_BATCH=null; INC_LIST=null; WLT_LIST=null; WD.items=[]; WD.loaded=false;
    EXP.items=[]; EXP.matrix=[]; EXP.loaded=false;
          await syncAll(true);
          loadTax(true);
          loadOverviewBatch(true);
        }
        return true;
      }catch(e){
        toast("註冊失敗："+e.message,true);
        return false;
      }
    }
  );
}

const _yearSel=document.getElementById("yearSel");
if(_yearSel)_yearSel.onchange=()=>switchYear(_yearSel.value);
const _btnAddYear=document.getElementById("btnAddYear");
if(_btnAddYear)_btnAddYear.onclick=openAddYearDrawer;
/* ---------- 側邊欄收合／行動版抽屜切換 ---------- */
(function initSidebarToggle(){
  const btn=document.getElementById("btnSideToggle");
  const mask=document.getElementById("sideMask");
  const syncAria=()=>{
    if(!btn)return;
    const isMob=window.innerWidth<=900;
    const expanded=isMob?document.body.classList.contains("side-mobile-open"):!document.body.classList.contains("side-collapsed");
    btn.setAttribute("aria-expanded",expanded?"true":"false");
  };
  try{
    if(localStorage.getItem("wb_side_collapsed")==="1") document.body.classList.add("side-collapsed");
  }catch(_){}
  syncAria();
  if(btn) btn.onclick=()=>{
    if(window.innerWidth<=900){
      document.body.classList.toggle("side-mobile-open");
    }else{
      const next=document.body.classList.toggle("side-collapsed");
      try{localStorage.setItem("wb_side_collapsed",next?"1":"0");}catch(_){}
    }
    syncAria();
  };
  if(mask) mask.onclick=()=>{document.body.classList.remove("side-mobile-open");syncAria();};
  window.addEventListener("resize",syncAria);
  // 初始化預設頁面的麵包屑與 aria-current
  const activeNav=document.querySelector(".nav.on");
  if(activeNav) activeNav.setAttribute("aria-current","page");
})();
/* 統一風格確認／輸入彈窗（取代瀏覽器原生 confirm / prompt） */
function uiConfirm(opts={}){
  return new Promise(resolve=>{
    const dlg=document.getElementById("uiConfirmDlg");
    const ic=document.getElementById("cfIcon"), ttl=document.getElementById("cfTitle"),
          msg=document.getElementById("cfMsg"), wrap=document.getElementById("cfInWrap"),
          lbl=document.getElementById("cfInLabel"), inp=document.getElementById("cfInput"),
          okBtn=document.getElementById("cfOk"), cancelBtn=document.getElementById("cfCancel");
    const hasInput=opts.inputLabel!==undefined;
    ic.textContent=opts.icon||(opts.danger?"!":"?");
    ic.className="cf-ic "+(opts.danger?"danger":"info");
    ttl.textContent=opts.title||"確認操作";
    msg.textContent=opts.msg||"";
    wrap.style.display=hasInput?"flex":"none";
    if(hasInput){
      lbl.textContent=opts.inputLabel||"備註";
      inp.value=opts.inputDefault||"";
    }
    okBtn.textContent=opts.okText||"確認";
    okBtn.className="btn "+(opts.danger?"danger":"pri");
    const done=val=>{
      okBtn.onclick=null;cancelBtn.onclick=null;dlg.oncancel=null;inp.onkeydown=null;
      if(dlg.open)dlg.close();
      resolve(val);
    };
    okBtn.onclick=()=>done(hasInput?inp.value.trim():true);
    cancelBtn.onclick=()=>done(hasInput?null:false);
    dlg.oncancel=e=>{e.preventDefault();done(hasInput?null:false);};
    inp.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();okBtn.click();}};
    dlg.showModal();
    if(hasInput){inp.focus();inp.select();}else{okBtn.focus();}
  });
}
