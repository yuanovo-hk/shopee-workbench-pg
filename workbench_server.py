#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""工作台正式版後端服務（PostgreSQL v1：HTTP 路由／寫入／檔案解析與上傳入口）"""
import base64, datetime, html, ipaddress, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, traceback
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote, quote

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from parse_utils import parse_num
import pg_db as DB
import v3_common as V
import wb_backup as BKP
import wb_core as C
import wb_tax_review as TR
import wb_update as UPD
import wb_xlsx_view as XV

APP_VERSION = UPD.current_version()
_HTTP_SRV = None
from wb_core import (
    _cfg, TAX_FIELDS, PORT, TABLES,
    UPLOAD_DIR, OPEN_CACHE, ATT_CACHE, MAX_UPLOAD, MAX_JSON_BODY,
    OPEN_CACHE_ALLOW_EXT, WD_BANK_OPTS, _MIME, _SAFE_NAME_RE, _ALLOWED_ORIGINS,
    api_err, _mime_of, _valid_upload_name, _safe_join, _cleanup_uploads,
    _disp_name, _att_url, _att_info, _ymd,
)
from wb_cache import (
    _cache, _cache_lock, _upload_lock,
    CACHE_TTL, CACHE_MAX_ENTRIES,
    _cache_boot, _cache_get, _cache_put, _cache_clear,
)
from wb_reports import (
    _page_records, _shop_map, fetch_settlements, fetch_tables, fetch_dimensions,
    compute_opening_balances,
    BATCH_TAX_RATE, BATCH_TURNOVER_FIELD, BATCH_TYPE_CODE,
    _CN_DIG, _cn_int, _batch_sort_key, _batch_rate, _batch_raw,
    fetch_batch_withdraw, commit_batch_withdraw,
    _tax_flat, fetch_tax, fetch_tax_count, fetch_tax_stat,
    GROUP_LEAVES, REV_GROUPS, FEE_COLS, COST_GROUPS,
    _list_rows, _detail_rows, _income_rows,
    _wallet_checks, _income_checks,
    fetch_wallet_list, fetch_wallet_detail, fetch_income_list, fetch_income_report,
    fetch_withdraw_detail, fetch_withdraw_avail, fetch_expenses, fetch_expense_subitems, query_tax, _roc_to_iso,
    fetch_wallet_withdraw_candidates, convert_wallet_to_withdraw, fetch_fund_alerts,
    fetch_rates, fetch_taishin_cny_rate,
    fetch_operator_spreads, recalc_expense_rates,
)


def _B():
    return C.get_base()


def _T(key):
    return C.tbl(key)


# ---------- 寫入 PostgreSQL ----------
# 前端用語 → 資料表實際欄位名
FIELD_MAP = {
    "company": {"id": "公司編號", "name": "名稱：公司／自然人",
                "type": "公司類別", "tax": "統一編號／身分證字號",
                "boss": "負責人", "biz": "營運項目", "stat": "最新狀態",
                "note": "備註", "addr": "登記地址", "tel": "登記電話",
                "reg": "稅籍編號", "en": "公司英文名字"},
    "person": {"id": "編號", "name": "名稱", "role": "角色",
               "stat": "合作狀態", "biz": "營運項目", "tel": "聯絡電話",
               "wallet": "錢包結算方式", "note": "備註"},
    "bank": {"id": "編號", "bank": "銀行名稱", "code": "銀行代號",
             "acct": "銀行帳號", "holder": "銀行戶名", "type": "類別",
             "tax": "身份證字號/統一編號", "biz": "營運項目", "comp_rid": "所屬公司"},
    "phone": {"num": "電話號碼", "name": "姓名", "owner": "門號者",
              "tel": "電信公司", "stat": "狀態", "type": "門號類型",
              "mode": "使用型態", "fee": "金額(月租or儲值)",
              "start_date": "儲值/月租起始日", "next_date": "下次儲值/續約日",
              "platform": "使用平台", "note": "備註", "comp_rid": "所屬公司"},
    "shop": {"acct": "賣場帳號", "no": "蝦皮賣場編號", "name": "賣場名稱",
             "stat": "賣場最新狀態", "acct_type": "進帳彙總類型",
             "comp_rid": "關聯：公司", "op_rid": "關聯：營運商",
             "sales_rid": "關聯：業務", "bank_rid": "關聯：銀行帳戶",
             "phone_rid": "關聯：門號",
             "open_ym": "期初基準年月", "open_bal": "期初餘額"},
}
_MULTI_FIELDS = {"營運項目", "使用平台"}
_LINK_FIELDS = {"所屬公司", "關聯：公司", "關聯：營運商", "關聯：業務", "關聯：銀行帳戶", "關聯：門號"}
_SELECT_FIELDS = {"公司類別", "最新狀態", "角色", "合作狀態", "銀行名稱",
                  "類別", "電信公司", "狀態", "門號類型", "使用型態",
                  "賣場最新狀態", "進帳彙總類型"}
_NUM_FIELDS = {"金額(月租or儲值)", "期初餘額"}
_DATE_FIELDS = {"儲值/月租起始日", "下次儲值/續約日"}


def map_fields(key, payload, mode="create"):
    """把前端欄位名轉成資料庫欄位名，並依欄型轉換關聯／多選／數字／日期值"""
    mp = FIELD_MAP.get(key, {})

    def conv(d):
        out = {}
        for k, v in d.items():
            if k == "_rid":
                out["_rid"] = v
                continue
            fk = mp.get(k, k)
            if fk in _LINK_FIELDS:
                if isinstance(v, list):
                    v = [str(x).strip() for x in v if str(x).strip()]
                elif isinstance(v, str) and v.strip():
                    v = [v.strip()]
                else:
                    v = []
            elif fk in _MULTI_FIELDS:
                if isinstance(v, list):
                    v = [str(x).strip() for x in v if str(x).strip()]
                elif isinstance(v, str):
                    v = [x.strip() for x in re.split(r"[/、]", v) if x.strip()]
                else:
                    v = []
            elif fk in _NUM_FIELDS:
                s = str(v).replace(",", "").strip() if v is not None else ""
                if not s:
                    v = None
                else:
                    try:
                        f = float(s)
                        v = int(f) if f.is_integer() else f
                    except ValueError:
                        v = None
            elif fk in _SELECT_FIELDS and v == "":
                v = None
            elif fk in _DATE_FIELDS:
                v = _norm_wd_date(v) or None

            if mode == "create":
                if v not in (None, "", []):
                    out[fk] = v
            else:
                out[fk] = v
        return out

    if isinstance(payload, list):
        return [conv(p) for p in payload]
    return conv(payload)


def pg_write(table, payload, mode="create", record_id=None):
    """直接寫入本地 PostgreSQL 業務資料表。"""
    try:
        tname = _T(table)
        if mode == "create":
            records = payload if isinstance(payload, list) else [payload]
            rids = DB.batch_create(_B(), tname, records)
            return {"ok": True, "data": {"record_id_list": rids}, "error": ""}
        if isinstance(payload, list):
            mapping = {p.pop("_rid", ""): p for p in payload}
            mapping = {k: v for k, v in mapping.items() if k}
        else:
            rid = record_id or payload.pop("_rid", None)
            if not rid:
                return {"ok": False, "error": "update 需要 record_id"}
            mapping = {rid: payload}
        DB.batch_update(_B(), tname, mapping)
        return {"ok": True, "data": {"updated": len(mapping)}, "error": ""}
    except DB.MultipleLedgersError:
        raise
    except DB.MonthLockedError as e:
        return {"ok": False, "error": str(e), "code": "ERR_MONTH_LOCKED"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}


def pg_delete(table_id, record_ids):
    """從本地 PostgreSQL 刪除指定 record_id。"""
    if isinstance(record_ids, str):
        ids = [record_ids] if record_ids else []
    else:
        ids = [x for x in (record_ids or []) if x]
    if not ids:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    try:
        n = DB.batch_delete(_B(), _T(table_id), ids)
        return {"ok": True, "data": {"deleted": n}, "error": ""}
    except DB.MultipleLedgersError:
        raise
    except DB.MonthLockedError as e:
        return api_err(str(e), "ERR_MONTH_LOCKED")
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")


_wd_lock = threading.Lock()


def _norm_wd_date(s):
    """將 YYYY-MM-DD / YYYY/MM/DD（或 ISO 前綴）正規化為 yyyy/MM/dd。"""
    raw = str(s or "").strip()[:10].replace("-", "/")
    try:
        d = datetime.datetime.strptime(raw, "%Y/%m/%d")
        return f"{d.year}/{d.month:02d}/{d.day:02d}"
    except ValueError:
        return ""


def _next_wd_id():
    """取得下一個 WD-{N} 識別碼（優先讀 withdraw 快取，未命中時掃表）。"""
    b = _B()
    max_no = 0
    cached = _cache_get("withdraw")
    if isinstance(cached, dict) and cached.get("ok"):
        max_no = int(cached.get("max_no") or 0)
    else:
        for r in V.all_records(b, _T("T_WD"), 200, 100000, 1):
            wid = V.s(r.get("提領識別碼"))
            m = re.match(r"^WD-(\d+)$", wid)
            if m:
                max_no = max(max_no, int(m.group(1)))
    return f"WD-{max_no + 1}"


def _build_wd_fields(rec, mode="create"):
    """驗證並組裝「提領明細」PostgreSQL 寫入欄位。"""
    if not isinstance(rec, dict):
        return None, "格式錯誤，缺少 record 物件"
    acct = str(rec.get("acct") or "").strip()
    if not acct:
        return None, "賣場帳號必填"
    dt = _norm_wd_date(rec.get("date"))
    if not dt:
        return None, "提款日期必填且格式須為 YYYY-MM-DD"
    ym = re.sub(r"[^0-9]", "", str(rec.get("ym") or ""))
    if len(ym) != 6:
        return None, "結算年月格式須為 YYYYMM（如 202604）"
    batch = str(rec.get("batch") or "").strip()
    if not batch:
        return None, "批次選擇必填"
    amt = parse_num(rec.get("amt"), default=None)
    if amt is None:
        return None, "提款金額必填且須為數字"
    raw_fee = rec.get("fee")
    if raw_fee in (None, ""):
        fee = 0
    else:
        fee = parse_num(raw_fee, default=None)
        if fee is None:
            return None, "手續費須為數字"

    bank = str(rec.get("bank") or "").strip()
    holder = str(rec.get("holder") or "").strip()
    bank_acct = str(rec.get("bank_acct") or "").strip()
    op = str(rec.get("op") or "").strip()
    wd_id = str(rec.get("id") or "").strip()

    fields = {
        "賣場帳號": acct,
        "提款日期": dt,
        "結算年月KEY": ym,
        "批次選擇": batch,
        "提款金額": amt,
        "手續費": fee,
    }
    if wd_id:
        fields["提領識別碼"] = wd_id
    if mode == "create":
        if bank:
            fields["銀行名稱"] = bank
        if holder:
            fields["銀行戶名"] = holder
        if bank_acct:
            fields["銀行帳號"] = bank_acct
        if op:
            fields["營運商"] = op
    else:
        # select 欄位清空需送 None（不可送 ""），一般文字欄可送 ""
        fields["銀行名稱"] = bank or None
        fields["銀行戶名"] = holder
        fields["銀行帳號"] = bank_acct
        fields["營運商"] = op

    try:
        srid = _shop_map().get(acct)
        if srid:
            fields["關聯：賣場"] = [srid]
    except DB.MultipleLedgersError:
        raise
    except Exception:
        pass
    return fields, None


def _check_wd_limit(fields, force_over=False, exclude_rid=""):
    """提領金額防呆檢核：基本檢核（>0）一律攔截；超額或無錢包資料須明確帶 force_over=True 才放行。"""
    amt = float(fields.get("提款金額") or 0)
    fee = float(fields.get("手續費") or 0)
    if amt <= 0:
        return "提款金額須大於 0"
    if fee < 0:
        return "手續費不可為負數"
    if force_over:
        return None
    acct = fields.get("賣場帳號") or ""
    ym = fields.get("結算年月KEY") or ""
    batch = fields.get("批次選擇") or ""
    av = fetch_withdraw_avail(acct=acct, ym=ym, exclude_rid=exclude_rid, force=False)
    binfo = (av.get("batches") or {}).get(batch) or {}
    in_amt = float(binfo.get("in") or 0.0)
    total_avail = float(av.get("total_avail") or 0.0)
    need = round(amt + fee, 2)
    if in_amt <= 0.005 and total_avail <= 0.005:
        return f"賣場「{acct}」在 {ym}「{batch}」尚無可用餘額（含期初結轉與當月錢包入款合計 0），若為實匯調整請勾選確認後再儲存"
    if need > total_avail + 0.005:
        over = round(need - total_avail, 2)
        return f"超出當月累計可提領上限（含期初結轉上限 {total_avail:,.2f}，本次提款＋手續費 {need:,.2f}，超出 {over:,.2f}），請確認或勾選放行"
    return None


