/* ---------- 上傳報表（十萬檔分段清單、有限併發與背壓、有界 DOM/記憶體釋放、持久化追蹤） ---------- */
let upFiles = [];
let upScanFailures = [];   // 瀏覽器選檔階段可辨識的掃描失敗（空檔、過大、壞名），仍會登記為持久 failed 明細
let upSourceMode = "remote_http"; // local_folder | drag_drop | remote_http
let localFolderSession = null;    // { session_id, root_name, total_files, total_bytes, preview_items, skipped_summary }
let activeUploadBatchId = "";
let uploadCancelRequested = false;

const UPLOAD_SEG_SIZE = 200;
const UPLOAD_CLIENT_CONCURRENCY = 3;
const MAX_UPLOAD_LOG_LINES = 500;
const UPLOAD_LOG_PAGE_SIZE = 50;

function fmtSize(b) {
  const n = Number(b || 0);
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(2) + " GB";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / 1024 / 1024).toFixed(2) + " MB";
}

function setStep(n) {
  [1, 2, 3].forEach(i => {
    const e = document.getElementById("st" + i);
    if (!e) return;
    e.className = "up-step" + (n > 3 || i < n ? " done" : i === n ? " on" : "");
  });
}

function normalizeUploadRelPath(rawPath, fallbackName) {
  let s = String(rawPath || fallbackName || "").replace(/\\/g, "/").trim();
  while (s.startsWith("/")) s = s.slice(1);
  const parts = s.split("/").filter(Boolean);
  return parts.join("/") || String(fallbackName || "");
}

function nextDisambiguatedPath(rel, n) {
  const dot = rel.lastIndexOf(".");
  const base = dot > 0 ? rel.slice(0, dot) : rel;
  const ext = dot > 0 ? rel.slice(dot) : "";
  return `${base} (${n})${ext}`;
}

function simpleContentHash(str) {
  let h1 = 0x811c9dc5 >>> 0;
  const s = String(str || "");
  for (let i = 0; i < s.length; i++) {
    h1 ^= s.charCodeAt(i);
    h1 = Math.imul(h1, 0x01000193) >>> 0;
  }
  return h1.toString(16).padStart(8, "0");
}

function sha256HexBytes(bytes) {
  const K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ];
  let H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const len = bytes.length;
  const bitLenHi = Math.floor(len * 8 / 0x100000000);
  const bitLenLo = (len * 8) >>> 0;
  const padded = new Uint8Array(((len + 9 + 63) >> 6) << 6);
  padded.set(bytes);
  padded[len] = 0x80;
  const dv = new DataView(padded.buffer);
  dv.setUint32(padded.length - 8, bitLenHi);
  dv.setUint32(padded.length - 4, bitLenLo);
  const rotr = (x, n) => (x >>> n) | (x << (32 - n));
  for (let off = 0; off < padded.length; off += 64) {
    const w = new Uint32Array(64);
    for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    H = [(H[0] + a) >>> 0, (H[1] + b) >>> 0, (H[2] + c) >>> 0, (H[3] + d) >>> 0,
         (H[4] + e) >>> 0, (H[5] + f) >>> 0, (H[6] + g) >>> 0, (H[7] + h) >>> 0];
  }
  return H.map(x => x.toString(16).padStart(8, "0")).join("");
}

function _b64ToBytes(b64) {
  const s = String(b64 || "").replace(/[^A-Za-z0-9+/=]/g, "");
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const out = [];
  let bits = 0, acc = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "=") break;
    const v = chars.indexOf(c);
    if (v < 0) continue;
    acc = (acc << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      out.push((acc >> bits) & 0xFF);
    }
  }
  return new Uint8Array(out);
}

async function _yieldEventLoop() {
  await new Promise(resolve => setTimeout(resolve, 0));
}

async function _digestSha256Hex(buf) {
  const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
  const subtle = (typeof crypto !== "undefined" && crypto && crypto.subtle && typeof crypto.subtle.digest === "function")
    ? crypto.subtle
    : null;
  if (subtle) {
    try {
      const dig = await subtle.digest("SHA-256", bytes);
      return Array.from(new Uint8Array(dig)).map(b => b.toString(16).padStart(2, "0")).join("");
    } catch (_) {
      // 安全來源外或執行環境不支援 WebCrypto 時回退純 JS 實作
    }
  }
  await _yieldEventLoop();
  return sha256HexBytes(bytes);
}

async function fileSha256Hex(f) {
  if (!f) return "";
  if (typeof f._mockSha256 === "string") return f._mockSha256;
  if (typeof f._mockBase64 === "string") {
    try { return await _digestSha256Hex(_b64ToBytes(f._mockBase64)); } catch (_) {}
  }
  try {
    if (typeof f.arrayBuffer === "function") {
      const buf = await f.arrayBuffer();
      return await _digestSha256Hex(buf);
    }
  } catch (_) {}
  return "";
}

async function fileContentHash(f) {
  if (!f) return "";
  if (typeof f._mockContentHash === "string") return f._mockContentHash;
  if (typeof f._mockBase64 === "string") return "m:" + simpleContentHash(f._mockBase64);
  try {
    if (typeof f.arrayBuffer === "function" && typeof crypto !== "undefined" && crypto && crypto.subtle) {
      const buf = await f.arrayBuffer();
      const dig = await crypto.subtle.digest("SHA-256", buf);
      return Array.from(new Uint8Array(dig)).map(b => b.toString(16).padStart(2, "0")).join("");
    }
  } catch (_) {}
  return "";
}

function detectKind(name) {
  const n = String(name || "").toLowerCase();
  if (n.endsWith(".pdf")) {
    if (/a[a-z]i[0-9a-z]{11}/.test(n)) return "tax";
    if (/^(xdhsh|ydhtw)/.test(n)) return "tax";
    return "settlement";
  }
  if (n.includes("錢包") || n.includes("wallet") || n.includes("transaction")) return "wallet";
  if (n.includes("進帳") || n.includes("income") || n.includes("營業額")) return "income";
  if (n.endsWith(".xlsx") || n.endsWith(".xls")) return "xlsx";
  return "unknown";
}
const KIND_LABEL = {
  settlement: "對帳單",
  tax: "稅單",
  wallet: "錢包報表",
  income: "進帳報表",
  xlsx: "xlsx 報表",
  unknown: "無法辨識",
};

function formatUploadBatchStatus(batch) {
  if (!batch) return { code: "unknown", label: "未知", tag: "n", bannerCls: "", isCleanSuccess: false };
  const failed = Number(batch.failed_count || 0);
  const interrupted = Number(batch.interrupted_count || 0);
  const pending = Number(batch.pending_count || 0);
  const running = Number(batch.running_count || 0);
  const success = Number(batch.success_count || 0);
  const dup = Number(batch.duplicate_count || 0);
  const review = Number(batch.review_count || 0);
  const total = Number(batch.total_files || 0);
  const expected = Number(batch.expected_total || 0);
  const unregisteredRaw = batch.unregistered_count != null ? Number(batch.unregistered_count) : (expected > 0 ? Math.max(0, expected - total) : 0);
  const sealed = batch.manifest_sealed !== false;
  const missingTail = Boolean(!sealed || unregisteredRaw > 0 || (expected > 0 && total < expected));
  const missingN = unregisteredRaw || (expected > total ? expected - total : 0);
  const st = String(batch.status || "");

  if (batch.pending_verification) {
    return { code: "pending_verification", label: "提交結果待核對（可重新查詢／結算）", tag: "w", bannerCls: "warn", isCleanSuccess: false };
  }
  if (running > 0 || st === "running") {
    return { code: "running", label: "執行中", tag: "b", bannerCls: "", isCleanSuccess: false };
  }
  if (missingTail) {
    const tail = `已註冊 ${total} / 預期 ${expected || total}${missingN ? `，未註冊缺漏 ${missingN} 檔` : "，清單未封存"}`;
    return {
      code: st === "cancelled" ? "cancelled" : "interrupted",
      label: `${st === "cancelled" ? "已取消" : "未完成"}（${tail}${failed ? `，失敗 ${failed}` : ""}）`,
      tag: "w",
      bannerCls: "warn",
      isCleanSuccess: false,
    };
  }
  // 狀態準確性硬性規則：只要存在任何失敗或未完成／中斷檔案，絕不可顯示全部成功
  if (failed > 0 || interrupted > 0 || pending > 0) {
    if (st === "cancelled") {
      return {
        code: "cancelled",
        label: `已取消（未完成 ${interrupted + pending}，失敗 ${failed}）`,
        tag: "w",
        bannerCls: "warn",
        isCleanSuccess: false,
      };
    }
    if (interrupted > 0 || pending > 0) {
      return {
        code: "interrupted",
        label: `已中斷（未完成 ${interrupted + pending}${failed ? `，失敗 ${failed}` : ""}）`,
        tag: "w",
        bannerCls: "warn",
        isCleanSuccess: false,
      };
    }
    if (success + dup + review > 0) {
      return {
        code: "partial_failed",
        label: `部分失敗（失敗 ${failed} 份${review ? `，待核對 ${review} 份` : ""}）`,
        tag: "w",
        bannerCls: "warn",
        isCleanSuccess: false,
      };
    }
    return {
      code: "failed",
      label: `全部失敗（失敗 ${failed} 份）`,
      tag: "r",
      bannerCls: "err",
      isCleanSuccess: false,
    };
  }
  if (review > 0 || st === "completed_with_warnings") {
    return { code: "completed_with_warnings", label: `待核對 ${review} 份`, tag: "w", bannerCls: "warn", isCleanSuccess: false };
  }
  if (st && st !== "completed" && st !== "completed_with_warnings") {
    return { code: st, label: st === "cancelled" ? "已取消" : "未完成（服務端狀態：" + st + "）", tag: "w", bannerCls: "warn", isCleanSuccess: false };
  }
  return { code: "completed", label: "全部完成", tag: "g", bannerCls: "ok", isCleanSuccess: true };
}

