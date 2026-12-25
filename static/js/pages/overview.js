/* ================================================================
   營運總覽引擎（100% 真實資料驅動：關鍵 KPI、互動圖表、待辦事項、重要提醒）
   ================================================================ */
let OV_BATCH=null, _ovYmInit=false, _ovBatchSeq=0;
const OV_PH={tab:"need",shopOnly:false,page:0,size:12};

function _ovRefresh(){
  try{ renderOverview(); }catch(e){ console.warn("renderOverview",e); }
}

async function loadOverviewBatch(force, ymOverride){
  const reqSeq=++_ovBatchSeq;
  const sel=document.getElementById("ovYm");
  const ym=(ymOverride!==undefined)?ymOverride:(sel?sel.value:"");
  const ck="ov-batch-"+(ym||"all");
  if(!force){
    const c=cacheLoad(ck);
    if(c){
      OV_BATCH=c;
      fillOverviewYm(c);
      _ovRefresh();
    }
  }
  try{
    const url=API_BASE+"/api/batch-withdraw?ym="+encodeURIComponent(ym)+"&settle=&op="+(force?"&force=1":"");
    const r=await fetch(url,{cache:"no-store"});
    const d=await r.json();
    if(reqSeq!==_ovBatchSeq)return OV_BATCH;
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    OV_BATCH=d;
    cacheSave(ck,d);
    fillOverviewYm(d);
    _ovRefresh();
    return d;
  }catch(e){
    if(reqSeq!==_ovBatchSeq)return OV_BATCH;
    console.warn("loadOverviewBatch failed",e);
    _ovRefresh();
    return null;
  }
}

function fillOverviewYm(d){
  const sel=document.getElementById("ovYm");
  if(!sel||!d)return;
  const yms=(d.yms||[]).slice().sort().reverse();
  const cur=sel.value;
  sel.innerHTML='<option value="">全部年月（全期累計）</option>'
    +yms.map(y=>`<option value="${esc(y)}">${esc(ymLabel(y))}</option>`).join("");
  if(_ovYmInit && (cur==="" || yms.includes(cur))){
    sel.value=cur;
  }else{
    sel.value="";
    if(yms.length)_ovYmInit=true;
  }
}

function _ovShortMoney(n){
  const a=Math.abs(Number(n||0));
  if(a>=1e6) return (n<0?"-":"")+(a/1e6).toFixed(2)+"M";
  if(a>=1e4) return (n<0?"-":"")+(a/1e4).toFixed(1)+"萬";
  return _fmtInt(n);
}

