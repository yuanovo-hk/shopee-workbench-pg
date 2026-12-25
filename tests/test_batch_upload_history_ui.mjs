// 前端大量報表上傳與「上傳歷史」介面自動化回歸測試
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(import.meta.dirname, "..");

function makeEl(id, tag = "div") {
  const attrs = new Map();
  return {
    id,
    tagName: tag.toUpperCase(),
    value: "",
    textContent: "",
    innerHTML: "",
    style: {},
    disabled: false,
    hidden: false,
    open: false,
    scrollTop: 0,
    scrollHeight: 0,
    dataset: {},
    children: [],
    firstElementChild: { onclick: null },
    lastElementChild: { onclick: null },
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
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.get(k) ?? null; },
    replaceChildren() { this.innerHTML = ""; this.children = []; },
    append() {},
    querySelector() { return { textContent: "" }; },
    querySelectorAll() { return []; },
    scrollIntoView() {},
    click() {},
    contains() { return false; },
  };
}

function createUploadSandbox(apiHandler) {
  const els = new Map();
  const getEl = (id) => {
    if (!els.has(id)) els.set(id, makeEl(id));
    return els.get(id);
  };
  const toasts = [];
  const apiCalls = [];
  const downloads = [];
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>'"]/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));

  class FakeBlob {}
  function FakeOption(text, value) { return { text, value }; }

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
    WeakMap,
    RegExp,
    JSON,
    Error,
    Promise,
    Intl,
    URLSearchParams,
    Blob: FakeBlob,
    Option: FakeOption,
    setTimeout,
    clearTimeout,
    API_BASE: "http://127.0.0.1:8766",
    SERVER_LOCAL_DESKTOP: false,
    KIC: { doc: "", turn: "", chk: "", rem: "" },
    esc,
    kpiCard: (o) => `<div class="kpi">${o.ttl}:${o.val}</div>`,
    kpiVal: (n, has) => (has ? String(n) : "—"),
    pgRender: () => {},
    toast: (msg, err) => toasts.push({ msg, err: Boolean(err) }),
    go: () => {},
    uiConfirm: async () => true,
    document: {
      getElementById: (id) => getEl(id),
      querySelector: () => null,
      querySelectorAll: () => [],
      createDocumentFragment: () => ({ append() {} }),
      createElement: (tag) => {
        const node = makeEl("_dyn_" + tag, tag);
        node.click = () => downloads.push({ href: node.href, download: node.download });
        node.remove = () => {};
        return node;
      },
      body: { appendChild() {} },
    },
    api: async (p, method = "GET", body = null) => {
      apiCalls.push({ path: p, method, body });
      return apiHandler(method, p, body);
    },
    _getEl: getEl,
    _toasts: toasts,
    _apiCalls: apiCalls,
    _downloads: downloads,
  };

  vm.createContext(sandbox);
  const upSrc = fs.readFileSync(path.join(ROOT, "static/js/pages/upload.js"), "utf8");
  const uhSrc = fs.readFileSync(path.join(ROOT, "static/js/pages/upload_history.js"), "utf8");
  vm.runInContext(upSrc, sandbox, { filename: "upload.js" });
  vm.runInContext(uhSrc, sandbox, { filename: "upload_history.js" });
  const exported = vm.runInContext(
    "({ BoundedUploadLog, normalizeUploadRelPath, formatUploadBatchStatus, addFiles, analyze, getUpFiles: () => upFiles, UH_STATE, loadUploadHistory, loadUploadBatchDetail, openUploadBatchDetail, handleRebindBrowserFiles, handleRebindLocalFolder, renderRebindMatchSummary, runReboundRetry, fetchRebindMatchPage, exportUploadBatchFailed, clearRebindState, MAX_UPLOAD_LOG_LINES, UPLOAD_LOG_PAGE_SIZE, setUploadCancelRequested: (v) => { uploadCancelRequested = Boolean(v); }, getUpQ: () => upQ, getUpScanFailures: () => upScanFailures, uhFmtTs, sha256HexBytes, fileSha256Hex, noteUploadReport, refreshAffectedPagesAfterUpload, refreshUploadedReportsForView, hasPendingOverviewBatchRefresh, uploadAttemptDetails })",
    sandbox
  );
  Object.assign(sandbox, exported);
  return sandbox;
}

test("HTML sidebar places Upload History directly below Upload Reports with responsive narrow-screen CSS", () => {
  const html = fs.readFileSync(path.join(ROOT, "workbench_ui.html"), "utf8");
  const css = fs.readFileSync(path.join(ROOT, "static/css/pages.css"), "utf8");
  const idxUpload = html.indexOf('data-view="upload"');
  const idxHist = html.indexOf('data-view="upload-history"');
  assert.ok(idxUpload > 0, "upload nav must exist");
  assert.ok(idxHist > idxUpload, "upload-history nav must appear directly after upload nav");
  assert.ok(idxHist - idxUpload < 500, "upload-history should be directly below upload in sidebar");
  assert.ok(html.includes('id="v-upload-history"'), "upload history view section must exist");
  assert.ok(html.includes('/static/js/pages/upload_history.js'), "upload_history.js script must be loaded");
  assert.ok(css.includes("#v-upload-history") && css.includes("max-width:540px"), "responsive narrow-screen rules must exist");
});

test("BoundedUploadLog caps memory and DOM rows even under 100,000 log entries; status never falsely shows all-success", () => {
  const sb = createUploadSandbox(async () => ({ ok: true }));
  const log = new sb.BoundedUploadLog(sb.MAX_UPLOAD_LOG_LINES);
  for (let i = 0; i < 100_000; i++) {
    log.push(`line ${i}`);
  }
  const snap = log.snapshot();
  assert.ok(snap.length <= sb.MAX_UPLOAD_LOG_LINES + 1, `log snapshot must be bounded, got ${snap.length}`);
  assert.ok(log.dropped >= 99_500, "older lines must be dropped cleanly");

  // 狀態準確性硬性規則：有任一失敗／中斷／待處理，絕不可顯示全部完成
  for (const badBatch of [
    { status: "completed", total_files: 10, success_count: 9, duplicate_count: 0, failed_count: 1, interrupted_count: 0, pending_count: 0, running_count: 0 },
    { status: "partial_failed", total_files: 10, success_count: 8, duplicate_count: 1, failed_count: 1, interrupted_count: 0, pending_count: 0, running_count: 0 },
    { status: "interrupted", total_files: 10, success_count: 5, duplicate_count: 0, failed_count: 0, interrupted_count: 5, pending_count: 0, running_count: 0 },
    { status: "failed", total_files: 3, success_count: 0, duplicate_count: 0, failed_count: 3, interrupted_count: 0, pending_count: 0, running_count: 0 },
  ]) {
    const info = sb.formatUploadBatchStatus(badBatch);
    assert.equal(info.isCleanSuccess, false);
    assert.ok(!info.label.includes("全部完成") && !info.label.includes("全部成功"), `misleading label: ${info.label}`);
  }
  const okInfo = sb.formatUploadBatchStatus({
    status: "completed", total_files: 5, success_count: 4, duplicate_count: 1, failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0,
  });
  assert.equal(okInfo.isCleanSuccess, true);
  assert.equal(okInfo.label, "全部完成");
});

test("Same-basename distinct-path files register independently, release File references after segment, and support rebind retry", async () => {
  const registeredRels = [];
  const retriedIds = [];
  const rebindCandidates = [];
  let sealCalled = false;
  let createBody = null;
  const batchState = {
    batch_id: "ub_ui_01",
    source_mode: "drag_drop",
    source_label: "2025",
    status: "partial_failed",
    total_files: 2,
    pending_count: 0,
    running_count: 0,
    success_count: 1,
    duplicate_count: 0,
    failed_count: 1,
    interrupted_count: 0,
    done_count: 2,
    retryable_count: 1,
    has_issues: true,
    created_at: "2026-12-22 10:00:00",
    finished_at: "2026-12-22 10:01:00",
  };

  const sb = createUploadSandbox(async (method, p, body) => {
    if (method === "POST" && p === "/api/upload-batches/create") {
      createBody = body;
      return { ok: true, batch: { ...batchState, status: "running" } };
    }
    if (method === "POST" && p === "/api/upload-batches/seal") {
      sealCalled = true;
      return { ok: true, batch: { ...batchState } };
    }
    if (method === "POST" && p === "/api/upload-batches/register-segment") {
      const reg = body.items.map((it, idx) => {
        registeredRels.push(it.relative_path);
        return { item_id: `ui_${idx + 1}`, relative_path: it.relative_path, status: "pending" };
      });
      return { ok: true, batch: { ...batchState, status: "running" }, registered: reg, inserted_count: reg.length };
    }
    if (method === "POST" && p === "/api/upload-batches/process-item") {
      if (body.is_retry) {
        retriedIds.push(body.item_id);
        batchState.failed_count = 0;
        batchState.success_count = 2;
        batchState.retryable_count = 0;
        batchState.has_issues = false;
        batchState.status = "completed";
        return { ok: true, status: "success", message: "重試成功", batch: { ...batchState } };
      }
      if (body.item_id === "ui_2") {
        return { ok: false, status: "failed", error: "月份已關帳鎖定", batch: { ...batchState } };
      }
      return { ok: true, status: "success", message: "已入帳", batch: { ...batchState } };
    }
    if (method === "POST" && p === "/api/upload-batches/finalize") {
      return { ok: true, batch: { ...batchState } };
    }
    if (method === "GET" && p.startsWith("/api/upload-batches?")) {
      return {
        ok: true,
        items: [{ ...batchState }],
        total: 1,
        summary: { total_batches: 1, total_files: 2, issue_batches: batchState.has_issues ? 1 : 0, retryable_files: batchState.retryable_count },
      };
    }
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) {
      return {
        ok: true,
        batch: { ...batchState },
        total: 2,
        items: [
          { item_id: "ui_1", relative_path: "2025/shopA/report.pdf", file_name: "report.pdf", report_kind: "settlement", stage: "done", status: "success", target_table: "10 對帳單彙總", business_keys: ["STL-A-1"], error_message: "", retry_count: 0 },
          { item_id: "ui_2", relative_path: "2026/shopA/report.pdf", file_name: "report.pdf", report_kind: "settlement", stage: "writing", status: batchState.failed_count ? "failed" : "success", target_table: "", business_keys: [], error_message: batchState.failed_count ? "月份已關帳鎖定" : "", retry_count: batchState.failed_count ? 0 : 1 },
        ],
      };
    }
    if (method === "POST" && p === "/api/upload-batches/rebind-open") {
      return { ok: true, rebind_id: "rb_ui_1" };
    }
    if (method === "POST" && p === "/api/upload-batches/rebind-candidates") {
      for (const c of (body.candidates || [])) rebindCandidates.push(c);
      return { ok: true, received: rebindCandidates.length };
    }
    if (method === "POST" && p === "/api/upload-batches/rebind-match") {
      const idx = rebindCandidates.findIndex((c) => c.relative_path === "2026/shopA/report.pdf");
      return {
        ok: true,
        rebind_id: body.rebind_id,
        next_offset: null,
        unregistered_candidates: [],
        batch_id: batchState.batch_id,
        retryable_total: 1,
        matched_count: idx >= 0 ? 1 : 0,
        missing_count: idx >= 0 ? 0 : 1,
        ignored_count: rebindCandidates.length - (idx >= 0 ? 1 : 0),
        changed_fingerprint_count: 0,
        matched_items: idx >= 0 ? [{ item_id: "ui_2", relative_path: "2026/shopA/report.pdf", candidate_relative_path: "2026/shopA/report.pdf", candidate_index: idx, file_name: "report.pdf", fingerprint_match: true, confirm_token: "cf_ui2" }] : [],
        missing_sample: [],
      };
    }
    return { ok: true };
  });

  const f1 = { name: "report.pdf", webkitRelativePath: "2025/shopA/report.pdf", size: 1024, lastModified: 1000, _mockBlob: true, _mockBase64: "JVBERi0xLjQ=" };
  const f2 = { name: "report.pdf", webkitRelativePath: "2026/shopA/report.pdf", size: 2048, lastModified: 2000, _mockBlob: true, _mockBase64: "JVBERi0xLjQ=" };
  await sb.addFiles([f1, f2], [], "drag_drop");
  assert.equal(sb.getUpFiles().length, 2, "same basename in different paths must both be queued");

  await sb.analyze();
  assert.equal(createBody.expected_total, 2, "預期總數須於建批時保存，未封存不可 completed");
  assert.equal(sealCalled, true, "全部段落註冊完成後須封存清單");
  assert.deepEqual(registeredRels, ["2025/shopA/report.pdf", "2026/shopA/report.pdf"]);
  // 段末 File 引用全部釋放，防止十萬檔撐爆瀏覽器記憶體
  assert.equal(sb.getUpFiles().length, 0, "File references must be released after segment completes");
  // 部分失敗 toast 不可顯示全部成功
  assert.ok(sb._toasts.some((t) => t.err && t.msg.includes("部分失敗")), "partial failure must be surfaced clearly");

  // 上傳歷史載入、詳情與重新選取核對（1 匹配、1 忽略）
  await sb.loadUploadHistory(true);
  await sb.openUploadBatchDetail("ub_ui_01", true);
  assert.ok(sb._getEl("uhDetailBanner").innerHTML.includes("部分失敗"));

  // 模擬匯出失敗 Excel 按鈕
  sb.exportUploadBatchFailed("ub_ui_01");
  assert.equal(sb._downloads.length, 1);
  assert.ok(sb._downloads[0].href.includes("/api/upload-batches/export-failed?batch_id=ub_ui_01"));

  // 模擬重新選取來源核對並僅重試已匹配的 1 檔（忽略已成功的 2025 檔；候選分頁上傳 + 伺服器核對會話）
  await sb.handleRebindBrowserFiles([f1, f2], []);
  assert.equal(rebindCandidates.length, 2, "候選需分頁上傳至核對會話");
  assert.ok(sb._apiCalls.some((c) => c.path === "/api/upload-batches/rebind-open"));
  assert.ok(sb._apiCalls.some((c) => c.path === "/api/upload-batches/rebind-candidates"));
  assert.ok(sb._getEl("uhRebindResult").innerHTML.includes("已匹配 1 檔"));
  assert.ok(sb._getEl("uhRebindResult").innerHTML.includes("非本次待重試而忽略 1 檔"));
  assert.equal(sb.UH_STATE.rebindFiles.length, 1, "ignored File references must be discarded immediately");

  await sb.runReboundRetry();
  assert.deepEqual(retriedIds, ["ui_2"], "only failed item ui_2 should be retried");
  assert.equal(sb.UH_STATE.rebindFiles.length, 0, "retried File references must be released");
  assert.ok(sb._apiCalls.some((c) => c.path === "/api/upload-batches/rebind-close"), "完成後必須呼叫 rebind-close 清理後端會話");
});


test("Same relative path with different file identity is disambiguated and never merged by backend unique key", async () => {
  const sb = createUploadSandbox(async () => ({ ok: true }));
  const a = { name: "same.pdf", size: 100, lastModified: 1000, _mockBlob: true, _mockBase64: "YQ==" };
  const b = { name: "same.pdf", size: 200, lastModified: 2000, _mockBlob: true, _mockBase64: "YmI=" };
  const dup = { name: "same.pdf", size: 100, lastModified: 1000, _mockBlob: true, _mockBase64: "YQ==" };
  await sb.addFiles([a, b, dup], [], "remote_http");
  assert.equal(sb.getUpFiles().length, 2, "同名不同內容須分開，同名同內容才去重");
  const paths = sb.getUpQ().rows.map(r => r.path);
  assert.deepEqual(Array.from(paths), ["same.pdf", "same (2).pdf"], "同名不同檔須配置穩定唯一路徑，避免後端 unique 合併");
  // 預覽列只保留輕量 metadata，不得持有 File 物件參照
  assert.equal(sb.getUpQ().rows.some(r => r.file), false, "清單列不可持有 File，避免大量檔案撐爆記憶體");
});

test("Cancelled analyze does not disable later upload-history browser retry; unsent files stay queued", async () => {
  const calls = [];
  let retried = 0;
  const batch = { batch_id: "ub_c", status: "partial_failed", total_files: 2, success_count: 0, duplicate_count: 0, failed_count: 2, interrupted_count: 0, pending_count: 0, running_count: 0, retryable_count: 2, has_issues: true };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (method === "POST" && p === "/api/upload-batches/rebind-open") return { ok: true, rebind_id: "rb_c" };
    if (method === "POST" && p === "/api/upload-batches/rebind-candidates") return { ok: true, received: 2 };
    if (method === "POST" && p === "/api/upload-batches/rebind-match") {
      return {
        ok: true, rebind_id: "rb_c", batch_id: "ub_c", retryable_total: 2, matched_count: 2, missing_count: 0,
        ignored_count: 0, changed_fingerprint_count: 0, missing_sample: [],
        matched_items: [
          { item_id: "i1", relative_path: "a/1.pdf", candidate_relative_path: "a/1.pdf", candidate_index: 0, file_name: "1.pdf", fingerprint_match: true, confirm_token: "cf_i1" },
          { item_id: "i2", relative_path: "a/2.pdf", candidate_relative_path: "a/2.pdf", candidate_index: 1, file_name: "2.pdf", fingerprint_match: true, confirm_token: "cf_i2" },
        ],
      };
    }
    if (method === "POST" && p === "/api/upload-batches/process-item") {
      retried++;
      return { ok: true, status: "success", batch: { ...batch, status: "completed", success_count: 2, failed_count: 0 } };
    }
    if (method === "POST" && p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batch, status: "completed", success_count: 2, failed_count: 0 } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [{ ...batch, status: "completed", success_count: 2, failed_count: 0 }], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: { ...batch, status: "completed", success_count: 2, failed_count: 0 }, items: [], total: 0 };
    return { ok: true };
  });
  // 模擬上一次 analyze 因使用者取消而殘留 uploadCancelRequested = true
  sb.setUploadCancelRequested(true);
  const f1 = { name: "1.pdf", webkitRelativePath: "a/1.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  const f2 = { name: "2.pdf", webkitRelativePath: "a/2.pdf", size: 10, lastModified: 2, _mockBlob: true, _mockBase64: "Yg==" };
  await sb.openUploadBatchDetail("ub_c", true);
  await sb.handleRebindBrowserFiles([f1, f2], []);
  await sb.runReboundRetry();
  assert.equal(retried, 2, "重試不得讀取上一次 analyze 的取消旗標而實際重試 0 檔");
  assert.equal(sb.UH_STATE.rebindFiles.length, 0);
});

test("Stale paginated history response arriving late is discarded", async () => {
  let firstResolve = null;
  const sb = createUploadSandbox(async (method, p) => {
    if (p.includes("offset=0")) {
      return await new Promise((resolve) => {
        firstResolve = () => resolve({ ok: true, items: [{ batch_id: "old_page" }], total: 40, summary: {} });
      });
    }
    return { ok: true, items: [{ batch_id: "latest_page" }], total: 40, summary: {} };
  });
  const p1 = sb.loadUploadHistory(true);
  sb.UH_STATE.listPage = 1;
  await sb.loadUploadHistory(false);
  assert.equal(sb.UH_STATE.listItems[0].batch_id, "latest_page");
  firstResolve();
  await p1;
  assert.equal(sb.UH_STATE.listItems[0].batch_id, "latest_page", "較舊請求的晚到回應不可覆寫目前頁面");
});

test("Changed fingerprint match requires explicit confirmation and lists differences", async () => {
  const sb = createUploadSandbox(async (method, p) => {
    if (method === "POST" && p === "/api/upload-batches/rebind-open") return { ok: true, rebind_id: "rb_d" };
    if (method === "POST" && p === "/api/upload-batches/rebind-candidates") return { ok: true, received: 1 };
    if (method === "POST" && p === "/api/upload-batches/rebind-match") {
      return {
        ok: true, rebind_id: "rb_d", batch_id: "ub_d", retryable_total: 1, matched_count: 1, missing_count: 0,
        ignored_count: 0, changed_fingerprint_count: 1, requires_confirmation: true, missing_sample: [],
        changed_items: [{ item_id: "i1", relative_path: "a/1.pdf", candidate_relative_path: "a/1.pdf", expected: { file_size: 10, file_fingerprint: "10:1" }, actual: { file_size: 10, file_fingerprint: "10:2" } }],
        matched_items: [{ item_id: "i1", relative_path: "a/1.pdf", candidate_relative_path: "a/1.pdf", candidate_index: 0, file_name: "1.pdf", fingerprint_match: false }],
      };
    }
    return { ok: true };
  });
  const f1 = { name: "1.pdf", webkitRelativePath: "a/1.pdf", size: 10, lastModified: 2, _mockBlob: true, _mockBase64: "YQ==" };
  await sb.openUploadBatchDetail("ub_d", true);
  await sb.handleRebindBrowserFiles([f1], []);
  assert.ok(sb._getEl("uhRebindResult").innerHTML.includes("確認以新選取的檔案重試"));
  assert.ok(sb._getEl("uhRebindResult").innerHTML.includes("原 10 B"));
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, true, "有差異未確認前不得開始重試");
  const box = sb._getEl("uhRebindResult");
  assert.equal(typeof box.onchange, "function");
  box.onchange({ target: { id: "uhRebindConfirmChanged", checked: true } });
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, false, "勾選確認後始可重試");
});


