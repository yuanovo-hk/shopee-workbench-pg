/* ---------- 上傳報表 ---------- */
let upFiles=[];
function fmtSize(b){
  if(b>=1024**3)return (b/1024**3).toFixed(2)+" GB";
  if(b<1024)return b+" B";
  if(b<1024*1024)return (b/1024).toFixed(1)+" KB";
  return (b/1024/1024).toFixed(2)+" MB";
}
function setStep(n){
  [1,2,3].forEach(i=>{
    const e=document.getElementById("st"+i);
    if(!e)return;
    e.className="up-step"+(n>3||i<n?" done":i===n?" on":"");
  });
}
function detectKind(name){
  const n=name.toLowerCase();
  // 稅單優先：檔名含稅單號碼格式（A[XY]I+11碼）或已知報單號前綴
  if(n.endsWith(".pdf")){
    if(/a[a-z]i[0-9a-z]{11}/.test(n))return "tax";
    if(/^(xdhsh|ydhtw)/.test(n))return "tax";
    return "settlement";
  }
  if(n.includes("錢包")||n.includes("wallet")||n.includes("transaction"))return "wallet";
  if(n.includes("進帳")||n.includes("income")||n.includes("營業額"))return "income";
  if(n.endsWith(".xlsx")||n.endsWith(".xls"))return "xlsx";
  return "unknown";
}
const KIND_LABEL={settlement:"對帳單",tax:"稅單",wallet:"錢包報表",income:"進帳報表",xlsx:"xlsx 報表",unknown:"無法辨識"};