def withdraw_create(rec, force_over=False):
    """新增一筆「提領明細」並寫回 PostgreSQL。"""
    with _wd_lock:
        fields, err = _build_wd_fields(rec, "create")
        if err:
            return api_err(err, "ERR_BAD_REQUEST")
        lim_err = _check_wd_limit(fields, force_over=bool(force_over))
        if lim_err:
            return api_err(lim_err, "ERR_OVER_LIMIT")
        if not fields.get("提領識別碼"):
            try:
                fields["提領識別碼"] = _next_wd_id()
            except DB.MultipleLedgersError:
                raise
            except Exception as e:
                return api_err(f"產生提領識別碼失敗：{e}", "ERR_INTERNAL")
        res = pg_write(_T("T_WD"), fields, mode="create")
        if res.get("ok"):
            _cache_clear("withdraw", "batch")
            rids = (res.get("data") or {}).get("record_id_list") or [""]
            return {"ok": True, "id": fields["提領識別碼"],
                    "record_id": rids[0] if rids else "", "fields": fields}
        return api_err(res.get("error") or "寫入失敗", "ERR_INTERNAL")


def withdraw_update(record_id, rec, force_over=False):
    """修改一筆「提領明細」並寫回 PostgreSQL。"""
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    with _wd_lock:
        fields, err = _build_wd_fields(rec, "update")
        if err:
            return api_err(err, "ERR_BAD_REQUEST")
        lim_err = _check_wd_limit(fields, force_over=bool(force_over), exclude_rid=record_id)
        if lim_err:
            return api_err(lim_err, "ERR_OVER_LIMIT")
        res = pg_write(_T("T_WD"), fields, mode="update", record_id=record_id)
        if res.get("ok"):
            _cache_clear("withdraw", "batch")
            return {"ok": True, "record_id": record_id, "fields": fields}
        return api_err(res.get("error") or "更新失敗", "ERR_INTERNAL")


def withdraw_delete(record_id):
    """刪除一筆「提領明細」。"""
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    res = pg_delete(_T("T_WD"), [record_id])
    if res.get("ok"):
        _cache_clear("withdraw", "batch")
        return {"ok": True, "record_id": record_id}
    return api_err(res.get("error") or "刪除失敗", "ERR_INTERNAL")


# ---------- 雜支帳本 CRUD（單一統一表：17 雜支帳本） ----------
_exp_lock = threading.Lock()


def _build_exp_fields(rec, mode="create", ledger=""):
    """驗證並組裝單一統一表「17 雜支帳本」寫入欄位（細項分類由原子交易方法加鎖驗證）。"""
    if not isinstance(rec, dict):
        return None, "格式錯誤"
    ledger = (ledger or "").strip() or _B()
    op = str(rec.get("op") or "").strip()
    if not op:
        return None, "營運商必填"
    dt = _norm_wd_date(rec.get("date"))
    if not dt:
        return None, "日期必填且格式須為 YYYY-MM-DD"
    ym = re.sub(r"[^0-9]", "", str(rec.get("ym") or ""))[:6] or dt.replace("/", "")[:6]
    if len(ym) != 6:
        return None, "結算年月格式須為 YYYYMM（例：202612）"

    cat = str(rec.get("cat") or "雜支").strip()
    if cat not in ("雜支", "廣告充值", "預支"):
        cat = "雜支"

    if "sub" in rec and rec.get("sub") is not None and not isinstance(rec.get("sub"), str):
        return None, "細項分類格式錯誤"

    try:
        amt = round(float(str(rec.get("amt") or "").replace(",", "").strip()), 2)
    except ValueError:
        return None, "原幣金額必須為數字"
    if amt == 0:
        return None, "原幣金額不可為 0"

    cur = "RMB" if cat == "預支" else (str(rec.get("cur") or "RMB").strip().upper())
    if cur not in ("TW", "RMB"):
        cur = "RMB"
    if cur == "RMB":
        rate, twd, eq_rmb = 1.0, 0.0, amt
    else:
        try:
            rate = round(float(str(rec.get("rate") or "").replace(",", "").strip()), 4)
        except ValueError:
            rate = 0.0
        if rate <= 0:
            return None, "幣別為 TW 時，匯率必須大於 0"
        twd, eq_rmb = amt, round(amt / rate, 2)

    card = "" if cat == "預支" else str(rec.get("card") or "").strip()
    note = str(rec.get("note") or "").strip()
    code = str(rec.get("code") or "").strip()
    if not code and mode == "create":
        short_c = "預" if cat == "預支" else ("充" if cat == "廣告充值" else "雜")
        code = f"{ym}-{short_c}-{int(time.time() * 10) % 100000:05d}"

    fields = {
        "結算年月": ym,
        "營運商": op,
        "費用類別": cat,
        "日期": dt,
        "幣別": cur,
        "原幣金額": amt,
        "匯率": rate,
        "台幣TWD": twd,
        "折合RMB": eq_rmb,
        "備註": note,
    }
    if code:
        fields["編號"] = code
    if cur == "TW":
        if rec.get("base_rate") not in (None, ""):
            bv = parse_num(rec.get("base_rate"), default=None)
            if bv is not None and float(bv) > 0:
                fields["基準匯率"] = round(float(bv), 4)
        if rec.get("spread") not in (None, ""):
            sv = parse_num(rec.get("spread"), default=None)
            if sv is not None:
                fields["營運商匯差"] = round(float(sv), 6)
    if card:
        fields["信用卡"] = card
    elif mode == "update":
        fields["信用卡"] = None

    if mode == "create":
        try:
            # 顯式使用不可變的 ledger，絕不再次讀取全域 _B()
            pers = V.all_records(ledger, _T("person"), 200, 2000, 1)
            prid = next((p["record_id"] for p in pers if V.s(p.get("名稱")).strip() == op), "")
            if prid:
                fields["關聯：營運商"] = [prid]
        except DB.MultipleLedgersError:
            raise
        except Exception:
            pass
    return fields, None


def expense_create(rec):
    """新增一筆「17 雜支帳本」紀錄（單帳套＋同交易列鎖驗證細項分類）。"""
    target_ledger = _B()
    fields, err = _build_exp_fields(rec, mode="create", ledger=target_ledger)
    if err:
        return api_err(err, "ERR_BAD_REQUEST")
    raw_sub = rec.get("sub") if isinstance(rec, dict) else None
    try:
        rid, saved_fields = DB.create_expense_record_validated(target_ledger, fields, raw_sub=raw_sub)
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MonthLockedError as e:
        return api_err(str(e), "ERR_MONTH_LOCKED")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _cache_clear("expenses", "expense_subitems")
    return {"ok": True, "code": saved_fields.get("編號", ""),
            "record_id": rid, "fields": saved_fields}


def expense_update(record_id, rec):
    """更新一筆「17 雜支帳本」紀錄（單帳套＋同交易列鎖保留原歷史分類或驗證新啟用分類）。"""
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    target_ledger = _B()
    fields, err = _build_exp_fields(rec, mode="update", ledger=target_ledger)
    if err:
        return api_err(err, "ERR_BAD_REQUEST")
    sub_provided = isinstance(rec, dict) and ("sub" in rec)
    raw_sub = rec.get("sub") if sub_provided else None
    try:
        saved_fields = DB.update_expense_record_validated(
            target_ledger, record_id, fields, raw_sub=raw_sub, sub_provided=sub_provided
        )
    except LookupError as e:
        return api_err(str(e), "ERR_NOT_FOUND")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MonthLockedError as e:
        return api_err(str(e), "ERR_MONTH_LOCKED")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _cache_clear("expenses", "expense_subitems")
    return {"ok": True, "record_id": record_id, "fields": saved_fields}


def expense_delete(record_id):
    """刪除一筆「17 雜支帳本」紀錄（單帳套）。"""
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    target_ledger = _B()
    try:
        DB.batch_delete(target_ledger, _T("T_EXP"), [record_id])
    except DB.MonthLockedError as e:
        return api_err(str(e), "ERR_MONTH_LOCKED")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _cache_clear("expenses", "expense_subitems")
    return {"ok": True, "record_id": record_id}


# ---------- 匯率參數 CRUD（匯率參數表：t_rate） ----------
_rate_lock = threading.Lock()


def _norm_rate_date(s):
    raw = str(s or "").strip()[:10].replace("/", "-")
    try:
        d = datetime.datetime.strptime(raw, "%Y-%m-%d")
        return d.strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _build_rate_fields(rec, mode="create"):
    if not isinstance(rec, dict):
        return None, "格式錯誤，缺少 record 物件"
    start = _norm_rate_date(rec.get("start"))
    end = _norm_rate_date(rec.get("end"))
    if not start:
        return None, "起算日必填且格式須為 YYYY-MM-DD"
    if not end:
        return None, "結算日必填且格式須為 YYYY-MM-DD"
    if end < start:
        return None, "結算日不可早於起算日"
    rate_val = parse_num(rec.get("rate"), default=None)
    if rate_val is None or float(rate_val) <= 0:
        return None, "實際結算匯率必填且須為大於 0 的數字（例如 4.9721）"
    if float(rate_val) > 100:
        return None, "實際結算匯率數值異常（請確認為 1 人民幣兌換台幣之匯率，如 4.97）"

    raw_q = rec.get("quoted_rate")
    quoted_str = ""
    if raw_q not in (None, ""):
        qv = parse_num(raw_q, default=None)
        if qv is None or float(qv) < 0 or float(qv) > 100:
            return None, "即期牌告匯率格式不正確"
        if float(qv) > 0:
            quoted_str = f"{float(qv):g}" if float(qv) == round(float(qv), 4) else f"{float(qv):.4f}".rstrip("0").rstrip(".")

    ym = re.sub(r"[^0-9]", "", str(rec.get("ym") or ""))[:6]
    if len(ym) != 6:
        ym = start.replace("-", "")[:6]
    start_key = start.replace("-", "")
    rate_str = f"{float(rate_val):g}" if float(rate_val) == round(float(rate_val), 4) else f"{float(rate_val):.4f}".rstrip("0").rstrip(".")
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    note = str(rec.get("note") or "").strip()
    operator = str(rec.get("operator") or "管理者").strip() or "管理者"

    fields = {
        "起算日": f"{start}T00:00:00.000+08:00",
        "結算日": f"{end}T00:00:00.000+08:00",
        "結算年月KEY": ym,
        "開始日期KEY": start_key,
        "即期牌告匯率": quoted_str,
        "實際結算匯率": rate_str,
        "備註": note,
        "更新人": operator,
        "更新時間": now_iso,
    }
    if mode == "update":
        fields["定期報表匯率"] = None
    if mode == "create":
        fields["建立人"] = operator
        fields["建立時間"] = now_iso
    return fields, None


def rate_create(rec):
    with _rate_lock:
        fields, err = _build_rate_fields(rec, "create")
        if err:
            return api_err(err, "ERR_BAD_REQUEST")
        cur = fetch_rates(force=True)
        max_no = int(cur.get("max_no") or 0) if cur.get("ok") else 0
        fields["記錄號碼"] = str(max_no + 1)
        res = pg_write(_T("T_RATE"), fields, mode="create")
        if res.get("ok"):
            _cache_clear("rates", "op_spreads", "batch", "expenses")
            rids = (res.get("data") or {}).get("record_id_list") or [""]
            return {"ok": True, "record_id": rids[0] if rids else "", "no": fields["記錄號碼"], "fields": fields}
        return api_err(res.get("error") or "寫入失敗", "ERR_INTERNAL")


def rate_update(record_id, rec):
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    with _rate_lock:
        fields, err = _build_rate_fields(rec, "update")
        if err:
            return api_err(err, "ERR_BAD_REQUEST")
        res = pg_write(_T("T_RATE"), fields, mode="update", record_id=record_id)
        if res.get("ok"):
            _cache_clear("rates", "op_spreads", "batch", "expenses")
            return {"ok": True, "record_id": record_id, "fields": fields}
        return api_err(res.get("error") or "更新失敗", "ERR_INTERNAL")