test("E: tail-only missing batch is never shown completed and exposes retry/resume panel", async () => {
  const tail = {
    batch_id: "ub_tail", source_mode: "drag_drop", source_label: "tail", status: "interrupted",
    total_files: 1, expected_total: 2, unregistered_count: 1, manifest_sealed: false,
    success_count: 0, duplicate_count: 1, review_count: 0, failed_count: 0,
    interrupted_count: 0, pending_count: 0, running_count: 0, retryable_count: 0,
    has_issues: true, created_at: "2026-12-22T11:16:26+08:00",
  };
  const sb = createUploadSandbox(async (method, p) => {
    if (method === "GET" && p.startsWith("/api/upload-batches?")) {
      return { ok: true, items: [tail], total: 1, summary: { total_batches: 1, total_files: 1, issue_batches: 1, retryable_files: 0 } };
    }
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) {
      return { ok: true, batch: tail, total: 0, items: [] };
    }
    return { ok: true, batch: tail };
  });
  const info = sb.formatUploadBatchStatus(tail);
  assert.equal(info.isCleanSuccess, false);
  assert.ok(info.label.includes("未完成") && info.label.includes("缺漏 1"), info.label);
  await sb.loadUploadHistory(true);
  const html = sb._getEl("tbUhList").innerHTML;
  assert.ok(html.includes('data-uh-retry="ub_tail"'), "缺尾段但無失敗項時仍須顯示重試／續傳按鈕");
  assert.ok(html.includes("缺漏 1"));
  await sb.openUploadBatchDetail("ub_tail", true);
  assert.equal(sb._getEl("uhRebindBox").style.display, "block", "尾段缺漏必須開放續傳核對面板");
  const banner = sb._getEl("uhDetailBanner").innerHTML;
  assert.ok(banner.includes("預期 <b>2</b>") || banner.includes("預期 2"));
  assert.ok(banner.includes("已註冊 <b>1</b>") || banner.includes("已註冊 1"));
  assert.ok(banner.includes("未註冊缺漏 1"));
});

test("I/J: browser empty files are registered as scanning failures and same-size/same-mtime different content stays separate", async () => {
  const calls = [];
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (method === "POST" && p === "/api/upload-batches/create") {
      return { ok: true, batch: { batch_id: "ub_scan", status: "running", total_files: 0, expected_total: 0, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: false } };
    }
    if (method === "POST" && p === "/api/upload-batches/register-segment") {
      return {
        ok: true, inserted_count: body.items.length,
        registered: body.items.map((it, i) => ({ item_id: "it_" + i, relative_path: it.relative_path, status: it.status || "pending" })),
        batch: { batch_id: "ub_scan", status: "running", total_files: body.items.length, expected_total: 2, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 1, interrupted_count: 0, pending_count: 1, running_count: 1, has_issues: true },
      };
    }
    if (method === "POST" && p === "/api/upload-batches/process-item") {
      return { ok: true, status: "success", batch: { batch_id: "ub_scan", status: "running", total_files: 2, expected_total: 2, success_count: 1, duplicate_count: 0, review_count: 0, failed_count: 1, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true } };
    }
    if (method === "POST" && p === "/api/upload-batches/seal") {
      return { ok: true, batch: { batch_id: "ub_scan", status: "running", total_files: 2, expected_total: 2, success_count: 1, duplicate_count: 0, review_count: 0, failed_count: 1, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true } };
    }
    if (method === "POST" && p === "/api/upload-batches/finalize") {
      return { ok: true, batch: { batch_id: "ub_scan", status: "partial_failed", total_files: 2, expected_total: 2, success_count: 1, duplicate_count: 0, review_count: 0, failed_count: 1, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true, retryable_count: 1 } };
    }
    return { ok: true };
  });
  const good = { name: "test.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  const empty = { name: "empty.pdf", size: 0, lastModified: 1, _mockBlob: true, _mockBase64: "" };
  await sb.addFiles([good, empty], [], "drag_drop");
  assert.equal(sb.getUpFiles().length, 1);
  assert.equal(sb.getUpScanFailures().length, 1, "空檔必須記入待登記掃描失敗");
  await sb.analyze();
  const createCall = calls.find(c => c.path === "/api/upload-batches/create");
  assert.equal(createCall.body.expected_total, 2, "預期數須計入掃描失敗");
  const regCalls = calls.filter(c => c.path === "/api/upload-batches/register-segment");
  const failedItems = regCalls.flatMap(c => c.body.items).filter(it => it.status === "failed");
  assert.equal(failedItems.length, 1);
  assert.equal(failedItems[0].file_name, "empty.pdf");
  assert.equal(failedItems[0].stage, "scanning");
  assert.ok(failedItems[0].error_message.includes("空檔"));

  // J: 同名、等長、同修改時間但內容不同（a / c 同為 1 B）不得合併成同一項
  const sb2 = createUploadSandbox(async () => ({ ok: true }));
  const same1 = { name: "same.pdf", size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  const sameB = { name: "same.pdf", size: 2, lastModified: 1, _mockBlob: true, _mockBase64: "YmI=" };
  const sameC = { name: "same.pdf", size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "Yw==" };
  const sameDupA = { name: "same.pdf", size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  await sb2.addFiles([same1, sameB, sameC, sameDupA], [], "remote_http");
  assert.equal(sb2.getUpFiles().length, 3, "同長同時間不同內容須各自保留；同內容重複才去重");
  assert.deepEqual(Array.from(sb2.getUpQ().rows.map(r => r.path)), ["same.pdf", "same (2).pdf", "same (3).pdf"]);
});

test("F/M: unregistered candidates need per-path confirmation and sessions are closed", async () => {
  const calls = [];
  const batch = { batch_id: "ub_f", status: "interrupted", total_files: 1, expected_total: 2, unregistered_count: 1, manifest_sealed: false, success_count: 0, duplicate_count: 1, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0, retryable_count: 0, has_issues: true };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (method === "POST" && p === "/api/upload-batches/rebind-open") return { ok: true, rebind_id: "rb_f" };
    if (method === "POST" && p === "/api/upload-batches/rebind-candidates") return { ok: true, received: 3 };
    if (method === "POST" && p === "/api/upload-batches/rebind-match") {
      return {
        ok: true, rebind_id: "rb_f", batch_id: "ub_f", next_offset: null, retryable_total: 0, matched_count: 0, matched_total: 0,
        missing_count: 0, ignored_count: 1, unregistered_count: 2, unregistered_truncated: false,
        changed_fingerprint_count: 0, requires_confirmation: true, matched_items: [], missing_sample: [], changed_items: [],
        unregistered_candidates: [
          { relative_path: "else/wrong.pdf", candidate_relative_path: "else/wrong.pdf", candidate_index: 1, file_name: "wrong.pdf", file_size: 11, file_mtime_ms: 2, file_fingerprint: "11:2" },
          { relative_path: "root/last.pdf", candidate_relative_path: "root/last.pdf", candidate_index: 2, file_name: "last.pdf", file_size: 22, file_mtime_ms: 3, file_fingerprint: "22:3" },
        ],
      };
    }
    if (method === "POST" && p === "/api/upload-batches/rebind-confirm") {
      return { ok: true, registered: [{ relative_path: "root/last.pdf", item_id: "ui_last", confirm_token: "cf_last" }], inserted_count: 1, batch: { ...batch, manifest_sealed: true, total_files: 2, unregistered_count: 0 } };
    }
    if (method === "POST" && p === "/api/upload-batches/retry-begin") return { ok: true, batch };
    if (method === "POST" && p === "/api/upload-batches/process-item") return { ok: true, status: "success", batch: { ...batch, status: "completed", success_count: 1, duplicate_count: 1, failed_count: 0, has_issues: false, retryable_count: 0 } };
    if (method === "POST" && p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batch, status: "completed", success_count: 1, duplicate_count: 1, failed_count: 0, has_issues: false, retryable_count: 0 } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [batch], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch, items: [], total: 0 };
    return { ok: true };
  });
  const f1 = { name: "first.pdf", webkitRelativePath: "root/first.pdf", size: 33, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  const f2 = { name: "wrong.pdf", webkitRelativePath: "else/wrong.pdf", size: 11, lastModified: 2, _mockBlob: true, _mockBase64: "YmI=" };
  const f3 = { name: "last.pdf", webkitRelativePath: "root/last.pdf", size: 22, lastModified: 3, _mockBlob: true, _mockBase64: "Yw==" };
  await sb.openUploadBatchDetail("ub_f", true);
  await sb.handleRebindBrowserFiles([f1, f2, f3], []);
  const html = sb._getEl("uhRebindResult").innerHTML;
  assert.ok(html.includes("else/wrong.pdf") && html.includes("root/last.pdf"), "必須明示全部新候選路徑");
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, true, "未勾選任何新路徑前不可自動補列或重試");
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 2);
  const box = sb._getEl("uhRebindResult");
  box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? "root/last.pdf" : "") } });
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, false);
  await sb.runReboundRetry();
  const confirmCall = calls.find(c => c.path === "/api/upload-batches/rebind-confirm");
  assert.deepEqual(Array.from(confirmCall.body.paths), ["root/last.pdf"], "只可補列使用者明示勾選的路徑");
  const procItems = calls.filter(c => c.path === "/api/upload-batches/process-item").map(c => c.body.item_id);
  assert.deepEqual(procItems, ["ui_last"]);
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close"), "完成後須關閉後端核對會話");
});

test("N/O: full tax differences are viewable and times display in Asia/Taipei consistently", async () => {
  const diffs = [
    { field: "進口貨物日期", old: "115/12/01", new: "115/12/05" },
    { field: "提裝貨單號", old: "AB111111", new: "AB222222" },
    { field: "快遞業者", old: "黑貓宅急便", new: "郵局快捷" },
    { field: "進口稅", old: "100", new: "200" },
    { field: "營業稅", old: "50", new: "100" },
    { field: "稅費合計", old: "150", new: "300" },
    { field: "營業稅稅基", old: "1000", new: "2000" },
  ];
  const batch = { batch_id: "ub_n", status: "completed_with_warnings", total_files: 1, expected_total: 1, unregistered_count: 0, manifest_sealed: true, success_count: 0, duplicate_count: 0, review_count: 1, failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0, created_at: "2026-12-22T11:16:26+00:00", finished_at: "2026-12-22T11:16:27+00:00" };
  const item = {
    item_id: "i1", relative_path: "t/AXI.pdf", file_name: "AXI.pdf", report_kind: "tax", stage: "done", status: "needs_review",
    target_table: "12 稅單明細", target_record_ids: [], business_keys: ["AXI12345678901"], error_message: "差異待核對", retry_count: 0,
    started_at: "2026-12-22T11:16:26+00:00", finished_at: "2026-12-22T11:16:27+00:00",
    review_data: { reason: "content_diff", differences: diffs },
    attempt_history: [{ attempt: 1, status: "needs_review", stage: "done", error: "差異待核對", at: "2026-12-22T11:16:27+00:00" }],
  };
  const sb = createUploadSandbox(async (method, p) => {
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [batch], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch, items: [item], total: 1 };
    return { ok: true };
  });
  await sb.openUploadBatchDetail("ub_n", false);
  const html = sb._getEl("tbUhItems").innerHTML;
  assert.ok(html.includes("查看全部 7 項差異"), "提供可展開的完整差異清單");
  for (const d of diffs) {
    assert.ok(html.includes(d.field), `缺少差異欄位 ${d.field}`);
    assert.ok(html.includes(d.old) && html.includes(d.new), `差異新舊值不可被截斷：${d.field}`);
  }
  const banner = sb._getEl("uhDetailBanner").innerHTML;
  assert.ok(banner.includes("2026-12-22 19:16:27"), `UTC 時間應統一顯示為台北時間：${banner}`);
  assert.ok(banner.includes("2026-12-22 19:16:27"));
  assert.ok(!banner.includes("11:16:27+00:00"));
  const row = sb._getEl("tbUhItems").innerHTML;
  assert.ok(row.includes("2026-12-22 19:16:27"));
});


test("sha256HexBytes matches standard SHA-256 test vector (browser confirm binding)", () => {
  const sb = createUploadSandbox(async () => ({ ok: true }));
  const bytes = new Uint8Array([0x61, 0x62, 0x63]);
  assert.equal(sb.sha256HexBytes(bytes), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  const empty = new Uint8Array([]);
  assert.equal(sb.sha256HexBytes(empty), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
});

test("v03 I/J: empty and valid same-path files share conflict allocator; drag read failure becomes scanning failure", async () => {
  const sb = createUploadSandbox(async () => ({ ok: true }));
  const empty = { name: "AXI32345678901.pdf", webkitRelativePath: "root/AXI32345678901.pdf", size: 0, lastModified: 1, _mockBlob: true, _mockBase64: "" };
  const good = { name: "AXI32345678901.pdf", webkitRelativePath: "root/AXI32345678901.pdf", size: 20, lastModified: 2, _mockBlob: true, _mockBase64: "YQ==" };
  await sb.addFiles([empty, good], [], "drag_drop");
  assert.equal(sb.getUpFiles().length, 1, "有效檔不可被同名空檔吃掉");
  const failures = sb.getUpScanFailures();
  assert.equal(failures.length, 1);
  const validPath = sb.getUpQ().rows.find(r => !r.scanFailed).path;
  assert.equal(validPath, "root/AXI32345678901.pdf", "有效檔保留原路徑避免稅單辨識失效");
  assert.notEqual(failures[0].relative_path, validPath, "掃描失敗與有效檔不得共用唯一相對路徑");
  assert.equal(failures[0].reason, "空檔");

  const sb2 = createUploadSandbox(async () => ({ ok: true }));
  const lost = {
    name: "lost.pdf", fullPath: "/root/lost.pdf", isFile: true, isDirectory: false,
    file: (_ok, err) => err(new Error("read denied")),
  };
  const dir = {
    name: "root", fullPath: "/root", isFile: false, isDirectory: true,
    createReader() {
      let i = 0;
      return { readEntries(cb) { if (i === 0) { i++; cb([lost]); } else cb([]); } };
    },
  };
  const first = { name: "first.pdf", webkitRelativePath: "root/first.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  await sb2.addFiles([first], [dir], "drag_drop");
  assert.equal(sb2.getUpFiles().length, 1);
  const sf2 = sb2.getUpScanFailures();
  assert.equal(sf2.length, 1, "拖放讀取例外必須建立掃描錯誤而非只顯示無法讀取");
  assert.ok(sf2[0].relative_path.includes("root/lost.pdf"));
  assert.equal(sf2[0].reason, "無法讀取");
});

test("v03 analyze: seal failure is visible and unregistered source is retained without sealing", async () => {
  let sealCalled = 0;
  let regIdx = 0;
  const batchBase = { batch_id: "ub_seal", status: "running", total_files: 0, expected_total: 1, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 1, running_count: 0, has_issues: true, manifest_sealed: false };
  const sb = createUploadSandbox(async (method, p, body) => {
    if (method === "POST" && p === "/api/upload-batches/create") return { ok: true, batch: { ...batchBase } };
    if (method === "POST" && p === "/api/upload-batches/register-segment") {
      regIdx++;
      return { ok: true, registered: [{ item_id: "ui_1", relative_path: body.items[0].relative_path, status: "pending" }], batch: { ...batchBase, total_files: 1 } };
    }
    if (method === "POST" && p === "/api/upload-batches/process-item") return { ok: true, status: "success", batch: { ...batchBase, total_files: 1, success_count: 1, pending_count: 0 } };
    if (method === "POST" && p === "/api/upload-batches/seal") { sealCalled++; return { ok: false, error: "模擬封存失敗" }; }
    if (method === "POST" && p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batchBase, total_files: 1, success_count: 1, pending_count: 0, status: "interrupted", unregistered_count: 1 } };
    return { ok: true };
  });
  const f = { name: "w.xlsx", webkitRelativePath: "r/w.xlsx", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  await sb.addFiles([f], [], "remote_http");
  await sb.analyze();
  assert.equal(regIdx, 1);
  assert.equal(sealCalled, 1);
  assert.ok(sb._getEl("upPre").innerHTML.includes("封存失敗"), "封存錯誤必須可見而非靜默吞掉");
  assert.notEqual(sb.formatUploadBatchStatus({ ...batchBase, total_files: 1, success_count: 1, pending_count: 0 }).isCleanSuccess, true);

  let seal2 = 0;
  const sb2 = createUploadSandbox(async (method, p, body) => {
    if (method === "POST" && p === "/api/upload-batches/create") return { ok: true, batch: { ...batchBase } };
    if (method === "POST" && p === "/api/upload-batches/register-segment") return { ok: true, registered: [], batch: { ...batchBase, total_files: 0 } };
    if (method === "POST" && p === "/api/upload-batches/seal") { seal2++; return { ok: true, batch: { ...batchBase } }; }
    if (method === "POST" && p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batchBase, status: "interrupted", unregistered_count: 1 } };
    return { ok: true };
  });
  await sb2.addFiles([f], [], "remote_http");
  await sb2.analyze();
  assert.equal(seal2, 0, "來源未全部對應 item 時不得封存");
  assert.equal(sb2.getUpFiles().length, 1, "未取得 item 的來源參照必須保留");
});

test("v03 F/M: diffs and new candidates page independently with persistent selection and DOM cleanup", async () => {
  const calls = [];
  const batchState = { batch_id: "ub_pg", status: "running", expected_total: 3, total_files: 1, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 1, interrupted_count: 0, pending_count: 0, retryable_count: 1, has_issues: true };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (method === "POST" && p === "/api/upload-batches/rebind-open") return { ok: true, rebind_id: "rb_pg" };
    if (method === "POST" && p === "/api/upload-batches/rebind-candidates") return { ok: true, received: (body.candidates || []).length };
    if (method === "POST" && p === "/api/upload-batches/rebind-match") {
      const uoff = Number(body.unregistered_offset || 0);
      const coff = Number(body.changed_offset || 0);
      if (coff === 100) {
        return {
          ok: true, rebind_id: "rb_pg", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 1,
          changed_total: 2, changed_offset: 100, changed_limit: 100, changed_next_offset: null,
          changed_items: [{ item_id: "i2", relative_path: "a/2.pdf", candidate_relative_path: "a/2.pdf", expected: { file_size: 9, file_fingerprint: "9:1" }, actual: { file_size: 9, file_fingerprint: "9:3", file_sha256: "b".repeat(64) } }],
          unregistered_total: 2, unregistered_count: 2, unregistered_candidates: [],
        };
      }
      if (uoff === 100) {
        return {
          ok: true, rebind_id: "rb_pg", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 1,
          changed_total: 2, changed_items: [],
          unregistered_total: 2, unregistered_offset: 100, unregistered_limit: 100, unregistered_next_offset: null,
          unregistered_candidates: [{ relative_path: "b.pdf", file_name: "b.pdf", candidate_index: 1, file_size: 20, file_mtime_ms: 2, file_fingerprint: "20:2" }],
        };
      }
      return {
        ok: true, rebind_id: "rb_pg", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 1,
        changed_total: 2, changed_offset: 0, changed_limit: 100, changed_next_offset: 100,
        changed_items: [{ item_id: "i1", relative_path: "a/1.pdf", candidate_relative_path: "a/1.pdf", expected: { file_size: 9, file_fingerprint: "9:1" }, actual: { file_size: 9, file_fingerprint: "9:2", file_sha256: "a".repeat(64) } }],
        unregistered_total: 2, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: 100,
        unregistered_candidates: [{ relative_path: "a.pdf", file_name: "a.pdf", candidate_index: 0, file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1" }],
        batch_state: batchState, needs_sealing: false, retryable_total: 1,
      };
    }
    if (method === "POST" && p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (method === "POST" && p === "/api/upload-batches/rebind-confirm") return { ok: true, registered: (body.paths || []).map((x, i) => ({ relative_path: x, item_id: "new_" + i, confirm_token: "cf_new_" + i })), inserted_count: (body.paths || []).length, batch: { ...batchState, manifest_sealed: true, total_files: 3 } };
    if (method === "POST" && p === "/api/upload-batches/process-item") return { ok: true, status: "success", batch: { ...batchState, status: "completed", manifest_sealed: true, total_files: 3, success_count: 2, failed_count: 1 } };
    if (method === "POST" && p === "/api/upload-batches/seal") return { ok: true, batch: { ...batchState, manifest_sealed: true } };
    if (method === "POST" && p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batchState, manifest_sealed: true } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: batchState, items: [], total: 0 };
    return { ok: true };
  });
  const fA = { name: "a.pdf", webkitRelativePath: "a.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" };
  const fB = { name: "b.pdf", webkitRelativePath: "b.pdf", size: 20, lastModified: 2, _mockBlob: true, _mockBase64: "Yg==" };
  await sb.openUploadBatchDetail("ub_pg", true);
  await sb.handleRebindBrowserFiles([fA, fB], []);
  const firstCall = calls.find(c => c.path === "/api/upload-batches/rebind-match");
  assert.equal(firstCall.body.changed_limit, 100);
  assert.equal(firstCall.body.unregistered_limit, 100);
  const html1 = sb._getEl("uhRebindResult").innerHTML;
  assert.ok(html1.includes("a/1.pdf") && !html1.includes("a/2.pdf"), "差異僅渲染目前頁");
  assert.ok(html1.includes("uhChangedNext") && html1.includes("uhNewNext"));

  await sb._getEl("uhRebindResult").onclick({ target: { id: "uhChangedNext" } });
  const chgCall = calls.filter(c => c.path === "/api/upload-batches/rebind-match").at(-1);
  assert.equal(chgCall.body.changed_offset, 100);
  assert.equal(chgCall.body.unregistered_limit, 0);
  assert.ok(sb._getEl("uhRebindResult").innerHTML.includes("a/2.pdf"));
  await sb._getEl("uhRebindResult").onclick({ target: { id: "uhNewNext" } });
  const newCall = calls.filter(c => c.path === "/api/upload-batches/rebind-match").at(-1);
  assert.equal(newCall.body.unregistered_offset, 100);
  assert.equal(newCall.body.changed_limit, 0);
  assert.ok(sb._getEl("uhRebindResult").innerHTML.includes("b.pdf"));
  const box = sb._getEl("uhRebindResult");
  box.onchange({ target: { id: "uhRebindConfirmChanged", checked: true } });
  box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? "b.pdf" : "") } });
  assert.deepEqual(Array.from(sb.UH_STATE.rebindSelectedNew), ["b.pdf"]);
  await sb.runReboundRetry();
  const confirmCall = calls.find(c => c.path === "/api/upload-batches/rebind-confirm");
  assert.deepEqual(Array.from(confirmCall.body.paths), ["b.pdf"]);
  assert.equal(sb._getEl("uhRebindResult").innerHTML, "", "關閉時必須清空隱藏 DOM 列");
  assert.equal(sb.UH_STATE.rebindFiles.length, 0);
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 0);
  assert.equal(sb.UH_STATE.rebindCandidateFiles.size, 0, "關閉時必須釋放全部 File 參照");
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close"));
});