function renderOverview(){
  const d=OV_BATCH;
  const selYm=document.getElementById("ovYm")?.value||"";
  const T=(d&&d.total)||{};
  const rows=(d&&d.rows)||[];
  const hasBatch=!!(d&&d.ok);

  // 副標動態顯示資料庫來源、總賣場數與統計範圍
  const ymTxt=selYm?ymLabel(selYm):"全期累計";
  _setTxt("ovSub",`目前資料源：PostgreSQL 本地資料庫 · ${SHOP.length||"—"} 家賣場 · 統計範圍：${ymTxt}`);

  // 1. 四格核心經營 KPI
  const kpiEl=document.getElementById("ovKpis");
  if(kpiEl){
    const actAbs=Math.abs(Number(T.actual||0));
    const openVal=Number(T.opening||0);
    const wdVal=Number(T.withdrawn||0);
    const remVal=Number(T.remain||0);
    const pool=Math.max(0, actAbs + openVal);
    const pct=pool>0?Math.min(100,Math.round(wdVal/pool*100)):(wdVal>0?100:0);
    const overRows=rows.filter(r=>Number(r.remain||0)>0.005);
    const pendRows=rows.filter(r=>Number(r.remain||0)<-0.005);
    const nInc=(d&&d.n_inc)||0, nWlt=(d&&d.n_wlt)||0, nBat=((d&&d.batches)||[]).length;

    kpiEl.innerHTML=
      kpiCard({
        ttl:"本期營業額",c:"#3B82F6",s:"#EAF2FE",ic:KIC.turn,
        vc:"var(--ink)",val:hasBatch?kpiNum(T.turnover):"—",
        pc:"b",pill:ymTxt,
        side:hasBatch?(nInc?`已彙整 ${nInc} 份進帳報表（${rows.length} 賣場）`:"本期尚未匯入進帳報表"):"載入中…"
      })
     +kpiCard({
        ttl:"錢包實際入款",c:"#6C5CE7",s:"#F1EEFF",ic:KIC.coin,
        vc:"var(--brand-deep)",val:hasBatch?kpiNum(T.actual):"—",
        pc:"p",pill:nBat?`${nBat} 個批次`:"待匯入",
        side:hasBatch?(nWlt?`已彙整 ${nWlt} 份錢包報表（負數為入款方向）`:"本期尚未匯入錢包報表"):"載入中…"
      })
     +kpiCard({
        ttl:"已提領金額",c:"#0E8A5F",s:"#E7F7EF",ic:KIC.wd,
        vc:"var(--green-ink)",val:hasBatch?kpiNum(wdVal):"—",
        pc:pct>=95?"g":(pct>0?"p":"n"),pill:hasBatch?`進度 ${pct}%`:"—",
        side:hasBatch?`<div class="mstack" title="提領進度 ${pct}%"><i style="width:${pct}%;background:#0E8A5F"></i></div><span>含提款＋手續費（共 ${WD.items.length} 筆明細）</span>`:"載入中…"
      })
     +kpiCard({
        ttl:"未提領餘額",c:overRows.length?"#DC3B2E":"#F79009",s:overRows.length?"#FDECEA":"#FFF6E5",ic:KIC.rem,
        vc:overRows.length?"var(--red-ink)":"var(--orange-ink)",val:hasBatch?kpiNum(remVal):"—",
        pc:overRows.length?"r":(pendRows.length?"w":"g"),
        pill:hasBatch?(overRows.length?`多領 ${overRows.length} 家`:(pendRows.length?`待提 ${pendRows.length} 家`:"已全數結清")):"—",
        side:hasBatch?(Math.abs(openVal)>0.005?`含期初結轉 ${fmt0(openVal)} · 負數為尚待提領`:"負數＝尚待提領，正數＝多領異常"):"載入中…"
      });
  }

  // 2. 各營運商資金提領進度圖表（點擊直達批次提領）
  const opBox=document.getElementById("ovOpChart");
  if(opBox){
    if(!hasBatch){
      opBox.innerHTML='<div class="ov-empty">正在載入營運商資金資料…</div>';
    }else if(!rows.length){
      opBox.innerHTML='<div class="ov-empty">此區間尚無進帳或錢包報表資料，請先至「上傳報表」匯入。</div>';
      _setTxt("ovOpSub","0 位營運商");
    }else{
      const map=new Map();
      rows.forEach(r=>{
        const key=(r.op||"未指派營運商").trim()||"未指派營運商";
        if(!map.has(key))map.set(key,{op:key,shops:0,turn:0,act:0,open:0,wd:0,rem:0,over:0});
        const g=map.get(key);
        g.shops++;
        g.turn+=Number(r.turnover||0);
        g.act+=Number(r.actual||0);
        g.open+=Number(r.opening||0);
        g.wd+=Number(r.withdrawn||0);
        g.rem+=Number(r.remain||0);
        if(Number(r.remain||0)>0.005)g.over++;
      });
      const list=[...map.values()].sort((a,b)=>Math.abs(b.act)-Math.abs(a.act)||b.turn-a.turn);
      _setTxt("ovOpSub",`共 ${list.length} 位營運商 · 點擊可切換至批次提領檢視明細`);
      const maxScale=Math.max(1,...list.map(g=>Math.max(Math.abs(g.act)+Math.max(0,g.open), g.wd, Math.abs(g.rem))));
      opBox.innerHTML='<div class="ov-op-list">'+list.slice(0,8).map(g=>{
        const pool=Math.max(0,Math.abs(g.act)+g.open);
        const pct=pool>0?Math.min(100,Math.round(g.wd/pool*100)):(g.wd>0?100:0);
        const barTotal=Math.max(pool,g.wd,1);
        const wdW=Math.min(100, (g.wd/barTotal)*100);
        const remPending=g.rem<-0.005?Math.abs(g.rem):0;
        const remW=Math.min(100-wdW, (remPending/barTotal)*100);
        const overW=g.rem>0.005?Math.min(100,(g.rem/barTotal)*100):0;
        const relScale=Math.max(18, Math.round((barTotal/maxScale)*100));
        return `<button type="button" class="ov-op-row" data-ov-op="${esc(g.op)}">
          <div class="ov-op-top">
            <span class="ov-op-name">${esc(g.op)}
              <span class="tag n" style="height:20px;font-size:11px">${g.shops} 賣場</span>
              ${g.over?`<span class="tag r" style="height:20px;font-size:11px">多領 ${g.over}</span>`:""}
            </span>
            <span class="ov-op-meta">營業額 ${fmt0(g.turn)}</span>
          </div>
          <div class="ov-op-bar" title="實際入款 ${fmt0(g.act)}｜已提領 ${fmt0(g.wd)}｜未提領 ${fmt0(g.rem)}">
            <div style="width:${relScale}%;display:flex;height:100%;gap:1.5px;border-radius:999px;overflow:hidden">
              ${wdW>0?`<i style="width:${wdW.toFixed(1)}%;background:#6C5CE7"></i>`:""}
              ${remW>0?`<i style="width:${remW.toFixed(1)}%;background:#F79009"></i>`:""}
              ${overW>0?`<i style="width:${overW.toFixed(1)}%;background:#DC3B2E"></i>`:""}
            </div>
          </div>
          <div class="ov-op-nums">
            <span>入款 <b>${fmt0(g.act)}</b></span>
            <span>已提 <b>${fmt0(g.wd)}</b></span>
            <span>未提 <b style="color:${g.rem>0.005?"var(--red-ink)":(g.rem<-0.005?"var(--orange-ink)":"var(--green-ink)")}">${fmt0(g.rem)}</b></span>
            <span class="ov-pct">${pct}%</span>
          </div>
        </button>`;
      }).join("")+'</div>'
      +(list.length>8?`<div class="hint" style="margin-top:8px">顯示前 8 位主要營運商，其餘 ${list.length-8} 位請點右上「查看批次提領」。</div>`:"");
      opBox.querySelectorAll("[data-ov-op]").forEach(btn=>{
        btn.onclick=()=>{
          const opName=btn.dataset.ovOp;
          go("batch");
          setTimeout(()=>{
            const ymEl=document.getElementById("bwYm");
            const opEl=document.getElementById("bwOp");
            if(ymEl&&selYm&&[...ymEl.options].some(o=>o.value===selYm)) ymEl.value=selYm;
            if(opEl&&opName&&opName!=="未指派營運商"&&[...opEl.options].some(o=>o.value===opName)) opEl.value=opName;
            loadBatchWithdraw(false);
          },120);
        };
      });
    }
  }

  // 3. 資金流向拆解 + 月度趨勢 SVG 柱狀圖
  const flowBox=document.getElementById("ovFlowChart");
  if(flowBox){
    const incRows=(INC.items||[]).filter(x=>!selYm||x.ym===selYm);
    const incRev=incRows.reduce((a,b)=>a+(Number(b.rev)||0),0);
    const incCost=Math.abs(incRows.reduce((a,b)=>a+(Number(b.cost)||0),0));
    const incNet=incRows.reduce((a,b)=>a+(Number(b.net)||0),0);
    const wltAct=Math.abs(Number(T.actual||0));
    const wdAmt=Number(T.withdrawn||0);
    const remAbs=Number(T.remain||0)<-0.005?Math.abs(Number(T.remain||0)):0;
    const flowMax=Math.max(1, incRev, incNet, wltAct, wdAmt, remAbs);

    const flowRow=(lbl,val,color,disp)=>`<div class="ov-flow-row">
      <span class="ov-flow-lbl">${lbl}</span>
      <div class="ov-flow-trk"><div class="ov-flow-fill" style="width:${Math.min(100,Math.round(Math.abs(val)/flowMax*100))}%;background:${color}"></div></div>
      <span class="ov-flow-val">${disp}</span>
    </div>`;

    const flowHtml=(incRows.length||hasBatch)
      ? `<div class="ov-flow">
          ${flowRow("營業額總計",incRev,"#3B82F6",fmt0(incRev))}
          ${flowRow("平台總花費",incCost,"#DC3B2E",incCost?"-"+fmt0(incCost):"—")}
          ${flowRow("全部入帳額",incNet,"#0891B2",fmt0(incNet))}
          ${flowRow("錢包實際入款",wltAct,"#6C5CE7",fmt0(T.actual||0))}
          ${flowRow("已提領金額",wdAmt,"#0E8A5F",fmt0(wdAmt))}
          ${flowRow("尚待提領",remAbs,"#F79009",remAbs?fmt0(T.remain):"—")}
        </div>`
      : '<div class="ov-empty" style="padding:14px">尚無進帳與錢包彙整資料</div>';

    // 按月份彙總營業額與錢包入款（最多近 6 個月）
    const mMap=new Map();
    (INC.items||[]).forEach(x=>{
      if(!x.ym)return;
      if(!mMap.has(x.ym))mMap.set(x.ym,{ym:x.ym,rev:0,wlt:0});
      mMap.get(x.ym).rev+=Number(x.rev||0);
    });
    (WLT.items||[]).forEach(x=>{
      if(!x.ym)return;
      if(!mMap.has(x.ym))mMap.set(x.ym,{ym:x.ym,rev:0,wlt:0});
      mMap.get(x.ym).wlt+=Math.abs(Number(x.exp||0));
    });
    const months=[...mMap.values()].sort((a,b)=>a.ym.localeCompare(b.ym)).slice(-6);
    let chartSvg='<div class="ov-empty" style="padding:16px">匯入進帳或錢包報表後將自動顯示月度趨勢圖</div>';
    if(months.length){
      const W=420,H=146,pL=8,pR=8,pT=22,pB=26;
      const plotW=W-pL-pR, plotH=H-pT-pB;
      const maxV=Math.max(1,...months.map(m=>Math.max(m.rev,m.wlt)));
      const slot=plotW/months.length;
      const bw=Math.min(26, Math.max(12, slot*0.28));
      const bars=months.map((m,i)=>{
        const cx=pL+slot*i+slot/2;
        const h1=Math.max(2, (m.rev/maxV)*plotH);
        const h2=Math.max(2, (m.wlt/maxV)*plotH);
        const y1=pT+plotH-h1, y2=pT+plotH-h2;
        const lbl=m.ym.length===6?(m.ym.slice(0,4)+"/"+m.ym.slice(4)):m.ym;
        const active=selYm===m.ym;
        return `<g>
          ${active?`<rect x="${(cx-slot*0.42).toFixed(1)}" y="4" width="${(slot*0.84).toFixed(1)}" height="${H-8}" rx="8" fill="#F1EEFF" opacity=".7"/>`:""}
          <rect x="${(cx-bw-2).toFixed(1)}" y="${y1.toFixed(1)}" width="${bw.toFixed(1)}" height="${h1.toFixed(1)}" rx="4" fill="#3B82F6">
            <title>${esc(lbl)} 營業額：${fmt0(m.rev)}</title>
          </rect>
          <text x="${(cx-bw/2-2).toFixed(1)}" y="${(y1-5).toFixed(1)}" text-anchor="middle" font-size="9.5" font-weight="600" fill="#3B82F6">${esc(_ovShortMoney(m.rev))}</text>
          <rect x="${(cx+2).toFixed(1)}" y="${y2.toFixed(1)}" width="${bw.toFixed(1)}" height="${h2.toFixed(1)}" rx="4" fill="#6C5CE7">
            <title>${esc(lbl)} 錢包入款：${fmt0(m.wlt)}</title>
          </rect>
          <text x="${(cx+bw/2+2).toFixed(1)}" y="${(y2-5).toFixed(1)}" text-anchor="middle" font-size="9.5" font-weight="600" fill="#6C5CE7">${esc(_ovShortMoney(m.wlt))}</text>
          <text x="${cx.toFixed(1)}" y="${H-8}" text-anchor="middle" font-size="10.5" font-weight="${active?"700":"500"}" fill="${active?"#4B3FD1":"#6E6E85"}">${esc(lbl)}</text>
        </g>`;
      }).join("");
      chartSvg=`<div class="ov-svg-wrap"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="各月份營業額與錢包入款對比柱狀圖">
        <line x1="${pL}" y1="${pT+plotH}" x2="${W-pR}" y2="${pT+plotH}" stroke="#E6E6F0" stroke-width="1"/>
        ${bars}
      </svg></div>`;
    }
    flowBox.innerHTML=flowHtml
      +`<div class="ov-sub-sec"><span>月度營業額 vs 錢包入款</span>
          <span class="ov-legend"><span><i style="background:#3B82F6"></i>營業額</span><span><i style="background:#6C5CE7"></i>錢包入款</span></span>
        </div>`
      +chartSvg;
  }

  // 4. 待辦事項（動態偵測，點擊可直達處理；對帳單與稅單改採 PostgreSQL 全庫統計）
  const stlTotal=(STL_STATS&&STL_STATS.total_count!=null)?STL_STATS.total_count:STL.length;
  const stlBad=(STL_STATS&&STL_STATS.pending_count!=null)?STL_STATS.pending_count:STL.filter(s=>s.檢核結果!=="已歸檔").length;
  const txSum=(TX_PAGE&&TX_PAGE.summary)||null;
  const taxTotal=(txSum&&txSum.total_all!=null)?txSum.total_all:(TX_PAGE.total!=null?TX_PAGE.total:TAX.length);
  const taxBad=(txSum&&txSum.total_all!=null&&txSum.ok_all!=null)?(txSum.total_all-txSum.ok_all):((txSum&&!txSum.filtered&&txSum.total_all!=null)?(txSum.total_all-(txSum.ok_count||0)):TAX.filter(t=>t.result!=="已歸檔").length);
  const incBad=(INC.items||[]).filter(r=>r.ck_ok===false).length;
  const wltBad=(WLT.items||[]).filter(r=>r.ck_ok===false).length;
  const totalDocBad=stlBad+taxBad+incBad+wltBad;

  const pendWdRows=rows.filter(r=>Number(r.remain||0)<-0.005);
  const pendWdSum=pendWdRows.reduce((a,r)=>a+Math.abs(Number(r.remain||0)),0);
  const gapRows=rows.filter(r=>(r.no_wlt&&r.no_wlt.length)||(r.no_wd&&r.no_wd.length));
  const missShops=SHOP.filter(s=>!s.full);
  const noTelPe=PERSON.filter(p=>!p.tel);
  const noAcctBk=BANK.filter(b=>!b.acct);

  // 門號儲值到期掃描（供待辦事項＋右側「門號儲值提醒」共用）
  const phAnalyzed=PHONE.map((p,idx)=>({p,idx,di:phoneDueInfo(p)}));
  const phOver=phAnalyzed.filter(x=>x.di.status==="overdue");
  const phSoon=phAnalyzed.filter(x=>x.di.status==="soon");
  const phNeed=[...phOver,...phSoon].sort((a,b)=>{
    const sa=(a.p.shops&&a.p.shops.length)?0:1, sb=(b.p.shops&&b.p.shops.length)?0:1;
    if(sa!==sb)return sa-sb;                     // 優先提醒已綁定賣場的門號
    return (a.di.days??9999)-(b.di.days??9999);  // 依最急迫到期天數排序
  });
  const phNoDate=phAnalyzed.filter(x=>x.di.status==="nodate");
  const phExactCount=phAnalyzed.filter(x=>x.p.stat==="使用中"&&x.p.next_date).length;
  const phEstCount=phNeed.filter(x=>x.di.est).length;

  const openPhoneFilter=(dueVal)=>{
    go("phone");
    ["phQ","phStat","phTel","phType","phLink","phDue"].forEach(id=>{
      const el=document.getElementById(id); if(el)el.value="";
    });
    const st=document.getElementById("phStat"), du=document.getElementById("phDue");
    if(st)st.value="使用中";
    if(du)du.value=dueVal||"";
    state.ph.page=0;renderPhone();
  };

  const todos=[
    {
      done:hasBatch && pendWdRows.length===0,
      lvl:"md",
      title:pendWdRows.length?`${pendWdRows.length} 家賣場尚有未提領餘額（${fmt0(pendWdSum)}）`:"當期賣場提領皆已結清",
      desc:pendWdRows.length?"建議於「批次提領」核對各批金額後，透過「新增提領」回寫實匯紀錄。":"目前篩選區間無待提領餘額。",
      btn:pendWdRows.length?"去核對提領":"查看批次提領",
      act:()=>go("batch")
    },
    {
      done:PHONE.length>0 && phNeed.length===0,
      lvl:phOver.length?"hi":"md",
      title:phNeed.length?`${phNeed.length} 支門號需儲值／續約（逾期 ${phOver.length} · 7天內 ${phSoon.length}）`:"使用中門號皆無 7 天內到期風險",
      desc:phNeed.length
        ?`其中 ${phNeed.filter(x=>x.p.shops&&x.p.shops.length).length} 支已綁定賣場，建議優先儲值避免門號停話收不到驗證碼。`
        :(phNoDate.length?`另有 ${phNoDate.length} 支預付卡尚未填寫儲值日期。`:"所有已填日期之使用中門號均在 7 天效期以上。"),
      btn:phNeed.length?"檢視待儲值":"查看門號",
      act:()=>openPhoneFilter(phNeed.length?"need":"")
    },
    {
      done:totalDocBad===0,
      lvl:"hi",
      title:totalDocBad?`${totalDocBad} 份單據勾稽待確認`:"四類單據勾稽全數通過",
      desc:totalDocBad
        ?`對帳單 ${stlBad} · 稅單 ${taxBad} · 進帳 ${incBad} · 錢包 ${wltBad}，請點檢未通過條目。`
        :"對帳單、稅單、進帳報表與錢包報表檢核皆無異常。",
      btn:totalDocBad?"前往核對":"查看對帳單",
      act:()=>{
        if(stlBad) go("stl");
        else if(taxBad) go("tax");
        else if(incBad) go("inc");
        else if(wltBad) go("wlt");
        else go("stl");
      }
    },
    {
      done:hasBatch && gapRows.length===0,
      lvl:"lo",
      title:gapRows.length?`${gapRows.length} 家賣場有批次報表／提領缺口`:"批次錢包與提領紀錄齊套",
      desc:gapRows.length?"部分賣場已有錢包金額但尚未登錄提領明細（或缺少對應批次錢包檔）。":"各批次錢包與提領紀錄對應完整。",
      btn:gapRows.length?"上傳補件":"上傳報表",
      act:()=>go("upload")
    },
    {
      done:SHOP.length>0 && missShops.length===0,
      lvl:"md",
      title:missShops.length?`${missShops.length} 家賣場五維資料尚待補齊`:"全站賣場五維資料齊全",
      desc:missShops.length?"缺公司／營運商／業務／銀行／門號會影響自動歸帳與提領帶入，建議優先補齊。":`全部 ${SHOP.length} 家賣場五維皆已完整綁定。`,
      btn:"去補齊賣場",
      act:()=>{
        go("shop");
        const el=document.getElementById("shDim");
        if(el){el.value="miss";state.sh.page=0;renderShop();}
      }
    },
    {
      done:(PERSON.length>0||BANK.length>0) && noTelPe.length===0 && noAcctBk.length===0,
      lvl:"lo",
      title:(noTelPe.length||noAcctBk.length)?`底冊缺漏：人員缺電話 ${noTelPe.length} 筆 · 銀行缺帳號 ${noAcctBk.length} 筆`:"人員電話與銀行帳號底冊完整",
      desc:(noTelPe.length||noAcctBk.length)?"完整維護聯絡方式與收款帳號可減少提領作業人工確認成本。":"02 人員與 03 銀行帳戶關鍵欄位皆已填妥。",
      btn:noAcctBk.length?"補銀行帳號":"補人員資料",
      act:()=>go(noAcctBk.length?"bank":"person")
    }
  ];
  const openCount=todos.filter(t=>!t.done).length;
  _setTxt("ovTodoBadge",openCount?`待處理 ${openCount} 項`:"全部完成");
  const todoBox=document.getElementById("ovTodos");
  if(todoBox){
    todoBox.innerHTML='<div class="ov-todo-list">'+todos.map((t,i)=>`<div class="ov-todo${t.done?" done":""}">
      <span class="ov-todo-dot ${t.done?"ok":t.lvl}" aria-hidden="true"></span>
      <div class="ov-todo-body">
        <div class="ov-todo-t">${t.done?"✓ ":""}${esc(t.title)}</div>
        <div class="ov-todo-d">${esc(t.desc)}</div>
      </div>
      <button type="button" class="btn sm" data-ov-todo="${i}">${esc(t.btn)}</button>
    </div>`).join("")+'</div>';
    todoBox.querySelectorAll("[data-ov-todo]").forEach(btn=>{
      btn.onclick=()=>{ const fn=todos[Number(btn.dataset.ovTodo)]?.act; if(fn)fn(); };
    });
  }

  // 4b. 全寬門號儲值提醒卡片（多欄緊湊網格＋卡片內無捲動條分頁，一次看 12 支）
  const phBox=document.getElementById("ovPhoneBox");
  if(phBox){
    if(!PHONE.length){
      phBox.innerHTML='<div class="ov-empty">正在載入 04 門號儲值資料…</div>';
    }else{
      const activePre=PHONE.filter(p=>p.stat==="使用中"&&p.type==="預付卡").length;
      const boundNeed=phNeed.filter(x=>x.p.shops&&x.p.shops.length).length;
      _setTxt("ovPhoneSub",`使用中預付卡 ${activePre} 支 · 7 天內到期規則 · 點任一門號可直接登記儲值`);

      let src=OV_PH.tab==="overdue"?phOver:(OV_PH.tab==="soon"?phSoon:(OV_PH.tab==="nodate"?phNoDate:phNeed));
      if(OV_PH.shopOnly) src=src.filter(x=>x.p.shops&&x.p.shops.length);
      const total=src.length;
      const pages=Math.max(1,Math.ceil(total/OV_PH.size));
      if(OV_PH.page>pages-1)OV_PH.page=pages-1;
      if(OV_PH.page<0)OV_PH.page=0;
      const start=OV_PH.page*OV_PH.size;
      const slice=src.slice(start,start+OV_PH.size);

      const gridHtml=slice.length
        ? '<div class="ov-ph-grid">'+slice.map(x=>{
            const hasShop=!!(x.p.shops&&x.p.shops.length);
            const sh=hasShop?x.p.shops[0]+(x.p.shops.length>1?` +${x.p.shops.length-1}`:""):"未綁賣場";
            const cls=x.di.status==="overdue"?" r":(x.di.status==="soon"?" w":"");
            const badge=x.di.status==="overdue"
              ? `<span class="tag r" style="height:20px;font-size:11px;flex:none">逾期 ${Math.abs(x.di.days)} 天</span>`
              : (x.di.status==="soon"
                ? `<span class="tag w" style="height:20px;font-size:11px;flex:none">${x.di.days===0?"今日到期":`剩 ${x.di.days} 天`}</span>`
                : `<span class="tag n" style="height:20px;font-size:11px;flex:none">未填日期</span>`);
            return `<button type="button" class="ov-ph-tile${cls}" data-ov-ph-idx="${x.idx}" title="點擊開啟編輯抽屜，可一鍵登記今日儲值 +1 個自然月">
              <div class="ov-ph-t1">
                <span class="ov-ph-num">${esc(x.p.num)}${hasShop?'<span class="tag b" style="height:18px;padding:0 6px;font-size:10.5px">賣場</span>':""}</span>
                ${badge}
              </div>
              <div class="ov-ph-t2">
                <span class="ov-ph-meta">${esc(x.p.name||x.p.owner||"未填")} · ${esc(x.p.tel||"—")} · ${esc(sh)}</span>
                <span class="ov-ph-dt">${esc(x.di.due||"—")}</span>
              </div>
            </button>`;
          }).join("")+'</div>'
        : `<div class="ov-alert ok" style="margin-bottom:0"><div class="ov-alert-body"><div class="ov-alert-t">目前篩選條件下無需儲值門號</div><div>${OV_PH.tab==="soon"?"未來 7 天內沒有即將到期的使用中門號。":"所有門號皆在效期內。"}</div></div></div>`;

      const footHtml=total>OV_PH.size
        ? `<div class="ov-ph-foot">
            <button type="button" class="btn sm" id="ovPhPrev" ${OV_PH.page<=0?"disabled":""}>← 上一頁</button>
            <span class="ov-ph-pg">第 ${OV_PH.page+1} / ${pages} 頁</span>
            <button type="button" class="btn sm" id="ovPhNext" ${OV_PH.page>=pages-1?"disabled":""}>下一頁 →</button>
            <span class="ov-ph-range">顯示第 ${start+1}–${start+slice.length} 支，共 ${total} 支（無捲動條分頁）</span>
          </div>`
        : (total?`<div class="hint" style="margin-top:8px">共 ${total} 支（已全部顯示，點擊任一卡片即可登記儲值）。</div>`:"");

      const noteHtml=(phExactCount===0&&phEstCount>0)
        ? `<div class="ov-ph-note">提示：「04 門號」的 <b>下次儲值/續約日</b> 目前尚未寫入，現暫依 <b>儲值/月租起始日 + 1 個自然月</b> 推算。</div>`
        : "";

      phBox.innerHTML=`
        <div class="ov-ph-bar">
          <div class="ov-ph-tabs" role="tablist" aria-label="門號儲值狀態篩選">
            <button type="button" class="ov-ph-tab${OV_PH.tab==="need"?" on":""}" data-ov-ph-tab="need">全部需儲值 <b>${phNeed.length}</b></button>
            <button type="button" class="ov-ph-tab r${OV_PH.tab==="overdue"?" on":""}" data-ov-ph-tab="overdue">已逾期 <b>${phOver.length}</b></button>
            <button type="button" class="ov-ph-tab w${OV_PH.tab==="soon"?" on":""}" data-ov-ph-tab="soon">7 天內到期 <b>${phSoon.length}</b></button>
            ${phNoDate.length?`<button type="button" class="ov-ph-tab${OV_PH.tab==="nodate"?" on":""}" data-ov-ph-tab="nodate">未填日期 <b>${phNoDate.length}</b></button>`:""}
          </div>
          <label class="ov-ph-chk"><input type="checkbox" id="ovPhShopOnly" ${OV_PH.shopOnly?"checked":""}>僅看已綁賣場（${boundNeed}）</label>
        </div>
        ${gridHtml}${footHtml}${noteHtml}`;

      phBox.querySelectorAll("[data-ov-ph-tab]").forEach(b=>b.onclick=()=>{
        OV_PH.tab=b.dataset.ovPhTab; OV_PH.page=0; renderOverview();
      });
      const chk=document.getElementById("ovPhShopOnly");
      if(chk) chk.onchange=()=>{ OV_PH.shopOnly=chk.checked; OV_PH.page=0; renderOverview(); };
      const pv=document.getElementById("ovPhPrev"), nx=document.getElementById("ovPhNext");
      if(pv) pv.onclick=()=>{ OV_PH.page=Math.max(0,OV_PH.page-1); renderOverview(); };
      if(nx) nx.onclick=()=>{ OV_PH.page=Math.min(pages-1,OV_PH.page+1); renderOverview(); };
      phBox.querySelectorAll("[data-ov-ph-idx]").forEach(b=>b.onclick=()=>editPhone(Number(b.dataset.ovPhIdx)));
    }
  }

  // 5. 重要提醒與四類單據狀態
  const alerts=[];
  const overRows=rows.filter(r=>Number(r.remain||0)>0.005);
  if(overRows.length){
    const sample=overRows.slice(0,3).map(r=>`${r.acct}（+${fmt0(r.remain)}）`).join("、");
    alerts.push({
      cls:"danger",
      ic:'<svg class="ov-alert-ic" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M8 2.2 14.2 13H1.8z"/><path d="M8 6.2v3.2M8 11.4h.01"/></svg>',
      title:`多領異常警報：${overRows.length} 家賣場提領超額`,
      body:`${sample}${overRows.length>3?` 等共 ${overRows.length} 家`:""}。請盡速確認是否為跨期預支或重複記帳。`,
      btn:"前往批次提領核對",
      act:()=>go("batch")
    });
  }
  const deadPhones=PHONE.filter(p=>p.stat==="停話"&&p.shops&&p.shops.length);
  if(deadPhones.length){
    const ps=deadPhones.slice(0,3).map(p=>`${p.num}（${p.shops.length} 賣場）`).join("、");
    alerts.push({
      cls:"danger",
      ic:'<svg class="ov-alert-ic" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="4.5" y="1.5" width="7" height="13" rx="1.5"/><path d="M6.3 6.3l3.4 3.4M9.7 6.3L6.3 9.7"/></svg>',
      title:`高風險提醒：${deadPhones.length} 支停話門號仍綁定賣場`,
      body:`${ps}${deadPhones.length>3?" 等":""}，可能無法收取蝦皮登入或提款驗證碼。`,
      btn:"檢視異常門號",
      act:()=>{
        go("phone");
        const s1=document.getElementById("phStat"),s2=document.getElementById("phLink");
        if(s1)s1.value="停話";
        if(s2)s2.value="y";
        state.ph.page=0;renderPhone();
      }
    });
  }
  const openSetCount=SHOP.filter(s=>s.open_ym||Math.abs(Number(s.open_bal||0))>0.005).length;
  alerts.push({
    cls:"info",
    ic:'<svg class="ov-alert-ic" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="8" cy="8" r="6"/><path d="M8 5.2v3.3M8 10.8h.01"/></svg>',
    title:"目前作用中資料庫：PostgreSQL（單一連續帳庫）",
    body:`已設定期初餘額賣場 ${openSetCount} / ${SHOP.length} 家。所有年度資料連續存於同一套 PostgreSQL 資料庫，跨年餘額自動結轉。`
  });
  if(!overRows.length && !deadPhones.length && totalDocBad===0 && hasBatch){
    alerts.unshift({
      cls:"ok",
      ic:'<svg class="ov-alert-ic" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="8" cy="8" r="6"/><path d="M5.4 8.2 7.2 10l3.5-3.8"/></svg>',
      title:"目前無高風險帳務異常",
      body:"未偵測到多領異常、停話門號綁定賣場或單據勾稽失敗項目。"
    });
  }

  const alertBox=document.getElementById("ovAlerts");
  if(alertBox){
    alertBox.innerHTML=alerts.map((a,i)=>`<div class="ov-alert ${a.cls}">
      ${a.ic}
      <div class="ov-alert-body">
        <div class="ov-alert-t">${esc(a.title)}</div>
        <div>${esc(a.body)}</div>
        ${a.btn?`<div class="ov-alert-act"><button type="button" class="btn sm" data-ov-alert="${i}">${esc(a.btn)}</button></div>`:""}
      </div>
    </div>`).join("");
    alertBox.querySelectorAll("[data-ov-alert]").forEach(btn=>{
      btn.onclick=()=>{ const fn=alerts[Number(btn.dataset.ovAlert)]?.act; if(fn)fn(); };
    });
  }

  const docBox=document.getElementById("ovDocs");
  if(docBox){
    const docs=[
      {ttl:"進帳報表",v:(INC.items||[]).length,unit:"份",bad:incBad,go:"inc",sub:INC.months?.length?`涵蓋 ${INC.months.length} 個月份`:"Summary 總表"},
      {ttl:"錢包報表",v:(WLT.items||[]).length,unit:"份",bad:wltBad,go:"wlt",sub:WLT.months?.length?`涵蓋 ${WLT.months.length} 個月份`:"Transaction Report"},
      {ttl:"對帳單彙總",v:stlTotal,unit:"份",bad:stlBad,go:"stl",sub:`10 對帳單彙總`},
      {ttl:"海關稅單",v:taxTotal,unit:"筆",bad:taxBad,go:"tax",sub:`12 稅單明細`}
    ];
    docBox.innerHTML=docs.map(x=>`<button type="button" class="ov-doc-mini" data-ov-go="${x.go}">
      <div class="ov-doc-mini-h">
        <span class="ov-doc-mini-t">${x.ttl}</span>
        <span class="tag ${x.bad?"w":"g"}" style="height:20px;font-size:11px">${x.bad?`待確認 ${x.bad}`:"✓ 正常"}</span>
      </div>
      <div class="ov-doc-mini-v">${kpiNum(x.v)} <span style="font-size:12px;font-weight:500;color:var(--ink3)">${x.unit}</span></div>
      <div class="ov-doc-mini-s">${esc(x.sub)}</div>
    </button>`).join("");
    docBox.querySelectorAll("[data-ov-go]").forEach(btn=>btn.onclick=()=>go(btn.dataset.ovGo));
  }

  // 6. 賣場五維齊全度環形圖 + 基礎底冊總覽
  const dimBox=document.getElementById("ovDimBox");
  if(dimBox){
    const totalSh=SHOP.length;
    if(!totalSh){
      dimBox.innerHTML='<div class="ov-empty">正在載入 01~05 基礎資訊…</div>';
    }else{
      const fullSh=SHOP.filter(s=>s.full).length;
      const pct=Math.round(fullSh/totalSh*100);
      const R=54, C=2*Math.PI*R, dash=(pct/100)*C;
      const dims=[
        {lbl:"公司",n:SHOP.filter(s=>s.comp).length},
        {lbl:"營運商",n:SHOP.filter(s=>s.op).length},
        {lbl:"業務",n:SHOP.filter(s=>s.sales).length},
        {lbl:"銀行帳戶",n:SHOP.filter(s=>s.bank).length},
        {lbl:"門號",n:SHOP.filter(s=>s.phone).length}
      ];
      _setTxt("ovDimSub",`共 ${totalSh} 家賣場 · 五維齊全 ${fullSh} 家（${pct}%），缺漏 ${totalSh-fullSh} 家`);
      const masters=[
        {k:"01 公司",v:COMPANY.length,d:`已綁賣場 ${COMPANY.filter(c=>c.shops&&c.shops.length).length} 家`,go:"company"},
        {k:"02 人員",v:PERSON.length,d:`營運商 ${PERSON.filter(p=>p.role==="營運商").length} · 業務 ${PERSON.filter(p=>p.role==="業務").length}`,go:"person"},
        {k:"03 銀行帳戶",v:BANK.length,d:`已綁賣場 ${BANK.filter(b=>b.shops&&b.shops.length).length} 個`,go:"bank"},
        {k:"04 門號",v:PHONE.length,d:`使用中 ${PHONE.filter(p=>p.stat==="使用中").length} · 停話 ${PHONE.filter(p=>p.stat==="停話").length}`,go:"phone"}
      ];
      dimBox.innerHTML=`<div class="ov-dim-wrap">
        <div class="ov-donut-box">
          <svg width="136" height="136" viewBox="0 0 136 136" role="img" aria-label="賣場五維齊全率 ${pct}%">
            <circle cx="68" cy="68" r="${R}" fill="none" stroke="#EFEFF7" stroke-width="13"/>
            <circle cx="68" cy="68" r="${R}" fill="none" stroke="${pct>=90?"#0E8A5F":"#6C5CE7"}" stroke-width="13"
              stroke-linecap="round" stroke-dasharray="${dash.toFixed(1)} ${C.toFixed(1)}" transform="rotate(-90 68 68)"/>
            <text x="68" y="64" text-anchor="middle" font-size="24" font-weight="800" fill="#1B1B2A">${pct}%</text>
            <text x="68" y="83" text-anchor="middle" font-size="11.5" font-weight="600" fill="#6E6E85">${fullSh} / ${totalSh} 齊全</text>
          </svg>
        </div>
        <div class="ov-dim-bars">
          ${dims.map(dm=>{
            const dp=Math.round(dm.n/totalSh*100);
            return `<div class="ov-dim-row">
              <span class="ov-dim-lbl">${dm.lbl}</span>
              <div class="ov-dim-trk" title="${dm.lbl}已綁定 ${dm.n} / ${totalSh}（${dp}%）">
                <div class="ov-dim-fill" style="width:${dp}%;background:${dp===100?"#0E8A5F":"#6C5CE7"}"></div>
              </div>
              <span class="ov-dim-num">${dm.n} / ${totalSh}</span>
            </div>`;
          }).join("")}
        </div>
        <div class="ov-master-grid">
          ${masters.map(m=>`<button type="button" class="ov-master-tile" data-ov-m="${m.go}">
            <div class="k">${m.k}</div>
            <div class="v">${kpiNum(m.v)}</div>
            <div class="d">${esc(m.d)}</div>
          </button>`).join("")}
        </div>
      </div>`;
      dimBox.querySelectorAll("[data-ov-m]").forEach(btn=>btn.onclick=()=>go(btn.dataset.ovM));
    }
  }
}

