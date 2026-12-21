/* ---------- 批次提領 ---------- */
let BATCH=null;
let _bwInit=false;      // 年月／結算方式／營運商三個下拉是否已填過
let _bwOps=[];          // 目前可選的營運商（已依結算方式篩過）

function ymLabel(y){return y?(y.slice(0,4)+"-"+y.slice(4)):"";}

/* 2026-12-11：記住批次提領頁上次選的年月／結算（每天要用的頁面，不該每次重選）。
   localStorage 在 file:// 下 Chrome 可用，但換瀏覽器或隱私模式會沒有 → 一律 fallback 到「全部」，
   且全程包 try/catch，儲存失敗不可影響頁面運作。 */
const BW_LS={ym:"wb.batch.ym",settle:"wb.batch.settle"};
function bwRestore(){
  try{return {ym:localStorage.getItem(BW_LS.ym)||"",settle:localStorage.getItem(BW_LS.settle)||""};}
  catch(e){return {ym:"",settle:""};}
}
function bwSave(){
  try{
    localStorage.setItem(BW_LS.ym,document.getElementById("bwYm").value||"");
    localStorage.setItem(BW_LS.settle,document.getElementById("bwSettle").value||"");
  }catch(e){}
}

function fillBwSelects(d){
  const ymSel=document.getElementById("bwYm");
  const stSel=document.getElementById("bwSettle");
  const opSel=document.getElementById("bwOp");

  // 年月下拉每次都重填（選了營運商後只會列出該營運商有資料的年月），
  // 但保留目前選取值；該營運商沒有任何資料時，仍保留原年月避免被清掉。
  const curYm=ymSel.value;
  const yms=d.yms||[];
  if(yms.length){
    ymSel.innerHTML='<option value="">全部年月</option>'
      +yms.map(y=>`<option value="${esc(y)}">${ymLabel(y)}</option>`).join("");
    const saved=bwRestore().ym;
    if(curYm&&yms.includes(curYm))ymSel.value=curYm;          // 目前選擇優先
    else if(saved&&yms.includes(saved))ymSel.value=saved;      // 上次看的月份
    else if(d.ym&&yms.includes(d.ym))ymSel.value=d.ym;
    else ymSel.value="";                                       // fallback：全部年月
  }else if(curYm){
    ymSel.innerHTML=`<option value="${esc(curYm)}">${ymLabel(curYm)}（無資料）</option>`;
    ymSel.value=curYm;
  }else{
    ymSel.innerHTML='<option value="">全部年月</option>';
  }

  if(!_bwInit){
    const sts=d.settles||[];
    stSel.innerHTML='<option value="">全部</option>'
      +sts.map(s=>`<option value="${esc(s)}">${esc(s)}</option>`).join("");
    // 2026-12-11：預設「全部結算」＋「全部年月」——當月未結束時若預設最新月，
    // 第一次進來只會看到 1 批、KPI 幾乎為 0，看起來像壞掉。使用者要的是先看全貌。
    // 之後回到「他上次看的那個月」（localStorage），這是每天要用的頁面。
    const keep=bwRestore();
    stSel.value=(keep.settle&&sts.includes(keep.settle))?keep.settle:"";
    _bwInit=true;
  }

  _bwOps=d.operators||[];
  const cur=opSel.value;
  opSel.innerHTML='<option value="">全部營運商</option>'
    +_bwOps.map(o=>`<option value="${esc(o.name)}">${esc(o.name)}（${esc(o.settle)}・${o.n_shops} 賣場）</option>`).join("");
  if(cur&&_bwOps.some(o=>o.name===cur))opSel.value=cur;
  else if(d.op&&_bwOps.some(o=>o.name===d.op))opSel.value=d.op;
}