/* 有界環形日誌緩衝：無論十萬檔產生多少日誌，記憶體與 DOM 節點皆嚴格有界 */
class BoundedUploadLog {
  constructor(maxLines = MAX_UPLOAD_LOG_LINES) {
    this.maxLines = Math.max(20, Number(maxLines) || MAX_UPLOAD_LOG_LINES);
    this.lines = [];
    this.dropped = 0;
  }
  push(line) {
    this.lines.push(String(line));
    if (this.lines.length > this.maxLines) {
      const over = this.lines.length - this.maxLines;
      this.lines.splice(0, over);
      this.dropped += over;
    }
  }
  snapshot() {
    if (!this.dropped) return this.lines.slice();
    return [
      `<span class="dim">… 已自動回收較早的 ${this.dropped.toLocaleString("zh-TW")} 行日誌以控制記憶體（完整紀錄請查「上傳歷史」）…</span>`,
      ...this.lines,
    ];
  }
  clear() {
    this.lines = [];
    this.dropped = 0;
  }
}

const uq = id => document.getElementById(id);
const upPath = new WeakMap();
const upQ = { rows: [], matched: [], kind: "all", page: 1, size: 20, fold: false, busy: false };
const upNum = n => Number(n || 0).toLocaleString("zh-TW");

function upKey(f) {
  const rel = normalizeUploadRelPath(upPath.get(f) || f.webkitRelativePath || f.name, f.name);
  return JSON.stringify([rel, Number(f.size || 0), Number(f.lastModified || 0)]);
}

function upMessage(text) {
  const el = uq("upScanMsg");
  if (!el) return;
  el.textContent = text;
  el.style.display = text ? "" : "none";
}

function upSkipped(lines) {
  const box = uq("upSkipped");
  if (!box) return;
  box.hidden = !lines.length;
  box.open = false;
  const sm = box.querySelector("summary");
  if (sm) sm.textContent = "查看本次未加入的 " + upNum(lines.length) + " 項";
  showUploadLog("upSkipLog", lines.slice(0, MAX_UPLOAD_LOG_LINES));
}

function upLock(busy) {
  upQ.busy = busy;
  for (const id of ["btnPickFiles", "btnPickFolder", "btnAnalyze", "btnClear", "btnAgain", "upQRmFiltered", "upInput"]) {
    const el = uq(id);
    if (el) el.disabled = busy;
  }
  const zone = uq("upZone");
  if (zone) zone.setAttribute("aria-busy", String(busy));
  const filesBox = uq("upFiles");
  if (filesBox) filesBox.querySelectorAll("[data-rm]").forEach(b => (b.disabled = busy));
}

function upResetView() {
  upQ.kind = "all";
  upQ.page = 1;
  upQ.fold = false;
  if (uq("upQSearch")) uq("upQSearch").value = "";
  if (uq("upQFolder")) uq("upQFolder").value = "";
}

function renderUpFiles() {
  const isLocalSess = Boolean(localFolderSession && ((Number(localFolderSession.total_files) || 0) > 0 || (Number(localFolderSession.invalid_count) || 0) > 0));
  const localN = isLocalSess ? (Number(localFolderSession.total_files) || 0) + (Number(localFolderSession.invalid_count) || 0) : 0;
  const n = isLocalSess ? localN : (upFiles.length + upScanFailures.length);
  if (uq("upQueueWrap")) uq("upQueueWrap").style.display = n ? "" : "none";
  if (!n) {
    upResetView();
    upMessage("");
    upSkipped([]);
    upQ.rows = [];
    upQ.matched = [];
    for (const id of ["upQFolder", "upQTabs", "upFiles", "upQPager", "upQueueMeta"]) {
      uq(id)?.replaceChildren();
    }
    return;
  }

  if (isLocalSess) {
    const prevItems = localFolderSession.preview_items || [];
    const validN = Number(localFolderSession.total_files) || 0;
    const invalidN = Number(localFolderSession.invalid_count) || 0;
    uq("upQueueMeta").innerHTML =
      '<span class="qm-cnt">本機資料夾：有效 ' + upNum(validN) + ' 份' + (invalidN ? '、掃描失敗 ' + upNum(invalidN) + ' 份' : '') + '</span>' +
      '<span class="qm-sub">' + fmtSize(localFolderSession.total_bytes || 0) + '</span>' +
      '<span class="qm-badge">分段模式 · ' + esc(localFolderSession.root_name || "資料夾") + '</span>';
    uq("btnAnalyze").textContent = "分段辨識並寫入全部 " + upNum(validN + invalidN) + " 份";
    uq("upQFolder").style.display = "none";
    uq("upQTabs").innerHTML =
      '<span class="up-qtab on">本機分段清單 <span class="qt-n">' + upNum(validN) + '</span></span>' +
      (invalidN ? '<span class="sub" style="font-size:12px;color:var(--red)">掃描失敗 ' + upNum(invalidN) + ' 份將列入歷史待檢視</span>' : '') +
      '<span class="sub" style="font-size:12px;color:var(--ink3)">採每段 ' + UPLOAD_SEG_SIZE + ' 檔限時授權與有限併發處理，支援十萬檔且不佔瀏覽器記憶體</span>';
    const rowsLocal = prevItems.map((it, idx) => {
      const path = it.relative_path || it.file_name;
      const dir = path.slice(0, Math.max(0, path.lastIndexOf("/")));
      const kind = it.report_kind || detectKind(it.file_name);
      return {
        name: it.file_name,
        size: Number(it.file_size || 0),
        index: idx,
        path,
        dir,
        kind,
        search: path.toLowerCase(),
        readOnlyLocal: true,
      };
    });
    if (invalidN) {
      rowsLocal.push({
        name: `（掃描失敗 ${invalidN} 份，將永久記錄於上傳歷史）`,
        size: 0,
        index: -1,
        path: `掃描失敗 ${invalidN} 份`,
        dir: "",
        kind: "failed",
        search: "掃描失敗",
        readOnlyLocal: true,
        scanFailed: true,
        reason: "掃描失敗",
      });
    }
    upQ.rows = rowsLocal;
    upFilter(false);
    return;
  }

  const dirs = new Map();
  const counts = { all: n };
  let bytes = 0;
  const rows = upFiles.map((file, index) => {
    const path = normalizeUploadRelPath(upPath.get(file) || file.webkitRelativePath || file.name, file.name);
    const dir = path.slice(0, Math.max(0, path.lastIndexOf("/")));
    const kind = detectKind(file.name);
    const size = Number(file.size || 0);
    dirs.set(dir, (dirs.get(dir) || 0) + 1);
    counts[kind] = (counts[kind] || 0) + 1;
    bytes += size;
    return { name: file.name, size, index, path, dir, kind, search: path.toLowerCase() };
  });
  upScanFailures.forEach((sf, si) => {
    const path = sf.relative_path || sf.file_name || "未知";
    rows.push({
      name: sf.file_name || path,
      size: Number(sf.file_size || 0),
      index: -1 - si,
      path,
      dir: path.slice(0, Math.max(0, path.lastIndexOf("/"))),
      kind: "failed",
      search: (path + " " + (sf.reason || "")).toLowerCase(),
      readOnlyLocal: true,
      scanFailed: true,
      reason: sf.reason || "掃描失敗",
    });
  });
  upQ.rows = rows;
  const folders = dirs.size - Number(dirs.has(""));
  uq("upQueueMeta").innerHTML =
    '<span class="qm-cnt">待上傳 ' + upNum(upFiles.length) + ' 份' + (upScanFailures.length ? '、掃描失敗 ' + upNum(upScanFailures.length) + ' 份' : '') + '</span>' +
    '<span class="qm-sub">' + fmtSize(bytes) + '</span>' +
    (folders ? '<span class="qm-badge">' + upNum(folders) + ' 個資料夾</span>' : "");
  uq("btnAnalyze").textContent = "辨識並寫入全部 " + upNum(n) + " 份";
  const select = uq("upQFolder"), prev = select.value;
  select.replaceChildren(new Option("全部資料夾", ""));
  const sorted = [...dirs.keys()].sort(new Intl.Collator("zh-TW", { numeric: true }).compare);
  const opts = document.createDocumentFragment();
  for (const dir of sorted.slice(0, 500)) {
    opts.append(new Option((dir || "單獨選取的檔案") + " (" + upNum(dirs.get(dir)) + ")", dir || "/"));
  }
  select.append(opts);
  if (prev && dirs.has(prev === "/" ? "" : prev)) select.value = prev;
  select.style.display = dirs.size > 1 ? "" : "none";
  if (!counts[upQ.kind]) upQ.kind = "all";
  uq("upQTabs").innerHTML = ["all", "settlement", "tax", "wallet", "income", "xlsx"]
    .filter(k => counts[k])
    .map(k =>
      '<button type="button" class="up-qtab" data-qkind="' + k + '">' +
      (k === "all" ? "全部" : k === "xlsx" ? "待辨識 Excel" : KIND_LABEL[k]) +
      ' <span class="qt-n">' + upNum(counts[k]) + '</span></button>'
    ).join("");
  upFilter(false);
}