test("v03 seal-only retry and local retry no full confirm_tokens map resend", async () => {
  let sealCalled = 0, procCalled = 0, confirmCalled = 0;
  let lastLocalBody = null;
  const batchState = { batch_id: "ub_local", status: "interrupted", expected_total: 1, total_files: 1, manifest_sealed: false, success_count: 0, duplicate_count: 1, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 0, retryable_count: 0, has_issues: true };
  const sb = createUploadSandbox(async (method, p, body) => {
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_loc" };
    if (method === "POST" && p === "/api/upload-batches/rebind-match") {
      return { ok: true, rebind_id: "rb_loc", batch_id: "ub_local", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 0, unregistered_count: 0, unregistered_total: 0, unregistered_candidates: [], changed_total: 0, changed_fingerprint_count: 0, changed_items: [], missing_sample: [], batch_state: batchState, needs_sealing: true };
    }
    if (method === "POST" && p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (method === "POST" && p === "/api/upload-batches/seal") { sealCalled++; return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } }; }
    if (method === "POST" && p === "/api/upload-batches/process-local-segment") { procCalled++; lastLocalBody = body; return { ok: true, has_more: false, next_after_seq: 1, batch: { ...batchState, manifest_sealed: true, status: "completed" } }; }
    if (method === "POST" && p === "/api/upload-batches/rebind-confirm") { confirmCalled++; return { ok: true, registered: [], inserted_count: 0, batch: batchState }; }
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" }, items: [], total: 0 };
    return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_local", true);
  await sb.handleRebindLocalFolder();
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, false, "清單已齊未封存時必須可只補封存");
  assert.ok(sb._getEl("uhRebindStartBtn").textContent.includes("封存"));
  await sb.runReboundRetry();
  assert.equal(sealCalled, 1);
  assert.equal(procCalled, 0, "只補封存不得重傳處理檔案");
  assert.equal(sb._getEl("uhRebindResult").innerHTML, "");

  const sb2 = createUploadSandbox(async (method, p, body) => {
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_loc2" };
    if (method === "POST" && p === "/api/upload-batches/rebind-match") {
      return { ok: true, rebind_id: "rb_loc2", batch_id: "ub_local2", matched_total: 1, matched_count: 1, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 1, unregistered_count: 0, unregistered_total: 0, unregistered_candidates: [], changed_total: 1, changed_fingerprint_count: 1, changed_offset: 0, changed_limit: 100, changed_next_offset: null, changed_items: [{ item_id: "i1", relative_path: "a/a.pdf", expected: {}, actual: { file_size: 10, file_fingerprint: "10:2", file_sha256: "a".repeat(64) } }], missing_sample: [], batch_state: { ...batchState, manifest_sealed: true, total_files: 1, duplicate_count: 0, failed_count: 1, status: "partial_failed" }, needs_sealing: false };
    }
    if (method === "POST" && p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (method === "POST" && p === "/api/upload-batches/process-local-segment") { lastLocalBody = body; return { ok: true, has_more: false, next_after_seq: 1, batch: { ...batchState, manifest_sealed: true, status: "completed", failed_count: 0, success_count: 1 } }; }
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" }, items: [], total: 0 };
    return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
  });
  sb2.SERVER_LOCAL_DESKTOP = true;
  await sb2.openUploadBatchDetail("ub_local2", true);
  await sb2.handleRebindLocalFolder();
  const box2 = sb2._getEl("uhRebindResult");
  box2.onchange({ target: { id: "uhRebindConfirmChanged", checked: true } });
  await sb2.runReboundRetry();
  assert.ok(lastLocalBody, "應已呼叫本機分段重試");
  assert.equal("confirm_tokens" in lastLocalBody, false, "不得每段重送整批確認憑證");
  assert.equal(lastLocalBody.rebind_id, "rb_loc2");
  assert.equal(lastLocalBody.allow_changed, true);
  assert.equal(confirmCalled, 0);
});

test("v04 G/M: stale browser match response cannot overwrite new selection; closed old rebind is revoked", async () => {
  const calls = [];
  let oldResolve = null;
  let matchCall = 0;
  let openNo = 0;
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") {
      openNo++;
      return { ok: true, rebind_id: openNo === 1 ? "rb_old" : "rb_new" };
    }
    if (p === "/api/upload-batches/rebind-candidates") return { ok: true, received: 1 };
    if (p === "/api/upload-batches/rebind-match") {
      matchCall++;
      if (matchCall === 1) {
        return await new Promise(resolve => { oldResolve = resolve; });
      }
      return {
        ok: true, rebind_id: "rb_new", matched_total: 1, matched_count: 1, missing_count: 0, ignored_count: 0,
        changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_candidates: [],
        matched_items: [{ item_id: "item_901", relative_path: "AXI95345678901.pdf", candidate_relative_path: "AXI95345678901.pdf", candidate_index: 0, file_name: "AXI95345678901.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "a".repeat(64), fingerprint_match: true, confirm_token: "cf_901" }],
        batch_state: { expected_total: 1, total_files: 1, manifest_sealed: true }, needs_sealing: false, retryable_total: 1,
      };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: { batch_id: "ub_stale", manifest_sealed: true } };
    if (p === "/api/upload-batches/process-item") return { ok: true, status: "success", batch: { batch_id: "ub_stale", status: "completed", manifest_sealed: true, total_files: 1, success_count: 1 } };
    if (p === "/api/upload-batches/finalize") return { ok: true, batch: { batch_id: "ub_stale", status: "completed", manifest_sealed: true } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: { batch_id: "ub_stale", status: "completed" }, items: [], total: 0 };
    return { ok: true };
  });
  await sb.openUploadBatchDetail("ub_stale", true);
  const fOld = { name: "AXI95345678901.pdf", webkitRelativePath: "AXI95345678901.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "b".repeat(64) };
  const fNew = { name: "AXI95345678901.pdf", webkitRelativePath: "AXI95345678901.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "a".repeat(64) };
  const pOld = sb.handleRebindBrowserFiles([fOld], []);
  // 等待舊操作卡在 match 回應前
  for (let i = 0; i < 100 && !oldResolve; i++) await new Promise(r => setTimeout(r, 0));
  assert.ok(oldResolve, "舊核對應已送出 match 請求");
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, true);
  sb.clearRebindState();
  const pNew = sb.handleRebindBrowserFiles([fNew], []);
  await pNew;
  assert.equal(sb.UH_STATE.rebindId, "rb_new");
  assert.equal(sb.UH_STATE.rebindFiles[0].itemId, "item_901");
  assert.equal(sb.UH_STATE.rebindFiles[0].confirmToken, "cf_901");
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, false);
  // 放行舊回應：不得覆寫新選擇
  oldResolve({
    ok: true, rebind_id: "rb_old", matched_total: 1, matched_count: 1, missing_count: 0, ignored_count: 0,
    changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_candidates: [],
    matched_items: [{ item_id: "item_902", relative_path: "AXI95345678901.pdf", candidate_relative_path: "AXI95345678901.pdf", candidate_index: 0, file_name: "AXI95345678901.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "c".repeat(64), fingerprint_match: true, confirm_token: "cf_902" }],
    batch_state: { expected_total: 1, total_files: 1, manifest_sealed: true }, needs_sealing: false,
  });
  await pOld;
  assert.equal(sb.UH_STATE.rebindId, "rb_new", "舊回應不得蓋過新會話");
  assert.equal(sb.UH_STATE.rebindFiles.length, 1);
  assert.equal(sb.UH_STATE.rebindFiles[0].itemId, "item_901");
  assert.equal(sb.UH_STATE.rebindFiles[0].confirmToken, "cf_901");
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb_old"), "失效舊會話必須關閉");
  assert.ok(!calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb_new"), "不得關閉新會話");
  await sb.runReboundRetry();
  const proc = calls.find(c => c.path === "/api/upload-batches/process-item");
  assert.equal(proc.body.item_id, "item_901");
  assert.equal(proc.body.confirm_token, "cf_901");
  assert.equal(proc.body.rebind_id, "rb_new");
});

test("v04 G/M: stale local match response closed; partial candidate upload failure closes owned session", async () => {
  const calls = [];
  let oldResolve = null;
  let matchNo = 0, pickNo = 0;
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") { pickNo++; return { ok: true, session_id: pickNo === 1 ? "fs_old" : "fs_new" }; }
    if (p === "/api/upload-batches/rebind-match") {
      matchNo++;
      if (matchNo === 1) {
        return await new Promise(resolve => { oldResolve = resolve; });
      }
      return { ok: true, rebind_id: "rb_loc_new", batch_id: "ub_loc_stale", matched_total: 1, matched_count: 1, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 1, changed_total: 0, changed_items: [], unregistered_count: 0, unregistered_total: 0, unregistered_candidates: [], batch_state: { expected_total: 1, total_files: 1, manifest_sealed: true } };
    }
    return { ok: true, batch: { batch_id: "ub_loc_stale", manifest_sealed: true } };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_loc_stale", true);
  const pOld = sb.handleRebindLocalFolder();
  for (let i = 0; i < 100 && !oldResolve; i++) await new Promise(r => setTimeout(r, 0));
  assert.ok(oldResolve);
  sb.clearRebindState();
  await sb.handleRebindLocalFolder();
  assert.equal(sb.UH_STATE.rebindSessionId, "fs_new");
  assert.equal(sb.UH_STATE.rebindId, "rb_loc_new");
  oldResolve({ ok: true, rebind_id: "rb_loc_old", batch_id: "ub_loc_stale", matched_total: 1, matched_count: 1, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 1, retryable_total: 1, changed_total: 0, changed_items: [], unregistered_count: 0, unregistered_total: 0, unregistered_candidates: [], batch_state: { expected_total: 1, total_files: 1, manifest_sealed: true } });
  await pOld;
  assert.equal(sb.UH_STATE.rebindSessionId, "fs_new", "舊本機核對不得覆寫新資料夾會話");
  assert.equal(sb.UH_STATE.rebindId, "rb_loc_new");
  assert.ok(calls.some(c => c.path === "/api/upload-folder/close" && c.body.session_id === "fs_old"), "過期操作持有的資料夾會話必須關閉");
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb_loc_old"), "過期操作持有的核對會話必須關閉");
  assert.ok(!calls.some(c => c.path === "/api/upload-folder/close" && c.body.session_id === "fs_new"));

  // 候選上傳中途失敗（第 2 段）也要關閉本次持有的核對會話，不留 complete=false 會話
  let candPage = 0;
  const sb2 = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") return { ok: true, rebind_id: "rb_fail" };
    if (p === "/api/upload-batches/rebind-candidates") {
      candPage++;
      if (candPage === 2) return { ok: false, error: "注入第2段上傳失敗" };
      return { ok: true, received: 200 };
    }
    return { ok: true };
  });
  const many = [];
  for (let i = 0; i < 201; i++) many.push({ name: "f.pdf", webkitRelativePath: `p/f${i}.pdf`, size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "a".repeat(64) });
  await sb2.openUploadBatchDetail("ub_fail", true);
  await sb2.handleRebindBrowserFiles(many, []);
  assert.equal(candPage, 2);
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb_fail"), "上傳失敗必須關閉已建立的核對會話");
  assert.equal(sb2.UH_STATE.rebindId, "");
  assert.equal(sb2.UH_STATE.rebindBusy, false);
  assert.ok(sb2._toasts.some(t => t.err && t.msg.includes("核對來源檔案失敗")));
});

test("v04 M: selected new candidates confirm in chunks, release map/index File refs before processing", async () => {
  const N = 501;
  const calls = [];
  let uploaded = [];
  let confirmCalls = [];
  let processSeen = 0;
  let mapNonZero = 0;
  const batchState = { batch_id: "ub_big", status: "running", expected_total: N, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: N, running_count: 0, has_issues: true };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") return { ok: true, rebind_id: "rb_big" };
    if (p === "/api/upload-batches/rebind-candidates") {
      for (const c of (body.candidates || [])) uploaded.push({ ...c, candidate_index: uploaded.length });
      return { ok: true, received: uploaded.length };
    }
    if (p === "/api/upload-batches/rebind-match") {
      const off = Number(body.unregistered_offset || 0);
      const lim = Number(body.unregistered_limit || 0);
      const slice = lim > 0 ? uploaded.slice(off, off + lim) : [];
      return {
        ok: true, rebind_id: "rb_big", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 0,
        changed_total: 0, changed_items: [], unregistered_total: uploaded.length, unregistered_count: uploaded.length,
        unregistered_offset: off, unregistered_limit: lim, unregistered_next_offset: off + slice.length < uploaded.length ? off + slice.length : null,
        unregistered_candidates: slice, batch_state: batchState,
      };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/rebind-confirm") {
      confirmCalls.push((body.paths || []).length);
      const registered = (body.paths || []).map((rel, i) => ({ relative_path: rel, item_id: "big_" + calls.length + "_" + i, confirm_token: "cf_big_" + i }));
      return { ok: true, registered, inserted_count: registered.length, batch: { ...batchState, total_files: Math.min(N, uploaded.length) } };
    }
    if (p === "/api/upload-batches/process-item") {
      processSeen++;
      if (sb.UH_STATE.rebindCandidateFiles.size !== 0 || Object.keys(sb.UH_STATE.rebindNewFiles).length !== 0) mapNonZero++;
      return { ok: true, status: "success", batch: { ...batchState, manifest_sealed: true, status: "completed", success_count: N, pending_count: 0 } };
    }
    if (p === "/api/upload-batches/seal") return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
    if (p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: batchState, items: [], total: 0 };
    return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
  });
  await sb.openUploadBatchDetail("ub_big", true);
  const files = [];
  for (let i = 0; i < N; i++) files.push({ name: `f${i}.pdf`, webkitRelativePath: `bulk/f${i}.pdf`, size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "a".repeat(64) });
  await sb.handleRebindBrowserFiles(files, []);
  assert.equal(uploaded.length, N);
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 100, "僅保留目前頁候選");
  // 逐頁勾選全部 501 筆
  const box = sb._getEl("uhRebindResult");
  for (;;) {
    for (const c of (sb.UH_STATE.rebindNewCandidates || [])) {
      const p = c.relative_path;
      box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? p : "") } });
    }
    if (sb.UH_STATE.rebindNewNextOffset == null) break;
    await box.onclick({ target: { id: "uhNewNext" } });
  }
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, N);
  await sb.runReboundRetry();
  assert.deepEqual(confirmCalls, [500, 1], "大量新路徑需分段確認，最後一段才封存");
  assert.equal(processSeen, N);
  assert.equal(mapNonZero, 0, "送出確認並移交佇列後，候選／新檔 Map 參照應立即清空");
  assert.equal(sb.UH_STATE.rebindCandidateFiles.size, 0);
  assert.equal(sb.UH_STATE.rebindFiles.length, 0);
  assert.equal(sb._getEl("uhRebindResult").innerHTML, "");
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb_big"));
});

test("v04 M: local large selection also confirms in chunks before segmented retry", async () => {
  const N = 1200;
  const calls = [];
  const paths = Array.from({ length: N }, (_, i) => `loc/file_${String(i).padStart(4, "0")}.pdf`);
  const batchState = { batch_id: "ub_loc_big", status: "running", expected_total: N, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: N, running_count: 0, has_issues: true };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_big" };
    if (p === "/api/upload-batches/rebind-match") return {
      ok: true, rebind_id: "rb_loc_big", batch_id: "ub_loc_big", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 0, ignored_count: 0,
      retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: N, unregistered_count: N, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: 100,
      unregistered_candidates: paths.slice(0, 100).map((rel, i) => ({ relative_path: rel, candidate_relative_path: rel, candidate_index: i, file_name: rel.split("/").pop(), file_size: 1, file_mtime_ms: 1, file_fingerprint: "1:1" })),
      batch_state: batchState,
    };
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/rebind-confirm") {
      const ps = body.paths || [];
      return { ok: true, registered: ps.map((rel, i) => ({ relative_path: rel, item_id: "li_" + i, confirm_token: "" })), inserted_count: ps.length, batch: { ...batchState, total_files: Math.min(N, calls.length) } };
    }
    if (p === "/api/upload-batches/process-local-segment") return { ok: true, has_more: false, next_after_seq: 1, results: [], batch: { ...batchState, status: "completed", manifest_sealed: true, success_count: N, pending_count: 0 } };
    if (p === "/api/upload-batches/seal") return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: batchState, items: [], total: 0 };
    return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_loc_big", true);
  // 模擬跨頁已選全部 1200 筆（meta map 不必有 file）
  for (let i = 0; i < N; i++) {
    sb.UH_STATE.rebindSelectedNew.add(paths[i]);
    sb.UH_STATE.rebindNewMetaByPath[paths[i]] = { relative_path: paths[i], candidate_index: i, file_size: 1, file_mtime_ms: 1, file_fingerprint: "1:1" };
  }
  await sb.handleRebindLocalFolder();
  // handle 重設狀態，重新放入選取以驗證大量確認分段
  for (let i = 0; i < N; i++) {
    sb.UH_STATE.rebindSelectedNew.add(paths[i]);
    sb.UH_STATE.rebindNewMetaByPath[paths[i]] = { relative_path: paths[i], candidate_index: i, file_size: 1, file_mtime_ms: 1, file_fingerprint: "1:1" };
  }
  await sb.runReboundRetry();
  const confirmBodies = calls.filter(c => c.path === "/api/upload-batches/rebind-confirm").map(c => c.body.paths.length);
  assert.deepEqual(confirmBodies, [500, 500, 200]);
  const procReq = calls.filter(c => c.path === "/api/upload-batches/process-local-segment").at(-1);
  assert.ok(procReq, "登記完成後才分段重試");
  assert.equal("confirm_tokens" in procReq.body, false);
});

