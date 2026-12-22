#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PostgreSQL 核心資料層：連線池、CRUD、原生 SQL 彙總、公式計算、附件庫與帳套管理。"""
import atexit
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

HERE = Path(__file__).resolve().parent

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
    "15 批次提領", "16 提領明細", "17 雜支帳本",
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

# 各表標準可寫入欄位（供舊有匯入程式的白名單檢核）
WRITABLE_FIELDS = {
    "10 對帳單彙總": [
        "報表識別號", "蝦皮帳號", "銷帳序號", "對帳區間", "結算年月KEY", "發票日期",
        "買家支付商品金額A", "買家支付運費金額B", "買家退款金額C", "賣場優惠券D",
        "合計總金額", "非當月個案調整E", "應開立發票金額", "銷售金額未稅", "營業稅",
        "發票筆數", "服務費總金額", "應開發票金額明細加總", "差異", "備註", "對帳單PDF",
    ],
    "11 對帳單明細": [
        "銷帳序號", "蝦皮帳號", "對帳區間", "類型", "訂單編號", "對帳月份",
        "買家支付商品金額", "買家支付運費金額", "買家退款金額", "賣場優惠券",
        "合計總金額", "應開立發票金額", "發票筆數", "服務費總金額", "所屬對帳單",
    ],
    "12 稅單明細": [
        "報表識別號", "稅單號碼", "統一編號", "納稅義務人", "進口貨物日期", "進口年月",
        "提裝貨單號碼", "提裝貨單號", "快遞業者", "報單號碼", "報關行箱號", "船機名及呼號",
        "貨名", "件數", "列印者代號", "填發日期", "填發日期（繳款日期）", "填發關員", "備註",
        "進口稅", "推廣貿易服務費", "營業稅", "稅費合計", "營業稅稅基", "稅單PDF",
    ],
    "Summary": [
        "報表識別號", "賣場帳號", "結算年月KEY", "期間起", "期間迄", "關聯：賣場",
        "商品原價", "賣場商品促銷折扣", "退款金額",
        "蝦皮補貼金額", "賣場優惠券", "賣家蝦幣回饋券", "賣家負擔共資券", "賣家負擔蝦幣回饋共資券",
        "買家支付運費", "運費折扣", "蝦皮補助運費", "蝦皮代付運費", "退貨運費",
        "AMS推廣費用", "成交手續費", "其他服務費", "金流與系統處理費",
        "銀行名稱", "銀行帳號", "銀行帳號姓名", "匯出日期", "來源檔案", "備註",
    ],
    "Income": [
        "關聯：進帳報表", "訂單編號", "序號", "買家帳號", "訂單成立日期", "撥款完成日期",
        "錢包入帳金額", "商品原價", "賣場商品促銷折扣", "退款金額", "蝦皮補貼金額",
        "賣場優惠券", "賣家蝦幣回饋券", "賣家負擔共資券", "賣家負擔蝦幣回饋共資券",
        "買家支付運費", "運費折扣", "蝦皮補助運費", "蝦皮代付運費", "退貨運費",
        "AMS推廣費用", "成交手續費", "其他服務費", "金流與系統處理費",
        "退貨運費退款", "買家支付商品金額", "買家支付運費金額", "付款方式", "訂單類型",
        "賣場帳號", "期間起", "備註",
    ],
    "Service Fee Details": [
        "關聯：進帳報表", "訂單編號", "序號", "項目類型", "賣家帳號", "期間起",
        "免運補貼方案(長期版) 7% 服務費", "免運及進階賣家專案 6% 服務費",
        "物流隱碼服務費", "蝦幣回饋專案(長期版5倍) 1.5%",
        "蝦皮店到店-環保無包裝訂單處理費", "預購訂單服務費", "費用合計",
    ],
    "Adjustment": [
        "報表識別號", "賣場帳號", "關聯：進帳報表", "期間起", "期間迄", "調整原因摘要", "筆數", "備註",
    ],
    "Adjustment Detail": [
        "關聯：Adjustment", "關聯：進帳報表", "賣家帳號", "撥款完成日期", "訂單編號",
        "調整類型", "調整原因", "金額", "調整完成日期", "序號", "識別號", "備註",
    ],
    "Transaction Report": [
        "報表識別號", "賣家帳號", "結算年月KEY", "開始日期", "結束日期", "批次", "幣值",
        "進帳總計", "支出總計", "進帳筆數", "支出筆數", "關聯：賣場", "來源檔案", "備註",
    ],
    "Transaction Detail": [
        "交易識別", "關聯：Transaction Report", "賣家帳號", "結算年月KEY", "批次",
        "日期", "交易類型", "說明", "訂單編號", "資金流向", "金額", "狀態", "餘額", "備註",
    ],
}

