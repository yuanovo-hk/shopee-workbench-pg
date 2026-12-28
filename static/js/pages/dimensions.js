/* ---------- 維度頁 KPI 與動態選項 ---------- */
function _setTxt(id,val){const e=document.getElementById(id);if(e)e.textContent=val;}
function updateDimKpis(){
  // 公司
  const coN=COMPANY.length, coNat=COMPANY.filter(c=>c.type==="自然人").length,
        coBiz=COMPANY.filter(c=>c.type==="商行(獨資)").length,
        coLnk=COMPANY.filter(c=>c.shops&&c.shops.length).length;
  _setTxt("coK1",coN||"—"); _setTxt("coK2",coN?coNat:"—"); _setTxt("coK3",coN?coBiz:"—");
  _setTxt("coK4",coN?coLnk:"—"); _setTxt("coK4D",coN?`其餘 ${coN-coLnk} 家無賣場`:"—");
  _setTxt("coFound",coN?`${coN} 筆`:"0 筆");
  // 人員
  const peN=PERSON.length, peOp=PERSON.filter(x=>x.role==="營運商").length,
        peSl=PERSON.filter(x=>x.role==="業務").length,
        peTel=PERSON.filter(x=>x.tel).length;
  _setTxt("peK1",peN||"—"); _setTxt("peK2",peN?peOp:"—"); _setTxt("peK3",peN?peSl:"—");
  _setTxt("peK4",peN?`${peTel} / ${peN}`:"—");
  _setTxt("peK4D",peN?(peTel===peN?"全部已填":`尚缺 ${peN-peTel} 筆`):"—");
  _setTxt("peFound",peN?`${peN} 筆`:"0 筆");
  // 銀行帳戶
  const bkN=BANK.length, bkNat=BANK.filter(b=>b.type==="自然人").length,
        bkCo=BANK.filter(b=>b.type==="公司").length,
        bkLnk=BANK.filter(b=>b.shops&&b.shops.length).length;
  _setTxt("bkK1",bkN||"—"); _setTxt("bkK2",bkN?bkNat:"—"); _setTxt("bkK3",bkN?bkCo:"—");
  _setTxt("bkK4",bkN?bkLnk:"—"); _setTxt("bkK4D",bkN?`其餘 ${bkN-bkLnk} 個無賣場`:"—");
  _setTxt("bkFound",bkN?`${bkN} 筆`:"0 筆");
  // 門號
  const phN=PHONE.length, phUniq=new Set(PHONE.map(p=>p.num).filter(Boolean)).size,
        phOn=PHONE.filter(p=>p.stat==="使用中").length,
        phOff=PHONE.filter(p=>p.stat==="停話").length,
        phLnk=PHONE.filter(p=>p.shops&&p.shops.length).length;
  _setTxt("phK1",phN||"—"); _setTxt("phK1D",phN?`${phUniq} 個唯一號碼`:"—");
  _setTxt("phK2",phN?phOn:"—"); _setTxt("phK3",phN?phOff:"—");
  _setTxt("phK4",phN?phLnk:"—"); _setTxt("phK4D",phN?`其餘 ${phN-phLnk} 個無賣場`:"—");
  _setTxt("phFound",phN?`${phN} 筆`:"0 筆");
}

/* ---------- 公司 ---------- */
function rowsCompany(){
  const q=document.getElementById("coQ").value.trim().toLowerCase();
  const t=document.getElementById("coType").value;
  const s=document.getElementById("coStat").value;
  const l=document.getElementById("coLink").value;
  return COMPANY.filter(c=>{
    if(q&&![c.id,c.name,c.boss,c.tax].some(x=>String(x).toLowerCase().includes(q)))return false;
    if(t&&c.type!==t)return false;
    if(s&&c.stat!==s)return false;
    if(l==="y"&&!c.shops.length)return false;
    if(l==="n"&&c.shops.length)return false;
    return true;
  });
}
function renderCompany(){
  updateDimKpis();
  makeTable("co",rowsCompany(),c=>`<tr data-co="${esc(c.id)}">
    <td class="mono">${esc(c.id)}</td><td>${v(c.name)}</td>
    <td>${c.type?`<span class="tag ${c.type==="自然人"?"n":"b"}">${esc(c.type)}</span>`:B}</td>
    <td class="mono">${v(c.tax)}</td><td>${v(c.boss)}</td><td>${v(c.biz)}</td>
    <td>${c.stat?`<span class="tag ${c.stat==="YES"?"g":c.stat==="NO"?"r":"w"}">${esc(c.stat)}</span>`:B}</td>
    <td>${relBtn("shop",c.shops)}</td>
    <td>${relBtn("bank",c.banks)}</td>
    <td>${relBtn("phone",c.phones)}</td>
  </tr>`,"emCompany","tbCompany");
  document.querySelectorAll("#tbCompany tr").forEach(tr=>tr.onclick=()=>editCompany(tr.dataset.co));
}
function editCompany(id){
  const c=COMPANY.find(x=>x.id===id);if(!c)return;
  const relHtml=`<div class="sec">關聯（唯讀，來自雙向連結）</div>
    <div class="rel-cap">賣場 ${c.shops.length} · 銀行 ${c.banks.length} · 門號 ${c.phones.length}</div>
    <div class="rel-list">
      ${c.shops.map(s=>`<div class="rel-row"><div class="rm"><div class="mono">${esc(s)}</div>
        <div class="rt">賣場</div></div><span class="tag b">賣場</span></div>`).join("")}
      ${c.banks.map(b=>`<div class="rel-row"><div class="rm"><div class="mono">${esc(b.acct||"（帳號待補）")}</div>
        <div class="rt">${esc(b.bank)} · 戶名 ${esc(b.holder)}</div></div><span class="tag n">銀行</span></div>`).join("")}
      ${c.phones.map(p=>`<div class="rel-row"><div class="rm"><div class="mono">${esc(p.num)}</div>
        <div class="rt">${esc(p.tel)} · ${esc(p.type)}</div></div>
        <span class="tag ${p.stat==="使用中"?"g":"r"}">${esc(p.stat)}</span></div>`).join("")}
      ${(!c.shops.length&&!c.banks.length&&!c.phones.length)?'<div class="rel-row"><div class="rm na">無任何關聯</div></div>':""}
    </div>`;
  openDrawer("編輯公司 · "+c.id,"01 公司 · 基本與常用欄位",
   relHtml+`
    <div class="sec">基本資料</div>
    <div class="form">
      <label>公司編號<span class="req">*</span></label><input id="f_id" value="${esc(c.id)}">
      <label>名稱<span class="req">*</span></label><input id="f_name" value="${esc(c.name)}">
      <label>公司類別</label><select id="f_type">
        ${["自然人","商行(獨資)","有限公司"].map(o=>`<option ${c.type===o?"selected":""}>${o}</option>`).join("")}
      </select>
      <label>統一編號／身分證</label><input id="f_tax" value="${esc(c.tax)}">
      <label>負責人</label><input id="f_boss" value="${esc(c.boss)}">
    </div>
    <div class="sec">營運</div>
    <div class="form">
      <label>營運項目</label><select id="f_biz">
        <option value="">（未選）</option>
        ${["蝦皮","蝦皮 / 酷澎","蝦皮 / 酷澎 / 蝦皮掛口","蝦皮 / 蝦皮掛口","酷澎","蝦皮掛口"]
          .map(o=>`<option ${c.biz===o?"selected":""}>${o}</option>`).join("")}
      </select>
      <label>最新狀態</label><select id="f_stat">
        <option value="">（未選）</option>
        ${["YES","NO","其他(原因備註)"].map(o=>`<option ${c.stat===o?"selected":""}>${o}</option>`).join("")}
      </select>
      <label>備註</label><textarea id="f_note">${esc(c.note)}</textarea>
    </div>
    <div class="sec">其他欄位</div>
    <div class="form">
      <label>登記地址</label><input id="f_addr" value="${esc(c.addr)}" placeholder="請輸入登記地址">
      <label>登記電話</label><input id="f_tel" value="${esc(c.tel)}">
      <label>稅籍編號</label><input id="f_reg" value="${esc(c.reg)}">
    </div>`,
   async ()=>{
     const nid=document.getElementById("f_id").value.trim();
     const nm=document.getElementById("f_name").value.trim();
     if(!nid){toast("公司編號必填",true);return false;}
     if(!nm){toast("名稱必填",true);return false;}
     if(COMPANY.some(x=>x.id===nid&&x!==c)){toast("公司編號已存在："+nid,true);return false;}
     if(!c._rid){toast("此筆缺少資料庫記錄 ID，請先重新同步",true);return false;}
     const patch={
       id:nid,name:nm,type:document.getElementById("f_type").value,
       tax:document.getElementById("f_tax").value.trim(),
       boss:document.getElementById("f_boss").value.trim(),
       biz:document.getElementById("f_biz").value,
       stat:document.getElementById("f_stat").value,
       note:document.getElementById("f_note").value.trim(),
       addr:document.getElementById("f_addr").value.trim(),
       tel:document.getElementById("f_tel").value.trim(),
       reg:document.getElementById("f_reg").value.trim()
     };
     const res=await writeRecord("company","update",patch,c._rid);
     if(!res)return false;
     Object.assign(c,patch);
     renderCompany();return true;
   });
}
function addCompany(){
  openDrawer("新增公司","01 公司 · 建立後可再補齊其他欄位",
   `<div class="sec">基本資料</div>
    <div class="form">
      <label>公司編號<span class="req">*</span></label><input id="f_id" placeholder="例：11-48">
      <label>名稱<span class="req">*</span></label><input id="f_name" placeholder="公司或自然人名稱">
      <label>公司類別</label><select id="f_type">
        <option>自然人</option><option>商行(獨資)</option><option>有限公司</option></select>
      <label>統一編號／身分證</label><input id="f_tax">
      <label>負責人</label><input id="f_boss">
      <label>營運項目</label><select id="f_biz"><option value="">（未選）</option>
        <option>蝦皮</option><option>蝦皮 / 酷澎</option><option>蝦皮 / 酷澎 / 蝦皮掛口</option>
        <option>蝦皮 / 蝦皮掛口</option><option>酷澎</option><option>蝦皮掛口</option></select>
      <label>最新狀態</label><select id="f_stat"><option value="">（未選）</option>
        <option>YES</option><option>NO</option><option>其他(原因備註)</option></select>
      <label>備註</label><textarea id="f_note"></textarea>
    </div>`,
   async ()=>{
     const nid=document.getElementById("f_id").value.trim();
     const nm=document.getElementById("f_name").value.trim();
     if(!nid){toast("公司編號必填",true);return false;}
     if(!nm){toast("名稱必填",true);return false;}
     if(COMPANY.some(x=>x.id===nid)){toast("公司編號已存在："+nid,true);return false;}
     const patch={
       id:nid,name:nm,type:document.getElementById("f_type").value,
       tax:document.getElementById("f_tax").value.trim(),
       boss:document.getElementById("f_boss").value.trim(),
       biz:document.getElementById("f_biz").value,
       stat:document.getElementById("f_stat").value,
       note:document.getElementById("f_note").value.trim()
     };
     const res=await writeRecord("company","create",patch);
     if(!res)return false;
     const rid=(res.data&&res.data.record_id_list&&res.data.record_id_list[0])||"";
     COMPANY.unshift({...patch,addr:"",tel:"",reg:"",shops:[],banks:[],phones:[],_rid:rid});
     state.co.page=0;renderCompany();return true;
   });
}

