#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大量報表批次上傳引擎：分段清單、有限併發背壓、單程解析、單檔原子入帳、重試核對與失敗匯出。"""
from __future__ import annotations

import base64
from collections import OrderedDict
import hashlib
import hmac
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time

import openpyxl

import field_validate as FV
import income_sheets as IS
import pdf_coord as PC
import coord_profiles as CPF
import pg_db as DB
import tax_parse
import v3_build_wallet_report as WR
import v3_common as V
import v3_import_income as II
from wb_cache import _cache_clear, _cache_get, _cache_put, _cache_version
import wb_core as C
import wb_tax_review as TR
from xlsx_summary import pick as xs_pick, read_meta, read_text_meta, AMOUNT_MAP

# 每次後端啟動產生唯一執行實例 ID，供跨重啟自動偵測殘留 running 批次並安全轉為 interrupted
SERVER_RUN_ID = "run_" + secrets.token_hex(8)

# 有限併發與背壓控制參數
UPLOAD_DEFAULT_SEGMENT_SIZE = 200
UPLOAD_MAX_SEGMENT_SIZE = 500
UPLOAD_MAX_CONCURRENCY = max(1, min(8, int(os.environ.get("SHOPEE_UPLOAD_CONCURRENCY", "4") or 4)))
UPLOAD_MAX_ACTIVE_SEGMENTS = 4
UPLOAD_ALLOW_EXTS = (".pdf", ".xlsx", ".xls")

_SEGMENT_SEMAPHORE = threading.BoundedSemaphore(UPLOAD_MAX_ACTIVE_SEGMENTS)
_ITEM_SEMAPHORE = threading.BoundedSemaphore(UPLOAD_MAX_CONCURRENCY)
_TAX_WRITE_LOCK = threading.Lock()
_WALLET_WRITE_LOCK = threading.Lock()

# 本機資料夾會話與限時分段授權鍵（無 50,000 鍵硬上限，活躍段自動續期，段末即刻釋放）
_SESSION_IDLE_TTL = 2 * 3600
_LEASE_TTL = 1800
_MAX_SESSIONS = 16

_LINK_REPARSE_TAGS = {
    getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
    getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
}

_SENSITIVE_URL_RE = re.compile(r"(postgres(?:ql)?|https?)://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE)
_SENSITIVE_KV_RE = re.compile(r"(?i)\b(password|passwd|pwd|secret|token|authorization|api[_-]?key)\s*[:=]\s*(['\"]?)[^\s,'\";]+\2")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\r\n]*")
_POSIX_PATH_RE = re.compile(r"(?<!\w)/(?:Users|home|var|tmp|etc|opt|root|mnt|srv|volume\d+)/[^\s'\"<>]+")
_FORMULA_LEAD_CHARS = ("=", "+", "-", "@", "\t", "\r")


class SourceMismatchError(ValueError):
    """重試來源與原紀錄不符（大小／SHA 未經確認）：不得更新來源基準。"""

    def __init__(self, message, code="ERR_SOURCE_CHANGED"):
        super().__init__(message)
        self.code = code


def normalize_relative_path(raw_path, fallback_name=""):
    """正規化相對路徑，保留多層子資料夾辨識度並徹底阻擋路徑穿越與非法字元。"""
    raw = str(raw_path or "").strip() or str(fallback_name or "").strip()
    if not raw:
        raise ValueError("缺少檔案相對路徑")
    if "\x00" in raw:
        raise ValueError("路徑包含非法字元")
    s = raw.replace("\\", "/").strip()
    if re.match(r"^[A-Za-z]:", s):
        raise ValueError("不允許包含磁碟機絕對路徑")
    while s.startswith("/"):
        s = s[1:]
    parts = [p for p in s.split("/") if p]
    if not parts:
        raise ValueError("缺少有效檔案路徑")
    for seg in parts:
        if seg in (".", "..") or ".." in seg:
            raise ValueError("路徑不可包含上層目錄穿越片段")
        if any(ch in seg for ch in ':*?"<>|\x00\r\n'):
            raise ValueError("路徑包含非法字元")
    rel = "/".join(parts)
    if len(rel) > 1000:
        raise ValueError("相對路徑長度過長")
    return rel


def detect_report_kind_by_name(name):
    low = str(name or "").strip().lower()
    if low.endswith(".pdf"):
        if re.search(r"a[a-z]i[0-9a-z]{11}", low) or re.match(r"^(xdhsh|ydhtw)", low):
            return "tax"
        return "settlement"
    if any(k in low for k in ("錢包", "wallet", "transaction")):
        return "wallet"
    if any(k in low for k in ("進帳", "income", "營業額")):
        return "income"
    if low.endswith((".xlsx", ".xls")):
        return "xlsx"
    return "unknown"


def sanitize_error_message(err, max_len=300):
    """脫敏錯誤訊息：移除密碼／連線字串、Python traceback、暫存目錄與敏感本機絕對路徑，保留可讀業務原因。"""
    if err is None:
        return ""
    text = str(err)
    if "Traceback (most recent call last):" in text:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        # 僅保留最後一行具體異常訊息，不暴露堆疊行號與內部檔案路徑
        text = lines[-1] if lines else "處理過程發生未預期錯誤"
    else:
        text = " ".join(ln.strip() for ln in text.splitlines() if ln.strip())

    # Windows 例外訊息常把反斜線跳脫成雙反斜線（C:\\Users\\...），先正規化再遮罩
    text = text.replace("\\\\", "\\")
    text = re.sub(r"(?i)\bupitem_[A-Za-z0-9_]+[\\/]", "<暫存>/", text)
    text = re.sub(r"(?i)\batt_[A-Za-z0-9_]{6,}[\\/]", "<暫存>/", text)
    text = _SENSITIVE_URL_RE.sub(r"\1://<redacted>@", text)
    text = _SENSITIVE_KV_RE.sub(lambda m: f"{m.group(1)}=<redacted>", text)

    def _mask_win_path(m):
        p = m.group(0)
        bn = p.rsplit("\\", 1)[-1]
        return f"<本機路徑>/{bn}" if bn else "<本機路徑>"

    def _mask_posix_path(m):
        p = m.group(0)
        bn = p.rsplit("/", 1)[-1]
        return f"<本機路徑>/{bn}" if bn else "<本機路徑>"

    text = _WIN_PATH_RE.sub(_mask_win_path, text)
    text = _POSIX_PATH_RE.sub(_mask_posix_path, text)
    text = re.sub(r"(?i)\b(?:AppData|Users|Temp|ProgramData)\\[^\s'\"<>]+", lambda m: "<本機路徑>/" + m.group(0).rsplit("\\", 1)[-1], text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1] + "…"
    return text

def sanitize_excel_cell(val):
    """防範 Excel 公式注入（CSV/XLSX Formula Injection）：對前導 =/+/-/@/Tab/CR 加上安全單引號前綴。"""
    if val is None:
        return ""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val
    s = str(val)
    if not s:
        return ""
    stripped = s.lstrip(" ")
    if s[0] in _FORMULA_LEAD_CHARS or (stripped and stripped[0] in _FORMULA_LEAD_CHARS):
        return "'" + s
    return s


# 有界本機會話總量上限，避免同時多個十萬檔會話吃光記憶體
_MAX_TOTAL_SESSION_ENTRIES = 250_000


def _safe_display_name(name):
    """僅供歷史與錯誤顯示的安全檔名（去除路徑分隔、控制字元與連續點）。"""
    s = str(name or "")
    s = s.replace("\x00", "").replace("\\", "_").replace("/", "_")
    s = re.sub(r'[<>:"|?*]', "_", s)
    s = re.sub(r"[\r\n\t]", " ", s).strip()
    s = re.sub(r"\.{2,}", ".", s)
    if len(s) > 180:
        root, ext = os.path.splitext(s)
        s = root[:160] + "…" + ext[:16]
    return s or "未命名檔案"


def _safe_display_rel(rel):
    raw = str(rel or "").replace("\\", "/")
    parts = []
    for p in raw.split("/"):
        if not p or p in (".", ".."):
            continue
        parts.append(_safe_display_name(p))
    return "/".join(parts)[:900] or "未命名檔案"


# ==================== 本機資料夾會話與分段授權鍵（無 50,000 上限） ====================