test("v05 G/M: direct reselect during matching supersedes old op; processing disables selection controls explicitly", async () => {
  const calls = [];
  let oldResolve = null, matchNo = 0, openNo = 0, procResolve = null, holdProc = true;
  const batchState = { batch_id: "ub_v05", status: "running", expected_total: 1, total_files: 1, manifest_sealed: true, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: false };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") { openNo++; return { ok: true, rebind_id: openNo === 1 ? "rb_old" : "rb_new" }; }
    if (p === "/api/upload-batches/rebind-candidates") return { ok: true, received: 1 };
    if (p === "/api/upload-batches/rebind-match") {
      matchNo++;
      if (matchNo === 1) return await new Promise(resolve => { oldResolve = resolve; });
      return {
        ok: true, rebind_id: "rb_new", matched_total: 1, matched_count: 1, missing_count: 0, ignored_count: 0,
        changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_candidates: [],
        matched_items: [{ item_id: "item_new901", relative_path: "AXI91345678901.pdf", candidate_relative_path: "AXI91345678901.pdf", candidate_index: 0, file_name: "AXI91345678901.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "a".repeat(64), fingerprint_match: true, confirm_token: "cf_new901" }],
        batch_state: batchState, needs_sealing: false, retryable_total: 1,
      };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-item") {
      if (holdProc) {
        holdProc = false;
        return await new Promise(resolve => { procResolve = resolve; });
      }
      return { ok: true, status: "success", batch: { ...batchState, status: "completed", success_count: 1 } };
    }
    if (p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batchState, status: "completed", success_count: 1 } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: batchState, items: [], total: 0 };
    return { ok: true };
  });
  await sb.openUploadBatchDetail("ub_v05", true);
  const fOld = { name: "AXI91345678901.pdf", webkitRelativePath: "AXI91345678901.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "b".repeat(64) };
  const fNew = { name: "AXI91345678901.pdf", webkitRelativePath: "AXI91345678901.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "a".repeat(64) };
  const pOld = sb.handleRebindBrowserFiles([fOld], []);
  for (let i = 0; i < 100 && !oldResolve; i++) await new Promise(r => setTimeout(r, 0));
  assert.ok(oldResolve);
  // 沒有先按關閉，直接再次選取（核對中）必須取代舊操作，不能被靜默忽略
  await sb.handleRebindBrowserFiles([fNew], []);
  assert.equal(sb.UH_STATE.rebindId, "rb_new");
  assert.equal(sb.UH_STATE.rebindFiles[0].itemId, "item_new901");
  assert.equal(sb.UH_STATE.rebindFiles[0].confirmToken, "cf_new901");
  oldResolve({
    ok: true, rebind_id: "rb_old", matched_total: 1, matched_count: 1, missing_count: 0, ignored_count: 0,
    changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_candidates: [],
    matched_items: [{ item_id: "item_old902", relative_path: "AXI91345678901.pdf", candidate_relative_path: "AXI91345678901.pdf", candidate_index: 0, file_name: "AXI91345678901.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "c".repeat(64), fingerprint_match: true, confirm_token: "cf_old902" }],
    batch_state: batchState, needs_sealing: false,
  });
  await pOld;
  assert.equal(sb.UH_STATE.rebindId, "rb_new");
  assert.equal(sb.UH_STATE.rebindFiles[0].itemId, "item_new901");
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb_old"));
  assert.ok(!calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb_new"));

  // 真正處理中：選檔與拖放明示停用；即使事件進來也拒絕且不使用舊檔
  const pRun = sb.runReboundRetry();
  for (let i = 0; i < 100 && !calls.some(c => c.path === "/api/upload-batches/process-item"); i++) await new Promise(r => setTimeout(r, 0));
  assert.equal(sb.UH_STATE.rebindProcessing, true);
  assert.equal(sb._getEl("uhRebindPickFiles").disabled, true, "處理中選檔按鈕必須停用");
  assert.equal(sb._getEl("uhRebindPickLocal").disabled, true);
  assert.equal(sb._getEl("uhRebindDrop").getAttribute("aria-disabled"), "true");
  const openBefore = openNo;
  await sb.handleRebindBrowserFiles([fOld], []);
  assert.equal(openNo, openBefore, "處理中不得默默另開核對");
  assert.ok(sb._toasts.some(t => t.err && t.msg.includes("正在處理上傳重試")));
  assert.equal(sb.UH_STATE.rebindId, "rb_new", "原處理狀態不得被舊檔覆蓋");
  // 放行 process 回應並完成本次重試
  assert.equal(typeof procResolve, "function");
  procResolve({ ok: true, status: "success", batch: { ...batchState, status: "completed", success_count: 1 } });
  await pRun;
  assert.equal(sb.UH_STATE.rebindProcessing, false);
  assert.equal(sb._getEl("uhRebindPickFiles").disabled, false, "處理結束後選檔控制恢復");
});

test("v05 group6: second confirm chunk failure keeps 500 confirmed items by item_id and retries all 501 once", async () => {
  const N = 501;
  const calls = [];
  const uploaded = [];
  const confirmCalls = [];
  const processedIds = [];
  let failNextSingle = true;
  let mapsNonZero = 0;
  const batchState = { batch_id: "ub_retry501", status: "running", expected_total: N, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: N, running_count: 0, has_issues: true };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") return { ok: true, rebind_id: "rb_r501" };
    if (p === "/api/upload-batches/rebind-candidates") {
      for (const c of (body.candidates || [])) uploaded.push({ ...c, candidate_index: uploaded.length });
      return { ok: true, received: uploaded.length };
    }
    if (p === "/api/upload-batches/rebind-match") {
      const off = Number(body.unregistered_offset || 0);
      const lim = Number(body.unregistered_limit || 0);
      const slice = lim > 0 ? uploaded.slice(off, off + lim) : [];
      return {
        ok: true, rebind_id: "rb_r501", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 0,
        changed_total: 0, changed_items: [], unregistered_total: uploaded.length, unregistered_count: uploaded.length,
        unregistered_offset: off, unregistered_limit: lim, unregistered_next_offset: off + slice.length < uploaded.length ? off + slice.length : null,
        unregistered_candidates: slice, batch_state: batchState,
      };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/rebind-confirm") {
      const ps = body.paths || [];
      confirmCalls.push(ps.length);
      if (ps.length === 1 && failNextSingle) {
        failNextSingle = false;
        return { ok: false, error: "注入第2段登記失敗" };
      }
      const reg = ps.map(rel => {
        const idx = uploaded.findIndex(u => u.relative_path === rel);
        return { relative_path: rel, item_id: "r501_" + idx, confirm_token: "cf_r501_" + idx };
      });
      return { ok: true, registered: reg, inserted_count: reg.length, batch: { ...batchState, total_files: 500 } };
    }
    if (p === "/api/upload-batches/process-item") {
      processedIds.push(body.item_id);
      if (sb.UH_STATE.rebindCandidateFiles.size !== 0 || Object.keys(sb.UH_STATE.rebindNewFiles).length !== 0) mapsNonZero++;
      return { ok: true, status: "success", batch: { ...batchState, manifest_sealed: true, status: "completed", success_count: N, pending_count: 0 } };
    }
    if (p === "/api/upload-batches/seal") return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed", success_count: N } };
    if (p === "/api/upload-batches/finalize") return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed", success_count: N } };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" }, items: [], total: 0 };
    return { ok: true, batch: { ...batchState, manifest_sealed: true, status: "completed" } };
  });
  await sb.openUploadBatchDetail("ub_retry501", true);
  const files = [];
  for (let i = 0; i < N; i++) files.push({ name: `f${i}.pdf`, webkitRelativePath: `bulk/f${i}.pdf`, size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "a".repeat(64) });
  await sb.handleRebindBrowserFiles(files, []);
  const box = sb._getEl("uhRebindResult");
  for (;;) {
    for (const c of (sb.UH_STATE.rebindNewCandidates || [])) {
      box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? c.relative_path : "") } });
    }
    if (sb.UH_STATE.rebindNewNextOffset == null) break;
    await box.onclick({ target: { id: "uhNewNext" } });
  }
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, N);
  await sb.runReboundRetry(); // 第2段登記失敗
  assert.deepEqual(confirmCalls, [500, 1]);
  assert.equal(sb.UH_STATE.rebindConfirmedNew.size, 500, "前 500 個已確認項目必須按 item_id 保存");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 1);
  assert.equal(processedIds.length, 0, "登記未完成前不處理任何檔");
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, false, "失敗後可按原按鈕續傳");
  // 直接按原按鈕：只補登記最後 1 檔，然後處理先前 500 + 本段 1 共 501 檔，各僅一次
  await sb.runReboundRetry();
  assert.deepEqual(confirmCalls, [500, 1, 1]);
  assert.equal(processedIds.length, N, "應續接先前 500 份與末份，不能只送 1 次");
  assert.equal(new Set(processedIds).size, N, "每個 item_id 僅處理一次，不得重帳或漏檔");
  assert.equal(processedIds.includes("r501_0"), true);
  assert.equal(processedIds.includes("r501_500"), true);
  assert.equal(mapsNonZero, 0, "處理期間候選／新檔 Map 應已釋放");
  assert.equal(sb.UH_STATE.rebindConfirmedNew.size, 0);
  assert.equal(sb._getEl("uhRebindResult").innerHTML, "");
});

test("v05 UI: source sha missing candidate disabled, pending_verification shows resettle action", async () => {
  let finalized = false;
  const calls = [];
  const pvBatch = { batch_id: "ub_pv", status: "running", expected_total: 1, total_files: 1, manifest_sealed: true, pending_verification: true, success_count: 1, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: false, created_at: "2026-12-22T10:00:00+08:00" };
  const doneBatch = { ...pvBatch, status: "completed", pending_verification: false };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_shaerr" };
    if (p === "/api/upload-batches/rebind-match") return {
      ok: true, rebind_id: "rb_shaerr", batch_id: "ub_pv", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 0,
      changed_total: 0, changed_items: [], unregistered_total: 2, unregistered_count: 2, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null,
      unregistered_candidates: [
        { relative_path: "loc/good.pdf", candidate_index: 0, file_name: "good.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "a".repeat(64), source_sha_error: false },
        { relative_path: "loc/broken.pdf", candidate_index: 1, file_name: "broken.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "", source_sha_error: true, source_sha_error_reason: "無法讀取來源以計算內容摘要，請重新選取資料夾核對" },
      ],
      batch_state: { expected_total: 1, total_files: 1, manifest_sealed: true },
    };
    if (method === "POST" && p === "/api/upload-batches/finalize") { finalized = true; return { ok: true, batch: doneBatch }; }
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [finalized ? doneBatch : pvBatch], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: finalized ? doneBatch : pvBatch, items: [], total: 0 };
    return { ok: true };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_pv", true);
  assert.equal(sb.formatUploadBatchStatus(pvBatch).isCleanSuccess, false);
  assert.ok(sb.formatUploadBatchStatus(pvBatch).label.includes("待核對"));
  assert.equal(sb._getEl("uhResettleBtn").hidden, false, "pending_verification 必須顯示重新查詢／結算入口");
  await sb.handleRebindLocalFolder();
  const html = sb._getEl("uhRebindResult").innerHTML;
  assert.ok(html.includes("無法讀取來源以計算內容摘要"));
  const brokenIdx = html.indexOf("loc/broken.pdf");
  const inputTag = html.lastIndexOf("<input", brokenIdx);
  const inputEnd = html.indexOf(">", inputTag);
  assert.ok(html.slice(inputTag, inputEnd).includes("disabled"), "缺摘要候選不可勾選補列");
  // 重新查詢／結算入口呼叫 finalize 並刷新為 completed
  await sb._getEl("uhResettleBtn").onclick();
  assert.equal(finalized, true);
  assert.ok(calls.some(c => c.path === "/api/upload-batches/finalize" && c.body.batch_id === "ub_pv"));
  assert.ok(sb._getEl("uhDetailBanner").innerHTML.includes("全部完成"));
});

test("v06 V0601: lost confirm session rehydrates from held sources", async () => {
  const calls = [];
  const uploadedByRid = new Map();
  const confirmCalls = [];
  const processedIds = [];
  let openNo = 0;
  let confirmFirst = true;
  const batchState = { batch_id: "ub_v061", status: "running", expected_total: 2, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 2, running_count: 0, has_issues: true };
  const doneState = { ...batchState, manifest_sealed: true, status: "completed", success_count: 2, pending_count: 0, has_issues: false };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") {
      openNo++;
      return { ok: true, rebind_id: openNo === 1 ? "rb1" : "rb2" };
    }
    if (p === "/api/upload-batches/rebind-candidates") {
      if (!uploadedByRid.has(body.rebind_id)) uploadedByRid.set(body.rebind_id, []);
      const arr = uploadedByRid.get(body.rebind_id);
      for (const c of (body.candidates || [])) arr.push({ ...c, candidate_index: arr.length });
      return { ok: true, received: arr.length };
    }
    if (p === "/api/upload-batches/rebind-match") {
      const arr = uploadedByRid.get(body.rebind_id) || [];
      if (body.rebind_id === "rb1") {
        return { ok: true, rebind_id: "rb1", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: arr.length, unregistered_count: arr.length, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null, unregistered_candidates: arr, batch_state: batchState };
      }
      const m0 = { item_id: "m0", relative_path: "d/f0.pdf", candidate_relative_path: "d/f0.pdf", candidate_index: 0, file_name: "f0.pdf", file_size: 1, file_mtime_ms: 1, file_fingerprint: "1:1", file_sha256: "a".repeat(64), fingerprint_match: true, confirm_token: "cf2m0" };
      return { ok: true, rebind_id: "rb2", matched_total: 1, matched_count: 1, matched_items: [m0], missing_count: 0, ignored_count: 0, retryable_total: 1, changed_total: 0, changed_items: [], unregistered_total: 2, unregistered_count: 2, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null, unregistered_candidates: arr, batch_state: batchState };
    }
    if (p === "/api/upload-batches/rebind-confirm") {
      confirmCalls.push((body.paths || []).slice());
      if (confirmFirst) { confirmFirst = false; return { ok: false, error: "核對授權已失效，請重新核對來源" }; }
      const reg = (body.paths || []).map(rel => ({ relative_path: rel, item_id: "it_" + rel, confirm_token: "cf_" + rel }));
      return { ok: true, registered: reg, inserted_count: reg.length, batch: { ...batchState, total_files: 2 } };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-item") {
      processedIds.push(body.item_id);
      return { ok: true, status: "success", batch: doneState };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true };
  });
  await sb.openUploadBatchDetail("ub_v061", true);
  const files = [
    { name: "f0.pdf", webkitRelativePath: "d/f0.pdf", size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "a".repeat(64) },
    { name: "f1.pdf", webkitRelativePath: "d/f1.pdf", size: 1, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "b".repeat(64) },
  ];
  await sb.handleRebindBrowserFiles(files, []);
  const box = sb._getEl("uhRebindResult");
  for (const c of (sb.UH_STATE.rebindNewCandidates || [])) {
    box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? c.relative_path : "") } });
  }
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 2);
  await sb.runReboundRetry();
  assert.equal(openNo, 2, "lost session must open a fresh rebind session");
  assert.deepEqual(confirmCalls[0].sort(), ["d/f0.pdf", "d/f1.pdf"]);
  assert.deepEqual(confirmCalls[1], ["d/f1.pdf"]);
  assert.equal(new Set(processedIds).size, 2);
  assert.deepEqual(processedIds.sort(), ["it_d/f1.pdf", "m0"]);
  assert.equal(sb.UH_STATE.rebindConfirmedNew.size, 0);
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 0);
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, true);
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb1"));
});