/* ---------- 人員 ---------- */
function rowsPerson(){
  const q=document.getElementById("peQ").value.trim().toLowerCase();
  const r=document.getElementById("peRole").value;
  const s=document.getElementById("peStat").value;
  const p=document.getElementById("pePhone").value;
  return PERSON.filter(x=>{
    if(q&&![x.id,x.name,x.tel].some(y=>String(y).toLowerCase().includes(q)))return false;
    if(r&&x.role!==r)return false;
    if(s&&x.stat!==s)return false;
    if(p==="y"&&!x.tel)return false;
    if(p==="n"&&x.tel)return false;
    return true;
  });
}
function renderPerson(){
  updateDimKpis();
  makeTable("pe",rowsPerson(),x=>`<tr data-pe="${esc(x.id)}"${x.dirty?' style="background:var(--up-bg)"':''}>
    <td class="mono">${esc(x.id)}</td><td>${esc(x.name)}${x.dirty?' <span class="tag r">待核對</span>':''}</td>
    <td><span class="tag ${x.role==="營運商"?"b":x.role==="業務"?"n":"r"}">${esc(x.role)}</span></td>
    <td>${x.stat?`<span class="tag ${x.stat==="合作中"?"g":"w"}">${esc(x.stat)}</span>`:B}</td>
    <td>${v(x.biz)}</td><td>${x.tel?esc(x.tel):'<span class="tag r">空白</span>'}</td>
    <td>${relBtn("shop",x.shopsOp)}</td>
    <td>${relBtn("shop",x.shopsSales)}</td>
    <td>${v(x.wallet)}</td></tr>`,"emPerson","tbPerson");
  document.querySelectorAll("#tbPerson tr").forEach(tr=>tr.onclick=()=>editPerson(tr.dataset.pe));
}
function personForm(x){
  const both=[...(x.shopsOp||[]).map(s=>({s,t:"營運商"})),...(x.shopsSales||[]).map(s=>({s,t:"業務"}))];
  const relH=x.dirty
    ? `<div class="rel-dirty"><b>異常資料提醒</b><br>${esc(x.dirtyNote)}</div>`
    : `<div class="sec">關聯賣場（唯讀，來自雙向連結）</div>
       <div class="rel-cap">營運商 ${x.shopsOp.length} · 業務 ${x.shopsSales.length}</div>
       <div class="rel-list">${both.length?both.map(o=>`<div class="rel-row"><div class="rm">
         <div class="mono">${esc(o.s)}</div><div class="rt">${o.t}身分</div></div>
         <span class="tag ${o.t==="營運商"?"b":"n"}">${o.t}</span></div>`).join("")
         :'<div class="rel-row"><div class="rm na">無關聯賣場</div></div>'}</div>`;
  return relH+`
   <div class="sec">基本資料</div>
   <div class="form">
     <label>編號<span class="req">*</span></label><input id="f_id" value="${esc(x.id)}">
     <label>名稱<span class="req">*</span></label><input id="f_name" value="${esc(x.name)}">
     <label>角色<span class="req">*</span></label><select id="f_role">
       ${["營運商","業務","異常"].map(o=>`<option ${x.role===o?"selected":""}>${o}</option>`).join("")}</select>
     <label>合作狀態</label><select id="f_stat">
       ${["合作中","終止"].map(o=>`<option ${x.stat===o?"selected":""}>${o}</option>`).join("")}</select>
     <label>營運項目</label><input id="f_biz" value="${esc(x.biz)}">
   </div>
   <div class="sec">聯絡資訊</div>
   <div class="form">
     <label>聯絡電話</label><input id="f_tel" value="${esc(x.tel)}" placeholder="請輸入聯絡電話">
     <label>錢包結算方式</label><input id="f_wallet" value="${esc(x.wallet)}">
   </div>`;
}
function editPerson(id){
  const x=PERSON.find(y=>y.id===id);if(!x)return;
  openDrawer("編輯人員 · "+x.id,"02 人 · 營運商與業務資料",personForm(x),async ()=>{
    const nid=document.getElementById("f_id").value.trim();
    const nm=document.getElementById("f_name").value.trim();
    if(!nid){toast("編號必填",true);return false;}
    if(!nm){toast("名稱必填",true);return false;}
    if(PERSON.some(y=>y.id===nid&&y!==x)){toast("編號已存在："+nid,true);return false;}
    if(!x._rid){toast("此筆缺少資料庫記錄 ID，請先重新同步",true);return false;}
    const patch={
      id:nid,name:nm,role:document.getElementById("f_role").value,
      stat:document.getElementById("f_stat").value,
      biz:document.getElementById("f_biz").value.trim(),
      tel:document.getElementById("f_tel").value.trim(),
      wallet:document.getElementById("f_wallet").value.trim()
    };
    const res=await writeRecord("person","update",patch,x._rid);
    if(!res)return false;
    Object.assign(x,patch);
    renderPerson();return true;
  });
}
function addPerson(){
  openDrawer("新增人員","02 人 · 請選擇正確「角色」以便分類統計",
   `<div class="sec">基本資料</div>
    <div class="form">
      <label>編號<span class="req">*</span></label><input id="f_id" placeholder="例：P-14">
      <label>名稱<span class="req">*</span></label><input id="f_name">
      <label>角色<span class="req">*</span></label><select id="f_role">
        <option>營運商</option><option>業務</option><option>異常</option></select>
      <label>合作狀態</label><select id="f_stat"><option>合作中</option><option>終止</option></select>
      <label>營運項目</label><input id="f_biz">
      <label>聯絡電話</label><input id="f_tel" placeholder="請輸入聯絡電話">
      <label>錢包結算方式</label><input id="f_wallet" value="月結">
    </div>`,async ()=>{
    const nid=document.getElementById("f_id").value.trim();
    const nm=document.getElementById("f_name").value.trim();
    if(!nid){toast("編號必填",true);return false;}
    if(!nm){toast("名稱必填",true);return false;}
    if(PERSON.some(y=>y.id===nid)){toast("編號已存在："+nid,true);return false;}
    const patch={
      id:nid,name:nm,role:document.getElementById("f_role").value,
      stat:document.getElementById("f_stat").value,
      biz:document.getElementById("f_biz").value.trim(),
      tel:document.getElementById("f_tel").value.trim(),
      wallet:document.getElementById("f_wallet").value.trim()
    };
    const res=await writeRecord("person","create",patch);
    if(!res)return false;
    const rid=(res.data&&res.data.record_id_list&&res.data.record_id_list[0])||"";
    PERSON.unshift({...patch,shopsOp:[],shopsSales:[],_rid:rid});
    state.pe.page=0;renderPerson();return true;
  });
}