class FolderSessionManager:
    """管理本機資料夾掃描會話與活躍分段限時授權鍵。

    - 支援 100,000+ 檔清單：僅存輕量相對路徑與 stat metadata，不預先產生十萬個 token；
    - 活躍分段續期：存取任一段即自動延長會話閒置期限，絕不因前段耗時久而讓後段過期；
    - 段末即刻回收：每段處理完於 finally 立即釋放當段 lease keys；
    - 計時清理過期授權／會話 + 總量上限（避免閒置記憶體長期佔用）；
    - 保留完整安全邊界：只允許授權根目錄內正規檔、阻擋 symlink/mount point/路徑穿越/副檔名與大小上限；
    - 被略過但屬報表格式的掃描錯誤（空檔、過大、壞名、無法讀取）完整記錄於 invalid_entries 供永久歷史。
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._sessions = OrderedDict()
        self._leases = {}
        self._janitor_started = False

    def _ensure_janitor(self):
        if self._janitor_started:
            return
        with self._lock:
            if self._janitor_started:
                return
            self._janitor_started = True
        t = threading.Thread(target=self._janitor_loop, name="upload-folder-janitor", daemon=True)
        t.start()

    def _janitor_loop(self):
        while True:
            time.sleep(60)
            try:
                with self._lock:
                    self._prune_expired_locked()
                    self._enforce_total_cap_locked(keep_sid=None)
            except Exception:
                pass

    def _prune_expired_locked(self):
        now = time.monotonic()
        for lid in [k for k, v in self._leases.items() if v["expires_at"] <= now]:
            self._leases.pop(lid, None)
        for sid in [k for k, v in self._sessions.items() if v["expires_at"] <= now]:
            self._sessions.pop(sid, None)
            for lid in [k for k, v in self._leases.items() if v["session_id"] == sid]:
                self._leases.pop(lid, None)

    def _total_entries_locked(self):
        return sum(len(v["entries"]) + len(v.get("invalid_entries") or ()) for v in self._sessions.values())

    def _drop_session_locked(self, sid):
        self._sessions.pop(sid, None)
        for lid in [k for k, v in self._leases.items() if v["session_id"] == sid]:
            self._leases.pop(lid, None)

    def _enforce_total_cap_locked(self, keep_sid=None):
        while len(self._sessions) > 1 and self._total_entries_locked() > _MAX_TOTAL_SESSION_ENTRIES:
            old_sid = next(iter(self._sessions))
            if old_sid == keep_sid:
                if len(self._sessions) <= 1:
                    break
                old_sid = next(k for k in self._sessions if k != keep_sid)
            self._drop_session_locked(old_sid)

    def create_session(self, folder_path):
        root = os.path.realpath(folder_path)
        if not os.path.isdir(root):
            raise ValueError("選取的資料夾不存在")
        base_name = os.path.basename(root) or "報表資料夾"
        entries = []
        invalid_entries = []
        skipped_summary = {"ignored": 0, "invalid": 0, "unreadable": 0}
        skipped_sample = []

        def _add_skip(rel, reason):
            if len(skipped_sample) < 200:
                skipped_sample.append({"relative_path": _safe_display_rel(rel), "reason": reason})

        def _add_invalid(rel, name, size, mtime_ns, reason):
            invalid_entries.append({
                "relative_path": _safe_display_rel(rel),
                "file_name": _safe_display_name(name),
                "file_size": int(size or 0),
                "file_mtime_ns": int(mtime_ns or 0),
                "file_mtime_ms": int(int(mtime_ns or 0) // 1_000_000),
                "reason": str(reason or "掃描失敗"),
            })

        def visit(parent, prefix):
            try:
                with os.scandir(parent) as stream:
                    children = sorted(stream, key=lambda e: e.name.casefold())
            except OSError:
                skipped_summary["unreadable"] += 1
                _add_skip(prefix, "無法讀取資料夾")
                _add_invalid(prefix, os.path.basename(prefix), 0, 0, "無法讀取資料夾")
                return
            for child in children:
                rel = f"{prefix}/{child.name}"
                try:
                    meta = child.stat(follow_symlinks=False)
                    if child.is_symlink() or getattr(meta, "st_reparse_tag", 0) in _LINK_REPARSE_TAGS:
                        skipped_summary["unreadable"] += 1
                        _add_skip(rel, "略過符號連結或掛載點")
                        _add_invalid(rel, child.name, 0, 0, "略過符號連結或掛載點")
                        continue
                    if stat.S_ISDIR(meta.st_mode):
                        visit(child.path, rel)
                        continue
                    if not stat.S_ISREG(meta.st_mode):
                        continue
                    low = child.name.lower()
                    if not low.endswith(UPLOAD_ALLOW_EXTS) or child.name.startswith(("~$", ".")):
                        skipped_summary["ignored"] += 1
                        _add_skip(rel, "其他格式或暫存檔")
                        continue
                    if not C._valid_upload_name(child.name) or meta.st_size <= 0 or meta.st_size > C.MAX_UPLOAD:
                        skipped_summary["invalid"] += 1
                        why = "空檔" if meta.st_size <= 0 else ("超過 20 MB" if meta.st_size > C.MAX_UPLOAD else "檔名含不支援字元")
                        _add_skip(rel, why)
                        _add_invalid(rel, child.name, meta.st_size, meta.st_mtime_ns, why)
                        continue
                    norm_rel = normalize_relative_path(rel, child.name)
                    inner_rel = os.path.relpath(child.path, root).replace("\\", "/")
                    entries.append({
                        "relative_path": norm_rel,
                        "inner_rel": inner_rel,
                        "file_name": child.name,
                        "file_size": int(meta.st_size),
                        "file_mtime_ns": int(meta.st_mtime_ns),
                        "file_mtime_ms": int(meta.st_mtime_ns // 1_000_000),
                        "file_fingerprint": f"{int(meta.st_size)}:{int(meta.st_mtime_ns // 1_000_000)}",
                        "report_kind": detect_report_kind_by_name(child.name),
                    })
                except (OSError, ValueError):
                    skipped_summary["unreadable"] += 1
                    _add_skip(rel, "無法讀取")
                    _add_invalid(rel, os.path.basename(rel), 0, 0, "無法讀取")

        visit(root, base_name)
        return self.create_session_from_entries(
            root, base_name, entries, skipped_summary, skipped_sample, invalid_entries=invalid_entries,
            _own_entries=True,
        )

    def create_session_from_entries(
        self, root_real, root_name, entries, skipped_summary=None, skipped_sample=None, invalid_entries=None,
        *, _own_entries=False,
    ):
        """建立資料夾會話（亦可供 10 萬筆輕量清單測試直接注入）。"""
        self._ensure_janitor()
        sid = "fs_" + secrets.token_urlsafe(18)
        now = time.monotonic()
        by_rel = {}
        ordered = []
        for e in entries:
            rel = normalize_relative_path(e["relative_path"], e.get("file_name") or "")
            if rel in by_rel:
                continue
            # 本機掃描產生的資料已由會話獨占，不再複製整批字典。外部輸入仍隔離。
            row = e if _own_entries else dict(e)
            row["relative_path"] = rel
            row.setdefault("file_name", os.path.basename(rel))
            row.setdefault("file_size", 0)
            row.setdefault("file_mtime_ms", 0)
            row.setdefault("file_fingerprint", f"{int(row.get('file_size') or 0)}:{int(row.get('file_mtime_ms') or 0)}")
            row.setdefault("report_kind", detect_report_kind_by_name(row["file_name"]))
            by_rel[rel] = row
            ordered.append(row)

        invalid_rows = []
        invalid_by_rel = {}
        seen_invalid = set()
        for inv in (invalid_entries or ()):
            base_rel = _safe_display_rel(inv.get("relative_path") or inv.get("file_name") or "未命名檔案")
            rel = base_rel
            n = 2
            while rel in seen_invalid:
                rel = f"{base_rel} ({n})"
                n += 1
            seen_invalid.add(rel)
            inv_row = {
                "relative_path": rel,
                "file_name": _safe_display_name(inv.get("file_name") or os.path.basename(rel)),
                "file_size": int(inv.get("file_size") or 0),
                "file_mtime_ms": int(inv.get("file_mtime_ms") or 0),
                "file_fingerprint": str(inv.get("file_fingerprint") or ""),
                "report_kind": detect_report_kind_by_name(inv.get("file_name") or base_rel),
                "reason": str(inv.get("reason") or "掃描失敗")[:200],
            }
            invalid_rows.append(inv_row)
            invalid_by_rel[rel] = inv_row

        session = {
            "session_id": sid,
            "root_real": os.path.realpath(root_real) if root_real else "",
            "root_name": str(root_name or "報表資料夾"),
            "entries": ordered,
            "by_rel": by_rel,
            "invalid_entries": invalid_rows,
            "invalid_by_rel": invalid_by_rel,
            "skipped_summary": skipped_summary or {"ignored": 0, "invalid": 0, "unreadable": 0},
            "skipped_sample": skipped_sample or [],
            "created_at": now,
            "expires_at": now + _SESSION_IDLE_TTL,
        }
        with self._lock:
            self._prune_expired_locked()
            while len(self._sessions) >= _MAX_SESSIONS:
                old_sid = next(iter(self._sessions))
                self._drop_session_locked(old_sid)
            self._sessions[sid] = session
            self._enforce_total_cap_locked(keep_sid=sid)
        return {
            "ok": True,
            "session_id": sid,
            "root_name": session["root_name"],
            "total_files": len(ordered),
            "invalid_count": len(invalid_rows),
            "total_bytes": sum(int(x.get("file_size") or 0) for x in ordered),
            "skipped_summary": session["skipped_summary"],
            "skipped_sample": session["skipped_sample"],
        }

    def get_session(self, session_id):
        sid = str(session_id or "").strip()
        with self._lock:
            self._prune_expired_locked()
            sess = self._sessions.get(sid)
            if not sess:
                return None
            sess["expires_at"] = time.monotonic() + _SESSION_IDLE_TTL
            self._sessions.move_to_end(sid)
            return sess

    def get_entry(self, session_id, rel_path):
        sess = self.get_session(session_id)
        if not sess:
            return None
        try:
            rel = normalize_relative_path(rel_path)
        except ValueError:
            return None
        ent = sess["by_rel"].get(rel)
        return dict(ent) if ent else None

    def get_invalid_entry(self, session_id, rel_path):
        sess = self.get_session(session_id)
        if not sess:
            return None
        try:
            rel = normalize_relative_path(rel_path)
        except ValueError:
            rel = str(rel_path or "").strip()
        by_rel = sess.get("invalid_by_rel")
        if isinstance(by_rel, dict):
            hit = by_rel.get(rel)
            return dict(hit) if hit else None
        for inv in (sess.get("invalid_entries") or ()):
            if str(inv.get("relative_path") or "") == rel:
                return dict(inv)
        return None

    def get_segment(self, session_id, offset=0, limit=UPLOAD_DEFAULT_SEGMENT_SIZE):
        sess = self.get_session(session_id)
        if not sess:
            raise ValueError("本機資料夾選取會話已失效，請重新選取資料夾")
        off = max(0, int(offset or 0))
        lim = max(1, min(UPLOAD_MAX_SEGMENT_SIZE, int(limit or UPLOAD_DEFAULT_SEGMENT_SIZE)))
        entries = sess["entries"]
        part = entries[off: off + lim]
        return {
            "ok": True,
            "session_id": sess["session_id"],
            "root_name": sess["root_name"],
            "total_files": len(entries),
            "offset": off,
            "limit": lim,
            "has_more": (off + len(part)) < len(entries),
            "items": [
                {
                    "relative_path": x["relative_path"],
                    "file_name": x["file_name"],
                    "file_size": x["file_size"],
                    "file_mtime_ms": x["file_mtime_ms"],
                    "file_fingerprint": x["file_fingerprint"],
                    "report_kind": x["report_kind"],
                }
                for x in part
            ],
        }

    def acquire_segment_lease(self, session_id, rel_paths):
        """僅為當前活躍分段簽發限時授權鍵，絕不預先簽發全批十萬鍵。"""
        sess = self.get_session(session_id)
        if not sess:
            raise ValueError("本機資料夾選取會話已失效，請重新選取資料夾")
        rels = list(dict.fromkeys(normalize_relative_path(p) for p in (rel_paths or []) if p))
        if len(rels) > UPLOAD_MAX_SEGMENT_SIZE:
            raise ValueError(f"單段授權檔數不可超過 {UPLOAD_MAX_SEGMENT_SIZE}")
        lid = "ls_" + secrets.token_urlsafe(16)
        now = time.monotonic()
        tokens = {}
        by_tok = {}
        for rel in rels:
            entry = sess["by_rel"].get(rel)
            if not entry:
                continue
            tok = secrets.token_urlsafe(18)
            tokens[rel] = tok
            by_tok[tok] = entry
        lease = {
            "lease_id": lid,
            "session_id": sess["session_id"],
            "root_real": sess["root_real"],
            "by_tok": by_tok,
            "expires_at": now + _LEASE_TTL,
        }
        with self._lock:
            self._prune_expired_locked()
            self._leases[lid] = lease
        return lid, tokens

    def release_segment_lease(self, lease_id):
        with self._lock:
            return self._leases.pop(str(lease_id or ""), None) is not None

    def active_lease_key_count(self):
        with self._lock:
            self._prune_expired_locked()
            return sum(len(v["by_tok"]) for v in self._leases.values())

    def _resolve_entry_real_path(self, sess, entry):
        root_real = sess.get("root_real") or ""
        if not root_real:
            raise ValueError("缺少授權根目錄")
        inner_rel = entry.get("inner_rel") or ""
        if not inner_rel:
            raise ValueError("缺少內部安全相對路徑")
        cand = os.path.join(root_real, *inner_rel.split("/"))
        cand_real = os.path.realpath(cand)
        try:
            in_root = os.path.commonpath([root_real, cand_real]) == root_real
        except ValueError:
            in_root = False
        if not in_root or cand_real == root_real:
            raise ValueError("路徑超出授權資料夾範圍")
        lmeta = os.lstat(cand)
        if stat.S_ISLNK(lmeta.st_mode) or getattr(lmeta, "st_reparse_tag", 0) in _LINK_REPARSE_TAGS:
            raise ValueError("禁止讀取符號連結或掛載點檔案")
        fname = os.path.basename(cand_real)
        if not fname.lower().endswith(UPLOAD_ALLOW_EXTS) or not C._valid_upload_name(fname):
            raise ValueError("檔名或副檔名不符合安全規則")
        return cand_real, fname

    def read_leased_file(self, lease_id, token, expected_rel_path=None):
        """依當段授權鍵安全讀取本機檔案（檢核根目錄邊界、非符號連結、副檔名與 size/mtime 防 TOCTOU）。"""
        with self._lock:
            self._prune_expired_locked()
            lease = self._leases.get(str(lease_id or ""))
            if not lease:
                raise ValueError("分段讀取授權已過期或已釋放，請重新選取資料夾重試")
            lease["expires_at"] = time.monotonic() + _LEASE_TTL
            sess = self._sessions.get(lease["session_id"])
            if sess:
                sess["expires_at"] = time.monotonic() + _SESSION_IDLE_TTL
            entry = lease["by_tok"].get(str(token or ""))
            if not entry:
                raise ValueError("無效的檔案分段授權鍵")
            root_real = lease["root_real"]

        if expected_rel_path and normalize_relative_path(expected_rel_path) != entry["relative_path"]:
            raise ValueError("檔案相對路徑與分段授權不符")
        cand_real, fname = self._resolve_entry_real_path({"root_real": root_real}, entry)

        expected_size = int(entry["file_size"])
        expected_mtime_ns = int(entry["file_mtime_ns"])
        with open(cand_real, "rb") as fp:
            st = os.fstat(fp.fileno())
            if (st.st_size, st.st_mtime_ns) != (expected_size, expected_mtime_ns):
                raise ValueError("檔案內容或時間在選取後已變更，請重新選取")
            if st.st_size <= 0 or st.st_size > C.MAX_UPLOAD:
                raise ValueError("檔案大小超出允許範圍（須小於 20 MB）")
            data = fp.read(C.MAX_UPLOAD + 1)
            if len(data) != expected_size or os.fstat(fp.fileno()).st_mtime_ns != expected_mtime_ns:
                raise ValueError("檔案讀取期間發生變更，請重新選取")
            return data, fname

    def file_sha256_for_rel(self, session_id, rel_path):
        """供重新核對時對變更檔案比對內容雜湊（讀取失敗回傳空字串）。"""
        sess = self.get_session(session_id)
        if not sess:
            return ""
        try:
            rel = normalize_relative_path(rel_path)
        except ValueError:
            return ""
        entry = sess["by_rel"].get(rel)
        if not entry:
            return ""
        try:
            cand_real, _ = self._resolve_entry_real_path(sess, entry)
            h = hashlib.sha256()
            with open(cand_real, "rb") as fp:
                for chunk in iter(lambda: fp.read(1 << 20), b""):
                    h.update(chunk)
            return h.hexdigest()
        except Exception:
            return ""

    def close_session(self, session_id):
        sid = str(session_id or "").strip()
        with self._lock:
            self._drop_session_locked(sid)


FOLDER_SESSIONS = FolderSessionManager()


# ==================== 單程解析 Excel（單次開檔取代 3~6 次重複開檔） ====================

def _cell_at(row, idx):
    return row[idx] if (row is not None and idx < len(row)) else None


def parse_xlsx_single_pass(path):
    """單次開啟 openpyxl workbook 並於 finally 確定關閉，一次完成類型判別＋完整內容解析。

    回傳 (kind, payload, error)
      - kind == "wallet": payload 與 v3_build_wallet_report.parse() 結構一致
      - kind == "income": payload = {"summary": ..., "sheets": ...}，分別與
        v3_import_income.parse() 與 income_sheets.parse() 結構一致
      - kind == "unknown": 非錢包亦非進帳報表
    """
    wb = None
    fname = os.path.basename(path)
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        sheets = list(wb.sheetnames)
        if "Transaction Report" in sheets:
            ws = wb["Transaction Report"]
            acct = start = end = None
            inc_tot = exp_tot = cur = None
            inc_n = exp_n = None
            hdr_row_idx = None
            hdr = {}
            rows = []
            want = ["交易日期", "交易類型", "描述", "訂單編號", "進帳/支出", "金額", "狀態", "損益", "待調整金額"]

            for row_idx, r in enumerate(ws.iter_rows(values_only=True), start=1):
                if hdr_row_idx is None:
                    if row_idx > 30:
                        break
                    a = _cell_at(r, 0)
                    b = _cell_at(r, 1)
                    if a is None:
                        continue
                    key = str(a).strip()
                    if key == "蝦皮帳號(賣家)":
                        acct = str(b).strip() if b else None
                    elif key == "開始日期":
                        start = WR.dstr(b)
                    elif key == "結束日期":
                        end = WR.dstr(b)
                    elif key == "進帳總計":
                        inc_tot = WR.num(_cell_at(r, 4))
                        c5 = _cell_at(r, 5)
                        cur = str(c5).strip() if c5 else None
                        inc_n = WR.num(_cell_at(r, 6))
                    elif key == "支出總計":
                        exp_tot = WR.num(_cell_at(r, 4))
                        exp_n = WR.num(_cell_at(r, 6))
                    elif key == "交易日期":
                        hdr_row_idx = row_idx
                        for c_idx, h in enumerate(r):
                            if h:
                                hdr[str(h).strip()] = c_idx
                        missing = [w for w in want if w not in hdr]
                        if missing:
                            return "wallet", None, f"表頭缺欄：{missing}"
                    continue

                dv = _cell_at(r, hdr["交易日期"])
                dt = WR.dstr(dv, with_time=True)
                if not dt:
                    continue
                amount = WR.num(_cell_at(r, hdr["金額"]))
                def _txt(col):
                    v = _cell_at(r, hdr[col])
                    return str(v).strip() if v else None
                rows.append({
                    "交易日期": dt,
                    "交易類型": _txt("交易類型"),
                    "描述": _txt("描述"),
                    "訂單編號": _txt("訂單編號"),
                    "進帳/支出": _txt("進帳/支出"),
                    "金額": amount,
                    "狀態": _txt("狀態"),
                    "損益": WR.num(_cell_at(r, hdr["損益"])),
                    "待調整金額": WR.num(_cell_at(r, hdr["待調整金額"])),
                })

            if not acct or not start:
                return "wallet", None, "缺賣家帳號或開始日期"
            if hdr_row_idx is None:
                return "wallet", None, "找不到交易明細表頭（交易日期）"
            return "wallet", {
                "檔名": fname,
                "賣家帳號": acct,
                "開始日期": start,
                "結束日期": end,
                "進帳總計": inc_tot,
                "支出總計": exp_tot,
                "幣值": cur,
                "進帳筆數": inc_n,
                "支出筆數": exp_n,
                "批次": WR.batch_of(start, end),
                "結算年月KEY": WR.ymkey(start),
                "rows": rows,
            }, None

        if "Summary" in sheets:
            ws = wb["Summary"]
            # 一次掃描 Summary 前 60 列（read_only 下高效順序迭代）
            sum_rows = list(ws.iter_rows(min_row=1, max_row=60, values_only=True))
            acct_raw = _cell_at(sum_rows[5], 1) if len(sum_rows) >= 6 else None
            if not acct_raw:
                return "income", None, "B6 賣家帳號空白"
            acct = str(acct_raw).strip()

            # 同時擷取金額 meta（複用 xlsx_summary.pick 覆蓋三種佈局）、文字 meta 與明細科目
            meta = {}
            tmeta = {}
            detail_vals = {}
            for row_idx, r in enumerate(sum_rows, start=1):
                if not r:
                    continue
                if row_idx >= 6:
                    pk, pv = xs_pick(r)
                    if pk:
                        meta[pk] = pv
                if 4 <= row_idx <= 20:
                    a0 = _cell_at(r, 0)
                    if isinstance(a0, str) and a0.strip() and a0.strip() not in tmeta:
                        for v_col in r[1:4]:
                            if v_col is None or (isinstance(v_col, str) and not v_col.strip()):
                                continue
                            tmeta[a0.strip()] = v_col
                            break
                if 11 <= row_idx <= 50:
                    b = _cell_at(r, 1)
                    c = _cell_at(r, 2)
                    if isinstance(b, str) and b.strip() in II.DETAIL_MAP and isinstance(c, (int, float)) and not isinstance(c, bool):
                        detail_vals[II.DETAIL_MAP[b.strip()]] = float(c)

            if not all(lbl in meta for lbl in AMOUNT_MAP.values()):
                meta = read_meta(ws)
            if not (tmeta.get("從") and tmeta.get("至")):
                tmeta = read_text_meta(ws)

            sd = II.dstr(tmeta.get("從")) or IS.dstr(_cell_at(sum_rows[9], 1) if len(sum_rows) >= 10 else None)
            ed = II.dstr(tmeta.get("至")) or IS.dstr(_cell_at(sum_rows[10], 1) if len(sum_rows) >= 11 else None)
            if not sd or not ed:
                return "income", None, f"期間空白（從={tmeta.get('從')} 至={tmeta.get('至')}）"

            ym = II.ym_of(sd)
            summary = {
                "賣場帳號": acct,
                "期間起": sd,
                "期間迄": ed,
                "結算年月KEY": ym,
                "報表識別號": f"INC-{acct}-{ym}",
                "銀行帳號姓名": str(tmeta.get("銀行帳號的姓名")).strip() if tmeta.get("銀行帳號的姓名") else None,
                "銀行名稱": str(tmeta.get("銀行名稱")).strip() if tmeta.get("銀行名稱") else None,
                "銀行帳號": str(tmeta.get("您綁定的銀行帳號")).strip() if tmeta.get("您綁定的銀行帳號") else None,
                "_file": fname,
            }
            summary.update(detail_vals)
            missing = []
            for field, label in AMOUNT_MAP.items():
                v = II.num(meta.get(label))
                if v is None:
                    missing.append(label)
                summary[field] = v
            if missing:
                return "income", None, f"取不到金額標籤：{missing}（可能是新版版面）"

            sheets_data = {
                "acct": acct,
                "start": sd,
                "end": ed,
                "ym": ym,
                "file": fname,
                "income": [],
                "fee": [],
                "adj_total": None,
                "adj_rows": [],
            }

            # Income sheet（表頭第 6 列，資料第 7 列起）
            if "Income" in sheets:
                wi = wb["Income"]
                idx = {}
                for row_idx, r in enumerate(wi.iter_rows(min_row=6, values_only=True), start=6):
                    if row_idx == 6:
                        idx = {h: i for i, h in enumerate(r) if h}
                        for src, dst in IS.ALIAS.items():
                            if src in idx and dst not in idx:
                                idx[dst] = idx[src]
                        if "訂單編號" not in idx:
                            sheets_data["income_err"] = "Income 表頭找不到「訂單編號」"
                            break
                        continue
                    if not r or not _cell_at(r, idx["訂單編號"]):
                        continue
                    row = {}
                    for name, ci in idx.items():
                        if name == "序號" or name not in (
                            IS.NUM_COLS | IS.DATE_COLS | {"訂單編號", "退款編號", "買家帳號", "買家付款方式", "撥款來源", "優惠代碼"}
                        ):
                            continue
                        val = _cell_at(r, ci)
                        if val is None or val == "":
                            continue
                        if name in IS.DATE_COLS:
                            dv = IS.dstr(val)
                            if dv:
                                row[name] = dv
                        elif name in IS.NUM_COLS:
                            try:
                                row[name] = float(val)
                            except Exception:
                                pass
                        else:
                            row[name] = IS.clr(val)
                    if "序號" in idx:
                        try:
                            row["序號"] = float(_cell_at(r, idx["序號"]))
                        except Exception:
                            pass
                    row["訂單編號"] = IS.clr(_cell_at(r, idx["訂單編號"]))
                    sheets_data["income"].append(row)

            # Service Fee Details（表頭第 2 列，資料第 3 列起）
            if "Service Fee Details" in sheets:
                wf = wb["Service Fee Details"]
                cols = {}
                for row_idx, r in enumerate(wf.iter_rows(min_row=2, values_only=True), start=2):
                    if row_idx == 2:
                        for j, h in enumerate(r):
                            if not isinstance(h, str):
                                continue
                            for k, field in IS.FEEMAP.items():
                                if k in h:
                                    cols.setdefault(field, []).append(j)
                                    break
                        continue
                    if not r or not _cell_at(r, 1):
                        continue
                    row = {"訂單編號": IS.clr(_cell_at(r, 1))}
                    s_total = 0.0
                    for field, js in cols.items():
                        has_v, fsum = False, 0.0
                        for j in js:
                            val = _cell_at(r, j)
                            if isinstance(val, (int, float)):
                                fsum += float(val)
                                has_v = True
                        if has_v:
                            row[field] = fsum
                            s_total += fsum
                    row["費用合計"] = s_total
                    sheets_data["fee"].append(row)

            # Adjustment
            if "Adjustment" in sheets:
                wa = wb["Adjustment"]
                hdr_row = None
                for row_idx, r in enumerate(wa.iter_rows(min_row=1, values_only=True), start=1):
                    if hdr_row is None:
                        if row_idx > 25:
                            break
                        if r and IS.clr(_cell_at(r, 0)) == "累計帳款調整":
                            for val in r[1:]:
                                if isinstance(val, (int, float)):
                                    sheets_data["adj_total"] = float(val)
                                    break
                        if r and IS.clr(_cell_at(r, 0)) == "序號" and len(r) > 2 and "帳款調整" in str(_cell_at(r, 1)):
                            hdr_row = row_idx
                        continue
                    if not r or not isinstance(_cell_at(r, 0), (int, float)):
                        continue
                    amt_v = _cell_at(r, 4)
                    sheets_data["adj_rows"].append({
                        "序號": float(_cell_at(r, 0)),
                        "撥款日期": IS.dstr(_cell_at(r, 1)),
                        "調整種類描述": IS.clr(_cell_at(r, 2)),
                        "調整原因": IS.clr(_cell_at(r, 3)),
                        "金額": float(amt_v) if isinstance(amt_v, (int, float)) else 0.0,
                        "相關訂單編號": IS.clr(_cell_at(r, 5)),
                        "錢包入帳日期": IS.dstr(_cell_at(r, 6)),
                    })

            return "income", {"summary": summary, "sheets": sheets_data}, None

        return "unknown", None, "不是錢包報表也不是進帳報表"
    except Exception as e:
        return "unknown", None, f"Excel 解析失敗：{sanitize_error_message(e, 120)}"
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass


# ==================== 單檔解析、索引查重、核實防重帳與單檔原子提交 ====================

def _parse_tax_pdf_single(path):
    try:
        res = PC.parse(path, CPF.TAX_PROFILE)
        if not res["warnings"]:
            return res["fields"], "coord"
    except Exception:
        pass
    return tax_parse.parse_pdf(path), "tax_parse"


def _parse_settlement_pdf_single(path):
    name = os.path.basename(path)
    try:
        r = PC.parse(path, CPF.SETTLEMENT_PROFILE)
        f, d, w = r["fields"], r["details"], list(r["warnings"])
        if not w and f.get("賣場帳號") and f.get("銷帳序號"):
            return f, d, [], "coord"
        reason = "；".join(w)[:150] or "關鍵欄位缺漏"
    except Exception as e:
        reason = f"座標引擎例外：{str(e)[:150]}"
    raise RuntimeError(f"{_safe_display_name(name)} 座標解析失敗：{reason}")


def _writable_fields_set(ledger, table_key):
    tname = C.tbl(table_key)
    ro = {"formula", "lookup", "auto_number", "created_time", "modified_time"}
    return {
        f["name"]
        for f in V.field_list(ledger, tname)
        if str(f.get("type") or "").lower() not in ro and f.get("type") != 20
    }


_TAX_COMPANY_LOOKUPS_LOCKS_GUARD = threading.Lock()
_TAX_COMPANY_LOOKUPS_LOCKS: dict[str, threading.Lock] = {}


def _tax_company_lookup_lock(ledger: str) -> threading.Lock:
    key = str(ledger or "")
    with _TAX_COMPANY_LOOKUPS_LOCKS_GUARD:
        lk = _TAX_COMPANY_LOOKUPS_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _TAX_COMPANY_LOOKUPS_LOCKS[key] = lk
        return lk


def _get_tax_company_lookups(ledger):
    """以快取＋單飛鎖讀取「01 公司」統編／自然人索引，避免十萬檔稅單併發重讀主檔，並隨 dimensions 失效。"""
    # 公司主檔異動會清除 dimensions，單張稅單入帳只清除 tax 系列（分命名空間 epoch 互不干擾）。
    ck = f"dimensions:upload_company_lookups:{ledger}"
    cached = _cache_get(ck)
    if cached is not None:
        return cached
    with _tax_company_lookup_lock(ledger):
        cached = _cache_get(ck)
        if cached is not None:
            return cached
        epoch = _cache_version("dimensions")
        data = (TR.company_index(ledger), TR.personal_company_index(ledger))
        return _cache_put(ck, data, expected_epoch=epoch)


def _cmp_val(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        try:
            f = float(v)
            return str(int(f)) if f.is_integer() else str(f)
        except Exception:
            return str(v)
    return str(v).strip()


def _tax_diff_fields(existing_fields, new_fields):
    """同號稅單比對既有欄位與新解析內容（含金額、日期、統編、快遞），差異欄位逐一列出。"""
    keys = (
        "稅單號碼", "統一編號", "納稅義務人", "進口貨物日期", "提裝貨單號", "快遞業者",
        "進口稅", "推廣貿易服務費", "營業稅", "稅費合計", "營業稅稅基",
    )
    diffs = []
    for k in keys:
        old_v = _cmp_val((existing_fields or {}).get(k))
        new_v = _cmp_val((new_fields or {}).get(k))
        if old_v != new_v:
            diffs.append({"field": k, "old": old_v, "new": new_v})
    return diffs


def _error_code(exc):
    if isinstance(exc, SourceMismatchError):
        return getattr(exc, "code", "") or "ERR_SOURCE_CHANGED"
    if isinstance(exc, DB.CommitRolledBackError):
        return "ERR_COMMIT_ROLLED_BACK"
    if isinstance(exc, DB.MonthLockedError):
        return "ERR_MONTH_LOCKED"
    if isinstance(exc, DB.StaleClaimError):
        return "ERR_STALE_CLAIM"
    if isinstance(exc, DB.CommitOutcomeUnknownError):
        return "ERR_COMMIT_UNKNOWN"
    if getattr(exc, "sqlstate", None) == "23505":
        return "ERR_DUPLICATE_KEY"
    return "ERR_ITEM_FAILED"


def _finish_tx_result(report_kind, res, item_snap, batch_snap, target_table, default_keys):
    res = res if isinstance(res, dict) else {}
    rids = [str(x) for x in (res.get("rids") or []) if x]
    bkeys = [str(x) for x in (res.get("keys") or default_keys or []) if x]
    st = (item_snap or {}).get("status") or res.get("status") or "success"
    msg = res.get("message")
    if not msg:
        if st == "needs_review":
            msg = (item_snap or {}).get("error_message") or "資料已寫入但待核對"
        elif st == "duplicate":
            msg = (item_snap or {}).get("error_message") or "已存在相同資料，核實略過重寫"
        else:
            msg = "已寫入"
    return {
        "status": st,
        "report_kind": report_kind,
        "business_keys": bkeys,
        "target_table": res.get("target_table") or target_table,
        "target_record_ids": rids,
        "message": msg,
        "item": item_snap,
        "batch": batch_snap,
    }


# ---------- 稅單：單一交易內 鎖業務鍵 → 同交易查重/差異比對 → 寫入＋排他附件＋狀態 ----------

def _process_tax_prepared_atomic(
    ledger, batch_id, item_id, item_row, claim_version, fields, no, parsed, tmp_path, disp_name, file_sha256,
    raw_taxpayer="", source_baseline=None,
):
    def _tx_work(tx):
        tx.source_file_sha256 = file_sha256
        tx.lock_business_keys([("tax", no)])
        hits = tx.find_tax_by_numbers([no]) or {}
        existing = hits.get(no) or []
        if existing:
            rids = [r["record_id"] for r in existing if r.get("record_id")]
            prev = set(item_row.get("target_record_ids") or [])
            if len(existing) > 1:
                msg = f"稅單號碼 {no} 存在 {len(existing)} 筆重複紀錄，待人工核對"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="12 稅單明細", target_record_ids=rids, business_keys=[no],
                    report_kind="tax", review_data={"reason": "multiple_hits", "tax_no": no, "record_ids": rids},
                    file_sha256=file_sha256,
                )
                return {"rids": rids, "message": msg}
            row = existing[0]
            rid = row["record_id"]
            diffs = _tax_diff_fields(row, fields)
            existing_name = V.s(row.get("納稅義務人")).strip()
            raw_name = TR.chinese_name(raw_taxpayer)
            master_name = V.s(fields.get("納稅義務人")).strip()
            pdf_or_master = raw_name or master_name
            name_diff_idx = next((i for i, d in enumerate(diffs) if d.get("field") == "納稅義務人"), None)
            name_changed = bool(
                (raw_name and raw_name != existing_name)
                or (master_name and master_name != existing_name)
                or (pdf_or_master and existing_name and pdf_or_master != existing_name)
                or (existing_name and not pdf_or_master)
            )
            if name_changed and (raw_name or master_name or existing_name):
                merged_name = {
                    "field": "納稅義務人",
                    "old": existing_name,
                    "new": pdf_or_master,
                    "pdf_raw": raw_name,
                    "master_suggested": master_name,
                }
                if name_diff_idx is not None:
                    diffs[name_diff_idx] = merged_name
                elif merged_name["old"] != merged_name["new"] or merged_name["master_suggested"] != merged_name["old"]:
                    diffs.append(merged_name)
            if diffs:
                diff_names = "、".join(d["field"] for d in diffs[:6])
                msg = f"稅單號碼 {no} 已存在但內容有 {len(diffs)} 欄差異（{diff_names}），待核對"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="12 稅單明細", target_record_ids=rids, business_keys=[no],
                    report_kind="tax",
                    review_data={
                        "reason": "content_diff", "tax_no": no, "existing_record_id": rid,
                        "differences": diffs, "source_file": disp_name,
                    },
                    file_sha256=file_sha256,
                )
                return {"rids": rids, "message": msg}
            # 內容一致：先核實既有附件可讀性；缺失則以本次原件補件
            readable = tx.verify_attachment_readable("12 稅單明細", rid, "稅單PDF")
            repaired = False
            blocked_by_lock = False
            if not readable:
                try:
                    tx.attach("12 稅單明細", rid, "稅單PDF", tmp_path, filename=disp_name)
                    repaired = True
                    readable = tx.verify_attachment_readable("12 稅單明細", rid, "稅單PDF")
                except DB.MonthLockedError:
                    blocked_by_lock = True
                    readable = False
                except Exception:
                    readable = False
            if not readable:
                msg = f"稅單號碼 {no} 已存在且內容一致，但月份已關帳，原件缺失不可自動補件或改動帳務欄位，待人工處理" if blocked_by_lock else f"稅單號碼 {no} 已存在且內容一致，但原件缺失且補件失敗，待處理"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="12 稅單明細", target_record_ids=rids, business_keys=[no],
                    report_kind="tax",
                    review_data={"reason": "attachment_missing", "tax_no": no, "existing_record_id": rid},
                    file_sha256=file_sha256,
                )
                return {"rids": rids, "message": msg}
            status = "success" if rid in prev else "duplicate"
            msg = "" if status == "success" else (
                f"稅單號碼 {no} 已存在且內容一致，已核實略過重寫" + ("（已補齊原件）" if repaired else "")
            )
            tx.mark_item(
                status, stage="done", error_message=msg,
                target_table="12 稅單明細", target_record_ids=rids, business_keys=[no],
                report_kind="tax", file_sha256=file_sha256,
            )
            return {"rids": rids, "message": msg or f"稅單 {no} 已核實入帳"}

        rid = tx.create("12 稅單明細", [fields], run_hooks=True, audit=True)[0]
        tx.attach("12 稅單明細", rid, "稅單PDF", tmp_path, filename=disp_name)
        rec = tx.get_record("12 稅單明細", rid) or {}
        chk = V.s(rec.get("檢核結果"))
        if chk and chk != "已歸檔":
            msg = f"稅單 {no} 已寫入但檢核待確認（{chk}），請核對"
            tx.mark_item(
                "needs_review", stage="done", error_message=msg,
                target_table="12 稅單明細", target_record_ids=[rid], business_keys=[no],
                report_kind="tax",
                review_data={
                    "reason": "check_pending", "tax_no": no, "check_result": chk,
                    "checks": {k: rec.get(k) for k in ("檢核1_合計", "檢核2_營業稅", "檢核3_稅單號", "檢核4_統編")},
                },
                file_sha256=file_sha256,
            )
            return {"rids": [rid], "message": msg}
        msg = f"稅單 {no} 已寫入並歸檔"
        tx.mark_item(
            "success", stage="done", error_message="",
            target_table="12 稅單明細", target_record_ids=[rid], business_keys=[no],
            report_kind="tax", file_sha256=file_sha256,
        )
        return {"rids": [rid], "message": msg}

    res, item_snap, batch_snap = DB.run_upload_item_transaction(
        ledger, batch_id, item_id, _tx_work, claim_version=claim_version,
        source_baseline=source_baseline,
    )
    _cache_clear("tax", "taxstat", "tax_nos")
    return _finish_tx_result("tax", res, item_snap, batch_snap, "12 稅單明細", [no])


# ---------- 對帳單：單一交易內 鎖業務鍵 → 同交易查重 → 寫入＋附件 → 讀回檢核 ----------

def _process_settlement_prepared_atomic(
    ledger, batch_id, item_id, item_row, claim_version, fields_raw, details_raw,
    acct, serial, rep_key, tmp_path, disp_name, file_sha256, sum_cols, det_cols,
    source_baseline=None,
):
    DB.assert_required_upload_tables(
        {"10 對帳單彙總": sum_cols, "11 對帳單明細": det_cols},
        ledger=ledger,
    )
    det_row_fields = ("類型", "訂單編號", "對帳月份", "買家支付商品金額", "買家支付運費金額", "買家退款金額", "賣場優惠券")
    det_doc_fields = ("蝦皮帳號", "銷帳序號", "對帳區間", "合計總金額", "應開立發票金額", "發票筆數", "服務費總金額")
    doc_vals = {k: fields_raw.get(k) for k in det_doc_fields if fields_raw.get(k) is not None}

    def _calc_checks(rec):
        if not rec:
            return True, "", []
        chk = V.s(rec.get("檢核結果"))
        fails = [k for k in ("檢核1_合計", "檢核2_應開", "檢核3_未稅營業稅", "檢核4_營業稅率") if V.s(rec.get(k)) == "FAIL"]
        return (chk == "已歸檔" or (not chk and not fails)), chk, fails

    def _tx_work(tx):
        tx.source_file_sha256 = file_sha256
        order_nos = [
            str(row.get("訂單編號") or "").strip() for row in details_raw
            if str(row.get("訂單編號") or "").strip()
        ]
        # 以帳套＋訂單鍵排序取鎖：跨賣場／跨表頭共用同一訂單也必須序列化
        lock_keys = [("settlement", f"{acct}|{serial}"), ("settlement_acct", acct)]
        lock_keys.extend(("settlement_order", ono) for ono in sorted(set(order_nos)))
        tx.lock_business_keys(lock_keys)
        ex_sums = tx.find_settlements_by_serials([serial]) or []
        matched_sums = [
            r for r in ex_sums
            if V.s(r.get("賣場帳號")) == acct and V.s(r.get("銷帳序號")) == serial
        ]
        if len(matched_sums) > 1:
            rids = [r["record_id"] for r in matched_sums if r.get("record_id")]
            msg = f"對帳單 {rep_key} 存在 {len(matched_sums)} 筆重複彙總，待人工核對"
            tx.mark_item(
                "needs_review", stage="done", error_message=msg,
                target_table="10 對帳單彙總", target_record_ids=rids, business_keys=[rep_key],
                report_kind="settlement",
                review_data={"reason": "multiple_hits", "rep_key": rep_key, "record_ids": rids},
                file_sha256=file_sha256,
            )
            return {"rids": rids, "message": msg}
        exist_sum_rec = matched_sums[0] if matched_sums else None
        details_full = tx.find_settlement_details_by_orders_full(order_nos) or {}
        shop_map = tx.find_shops_by_accts([acct]) or {}

        conflicts = {}
        new_dets = []
        seen_new = set()
        for row in details_raw:
            ono = str(row.get("訂單編號") or "").strip()
            if not ono:
                continue
            parents = details_full.get(ono)
            if parents:
                # 僅同一父表（同帳號同銷帳序號）可視為重複；跨父表先待核對，不寫空表頭
                if exist_sum_rec and parents <= {exist_sum_rec["record_id"]}:
                    continue
                conflicts[ono] = sorted(p for p in parents if p)
                continue
            if ono in seen_new:
                continue
            seen_new.add(ono)
            df = {k: v for k, v in row.items() if k in det_row_fields and v is not None}
            df.update(doc_vals)
            df["來源檔案"] = disp_name
            if det_cols:
                df = {k: v for k, v in df.items() if k in det_cols}
            new_dets.append(df)
        if conflicts:
            parent_rids = sorted({rid for ids in conflicts.values() for rid in ids if rid})
            msg = f"對帳單 {rep_key} 的訂單已歸屬其他對帳單（跨賣場／跨表頭），待核對"
            tx.mark_item(
                "needs_review", stage="done", error_message=msg,
                target_table="10 對帳單彙總", target_record_ids=parent_rids, business_keys=[rep_key],
                report_kind="settlement",
                review_data={
                    "reason": "cross_parent_order_conflict", "rep_key": rep_key,
                    "acct": acct, "serial": serial, "conflict_orders": conflicts,
                    "existing_parent_ids": parent_rids,
                },
                file_sha256=file_sha256,
            )
            return {"rids": parent_rids, "message": msg}

        exit_ok = False
        if exist_sum_rec and not new_dets:
            rid = exist_sum_rec["record_id"]
            prev = set(item_row.get("target_record_ids") or [])
            readable = tx.verify_attachment_readable("10 對帳單彙總", rid, "對帳單PDF")
            repaired = False
            blocked_by_lock = False
            if not readable:
                try:
                    tx.attach("10 對帳單彙總", rid, "對帳單PDF", tmp_path, filename=disp_name)
                    repaired = True
                    readable = tx.verify_attachment_readable("10 對帳單彙總", rid, "對帳單PDF")
                except DB.MonthLockedError:
                    blocked_by_lock = True
                    readable = False
                except Exception:
                    readable = False
            if not readable:
                msg = f"對帳單 {rep_key} 與明細已存在，但月份已關帳，原件缺失不可自動補件或改動帳務欄位，待人工處理" if blocked_by_lock else f"對帳單 {rep_key} 與明細已存在，但原件缺失且補件失敗，待處理"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="10 對帳單彙總", target_record_ids=[rid], business_keys=[rep_key],
                    report_kind="settlement",
                    review_data={"reason": "attachment_missing", "rep_key": rep_key, "existing_record_id": rid},
                    file_sha256=file_sha256,
                )
                return {"rids": [rid], "message": msg}
            rec = tx.get_record("10 對帳單彙總", rid) or {}
            chk_ok, chk, fails = _calc_checks(rec)
            if not chk_ok:
                msg = f"對帳單 {rep_key} 已存在但檢核待確認（{'、'.join(fails) or chk}），已核實略過重寫"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="10 對帳單彙總", target_record_ids=[rid], business_keys=[rep_key],
                    report_kind="settlement",
                    review_data={"reason": "check_pending", "rep_key": rep_key, "check_result": chk, "failed_checks": fails},
                    file_sha256=file_sha256,
                )
                return {"rids": [rid], "message": msg}
            status = "success" if rid in prev else "duplicate"
            msg = "" if status == "success" else (
                f"對帳單 {rep_key} 與明細已存在，已核實略過重寫" + ("（已補齊原件）" if repaired else "")
            )
            tx.mark_item(
                status, stage="done", error_message=msg,
                target_table="10 對帳單彙總", target_record_ids=[rid], business_keys=[rep_key],
                report_kind="settlement", file_sha256=file_sha256,
            )
            return {"rids": [rid], "message": msg or f"對帳單 {rep_key} 已核實入帳"}

        # 需要寫入（新彙總或既有彙總補明細）
        if exist_sum_rec:
            sum_rid = exist_sum_rec["record_id"]
            need_attach = not tx.verify_attachment_readable("10 對帳單彙總", sum_rid, "對帳單PDF")
        else:
            sf = {k: v for k, v in fields_raw.items() if v is not None}
            sf["來源檔案"] = disp_name
            sf["報表識別號"] = rep_key
            if acct in shop_map:
                sf["所屬賣場"] = [shop_map[acct]]
            if sum_cols:
                sf = {k: v for k, v in sf.items() if k in sum_cols}
            sum_rid = tx.create("10 對帳單彙總", [sf], run_hooks=True, audit=True)[0]
            need_attach = True
        if new_dets:
            for drow in new_dets:
                if not det_cols or "對帳單彙總" in det_cols:
                    drow["對帳單彙總"] = [sum_rid]
            tx.create("11 對帳單明細", new_dets, run_hooks=True, audit=True)
        if need_attach:
            tx.attach("10 對帳單彙總", sum_rid, "對帳單PDF", tmp_path, filename=disp_name)
        rec = tx.get_record("10 對帳單彙總", sum_rid) or {}
        chk_ok, chk, fails = _calc_checks(rec)
        if not chk_ok:
            msg = f"對帳單 {rep_key} 已寫入（明細 +{len(new_dets)} 筆）但檢核待確認（{'、'.join(fails) or chk}），請核對"
            tx.mark_item(
                "needs_review", stage="done", error_message=msg,
                target_table="10 對帳單彙總", target_record_ids=[sum_rid], business_keys=[rep_key],
                report_kind="settlement",
                review_data={
                    "reason": "check_pending", "rep_key": rep_key, "check_result": chk,
                    "failed_checks": fails,
                    "checks": {k: rec.get(k) for k in ("檢核1_合計", "檢核2_應開", "檢核3_未稅營業稅", "檢核4_營業稅率")},
                },
                file_sha256=file_sha256,
            )
            return {"rids": [sum_rid], "message": msg}
        msg = f"對帳單 {rep_key} 已寫入（明細 +{len(new_dets)} 筆）"
        tx.mark_item(
            "success", stage="done", error_message="",
            target_table="10 對帳單彙總", target_record_ids=[sum_rid], business_keys=[rep_key],
            report_kind="settlement", file_sha256=file_sha256,
        )
        return {"rids": [sum_rid], "message": msg}

    res, item_snap, batch_snap = DB.run_upload_item_transaction(
        ledger, batch_id, item_id, _tx_work, claim_version=claim_version,
        source_baseline=source_baseline,
    )
    _cache_clear("settlements")
    return _finish_tx_result("settlement", res, item_snap, batch_snap, "10 對帳單彙總", [rep_key])


# ---------- 錢包報表：單一交易內 鎖業務鍵 → 同交易查重/混用檢查 → 寫入＋附件 → 讀回檢核 ----------

def _process_wallet_payload_atomic(
    ledger, batch_id, item_id, item_row, claim_version, d, tmp_path, disp_name, file_sha256,
    source_baseline=None,
):
    DB.assert_required_upload_tables(
        {
            "Transaction Report": _writable_fields_set(ledger, "T_TR"),
            "Transaction Detail": _writable_fields_set(ledger, "T_TD"),
        },
        ledger=ledger,
    )
    acct = d["賣家帳號"]
    start_d = d["開始日期"]
    end_d = d["結束日期"]
    ck = WR.content_key(acct, start_d, end_d)
    ym = WR.ymkey(start_d)
    bkey = f"WLT-{acct}-{WR._day(start_d).replace('-', '')}-{WR._day(end_d).replace('-', '')}"

    def _tx_work(tx):
        tx.source_file_sha256 = file_sha256
        tx.lock_business_keys([("wallet_report", f"{ck[0]}|{ck[1]}|{ck[2]}"), ("wallet_acct_ym", f"{acct}|{ym}")])
        shops = tx.find_shops_by_accts([acct]) or {}
        heads = tx.find_wallet_reports_by_accts([acct]) or []
        exist_rid, exist_rec, exist_no = {}, {}, set()
        for r in heads:
            rck = WR.content_key(V.s(r.get("賣家帳號")), r.get("開始日期"), r.get("結束日期"))
            if rck[0] and rck[1]:
                exist_rid.setdefault(rck, r["record_id"])
                exist_rec.setdefault(rck, r)
            no = V.s(r.get("報表識別號"))
            if no:
                exist_no.add(no)

        items_rank = [
            {"賣家帳號": V.s(r.get("賣家帳號")), "開始日期": r.get("開始日期"), "結束日期": r.get("結束日期")}
            for r in heads
        ]
        items_rank.append({"賣家帳號": acct, "開始日期": start_d, "結束日期": end_d})
        rank = WR.rank_batches(items_rank)
        bname = rank.get(ck) or d.get("批次") or "未分批"

        upd_rep = {}
        for r in heads:
            rck = WR.content_key(V.s(r.get("賣家帳號")), r.get("開始日期"), r.get("結束日期"))
            want = rank.get(rck)
            if want and V.s(r.get("批次")) != want:
                upd_rep[r["record_id"]] = {"批次": want}

        tx_ids = []
        cand_rows = []
        for x in d["rows"]:
            k = f"{acct}_{x['交易日期'].replace('/', '').replace(':', '').replace(' ', '')}_{int(x['金額'] or 0)}"
            tx_ids.append(k)
            cand_rows.append((k, x))
        have_tx = tx.find_wallet_details_by_txids(tx_ids) or set()

        new_dets = []
        seen_tx = set(have_tx)
        for k, x in cand_rows:
            if k in seen_tx:
                continue
            seen_tx.add(k)
            row = {"交易識別": k}
            row.update(x)
            row["賣家帳號"] = acct
            row["結算年月KEY"] = d["結算年月KEY"]
            row["批次"] = bname
            new_dets.append(row)

        head_exists = ck in exist_rid
        if not head_exists:
            # 同帳號同年月整月與分批混用 → 金額重複，不寫入改列待核對
            conflicts = WR.find_mix_conflicts(items_rank)
            myconf = [c for c in conflicts if c.get("acct") == acct and c.get("ym") == ym]
            if myconf:
                msg = f"錢包報表 {bkey} 與既有同月報表混用整月與分批，金額將重複計算，待核對"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="Transaction Report", business_keys=[bkey], report_kind="wallet",
                    review_data={"reason": "mix_conflict", "conflicts": myconf, "acct": acct, "ym": ym},
                    file_sha256=file_sha256,
                )
                return {"rids": [], "message": msg}

        if head_exists and not new_dets and not upd_rep:
            rid = exist_rid[ck]
            prev = set(item_row.get("target_record_ids") or [])
            readable = tx.verify_attachment_readable("Transaction Report", rid, "來源檔案")
            repaired = False
            blocked_by_lock = False
            if not readable:
                try:
                    tx.attach("Transaction Report", rid, "來源檔案", tmp_path, filename=disp_name)
                    repaired = True
                    readable = tx.verify_attachment_readable("Transaction Report", rid, "來源檔案")
                except DB.MonthLockedError:
                    blocked_by_lock = True
                    readable = False
                except Exception:
                    readable = False
            if not readable:
                msg = f"錢包報表 {bkey} 與交易明細已存在，但月份已關帳，原件缺失不可自動補件或改動帳務欄位，待人工處理" if blocked_by_lock else f"錢包報表 {bkey} 與交易明細已存在，但原件缺失且補件失敗，待處理"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="Transaction Report", target_record_ids=[rid], business_keys=[bkey],
                    report_kind="wallet",
                    review_data={"reason": "attachment_missing", "bkey": bkey, "existing_record_id": rid},
                    file_sha256=file_sha256,
                )
                return {"rids": [rid], "message": msg}
            rec = tx.get_record("Transaction Report", rid) or {}
            if V.s(rec.get("彙總檢核")) == "FAIL":
                msg = f"錢包報表 {bkey} 已存在但彙總檢核 FAIL（{V.s(rec.get('檢核摘要'))}）"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="Transaction Report", target_record_ids=[rid], business_keys=[bkey],
                    report_kind="wallet",
                    review_data={"reason": "check_pending", "bkey": bkey, "check_summary": V.s(rec.get("檢核摘要")),
                                 "check": V.s(rec.get("彙總檢核"))},
                    file_sha256=file_sha256,
                )
                return {"rids": [rid], "message": msg}
            status = "success" if rid in prev else "duplicate"
            msg = "" if status == "success" else (
                f"錢包報表 {bkey} 與交易明細皆已存在，已核實略過重寫" + ("（已補齊原件）" if repaired else "")
            )
            tx.mark_item(
                status, stage="done", error_message=msg,
                target_table="Transaction Report", target_record_ids=[rid], business_keys=[bkey],
                report_kind="wallet", file_sha256=file_sha256,
            )
            return {"rids": [rid], "message": msg or f"錢包報表 {bkey} 已核實入帳"}

        upd_det = {}
        if upd_rep:
            affected_dets = tx.find_wallet_details_by_report_rids(list(upd_rep.keys())) or []
            for r in affected_dets:
                for rep_rid in V.record_ids(r.get("關聯：Transaction Report")):
                    if rep_rid in upd_rep:
                        want_b = upd_rep[rep_rid]["批次"]
                        if V.s(r.get("批次")) != want_b:
                            upd_det[r["record_id"]] = {"批次": want_b}
                        break

        new_rep_row = None
        if not head_exists:
            no = f"WLT-{acct}-{WR._day(start_d).replace('-', '')}"
            if no in exist_no:
                no = f"{no}-{WR._day(end_d).replace('-', '')}"
            new_rep_row = {
                "報表識別號": no, "賣家帳號": acct,
                "開始日期": start_d, "結束日期": end_d,
                "進帳總計": d["進帳總計"], "支出總計": d["支出總計"],
                "幣值": d["幣值"], "進帳筆數": d["進帳筆數"],
                "支出筆數": d["支出筆數"], "批次": bname,
                "結算年月KEY": d["結算年月KEY"],
            }
            if acct in shops:
                new_rep_row["關聯：賣場"] = [shops[acct]]

        if new_rep_row is not None:
            rep_rid = tx.create("Transaction Report", [new_rep_row], run_hooks=True, audit=True)[0]
            need_attach = True
        else:
            rep_rid = exist_rid[ck]
            need_attach = not tx.verify_attachment_readable("Transaction Report", rep_rid, "來源檔案")
        if upd_rep:
            tx.update("Transaction Report", upd_rep, run_hooks=True, audit=True)
        if upd_det:
            tx.update("Transaction Detail", upd_det, run_hooks=True, audit=True)
        if new_dets:
            for row in new_dets:
                row["關聯：Transaction Report"] = [rep_rid]
            tx.create("Transaction Detail", new_dets, run_hooks=True, audit=True)
        if need_attach:
            tx.attach("Transaction Report", rep_rid, "來源檔案", tmp_path, filename=disp_name)
        rec = tx.get_record("Transaction Report", rep_rid) or {}
        if V.s(rec.get("彙總檢核")) == "FAIL":
            msg = f"錢包報表 {acct}（{bname}）已寫入但彙總檢核 FAIL（{V.s(rec.get('檢核摘要'))}），請核對"
            tx.mark_item(
                "needs_review", stage="done", error_message=msg,
                target_table="Transaction Report", target_record_ids=[rep_rid], business_keys=[bkey],
                report_kind="wallet",
                review_data={"reason": "check_pending", "bkey": bkey, "check_summary": V.s(rec.get("檢核摘要")),
                             "check": V.s(rec.get("彙總檢核")), "new_details": len(new_dets)},
                file_sha256=file_sha256,
            )
            return {"rids": [rep_rid], "message": msg}
        msg = f"錢包報表 {acct}（{bname}）已寫入，新增明細 {len(new_dets)} 筆"
        tx.mark_item(
            "success", stage="done", error_message="",
            target_table="Transaction Report", target_record_ids=[rep_rid], business_keys=[bkey],
            report_kind="wallet", file_sha256=file_sha256,
        )
        return {"rids": [rep_rid], "message": msg}

    res, item_snap, batch_snap = DB.run_upload_item_transaction(
        ledger, batch_id, item_id, _tx_work, claim_version=claim_version,
        source_baseline=source_baseline,
    )
    _cache_clear()
    return _finish_tx_result("wallet", res, item_snap, batch_snap, "Transaction Report", [bkey])


# ---------- 進帳報表：單一交易內 鎖業務鍵 → 同交易查重 → 寫入＋附件 → 讀回檢核 ----------

def _process_income_payload_atomic(
    ledger, batch_id, item_id, item_row, claim_version, payload, tmp_path, disp_name, file_sha256,
    source_baseline=None,
):
    summary = payload["summary"]
    sh = payload["sheets"]
    acct = summary["賣場帳號"]
    start_d = summary["期間起"]
    end_d = summary["期間迄"]
    rep_key = summary["報表識別號"]

    sum_cols = _writable_fields_set(ledger, "T_INCSUM")
    inc_cols = _writable_fields_set(ledger, "T_INCOME")
    fee_cols = _writable_fields_set(ledger, "T_FEE")
    adj_cols = _writable_fields_set(ledger, "T_ADJ")
    det_cols = _writable_fields_set(ledger, "T_ADJD")
    DB.assert_required_upload_tables(
        {
            "Summary": sum_cols,
            "Income": inc_cols,
            "Service Fee Details": fee_cols,
            "Adjustment": adj_cols,
            "Adjustment Detail": det_cols,
        },
        ledger=ledger,
    )

    def _d10(v):
        return V.s(v)[:10].replace("-", "/")

    def _tx_work(tx):
        tx.source_file_sha256 = file_sha256
        tx.lock_business_keys([("income_report", f"{acct}|{start_d}"), ("income_acct", acct)])
        shops = tx.find_shops_by_accts([acct]) or {}
        if acct not in shops:
            raise ValueError(f"賣家帳號「{acct}」在「05 賣場」主檔查無此賣場帳號，請先至「賣場」頁面新增")

        ex_sums = tx.find_income_summaries_by_accts([acct]) or []
        exist_sum = next(
            (r for r in ex_sums if V.s(r.get("賣場帳號")) == acct and _d10(r.get("期間起")) == start_d),
            None,
        )
        inc_orders = [row.get("訂單編號") for row in sh["income"] if row.get("訂單編號")]
        have_inc = {
            (V.s(r.get("賣家帳號")), _d10(r.get("期間起")), V.s(r.get("訂單編號")), IS._seq_key(V.cell(r.get("序號"))))
            for r in (tx.find_income_by_orders(inc_orders) or [])
        }
        fee_orders = [row.get("訂單編號") for row in sh["fee"] if row.get("訂單編號")]
        have_fee = {
            (V.s(r.get("賣家帳號")), _d10(r.get("期間起")), V.s(r.get("訂單編號")))
            for r in (tx.find_service_fees_by_orders(fee_orders) or [])
        }
        ex_adjs = tx.find_adjustments_by_accts([acct]) or []
        exist_adj = next(
            (r for r in ex_adjs if V.s(r.get("賣家帳號")) == acct and _d10(r.get("期間起")) == start_d),
            None,
        )
        adj_idents = [f"{acct}_{start_d.replace('/', '')}_{int(r['序號'])}" for r in sh["adj_rows"]]
        have_det = tx.find_adjustment_details_by_idents(adj_idents) or set()

        new_inc = []
        for row in sh["income"]:
            k = (acct, start_d, row.get("訂單編號"), IS._seq_key(row.get("序號")))
            if k in have_inc:
                continue
            have_inc.add(k)
            r = dict(row)
            r.update({"賣家帳號": acct, "期間起": start_d, "期間迄": end_d, "來源檔案": disp_name})
            new_inc.append(IS._keep(r, inc_cols))

        new_fee = []
        for row in sh["fee"]:
            k = (acct, start_d, row.get("訂單編號"))
            if k in have_fee:
                continue
            have_fee.add(k)
            r = dict(row)
            r.update({"賣家帳號": acct, "期間起": start_d, "期間迄": end_d, "來源檔案": disp_name})
            new_fee.append(IS._keep(r, fee_cols))

        need_adj = bool(sh["adj_rows"] or sh["adj_total"] is not None) and exist_adj is None
        new_det = []
        for row in sh["adj_rows"]:
            ident = f"{acct}_{start_d.replace('/', '')}_{int(row['序號'])}"
            if ident in have_det:
                continue
            have_det.add(ident)
            r = dict(row)
            r.update({"識別": ident, "賣家帳號": acct, "期間起": start_d, "期間迄": end_d, "來源檔案": disp_name})
            new_det.append(IS._keep(r, det_cols))

        if exist_sum and not new_inc and not new_fee and not need_adj and not new_det:
            rid = exist_sum["record_id"]
            prev = set(item_row.get("target_record_ids") or [])
            readable = tx.verify_attachment_readable("Summary", rid, "來源檔案")
            repaired = False
            blocked_by_lock = False
            if not readable:
                try:
                    tx.attach("Summary", rid, "來源檔案", tmp_path, filename=disp_name)
                    repaired = True
                    readable = tx.verify_attachment_readable("Summary", rid, "來源檔案")
                except DB.MonthLockedError:
                    blocked_by_lock = True
                    readable = False
                except Exception:
                    readable = False
            if not readable:
                msg = f"進帳報表 {rep_key} 與明細已存在，但月份已關帳，原件缺失不可自動補件或改動帳務欄位，待人工處理" if blocked_by_lock else f"進帳報表 {rep_key} 與明細已存在，但原件缺失且補件失敗，待處理"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="Summary", target_record_ids=[rid], business_keys=[rep_key],
                    report_kind="income",
                    review_data={"reason": "attachment_missing", "rep_key": rep_key, "existing_record_id": rid},
                    file_sha256=file_sha256,
                )
                return {"rids": [rid], "message": msg}
            rec = tx.get_record("Summary", rid) or {}
            if V.s(rec.get("彙總檢核")) == "FAIL":
                msg = f"進帳報表 {rep_key} 已存在但彙總檢核 FAIL（{V.s(rec.get('檢核摘要'))}）"
                tx.mark_item(
                    "needs_review", stage="done", error_message=msg,
                    target_table="Summary", target_record_ids=[rid], business_keys=[rep_key],
                    report_kind="income",
                    review_data={"reason": "check_pending", "rep_key": rep_key,
                                 "check_summary": V.s(rec.get("檢核摘要")), "check": V.s(rec.get("彙總檢核"))},
                    file_sha256=file_sha256,
                )
                return {"rids": [rid], "message": msg}
            status = "success" if rid in prev else "duplicate"
            msg = "" if status == "success" else (
                f"進帳報表 {rep_key} 與所有明細已存在，已核實略過重寫" + ("（已補齊原件）" if repaired else "")
            )
            tx.mark_item(
                status, stage="done", error_message=msg,
                target_table="Summary", target_record_ids=[rid], business_keys=[rep_key],
                report_kind="income", file_sha256=file_sha256,
            )
            return {"rids": [rid], "message": msg or f"進帳報表 {rep_key} 已核實入帳"}

        sum_row = None
        if not exist_sum:
            sum_row = {k: v for k, v in summary.items() if k in sum_cols and v is not None}
            sum_row["關聯：賣場"] = [shops[acct]]

        if sum_row is not None:
            sum_rid = tx.create("Summary", [sum_row], run_hooks=True, audit=True)[0]
            need_attach = True
        else:
            sum_rid = exist_sum["record_id"]
            need_attach = not tx.verify_attachment_readable("Summary", sum_rid, "來源檔案")

        if new_inc:
            for r in new_inc:
                r["關聯：進帳報表"] = [sum_rid]
            tx.create("Income", new_inc, run_hooks=True, audit=True)
        if new_fee:
            for r in new_fee:
                r["關聯：進帳報表"] = [sum_rid]
            tx.create("Service Fee Details", new_fee, run_hooks=True, audit=True)

        adj_rid = exist_adj["record_id"] if exist_adj else None
        if need_adj:
            arow = IS._keep(
                {
                    "賣家帳號": acct, "期間起": start_d, "期間迄": end_d,
                    "來源檔案": disp_name, "關聯：進帳報表": [sum_rid],
                },
                adj_cols,
            )
            adj_rid = tx.create("Adjustment", [arow], run_hooks=True, audit=True)[0]
        if new_det:
            for r in new_det:
                if adj_rid:
                    r["關聯：Adjustment"] = [adj_rid]
            tx.create("Adjustment Detail", new_det, run_hooks=True, audit=True)
        if need_attach:
            tx.attach("Summary", sum_rid, "來源檔案", tmp_path, filename=disp_name)

        rec = tx.get_record("Summary", sum_rid) or {}
        if V.s(rec.get("彙總檢核")) == "FAIL":
            msg = (
                f"進帳報表 {rep_key} 已寫入（Income +{len(new_inc)} / Fee +{len(new_fee)} / Adj +{len(new_det)}）"
                f"但彙總檢核 FAIL（{V.s(rec.get('檢核摘要'))}），請核對"
            )
            tx.mark_item(
                "needs_review", stage="done", error_message=msg,
                target_table="Summary", target_record_ids=[sum_rid], business_keys=[rep_key],
                report_kind="income",
                review_data={
                    "reason": "check_pending", "rep_key": rep_key,
                    "check_summary": V.s(rec.get("檢核摘要")), "check": V.s(rec.get("彙總檢核")),
                    "new_income": len(new_inc), "new_fee": len(new_fee), "new_adj": len(new_det),
                },
                file_sha256=file_sha256,
            )
            return {"rids": [sum_rid], "message": msg}
        msg = f"進帳報表 {rep_key} 已寫入（Income +{len(new_inc)} / Fee +{len(new_fee)} / Adj +{len(new_det)}）"
        tx.mark_item(
            "success", stage="done", error_message="",
            target_table="Summary", target_record_ids=[sum_rid], business_keys=[rep_key],
            report_kind="income", file_sha256=file_sha256,
        )
        return {"rids": [sum_rid], "message": msg}

    res, item_snap, batch_snap = DB.run_upload_item_transaction(
        ledger, batch_id, item_id, _tx_work, claim_version=claim_version,
        source_baseline=source_baseline,
    )
    _cache_clear()
    return _finish_tx_result("income", res, item_snap, batch_snap, "Summary", [rep_key])


def _validate_tax_prepared(ledger, parsed, tmp_path, disp_name):
    """解析稅單並於寫入前完成欄位/統編/納稅義務人準備與格式驗證，回傳 (fields, no)。"""
    no = V.s(parsed.get("稅單號碼")).strip()
    if not re.fullmatch(r"A[A-Z]I[0-9A-Z]{11}", no):
        raise ValueError("稅單號碼缺失或格式不符，無法判斷是否重複，未寫入")
    parsed["稅單號碼"] = no
    fields = {k: v for k, v in parsed.items() if not k.startswith("_") and v is not None}
    ym = re.sub(r"[^0-9]", "", parsed.get("進口年月") or "")[:6]
    fields["報表識別號"] = f"TAX-{no}-{ym}" if ym else f"TAX-{no}"

    valid_cols = _writable_fields_set(ledger, "T_TAX")
    DB.assert_required_upload_fields("12 稅單明細", writable_cols=valid_cols, ledger=ledger)
    if valid_cols:
        fields = {k: v for k, v in fields.items() if k in valid_cols}

    comp_idx, personal_idx = _get_tax_company_lookups(ledger)
    orig_name = TR.chinese_name(parsed.get("納稅義務人"))
    code8 = TR.tax_id(parsed.get("統一編號"))
    if code8:
        names = comp_idx.get(code8, set())
        if len(names) == 1:
            taxpayer = next(iter(names))
        elif names:
            raise ValueError(f"統編 {code8} 對應多個中文名稱，請核對「01 公司」")
        elif orig_name:
            taxpayer = orig_name
        else:
            raise ValueError(f"統編 {code8} 在「01 公司」查無中文名稱，請補齊公司資料")
    elif orig_name:
        taxpayer = orig_name
    else:
        raise ValueError("未取得中文納稅義務人及有效的 8 碼統一編號")

    fields["納稅義務人"] = taxpayer
    if "*" in V.s(fields.get("統一編號")):
        unmasked = TR.resolve_personal_id(fields.get("統一編號"), taxpayer, personal_idx)
        if unmasked:
            fields["統一編號"] = unmasked

    val_rec = dict(parsed)
    val_rec.update(fields)
    ok_val, errs = tax_parse.validate(val_rec)
    if not ok_val:
        raise ValueError("稅單格式驗證未通過：" + "；".join(errs[:6]))
    return fields, no, (orig_name or "")


def process_upload_item(
    ledger,
    batch_id,
    item_id,
    raw_bytes=None,
    lease_id="",
    lease_token="",
    is_retry=False,
    keep_running=True,
    raw_b64=None,
    allow_changed=False,
    confirm_token="",
    confirm_meta=None,
    confirm_sha256="",
    expected_rel_path=None,
    pre_claimed=None,
    rebind_id="",
):
    """處理單一上傳明細（claim 後才讀來源、租約續約、claim_version、來源變更確認、單檔原子交易）。"""
    del keep_running  # 伺服器自行決定批次狀態，不接受用戶端宣告
    with _ITEM_SEMAPHORE:
        # 提交結果不明者先有界重新核對；未確認回滾前不得 claim、不得宣稱已入帳
        try:
            wres = DB.resolve_upload_commit_watch(ledger, batch_id, item_id)
        except Exception:
            wres = {"outcome": "unknown"}
        if wres.get("outcome") == "unknown":
            info = {}
            try:
                info = DB.inspect_upload_item(ledger, batch_id, item_id) or {}
            except Exception:
                pass
            itn = info.get("item") or {}
            if itn.get("status") not in ("success", "duplicate", "needs_review"):
                msg = "ERR_COMMIT_UNKNOWN｜提交結果尚待核對，原件已保留；尚未確認回滾前不可重試，請稍後再次核對或查看上傳歷史"
                return {
                    "ok": False, "status": itn.get("status") or "running",
                    "pending_verification": True, "code": "ERR_COMMIT_UNKNOWN",
                    "error": msg, "message": msg, "item": itn or None, "batch": info.get("batch"),
                }
        if pre_claimed is not None:
            claim = pre_claimed
        else:
            if raw_b64 is not None:
                try:
                    raw_bytes = base64.b64decode(raw_b64)
                except Exception:
                    raise ValueError("base64 解碼失敗")
                raw_b64 = None
            claim = DB.claim_upload_batch_item(
                ledger, batch_id, item_id, server_run_id=SERVER_RUN_ID, is_retry=is_retry
            )
        if claim.get("pending_verification"):
            info = {}
            try:
                info = DB.inspect_upload_item(ledger, batch_id, item_id) or {}
            except Exception:
                pass
            itn = info.get("item") or {}
            msg = "ERR_COMMIT_UNKNOWN｜提交結果尚待核對，原件已保留；尚未確認回滾前不可重試"
            return {
                "ok": False, "status": itn.get("status") or "running",
                "pending_verification": True, "code": "ERR_COMMIT_UNKNOWN",
                "error": msg, "message": msg, "item": itn or None, "batch": info.get("batch"),
            }
        item_row = claim["item"]
        if claim.get("already_done"):
            return {
                "ok": True, "skipped": True, "already_done": True,
                "status": item_row["status"], "item": item_row,
                "message": "該檔案先前已入帳，自動略過",
            }
        if claim.get("already_running"):
            return {
                "ok": True, "skipped": True, "already_running": True,
                "status": "running", "item": item_row,
                "message": "該檔案正在處理中，已防止重複提交",
            }
        if claim.get("cancelled"):
            return {
                "ok": True, "skipped": True, "cancelled": True,
                "status": item_row["status"], "item": item_row,
                "message": "批次已取消，未處理此檔案",
            }

        claim_version = int(item_row.get("claim_version") or 0)
        rel_path = item_row["relative_path"]
        disp_name = _safe_display_name(item_row.get("file_name") or os.path.basename(rel_path))
        tmp_dir = None
        cur_stage = "scanning"
        lease_stop = threading.Event()

        def _lease_loop():
            interval = max(5, min(30, int(DB.UPLOAD_LEASE_SECONDS) // 4))
            while not lease_stop.wait(interval):
                try:
                    if not DB.renew_upload_item_lease(ledger, batch_id, item_id, claim_version):
                        break
                except Exception:
                    pass

        lease_thread = threading.Thread(target=_lease_loop, name="upload-lease", daemon=True)
        lease_thread.start()
        file_sha256 = ""
        accepted_baseline = None
        try:
            if not C._valid_upload_name(disp_name):
                raise ValueError("檔名包含不支援字元或格式不符")
            if raw_bytes is None:
                if not (lease_id and lease_token):
                    raise ValueError("缺少檔案內容或本機分段授權（若已重整或重啟，請重新選取來源資料夾核對）")
                raw_bytes, _ = FOLDER_SESSIONS.read_leased_file(
                    lease_id, lease_token, expected_rel_path=expected_rel_path or rel_path
                )
            if not raw_bytes:
                raise ValueError("檔案內容為空")
            if len(raw_bytes) > C.MAX_UPLOAD:
                raise ValueError("檔案大小超過 20 MB 上限")
            file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            stored_size = int(item_row.get("file_size") or 0)
            stored_sha = _valid_sha_hex(item_row.get("file_sha256"))
            source_confirmed = False
            meta = confirm_meta or {}
            meta_size_val = meta.get("file_size")
            meta_mtime_val = meta.get("file_mtime_ms")
            meta_fp_raw = str(meta.get("file_fingerprint") or "").strip()
            has_meta_fp = bool(meta_fp_raw) or (
                meta_mtime_val not in (None, "") and int(meta_mtime_val or 0) > 0
            )
            meta_size = int(meta_size_val) if meta_size_val not in (None, "") else len(raw_bytes)
            meta_mtime = int(meta_mtime_val or 0) if has_meta_fp else 0
            meta_fp = meta_fp_raw if meta_fp_raw else (f"{meta_size}:{meta_mtime}" if has_meta_fp else "")
            cl = _classify_source_change(item_row, {
                "file_size": len(raw_bytes),
                "file_mtime_ms": meta_mtime,
                "file_fingerprint": meta_fp if has_meta_fp else "",
                "file_sha256": file_sha256,
            })
            source_changed = cl.get("match") is False
            claim_info = claim or {}
            # 可信重試判定：不信任用戶端 is_retry/allow_changed/是否帶識別；依項目在資料庫的狀態與既有摘要判定
            content_matches_old = bool(
                stored_sha and file_sha256 == stored_sha
                and (not stored_size or len(raw_bytes) == stored_size)
            )
            first_attempt = bool(claim_info.get("first_attempt", False))
            rebind_required_flag = bool(item_row.get("rebind_required", False))
            # 已進入來源重綁或非首次處理且無可信且一致的舊摘要：強制驗證本次核對綁定與實際 SHA
            binding_required = (not content_matches_old) and (rebind_required_flag or not first_attempt)
            need_token_verify = bool(
                rebind_id or confirm_token or binding_required or (source_changed and allow_changed)
            )
            token_verified = False
            if need_token_verify:
                if not rebind_id or not has_meta_fp or meta_size != len(raw_bytes):
                    raise SourceMismatchError(
                        "來源檔案在本次核對後已再變更，請重新核對來源", code="ERR_CONFIRM_REQUIRED"
                    )
                if not REBIND_SESSIONS.verify_confirm_token(
                    confirm_token, rebind_id, batch_id, item_id, meta_fp, file_sha256
                ):
                    raise SourceMismatchError(
                        "來源檔案內容與本次核對摘要不符或核對已失效，請重新核對來源後再重試",
                        code="ERR_CONFIRM_REQUIRED",
                    )
                token_verified = True
            if source_changed:
                if not allow_changed:
                    code = "ERR_SOURCE_CHANGED" if cl.get("rule") in ("size", "fingerprint", "mtime") else "ERR_SOURCE_SHA_MISMATCH"
                    msg = (
                        f"檔案大小與清單紀錄不符（清單 {stored_size} B／實傳 {len(raw_bytes)} B），請重新核對來源"
                        if cl.get("rule") in ("size", "fingerprint", "mtime")
                        else "檔案內容雜湊與先前處理紀錄不同，請重新核對差異後再重試"
                    )
                    raise SourceMismatchError(msg, code=code)
                if not token_verified:
                    raise SourceMismatchError(
                        "來源檔案變更尚未經本次核對綁定確認，請重新選取來源核對後再重試",
                        code="ERR_CONFIRM_REQUIRED",
                    )
                source_confirmed = True
            if token_verified and file_sha256 and meta_fp:
                accepted_baseline = {
                    "file_size": len(raw_bytes),
                    "file_mtime_ms": meta_mtime,
                    "file_fingerprint": meta_fp,
                    "file_sha256": file_sha256,
                }

            tmp_dir = tempfile.mkdtemp(prefix="upitem_", dir=C.UPLOAD_DIR)
            tmp_path = C._safe_join(tmp_dir, disp_name)
            with open(tmp_path, "wb") as fp:
                fp.write(raw_bytes)
            raw_bytes = None

            ext = os.path.splitext(disp_name)[1].lower()
            if ext not in UPLOAD_ALLOW_EXTS:
                raise ValueError(f"不支援的副檔名：{ext or '(無)'}")

            cur_stage = "parsing"
            if ext == ".pdf":
                kind_hint = detect_report_kind_by_name(disp_name)
                if kind_hint == "tax":
                    parsed, _engine = _parse_tax_pdf_single(tmp_path)
                    fields, no, raw_taxpayer = _validate_tax_prepared(ledger, parsed, tmp_path, disp_name)
                    cur_stage = "writing"
                    res = _process_tax_prepared_atomic(
                        ledger, batch_id, item_id, item_row, claim_version,
                        fields, no, parsed, tmp_path, disp_name, file_sha256,
                        raw_taxpayer=raw_taxpayer, source_baseline=accepted_baseline,
                    )
                else:
                    fields_raw, details_raw, _warns, _eng = _parse_settlement_pdf_single(tmp_path)
                    _good, probs = FV.validate(fields_raw, FV.SETTLEMENT_RULES)
                    if probs:
                        msg = "；".join(f"{x['field']}｜{x['msg']}" for x in probs[:5])
                        raise ValueError(f"對帳單格式驗證未通過：{msg}")
                    acct = str(fields_raw.get("賣場帳號") or "").strip()
                    serial = str(fields_raw.get("銷帳序號") or "").strip()
                    rep_key = f"STL-{acct}-{serial}".strip("-")
                    sum_cols = _writable_fields_set(ledger, "T_STL")
                    det_cols = _writable_fields_set(ledger, "T_STD")
                    cur_stage = "writing"
                    res = _process_settlement_prepared_atomic(
                        ledger, batch_id, item_id, item_row, claim_version,
                        fields_raw, details_raw, acct, serial, rep_key,
                        tmp_path, disp_name, file_sha256, sum_cols, det_cols,
                        source_baseline=accepted_baseline,
                    )
                return {"ok": True, **res}

            # Excel：單次開檔單程解析
            kind, payload, perr = parse_xlsx_single_pass(tmp_path)
            if perr or payload is None:
                raise ValueError(perr or "無法辨識 Excel 報表內容")
            if kind == "income":
                sh = payload.get("sheets") or {}
                if sh.get("income_err"):
                    raise ValueError("進帳報表解析錯誤：" + str(sh["income_err"]))
                summ = payload.get("summary") or {}
                if not summ.get("賣場帳號") or not summ.get("期間起") or not summ.get("期間迄"):
                    raise ValueError("進帳報表 Summary 缺少賣場帳號或期間")
            elif kind == "wallet":
                if not payload.get("賣家帳號") or not payload.get("開始日期"):
                    raise ValueError("錢包報表缺少賣家帳號或開始日期")
            cur_stage = "writing"
            if kind == "wallet":
                res = _process_wallet_payload_atomic(
                    ledger, batch_id, item_id, item_row, claim_version,
                    payload, tmp_path, disp_name, file_sha256,
                    source_baseline=accepted_baseline,
                )
            elif kind == "income":
                res = _process_income_payload_atomic(
                    ledger, batch_id, item_id, item_row, claim_version,
                    payload, tmp_path, disp_name, file_sha256,
                    source_baseline=accepted_baseline,
                )
            else:
                raise ValueError("不是錢包報表也不是進帳報表")
            return {"ok": True, **res}

        except DB.MultipleLedgersError:
            raise
        except DB.StaleClaimError:
            return {
                "ok": False, "status": "stale", "skipped": True,
                "message": "該檔案已被較新的重試工作接管或已終結，略過本次過期結果",
            }
        except DB.CommitOutcomeUnknownError as exc:
            info = {}
            try:
                info = DB.inspect_upload_item(ledger, batch_id, item_id) or {}
            except Exception:
                pass
            it_now = info.get("item") or {}
            if it_now.get("status") in ("success", "duplicate", "needs_review"):
                return {
                    "ok": True, "status": it_now["status"], "recovered_commit": True,
                    "message": it_now.get("error_message") or "提交結果經核對已確認完成",
                    "item": it_now, "batch": info.get("batch"),
                }
            code = "ERR_COMMIT_UNKNOWN"
            msg = f"{code}｜{disp_name}｜提交結果尚待核對，原件已保留；尚未確認回滾前不可重試"
            # 不宣稱已入帳、不改寫終態；保留 running 與 watch，稍後由有界核對確認回滾後才轉可重試
            return {
                "ok": False, "status": it_now.get("status") or "running",
                "pending_verification": True, "code": code,
                "stage": cur_stage, "error": msg, "message": msg,
                "item": it_now or None, "batch": info.get("batch"),
            }
        except Exception as exc:
            code = _error_code(exc)
            safe_err = sanitize_error_message(exc)
            msg = f"{code}｜{disp_name}｜{safe_err}" if safe_err else f"{code}｜{disp_name}"
            status = "needs_review" if code == "ERR_DUPLICATE_KEY" else "failed"
            # 來源驗證未通過時保留原 fingerprint／SHA，不得把被拒絕的候選寫成新基準
            mark_sha = "" if isinstance(exc, SourceMismatchError) else file_sha256
            keep_baseline = None if isinstance(exc, SourceMismatchError) else accepted_baseline
            try:
                upd = DB.mark_upload_batch_item_result(
                    ledger, batch_id, item_id, status=status, stage=cur_stage,
                    error_message=msg, claim_version=claim_version, file_sha256=mark_sha,
                    source_baseline=keep_baseline,
                )
                item_snap = upd["item"]
                batch_snap = upd["batch"]
            except DB.StaleClaimError:
                return {
                    "ok": False, "status": "stale", "skipped": True,
                    "message": "該檔案已被較新的重試工作接管或已終結，略過本次過期結果",
                }
            except Exception:
                item_snap = None
                batch_snap = None
            return {
                "ok": status == "needs_review", "status": status, "error": msg, "code": code,
                "stage": cur_stage, "message": msg, "item": item_snap, "batch": batch_snap,
            }
        finally:
            lease_stop.set()
            try:
                lease_thread.join(timeout=1.0)
            except RuntimeError:
                pass
            raw_bytes = None
            raw_b64 = None
            if tmp_dir and os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)

def _build_local_invalid_items(sess):
    """把掃描階段略過但屬報表格式的項目（空檔、過大、壞名、無法讀取）轉為 failed/scanning 持久明細。"""
    out = []
    for inv in (sess.get("invalid_entries") or ()):
        reason = str(inv.get("reason") or "掃描失敗")
        fname = _safe_display_name(inv.get("file_name") or "")
        rel = _safe_display_rel(inv.get("relative_path") or fname)
        out.append({
            "relative_path": rel,
            "file_name": fname,
            "file_size": int(inv.get("file_size") or 0),
            "file_mtime_ms": int(inv.get("file_mtime_ms") or 0),
            "file_fingerprint": str(inv.get("file_fingerprint") or ""),
            "report_kind": str(inv.get("report_kind") or "unknown"),
            "status": "failed",
            "stage": "scanning",
            "error_message": f"ERR_SCAN_FAILED｜{fname}｜掃描失敗：{reason}",
        })
    return out


def register_local_session_to_batch(ledger, session_id, segment_size=UPLOAD_DEFAULT_SEGMENT_SIZE, note=""):
    """將本機資料夾會話以有界分段註冊進 PostgreSQL 批次（含掃描失敗項目），註冊完成立即封存清單。"""
    sess = FOLDER_SESSIONS.get_session(session_id)
    if not sess:
        raise ValueError("本機資料夾選取會話已失效，請重新選取資料夾")
    seg_size = max(1, min(UPLOAD_MAX_SEGMENT_SIZE, int(segment_size or UPLOAD_DEFAULT_SEGMENT_SIZE)))
    entries = sess["entries"]
    invalid_items = _build_local_invalid_items(sess)
    expected_total = len(entries) + len(invalid_items)
    sk = sess.get("skipped_summary") or {}
    note_txt = note or ""
    if not note_txt and any(int(sk.get(k) or 0) for k in ("ignored", "invalid", "unreadable")):
        note_txt = (
            f"掃描摘要：略過其他格式 {int(sk.get('ignored') or 0)}、"
            f"不符規格 {int(sk.get('invalid') or 0)}、無法讀取 {int(sk.get('unreadable') or 0)}"
        )[:300]
    batch = DB.create_upload_batch(
        ledger,
        source_mode="local_folder",
        source_label=sess["root_name"],
        segment_size=seg_size,
        server_run_id=SERVER_RUN_ID,
        note=note_txt,
        expected_total=expected_total,
        manifest_sealed=False,
    )
    bid = batch["batch_id"]
    for off in range(0, len(entries), seg_size):
        chunk = entries[off: off + seg_size]
        res = DB.register_upload_batch_items(ledger, bid, chunk, server_run_id=SERVER_RUN_ID)
        batch = res["batch"]
    for off in range(0, len(invalid_items), seg_size):
        chunk = invalid_items[off: off + seg_size]
        res = DB.register_upload_batch_items(ledger, bid, chunk, server_run_id=SERVER_RUN_ID)
        batch = res["batch"]
    batch = DB.seal_upload_batch_manifest(ledger, bid, expected_total=expected_total)
    if expected_total == 0:
        batch = DB.finalize_upload_batch(ledger, bid, mark_cancelled=False)
    return batch


def process_local_batch_segment(
    ledger,
    batch_id,
    session_id,
    segment_size=UPLOAD_DEFAULT_SEGMENT_SIZE,
    statuses=("pending",),
    is_retry=False,
    max_workers=None,
    rel_map=None,
    after_seq=0,
    rebind_id="",
    allow_changed=False,
    confirm_tokens=None,
):
    """以有限併發、背壓與 after_seq 單調游標推進本機資料夾批次的下一段。

    - 先對每檔 claim，再以同一 claim 讀取授權來源與處理（讀取／缺 token 錯誤都受版本與 running 條件保護）；
    - rebind_id 由核對端點簽發，伺服器保存對應；確認變更需逐 item 的 confirm_token 綁定本次候選；
    - 逐檔 try/except 隔離錯誤，段末 finally 立即回收授權鍵。
    """
    seg_size = max(1, min(UPLOAD_MAX_SEGMENT_SIZE, int(segment_size or UPLOAD_DEFAULT_SEGMENT_SIZE)))
    workers = max(1, min(UPLOAD_MAX_CONCURRENCY, int(max_workers or UPLOAD_MAX_CONCURRENCY)))
    cur_after = max(0, int(after_seq or 0))
    confirm_tokens = confirm_tokens if isinstance(confirm_tokens, dict) else {}

    rb_source_bindings = None
    if rebind_id:
        ctx = REBIND_SESSIONS.get_local_segment_context(rebind_id, batch_id, session_id=session_id)
        session_id = ctx["session_id"]
        rel_map = ctx["rel_map"]
        rb_source_bindings = ctx["source_bindings"]
        if ctx["has_changed"] and not allow_changed:
            raise ValueError("部分來源檔案內容或時間與原紀錄不同，請先確認差異後再重試")

    raw_items = DB.list_upload_batch_items_by_status(
        ledger, batch_id, statuses=statuses, limit=seg_size, offset=0, after_seq=cur_after
    )
    if not raw_items:
        batch = DB.finalize_upload_batch(ledger, batch_id, mark_cancelled=False)
        return {
            "ok": True, "processed": 0, "has_more": False,
            "next_after_seq": cur_after, "results": [], "batch": batch,
        }

    next_after = max(int(it.get("seq") or 0) for it in raw_items)
    items = [it for it in raw_items if it["relative_path"] in rel_map] if rel_map is not None else raw_items

    with _SEGMENT_SEMAPHORE:
        target_rels = [rel_map[it["relative_path"]] if rel_map is not None else it["relative_path"] for it in items]
        lease_id, tokens = FOLDER_SESSIONS.acquire_segment_lease(session_id, target_rels) if target_rels else ("", {})
        results = []
        try:
            def _run_one(it):
                sess_rel = rel_map[it["relative_path"]] if rel_map is not None else it["relative_path"]
                disp = _safe_display_name(it.get("file_name") or os.path.basename(it["relative_path"]))
                claim = None
                try:
                    try:
                        wres = DB.resolve_upload_commit_watch(ledger, batch_id, it["item_id"])
                    except Exception:
                        wres = {"outcome": "unknown"}
                    if wres.get("outcome") == "unknown":
                        info = {}
                        try:
                            info = DB.inspect_upload_item(ledger, batch_id, it["item_id"]) or {}
                        except Exception:
                            pass
                        itn = info.get("item") or {}
                        if itn.get("status") not in ("success", "duplicate", "needs_review"):
                            msg = "ERR_COMMIT_UNKNOWN｜提交結果尚待核對，原件已保留；尚未確認回滾前不可重試"
                            return {
                                "ok": False, "item_id": it["item_id"], "relative_path": it["relative_path"],
                                "status": itn.get("status") or "running", "pending_verification": True,
                                "code": "ERR_COMMIT_UNKNOWN", "message": msg, "item": itn or None,
                                "batch": info.get("batch"),
                            }
                    claim = DB.claim_upload_batch_item(
                        ledger, batch_id, it["item_id"], server_run_id=SERVER_RUN_ID, is_retry=is_retry
                    )
                    if claim.get("pending_verification"):
                        msg = "ERR_COMMIT_UNKNOWN｜提交結果尚待核對，原件已保留；尚未確認回滾前不可重試"
                        return {
                            "ok": False, "item_id": it["item_id"], "relative_path": it["relative_path"],
                            "status": "running", "pending_verification": True,
                            "code": "ERR_COMMIT_UNKNOWN", "message": msg,
                        }
                    if claim.get("already_done"):
                        return {
                            "ok": True, "skipped": True, "item_id": it["item_id"],
                            "relative_path": it["relative_path"], "status": claim["item"]["status"],
                            "message": "該檔案已入帳／終結，略過",
                        }
                    if claim.get("already_running"):
                        return {
                            "ok": True, "skipped": True, "item_id": it["item_id"],
                            "relative_path": it["relative_path"], "status": "running",
                            "message": "該檔案正在處理中，已防止重複提交",
                        }
                    if claim.get("cancelled"):
                        return {
                            "ok": True, "skipped": True, "item_id": it["item_id"],
                            "relative_path": it["relative_path"], "status": claim["item"]["status"],
                            "message": "批次已取消，未處理此檔案",
                        }
                    cv = int(claim["item"].get("claim_version") or 0)
                    tok = tokens.get(sess_rel, "")
                    if not tok:
                        msg = f"ERR_SCAN_FAILED｜{disp}｜重新選取的資料夾找不到對應檔案，請確認來源"
                        upd = DB.mark_upload_batch_item_result(
                            ledger, batch_id, it["item_id"], status="failed", stage="scanning",
                            error_message=msg, claim_version=cv,
                        )
                        return {
                            "ok": False, "item_id": it["item_id"], "relative_path": it["relative_path"],
                            "status": "failed", "error": msg, "message": msg,
                            "item": upd["item"], "batch": upd["batch"],
                        }
                    entry = FOLDER_SESSIONS.get_entry(session_id, sess_rel) or {}
                    confirm_meta = None
                    if entry:
                        new_size = int(entry.get("file_size") or 0)
                        new_mtime = int(entry.get("file_mtime_ms") or 0)
                        meta_fp = str(entry.get("file_fingerprint") or f"{new_size}:{new_mtime}")
                        confirm_meta = {
                            "file_size": new_size, "file_mtime_ms": new_mtime,
                            "file_fingerprint": meta_fp,
                        }
                    # 所有已配對重綁明細逐段簽發摘要驗證憑證（含 changed=0 與無舊 SHA）；新登記項目仍以首次處理雜湊為基準
                    source_bind = None
                    if rebind_id:
                        source_bind = (rb_source_bindings or {}).get(it["item_id"])
                        if source_bind is None:
                            msg = f"ERR_CONFIRM_REQUIRED｜{disp}｜重綁明細缺少本次核對來源摘要，請重新核對來源"
                            upd = DB.mark_upload_batch_item_result(
                                ledger, batch_id, it["item_id"], status="failed", stage="scanning",
                                error_message=msg, claim_version=cv,
                            )
                            return {
                                "ok": False, "item_id": it["item_id"],
                                "relative_path": it["relative_path"], "status": "failed",
                                "message": msg, "error": msg,
                                "item": upd["item"], "batch": upd["batch"],
                            }
                    ctoken = ""
                    pass_rebind_id = ""
                    if source_bind is not None:
                        bsha = _valid_sha_hex(source_bind.get("file_sha256"))
                        if not bsha:
                            msg = f"ERR_CONFIRM_REQUIRED｜{disp}｜本次核對未取得來源內容摘要，請重新核對來源"
                            upd = DB.mark_upload_batch_item_result(
                                ledger, batch_id, it["item_id"], status="failed", stage="scanning",
                                error_message=msg, claim_version=cv,
                            )
                            return {
                                "ok": False, "item_id": it["item_id"],
                                "relative_path": it["relative_path"], "status": "failed",
                                "message": msg, "error": msg,
                                "item": upd["item"], "batch": upd["batch"],
                            }
                        ctoken = REBIND_SESSIONS.issue_confirm_token(
                            rebind_id, batch_id, it["item_id"],
                            str(source_bind.get("file_fingerprint") or ""), bsha,
                        )
                        pass_rebind_id = rebind_id
                    r = process_upload_item(
                        ledger, batch_id, it["item_id"],
                        lease_id=lease_id, lease_token=tok, expected_rel_path=sess_rel,
                        is_retry=is_retry, allow_changed=bool(allow_changed),
                        confirm_token=ctoken,
                        confirm_meta=confirm_meta, pre_claimed=claim, rebind_id=pass_rebind_id,
                    )
                    return {
                        "ok": bool(r.get("ok")),
                        "item_id": it["item_id"],
                        "relative_path": it["relative_path"],
                        "report_kind": r.get("report_kind") or it.get("report_kind") or "",
                        "status": r.get("status"),
                        "stage": r.get("stage"),
                        "message": r.get("message") or r.get("error") or "",
                    }
                except Exception as exc:
                    code = _error_code(exc)
                    safe = sanitize_error_message(exc)
                    msg = f"{code}｜{disp}｜{safe}" if safe else f"{code}｜{disp}"
                    cv_err = None
                    if claim and claim.get("claimed"):
                        cv_err = int(claim["item"].get("claim_version") or 0)
                    try:
                        if cv_err is None:
                            info = DB.inspect_upload_item(ledger, batch_id, it["item_id"])
                            if (info.get("item") or {}).get("status") in ("success", "duplicate"):
                                return {"ok": True, "skipped": True, "item_id": it["item_id"],
                                        "relative_path": it["relative_path"],
                                        "status": info["item"]["status"], "message": "該檔案已終結，略過"}
                        upd = DB.mark_upload_batch_item_result(
                            ledger, batch_id, it["item_id"], status="failed", stage="scanning",
                            error_message=msg, claim_version=cv_err,
                        )
                        return {
                            "ok": False, "item_id": it["item_id"], "relative_path": it["relative_path"],
                            "status": "failed", "error": msg, "message": msg,
                            "item": upd["item"], "batch": upd["batch"],
                        }
                    except DB.StaleClaimError:
                        return {"ok": False, "skipped": True, "status": "stale", "item_id": it["item_id"],
                                "relative_path": it["relative_path"], "message": "該檔案已由較新工作接管或終結，略過過期結果"}
                    except Exception:
                        return {
                            "ok": False, "item_id": it["item_id"], "relative_path": it["relative_path"],
                            "status": "failed", "error": msg, "message": msg,
                        }

            if workers == 1 or len(items) <= 1:
                for it in items:
                    results.append(_run_one(it))
            else:
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = [ex.submit(_run_one, it) for it in items]
                    for fut in as_completed(futs):
                        try:
                            results.append(fut.result())
                        except Exception as exc:
                            results.append({"ok": False, "status": "failed", "message": sanitize_error_message(exc)})
        finally:
            if lease_id:
                FOLDER_SESSIONS.release_segment_lease(lease_id)

        rem = DB.list_upload_batch_items_by_status(
            ledger, batch_id, statuses=statuses, limit=1, offset=0, after_seq=next_after
        )
        has_more = bool(rem)
        if not has_more:
            batch = DB.finalize_upload_batch(ledger, batch_id, mark_cancelled=False)
        else:
            batch = DB.get_upload_batch_snapshot(ledger, batch_id)
        return {
            "ok": True,
            "processed": len(results),
            "has_more": has_more,
            "next_after_seq": next_after,
            "results": results,
            "batch": batch,
        }

_REBIND_TTL = 2 * 3600
_REBIND_MAX_SESSIONS = 16
_REBIND_MAX_CANDIDATES = 250_000
_RETRY_REBIND_STATUSES = ("failed", "interrupted", "pending")


def _valid_sha_hex(v):
    s = str(v or '').strip().lower()
    return s if re.fullmatch(r"[0-9a-f]{64}", s) else ""


def _classify_source_change(item, cand):
    """預覽與執行共用之來源比對規則：

    - 已有舊 SHA：必須以候選內容 SHA 比對（同大小同時間不同內容也必須判差異；同 SHA 僅時間變化不算差異）；
    - 未有舊 SHA（從未處理項目）：以大小與完整 fingerprint（大小:時間）比對，不同即需明確確認；
    - 若需要候選 SHA 但尚未取得，回傳 match=None 要求先取得 SHA，不得直接視為相同。
    """
    old_size = int(item.get("file_size") or 0)
    old_sha = _valid_sha_hex(item.get("file_sha256"))
    old_fp = str(item.get("file_fingerprint") or "").strip()
    old_mtime = int(item.get("file_mtime_ms") or 0)
    csize = int(cand.get("file_size") or 0)
    csha = _valid_sha_hex(cand.get("file_sha256"))
    cfp = str(cand.get("file_fingerprint") or "").strip()
    cmtime = int(cand.get("file_mtime_ms") or 0)
    if old_sha:
        if not csha:
            return {"match": None, "needs_hash": True, "rule": "sha_required"}
        if old_size and csize != old_size:
            return {"match": False, "needs_hash": False, "rule": "size"}
        return {"match": csha == old_sha, "needs_hash": False, "rule": "sha"}
    if old_size and csize != old_size:
        return {"match": False, "needs_hash": False, "rule": "size"}
    if old_fp and cfp:
        return {"match": old_fp == cfp, "needs_hash": False, "rule": "fingerprint"}
    if old_mtime and cmtime:
        return {"match": old_mtime == cmtime, "needs_hash": False, "rule": "mtime"}
    return {"match": True, "needs_hash": False, "rule": "default"}


class RebindSessionManager:
    """伺服器端核對會話：分頁候選／配對／差異／未註冊清單、TTL 定時回收、會話級無狀態 HMAC 確認憑證。

    - 確認憑證以會話密鑰計算 HMAC（綁定 rebind 會話、batch、item、指紋與候選內容 SHA），不逐張儲存；
    - 關閉或淘汰會話即密鑰失效，所有相關憑證立即失效；無 O(n) 掃描與任意上限淘汰有效憑證問題；
    - 差異與未登記候選各自以游標分頁回傳，不隨每頁重送完整清單。
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._sessions = OrderedDict()
        self._janitor_started = False

    def _ensure_janitor(self):
        if self._janitor_started:
            return
        with self._lock:
            if self._janitor_started:
                return
            self._janitor_started = True
        t = threading.Thread(target=self._janitor_loop, name="rebind-janitor", daemon=True)
        t.start()

    def _janitor_loop(self):
        while True:
            time.sleep(60)
            try:
                self.prune_expired()
            except Exception:
                pass

    def _prune_expired_locked(self):
        now = time.monotonic()
        for rid in [k for k, v in self._sessions.items() if v["expires_at"] <= now]:
            self._sessions.pop(rid, None)

    def prune_expired(self):
        with self._lock:
            self._prune_expired_locked()

    def _total_candidates_locked(self):
        return sum(len(v.get("candidates") or ()) for v in self._sessions.values())

    def _enforce_total_cap_locked(self, keep_rid=None):
        while len(self._sessions) > 1 and self._total_candidates_locked() > _REBIND_MAX_CANDIDATES:
            rid0 = next(iter(self._sessions))
            if rid0 == keep_rid:
                if len(self._sessions) <= 1:
                    break
                rid0 = next(k for k in self._sessions if k != keep_rid)
            self._sessions.pop(rid0, None)

    def create(self, batch_id, mode, session_id=""):
        self._ensure_janitor()
        rid = "rb_" + secrets.token_urlsafe(18)
        now = time.monotonic()
        with self._lock:
            self._prune_expired_locked()
            while len(self._sessions) >= _REBIND_MAX_SESSIONS:
                self._sessions.popitem(last=False)
            self._sessions[rid] = {
                "rebind_id": rid,
                "batch_id": str(batch_id or ""),
                "mode": str(mode or "browser_files"),
                "session_id": str(session_id or ""),
                "candidates": [],
                "complete": False,
                "rel_map": {},
                "changed_target_rels": set(),
                "changed_bindings": {},
                "source_bindings": {},
                "match_meta": None,
                "matched_items": [],
                "changed_items": [],
                "unregistered_candidates": [],
                "unregistered_map": {},
                "unregistered_dirty": False,
                "registered_map": {},
                "token_secret": secrets.token_bytes(32),
                "created_at": now,
                "expires_at": now + _REBIND_TTL,
            }
            self._enforce_total_cap_locked(keep_rid=rid)
        return rid

    def _compact_unregistered_locked(self, s: dict) -> None:
        """延遲濾除已補列之未登記候選：僅在分頁讀取或外部檢視時一次壓縮，避免每 500 筆重建整份清單。"""
        if not s.get("unregistered_dirty"):
            return
        unreg_map = s.get("unregistered_map") or {}
        s["unregistered_candidates"] = [
            c for c in (s.get("unregistered_candidates") or [])
            if c.get("relative_path") in unreg_map
        ]
        s["unregistered_dirty"] = False

    def get(self, rebind_id):
        rid = str(rebind_id or "")
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(rid)
            if s:
                self._compact_unregistered_locked(s)
                s["expires_at"] = time.monotonic() + _REBIND_TTL
                self._sessions.move_to_end(rid)
            return s

    def get_local_segment_context(self, rebind_id: str, batch_id: str, session_id: str = "") -> dict:
        rid = str(rebind_id or "")
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(rid)
            if not s or s.get("batch_id") != str(batch_id or "") or s.get("mode") != "local_session":
                raise ValueError("重試核對授權已失效，請重新選取來源核對")
            if session_id and session_id != s.get("session_id"):
                raise ValueError("資料夾會話與核對授權不符，請重新核對")
            s["expires_at"] = time.monotonic() + _REBIND_TTL
            self._sessions.move_to_end(rid)
            return {
                "session_id": str(s.get("session_id") or ""),
                "rel_map": dict(s.get("rel_map") or {}),
                "has_changed": bool(s.get("changed_target_rels")),
                "source_bindings": {k: dict(v) for k, v in (s.get("source_bindings") or {}).items()},
            }

    def check_local_match_state(self, rebind_id: str, batch_id: str, session_id: str) -> bool:
        rid = str(rebind_id or "")
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(rid)
            if not s:
                return False
            if (
                s.get("batch_id") != str(batch_id or "")
                or s.get("mode") != "local_session"
                or s.get("session_id") != str(session_id or "")
            ):
                raise ValueError("本機核對會話與資料夾選取會話不符，請重新核對")
            s["expires_at"] = time.monotonic() + _REBIND_TTL
            self._sessions.move_to_end(rid)
            return bool(s.get("match_meta"))

    def take_browser_candidates_for_match(self, rebind_id: str, batch_id: str) -> tuple[bool, list | None]:
        """受鎖取得瀏覽器候選清單副本（若已核對完成則回傳 (True, None)）。"""
        rid = str(rebind_id or "")
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(rid)
            if not s or s.get("batch_id") != str(batch_id or "") or s.get("mode") != "browser_files":
                raise ValueError("核對會話已失效，請重新選取檔案核對")
            s["expires_at"] = time.monotonic() + _REBIND_TTL
            self._sessions.move_to_end(rid)
            if s.get("match_meta"):
                return True, None
            return False, list(s.get("candidates") or [])

    def prepare_register_missing(self, rebind_id: str, batch_id: str, wanted: list[str]) -> dict:
        """受鎖擷取補列所需的候選／已補列快照，讓後續磁碟檢查與資料庫交易皆在鎖外執行。"""
        rid = str(rebind_id or "")
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(rid)
            if not s or s.get("batch_id") != str(batch_id or ""):
                raise ValueError("核對授權已失效，請重新核對來源")
            s["expires_at"] = time.monotonic() + _REBIND_TTL
            self._sessions.move_to_end(rid)
            unreg_map = s.get("unregistered_map") or {}
            reg_map = s.get("registered_map") or {}
            unreg_hits = {}
            reg_hits = {}
            for p in wanted:
                if p in unreg_map:
                    unreg_hits[p] = dict(unreg_map[p])
                elif p in reg_map:
                    reg_hits[p] = dict(reg_map[p])
            exp = int((s.get("match_meta") or {}).get("batch_state", {}).get("expected_total") or 0)
            return {
                "rebind_id": str(s.get("rebind_id") or rid),
                "mode": str(s.get("mode") or ""),
                "session_id": str(s.get("session_id") or ""),
                "expected_total": exp,
                "unreg_hits": unreg_hits,
                "reg_hits": reg_hits,
            }

    def commit_register_missing(
        self,
        rebind_id: str,
        batch_id: str,
        new_source_bindings: dict,
        new_reg_entries: dict,
        registered_rels: list[str],
        local_rel_map_updates: dict[str, str],
        batch_state: dict,
    ) -> None:
        """受鎖將補列結果原子寫回會話狀態，僅標記延遲壓縮旗標不重建整份未登記清單。"""
        rid = str(rebind_id or "")
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(rid)
            if not s or s.get("batch_id") != str(batch_id or ""):
                return
            if new_source_bindings:
                s.setdefault("source_bindings", {}).update(new_source_bindings)
            if s.get("mode") == "local_session" and local_rel_map_updates:
                s.setdefault("rel_map", {}).update(local_rel_map_updates)
            unreg_map = s.setdefault("unregistered_map", {})
            removed_any = False
            for rel in registered_rels:
                if unreg_map.pop(rel, None) is not None:
                    removed_any = True
            if removed_any:
                s["unregistered_dirty"] = True
            if new_reg_entries:
                s.setdefault("registered_map", {}).update(new_reg_entries)
            meta = dict(s.get("match_meta") or {})
            bs = dict(batch_state or {})
            meta["batch_state"] = bs
            meta["needs_sealing"] = bool(
                (not bs.get("manifest_sealed"))
                and int(bs.get("expected_total") or 0) > 0
                and int(bs.get("total_files") or 0) >= int(bs.get("expected_total") or 0)
            )
            s["match_meta"] = meta
            s["expires_at"] = time.monotonic() + _REBIND_TTL
            self._sessions.move_to_end(rid)

    def append_browser_candidates(self, rebind_id, batch_id, candidates, complete=False):
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(str(rebind_id or ""))
            if not s or s.get("batch_id") != str(batch_id or "") or s.get("mode") != "browser_files":
                raise ValueError("核對會話已失效，請重新選取檔案核對")
            while len(self._sessions) > 1 and self._total_candidates_locked() + len(candidates) > _REBIND_MAX_CANDIDATES:
                old_rid = next(k for k in self._sessions if k != str(rebind_id or ""))
                self._sessions.pop(old_rid, None)
            if self._total_candidates_locked() + len(candidates) > _REBIND_MAX_CANDIDATES:
                raise ValueError("候選檔案數超過核對總量上限")
            for c in candidates:
                idx = len(s["candidates"])
                s["candidates"].append(_candidate_to_meta(c, idx))
            if complete:
                s["complete"] = True
            s["expires_at"] = time.monotonic() + _REBIND_TTL
            return len(s["candidates"])

    @staticmethod
    def _token_sig(secret, rebind_id, batch_id, item_id, fingerprint, sha):
        msg = "\n".join([
            str(rebind_id or ""), str(batch_id or ""), str(item_id or ""),
            str(fingerprint or ""), str(sha or "").lower(),
        ]).encode("utf-8")
        return "cf_" + hmac.new(secret, msg, hashlib.sha256).hexdigest()

    def issue_confirm_token(self, rebind_id, batch_id, item_id, fingerprint, sha):
        """簽發無狀態確認憑證（不儲存、不掃描）；候選內容 SHA 必須為有效 64 碼 hex。"""
        sha_v = _valid_sha_hex(sha)
        if not sha_v:
            return ""
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(str(rebind_id or ""))
            if not s or s.get("batch_id") != str(batch_id or ""):
                return ""
            secret = s["token_secret"]
        return self._token_sig(secret, rebind_id, batch_id, item_id, fingerprint, sha_v)

    def verify_confirm_token(self, token, rebind_id, batch_id, item_id, fingerprint, actual_sha):
        """驗證憑證仍屬有效會話，且本次實際位元組 SHA、item、指紋與確認時完全一致。"""
        tok = str(token or "")
        actual = _valid_sha_hex(actual_sha)
        if not tok or not actual:
            return False
        with self._lock:
            self._prune_expired_locked()
            s = self._sessions.get(str(rebind_id or ""))
            if not s or s.get("batch_id") != str(batch_id or ""):
                return False
            secret = s["token_secret"]
        expected = self._token_sig(secret, rebind_id, batch_id, item_id, fingerprint, actual)
        return hmac.compare_digest(tok, expected)

    def store_match_result(
        self, rebind_id, result, rel_map=None, changed_rels=None, changed_bindings=None,
        session_id=None, unregistered_map=None, source_bindings=None, clear_candidates=False,
    ):
        with self._lock:
            s = self._sessions.get(str(rebind_id or ""))
            if not s:
                return
            meta = dict(result or {})
            matched = meta.pop("matched_items", None) or []
            changed = meta.pop("changed_items", None) or []
            unreg = meta.pop("unregistered_candidates", None) or []
            meta.pop("_unregistered_meta", None)
            s["match_meta"] = meta
            s["matched_items"] = matched
            s["changed_items"] = changed
            s["unregistered_candidates"] = unreg
            s["unregistered_dirty"] = False
            s["rel_map"] = dict(rel_map or {})
            s["changed_target_rels"] = set(changed_rels or ())
            s["changed_bindings"] = dict(changed_bindings or {})
            s["source_bindings"] = dict(source_bindings if source_bindings is not None else (changed_bindings or {}))
            s["unregistered_map"] = dict(unregistered_map if unregistered_map is not None else meta.get("unregistered_map") or {})
            if session_id:
                s["session_id"] = str(session_id)
            if clear_candidates:
                s.pop("candidates", None)
            s["complete"] = True
            s["expires_at"] = time.monotonic() + _REBIND_TTL

    def get_match_page(
        self, rebind_id, offset=0, limit=200,
        changed_offset=None, changed_limit=None,
        unregistered_offset=None, unregistered_limit=None,
    ):
        rid = str(rebind_id or "")
        off = max(0, int(offset or 0))
        lim_raw = 200 if limit is None else int(limit)
        coff = max(0, int(changed_offset or 0))
        clim_raw = (200 if off == 0 else 0) if changed_limit is None else max(0, int(changed_limit))
        uoff = max(0, int(unregistered_offset or 0))
        ulim_raw = (200 if off == 0 else 0) if unregistered_limit is None else max(0, int(unregistered_limit))
        clim = 0 if clim_raw == 0 else min(500, clim_raw)
        ulim = 0 if ulim_raw == 0 else min(500, ulim_raw)

        computed_shas: dict[str, str] = {}
        for _attempt in range(3):
            need_hash_rels: list[str] = []
            local_sid = ""
            with self._lock:
                self._prune_expired_locked()
                s = self._sessions.get(rid)
                if not s or not s.get("match_meta"):
                    raise ValueError("核對結果已失效，請重新核對")
                self._compact_unregistered_locked(s)
                unreg_list = s.get("unregistered_candidates") or []
                if ulim > 0:
                    raw_slice = unreg_list[uoff: uoff + ulim]
                else:
                    raw_slice = []
                if raw_slice and s.get("mode") == "local_session":
                    local_sid = str(s.get("session_id") or "")
                    for c in raw_slice:
                        if c.get("scan_failed"):
                            continue
                        rel = str(c.get("relative_path") or "")
                        if not _valid_sha_hex(c.get("file_sha256")) and rel not in computed_shas:
                            need_hash_rels.append(rel)
                if not need_hash_rels:
                    # 無需磁碟雜湊：鎖內僅就地更新當頁切片 O(page_size)
                    if raw_slice:
                        s_map = s.setdefault("unregistered_map", {})
                        enriched = []
                        for c in raw_slice:
                            meta_c = dict(c)
                            rel = meta_c["relative_path"]
                            if not meta_c.get("scan_failed"):
                                sha = _valid_sha_hex(meta_c.get("file_sha256"))
                                if not sha and rel in computed_shas:
                                    sha = computed_shas[rel]
                                meta_c["file_sha256"] = sha
                                if sha:
                                    meta_c["source_sha_error"] = False
                                    meta_c.pop("source_sha_error_reason", None)
                                else:
                                    meta_c["source_sha_error"] = True
                                    meta_c["source_sha_error_reason"] = "無法讀取來源以計算內容摘要，請重新選取資料夾核對"
                            else:
                                meta_c["source_sha_error"] = False
                            if rel not in (s.get("registered_map") or {}):
                                s_map[rel] = meta_c
                            enriched.append(meta_c)
                        unreg_list[uoff: uoff + len(enriched)] = enriched
                        unreg_page = enriched
                    else:
                        unreg_page = []

                    matched_list = s.get("matched_items") or []
                    total_matched = int((s.get("match_meta") or {}).get("matched_total") or len(matched_list))
                    if lim_raw == 0:
                        lim = 0
                        page = []
                        nxt = None
                        release_matched = True
                    else:
                        lim = max(1, min(500, lim_raw))
                        page = [dict(x) for x in matched_list[off: off + lim]]
                        nxt = off + len(page) if off + len(page) < len(matched_list) else None
                        release_matched = nxt is None

                    changed_list = s.get("changed_items") or []
                    if clim == 0:
                        changed_page = []
                        changed_next = None
                    else:
                        changed_page = [dict(x) for x in changed_list[coff: coff + clim]]
                        changed_next = coff + len(changed_page) if coff + len(changed_page) < len(changed_list) else None

                    unreg_total = len(unreg_list)
                    unreg_next = uoff + len(unreg_page) if (ulim > 0 and uoff + len(unreg_page) < unreg_total) else None

                    meta = dict(s.get("match_meta") or {})
                    meta["rebind_id"] = s["rebind_id"]
                    meta["matched_total"] = total_matched
                    meta["matched_count"] = total_matched
                    meta["matched_items"] = page
                    meta["offset"] = off
                    meta["limit"] = lim
                    meta["next_offset"] = nxt
                    meta["changed_total"] = len(changed_list)
                    meta["changed_fingerprint_count"] = len(changed_list)
                    meta["changed_offset"] = coff
                    meta["changed_limit"] = clim
                    meta["changed_next_offset"] = changed_next
                    meta["changed_items"] = changed_page
                    meta["unregistered_total"] = unreg_total
                    meta["unregistered_count"] = unreg_total
                    meta["unregistered_offset"] = uoff
                    meta["unregistered_limit"] = ulim
                    meta["unregistered_next_offset"] = unreg_next
                    meta["unregistered_candidates"] = unreg_page
                    if isinstance(meta.get("batch_state"), dict):
                        meta["batch_state"] = dict(meta["batch_state"])
                    if release_matched:
                        s["matched_items"] = []
                    s["expires_at"] = time.monotonic() + _REBIND_TTL
                    self._sessions.move_to_end(rid)
                    return meta

            # 磁碟 SHA-256 計算一律於 REBIND_SESSIONS._lock 外執行，不阻塞其他重綁請求
            for rel in need_hash_rels:
                try:
                    sha = _valid_sha_hex(FOLDER_SESSIONS.file_sha256_for_rel(local_sid, rel))
                except Exception:
                    sha = ""
                computed_shas[rel] = sha

        raise ValueError("核對清單併發變動過於頻繁，請重新整理後再試")

    def close(self, rebind_id):
        with self._lock:
            return self._sessions.pop(str(rebind_id or ""), None) is not None

    def clear_all(self):
        with self._lock:
            self._sessions.clear()

    def token_count(self):
        """目前不存在逐張憑證儲存（相容舊測試量測：0）。"""
        return 0