function upFilter(reset = true) {
  if (reset) upQ.page = 1;
  const q = (uq("upQSearch")?.value || "").trim().toLowerCase();
  const dir = uq("upQFolder")?.value || "";
  const active = !!(q || dir || upQ.kind !== "all");
  upQ.matched = upQ.rows.filter(r =>
    (!q || r.search.includes(q)) &&
    (!r.scanFailed || (upQ.kind === "all" && !dir)) &&
    (r.scanFailed || !dir || (r.dir || "/") === dir) &&
    (upQ.kind === "all" || (!r.scanFailed && upQ.kind === r.kind))
  );
  for (const btn of (uq("upQTabs")?.children || [])) {
    if (!btn.dataset || !btn.dataset.qkind) continue;
    const on = upQ.kind === btn.dataset.qkind;
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-pressed", String(on));
  }
  const remove = uq("upQRmFiltered");
  if (remove) {
    const canRm = !localFolderSession && active && upQ.matched.some(r => !r.scanFailed);
    remove.style.display = canRm ? "" : "none";
    remove.textContent = "移除符合的 " + upNum(upQ.matched.filter(r => !r.scanFailed).length) + " 份";
  }
  if (uq("upQReset")) uq("upQReset").style.display = active ? "" : "none";
  upRenderPage();
}

function upRenderPage() {
  const { matched, size, fold } = upQ;
  const n = matched.length, pages = Math.max(1, Math.ceil(n / size));
  upQ.page = Math.min(pages, Math.max(1, upQ.page));
  const first = (upQ.page - 1) * size, last = Math.min(first + size, n);
  const box = uq("upFiles"), pager = uq("upQPager"), toggle = uq("upQToggle");
  if (!box) return;
  if (toggle) {
    toggle.textContent = fold ? "展開明細" : "收合明細";
    toggle.setAttribute("aria-expanded", String(!fold));
  }
  if (pager) pager.style.display = n && !fold ? "" : "none";
  if (!n) {
    box.innerHTML = '<div class="up-qempty">查無符合的檔案，請調整篩選條件。</div>';
    return;
  }
  if (fold) {
    const totalAll = localFolderSession ? localFolderSession.total_files : upFiles.length;
    box.innerHTML = '<div class="up-qcollapsed">清單已收合。寫入時會以分段方式處理全部 ' + upNum(totalAll) + ' 份。</div>';
    return;
  }
  const isLocal = Boolean(localFolderSession);
  box.innerHTML =
    '<table class="up-qtable" aria-label="待上傳報表"><thead><tr>' +
    '<th class="col-idx">序號</th><th class="col-kind">預判類型</th><th class="col-name">檔名與相對路徑</th>' +
    '<th class="col-size">大小</th><th class="col-act">' + (isLocal ? "" : "移除") + '</th></tr></thead><tbody>' +
    matched.slice(first, last).map(({ name, size, index, path, dir, kind, readOnlyLocal, scanFailed, reason }, i) => {
      const color = scanFailed ? "r" : ({ settlement: "g", tax: "g", wallet: "w", income: "w", xlsx: "b" }[kind] || "n");
      const kindLabel = scanFailed ? "掃描失敗" : (kind === "xlsx" ? "待辨識" : KIND_LABEL[kind]);
      return '<tr><td class="col-idx">' + (first + i + 1) + '</td><td class="col-kind"><span class="tag ' + color + '">' +
        kindLabel + '</span></td><td title="' + esc(path) + '"><span class="uf-main">' +
        esc(name) + '</span>' + (dir ? '<span class="uf-path">' + esc(dir) + '</span>' : "") +
        (scanFailed && reason ? '<span class="uf-path" style="color:var(--red)">' + esc(reason) + '</span>' : "") +
        '</td><td class="col-size">' + fmtSize(size) + '</td><td class="col-act">' +
        ((readOnlyLocal || scanFailed) ? "—" : ('<button class="uf-x" type="button" data-rm="' + index + '" aria-label="移除 ' + esc(path) + '"' + (upQ.busy ? " disabled" : "") + '>×</button>')) +
        '</td></tr>';
    }).join("") + '</tbody></table>';
  box.scrollTop = 0;
  if (pager) {
    const extraHint = isLocal && localFolderSession.total_files > n
      ? `（僅預覽前 ${upNum(n)} 份，全部共 ${upNum(localFolderSession.total_files)} 份）`
      : "";
    pager.innerHTML =
      '<div class="qp-info">顯示 ' + upNum(first + 1) + '–' + upNum(last) + '，共 ' + upNum(n) + ' 份' + extraHint +
      '<select aria-label="每頁筆數" id="upQSize">' + [10, 20, 50, 100].map(s => '<option value="' + s + '"' + (s === size ? ' selected' : '') + '>每頁 ' + s + ' 份</option>').join("") +
      '</select></div><div class="qp-nav"><button class="btn sm" data-move="-1"' + (first ? "" : " disabled") + '>上一頁</button>' +
      '第 <input aria-label="跳至頁碼" id="upQPage" type="number" min="1" max="' + pages + '" value="' + upQ.page + '"> / ' + pages + ' 頁' +
      '<button class="btn sm" data-move="1"' + (last === n ? " disabled" : "") + '>下一頁</button></div>';
    uq("upQSize").onchange = e => { upQ.size = Number(e.target.value); upQ.page = 1; upRenderPage(); };
    const jump = uq("upQPage");
    jump.onchange = () => { upQ.page = Math.trunc(jump.valueAsNumber) || 1; upRenderPage(); };
    jump.onkeydown = e => { if (e.key === "Enter") jump.blur(); };
  }
}

/* 遞迴掃描拖放資料夾（readEntries 每次可能只回 100 筆，須沿用同一 reader 直到空陣列） */
async function scanUploadDirectory(entry, accept, failed) {
  const reader = entry.createReader();
  for (;;) {
    const entries = await new Promise((ok, err) => reader.readEntries(ok, err));
    if (!entries.length) break;
    for (const child of entries) {
      try {
        if (child.isDirectory) await scanUploadDirectory(child, accept, failed);
        else if (child.isFile) {
          const file = await new Promise((ok, err) => child.file(ok, err));
          await accept(file, child.fullPath.replace(/^\/+/, ""));
        }
      } catch {
        failed(child.fullPath || child.name);
      }
    }
  }
}