def rate_delete(record_id):
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    res = pg_delete(_T("T_RATE"), [record_id])
    if res.get("ok"):
        _cache_clear("rates", "op_spreads", "batch", "expenses")
        return {"ok": True, "record_id": record_id}
    return api_err(res.get("error") or "刪除失敗", "ERR_INTERNAL")


def run_pdf_tool(profile_name, paths, dry_run=True):
    """PostgreSQL 版改用內建座標解析引擎，不再呼叫舊 pdf2base 子行程。"""
    results = []
    for p in paths:
        try:
            f, d, w, _eng = parse_settlement(p)
            results.append({"file": _disp_name(p), "ok": True, "records": len(d), "warnings": w[:5]})
        except Exception as e:
            results.append({"file": _disp_name(p), "ok": False, "error": str(e)[:200]})
    return {"ok": all(r["ok"] for r in results), "results": results, "dry_run": dry_run}


# ---------- 對帳單：通用座標引擎解析 + 自行寫入 ----------
# 2026-12-08 改版：不再走 pdf2base 子行程。
#   舊流程：settlement_precheck（pdfcore 全頁掃描約 2.6 秒/份）→ pdf2base 兩個 profile
#          （各自再解析一次 + 讀資料庫去重 + 寫入）→ 補主字段 → 檢核 → 附件
#          ＝ 解析兩次、至少 4 次全表重讀。
#   新流程：pdf_coord 座標式解析一次（約 0.006 秒/份）→ 寫入前驗證 → 一次讀既有資料
#          → 寫彙總 + 明細（明細直接帶 link）→ 讀回取公式檢核 → 附件。
#   解析結果與舊版逐欄位一致（4 份樣本 16 欄 + 19 筆明細全等）。
import pdf_coord as PC
import coord_profiles as CPF

# 明細表的列層級欄位（其餘為文件層級，由彙總帶入）
_DETAIL_ROW_FIELDS = ("類型", "訂單編號", "對帳月份",
                      "買家支付商品金額", "買家支付運費金額",
                      "買家退款金額", "賣場優惠券")
# 明細表要從彙總帶入的文件層級欄位
_DETAIL_DOC_FIELDS = ("蝦皮帳號", "銷帳序號", "對帳區間",
                      "合計總金額", "應開立發票金額", "發票筆數", "服務費總金額")

# 表結構快取：寫入前過濾掉表上不存在的欄位（例如「蝦皮帳號」只存在於明細表）。
# 結構極少變動，故常駐快取；需要時呼叫 _schema_cache.clear() 重新取得。
_schema_cache = {}


def writable_fields(table_id):
    """取得該表可寫入的欄位名 set（排除公式欄）。"""
    b = _B()
    tid = _T(table_id)
    ck = (b, tid)
    if ck in _schema_cache:
        return _schema_cache[ck]
    names = set()
    try:
        for f in V.field_list(b, tid):
            nm = f.get("field_name") or f.get("name")
            if nm and f.get("type") != "formula":
                names.add(nm)
    except DB.MultipleLedgersError:
        raise
    except Exception:
        pass
    if names:
        _schema_cache[ck] = names
    return names


def _filter_fields(fields, table_id):
    """只保留該表實際存在的欄位，避免 create 因未知欄位而整批失敗。"""
    ok = writable_fields(table_id)
    if not ok:
        return fields          # 取不到結構時不過濾，維持舊行為
    return {k: v for k, v in fields.items() if k in ok}


def parse_settlement(path):
    """解析單份對帳單 PDF。

    回傳 (fields, details, warnings, engine)。
    座標引擎為主；版面不符（有關鍵欄位取不到）時自動退回 pdfcore 相容解析。
    """
    name = os.path.basename(path)
    reason = ""
    try:
        r = PC.parse(path, CPF.SETTLEMENT_PROFILE)
        f, d, w = r["fields"], r["details"], list(r["warnings"])
        if not w and f.get("賣場帳號") and f.get("銷帳序號"):
            return f, d, [], "coord"
        reason = "；".join(w)[:150] or "關鍵欄位缺漏"
    except Exception as e:
        reason = f"座標引擎例外：{str(e)[:150]}"

    raise RuntimeError(f"{name} 座標解析失敗：{reason}")


def settlement_ingest(paths):
    """對帳單上傳主流程：解析 → 驗證 → 寫入兩張表 → 檢核 → 附件。

    回傳格式與舊版 /api/upload-commit 相容，前端不需修改。
    """
    import field_validate as FV

    # ① 解析 + 寫入前逐欄位驗證（不合格的檔案不寫入）
    files_report, parsed = [], []
    for p in paths:
        name = os.path.basename(p)
        try:
            f, d, warns, eng = parse_settlement(p)
        except Exception as e:
            files_report.append({"file": name, "ok": False, "records": 0,
                                 "problems": [str(e)[:250]], "warnings": []})
            continue
        probs = []
        good, ps = FV.validate(f, FV.SETTLEMENT_RULES)
        for x in ps:
            probs.append(f"{x['field']}｜{x['msg']}")
        files_report.append({"file": name, "ok": not probs,
                             "records": 1 + len(d), "problems": probs[:20],
                             "warnings": warns[:3], "engine": eng})
        if not probs:
            parsed.append({"path": p, "name": name, "fields": f, "details": d})

    pre = {"ok": all(x["ok"] for x in files_report), "files": files_report}
    bad_files = [x["file"] for x in files_report if not x["ok"]]
    if not parsed:
        return {"ok": False,
                "error": "所有檔案的格式驗證都未通過，未寫入任何資料",
                "precheck": pre, "skipped_files": bad_files}

    # ② 一次讀取既有資料（去重 + 補主字段都用這份）
    b = _B()
    t_stl = _T("T_STL")
    t_std = _T("T_STD")
    sum_recs = V.all_records(b, t_stl)
    det_recs = V.all_records(b, t_std)
    before_ids = {r["record_id"] for r in sum_recs}
    have_sum = {}
    for r in sum_recs:
        k = (V.s(r.get("賣場帳號")), V.s(r.get("銷帳序號")))
        if k[0] and k[1]:
            have_sum[k] = r["record_id"]
    have_det = {V.s(r.get("訂單編號")) for r in det_recs if V.s(r.get("訂單編號"))}

    # ③ 補既有記錄缺的主欄位「報表識別號」（主欄位不可空白）
    ups = {}
    for r in sum_recs:
        if V.s(r.get("報表識別號")):
            continue
        acct, sn = V.s(r.get('賣場帳號')), V.s(r.get('銷帳序號'))
        if acct:
            ups[r["record_id"]] = {"報表識別號": f"STL-{acct}-{sn}".strip("-")}
    primary_fill = {"ok": True, "fixed": 0, "items": []}
    if ups:
        try:
            V.batch_update(b, t_stl, ups)
            primary_fill = {"ok": True, "fixed": len(ups),
                            "items": sorted(ups.values(), key=str)[:50]}
        except DB.MultipleLedgersError:
            raise
        except Exception as e:
            primary_fill = {"ok": False, "fixed": 0,
                            "error": str(e)[:200]}

    # ④ 寫彙總
    # key_rid 記錄「帳號+銷帳序號 → 彙總 record_id」，既有的也會放進去，
    # 讓重傳時新增的明細仍能連到正確的彙總（與舊版 pdf2base 行為一致）。
    key_rid = dict(have_sum)
    shop_map = _shop_map()
    sum_payload, sum_keys = [], []
    dup_sum = 0
    for it in parsed:
        f = it["fields"]
        key = (str(f.get("賣場帳號") or ""), str(f.get("銷帳序號") or ""))
        if key in key_rid:
            dup_sum += 1
            continue
        fields = {k: v for k, v in f.items() if v is not None}
        fields["來源檔案"] = it["name"]
        # 2026-12-10：主欄位即識別號，只寫這一欄（舊的 對帳單號 已被取代）
        fields["報表識別號"] = f"STL-{key[0]}-{key[1]}".strip("-")
        if key[0] in shop_map:
            fields["所屬賣場"] = [shop_map[key[0]]]
        sum_payload.append({"fields": _filter_fields(fields, t_stl)})
        sum_keys.append(key)
        key_rid[key] = None  # 同批重複也只寫一次

    new_sum_ids = []
    sum_err = ""
    if sum_payload:
        try:
            new_sum_ids = V.batch_create(b, t_stl, sum_payload)
            for key, rid in zip(sum_keys, new_sum_ids):
                key_rid[key] = rid
        except DB.MultipleLedgersError:
            raise
        except Exception as e:
            sum_err = str(e)[:250]

    # ⑤ 寫明細（直接帶 link，省掉事後回填）
    # 逐檔處理全部 parsed（含彙總重複者）：明細去重鍵是訂單編號，
    # 彙總重複但明細有新增時仍要補寫並連到既有彙總。
    det_payload = []
    dup_det = 0
    for it in parsed:
        f = it["fields"]
        key = (str(f.get("賣場帳號") or ""), str(f.get("銷帳序號") or ""))
        rid = key_rid.get(key)
        doc = {k: f.get(k) for k in _DETAIL_DOC_FIELDS if f.get(k) is not None}
        for row in it["details"]:
            no = str(row.get("訂單編號") or "").strip()
            if not no or no in have_det:
                dup_det += 1
                continue
            have_det.add(no)
            fields = {k: v for k, v in row.items()
                      if k in _DETAIL_ROW_FIELDS and v is not None}
            fields.update(doc)
            fields["來源檔案"] = it["name"]
            if rid:
                fields["對帳單彙總"] = [rid]
            det_payload.append({"fields": _filter_fields(fields, t_std)})

    det_err = ""
    if det_payload:
        try:
            V.batch_create(b, t_std, det_payload)
        except DB.MultipleLedgersError:
            raise
        except Exception as e:
            det_err = str(e)[:250]

    results = [
        {"table": "10 對帳單彙總", "ok": not sum_err,
         "to_create": len(new_sum_ids), "skipped_duplicate": dup_sum,
         "warnings": [sum_err] if sum_err else []},
        {"table": "11 對帳單明細", "ok": not det_err,
         "to_create": len(det_payload), "skipped_duplicate": dup_det,
         "warnings": [det_err] if det_err else []},
    ]

    # ⑥ 讀回本批彙總（一次讀取同時供給複驗與附件歸檔）
    # 2026-12-10 處置定案：一律不刪。格式不合格的檔案已在寫入前擋掉，
    # 這裡只做複驗與標記（資料庫端 檢核結果 = 待確認），保留可追溯性。
    try:
        after_recs = V.all_records(b, t_stl)
    except DB.MultipleLedgersError:
        raise
    except Exception:
        after_recs = None
    checks = _settlement_check_summary(before_ids, purge_bad=False, recs=after_recs)
    # ⑦ 原件歸檔
    atts = attach_settlements(before_ids, recs=after_recs)

    _cache_clear("settlements")
    if not sum_err and not det_err:
        _cleanup_uploads(paths)      # 已寫入並歸檔，清掉上傳暫存
    return {"ok": not sum_err and not det_err,
            "results": results, "precheck": pre,
            "skipped_files": bad_files, "primary_fill": primary_fill,
            "checks": checks, "attachments": atts}



# ---------- 對帳單檢核 ----------
def _settlement_check_summary(before_ids, purge_bad=False, recs=None):
    """回報本批新增對帳單的「逐欄位格式驗證」與「四條勾稽」結果。

    before_ids: 寫入前的 record_id 集合；差集即本批新增。
    purge_bad:  2026-12-10 起預設 False —— 不刪資料，只標記。
                理由：寫入前已擋掉格式不合格的檔案，這裡是第二道複驗；
                刪除不可逆，且與「寫入前必先出清單」的原則衝突。
                若日後確需清除，明確傳 True 並先出清單。

    兩層防線：
      1) field_validate.SETTLEMENT_RULES — 逐欄位格式，能指出哪一欄錯
      2) 檢核1~4（資料庫公式欄位）— 金額勾稽，只能發現對不起來
    """
    import field_validate as FV
    b = _B()
    t_stl = _T("T_STL")
    try:
        if recs is None:
            recs = V.all_records(b, t_stl)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}

    new = [r for r in recs if r["record_id"] not in (before_ids or set())]
    items, purged = [], []
    for r in new:
        flat = {k: V.s(v) for k, v in r.items() if k != "record_id"}
        good, probs = FV.validate(flat, FV.SETTLEMENT_RULES)
        label = (V.s(r.get("報表識別號"))
                 or f"STL-{V.s(r.get('賣場帳號'))}-{V.s(r.get('銷帳序號'))}".strip("-"))
        item = {
            "no": label,
            "fmt_ok": good,
            "fmt_problems": [p["msg"] for p in probs],
            "c1": V.s(r.get("檢核1_合計")),
            "c2": V.s(r.get("檢核2_應開")),
            "c3": V.s(r.get("檢核3_未稅營業稅")),
            "c4": V.s(r.get("檢核4_營業稅率")),
            "result": V.s(r.get("檢核結果")),
        }
        # 格式不合格 → 隔離（刪除），不讓它污染後續統計
        if not good and purge_bad:
            try:
                DB.batch_delete(b, t_stl, [r["record_id"]])
                item["purged"] = True
                purged.append(label)
            except DB.MultipleLedgersError:
                raise
            except Exception as e:
                item["purge_error"] = str(e)[:120]
        items.append(item)

    kept = [i for i in items if not i.get("purged")]
    passed = sum(1 for i in kept if i["result"] == "已歸檔")
    return {"ok": True, "items": items, "total": len(items),
            "passed": passed, "pending": len(kept) - passed,
            "fmt_failed": len(purged), "purged": purged}



