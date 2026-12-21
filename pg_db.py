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
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            try:
                _POOL.close()
            except Exception:
                pass
            _POOL = None


atexit.register(close_pool)


def get_pool():
    global _POOL, _SCHEMA_READY
    if _POOL is not None and _SCHEMA_READY:
        return _POOL
    with _POOL_LOCK:
        if _POOL is None:
            pg = load_config().get("pg") or {}
            _POOL = ConnectionPool(
                conninfo=pg_dsn(),
                min_size=int(pg.get("min_size", 2)),
                max_size=int(pg.get("max_size", 20)),
                kwargs={"row_factory": dict_row, "autocommit": False},
                open=True,
                timeout=15.0,
            )
        if not _SCHEMA_READY:
            _apply_schema(_POOL)
            _SCHEMA_READY = True
    return _POOL


def _apply_schema(pool):
    sql = (HERE / "schema.sql").read_text(encoding="utf-8-sig")
    with pool.connection() as conn:
        with conn.cursor() as cur:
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
    """正規化關聯欄位為純 record_id 字串陣列，清除 Lark 空關聯字典，確保生成索引欄穩定命中。"""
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
            updates.append((Jsonb(f), row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_12_tax SET fields = %s, updated_at = now() WHERE record_id = %s",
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
        updates.append((Jsonb(f), row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_05_shop SET fields = %s, updated_at = now() WHERE record_id = %s",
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
        updates.append((Jsonb(f), row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_income_summary SET fields = %s, updated_at = now() WHERE record_id = %s",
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
        updates.append((Jsonb(f), row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_adjustment SET fields = %s, updated_at = now() WHERE record_id = %s",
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
        updates.append((Jsonb(f), row["record_id"]))
    if updates:
        cur.executemany(
            "UPDATE t_wallet_report SET fields = %s, updated_at = now() WHERE record_id = %s",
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
            if run_hooks:
                _assert_not_locked(cur, ledger, bname, [f for _, f in prepared])
                _enrich_before_write(cur, ledger, bname, [f for _, f in prepared])
            cur.executemany(
                f"""
                INSERT INTO {pgt} (record_id, ledger_code, fields)
                VALUES (%s, %s, %s)
                ON CONFLICT (record_id) DO UPDATE
                    SET ledger_code = EXCLUDED.ledger_code,
                        fields = EXCLUDED.fields,
                        updated_at = now()
                """,
                [(rid, ledger, Jsonb(f)) for rid, f in prepared],
            )
            if run_hooks:
                _after_write_hooks(cur, ledger, bname, [f for _, f in prepared], created_rids=rids)
            if audit and run_hooks:
                _record_audit_create(cur, ledger, bname, prepared)
        conn.commit()
    return rids


def batch_update(ledger, table, mapping, run_hooks=True, audit=True):
    """批次部分更新紀錄（合併原 fields，與 Lark 行為一致）。"""
    if not mapping:
        return
    bname = biz_table(table)
    pgt = pg_table(bname)
    pool = get_pool()
    rids = list(mapping.keys())
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s)",
                (ledger, rids),
            )
            existing = {r["record_id"]: dict(r["fields"]) for r in cur.fetchall()}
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
            cur.executemany(
                f"UPDATE {pgt} SET fields = %s, updated_at = now() WHERE record_id = %s",
                [(Jsonb(f), rid) for rid, f in merged],
            )
            if run_hooks:
                _after_write_hooks(cur, ledger, bname, [f for _, f in merged], created_rids=[rid for rid, _ in merged])
            if audit and run_hooks:
                _record_audit_update(cur, ledger, bname, before_snap, merged)
        conn.commit()


def batch_delete(ledger, table, record_ids, audit=True):
    if not record_ids:
        return 0
    bname = biz_table(table)
    pgt = pg_table(bname)
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT record_id, fields FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s)",
                (ledger, list(record_ids)),
            )
            old_pairs = [(r["record_id"], dict(r["fields"])) for r in cur.fetchall()]
            old_rows = [f for _, f in old_pairs]
            if old_rows:
                _assert_not_locked(cur, ledger, bname, old_rows)
            cur.execute(
                f"DELETE FROM {pgt} WHERE ledger_code = %s AND record_id = ANY(%s)",
                (ledger, list(record_ids)),
            )
            deleted = cur.rowcount
            if deleted:
                _after_write_hooks(cur, ledger, bname, old_rows, created_rids=None)
                if audit:
                    _record_audit_delete(cur, ledger, bname, old_pairs)
        conn.commit()
    return deleted


def recompute_all_formulas(ledger):
    """遷移完成後一次性重算全帳套所有公式與關聯檢核。"""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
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
                stl_ups.append((Jsonb(f), r["record_id"]))
            if stl_ups:
                cur.executemany("UPDATE t_10_settlement SET fields = %s, updated_at = now() WHERE record_id = %s", stl_ups)
            _refresh_tax_company_checks(cur, ledger)
            _refresh_adjustment_rollups(cur, ledger)
            _refresh_summary_rollups(cur, ledger)
            _refresh_wallet_rollups(cur, ledger)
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
    with pool.connection() as conn:
        with conn.cursor() as cur:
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
        conn.commit()
    return True, token


def get_attachment_path(token):
    if not token:
        return None
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT storage_path, filename FROM attachments WHERE token = %s", (token,))
            row = cur.fetchone()
    if not row:
        return None
    p = storage_root() / row["storage_path"]
    return str(p) if p.is_file() else None


# ==================== 帳套（年度）管理 ====================

def list_ledgers():
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT code, year, label, is_active FROM ledgers ORDER BY year DESC")
            return cur.fetchall()


def active_ledger():
    rows = list_ledgers()
    for r in rows:
        if r["is_active"]:
            return r
    if rows:
        return rows[0]
    return {"code": "2026", "year": "2026", "label": "2026 年度", "is_active": True}


def switch_ledger(year):
    y = str(year or "").strip()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT code, year, label FROM ledgers WHERE year = %s OR code = %s", (y, y))
            row = cur.fetchone()
            if not row:
                return None
            cur.execute("UPDATE ledgers SET is_active = (code = %s)", (row["code"],))
        conn.commit()
    return row


def add_ledger(year, label="", activate=False):
    y = str(year or "").strip()
    if not re.fullmatch(r"20\d{2}", y):
        raise ValueError(f"年度格式不正確（需為 4 碼西元年，如 2027）：{y}")
    lbl = (label or f"{y} 年度").strip()
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ledgers (code, year, label, is_active)
                VALUES (%s, %s, %s, FALSE)
                ON CONFLICT (code) DO UPDATE SET label = EXCLUDED.label
                """,
                (y, y, lbl),
            )
            if activate:
                cur.execute("UPDATE ledgers SET is_active = (code = %s)", (y,))
        conn.commit()
    return {"code": y, "year": y, "label": lbl}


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
            cur.execute(
                """
                SELECT record_id, op_name, effective_from, effective_to, spread, note,
                       updated_by, created_at, updated_at
                FROM t_operator_rate_spread
                WHERE ledger_code = %s AND record_id = %s
                """,
                (ledger, rid),
            )
            old_r = cur.fetchone()
            if not old_r:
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
            after = _fmt_spread_row(cur.fetchone())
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
        conn.commit()
    return updated
