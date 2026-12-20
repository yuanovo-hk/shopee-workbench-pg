#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""工作台核心設定、PostgreSQL 帳套（年度）管理與通用工具。"""
import datetime
import json
import os
import re
import threading
from urllib.parse import quote

import pg_db as DB

HERE = os.path.dirname(os.path.abspath(__file__))
_cfg = DB.load_config()
PORT = int(os.environ.get("PORT") or _cfg.get("port") or 8766)

TABLE_NAMES = {
    "company": "01 公司",
    "person": "02 人",
    "bank": "03 銀行帳戶",
    "phone": "04 門號",
    "shop": "05 賣場",
    "T_STL": "10 對帳單彙總",
    "T_STD": "11 對帳單明細",
    "T_SHOP": "05 賣場",
    "T_INCOME": "Income",
    "T_INCSUM": "Summary",
    "T_FEE": "Service Fee Details",
    "T_ADJ": "Adjustment",
    "T_ADJD": "Adjustment Detail",
    "T_TR": "Transaction Report",
    "T_TD": "Transaction Detail",
    "T_BATCH": "15 批次提領",
    "T_RATE": "匯率參數",
    "T_WD": "16 提領明細",
    "T_TAX": "12 稅單明細",
    "T_EXP": "17 雜支帳本",
}

TABLES = {
    "company": "company",
    "person": "person",
    "bank": "bank",
    "phone": "phone",
    "shop": "shop",
}

TAX_FIELDS = [
    "稅單號碼", "統一編號", "納稅義務人", "進口貨物日期", "進口年月",
    "提裝貨單號碼", "快遞業者", "報單號碼", "報關行箱號", "船機名及呼號",
    "貨名", "件數", "列印者代號", "填發日期", "填發關員", "備註",
    "進口稅", "推廣貿易服務費", "營業稅", "稅費合計", "營業稅稅基",
]

_STORAGE = str(DB.storage_root())
UPLOAD_DIR = os.path.join(_STORAGE, "uploads")
OPEN_CACHE = os.path.join(_STORAGE, "open_cache")
ATT_CACHE = os.path.join(_STORAGE, "attachments")
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(OPEN_CACHE, exist_ok=True)
os.makedirs(ATT_CACHE, exist_ok=True)

MAX_UPLOAD = 20 * 1024 * 1024
MAX_JSON_BODY = 32 * 1024 * 1024
OPEN_CACHE_ALLOW_EXT = {".xlsx", ".xls", ".csv", ".pdf"}

WD_BANK_OPTS = [
    "臺灣銀行", "元大商業銀行", "玉山商業銀行", "臺灣土地銀行",
    "合作金庫商業銀行", "中華郵政", "華南商業銀行", "台新國際商業銀行",
    "第一商業銀行", "彰化商業銀行", "中國信託商業銀行", "台中商業銀行",
    "永豐商業銀行", "台北富邦商業銀行", "臺灣中小企業銀行", "臺灣新光商業銀行",
    "兆豐國際商業銀行", "國泰世華商業銀行", "高雄銀行", "王道商銀",
    "聯邦商業銀行",
]