REBIND_SESSIONS = RebindSessionManager()


def _strip_top_segment(rel_path):
    parts = str(rel_path or "").split("/")
    return "/".join(parts[1:]) if len(parts) > 1 else str(rel_path or "")


def _candidate_to_meta(c, idx):
    raw_rel = str(
        c.get("relative_path") or c.get("webkitRelativePath") or c.get("file_name") or c.get("name") or ""
    )
    fallback = str(c.get("file_name") or c.get("name") or "")
    try:
        rel = normalize_relative_path(raw_rel, fallback)
        invalid = False
    except ValueError:
        rel = ""
        invalid = True
    name = _safe_display_name(c.get("file_name") or c.get("name") or (os.path.basename(rel) if rel else fallback))
    size = max(0, int(c.get("file_size") if c.get("file_size") is not None else (c.get("size") or 0) or 0))
    mtime = max(0, int(c.get("file_mtime_ms") if c.get("file_mtime_ms") is not None else (c.get("lastModified") or 0) or 0))
    fp = str(c.get("file_fingerprint") or f"{size}:{mtime}")
    sha = _valid_sha_hex(c.get("file_sha256"))
    scan_failed = bool(c.get("scan_failed") or c.get("scan_failure"))
    return {
        "index": int(idx),
        "relative_path": rel,
        "file_name": name,
        "file_size": size,
        "file_mtime_ms": mtime,
        "file_fingerprint": fp,
        "file_sha256": sha,
        "report_kind": str(c.get("report_kind") or detect_report_kind_by_name(name)),
        "invalid": invalid,
        "scan_failed": scan_failed,
        "scan_reason": str(c.get("scan_reason") or c.get("reason") or "")[:200],
        "raw_rel": _safe_display_rel(raw_rel or fallback)[:300],
    }