async function loadBatchWithdraw(force,depth){
  const ymSel=document.getElementById("bwYm");
  const stSel=document.getElementById("bwSettle");
  const opSel=document.getElementById("bwOp");
  const msg=document.getElementById("bwMsg");
  const ym=ymSel.value, settle=stSel.value, op=opSel.value;
  const n=depth||0;
  msg.textContent="計算中…";
  try{
    const r=await fetch(API_BASE+"/api/batch-withdraw?ym="+encodeURIComponent(ym)
      +"&settle="+encodeURIComponent(settle)
      +"&op="+encodeURIComponent(op)
      +(force?"&force=1":""),{cache:"no-store"});
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    BATCH=d;BW.page=0;   // 換條件就回到第 1 頁
    fillBwSelects(d);
    // 填完下拉後條件可能變了（首次載入、選營運商後年月範圍收斂）→ 用新條件再取一次
    const ny=ymSel.value, ns=stSel.value, no=opSel.value;
    if(n<3&&(ny!==ym||ns!==settle||no!==op)){return loadBatchWithdraw(force,n+1);}
    renderBatch();
    msg.textContent="";
    return true;
  }catch(e){
    console.error("batch-withdraw failed",e);
    msg.textContent="計算失敗："+(e.message||e);
    return false;
  }
}

// BATCH 保留年月、營運商和結算方式的完整結果。戶別篩選在分頁前套用。
function currentBatch(){
  const d=BATCH, type=document.getElementById("bwType").value;
  if(!d||!type)return d;
  // 錢包及提領金額以帳號為單位，無法安全拆分混合戶別。
  const known=r=>!r.mixed_type&&!r.type_unknown&&["公司","個人"].includes(r.acct_type);
  const rows=d.rows.filter(r=>known(r)&&r.acct_type===type);
  const excluded=d.rows.filter(r=>!known(r)).length;
  const batches=rows.length?d.batches:[];
  const sum=fn=>rows.reduce((n,r)=>n+Number(fn(r)||0),0);
  const total={};
  for(const key of ["turnover","opening","actual","withdrawn","period_remain","remain"]){
    total[key]=sum(r=>r[key]);
  }
  for(const key of ["opening","period_remain","remain"])total[key]=Number(total[key].toFixed(2));
  for(const key of ["batch","wd_batch","remain_batch"]){
    total[key]=Object.fromEntries(batches.map(b=>[b,sum(r=>r[key]?.[b])]));
  }
  total.tax=total.turnover*d.tax_rate;
  return {...d,rows,batches,total,count:rows.length,filterType:type,excluded,
    n_inc:sum(r=>r.n_inc),n_wlt:sum(r=>r.n_wlt),n_wd:sum(r=>r.n_wd),
    n_type_mixed:0,n_type_unknown:0,
    n_no_wlt:sum(r=>!!r.no_wlt?.length),n_no_wd:sum(r=>!!r.no_wd?.length)};
}

function renderBatchSteps(d){
  const el=document.getElementById("bwSteps");
  if(!d){el.innerHTML="";return;}
  const op=d.op||"";
  const st=(d.settles||[]).length;
  const bs=d.batches||[];
  const st1=d.ym?ymLabel(d.ym):"全部年月";
  const st2=op?`${esc(op)}（${esc(d.settle||"全部結算方式")}）`:"未選營運商";
  const st3=`進帳 ${d.n_inc||0} 份・錢包 ${d.n_wlt||0} 份`;
  const st4=bs.length?bs.map(esc).join("、"):"尚無批次";
  const pill=(n,txt,on)=>`<span class="st${on?" on":""}"><b>${n}</b>${txt}</span>`;
  el.innerHTML=pill("1",st1,true)+'<span class="ar">→</span>'
    +pill("2",st2,!!op)+'<span class="ar">→</span>'
    +pill("3",st3,!!op)+'<span class="ar">→</span>'
    +pill("4",st4,bs.length>0);
}
/* ================================================================
   批次提領 KPI（進帳依戶別分列，其餘沿用 API 合計）
   ================================================================ */
