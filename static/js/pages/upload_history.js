/* ---------- 上傳歷史（PostgreSQL 持久化查詢、後端分頁、失敗匯出 Excel、中斷恢復與來源重新核對重試） ---------- */
const UH_STATE = {
  listPage: 0,
  listSize: 20,
  listTotal: 0,
  listItems: [],
  summary: null,
  activeBatchId: "",
  activeBatch: null,
  itemPage: 0,
  itemSize: 50,
  itemTotal: 0,
  items: [],
  rebindOpSeq: 0,           // 每次選取／關閉／換批遞增；所有非同步回寫前先核對
  rebindBusy: false,
  rebindProcessing: false,  // 真正入帳處理中（與核對中分開）；期間停用選檔與拖放
  rebindCancel: false,
  rebindMode: "",           // local_session | browser_files
  rebindSessionId: "",
  rebindId: "",             // 伺服器簽發的核對／重試授權
  rebindConfirmChanged: false,
  rebindConfirmTokens: {},  // 相容欄位（新制改為伺服器會話綁定 HMAC，不在前端彙整全批）
  rebindNewCandidates: [],  // 目前頁未註冊候選（游標分頁）
  rebindNewFiles: {},       // relative_path -> File（已載入頁候選）
  rebindNewMetaByPath: {},  // 已載入頁候選 metadata（跨頁選取保存）
  rebindNewTotal: 0,
  rebindNewOffset: 0,
  rebindNewLimit: 100,
  rebindNewNextOffset: null,
  rebindChangedItems: [],   // 目前頁差異明細
  rebindChangedTotal: 0,
  rebindChangedOffset: 0,
  rebindChangedLimit: 100,
  rebindChangedNextOffset: null,
  rebindCandidateFiles: new Map(), // candidate_index -> File（關閉/重試完成即清）
  rebindConfirmedNew: new Map(),   // item_id -> 已確認尚未處理 slot（跨確認失敗原地續傳）
  rebindSelectedNew: new Set(),
  rebindSelectedSnapshots: {}, // relative_path -> 勾選當刻的原確認摘要（SHA／大小／指紋；重核時據此逐項比對）
  rebindSnapshotDiffs: [],     // 重核後與原確認摘要不同／無法讀取而停止的已選項目（須重新確認）
  rebindSessionReleased: false, // 重試上限用盡時已釋放目前核對會話；下次操作先重新核對
  rebindFiles: [],          // [{ itemId, rel, file, ... }]
  rebindMatch: null,
};
let UH_LIST_SEQ = 0;
let UH_DETAIL_SEQ = 0;
let uhListTimer, uhItemTimer;
const uhDateFormatter = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});

const UH_SOURCE_ZH = {
  local_folder: "本機資料夾",
  drag_drop: "拖放上傳",
  remote_http: "瀏覽器上傳",
};

const UH_ITEM_STATUS_ZH = {
  pending: { label: "待處理", tag: "n" },
  running: { label: "處理中", tag: "b" },
  success: { label: "成功", tag: "g" },
  duplicate: { label: "重複略過", tag: "b" },
  needs_review: { label: "待核對", tag: "w" },
  failed: { label: "失敗", tag: "r" },
  interrupted: { label: "已中斷", tag: "w" },
};

const UH_STAGE_ZH = {
  queued: "排隊中",
  scanning: "掃描中",
  parsing: "解析中",
  writing: "寫入中",
  done: "已結束",
};

function _uhEl(id) {
  return document.getElementById(id);
}

function uhFmtTs(v) {
  if (!v) return "—";
  const s = String(v);
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return s;
  try {
    const parts = uhDateFormatter.formatToParts(d);
    const o = {};
    for (const p of parts) o[p.type] = p.value;
    return `${o.year}-${o.month}-${o.day} ${o.hour}:${o.minute}:${o.second}`;
  } catch (_) {
    return s;
  }
}

function uhIsRetryableBatch(b) {
  if (!b) return false;
  if (b.pending_verification) return true;
  const failed = Number(b.failed_count || 0);
  const unfinished = Number(b.interrupted_count || 0) + Number(b.pending_count || 0);
  const total = Number(b.total_files || 0);
  const expected = Number(b.expected_total || 0);
  const unregistered = Number(b.unregistered_count != null ? b.unregistered_count : (expected > 0 ? Math.max(0, expected - total) : 0)) || (b.manifest_sealed === false && expected > 0 && total >= expected ? 1 : 0);
  return failed + unfinished > 0 || unregistered > 0 || b.manifest_sealed === false;
}

function renderUploadHistoryKpis(summary) {
  const el = _uhEl("uhKpis");
  if (!el) return;
  const s = summary || { total_batches: 0, total_files: 0, issue_batches: 0, retryable_files: 0 };
  const has = summary !== null && summary !== undefined;
  el.innerHTML = [
    kpiCard({
      ttl: "歷史上傳批次", c: "#6C5CE7", s: "#F1EEFF", ic: KIC.doc,
      val: kpiVal(s.total_batches, has), pc: "p", pill: "PostgreSQL 持久保存",
      side: "跨重整與重啟保留完整紀錄",
    }),
    kpiCard({
      ttl: "累計處理檔案", c: "#0E7C86", s: "#E6F6FA", ic: KIC.turn,
      val: kpiVal(s.total_files, has), pc: "b", pill: "全部報表",
      side: "以相對路徑獨立追蹤同名檔案",
    }),
    kpiCard({
      ttl: "含失敗／中斷批次", c: s.issue_batches ? "#DC3B2E" : "#0E8A5F",
      s: s.issue_batches ? "#FDECEA" : "#E7F7EF", ic: KIC.chk,
      val: kpiVal(s.issue_batches, has),
      vc: s.issue_batches ? "var(--red)" : "var(--green-ink)",
      pc: s.issue_batches ? "r" : "g",
      pill: s.issue_batches ? "需檢視處理" : "目前無異常",
      side: "任一失敗或未完成絕不誤報成功",
    }),
    kpiCard({
      ttl: "待重試檔案數", c: s.retryable_files ? "#F79009" : "#0E8A5F",
      s: s.retryable_files ? "#FFF6E5" : "#E7F7EF", ic: KIC.rem,
      val: kpiVal(s.retryable_files, has),
      vc: s.retryable_files ? "var(--orange-ink)" : "var(--green-ink)",
      pc: s.retryable_files ? "w" : "g",
      pill: s.retryable_files ? "可一鍵僅重試失敗" : "無待補項目",
      side: "支援來源失效重新選取核對與防重帳",
    }),
  ].join("");
}

async function loadUploadHistory(resetPage = false, refreshDetail = true) {
  clearTimeout(uhListTimer);
  const detailSeq = UH_DETAIL_SEQ;
  if (resetPage) UH_STATE.listPage = 0;
  const seq = ++UH_LIST_SEQ;
  const q = (_uhEl("uhListQ")?.value || "").trim();
  const status = _uhEl("uhListStatus")?.value || "";
  const pageAtReq = UH_STATE.listPage;
  const offset = pageAtReq * UH_STATE.listSize;
  const qs = new URLSearchParams({
    limit: String(UH_STATE.listSize),
    offset: String(offset),
    status,
    q,
  });
  try {
    const res = await api("/api/upload-batches?" + qs.toString(), "GET");
    if (seq !== UH_LIST_SEQ) return; // 過期回應（快速翻頁／改條件）直接丟棄，不覆寫畫面
    if (!res.ok) throw new Error(res.error || "讀取上傳歷史失敗");
    UH_STATE.listItems = res.items || [];
    UH_STATE.listTotal = Number(res.total || 0);
    UH_STATE.summary = res.summary || null;
    renderUploadHistoryKpis(UH_STATE.summary);
    renderUploadHistoryList();
    if (refreshDetail && detailSeq === UH_DETAIL_SEQ && UH_STATE.activeBatchId && _uhEl("uhDetailCard")?.style.display !== "none") {
      await loadUploadBatchDetail(false);
    }
  } catch (e) {
    if (seq !== UH_LIST_SEQ) return;
    toast("讀取上傳歷史失敗：" + (e.message || "未知錯誤"), true);
  }
}

function renderUploadHistoryList() {
  const tb = _uhEl("tbUhList");
  const em = _uhEl("emUhList");
  if (!tb) return;
  const rows = UH_STATE.listItems;
  if (em) em.style.display = rows.length ? "none" : "block";
  if (_uhEl("uhListSub")) _uhEl("uhListSub").textContent = `共 ${upNum(UH_STATE.listTotal)} 批紀錄`;
  if (_uhEl("uhListFound")) _uhEl("uhListFound").textContent = `符合 ${upNum(UH_STATE.listTotal)} 批`;

  tb.innerHTML = rows.map(b => {
    const st = formatUploadBatchStatus(b);
    const unfinished = Number(b.interrupted_count || 0) + Number(b.pending_count || 0);
    const expected = Number(b.expected_total || 0);
    const total = Number(b.total_files || 0);
    const unregistered = Number(b.unregistered_count != null ? b.unregistered_count : (expected > 0 ? Math.max(0, expected - total) : 0));
    const srcMode = UH_SOURCE_ZH[b.source_mode] || b.source_mode || "";
    const canExport = Number(b.failed_count || 0) + unfinished > 0;
    const canRetry = uhIsRetryableBatch(b);
    const isSel = b.batch_id === UH_STATE.activeBatchId;
    const totalLabel = expected && expected !== total ? `${upNum(total)}／預期 ${upNum(expected)}` : upNum(total);
    return `<tr class="${isSel ? "on" : ""}" data-uh-bid="${esc(b.batch_id)}">` +
      `<td class="mono">${esc(b.batch_id)}</td>` +
      `<td><span class="tag n">${esc(srcMode)}</span> ${esc(b.source_label || "未命名來源")}</td>` +
      `<td><span class="tag ${st.tag}">${esc(st.label)}</span></td>` +
      `<td class="num">${esc(totalLabel)}${unregistered ? `<div class="uh-rel" style="color:var(--orange-ink)">缺漏 ${upNum(unregistered)}</div>` : ""}</td>` +
      `<td class="num" style="color:var(--green-ink)">${upNum(b.success_count)}</td>` +
      `<td class="num">${upNum(b.duplicate_count)}</td>` +
      `<td class="num" style="color:var(--red)">${upNum(b.failed_count)}</td>` +
      `<td class="num" style="color:${unfinished ? "var(--orange-ink)" : "var(--ink3)"}">${upNum(unfinished)}</td>` +
      `<td class="mono">${esc(uhFmtTs(b.created_at))}</td>` +
      `<td style="white-space:nowrap">` +
      `<button type="button" class="btn sm" data-uh-open="${esc(b.batch_id)}">詳情</button> ` +
      (canExport ? `<button type="button" class="btn sm" data-uh-exp="${esc(b.batch_id)}">匯出失敗</button> ` : "") +
      (canRetry ? `<button type="button" class="btn pri sm" data-uh-retry="${esc(b.batch_id)}">重試／續傳</button>` : "") +
      `</td></tr>`;
  }).join("");

  const pages = Math.max(1, Math.ceil(UH_STATE.listTotal / UH_STATE.listSize));
  pgRender("uhList", {
    start: UH_STATE.listPage * UH_STATE.listSize,
    shown: rows.length,
    total: UH_STATE.listTotal,
    page: UH_STATE.listPage,
    pages,
    unit: "批",
  });
}

async function openUploadBatchDetail(batchId, openRetryPanel = false) {
  UH_STATE.activeBatchId = String(batchId || "").trim();
  UH_STATE.itemPage = 0;
  if (_uhEl("uhItemQ")) _uhEl("uhItemQ").value = "";
  if (_uhEl("uhItemStatus")) _uhEl("uhItemStatus").value = openRetryPanel ? "retryable" : "";
  if (_uhEl("uhDetailCard")) _uhEl("uhDetailCard").style.display = "block";
  clearRebindState();
  await loadUploadBatchDetail(true);
  if (openRetryPanel && UH_STATE.activeBatch && uhIsRetryableBatch(UH_STATE.activeBatch)) {
    if (_uhEl("uhRebindBox")) _uhEl("uhRebindBox").style.display = "block";
  }
  _uhEl("uhDetailCard")?.scrollIntoView?.({ block: "nearest" });
}

async function loadUploadBatchDetail(resetPage = false) {
  clearTimeout(uhItemTimer);
  if (!UH_STATE.activeBatchId) return;
  if (resetPage) UH_STATE.itemPage = 0;
  const seq = ++UH_DETAIL_SEQ;
  const bidAtReq = UH_STATE.activeBatchId;
  const pageAtReq = UH_STATE.itemPage;
  const q = (_uhEl("uhItemQ")?.value || "").trim();
  const status = _uhEl("uhItemStatus")?.value || "";
  const offset = pageAtReq * UH_STATE.itemSize;
  const qs = new URLSearchParams({
    batch_id: bidAtReq,
    limit: String(UH_STATE.itemSize),
    offset: String(offset),
    status,
    q,
  });
  try {
    const res = await api("/api/upload-batches/detail?" + qs.toString(), "GET");
    if (seq !== UH_DETAIL_SEQ || bidAtReq !== UH_STATE.activeBatchId) return; // 批次或分頁已切換，丟棄過期回應
    if (!res.ok) throw new Error(res.error || "讀取批次詳情失敗");
    UH_STATE.activeBatch = res.batch;
    UH_STATE.items = res.items || [];
    UH_STATE.itemTotal = Number(res.total || 0);
    renderUploadBatchDetail();
  } catch (e) {
    if (seq !== UH_DETAIL_SEQ) return;
    toast("讀取批次詳情失敗：" + (e.message || "未知錯誤"), true);
  }
}