def _load_retry_items_paged(ledger, batch_id):
    out = []
    after = 0
    while True:
        chunk = DB.list_upload_batch_items_by_status(
            ledger, batch_id, statuses=_RETRY_REBIND_STATUSES, limit=500, offset=0, after_seq=after
        )
        if not chunk:
            break
        out.extend(chunk)
        nxt = max(int(x.get("seq") or 0) for x in chunk)
        if nxt <= after:
            break
        after = nxt
        if len(chunk) < 500:
            break
    return out


def _cand_fp_match(target, cand):
    """相容入口：使用與執行端一致的來源比對規則（無舊 SHA 比大小＋fingerprint；有舊 SHA 必須比 SHA）。"""
    cl = _classify_source_change(target, cand)
    return bool(cl.get("match"))


def _match_rebound_core(ledger, batch_id, candidates, with_hash=False, session_id="", rebind_id="", issue_tokens=True):
    """核心核對：預覽與執行共用來源比對規則；差異與未登記候選只列清單，由呼叫端按頁取用。"""
    batch_info = DB.get_upload_batch_internal(ledger, batch_id)
    retry_items = _load_retry_items_paged(ledger, batch_id)
    by_exact = {it["relative_path"]: it for it in retry_items}

    matched_items = []
    changed_items = []
    changed_bindings = {}
    source_bindings = {}
    changed_count = 0
    ignored_sample = []
    ignored_count = 0
    matched_item_ids = set()
    matched_cand_idx = set()
    pending_matched_ids = []
    valid_cands = []
    invalid_cands = []

    for cand in candidates:
        if cand.get("invalid"):
            invalid_cands.append(cand)
            ignored_count += 1
            if len(ignored_sample) < 100:
                ignored_sample.append(str(cand.get("raw_rel") or "")[:200])
        else:
            valid_cands.append(cand)

    def _add_match(cand, it):
        nonlocal changed_count
        actual = {
            "file_size": int(cand.get("file_size") or 0),
            "file_mtime_ms": int(cand.get("file_mtime_ms") or 0),
            "file_fingerprint": cand.get("file_fingerprint") or f"{int(cand.get('file_size') or 0)}:{int(cand.get('file_mtime_ms') or 0)}",
            "file_sha256": _valid_sha_hex(cand.get("file_sha256")),
        }
        # 每個配對到的重綁來源都綁定本次內容 SHA：沒有舊 SHA 且指紋相同時也必須建立摘要，防止核對後置換
        if with_hash and session_id and not cand.get("scan_failed"):
            csha_local = FOLDER_SESSIONS.file_sha256_for_rel(session_id, cand["relative_path"])
            if csha_local:
                actual["file_sha256"] = csha_local
                cand = dict(cand)
                cand["file_sha256"] = csha_local
        cl = _classify_source_change(it, cand)
        mfp = str(actual.get("file_fingerprint") or "")
        msha = actual.get("file_sha256") or ""
        fp_ok = bool(cl.get("match")) if cl.get("match") is not None else False
        unknown_hash = cl.get("match") is None
        source_changed = bool(unknown_hash or not fp_ok)
        token = ""
        if issue_tokens and msha:
            token = REBIND_SESSIONS.issue_confirm_token(rebind_id, batch_id, it["item_id"], mfp, msha)
        binding = {
            "item_id": it["item_id"],
            "item_relative_path": it["relative_path"],
            "candidate_relative_path": cand["relative_path"],
            "file_size": int(actual.get("file_size") or 0),
            "file_mtime_ms": int(actual.get("file_mtime_ms") or 0),
            "file_fingerprint": mfp,
            "file_sha256": msha,
            "changed": source_changed,
            "needs_candidate_sha": not bool(msha),
        }
        source_bindings[it["item_id"]] = binding
        if source_changed:
            changed_count += 1
            changed_bindings[it["item_id"]] = binding
            changed_items.append({
                "item_id": it["item_id"],
                "relative_path": it["relative_path"],
                "candidate_relative_path": cand["relative_path"],
                "fingerprint_match": False,
                "confirm_token": token,
                "needs_candidate_sha": bool(not msha),
                "expected": {
                    "file_size": int(it.get("file_size") or 0),
                    "file_mtime_ms": int(it.get("file_mtime_ms") or 0),
                    "file_fingerprint": it.get("file_fingerprint") or "",
                    "file_sha256": it.get("file_sha256") or "",
                },
                "actual": actual,
            })
        matched_item_ids.add(it["item_id"])
        matched_cand_idx.add(cand["index"])
        if it.get("status") == "pending":
            pending_matched_ids.append(it["item_id"])
        matched_items.append({
            "item_id": it["item_id"],
            "relative_path": it["relative_path"],
            "candidate_relative_path": cand["relative_path"],
            "candidate_index": cand["index"],
            "file_name": it.get("file_name") or "",
            "file_size": int(cand.get("file_size") or 0),
            "file_mtime_ms": int(cand.get("file_mtime_ms") or 0),
            "file_fingerprint": mfp,
            "file_sha256": msha,
            "fingerprint_match": bool(fp_ok),
            "confirm_token": token,
            "source_sha_required": True,
            "source_sha_missing": not bool(msha),
            "newly_registered": False,
        })

    # 精確路徑優先；失敗掃描候選不進入內容處理配對
    for cand in valid_cands:
        if cand.get("scan_failed"):
            continue
        it = by_exact.get(cand["relative_path"])
        if it is not None and it["item_id"] not in matched_item_ids:
            _add_match(cand, it)

    unmatched_cands = [c for c in valid_cands if not c.get("scan_failed") and c["index"] not in matched_cand_idx]
    unmatched_items = [it for it in retry_items if it["item_id"] not in matched_item_ids]
    if unmatched_cands and unmatched_items:
        item_stripped = {}
        for it in unmatched_items:
            sp = _strip_top_segment(it["relative_path"])
            item_stripped[sp] = None if sp in item_stripped else it
        cand_stripped_counts = {}
        for c in unmatched_cands:
            sp = _strip_top_segment(c["relative_path"])
            cand_stripped_counts[sp] = cand_stripped_counts.get(sp, 0) + 1
        for c in unmatched_cands:
            sp = _strip_top_segment(c["relative_path"])
            if cand_stripped_counts.get(sp) != 1:
                continue
            it = item_stripped.get(sp)
            if it is None or it["item_id"] in matched_item_ids:
                continue
            if os.path.basename(c["relative_path"]) != os.path.basename(it["relative_path"]):
                continue
            _add_match(c, it)

    # 未封存批次：未註冊候選（含本機掃描失敗項目）僅列出，需明確確認才補列；不截斷於 5000
    unregistered_candidates = []
    unregistered_meta = {}
    if (not batch_info.get("manifest_sealed")) and int(batch_info.get("expected_total") or 0) > 0:
        existing_rels = set()
        after_rel = 0
        while True:
            part = DB.list_upload_batch_relpaths_page(ledger, batch_id, after_seq=after_rel, limit=2000)
            if not part:
                break
            for pr in part:
                existing_rels.add(pr["relative_path"])
                after_rel = max(after_rel, int(pr.get("seq") or 0))
            if len(part) < 2000:
                break
        for cand in candidates:
            if cand.get("invalid"):
                continue
            if not cand.get("scan_failed") and cand["index"] in matched_cand_idx:
                continue
            if cand["relative_path"] in existing_rels:
                continue
            meta = {
                "relative_path": cand["relative_path"],
                "candidate_relative_path": cand["relative_path"],
                "candidate_index": cand["index"],
                "file_name": cand.get("file_name") or os.path.basename(cand["relative_path"]),
                "file_size": int(cand.get("file_size") or 0),
                "file_mtime_ms": int(cand.get("file_mtime_ms") or 0),
                "file_fingerprint": cand.get("file_fingerprint") or f"{int(cand.get('file_size') or 0)}:{int(cand.get('file_mtime_ms') or 0)}",
                "file_sha256": _valid_sha_hex(cand.get("file_sha256")),
                "report_kind": cand.get("report_kind") or detect_report_kind_by_name(cand.get("file_name") or ""),
                "scan_failed": bool(cand.get("scan_failed")),
                "reason": str(cand.get("scan_reason") or "")[:200],
            }
            unregistered_candidates.append(meta)
            unregistered_meta[meta["relative_path"]] = meta

    for cand in valid_cands:
        if cand.get("scan_failed"):
            continue
        if cand["index"] in matched_cand_idx:
            continue
        if cand["relative_path"] in unregistered_meta:
            continue
        ignored_count += 1
        if len(ignored_sample) < 100:
            ignored_sample.append(cand["relative_path"][:200])

    if pending_matched_ids:
        DB.mark_upload_items_rebind_required(ledger, batch_id, pending_matched_ids)
    missing = [it["relative_path"] for it in retry_items if it["item_id"] not in matched_item_ids]
    try:
        batch_state = DB.get_upload_batch_internal(ledger, batch_id)
    except Exception:
        batch_state = {}
    expected = int(batch_state.get("expected_total") or 0)
    total_now = int(batch_state.get("total_files") or 0)
    needs_sealing = bool(
        (not batch_state.get("manifest_sealed")) and expected > 0 and total_now >= expected
    )
    return {
        "ok": True,
        "batch_id": batch_id,
        "rebind_id": rebind_id,
        "retryable_total": len(retry_items),
        "matched_total": len(matched_items),
        "matched_count": len(matched_items),
        "missing_count": len(missing),
        "ignored_count": ignored_count,
        "registered_missing_count": 0,
        "unregistered_count": len(unregistered_candidates),
        "unregistered_truncated": False,
        "unregistered_candidates": unregistered_candidates,
        "changed_fingerprint_count": changed_count,
        "requires_confirmation": bool(changed_count > 0 or unregistered_candidates),
        "matched_items": matched_items,
        "missing_sample": missing[:100],
        "ignored_sample": ignored_sample[:100],
        "changed_items": changed_items,
        "batch_state": batch_state,
        "needs_sealing": needs_sealing,
        "_unregistered_meta": unregistered_meta,
        "_changed_bindings": changed_bindings,
        "_source_bindings": source_bindings,
    }


