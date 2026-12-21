/* ================================================================
   雜支帳本（單一統一表「17 雜支帳本」：營運商×月總帳矩陣 ＋ 統一明細流水帳）
   ================================================================ */
const EXP={
  view:"mat", cat:"", items:[], matrix:[],
  yms:[], ops:[], cats:["雜支","廣告充值","預支"], subs:[], cards:[], rates:{}, ratePeriods:[], spreads:[],
  loaded:false, matPage:0, matSize:20, listPage:0, listSize:20
};

function expCatTag(cat){
  if(cat==="預支")return `<span class="tag r">預支</span>`;
  if(cat==="廣告充值")return `<span class="tag w">廣告充值</span>`;
  return `<span class="tag p">${esc(cat||"雜支")}</span>`;
}
function expFmt(n){
  const v=Number(n||0);
  if(Math.abs(v)<0.005)return "—";
  return v.toLocaleString("en-US",{minimumFractionDigits:Number.isInteger(v)?0:2,maximumFractionDigits:2});
}
function fillExpFilters(){
  const fill=(id,all,arr)=>{
    const el=document.getElementById(id);if(!el)return;
    const cur=el.value;
    el.innerHTML=`<option value="">${all}</option>`+arr.map(x=>`<option value="${esc(x)}">${esc(x)}</option>`).join("");
    if(cur&&arr.includes(cur))el.value=cur;
  };
  fill("expMatYm","全部年月",EXP.yms);
  fill("expMatOp","全部營運商",EXP.ops);
  fill("expListYm","全部年月",EXP.yms);
  fill("expListOp","全部營運商",EXP.ops);
  fill("expListCard","全部信用卡",EXP.cards);
}
function expMatFiltered(){
  const q=(document.getElementById("expMatQ")?.value||"").trim().toLowerCase();
  const ym=document.getElementById("expMatYm")?.value||"";
  const op=document.getElementById("expMatOp")?.value||"";
  return EXP.matrix.filter(r=>{
    if(ym&&r.ym!==ym)return false;
    if(op&&r.op!==op)return false;
    if(q&&!(r.op+" "+r.ym).toLowerCase().includes(q))return false;
    return true;
  });
}
function expListBase(){
  const q=(document.getElementById("expListQ")?.value||"").trim().toLowerCase();
  const ym=document.getElementById("expListYm")?.value||"";
  const op=document.getElementById("expListOp")?.value||"";
  const cur=document.getElementById("expListCur")?.value||"";
  const card=document.getElementById("expListCard")?.value||"";
  return EXP.items.filter(d=>{
    if(ym&&d.ym!==ym)return false;
    if(op&&d.op!==op)return false;
    if(cur&&d.cur!==cur)return false;
    if(card&&d.card!==card)return false;
    if(q&&!(d.code+" "+d.op+" "+d.note+" "+d.card+" "+d.sub+" "+d.cat).toLowerCase().includes(q))return false;
    return true;
  });
}
function expListFiltered(){
  const base=expListBase();
  return EXP.cat?base.filter(d=>d.cat===EXP.cat):base;
}
function renderExpKpis(){
  const el=document.getElementById("expKpis");if(!el)return;
  let miscRmb=0,miscTwd=0,miscN=0, chgRmb=0,chgTwd=0,chgN=0, advRmb=0,advN=0, ops=new Set();
  if(EXP.view==="mat"){
    const rs=expMatFiltered();
    rs.forEach(r=>{
      miscRmb+=r.misc_rmb; miscTwd+=r.misc_twd; miscN+=r.misc_n;
      chgRmb+=r.chg_rmb; chgTwd+=r.chg_twd; chgN+=r.chg_n;
      advRmb+=r.adv_rmb; advN+=r.adv_n;
      if(r.op)ops.add(r.op);
    });
  }else{
    const ds=expListFiltered();
    ds.forEach(d=>{
      if(d.op)ops.add(d.op);
      if(d.cat==="廣告充值"){chgRmb+=d.eq_rmb;chgTwd+=d.twd;chgN++;}
      else if(d.cat==="預支"){advRmb+=d.eq_rmb;advN++;}
      else{miscRmb+=d.eq_rmb;miscTwd+=d.twd;miscN++;}
    });
  }
  const totRmb=miscRmb+chgRmb+advRmb;
  const totN=miscN+chgN+advN;
  el.innerHTML=
    kpiCard({ttl:"雜支合計 (=RMB)",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.coin,vc:"var(--brand-deep)",
      val:totN?expFmt(miscRmb):"—",pc:"p",pill:`${miscN} 筆雜支`,
      side:miscN?`含台幣實付 TWD ${expFmt(miscTwd)}`:"目前篩選無雜支"})
   +kpiCard({ttl:"廣告充值 (=RMB)",c:"#F79009",s:"#FFF6E5",ic:KIC.wd,vc:"var(--orange-ink)",
      val:totN?expFmt(chgRmb):"—",pc:"w",pill:`${chgN} 筆充值`,
      side:chgN?`對應 TWD 充值：${expFmt(chgTwd)}`:"目前篩選無廣告充值"})
   +kpiCard({ttl:"預支合計 (=RMB)",c:"#DC3B2E",s:"#FDECEA",ic:KIC.act,vc:"var(--red-ink)",
      val:totN?expFmt(advRmb):"—",pc:"r",pill:`${advN} 筆預支`,
      side:advN?"直接以 RMB 記帳":"目前篩選無預支"})
   +kpiCard({ttl:"總計折合 RMB",c:"#0891B2",s:"#E6F6FA",ic:KIC.chk,vc:"var(--ink)",
      val:totN?expFmt(totRmb):"—",pc:"b",pill:`共 ${totN} 筆`,
      side:totN?`涵蓋 ${ops.size} 位營運商（三類加總）`:"尚無符合資料"});
}