function uploadAttemptDetails(it) {
  const history = Array.isArray(it.attempt_history) ? it.attempt_history : [];
  if (history.length < 2) return "";
  const rows = history.slice(-20).reverse().map(h => {
    const status = UH_ITEM_STATUS_ZH[h.status]?.label || h.status || "—";
    const stage = UH_STAGE_ZH[h.stage] || h.stage || "—";
    const label = h.attempt === 0 ? "掃描" : "第 " + h.attempt + " 次";
    return `<li>${esc(uhFmtTs(h.at))} · ${esc(label)} · ${esc(stage)} · ${esc(status)}` +
      (h.error ? `<div>${esc(h.error)}</div>` : "") + "</li>";
  }).join("");
  return `<details class="uh-rel"><summary>查看最近 ${Math.min(20, history.length)} 筆處理紀錄</summary><ul>${rows}</ul></details>`;
}

function renderUploadBatchDetail() {
  const b = UH_STATE.activeBatch;
  if (!b) return;
  const st = formatUploadBatchStatus(b);
  const unfinished = Number(b.interrupted_count || 0) + Number(b.pending_count || 0);
  const retryable = Number(b.failed_count || 0) + unfinished;
  const expected = Number(b.expected_total || 0);
  const total = Number(b.total_files || 0);
  const unregistered = Number(b.unregistered_count != null ? b.unregistered_count : (expected > 0 ? Math.max(0, expected - total) : 0));
  const canRetry = uhIsRetryableBatch(b);

  if (_uhEl("uhDetailTitle")) _uhEl("uhDetailTitle").textContent = `批次詳情 · ${b.batch_id}`;
  if (_uhEl("uhDetailSub")) {
    _uhEl("uhDetailSub").textContent =
      `${UH_SOURCE_ZH[b.source_mode] || b.source_mode}｜${b.source_label || "未命名來源"}｜建立於 ${uhFmtTs(b.created_at)}`;
  }
  if (_uhEl("uhExportFailedBtn")) _uhEl("uhExportFailedBtn").hidden = retryable <= 0;
  if (_uhEl("uhRetryOpenBtn")) _uhEl("uhRetryOpenBtn").hidden = !canRetry;
  const canResettle = Boolean(
    b.pending_verification ||
    (b.status === "running" && b.manifest_sealed !== false &&
      Number(b.pending_count || 0) === 0 && Number(b.running_count || 0) === 0)
  );
  if (_uhEl("uhResettleBtn")) _uhEl("uhResettleBtn").hidden = !canResettle;

  const banner = _uhEl("uhDetailBanner");
  if (banner) {
    banner.className = "uh-banner " + (st.bannerCls || "");
    banner.innerHTML =
      `<span class="tag ${st.tag}">${esc(st.label)}</span>` +
      `<span>預期 <b>${upNum(expected || total)}</b> 份｜已註冊 <b>${upNum(total)}</b> 份` +
      (unregistered ? `｜<b style="color:var(--orange-ink)">未註冊缺漏 ${upNum(unregistered)}</b>` : "") +
      `｜成功 <b>${upNum(b.success_count)}</b>｜重複 <b>${upNum(b.duplicate_count)}</b>｜` +
      `待核對 <b style="color:${b.review_count ? "var(--orange-ink)" : "inherit"}">${upNum(b.review_count || 0)}</b>｜` +
      `失敗 <b style="color:${b.failed_count ? "var(--red)" : "inherit"}">${upNum(b.failed_count)}</b>｜` +
      `未完成／中斷 <b style="color:${unfinished ? "var(--orange-ink)" : "inherit"}">${upNum(unfinished)}</b></span>` +
      (b.manifest_sealed === false ? `<span class="sub" style="color:var(--orange-ink)">清單未封存</span>` : "") +
      (b.finished_at ? `<span class="sub" style="margin-left:auto">結束時間：${esc(uhFmtTs(b.finished_at))}</span>` : "");
  }

  const tb = _uhEl("tbUhItems");
  const em = _uhEl("emUhItems");
  if (!tb) return;
  if (em) em.style.display = UH_STATE.items.length ? "none" : "block";
  if (_uhEl("uhItemFound")) _uhEl("uhItemFound").textContent = `符合 ${upNum(UH_STATE.itemTotal)} 檔`;

  tb.innerHTML = UH_STATE.items.map(it => {
    const info = UH_ITEM_STATUS_ZH[it.status] || { label: it.status, tag: "n" };
    const stageLbl = UH_STAGE_ZH[it.stage] || it.stage || "—";
    const kindLbl = KIND_LABEL[it.report_kind] || it.report_kind || "未辨識";
    const keysTxt = (it.business_keys || []).slice(0, 3).join("、");
    const ridsTxt = (it.target_record_ids || []).slice(0, 2).join("、");
    const linkCell = it.target_table
      ? `<div><b>${esc(it.target_table)}</b></div><div class="mono">${esc(keysTxt || ridsTxt || "—")}</div>`
      : '<span class="na-s">—</span>';
    const rev = it.review_data || null;
    let revHtml = "";
    if (rev && rev.reason) {
      if (Array.isArray(rev.differences) && rev.differences.length) {
        const items = rev.differences.map(x =>
          `<li>${esc(x.field)}：「${esc(x.old || "空")}」→「${esc(x.new || "空")}」` +
          (x.master_suggested ? `（主檔建議：${esc(x.master_suggested)}）` : "") + `</li>`
        ).join("");
        revHtml += `<details><summary class="uh-rel">查看全部 ${rev.differences.length} 項差異</summary><ul style="margin:4px 0 0 18px">${items}</ul></details>`;
      } else if (rev.reason === "mix_conflict") {
        revHtml += '<div class="uh-rel">整月與分批報表混用，金額可能重複</div>';
      } else if (rev.reason === "check_pending") {
        revHtml += '<div class="uh-rel">檢核待確認：' + esc(rev.check_summary || (rev.failed_checks || []).join("、") || rev.check_result || "FAIL") + '</div>';
      } else if (rev.reason === "attachment_missing") {
        revHtml += '<div class="uh-rel">原件缺失且補件失敗</div>';
      } else if (rev.reason === "multiple_hits") {
        revHtml += '<div class="uh-rel">資料庫存在多筆重複紀錄</div>';
      } else if (rev.reason === "commit_outcome_unknown") {
        revHtml += '<div class="uh-rel">提交結果不明，待核對</div>';
      } else if (rev.reason === "cross_parent_order_conflict") {
        revHtml += '<div class="uh-rel">跨賣場／跨表頭共用訂單，待核對</div>';
      }
    }
    const lastErrHtml = (it.last_error && it.last_error !== it.error_message)
      ? `<div class="uh-rel" title="${esc(uhFmtTs(it.last_error_at))}">上次錯誤：${esc(it.last_error)}</div>` : "";
    const histN = Array.isArray(it.attempt_history) ? it.attempt_history.length : 0;
    const histTip = histN ? `歷程 ${histN} 筆；最近：${uhFmtTs((it.attempt_history[histN - 1] || {}).at)}` : "尚無歷程";
    return `<tr>` +
      `<td title="${esc(it.relative_path)}"><span class="uh-path">${esc(it.file_name)}</span><span class="uh-rel">${esc(it.relative_path)}</span></td>` +
      `<td>${esc(kindLbl)}</td>` +
      `<td>${esc(stageLbl)}</td>` +
      `<td><span class="tag ${info.tag}">${esc(info.label)}</span></td>` +
      `<td class="uh-link">${linkCell}</td>` +
      `<td class="uh-err">${it.error_message ? esc(it.error_message) : '<span class="na-s">—</span>'}${revHtml}${lastErrHtml}${uploadAttemptDetails(it)}</td>` +
      `<td class="num" title="${esc(histTip)}">${upNum(it.retry_count || 0)}</td>` +
      `<td class="mono">${esc(uhFmtTs(it.finished_at || it.started_at))}</td>` +
      `</tr>`;
  }).join("");

  const pages = Math.max(1, Math.ceil(UH_STATE.itemTotal / UH_STATE.itemSize));
  pgRender("uhItem", {
    start: UH_STATE.itemPage * UH_STATE.itemSize,
    shown: UH_STATE.items.length,
    total: UH_STATE.itemTotal,
    page: UH_STATE.itemPage,
    pages,
    unit: "檔",
  });
}

function exportUploadBatchFailed(batchId) {
  const bid = String(batchId || UH_STATE.activeBatchId || "").trim();
  if (!bid) return;
  const url = API_BASE + "/api/upload-batches/export-failed?batch_id=" + encodeURIComponent(bid);
  const a = document.createElement("a");
  a.href = url;
  a.download = `upload_failed_${bid}.xlsx`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast("已開始匯出失敗清單 Excel（.xlsx）");
}

/* ---------- 來源失效重新選取核對與僅重試失敗 ---------- */
function _uhSetRebindControlsDisabled(disabled) {
  const flag = Boolean(disabled);
  for (const id of ["uhRebindPickLocal", "uhRebindPickFiles", "uhRebindFileInput", "uhRebindFolderInput"]) {
    const el = _uhEl(id);
    if (el) el.disabled = flag;
  }
  const drop = _uhEl("uhRebindDrop");
  if (drop && drop.setAttribute) {
    drop.setAttribute("aria-disabled", flag ? "true" : "false");
    if (drop.style) drop.style.opacity = flag ? "0.55" : "";
  }
  // 操作鎖涵蓋核對結果內的候選與差異確認勾選；解鎖時保留原本不可選（缺摘要／掃描不可用）項目
  const box = _uhEl("uhRebindResult");
  if (box && typeof box.querySelectorAll === "function") {
    let inputs = [];
    try { inputs = Array.from(box.querySelectorAll("input[type='checkbox']") || []); } catch (_) { inputs = []; }
    for (const el of inputs) {
      if (!el) continue;
      const keepDisabled = Boolean(el.getAttribute && el.getAttribute("data-uh-keep-disabled") === "1");
      el.disabled = flag || keepDisabled;
    }
  }
}

function clearRebindState() {
  UH_STATE.rebindOpSeq = Number(UH_STATE.rebindOpSeq || 0) + 1;
  const oldSid = UH_STATE.rebindSessionId;
  const oldRid = UH_STATE.rebindId;
  if (oldSid) {
    api("/api/upload-folder/close", "POST", { session_id: oldSid }).catch(() => {});
  }
  if (oldRid) {
    api("/api/upload-batches/rebind-close", "POST", { rebind_id: oldRid }).catch(() => {});
  }
  // 主動釋放所有保留的 File 參照與 DOM，避免隱藏列與檔案物件長期佔用記憶體
  for (const slot of (UH_STATE.rebindFiles || [])) {
    if (slot) slot.file = null;
  }
  if (UH_STATE.rebindConfirmedNew && typeof UH_STATE.rebindConfirmedNew.values === "function") {
    for (const slot of UH_STATE.rebindConfirmedNew.values()) {
      if (slot) slot.file = null;
    }
    UH_STATE.rebindConfirmedNew = new Map();
  }
  if (UH_STATE.rebindCandidateFiles && typeof UH_STATE.rebindCandidateFiles.clear === "function") {
    UH_STATE.rebindCandidateFiles.clear();
  }
  for (const k of Object.keys(UH_STATE.rebindNewFiles || {})) {
    UH_STATE.rebindNewFiles[k] = null;
  }
  UH_STATE.rebindMode = "";
  UH_STATE.rebindSessionId = "";
  UH_STATE.rebindId = "";
  UH_STATE.rebindConfirmChanged = false;
  UH_STATE.rebindConfirmTokens = {};
  UH_STATE.rebindNewCandidates = [];
  UH_STATE.rebindNewFiles = {};
  UH_STATE.rebindNewMetaByPath = {};
  UH_STATE.rebindNewTotal = 0;
  UH_STATE.rebindNewOffset = 0;
  UH_STATE.rebindNewNextOffset = null;
  UH_STATE.rebindChangedItems = [];
  UH_STATE.rebindChangedTotal = 0;
  UH_STATE.rebindChangedOffset = 0;
  UH_STATE.rebindChangedNextOffset = null;
  UH_STATE.rebindCandidateFiles = new Map();
  UH_STATE.rebindSelectedNew = new Set();
  UH_STATE.rebindSelectedSnapshots = {};
  UH_STATE.rebindSnapshotDiffs = [];
  UH_STATE.rebindSessionReleased = false;
  UH_STATE.rebindFiles = [];
  UH_STATE.rebindMatch = null;
  UH_STATE.rebindCancel = false;
  UH_STATE.rebindBusy = false;
  if (!UH_STATE.rebindProcessing) _uhSetRebindControlsDisabled(false);
  const box = _uhEl("uhRebindResult");
  if (box) {
    box.innerHTML = "";
    box.style.display = "none";
  }
  const startBtn = _uhEl("uhRebindStartBtn");
  if (startBtn) startBtn.disabled = true;
  if (_uhEl("uhRebindActs")) _uhEl("uhRebindActs").style.display = "none";
  if (_uhEl("uhRebindProgTxt")) _uhEl("uhRebindProgTxt").textContent = "";
}