def _finalize_match_result(ledger, batch_id, raw_result, rebind_id, rel_map=None, changed_rels=None, session_id=None):
    unreg_map = raw_result.pop("_unregistered_meta", {}) or {}
    bindings = raw_result.pop("_changed_bindings", {}) or {}
    sbindings = raw_result.pop("_source_bindings", {}) or bindings
    REBIND_SESSIONS.store_match_result(
        rebind_id, raw_result, rel_map=rel_map, changed_rels=changed_rels,
        changed_bindings=bindings, session_id=session_id, unregistered_map=unreg_map,
        source_bindings=sbindings,
    )
    return REBIND_SESSIONS.get_match_page(rebind_id, offset=0, limit=200)


def match_rebound_candidates(ledger, batch_id, candidates, offset=0, limit=200, rebind_id="", changed_offset=None, changed_limit=None, unregistered_offset=None, unregistered_limit=None):
    """直接候選清單核對（小型請求／相容入口）；差異與未登記候選各自游標分頁回傳。"""
    metas = []
    idx = 0
    for c in (candidates or []):
        if not isinstance(c, dict):
            idx += 1
            continue
        metas.append(_candidate_to_meta(c, idx))
        idx += 1
    rid = rebind_id or REBIND_SESSIONS.create(batch_id, "browser_files")
    raw = _match_rebound_core(ledger, batch_id, metas, rebind_id=rid)
    unreg = raw.pop("_unregistered_meta", {}) or {}
    bindings = raw.pop("_changed_bindings", {}) or {}
    sbindings = raw.pop("_source_bindings", {}) or bindings
    REBIND_SESSIONS.store_match_result(rid, raw, changed_bindings=bindings, unregistered_map=unreg, source_bindings=sbindings)
    return REBIND_SESSIONS.get_match_page(
        rid, offset=offset, limit=limit,
        changed_offset=changed_offset, changed_limit=changed_limit,
        unregistered_offset=unregistered_offset, unregistered_limit=unregistered_limit,
    )


