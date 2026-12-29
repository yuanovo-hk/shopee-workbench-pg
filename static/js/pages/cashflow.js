/* ================================================================
   收支管理（收支明細 ＋ 收支彙總 ＋ 收支設定）
   ================================================================ */
const CF = {
  view: "list",        // "list" | "summary"
  sumTab: "month",     // "month" | "project" | "subject"
  txnType: "",         // "" | "支出" | "收入"
  selectedProj: "",    // "" = 全部營業項目，否則為單一項目代號（如 "E"）
  items: [],
  projects: [],
  allProjects: [],
  subjects: [],
  allSubjects: [],
  yms: [],
  vendors: [],
  payers: ["BOSS", "岑", "A"],
  allPayers: [],
  channels: ["零用金", "信用卡", "存/匯", "現金", "支付寶", "其他"],
  allChannels: [],
  vouchers: ["無", "收據", "發票"],
  allVouchers: [],
  options: { payer: [], channel: [], voucher: [] },
  loaded: false,
  metaLoaded: false,
  legacyExpenseCount: 0,
  drillProjName: "",
  drillSubjName: "",
  sortBy: "date",      // "date" | "amount"
  sortDir: "desc",     // "desc" | "asc"
  listPage: 0,
  listSize: 20,
  metaSubjPage: 0,
  metaSubjSize: 20,
};

let _cfReqSeq = 0;
let _cfMetaReqSeq = 0;
let _cfLbList = [];
let _cfLbPos = 0;
let _cfDrawerPasteHandler = null;

function _cfNewReqId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `cfreq_${crypto.randomUUID()}`;
  }
  return `cfreq_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

function cfToCents(n) {
  return Math.round((Number(n) || 0) * 100);
}

function cfCentsFixed(cents) {
  const neg = cents < 0;
  const abs = Math.abs(Math.round(cents));
  const whole = Math.floor(abs / 100);
  const frac = String(abs % 100).padStart(2, "0");
  return `${neg ? "-" : ""}${whole}.${frac}`;
}

function cfParseStrictYm(raw) {
  const s = String(raw == null ? "" : raw).trim();
  if (!s) return "";
  const m = /^(20\d{2})[-/]?(0[1-9]|1[0-2])$/.exec(s);
  return m ? (m[1] + m[2]) : null;
}

function _cfParseScaledPosInt(raw, maxPlaces) {
  const s = String(raw == null ? "" : raw).replace(/,/g, "").trim();
  if (!s) return null;
  let norm = s;
  if (/^[+]?\d*(?:\.\d+)?[eE][+-]?\d+$/.test(norm)) {
    const n = Number(norm);
    if (!Number.isFinite(n) || n <= 0) return null;
    norm = n.toFixed(Math.max(maxPlaces + 4, 10));
  }
  const m = /^\+?(\d*)(?:\.(\d*))?$/.exec(norm);
  if (!m) return null;
  const intPart = m[1] || "0";
  const fracPart = m[2] || "";
  if (!m[1] && !m[2]) return null;
  let digits = BigInt(intPart + fracPart);
  const scale = fracPart.length;
  if (scale < maxPlaces) {
    digits = digits * (10n ** BigInt(maxPlaces - scale));
  } else if (scale > maxPlaces) {
    const drop = scale - maxPlaces;
    const div = 10n ** BigInt(drop);
    const half = div / 2n;
    digits = (digits + half) / div;
  }
  return digits > 0n ? digits : null;
}

function cfCalcFxTwd(origAmtRaw, fxRateRaw) {
  const oa = _cfParseScaledPosInt(origAmtRaw, 2);
  const fx = _cfParseScaledPosInt(fxRateRaw, 6);
  if (oa === null || fx === null) return "";
  // oa 為 10^-2 尺度，fx 為 10^-6 尺度，乘積為 10^-8 尺度；半入法捨入至 10^-2（除數 10^6）
  const prod = oa * fx;
  const div = 1000000n;
  const half = 500000n;
  const cents = (prod + half) / div;
  if (cents <= 0n) return "";
  const whole = cents / 100n;
  const frac = String(cents % 100n).padStart(2, "0");
  return `${whole}.${frac}`;
}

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

function _allCfSubjectsForFilter() {
  const subjMap = new Map();
  CF.allSubjects.forEach(s => {
    const k = `${s.project_code || ""}\x1f${s.code || ""}`;
    if (!subjMap.has(k)) {
      subjMap.set(k, {
        code: s.code,
        name: s.name || "",
        label: s.label || `${s.code}${s.name || ""}`,
        project_code: s.project_code || "",
      });
    }
  });
  CF.items.forEach(it => {
    if (!it.subject_code) return;
    const k = `${it.project_code || ""}\x1f${it.subject_code}`;
    if (!subjMap.has(k)) {
      subjMap.set(k, {
        code: it.subject_code,
        name: it.subject_name || "",
        label: it.subject_label || it.subject_code,
        project_code: it.project_code || "",
      });
    }
  });
  return [...subjMap.values()];
}

function fillCfYmFilter(year = "", keepYm = null) {
  const el = document.getElementById("cfYm");
  if (!el) return;
  const targetCur = keepYm !== null ? keepYm : el.value;
  const ymFmt = ym => (ym && ym.length === 6 ? `${ym.slice(0, 4)}-${ym.slice(4)}` : ym);
  const filtered = year ? CF.yms.filter(y => String(y).startsWith(year)) : CF.yms;
  const lbl = year ? `${year} 年全部月份` : "全部年月";
  el.innerHTML = `<option value="">${esc(lbl)}</option>` +
    filtered.map(y => `<option value="${esc(y)}">${esc(ymFmt(y))}</option>`).join("");
  if (targetCur && filtered.includes(targetCur)) el.value = targetCur;
  else el.value = "";
}

function cfParseSubjFilterVal(raw) {
  const s = String(raw || "");
  if (!s) return { proj: "", code: "" };
  const idx = s.indexOf("\x1f");
  if (idx >= 0) return { proj: s.slice(0, idx), code: s.slice(idx + 1) };
  return { proj: "", code: s };
}

function cfMatchesSubjFilter(item, rawSubjVal) {
  if (!rawSubjVal) return true;
  const { proj, code } = cfParseSubjFilterVal(rawSubjVal);
  if (proj && (item.project_code || "") !== proj) return false;
  return (item.subject_code || "") === code;
}

function _buildCfSubjFilterOptions(projCode = "") {
  const allSubjs = _allCfSubjectsForFilter();
  if (projCode) {
    const filtered = allSubjs.filter(s => s.project_code === projCode);
    const seen = new Set();
    const out = [];
    filtered.forEach(s => {
      if (!seen.has(s.code)) {
        seen.add(s.code);
        out.push({ v: s.code, t: s.label });
      }
    });
    return out;
  }
  // 未指定項目時：按代碼分組；跨項目同碼時明確提供各項目分項與「跨項目全部」選項，避免歧義
  const byCode = new Map();
  allSubjs.forEach(s => {
    if (!byCode.has(s.code)) byCode.set(s.code, []);
    byCode.get(s.code).push(s);
  });
  const out = [];
  for (const [code, list] of byCode.entries()) {
    if (list.length === 1) {
      const s = list[0];
      out.push({ v: `${s.project_code}\x1f${s.code}`, t: s.label });
    } else {
      const sorted = list.slice().sort((a, b) => (a.project_code || "").localeCompare(b.project_code || ""));
      const projNames = sorted.map(s => s.project_code || "未分類").join("、");
      out.push({ v: code, t: `${code}（跨項目全部：${projNames}）` });
      sorted.forEach(s => {
        out.push({ v: `${s.project_code}\x1f${s.code}`, t: `[${s.project_code}] ${s.label}` });
      });
    }
  }
  return out;
}

function _applyCfSubjFilterSelect(el, allLbl, opts, targetCur) {
  el.innerHTML = `<option value="">${esc(allLbl)}</option>` +
    opts.map(o => `<option value="${esc(o.v)}">${esc(o.t)}</option>`).join("");
  if (targetCur && opts.some(o => o.v === targetCur)) {
    el.value = targetCur;
    return;
  }
  const parsed = cfParseSubjFilterVal(targetCur);
  if (parsed.code) {
    const byCode = opts.find(o => o.v === parsed.code);
    if (byCode) { el.value = byCode.v; return; }
    if (parsed.proj) {
      const byPair = opts.find(o => o.v === `${parsed.proj}\x1f${parsed.code}`);
      if (byPair) { el.value = byPair.v; return; }
    }
  }
  el.value = "";
}

function _syncProjFromSubjFilter(projId, subjId, fillSubjFn) {
  const raw = document.getElementById(subjId)?.value || "";
  const projEl = document.getElementById(projId);
  const { proj: optProj, code: optCode } = cfParseSubjFilterVal(raw);
  if (optProj && projEl && projEl.value !== optProj) {
    projEl.value = optProj;
    fillSubjFn(optProj, optCode);
  }
}

function fillCfSubjFilter(projCode = "", keepSubj = null) {
  const el = document.getElementById("cfSubj");
  if (!el) return;
  const targetCur = keepSubj !== null ? keepSubj : el.value;
  const opts = _buildCfSubjFilterOptions(projCode);
  const allLbl = projCode ? `此項目全部科目（${opts.length}）` : "全部科目";
  _applyCfSubjFilterSelect(el, allLbl, opts, targetCur);
}

function fillCfSumYmFilter(year = "", keepYm = null) {
  const el = document.getElementById("cfSumYm");
  if (!el) return;
  const targetCur = keepYm !== null ? keepYm : el.value;
  const ymFmt = ym => (ym && ym.length === 6 ? `${ym.slice(0, 4)}-${ym.slice(4)}` : ym);
  const filtered = year ? CF.yms.filter(y => String(y).startsWith(year)) : CF.yms;
  const lbl = year ? `${year} 年全部月份` : "全部月份";
  el.innerHTML = `<option value="">${esc(lbl)}</option>` +
    filtered.map(y => `<option value="${esc(y)}">${esc(ymFmt(y))}</option>`).join("");
  if (targetCur && filtered.includes(targetCur)) el.value = targetCur;
  else el.value = "";
}

function fillCfSumSubjFilter(projCode = "", keepSubj = null) {
  const el = document.getElementById("cfSumSubj");
  if (!el) return;
  const targetCur = keepSubj !== null ? keepSubj : el.value;
  const opts = _buildCfSubjFilterOptions(projCode);
  const lbl = projCode ? `此項目全部科目（${opts.length}）` : "全部會計科目";
  _applyCfSubjFilterSelect(el, lbl, opts, targetCur);
}

function fillCfFilters() {
  const years = [...new Set(CF.yms.map(y => String(y).slice(0, 4)).filter(y => y.length === 4))].sort().reverse();
  _fillCfSelect("cfYear", "全部年份", years, y => ({ v: y, t: `${y} 年` }));
  fillCfYmFilter(document.getElementById("cfYear")?.value || "");

  // 收支彙總：年份 → 月份聯動
  _fillCfSelect("cfSumYear", "全部年份", years, y => ({ v: y, t: `${y} 年` }));
  fillCfSumYmFilter(document.getElementById("cfSumYear")?.value || "");

  // 一級：營業項目下拉（包含啟用與歷史有帳目的項目）
  const projMap = new Map();
  CF.allProjects.forEach(p => { if (!projMap.has(p.code)) projMap.set(p.code, p.label || `${p.code}${p.name}`); });
  CF.items.forEach(it => { if (it.project_code && !projMap.has(it.project_code)) projMap.set(it.project_code, it.project_label || it.project_code); });
  const projList = [...projMap.entries()].map(([v, t]) => ({ v, t }));
  _fillCfSelect("cfProj", "全部營業項目", projList, x => x);
  _fillCfSelect("cfSumProj", "全部營業項目", projList, x => x);

  // 二級：會計科目下拉（依目前所選營業項目聯動）
  fillCfSubjFilter(document.getElementById("cfProj")?.value || "");
  fillCfSumSubjFilter(document.getElementById("cfSumProj")?.value || "");

  _fillCfSelect("cfChan", "全部金流", CF.allChannels.length ? CF.allChannels : CF.channels, c => ({ v: c, t: c }));
  _fillCfSelect("cfVouch", "全部憑證", CF.allVouchers.length ? CF.allVouchers : CF.vouchers, v => ({ v: v, t: v }));
  _fillCfSelect("cfPayer", "全部支付人", CF.allPayers.length ? CF.allPayers : CF.payers, p => ({ v: p, t: p }));
}

function cfListBase() {
  const year = document.getElementById("cfYear")?.value || "";
  const ym = document.getElementById("cfYm")?.value || "";
  const proj = document.getElementById("cfProj")?.value || "";
  const subj = document.getElementById("cfSubj")?.value || "";
  const chan = document.getElementById("cfChan")?.value || "";
  const vouch = document.getElementById("cfVouch")?.value || "";
  const payer = document.getElementById("cfPayer")?.value || "";
  const hasAtt = document.getElementById("cfHasAtt")?.value || "";
  const q = (document.getElementById("cfQ")?.value || "").trim().toLowerCase();
  const drillProjName = CF.drillProjName || "";
  const drillSubjName = CF.drillSubjName || "";
  return CF.items.filter(it => {
    if (ym && it.ym !== ym) return false;
    if (!ym && year && !String(it.ym || "").startsWith(year)) return false;
    if (proj && it.project_code !== proj) return false;
    if (drillProjName && (it.project_name || "") !== drillProjName) return false;
    if (subj && !cfMatchesSubjFilter(it, subj)) return false;
    if (drillSubjName && (it.subject_name || "") !== drillSubjName) return false;
    if (chan && it.channel !== chan) return false;
    if (vouch && it.voucher !== vouch) return false;
    if (payer && it.payer !== payer) return false;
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
  const rows = CF.txnType ? base.filter(it => it.txn_type === CF.txnType) : base.slice();
  const dir = CF.sortDir === "asc" ? 1 : -1;
  if (CF.sortBy === "amount") {
    rows.sort((a, b) => {
      const diff = (Number(a.amount || 0) - Number(b.amount || 0)) * dir;
      if (Math.abs(diff) > 0.0001) return diff;
      const dt = String(b.date || "").localeCompare(String(a.date || ""));
      return dt !== 0 ? dt : (Number(b.seq || 0) - Number(a.seq || 0));
    });
  } else {
    rows.sort((a, b) => {
      const dt = String(a.date || "").localeCompare(String(b.date || "")) * dir;
      if (dt !== 0) return dt;
      return (Number(a.seq || 0) - Number(b.seq || 0)) * dir;
    });
  }
  return rows;
}

function syncCfSortHeaders() {
  document.querySelectorAll("#v-cashflow .cf-sort-th[data-cf-sort]").forEach(th => {
    const col = th.dataset.cfSort;
    const isOn = CF.sortBy === col;
    th.classList.toggle("on", isOn);
    const ic = th.querySelector(".cf-sort-ic");
    if (ic) ic.textContent = isOn ? (CF.sortDir === "asc" ? "▲" : "▼") : "⇅";
  });
}

function cfSumSourceItems() {
  const year = document.getElementById("cfSumYear")?.value || "";
  const ym = document.getElementById("cfSumYm")?.value || "";
  const proj = document.getElementById("cfSumProj")?.value || "";
  const subj = document.getElementById("cfSumSubj")?.value || "";
  return CF.items.filter(it => {
    if (ym && it.ym !== ym) return false;
    if (!ym && year && !String(it.ym || "").startsWith(year)) return false;
    if (proj && it.project_code !== proj) return false;
    if (subj && !cfMatchesSubjFilter(it, subj)) return false;
    return true;
  });
}

function _buildCfKpiCardsHtml(rows) {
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
  return (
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
    })
  );
}

function renderCfKpis() {
  const el = document.getElementById("cfKpis");
  if (!el) return;
  el.innerHTML = _buildCfKpiCardsHtml(cfListFiltered());
}

function renderCfSumKpis() {
  const el = document.getElementById("cfSumKpis");
  if (!el) return;
  el.innerHTML = _buildCfKpiCardsHtml(cfSumSourceItems());
}

function renderCfSnapFilterBar() {
  const bar = document.getElementById("cfSnapFilterBar");
  if (!bar) return;
  const pName = CF.drillProjName || "";
  const sName = CF.drillSubjName || "";
  if (!pName && !sName) {
    bar.style.display = "none";
    bar.innerHTML = "";
    return;
  }
  const curProj = document.getElementById("cfProj")?.value || "";
  const curSubj = cfParseSubjFilterVal(document.getElementById("cfSubj")?.value || "").code;
  const activeProjObj = curProj ? CF.projects.find(p => p.code === curProj) : null;
  const parts = [];
  if (pName) {
    const renamedNote = activeProjObj && activeProjObj.name && activeProjObj.name !== pName
      ? `（現行主檔名稱：${esc(activeProjObj.name)}）`
      : "";
    parts.push(`項目名稱快照「<b>${esc(curProj ? `${curProj} ${pName}` : pName)}</b>」${renamedNote}`);
  }
  if (sName) {
    parts.push(`科目名稱快照「<b>${esc(curSubj ? `${curSubj} ${sName}` : sName)}</b>」`);
  }
  bar.style.display = "flex";
  bar.innerHTML = `<span>📌 目前正以歷史快照名稱篩選：${parts.join(" · ")}</span>
    <button type="button" class="btn sm" id="cfClearSnapFilter">清除名稱篩選 ×</button>`;
  document.getElementById("cfClearSnapFilter")?.addEventListener("click", () => {
    CF.drillProjName = "";
    CF.drillSubjName = "";
    CF.listPage = 0;
    renderCashflow();
  });
}

function renderCfList() {
  renderCfSnapFilterBar();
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
  syncCfSortHeaders();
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
        const dateYm = String(it.date || "").replace(/[^0-9]/g, "").slice(0, 6);
        const crossYmHtml = (it.ym && dateYm && it.ym !== dateYm)
          ? `<div><span class="cf-ym-sub" title="實際付款日與歸屬帳期不同">歸屬 ${esc(ymDisp)}</span></div>`
          : "";
        const amtColor = it.txn_type === "收入" ? "var(--green-ink)" : "var(--red-ink)";
        const amtSign = it.txn_type === "收入" ? "+" : "-";
        return `<tr data-cf-row="${esc(it.record_id)}" style="cursor:pointer">
          <td class="mono" style="white-space:nowrap"><div>${esc(it.date)}</div>${crossYmHtml}</td>
          <td style="white-space:nowrap"><span class="tag p" title="${esc(it.project_label || it.project_code)}">${esc(it.project_code)}</span> <b>${esc(it.subject_code)}</b> <span style="color:var(--ink2)">${esc(it.subject_name)}</span></td>
          <td class="cf-col-sum"><div class="cf-clamp2" title="${esc(it.summary || "")}">${esc(it.summary || "—")}</div></td>
          <td style="white-space:nowrap">${cfVoucherTag(it.voucher)}${attHtml}</td>
          <td style="white-space:nowrap">${cfTypeTag(it.txn_type)}</td>
          <td class="num mono" style="white-space:nowrap;color:${amtColor};font-weight:700">${amtSign}${cfFmt(it.amount, false)}${fxHint}</td>
          <td style="white-space:nowrap">${esc(it.channel || "—")}</td>
          <td><div class="cf-ell1" title="${esc(it.vendor || "")}">${esc(it.vendor || "—")}</div></td>
          <td style="white-space:nowrap">${esc(it.payer || "—")}</td>
          <td class="cf-col-note" style="color:var(--ink2);font-size:12.5px"><div class="cf-clamp2" title="${esc(it.note || "")}">${esc(it.note || "—")}</div></td>
          <td class="cf-col-act">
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