async function addFiles(files, entries = [], sourceMode = "remote_http") {
  if (upQ.busy) return;
  if (localFolderSession) {
    try { await api("/api/upload-folder/close", "POST", { session_id: localFolderSession.session_id }); } catch (_) {}
    localFolderSession = null;
  }
  upSourceMode = sourceMode || "remote_http";
  upLock(true);
  upMessage("正在掃描檔案及子資料夾…");
  const keys = new Set(upFiles.map(upKey)), added = [];
  // 有效檔與掃描失敗共用同一來源識別與路徑衝突分配器，失敗檔也保留安全唯一相對路徑
  const pathOwners = new Map(); // relative_path -> { kind:"file"|"scan", ident, file?, sf? }
  const identityOf = f => `${Number(f.size || 0)}:${Number(f.lastModified || 0)}`;
  for (const f of upFiles) {
    const p = normalizeUploadRelPath(upPath.get(f) || f.webkitRelativePath || f.name, f.name);
    pathOwners.set(p, { kind: "file", ident: identityOf(f), file: f });
  }
  for (const sf of upScanFailures) {
    const p = normalizeUploadRelPath(sf.relative_path || sf.file_name, sf.file_name || sf.relative_path);
    if (!pathOwners.has(p)) {
      pathOwners.set(p, { kind: "scan", ident: `${sf.file_size}:${sf.file_mtime_ms}:${sf.reason}`, sf });
    }
  }
  let scanned = 0, ignored = 0, duplicate = 0, unreadable = 0, invalid = 0, renamed = 0;
  const skipped = [];
  const skip = (name, why) => {
    if (skipped.length < MAX_UPLOAD_LOG_LINES) skipped.push('<span class="warn">' + why + '</span>　' + esc(name));
  };
  const pendingValid = [];
  const pendingScan = [];
  const queueScan = (rel, f, why) => {
    const nm = String((f && f.name) || "未命名檔案");
    pendingScan.push({
      rel: normalizeUploadRelPath(rel || nm, nm),
      name: nm,
      size: Math.max(0, Number((f && f.size) || 0)),
      mtime: Math.max(0, Number((f && f.lastModified) || 0)),
      why: String(why || "掃描失敗"),
    });
  };
  const failed = (nameOrPath, info = {}) => {
    unreadable++;
    const raw = String(info.relativePath || nameOrPath || info.name || "未命名檔案");
    const nm = String(info.name || raw.split(/[\\/]/).filter(Boolean).pop() || "未命名檔案");
    skip(raw, "無法讀取");
    pendingScan.push({
      rel: normalizeUploadRelPath(raw, nm),
      name: nm,
      size: Math.max(0, Number(info.size || 0)),
      mtime: Math.max(0, Number(info.mtime || 0)),
      why: "無法讀取",
    });
  };

  async function accept(f, path) {
    scanned++;
    const rel = normalizeUploadRelPath(path || f.webkitRelativePath || f.name, f.name);
    if (scanned % 200 === 0) upMessage("已掃描 " + upNum(scanned) + " 份…");
    if (!/\.(pdf|xlsx|xls)$/i.test(f.name) || f.name.startsWith("~$") || f.name.startsWith(".")) {
      ignored++; skip(rel, "其他格式或暫存檔"); return;
    }
    if (!f.size || f.size > 20 * 1024 * 1024 || [...f.name].length > 200 || f.name.includes("..") || !/^[\p{L}\p{N}_. ()（）-]+$/u.test(f.name)) {
      invalid++;
      const why = !f.size ? "空檔" : f.size > 20 * 1024 * 1024 ? "超過 20 MB" : "檔名不符，請縮短或移除特殊字元";
      skip(rel, why);
      queueScan(rel, f, why);
      return;
    }
    if (!(f instanceof Blob) && !f._mockBlob) {
      unreadable++; skip(rel, "無法讀取");
      queueScan(rel, f, "無法讀取");
      return;
    }
    pendingValid.push({ f, rel });
  }

  function _nextFreeForOld(finalRel, sf, baseStart) {
    let m = 2;
    for (;;) {
      const cand = nextDisambiguatedPath(baseStart || finalRel, m);
      m++;
      if (cand === finalRel) continue;
      if (!pathOwners.has(cand)) return cand;
      if (m > 100000) return `${cand} (${Date.now()})`;
    }
  }

  try {
    for (const entry of entries) {
      try {
        if (entry.isDirectory) await scanUploadDirectory(entry, accept, failed);
        else if (entry.isFile) await accept(await new Promise((ok, err) => entry.file(ok, err)), entry.name);
      } catch {
        failed(entry.fullPath || entry.name, { name: entry.name });
      }
    }
    for (let i = 0; i < files.length; i++) {
      if (files[i].unreadable) failed(files[i].name || String(files[i].unreadable), { name: files[i].name });
      else await accept(files[i], files[i].webkitRelativePath || files[i].relativePath || files[i].name);
      if ((i + 1) % 500 === 0) await new Promise(resolve => setTimeout(resolve, 0));
    }

    // 先配置有效檔路徑；若原路徑已被掃描失敗佔用，將失敗檔移至後綴路徑，保留有效檔原始識別（避免稅單檔名誤判）
    for (const item of pendingValid) {
      const f = item.f;
      const rel = item.rel;
      const ident = identityOf(f);
      let finalRel = rel, n = 1, isDup = false;
      for (;;) {
        const owner = pathOwners.get(finalRel);
        if (!owner) break;
        if (owner.kind === "scan") {
          const sf = owner.sf;
          const oldRel = sf.relative_path || finalRel;
          const moved = _nextFreeForOld(finalRel, sf, oldRel);
          pathOwners.delete(finalRel);
          sf.relative_path = moved;
          pathOwners.set(moved, owner);
          renamed++;
          break;
        }
        if (owner.ident !== ident) {
          n++;
          finalRel = nextDisambiguatedPath(rel, n);
          continue;
        }
        // 同名、等長、同修改時間：僅衝突時才計算內容雜湊，內容不同即配置獨立路徑
        const hNew = await fileContentHash(f);
        const hOld = await fileContentHash(owner.file);
        if (hNew && hOld && hNew === hOld) {
          duplicate++; skip(finalRel, "清單內已有相同路徑與內容檔案");
          isDup = true;
          break;
        }
        n++;
        finalRel = nextDisambiguatedPath(rel, n);
      }
      if (isDup) continue;
      const key = JSON.stringify([finalRel, Number(f.size || 0), Number(f.lastModified || 0)]);
      if (keys.has(key)) { duplicate++; skip(finalRel, "清單內已有相同路徑與內容檔案"); continue; }
      if (n > 1) renamed++;
      upPath.set(f, finalRel);
      pathOwners.set(finalRel, { kind: "file", ident, file: f });
      keys.add(key);
      added.push(f);
    }

    // 再配置掃描失敗（含空檔、超大、壞名、拖放讀取例外）：共用同一衝突分配器且保留安全相對路徑
    const newScanFailures = [];
    for (const ps of pendingScan) {
      const rel = normalizeUploadRelPath(ps.rel, ps.name);
      const ident = `${ps.size}:${ps.mtime}:${ps.why}`;
      let finalRel = rel, n = 1, isDup = false;
      for (;;) {
        const owner = pathOwners.get(finalRel);
        if (!owner) break;
        if (owner.kind === "scan" && owner.ident === ident) {
          isDup = true;
          skip(finalRel, "清單內已有相同掃描失敗紀錄");
          break;
        }
        n++;
        finalRel = nextDisambiguatedPath(rel, n);
      }
      if (isDup) continue;
      // 明確分派的失敗檔不再與有效檔共享同一路徑
      if (n > 1) renamed++;
      const sf = {
        relative_path: finalRel,
        file_name: ps.name,
        file_size: ps.size,
        file_mtime_ms: ps.mtime,
        reason: ps.why,
      };
      pathOwners.set(finalRel, { kind: "scan", ident, sf });
      newScanFailures.push(sf);
    }

    if (newScanFailures.length) upScanFailures = upScanFailures.concat(newScanFailures);
    if (added.length || newScanFailures.length) {
      upFiles = upFiles.concat(added);
      upResetView();
      renderUpFiles();
      setStep(1);
      if (uq("upPreview")) uq("upPreview").style.display = "none";
      if (uq("upDone")) uq("upDone").style.display = "none";
    }
    const info = ["本次加入 " + upNum(added.length) + " 份"];
    if (newScanFailures.length) info.push("掃描失敗（將列入上傳歷史）" + upNum(newScanFailures.length) + " 份");
    if (duplicate) info.push("重複 " + upNum(duplicate) + " 份");
    if (ignored) info.push("略過其他格式或暫存檔 " + upNum(ignored) + " 份");
    if (invalid) info.push("空檔、超過 20 MB 或檔名不符 " + upNum(invalid) + " 份");
    if (unreadable) info.push("無法讀取 " + upNum(unreadable) + " 項（已列入掃描失敗歷史）");
    if (!scanned && !unreadable) info.push("資料夾內沒有檔案");
    if (renamed) info.push("同名或衝突檔案已配置獨立路徑 " + upNum(renamed) + " 份");
    upMessage(info.join(" · "));
    upSkipped(skipped);
    // 連續拖入資料夾時，讓拖放區留在原位。
    if (sourceMode !== "drag_drop" && (added.length || newScanFailures.length) && uq("v-upload")?.classList.contains("on")) {
      uq("upQueueWrap")?.scrollIntoView?.({ block: "nearest" });
    }
  } finally {
    upLock(false);
  }
}

/* 有界日誌分頁渲染（每次最多建立 UPLOAD_LOG_PAGE_SIZE 筆，避免十萬檔撐爆 DOM） */
function showUploadLog(id, lines) {
  const box = uq(id), nav = uq(id + "Nav");
  if (!box) return;
  const bounded = Array.isArray(lines) ? lines.slice(-MAX_UPLOAD_LOG_LINES - 1) : [];
  const size = UPLOAD_LOG_PAGE_SIZE;
  const pages = Math.max(1, Math.ceil(bounded.length / size));
  function draw(page) {
    const p = Math.max(1, Math.min(pages, page));
    box.innerHTML = bounded.slice((p - 1) * size, p * size).join("\n");
    box.scrollTop = p === pages && pages > 1 ? box.scrollHeight : 0;
    if (!nav) return;
    nav.style.display = pages > 1 ? "flex" : "none";
    nav.innerHTML =
      '<button class="btn sm"' + (p === 1 ? " disabled" : "") + '>上一頁</button>紀錄 ' + p + ' / ' + pages + ' 頁' +
      '<button class="btn sm"' + (p === pages ? " disabled" : "") + '>下一頁</button>';
    if (nav.firstElementChild) nav.firstElementChild.onclick = () => draw(p - 1);
    if (nav.lastElementChild) nav.lastElementChild.onclick = () => draw(p + 1);
  }
  draw(pages);
}

