import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");

function makeElement(id, tag = "div") {
  const listeners = new Map();
  const classes = new Set();
  const el = {
    id,
    tagName: tag.toUpperCase(),
    value: "",
    checked: false,
    disabled: false,
    style: {},
    dataset: {},
    options: [],
    selectedIndex: 0,
    _innerHTML: "",
    textContent: "",
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        if (force === undefined) {
          if (classes.has(c)) { classes.delete(c); return false; }
          classes.add(c); return true;
        }
        if (force) classes.add(c); else classes.delete(c);
        return !!force;
      },
    },
    set innerHTML(v) {
      this._innerHTML = String(v || "");
      const opts = [];
      const re = /<option([^>]*)>([\s\S]*?)<\/option>/gi;
      let m;
      while ((m = re.exec(this._innerHTML))) {
        const attrs = m[1] || "";
        const vmVal = /value="([^"]*)"/i.exec(attrs);
        const sridM = /data-srid="([^"]*)"/i.exec(attrs);
        const histM = /data-hist-own="([^"]*)"/i.exec(attrs);
        const codeM = /data-code="([^"]*)"/i.exec(attrs);
        const snameM = /data-sname="([^"]*)"/i.exec(attrs);
        const isSel = /\bselected\b/i.test(attrs);
        const ds = {};
        if (sridM) ds.srid = sridM[1];
        if (histM) ds.histOwn = histM[1];
        if (codeM) ds.code = codeM[1];
        if (snameM) ds.sname = snameM[1];
        const optObj = {
          value: vmVal ? vmVal[1] : "",
          text: m[2],
          dataset: ds,
          _selected: isSel,
          get selected() { return this._selected; },
          set selected(flag) {
            this._selected = !!flag;
            if (flag) {
              opts.forEach((o) => { if (o !== optObj) o._selected = false; });
              el.value = optObj.value;
              el.selectedIndex = opts.indexOf(optObj);
            }
          },
        };
        opts.push(optObj);
      }
      this.options = opts;
      const selIdx = opts.findIndex((o) => o._selected);
      if (selIdx >= 0) {
        this.selectedIndex = selIdx;
        this._val = opts[selIdx].value;
      } else if (opts.length) {
        this.selectedIndex = 0;
        this._val = opts[0].value;
      }
    },
    get innerHTML() { return this._innerHTML; },
    get value() { return this._val ?? ""; },
    set value(v) {
      this._val = String(v == null ? "" : v);
      const idx = this.options.findIndex((o) => o.value === this._val);
      if (idx >= 0) {
        this.selectedIndex = idx;
        this.options.forEach((o, i) => { o._selected = i === idx; });
      }
    },
    addEventListener(evt, fn) {
      if (!listeners.has(evt)) listeners.set(evt, []);
      listeners.get(evt).push(fn);
    },
    dispatchEvent(evt, payload = {}) {
      for (const fn of listeners.get(evt) || []) fn({ target: el, ...payload });
    },
    focus() {},
    click() {},
    setAttribute(k, v) { this[k] = v; },
    querySelectorAll() { return []; },
    querySelector() { return null; },
  };
  return el;
}

function createCashflowSandbox(fetchHandler) {
  const elements = new Map();
  const getEl = (id, tag = "div") => {
    if (!elements.has(id)) elements.set(id, makeElement(id, tag));
    return elements.get(id);
  };
  // Pre-create key controls with default states
  getEl("cfSumNonZero", "input").checked = true;

  const toasts = [];
  const drawers = [];
  const navigated = [];
  const apiCalls = [];
  let formTypeBtns = [];

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    BigInt,
    Date,
    Math,
    Number,
    String,
    Array,
    Object,
    Map,
    Set,
    RegExp,
    JSON,
    URL: { createObjectURL: () => "blob:mock", revokeObjectURL: () => {} },
    Blob: class MockBlob { constructor(parts, opts) { this.parts = parts; this.opts = opts; } },
    crypto: { randomUUID: () => `uuid-${Math.random().toString(36).slice(2, 10)}` },
    API_BASE: "http://127.0.0.1:8766",
    KIC: { coin: "", wd: "", chk: "", doc: "", act: "", tag: "" },
    esc: (s) => String(s == null ? "" : s).replace(/[&<>'"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])),
    kpiCard: (o) => `<div class="kpi">${o.ttl}:${o.val}</div>`,
    ymLabel: (ym) => (ym && ym.length === 6 ? `${ym.slice(0, 4)}-${ym.slice(4)}` : ym),
    toast: (msg, err = false) => toasts.push({ msg, err: !!err }),
    go: (v) => { navigated.push(v); },
    uiConfirm: async () => true,
    openDrawer: (title, sub, html, onSave) => {
      // Parse form inputs from drawer HTML into sandbox elements
      const inputRe = /<(input|select)([^>]*)>/gi;
      let m;
      while ((m = inputRe.exec(html))) {
        const attrs = m[2] || "";
        const idM = /id="([^"]+)"/i.exec(attrs);
        if (!idM) continue;
        const el = getEl(idM[1], m[1]);
        const valM = /value="([^"]*)"/i.exec(attrs);
        if (valM) el.value = valM[1];
      }
      // Also parse select inner options
      const selRe = /<select[^>]*id="([^"]+)"[^>]*>([\s\S]*?)<\/select>/gi;
      while ((m = selRe.exec(html))) {
        getEl(m[1], "select").innerHTML = m[2];
      }
      // Parse #cfFormTypeSeg buttons
      formTypeBtns = ["支出", "收入"].map((t) => {
        const b = makeElement(`cfTypeBtn_${t}`, "button");
        b.dataset.t = t;
        return b;
      });
      drawers.push({ title, sub, html, onSave, typeBtns: formTypeBtns });
    },
    document: {
      getElementById: (id) => getEl(id),
      querySelectorAll: (sel) => {
        if (sel === "#cfFormTypeSeg .cf-type-btn") return formTypeBtns;
        return [];
      },
      querySelector: () => null,
      addEventListener: () => {},
      removeEventListener: () => {},
      createElement: (tag) => makeElement(`dyn_${tag}`, tag),
    },
    fetch: async (url, opt = {}) => {
      const u = new URL(url);
      const body = opt.body ? JSON.parse(opt.body) : null;
      apiCalls.push({ method: opt.method || "GET", path: u.pathname, search: u.search, body });
      const res = await fetchHandler(opt.method || "GET", u.pathname, body);
      if (res && res.__throw) throw new Error(res.__throw);
      return {
        status: res?.status || 200,
        json: async () => (res && "json" in res ? res.json : res),
      };
    },
  };

  vm.createContext(sandbox);
  const cfCode = fs.readFileSync(path.join(ROOT, "static/js/pages/cashflow.js"), "utf8");
  vm.runInContext(cfCode, sandbox, { filename: "cashflow.js" });

  return { sandbox, getEl, toasts, drawers, navigated, apiCalls };
}