// 清單僅持有 File 與相對路徑，讀取檔案內容仍在按下寫入之後。
const uq=id=>document.getElementById(id);
const upPath=new WeakMap();
const upQ={rows:[],matched:[],kind:"all",page:1,size:20,fold:false,busy:false};
const upNum=n=>n.toLocaleString("zh-TW");
function upKey(f){
  return JSON.stringify([upPath.get(f)||f.name,f.size,f.lastModified]);
}
function upMessage(text){
  uq("upScanMsg").textContent=text;
  uq("upScanMsg").style.display=text?"":"none";
}
function upSkipped(lines){
  const box=uq("upSkipped");
  box.hidden=!lines.length;
  box.open=false;
  box.querySelector("summary").textContent="查看本次未加入的 "+upNum(lines.length)+" 項";
  showUploadLog("upSkipLog",lines);
}
function upLock(busy){
  upQ.busy=busy;
  for(const id of ["btnPickFiles","btnPickFolder","btnAnalyze","btnClear","btnAgain","upQRmFiltered","upInput"]){
    uq(id).disabled=busy;
  }
  uq("upZone").setAttribute("aria-busy",String(busy));
  uq("upFiles").querySelectorAll("[data-rm]").forEach(b=>b.disabled=busy);
}
function upResetView(){
  upQ.kind="all";upQ.page=1;upQ.fold=false;
  uq("upQSearch").value="";uq("upQFolder").value="";
}
function renderUpFiles(){
  const n=upFiles.length;
  uq("upZone").classList.toggle("has-files",!!n);
  uq("upQueueWrap").style.display=n?"":"none";
  if(!n){
    upResetView();upMessage("");upSkipped([]);
    upQ.rows=[];upQ.matched=[];
    for(const id of ["upQFolder","upQTabs","upFiles","upQPager","upQueueMeta"])uq(id).replaceChildren();
    return;
  }
  const dirs=new Map(), counts={all:n};
  let bytes=0;
  upQ.rows=upFiles.map((file,index)=>{
    const path=upPath.get(file)||file.name;
    const dir=path.slice(0,Math.max(0,path.lastIndexOf("/")));
    const kind=detectKind(file.name);
    dirs.set(dir,(dirs.get(dir)||0)+1);
    counts[kind]=(counts[kind]||0)+1;
    bytes+=file.size;
    return {file,index,path,dir,kind,search:path.toLowerCase()};
  });
  const folders=dirs.size-Number(dirs.has(""));
  uq("upQueueMeta").innerHTML='<span class="qm-cnt">待上傳 '+upNum(n)+' 份</span>'+
    '<span class="qm-sub">'+fmtSize(bytes)+'</span>'+
    (folders?'<span class="qm-badge">'+upNum(folders)+' 個資料夾</span>':"");
  uq("btnAnalyze").textContent="辨識並寫入全部 "+upNum(n)+" 份";
  const select=uq("upQFolder"), prev=select.value;
  select.replaceChildren(new Option("全部資料夾",""));
  const sorted=[...dirs.keys()].sort(new Intl.Collator("zh-TW",{numeric:true}).compare);
  const opts=document.createDocumentFragment();
  for(const dir of sorted)opts.append(new Option((dir||"單獨選取的檔案")+" ("+upNum(dirs.get(dir))+")",dir||"/"));
  select.append(opts);
  if(prev && dirs.has(prev==="/"?"":prev))select.value=prev;
  select.style.display=dirs.size>1?"":"none";
  if(!counts[upQ.kind])upQ.kind="all";
  uq("upQTabs").innerHTML=["all","settlement","tax","wallet","income","xlsx"].filter(k=>counts[k]).map(k=>
    '<button type="button" class="up-qtab" data-qkind="'+k+'">'+
    (k==="all"?"全部":k==="xlsx"?"待辨識 Excel":KIND_LABEL[k])+
    ' <span class="qt-n">'+upNum(counts[k])+'</span></button>').join("");
  upFilter(false);
}
function upFilter(reset=true){
  if(reset)upQ.page=1;
  const q=uq("upQSearch").value.trim().toLowerCase(), dir=uq("upQFolder").value;
  const active=!!(q||dir||upQ.kind!=="all");
  upQ.matched=upQ.rows.filter(r=>(!q||r.search.includes(q))&&(!dir||(r.dir||"/")===dir)&&
    (upQ.kind==="all"||upQ.kind===r.kind));
  for(const btn of uq("upQTabs").children){
    const on=upQ.kind===btn.dataset.qkind;
    btn.classList.toggle("on",on);btn.setAttribute("aria-pressed",String(on));
  }
  const remove=uq("upQRmFiltered");
  remove.style.display=active&&upQ.matched.length?"":"none";
  remove.textContent="移除符合的 "+upNum(upQ.matched.length)+" 份";
  uq("upQReset").style.display=active?"":"none";
  upRenderPage();
}
function upRenderPage(){
  const {matched,size,fold}=upQ;
  const n=matched.length, pages=Math.max(1,Math.ceil(n/size));
  upQ.page=Math.min(pages,Math.max(1,upQ.page));
  const first=(upQ.page-1)*size,last=Math.min(first+size,n);
  const box=uq("upFiles"),pager=uq("upQPager"),toggle=uq("upQToggle");
  toggle.textContent=fold?"展開明細":"收合明細";
  toggle.setAttribute("aria-expanded",String(!fold));
  pager.style.display=n&&!fold?"":"none";
  if(!n){box.innerHTML='<div class="up-qempty">查無符合的檔案，請調整篩選條件。</div>';return;}
  if(fold){box.innerHTML='<div class="up-qcollapsed">符合 '+upNum(n)+' 份，清單已收合。寫入時會處理全部 '+upNum(upFiles.length)+' 份。</div>';return;}
  box.innerHTML='<table class="up-qtable" aria-label="待上傳報表"><thead><tr>'+
    '<th class="col-idx">序號</th><th class="col-kind">預判類型</th><th class="col-name">檔名與資料夾</th>'+
    '<th class="col-size">大小</th><th class="col-act">移除</th></tr></thead><tbody>'+
    matched.slice(first,last).map(({file,index,path,dir,kind},i)=>{
      const color={settlement:"g",tax:"g",wallet:"w",income:"w",xlsx:"b"}[kind];
      return '<tr><td class="col-idx">'+(first+i+1)+'</td><td class="col-kind"><span class="tag '+color+'">'+
        (kind==="xlsx"?"待辨識":KIND_LABEL[kind])+'</span></td><td title="'+esc(path)+'"><span class="uf-main">'+esc(file.name)+
        '</span>'+(dir?'<span class="uf-path">'+esc(dir)+'</span>':"")+'</td><td class="col-size">'+fmtSize(file.size)+
        '</td><td class="col-act"><button class="uf-x" type="button" data-rm="'+index+'" aria-label="移除 '+esc(path)+'"'+
        (upQ.busy?" disabled":"")+'>×</button></td></tr>';
    }).join("")+'</tbody></table>';
  box.scrollTop=0;
  pager.innerHTML='<div class="qp-info">顯示 '+upNum(first+1)+'–'+upNum(last)+'，共 '+upNum(n)+' 份'+
    '<select aria-label="每頁筆數" id="upQSize">'+[10,20,50,100].map(s=>'<option value="'+s+'"'+(s===size?' selected':'')+'>每頁 '+s+' 份</option>').join("")+
    '</select></div><div class="qp-nav"><button class="btn sm" data-move="-1"'+(first?"":" disabled")+'>上一頁</button>'+
    '第 <input aria-label="跳至頁碼" id="upQPage" type="number" min="1" max="'+pages+'" value="'+upQ.page+'"> / '+pages+' 頁'+
    '<button class="btn sm" data-move="1"'+(last===n?" disabled":"")+'>下一頁</button></div>';
  uq("upQSize").onchange=e=>{upQ.size=Number(e.target.value);upQ.page=1;upRenderPage();};
  const jump=uq("upQPage");
  jump.onchange=()=>{upQ.page=Math.trunc(jump.valueAsNumber)||1;upRenderPage();};
  jump.onkeydown=e=>{if(e.key==="Enter")jump.blur();};
}
uq("upQPager").onclick=e=>{
  const btn=e.target.closest("[data-move]");
  if(btn){upQ.page+=Number(btn.dataset.move);upRenderPage();}
};
uq("upQTabs").onclick=e=>{
  const btn=e.target.closest("[data-qkind]");
  if(btn){upQ.kind=btn.dataset.qkind;upFilter();}
};
uq("upQFolder").onchange=uq("upQSearch").oninput=()=>upFilter();
uq("upQReset").onclick=()=>{upResetView();upFilter();};
uq("upQToggle").onclick=()=>{upQ.fold=!upQ.fold;upRenderPage();};
uq("upFiles").onclick=e=>{
  const btn=e.target.closest("[data-rm]");
  if(!btn||upQ.busy)return;
  const top=uq("upFiles").scrollTop;
  upFiles.splice(Number(btn.dataset.rm),1);renderUpFiles();
  uq("upFiles").scrollTop=top;
};
uq("upQRmFiltered").onclick=async ()=>{
  if(upQ.busy||!upQ.matched.length)return;
  const ids=new Set(upQ.matched.map(r=>r.index));
  const ok=await uiConfirm({
    title:"移除待上傳檔案",
    msg:"從待上傳清單移除符合篩選的 "+upNum(ids.size)+" 份檔案（包含其他頁）？\n原始檔案會保留。",
    okText:"確認移除",
    danger:true,
    icon:"🗑"
  });
  if(!ok)return;
  upFiles=upFiles.filter((_,i)=>!ids.has(i));upResetView();renderUpFiles();
};