def _local_invalid_candidate_meta(sess, inv, idx):
    rel_raw = inv.get("relative_path") or inv.get("file_name") or "未命名檔案"
    name = _safe_display_name(inv.get("file_name") or "") or "未命名檔案"
    try:
        rel = normalize_relative_path(rel_raw, name)
        invalid = False
    except ValueError:
        rel = _safe_display_rel(rel_raw or name)
        invalid = True
    size = int(inv.get("file_size") or 0)
    mtime = int(inv.get("file_mtime_ms") or 0)
    return {
        "index": int(idx),
        "relative_path": rel,
        "file_name": name,
        "file_size": size,
        "file_mtime_ms": mtime,
        "file_fingerprint": str(inv.get("file_fingerprint") or f"{size}:{mtime}"),
        "file_sha256": "",
        "report_kind": str(inv.get("report_kind") or detect_report_kind_by_name(name)),
        "invalid": invalid,
        "scan_failed": True,
        "scan_reason": str(inv.get("reason") or "掃描失敗")[:200],
        "raw_rel": _safe_display_rel(rel_raw)[:300],
    }


def match_rebound_local_session(ledger, batch_id, session_id, offset=0, limit=200, rebind_id="", changed_offset=None, changed_limit=None, unregistered_offset=None, unregistered_limit=None):
    sess = FOLDER_SESSIONS.get_session(session_id)
    if not sess:
        raise ValueError("本機資料夾選取會話已失效，請重新選取資料夾")
    rid = rebind_id or REBIND_SESSIONS.create(batch_id, "local_session", session_id=session_id)
    if REBIND_SESSIONS.check_local_match_state(rid, batch_id, session_id):
        return REBIND_SESSIONS.get_match_page(
            rid, offset=offset, limit=limit,
            changed_offset=changed_offset, changed_limit=changed_limit,
            unregistered_offset=unregistered_offset, unregistered_limit=unregistered_limit,
        )
    metas = []
    for idx, ent in enumerate(sess["entries"]):
        metas.append(_candidate_to_meta({
            "relative_path": ent["relative_path"],
            "file_name": ent["file_name"],
            "file_size": ent["file_size"],
            "file_mtime_ms": ent["file_mtime_ms"],
            "file_fingerprint": ent.get("file_fingerprint") or "",
            "report_kind": ent.get("report_kind") or "",
        }, idx))
    base = len(sess["entries"])
    invalid_metas = [
        _local_invalid_candidate_meta(sess, inv, base + j)
        for j, inv in enumerate(sess.get("invalid_entries") or ())
    ]
    all_metas = metas + invalid_metas
    raw = _match_rebound_core(
        ledger, batch_id, all_metas, with_hash=True, session_id=session_id,
        rebind_id=rid, issue_tokens=False,
    )
    rel_map = {m["relative_path"]: m["candidate_relative_path"] for m in raw.get("matched_items") or []}
    changed = {m["relative_path"] for m in raw.get("matched_items") or [] if not m["fingerprint_match"]}
    unreg = raw.pop("_unregistered_meta", {}) or {}
    bindings = raw.pop("_changed_bindings", {}) or {}
    sbindings = raw.pop("_source_bindings", {}) or bindings
    REBIND_SESSIONS.store_match_result(
        rid, raw, rel_map=rel_map, changed_rels=changed,
        changed_bindings=bindings, session_id=session_id, unregistered_map=unreg,
        source_bindings=sbindings,
    )
    return REBIND_SESSIONS.get_match_page(
        rid, offset=offset, limit=limit,
        changed_offset=changed_offset, changed_limit=changed_limit,
        unregistered_offset=unregistered_offset, unregistered_limit=unregistered_limit,
    )