_POOL = None
_POOL_LOCK = threading.Lock()
_SCHEMA_READY = False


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
                _assert_not_locked(cur, ledger, bname, [f for _, f in prepared])
                _enrich_before_write(cur, ledger, bname, [f for _, f in prepared])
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
                # 同時檢查修改前與修改後的月份是否已關帳鎖定
                check_rows = [before_snap[rid] for rid, _ in merged] + [f for _, f in merged]
                _assert_not_locked(cur, ledger, bname, check_rows)
                _enrich_before_write(cur, ledger, bname, [f for _, f in merged])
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

    # 5. 防同名覆蓋（檢查 DB attachments 與磁碟是否已被其他 token 佔用）
    cand_name = f"{base_stem}{safe_ext}"
    rel_path = (rel_dir / cand_name).as_posix()
    idx = 2
    while True:
        cur.execute(
            "SELECT token FROM attachments WHERE storage_path = %s AND token <> %s LIMIT 1",
            (rel_path, exclude_token or ""),
        )
        occupied_db = cur.fetchone() is not None
        occupied_fs = (storage_root() / rel_path).exists() and not exclude_token
        if not occupied_db and not occupied_fs:
            break
        cand_name = f"{base_stem}_{idx}{safe_ext}"
        rel_path = (rel_dir / cand_name).as_posix()
        idx += 1

    return rel_path


def save_attachment(ledger, table, record_id, field_name, src_path, filename=None):
    """將 PDF／Excel 原件存入易讀歸檔目錄（年/月/公司_統編/文件類型/檔名）並綁定至指定紀錄。"""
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
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                _assert_single_ledger_write(cur, ledger)
                rel_path = _resolve_attachment_rel_path(cur, ledger, bname, record_id, disp)
                abs_path = storage_root() / rel_path
                abs_path.parent.mkdir(parents=True, exist_ok=True)
                abs_path.write_bytes(data)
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
            conn.commit()
    except Exception:
        if abs_path is not None:
            try:
                abs_path.unlink(missing_ok=True)
            except OSError:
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
    + ["attachments", "closed_months", "audit_logs", "t_operator_rate_spread", "t_expense_subitem"]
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
        cur.execute(
            f"SELECT DISTINCT BTRIM(COALESCE(ledger_code, '')) AS c FROM {pgt} "
            f"WHERE BTRIM(COALESCE(ledger_code, '')) <> ''"
        )
        t_codes = {r["c"] for r in cur.fetchall() if r.get("c")}
        if t_codes:
            codes_by_table[pgt] = t_codes
    all_codes = {c for vals in codes_by_table.values() for c in vals}
    return all_codes, codes_by_table


def _assert_single_ledger_write(cur, ledger):
    """在寫入交易內強制驗證單帳套完整性，阻擋多帳套衝突或寫入第二個不同的 ledger_code。"""
    target = str(ledger or "").strip()
    if not target:
        raise ValueError("寫入時缺少有效的單一帳套識別碼")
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
    return target


def resolve_single_ledger(force=False):
    """即時解析單一帳套識別碼（不依賴長駐記憶體暖機快取，確保任何外部插入第二代碼皆立即偵測）：

    1. 若資料庫出現 >= 2 種不同非空 ledger_code（含 ledgers 與所有業務表），
       立即清除快取且絕不合併、不刪除、不任選，直接拋出 MultipleLedgersError 阻止讀寫。
    2. 若既有單庫恰有 1 種 ledger_code（如 '2025'、'shop_main'、'2026'、'main'），
       自動沿用該唯一識別碼；若 ledgers 尚未記錄該識別碼則補齊單一列以維持一致性。
    3. 若為全新空庫（0 種 ledger_code），以交易諮詢鎖原子初始化預設單一識別 'main'。
    """
    global _SINGLE_LEDGER_CODE
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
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
        conn.commit()
    with _SINGLE_LEDGER_LOCK:
        _SINGLE_LEDGER_CODE = code
    return code


# ==================== 月度關帳鎖定與操作稽核紀錄 ====================

_YM_FIELDS = (
    "結算年月KEY", "結算年月", "所屬結算年月KEY", "進口年月",
    "提款日期", "日期", "交易日期", "結算起日", "開立日期", "報表識別號",
)


def _norm_ym_str(val):
    s = _s(val).strip()
    if not s:
        return ""
    m = re.search(r"(20\d{2})[-/年.]?(0[1-9]|1[0-2])", s)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return ""


def _extract_ym_key(bname, f):
    if not isinstance(f, dict):
        return ""
    for k in _YM_FIELDS:
        if k in f and f[k] not in (None, ""):
            ym = _norm_ym_str(f[k])
            if ym:
                return ym
    return ""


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
    locked = _get_locked_months_set(cur, ledger)
    if not locked:
        return
    hit = set()
    for f in rows:
        ym = _extract_ym_key(bname, f)
        if ym and ym in locked:
            hit.add(ym)
    if hit:
        raise MonthLockedError(hit, bname)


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