/* 總覽頁按鈕與月份切換綁定 */
(function initOverviewControls(){
  const ym=document.getElementById("ovYm");
  if(ym) ym.onchange=()=>loadOverviewBatch(false, ym.value);
  const bUp=document.getElementById("ovGoUpload");
  if(bUp) bUp.onclick=()=>go("upload");
  const bWd=document.getElementById("ovGoWd");
  if(bWd) bWd.onclick=()=>{ go("withdraw"); setTimeout(()=>openWithdrawDrawer(null),120); };
  const bBw=document.getElementById("ovGoBatch");
  if(bBw) bBw.onclick=()=>go("batch");
  const bSh=document.getElementById("ovGoShopMiss");
  if(bSh) bSh.onclick=()=>{
    go("shop");
    const el=document.getElementById("shDim");
    if(el){el.value="miss";state.sh.page=0;renderShop();}
  };
  const bPh=document.getElementById("ovGoPhoneDue");
  if(bPh) bPh.onclick=()=>{
    go("phone");
    ["phQ","phStat","phTel","phType","phLink","phDue"].forEach(id=>{const e=document.getElementById(id);if(e)e.value="";});
    const st=document.getElementById("phStat"),du=document.getElementById("phDue");
    if(st)st.value="使用中";
    if(du)du.value="need";
    state.ph.page=0;renderPhone();
  };
})();
let FUND_ALERTS=null, FA_FILTER="all";
/* ---------- 4B. 營運總覽：資金滯留與高風險賣場警報 ---------- */
async function loadFundAlerts(force=false){
  const box=document.getElementById("ovFundBox");
  const sub=document.getElementById("ovFundSub");
  const days=Number(document.getElementById("faIdleDays")?.value||15);
  try{
    const res=await fetch(`${API_BASE}/api/fund-alerts?idle_days=${days}${force?"&force=1":""}`,{cache:"no-store"});
    const d=await res.json();
    if(!d.ok)throw Error(d.error||"讀取資金警報失敗");
    FUND_ALERTS=d;
    renderFundAlerts();
  }catch(e){
    if(box)box.innerHTML=`<div class="ov-empty" style="color:var(--err)">無法載入資金警報：${esc(e.message)}</div>`;
    if(sub)sub.textContent="載入失敗";
  }
}