function batchIncomeByType(rows){
  const groups={"個人":{sum:0,shops:0},"公司":{sum:0,shops:0}};
  for(const r of rows){
    if(!r.n_inc)continue;
    // 舊快取只有帳號合計。混合戶別時無法從合計還原，避免全部算到第一種戶別。
    if(r.mixed_type&&!r.turnover_by_type)return null;
    const amounts=r.turnover_by_type||{[r.acct_type]:r.turnover};
    for(const [type,value] of Object.entries(amounts)){
      const group=groups[type];
      if(!group)return null;
      group.sum+=Number(value);
      group.shops++;
    }
  }
  return groups;
}
function renderBatchKpis(d){
  const el=document.getElementById("bwKpis");
  if(!el)return;
  const T=(d&&d.total)||{}, bs=(d&&d.batches)||[];
  const nWlt=(d&&d.n_wlt)||0, nWd=(d&&d.n_wd)||0;
  const groups=batchIncomeByType((d&&d.rows)||[]);
  const stack=obj=>{
    const vals=bs.map(b=>Math.abs(Number((obj||{})[b]||0)));
    const tot=vals.reduce((a,b)=>a+b,0);
    if(!vals.length||!tot) return '<div class="mstack" title="目前無分批金額"><i style="width:100%;background:#ECEBF5"></i></div>';
    const cols=["#6C5CE7","#3B82F6","#0891B2","#0EA5E9"];
    return '<div class="mstack">'+vals.map((v,i)=>
      `<i style="width:${(v/tot*100).toFixed(2)}%;background:${cols[i%cols.length]}" title="${esc(bs[i])}：${fmt0(Number((obj||{})[bs[i]]||0))}"></i>`).join("")+'</div>';
  };
  const IC={
    turn:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.4 10.6 6 6.9l2.4 2.4L13.6 4"/><path d="M10.4 4h3.2v3.2"/></svg>',
    company:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M1.5 6 8 2l6.5 4zM3.5 8v3.5M8 8v3.5M12.5 8v3.5M1.5 14h13"/></svg>',
    act:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.6v6.2"/><path d="M5.2 6.2 8 9l2.8-2.8"/><path d="M3 12.8h10"/></svg>',
    wd:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><rect x="2" y="3.4" width="12" height="9.2" rx="2.2"/><path d="M2 6.4h12"/><path d="M4.6 9.6h2.2"/></svg>',
    rem:'<svg width="20" height="20" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.6"/><path d="M8 4.6V8l2.3 1.5"/></svg>'
  };
  const card=o=>`<div class="kpi">
      <div class="ktop"><span class="kic" style="--c:${o.c};--s:${o.s}">${o.ic}</span>
        <span class="kttl">${o.ttl}</span></div>
      <div class="kval num" style="color:${o.vc}">${o.val}</div>
      <div class="kfoot"><span class="tag ${o.pc}">${o.pill}</span></div>
      <div class="kside">${o.side}</div>
    </div>`;
  const incomeCard=(type,title,field,style)=>{
    if(d?.filterType&&d.filterType!==type){
      return card({...style,ttl:type+"戶"+title,vc:"var(--ink3)",val:"—",pill:"未選取",side:"進帳報表・"+field});
    }
    const g=groups&&groups[type];
    return card({...style,ttl:type+"戶"+title,vc:"var(--ink)",val:g?kpiVal(g.sum,g.shops):"—",
      pill:g?`${g.shops} 個帳號`:"待確認",
      side:!g?"帳號有多種戶別，請重新整理資料":g.shops?`進帳報表・${field}`:"本期無進帳資料"});
  };
  el.innerHTML=
    incomeCard("個人","營業額","營業額總計",{c:"#3B82F6",s:"#EAF2FE",ic:IC.turn,pc:"b"})
   +incomeCard("公司","入帳金額","全部入帳金額",{c:"#059669",s:"#E7F8F1",ic:IC.company,pc:"g"})
   +card({ttl:"實際入款總額",c:"#DC3B2E",s:"#FDECEA",ic:IC.act,vc:"var(--red-ink)",val:kpiNum(T.actual),pc:"r",pill:"本期",
      side:nWlt?`各批錢包金額加總；負值代表入款方向`:`本期尚未匯入錢包報表（暫無資料）`})
   +card({ttl:"已提領金額",c:"#6C5CE7",s:"#F1EEFF",ic:IC.wd,vc:"var(--brand-deep)",val:kpiNum(T.withdrawn),pc:"p",pill:`${bs.length} 批`,
      side:nWd?stack(T.wd_batch)+(bs.length?`<span>${bs.length} 批拆分（提款＋手續費）</span>`:""):`本期無提領明細`})
   +card({ttl:"未提領金額",c:"#F79009",s:"#FFF6E5",ic:IC.rem,vc:"var(--orange-ink)",val:kpiNum(T.remain),pc:"w",pill:"累計待提",
      side:(bs.length?stack(T.remain_batch):"")+(Math.abs(Number(T.opening||0))>0.005?`<span>各批待提分佈 · 含期初結轉 ${fmt0(T.opening)}</span>`:`<span>各批待提分佈（實際入款 ＋ 已提領）</span>`)});
}

