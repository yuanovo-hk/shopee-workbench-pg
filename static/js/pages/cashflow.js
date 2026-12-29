/* ================================================================
   收支管理（收支帳本：流水帳＋月度彙總＋憑證圖片上傳預覽 ＋ 科目管理）
   ================================================================ */
const CF = {
  view: "list",        // "list" | "summary"
  txnType: "",         // "" | "支出" | "收入"
  metaTab: "subjects", // "subjects" | "projects"
  items: [],
  projects: [],
  allProjects: [],
  subjects: [],
  allSubjects: [],
  yms: [],
  vendors: [],
  payers: [],
  channels: ["零用金", "信用卡", "存/匯", "現金", "支付寶", "其他"],
  vouchers: ["無", "收據", "發票"],
  loaded: false,
  metaLoaded: false,
  listPage: 0,
  listSize: 20,
};

let _cfReqSeq = 0;
let _cfMetaReqSeq = 0;
let _cfLbList = [];
let _cfLbPos = 0;
let _cfDrawerPasteHandler = null;

function cfFmt(n, zeroDash = true) {
  const v = Number(n || 0);
  if (zeroDash && Math.abs(v) < 0.005) return "—";
  const isInt = Math.abs(v - Math.round(v)) < 0.0005;
  return v.toLocaleString("en-US", {
    minimumFractionDigits: isInt ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

function cfFmtSigned(n) {
  const v = Number(n || 0);
  if (Math.abs(v) < 0.005) return `<span style="color:var(--ink3)">0</span>`;
  const txt = `${v > 0 ? "+" : ""}${cfFmt(v, false)}`;
  const cls = v > 0 ? "var(--green-ink)" : "var(--red-ink)";
  return `<b style="color:${cls}">${txt}</b>`;
}

function cfTypeTag(t) {
  if (t === "收入") return `<span class="tag g">收入</span>`;
  return `<span class="tag r">支出</span>`;
}

function cfVoucherTag(v) {
  if (v === "發票") return `<span class="tag b">發票</span>`;
  if (v === "收據") return `<span class="tag w">收據</span>`;
  return `<span class="tag n">無</span>`;
}

function cfToday() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function cfYmOfDate(dt) {
  return String(dt || "").replace(/[^0-9]/g, "").slice(0, 6);
}

/* ==================== 憑證大圖燈箱 ==================== */
function openCfLightbox(atts, startIdx = 0) {
  const list = Array.isArray(atts) ? atts.filter(a => a && a.url) : [];
  if (!list.length) return;
  _cfLbList = list;
  _cfLbPos = Math.max(0, Math.min(startIdx, list.length - 1));
  renderCfLightbox();
  document.getElementById("cfLightbox")?.classList.add("on");
}

function closeCfLightbox() {
  const lb = document.getElementById("cfLightbox");
  if (lb) lb.classList.remove("on");
  const body = document.getElementById("cfLbBody");
  if (body) body.innerHTML = "";
}

function renderCfLightbox() {
  const cur = _cfLbList[_cfLbPos];
  if (!cur) return;
  const titleEl = document.getElementById("cfLbTitle");
  const bodyEl = document.getElementById("cfLbBody");
  const idxEl = document.getElementById("cfLbIdx");
  const prevBtn = document.getElementById("cfLbPrev");
  const nextBtn = document.getElementById("cfLbNext");
  const newTab = document.getElementById("cfLbNewTab");
  const dlBtn = document.getElementById("cfLbDownload");
  if (titleEl) titleEl.textContent = cur.name || "憑證預覽";
  if (idxEl) idxEl.textContent = `${_cfLbPos + 1} / ${_cfLbList.length}`;
  if (prevBtn) prevBtn.disabled = _cfLbPos <= 0;
  if (nextBtn) nextBtn.disabled = _cfLbPos >= _cfLbList.length - 1;
  if (newTab) newTab.href = cur.url;
  if (dlBtn) {
    dlBtn.href = cur.dl_url || cur.url;
    dlBtn.setAttribute("download", cur.name || "voucher");
  }
  if (bodyEl) {
    const isPdf = !cur.is_image && String(cur.name || "").toLowerCase().endsWith(".pdf");
    if (isPdf) {
      bodyEl.innerHTML = `<iframe src="${esc(cur.url)}" title="${esc(cur.name || "PDF")}"></iframe>`;
    } else {
      bodyEl.innerHTML = `<img src="${esc(cur.url)}" alt="${esc(cur.name || "憑證圖片")}">`;
    }
  }
}

document.getElementById("cfLbClose")?.addEventListener("click", closeCfLightbox);
document.getElementById("cfLightbox")?.addEventListener("click", e => {
  if (e.target && e.target.id === "cfLightbox") closeCfLightbox();
});
document.getElementById("cfLbPrev")?.addEventListener("click", () => {
  if (_cfLbPos > 0) { _cfLbPos--; renderCfLightbox(); }
});
document.getElementById("cfLbNext")?.addEventListener("click", () => {
  if (_cfLbPos < _cfLbList.length - 1) { _cfLbPos++; renderCfLightbox(); }
});
document.addEventListener("keydown", e => {
  const lb = document.getElementById("cfLightbox");
  if (!lb || !lb.classList.contains("on")) return;
  if (e.key === "Escape") { e.stopImmediatePropagation(); closeCfLightbox(); }
  else if (e.key === "ArrowLeft" && _cfLbPos > 0) { _cfLbPos--; renderCfLightbox(); }
  else if (e.key === "ArrowRight" && _cfLbPos < _cfLbList.length - 1) { _cfLbPos++; renderCfLightbox(); }
}, true);

/* ==================== 收支帳本資料載入與篩選 ==================== */
function _fillCfSelect(id, allLabel, list, mapFn) {
  const el = document.getElementById(id);
  if (!el) return;
  const cur = el.value;
  const opts = list.map(x => {
    const { v, t } = mapFn ? mapFn(x) : { v: x, t: x };
    return `<option value="${esc(v)}">${esc(t)}</option>`;
  }).join("");
  el.innerHTML = `<option value="">${esc(allLabel)}</option>${opts}`;
  if (cur && [...el.options].some(o => o.value === cur)) el.value = cur;
}

function fillCfFilters() {
  const ymFmt = ym => (ym && ym.length === 6 ? `${ym.slice(0, 4)}-${ym.slice(4)}` : ym);
  _fillCfSelect("cfYm", "全部年月", CF.yms, y => ({ v: y, t: ymFmt(y) }));
  _fillCfSelect("cfSumYm", "全部年月", CF.yms, y => ({ v: y, t: ymFmt(y) }));

  // 項目與科目下拉：包含啟用與歷史有帳目的項目
  const projMap = new Map();
  CF.allProjects.forEach(p => projMap.set(p.code, p.label || `${p.code}${p.name}`));
  CF.items.forEach(it => { if (it.project_code && !projMap.has(it.project_code)) projMap.set(it.project_code, it.project_label || it.project_code); });
  const projList = [...projMap.entries()].map(([v, t]) => ({ v, t }));
  _fillCfSelect("cfProj", "全部項目", projList, x => x);

  const subjMap = new Map();
  CF.allSubjects.forEach(s => subjMap.set(s.code, s.label || `${s.code}${s.name}`));
  CF.items.forEach(it => { if (it.subject_code && !subjMap.has(it.subject_code)) subjMap.set(it.subject_code, it.subject_label || it.subject_code); });
  const subjList = [...subjMap.entries()].map(([v, t]) => ({ v, t }));
  _fillCfSelect("cfSubj", "全部科目", subjList, x => x);

  _fillCfSelect("cfChan", "全部金流", CF.channels, c => ({ v: c, t: c }));
  _fillCfSelect("cfVouch", "全部憑證", CF.vouchers, v => ({ v: v, t: v }));
}

function cfListBase() {
  const ym = document.getElementById("cfYm")?.value || "";
  const proj = document.getElementById("cfProj")?.value || "";
  const subj = document.getElementById("cfSubj")?.value || "";
  const chan = document.getElementById("cfChan")?.value || "";
  const vouch = document.getElementById("cfVouch")?.value || "";
  const hasAtt = document.getElementById("cfHasAtt")?.value || "";
  const q = (document.getElementById("cfQ")?.value || "").trim().toLowerCase();
  return CF.items.filter(it => {
    if (ym && it.ym !== ym) return false;
    if (proj && it.project_code !== proj) return false;
    if (subj && it.subject_code !== subj) return false;
    if (chan && it.channel !== chan) return false;
    if (vouch && it.voucher !== vouch) return false;
    const attN = (it.attachments || []).length;
    if (hasAtt === "yes" && attN === 0) return false;
    if (hasAtt === "no" && attN > 0) return false;
    if (q) {
      const hay = `${it.ym} ${it.date} ${it.project_code} ${it.project_name} ${it.subject_code} ${it.subject_name} ${it.summary} ${it.vendor} ${it.payer} ${it.note} ${it.channel}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function cfListFiltered() {
  const base = cfListBase();
  return CF.txnType ? base.filter(it => it.txn_type === CF.txnType) : base;
}

function cfSumSourceItems() {
  const ym = document.getElementById("cfSumYm")?.value || "";
  return ym ? CF.items.filter(it => it.ym === ym) : CF.items;
}

function renderCfKpis() {
  const el = document.getElementById("cfKpis");
  if (!el) return;
  const rows = CF.view === "summary" ? cfSumSourceItems() : cfListFiltered();
  let inc = 0, exp = 0, incN = 0, expN = 0, attEntryN = 0;
  const projs = new Set(), subjs = new Set();
  rows.forEach(r => {
    const a = Number(r.amount || 0);
    if (r.txn_type === "收入") { inc += a; incN++; }
    else { exp += a; expN++; }
    if (r.project_code) projs.add(r.project_code);
    if (r.subject_code) subjs.add(r.subject_code);
    if ((r.attachments || []).length > 0) attEntryN++;
  });
  const net = inc - exp;
  const totN = incN + expN;
  el.innerHTML =
    kpiCard({
      ttl: "總收入 (TWD)", c: "#0E8A5F", s: "#E7F7EF", ic: KIC.coin, vc: "var(--green-ink)",
      val: totN ? cfFmt(inc, false) : "—", pc: "g", pill: `${incN} 筆收入`,
      side: incN ? "目前篩選範圍收入合計" : "目前範圍無收入紀錄",
    })
    + kpiCard({
      ttl: "總支出 (TWD)", c: "#DC3B2E", s: "#FDECEA", ic: KIC.wd, vc: "var(--red-ink)",
      val: totN ? cfFmt(exp, false) : "—", pc: "r", pill: `${expN} 筆支出`,
      side: expN ? "目前篩選範圍支出合計" : "目前範圍無支出紀錄",
    })
    + kpiCard({
      ttl: "淨結餘 (TWD)", c: "#6C5CE7", s: "#F1EEFF", ic: KIC.chk,
      vc: net > 0 ? "var(--green-ink)" : (net < 0 ? "var(--red-ink)" : "var(--ink)"),
      val: totN ? `${net > 0 ? "+" : ""}${cfFmt(net, false)}` : "—",
      pc: net >= 0 ? "g" : "r", pill: net >= 0 ? "淨流入" : "淨流出",
      side: "收入合計 − 支出合計",
    })
    + kpiCard({
      ttl: "帳目與憑證", c: "#0891B2", s: "#E6F6FA", ic: KIC.doc, vc: "var(--ink)",
      val: `${totN} 筆`, pc: "b", pill: `${attEntryN} 筆附憑證`,
      side: totN ? `涵蓋 ${projs.size} 個項目、${subjs.size} 個科目` : "尚無收支資料",
    });
}

function renderCfList() {
  const base = cfListBase();
  let expCnt = 0, incCnt = 0;
  base.forEach(it => { if (it.txn_type === "收入") incCnt++; else expCnt++; });
  const elAll = document.getElementById("cfTypeAll");
  const elExp = document.getElementById("cfTypeExp");
  const elInc = document.getElementById("cfTypeInc");
  if (elAll) elAll.textContent = String(base.length);
  if (elExp) elExp.textContent = String(expCnt);
  if (elInc) elInc.textContent = String(incCnt);

  document.querySelectorAll("#cfTypeTabs [data-cf-type]").forEach(b => {
    b.classList.toggle("on", (b.dataset.cfType || "") === CF.txnType);
  });

  const rows = cfListFiltered();
  const found = document.getElementById("cfListFound");
  if (found) found.textContent = `符合 ${rows.length} 筆（共 ${CF.items.length} 筆）`;

  const sz = CF.listSize || 20;
  const maxPage = Math.max(0, Math.ceil(rows.length / sz) - 1);
  if (CF.listPage > maxPage) CF.listPage = maxPage;
  const start = CF.listPage * sz;
  const slice = rows.slice(start, start + sz);

  const tb = document.getElementById("tbCfList");
  const em = document.getElementById("emCfList");
  if (tb) {
    if (!slice.length) {
      tb.innerHTML = "";
      if (em) em.style.display = "block";
    } else {
      if (em) em.style.display = "none";
      tb.innerHTML = slice.map(it => {
        const atts = it.attachments || [];
        const attHtml = atts.length
          ? ` <button type="button" class="cf-att-pill" data-cf-preview="${esc(it.record_id)}" title="預覽憑證附件">🖼 ${atts.length}</button>`
          : "";
        const fxHint = it.orig_cur && it.orig_amt
          ? `<div style="font-size:11px;color:var(--ink3)">${esc(it.orig_cur)} ${cfFmt(it.orig_amt, false)}${it.fx_rate ? ` × ${it.fx_rate}` : ""}</div>`
          : "";
        const ymDisp = it.ym && it.ym.length === 6 ? `${it.ym.slice(0, 4)}-${it.ym.slice(4)}` : it.ym;
        const amtColor = it.txn_type === "收入" ? "var(--green-ink)" : "var(--red-ink)";
        const amtSign = it.txn_type === "收入" ? "+" : "-";
        return `<tr data-cf-row="${esc(it.record_id)}" style="cursor:pointer">
          <td class="mono">${esc(ymDisp)}</td>
          <td class="mono" style="white-space:nowrap">${esc(it.date)}</td>
          <td><span class="tag p" title="${esc(it.project_label || it.project_code)}">${esc(it.project_code)}</span></td>
          <td style="white-space:nowrap"><b>${esc(it.subject_code)}</b> <span style="color:var(--ink2)">${esc(it.subject_name)}</span></td>
          <td style="max-width:260px;white-space:normal">${esc(it.summary || "—")}</td>
          <td style="white-space:nowrap">${cfVoucherTag(it.voucher)}${attHtml}</td>
          <td>${cfTypeTag(it.txn_type)}</td>
          <td class="num mono" style="color:${amtColor};font-weight:700">${amtSign}${cfFmt(it.amount, false)}${fxHint}</td>
          <td style="white-space:nowrap">${esc(it.channel || "—")}</td>
          <td>${esc(it.vendor || "—")}</td>
          <td>${esc(it.payer || "—")}</td>
          <td style="max-width:180px;white-space:normal;color:var(--ink2);font-size:12.5px">${esc(it.note || "—")}</td>
          <td style="white-space:nowrap">
            <button type="button" class="btn sm" data-cf-edit="${esc(it.record_id)}">編輯</button>
            <button type="button" class="btn sm dng" data-cf-del="${esc(it.record_id)}">刪除</button>
          </td>
        </tr>`;
      }).join("");
    }
  }

  const pageEl = document.getElementById("cfListPage");
  const rangeEl = document.getElementById("cfListRange");
  const prevBtn = document.getElementById("cfListPrev");
  const nextBtn = document.getElementById("cfListNext");
  if (pageEl) pageEl.textContent = `第 ${rows.length ? CF.listPage + 1 : 0} / ${Math.max(1, Math.ceil(rows.length / sz))} 頁`;
  if (rangeEl) rangeEl.textContent = rows.length ? `顯示第 ${start + 1}–${Math.min(rows.length, start + sz)} 筆` : "";
  if (prevBtn) prevBtn.disabled = CF.listPage <= 0;
  if (nextBtn) nextBtn.disabled = CF.listPage >= maxPage;
}

function renderCfSummary() {
  const ym = document.getElementById("cfSumYm")?.value || "";
  const q = (document.getElementById("cfSumQ")?.value || "").trim().toLowerCase();
  const onlyNonZero = !!document.getElementById("cfSumNonZero")?.checked;
  const items = cfSumSourceItems();

  const found = document.getElementById("cfSumFound");
  if (found) found.textContent = `${ym ? `${ym.slice(0, 4)}-${ym.slice(4)}` : "全部月份"} · 共 ${items.length} 筆流水`;

  // 1. 付款方式總額
  const chMap = new Map();
  CF.channels.forEach(c => chMap.set(c, { channel: c, inc: 0, exp: 0, n: 0 }));
  let chTotExp = 0, chTotInc = 0, chTotN = 0;
  items.forEach(it => {
    const ch = it.channel || "其他";
    if (!chMap.has(ch)) chMap.set(ch, { channel: ch, inc: 0, exp: 0, n: 0 });
    const o = chMap.get(ch);
    const a = Number(it.amount || 0);
    o.n++; chTotN++;
    if (it.txn_type === "收入") { o.inc += a; chTotInc += a; }
    else { o.exp += a; chTotExp += a; }
  });
  const chGrid = document.getElementById("cfChannelGrid");
  if (chGrid) {
    const cards = [...chMap.values()].map(o => `
      <div class="cf-ch-card" data-cf-drill-chan="${esc(o.channel)}" title="點擊查看「${esc(o.channel)}」流水明細">
        <div class="cf-ch-name"><span>${esc(o.channel)}</span><span class="tag n">${o.n} 筆</span></div>
        <div class="cf-ch-exp">${cfFmt(o.exp, false)}</div>
        <div class="cf-ch-meta"><span>支出</span><span>收入 ${cfFmt(o.inc, false)}</span></div>
      </div>`).join("");
    const totCard = `
      <div class="cf-ch-card tot">
        <div class="cf-ch-name"><span>付款方式合計</span><span class="tag p">${chTotN} 筆</span></div>
        <div class="cf-ch-exp" style="color:var(--brand-deep)">${cfFmt(chTotExp, false)}</div>
        <div class="cf-ch-meta"><span>總支出</span><span>總收入 ${cfFmt(chTotInc, false)}</span></div>
      </div>`;
    chGrid.innerHTML = cards + totCard;
  }

  // 2. 營業項目結餘表
  const projAgg = new Map();
  CF.projects.forEach(p => {
    projAgg.set(p.code, { code: p.code, name: p.name, label: p.label, inc: 0, exp: 0, n: 0, sort: p.sort_order });
  });
  items.forEach(it => {
    const c = it.project_code || "未分類";
    if (!projAgg.has(c)) {
      projAgg.set(c, { code: c, name: it.project_name || "", label: it.project_label || c, inc: 0, exp: 0, n: 0, sort: 999999 });
    }
    const o = projAgg.get(c);
    const a = Number(it.amount || 0);
    o.n++;
    if (it.txn_type === "收入") o.inc += a;
    else o.exp += a;
  });
  const projRows = [...projAgg.values()]
    .filter(o => (!onlyNonZero || o.n > 0) && (!q || `${o.code} ${o.name} ${o.label}`.toLowerCase().includes(q)))
    .sort((a, b) => (a.sort - b.sort) || a.code.localeCompare(b.code));

  const tbP = document.getElementById("tbCfProjSum");
  const emP = document.getElementById("emCfProjSum");
  if (tbP) {
    if (!projRows.length) {
      tbP.innerHTML = "";
      if (emP) emP.style.display = "block";
    } else {
      if (emP) emP.style.display = "none";
      let tInc = 0, tExp = 0, tN = 0;
      const bodyHtml = projRows.map(o => {
        tInc += o.inc; tExp += o.exp; tN += o.n;
        const bal = o.inc - o.exp;
        return `<tr data-cf-drill-proj="${esc(o.code)}" style="cursor:pointer">
          <td><span class="tag p">${esc(o.code)}</span></td>
          <td><b>${esc(o.name || o.code)}</b></td>
          <td class="num mono" style="color:var(--green-ink)">${cfFmt(o.inc)}</td>
          <td class="num mono" style="color:var(--red-ink)">${cfFmt(o.exp)}</td>
          <td class="num mono">${cfFmtSigned(bal)}</td>
          <td class="num">${o.n}</td>
          <td><button type="button" class="btn sm" data-cf-drill-proj="${esc(o.code)}">看明細</button></td>
        </tr>`;
      }).join("");
      const totHtml = `<tr style="background:#FAF9FF;font-weight:700">
        <td colspan="2">總計</td>
        <td class="num mono" style="color:var(--green-ink)">${cfFmt(tInc, false)}</td>
        <td class="num mono" style="color:var(--red-ink)">${cfFmt(tExp, false)}</td>
        <td class="num mono">${cfFmtSigned(tInc - tExp)}</td>
        <td class="num">${tN}</td>
        <td></td>
      </tr>`;
      tbP.innerHTML = bodyHtml + totHtml;
    }
  }

  // 3. 會計科目彙總表
  const subjAgg = new Map();
  CF.subjects.forEach(s => {
    subjAgg.set(s.code, {
      code: s.code, name: s.name, project_code: s.project_code, project_label: s.project_label,
      inc: 0, exp: 0, n: 0, sort: s.sort_order,
    });
  });
  items.forEach(it => {
    const c = it.subject_code || "未分類";
    if (!subjAgg.has(c)) {
      subjAgg.set(c, {
        code: c, name: it.subject_name || "", project_code: it.project_code || "",
        project_label: it.project_label || it.project_code || "", inc: 0, exp: 0, n: 0, sort: 999999,
      });
    }
    const o = subjAgg.get(c);
    const a = Number(it.amount || 0);
    o.n++;
    if (it.txn_type === "收入") o.inc += a;
    else o.exp += a;
  });
  const subjRows = [...subjAgg.values()]
    .filter(o => (!onlyNonZero || o.n > 0) && (!q || `${o.code} ${o.name} ${o.project_code} ${o.project_label}`.toLowerCase().includes(q)))
    .sort((a, b) => (a.sort - b.sort) || a.code.localeCompare(b.code));

  const tbS = document.getElementById("tbCfSubjSum");
  const emS = document.getElementById("emCfSubjSum");
  if (tbS) {
    if (!subjRows.length) {
      tbS.innerHTML = "";
      if (emS) emS.style.display = "block";
    } else {
      if (emS) emS.style.display = "none";
      let tInc = 0, tExp = 0, tN = 0;
      const bodyHtml = subjRows.map(o => {
        tInc += o.inc; tExp += o.exp; tN += o.n;
        const bal = o.inc - o.exp;
        return `<tr data-cf-drill-subj="${esc(o.code)}" style="cursor:pointer">
          <td class="mono"><b>${esc(o.code)}</b></td>
          <td>${esc(o.name)}</td>
          <td><span class="tag n">${esc(o.project_label || o.project_code)}</span></td>
          <td class="num mono" style="color:var(--green-ink)">${cfFmt(o.inc)}</td>
          <td class="num mono" style="color:var(--red-ink)">${cfFmt(o.exp)}</td>
          <td class="num mono">${cfFmtSigned(bal)}</td>
          <td class="num">${o.n}</td>
          <td><button type="button" class="btn sm" data-cf-drill-subj="${esc(o.code)}">看明細</button></td>
        </tr>`;
      }).join("");
      const totHtml = `<tr style="background:#FAF9FF;font-weight:700">
        <td colspan="3">合計</td>
        <td class="num mono" style="color:var(--green-ink)">${cfFmt(tInc, false)}</td>
        <td class="num mono" style="color:var(--red-ink)">${cfFmt(tExp, false)}</td>
        <td class="num mono">${cfFmtSigned(tInc - tExp)}</td>
        <td class="num">${tN}</td>
        <td></td>
      </tr>`;
      tbS.innerHTML = bodyHtml + totHtml;
    }
  }
}

function renderCashflow() {
  const isSum = CF.view === "summary";
  document.getElementById("cfTabList")?.classList.toggle("on", !isSum);
  document.getElementById("cfTabSum")?.classList.toggle("on", isSum);
  const lp = document.getElementById("cfListPane");
  const sp = document.getElementById("cfSumPane");
  if (lp) lp.style.display = isSum ? "none" : "";
  if (sp) sp.style.display = isSum ? "" : "none";
  renderCfKpis();
  if (isSum) renderCfSummary();
  else renderCfList();
}

async function loadCashflow(force = false) {
  if (CF.loaded && !force) { renderCashflow(); return; }
  const seq = ++_cfReqSeq;
  const sub = document.getElementById("cfSub");
  if (sub) sub.textContent = "載入中…";
  try {
    const res = await fetch(`${API_BASE}/api/cashflow${force ? "?force=1" : ""}`, { cache: "no-store" });
    const d = await res.json();
    if (seq !== _cfReqSeq) return;
    if (!d.ok) throw Error(d.error || "載入收支帳本失敗");
    CF.items = d.items || [];
    CF.projects = d.projects || [];
    CF.allProjects = d.all_projects || CF.projects;
    CF.subjects = d.subjects || [];
    CF.allSubjects = d.all_subjects || CF.subjects;
    CF.yms = d.yms || [];
    CF.vendors = d.vendors || [];
    CF.payers = d.payers || [];
    if (Array.isArray(d.channels) && d.channels.length) CF.channels = d.channels;
    if (Array.isArray(d.vouchers) && d.vouchers.length) CF.vouchers = d.vouchers;
    CF.loaded = true;
    const cnt = document.getElementById("cfCount");
    if (cnt) cnt.textContent = `${CF.items.length} 筆流水`;
    if (sub) sub.textContent = `共 ${CF.items.length} 筆 · 更新於 ${d.ts || ""}`;
    fillCfFilters();
    renderCashflow();
  } catch (e) {
    if (seq !== _cfReqSeq) return;
    if (sub) sub.textContent = `載入失敗：${e.message}`;
    toast(e.message, true);
  }
}

function cfDrillToList({ ym = "", proj = "", subj = "", chan = "" }) {
  CF.view = "list";
  CF.txnType = "";
  CF.listPage = 0;
  const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  setVal("cfYm", ym);
  setVal("cfProj", proj);
  setVal("cfSubj", subj);
  setVal("cfChan", chan);
  setVal("cfVouch", "");
  setVal("cfHasAtt", "");
  setVal("cfQ", "");
  renderCashflow();
}

/* ==================== 新增／編輯收支抽屜 ＋ 憑證圖片上傳 ==================== */
function _fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result || ""));
    fr.onerror = () => reject(new Error("讀取檔案失敗"));
    fr.readAsDataURL(file);
  });
}

function _detachCfPasteHandler() {
  if (_cfDrawerPasteHandler) {
    document.removeEventListener("paste", _cfDrawerPasteHandler);
    _cfDrawerPasteHandler = null;
  }
}

async function openCfEntryForm(recordId = "") {
  if (!CF.loaded) await loadCashflow(false);
  const existing = recordId ? CF.items.find(x => x.record_id === recordId) : null;
  if (recordId && !existing) { toast("找不到該筆收支紀錄", true); return; }

  const isEdit = !!existing;
  const initDate = existing ? existing.date : cfToday();
  const initYm = existing ? existing.ym : (document.getElementById("cfYm")?.value || cfYmOfDate(initDate));
  const initType = existing ? existing.txn_type : "支出";
  const initSubj = existing ? existing.subject_code : "";
  const initProj = existing ? (existing.project_label || existing.project_code) : "—";
  const initVoucher = existing ? existing.voucher : "無";
  const initChan = existing ? existing.channel : "零用金";
  const hasFx = !!(existing && existing.orig_cur);

  // 構建科目選項（依營業項目分組；若編輯的是已停用歷史科目也保留在選單內）
  const grouped = new Map();
  CF.projects.forEach(p => grouped.set(p.code, { label: p.label || `${p.code}${p.name}`, items: [] }));
  CF.subjects.forEach(s => {
    if (!grouped.has(s.project_code)) grouped.set(s.project_code, { label: s.project_label || s.project_code, items: [] });
    grouped.get(s.project_code).items.push(s);
  });
  let subjOptsHtml = `<option value="">請選擇會計科目…</option>`;
  if (existing && !CF.subjects.some(s => s.code === existing.subject_code)) {
    subjOptsHtml += `<option value="${esc(existing.subject_code)}" selected>${esc(existing.subject_code)}${esc(existing.subject_name)}（已停用歷史科目）</option>`;
  }
  grouped.forEach(g => {
    if (!g.items.length) return;
    subjOptsHtml += `<optgroup label="${esc(g.label)}">` + g.items.map(s =>
      `<option value="${esc(s.code)}"${s.code === initSubj ? " selected" : ""}>${esc(s.code)} ${esc(s.name)}</option>`
    ).join("") + `</optgroup>`;
  });

  const vendorDatalist = `<datalist id="cfVendorDl">${CF.vendors.map(v => `<option value="${esc(v)}">`).join("")}</datalist>`;
  const payerDatalist = `<datalist id="cfPayerDl">${CF.payers.map(v => `<option value="${esc(v)}">`).join("")}</datalist>`;

  const html = `
    <div style="display:grid;gap:14px">
      <div>
        <label style="display:block;font-size:12.5px;font-weight:600;color:var(--ink2);margin-bottom:6px">收／支類型 *</label>
        <div class="cf-type-seg" id="cfFormTypeSeg">
          <button type="button" class="cf-type-btn exp${initType === "支出" ? " on" : ""}" data-t="支出">－ 支出</button>
          <button type="button" class="cf-type-btn inc${initType === "收入" ? " on" : ""}" data-t="收入">＋ 收入</button>
        </div>
      </div>

      <div class="form" style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <div>
          <label>日期 *</label>
          <input type="date" id="cfFDate" value="${esc(initDate)}">
        </div>
        <div>
          <label>歸屬年月 (YYYYMM) *</label>
          <input id="cfFYm" value="${esc(initYm)}" placeholder="例：202611" maxlength="6">
        </div>
        <div style="grid-column:1 / -1">
          <label>會計科目 * <span id="cfFProjBadge" class="tag p" style="margin-left:6px">${esc(initProj)}</span></label>
          <select id="cfFSubj">${subjOptsHtml}</select>
        </div>
        <div style="grid-column:1 / -1">
          <label>摘要</label>
          <input id="cfFSummary" value="${esc(existing?.summary || "")}" placeholder="例：西平100號租金、郵資、電費…" maxlength="300">
        </div>
        <div>
          <label>金額 (TWD) *</label>
          <input type="number" step="0.01" min="0.01" id="cfFAmt" value="${existing ? esc(String(existing.amount)) : ""}" placeholder="請輸入金額">
        </div>
        <div>
          <label>金流（付款方式）*</label>
          <select id="cfFChan">${CF.channels.map(c => `<option value="${esc(c)}"${c === initChan ? " selected" : ""}>${esc(c)}</option>`).join("")}</select>
        </div>
        <div>
          <label>憑證類型</label>
          <select id="cfFVouch">${CF.vouchers.map(v => `<option value="${esc(v)}"${v === initVoucher ? " selected" : ""}>${esc(v)}</option>`).join("")}</select>
        </div>
        <div>
          <label>支付者</label>
          <input id="cfFPayer" list="cfPayerDl" value="${esc(existing?.payer || "")}" placeholder="例：BOSS、岑、A" maxlength="60">
        </div>
        <div>
          <label>廠商</label>
          <input id="cfFVendor" list="cfVendorDl" value="${esc(existing?.vendor || "")}" placeholder="選填" maxlength="100">
        </div>
        <div>
          <label>備註</label>
          <input id="cfFNote" value="${esc(existing?.note || "")}" placeholder="選填備註" maxlength="500">
        </div>
      </div>

      <details class="cf-fx-box"${hasFx ? " open" : ""}>
        <summary>💱 外幣換算輔助（選填，例如人民幣支出自動換算台幣）</summary>
        <div class="cf-fx-grid">
          <div>
            <label style="font-size:12px;color:var(--ink2)">原幣幣別</label>
            <select id="cfFOrigCur" style="width:100%;margin-top:4px">
              <option value="">不啟用</option>
              <option value="RMB"${existing?.orig_cur === "RMB" ? " selected" : ""}>RMB（人民幣）</option>
              <option value="USD"${existing?.orig_cur === "USD" ? " selected" : ""}>USD（美金）</option>
              <option value="HKD"${existing?.orig_cur === "HKD" ? " selected" : ""}>HKD（港幣）</option>
            </select>
          </div>
          <div>
            <label style="font-size:12px;color:var(--ink2)">原幣金額</label>
            <input type="number" step="0.01" min="0" id="cfFOrigAmt" style="width:100%;margin-top:4px" value="${existing?.orig_amt != null ? esc(String(existing.orig_amt)) : ""}" placeholder="例：900">
          </div>
          <div>
            <label style="font-size:12px;color:var(--ink2)">換算匯率</label>
            <input type="number" step="0.0001" min="0" id="cfFFxRate" style="width:100%;margin-top:4px" value="${existing?.fx_rate != null ? esc(String(existing.fx_rate)) : ""}" placeholder="例：4.98">
          </div>
        </div>
      </details>

      <div>
        <label style="display:block;font-size:12.5px;font-weight:600;color:var(--ink2);margin-bottom:6px">
          📎 憑證圖片／PDF 佐證（最多 10 檔，單檔 15MB 以內）
        </label>
        <div class="cf-att-drop" id="cfAttDrop">
          <div class="cf-att-drop-t">點擊選擇圖片／PDF、拖放至此，或直接按 Ctrl+V 貼上截圖</div>
          <div class="cf-att-drop-s">支援 JPG / PNG / WEBP / GIF / PDF${isEdit ? " · 選檔後立即上傳" : " · 儲存收支時自動一併上傳"}</div>
          <input type="file" id="cfAttInput" accept="image/*,.pdf" multiple style="display:none">
        </div>
        <div class="cf-att-grid" id="cfAttGrid"></div>
      </div>
      ${vendorDatalist}${payerDatalist}
    </div>`;

  let curType = initType;
  let savedAtts = existing ? [...(existing.attachments || [])] : [];
  let queuedFiles = []; // { id, file, name, url, isImage }

  function renderAttGrid() {
    const grid = document.getElementById("cfAttGrid");
    if (!grid) return;
    const savedHtml = savedAtts.map((a, idx) => `
      <div class="cf-att-item">
        ${a.is_image
          ? `<img class="cf-att-thumb" src="${esc(a.url)}" alt="${esc(a.name)}" data-att-open-saved="${idx}">`
          : `<div class="cf-att-pdf" data-att-open-saved="${idx}"><span>📄 PDF</span><span style="font-size:10px;font-weight:500">點擊預覽</span></div>`}
        <button type="button" class="cf-att-del" data-att-del-saved="${esc(a.file_token)}" title="移除此憑證">×</button>
        <div class="cf-att-cap" title="${esc(a.name)}">${esc(a.name)}</div>
      </div>`).join("");
    const queuedHtml = queuedFiles.map((q, idx) => `
      <div class="cf-att-item">
        <span class="cf-att-tag">待上傳</span>
        ${q.isImage
          ? `<img class="cf-att-thumb" src="${esc(q.url)}" alt="${esc(q.name)}" data-att-open-queued="${idx}">`
          : `<div class="cf-att-pdf" data-att-open-queued="${idx}"><span>📄 PDF</span><span style="font-size:10px;font-weight:500">待上傳</span></div>`}
        <button type="button" class="cf-att-del" data-att-del-queued="${idx}" title="取消此檔案">×</button>
        <div class="cf-att-cap" title="${esc(q.name)}">${esc(q.name)}</div>
      </div>`).join("");
    grid.innerHTML = savedHtml + queuedHtml;
  }

  async function uploadSingleFileToEntry(targetRid, file) {
    const dataUrl = await _fileToBase64(file);
    const res = await fetch(`${API_BASE}/api/cashflow/attachment/upload`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        record_id: targetRid,
        name: file.name || `voucher_${Date.now()}.png`,
        data: dataUrl,
        mime: file.type || "",
      }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || "上傳憑證失敗");
    return d;
  }

  async function handleFilesPicked(fileList) {
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length) return;
    const allowedExt = /\.(jpe?g|png|webp|gif|pdf)$/i;
    for (const f of files) {
      const nm = f.name || `screenshot_${Date.now()}.png`;
      if (!allowedExt.test(nm) && !String(f.type || "").startsWith("image/") && f.type !== "application/pdf") {
        toast(`不支援的檔案格式：${nm}（僅限圖片或 PDF）`, true);
        continue;
      }
      if (f.size > 15 * 1024 * 1024) {
        toast(`檔案超過 15MB 上限：${nm}`, true);
        continue;
      }
      if (savedAtts.length + queuedFiles.length >= 10) {
        toast("單筆收支最多上傳 10 張憑證附件", true);
        break;
      }
      if (isEdit) {
        try {
          toast(`正在上傳 ${nm}…`);
          const upRes = await uploadSingleFileToEntry(existing.record_id, f);
          savedAtts = upRes.attachments || savedAtts;
          renderAttGrid();
          toast(`✓ 已上傳憑證：${nm}`);
          await loadCashflow(true);
        } catch (e) {
          toast(e.message, true);
        }
      } else {
        const isImg = String(f.type || "").startsWith("image/") || /\.(jpe?g|png|webp|gif)$/i.test(nm);
        const objUrl = URL.createObjectURL(f);
        queuedFiles.push({ file: f, name: nm, url: objUrl, isImage: isImg });
        renderAttGrid();
      }
    }
  }

  openDrawer(
    isEdit ? "編輯收支紀錄" : "新增收支紀錄",
    isEdit ? `${existing.ym} · ${existing.subject_label}` : "寫入收支帳本並支援上傳憑證圖片／PDF",
    html,
    async () => {
      const payload = {
        date: (document.getElementById("cfFDate")?.value || "").trim(),
        ym: (document.getElementById("cfFYm")?.value || "").trim(),
        subject_code: (document.getElementById("cfFSubj")?.value || "").trim(),
        summary: (document.getElementById("cfFSummary")?.value || "").trim(),
        amount: (document.getElementById("cfFAmt")?.value || "").trim(),
        txn_type: curType,
        channel: (document.getElementById("cfFChan")?.value || "").trim(),
        voucher: (document.getElementById("cfFVouch")?.value || "").trim(),
        payer: (document.getElementById("cfFPayer")?.value || "").trim(),
        vendor: (document.getElementById("cfFVendor")?.value || "").trim(),
        note: (document.getElementById("cfFNote")?.value || "").trim(),
        orig_cur: (document.getElementById("cfFOrigCur")?.value || "").trim(),
        orig_amt: (document.getElementById("cfFOrigAmt")?.value || "").trim(),
        fx_rate: (document.getElementById("cfFFxRate")?.value || "").trim(),
      };
      if (!payload.date) { toast("請選擇日期", true); return false; }
      if (!payload.subject_code) { toast("請選擇會計科目", true); return false; }
      if (!payload.amount && !(payload.orig_cur && payload.orig_amt && payload.fx_rate)) {
        toast("請輸入金額", true); return false;
      }

      const url = isEdit ? `${API_BASE}/api/cashflow/update` : `${API_BASE}/api/cashflow/create`;
      const body = isEdit ? { record_id: existing.record_id, record: payload } : { record: payload };
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const d = await res.json();
      if (!d.ok) { toast(d.error || "儲存失敗", true); return false; }

      const targetRid = d.record_id || existing?.record_id;
      if (!isEdit && queuedFiles.length && targetRid) {
        let upOk = 0, upFail = 0;
        for (const q of queuedFiles) {
          try {
            await uploadSingleFileToEntry(targetRid, q.file);
            upOk++;
          } catch (err) {
            upFail++;
            toast(`憑證「${q.name}」上傳失敗：${err.message}`, true);
          } finally {
            try { URL.revokeObjectURL(q.url); } catch (_) {}
          }
        }
        queuedFiles = [];
        toast(upFail ? `已新增收支（憑證成功 ${upOk}、失敗 ${upFail}）` : `✓ 已新增收支並上傳 ${upOk} 張憑證`);
      } else {
        toast(isEdit ? "✓ 已更新收支紀錄" : "✓ 已新增收支紀錄");
      }
      _detachCfPasteHandler();
      await loadCashflow(true);
      return true;
    }
  );
  document.getElementById("drawer")?.classList.add("wide");

  // 綁定抽屜內部互動事件
  document.querySelectorAll("#cfFormTypeSeg .cf-type-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      curType = btn.dataset.t || "支出";
      document.querySelectorAll("#cfFormTypeSeg .cf-type-btn").forEach(b => b.classList.toggle("on", b.dataset.t === curType));
    });
  });

  const dateEl = document.getElementById("cfFDate");
  const ymEl = document.getElementById("cfFYm");
  let ymTouched = isEdit;
  ymEl?.addEventListener("input", () => { ymTouched = true; });
  dateEl?.addEventListener("change", () => {
    if (!ymTouched && ymEl) ymEl.value = cfYmOfDate(dateEl.value);
  });

  const subjEl = document.getElementById("cfFSubj");
  const projBadge = document.getElementById("cfFProjBadge");
  subjEl?.addEventListener("change", () => {
    const s = CF.allSubjects.find(x => x.code === subjEl.value);
    if (projBadge) projBadge.textContent = s ? (s.project_label || s.project_code) : "—";
  });

  const recalcFx = () => {
    const cur = document.getElementById("cfFOrigCur")?.value || "";
    const oa = parseFloat(document.getElementById("cfFOrigAmt")?.value || "");
    const fx = parseFloat(document.getElementById("cfFFxRate")?.value || "");
    const amtEl = document.getElementById("cfFAmt");
    if (cur && oa > 0 && fx > 0 && amtEl) {
      amtEl.value = (oa * fx).toFixed(2);
    }
  };
  document.getElementById("cfFOrigCur")?.addEventListener("change", recalcFx);
  document.getElementById("cfFOrigAmt")?.addEventListener("input", recalcFx);
  document.getElementById("cfFFxRate")?.addEventListener("input", recalcFx);

  const dropEl = document.getElementById("cfAttDrop");
  const fileIn = document.getElementById("cfAttInput");
  dropEl?.addEventListener("click", () => fileIn?.click());
  fileIn?.addEventListener("change", () => { handleFilesPicked(fileIn.files); fileIn.value = ""; });
  dropEl?.addEventListener("dragover", e => { e.preventDefault(); dropEl.classList.add("drag"); });
  dropEl?.addEventListener("dragleave", () => dropEl.classList.remove("drag"));
  dropEl?.addEventListener("drop", e => {
    e.preventDefault();
    dropEl.classList.remove("drag");
    handleFilesPicked(e.dataTransfer?.files);
  });

  const gridEl = document.getElementById("cfAttGrid");
  gridEl?.addEventListener("click", async e => {
    const openS = e.target.closest("[data-att-open-saved]");
    if (openS) {
      openCfLightbox(savedAtts, Number(openS.dataset.attOpenSaved || 0));
      return;
    }
    const openQ = e.target.closest("[data-att-open-queued]");
    if (openQ) {
      const list = queuedFiles.map(q => ({ name: q.name, url: q.url, dl_url: q.url, is_image: q.isImage }));
      openCfLightbox(list, Number(openQ.dataset.attOpenQueued || 0));
      return;
    }
    const delQ = e.target.closest("[data-att-del-queued]");
    if (delQ) {
      const idx = Number(delQ.dataset.attDelQueued);
      const removed = queuedFiles.splice(idx, 1)[0];
      if (removed) { try { URL.revokeObjectURL(removed.url); } catch (_) {} }
      renderAttGrid();
      return;
    }
    const delS = e.target.closest("[data-att-del-saved]");
    if (delS && isEdit) {
      const tok = delS.dataset.attDelSaved;
      const ok = await uiConfirm({
        title: "移除憑證附件",
        msg: "確定要移除這張憑證附件嗎？移除後將同時刪除本機附件檔。",
        okText: "確認移除",
        danger: true,
      });
      if (!ok) return;
      try {
        const res = await fetch(`${API_BASE}/api/cashflow/attachment/delete`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ record_id: existing.record_id, file_token: tok }),
        });
        const d = await res.json();
        if (!d.ok) throw Error(d.error || "移除附件失敗");
        savedAtts = d.attachments || [];
        renderAttGrid();
        toast("✓ 已移除憑證附件");
        await loadCashflow(true);
      } catch (err) {
        toast(err.message, true);
      }
    }
  });

  // 支援抽屜開啟時直接 Ctrl+V 貼上截圖
  _detachCfPasteHandler();
  _cfDrawerPasteHandler = e => {
    const dr = document.getElementById("drawer");
    if (!dr || !dr.classList.contains("on")) { _detachCfPasteHandler(); return; }
    const items = e.clipboardData?.items;
    if (!items) return;
    const files = [];
    for (const it of items) {
      if (it.kind === "file") {
        const f = it.getAsFile();
        if (f) {
          const ext = (f.type || "").includes("png") ? ".png" : ((f.type || "").includes("jpeg") ? ".jpg" : ".png");
          const named = new File([f], f.name && f.name !== "image.png" ? f.name : `截圖_${Date.now()}${ext}`, { type: f.type || "image/png" });
          files.push(named);
        }
      }
    }
    if (files.length) {
      e.preventDefault();
      handleFilesPicked(files);
    }
  };
  document.addEventListener("paste", _cfDrawerPasteHandler);
  renderAttGrid();
}

async function deleteCfEntryAction(recordId) {
  const it = CF.items.find(x => x.record_id === recordId);
  if (!it) return;
  const attMsg = (it.attachments || []).length ? `\n（連同 ${it.attachments.length} 份憑證附件一併移除）` : "";
  const ok = await uiConfirm({
    title: "刪除收支紀錄",
    msg: `確定要刪除「${it.date} ${it.subject_label} ${it.txn_type} ${cfFmt(it.amount, false)}」嗎？${attMsg}`,
    okText: "確認刪除",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ record_id: recordId }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || "刪除失敗");
    toast("✓ 已刪除收支紀錄");
    await loadCashflow(true);
  } catch (e) {
    toast(e.message, true);
  }
}

function exportCfCsv() {
  const rows = cfListFiltered();
  if (!rows.length) { toast("目前沒有可匯出的收支明細", true); return; }
  const headers = ["歸屬年月", "日期", "項目代號", "營業項目", "科目代碼", "科目名稱", "摘要", "憑證", "收/支", "金額(TWD)", "原幣幣別", "原幣金額", "匯率", "金流", "廠商", "支付者", "備註", "憑證附件數"];
  const escCsv = v => {
    const s = String(v == null ? "" : v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [headers.join(",")];
  rows.forEach(it => {
    lines.push([
      it.ym, it.date, it.project_code, it.project_name, it.subject_code, it.subject_name,
      it.summary, it.voucher, it.txn_type, it.amount, it.orig_cur || "", it.orig_amt ?? "", it.fx_rate ?? "",
      it.channel, it.vendor, it.payer, it.note, (it.attachments || []).length,
    ].map(escCsv).join(","));
  });
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  const ym = document.getElementById("cfYm")?.value || "all";
  a.href = URL.createObjectURL(blob);
  a.download = `收支帳本_${ym}_${cfToday()}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* ==================== 科目管理（營業項目 & 會計科目） ==================== */
function renderCfMeta() {
  const isSubj = CF.metaTab === "subjects";
  document.getElementById("cfMetaTabSubj")?.classList.toggle("on", isSubj);
  document.getElementById("cfMetaTabProj")?.classList.toggle("on", !isSubj);
  const sp = document.getElementById("cfMetaSubjPane");
  const pp = document.getElementById("cfMetaProjPane");
  if (sp) sp.style.display = isSubj ? "" : "none";
  if (pp) pp.style.display = isSubj ? "none" : "";
  const addBtn = document.getElementById("cfMetaAddBtn");
  if (addBtn) addBtn.textContent = isSubj ? "＋ 新增會計科目" : "＋ 新增營業項目";

  const usedSubjN = CF.subjects.filter(s => (s.usage_count || 0) > 0).length;
  const totUsage = CF.subjects.reduce((acc, s) => acc + Number(s.usage_count || 0), 0);
  const kpis = document.getElementById("cfMetaKpis");
  if (kpis) {
    kpis.innerHTML =
      kpiCard({ ttl: "啟用營業項目", c: "#6C5CE7", s: "#F1EEFF", ic: KIC.tag, vc: "var(--brand-deep)", val: `${CF.projects.length} 個`, pc: "p", pill: "A～Y 主檔", side: "用於彙總與分類歸屬" })
      + kpiCard({ ttl: "啟用會計科目", c: "#0891B2", s: "#E6F6FA", ic: KIC.doc, vc: "var(--ink)", val: `${CF.subjects.length} 個`, pc: "b", pill: "即時同步表單", side: "選科目自動帶出項目代號" })
      + kpiCard({ ttl: "已引用科目", c: "#0E8A5F", s: "#E7F7EF", ic: KIC.chk, vc: "var(--green-ink)", val: `${usedSubjN} 個`, pc: "g", pill: "軟刪除保護", side: "停用不影響歷史帳目" })
      + kpiCard({ ttl: "累計引用筆數", c: "#F79009", s: "#FFF6E5", ic: KIC.coin, vc: "var(--ink)", val: `${totUsage} 筆`, pc: "w", pill: "收支帳本", side: "啟用中科目合計筆數" });
  }

  const cnt = document.getElementById("cfMetaCount");
  if (cnt) cnt.textContent = `${CF.projects.length} 項目 · ${CF.subjects.length} 科目`;

  _fillCfSelect("cfQuickSubjProj", "選擇歸屬項目", CF.projects, p => ({ v: p.code, t: p.label }));
  _fillCfSelect("cfMetaSubjProjFilter", "全部營業項目", CF.projects, p => ({ v: p.code, t: p.label }));

  // 渲染會計科目表
  const pf = document.getElementById("cfMetaSubjProjFilter")?.value || "";
  const sq = (document.getElementById("cfMetaSubjQ")?.value || "").trim().toLowerCase();
  const sRows = CF.subjects.filter(s => {
    if (pf && s.project_code !== pf) return false;
    if (sq && !`${s.code} ${s.name} ${s.project_code} ${s.project_name}`.toLowerCase().includes(sq)) return false;
    return true;
  });
  const sFound = document.getElementById("cfMetaSubjFound");
  if (sFound) sFound.textContent = `顯示 ${sRows.length} / ${CF.subjects.length} 個會計科目`;
  const tbS = document.getElementById("tbCfSubjects");
  const emS = document.getElementById("emCfSubjects");
  if (tbS) {
    if (!sRows.length) {
      tbS.innerHTML = "";
      if (emS) emS.style.display = "block";
    } else {
      if (emS) emS.style.display = "none";
      tbS.innerHTML = sRows.map(s => `<tr>
        <td class="mono">${s.sort_order}</td>
        <td class="mono"><b>${esc(s.code)}</b></td>
        <td>${esc(s.name)}</td>
        <td><span class="tag p">${esc(s.project_label || s.project_code)}</span></td>
        <td class="num">${s.usage_count || 0} 筆</td>
        <td class="mono" style="font-size:12px;color:var(--ink3)">${esc((s.updated_at || "").slice(0, 16).replace("T", " "))}</td>
        <td style="white-space:nowrap">
          <button type="button" class="btn sm" data-cf-subj-edit="${esc(s.record_id)}">編輯</button>
          <button type="button" class="btn sm dng" data-cf-subj-del="${esc(s.record_id)}">停用</button>
        </td>
      </tr>`).join("");
    }
  }

  // 渲染營業項目表
  const pq = (document.getElementById("cfMetaProjQ")?.value || "").trim().toLowerCase();
  const pRows = CF.projects.filter(p => !pq || `${p.code} ${p.name}`.toLowerCase().includes(pq));
  const pFound = document.getElementById("cfMetaProjFound");
  if (pFound) pFound.textContent = `顯示 ${pRows.length} / ${CF.projects.length} 個營業項目`;
  const tbP = document.getElementById("tbCfProjects");
  const emP = document.getElementById("emCfProjects");
  if (tbP) {
    if (!pRows.length) {
      tbP.innerHTML = "";
      if (emP) emP.style.display = "block";
    } else {
      if (emP) emP.style.display = "none";
      tbP.innerHTML = pRows.map(p => `<tr>
        <td class="mono">${p.sort_order}</td>
        <td><span class="tag p"><b>${esc(p.code)}</b></span></td>
        <td><b>${esc(p.name)}</b></td>
        <td class="num">${p.subject_count || 0} 個</td>
        <td class="num">${p.usage_count || 0} 筆</td>
        <td class="mono" style="font-size:12px;color:var(--ink3)">${esc((p.updated_at || "").slice(0, 16).replace("T", " "))}</td>
        <td style="white-space:nowrap">
          <button type="button" class="btn sm" data-cf-proj-edit="${esc(p.record_id)}">編輯</button>
          <button type="button" class="btn sm dng" data-cf-proj-del="${esc(p.record_id)}">停用</button>
        </td>
      </tr>`).join("");
    }
  }
}

async function loadCfMeta(force = false) {
  if (CF.metaLoaded && !force) { renderCfMeta(); return; }
  const seq = ++_cfMetaReqSeq;
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/meta${force ? "?force=1" : ""}`, { cache: "no-store" });
    const d = await res.json();
    if (seq !== _cfMetaReqSeq) return;
    if (!d.ok) throw Error(d.error || "載入科目清單失敗");
    CF.projects = d.projects || [];
    CF.subjects = d.subjects || [];
    CF.metaLoaded = true;
    renderCfMeta();
  } catch (e) {
    if (seq !== _cfMetaReqSeq) return;
    toast(e.message, true);
  }
}

function openCfSubjectDrawer(recordId = "") {
  const existing = recordId ? CF.subjects.find(x => x.record_id === recordId) : null;
  const isEdit = !!existing;
  const html = `
    <div class="form" style="display:grid;gap:12px">
      <div>
        <label>歸屬營業項目 *</label>
        <select id="cfSubjDProj">${CF.projects.map(p => `<option value="${esc(p.code)}"${p.code === existing?.project_code ? " selected" : ""}>${esc(p.label)}</option>`).join("")}</select>
      </div>
      <div>
        <label>科目代碼 * ${isEdit ? '<span style="color:var(--ink3);font-weight:400">（建立後不可修改）</span>' : ""}</label>
        <input id="cfSubjDCode" value="${esc(existing?.code || "")}" placeholder="例：E008" maxlength="20"${isEdit ? " disabled" : ""}>
      </div>
      <div>
        <label>科目名稱 *</label>
        <input id="cfSubjDName" value="${esc(existing?.name || "")}" placeholder="例：蝦皮包材" maxlength="60">
      </div>
      <div>
        <label>排序（數字越小越前面）</label>
        <input type="number" id="cfSubjDSort" value="${existing ? existing.sort_order : 100}" min="0" max="999999">
      </div>
    </div>`;
  openDrawer(isEdit ? `編輯會計科目 · ${existing.code}` : "新增會計科目", "異動後即時同步至收支帳本新增表單", html, async () => {
    const body = isEdit
      ? {
        record_id: existing.record_id,
        name: document.getElementById("cfSubjDName")?.value,
        project_code: document.getElementById("cfSubjDProj")?.value,
        sort_order: document.getElementById("cfSubjDSort")?.value,
      }
      : {
        code: document.getElementById("cfSubjDCode")?.value,
        name: document.getElementById("cfSubjDName")?.value,
        project_code: document.getElementById("cfSubjDProj")?.value,
        sort_order: document.getElementById("cfSubjDSort")?.value,
      };
    const res = await fetch(`${API_BASE}/api/cashflow/subjects/${isEdit ? "update" : "create"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const d = await res.json();
    if (!d.ok) { toast(d.error || "儲存失敗", true); return false; }
    toast(isEdit ? "✓ 已更新會計科目" : "✓ 已新增會計科目");
    CF.loaded = false;
    await loadCfMeta(true);
    return true;
  });
}

function openCfProjectDrawer(recordId = "") {
  const existing = recordId ? CF.projects.find(x => x.record_id === recordId) : null;
  const isEdit = !!existing;
  const html = `
    <div class="form" style="display:grid;gap:12px">
      <div>
        <label>項目代號 * ${isEdit ? '<span style="color:var(--ink3);font-weight:400">（建立後不可修改）</span>' : ""}</label>
        <input id="cfProjDCode" value="${esc(existing?.code || "")}" placeholder="例：Q" maxlength="10"${isEdit ? " disabled" : ""}>
      </div>
      <div>
        <label>營業項目名稱 *</label>
        <input id="cfProjDName" value="${esc(existing?.name || "")}" placeholder="例：新業務線" maxlength="40">
      </div>
      <div>
        <label>排序（數字越小越前面）</label>
        <input type="number" id="cfProjDSort" value="${existing ? existing.sort_order : 100}" min="0" max="999999">
      </div>
    </div>`;
  openDrawer(isEdit ? `編輯營業項目 · ${existing.code}` : "新增營業項目", "用於收支流水歸類與營業項目結餘彙總", html, async () => {
    const body = isEdit
      ? {
        record_id: existing.record_id,
        name: document.getElementById("cfProjDName")?.value,
        sort_order: document.getElementById("cfProjDSort")?.value,
      }
      : {
        code: document.getElementById("cfProjDCode")?.value,
        name: document.getElementById("cfProjDName")?.value,
        sort_order: document.getElementById("cfProjDSort")?.value,
      };
    const res = await fetch(`${API_BASE}/api/cashflow/projects/${isEdit ? "update" : "create"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const d = await res.json();
    if (!d.ok) { toast(d.error || "儲存失敗", true); return false; }
    toast(isEdit ? "✓ 已更新營業項目" : "✓ 已新增營業項目");
    CF.loaded = false;
    await loadCfMeta(true);
    return true;
  });
}

/* ==================== 事件繫結 ==================== */
document.querySelectorAll("[data-cf-view]").forEach(b => {
  b.addEventListener("click", () => {
    CF.view = b.dataset.cfView === "summary" ? "summary" : "list";
    renderCashflow();
  });
});

document.querySelectorAll("#cfTypeTabs [data-cf-type]").forEach(b => {
  b.addEventListener("click", () => {
    CF.txnType = b.dataset.cfType || "";
    CF.listPage = 0;
    renderCashflow();
  });
});

["cfYm", "cfProj", "cfSubj", "cfChan", "cfVouch", "cfHasAtt"].forEach(id => {
  document.getElementById(id)?.addEventListener("change", () => { CF.listPage = 0; renderCashflow(); });
});
document.getElementById("cfQ")?.addEventListener("input", () => { CF.listPage = 0; renderCashflow(); });
document.getElementById("cfReset")?.addEventListener("click", () => {
  CF.txnType = ""; CF.listPage = 0;
  ["cfYm", "cfProj", "cfSubj", "cfChan", "cfVouch", "cfHasAtt", "cfQ"].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = "";
  });
  renderCashflow();
});
document.getElementById("cfListPrev")?.addEventListener("click", () => { if (CF.listPage > 0) { CF.listPage--; renderCfList(); } });
document.getElementById("cfListNext")?.addEventListener("click", () => { CF.listPage++; renderCfList(); });
document.getElementById("cfListSize")?.addEventListener("change", e => { CF.listSize = Number(e.target.value) || 20; CF.listPage = 0; renderCfList(); });
document.getElementById("cfAdd")?.addEventListener("click", () => openCfEntryForm(""));
document.getElementById("cfExport")?.addEventListener("click", exportCfCsv);

document.getElementById("tbCfList")?.addEventListener("click", e => {
  const prev = e.target.closest("[data-cf-preview]");
  if (prev) {
    e.stopPropagation();
    const it = CF.items.find(x => x.record_id === prev.dataset.cfPreview);
    if (it && it.attachments && it.attachments.length) openCfLightbox(it.attachments, 0);
    return;
  }
  const ed = e.target.closest("[data-cf-edit]");
  if (ed) { e.stopPropagation(); openCfEntryForm(ed.dataset.cfEdit); return; }
  const dl = e.target.closest("[data-cf-del]");
  if (dl) { e.stopPropagation(); deleteCfEntryAction(dl.dataset.cfDel); return; }
  const row = e.target.closest("[data-cf-row]");
  if (row) openCfEntryForm(row.dataset.cfRow);
});

// 視角 B 篩選與下鑽
document.getElementById("cfSumYm")?.addEventListener("change", renderCashflow);
document.getElementById("cfSumNonZero")?.addEventListener("change", renderCfSummary);
document.getElementById("cfSumQ")?.addEventListener("input", renderCfSummary);
document.getElementById("cfSumReset")?.addEventListener("click", () => {
  const ym = document.getElementById("cfSumYm"); if (ym) ym.value = "";
  const q = document.getElementById("cfSumQ"); if (q) q.value = "";
  const nz = document.getElementById("cfSumNonZero"); if (nz) nz.checked = true;
  renderCashflow();
});
document.getElementById("cfChannelGrid")?.addEventListener("click", e => {
  const card = e.target.closest("[data-cf-drill-chan]");
  if (!card) return;
  cfDrillToList({ ym: document.getElementById("cfSumYm")?.value || "", chan: card.dataset.cfDrillChan || "" });
});
document.getElementById("tbCfProjSum")?.addEventListener("click", e => {
  const hit = e.target.closest("[data-cf-drill-proj]");
  if (!hit) return;
  cfDrillToList({ ym: document.getElementById("cfSumYm")?.value || "", proj: hit.dataset.cfDrillProj || "" });
});
document.getElementById("tbCfSubjSum")?.addEventListener("click", e => {
  const hit = e.target.closest("[data-cf-drill-subj]");
  if (!hit) return;
  cfDrillToList({ ym: document.getElementById("cfSumYm")?.value || "", subj: hit.dataset.cfDrillSubj || "" });
});

// 科目管理事件
document.querySelectorAll("[data-cf-mtab]").forEach(b => {
  b.addEventListener("click", () => {
    CF.metaTab = b.dataset.cfMtab === "projects" ? "projects" : "subjects";
    renderCfMeta();
  });
});
document.getElementById("cfMetaGoLedger")?.addEventListener("click", () => go("cashflow"));
document.getElementById("cfMetaAddBtn")?.addEventListener("click", () => {
  if (CF.metaTab === "projects") openCfProjectDrawer("");
  else openCfSubjectDrawer("");
});
document.getElementById("cfQuickSubjAdd")?.addEventListener("click", async () => {
  const project_code = (document.getElementById("cfQuickSubjProj")?.value || "").trim();
  const code = (document.getElementById("cfQuickSubjCode")?.value || "").trim();
  const name = (document.getElementById("cfQuickSubjName")?.value || "").trim();
  if (!project_code) { toast("請先選擇歸屬營業項目", true); return; }
  if (!code || !name) { toast("請填寫科目代碼與科目名稱", true); return; }
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/subjects/create`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, name, project_code }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || "新增科目失敗");
    document.getElementById("cfQuickSubjCode").value = "";
    document.getElementById("cfQuickSubjName").value = "";
    toast(`✓ 已新增科目 ${d.item.label}`);
    CF.loaded = false;
    await loadCfMeta(true);
  } catch (e) { toast(e.message, true); }
});
document.getElementById("cfQuickProjAdd")?.addEventListener("click", async () => {
  const code = (document.getElementById("cfQuickProjCode")?.value || "").trim();
  const name = (document.getElementById("cfQuickProjName")?.value || "").trim();
  if (!code || !name) { toast("請填寫項目代號與營業項目名稱", true); return; }
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/projects/create`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, name }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || "新增項目失敗");
    document.getElementById("cfQuickProjCode").value = "";
    document.getElementById("cfQuickProjName").value = "";
    toast(`✓ 已新增營業項目 ${d.item.label}`);
    CF.loaded = false;
    await loadCfMeta(true);
  } catch (e) { toast(e.message, true); }
});

document.getElementById("cfMetaSubjProjFilter")?.addEventListener("change", renderCfMeta);
document.getElementById("cfMetaSubjQ")?.addEventListener("input", renderCfMeta);
document.getElementById("cfMetaSubjReset")?.addEventListener("click", () => {
  const p = document.getElementById("cfMetaSubjProjFilter"); if (p) p.value = "";
  const q = document.getElementById("cfMetaSubjQ"); if (q) q.value = "";
  renderCfMeta();
});
document.getElementById("cfMetaProjQ")?.addEventListener("input", renderCfMeta);
document.getElementById("cfMetaProjReset")?.addEventListener("click", () => {
  const q = document.getElementById("cfMetaProjQ"); if (q) q.value = "";
  renderCfMeta();
});

document.getElementById("tbCfSubjects")?.addEventListener("click", async e => {
  const ed = e.target.closest("[data-cf-subj-edit]");
  if (ed) { openCfSubjectDrawer(ed.dataset.cfSubjEdit); return; }
  const dl = e.target.closest("[data-cf-subj-del]");
  if (dl) {
    const s = CF.subjects.find(x => x.record_id === dl.dataset.cfSubjDel);
    if (!s) return;
    const ok = await uiConfirm({
      title: `停用會計科目「${s.label}」`,
      msg: `停用後僅從新增表單選單移除，不會影響歷史已記帳的 ${s.usage_count || 0} 筆紀錄。確定要停用嗎？`,
      okText: "確認停用",
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await fetch(`${API_BASE}/api/cashflow/subjects/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ record_id: s.record_id }),
      });
      const d = await res.json();
      if (!d.ok) throw Error(d.error || "停用失敗");
      toast(`✓ 已停用會計科目 ${s.label}`);
      CF.loaded = false;
      await loadCfMeta(true);
    } catch (err) { toast(err.message, true); }
  }
});

document.getElementById("tbCfProjects")?.addEventListener("click", async e => {
  const ed = e.target.closest("[data-cf-proj-edit]");
  if (ed) { openCfProjectDrawer(ed.dataset.cfProjEdit); return; }
  const dl = e.target.closest("[data-cf-proj-del]");
  if (dl) {
    const p = CF.projects.find(x => x.record_id === dl.dataset.cfProjDel);
    if (!p) return;
    const ok = await uiConfirm({
      title: `停用營業項目「${p.label}」`,
      msg: `確定要停用營業項目「${p.label}」嗎？（不會影響歷史帳目）`,
      okText: "確認停用",
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await fetch(`${API_BASE}/api/cashflow/projects/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ record_id: p.record_id }),
      });
      const d = await res.json();
      if (!d.ok) throw Error(d.error || "停用失敗");
      toast(`✓ 已停用營業項目 ${p.label}`);
      CF.loaded = false;
      await loadCfMeta(true);
    } catch (err) { toast(err.message, true); }
  }
});