/* ---------- 銀行帳戶 ---------- */
function rowsBank(){
  const q=document.getElementById("bkQ").value.trim().toLowerCase();
  const n=document.getElementById("bkName").value;
  const t=document.getElementById("bkType").value;
  const l=document.getElementById("bkLink").value;
  return BANK.filter(b=>{
    if(q&&![b.id,b.acct,b.holder].some(x=>String(x).toLowerCase().includes(q)))return false;
    if(n&&b.bank!==n)return false;
    if(t&&b.type!==t)return false;
    if(l==="y"&&!b.shops.length)return false;
    if(l==="n"&&b.shops.length)return false;
    return true;
  });
}
function renderBank(){
  updateDimKpis();
  makeTable("bk",rowsBank(),b=>`<tr data-bk="${esc(b.id)}">
    <td class="mono">${esc(b.id)}</td><td>${v(b.bank)}</td><td class="mono">${v(b.code)}</td>
    <td class="mono">${b.acct?esc(b.acct):'<span class="tag w">待補</span>'}</td>
    <td>${v(b.holder)}</td>
    <td>${b.type?`<span class="tag ${b.type==="公司"?"b":"n"}">${esc(b.type)}</span>`:B}</td>
    <td class="mono">${v(b.tax)}</td>
    <td>${relBtn("shop",b.shops)}</td>
    <td>${b.comp&&b.comp!=="—（無歸屬公司）"?`<button class="relbtn" data-rel="comp" data-val="${esc(b.comp)}">${esc(b.comp)}</button>`:'<span class="tag w">無歸屬</span>'}</td></tr>`,
    "emBank","tbBank");
  document.querySelectorAll("#tbBank tr").forEach(tr=>tr.onclick=()=>editBank(tr.dataset.bk));
}
function _companyOptionsHtml(selRid){
  const list=COMPANY.slice().sort((a,b)=>String(a.id||"").localeCompare(String(b.id||"")));
  return '<option value="">（未綁定公司）</option>'+list.map(c=>
    `<option value="${esc(c._rid)}" ${c._rid===selRid?"selected":""}>${esc((c.id?c.id+" ":"")+(c.name||"")+(c.tax?" · "+c.tax:""))}</option>`
  ).join("");
}
function bankForm(b){
  return `<div class="sec">關聯（唯讀）</div>
   <div class="rel-cap">賣場 ${b.shops.length} · 所屬公司 ${esc(b.comp||"—")}</div>
   <div class="rel-list">
     ${b.shops.map(s=>`<div class="rel-row"><div class="rm"><div class="mono">${esc(s)}</div>
       <div class="rt">賣場</div></div><span class="tag b">賣場</span></div>`).join("")}
     ${b.shops.length?"":'<div class="rel-row"><div class="rm na">無關聯賣場</div></div>'}
   </div>
   <div class="sec">帳戶資料</div>
   <div class="form">
     <label>編號<span class="req">*</span></label><input id="f_id" value="${esc(b.id)}">
     <label>銀行名稱<span class="req">*</span></label><input id="f_bank" value="${esc(b.bank)}">
     <label>銀行代號</label><input id="f_code" value="${esc(b.code)}" placeholder="例：004">
     <label>銀行帳號<span class="req">*</span></label><input id="f_acct" value="${esc(b.acct)}" placeholder="完整帳號，勿只留後四碼">
     <label>銀行戶名<span class="req">*</span></label><input id="f_holder" value="${esc(b.holder)}">
     <label>類別</label><select id="f_type"><option value="">（未選）</option>
       <option ${b.type==="自然人"?"selected":""}>自然人</option>
       <option ${b.type==="公司"?"selected":""}>公司</option></select>
     <label>身分證／統編</label><input id="f_tax" value="${esc(b.tax)}">
     <label>所屬公司</label><select id="f_comp_rid">${_companyOptionsHtml(b.comp_rid||"")}</select>
   </div>`;
}
function editBank(id){
  const b=BANK.find(x=>x.id===id);if(!b)return;
  openDrawer("編輯銀行帳戶 · "+b.id,"03 銀行帳戶 · 帳號需完整正確",bankForm(b),async ()=>{
    const nid=document.getElementById("f_id").value.trim();
    const bankNm=document.getElementById("f_bank").value.trim();
    const acct=document.getElementById("f_acct").value.trim();
    const holder=document.getElementById("f_holder").value.trim();
    if(!nid){toast("編號必填",true);return false;}
    if(BANK.some(x=>x.id===nid&&x!==b)){toast("編號已存在："+nid,true);return false;}
    if(!bankNm){toast("銀行名稱必填",true);return false;}
    if(!acct){toast("銀行帳號必填——不允許留空或只填後四碼",true);return false;}
    if(!holder){toast("銀行戶名必填",true);return false;}
    if(!b._rid){toast("此筆缺少資料庫記錄 ID，請先重新同步",true);return false;}
    const patch={
      id:nid,bank:bankNm,code:document.getElementById("f_code").value.trim(),
      acct:acct,holder:holder,type:document.getElementById("f_type").value,
      tax:document.getElementById("f_tax").value.trim(),
      comp_rid:document.getElementById("f_comp_rid").value
    };
    const res=await writeRecord("bank","update",patch,b._rid);
    if(!res)return false;
    try{localStorage.removeItem(_CK+"dimensions");}catch(_){}
    await loadDimensions(true);
    return true;
  });
}
function addBank(){
  openDrawer("新增銀行帳戶","03 銀行帳戶 · 帳號與戶名需完全正確",
   `<div class="sec">帳戶資料</div>
    <div class="form">
      <label>編號<span class="req">*</span></label><input id="f_id" placeholder="例：12-010-1">
      <label>銀行名稱<span class="req">*</span></label><input id="f_bank" placeholder="例：臺灣銀行">
      <label>銀行代號</label><input id="f_code" placeholder="例：004">
      <label>銀行帳號<span class="req">*</span></label><input id="f_acct" placeholder="完整帳號">
      <label>銀行戶名<span class="req">*</span></label><input id="f_holder">
      <label>類別</label><select id="f_type"><option>自然人</option><option>公司</option></select>
      <label>身分證／統編</label><input id="f_tax">
      <label>所屬公司</label><select id="f_comp_rid">${_companyOptionsHtml("")}</select>
    </div>`,async ()=>{
    const nid=document.getElementById("f_id").value.trim();
    const bankNm=document.getElementById("f_bank").value.trim();
    const acct=document.getElementById("f_acct").value.trim();
    const holder=document.getElementById("f_holder").value.trim();
    if(!nid){toast("編號必填",true);return false;}
    if(BANK.some(x=>x.id===nid)){toast("編號已存在："+nid,true);return false;}
    if(!bankNm){toast("銀行名稱必填",true);return false;}
    if(!acct){toast("銀行帳號必填",true);return false;}
    if(!holder){toast("銀行戶名必填",true);return false;}
    const patch={
      id:nid,bank:bankNm,code:document.getElementById("f_code").value.trim(),
      acct:acct,holder:holder,type:document.getElementById("f_type").value,
      tax:document.getElementById("f_tax").value.trim(),
      comp_rid:document.getElementById("f_comp_rid").value
    };
    const res=await writeRecord("bank","create",patch);
    if(!res)return false;
    try{localStorage.removeItem(_CK+"dimensions");}catch(_){}
    state.bk.page=0;
    await loadDimensions(true);
    return true;
  });
}