/* ================================================================
   批次提領明細（13 欄：進帳／錢包／提領三個筆數欄已移入抽屜）
   2026-12-11：改分頁（原本一次渲染全部 + .tw 內捲 + sticky 表頭）
   ================================================================ */
const BW={page:0,size:20};
/* 分頁器：頁碼、上下頁可用狀態、當頁範圍。無資料時全部停用 */
function setBwPager(start,shown,total){
  const pg=document.getElementById("bwPage"),rg=document.getElementById("bwRange"),
        pv=document.getElementById("bwPrev"),nx=document.getElementById("bwNext");
  if(!pg)return;
  const pages=Math.max(1,Math.ceil(total/BW.size));
  pg.textContent=total?`第 ${BW.page+1} / ${pages} 頁`:"—";
  rg.textContent=total?`顯示第 ${start+1}–${start+shown} 筆，共 ${total} 個帳號`:"";
  pv.disabled=!total||BW.page<=0;
  nx.disabled=!total||BW.page>=pages-1;
}
function bwCommitLabel(d){
  if(d?.filterType)return `寫入「15 批次提領」表（僅${d.filterType}戶 ${d.count||0} 家）`;
  return "寫入「15 批次提領」表";
}
function renderBatch(){
  const d=currentBatch();
  const head=document.getElementById("bwHead"),body=document.getElementById("tbBatch"),
        foot=document.getElementById("bwFoot");
  const cbtn=document.getElementById("bwCommit");
  if(cbtn&&!cbtn.disabled)cbtn.textContent=bwCommitLabel(d);
  renderBatchSteps(d);
  renderBatchKpis(d);
  const excludedNote=d?.excluded?`${d.excluded} 個帳號戶別混合或未設定，請選「全部戶別」查看`:"";
  const hasRows=d&&d.rows&&d.rows.length;
  const em=document.getElementById("emBatch");
  em.style.display=hasRows?"none":"block";
  if(!hasRows){
    head.innerHTML="";body.innerHTML="";foot.innerHTML="";
    document.getElementById("bwCount").textContent="—";
    document.getElementById("bwRate").textContent="";
    document.getElementById("bwTypeWarn").textContent=excludedNote;
    em.textContent=d?.filterType?`目前篩選條件下沒有${d.filterType}戶帳號`:d&&d.op
      ?`「${d.op}」在 ${d.ym?ymLabel(d.ym):"全部年月"} 沒有進帳或錢包報表`
      :"這個年月沒有進帳或錢包資料";
    setBwPager(0,0,0);
    return;
  }
  const bs=d.batches||[];
  const cell=(n,cls)=>`<td class="num ${cls||""}">${fmt0(Number(n||0))}</td>`;
  const srcOf=r=>r.turnover_field?`（來源欄位：${r.turnover_field}）`:"";
  // 已提領金額抓「提領明細」並依批次分流 → 批次欄開兩組（錢包各批 / 提領各批），用同一批批次名對齊
  const nb=bs.length;
  head.innerHTML=`<tr>
      <th rowspan="2" class="c-acct">帳號</th>
      <th rowspan="2" class="c-op">營運商</th>
      <th rowspan="2" class="c-bank">銀行 · 代碼 · 戶名</th>
      <th rowspan="2" class="c-type">類型</th>
      <th rowspan="2" class="num c-turn">營業額</th>
      <th rowspan="2" class="num c-open" title="上期結轉可提領餘額（正數＝上期未提完，負數＝上期多領）">期初餘額</th>
      <th colspan="${nb}" class="num grp" style="width:${110*nb}px">錢包各批金額</th>
      <th rowspan="2" class="num c-act">實際入款總額</th>
      <th colspan="${nb}" class="num grp" style="width:${110*nb}px">提領明細各批（提款＋手續費）</th>
      <th rowspan="2" class="num c-with">已提領金額</th>
      <th rowspan="2" class="num c-rem" title="含期初結轉之期末未提領金額（負數＝待提領，正數＝多領）">未提領金額</th>
    </tr>
    <tr>`+bs.map(b=>`<th class="num c-wlt">${esc(b)}</th>`).join("")
       +bs.map(b=>`<th class="num c-wd">${esc(b)}</th>`).join("")+`</tr>`;
  // 表格最小寬度＝各欄固定寬度之和（146+96+252+96+110+110+130+136+136 + 110×nb×2），依批次數動態
  head.closest("table").style.minWidth=(1212+220*nb)+"px";
  // 該批有錢包卻沒提領明細（或反過來）→ 標記，不猜
  const gapTag=(r,b)=>{
    const w=r.batch[b]||0,wd=(r.wd_batch||{})[b]||0;
    if(w&&!wd)return ` title="此批次有錢包金額但提領明細沒有對應記錄，已提領金額以 0 計（不猜）"`;
    if(wd&&!w)return ` title="此批次有提領明細但錢包沒有對應金額，未提領金額只剩提領額（錢包資料可能尚未匯入）"`;
    return "";
  };
  const bcell=(r,b,val)=>`<td class="num"${gapTag(r,b)}>${fmt0(Number(val||0))}</td>`;
  // 分頁：只渲染當頁；data-i 保留全量索引，抽屜才抓得到正確的列
  const all=d.rows, total=all.length, size=BW.size;
  const maxPage=Math.max(0,Math.ceil(total/size)-1);
  if(BW.page>maxPage)BW.page=maxPage;
  const start=BW.page*size, part=all.slice(start,start+size);
  const remCell=val=>{
    const n=Number(val||0);
    if(n>0.005) return `<td class="num c-rem rem-over" title="多領異常：已提領金額超過實際入款金額">${fmt0(n)}<span class="tag r" style="margin-left:5px;height:20px;padding:0 6px;font-size:11px">多領</span></td>`;
    if(Math.abs(n)<0.005) return `<td class="num c-rem rem-clear" title="已結清">${fmt0(0)}</td>`;
    return `<td class="num c-rem">${fmt0(n)}</td>`;
  };
  const openCell=r=>{
    const n=Number(r.opening||0);
    const tip=r.open_ym
      ?`期初基準 ${r.open_ym}（原設 ${fmt0(r.open_base||0)}，含前期 ${r.rolled_months||0} 個月滾動）`
      :(r.rolled_months?`含前期 ${r.rolled_months} 個月滾動結轉`:"未設定期初餘額");
    if(n>0.005) return `<td class="num c-open" style="color:var(--brand-deep);font-weight:600" title="${esc(tip)}">${fmt0(n)}</td>`;
    if(n<-0.005) return `<td class="num c-open" style="color:var(--red-ink);font-weight:600" title="${esc(tip)}">${fmt0(n)}</td>`;
    return `<td class="num c-open" style="color:var(--ink3)" title="${esc(tip)}">0</td>`;
  };
  body.innerHTML=part.map((r,i)=>`<tr data-i="${start+i}">
      <td class="acct c-acct">${esc(r.acct)}</td>
      <td class="op c-op" title="${esc(r.op||"")}">${r.op?esc(r.op):'<span class="na-s">—</span>'}</td>
      <td class="bank c-bank" title="${esc(r.bank||"")}">${bankCell(r.bank)}</td>
      <td class="c-type">${typeTagOf(r)}</td>
      <td class="num c-turn" title="${esc("營業額"+srcOf(r))}">${fmt0(Number(r.turnover||0))}</td>
      ${openCell(r)}
      ${bs.map(b=>bcell(r,b,r.batch[b])).join("")}
      <td class="num c-act">${fmt0(Number(r.actual||0))}</td>
      ${bs.map(b=>bcell(r,b,(r.wd_batch||{})[b])).join("")}
      <td class="num c-with">${fmt0(Number(r.withdrawn||0))}</td>
      ${remCell(r.remain)}
    </tr>`).join("");
  const T=d.total||{};
  const TW=T.wd_batch||{};
  const taxCell = Number(T.turnover||0)===0
    ? `<td class="num" title="本頁營業額為 0（進帳報表未匯入），稅金不計算">—</td>`
    : `<td class="num">${Number(T.tax||0).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2})}</td>`;
  foot.innerHTML=`<tr>
      <th title="全部帳號合計（非當頁）">全部合計</th><td></td><td></td><td></td>`+cell(T.turnover)+cell(T.opening)
    +bs.map(b=>cell((T.batch||{})[b])).join("")
    +cell(T.actual)
    +bs.map(b=>cell(TW[b])).join("")
    +cell(T.withdrawn)+cell(T.remain)+`</tr>`
    +`<tr><th>稅金 8%</th><td></td><td></td><td></td>`+taxCell+`<td></td>`
    +bs.map(()=>`<td></td>`).join("")+`<td></td>`
    +bs.map(()=>`<td></td>`).join("")+`<td></td><td></td></tr>`;
  document.getElementById("bwCount").textContent=d.count+" 個帳號 · "+bs.length+" 批";
  setBwPager(start,part.length,total);
  const bwRateEl=document.getElementById("bwRate");
  if(bwRateEl){
    if(d.rate){
      if(d.op&&d.spread){
        const spTxt=d.spread>0?`+${d.spread}`:String(d.spread);
        bwRateEl.textContent=`　真實結算匯率 ${d.rate}（${d.op}：實際結算匯率 ${d.base_rate} ${spTxt} 匯差）`;
      }else if(d.op){
        bwRateEl.textContent=`　真實結算匯率 ${d.rate}（${d.op}：無匯差）`;
      }else{
        bwRateEl.textContent=`　實際結算匯率 ${d.rate}（各營運商依專屬匯差計算真實結算匯率）`;
      }
    }else{
      bwRateEl.textContent="";
    }
  }
  const tw=document.getElementById("bwTypeWarn");
  if(tw){
    const parts=[];
    if(excludedNote)parts.push(excludedNote);
    if(d.n_type_unknown)parts.push(`${d.n_type_unknown} 個帳號查不到帳號類型，暫以個人戶計算`);
    if(d.n_type_mixed)parts.push(`${d.n_type_mixed} 個帳號同月混有個人戶與公司戶記錄`);
    if(d.n_no_wlt)parts.push(`${d.n_no_wlt} 個帳號有提領明細但部分批次沒有錢包金額（錢包資料可能尚未匯入）`);
    if(d.n_no_wd)parts.push(`${d.n_no_wd} 個帳號有錢包金額但部分批次沒有提領明細`);
    tw.innerHTML=parts.length?`　<span class="warn">⚠ ${esc(parts.join("；"))}</span>`:"";
  }
}

