#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PostgreSQL 核心資料層：連線池、CRUD、原生 SQL 彙總、公式計算、附件庫與帳套管理。"""
import atexit
from contextlib import contextmanager
import datetime
from decimal import Decimal, ROUND_HALF_UP
import sys
import hashlib
import json
import math
import os
import re
import secrets
import select
import shutil
import threading
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

HERE = Path(__file__).resolve().parent
TZ_TAIPEI = datetime.timezone(datetime.timedelta(hours=8))


def _valid_sha_hex(v):
    s = str(v or "").strip().lower()
    return s if re.fullmatch(r"[0-9a-f]{64}", s) else ""

# 23 張業務表名 ↔ PostgreSQL 真實表名
TABLE_SPECS = [
    ("01 公司", "t_01_company"),
    ("02 人", "t_02_person"),
    ("03 銀行帳戶", "t_03_bank"),
    ("04 門號", "t_04_phone"),
    ("05 賣場", "t_05_shop"),
    ("匯率參數", "t_rate"),
    ("06 公司履歷", "t_06_company_history"),
    ("07 賣場巡檢", "t_07_shop_inspect"),
    ("08 賣場戶主", "t_08_shop_owner"),
    ("09 賣場廠商", "t_09_shop_vendor"),
    ("10 對帳單彙總", "t_10_settlement"),
    ("11 對帳單明細", "t_11_settlement_detail"),
    ("12 稅單明細", "t_12_tax"),
    ("Summary", "t_income_summary"),
    ("Income", "t_income"),
    ("Service Fee Details", "t_service_fee"),
    ("Adjustment", "t_adjustment"),
    ("Adjustment Detail", "t_adjustment_detail"),
    ("Transaction Report", "t_wallet_report"),
    ("Transaction Detail", "t_wallet_detail"),
    ("15 批次提領", "t_15_batch_withdraw"),
    ("16 提領明細", "t_16_withdraw"),
    ("17 雜支帳本", "t_17_expense"),
]

NAME_TO_PG = dict(TABLE_SPECS)
PG_TO_NAME = {pg: nm for nm, pg in TABLE_SPECS}

# 受「月度關帳鎖定」保護的帳務資料表（基礎主檔 01~09 與匯率參數不鎖定）
PERIOD_LOCK_TABLES = {
    "10 對帳單彙總", "11 對帳單明細", "12 稅單明細",
    "Summary", "Income", "Service Fee Details", "Adjustment", "Adjustment Detail",
    "Transaction Report", "Transaction Detail",
    "15 批次提領", "16 提領明細", "17 雜支帳本", "收支帳本",
}


class MonthLockedError(RuntimeError):
    """試圖異動已關帳鎖定月份之帳務資料時拋出。"""

    def __init__(self, ym_keys, table_name=""):
        self.ym_keys = sorted({str(m) for m in (ym_keys or []) if m})
        self.table_name = table_name or ""
        yms_txt = "、".join(
            f"{m[:4]}-{m[4:]}" if len(m) == 6 else m for m in self.ym_keys
        )
        super().__init__(
            f"月份 {yms_txt} 已關帳鎖定，禁止對「{self.table_name}」進行新增、修改或刪除；"
            f"如需異動請先至「關帳與備份」解鎖該月份。"
        )


class IdempotencyConflictError(ValueError):
    """同一 client_request_id 對應到不同請求內容時拋出，避免把未生效變更誤判為成功。"""


class MultipleLedgersError(RuntimeError):
    """資料庫偵測到多個不同 ledger_code（舊多帳套殘留），為防止誤讀寫而安全阻擋操作。"""

    def __init__(self, codes_by_table):
        self.codes_by_table = {k: sorted(v) for k, v in (codes_by_table or {}).items() if v}
        self.ledger_codes = sorted({c for vals in self.codes_by_table.values() for c in vals})
        details = "；".join(
            f"{tbl}: {', '.join(codes)}" for tbl, codes in sorted(self.codes_by_table.items())
        )
        super().__init__(
            f"偵測到資料庫存在多個不同帳套識別碼（{', '.join(self.ledger_codes)}），"
            f"歸屬不明，已安全阻止讀寫操作以免誤讀或污染資料；請人工確認並清理後再重新啟動。"
            f"（來源明細：{details}）"
        )

# 各表公式／查詢欄位集合（供 field_list 與 writable_fields 識別）
FORMULA_FIELDS = {
    "03 銀行帳戶": {"銀行全稱"},
    "05 賣場": {"業務聯絡電話", "銀行戶名", "公司統一編號", "營運商聯絡電話", "銀行全稱", "銀行帳號", "門號者", "公司負責人"},
    "10 對帳單彙總": {"檢核結果", "檢核1_合計", "檢核2_應開", "檢核3_未稅營業稅", "檢核4_營業稅率"},
    "12 稅單明細": {"檢核結果", "檢核1_合計", "檢核2_營業稅", "檢核3_稅單號", "檢核4_統編"},
    "Summary": {
        "檢核摘要", "營業額總計", "購買總金額 小計", "總花費_計算", "彙總檢核", "銀行資訊",
        "全部入帳金額", "營業額差異", "累計帳款調整", "總花費", "帳號類型",
        "賣家運費總支付 小計", "營業額_計算", "全部入帳_計算",
        "優惠碼 ＆ 回饋金 小計", "成交 ＆ 金流手續費 小計", "入帳差異",
    },
    "Income": {"所屬報表識別號", "所屬結算年月KEY"},
    "Service Fee Details": {"所屬結算年月KEY"},
    "Adjustment": {"所屬結算年月KEY", "累計帳款調整"},
    "Adjustment Detail": {"所屬結算年月KEY"},
    "Transaction Report": {"明細筆數_計算", "合計差異", "彙總檢核", "筆數差異", "明細金額_計算", "檢核摘要"},
}

# 各表標準可寫入欄位（供舊有匯入程式與缺少 table_fields.json 時的白名單備援，與 table_fields.json 對齊）
WRITABLE_FIELDS = {
    "10 對帳單彙總": [
        "報表識別號", "賣場帳號", "蝦皮帳號", "銷帳序號", "對帳區間", "結算年月KEY", "發票日期",
        "會員編號", "發票收件截止日", "所屬賣場", "來源檔案", "明細",
        "買家支付商品金額A", "買家支付運費金額B", "買家退款金額C", "賣場優惠券D",
        "合計總金額", "非當月個案調整E", "應開立發票金額", "銷售金額未稅", "營業稅",
        "發票筆數", "服務費總金額", "應開發票金額明細加總", "差異", "備註", "對帳單PDF",
    ],
    "11 對帳單明細": [
        "銷帳序號", "蝦皮帳號", "對帳區間", "類型", "訂單編號", "對帳月份",
        "買家支付商品金額", "買家支付運費金額", "買家退款金額", "賣場優惠券",
        "合計總金額", "應開立發票金額", "發票筆數", "服務費總金額",
        "對帳單彙總", "所屬對帳單", "來源檔案",
    ],
    "12 稅單明細": [
        "報表識別號", "稅單號碼", "統一編號", "納稅義務人", "進口貨物日期", "進口年月",
        "提裝貨單號碼", "提裝貨單號", "快遞業者", "報單號碼", "報關行箱號",
        "船(機)名及呼號(班次)", "船機名及呼號",
        "貨名", "件數", "列印者代號", "填發日期", "填發日期（繳款日期）", "填發關員", "備註",
        "進口稅", "推廣貿易服務費", "營業稅", "稅費合計", "營業稅稅基", "稅單PDF",
    ],
    "Summary": [
        "報表識別號", "賣場帳號", "結算年月KEY", "期間起", "期間迄", "關聯：賣場",
        "商品原價", "賣場商品促銷折扣", "退款金額",
        "蝦皮補貼金額", "賣場優惠券", "賣家蝦幣回饋券", "賣家負擔共資券", "賣家負擔蝦幣回饋共資券",
        "買家支付運費", "運費折扣", "蝦皮補助運費", "蝦皮代付運費", "退貨運費",
        "賣場運費補助(參考用)", "AMS推廣費用", "成交手續費", "其他服務費", "金流與系統處理費",
        "銀行名稱", "銀行帳號", "銀行帳號姓名", "銀行帳號來源", "匯出日期",
        "進帳明細", "服務費明細", "帳款調整", "來源檔案", "備註",
    ],
    "Income": [
        "關聯：進帳報表", "訂單編號", "序號", "買家帳號", "訂單成立日期", "撥款完成日期",
        "錢包入帳日期", "錢包入帳金額", "商品原價", "賣場商品促銷折扣", "退款金額", "蝦皮補貼金額",
        "賣場優惠券", "賣家蝦幣回饋券", "賣家負擔共資券", "賣家負擔蝦幣回饋共資券",
        "買家支付運費", "運費折扣", "蝦皮補助運費", "蝦皮代付運費", "退貨運費",
        "賣場運費補助(參考用)", "AMS推廣費用", "成交手續費", "其他服務費", "金流與系統處理費",
        "金流與系統處理費率", "分期付款期數", "損失賠償", "撥款來源", "優惠代碼", "退款編號",
        "退貨運費退款", "買家支付商品金額", "買家支付運費金額", "付款方式", "買家付款方式", "訂單類型",
        "賣家帳號", "賣場帳號", "期間起", "期間迄", "來源檔案", "備註",
    ],
    "Service Fee Details": [
        "關聯：進帳報表", "訂單編號", "序號", "項目類型", "賣家帳號", "期間起", "期間迄", "來源檔案",
        "免運補貼方案(長期版) 7% 服務費", "免運及進階賣家專案 6% 服務費",
        "物流隱碼服務費", "蝦幣回饋專案(長期版5倍) 1.5%",
        "蝦皮店到店-環保無包裝訂單處理費", "預購訂單服務費", "費用合計",
    ],
    "Adjustment": [
        "報表識別號", "賣家帳號", "賣場帳號", "關聯：進帳報表", "期間起", "期間迄",
        "相關訂單編號", "調整原因", "調整原因摘要", "筆數", "明細", "來源檔案", "備註",
    ],
    "Adjustment Detail": [
        "關聯：Adjustment", "關聯：進帳報表", "賣家帳號", "期間起", "期間迄",
        "撥款日期", "撥款完成日期", "錢包入帳日期", "相關訂單編號", "訂單編號",
        "調整種類描述", "調整類型", "調整原因", "金額", "調整完成日期",
        "序號", "識別", "識別號", "來源檔案", "備註",
    ],
    "Transaction Report": [
        "報表識別號", "賣家帳號", "結算年月KEY", "開始日期", "結束日期", "批次", "幣值",
        "進帳總計", "支出總計", "進帳筆數", "支出筆數", "關聯：賣場", "交易明細", "來源檔案", "備註",
    ],
    "Transaction Detail": [
        "交易識別", "關聯：Transaction Report", "賣家帳號", "結算年月KEY", "批次",
        "交易日期", "日期", "交易類型", "描述", "說明", "訂單編號", "進帳/支出", "資金流向",
        "金額", "狀態", "損益", "待調整金額", "餘額", "備註",
    ],
}

# 上傳入帳各表必填之查重鍵與父表關聯欄位（缺一不可，寫入前統一守衛）
REQUIRED_UPLOAD_FIELDS: dict[str, tuple[str, ...]] = {
    "10 對帳單彙總": ("報表識別號", "賣場帳號", "銷帳序號", "所屬賣場", "來源檔案"),
    "11 對帳單明細": ("訂單編號", "對帳單彙總", "來源檔案"),
    "12 稅單明細": ("報表識別號", "稅單號碼", "統一編號", "納稅義務人"),
    "Summary": ("報表識別號", "賣場帳號", "期間起", "期間迄", "結算年月KEY", "關聯：賣場"),
    "Income": ("賣家帳號", "期間起", "訂單編號", "序號", "關聯：進帳報表"),
    "Service Fee Details": ("賣家帳號", "期間起", "訂單編號", "關聯：進帳報表"),
    "Adjustment": ("賣家帳號", "期間起", "關聯：進帳報表"),
    "Adjustment Detail": ("識別", "賣家帳號", "期間起", "期間迄", "關聯：Adjustment"),
    "Transaction Report": ("報表識別號", "賣家帳號", "開始日期", "結束日期", "結算年月KEY"),
    "Transaction Detail": ("交易識別", "賣家帳號", "結算年月KEY", "關聯：Transaction Report"),
}

_POOL = None
_POOL_LOCK = threading.Lock()
_SCHEMA_READY = False
_SERVER_RUN_LOCK_GUARD = threading.Lock()
_SERVER_RUN_LOCK_CONN = None
_SERVER_RUN_LOCK_KEY: tuple[str, str] | None = None
_SERVER_RUN_LOCK_META: tuple[str, str] | None = None
_SERVER_RUN_LOCK_LAST_PROBE_TS: float = 0.0
_SERVER_RUN_LOCK_LAST_HEAL_TS: float = 0.0
_SERVER_RUN_LOCK_PROBE_INTERVAL_SEC: float = 15.0
_SERVER_RUN_LOCK_HEAL_INTERVAL_SEC: float = 5.0


def load_config():
    cfg_path = HERE / "config.json"
    cfg = {}
    if cfg_path.is_file():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    local_path = HERE / "config.local.json"
    if local_path.is_file():
        loc = json.loads(local_path.read_text(encoding="utf-8-sig"))
        for k, v in loc.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def pg_dsn():
    pg = load_config().get("pg") or {}
    host = os.environ.get("PGHOST") or pg.get("host", "127.0.0.1")
    port = os.environ.get("PGPORT") or pg.get("port", 5433)
    dbname = os.environ.get("PGDATABASE") or pg.get("dbname", "shopee_finance")
    user = os.environ.get("PGUSER") or pg.get("user", "shopee")
    password = os.environ.get("PGPASSWORD") or pg.get("password", "shopee_local_2026")
    return f"host={host} port={port} dbname={dbname} user={user} password={password}"


def storage_root():
    rel = load_config().get("storage_dir") or "storage"
    p = Path(rel)
    if not p.is_absolute():
        p = HERE / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def _server_run_lock_key(ledger: str, run_id: str) -> tuple[str, str]:
    return (f"server_run:{str(ledger or '').strip()}", str(run_id or "").strip())


def _is_conn_socket_readable(conn) -> bool:
    """非阻塞檢查閒置長連線 socket 是否有未讀事件（如 PG 主動送出 FATAL 57P01 或 EOF）。"""
    fileno_fn = getattr(conn, "fileno", None)
    if not callable(fileno_fn):
        return False
    try:
        fd = fileno_fn()
        if fd is None or fd < 0:
            return True
        rlist, _, _ = select.select([fd], [], [], 0.0)
        return bool(rlist)
    except Exception:
        return True


def _close_server_run_lock_conn(conn, lock_key: tuple[str, str] | None = None) -> None:
    if conn is None:
        return
    try:
        if lock_key and not getattr(conn, "closed", True):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_advisory_unlock(hashtext(%s), hashtext(%s))",
                    lock_key,
                )
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _open_server_run_lock_conn(lock_key: tuple[str, str]):
    """建立獨立長連線（含 connect_timeout 與 TCP keepalive）並嘗試取得 session 諮詢鎖。"""
    conn = psycopg.connect(
        pg_dsn(),
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=5,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=3,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_try_advisory_lock(hashtext(%s), hashtext(%s)) AS acquired",
                lock_key,
            )
            row = cur.fetchone() or {}
            acquired = bool(row.get("acquired"))
        if acquired:
            return conn
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        raise
    try:
        conn.close()
    except Exception:
        pass
    return None


def acquire_server_run_lock(ledger: str, run_id: str) -> bool:
    """以獨立長連線持有行程專屬 PostgreSQL session 諮詢鎖（啟用 TCP keepalive、不經連線池、不隨連線池關閉釋放）。"""
    global _SERVER_RUN_LOCK_CONN, _SERVER_RUN_LOCK_KEY, _SERVER_RUN_LOCK_META, _SERVER_RUN_LOCK_LAST_PROBE_TS
    led = str(ledger or "").strip()
    rid = str(run_id or "").strip()
    if not rid:
        return False
    lock_key = _server_run_lock_key(led, rid)
    with _SERVER_RUN_LOCK_GUARD:
        _SERVER_RUN_LOCK_META = (led, rid)
        if _SERVER_RUN_LOCK_CONN is not None and not getattr(_SERVER_RUN_LOCK_CONN, "closed", True):
            if _SERVER_RUN_LOCK_KEY == lock_key:
                try:
                    with _SERVER_RUN_LOCK_CONN.cursor() as cur:
                        cur.execute("SELECT 1")
                        cur.fetchone()
                    _SERVER_RUN_LOCK_LAST_PROBE_TS = time.monotonic()
                    return True
                except Exception:
                    pass
            _release_server_run_lock_locked(clear_meta=False)
        conn = _open_server_run_lock_conn(lock_key)
        if conn is not None:
            _SERVER_RUN_LOCK_CONN = conn
            _SERVER_RUN_LOCK_KEY = lock_key
            _SERVER_RUN_LOCK_LAST_PROBE_TS = time.monotonic()
            return True
        return False


def _release_server_run_lock_locked(clear_meta: bool = True) -> None:
    global _SERVER_RUN_LOCK_CONN, _SERVER_RUN_LOCK_KEY, _SERVER_RUN_LOCK_META
    global _SERVER_RUN_LOCK_LAST_PROBE_TS, _SERVER_RUN_LOCK_LAST_HEAL_TS
    conn = _SERVER_RUN_LOCK_CONN
    lock_key = _SERVER_RUN_LOCK_KEY
    _SERVER_RUN_LOCK_CONN = None
    _SERVER_RUN_LOCK_KEY = None
    if clear_meta:
        _SERVER_RUN_LOCK_META = None
        _SERVER_RUN_LOCK_LAST_PROBE_TS = 0.0
        _SERVER_RUN_LOCK_LAST_HEAL_TS = 0.0
    _close_server_run_lock_conn(conn, lock_key)


def release_server_run_lock() -> None:
    """關閉伺服器時釋放行程 session 諮詢鎖並關閉獨立長連線。"""
    with _SERVER_RUN_LOCK_GUARD:
        _release_server_run_lock_locked(clear_meta=True)


def _maybe_heal_server_run_lock(ledger: str, run_id: str = "") -> bool:
    """建批、認領或續約時節流檢查行程諮詢鎖長連線；若已中斷則重連並重驗 meta 避免與關機交錯殘留。"""
    global _SERVER_RUN_LOCK_CONN, _SERVER_RUN_LOCK_KEY
    global _SERVER_RUN_LOCK_LAST_PROBE_TS, _SERVER_RUN_LOCK_LAST_HEAL_TS
    led = str(ledger or "").strip()
    rid = str(run_id or "").strip()

    now = time.monotonic()
    with _SERVER_RUN_LOCK_GUARD:
        meta = _SERVER_RUN_LOCK_META
        if meta is None:
            return False
        meta_ledger, meta_run_id = meta
        if led != meta_ledger or (rid and rid != meta_run_id):
            return False
        conn = _SERVER_RUN_LOCK_CONN
        dead = conn is None or bool(getattr(conn, "closed", True))
        if not dead:
            need_probe = _is_conn_socket_readable(conn) or (
                (now - _SERVER_RUN_LOCK_LAST_PROBE_TS) >= _SERVER_RUN_LOCK_PROBE_INTERVAL_SEC
            )
            if not need_probe:
                return True
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
                _SERVER_RUN_LOCK_LAST_PROBE_TS = now
                return True
            except Exception:
                _release_server_run_lock_locked(clear_meta=False)
                dead = True
        if not dead:
            return True
        if (now - _SERVER_RUN_LOCK_LAST_HEAL_TS) < _SERVER_RUN_LOCK_HEAL_INTERVAL_SEC:
            return False
        _SERVER_RUN_LOCK_LAST_HEAL_TS = now
        lock_key = _server_run_lock_key(meta_ledger, meta_run_id)

    # 重連前與安裝前皆重驗 _SERVER_RUN_LOCK_META == meta，防止關機期間交錯重建長連線
    if _SERVER_RUN_LOCK_META != meta:
        return False
    try:
        new_conn = _open_server_run_lock_conn(lock_key)
    except Exception:
        return False
    if new_conn is None:
        return False

    with _SERVER_RUN_LOCK_GUARD:
        if _SERVER_RUN_LOCK_META != meta:
            _close_server_run_lock_conn(new_conn, lock_key)
            return False
        if _SERVER_RUN_LOCK_CONN is not None and not getattr(_SERVER_RUN_LOCK_CONN, "closed", True):
            _close_server_run_lock_conn(new_conn, lock_key)
            return True
        _SERVER_RUN_LOCK_CONN = new_conn
        _SERVER_RUN_LOCK_KEY = lock_key
        _SERVER_RUN_LOCK_LAST_PROBE_TS = time.monotonic()
        return True


def is_server_run_alive(cur, ledger: str, target_run_id: str, current_run_id: str = "") -> bool:
    """以非阻塞交易級諮詢鎖探測目標 server_run_id 是否存活（單次往返，隨交易 COMMIT/ROLLBACK 自動釋放，絕不洩漏）。"""
    target = str(target_run_id or "").strip()
    if not target:
        return False
    if current_run_id and target == str(current_run_id).strip():
        return True
    lock_key = _server_run_lock_key(ledger, target)
    cur.execute(
        "SELECT pg_try_advisory_xact_lock(hashtext(%s), hashtext(%s)) AS acquired",
        lock_key,
    )
    row = cur.fetchone() or {}
    return not bool(row.get("acquired"))


def close_pool():
    global _POOL, _SCHEMA_READY
    with _POOL_LOCK:
        if _POOL is not None:
            try:
                _POOL.close()
            except Exception:
                pass
            _POOL = None
        _SCHEMA_READY = False


atexit.register(release_server_run_lock)
atexit.register(close_pool)


def get_pool():
    global _POOL, _SCHEMA_READY
    if _POOL is not None and _SCHEMA_READY:
        return _POOL
    with _POOL_LOCK:
        if _POOL is not None and _SCHEMA_READY:
            return _POOL
        created_now = False
        pool = _POOL
        if pool is None:
            pg = load_config().get("pg") or {}
            pool = ConnectionPool(
                conninfo=pg_dsn(),
                min_size=int(pg.get("min_size", 2)),
                max_size=int(pg.get("max_size", 20)),
                kwargs={"row_factory": dict_row, "autocommit": False},
                open=True,
                timeout=15.0,
            )
            created_now = True
        try:
            if not _SCHEMA_READY:
                _apply_schema(pool)
                _SCHEMA_READY = True
            _POOL = pool
        except Exception:
            _SCHEMA_READY = False
            if created_now:
                try:
                    pool.close()
                except Exception:
                    pass
                _POOL = None
            raise
    return _POOL


def _assert_existing_tables_have_ledger_code(cur):
    """冷啟套用 schema.sql 前先核對既有業務／系統表是否缺少 ledger_code 欄位。

    - 全新空庫（表尚不存在）：直接放行，由 schema.sql 正常建表與建索引；
    - 既有表已存在但缺少 ledger_code：立即拋出明確指出表名與 ledger_code 的 RuntimeError，
      絕不自動猜補代碼、不改動既有資料，亦不外洩未指明表名的原始 UndefinedColumn 錯誤。
    """
    cur.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = current_schema()
          AND table_name = ANY(%s)
        """,
        (list(_LEDGER_DATA_TABLES),),
    )
    existing_tables = sorted(r["table_name"] for r in cur.fetchall() if r.get("table_name"))
    if not existing_tables:
        return
    cur.execute(
        """
        SELECT table_name
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = ANY(%s)
          AND column_name = 'ledger_code'
        """,
        (existing_tables,),
    )
    have_col = {r["table_name"] for r in cur.fetchall() if r.get("table_name")}
    missing_tables = [t for t in existing_tables if t not in have_col]
    if missing_tables:
        detail = "、".join(missing_tables)
        raise RuntimeError(
            f"本機 PostgreSQL 既有資料表缺少必要欄位 ledger_code：{detail}。"
            "請人工核對並補齊 schema.sql 結構後重試（系統不會自動猜補帳套代碼或改動既有資料）。"
        )


class CommitOutcomeUnknownError(RuntimeError):
    """資料庫提交回應逾時或連線中斷導致提交結果不明時拋出（不應誤刪原件）。"""


class CommitRolledBackError(RuntimeError):
    """提交結果經有界重新核對後確認原交易已回滾、未寫入任何資料，可安全重試。"""


class StaleClaimError(RuntimeError):
    """上傳明細已被新重試接管（claim_version 過期），拒絕覆寫狀態。"""


def _retry_on_deadlock(fn, max_retries=4):
    """遇到 PostgreSQL 死鎖（40P01）或序列化衝突（40001）時進行有界退避重試。"""
    delay = 0.02
    for attempt in range(max_retries):
        try:
            return fn()
        except Exception as exc:
            sqlstate = getattr(exc, "sqlstate", None)
            if sqlstate in ("40P01", "40001") and attempt + 1 < max_retries:
                time.sleep(delay * (attempt + 1))
                continue
            raise


# 安全平滑升級之業務鍵唯一約束清單（既有舊庫若已存在歷史重複則跳過不破壞升級，新庫與乾淨舊庫即刻生效）
_SAFE_UNIQUE_INDEX_DDLS = (
    ("uq_attachments_storage_path", "CREATE UNIQUE INDEX IF NOT EXISTS uq_attachments_storage_path ON attachments (storage_path)"),
    ("uq_t12_ledger_taxno_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_t12_ledger_taxno_nonempty ON t_12_tax (ledger_code, tax_no) WHERE tax_no <> ''"),
    ("uq_t10_ledger_acct_serial_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_t10_ledger_acct_serial_nonempty ON t_10_settlement (ledger_code, (COALESCE(fields->>'賣場帳號', '')), serial_no) WHERE serial_no <> ''"),
    ("uq_t11_ledger_order_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_t11_ledger_order_nonempty ON t_11_settlement_detail (ledger_code, order_no) WHERE order_no <> ''"),
    ("uq_twr_ledger_period_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_twr_ledger_period_nonempty ON t_wallet_report (ledger_code, acct, (COALESCE(fields->>'開始日期', '')), (COALESCE(fields->>'結束日期', ''))) WHERE acct <> '' AND COALESCE(fields->>'開始日期', '') <> ''"),
    ("uq_twd_ledger_txid_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_twd_ledger_txid_nonempty ON t_wallet_detail (ledger_code, tx_id) WHERE tx_id <> ''"),
    ("uq_tincsum_ledger_acct_start_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_tincsum_ledger_acct_start_nonempty ON t_income_summary (ledger_code, acct, (COALESCE(fields->>'期間起', ''))) WHERE acct <> '' AND COALESCE(fields->>'期間起', '') <> ''"),
    ("uq_tadj_ledger_acct_start_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_tadj_ledger_acct_start_nonempty ON t_adjustment (ledger_code, (COALESCE(fields->>'賣家帳號', '')), (COALESCE(fields->>'期間起', ''))) WHERE COALESCE(fields->>'賣家帳號', '') <> '' AND COALESCE(fields->>'期間起', '') <> ''"),
    ("uq_tadjd_ledger_ident_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_tadjd_ledger_ident_nonempty ON t_adjustment_detail (ledger_code, (COALESCE(fields->>'識別', ''))) WHERE COALESCE(fields->>'識別', '') <> ''"),
    ("uq_tincome_ledger_acct_start_order_seq_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_tincome_ledger_acct_start_order_seq_nonempty ON t_income (ledger_code, (COALESCE(fields->>'賣家帳號', '')), (COALESCE(fields->>'期間起', '')), order_no, (COALESCE(fields->>'序號', ''))) WHERE order_no <> '' AND COALESCE(fields->>'賣家帳號', '') <> ''"),
    ("uq_tfee_ledger_acct_start_order_nonempty", "CREATE UNIQUE INDEX IF NOT EXISTS uq_tfee_ledger_acct_start_order_nonempty ON t_service_fee (ledger_code, (COALESCE(fields->>'賣家帳號', '')), (COALESCE(fields->>'期間起', '')), order_no) WHERE order_no <> '' AND COALESCE(fields->>'賣家帳號', '') <> ''"),
)

# 啟動時未能建立之唯一索引（既有舊庫含重複鍵）：保留舊資料不自動刪改，於啟動列出供人工清查
UNBUILT_UNIQUE_INDEXES = []


def get_unbuilt_unique_indexes():
    return list(UNBUILT_UNIQUE_INDEXES)


_SINGLE_LEDGER_GUARD_TABLE = "t_single_ledger_guard"
_SINGLE_LEDGER_TRIGGER_FN = "enforce_single_ledger_code"
_SINGLE_LEDGER_LEDGERS_FN = "enforce_single_ledger_ledgers"
_SINGLE_LEDGER_TRIGGER_SKIP = {_SINGLE_LEDGER_GUARD_TABLE}


def _sync_single_ledger_guard(cur):
    """啟動／遷移時一次性全庫核對帳套，維護單帳套守衛列（執行期只需查此單列，不再逐表掃描）。"""
    all_codes, _ = _scan_distinct_ledgers(cur)
    if len(all_codes) == 1:
        code = next(iter(all_codes))
        cur.execute(
            """
            INSERT INTO t_single_ledger_guard (id, ledger_code)
            VALUES (1, %s)
            ON CONFLICT (id) DO UPDATE
                SET ledger_code = EXCLUDED.ledger_code, updated_at = now()
            WHERE t_single_ledger_guard.ledger_code IS DISTINCT FROM EXCLUDED.ledger_code
            """,
            (code,),
        )
    elif len(all_codes) == 0:
        cur.execute("DELETE FROM t_single_ledger_guard WHERE id = 1")


def _ensure_single_ledger_triggers(cur):
    """以資料庫觸發器強制單帳套：任何寫入第二個 ledger_code 的來源（含舊入口）都會被資料庫拒絕。"""
    cur.execute(
        f"""
        CREATE OR REPLACE FUNCTION {_SINGLE_LEDGER_TRIGGER_FN}() RETURNS trigger AS $$
        DECLARE
            guard_code TEXT;
        BEGIN
            SELECT ledger_code INTO guard_code FROM t_single_ledger_guard WHERE id = 1;
            IF guard_code IS NOT NULL AND BTRIM(COALESCE(guard_code, '')) <> ''
               AND NEW.ledger_code IS DISTINCT FROM guard_code THEN
                RAISE EXCEPTION '單帳套模式禁止寫入第二個不同的帳套代碼：%（目前唯一帳套為 %）',
                    NEW.ledger_code, guard_code USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    cur.execute(
        f"""
        CREATE OR REPLACE FUNCTION {_SINGLE_LEDGER_LEDGERS_FN}() RETURNS trigger AS $$
        DECLARE
            guard_code TEXT;
        BEGIN
            SELECT ledger_code INTO guard_code FROM t_single_ledger_guard WHERE id = 1;
            IF guard_code IS NOT NULL AND BTRIM(COALESCE(guard_code, '')) <> ''
               AND NEW.code IS DISTINCT FROM guard_code THEN
                RAISE EXCEPTION '單帳套模式禁止新增第二個帳套代碼：%（目前唯一帳套為 %）',
                    NEW.code, guard_code USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    cur.execute("DROP TRIGGER IF EXISTS trg_single_ledger_ledgers ON ledgers")
    cur.execute(
        f"CREATE TRIGGER trg_single_ledger_ledgers BEFORE INSERT OR UPDATE OF code ON ledgers "
        f"FOR EACH ROW EXECUTE FUNCTION {_SINGLE_LEDGER_LEDGERS_FN}()"
    )
    for pgt in _LEDGER_DATA_TABLES:
        if pgt in _SINGLE_LEDGER_TRIGGER_SKIP:
            continue
        cur.execute(f"DROP TRIGGER IF EXISTS trg_single_ledger_guard ON {pgt}")
        cur.execute(
            f"CREATE TRIGGER trg_single_ledger_guard BEFORE INSERT OR UPDATE OF ledger_code ON {pgt} "
            f"FOR EACH ROW EXECUTE FUNCTION {_SINGLE_LEDGER_TRIGGER_FN}()"
        )


def _apply_schema(pool):
    sql = (HERE / "schema.sql").read_text(encoding="utf-8-sig")
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_existing_tables_have_ledger_code(cur)
            cur.execute(sql)
            cur.execute(
                """
                ALTER TABLE t_11_settlement_detail
                ADD COLUMN IF NOT EXISTS parent_rid TEXT
                    GENERATED ALWAYS AS (COALESCE(fields->'對帳單彙總'->>0, '')) STORED
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_t11_ledger_parent ON t_11_settlement_detail (ledger_code, parent_rid)"
            )
            # 以 SAVEPOINT 嘗試建立防重唯一約束，確保既有含歷史重複的舊單庫仍可平滑啟動
            UNBUILT_UNIQUE_INDEXES.clear()
            for sp_name, ddl in _SAFE_UNIQUE_INDEX_DDLS:
                try:
                    cur.execute(f"SAVEPOINT sp_{sp_name}")
                    cur.execute(ddl)
                    cur.execute(f"RELEASE SAVEPOINT sp_{sp_name}")
                except Exception as exc:
                    cur.execute(f"ROLLBACK TO SAVEPOINT sp_{sp_name}")
                    cur.execute(f"RELEASE SAVEPOINT sp_{sp_name}")
                    UNBUILT_UNIQUE_INDEXES.append({"index": sp_name, "reason": str(exc).splitlines()[0][:200]})
            if UNBUILT_UNIQUE_INDEXES:
                names = "、".join(x["index"] for x in UNBUILT_UNIQUE_INDEXES)
                sys.stderr.write(
                    f"[schema] 既有資料含重複業務鍵，以下唯一索引未建立（舊資料完整保留，未自動刪改）：{names}\n"
                )
            cur.execute("SAVEPOINT sp_single_ledger_guard")
            try:
                _sync_single_ledger_guard(cur)
                _ensure_single_ledger_triggers(cur)
                cur.execute("RELEASE SAVEPOINT sp_single_ledger_guard")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT sp_single_ledger_guard")
                cur.execute("RELEASE SAVEPOINT sp_single_ledger_guard")
                raise
        conn.commit()


def pg_table(name_or_pg):
    if name_or_pg in NAME_TO_PG:
        return NAME_TO_PG[name_or_pg]
    if name_or_pg in PG_TO_NAME:
        return name_or_pg
    raise ValueError(f"未知資料表：{name_or_pg}")


def biz_table(name_or_pg):
    if name_or_pg in NAME_TO_PG:
        return name_or_pg
    if name_or_pg in PG_TO_NAME:
        return PG_TO_NAME[name_or_pg]
    raise ValueError(f"未知資料表：{name_or_pg}")


def _new_rid():
    return "pg_" + secrets.token_hex(8)


def _num(v):
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, list):
        return _num(v[0]) if v else 0.0
    if isinstance(v, dict):
        return _num(v.get("value") or v.get("text"))
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def _round_half_up(x):
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _s(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
    if isinstance(v, list):
        return "、".join(_s(x) for x in v if _s(x))
    if isinstance(v, dict):
        return _s(v.get("text") or v.get("name") or v.get("value") or "")
    return str(v)


def _rids(v):
    if not v:
        return []
    if isinstance(v, str):
        return [v] if v else []
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, str) and x:
                out.append(x)
            elif isinstance(x, dict):
                if isinstance(x.get("record_ids"), list):
                    out.extend(i for i in x["record_ids"] if i)
                elif x.get("record_id"):
                    out.append(x["record_id"])
        return out
    if isinstance(v, dict) and isinstance(v.get("record_ids"), list):
        return [i for i in v["record_ids"] if i]
    return []


def _clean_field_values(f):
    """正規化關聯欄位為純 record_id 字串陣列，清除空關聯字典，確保生成索引欄穩定命中。"""
    for k, v in list(f.items()):
        if isinstance(v, list) and v and isinstance(v[0], dict):
            if "file_token" in v[0] or "token" in v[0]:
                continue
            if "record_ids" in v[0] or "id" in v[0] or ("table_id" in v[0] and "text_arr" in v[0]):
                rids = []
                for item in v:
                    if not isinstance(item, dict):
                        if item:
                            rids.append(str(item))
                    elif isinstance(item.get("record_ids"), list):
                        rids.extend(str(x) for x in item["record_ids"] if x)
                    elif item.get("id"):
                        rids.append(str(item["id"]))
                    elif item.get("record_id"):
                        rids.append(str(item["record_id"]))
                f[k] = rids


def _compute_bank_local(f):
    parts = [
        _s(f.get("銀行名稱")).strip(),
        _s(f.get("銀行代號")).strip(),
        _s(f.get("銀行帳號")).strip(),
        _s(f.get("銀行戶名")).strip(),
    ]
    parts = [p for p in parts if p]
    if parts:
        f["銀行全稱"] = "-".join(parts)


# ==================== 公式與關聯欄位自動計算 ====================

def _compute_settlement_checks(f):
    a = _num(f.get("買家支付商品金額A"))
    b = _num(f.get("買家支付運費金額B"))
    c = _num(f.get("買家退款金額C"))
    d = _num(f.get("賣場優惠券D"))
    tot = _num(f.get("合計總金額"))
    e = _num(f.get("非當月個案調整E"))
    inv = _num(f.get("應開立發票金額"))
    net = _num(f.get("銷售金額未稅"))
    vat = _num(f.get("營業稅"))

    c1 = "PASS" if abs((a + b + c + d) - tot) < 0.01 else "FAIL"
    c2 = "PASS" if abs((tot + e) - inv) < 0.01 else "FAIL"
    c3 = "PASS" if abs((net + vat) - inv) < 0.01 else "FAIL"
    # 台灣含稅發票標準公式：未稅 = ROUND(應開立發票金額 / 1.05)，營業稅 = 應開立發票金額 - 未稅
    exp_vat = round(inv) - _round_half_up(Decimal(str(inv)) / Decimal("1.05"))
    c4 = "PASS" if abs(vat - exp_vat) < 0.01 else "FAIL"
    f["檢核1_合計"] = c1
    f["檢核2_應開"] = c2
    f["檢核3_未稅營業稅"] = c3
    f["檢核4_營業稅率"] = c4
    f["檢核結果"] = "已歸檔" if (c1 == c2 == c3 == c4 == "PASS") else "待確認"


def _mask_id_matches(masked, full):
    """比對遮罩身分證字號（如 F******936）與完整 10 碼身分證字號（如 F229123936）。"""
    m = _s(masked).strip().upper()
    u = _s(full).strip().upper()
    if len(m) != 10 or len(u) != 10:
        return False
    if not re.fullmatch(r"[A-Z][0-9*]{9}", m) or not re.fullmatch(r"[A-Z][0-9]{9}", u):
        return False
    return all(mc == "*" or mc == uc for mc, uc in zip(m, u))


def _fetch_company_tax_lookup(cur, ledger):
    """回傳 (全部有效統編集合, 自然人完整身分證清單 [(名稱, 負責人, 完整身分證)])。"""
    cur.execute(
        "SELECT tax_id, fields FROM t_01_company WHERE ledger_code = %s AND tax_id <> ''",
        (ledger,),
    )
    tids = set()
    personal_rows = []
    for r in cur.fetchall():
        tid = _s(r["tax_id"]).strip().upper()
        if not tid:
            continue
        tids.add(tid)
        if re.fullmatch(r"[A-Z][0-9]{9}", tid):
            cf = r["fields"] or {}
            name = _s(cf.get("名稱：公司／自然人")).strip()
            boss = _s(cf.get("負責人")).strip()
            if name or boss:
                personal_rows.append((name, boss, tid))
    return tids, personal_rows


def _unmask_personal_tax_id(f, personal_rows):
    """自然人稅單若統編為遮罩格式（如 F******936），依納稅義務人與遮罩規則比對 01 公司；唯一命中時自動還原為完整身分證字號。"""
    if not personal_rows:
        return False
    tid = _s(f.get("統一編號")).strip().upper()
    if "*" not in tid or not re.fullmatch(r"[A-Z][0-9*]{9}", tid):
        return False
    taxpayer = _s(f.get("納稅義務人")).strip()
    if not taxpayer:
        return False
    matches = {
        full_id
        for (name, boss, full_id) in personal_rows
        if (name == taxpayer or boss == taxpayer) and _mask_id_matches(tid, full_id)
    }
    if len(matches) == 1:
        f["統一編號"] = next(iter(matches))
        return True
    return False


def _compute_tax_checks(f, company_tax_ids):
    it = _num(f.get("進口稅"))
    pf = _num(f.get("推廣貿易服務費"))
    vat = _num(f.get("營業稅"))
    tot = _num(f.get("稅費合計"))
    base = _num(f.get("營業稅稅基"))
    no = _s(f.get("稅單號碼")).strip()
    tid = _s(f.get("統一編號")).strip()

    c1 = "PASS" if abs((it + pf + vat) - tot) < 0.01 else "FAIL"
    # 台灣海關多項貨物進口時採逐項計稅再加總，營業稅可能比 floor(稅基×5%) 多 +1 元（等同落於 [floor, ceil] 區間）
    exact_vat = Decimal(str(base)) * Decimal("0.05")
    vat_lo = math.floor(exact_vat)
    vat_hi = math.ceil(exact_vat)
    c2 = "PASS" if (vat_lo <= round(vat) <= vat_hi) else "FAIL"
    c3 = "PASS" if re.fullmatch(r"A[A-Z]I[0-9A-Z]{11}", no) else "FAIL"
    c4 = "PASS" if (tid and tid.upper() in company_tax_ids) else "FAIL"
    f["檢核1_合計"] = c1
    f["檢核2_營業稅"] = c2
    f["檢核3_稅單號"] = c3
    f["檢核4_統編"] = c4
    f["檢核結果"] = "已歸檔" if (c1 == c2 == c3 == c4 == "PASS") else "待確認"


def _compute_summary_local(f, shop_type_map):
    buy = _num(f.get("商品原價")) + _num(f.get("賣場商品促銷折扣")) + _num(f.get("退款金額"))
    promo = (
        _num(f.get("蝦皮補貼金額")) + _num(f.get("賣場優惠券")) + _num(f.get("賣家蝦幣回饋券"))
        + _num(f.get("賣家負擔共資券")) + _num(f.get("賣家負擔蝦幣回饋共資券"))
    )
    rev = buy + promo
    ship = (
        _num(f.get("買家支付運費")) + _num(f.get("運費折扣")) + _num(f.get("蝦皮補助運費"))
        + _num(f.get("蝦皮代付運費")) + _num(f.get("退貨運費"))
    )
    fee = (
        _num(f.get("AMS推廣費用")) + _num(f.get("成交手續費"))
        + _num(f.get("其他服務費")) + _num(f.get("金流與系統處理費"))
    )
    cost = ship + fee
    net = rev + cost

    f["購買總金額 小計"] = round(buy, 2)
    f["優惠碼 ＆ 回饋金 小計"] = round(promo, 2)
    f["營業額總計"] = round(rev, 2)
    f["賣家運費總支付 小計"] = round(ship, 2)
    f["成交 ＆ 金流手續費 小計"] = round(fee, 2)
    f["總花費"] = round(cost, 2)
    f["全部入帳金額"] = round(net, 2)

    bn, ba, bh = _s(f.get("銀行名稱")), _s(f.get("銀行帳號")), _s(f.get("銀行帳號姓名"))
    if bn or ba or bh:
        f["銀行資訊"] = f"{bn} / {ba} / {bh}"
    shop_rids = _rids(f.get("關聯：賣場"))
    if shop_rids and shop_rids[0] in shop_type_map:
        f["帳號類型"] = shop_type_map[shop_rids[0]]


def _refresh_tax_company_checks(cur, ledger):
    tids, personal_rows = _fetch_company_tax_lookup(cur, ledger)
    cur.execute("SELECT record_id, fields FROM t_12_tax WHERE ledger_code = %s", (ledger,))
    updates = []
    for row in cur.fetchall():
        f = dict(row["fields"])
        old_tid = f.get("統一編號")
        old_c2, old_c4, old_res = f.get("檢核2_營業稅"), f.get("檢核4_統編"), f.get("檢核結果")
        _unmask_personal_tax_id(f, personal_rows)
        _compute_tax_checks(f, tids)
        if (
            f.get("統一編號") != old_tid
            or f.get("檢核2_營業稅") != old_c2
            or f.get("檢核4_統編") != old_c4
            or f.get("檢核結果") != old_res
        ):
            updates.append((Jsonb(f), ledger, row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_12_tax SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
            updates,
        )


def _refresh_shop_lookups(cur, ledger, shop_rids=None):
    cur.execute("SELECT record_id, fields FROM t_01_company WHERE ledger_code = %s", (ledger,))
    comp = {r["record_id"]: r["fields"] for r in cur.fetchall()}
    cur.execute("SELECT record_id, fields FROM t_02_person WHERE ledger_code = %s", (ledger,))
    pers = {r["record_id"]: r["fields"] for r in cur.fetchall()}
    cur.execute("SELECT record_id, fields FROM t_03_bank WHERE ledger_code = %s", (ledger,))
    bank = {r["record_id"]: r["fields"] for r in cur.fetchall()}
    cur.execute("SELECT record_id, fields FROM t_04_phone WHERE ledger_code = %s", (ledger,))
    phon = {r["record_id"]: r["fields"] for r in cur.fetchall()}

    if shop_rids:
        cur.execute(
            "SELECT record_id, fields FROM t_05_shop WHERE ledger_code = %s AND record_id = ANY(%s)",
            (ledger, list(shop_rids)),
        )
    else:
        cur.execute("SELECT record_id, fields FROM t_05_shop WHERE ledger_code = %s", (ledger,))
    updates = []
    for row in cur.fetchall():
        f = dict(row["fields"])
        def _lookup(link_key, src_map, src_field):
            vals = [_s(src_map[i].get(src_field)) for i in _rids(f.get(link_key)) if i in src_map]
            vals = [v for v in vals if v]
            return "、".join(vals) if vals else ""

        f["公司統一編號"] = _lookup("關聯：公司", comp, "統一編號／身分證字號")
        f["公司負責人"] = _lookup("關聯：公司", comp, "負責人")
        f["營運商聯絡電話"] = _lookup("關聯：營運商", pers, "聯絡電話")
        f["業務聯絡電話"] = _lookup("關聯：業務", pers, "聯絡電話")
        f["銀行全稱"] = _lookup("關聯：銀行帳戶", bank, "銀行全稱")
        f["銀行戶名"] = _lookup("關聯：銀行帳戶", bank, "銀行戶名")
        f["銀行帳號"] = _lookup("關聯：銀行帳戶", bank, "銀行帳號")
        f["門號者"] = _lookup("關聯：門號", phon, "門號者")
        updates.append((Jsonb(f), ledger, row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_05_shop SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
            updates,
        )


def _refresh_summary_rollups(cur, ledger, summary_rids=None):
    """以原生 SQL 聚合 Income 與 Adjustment Detail，更新 Summary 檢核與公式欄位。"""
    cur.execute("SELECT record_id, acct_type FROM t_05_shop WHERE ledger_code = %s", (ledger,))
    shop_type = {r["record_id"]: r["acct_type"] for r in cur.fetchall() if r["acct_type"]}

    if summary_rids:
        cur.execute(
            "SELECT record_id, fields FROM t_income_summary WHERE ledger_code = %s AND record_id = ANY(%s)",
            (ledger, list(summary_rids)),
        )
    else:
        cur.execute("SELECT record_id, fields FROM t_income_summary WHERE ledger_code = %s", (ledger,))
    sums = cur.fetchall()
    if not sums:
        return

    keys = [r["fields"].get("報表識別號") or "" for r in sums]
    rids = [r["record_id"] for r in sums]

    # SQL 聚合 t_income（單次查詢，百萬筆也走索引）
    cur.execute(
        """
        SELECT report_key,
               COALESCE(SUM(NULLIF(fields->>'錢包入帳金額', '')::numeric), 0) AS net_sum,
               COALESCE(SUM(
                   COALESCE(NULLIF(fields->>'買家支付運費', '')::numeric, 0) +
                   COALESCE(NULLIF(fields->>'蝦皮補助運費', '')::numeric, 0) +
                   COALESCE(NULLIF(fields->>'蝦皮代付運費', '')::numeric, 0) +
                   COALESCE(NULLIF(fields->>'退貨運費', '')::numeric, 0) +
                   COALESCE(NULLIF(fields->>'AMS推廣費用', '')::numeric, 0) +
                   COALESCE(NULLIF(fields->>'成交手續費', '')::numeric, 0) +
                   COALESCE(NULLIF(fields->>'其他服務費', '')::numeric, 0) +
                   COALESCE(NULLIF(fields->>'金流與系統處理費', '')::numeric, 0)
               ), 0) AS cost_sum
        FROM t_income
        WHERE ledger_code = %s AND report_key = ANY(%s)
        GROUP BY report_key
        """,
        (ledger, keys),
    )
    inc_agg = {r["report_key"]: (float(r["net_sum"]), float(r["cost_sum"])) for r in cur.fetchall()}

    # SQL 聚合 t_adjustment -> 累計帳款調整
    cur.execute(
        """
        SELECT a.report_rid,
               COALESCE(SUM(NULLIF(d.fields->>'金額', '')::numeric), 0) AS adj_sum
        FROM t_adjustment a
        LEFT JOIN t_adjustment_detail d
               ON d.ledger_code = a.ledger_code AND d.adj_rid = a.record_id
        WHERE a.ledger_code = %s AND a.report_rid = ANY(%s)
        GROUP BY a.report_rid
        """,
        (ledger, rids),
    )
    adj_agg = {r["report_rid"]: float(r["adj_sum"]) for r in cur.fetchall()}

    updates = []
    for row in sums:
        f = dict(row["fields"])
        _compute_summary_local(f, shop_type)
        rk = f.get("報表識別號") or ""
        net_calc, cost_calc = inc_agg.get(rk, (0.0, 0.0))
        rev_calc = net_calc - cost_calc
        rev_diff = round(_num(f.get("營業額總計")) - rev_calc, 2)
        net_diff = round(_num(f.get("全部入帳金額")) - net_calc, 2)
        f["全部入帳_計算"] = round(net_calc, 2)
        f["總花費_計算"] = round(cost_calc, 2)
        f["營業額_計算"] = round(rev_calc, 2)
        f["營業額差異"] = rev_diff
        f["入帳差異"] = net_diff
        f["累計帳款調整"] = round(adj_agg.get(row["record_id"], 0.0), 2)
        passed = abs(rev_diff) < 0.01 and abs(net_diff) < 0.01
        f["彙總檢核"] = "PASS" if passed else "FAIL"
        f["檢核摘要"] = "營業額與入帳皆相符" if passed else f"營業額差 {rev_diff} ／入帳差 {net_diff}"
        updates.append((Jsonb(f), ledger, row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_income_summary SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
            updates,
        )


def _refresh_adjustment_rollups(cur, ledger, adj_rids=None):
    if adj_rids:
        cur.execute(
            """
            SELECT a.record_id, a.fields,
                   COALESCE(SUM(NULLIF(d.fields->>'金額', '')::numeric), 0) AS adj_sum
            FROM t_adjustment a
            LEFT JOIN t_adjustment_detail d
                   ON d.ledger_code = a.ledger_code AND d.adj_rid = a.record_id
            WHERE a.ledger_code = %s AND a.record_id = ANY(%s)
            GROUP BY a.record_id, a.fields
            """,
            (ledger, list(adj_rids)),
        )
    else:
        cur.execute(
            """
            SELECT a.record_id, a.fields,
                   COALESCE(SUM(NULLIF(d.fields->>'金額', '')::numeric), 0) AS adj_sum
            FROM t_adjustment a
            LEFT JOIN t_adjustment_detail d
                   ON d.ledger_code = a.ledger_code AND d.adj_rid = a.record_id
            WHERE a.ledger_code = %s
            GROUP BY a.record_id, a.fields
            """,
            (ledger,),
        )
    updates = []
    for row in cur.fetchall():
        f = dict(row["fields"])
        f["累計帳款調整"] = round(float(row["adj_sum"]), 2)
        updates.append((Jsonb(f), ledger, row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_adjustment SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
            updates,
        )


def _refresh_wallet_rollups(cur, ledger, report_rids=None):
    if report_rids:
        cur.execute(
            """
            SELECT r.record_id, r.fields,
                   COUNT(d.record_id) AS det_cnt,
                   COALESCE(SUM(NULLIF(d.fields->>'金額', '')::numeric), 0) AS det_sum
            FROM t_wallet_report r
            LEFT JOIN t_wallet_detail d
                   ON d.ledger_code = r.ledger_code AND d.report_rid = r.record_id
            WHERE r.ledger_code = %s AND r.record_id = ANY(%s)
            GROUP BY r.record_id, r.fields
            """,
            (ledger, list(report_rids)),
        )
    else:
        cur.execute(
            """
            SELECT r.record_id, r.fields,
                   COUNT(d.record_id) AS det_cnt,
                   COALESCE(SUM(NULLIF(d.fields->>'金額', '')::numeric), 0) AS det_sum
            FROM t_wallet_report r
            LEFT JOIN t_wallet_detail d
                   ON d.ledger_code = r.ledger_code AND d.report_rid = r.record_id
            WHERE r.ledger_code = %s
            GROUP BY r.record_id, r.fields
            """,
            (ledger,),
        )
    updates = []
    for row in cur.fetchall():
        f = dict(row["fields"])
        det_cnt = int(row["det_cnt"])
        det_sum = round(float(row["det_sum"]), 2)
        amt_diff = round(det_sum - (_num(f.get("進帳總計")) + _num(f.get("支出總計"))), 2)
        cnt_diff = det_cnt - int(_num(f.get("支出筆數")))
        passed = abs(amt_diff) < 0.01 and cnt_diff == 0
        f["明細筆數_計算"] = det_cnt
        f["明細金額_計算"] = det_sum
        f["合計差異"] = amt_diff
        f["筆數差異"] = cnt_diff
        f["彙總檢核"] = "PASS" if passed else "FAIL"
        f["檢核摘要"] = "金額與筆數皆相符" if passed else f"金額差 {amt_diff} ／筆數差 {cnt_diff}"
        updates.append((Jsonb(f), ledger, row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_wallet_report SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
            updates,
        )


def _enrich_before_write(cur, ledger, bname, records):
    """在寫入前套用單表公式與父表關聯欄位繼承。"""
    if bname == "03 銀行帳戶":
        for f in records:
            _compute_bank_local(f)
    elif bname == "10 對帳單彙總":
        for f in records:
            _compute_settlement_checks(f)
    elif bname == "11 對帳單明細":
        parent_rids = {rid for f in records for rid in _rids(f.get("對帳單彙總"))}
        if parent_rids:
            cur.execute(
                "SELECT record_id, fields FROM t_10_settlement WHERE ledger_code = %s AND record_id = ANY(%s)",
                (ledger, list(parent_rids)),
            )
            smap = {}
            for r in cur.fetchall():
                sf = r.get("fields") or {}
                smap[r["record_id"]] = _s(sf.get("結算年月KEY")) or _s(sf.get("對帳區間")) or _s(sf.get("開立日期"))
            for f in records:
                if not _extract_ym_keys(bname, f):
                    prids = _rids(f.get("對帳單彙總"))
                    if prids and prids[0] in smap and smap[prids[0]]:
                        ym_p = _norm_ym_str(smap[prids[0]])
                        if ym_p:
                            f["所屬結算年月KEY"] = ym_p
    elif bname == "12 稅單明細":
        tids, personal_rows = _fetch_company_tax_lookup(cur, ledger)
        for f in records:
            _unmask_personal_tax_id(f, personal_rows)
            _compute_tax_checks(f, tids)
    elif bname == "Summary":
        cur.execute("SELECT record_id, acct_type FROM t_05_shop WHERE ledger_code = %s", (ledger,))
        shop_type = {r["record_id"]: r["acct_type"] for r in cur.fetchall() if r["acct_type"]}
        for f in records:
            _compute_summary_local(f, shop_type)
    elif bname in ("Income", "Service Fee Details", "Adjustment"):
        parent_rids = {rid for f in records for rid in _rids(f.get("關聯：進帳報表"))}
        if parent_rids:
            cur.execute(
                "SELECT record_id, report_key, ym_key FROM t_income_summary WHERE ledger_code = %s AND record_id = ANY(%s)",
                (ledger, list(parent_rids)),
            )
            pmap = {r["record_id"]: (r["report_key"], r["ym_key"]) for r in cur.fetchall()}
            for f in records:
                prids = _rids(f.get("關聯：進帳報表"))
                if prids and prids[0] in pmap:
                    rk, yk = pmap[prids[0]]
                    if bname == "Income":
                        f["所屬報表識別號"] = rk
                    f["所屬結算年月KEY"] = yk
    elif bname == "Adjustment Detail":
        adj_rids = {rid for f in records for rid in _rids(f.get("關聯：Adjustment"))}
        if adj_rids:
            cur.execute(
                "SELECT record_id, ym_key FROM t_adjustment WHERE ledger_code = %s AND record_id = ANY(%s)",
                (ledger, list(adj_rids)),
            )
            amap = {r["record_id"]: r["ym_key"] for r in cur.fetchall()}
            for f in records:
                arids = _rids(f.get("關聯：Adjustment"))
                if arids and arids[0] in amap:
                    f["所屬結算年月KEY"] = amap[arids[0]]


def _after_write_hooks(cur, ledger, bname, records, created_rids=None):
    """寫入後觸發必要的關聯彙總與 lookup 同步。"""
    if bname == "01 公司":
        _refresh_tax_company_checks(cur, ledger)
        _refresh_shop_lookups(cur, ledger)
    elif bname in ("02 人", "03 銀行帳戶", "04 門號"):
        _refresh_shop_lookups(cur, ledger)
    elif bname == "05 賣場":
        _refresh_shop_lookups(cur, ledger, shop_rids=created_rids)
        cur.execute(
            """
            UPDATE t_income_summary s
            SET fields = jsonb_set(s.fields, '{帳號類型}', to_jsonb(sh.acct_type)),
                updated_at = now()
            FROM t_05_shop sh
            WHERE s.ledger_code = %s AND sh.ledger_code = %s
              AND s.shop_rid = sh.record_id
              AND sh.acct_type <> ''
              AND COALESCE(s.fields->>'帳號類型', '') <> sh.acct_type
            """,
            (ledger, ledger),
        )
    elif bname == "Summary":
        _refresh_summary_rollups(cur, ledger, summary_rids=created_rids)
    elif bname == "Income":
        parent_rids = {rid for f in records for rid in _rids(f.get("關聯：進帳報表"))}
        if parent_rids:
            _refresh_summary_rollups(cur, ledger, summary_rids=parent_rids)
    elif bname == "Adjustment Detail":
        adj_rids = {rid for f in records for rid in _rids(f.get("關聯：Adjustment"))}
        if adj_rids:
            _refresh_adjustment_rollups(cur, ledger, adj_rids=adj_rids)
            cur.execute(
                "SELECT DISTINCT report_rid FROM t_adjustment WHERE ledger_code = %s AND record_id = ANY(%s) AND report_rid <> ''",
                (ledger, list(adj_rids)),
            )
            srids = {r["report_rid"] for r in cur.fetchall()}
            if srids:
                _refresh_summary_rollups(cur, ledger, summary_rids=srids)
    elif bname == "Transaction Report":
        _refresh_wallet_rollups(cur, ledger, report_rids=created_rids)
    elif bname == "Transaction Detail":
        parent_rids = {rid for f in records for rid in _rids(f.get("關聯：Transaction Report"))}
        if parent_rids:
            _refresh_wallet_rollups(cur, ledger, report_rids=parent_rids)


# ==================== 公開 CRUD 與查詢 API ====================

def _unpack(row):
    out = dict(row["fields"])
    out["record_id"] = row["record_id"]
    return out


def table_list(ledger):
    pool = get_pool()
    out = []
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for bname, pgt in TABLE_SPECS:
                cur.execute(f"SELECT COUNT(*) AS n FROM {pgt} WHERE ledger_code = %s", (ledger,))
                cnt = int(cur.fetchone()["n"])
                out.append({"id": bname, "table_id": bname, "name": bname, "records_count": cnt})
    return out


_FIELDS_CATALOG = None


def _fields_catalog():
    global _FIELDS_CATALOG
    if _FIELDS_CATALOG is None:
        p = HERE / "table_fields.json"
        _FIELDS_CATALOG = json.loads(p.read_text(encoding="utf-8-sig")) if p.is_file() else {}
    return _FIELDS_CATALOG


def field_list(ledger, table):
    bname = biz_table(table)
    cat = _fields_catalog().get(bname)
    out = [dict(x) for x in cat] if cat else []
    seen = {x["name"] for x in out}
    for nm in WRITABLE_FIELDS.get(bname, []):
        if nm not in seen:
            out.append({"name": nm, "field_name": nm, "type": "text"})
            seen.add(nm)
    for nm in sorted(FORMULA_FIELDS.get(bname, ())):
        if nm not in seen:
            out.append({"name": nm, "field_name": nm, "type": "formula"})
            seen.add(nm)
    return out


_READONLY_FIELD_TYPES = {"formula", "lookup", "auto_number", "created_time", "modified_time"}


def assert_required_upload_fields(
    table: str,
    writable_cols: set[str] | list[str] | tuple[str, ...] | None = None,
    ledger: str = "",
) -> set[str]:
    """寫入前共用欄位守衛：確認 table_fields.json 完整且可寫欄位含該表全部查重鍵與父表關聯鍵。"""
    bname = biz_table(table)
    required = REQUIRED_UPLOAD_FIELDS.get(bname) or ()
    catalog = _fields_catalog()
    if not isinstance(catalog, dict) or not catalog.get(bname):
        raise ValueError(
            f"資料表「{bname}」缺少 table_fields.json 欄位定義，請檢查 table_fields.json 並重新啟動工作台，未寫入"
        )
    if writable_cols is None:
        cols = {
            f["name"]
            for f in field_list(ledger, bname)
            if str(f.get("type") or "").lower() not in _READONLY_FIELD_TYPES and f.get("type") != 20
        }
    else:
        cols = set(writable_cols)
    missing = [k for k in required if k not in cols]
    if missing:
        raise ValueError(
            f"資料表「{bname}」缺少必要查重或關聯欄位（{'、'.join(missing)}），"
            f"請檢查 table_fields.json 並重新啟動工作台，未寫入"
        )
    return cols


def assert_required_upload_tables(
    tables_to_cols: dict[str, set[str] | list[str] | tuple[str, ...] | None],
    ledger: str = "",
) -> dict[str, set[str]]:
    """一次檢核多張關聯表的必填查重與關聯欄位，任一缺失即於寫入前拋 ValueError 避免殘留孤兒列。"""
    checked: dict[str, set[str]] = {}
    for tbl, cols in (tables_to_cols or {}).items():
        checked[biz_table(tbl)] = assert_required_upload_fields(tbl, writable_cols=cols, ledger=ledger)
    return checked


def all_records(ledger, table):
    pgt = pg_table(table)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s ORDER BY seq ASC",
                (ledger,),
            )
            return [_unpack(r) for r in cur.fetchall()]


def get_record(ledger, table, record_id):
    if not record_id:
        return None
    pgt = pg_table(table)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = %s",
                (ledger, record_id),
            )
            row = cur.fetchone()
            return _unpack(row) if row else None


def record_list(ledger, table, limit=200, offset=0):
    pgt = pg_table(table)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s ORDER BY seq ASC LIMIT %s OFFSET %s",
                (ledger, limit + 1, offset),
            )
            rows = cur.fetchall()
            more = len(rows) > limit
            recs = [_unpack(r) for r in rows[:limit]]
            return recs, (None if more else True), more


def batch_create(ledger, table, records, preserve_ids=False, run_hooks=True, audit=True):
    """批次建立紀錄（單一 PostgreSQL 交易，要嘛全成功、要嘛全回滾）。"""
    if not records:
        return []
    bname = biz_table(table)
    pgt = pg_table(bname)
    pool = get_pool()
    prepared = []
    rids = []
    for raw in records:
        f = dict(raw)
        rid = f.pop("record_id", None) if preserve_ids else None
        if not rid:
            rid = _new_rid()
        _clean_field_values(f)
        rids.append(rid)
        prepared.append((rid, f))

    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            if run_hooks:
                # 先補齊父表關聯年月與欄位公式，再執行關帳月份鎖定檢查（避免子表漏驗關帳鎖）
                _enrich_before_write(cur, ledger, bname, [f for _, f in prepared])
                _assert_not_locked(cur, ledger, bname, [f for _, f in prepared])
            for rid, f in prepared:
                cur.execute(
                    f"""
                    INSERT INTO {pgt} (record_id, ledger_code, fields)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (record_id) DO UPDATE
                        SET fields = EXCLUDED.fields,
                            updated_at = now()
                        WHERE {pgt}.ledger_code = EXCLUDED.ledger_code
                    """,
                    (rid, ledger, Jsonb(f)),
                )
                if cur.rowcount != 1:
                    _assert_single_ledger_write(cur, ledger)
                    raise ValueError(f"寫入衝突：紀錄 {rid!r} 已屬於其他帳套，拒絕覆寫或轉移歸屬")
            if run_hooks:
                _after_write_hooks(cur, ledger, bname, [f for _, f in prepared], created_rids=rids)
            if audit and run_hooks:
                _record_audit_create(cur, ledger, bname, prepared)
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return rids


def batch_update(ledger, table, mapping, run_hooks=True, audit=True):
    """批次部分更新紀錄（合併原 fields，全同交易鎖定與驗證單帳套歸屬）。"""
    if not mapping:
        return
    bname = biz_table(table)
    pgt = pg_table(bname)
    pool = get_pool()
    rids = list(mapping.keys())
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s) FOR UPDATE",
                (ledger, rids),
            )
            existing = {r["record_id"]: dict(r["fields"]) for r in cur.fetchall()}
            if len(existing) < len(set(rids)):
                _assert_single_ledger_write(cur, ledger)
            before_snap = {rid: dict(f) for rid, f in existing.items()}
            merged = []
            for rid, patch in mapping.items():
                if rid not in existing:
                    continue
                f = dict(existing[rid])
                for k, v in patch.items():
                    if k == "_rid":
                        continue
                    if v is None:
                        f.pop(k, None)
                    else:
                        f[k] = v
                _clean_field_values(f)
                merged.append((rid, f))
            if not merged:
                return
            if run_hooks:
                _enrich_before_write(cur, ledger, bname, [f for _, f in merged])
                # 同時檢查修改前與修改後的月份是否已關帳鎖定
                check_rows = [before_snap[rid] for rid, _ in merged] + [f for _, f in merged]
                _assert_not_locked(cur, ledger, bname, check_rows)
            for rid, f in merged:
                cur.execute(
                    f"UPDATE {pgt} SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
                    (Jsonb(f), ledger, rid),
                )
                if cur.rowcount != 1:
                    _assert_single_ledger_write(cur, ledger)
                    raise LookupError(f"找不到目標帳套 {ledger!r} 之紀錄 {rid!r}，更新已中止")
            if run_hooks:
                _after_write_hooks(cur, ledger, bname, [f for _, f in merged], created_rids=[rid for rid, _ in merged])
            if audit and run_hooks:
                _record_audit_update(cur, ledger, bname, before_snap, merged)
            _assert_single_ledger_write(cur, ledger)
        conn.commit()


def batch_delete(ledger, table, record_ids, audit=True):
    if not record_ids:
        return 0
    bname = biz_table(table)
    pgt = pg_table(bname)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s) FOR UPDATE",
                (ledger, list(record_ids)),
            )
            old_pairs = [(r["record_id"], dict(r["fields"])) for r in cur.fetchall()]
            if len(old_pairs) < len(set(record_ids)):
                _assert_single_ledger_write(cur, ledger)
            old_rows = [f for _, f in old_pairs]
            if old_rows:
                _assert_not_locked(cur, ledger, bname, old_rows)
            cur.execute(
                f"DELETE FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s)",
                (ledger, list(record_ids)),
            )
            deleted = cur.rowcount
            if deleted != len(old_pairs):
                _assert_single_ledger_write(cur, ledger)
                raise LookupError(f"刪除筆數不一致（預期 {len(old_pairs)}、實際 {deleted}），交易已回滾")
            if deleted:
                _after_write_hooks(cur, ledger, bname, old_rows, created_rids=None)
                if audit:
                    _record_audit_delete(cur, ledger, bname, old_pairs)
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return deleted


def recompute_all_formulas(ledger):
    """遷移完成後一次性重算全帳套所有公式與關聯檢核。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            _refresh_shop_lookups(cur, ledger)
            # 補齊 Service Fee Details 缺漏或空字典格式的「關聯：進帳報表」
            cur.execute(
                """
                UPDATE t_service_fee f
                SET fields = jsonb_set(f.fields, '{關聯：進帳報表}', to_jsonb(ARRAY[s.record_id])),
                    updated_at = now()
                FROM t_income_summary s
                WHERE f.ledger_code = %s AND s.ledger_code = %s
                  AND (f.report_rid = '' OR f.report_rid LIKE '{%%')
                  AND s.acct = COALESCE(f.fields->>'賣家帳號', '')
                  AND LEFT(REPLACE(COALESCE(s.fields->>'期間起', ''), '-', '/'), 10)
                    = LEFT(REPLACE(COALESCE(f.fields->>'期間起', ''), '-', '/'), 10)
                """,
                (ledger, ledger),
            )
            # 補齊子表的所屬報表識別號 / 所屬結算年月KEY
            cur.execute(
                """
                UPDATE t_income i
                SET fields = i.fields
                    || jsonb_build_object('所屬報表識別號', s.report_key, '所屬結算年月KEY', s.ym_key),
                    updated_at = now()
                FROM t_income_summary s
                WHERE i.ledger_code = %s AND s.ledger_code = %s AND i.report_rid = s.record_id
                """,
                (ledger, ledger),
            )
            cur.execute(
                """
                UPDATE t_service_fee f
                SET fields = f.fields || jsonb_build_object('所屬結算年月KEY', s.ym_key),
                    updated_at = now()
                FROM t_income_summary s
                WHERE f.ledger_code = %s AND s.ledger_code = %s AND f.report_rid = s.record_id
                """,
                (ledger, ledger),
            )
            cur.execute(
                """
                UPDATE t_adjustment a
                SET fields = a.fields || jsonb_build_object('所屬結算年月KEY', s.ym_key),
                    updated_at = now()
                FROM t_income_summary s
                WHERE a.ledger_code = %s AND s.ledger_code = %s AND a.report_rid = s.record_id
                """,
                (ledger, ledger),
            )
            cur.execute(
                """
                UPDATE t_adjustment_detail d
                SET fields = d.fields || jsonb_build_object('所屬結算年月KEY', a.ym_key),
                    updated_at = now()
                FROM t_adjustment a
                WHERE d.ledger_code = %s AND a.ledger_code = %s AND d.adj_rid = a.record_id
                """,
                (ledger, ledger),
            )
            # 重算對帳單檢核
            cur.execute("SELECT record_id, fields FROM t_10_settlement WHERE ledger_code = %s", (ledger,))
            stl_ups = []
            for r in cur.fetchall():
                f = dict(r["fields"])
                _compute_settlement_checks(f)
                stl_ups.append((Jsonb(f), ledger, r["record_id"]))
            if stl_ups:
                cur.executemany(
                    "UPDATE t_10_settlement SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
                    stl_ups,
                )
            _refresh_tax_company_checks(cur, ledger)
            _refresh_adjustment_rollups(cur, ledger)
            _refresh_summary_rollups(cur, ledger)
            _refresh_wallet_rollups(cur, ledger)
            _assert_single_ledger_write(cur, ledger)
        conn.commit()


# ==================== 高效原生 SQL 專用查詢（百萬筆級） ====================

def list_by_parent(ledger, table, parent_rid):
    """依關聯父表 ID 走索引查詢子表（不掃全表）。"""
    bname = biz_table(table)
    pgt = pg_table(bname)
    col = "adj_rid" if bname == "Adjustment Detail" else "report_rid"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND {col} = %s ORDER BY seq ASC",
                (ledger, parent_rid),
            )
            return [_unpack(r) for r in cur.fetchall()]


def wallet_checks(ledger):
    """依錢包報表識別號（report_key）彙總 Transaction Detail 的金額與筆數。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT r.report_key AS rkey,
                       COALESCE(SUM(NULLIF(d.fields->>'金額', '')::numeric), 0) AS amt,
                       COUNT(*) AS n
                FROM t_wallet_detail d
                JOIN t_wallet_report r
                  ON r.ledger_code = d.ledger_code AND r.record_id = d.report_rid
                WHERE d.ledger_code = %s AND r.report_key <> ''
                GROUP BY r.report_key
                """,
                (ledger,),
            )
            return {r["rkey"]: {"amt": float(r["amt"]), "n": float(r["n"])} for r in cur.fetchall()}


def income_checks(ledger):
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT report_key,
                       COALESCE(SUM(NULLIF(fields->>'錢包入帳金額', '')::numeric), 0) AS net,
                       COALESCE(SUM(NULLIF(fields->>'其他服務費', '')::numeric), 0) AS fee,
                       COUNT(*) AS n
                FROM t_income
                WHERE ledger_code = %s AND report_key <> ''
                GROUP BY report_key
                """,
                (ledger,),
            )
            return {
                r["report_key"]: {"net": float(r["net"]), "fee": float(r["fee"]), "n": float(r["n"])}
                for r in cur.fetchall()
            }


def fee_checks(ledger):
    """依進帳報表識別號（report_key）彙總 Service Fee Details 的費用合計與筆數。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.report_key AS rkey,
                       COALESCE(SUM(NULLIF(f.fields->>'費用合計', '')::numeric), 0) AS fee_sum,
                       COUNT(*) AS n
                FROM t_service_fee f
                JOIN t_income_summary s
                  ON s.ledger_code = f.ledger_code AND s.record_id = f.report_rid
                WHERE f.ledger_code = %s AND s.report_key <> ''
                GROUP BY s.report_key
                """,
                (ledger,),
            )
            return {r["rkey"]: {"fee_sum": float(r["fee_sum"]), "n": float(r["n"])} for r in cur.fetchall()}


def adj_checks(ledger):
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT acct, ym_key,
                       COALESCE(SUM(NULLIF(fields->>'金額', '')::numeric), 0) AS adj_sum
                FROM t_adjustment_detail
                WHERE ledger_code = %s AND acct <> '' AND ym_key <> ''
                GROUP BY acct, ym_key
                """,
                (ledger,),
            )
            return {(r["acct"], r["ym_key"]): float(r["adj_sum"]) for r in cur.fetchall()}


def settlement_detail_counts(ledger):
    """依所屬對帳單彙總 record_id 彙總 11 對帳單明細筆數。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT parent_rid, COUNT(*) AS n
                FROM t_11_settlement_detail
                WHERE ledger_code = %s AND parent_rid <> ''
                GROUP BY parent_rid
                """,
                (ledger,),
            )
            return {r["parent_rid"]: int(r["n"]) for r in cur.fetchall()}


def settlement_stats(ledger):
    """原生 SQL 彙總 10 對帳單彙總與 11 對帳單明細全表統計。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS total_count,
                       COUNT(*) FILTER (WHERE check_result = '已歸檔') AS ok_count,
                       COALESCE(SUM(NULLIF(fields->>'應開立發票金額', '')::numeric), 0) AS sum_inv,
                       COALESCE(SUM(NULLIF(fields->>'合計總金額', '')::numeric), 0) AS sum_tot,
                       COALESCE(SUM(NULLIF(fields->>'發票筆數', '')::numeric), 0) AS sum_cnt
                FROM t_10_settlement
                WHERE ledger_code = %s
                """,
                (ledger,),
            )
            s = cur.fetchone()
            cur.execute(
                "SELECT COUNT(*) AS n FROM t_11_settlement_detail WHERE ledger_code = %s",
                (ledger,),
            )
            det_total = int(cur.fetchone()["n"])
            return {
                "total_count": int(s["total_count"]),
                "ok_count": int(s["ok_count"]),
                "pending_count": int(s["total_count"]) - int(s["ok_count"]),
                "sum_inv": float(s["sum_inv"]),
                "sum_tot": float(s["sum_tot"]),
                "sum_cnt": float(s["sum_cnt"]),
                "detail_total": det_total,
            }


def tax_page(ledger, limit=200, offset=0, q="", stat="", ym="", tax_id=""):
    conds = ["ledger_code = %s"]
    params = [ledger]
    if stat:
        conds.append("check_result = %s")
        params.append(stat)
    if ym:
        if len(ym) == 4 and ym.isdigit():
            conds.append("import_ym LIKE %s")
            params.append(ym + "%")
        else:
            conds.append("import_ym = %s")
            params.append(ym)
    if tax_id:
        conds.append("tax_id = %s")
        params.append(tax_id)
    if q:
        like = f"%{q}%"
        conds.append("(tax_no ILIKE %s OR tax_id ILIKE %s OR taxpayer ILIKE %s)")
        params.extend([like, like, like])
    where = " AND ".join(conds)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS n,
                       COUNT(*) FILTER (WHERE check_result = '已歸檔') AS ok_all
                FROM t_12_tax WHERE ledger_code = %s
                """,
                (ledger,),
            )
            tot_row = cur.fetchone()
            total_all = int(tot_row["n"])
            ok_all = int(tot_row["ok_all"])
            cur.execute(
                f"""
                SELECT COUNT(*) AS cnt,
                       COUNT(*) FILTER (WHERE check_result = '已歸檔') AS ok_cnt,
                       COALESCE(SUM(NULLIF(fields->>'稅費合計', '')::numeric), 0) AS sum_total,
                       COALESCE(SUM(NULLIF(fields->>'營業稅', '')::numeric), 0) AS sum_vat,
                       COALESCE(SUM(NULLIF(fields->>'營業稅稅基', '')::numeric), 0) AS sum_base
                FROM t_12_tax
                WHERE {where}
                """,
                params,
            )
            agg = cur.fetchone()
            cur.execute(
                """
                SELECT DISTINCT import_ym
                FROM t_12_tax
                WHERE ledger_code = %s AND import_ym <> ''
                ORDER BY import_ym DESC
                """,
                (ledger,),
            )
            all_yms = [r["import_ym"] for r in cur.fetchall()]
            cur.execute(
                """
                SELECT tax_id, MAX(taxpayer) AS name, COUNT(*) AS cnt
                FROM t_12_tax
                WHERE ledger_code = %s AND tax_id <> ''
                GROUP BY tax_id
                ORDER BY cnt DESC, tax_id ASC
                """,
                (ledger,),
            )
            all_tax_ids = [
                {"tax_id": r["tax_id"], "name": r["name"] or "", "cnt": int(r["cnt"])}
                for r in cur.fetchall()
            ]
            summary = {
                "total_all": total_all,
                "ok_all": ok_all,
                "count": int(agg["cnt"]),
                "ok_count": int(agg["ok_cnt"]),
                "sum_total": float(agg["sum_total"]),
                "sum_vat": float(agg["sum_vat"]),
                "sum_base": float(agg["sum_base"]),
                "filtered": bool(q or stat or ym or tax_id),
                "all_yms": all_yms,
                "all_tax_ids": all_tax_ids,
            }
            cur.execute(
                f"SELECT record_id, fields FROM t_12_tax WHERE {where} ORDER BY seq DESC LIMIT %s OFFSET %s",
                (*params, limit + 1, offset),
            )
            rows = cur.fetchall()
            more = len(rows) > limit
            return [_unpack(r) for r in rows[:limit]], more, summary


def tax_count(ledger):
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM t_12_tax WHERE ledger_code = %s", (ledger,))
            return int(cur.fetchone()["n"])


def tax_stat(ledger):
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT tax_id AS tid,
                       taxpayer AS nm,
                       import_ym AS ym,
                       COALESCE(SUM(NULLIF(fields->>'稅費合計', '')::numeric), 0) AS total,
                       COALESCE(SUM(NULLIF(fields->>'營業稅稅基', '')::numeric), 0) AS base,
                       COALESCE(SUM(NULLIF(fields->>'營業稅', '')::numeric), 0) AS vat,
                       COUNT(*) AS cnt
                FROM t_12_tax
                WHERE ledger_code = %s
                GROUP BY tax_id, taxpayer, import_ym
                ORDER BY import_ym DESC, tax_id ASC
                """,
                (ledger,),
            )
            rows = [
                {
                    "tid": r["tid"] or "",
                    "nm": r["nm"] or "",
                    "ym": r["ym"] or "",
                    "total": float(r["total"]),
                    "base": float(r["base"]),
                    "vat": float(r["vat"]),
                    "cnt": int(r["cnt"]),
                }
                for r in cur.fetchall()
            ]
            total = tax_count(ledger)
            return rows, total


def tax_query(ledger, tax_id=""):
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            if tax_id:
                cur.execute(
                    "SELECT record_id, fields FROM t_12_tax WHERE ledger_code = %s AND tax_id = %s ORDER BY seq DESC",
                    (ledger, tax_id),
                )
            else:
                cur.execute(
                    "SELECT record_id, fields FROM t_12_tax WHERE ledger_code = %s ORDER BY seq DESC",
                    (ledger,),
                )
            return [_unpack(r) for r in cur.fetchall()]


# ==================== 本地附件儲存與查詢 ====================

_DOC_TYPE_FOLDER = {
    "12 稅單明細": "海關稅單",
    "Summary": "進帳報表",
    "Transaction Report": "錢包報表",
    "10 對帳單彙總": "對帳單",
}


def _safe_path_seg(s, fallback="未分類", max_len=80):
    """清理資料夾／檔名片段，移除 Windows 與 Linux 禁用字元與結尾句點。"""
    t = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(s or "").strip())
    t = re.sub(r"\s+", " ", t).strip(" .")
    if not t:
        return fallback
    return t[:max_len].strip(" .") or fallback


def _resolve_attachment_rel_path(cur, ledger, bname, record_id, filename, exclude_token=""):
    """計算易讀歸檔路徑：attachments/{年}/{年-月}/{公司名稱_統編}/{文件類型}/{原檔名}。"""
    pgt = pg_table(bname)
    cur.execute(
        f"SELECT fields FROM {pgt} WHERE ledger_code = %s AND record_id = %s",
        (ledger, record_id),
    )
    row = cur.fetchone()
    f = (row.get("fields") or {}) if row else {}

    # 1. 年與月資料夾
    ym = _extract_ym_key(bname, f)
    if len(ym) == 6:
        year_seg = ym[:4]
        ym_seg = f"{ym[:4]}-{ym[4:]}"
    else:
        y_fb = str(ledger)[:4] if re.fullmatch(r"20\d{2}", str(ledger)[:4]) else "未分類年份"
        year_seg = y_fb
        ym_seg = "未分類月份"

    # 2. 文件類型資料夾
    doc_seg = _DOC_TYPE_FOLDER.get(bname, _safe_path_seg(bname, "其他檔案"))

    # 3. 公司主體資料夾（四類報表共同主鍵：01 公司）
    comp_name, comp_tid = "", ""
    if bname == "12 稅單明細":
        tid = _s(f.get("統一編號")).strip()
        if tid:
            cur.execute(
                "SELECT name, tax_id FROM t_01_company WHERE ledger_code = %s AND tax_id = %s LIMIT 1",
                (ledger, tid),
            )
            cr = cur.fetchone()
            if cr:
                comp_name, comp_tid = _s(cr.get("name")), _s(cr.get("tax_id"))
        if not comp_name:
            comp_seg = "_未建檔自然人"
        else:
            comp_seg = _safe_path_seg(f"{comp_name}_{comp_tid}" if comp_tid else comp_name)
    else:
        acct = (_s(f.get("賣場帳號")) or _s(f.get("賣家帳號")) or _s(f.get("蝦皮帳號"))).strip()
        shop_rids = _rids(f.get("關聯：賣場"))
        shop_f = None
        if shop_rids:
            cur.execute(
                "SELECT fields FROM t_05_shop WHERE ledger_code = %s AND record_id = %s LIMIT 1",
                (ledger, shop_rids[0]),
            )
            sr = cur.fetchone()
            if sr:
                shop_f = sr.get("fields") or {}
        if not shop_f and acct:
            cur.execute(
                "SELECT fields FROM t_05_shop WHERE ledger_code = %s AND acct = %s LIMIT 1",
                (ledger, acct),
            )
            sr = cur.fetchone()
            if sr:
                shop_f = sr.get("fields") or {}
        if shop_f:
            crids = _rids(shop_f.get("關聯：公司"))
            if crids:
                cur.execute(
                    "SELECT name, tax_id FROM t_01_company WHERE ledger_code = %s AND record_id = %s LIMIT 1",
                    (ledger, crids[0]),
                )
                cr = cur.fetchone()
                if cr:
                    comp_name, comp_tid = _s(cr.get("name")), _s(cr.get("tax_id"))
            if not comp_name:
                stid = _s(shop_f.get("公司統一編號")).strip()
                if stid:
                    cur.execute(
                        "SELECT name, tax_id FROM t_01_company WHERE ledger_code = %s AND tax_id = %s LIMIT 1",
                        (ledger, stid),
                    )
                    cr = cur.fetchone()
                    if cr:
                        comp_name, comp_tid = _s(cr.get("name")), _s(cr.get("tax_id"))
        if comp_name:
            comp_seg = _safe_path_seg(f"{comp_name}_{comp_tid}" if comp_tid else comp_name)
        elif acct:
            comp_seg = _safe_path_seg(f"_未綁定公司_{acct}")
        else:
            comp_seg = "_未分類公司"

    # 4. 目標檔名（保留原檔名；錢包報表加上批次與起迄日避免同月三批同名覆蓋）
    orig_p = Path(filename or "file")
    safe_ext = "".join(ch for ch in orig_p.suffix.lower() if ch.isalnum() or ch == ".")[:10]
    orig_stem = _safe_path_seg(orig_p.stem, "file", max_len=90)

    if bname == "Transaction Report":
        acct = (_s(f.get("賣家帳號")) or _s(f.get("賣場帳號")) or orig_stem).strip()
        batch = _s(f.get("批次")).strip()
        s_md = re.sub(r"[^0-9]", "", _s(f.get("開始日期"))[:10])[4:8]
        e_md = re.sub(r"[^0-9]", "", _s(f.get("結束日期"))[:10])[4:8]
        parts = [_safe_path_seg(acct, orig_stem, 40)]
        if batch:
            parts.append(_safe_path_seg(batch, "", 16))
        if s_md and e_md:
            parts.append(f"{s_md}-{e_md}")
        base_stem = "_".join(p for p in parts if p)
    elif bname == "12 稅單明細" and comp_seg == "_未建檔自然人":
        tp = _safe_path_seg(_s(f.get("納稅義務人")), "", 20)
        base_stem = f"{tp}_{orig_stem}" if tp and tp not in orig_stem else orig_stem
    else:
        base_stem = orig_stem

    rel_dir = Path("attachments") / year_seg / ym_seg / comp_seg / doc_seg

    # 5. 防同名覆蓋：附帶唯一短 token 後綴，搭配排他建檔與 storage_path 唯一索引，徹底杜絕併發覆寫
    tok_tag = re.sub(r"[^A-Za-z0-9]", "", str(exclude_token or ""))[-8:]
    if tok_tag:
        cand_name = f"{base_stem}__{tok_tag}{safe_ext}"
    else:
        cand_name = f"{base_stem}{safe_ext}"
    rel_path = (rel_dir / cand_name).as_posix()
    idx = 2
    while True:
        cur.execute(
            "SELECT token FROM attachments WHERE storage_path = %s AND token <> %s LIMIT 1",
            (rel_path, exclude_token or ""),
        )
        occupied_db = cur.fetchone() is not None
        occupied_fs = (storage_root() / rel_path).exists()
        if not occupied_db and not occupied_fs:
            break
        suffix = f"__{tok_tag}_{idx}" if tok_tag else f"_{idx}"
        cand_name = f"{base_stem}{suffix}{safe_ext}"
        rel_path = (rel_dir / cand_name).as_posix()
        idx += 1

    return rel_path


def _write_attachment_exclusive(cur, ledger, bname, record_id, disp, token, data):
    """以 O_CREAT | O_EXCL 排他方式建立本次交易專屬實體原件，確保同名不同路徑絕不互相覆寫。"""
    base_rel = _resolve_attachment_rel_path(cur, ledger, bname, record_id, disp, exclude_token=token)
    root = storage_root()
    p_obj = Path(base_rel)
    stem, ext = p_obj.stem, p_obj.suffix
    parent = p_obj.parent

    for attempt in range(25):
        rel_path = base_rel if attempt == 0 else (parent / f"{stem}_{attempt}_{secrets.token_hex(2)}{ext}").as_posix()
        abs_path = root / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(abs_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        try:
            with os.fdopen(fd, "wb") as fp:
                fp.write(data)
        except Exception:
            try:
                abs_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return rel_path, abs_path
    raise RuntimeError("建立唯一附件原件檔名重試次數超限")


def _verify_attachment_committed_in_db(ledger, token, abs_path, expected_sha):
    """提交結果不明時另取新連線核對 attachments 列與實體檔 SHA-256。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT storage_path, sha256 FROM attachments WHERE ledger_code = %s AND token = %s LIMIT 1",
                (ledger, token),
            )
            row = cur.fetchone()
    if not row:
        return False
    p = Path(abs_path) if abs_path else (storage_root() / row["storage_path"])
    if not p.is_file():
        return False
    actual_sha = hashlib.sha256(p.read_bytes()).hexdigest()
    return actual_sha == (row.get("sha256") or expected_sha)


def verify_record_attachment_readable(ledger, table, record_id, field_name, cur=None):
    """驗證指定紀錄的附件在 DB 與本機磁碟皆完整可讀且 SHA-256 吻合（缺失時回傳 False 供補件）。"""
    bname = biz_table(table)
    pgt = pg_table(bname)

    def _check(c):
        c.execute(
            f"SELECT fields FROM {pgt} WHERE ledger_code = %s AND record_id = %s LIMIT 1",
            (ledger, record_id),
        )
        r = c.fetchone()
        if not r:
            return False
        att_val = (r.get("fields") or {}).get(field_name)
        if not isinstance(att_val, list) or not att_val:
            return False
        tok = (att_val[0] or {}).get("file_token") or (att_val[0] or {}).get("token") or ""
        if not tok:
            return False
        c.execute(
            "SELECT storage_path, sha256, size_bytes FROM attachments WHERE ledger_code = %s AND token = %s LIMIT 1",
            (ledger, tok),
        )
        ar = c.fetchone()
        if not ar or not ar.get("storage_path"):
            return False
        p = storage_root() / ar["storage_path"]
        if not p.is_file():
            return False
        try:
            raw = p.read_bytes()
        except OSError:
            return False
        if ar.get("sha256") and hashlib.sha256(raw).hexdigest() != ar["sha256"]:
            return False
        return len(raw) > 0

    if cur is not None:
        return _check(cur)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as c:
            return _check(c)


def save_attachment(ledger, table, record_id, field_name, src_path, filename=None):
    """將 PDF／Excel 原件排他存入易讀歸檔目錄並綁定至指定紀錄（提交異常時先核對絕不誤刪已提交原件）。"""
    bname = biz_table(table)
    pgt = pg_table(bname)
    src = Path(src_path)
    if not src.is_file():
        return False, f"找不到檔案：{src_path}"
    data = src.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    disp = filename or src.name
    token = "att_" + secrets.token_hex(12)

    att_entry = [{"name": disp, "file_token": token, "size": len(data)}]
    pool = get_pool()
    abs_path = None
    commit_started = False
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    f"SELECT fields FROM {pgt} WHERE ledger_code = %s AND record_id = %s LIMIT 1",
                    (ledger, record_id),
                )
                _att_row = cur.fetchone()
                if _att_row:
                    _assert_not_locked(cur, ledger, bname, [_att_row.get("fields") or {}])
                rel_path, abs_path = _write_attachment_exclusive(cur, ledger, bname, record_id, disp, token, data)
                cur.execute(
                    """
                    INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (token, ledger, bname, record_id, field_name, disp, sha, len(data), rel_path),
                )
                cur.execute(
                    f"UPDATE {pgt} SET fields = fields || %s::jsonb, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
                    (json.dumps({field_name: att_entry}, ensure_ascii=False), ledger, record_id),
                )
                if cur.rowcount != 1:
                    _assert_single_ledger_write(cur, ledger)
                    raise LookupError(f"找不到目標帳套 {ledger!r} 之紀錄 {record_id!r}，附件未寫入")
                _assert_single_ledger_write(cur, ledger)
            commit_started = True
            conn.commit()
    except Exception:
        if abs_path is not None:
            if not commit_started:
                try:
                    abs_path.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                try:
                    if _verify_attachment_committed_in_db(ledger, token, abs_path, sha):
                        return True, token
                    abs_path.unlink(missing_ok=True)
                except Exception:
                    # 無法確認是否已提交，保留原件絕不誤刪
                    pass
        raise
    return True, token


def get_attachment_path(token, ledger=None):
    """依 token 取得本機附件路徑（強制即時單帳套檢核並限定 ledger_code，絕不跨帳套取檔）。"""
    resolved = resolve_single_ledger()
    if not token:
        return None
    if ledger is not None:
        req = str(ledger).strip()
        if req and req != resolved:
            return None
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT storage_path, filename FROM attachments WHERE ledger_code = %s AND token = %s",
                (resolved, token),
            )
            row = cur.fetchone()
    if not row:
        return None
    p = storage_root() / row["storage_path"]
    return str(p) if p.is_file() else None


def get_attachment_paths_batch(tokens, ledger):
    """以單次 SQL 批次查詢指定已驗證單帳套之本機附件路徑（僅回傳實際存在於磁碟的檔案）。

    報表清單組裝前由入口先執行一次即時 resolve_single_ledger()，再呼叫本函式批次對應，
    避免迴圈內對每筆附件重掃 28 張表造成 N+1 效能退化。
    """
    led = str(ledger or "").strip()
    if not led:
        raise ValueError("缺少已驗證的單帳套識別碼 ledger")
    uniq_tokens = list(dict.fromkeys(str(t).strip() for t in (tokens or []) if str(t or "").strip()))
    if not uniq_tokens:
        return {}
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT token, storage_path, filename
                FROM attachments
                WHERE ledger_code = %s AND token = ANY(%s)
                """,
                (led, uniq_tokens),
            )
            rows = cur.fetchall()
    root = storage_root()
    out = {}
    for row in rows:
        tok = row.get("token") or ""
        sp = row.get("storage_path") or ""
        if not (tok and sp):
            continue
        p = root / sp
        if p.is_file():
            out[tok] = str(p)
    return out


# ==================== 單帳套唯一資料來源解析與舊多庫防誤讀寫 ====================

DEFAULT_SINGLE_LEDGER_CODE = "main"
_SINGLE_LEDGER_LOCK = threading.Lock()
_SINGLE_LEDGER_CODE = None
_MULTI_LEDGER_CONFLICT_HOOKS = []

# 所有含 ledger_code 欄位之資料表（用於啟動與動態掃描，確保舊多庫絕不被靜默誤讀寫）
_LEDGER_DATA_TABLES = tuple(
    [pgt for _, pgt in TABLE_SPECS]
    + [
        "attachments",
        "closed_months",
        "audit_logs",
        "t_operator_rate_spread",
        "t_expense_subitem",
        "t_upload_batch",
        "t_upload_batch_item",
        "t_upload_commit_watch",
        "t_notify_config",
        "t_notify_log",
        "t_cf_project",
        "t_cf_subject",
        "t_cf_entry",
        "t_cf_option",
        "t_single_ledger_guard",
    ]
)


def register_multi_ledger_conflict_hook(fn):
    """註冊偵測到多帳套衝突時的清除回呼（如清除記憶體報表快取）。"""
    if callable(fn) and fn not in _MULTI_LEDGER_CONFLICT_HOOKS:
        _MULTI_LEDGER_CONFLICT_HOOKS.append(fn)


def _notify_multi_ledger_conflict():
    """偵測到多帳套衝突時立即清除任何殘留解析值與報表快取，防止後續回傳舊快取。"""
    global _SINGLE_LEDGER_CODE
    with _SINGLE_LEDGER_LOCK:
        _SINGLE_LEDGER_CODE = None
    for fn in list(_MULTI_LEDGER_CONFLICT_HOOKS):
        try:
            fn()
        except Exception:
            pass


def reset_single_ledger_cache():
    """清除記憶體中已解析的單帳套識別快取（供測試或重置環境使用）。"""
    global _SINGLE_LEDGER_CODE
    with _SINGLE_LEDGER_LOCK:
        _SINGLE_LEDGER_CODE = None


def _scan_distinct_ledgers(cur):
    """掃描 ledgers 與所有業務／系統資料表中的非空帳套識別碼。"""
    codes_by_table = {}
    cur.execute("SELECT DISTINCT BTRIM(COALESCE(code, '')) AS c FROM ledgers WHERE BTRIM(COALESCE(code, '')) <> ''")
    l_codes = {r["c"] for r in cur.fetchall() if r.get("c")}
    if l_codes:
        codes_by_table["ledgers"] = l_codes
    for pgt in _LEDGER_DATA_TABLES:
        if pgt == _SINGLE_LEDGER_GUARD_TABLE:
            continue
        cur.execute(
            f"SELECT DISTINCT BTRIM(COALESCE(ledger_code, '')) AS c FROM {pgt} "
            f"WHERE BTRIM(COALESCE(ledger_code, '')) <> ''"
        )
        t_codes = {r["c"] for r in cur.fetchall() if r.get("c")}
        if t_codes:
            codes_by_table[pgt] = t_codes
    all_codes = {c for vals in codes_by_table.values() for c in vals}
    return all_codes, codes_by_table


def _supports_fast_ledger_probe(cur):
    return isinstance(cur, psycopg.Cursor) or bool(getattr(cur, "_supports_fast_ledger_check", False))


def _lock_pairs(ledger, lock_keys):
    return sorted({
        (str(ledger), str(kind), str(key))
        for kind, key in (lock_keys or ())
        if kind and key
    })


def acquire_business_locks(cur, ledger, lock_keys):
    """依 (ledger, kind, key) 排序取得 PostgreSQL 交易級諮詢鎖（單句多列、固定順序防死鎖）。"""
    pairs = _lock_pairs(ledger, lock_keys)
    if not pairs:
        return
    ns = [f"biz:{led}:{kind}" for led, kind, _key in pairs]
    ks = [key for _led, _kind, key in pairs]
    cur.execute(
        """
        SELECT pg_advisory_xact_lock(hashtext(n), hashtext(k))
        FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS t(n, k, ord)
        ORDER BY ord
        """,
        (ns, ks),
    )


def acquire_business_locks_session(cur, ledger, lock_keys):
    """以會話級諮詢鎖跨多個交易持有同一業務鍵鎖（供舊入口在既有流程外層共用同一把鎖）。"""
    pairs = _lock_pairs(ledger, lock_keys)
    if not pairs:
        return []
    ns = [f"biz:{led}:{kind}" for led, kind, _key in pairs]
    ks = [key for _led, _kind, key in pairs]
    cur.execute(
        """
        SELECT pg_advisory_lock(hashtext(n), hashtext(k))
        FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS t(n, k, ord)
        ORDER BY ord
        """,
        (ns, ks),
    )
    return list(zip(ns, ks))


def release_business_locks_session(cur, held):
    if not held:
        return
    ns = [x[0] for x in held]
    ks = [x[1] for x in held]
    cur.execute(
        """
        SELECT pg_advisory_unlock(hashtext(n), hashtext(k))
        FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS t(n, k, ord)
        ORDER BY ord DESC
        """,
        (ns, ks),
    )


@contextmanager
def business_locks(ledger, lock_keys):
    """舊入口用：在同一連線以會話級鎖持有與批次交易鎖相同的業務鍵（跨多個 batch_create 交易）。"""
    pairs = _lock_pairs(ledger, lock_keys)
    if not pairs:
        yield
        return
    pool = get_pool()
    with pool.connection() as conn:
        held = []
        try:
            with conn.cursor() as cur:
                held = acquire_business_locks_session(cur, ledger, lock_keys)
            conn.commit()
            yield
        finally:
            try:
                with conn.cursor() as cur:
                    release_business_locks_session(cur, held)
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass

def _read_single_ledger_guard(cur):
    """讀取單帳套守衛列（O(1) 主鍵點查）；非真實 PG 游標或舊結構時回傳 None 走相容掃描。"""
    if not _supports_fast_ledger_probe(cur):
        return None
    cur.execute("SELECT ledger_code FROM t_single_ledger_guard WHERE id = 1")
    r = cur.fetchone()
    if not r:
        return None
    return str(r.get("ledger_code") or "").strip()


def _seed_single_ledger_guard(cur, code):
    cur.execute(
        """
        INSERT INTO t_single_ledger_guard (id, ledger_code)
        VALUES (1, %s)
        ON CONFLICT (id) DO UPDATE
            SET ledger_code = EXCLUDED.ledger_code, updated_at = now()
        WHERE t_single_ledger_guard.ledger_code IS DISTINCT FROM EXCLUDED.ledger_code
        """,
        (code,),
    )


def _assert_single_ledger_write(cur, ledger):
    """在寫入交易內強制驗證單帳套完整性，阻擋多帳套衝突或寫入第二個不同的 ledger_code。

    真實 PostgreSQL：先查 O(1) 單列守衛（啟動／遷移時已全庫核對），並由資料庫觸發器逐列攔截任何第二帳套；
    非真實游標（記憶體測試模擬器）或守衛尚未建立時：沿用全表 DISTINCT 相容掃描。
    """
    target = str(ledger or "").strip()
    if not target:
        raise ValueError("寫入時缺少有效的單一帳套識別碼")

    guard_code = _read_single_ledger_guard(cur)
    if guard_code is not None:
        if guard_code and target != guard_code:
            raise ValueError(
                f"單帳套模式禁止寫入第二個不同的帳套代碼：{target!r}（目前唯一帳套為 {guard_code!r}）"
            )
        if guard_code:
            return target

    all_codes, codes_by_table = _scan_distinct_ledgers(cur)
    if len(all_codes) > 1:
        _notify_multi_ledger_conflict()
        raise MultipleLedgersError(codes_by_table)
    if len(all_codes) == 1:
        existing = next(iter(all_codes))
        if target != existing:
            raise ValueError(
                f"單帳套模式禁止寫入第二個不同的帳套代碼：{target!r}（目前唯一帳套為 {existing!r}）"
            )
        return existing

    # 全新空庫：加交易諮詢鎖避免併發寫入不同代碼
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('single_ledger_init'))")
    all_codes, codes_by_table = _scan_distinct_ledgers(cur)
    if len(all_codes) > 1:
        _notify_multi_ledger_conflict()
        raise MultipleLedgersError(codes_by_table)
    if len(all_codes) == 1:
        existing = next(iter(all_codes))
        if target != existing:
            raise ValueError(
                f"單帳套模式禁止寫入第二個不同的帳套代碼：{target!r}（目前唯一帳套為 {existing!r}）"
            )
        return existing

    cur.execute(
        """
        INSERT INTO ledgers (code, year, label, is_active)
        VALUES (%s, %s, 'PostgreSQL 總帳庫', TRUE)
        ON CONFLICT (code) DO NOTHING
        """,
        (target, target),
    )
    if _supports_fast_ledger_probe(cur):
        _seed_single_ledger_guard(cur, target)
    return target


def resolve_single_ledger(force=False):
    """即時解析單一帳套識別碼：暖機後只讀 O(1) 單列守衛；冷啟／遷移首次才全庫核對並寫入守衛。"""
    global _SINGLE_LEDGER_CODE
    pool = get_pool()
    with _SINGLE_LEDGER_LOCK:
        cached_code = None if force else _SINGLE_LEDGER_CODE

    with pool.connection() as conn:
        with conn.cursor() as cur:
            if cached_code and _supports_fast_ledger_probe(cur):
                guard_code = _read_single_ledger_guard(cur)
                if guard_code and guard_code == cached_code:
                    return cached_code

            all_codes, codes_by_table = _scan_distinct_ledgers(cur)
            if len(all_codes) > 1:
                _notify_multi_ledger_conflict()
                raise MultipleLedgersError(codes_by_table)

            if len(all_codes) == 1:
                code = next(iter(all_codes))
                if "ledgers" not in codes_by_table:
                    cur.execute(
                        """
                        INSERT INTO ledgers (code, year, label, is_active)
                        VALUES (%s, %s, 'PostgreSQL 總帳庫', TRUE)
                        ON CONFLICT (code) DO NOTHING
                        """,
                        (code, code),
                    )
                conn.commit()
                with _SINGLE_LEDGER_LOCK:
                    _SINGLE_LEDGER_CODE = code
                return code

            # 全新空庫：加交易諮詢鎖避免併發首次初始化衝突
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('single_ledger_init'))")
            all_codes, codes_by_table = _scan_distinct_ledgers(cur)
            if len(all_codes) > 1:
                _notify_multi_ledger_conflict()
                raise MultipleLedgersError(codes_by_table)
            if len(all_codes) == 1:
                code = next(iter(all_codes))
                conn.commit()
                with _SINGLE_LEDGER_LOCK:
                    _SINGLE_LEDGER_CODE = code
                return code

            code = DEFAULT_SINGLE_LEDGER_CODE
            cur.execute(
                """
                INSERT INTO ledgers (code, year, label, is_active)
                VALUES (%s, %s, 'PostgreSQL 總帳庫', TRUE)
                ON CONFLICT (code) DO NOTHING
                """,
                (code, code),
            )
            if _supports_fast_ledger_probe(cur):
                _seed_single_ledger_guard(cur, code)
        conn.commit()
    with _SINGLE_LEDGER_LOCK:
        _SINGLE_LEDGER_CODE = code
    return code


# ==================== 月度關帳鎖定與操作稽核紀錄 ====================

_YM_FIELDS = (
    "結算年月KEY", "結算年月", "所屬結算年月KEY", "進口年月",
    "對帳月份", "對帳區間", "期間起", "期間迄", "開始日期", "結束日期",
    "進口貨物日期", "提款日期", "日期", "交易日期", "撥款日期", "錢包入帳日期",
    "結算起日", "開立日期", "發票日期", "報表識別號",
)


def _norm_ym_str(val):
    s = _s(val).strip()
    if not s:
        return ""
    m = re.search(r"(20\d{2})[-/年.]?(0[1-9]|1[0-2])", s)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return ""


def _extract_ym_keys(bname, f):
    """抽出該紀錄涉及之所有 YYYYMM（涵蓋對帳區間起迄、對帳月份、期間起迄與父表繼承年月）。"""
    if not isinstance(f, dict):
        return set()
    out = set()
    # 對帳區間可能含起迄兩個日期（如 2026/03/01 - 2026/03/31），先全部掃出
    for k in ("對帳區間", "對帳月份", "結算年月KEY", "結算年月", "所屬結算年月KEY", "進口年月", "期間起", "期間迄", "開始日期", "結束日期"):
        v = f.get(k)
        if v in (None, ""):
            continue
        s = _s(v).strip()
        for m in re.finditer(r"(20\d{2})[-/年.]?(0[1-9]|1[0-2])", s):
            out.add(f"{m.group(1)}{m.group(2)}")
    if out:
        return out
    for k in _YM_FIELDS:
        if k in f and f[k] not in (None, ""):
            ym = _norm_ym_str(f[k])
            if ym:
                out.add(ym)
                break
    return out


def _extract_ym_key(bname, f):
    yms = _extract_ym_keys(bname, f)
    return sorted(yms)[0] if yms else ""


def _record_label(bname, f):
    """為稽核摘要產生簡短可讀的主鍵標籤。"""
    if not isinstance(f, dict):
        return ""
    for k in ("提領識別碼", "編號", "稅單號碼", "報表識別號", "賣場帳號", "名稱：公司／自然人", "名稱", "銀行全稱", "電話號碼", "訂單編號"):
        v = _s(f.get(k)).strip()
        if v:
            return v
    return ""


def _get_locked_months_set(cur, ledger):
    cur.execute("SELECT ym_key FROM closed_months WHERE ledger_code = %s", (ledger,))
    return {r["ym_key"] for r in cur.fetchall() if r.get("ym_key")}


def _assert_not_locked(cur, ledger, bname, rows):
    if bname not in PERIOD_LOCK_TABLES or not rows:
        return
    yms_all = set()
    missing_ym = False
    for f in rows:
        yms = _extract_ym_keys(bname, f)
        if not yms:
            missing_ym = True
            continue
        yms_all.update(yms)
    # 與 lock_month/unlock_month 共用同帳套月份交易鎖：先鎖月份，再讀 closed_months，徹底封閉交錯關帳窗口
    lock_keys = [("month_lock", ym) for ym in sorted(yms_all)]
    if missing_ym:
        lock_keys.append(("month_lock_all", "*"))
    acquire_business_locks(cur, ledger, lock_keys)
    locked = _get_locked_months_set(cur, ledger)
    if not locked:
        return
    hit = yms_all & locked
    if hit:
        raise MonthLockedError(hit, bname)
    if missing_ym:
        raise ValueError(f"「{bname}」缺少可識別之結算／對帳年月，無法驗證關帳狀態，已阻擋寫入")

def _short_val(v):
    if v is None:
        return "（空）"
    if isinstance(v, (list, dict)):
        txt = json.dumps(v, ensure_ascii=False)
    else:
        txt = str(v)
    return txt if len(txt) <= 40 else txt[:37] + "..."


def _record_audit_create(cur, ledger, bname, prepared, operator="系統使用者"):
    if not prepared:
        return
    if len(prepared) > 10:
        yms = sorted({_extract_ym_key(bname, f) for _, f in prepared if _extract_ym_key(bname, f)})
        ym_key = yms[0] if len(yms) == 1 else (",".join(yms[:3]) if yms else "")
        cur.execute(
            """
            INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
            VALUES (%s, %s, %s, 'CREATE', %s, %s, %s, %s)
            """,
            (
                ledger, bname, f"batch:{len(prepared)}", ym_key, operator,
                f"批次新增 {len(prepared)} 筆紀錄",
                Jsonb({"count": len(prepared), "sample_ids": [rid for rid, _ in prepared[:5]], "yms": yms}),
            ),
        )
        return
    rows = []
    for rid, f in prepared:
        ym = _extract_ym_key(bname, f)
        lbl = _record_label(bname, f)
        summary = f"新增 {lbl}" if lbl else f"新增紀錄 {rid}"
        rows.append((ledger, bname, rid, "CREATE", ym, operator, summary, None, Jsonb(f)))
    cur.executemany(
        """
        INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        rows,
    )


def _record_audit_update(cur, ledger, bname, before_snap, merged, operator="系統使用者"):
    diffs = []
    for rid, new_f in merged:
        old_f = before_snap.get(rid) or {}
        b_diff = {}
        a_diff = {}
        all_keys = set(old_f.keys()) | set(new_f.keys())
        for k in sorted(all_keys):
            if old_f.get(k) != new_f.get(k):
                b_diff[k] = old_f.get(k)
                a_diff[k] = new_f.get(k)
        if b_diff:
            diffs.append((rid, old_f, new_f, b_diff, a_diff))
    if not diffs:
        return
    if len(diffs) > 10:
        yms = sorted({_extract_ym_key(bname, nf) for _, _, nf, _, _ in diffs if _extract_ym_key(bname, nf)})
        ym_key = yms[0] if len(yms) == 1 else (",".join(yms[:3]) if yms else "")
        cur.execute(
            """
            INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
            VALUES (%s, %s, %s, 'UPDATE', %s, %s, %s, %s)
            """,
            (
                ledger, bname, f"batch:{len(diffs)}", ym_key, operator,
                f"批次修改 {len(diffs)} 筆紀錄",
                Jsonb({"count": len(diffs), "sample_ids": [rid for rid, *_ in diffs[:5]], "yms": yms}),
            ),
        )
        return
    rows = []
    for rid, old_f, new_f, b_diff, a_diff in diffs:
        ym = _extract_ym_key(bname, new_f) or _extract_ym_key(bname, old_f)
        lbl = _record_label(bname, new_f) or _record_label(bname, old_f)
        parts = [f"{k}: {_short_val(b_diff[k])} → {_short_val(a_diff[k])}" for k in list(b_diff.keys())[:3]]
        if len(b_diff) > 3:
            parts.append(f"…等 {len(b_diff)} 欄")
        prefix = f"修改 {lbl}｜" if lbl else "修改｜"
        rows.append((ledger, bname, rid, "UPDATE", ym, operator, prefix + "；".join(parts), Jsonb(b_diff), Jsonb(a_diff)))
    cur.executemany(
        """
        INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        rows,
    )


def _record_audit_delete(cur, ledger, bname, old_pairs, operator="系統使用者"):
    if not old_pairs:
        return
    if len(old_pairs) > 10:
        yms = sorted({_extract_ym_key(bname, f) for _, f in old_pairs if _extract_ym_key(bname, f)})
        ym_key = yms[0] if len(yms) == 1 else (",".join(yms[:3]) if yms else "")
        cur.execute(
            """
            INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
            VALUES (%s, %s, %s, 'DELETE', %s, %s, %s, %s)
            """,
            (
                ledger, bname, f"batch:{len(old_pairs)}", ym_key, operator,
                f"批次刪除 {len(old_pairs)} 筆紀錄",
                Jsonb({"count": len(old_pairs), "sample_ids": [rid for rid, _ in old_pairs[:5]], "yms": yms}),
            ),
        )
        return
    rows = []
    for rid, old_f in old_pairs:
        ym = _extract_ym_key(bname, old_f)
        lbl = _record_label(bname, old_f)
        summary = f"刪除 {lbl}" if lbl else f"刪除紀錄 {rid}"
        rows.append((ledger, bname, rid, "DELETE", ym, operator, summary, Jsonb(old_f), None))
    cur.executemany(
        """
        INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        rows,
    )


def log_system_audit(ledger, action, table_name, summary, ym_key="", operator="管理者",
                     record_id="", before_data=None, after_data=None):
    """記錄系統層級操作（關帳鎖定、解鎖、備份等）。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    ledger, table_name, record_id or "", action, ym_key or "",
                    operator or "管理者", summary or "",
                    Jsonb(before_data) if before_data is not None else None,
                    Jsonb(after_data) if after_data is not None else None,
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()


def list_closing_status(ledger):
    """列出帳庫中所有出現過的年月、各類單據筆數與關帳鎖定狀態。"""
    pool = get_pool()
    month_stats = {}

    def _ensure(ym):
        m = _norm_ym_str(ym)
        if not m:
            return None
        if m not in month_stats:
            month_stats[m] = {
                "ym": m,
                "label": f"{m[:4]}-{m[4:]}",
                "income_n": 0,
                "wallet_n": 0,
                "withdraw_n": 0,
                "expense_n": 0,
                "cashflow_n": 0,
                "tax_n": 0,
                "settlement_n": 0,
                "locked": False,
                "locked_by": "",
                "note": "",
                "locked_at": "",
            }
        return month_stats[m]

    with pool.connection() as conn:
        with conn.cursor() as cur:
            queries = [
                ("income_n", "SELECT ym_key AS ym, COUNT(*) AS c FROM t_income_summary WHERE ledger_code = %s AND ym_key <> '' GROUP BY ym_key"),
                ("wallet_n", "SELECT ym_key AS ym, COUNT(*) AS c FROM t_wallet_report WHERE ledger_code = %s AND ym_key <> '' GROUP BY ym_key"),
                ("withdraw_n", "SELECT ym_key AS ym, COUNT(*) AS c FROM t_16_withdraw WHERE ledger_code = %s AND ym_key <> '' GROUP BY ym_key"),
                ("expense_n", "SELECT COALESCE(NULLIF(fields->>'結算年月', ''), NULLIF(fields->>'結算年月KEY', ''), substring(COALESCE(fields->>'日期', '') FROM '(20[0-9]{2}[-/]?[0-9]{2})'), '') AS ym, COUNT(*) AS c FROM t_17_expense WHERE ledger_code = %s GROUP BY 1"),
                ("cashflow_n", "SELECT ym_key AS ym, COUNT(*) AS c FROM t_cf_entry WHERE ledger_code = %s AND ym_key <> '' GROUP BY ym_key"),
                ("tax_n", "SELECT import_ym AS ym, COUNT(*) AS c FROM t_12_tax WHERE ledger_code = %s AND import_ym <> '' GROUP BY import_ym"),
                ("settlement_n", "SELECT substring(COALESCE(fields->>'結算起日', fields->>'開立日期', fields->>'報表識別號', '') FROM '(20[0-9]{2}[-/]?[0-9]{2})') AS ym, COUNT(*) AS c FROM t_10_settlement WHERE ledger_code = %s GROUP BY 1"),
            ]
            for key, sql in queries:
                cur.execute(sql, (ledger,))
                for r in cur.fetchall():
                    obj = _ensure(r.get("ym"))
                    if obj:
                        obj[key] += int(r.get("c") or 0)

            cur.execute(
                "SELECT ym_key, locked_by, note, locked_at FROM closed_months WHERE ledger_code = %s ORDER BY ym_key DESC",
                (ledger,),
            )
            for r in cur.fetchall():
                obj = _ensure(r.get("ym_key"))
                if obj:
                    obj["locked"] = True
                    obj["locked_by"] = r.get("locked_by") or "管理者"
                    obj["note"] = r.get("note") or ""
                    la = r.get("locked_at")
                    obj["locked_at"] = la.strftime("%Y-%m-%d %H:%M:%S") if hasattr(la, "strftime") else str(la or "")

    items = sorted(month_stats.values(), key=lambda x: x["ym"], reverse=True)
    locked_yms = [x["ym"] for x in items if x["locked"]]
    return {
        "ok": True,
        "items": items,
        "locked_yms": locked_yms,
        "locked_count": len(locked_yms),
        "protected_tables": sorted(PERIOD_LOCK_TABLES),
    }


def lock_month(ledger, ym_key, locked_by="管理者", note=""):
    ym = _norm_ym_str(ym_key)
    if len(ym) != 6:
        raise ValueError("月份格式須為 YYYYMM（如 202611）")
    who = (locked_by or "管理者").strip()
    nt = (note or "").strip()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            acquire_business_locks(cur, ledger, [("month_lock", ym), ("month_lock_all", "*")])
            cur.execute(
                """
                INSERT INTO closed_months (ledger_code, ym_key, locked_by, note, locked_at)
                VALUES (%s, %s, %s, %s, now())
                ON CONFLICT (ledger_code, ym_key) DO UPDATE
                    SET locked_by = EXCLUDED.locked_by,
                        note = EXCLUDED.note,
                        locked_at = now()
                """,
                (ledger, ym, who, nt),
            )
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                VALUES (%s, '月度關帳', %s, 'LOCK_MONTH', %s, %s, %s, %s)
                """,
                (ledger, ym, ym, who, f"鎖定月份 {ym[:4]}-{ym[4:]}" + (f"（{nt}）" if nt else ""), Jsonb({"ym": ym, "note": nt})),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "ym": ym, "locked": True}


def unlock_month(ledger, ym_key, operator="管理者", note=""):
    ym = _norm_ym_str(ym_key)
    if len(ym) != 6:
        raise ValueError("月份格式須為 YYYYMM（如 202611）")
    who = (operator or "管理者").strip()
    nt = (note or "").strip()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            acquire_business_locks(cur, ledger, [("month_lock", ym), ("month_lock_all", "*")])
            cur.execute(
                "DELETE FROM closed_months WHERE ledger_code = %s AND ym_key = %s",
                (ledger, ym),
            )
            deleted = cur.rowcount
            if deleted:
                cur.execute(
                    """
                    INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                    VALUES (%s, '月度關帳', %s, 'UNLOCK_MONTH', %s, %s, %s, %s)
                    """,
                    (ledger, ym, ym, who, f"解鎖月份 {ym[:4]}-{ym[4:]}" + (f"（原因：{nt}）" if nt else ""), Jsonb({"ym": ym, "note": nt})),
                )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "ym": ym, "locked": False, "existed": bool(deleted)}


def list_audit_logs(ledger, limit=100, offset=0, table_name="", action="", ym_key="", q=""):
    limit = max(1, min(500, int(limit or 100)))
    offset = max(0, int(offset or 0))
    where = ["ledger_code = %s"]
    params = [ledger]
    if table_name:
        where.append("table_name = %s")
        params.append(table_name)
    if action:
        where.append("action = %s")
        params.append(action)
    if ym_key:
        ym = _norm_ym_str(ym_key) or ym_key.strip()
        where.append("ym_key LIKE %s")
        params.append(f"%{ym}%")
    if q:
        where.append("(summary ILIKE %s OR record_id ILIKE %s OR table_name ILIKE %s OR operator ILIKE %s)")
        like = f"%{q.strip()}%"
        params.extend([like, like, like, like])
    wsql = " AND ".join(where)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS c FROM audit_logs WHERE {wsql}", params)
            total = int(cur.fetchone()["c"])
            cur.execute(
                f"""
                SELECT id, table_name, record_id, action, ym_key, operator, summary,
                       before_data, after_data, created_at
                FROM audit_logs
                WHERE {wsql}
                ORDER BY id DESC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset],
            )
            items = []
            for r in cur.fetchall():
                ts = r.get("created_at")
                items.append({
                    "id": r["id"],
                    "table_name": r["table_name"],
                    "record_id": r["record_id"],
                    "action": r["action"],
                    "ym_key": r["ym_key"],
                    "operator": r["operator"],
                    "summary": r["summary"],
                    "before_data": r["before_data"],
                    "after_data": r["after_data"],
                    "created_at": ts.strftime("%Y-%m-%d %H:%M:%S") if hasattr(ts, "strftime") else str(ts or ""),
                })
            cur.execute("SELECT DISTINCT table_name FROM audit_logs WHERE ledger_code = %s ORDER BY 1", (ledger,))
            tables = [r["table_name"] for r in cur.fetchall() if r.get("table_name")]
    return {
        "ok": True,
        "total": total,
        "items": items,
        "tables": tables,
        "limit": limit,
        "offset": offset,
    }


# ==================== 營運商匯差歷史規則（固定加點） ====================

def _parse_iso_date_strict(s):
    raw = str(s or "").strip()[:10].replace("/", "-")
    if not raw:
        return None
    import datetime as _dt
    return _dt.datetime.strptime(raw, "%Y-%m-%d").date()


def _fmt_spread_row(r):
    ef = r.get("effective_from")
    et = r.get("effective_to")
    ua = r.get("updated_at")
    ca = r.get("created_at")
    sp = float(r.get("spread") or 0)
    return {
        "record_id": r["record_id"],
        "op_name": r["op_name"],
        "effective_from": ef.strftime("%Y-%m-%d") if hasattr(ef, "strftime") else str(ef or "")[:10],
        "effective_to": (et.strftime("%Y-%m-%d") if hasattr(et, "strftime") else str(et or "")[:10]) if et else "",
        "spread": round(sp, 6),
        "spread_str": f"{sp:+.4f}".rstrip("0").rstrip(".") if sp != 0 else "0",
        "note": r.get("note") or "",
        "updated_by": r.get("updated_by") or "管理者",
        "created_at": ca.strftime("%Y-%m-%d %H:%M:%S") if hasattr(ca, "strftime") else str(ca or ""),
        "updated_at": ua.strftime("%Y-%m-%d %H:%M:%S") if hasattr(ua, "strftime") else str(ua or ""),
    }


def list_operator_spreads(ledger, op_name=""):
    pool = get_pool()
    op = (op_name or "").strip()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            if op:
                cur.execute(
                    """
                    SELECT record_id, op_name, effective_from, effective_to, spread, note,
                           updated_by, created_at, updated_at
                    FROM t_operator_rate_spread
                    WHERE ledger_code = %s AND op_name = %s
                    ORDER BY effective_from DESC, updated_at DESC, record_id DESC
                    """,
                    (ledger, op),
                )
            else:
                cur.execute(
                    """
                    SELECT record_id, op_name, effective_from, effective_to, spread, note,
                           updated_by, created_at, updated_at
                    FROM t_operator_rate_spread
                    WHERE ledger_code = %s
                    ORDER BY op_name ASC, effective_from DESC, updated_at DESC, record_id DESC
                    """,
                    (ledger,),
                )
            return [_fmt_spread_row(r) for r in cur.fetchall()]


def create_operator_spread(ledger, op_name, effective_from, effective_to="", spread=0,
                           note="", operator="管理者", auto_close_prev=True):
    import datetime as _dt
    op = (op_name or "").strip()
    if not op:
        raise ValueError("營運商名稱必填")
    try:
        ef = _parse_iso_date_strict(effective_from)
    except ValueError:
        raise ValueError("生效起日格式須為 YYYY-MM-DD")
    if ef is None:
        raise ValueError("生效起日必填")
    et = None
    if str(effective_to or "").strip():
        try:
            et = _parse_iso_date_strict(effective_to)
        except ValueError:
            raise ValueError("生效迄日格式須為 YYYY-MM-DD")
        if et < ef:
            raise ValueError("生效迄日不可早於生效起日")
    try:
        sp = Decimal(str(spread).strip())
    except Exception:
        raise ValueError("匯差必須為數字（例如 0.03 或 -0.01）")
    if sp < Decimal("-10") or sp > Decimal("10"):
        raise ValueError("匯差數值異常（請確認為固定加點，介於 -10 與 +10 之間）")

    who = (operator or "管理者").strip() or "管理者"
    nt = (note or "").strip()
    rid = "spr_" + secrets.token_hex(8)
    closed_ids = []

    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            if auto_close_prev and et is None:
                prev_end = ef - _dt.timedelta(days=1)
                cur.execute(
                    """
                    UPDATE t_operator_rate_spread
                    SET effective_to = %s, updated_at = now()
                    WHERE ledger_code = %s AND op_name = %s
                      AND effective_to IS NULL AND effective_from < %s
                    RETURNING record_id
                    """,
                    (prev_end, ledger, op, ef),
                )
                closed_ids = [r["record_id"] for r in cur.fetchall()]

            cur.execute(
                """
                INSERT INTO t_operator_rate_spread
                    (record_id, ledger_code, op_name, effective_from, effective_to, spread, note, updated_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING record_id, op_name, effective_from, effective_to, spread, note,
                          updated_by, created_at, updated_at
                """,
                (rid, ledger, op, ef, et, sp, nt, who),
            )
            row = _fmt_spread_row(cur.fetchone())
            ym = ef.strftime("%Y%m")
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                VALUES (%s, '營運商匯差', %s, 'CREATE', %s, %s, %s, %s)
                """,
                (
                    ledger, rid, ym, who,
                    f"新增營運商匯差：{op}（{row['effective_from']} 起 {row['spread_str']}）"
                    + (f"，並自動結束 {len(closed_ids)} 筆舊規則" if closed_ids else ""),
                    Jsonb({**row, "auto_closed_ids": closed_ids}),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "item": row, "auto_closed_ids": closed_ids}


def update_operator_spread(ledger, record_id, op_name, effective_from, effective_to="",
                           spread=0, note="", operator="管理者"):
    rid = (record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    op = (op_name or "").strip()
    if not op:
        raise ValueError("營運商名稱必填")
    try:
        ef = _parse_iso_date_strict(effective_from)
    except ValueError:
        raise ValueError("生效起日格式須為 YYYY-MM-DD")
    if ef is None:
        raise ValueError("生效起日必填")
    et = None
    if str(effective_to or "").strip():
        try:
            et = _parse_iso_date_strict(effective_to)
        except ValueError:
            raise ValueError("生效迄日格式須為 YYYY-MM-DD")
        if et < ef:
            raise ValueError("生效迄日不可早於生效起日")
    try:
        sp = Decimal(str(spread).strip())
    except Exception:
        raise ValueError("匯差必須為數字（例如 0.03 或 -0.01）")
    if sp < Decimal("-10") or sp > Decimal("10"):
        raise ValueError("匯差數值異常（請確認為固定加點，介於 -10 與 +10 之間）")

    who = (operator or "管理者").strip() or "管理者"
    nt = (note or "").strip()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, op_name, effective_from, effective_to, spread, note,
                       updated_by, created_at, updated_at
                FROM t_operator_rate_spread
                WHERE ledger_code = %s AND record_id = %s
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old_r = cur.fetchone()
            if not old_r:
                _assert_single_ledger_write(cur, ledger)
                raise ValueError("找不到該筆營運商匯差規則")
            before = _fmt_spread_row(old_r)
            cur.execute(
                """
                UPDATE t_operator_rate_spread
                SET op_name = %s, effective_from = %s, effective_to = %s,
                    spread = %s, note = %s, updated_by = %s, updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                RETURNING record_id, op_name, effective_from, effective_to, spread, note,
                          updated_by, created_at, updated_at
                """,
                (op, ef, et, sp, nt, who, ledger, rid),
            )
            upd_row = cur.fetchone()
            if not upd_row:
                _assert_single_ledger_write(cur, ledger)
                raise ValueError("找不到該筆營運商匯差規則")
            after = _fmt_spread_row(upd_row)
            ym = ef.strftime("%Y%m")
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
                VALUES (%s, '營運商匯差', %s, 'UPDATE', %s, %s, %s, %s, %s)
                """,
                (
                    ledger, rid, ym, who,
                    f"更新營運商匯差：{op}（{before['spread_str']} → {after['spread_str']}，{after['effective_from']}~{after['effective_to'] or '至今'}）",
                    Jsonb(before), Jsonb(after),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "item": after}


def delete_operator_spread(ledger, record_id, operator="管理者"):
    rid = (record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                DELETE FROM t_operator_rate_spread
                WHERE ledger_code = %s AND record_id = %s
                RETURNING record_id, op_name, effective_from, effective_to, spread, note,
                          updated_by, created_at, updated_at
                """,
                (ledger, rid),
            )
            deleted = cur.fetchone()
            if not deleted:
                _assert_single_ledger_write(cur, ledger)
                raise ValueError("找不到該筆營運商匯差規則")
            before = _fmt_spread_row(deleted)
            ym = before["effective_from"].replace("-", "")[:6]
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                VALUES (%s, '營運商匯差', %s, 'DELETE', %s, %s, %s, %s)
                """,
                (
                    ledger, rid, ym, who,
                    f"刪除營運商匯差：{before['op_name']}（{before['effective_from']} 起 {before['spread_str']}）",
                    Jsonb(before),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "record_id": rid, "deleted": before}


def get_locked_months_set(ledger):
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT ym_key FROM closed_months WHERE ledger_code = %s", (ledger,))
            return {r["ym_key"] for r in cur.fetchall() if r.get("ym_key")}


def batch_update_expense_rates(ledger, updates, operator="管理者", summary="", audit_meta=None):
    """單一交易批次更新 t_17_expense 的匯率／折合RMB／基準匯率／營運商匯差快照，並寫入稽核紀錄。"""
    if not updates:
        return 0
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    updated = 0
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            for u in updates:
                rid = u["record_id"]
                patch = {
                    "匯率": u["new_rate"],
                    "折合RMB": u["new_eq_rmb"],
                    "基準匯率": u["base_rate"],
                    "營運商匯差": u["spread"],
                }
                cur.execute(
                    """
                    UPDATE t_17_expense
                    SET fields = fields || %s::jsonb, updated_at = now()
                    WHERE ledger_code = %s AND record_id = %s
                    """,
                    (json.dumps(patch, ensure_ascii=False), ledger, rid),
                )
                if cur.rowcount != 1:
                    _assert_single_ledger_write(cur, ledger)
                    raise LookupError(f"找不到目標帳套 {ledger!r} 之雜支紀錄 {rid!r}，重算已中止")
                updated += cur.rowcount
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                VALUES (%s, '17 雜支帳本', 'batch_rate_recalc', 'RECALC_RATE', %s, %s, %s, %s)
                """,
                (
                    ledger, "", who,
                    summary or f"回溯重算雜支匯率：更新 {updated} 筆",
                    Jsonb(audit_meta or {"updated": updated}),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return updated


# ==================== 雜支帳本細項分類管理（軟刪除保護歷史帳目） ====================

DEFAULT_EXPENSE_SUBITEMS = ("其他雜項", "信用卡廣告充值", "當月交店帳號費用", "預支")
MAX_EXPENSE_SUBITEM_LEN = 50
MAX_EXPENSE_SUBITEM_SORT = 999999
# 與 Python / JS 一致的 Unicode 空白集合（含一般空白、全形 U+3000、NBSP U+00A0、NNBSP U+202F）
_EXP_SUB_EDGE_WS = " \t\r\n\v\f\u3000\u00a0\u202f"
_EXP_SUB_WS_RE = re.compile(r"[\s\u3000\u00a0\u202f]+")
# 先以 REGEXP_REPLACE 將各類 Unicode 空白替換為單一 ASCII 空白，再 BTRIM 與 LOWER
_SQL_EXP_SUB_NORM = "LOWER(BTRIM(REGEXP_REPLACE(COALESCE(fields->>'細項分類', ''), '[[:space:]\u3000\u00a0\u202f]+', ' ', 'g')))"


def normalize_expense_subitem_name(raw):
    """驗證並正規化細項分類名稱，回傳 (顯示名稱, 查重正規化名稱)。"""
    if raw is None:
        raise ValueError("細項分類名稱不可為空白")
    if not isinstance(raw, str):
        raise ValueError("細項分類名稱格式錯誤")
    stripped = raw.strip(_EXP_SUB_EDGE_WS)
    if not stripped:
        raise ValueError("細項分類名稱不可為空白")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        raise ValueError("細項分類名稱不可包含換行或控制字元")
    cleaned = _EXP_SUB_WS_RE.sub(" ", stripped)
    if len(cleaned) > MAX_EXPENSE_SUBITEM_LEN:
        raise ValueError(f"細項分類名稱長度不可超過 {MAX_EXPENSE_SUBITEM_LEN} 字")
    return cleaned, cleaned.lower()


def _parse_subitem_sort_order(val, default=None):
    if val is None or (isinstance(val, str) and not val.strip()):
        return default
    if isinstance(val, bool):
        raise ValueError("排序必須為整數")
    if isinstance(val, int):
        n = val
    elif isinstance(val, str) and re.fullmatch(r"[+-]?\d+", val.strip()):
        n = int(val.strip())
    else:
        raise ValueError("排序必須為整數")
    if n < 0 or n > MAX_EXPENSE_SUBITEM_SORT:
        raise ValueError(f"排序須介於 0 與 {MAX_EXPENSE_SUBITEM_SORT} 之間")
    return n


def _fmt_subitem_row(r, usage_count=0):
    ca = r.get("created_at")
    ua = r.get("updated_at")
    return {
        "record_id": r["record_id"],
        "name": r["name"],
        "sort_order": int(r.get("sort_order") or 0),
        "is_active": bool(r.get("is_active", True)),
        "usage_count": int(usage_count or 0),
        "created_at": ca.strftime("%Y-%m-%d %H:%M:%S") if hasattr(ca, "strftime") else str(ca or ""),
        "updated_at": ua.strftime("%Y-%m-%d %H:%M:%S") if hasattr(ua, "strftime") else str(ua or ""),
    }


def _ensure_expense_subitems_seeded(cur, ledger):
    """首次使用該帳套時，將預設細項分類與既有歷史雜支細項一次性初始化寫入 t_expense_subitem。

    已存在任何紀錄（含軟刪除紀錄）時不再補種預設值，確保使用者主動刪除的預設分類不會在重載後復活。
    """
    _assert_single_ledger_write(cur, ledger)
    cur.execute(
        "SELECT 1 FROM t_expense_subitem WHERE ledger_code = %s LIMIT 1",
        (ledger,),
    )
    if cur.fetchone():
        return False

    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))",
        (f"exp_subitem_seed:{ledger}",),
    )
    cur.execute(
        "SELECT 1 FROM t_expense_subitem WHERE ledger_code = %s LIMIT 1",
        (ledger,),
    )
    if cur.fetchone():
        return False

    seeds = []
    seen_norms = set()

    def _add_seed(raw_name):
        try:
            cleaned, norm = normalize_expense_subitem_name(raw_name)
        except ValueError:
            return
        if norm in seen_norms:
            return
        seen_norms.add(norm)
        seeds.append((cleaned, norm))

    for nm in DEFAULT_EXPENSE_SUBITEMS:
        _add_seed(nm)

    cur.execute(
        f"""
        SELECT DISTINCT COALESCE(fields->>'細項分類', '') AS sub_name
        FROM t_17_expense
        WHERE ledger_code = %s
          AND {_SQL_EXP_SUB_NORM} <> ''
        ORDER BY 1
        """,
        (ledger,),
    )
    for r in cur.fetchall():
        _add_seed(r["sub_name"])

    for idx, (cleaned, norm) in enumerate(seeds, start=1):
        rid = "sub_" + secrets.token_hex(8)
        cur.execute(
            """
            INSERT INTO t_expense_subitem
                (record_id, ledger_code, name, norm_name, sort_order, is_active)
            VALUES (%s, %s, %s, %s, %s, TRUE)
            ON CONFLICT DO NOTHING
            """,
            (rid, ledger, cleaned, norm, min(idx * 10, MAX_EXPENSE_SUBITEM_SORT)),
        )
    return True


def resolve_active_expense_subitem(ledger, raw_name):
    """驗證名稱對應之啟用中細項分類，存在時回傳標準名稱，否則回傳 None。"""
    _, norm = normalize_expense_subitem_name(raw_name)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            seeded = _ensure_expense_subitems_seeded(cur, ledger)
            cur.execute(
                """
                SELECT name
                FROM t_expense_subitem
                WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE
                LIMIT 1
                """,
                (ledger, norm),
            )
            row = cur.fetchone()
            if seeded:
                _assert_single_ledger_write(cur, ledger)
        if seeded:
            conn.commit()
    return row["name"] if row else None


def list_expense_subitems(ledger):
    """列出帳套內所有啟用中的雜支細項分類與各自歷史帳目引用筆數（統一正規化比對）。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            seeded = _ensure_expense_subitems_seeded(cur, ledger)
            cur.execute(
                """
                SELECT record_id, name, norm_name, sort_order, is_active, created_at, updated_at
                FROM t_expense_subitem
                WHERE ledger_code = %s AND is_active = TRUE
                ORDER BY sort_order ASC, created_at ASC, record_id ASC
                """,
                (ledger,),
            )
            active_rows = cur.fetchall()

            cur.execute(
                """
                SELECT COUNT(*) AS c
                FROM t_expense_subitem
                WHERE ledger_code = %s AND is_active = FALSE
                """,
                (ledger,),
            )
            inactive_count = int((cur.fetchone() or {}).get("c") or 0)

            cur.execute(
                f"""
                SELECT {_SQL_EXP_SUB_NORM} AS norm_sub, COUNT(*) AS cnt
                FROM t_17_expense
                WHERE ledger_code = %s
                  AND {_SQL_EXP_SUB_NORM} <> ''
                GROUP BY 1
                """,
                (ledger,),
            )
            usage_map = {r["norm_sub"]: int(r["cnt"]) for r in cur.fetchall()}
            if seeded:
                _assert_single_ledger_write(cur, ledger)
        if seeded:
            conn.commit()

    active_norms = {r["norm_name"] for r in active_rows}
    items = [_fmt_subitem_row(r, usage_map.get(r["norm_name"], 0)) for r in active_rows]
    used_count = sum(1 for x in items if x["usage_count"] > 0)
    referenced_expense_count = sum(x["usage_count"] for x in items)
    archived_referenced_count = sum(cnt for nm, cnt in usage_map.items() if nm not in active_norms)
    return {
        "ok": True,
        "ledger_code": ledger,
        "items": items,
        "active_count": len(items),
        "inactive_count": inactive_count,
        "used_count": used_count,
        "referenced_expense_count": referenced_expense_count,
        "archived_referenced_count": archived_referenced_count,
    }


def create_expense_subitem(ledger, name, sort_order=None, operator="管理者"):
    """新增雜支細項分類（去除前後空白、禁止空白與大小寫／空白正規化重名、支援重建曾停用分類）。"""
    cleaned, norm = normalize_expense_subitem_name(name)
    sort_val = _parse_subitem_sort_order(sort_order, default=None)
    who = (operator or "管理者").strip() or "管理者"
    rid = "sub_" + secrets.token_hex(8)

    pool = get_pool()
    with pool.connection() as conn:
        try:
            with conn.cursor() as cur:
                _ensure_expense_subitems_seeded(cur, ledger)
                cur.execute(
                    """
                    SELECT record_id, name
                    FROM t_expense_subitem
                    WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE
                    LIMIT 1
                    """,
                    (ledger, norm),
                )
                dup = cur.fetchone()
                if dup:
                    raise ValueError(f"細項分類「{cleaned}」已存在，請勿重複新增")

                if sort_val is None:
                    cur.execute(
                        """
                        SELECT COALESCE(MAX(sort_order), 0) AS mx
                        FROM t_expense_subitem
                        WHERE ledger_code = %s AND is_active = TRUE
                        """,
                        (ledger,),
                    )
                    mx = int((cur.fetchone() or {}).get("mx") or 0)
                    sort_val = min(max(mx, 0) + 10, MAX_EXPENSE_SUBITEM_SORT)

                cur.execute(
                    """
                    INSERT INTO t_expense_subitem
                        (record_id, ledger_code, name, norm_name, sort_order, is_active)
                    VALUES (%s, %s, %s, %s, %s, TRUE)
                    RETURNING record_id, name, norm_name, sort_order, is_active, created_at, updated_at
                    """,
                    (rid, ledger, cleaned, norm, sort_val),
                )
                new_r = cur.fetchone()

                cur.execute(
                    f"""
                    SELECT COUNT(*) AS cnt
                    FROM t_17_expense
                    WHERE ledger_code = %s
                      AND {_SQL_EXP_SUB_NORM} = %s
                    """,
                    (ledger, norm),
                )
                usage_count = int((cur.fetchone() or {}).get("cnt") or 0)
                item = _fmt_subitem_row(new_r, usage_count)

                cur.execute(
                    """
                    INSERT INTO audit_logs
                        (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                    VALUES (%s, '雜支細項分類', %s, 'CREATE', '', %s, %s, %s)
                    """,
                    (
                        ledger, rid, who,
                        f"新增雜支細項分類：{cleaned}",
                        Jsonb(item),
                    ),
                )
                _assert_single_ledger_write(cur, ledger)
            conn.commit()
        except psycopg.errors.UniqueViolation:
            conn.rollback()
            raise ValueError(f"細項分類「{cleaned}」已存在，請勿重複新增")
    return {"ok": True, "ledger_code": ledger, "item": item}


def update_expense_subitem(ledger, record_id, name, sort_order=None, operator="管理者", **_ignored):
    """修改雜支細項分類名稱／排序。

    僅更新 t_expense_subitem 主檔，絕不修改或刪除任何 t_17_expense 歷史與已關帳帳目。
    """
    rid = (record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    cleaned, norm = normalize_expense_subitem_name(name)
    sort_val = _parse_subitem_sort_order(sort_order, default=None)
    who = (operator or "管理者").strip() or "管理者"

    pool = get_pool()
    with pool.connection() as conn:
        try:
            with conn.cursor() as cur:
                _ensure_expense_subitems_seeded(cur, ledger)
                cur.execute(
                    """
                    SELECT record_id, name, norm_name, sort_order, is_active, created_at, updated_at
                    FROM t_expense_subitem
                    WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                    FOR UPDATE
                    """,
                    (ledger, rid),
                )
                old_r = cur.fetchone()
                if not old_r:
                    _assert_single_ledger_write(cur, ledger)
                    raise LookupError("找不到該細項分類（可能已被刪除）")

                cur.execute(
                    """
                    SELECT record_id, name
                    FROM t_expense_subitem
                    WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE AND record_id <> %s
                    LIMIT 1
                    """,
                    (ledger, norm, rid),
                )
                dup = cur.fetchone()
                if dup:
                    raise ValueError(f"細項分類「{cleaned}」已存在，請使用其他名稱")

                old_name = old_r["name"]
                new_sort = int(old_r["sort_order"]) if sort_val is None else sort_val

                cur.execute(
                    """
                    UPDATE t_expense_subitem
                    SET name = %s, norm_name = %s, sort_order = %s, updated_at = now()
                    WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                    RETURNING record_id, name, norm_name, sort_order, is_active, created_at, updated_at
                    """,
                    (cleaned, norm, new_sort, ledger, rid),
                )
                upd_r = cur.fetchone()
                if not upd_r:
                    _assert_single_ledger_write(cur, ledger)
                    raise LookupError("找不到該細項分類（可能已被刪除）")

                cur.execute(
                    f"""
                    SELECT COUNT(*) AS cnt
                    FROM t_17_expense
                    WHERE ledger_code = %s
                      AND {_SQL_EXP_SUB_NORM} = %s
                    """,
                    (ledger, norm),
                )
                usage_count = int((cur.fetchone() or {}).get("cnt") or 0)
                before = _fmt_subitem_row(old_r)
                after = _fmt_subitem_row(upd_r, usage_count)

                summary = (
                    f"修改雜支細項分類：{old_name} → {cleaned}（不異動歷史雜支帳目）"
                    if old_name != cleaned
                    else f"更新雜支細項分類設定：{cleaned}（排序 {new_sort}）"
                )

                cur.execute(
                    """
                    INSERT INTO audit_logs
                        (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
                    VALUES (%s, '雜支細項分類', %s, 'UPDATE', '', %s, %s, %s, %s)
                    """,
                    (
                        ledger, rid, who, summary,
                        Jsonb(before),
                        Jsonb({**after, "history_modified": False}),
                    ),
                )
                _assert_single_ledger_write(cur, ledger)
            conn.commit()
        except psycopg.errors.UniqueViolation:
            conn.rollback()
            raise ValueError(f"細項分類「{cleaned}」已存在，請使用其他名稱")
    return {
        "ok": True,
        "ledger_code": ledger,
        "item": after,
        "history_modified": False,
    }


def delete_expense_subitem(ledger, record_id, operator="管理者"):
    """軟刪除（停用）雜支細項分類：僅標記 is_active=FALSE，絕對不刪除或異動任何歷史雜支帳目。"""
    rid = (record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    who = (operator or "管理者").strip() or "管理者"

    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _ensure_expense_subitems_seeded(cur, ledger)
            cur.execute(
                """
                SELECT record_id, name, norm_name, sort_order, is_active, created_at, updated_at
                FROM t_expense_subitem
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old_r = cur.fetchone()
            if not old_r:
                _assert_single_ledger_write(cur, ledger)
                raise LookupError("找不到該細項分類（可能已被刪除）")

            cur.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM t_17_expense
                WHERE ledger_code = %s
                  AND {_SQL_EXP_SUB_NORM} = %s
                """,
                (ledger, old_r["norm_name"]),
            )
            usage_count = int((cur.fetchone() or {}).get("cnt") or 0)
            before = _fmt_subitem_row(old_r, usage_count)

            cur.execute(
                """
                UPDATE t_expense_subitem
                SET is_active = FALSE, deleted_at = now(), updated_at = now()
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                """,
                (ledger, rid),
            )
            if cur.rowcount != 1:
                _assert_single_ledger_write(cur, ledger)
                raise LookupError("找不到該細項分類（可能已被刪除）")

            summary = f"停用刪除雜支細項分類：{old_r['name']}"
            if usage_count:
                summary += f"（保留 {usage_count} 筆歷史雜支帳目不異動）"
            cur.execute(
                """
                INSERT INTO audit_logs
                    (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                VALUES (%s, '雜支細項分類', %s, 'DELETE', '', %s, %s, %s)
                """,
                (
                    ledger, rid, who, summary,
                    Jsonb({**before, "preserved_expense_count": usage_count}),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {
        "ok": True,
        "ledger_code": ledger,
        "record_id": rid,
        "deleted": before,
        "preserved_expense_count": usage_count,
    }


def create_expense_record_validated(ledger, fields, raw_sub=None):
    """單一交易原子新增「17 雜支帳本」紀錄，並以 FOR SHARE 列鎖驗證細項分類啟用狀態。

    全程使用顯式 ledger，避免帳套切換 TOCTOU；同時與 delete_expense_subitem 的 FOR UPDATE 列鎖互斥，
    確保併發停用分類時無法寫入已停用分類。
    """
    if not (ledger or "").strip():
        raise ValueError("缺少帳套代號 ledger_code")
    if raw_sub is not None and not isinstance(raw_sub, str):
        raise ValueError("細項分類格式錯誤")

    bname = "17 雜支帳本"
    rid = _new_rid()
    f = dict(fields or {})

    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _ensure_expense_subitems_seeded(cur, ledger)
            if raw_sub is None or not raw_sub.strip(_EXP_SUB_EDGE_WS):
                resolved_sub = ""
            else:
                _, norm = normalize_expense_subitem_name(raw_sub)
                cur.execute(
                    """
                    SELECT name
                    FROM t_expense_subitem
                    WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE
                    LIMIT 1
                    FOR SHARE
                    """,
                    (ledger, norm),
                )
                sub_row = cur.fetchone()
                if not sub_row:
                    _assert_single_ledger_write(cur, ledger)
                    raise ValueError(
                        f"細項分類「{raw_sub.strip(_EXP_SUB_EDGE_WS)}」已停用或不存在，請重新選擇啟用中的細項分類"
                    )
                resolved_sub = sub_row["name"]

            f["細項分類"] = resolved_sub
            _clean_field_values(f)
            _assert_not_locked(cur, ledger, bname, [f])
            cur.execute(
                """
                INSERT INTO t_17_expense (record_id, ledger_code, fields)
                VALUES (%s, %s, %s)
                """,
                (rid, ledger, Jsonb(f)),
            )
            _record_audit_create(cur, ledger, bname, [(rid, f)])
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return rid, f


def update_expense_record_validated(ledger, record_id, fields, raw_sub=None, sub_provided=True):
    """單一交易原子更新「17 雜支帳本」紀錄，保留未改動歷史原值（含前後全形空白與停用分類），
    改選其他非空分類時於同交易內以 FOR SHARE 列鎖驗證啟用狀態。
    """
    if not (ledger or "").strip():
        raise ValueError("缺少帳套代號 ledger_code")
    rid = (record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    if sub_provided and raw_sub is not None and not isinstance(raw_sub, str):
        raise ValueError("細項分類格式錯誤")

    bname = "17 雜支帳本"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, fields
                FROM t_17_expense
                WHERE ledger_code = %s AND record_id = %s
                FOR UPDATE
                """,
                (ledger, rid),
            )
            row = cur.fetchone()
            if not row:
                _assert_single_ledger_write(cur, ledger)
                raise LookupError("找不到指定的雜支紀錄")

            old_f = dict(row["fields"] or {})
            raw_old_sub = old_f.get("細項分類")
            existing_raw_sub = "" if raw_old_sub is None else str(raw_old_sub)

            if not sub_provided or raw_sub is None:
                # 未傳 sub 時原封不動保留歷史原值（含前後全形空白）
                resolved_sub = existing_raw_sub
            elif raw_sub == existing_raw_sub:
                # 輸入與原紀錄完全相同，原封不動保留（含空值、已停用分類、前後全形空白）
                resolved_sub = existing_raw_sub
            elif not raw_sub.strip(_EXP_SUB_EDGE_WS):
                resolved_sub = ""
            else:
                _ensure_expense_subitems_seeded(cur, ledger)
                _, norm = normalize_expense_subitem_name(raw_sub)
                cur.execute(
                    """
                    SELECT name
                    FROM t_expense_subitem
                    WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE
                    LIMIT 1
                    FOR SHARE
                    """,
                    (ledger, norm),
                )
                sub_row = cur.fetchone()
                if sub_row:
                    resolved_sub = sub_row["name"]
                else:
                    # 僅當與既有歷史值正規化相同時允許保留原歷史值，否則拒絕寫入已停用分類
                    existing_norm = ""
                    if existing_raw_sub.strip(_EXP_SUB_EDGE_WS):
                        existing_norm = _EXP_SUB_WS_RE.sub(" ", existing_raw_sub.strip(_EXP_SUB_EDGE_WS)).lower()
                    if existing_norm and norm == existing_norm:
                        resolved_sub = existing_raw_sub
                    else:
                        _assert_single_ledger_write(cur, ledger)
                        raise ValueError(
                            f"細項分類「{raw_sub.strip(_EXP_SUB_EDGE_WS)}」已停用或不存在，請重新選擇啟用中的細項分類"
                        )

            merged_f = dict(old_f)
            for k, v in (fields or {}).items():
                if k == "_rid":
                    continue
                if v is None:
                    merged_f.pop(k, None)
                else:
                    merged_f[k] = v
            merged_f["細項分類"] = resolved_sub
            _clean_field_values(merged_f)

            _assert_not_locked(cur, ledger, bname, [old_f, merged_f])
            cur.execute(
                """
                UPDATE t_17_expense
                SET fields = %s, updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                """,
                (Jsonb(merged_f), ledger, rid),
            )
            if cur.rowcount != 1:
                _assert_single_ledger_write(cur, ledger)
                raise LookupError("找不到指定的雜支紀錄（可能已被異動）")
            _record_audit_update(cur, ledger, bname, {rid: old_f}, [(rid, merged_f)])
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return merged_f


# ==================== 報表查重與分段批次索引預取（取代全表掃描） ====================

def get_records_by_ids(ledger, table, record_ids):
    """依 record_id 清單走主鍵索引讀取指定帳套紀錄（避免全表掃描）。"""
    rids = list(dict.fromkeys(str(x).strip() for x in (record_ids or []) if str(x or "").strip()))
    if not rids:
        return []
    pgt = pg_table(table)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s) ORDER BY seq ASC",
                (ledger, rids),
            )
            return [_unpack(r) for r in cur.fetchall()]


def find_tax_by_numbers(ledger, tax_nos):
    """依稅單號碼清單走索引 (ledger_code, tax_no) 查詢既有稅單（每號回傳匹配列清單以偵測重複）。"""
    nos = list(dict.fromkeys(str(x).strip() for x in (tax_nos or []) if str(x or "").strip()))
    if not nos:
        return {}
    pool = get_pool()
    out = {}
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT record_id, tax_no, fields
                FROM t_12_tax
                WHERE ledger_code = %s AND tax_no = ANY(%s)
                ORDER BY seq ASC
                """,
                (ledger, nos),
            )
            for r in cur.fetchall():
                no = (r.get("tax_no") or _s((r.get("fields") or {}).get("稅單號碼"))).strip()
                if not no:
                    continue
                out.setdefault(no, []).append(_unpack(r))
    return out


def find_shops_by_accts(ledger, accts):
    """依賣場帳號清單走索引 (ledger_code, acct) 批次取得 {acct: record_id}。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
    if not vals:
        return {}
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT record_id, acct
                FROM t_05_shop
                WHERE ledger_code = %s AND acct = ANY(%s)
                ORDER BY seq ASC
                """,
                (ledger, vals),
            )
            out = {}
            for r in cur.fetchall():
                a = (r.get("acct") or "").strip()
                if a and a not in out:
                    out[a] = r["record_id"]
            return out


def find_settlements_by_serials(ledger, serial_nos):
    """依銷帳序號清單走索引 (ledger_code, serial_no) 批次讀取既有對帳單彙總。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (serial_nos or []) if str(x or "").strip()))
    if not vals:
        return []
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT record_id, fields
                FROM t_10_settlement
                WHERE ledger_code = %s AND serial_no = ANY(%s)
                ORDER BY seq ASC
                """,
                (ledger, vals),
            )
            return [_unpack(r) for r in cur.fetchall()]


def find_settlement_details_by_orders(ledger, order_nos):
    """依訂單編號清單走索引 (ledger_code, order_no) 查詢已存在之對帳單明細訂單集合。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
    if not vals:
        return set()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT order_no
                FROM t_11_settlement_detail
                WHERE ledger_code = %s AND order_no = ANY(%s)
                """,
                (ledger, vals),
            )
            return {r["order_no"] for r in cur.fetchall() if r.get("order_no")}


def find_settlement_details_by_orders_full(ledger, order_nos):
    """回傳 {order_no: set(parent_rid)}，供跨父表／跨賣場訂單歸屬衝突判定。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
    out = {}
    if not vals:
        return out
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(vals), 5000):
                cur.execute(
                    "SELECT order_no, parent_rid FROM t_11_settlement_detail WHERE ledger_code = %s AND order_no = ANY(%s)",
                    (ledger, vals[i:i + 5000]),
                )
                for r in cur.fetchall():
                    ono = r.get("order_no") or ""
                    if ono:
                        out.setdefault(ono, set()).add(r.get("parent_rid") or "")
    return out


def find_wallet_reports_by_accts(ledger, accts):
    """依賣家帳號清單走索引 (ledger_code, acct, ym_key) 讀取既有錢包報表表頭。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
    if not vals:
        return []
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT record_id, fields
                FROM t_wallet_report
                WHERE ledger_code = %s AND acct = ANY(%s)
                ORDER BY seq ASC
                """,
                (ledger, vals),
            )
            return [_unpack(r) for r in cur.fetchall()]


def find_wallet_details_by_txids(ledger, tx_ids):
    """依交易識別清單走索引 (ledger_code, tx_id) 查詢已存在之錢包交易識別集合。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (tx_ids or []) if str(x or "").strip()))
    if not vals:
        return set()
    pool = get_pool()
    out = set()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(vals), 5000):
                chunk = vals[i:i + 5000]
                cur.execute(
                    """
                    SELECT DISTINCT tx_id
                    FROM t_wallet_detail
                    WHERE ledger_code = %s AND tx_id = ANY(%s)
                    """,
                    (ledger, chunk),
                )
                out.update(r["tx_id"] for r in cur.fetchall() if r.get("tx_id"))
    return out


def find_wallet_details_by_report_rids(ledger, report_rids):
    """依錢包表頭 record_id 清單走索引 (ledger_code, report_rid) 讀取既有錢包明細（供批次位移同步更新）。"""
    rids = list(dict.fromkeys(str(x).strip() for x in (report_rids or []) if str(x or "").strip()))
    if not rids:
        return []
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT record_id, report_rid, fields
                FROM t_wallet_detail
                WHERE ledger_code = %s AND report_rid = ANY(%s)
                ORDER BY seq ASC
                """,
                (ledger, rids),
            )
            return [_unpack(r) for r in cur.fetchall()]


def find_income_summaries_by_accts(ledger, accts):
    """依賣場帳號清單走索引 (ledger_code, acct, ym_key) 讀取既有進帳 Summary。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
    if not vals:
        return []
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT record_id, fields
                FROM t_income_summary
                WHERE ledger_code = %s AND acct = ANY(%s)
                ORDER BY seq ASC
                """,
                (ledger, vals),
            )
            return [_unpack(r) for r in cur.fetchall()]


def find_income_by_orders(ledger, order_nos):
    """依訂單編號清單走索引 (ledger_code, order_no) 查詢既有進帳 Income 紀錄。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
    if not vals:
        return []
    pool = get_pool()
    out = []
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(vals), 5000):
                chunk = vals[i:i + 5000]
                cur.execute(
                    """
                    SELECT record_id, fields
                    FROM t_income
                    WHERE ledger_code = %s AND order_no = ANY(%s)
                    """,
                    (ledger, chunk),
                )
                out.extend(_unpack(r) for r in cur.fetchall())
    return out


def find_service_fees_by_orders(ledger, order_nos):
    """依訂單編號清單走索引 (ledger_code, order_no) 查詢既有 Service Fee Details 紀錄。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
    if not vals:
        return []
    pool = get_pool()
    out = []
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(vals), 5000):
                chunk = vals[i:i + 5000]
                cur.execute(
                    """
                    SELECT record_id, fields
                    FROM t_service_fee
                    WHERE ledger_code = %s AND order_no = ANY(%s)
                    """,
                    (ledger, chunk),
                )
                out.extend(_unpack(r) for r in cur.fetchall())
    return out


def find_adjustments_by_accts(ledger, accts):
    """依賣家帳號清單走索引讀取既有 Adjustment 表頭紀錄。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
    if not vals:
        return []
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT record_id, fields
                FROM t_adjustment
                WHERE ledger_code = %s AND COALESCE(fields->>'賣家帳號', '') = ANY(%s)
                ORDER BY seq ASC
                """,
                (ledger, vals),
            )
            return [_unpack(r) for r in cur.fetchall()]


def find_adjustment_details_by_idents(ledger, idents):
    """依識別清單走索引查詢已存在之 Adjustment Detail 識別集合。"""
    vals = list(dict.fromkeys(str(x).strip() for x in (idents or []) if str(x or "").strip()))
    if not vals:
        return set()
    pool = get_pool()
    out = set()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(vals), 5000):
                chunk = vals[i:i + 5000]
                cur.execute(
                    """
                    SELECT DISTINCT COALESCE(fields->>'識別', '') AS ident
                    FROM t_adjustment_detail
                    WHERE ledger_code = %s AND COALESCE(fields->>'識別', '') = ANY(%s)
                    """,
                    (ledger, chunk),
                )
                out.update(r["ident"] for r in cur.fetchall() if r.get("ident"))
    return out


# ==================== 報表批次上傳持久化、狀態機與單檔原子交易 ====================

UPLOAD_SOURCE_MODES = {"local_folder", "drag_drop", "remote_http"}
UPLOAD_ITEM_STATUSES = {"pending", "running", "success", "duplicate", "needs_review", "failed", "interrupted"}
UPLOAD_REGISTER_ALLOWED_STATUSES = {"pending", "failed"}
UPLOAD_BATCH_STATUSES = {
    "running", "completed", "completed_with_warnings",
    "partial_failed", "failed", "interrupted", "cancelled",
}
UPLOAD_LEASE_SECONDS = 120
UPLOAD_VERIFY_LOCK_TIMEOUT_MS = 15000
UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS = 1000
UPLOAD_BATCH_LOCK_TIMEOUT_MS = 1000
UPLOAD_RECOVER_LOCK_TIMEOUT_MS = 200

_STATUS_TO_BATCH_COL = {
    "pending": "pending_count",
    "running": "running_count",
    "success": "success_count",
    "duplicate": "duplicate_count",
    "needs_review": "review_count",
    "failed": "failed_count",
    "interrupted": "interrupted_count",
}

_BATCH_SELECT_COLS = """
    batch_id, source_mode, source_label, status,
    expected_total, manifest_sealed,
    total_files, pending_count, running_count, success_count,
    duplicate_count, review_count, failed_count, interrupted_count,
    segment_size, note, created_at, updated_at, finished_at, cancel_requested
"""

_ITEM_SELECT_COLS = """
    item_id, batch_id, seq, relative_path, source_key, file_name, file_size, file_mtime_ms,
    file_fingerprint, file_sha256, rebind_required, report_kind, stage, status,
    error_message, last_error, last_error_at, attempt_history, review_data,
    target_table, target_record_ids, business_keys, retry_count,
    claim_version, lease_expires_at, started_at, finished_at, created_at, updated_at
"""


def compute_upload_batch_status(
    total_files,
    pending_count,
    running_count,
    success_count,
    duplicate_count,
    failed_count,
    interrupted_count,
    cancelled=False,
    review_count=0,
    expected_total=0,
    manifest_sealed=True,
):
    """嚴格依據真實檔案統計與清單封存狀態計算批次狀態：

    - 有任何 running → running
    - 清單未封存或尚有未註冊尾段（total < expected_total）或有 interrupted/pending → interrupted（或 cancelled）
    - 有任何 failed → partial_failed / failed（絕不可為 completed）
    - 有任何 needs_review（待核對／檢核異常）→ completed_with_warnings（不與完全成功混淆）
    - 僅全部封存且零失敗、零中斷、零待處理、零檢核異常才為 completed
    """
    total = max(0, int(total_files or 0))
    pending = max(0, int(pending_count or 0))
    running = max(0, int(running_count or 0))
    success = max(0, int(success_count or 0))
    duplicate = max(0, int(duplicate_count or 0))
    review = max(0, int(review_count or 0))
    failed = max(0, int(failed_count or 0))
    interrupted = max(0, int(interrupted_count or 0))
    expected = max(0, int(expected_total or 0))
    sealed = bool(manifest_sealed)
    missing_tail = (not sealed) or (expected > 0 and total < expected)
    accounted = success + duplicate + review + failed + interrupted
    unaccounted = total > 0 and accounted < total

    if running > 0:
        return "running"
    if cancelled:
        if not missing_tail and not unaccounted and failed == 0 and interrupted == 0 and pending == 0 and total > 0:
            return "completed_with_warnings" if review > 0 else "completed"
        return "cancelled"
    if missing_tail or interrupted > 0 or pending > 0 or unaccounted:
        return "interrupted"
    if failed > 0:
        return "partial_failed" if (success + duplicate + review) > 0 else "failed"
    if review > 0:
        return "completed_with_warnings"
    return "completed"


def _fmt_ts(v):
    """統一以 ISO 8601 帶時區（Asia/Taipei +08:00）傳輸，畫面與 Excel 再統一轉顯示。"""
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=datetime.timezone.utc)
        return v.astimezone(TZ_TAIPEI).isoformat(timespec="seconds")
    return str(v)


def _now_iso():
    return datetime.datetime.now(TZ_TAIPEI).isoformat(timespec="seconds")

def _fmt_upload_batch_row(r):
    total = int(r.get("total_files") or 0)
    expected = int(r.get("expected_total") or 0)
    sealed = bool(r.get("manifest_sealed", True))
    pending = int(r.get("pending_count") or 0)
    running = int(r.get("running_count") or 0)
    success = int(r.get("success_count") or 0)
    duplicate = int(r.get("duplicate_count") or 0)
    review = int(r.get("review_count") or 0)
    failed = int(r.get("failed_count") or 0)
    interrupted = int(r.get("interrupted_count") or 0)
    raw_status = str(r.get("status") or "interrupted")
    missing_tail = (not sealed) or (expected > 0 and total < expected)
    # 防呆校正：未封存、缺尾段、或有失敗／中斷／待處理／待核對時，絕不可顯示為 completed
    if raw_status == "completed" and (missing_tail or failed > 0 or interrupted > 0 or pending > 0 or running > 0 or review > 0):
        raw_status = compute_upload_batch_status(
            total, pending, running, success, duplicate, failed, interrupted,
            review_count=review, expected_total=expected, manifest_sealed=sealed,
        )
    done = success + duplicate + review + failed
    retryable = failed + interrupted + pending
    unregistered = max(0, expected - total) if expected > 0 else 0
    return {
        "batch_id": r["batch_id"],
        "source_mode": r.get("source_mode") or "remote_http",
        "source_label": r.get("source_label") or "",
        "status": raw_status,
        "expected_total": expected,
        "manifest_sealed": sealed,
        "unregistered_count": unregistered,
        "total_files": total,
        "pending_count": pending,
        "running_count": running,
        "success_count": success,
        "duplicate_count": duplicate,
        "review_count": review,
        "failed_count": failed,
        "interrupted_count": interrupted,
        "done_count": done,
        "retryable_count": retryable,
        "has_issues": bool(missing_tail or failed > 0 or interrupted > 0 or pending > 0 or review > 0),
        "segment_size": int(r.get("segment_size") or 200),
        "note": r.get("note") or "",
        "created_at": _fmt_ts(r.get("created_at")),
        "updated_at": _fmt_ts(r.get("updated_at")),
        "finished_at": _fmt_ts(r.get("finished_at")),
    }


def _fmt_upload_item_row(r):
    rids = r.get("target_record_ids")
    if not isinstance(rids, list):
        rids = []
    bkeys = r.get("business_keys")
    if not isinstance(bkeys, list):
        bkeys = []
    hist = r.get("attempt_history")
    if not isinstance(hist, list):
        hist = []
    rev = r.get("review_data")
    if rev is not None and not isinstance(rev, dict):
        rev = None
    return {
        "item_id": r["item_id"],
        "batch_id": r["batch_id"],
        "seq": int(r.get("seq") or 0),
        "relative_path": r.get("relative_path") or "",
        "source_key": r.get("source_key") or "",
        "file_name": r.get("file_name") or "",
        "file_size": int(r.get("file_size") or 0),
        "file_mtime_ms": int(r.get("file_mtime_ms") or 0),
        "file_fingerprint": r.get("file_fingerprint") or "",
        "file_sha256": r.get("file_sha256") or "",
        "rebind_required": bool(r.get("rebind_required", False)),
        "report_kind": r.get("report_kind") or "unknown",
        "stage": r.get("stage") or "queued",
        "status": r.get("status") or "pending",
        "error_message": r.get("error_message") or "",
        "last_error": r.get("last_error") or "",
        "last_error_at": _fmt_ts(r.get("last_error_at")),
        "attempt_history": hist,
        "review_data": rev,
        "target_table": r.get("target_table") or "",
        "target_record_ids": rids,
        "business_keys": bkeys,
        "retry_count": int(r.get("retry_count") or 0),
        "claim_version": int(r.get("claim_version") or 0),
        "lease_expires_at": _fmt_ts(r.get("lease_expires_at")),
        "started_at": _fmt_ts(r.get("started_at")),
        "finished_at": _fmt_ts(r.get("finished_at")),
        "created_at": _fmt_ts(r.get("created_at")),
        "updated_at": _fmt_ts(r.get("updated_at")),
    }


def _apply_batch_status_delta_cur(
    cur,
    ledger,
    batch_id,
    old_status,
    new_status,
    server_run_id="",
    keep_running=True,
    start_retry_round=False,
):
    """以單句原子增減更新 t_upload_batch 計數，徹底消除 10 萬列整批聚合與舊快照覆寫競態。"""
    deltas = {col: 0 for col in _STATUS_TO_BATCH_COL.values()}
    old_col = _STATUS_TO_BATCH_COL.get(old_status)
    new_col = _STATUS_TO_BATCH_COL.get(new_status)
    if old_col != new_col:
        if old_col:
            deltas[old_col] -= 1
        if new_col:
            deltas[new_col] += 1

    set_parts = [
        "pending_count = GREATEST(0, pending_count + %s)",
        "running_count = GREATEST(0, running_count + %s)",
        "success_count = GREATEST(0, success_count + %s)",
        "duplicate_count = GREATEST(0, duplicate_count + %s)",
        "review_count = GREATEST(0, review_count + %s)",
        "failed_count = GREATEST(0, failed_count + %s)",
        "interrupted_count = GREATEST(0, interrupted_count + %s)",
        "cancel_requested = CASE WHEN %s THEN FALSE ELSE cancel_requested END",
        "updated_at = now()",
    ]
    params = [
        deltas["pending_count"],
        deltas["running_count"],
        deltas["success_count"],
        deltas["duplicate_count"],
        deltas["review_count"],
        deltas["failed_count"],
        deltas["interrupted_count"],
        bool(start_retry_round),
    ]
    if server_run_id:
        set_parts.append("server_run_id = %s")
        params.append(str(server_run_id)[:80])
    if new_status == "running":
        set_parts.append("status = 'running'")
        set_parts.append("finished_at = NULL")
    elif keep_running:
        set_parts.append("status = CASE WHEN GREATEST(0, running_count + %s) > 0 THEN 'running' ELSE status END")
        params.append(deltas["running_count"])

    params.extend([ledger, batch_id])
    cur.execute(
        f"""
        UPDATE t_upload_batch
        SET {", ".join(set_parts)}
        WHERE ledger_code = %s AND batch_id = %s
        RETURNING {_BATCH_SELECT_COLS}
        """,
        params,
    )
    row = cur.fetchone()
    if not row:
        return None
    # 取消後仍在途的工作全部收斂（running=0）時，只結算一次並清除取消旗標（重試期間維持增量統計）
    if keep_running and new_status != "running" and row.get("cancel_requested") and int(row.get("running_count") or 0) == 0:
        return _recompute_upload_batch_stats_cur(
            cur, ledger, batch_id, mark_cancelled=False, keep_running=False
        )
    return _fmt_upload_batch_row(row)

def _recompute_upload_batch_stats_cur(cur, ledger, batch_id, mark_cancelled=False, keep_running=False, clear_cancel=False, skip_locked=False):
    """對帳校正 t_upload_batch 統計與最終狀態（僅於結算、封存、取消或恢復時加批次 FOR UPDATE 執行）。"""
    lock_sql = "FOR UPDATE SKIP LOCKED" if skip_locked else "FOR UPDATE"
    cur.execute(
        f"""
        SELECT expected_total, manifest_sealed, cancel_requested
        FROM t_upload_batch
        WHERE ledger_code = %s AND batch_id = %s
        {lock_sql}
        """,
        (ledger, batch_id),
    )
    meta = cur.fetchone()
    if not meta:
        return None
    expected = int(meta.get("expected_total") or 0)
    sealed = bool(meta.get("manifest_sealed", False))
    cancel_flag = bool(meta.get("cancel_requested", False)) or bool(mark_cancelled)

    cur.execute(
        """
        SELECT
            COUNT(*) AS total_files,
            COUNT(*) FILTER (WHERE status = 'pending') AS pending_count,
            COUNT(*) FILTER (WHERE status = 'running') AS running_count,
            COUNT(*) FILTER (WHERE status = 'success') AS success_count,
            COUNT(*) FILTER (WHERE status = 'duplicate') AS duplicate_count,
            COUNT(*) FILTER (WHERE status = 'needs_review') AS review_count,
            COUNT(*) FILTER (WHERE status = 'failed') AS failed_count,
            COUNT(*) FILTER (WHERE status = 'interrupted') AS interrupted_count
        FROM t_upload_batch_item
        WHERE ledger_code = %s AND batch_id = %s
        """,
        (ledger, batch_id),
    )
    agg = cur.fetchone() or {}
    total = int(agg.get("total_files") or 0)
    pending = int(agg.get("pending_count") or 0)
    running = int(agg.get("running_count") or 0)
    success = int(agg.get("success_count") or 0)
    duplicate = int(agg.get("duplicate_count") or 0)
    review = int(agg.get("review_count") or 0)
    failed = int(agg.get("failed_count") or 0)
    interrupted = int(agg.get("interrupted_count") or 0)

    if running > 0:
        status = "running"
    elif not cancel_flag and keep_running and pending > 0:
        status = "running"
    else:
        status = compute_upload_batch_status(
            total, pending, running, success, duplicate, failed, interrupted,
            cancelled=cancel_flag, review_count=review,
            expected_total=expected, manifest_sealed=sealed,
        )
    finished = status in (
        "completed", "completed_with_warnings", "partial_failed",
        "failed", "interrupted", "cancelled",
    )
    next_cancel_flag = False if clear_cancel else cancel_flag
    cur.execute(
        f"""
        UPDATE t_upload_batch
        SET status = %s,
            total_files = %s,
            pending_count = %s,
            running_count = %s,
            success_count = %s,
            duplicate_count = %s,
            review_count = %s,
            failed_count = %s,
            interrupted_count = %s,
            cancel_requested = %s,
            updated_at = now(),
            finished_at = CASE WHEN %s THEN COALESCE(finished_at, now()) ELSE NULL END
        WHERE ledger_code = %s AND batch_id = %s
        RETURNING {_BATCH_SELECT_COLS}
        """,
        (
            status, total, pending, running, success, duplicate, review, failed, interrupted,
            next_cancel_flag, finished, ledger, batch_id,
        ),
    )
    row = cur.fetchone()
    return _fmt_upload_batch_row(row) if row else None

def _resolve_pending_commit_watches(ledger):
    """逐筆有界嘗試解決提交不明 watch；仍未確認者保留 watch 且不可被自動回收為可重試。"""
    try:
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT batch_id, item_id FROM t_upload_commit_watch WHERE ledger_code = %s ORDER BY created_at ASC",
                    (ledger,),
                )
                rows = list(cur.fetchall() or [])
        for r in rows:
            resolve_upload_commit_watch(
                ledger, r.get("batch_id") or "", r.get("item_id") or "",
                timeout_ms=UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS,
            )
    except Exception:
        pass


def _recover_stale_upload_batches_full(ledger, current_run_id):
    """安全回收殘留與過期項目：

    1. 確認原行程（server_run_id <> current_run_id）之 session 諮詢鎖可非阻塞取得（原行程已死）後，
       才將其殘留的 running 批次與 pending/running 明細轉為 interrupted；若原行程仍存活，絕不中斷其批次；
    2. 任何行程中租約已到期（lease_expires_at <= now()）或無租約逾時的 running 明細轉為 interrupted；
    3. 同一行程已封存、無 pending/running 明細且無未決 watch 但批次仍 running 者，走獨立結算路徑：
       取得批次列鎖（SKIP LOCKED，不等待）後重查條件仍成立才重算，忙碌時回報 busy 供查詢端標待核對。
    保留原始 last_error、last_error_at 與 attempt_history。
    """
    run_id = str(current_run_id or "").strip()
    if not run_id:
        return {"recovered": 0, "busy": set()}
    _resolve_pending_commit_watches(ledger)

    def _run():
        pool = get_pool()
        recovered_batches = set()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                alive_cache: dict[str, bool] = {}

                def _run_alive(target_rid: str) -> bool:
                    key = str(target_rid or "").strip()
                    if key not in alive_cache:
                        alive_cache[key] = is_server_run_alive(cur, ledger, key, current_run_id=run_id)
                    return alive_cache[key]

                # 1) 查出不同 run 殘留 running 批次（僅回收原行程已無鎖存活且無任何有效未過期租約之批次）
                cur.execute(
                    """
                    SELECT batch_id, COALESCE(server_run_id, '') AS server_run_id
                    FROM t_upload_batch
                    WHERE ledger_code = %s
                      AND status = 'running'
                      AND COALESCE(server_run_id, '') <> %s
                      AND NOT EXISTS (
                          SELECT 1 FROM t_upload_batch_item i_live
                          WHERE i_live.ledger_code = t_upload_batch.ledger_code
                            AND i_live.batch_id = t_upload_batch.batch_id
                            AND i_live.status = 'running'
                            AND i_live.lease_expires_at IS NOT NULL
                            AND i_live.lease_expires_at > now()
                      )
                      AND EXISTS (
                          SELECT 1 FROM t_upload_batch_item i
                          WHERE i.ledger_code = t_upload_batch.ledger_code
                            AND i.batch_id = t_upload_batch.batch_id
                            AND i.status IN ('running', 'pending')
                            AND (i.status = 'pending' OR NOT EXISTS (
                                SELECT 1 FROM t_upload_commit_watch w
                                WHERE w.ledger_code = i.ledger_code AND w.batch_id = i.batch_id AND w.item_id = i.item_id
                            ))
                      )
                    """,
                    (ledger, run_id),
                )
                stale_batch_ids = set()
                for r in cur.fetchall() or []:
                    bid = r.get("batch_id")
                    if bid and not _run_alive(r.get("server_run_id") or ""):
                        stale_batch_ids.add(bid)

                # 1b) 舊 run（已死）中明細已全部終結且無未決 watch，但批次仍 running（回應／finalize 之間中斷）亦納入結算校正
                cur.execute(
                    """
                    SELECT b.batch_id, COALESCE(b.server_run_id, '') AS server_run_id
                    FROM t_upload_batch b
                    WHERE b.ledger_code = %s
                      AND b.status = 'running'
                      AND COALESCE(b.server_run_id, '') <> %s
                      AND NOT EXISTS (
                          SELECT 1 FROM t_upload_batch_item i
                          WHERE i.ledger_code = b.ledger_code AND i.batch_id = b.batch_id
                            AND (
                                i.status IN ('running', 'pending')
                                OR EXISTS (
                                    SELECT 1 FROM t_upload_commit_watch w
                                    WHERE w.ledger_code = i.ledger_code AND w.batch_id = i.batch_id AND w.item_id = i.item_id
                                )
                            )
                      )
                    """,
                    (ledger, run_id),
                )
                for r in cur.fetchall() or []:
                    bid = r.get("batch_id")
                    if bid and not _run_alive(r.get("server_run_id") or ""):
                        stale_batch_ids.add(bid)
                # 1c) 同一行程（server_run_id = current_run_id）已封存、無 running/pending 明細且無未決 watch 但仍 running
                #     → 放入獨立的待結算集合，不進入舊行程的 interrupted 更新；取批次鎖後重查條件仍成立才重算
                resettle_batch_ids = set()
                cur.execute(
                    """
                    SELECT b.batch_id
                    FROM t_upload_batch b
                    WHERE b.ledger_code = %s
                      AND b.status = 'running'
                      AND COALESCE(b.server_run_id, '') = %s
                      AND b.manifest_sealed = TRUE
                      AND COALESCE(b.pending_count, 0) = 0
                      AND COALESCE(b.running_count, 0) = 0
                      AND NOT EXISTS (
                          SELECT 1 FROM t_upload_commit_watch w
                          WHERE w.ledger_code = b.ledger_code AND w.batch_id = b.batch_id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM t_upload_batch_item i
                          WHERE i.ledger_code = b.ledger_code AND i.batch_id = b.batch_id
                            AND i.status IN ('running', 'pending')
                      )
                    """,
                    (ledger, run_id),
                )
                for r in cur.fetchall() or []:
                    if r.get("batch_id"):
                        resettle_batch_ids.add(r["batch_id"])

                # 2) 查出租約到期的孤兒 running 明細（含存活行程中實際租約逾時之單項，或舊資料無租約且逾 10 分鐘）
                cur.execute(
                    """
                    SELECT DISTINCT batch_id
                    FROM t_upload_batch_item
                    WHERE ledger_code = %s
                      AND status = 'running'
                      AND NOT EXISTS (
                          SELECT 1 FROM t_upload_commit_watch w
                          WHERE w.ledger_code = t_upload_batch_item.ledger_code
                            AND w.batch_id = t_upload_batch_item.batch_id
                            AND w.item_id = t_upload_batch_item.item_id
                      )
                      AND (
                          (lease_expires_at IS NOT NULL AND lease_expires_at <= now())
                          OR (lease_expires_at IS NULL AND COALESCE(started_at, updated_at) < now() - interval '10 minutes')
                      )
                    """,
                    (ledger,),
                )
                expired_lease_bids = {r["batch_id"] for r in cur.fetchall() if r.get("batch_id")}

                # 讀取發現結果後即結束此交易，逐批以獨立短交易取鎖處理，避免單批列鎖拖住整個查詢
                discovered = {
                    "stale": set(stale_batch_ids) - set(resettle_batch_ids),
                    "expired": set(expired_lease_bids) - set(stale_batch_ids) - set(resettle_batch_ids),
                    "resettle": set(resettle_batch_ids),
                }
            conn.rollback()
        recovered_batches = set()
        busy_batches = set()
        for bid in sorted(discovered["stale"]):
            state = _recover_interrupt_items_batch(ledger, bid, stale=True, current_run_id=run_id)
            if state == "done":
                recovered_batches.add(bid)
            elif state == "busy":
                busy_batches.add(bid)
        for bid in sorted(discovered["expired"]):
            state = _recover_interrupt_items_batch(ledger, bid, stale=False, current_run_id=run_id)
            if state == "done":
                recovered_batches.add(bid)
            elif state == "busy":
                busy_batches.add(bid)
        for bid in sorted(discovered["resettle"]):
            state = _resettle_upload_batch_bounded(ledger, bid)
            if state == "done":
                recovered_batches.add(bid)
            elif state == "busy":
                busy_batches.add(bid)
        return {"recovered": len(recovered_batches), "busy": busy_batches}

    out = _retry_on_deadlock(_run)
    return out


def _recover_interrupt_items_batch(ledger, bid, stale=True, current_run_id=""):
    """舊行程（確認已死）或租約到期批次：有界取鎖（statement lock_timeout）中斷殘留明細並重算。

    回傳 "done"、"busy"（鎖未取得，整筆交易回滾）或 "skip"。
    """
    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            try:
                with conn.cursor() as cur:
                    _assert_single_ledger_write(cur, ledger)
                    cur.execute(f"SET LOCAL lock_timeout = '{int(UPLOAD_RECOVER_LOCK_TIMEOUT_MS)}ms'")
                    cur.execute(
                        """
                        SELECT COALESCE(server_run_id, '') AS server_run_id
                        FROM t_upload_batch
                        WHERE ledger_code = %s AND batch_id = %s
                        FOR UPDATE
                        """,
                        (ledger, bid),
                    )
                    brow = cur.fetchone()
                    if not brow:
                        conn.rollback()
                        return "skip"
                    owner_run_id = str(brow.get("server_run_id") or "").strip()
                    owner_alive = is_server_run_alive(cur, ledger, owner_run_id, current_run_id=current_run_id)
                    cur.execute(
                        """
                        SELECT 1 AS ok
                        FROM t_upload_batch_item
                        WHERE ledger_code = %s
                          AND batch_id = %s
                          AND status = 'running'
                          AND lease_expires_at IS NOT NULL
                          AND lease_expires_at > now()
                        LIMIT 1
                        """,
                        (ledger, bid),
                    )
                    has_active_lease = cur.fetchone() is not None
                    if stale:
                        if owner_alive or has_active_lease:
                            conn.rollback()
                            return "skip"
                        cur.execute(
                            """
                            UPDATE t_upload_batch_item
                            SET status = 'interrupted',
                                lease_expires_at = NULL,
                                error_message = CASE
                                    WHEN COALESCE(error_message, '') = ''
                                    THEN '服務重啟或異常中斷，尚未完成，可恢復重試'
                                    ELSE error_message
                                END,
                                last_error = CASE
                                    WHEN COALESCE(error_message, '') <> '' THEN error_message
                                    ELSE COALESCE(NULLIF(last_error, ''), '服務重啟或異常中斷，可恢復重試')
                                END,
                                last_error_at = now(),
                                updated_at = now()
                            WHERE ledger_code = %s
                              AND batch_id = %s
                              AND status IN ('running', 'pending')
                              AND (status = 'pending' OR NOT EXISTS (
                                  SELECT 1 FROM t_upload_commit_watch w
                                  WHERE w.ledger_code = t_upload_batch_item.ledger_code
                                    AND w.batch_id = t_upload_batch_item.batch_id
                                    AND w.item_id = t_upload_batch_item.item_id
                              ))
                            """,
                            (ledger, bid),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE t_upload_batch_item
                            SET status = 'interrupted',
                                lease_expires_at = NULL,
                                error_message = CASE
                                    WHEN COALESCE(error_message, '') = ''
                                    THEN '工作租約逾時已自動回收，可恢復重試'
                                    ELSE error_message
                                END,
                                last_error = CASE
                                    WHEN COALESCE(error_message, '') <> '' THEN error_message
                                    ELSE COALESCE(NULLIF(last_error, ''), '工作租約逾時已自動回收，可恢復重試')
                                END,
                                last_error_at = now(),
                                updated_at = now()
                            WHERE ledger_code = %s
                              AND batch_id = %s
                              AND status = 'running'
                              AND NOT EXISTS (
                                  SELECT 1 FROM t_upload_commit_watch w
                                  WHERE w.ledger_code = t_upload_batch_item.ledger_code
                                    AND w.batch_id = t_upload_batch_item.batch_id
                                    AND w.item_id = t_upload_batch_item.item_id
                              )
                              AND (
                                  (lease_expires_at IS NOT NULL AND lease_expires_at <= now())
                                  OR (lease_expires_at IS NULL AND COALESCE(started_at, updated_at) < now() - interval '10 minutes')
                              )
                            """,
                            (ledger, bid),
                        )
                    batch = _recompute_upload_batch_stats_cur(
                        cur, ledger, bid, mark_cancelled=False,
                        keep_running=bool((not stale) and (owner_alive or has_active_lease)),
                    )
                conn.commit()
                return "done" if batch is not None else "skip"
            except psycopg.errors.LockNotAvailable:
                conn.rollback()
                return "busy"
            except Exception:
                conn.rollback()
                raise

    return _retry_on_deadlock(_run)


def _resettle_upload_batch_bounded(ledger, bid):
    """同一行程待結算批次：SKIP LOCKED 取批次列鎖，鎖內重查條件仍成立才重算；不修改任何明細列。

    回傳 "done"、"busy"（批次列鎖被占用，立即跳過不等待）或 "skip"（條件已不成立）。
    """
    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    """
                    SELECT batch_id FROM t_upload_batch
                    WHERE ledger_code = %s AND batch_id = %s
                    FOR UPDATE SKIP LOCKED
                    """,
                    (ledger, bid),
                )
                if not cur.fetchone():
                    conn.rollback()
                    return "busy"
                cur.execute(
                    """
                    SELECT 1 AS ok
                    FROM t_upload_batch b
                    WHERE b.ledger_code = %s
                      AND b.batch_id = %s
                      AND b.status = 'running'
                      AND b.manifest_sealed = TRUE
                      AND COALESCE(b.pending_count, 0) = 0
                      AND COALESCE(b.running_count, 0) = 0
                      AND NOT EXISTS (
                          SELECT 1 FROM t_upload_commit_watch w
                          WHERE w.ledger_code = b.ledger_code AND w.batch_id = b.batch_id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM t_upload_batch_item i
                          WHERE i.ledger_code = b.ledger_code AND i.batch_id = b.batch_id
                            AND i.status IN ('running', 'pending')
                      )
                    """,
                    (ledger, bid),
                )
                if not cur.fetchone():
                    conn.rollback()
                    return "skip"
                batch = _recompute_upload_batch_stats_cur(
                    cur, ledger, bid, mark_cancelled=False, keep_running=False
                )
                if batch is None:
                    conn.rollback()
                    return "skip"
            conn.commit()
            return "done"

    return _retry_on_deadlock(_run)


def recover_stale_upload_batches(ledger, current_run_id):
    """安全回收殘留與過期項目（回傳回收批次数；同行程待結算批次以獨立有界路徑處理）。"""
    out = _recover_stale_upload_batches_full(ledger, current_run_id)
    return int((out or {}).get("recovered") or 0)

def create_upload_batch(
    ledger,
    source_mode="remote_http",
    source_label="",
    segment_size=200,
    server_run_id="",
    note="",
    expected_total=0,
    manifest_sealed=False,
):
    mode = str(source_mode or "remote_http").strip()
    if mode not in UPLOAD_SOURCE_MODES:
        mode = "remote_http"
    seg_size = max(1, min(1000, int(segment_size or 200)))
    exp_tot = max(0, int(expected_total or 0))
    sealed = bool(manifest_sealed)
    run_id = str(server_run_id or "").strip()
    if run_id:
        _maybe_heal_server_run_lock(ledger, run_id)
    bid = "ub_" + secrets.token_hex(8)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                f"""
                INSERT INTO t_upload_batch (
                    batch_id, ledger_code, source_mode, source_label, status,
                    expected_total, manifest_sealed, segment_size, server_run_id, note
                )
                VALUES (%s, %s, %s, %s, 'running', %s, %s, %s, %s, %s)
                RETURNING {_BATCH_SELECT_COLS}
                """,
                (
                    bid, ledger, mode, str(source_label or "")[:200],
                    exp_tot, sealed, seg_size, str(server_run_id or "")[:80], str(note or "")[:300],
                ),
            )
            row = cur.fetchone()
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return _fmt_upload_batch_row(row)


def seal_upload_batch_manifest(ledger, batch_id, expected_total=None):
    """封存批次清單（鎖批次列並核對實際註冊數；未達預期總數拒絕封存，未封存絕不可標記 completed）。"""
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")

    def _run():
        remaining = _resolve_batch_commit_watches(ledger, bid)
        if remaining:
            raise ValueError("批次尚有提交結果待核對，暫不可封存；請待核對確認完成後再補封存")
        try:
            pool = get_pool()
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    _assert_single_ledger_write(cur, ledger)
                    cur.execute(f"SET LOCAL lock_timeout = '{int(UPLOAD_BATCH_LOCK_TIMEOUT_MS)}ms'")
                    cur.execute(
                        "SELECT expected_total, manifest_sealed FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s FOR UPDATE",
                        (ledger, bid),
                    )
                    meta = cur.fetchone()
                    if not meta:
                        raise LookupError("找不到指定的上傳批次")
                    cur.execute(
                        "SELECT COUNT(*) AS c FROM t_upload_batch_item WHERE ledger_code = %s AND batch_id = %s",
                        (ledger, bid),
                    )
                    total_now = int((cur.fetchone() or {}).get("c") or 0)
                    exp_now = int(meta.get("expected_total") or 0)
                    target_exp = exp_now
                    if expected_total is not None:
                        target_exp = max(exp_now, max(0, int(expected_total)))
                    if target_exp > 0 and total_now < target_exp:
                        raise ValueError(
                            f"批次尚未完整註冊（已註冊 {total_now}／預期 {target_exp}），拒絕封存；請重新選取來源核對補列缺漏"
                        )
                    cur.execute(
                        """
                        UPDATE t_upload_batch
                        SET manifest_sealed = TRUE,
                            expected_total = GREATEST(expected_total, %s),
                            updated_at = now()
                        WHERE ledger_code = %s AND batch_id = %s
                        """,
                        (total_now if expected_total is None else target_exp, ledger, bid),
                    )
                    if cur.rowcount != 1:
                        raise LookupError("找不到指定的上傳批次")
                    batch = _recompute_upload_batch_stats_cur(cur, ledger, bid, keep_running=True)
                    _assert_single_ledger_write(cur, ledger)
                conn.commit()
            return batch
        except psycopg.errors.LockNotAvailable:
            raise ValueError("批次正由其他交易處理中，暫時無法封存；請稍後重新補封存")

    return _retry_on_deadlock(_run)


def register_rebind_batch_items(ledger, batch_id, items, expected_total=None, seal_when_full=True, server_run_id=""):
    """重新核對補列：同一資料庫交易內鎖批次列、重查剩餘名額、扣除既有路徑後插入並按完整度封存。

    - 第二個過時請求會看到已封存／名額已滿而拒絕（要求重新核對），絕不超收；
    - 若已註冊數已達預期但未封存，允許只補封存、不重傳內容；
    - items 可為待處理新候選或掃描失敗（status=failed, stage=scanning）候選。
    """
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")
    prepared = []
    seen = set()
    for it in (items or []):
        rel = str(it.get("relative_path") or "").strip()
        fname = str(it.get("file_name") or "").strip() or os.path.basename(rel)
        if not rel or rel in seen:
            continue
        seen.add(rel)
        iid = str(it.get("item_id") or "").strip() or ("ui_" + secrets.token_hex(8))
        fsize = max(0, int(it.get("file_size") or 0))
        fmtime = max(0, int(it.get("file_mtime_ms") or 0))
        fp = str(it.get("file_fingerprint") or f"{fsize}:{fmtime}")[:128]
        fsha = str(it.get("file_sha256") or "")[:80]
        rkind = str(it.get("report_kind") or "unknown")[:32]
        req_status = str(it.get("status") or "pending")
        init_stage = str(it.get("stage") or "").strip()
        if req_status == "failed":
            init_status = "failed"
            init_stage = init_stage or "scanning"
        else:
            init_status = "pending"
            init_stage = init_stage or "queued"
        init_stage = init_stage[:32]
        init_err = str(it.get("error_message") or "")[:300]
        last_err = init_err if init_status == "failed" else ""
        hist = (
            [{"attempt": 0, "status": init_status, "stage": init_stage, "error": init_err, "at": _now_iso()}]
            if init_err else []
        )
        prepared.append((
            iid, bid, ledger, rel, str(it.get("source_key") or "")[:200], fname, fsize, fmtime, fp, fsha, rkind,
            init_stage, init_status, init_err, last_err, json.dumps(hist, ensure_ascii=False),
        ))
    requested = [row[3] for row in prepared]

    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    "SELECT expected_total, manifest_sealed, total_files FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s FOR UPDATE",
                    (ledger, bid),
                )
                meta = cur.fetchone()
                if not meta:
                    raise LookupError("找不到指定的上傳批次")
                sealed = bool(meta.get("manifest_sealed", False))
                exp = int(meta.get("expected_total") or 0)
                if expected_total is not None and int(expected_total or 0) > exp:
                    exp = int(expected_total or 0)
                existing_before = {}
                if requested:
                    for i in range(0, len(requested), 5000):
                        part = requested[i:i + 5000]
                        cur.execute(
                            "SELECT item_id, relative_path, status FROM t_upload_batch_item WHERE ledger_code = %s AND batch_id = %s AND relative_path = ANY(%s)",
                            (ledger, bid, part),
                        )
                        for r in cur.fetchall() or []:
                            existing_before[r["relative_path"]] = r
                total_now = int(meta.get("total_files") or 0)
                new_prepared = [row for row in prepared if row[3] not in existing_before]
                inserted_rows = []
                if new_prepared:
                    if sealed:
                        raise ValueError("批次清單已封存，拒絕再補列新路徑；請重新核對來源")
                    remaining = max(0, exp - total_now) if exp > 0 else None
                    if exp > 0 and len(new_prepared) > remaining:
                        raise ValueError(
                            f"本次最多可補列 {remaining} 檔（預期 {exp}／已註冊 {total_now}），請重新核對要補列的路徑"
                        )
                    for i in range(0, len(new_prepared), 500):
                        chunk = new_prepared[i:i + 500]
                        placeholders = ", ".join(
                            ["(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)"] * len(chunk)
                        )
                        flat_params = [val for row in chunk for val in row]
                        cur.execute(
                            f"""
                            INSERT INTO t_upload_batch_item (
                                item_id, batch_id, ledger_code, relative_path, source_key, file_name,
                                file_size, file_mtime_ms, file_fingerprint, file_sha256, report_kind,
                                stage, status, error_message, last_error, attempt_history
                            )
                            VALUES {placeholders}
                            ON CONFLICT (batch_id, relative_path) DO NOTHING
                            RETURNING item_id, relative_path, status
                            """,
                            flat_params,
                        )
                        inserted_rows.extend(cur.fetchall() or [])
                total_after = total_now + len(inserted_rows)
                if exp > 0 and seal_when_full and total_after >= exp and not sealed:
                    cur.execute(
                        """
                        UPDATE t_upload_batch
                        SET manifest_sealed = TRUE,
                            expected_total = GREATEST(expected_total, %s),
                            updated_at = now()
                        WHERE ledger_code = %s AND batch_id = %s
                        """,
                        (total_after, ledger, bid),
                    )
                elif exp > 0 and exp != int(meta.get("expected_total") or 0):
                    cur.execute(
                        "UPDATE t_upload_batch SET expected_total = %s, updated_at = now() WHERE ledger_code = %s AND batch_id = %s",
                        (exp, ledger, bid),
                    )
                inserted_by_rel = {r["relative_path"]: r for r in inserted_rows}
                registered = []
                for row in prepared:
                    rel = row[3]
                    r = inserted_by_rel.get(rel) or existing_before.get(rel)
                    if r:
                        registered.append({
                            "item_id": r["item_id"],
                            "relative_path": r["relative_path"],
                            "status": r["status"],
                        })
                if server_run_id:
                    cur.execute(
                        "UPDATE t_upload_batch SET server_run_id = %s WHERE ledger_code = %s AND batch_id = %s",
                        (str(server_run_id)[:80], ledger, bid),
                    )
                batch = _recompute_upload_batch_stats_cur(cur, ledger, bid, keep_running=True)
                _assert_single_ledger_write(cur, ledger)
            conn.commit()
        return {"batch": batch, "registered": registered, "inserted_count": len(inserted_rows)}

    return _retry_on_deadlock(_run)


def register_upload_batch_items(ledger, batch_id, items, server_run_id="", allow_non_pending_internal=False):
    """分段多列批次註冊檔案明細（每 500 筆單句多值 INSERT ... ON CONFLICT DO NOTHING RETURNING）：

    - 鎖住批次確認封存與容量，只有可能超額、已封存或插入衝突時才查既有路徑；
    - 衝突回查僅一次 ANY(%s) 查詢；
    - 嚴格限制僅允許 'pending' 或伺服器掃描檢核產生的 'failed'（禁止用戶端自宣 success/duplicate）。
    """
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")
    if not items:
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT {_BATCH_SELECT_COLS} FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                    (ledger, bid),
                )
                row = cur.fetchone()
                if not row:
                    raise LookupError("找不到指定的上傳批次")
        return {"batch": _fmt_upload_batch_row(row), "registered": [], "inserted_count": 0}

    prepared = []
    seen_rels = set()
    for it in items:
        rel = str(it.get("relative_path") or "").strip()
        fname = str(it.get("file_name") or "").strip() or os.path.basename(rel)
        if not rel or rel in seen_rels:
            continue
        seen_rels.add(rel)
        iid = str(it.get("item_id") or "").strip() or ("ui_" + secrets.token_hex(8))
        src_key = str(it.get("source_key") or "")[:200]
        fsize = max(0, int(it.get("file_size") or 0))
        fmtime = max(0, int(it.get("file_mtime_ms") or 0))
        fp = str(it.get("file_fingerprint") or f"{fsize}:{fmtime}")[:128]
        fsha = str(it.get("file_sha256") or "")[:80]
        rkind = str(it.get("report_kind") or "unknown")[:32]
        req_status = str(it.get("status") or "pending")
        init_stage = str(it.get("stage") or "").strip()
        if allow_non_pending_internal and req_status in UPLOAD_ITEM_STATUSES:
            init_status = req_status
        elif req_status in UPLOAD_REGISTER_ALLOWED_STATUSES:
            init_status = req_status
        else:
            # 嚴禁用戶端於註冊階段自行宣告 success / duplicate / running
            init_status = "pending"
        if init_status == "failed":
            if not init_stage:
                init_stage = "scanning"
        elif not init_stage:
            init_stage = "queued"
        init_stage = init_stage[:32]
        init_err = str(it.get("error_message") or "")[:300]
        last_err = init_err if init_status == "failed" else ""
        hist = (
            [{"attempt": 0, "status": init_status, "stage": init_stage, "error": init_err, "at": _now_iso()}]
            if init_err else []
        )
        prepared.append((
            iid, bid, ledger, rel, src_key, fname, fsize, fmtime, fp, fsha, rkind,
            init_stage, init_status, init_err, last_err, json.dumps(hist, ensure_ascii=False),
        ))

    if not prepared:
        return register_upload_batch_items(ledger, bid, [], server_run_id=server_run_id)

    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    f"SELECT {_BATCH_SELECT_COLS} FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s FOR UPDATE",
                    (ledger, bid),
                )
                bmeta = cur.fetchone()
                if not bmeta:
                    raise LookupError("找不到指定的上傳批次")
                # 一般新段落直接交給唯一索引去重，避免每段先掃一次持續增長的清單。
                # 已封存／剩餘容量不足時仍須先辨識冪等重送，再決定是否拒絕。
                capacity = int(bmeta["expected_total"] or 0)
                remaining = max(0, capacity - int(bmeta["total_files"] or 0))
                existing_before = {}
                new_prepared = prepared
                if bmeta["manifest_sealed"] or (capacity > 0 and len(prepared) > remaining):
                    requested = [row[3] for row in prepared]
                    for i in range(0, len(requested), 5000):
                        part = requested[i:i + 5000]
                        cur.execute(
                            """
                            SELECT item_id, relative_path, status
                            FROM t_upload_batch_item
                            WHERE ledger_code = %s AND batch_id = %s AND relative_path = ANY(%s)
                            """,
                            (ledger, bid, part),
                        )
                        for ex in cur.fetchall() or []:
                            existing_before[ex["relative_path"]] = ex
                    new_prepared = [row for row in prepared if row[3] not in existing_before]
                inserted_rows = []
                if new_prepared:
                    if bool(bmeta.get("manifest_sealed", False)):
                        raise ValueError("批次清單已封存，拒絕新增未登錄路徑；請重新核對來源")
                    if capacity > 0 and len(new_prepared) > remaining:
                        raise ValueError(
                            f"本次最多可新增 {remaining} 檔（預期 {capacity}／已註冊 {bmeta['total_files']}），拒絕超額登記；請重新核對來源"
                        )
                    for i in range(0, len(new_prepared), 500):
                        chunk = new_prepared[i:i + 500]
                        placeholders = ", ".join(
                            ["(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)"] * len(chunk)
                        )
                        flat_params = [val for row in chunk for val in row]
                        cur.execute(
                            f"""
                            INSERT INTO t_upload_batch_item (
                                item_id, batch_id, ledger_code, relative_path, source_key, file_name,
                                file_size, file_mtime_ms, file_fingerprint, file_sha256, report_kind,
                                stage, status, error_message, last_error, attempt_history
                            )
                            VALUES {placeholders}
                            ON CONFLICT (batch_id, relative_path) DO NOTHING
                            RETURNING item_id, relative_path, status
                            """,
                            flat_params,
                        )
                        inserted_rows.extend(cur.fetchall() or [])
                inserted_by_rel = {r["relative_path"]: r for r in inserted_rows}
                inserted_count = len(inserted_rows)
                # 僅回查 ON CONFLICT 略過的既有路徑（保持冪等）
                missing_rels = [row[3] for row in new_prepared if row[3] not in inserted_by_rel]
                if missing_rels:
                    for i in range(0, len(missing_rels), 5000):
                        part = missing_rels[i:i + 5000]
                        cur.execute(
                            """
                            SELECT item_id, relative_path, status
                            FROM t_upload_batch_item
                            WHERE ledger_code = %s AND batch_id = %s AND relative_path = ANY(%s)
                            """,
                            (ledger, bid, part),
                        )
                        for ex in cur.fetchall() or []:
                            existing_before[ex["relative_path"]] = ex

                registered = []
                for row in prepared:
                    rel = row[2 + 1]
                    hit = inserted_by_rel.get(rel) or existing_before.get(rel)
                    if hit:
                        registered.append({
                            "item_id": hit["item_id"],
                            "relative_path": hit["relative_path"],
                            "status": hit["status"],
                        })

                if inserted_count:
                    inc_counts = {col: 0 for col in _STATUS_TO_BATCH_COL.values()}
                    for r in inserted_rows:
                        col = _STATUS_TO_BATCH_COL.get(r["status"])
                        if col:
                            inc_counts[col] += 1
                    set_sql = """
                        total_files = total_files + %s,
                        pending_count = pending_count + %s,
                        running_count = running_count + %s,
                        success_count = success_count + %s,
                        duplicate_count = duplicate_count + %s,
                        review_count = review_count + %s,
                        failed_count = failed_count + %s,
                        interrupted_count = interrupted_count + %s,
                        updated_at = now()
                    """
                    upd_params = [
                        inserted_count,
                        inc_counts["pending_count"],
                        inc_counts["running_count"],
                        inc_counts["success_count"],
                        inc_counts["duplicate_count"],
                        inc_counts["review_count"],
                        inc_counts["failed_count"],
                        inc_counts["interrupted_count"],
                    ]
                    if server_run_id:
                        set_sql += ", server_run_id = %s"
                        upd_params.append(str(server_run_id)[:80])
                    upd_params.extend([ledger, bid])
                    cur.execute(
                        f"""
                        UPDATE t_upload_batch
                        SET {set_sql}
                        WHERE ledger_code = %s AND batch_id = %s
                        RETURNING {_BATCH_SELECT_COLS}
                        """,
                        upd_params,
                    )
                    brow = cur.fetchone()
                    if not brow:
                        raise LookupError("找不到指定的上傳批次")
                elif server_run_id and str(bmeta.get("server_run_id") or "") != str(server_run_id)[:80]:
                    cur.execute(
                        f"""
                        UPDATE t_upload_batch
                        SET server_run_id = %s, updated_at = now()
                        WHERE ledger_code = %s AND batch_id = %s
                        RETURNING {_BATCH_SELECT_COLS}
                        """,
                        (str(server_run_id)[:80], ledger, bid),
                    )
                    brow = cur.fetchone() or bmeta
                else:
                    brow = bmeta
            conn.commit()
        return {"batch": _fmt_upload_batch_row(brow), "registered": registered, "inserted_count": inserted_count}

    return _retry_on_deadlock(_run)

def mark_upload_items_rebind_required(ledger, batch_id, item_ids):
    """由伺服器於進入來源重綁／補列時持久標記，之後不得靠用戶端省略 rebind_id／token 繞過摘要核對。"""
    ids = list(dict.fromkeys(str(x).strip() for x in (item_ids or []) if str(x or "").strip()))
    if not ids:
        return 0

    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    """
                    UPDATE t_upload_batch_item
                    SET rebind_required = TRUE, updated_at = now()
                    WHERE ledger_code = %s AND batch_id = %s AND item_id = ANY(%s)
                      AND rebind_required = FALSE
                    """,
                    (ledger, str(batch_id or ""), ids),
                )
                n = int(cur.rowcount or 0)
            conn.commit()
        return n

    return _retry_on_deadlock(_run)


def claim_upload_batch_item(ledger, batch_id, item_id, server_run_id="", is_retry=False, lease_seconds=UPLOAD_LEASE_SECONDS):
    """以單列 FOR UPDATE + 遞增 claim_version + 租約到期回收搶佔明細。

    - 固定鎖序：先鎖 t_upload_batch_item 單列，最後才以單句原子增量 UPDATE t_upload_batch（絕不 reverse）；
    - running 僅在租約到期（或無租約且屬舊 run）才可接管，同 run 未到期一律回 already_running；
    - 批次已取消時，非重試請求不再搶佔尚未處理項目。
    """
    bid = str(batch_id or "").strip()
    iid = str(item_id or "").strip()
    run_id = str(server_run_id or "").strip()
    lease_sec = max(15, min(1800, int(lease_seconds or UPLOAD_LEASE_SECONDS)))
    if not (bid and iid):
        raise ValueError("缺少 batch_id 或 item_id")
    if run_id:
        _maybe_heal_server_run_lock(ledger, run_id)

    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    "SELECT 1 AS x FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s LIMIT 1",
                    (ledger, bid, iid),
                )
                if cur.fetchone():
                    return {
                        "claimed": False, "already_done": False, "already_running": False,
                        "cancelled": False, "pending_verification": True, "item": None,
                    }
                cur.execute(
                    f"""
                    SELECT {_ITEM_SELECT_COLS},
                           (lease_expires_at IS NOT NULL AND lease_expires_at <= now()) AS lease_expired
                    FROM t_upload_batch_item
                    WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
                    FOR UPDATE
                    """,
                    (ledger, bid, iid),
                )
                irow = cur.fetchone()
                if not irow:
                    raise LookupError("找不到指定的上傳檔案明細")
                cur.execute(
                    "SELECT server_run_id, cancel_requested FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                    (ledger, bid),
                )
                brow = cur.fetchone() or {}
                batch_run = str(brow.get("server_run_id") or "")
                cancel_req = bool(brow.get("cancel_requested"))

                st = irow["status"]
                prev_first_attempt = bool(
                    st == "pending" and int(irow.get("claim_version") or 0) == 0
                    and int(irow.get("retry_count") or 0) == 0
                )
                if st in ("success", "duplicate", "needs_review"):
                    return {"claimed": False, "already_done": True, "already_running": False, "item": _fmt_upload_item_row(irow)}
                if cancel_req and not is_retry and st in ("pending", "interrupted"):
                    return {"claimed": False, "cancelled": True, "already_done": False, "already_running": False, "item": _fmt_upload_item_row(irow)}

                if st == "running":
                    lease_expired = bool(irow.get("lease_expired"))
                    lease_missing = irow.get("lease_expires_at") is None
                    stale_legacy = lease_missing and bool(batch_run) and batch_run != run_id
                    if not (lease_expired or stale_legacy):
                        return {"claimed": False, "already_done": False, "already_running": True, "item": _fmt_upload_item_row(irow)}

                bump_retry = 1 if (is_retry or st in ("failed", "interrupted", "running")) else 0
                cur.execute(
                    f"""
                    UPDATE t_upload_batch_item
                    SET status = 'running',
                        stage = 'parsing',
                        error_message = '',
                        retry_count = retry_count + %s,
                        claim_version = claim_version + 1,
                        lease_expires_at = now() + (%s * interval '1 second'),
                        started_at = now(),
                        finished_at = NULL,
                        updated_at = now()
                    WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
                    RETURNING {_ITEM_SELECT_COLS}
                    """,
                    (bump_retry, lease_sec, ledger, bid, iid),
                )
                updated = cur.fetchone()
                batch = _apply_batch_status_delta_cur(
                    cur, ledger, bid, old_status=st, new_status="running",
                    server_run_id=run_id, keep_running=True, start_retry_round=bool(is_retry),
                )
            conn.commit()
        return {
            "claimed": True, "already_done": False, "already_running": False, "cancelled": False,
            "previous_status": st, "first_attempt": prev_first_attempt,
            "item": _fmt_upload_item_row(updated), "batch": batch,
        }

    return _retry_on_deadlock(_run)

def begin_upload_retry_round(ledger, batch_id):
    """明確開始新一輪重試：在批次鎖內清除 cancel_requested，之後重試期間以增量統計不在每件重算整批。"""
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")

    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    f"""
                    UPDATE t_upload_batch
                    SET cancel_requested = FALSE,
                        updated_at = now()
                    WHERE ledger_code = %s AND batch_id = %s
                    RETURNING {_BATCH_SELECT_COLS}
                    """,
                    (ledger, bid),
                )
                row = cur.fetchone()
                if not row:
                    raise LookupError("找不到指定的上傳批次")
            conn.commit()
        return _fmt_upload_batch_row(row)

    return _retry_on_deadlock(_run)


def renew_upload_item_lease(ledger, batch_id, item_id, claim_version, lease_seconds=UPLOAD_LEASE_SECONDS):
    """為進行中工作續約，避免長檔解析被誤判租約過期，並於續約時節流檢查／自癒行程諮詢鎖。"""
    _maybe_heal_server_run_lock(ledger)
    pool = get_pool()
    lease_sec = max(15, min(1800, int(lease_seconds or UPLOAD_LEASE_SECONDS)))
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE t_upload_batch_item
                SET lease_expires_at = now() + (%s * interval '1 second'),
                    updated_at = now()
                WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
                  AND status = 'running' AND claim_version = %s
                """,
                (lease_sec, ledger, batch_id, item_id, int(claim_version)),
            )
            ok = cur.rowcount == 1
        conn.commit()
    return ok


def _build_attempt_entry(retry_count, status, stage, error_message):
    return {
        "attempt": int(retry_count or 0) + 1,
        "status": str(status),
        "stage": str(stage or "done"),
        "error": str(error_message or "")[:300],
        "at": _now_iso(),
    }

def mark_upload_batch_item_result(
    ledger,
    batch_id,
    item_id,
    status,
    stage="done",
    error_message="",
    target_table="",
    target_record_ids=None,
    business_keys=None,
    report_kind=None,
    keep_running=True,
    claim_version=None,
    review_data=None,
    file_sha256="",
    source_baseline=None,
):
    """更新單一上傳明細狀態（帶 claim_version 防舊工作覆寫、append-only attempt_history、原子增量統計）。"""
    st = str(status or "failed")
    if st not in UPLOAD_ITEM_STATUSES:
        raise ValueError(f"無效的明細狀態：{st}")
    rids = [str(x) for x in (target_record_ids or []) if x]
    bkeys = [str(x) for x in (business_keys or []) if x]
    err_txt = str(error_message or "")[:300]
    stage_txt = str(stage or "done")[:32]
    sb = source_baseline if isinstance(source_baseline, dict) else {}
    sb_sha = _valid_sha_hex(sb.get("file_sha256"))
    sb_fp = str(sb.get("file_fingerprint") or "")[:128]
    has_sb = bool(sb_sha and sb_fp)
    sb_size = max(0, int(sb.get("file_size") or 0))
    sb_mtime = max(0, int(sb.get("file_mtime_ms") or 0))
    sha_txt = sb_sha or str(file_sha256 or "")[:80]

    def _run():
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    f"""
                    SELECT {_ITEM_SELECT_COLS}
                    FROM t_upload_batch_item
                    WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
                    FOR UPDATE
                    """,
                    (ledger, batch_id, item_id),
                )
                cur_row = cur.fetchone()
                if not cur_row:
                    raise LookupError("找不到指定的上傳檔案明細")
                if claim_version is not None:
                    if int(cur_row.get("claim_version") or 0) != int(claim_version):
                        raise StaleClaimError("該檔案已被較新的重試工作接管，略過過期狀態寫回")
                    if cur_row.get("status") != "running":
                        raise StaleClaimError("明細已不在處理中狀態，禁止覆寫終態")
                elif cur_row.get("status") in ("success", "duplicate") and st in ("failed", "interrupted"):
                    raise StaleClaimError("已完成明細不可降為失敗")

                old_status = cur_row["status"]
                hist = list(cur_row.get("attempt_history") or [])
                hist.append(_build_attempt_entry(cur_row.get("retry_count"), st, stage_txt, err_txt))
                if len(hist) > 20:
                    hist = hist[-20:]
                keep_err = (st in ("failed", "interrupted", "needs_review") and bool(err_txt))
                next_last_err = err_txt if keep_err else (cur_row.get("last_error") or "")

                cur.execute(
                    f"""
                    UPDATE t_upload_batch_item
                    SET status = %s,
                        stage = %s,
                        error_message = %s,
                        last_error = %s,
                        last_error_at = CASE WHEN %s THEN now() ELSE last_error_at END,
                        attempt_history = %s::jsonb,
                        review_data = CASE WHEN %s THEN %s::jsonb ELSE review_data END,
                        file_size = CASE WHEN %s THEN %s ELSE file_size END,
                        file_mtime_ms = CASE WHEN %s THEN %s ELSE file_mtime_ms END,
                        file_fingerprint = CASE WHEN %s THEN %s ELSE file_fingerprint END,
                        file_sha256 = CASE WHEN %s <> '' THEN %s ELSE file_sha256 END,
                        target_table = CASE WHEN %s <> '' THEN %s ELSE target_table END,
                        target_record_ids = CASE WHEN %s::jsonb <> '[]'::jsonb THEN %s::jsonb ELSE target_record_ids END,
                        business_keys = CASE WHEN %s::jsonb <> '[]'::jsonb THEN %s::jsonb ELSE business_keys END,
                        report_kind = CASE WHEN %s <> '' THEN %s ELSE report_kind END,
                        lease_expires_at = NULL,
                        finished_at = CASE WHEN %s IN ('success', 'duplicate', 'needs_review', 'failed', 'interrupted') THEN now() ELSE finished_at END,
                        updated_at = now()
                    WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
                    RETURNING {_ITEM_SELECT_COLS}
                    """,
                    (
                        st, stage_txt, err_txt, next_last_err, keep_err,
                        json.dumps(hist, ensure_ascii=False),
                        review_data is not None,
                        json.dumps(review_data, ensure_ascii=False) if review_data is not None else "null",
                        has_sb, sb_size,
                        has_sb, sb_mtime,
                        has_sb, sb_fp,
                        sha_txt, sha_txt,
                        str(target_table or ""), str(target_table or ""),
                        json.dumps(rids, ensure_ascii=False), json.dumps(rids, ensure_ascii=False),
                        json.dumps(bkeys, ensure_ascii=False), json.dumps(bkeys, ensure_ascii=False),
                        str(report_kind or ""), str(report_kind or ""),
                        st, ledger, batch_id, item_id,
                    ),
                )
                irow = cur.fetchone()
                batch = _apply_batch_status_delta_cur(
                    cur, ledger, batch_id, old_status=old_status, new_status=st, keep_running=keep_running
                )
            conn.commit()
        return {"item": _fmt_upload_item_row(irow), "batch": batch}

    return _retry_on_deadlock(_run)

def get_upload_batch_snapshot(ledger, batch_id):
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_BATCH_SELECT_COLS} FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                (ledger, batch_id),
            )
            row = cur.fetchone()
    if not row:
        raise LookupError("找不到指定的上傳批次")
    return _fmt_upload_batch_row(row)


def _resolve_batch_commit_watches(ledger, batch_id):
    """先有界嘗試解決批次未決 watch，回傳仍待核對數量（>0 時呼叫端不得取長期批次鎖等待）。"""
    try:
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT item_id FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s ORDER BY created_at ASC",
                    (ledger, batch_id),
                )
                rows = list(cur.fetchall() or [])
        for r in rows:
            resolve_upload_commit_watch(
                ledger, batch_id, r.get("item_id") or "",
                timeout_ms=UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS,
            )
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) AS c FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s",
                    (ledger, batch_id),
                )
                return int((cur.fetchone() or {}).get("c") or 0)
    except Exception:
        return 1


def finalize_upload_batch(ledger, batch_id, mark_cancelled=False):
    """結算或主動取消批次：

    - 先處理 pending 明細（不先鎖批次，保持 item→batch 鎖序），再以批次 FOR UPDATE 對帳校正統計；
    - 取消僅把尚待處理的 pending 轉為 interrupted，不覆寫仍在途 running（收斂後由增量自動完成狀態）。
    """
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")

    def _run():
        remaining = _resolve_batch_commit_watches(ledger, bid)
        if remaining:
            snap = get_upload_batch_snapshot(ledger, bid)
            snap["pending_verification"] = True
            return snap
        try:
            pool = get_pool()
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    _assert_single_ledger_write(cur, ledger)
                    cur.execute(f"SET LOCAL lock_timeout = '{int(UPLOAD_BATCH_LOCK_TIMEOUT_MS)}ms'")
                    cur.execute(
                        "SELECT batch_id FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                        (ledger, bid),
                    )
                    if not cur.fetchone():
                        raise LookupError("找不到指定的上傳批次")
                    if mark_cancelled:
                        cur.execute(
                            """
                            UPDATE t_upload_batch_item
                            SET status = 'interrupted',
                                error_message = CASE
                                    WHEN COALESCE(error_message, '') = '' THEN '使用者主動中斷，待恢復重試'
                                    ELSE error_message
                                END,
                                last_error = CASE
                                    WHEN COALESCE(error_message, '') <> '' THEN error_message
                                    ELSE COALESCE(NULLIF(last_error, ''), '使用者主動中斷，待恢復重試')
                                END,
                                last_error_at = now(),
                                lease_expires_at = NULL,
                                updated_at = now()
                            WHERE ledger_code = %s AND batch_id = %s AND status = 'pending'
                            """,
                            (ledger, bid),
                        )
                    batch = _recompute_upload_batch_stats_cur(
                        cur, ledger, bid, mark_cancelled=bool(mark_cancelled), keep_running=False
                    )
                conn.commit()
            return batch
        except psycopg.errors.LockNotAvailable:
            snap = get_upload_batch_snapshot(ledger, bid)
            snap["pending_verification"] = True
            return snap

    return _retry_on_deadlock(_run)

def _escape_ilike_pattern(kw: str) -> str:
    """跳脫 PostgreSQL ILIKE 萬用字元（\\、%、_），搭配 ESCAPE '\\' 進行字面子字串比對。"""
    return str(kw or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_upload_batches(ledger, limit=20, offset=0, status="", q="", current_run_id=""):
    busy_resettle = set()
    if current_run_id:
        rec = _recover_stale_upload_batches_full(ledger, current_run_id)
        busy_resettle = set((rec or {}).get("busy") or ())
    limit = max(1, min(200, int(limit or 20)))
    offset = max(0, int(offset or 0))
    where = ["ledger_code = %s"]
    params = [ledger]
    st = str(status or "").strip()
    if st:
        if st == "has_issues":
            where.append("(failed_count > 0 OR interrupted_count > 0 OR pending_count > 0 OR review_count > 0 OR manifest_sealed = FALSE)")
        else:
            where.append("status = %s")
            params.append(st)
    kw = str(q or "").strip()
    if kw:
        like = f"%{_escape_ilike_pattern(kw)}%"
        where.append(
            "(batch_id ILIKE %s ESCAPE '\\' OR source_label ILIKE %s ESCAPE '\\' OR note ILIKE %s ESCAPE '\\')"
        )
        params.extend([like, like, like])
    wsql = " AND ".join(where)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total_batches,
                    COALESCE(SUM(total_files), 0) AS total_files,
                    COUNT(*) FILTER (WHERE failed_count > 0 OR interrupted_count > 0 OR pending_count > 0 OR review_count > 0 OR manifest_sealed = FALSE) AS issue_batches,
                    COALESCE(SUM(failed_count + interrupted_count + pending_count), 0) AS retryable_files,
                    COALESCE(SUM(review_count), 0) AS review_files
                FROM t_upload_batch
                WHERE ledger_code = %s
                """,
                (ledger,),
            )
            summary_row = cur.fetchone() or {}
            cur.execute(f"SELECT COUNT(*) AS c FROM t_upload_batch WHERE {wsql}", params)
            total = int((cur.fetchone() or {}).get("c") or 0)
            cur.execute(
                f"""
                SELECT {_BATCH_SELECT_COLS}
                FROM t_upload_batch
                WHERE {wsql}
                ORDER BY created_at DESC, batch_id DESC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset],
            )
            items = []
            for r in cur.fetchall():
                b = _fmt_upload_batch_row(r)
                if b["batch_id"] in busy_resettle:
                    b["pending_verification"] = True
                items.append(b)
    return {
        "ok": True,
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "summary": {
            "total_batches": int(summary_row.get("total_batches") or 0),
            "total_files": int(summary_row.get("total_files") or 0),
            "issue_batches": int(summary_row.get("issue_batches") or 0),
            "retryable_files": int(summary_row.get("retryable_files") or 0),
            "review_files": int(summary_row.get("review_files") or 0),
        },
    }


def get_upload_batch_detail(ledger, batch_id, limit=50, offset=0, status="", q="", current_run_id=""):
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")
    busy_resettle = set()
    if current_run_id:
        rec = _recover_stale_upload_batches_full(ledger, current_run_id)
        busy_resettle = set((rec or {}).get("busy") or ())
    limit = max(1, min(500, int(limit or 50)))
    offset = max(0, int(offset or 0))
    where = ["ledger_code = %s", "batch_id = %s"]
    params = [ledger, bid]
    st = str(status or "").strip()
    if st:
        if st == "has_error_history":
            where.append("last_error <> ''")
        elif st == "retryable":
            where.append("status IN ('failed', 'interrupted', 'pending')")
        else:
            where.append("status = %s")
            params.append(st)
    kw = str(q or "").strip()
    if kw:
        like = f"%{_escape_ilike_pattern(kw)}%"
        where.append(
            "(relative_path ILIKE %s ESCAPE '\\' OR file_name ILIKE %s ESCAPE '\\' OR error_message ILIKE %s ESCAPE '\\' "
            "OR last_error ILIKE %s ESCAPE '\\' OR target_table ILIKE %s ESCAPE '\\' "
            "OR business_keys::text ILIKE %s ESCAPE '\\' OR target_record_ids::text ILIKE %s ESCAPE '\\')"
        )
        params.extend([like, like, like, like, like, like, like])
    wsql = " AND ".join(where)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_BATCH_SELECT_COLS} FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                (ledger, bid),
            )
            brow = cur.fetchone()
            if not brow:
                raise LookupError("找不到指定的上傳批次")
            # 一般狀態計數與明細在同一交易更新，搜尋文字或歷史錯誤才另計符合筆數。
            if kw or st == "has_error_history":
                cur.execute(f"SELECT COUNT(*) AS c FROM t_upload_batch_item WHERE {wsql}", params)
                total = int((cur.fetchone() or {}).get("c") or 0)
            elif st == "retryable":
                total = sum(int(brow[_STATUS_TO_BATCH_COL[k]]) for k in ("failed", "interrupted", "pending"))
            elif st:
                total = int(brow[_STATUS_TO_BATCH_COL[st]]) if st in _STATUS_TO_BATCH_COL else 0
            else:
                total = int(brow["total_files"])
            cur.execute(
                f"""
                SELECT {_ITEM_SELECT_COLS}
                FROM t_upload_batch_item
                WHERE {wsql}
                ORDER BY seq ASC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset],
            )
            items = [_fmt_upload_item_row(r) for r in cur.fetchall()]
    batch_out = _fmt_upload_batch_row(brow)
    if bid in busy_resettle:
        batch_out["pending_verification"] = True
    return {
        "ok": True,
        "batch": batch_out,
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def list_upload_batch_items_by_status(
    ledger,
    batch_id,
    statuses=("failed", "interrupted", "pending"),
    limit=None,
    offset=0,
    after_seq=0,
):
    """取得批次內指定狀態之明細（支援 after_seq 單調游標與分頁串流，不一次載全批十萬列）。"""
    bid = str(batch_id or "").strip()
    sts = [s for s in (statuses or ()) if s in UPLOAD_ITEM_STATUSES]
    if not (bid and sts):
        return []
    after_s = max(0, int(after_seq or 0))
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            sql = f"""
                SELECT {_ITEM_SELECT_COLS}
                FROM t_upload_batch_item
                WHERE ledger_code = %s AND batch_id = %s AND status = ANY(%s) AND seq > %s
                ORDER BY seq ASC
            """
            params = [ledger, bid, sts, after_s]
            if limit is not None:
                sql += " LIMIT %s OFFSET %s"
                params.extend([max(1, int(limit)), max(0, int(offset or 0))])
            cur.execute(sql, params)
            return [_fmt_upload_item_row(r) for r in cur.fetchall()]


def list_upload_batch_all_relpaths(ledger, batch_id):
    """取得批次內所有已註冊的 relative_path 集合（供未封存批次重綁補註冊尾段使用）。"""
    bid = str(batch_id or "").strip()
    if not bid:
        return set()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT relative_path FROM t_upload_batch_item WHERE ledger_code = %s AND batch_id = %s",
                (ledger, bid),
            )
            return {r["relative_path"] for r in cur.fetchall() if r.get("relative_path")}


def get_upload_batch_internal(ledger, batch_id):
    """取得批次內部狀態（expected_total / manifest_sealed / cancel_requested / total_files / status）。"""
    bid = str(batch_id or "").strip()
    if not bid:
        raise ValueError("缺少 batch_id")
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT batch_id, source_mode, status, expected_total, manifest_sealed,
                       total_files, cancel_requested, server_run_id
                FROM t_upload_batch
                WHERE ledger_code = %s AND batch_id = %s
                """,
                (ledger, bid),
            )
            r = cur.fetchone()
    if not r:
        raise LookupError("找不到指定的上傳批次")
    return {
        "batch_id": r["batch_id"],
        "source_mode": r.get("source_mode") or "",
        "status": r.get("status") or "",
        "expected_total": int(r.get("expected_total") or 0),
        "manifest_sealed": bool(r.get("manifest_sealed", False)),
        "total_files": int(r.get("total_files") or 0),
        "cancel_requested": bool(r.get("cancel_requested", False)),
        "server_run_id": r.get("server_run_id") or "",
    }


def list_upload_batch_relpaths_page(ledger, batch_id, after_seq=0, limit=1000):
    """以 seq 游標分頁取得批次已註冊相對路徑（避免一次載入十萬列）。"""
    bid = str(batch_id or "").strip()
    if not bid:
        return []
    cur_after = max(0, int(after_seq or 0))
    lim = max(1, min(5000, int(limit or 1000)))
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT seq, relative_path
                FROM t_upload_batch_item
                WHERE ledger_code = %s AND batch_id = %s AND seq > %s
                ORDER BY seq ASC
                LIMIT %s
                """,
                (ledger, bid, cur_after, lim),
            )
            return [
                {"seq": int(r.get("seq") or 0), "relative_path": r.get("relative_path") or ""}
                for r in cur.fetchall()
            ]


def get_upload_batch_items_by_relpaths(ledger, batch_id, relpaths):
    """以單次查詢按相對路徑取回批次明細原始列（重送同一補列選擇時核實既有綁定用）。"""
    rels = list(dict.fromkeys(str(r).strip() for r in (relpaths or []) if str(r or "").strip()))
    out = {}
    if not rels:
        return out
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(rels), 5000):
                part = rels[i:i + 5000]
                cur.execute(
                    f"""
                    SELECT {_ITEM_SELECT_COLS}
                    FROM t_upload_batch_item
                    WHERE ledger_code = %s AND batch_id = %s AND relative_path = ANY(%s)
                    """,
                    (ledger, batch_id, part),
                )
                for r in cur.fetchall() or []:
                    out[r["relative_path"]] = r
    return out


def inspect_upload_item(ledger, batch_id, item_id):
    """以新連線讀取上傳明細與批次現況（供提交結果不明時核對，不更改任何狀態）。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_ITEM_SELECT_COLS} FROM t_upload_batch_item WHERE ledger_code = %s AND batch_id = %s AND item_id = %s",
                (ledger, batch_id, item_id),
            )
            irow = cur.fetchone()
            cur.execute(
                f"SELECT {_BATCH_SELECT_COLS} FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                (ledger, batch_id),
            )
            brow = cur.fetchone()
    return {
        "item": _fmt_upload_item_row(irow) if irow else None,
        "raw_status": irow.get("status") if irow else None,
        "claim_version": int(irow.get("claim_version") or 0) if irow else None,
        "batch": _fmt_upload_batch_row(brow) if brow else None,
    }


class _UploadItemTx:
    """單檔原子寫入交易輔助物件：鎖業務鍵、同交易查重、寫業務表、排他建附件與狀態更新全在同一交易。"""

    def __init__(self, cur, ledger, batch_id, item_id, claim_version=None):
        self.cur = cur
        self.ledger = ledger
        self.batch_id = batch_id
        self.item_id = item_id
        self.claim_version = claim_version
        self.created_attachments = []  # [(abs_path, token, sha256)]
        self.created_records = {}  # {bname: [record_id, ...]} 本次交易新建之業務紀錄（供提交不明時核對）
        self.last_business_keys = []
        self.last_target_table = ""
        self.last_target_record_ids = []
        self.source_file_sha256 = ""
        self.source_baseline = None
        self.batch_snapshot = None
        self.item_snapshot = None

    def lock_business_keys(self, lock_keys):
        acquire_business_locks(self.cur, self.ledger, lock_keys)

    def get_record(self, table, record_id):
        pgt = pg_table(biz_table(table))
        self.cur.execute(
            f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = %s LIMIT 1",
            (self.ledger, record_id),
        )
        r = self.cur.fetchone()
        return _unpack(r) if r else None

    def assert_not_locked_rows(self, table, rows):
        _assert_not_locked(self.cur, self.ledger, biz_table(table), rows)

    def verify_attachment_readable(self, table, record_id, field_name):
        return verify_record_attachment_readable(self.ledger, table, record_id, field_name, cur=self.cur)

    def find_tax_by_numbers(self, tax_nos):
        nos = list(dict.fromkeys(str(x).strip() for x in (tax_nos or []) if str(x or "").strip()))
        if not nos:
            return {}
        self.cur.execute(
            "SELECT record_id, tax_no, fields FROM t_12_tax WHERE ledger_code = %s AND tax_no = ANY(%s) ORDER BY seq ASC",
            (self.ledger, nos),
        )
        out = {}
        for r in self.cur.fetchall():
            no = (r.get("tax_no") or _s((r.get("fields") or {}).get("稅單號碼"))).strip()
            if no:
                out.setdefault(no, []).append(_unpack(r))
        return out

    def find_shops_by_accts(self, accts):
        vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
        if not vals:
            return {}
        self.cur.execute(
            "SELECT record_id, acct FROM t_05_shop WHERE ledger_code = %s AND acct = ANY(%s) ORDER BY seq ASC",
            (self.ledger, vals),
        )
        out = {}
        for r in self.cur.fetchall():
            a = (r.get("acct") or "").strip()
            if a and a not in out:
                out[a] = r["record_id"]
        return out

    def find_settlements_by_serials(self, serial_nos):
        vals = list(dict.fromkeys(str(x).strip() for x in (serial_nos or []) if str(x or "").strip()))
        if not vals:
            return []
        self.cur.execute(
            "SELECT record_id, fields FROM t_10_settlement WHERE ledger_code = %s AND serial_no = ANY(%s) ORDER BY seq ASC",
            (self.ledger, vals),
        )
        return [_unpack(r) for r in self.cur.fetchall()]

    def find_settlement_details_by_orders(self, order_nos):
        vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
        if not vals:
            return set()
        self.cur.execute(
            "SELECT DISTINCT order_no FROM t_11_settlement_detail WHERE ledger_code = %s AND order_no = ANY(%s)",
            (self.ledger, vals),
        )
        return {r["order_no"] for r in self.cur.fetchall() if r.get("order_no")}

    def find_settlement_details_by_orders_full(self, order_nos):
        vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
        out = {}
        if not vals:
            return out
        for i in range(0, len(vals), 5000):
            self.cur.execute(
                "SELECT order_no, parent_rid FROM t_11_settlement_detail WHERE ledger_code = %s AND order_no = ANY(%s)",
                (self.ledger, vals[i:i + 5000]),
            )
            for r in self.cur.fetchall():
                ono = r.get("order_no") or ""
                if ono:
                    out.setdefault(ono, set()).add(r.get("parent_rid") or "")
        return out

    def find_wallet_reports_by_accts(self, accts):
        vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
        if not vals:
            return []
        self.cur.execute(
            "SELECT record_id, fields FROM t_wallet_report WHERE ledger_code = %s AND acct = ANY(%s) ORDER BY seq ASC",
            (self.ledger, vals),
        )
        return [_unpack(r) for r in self.cur.fetchall()]

    def find_wallet_details_by_txids(self, tx_ids):
        vals = list(dict.fromkeys(str(x).strip() for x in (tx_ids or []) if str(x or "").strip()))
        if not vals:
            return set()
        out = set()
        for i in range(0, len(vals), 5000):
            self.cur.execute(
                "SELECT DISTINCT tx_id FROM t_wallet_detail WHERE ledger_code = %s AND tx_id = ANY(%s)",
                (self.ledger, vals[i:i + 5000]),
            )
            out.update(r["tx_id"] for r in self.cur.fetchall() if r.get("tx_id"))
        return out

    def find_wallet_details_by_report_rids(self, report_rids):
        rids = list(dict.fromkeys(str(x).strip() for x in (report_rids or []) if str(x or "").strip()))
        if not rids:
            return []
        self.cur.execute(
            "SELECT record_id, report_rid, fields FROM t_wallet_detail WHERE ledger_code = %s AND report_rid = ANY(%s) ORDER BY seq ASC",
            (self.ledger, rids),
        )
        return [_unpack(r) for r in self.cur.fetchall()]

    def find_income_summaries_by_accts(self, accts):
        vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
        if not vals:
            return []
        self.cur.execute(
            "SELECT record_id, fields FROM t_income_summary WHERE ledger_code = %s AND acct = ANY(%s) ORDER BY seq ASC",
            (self.ledger, vals),
        )
        return [_unpack(r) for r in self.cur.fetchall()]

    def find_income_by_orders(self, order_nos):
        vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
        if not vals:
            return []
        out = []
        for i in range(0, len(vals), 5000):
            self.cur.execute(
                "SELECT record_id, fields FROM t_income WHERE ledger_code = %s AND order_no = ANY(%s)",
                (self.ledger, vals[i:i + 5000]),
            )
            out.extend(_unpack(r) for r in self.cur.fetchall())
        return out

    def find_service_fees_by_orders(self, order_nos):
        vals = list(dict.fromkeys(str(x).strip() for x in (order_nos or []) if str(x or "").strip()))
        if not vals:
            return []
        out = []
        for i in range(0, len(vals), 5000):
            self.cur.execute(
                "SELECT record_id, fields FROM t_service_fee WHERE ledger_code = %s AND order_no = ANY(%s)",
                (self.ledger, vals[i:i + 5000]),
            )
            out.extend(_unpack(r) for r in self.cur.fetchall())
        return out

    def find_adjustments_by_accts(self, accts):
        vals = list(dict.fromkeys(str(x).strip() for x in (accts or []) if str(x or "").strip()))
        if not vals:
            return []
        self.cur.execute(
            "SELECT record_id, fields FROM t_adjustment WHERE ledger_code = %s AND COALESCE(fields->>'賣家帳號', '') = ANY(%s) ORDER BY seq ASC",
            (self.ledger, vals),
        )
        return [_unpack(r) for r in self.cur.fetchall()]

    def find_adjustment_details_by_idents(self, idents):
        vals = list(dict.fromkeys(str(x).strip() for x in (idents or []) if str(x or "").strip()))
        if not vals:
            return set()
        out = set()
        for i in range(0, len(vals), 5000):
            self.cur.execute(
                "SELECT DISTINCT COALESCE(fields->>'識別', '') AS ident FROM t_adjustment_detail WHERE ledger_code = %s AND COALESCE(fields->>'識別', '') = ANY(%s)",
                (self.ledger, vals[i:i + 5000]),
            )
            out.update(r["ident"] for r in self.cur.fetchall() if r.get("ident"))
        return out

    def create(self, table, records, preserve_ids=False, run_hooks=True, audit=True):
        if not records:
            return []
        bname = biz_table(table)
        pgt = pg_table(bname)
        prepared, rids = [], []
        for raw in records:
            f = dict(raw)
            rid = f.pop("record_id", None) if preserve_ids else None
            if not rid:
                rid = _new_rid()
            _clean_field_values(f)
            rids.append(rid)
            prepared.append((rid, f))
        if run_hooks:
            # 先從父表繼承年月與計算公式，再檢查關帳鎖定（徹底修補子表漏驗關帳鎖）
            _enrich_before_write(self.cur, self.ledger, bname, [f for _, f in prepared])
            _assert_not_locked(self.cur, self.ledger, bname, [f for _, f in prepared])
        for rid, f in prepared:
            self.cur.execute(
                f"""
                INSERT INTO {pgt} (record_id, ledger_code, fields)
                VALUES (%s, %s, %s)
                ON CONFLICT (record_id) DO UPDATE
                    SET fields = EXCLUDED.fields,
                        updated_at = now()
                    WHERE {pgt}.ledger_code = EXCLUDED.ledger_code
                """,
                (rid, self.ledger, Jsonb(f)),
            )
            if self.cur.rowcount != 1:
                _assert_single_ledger_write(self.cur, self.ledger)
                raise ValueError(f"寫入衝突：紀錄 {rid!r} 已屬於其他帳套，拒絕覆寫或轉移歸屬")
        if run_hooks:
            _after_write_hooks(self.cur, self.ledger, bname, [f for _, f in prepared], created_rids=rids)
        if audit and run_hooks:
            _record_audit_create(self.cur, self.ledger, bname, prepared)
        bucket = self.created_records.setdefault(pgt, [])
        bucket.extend(rids)
        return rids

    def update(self, table, mapping, run_hooks=True, audit=True):
        if not mapping:
            return
        bname = biz_table(table)
        pgt = pg_table(bname)
        rids = list(mapping.keys())
        self.cur.execute(
            f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s) FOR UPDATE",
            (self.ledger, rids),
        )
        existing = {r["record_id"]: dict(r["fields"]) for r in self.cur.fetchall()}
        if len(existing) < len(set(rids)):
            _assert_single_ledger_write(self.cur, self.ledger)
        before_snap = {rid: dict(f) for rid, f in existing.items()}
        merged = []
        for rid, patch in mapping.items():
            if rid not in existing:
                continue
            f = dict(existing[rid])
            for k, v in patch.items():
                if k == "_rid":
                    continue
                if v is None:
                    f.pop(k, None)
                else:
                    f[k] = v
            _clean_field_values(f)
            merged.append((rid, f))
        if not merged:
            return
        if run_hooks:
            _enrich_before_write(self.cur, self.ledger, bname, [f for _, f in merged])
            check_rows = [before_snap[rid] for rid, _ in merged] + [f for _, f in merged]
            _assert_not_locked(self.cur, self.ledger, bname, check_rows)
        for rid, f in merged:
            self.cur.execute(
                f"UPDATE {pgt} SET fields = %s, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
                (Jsonb(f), self.ledger, rid),
            )
            if self.cur.rowcount != 1:
                _assert_single_ledger_write(self.cur, self.ledger)
                raise LookupError(f"找不到目標帳套 {self.ledger!r} 之紀錄 {rid!r}，更新已中止")
        if run_hooks:
            _after_write_hooks(self.cur, self.ledger, bname, [f for _, f in merged], created_rids=[rid for rid, _ in merged])
        if audit and run_hooks:
            _record_audit_update(self.cur, self.ledger, bname, before_snap, merged)

    def attach(self, table, record_id, field_name, src_path, filename=None):
        bname = biz_table(table)
        pgt = pg_table(bname)
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"找不到檔案：{src.name}")
        data = src.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        disp = filename or src.name
        token = "att_" + secrets.token_hex(12)
        # 補件／附件寫入也受關帳鎖保護：已關帳月份不得替換附件或改動帳務欄位
        self.cur.execute(
            f"SELECT fields FROM {pgt} WHERE ledger_code = %s AND record_id = %s LIMIT 1",
            (self.ledger, record_id),
        )
        _att_row = self.cur.fetchone()
        if _att_row:
            _assert_not_locked(self.cur, self.ledger, bname, [_att_row.get("fields") or {}])
        rel_path, abs_path = _write_attachment_exclusive(
            self.cur, self.ledger, bname, record_id, disp, token, data
        )
        self.created_attachments.append((abs_path, token, sha))
        att_entry = [{"name": disp, "file_token": token, "size": len(data)}]
        self.cur.execute(
            """
            INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (token, self.ledger, bname, record_id, field_name, disp, sha, len(data), rel_path),
        )
        self.cur.execute(
            f"UPDATE {pgt} SET fields = fields || %s::jsonb, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
            (json.dumps({field_name: att_entry}, ensure_ascii=False), self.ledger, record_id),
        )
        if self.cur.rowcount != 1:
            _assert_single_ledger_write(self.cur, self.ledger)
            raise LookupError(f"找不到目標帳套 {self.ledger!r} 之紀錄 {record_id!r}，附件未寫入")
        return token

    def mark_item(
        self,
        status,
        stage="done",
        error_message="",
        target_table="",
        target_record_ids=None,
        business_keys=None,
        report_kind="",
        keep_running=True,
        review_data=None,
        file_sha256="",
    ):
        if not (self.batch_id and self.item_id):
            return
        rids = [str(x) for x in (target_record_ids or []) if x]
        bkeys = [str(x) for x in (business_keys or []) if x]
        err_txt = str(error_message or "")[:300]
        stage_txt = str(stage or "done")[:32]
        sb = self.source_baseline if isinstance(self.source_baseline, dict) else {}
        sb_sha = _valid_sha_hex(sb.get("file_sha256"))
        sb_fp = str(sb.get("file_fingerprint") or "")[:128]
        has_sb = bool(sb_sha and sb_fp)
        sb_size = max(0, int(sb.get("file_size") or 0))
        sb_mtime = max(0, int(sb.get("file_mtime_ms") or 0))
        sha_txt = sb_sha or str(file_sha256 or "")[:80]
        self.last_target_table = str(target_table or "")
        self.last_target_record_ids = list(rids)
        self.last_business_keys = list(bkeys)

        self.cur.execute(
            f"""
            SELECT {_ITEM_SELECT_COLS}
            FROM t_upload_batch_item
            WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
            FOR UPDATE
            """,
            (self.ledger, self.batch_id, self.item_id),
        )
        cur_row = self.cur.fetchone()
        if not cur_row:
            raise LookupError("找不到指定的上傳檔案明細")
        if self.claim_version is not None:
            if int(cur_row.get("claim_version") or 0) != int(self.claim_version):
                raise StaleClaimError("該檔案已被較新的重試工作接管，交易將回滾以防覆寫")
            if cur_row.get("status") != "running":
                raise StaleClaimError("明細已不在處理中狀態，交易將回滾以防覆寫終態")

        old_status = cur_row["status"]
        hist = list(cur_row.get("attempt_history") or [])
        hist.append(_build_attempt_entry(cur_row.get("retry_count"), status, stage_txt, err_txt))
        if len(hist) > 20:
            hist = hist[-20:]
        keep_err = (status in ("failed", "interrupted", "needs_review") and bool(err_txt))
        next_last_err = err_txt if keep_err else (cur_row.get("last_error") or "")

        self.cur.execute(
            f"""
            UPDATE t_upload_batch_item
            SET status = %s,
                stage = %s,
                error_message = %s,
                last_error = %s,
                last_error_at = CASE WHEN %s THEN now() ELSE last_error_at END,
                attempt_history = %s::jsonb,
                review_data = CASE WHEN %s THEN %s::jsonb ELSE review_data END,
                file_size = CASE WHEN %s THEN %s ELSE file_size END,
                file_mtime_ms = CASE WHEN %s THEN %s ELSE file_mtime_ms END,
                file_fingerprint = CASE WHEN %s THEN %s ELSE file_fingerprint END,
                file_sha256 = CASE WHEN %s <> '' THEN %s ELSE file_sha256 END,
                target_table = CASE WHEN %s <> '' THEN %s ELSE target_table END,
                target_record_ids = CASE WHEN %s::jsonb <> '[]'::jsonb THEN %s::jsonb ELSE target_record_ids END,
                business_keys = CASE WHEN %s::jsonb <> '[]'::jsonb THEN %s::jsonb ELSE business_keys END,
                report_kind = CASE WHEN %s <> '' THEN %s ELSE report_kind END,
                lease_expires_at = NULL,
                finished_at = now(),
                updated_at = now()
            WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
            RETURNING {_ITEM_SELECT_COLS}
            """,
            (
                status, stage_txt, err_txt, next_last_err, keep_err,
                json.dumps(hist, ensure_ascii=False),
                review_data is not None,
                json.dumps(review_data, ensure_ascii=False) if review_data is not None else "null",
                has_sb, sb_size,
                has_sb, sb_mtime,
                has_sb, sb_fp,
                sha_txt, sha_txt,
                str(target_table or ""), str(target_table or ""),
                json.dumps(rids, ensure_ascii=False), json.dumps(rids, ensure_ascii=False),
                json.dumps(bkeys, ensure_ascii=False), json.dumps(bkeys, ensure_ascii=False),
                str(report_kind or ""), str(report_kind or ""),
                self.ledger, self.batch_id, self.item_id,
            ),
        )
        irow = self.cur.fetchone()
        if irow:
            self.item_snapshot = _fmt_upload_item_row(irow)
        self.batch_snapshot = _apply_batch_status_delta_cur(
            self.cur, self.ledger, self.batch_id,
            old_status=old_status, new_status=status, keep_running=keep_running,
        )


def _created_rows_present(cur, ledger, created_records):
    """核對本交易曾新建的業務紀錄是否已可見（提交成功之保守佐證）。"""
    for pgt, rids in (created_records or {}).items():
        ids = [str(x) for x in (rids or []) if x]
        if not ids:
            continue
        for i in range(0, len(ids), 5000):
            part = ids[i:i + 5000]
            cur.execute(
                f"SELECT 1 AS x FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s) LIMIT 1",
                (ledger, part),
            )
            if cur.fetchone():
                return True
    return False


def _verify_upload_tx_after_commit_error(
    ledger, batch_id, item_id, claim_version, created_attachments,
    created_records=None, waits_ms=None,
):
    """提交階段發生連線例外導致結果不明時，以有界等待核對 item、版本、業務紀錄與實體附件。

    回傳 (outcome, item_snapshot, batch_snapshot):
      - outcome == "committed": DB 已確認提交，絕不可刪原件或降回 failed
      - outcome == "rolled_back": DB 已確認未提交（狀態未更新且無本次新建紀錄／附件），可安全清理本次新建專屬檔
      - outcome == "unknown": 兩次有界等待皆逾時或核對連線失敗，保守保留原件絕不誤刪，並保留待再核對識別
    """
    if waits_ms is None:
        waits = [int(UPLOAD_VERIFY_LOCK_TIMEOUT_MS), int(UPLOAD_VERIFY_LOCK_TIMEOUT_MS)]
    elif isinstance(waits_ms, (list, tuple)):
        waits = [max(1, int(x)) for x in waits_ms] or [int(UPLOAD_VERIFY_LOCK_TIMEOUT_MS)]
    else:
        waits = [max(1, int(waits_ms))]
    final_ok = ("success", "duplicate", "needs_review")
    for idx, ms in enumerate(waits):
        try:
            with get_pool().connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(f"SET LOCAL lock_timeout = '{int(ms)}ms'")
                    cur.execute(
                        f"SELECT {_ITEM_SELECT_COLS} FROM t_upload_batch_item WHERE ledger_code = %s AND batch_id = %s AND item_id = %s FOR UPDATE",
                        (ledger, batch_id, item_id),
                    )
                    irow = cur.fetchone()
                    cur.execute(
                        f"SELECT {_BATCH_SELECT_COLS} FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                        (ledger, batch_id),
                    )
                    brow = cur.fetchone()
                    any_att_in_db = False
                    att_ok = True
                    for abs_path, tok, expected_sha in (created_attachments or ()):
                        cur.execute(
                            "SELECT storage_path, sha256 FROM attachments WHERE ledger_code = %s AND token = %s LIMIT 1",
                            (ledger, tok),
                        )
                        ar = cur.fetchone()
                        if ar:
                            any_att_in_db = True
                            p = Path(abs_path) if abs_path else (storage_root() / ar["storage_path"])
                            try:
                                ok_file = p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == (ar.get("sha256") or expected_sha)
                            except OSError:
                                ok_file = False
                            if not ok_file:
                                att_ok = False
                        else:
                            att_ok = False
                    rec_in_db = _created_rows_present(cur, ledger, created_records)
            item_fmt = _fmt_upload_item_row(irow) if irow else None
            batch_fmt = _fmt_upload_batch_row(brow) if brow else None
            if irow and irow.get("status") in final_ok:
                return "committed", item_fmt, batch_fmt
            if irow and int(irow.get("claim_version") or 0) != int(claim_version or 0):
                if irow.get("status") in final_ok:
                    return "committed", item_fmt, batch_fmt
                return "rolled_back", item_fmt, batch_fmt
            if rec_in_db or any_att_in_db:
                return "committed", item_fmt, batch_fmt
            if irow is None:
                return "rolled_back", None, batch_fmt
            return "rolled_back", item_fmt, batch_fmt
        except psycopg.errors.LockNotAvailable:
            if idx + 1 < len(waits):
                continue
            return "unknown", None, None
        except Exception:
            return "unknown", None, None
    return "unknown", None, None


def _unlink_quiet(paths):
    for p in (paths or ()):
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass


def _watch_upload_commit_unknown(ledger, batch_id, item_id, claim_version, created_attachments, created_records=None, business_keys=None, target_table="", file_sha256="", source_baseline=None):
    """持久化提交不明之再核對識別（獨立短交易，不鎖明細列；原件絕不刪除）。"""
    sb = source_baseline if isinstance(source_baseline, dict) else {}
    info = {
        "claim_version": int(claim_version or 0),
        "created_attachments": [[str(p), str(tok), str(sha)] for p, tok, sha in (created_attachments or ())],
        "created_records": {str(k): [str(x) for x in (v or [])] for k, v in (created_records or {}).items()},
        "business_keys": [str(x) for x in (business_keys or []) if x],
        "target_table": str(target_table or ""),
        "file_sha256": str(file_sha256 or "")[:80],
        "source_baseline": {
            "file_size": max(0, int(sb.get("file_size") or 0)),
            "file_mtime_ms": max(0, int(sb.get("file_mtime_ms") or 0)),
            "file_fingerprint": str(sb.get("file_fingerprint") or "")[:128],
            "file_sha256": _valid_sha_hex(sb.get("file_sha256")),
        } if sb else None,
    }
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                INSERT INTO t_upload_commit_watch (batch_id, item_id, ledger_code, claim_version, info)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (batch_id, item_id) DO UPDATE
                    SET ledger_code = EXCLUDED.ledger_code,
                        claim_version = EXCLUDED.claim_version,
                        info = EXCLUDED.info,
                        updated_at = now()
                """,
                (batch_id, item_id, ledger, int(claim_version or 0), json.dumps(info, ensure_ascii=False)),
            )
        conn.commit()
    return True


def resolve_upload_commit_watch(ledger, batch_id, item_id, timeout_ms=None):
    """有界重新核對一筆提交不明項目：原交易終結後鎖列核對版本、業務紀錄與附件。

    - committed：明細已是終態或可見資料，維持終態保護並清除 watch（不刪原件）
    - rolled_back：確認無任何本次寫入 → 明細轉 failed（可重試）、清理本次專屬孤兒附件、清除 watch
    - unknown：有界等待逾時或資料不一致保守保留，不宣稱已入帳、不可重試
    """
    ms = max(1, int(timeout_ms if timeout_ms is not None else UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS))
    try:
        pool = get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    "SELECT claim_version, info FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s",
                    (ledger, batch_id, item_id),
                )
                wrow = cur.fetchone()
                if not wrow:
                    return {"outcome": "none", "item": None, "batch": None}
                cur.execute(f"SET LOCAL lock_timeout = '{int(ms)}ms'")
                cur.execute(
                    "SELECT info, claim_version FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s FOR UPDATE",
                    (ledger, batch_id, item_id),
                )
                wrow = cur.fetchone()
                if not wrow:
                    return {"outcome": "none", "item": None, "batch": None}
                info = wrow.get("info") or {}
                watch_ver = int(wrow.get("claim_version") or info.get("claim_version") or 0)
                cur.execute(
                    f"SELECT {_ITEM_SELECT_COLS} FROM t_upload_batch_item WHERE ledger_code = %s AND batch_id = %s AND item_id = %s FOR UPDATE",
                    (ledger, batch_id, item_id),
                )
                irow = cur.fetchone()
                cur.execute(
                    f"SELECT {_BATCH_SELECT_COLS} FROM t_upload_batch WHERE ledger_code = %s AND batch_id = %s",
                    (ledger, batch_id),
                )
                brow = cur.fetchone()
                cleanup_paths = [str(a[0]) for a in (info.get("created_attachments") or []) if a]
                if not irow:
                    cur.execute("DELETE FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s", (ledger, batch_id, item_id))
                    conn.commit()
                    _unlink_quiet(cleanup_paths)
                    return {"outcome": "rolled_back", "item": None, "batch": _fmt_upload_batch_row(brow) if brow else None}
                status = irow.get("status") or ""
                final_ok = ("success", "duplicate", "needs_review")
                if status in final_ok:
                    cur.execute("DELETE FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s", (ledger, batch_id, item_id))
                    batch_out = _recompute_upload_batch_stats_cur(
                        cur, ledger, batch_id, mark_cancelled=False, keep_running=True
                    )
                    conn.commit()
                    return {
                        "outcome": "committed",
                        "item": _fmt_upload_item_row(irow),
                        "batch": batch_out or (_fmt_upload_batch_row(brow) if brow else None),
                    }
                cur_ver = int(irow.get("claim_version") or 0)
                any_att = False
                for a in (info.get("created_attachments") or []):
                    tok = a[1] if len(a) > 1 else ""
                    if not tok:
                        continue
                    cur.execute("SELECT 1 AS x FROM attachments WHERE ledger_code = %s AND token = %s LIMIT 1", (ledger, tok))
                    if cur.fetchone():
                        any_att = True
                        break
                rec_present = False
                if not any_att:
                    rec_present = _created_rows_present(cur, ledger, info.get("created_records") or {})
                if any_att or rec_present:
                    conn.rollback()
                    return {"outcome": "unknown", "item": _fmt_upload_item_row(irow), "batch": _fmt_upload_batch_row(brow) if brow else None}
                if cur_ver != watch_ver:
                    cur.execute("DELETE FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s", (ledger, batch_id, item_id))
                    batch_out = _recompute_upload_batch_stats_cur(
                        cur, ledger, batch_id, mark_cancelled=False, keep_running=True
                    )
                    conn.commit()
                    _unlink_quiet(cleanup_paths)
                    return {
                        "outcome": "rolled_back",
                        "item": _fmt_upload_item_row(irow),
                        "batch": batch_out or (_fmt_upload_batch_row(brow) if brow else None),
                    }
                if status == "running":
                    msg = "ERR_COMMIT_UNKNOWN｜提交核對已確認原交易回滾，未寫入任何資料，可重新重試"
                    hist = list(irow.get("attempt_history") or [])
                    hist.append(_build_attempt_entry(irow.get("retry_count"), "failed", "writing", msg))
                    if len(hist) > 20:
                        hist = hist[-20:]
                    watch_sha = str(info.get("file_sha256") or "")[:80]
                    base = info.get("source_baseline") if isinstance(info.get("source_baseline"), dict) else {}
                    base_sha = _valid_sha_hex(base.get("file_sha256"))
                    base_fp = str(base.get("file_fingerprint") or "")[:128]
                    use_base = bool(base_sha and base_fp)
                    base_size = max(0, int(base.get("file_size") or 0))
                    base_mtime = max(0, int(base.get("file_mtime_ms") or 0))
                    eff_sha = base_sha or watch_sha
                    cur.execute(
                        f"""
                        UPDATE t_upload_batch_item
                        SET status = 'failed', stage = 'writing', error_message = %s,
                            last_error = %s, last_error_at = now(), attempt_history = %s::jsonb,
                            review_data = %s::jsonb, lease_expires_at = NULL, finished_at = now(), updated_at = now(),
                            file_size = CASE WHEN %s THEN %s ELSE file_size END,
                            file_mtime_ms = CASE WHEN %s THEN %s ELSE file_mtime_ms END,
                            file_fingerprint = CASE WHEN %s THEN %s ELSE file_fingerprint END,
                            file_sha256 = CASE WHEN %s <> '' THEN %s ELSE file_sha256 END
                        WHERE ledger_code = %s AND batch_id = %s AND item_id = %s
                        RETURNING {_ITEM_SELECT_COLS}
                        """,
                        (
                            msg, msg, json.dumps(hist, ensure_ascii=False),
                            json.dumps({"reason": "commit_confirmed_rollback", "message": msg}, ensure_ascii=False),
                            use_base, base_size,
                            use_base, base_mtime,
                            use_base, base_fp,
                            eff_sha, eff_sha,
                            ledger, batch_id, item_id,
                        ),
                    )
                    irow2 = cur.fetchone()
                    _apply_batch_status_delta_cur(cur, ledger, batch_id, old_status="running", new_status="failed", keep_running=True)
                    batch_out = _recompute_upload_batch_stats_cur(cur, ledger, batch_id, mark_cancelled=False, keep_running=True)
                    cur.execute("DELETE FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s", (ledger, batch_id, item_id))
                    conn.commit()
                    _unlink_quiet(cleanup_paths)
                    return {
                        "outcome": "rolled_back",
                        "item": _fmt_upload_item_row(irow2) if irow2 else _fmt_upload_item_row(irow),
                        "batch": batch_out or (_fmt_upload_batch_row(brow) if brow else None),
                    }
                cur.execute("DELETE FROM t_upload_commit_watch WHERE ledger_code = %s AND batch_id = %s AND item_id = %s", (ledger, batch_id, item_id))
                batch_out = _recompute_upload_batch_stats_cur(
                    cur, ledger, batch_id, mark_cancelled=False, keep_running=True
                )
                conn.commit()
                _unlink_quiet(cleanup_paths)
                return {
                    "outcome": "rolled_back",
                    "item": _fmt_upload_item_row(irow),
                    "batch": batch_out or (_fmt_upload_batch_row(brow) if brow else None),
                }
    except psycopg.errors.LockNotAvailable:
        return {"outcome": "unknown", "item": None, "batch": None}
    except Exception:
        return {"outcome": "unknown", "item": None, "batch": None}


def run_upload_item_transaction(ledger, batch_id, item_id, work_fn, claim_version=None, source_baseline=None):
    """以單一原子 PostgreSQL 交易執行單檔入帳＋排他附件＋狀態更新。

    - 呼叫端必須傳入 claim_version（與 claim 取得的 claim_version 一致），過期工作寫回即回滾；
    - 提交前例外（明確回滾）：確定清理本次專屬排他建立的附件檔；
    - commit() 階段例外（結果不明）：以有界等待重新核對 item、版本、業務紀錄與附件；
      已提交直接視為成功；確認回滾則清理本次專屬檔並拋可重試錯誤；仍未知則寫入 watch 保留原件與識別，絕不刪除。
    """
    def _run():
        pool = get_pool()
        created_attachments = []
        commit_started = False
        tx = None
        res = None
        try:
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    _assert_single_ledger_write(cur, ledger)
                    tx = _UploadItemTx(cur, ledger, batch_id, item_id, claim_version=claim_version)
                    tx.source_baseline = source_baseline if isinstance(source_baseline, dict) else None
                    created_attachments = tx.created_attachments
                    res = work_fn(tx)
                commit_started = True
                conn.commit()
            return res, tx.item_snapshot, tx.batch_snapshot
        except Exception as exc:
            if not commit_started:
                _unlink_quiet([p for p, _t, _s in created_attachments])
                raise
            created_records = {str(k): list(v) for k, v in ((tx.created_records if tx else {}) or {}).items()}
            business_keys = list((tx.last_business_keys if tx else []) or [])
            target_table = (tx.last_target_table if tx else "") or ""
            outcome, v_item, v_batch = _verify_upload_tx_after_commit_error(
                ledger, batch_id, item_id, claim_version, created_attachments,
                created_records=created_records,
            )
            if outcome == "committed":
                return res, (v_item or (tx.item_snapshot if tx else None)), (v_batch or (tx.batch_snapshot if tx else None))
            if outcome == "rolled_back":
                _unlink_quiet([p for p, _t, _s in created_attachments])
                raise CommitRolledBackError("提交結果經有界重新核對，已確認原交易回滾且未寫入任何資料，可重新重試") from exc
            try:
                _watch_upload_commit_unknown(
                    ledger, batch_id, item_id, claim_version, created_attachments,
                    created_records=created_records, business_keys=business_keys, target_table=target_table,
                    file_sha256=(tx.source_file_sha256 if tx else ""),
                    source_baseline=(tx.source_baseline if tx else None),
                )
            except Exception:
                pass
            raise CommitOutcomeUnknownError(f"資料庫提交回應逾時或連線中斷，已保留原件與待核對識別：{str(exc)[:160]}") from exc

    return _retry_on_deadlock(_run)


# ==================== 收支管理（營業項目、會計科目、流水帳與憑證附件） ====================

DEFAULT_CF_PROJECTS = (
    ("A", "刷單/測評", 10),
    ("B", "待分帳", 20),
    ("C", "辦公室", 30),
    ("E", "蝦皮", 40),
    ("F", "本鋪/批發", 50),
    ("G", "門市/批發", 60),
    ("H", "三和倉庫", 70),
    ("I", "電商", 80),
    ("J", "備貨", 90),
    ("K", "嘉義貼單", 100),
    ("L", "倉儲項目", 110),
    ("M", "線下", 120),
    ("N", "直播", 130),
    ("O", "酷彭", 140),
    ("P", "系統", 150),
    ("Y", "其他雜項", 160),
)

DEFAULT_CF_SUBJECTS = (
    ("A001", "取貨代付", "A", 10, "both"),
    ("A002", "刷單/測評", "A", 20, "both"),
    ("A003", "暫無", "A", 30, "both"),
    ("A004", "嘉義貼單", "A", 40, "both"),
    ("B001", "平分帳務", "B", 50, "expense"),
    ("B002", "平分燃料費", "B", 60, "expense"),
    ("C001", "辦公室", "C", 70, "expense"),
    ("C002", "辦公室人事費用", "C", 80, "expense"),
    ("C003", "辦公室裝潢花費", "C", 90, "expense"),
    ("C004", "西平路-裝潢/裝修", "C", 100, "expense"),
    ("E001", "蝦皮管銷", "E", 110, "expense"),
    ("E002", "蝦皮稅金", "E", 120, "expense"),
    ("E003", "蝦皮匯差", "E", 130, "both"),
    ("E004", "蝦皮買手", "E", 140, "both"),
    ("E005", "蝦皮雜支", "E", 150, "expense"),
    ("E006", "蝦皮信用卡充值", "E", 160, "expense"),
    ("E007", "蝦皮物流", "E", 170, "expense"),
    ("F001", "本鋪/網購", "F", 180, "both"),
    ("G001", "門市/水門店", "G", 190, "both"),
    ("G002", "門市/廈門店", "G", 200, "both"),
    ("H001", "三和倉庫", "H", 210, "both"),
    ("I001", "電商", "I", 220, "both"),
    ("J001", "備貨/空衣", "J", 230, "expense"),
    ("J002", "備貨/耗材/自黏袋", "J", 240, "expense"),
    ("J003", "備貨/耗材/快遞袋", "J", 250, "expense"),
    ("J004", "備貨/耗材/DTF(轉印機)", "J", 260, "expense"),
    ("J005", "備貨/耗材/DTF(直噴機)", "J", 270, "expense"),
    ("L001", "代印代發", "L", 280, "both"),
    ("L002", "現貨倉儲", "L", 290, "both"),
    ("L003", "客製服飾/團體服", "L", 300, "both"),
    ("M001", "線下", "M", 310, "both"),
    ("M002", "線下運費", "M", 320, "expense"),
    ("N001", "直播", "N", 330, "both"),
    ("O001", "酷彭", "O", 340, "both"),
    ("P001", "系統", "P", 350, "both"),
    ("Y001", "其他暫付", "Y", 360, "both"),
    ("Y002", "其他人事費用", "Y", 370, "expense"),
)

CF_TXN_TYPES = ("支出", "收入")
CF_TXN_SCOPES = {
    "expense": "僅限支出",
    "income": "僅限收入",
    "both": "收支皆可",
}
CF_VOUCHER_TYPES = ("無", "收據", "發票")
CF_CHANNELS = ("零用金", "信用卡", "存/匯", "現金", "支付寶", "其他")
CF_PAYERS = ("BOSS", "岑", "A")
CF_OPTION_TYPES = {
    "payer": ("支付人", "payer", CF_PAYERS),
    "channel": ("金流", "channel", CF_CHANNELS),
    "voucher": ("憑證", "voucher", CF_VOUCHER_TYPES),
}
CF_ALLOWED_ATT_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf"})
CF_MAX_ATT_BYTES = 15 * 1024 * 1024
CF_MAX_ATT_PER_ENTRY = 10


def _cf_clean_code(raw, max_len=20, label="代碼"):
    s = re.sub(r"\s+", "", str(raw or "")).upper()
    if not s:
        raise ValueError(f"{label}不可為空")
    if len(s) > max_len:
        raise ValueError(f"{label}長度不可超過 {max_len} 字元")
    if not re.fullmatch(r"[A-Z0-9_\-]+", s):
        raise ValueError(f"{label}僅限英文字母、數字、底線或連字號")
    return s, s.lower()


def _cf_clean_name(raw, max_len=60, label="名稱"):
    s = re.sub(r"[\s\u3000\u00a0\u202f]+", " ", str(raw or "")).strip()
    if not s:
        raise ValueError(f"{label}不可為空")
    if len(s) > max_len:
        raise ValueError(f"{label}長度不可超過 {max_len} 字元")
    return s


def _cf_clean_sort(raw, default=100):
    if raw is None or raw == "":
        return default
    try:
        n = int(str(raw).strip())
    except (ValueError, TypeError):
        raise ValueError("排序必須為整數")
    if n < 0 or n > 999999:
        raise ValueError("排序須介於 0 與 999999 之間")
    return n


def _cf_clean_txn_scope(raw, default="both"):
    s = str(raw if raw is not None else default).strip().lower()
    if not s:
        s = default
    if s not in CF_TXN_SCOPES:
        raise ValueError("收支屬性僅支援：expense（僅限支出）、income（僅限收入）、both（收支皆可）")
    return s


def _assert_cf_subject_scope(subj, txn_type):
    if not subj:
        return
    scope = str(subj.get("txn_scope") or "both").strip().lower()
    lbl = f"{subj.get('code') or ''}{subj.get('name') or ''}"
    if scope == "expense" and txn_type != "支出":
        raise ValueError(f"會計科目「{lbl}」限定為「僅限支出」，不可記為「{txn_type}」")
    if scope == "income" and txn_type != "收入":
        raise ValueError(f"會計科目「{lbl}」限定為「僅限收入」，不可記為「{txn_type}」")


def _ensure_cf_seeded_cur(cur, ledger):
    """首次使用收支管理時，以交易鎖一次性預載預設營業項目、會計科目與記帳選項主檔。"""
    cur.execute("SELECT 1 FROM t_cf_project WHERE ledger_code = %s LIMIT 1", (ledger,))
    has_proj = cur.fetchone() is not None
    cur.execute("SELECT 1 FROM t_cf_subject WHERE ledger_code = %s LIMIT 1", (ledger,))
    has_subj = cur.fetchone() is not None
    cur.execute("SELECT DISTINCT opt_type FROM t_cf_option WHERE ledger_code = %s", (ledger,))
    have_opts = {r["opt_type"] for r in cur.fetchall()}
    missing_opts = [ot for ot in CF_OPTION_TYPES if ot not in have_opts]
    if has_proj and has_subj and not missing_opts:
        return False

    acquire_business_locks(cur, ledger, [("cf_seed", ledger)])
    seeded = False
    cur.execute("SELECT 1 FROM t_cf_project WHERE ledger_code = %s LIMIT 1", (ledger,))
    if cur.fetchone() is None:
        for code, name, sort_order in DEFAULT_CF_PROJECTS:
            cur.execute(
                """
                INSERT INTO t_cf_project (record_id, ledger_code, code, norm_code, name, sort_order, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                ON CONFLICT DO NOTHING
                """,
                (_new_rid(), ledger, code, code.lower(), name, sort_order),
            )
        seeded = True

    cur.execute("SELECT 1 FROM t_cf_subject WHERE ledger_code = %s LIMIT 1", (ledger,))
    if cur.fetchone() is None:
        for code, name, proj_code, sort_order, txn_scope in DEFAULT_CF_SUBJECTS:
            cur.execute(
                """
                INSERT INTO t_cf_subject (record_id, ledger_code, code, norm_code, name, project_code, txn_scope, sort_order, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE)
                ON CONFLICT DO NOTHING
                """,
                (_new_rid(), ledger, code, code.lower(), name, proj_code, txn_scope, sort_order),
            )
        seeded = True

    for ot, (_lbl, _col, defaults) in CF_OPTION_TYPES.items():
        cur.execute(
            "SELECT 1 FROM t_cf_option WHERE ledger_code = %s AND opt_type = %s LIMIT 1",
            (ledger, ot),
        )
        if cur.fetchone() is None:
            for idx, nm in enumerate(defaults, start=1):
                cur.execute(
                    """
                    INSERT INTO t_cf_option (record_id, ledger_code, opt_type, name, norm_name, sort_order, is_active)
                    VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT DO NOTHING
                    """,
                    (_new_rid(), ledger, ot, nm, nm.lower(), idx * 10),
                )
            seeded = True
    return seeded


def _fmt_cf_entry_row(row):
    atts = row.get("attachments")
    if not isinstance(atts, list):
        atts = []
    amt = row.get("amount")
    orig_amt = row.get("orig_amt")
    fx_rate = row.get("fx_rate")
    pcode = row.get("project_code") or ""
    pname = row.get("project_name") or ""
    return {
        "record_id": row.get("record_id") or "",
        "seq": int(row.get("seq") or 0),
        "ym": row.get("ym_key") or "",
        "date": row.get("entry_date") or "",
        "project_code": pcode,
        "project_name": pname,
        "project_label": f"{pcode}{pname}" if pname else pcode,
        "subject_record_id": row.get("subject_record_id") or "",
        "subject_code": row.get("subject_code") or "",
        "subject_name": row.get("subject_name") or "",
        "subject_label": f"{row.get('subject_code') or ''}{row.get('subject_name') or ''}",
        "summary": row.get("summary") or "",
        "voucher": row.get("voucher") or "無",
        "txn_type": row.get("txn_type") or "支出",
        "amount": round(float(amt), 2) if amt is not None else 0.0,
        "orig_cur": row.get("orig_cur") or "",
        "orig_amt": round(float(orig_amt), 2) if orig_amt is not None else None,
        "fx_rate": round(float(fx_rate), 6) if fx_rate is not None else None,
        "channel": row.get("channel") or "零用金",
        "vendor": row.get("vendor") or "",
        "payer": row.get("payer") or "",
        "note": row.get("note") or "",
        "client_request_id": row.get("client_request_id") or "",
        "attachments": atts,
        "created_at": _fmt_ts(row.get("created_at")),
        "updated_at": _fmt_ts(row.get("updated_at")),
    }


def count_legacy_expenses(ledger):
    """查詢舊版「17 雜支帳本」筆數，供收支管理頁顯示舊帳查閱提示。"""
    if not (ledger or "").strip():
        return 0
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM t_17_expense WHERE ledger_code = %s", (ledger,))
            row = cur.fetchone()
    return int((row or {}).get("cnt") or 0)


def list_cf_projects(ledger, include_inactive=False):
    """列出收支管理營業項目清單（附旗下啟用科目數與歷史流水引用數）。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            seeded = _ensure_cf_seeded_cur(cur, ledger)
            if seeded:
                conn.commit()
            where = "ledger_code = %s" if include_inactive else "ledger_code = %s AND is_active = TRUE"
            cur.execute(
                f"""
                SELECT record_id, code, name, sort_order, is_active, created_at, updated_at
                FROM t_cf_project
                WHERE {where}
                ORDER BY sort_order ASC, code ASC
                """,
                (ledger,),
            )
            rows = cur.fetchall()
            cur.execute(
                """
                SELECT project_code, COUNT(*) AS cnt
                FROM t_cf_subject
                WHERE ledger_code = %s AND is_active = TRUE
                GROUP BY project_code
                """,
                (ledger,),
            )
            subj_cnt = {r["project_code"]: int(r["cnt"] or 0) for r in cur.fetchall()}
            cur.execute(
                """
                SELECT project_code, COUNT(*) AS cnt
                FROM t_cf_entry
                WHERE ledger_code = %s
                GROUP BY project_code
                """,
                (ledger,),
            )
            entry_cnt = {r["project_code"]: int(r["cnt"] or 0) for r in cur.fetchall()}

    items = []
    for r in rows:
        code = r["code"]
        items.append({
            "record_id": r["record_id"],
            "code": code,
            "name": r["name"],
            "label": f"{code}{r['name']}",
            "sort_order": int(r["sort_order"] or 100),
            "is_active": bool(r["is_active"]),
            "subject_count": subj_cnt.get(code, 0),
            "usage_count": entry_cnt.get(code, 0),
            "created_at": _fmt_ts(r.get("created_at")),
            "updated_at": _fmt_ts(r.get("updated_at")),
        })
    return {"ok": True, "items": items}


def create_cf_project(ledger, code, name, sort_order=100, operator="管理者"):
    code_clean, norm = _cf_clean_code(code, max_len=10, label="項目代號")
    name_clean = _cf_clean_name(name, max_len=40, label="營業項目名稱")
    sort_val = _cf_clean_sort(sort_order, 100)
    rid = _new_rid()
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            _ensure_cf_seeded_cur(cur, ledger)
            acquire_business_locks(cur, ledger, [("cf_project_code", norm)])
            cur.execute(
                "SELECT 1 FROM t_cf_project WHERE ledger_code = %s AND norm_code = %s AND is_active = TRUE LIMIT 1",
                (ledger, norm),
            )
            if cur.fetchone():
                raise ValueError(f"項目代號「{code_clean}」已存在")
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM t_cf_entry WHERE ledger_code = %s AND LOWER(project_code) = %s",
                (ledger, norm),
            )
            hist_cnt = int((cur.fetchone() or {}).get("cnt") or 0)
            if hist_cnt > 0:
                raise ValueError(f"項目代號「{code_clean}」已有 {hist_cnt} 筆歷史收支紀錄，為保護歷史帳務歸屬不可重複使用，請改用新代號")
            cur.execute(
                """
                INSERT INTO t_cf_project (record_id, ledger_code, code, norm_code, name, sort_order, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                RETURNING record_id, code, name, sort_order, is_active, created_at, updated_at
                """,
                (rid, ledger, code_clean, norm, name_clean, sort_val),
            )
            row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                VALUES (%s, '收支科目管理', %s, 'CREATE', '', %s, %s, %s)
                """,
                (ledger, rid, who, f"新增營業項目：{code_clean} {name_clean}",
                 Jsonb({"code": code_clean, "name": name_clean, "sort_order": sort_val})),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {
        "ok": True,
        "item": {
            "record_id": row["record_id"],
            "code": row["code"],
            "name": row["name"],
            "label": f"{row['code']}{row['name']}",
            "sort_order": int(row["sort_order"] or 100),
            "is_active": True,
            "subject_count": 0,
            "usage_count": 0,
            "created_at": _fmt_ts(row.get("created_at")),
            "updated_at": _fmt_ts(row.get("updated_at")),
        },
    }


def update_cf_project(ledger, record_id, name=None, sort_order=None, operator="管理者"):
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少項目 record_id")
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, code, name, sort_order, is_active
                FROM t_cf_project
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old = cur.fetchone()
            if not old:
                raise LookupError("找不到此啟用中的營業項目")
            new_name = _cf_clean_name(name, max_len=40, label="營業項目名稱") if name is not None else old["name"]
            new_sort = _cf_clean_sort(sort_order, int(old["sort_order"] or 100)) if sort_order is not None else int(old["sort_order"] or 100)
            cur.execute(
                """
                UPDATE t_cf_project
                SET name = %s, sort_order = %s, updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                RETURNING record_id, code, name, sort_order, is_active, created_at, updated_at
                """,
                (new_name, new_sort, ledger, rid),
            )
            row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
                VALUES (%s, '收支科目管理', %s, 'UPDATE', '', %s, %s, %s, %s)
                """,
                (
                    ledger, rid, who, f"修改營業項目：{old['code']} {new_name}",
                    Jsonb({"code": old["code"], "name": old["name"], "sort_order": int(old["sort_order"] or 100)}),
                    Jsonb({"code": row["code"], "name": row["name"], "sort_order": int(row["sort_order"] or 100)}),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {
        "ok": True,
        "item": {
            "record_id": row["record_id"],
            "code": row["code"],
            "name": row["name"],
            "label": f"{row['code']}{row['name']}",
            "sort_order": int(row["sort_order"] or 100),
            "is_active": True,
            "created_at": _fmt_ts(row.get("created_at")),
            "updated_at": _fmt_ts(row.get("updated_at")),
        },
    }


def delete_cf_project(ledger, record_id, operator="管理者"):
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少項目 record_id")
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, code, name, sort_order
                FROM t_cf_project
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old = cur.fetchone()
            if not old:
                raise LookupError("找不到此啟用中的營業項目")
            cur.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM t_cf_subject
                WHERE ledger_code = %s AND project_code = %s AND is_active = TRUE
                """,
                (ledger, old["code"]),
            )
            active_sub = int((cur.fetchone() or {}).get("cnt") or 0)
            if active_sub > 0:
                raise ValueError(f"項目「{old['code']} {old['name']}」底下仍有 {active_sub} 個啟用中的會計科目，請先停用或調整科目歸屬")
            cur.execute(
                """
                UPDATE t_cf_project
                SET is_active = FALSE, deleted_at = now(), updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                """,
                (ledger, rid),
            )
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                VALUES (%s, '收支科目管理', %s, 'DELETE', '', %s, %s, %s)
                """,
                (ledger, rid, who, f"停用營業項目：{old['code']} {old['name']}",
                 Jsonb({"code": old["code"], "name": old["name"]})),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "record_id": rid, "code": old["code"]}


def list_cf_subjects(ledger, include_inactive=False):
    """列出收支管理會計科目清單（附所屬營業項目名稱與歷史流水引用數）。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            seeded = _ensure_cf_seeded_cur(cur, ledger)
            if seeded:
                conn.commit()
            cur.execute(
                "SELECT code, name FROM t_cf_project WHERE ledger_code = %s ORDER BY is_active DESC, sort_order ASC",
                (ledger,),
            )
            proj_map = {}
            for p in cur.fetchall():
                proj_map.setdefault(p["code"], p["name"])

            where = "ledger_code = %s" if include_inactive else "ledger_code = %s AND is_active = TRUE"
            cur.execute(
                f"""
                SELECT record_id, code, name, project_code, txn_scope, sort_order, is_active, created_at, updated_at
                FROM t_cf_subject
                WHERE {where}
                ORDER BY sort_order ASC, code ASC
                """,
                (ledger,),
            )
            rows = cur.fetchall()
            cur.execute(
                """
                SELECT subject_record_id, project_code, subject_code, subject_name, COUNT(*) AS cnt
                FROM t_cf_entry
                WHERE ledger_code = %s
                GROUP BY subject_record_id, project_code, subject_code, subject_name
                """,
                (ledger,),
            )
            usage_by_rid = {}
            usage_by_snap = {}
            for er in cur.fetchall():
                c_val = int(er["cnt"] or 0)
                srid = str(er.get("subject_record_id") or "").strip()
                if srid:
                    usage_by_rid[srid] = usage_by_rid.get(srid, 0) + c_val
                else:
                    skey = (er.get("project_code") or "", er.get("subject_code") or "", er.get("subject_name") or "")
                    usage_by_snap[skey] = usage_by_snap.get(skey, 0) + c_val

    items = []
    for r in rows:
        code = r["code"]
        pcode = r["project_code"]
        pname = proj_map.get(pcode, "")
        scope = r.get("txn_scope") or "both"
        u_cnt = usage_by_rid.get(r["record_id"], 0) + usage_by_snap.get((pcode, code, r["name"]), 0)
        items.append({
            "record_id": r["record_id"],
            "code": code,
            "name": r["name"],
            "label": f"{code}{r['name']}",
            "project_code": pcode,
            "project_name": pname,
            "project_label": f"{pcode}{pname}" if pname else pcode,
            "txn_scope": scope,
            "txn_scope_label": CF_TXN_SCOPES.get(scope, "收支皆可"),
            "sort_order": int(r["sort_order"] or 100),
            "is_active": bool(r["is_active"]),
            "usage_count": u_cnt,
            "created_at": _fmt_ts(r.get("created_at")),
            "updated_at": _fmt_ts(r.get("updated_at")),
        })
    return {"ok": True, "items": items}


def create_cf_subject(ledger, code, name, project_code, sort_order=100, txn_scope="both", operator="管理者"):
    code_clean, norm = _cf_clean_code(code, max_len=20, label="科目代碼")
    name_clean = _cf_clean_name(name, max_len=60, label="科目名稱")
    pcode_clean, pnorm = _cf_clean_code(project_code, max_len=10, label="歸屬項目代號")
    sort_val = _cf_clean_sort(sort_order, 100)
    scope_val = _cf_clean_txn_scope(txn_scope, "both")
    rid = _new_rid()
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            _ensure_cf_seeded_cur(cur, ledger)
            acquire_business_locks(cur, ledger, [("cf_subject_code", norm)])
            cur.execute(
                """
                SELECT code, name FROM t_cf_project
                WHERE ledger_code = %s AND norm_code = %s AND is_active = TRUE
                FOR SHARE
                """,
                (ledger, pnorm),
            )
            proj = cur.fetchone()
            if not proj:
                raise ValueError(f"找不到啟用中的營業項目「{pcode_clean}」")
            cur.execute(
                "SELECT 1 FROM t_cf_subject WHERE ledger_code = %s AND norm_code = %s AND is_active = TRUE LIMIT 1",
                (ledger, norm),
            )
            if cur.fetchone():
                raise ValueError(f"科目代碼「{code_clean}」已存在")
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM t_cf_entry WHERE ledger_code = %s AND LOWER(subject_code) = %s",
                (ledger, norm),
            )
            hist_cnt = int((cur.fetchone() or {}).get("cnt") or 0)
            if hist_cnt > 0:
                raise ValueError(f"科目代碼「{code_clean}」已有 {hist_cnt} 筆歷史收支紀錄，為保護歷史帳務歸屬不可重複使用，請改用新代碼")
            cur.execute(
                """
                INSERT INTO t_cf_subject (record_id, ledger_code, code, norm_code, name, project_code, txn_scope, sort_order, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE)
                RETURNING record_id, code, name, project_code, txn_scope, sort_order, is_active, created_at, updated_at
                """,
                (rid, ledger, code_clean, norm, name_clean, proj["code"], scope_val, sort_val),
            )
            row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                VALUES (%s, '收支科目管理', %s, 'CREATE', '', %s, %s, %s)
                """,
                (ledger, rid, who, f"新增會計科目：{code_clean}{name_clean}（歸屬 {proj['code']}，{CF_TXN_SCOPES[scope_val]}）",
                 Jsonb({"code": code_clean, "name": name_clean, "project_code": proj["code"], "txn_scope": scope_val, "sort_order": sort_val})),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {
        "ok": True,
        "item": {
            "record_id": row["record_id"],
            "code": row["code"],
            "name": row["name"],
            "label": f"{row['code']}{row['name']}",
            "project_code": row["project_code"],
            "project_name": proj["name"],
            "project_label": f"{proj['code']}{proj['name']}",
            "txn_scope": row["txn_scope"],
            "txn_scope_label": CF_TXN_SCOPES.get(row["txn_scope"], "收支皆可"),
            "sort_order": int(row["sort_order"] or 100),
            "is_active": True,
            "usage_count": 0,
            "created_at": _fmt_ts(row.get("created_at")),
            "updated_at": _fmt_ts(row.get("updated_at")),
        },
    }


def update_cf_subject(ledger, record_id, name=None, project_code=None, sort_order=None, txn_scope=None, operator="管理者"):
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少科目 record_id")
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, code, name, project_code, txn_scope, sort_order
                FROM t_cf_subject
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old = cur.fetchone()
            if not old:
                raise LookupError("找不到此啟用中的會計科目")
            new_name = _cf_clean_name(name, max_len=60, label="科目名稱") if name is not None else old["name"]
            new_sort = _cf_clean_sort(sort_order, int(old["sort_order"] or 100)) if sort_order is not None else int(old["sort_order"] or 100)
            new_scope = _cf_clean_txn_scope(txn_scope, old.get("txn_scope") or "both") if txn_scope is not None else (old.get("txn_scope") or "both")
            new_pcode = old["project_code"]
            if project_code is not None and str(project_code).strip():
                pcode_clean, pnorm = _cf_clean_code(project_code, max_len=10, label="歸屬項目代號")
                cur.execute(
                    """
                    SELECT code, name FROM t_cf_project
                    WHERE ledger_code = %s AND norm_code = %s AND is_active = TRUE
                    FOR SHARE
                    """,
                    (ledger, pnorm),
                )
                proj = cur.fetchone()
                if not proj:
                    raise ValueError(f"找不到啟用中的營業項目「{pcode_clean}」")
                new_pcode = proj["code"]
            cur.execute(
                """
                UPDATE t_cf_subject
                SET name = %s, project_code = %s, txn_scope = %s, sort_order = %s, updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                RETURNING record_id, code, name, project_code, txn_scope, sort_order, is_active, created_at, updated_at
                """,
                (new_name, new_pcode, new_scope, new_sort, ledger, rid),
            )
            row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
                VALUES (%s, '收支科目管理', %s, 'UPDATE', '', %s, %s, %s, %s)
                """,
                (
                    ledger, rid, who, f"修改會計科目：{old['code']}{new_name}（歸屬 {new_pcode}，{CF_TXN_SCOPES[new_scope]}）",
                    Jsonb({"code": old["code"], "name": old["name"], "project_code": old["project_code"], "txn_scope": old.get("txn_scope") or "both", "sort_order": int(old["sort_order"] or 100)}),
                    Jsonb({"code": row["code"], "name": row["name"], "project_code": row["project_code"], "txn_scope": row["txn_scope"], "sort_order": int(row["sort_order"] or 100)}),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {
        "ok": True,
        "item": {
            "record_id": row["record_id"],
            "code": row["code"],
            "name": row["name"],
            "label": f"{row['code']}{row['name']}",
            "project_code": row["project_code"],
            "txn_scope": row["txn_scope"],
            "txn_scope_label": CF_TXN_SCOPES.get(row["txn_scope"], "收支皆可"),
            "sort_order": int(row["sort_order"] or 100),
            "is_active": True,
            "created_at": _fmt_ts(row.get("created_at")),
            "updated_at": _fmt_ts(row.get("updated_at")),
        },
    }


def delete_cf_subject(ledger, record_id, operator="管理者"):
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少科目 record_id")
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, code, name, project_code
                FROM t_cf_subject
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old = cur.fetchone()
            if not old:
                raise LookupError("找不到此啟用中的會計科目")
            cur.execute(
                """
                SELECT COUNT(*) AS cnt FROM t_cf_entry
                WHERE ledger_code = %s
                  AND (subject_record_id = %s
                       OR (subject_record_id = '' AND project_code = %s AND subject_code = %s AND subject_name = %s))
                """,
                (ledger, rid, old["project_code"], old["code"], old["name"]),
            )
            usage = int((cur.fetchone() or {}).get("cnt") or 0)
            cur.execute(
                """
                UPDATE t_cf_subject
                SET is_active = FALSE, deleted_at = now(), updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                """,
                (ledger, rid),
            )
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                VALUES (%s, '收支科目管理', %s, 'DELETE', '', %s, %s, %s)
                """,
                (ledger, rid, who, f"停用會計科目：{old['code']}{old['name']}（保留歷史帳目 {usage} 筆）",
                 Jsonb({"code": old["code"], "name": old["name"], "project_code": old["project_code"], "usage_count": usage})),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "record_id": rid, "code": old["code"], "usage_count": usage}


def list_cf_entries(ledger):
    """列出帳套內所有收支流水帳（最新日期與序號優先）。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            seeded = _ensure_cf_seeded_cur(cur, ledger)
            if seeded:
                conn.commit()
            cur.execute(
                """
                SELECT record_id, seq, ym_key, entry_date, project_code, project_name,
                       subject_record_id, subject_code, subject_name,
                       summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                       channel, vendor, payer, note, client_request_id, attachments, created_at, updated_at
                FROM t_cf_entry
                WHERE ledger_code = %s
                ORDER BY entry_date DESC, seq DESC
                """,
                (ledger,),
            )
            rows = cur.fetchall()
    return [_fmt_cf_entry_row(r) for r in rows]


def _cf_lookup_project_name(cur, ledger, project_code):
    pcode = str(project_code or "").strip()
    if not pcode:
        return ""
    cur.execute(
        """
        SELECT name FROM t_cf_project
        WHERE ledger_code = %s AND code = %s
        ORDER BY is_active DESC, updated_at DESC
        LIMIT 1
        """,
        (ledger, pcode),
    )
    row = cur.fetchone()
    return (row or {}).get("name") or ""


def _cf_dec_norm_str(v, places):
    if v is None or str(v).strip() == "":
        return ""
    q = Decimal("1" if places <= 0 else f"0.{'0' * (places - 1)}1")
    return str(Decimal(str(v)).quantize(q, rounding=ROUND_HALF_UP))


def _cf_request_fingerprint(data):
    """計算收支新增請求的正規化內容指紋（SHA-256），用於辨識同 ID 重送或內容衝突。"""
    canon = {
        "ym_key": str(data.get("ym_key") or "").strip(),
        "entry_date": str(data.get("entry_date") or "").strip(),
        "project_code": str(data.get("project_code") or "").strip().upper(),
        "subject_code": str(data.get("subject_code") or "").strip().upper(),
        "txn_type": str(data.get("txn_type") or "").strip(),
        "amount": _cf_dec_norm_str(data.get("amount"), 2),
        "orig_cur": str(data.get("orig_cur") or "").strip().upper(),
        "orig_amt": _cf_dec_norm_str(data.get("orig_amt"), 2),
        "fx_rate": _cf_dec_norm_str(data.get("fx_rate"), 6),
        "voucher": str(data.get("voucher") or "").strip(),
        "channel": str(data.get("channel") or "").strip(),
        "summary": str(data.get("summary") or "").strip(),
        "vendor": str(data.get("vendor") or "").strip(),
        "payer": str(data.get("payer") or "").strip(),
        "note": str(data.get("note") or "").strip(),
    }
    raw = json.dumps(canon, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cf_row_matches_request(ex_row, data, req_fp):
    stored_fp = str(ex_row.get("request_fingerprint") or "").strip()
    if stored_fp and req_fp:
        return stored_fp == req_fp
    # 舊版已入庫但無 request_fingerprint 時，逐欄比對正規化內容
    req_proj = str(data.get("project_code") or "").strip().upper()
    if req_proj and str(ex_row.get("project_code") or "").strip().upper() != req_proj:
        return False
    checks = (
        (str(ex_row.get("ym_key") or "").strip(), str(data.get("ym_key") or "").strip()),
        (str(ex_row.get("entry_date") or "").strip(), str(data.get("entry_date") or "").strip()),
        (str(ex_row.get("subject_code") or "").strip().upper(), str(data.get("subject_code") or "").strip().upper()),
        (str(ex_row.get("txn_type") or "").strip(), str(data.get("txn_type") or "").strip()),
        (_cf_dec_norm_str(ex_row.get("amount"), 2), _cf_dec_norm_str(data.get("amount"), 2)),
        (str(ex_row.get("orig_cur") or "").strip().upper(), str(data.get("orig_cur") or "").strip().upper()),
        (_cf_dec_norm_str(ex_row.get("orig_amt"), 2), _cf_dec_norm_str(data.get("orig_amt"), 2)),
        (_cf_dec_norm_str(ex_row.get("fx_rate"), 6), _cf_dec_norm_str(data.get("fx_rate"), 6)),
        (str(ex_row.get("voucher") or "").strip(), str(data.get("voucher") or "").strip()),
        (str(ex_row.get("channel") or "").strip(), str(data.get("channel") or "").strip()),
        (str(ex_row.get("summary") or "").strip(), str(data.get("summary") or "").strip()),
        (str(ex_row.get("vendor") or "").strip(), str(data.get("vendor") or "").strip()),
        (str(ex_row.get("payer") or "").strip(), str(data.get("payer") or "").strip()),
        (str(ex_row.get("note") or "").strip(), str(data.get("note") or "").strip()),
    )
    return all(a == b for a, b in checks)


def _cf_idempotency_conflict_msg(ex_row, data):
    old_amt = _cf_dec_norm_str(ex_row.get("amount"), 2)
    new_amt = _cf_dec_norm_str(data.get("amount"), 2)
    return (
        f"請求識別碼（client_request_id）已被先前的不同收支內容使用"
        f"（原紀錄 {ex_row.get('subject_code') or ''} {old_amt} 元，本次 {data.get('subject_code') or ''} {new_amt} 元），"
        f"本次內容未寫入；請先查核既有明細，若要另記一筆請使用新的請求。"
    )


def create_cf_entry(ledger, data, operator="管理者"):
    """單一交易原子新增收支流水紀錄（含冪等請求 ID 與內容指紋比對、月度關帳檢核、科目歸屬核對、快照與稽核留痕）。"""
    if not (ledger or "").strip():
        raise ValueError("缺少帳套代號 ledger_code")
    who = (operator or "管理者").strip() or "管理者"
    rid = _new_rid()
    ym = str(data.get("ym_key") or "").strip()
    subj_code, subj_norm = _cf_clean_code(data.get("subject_code"), max_len=20, label="會計科目")
    req_proj = str(data.get("project_code") or "").strip().upper()
    req_srid = str(data.get("subject_record_id") or "").strip()
    client_req_id = str(data.get("client_request_id") or "").strip()[:80]
    req_fp = _cf_request_fingerprint(data) if client_req_id else ""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            _ensure_cf_seeded_cur(cur, ledger)
            locks = [("cf_subject_code", subj_norm)]
            if client_req_id:
                locks.append(("cf_create_req", client_req_id))
            acquire_business_locks(cur, ledger, locks)

            if client_req_id:
                cur.execute(
                    """
                    SELECT record_id, seq, ym_key, entry_date, project_code, project_name,
                           subject_record_id, subject_code, subject_name,
                           summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                           channel, vendor, payer, note, client_request_id, request_fingerprint,
                           attachments, created_at, updated_at
                    FROM t_cf_entry
                    WHERE ledger_code = %s AND client_request_id = %s
                    LIMIT 1
                    """,
                    (ledger, client_req_id),
                )
                ex_row = cur.fetchone()
                if ex_row:
                    if not _cf_row_matches_request(ex_row, data, req_fp):
                        raise IdempotencyConflictError(_cf_idempotency_conflict_msg(ex_row, data))
                    out_item = _fmt_cf_entry_row(ex_row)
                    out_item["idempotent_replay"] = True
                    return out_item

            _assert_not_locked(cur, ledger, "收支帳本", [{"結算年月": ym}])
            if req_srid:
                cur.execute(
                    """
                    SELECT record_id, code, name, project_code, txn_scope
                    FROM t_cf_subject
                    WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                    FOR SHARE
                    """,
                    (ledger, req_srid),
                )
                subj = cur.fetchone()
                if not subj:
                    raise ValueError(f"會計科目「{subj_code}」已停用或不存在，請重新整理後再選擇")
                if subj["code"].upper() != subj_code:
                    raise ValueError(f"會計科目識別與代碼「{subj_code}」不符，請重新整理後再選擇")
            else:
                cur.execute(
                    """
                    SELECT record_id, code, name, project_code, txn_scope
                    FROM t_cf_subject
                    WHERE ledger_code = %s AND norm_code = %s AND is_active = TRUE
                    FOR SHARE
                    """,
                    (ledger, subj_norm),
                )
                subj = cur.fetchone()
                if not subj:
                    raise ValueError(f"找不到啟用中的會計科目「{subj_code}」，請先至收支設定確認")
            if req_proj and subj["project_code"].upper() != req_proj:
                raise ValueError(
                    f"會計科目「{subj['code']}{subj['name']}」現行歸屬項目已變更為「{subj['project_code']}」，"
                    f"與表單所選項目「{req_proj}」不符，請重新整理並重新確認科目歸屬"
                )
            _assert_cf_subject_scope(subj, data["txn_type"])
            proj_name = _cf_lookup_project_name(cur, ledger, subj["project_code"])
            try:
                cur.execute(
                    """
                    INSERT INTO t_cf_entry (
                        record_id, ledger_code, ym_key, entry_date,
                        project_code, project_name, subject_record_id, subject_code, subject_name,
                        summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                        channel, vendor, payer, note, client_request_id, request_fingerprint, attachments
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '[]'::jsonb)
                    RETURNING record_id, seq, ym_key, entry_date, project_code, project_name,
                              subject_record_id, subject_code, subject_name,
                              summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                              channel, vendor, payer, note, client_request_id, attachments, created_at, updated_at
                    """,
                    (
                        rid, ledger, ym, data["entry_date"],
                        subj["project_code"], proj_name, subj["record_id"], subj["code"], subj["name"],
                        data["summary"], data["voucher"], data["txn_type"], data["amount"],
                        data.get("orig_cur") or "", data.get("orig_amt"), data.get("fx_rate"),
                        data["channel"], data.get("vendor") or "", data.get("payer") or "", data.get("note") or "",
                        client_req_id, req_fp,
                    ),
                )
            except psycopg.errors.UniqueViolation:
                conn.rollback()
                if client_req_id:
                    with conn.cursor() as cur2:
                        cur2.execute(
                            """
                            SELECT record_id, seq, ym_key, entry_date, project_code, project_name,
                                   subject_record_id, subject_code, subject_name,
                                   summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                                   channel, vendor, payer, note, client_request_id, request_fingerprint,
                                   attachments, created_at, updated_at
                            FROM t_cf_entry
                            WHERE ledger_code = %s AND client_request_id = %s
                            LIMIT 1
                            """,
                            (ledger, client_req_id),
                        )
                        ex_row = cur2.fetchone()
                        if ex_row:
                            if not _cf_row_matches_request(ex_row, data, req_fp):
                                raise IdempotencyConflictError(_cf_idempotency_conflict_msg(ex_row, data))
                            out_item = _fmt_cf_entry_row(ex_row)
                            out_item["idempotent_replay"] = True
                            return out_item
                raise
            row = cur.fetchone()
            item = _fmt_cf_entry_row(row)
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                VALUES (%s, '收支帳本', %s, 'CREATE', %s, %s, %s, %s)
                """,
                (
                    ledger, rid, ym, who,
                    f"新增收支：{item['txn_type']} {item['subject_label']} {item['amount']:,.2f}（{item['summary'][:30]}）",
                    Jsonb(item),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return item


def update_cf_entry(ledger, record_id, data, operator="管理者"):
    """單一交易原子修改收支流水（雙向檢核原/新月份關帳；區分沿用歷史快照與明確改選現行歸屬）。"""
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    who = (operator or "管理者").strip() or "管理者"
    new_ym = str(data.get("ym_key") or "").strip()
    subj_code, subj_norm = _cf_clean_code(data.get("subject_code"), max_len=20, label="會計科目")
    req_srid = str(data.get("subject_record_id") or "").strip()
    req_proj = str(data.get("project_code") or "").strip().upper()
    keep_snap_raw = data.get("keep_subject_snapshot")
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, seq, ym_key, entry_date, project_code, project_name,
                       subject_record_id, subject_code, subject_name,
                       summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                       channel, vendor, payer, note, client_request_id, attachments, created_at, updated_at
                FROM t_cf_entry
                WHERE ledger_code = %s AND record_id = %s
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old_row = cur.fetchone()
            if not old_row:
                raise LookupError("找不到此筆收支紀錄")
            old_item = _fmt_cf_entry_row(old_row)
            lock_rows = [{"結算年月": old_row["ym_key"]}]
            if new_ym != old_row["ym_key"]:
                lock_rows.append({"結算年月": new_ym})
            _assert_not_locked(cur, ledger, "收支帳本", lock_rows)

            old_srid = str(old_row.get("subject_record_id") or "").strip()
            old_proj = str(old_row.get("project_code") or "").strip().upper()
            old_scode = str(old_row.get("subject_code") or "").strip().upper()

            if keep_snap_raw is True:
                if subj_code != old_scode or (req_proj and req_proj != old_proj):
                    raise ValueError("科目或項目選擇與原歷史快照不一致，請重新選擇後再儲存")
                same_subject = True
            elif keep_snap_raw is False:
                # 使用者明確選取現行科目（包含科目已移轉至新項目後改選該新歸屬）
                same_subject = False
            else:
                # 舊版／直接 API 呼叫未傳 keep_subject_snapshot：僅在代碼、項目與識別碼均未變更（或未指定識別碼）時保留原快照
                same_subject = (
                    subj_code == old_scode
                    and (not req_proj or req_proj == old_proj)
                    and (not req_srid or req_srid == old_srid)
                )

            if same_subject:
                # 未更換科目：嚴格保留原流水的項目、科目名稱與穩定識別碼快照，絕不因同名代碼重用或移轉而改寫歸屬
                if data["txn_type"] != old_row["txn_type"]:
                    subj_for_scope = None
                    if old_srid:
                        cur.execute(
                            """
                            SELECT record_id, code, name, project_code, txn_scope
                            FROM t_cf_subject
                            WHERE ledger_code = %s AND record_id = %s
                            FOR SHARE
                            """,
                            (ledger, old_srid),
                        )
                        subj_for_scope = cur.fetchone()
                    if not subj_for_scope:
                        cur.execute(
                            """
                            SELECT record_id, code, name, project_code, txn_scope
                            FROM t_cf_subject
                            WHERE ledger_code = %s AND norm_code = %s AND project_code = %s AND is_active = TRUE
                            FOR SHARE
                            """,
                            (ledger, subj_norm, old_row["project_code"]),
                        )
                        subj_for_scope = cur.fetchone()
                    if subj_for_scope:
                        _assert_cf_subject_scope(subj_for_scope, data["txn_type"])
                final_proj = old_row["project_code"]
                final_proj_name = old_row.get("project_name") or ""
                final_srid = old_srid
                final_scode = old_row["subject_code"]
                final_sname = old_row["subject_name"]
            else:
                if req_srid:
                    cur.execute(
                        """
                        SELECT record_id, code, name, project_code, txn_scope
                        FROM t_cf_subject
                        WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                        FOR SHARE
                        """,
                        (ledger, req_srid),
                    )
                    subj = cur.fetchone()
                    if not subj:
                        raise ValueError(f"會計科目「{subj_code}」已停用或不存在，請重新整理後再選擇")
                    if subj["code"].upper() != subj_code:
                        raise ValueError(f"會計科目識別與代碼「{subj_code}」不符，請重新整理後再選擇")
                else:
                    cur.execute(
                        """
                        SELECT record_id, code, name, project_code, txn_scope
                        FROM t_cf_subject
                        WHERE ledger_code = %s AND norm_code = %s AND is_active = TRUE
                        FOR SHARE
                        """,
                        (ledger, subj_norm),
                    )
                    subj = cur.fetchone()
                    if not subj:
                        raise ValueError(f"找不到啟用中的會計科目「{subj_code}」")
                if req_proj and subj["project_code"].upper() != req_proj:
                    raise ValueError(
                        f"會計科目「{subj['code']}{subj['name']}」現行歸屬項目已變更為「{subj['project_code']}」，"
                        f"與所選項目「{req_proj}」不符，請重新整理後再選擇"
                    )
                _assert_cf_subject_scope(subj, data["txn_type"])
                final_proj = subj["project_code"]
                final_proj_name = _cf_lookup_project_name(cur, ledger, subj["project_code"])
                final_srid = subj["record_id"]
                final_scode = subj["code"]
                final_sname = subj["name"]

            cur.execute(
                """
                UPDATE t_cf_entry
                SET ym_key = %s, entry_date = %s,
                    project_code = %s, project_name = %s,
                    subject_record_id = %s, subject_code = %s, subject_name = %s,
                    summary = %s, voucher = %s, txn_type = %s, amount = %s,
                    orig_cur = %s, orig_amt = %s, fx_rate = %s,
                    channel = %s, vendor = %s, payer = %s, note = %s, updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                RETURNING record_id, seq, ym_key, entry_date, project_code, project_name,
                          subject_record_id, subject_code, subject_name,
                          summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                          channel, vendor, payer, note, client_request_id, attachments, created_at, updated_at
                """,
                (
                    new_ym, data["entry_date"],
                    final_proj, final_proj_name,
                    final_srid, final_scode, final_sname,
                    data["summary"], data["voucher"], data["txn_type"], data["amount"],
                    data.get("orig_cur") or "", data.get("orig_amt"), data.get("fx_rate"),
                    data["channel"], data.get("vendor") or "", data.get("payer") or "", data.get("note") or "",
                    ledger, rid,
                ),
            )
            row = cur.fetchone()
            item = _fmt_cf_entry_row(row)
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
                VALUES (%s, '收支帳本', %s, 'UPDATE', %s, %s, %s, %s, %s)
                """,
                (
                    ledger, rid, new_ym, who,
                    f"修改收支：{item['txn_type']} {item['subject_label']} {item['amount']:,.2f}",
                    Jsonb(old_item), Jsonb(item),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return item


def delete_cf_entry(ledger, record_id, operator="管理者"):
    """刪除收支流水紀錄（含關帳鎖檢查、稽核留痕與關聯憑證附件清理）。"""
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    who = (operator or "管理者").strip() or "管理者"
    unlink_paths = []
    root = storage_root().resolve()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, seq, ym_key, entry_date, project_code, subject_code, subject_name,
                       summary, voucher, txn_type, amount, orig_cur, orig_amt, fx_rate,
                       channel, vendor, payer, note, attachments, created_at, updated_at
                FROM t_cf_entry
                WHERE ledger_code = %s AND record_id = %s
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old_row = cur.fetchone()
            if not old_row:
                raise LookupError("找不到此筆收支紀錄")
            old_item = _fmt_cf_entry_row(old_row)
            _assert_not_locked(cur, ledger, "收支帳本", [{"結算年月": old_row["ym_key"]}])

            cur.execute(
                "SELECT storage_path FROM attachments WHERE ledger_code = %s AND table_name = '收支帳本' AND record_id = %s",
                (ledger, rid),
            )
            for ar in cur.fetchall():
                sp = ar.get("storage_path") or ""
                if sp:
                    cand = (root / sp).resolve()
                    try:
                        cand.relative_to(root)
                        unlink_paths.append(cand)
                    except ValueError:
                        pass
            cur.execute(
                "DELETE FROM attachments WHERE ledger_code = %s AND table_name = '收支帳本' AND record_id = %s",
                (ledger, rid),
            )
            cur.execute(
                "DELETE FROM t_cf_entry WHERE ledger_code = %s AND record_id = %s",
                (ledger, rid),
            )
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                VALUES (%s, '收支帳本', %s, 'DELETE', %s, %s, %s, %s)
                """,
                (
                    ledger, rid, old_row["ym_key"], who,
                    f"刪除收支：{old_item['txn_type']} {old_item['subject_label']} {old_item['amount']:,.2f}",
                    Jsonb(old_item),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    _unlink_quiet(unlink_paths)
    return {"ok": True, "record_id": rid}


def add_cf_attachment(ledger, record_id, filename, raw_bytes, mime="", operator="管理者"):
    """為收支流水紀錄上傳並排他歸檔憑證圖片／PDF（同步寫入 attachments 表與 t_cf_entry.attachments）。"""
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少 record_id")
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        raise ValueError("上傳檔案不可為空")
    if len(raw_bytes) > CF_MAX_ATT_BYTES:
        raise ValueError(f"單檔大小不可超過 {CF_MAX_ATT_BYTES // (1024 * 1024)} MB")
    raw_name = os.path.basename(str(filename or "").strip())
    ext = Path(raw_name).suffix.lower()
    if ext not in CF_ALLOWED_ATT_EXTS:
        raise ValueError("憑證僅支援 JPG、PNG、WEBP、GIF 圖片或 PDF 檔案")
    stem = _safe_path_seg(Path(raw_name).stem, fallback="憑證", max_len=60)
    disp = f"{stem}{ext}"
    sha = hashlib.sha256(raw_bytes).hexdigest()
    token = "att_" + secrets.token_hex(12)
    who = (operator or "管理者").strip() or "管理者"

    root = storage_root()
    abs_path = None
    commit_started = False
    pool = get_pool()
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                cur.execute(
                    """
                    SELECT ym_key, subject_code, attachments
                    FROM t_cf_entry
                    WHERE ledger_code = %s AND record_id = %s
                    FOR UPDATE
                    """,
                    (ledger, rid),
                )
                erow = cur.fetchone()
                if not erow:
                    raise LookupError("找不到對應的收支紀錄")
                ym = erow["ym_key"] or ""
                _assert_not_locked(cur, ledger, "收支帳本", [{"結算年月": ym}])
                cur_atts = erow.get("attachments") if isinstance(erow.get("attachments"), list) else []
                if len(cur_atts) >= CF_MAX_ATT_PER_ENTRY:
                    raise ValueError(f"單筆收支最多上傳 {CF_MAX_ATT_PER_ENTRY} 張憑證附件")

                year_seg = ym[:4] if len(ym) == 6 else "未分類年份"
                ym_seg = f"{ym[:4]}-{ym[4:]}" if len(ym) == 6 else "未分類月份"
                rel_dir = Path("attachments") / year_seg / ym_seg / "收支憑證"
                (root / rel_dir).mkdir(parents=True, exist_ok=True)

                written_rel = None
                for attempt in range(1, 50):
                    cand_name = disp if attempt == 1 else f"{stem}_{token[-6:]}_{attempt}{ext}"
                    cand_rel = (rel_dir / cand_name).as_posix()
                    cand_abs = root / cand_rel
                    try:
                        fd = os.open(
                            str(cand_abs),
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                            0o644,
                        )
                        with os.fdopen(fd, "wb") as fp:
                            fp.write(raw_bytes)
                        written_rel = cand_rel
                        abs_path = cand_abs
                        break
                    except FileExistsError:
                        continue
                if not written_rel or abs_path is None:
                    raise RuntimeError("無法建立唯一的憑證檔案路徑，請重試")

                cur.execute(
                    """
                    INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path)
                    VALUES (%s, %s, '收支帳本', %s, '憑證附件', %s, %s, %s, %s)
                    """,
                    (token, ledger, rid, disp, sha, len(raw_bytes), written_rel),
                )
                att_obj = {
                    "name": disp,
                    "file_token": token,
                    "size": len(raw_bytes),
                    "mime": (mime or "").strip(),
                    "uploaded_at": datetime.datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d %H:%M:%S"),
                }
                new_atts = list(cur_atts) + [att_obj]
                cur.execute(
                    """
                    UPDATE t_cf_entry
                    SET attachments = %s, updated_at = now()
                    WHERE ledger_code = %s AND record_id = %s
                    """,
                    (Jsonb(new_atts), ledger, rid),
                )
                cur.execute(
                    """
                    INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                    VALUES (%s, '收支帳本', %s, 'UPDATE', %s, %s, %s, %s)
                    """,
                    (ledger, rid, ym, who, f"上傳憑證附件：{disp}", Jsonb(att_obj)),
                )
                _assert_single_ledger_write(cur, ledger)
            commit_started = True
            conn.commit()
    except Exception:
        if abs_path is not None and not commit_started:
            _unlink_quiet([abs_path])
        raise
    return {"ok": True, "record_id": rid, "attachment": att_obj, "attachments": new_atts}


def delete_cf_attachment(ledger, record_id, token, operator="管理者"):
    """移除收支紀錄中的單一憑證附件並清理磁碟檔案。"""
    rid = str(record_id or "").strip()
    tok = str(token or "").strip()
    if not (rid and tok):
        raise ValueError("缺少 record_id 或 file_token")
    who = (operator or "管理者").strip() or "管理者"
    root = storage_root().resolve()
    unlink_paths = []
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT ym_key, attachments
                FROM t_cf_entry
                WHERE ledger_code = %s AND record_id = %s
                FOR UPDATE
                """,
                (ledger, rid),
            )
            erow = cur.fetchone()
            if not erow:
                raise LookupError("找不到對應的收支紀錄")
            ym = erow["ym_key"] or ""
            _assert_not_locked(cur, ledger, "收支帳本", [{"結算年月": ym}])
            cur_atts = erow.get("attachments") if isinstance(erow.get("attachments"), list) else []
            removed = [a for a in cur_atts if isinstance(a, dict) and a.get("file_token") == tok]
            if not removed:
                raise LookupError("找不到指定的憑證附件")
            new_atts = [a for a in cur_atts if not (isinstance(a, dict) and a.get("file_token") == tok)]

            cur.execute(
                "SELECT storage_path FROM attachments WHERE ledger_code = %s AND table_name = '收支帳本' AND record_id = %s AND token = %s",
                (ledger, rid, tok),
            )
            arow = cur.fetchone()
            if arow and arow.get("storage_path"):
                cand = (root / arow["storage_path"]).resolve()
                try:
                    cand.relative_to(root)
                    unlink_paths.append(cand)
                except ValueError:
                    pass
            cur.execute(
                "DELETE FROM attachments WHERE ledger_code = %s AND table_name = '收支帳本' AND record_id = %s AND token = %s",
                (ledger, rid, tok),
            )
            cur.execute(
                """
                UPDATE t_cf_entry
                SET attachments = %s, updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                """,
                (Jsonb(new_atts), ledger, rid),
            )
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                VALUES (%s, '收支帳本', %s, 'UPDATE', %s, %s, %s, %s)
                """,
                (ledger, rid, ym, who, f"移除憑證附件：{removed[0].get('name', tok)}", Jsonb(removed[0])),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    _unlink_quiet(unlink_paths)
    return {"ok": True, "record_id": rid, "file_token": tok, "attachments": new_atts}


def _cf_clean_opt_type(raw):
    ot = str(raw or "").strip().lower()
    if ot not in CF_OPTION_TYPES:
        raise ValueError("選項類型僅支援：payer（支付人）、channel（金流）、voucher（憑證）")
    return ot


def list_cf_options(ledger, opt_type=None, include_inactive=False):
    """列出收支記帳選項（支付人／金流／憑證），附歷史收支引用筆數。"""
    filter_ot = _cf_clean_opt_type(opt_type) if opt_type else None
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            seeded = _ensure_cf_seeded_cur(cur, ledger)
            if seeded:
                conn.commit()
            conds = ["ledger_code = %s"]
            params = [ledger]
            if filter_ot:
                conds.append("opt_type = %s")
                params.append(filter_ot)
            if not include_inactive:
                conds.append("is_active = TRUE")
            cur.execute(
                f"""
                SELECT record_id, opt_type, name, sort_order, is_active, created_at, updated_at
                FROM t_cf_option
                WHERE {' AND '.join(conds)}
                ORDER BY opt_type ASC, sort_order ASC, name ASC
                """,
                tuple(params),
            )
            rows = cur.fetchall()

            usage = {"payer": {}, "channel": {}, "voucher": {}}
            for ot, (_lbl, col, _defs) in CF_OPTION_TYPES.items():
                if filter_ot and ot != filter_ot:
                    continue
                cur.execute(
                    f"SELECT {col} AS val, COUNT(*) AS cnt FROM t_cf_entry WHERE ledger_code = %s AND {col} <> '' GROUP BY {col}",
                    (ledger,),
                )
                usage[ot] = {r["val"]: int(r["cnt"] or 0) for r in cur.fetchall()}

    grouped = {"payer": [], "channel": [], "voucher": []}
    flat = []
    for r in rows:
        ot = r["opt_type"]
        item = {
            "record_id": r["record_id"],
            "opt_type": ot,
            "name": r["name"],
            "sort_order": int(r["sort_order"] or 100),
            "is_active": bool(r["is_active"]),
            "usage_count": usage.get(ot, {}).get(r["name"], 0),
            "created_at": _fmt_ts(r.get("created_at")),
            "updated_at": _fmt_ts(r.get("updated_at")),
        }
        flat.append(item)
        if ot in grouped:
            grouped[ot].append(item)
    return {"ok": True, "items": flat, "options": grouped}


def create_cf_option(ledger, opt_type, name, sort_order=100, operator="管理者"):
    ot = _cf_clean_opt_type(opt_type)
    lbl = CF_OPTION_TYPES[ot][0]
    name_clean = _cf_clean_name(name, max_len=40, label=f"{lbl}名稱")
    norm = name_clean.lower()
    sort_val = _cf_clean_sort(sort_order, 100)
    rid = _new_rid()
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            _ensure_cf_seeded_cur(cur, ledger)
            cur.execute(
                """
                SELECT 1 FROM t_cf_option
                WHERE ledger_code = %s AND opt_type = %s AND norm_name = %s AND is_active = TRUE
                LIMIT 1
                """,
                (ledger, ot, norm),
            )
            if cur.fetchone():
                raise ValueError(f"{lbl}「{name_clean}」已存在")
            cur.execute(
                """
                INSERT INTO t_cf_option (record_id, ledger_code, opt_type, name, norm_name, sort_order, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                RETURNING record_id, opt_type, name, sort_order, is_active, created_at, updated_at
                """,
                (rid, ledger, ot, name_clean, norm, sort_val),
            )
            row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, after_data)
                VALUES (%s, '收支項目設定', %s, 'CREATE', '', %s, %s, %s)
                """,
                (ledger, rid, who, f"新增{lbl}選項：{name_clean}",
                 Jsonb({"opt_type": ot, "name": name_clean, "sort_order": sort_val})),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {
        "ok": True,
        "item": {
            "record_id": row["record_id"],
            "opt_type": row["opt_type"],
            "name": row["name"],
            "sort_order": int(row["sort_order"] or 100),
            "is_active": True,
            "usage_count": 0,
            "created_at": _fmt_ts(row.get("created_at")),
            "updated_at": _fmt_ts(row.get("updated_at")),
        },
    }


def update_cf_option(ledger, record_id, name=None, sort_order=None, operator="管理者"):
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少選項 record_id")
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, opt_type, name, norm_name, sort_order
                FROM t_cf_option
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old = cur.fetchone()
            if not old:
                raise LookupError("找不到此啟用中的設定選項")
            ot = old["opt_type"]
            lbl = CF_OPTION_TYPES.get(ot, ("選項",))[0]
            new_name = _cf_clean_name(name, max_len=40, label=f"{lbl}名稱") if name is not None else old["name"]
            new_norm = new_name.lower()
            new_sort = _cf_clean_sort(sort_order, int(old["sort_order"] or 100)) if sort_order is not None else int(old["sort_order"] or 100)
            if new_norm != old["norm_name"]:
                cur.execute(
                    """
                    SELECT 1 FROM t_cf_option
                    WHERE ledger_code = %s AND opt_type = %s AND norm_name = %s AND is_active = TRUE AND record_id <> %s
                    LIMIT 1
                    """,
                    (ledger, ot, new_norm, rid),
                )
                if cur.fetchone():
                    raise ValueError(f"{lbl}「{new_name}」已存在")
            cur.execute(
                """
                UPDATE t_cf_option
                SET name = %s, norm_name = %s, sort_order = %s, updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                RETURNING record_id, opt_type, name, sort_order, is_active, created_at, updated_at
                """,
                (new_name, new_norm, new_sort, ledger, rid),
            )
            row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data, after_data)
                VALUES (%s, '收支項目設定', %s, 'UPDATE', '', %s, %s, %s, %s)
                """,
                (
                    ledger, rid, who, f"修改{lbl}選項：{old['name']} → {new_name}",
                    Jsonb({"opt_type": ot, "name": old["name"], "sort_order": int(old["sort_order"] or 100)}),
                    Jsonb({"opt_type": ot, "name": row["name"], "sort_order": int(row["sort_order"] or 100)}),
                ),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {
        "ok": True,
        "item": {
            "record_id": row["record_id"],
            "opt_type": row["opt_type"],
            "name": row["name"],
            "sort_order": int(row["sort_order"] or 100),
            "is_active": True,
            "created_at": _fmt_ts(row.get("created_at")),
            "updated_at": _fmt_ts(row.get("updated_at")),
        },
    }


def delete_cf_option(ledger, record_id, operator="管理者"):
    rid = str(record_id or "").strip()
    if not rid:
        raise ValueError("缺少選項 record_id")
    who = (operator or "管理者").strip() or "管理者"
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _assert_single_ledger_write(cur, ledger)
            cur.execute(
                """
                SELECT record_id, opt_type, name
                FROM t_cf_option
                WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE
                FOR UPDATE
                """,
                (ledger, rid),
            )
            old = cur.fetchone()
            if not old:
                raise LookupError("找不到此啟用中的設定選項")
            ot = old["opt_type"]
            lbl, col, _defs = CF_OPTION_TYPES[ot]
            cur.execute(
                f"SELECT COUNT(*) AS cnt FROM t_cf_entry WHERE ledger_code = %s AND {col} = %s",
                (ledger, old["name"]),
            )
            usage = int((cur.fetchone() or {}).get("cnt") or 0)
            cur.execute(
                """
                UPDATE t_cf_option
                SET is_active = FALSE, deleted_at = now(), updated_at = now()
                WHERE ledger_code = %s AND record_id = %s
                """,
                (ledger, rid),
            )
            cur.execute(
                """
                INSERT INTO audit_logs (ledger_code, table_name, record_id, action, ym_key, operator, summary, before_data)
                VALUES (%s, '收支項目設定', %s, 'DELETE', '', %s, %s, %s)
                """,
                (ledger, rid, who, f"停用{lbl}選項：{old['name']}（保留歷史帳目 {usage} 筆）",
                 Jsonb({"opt_type": ot, "name": old["name"], "usage_count": usage})),
            )
            _assert_single_ledger_write(cur, ledger)
        conn.commit()
    return {"ok": True, "record_id": rid, "opt_type": ot, "name": old["name"], "usage_count": usage}