# ---------- 附件上傳與寫入 ----------
def open_with_excel(table_id, record_id, file_token, name):
    """從本機附件檔案庫取出原件，用系統預設程式（Excel）打開。

    複製到 open_cache/<token>/<原檔名>：同名不同版本不互相覆蓋，
    也不會在使用者正在編輯時被覆寫。僅允許安全文件／圖片副檔名。
    """
    fp = fetch_attachment(table_id, record_id, file_token, name)
    if not fp:
        return None, "本機檔案庫找不到此附件原件，請確認 storage/attachments 目錄是否完整。"
    raw_name = os.path.basename(name or os.path.basename(fp))
    safe = re.sub(r'[\\/:*?"<>|\x00]', "_", raw_name).strip(" .") or os.path.basename(fp)
    ext = os.path.splitext(safe)[1].lower()
    if ext not in OPEN_CACHE_ALLOW_EXT:
        return None, f"不支援直接開啟此類檔案（{ext or '無副檔名'}），請改用下載檢視"
    dst_dir = os.path.join(OPEN_CACHE, re.sub(r"[^\w.\-]", "_", file_token or "tok"))
    os.makedirs(dst_dir, exist_ok=True)
    try:
        dst = _safe_join(dst_dir, safe)
    except ValueError as e:
        return None, str(e)
    try:
        if not (os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(fp)):
            shutil.copyfile(fp, dst)
    except Exception as e:
        return None, f"複製檔案失敗：{e}"
    try:
        os.startfile(dst)          # Windows：交給預設程式（Excel / WPS）
    except AttributeError:
        return None, "此平台不支援直接用本機程式開啟"
    except Exception as e:
        return None, f"無法開啟：{e}"
    return dst, None


def attach_file(table_id, record_id, field_name, path):
    """將本機 PDF／Excel 原件存入 storage/attachments 並綁定至 PostgreSQL 紀錄。"""
    if not record_id:
        return False, "缺少 record_id"
    if not (path and os.path.exists(path)):
        return False, f"找不到檔案：{os.path.basename(path or '')}"
    try:
        return DB.save_attachment(_B(), _T(table_id), record_id, field_name, path, filename=_disp_name(path))
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return False, str(e)[:200]



def attach_settlements(before_ids, recs=None):
    """把原始 PDF 附加到「10 對帳單彙總」的『對帳單PDF』欄位。

    只處理本批新增（record_id 不在 before_ids 中）且附件欄尚為空的記錄；
    來源檔名取自該筆的『來源檔案』欄，到 _v3/uploads 找同名檔案。
    """
    attached, skipped, failed = [], [], []
    b = _B()
    t_stl = _T("T_STL")
    try:
        if recs is None:
            recs = V.all_records(b, t_stl)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:200],
                "attached": 0, "skipped": 0, "failed": []}
    for r in recs:
        if r["record_id"] in (before_ids or set()):
            continue
        no = (V.s(r.get("報表識別號"))
              or f"STL-{V.s(r.get('賣場帳號'))}-{V.s(r.get('銷帳序號'))}".strip("-"))
        if V.s(r.get("對帳單PDF")):
            skipped.append(no)
            continue
        src = os.path.basename(V.s(r.get("來源檔案")))
        path = os.path.join(UPLOAD_DIR, src) if src else ""
        if not (src and os.path.exists(path)):
            failed.append({"no": no, "error": f"找不到原始檔：{src or '(來源檔案為空)'}"})
            continue
        ok, info = attach_file(t_stl, r["record_id"], "對帳單PDF", path)
        if ok:
            attached.append({"no": no, "file": src})
        else:
            failed.append({"no": no, "error": info})
    return {"ok": True, "attached": len(attached), "skipped": len(skipped),
            "failed": failed, "items": attached}


def fetch_attachment(table_id, record_id, file_token, name):
    """從本地 storage/attachments 取得當前單帳套之附件本體路徑（強制單帳套檢核與 ledger_code 限定）。"""
    b = _B()
    if not file_token:
        return None
    return DB.get_attachment_path(file_token, ledger=b)



def xlsx_ingest(paths, commit=False):
    """xlsx 報表（錢包／進帳）→ Transaction Report+Detail / Summary+Income

    刻意複用既有資產，不重寫解析：
      - 類型辨識：inbox_scan.scan_xlsx（已能認 Transaction Report / Summary）
      - 錢包解析：v3_build_wallet_report.parse / collect（照蝦皮原始 9 欄）
      - 進帳解析：v3_import_income.parse / collect（Summary 明細欄位）
      - 來源檔案：commit 後 attach_file 存成本機資料庫附件（給「開啟」用）

    preview 與 commit 走同一套 collect，保證「看到的」等於「寫入的」。
    commit 後清空全部快取（清單與明細都要失效）。
    """
    import inbox_scan
    import v3_build_wallet_report as WR
    import v3_import_income as II
    import income_sheets as IS

    wal, inc, unk = [], [], []
    for p in paths:
        try:
            info = inbox_scan.scan_xlsx(p)
        except Exception as e:
            unk.append({"file": _disp_name(p), "type": "無法辨識", "note": str(e)[:80]})
            continue
        t = info.get("type") or "未識別"
        if t == "錢包報表":
            wal.append(p)
        elif t == "進帳報表":
            inc.append(p)
        else:
            unk.append({"file": _disp_name(p), "type": t,
                        "note": "不是錢包報表也不是進帳報表"})

    b = _B()
    t_shop = _T("T_SHOP")
    t_incsum = _T("T_INCSUM")
    t_income = _T("T_INCOME")
    t_fee = _T("T_FEE")
    t_adj = _T("T_ADJ")
    t_adjd = _T("T_ADJD")
    t_tr = _T("T_TR")
    TI = {"05 賣場": t_shop, "Summary": t_incsum}

    out = {"ok": True, "wallet": [], "income": [], "bad": [], "unknown": unk,
           "new_wd": 0, "new_inc": 0, "dup_wd": 0, "dup_inc": 0,
           "months": [], "written": False}

    new_inc = []
    wal_meta, inc_meta = {}, {}
    if wal:
        ok, bad, n_new, n_dup = WR.collect(wal, commit=commit, base=b)
        out["dup_wd"] = n_dup
        out["new_wd"] = n_new
        for d in ok:
            ck_tup = (d["賣家帳號"], d["開始日期"], d["結束日期"])
            wal_meta[d["檔名"]] = ck_tup
            wal_meta[_disp_name(d["檔名"])] = ck_tup
            out["wallet"].append({
                "file": _disp_name(d["檔名"]), "acct": d["賣家帳號"],
                "period": f"{d['開始日期']}~{d['結束日期']}",
                "ym": d["結算年月KEY"], "batch": d["批次"],
                "total_exp": d["支出總計"], "rows": d["rows"],
                "new": d["new"], "dup": d["dup"],
                "head_new": d.get("head_new", True),
                "full_month": bool(d.get("整月")),
                "mix": d.get("混用"),
                "n_exp": d.get("支出筆數", 0),
            })
        out["bad"] += [{"file": _disp_name(f), "err": e} for f, e in bad]
        # 2026-12-11：整月與分批混用 → 金額重複計算，整理成警告清單
        seen, mix = set(), []
        for w in out["wallet"]:
            m = w.get("mix")
            if not m:
                continue
            k = (m["acct"], m["ym"])
            if k in seen:
                continue
            seen.add(k)
            mix.append({"acct": m["acct"], "ym": m["ym"],
                        "full": m["full"], "part": m["part"]})
        out["mix_warn"] = mix

    if inc:
        ok, bad, new, dup = II.collect(inc, b, TI)
        out["dup_inc"] = dup
        for d in ok:
            inc_meta[d["_file"]] = (d["賣場帳號"], d["結算年月KEY"])
            out["income"].append({
                "file": _disp_name(d["_file"]), "acct": d["賣場帳號"],
                "ym": d["結算年月KEY"], "start": d["期間起"], "end": d["期間迄"],
                "indiv": d["營業額總計(個)"], "corp": d["全部入帳金額(公)"],
                "cost": d["總花費"], "dup": bool(d.get("_dup")),
                "new": 0 if d.get("_dup") else 1,
            })
            if not d.get("_dup"):
                new_inc.append(d["_row"])
        out["bad"] += [{"file": _disp_name(f), "err": e} for f, e in bad]
        if commit and new_inc:
            V.batch_create(b, t_incsum, new_inc)

    # Income / Service Fee / Adjustment(+Detail)
    TIS = {"Summary": t_incsum, "Income": t_income, "Service Fee Details": t_fee,
           "Adjustment": t_adj, "Adjustment Detail": t_adjd}
    if inc:
        is_ok, is_bad, is_st = IS.collect(inc, b, TIS, commit=commit)
        out["sheets"] = is_st
        out["sheet_rows"] = [{"acct": x["acct"], "start": x["start"],
                              "inc": len(x["income"]), "inc_new": x["_inc_new"],
                              "inc_dup": x["_inc_dup"],
                              "fee": len(x["fee"]), "fee_new": x["_fee_new"],
                              "fee_dup": x["_fee_dup"],
                              "det": len(x["adj_rows"]), "det_new": x["_det_new"],
                              "det_dup": x["_det_dup"],
                              "adj_total": x["adj_total"]} for x in is_ok]
        out["bad"] += [{"file": _disp_name(f), "err": e} for f, e in is_bad]

    out["new_inc"] = len(new_inc)
    out["months"] = sorted({d["ym"] for d in out["wallet"] if d["ym"]} |
                           {d.get("ym") for d in out["income"] if d.get("ym")})

    if not commit:
        return out

    # 來源檔案存成本機附件（給「預覽」用）；已附則跳過
    # 2026-12-11 修：原本這段有四個問題 —
    #   ① 比對不到表頭時靜默 continue，使用者只看到「新增 0」不知道原因
    #   ② attach_file 失敗的訊息被丟掉
    #   ③ 落地檔名帶 __N 尾碼，附件名變成「錢包報表__1.xlsx」而不是原檔名
    #   ④ 附件失敗仍無條件清掉 uploads，使用者無法重試
    att = out.setdefault("att", {"ok": 0, "skip": 0, "fail": []})
    att_root = os.path.join(HERE, "_v3")
    os.makedirs(att_root, exist_ok=True)

    def _attach(table_id, rec, path, label):
        """以原始檔名上傳附件（落地檔可能帶 __N 尾碼，用獨立暫存子目錄避免併發撞檔）。"""
        disp = _disp_name(path)
        src = path
        tmp_dir = None
        try:
            if os.path.basename(path) != disp:
                tmp_dir = tempfile.mkdtemp(prefix="att_", dir=att_root)
                src = os.path.join(tmp_dir, disp)
                shutil.copyfile(path, src)
            ok, info = attach_file(table_id, rec["record_id"], "來源檔案", src)
        finally:
            if tmp_dir and os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)
        if ok:
            att["ok"] += 1
        else:
            att["fail"].append({"file": disp, "err": str(info)[:160]})

    try:
        if inc:
            # 用 結算年月KEY 直接比對，不由期間起推導：
            # Summary 期間起是 03/01，但明細是 02/28，推導會得到不同月份。
            reps = {(V.s(r.get("賣場帳號")), V.s(r.get("結算年月KEY"))): r
                    for r in V.all_records(b, t_incsum)}
            for p in inc:
                meta = inc_meta.get(os.path.basename(p))
                if meta is None:
                    d, err = II.parse(p)
                    if err:
                        att["fail"].append({"file": _disp_name(p), "err": f"解析失敗：{err}"})
                        continue
                    meta = (d["賣場帳號"], d["結算年月KEY"])
                r = reps.get(meta)
                if not r:
                    att["fail"].append({"file": _disp_name(p),
                                        "err": f"找不到進帳表頭：{meta[0]}／{meta[1]}"})
                    continue
                if r.get("來源檔案"):
                    att["skip"] += 1
                    continue
                _attach(t_incsum, r, p, "進帳")

        if wal:
            # 2026-12-10：改用內容比對（帳號＋開始＋結束）。原本用「帳號_開始日期」
            # 是改名前的舊識別號格式，永遠查不到 → 錢包原件從來沒成功歸檔過。
            trs = {}
            for r in V.all_records(b, t_tr):
                k = WR.content_key(V.s(r.get("賣家帳號")),
                                   r.get("開始日期"), r.get("結束日期"))
                if k[0] and k[1]:
                    trs.setdefault(k, r)
            for p in wal:
                meta = wal_meta.get(os.path.basename(p))
                if meta is None:
                    d, err = WR.parse(p)
                    if err:
                        att["fail"].append({"file": _disp_name(p), "err": f"解析失敗：{err}"})
                        continue
                    meta = (d["賣家帳號"], d["開始日期"], d["結束日期"])
                ck = WR.content_key(meta[0], meta[1], meta[2])
                r = trs.get(ck)
                if not r:
                    att["fail"].append({
                        "file": _disp_name(p),
                        "err": f"找不到錢包表頭：{meta[0]}／{meta[1]}~{meta[2]}"})
                    continue
                if r.get("來源檔案"):
                    att["skip"] += 1
                    continue
                _attach(t_tr, r, p, "錢包")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        out.setdefault("att_err", []).append(str(e)[:160])

    out["months"] = sorted(set(out["months"]) |
                           {x.get("結算年月KEY") for x in new_inc if x.get("結算年月KEY")})
    out["written"] = True
    # 清全部快取：清單（inclist/wltlist）與明細（income:<rid>/wallet:<rid>）都要失效
    _cache_clear()
    # 2026-12-11：附件有失敗就保留 uploads，使用者可在同一頁重試；
    # 全部成功（或只是已存在）才清掉，避免本機堆積。
    if out.get("written") and not att["fail"] and not out.get("att_err"):
        _cleanup_uploads(paths)
    else:
        out["kept_uploads"] = [_disp_name(p) for p in paths]
    return out