function renderFundAlerts(){
  const box=document.getElementById("ovFundBox");
  const sub=document.getElementById("ovFundSub");
  if(!box||!FUND_ALERTS)return;
  const s=FUND_ALERTS.summary||{};
  if(sub){
    sub.innerHTML=`凍結／異常滯留 <b style="color:#DC2626">${s.risk_count||0} 家（${fmt(s.risk_amt||0)}）</b> · 超期未提領 <b style="color:#D97706">${s.idle_count||0} 家（${fmt(s.idle_amt||0)}）</b>`;
  }
  const list=(FUND_ALERTS.items||[]).filter(x=>FA_FILTER==="all"||x.kind===FA_FILTER);
  if(!list.length){
    box.innerHTML=`<div class="ov-empty" style="color:var(--ok)">✓ 目前無符合條件的資金滯留或高風險賣場警報</div>`;
    return;
  }
  const show=list.slice(0,25);
  const rows=show.map(x=>{
    const badge=x.kind==="risk"
      ?`<span class="tag r">高風險滯留</span>`
      :`<span class="tag w">超期未提領</span>`;
    const dtInfo=x.last_wd_date?`提領 ${esc(x.last_wd_date)}`:(x.last_wlt_date?`入款 ${esc(x.last_wlt_date)}`:"—");
    return `<tr>
      <td>${badge}</td>
      <td class="mono"><b>${esc(x.acct)}</b>${x.shop_no?` <span style="color:var(--ink3);font-size:11.5px">${esc(x.shop_no)}</span>`:""}</td>
      <td><span class="tag ${x.kind==="risk"?"r":"n"}">${esc(x.status)}</span></td>
      <td>${esc(x.op||"—")}</td>
      <td class="num"><b style="color:${x.kind==="risk"?"#DC2626":"#B45309"}">${fmt(x.balance)}</b></td>
      <td style="font-size:12px;color:var(--ink2)">${dtInfo}${x.days_idle!=null?`（${x.days_idle} 天）`:""}</td>
      <td style="font-size:12px;color:var(--ink2)">${esc(x.reason)}</td>
      <td>
        <button type="button" class="btn sm" onclick="openWltConvertModal('${esc(x.acct)}')">核銷提款</button>
      </td>
    </tr>`;
  }).join("");
  const more=list.length>show.length?`<div style="padding:8px 4px 0;font-size:12px;color:var(--ink3)">僅顯示前 ${show.length} 筆（共 ${list.length} 家符合警報，按未提領餘額由高到低排序）</div>`:"";
  box.innerHTML=`<div class="tw"><table class="fa-tbl">
    <thead><tr>
      <th>類型</th><th>賣場帳號</th><th>賣場狀態</th><th>營運商</th>
      <th class="num">未提領餘額</th><th>最近活動</th><th>預警原因</th><th>快速處理</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table></div>${more}`;
}

