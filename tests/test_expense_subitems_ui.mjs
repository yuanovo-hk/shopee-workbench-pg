// 前端單帳套清理 + 雜支細項管理完整回歸測試
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");

function makeEl(id, tag = "div") {
  const listeners = {};
  return {
    id,
    tagName: tag.toUpperCase(),
    value: "",
    textContent: "",
    innerHTML: "",
    style: {},
    disabled: false,
    checked: false,
    readOnly: false,
    dataset: {},
    classList: {
      _set: new Set(),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      toggle(c, f) {
        if (f === undefined) {
          if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
        } else if (f) this._set.add(c); else this._set.delete(c);
      },
      contains(c) { return this._set.has(c); },
    },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    dispatch(ev, payload = {}) { (listeners[ev] || []).forEach((fn) => fn(payload)); },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    focus() {},
    select() {},
  };
}

function createExpenseSandbox(backend) {
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  };
  const storage = new Map();
  const toasts = [];
  const drawers = [];
  const apiCalls = [];
  let nextConfirmResult = true;

  const esc = (s) => String(s == null ? "" : s).replace(/[&<>'"]/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));

  const sandbox = {
    console,
    Date,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Set,
    Map,
    RegExp,
    JSON,
    Error,
    Promise,
    setTimeout,
    clearTimeout,
    API_BASE: "http://127.0.0.1:8766",
    _CK: "wb_pg_v1_",
    PERSON: [{ name: "營運商甲", role: "營運商" }],
    KIC: { tag: "", doc: "", chk: "", rem: "", coin: "", wd: "", act: "" },
    esc,
    ymLabel: (ym) => (ym ? `${ym.slice(0, 4)}-${ym.slice(4)}` : ""),
    _fmtIsoDate: (d) => {
      if (!d) return "2026-12-22";
      if (typeof d === "string") return d.replace(/\//g, "-").slice(0, 10);
      return "2026-12-22";
    },
    _parseIsoDate: (s) => s || "2026-12-22",
    _setTxt: (id, v) => { getEl(id).textContent = String(v ?? ""); },
    kpiCard: (o) => `<div class="kpi">${o.ttl}:${o.val}</div>`,
    pgRender: () => {},
    toast: (msg, err) => toasts.push({ msg, err: Boolean(err) }),
    go: () => {},
    closeDrawer: () => {},
    openDrawer: (title, sub, html, onSave) => {
      drawers.push({ title, sub, html, onSave });
    },
    uiConfirm: async (cOpts) => {
      drawers.push({ confirm: cOpts });
      return nextConfirmResult;
    },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    cacheLoad: (k) => {
      const raw = storage.get("wb_pg_v1_" + k);
      if (!raw) return null;
      const o = JSON.parse(raw);
      return o && o.d && o.d.ok ? o.d : null;
    },
    cacheSave: (k, d) => {
      storage.set("wb_pg_v1_" + k, JSON.stringify({ t: Date.now(), d }));
    },
    document: {
      getElementById: (id) => getEl(id),
      querySelectorAll: () => [],
    },
    fetch: async (url, fOpt = {}) => {
      const u = new URL(url);
      const method = (fOpt.method || "GET").toUpperCase();
      const body = fOpt.body ? JSON.parse(fOpt.body) : null;
      const res = await backend.handle(method, u.pathname, body);
      return { json: async () => res };
    },
    api: async (p, method = "GET", body = null) => {
      apiCalls.push({ path: p, method, body });
      return backend.handle(method, p, body);
    },
    _setConfirmResult: (v) => { nextConfirmResult = v; },
    _getEl: getEl,
    _toasts: toasts,
    _drawers: drawers,
    _storage: storage,
    _apiCalls: apiCalls,
  };

  vm.createContext(sandbox);
  const src = fs.readFileSync(path.join(ROOT, "static/js/pages/expense.js"), "utf8");
  vm.runInContext(src, sandbox, { filename: "expense.js" });
  const exported = vm.runInContext("({ EXP, EXP_SUB, expNormSub, expCleanSub, expBuildSubOptionsHtml })", sandbox);
  Object.assign(sandbox, exported);
  return sandbox;
}

function createFakeBackend() {
  let seq = 1;
  const norm = (s) => String(s || "").replace(/[\s\u3000\u00a0\u202f]+/g, " ").trim().toLowerCase();
  const subitems = [
    { record_id: "sub_1", name: "其他雜項", norm: norm("其他雜項"), sort_order: 10, is_active: true },
    { record_id: "sub_2", name: "郵資", norm: norm("郵資"), sort_order: 20, is_active: true },
    { record_id: "sub_3", name: "紙箱", norm: norm("紙箱"), sort_order: 30, is_active: true },
  ];
  const expenses = [
    {
      _rid: "exp_2025", code: "202512-雜-00001", ym: "202512", op: "營運商甲",
      cat: "雜支", date: "2025/12/10", sub: "其他雜項", cur: "RMB",
      amt: 150, rate: 1, twd: 0, eq_rmb: 150, card: "", note: "2025跨年歷史",
    },
    {
      _rid: "exp_fw", code: "202601-雜-00002", ym: "202601", op: "營運商甲",
      cat: "雜支", date: "2026/01/10", sub: "\u3000郵資\u3000", cur: "RMB",
      amt: 200, rate: 1, twd: 0, eq_rmb: 200, card: "", note: "前後全形空白舊帳",
    },
    {
      _rid: "exp_blank", code: "202601-雜-00003", ym: "202601", op: "營運商甲",
      cat: "雜支", date: "2026/01/11", sub: "", cur: "RMB",
      amt: 80, rate: 1, twd: 0, eq_rmb: 80, card: "", note: "空分類舊帳",
    },
  ];
  let pendingResolvers = [];

  const usageOf = (n) => expenses.filter((e) => norm(e.sub) === n).length;
  const activeList = () => subitems
    .filter((s) => s.is_active)
    .sort((a, b) => a.sort_order - b.sort_order)
    .map((s) => ({
      record_id: s.record_id,
      name: s.name,
      sort_order: s.sort_order,
      is_active: true,
      usage_count: usageOf(s.norm),
      created_at: "2026-12-22 02:00:00",
      updated_at: "2026-12-22 02:00:00",
    }));

  return {
    expenses,
    subitems,
    deferNextGetPath: null,
    releaseDeferred() {
      const list = pendingResolvers;
      pendingResolvers = [];
      list.forEach((fn) => fn());
    },
    async handle(method, pathname, body) {
      if (method === "GET" && (pathname === "/api/expense-subitems" || pathname === "/api/expenses")) {
        const makePayload = () => {
          const items = activeList();
          if (pathname === "/api/expense-subitems") {
            return {
              ok: true,
              items,
              active_count: items.length,
              inactive_count: subitems.filter((s) => !s.is_active).length,
              used_count: items.filter((x) => x.usage_count > 0).length,
              referenced_expense_count: items.reduce((a, x) => a + x.usage_count, 0),
              archived_referenced_count: 0,
            };
          }
          return {
            ok: true,
            items: expenses.map((e) => ({ ...e })),
            matrix: [
              { ym: "202601", op: "營運商甲", misc_n: 2, misc_twd: 0, misc_rmb: 280, chg_n: 0, chg_twd: 0, chg_rmb: 0, adv_n: 0, adv_rmb: 0, total_rmb: 280 },
              { ym: "202512", op: "營運商甲", misc_n: 1, misc_twd: 0, misc_rmb: 150, chg_n: 0, chg_twd: 0, chg_rmb: 0, adv_n: 0, adv_rmb: 0, total_rmb: 150 },
            ],
            yms: ["202601", "202512"],
            ops: ["營運商甲"],
            cats: ["雜支", "廣告充值", "預支"],
            subs: items.map((x) => x.name),
            cards: [],
            rates: {},
            rate_periods: [],
            spreads: [],
          };
        };
        if (this.deferNextGetPath === pathname) {
          this.deferNextGetPath = null;
          const payload = makePayload();
          await new Promise((resolve) => pendingResolvers.push(resolve));
          return payload;
        }
        return makePayload();
      }
      if (method === "POST" && pathname === "/api/expenses/update") {
        const ex = expenses.find((e) => e._rid === body?.record_id);
        if (!ex) return { ok: false, error: "not found" };
        if ("sub" in (body.record || {})) ex.sub = body.record.sub;
        ex.note = body.record.note;
        return { ok: true, record_id: ex._rid, fields: { 細項分類: ex.sub, 備註: ex.note } };
      }
      if (method === "POST" && pathname === "/api/expense-subitems/create") {
        const cleaned = String(body?.record?.name || "").replace(/[\s\u3000\u00a0\u202f]+/g, " ").trim();
        if (!cleaned) return { ok: false, error: "不可為空白" };
        const n = norm(cleaned);
        if (subitems.some((s) => s.is_active && s.norm === n)) return { ok: false, error: "已存在" };
        const row = { record_id: `sub_new_${seq++}`, name: cleaned, norm: n, sort_order: 100, is_active: true };
        subitems.push(row);
        return { ok: true, item: { ...row, usage_count: usageOf(n) } };
      }
      if (method === "POST" && pathname === "/api/expense-subitems/update") {
        const row = subitems.find((s) => s.record_id === body?.record_id && s.is_active);
        if (!row) return { ok: false, error: "not found" };
        const cleaned = String(body?.record?.name || "").replace(/[\s\u3000\u00a0\u202f]+/g, " ").trim();
        row.name = cleaned;
        row.norm = norm(cleaned);
        return { ok: true, item: { ...row, usage_count: usageOf(row.norm) }, history_modified: false };
      }
      if (method === "POST" && pathname === "/api/expense-subitems/delete") {
        const row = subitems.find((s) => s.record_id === body?.record_id && s.is_active);
        if (!row) return { ok: false, error: "not found" };
        row.is_active = false;
        return { ok: true, record_id: row.record_id, preserved_expense_count: usageOf(row.norm) };
      }
      return { ok: false, error: `unexpected ${method} ${pathname}` };
    },
  };
}

test("Frontend completely removed /api/bases, _ACTIVE_BASE, switchYear, and preserves narrow-screen wrapping", () => {
  const html = fs.readFileSync(path.join(ROOT, "workbench_ui.html"), "utf8");
  const css = fs.readFileSync(path.join(ROOT, "static/css/pages.css"), "utf8");
  const stateJs = fs.readFileSync(path.join(ROOT, "static/js/core/state_utils.js"), "utf8");
  const overviewJs = fs.readFileSync(path.join(ROOT, "static/js/pages/overview.js"), "utf8");
  const expenseJs = fs.readFileSync(path.join(ROOT, "static/js/pages/expense.js"), "utf8");
  const taxJs = fs.readFileSync(path.join(ROOT, "static/js/pages/tax.js"), "utf8");

  assert.doesNotMatch(stateJs, /\/api\/bases|_ACTIVE_BASE|_ACTIVE_YEAR|switchYear|loadBases|applyBaseInfo|openAddYearDrawer/);
  assert.doesNotMatch(overviewJs, /loadBases/);
  assert.doesNotMatch(expenseJs, /_ACTIVE_BASE|ledger_code|onExpenseLedgerReady/);
  assert.doesNotMatch(taxJs, /_ACTIVE_YEAR/);

  assert.match(html, /data-view="legacy-expense"[^>]*data-group="收支管理"[^>]*title="舊雜支帳本（唯讀）"/);
  assert.doesNotMatch(html, /id="expSubQuickName"[^>]*style="width:\d+px"/);
  assert.match(css, /#v-expense-sub \.top\{[^}]*flex-wrap:wrap[^}]*min-width:0/);
  assert.match(css, /@media \(max-width:540px\)\{[\s\S]*#expSubQuickName,#expSubQ,#expSubUsageFilter\{width:100%;flex:1 1 100%\}/);
});

test("Direct startup without /api/bases, full CRUD without ledger_code, Unicode whitespace, empty & fullwidth preservation, cross-year filter", async () => {
  const backend = createFakeBackend();
  const sb = createExpenseSandbox(backend);

  // 無須呼叫 /api/bases，直接載入即呈現跨年（202512 + 202601）與細項清單
  await sb.loadExpenses(false);
  await sb.loadExpenseSubitems(false);
  assert.deepEqual(sb.EXP.yms, ["202601", "202512"]);
  assert.ok(sb.EXP.subs.includes("紙箱"));

  // Unicode 空白正規化一致 & 拒絕純空白
  assert.equal(sb.expNormSub("\u00a0\u202f\u3000 "), "");
  assert.equal(sb.expNormSub("\u00a0郵\u202f\u3000資\u00a0"), "郵 資");
  sb._getEl("expSubQuickName").value = "\u00a0\u202f\u3000";
  await sb.quickCreateExpenseSubitem();
  assert.equal(sb._toasts.at(-1).err, true);

  // 新增細項不需帶 ledger_code
  sb._getEl("expSubQuickName").value = "  快遞費  ";
  await sb.quickCreateExpenseSubitem();
  const addCall = sb._apiCalls.find((c) => c.path === "/api/expense-subitems/create");
  assert.equal("ledger_code" in addCall.body, false);
  assert.ok(sb.EXP.subs.includes("快遞費"));

  // 編輯含前後全形空白「　郵資　」的歷史帳目僅改備註 → 原值保留不 strip
  const fwRec = sb.EXP.items.find((x) => x._rid === "exp_fw");
  sb.openExpenseEntryDrawer(fwRec);
  const fwDrawer = sb._drawers.at(-1);
  assert.match(fwDrawer.html, /<option value="\u3000郵資\u3000" selected>\u3000郵資\u3000（原值保留）<\/option>/);
  sb._getEl("ef_op").value = "營運商甲";
  sb._getEl("ef_ym").value = "202601";
  sb._getEl("ef_date").value = "2026-01-10";
  sb._getEl("ef_sub").value = "\u3000郵資\u3000";
  sb._getEl("ef_cur").value = "RMB";
  sb._getEl("ef_amt").value = "200";
  sb._getEl("ef_rate").value = "1";
  sb._getEl("ef_note").value = "僅改備註";
  assert.equal(await fwDrawer.onSave(), true);
  assert.equal(backend.expenses.find((e) => e._rid === "exp_fw").sub, "\u3000郵資\u3000");

  // 編輯空分類舊帳保留空值
  const blankRec = sb.EXP.items.find((x) => x._rid === "exp_blank");
  sb.openExpenseEntryDrawer(blankRec);
  assert.match(sb._drawers.at(-1).html, /<option value="" selected>（未指定／歷史空值）<\/option>/);

  // 跨年月份篩選僅作篩選、不切帳套
  sb._getEl("expMatYm").value = "202512";
  const mat25 = vm.runInContext("expMatFiltered()", sb);
  assert.equal(mat25.length, 1);
  assert.equal(mat25[0].ym, "202512");
});

test("Stale GET arriving after subitem disable is discarded via shared invalidation version", async () => {
  const backend = createFakeBackend();
  const sb = createExpenseSandbox(backend);

  await sb.loadExpenseSubitems(true);
  assert.equal(sb.EXP.loaded, false);
  assert.ok(sb.EXP.subs.includes("紙箱"));

  backend.deferNextGetPath = "/api/expenses";
  const staleExpPromise = sb.loadExpenses(true);

  const carton = sb.EXP_SUB.items.find((x) => x.name === "紙箱");
  await sb.deleteExpenseSubitem(carton, false);
  assert.equal(sb.EXP.subs.includes("紙箱"), false);

  backend.releaseDeferred();
  assert.equal(await staleExpPromise, null);
  assert.equal(sb.EXP.subs.includes("紙箱"), false);
  assert.equal(sb._storage.has("wb_pg_v1_expenses"), false);
});