test("HTML & settings.js retain read-only legacy expense view, scope notices, year filter, dual CSV buttons, and independent closing counts", () => {
  const html = fs.readFileSync(path.join(ROOT, "workbench_ui.html"), "utf8");
  const settingsJs = fs.readFileSync(path.join(ROOT, "static/js/pages/settings.js"), "utf8");

  assert.match(html, /data-view="legacy-expense"[^>]*data-group="收支管理"/);
  assert.match(html, /id="v-legacy-expense"/);
  assert.match(html, /id="cfYear"/);
  assert.match(html, /id="cfLegacyNotice"/);
  assert.match(html, /id="cfSumLegacyNotice"/);
  assert.match(html, /id="cfSumExport"[^>]*>匯出目前結果 CSV</);
  assert.match(html, /id="cfSumExportAll"[^>]*>匯出全部彙總 CSV</);
  assert.match(html, /<th class="num">收支帳本<\/th><th class="num">舊雜支<\/th>/);
  assert.match(settingsJs, /x\.cashflow_n \?\? 0[\s\S]*x\.expense_n \?\? 0/);
});

test("Issue 1: Reused subject code QA88 preserves historical project A snapshot in summary, drill-down, CSV, and note-only edit", async () => {
  const payloadData = {
    ok: true,
    legacy_expense_count: 1,
    projects: [
      { record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true },
      { record_id: "p_B", code: "B", name: "B項目", label: "BB項目", sort_order: 20, is_active: true },
    ],
    all_projects: [
      { record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true },
      { record_id: "p_B", code: "B", name: "B項目", label: "BB項目", sort_order: 20, is_active: true },
    ],
    subjects: [
      { record_id: "s_b_qa88", code: "QA88", name: "新科目", label: "QA88新科目", project_code: "B", project_label: "BB項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_b_qa99", code: "QA99", name: "新科目99", label: "QA99新科目99", project_code: "B", project_label: "BB項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    all_subjects: [
      { record_id: "s_a_qa88", code: "QA88", name: "舊科目", label: "QA88舊科目", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: false },
      { record_id: "s_b_qa88", code: "QA88", name: "新科目", label: "QA88新科目", project_code: "B", project_label: "BB項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_a_qa99", code: "QA99", name: "舊科目99", label: "QA99舊科目99", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 20, is_active: false },
      { record_id: "s_b_qa99", code: "QA99", name: "新科目99", label: "QA99新科目99", project_code: "B", project_label: "BB項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    items: [
      {
        record_id: "e_qa88", seq: 1, ym: "202512", date: "2025-12-15",
        project_code: "A", project_name: "A項目", project_label: "AA項目",
        subject_record_id: "s_a_qa88", subject_code: "QA88", subject_name: "舊科目", subject_label: "QA88舊科目",
        summary: "已關帳舊流水", voucher: "無", txn_type: "支出", amount: 85, channel: "零用金",
        vendor: "", payer: "", note: "", attachments: [],
      },
      {
        record_id: "e_qa99", seq: 2, ym: "202601", date: "2026-01-10",
        project_code: "A", project_name: "A項目", project_label: "AA項目",
        subject_record_id: "", subject_code: "QA99", subject_name: "舊科目99", subject_label: "QA99舊科目99",
        summary: "未關帳舊流水", voucher: "無", txn_type: "支出", amount: 50, channel: "零用金",
        vendor: "", payer: "", note: "原備註", attachments: [],
      },
    ],
    yms: ["202601", "202512"],
    vendors: [],
    payers: ["BOSS"],
    channels: ["零用金"],
    vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] },
    ts: "2026-12-30 00:00:00",
  };

  let lastUpdateBody = null;
  const { sandbox, getEl, drawers } = createCashflowSandbox((method, pathname, body) => {
    if (pathname === "/api/cashflow") return payloadData;
    if (pathname === "/api/cashflow/update") {
      lastUpdateBody = body;
      return { ok: true, record_id: body.record_id };
    }
    return { ok: true };
  });

  await sandbox.loadCashflow(true);

  // Legacy notice banner rendered when legacy_expense_count = 1
  assert.match(getEl("cfLegacyNotice").innerHTML, /1.*17 雜支帳本/);

  // Summary groups QA88 under A / 舊科目 (85元), NOT B / 新科目
  const sumData = sandbox.cfBuildSummaryData({ applyViewFilters: true });
  const qa88Row = sumData.subjRows.find((r) => r.code === "QA88");
  assert.ok(qa88Row, "QA88 row should exist");
  assert.equal(qa88Row.project_code, "A");
  assert.equal(qa88Row.name, "舊科目");
  assert.equal(qa88Row.exp, 85);

  // Drill-down from QA88 (A, 舊科目) yields 1 entry (85元), NOT 0
  sandbox.cfDrillToList({ year: "", ym: "", proj: qa88Row.project_code, subj: qa88Row.code, subjName: qa88Row.name });
  const drilled = sandbox.cfListFiltered();
  assert.equal(drilled.length, 1);
  assert.equal(drilled[0].record_id, "e_qa88");
  assert.equal(drilled[0].amount, 85);

  // CSV also lists QA88 under A / A項目 / 舊科目
  const csvRes = sandbox.buildCfSummaryCsvContent("visible");
  assert.match(csvRes.csv, /QA88,舊科目,A,A項目,0\.00,85\.00,-85\.00,1/);

  // Edit QA99 (only changing note) preserves project_code=A & keep_subject_snapshot=true
  await sandbox.openCfEntryForm("e_qa99");
  const dr = drawers.at(-1);
  getEl("cfFNote").value = "只改備註";
  assert.equal(await dr.onSave(), true);
  assert.equal(lastUpdateBody.record.project_code, "A");
  assert.equal(lastUpdateBody.record.subject_code, "QA99");
  assert.equal(lastUpdateBody.record.keep_subject_snapshot, true);
  assert.equal(lastUpdateBody.record.note, "只改備註");
});