def create_rebind_browser_session(ledger, batch_id):
    """建立瀏覽器候選分頁上傳用的核對會話。"""
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")
    DB.get_upload_batch_internal(ledger, bid)
    return {"ok": True, "rebind_id": REBIND_SESSIONS.create(bid, "browser_files")}


def append_rebind_browser_candidates(rebind_id, batch_id, candidates, complete=False):
    n = REBIND_SESSIONS.append_browser_candidates(rebind_id, batch_id, candidates or [], complete=bool(complete))
    return {"ok": True, "received": n}


def match_rebind_browser_session(ledger, batch_id, rebind_id, offset=0, limit=200, changed_offset=None, changed_limit=None, unregistered_offset=None, unregistered_limit=None):
    already_matched, candidates = REBIND_SESSIONS.take_browser_candidates_for_match(rebind_id, batch_id)
    if not already_matched:
        raw = _match_rebound_core(ledger, batch_id, candidates or [], rebind_id=rebind_id, issue_tokens=True)
        unreg = raw.pop("_unregistered_meta", {}) or {}
        bindings = raw.pop("_changed_bindings", {}) or {}
        sbindings = raw.pop("_source_bindings", {}) or bindings
        REBIND_SESSIONS.store_match_result(
            rebind_id, raw, changed_bindings=bindings, unregistered_map=unreg,
            source_bindings=sbindings, clear_candidates=True,
        )
    return REBIND_SESSIONS.get_match_page(
        rebind_id, offset=offset, limit=limit,
        changed_offset=changed_offset, changed_limit=changed_limit,
        unregistered_offset=unregistered_offset, unregistered_limit=unregistered_limit,
    )