let pendingFiles=[],pendingXlsx=[];
// readEntries 每次可能只回 100 筆，必須沿用同一 reader 直到空陣列。
async function scanUploadDirectory(entry,accept,failed){
  const reader=entry.createReader();
  for(;;){
    const entries=await new Promise((ok,err)=>reader.readEntries(ok,err));
    if(!entries.length)break;
    for(const child of entries){
      try{
        if(child.isDirectory)await scanUploadDirectory(child,accept,failed);
        else if(child.isFile){
          const file=await new Promise((ok,err)=>child.file(ok,err));
          accept(file,child.fullPath.replace(/^\/+/,""));
        }
      }catch{failed(child.fullPath||child.name);}
    }
  }
}
async function addFiles(files,entries=[]){
  if(upQ.busy)return;
  upLock(true);upMessage("正在掃描檔案及子資料夾…");
  const keys=new Set(upFiles.map(upKey)), added=[];
  let scanned=0,ignored=0,duplicate=0,unreadable=0,invalid=0;
  const skipped=[];
  const skip=(name,why)=>skipped.push('<span class="warn">'+why+'</span>　'+esc(name));
  const failed=name=>{unreadable++;skip(name,"無法讀取");};
  function accept(f,path){
    scanned++;
    path=path||f.webkitRelativePath||f.name;
    if(scanned%100===0)upMessage("已掃描 "+upNum(scanned)+" 份…");
    if(!/\.(pdf|xlsx|xls)$/i.test(f.name)||f.name.startsWith("~$")||f.name.startsWith(".")){ignored++;skip(path,"其他格式或暫存檔");return;}
    if(!f.size||f.size>20*1024*1024||[...f.name].length>200||f.name.includes("..")||!/^[\p{L}\p{N}_. ()（）-]+$/u.test(f.name)){
      invalid++;skip(path,!f.size?"空檔":f.size>20*1024*1024?"超過 20 MB":"檔名不符，請縮短或移除特殊字元");return;
    }
    if(!f.folderKey&&!(f instanceof Blob)){failed(path);return;}
    upPath.set(f,path);
    const key=upKey(f);
    if(keys.has(key)){duplicate++;skip(path,"清單內已有相同檔案");return;}
    keys.add(key);added.push(f);
  }
  try{
    for(const entry of entries){
      try{
        if(entry.isDirectory)await scanUploadDirectory(entry,accept,failed);
        else if(entry.isFile)accept(await new Promise((ok,err)=>entry.file(ok,err)),entry.name);
      }catch{failed(entry.fullPath||entry.name);}
    }
    for(let i=0;i<files.length;i++){
      if(files[i].unreadable)failed(files[i].unreadable);
      else accept(files[i]);
      if((i+1)%500===0)await new Promise(resolve=>setTimeout(resolve,0));
    }
    if(added.length){
      upFiles=upFiles.concat(added);
      upResetView();renderUpFiles();setStep(1);
      uq("upPreview").style.display=uq("upDone").style.display="none";
    }
    const info=["本次加入 "+upNum(added.length)+" 份"];
    if(duplicate)info.push("重複 "+upNum(duplicate)+" 份");
    if(ignored)info.push("略過其他格式或暫存檔 "+upNum(ignored)+" 份");
    if(invalid)info.push("空檔、超過 20 MB 或檔名不符 "+upNum(invalid)+" 份");
    if(unreadable)info.push("無法讀取 "+upNum(unreadable)+" 項");
    if(!scanned&&!unreadable)info.push("資料夾內沒有檔案");
    upMessage(info.join(" · "));
    upSkipped(skipped);
    if(added.length&&uq("v-upload").classList.contains("on"))uq("upQueueWrap").scrollIntoView({block:"nearest"});
  }finally{upLock(false);}
}
const z=uq("upZone");
z.onclick=e=>{
  if(upQ.busy||e.target.closest("input,button"))return;
  uq("upInput").click();
};
uq("btnPickFiles").onclick=()=>uq("upInput").click();
uq("btnPickFolder").onclick=async()=>{
  if(upQ.busy)return;
  if(!SERVER_LOCAL_DESKTOP){
    uq("upFolderInput").click();
    return;
  }
  const old=uq("upScanMsg").textContent;
  upLock(true);upMessage("請在 Windows 視窗選擇報表資料夾…");
  try{
    const result=await api("/api/pick-report-folder","POST",{});
    if(!result.ok)throw new Error(result.error==="not found"?"請重新啟動工作台服務，再選擇資料夾。":result.error);
    if(result.cancelled){upMessage(old);return;}
    upLock(false);
    await addFiles(result.files);
  }catch(e){
    upMessage(e.message||"無法選取，請直接拖入資料夾。");
  }finally{upLock(false);}
};
uq("upInput").onchange=e=>{
  const files=Array.from(e.target.files);
  e.target.value="";
  if(files.length)addFiles(files);
};
uq("upFolderInput").onchange=e=>{
  const files=Array.from(e.target.files);
  e.target.value="";
  if(files.length)addFiles(files);
};

z.ondragover=e=>{e.preventDefault();z.classList.add("drag");};
z.ondragleave=e=>{if(!z.contains(e.relatedTarget))z.classList.remove("drag");};
z.ondrop=e=>{
  e.preventDefault();z.classList.remove("drag");
  if(upQ.busy)return;
  // 拖放資料只在事件期間可存取，先同步取出所有項目再開始非同步遞迴。
  const files=[],entries=[];
  for(const item of Array.from(e.dataTransfer.items||[])){
    if(item.kind!=="file")continue;
    const entry=item.webkitGetAsEntry?.();
    if(entry)entries.push(entry);
    else{const f=item.getAsFile();if(f)files.push(f);}
  }
  if(!entries.length&&!files.length)return addFiles(Array.from(e.dataTransfer.files));
  addFiles(files,entries);
};