function syncCfSumTabPanes() {
  const cur = CF.sumTab || "month";
  document.querySelectorAll("#cfSumTabs [data-cf-stab]").forEach(b => {
    b.classList.toggle("on", b.dataset.cfStab === cur);
  });
  const pm = document.getElementById("cfSumPaneMonth");
  const pp = document.getElementById("cfSumPaneProj");
  const ps = document.getElementById("cfSumPaneSubj");
  if (pm) pm.style.display = cur === "month" ? "" : "none";
  if (pp) pp.style.display = cur === "project" ? "" : "none";
  if (ps) ps.style.display = cur === "subject" ? "" : "none";
}

function cfBuildSummaryData(opts = {}) {
  const year = opts.year !== undefined ? opts.year : (document.getElementById("cfSumYear")?.value || "");
  const ym = opts.ym !== undefined ? opts.ym : (document.getElementById("cfSumYm")?.value || "");
  const proj = opts.proj !== undefined ? opts.proj : (document.getElementById("cfSumProj")?.value || "");
  const subj = opts.subj !== undefined ? opts.subj : (document.getElementById("cfSumSubj")?.value || "");
  const qRaw = opts.q !== undefined ? opts.q : (document.getElementById("cfSumQ")?.value || "");
  const q = String(qRaw || "").trim().toLowerCase();
  const onlyNonZero = opts.onlyNonZero !== undefined ? !!opts.onlyNonZero : !!document.getElementById("cfSumNonZero")?.checked;
  const applyViewFilters = opts.applyViewFilters !== false;
  const srcList = Array.isArray(opts.items) ? opts.items : CF.items;
  const activeProjs = Array.isArray(opts.projects) ? opts.projects : CF.projects;
  const activeSubjs = Array.isArray(opts.subjects) ? opts.subjects : CF.subjects;

  const subjFilter = cfParseSubjFilterVal(subj);
  const items = srcList.filter(it => {
    if (ym && it.ym !== ym) return false;
    if (!ym && year && !String(it.ym || "").startsWith(year)) return false;
    if (proj && it.project_code !== proj) return false;
    if (subj && !cfMatchesSubjFilter(it, subj)) return false;
    return true;
  });

  // 1. 按月收支統計表（以整數分累加避免浮點誤差）
  const mAgg = new Map();
  items.forEach(it => {
    const m = it.ym || "未分類";
    if (!mAgg.has(m)) mAgg.set(m, { ym: m, incCents: 0, expCents: 0, n: 0 });
    const o = mAgg.get(m);
    const c = cfToCents(it.amount);
    o.n++;
    if (it.txn_type === "收入") o.incCents += c;
    else o.expCents += c;
  });
  const monthRows = [...mAgg.values()]
    .sort((a, b) => b.ym.localeCompare(a.ym))
    .map(o => ({
      ym: o.ym,
      incCents: o.incCents,
      expCents: o.expCents,
      inc: o.incCents / 100,
      exp: o.expCents / 100,
      netCents: o.incCents - o.expCents,
      net: (o.incCents - o.expCents) / 100,
      n: o.n,
    }));

  // 2. 營業項目結餘表（先依流水入帳快照 (code, name) 聚合，主檔僅補無發生額列，避免主檔改名覆寫已入帳歷史名稱）
  const projAgg = new Map();
  const projSortMap = new Map();
  const projMasterNameMap = new Map();
  activeProjs.forEach(p => {
    projSortMap.set(p.code, Number(p.sort_order ?? 100));
    projMasterNameMap.set(p.code, p.name || "");
  });
  items.forEach(it => {
    const c = it.project_code || "未分類";
    const pname = String(it.project_name || "").trim() || projMasterNameMap.get(c) || "";
    const pk = `${c}\x1f${pname}`;
    if (!projAgg.has(pk)) {
      projAgg.set(pk, {
        code: c, name: pname, label: pname ? `${c}${pname}` : c,
        incCents: 0, expCents: 0, n: 0, sort: projSortMap.has(c) ? projSortMap.get(c) : 999999,
      });
    }
    const o = projAgg.get(pk);
    const cents = cfToCents(it.amount);
    o.n++;
    if (it.txn_type === "收入") o.incCents += cents;
    else o.expCents += cents;
  });
  activeProjs.forEach(p => {
    if (proj && p.code !== proj) return;
    if (subjFilter.proj && p.code !== subjFilter.proj) return;
    const pname = p.name || "";
    const pk = `${p.code}\x1f${pname}`;
    if (!projAgg.has(pk)) {
      projAgg.set(pk, {
        code: p.code, name: pname, label: p.label || (pname ? `${p.code}${pname}` : p.code),
        incCents: 0, expCents: 0, n: 0, sort: Number(p.sort_order ?? 100),
      });
    }
  });
  const projRows = [...projAgg.values()]
    .filter(o => !applyViewFilters || ((!onlyNonZero || o.n > 0) && (!q || `${o.code} ${o.name} ${o.label}`.toLowerCase().includes(q))))
    .sort((a, b) => (a.sort - b.sort) || a.code.localeCompare(b.code) || a.name.localeCompare(b.name))
    .map(o => ({
      code: o.code, name: o.name, label: o.label,
      incCents: o.incCents, expCents: o.expCents,
      inc: o.incCents / 100, exp: o.expCents / 100,
      balCents: o.incCents - o.expCents, bal: (o.incCents - o.expCents) / 100,
      n: o.n,
    }));

  // 3. 會計科目彙總表（先依流水快照 (project_code, project_name, subject_code, subject_name) 聚合，主檔僅補無發生額列）
  const subjAgg = new Map();
  const subjSortMap = new Map();
  activeSubjs.forEach(s => {
    subjSortMap.set(`${s.project_code || ""}\x1f${s.code || ""}\x1f${s.name || ""}`, Number(s.sort_order ?? 100));
  });
  items.forEach(it => {
    const pc = it.project_code || "未分類";
    const pname = String(it.project_name || "").trim() || projMasterNameMap.get(pc) || "";
    const plabel = pname ? `${pc}${pname}` : pc;
    const sc = it.subject_code || "未分類";
    const sn = it.subject_name || "";
    const sk = `${pc}\x1f${pname}\x1f${sc}\x1f${sn}`;
    if (!subjAgg.has(sk)) {
      const sortKey = `${pc}\x1f${sc}\x1f${sn}`;
      subjAgg.set(sk, {
        code: sc, name: sn,
        project_code: pc,
        project_name: pname,
        project_label: plabel,
        subject_record_id: it.subject_record_id || "",
        incCents: 0, expCents: 0, n: 0,
        sort: subjSortMap.has(sortKey) ? subjSortMap.get(sortKey) : 999999,
      });
    }
    const o = subjAgg.get(sk);
    const cents = cfToCents(it.amount);
    o.n++;
    if (it.txn_type === "收入") o.incCents += cents;
    else o.expCents += cents;
  });
  activeSubjs.forEach(s => {
    if (proj && s.project_code !== proj) return;
    if (subjFilter.proj && s.project_code !== subjFilter.proj) return;
    if (subjFilter.code && s.code !== subjFilter.code) return;
    const pc = s.project_code || "";
    const pname = s.project_name || projMasterNameMap.get(pc) || "";
    const plabel = pname ? `${pc}${pname}` : pc;
    const sk = `${pc}\x1f${pname}\x1f${s.code || ""}\x1f${s.name || ""}`;
    if (!subjAgg.has(sk)) {
      subjAgg.set(sk, {
        code: s.code, name: s.name || "",
        project_code: pc,
        project_name: pname,
        project_label: plabel,
        subject_record_id: s.record_id || "",
        incCents: 0, expCents: 0, n: 0, sort: Number(s.sort_order ?? 100),
      });
    }
  });
  const subjRows = [...subjAgg.values()]
    .filter(o => !applyViewFilters || ((!onlyNonZero || o.n > 0) && (!q || `${o.code} ${o.name} ${o.project_code} ${o.project_label}`.toLowerCase().includes(q))))
    .sort((a, b) => (a.sort - b.sort) || a.code.localeCompare(b.code) || a.project_code.localeCompare(b.project_code) || a.project_name.localeCompare(b.project_name) || a.name.localeCompare(b.name))
    .map(o => ({
      code: o.code, name: o.name,
      project_code: o.project_code, project_name: o.project_name, project_label: o.project_label,
      subject_record_id: o.subject_record_id,
      incCents: o.incCents, expCents: o.expCents,
      inc: o.incCents / 100, exp: o.expCents / 100,
      balCents: o.incCents - o.expCents, bal: (o.incCents - o.expCents) / 100,
      n: o.n,
    }));

  const scopeParts = [];
  if (ym) scopeParts.push(`${ym.slice(0, 4)}-${ym.slice(4)}`);
  else if (year) scopeParts.push(`${year} 年`);
  else scopeParts.push("全部期間");
  if (proj) scopeParts.push(`項目 ${proj}`);
  if (subjFilter.code) scopeParts.push(subjFilter.proj ? `科目 ${subjFilter.proj}/${subjFilter.code}` : `科目 ${subjFilter.code}`);
  if (applyViewFilters && q) scopeParts.push(`關鍵字「${String(qRaw).trim()}」`);

  return {
    year, ym, proj, subj, q: String(qRaw || "").trim(), onlyNonZero, applyViewFilters,
    scopeLabel: scopeParts.join(" · "),
    items, monthRows, projRows, subjRows,
  };
}