function _uhRebindNeedsSealing(match) {
  if (!match) return false;
  if (match.needs_sealing) return true;
  const bs = match.batch_state || {};
  const expected = Number(bs.expected_total || 0);
  const total = Number(bs.total_files || 0);
  return bs.manifest_sealed === false && expected > 0 && total >= expected;
}

function updateRebindStartBtn() {
  const btn = _uhEl("uhRebindStartBtn");
  const match = UH_STATE.rebindMatch;
  if (!btn) return;
  if (!match) {
    btn.disabled = true;
    return;
  }
  const changedTotal = Number(UH_STATE.rebindChangedTotal || match.changed_fingerprint_count || 0);
  const changedUsable = _uhRebindChangedPageUsable();
  const changedNeed = changedTotal > 0 && (!UH_STATE.rebindConfirmChanged || !changedUsable);
  const selectedNewCount = UH_STATE.rebindSelectedNew ? UH_STATE.rebindSelectedNew.size : 0;
  const confirmedCount = UH_STATE.rebindConfirmedNew ? UH_STATE.rebindConfirmedNew.size : 0;
  const hasNew = selectedNewCount > 0 || confirmedCount > 0;
  const matchedTotal = Number(match.matched_total != null ? match.matched_total : (match.matched_count || 0));
  const needsSeal = _uhRebindNeedsSealing(match);
  const canRun = (matchedTotal > 0 || hasNew || needsSeal) && !changedNeed;
  btn.disabled = !canRun || UH_STATE.rebindBusy || UH_STATE.rebindProcessing;
  if (!canRun) {
    btn.textContent = changedNeed
      ? (changedTotal > 0 && !changedUsable ? "差異清單不完整，請重新核對來源" : "請先勾選確認檔案差異")
      : "請確認要補列的新路徑或先核對";
  } else if (selectedNewCount > 0) {
    btn.textContent = `確認補列 ${upNum(selectedNewCount)} 檔並重試`;
  } else if (confirmedCount > 0) {
    btn.textContent = `續傳已確認 ${upNum(confirmedCount)} 檔並重試`;
  } else if (matchedTotal > 0) {
    btn.textContent = `開始僅重試已匹配的 ${upNum(matchedTotal)} 檔`;
  } else {
    btn.textContent = "清單已齊，補封存清單";
  }
}

function _uhRememberNewFile(c) {
  if (!c) return null;
  const idx = Number(c.candidate_index);
  let file = null;
  if (UH_STATE.rebindCandidateFiles && typeof UH_STATE.rebindCandidateFiles.get === "function") {
    file = UH_STATE.rebindCandidateFiles.get(idx) || null;
  }
  if (file) UH_STATE.rebindNewFiles[c.relative_path] = file;
  return file;
}

function _uhSnapshotFromMeta(meta, rel) {
  const m = meta || {};
  return {
    relative_path: String(m.relative_path || rel || ""),
    file_sha256: String(m.file_sha256 || "").toLowerCase(),
    file_size: Number(m.file_size || 0),
    file_mtime_ms: Number(m.file_mtime_ms || 0),
    file_fingerprint: String(m.file_fingerprint || ""),
    scan_failed: Boolean(m.scan_failed),
    reason: String(m.reason || m.scan_reason || ""),
    source_sha_error: Boolean(m.source_sha_error),
  };
}

function _uhSelectionSnapshot(rel, meta) {
  const snaps = UH_STATE.rebindSelectedSnapshots || {};
  const s = snaps[rel];
  if (s) return Object.assign({}, s);
  return _uhSnapshotFromMeta(meta, rel);
}

function _uhSnapshotsConsistent(oldSnap, newMeta) {
  const a = oldSnap || {};
  const n = _uhSnapshotFromMeta(newMeta, a.relative_path);
  if (a.scan_failed || n.scan_failed) {
    return Boolean(a.scan_failed && n.scan_failed) &&
      Number(a.file_size || 0) === Number(n.file_size || 0) &&
      String(a.file_fingerprint || "") === String(n.file_fingerprint || "");
  }
  const re = /^[0-9a-f]{64}$/;
  const as = String(a.file_sha256 || "").toLowerCase();
  const bs = String(n.file_sha256 || "").toLowerCase();
  if (!re.test(as) || !re.test(bs) || as !== bs) return false;
  if (Number(a.file_size || 0) !== Number(n.file_size || 0)) return false;
  if (a.file_fingerprint && n.file_fingerprint && a.file_fingerprint !== n.file_fingerprint) return false;
  if (!(a.file_fingerprint && n.file_fingerprint) &&
      a.file_mtime_ms && n.file_mtime_ms &&
      Number(a.file_mtime_ms) !== Number(n.file_mtime_ms)) return false;
  return true;
}

function _uhSnapshotDiffEntry(rel, oldSnap, newMeta) {
  const o = oldSnap || {};
  const n = _uhSnapshotFromMeta(newMeta, rel);
  let reason = "changed";
  if (n.scan_failed || n.source_sha_error || !n.file_sha256) reason = "unreadable";
  else if (Number(o.file_size || 0) !== Number(n.file_size || 0)) reason = "size";
  else if (o.file_fingerprint && n.file_fingerprint && o.file_fingerprint !== n.file_fingerprint) reason = "fingerprint";
  return { relative_path: rel, reason, old: o, new: n };
}

function _uhApplyChangedPage(res) {
  const items = Array.isArray(res.changed_items) ? res.changed_items : [];
  UH_STATE.rebindChangedItems = items;
  UH_STATE.rebindChangedTotal = Number(res.changed_total != null ? res.changed_total : (res.changed_fingerprint_count != null ? res.changed_fingerprint_count : items.length));
  UH_STATE.rebindChangedOffset = Number(res.changed_offset || 0);
  UH_STATE.rebindChangedLimit = Number(res.changed_limit || UH_STATE.rebindChangedLimit || 100);
  UH_STATE.rebindChangedNextOffset = res.changed_next_offset != null ? res.changed_next_offset : null;
}

function _uhApplyNewPage(res) {
  const items = Array.isArray(res.unregistered_candidates) ? res.unregistered_candidates : [];
  UH_STATE.rebindNewCandidates = items;
  UH_STATE.rebindNewTotal = Number(res.unregistered_total != null ? res.unregistered_total : (res.unregistered_count != null ? res.unregistered_count : items.length));
  UH_STATE.rebindNewOffset = Number(res.unregistered_offset || 0);
  UH_STATE.rebindNewLimit = Number(res.unregistered_limit || UH_STATE.rebindNewLimit || 100);
  UH_STATE.rebindNewNextOffset = res.unregistered_next_offset != null ? res.unregistered_next_offset : null;
  for (const c of items) {
    if (!c || !c.relative_path) continue;
    UH_STATE.rebindNewMetaByPath[c.relative_path] = c;
  }
}

function _uhRebindChangedPageUsable() {
  const total = Number(UH_STATE.rebindChangedTotal || 0);
  if (!(total > 0)) return true;
  const items = Array.isArray(UH_STATE.rebindChangedItems) ? UH_STATE.rebindChangedItems : [];
  if (!items.length) return false;
  const off = Math.max(0, Number(UH_STATE.rebindChangedOffset || 0));
  if (off + items.length >= total) return true;
  if (UH_STATE.rebindChangedNextOffset == null) return false;
  const n = Number(UH_STATE.rebindChangedNextOffset);
  return Number.isFinite(n) && n > off;
}

function _uhValidateChangedFirstPage(res) {
  const r = res || {};
  const total = Number(r.changed_total != null ? r.changed_total : (r.changed_fingerprint_count != null ? r.changed_fingerprint_count : 0));
  if (!(total > 0)) return;
  const items = Array.isArray(r.changed_items) ? r.changed_items : [];
  const off = Math.max(0, Number(r.changed_offset || 0));
  if (!items.length) {
    throw new Error(`自動重核回報 ${total} 個差異但首頁未列出任何差異，已保留原勾選並禁止確認；請再按一次重試`);
  }
  if (off + items.length < total) {
    const n = r.changed_next_offset == null ? NaN : Number(r.changed_next_offset);
    if (!Number.isFinite(n) || n <= off) {
      throw new Error(`自動重核差異共 ${total} 筆但無法翻頁取得完整差異（本頁 ${items.length} 筆），已保留原勾選並禁止確認；請再按一次重試`);
    }
  }
}

async function fetchRebindMatchPage(extra = {}) {
  const bid = UH_STATE.activeBatchId;
  if (!bid) return null;
  if (UH_STATE.rebindSessionReleased) {
    throw new Error("核對會話已終止，已停用遠端翻頁；請按「重試」重新核對來源");
  }
  const body = Object.assign({ batch_id: bid, offset: 0, limit: 0 }, extra);
  if (UH_STATE.rebindMode === "local_session" && UH_STATE.rebindSessionId) body.session_id = UH_STATE.rebindSessionId;
  if (UH_STATE.rebindId) body.rebind_id = UH_STATE.rebindId;
  const res = await api("/api/upload-batches/rebind-match", "POST", body);
  if (!res || !res.ok) throw new Error((res && res.error) || "核對來源檔案失敗");
  return res;
}

function _uhRebindPagingReleased() {
  if (!UH_STATE.rebindSessionReleased) return false;
  toast("核對會話已終止，已停用遠端翻頁；目前選擇已保留，請按「重試」重新核對來源", true);
  return true;
}

async function changeRebindChangedPage(delta) {
  if (UH_STATE.rebindBusy) return;
  if (_uhRebindPagingReleased()) return;
  const step = Number(UH_STATE.rebindChangedLimit || 100);
  const next = Number(UH_STATE.rebindChangedOffset || 0) + delta * step;
  if (next < 0) return;
  if (delta > 0 && UH_STATE.rebindChangedNextOffset == null) return;
  const opSeq = UH_STATE.rebindOpSeq;
  const bidAt = UH_STATE.activeBatchId;
  UH_STATE.rebindBusy = true;
  updateRebindStartBtn();
  try {
    const res = await fetchRebindMatchPage({ changed_offset: next, changed_limit: step, unregistered_limit: 0 });
    if (opSeq !== UH_STATE.rebindOpSeq || bidAt !== UH_STATE.activeBatchId || !UH_STATE.rebindMatch) return;
    if (res) {
      _uhApplyChangedPage(res);
      if (res.batch_state) UH_STATE.rebindMatch.batch_state = res.batch_state;
      if (res.needs_sealing != null) UH_STATE.rebindMatch.needs_sealing = Boolean(res.needs_sealing);
      renderRebindMatchSummary(UH_STATE.rebindMatch);
    }
  } catch (e) {
    if (opSeq === UH_STATE.rebindOpSeq && bidAt === UH_STATE.activeBatchId) {
      toast("載入差異分頁失敗：" + (e.message || "未知錯誤"), true);
    }
  } finally {
    if (opSeq === UH_STATE.rebindOpSeq && bidAt === UH_STATE.activeBatchId) {
      UH_STATE.rebindBusy = false;
      updateRebindStartBtn();
    }
  }
}

async function changeRebindNewPage(delta) {
  if (UH_STATE.rebindBusy) return;
  if (_uhRebindPagingReleased()) return;
  const step = Number(UH_STATE.rebindNewLimit || 100);
  const next = Number(UH_STATE.rebindNewOffset || 0) + delta * step;
  if (next < 0) return;
  if (delta > 0 && UH_STATE.rebindNewNextOffset == null) return;
  const opSeq = UH_STATE.rebindOpSeq;
  const bidAt = UH_STATE.activeBatchId;
  UH_STATE.rebindBusy = true;
  updateRebindStartBtn();
  try {
    const res = await fetchRebindMatchPage({ unregistered_offset: next, unregistered_limit: step, changed_limit: 0 });
    if (opSeq !== UH_STATE.rebindOpSeq || bidAt !== UH_STATE.activeBatchId || !UH_STATE.rebindMatch) return;
    if (res) {
      _uhApplyNewPage(res);
      if (res.batch_state) UH_STATE.rebindMatch.batch_state = res.batch_state;
      renderRebindMatchSummary(UH_STATE.rebindMatch);
    }
  } catch (e) {
    if (opSeq === UH_STATE.rebindOpSeq && bidAt === UH_STATE.activeBatchId) {
      toast("載入新候選分頁失敗：" + (e.message || "未知錯誤"), true);
    }
  } finally {
    if (opSeq === UH_STATE.rebindOpSeq && bidAt === UH_STATE.activeBatchId) {
      UH_STATE.rebindBusy = false;
      updateRebindStartBtn();
    }
  }
}