/* ================================================================
   批次明細抽屜：承接「被表格砍掉的 3 個筆數欄」＋銀行全字
   ================================================================ */
function openBatchRow(i){
  const d=currentBatch();
  if(!d||!d.rows||!d.rows[i])return;
  const r=d.rows[i], bs=d.batches||[];
  const curYm=d.ym||document.getElementById("bwYm").value||"";
  const detail=bs.map(b=>{
    const wl=Number((r.batch||{})[b]||0), wd=Number((r.wd_batch||{})[b]||0), rm=Number((r.remain_batch||{})[b]||0);
    const rmCls=rm>0.005?' style="color:var(--red-ink);font-weight:700"':(Math.abs(rm)<0.005?' style="color:var(--green-ink)"':"");
    return `<tr><td>${esc(b)}</td><td class="num">${fmt0(wl)}</td><td class="num">${fmt0(wd)}</td><td class="num"${rmCls}>${fmt0(rm)}</td><td style="text-align:right"><button type="button" class="btn sm pri bw-add-wd" data-b="${esc(b)}">＋ 提領</button></td></tr>`;
  }).join("");
  const notes=[];
  if((r.no_wlt||[]).length)notes.push(`<div class="cov-line" style="margin-top:6px">錢包沒有對應金額：${esc(r.no_wlt.join("、"))} 沒有錢包金額，未提領金額只剩提領額。</div>`);
  if((r.no_wd||[]).length)notes.push(`<div class="cov-line" style="margin-top:6px">沒有提領記錄：${esc(r.no_wd.join("、"))} 沒有提領記錄。</div>`);
  const html=`
    <div class="sec">帳號概況</div>
    <div class="form">
      <label>帳號</label><div class="mono" style="font-weight:700;color:var(--ink)">${esc(r.acct)}</div>
      <label>營運商</label><div>${r.op?esc(r.op):'<span class="na-s">—</span>'}</div>
      <label>銀行</label><div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(r.bank||"")}">${bankCell(r.bank)}</div>
      <label>類型</label><div>${typeTagOf(r)}</div>
      <label>營業額</label><div class="num" style="text-align:left">${fmt0(r.turnover)}</div>
      <label>期初餘額</label><div class="num" style="text-align:left;font-weight:700;color:${Number(r.opening||0)>=0?'var(--brand-deep)':'var(--red-ink)'}">${fmt0(r.opening||0)}${r.open_ym?` <span style="font-weight:400;font-size:12px;color:var(--ink3)">（基準 ${esc(r.open_ym)}${r.rolled_months?`，滾動 ${r.rolled_months} 期`:""}）</span>`:""}</div>
    </div>
    <div class="sec">批次明細（點右側「＋ 提領」可直接預填登錄）</div>
    <table class="dtbl">
      <thead><tr><th>批次</th><th class="num">錢包金額</th><th class="num">提領金額</th><th class="num">未提領</th><th style="text-align:right">操作</th></tr></thead>
      <tbody>${detail}</tbody>
      <tfoot>
        <tr class="tot"><td>本期小計</td><td class="num">${fmt0(bs.reduce((s,b)=>s+Number((r.batch||{})[b]||0),0))}</td><td class="num">${fmt0(r.withdrawn)}</td><td class="num">${fmt0(r.period_remain!==undefined?r.period_remain:(Number(r.actual||0)+Number(r.withdrawn||0)))}</td><td></td></tr>
        ${Math.abs(Number(r.opening||0))>0.005?`<tr class="tot"><td>期末合計（含期初 ${fmt0(r.opening)}）</td><td class="num">—</td><td class="num">—</td><td class="num" style="color:${Number(r.remain||0)>0.005?'var(--red-ink)':'var(--brand-deep)'}">${fmt0(r.remain)}</td><td></td></tr>`:""}
      </tfoot>
    </table>
    <div class="sec">資料完整度</div>
    <div class="cov-line">進帳報表 <b>${r.n_inc||0}</b> 筆　·　錢包報表 <b>${r.n_wlt||0}</b> 筆　·　提領明細 <b>${r.n_wd||0}</b> 筆</div>
    ${notes.join("")}`;
  openDrawer(r.acct, r.bank||"（未填銀行帳戶）", html);
  document.querySelectorAll("#drBody .bw-add-wd").forEach(btn=>{
    btn.onclick=()=>{
      const b=btn.dataset.b;
      const wl=Number((r.batch||{})[b]||0), wd=Number((r.wd_batch||{})[b]||0), rm=Number((r.remain_batch||{})[b]||0);
      const suggestAmt=rm<-0.005?Math.round(Math.abs(rm)*100)/100:"";
      const firstOp=String(r.op||"").split("、")[0].trim();
      openWithdrawDrawer(null,{op:firstOp,acct:r.acct,ym:curYm,batch:b,amt:suggestAmt,wltAmt:wl,wdAmt:wd,remAmt:rm});
    };
  });
}