_MIME = {
    ".pdf": "application/pdf",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

_SAFE_NAME_RE = re.compile(r"^[\w\u4e00-\u9fff.\- ()（）]+$")
_ALLOWED_ORIGINS = {
    f"http://127.0.0.1:{PORT}",
    f"http://localhost:{PORT}",
    f"http://[::1]:{PORT}",
}

_base_lock = threading.Lock()
_active_cache = {"code": str(_cfg.get("active_year") or "2026"), "year": str(_cfg.get("active_year") or "2026")}
_base_loaded = False


def _ensure_ledger_loaded():
    global _base_loaded
    if _base_loaded:
        return
    with _base_lock:
        if _base_loaded:
            return
        try:
            row = DB.active_ledger()
            _active_cache["code"] = row["code"]
            _active_cache["year"] = row["year"]
            _base_loaded = True
        except Exception:
            pass


def get_base():
    _ensure_ledger_loaded()
    with _base_lock:
        return _active_cache["code"]


def get_year():
    _ensure_ledger_loaded()
    with _base_lock:
        return _active_cache["year"]


def get_base_info():
    rows = DB.list_ledgers()
    act = DB.active_ledger()
    with _base_lock:
        _active_cache["code"] = act["code"]
        _active_cache["year"] = act["year"]
    return {
        "ok": True,
        "engine": "postgresql",
        "active_year": act["year"],
        "active_base": act["code"],
        "bases": [
            {
                "year": r["year"],
                "base_token": r["code"],
                "label": r["label"],
                "active": bool(r["is_active"]),
            }
            for r in rows
        ],
    }


def switch_base(year, save=True):
    row = DB.switch_ledger(year)
    if not row:
        return {"ok": False, "error": f"尚未建立 {year} 年度帳套"}
    with _base_lock:
        _active_cache["code"] = row["code"]
        _active_cache["year"] = row["year"]
    return get_base_info()


def register_base(year, base_token="", label="", activate=False):
    try:
        row = DB.add_ledger(year, label=label, activate=activate)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if activate:
        with _base_lock:
            _active_cache["code"] = row["code"]
            _active_cache["year"] = row["year"]
    return get_base_info()


def tbl(key_or_name, base_tok=None):
    """將邏輯鍵（如 T_TAX / company）解析為 PostgreSQL 對應業務表名。"""
    if key_or_name in TABLE_NAMES:
        return TABLE_NAMES[key_or_name]
    return DB.biz_table(key_or_name)


def list_base_tables(base_tok=None, force=False):
    return {name: name for name, _ in DB.TABLE_SPECS}


def api_err(error, code="ERR_BAD_REQUEST", **extra):
    out = {"ok": False, "code": code, "error": str(error)}
    out.update(extra)
    return out


def _mime_of(name):
    return _MIME.get(os.path.splitext(name)[1].lower(), "application/octet-stream")


def _valid_upload_name(name):
    if not isinstance(name, str) or not name or len(name) > 200:
        return False
    if name in (".", "..") or name.startswith(".") or ".." in name:
        return False
    if any(ch in name for ch in "/\\:\x00<>\"|?*"):
        return False
    if os.path.basename(name) != name:
        return False
    return bool(_SAFE_NAME_RE.match(name))


def _safe_join(root, name):
    if not _valid_upload_name(name):
        raise ValueError(f"不安全的檔名：{name!r}")
    root_real = os.path.realpath(root)
    cand = os.path.realpath(os.path.join(root_real, name))
    if not cand.startswith(root_real + os.sep):
        raise ValueError(f"路徑超出允許目錄：{name!r}")
    return cand


def _cleanup_uploads(paths):
    up_root = os.path.realpath(UPLOAD_DIR)
    for p in (paths or []):
        try:
            if not p:
                continue
            ap = os.path.realpath(p)
            if ap.startswith(up_root + os.sep) and os.path.exists(ap):
                os.remove(ap)
                parent = os.path.dirname(ap)
                if parent != up_root and os.path.basename(parent).startswith("tax_"):
                    try:
                        os.rmdir(parent)
                    except OSError:
                        pass
        except OSError:
            pass


def _disp_name(path_or_name):
    nm = os.path.basename(path_or_name or "")
    return re.sub(r"__\d+(?=\.[^.]+$)", "", nm)


def _att_url(tid, rid, tok, name=""):
    if not (tid and rid and tok):
        return ""
    return f"/att?t={quote(tid)}&r={quote(rid)}&f={quote(tok)}&n={quote(name or '')}"


def _att_info(v):
    if isinstance(v, list) and v:
        a = v[0]
        if isinstance(a, dict):
            return {
                "name": a.get("name") or "",
                "token": a.get("file_token") or a.get("token") or "",
                "n": len(v),
            }
    return None


def _ymd(v):
    if v in (None, ""):
        return ""
    if isinstance(v, (int, float)) and v > 1e11:
        dt = datetime.datetime.fromtimestamp(v / 1000.0)
        return dt.strftime("%Y/%m/%d")
    s = str(v).strip()
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}/{int(m.group(2)):02d}/{int(m.group(3)):02d}"
    return s