function fileToBase64(f) {
  if (typeof f._mockBase64 === "string") return Promise.resolve(f._mockBase64);
  return new Promise((res, rej) => {
    const rd = new FileReader();
    rd.onload = () => res(String(rd.result).split(",")[1] || "");
    rd.onerror = rej;
    rd.readAsDataURL(f);
  });
}

function renderBatchSummaryCards(batch) {
  const sumEl = uq("upSum");
  if (!sumEl || !batch) return;
  const st = formatUploadBatchStatus(batch);
  sumEl.innerHTML =
    `<div class="us"><div class="k">總檔數</div><div class="v">${upNum(batch.total_files)}</div></div>` +
    `<div class="us"><div class="k">批次狀態</div><div class="v"><span class="tag ${st.tag}">${esc(st.label)}</span></div></div>` +
    `<div class="us"><div class="k">成功入帳</div><div class="v g">${upNum(batch.success_count)}</div></div>` +
    `<div class="us"><div class="k">重複略過</div><div class="v">${upNum(batch.duplicate_count)}</div></div>` +
    `<div class="us"><div class="k">失敗</div><div class="v ${batch.failed_count ? "r" : ""}">${upNum(batch.failed_count)}</div></div>` +
    `<div class="us"><div class="k">未完成／中斷</div><div class="v ${(batch.interrupted_count + batch.pending_count) ? "w" : ""}">${upNum(batch.interrupted_count + batch.pending_count)}</div></div>`;
}

function setUpProg(pct, txt) {
  const box = uq("upProg");
  if (!box) return;
  if (pct === null) { box.classList.remove("on"); return; }
  const p = Math.max(0, Math.min(100, Math.round(pct)));
  box.classList.add("on");
  if (uq("upProgBar")) uq("upProgBar").style.width = p + "%";
  if (uq("upProgPct")) uq("upProgPct").textContent = p + "%";
  if (txt && uq("upProgTxt")) uq("upProgTxt").textContent = txt;
}

/* 有限併發執行器（保護後端與瀏覽器記憶體；每次作業傳入獨立取消判斷，不共用殘留旗標） */
async function runWithConcurrency(items, limit, worker, shouldStop) {
  const maxW = Math.max(1, Math.min(limit || UPLOAD_CLIENT_CONCURRENCY, items.length || 1));
  const stop = typeof shouldStop === "function" ? shouldStop : () => false;
  let cursor = 0;
  async function next() {
    for (;;) {
      if (stop()) return;
      if (cursor >= items.length) return;
      const idx = cursor++;
      await worker(items[idx], idx);
    }
  }
  await Promise.all(Array.from({ length: maxW }, () => next()));
}

// 上傳完成即釋放來源。只有打開相關頁面時才重讀，總覽依序更新，避免同時查多張全表。
const pendingUploadReports = new Set();
function noteUploadReport(kinds, path, reportKind) {
  const rk = String(reportKind || "").trim().toLowerCase();
  if (rk === "tax" || rk === "settlement" || rk === "income" || rk === "wallet") {
    kinds.add(rk);
    return;
  }
  const name = String(path || "").split("/").pop();
  if (/\.pdf$/i.test(name)) {
    const dk = detectKind(name);
    if (dk === "tax" || dk === "settlement") kinds.add(dk);
  } else {
    // Excel 依工作表內容辨識，若回覆未附實際 report_kind 才保守同時標記進帳與錢包。
    kinds.add("income");
    kinds.add("wallet");
  }
}

function hasPendingOverviewBatchRefresh() {
  return pendingUploadReports.has("overview_batch")
    || pendingUploadReports.has("income")
    || pendingUploadReports.has("wallet");
}

function refreshAffectedPagesAfterUpload(kinds) {
  for (const kind of kinds) {
    if (kind === "tax" || kind === "settlement" || kind === "income" || kind === "wallet") {
      pendingUploadReports.add(kind);
      if (kind === "income" || kind === "wallet") {
        pendingUploadReports.add("overview_batch");
      }
    }
  }
  const view = document.querySelector(".view.on")?.id?.slice(2);
  if (view) refreshUploadedReportsForView(view);
}

function refreshUploadedReportsForView(view) {
  const kinds = { tax: "tax", taxquery: "tax", stl: "settlement", std: "settlement", inc: "income", wlt: "wallet" };
  if (view === "overview" && (pendingUploadReports.has("income") || pendingUploadReports.has("wallet"))) {
    pendingUploadReports.add("overview_batch");
  }
  const needed = view === "overview" ? Array.from(pendingUploadReports) : [kinds[view]];
  if (!needed.some(k => pendingUploadReports.has(k))) return false;
  const loaders = {
    tax: () => loadTax(true),
    settlement: () => loadSettlements(true),
    income: () => loadIncomeList(true),
    wallet: () => loadWalletList(true),
    overview_batch: () => (typeof loadOverviewBatch === "function" ? loadOverviewBatch(true) : undefined),
  };
  (async () => {
    let needOverviewBatch = false;
    for (const kind of needed) {
      if (kind === "overview_batch") {
        needOverviewBatch = true;
        continue;
      }
      if (view === "overview" && !uq("v-overview")?.classList.contains("on")) break;
      if (!pendingUploadReports.delete(kind)) continue;
      if (kind === "income" || kind === "wallet") needOverviewBatch = true;
      const fn = loaders[kind];
      if (!fn) continue;
      try {
        if (await fn() === null) pendingUploadReports.add(kind);
      } catch (err) {
        pendingUploadReports.add(kind);
        console.warn("上傳後更新報表失敗", err);
      }
    }
    if (view === "overview" && needOverviewBatch && typeof loadOverviewBatch === "function") {
      if (!uq("v-overview")?.classList.contains("on")) return;
      if (!pendingUploadReports.delete("overview_batch")) return;
      try {
        if (await loadOverviewBatch(true) === null) pendingUploadReports.add("overview_batch");
      } catch (err) {
        pendingUploadReports.add("overview_batch");
        console.warn("上傳後更新總覽 KPI 失敗", err);
      }
    }
  })();
  return true;
}