function _uhAttachRebindEvents() {
  const box = _uhEl("uhRebindResult");
  if (!box) return;
  box.onchange = e => {
    const t = (e && e.target) || {};
    if (UH_STATE.rebindProcessing) {
      // 自動重核／處理中拒絕勾選變更並還原畫面，避免舊回覆用先前擷取的選擇覆蓋新狀態後仍送出已取消項目
      if (t.id === "uhRebindConfirmChanged") {
        if (typeof t.checked === "boolean") t.checked = Boolean(UH_STATE.rebindConfirmChanged);
      } else {
        const pLocked = t.getAttribute ? t.getAttribute("data-uh-newpath") : (t.dataset ? t.dataset.uhNewpath : "");
        if (pLocked && typeof t.checked === "boolean") {
          t.checked = Boolean(UH_STATE.rebindSelectedNew && UH_STATE.rebindSelectedNew.has(pLocked));
        }
      }
      toast("正在自動重新核對／處理中，已拒絕變更勾選並還原；請等待完成後再操作", true);
      return;
    }
    if (t.id === "uhRebindConfirmChanged") {
      UH_STATE.rebindConfirmChanged = Boolean(t.checked);
    }
    const p = t.getAttribute ? t.getAttribute("data-uh-newpath") : (t.dataset ? t.dataset.uhNewpath : "");
    if (p) {
      if (!UH_STATE.rebindSelectedSnapshots || typeof UH_STATE.rebindSelectedSnapshots !== "object") {
        UH_STATE.rebindSelectedSnapshots = {};
      }
      if (t.checked) {
        UH_STATE.rebindSelectedNew.add(p);
        const meta = (UH_STATE.rebindNewMetaByPath || {})[p] ||
          (UH_STATE.rebindNewCandidates || []).find(c => c.relative_path === p) || null;
        if (meta) _uhRememberNewFile(meta);
        // 勾選當刻按路徑獨立保存原確認摘要；後續頁面更新或重核不得覆寫此快照
        UH_STATE.rebindSelectedSnapshots[p] = _uhSnapshotFromMeta(meta || {}, p);
        if ((UH_STATE.rebindSnapshotDiffs || []).some(d => d.relative_path === p)) {
          UH_STATE.rebindSnapshotDiffs = (UH_STATE.rebindSnapshotDiffs || []).filter(d => d.relative_path !== p);
          renderRebindMatchSummary(UH_STATE.rebindMatch);
        }
      } else {
        UH_STATE.rebindSelectedNew.delete(p);
        delete UH_STATE.rebindNewFiles[p];
        delete UH_STATE.rebindSelectedSnapshots[p];
      }
    }
    updateRebindStartBtn();
  };
  box.onclick = async e => {
    const t = (e && e.target) || {};
    const id = t.id || "";
    if (id === "uhChangedPrev") return changeRebindChangedPage(-1);
    if (id === "uhChangedNext") return changeRebindChangedPage(1);
    if (id === "uhNewPrev") return changeRebindNewPage(-1);
    if (id === "uhNewNext") return changeRebindNewPage(1);
  };
}

function _uhPagerHtml(prefix, pageLen, total, offset, hasNext, disabled = false) {
  if (!total || total <= pageLen && !offset) return "";
  const from = total ? offset + 1 : 0;
  const to = Math.min(total, offset + pageLen);
  const off = Boolean(disabled);
  return `<div class="uh-rel" style="display:flex;gap:6px;align-items:center;margin-top:4px">` +
    `第 ${upNum(from)}–${upNum(to)} / 共 ${upNum(total)} 筆 ` +
    `<button class="btn sm" id="${prefix}Prev" type="button"${(offset <= 0 || off) ? " disabled" : ""}>上一頁</button>` +
    `<button class="btn sm" id="${prefix}Next" type="button"${(!hasNext || off) ? " disabled" : ""}>下一頁</button></div>`;
}

function renderRebindMatchSummary(match) {
  const box = _uhEl("uhRebindResult");
  const acts = _uhEl("uhRebindActs");
  if (!box || !match) return;
  box.style.display = "block";
  if (acts) acts.style.display = "flex";
  const lockedNow = Boolean(UH_STATE.rebindProcessing);
  const releasedNow = Boolean(UH_STATE.rebindSessionReleased);
  const changedCount = Number(UH_STATE.rebindChangedTotal || match.changed_fingerprint_count || 0);
  const changedPage = UH_STATE.rebindChangedItems || match.changed_items || [];
  let changedHtml = "";
  if (changedCount > 0) {
    const changedUsable = _uhRebindChangedPageUsable();
    const items = changedPage.map(c => {
      const e = c.expected || {}, a = c.actual || {};
      const shaTxt = a.file_sha256 ? `（新內容 SHA ${esc(String(a.file_sha256).slice(0, 16))}…）` : "（尚未取得新內容 SHA，不可確認）";
      return `<li><code>${esc(c.relative_path)}</code>：原 ${upNum(e.file_size)} B／${esc(e.file_fingerprint || "—")} → 新 ${upNum(a.file_size)} B／${esc(a.file_fingerprint || "—")}` +
        `${shaTxt}</li>`;
    }).join("");
    const unusableHtml = changedUsable ? "" :
      `<div style="color:var(--red);margin-top:6px"><b>差異清單未完整列出（本頁 ${upNum(changedPage.length)} 筆／共 ${upNum(changedCount)} 筆或無法翻頁），已禁止確認與送出；請重新核對來源。</b></div>`;
    const confirmDisabled = lockedNow || !changedUsable;
    changedHtml =
      `<div style="color:var(--orange-ink);margin-top:6px">提醒：其中 ${upNum(changedCount)} 檔的檔案大小、時間或內容雜湊與原紀錄不同（系統不會以大小相同就直接視為相同）：` +
      `<details open><summary>查看差異（本頁 ${upNum(changedPage.length)} 檔）</summary><ul style="margin:4px 0 0 18px">${items}</ul>` +
      `${_uhPagerHtml("uhChanged", changedPage.length, changedCount, Number(UH_STATE.rebindChangedOffset || 0), UH_STATE.rebindChangedNextOffset != null, releasedNow)}</details>` +
      `</div>${unusableHtml}<label style="display:flex;gap:6px;align-items:center;margin-top:6px;color:var(--orange-ink)">` +
      `<input type="checkbox" id="uhRebindConfirmChanged"${(UH_STATE.rebindConfirmChanged && changedUsable) ? " checked" : ""}${!changedUsable ? ' data-uh-keep-disabled="1"' : ""}${confirmDisabled ? " disabled" : ""}> 我已核對上述差異，確認以新選取的檔案重試</label>`;
  }
  const newCands = UH_STATE.rebindNewCandidates || match.unregistered_candidates || [];
  const newTotal = Number(UH_STATE.rebindNewTotal || match.unregistered_total || match.unregistered_count || newCands.length);
  const newOffset = Number(UH_STATE.rebindNewOffset || 0);
  let newHtml = "";
  if (newTotal > 0 || newCands.length) {
    const lines = newCands.map(c => {
      const checked = UH_STATE.rebindSelectedNew && UH_STATE.rebindSelectedNew.has(c.relative_path);
      const shaErr = Boolean(c.source_sha_error);
      const keepDisabled = Boolean(shaErr || c.scan_unavailable);
      const failTxt = c.scan_failed ? `；掃描失敗：${esc(c.reason || c.scan_reason || "掃描失敗")}` :
        (shaErr ? `；${esc(c.source_sha_error_reason || "無法取得來源摘要，請重新核對")}` : "");
      return `<label style="display:block;margin:2px 0"><input type="checkbox" data-uh-newpath="${esc(c.relative_path)}"${checked ? " checked" : ""}${keepDisabled ? ' data-uh-keep-disabled="1"' : ""}${(lockedNow || keepDisabled) ? " disabled" : ""}> ` +
        `<code>${esc(c.relative_path)}</code> <span class="uh-rel">新路徑（${upNum(c.file_size || 0)} B${failTxt}；尚未註冊，僅勾選者才會補列）</span></label>`;
    }).join("");
    const bs = (match && match.batch_state) || {};
    const gap = Math.max(0, Number(bs.expected_total || 0) - Number(bs.total_files || 0));
    const conflictWarn = (gap && newTotal > gap)
      ? `<div class="uh-rel" style="color:var(--red)">衝突提示：目前僅缺漏 ${upNum(gap)} 檔，但新候選有 ${upNum(newTotal)} 筆，可能包含非原清單檔案；系統不會自動挑選或截斷，請逐項確認。</div>`
      : "";
    newHtml =
      `<div style="color:var(--orange-ink);margin-top:6px"><b>尚未登錄的新候選共 ${upNum(newTotal)} 筆</b>` +
      `（本頁 ${upNum(newCands.length)} 筆）` +
      conflictWarn +
      `<div class="uh-rel">系統不會按候選順序自動補列或封存；請明示勾選要新增的路徑（跨頁選取保留）：</div>${lines}` +
      `${_uhPagerHtml("uhNew", newCands.length, newTotal, newOffset, UH_STATE.rebindNewNextOffset != null, releasedNow)}</div>`;
  }
  const regNote = Number(match.unregistered_count || newTotal || 0);
  const missingHtml = (match.missing_sample || []).length
    ? `<div style="margin-top:6px;color:var(--ink3)">仍缺漏範例（前 ${Math.min(10, match.missing_sample.length)} 筆）：${match.missing_sample.slice(0, 10).map(p => `<code>${esc(p)}</code>`).join("、")}</div>`
    : "";
  const matchedTotal = Number(match.matched_total != null ? match.matched_total : match.matched_count || 0);
  const needsSeal = _uhRebindNeedsSealing(match);
  const sealHtml = needsSeal
    ? `<div style="margin-top:6px;color:var(--orange-ink)"><b>清單已註冊齊全但尚未封存</b>，可直接「補封存清單」完成，無須重傳檔案。</div>`
    : "";
  const snapDiffs = UH_STATE.rebindSnapshotDiffs || [];
  let snapDiffHtml = "";
  if (snapDiffs.length) {
    const rows = snapDiffs.map(d => {
      const o = d.old || {}, n = d.new || {};
      const shaTxt = s => (s ? `${String(s).slice(0, 16)}…` : "（無摘要）");
      const why = d.reason === "unreadable" ? "無法讀取或缺少摘要" :
        (d.reason === "size" ? "檔案大小不同" : (d.reason === "fingerprint" ? "檔案指紋不同" : "檔案內容摘要不同"));
      return `<li><code>${esc(d.relative_path)}</code>：勾選時 ${upNum(o.file_size || 0)} B／${esc(o.file_fingerprint || "—")}／SHA ${esc(shaTxt(o.file_sha256))}` +
        ` → 重核時 ${upNum(n.file_size || 0)} B／${esc(n.file_fingerprint || "—")}／SHA ${esc(shaTxt(n.file_sha256))}` +
        `（${why}），已停止該項，請重新確認後再勾選。</li>`;
    }).join("");
    snapDiffHtml =
      `<div style="color:var(--red);margin-top:6px"><b>重核後有 ${upNum(snapDiffs.length)} 個已勾選檔案與原確認摘要不同或無法讀取，已停止其勾選（取得新確認前不會入帳）：</b>` +
      `<ul style="margin:4px 0 0 18px">${rows}</ul></div>`;
  }
  box.innerHTML =
      `<div>核對結果（可重試 ${upNum(match.retryable_total)} 檔）：` +
      `<b style="color:var(--green-ink)">已匹配 ${upNum(matchedTotal)} 檔</b>、` +
      `<b style="color:${match.missing_count ? "var(--orange-ink)" : "inherit"}">仍缺漏 ${upNum(match.missing_count)} 檔</b>、` +
      `<b>非本次待重試而忽略 ${upNum(match.ignored_count)} 檔</b>` +
      (regNote ? `、<b style="color:var(--orange-ink)">待確認新候選 ${upNum(newTotal || regNote)} 檔</b>` : "") + `</div>` +
      sealHtml + snapDiffHtml + changedHtml + newHtml + missingHtml;
  _uhAttachRebindEvents();
  updateRebindStartBtn();
}