def _verify_registered_rebind_entry(ledger, batch_id, rel, entry, rb_info):
    """Verify a previously confirmed rebind registration from its session binding and DB row."""
    iid = str(entry.get("item_id") or "")
    if not iid:
        return None
    try:
        rows = DB.get_upload_batch_items_by_relpaths(ledger, batch_id, [rel])
    except Exception:
        return None
    row = rows.get(rel) or {}
    if not row or str(row.get("item_id") or "") != iid:
        return None
    if bool(entry.get("scan_failed")):
        if row.get("status") != "failed" or row.get("stage") != "scanning":
            return None
        return {"relative_path": rel, "item_id": iid, "confirm_token": "", "already_registered": True}
    rec_sha = _valid_sha_hex(entry.get("file_sha256"))
    rec_fp = str(entry.get("file_fingerprint") or "")
    rec_size = int(entry.get("file_size") or 0)
    if not rec_sha or not rec_fp:
        return None
    if _valid_sha_hex(row.get("file_sha256")) != rec_sha:
        return None
    if int(row.get("file_size") or 0) != rec_size:
        return None
    if str(row.get("file_fingerprint") or "") != rec_fp:
        return None
    if rb_info.get("mode") == "local_session":
        sid = rb_info.get("session_id") or ""
        cur_sha = ""
        try:
            cur_sha = _valid_sha_hex(FOLDER_SESSIONS.file_sha256_for_rel(sid, rel))
        except Exception:
            cur_sha = ""
        if cur_sha:
            if cur_sha != rec_sha:
                return None
        else:
            try:
                ent = FOLDER_SESSIONS.get_entry(sid, rel)
            except Exception:
                ent = None
            if not ent:
                return None
    token = REBIND_SESSIONS.issue_confirm_token(rb_info.get("rebind_id") or "", batch_id, iid, rec_fp, rec_sha)
    if not token:
        return None
    return {
        "relative_path": rel, "item_id": iid, "confirm_token": token,
        "already_registered": True, "file_fingerprint": rec_fp, "file_sha256": rec_sha,
    }


def _confirm_snapshot_matches(rel, meta, conf):
    """比對勾選當刻保存的原確認摘要與核對會話內候選快照；缺失或不符即拒絕補列。"""
    if not isinstance(conf, dict):
        raise ValueError(f"缺少原確認摘要，拒絕補列：{rel}；請重新勾選確認來源核對")
    m_size = int(meta.get("file_size") or 0)
    m_fp = str(meta.get("file_fingerprint") or "")
    m_sha = _valid_sha_hex(meta.get("file_sha256"))
    raw_size = conf.get("file_size")
    try:
        c_size = int(raw_size) if raw_size not in (None, "") else -1
    except Exception:
        c_size = -2
    c_fp = str(conf.get("file_fingerprint") or "")
    c_sha = _valid_sha_hex(conf.get("file_sha256"))
    if bool(meta.get("scan_failed")):
        if c_size != m_size or (m_fp and c_fp != m_fp):
            raise ValueError(f"原確認摘要與本次核對不符，拒絕補列：{rel}；請重新核對後再確認")
        return
    if c_size != m_size:
        raise ValueError(f"原確認檔案大小與本次核對不符，拒絕補列：{rel}；請重新核對並確認差異")
    if m_fp and c_fp != m_fp:
        raise ValueError(f"原確認檔案指紋與本次核對不符，拒絕補列：{rel}；請重新核對並確認差異")
    if not m_sha or not c_sha or c_sha != m_sha:
        raise ValueError(
            f"原確認內容摘要與本次核對不符（勾選時 {(c_sha or '無')[:16]}…，本次核對 {(m_sha or '無')[:16]}…），"
            f"拒絕補列：{rel}；請重新核對並確認差異"
        )


def register_rebind_missing(ledger, batch_id, rebind_id, paths, confirmations=None):
    """使用者明確確認後，在同一資料庫交易內鎖批次列、核對容量、補列指定候選並按完整度封存。

    confirmations 為勾選當刻按路徑保存的原確認摘要（file_sha256／file_size／file_fingerprint）；
    有提供時必須逐項與本核對會話內保存的候選／已補列快照一致才寫入。
    """
    confs = None
    if confirmations is not None:
        confs = {}
        if isinstance(confirmations, dict):
            for k, v in confirmations.items():
                if isinstance(v, dict):
                    confs[str(k or "").strip()] = v
        elif isinstance(confirmations, list):
            for v in confirmations:
                if isinstance(v, dict):
                    rr = str(v.get("relative_path") or "").strip()
                    if rr:
                        confs[rr] = v
    wanted = []
    wanted_seen = set()
    for p in (paths or []):
        s = str(p or "").strip()
        if s and s not in wanted_seen:
            wanted_seen.add(s)
            wanted.append(s)

    snap = REBIND_SESSIONS.prepare_register_missing(rebind_id, batch_id, wanted)
    unreg_hits = snap["unreg_hits"]
    reg_hits = snap["reg_hits"]
    items = []
    already_by_rel = {}
    for p in wanted:
        meta = unreg_hits.get(p)
        if not meta:
            prev = reg_hits.get(p)
            if prev:
                if confs is not None:
                    _confirm_snapshot_matches(p, prev, confs.get(p))
                verified = _verify_registered_rebind_entry(ledger, batch_id, p, prev, snap)
                if verified:
                    already_by_rel[p] = verified
                    continue
            raise ValueError(f"候選路徑不在本次核對清單中，拒絕補列：{p}")
        if confs is not None:
            _confirm_snapshot_matches(p, meta, confs.get(p))
        if snap.get("mode") == "local_session":
            ent = FOLDER_SESSIONS.get_entry(snap.get("session_id"), p)
            inv = None if ent else FOLDER_SESSIONS.get_invalid_entry(snap.get("session_id"), p)
            if not ent and not inv:
                raise ValueError(f"重新選取的資料夾已無此檔案，拒絕補列：{p}")
        name = meta.get("file_name") or os.path.basename(p)
        scan_failed = bool(meta.get("scan_failed"))
        if scan_failed:
            reason = sanitize_error_message(meta.get("reason") or "掃描失敗")
            items.append({
                "relative_path": meta["relative_path"],
                "file_name": name,
                "file_size": int(meta.get("file_size") or 0),
                "file_mtime_ms": int(meta.get("file_mtime_ms") or 0),
                "file_fingerprint": meta.get("file_fingerprint") or "",
                "file_sha256": str(meta.get("file_sha256") or "")[:80],
                "report_kind": meta.get("report_kind") or detect_report_kind_by_name(name),
                "status": "failed",
                "stage": "scanning",
                "error_message": f"ERR_SCAN_FAILED｜{_safe_display_name(name)}｜掃描失敗：{reason}",
            })
        else:
            msha = _valid_sha_hex(meta.get("file_sha256"))
            if not msha:
                raise ValueError(
                    f"候選 {p} 尚未取得來源內容摘要（讀取失敗或未經核對頁），不允許無摘要補列；請重新選取來源核對"
                )
            items.append({
                "relative_path": meta["relative_path"],
                "file_name": name,
                "file_size": int(meta["file_size"]),
                "file_mtime_ms": int(meta["file_mtime_ms"]),
                "file_fingerprint": meta["file_fingerprint"],
                "file_sha256": msha,
                "report_kind": meta["report_kind"],
                "status": "pending",
                "stage": "queued",
            })
    exp = int(snap.get("expected_total") or 0)
    res = DB.register_rebind_batch_items(
        ledger, batch_id, items, expected_total=exp if exp > 0 else None,
        seal_when_full=True, server_run_id=SERVER_RUN_ID,
    )
    items_by_rel = {str(it["relative_path"]): it for it in items}
    new_source_bindings = {}
    new_reg_entries = {}
    local_rel_map_updates: dict[str, str] = {}
    registered_rels: list[str] = []
    registered = []
    mark_required_ids = []
    for r in res.get("registered") or []:
        rel = r["relative_path"]
        iid = r["item_id"]
        item_meta = items_by_rel.get(rel) or {}
        is_scan_failed = item_meta.get("status") == "failed" and item_meta.get("stage") == "scanning"
        token = ""
        mfp = str(item_meta.get("file_fingerprint") or "")
        msha = _valid_sha_hex(item_meta.get("file_sha256"))
        if not is_scan_failed:
            src_meta = unreg_hits.get(rel) or {}
            msha = _valid_sha_hex(src_meta.get("file_sha256")) or _valid_sha_hex(item_meta.get("file_sha256"))
            mfp = str(src_meta.get("file_fingerprint") or item_meta.get("file_fingerprint") or "")
            if not msha or not mfp:
                raise ValueError(
                    f"候選 {rel} 缺少核對時保存的來源摘要，拒絕補列；請重新選取來源核對"
                )
            new_source_bindings[iid] = {
                "item_id": iid,
                "item_relative_path": rel,
                "candidate_relative_path": rel,
                "file_size": int(src_meta.get("file_size") or item_meta.get("file_size") or 0),
                "file_mtime_ms": int(src_meta.get("file_mtime_ms") or item_meta.get("file_mtime_ms") or 0),
                "file_fingerprint": mfp,
                "file_sha256": msha,
                "changed": False,
                "needs_candidate_sha": False,
                "newly_registered": True,
            }
            token = REBIND_SESSIONS.issue_confirm_token(rebind_id, batch_id, iid, mfp, msha)
            mark_required_ids.append(iid)
            if snap.get("mode") == "local_session":
                local_rel_map_updates[rel] = rel
        registered.append({"relative_path": rel, "item_id": iid, "confirm_token": token})
        registered_rels.append(rel)
        new_reg_entries[rel] = {
            "item_id": iid,
            "relative_path": rel,
            "file_size": int(item_meta.get("file_size") or 0),
            "file_mtime_ms": int(item_meta.get("file_mtime_ms") or 0),
            "file_fingerprint": mfp or str(item_meta.get("file_fingerprint") or ""),
            "file_sha256": msha or _valid_sha_hex(item_meta.get("file_sha256")),
            "scan_failed": is_scan_failed,
        }
    if mark_required_ids:
        DB.mark_upload_items_rebind_required(ledger, batch_id, mark_required_ids)
    bs = DB.get_upload_batch_internal(ledger, batch_id)
    REBIND_SESSIONS.commit_register_missing(
        rebind_id, batch_id,
        new_source_bindings=new_source_bindings,
        new_reg_entries=new_reg_entries,
        registered_rels=registered_rels,
        local_rel_map_updates=local_rel_map_updates,
        batch_state=bs,
    )
    new_by_rel = {r["relative_path"]: r for r in registered}
    final_registered = []
    for p in wanted:
        if p in already_by_rel:
            final_registered.append(already_by_rel[p])
        elif p in new_by_rel:
            final_registered.append(new_by_rel[p])
    return {
        "ok": True,
        "registered": final_registered,
        "inserted_count": res.get("inserted_count", 0),
        "batch": res.get("batch"),
    }


def close_rebind_session(rebind_id):
    REBIND_SESSIONS.close(rebind_id)
    return {"ok": True}


# ==================== 匯出失敗清單 Excel（.xlsx，資料庫分頁 + write_only 暫存串流） ====================

_STATUS_ZH = {
    "pending": "待處理",
    "running": "處理中",
    "success": "成功",
    "duplicate": "重複略過",
    "needs_review": "待核對",
    "failed": "失敗",
    "interrupted": "已中斷",
}

_STAGE_ZH = {
    "queued": "排隊中",
    "scanning": "掃描中",
    "parsing": "解析中",
    "writing": "寫入中",
    "done": "已結束",
}

_KIND_ZH = {
    "tax": "稅單 PDF",
    "settlement": "對帳單 PDF",
    "wallet": "錢包報表 Excel",
    "income": "進帳報表 Excel",
    "xlsx": "Excel 報表",
    "unknown": "未辨識",
}


def _excel_ts(v):
    """Excel 顯示用：與畫面相同的 Asia/Taipei 當地時間（YYYY-MM-DD HH:MM:SS）。"""
    if not v:
        return ""
    txt = str(v)
    try:
        import datetime as _dt
        d = _dt.datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=_dt.timezone.utc)
        return d.astimezone(DB.TZ_TAIPEI).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return txt


def export_failed_items_xlsx(ledger, batch_id, temp_dir=None):
    """匯出指定批次全部失敗與未完成／中斷檔案清單為 .xlsx（資料庫分頁讀取、write_only 低記憶體）。

    回傳 (temp_path, filename, count)；呼叫端負責在串流送出後刪除 temp_path。
    """
    from openpyxl.cell import WriteOnlyCell

    detail = DB.get_upload_batch_detail(ledger, batch_id, limit=1, offset=0, current_run_id=SERVER_RUN_ID)
    batch = detail["batch"]
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("失敗與未完成清單")
    headers = [
        "相對路徑", "檔名", "報表類型", "階段", "狀態",
        "失敗原因（已脫敏）", "重試次數", "開始時間", "結束時間",
    ]

    def _cell(v):
        c = WriteOnlyCell(ws, value=v)
        if isinstance(v, str):
            c.data_type = "s"
        return c

    path = None
    try:
        ws.append([_cell(h) for h in headers])
        after_seq = 0
        count = 0
        while True:
            rows = DB.list_upload_batch_items_by_status(
                ledger, batch_id, statuses=("failed", "interrupted", "pending"),
                limit=500, offset=0, after_seq=after_seq,
            )
            if not rows:
                break
            for it in rows:
                after_seq = max(after_seq, int(it.get("seq") or 0))
                vals = [
                    sanitize_excel_cell(it.get("relative_path") or ""),
                    sanitize_excel_cell(it.get("file_name") or ""),
                    sanitize_excel_cell(_KIND_ZH.get(it.get("report_kind") or "unknown", it.get("report_kind") or "")),
                    sanitize_excel_cell(_STAGE_ZH.get(it.get("stage") or "", it.get("stage") or "")),
                    sanitize_excel_cell(_STATUS_ZH.get(it.get("status") or "", it.get("status") or "")),
                    sanitize_excel_cell(sanitize_error_message(it.get("error_message") or it.get("last_error") or "")),
                    int(it.get("retry_count") or 0),
                    sanitize_excel_cell(_excel_ts(it.get("started_at") or "")),
                    sanitize_excel_cell(_excel_ts(it.get("finished_at") or "")),
                ]
                ws.append([_cell(vals[0]), _cell(vals[1]), _cell(vals[2]), _cell(vals[3]), _cell(vals[4]),
                           _cell(vals[5]), vals[6], _cell(vals[7]), _cell(vals[8])])
                count += 1
            if len(rows) < 500:
                break

        safe_bid = re.sub(r"[^A-Za-z0-9_-]", "", batch["batch_id"]) or "batch"
        filename = f"upload_failed_{safe_bid}.xlsx"
        if temp_dir:
            base = Path(temp_dir)
            base.mkdir(parents=True, exist_ok=True)
        else:
            base = Path(tempfile.mkdtemp(prefix="upexp_", dir=C.UPLOAD_DIR))
        path = base / filename
        wb.save(str(path))
        return str(path), filename, count
    finally:
        try:
            wb.close()
        except Exception:
            pass