async function analyze() {
  if (upQ.busy) return;
  const localValid = localFolderSession ? Number(localFolderSession.total_files || 0) : 0;
  const localInvalid = localFolderSession ? Number(localFolderSession.invalid_count || 0) : 0;
  const isLocal = Boolean(localFolderSession && (localValid > 0 || localInvalid > 0));
  if (!isLocal && !upFiles.length && !upScanFailures.length) {
    toast("請先選檔案", true);
    return;
  }

  upLock(true);
  uploadCancelRequested = false;
  activeUploadBatchId = "";
  upQ.fold = true;
  upRenderPage();
  if (uq("upDone")) uq("upDone").style.display = "none";
  if (uq("upPreview")) uq("upPreview").style.display = "block";
  if (uq("btnCancelUpload")) {
    uq("btnCancelUpload").hidden = false;
    uq("btnCancelUpload").disabled = false;
  }
  if (uq("btnGoUploadHistory")) uq("btnGoUploadHistory").hidden = true;
  setStep(2);

  const log = new BoundedUploadLog(MAX_UPLOAD_LOG_LINES);
  const btnA = uq("btnAnalyze");
  if (btnA) { btnA.disabled = true; btnA.textContent = "分段處理中…"; }
  let finalBatch = null;
  let sealFailureText = "";
  let analyzeFailed = false;
  const affectedReports = new Set();
  const resultIcon = st => st === "success" ? '<span class="ok">✓</span>'
    : (st === "duplicate" ? '<span class="warn">＝</span>'
      : ((st === "needs_review" || st === "skipped") ? '<span class="warn">⚠</span>' : '<span class="err">✗</span>'));

  try {
    if (isLocal) {
      const sess = localFolderSession;
      log.push(`<span class="dim">$ 建立本機資料夾持久批次（${esc(sess.root_name)}，有效 ${upNum(localValid)} 份、掃描失敗 ${upNum(localInvalid)} 份，每段 ${UPLOAD_SEG_SIZE} 檔）</span>`);
      showUploadLog("upPre", log.snapshot());
      setUpProg(3, `正在分段註冊 ${upNum(localValid + localInvalid)} 份檔案至 PostgreSQL…`);

      const created = await api("/api/upload-batches/create", "POST", {
        session_id: sess.session_id,
        segment_size: UPLOAD_SEG_SIZE,
      });
      if (!created.ok) throw new Error(created.error || "建立上傳批次失敗");
      finalBatch = created.batch;
      activeUploadBatchId = finalBatch.batch_id;
      renderBatchSummaryCards(finalBatch);
      if (uq("upPrevSub")) uq("upPrevSub").textContent = `批次 ${activeUploadBatchId} · 處理中`;

      let segNo = 0;
      let hasMore = true;
      let afterSeq = 0;
      while (hasMore && !uploadCancelRequested) {
        segNo++;
        const doneBefore = finalBatch.done_count || 0;
        const totalKnown = Math.max(1, Number(finalBatch.total_files || finalBatch.expected_total || 1));
        const pct = Math.min(96, 5 + (doneBefore / totalKnown) * 90);
        setUpProg(pct, `正在處理第 ${segNo} 段（已完成 ${upNum(doneBefore)} / ${upNum(totalKnown)} 份）…`);
        const segRes = await api("/api/upload-batches/process-local-segment", "POST", {
          batch_id: activeUploadBatchId,
          session_id: sess.session_id,
          segment_size: UPLOAD_SEG_SIZE,
          after_seq: afterSeq,
        });
        if (!segRes.ok) throw new Error(segRes.error || "分段處理失敗");
        finalBatch = segRes.batch || finalBatch;
        hasMore = Boolean(segRes.has_more);
        afterSeq = Number(segRes.next_after_seq || afterSeq);
        renderBatchSummaryCards(finalBatch);
        for (const it of (segRes.results || [])) {
          noteUploadReport(affectedReports, it.relative_path, it.report_kind);
          log.push(`  ${resultIcon(it.status)} ${esc(it.relative_path)}　<span class="dim">${esc(it.message || "")}</span>`);
        }
        showUploadLog("upPre", log.snapshot());
      }
      if (uploadCancelRequested) {
        const canc = await api("/api/upload-batches/cancel", "POST", { batch_id: activeUploadBatchId });
        if (canc.ok && canc.batch) finalBatch = canc.batch;
        log.push('<span class="warn">! 使用者已主動中斷，未完成檔案已保存於「上傳歷史」可供後續恢復重試。</span>');
      }
    } else {
      // 拖放／遠端入口：預期數計入掃描失敗；掃描失敗先分段登記，再逐段註冊有效檔（確認成功才移除來源）
      const totalValid = upFiles.length;
      const totalScan = upScanFailures.length;
      const totalInitial = totalValid + totalScan;
      const firstPath = upFiles.length
        ? normalizeUploadRelPath(upPath.get(upFiles[0]) || upFiles[0].webkitRelativePath || upFiles[0].name, upFiles[0].name)
        : upScanFailures[0].relative_path;
      const sourceLabel = firstPath.includes("/") ? firstPath.split("/")[0] : firstPath;

      log.push(`<span class="dim">$ 建立持久上傳批次（${upSourceMode === "drag_drop" ? "拖放" : "瀏覽器上傳"}，有效 ${upNum(totalValid)} 份、掃描失敗 ${upNum(totalScan)} 份，每段 ${UPLOAD_SEG_SIZE} 檔，併發 ${UPLOAD_CLIENT_CONCURRENCY}）</span>`);
      showUploadLog("upPre", log.snapshot());
      setUpProg(3, `正在建立批次紀錄…`);

      const created = await api("/api/upload-batches/create", "POST", {
        source_mode: upSourceMode,
        source_label: sourceLabel,
        segment_size: UPLOAD_SEG_SIZE,
        expected_total: totalInitial,
      });
      if (!created.ok) throw new Error(created.error || "建立上傳批次失敗");
      finalBatch = created.batch;
      activeUploadBatchId = finalBatch.batch_id;
      if (uq("upPrevSub")) uq("upPrevSub").textContent = `批次 ${activeUploadBatchId} · 處理中`;

      // 先登記可辨識的掃描失敗（無內容可上送，安全名稱/原因永久留歷史）
      const scanList = upScanFailures;
      let registeredScanCount = 0;
      let allRegistered = true;
      for (let off = 0; off < scanList.length; off += UPLOAD_SEG_SIZE) {
        if (uploadCancelRequested) {
          allRegistered = false;
          break;
        }
        const chunk = scanList.slice(off, off + UPLOAD_SEG_SIZE);
        const sreg = await api("/api/upload-batches/register-segment", "POST", {
          batch_id: activeUploadBatchId,
          items: chunk.map(sf => ({
            relative_path: sf.relative_path,
            file_name: sf.file_name,
            file_size: sf.file_size,
            file_mtime_ms: sf.file_mtime_ms,
            file_fingerprint: `${sf.file_size}:${sf.file_mtime_ms}`,
            report_kind: detectKind(sf.file_name),
            status: "failed",
            stage: "scanning",
            error_message: sf.reason || "掃描失敗",
          })),
        });
        if (!sreg.ok) throw new Error(sreg.error || "登記掃描失敗清單失敗");
        finalBatch = sreg.batch || finalBatch;
        const regByRel = new Map((sreg.registered || []).filter(x => x && x.item_id).map(x => [x.relative_path, x]));
        for (const [i, sf] of chunk.entries()) {
          const hit = regByRel.get(sf.relative_path);
          if (!hit) {
            allRegistered = false;
            log.push(`  <span class="err">✗</span> ${esc(sf.relative_path)}　<span class="err">登記掃描失敗項目失敗（未取得 item，保留來源待重新核對）</span>`);
            continue;
          }
          scanList[off + i] = null;
          registeredScanCount++;
          log.push(`  <span class="err">✗</span> ${esc(sf.relative_path)}　<span class="dim">掃描失敗：${esc(sf.reason || "")}</span>`);
        }
        if (uploadCancelRequested) {
          allRegistered = false;
          break;
        }
      }
      upScanFailures = scanList.filter(Boolean);

      let processedTotal = registeredScanCount;
      const totalSegs = Math.ceil(totalValid / UPLOAD_SEG_SIZE);
      let registeredAll = allRegistered;
      for (let segIdx = 0; segIdx < totalSegs; segIdx++) {
        // 中斷上傳立即停止：送出 register-segment 前先檢查取消旗標，未登記段落原序留待「上傳歷史」重核補列
        if (uploadCancelRequested) {
          registeredAll = false;
          break;
        }
        // 已登記的槽位原地釋放，最後只壓縮一次，避免每 200 檔重掃整份佇列。
        const offset = segIdx * UPLOAD_SEG_SIZE;
        const segFiles = upFiles.slice(offset, offset + UPLOAD_SEG_SIZE);
        if (!segFiles.length) break;
        const segMeta = segFiles.map(f => {
          const rel = normalizeUploadRelPath(upPath.get(f) || f.webkitRelativePath || f.name, f.name);
          return {
            relative_path: rel,
            file_name: f.name,
            file_size: Number(f.size || 0),
            file_mtime_ms: Number(f.lastModified || 0),
            file_fingerprint: `${Number(f.size || 0)}:${Number(f.lastModified || 0)}`,
            report_kind: detectKind(f.name),
          };
        });
        let reg;
        try {
          reg = await api("/api/upload-batches/register-segment", "POST", {
            batch_id: activeUploadBatchId,
            items: segMeta,
          });
        } catch (err) {
          registeredAll = false;
          throw new Error((err && err.message) || "註冊分段清單失敗");
        }
        if (!reg.ok) {
          registeredAll = false;
          throw new Error(reg.error || "註冊分段清單失敗");
        }
        finalBatch = reg.batch || finalBatch;
        renderBatchSummaryCards(finalBatch);

        const idByRel = new Map();
        for (const x of (reg.registered || [])) {
          if (x && x.item_id) idByRel.set(x.relative_path, x.item_id);
        }
        // 只有已取得對應 item 的來源才可移除參照；缺漏者保留待重新核對，且不可封存
        const readyFiles = [];
        const readyMeta = [];
        const missingFiles = [];
        segFiles.forEach((f, i) => {
          if (idByRel.has(segMeta[i].relative_path)) {
            upFiles[offset + i] = null;
            readyFiles.push(f);
            readyMeta.push(segMeta[i]);
          } else {
            missingFiles.push(segMeta[i].relative_path);
          }
        });
        if (missingFiles.length) {
          registeredAll = false;
          log.push(`  <span class="err">✗ 有 ${upNum(missingFiles.length)} 份未取得對應 item，保留待重新核對：${esc(missingFiles.slice(0, 5).join("、"))}</span>`);
        }
        // register-segment 飛行期間若使用者按下取消，立即中止不續送後續段落
        if (uploadCancelRequested) {
          registeredAll = false;
          break;
        }
        if (!readyFiles.length) continue;

        const slots = readyFiles.map((f, i) => ({
          file: f,
          rel: readyMeta[i].relative_path,
          itemId: idByRel.get(readyMeta[i].relative_path) || "",
          attempted: false,
        }));

        try {
          await runWithConcurrency(slots, UPLOAD_CLIENT_CONCURRENCY, async slot => {
            slot.attempted = true;
            if (uploadCancelRequested || !slot.itemId || !slot.file) return;
            try {
              const b64 = await fileToBase64(slot.file);
              const res = await api("/api/upload-batches/process-item", "POST", {
                batch_id: activeUploadBatchId,
                item_id: slot.itemId,
                data: b64,
                file_size: Number(slot.file.size || 0),
                file_mtime_ms: Number(slot.file.lastModified || 0),
              });
              noteUploadReport(affectedReports, slot.rel, res && res.report_kind);
              if (res.batch) finalBatch = res.batch;
              const st = res.status || (res.ok ? "success" : "failed");
              log.push(`  ${resultIcon(st)} ${esc(slot.rel)}　<span class="dim">${esc(res.message || res.error || "")}</span>`);
            } catch (err) {
              noteUploadReport(affectedReports, slot.rel);
              log.push(`  <span class="err">✗</span> ${esc(slot.rel)}　<span class="err">${esc(err.message || "上傳請求失敗")}</span>`);
            } finally {
              slot.file = null;
              processedTotal++;
              const pct = Math.min(96, 5 + (processedTotal / Math.max(1, totalInitial)) * 90);
              setUpProg(pct, `分段 ${segIdx + 1}/${totalSegs} · 已處理 ${upNum(processedTotal)} / ${upNum(totalInitial)} 份`);
            }
          }, () => uploadCancelRequested);
        } finally {
          for (let i = 0; i < slots.length; i++) slots[i].file = null;
          segFiles.length = 0;
        }
        renderBatchSummaryCards(finalBatch);
        showUploadLog("upPre", log.snapshot());
        if (uploadCancelRequested) {
          registeredAll = false;
          break;
        }
        if (missingFiles.length) break;
      }

      upFiles = upFiles.filter(Boolean);
      const unregisteredLeft = upFiles.length + upScanFailures.length;
      let sealErr = "";
      if (!uploadCancelRequested && registeredAll && !unregisteredLeft) {
        try {
          const sealed = await api("/api/upload-batches/seal", "POST", {
            batch_id: activeUploadBatchId,
            expected_total: totalInitial,
          });
          if (!sealed.ok) throw new Error(sealed.error || "封存清單失敗");
          if (sealed.batch) finalBatch = sealed.batch;
        } catch (e) {
          sealErr = String((e && e.message) || "封存清單失敗");
          log.push(`<span class="err">✗ 清單封存失敗：${esc(sealErr)}（歷史已保留，可重新選取來源核對補封存）</span>`);
        }
      } else {
        registeredAll = false;
        if (uploadCancelRequested) {
          if (unregisteredLeft) {
            log.push(`<span class="warn">! 已立即停止後續分段登記，批次維持未封存；尚餘 ${upNum(unregisteredLeft)} 份未登記檔案已原序保留於待上傳清單，可稍後至「上傳歷史」重新核對補列。</span>`);
          } else {
            log.push('<span class="warn">! 使用者已主動中斷，未完成檔案已保存於「上傳歷史」可供後續恢復重試。</span>');
          }
        } else if (unregisteredLeft) {
          log.push(`<span class="err">✗ 尚有未對應 item 的來源 ${upNum(unregisteredLeft)} 項，已保留待重新核對且不封存。</span>`);
        }
      }
      if (sealErr) {
        sealFailureText = sealErr;
        log.push(`<span class="warn">! 封存未完成，批次狀態不可視為全部完成；請至「上傳歷史」重新核對後補封存。</span>`);
      }
      const finPath = uploadCancelRequested ? "/api/upload-batches/cancel" : "/api/upload-batches/finalize";
      const fin = await api(finPath, "POST", { batch_id: activeUploadBatchId });
      if (fin.ok && fin.batch) finalBatch = fin.batch;
    }

    renderBatchSummaryCards(finalBatch);
    const stInfo = formatUploadBatchStatus(finalBatch);
    const unregisteredCount = Math.max(
      Number(finalBatch.unregistered_count || 0),
      isLocal ? 0 : (upFiles.length + upScanFailures.length),
    );
    const incompleteCount = Number(finalBatch.interrupted_count || 0) + Number(finalBatch.pending_count || 0) + unregisteredCount;
    const immediateStoppedUnreg = Boolean(uploadCancelRequested && !isLocal && unregisteredCount > 0);
    if (uq("upPrevSub")) {
      uq("upPrevSub").textContent = immediateStoppedUnreg
        ? `批次 ${activeUploadBatchId} · 已立即停止並取消（尚餘 ${upNum(unregisteredCount)} 份未登記）`
        : `批次 ${activeUploadBatchId} · ${stInfo.label}`;
    }
    setStep(3);
    if (immediateStoppedUnreg) {
      setUpProg(100, `已立即停止並取消上傳，尚餘 ${upNum(unregisteredCount)} 份未登記檔案，請至「上傳歷史」重核補列（成功 ${upNum(finalBatch.success_count)}、重複 ${upNum(finalBatch.duplicate_count)}、待核對 ${upNum(finalBatch.review_count || 0)}、失敗 ${upNum(finalBatch.failed_count)}、未完成 ${upNum(incompleteCount)}）`);
    } else {
      setUpProg(100, `${stInfo.label}（成功 ${upNum(finalBatch.success_count)}、重複 ${upNum(finalBatch.duplicate_count)}、待核對 ${upNum(finalBatch.review_count || 0)}、失敗 ${upNum(finalBatch.failed_count)}、未完成 ${upNum(incompleteCount)}）`);
    }

    log.push("");
    if (stInfo.isCleanSuccess && !uploadCancelRequested && unregisteredCount === 0) {
      log.push(`<span class="ok">✓ 批次全部完成：成功 ${upNum(finalBatch.success_count)} 份，重複略過 ${upNum(finalBatch.duplicate_count)} 份。</span>`);
      toast(`上傳完成：成功 ${upNum(finalBatch.success_count)} 份`);
    } else if (immediateStoppedUnreg) {
      const stopMsg = `已立即停止並取消上傳，尚餘 ${upNum(unregisteredCount)} 份未登記檔案，可稍後至「上傳歷史」重新核對補列`;
      log.push(`<span class="warn">! ${esc(stopMsg)}</span>`);
      toast(stopMsg, true);
    } else {
      log.push(`<span class="${stInfo.tag === "r" ? "err" : "warn"}">! ${esc(stInfo.label)} — 請點擊「查看上傳歷史」檢視脫敏錯誤、匯出失敗清單 Excel 或僅重試失敗項目。</span>`);
      if (sealFailureText) {
        log.push(`<span class="err">✗ 封存失敗：${esc(sealFailureText)}（可於上傳歷史重新核對後只補封存）</span>`);
      }
      toast(stInfo.label + (sealFailureText ? `（封存失敗：${sealFailureText}）` : ""), true);
    }
    showUploadLog("upPre", log.snapshot());
    if (uq("btnGoUploadHistory")) uq("btnGoUploadHistory").hidden = false;
  } catch (e) {
    analyzeFailed = true;
    // 斷線或登記失敗時，只保留未收到 item_id 的來源，順序不變。
    upFiles = upFiles.filter(Boolean);
    upScanFailures = upScanFailures.filter(Boolean);
    log.push(`  <span class="err">✗ 批次處理異常：${esc(e.message || "未知錯誤")}</span>`);
    showUploadLog("upPre", log.snapshot());
    if (activeUploadBatchId) {
      try {
        const fin = await api("/api/upload-batches/finalize", "POST", { batch_id: activeUploadBatchId });
        if (fin.ok && fin.batch) {
          finalBatch = fin.batch;
          renderBatchSummaryCards(finalBatch);
        }
      } catch (_) {}
      if (uq("btnGoUploadHistory")) uq("btnGoUploadHistory").hidden = false;
    }
    setUpProg(100, "批次處理發生錯誤，請至「上傳歷史」查看並重試");
    toast("上傳處理失敗：" + (e.message || "未知錯誤"), true);
  } finally {
    if (localFolderSession) {
      const sid = localFolderSession.session_id;
      localFolderSession = null;
      try { await api("/api/upload-folder/close", "POST", { session_id: sid }); } catch (_) {}
    }
    if (uq("btnCancelUpload")) uq("btnCancelUpload").hidden = true;
    upResetView();
    renderUpFiles();
    upLock(false);
    if (activeUploadBatchId && affectedReports.size) refreshAffectedPagesAfterUpload(affectedReports);
    if (uploadCancelRequested && !isLocal && !analyzeFailed && activeUploadBatchId && (upFiles.length + upScanFailures.length) > 0) {
      upMessage(`已立即停止並取消批次 ${activeUploadBatchId}，尚餘 ${upNum(upFiles.length + upScanFailures.length)} 份未登記檔案已保留於待上傳清單，可稍後至「上傳歷史」重新核對補列。`);
    } else if (analyzeFailed && !activeUploadBatchId) {
      upMessage(
        uploadCancelRequested
          ? "已取消上傳（批次尚未建立），待上傳檔案已原序保留於清單。"
          : "批次建立失敗，待上傳檔案已原序保留於清單，請稍後重試。"
      );
    } else if (finalBatch && finalBatch.has_issues) {
      if (Number(finalBatch.retryable_count || 0) === 0 && finalBatch.manifest_sealed === false) {
        upMessage(`批次 ${finalBatch.batch_id} 清單尚未封存，請至「上傳歷史」核對後補封存。`);
      } else {
        upMessage(`批次 ${finalBatch.batch_id} 尚有 ${upNum(finalBatch.retryable_count)} 份待重試檔案，已完整保留於「上傳歷史」。`);
      }
    }
  }
}