async function handleRebindBrowserFiles(files, entries = []) {
  if (!UH_STATE.activeBatchId) return;
  if (UH_STATE.rebindProcessing) {
    toast("正在處理上傳重試，請先等待完成或取消後再重新選取", true);
    return;
  }
  // 核對中再次選取：遞增序號撤銷舊操作，允許最新選取取代
  clearRebindState();
  const opSeq = ++UH_STATE.rebindOpSeq;
  const bidAtOp = UH_STATE.activeBatchId;
  UH_STATE.rebindBusy = true;
  updateRebindStartBtn();
  let ownedRebindId = "";
  let transferred = false;
  const stale = () => opSeq !== UH_STATE.rebindOpSeq || bidAtOp !== UH_STATE.activeBatchId;
  const cleanupOwned = async () => {
    if (transferred) return;
    if (ownedRebindId) {
      const rid = ownedRebindId;
      ownedRebindId = "";
      try { await api("/api/upload-batches/rebind-close", "POST", { rebind_id: rid }); } catch (_) {}
    }
  };
  try {
    const collected = [];
    const ownerByRel = new Map();
    const accept = async (f, rel) => {
      if (stale()) return;
      let norm = normalizeUploadRelPath(rel || f.webkitRelativePath || f.name, f.name);
      const ident = `${Number(f.size || 0)}:${Number(f.lastModified || 0)}`;
      for (;;) {
        if (stale()) return;
        const owner = ownerByRel.get(norm);
        if (!owner) break;
        if (owner.ident !== ident) { norm = nextDisambiguatedPath(norm, (owner.n = (owner.n || 1) + 1)); continue; }
        const hNew = await fileContentHash(f);
        if (stale()) return;
        const hOld = await fileContentHash(owner.file);
        if (stale()) return;
        if (hNew && hOld && hNew === hOld) return; // 同路徑同內容重複
        norm = nextDisambiguatedPath(norm, (owner.n = (owner.n || 1) + 1));
      }
      ownerByRel.set(norm, { ident, file: f, n: 1 });
      collected.push({
        file: f,
        relative_path: norm,
        file_name: f.name,
        file_size: Number(f.size || 0),
        file_mtime_ms: Number(f.lastModified || 0),
        file_fingerprint: ident,
        file_sha256: "",
      });
    };
    for (const entry of entries) {
      if (stale()) return;
      try {
        if (entry.isDirectory) await scanUploadDirectory(entry, accept, () => {});
        else if (entry.isFile) await accept(await new Promise((ok, err) => entry.file(ok, err)), entry.name);
      } catch (_) {}
    }
    for (const f of (files || [])) {
      if (stale()) return;
      await accept(f, f.webkitRelativePath || f.relativePath || f.name);
    }
    if (stale()) return;
    if (!collected.length) {
      toast("未選取任何檔案", true);
      return;
    }
    // 顯示確認前分段計算候選內容 SHA（有界併發；批次間讓出事件迴圈避免主執行緒凍結）
    const hashChunk = 32;
    for (let off = 0; off < collected.length; off += hashChunk) {
      if (stale()) return;
      const part = collected.slice(off, off + hashChunk);
      await runWithConcurrency(part, UPLOAD_CLIENT_CONCURRENCY, async c => {
        if (stale() || !c.file) return;
        const h = await fileSha256Hex(c.file);
        if (stale()) return;
        c.file_sha256 = h || "";
        if (!c.file_sha256 && typeof c.file.arrayBuffer === "function") {
          throw new Error(`無法計算檔案內容雜湊：${c.relative_path}`);
        }
      }, () => stale());
      if (off + hashChunk < collected.length && !stale()) {
        await new Promise(resolve => setTimeout(resolve, 0));
      }
    }
    if (stale()) return;
    const opened = await api("/api/upload-batches/rebind-open", "POST", { batch_id: bidAtOp });
    if (opened && opened.rebind_id) ownedRebindId = opened.rebind_id;
    if (stale()) return;
    if (!opened.ok || !opened.rebind_id) throw new Error(opened.error || "建立核對會話失敗");
    const rebindId = opened.rebind_id;
    const pageSize = 200;
    for (let off = 0; off < collected.length; off += pageSize) {
      if (stale()) return;
      const page = collected.slice(off, off + pageSize).map(c => ({
        relative_path: c.relative_path,
        file_name: c.file_name,
        file_size: c.file_size,
        file_mtime_ms: c.file_mtime_ms,
        file_fingerprint: c.file_fingerprint,
        file_sha256: c.file_sha256 || "",
      }));
      const ap = await api("/api/upload-batches/rebind-candidates", "POST", {
        rebind_id: rebindId,
        batch_id: bidAtOp,
        candidates: page,
        complete: off + pageSize >= collected.length,
      });
      if (stale()) return;
      if (!ap.ok) throw new Error(ap.error || "上傳核對清單失敗");
    }
    const candidateFiles = new Map();
    for (let i = 0; i < collected.length; i++) candidateFiles.set(i, collected[i].file);
    // 分頁取得配對結果（每頁不再重送完整差異與未登記候選）
    let offset = 0, first = null;
    const matchedSlots = [];
    for (;;) {
      if (stale()) return;
      const mreq = {
        batch_id: bidAtOp,
        rebind_id: rebindId,
        offset,
        limit: 200,
        changed_limit: offset === 0 ? 100 : 0,
        unregistered_limit: offset === 0 ? 100 : 0,
      };
      const res = await api("/api/upload-batches/rebind-match", "POST", mreq);
      if (stale()) return;
      if (!res.ok) throw new Error(res.error || "核對來源檔案失敗");
      if (offset === 0) first = res;
      for (const m of (res.matched_items || [])) {
        const src = collected[m.candidate_index];
        if (!src) continue;
        matchedSlots.push({
          itemId: m.item_id,
          rel: m.relative_path,
          candidateRel: m.candidate_relative_path,
          file: src.file,
          file_size: src.file_size,
          file_mtime_ms: src.file_mtime_ms,
          file_fingerprint: m.file_fingerprint || src.file_fingerprint,
          file_sha256: m.file_sha256 || src.file_sha256 || "",
          confirmToken: m.confirm_token || "",
          fingerprintMatch: Boolean(m.fingerprint_match),
          isRetry: true,
        });
      }
      if (res.next_offset == null) break;
      offset = res.next_offset;
    }
    if (stale()) return;
    collected.length = 0;
    UH_STATE.rebindMode = "browser_files";
    UH_STATE.rebindId = (first && first.rebind_id) || rebindId;
    UH_STATE.rebindConfirmChanged = false;
    UH_STATE.rebindConfirmTokens = {};
    UH_STATE.rebindCandidateFiles = candidateFiles;
    UH_STATE.rebindFiles = matchedSlots;
    UH_STATE.rebindMatch = Object.assign({}, first);
    _uhApplyChangedPage(first || {});
    _uhApplyNewPage(first || {});
    transferred = true;
    ownedRebindId = "";
    UH_STATE.rebindBusy = false;
    renderRebindMatchSummary(UH_STATE.rebindMatch);
  } catch (e) {
    if (!stale()) {
      toast("核對來源檔案失敗：" + (e.message || "未知錯誤"), true);
      clearRebindState();
    }
  } finally {
    if (!transferred) await cleanupOwned();
    if (opSeq === UH_STATE.rebindOpSeq && bidAtOp === UH_STATE.activeBatchId && !transferred) {
      UH_STATE.rebindBusy = false;
      updateRebindStartBtn();
    }
  }
}


function _uhHeldBrowserRebindSources() {
  const byRel = new Map();
  const add = (candRel, file, sha, size, mtime, name, snapshot) => {
    const rel = String(candRel || "").trim();
    if (!rel || !file) return;
    if (byRel.has(rel)) {
      const ex = byRel.get(rel);
      if (snapshot && !ex.snapshot) ex.snapshot = snapshot;
      return;
    }
    const fsize = Number(file.size != null ? file.size : (size || 0));
    const fmtime = Number(file.lastModified != null ? file.lastModified : (mtime || 0));
    byRel.set(rel, {
      relative_path: rel,
      file: file,
      file_name: file.name || name || rel.split("/").pop() || rel,
      file_size: fsize,
      file_mtime_ms: fmtime,
      file_fingerprint: fsize + ":" + fmtime,
      file_sha256: sha || "",
      snapshot: snapshot || null,
    });
  };
  for (const s of (UH_STATE.rebindFiles || [])) {
    if (s) add(s.candidateRel || s.rel, s.file, s.file_sha256, s.file_size, s.file_mtime_ms, s.file_name);
  }
  if (UH_STATE.rebindConfirmedNew && typeof UH_STATE.rebindConfirmedNew.values === "function") {
    for (const s of UH_STATE.rebindConfirmedNew.values()) {
      if (s) add(s.rel, s.file, s.file_sha256, s.file_size, s.file_mtime_ms, s.file_name);
    }
  }
  for (const rel of Array.from(UH_STATE.rebindSelectedNew || [])) {
    const meta = (UH_STATE.rebindNewMetaByPath || {})[rel] || {};
    const meta2 = meta.relative_path ? meta : ((UH_STATE.rebindNewCandidates || []).find(c => c.relative_path === rel) || {});
    const snap = _uhSelectionSnapshot(rel, meta2);
    let file = (UH_STATE.rebindNewFiles || {})[rel] || null;
    if (!file && UH_STATE.rebindCandidateFiles && typeof UH_STATE.rebindCandidateFiles.get === "function") {
      file = UH_STATE.rebindCandidateFiles.get(Number(meta2.candidate_index)) || null;
    }
    add(rel, file, snap.file_sha256 || meta2.file_sha256, snap.file_size || meta2.file_size, snap.file_mtime_ms || meta2.file_mtime_ms, meta2.file_name, snap);
  }
  return Array.from(byRel.values());
}

async function _uhRebindBrowserRematch(bid, ctx) {
  const c = ctx || {};
  const opSeq = c.opSeq != null ? c.opSeq : UH_STATE.rebindOpSeq;
  const oldRid = c.oldRid != null ? c.oldRid : "";
  const stale = () => opSeq !== UH_STATE.rebindOpSeq || bid !== UH_STATE.activeBatchId || !UH_STATE.rebindMatch;
  const oldSelectedRels = Array.from(UH_STATE.rebindSelectedNew || []);
  const oldMetaByPath = UH_STATE.rebindNewMetaByPath || {};
  const oldSnaps = {};
  for (const rel of oldSelectedRels) oldSnaps[rel] = _uhSelectionSnapshot(rel, oldMetaByPath[rel]);
  const held = _uhHeldBrowserRebindSources();
  if (!held.length) throw new Error("目前沒有可重新上傳的來源檔案，請重新選取來源核對");
  for (const h of held) {
    if (h.snapshot || !h.file_sha256) {
      let fresh = "";
      try { fresh = await fileSha256Hex(h.file) || ""; } catch (_) { fresh = ""; }
      if (stale()) return false;
      h.file_sha256 = fresh;
    }
  }
  const candidateFiles = new Map();
  for (let i = 0; i < held.length; i++) candidateFiles.set(i, held[i].file);
  let ownedRid = "";
  let transferred = false;
  const cleanupOwned = async () => {
    if (transferred || !ownedRid) return;
    const rid = ownedRid;
    ownedRid = "";
    try { await api("/api/upload-batches/rebind-close", "POST", { rebind_id: rid }); } catch (_) {}
  };
  try {
    const opened = await api("/api/upload-batches/rebind-open", "POST", { batch_id: bid });
    if (opened && opened.rebind_id) ownedRid = opened.rebind_id;
    if (stale()) return false;
    if (!opened || !opened.ok || !opened.rebind_id) throw new Error((opened && opened.error) || "建立核對會話失敗");
    const newRid = opened.rebind_id;
    const pageSize = 200;
    for (let off = 0; off < held.length; off += pageSize) {
      if (stale()) return false;
      const page = held.slice(off, off + pageSize).map(h => ({
        relative_path: h.relative_path,
        file_name: h.file_name,
        file_size: h.file_size,
        file_mtime_ms: h.file_mtime_ms,
        file_fingerprint: h.file_fingerprint,
        file_sha256: h.file_sha256 || ""
      }));
      const ap = await api("/api/upload-batches/rebind-candidates", "POST", {
        rebind_id: newRid,
        batch_id: bid,
        candidates: page,
        complete: off + pageSize >= held.length
      });
      if (stale()) return false;
      if (!ap || !ap.ok) throw new Error((ap && ap.error) || "自動重核上傳候選清單失敗，已保留原勾選，請重試");
    }
    let offset = 0, first = null;
    const matchedSlots = [];
    const matchedCandRels = new Set();
    let matchedRaw = 0;
    let mGuard = 0;
    for (;;) {
      if (stale()) return false;
      const res = await api("/api/upload-batches/rebind-match", "POST", {
        batch_id: bid,
        rebind_id: newRid,
        offset: offset,
        limit: 200,
        changed_limit: offset === 0 ? 100 : 0,
        unregistered_limit: offset === 0 ? 100 : 0
      });
      if (stale()) return false;
      if (!res || !res.ok) throw new Error((res && res.error) || "自動重核配對分頁失敗，已保留原勾選，請再按一次重試");
      if (offset === 0) first = res;
      for (const m of (res.matched_items || [])) {
        matchedRaw++;
        const idx = m.candidate_index != null ? Number(m.candidate_index) : -1;
        const src = held[idx];
        if (!src) throw new Error("自動重核配對結果與來源索引不符，已保留原勾選，請再按一次重試");
        matchedCandRels.add(src.relative_path);
        if (m.candidate_relative_path) matchedCandRels.add(m.candidate_relative_path);
        matchedSlots.push({
          itemId: m.item_id,
          rel: m.relative_path,
          candidateRel: m.candidate_relative_path || src.relative_path,
          file: src.file,
          file_size: src.file_size,
          file_mtime_ms: src.file_mtime_ms,
          file_fingerprint: m.file_fingerprint || src.file_fingerprint,
          file_sha256: m.file_sha256 || src.file_sha256 || "",
          confirmToken: m.confirm_token || "",
          fingerprintMatch: Boolean(m.fingerprint_match),
          isRetry: true
        });
      }
      if (res.next_offset == null) break;
      const nxt = Number(res.next_offset);
      if (!Number.isFinite(nxt) || nxt <= offset) throw new Error("自動重核配對游標異常，已保留原勾選，請再按一次重試");
      offset = nxt;
      if (++mGuard > 100000) throw new Error("自動重核配對分頁過多，已保留原勾選，請再按一次重試");
    }
    if (!first) throw new Error("自動重核沒有取得配對結果，已保留原勾選，請再按一次重試");
    const expectedMatched = first.matched_total != null ? Number(first.matched_total) : matchedRaw;
    if (matchedRaw !== expectedMatched) {
      throw new Error(`自動重核配對分頁不完整（取得 ${matchedRaw}／應為 ${expectedMatched}），已保留原勾選，請再按一次重試`);
    }
    const unregList = [];
    const pushUnreg = items => {
      for (const u of (items || [])) if (u && u.relative_path) unregList.push(u);
    };
    pushUnreg(first.unregistered_candidates);
    let uoff = first.unregistered_next_offset != null ? Number(first.unregistered_next_offset) : null;
    let uGuard = 0;
    while (uoff != null) {
      if (stale()) return false;
      const ur = await api("/api/upload-batches/rebind-match", "POST", {
        batch_id: bid,
        rebind_id: newRid,
        offset: 0,
        limit: 0,
        changed_limit: 0,
        unregistered_offset: uoff,
        unregistered_limit: 100
      });
      if (stale()) return false;
      if (!ur || !ur.ok) throw new Error((ur && ur.error) || "自動重核未登記候選分頁失敗，已保留原勾選，請再按一次重試");
      pushUnreg(ur.unregistered_candidates);
      const nextU = ur.unregistered_next_offset != null ? Number(ur.unregistered_next_offset) : null;
      if (nextU != null && nextU <= uoff) throw new Error("自動重核未登記候選游標異常，已保留原勾選，請再按一次重試");
      uoff = nextU;
      if (++uGuard > 100000) throw new Error("自動重核未登記候選分頁過多，已保留原勾選，請再按一次重試");
    }
    const expectedUnreg = first.unregistered_total != null ? Number(first.unregistered_total) : null;
    if (expectedUnreg != null && unregList.length !== expectedUnreg) {
      throw new Error(`自動重核未登記候選分頁不完整（取得 ${unregList.length}／應為 ${expectedUnreg}），已保留原勾選，請再按一次重試`);
    }
    _uhValidateChangedFirstPage(first);
    const unregMap = new Map();
    for (const u of unregList) unregMap.set(u.relative_path, u);
    const heldByRel = new Map();
    for (const h of held) heldByRel.set(h.relative_path, h);
    const nextSelected = new Set();
    const nextSnapshots = {};
    const nextMetaByPath = {};
    const nextFiles = {};
    const diffs = [];
    for (const rel of oldSelectedRels) {
      if (matchedCandRels.has(rel)) continue;
      if (!unregMap.has(rel)) {
        throw new Error("自動重核結果缺少原勾選檔案的去向，已保留原勾選，請再按一次重試");
      }
      const meta = unregMap.get(rel);
      const snap = oldSnaps[rel] || _uhSnapshotFromMeta(null, rel);
      if (!_uhSnapshotsConsistent(snap, meta)) {
        diffs.push(_uhSnapshotDiffEntry(rel, snap, meta));
        continue;
      }
      nextSelected.add(rel);
      nextSnapshots[rel] = snap;
      nextMetaByPath[rel] = Object.assign({}, meta);
      const h = heldByRel.get(rel);
      if (h && h.file) nextFiles[rel] = h.file;
    }
    if (stale()) return false;
    UH_STATE.rebindMode = "browser_files";
    UH_STATE.rebindSessionId = "";
    UH_STATE.rebindId = newRid;
    UH_STATE.rebindConfirmChanged = false;
    UH_STATE.rebindConfirmTokens = {};
    UH_STATE.rebindCandidateFiles = candidateFiles;
    UH_STATE.rebindFiles = matchedSlots;
    UH_STATE.rebindMatch = Object.assign({}, first);
    UH_STATE.rebindConfirmedNew = new Map();
    UH_STATE.rebindSelectedNew = nextSelected;
    UH_STATE.rebindSelectedSnapshots = nextSnapshots;
    UH_STATE.rebindNewMetaByPath = Object.assign({}, nextMetaByPath);
    UH_STATE.rebindNewFiles = nextFiles;
    UH_STATE.rebindSnapshotDiffs = diffs;
    UH_STATE.rebindSessionReleased = false;
    _uhApplyChangedPage(first);
    _uhApplyNewPage(first);
    UH_STATE.rebindNewMetaByPath = Object.assign({}, nextMetaByPath, UH_STATE.rebindNewMetaByPath || {});
    renderRebindMatchSummary(UH_STATE.rebindMatch);
    transferred = true;
    ownedRid = "";
    if (oldRid && oldRid !== newRid) {
      try { await api("/api/upload-batches/rebind-close", "POST", { rebind_id: oldRid }); } catch (_) {}
    }
    if (diffs.length) {
      toast(`自動重核後有 ${diffs.length} 個已勾選檔案與原確認摘要不同或無法讀取，已停止其勾選；請重新確認差異後再勾選`, true);
      return "stopped";
    }
    return true;
  } finally {
    if (!transferred) await cleanupOwned();
  }
}