// 處理結果保留完整紀錄，畫面每次只建立一頁，預設定位至最新結果。
function showUploadLog(id,lines){
  const box=uq(id),nav=uq(id+"Nav"),size=100;
  const pages=Math.max(1,Math.ceil(lines.length/size));
  function draw(page){
    box.innerHTML=lines.slice((page-1)*size,page*size).join("\n");
    box.scrollTop=page===pages&&pages>1?box.scrollHeight:0;
    nav.style.display=pages>1?"flex":"none";
    nav.innerHTML='<button class="btn sm"'+(page===1?" disabled":"")+'>上一頁</button>紀錄 '+page+' / '+pages+' 頁'+
      '<button class="btn sm"'+(page===pages?" disabled":"")+'>下一頁</button>';
    nav.firstElementChild.onclick=()=>draw(page-1);
    nav.lastElementChild.onclick=()=>draw(page+1);
  }
  draw(pages);
}

async function uploadReportFile(path,f){
  const body=f.folderKey?{name:f.name,folderKey:f.folderKey}:{name:f.name,data:await fileToBase64(f)};
  return api(path,"POST",body);
}
function fileToBase64(f){
  return new Promise((res,rej)=>{
    const rd=new FileReader();
    rd.onload=()=>res(String(rd.result).split(",")[1]);
    rd.onerror=rej;
    rd.readAsDataURL(f);
  });
}