# ---------- 稅單寫入與驗證 ----------
_tax_lock = threading.Lock()
_tax_fields_cache = {}


# 按年度 Base 暫存「01 公司」的統編與中文名稱，避免每張稅單重讀主檔。
_tax_name_cache = {}


_tax_id8 = TR.tax_id
_tax_chinese_name = TR.chinese_name


def _tax_company_index(base):
    hit = _tax_name_cache.get(base)
    if hit and time.monotonic() < hit[0]:
        return hit[1]
    index = TR.company_index(base)
    _tax_name_cache[base] = (time.monotonic() + 300, index)
    return index


def _resolve_taxpayer(parsed):
    original = _tax_chinese_name(parsed.get("納稅義務人"))
    code = _tax_id8(parsed.get("統一編號"))
    if code:
        base = _B()
        try:
            names = _tax_company_index(base).get(code, set())
        except DB.MultipleLedgersError:
            raise
        except Exception:
            if original and base == _B():
                return original
            raise ValueError("無法查詢「01 公司」，請檢查連線後重試") from None
        if base != _B():
            raise ValueError("帳務年度已切換，請確認年度後重試")
        if len(names) == 1:
            return next(iter(names))
        if names:
            raise ValueError(f"統編 {code} 對應多個中文名稱，請核對「01 公司」")
    if original:
        return original
    if not code:
        raise ValueError("未取得中文納稅義務人及有效的 8 碼統一編號")
    raise ValueError(f"統編 {code} 在「01 公司」查無中文名稱，請補齊公司資料")



def _tax_valid_fields():
    """稅單表的欄位名集合（依 Base 快取）。"""
    b = _B()
    if b not in _tax_fields_cache:
        _tax_fields_cache[b] = {f.get("name") for f in V.field_list(b, _T("T_TAX"))}
    return _tax_fields_cache[b]


def _tax_existing_nos():
    # 沿用只存在記憶體的快取，保留兩欄舊值與附件識別資訊供重傳比對。
    b = _B()
    rows = _cache_get("tax_nos")
    if rows is None:
        rows = _cache_put("tax_nos", TR.by_number(TR.read_rows(b)))
    return rows


def _parse_tax_pdf(path):
    try:
        result = PC.parse(path, CPF.TAX_PROFILE)
        if not result["warnings"]:
            return result["fields"], "coord"
    except Exception:
        pass
    import tax_parse
    return tax_parse.parse_pdf(path), "tax_parse"


def _tax_review(body):
    action = body.get("action")
    try:
        if action == "start":
            return TR.start(body)
        if action == "step":
            return TR.step(body, fetch_attachment, _parse_tax_pdf)
        if action == "apply":
            with _tax_lock:
                return TR.apply(body)
        return {"ok": False, "error": "無效的稅單操作"}
    except DB.MultipleLedgersError:
        raise
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return {"ok": False, "error": "稅單處理失敗，請核對連線與資料後重新比對"}


def tax_create_record(filename, pdf_path=None):
    """解析稅單 PDF 並建立記錄；解析由 tax_parse.py／座標引擎負責，四條檢核公式在資料庫端自動判斷。

    稅單須有 PDF，並在建立記錄前確認中文納稅義務人。
    用 _tax_lock 序列化寫入，確保重複稅單號判斷與快取更新一致。
    """
    with _tax_lock:
        return _tax_create_locked(filename, pdf_path)


def _tax_create_locked(filename, pdf_path=None):
    import tax_parse

    if not pdf_path or not os.path.isfile(pdf_path):
        return {"ok": False, "file": filename, "error": "缺少稅單 PDF，未寫入"}
    try:
        parsed, engine = _parse_tax_pdf(pdf_path)
    except Exception:
        _cleanup_uploads([pdf_path])
        return {"ok": False, "file": filename, "error": "PDF 解析失敗，未寫入"}
    no = V.s(parsed.get("稅單號碼")).strip()
    if not re.fullmatch(r"A[A-Z]I[0-9A-Z]{11}", no):
        _cleanup_uploads([pdf_path])
        return {"ok": False, "file": filename, "error": "稅單號碼缺失或格式不符，無法判斷是否重複，未寫入"}
    existing = _tax_existing_nos()
    if no in existing and (existing[no] or {}).get("new_upload"):
        _cache_clear("tax_nos")
        existing = _tax_existing_nos()
        if no not in existing:
            existing[no] = None
    if no in existing:
        try:
            row = existing[no]
            if not row:
                return {"ok": False, "file": filename, "error": "稅單號碼重複或原紀錄未確認，未更新"}
            base = _B()
            item = TR.compare(base, row, _tax_company_index(base), parsed, filename=filename,
                              personal_companies=TR.personal_company_index(base))
            if item.get("error"):
                return {"ok": False, "file": filename, "error": item["error"] + "，未更新"}
            if item.get("ticket"):
                return {"ok": True, "file": filename, "skipped": True,
                        "reason": "有差異，待確認", "review": item}
            return {"ok": True, "file": filename, "skipped": True,
                    "reason": f"稅單號碼 {no} 已存在，兩欄一致，略過"}
        finally:
            _cleanup_uploads([pdf_path])

    # 新稅單沿用建立記錄和附加原件流程。
    parsed["稅單號碼"] = no
    fields = {k: v for k, v in parsed.items()
              if not k.startswith("_") and v is not None}
    # 2026-12-10 S5：統一識別號 {TYPE}-{主體}-{YYYYMM}
    # 主欄位名是「報表識別號」（四表統一），不是「稅單識別號」——
    # 用錯名字會讓整個 batch-create 回 800030201 not_found，整筆寫不進去。
    if parsed.get("稅單號碼"):
        _ym = re.sub(r"[^0-9]", "", parsed.get("進口年月") or "")[:6]
        fields["報表識別號"] = (f"TAX-{parsed['稅單號碼']}-{_ym}" if _ym
                                else f"TAX-{parsed['稅單號碼']}")
    # 白名單：只送表上真的存在的欄位。解析端的欄位名若與表不同（改過 schema、
    # 舊欄位名殘留），先過濾未知欄位以免污染資料。
    _valid = _tax_valid_fields()
    _dropped = sorted(k for k in fields if k not in _valid)
    if _dropped:
        fields = {k: v for k, v in fields.items() if k in _valid}

    try:
        name = _resolve_taxpayer(parsed)
        if "納稅義務人" not in _valid:
            raise ValueError("稅單表缺少「納稅義務人」欄位")
    except ValueError as exc:
        _cleanup_uploads([pdf_path])
        return {"ok": False, "file": filename, "error": f"{exc}，未寫入"}
    parsed["納稅義務人"] = fields["納稅義務人"] = name
    # 若為自然人遮罩身分證字號（如 F******936），於寫入前嘗試依「01 公司」唯一匹配並還原為完整身分證字號
    if "*" in V.s(fields.get("統一編號")):
        unmasked_pid = TR.resolve_personal_id(fields.get("統一編號"), name, TR.personal_company_index(_B()))
        if unmasked_pid:
            parsed["統一編號"] = fields["統一編號"] = unmasked_pid
    t_tax = _T("T_TAX")
    try:
        rids = DB.batch_create(_B(), t_tax, [fields])
    except DB.MultipleLedgersError:
        _cleanup_uploads([pdf_path])
        raise
    except Exception as e:
        _cleanup_uploads([pdf_path])
        return {"ok": False, "file": filename, "error": f"寫入失敗：{str(e)[:200]}"}
    existing[no] = None
    attached, aerr = False, None
    if pdf_path and rids:
        attached, info = attach_file(t_tax, rids[0], "稅單PDF", pdf_path)
        if not attached:
            aerr = info
    if rids:
        existing[no] = TR.snapshot(dict(fields, record_id=rids[0]))
        existing[no]["new_upload"] = True
    ok, errs = (True, [])
    if parsed is not None:
        try:
            ok, errs = tax_parse.validate(parsed)
        except Exception as e:
            ok, errs = False, [f"驗證失敗：{str(e)[:120]}"]
    if not pdf_path or attached:
        _cleanup_uploads([pdf_path])
    return {"ok": True, "file": filename,
            "record_ids": rids,
            "parsed": parsed, "check_ok": ok, "check_errs": errs,
            "attached": attached, "attach_err": aerr,
            "engine": engine}


# ---------- 工作台原生資料夾選擇（僅接受本機工作台發起的選取） ----------
_picker_lock = threading.Lock()
_folder_lock = threading.Lock()
_folder_files = OrderedDict()
_FOLDER_TTL = 12 * 3600
_FOLDER_MAX_FILES = 50000


def _choose_report_folder():
    # Tk 使用獨立進程，避免 HTTP 工作執行緒相互干擾。
    picker = """
import sys, tkinter as tk
from tkinter import filedialog
root = tk.Tk()
root.withdraw()
try:
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(parent=root, title="選擇報表資料夾", mustexist=True)
    sys.stdout.buffer.write((folder or "").encode("utf-8"))
finally:
    root.destroy()
"""
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", picker],
                            capture_output=True, check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return result.stdout.decode("utf-8")