async function _uhRebindLocalRematch(bid, ctx) {
  const c = ctx || {};
  const opSeq = c.opSeq != null ? c.opSeq : UH_STATE.rebindOpSeq;
  const oldRid = c.oldRid != null ? c.oldRid : "";
  const sid = c.sid != null ? c.sid : UH_STATE.rebindSessionId;
  if (!sid) return false;
  const stale = () => opSeq !== UH_STATE.rebindOpSeq || bid !== UH_STATE.activeBatchId || !UH_STATE.rebindMatch;
  const oldSelected = Array.from(UH_STATE.rebindSelectedNew || []);
  const oldMeta = UH_STATE.rebindNewMetaByPath || {};
  const oldSnaps = {};
  for (const rel of oldSelected) oldSnaps[rel] = _uhSelectionSnapshot(rel, oldMeta[rel]);
  let ownedRid = "";
  let transferred = false;
  const cleanupOwned = async () => {
    if (transferred || !ownedRid) return;
    const rid = ownedRid;
    ownedRid = "";
    try { await api("/api/upload-batches/rebind-close", "POST", { rebind_id: rid }); } catch (_) {}
  };
  try {
    let offset = 0, first = null;
    const matchedItems = [];
    const matchedCand = new Set();
    let mGuard = 0;
    for (;;) {
      if (stale()) return false;
      const req = {
        batch_id: bid,
        session_id: sid,
        offset: offset,
        limit: 200,
        changed_limit: offset === 0 ? 100 : 0,
        unregistered_limit: offset === 0 ? 100 : 0
      };
      if (first && first.rebind_id) req.rebind_id = first.rebind_id;
      const res = await api("/api/upload-batches/rebind-match", "POST", req);
      if (offset === 0 && res && res.rebind_id && res.rebind_id !== oldRid && !ownedRid) ownedRid = res.rebind_id;
      if (stale()) return false;
      if (!res || !res.ok) throw new Error((res && res.error) || "自動重核配對分頁失敗，已保留原勾選，請再按一次重試");
      if (offset === 0) first = res;
      for (const m of (res.matched_items || [])) {
        matchedItems.push(m);
        matchedCand.add(m.candidate_relative_path || m.relative_path);
      }
      if (res.next_offset == null) break;
      const nxt = Number(res.next_offset);
      if (!Number.isFinite(nxt) || nxt <= offset) throw new Error("自動重核配對游標異常，已保留原勾選，請再按一次重試");
      offset = nxt;
      if (++mGuard > 100000) throw new Error("自動重核配對分頁過多，已保留原勾選，請再按一次重試");
    }
    if (!first) throw new Error("自動重核沒有取得配對結果，已保留原勾選，請再按一次重試");
    const expectedMatched = first.matched_total != null ? Number(first.matched_total) : matchedItems.length;
    if (matchedItems.length !== expectedMatched) {
      throw new Error(`自動重核配對分頁不完整（取得 ${matchedItems.length}／應為 ${expectedMatched}），已保留原勾選，請再按一次重試`);
    }
    const unregList = [];
    const pushUnreg = items => {
      for (const u of (items || [])) if (u && u.relative_path) unregList.push(u);
    };
    pushUnreg(first.unregistered_candidates);
    let uoff = first.unregistered_next_offset != null ? Number(first.unregistered_next_offset) : null;
    let uGuard = 0;
    while (uoff != null) {
      if (stale()) return false;
      const ur = await api("/api/upload-batches/rebind-match", "POST", {
        batch_id: bid,
        session_id: sid,
        rebind_id: first.rebind_id || "",
        offset: 0,
        limit: 0,
        changed_limit: 0,
        unregistered_offset: uoff,
        unregistered_limit: 100
      });
      if (stale()) return false;
      if (!ur || !ur.ok) throw new Error((ur && ur.error) || "自動重核未登記候選分頁失敗，已保留原勾選，請再按一次重試");
      pushUnreg(ur.unregistered_candidates);
      const nextU = ur.unregistered_next_offset != null ? Number(ur.unregistered_next_offset) : null;
      if (nextU != null && nextU <= uoff) throw new Error("自動重核未登記候選游標異常，已保留原勾選，請再按一次重試");
      uoff = nextU;
      if (++uGuard > 100000) throw new Error("自動重核未登記候選分頁過多，已保留原勾選，請再按一次重試");
    }
    const expectedUnreg = first.unregistered_total != null ? Number(first.unregistered_total) : null;
    if (expectedUnreg != null && unregList.length !== expectedUnreg) {
      throw new Error(`自動重核未登記候選分頁不完整（取得 ${unregList.length}／應為 ${expectedUnreg}），已保留原勾選，請再按一次重試`);
    }
    _uhValidateChangedFirstPage(first);
    const unregMap = new Map();
    for (const u of unregList) unregMap.set(u.relative_path, u);
    const nextSelected = new Set();
    const nextSnapshots = {};
    const nextMeta = {};
    const diffs = [];
    for (const rel of oldSelected) {
      if (matchedCand.has(rel)) continue;
      if (!unregMap.has(rel)) {
        throw new Error("自動重核結果缺少原勾選檔案的去向，已保留原勾選，請再按一次重試");
      }
      const meta = unregMap.get(rel);
      const snap = oldSnaps[rel] || _uhSnapshotFromMeta(null, rel);
      if (!_uhSnapshotsConsistent(snap, meta)) {
        diffs.push(_uhSnapshotDiffEntry(rel, snap, meta));
        continue;
      }
      nextSelected.add(rel);
      nextSnapshots[rel] = snap;
      nextMeta[rel] = Object.assign({}, meta);
    }
    if (stale()) return false;
    const newRid = first.rebind_id || "";
    UH_STATE.rebindMode = "local_session";
    UH_STATE.rebindSessionId = sid;
    UH_STATE.rebindId = newRid;
    UH_STATE.rebindConfirmChanged = false;
    UH_STATE.rebindConfirmTokens = {};
    UH_STATE.rebindCandidateFiles = new Map();
    UH_STATE.rebindFiles = [];
    UH_STATE.rebindMatch = Object.assign({}, first);
    UH_STATE.rebindConfirmedNew = new Map();
    UH_STATE.rebindSelectedNew = nextSelected;
    UH_STATE.rebindSelectedSnapshots = nextSnapshots;
    UH_STATE.rebindNewMetaByPath = Object.assign({}, oldMeta, nextMeta);
    UH_STATE.rebindNewFiles = {};
    UH_STATE.rebindSnapshotDiffs = diffs;
    UH_STATE.rebindSessionReleased = false;
    _uhApplyChangedPage(first);
    _uhApplyNewPage(first);
    UH_STATE.rebindNewMetaByPath = Object.assign({}, UH_STATE.rebindNewMetaByPath || {}, nextMeta);
    renderRebindMatchSummary(UH_STATE.rebindMatch);
    transferred = true;
    ownedRid = "";
    if (oldRid && oldRid !== newRid) {
      try { await api("/api/upload-batches/rebind-close", "POST", { rebind_id: oldRid }); } catch (_) {}
    }
    if (diffs.length) {
      toast(`自動重核後有 ${diffs.length} 個已勾選檔案與原確認摘要不同或無法讀取，已停止其勾選；請重新確認差異後再勾選`, true);
      return "stopped";
    }
    return true;
  } finally {
    if (!transferred) await cleanupOwned();
  }
}

function _uhIsRebindSessionLost(msg) {
  const t = String(msg || "");
  return /核對.*(失效|過期|已關閉|不存在)|會話已失效/.test(t);
}

async function handleRebindLocalFolder() {
  if (!UH_STATE.activeBatchId) return;
  if (UH_STATE.rebindProcessing) {
    toast("正在處理上傳重試，請先等待完成或取消後再重新選取", true);
    return;
  }
  if (!SERVER_LOCAL_DESKTOP) {
    _uhEl("uhRebindFolderInput")?.click();
    return;
  }
  clearRebindState();
  const opSeq = ++UH_STATE.rebindOpSeq;
  const bidAtOp = UH_STATE.activeBatchId;
  UH_STATE.rebindBusy = true;
  updateRebindStartBtn();
  let ownedSessionId = "";
  let ownedRebindId = "";
  let transferred = false;
  const stale = () => opSeq !== UH_STATE.rebindOpSeq || bidAtOp !== UH_STATE.activeBatchId;
  const cleanupOwned = async () => {
    if (transferred) return;
    if (ownedRebindId) {
      const rid = ownedRebindId;
      ownedRebindId = "";
      try { await api("/api/upload-batches/rebind-close", "POST", { rebind_id: rid }); } catch (_) {}
    }
    if (ownedSessionId) {
      const sid = ownedSessionId;
      ownedSessionId = "";
      try { await api("/api/upload-folder/close", "POST", { session_id: sid }); } catch (_) {}
    }
  };
  try {
    const picked = await api("/api/pick-report-folder", "POST", {});
    if (picked && picked.ok && picked.session_id) ownedSessionId = picked.session_id;
    if (stale()) return;
    if (!picked.ok) {
      toast(picked.error || "無法開啟資料夾視窗", true);
      return;
    }
    if (picked.cancelled) return;
    const res = await api("/api/upload-batches/rebind-match", "POST", {
      batch_id: bidAtOp,
      session_id: picked.session_id,
      limit: 0,
      changed_limit: 100,
      unregistered_limit: 100,
    });
    if (res && res.rebind_id) ownedRebindId = res.rebind_id;
    if (stale()) return;
    if (!res.ok) {
      toast("核對本機資料夾失敗：" + (res.error || "未知錯誤"), true);
      return;
    }
    UH_STATE.rebindMode = "local_session";
    UH_STATE.rebindSessionId = picked.session_id;
    UH_STATE.rebindId = res.rebind_id || "";
    UH_STATE.rebindConfirmChanged = false;
    UH_STATE.rebindConfirmTokens = {};
    UH_STATE.rebindCandidateFiles = new Map();
    UH_STATE.rebindFiles = [];
    UH_STATE.rebindMatch = Object.assign({}, res);
    _uhApplyChangedPage(res);
    _uhApplyNewPage(res);
    transferred = true;
    ownedSessionId = "";
    ownedRebindId = "";
    UH_STATE.rebindBusy = false;
    renderRebindMatchSummary(UH_STATE.rebindMatch);
  } catch (e) {
    if (!stale()) {
      toast("核對本機資料夾失敗：" + (e.message || "未知錯誤"), true);
      clearRebindState();
    }
  } finally {
    if (!transferred) await cleanupOwned();
    if (opSeq === UH_STATE.rebindOpSeq && bidAtOp === UH_STATE.activeBatchId && !transferred) {
      UH_STATE.rebindBusy = false;
      updateRebindStartBtn();
    }
  }
}