async function analyze(){
  if(upQ.busy)return;
  if(!upFiles.length){toast("請先選檔案",true);return;}
  upLock(true);
  upQ.fold=true;upRenderPage();
  uq("upDone").style.display="none";
  uq("upPrevSub").textContent="準備處理";
  setStep(2);
  const kinds=upFiles.map(f=>detectKind(f.name));
  const stl=upFiles.filter((f,i)=>kinds[i]==="settlement");
  const tax=upFiles.filter((f,i)=>kinds[i]==="tax");
  const xl=upFiles.filter((f,i)=>kinds[i]==="xlsx"||kinds[i]==="wallet"||kinds[i]==="income");
  const unk=upFiles.filter((f,i)=>kinds[i]==="unknown");

  document.getElementById("upSum").innerHTML=`
    <div class="us"><div class="k">檔案數</div><div class="v">${upFiles.length}</div></div>
    <div class="us"><div class="k">對帳單 PDF</div><div class="v g">${stl.length}</div></div>
    <div class="us"><div class="k">稅單 PDF</div><div class="v ${tax.length?"g":""}">${tax.length}</div></div>
    <div class="us"><div class="k">錢包／進帳 Excel</div><div class="v">${xl.length}</div></div>
    <div class="us"><div class="k">無法辨識</div><div class="v ${unk.length?"r":""}">${unk.length}</div></div>`;

  let log=[];
  log.push('<span class="dim">$ 辨識檔案類型</span>');
  upFiles.forEach((f,i)=>{
    const k=kinds[i];
    const cls=k==="settlement"?"ok":k==="unknown"?"err":"warn";
    log.push(`  <span class="${cls}">${k==="settlement"?"✓":k==="unknown"?"✗":"!"}</span> ${esc(upPath.get(f)||f.name)} → ${KIND_LABEL[k]} <span class="dim">(${fmtSize(f.size)})</span>`);
  });
  log.push('');
  log.push('<span class="warn">!</span> 正在上傳檔案到本機服務…');
  const setUpProg=(pct,txt)=>{
    const box=document.getElementById("upProg");
    if(!box)return;
    if(pct===null){box.classList.remove("on");return;}
    const p=Math.max(0,Math.min(100,Math.round(pct)));
    box.classList.add("on");
    document.getElementById("upProgBar").style.width=p+"%";
    document.getElementById("upProgPct").textContent=p+"%";
    if(txt)document.getElementById("upProgTxt").textContent=txt;
  };
  showUploadLog("upPre",log);
  document.getElementById("upPreview").style.display="block";
  setUpProg(5,`準備處理 ${upFiles.length} 個檔案…`);
  uq("upPreview").scrollIntoView({block:"nearest"});
  const btnA=document.getElementById("btnAnalyze");
  btnA.disabled=true; btnA.textContent="處理中…";
  const retry=new Set();
  try{
    // 稅單：直接建立記錄，座標式解析＋公式檢核，不走乾跑
    if(tax.length){
      log.push('');
      log.push('<span class="dim">$ 稅單：座標式解析 → 寫入 PostgreSQL → 自動檢核</span>');
      let okc=0,failc=0,chkFail=0,attFail=0,same=0,reviewCount=0;
      const pendingDiff=new Map();
      trUploads=trNew();trBadge();
      trEl("upTaxReview").disabled=true;
      for(let ti=0;ti<tax.length;ti++){
        const f=tax[ti];
        setUpProg(10+(ti/tax.length)*80,`正在解析寫入稅單 ${ti+1} / ${tax.length}（${f.name}）`);
        try{
          const r=await uploadReportFile("/api/tax-upload",f);
          if(!r.ok)throw new Error(r.error||"解析失敗");
          if(r.review){
            const item=r.review;
            const first=pendingDiff.get(item.no);
            if(!first){
              pendingDiff.set(item.no,item);
              log.push(`  <span class="warn">待確認</span> ${esc(f.name)}　請點「查看差異」`);
            }else if(JSON.stringify(first.changes)!==JSON.stringify(item.changes)){
              first.error="同批同號稅單的識別結果不同，請分開上傳核對";
              log.push(`  <span class="err">!</span> ${esc(f.name)}　${first.error}`);
            }else{
              log.push(`  <span class="dim">${esc(f.name)}　同批相同差異，已合併</span>`);
            }
            continue;
          }
          if(r.skipped){
            same++;
            log.push(`  <span class="warn">!</span> ${esc(f.name)}　<span class="dim">${esc(r.reason||"已存在，略過")}</span>`);
            continue;
          }
          okc++;
          const p=r.parsed||{};
          const bad=(r.check_errs||[]);
          if(bad.length)chkFail++;
          log.push(`  <span class="ok">✓</span> ${esc(f.name)}　<span class="dim">${esc(p.稅單號碼||"")} ${esc(p.納稅義務人||"")}</span>`);
          if(bad.length){
            bad.forEach(b=>log.push(`      <span class="err">${esc(b)}</span>`));
          }else{
            log.push(`      <span class="ok">格式與勾稽全部通過</span>`);
          }
          if(r.attached){
            log.push(`      <span class="dim">原件已附：${esc(f.name)}</span>`);
          }else if(r.attach_err){
            attFail++;
            log.push(`      <span class="warn">原件未附：${esc(r.attach_err)}</span>`);
          }
        }catch(e){
          failc++;retry.add(f);
          log.push(`  <span class="err">✗</span> ${esc(f.name)}：${esc(e.message)}`);
        }
      }
      log.push('');
      const bits=[];
      if(pendingDiff.size){
        trUploads.items=[...pendingDiff.values()];
        reviewCount=trUploads.items.filter(trReady).length;
        trBadge();
        bits.push(`<span class="warn">${reviewCount} 份待確認，尚未更新</span>`);
      }
      trEl("upTaxReview").disabled=false;
      if(same)bits.push(`${same} 份一致，已略過`);
      if(okc)bits.push(`<span class="ok">${okc} 份已寫入並歸檔</span>`);
      if(chkFail)bits.push(`<span class="warn">${chkFail} 份檢核未通過</span>`);
      if(attFail)bits.push(`<span class="warn">${attFail} 份原件未附</span>`);
      if(failc)bits.push(`<span class="err">${failc} 份失敗</span>`);
      log.push(bits.join('，')||'—');
      showUploadLog("upPre",log);
      document.getElementById("upPrevSub").textContent=`新稅單 ${okc} 份已寫入 · ${same} 份一致 · ${reviewCount} 份待確認`;
      if(okc){
        setStep(3);
        setUpProg(95,"正在刷新「稅單明細」…");
        log.push('');
        log.push('<span class="dim">$ 已自動刷新「稅單明細」</span>');
        await loadTax(true);          // 立刻更新稅單頁，不必手動按重新整理
        showUploadLog("upPre",log);
      }
      setUpProg(100,`稅單處理完成（新增 ${okc} 份，待確認 ${reviewCount} 份）`);
    }

    if(stl.length){
      try{
        pendingFiles=[];
        log.push('');
        log.push('<span class="dim">$ 對帳單：上傳 → 解析驗證 → 寫入 PostgreSQL → 原件歸檔 → 自動刷新</span>');
        for(let si=0;si<stl.length;si++){
          const f=stl[si];
          setUpProg(10+(si/stl.length)*45,`正在上傳對帳單 ${si+1} / ${stl.length}（${f.name}）`);
          const r=await uploadReportFile("/api/upload-file",f);
          if(!r.ok)throw new Error(r.error||"上傳失敗");
          pendingFiles.push(r.name);
          log.push(`  <span class="ok">✓</span> 已上傳 ${esc(r.orig||r.name)} (${fmtSize(r.size)})`);
        }
        showUploadLog("upPre",log);
        setUpProg(65,"正在驗證並寫入 PostgreSQL…");
        const result=await commit({keepPreview:!!(tax.length||xl.length)});
        if(!result?.ok)stl.forEach(f=>retry.add(f));
        setUpProg(100,result?.ok?"對帳單寫入完成":"對帳單處理失敗，請檢查寫入結果");
      }catch(e){
        log.push(`  <span class="err">✗ ${esc(e.message)}</span>`);
        showUploadLog("upPre",log);
        stl.forEach(f=>retry.add(f));
        setUpProg(100,"對帳單上傳失敗");
        toast("上傳失敗",true);
      }
    }

    if(xl.length){
      document.getElementById("upPreview").style.display="block";
      log.push('');
      log.push('<span class="dim">$ xlsx 報表：上傳 → 內容辨識 → 寫入 → 自動刷新</span>');
      pendingXlsx=[];
      let written=false;
      try{
        for(let xi=0;xi<xl.length;xi++){
          const f=xl[xi];
          setUpProg(8+(xi/xl.length)*32,`正在上傳檔案 ${xi+1} / ${xl.length}（${f.name}）`);
          const r=await uploadReportFile("/api/upload-file",f);
          if(!r.ok)throw new Error(r.error||"上傳失敗");
          pendingXlsx.push(r.name);
        }
        setUpProg(45,`正在辨識 ${xl.length} 份報表內容…`);
        const pv=await api("/api/xlsx-preview","POST",{files:pendingXlsx});
        if(!pv.ok)throw new Error(pv.error||"辨識失敗");
        (pv.wallet||[]).forEach(w=>{
          log.push(`  <span class="ok">✓</span> 錢包 ${esc(w.acct)}　${esc(w.period)}　`+
                   (w.full_month?`<span class="tag b">整月</span>`:esc(w.batch)));
          log.push(`      <span class="dim">支出總計 ${fmt0(w.total_exp)}　交易 ${w.rows} 筆　`+
                   `新增 ${w.new}　重複 ${w.dup}</span>`);
        });
        (pv.mix_warn||[]).forEach(m=>{
          log.push(`  <span class="warn">!</span> <span class="err">${esc(m.acct)}　${esc(m.ym)}　整月與分批報表並存，金額會重複計算</span>`);
          log.push(`      <span class="dim">整月：${esc((m.full||[]).join("、"))}　分批：${esc((m.part||[]).join("、"))}</span>`);
        });
        const sr={};
        (pv.sheet_rows||[]).forEach(x=>{sr[x.acct+"_"+x.start]=x;});
        (pv.income||[]).forEach(w=>{
          log.push(`  <span class="ok">✓</span> 進帳 ${esc(w.acct)}　${w.ym}　${esc(w.start)}~${esc(w.end)}`);
          log.push(`      <span class="dim">營業額總計 ${fmt0(w.indiv)}　全部入帳金額 ${fmt0(w.corp)}　`+
                   `總花費 ${fmt0(w.cost)}　${w.dup?"已存在":"新增"}</span>`);
          const x=sr[w.acct+"_"+w.start];
          if(x){
            log.push(`      <span class="dim">Income ${x.inc} 筆（新增 ${x.inc_new}／重複 ${x.inc_dup}）　`+
                     `Service Fee ${x.fee} 筆（新增 ${x.fee_new}／重複 ${x.fee_dup}）`+
                     (x.det?`　Adjustment ${x.det} 筆（新增 ${x.det_new}／重複 ${x.det_dup}）`:"")+
                     `</span>`);
          }
        });
        (pv.unknown||[]).forEach(u=>log.push(`  <span class="warn">!</span> ${esc(u.file)}　<span class="dim">${esc(u.type)}｜${esc(u.note||"")}</span>`));
        (pv.bad||[]).forEach(b=>log.push(`  <span class="err">✗</span> ${esc(b.file)}：${esc(b.err)}`));
        showUploadLog("upPre",log);
        document.getElementById("upPrevSub").textContent="xlsx 報表辨識結果";

        // 辨識後直接寫入，不需確認
        setUpProg(62,`辨識完成，正在寫入 PostgreSQL 與歸檔原件（共 ${xl.length} 份）…`);
        const wr=await api("/api/xlsx-commit","POST",{files:pendingXlsx});
        if(!wr.ok)throw new Error(wr.error||"寫入失敗");
        written=true;
        setStep(3);
        setUpProg(90,"寫入完成，正在自動刷新報表列表…");
        log.push('');
        log.push('<span class="dim">$ 寫入完成</span>');
        log.push(`  錢包交易明細 <b>${wr.new_wd}</b> 筆、進帳報表 <b>${wr.new_inc}</b> 份`);
        log.push(`  來源檔案附件：新增 <b>${wr.att?wr.att.ok:0}</b>、已存在 ${wr.att?wr.att.skip:0}`
          +(wr.att&&wr.att.fail&&wr.att.fail.length?`、<span class="err">失敗 ${wr.att.fail.length}</span>`:""));
        if(wr.att&&wr.att.fail&&wr.att.fail.length){
          wr.att.fail.forEach(f=>log.push(`  <span class="err">✗ 附件 ${esc(f.file)}：${esc(f.err)}</span>`));
        }
        const ws=wr.sheets||{};
        log.push(`  進帳明細：Income <b>${ws.income_new||0}</b> 筆、Service Fee <b>${ws.fee_new||0}</b> 筆、Adjustment Detail <b>${ws.adj_det_new||0}</b> 筆`);
        if(wr.bad&&wr.bad.length)wr.bad.forEach(b=>log.push(`  <span class="err">✗ ${esc(b.file)}：${esc(b.err)}</span>`));
        if(wr.att_err&&wr.att_err.length)wr.att_err.forEach(e=>log.push(`  <span class="warn">! 附件 ${esc(e)}</span>`));
        if(wr.kept_uploads&&wr.kept_uploads.length){
          log.push(`  <span class="warn">!</span> 附件未全部成功，原件已保留在伺服器；重新上傳同一批檔案即可重試（內容相同不會重複落地）。`);
        }
        const total=(wr.new_wd||0)+(wr.new_inc||0)+(ws.income_new||0)+(ws.fee_new||0)+(ws.adj_det_new||0);
        if(total===0)log.push('  <span class="ok">全部已存在，無需寫入</span>');
        showUploadLog("upPre",log);

        // 自動刷新兩個頁面。先把年月篩選歸零，讓 fill*Pickers 選到「最新月份」——
        // 否則篩選會停在舊月份，新寫入的資料看起來像沒出現。
        document.getElementById("incYear").value="";
        document.getElementById("incMonth").value="";
        document.getElementById("wltYear").value="";
        document.getElementById("wltMonth").value="";
        await Promise.all([loadIncomeList(true),loadWalletList(true)]);
        log.push('');
        log.push('<span class="dim">$ 已自動刷新「進帳報表」「錢包報表」</span>');
        const go=[];
        if(wr.new_wd>0)go.push('<button class="btn" onclick="go(\'wlt\')">前往錢包報表</button>');
        if(wr.new_inc>0)go.push('<button class="btn" onclick="go(\'inc\')">前往進帳報表</button>');
        if(go.length)log.push(go.join(' '));
        showUploadLog("upPre",log);
        document.getElementById("upPrevSub").textContent="xlsx 報表已寫入";
        setUpProg(100,total===0?"全部已存在，無需寫入":`全部完成：錢包 ${wr.new_wd} 筆、進帳 ${wr.new_inc} 份`);
        toast(total===0?"全部已存在":`已寫入：錢包 ${wr.new_wd} 筆、進帳 ${wr.new_inc} 份`);
      }catch(e){
        log.push(`  <span class="err">✗ ${esc(e.message)}</span>`);
        showUploadLog("upPre",log);
        if(!written)xl.forEach(f=>retry.add(f));
        setUpProg(100,"處理失敗");
        toast("xlsx 處理失敗",true);
      }finally{
        pendingXlsx=[];
        document.getElementById("upConfirm").style.display="none";
      }
    }

    if(unk.length){
      log.push('');
      log.push('<span class="err">✗</span> 無法辨識：'+unk.map(f=>esc(f.name)).join(", "));
      showUploadLog("upPre",log);
    }
  }finally{
    pendingFiles=[];pendingXlsx=[];
    upFiles=upFiles.filter(f=>retry.has(f));
    upResetView();renderUpFiles();upLock(false);
    if(upFiles.length)upMessage("保留 "+upNum(upFiles.length)+" 份處理失敗或結果未確認的檔案，重試前請核對寫入結果。");
  }
}