/* ---------- 事件綁定（防禦式檢查，供瀏覽器與 Node.js 測試共用） ---------- */
if (uq("upQPager")) uq("upQPager").onclick = e => {
  const btn = e.target.closest("[data-move]");
  if (btn) { upQ.page += Number(btn.dataset.move); upRenderPage(); }
};
if (uq("upQTabs")) uq("upQTabs").onclick = e => {
  const btn = e.target.closest("[data-qkind]");
  if (btn) { upQ.kind = btn.dataset.qkind; upFilter(); }
};
if (uq("upQFolder") && uq("upQSearch")) uq("upQFolder").onchange = uq("upQSearch").oninput = () => upFilter();
if (uq("upQReset")) uq("upQReset").onclick = () => { upResetView(); upFilter(); };
if (uq("upQToggle")) uq("upQToggle").onclick = () => { upQ.fold = !upQ.fold; upRenderPage(); };
if (uq("upFiles")) uq("upFiles").onclick = e => {
  const btn = e.target.closest("[data-rm]");
  if (!btn || upQ.busy || localFolderSession) return;
  const top = uq("upFiles").scrollTop;
  upFiles.splice(Number(btn.dataset.rm), 1);
  renderUpFiles();
  uq("upFiles").scrollTop = top;
};
if (uq("upQRmFiltered")) uq("upQRmFiltered").onclick = async () => {
  if (upQ.busy || localFolderSession || !upQ.matched.length) return;
  const ids = new Set(upQ.matched.filter(r => !r.scanFailed).map(r => r.index));
  if (!ids.size) return;
  const ok = await uiConfirm({
    title: "移除待上傳檔案",
    msg: "從待上傳清單移除符合篩選的 " + upNum(ids.size) + " 份檔案（包含其他頁）？\n原始檔案會保留。",
    okText: "確認移除",
    danger: true,
    icon: "🗑",
  });
  if (!ok) return;
  upFiles = upFiles.filter((_, i) => !ids.has(i));
  upResetView();
  renderUpFiles();
};