function exportBatchCsv(){
  const d=currentBatch();
  if(!d?.rows?.length){toast("目前沒有可匯出的資料");return;}
  const bs=d.batches||[], T=d.total||{};
  const q=v=>'"'+String(v??"").replace(/"/g,'""')+'"';
  const hdr=["帳號","營運商","銀行","類型","營業額","期初餘額",
    ...bs.map(b=>`錢包-${b}`),"實際入款總額",
    ...bs.map(b=>`提領-${b}`),"已提領金額","未提領金額"];
  const lines=[hdr.map(q).join(",")];
  d.rows.forEach(r=>{
    const row=[r.acct,r.op||"",r.bank||"",r.acct_type||"",Number(r.turnover||0),Number(r.opening||0),
      ...bs.map(b=>Number((r.batch||{})[b]||0)),Number(r.actual||0),
      ...bs.map(b=>Number((r.wd_batch||{})[b]||0)),Number(r.withdrawn||0),Number(r.remain||0)];
    lines.push(row.map(q).join(","));
  });
  lines.push(["全部合計","","","",Number(T.turnover||0),Number(T.opening||0),
    ...bs.map(b=>Number((T.batch||{})[b]||0)),Number(T.actual||0),
    ...bs.map(b=>Number((T.wd_batch||{})[b]||0)),Number(T.withdrawn||0),Number(T.remain||0)].map(q).join(","));
  lines.push(["稅金 8%","","","",Number(T.tax||0).toFixed(2),"",
    ...bs.map(()=>""),"",...bs.map(()=>""),"",""].map(q).join(","));
  const blob=new Blob(["\uFEFF"+lines.join("\r\n")],{type:"text/csv;charset=utf-8"});
  const a=document.createElement("a");
  a.href=URL.createObjectURL(blob);
  a.download=`批次提領_${d.ym||"全部"}_${d.op||"全部營運商"}${d.filterType?"_"+d.filterType+"戶":""}.csv`;
  document.body.appendChild(a);a.click();
  setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove();},500);
  toast(`已匯出 ${d.rows.length} 個帳號 CSV`);
}