function renderCfSummary() {
  syncCfSumTabPanes();
  renderCfSumKpis();
  const data = cfBuildSummaryData({ applyViewFilters: true });
  const { items, monthRows: mRows, projRows, subjRows } = data;

  const found = document.getElementById("cfSumFound");
  if (found) found.textContent = `${data.scopeLabel} · 共 ${items.length} 筆`;
  const sumCnt = document.getElementById("cfSumCount");
  if (sumCnt) sumCnt.textContent = `${items.length} 筆統計中`;

  // 1. 按月收支統計表
  const tbM = document.getElementById("tbCfMonthSum");
  const emM = document.getElementById("emCfMonthSum");
  if (tbM) {
    if (!mRows.length) {
      tbM.innerHTML = "";
      if (emM) emM.style.display = "block";
    } else {
      if (emM) emM.style.display = "none";
      let tIncC = 0, tExpC = 0, tN = 0;
      const bodyHtml = mRows.map(o => {
        tIncC += o.incCents; tExpC += o.expCents; tN += o.n;
        const lbl = o.ym.length === 6 ? `${o.ym.slice(0, 4)}-${o.ym.slice(4)}` : o.ym;
        return `<tr data-cf-drill-ym="${esc(o.ym)}" style="cursor:pointer">
          <td class="mono"><b>${esc(lbl)}</b></td>
          <td class="num mono" style="color:var(--green-ink)">${cfFmt(o.inc)}</td>
          <td class="num mono" style="color:var(--red-ink)">${cfFmt(o.exp)}</td>
          <td class="num mono">${cfFmtSigned(o.net)}</td>
          <td class="num">${o.n}</td>
          <td><button type="button" class="btn sm" data-cf-drill-ym="${esc(o.ym)}">看明細</button></td>
        </tr>`;
      }).join("");
      const totHtml = `<tr style="background:#FAF9FF;font-weight:700">
        <td>合計（${mRows.length} 個月）</td>
        <td class="num mono" style="color:var(--green-ink)">${cfFmt(tIncC / 100, false)}</td>
        <td class="num mono" style="color:var(--red-ink)">${cfFmt(tExpC / 100, false)}</td>
        <td class="num mono">${cfFmtSigned((tIncC - tExpC) / 100)}</td>
        <td class="num">${tN}</td>
        <td></td>
      </tr>`;
      tbM.innerHTML = bodyHtml + totHtml;
    }
  }

  // 2. 營業項目結餘表
  const tbP = document.getElementById("tbCfProjSum");
  const emP = document.getElementById("emCfProjSum");
  if (tbP) {
    if (!projRows.length) {
      tbP.innerHTML = "";
      if (emP) emP.style.display = "block";
    } else {
      if (emP) emP.style.display = "none";
      let tIncC = 0, tExpC = 0, tN = 0;
      const bodyHtml = projRows.map(o => {
        tIncC += o.incCents; tExpC += o.expCents; tN += o.n;
        return `<tr data-cf-drill-proj="${esc(o.code)}" data-cf-drill-proj-name="${esc(o.name)}" style="cursor:pointer">
          <td><span class="tag p">${esc(o.code)}</span></td>
          <td><b>${esc(o.name || o.code)}</b></td>
          <td class="num mono" style="color:var(--green-ink)">${cfFmt(o.inc)}</td>
          <td class="num mono" style="color:var(--red-ink)">${cfFmt(o.exp)}</td>
          <td class="num mono">${cfFmtSigned(o.bal)}</td>
          <td class="num">${o.n}</td>
          <td><button type="button" class="btn sm" data-cf-drill-proj="${esc(o.code)}" data-cf-drill-proj-name="${esc(o.name)}">看明細</button></td>
        </tr>`;
      }).join("");
      const totHtml = `<tr style="background:#FAF9FF;font-weight:700">
        <td colspan="2">總計</td>
        <td class="num mono" style="color:var(--green-ink)">${cfFmt(tIncC / 100, false)}</td>
        <td class="num mono" style="color:var(--red-ink)">${cfFmt(tExpC / 100, false)}</td>
        <td class="num mono">${cfFmtSigned((tIncC - tExpC) / 100)}</td>
        <td class="num">${tN}</td>
        <td></td>
      </tr>`;
      tbP.innerHTML = bodyHtml + totHtml;
    }
  }

  // 3. 會計科目彙總表
  const tbS = document.getElementById("tbCfSubjSum");
  const emS = document.getElementById("emCfSubjSum");
  if (tbS) {
    if (!subjRows.length) {
      tbS.innerHTML = "";
      if (emS) emS.style.display = "block";
    } else {
      if (emS) emS.style.display = "none";
      let tIncC = 0, tExpC = 0, tN = 0;
      const bodyHtml = subjRows.map(o => {
        tIncC += o.incCents; tExpC += o.expCents; tN += o.n;
        return `<tr data-cf-drill-subj="${esc(o.code)}" data-cf-drill-proj="${esc(o.project_code)}" data-cf-drill-proj-name="${esc(o.project_name)}" data-cf-drill-subj-name="${esc(o.name)}" style="cursor:pointer">
          <td class="mono"><b>${esc(o.code)}</b></td>
          <td>${esc(o.name)}</td>
          <td><span class="tag n">${esc(o.project_label || o.project_code)}</span></td>
          <td class="num mono" style="color:var(--green-ink)">${cfFmt(o.inc)}</td>
          <td class="num mono" style="color:var(--red-ink)">${cfFmt(o.exp)}</td>
          <td class="num mono">${cfFmtSigned(o.bal)}</td>
          <td class="num">${o.n}</td>
          <td><button type="button" class="btn sm" data-cf-drill-subj="${esc(o.code)}" data-cf-drill-proj="${esc(o.project_code)}" data-cf-drill-proj-name="${esc(o.project_name)}" data-cf-drill-subj-name="${esc(o.name)}">看明細</button></td>
        </tr>`;
      }).join("");
      const totHtml = `<tr style="background:#FAF9FF;font-weight:700">
        <td colspan="3">合計</td>
        <td class="num mono" style="color:var(--green-ink)">${cfFmt(tIncC / 100, false)}</td>
        <td class="num mono" style="color:var(--red-ink)">${cfFmt(tExpC / 100, false)}</td>
        <td class="num mono">${cfFmtSigned((tIncC - tExpC) / 100)}</td>
        <td class="num">${tN}</td>
        <td></td>
      </tr>`;
      tbS.innerHTML = bodyHtml + totHtml;
    }
  }
}

function renderCfLegacyNotice() {
  const n = Number(CF.legacyExpenseCount || 0);
  ["cfLegacyNotice", "cfSumLegacyNotice"].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    if (n > 0) {
      el.style.display = "flex";
      el.innerHTML = `<span>📌 此帳套尚保留 <b>${n}</b> 筆舊版「17 雜支帳本」歷史紀錄（不併入新版收支明細與彙總，原有資料皆完整保存）。</span>
        <button type="button" class="btn sm" onclick="go('legacy-expense')">查閱舊雜支帳本（唯讀） →</button>`;
    } else {
      el.style.display = "none";
      el.innerHTML = "";
    }
  });
}

function renderCashflow() {
  renderCfLegacyNotice();
  renderCfKpis();
  renderCfList();
  if (document.getElementById("v-cf-summary")?.classList.contains("on")) {
    renderCfSummary();
  }
}

async function loadCfSummary(force = false) {
  await loadCashflow(force);
  renderCfSummary();
}