/* ---------- 門號 ---------- */
function _parseIsoDate(s){
  const m=String(s||"").trim().match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/);
  if(!m)return null;
  const d=new Date(Number(m[1]),Number(m[2])-1,Number(m[3]));
  return isNaN(d.getTime())?null:d;
}
function _fmtIsoDate(d){
  if(!d)return "";
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;
}
function _fmtSlashDate(s){
  const d=_parseIsoDate(s);
  if(!d)return "";
  return `${d.getFullYear()}/${String(d.getMonth()+1).padStart(2,"0")}/${String(d.getDate()).padStart(2,"0")}`;
}
/* 自然月加法：月底自動對齊目標月份最後一天（例：1/31 + 1 個月 = 2/28） */
function _addNaturalMonths(d,months){
  const y=d.getFullYear(), m=d.getMonth()+months, day=d.getDate();
  const lastDay=new Date(y,m+1,0).getDate();
  return new Date(y,m,Math.min(day,lastDay));
}
/* 門號儲值／續約到期判定：
   1) 優先取 04 門號「下次儲值/續約日」(next_date)
   2) 若為使用中之預付卡且未填 next_date，改以「儲值/月租起始日」(start_date) + 1 個自然月推算 */
window._phoneAlertDays=window._phoneAlertDays||{advance:7,urgent:3};
function phoneDueInfo(p,advanceDays){
  if(!p||p.stat!=="使用中")return {status:"inactive",days:null,due:"",est:false};
  const adv=Number(advanceDays||(window._phoneAlertDays&&window._phoneAlertDays.advance)||7);
  const now=new Date();
  const today=new Date(now.getFullYear(),now.getMonth(),now.getDate());
  let due=_parseIsoDate(p.next_date);
  let est=false;
  if(!due && p.type==="預付卡"){
    const st=_parseIsoDate(p.start_date);
    if(st){ due=_addNaturalMonths(st,1); est=true; }
  }
  if(!due){
    return p.type==="預付卡"?{status:"nodate",days:null,due:"",est:false}:{status:"none",days:null,due:"",est:false};
  }
  const days=Math.round((due.getTime()-today.getTime())/86400000);
  const dueStr=`${due.getFullYear()}/${String(due.getMonth()+1).padStart(2,"0")}/${String(due.getDate()).padStart(2,"0")}`;
  const status=days<0?"overdue":(days<=adv?"soon":"ok");
  return {status,days,due:dueStr,est};
}
function updatePhoneAlertChrome(){
  const badge=document.getElementById("sidePhoneBadge");
  const bar=document.getElementById("phoneUrgentBar");
  const adv=Number((window._phoneAlertDays&&window._phoneAlertDays.advance)||7);
  const urg=Number((window._phoneAlertDays&&window._phoneAlertDays.urgent)??3);
  const list=PHONE.map(p=>({p,di:phoneDueInfo(p,adv)}));
  const over=list.filter(x=>x.di.status==="overdue");
  const soon=list.filter(x=>x.di.status==="soon");
  const need=[...over,...soon].sort((a,b)=>{
    const sa=(a.p.shops&&a.p.shops.length)?0:1, sb=(b.p.shops&&b.p.shops.length)?0:1;
    if(sa!==sb)return sa-sb;
    return (a.di.days??9999)-(b.di.days??9999);
  });
  const urgSoon=soon.filter(x=>x.di.days!==null&&x.di.days<=urg);
  const urgentAll=[...over,...urgSoon].sort((a,b)=>{
    const sa=(a.p.shops&&a.p.shops.length)?0:1, sb=(b.p.shops&&b.p.shops.length)?0:1;
    if(sa!==sb)return sa-sb;
    return (a.di.days??9999)-(b.di.days??9999);
  });

  if(badge){
    if(need.length>0){
      badge.textContent=need.length>99?"99+":String(need.length);
      badge.classList.toggle("warn",urgentAll.length===0);
      badge.style.display="inline-flex";
      badge.title=`${need.length} 支門號需儲值（已逾期 ${over.length} · ${adv}天內到期 ${soon.length}）`;
    }else{
      badge.style.display="none";
      badge.textContent="";
    }
  }

  if(!bar)return;
  if(!urgentAll.length){
    bar.style.display="none";
    return;
  }
  const sig=urgentAll.map(x=>`${x.p.num}:${x.di.status}:${x.di.days}`).sort().join("|");
  let dismissed="";
  try{dismissed=sessionStorage.getItem("ph_urgent_dismiss_sig")||"";}catch(_){}
  if(dismissed&&dismissed===sig){
    bar.style.display="none";
    return;
  }
  const hasOver=over.length>0;
  bar.classList.toggle("is-urgent",!hasOver);
  const ico=document.getElementById("phoneUrgentIco");
  const ttl=document.getElementById("phoneUrgentTitle");
  const sub=document.getElementById("phoneUrgentSub");
  if(ico)ico.textContent=hasOver?"🚨":"⚠️";
  const boundUrg=urgentAll.filter(x=>x.p.shops&&x.p.shops.length).length;
  const parts=[];
  if(over.length)parts.push(`${over.length} 支已逾期`);
  if(urgSoon.length)parts.push(`${urgSoon.length} 支 ${urg} 天內到期`);
  if(ttl)ttl.textContent=`門號儲值緊急提醒：${parts.join("、")}${boundUrg?`（含 ${boundUrg} 支已綁定賣場）`:""}`;
  if(sub){
    const topTxt=urgentAll.slice(0,3).map(x=>{
      const who=x.p.name||x.p.owner||"未填";
      const sh=(x.p.shops&&x.p.shops.length)?` [${x.p.shops[0]}${x.p.shops.length>1?`+${x.p.shops.length-1}`:""}]`:"";
      const st=x.di.status==="overdue"?`逾期${Math.abs(x.di.days)}天`:(x.di.days===0?"今日到期":`剩${x.di.days}天`);
      return `${x.p.num}（${who}${sh} · ${st}）`;
    }).join("　／　");
    sub.textContent=topTxt+(urgentAll.length>3?`　…等共 ${urgentAll.length} 支`:"");
  }
  bar.dataset.sig=sig;
  bar.style.display="flex";
}
window.updatePhoneAlertChrome=updatePhoneAlertChrome;
document.getElementById("phoneUrgentGo")?.addEventListener("click",()=>{
  go("phone");
  ["phQ","phStat","phTel","phType","phLink","phDue"].forEach(id=>{
    const el=document.getElementById(id);if(el)el.value="";
  });
  const st=document.getElementById("phStat"), du=document.getElementById("phDue");
  if(st)st.value="使用中";
  if(du)du.value="need";
  state.ph.page=0;
  renderPhone();
});
document.getElementById("phoneUrgentCfg")?.addEventListener("click",()=>{
  go("gov");
  if(typeof switchGovTab==="function")switchGovTab("notify");
});
document.getElementById("phoneUrgentClose")?.addEventListener("click",()=>{
  const bar=document.getElementById("phoneUrgentBar");
  if(!bar)return;
  try{if(bar.dataset.sig)sessionStorage.setItem("ph_urgent_dismiss_sig",bar.dataset.sig);}catch(_){}
  bar.style.display="none";
});
function phoneDueBadge(info){
  if(!info||info.status==="inactive"||info.status==="none")return '<span class="na-s">—</span>';
  if(info.status==="nodate")return '<span class="tag n" title="預付卡尚未填寫儲值日期">未填日期</span>';
  const estTxt=info.est?'<span style="font-size:11px;color:var(--ink3);margin-left:3px">(推算)</span>':"";
  if(info.status==="overdue")
    return `<span class="mono" style="font-size:12.5px">${esc(info.due)}</span> <span class="tag r" style="height:20px;font-size:11px">逾期 ${Math.abs(info.days)} 天</span>${estTxt}`;
  if(info.status==="soon")
    return `<span class="mono" style="font-size:12.5px">${esc(info.due)}</span> <span class="tag w" style="height:20px;font-size:11px">剩 ${info.days} 天</span>${estTxt}`;
  return `<span class="mono" style="font-size:12.5px">${esc(info.due)}</span> <span class="tag g" style="height:20px;font-size:11px">正常</span>${estTxt}`;
}
function rowsPhone(){
  const q=document.getElementById("phQ").value.trim().toLowerCase();
  const s=document.getElementById("phStat").value;
  const t=document.getElementById("phTel").value;
  const ty=document.getElementById("phType").value;
  const l=document.getElementById("phLink").value;
  const due=document.getElementById("phDue")?.value||"";
  return PHONE.filter(p=>{
    if(q&&![p.num,p.name,p.owner].some(x=>String(x).toLowerCase().includes(q)))return false;
    if(s&&p.stat!==s)return false;
    if(t&&p.tel!==t)return false;
    if(ty&&p.type!==ty)return false;
    if(l==="y"&&!p.shops.length)return false;
    if(l==="n"&&p.shops.length)return false;
    if(due){
      const di=phoneDueInfo(p);
      if(due==="need"&&di.status!=="overdue"&&di.status!=="soon")return false;
      if(due==="overdue"&&di.status!=="overdue")return false;
      if(due==="soon"&&di.status!=="soon")return false;
      if(due==="nodate"&&di.status!=="nodate")return false;
    }
    return true;
  });
}
function renderPhone(){
  updateDimKpis();
  updatePhoneAlertChrome();
  makeTable("ph",rowsPhone(),p=>{
    const di=phoneDueInfo(p);
    return `<tr data-ph="${esc(p.num)}" data-i="${PHONE.indexOf(p)}">
    <td class="mono">${esc(p.num)}</td><td>${v(p.name)}</td><td>${v(p.owner)}</td>
    <td>${v(p.tel)}</td>
    <td><span class="tag ${p.stat==="使用中"?"g":"r"}">${esc(p.stat)}</span></td>
    <td>${v(p.type)}</td><td>${v(p.mode)}</td>
    <td class="num">${p.fee?esc(p.fee):"—"}</td>
    <td>${phoneDueBadge(di)}</td>
    <td>${relBtn("shop",p.shops)}</td>
    <td>${p.comp&&p.comp!=="—"?`<button class="relbtn" data-rel="comp" data-val="${esc(p.comp)}">${esc(p.comp)}</button>`:'<span class="tag w">無歸屬</span>'}</td></tr>`;
  },"emPhone","tbPhone");
  document.querySelectorAll("#tbPhone tr").forEach(tr=>tr.onclick=()=>editPhone(+tr.dataset.i));
}
function _bindPhoneQuickRenew(){
  const btn=document.getElementById("btnPhoneRenew1M");
  if(!btn)return;
  btn.onclick=()=>{
    const now=new Date();
    const today=new Date(now.getFullYear(),now.getMonth(),now.getDate());
    const next=_addNaturalMonths(today,1);
    const nEl=document.getElementById("f_next_date");
    if(nEl)nEl.value=_fmtIsoDate(next);
    toast(`已依今日起算 +1 個自然月填入下次儲值日（${_fmtSlashDate(_fmtIsoDate(next))}），請按「儲存」寫入 PostgreSQL`);
  };
}
function phoneForm(p){
  const stIso=_fmtIsoDate(_parseIsoDate(p.start_date));
  const nxIso=_fmtIsoDate(_parseIsoDate(p.next_date));
  return `<div class="sec">關聯（唯讀）</div>
   <div class="rel-cap">賣場 ${p.shops.length} · 所屬公司 ${esc(p.comp||"—")}</div>
   <div class="rel-list">
     ${p.shops.map(s=>`<div class="rel-row"><div class="rm"><div class="mono">${esc(s)}</div>
       <div class="rt">賣場</div></div><span class="tag b">賣場</span></div>`).join("")}
     ${p.shops.length?"":'<div class="rel-row"><div class="rm na">無關聯賣場</div></div>'}
   </div>
   <div class="sec">門號資料</div>
   <div class="form">
     <label>電話號碼<span class="req">*</span></label><input id="f_num" value="${esc(p.num)}">
     <label>姓名</label><input id="f_name" value="${esc(p.name)}">
     <label>門號者</label><input id="f_owner" value="${esc(p.owner)}">
     <label>電信公司</label><select id="f_tel">
       ${["中華電信","台灣大哥大","遠傳電信","7-11預付卡"].map(o=>`<option ${p.tel===o?"selected":""}>${o}</option>`).join("")}</select>
     <label>狀態<span class="req">*</span></label><select id="f_stat">
       ${["使用中","停話"].map(o=>`<option ${p.stat===o?"selected":""}>${o}</option>`).join("")}</select>
     <label>門號類型</label><select id="f_type">
       ${["預付卡","月租(帝)","月租(謝)","戶主"].map(o=>`<option ${p.type===o?"selected":""}>${o}</option>`).join("")}</select>
     <label>使用型態</label><select id="f_mode">
       ${["一戶一門","一戶多門"].map(o=>`<option ${p.mode===o?"selected":""}>${o}</option>`).join("")}</select>
     <label>月租／儲值金額</label><input id="f_fee" value="${esc(p.fee)}" placeholder="數字">
     <label>儲值／月租起始日</label><input id="f_start_date" type="date" value="${esc(stIso)}">
     <label>下次儲值／續約日</label>
     <div style="display:flex;gap:6px;align-items:center">
       <input id="f_next_date" type="date" value="${esc(nxIso)}" style="flex:1">
       <button type="button" class="btn sm" id="btnPhoneRenew1M" title="保留起始日不動，依今日起算 +1 個自然月並填入下次儲值日">今日已儲值 +1個月</button>
     </div>
     <label>所屬公司</label><select id="f_comp_rid">${_companyOptionsHtml(p.comp_rid||"")}</select>
   </div>`;
}
function editPhone(i){
  const p=PHONE[i];if(!p)return;
  openDrawer("編輯門號 · "+p.num,"04 門號 · 使用狀態、儲值到期與基本資料",phoneForm(p),async ()=>{
    const nn=document.getElementById("f_num").value.trim();
    if(!nn){toast("電話號碼必填",true);return false;}
    if(!p._rid){toast("此筆缺少資料庫記錄 ID，請先重新同步",true);return false;}
    const patch={
      num:nn,name:document.getElementById("f_name").value.trim(),
      owner:document.getElementById("f_owner").value.trim(),
      tel:document.getElementById("f_tel").value,
      stat:document.getElementById("f_stat").value,
      type:document.getElementById("f_type").value,
      mode:document.getElementById("f_mode").value,
      fee:document.getElementById("f_fee").value.trim(),
      start_date:_fmtSlashDate(document.getElementById("f_start_date").value),
      next_date:_fmtSlashDate(document.getElementById("f_next_date").value),
      comp_rid:document.getElementById("f_comp_rid").value
    };
    const res=await writeRecord("phone","update",patch,p._rid);
    if(!res)return false;
    try{localStorage.removeItem(_CK+"dimensions");}catch(_){}
    await loadDimensions(true);
    return true;
  });
  _bindPhoneQuickRenew();
}
function addPhone(){
  openDrawer("新增門號","04 門號 · 號碼重複會提示",
   `<div class="sec">門號資料</div>
    <div class="form">
      <label>電話號碼<span class="req">*</span></label><input id="f_num" placeholder="10 碼">
      <label>姓名</label><input id="f_name">
      <label>門號者</label><input id="f_owner">
      <label>電信公司</label><select id="f_tel">
        <option>中華電信</option><option>台灣大哥大</option><option>遠傳電信</option><option>7-11預付卡</option></select>
      <label>狀態<span class="req">*</span></label><select id="f_stat"><option>使用中</option><option>停話</option></select>
      <label>門號類型</label><select id="f_type">
        <option>預付卡</option><option>月租(帝)</option><option>月租(謝)</option><option>戶主</option></select>
      <label>使用型態</label><select id="f_mode"><option>一戶一門</option><option>一戶多門</option></select>
      <label>月租／儲值金額</label><input id="f_fee">
      <label>儲值／月租起始日</label><input id="f_start_date" type="date">
      <label>下次儲值／續約日</label>
      <div style="display:flex;gap:6px;align-items:center">
        <input id="f_next_date" type="date" style="flex:1">
        <button type="button" class="btn sm" id="btnPhoneRenew1M" title="保留起始日不動，依今日起算 +1 個自然月並填入下次儲值日">今日已儲值 +1個月</button>
      </div>
      <label>所屬公司</label><select id="f_comp_rid">${_companyOptionsHtml("")}</select>
    </div>`,async ()=>{
    const nn=document.getElementById("f_num").value.trim();
    if(!nn){toast("電話號碼必填",true);return false;}
    if(PHONE.some(x=>x.num===nn)){toast("號碼已存在："+nn+"（現有重複需人工確認）",true);return false;}
    const patch={
      num:nn,name:document.getElementById("f_name").value.trim(),
      owner:document.getElementById("f_owner").value.trim(),
      tel:document.getElementById("f_tel").value,
      stat:document.getElementById("f_stat").value,
      type:document.getElementById("f_type").value,
      mode:document.getElementById("f_mode").value,
      fee:document.getElementById("f_fee").value.trim(),
      start_date:_fmtSlashDate(document.getElementById("f_start_date").value),
      next_date:_fmtSlashDate(document.getElementById("f_next_date").value),
      comp_rid:document.getElementById("f_comp_rid").value
    };
    const res=await writeRecord("phone","create",patch);
    if(!res)return false;
    try{localStorage.removeItem(_CK+"dimensions");}catch(_){}
    state.ph.page=0;
    await loadDimensions(true);
    return true;
  });
  _bindPhoneQuickRenew();
}