def _folder_listing(folder):
    import secrets
    import stat
    root = os.path.realpath(folder)
    base = os.path.basename(root) or "報表"
    entries, selected = [], {}
    expires = time.monotonic() + _FOLDER_TTL
    # 僅阻擋真正的符號連結與掛載點，避免誤殺 OneDrive / NAS 隨選檔案的雲端佔位重解析點。
    link_tags = {
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
        getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
    }

    def visit(parent, prefix):
        try:
            with os.scandir(parent) as stream:
                children = sorted(stream, key=lambda entry: entry.name.casefold())
        except OSError:
            entries.append({"unreadable": prefix})
            return
        for child in children:
            relative = prefix + "/" + child.name
            try:
                meta = child.stat(follow_symlinks=False)
                if child.is_symlink() or getattr(meta, "st_reparse_tag", 0) in link_tags:
                    entries.append({"unreadable": relative})
                    continue
                if stat.S_ISDIR(meta.st_mode):
                    visit(child.path, relative)
                    continue
                if not stat.S_ISREG(meta.st_mode):
                    continue
                item = {"name": child.name, "webkitRelativePath": relative,
                        "size": meta.st_size, "lastModified": meta.st_mtime_ns // 1000000}
                if (child.name.lower().endswith((".pdf", ".xlsx", ".xls"))
                        and _valid_upload_name(child.name) and 0 < meta.st_size <= MAX_UPLOAD):
                    key = secrets.token_urlsafe(24)
                    selected[key] = (expires, child.path, meta.st_size, meta.st_mtime_ns)
                    item["folderKey"] = key
                entries.append(item)
            except OSError:
                entries.append({"unreadable": relative})

    visit(root, base)
    with _folder_lock:
        now = time.monotonic()
        for key in [k for k, row in _folder_files.items() if row[0] <= now]:
            del _folder_files[key]
        for key, row in selected.items():
            _folder_files[key] = row
        while len(_folder_files) > _FOLDER_MAX_FILES:
            _folder_files.popitem(last=False)
    return {"ok": True, "files": entries}


def _upload_bytes(body):
    if "folderKey" not in body:
        return base64.b64decode(body["data"])
    # 不接受前端提供的路徑，僅允許使用者親自選過且未被替換的報表。
    with _folder_lock:
        item = _folder_files.get(str(body["folderKey"]))
    if not item or item[0] <= time.monotonic():
        raise ValueError("資料夾選取已失效，請清除清單並重新選取")
    _, path, size, modified = item
    if body.get("name") != os.path.basename(path) or os.path.realpath(path) != path:
        raise ValueError("報表路徑已變更，請重新選取")
    with open(path, "rb") as source:
        meta = os.fstat(source.fileno())
        if (meta.st_size, meta.st_mtime_ns) != (size, modified):
            raise ValueError("報表已變更，請重新選取")
        data = source.read(MAX_UPLOAD + 1)
        if len(data) != size or os.fstat(source.fileno()).st_mtime_ns != modified:
            raise ValueError("報表讀取期間已變更，請重新選取")
        return data



# ---------- HTTP ----------
BIND_HOST = os.environ.get("SHOPEE_BIND_HOST", "0.0.0.0").strip() or "0.0.0.0"

_STATIC_MIME = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".map": "application/json; charset=utf-8",
}

_ALLOWED_ORIGINS = {
    f"http://127.0.0.1:{PORT}",
    f"http://localhost:{PORT}",
    f"http://[::1]:{PORT}",
}


def _lan_ips():
    """偵測本機主要區網 IPv4 位址（排除 loopback 與 169.254.*）。"""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.168.0.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith(("127.", "169.254.")):
                ips.append(ip)
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_LAN_HOST_SUFFIXES = (
    ".local", ".lan", ".internal", ".home", ".intranet",
    ".synology.me", ".quickconnect.to", ".ts.net",
)


def _has_local_desktop():
    return bool(os.name == "nt" and not UPD.is_docker())


def _is_private_lan_origin(orig, host_hdr=""):
    """允許本機 loopback、明確白名單、或與請求 Host 一致的區網／NAS／Tailscale 來源。"""
    orig = (orig or "").strip()
    if not orig:
        return False
    orig_clean = orig.rstrip("/")
    if orig_clean in _ALLOWED_ORIGINS:
        return True
    extra_raw = os.environ.get("SHOPEE_ALLOWED_ORIGINS") or ""
    if extra_raw:
        extra_origins = {x.strip().rstrip("/").lower() for x in extra_raw.split(",") if x.strip()}
        if orig_clean.lower() in extra_origins:
            return True
    try:
        u = urlparse(orig_clean)
        port = u.port
    except Exception:
        return False
    if u.scheme not in ("http", "https"):
        return False
    if u.username or u.password or u.path not in ("", "/") or u.query or u.fragment:
        return False
    host = (u.hostname or "").strip().lower()
    if not host:
        return False
    if u.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"):
        return True
    default_port = 443 if u.scheme == "https" else 80
    eff_port = port or default_port
    host_netloc = f"[{host}]" if ":" in host else host
    req_host = (host_hdr or "").strip().lower()
    if not req_host:
        return False
    orig_netlocs = {u.netloc.lower(), f"{host_netloc}:{eff_port}"}
    if eff_port == default_port:
        orig_netlocs.add(host_netloc)
    if req_host not in orig_netlocs:
        return False
    try:
        ip = ipaddress.ip_address(host)
        return bool(
            ip.is_private
            or ip.is_loopback
            or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET)
        )
    except ValueError:
        if host.startswith(".") or host.endswith("."):
            return False
        if "." not in host:
            return True
        return any(host.endswith(suf) and len(host) > len(suf) for suf in _LAN_HOST_SUFFIXES)