function buildCfSummaryCsvContent(mode = "visible") {
  const isAll = mode === "all";
  const data = isAll
    ? cfBuildSummaryData({ year: "", ym: "", proj: "", subj: "", q: "", onlyNonZero: true, applyViewFilters: false })
    : cfBuildSummaryData({ applyViewFilters: true });
  const hasAny = data.monthRows.length || data.projRows.length || data.subjRows.length;
  if (!hasAny) return { csv: "", filename: "", empty: true, data };
  const escCsv = v => {
    const s = String(v == null ? "" : v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [];
  lines.push(["匯出範圍", isAll ? "全部彙總（新版收支帳本全量）" : `目前可見篩選結果（${data.scopeLabel}）`].map(escCsv).join(","));
  lines.push("");
  // 1. 按月統計
  lines.push("【按月收支統計】");
  lines.push(["歸屬年月", "收入(TWD)", "支出(TWD)", "淨結餘(TWD)", "筆數"].join(","));
  data.monthRows.forEach(o => {
    lines.push([o.ym, cfCentsFixed(o.incCents), cfCentsFixed(o.expCents), cfCentsFixed(o.netCents), o.n].map(escCsv).join(","));
  });

  // 2. 按營業項目
  lines.push("");
  lines.push("【按營業項目彙總】");
  lines.push(["項目代號", "營業項目", "收入(TWD)", "支出(TWD)", "結餘(TWD)", "筆數"].join(","));
  data.projRows.forEach(o => {
    lines.push([o.code, o.name, cfCentsFixed(o.incCents), cfCentsFixed(o.expCents), cfCentsFixed(o.balCents), o.n].map(escCsv).join(","));
  });

  // 3. 按會計科目
  lines.push("");
  lines.push("【按會計科目彙總】");
  lines.push(["科目代碼", "會計科目", "項目代號", "歸屬項目名稱", "收入(TWD)", "支出(TWD)", "淨額(TWD)", "筆數"].join(","));
  data.subjRows.forEach(o => {
    lines.push([o.code, o.name, o.project_code, o.project_name || "", cfCentsFixed(o.incCents), cfCentsFixed(o.expCents), cfCentsFixed(o.balCents), o.n].map(escCsv).join(","));
  });

  const tag = isAll ? "全部" : (data.ym || data.year || "篩選");
  return {
    csv: "\uFEFF" + lines.join("\r\n"),
    filename: `收支彙總_${tag}_${cfToday()}.csv`,
    empty: false,
    data,
  };
}

function exportCfSummaryCsv(mode = "visible") {
  const res = buildCfSummaryCsvContent(mode);
  if (res.empty) { toast("目前篩選條件沒有可匯出的彙總資料", true); return; }
  const blob = new Blob([res.csv], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = res.filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

async function loadCashflow(force = false) {
  if (CF.loaded && !force) { renderCashflow(); return; }
  const seq = ++_cfReqSeq;
  const sub = document.getElementById("cfSub");
  const sumSub = document.getElementById("cfSumSub");
  if (sub) sub.textContent = "載入中…";
  if (sumSub) sumSub.textContent = "載入中…";
  try {
    const res = await fetch(`${API_BASE}/api/cashflow${force ? "?force=1" : ""}`, { cache: "no-store" });
    const d = await res.json();
    if (seq !== _cfReqSeq) return;
    if (!d.ok) throw Error(d.error || "載入收支明細失敗");
    CF.items = d.items || [];
    CF.projects = d.projects || [];
    CF.allProjects = d.all_projects || CF.projects;
    CF.subjects = d.subjects || [];
    CF.allSubjects = d.all_subjects || CF.subjects;
    CF.yms = d.yms || [];
    CF.vendors = d.vendors || [];
    CF.payers = d.payers || [];
    CF.allPayers = d.all_payers || CF.payers;
    if (Array.isArray(d.channels) && d.channels.length) CF.channels = d.channels;
    CF.allChannels = d.all_channels || CF.channels;
    if (Array.isArray(d.vouchers) && d.vouchers.length) CF.vouchers = d.vouchers;
    CF.allVouchers = d.all_vouchers || CF.vouchers;
    if (d.options) CF.options = d.options;
    CF.legacyExpenseCount = Number(d.legacy_expense_count || 0);
    CF.loaded = true;
    const cnt = document.getElementById("cfCount");
    if (cnt) cnt.textContent = `${CF.items.length} 筆明細`;
    if (sub) sub.textContent = `共 ${CF.items.length} 筆 · 更新於 ${d.ts || ""}`;
    if (sumSub) sumSub.textContent = `更新於 ${d.ts || ""} · 點擊列可帶完整篩選條件下鑽至收支明細`;
    fillCfFilters();
    renderCashflow();
  } catch (e) {
    if (seq !== _cfReqSeq) return;
    if (sub) sub.textContent = `載入失敗：${e.message}`;
    if (sumSub) sumSub.textContent = `載入失敗：${e.message}`;
    toast(e.message, true);
  }
}

function cfDrillToList({ year = "", ym = "", proj = "", projName = "", subj = "", subjName = "", chan = "" }) {
  CF.txnType = "";
  CF.listPage = 0;
  CF.drillProjName = projName || "";
  CF.drillSubjName = subjName || "";
  const parsedSubj = cfParseSubjFilterVal(subj);
  let finalProj = proj || parsedSubj.proj;
  const finalSubjCode = parsedSubj.code;
  if (!finalProj && finalSubjCode) {
    const matches = _allCfSubjectsForFilter().filter(s => s.code === finalSubjCode);
    if (matches.length === 1) finalProj = matches[0].project_code || "";
  }
  const finalYear = (ym && ym.length === 6) ? ym.slice(0, 4) : (year || "");
  const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  setVal("cfYear", finalYear);
  fillCfYmFilter(finalYear, ym || "");
  setVal("cfProj", finalProj);
  fillCfSubjFilter(finalProj, finalProj ? finalSubjCode : (subj || ""));
  setVal("cfChan", chan);
  setVal("cfVouch", "");
  setVal("cfPayer", "");
  setVal("cfHasAtt", "");
  setVal("cfQ", "");
  go("cashflow");
  renderCashflow();
}

/* ==================== 新增／編輯收支抽屜（三層防呆 ＋ 憑證圖片上傳） ==================== */
const CF_EXP_KW_RE = /(租金|房租|月租|電費|水費|網路費|市話|電話費|郵資|運費|工費|檢修|維修|薪資|人事|所得稅|營業稅|稅金|滯納金|儲值|叫貨|進貨|紙箱|耗材|裝潢|裝修|退款|補發|採購|包材|快遞|燃料費|購買|支付)/;
const CF_INC_KW_RE = /(營收|貨款收入|營業收入|收入|收款|進帳|入帳|收回|客戶付款|客人付款|業績)/;

function cfSubjectAllowsType(subj, txnType) {
  if (!subj) return true;
  const sc = String(subj.txn_scope || "both").toLowerCase();
  if (sc === "expense") return txnType === "支出";
  if (sc === "income") return txnType === "收入";
  return true;
}

function cfDetectKeywordMismatch(summary, txnType) {
  const s = String(summary || "").trim();
  if (!s) return null;
  if (txnType === "收入") {
    // 若摘要同時明確寫了收入類關鍵字則不誤報
    if (CF_INC_KW_RE.test(s)) return null;
    const m = CF_EXP_KW_RE.exec(s);
    if (m) return { keyword: m[1], expected: "支出" };
  } else if (txnType === "支出") {
    if (CF_EXP_KW_RE.test(s)) return null;
    const m = CF_INC_KW_RE.exec(s);
    if (m) return { keyword: m[1], expected: "收入" };
  }
  return null;
}

function cfFindDuplicateEntries({ date, subject_code, txn_type, amount, excludeId = "" }) {
  const amtNum = Number(amount);
  if (!date || !subject_code || !txn_type || !Number.isFinite(amtNum) || amtNum <= 0) return [];
  return CF.items.filter(it => {
    if (excludeId && it.record_id === excludeId) return false;
    if (it.date !== date) return false;
    if (it.subject_code !== subject_code) return false;
    if (it.txn_type !== txn_type) return false;
    return Math.abs(Number(it.amount || 0) - amtNum) < 0.005;
  });
}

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

async function openCfEntryForm(recordId = "", defaultType = "支出") {
  if (!CF.loaded) await loadCashflow(false);
  const existing = recordId ? CF.items.find(x => x.record_id === recordId) : null;
  if (recordId && !existing) { toast("找不到該筆收支紀錄", true); return; }

  const isEdit = !!existing;
  const initDate = existing ? existing.date : cfToday();
  const initYm = existing ? existing.ym : (document.getElementById("cfYm")?.value || cfYmOfDate(initDate));
  const initType = existing ? existing.txn_type : (defaultType === "收入" ? "收入" : "支出");
  const initProjCode = existing ? (existing.project_code || "") : (document.getElementById("cfProj")?.value || "");
  const initSubj = existing ? existing.subject_code : "";
  const initVoucher = existing ? existing.voucher : (CF.vouchers[0] || "無");
  const initChan = existing ? existing.channel : (CF.channels[0] || "零用金");
  const initPayer = existing ? (existing.payer || "") : "";
  const hasFx = !!(existing && existing.orig_cur);

  // 一級：營業項目選項（若編輯的是已停用歷史項目亦保留）
  let projOptsHtml = `<option value="">請先選擇營業項目…</option>`;
  if (existing && initProjCode && !CF.projects.some(p => p.code === initProjCode)) {
    projOptsHtml += `<option value="${esc(initProjCode)}" selected>${esc(existing.project_label || initProjCode)}（已停用歷史項目）</option>`;
  }
  projOptsHtml += CF.projects.map(p =>
    `<option value="${esc(p.code)}"${p.code === initProjCode ? " selected" : ""}>${esc(p.code)} · ${esc(p.name)}</option>`
  ).join("");

  const buildOptSelect = (list, curVal, emptyLabel = null) => {
    let h = emptyLabel !== null ? `<option value="">${esc(emptyLabel)}</option>` : "";
    if (curVal && !list.includes(curVal)) {
      h += `<option value="${esc(curVal)}" selected>${esc(curVal)}（已停用歷史選項）</option>`;
    }
    h += list.map(x => `<option value="${esc(x)}"${x === curVal ? " selected" : ""}>${esc(x)}</option>`).join("");
    return h;
  };
  const chanOptsHtml = buildOptSelect(CF.channels, initChan, null);
  const vouchOptsHtml = buildOptSelect(CF.vouchers, initVoucher, null);
  const payerOptsHtml = buildOptSelect(CF.payers, initPayer, "未指定");

  const vendorDatalist = `<datalist id="cfVendorDl">${CF.vendors.map(v => `<option value="${esc(v)}">`).join("")}</datalist>`;

  const html = `
    <div style="display:grid;gap:14px">
      <div class="cf-mode-banner ${initType === "收入" ? "is-inc" : "is-exp"}" id="cfModeBanner">
        <span id="cfModeBannerTitle">${initType === "收入" ? "＋ 正在登記「收入」" : "－ 正在登記「支出」"}</span>
        <small id="cfModeBannerSub">${initType === "收入" ? "僅顯示可用於收入的會計科目" : "僅顯示可用於支出的會計科目"}</small>
      </div>

      <div>
        <label style="display:flex;align-items:center;font-size:12.5px;font-weight:600;color:var(--ink2);margin-bottom:6px">
          <span>收／支類型 *</span>
          <span id="cfScopeLockTip" class="cf-scope-lock-tip" style="display:none"></span>
        </label>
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
          <label>歸屬年月 (YYYYMM，留空依日期推導)</label>
          <input id="cfFYm" value="${esc(initYm)}" placeholder="例：202611 或 2026-11" maxlength="7">
        </div>
        <div>
          <label>一級 · 營業項目 *</label>
          <select id="cfFProj">${projOptsHtml}</select>
        </div>
        <div>
          <label>二級 · 會計科目 *</label>
          <select id="cfFSubj"><option value="">請先選擇營業項目</option></select>
        </div>
        <div style="grid-column:1 / -1">
          <label>摘要</label>
          <input id="cfFSummary" value="${esc(existing?.summary || "")}" placeholder="例：西平100號租金、郵資、電費…" maxlength="300">
        </div>
        <div style="grid-column:1 / -1">
          <div class="cf-kw-warn" id="cfKwWarn"></div>
          <div class="cf-kw-warn" id="cfDupWarn" style="margin-top:6px"></div>
        </div>
        <div>
          <label id="cfFAmtLbl">${initType === "收入" ? "＋ 收入金額 (TWD) *" : "－ 支出金額 (TWD) *"}</label>
          <input type="number" step="0.01" min="0.01" id="cfFAmt" class="${initType === "收入" ? "cf-amt-inc" : "cf-amt-exp"}" value="${existing ? esc(String(existing.amount)) : ""}" placeholder="請輸入金額">
        </div>
        <div>
          <label>金流（付款方式）*</label>
          <select id="cfFChan">${chanOptsHtml}</select>
        </div>
        <div>
          <label>憑證類型</label>
          <select id="cfFVouch">${vouchOptsHtml}</select>
        </div>
        <div>
          <label>支付人</label>
          <select id="cfFPayer">${payerOptsHtml}</select>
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
        <div class="cf-fx-hint" id="cfFxHint" style="display:none"></div>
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
      ${vendorDatalist}
    </div>`;

  let curType = initType;
  let savedAtts = existing ? [...(existing.attachments || [])] : [];
  let queuedFiles = []; // { id, file, name, url, isImage }
  // V04-01：追蹤使用者最後明確選擇的項目／科目，避免來回切換收支方向時誤將程式重建選單視同主動改選
  let userPickedSubject = false;
  let lastUserSubj = {
    histOwn: isEdit,
    code: initSubj,
    srid: existing?.subject_record_id || "",
  };
  // 明確追蹤台幣金額來源："empty" | "auto_fx" | "manual"，避免清空外幣欄位後殘留舊自動換算值
  let amtSource = (() => {
    if (!existing) return "empty";
    if (existing.orig_cur && existing.orig_amt != null && existing.fx_rate != null) {
      const autoStr = cfCalcFxTwd(String(existing.orig_amt), String(existing.fx_rate));
      if (autoStr && Math.abs(Number(existing.amount || 0) - Number(autoStr)) < 0.005) {
        return "auto_fx";
      }
      return "manual";
    }
    return "manual";
  })();
  let createReqId = isEdit ? "" : _cfNewReqId();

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
    isEdit ? "編輯收支紀錄" : (initType === "收入" ? "新增收入紀錄" : "新增支出紀錄"),
    isEdit ? `${existing.ym} · ${existing.subject_label}` : "寫入收支明細並支援上傳憑證圖片／PDF",
    html,
    async () => {
      const ymInputEl = document.getElementById("cfFYm");
      const rawYm = (ymInputEl?.value || "").trim();
      const parsedYm = cfParseStrictYm(rawYm);
      if (parsedYm === null) {
        toast("歸屬年月格式錯誤，請輸入有效的 YYYYMM 或 YYYY-MM（例：202611），或留空依日期推導", true);
        ymInputEl?.focus();
        return false;
      }
      const pickedProjCode = (document.getElementById("cfFProj")?.value || "").trim();
      const subjSelectEl = document.getElementById("cfFSubj");
      const selSubjOpt = subjSelectEl?.options?.[subjSelectEl.selectedIndex] || null;
      const selSubjRid = (selSubjOpt?.dataset?.srid || "").trim();
      const selSubjCode = (selSubjOpt?.dataset?.code || subjSelectEl?.value || "").trim();
      const selSubjName = (selSubjOpt?.dataset?.sname || "").trim();
      const isHistOwnOpt = selSubjOpt?.dataset?.histOwn === "1";

      const payload = {
        date: (document.getElementById("cfFDate")?.value || "").trim(),
        ym: parsedYm,
        project_code: pickedProjCode,
        subject_code: selSubjCode === "__cf_hist__" ? "" : selSubjCode,
        subject_record_id: selSubjRid,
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
      if (!pickedProjCode) { toast("請先選擇一級營業項目", true); return false; }
      if (!payload.subject_code) { toast("請選擇二級會計科目", true); return false; }

      // R2：嚴格檢查外幣欄位完整性與台幣金額來源，禁止將失效的舊自動換算值改送 manual 入帳
      if (payload.orig_cur) {
        if (payload.orig_amt && !payload.fx_rate) {
          toast("填寫外幣原幣金額時，請一併填寫匯率", true);
          return false;
        }
        if (!payload.orig_amt && payload.fx_rate) {
          toast("填寫外幣匯率時，請一併填寫原幣金額（或清空匯率／停用外幣）", true);
          return false;
        }
        if (!payload.orig_amt && !payload.fx_rate && amtSource !== "manual") {
          toast("已選擇外幣幣別，請填寫原幣金額與匯率，或將原幣幣別改為「不啟用」", true);
          return false;
        }
      }

      const fxAutoStr = (payload.orig_cur && payload.orig_amt && payload.fx_rate)
        ? cfCalcFxTwd(payload.orig_amt, payload.fx_rate)
        : "";
      if (amtSource === "auto_fx" && !fxAutoStr) {
        toast("外幣自動換算尚未完成，請補填原幣金額與匯率，或手動輸入台幣金額", true);
        return false;
      }
      const useAutoFx = !!(fxAutoStr && amtSource !== "manual");
      payload.amount_mode = useAutoFx ? "auto_fx" : "manual";
      if (useAutoFx) {
        payload.amount = fxAutoStr;
      }
      if (!payload.amount) {
        toast("請輸入金額", true); return false;
      }

      if (isEdit) {
        // V03-01：明確區分「保留原歷史選項」與「改選現行科目（含同代碼改名／停用重用／補齊舊紀錄科目 ID）」
        const exactSameActiveSnap = !isHistOwnOpt && (
          existing.project_code === pickedProjCode
          && existing.subject_code === payload.subject_code
          && (existing.subject_name || "") === selSubjName
          && (!existing.subject_record_id || existing.subject_record_id === selSubjRid)
        );
        payload.keep_subject_snapshot = !!(isHistOwnOpt || exactSameActiveSnap);
      } else {
        if (!createReqId) createReqId = _cfNewReqId();
        payload.client_request_id = createReqId;
      }

      // 第 1 層前端檢查：科目限定收支屬性
      const pickedSubj = selSubjRid
        ? CF.subjects.find(s => s.record_id === selSubjRid)
        : CF.subjects.find(s => s.code === payload.subject_code && s.project_code === pickedProjCode);
      const isUnchangedHist = isEdit && payload.keep_subject_snapshot && existing.txn_type === curType;
      if (pickedSubj && !isUnchangedHist && !cfSubjectAllowsType(pickedSubj, curType)) {
        toast(`會計科目「${pickedSubj.label}」限定為「${pickedSubj.txn_scope_label}」，不可記為「${curType}」`, true);
        return false;
      }

      // 第 3 層防呆：摘要關鍵字與收支類型相反時二次確認
      const mismatch = cfDetectKeywordMismatch(payload.summary, curType);
      if (mismatch) {
        const ok = await uiConfirm({
          title: "確認收支類型是否正確",
          msg: `摘要「${payload.summary}」包含常見「${mismatch.expected}」關鍵字（${mismatch.keyword}），但目前選擇的收支類型為「${curType}」。\n\n確定要以「${curType}」儲存嗎？`,
          okText: `確認以「${curType}」儲存`,
          icon: "⚠",
        });
        if (!ok) return false;
      }

      // 疑似重複入帳防呆（同日期＋同科目＋同收支＋同金額）
      const calcAmt = parseFloat(payload.amount);
      const dups = cfFindDuplicateEntries({
        date: payload.date,
        subject_code: payload.subject_code,
        txn_type: curType,
        amount: calcAmt,
        excludeId: isEdit ? existing.record_id : "",
      });
      if (dups.length) {
        const previewLines = dups.slice(0, 3).map(d =>
          `• ${d.subject_label}｜${d.summary || "（無摘要）"}｜${d.channel}${d.payer ? ` · ${d.payer}` : ""}`
        ).join("\n");
        const moreTxt = dups.length > 3 ? `\n…另有 ${dups.length - 3} 筆相同紀錄` : "";
        const okDup = await uiConfirm({
          title: "疑似重複入帳提醒",
          msg: `${payload.date} 已有 ${dups.length} 筆同科目、同金額（${cfFmt(calcAmt, false)} TWD）的「${curType}」紀錄：\n\n${previewLines}${moreTxt}\n\n確定非重複記帳，仍要儲存嗎？`,
          okText: "確認非重複並儲存",
          icon: "⚠",
        });
        if (!okDup) return false;
      }

      const url = isEdit ? `${API_BASE}/api/cashflow/update` : `${API_BASE}/api/cashflow/create`;
      const body = isEdit
        ? { record_id: existing.record_id, record: payload }
        : { client_request_id: createReqId, record: payload };
      let res;
      try {
        res = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
      } catch (netErr) {
        // 網路錯誤保留原 createReqId，使用者直接重按儲存時可安全冪等重送不重複入帳
        toast(`連線失敗（重試將自動防重複入帳）：${netErr.message}`, true);
        return false;
      }
      const d = await res.json();
      if (!d.ok) {
        if (!isEdit && res.status >= 400 && res.status < 500) {
          createReqId = _cfNewReqId();
        }
        toast(d.error || "儲存失敗", true);
        return false;
      }
      if (!isEdit) createReqId = _cfNewReqId();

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
        toast(isEdit ? "✓ 已更新收支紀錄" : `✓ 已新增${curType}紀錄`);
      }
      _detachCfPasteHandler();
      await loadCashflow(true);
      return true;
    }
  );
  document.getElementById("drawer")?.classList.add("wide");

  // 綁定抽屜內部互動事件（第 1、2、3 層防呆聯動）
  const projEl = document.getElementById("cfFProj");
  const subjEl = document.getElementById("cfFSubj");
  const sumEl = document.getElementById("cfFSummary");
  const kwWarnEl = document.getElementById("cfKwWarn");
  const dupWarnEl = document.getElementById("cfDupWarn");

  function syncDupWarn() {
    if (!dupWarnEl) return;
    const dt = (document.getElementById("cfFDate")?.value || "").trim();
    const selOpt = subjEl?.options?.[subjEl.selectedIndex] || null;
    const sc = (selOpt?.dataset?.code || subjEl?.value || "").trim();
    const amt = parseFloat(document.getElementById("cfFAmt")?.value || "");
    const dups = cfFindDuplicateEntries({
      date: dt,
      subject_code: sc,
      txn_type: curType,
      amount: amt,
      excludeId: isEdit ? existing.record_id : "",
    });
    if (dups.length) {
      const sample = dups[0].summary ? `（例：${dups[0].summary.slice(0, 24)}）` : "";
      dupWarnEl.innerHTML = `⚠️ <b>疑似重複提醒</b>：${esc(dt)} 已有 <b>${dups.length}</b> 筆同科目、同金額 <b>${cfFmt(amt, false)}</b> 的${esc(curType)}紀錄${esc(sample)}，請確認是否重複入帳。`;
      dupWarnEl.classList.add("on");
    } else {
      dupWarnEl.innerHTML = "";
      dupWarnEl.classList.remove("on");
    }
  }

  function syncKeywordWarn() {
    if (!kwWarnEl) return;
    const hit = cfDetectKeywordMismatch(sumEl?.value || "", curType);
    if (hit) {
      kwWarnEl.innerHTML = `⚠️ <b>防呆提醒</b>：摘要包含「<b>${esc(hit.keyword)}</b>」，通常屬於「<b>${esc(hit.expected)}</b>」，但目前選的是「<b>${esc(curType)}</b>」，請確認沒有選錯收支類型。`;
      kwWarnEl.classList.add("on");
    } else {
      kwWarnEl.innerHTML = "";
      kwWarnEl.classList.remove("on");
    }
    syncDupWarn();
  }

  function syncModeVisuals() {
    const isInc = curType === "收入";
    const drTitle = document.getElementById("drTitle");
    if (drTitle && !isEdit) drTitle.textContent = isInc ? "新增收入紀錄" : "新增支出紀錄";
    const banner = document.getElementById("cfModeBanner");
    if (banner) {
      banner.className = `cf-mode-banner ${isInc ? "is-inc" : "is-exp"}`;
      const bt = document.getElementById("cfModeBannerTitle");
      const bs = document.getElementById("cfModeBannerSub");
      if (bt) bt.textContent = isInc ? "＋ 正在登記「收入」" : "－ 正在登記「支出」";
      if (bs) bs.textContent = isInc ? "二級科目已自動篩選為可用於收入的科目" : "二級科目已自動篩選為可用於支出的科目";
    }
    const amtLbl = document.getElementById("cfFAmtLbl");
    const amtEl = document.getElementById("cfFAmt");
    if (amtLbl) amtLbl.textContent = isInc ? "＋ 收入金額 (TWD) *" : "－ 支出金額 (TWD) *";
    if (amtEl) {
      amtEl.classList.toggle("cf-amt-inc", isInc);
      amtEl.classList.toggle("cf-amt-exp", !isInc);
    }

    // 依所選科目檢查是否鎖定收支方向
    const curSelOpt = subjEl?.options?.[subjEl.selectedIndex] || null;
    const curSrid = (curSelOpt?.dataset?.srid || "").trim();
    const curCode = (curSelOpt?.dataset?.code || subjEl?.value || "").trim();
    const curSubjObj = curSrid
      ? CF.subjects.find(s => s.record_id === curSrid)
      : CF.subjects.find(s => s.code === curCode && s.project_code === (projEl?.value || ""));
    const scope = curSubjObj ? String(curSubjObj.txn_scope || "both").toLowerCase() : "both";
    const tip = document.getElementById("cfScopeLockTip");
    document.querySelectorAll("#cfFormTypeSeg .cf-type-btn").forEach(b => {
      const t = b.dataset.t;
      b.classList.toggle("on", t === curType);
      const lockedOut = (scope === "expense" && t === "收入") || (scope === "income" && t === "支出");
      b.classList.toggle("is-locked", lockedOut);
    });
    if (tip) {
      if (scope === "expense") {
        tip.textContent = `🔒 ${curSubjObj.code} 僅限支出`;
        tip.className = "cf-scope-lock-tip exp";
        tip.style.display = "inline-flex";
      } else if (scope === "income") {
        tip.textContent = `🔒 ${curSubjObj.code} 僅限收入`;
        tip.className = "cf-scope-lock-tip inc";
        tip.style.display = "inline-flex";
      } else {
        tip.style.display = "none";
      }
    }
    syncKeywordWarn();
  }

  function syncFormSubjects(pcode, preferSubj = "", preferHistOwn = false) {
    if (!subjEl) return;
    if (!pcode) {
      subjEl.disabled = true;
      subjEl.innerHTML = `<option value="">請先選擇營業項目</option>`;
      syncModeVisuals();
      return;
    }
    const allInProj = CF.subjects.filter(s => s.project_code === pcode);
    const list = allInProj.filter(s => cfSubjectAllowsType(s, curType));
    // V03-01：須同時核對項目、代碼、科目名稱與（若有）subject_record_id；只要任一不同即獨立顯示「原歷史科目」選項
    const activeMatchExisting = isEdit && list.find(s =>
      s.project_code === existing.project_code
      && s.code === existing.subject_code
      && s.name === (existing.subject_name || "")
      && (!existing.subject_record_id || s.record_id === existing.subject_record_id)
    );
    const origMasterSubj = isEdit ? (
      (existing.subject_record_id && CF.allSubjects.find(s => s.record_id === existing.subject_record_id))
      || CF.subjects.find(s => s.project_code === existing.project_code && s.code === existing.subject_code)
      || CF.allSubjects.find(s => s.project_code === existing.project_code && s.code === existing.subject_code)
      || null
    ) : null;
    const histAllowsCurType = isEdit && (
      existing.txn_type === curType
      || (origMasterSubj && cfSubjectAllowsType(origMasterSubj, curType))
    );
    const hasHistOwn = isEdit && existing.project_code === pcode && histAllowsCurType && !activeMatchExisting;
    if (!list.length && !hasHistOwn) {
      subjEl.disabled = true;
      subjEl.innerHTML = allInProj.length
        ? `<option value="">此項目下無可用於「${esc(curType)}」的科目</option>`
        : `<option value="">此項目尚無啟用科目（請先至收支設定新增）</option>`;
      syncModeVisuals();
      return;
    }
    subjEl.disabled = false;
    let opts = "";
    if (list.length > 1 || hasHistOwn) {
      opts += `<option value="">請選擇會計科目…</option>`;
    }
    if (hasHistOwn) {
      opts += `<option value="__cf_hist__" data-hist-own="1" data-code="${esc(existing.subject_code)}" data-srid="${esc(existing.subject_record_id || "")}" data-sname="${esc(existing.subject_name || "")}">${esc(existing.subject_code)} ${esc(existing.subject_name)}（原歷史科目）</option>`;
    }
    opts += list.map(s => {
      const tagTxt = s.txn_scope === "expense" ? " [僅支出]" : (s.txn_scope === "income" ? " [僅收入]" : "");
      return `<option value="${esc(s.code)}" data-code="${esc(s.code)}" data-srid="${esc(s.record_id)}" data-sname="${esc(s.name)}">${esc(s.code)} ${esc(s.name)}${tagTxt}</option>`;
    }).join("");
    subjEl.innerHTML = opts;
    if (preferHistOwn && hasHistOwn) {
      const histOpt = [...subjEl.options].find(o => o.dataset.histOwn === "1");
      if (histOpt) histOpt.selected = true;
    } else if (preferSubj && [...subjEl.options].some(o => o.value === preferSubj)) {
      if (isEdit && activeMatchExisting && preferSubj === existing.subject_code) {
        const matchOpt = [...subjEl.options].find(o => o.dataset.srid === activeMatchExisting.record_id);
        if (matchOpt) matchOpt.selected = true;
        else subjEl.value = preferSubj;
      } else {
        subjEl.value = preferSubj;
      }
    } else if (list.length === 1 && !hasHistOwn) {
      subjEl.value = list[0].code;
    } else {
      subjEl.value = "";
    }
    syncModeVisuals();
  }

  document.querySelectorAll("#cfFormTypeSeg .cf-type-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const nextType = btn.dataset.t || "支出";
      if (nextType === curType) return;
      if (!isEdit) createReqId = _cfNewReqId();
      const curProjVal = projEl?.value || "";
      const oldSelOpt = subjEl?.options?.[subjEl.selectedIndex] || null;
      const oldSubjCode = (oldSelOpt?.dataset?.code || subjEl?.value || "").trim();
      const oldSrid = (oldSelOpt?.dataset?.srid || "").trim();
      const refCode = !userPickedSubject && isEdit && curProjVal === existing.project_code
        ? lastUserSubj.code
        : (lastUserSubj.code || oldSubjCode);
      const refSrid = !userPickedSubject && isEdit && curProjVal === existing.project_code
        ? lastUserSubj.srid
        : (lastUserSubj.srid || oldSrid);
      const refHistOwn = !userPickedSubject && isEdit && curProjVal === existing.project_code
        ? true
        : (!!lastUserSubj.histOwn && curProjVal === existing?.project_code);
      const refSubjObj = refSrid
        ? (CF.subjects.find(s => s.record_id === refSrid) || CF.allSubjects.find(s => s.record_id === refSrid))
        : (CF.subjects.find(s => s.code === refCode && s.project_code === curProjVal)
           || CF.allSubjects.find(s => s.code === refCode && s.project_code === curProjVal));
      curType = nextType;
      const histBlocked = refHistOwn && existing && nextType !== existing.txn_type && refSubjObj && !cfSubjectAllowsType(refSubjObj, curType);
      const activeBlocked = !refHistOwn && refSubjObj && !cfSubjectAllowsType(refSubjObj, curType);
      if (histBlocked || activeBlocked) {
        toast(`已切換為「${curType}」，原科目「${refSubjObj.label}」限定「${refSubjObj.txn_scope_label}」已自動清除，請重選科目`);
        syncFormSubjects(curProjVal, "", false);
      } else {
        syncFormSubjects(curProjVal, refCode, refHistOwn);
      }
    });
  });

  const dateEl = document.getElementById("cfFDate");
  const ymEl = document.getElementById("cfFYm");
  const amtEl = document.getElementById("cfFAmt");
  const fxHintEl = document.getElementById("cfFxHint");
  let ymTouched = isEdit;
  const bumpReqId = () => { if (!isEdit) createReqId = _cfNewReqId(); };

  const syncFxHint = (autoStr = "", partialMsg = "") => {
    if (!fxHintEl) return;
    if (!autoStr) {
      if (partialMsg) {
        fxHintEl.style.display = "flex";
        fxHintEl.className = "cf-fx-hint is-manual";
        fxHintEl.innerHTML = `<span>${esc(partialMsg)}</span>`;
      } else {
        fxHintEl.style.display = "none";
        fxHintEl.innerHTML = "";
      }
      return;
    }
    fxHintEl.style.display = "flex";
    if (amtSource === "manual") {
      fxHintEl.className = "cf-fx-hint is-manual";
      fxHintEl.innerHTML = `<span>已手動覆寫台幣金額（依半入法自動換算應為 <b>${esc(autoStr)}</b> TWD）</span>
        <button type="button" class="btn sm" id="cfFxApplyAuto">套用自動換算</button>`;
      document.getElementById("cfFxApplyAuto")?.addEventListener("click", () => {
        amtSource = "auto_fx";
        if (amtEl) amtEl.value = autoStr;
        bumpReqId();
        syncFxHint(autoStr);
        syncDupWarn();
      });
    } else {
      fxHintEl.className = "cf-fx-hint";
      fxHintEl.innerHTML = `<span>自動換算（十進位半入法，與後端一致）：<b>${esc(autoStr)}</b> TWD</span>`;
    }
  };

  const recalcFx = () => {
    bumpReqId();
    const cur = (document.getElementById("cfFOrigCur")?.value || "").trim();
    const oa = (document.getElementById("cfFOrigAmt")?.value || "").trim();
    const fx = (document.getElementById("cfFFxRate")?.value || "").trim();
    const autoStr = cur ? cfCalcFxTwd(oa, fx) : "";
    if (autoStr) {
      if (amtSource !== "manual" && amtEl) {
        amtEl.value = autoStr;
        amtSource = "auto_fx";
        syncDupWarn();
      }
      syncFxHint(autoStr);
    } else {
      // 自動計算失效（清空原幣金額、清空匯率或停用外幣）：若金額來自自動換算則清除舊值；手動輸入值保留
      if (amtSource === "auto_fx" && amtEl) {
        amtEl.value = "";
        amtSource = "empty";
        syncDupWarn();
      }
      let partialMsg = "";
      if (cur && !oa && fx) partialMsg = "已填寫匯率但尚未填寫原幣金額，請補填原幣金額或改為「不啟用」";
      else if (cur && oa && !fx) partialMsg = "已填寫原幣金額但尚未填寫換算匯率，請補填匯率";
      syncFxHint("", partialMsg);
    }
  };

  ymEl?.addEventListener("input", () => { ymTouched = true; bumpReqId(); });
  dateEl?.addEventListener("change", () => {
    bumpReqId();
    if (!ymTouched && ymEl) ymEl.value = cfYmOfDate(dateEl.value);
    syncDupWarn();
  });

  projEl?.addEventListener("change", () => {
    bumpReqId();
    userPickedSubject = true;
    lastUserSubj = { histOwn: false, code: "", srid: "" };
    syncFormSubjects(projEl.value, "");
  });
  subjEl?.addEventListener("change", () => {
    bumpReqId();
    const selOpt = subjEl.options?.[subjEl.selectedIndex] || null;
    const isHist = selOpt?.dataset?.histOwn === "1";
    userPickedSubject = !isHist;
    lastUserSubj = {
      histOwn: isHist,
      code: (selOpt?.dataset?.code || subjEl.value || "").trim(),
      srid: (selOpt?.dataset?.srid || "").trim(),
    };
    syncModeVisuals();
  });
  sumEl?.addEventListener("input", () => { bumpReqId(); syncKeywordWarn(); });
  amtEl?.addEventListener("input", () => {
    bumpReqId();
    const curVal = (amtEl.value || "").trim();
    const cur = (document.getElementById("cfFOrigCur")?.value || "").trim();
    const oa = (document.getElementById("cfFOrigAmt")?.value || "").trim();
    const fx = (document.getElementById("cfFFxRate")?.value || "").trim();
    const autoStr = cur ? cfCalcFxTwd(oa, fx) : "";
    if (!curVal) {
      amtSource = "empty";
    } else if (autoStr && cfCalcFxTwd(curVal, "1") === autoStr) {
      amtSource = "auto_fx";
    } else {
      amtSource = "manual";
    }
    syncFxHint(autoStr);
    syncDupWarn();
  });
  ["cfFChan", "cfFVouch", "cfFPayer", "cfFVendor", "cfFNote"].forEach(id => {
    document.getElementById(id)?.addEventListener("input", bumpReqId);
    document.getElementById(id)?.addEventListener("change", bumpReqId);
  });

  syncFormSubjects(initProjCode, initSubj, isEdit);
  if (hasFx) {
    syncFxHint(cfCalcFxTwd(String(existing?.orig_amt ?? ""), String(existing?.fx_rate ?? "")));
  }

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
  const headers = ["歸屬年月", "日期", "項目代號", "營業項目", "科目代碼", "科目名稱", "摘要", "憑證", "收/支", "金額(TWD)", "原幣幣別", "原幣金額", "匯率", "金流", "廠商", "支付人", "備註", "憑證附件數"];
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
  a.download = `收支明細_${ym}_${cfToday()}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/* ==================== 收支設定（方案 A：頂部 3 行膠囊條 ＋ 左右營業項目／會計科目） ==================== */
const CF_OPT_META = {
  payer: { label: "支付人", cntId: "cfOptCntPayer", chipsId: "cfOptChipsPayer", inputId: "cfOptInPayer" },
  channel: { label: "金流", cntId: "cfOptCntChannel", chipsId: "cfOptChipsChannel", inputId: "cfOptInChannel" },
  voucher: { label: "憑證", cntId: "cfOptCntVoucher", chipsId: "cfOptChipsVoucher", inputId: "cfOptInVoucher" },
};

function cfSuggestNextSubjectCode(projCode) {
  const p = String(projCode || "").trim().toUpperCase();
  if (!p) return "";
  const re = new RegExp(`^${p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\d+)$`, "i");
  let maxN = 0;
  const pool = [...(CF.allSubjects || []), ...(CF.subjects || [])];
  pool.forEach(s => {
    const m = re.exec(s.code || "");
    if (m) maxN = Math.max(maxN, parseInt(m[1], 10) || 0);
  });
  (CF.items || []).forEach(it => {
    const m = re.exec(it.subject_code || "");
    if (m) maxN = Math.max(maxN, parseInt(m[1], 10) || 0);
  });
  return `${p}${String(maxN + 1).padStart(3, "0")}`;
}

function _syncQuickSubjCode(projCode, force = false) {
  const codeEl = document.getElementById("cfQuickSubjCode");
  if (!codeEl) return;
  if (force || !codeEl.value.trim() || codeEl.dataset.autoSuggested === "1") {
    const sug = cfSuggestNextSubjectCode(projCode);
    codeEl.value = sug;
    codeEl.dataset.autoSuggested = sug ? "1" : "0";
  }
}

function renderCfOptionsCol() {
  Object.entries(CF_OPT_META).forEach(([ot, meta]) => {
    const list = (CF.options && Array.isArray(CF.options[ot])) ? CF.options[ot] : [];
    const cntEl = document.getElementById(meta.cntId);
    if (cntEl) cntEl.textContent = String(list.length);
    const box = document.getElementById(meta.chipsId);
    if (!box) return;
    if (!list.length) {
      box.innerHTML = `<span style="font-size:12px;color:var(--ink3)">尚無${esc(meta.label)}選項</span>`;
      return;
    }
    box.innerHTML = list.map(o => `
      <span class="cf-opt-chip" data-opt-id="${esc(o.record_id)}" data-opt-type="${esc(ot)}">
        <span class="cf-opt-lbl" data-cf-opt-edit="${esc(o.record_id)}" data-cf-opt-type="${esc(ot)}" title="點擊改名或調整排序">${esc(o.name)}</span>
        ${o.usage_count ? `<span class="cf-opt-cnt">${o.usage_count}</span>` : ""}
        <button type="button" class="cf-opt-x" data-cf-opt-del="${esc(o.record_id)}" data-cf-opt-type="${esc(ot)}" title="停用此${esc(meta.label)}">×</button>
      </span>`).join("");
  });
}

function renderCfMeta() {
  if (CF.selectedProj && !CF.projects.some(p => p.code === CF.selectedProj)) {
    CF.selectedProj = "";
  }

  const optTot = ["payer", "channel", "voucher"].reduce((s, k) => s + ((CF.options?.[k] || []).length), 0);
  const cnt = document.getElementById("cfMetaCount");
  if (cnt) cnt.textContent = `${CF.projects.length} 項目 · ${CF.subjects.length} 科目 · ${optTot} 選項`;

  // 第 1 欄（左）：一級營業項目清單
  const pq = (document.getElementById("cfMetaProjQ")?.value || "").trim().toLowerCase();
  const pRows = CF.projects.filter(p => !pq || `${p.code} ${p.name}`.toLowerCase().includes(pq));
  const listEl = document.getElementById("cfProjList");
  if (listEl) {
    const allRowHtml = `
      <div class="cf-proj-item${CF.selectedProj === "" ? " on" : ""}" data-cf-select-proj="">
        <div class="cf-proj-main">
          <span class="tag n">全部</span>
          <div style="min-width:0">
            <div class="cf-proj-name">全部營業項目</div>
            <div class="cf-proj-sub">${CF.projects.length} 項目 · ${CF.subjects.length} 科目</div>
          </div>
        </div>
      </div>`;
    const itemsHtml = pRows.map(p => `
      <div class="cf-proj-item${CF.selectedProj === p.code ? " on" : ""}" data-cf-select-proj="${esc(p.code)}">
        <div class="cf-proj-main">
          <span class="tag p"><b>${esc(p.code)}</b></span>
          <div style="min-width:0">
            <div class="cf-proj-name" title="${esc(p.name)}">${esc(p.name)}</div>
            <div class="cf-proj-sub">${p.subject_count || 0} 科目 · ${p.usage_count || 0} 筆</div>
          </div>
        </div>
        <div class="cf-proj-acts">
          <button type="button" class="cf-icon-btn" data-cf-proj-edit="${esc(p.record_id)}" title="編輯項目">改</button>
          <button type="button" class="cf-icon-btn dng" data-cf-proj-del="${esc(p.record_id)}" title="停用項目">停</button>
        </div>
      </div>`).join("");
    listEl.innerHTML = allRowHtml + (itemsHtml || `<div class="empty" style="padding:18px 10px">沒有符合條件的營業項目</div>`);
  }

  // 第 2 欄（中）：二級會計科目（跟隨左欄營業項目）
  const selProjObj = CF.selectedProj ? CF.projects.find(p => p.code === CF.selectedProj) : null;
  const rTitle = document.getElementById("cfMetaRightTitle");
  if (rTitle) {
    rTitle.textContent = selProjObj
      ? `二級 · 會計科目（${selProjObj.code} ${selProjObj.name}）`
      : "二級 · 全部會計科目";
  }

  _fillCfSelect("cfQuickSubjProj", "選擇營業項目", CF.projects, p => ({ v: p.code, t: `${p.code} · ${p.name}` }));
  const qProjEl = document.getElementById("cfQuickSubjProj");
  if (qProjEl) {
    qProjEl.value = CF.selectedProj || "";
    _syncQuickSubjCode(CF.selectedProj || "", false);
  }

  const sq = (document.getElementById("cfMetaSubjQ")?.value || "").trim().toLowerCase();
  const sRows = CF.subjects.filter(s => {
    if (CF.selectedProj && s.project_code !== CF.selectedProj) return false;
    if (sq && !`${s.code} ${s.name} ${s.project_code} ${s.project_name}`.toLowerCase().includes(sq)) return false;
    return true;
  });
  const totalInScope = CF.selectedProj
    ? CF.subjects.filter(s => s.project_code === CF.selectedProj).length
    : CF.subjects.length;
  const sFound = document.getElementById("cfMetaSubjFound");
  if (sFound) sFound.textContent = `${sRows.length} / ${totalInScope} 科目`;

  const sz = CF.metaSubjSize || 20;
  const totalPages = Math.max(1, Math.ceil(sRows.length / sz));
  if (CF.metaSubjPage >= totalPages) CF.metaSubjPage = totalPages - 1;
  if (CF.metaSubjPage < 0) CF.metaSubjPage = 0;
  const start = CF.metaSubjPage * sz;
  const slice = sRows.slice(start, start + sz);

  const tbS = document.getElementById("tbCfSubjects");
  const emS = document.getElementById("emCfSubjects");
  if (tbS) {
    if (!slice.length) {
      tbS.innerHTML = "";
      if (emS) emS.style.display = "block";
    } else {
      if (emS) emS.style.display = "none";
      tbS.innerHTML = slice.map(s => {
        const sc = s.txn_scope || "both";
        return `<tr>
          <td class="mono">${s.sort_order}</td>
          <td class="mono"><b>${esc(s.code)}</b></td>
          <td>${esc(s.name)}</td>
          <td><span class="tag p">${esc(s.project_code)} ${esc(s.project_name || "")}</span></td>
          <td>
            <select class="cf-scope-sel sc-${esc(sc)}" data-cf-subj-scope="${esc(s.record_id)}" title="快速切換此科目的收支防呆屬性">
              <option value="expense"${sc === "expense" ? " selected" : ""}>僅限支出</option>
              <option value="income"${sc === "income" ? " selected" : ""}>僅限收入</option>
              <option value="both"${sc === "both" ? " selected" : ""}>收支皆可</option>
            </select>
          </td>
          <td class="num">${s.usage_count || 0}</td>
          <td style="white-space:nowrap">
            <button type="button" class="btn sm" data-cf-subj-edit="${esc(s.record_id)}">編輯</button>
            <button type="button" class="btn sm dng" data-cf-subj-del="${esc(s.record_id)}">停用</button>
          </td>
        </tr>`;
      }).join("");
    }
  }

  const pEl = document.getElementById("cfMetaSubjPage");
  const rEl = document.getElementById("cfMetaSubjRange");
  const prevBtn = document.getElementById("cfMetaSubjPrev");
  const nextBtn = document.getElementById("cfMetaSubjNext");
  if (pEl) pEl.textContent = `第 ${sRows.length ? CF.metaSubjPage + 1 : 0} / ${totalPages} 頁`;
  if (rEl) rEl.textContent = sRows.length ? `顯示第 ${start + 1}–${Math.min(sRows.length, start + sz)} 筆` : "";
  if (prevBtn) prevBtn.disabled = CF.metaSubjPage <= 0;
  if (nextBtn) nextBtn.disabled = CF.metaSubjPage >= totalPages - 1;

  // 頂部膠囊條：支付人／金流／憑證
  renderCfOptionsCol();
}

async function loadCfMeta(force = false) {
  if (CF.metaLoaded && !force) { renderCfMeta(); return; }
  const seq = ++_cfMetaReqSeq;
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/meta${force ? "?force=1" : ""}`, { cache: "no-store" });
    const d = await res.json();
    if (seq !== _cfMetaReqSeq) return;
    if (!d.ok) throw Error(d.error || "載入收支設定失敗");
    CF.projects = d.projects || [];
    CF.allProjects = d.all_projects || CF.projects;
    CF.subjects = d.subjects || [];
    CF.allSubjects = d.all_subjects || CF.subjects;
    CF.options = d.options || { payer: [], channel: [], voucher: [] };
    CF.payers = (CF.options.payer || []).map(x => x.name);
    CF.channels = (CF.options.channel || []).map(x => x.name);
    CF.vouchers = (CF.options.voucher || []).map(x => x.name);
    CF.metaLoaded = true;
    renderCfMeta();
  } catch (e) {
    if (seq !== _cfMetaReqSeq) return;
    toast(e.message, true);
  }
}