test("Issue 3 & 6: Summary drill-down preserves year+project+subject intersection and keyword filter applies to visible CSV", async () => {
  const payloadData = {
    ok: true,
    legacy_expense_count: 0,
    projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    all_projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    subjects: [
      { record_id: "s_a1", code: "A001", name: "科目一", label: "A001科目一", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_a2", code: "A002", name: "科目二", label: "A002科目二", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    all_subjects: [
      { record_id: "s_a1", code: "A001", name: "科目一", label: "A001科目一", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_a2", code: "A002", name: "科目二", label: "A002科目二", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    items: [
      { record_id: "e1", seq: 1, ym: "202506", date: "2025-06-01", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_code: "A001", subject_name: "科目一", subject_label: "A001科目一", summary: "2025 A001", voucher: "無", txn_type: "支出", amount: 100, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      { record_id: "e2", seq: 2, ym: "202603", date: "2026-03-10", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_code: "A001", subject_name: "科目一", subject_label: "A001科目一", summary: "2026 A001", voucher: "無", txn_type: "支出", amount: 220, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      { record_id: "e3", seq: 3, ym: "202604", date: "2026-04-12", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_code: "A002", subject_name: "科目二", subject_label: "A002科目二", summary: "2026 A002", voucher: "無", txn_type: "支出", amount: 300, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
    ],
    yms: ["202604", "202603", "202506"],
    vendors: [], payers: [], channels: ["零用金"], vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] },
    ts: "2026-12-30 00:00:00",
  };

  const { sandbox, getEl } = createCashflowSandbox(() => payloadData);
  await sandbox.loadCashflow(true);

  // Set summary filters: year=2026, ym="", proj=A, subj=A001
  getEl("cfSumYear").value = "2026";
  getEl("cfSumYm").value = "";
  getEl("cfSumProj").value = "A";
  getEl("cfSumSubj").value = "A001";
  const sum = sandbox.cfBuildSummaryData({ applyViewFilters: true });
  assert.equal(sum.items.length, 1);
  assert.equal(sum.projRows[0].exp, 220);

  // Drill from Project row A (must carry year=2026 & subj=A001!)
  sandbox.cfDrillToList({ year: "2026", ym: "", proj: "A", subj: "A001" });
  assert.equal(getEl("cfYear").value, "2026");
  assert.equal(getEl("cfProj").value, "A");
  assert.equal(getEl("cfSubj").value, "A001");
  let listRows = sandbox.cfListFiltered();
  assert.equal(listRows.length, 1);
  assert.equal(listRows[0].record_id, "e2");

  // Drill from Subject row A001 (must carry year=2026 & proj=A!)
  sandbox.cfDrillToList({ year: "2026", ym: "", proj: "A", subj: "A001", subjName: "科目一" });
  listRows = sandbox.cfListFiltered();
  assert.equal(listRows.length, 1);
  assert.equal(listRows[0].record_id, "e2");

  // Issue 6: Keyword A001 filters visible CSV subject section, while "all" exports both A001 & A002
  getEl("cfSumYear").value = "";
  getEl("cfSumProj").value = "";
  getEl("cfSumSubj").value = "";
  getEl("cfSumQ").value = "A001";
  const csvVisible = sandbox.buildCfSummaryCsvContent("visible").csv;
  assert.match(csvVisible, /A001,科目一/);
  assert.doesNotMatch(csvVisible, /A002,科目二/);

  const csvAll = sandbox.buildCfSummaryCsvContent("all").csv;
  assert.match(csvAll, /A001,科目一/);
  assert.match(csvAll, /A002,科目二/);
});

test("Issue 4, 5 & 7: Strict ym validation, exact ROUND_HALF_UP FX calc vs manual override, and idempotent client_request_id", async () => {
  const payloadData = {
    ok: true, legacy_expense_count: 0,
    projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    all_projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    subjects: [{ record_id: "s_a1", code: "A001", name: "科目一", label: "A001科目一", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true }],
    all_subjects: [{ record_id: "s_a1", code: "A001", name: "科目一", label: "A001科目一", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true }],
    items: [], yms: [], vendors: [], payers: [], channels: ["零用金"], vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] }, ts: "2026-12-30",
  };

  let failOnce = true;
  const createBodies = [];
  const { sandbox, getEl, drawers, toasts } = createCashflowSandbox((method, pathname, body) => {
    if (pathname === "/api/cashflow") return payloadData;
    if (pathname === "/api/cashflow/create") {
      createBodies.push(body);
      if (failOnce) {
        failOnce = false;
        return { __throw: "network timeout" };
      }
      return { ok: true, record_id: "cf_new_1" };
    }
    return { ok: true };
  });

  await sandbox.loadCashflow(true);

  // Exact BigInt half-up FX boundary checks
  assert.equal(sandbox.cfCalcFxTwd("1", "32.025"), "32.03");
  assert.equal(sandbox.cfCalcFxTwd("1", "32.005"), "32.01");
  assert.equal(sandbox.cfCalcFxTwd("1", "32.015"), "32.02");
  assert.equal(sandbox.cfCalcFxTwd("15593", "4.98"), "77653.14");
  assert.equal(sandbox.cfParseStrictYm("20261"), null);
  assert.equal(sandbox.cfParseStrictYm("202613"), null);
  assert.equal(sandbox.cfParseStrictYm("2026-07"), "202607");
  assert.equal(sandbox.cfParseStrictYm(""), "");

  // Open new entry form
  await sandbox.openCfEntryForm("", "支出");
  const dr = drawers.at(-1);
  getEl("cfFDate").value = "2026-08-01";
  getEl("cfFProj").value = "A";
  getEl("cfFProj").dispatchEvent("change");
  getEl("cfFSubj").value = "A001";

  // Issue 4: invalid ym "20261" rejected client-side
  getEl("cfFYm").value = "20261";
  getEl("cfFAmt").value = "100";
  assert.equal(await dr.onSave(), false);
  assert.equal(createBodies.length, 0);
  assert.equal(toasts.at(-1).err, true);

  // Issue 5: FX auto-calc 1 * 32.025 -> 32.03 (auto_fx)
  getEl("cfFYm").value = "202607"; // cross-period valid ym
  getEl("cfFAmt").value = "";
  getEl("cfFAmt").dispatchEvent("input"); // reset manual override
  getEl("cfFOrigCur").value = "USD";
  getEl("cfFOrigAmt").value = "1";
  getEl("cfFFxRate").value = "32.025";
  getEl("cfFFxRate").dispatchEvent("input");
  assert.equal(getEl("cfFAmt").value, "32.03");

  // Issue 7: Network failure on first attempt, retry reuses SAME client_request_id!
  assert.equal(await dr.onSave(), false);
  assert.equal(createBodies.length, 1);
  const reqId1 = createBodies[0].client_request_id;
  assert.ok(reqId1 && reqId1.startsWith("cfreq_"));
  assert.equal(createBodies[0].record.amount, "32.03");
  assert.equal(createBodies[0].record.amount_mode, "auto_fx");
  assert.equal(createBodies[0].record.ym, "202607");

  assert.equal(await dr.onSave(), true);
  assert.equal(createBodies.length, 2);
  assert.equal(createBodies[1].client_request_id, reqId1);
});

test("R2: Clearing orig_amt, fx_rate, or disabling orig_cur clears stale auto_fx TWD while preserving explicit manual TWD", async () => {
  const payloadData = {
    ok: true, legacy_expense_count: 0,
    projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    all_projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    subjects: [{ record_id: "s_a1", code: "A001", name: "科目一", label: "A001科目一", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true }],
    all_subjects: [{ record_id: "s_a1", code: "A001", name: "科目一", label: "A001科目一", project_code: "A", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true }],
    items: [], yms: [], vendors: [], payers: [], channels: ["零用金"], vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] }, ts: "2026-12-30",
  };
  const savedBodies = [];
  const { sandbox, getEl, drawers } = createCashflowSandbox((method, pathname, body) => {
    if (pathname === "/api/cashflow") return payloadData;
    if (pathname === "/api/cashflow/create") { savedBodies.push(body); return { ok: true, record_id: "cf_r2" }; }
    return { ok: true };
  });
  await sandbox.loadCashflow(true);
  await sandbox.openCfEntryForm("", "支出");
  const dr = drawers.at(-1);
  getEl("cfFDate").value = "2026-08-01";
  getEl("cfFYm").value = "202608";
  getEl("cfFProj").value = "A";
  getEl("cfFProj").dispatchEvent("change");
  getEl("cfFSubj").value = "A001";

  // 1) USD 100 * 32.025 -> auto fills 3202.50
  getEl("cfFOrigCur").value = "USD";
  getEl("cfFOrigAmt").value = "100";
  getEl("cfFFxRate").value = "32.025";
  getEl("cfFFxRate").dispatchEvent("input");
  assert.equal(getEl("cfFAmt").value, "3202.50");

  // 2) Clear orig_amt -> must clear auto-calculated 3202.50 and reject save!
  getEl("cfFOrigAmt").value = "";
  getEl("cfFOrigAmt").dispatchEvent("input");
  assert.equal(getEl("cfFAmt").value, "");
  assert.equal(await dr.onSave(), false);
  assert.equal(savedBodies.length, 0);

  // 3) Re-fill orig_amt, then clear fx_rate -> must clear auto-calculated 3202.50 and reject save!
  getEl("cfFOrigAmt").value = "100";
  getEl("cfFOrigAmt").dispatchEvent("input");
  assert.equal(getEl("cfFAmt").value, "3202.50");
  getEl("cfFFxRate").value = "";
  getEl("cfFFxRate").dispatchEvent("input");
  assert.equal(getEl("cfFAmt").value, "");
  assert.equal(await dr.onSave(), false);
  assert.equal(savedBodies.length, 0);

  // 4) Re-fill fx_rate, then disable orig_cur -> must clear auto-calculated 3202.50 and reject save!
  getEl("cfFFxRate").value = "32.025";
  getEl("cfFFxRate").dispatchEvent("input");
  assert.equal(getEl("cfFAmt").value, "3202.50");
  getEl("cfFOrigCur").value = "";
  getEl("cfFOrigCur").dispatchEvent("change");
  assert.equal(getEl("cfFAmt").value, "");
  assert.equal(await dr.onSave(), false);
  assert.equal(savedBodies.length, 0);

  // 5) Explicitly type manual 3500, then disable orig_cur -> 3500 is preserved and saves cleanly!
  getEl("cfFOrigCur").value = "USD";
  getEl("cfFOrigAmt").value = "100";
  getEl("cfFFxRate").value = "32.025";
  getEl("cfFFxRate").dispatchEvent("input");
  getEl("cfFAmt").value = "3500";
  getEl("cfFAmt").dispatchEvent("input");
  getEl("cfFOrigCur").value = "";
  getEl("cfFOrigCur").dispatchEvent("change");
  assert.equal(getEl("cfFAmt").value, "3500");
  assert.equal(await dr.onSave(), true);
  assert.equal(savedBodies.length, 1);
  assert.equal(savedBodies[0].record.amount, "3500");
  assert.equal(savedBodies[0].record.amount_mode, "manual");
});