/* 2026-12-11：按鈕鎖定工具 —— 非同步動作執行期間禁用按鈕並顯示進行中文字，
   結束後原樣復原。避免連點重複送出，也避免按下後畫面完全沒反應。 */
async function commitBatch(){
  const batch=currentBatch();
  if(!batch?.rows?.length){toast("沒有可寫入的資料");return;}
  const ym=document.getElementById("bwYm").value;
  if(!ym){toast("請先選擇年月");return;}
  if(batch.ym!==ym||batch.op!==document.getElementById("bwOp").value||
     batch.settle!==document.getElementById("bwSettle").value){
    toast("篩選條件已變更，請等候計算完成");return;
  }
  if(batch.filterType){
    const extra=batch.excluded?`\n另有 ${batch.excluded} 個戶別混合或未設定的帳號不會包含在內。`:"";
    const ok=await uiConfirm({
      title:`確認寫入「${batch.filterType}戶」批次提領`,
      msg:`目前只篩選了「${batch.filterType}戶」（共 ${batch.count} 家），本次只會寫入這 ${batch.count} 家帳號。${extra}\n確定要寫入嗎？`,
      okText:"確認寫入",
      icon:"!"
    });
    if(!ok)return;
  }
  const msg=document.getElementById("bwMsg");
  // 2026-12-11：寫入類按鈕要鎖定，否則連點會送出多次寫入請求。
  const btn=document.getElementById("bwCommit");
  if(btn){btn.disabled=true;btn.textContent="寫入中…";}
  msg.textContent="寫入中…";
  try{
    const r=await fetch(API_BASE+"/api/batch-withdraw/commit",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({ym:ym,rows:batch.rows})});
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||"寫入失敗");
    msg.textContent=`已寫入：新增 ${d.created} 筆、更新 ${d.updated} 筆`;
    toast("批次提領已寫入 PostgreSQL");
  }catch(e){
    console.error("commit failed",e);
    msg.textContent="寫入失敗："+(e.message||e);
  }finally{
    if(btn){btn.disabled=false;btn.textContent=bwCommitLabel(currentBatch());}
  }
}