function openCfOptionDrawer(optType, recordId) {
  const meta = CF_OPT_META[optType];
  if (!meta) return;
  const existing = (CF.options?.[optType] || []).find(x => x.record_id === recordId);
  if (!existing) return;
  const html = `
    <div class="form" style="display:grid;grid-template-columns:1fr;gap:14px">
      <div style="display:grid;gap:6px">
        <label>${esc(meta.label)}名稱 *</label>
        <input id="cfOptDName" value="${esc(existing.name)}" maxlength="40" style="width:100%">
      </div>
      <div style="display:grid;gap:6px">
        <label>排序（數字越小越前面）</label>
        <input type="number" id="cfOptDSort" value="${existing.sort_order}" min="0" max="999999" style="width:100%">
      </div>
    </div>`;
  openDrawer(`編輯${meta.label}選項`, "異動後即時同步至收支明細選單（不改動歷史帳目原值）", html, async () => {
    const name = (document.getElementById("cfOptDName")?.value || "").trim();
    const sort_order = document.getElementById("cfOptDSort")?.value;
    if (!name) { toast(`請輸入${meta.label}名稱`, true); return false; }
    const res = await fetch(`${API_BASE}/api/cashflow/options/update`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ record_id: existing.record_id, name, sort_order }),
    });
    const d = await res.json();
    if (!d.ok) { toast(d.error || "儲存失敗", true); return false; }
    toast(`✓ 已更新${meta.label}：${d.item.name}`);
    CF.loaded = false;
    await loadCfMeta(true);
    return true;
  });
}