/* ---------- 賣場（唯讀） ---------- */
function rowsShop(){
  const q=document.getElementById("shQ").value.trim().toLowerCase();
  const d=document.getElementById("shDim").value;
  return SHOP.filter(s=>{
    if(q&&![s.acct,s.no,s.name,s.comp,s.op,s.sales].some(x=>String(x||"").toLowerCase().includes(q)))return false;
    if(d==="all"&&!s.full)return false;
    if(d==="miss"&&s.full)return false;
    return true;
  });
}
function renderShop(){
  updateDimKpis();
  makeTable("sh",rowsShop(),s=>{
    const cell=x=>x?esc(x):'<span class="tag r">缺</span>';
    const st=s.stat?esc(s.stat):'<span class="tag n">未填</span>';
    const ob=Number(s.open_bal||0);
    const obHtml=(!s.open_ym&&Math.abs(ob)<0.005)
      ?'<span class="na-s">—</span>'
      :`<span style="font-weight:600;color:${ob>0.005?'var(--brand-deep)':(ob<-0.005?'var(--red-ink)':'var(--ink2)')}">${fmt0(ob)}</span>`;
    return `<tr data-rid="${esc(s._rid||"")}" title="點擊設定此賣場的期初餘額"><td class="mono">${esc(s.acct)}</td><td class="mono">${v(s.no)}</td>
      <td>${v(s.name)}</td><td>${st}</td>
      <td>${cell(s.comp)}</td><td>${cell(s.op)}</td><td>${cell(s.sales)}</td>
      <td>${cell(s.bank)}</td><td>${cell(s.phone)}</td>
      <td class="mono">${s.open_ym?esc(s.open_ym):'<span class="na-s">—</span>'}</td>
      <td class="num">${obHtml}</td>
      <td>${s.full?'<span class="tag g">齊全</span>':`<span class="tag w">${esc(s.dim)}</span>`}</td></tr>`;},
    "emShop","tbShop");
  const tb=document.getElementById("tbShop");
  if(tb){
    tb.querySelectorAll("tr[data-rid]").forEach(tr=>{
      tr.onclick=()=>{
        const s=SHOP.find(x=>x._rid===tr.dataset.rid);
        if(s)openShopOpeningDrawer(s);
      };
    });
  }
  // KPI 由實際資料現算，避免寫死數字與清單不一致
  const n=SHOP.length, full=SHOP.filter(s=>s.full).length;
  const set=(id,v)=>{const e=document.getElementById(id); if(e)e.textContent=v;};
  set("shK1",n); set("shK1D",n?"05 賣場":"尚未載入");
  set("shK2",full); set("shK2D",n?(full/n*100).toFixed(1)+"%":"—");
  const c=SHOP.filter(s=>s.comp).length, ph=SHOP.filter(s=>s.phone).length;
  set("shK3",c); set("shK3D",n?`缺 ${n-c} 家`:"—");
  set("shK4",ph); set("shK4D",n?`缺 ${n-ph} 家`:"—");
}