document.getElementById("faIdleDays")?.addEventListener("change",()=>loadFundAlerts(true));
document.getElementById("faFilterPills")?.addEventListener("click",e=>{
  const b=e.target.closest(".fa-pill");if(!b)return;
  FA_FILTER=b.dataset.fa||"all";
  document.querySelectorAll("#faFilterPills .fa-pill").forEach(x=>x.classList.toggle("on",x===b));
  renderFundAlerts();
});
document.getElementById("ovFundConvertBtn")?.addEventListener("click",()=>openWltConvertModal(""));
/* 初始化：單帳套架構直接載入全部資料，不依賴多帳套切換 */
async function boot(){
  renderShop();               // 資料未到時先渲染空表
  _ovRefresh();
  fetch(API_BASE+"/health",{cache:"no-store"}).then(r=>r.ok?r.json():null).then(d=>{
    if(d&&typeof d.local_desktop==="boolean") SERVER_LOCAL_DESKTOP=IS_LOCAL_HOST&&Boolean(d.local_desktop);
  }).catch(()=>{});
  await syncAll();
  _ovRefresh();
  // 同步預載總覽需要的四類資料（皆優先讀取本機快取，極速呈圖再由網路刷新）
  Promise.allSettled([
    loadOverviewBatch(false),
    loadTax(),
    loadIncomeList(false),
    loadWalletList(false),
    loadWithdrawList(false)
  ]).then(_ovRefresh);
}
boot();
// 頁面啟動時背景載入備份狀態燈號與總覽資金警報
setTimeout(()=>{loadBackupStatus(false);loadFundAlerts(false);},400);