async function submitQuickCfOption(optType) {
  const meta = CF_OPT_META[optType];
  if (!meta) return;
  const inEl = document.getElementById(meta.inputId);
  const name = (inEl?.value || "").trim();
  if (!name) { toast(`請輸入${meta.label}名稱`, true); return; }
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/options/create`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ opt_type: optType, name }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || `新增${meta.label}失敗`);
    if (inEl) inEl.value = "";
    toast(`✓ 已新增${meta.label}：${d.item.name}`);
    CF.loaded = false;
    await loadCfMeta(true);
    inEl?.focus();
  } catch (e) { toast(e.message, true); }
}

async function deleteCfOptionAction(optType, recordId) {
  const meta = CF_OPT_META[optType];
  if (!meta) return;
  const item = (CF.options?.[optType] || []).find(x => x.record_id === recordId);
  if (!item) return;
  const ok = await uiConfirm({
    title: `停用${meta.label}「${item.name}」`,
    msg: `停用後僅從新增收支選單隱藏，不會影響歷史已記帳的 ${item.usage_count || 0} 筆紀錄。確定要停用嗎？`,
    okText: "確認停用",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/options/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ record_id: item.record_id }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || "停用失敗");
    toast(`✓ 已停用${meta.label}：${item.name}`);
    CF.loaded = false;
    await loadCfMeta(true);
  } catch (e) { toast(e.message, true); }
}

function openCfSubjectDrawer(recordId = "") {
  const existing = recordId ? CF.subjects.find(x => x.record_id === recordId) : null;
  const isEdit = !!existing;
  const defaultProj = existing ? existing.project_code : (CF.selectedProj || CF.projects[0]?.code || "");
  const defaultCode = existing ? existing.code : cfSuggestNextSubjectCode(defaultProj);
  const html = `
    <div class="form" style="display:grid;grid-template-columns:1fr;gap:14px">
      <div style="display:grid;gap:6px">
        <label>一級 · 歸屬營業項目 *</label>
        <select id="cfSubjDProj" style="width:100%">${CF.projects.map(p => `<option value="${esc(p.code)}"${p.code === defaultProj ? " selected" : ""}>${esc(p.code)} · ${esc(p.name)}</option>`).join("")}</select>
      </div>
      <div style="display:grid;gap:6px">
        <label>二級 · 科目代碼 * ${isEdit ? '<span style="color:var(--ink3);font-weight:400">（建立後不可修改）</span>' : ""}</label>
        <input id="cfSubjDCode" value="${esc(defaultCode)}" placeholder="例：E008" maxlength="20" style="width:100%"${isEdit ? " disabled" : ""}>
      </div>
      <div style="display:grid;gap:6px">
        <label>二級 · 科目名稱 *</label>
        <input id="cfSubjDName" value="${esc(existing?.name || "")}" placeholder="例：蝦皮包材" maxlength="60" style="width:100%">
      </div>
      <div style="display:grid;gap:6px">
        <label>收支屬性（記帳防呆）</label>
        <select id="cfSubjDScope" style="width:100%">
          <option value="expense"${(existing?.txn_scope || "both") === "expense" ? " selected" : ""}>僅限支出（記帳自動鎖定為支出）</option>
          <option value="income"${(existing?.txn_scope || "both") === "income" ? " selected" : ""}>僅限收入（記帳自動鎖定為收入）</option>
          <option value="both"${(existing?.txn_scope || "both") === "both" ? " selected" : ""}>收支皆可（自由切換支出／收入）</option>
        </select>
      </div>
      <div style="display:grid;gap:6px">
        <label>排序（數字越小越前面）</label>
        <input type="number" id="cfSubjDSort" value="${existing ? existing.sort_order : 100}" min="0" max="999999" style="width:100%">
      </div>
    </div>`;
  openDrawer(isEdit ? `編輯會計科目 · ${existing.code}` : "新增會計科目", "異動後即時同步至收支明細分級選單", html, async () => {
    const body = isEdit
      ? {
        record_id: existing.record_id,
        name: document.getElementById("cfSubjDName")?.value,
        project_code: document.getElementById("cfSubjDProj")?.value,
        txn_scope: document.getElementById("cfSubjDScope")?.value,
        sort_order: document.getElementById("cfSubjDSort")?.value,
      }
      : {
        code: document.getElementById("cfSubjDCode")?.value,
        name: document.getElementById("cfSubjDName")?.value,
        project_code: document.getElementById("cfSubjDProj")?.value,
        txn_scope: document.getElementById("cfSubjDScope")?.value,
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
  if (!isEdit) {
    const dp = document.getElementById("cfSubjDProj");
    const dc = document.getElementById("cfSubjDCode");
    let codeEdited = false;
    dc?.addEventListener("input", () => { codeEdited = true; });
    dp?.addEventListener("change", () => {
      if (!codeEdited && dc) dc.value = cfSuggestNextSubjectCode(dp.value);
    });
  }
}

function openCfProjectDrawer(recordId = "") {
  const existing = recordId ? CF.projects.find(x => x.record_id === recordId) : null;
  const isEdit = !!existing;
  const html = `
    <div class="form" style="display:grid;grid-template-columns:1fr;gap:14px">
      <div style="display:grid;gap:6px">
        <label>一級 · 項目代號 * ${isEdit ? '<span style="color:var(--ink3);font-weight:400">（建立後不可修改）</span>' : ""}</label>
        <input id="cfProjDCode" value="${esc(existing?.code || "")}" placeholder="例：Q" maxlength="10" style="width:100%"${isEdit ? " disabled" : ""}>
      </div>
      <div style="display:grid;gap:6px">
        <label>一級 · 營業項目名稱 *</label>
        <input id="cfProjDName" value="${esc(existing?.name || "")}" placeholder="例：新業務線" maxlength="40" style="width:100%">
      </div>
      <div style="display:grid;gap:6px">
        <label>排序（數字越小越前面）</label>
        <input type="number" id="cfProjDSort" value="${existing ? existing.sort_order : 100}" min="0" max="999999" style="width:100%">
      </div>
    </div>`;
  openDrawer(isEdit ? `編輯營業項目 · ${existing.code}` : "新增營業項目", "新增後可直接在右側為該項目建立二級會計科目", html, async () => {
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
    if (!isEdit && d.item?.code) {
      CF.selectedProj = d.item.code;
    }
    toast(isEdit ? "✓ 已更新營業項目" : `✓ 已新增營業項目 ${d.item?.label || ""}`);
    CF.loaded = false;
    await loadCfMeta(true);
    if (!isEdit && d.item?.code) {
      _syncQuickSubjCode(d.item.code, true);
      document.getElementById("cfQuickSubjName")?.focus();
    }
    return true;
  });
}

/* ==================== 事件繫結 ==================== */
document.getElementById("cfGoSummary")?.addEventListener("click", () => go("cf-summary"));
document.getElementById("cfSumGoDetail")?.addEventListener("click", () => go("cashflow"));
document.getElementById("cfSumExport")?.addEventListener("click", () => exportCfSummaryCsv("visible"));
document.getElementById("cfSumExportAll")?.addEventListener("click", () => exportCfSummaryCsv("all"));

document.querySelectorAll("#cfTypeTabs [data-cf-type]").forEach(b => {
  b.addEventListener("click", () => {
    CF.txnType = b.dataset.cfType || "";
    CF.listPage = 0;
    renderCashflow();
  });
});

// 流水帳篩選列：年份 → 月份聯動、營業項目 → 會計科目 雙向分級聯動
document.getElementById("cfYear")?.addEventListener("change", () => {
  CF.drillProjName = ""; CF.drillSubjName = "";
  fillCfYmFilter(document.getElementById("cfYear")?.value || "");
  CF.listPage = 0;
  renderCashflow();
});
document.getElementById("cfYm")?.addEventListener("change", () => {
  CF.drillProjName = ""; CF.drillSubjName = "";
  const ym = document.getElementById("cfYm")?.value || "";
  const yEl = document.getElementById("cfYear");
  if (ym && yEl && !yEl.value) {
    yEl.value = ym.slice(0, 4);
    fillCfYmFilter(ym.slice(0, 4), ym);
  }
  CF.listPage = 0;
  renderCashflow();
});
document.getElementById("cfProj")?.addEventListener("change", () => {
  CF.drillProjName = ""; CF.drillSubjName = "";
  const p = document.getElementById("cfProj")?.value || "";
  fillCfSubjFilter(p);
  CF.listPage = 0;
  renderCashflow();
});
document.getElementById("cfSubj")?.addEventListener("change", () => {
  CF.drillProjName = ""; CF.drillSubjName = "";
  _syncProjFromSubjFilter("cfProj", "cfSubj", fillCfSubjFilter);
  CF.listPage = 0;
  renderCashflow();
});
["cfChan", "cfVouch", "cfPayer", "cfHasAtt"].forEach(id => {
  document.getElementById(id)?.addEventListener("change", () => { CF.listPage = 0; renderCashflow(); });
});
document.getElementById("cfQ")?.addEventListener("input", () => { CF.listPage = 0; renderCashflow(); });
document.getElementById("cfReset")?.addEventListener("click", () => {
  CF.txnType = ""; CF.listPage = 0; CF.drillProjName = ""; CF.drillSubjName = "";
  ["cfYear", "cfProj", "cfChan", "cfVouch", "cfPayer", "cfHasAtt", "cfQ"].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = "";
  });
  fillCfYmFilter("", "");
  fillCfSubjFilter("", "");
  renderCashflow();
});
document.getElementById("cfListPrev")?.addEventListener("click", () => { if (CF.listPage > 0) { CF.listPage--; renderCfList(); } });
document.getElementById("cfListNext")?.addEventListener("click", () => { CF.listPage++; renderCfList(); });
document.getElementById("cfListSize")?.addEventListener("change", e => { CF.listSize = Number(e.target.value) || 20; CF.listPage = 0; renderCfList(); });
document.querySelectorAll("#v-cashflow .cf-sort-th[data-cf-sort]").forEach(th => {
  th.addEventListener("click", () => {
    const col = th.dataset.cfSort || "date";
    if (CF.sortBy === col) {
      CF.sortDir = CF.sortDir === "desc" ? "asc" : "desc";
    } else {
      CF.sortBy = col;
      CF.sortDir = "desc";
    }
    CF.listPage = 0;
    renderCfList();
  });
});
document.getElementById("cfAddExp")?.addEventListener("click", () => openCfEntryForm("", "支出"));
document.getElementById("cfAddInc")?.addEventListener("click", () => openCfEntryForm("", "收入"));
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

// 收支彙總獨立頁：標籤頁切換與四維聯動篩選下鑽
document.querySelectorAll("#cfSumTabs [data-cf-stab]").forEach(b => {
  b.addEventListener("click", () => {
    CF.sumTab = b.dataset.cfStab || "month";
    syncCfSumTabPanes();
  });
});
document.getElementById("cfSumYear")?.addEventListener("change", () => {
  fillCfSumYmFilter(document.getElementById("cfSumYear")?.value || "");
  renderCfSummary();
});
document.getElementById("cfSumYm")?.addEventListener("change", () => {
  const ym = document.getElementById("cfSumYm")?.value || "";
  const yEl = document.getElementById("cfSumYear");
  if (ym && yEl && !yEl.value) {
    yEl.value = ym.slice(0, 4);
    fillCfSumYmFilter(ym.slice(0, 4), ym);
  }
  renderCfSummary();
});
document.getElementById("cfSumProj")?.addEventListener("change", () => {
  fillCfSumSubjFilter(document.getElementById("cfSumProj")?.value || "");
  renderCfSummary();
});
document.getElementById("cfSumSubj")?.addEventListener("change", () => {
  _syncProjFromSubjFilter("cfSumProj", "cfSumSubj", fillCfSumSubjFilter);
  renderCfSummary();
});
document.getElementById("cfSumNonZero")?.addEventListener("change", renderCfSummary);
document.getElementById("cfSumQ")?.addEventListener("input", renderCfSummary);
document.getElementById("cfSumReset")?.addEventListener("click", () => {
  ["cfSumYear", "cfSumProj", "cfSumQ"].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = "";
  });
  fillCfSumYmFilter("", "");
  fillCfSumSubjFilter("", "");
  const nz = document.getElementById("cfSumNonZero"); if (nz) nz.checked = true;
  renderCfSummary();
});
document.getElementById("tbCfMonthSum")?.addEventListener("click", e => {
  const hit = e.target.closest("[data-cf-drill-ym]");
  if (!hit) return;
  const rowYm = hit.dataset.cfDrillYm || "";
  cfDrillToList({
    year: rowYm.length === 6 ? rowYm.slice(0, 4) : (document.getElementById("cfSumYear")?.value || ""),
    ym: rowYm,
    proj: document.getElementById("cfSumProj")?.value || "",
    subj: document.getElementById("cfSumSubj")?.value || "",
  });
});
document.getElementById("tbCfProjSum")?.addEventListener("click", e => {
  const hit = e.target.closest("[data-cf-drill-proj]");
  if (!hit) return;
  const sumYm = document.getElementById("cfSumYm")?.value || "";
  const sumYear = document.getElementById("cfSumYear")?.value || "";
  const sumSubj = document.getElementById("cfSumSubj")?.value || "";
  const rowProj = hit.dataset.cfDrillProj || "";
  const rowProjName = hit.dataset.cfDrillProjName || "";
  const activeProjObj = CF.projects.find(p => p.code === rowProj);
  const sameCodeNames = new Set(CF.items.filter(it => it.project_code === rowProj).map(it => it.project_name || ""));
  const hasOtherProjName = [...sameCodeNames].some(nm => nm !== rowProjName);
  const needProjSnap = !!(rowProjName && (hasOtherProjName || (activeProjObj && activeProjObj.name !== rowProjName)));
  cfDrillToList({
    year: sumYm ? sumYm.slice(0, 4) : sumYear,
    ym: sumYm,
    proj: rowProj,
    projName: needProjSnap ? rowProjName : "",
    subj: sumSubj,
  });
});
document.getElementById("tbCfSubjSum")?.addEventListener("click", e => {
  const hit = e.target.closest("[data-cf-drill-subj]");
  if (!hit) return;
  const sumYm = document.getElementById("cfSumYm")?.value || "";
  const sumYear = document.getElementById("cfSumYear")?.value || "";
  const sumProj = document.getElementById("cfSumProj")?.value || "";
  const rowProj = hit.dataset.cfDrillProj || sumProj;
  const rowProjName = hit.dataset.cfDrillProjName || "";
  const rowSubj = hit.dataset.cfDrillSubj || "";
  const rowSubjName = hit.dataset.cfDrillSubjName || "";
  const activeProjObj = CF.projects.find(p => p.code === rowProj);
  const sameCodeNames = new Set(CF.items.filter(it => it.project_code === rowProj).map(it => it.project_name || ""));
  const hasOtherProjName = [...sameCodeNames].some(nm => nm !== rowProjName);
  const needProjSnap = !!(rowProjName && (hasOtherProjName || (activeProjObj && activeProjObj.name !== rowProjName)));
  const activeSubjObj = CF.subjects.find(s => s.project_code === rowProj && s.code === rowSubj);
  const sameSubjNames = new Set(CF.items.filter(it => it.project_code === rowProj && it.subject_code === rowSubj).map(it => it.subject_name || ""));
  const hasOtherSubjName = [...sameSubjNames].some(nm => nm !== rowSubjName);
  const needSubjSnap = !!(rowSubjName && (hasOtherSubjName || (activeSubjObj && activeSubjObj.name !== rowSubjName)));
  cfDrillToList({
    year: sumYm ? sumYm.slice(0, 4) : sumYear,
    ym: sumYm,
    proj: rowProj,
    projName: needProjSnap ? rowProjName : "",
    subj: rowSubj,
    subjName: needSubjSnap ? rowSubjName : "",
  });
});

// 項目設定三欄聯動事件
document.getElementById("cfMetaGoLedger")?.addEventListener("click", () => go("cashflow"));
document.getElementById("cfLeftAddProj")?.addEventListener("click", () => openCfProjectDrawer(""));
document.getElementById("cfMetaAddSubjBtn")?.addEventListener("click", () => openCfSubjectDrawer(""));

// 頂部膠囊條：支付人／金流／憑證快速新增、改名、停用
Object.entries(CF_OPT_META).forEach(([ot, meta]) => {
  document.getElementById(meta.inputId)?.addEventListener("keydown", e => {
    if (e.key === "Enter") { e.preventDefault(); submitQuickCfOption(ot); }
  });
});
document.querySelectorAll("[data-cf-opt-add]").forEach(btn => {
  btn.addEventListener("click", () => submitQuickCfOption(btn.dataset.cfOptAdd));
});
document.getElementById("v-cf-subjects")?.addEventListener("click", e => {
  const ed = e.target.closest("[data-cf-opt-edit]");
  if (ed) { openCfOptionDrawer(ed.dataset.cfOptType, ed.dataset.cfOptEdit); return; }
  const dl = e.target.closest("[data-cf-opt-del]");
  if (dl) { deleteCfOptionAction(dl.dataset.cfOptType, dl.dataset.cfOptDel); return; }
});

document.getElementById("cfQuickSubjProj")?.addEventListener("change", e => {
  const p = e.target.value || "";
  _syncQuickSubjCode(p, true);
});
document.getElementById("cfQuickSubjCode")?.addEventListener("input", e => {
  e.target.dataset.autoSuggested = "0";
});

async function _submitQuickSubj() {
  const project_code = (document.getElementById("cfQuickSubjProj")?.value || "").trim();
  const code = (document.getElementById("cfQuickSubjCode")?.value || "").trim();
  const name = (document.getElementById("cfQuickSubjName")?.value || "").trim();
  const txn_scope = (document.getElementById("cfQuickSubjScope")?.value || "both").trim();
  if (!project_code) { toast("請先選擇一級營業項目", true); return; }
  if (!code || !name) { toast("請填寫科目代碼與科目名稱", true); return; }
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/subjects/create`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, name, project_code, txn_scope }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || "新增科目失敗");
    document.getElementById("cfQuickSubjName").value = "";
    toast(`✓ 已新增科目 ${d.item.label}`);
    CF.loaded = false;
    await loadCfMeta(true);
    _syncQuickSubjCode(project_code, true);
    document.getElementById("cfQuickSubjName")?.focus();
  } catch (e) { toast(e.message, true); }
}
document.getElementById("cfQuickSubjAdd")?.addEventListener("click", _submitQuickSubj);
document.getElementById("cfQuickSubjName")?.addEventListener("keydown", e => {
  if (e.key === "Enter") { e.preventDefault(); _submitQuickSubj(); }
});