function openShopOpeningDrawer(s){
  const isEdit=!!(s&&s._rid);
  const rec0=s||{acct:"",no:"",name:"",stat:"正常",acct_type:"",comp_rid:"",op_rid:"",sales_rid:"",bank_rid:"",phone_rid:"",open_ym:"",open_bal:0};
  const curYear=String(new Date().getFullYear());
  const hintYm=rec0.open_ym||(curYear+"01");
  const statOpts=["正常","休假","⚠️異常  待排除","合作終止","永久凍結","🚫待刪除賣場"];
  if(rec0.stat&&!statOpts.includes(rec0.stat))statOpts.unshift(rec0.stat);
  const ops=PERSON.filter(p=>p.role==="營運商").sort((a,b)=>String(a.name||"").localeCompare(String(b.name||"")));
  const sales=PERSON.filter(p=>p.role==="業務").sort((a,b)=>String(a.name||"").localeCompare(String(b.name||"")));
  const banks=BANK.slice().sort((a,b)=>String(a.id||"").localeCompare(String(b.id||"")));
  const phones=PHONE.slice().sort((a,b)=>String(a.num||"").localeCompare(String(b.num||"")));
  openDrawer(
    isEdit?("編輯賣場 · "+rec0.acct):"新增賣場",
    "05 賣場 · 儲存後同步寫入 PostgreSQL 並即時更新五維關聯、進帳類型與批次提領",
    `<div class="sec">賣場基本資料</div>
     <div class="form">
       <label>賣場帳號<span class="req">*</span></label>
       <input id="sf_acct" value="${esc(rec0.acct)}" placeholder="例：shop_abc123">
       <label>蝦皮賣場編號</label>
       <input id="sf_no" value="${esc(rec0.no||"")}" placeholder="例：NO.173">
       <label>賣場名稱</label>
       <input id="sf_name" value="${esc(rec0.name||"")}" placeholder="賣場顯示名稱">
       <label>賣場狀態</label>
       <select id="sf_stat">
         <option value="">（未選）</option>
         ${statOpts.map(o=>`<option value="${esc(o)}" ${rec0.stat===o?"selected":""}>${esc(o)}</option>`).join("")}
       </select>
       <label>進帳彙總類型</label>
       <select id="sf_acct_type">
         <option value="">（未設定）</option>
         <option value="個人" ${rec0.acct_type==="個人"?"selected":""}>個人（採營業額總計）</option>
         <option value="公司" ${rec0.acct_type==="公司"?"selected":""}>公司（採全部入帳金額）</option>
       </select>
     </div>
     <div class="sec">五維關聯綁定（自動同步公司／人員／銀行／門號頁）</div>
     <div class="form">
       <label>關聯：公司</label>
       <select id="sf_comp_rid">${_companyOptionsHtml(rec0.comp_rid||"")}</select>
       <label>關聯：營運商</label>
       <select id="sf_op_rid">
         <option value="">（未綁定營運商）</option>
         ${ops.map(p=>`<option value="${esc(p._rid)}" ${p._rid===rec0.op_rid?"selected":""}>${esc((p.id?p.id+" ":"")+p.name)}</option>`).join("")}
       </select>
       <label>關聯：業務</label>
       <select id="sf_sales_rid">
         <option value="">（未綁定業務）</option>
         ${sales.map(p=>`<option value="${esc(p._rid)}" ${p._rid===rec0.sales_rid?"selected":""}>${esc((p.id?p.id+" ":"")+p.name)}</option>`).join("")}
       </select>
       <label>關聯：銀行帳戶</label>
       <select id="sf_bank_rid">
         <option value="">（未綁定銀行帳戶）</option>
         ${banks.map(b=>`<option value="${esc(b._rid)}" ${b._rid===rec0.bank_rid?"selected":""}>${esc((b.id?b.id+" ":"")+(b.bank||"")+" · "+(b.holder||"")+(b.acct?" ("+b.acct+")":""))}</option>`).join("")}
       </select>
       <label>關聯：門號</label>
       <select id="sf_phone_rid">
         <option value="">（未綁定門號）</option>
         ${phones.map(p=>`<option value="${esc(p._rid)}" ${p._rid===rec0.phone_rid?"selected":""}>${esc(p.num+(p.name?" · "+p.name:"")+(p.stat==="停話"?" [停話]":""))}</option>`).join("")}
       </select>
     </div>
     <div class="sec">錢包期初結轉設定</div>
     <div class="form">
       <label>期初基準年月</label>
       <input id="sf_open_ym" value="${esc(rec0.open_ym||"")}" placeholder="YYYYMM，例：${esc(hintYm)}（留空表示自最早月份起算）" maxlength="6">
       <label>期初餘額</label>
       <input id="sf_open_bal" type="number" step="0.01" value="${esc(String(rec0.open_bal??0))}" placeholder="正數＝上期結轉可提領；負數＝上期超領">
     </div>
     <div class="wd-ref-box" style="margin-top:12px">
       <b>計算說明</b>：從「期初基準年月」起，系統自動依月滾動結轉：<br>
       <code>本月可提上限 ＝ 本月期初 ＋ 本月錢包入款 − 本月已提領</code><br>
       <code>下月期初 ＝ 本月期初 ＋ 本月錢包入款 − 本月已提領</code><br>
       PostgreSQL 單一連續帳庫會自動跨年按月滾動結轉，無需每年手動開帳。
     </div>`,
    async ()=>{
      const acct=document.getElementById("sf_acct").value.trim();
      if(!acct){toast("賣場帳號必填",true);return false;}
      if(SHOP.some(x=>x.acct===acct&&x._rid!==rec0._rid)){toast("賣場帳號已存在："+acct,true);return false;}
      const ym=document.getElementById("sf_open_ym").value.trim();
      const balRaw=document.getElementById("sf_open_bal").value.trim();
      if(ym&&!/^\d{6}$/.test(ym)){toast("期初基準年月須為 6 碼數字（例：202701）或留空",true);return false;}
      if(balRaw!==""&&isNaN(Number(balRaw))){toast("期初餘額須為數字",true);return false;}
      const rec={
        acct,
        no:document.getElementById("sf_no").value.trim(),
        name:document.getElementById("sf_name").value.trim(),
        stat:document.getElementById("sf_stat").value,
        acct_type:document.getElementById("sf_acct_type").value,
        comp_rid:document.getElementById("sf_comp_rid").value,
        op_rid:document.getElementById("sf_op_rid").value,
        sales_rid:document.getElementById("sf_sales_rid").value,
        bank_rid:document.getElementById("sf_bank_rid").value,
        phone_rid:document.getElementById("sf_phone_rid").value,
        open_ym:ym,
        open_bal:balRaw===""?0:Number(balRaw)
      };
      const res=await writeRecord("shop",isEdit?"update":"create",rec,isEdit?rec0._rid:null);
      if(!res)return false;
      BATCH=null; OV_BATCH=null;
      try{localStorage.removeItem(_CK+"dimensions");localStorage.removeItem(_CK+"income-list");}catch(_){}
      await loadDimensions(true);
      if(document.querySelector(".view.on")?.id==="v-batch")loadBatchWithdraw(true);
      return true;
    }
  );
}
const _btnAddShop=document.getElementById("btnAddShop");
if(_btnAddShop)_btnAddShop.onclick=()=>openShopOpeningDrawer(null);
document.querySelectorAll("[data-add]").forEach(b=>b.onclick=()=>{
  const k=b.dataset.add;
  ({company:addCompany,person:addPerson,bank:addBank,phone:addPhone})[k]();
});
const resetMap={co:["coQ","coType","coStat","coLink"],
  pe:["peQ","peRole","peStat","pePhone"],bk:["bkQ","bkName","bkType","bkLink"],
  ph:["phQ","phStat","phTel","phType","phLink","phDue"],sh:["shQ","shDim"]};