const z = uq("upZone");
if (z) {
  z.onclick = e => {
    if (upQ.busy || e.target.closest("input,button")) return;
    uq("upInput")?.click();
  };
  z.ondragover = e => { e.preventDefault(); z.classList.add("drag"); };
  z.ondragleave = e => { if (!z.contains(e.relatedTarget)) z.classList.remove("drag"); };
  z.ondrop = e => {
    e.preventDefault();
    z.classList.remove("drag");
    if (upQ.busy) return;
    const files = [], entries = [];
    for (const item of Array.from(e.dataTransfer?.items || [])) {
      if (item.kind !== "file") continue;
      const entry = item.webkitGetAsEntry?.();
      if (entry) entries.push(entry);
      else { const f = item.getAsFile(); if (f) files.push(f); }
    }
    if (!entries.length && !files.length) return addFiles(Array.from(e.dataTransfer?.files || []), [], "drag_drop");
    addFiles(files, entries, "drag_drop");
  };
}
if (uq("btnPickFiles")) uq("btnPickFiles").onclick = () => uq("upInput")?.click();
if (uq("btnPickFolder")) uq("btnPickFolder").onclick = async () => {
  if (upQ.busy) return;
  if (!SERVER_LOCAL_DESKTOP) {
    uq("upFolderInput")?.click();
    return;
  }
  const old = uq("upScanMsg")?.textContent || "";
  upLock(true);
  upMessage("請在 Windows 視窗選擇報表資料夾…");
  try {
    const result = await api("/api/pick-report-folder", "POST", {});
    if (!result.ok) throw new Error(result.error === "not found" ? "請重新啟動工作台服務，再選擇資料夾。" : result.error);
    if (result.cancelled) { upMessage(old); return; }
    if (localFolderSession) {
      try { await api("/api/upload-folder/close", "POST", { session_id: localFolderSession.session_id }); } catch (_) {}
    }
    upFiles = [];
    upScanFailures = [];
    upSourceMode = "local_folder";
    localFolderSession = {
      session_id: result.session_id,
      root_name: result.root_name || "報表資料夾",
      total_files: Number(result.total_files || 0),
      invalid_count: Number(result.invalid_count || 0),
      total_bytes: Number(result.total_bytes || 0),
      preview_items: result.preview_items || [],
      skipped_summary: result.skipped_summary || {},
    };
    const sk = result.skipped_summary || {};
    const info = [`已掃描「${localFolderSession.root_name}」共 ${upNum(localFolderSession.total_files)} 份有效報表`];
    if (sk.ignored) info.push(`略過其他格式 ${upNum(sk.ignored)} 份`);
    if (localFolderSession.invalid_count || sk.invalid) info.push(`掃描失敗 ${upNum(localFolderSession.invalid_count || sk.invalid)} 份（將列入上傳歷史）`);
    if (sk.unreadable) info.push(`無法讀取 ${upNum(sk.unreadable)} 項`);
    upMessage(info.join(" · "));
    upSkipped((result.skipped_sample || []).map(x => `<span class="warn">${esc(x.reason)}</span>　${esc(x.relative_path)}`));
    upResetView();
    renderUpFiles();
    setStep(1);
    if (uq("upPreview")) uq("upPreview").style.display = "none";
    if (uq("upDone")) uq("upDone").style.display = "none";
  } catch (e) {
    upMessage(e.message || "無法選取，請直接拖入資料夾。");
  } finally {
    upLock(false);
  }
};
if (uq("upInput")) uq("upInput").onchange = e => {
  const files = Array.from(e.target.files || []);
  e.target.value = "";
  if (files.length) addFiles(files, [], "remote_http");
};
if (uq("upFolderInput")) uq("upFolderInput").onchange = e => {
  const files = Array.from(e.target.files || []);
  e.target.value = "";
  if (files.length) addFiles(files, [], "remote_http");
};
if (uq("btnCancelUpload")) uq("btnCancelUpload").onclick = () => {
  uploadCancelRequested = true;
  uq("btnCancelUpload").disabled = true;
  upMessage("已要求中斷，正在立即停止後續分段登記並等待當前檔案安全結束…");
};
if (uq("btnGoUploadHistory")) uq("btnGoUploadHistory").onclick = () => {
  go("upload-history");
  if (activeUploadBatchId && typeof openUploadBatchDetail === "function") {
    openUploadBatchDetail(activeUploadBatchId, false);
  }
};
if (uq("btnAnalyze")) uq("btnAnalyze").onclick = analyze;
if (uq("btnClear")) uq("btnClear").onclick = async () => {
  if (upQ.busy) return;
  if (localFolderSession) {
    try { await api("/api/upload-folder/close", "POST", { session_id: localFolderSession.session_id }); } catch (_) {}
    localFolderSession = null;
  }
  upFiles = [];
  upScanFailures = [];
  renderUpFiles();
  if (uq("upPreview")) uq("upPreview").style.display = "none";
  if (uq("upDone")) uq("upDone").style.display = "none";
  setStep(1);
};
if (uq("btnAgain")) uq("btnAgain").onclick = () => uq("btnClear")?.click();

/* 跳到上傳頁並預選報表類型 */
const UP_HINT = { settlement: "選 .pdf 對帳單", tax: "選 .pdf 稅單", wallet: "選 .xlsx 錢包報表", income: "選 .xlsx 進帳報表" };
function selectKind(k) {
  const card = document.querySelector(`#v-upload .up-type[data-kind="${k}"]`);
  if (!card) return;
  const wasOn = card.classList.contains("on");
  document.querySelectorAll("#v-upload .up-type").forEach(x => x.classList.remove("on"));
  const el = document.querySelector("#v-upload .uz-s");
  if (wasOn) {
    if (el) el.textContent = "自動掃描子資料夾，支援 PDF 對帳單、稅單及 Excel 錢包、進帳報表。每份上限 20 MB。";
    return;
  }
  card.classList.add("on");
  const hint = UP_HINT[k] || "";
  if (el) el.textContent = hint + "（仍可混選檔案或拖入整個資料夾，包含子資料夾）";
}
document.querySelectorAll("#v-upload .up-type[data-kind]").forEach(c => { c.onclick = () => selectKind(c.dataset.kind); });
function goUpload(kind) {
  go("upload");
  if (kind) selectKind(kind);
}

/* ---------- 對帳單頁事件 ---------- */
["stlQ", "stlYm"].forEach(id => {
  const el = document.getElementById(id);
  if (el) el.oninput = () => typeof renderStl === "function" && renderStl();
});
if (document.getElementById("stlReset")) document.getElementById("stlReset").onclick = () => {
  document.getElementById("stlQ").value = "";
  document.getElementById("stlYm").value = "";
  if (typeof renderStl === "function") renderStl();
};
if (document.getElementById("stlSort")) document.getElementById("stlSort").onclick = e => {
  stlSort = stlSort === "no" ? "amt" : "no";
  e.target.textContent = stlSort === "no" ? "改依金額排序" : "改依單號排序";
  if (typeof renderStl === "function") renderStl();
};
["stdQ", "stdTypeSel", "stdYm", "stdFile"].forEach(id => {
  const el = document.getElementById(id);
  if (el) el.oninput = () => typeof renderStd === "function" && renderStd();
});
if (document.getElementById("stdReset")) document.getElementById("stdReset").onclick = () => {
  ["stdQ", "stdTypeSel", "stdYm", "stdFile"].forEach(id => (document.getElementById(id).value = ""));
  if (typeof renderStd === "function") renderStd();
};