async function commit(opts){
  if(!pendingFiles.length){ toast("沒有待寫入的檔案",true); return; }
  // 2026-12-11：原本抓 btnCommit（舊版「確認寫入 Lark Base」按鈕，已從畫面移除），
  // 永遠是 null，寫入期間沒有任何按鈕回饋。改用實際存在的 btnAnalyze，
  // 並記下原文字，finally 時原樣復原（否則會殘留「寫入中…」）。
  const btn=document.getElementById("btnAnalyze");
  const btnTxt=btn?btn.textContent:"";
  if(btn){ btn.disabled=true; btn.textContent="寫入中…"; }
  setStep(4);
  if(!opts?.keepPreview)document.getElementById("upPreview").style.display="none";
  document.getElementById("upDone").style.display="block";
  uq("upDoneSum").replaceChildren();
  uq("upDonePreNav").style.display="none";
  document.getElementById("upDonePre").innerHTML='<span class="dim">$ 解析驗證中…（每份約 2–3 秒，完成後自動寫入並刷新）</span>';
  try{
    const r=await api("/api/upload-commit","POST",{files:pendingFiles});
    let log=['<span class="dim">$ 寫入結果</span>'];
    let sum=0,det=0;
    if(r.ok){
      const pc=r.precheck;
      if(pc&&(pc.files||[]).length){
        log.push('');
        log.push('<span class="dim">$ 寫入前驗證（完整解析，非抽樣）</span>');
        pc.files.forEach(f=>{
          if(f.ok){
            log.push(`  <span class="ok">✓</span> ${esc(f.file)}　<span class="dim">解析 ${f.records} 筆，欄位格式全部正確</span>`);
          }else{
            log.push(`  <span class="err">✗</span> ${esc(f.file)}　<span class="err">未寫入</span>`);
            (f.problems||[]).forEach(p=>log.push(`      <span class="err">${esc(p)}</span>`));
          }
        });
        if((r.skipped_files||[]).length)
          log.push(`  <span class="warn">!</span> ${r.skipped_files.length} 份未通過驗證，已跳過不寫入`);
        log.push('');
      }
      const pf=r.primary_fill;
      if(pf&&pf.ok&&pf.fixed)
        log.push(`  <span class="dim">補上主欄位「報表識別號」${pf.fixed} 筆</span>`);
      r.results.forEach(x=>{
        const n=x.to_create||0;
        if(x.table.includes("彙總"))sum=n;else det=n;
        log.push(`  <span class="ok">✓</span> ${esc(x.table)}：新增 ${n} 筆${x.skipped_duplicate?`　<span class="dim">（略過重複 ${x.skipped_duplicate} 筆）</span>`:''}`);
        (x.warnings||[]).forEach(w=>log.push(`      <span class="warn">! ${esc(w)}</span>`));
      });
      document.getElementById("upDoneSum").innerHTML=`
        <div class="us"><div class="k">處理檔案</div><div class="v">${pendingFiles.length}</div></div>
        <div class="us"><div class="k">寫入狀態</div><div class="v g">成功</div></div>
        <div class="us"><div class="k">彙總</div><div class="v g">+${sum}</div></div>
        <div class="us"><div class="k">明細</div><div class="v g">+${det}</div></div>`;
      log.push('');
      log.push(`<span class="ok">✓ 完成：彙總 +${sum}，明細 +${det}</span>`);
      // 兩層檢核結果：格式驗證（能定位欄位）+ 四條勾稽（Lark 公式）
      const ck=r.checks;
      if(ck&&ck.ok&&ck.total){
        log.push('');
        log.push('<span class="dim">$ 逐欄位格式驗證</span>');
        const bad=ck.items.filter(i=>!i.fmt_ok);
        if(!bad.length){
          log.push(`  <span class="ok">✓</span> ${ck.total} 筆欄位格式全部正確`);
        }else{
          bad.forEach(i=>{
            log.push(`  <span class="err">✗</span> ${esc(i.no||"")}` +
              (i.purged?'　<span class="err">已隔離（未寫入）</span>':''));
            (i.fmt_problems||[]).forEach(p=>log.push(`      <span class="err">${esc(p)}</span>`));
            if(i.purge_error)log.push(`      <span class="err">隔離失敗：${esc(i.purge_error)}</span>`);
          });
        }
        log.push('');
        log.push('<span class="dim">$ 四條金額勾稽（系統公式自動計算）</span>');
        ck.items.filter(i=>i.fmt_ok).forEach(i=>{
          const fail=[i.c1,i.c2,i.c3,i.c4].some(x=>x!=="PASS");
          const marks=[i.c1,i.c2,i.c3,i.c4].map((c,n)=>
            c==="PASS"?`<span class="ok">${n+1}✓</span>`:`<span class="err">${n+1}✗</span>`).join(" ");
          log.push(`  <span class="${fail?"err":"ok"}">${fail?"✗":"✓"}</span> ${esc(i.no||"")}　${marks}　${esc(i.result||"")}`);
        });
        log.push('');
        const bits=[];
        if(ck.passed)bits.push(`<span class="ok">${ck.passed} 筆已歸檔</span>`);
        if(ck.pending)bits.push(`<span class="warn">${ck.pending} 筆待確認</span>`);
        if(ck.fmt_failed)bits.push(`<span class="err">${ck.fmt_failed} 筆格式錯誤已隔離</span>`);
        // 原件歸檔
        const at=r.attachments;
        if(at&&at.ok){
          log.push('');
          log.push('<span class="dim">$ 原件歸檔（附加至「對帳單PDF」）</span>');
          (at.items||[]).forEach(i=>log.push(`  <span class="ok">✓</span> ${esc(i.no||"")}　<span class="dim">${esc(i.file||"")}</span>`));
          (at.failed||[]).forEach(f=>log.push(`  <span class="warn">!</span> ${esc(f.no||"")}　<span class="warn">${esc(f.error||"")}</span>`));
          if(at.attached)bits.push(`<span class="ok">${at.attached} 份原件已附</span>`);
          if((at.failed||[]).length)bits.push(`<span class="warn">${at.failed.length} 份原件未附</span>`);
        }else if(at&&!at.ok){
          bits.push(`<span class="warn">原件歸檔失敗</span>`);
        }
        log.push(bits.join('，')||'—');
        document.getElementById("upDoneSum").innerHTML+=`
          <div class="us"><div class="k">檢核通過</div><div class="v g">${ck.passed}</div></div>
          <div class="us"><div class="k">待確認</div><div class="v ${ck.pending?"r":""}">${ck.pending}</div></div>
          ${ck.fmt_failed?`<div class="us"><div class="k">格式錯誤</div><div class="v r">${ck.fmt_failed}</div></div>`:''}`;
      }
      // 自動刷新工作台（對帳單），不必手動按「重新同步」
      log.push('<span class="dim">$ 已自動刷新「對帳單彙總」與「對帳單明細」</span>');
      try{
        await loadSettlements(true);
        renderStl(); renderStd();
      }catch(_){}
      toast(ck&&(ck.pending||ck.fmt_failed)
        ? `寫入完成，${ck.fmt_failed?ck.fmt_failed+" 筆格式錯誤已隔離，":""}${ck.pending?ck.pending+" 筆待確認":""}`
        : `寫入成功：彙總 +${sum}，明細 +${det}`);
    }else{
      log.push(`  <span class="err">✗ 寫入失敗：${esc(r.error||"未知錯誤")}</span>`);
      toast("寫入失敗",true);
    }
    showUploadLog("upDonePre",log);
    return r;
  }catch(e){
    document.getElementById("upDonePre").innerHTML='<span class="err">✗ '+esc(e.message)+'</span>';
    toast("寫入失敗",true);
  }finally{
    if(btn){ btn.disabled=upQ.busy; btn.textContent=btnTxt||"開始辨識並寫入"; }
  }
}