document.getElementById("bwReload").onclick=()=>withBtnLock("bwReload",()=>loadBatchWithdraw(true),"計算中…");
document.getElementById("bwExport").onclick=exportBatchCsv;
document.getElementById("bwCommit").onclick=commitBatch;
/* 分頁器（2026-12-11）：純換頁，不重新向後端取資料 */
document.getElementById("bwPrev").onclick=()=>{BW.page=Math.max(0,BW.page-1);renderBatch();};
document.getElementById("bwNext").onclick=()=>{BW.page++;renderBatch();};
document.getElementById("bwSize").onchange=e=>{BW.size=Number(e.target.value)||20;BW.page=0;renderBatch();};
document.getElementById("bwYm").onchange=()=>{bwSave();loadBatchWithdraw(false);};
document.getElementById("bwSettle").onchange=()=>{
  // 換結算方式 → 營運商可能不適用，先清空再重算
  document.getElementById("bwOp").value="";
  bwSave();
  loadBatchWithdraw(false);
};
document.getElementById("bwOp").onchange=()=>loadBatchWithdraw(false);
document.getElementById("bwType").onchange=()=>{
  BW.page=0;
  renderBatch();
};
/* G v2：批次明細列 → 抽屜（承接被表格移出的進帳／錢包／提領三個筆數欄） */
document.getElementById("tbBatch").onclick=(e)=>{
  const tr=e.target.closest?e.target.closest("tr[data-i]"):null;
  if(!tr)return;
  openBatchRow(Number(tr.dataset.i));
};