test("R3 & R4: Same-code cross-project filter behaves identically on list & summary; renamed project preserves historical snapshot in UI & CSV", async () => {
  const payloadData = {
    ok: true, legacy_expense_count: 0,
    projects: [
      { record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true },
      { record_id: "p_B", code: "B", name: "B項目", label: "BB項目", sort_order: 20, is_active: true },
      { record_id: "p_T9", code: "T9", name: "改名項目", label: "T9改名項目", sort_order: 30, is_active: true },
    ],
    all_projects: [
      { record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true },
      { record_id: "p_B", code: "B", name: "B項目", label: "BB項目", sort_order: 20, is_active: true },
      { record_id: "p_T9", code: "T9", name: "改名項目", label: "T9改名項目", sort_order: 30, is_active: true },
    ],
    subjects: [
      { record_id: "s_b_qa88", code: "QA88", name: "新科目", label: "QA88新科目", project_code: "B", project_name: "B項目", project_label: "BB項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_t901", code: "T901", name: "測試科目", label: "T901測試科目", project_code: "T9", project_name: "改名項目", project_label: "T9改名項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    all_subjects: [
      { record_id: "s_a_qa88", code: "QA88", name: "舊科目", label: "QA88舊科目", project_code: "A", project_name: "A項目", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: false },
      { record_id: "s_b_qa88", code: "QA88", name: "新科目", label: "QA88新科目", project_code: "B", project_name: "B項目", project_label: "BB項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_t901", code: "T901", name: "測試科目", label: "T901測試科目", project_code: "T9", project_name: "改名項目", project_label: "T9改名項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    items: [
      { record_id: "e_a", seq: 1, ym: "202512", date: "2025-12-01", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_code: "QA88", subject_name: "舊科目", subject_label: "QA88舊科目", summary: "A85", voucher: "無", txn_type: "支出", amount: 85, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      { record_id: "e_b", seq: 2, ym: "202512", date: "2025-12-02", project_code: "B", project_name: "B項目", project_label: "BB項目", subject_code: "QA88", subject_name: "新科目", subject_label: "QA88新科目", summary: "B15", voucher: "無", txn_type: "支出", amount: 15, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      { record_id: "e_t9", seq: 3, ym: "202507", date: "2025-07-05", project_code: "T9", project_name: "原項目", project_label: "T9原項目", subject_code: "T901", subject_name: "測試科目", subject_label: "T901測試科目", summary: "T9關帳", voucher: "無", txn_type: "支出", amount: 370, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
    ],
    yms: ["202512", "202507"], vendors: [], payers: [], channels: ["零用金"], vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] }, ts: "2026-12-30",
  };

  const { sandbox, getEl } = createCashflowSandbox(() => payloadData);
  await sandbox.loadCashflow(true);

  // R3: Both #cfSubj and #cfSumSubj expose explicit cross-project & per-project options for QA88
  const listOptVals = getEl("cfSubj").options.map((o) => o.value);
  const sumOptVals = getEl("cfSumSubj").options.map((o) => o.value);
  assert.deepEqual(listOptVals, sumOptVals);
  assert.ok(listOptVals.includes("QA88"));
  assert.ok(listOptVals.includes("A\x1fQA88"));
  assert.ok(listOptVals.includes("B\x1fQA88"));

  // Selecting cross-project "QA88" yields 100 on BOTH list and summary
  getEl("cfProj").value = "";
  getEl("cfSubj").value = "QA88";
  getEl("cfSubj").dispatchEvent("change");
  getEl("cfSumProj").value = "";
  getEl("cfSumSubj").value = "QA88";
  getEl("cfSumSubj").dispatchEvent("change");
  assert.equal(getEl("cfProj").value, "");
  assert.equal(getEl("cfSumProj").value, "");
  assert.equal(sandbox.cfListFiltered().reduce((s, r) => s + r.amount, 0), 100);
  assert.equal(sandbox.cfSumSourceItems().reduce((s, r) => s + r.amount, 0), 100);

  // Selecting per-project "A\x1fQA88" syncs project to A and yields 85 on BOTH list and summary
  getEl("cfSubj").value = "A\x1fQA88";
  getEl("cfSubj").dispatchEvent("change");
  getEl("cfSumSubj").value = "A\x1fQA88";
  getEl("cfSumSubj").dispatchEvent("change");
  assert.equal(getEl("cfProj").value, "A");
  assert.equal(getEl("cfSumProj").value, "A");
  assert.equal(sandbox.cfListFiltered().reduce((s, r) => s + r.amount, 0), 85);
  assert.equal(sandbox.cfSumSourceItems().reduce((s, r) => s + r.amount, 0), 85);

  // R4: Renamed project T9 keeps "原項目" in project summary, subject summary, and CSV!
  getEl("cfSumProj").value = "";
  sandbox.fillCfSumSubjFilter("", "");
  const sum = sandbox.cfBuildSummaryData({ applyViewFilters: true });
  const t9Proj = sum.projRows.find((r) => r.code === "T9");
  assert.equal(t9Proj.name, "原項目");
  assert.equal(t9Proj.exp, 370);
  const t9Subj = sum.subjRows.find((r) => r.code === "T901");
  assert.equal(t9Subj.project_name, "原項目");
  assert.equal(t9Subj.project_label, "T9原項目");
  const csv = sandbox.buildCfSummaryCsvContent("visible").csv;
  assert.match(csv, /T9,原項目,0\.00,370\.00,-370\.00,1/);
  assert.doesNotMatch(csv, /T9,改名項目/);
});

test("V03-01, V03-02 & V03-03: Renamed subject explicit re-select works (with or without subject_record_id), CSV subject section includes project_name, and drill-down shows snapshot filter banner", async () => {
  const payloadData = {
    ok: true, legacy_expense_count: 0,
    projects: [
      { record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true },
      { record_id: "p_T9", code: "T9", name: "改名項目", label: "T9改名項目", sort_order: 20, is_active: true },
    ],
    all_projects: [
      { record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true },
      { record_id: "p_T9", code: "T9", name: "改名項目", label: "T9改名項目", sort_order: 20, is_active: true },
    ],
    subjects: [
      { record_id: "s_a001", code: "A001", name: "新版取貨代付", label: "A001新版取貨代付", project_code: "A", project_name: "A項目", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_qa79", code: "QA79", name: "固定科目", label: "QA79固定科目", project_code: "T9", project_name: "改名項目", project_label: "T9改名項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    all_subjects: [
      { record_id: "s_a001", code: "A001", name: "新版取貨代付", label: "A001新版取貨代付", project_code: "A", project_name: "A項目", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_qa79", code: "QA79", name: "固定科目", label: "QA79固定科目", project_code: "T9", project_name: "改名項目", project_label: "T9改名項目", txn_scope: "both", sort_order: 20, is_active: true },
    ],
    items: [
      // 舊版升級紀錄（無 subject_record_id）
      { record_id: "e_leg_a1", seq: 1, ym: "202601", date: "2026-01-10", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_record_id: "", subject_code: "A001", subject_name: "取貨代付", subject_label: "A001取貨代付", summary: "舊流水", voucher: "無", txn_type: "支出", amount: 110, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      // 新版已有 subject_record_id 但主檔已改名
      { record_id: "e_new_a1", seq: 2, ym: "202601", date: "2026-01-11", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_record_id: "s_a001", subject_code: "A001", subject_name: "取貨代付", subject_label: "A001取貨代付", summary: "新流水主檔改名", voucher: "無", txn_type: "支出", amount: 120, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      // 跨改名兩期相同金額（370 vs 370）與不同金額驗證
      { record_id: "e_t9_old", seq: 3, ym: "202507", date: "2025-07-05", project_code: "T9", project_name: "原項目", project_label: "T9原項目", subject_record_id: "s_qa79", subject_code: "QA79", subject_name: "固定科目", subject_label: "QA79固定科目", summary: "改名前", voucher: "無", txn_type: "支出", amount: 370, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      { record_id: "e_t9_new", seq: 4, ym: "202508", date: "2025-08-05", project_code: "T9", project_name: "改名項目", project_label: "T9改名項目", subject_record_id: "s_qa79", subject_code: "QA79", subject_name: "固定科目", subject_label: "QA79固定科目", summary: "改名後", voucher: "無", txn_type: "支出", amount: 370, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
    ],
    yms: ["202601", "202508", "202507"], vendors: [], payers: [], channels: ["零用金"], vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] }, ts: "2026-12-30",
  };

  const updateBodies = [];
  const { sandbox, getEl, drawers } = createCashflowSandbox((method, pathname, body) => {
    if (pathname === "/api/cashflow") return payloadData;
    if (pathname === "/api/cashflow/update") {
      updateBodies.push(body);
      return { ok: true, record_id: body.record_id };
    }
    return { ok: true };
  });

  await sandbox.loadCashflow(true);

  // V03-01a: Legacy entry without subject_record_id defaults to historical option; note-only edit keeps snapshot
  await sandbox.openCfEntryForm("e_leg_a1");
  let dr = drawers.at(-1);
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  getEl("cfFNote").value = "只改備註";
  assert.equal(await dr.onSave(), true);
  assert.equal(updateBodies.at(-1).record.subject_code, "A001");
  assert.equal(updateBodies.at(-1).record.keep_subject_snapshot, true);

  // V03-01b: Explicitly selecting active "A001 新版取貨代付" sends keep_subject_snapshot=false & s_a001!
  await sandbox.openCfEntryForm("e_leg_a1");
  dr = drawers.at(-1);
  getEl("cfFSubj").value = "A001";
  assert.equal(await dr.onSave(), true);
  assert.equal(updateBodies.at(-1).record.subject_code, "A001");
  assert.equal(updateBodies.at(-1).record.subject_record_id, "s_a001");
  assert.equal(updateBodies.at(-1).record.keep_subject_snapshot, false);

  // V03-01c: New entry WITH subject_record_id after master rename ALSO defaults to historical option!
  await sandbox.openCfEntryForm("e_new_a1");
  dr = drawers.at(-1);
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  // Explicitly selecting active "A001 新版取貨代付" sends keep_subject_snapshot=false
  getEl("cfFSubj").value = "A001";
  assert.equal(await dr.onSave(), true);
  assert.equal(updateBodies.at(-1).record.keep_subject_snapshot, false);
  assert.equal(updateBodies.at(-1).record.subject_record_id, "s_a001");

  // V03-02: CSV subject section includes both project_code AND project_name, distinguishing equal amounts (370 vs 370)
  const csv = sandbox.buildCfSummaryCsvContent("visible").csv;
  assert.match(csv, /科目代碼,會計科目,項目代號,歸屬項目名稱,收入\(TWD\),支出\(TWD\),淨額\(TWD\),筆數/);
  assert.match(csv, /QA79,固定科目,T9,原項目,0\.00,370\.00,-370\.00,1/);
  assert.match(csv, /QA79,固定科目,T9,改名項目,0\.00,370\.00,-370\.00,1/);

  // V03-03: Drilling into T9 原項目 vs T9 改名項目 shows clear snapshot filter bar & exact entries
  sandbox.cfDrillToList({ year: "", ym: "", proj: "T9", projName: "原項目", subj: "QA79", subjName: "固定科目" });
  assert.equal(sandbox.cfListFiltered().length, 1);
  assert.equal(sandbox.cfListFiltered()[0].record_id, "e_t9_old");
  assert.match(getEl("cfSnapFilterBar").innerHTML, /T9 原項目/);
  assert.match(getEl("cfSnapFilterBar").innerHTML, /現行主檔名稱：改名項目/);

  sandbox.cfDrillToList({ year: "", ym: "", proj: "T9", projName: "改名項目", subj: "QA79", subjName: "固定科目" });
  assert.equal(sandbox.cfListFiltered().length, 1);
  assert.equal(sandbox.cfListFiltered()[0].record_id, "e_t9_new");
  assert.match(getEl("cfSnapFilterBar").innerHTML, /T9 改名項目/);

  // Clearing snapshot filter shows both 370 + 370 = 2 entries
  assert.match(getEl("cfSnapFilterBar").innerHTML, />清除名稱篩選 ×</);
  getEl("cfClearSnapFilter").dispatchEvent("click");
  assert.equal(sandbox.cfListFiltered().length, 2);
  assert.equal(getEl("cfSnapFilterBar").style.display, "none");
});

test("V04-01: Toggling txn_type back and forth preserves historical subject option unless user explicitly re-selects active subject", async () => {
  const payloadData = {
    ok: true, legacy_expense_count: 0,
    projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    all_projects: [{ record_id: "p_A", code: "A", name: "A項目", label: "AA項目", sort_order: 10, is_active: true }],
    subjects: [
      { record_id: "s_a1", code: "A001", name: "第三版取貨代付", label: "A001第三版取貨代付", project_code: "A", project_name: "A項目", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_a2", code: "A002", name: "新版僅支出", label: "A002新版僅支出", project_code: "A", project_name: "A項目", project_label: "AA項目", txn_scope: "expense", sort_order: 20, is_active: true },
    ],
    all_subjects: [
      { record_id: "s_a1", code: "A001", name: "第三版取貨代付", label: "A001第三版取貨代付", project_code: "A", project_name: "A項目", project_label: "AA項目", txn_scope: "both", sort_order: 10, is_active: true },
      { record_id: "s_a2", code: "A002", name: "新版僅支出", label: "A002新版僅支出", project_code: "A", project_name: "A項目", project_label: "AA項目", txn_scope: "expense", sort_order: 20, is_active: true },
    ],
    items: [
      { record_id: "e_exp_id", seq: 1, ym: "202601", date: "2026-01-10", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_record_id: "s_a1", subject_code: "A001", subject_name: "新版取貨代付", subject_label: "A001新版取貨代付", summary: "支出有ID", voucher: "無", txn_type: "支出", amount: 110, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      { record_id: "e_inc_noid", seq: 2, ym: "202601", date: "2026-01-11", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_record_id: "", subject_code: "A001", subject_name: "舊版收入名", subject_label: "A001舊版收入名", summary: "收入無ID", voucher: "無", txn_type: "收入", amount: 220, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
      { record_id: "e_exp_only", seq: 3, ym: "202601", date: "2026-01-12", project_code: "A", project_name: "A項目", project_label: "AA項目", subject_record_id: "s_a2", subject_code: "A002", subject_name: "舊版僅支出", subject_label: "A002舊版僅支出", summary: "僅支出科目", voucher: "無", txn_type: "支出", amount: 330, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
    ],
    yms: ["202601"], vendors: [], payers: [], channels: ["零用金"], vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] }, ts: "2026-12-30",
  };
  const updateBodies = [];
  const { sandbox, getEl, drawers } = createCashflowSandbox((method, pathname, body) => {
    if (pathname === "/api/cashflow") return payloadData;
    if (pathname === "/api/cashflow/update") { updateBodies.push(body); return { ok: true, record_id: body.record_id }; }
    return { ok: true };
  });
  await sandbox.loadCashflow(true);

  // 1) 支出（有 ID）: 點「收入」再切回「支出」，未改選科目 -> 保持原歷史科目並送 keep_subject_snapshot=true
  await sandbox.openCfEntryForm("e_exp_id");
  let dr = drawers.at(-1);
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  dr.typeBtns[1].dispatchEvent("click"); // 收入
  dr.typeBtns[0].dispatchEvent("click"); // 切回支出
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  getEl("cfFNote").value = "來回切換只改備註";
  assert.equal(await dr.onSave(), true);
  assert.equal(updateBodies.at(-1).record.keep_subject_snapshot, true);
  assert.equal(updateBodies.at(-1).record.subject_code, "A001");

  // 2) 收入（無 ID）: 點「支出」再切回「收入」，未改選科目 -> 保持原歷史科目並送 keep_subject_snapshot=true
  await sandbox.openCfEntryForm("e_inc_noid");
  dr = drawers.at(-1);
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  dr.typeBtns[0].dispatchEvent("click"); // 支出
  dr.typeBtns[1].dispatchEvent("click"); // 切回收入
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  assert.equal(await dr.onSave(), true);
  assert.equal(updateBodies.at(-1).record.keep_subject_snapshot, true);

  // 3) 僅限支出科目: 點「收入」被清空，切回「支出」自動恢復原歷史科目
  await sandbox.openCfEntryForm("e_exp_only");
  dr = drawers.at(-1);
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  dr.typeBtns[1].dispatchEvent("click"); // 收入 -> 僅支出科目清空
  dr.typeBtns[0].dispatchEvent("click"); // 切回支出 -> 恢復原歷史科目
  assert.equal(getEl("cfFSubj").value, "__cf_hist__");
  assert.equal(await dr.onSave(), true);
  assert.equal(updateBodies.at(-1).record.keep_subject_snapshot, true);

  // 4) 使用者明確手動改選現行「第三版取貨代付」後再來回切換方向 -> 仍保留現行選擇並送 keep_subject_snapshot=false
  await sandbox.openCfEntryForm("e_exp_id");
  dr = drawers.at(-1);
  getEl("cfFSubj").value = "A001";
  getEl("cfFSubj").dispatchEvent("change");
  dr.typeBtns[1].dispatchEvent("click"); // 收入
  dr.typeBtns[0].dispatchEvent("click"); // 切回支出
  assert.equal(getEl("cfFSubj").value, "A001");
  assert.equal(await dr.onSave(), true);
  assert.equal(updateBodies.at(-1).record.keep_subject_snapshot, false);
  assert.equal(updateBodies.at(-1).record.subject_record_id, "s_a1");
});

test("V04-02: Zero-entry renamed project/subject summary rows drill down to 0 entries instead of leaking old-name entries", async () => {
  const payloadData = {
    ok: true, legacy_expense_count: 0,
    projects: [{ record_id: "p_T7", code: "T7", name: "改名項目", label: "T7改名項目", sort_order: 10, is_active: true }],
    all_projects: [{ record_id: "p_T7", code: "T7", name: "改名項目", label: "T7改名項目", sort_order: 10, is_active: true }],
    subjects: [{ record_id: "s_t701", code: "T701", name: "固定科目", label: "T701固定科目", project_code: "T7", project_name: "改名項目", project_label: "T7改名項目", txn_scope: "both", sort_order: 10, is_active: true }],
    all_subjects: [{ record_id: "s_t701", code: "T701", name: "固定科目", label: "T701固定科目", project_code: "T7", project_name: "改名項目", project_label: "T7改名項目", txn_scope: "both", sort_order: 10, is_active: true }],
    items: [
      { record_id: "e_t7_old", seq: 1, ym: "202506", date: "2025-06-10", project_code: "T7", project_name: "原項目", project_label: "T7原項目", subject_record_id: "s_t701", subject_code: "T701", subject_name: "固定科目", subject_label: "T701固定科目", summary: "改名前380", voucher: "無", txn_type: "支出", amount: 380, channel: "零用金", vendor: "", payer: "", note: "", attachments: [] },
    ],
    yms: ["202506"], vendors: [], payers: [], channels: ["零用金"], vouchers: ["無"],
    options: { payer: [], channel: [], voucher: [] }, ts: "2026-12-30",
  };
  const { sandbox, getEl } = createCashflowSandbox(() => payloadData);
  await sandbox.loadCashflow(true);
  getEl("cfSumNonZero").checked = false;

  const clickProjRow = (code, name) => {
    const fakeHit = { dataset: { cfDrillProj: code, cfDrillProjName: name } };
    getEl("tbCfProjSum").dispatchEvent("click", { target: { closest: () => fakeHit } });
  };
  const clickSubjRow = (code, name, projCode, projName) => {
    const fakeHit = { dataset: { cfDrillSubj: code, cfDrillSubjName: name, cfDrillProj: projCode, cfDrillProjName: projName } };
    getEl("tbCfSubjSum").dispatchEvent("click", { target: { closest: () => fakeHit } });
  };

  // 1) 未新增任何交易前：點 0 筆的「改名項目」列（項目頁與科目頁）皆必須為 0 筆，不可混入 380 元舊帳！
  clickProjRow("T7", "改名項目");
  assert.equal(sandbox.cfListFiltered().length, 0);
  clickSubjRow("T701", "固定科目", "T7", "改名項目");
  assert.equal(sandbox.cfListFiltered().length, 0);

  // 2) 點 1 筆的「原項目」列（項目頁與科目頁）皆只顯示 380 元
  clickProjRow("T7", "原項目");
  assert.equal(sandbox.cfListFiltered().length, 1);
  assert.equal(sandbox.cfListFiltered()[0].amount, 380);
  clickSubjRow("T701", "固定科目", "T7", "原項目");
  assert.equal(sandbox.cfListFiltered().length, 1);
  assert.equal(sandbox.cfListFiltered()[0].amount, 380);

  // 3) 補入改名後 480 元新交易後再核對兩列
  payloadData.items.push({
    record_id: "e_t7_new", seq: 2, ym: "202601", date: "2026-01-05",
    project_code: "T7", project_name: "改名項目", project_label: "T7改名項目",
    subject_record_id: "s_t701", subject_code: "T701", subject_name: "固定科目", subject_label: "T701固定科目",
    summary: "改名後480", voucher: "無", txn_type: "支出", amount: 480, channel: "零用金",
    vendor: "", payer: "", note: "", attachments: [],
  });
  await sandbox.loadCashflow(true);
  clickProjRow("T7", "原項目");
  assert.deepEqual(sandbox.cfListFiltered().map((x) => x.amount), [380]);
  clickProjRow("T7", "改名項目");
  assert.deepEqual(sandbox.cfListFiltered().map((x) => x.amount), [480]);
  clickSubjRow("T701", "固定科目", "T7", "改名項目");
  assert.deepEqual(sandbox.cfListFiltered().map((x) => x.amount), [480]);
});