document.getElementById("cfMetaProjQ")?.addEventListener("input", renderCfMeta);
document.getElementById("cfMetaSubjQ")?.addEventListener("input", () => { CF.metaSubjPage = 0; renderCfMeta(); });
document.getElementById("cfMetaSubjReset")?.addEventListener("click", () => {
  const q = document.getElementById("cfMetaSubjQ"); if (q) q.value = "";
  CF.metaSubjPage = 0;
  renderCfMeta();
});
document.getElementById("cfMetaSubjPrev")?.addEventListener("click", () => {
  if (CF.metaSubjPage > 0) { CF.metaSubjPage--; renderCfMeta(); }
});
document.getElementById("cfMetaSubjNext")?.addEventListener("click", () => {
  CF.metaSubjPage++;
  renderCfMeta();
});
document.getElementById("cfMetaSubjSize")?.addEventListener("change", e => {
  CF.metaSubjSize = Number(e.target.value) || 20;
  CF.metaSubjPage = 0;
  renderCfMeta();
});

// 左欄：點選營業項目篩選右側、或直接編輯／停用營業項目
document.getElementById("cfProjList")?.addEventListener("click", async e => {
  const ed = e.target.closest("[data-cf-proj-edit]");
  if (ed) { e.stopPropagation(); openCfProjectDrawer(ed.dataset.cfProjEdit); return; }
  const dl = e.target.closest("[data-cf-proj-del]");
  if (dl) {
    e.stopPropagation();
    const p = CF.projects.find(x => x.record_id === dl.dataset.cfProjDel);
    if (!p) return;
    const ok = await uiConfirm({
      title: `停用營業項目「${p.label}」`,
      msg: `確定要停用營業項目「${p.label}」嗎？（不會影響歷史帳目；若底下仍有啟用科目須先停用）`,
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
    return;
  }
  const sel = e.target.closest("[data-cf-select-proj]");
  if (sel) {
    CF.selectedProj = sel.dataset.cfSelectProj || "";
    CF.metaSubjPage = 0;
    renderCfMeta();
    _syncQuickSubjCode(CF.selectedProj, true);
  }
});

// 右欄：編輯／停用二級會計科目 ＋ 1 鍵切換收支屬性
document.getElementById("tbCfSubjects")?.addEventListener("change", async e => {
  const sel = e.target.closest("[data-cf-subj-scope]");
  if (!sel) return;
  const rid = sel.dataset.cfSubjScope;
  const nextScope = sel.value;
  try {
    const res = await fetch(`${API_BASE}/api/cashflow/subjects/update`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ record_id: rid, txn_scope: nextScope }),
    });
    const d = await res.json();
    if (!d.ok) throw Error(d.error || "更新收支屬性失敗");
    sel.className = `cf-scope-sel sc-${nextScope}`;
    toast(`✓ ${d.item.label} 已設為「${d.item.txn_scope_label}」`);
    CF.loaded = false;
    await loadCfMeta(true);
  } catch (err) {
    toast(err.message, true);
    await loadCfMeta(true);
  }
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

/* ==================== 舊雜支帳本唯讀歷史查閱（v1.5.0 以前 t_17_expense） ==================== */
const LEG_EXP = {
  items: [],
  yms: [],
  ops: [],
  loaded: false,
  page: 0,
  size: 20,
};
let _legExpReqSeq = 0;

function legExpFiltered() {
  const ym = document.getElementById("legExpYm")?.value || "";
  const op = document.getElementById("legExpOp")?.value || "";
  const cat = document.getElementById("legExpCat")?.value || "";
  const cur = document.getElementById("legExpCur")?.value || "";
  const q = (document.getElementById("legExpQ")?.value || "").trim().toLowerCase();
  return LEG_EXP.items.filter(d => {
    if (ym && d.ym !== ym) return false;
    if (op && d.op !== op) return false;
    if (cat && d.cat !== cat) return false;
    if (cur && d.cur !== cur) return false;
    if (q) {
      const hay = `${d.code || ""} ${d.ym || ""} ${d.date || ""} ${d.op || ""} ${d.cat || ""} ${d.sub || ""} ${d.card || ""} ${d.note || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderLegacyExpenses() {
  const rows = legExpFiltered();
  let miscRmb = 0, miscN = 0, chgRmb = 0, chgN = 0, advRmb = 0, advN = 0;
  rows.forEach(d => {
    const rmb = Number(d.eq_rmb || 0);
    if (d.cat === "廣告充值") { chgRmb += rmb; chgN++; }
    else if (d.cat === "預支") { advRmb += rmb; advN++; }
    else { miscRmb += rmb; miscN++; }
  });
  const totRmb = miscRmb + chgRmb + advRmb;
  const kpis = document.getElementById("legExpKpis");
  if (kpis) {
    kpis.innerHTML =
      kpiCard({ ttl: "舊雜支合計 (=RMB)", c: "#6C5CE7", s: "#F1EEFF", ic: KIC.coin, vc: "var(--brand-deep)",
        val: rows.length ? cfFmt(miscRmb, false) : "—", pc: "p", pill: `${miscN} 筆雜支`, side: "17 雜支帳本歷史資料" })
      + kpiCard({ ttl: "舊廣告充值 (=RMB)", c: "#F79009", s: "#FFF6E5", ic: KIC.wd, vc: "var(--orange-ink)",
        val: rows.length ? cfFmt(chgRmb, false) : "—", pc: "w", pill: `${chgN} 筆充值`, side: "歷史廣告充值紀錄" })
      + kpiCard({ ttl: "舊預支合計 (=RMB)", c: "#DC3B2E", s: "#FDECEA", ic: KIC.act, vc: "var(--red-ink)",
        val: rows.length ? cfFmt(advRmb, false) : "—", pc: "r", pill: `${advN} 筆預支`, side: "歷史預支紀錄" })
      + kpiCard({ ttl: "舊帳總計折合 RMB", c: "#0891B2", s: "#E6F6FA", ic: KIC.doc, vc: "var(--ink)",
        val: rows.length ? cfFmt(totRmb, false) : "—", pc: "b", pill: `共 ${rows.length} 筆`, side: "唯讀封存查詢，不併入新版收支" });
  }

  const found = document.getElementById("legExpFound");
  if (found) found.textContent = `符合 ${rows.length} 筆（共 ${LEG_EXP.items.length} 筆）`;

  const sz = LEG_EXP.size || 20;
  const maxPage = Math.max(0, Math.ceil(rows.length / sz) - 1);
  if (LEG_EXP.page > maxPage) LEG_EXP.page = maxPage;
  const start = LEG_EXP.page * sz;
  const slice = rows.slice(start, start + sz);

  const tb = document.getElementById("tbLegExp");
  const em = document.getElementById("emLegExp");
  if (tb) {
    if (!slice.length) {
      tb.innerHTML = "";
      if (em) em.style.display = "block";
    } else {
      if (em) em.style.display = "none";
      tb.innerHTML = slice.map(d => {
        const catTag = d.cat === "預支"
          ? `<span class="tag r">預支</span>`
          : (d.cat === "廣告充值" ? `<span class="tag w">廣告充值</span>` : `<span class="tag p">${esc(d.cat || "雜支")}</span>`);
        const extra = [d.card ? `💳 ${d.card}` : "", d.note || ""].filter(Boolean).join(" · ") || "—";
        return `<tr>
          <td class="mono">${esc(d.code || "—")}</td>
          <td class="mono">${esc(d.ym || "—")}</td>
          <td class="mono">${esc(d.date || "—")}</td>
          <td>${esc(d.op || "—")}</td>
          <td>${catTag}</td>
          <td>${esc(d.sub || "—")}</td>
          <td class="mono">${esc(d.cur || "—")}</td>
          <td class="num mono">${cfFmt(d.amt, false)}</td>
          <td class="num mono">${d.rate != null ? esc(String(d.rate)) : "—"}</td>
          <td class="num mono"><b>${cfFmt(d.eq_rmb, false)}</b></td>
          <td style="font-size:12.5px;color:var(--ink2)">${esc(extra)}</td>
        </tr>`;
      }).join("");
    }
  }
  const pEl = document.getElementById("legExpPage");
  const rEl = document.getElementById("legExpRange");
  const prevBtn = document.getElementById("legExpPrev");
  const nextBtn = document.getElementById("legExpNext");
  if (pEl) pEl.textContent = `第 ${rows.length ? LEG_EXP.page + 1 : 0} / ${Math.max(1, Math.ceil(rows.length / sz))} 頁`;
  if (rEl) rEl.textContent = rows.length ? `顯示第 ${start + 1}–${Math.min(rows.length, start + sz)} 筆` : "";
  if (prevBtn) prevBtn.disabled = LEG_EXP.page <= 0;
  if (nextBtn) nextBtn.disabled = LEG_EXP.page >= maxPage;
}

async function loadLegacyExpenses(force = false) {
  if (LEG_EXP.loaded && !force) { renderLegacyExpenses(); return; }
  const seq = ++_legExpReqSeq;
  const sub = document.getElementById("legExpSub");
  if (sub) sub.textContent = "載入中…";
  try {
    const res = await fetch(`${API_BASE}/api/expenses${force ? "?force=1" : ""}`, { cache: "no-store" });
    const d = await res.json();
    if (seq !== _legExpReqSeq) return;
    if (!d.ok) throw Error(d.error || "載入舊雜支帳本失敗");
    LEG_EXP.items = d.items || [];
    LEG_EXP.yms = d.yms || [];
    LEG_EXP.ops = d.ops || [];
    LEG_EXP.loaded = true;
    CF.legacyExpenseCount = LEG_EXP.items.length;
    const cnt = document.getElementById("legExpCount");
    if (cnt) cnt.textContent = `${LEG_EXP.items.length} 筆舊帳`;
    if (sub) sub.textContent = `共 ${LEG_EXP.items.length} 筆唯讀歷史紀錄`;
    _fillCfSelect("legExpYm", "全部年月", LEG_EXP.yms, y => ({ v: y, t: y }));
    _fillCfSelect("legExpOp", "全部營運商", LEG_EXP.ops, o => ({ v: o, t: o }));
    renderLegacyExpenses();
  } catch (e) {
    if (seq !== _legExpReqSeq) return;
    if (sub) sub.textContent = `載入失敗：${e.message}`;
    toast(e.message, true);
  }
}

function exportLegacyExpensesCsv() {
  const rows = legExpFiltered();
  if (!rows.length) { toast("目前沒有可匯出的舊雜支紀錄", true); return; }
  const escCsv = v => {
    const s = String(v == null ? "" : v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [["編號", "結算年月", "日期", "營運商", "費用類別", "細項分類", "幣別", "原幣金額", "匯率", "折合RMB", "信用卡", "備註"].join(",")];
  rows.forEach(d => {
    lines.push([d.code, d.ym, d.date, d.op, d.cat, d.sub, d.cur, d.amt, d.rate ?? "", d.eq_rmb, d.card, d.note].map(escCsv).join(","));
  });
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `舊雜支帳本_唯讀_${cfToday()}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

document.getElementById("legExpGoCf")?.addEventListener("click", () => go("cashflow"));
document.getElementById("legExpExport")?.addEventListener("click", exportLegacyExpensesCsv);
["legExpYm", "legExpOp", "legExpCat", "legExpCur"].forEach(id => {
  document.getElementById(id)?.addEventListener("change", () => { LEG_EXP.page = 0; renderLegacyExpenses(); });
});
document.getElementById("legExpQ")?.addEventListener("input", () => { LEG_EXP.page = 0; renderLegacyExpenses(); });
document.getElementById("legExpReset")?.addEventListener("click", () => {
  LEG_EXP.page = 0;
  ["legExpYm", "legExpOp", "legExpCat", "legExpCur", "legExpQ"].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = "";
  });
  renderLegacyExpenses();
});
document.getElementById("legExpPrev")?.addEventListener("click", () => { if (LEG_EXP.page > 0) { LEG_EXP.page--; renderLegacyExpenses(); } });
document.getElementById("legExpNext")?.addEventListener("click", () => { LEG_EXP.page++; renderLegacyExpenses(); });
document.getElementById("legExpSize")?.addEventListener("change", e => { LEG_EXP.size = Number(e.target.value) || 20; LEG_EXP.page = 0; renderLegacyExpenses(); });