function renderExpense(){
  const isMat=EXP.view==="mat";
  document.getElementById("expTabMat").classList.toggle("on",isMat);
  document.getElementById("expTabList").classList.toggle("on",!isMat);
  document.getElementById("expMatPane").style.display=isMat?"":"none";
  document.getElementById("expListPane").style.display=isMat?"none":"";
  _setTxt("expCount",EXP.loaded?`共 ${EXP.items.length} 筆 · ${EXP.matrix.length} 組營運商×月`:"載入中…");
  _setTxt("expSub",isMat?"由單表「17 雜支帳本」即時彙算 · 點任一列展開當月全部明細":"單一流水帳 · 用上方三色膠囊秒切 雜支 / 廣告充值 / 預支");
  renderExpKpis();

  if(isMat){
    const rs=expMatFiltered(), total=rs.length, size=EXP.matSize, pages=Math.max(1,Math.ceil(total/size));
    EXP.matPage=Math.max(0,Math.min(EXP.matPage,pages-1));
    const start=EXP.matPage*size, part=rs.slice(start,start+size);
    const tb=document.getElementById("tbExpMat");
    tb.innerHTML=part.map(r=>`<tr data-m-ym="${esc(r.ym)}" data-m-op="${esc(r.op)}">
      <td class="mono"><b>${esc(r.ym?ymLabel(r.ym):"未分類")}</b></td>
      <td><b>${esc(r.op||"未指定")}</b></td>
      <td class="num" style="color:var(--brand-deep)">${expFmt(r.misc_rmb)}</td>
      <td class="num">${expFmt(r.chg_twd)}</td>
      <td class="num" style="color:var(--orange-ink)">${expFmt(r.chg_rmb)}</td>
      <td class="num" style="color:${r.adv_rmb>0.005?"var(--red-ink)":"inherit"}">${expFmt(r.adv_rmb)}</td>
      <td class="num"><b>${expFmt(r.total_rmb)}</b></td>
      <td>
        <span class="tag p" style="height:20px;font-size:11px">雜 ${r.misc_n}</span>
        <span class="tag w" style="height:20px;font-size:11px">充 ${r.chg_n}</span>
        <span class="tag ${r.adv_n?"r":"n"}" style="height:20px;font-size:11px">預 ${r.adv_n}</span>
      </td>
      <td><span class="tag b">檢視明細</span></td>
    </tr>`).join("");
    document.getElementById("emExpMat").style.display=total?"none":"block";
    _setTxt("expMatFound",`符合 ${total} 組`);
    pgRender("expMat",{start,shown:part.length,total,page:EXP.matPage,pages,unit:"組"});
    tb.querySelectorAll("tr[data-m-op]").forEach(tr=>{
      tr.onclick=()=>openExpenseMatrixDrawer(tr.dataset.mYm, tr.dataset.mOp);
    });
  }else{
    const base=expListBase();
    _setTxt("expCatAll",base.length);
    _setTxt("expCatMisc",base.filter(x=>x.cat==="雜支").length);
    _setTxt("expCatChg",base.filter(x=>x.cat==="廣告充值").length);
    _setTxt("expCatAdv",base.filter(x=>x.cat==="預支").length);
    document.querySelectorAll("#expCatTabs [data-exp-cat]").forEach(b=>b.classList.toggle("on",b.dataset.expCat===EXP.cat));

    const ds=expListFiltered(), total=ds.length, size=EXP.listSize, pages=Math.max(1,Math.ceil(total/size));
    EXP.listPage=Math.max(0,Math.min(EXP.listPage,pages-1));
    const start=EXP.listPage*size, part=ds.slice(start,start+size);
    const tb=document.getElementById("tbExpList");
    tb.innerHTML=part.map(d=>`<tr data-rid="${esc(d._rid)}">
      <td class="mono">${esc(d.code||"—")}</td>
      <td class="mono">${esc(d.date||"—")}</td>
      <td class="mono">${esc(d.ym||"—")}</td>
      <td><b>${esc(d.op||"—")}</b></td>
      <td>${expCatTag(d.cat)}</td>
      <td>${esc(d.sub||"—")}</td>
      <td><span class="tag ${d.cur==="TW"?"w":"b"}">${esc(d.cur)}</span></td>
      <td class="num">${expFmt(d.amt)}</td>
      <td class="num">${d.rate||"—"}</td>
      <td class="num" style="color:${d.cat==="預支"?"var(--red-ink)":(d.cat==="廣告充值"?"var(--orange-ink)":"var(--brand-deep)")}"><b>${expFmt(d.eq_rmb)}</b></td>
      <td style="max-width:150px;overflow:hidden;text-overflow:ellipsis" title="${esc(d.card)}">${d.card?esc(d.card):'<span class="na-s">—</span>'}</td>
      <td style="max-width:190px;overflow:hidden;text-overflow:ellipsis" title="${esc(d.note)}">${d.note?esc(d.note):'<span class="na-s">—</span>'}</td>
      <td>
        <button type="button" class="btn sm" data-ed="${esc(d._rid)}">編輯</button>
        <button type="button" class="btn sm danger" data-del="${esc(d._rid)}">刪除</button>
      </td>
    </tr>`).join("");
    document.getElementById("emExpList").style.display=total?"none":"block";
    _setTxt("expListFound",`符合 ${total} 筆`);
    pgRender("expList",{start,shown:part.length,total,page:EXP.listPage,pages,unit:"筆"});
    tb.querySelectorAll("tr[data-rid]").forEach(tr=>tr.onclick=(e)=>{
      if(e.target.closest("button"))return;
      const d=EXP.items.find(x=>x._rid===tr.dataset.rid); if(d)openExpenseEntryDrawer(d);
    });
    tb.querySelectorAll("[data-ed]").forEach(b=>b.onclick=(e)=>{
      e.stopPropagation();
      const d=EXP.items.find(x=>x._rid===b.dataset.ed); if(d)openExpenseEntryDrawer(d);
    });
    tb.querySelectorAll("[data-del]").forEach(b=>b.onclick=(e)=>{
      e.stopPropagation();
      const d=EXP.items.find(x=>x._rid===b.dataset.del); if(d)deleteExpenseEntry(d);
    });
  }
}