document.getElementById("btnAnalyze").onclick=analyze;
document.getElementById("btnClear").onclick=()=>{
  if(upQ.busy)return;
  upFiles=[];renderUpFiles();
  document.getElementById("upPreview").style.display="none";
  document.getElementById("upDone").style.display="none";setStep(1);
};
document.getElementById("btnAgain").onclick=()=>{
  if(upQ.busy)return;
  upFiles=[];renderUpFiles();
  document.getElementById("upDone").style.display="none";
  document.getElementById("upPreview").style.display="none";setStep(1);
};
/* 跳到上傳頁並預選報表類型 */
const UP_HINT={settlement:"選 .pdf 對帳單",tax:"選 .pdf 稅單",wallet:"選 .xlsx 錢包報表",income:"選 .xlsx 進帳報表"};
function selectKind(k){
  const card=document.querySelector(`#v-upload .up-type[data-kind="${k}"]`);
  if(!card)return;
  const wasOn=card.classList.contains("on");
  document.querySelectorAll("#v-upload .up-type").forEach(x=>x.classList.remove("on"));
  const el=document.querySelector("#v-upload .uz-s");
  if(wasOn){
    if(el)el.textContent="自動掃描子資料夾，支援 PDF 對帳單、稅單及 Excel 錢包、進帳報表。每份上限 20 MB。";
    return;
  }
  card.classList.add("on");
  const hint=UP_HINT[k]||"";
  if(el)el.textContent=hint+"（仍可混選檔案或拖入整個資料夾，包含子資料夾）";
}
document.querySelectorAll("#v-upload .up-type[data-kind]").forEach(c=>{
  c.onclick=()=>selectKind(c.dataset.kind);
});
function goUpload(kind){
  go("upload");
  if(kind)selectKind(kind);
}
document.querySelectorAll("#v-upload .up-type").forEach(t=>t.onclick=()=>selectKind(t.dataset.kind));


/* ---------- 對帳單頁事件 ---------- */
["stlQ","stlYm"].forEach(id=>document.getElementById(id).oninput=renderStl);
document.getElementById("stlReset").onclick=()=>{
  document.getElementById("stlQ").value="";document.getElementById("stlYm").value="";renderStl();
};
document.getElementById("stlSort").onclick=e=>{
  stlSort=stlSort==="no"?"amt":"no";
  e.target.textContent=stlSort==="no"?"改依金額排序":"改依單號排序";renderStl();
};
["stdQ","stdTypeSel","stdYm","stdFile"].forEach(id=>document.getElementById(id).oninput=renderStd);
document.getElementById("stdReset").onclick=()=>{
  ["stdQ","stdTypeSel","stdYm","stdFile"].forEach(id=>document.getElementById(id).value="");
  renderStd();
};