document.querySelectorAll("[data-reset]").forEach(b=>b.onclick=()=>{
  const k=b.dataset.reset;
  resetMap[k].forEach(id=>document.getElementById(id).value="");
  state[k].page=0;renderers[k]();
});
const renderers={co:renderCompany,pe:renderPerson,bk:renderBank,ph:renderPhone,sh:renderShop};
["coQ","coType","coStat","coLink"].forEach(id=>document.getElementById(id).oninput=()=>{state.co.page=0;renderCompany();});
["peQ","peRole","peStat","pePhone"].forEach(id=>document.getElementById(id).oninput=()=>{state.pe.page=0;renderPerson();});
["bkQ","bkName","bkType","bkLink"].forEach(id=>document.getElementById(id).oninput=()=>{state.bk.page=0;renderBank();});
["phQ","phStat","phTel","phType","phLink","phDue"].forEach(id=>document.getElementById(id).oninput=()=>{state.ph.page=0;renderPhone();});
["shQ","shDim"].forEach(id=>document.getElementById(id).oninput=()=>{state.sh.page=0;renderShop();});
bindPager("co",renderCompany);bindPager("pe",renderPerson);bindPager("bk",renderBank);
bindPager("ph",renderPhone);bindPager("sh",renderShop);

/* 銀行與電信下拉選單（選項取自實際資料） */
function refreshDimFilters(){
  _fillSel("bkName","全部銀行",[...new Set(BANK.map(b=>b.bank).filter(Boolean))].sort());
  _fillSel("phTel","全部電信",[...new Set(PHONE.map(p=>p.tel).filter(Boolean))].sort());
}
refreshDimFilters();
/* 從 PostgreSQL 載入維度主檔 */
async function loadDimensions(force){
  const bar=document.getElementById("syncBar");
  const apply=(d)=>{
    COMPANY.length=0; d.company.forEach(x=>COMPANY.push(x));
    PERSON.length=0;  d.person.forEach(x=>PERSON.push(x));
    BANK.length=0;    d.bank.forEach(x=>BANK.push(x));
    PHONE.length=0;   d.phone.forEach(x=>PHONE.push(x));
    SHOP.length=0;    (d.shop||[]).forEach(x=>SHOP.push(x));
    // 填完陣列必須重渲染：這四個表格只在「編輯/新增」後才會自己呼叫 render，
    // 初次載入若不出手，COMPANY 有資料但畫面停在靜態初值（表格空白、pager 顯示 1–20）。
    refreshDimFilters();
    renderCompany(); renderPerson(); renderBank(); renderPhone();
    renderShop();                   // 賣場清單同樣來自 Base
    _ovRefresh();
  };
  // 先渲染本機快取（維度表冷取約 8 秒，是全站最慢的一塊）
  if(!force){
    const c=cacheLoad("dimensions");
    if(c) apply(c);
  }
  try{
    const r=await fetch(API_BASE+"/api/dimensions"+(force?"?force=1":""),{cache:"no-store"});
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||"API 回傳失敗");
    apply(d);
    cacheSave("dimensions",d);
    return true;
  }catch(e){
    console.error("dimensions failed",e);
    return false;
  }
}