async function runReboundRetry() {
  if (UH_STATE.rebindBusy || UH_STATE.rebindProcessing || !UH_STATE.activeBatchId || !UH_STATE.rebindMatch) return;
  const opSeq = UH_STATE.rebindOpSeq;
  const bid = UH_STATE.activeBatchId;
  const isAlive = () => opSeq === UH_STATE.rebindOpSeq && bid === UH_STATE.activeBatchId && Boolean(UH_STATE.rebindMatch);
  UH_STATE.rebindBusy = true;
  UH_STATE.rebindProcessing = true;
  UH_STATE.rebindCancel = false;
  _uhSetRebindControlsDisabled(true);
  const startBtn0 = _uhEl("uhRebindStartBtn");
  const cancelBtn0 = _uhEl("uhRebindCancelBtn");
  if (startBtn0) startBtn0.disabled = true;
  if (cancelBtn0) { cancelBtn0.hidden = false; cancelBtn0.disabled = false; }
  try {
    let recoveries = 0;
    for (;;) {
      const out = await _runReboundRetryOnce({ opSeq, bid, outerLocked: true });
      if (!isAlive()) return;
      if (!out || !out.sessionLost) return;
      if (recoveries >= 1) {
        const curRid = UH_STATE.rebindId;
        if (curRid) {
          try { await api("/api/upload-batches/rebind-close", "POST", { rebind_id: curRid }); } catch (_) {}
        }
        if (opSeq === UH_STATE.rebindOpSeq && bid === UH_STATE.activeBatchId) {
          UH_STATE.rebindId = "";
          UH_STATE.rebindSessionReleased = true;
          // 重繪以停用遠端頁碼操作；後續變更只能按重試走所有權重核流程
          renderRebindMatchSummary(UH_STATE.rebindMatch);
        }
        toast("核對會話連續失效，已停止自動重核並停用遠端翻頁；已保留目前選擇，請按重試重新核對或重新選取來源核對", true);
        return;
      }
      recoveries++;
      const ridNow = UH_STATE.rebindId;
      const sidNow = UH_STATE.rebindSessionId;
      const modeNow = UH_STATE.rebindMode;
      if (cancelBtn0) cancelBtn0.hidden = true;
      let ok = false;
      let rematchOut = false;
      let errMsg = "";
      try {
        rematchOut = modeNow === "local_session"
          ? await _uhRebindLocalRematch(bid, { opSeq, oldRid: ridNow, sid: sidNow })
          : await _uhRebindBrowserRematch(bid, { opSeq, oldRid: ridNow });
        ok = rematchOut === true;
      } catch (e) {
        ok = false;
        errMsg = (e && e.message) ? String(e.message) : "";
      }
      if (!isAlive()) return;
      if (rematchOut === "stopped") return;
      if (!ok) {
        toast(errMsg ? ("自動重新核對失敗：" + errMsg) : "核對會話已失效，且無法以目前持有的來源重新核對；請保留選擇後重試或重新選取來源核對", true);
        return;
      }
    }
  } finally {
    UH_STATE.rebindProcessing = false;
    UH_STATE.rebindBusy = false;
    _uhSetRebindControlsDisabled(false);
    const cancelBtn = _uhEl("uhRebindCancelBtn");
    if (cancelBtn) cancelBtn.hidden = true;
    updateRebindStartBtn();
  }
}

async function _runReboundRetryOnce(opts) {
  const outerLocked = Boolean(opts && opts.outerLocked);
  const match = UH_STATE.rebindMatch;
  if ((!outerLocked && (UH_STATE.rebindBusy || UH_STATE.rebindProcessing)) || !UH_STATE.activeBatchId || !match) return;
  const opSeq = opts && opts.opSeq != null ? opts.opSeq : UH_STATE.rebindOpSeq;
  const bid = opts && opts.bid != null ? opts.bid : UH_STATE.activeBatchId;
  const mode = UH_STATE.rebindMode;
  const rid = UH_STATE.rebindId;
  const sid = UH_STATE.rebindSessionId;
  const stale = () => opSeq !== UH_STATE.rebindOpSeq || bid !== UH_STATE.activeBatchId || (outerLocked && !UH_STATE.rebindMatch);
  const STALE = { __uhStale: true };
  const ensureCurrent = () => { if (stale()) throw STALE; };
  if (UH_STATE.rebindSessionReleased) return { sessionLost: true };
  const changedTotal = Number(UH_STATE.rebindChangedTotal || match.changed_fingerprint_count || 0);
  if (changedTotal > 0) {
    if (!_uhRebindChangedPageUsable()) {
      toast("差異清單不完整（本頁無差異或無法翻至全部差異），已禁止確認與送出；請重新核對來源", true);
      return;
    }
    if (!UH_STATE.rebindConfirmChanged) {
      toast("請先勾選確認檔案差異", true);
      return;
    }
  }
  const selectedNew = Array.from(UH_STATE.rebindSelectedNew || []);
  const existingConfirmed = UH_STATE.rebindConfirmedNew ? UH_STATE.rebindConfirmedNew.size : 0;
  const matchedTotal = Number(match.matched_total != null ? match.matched_total : (match.matched_count || 0));
  const needsSeal = _uhRebindNeedsSealing(match);
  if (!(matchedTotal > 0 || selectedNew.length > 0 || existingConfirmed > 0 || needsSeal)) return;
  UH_STATE.rebindBusy = true;
  UH_STATE.rebindProcessing = true;
  UH_STATE.rebindCancel = false;
  _uhSetRebindControlsDisabled(true);
  const startBtn = _uhEl("uhRebindStartBtn");
  const cancelBtn = _uhEl("uhRebindCancelBtn");
  const prog = _uhEl("uhRebindProgTxt");
  if (startBtn) startBtn.disabled = true;
  if (cancelBtn) { cancelBtn.hidden = false; cancelBtn.disabled = false; }
  const affectedReports = new Set();
  let queueRelease = [];
  try {
    ensureCurrent();
    // 明確開始新一輪重試：伺服器在鎖內清除取消旗標，後續以增量統計
    const begin = await api("/api/upload-batches/retry-begin", "POST", { batch_id: bid }).catch(() => null);
    ensureCurrent();
    if (begin && begin.batch) UH_STATE.activeBatch = begin.batch;

    if (!UH_STATE.rebindConfirmedNew || typeof UH_STATE.rebindConfirmedNew.set !== "function") {
      UH_STATE.rebindConfirmedNew = new Map();
    }
    if (selectedNew.length && rid) {
      const confirmChunk = 500;
      const metaByPathNow = UH_STATE.rebindNewMetaByPath || {};
      const candFilesNow = UH_STATE.rebindCandidateFiles;
      for (let off = 0; off < selectedNew.length; off += confirmChunk) {
        ensureCurrent();
        const chunkPaths = selectedNew.slice(off, off + confirmChunk);
        if (prog) prog.textContent = `正在登記新路徑 ${upNum(Math.min(off + chunkPaths.length, selectedNew.length))} / ${upNum(selectedNew.length)}…`;
        const confirmations = {};
        for (const rel of chunkPaths) {
          const metaC = metaByPathNow[rel] || (UH_STATE.rebindNewCandidates || []).find(x => x.relative_path === rel) || {};
          const snapC = _uhSelectionSnapshot(rel, metaC);
          confirmations[rel] = {
            file_sha256: String(snapC.file_sha256 || "").toLowerCase(),
            file_size: Number(snapC.file_size || 0),
            file_mtime_ms: Number(snapC.file_mtime_ms || 0),
            file_fingerprint: String(snapC.file_fingerprint || ""),
            scan_failed: Boolean(snapC.scan_failed),
          };
        }
        const cf = await api("/api/upload-batches/rebind-confirm", "POST", {
          batch_id: bid,
          rebind_id: rid,
          paths: chunkPaths,
          confirmations,
        });
        ensureCurrent();
        if (!cf.ok) throw new Error(cf.error || "補列新路徑失敗");
        // 每段成功即按 item_id 保存已確認未處理項目，後續失敗可直接續接，不重送確認
        for (const reg of (cf.registered || [])) {
          if (!reg || !reg.item_id || UH_STATE.rebindConfirmedNew.has(reg.item_id)) continue;
          const rel = reg.relative_path || "";
          const meta = metaByPathNow[rel] || (UH_STATE.rebindNewCandidates || []).find(x => x.relative_path === rel) || {};
          let file = (UH_STATE.rebindNewFiles || {})[rel] || null;
          if (!file && meta && candFilesNow && typeof candFilesNow.get === "function") {
            file = candFilesNow.get(Number(meta.candidate_index)) || null;
          }
          UH_STATE.rebindConfirmedNew.set(reg.item_id, {
            itemId: reg.item_id,
            rel,
            file: file || null,
            file_size: Number((file && file.size) || meta.file_size || 0),
            file_mtime_ms: Number((file && file.lastModified) || meta.file_mtime_ms || 0),
            file_fingerprint: meta.file_fingerprint || `${Number((file && file.size) || meta.file_size || 0)}:${Number((file && file.lastModified) || meta.file_mtime_ms || 0)}`,
            file_sha256: meta.file_sha256 || "",
            confirmToken: reg.confirm_token || "",
            fingerprintMatch: true,
            isRetry: false,
            newlyConfirmed: true,
          });
        }
        if (cf.batch) {
          UH_STATE.activeBatch = cf.batch;
          if (UH_STATE.rebindMatch) UH_STATE.rebindMatch.batch_state = cf.batch;
        }
        for (const p of chunkPaths) { UH_STATE.rebindSelectedNew.delete(p); if (UH_STATE.rebindSelectedSnapshots) delete UH_STATE.rebindSelectedSnapshots[p]; }
      }
    }

    if (mode === "local_session" && sid) {
      const legacyRelMap = {};
      if (!rid) {
        for (const m of (match.matched_items || [])) {
          legacyRelMap[m.relative_path] = m.candidate_relative_path;
        }
      }
      const hasConfirmedLocal = Boolean(UH_STATE.rebindConfirmedNew && UH_STATE.rebindConfirmedNew.size);
      if (matchedTotal > 0 || selectedNew.length > 0 || hasConfirmedLocal) {
        let seg = 0, hasMore = true, afterSeq = 0;
        while (hasMore && !UH_STATE.rebindCancel) {
          ensureCurrent();
          seg++;
          if (prog) prog.textContent = `正在重試第 ${seg} 段…`;
          const req = {
            batch_id: bid,
            session_id: sid,
            segment_size: UPLOAD_SEG_SIZE,
            retry_only: true,
            statuses: ["failed", "interrupted", "pending"],
            after_seq: afterSeq,
            allow_changed: UH_STATE.rebindConfirmChanged,
          };
          if (rid) req.rebind_id = rid;
          else req.rel_map = legacyRelMap;
          const r = await api("/api/upload-batches/process-local-segment", "POST", req);
          ensureCurrent();
          if (!r.ok) throw new Error(r.error || "分段重試失敗");
          if (r.batch) UH_STATE.activeBatch = r.batch;
          for (const it of (r.results || [])) noteUploadReport(affectedReports, it.relative_path, it.report_kind);
          hasMore = Boolean(r.has_more);
          afterSeq = Number(r.next_after_seq || afterSeq);
        }
      }
      if (UH_STATE.rebindCancel) {
        const fin = await api("/api/upload-batches/finalize", "POST", { batch_id: bid }).catch(() => null);
        ensureCurrent();
        if (fin && fin.batch) UH_STATE.activeBatch = fin.batch;
      }
      const ab0 = UH_STATE.activeBatch || {};
      const exp0 = Number((((UH_STATE.rebindMatch || {}).batch_state || {}).expected_total) || ab0.expected_total || 0);
      if (ab0.manifest_sealed === false && exp0 > 0 && Number(ab0.total_files || 0) >= exp0) {
        // 若本次僅因清單未封存而卡住，嘗試補封存（不重傳）
        const trySeal = await api("/api/upload-batches/seal", "POST", {
          batch_id: bid,
          expected_total: exp0,
        }).catch(() => null);
        ensureCurrent();
        if (trySeal && trySeal.ok && trySeal.batch) UH_STATE.activeBatch = trySeal.batch;
      }
    } else if (mode === "browser_files") {
      const queue = (UH_STATE.rebindFiles || []).map(s => Object.assign({ isRetry: true }, s));
      if (UH_STATE.rebindConfirmedNew && typeof UH_STATE.rebindConfirmedNew.values === "function") {
        for (const slot of UH_STATE.rebindConfirmedNew.values()) {
          if (slot && slot.file) queue.push(slot);
        }
      }
      UH_STATE.rebindConfirmedNew = new Map();
      // 送出確認後立即釋放未選取與已移交佇列的 Map 參照；後續只由 queue/slot 持有未處理檔案，各段完成即釋放
      UH_STATE.rebindFiles = [];
      UH_STATE.rebindNewFiles = {};
      UH_STATE.rebindNewMetaByPath = {};
      UH_STATE.rebindNewCandidates = [];
      if (UH_STATE.rebindCandidateFiles && typeof UH_STATE.rebindCandidateFiles.clear === "function") {
        UH_STATE.rebindCandidateFiles.clear();
      }
      UH_STATE.rebindCandidateFiles = new Map();
      queueRelease = queue;
      const total = queue.length;
      let done = 0;
      let failedCount = 0;
      let idxCursor = 0;
      while (idxCursor < queue.length && !UH_STATE.rebindCancel) {
        ensureCurrent();
        const segSlots = queue.slice(idxCursor, idxCursor + UPLOAD_SEG_SIZE);
        idxCursor += segSlots.length;
        for (const s of segSlots) { s.attempted = false; }
        try {
          await runWithConcurrency(segSlots, UPLOAD_CLIENT_CONCURRENCY, async slot => {
            if (UH_STATE.rebindCancel || stale() || !slot.file) return;
            slot.attempted = true;
            try {
              const b64 = await fileToBase64(slot.file);
              if (UH_STATE.rebindCancel || stale()) return;
              const body = {
                batch_id: bid,
                item_id: slot.itemId,
                data: b64,
                file_size: Number(slot.file.size || 0),
                file_mtime_ms: Number(slot.file.lastModified || 0),
                file_fingerprint: slot.file_fingerprint || `${Number(slot.file.size || 0)}:${Number(slot.file.lastModified || 0)}`,
              };
              if (rid) body.rebind_id = rid;
              if (slot.isRetry !== false) body.is_retry = true;
              if (!slot.confirmToken) throw new Error("缺少本次核對摘要驗證憑證，請重新選取來源核對");
              body.confirm_token = slot.confirmToken;
              if (slot.file_sha256) body.confirm_sha256 = slot.file_sha256;
              if (!slot.fingerprintMatch) body.allow_changed = true;
              const slotPath = slot.rel || slot.file.name;
              const res = await api("/api/upload-batches/process-item", "POST", body);
              if (stale()) return;
              noteUploadReport(affectedReports, slotPath, res && res.report_kind);
              if (res && res.batch) UH_STATE.activeBatch = res.batch;
              if (!res || res.ok === false || res.status === "failed" || res.pending_verification) failedCount++;
            } catch (err) {
              if (!stale()) {
                noteUploadReport(affectedReports, slot.rel || (slot.file && slot.file.name) || "");
                failedCount++;
              }
            } finally {
              slot.file = null;
              done++;
              if (prog && !stale()) prog.textContent = `重試進度：${upNum(done)} / ${upNum(total)} 檔`;
            }
          }, () => UH_STATE.rebindCancel || stale());
        } finally {
          for (const s of segSlots) { s.file = null; }
        }
      }
      ensureCurrent();
      if (prog && failedCount) prog.textContent = `本輪失敗／待核對 ${upNum(failedCount)} 檔（完整原因請看歷史明細）`;
      if (UH_STATE.rebindCancel) {
        const finB = await api("/api/upload-batches/finalize", "POST", { batch_id: bid }).catch(() => null);
        ensureCurrent();
        if (finB && finB.ok && finB.batch) UH_STATE.activeBatch = finB.batch;
      } else if (idxCursor >= queue.length) {
        // 僅當清單確已註冊齊全但未封存時補封存（不重傳）；總數未達預期仍不可封存
        const bs = (UH_STATE.rebindMatch || {}).batch_state || {};
        const ab = UH_STATE.activeBatch || {};
        const expectedNow = Number(ab.expected_total || bs.expected_total || 0);
        const totalNow = Number(ab.total_files || 0);
        const needSealNow = _uhRebindNeedsSealing(match) ||
          (ab.manifest_sealed === false && expectedNow > 0 && totalNow >= expectedNow);
        if (needSealNow) {
          const sealed = await api("/api/upload-batches/seal", "POST", {
            batch_id: bid,
            expected_total: expectedNow || undefined,
          }).catch(() => null);
          ensureCurrent();
          if (sealed && !sealed.ok) throw new Error(sealed.error || "封存清單失敗");
          if (sealed && sealed.batch) UH_STATE.activeBatch = sealed.batch;
        } else {
          const finB = await api("/api/upload-batches/finalize", "POST", { batch_id: bid }).catch(() => null);
          ensureCurrent();
          if (finB && finB.ok && finB.batch) UH_STATE.activeBatch = finB.batch;
        }
      }
    } else if (needsSeal) {
      const bs = match.batch_state || {};
      const sealed = await api("/api/upload-batches/seal", "POST", {
        batch_id: bid,
        expected_total: Number(bs.expected_total || 0) || undefined,
      });
      ensureCurrent();
      if (!sealed.ok) throw new Error(sealed.error || "補封存清單失敗");
      if (sealed.batch) UH_STATE.activeBatch = sealed.batch;
    }

    ensureCurrent();
    await loadUploadHistory(false, false);
    ensureCurrent();
    await loadUploadBatchDetail(false);
    ensureCurrent();
    const st = formatUploadBatchStatus(UH_STATE.activeBatch);
    toast(st.isCleanSuccess ? "重試完成：批次所有檔案已入帳" : `重試結束：${st.label}`, !st.isCleanSuccess);
    clearRebindState();
  } catch (e) {
    if (e !== STALE && !stale()) {
      if (_uhIsRebindSessionLost(e && e.message)) return { sessionLost: true };
      toast("重試失敗：" + (e.message || "未知錯誤"), true);
    }
  } finally {
    for (const s of queueRelease) { if (s) s.file = null; }
    if (affectedReports.size) refreshAffectedPagesAfterUpload(affectedReports);
    if (!outerLocked) {
      UH_STATE.rebindProcessing = false;
      UH_STATE.rebindBusy = false;
      _uhSetRebindControlsDisabled(false);
      if (cancelBtn) cancelBtn.hidden = true;
      if (startBtn) updateRebindStartBtn();
    }
  }
}