async function loadExpenses(force){
  const apply=(d)=>{
    EXP.items=d.items||[]; EXP.matrix=d.matrix||[];
    EXP.yms=d.yms||[]; EXP.ops=d.ops||[]; EXP.cats=d.cats||["雜支","廣告充值","預支"];
    EXP.subs=d.subs||[]; EXP.cards=d.cards||[]; EXP.rates=d.rates||{}; EXP.ratePeriods=d.rate_periods||[]; EXP.spreads=d.spreads||[];
    EXP.loaded=true;
    fillExpFilters();
    renderExpense();
  };
  if(!force){
    const c=cacheLoad("expenses");
    if(c&&Array.isArray(c.matrix)&&Array.isArray(c.items))apply(c);
  }
  try{
    const res=await fetch(API_BASE+"/api/expenses"+(force?"?force=1":""),{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    apply(d);
    cacheSave("expenses",d);
    return d;
  }catch(e){
    console.error("loadExpenses failed",e);
    toast("讀取雜支帳本失敗："+e.message,true);
    return null;
  }
}

function openExpenseMatrixDrawer(ym, op){
  const all=EXP.items.filter(x=>x.ym===ym && x.op===op);
  const m=EXP.matrix.find(x=>x.ym===ym && x.op===op)||{misc_rmb:0,chg_rmb:0,chg_twd:0,adv_rmb:0,total_rmb:0,misc_n:0,chg_n:0,adv_n:0};
  let curCat="";

  const renderRows=()=>{
    const box=document.getElementById("expMatDrBody"); if(!box)return;
    document.querySelectorAll("[data-mdr-cat]").forEach(b=>b.classList.toggle("on",b.dataset.mdrCat===curCat));
    const list=curCat?all.filter(x=>x.cat===curCat):all;
    box.innerHTML=list.length?`<div class="tw"><table class="mini">
      <thead><tr><th>編號</th><th>日期</th><th>類別</th><th>細項</th><th>幣別</th><th class="num">原幣</th><th class="num">匯率</th><th class="num">折合 RMB</th><th>備註</th><th>操作</th></tr></thead>
      <tbody>${list.map(d=>`<tr>
        <td class="mono">${esc(d.code||"—")}</td>
        <td class="mono">${esc(d.date||"—")}</td>
        <td>${expCatTag(d.cat)}</td>
        <td>${esc(d.sub||"—")}</td>
        <td><span class="tag ${d.cur==="TW"?"w":"b"}">${esc(d.cur)}</span></td>
        <td class="num">${expFmt(d.amt)}</td>
        <td class="num">${d.rate||"—"}</td>
        <td class="num"><b>${expFmt(d.eq_rmb)}</b></td>
        <td style="max-width:190px;overflow:hidden;text-overflow:ellipsis" title="${esc(d.note)}">${esc(d.note||"—")}</td>
        <td>
          <button type="button" class="btn sm" data-mdr-ed="${esc(d._rid)}">編輯</button>
          <button type="button" class="btn sm danger" data-mdr-del="${esc(d._rid)}">刪除</button>
        </td>
      </tr>`).join("")}</tbody>
    </table></div>`:'<div class="empty">此分類下目前沒有紀錄。</div>';
    box.querySelectorAll("[data-mdr-ed]").forEach(b=>b.onclick=()=>{
      const it=EXP.items.find(x=>x._rid===b.dataset.mdrEd); if(it)openExpenseEntryDrawer(it);
    });
    box.querySelectorAll("[data-mdr-del]").forEach(b=>b.onclick=()=>{
      const it=EXP.items.find(x=>x._rid===b.dataset.mdrDel); if(it)deleteExpenseEntry(it,true);
    });
  };

  const html=`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px;flex-wrap:wrap">
      <div class="cov-line" style="flex:1">
        <b>${esc(op||"未指定")}</b> · 結算年月 <b>${esc(ym?ymLabel(ym):"未分類")}</b> · 共 <b>${all.length}</b> 筆（單表即時彙算）
      </div>
      <button type="button" class="btn pri sm" id="expMatDrAdd">＋ 新增此月單一筆</button>
    </div>
    <div class="up-sum" style="margin:0 0 14px">
      <div class="us"><div class="k">雜支 (=RMB)</div><div class="v" style="color:var(--brand-deep)">${expFmt(m.misc_rmb)}</div></div>
      <div class="us"><div class="k">廣告充值 (=RMB / TWD)</div><div class="v" style="font-size:15px;color:var(--orange-ink)">${expFmt(m.chg_rmb)} / ${expFmt(m.chg_twd)}</div></div>
      <div class="us"><div class="k">預支 (=RMB)</div><div class="v" style="color:${m.adv_rmb>0.005?"var(--red-ink)":"inherit"}">${expFmt(m.adv_rmb)}</div></div>
      <div class="us"><div class="k">合計折合 RMB</div><div class="v">${expFmt(m.total_rmb)}</div></div>
    </div>
    <div class="ov-ph-tabs" style="margin-bottom:10px">
      <button type="button" class="ov-ph-tab on" data-mdr-cat="">全部 <b>${all.length}</b></button>
      <button type="button" class="ov-ph-tab" data-mdr-cat="雜支">雜支 <b>${m.misc_n}</b></button>
      <button type="button" class="ov-ph-tab w" data-mdr-cat="廣告充值">廣告充值 <b>${m.chg_n}</b></button>
      <button type="button" class="ov-ph-tab r" data-mdr-cat="預支">預支 <b>${m.adv_n}</b></button>
    </div>
    <div id="expMatDrBody"></div>`;

  openDrawer(`${op} · ${ym?ymLabel(ym):"未分類"}`,"17 雜支帳本 · 營運商當月完整明細",html,null);
  document.getElementById("drawer").classList.add("wide");
  document.querySelectorAll("[data-mdr-cat]").forEach(b=>b.onclick=()=>{curCat=b.dataset.mdrCat;renderRows();});
  document.getElementById("expMatDrAdd").onclick=()=>openExpenseEntryDrawer(null,{op,ym,cat:curCat||"雜支"});
  renderRows();
}

function expMonthEndIso(ymStr){
  const m=String(ymStr||"").replace(/[^0-9]/g,"").slice(0,6);
  if(m.length!==6)return "";
  const y=Number(m.slice(0,4)), mo=Number(m.slice(4,6));
  if(!y||mo<1||mo>12)return "";
  const ld=new Date(y,mo,0).getDate();
  return `${y}-${String(mo).padStart(2,"0")}-${String(ld).padStart(2,"0")}`;
}
function expLookupSpread(opStr, dtStr, ymStr){
  const op=String(opStr||"").trim();
  const sps=EXP.spreads||[];
  if(!op||!sps.length)return {spread:0, rule:null};
  let dt=String(dtStr||"").trim().replace(/\//g,"-").slice(0,10);
  if(dt.length!==10)dt=expMonthEndIso(ymStr)||_fmtIsoDate(new Date());
  const hits=sps.filter(s=>{
    if(s.op_name!==op)return false;
    const ef=String(s.effective_from||"").slice(0,10);
    const et=String(s.effective_to||"").slice(0,10);
    return ef&&ef<=dt&&(!et||dt<=et);
  });
  if(!hits.length)return {spread:0, rule:null};
  hits.sort((a,b)=>`${b.effective_from||""}|${b.updated_at||""}|${b.record_id||""}`.localeCompare(`${a.effective_from||""}|${a.updated_at||""}|${a.record_id||""}`));
  return {spread:Number(hits[0].spread||0), rule:hits[0]};
}
function expLookupRate(dtStr, ymStr, opStr){
  const dt=String(dtStr||"").trim().replace(/\//g,"-").slice(0,10);
  const ym=String(ymStr||"").replace(/[^0-9]/g,"").slice(0,6)||(dt.length>=7?dt.slice(0,7).replace("-",""):"");
  const ps=EXP.ratePeriods||[];
  let baseRate=0, baseSrc="預設匯率";
  if(dt.length===10){
    const hit=ps.find(p=>p.start&&p.end&&p.start<=dt&&dt<=p.end&&p.rate>0);
    if(hit){baseRate=hit.rate; baseSrc=`時段 ${hit.start} ~ ${hit.end}`;}
  }
  if(!baseRate&&ym&&EXP.rates[ym]>0){baseRate=EXP.rates[ym]; baseSrc=`月份 ${ymLabel(ym)} 最新`;}
  if(!baseRate&&ps.length&&ps[0].rate>0){baseRate=ps[0].rate; baseSrc=`最新有效匯率（${ps[0].start||ymLabel(ps[0].ym)}）`;}
  if(!baseRate){baseRate=Object.values(EXP.rates)[0]||4.65;}
  const spHit=expLookupSpread(opStr, dt, ym);
  const sp=spHit.spread||0;
  const effRate=Math.round((baseRate+sp)*10000)/10000;
  const spTxt=sp===0?"0":(sp>0?`+${sp}`:String(sp));
  const src=spHit.rule
    ? `${baseSrc} · 真實結算匯率 ${baseRate} ${spTxt} = ${effRate}`
    : `${baseSrc} · 匯差 0（未設定）`;
  return {rate:effRate, baseRate, spread:sp, hasRule:!!spHit.rule, baseSrc, src};
}

function openExpenseEntryDrawer(item, prefill){
  const isEdit=!!item;
  const pf=prefill||{};
  const todayIso=_fmtIsoDate(new Date());
  let cat=isEdit?(item.cat||"雜支"):(pf.cat||EXP.cat||"雜支");
  const initOp=isEdit?(item.op||""):(pf.op||document.getElementById("expMatOp")?.value||document.getElementById("expListOp")?.value||EXP.ops[0]||"");
  const initDate=isEdit?_fmtIsoDate(_parseIsoDate(item.date)):todayIso;
  const initYm=isEdit?(item.ym||initDate.replace(/-/g,"").slice(0,6)):initDate.replace(/-/g,"").slice(0,6);
  const initSub=isEdit?(item.sub||""):(cat==="預支"?"預支":(cat==="廣告充值"?"信用卡廣告充值":"其他雜項"));
  const initCur=isEdit?(item.cur||"RMB"):(cat==="廣告充值"?"TW":"RMB");
  const initMatch=expLookupRate(initDate,initYm,initOp);
  const hasSavedBase=isEdit&&item.base_rate!=null&&Number(item.base_rate)>0;
  const initBaseRate=isEdit
    ? (initCur==="RMB"?1:(hasSavedBase?Number(item.base_rate):(item.rate||initMatch.baseRate)))
    : (initCur==="RMB"?1:initMatch.baseRate);
  const initSpread=isEdit
    ? (initCur==="RMB"?0:(hasSavedBase?Number(item.spread||0):0))
    : (initCur==="RMB"?0:initMatch.spread);
  const initSpreadTxt=initSpread>0?`+${initSpread}`:String(initSpread);
  const initAmt=isEdit?String(item.amt??""):"";
  const initCard=isEdit?(item.card||""):"";
  const initNote=isEdit?(item.note||""):"";

  const opList=[...new Set([...EXP.ops,...PERSON.filter(p=>p.role==="營運商").map(p=>p.name),initOp].filter(Boolean))].sort();
  const subList=[...new Set(["其他雜項","信用卡廣告充值","當月交店帳號費用","預支",...EXP.subs,initSub].filter(Boolean))];
  const cardList=[...new Set([...EXP.cards,initCard].filter(Boolean))].sort();

  const html=`
    <div class="sec">費用類別（寫入「17 雜支帳本」）</div>
    <div class="ov-ph-tabs" id="ef_cats" style="margin-bottom:12px">
      <button type="button" class="ov-ph-tab${cat==="雜支"?" on":""}" data-ef-cat="雜支">雜支</button>
      <button type="button" class="ov-ph-tab w${cat==="廣告充值"?" on":""}" data-ef-cat="廣告充值">廣告充值</button>
      <button type="button" class="ov-ph-tab r${cat==="預支"?" on":""}" data-ef-cat="預支">預支</button>
    </div>
    <div class="form">
      <label>營運商<span class="req">*</span></label>
      <select id="ef_op">
        <option value="">請選擇營運商</option>
        ${opList.map(o=>`<option value="${esc(o)}" ${o===initOp?"selected":""}>${esc(o)}</option>`).join("")}
      </select>
      <label>日期<span class="req">*</span></label>
      <input id="ef_date" type="date" value="${esc(initDate)}">
      <label>結算年月</label>
      <input id="ef_ym" class="ro" readonly value="${esc(initYm)}" placeholder="依日期自動生成" tabindex="-1">
      <label>細項分類</label>
      <select id="ef_sub">
        ${subList.map(o=>`<option value="${esc(o)}" ${o===initSub?"selected":""}>${esc(o)}</option>`).join("")}
      </select>
      <label id="ef_cur_lb">幣別<span class="req">*</span></label>
      <select id="ef_cur">
        <option value="RMB" ${initCur==="RMB"?"selected":""}>RMB（人民幣）</option>
        <option value="TW" ${initCur==="TW"?"selected":""}>TW（新台幣）</option>
      </select>
      <label>原幣金額<span class="req">*</span></label>
      <input id="ef_amt" type="number" step="0.01" value="${esc(initAmt)}" placeholder="輸入金額">
      <label id="ef_rate_lb">實際結算匯率</label>
      <input id="ef_rate" class="ro" readonly type="number" step="0.0001" value="${esc(initBaseRate)}" tabindex="-1">
      <label id="ef_spread_lb">匯差</label>
      <input id="ef_spread" class="ro" readonly type="text" value="${esc(initSpreadTxt)}" tabindex="-1">
      <label id="ef_prev_lb">即時折算</label>
      <div class="eq" id="ef_preview" style="margin:0">—</div>
      <label id="ef_card_lb">信用卡</label>
      <select id="ef_card">
        <option value="">無／不使用信用卡</option>
        ${cardList.map(c=>`<option value="${esc(c)}" ${c===initCard?"selected":""}>${esc(c)}</option>`).join("")}
      </select>
      <label>備註</label>
      <textarea id="ef_note" placeholder="例：叫貨、賣場廣告充值、營運商預支">${esc(initNote)}</textarea>
    </div>
    ${isEdit?`<div class="dr-danger"><span style="font-size:12.5px;color:var(--ink3)">編號：${esc(item.code)}</span>
      <button type="button" class="btn sm danger" id="ef_del">刪除此筆紀錄</button></div>`:""}`;

  openDrawer(
    isEdit?`編輯帳本紀錄 · ${item.code}`:"新增雜支帳本紀錄",
    "統一寫入 PostgreSQL「17 雜支帳本」，即時重算營運商月帳",
    html,
    async ()=>{
      const efBase=cat==="預支"?1:Number(document.getElementById("ef_rate").value||0);
      const efSp=cat==="預支"?0:Number(document.getElementById("ef_spread")?.value||0);
      const efEff=(cat==="預支"||document.getElementById("ef_cur").value==="RMB")?1:Math.round((efBase+efSp)*10000)/10000;
      const rec={
        cat,
        op:document.getElementById("ef_op").value.trim(),
        ym:document.getElementById("ef_ym").value.trim(),
        date:document.getElementById("ef_date").value.trim(),
        sub:document.getElementById("ef_sub").value.trim(),
        cur:cat==="預支"?"RMB":document.getElementById("ef_cur").value,
        amt:document.getElementById("ef_amt").value.trim(),
        rate:String(efEff),
        base_rate:cat==="預支"?"":(document.getElementById("ef_cur").value==="TW"?String(efBase):""),
        spread:cat==="預支"?"":(document.getElementById("ef_cur").value==="TW"?String(efSp):""),
        card:cat==="預支"?"":document.getElementById("ef_card").value,
        note:document.getElementById("ef_note").value.trim(),
        code:isEdit?(item.code||""):""
      };
      if(!rec.op){toast("請選擇營運商",true);return false;}
      if(!/^\d{6}$/.test(rec.ym)){toast("結算年月格式須為 6 碼 YYYYMM",true);return false;}
      if(!rec.date){toast("日期必填",true);return false;}
      if(!rec.amt||Number(rec.amt)===0){toast("請輸入有效金額",true);return false;}
      try{
        const url=isEdit?"/api/expenses/update":"/api/expenses/create";
        const body=isEdit?{record_id:item._rid,record:rec}:{record:rec};
        const res=await api(url,"POST",body);
        if(!res.ok)throw new Error(res.error||"儲存失敗");
        try{localStorage.removeItem(_CK+"expenses");}catch(_){}
        toast(isEdit?`已更新 ${item.code}`:`已新增 ${res.code||""}（${cat}）`);
        await loadExpenses(true);
        return true;
      }catch(e){
        toast("儲存失敗："+e.message,true);
        return false;
      }
    }
  );

  const curEl=document.getElementById("ef_cur"), amtEl=document.getElementById("ef_amt"),
        rateEl=document.getElementById("ef_rate"), spEl=document.getElementById("ef_spread"),
        ymEl=document.getElementById("ef_ym"),
        dateEl=document.getElementById("ef_date"), opEl=document.getElementById("ef_op"),
        subEl=document.getElementById("ef_sub"), cardEl=document.getElementById("ef_card"),
        prevEl=document.getElementById("ef_preview");
  let lastRateSrc=initCur==="TW"?(isEdit?(hasSavedBase?`實際結算匯率 ${initBaseRate} ${initSpreadTxt} 匯差`:"已存匯率快照"):initMatch.baseSrc):"";
  let lastHasRule=isEdit?hasSavedBase:initMatch.hasRule;

  const fmtSpTxt=(v)=>{
    const n=Number(v||0);
    return n>0?`+${n}`:String(n);
  };

  const applyPeriodRate=(forceReplace=true)=>{
    if(curEl.value!=="TW")return;
    const m=expLookupRate(dateEl.value,ymEl.value,opEl.value);
    if(forceReplace||!Number(rateEl.value)||Number(rateEl.value)===1){
      rateEl.value=String(m.baseRate);
      if(spEl)spEl.value=fmtSpTxt(m.spread);
      lastRateSrc=m.baseSrc;
      lastHasRule=m.hasRule;
    }
    updatePrev();
  };

  const updatePrev=()=>{
    const c=curEl.value, a=Number(amtEl.value||0);
    const baseRt=Number(rateEl.value||0);
    const sp=Number(spEl?.value||0);
    const effRt=Math.round((baseRt+sp)*10000)/10000;
    const spNote=lastHasRule?`匯差 ${fmtSpTxt(sp)}`:"匯差 0（未設定）";
    const srcTag=(c==="TW"&&lastRateSrc)?` <span style="font-size:11.5px;color:var(--ink3)">（${esc(lastRateSrc)} · ${esc(spNote)}）</span>`:"";
    if(!a){
      if(c==="TW"&&baseRt>0){
        const formula=sp!==0?`${baseRt} ${fmtSpTxt(sp)} = ${effRt}`:String(effRt);
        prevEl.innerHTML=`<span style="color:var(--ink3)">真實結算匯率 <b>${formula}</b> · 輸入金額後自動試算</span>${srcTag}`;
      }else{
        prevEl.innerHTML=`<span style="color:var(--ink3)">輸入金額後自動試算</span>${srcTag}`;
      }
      return;
    }
    if(c==="RMB"){
      prevEl.innerHTML=`<span>RMB <b>${expFmt(a)}</b></span><span class="op">→</span><span class="res ok">折合 RMB ${expFmt(a)}</span>`;
    }else if(effRt>0){
      const eq=Math.round((a/effRt)*100)/100;
      const rtTxt=sp!==0?`(${baseRt} ${fmtSpTxt(sp)} = <b>${effRt}</b>)`:`<b>${effRt}</b>`;
      prevEl.innerHTML=`<span>TWD <b>${expFmt(a)}</b></span><span class="op">÷</span><span>${rtTxt}</span><span class="op">=</span><span class="res ok">折合 RMB ${expFmt(eq)}</span>${srcTag}`;
    }else{
      prevEl.innerHTML='<span class="res bad">真實結算匯率須大於 0</span>';
    }
  };
  const syncCatUI=(autoDefaults)=>{
    document.querySelectorAll("#ef_cats [data-ef-cat]").forEach(b=>b.classList.toggle("on",b.dataset.efCat===cat));
    const isAdv=cat==="預支";
    ["ef_cur_lb","ef_cur","ef_rate_lb","ef_rate","ef_spread_lb","ef_spread","ef_card_lb","ef_card"].forEach(id=>{
      const el=document.getElementById(id); if(el)el.style.display=isAdv?"none":"";
    });
    if(isAdv){
      curEl.value="RMB"; rateEl.value="1"; if(spEl)spEl.value="0"; cardEl.value=""; lastRateSrc="";
      if(autoDefaults)subEl.value="預支";
    }else if(autoDefaults){
      if(cat==="廣告充值"){
        subEl.value="信用卡廣告充值"; curEl.value="TW";
        rateEl.readOnly=true; rateEl.classList.add("ro");
        applyPeriodRate(true);
      }else{
        subEl.value="其他雜項"; curEl.value="RMB"; lastRateSrc="";
        rateEl.value="1"; if(spEl)spEl.value="0"; rateEl.readOnly=true; rateEl.classList.add("ro");
      }
    }else{
      rateEl.readOnly=true; rateEl.classList.add("ro");
    }
    updatePrev();
  };
  document.querySelectorAll("#ef_cats [data-ef-cat]").forEach(b=>b.onclick=()=>{cat=b.dataset.efCat;syncCatUI(true);});
  curEl.onchange=()=>{
    rateEl.readOnly=true;rateEl.classList.add("ro");
    if(curEl.value==="RMB"){rateEl.value="1";if(spEl)spEl.value="0";lastRateSrc="";updatePrev();}
    else{
      applyPeriodRate(true);
    }
  };
  dateEl.onchange=()=>{
    if(dateEl.value&&dateEl.value.length>=7){
      ymEl.value=dateEl.value.slice(0,7).replace("-","");
    }
    applyPeriodRate(true);
  };
  opEl.onchange=()=>applyPeriodRate(true);
  amtEl.oninput=updatePrev;
  syncCatUI(false);
  const delBtn=document.getElementById("ef_del");
  if(delBtn&&item)delBtn.onclick=()=>deleteExpenseEntry(item,true);
}

async function deleteExpenseEntry(item,fromDrawer){
  if(!item||!item._rid){toast("缺少記錄 ID",true);return;}
  const ok=await uiConfirm({
    title:`刪除雜支紀錄「${item.code||item._rid}」`,
    msg:`營運商：${item.op}\n類別：${item.cat}\n日期：${item.date}\n金額：${item.cur} ${item.amt}`,
    okText:"確認刪除",
    danger:true,
    icon:"🗑"
  });
  if(!ok)return;
  try{
    const res=await api("/api/expenses/delete","POST",{record_id:item._rid});
    if(!res.ok)throw new Error(res.error||"刪除失敗");
    try{localStorage.removeItem(_CK+"expenses");}catch(_){}
    if(fromDrawer)closeDrawer();
    toast("已刪除："+(item.code||""));
    await loadExpenses(true);
  }catch(e){
    toast("刪除失敗："+e.message,true);
  }
}

function exportExpenseCsv(){
  const q=v=>'"'+String(v==null?"":v).replace(/"/g,'""')+'"';
  let lines=[], fname="17_雜支帳本.csv";
  if(EXP.view==="mat"){
    const rs=expMatFiltered();
    if(!rs.length){toast("目前沒有可匯出的月帳彙總",true);return;}
    const ymTag=document.getElementById("expMatYm")?.value||"全期";
    lines=[["結算年月","營運商","雜支(=RMB)","雜支筆數","廣告充值TWD","廣告充值(=RMB)","充值筆數","預支(=RMB)","預支筆數","合計折合RMB"].map(q).join(",")];
    rs.forEach(r=>lines.push([r.ym,r.op,r.misc_rmb,r.misc_n,r.chg_twd,r.chg_rmb,r.chg_n,r.adv_rmb,r.adv_n,r.total_rmb].map(q).join(",")));
    fname=`雜支帳本_營運商月總帳_${ymTag}.csv`;
  }else{
    const ds=expListFiltered();
    if(!ds.length){toast("目前沒有可匯出的流水帳明細",true);return;}
    const ymTag=document.getElementById("expListYm")?.value||"全期";
    lines=[["編號","日期","結算年月","營運商","費用類別","細項分類","幣別","原幣金額","匯率","台幣TWD","折合RMB","信用卡","備註"].map(q).join(",")];
    ds.forEach(d=>lines.push([d.code,d.date,d.ym,d.op,d.cat,d.sub,d.cur,d.amt,d.rate,d.twd,d.eq_rmb,d.card,d.note].map(q).join(",")));
    fname=`17_雜支帳本_明細_${EXP.cat||"全部"}_${ymTag}.csv`;
  }
  const blob=new Blob(["\uFEFF"+lines.join("\r\n")],{type:"text/csv;charset=utf-8"});
  const a=document.createElement("a");a.href=URL.createObjectURL(blob);a.download=fname;a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1500);
}

(function initExpenseBindings(){
  document.querySelectorAll("[data-exp-view]").forEach(b=>b.onclick=()=>{EXP.view=b.dataset.expView;renderExpense();});
  document.querySelectorAll("#expCatTabs [data-exp-cat]").forEach(b=>b.onclick=()=>{EXP.cat=b.dataset.expCat;EXP.listPage=0;renderExpense();});
  document.getElementById("expAdd").onclick=()=>openExpenseEntryDrawer(null);
  document.getElementById("expExport").onclick=exportExpenseCsv;
  ["expMatQ","expMatYm","expMatOp"].forEach(id=>document.getElementById(id).oninput=()=>{EXP.matPage=0;renderExpense();});
  ["expListQ","expListYm","expListOp","expListCur","expListCard"].forEach(id=>document.getElementById(id).oninput=()=>{EXP.listPage=0;renderExpense();});
  document.getElementById("expMatReset").onclick=()=>{["expMatQ","expMatYm","expMatOp"].forEach(id=>document.getElementById(id).value="");EXP.matPage=0;renderExpense();};
  document.getElementById("expListReset").onclick=()=>{["expListQ","expListYm","expListOp","expListCur","expListCard"].forEach(id=>document.getElementById(id).value="");EXP.cat="";EXP.listPage=0;renderExpense();};
  document.getElementById("expMatPrev").onclick=()=>{EXP.matPage=Math.max(0,EXP.matPage-1);renderExpense();};
  document.getElementById("expMatNext").onclick=()=>{EXP.matPage++;renderExpense();};
  document.getElementById("expMatSize").onchange=e=>{EXP.matSize=Number(e.target.value)||20;EXP.matPage=0;renderExpense();};
  document.getElementById("expListPrev").onclick=()=>{EXP.listPage=Math.max(0,EXP.listPage-1);renderExpense();};
  document.getElementById("expListNext").onclick=()=>{EXP.listPage++;renderExpense();};
  document.getElementById("expListSize").onchange=e=>{EXP.listSize=Number(e.target.value)||20;EXP.listPage=0;renderExpense();};
})();