/* 重新同步：載入對帳單＋維度，並更新狀態列 */
/* 狀態列文字固定為兩態（＋失敗提示）：
     同步中 = 正在同步 PostgreSQL...
     成功   = 已連上 PostgreSQL
   最後同步時間獨立顯示在按鈕左側，成功時才更新（失敗保留上次成功時間）。 */
async function syncAll(force){
  const txt=document.getElementById("syncTxt");
  const tm=document.getElementById("syncTime");
  const bar=document.getElementById("syncBar");
  const btn=document.getElementById("btnSync");
  if(txt) txt.textContent="正在同步 PostgreSQL...";
  if(bar) bar.classList.add("busy");
  if(btn) btn.disabled=true;
  try{
    // force=false（開頁）：先用本機快取立即出畫面，再由網路覆蓋
    // force=true（按鈕）：不使用快取，直接向 PostgreSQL 取最新，同時重整當前頁面資料
    const tasks=[loadSettlements(force===true), loadDimensions(force===true)];
    if(force===true){
      const cur=document.querySelector(".view.on")?.id||"";
      if(cur==="v-overview"){
        tasks.push(loadOverviewBatch(true), loadTax(true), loadIncomeList(true), loadWalletList(true), loadWithdrawList(true));
      }else if(cur==="v-tax"||cur==="v-taxquery")tasks.push(loadTax(true));
      else if(cur==="v-taxstat")tasks.push(loadTaxStat(true));
      else if(cur==="v-inc")tasks.push(loadIncomeList(true));
      else if(cur==="v-wlt")tasks.push(loadWalletList(true));
      else if(cur==="v-batch")tasks.push(loadBatchWithdraw(true));
      else if(cur==="v-withdraw")tasks.push(loadWithdrawList(true));
      else if(cur==="v-expense")tasks.push(loadExpenses(true));
      else if(cur==="v-expense-sub")tasks.push(loadExpenseSubitems(true));
    }
    const [st,dim]=await Promise.all(tasks);
    const ok=st&&dim;
    if(txt) txt.textContent=ok?"已連上 PostgreSQL":"連不上 PostgreSQL";
    if(tm && ok) tm.textContent="最後同步 "+new Date().toLocaleTimeString("zh-TW",{hour12:false});
    if(bar) bar.classList.toggle("err",!ok);
    return ok;
  }catch(e){
    if(txt) txt.textContent="連不上 PostgreSQL";
    if(bar) bar.classList.add("err");
    return false;
  }finally{
    if(bar) bar.classList.remove("busy");
    if(btn) btn.disabled=false;
  }
}
document.getElementById("btnSync").onclick=()=>syncAll(true);