test("v07 V0701: auto rematch compares check-time snapshots, stops changed local candidate, requires new confirmation", async () => {
  const calls = [];
  const fakeBox = () => sbRef._getEl("uhRebindResult");
  let matchNo = 0;
  let confirmNo = 0;
  const confirmBodies = [];
  const processedReq = [];
  const shaOld = "b".repeat(64);
  const shaNew = "c".repeat(64);
  const shaKeep = "a".repeat(64);
  const batchState = { batch_id: "ub_v071", status: "running", expected_total: 2, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true };
  const doneState = { ...batchState, manifest_sealed: true, status: "completed", success_count: 2, pending_count: 0, has_issues: false };
  const cand = (rel, sha) => ({ relative_path: rel, candidate_relative_path: rel, candidate_index: rel.includes("keep") ? 0 : 1, file_name: rel.split("/").pop(), file_size: 100, file_mtime_ms: 1, file_fingerprint: "100:1", file_sha256: sha });
  const sbRef = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_v071" };
    if (p === "/api/upload-batches/rebind-match") {
      const rid = body.rebind_id || "";
      if (rid === "rb2" || Number(body.limit) === 200) {
        return { ok: true, rebind_id: "rb2", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 2, ignored_count: 0, retryable_total: 2, changed_total: 0, changed_items: [], unregistered_total: 2, unregistered_count: 2, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null, unregistered_candidates: [cand("src/keep.pdf", shaKeep), cand("src/swap.pdf", shaNew)], batch_state: batchState, needs_sealing: false };
      }
      matchNo++;
      return { ok: true, rebind_id: "rb1", matched_total: 0, matched_count: 0, matched_items: [], missing_count: 2, ignored_count: 0, retryable_total: 2, changed_total: 0, changed_items: [], unregistered_total: 2, unregistered_count: 2, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null, unregistered_candidates: [cand("src/keep.pdf", shaKeep), cand("src/swap.pdf", shaOld)], batch_state: batchState, needs_sealing: false };
    }
    if (p === "/api/upload-batches/rebind-confirm") {
      confirmNo++;
      confirmBodies.push(body);
      if (body.rebind_id === "rb1") return { ok: false, error: "核對授權已失效，請重新核對來源" };
      const reg = (body.paths || []).map(rel => ({ relative_path: rel, item_id: "it_" + rel, confirm_token: "cf_" + rel }));
      return { ok: true, registered: reg, inserted_count: reg.length, batch: { ...batchState, total_files: 2 } };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-local-segment") {
      processedReq.push(body);
      return { ok: true, has_more: false, next_after_seq: 2, results: [], batch: doneState };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true };
  });
  sbRef.SERVER_LOCAL_DESKTOP = true;
  await sbRef.openUploadBatchDetail("ub_v071", true);
  await sbRef.handleRebindLocalFolder();
  const box = fakeBox();
  for (const c of (sbRef.UH_STATE.rebindNewCandidates || [])) {
    box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? c.relative_path : "") } });
  }
  assert.equal(sbRef.UH_STATE.rebindSelectedNew.size, 2);
  assert.equal(sbRef.UH_STATE.rebindSelectedSnapshots["src/swap.pdf"].file_sha256, shaOld, "snapshot must keep check-time sha");
  await sbRef.runReboundRetry();
  assert.equal(confirmNo, 1, "only the first failed confirm may be sent; changed item must not be auto-confirmed");
  assert.equal(sbRef.UH_STATE.rebindId, "rb2", "new session published for review");
  assert.deepEqual(Array.from(sbRef.UH_STATE.rebindSelectedNew), ["src/keep.pdf"], "changed item stopped; unchanged item kept");
  assert.equal(sbRef.UH_STATE.rebindSelectedSnapshots["src/swap.pdf"], undefined);
  assert.equal(sbRef.UH_STATE.rebindSelectedSnapshots["src/keep.pdf"].file_sha256, shaKeep);
  assert.equal(sbRef.UH_STATE.rebindSnapshotDiffs.length, 1);

  assert.equal(sbRef.UH_STATE.rebindSnapshotDiffs[0].relative_path, "src/swap.pdf");
  assert.equal(sbRef.UH_STATE.rebindSnapshotDiffs[0].old.file_sha256, shaOld, "original snapshot retained in diff");
  assert.equal(sbRef.UH_STATE.rebindSnapshotDiffs[0].new.file_sha256, shaNew, "rematch digest recorded as difference");
  assert.ok(box.innerHTML.includes("src/swap.pdf"), "UI must show changed path");
  assert.ok(sbRef._toasts.some(t => t.err), "error toast must surface difference");
  assert.equal(processedReq.length, 0, "changed item must not enter processing before new confirmation");
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rb1"));
  // user explicitly re-checks changed item -> new confirmation snapshot captured
  box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? "src/swap.pdf" : "") } });
  assert.equal(sbRef.UH_STATE.rebindSelectedSnapshots["src/swap.pdf"].file_sha256, shaNew);
  assert.equal(sbRef.UH_STATE.rebindSnapshotDiffs.length, 0);
  await sbRef.runReboundRetry();
  const rb2Confirms = confirmBodies.filter(b => b.rebind_id === "rb2");
  assert.equal(rb2Confirms.length, 1);
  assert.equal(rb2Confirms[0].confirmations["src/swap.pdf"].file_sha256, shaNew, "confirm request carries newly confirmed digest");
  assert.equal(rb2Confirms[0].confirmations["src/swap.pdf"].file_size, 100);
  assert.equal(rb2Confirms[0].confirmations["src/swap.pdf"].file_fingerprint, "100:1");
  assert.equal(rb2Confirms[0].confirmations["src/keep.pdf"].file_sha256, shaKeep);
  assert.equal(processedReq.length, 1, "processing runs only after explicit re-confirmation");
});
test("v07 V0702: auto rematch locks controls; stale reply cannot overwrite or close foreign session", async () => {
  const calls = [];
  const N = 101;
  const uploaded = new Map();
  let openNo = 0;
  let pauseResolve = null;
  let pauseReq = null;
  const sha = "a".repeat(64);
  const batchState = { batch_id: "ub_v072", status: "running", expected_total: N, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: N, running_count: 0, has_issues: true };
  const candMeta = (rel, idx) => ({ relative_path: rel, candidate_relative_path: rel, candidate_index: idx, file_name: rel.split("/").pop(), file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha });
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") {
      openNo++;
      return { ok: true, rebind_id: openNo === 1 ? "rbOld" : "rbNew" };
    }
    if (p === "/api/upload-batches/rebind-candidates") {
      if (!uploaded.has(body.rebind_id)) uploaded.set(body.rebind_id, []);
      for (const c of (body.candidates || [])) uploaded.get(body.rebind_id).push(c);
      return { ok: true, received: uploaded.get(body.rebind_id).length };
    }
    if (p === "/api/upload-batches/rebind-match") {
      const rid = body.rebind_id || "";
      const arr = uploaded.get(rid) || [];
      if (rid === "rbNew") {
        const uoff = Number(body.unregistered_offset || 0);
        const ulim = Number(body.unregistered_limit || 0);
        if (uoff >= 100) {
          return await new Promise(resolve => { pauseReq = body; pauseResolve = resolve; });
        }
        const slice = ulim > 0 ? arr.slice(uoff, uoff + ulim).map((c, i) => candMeta(c.relative_path, uoff + i)) : [];
        return { ok: true, rebind_id: "rbNew", matched_total: 0, matched_count: 0, matched_items: [], missing_count: N, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: N, unregistered_count: N, unregistered_offset: uoff, unregistered_limit: ulim, unregistered_next_offset: slice.length ? uoff + slice.length : null, unregistered_candidates: slice, batch_state: batchState };
      }
      const off = Number(body.unregistered_offset != null ? body.unregistered_offset : (body.offset || 0));
      const ulim = Number(body.unregistered_limit || 0);
      const slice = ulim > 0 ? arr.slice(off, off + ulim).map((c, i) => candMeta(c.relative_path, off + i)) : [];
      return { ok: true, rebind_id: rid, matched_total: 0, matched_count: 0, matched_items: [], missing_count: N, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: N, unregistered_count: N, unregistered_offset: off, unregistered_limit: ulim, unregistered_next_offset: off + slice.length < N ? off + slice.length : null, unregistered_candidates: slice, batch_state: batchState };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/rebind-confirm") return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
    return { ok: true };
  });
  await sb.openUploadBatchDetail("ub_v072", true);
  const files = [];
  for (let i = 0; i < N; i++) files.push({ name: `f${i}.pdf`, webkitRelativePath: `old/f${i}.pdf`, size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: sha });
  await sb.handleRebindBrowserFiles(files, []);
  const box = sb._getEl("uhRebindResult");
  for (;;) {
    for (const c of (sb.UH_STATE.rebindNewCandidates || [])) {
      box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? c.relative_path : "") } });
    }
    if (sb.UH_STATE.rebindNewNextOffset == null) break;
    await box.onclick({ target: { id: "uhNewNext" } });
  }
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, N);
  const pRun = sb.runReboundRetry();
  for (let i = 0; i < 500 && !pauseResolve; i++) await new Promise(r => setTimeout(r, 0));
  assert.ok(pauseReq && pauseReq.unregistered_offset === 100, "paused at rematch unregistered paging offset=100");
  assert.equal(sb.UH_STATE.rebindProcessing, true, "processing flag stays held through auto rematch");
  assert.equal(sb.UH_STATE.rebindBusy, true);
  assert.equal(sb._getEl("uhRebindPickFiles").disabled, true);
  assert.equal(sb._getEl("uhRebindDrop").getAttribute("aria-disabled"), "true");
  const openBefore = openNo;
  await sb.handleRebindBrowserFiles([{ name: "new.pdf", webkitRelativePath: "new/new.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: "e".repeat(64) }], []);
  assert.equal(openNo, openBefore, "new source selection must be rejected while auto rematch runs");
  assert.ok(sb._toasts.some(t => t.err), "rejection toast expected");
  assert.equal(sb.UH_STATE.rebindId, "rbOld", "new selection must not replace in-flight rematch state");
  sb.clearRebindState();
  sb.UH_STATE.rebindMode = "browser_files";
  sb.UH_STATE.rebindId = "rbForeign";
  sb.UH_STATE.rebindSelectedNew = new Set(["new/new.pdf"]);
  sb.UH_STATE.rebindSelectedSnapshots = { "new/new.pdf": { relative_path: "new/new.pdf", file_sha256: "e".repeat(64), file_size: 10, file_fingerprint: "10:1" } };
  sb.UH_STATE.rebindMatch = { ok: true, batch_id: "ub_v072", matched_total: 0, unregistered_total: 1, missing_count: 0, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_candidates: [], batch_state: batchState };
  pauseResolve({ ok: true, rebind_id: "rbNew", matched_total: 0, matched_count: 0, matched_items: [], missing_count: N, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: N, unregistered_count: N, unregistered_offset: 100, unregistered_limit: 100, unregistered_next_offset: null, unregistered_candidates: [], batch_state: batchState });
  await pRun;
  assert.equal(sb.UH_STATE.rebindProcessing, false, "outer finally restores processing state");
  assert.equal(sb.UH_STATE.rebindBusy, false);
  assert.equal(sb._getEl("uhRebindPickFiles").disabled, false);
  assert.equal(sb.UH_STATE.rebindId, "rbForeign", "stale rematch must not overwrite new session");
  assert.deepEqual(Array.from(sb.UH_STATE.rebindSelectedNew), ["new/new.pdf"], "stale rematch must not rewrite new selection");
  assert.equal(sb.UH_STATE.rebindMatch.unregistered_total, 1, "new match state kept");
  assert.equal(sb.UH_STATE.rebindSnapshotDiffs.length, 0);
  const closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  assert.ok(closes.includes("rbNew"), "stale rematch must close the session it created");
  assert.ok(!closes.includes("rbForeign"), "stale rematch must never close the new foreign session");
  assert.ok(!calls.some(c => c.path === "/api/upload-batches/process-item"), "no processing of old files");
});
test("v07 V0703: rematch pages must all succeed and count match before replacing selection", async () => {
  const calls = [];
  const N = 101;
  const uploaded = new Map();
  let openNo = 0;
  let mode = "normal";
  const sha = "a".repeat(64);
  const confirmBodies = [];
  const processedIds = [];
  const batchState = { batch_id: "ub_v073", status: "running", expected_total: N, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: N, running_count: 0, has_issues: true };
  const doneState = { ...batchState, manifest_sealed: true, status: "completed", success_count: N, pending_count: 0, has_issues: false };
  const candMeta = (rel, idx) => ({ relative_path: rel, candidate_relative_path: rel, candidate_index: idx, file_name: rel.split("/").pop(), file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha });
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") {
      openNo++;
      return { ok: true, rebind_id: "rb" + (openNo - 1) };
    }
    if (p === "/api/upload-batches/rebind-candidates") {
      if (!uploaded.has(body.rebind_id)) uploaded.set(body.rebind_id, []);
      for (const c of (body.candidates || [])) uploaded.get(body.rebind_id).push(c);
      return { ok: true, received: uploaded.get(body.rebind_id).length };
    }
    if (p === "/api/upload-batches/rebind-match") {
      const rid = body.rebind_id || "";
      const arr = uploaded.get(rid) || [];
      const uoff = Number(body.unregistered_offset || 0);
      const ulim = Number(body.unregistered_limit || 0);
      if (rid !== "rb0" && uoff > 0) {
        if (mode === "fail") return { ok: false, error: "inject page 400" };
        if (mode === "mismatch") return { ok: true, rebind_id: rid, matched_total: 0, matched_count: 0, matched_items: [], missing_count: N, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: N, unregistered_count: N, unregistered_offset: uoff, unregistered_limit: ulim, unregistered_next_offset: null, unregistered_candidates: [], batch_state: batchState };
      }
      const slice = ulim > 0 ? arr.slice(uoff, uoff + ulim).map((c, i) => candMeta(c.relative_path, uoff + i)) : [];
      return { ok: true, rebind_id: rid, matched_total: 0, matched_count: 0, matched_items: [], missing_count: N, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: N, unregistered_count: N, unregistered_offset: uoff, unregistered_limit: ulim, unregistered_next_offset: uoff + slice.length < N ? uoff + slice.length : null, unregistered_candidates: slice, batch_state: batchState };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/rebind-confirm") {
      confirmBodies.push(body);
      if (body.rebind_id === "rb0") return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      const reg = (body.paths || []).map(rel => ({ relative_path: rel, item_id: "it_" + rel, confirm_token: "cf_" + rel }));
      return { ok: true, registered: reg, inserted_count: reg.length, batch: { ...batchState, total_files: N } };
    }
    if (p === "/api/upload-batches/process-item") {
      processedIds.push(body.item_id);
      return { ok: true, status: "success", batch: { ...doneState } };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true };
  });
  await sb.openUploadBatchDetail("ub_v073", true);
  const files = [];
  for (let i = 0; i < N; i++) files.push({ name: `f${i}.pdf`, webkitRelativePath: `p/f${i}.pdf`, size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: sha });
  await sb.handleRebindBrowserFiles(files, []);
  const box = sb._getEl("uhRebindResult");
  for (;;) {
    for (const c of (sb.UH_STATE.rebindNewCandidates || [])) {
      box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? c.relative_path : "") } });
    }
    if (sb.UH_STATE.rebindNewNextOffset == null) break;
    await box.onclick({ target: { id: "uhNewNext" } });
  }
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, N);
  assert.equal(sb.UH_STATE.rebindSelectedSnapshots["p/f0.pdf"].file_sha256, sha);
  mode = "fail";
  await sb.runReboundRetry();
  assert.equal(sb.UH_STATE.rebindId, "rb0", "failed page keeps original session and selection");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, N, "selection preserved on rematch pagination failure");
  assert.equal(Object.keys(sb.UH_STATE.rebindSelectedSnapshots).length, N);
  assert.equal(sb.UH_STATE.rebindSnapshotDiffs.length, 0);
  assert.equal(confirmBodies.length, 1, "no confirm on failed rematch");
  assert.equal(processedIds.length, 0, "nothing processed after failed rematch");
  assert.ok(sb._toasts.some(t => t.err));
  let closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  assert.ok(closes.includes("rb1"), "new session released on page failure");
  assert.ok(!closes.includes("rb0"), "original session not closed by failed rematch");
  mode = "mismatch";
  await sb.runReboundRetry();
  assert.equal(sb.UH_STATE.rebindId, "rb0");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, N, "selection preserved on count mismatch");
  assert.equal(confirmBodies.length, 2);
  closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  assert.ok(closes.includes("rb2"), "count-mismatch session released");
  assert.ok(!closes.includes("rb0"));
  mode = "ok";
  await sb.runReboundRetry();
  assert.equal(openNo, 4, "initial open plus one recovery per click after failures");
  const rb3 = confirmBodies.find(b => b.rebind_id === "rb3");
  assert.ok(rb3, "successful rematch session confirmed");
  assert.equal(Object.keys(rb3.confirmations || {}).length, N, "all rematch selection confirmed with snapshots");
  assert.equal(rb3.confirmations["p/f100.pdf"].file_sha256, sha);
  assert.equal(rb3.confirmations["p/f100.pdf"].file_size, 10);
  assert.equal(processedIds.length, N, "processing starts only after complete rematch");
  assert.equal(new Set(processedIds).size, N);
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 0);
  assert.equal(sb.UH_STATE.rebindMatch, null);
});
test("v07 V0704: local rematch failure releases newly created session and keeps retryable source", async () => {
  const calls = [];
  const N = 201;
  let openNo = 0;
  let mode = "initial";
  const batchState = { batch_id: "ub_v074", status: "running", expected_total: N, total_files: N, manifest_sealed: true, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: N, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true };
  const doneState = { ...batchState, status: "completed", success_count: N, failed_count: 0, has_issues: false };
  const matchedPage = (off, len) => {
    const out = [];
    for (let i = off; i < off + len && i < N; i++) out.push({ item_id: "ml_" + i, relative_path: `loc/f${i}.pdf`, candidate_relative_path: `loc/f${i}.pdf`, candidate_index: i, file_name: `f${i}.pdf`, file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "a".repeat(64), fingerprint_match: true, confirm_token: "cf_" + i });
    return out;
  };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_v074" };
    if (p === "/api/upload-batches/rebind-match") {
      const rid = body.rebind_id || "";
      if (mode === "initial" || rid === "rbLoc1") {
        return { ok: true, rebind_id: "rbLoc1", matched_total: N, matched_count: N, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: N, changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_count: 0, unregistered_offset: 0, unregistered_limit: 0, unregistered_next_offset: null, unregistered_candidates: [], batch_state: batchState, needs_sealing: false };
      }
      if (!rid) {
        openNo++;
        const nid = "rbLocNew" + openNo;
        return { ok: true, rebind_id: nid, matched_total: N, matched_count: N, matched_items: matchedPage(0, 200), next_offset: 200, missing_count: 0, ignored_count: 0, retryable_total: N, changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_count: 0, unregistered_offset: 0, unregistered_limit: 0, unregistered_next_offset: null, unregistered_candidates: [], batch_state: batchState, needs_sealing: false };
      }
      const off = Number(body.offset || 0);
      if (off > 0 && mode === "fail") return { ok: false, error: "inject match page 400" };
      const page = matchedPage(off, 200);
      return { ok: true, rebind_id: rid, matched_total: N, matched_count: N, matched_items: page, missing_count: 0, ignored_count: 0, retryable_total: N, changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_count: 0, unregistered_offset: 0, unregistered_limit: 0, unregistered_next_offset: off + page.length < N ? off + page.length : null, unregistered_candidates: [], batch_state: batchState, needs_sealing: false };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-local-segment") {
      if (body.rebind_id === "rbLoc1") return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      return { ok: true, has_more: false, next_after_seq: N, results: [], batch: doneState };
    }
    if (p === "/api/upload-batches/finalize" || p === "/api/upload-batches/seal") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true, batch: doneState };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_v074", true);
  await sb.handleRebindLocalFolder();
  assert.equal(sb.UH_STATE.rebindId, "rbLoc1");
  mode = "fail";
  await sb.runReboundRetry();
  assert.equal(sb.UH_STATE.rebindId, "rbLoc1", "failed rematch keeps old session untransferred");
  assert.equal(sb.UH_STATE.rebindSessionId, "fs_v074");
  assert.equal(sb.UH_STATE.rebindProcessing, false);
  assert.ok(sb._toasts.some(t => t.err));
  let closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  let folderCloses = calls.filter(c => c.path === "/api/upload-folder/close").map(c => c.body.session_id);
  assert.ok(closes.includes("rbLocNew1"), "failed local rematch closes newly created session");
  assert.ok(!closes.includes("rbLoc1"), "old source session retained for retry");
  assert.ok(!folderCloses.includes("fs_v074"), "folder session retained for retry");
  mode = "ok";
  await sb.runReboundRetry();
  const procReqs = calls.filter(c => c.path === "/api/upload-batches/process-local-segment");
  assert.ok(procReqs.some(c => c.body.rebind_id === "rbLocNew2"), "successful rematch processed with new session");
  assert.equal(sb.UH_STATE.rebindMatch, null, "successful retry clears state");
  closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  assert.ok(closes.includes("rbLocNew2"));
  assert.ok(closes.includes("rbLoc1"), "old session closed after successful transfer");
});
test("v07 V0705: consecutive session loss stops after one automatic recovery per click", async () => {
  const calls = [];
  const uploaded = new Map();
  let openNo = 0;
  let allowRid = "";
  const sha = "d".repeat(64);
  const confirmRids = [];
  const processedIds = [];
  const batchState = { batch_id: "ub_v075", status: "running", expected_total: 1, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 1, running_count: 0, has_issues: true };
  const doneState = { ...batchState, manifest_sealed: true, status: "completed", success_count: 1, pending_count: 0, has_issues: false };
  const candMeta = (rel) => ({ relative_path: rel, candidate_relative_path: rel, candidate_index: 0, file_name: "only.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha });
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") {
      openNo++;
      return { ok: true, rebind_id: "rb" + (openNo - 1) };
    }
    if (p === "/api/upload-batches/rebind-candidates") {
      if (!uploaded.has(body.rebind_id)) uploaded.set(body.rebind_id, []);
      for (const c of (body.candidates || [])) uploaded.get(body.rebind_id).push(c);
      return { ok: true, received: uploaded.get(body.rebind_id).length };
    }
    if (p === "/api/upload-batches/rebind-match") {
      const rid = body.rebind_id || "";
      const arr = uploaded.get(rid) || [];
      return { ok: true, rebind_id: rid, matched_total: 0, matched_count: 0, matched_items: [], missing_count: 1, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [], unregistered_total: 1, unregistered_count: 1, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null, unregistered_candidates: arr.map(c => candMeta(c.relative_path)), batch_state: batchState };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/rebind-confirm") {
      confirmRids.push(body.rebind_id);
      if (body.rebind_id !== allowRid) return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      const reg = (body.paths || []).map(rel => ({ relative_path: rel, item_id: "it_" + rel, confirm_token: "cf_" + rel }));
      return { ok: true, registered: reg, inserted_count: reg.length, batch: { ...batchState, total_files: 1 } };
    }
    if (p === "/api/upload-batches/process-item") {
      processedIds.push(body.item_id);
      return { ok: true, status: "success", batch: doneState };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true, batch: doneState };
  });
  await sb.openUploadBatchDetail("ub_v075", true);
  await sb.handleRebindBrowserFiles([{ name: "only.pdf", webkitRelativePath: "only.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: sha }], []);
  const box = sb._getEl("uhRebindResult");
  for (const c of (sb.UH_STATE.rebindNewCandidates || [])) {
    box.onchange({ target: { id: "", checked: true, getAttribute: (k) => (k === "data-uh-newpath" ? c.relative_path : "") } });
  }
  assert.equal(openNo, 1);
  await sb.runReboundRetry();
  assert.deepEqual(confirmRids, ["rb0", "rb1"], "original session then single recovered session only");
  assert.equal(openNo, 2, "one click creates only one recovered session");
  assert.equal(sb.UH_STATE.rebindId, "", "over-limit current session released");
  assert.equal(sb.UH_STATE.rebindSessionReleased, true);
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 1, "selection preserved after auto-stop");
  assert.equal(sb.UH_STATE.rebindSelectedSnapshots["only.pdf"].file_sha256, sha);
  assert.equal(processedIds.length, 0, "nothing processed after auto-stop");
  assert.equal(sb.UH_STATE.rebindProcessing, false, "operation state restored");
  assert.equal(sb.UH_STATE.rebindBusy, false);
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, false, "retry button restored for manual retry");
  assert.ok(sb._toasts.some(t => t.err));
  let closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  assert.ok(closes.includes("rb1"), "over-limit session released");
  allowRid = "rb2";
  await sb.runReboundRetry();
  assert.equal(openNo, 3, "next manual click may recover once again");
  assert.deepEqual(processedIds, ["it_only.pdf"], "manual retry processes the preserved single item once");
  assert.equal(sb.UH_STATE.rebindMatch, null);
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 0);
  closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  assert.ok(closes.includes("rb2"));
});

/* ---------- v08 回歸 ---------- */
function _v08InputTag(html, needle) {
  const i = String(html || "").indexOf(needle);
  if (i < 0) return "";
  const start = html.lastIndexOf("<input", i);
  const end = html.indexOf(">", start);
  return start >= 0 && end > start ? html.slice(start, end + 1) : "";
}

test("v08 V0801 toggled: locked browser rematch rejects candidate and diff checkbox changes, restores UI, keeps disabled items after unlock", async () => {
  const calls = [];
  const sha = "a".repeat(64);
  const shaNew = "b".repeat(64);
  let openNo = 0;
  let pauseOpenedSeen = false;
  let pauseOpenedResolve = null;
  const batchState = { batch_id: "ub_v081b", status: "running", expected_total: 2, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 2, running_count: 0, has_issues: true };
  const candNormal = { relative_path: "p/normal.pdf", candidate_relative_path: "p/normal.pdf", candidate_index: 0, file_name: "normal.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha };
  const candBroken = { relative_path: "p/broken.pdf", candidate_relative_path: "p/broken.pdf", candidate_index: 1, file_name: "broken.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "", source_sha_error: true, source_sha_error_reason: "no source sha" };
  const diffItem = { item_id: "di1", relative_path: "p/diff.pdf", candidate_relative_path: "p/diff.pdf", expected: { file_size: 9, file_fingerprint: "9:1", file_sha256: "" }, actual: { file_size: 9, file_fingerprint: "9:2", file_sha256: shaNew } };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") {
      openNo++;
      if (openNo === 1) return { ok: true, rebind_id: "rb0" };
      pauseOpenedSeen = true;
      return await new Promise(resolve => { pauseOpenedResolve = resolve; });
    }
    if (p === "/api/upload-batches/rebind-candidates") return { ok: true, received: (body.candidates || []).length };
    if (p === "/api/upload-batches/rebind-match") {
      return {
        ok: true, rebind_id: body.rebind_id || "rb0", batch_id: "ub_v081b",
        matched_total: 0, matched_count: 0, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 0,
        changed_total: 1, changed_offset: 0, changed_limit: 100, changed_next_offset: null, changed_items: [diffItem],
        unregistered_total: 2, unregistered_count: 2, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null,
        unregistered_candidates: [candNormal, candBroken], batch_state: batchState, needs_sealing: false,
      };
    }
    if (p === "/api/upload-batches/rebind-confirm") return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: batchState, items: [], total: 0 };
    return { ok: true };
  });
  await sb.openUploadBatchDetail("ub_v081b", true);
  const files = [
    { name: "normal.pdf", webkitRelativePath: "p/normal.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: sha },
    { name: "broken.pdf", webkitRelativePath: "p/broken.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" },
  ];
  await sb.handleRebindBrowserFiles(files, []);
  const box = sb._getEl("uhRebindResult");
  assert.equal(sb.UH_STATE.rebindId, "rb0");
  box.onchange({ target: { id: "uhRebindConfirmChanged", checked: true } });
  box.onchange({ target: { id: "", checked: true, getAttribute: k => (k === "data-uh-newpath" ? "p/normal.pdf" : "") } });
  assert.equal(sb.UH_STATE.rebindConfirmChanged, true);
  assert.deepEqual(Array.from(sb.UH_STATE.rebindSelectedNew), ["p/normal.pdf"]);
  const fakeNormal = { disabled: false, getAttribute: k => (k === "data-uh-keep-disabled" ? "0" : null) };
  const fakeBroken = { disabled: false, getAttribute: k => (k === "data-uh-keep-disabled" ? "1" : null) };
  const fakeConfirm = { disabled: false, getAttribute: () => null };
  box.querySelectorAll = sel => (String(sel).includes("checkbox") ? [fakeNormal, fakeBroken, fakeConfirm] : []);
  const pRun = sb.runReboundRetry();
  for (let i = 0; i < 500 && !pauseOpenedSeen; i++) await new Promise(r => setTimeout(r, 0));
  assert.ok(pauseOpenedSeen, "rematch paused at rebind-open");
  assert.equal(sb.UH_STATE.rebindProcessing, true);
  assert.equal(fakeNormal.disabled, true, "lock disables candidate checkbox");
  assert.equal(fakeBroken.disabled, true);
  assert.equal(fakeConfirm.disabled, true, "lock disables diff confirm checkbox");
  sb.renderRebindMatchSummary(sb.UH_STATE.rebindMatch);
  const htmlPaused = box.innerHTML;
  const normalTag = _v08InputTag(htmlPaused, 'data-uh-newpath="p/normal.pdf"');
  const brokenTag = _v08InputTag(htmlPaused, 'data-uh-newpath="p/broken.pdf"');
  const confirmTag = _v08InputTag(htmlPaused, 'id="uhRebindConfirmChanged"');
  assert.ok(normalTag.includes("disabled"), normalTag);
  assert.ok(brokenTag.includes("disabled") && brokenTag.includes('data-uh-keep-disabled="1"'), brokenTag);
  assert.ok(confirmTag.includes("disabled"), confirmTag);
  const tNormal = { id: "", checked: false, getAttribute: k => (k === "data-uh-newpath" ? "p/normal.pdf" : "") };
  box.onchange({ target: tNormal });
  assert.equal(tNormal.checked, true, "uncheck must be reverted");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 1);
  assert.ok(sb.UH_STATE.rebindSelectedSnapshots["p/normal.pdf"]);
  const tConfirm = { id: "uhRebindConfirmChanged", checked: false };
  box.onchange({ target: tConfirm });
  assert.equal(tConfirm.checked, true, "confirm uncheck must be reverted");
  assert.equal(sb.UH_STATE.rebindConfirmChanged, true);
  assert.ok(sb._toasts.filter(t => t.err).length >= 2);
  pauseOpenedResolve({ ok: false, error: "inject rematch failure" });
  await pRun;
  assert.equal(sb.UH_STATE.rebindId, "rb0");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 1);
  assert.equal(sb.UH_STATE.rebindConfirmChanged, true);
  assert.equal(sb.UH_STATE.rebindProcessing, false);
  assert.equal(sb.UH_STATE.rebindBusy, false);
  assert.equal(fakeNormal.disabled, false, "normal item re-enabled after unlock");
  assert.equal(fakeConfirm.disabled, false);
  assert.equal(fakeBroken.disabled, true, "originally disabled item stays disabled after unlock");
  sb.renderRebindMatchSummary(sb.UH_STATE.rebindMatch);
  const htmlAfter = box.innerHTML;
  assert.ok(!_v08InputTag(htmlAfter, 'data-uh-newpath="p/normal.pdf"').includes("disabled"));
  assert.ok(_v08InputTag(htmlAfter, 'data-uh-newpath="p/broken.pdf"').includes("disabled"));
  box.onchange({ target: { id: "", checked: false, getAttribute: k => (k === "data-uh-newpath" ? "p/normal.pdf" : "") } });
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 0, "uncheck accepted only after unlock");
});