/* ---------- 事件綁定 ---------- */
if (_uhEl("uhRefreshBtn")) _uhEl("uhRefreshBtn").onclick = () => loadUploadHistory(false);
if (_uhEl("uhListQ")) _uhEl("uhListQ").oninput = () => {
  ++UH_LIST_SEQ;
  clearTimeout(uhListTimer);
  uhListTimer = setTimeout(() => loadUploadHistory(true), 300);
};
if (_uhEl("uhListStatus")) _uhEl("uhListStatus").onchange = () => loadUploadHistory(true);
if (_uhEl("uhListReset")) _uhEl("uhListReset").onclick = () => {
  if (_uhEl("uhListQ")) _uhEl("uhListQ").value = "";
  if (_uhEl("uhListStatus")) _uhEl("uhListStatus").value = "";
  loadUploadHistory(true);
};
if (_uhEl("uhListPrev")) _uhEl("uhListPrev").onclick = () => { if (UH_STATE.listPage > 0) { UH_STATE.listPage--; loadUploadHistory(false); } };
if (_uhEl("uhListNext")) _uhEl("uhListNext").onclick = () => { UH_STATE.listPage++; loadUploadHistory(false); };
if (_uhEl("uhListSize")) _uhEl("uhListSize").onchange = e => { UH_STATE.listSize = Number(e.target.value) || 20; loadUploadHistory(true); };

if (_uhEl("tbUhList")) _uhEl("tbUhList").onclick = e => {
  const openBtn = e.target.closest("[data-uh-open]");
  if (openBtn) return openUploadBatchDetail(openBtn.dataset.uhOpen, false);
  const expBtn = e.target.closest("[data-uh-exp]");
  if (expBtn) return exportUploadBatchFailed(expBtn.dataset.uhExp);
  const retryBtn = e.target.closest("[data-uh-retry]");
  if (retryBtn) return openUploadBatchDetail(retryBtn.dataset.uhRetry, true);
  const tr = e.target.closest("tr[data-uh-bid]");
  if (tr) openUploadBatchDetail(tr.dataset.uhBid, false);
};

if (_uhEl("uhExportFailedBtn")) _uhEl("uhExportFailedBtn").onclick = () => exportUploadBatchFailed(UH_STATE.activeBatchId);
if (_uhEl("uhRetryOpenBtn")) _uhEl("uhRetryOpenBtn").onclick = () => {
  const box = _uhEl("uhRebindBox");
  if (box) box.style.display = box.style.display === "none" ? "block" : "none";
};
if (_uhEl("uhResettleBtn")) _uhEl("uhResettleBtn").onclick = async () => {
  const bid = UH_STATE.activeBatchId;
  if (!bid) return;
  const btn = _uhEl("uhResettleBtn");
  if (btn) btn.disabled = true;
  try {
    const fin = await api("/api/upload-batches/finalize", "POST", { batch_id: bid });
    if (!fin.ok) throw new Error(fin.error || "重新查詢／結算失敗");
    if (fin.batch) UH_STATE.activeBatch = fin.batch;
    await loadUploadHistory(false, false);
    await loadUploadBatchDetail(false);
    const stillPending = Boolean(UH_STATE.activeBatch && UH_STATE.activeBatch.pending_verification);
    toast(stillPending ? "批次仍待核對，請稍後再試" : "已重新查詢／結算", stillPending);
  } catch (e) {
    toast("重新結算失敗：" + (e.message || "未知錯誤"), true);
  } finally {
    if (btn) btn.disabled = false;
  }
};
if (_uhEl("uhCloseDetailBtn")) _uhEl("uhCloseDetailBtn").onclick = () => {
  clearRebindState();
  UH_STATE.activeBatchId = "";
  if (_uhEl("uhDetailCard")) _uhEl("uhDetailCard").style.display = "none";
};
if (_uhEl("uhRebindClose")) _uhEl("uhRebindClose").onclick = () => {
  clearRebindState();
  if (_uhEl("uhRebindBox")) _uhEl("uhRebindBox").style.display = "none";
};
if (_uhEl("uhRebindPickLocal")) _uhEl("uhRebindPickLocal").onclick = handleRebindLocalFolder;
if (_uhEl("uhRebindPickFiles")) _uhEl("uhRebindPickFiles").onclick = () => _uhEl("uhRebindFileInput")?.click();
if (_uhEl("uhRebindFolderInput")) _uhEl("uhRebindFolderInput").onchange = e => {
  const files = Array.from(e.target.files || []);
  e.target.value = "";
  if (files.length) handleRebindBrowserFiles(files, []);
};
if (_uhEl("uhRebindFileInput")) _uhEl("uhRebindFileInput").onchange = e => {
  const files = Array.from(e.target.files || []);
  e.target.value = "";
  if (files.length) handleRebindBrowserFiles(files, []);
};
const uhDrop = _uhEl("uhRebindDrop");
if (uhDrop) {
  uhDrop.ondragover = e => { e.preventDefault(); uhDrop.classList.add("drag"); };
  uhDrop.ondragleave = e => { if (!uhDrop.contains(e.relatedTarget)) uhDrop.classList.remove("drag"); };
  uhDrop.ondrop = e => {
    e.preventDefault();
    uhDrop.classList.remove("drag");
    const files = [], entries = [];
    for (const item of Array.from(e.dataTransfer?.items || [])) {
      if (item.kind !== "file") continue;
      const entry = item.webkitGetAsEntry?.();
      if (entry) entries.push(entry);
      else { const f = item.getAsFile(); if (f) files.push(f); }
    }
    handleRebindBrowserFiles(files, entries);
  };
}
if (_uhEl("uhRebindStartBtn")) _uhEl("uhRebindStartBtn").onclick = runReboundRetry;
if (_uhEl("uhRebindCancelBtn")) _uhEl("uhRebindCancelBtn").onclick = () => {
  UH_STATE.rebindCancel = true;
  if (_uhEl("uhRebindCancelBtn")) _uhEl("uhRebindCancelBtn").disabled = true;
};

if (_uhEl("uhItemQ")) _uhEl("uhItemQ").oninput = () => {
  ++UH_DETAIL_SEQ;
  clearTimeout(uhItemTimer);
  uhItemTimer = setTimeout(() => loadUploadBatchDetail(true), 300);
};
if (_uhEl("uhItemStatus")) _uhEl("uhItemStatus").onchange = () => loadUploadBatchDetail(true);
if (_uhEl("uhItemReset")) _uhEl("uhItemReset").onclick = () => {
  if (_uhEl("uhItemQ")) _uhEl("uhItemQ").value = "";
  if (_uhEl("uhItemStatus")) _uhEl("uhItemStatus").value = "";
  loadUploadBatchDetail(true);
};
if (_uhEl("uhItemPrev")) _uhEl("uhItemPrev").onclick = () => { if (UH_STATE.itemPage > 0) { UH_STATE.itemPage--; loadUploadBatchDetail(false); } };
if (_uhEl("uhItemNext")) _uhEl("uhItemNext").onclick = () => { UH_STATE.itemPage++; loadUploadBatchDetail(false); };
if (_uhEl("uhItemSize")) _uhEl("uhItemSize").onchange = e => { UH_STATE.itemSize = Number(e.target.value) || 50; loadUploadBatchDetail(true); };