class H(BaseHTTPRequestHandler):
    timeout = 30

    def _is_local_client(self):
        ip = (self.client_address[0] or "").strip()
        return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _allowed_origin(self):
        orig = (self.headers.get("Origin") or "").strip()
        return orig if _is_private_lan_origin(orig, self.headers.get("Host") or "") else None

    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        origin = self._allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Workbench-Update")
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # 瀏覽器重新整理或關閉分頁時會中斷連線，屬正常現象，不該噴 traceback
            pass

    def _send_file(self, fp, ctype="text/html; charset=utf-8", download_name=None, cache_control="no-store"):
        """直接回傳本機檔案（供根路徑載入工作台頁面、靜態資源或附件下載）"""
        try:
            with open(fp, "rb") as f:
                body = f.read()
        except OSError as e:
            self._send(api_err(f"讀取頁面失敗：{e}", "ERR_INTERNAL"), 500)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if download_name:
            safe_disp = os.path.basename(download_name)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(safe_disp)}")
        self.send_header("Cache-Control", cache_control)
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def _send_html_text(self, msg, code=500):
        """給『另開新視窗』用的簡易錯誤頁，避免使用者看到裸 JSON"""
        safe_msg = html.escape(str(msg or ""), quote=True)
        body = ("<!DOCTYPE html><html lang='zh-Hant'><head><meta charset='utf-8'>"
                "<title>無法預覽</title></head>"
                "<body style='font-family:sans-serif;padding:40px;color:#333'>"
                f"<h3 style='font-weight:500'>無法預覽附件</h3><p>{safe_msg}</p>"
                "</body></html>").encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def _json_body(self):
        self._body_too_large = False
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n <= 0:
            return None
        if n > MAX_JSON_BODY:
            self._body_too_large = True
            return None
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return None

    def do_OPTIONS(self):
        req_origin = (self.headers.get("Origin") or "").strip()
        origin = self._allowed_origin()
        if req_origin and not origin:
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(204)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Workbench-Update")
        self.end_headers()

    def do_GET(self):
        return self._do_GET()

    def _do_GET(self):
        u = urlparse(self.path)
        p = u.path
        force = parse_qs(u.query).get("force", ["0"])[0] in ("1", "true", "yes")
        try:
            if p == "/api/update/version":
                self._send(UPD.version_info())
                return
            if p == "/api/update/check":
                self._send(UPD.check_update(force=force))
                return
            if p in ("/", "/index.html", "/v2"):
                fp = os.path.join(HERE, "workbench_ui.html")
                if os.path.exists(fp):
                    self._send_file(fp)
                else:
                    self._send(api_err("找不到工作台頁面", "ERR_NOT_FOUND"), 404)
                return
            if p == "/v1":
                fp = os.path.join(HERE, "工作台_正式版_v1.0.html")
                if os.path.exists(fp):
                    self._send_file(fp)
                else:
                    self._send(api_err("找不到 工作台_正式版_v1.0.html", "ERR_NOT_FOUND"), 404)
                return
            if p.startswith("/static/"):
                rel = unquote(p[len("/static/"):])
                if not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
                    self._send(api_err("無效的靜態資源路徑", "ERR_BAD_REQUEST"), 400)
                    return
                parts = [seg for seg in rel.split("/") if seg]
                if not parts or any(seg in (".", "..") for seg in parts):
                    self._send(api_err("無效的靜態資源路徑", "ERR_BAD_REQUEST"), 400)
                    return
                base_real = os.path.realpath(os.path.join(HERE, "static"))
                target_real = os.path.realpath(os.path.join(base_real, *parts))
                try:
                    in_static = os.path.commonpath([base_real, target_real]) == base_real
                except ValueError:
                    in_static = False
                if not in_static or target_real == base_real:
                    self._send(api_err("禁止存取靜態目錄外路徑", "ERR_FORBIDDEN"), 403)
                    return
                if not os.path.isfile(target_real):
                    self._send(api_err("找不到靜態資源", "ERR_NOT_FOUND"), 404)
                    return
                ext = os.path.splitext(target_real)[1].lower()
                ctype = _STATIC_MIME.get(ext) or _mime_of(target_real)
                self._send_file(target_real, ctype=ctype, cache_control="no-cache")
                return
            # 允許直接以檔名開啟本目錄下的 HTML（含中文檔名）。
            # 只接受單層安全檔名，禁止路徑穿越；其餘交給後面的 API / 404 處理。
            if p.lower().endswith((".html", ".htm")):
                name = unquote(p.lstrip("/"))
                try:
                    fp = _safe_join(HERE, name)
                except ValueError:
                    fp = None
                if fp and os.path.isfile(fp):
                    self._send_file(fp)
                    return
            # 附件預覽：強制先執行即時單帳套檢核，再依當前單帳套 ledger_code + file_token 取件
            if p == "/att":
                _B()
                qs = parse_qs(u.query)
                tid = qs.get("t", [""])[0]
                rid = qs.get("r", [""])[0]
                tok = qs.get("f", [""])[0]
                nm = qs.get("n", [""])[0]
                if not (tid and rid and tok):
                    self._send_html_text("缺少參數，無法取得附件", 400)
                    return
                fp = fetch_attachment(tid, rid, tok, nm)
                if fp:
                    dl = qs.get("dl", [""])[0] in ("1", "true", "yes")
                    self._send_file(fp, _mime_of(fp), download_name=(nm or os.path.basename(fp)) if dl else None)
                else:
                    self._send_html_text(
                        "本機檔案庫找不到此附件原件，請確認 storage/attachments 目錄是否完整。", 404)
                return
            if p == "/open-excel":
                self._send(api_err("請改用 POST /open-excel", "ERR_METHOD_NOT_ALLOWED"), 405)
                return

            qs = parse_qs(u.query)

            def _qint(k, d, lo=0, hi=5000):
                try:
                    v = int(qs.get(k, [str(d)])[0] or d)
                    return max(lo, min(hi, v))
                except Exception:
                    return d

            if p == "/api/settlements":
                self._send(fetch_settlements(
                    force, limit=_qint("limit", 200, 1, 500), offset=_qint("offset", 0, 0, 1000000),
                    dlimit=_qint("dlimit", 200, 1, 500), doffset=_qint("doffset", 0, 0, 1000000)))
            elif p == "/api/tables":
                self._send(fetch_tables())
            elif p == "/api/dimensions":
                self._send(fetch_dimensions(force))
            elif p == "/api/tax":
                self._send(fetch_tax(
                    force,
                    limit=_qint("limit", 200, 1, 500),
                    offset=_qint("offset", 0, 0, 1000000),
                    q=qs.get("q", [""])[0],
                    stat=qs.get("stat", [""])[0],
                    ym=qs.get("ym", [""])[0],
                    tax_id=qs.get("tax_id", [""])[0]))
            elif p == "/api/tax/stat":
                self._send(fetch_tax_stat(force))
            elif p == "/api/wallet-list":
                self._send(fetch_wallet_list(force))
            elif p == "/api/wallet-detail":
                qs = parse_qs(u.query)
                self._send(fetch_wallet_detail(qs.get("rid", [""])[0], force))
            elif p == "/api/wallet-withdraw-candidates":
                qs = parse_qs(u.query)
                only_unlinked = qs.get("only_unlinked", ["1"])[0] not in ("0", "false", "False")
                self._send(fetch_wallet_withdraw_candidates(
                    ym=qs.get("ym", [""])[0],
                    batch=qs.get("batch", [""])[0],
                    acct=qs.get("acct", [""])[0],
                    status=qs.get("status", [""])[0],
                    only_unlinked=only_unlinked,
                    force=force))
            elif p == "/api/fund-alerts":
                qs = parse_qs(u.query)
                idle_days = _qint("idle_days", 15, 1, 365)
                self._send(fetch_fund_alerts(idle_days=idle_days, force=force))
            elif p == "/api/closing/status":
                self._send(DB.list_closing_status(_B()))
            elif p == "/api/audit-logs":
                qs = parse_qs(u.query)
                self._send(DB.list_audit_logs(
                    _B(),
                    limit=_qint("limit", 100, 1, 500),
                    offset=_qint("offset", 0, 0, 1000000),
                    table_name=qs.get("table", [""])[0],
                    action=qs.get("action", [""])[0],
                    ym_key=qs.get("ym", [""])[0],
                    q=qs.get("q", [""])[0]))
            elif p == "/api/backup/status":
                self._send(BKP.get_backup_status(force=force))
            elif p == "/api/backup/download":
                qs = parse_qs(u.query)
                fn = qs.get("file", [""])[0]
                fp = BKP.get_backup_file_path(fn)
                if not fp:
                    self._send(api_err("找不到指定的備份檔案", "ERR_NOT_FOUND"), 404)
                else:
                    ctype = "application/gzip" if fp.name.endswith(".gz") else "application/sql; charset=utf-8"
                    self._send_file(str(fp), ctype=ctype, download_name=fp.name)
            elif p == "/api/income-list":
                self._send(fetch_income_list(force))
            elif p == "/api/income-report":
                qs = parse_qs(u.query)
                self._send(fetch_income_report(qs.get("rid", [""])[0], force))
            elif p == "/api/xlsx-preview":
                qs = parse_qs(u.query)
                res = XV.render_xlsx_preview(
                    _B(),
                    table_name=qs.get("table", [""])[0],
                    record_id=qs.get("rid", [""])[0],
                    sheet_name=qs.get("sheet", [""])[0],
                    offset=_qint("offset", 0, 0, 1000000),
                    limit=_qint("limit", 250, 20, 1000),
                )
                self._send(res)
            elif p == "/api/batch-withdraw":
                qs = parse_qs(u.query)
                self._send(fetch_batch_withdraw(
                    qs.get("ym", [""])[0],
                    qs.get("op", [""])[0],
                    qs.get("settle", [""])[0],
                    force))
            elif p == "/api/withdraw-detail":
                self._send(fetch_withdraw_detail(force))
            elif p == "/api/expenses":
                self._send(fetch_expenses(force))
            elif p == "/api/expense-subitems":
                self._send(fetch_expense_subitems(force))
            elif p == "/api/rates":
                self._send(fetch_rates(force))
            elif p == "/api/rates/spreads":
                self._send(fetch_operator_spreads(force))
            elif p == "/api/rates/taishin-live":
                res = fetch_taishin_cny_rate()
                self._send(res, 200 if res.get("ok") else 502)
            elif p == "/api/withdraw-avail":
                qs = parse_qs(u.query)
                self._send(fetch_withdraw_avail(
                    acct=qs.get("acct", [""])[0],
                    ym=qs.get("ym", [""])[0],
                    exclude_rid=qs.get("exclude_rid", [""])[0],
                    force=force))
            elif p == "/api/tax/query":
                qs = parse_qs(u.query)
                self._send(query_tax(
                    tax_id=qs.get("tax_id", [""])[0],
                    date_from=qs.get("from", [""])[0],
                    date_to=qs.get("to", [""])[0]))
            elif p == "/health":
                _B()
                self._send({"ok": True, "service": "workbench-pg-v1", "engine": "postgresql",
                            "version": APP_VERSION, "port": PORT,
                            "local_desktop": _has_local_desktop()})
            else:
                self._send(api_err("not found", "ERR_NOT_FOUND"), 404)
        except DB.MultipleLedgersError as e:
            self._send(api_err(str(e), "ERR_MULTIPLE_LEDGERS",
                               ledger_codes=e.ledger_codes, sources=e.codes_by_table), 409)
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            self._send(api_err(str(e), "ERR_INTERNAL"), 500)

    def do_POST(self):
        if urlparse(self.path).path == "/api/update/install":
            req_origin = (self.headers.get("Origin") or "").strip()
            if req_origin and not self._allowed_origin():
                self._send(api_err("禁止跨站請求", "ERR_FORBIDDEN"), 403)
                return
            if (self.headers.get("X-Workbench-Update") or "").strip() != "confirm":
                self._send(api_err("缺少更新確認標頭", "ERR_FORBIDDEN"), 403)
                return
            body = self._json_body() or {}
            res = UPD.install_update(
                tag=V.s(body.get("tag")),
                shutdown_cb=(_HTTP_SRV.shutdown if _HTTP_SRV else None),
            )
            self._send(res, 200 if res.get("ok") else 400)
            return
        return self._do_POST()


    def _do_POST(self):
        p = urlparse(self.path).path
        req_origin = (self.headers.get("Origin") or "").strip()
        if req_origin and not self._allowed_origin():
            self._send(api_err("禁止跨站請求", "ERR_FORBIDDEN"), 403)
            return
        try:
            body = self._json_body()
            if body is None and getattr(self, "_body_too_large", False):
                self._send(api_err("請求資料超過大小上限", "ERR_PAYLOAD_TOO_LARGE"), 413); return

            def _resolve_upload_files(files_list, require_all=True):
                paths = []
                for name in files_list:
                    try:
                        fp = _safe_join(UPLOAD_DIR, name)
                    except ValueError as ve:
                        self._send(api_err(str(ve), "ERR_BAD_REQUEST"), 400); return None
                    if not os.path.exists(fp):
                        if require_all:
                            self._send(api_err(f"檔案不存在：{name}", "ERR_NOT_FOUND"), 404); return None
                        continue
                    paths.append(fp)
                return paths

            if p == "/open-excel":
                _B()
                if not (self._is_local_client() and _has_local_desktop()):
                    msg = ("目前服務運行於無桌面環境（如 NAS / Docker），請透過瀏覽器下載後於本機開啟 Excel"
                           if not _has_local_desktop()
                           else "內網遠端電腦請透過瀏覽器下載後於本機開啟 Excel")
                    self._send(api_err(msg, "ERR_FORBIDDEN"), 403); return
                if not body:
                    self._send(api_err("缺少參數", "ERR_BAD_REQUEST"), 400); return
                tid = body.get("t", "")
                rid = body.get("r", "")
                tok = body.get("f", "")
                nm = body.get("n", "")
                if not (tid and rid and tok):
                    self._send(api_err("缺少參數", "ERR_BAD_REQUEST"), 400); return
                fp, err = open_with_excel(tid, rid, tok, nm)
                self._send({"ok": bool(fp), "file": fp or "", "error": err or ""})

            elif p == "/api/batch-withdraw/commit":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                self._send(commit_batch_withdraw(body.get("ym", ""), body.get("rows") or []))

            elif p == "/api/withdraw-detail/create":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                res = withdraw_create(body.get("record") or body,
                                      force_over=bool(body.get("force_over")))
                self._send(res, 400 if res.get("code") in ("ERR_BAD_REQUEST", "ERR_OVER_LIMIT") else 200)

            elif p == "/api/withdraw-detail/update":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                res = withdraw_update(body.get("record_id"), body.get("record") or body,
                                      force_over=bool(body.get("force_over")))
                self._send(res, 400 if res.get("code") in ("ERR_BAD_REQUEST", "ERR_OVER_LIMIT") else 200)

            elif p == "/api/withdraw-detail/delete":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                res = withdraw_delete(body.get("record_id"))
                self._send(res, 400 if res.get("code") == "ERR_BAD_REQUEST" else 200)

            elif p in ("/api/expenses/create", "/api/expenses/detail/create"):
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                rec = body.get("record") if isinstance(body.get("record"), dict) else body
                res = expense_create(rec)
                code = res.get("code")
                status = 423 if code == "ERR_MONTH_LOCKED" else (400 if code == "ERR_BAD_REQUEST" else (500 if not res.get("ok") else 200))
                self._send(res, status)

            elif p in ("/api/expenses/update", "/api/expenses/detail/update"):
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                rec = body.get("record") if isinstance(body.get("record"), dict) else body
                res = expense_update(body.get("record_id"), rec)
                code = res.get("code")
                status = 423 if code == "ERR_MONTH_LOCKED" else (404 if code == "ERR_NOT_FOUND" else (400 if code == "ERR_BAD_REQUEST" else (500 if not res.get("ok") else 200)))
                self._send(res, status)

            elif p in ("/api/expenses/delete", "/api/expenses/detail/delete"):
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                res = expense_delete(body.get("record_id"))
                code = res.get("code")
                status = 423 if code == "ERR_MONTH_LOCKED" else (400 if code == "ERR_BAD_REQUEST" else (500 if not res.get("ok") else 200))
                self._send(res, status)

            elif p == "/api/expense-subitems/create":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                rec = body.get("record") if isinstance(body.get("record"), dict) else body
                try:
                    res = DB.create_expense_subitem(
                        _B(),
                        name=rec.get("name"),
                        sort_order=rec.get("sort_order"),
                        operator=rec.get("operator") or "管理者",
                    )
                    _cache_clear("expenses", "expense_subitems")
                    self._send(res)
                except ValueError as e:
                    code = "ERR_DUPLICATE" if "已存在" in str(e) else "ERR_BAD_REQUEST"
                    self._send(api_err(str(e), code), 400)

            elif p == "/api/expense-subitems/update":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                rec = body.get("record") if isinstance(body.get("record"), dict) else body
                try:
                    res = DB.update_expense_subitem(
                        _B(),
                        record_id=body.get("record_id") or rec.get("record_id") or "",
                        name=rec.get("name"),
                        sort_order=rec.get("sort_order"),
                        operator=rec.get("operator") or "管理者",
                    )
                    _cache_clear("expenses", "expense_subitems")
                    self._send(res)
                except LookupError as e:
                    self._send(api_err(str(e), "ERR_NOT_FOUND"), 404)
                except ValueError as e:
                    code = "ERR_DUPLICATE" if "已存在" in str(e) else "ERR_BAD_REQUEST"
                    self._send(api_err(str(e), code), 400)

            elif p == "/api/expense-subitems/delete":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                try:
                    res = DB.delete_expense_subitem(
                        _B(),
                        record_id=body.get("record_id") or "",
                        operator=body.get("operator") or "管理者",
                    )
                    _cache_clear("expenses", "expense_subitems")
                    self._send(res)
                except LookupError as e:
                    self._send(api_err(str(e), "ERR_NOT_FOUND"), 404)
                except ValueError as e:
                    self._send(api_err(str(e), "ERR_BAD_REQUEST"), 400)

            elif p == "/api/income-report/ack":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                rid = V.s(body.get("record_id") or body.get("rid")).strip()
                if not rid:
                    self._send(api_err("缺少 record_id", "ERR_BAD_REQUEST"), 400); return
                b = _B()
                t_incsum = _T("T_INCSUM")
                rec = DB.get_record(b, t_incsum, rid)
                if not rec:
                    self._send(api_err("找不到指定的進帳報表", "ERR_NOT_FOUND"), 404); return
                ack = bool(body.get("ack", True))
                note = V.s(body.get("note")).strip()[:300]
                if ack:
                    patch = {
                        "原檔差異核可": True,
                        "差異核可備註": note or "確認為蝦皮原檔差異，實收金額無誤",
                        "差異核可時間": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                else:
                    patch = {
                        "原檔差異核可": False,
                        "差異核可備註": "",
                        "差異核可時間": "",
                    }
                DB.batch_update(b, t_incsum, {rid: patch}, run_hooks=False)
                _cache_clear("inclist", "income:" + rid)
                self._send({"ok": True, "rid": rid, "ack": {
                    "ok": patch["原檔差異核可"],
                    "note": patch["差異核可備註"],
                    "at": patch["差異核可時間"],
                }})

            elif p == "/api/write":
                if not body:
                    self._send(api_err("缺少 JSON body", "ERR_BAD_REQUEST"), 400); return
                key = body.get("table")
                if key not in TABLES:
                    self._send(api_err(f"未知表：{key}", "ERR_BAD_REQUEST"), 400); return
                mode = body.get("mode", "create")
                payload = body.get("record") or body.get("records")
                if not payload:
                    self._send(api_err("缺少 record", "ERR_BAD_REQUEST"), 400); return
                payload = map_fields(key, payload, mode)
                res = pg_write(_T(TABLES[key]), payload, mode, body.get("record_id"))
                if res.get("ok"):
                    _cache_clear("dimensions", "shop_map", "batch")
                    if key == "company":
                        _tax_name_cache.clear()
                        _cache_clear("tax", "taxstat", "tax_nos")
                    elif key in ("shop", "bank", "person"):
                        _cache_clear("inclist", "settlements", "withdraw", "expenses")
                self._send(res)

            elif p == "/api/upload-preview":
                if not body or not body.get("files"):
                    self._send(api_err("缺少 files", "ERR_BAD_REQUEST"), 400); return
                paths = _resolve_upload_files(body["files"], require_all=True)
                if paths is None:
                    return
                self._send(run_pdf_tool("all", paths, dry_run=True))

            elif p == "/api/xlsx-preview":
                if not body or not body.get("files"):
                    self._send(api_err("缺少 files", "ERR_BAD_REQUEST"), 400); return
                paths = _resolve_upload_files(body["files"], require_all=True)
                if paths is None:
                    return
                self._send(xlsx_ingest(paths, commit=False))

            elif p == "/api/xlsx-commit":
                if not body or not body.get("files"):
                    self._send(api_err("缺少 files", "ERR_BAD_REQUEST"), 400); return
                paths = _resolve_upload_files(body["files"], require_all=False)
                if paths is None:
                    return
                if not paths:
                    self._send(api_err("找不到已上傳的檔案", "ERR_BAD_REQUEST"), 400)
                    return
                self._send(xlsx_ingest(paths, commit=True))

            elif p == "/api/upload-commit":
                if not body or not body.get("files"):
                    self._send(api_err("缺少 files", "ERR_BAD_REQUEST"), 400); return
                paths = _resolve_upload_files(body["files"], require_all=False)
                if paths is None:
                    return
                if not paths:
                    self._send(api_err("找不到已上傳的檔案", "ERR_BAD_REQUEST"), 400)
                    return
                # ① 解析 + 寫入前逐欄位驗證 + 寫入兩張表 + 檢核 + 附件（單一步驟）
                self._send(settlement_ingest(paths))

            elif p == "/api/pick-report-folder":
                if not (self._is_local_client() and _has_local_desktop()):
                    msg = ("目前服務運行於無桌面環境（如 NAS / Docker），請直接拖入資料夾或使用瀏覽器選擇資料夾"
                           if not _has_local_desktop()
                           else "內網遠端電腦請直接拖入資料夾或使用瀏覽器選擇資料夾")
                    self._send(api_err(msg, "ERR_FORBIDDEN"), 403); return
                req_host = (self.headers.get("Host") or "").strip().lower()
                if not self._allowed_origin() or not req_host or req_host != urlparse(req_origin).netloc.lower():
                    self._send(api_err("內網遠端電腦請直接拖入資料夾或使用瀏覽器選擇資料夾", "ERR_FORBIDDEN"), 403); return
                if not _picker_lock.acquire(blocking=False):
                    self._send(api_err("已有資料夾選擇視窗開啟"), 409); return
                try:
                    folder = _choose_report_folder()
                    result = _folder_listing(folder) if folder else {"ok": True, "cancelled": True}
                except (OSError, subprocess.SubprocessError):
                    result = api_err("無法開啟資料夾選擇視窗，請直接拖入資料夾")
                finally:
                    _picker_lock.release()
                self._send(result)


            elif p == "/api/upload-file":
                # base64 檔案上傳
                if not body or not body.get("name") or not (body.get("data") or body.get("folderKey")):
                    self._send(api_err("缺少 name 或 data", "ERR_BAD_REQUEST"), 400); return
                try:
                    raw = _upload_bytes(body)
                except Exception as e:
                    msg = (str(e) if isinstance(e, ValueError) else "無法讀取報表，請重新選取") if "folderKey" in body else "base64 解碼失敗"
                    self._send(api_err(msg, "ERR_BAD_REQUEST"), 400); return
                if len(raw) > MAX_UPLOAD:
                    self._send(api_err("檔案超過 20MB", "ERR_PAYLOAD_TOO_LARGE"), 413); return
                orig_name = body["name"]
                try:
                    fp = _safe_join(UPLOAD_DIR, orig_name)
                except ValueError as ve:
                    self._send(api_err(str(ve), "ERR_BAD_REQUEST"), 400); return
                safe = os.path.basename(fp)
                stem, ext = os.path.splitext(safe)
                # 2026-12-10：同名檔不可覆蓋；2026-12-11：內容完全相同則重用；加鎖防止併發撞檔。
                with _upload_lock:
                    if os.path.exists(fp):
                        try:
                            with open(fp, "rb") as f:
                                same = f.read() == raw
                        except OSError:
                            same = False
                        if same:
                            self._send({"ok": True, "name": safe,
                                        "orig": safe,
                                        "size": len(raw), "path": fp, "reused": True})
                            return
                    n = 1
                    while os.path.exists(fp):
                        safe = "%s__%d%s" % (stem, n, ext)
                        fp = _safe_join(UPLOAD_DIR, safe)
                        n += 1
                    with open(fp, "wb") as f:
                        f.write(raw)
                self._send({"ok": True, "name": safe,
                            "orig": os.path.basename(orig_name),
                            "size": len(raw), "path": fp})

            elif p == "/api/tax-review":
                self._send(_tax_review(body or {}))

            elif p == "/api/tax-upload":
                # 稅單上傳：落地獨立暫存子目錄 → tax_parse 解析 → 寫入 PostgreSQL → 公式自動檢核
                if not body or not body.get("name"):
                    self._send(api_err("缺少 name", "ERR_BAD_REQUEST"), 400); return
                orig_name = body["name"]
                if not _valid_upload_name(orig_name):
                    self._send(api_err("檔名含不安全字元", "ERR_BAD_REQUEST"), 400); return
                pdf_path = None
                if body.get("data") or body.get("folderKey"):
                    try:
                        raw = _upload_bytes(body)
                    except Exception as e:
                        msg = (str(e) if isinstance(e, ValueError) else "無法讀取報表，請重新選取") if "folderKey" in body else "base64 解碼失敗"
                        self._send(api_err(msg, "ERR_BAD_REQUEST"), 400); return
                    if len(raw) > MAX_UPLOAD:
                        self._send(api_err("檔案超過 20MB", "ERR_PAYLOAD_TOO_LARGE"), 413); return
                    udir = tempfile.mkdtemp(prefix="tax_", dir=UPLOAD_DIR)
                    pdf_path = _safe_join(udir, orig_name)
                    with open(pdf_path, "wb") as f:
                        f.write(raw)
                _cache_clear("tax", "taxstat")
                self._send(tax_create_record(orig_name, pdf_path))

            elif p == "/api/wallet-withdraw-convert":
                rids = (body or {}).get("record_ids") or []
                res = convert_wallet_to_withdraw(rids)
                self._send(res, 200 if res.get("ok") else 400)

            elif p == "/api/closing/lock":
                b = body or {}
                try:
                    res = DB.lock_month(_B(), b.get("ym"), locked_by=b.get("operator") or "管理者", note=b.get("note") or "")
                    self._send(res)
                except ValueError as e:
                    self._send(api_err(str(e), "ERR_BAD_REQUEST"), 400)

            elif p == "/api/closing/unlock":
                b = body or {}
                if not b.get("confirm"):
                    self._send(api_err("解鎖關帳月份需明確確認", "ERR_BAD_REQUEST"), 400)
                    return
                try:
                    res = DB.unlock_month(_B(), b.get("ym"), operator=b.get("operator") or "管理者", note=b.get("note") or "")
                    self._send(res)
                except ValueError as e:
                    self._send(api_err(str(e), "ERR_BAD_REQUEST"), 400)

            elif p == "/api/backup/run":
                b = body or {}
                res = BKP.run_backup(ledger=_B(), operator=b.get("operator") or "管理者")
                self._send(res, 200 if res.get("ok") else 409)

            elif p == "/api/backup/delete":
                b = body or {}
                res = BKP.delete_backup_file(b.get("file"), ledger=_B(), operator=b.get("operator") or "管理者")
                self._send(res, 200 if res.get("ok") else 400)

            elif p == "/api/rates/create":
                res = rate_create((body or {}).get("record") or body or {})
                self._send(res, 200 if res.get("ok") else 400)

            elif p == "/api/rates/update":
                b = body or {}
                res = rate_update(b.get("record_id") or "", b.get("record") or b)
                self._send(res, 200 if res.get("ok") else 400)

            elif p == "/api/rates/delete":
                res = rate_delete((body or {}).get("record_id") or "")
                self._send(res, 200 if res.get("ok") else 400)

            elif p == "/api/rates/spreads/create":
                b = body or {}
                rec = b.get("record") or b
                try:
                    res = DB.create_operator_spread(
                        _B(),
                        op_name=rec.get("op_name") or rec.get("op") or "",
                        effective_from=rec.get("effective_from") or "",
                        effective_to=rec.get("effective_to") or "",
                        spread=rec.get("spread", 0),
                        note=rec.get("note") or "",
                        operator=rec.get("operator") or "管理者",
                        auto_close_prev=bool(rec.get("auto_close_prev", True)),
                    )
                    _cache_clear("op_spreads", "rates", "batch", "expenses")
                    self._send(res)
                except ValueError as e:
                    self._send(api_err(str(e), "ERR_BAD_REQUEST"), 400)

            elif p == "/api/rates/spreads/update":
                b = body or {}
                rec = b.get("record") or b
                try:
                    res = DB.update_operator_spread(
                        _B(),
                        record_id=b.get("record_id") or rec.get("record_id") or "",
                        op_name=rec.get("op_name") or rec.get("op") or "",
                        effective_from=rec.get("effective_from") or "",
                        effective_to=rec.get("effective_to") or "",
                        spread=rec.get("spread", 0),
                        note=rec.get("note") or "",
                        operator=rec.get("operator") or "管理者",
                    )
                    _cache_clear("op_spreads", "rates", "batch", "expenses")
                    self._send(res)
                except ValueError as e:
                    self._send(api_err(str(e), "ERR_BAD_REQUEST"), 400)

            elif p == "/api/rates/spreads/delete":
                b = body or {}
                try:
                    res = DB.delete_operator_spread(
                        _B(),
                        record_id=b.get("record_id") or "",
                        operator=b.get("operator") or "管理者",
                    )
                    _cache_clear("op_spreads", "rates", "batch", "expenses")
                    self._send(res)
                except ValueError as e:
                    self._send(api_err(str(e), "ERR_BAD_REQUEST"), 400)

            elif p == "/api/rates/spreads/recalc-preview":
                b = body or {}
                res = recalc_expense_rates(
                    op=b.get("op") or "",
                    ym_from=b.get("ym_from") or "",
                    ym_to=b.get("ym_to") or "",
                    apply=False,
                    operator=b.get("operator") or "管理者",
                )
                self._send(res, 200 if res.get("ok") else 400)

            elif p == "/api/rates/spreads/recalc-apply":
                b = body or {}
                if not b.get("confirm"):
                    self._send(api_err("執行回溯修正需明確確認（confirm=true）", "ERR_BAD_REQUEST"), 400)
                    return
                res = recalc_expense_rates(
                    op=b.get("op") or "",
                    ym_from=b.get("ym_from") or "",
                    ym_to=b.get("ym_to") or "",
                    apply=True,
                    operator=b.get("operator") or "管理者",
                )
                self._send(res, 200 if res.get("ok") else 400)

            else:
                self._send(api_err("not found", "ERR_NOT_FOUND"), 404)
        except DB.MultipleLedgersError as e:
            self._send(api_err(str(e), "ERR_MULTIPLE_LEDGERS",
                               ledger_codes=e.ledger_codes, sources=e.codes_by_table), 409)
        except DB.MonthLockedError as e:
            self._send(api_err(str(e), "ERR_MONTH_LOCKED"), 423)
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            self._send(api_err(str(e), "ERR_INTERNAL"), 500)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    DB.get_pool()
    try:
        single_ledger = _B()
    except DB.MultipleLedgersError as e:
        print(f"[啟動中止] {e}", file=sys.stderr)
        sys.exit(2)
    lan_list = _lan_ips()
    print(f"蝦皮帳務工作台（PostgreSQL 單帳套版 {APP_VERSION}）啟動")
    print(f"  本機網址: http://127.0.0.1:{PORT}")
    if BIND_HOST in ("0.0.0.0", "::"):
        for ip in lan_list:
            print(f"  內網網址: http://{ip}:{PORT}")
    else:
        print(f"  監聽位址: http://{BIND_HOST}:{PORT}")
    print(f"  資料庫: PostgreSQL ({DB.pg_dsn().split('password=')[0].strip()})")
    print(f"  單一帳套識別: {single_ledger}")
    print(f"  檔案庫目錄: {DB.storage_root()}")
    srv = ThreadingHTTPServer((BIND_HOST, PORT), H)
    _HTTP_SRV = srv
    with srv:
        srv.serve_forever()