test("v08 V0801 togglel: locked local rematch rejects candidate and diff checkbox changes, restores UI, keeps disabled items after unlock", async () => {
  const calls = [];
  const sha = "a".repeat(64);
  const shaNew = "c".repeat(64);
  let pauseSeen = false;
  let pauseResolve = null;
  const batchState = { batch_id: "ub_v081l", status: "running", expected_total: 2, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: 2, running_count: 0, has_issues: true };
  const candNormal = { relative_path: "loc/normal.pdf", candidate_relative_path: "loc/normal.pdf", candidate_index: 0, file_name: "normal.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha };
  const candBroken = { relative_path: "loc/broken.pdf", candidate_relative_path: "loc/broken.pdf", candidate_index: 1, file_name: "broken.pdf", file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "", source_sha_error: true, source_sha_error_reason: "no source sha" };
  const diffItem = { item_id: "di1", relative_path: "loc/diff.pdf", candidate_relative_path: "loc/diff.pdf", expected: { file_size: 9, file_fingerprint: "9:1", file_sha256: "" }, actual: { file_size: 9, file_fingerprint: "9:2", file_sha256: shaNew } };
  const initial = {
    ok: true, rebind_id: "rbLoc0", batch_id: "ub_v081l",
    matched_total: 1, matched_count: 1, matched_items: [], missing_count: 0, ignored_count: 0, retryable_total: 1,
    changed_total: 1, changed_offset: 0, changed_limit: 100, changed_next_offset: null, changed_items: [diffItem],
    unregistered_total: 2, unregistered_count: 2, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: null,
    unregistered_candidates: [candNormal, candBroken], batch_state: batchState, needs_sealing: false,
  };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_v081l" };
    if (p === "/api/upload-batches/rebind-match") {
      if (Number(body.limit || 0) === 0) return initial;
      pauseSeen = true;
      return await new Promise(resolve => { pauseResolve = resolve; });
    }
    if (p === "/api/upload-batches/rebind-confirm") return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [], total: 0, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: batchState, items: [], total: 0 };
    return { ok: true };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_v081l", true);
  await sb.handleRebindLocalFolder();
  const box = sb._getEl("uhRebindResult");
  assert.equal(sb.UH_STATE.rebindId, "rbLoc0");
  box.onchange({ target: { id: "uhRebindConfirmChanged", checked: true } });
  box.onchange({ target: { id: "", checked: true, getAttribute: k => (k === "data-uh-newpath" ? "loc/normal.pdf" : "") } });
  assert.equal(sb.UH_STATE.rebindConfirmChanged, true);
  assert.deepEqual(Array.from(sb.UH_STATE.rebindSelectedNew), ["loc/normal.pdf"]);
  const fakeNormal = { disabled: false, getAttribute: k => (k === "data-uh-keep-disabled" ? "0" : null) };
  const fakeBroken = { disabled: false, getAttribute: k => (k === "data-uh-keep-disabled" ? "1" : null) };
  const fakeConfirm = { disabled: false, getAttribute: () => null };
  box.querySelectorAll = sel => (String(sel).includes("checkbox") ? [fakeNormal, fakeBroken, fakeConfirm] : []);
  const pRun = sb.runReboundRetry();
  for (let i = 0; i < 500 && !pauseSeen; i++) await new Promise(r => setTimeout(r, 0));
  assert.ok(pauseSeen, "local rematch paused");
  assert.equal(sb.UH_STATE.rebindProcessing, true);
  assert.equal(fakeNormal.disabled, true);
  assert.equal(fakeBroken.disabled, true);
  assert.equal(fakeConfirm.disabled, true);
  sb.renderRebindMatchSummary(sb.UH_STATE.rebindMatch);
  const htmlPaused = box.innerHTML;
  assert.ok(_v08InputTag(htmlPaused, 'data-uh-newpath="loc/normal.pdf"').includes("disabled"));
  assert.ok(_v08InputTag(htmlPaused, 'data-uh-newpath="loc/broken.pdf"').includes("disabled"));
  assert.ok(_v08InputTag(htmlPaused, 'id="uhRebindConfirmChanged"').includes("disabled"));
  const tNormal = { id: "", checked: false, getAttribute: k => (k === "data-uh-newpath" ? "loc/normal.pdf" : "") };
  box.onchange({ target: tNormal });
  assert.equal(tNormal.checked, true);
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 1);
  assert.ok(sb.UH_STATE.rebindSelectedSnapshots["loc/normal.pdf"]);
  const tConfirm = { id: "uhRebindConfirmChanged", checked: false };
  box.onchange({ target: tConfirm });
  assert.equal(tConfirm.checked, true);
  assert.equal(sb.UH_STATE.rebindConfirmChanged, true);
  assert.ok(sb._toasts.filter(t => t.err).length >= 2);
  pauseResolve({ ok: false, error: "inject rematch failure" });
  await pRun;
  assert.equal(sb.UH_STATE.rebindId, "rbLoc0");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 1);
  assert.equal(sb.UH_STATE.rebindConfirmChanged, true);
  assert.equal(sb.UH_STATE.rebindProcessing, false);
  assert.equal(sb.UH_STATE.rebindBusy, false);
  assert.equal(fakeNormal.disabled, false);
  assert.equal(fakeConfirm.disabled, false);
  assert.equal(fakeBroken.disabled, true);
  sb.renderRebindMatchSummary(sb.UH_STATE.rebindMatch);
  const htmlAfter = box.innerHTML;
  assert.ok(!_v08InputTag(htmlAfter, 'data-uh-newpath="loc/normal.pdf"').includes("disabled"));
  assert.ok(_v08InputTag(htmlAfter, 'data-uh-newpath="loc/broken.pdf"').includes("disabled"));
  box.onchange({ target: { id: "", checked: false, getAttribute: k => (k === "data-uh-newpath" ? "loc/normal.pdf" : "") } });
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 0);
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "fs_v081l") === false);
});

test("v08 V0802 diffl: local rematch requests first changed page, lists single diff, blocks send until confirmed", async () => {
  const calls = [];
  const matchReqs = [];
  const segmentReqs = [];
  const sha = "a".repeat(64);
  const shaNew = "d".repeat(64);
  const N = 401;
  const matchedPaths = Array.from({ length: N }, (_, i) => `loc/f${String(i).padStart(4, "0")}.pdf`);
  const changedRel = matchedPaths[N - 1];
  const batchState = { batch_id: "ub_v082s", status: "running", expected_total: N, total_files: N, manifest_sealed: true, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: N, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true };
  const doneState = { ...batchState, status: "completed", success_count: N, failed_count: 0, has_issues: false };
  const matchedPage = (off, len) => matchedPaths.slice(off, off + len).map((rel, i) => ({ item_id: "m" + (off + i), relative_path: rel, candidate_relative_path: rel, candidate_index: off + i, file_name: rel.split("/").pop(), file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha, fingerprint_match: true, confirm_token: "cf" + (off + i) }));
  const diffItem = { item_id: "m" + (N - 1), relative_path: changedRel, candidate_relative_path: changedRel, expected: { file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha }, actual: { file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: shaNew } };
  const initial = {
    ok: true, rebind_id: "rbLoc0", batch_id: "ub_v082s", matched_total: N, matched_count: N, matched_items: [], next_offset: null,
    missing_count: 0, ignored_count: 0, retryable_total: N, changed_total: 0, changed_fingerprint_count: 0, changed_items: [],
    unregistered_total: 0, unregistered_count: 0, unregistered_candidates: [], batch_state: batchState, needs_sealing: false,
  };
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_v082s" };
    if (p === "/api/upload-batches/rebind-match") {
      if (Number(body.limit || 0) === 0) return initial;
      matchReqs.push(body);
      const rid = body.rebind_id || "rbLocNew1";
      const off = Number(body.offset || 0);
      const page = matchedPage(off, 200);
      const nxt = off + page.length < N ? off + page.length : null;
      const clim = Number(body.changed_limit || 0);
      return {
        ok: true, rebind_id: rid, batch_id: "ub_v082s", matched_total: N, matched_count: N, matched_items: page, next_offset: nxt,
        missing_count: 0, ignored_count: 0, retryable_total: N,
        changed_total: 1, changed_fingerprint_count: 1, changed_offset: 0, changed_limit: clim, changed_next_offset: null,
        changed_items: clim > 0 ? [diffItem] : [],
        unregistered_total: 0, unregistered_count: 0, unregistered_offset: 0, unregistered_limit: 0, unregistered_next_offset: null,
        unregistered_candidates: [], batch_state: batchState, needs_sealing: false,
      };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-local-segment") {
      segmentReqs.push(body);
      if (body.rebind_id !== "rbLocNew1") return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      return { ok: true, has_more: false, next_after_seq: N, results: [], batch: doneState };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true, batch: doneState };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_v082s", true);
  await sb.handleRebindLocalFolder();
  assert.equal(sb.UH_STATE.rebindId, "rbLoc0");
  assert.equal(sb.UH_STATE.rebindChangedTotal, 0);
  await sb.runReboundRetry();
  assert.ok(matchReqs.length >= 3, "rematch paged through matched items");
  assert.equal(matchReqs[0].changed_limit, 100, "first local rematch page must request changed_limit=100");
  assert.ok(matchReqs[0].session_id === "fs_v082s" && !matchReqs[0].rebind_id);
  for (const r of matchReqs.slice(1)) assert.equal(r.changed_limit, 0, "later matched pages must send changed_limit=0");
  assert.equal(matchReqs[1].rebind_id, "rbLocNew1");
  assert.equal(sb.UH_STATE.rebindId, "rbLocNew1");
  assert.equal(sb.UH_STATE.rebindChangedTotal, 1);
  assert.equal(sb.UH_STATE.rebindChangedItems.length, 1, "single diff must be listed on first page");
  assert.equal(sb.UH_STATE.rebindChangedItems[0].relative_path, changedRel);
  assert.equal(sb.UH_STATE.rebindChangedItems[0].actual.file_sha256, shaNew);
  assert.equal(sb.UH_STATE.rebindConfirmChanged, false);
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, true, "unconfirmed diff blocks send");
  const html = sb._getEl("uhRebindResult").innerHTML;
  assert.ok(html.includes(changedRel), "UI must show changed item path");
  assert.ok(html.includes(shaNew.slice(0, 16)), "UI must show new content sha prefix");
  assert.ok(html.includes("本頁 1 檔"));
  assert.equal(segmentReqs.filter(r => r.rebind_id === "rbLocNew1").length, 0, "no send before diff confirmation");
  assert.ok(calls.some(c => c.path === "/api/upload-batches/rebind-close" && c.body.rebind_id === "rbLoc0"));
  const box = sb._getEl("uhRebindResult");
  box.onchange({ target: { id: "uhRebindConfirmChanged", checked: true } });
  assert.equal(sb.UH_STATE.rebindConfirmChanged, true);
  assert.equal(sb._getEl("uhRebindStartBtn").disabled, false);
  await sb.runReboundRetry();
  const sent = segmentReqs.filter(r => r.rebind_id === "rbLocNew1");
  assert.equal(sent.length, 1, "confirmed local retry runs against new session");
  assert.equal(sent[0].allow_changed, true);
  assert.equal(sb.UH_STATE.rebindMatch, null);
  const closed = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
  assert.ok(closed.includes("rbLoc0"));
  assert.ok(closed.includes("rbLocNew1"));
});

test("v08 V0802 diffl cross-page: local rematch returns changed cursor and UI pages all diffs", async () => {
  const matchReqs = [];
  const sha = "a".repeat(64);
  const N = 401;
  const totalChanged = 150;
  const matchedPaths = Array.from({ length: N }, (_, i) => `loc/m${i}.pdf`);
  const batchState = { batch_id: "ub_v082x", status: "running", expected_total: N, total_files: N, manifest_sealed: true, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: N, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true };
  const doneState = { ...batchState, status: "completed", success_count: N, failed_count: 0, has_issues: false };
  const matchedPage = (off, len) => matchedPaths.slice(off, off + len).map((rel, i) => ({ item_id: "m" + (off + i), relative_path: rel, candidate_relative_path: rel, candidate_index: off + i, file_name: rel.split("/").pop(), file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha, fingerprint_match: true, confirm_token: "cf" + (off + i) }));
  const changedItem = i => ({ item_id: "m" + i, relative_path: `loc/ch${i}.pdf`, candidate_relative_path: `loc/ch${i}.pdf`, expected: { file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha }, actual: { file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "e".repeat(64) } });
  const initial = {
    ok: true, rebind_id: "rbLoc0", batch_id: "ub_v082x", matched_total: N, matched_count: N, matched_items: [], next_offset: null,
    missing_count: 0, ignored_count: 0, retryable_total: N, changed_total: 0, changed_fingerprint_count: 0, changed_items: [],
    unregistered_total: 0, unregistered_count: 0, unregistered_candidates: [], batch_state: batchState, needs_sealing: false,
  };
  const sb = createUploadSandbox(async (method, p, body) => {
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_v082x" };
    if (p === "/api/upload-batches/rebind-match") {
      if (Number(body.limit || 0) === 0 && body.changed_offset == null) return initial;
      matchReqs.push(body);
      if (Number(body.changed_offset || 0) === 100) {
        return {
          ok: true, rebind_id: "rbLocNew1", batch_id: "ub_v082x", matched_total: 0, matched_count: 0, matched_items: [],
          missing_count: 0, ignored_count: 0, retryable_total: 0,
          changed_total: totalChanged, changed_fingerprint_count: totalChanged, changed_offset: 100, changed_limit: 100, changed_next_offset: null,
          changed_items: Array.from({ length: totalChanged - 100 }, (_, i) => changedItem(100 + i)),
          unregistered_total: 0, unregistered_count: 0, unregistered_candidates: [], batch_state: batchState, needs_sealing: false,
        };
      }
      const rid = body.rebind_id || "rbLocNew1";
      const off = Number(body.offset || 0);
      const page = matchedPage(off, 200);
      const nxt = off + page.length < N ? off + page.length : null;
      const clim = Number(body.changed_limit || 0);
      return {
        ok: true, rebind_id: rid, batch_id: "ub_v082x", matched_total: N, matched_count: N, matched_items: page, next_offset: nxt,
        missing_count: 0, ignored_count: 0, retryable_total: N,
        changed_total: totalChanged, changed_fingerprint_count: totalChanged,
        changed_offset: clim > 0 ? 0 : 0, changed_limit: clim,
        changed_next_offset: clim > 0 ? 100 : null,
        changed_items: clim > 0 ? Array.from({ length: 100 }, (_, i) => changedItem(i)) : [],
        unregistered_total: 0, unregistered_count: 0, unregistered_candidates: [], batch_state: batchState, needs_sealing: false,
      };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-local-segment") {
      if (body.rebind_id !== "rbLocNew1") return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      return { ok: true, has_more: false, next_after_seq: N, results: [], batch: doneState };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true, batch: doneState };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_v082x", true);
  await sb.handleRebindLocalFolder();
  assert.equal(sb.UH_STATE.rebindId, "rbLoc0");
  await sb.runReboundRetry();
  assert.equal(matchReqs[0].changed_limit, 100);
  for (const r of matchReqs.filter(x => Number(x.limit || 0) === 200).slice(1)) assert.equal(r.changed_limit, 0);
  assert.equal(sb.UH_STATE.rebindId, "rbLocNew1");
  assert.equal(sb.UH_STATE.rebindChangedTotal, totalChanged);
  assert.equal(sb.UH_STATE.rebindChangedItems.length, 100);
  assert.equal(sb.UH_STATE.rebindChangedOffset, 0);
  assert.equal(sb.UH_STATE.rebindChangedNextOffset, 100);
  const box = sb._getEl("uhRebindResult");
  let html = box.innerHTML;
  assert.ok(html.includes("loc/ch0.pdf") && !html.includes("loc/ch100.pdf"), "first diff page only");
  assert.ok(html.includes("第 1–100 / 共 150 筆"), "pager shows total diff count");
  assert.ok(!html.includes('id="uhChangedNext" type="button" disabled'), "changed next page available");
  await box.onclick({ target: { id: "uhChangedNext" } });
  const pageReq = matchReqs[matchReqs.length - 1];
  assert.equal(pageReq.changed_offset, 100);
  assert.equal(pageReq.changed_limit, 100);
  assert.equal(pageReq.unregistered_limit, 0);
  assert.equal(pageReq.rebind_id, "rbLocNew1");
  assert.equal(sb.UH_STATE.rebindChangedOffset, 100);
  assert.equal(sb.UH_STATE.rebindChangedItems.length, 50);
  assert.equal(sb.UH_STATE.rebindChangedNextOffset, null);
  html = box.innerHTML;
  assert.ok(html.includes("loc/ch100.pdf") && html.includes("loc/ch149.pdf") && !html.includes("loc/ch0.pdf"));
  assert.ok(html.includes("第 101–150 / 共 150 筆"));
  assert.ok(html.includes('id="uhChangedNext" type="button" disabled'));
  assert.ok(!_v08InputTag(html, 'id="uhRebindConfirmChanged"').includes("disabled"));
});

test("v08 V0802 boundl: local rematch with changed total but empty or unpagable diff page stops transfer and forbids confirmation", async () => {
  const sha = "a".repeat(64);
  const N = 200;
  const matchedPaths = Array.from({ length: N }, (_, i) => `loc/b${i}.pdf`);
  const changedItem = i => ({ item_id: "b" + i, relative_path: `loc/bd${i}.pdf`, candidate_relative_path: `loc/bd${i}.pdf`, expected: { file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha }, actual: { file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: "f".repeat(64) } });
  const matchedPage = (off, len) => matchedPaths.slice(off, off + len).map((rel, i) => ({ item_id: "mb" + (off + i), relative_path: rel, candidate_relative_path: rel, candidate_index: off + i, file_name: rel.split("/").pop(), file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha, fingerprint_match: true, confirm_token: "cfb" + (off + i) }));
  for (const kind of ["empty", "nopage"]) {
    const calls = [];
    const segmentReqs = [];
    const batchState = { batch_id: "ub_v082b", status: "running", expected_total: N, total_files: N, manifest_sealed: true, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: N, interrupted_count: 0, pending_count: 0, running_count: 0, has_issues: true };
    const initial = {
      ok: true, rebind_id: "rbLoc0", batch_id: "ub_v082b", matched_total: N, matched_count: N, matched_items: [], next_offset: null,
      missing_count: 0, ignored_count: 0, retryable_total: N, changed_total: 0, changed_fingerprint_count: 0, changed_items: [],
      unregistered_total: 0, unregistered_count: 0, unregistered_candidates: [], batch_state: batchState, needs_sealing: false,
    };
    const bad = {
      ok: true, rebind_id: "rbLocBad", batch_id: "ub_v082b", matched_total: N, matched_count: N, matched_items: matchedPage(0, N), next_offset: null,
      missing_count: 0, ignored_count: 0, retryable_total: N,
      changed_total: kind === "empty" ? 1 : 150, changed_fingerprint_count: kind === "empty" ? 1 : 150,
      changed_offset: 0, changed_limit: 100,
      changed_next_offset: null,
      changed_items: kind === "empty" ? [] : Array.from({ length: 100 }, (_, i) => changedItem(i)),
      unregistered_total: 0, unregistered_count: 0, unregistered_candidates: [], batch_state: batchState, needs_sealing: false,
    };
    const sb = createUploadSandbox(async (method, p, body) => {
      calls.push({ method, path: p, body });
      if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_v082b" };
      if (p === "/api/upload-batches/rebind-match") {
        if (Number(body.limit || 0) === 0) return initial;
        return bad;
      }
      if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
      if (p === "/api/upload-batches/process-local-segment") {
        segmentReqs.push(body);
        return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      }
      if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [batchState], total: 1, summary: {} };
      if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: batchState, items: [], total: 0 };
      return { ok: true, batch: batchState };
    });
    sb.SERVER_LOCAL_DESKTOP = true;
    await sb.openUploadBatchDetail("ub_v082b", true);
    await sb.handleRebindLocalFolder();
    assert.equal(sb.UH_STATE.rebindId, "rbLoc0");
    await sb.runReboundRetry();
    assert.equal(sb.UH_STATE.rebindId, "rbLoc0", kind + ": unusable diff first page must not transfer");
    assert.equal(sb.UH_STATE.rebindChangedTotal, 0);
    assert.equal(sb.UH_STATE.rebindChangedItems.length, 0);
    assert.equal(sb.UH_STATE.rebindProcessing, false);
    assert.equal(segmentReqs.filter(r => r.rebind_id === "rbLocBad").length, 0);
    const closes = calls.filter(c => c.path === "/api/upload-batches/rebind-close").map(c => c.body.rebind_id);
    assert.ok(closes.includes("rbLocBad"), kind + ": new session released on stop");
    assert.ok(!closes.includes("rbLoc0"), kind + ": old session retained");
    assert.ok(sb._toasts.some(t => t.err && t.msg.includes("自動重新核對失敗")));
    // unusable diff list can never be confirmed even if state is forced
    sb.UH_STATE.rebindChangedTotal = kind === "empty" ? 1 : 150;
    sb.UH_STATE.rebindChangedItems = [];
    sb.UH_STATE.rebindChangedOffset = 0;
    sb.UH_STATE.rebindChangedNextOffset = null;
    sb.UH_STATE.rebindConfirmChanged = true;
    sb.renderRebindMatchSummary(sb.UH_STATE.rebindMatch);
    const box = sb._getEl("uhRebindResult");
    const html = box.innerHTML;
    assert.ok(html.includes("差異清單未完整列出"), html.slice(0, 200));
    assert.ok(_v08InputTag(html, 'id="uhRebindConfirmChanged"').includes("disabled"));
    assert.equal(sb._getEl("uhRebindStartBtn").disabled, true);
    assert.ok(sb._getEl("uhRebindStartBtn").textContent.includes("差異清單不完整"));
    const before = calls.length;
    await sb.runReboundRetry();
    assert.equal(calls.length, before, kind + ": unusable diff confirmation sends nothing");
    assert.equal(segmentReqs.filter(r => r.rebind_id !== "rbLoc0").length, 0);
  }
});

test("v08 V0803 released local: released session disables and refuses remote paging, manual retry re-matches with ownership", async () => {
  const calls = [];
  const matchCalls = [];
  const segmentReqs = [];
  const openRids = new Set();
  const closedRids = new Set();
  let newNo = 0;
  let leakNo = 0;
  let allowConfirmRid = "";
  const sha = "a".repeat(64);
  const total = 101;
  const batchState = { batch_id: "ub_v083l", status: "running", expected_total: total, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: total, running_count: 0, has_issues: true };
  const doneState = { ...batchState, status: "completed", manifest_sealed: true, total_files: total, success_count: total, pending_count: 0, failed_count: 0, has_issues: false };
  const candMeta = i => ({ relative_path: `loc/f${i}.pdf`, candidate_relative_path: `loc/f${i}.pdf`, candidate_index: i, file_name: `f${i}.pdf`, file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha });
  const candPage = (off, len) => Array.from({ length: Math.max(0, Math.min(len, total - off)) }, (_, i) => candMeta(off + i));
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/pick-report-folder") return { ok: true, session_id: "fs_v083l" };
    if (p === "/api/upload-batches/rebind-match") {
      matchCalls.push(body);
      const uoff = Number(body.unregistered_offset || 0);
      const ulim = Number(body.unregistered_limit || 0);
      if (Number(body.limit || 0) === 0 && body.offset == null && body.unregistered_offset == null && !body.rebind_id) {
        openRids.add("rbLoc0");
        return {
          ok: true, rebind_id: "rbLoc0", batch_id: "ub_v083l", matched_total: 0, matched_count: 0, matched_items: [], next_offset: null,
          missing_count: 0, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [],
          unregistered_total: total, unregistered_count: total, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: 100,
          unregistered_candidates: candPage(0, 100), batch_state: batchState, needs_sealing: false,
        };
      }
      let rid = body.rebind_id || "";
      if (!rid) {
        if (Number(body.limit || 0) === 200) rid = "rbLocNew" + (++newNo);
        else rid = "rbLocLeak" + (++leakNo);
        openRids.add(rid);
      }
      if (Number(body.limit || 0) === 200) {
        return {
          ok: true, rebind_id: rid, batch_id: "ub_v083l", matched_total: 0, matched_count: 0, matched_items: [], next_offset: null,
          missing_count: 0, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [],
          unregistered_total: total, unregistered_count: total, unregistered_offset: 0, unregistered_limit: 100, unregistered_next_offset: 100,
          unregistered_candidates: candPage(0, 100), batch_state: batchState, needs_sealing: false,
        };
      }
      const page = uoff >= total ? [] : candPage(uoff, ulim);
      return {
        ok: true, rebind_id: rid, batch_id: "ub_v083l", matched_total: 0, matched_count: 0, matched_items: [], next_offset: null,
        missing_count: 0, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [],
        unregistered_total: total, unregistered_count: total, unregistered_offset: uoff, unregistered_limit: ulim,
        unregistered_next_offset: uoff + page.length < total ? uoff + page.length : null,
        unregistered_candidates: page, batch_state: batchState, needs_sealing: false,
      };
    }
    if (p === "/api/upload-batches/rebind-confirm") {
      if (!allowConfirmRid || body.rebind_id !== allowConfirmRid) {
        return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      }
      const reg = (body.paths || []).map(rel => ({ relative_path: rel, item_id: "it_" + rel, confirm_token: "cf_" + rel }));
      return { ok: true, registered: reg, inserted_count: reg.length, batch: { ...batchState, total_files: total } };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-local-segment") {
      segmentReqs.push(body);
      if (!allowConfirmRid || body.rebind_id !== allowConfirmRid) {
        return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      }
      return { ok: true, has_more: false, next_after_seq: total, results: [], batch: doneState };
    }
    if (p === "/api/upload-batches/rebind-close") {
      if (body.rebind_id) closedRids.add(body.rebind_id);
      return { ok: true };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true, batch: doneState };
  });
  sb.SERVER_LOCAL_DESKTOP = true;
  await sb.openUploadBatchDetail("ub_v083l", true);
  await sb.handleRebindLocalFolder();
  const box = sb._getEl("uhRebindResult");
  assert.equal(sb.UH_STATE.rebindId, "rbLoc0");
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 100);
  assert.equal(sb.UH_STATE.rebindNewNextOffset, 100);
  for (const c of sb.UH_STATE.rebindNewCandidates) {
    box.onchange({ target: { id: "", checked: true, getAttribute: k => (k === "data-uh-newpath" ? c.relative_path : "") } });
  }
  await box.onclick({ target: { id: "uhNewNext" } });
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 1);
  for (const c of sb.UH_STATE.rebindNewCandidates) {
    box.onchange({ target: { id: "", checked: true, getAttribute: k => (k === "data-uh-newpath" ? c.relative_path : "") } });
  }
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, total);
  assert.equal(Object.keys(sb.UH_STATE.rebindSelectedSnapshots).length, total);
  await sb.runReboundRetry();
  assert.equal(sb.UH_STATE.rebindSessionReleased, true);
  assert.equal(sb.UH_STATE.rebindId, "");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, total);
  assert.equal(sb.UH_STATE.rebindProcessing, false);
  assert.equal(sb.UH_STATE.rebindBusy, false);
  assert.equal(newNo, 1);
  assert.equal(leakNo, 0);
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 100);
  assert.equal(sb.UH_STATE.rebindNewNextOffset, 100);
  const htmlReleased = box.innerHTML;
  assert.ok(htmlReleased.includes("第 1–100 / 共 101 筆"));
  const matchCountAfterRelease = matchCalls.length;
  const callCountAfterRelease = calls.length;
  await box.onclick({ target: { id: "uhNewNext" } });
  assert.equal(matchCalls.length, matchCountAfterRelease, "released pager must not send remote page request");
  assert.equal(calls.length, callCountAfterRelease, "released pager must not call any API");
  assert.equal(leakNo, 0, "no anonymous session created");
  assert.equal(sb.UH_STATE.rebindId, "");
  assert.equal(sb.UH_STATE.rebindNewOffset, 0);
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 100);
  assert.ok(sb._toasts.some(t => t.err && t.msg.includes("停用遠端翻頁")));
  await assert.rejects(sb.fetchRebindMatchPage({ unregistered_offset: 100, unregistered_limit: 100, changed_limit: 0 }), /停用遠端翻頁/);
  assert.equal(calls.length, callCountAfterRelease, "fetchRebindMatchPage refuses before HTTP");
  assert.ok(htmlReleased.includes('id="uhNewNext" type="button" disabled'), "pager disabled after release");
  allowConfirmRid = "rbLocNew2";
  await sb.runReboundRetry();
  assert.equal(newNo, 2, "manual retry re-verifies in a new owned session");
  assert.equal(leakNo, 0);
  assert.equal(sb.UH_STATE.rebindMatch, null);
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 0);
  assert.equal(segmentReqs.filter(r => r.rebind_id === "rbLocNew2").length, 1);
  assert.ok(closedRids.has("rbLoc0"));
  assert.ok(closedRids.has("rbLocNew1"));
  assert.ok(closedRids.has("rbLocNew2"));
  for (const rid of openRids) assert.ok(closedRids.has(rid), "every opened session must be closed: " + rid);
});

test("v08 V0803 released browser: released session disables and refuses remote paging, manual retry re-matches with ownership", async () => {
  const calls = [];
  const matchCalls = [];
  const processed = [];
  const openRids = new Set();
  const closedRids = new Set();
  const uploadedByRid = new Map();
  let openNo = 0;
  let leakNo = 0;
  let allowConfirmRid = "";
  const sha = "a".repeat(64);
  const total = 101;
  const batchState = { batch_id: "ub_v083b", status: "running", expected_total: total, total_files: 0, manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0, failed_count: 0, interrupted_count: 0, pending_count: total, running_count: 0, has_issues: true };
  const doneState = { ...batchState, status: "completed", manifest_sealed: true, total_files: total, success_count: total, pending_count: 0, failed_count: 0, has_issues: false };
  const metaFor = (rows, off, len) => rows.slice(off, off + len).map((c, i) => ({ relative_path: c.relative_path, candidate_relative_path: c.relative_path, candidate_index: off + i, file_name: c.relative_path.split("/").pop(), file_size: 10, file_mtime_ms: 1, file_fingerprint: "10:1", file_sha256: sha }));
  const sb = createUploadSandbox(async (method, p, body) => {
    calls.push({ method, path: p, body });
    if (p === "/api/upload-batches/rebind-open") {
      openNo++;
      const rid = openNo === 1 ? "rb0" : ("rbNew" + (openNo - 1));
      openRids.add(rid);
      return { ok: true, rebind_id: rid };
    }
    if (p === "/api/upload-batches/rebind-candidates") {
      if (!uploadedByRid.has(body.rebind_id)) uploadedByRid.set(body.rebind_id, []);
      const arr = uploadedByRid.get(body.rebind_id);
      for (const c of (body.candidates || [])) arr.push(c);
      return { ok: true, received: arr.length };
    }
    if (p === "/api/upload-batches/rebind-match") {
      matchCalls.push(body);
      let rid = body.rebind_id || "";
      if (!rid) { rid = "rbLeak" + (++leakNo); openRids.add(rid); }
      const rows = uploadedByRid.get(rid) || [];
      const uoff = Number(body.unregistered_offset || 0);
      const ulim = Number(body.unregistered_limit || 0);
      const page = uoff >= total ? [] : metaFor(rows, uoff, ulim);
      return {
        ok: true, rebind_id: rid, batch_id: "ub_v083b", matched_total: 0, matched_count: 0, matched_items: [], next_offset: null,
        missing_count: 0, ignored_count: 0, retryable_total: 0, changed_total: 0, changed_items: [],
        unregistered_total: total, unregistered_count: total, unregistered_offset: uoff, unregistered_limit: ulim,
        unregistered_next_offset: uoff + page.length < total ? uoff + page.length : null,
        unregistered_candidates: page, batch_state: batchState, needs_sealing: false,
      };
    }
    if (p === "/api/upload-batches/rebind-confirm") {
      if (!allowConfirmRid || body.rebind_id !== allowConfirmRid) {
        return { ok: false, error: "\u6838\u5c0d\u6388\u6b0a\u5df2\u5931\u6548\uff0c\u8acb\u91cd\u65b0\u6838\u5c0d\u4f86\u6e90" };
      }
      const reg = (body.paths || []).map(rel => ({ relative_path: rel, item_id: "it_" + rel, confirm_token: "cf_" + rel }));
      return { ok: true, registered: reg, inserted_count: reg.length, batch: { ...batchState, total_files: total } };
    }
    if (p === "/api/upload-batches/retry-begin") return { ok: true, batch: batchState };
    if (p === "/api/upload-batches/process-item") {
      processed.push(body);
      return { ok: true, status: "success", batch: { ...doneState, manifest_sealed: false } };
    }
    if (p === "/api/upload-batches/rebind-close") {
      if (body.rebind_id) closedRids.add(body.rebind_id);
      return { ok: true };
    }
    if (p === "/api/upload-batches/seal" || p === "/api/upload-batches/finalize") return { ok: true, batch: doneState };
    if (method === "GET" && p.startsWith("/api/upload-batches?")) return { ok: true, items: [doneState], total: 1, summary: {} };
    if (method === "GET" && p.startsWith("/api/upload-batches/detail?")) return { ok: true, batch: doneState, items: [], total: 0 };
    return { ok: true, batch: doneState };
  });
  await sb.openUploadBatchDetail("ub_v083b", true);
  const files = Array.from({ length: total }, (_, i) => ({ name: `f${i}.pdf`, webkitRelativePath: `p/f${i}.pdf`, size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==", _mockSha256: sha }));
  await sb.handleRebindBrowserFiles(files, []);
  const box = sb._getEl("uhRebindResult");
  assert.equal(sb.UH_STATE.rebindId, "rb0");
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 100);
  assert.equal(sb.UH_STATE.rebindNewNextOffset, 100);
  for (const c of sb.UH_STATE.rebindNewCandidates) {
    box.onchange({ target: { id: "", checked: true, getAttribute: k => (k === "data-uh-newpath" ? c.relative_path : "") } });
  }
  await box.onclick({ target: { id: "uhNewNext" } });
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 1);
  for (const c of sb.UH_STATE.rebindNewCandidates) {
    box.onchange({ target: { id: "", checked: true, getAttribute: k => (k === "data-uh-newpath" ? c.relative_path : "") } });
  }
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, total);
  assert.equal(Object.keys(sb.UH_STATE.rebindSelectedSnapshots).length, total);
  await sb.runReboundRetry();
  assert.equal(sb.UH_STATE.rebindSessionReleased, true);
  assert.equal(sb.UH_STATE.rebindId, "");
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, total);
  assert.equal(sb.UH_STATE.rebindProcessing, false);
  assert.equal(sb.UH_STATE.rebindBusy, false);
  assert.equal(openNo, 2);
  assert.equal(leakNo, 0);
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 100);
  assert.equal(sb.UH_STATE.rebindNewNextOffset, 100);
  const htmlReleased = box.innerHTML;
  assert.ok(htmlReleased.includes("第 1–100 / 共 101 筆"));
  const callCountAfterRelease = calls.length;
  await box.onclick({ target: { id: "uhNewNext" } });
  assert.equal(calls.length, callCountAfterRelease, "released pager must not call any API");
  assert.equal(leakNo, 0, "no anonymous browser session created");
  assert.equal(sb.UH_STATE.rebindId, "");
  assert.equal(sb.UH_STATE.rebindNewOffset, 0);
  assert.equal(sb.UH_STATE.rebindNewCandidates.length, 100);
  assert.ok(sb._toasts.some(t => t.err && t.msg.includes("停用遠端翻頁")));
  await assert.rejects(sb.fetchRebindMatchPage({ unregistered_offset: 100, unregistered_limit: 100, changed_limit: 0 }), /停用遠端翻頁/);
  assert.equal(calls.length, callCountAfterRelease, "fetchRebindMatchPage refuses before HTTP");
  assert.ok(htmlReleased.includes('id="uhNewNext" type="button" disabled'), "pager disabled after release");
  allowConfirmRid = "rbNew2";
  await sb.runReboundRetry();
  assert.equal(openNo, 3, "manual retry opens one new owned session");
  assert.equal(leakNo, 0);
  assert.equal(sb.UH_STATE.rebindMatch, null);
  assert.equal(sb.UH_STATE.rebindSelectedNew.size, 0);
  assert.equal(processed.length, total, "manual retry processes all confirmed items once");
  assert.ok(processed.every(x => x.rebind_id === "rbNew2"));
  assert.ok(closedRids.has("rb0"));
  assert.ok(closedRids.has("rbNew1"));
  assert.ok(closedRids.has("rbNew2"));
  for (const rid of openRids) assert.ok(closedRids.has(rid), "every opened session must be closed: " + rid);
});
test("大批量分段處理只移除已登記的檔案，網路中斷保留原順序", async () => {
  for (const scan of [false, true]) {
    const batch = { batch_id: "ub_drop", expected_total: 405, total_files: 200, manifest_sealed: false };
    let registered = 0;
    const sb = createUploadSandbox(async (_, path, body) => {
      if (path.endsWith("/register-segment")) {
        if (++registered === 2) throw new Error("斷線");
        return { ok: true, batch, registered: body.items.map(x => ({ relative_path: x.relative_path, item_id: x.relative_path })) };
      }
      return { ok: true, batch, status: "success" };
    });
    const files = Array.from({ length: 405 }, (_, i) => ({
      name: "r" + i + ".pdf", size: scan ? 0 : 1, lastModified: 2, _mockBlob: true, _mockBase64: "YQ==",
    }));
    await sb.addFiles(files);
    await sb.analyze();
    assert.equal(registered, 2);
    const remaining = scan ? sb.getUpScanFailures() : sb.getUpFiles();
    assert.deepEqual(Array.from(remaining, f => f.file_name || f.name), files.slice(200).map(f => f.name));
    assert.equal(sb.getUpQ().busy, false);
    assert.ok(!sb._apiCalls.some(c => c.path.endsWith("/seal")));
  }
});

test("跨段上傳不重掃全部檔案，完成即釋放，只在開頁時更新相關報表", async () => {
  const batch = { batch_id: "ub_many", expected_total: 1001, total_files: 1001, success_count: 1001, status: "completed" };
  const lengths = [], sent = new Set(), refreshes = [];
  const sb = createUploadSandbox(async (_, path, body) => {
    if (path.endsWith("/register-segment")) {
      lengths.push(body.items.length);
      return { ok: true, batch, registered: body.items.map(x => ({ relative_path: x.relative_path, item_id: x.relative_path })) };
    }
    if (path.endsWith("/process-item")) sent.add(body.item_id);
    return { ok: true, batch, status: "success" };
  });
  for (const fn of ["loadTax", "loadSettlements", "loadWalletList", "loadIncomeList"]) {
    sb[fn] = async force => refreshes.push([fn, force]);
  }
  const files = Array.from({ length: 1001 }, (_, i) => ({
    name: "AXI88000000001.pdf", webkitRelativePath: i + "/AXI88000000001.pdf", size: 1,
    lastModified: 1, _mockBlob: true, _mockBase64: "YQ==",
  }));
  await sb.addFiles(files);
  await sb.analyze();
  assert.deepEqual(lengths, [200, 200, 200, 200, 200, 1]);
  assert.equal(sent.size, files.length);
  assert.equal(sb.getUpFiles().length, 0);
  assert.equal(sb.getUpQ().rows.length + sb.getUpQ().matched.length, 0);
  assert.deepEqual(refreshes, []);
  assert.equal(sb.refreshUploadedReportsForView("inc"), false);
  assert.equal(sb.refreshUploadedReportsForView("taxquery"), true);
  assert.equal(sb.refreshUploadedReportsForView("tax"), false);
  assert.deepEqual(refreshes, [["loadTax", true]]);
});

test("成功重試後展開先前失敗原因，保留最近 20 筆並轉義訊息", () => {
  const sb = createUploadSandbox(async () => ({ ok: true }));
  const history = Array.from({ length: 21 }, (_, i) => ({
    attempt: i + 1, status: i === 20 ? "success" : "failed", stage: "writing",
    error: i === 0 ? "已截斷" : i === 20 ? "" : "<b>失敗</b>", at: "2026-04-01T08:21:00+08:00",
  }));
  const html = sb.uploadAttemptDetails({ attempt_history: history });
  assert.ok(html.includes("最近 20 筆") && html.includes("&lt;b&gt;失敗&lt;/b&gt;"));
  assert.ok(!html.includes("已截斷") && !html.includes("<b>"));
  assert.ok(html.indexOf("第 21 次") < html.indexOf("第 20 次"));
  assert.equal(sb.uploadAttemptDetails({ attempt_history: [] }), "");
});

test("v09 V09-05: fileSha256Hex prefers crypto.subtle.digest and falls back to pure JS with identical digest and event-loop yield", async () => {
  const nodeCrypto = await import("node:crypto");
  const sample = new TextEncoder().encode("shopee-v09-sha256-payload-驗證測試-1234567890");
  const expected = nodeCrypto.createHash("sha256").update(sample).digest("hex");

  // 1) 優先使用原生 crypto.subtle.digest
  const sbNative = createUploadSandbox(async () => ({ ok: true }));
  let subtleCalls = 0;
  sbNative.crypto = {
    subtle: {
      async digest(alg, data) {
        subtleCalls++;
        assert.equal(alg, "SHA-256");
        return await globalThis.crypto.subtle.digest(alg, data);
      },
    },
  };
  const hNative = await sbNative.fileSha256Hex({ async arrayBuffer() { return sample.buffer.slice(0); } });
  assert.equal(subtleCalls, 1);
  assert.equal(hNative, expected);

  // 2) crypto.subtle 不可用（或拋錯）時回退純 JS sha256HexBytes，雜湊完全一致且有讓出事件迴圈
  const sbFallback = createUploadSandbox(async () => ({ ok: true }));
  let yieldTicks = 0;
  sbFallback.setTimeout = (fn, ms) => {
    if (ms === 0) yieldTicks++;
    return setTimeout(fn, ms);
  };
  sbFallback.crypto = {
    subtle: {
      async digest() { throw new Error("insecure origin"); },
    },
  };
  const hFallback = await sbFallback.fileSha256Hex({ async arrayBuffer() { return sample.buffer.slice(0); } });
  assert.equal(hFallback, expected);
  assert.equal(hFallback, hNative);
  assert.ok(yieldTicks >= 1, "純 JS 回退應讓出事件迴圈");

  // 3) handleRebindBrowserFiles 多批（> 32 檔）雜湊時，批次間讓出事件迴圈
  let chunkYields = 0;
  const sbBatch = createUploadSandbox(async (_, p) => {
    if (p.endsWith("/rebind-open")) return { ok: true, rebind_id: "rb_v0905" };
    if (p.endsWith("/rebind-candidates")) return { ok: true, received: 40 };
    if (p.endsWith("/rebind-match")) {
      return {
        ok: true, rebind_id: "rb_v0905", matched_total: 0, matched_items: [],
        changed_total: 0, changed_items: [], unregistered_total: 0, unregistered_candidates: [],
        next_offset: null, changed_next_offset: null, unregistered_next_offset: null,
      };
    }
    return { ok: true };
  });
  sbBatch.crypto = globalThis.crypto;
  sbBatch.setTimeout = (fn, ms) => {
    if (ms === 0) chunkYields++;
    return setTimeout(fn, ms);
  };
  sbBatch.UH_STATE.activeBatchId = "ub_v0905";
  const manyFiles = Array.from({ length: 40 }, (_, i) => ({
    name: `f_${i}.pdf`,
    size: sample.byteLength,
    lastModified: 1000 + i,
    async arrayBuffer() { return sample.buffer.slice(0); },
  }));
  await sbBatch.handleRebindBrowserFiles(manyFiles, []);
  assert.ok(chunkYields >= 1, "批次雜湊之間應讓出事件迴圈避免凍結主執行緒");
});

test("v09 V09-07: overview refreshes loadOverviewBatch(true), loadTax returns null on error, and noteUploadReport prefers backend report_kind", async () => {
  // 1) noteUploadReport 優先使用後端回覆之 report_kind（不因檔名為 .xlsx 誤標兩種報表）
  const sb = createUploadSandbox(async (_, p, body) => {
    const batch = { batch_id: "ub_v0907", expected_total: 1, total_files: 1, success_count: 1, status: "completed" };
    if (p.endsWith("/create")) return { ok: true, batch };
    if (p.endsWith("/register-segment")) {
      return { ok: true, batch, registered: body.items.map(x => ({ relative_path: x.relative_path, item_id: "it_1" })) };
    }
    if (p.endsWith("/process-item")) {
      return { ok: true, batch, status: "success", report_kind: "income", message: "ok" };
    }
    return { ok: true, batch };
  });
  const calls = [];
  sb.loadTax = async f => { calls.push(["tax", f]); return { ok: true }; };
  sb.loadSettlements = async f => { calls.push(["stl", f]); return { ok: true }; };
  sb.loadIncomeList = async f => { calls.push(["inc", f]); return { ok: true }; };
  sb.loadWalletList = async f => { calls.push(["wlt", f]); return { ok: true }; };
  let failOvOnce = true;
  sb.loadOverviewBatch = async f => {
    calls.push(["ov", f]);
    if (failOvOnce) { failOvOnce = false; return null; }
    return { ok: true };
  };
  await sb.addFiles([{ name: "report_202612.xlsx", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" }]);
  await sb.analyze();

  // 僅標記 income（以及 overview_batch），不誤標 wallet
  assert.equal(sb.refreshUploadedReportsForView("wlt"), false);
  assert.equal(sb.hasPendingOverviewBatchRefresh(), true);

  // 切到 overview：同時刷新 loadIncomeList(true) 與 loadOverviewBatch(true)；首次 loadOverviewBatch 回 null 須保留重試
  sb._getEl("v-overview").classList.add("on");
  assert.equal(sb.refreshUploadedReportsForView("overview"), true);
  await new Promise(r => setTimeout(r, 15));
  assert.deepEqual(calls, [["inc", true], ["ov", true]]);
  assert.equal(sb.hasPendingOverviewBatchRefresh(), true, "loadOverviewBatch 失敗回 null 應保留重試旗標");

  // 再次進入 overview：只補刷 loadOverviewBatch(true) 並清掉旗標
  assert.equal(sb.refreshUploadedReportsForView("overview"), true);
  await new Promise(r => setTimeout(r, 15));
  assert.deepEqual(calls, [["inc", true], ["ov", true], ["ov", true]]);
  assert.equal(sb.hasPendingOverviewBatchRefresh(), false);
  assert.equal(sb.refreshUploadedReportsForView("overview"), false);

  // 2) 先看 inc 再切 overview：overview 仍須觸發 loadOverviewBatch(true)
  calls.length = 0;
  sb.refreshAffectedPagesAfterUpload(new Set(["wallet"]));
  assert.equal(sb.refreshUploadedReportsForView("wlt"), true);
  await new Promise(r => setTimeout(r, 15));
  assert.deepEqual(calls, [["wlt", true]]);
  assert.equal(sb.refreshUploadedReportsForView("overview"), true);
  await new Promise(r => setTimeout(r, 15));
  assert.deepEqual(calls, [["wlt", true], ["ov", true]]);

  // 3) 驗證 static/js/pages/tax.js 的 loadTax 失敗分支確實回傳 null，成功回傳資料
  const taxEls = new Map();
  const getTaxEl = id => {
    if (!taxEls.has(id)) taxEls.set(id, makeEl(id));
    return taxEls.get(id);
  };
  let failFetch = true;
  const taxSandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Set, Map, JSON, Error, Promise, encodeURIComponent,
    API_BASE: "http://127.0.0.1:8766",
    KIC: { doc: "", coin: "", act: "", turn: "" },
    document: { getElementById: getTaxEl, querySelector: () => null, querySelectorAll: () => [] },
    pgRender: () => {}, pgBind: () => {}, pgState: () => ({ page: 0, size: 20 }),
    cacheLoad: () => null, cacheSave: () => {},
    _ovRefresh: () => {}, goUpload: () => {}, esc: s => String(s ?? ""), api: async () => ({ ok: true }), toast: () => {},
    uiConfirm: async () => true, kpiCard: () => "", kpiVal: () => "", kpiNum: String, fmtN: String, fmt0: String,
    _bindSel: () => {}, _fillSel: () => {}, renderRuleCard: () => "",
    fetch: async () => {
      if (failFetch) throw new Error("network down");
      return { async json() { return { ok: true, items: [], total: 0, filtered_total: 0, has_more: false }; } };
    },
  };
  vm.createContext(taxSandbox);
  const taxSrc = fs.readFileSync(path.join(ROOT, "static/js/pages/tax.js"), "utf8");
  vm.runInContext(taxSrc, taxSandbox, { filename: "tax.js" });
  const rFail = await taxSandbox.loadTax(true);
  assert.equal(rFail, null, "loadTax 失敗必須明確回傳 null 以利延後刷新重試");
  failFetch = false;
  const rOk = await taxSandbox.loadTax(true);
  assert.equal(rOk && rOk.ok, true);

  // 4) 驗證 loadTax 失敗回傳 null 會讓 refreshUploadedReportsForView("tax") 重新排入待刷新
  let taxRetryFail = true;
  sb.loadTax = async () => {
    if (taxRetryFail) { taxRetryFail = false; return null; }
    return { ok: true };
  };
  sb.refreshAffectedPagesAfterUpload(new Set(["tax"]));
  assert.equal(sb.refreshUploadedReportsForView("tax"), true);
  await new Promise(r => setTimeout(r, 15));
  assert.equal(sb.refreshUploadedReportsForView("tax"), true, "loadTax 回傳 null 後應再次觸發待刷新");
  await new Promise(r => setTimeout(r, 15));
  assert.equal(sb.refreshUploadedReportsForView("tax"), false);
});

test("v10 V10-03: overview rapid view-switch does not duplicate loadOverviewBatch(true) and stale response cannot overwrite OV_BATCH", async () => {
  // 1) loadIncomeList(true) 尚未返回期間快速切離再切回 overview，僅觸發 1 次 loadOverviewBatch(true)
  const sb = createUploadSandbox(async () => ({ ok: true }));
  const calls = [];
  let resolveIncome;
  sb.loadIncomeList = async force => {
    calls.push(["inc_start", force]);
    await new Promise(r => { resolveIncome = r; });
    calls.push(["inc_end", force]);
    return { ok: true };
  };
  sb.loadOverviewBatch = async force => {
    calls.push(["ov", force]);
    return { ok: true };
  };

  sb.refreshAffectedPagesAfterUpload(new Set(["income"]));
  const ovView = sb._getEl("v-overview");
  ovView.classList.add("on");
  assert.equal(sb.refreshUploadedReportsForView("overview"), true);
  // loadIncomeList 仍在途時快速切離再切回 overview
  ovView.classList.remove("on");
  ovView.classList.add("on");
  assert.equal(sb.refreshUploadedReportsForView("overview"), true);
  await new Promise(r => setTimeout(r, 10));
  // 讓第一趟 loadIncomeList 完成，不應再次觸發第二趟 loadOverviewBatch(true)
  resolveIncome();
  await new Promise(r => setTimeout(r, 15));
  const ovCalls = calls.filter(x => x[0] === "ov");
  assert.equal(ovCalls.length, 1, "快速切頁不應重複觸發兩次併發 loadOverviewBatch(true): " + JSON.stringify(calls));
  assert.equal(sb.hasPendingOverviewBatchRefresh(), false);

  // 2) overview.js loadOverviewBatch 單調請求序號守衛：慢回的舊回應或舊失敗不可覆蓋較新的 OV_BATCH
  const ovEls = new Map();
  const getOvEl = id => {
    if (!ovEls.has(id)) {
      const el = makeEl(id);
      el.addEventListener = () => {};
      ovEls.set(id, el);
    }
    return ovEls.get(id);
  };
  const resolvers = [];
  const savedCache = [];
  const ovSandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Set, Map, JSON, Error, Promise, encodeURIComponent,
    setTimeout: () => 0,
    clearTimeout: () => {},
    API_BASE: "http://127.0.0.1:8766",
    document: { getElementById: getOvEl, querySelector: () => null, querySelectorAll: () => [] },
    cacheLoad: () => null,
    cacheSave: (k, d) => savedCache.push([k, d.tag]),
    esc: s => String(s ?? ""),
    ymLabel: y => String(y || ""),
    _fmtInt: n => String(n || 0),
    fetch: () => new Promise((res, rej) => { resolvers.push({ res, rej }); }),
  };
  vm.createContext(ovSandbox);
  const ovSrc = fs.readFileSync(path.join(ROOT, "static/js/pages/overview.js"), "utf8").replace(/\bboot\(\);/, "");
  vm.runInContext(ovSrc, ovSandbox, { filename: "overview.js" });
  // 屏蔽與本測無關的圖表 DOM 渲染細節
  vm.runInContext("renderOverview = () => {};", ovSandbox);

  const p1 = ovSandbox.loadOverviewBatch(true, "202611");
  const p2 = ovSandbox.loadOverviewBatch(true, "202612");
  assert.equal(resolvers.length, 2);
  // 較新的請求 2 先返回
  resolvers[1].res({ async json() { return { ok: true, tag: "new", yms: ["202612"], total: {} }; } });
  const r2 = await p2;
  assert.equal(r2.tag, "new");
  assert.equal(vm.runInContext("OV_BATCH.tag", ovSandbox), "new");
  // 較舊的請求 1 遲到返回，不得覆蓋 OV_BATCH 或快取
  resolvers[0].res({ async json() { return { ok: true, tag: "old", yms: ["202611"], total: {} }; } });
  await p1;
  assert.equal(vm.runInContext("OV_BATCH.tag", ovSandbox), "new");
  assert.deepEqual(savedCache, [["ov-batch-202612", "new"]]);

  // 較舊的請求 3 失敗於較新請求 4 之後，不得覆寫 OV_BATCH 亦不得回傳 null 誤觸重試
  const p3 = ovSandbox.loadOverviewBatch(true, "202610");
  const p4 = ovSandbox.loadOverviewBatch(true, "202612");
  resolvers[3].res({ async json() { return { ok: true, tag: "newest", yms: ["202612"], total: {} }; } });
  await p4;
  resolvers[2].rej(new Error("stale network error"));
  const r3 = await p3;
  assert.notEqual(r3, null, "遲到舊請求失敗不應回傳 null 觸發誤重試");
  assert.equal(vm.runInContext("OV_BATCH.tag", ovSandbox), "newest");
});

test("v09 V09-06: cancel during multi-segment browser upload stops immediately without registering remaining segments or sealing", async () => {
  const makeFiles = count => Array.from({ length: count }, (_, i) => ({
    name: `f${String(i).padStart(3, "0")}.pdf`,
    webkitRelativePath: `dir/f${String(i).padStart(3, "0")}.pdf`,
    size: 10 + i,
    lastModified: 1000 + i,
    _mockBlob: true,
    _mockBase64: "YQ==",
  }));

  // 情境 1：第 1 段處理 process-item 期間按中斷 → 後續分段不再呼叫 register-segment、不呼叫 seal、250 檔原序留存
  {
    const regCalls = [];
    const procCalls = [];
    let cancelCalled = 0;
    let sealCalled = 0;
    const baseBatch = {
      batch_id: "ub_v0906_s1", status: "running", expected_total: 450, total_files: 200,
      manifest_sealed: false, success_count: 1, duplicate_count: 0, review_count: 0,
      failed_count: 0, interrupted_count: 199, pending_count: 0, running_count: 0,
      unregistered_count: 250, retryable_count: 199, has_issues: true,
    };
    let sb;
    sb = createUploadSandbox(async (_, p, body) => {
      if (p.endsWith("/create")) return { ok: true, batch: { ...baseBatch, total_files: 0, success_count: 0, interrupted_count: 0 } };
      if (p.endsWith("/register-segment")) {
        regCalls.push(body.items.length);
        return {
          ok: true,
          batch: { ...baseBatch, total_files: 200, pending_count: 200, interrupted_count: 0 },
          registered: body.items.map(x => ({ relative_path: x.relative_path, item_id: "it_" + x.file_name })),
        };
      }
      if (p.endsWith("/process-item")) {
        procCalls.push(body.item_id);
        if (procCalls.length === 1) sb._getEl("btnCancelUpload").onclick();
        return { ok: true, status: "success", report_kind: "settlement", batch: { ...baseBatch, success_count: procCalls.length } };
      }
      if (p.endsWith("/seal")) { sealCalled++; return { ok: true, batch: baseBatch }; }
      if (p.endsWith("/cancel")) { cancelCalled++; return { ok: true, batch: { ...baseBatch, status: "cancelled" } }; }
      return { ok: true, batch: baseBatch };
    });

    const files = makeFiles(450);
    await sb.addFiles(files);
    await sb.analyze();

    assert.deepEqual(regCalls, [200], "第 1 段中斷後絕不可續送第 2、3 段 register-segment");
    assert.equal(sealCalled, 0, "中斷後不可呼叫 seal，批次須維持 manifest_sealed=false");
    assert.equal(cancelCalled, 1, "中斷後須呼叫 cancel 結束已登記段落");
    assert.deepEqual(
      Array.from(sb.getUpFiles(), f => f.name),
      files.slice(200).map(f => f.name),
      "未登記尾段 250 檔須原序保留於 upFiles",
    );
    const progTxt = sb._getEl("upProgTxt").textContent;
    const prevSub = sb._getEl("upPrevSub").textContent;
    const scanMsg = sb._getEl("upScanMsg").textContent;
    assert.ok(progTxt.includes("已立即停止") && progTxt.includes("250") && progTxt.includes("上傳歷史"), progTxt);
    assert.ok(prevSub.includes("已立即停止") && prevSub.includes("250"), prevSub);
    assert.ok(scanMsg.includes("已立即停止") && scanMsg.includes("250") && scanMsg.includes("上傳歷史"), scanMsg);
    assert.ok(sb._toasts.some(t => t.err && t.msg.includes("已立即停止") && t.msg.includes("250") && t.msg.includes("上傳歷史")));
  }

  // 情境 2：第 1 段 register-segment 飛行中按中斷 → 返回後立即 break，不處理檔案、不送後續分段、不封存
  {
    const regCalls = [];
    let procCalled = 0;
    let cancelCalled = 0;
    let sealCalled = 0;
    let resolveReg;
    const baseBatch = {
      batch_id: "ub_v0906_s2", status: "running", expected_total: 450, total_files: 200,
      manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0,
      failed_count: 0, interrupted_count: 200, pending_count: 0, running_count: 0,
      unregistered_count: 250, retryable_count: 200, has_issues: true,
    };
    const sb = createUploadSandbox(async (_, p, body) => {
      if (p.endsWith("/create")) return { ok: true, batch: { ...baseBatch, total_files: 0, interrupted_count: 0 } };
      if (p.endsWith("/register-segment")) {
        regCalls.push(body.items.length);
        return await new Promise(resolve => {
          resolveReg = () => resolve({
            ok: true,
            batch: { ...baseBatch, pending_count: 200, interrupted_count: 0 },
            registered: body.items.map(x => ({ relative_path: x.relative_path, item_id: "it_" + x.file_name })),
          });
        });
      }
      if (p.endsWith("/process-item")) { procCalled++; return { ok: true, status: "success", batch: baseBatch }; }
      if (p.endsWith("/seal")) { sealCalled++; return { ok: true, batch: baseBatch }; }
      if (p.endsWith("/cancel")) { cancelCalled++; return { ok: true, batch: { ...baseBatch, status: "cancelled" } }; }
      return { ok: true, batch: baseBatch };
    });

    const files = makeFiles(450);
    await sb.addFiles(files);
    const runP = sb.analyze();
    await new Promise(r => setTimeout(r, 10));
    assert.equal(regCalls.length, 1, "第 1 段 register-segment 應已在飛行中");
    sb._getEl("btnCancelUpload").onclick();
    resolveReg();
    await runP;

    assert.deepEqual(regCalls, [200], "register-segment 飛行中取消，返回後立即 break 不續送後續分段");
    assert.equal(procCalled, 0, "飛行中取消不應啟動本段 process-item");
    assert.equal(sealCalled, 0, "不可呼叫 seal");
    assert.equal(cancelCalled, 1, "應呼叫 cancel 處理已登記段");
    assert.deepEqual(Array.from(sb.getUpFiles(), f => f.name), files.slice(200).map(f => f.name));
    assert.ok(sb._getEl("upProgTxt").textContent.includes("已立即停止") && sb._getEl("upProgTxt").textContent.includes("250"));
  }

  // 情境 3：create 飛行中按中斷 → 0 次 register-segment、0 次 seal、全部 250 檔原序留存
  {
    let regCalled = 0;
    let sealCalled = 0;
    let cancelCalled = 0;
    let resolveCreate;
    const baseBatch = {
      batch_id: "ub_v0906_s3", status: "cancelled", expected_total: 250, total_files: 0,
      manifest_sealed: false, success_count: 0, duplicate_count: 0, review_count: 0,
      failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0,
      unregistered_count: 250, retryable_count: 0, has_issues: true,
    };
    const sb = createUploadSandbox(async (_, p) => {
      if (p.endsWith("/create")) {
        return await new Promise(resolve => {
          resolveCreate = () => resolve({ ok: true, batch: { ...baseBatch, status: "running" } });
        });
      }
      if (p.endsWith("/register-segment")) { regCalled++; return { ok: true, batch: baseBatch, registered: [] }; }
      if (p.endsWith("/seal")) { sealCalled++; return { ok: true, batch: baseBatch }; }
      if (p.endsWith("/cancel")) { cancelCalled++; return { ok: true, batch: baseBatch }; }
      return { ok: true, batch: baseBatch };
    });

    const files = makeFiles(250);
    await sb.addFiles(files);
    const runP = sb.analyze();
    await new Promise(r => setTimeout(r, 10));
    sb._getEl("btnCancelUpload").onclick();
    resolveCreate();
    await runP;

    assert.equal(regCalled, 0, "create 飛行中取消應完全不送任何 register-segment");
    assert.equal(sealCalled, 0);
    assert.equal(cancelCalled, 1);
    assert.deepEqual(Array.from(sb.getUpFiles(), f => f.name), files.map(f => f.name));
  }
});

test("v11 V0906-R1 & V0906-R2: create-error during cancel avoids empty batch id and unsealed zero-retryable shows seal guidance", async () => {
  // V0906-R1: /api/upload-batches/create 飛行中按取消且請求拋錯 → upScanMsg 不得出現空批次號「批次 」
  {
    let rejectCreate;
    const sb = createUploadSandbox(async (_, p) => {
      if (p.endsWith("/create")) {
        return await new Promise((_, reject) => {
          rejectCreate = () => reject(new Error("連線中斷"));
        });
      }
      return { ok: true };
    });
    const files = [
      { name: "a.pdf", webkitRelativePath: "d/a.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" },
      { name: "b.pdf", webkitRelativePath: "d/b.pdf", size: 11, lastModified: 2, _mockBlob: true, _mockBase64: "Yg==" },
    ];
    await sb.addFiles(files);
    const runP = sb.analyze();
    await new Promise(r => setTimeout(r, 10));
    sb._getEl("btnCancelUpload").onclick();
    rejectCreate();
    await runP;

    const msg = sb._getEl("upScanMsg").textContent;
    assert.ok(!/批次\s*[，,。]/.test(msg), "建立失敗且無 batch_id 時不可顯示空批次號: " + msg);
    assert.ok(msg.includes("尚未建立"), msg);
    assert.deepEqual(Array.from(sb.getUpFiles(), f => f.name), ["a.pdf", "b.pdf"]);
  }

  // V0906-R2: 最後幾筆剛好全部成功時按取消（retryable_count === 0、manifest_sealed === false）→ 顯示補封存引導而非「尚有 0 份待重試」
  {
    let procCount = 0;
    const batchDoneUnsealed = {
      batch_id: "ub_v0906_r2", status: "cancelled", expected_total: 2, total_files: 2,
      manifest_sealed: false, success_count: 2, duplicate_count: 0, review_count: 0,
      failed_count: 0, interrupted_count: 0, pending_count: 0, running_count: 0,
      unregistered_count: 0, retryable_count: 0, has_issues: true,
    };
    let sb;
    sb = createUploadSandbox(async (_, p, body) => {
      if (p.endsWith("/create")) return { ok: true, batch: { ...batchDoneUnsealed, status: "running", total_files: 0, success_count: 0 } };
      if (p.endsWith("/register-segment")) {
        return {
          ok: true,
          batch: { ...batchDoneUnsealed, status: "running", pending_count: 2, success_count: 0 },
          registered: body.items.map(x => ({ relative_path: x.relative_path, item_id: "it_" + x.file_name })),
        };
      }
      if (p.endsWith("/process-item")) {
        procCount++;
        if (procCount === 2) sb._getEl("btnCancelUpload").onclick();
        return { ok: true, status: "success", report_kind: "settlement", batch: { ...batchDoneUnsealed, status: "running", success_count: procCount } };
      }
      if (p.endsWith("/cancel")) return { ok: true, batch: batchDoneUnsealed };
      return { ok: true, batch: batchDoneUnsealed };
    });
    const files = [
      { name: "x1.pdf", webkitRelativePath: "d/x1.pdf", size: 10, lastModified: 1, _mockBlob: true, _mockBase64: "YQ==" },
      { name: "x2.pdf", webkitRelativePath: "d/x2.pdf", size: 11, lastModified: 2, _mockBlob: true, _mockBase64: "Yg==" },
    ];
    await sb.addFiles(files);
    await sb.analyze();

    const msg = sb._getEl("upScanMsg").textContent;
    assert.ok(msg.includes("清單尚未封存") && msg.includes("上傳歷史") && msg.includes("補封存"), msg);
    assert.ok(!msg.includes("0 份待重試"), "不應出現「尚有 0 份待重試檔案」: " + msg);
  }
});
