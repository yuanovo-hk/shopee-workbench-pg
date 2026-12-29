# -*- coding: utf-8 -*-
"""收支管理業務層（營業項目、會計科目、收支流水帳、月度彙總與憑證附件）。"""
import base64
import datetime
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import quote

import pg_db as DB
from wb_core import (
    get_base as _B,
    api_err,
    _mime_of,
)
from wb_cache import (
    _cache_get,
    _cache_put,
    _cache_clear,
    _cache_version,
)

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})


def _att_url_cf(record_id, token, name="", download=False):
    u = f"/att?t=cf&r={quote(str(record_id or ''))}&f={quote(str(token or ''))}"
    if name:
        u += f"&n={quote(str(name))}"
    if download:
        u += "&dl=1"
    return u


def _enrich_attachment(record_id, att):
    if not isinstance(att, dict):
        return None
    tok = str(att.get("file_token") or "").strip()
    if not tok:
        return None
    name = str(att.get("name") or tok).strip()
    ext = os.path.splitext(name)[1].lower()
    mime = str(att.get("mime") or "").strip() or _mime_of(name)
    return {
        "name": name,
        "file_token": tok,
        "size": int(att.get("size") or 0),
        "mime": mime,
        "is_image": (ext in _IMAGE_EXTS) or mime.startswith("image/"),
        "uploaded_at": str(att.get("uploaded_at") or ""),
        "url": _att_url_cf(record_id, tok, name, download=False),
        "dl_url": _att_url_cf(record_id, tok, name, download=True),
    }


def _enrich_entry(item, proj_map):
    rid = item.get("record_id") or ""
    pcode = item.get("project_code") or ""
    pname = str(item.get("project_name") or "").strip() or proj_map.get(pcode, "")
    raw_atts = item.get("attachments") or []
    atts = []
    for a in raw_atts:
        ea = _enrich_attachment(rid, a)
        if ea:
            atts.append(ea)
    out = dict(item)
    out["project_name"] = pname
    out["project_label"] = f"{pcode}{pname}" if pname else pcode
    out["attachments"] = atts
    return out


def _norm_cf_date(raw):
    s = str(raw or "").strip()[:10].replace("/", "-")
    try:
        dt = datetime.datetime.strptime(s, "%Y-%m-%d")
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _parse_dec(raw, label="數值", allow_empty=False, max_places=2):
    if raw is None or str(raw).strip() == "":
        if allow_empty:
            return None
        raise ValueError(f"{label}不可為空")
    s = str(raw).replace(",", "").strip()
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"{label}必須為有效數字")
    if not d.is_finite():
        raise ValueError(f"{label}必須為有效數字")
    q = Decimal("1" if max_places <= 0 else f"0.{'0' * (max_places - 1)}1")
    return d.quantize(q, rounding=ROUND_HALF_UP)


def validate_cf_entry_payload(rec):
    """驗證並正規化收支流水帳寫入資料。"""
    if not isinstance(rec, dict):
        return None, "資料格式錯誤"

    dt = _norm_cf_date(rec.get("date") or rec.get("entry_date"))
    if not dt:
        return None, "日期必填且格式須為 YYYY-MM-DD"

    raw_ym_val = rec.get("ym") if ("ym" in rec and rec.get("ym") is not None) else rec.get("ym_key")
    raw_ym_str = str(raw_ym_val or "").strip()
    if not raw_ym_str:
        ym = dt.replace("-", "")[:6]
    else:
        m_ym = re.fullmatch(r"(20\d{2})[-/]?(0[1-9]|1[0-2])", raw_ym_str)
        if not m_ym:
            return None, "歸屬年月格式錯誤，請輸入有效的 YYYYMM 或 YYYY-MM（例：202611，留空則依日期推導）"
        ym = m_ym.group(1) + m_ym.group(2)

    project_code = str(rec.get("project_code") or "").strip().upper()[:10]
    subject_record_id = str(rec.get("subject_record_id") or "").strip()[:60]
    keep_subject_snapshot = (
        bool(rec["keep_subject_snapshot"])
        if ("keep_subject_snapshot" in rec and rec.get("keep_subject_snapshot") is not None)
        else None
    )
    subject_code = str(rec.get("subject_code") or "").strip().upper()
    if not subject_code:
        return None, "請選擇會計科目"

    txn_type = str(rec.get("txn_type") or "支出").strip()
    if txn_type not in DB.CF_TXN_TYPES:
        return None, f"收/支類型僅支援：{'、'.join(DB.CF_TXN_TYPES)}"

    voucher = re.sub(r"\s+", " ", str(rec.get("voucher") or "無")).strip()
    if not voucher or len(voucher) > 40:
        return None, "憑證類型不可為空且不可超過 40 字元"

    channel = re.sub(r"\s+", " ", str(rec.get("channel") or "零用金")).strip()
    if not channel or len(channel) > 40:
        return None, "金流方式不可為空且不可超過 40 字元"

    orig_cur = str(rec.get("orig_cur") or "").strip().upper()[:10]
    try:
        orig_amt = _parse_dec(rec.get("orig_amt"), label="原幣金額", allow_empty=True, max_places=2)
        fx_rate = _parse_dec(rec.get("fx_rate"), label="匯率", allow_empty=True, max_places=6)
    except ValueError as e:
        return None, str(e)

    amount_mode = str(rec.get("amount_mode") or "").strip().lower()
    if orig_amt is not None and orig_amt <= 0:
        return None, "原幣金額須大於 0"
    if fx_rate is not None and fx_rate <= 0:
        return None, "匯率須大於 0"
    if not orig_cur:
        if amount_mode == "auto_fx":
            return None, "外幣自動換算模式須選擇原幣幣別並填寫原幣金額與匯率"
        orig_amt = None
        fx_rate = None
    elif orig_amt is not None and fx_rate is None:
        return None, "填寫外幣原幣金額時，請一併填寫匯率"
    elif orig_amt is None and fx_rate is not None:
        return None, "填寫外幣匯率時，請一併填寫原幣金額"
    elif orig_amt is None and fx_rate is None:
        if amount_mode == "auto_fx":
            return None, "外幣自動換算模式須填寫原幣金額與匯率"
        orig_cur = ""

    raw_amount = rec.get("amount")
    has_fx_pair = bool(orig_cur) and (orig_amt is not None) and (fx_rate is not None)
    if has_fx_pair and (amount_mode == "auto_fx" or raw_amount is None or str(raw_amount).strip() == ""):
        amount = (orig_amt * fx_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        try:
            amount = _parse_dec(raw_amount, label="金額", allow_empty=False, max_places=2)
        except ValueError as e:
            return None, str(e)

    if amount <= 0:
        return None, "金額必須大於 0"

    summary = str(rec.get("summary") or "").strip()[:300]
    vendor = str(rec.get("vendor") or "").strip()[:100]
    payer = str(rec.get("payer") or "").strip()[:60]
    note = str(rec.get("note") or "").strip()[:500]
    client_request_id = str(rec.get("client_request_id") or "").strip()[:80]

    return {
        "ym_key": ym,
        "entry_date": dt,
        "project_code": project_code,
        "subject_record_id": subject_record_id,
        "keep_subject_snapshot": keep_subject_snapshot,
        "subject_code": subject_code,
        "summary": summary,
        "voucher": voucher,
        "txn_type": txn_type,
        "amount": amount,
        "amount_mode": "auto_fx" if (has_fx_pair and (amount_mode == "auto_fx" or raw_amount is None or str(raw_amount).strip() == "")) else "manual",
        "orig_cur": orig_cur,
        "orig_amt": orig_amt,
        "fx_rate": fx_rate,
        "channel": channel,
        "vendor": vendor,
        "payer": payer,
        "note": note,
        "client_request_id": client_request_id,
    }, None


def build_cashflow_summary(items, projects=None, subjects=None, ym=""):
    """依篩選年月（空白表示全部）計算付款方式總額、營業項目結餘、會計科目彙總與總計。"""
    target_ym = re.sub(r"[^0-9]", "", str(ym or ""))[:6]
    filtered = [it for it in (items or []) if not target_ym or it.get("ym") == target_ym]

    tot_income = Decimal("0.00")
    tot_expense = Decimal("0.00")
    inc_cnt = 0
    exp_cnt = 0

    ch_map = {
        ch: {"channel": ch, "income": Decimal("0.00"), "expense": Decimal("0.00"), "count": 0}
        for ch in DB.CF_CHANNELS
    }
    proj_meta = {}
    proj_order = {}
    for idx, p in enumerate(projects or []):
        c = p.get("code") or ""
        if c:
            proj_meta.setdefault(c, p.get("name") or "")
            proj_order.setdefault(c, (int(p.get("sort_order") or 100), idx, c))

    subj_order = {}
    for idx, s in enumerate(subjects or []):
        c = s.get("code") or ""
        pc = s.get("project_code") or ""
        nm = s.get("name") or ""
        if c:
            subj_order.setdefault((pc, c, nm), (int(s.get("sort_order") or 100), idx, c, pc, nm))

    proj_agg = {}
    subj_agg = {}

    for it in filtered:
        amt = Decimal(str(it.get("amount") or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        is_inc = it.get("txn_type") == "收入"
        if is_inc:
            tot_income += amt
            inc_cnt += 1
        else:
            tot_expense += amt
            exp_cnt += 1

        ch = it.get("channel") or "其他"
        if ch not in ch_map:
            ch_map[ch] = {"channel": ch, "income": Decimal("0.00"), "expense": Decimal("0.00"), "count": 0}
        ch_map[ch]["count"] += 1
        if is_inc:
            ch_map[ch]["income"] += amt
        else:
            ch_map[ch]["expense"] += amt

        pcode = it.get("project_code") or "未分類"
        pname = str(it.get("project_name") or "").strip() or proj_meta.get(pcode) or ""
        plabel = f"{pcode}{pname}" if pname else pcode
        pkey = (pcode, pname)
        if pkey not in proj_agg:
            proj_agg[pkey] = {
                "code": pcode,
                "name": pname,
                "label": plabel,
                "income": Decimal("0.00"),
                "expense": Decimal("0.00"),
                "count": 0,
            }
        proj_agg[pkey]["count"] += 1
        if is_inc:
            proj_agg[pkey]["income"] += amt
        else:
            proj_agg[pkey]["expense"] += amt

        scode = it.get("subject_code") or "未分類"
        sname = str(it.get("subject_name") or "").strip()
        skey = (pcode, pname, scode, sname)
        if skey not in subj_agg:
            subj_agg[skey] = {
                "code": scode,
                "name": sname,
                "label": f"{scode}{sname}",
                "project_code": pcode,
                "project_name": pname,
                "project_label": plabel,
                "subject_record_id": str(it.get("subject_record_id") or "").strip(),
                "income": Decimal("0.00"),
                "expense": Decimal("0.00"),
                "count": 0,
            }
        elif not subj_agg[skey]["subject_record_id"] and it.get("subject_record_id"):
            subj_agg[skey]["subject_record_id"] = str(it.get("subject_record_id") or "").strip()
        subj_agg[skey]["count"] += 1
        if is_inc:
            subj_agg[skey]["income"] += amt
        else:
            subj_agg[skey]["expense"] += amt

    channels_out = []
    for ch_obj in ch_map.values():
        inc_f = float(ch_obj["income"])
        exp_f = float(ch_obj["expense"])
        channels_out.append({
            "channel": ch_obj["channel"],
            "income": inc_f,
            "expense": exp_f,
            "net": round(inc_f - exp_f, 2),
            "count": ch_obj["count"],
        })

    projects_out = []
    for (pcode, pname), obj in sorted(
        proj_agg.items(),
        key=lambda kv: (proj_order.get(kv[0][0], (999999, 999999, kv[0][0])), kv[0][1]),
    ):
        inc_f = float(obj["income"])
        exp_f = float(obj["expense"])
        projects_out.append({
            "code": pcode,
            "name": obj["name"],
            "label": obj["label"],
            "income": inc_f,
            "expense": exp_f,
            "balance": round(inc_f - exp_f, 2),
            "count": obj["count"],
        })

    subjects_out = []
    for (pcode, pname, scode, sname), obj in sorted(
        subj_agg.items(),
        key=lambda kv: (subj_order.get((kv[0][0], kv[0][2], kv[0][3]), (999999, 999999, kv[0][2], kv[0][0], kv[0][3])), kv[0][1]),
    ):
        inc_f = float(obj["income"])
        exp_f = float(obj["expense"])
        subjects_out.append({
            "code": obj["code"],
            "name": obj["name"],
            "label": obj["label"],
            "project_code": obj["project_code"],
            "project_name": obj["project_name"],
            "project_label": obj["project_label"],
            "subject_record_id": obj["subject_record_id"],
            "income": inc_f,
            "expense": exp_f,
            "balance": round(inc_f - exp_f, 2),
            "count": obj["count"],
        })

    return {
        "ym": target_ym,
        "income_total": float(tot_income),
        "expense_total": float(tot_expense),
        "net_total": float(tot_income - tot_expense),
        "income_count": inc_cnt,
        "expense_count": exp_cnt,
        "total_count": inc_cnt + exp_cnt,
        "channels": channels_out,
        "projects": projects_out,
        "subjects": subjects_out,
    }


def fetch_cashflow(force=False):
    """讀取收支流水帳、營業項目、會計科目與即時彙總資訊。"""
    b = _B()
    ck = "cashflow"
    if not force:
        hit = _cache_get(ck)
        if hit:
            return hit
    epoch = _cache_version()

    def _safe_legacy_exp_count():
        fn = getattr(DB, "count_legacy_expenses", None)
        if not callable(fn):
            return 0
        try:
            return int(fn(b) or 0)
        except Exception:
            return 0

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_proj = ex.submit(DB.list_cf_projects, b, True)
        f_subj = ex.submit(DB.list_cf_subjects, b, True)
        f_ent = ex.submit(DB.list_cf_entries, b)
        f_opt = ex.submit(DB.list_cf_options, b, None, False)
        f_leg = ex.submit(_safe_legacy_exp_count)
        proj_all = (f_proj.result() or {}).get("items") or []
        subj_all = (f_subj.result() or {}).get("items") or []
        raw_items = f_ent.result() or []
        opts_grouped = (f_opt.result() or {}).get("options") or {"payer": [], "channel": [], "voucher": []}
        legacy_expense_count = f_leg.result()

    proj_map = {}
    for p in proj_all:
        proj_map.setdefault(p["code"], p["name"])

    items = [_enrich_entry(it, proj_map) for it in raw_items]
    active_projects = [p for p in proj_all if p.get("is_active")]
    active_subjects = [s for s in subj_all if s.get("is_active")]

    active_payers = [x["name"] for x in (opts_grouped.get("payer") or [])]
    active_channels = [x["name"] for x in (opts_grouped.get("channel") or [])] or list(DB.CF_CHANNELS)
    active_vouchers = [x["name"] for x in (opts_grouped.get("voucher") or [])] or list(DB.CF_VOUCHER_TYPES)

    all_payers = list(dict.fromkeys(active_payers + sorted({it["payer"] for it in items if it.get("payer")})))
    all_channels = list(dict.fromkeys(active_channels + sorted({it["channel"] for it in items if it.get("channel")})))
    all_vouchers = list(dict.fromkeys(active_vouchers + sorted({it["voucher"] for it in items if it.get("voucher")})))

    yms = sorted({it["ym"] for it in items if it.get("ym")}, reverse=True)
    vendors = sorted({it["vendor"] for it in items if it.get("vendor")})

    out = {
        "ok": True,
        "items": items,
        "projects": active_projects,
        "all_projects": proj_all,
        "subjects": active_subjects,
        "all_subjects": subj_all,
        "options": opts_grouped,
        "yms": yms,
        "vendors": vendors,
        "payers": active_payers,
        "all_payers": all_payers,
        "txn_types": list(DB.CF_TXN_TYPES),
        "vouchers": active_vouchers,
        "all_vouchers": all_vouchers,
        "channels": active_channels,
        "all_channels": all_channels,
        "legacy_expense_count": legacy_expense_count,
        "summary": build_cashflow_summary(items, active_projects, active_subjects),
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put(ck, out, expected_epoch=epoch)


def fetch_cf_meta(force=False):
    """讀取收支設定頁所需之營業項目、會計科目與記帳選項（支付人／金流／憑證）。"""
    b = _B()
    ck = "cashflow_meta"
    if not force:
        hit = _cache_get(ck)
        if hit:
            return hit
    epoch = _cache_version()
    with ThreadPoolExecutor(max_workers=3) as ex:
        f_proj = ex.submit(DB.list_cf_projects, b, True)
        f_subj = ex.submit(DB.list_cf_subjects, b, True)
        f_opt = ex.submit(DB.list_cf_options, b, None, False)
        all_projects = (f_proj.result() or {}).get("items") or []
        all_subjects = (f_subj.result() or {}).get("items") or []
        options = (f_opt.result() or {}).get("options") or {"payer": [], "channel": [], "voucher": []}
    projects = [p for p in all_projects if p.get("is_active", True)]
    subjects = [s for s in all_subjects if s.get("is_active", True)]
    out = {
        "ok": True,
        "projects": projects,
        "all_projects": all_projects,
        "subjects": subjects,
        "all_subjects": all_subjects,
        "options": options,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put(ck, out, expected_epoch=epoch)


def _clear_cf_cache():
    _cache_clear("cashflow", "cashflow_meta")


def cf_create_entry(rec):
    target_ledger = _B()
    data, err = validate_cf_entry_payload(rec)
    if err:
        return api_err(err, "ERR_BAD_REQUEST")
    try:
        item = DB.create_cf_entry(target_ledger, data)
    except DB.IdempotencyConflictError as e:
        return api_err(str(e), "ERR_IDEMPOTENCY_CONFLICT")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MonthLockedError as e:
        return api_err(str(e), "ERR_MONTH_LOCKED")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return {
        "ok": True,
        "record_id": item["record_id"],
        "item": item,
        "idempotent_replay": bool(item.get("idempotent_replay")),
    }


def cf_update_entry(record_id, rec):
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    target_ledger = _B()
    data, err = validate_cf_entry_payload(rec)
    if err:
        return api_err(err, "ERR_BAD_REQUEST")
    try:
        item = DB.update_cf_entry(target_ledger, record_id, data)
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
    _clear_cf_cache()
    return {"ok": True, "record_id": record_id, "item": item}


def cf_delete_entry(record_id):
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    target_ledger = _B()
    try:
        res = DB.delete_cf_entry(target_ledger, record_id)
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
    _clear_cf_cache()
    return res


def cf_upload_attachment(record_id, filename, data_b64, mime=""):
    if not record_id:
        return api_err("缺少 record_id", "ERR_BAD_REQUEST")
    if not filename or not isinstance(data_b64, str) or not data_b64.strip():
        return api_err("缺少檔名或圖片內容", "ERR_BAD_REQUEST")
    raw_b64 = data_b64.strip()
    if "," in raw_b64[:80] and raw_b64.lower().startswith("data:"):
        header, raw_b64 = raw_b64.split(",", 1)
        if not mime and ";" in header:
            mime = header[5:].split(";", 1)[0].strip()
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=False)
    except Exception:
        return api_err("Base64 檔案解碼失敗", "ERR_BAD_REQUEST")
    if not raw_bytes:
        return api_err("上傳檔案不可為空", "ERR_BAD_REQUEST")
    target_ledger = _B()
    try:
        res = DB.add_cf_attachment(target_ledger, record_id, filename, raw_bytes, mime=mime)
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
    _clear_cf_cache()
    att = _enrich_attachment(record_id, res.get("attachment"))
    atts = [x for x in (_enrich_attachment(record_id, a) for a in (res.get("attachments") or [])) if x]
    return {"ok": True, "record_id": record_id, "attachment": att, "attachments": atts}


def cf_delete_attachment(record_id, file_token):
    if not (record_id and file_token):
        return api_err("缺少 record_id 或 file_token", "ERR_BAD_REQUEST")
    target_ledger = _B()
    try:
        res = DB.delete_cf_attachment(target_ledger, record_id, file_token)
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
    _clear_cf_cache()
    atts = [x for x in (_enrich_attachment(record_id, a) for a in (res.get("attachments") or [])) if x]
    return {"ok": True, "record_id": record_id, "file_token": file_token, "attachments": atts}


def cf_create_project(body):
    target_ledger = _B()
    try:
        res = DB.create_cf_project(
            target_ledger,
            body.get("code"),
            body.get("name"),
            body.get("sort_order", 100),
        )
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_update_project(body):
    target_ledger = _B()
    try:
        res = DB.update_cf_project(
            target_ledger,
            body.get("record_id"),
            name=body.get("name") if "name" in body else None,
            sort_order=body.get("sort_order") if "sort_order" in body else None,
        )
    except LookupError as e:
        return api_err(str(e), "ERR_NOT_FOUND")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_delete_project(body):
    target_ledger = _B()
    try:
        res = DB.delete_cf_project(target_ledger, body.get("record_id"))
    except LookupError as e:
        return api_err(str(e), "ERR_NOT_FOUND")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_create_subject(body):
    target_ledger = _B()
    try:
        res = DB.create_cf_subject(
            target_ledger,
            body.get("code"),
            body.get("name"),
            body.get("project_code"),
            body.get("sort_order", 100),
            txn_scope=body.get("txn_scope", "both"),
        )
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_update_subject(body):
    target_ledger = _B()
    try:
        res = DB.update_cf_subject(
            target_ledger,
            body.get("record_id"),
            name=body.get("name") if "name" in body else None,
            project_code=body.get("project_code") if "project_code" in body else None,
            sort_order=body.get("sort_order") if "sort_order" in body else None,
            txn_scope=body.get("txn_scope") if "txn_scope" in body else None,
        )
    except LookupError as e:
        return api_err(str(e), "ERR_NOT_FOUND")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_delete_subject(body):
    target_ledger = _B()
    try:
        res = DB.delete_cf_subject(target_ledger, body.get("record_id"))
    except LookupError as e:
        return api_err(str(e), "ERR_NOT_FOUND")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_create_option(body):
    target_ledger = _B()
    try:
        res = DB.create_cf_option(
            target_ledger,
            body.get("opt_type"),
            body.get("name"),
            body.get("sort_order", 100),
        )
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_update_option(body):
    target_ledger = _B()
    try:
        res = DB.update_cf_option(
            target_ledger,
            body.get("record_id"),
            name=body.get("name") if "name" in body else None,
            sort_order=body.get("sort_order") if "sort_order" in body else None,
        )
    except LookupError as e:
        return api_err(str(e), "ERR_NOT_FOUND")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res


def cf_delete_option(body):
    target_ledger = _B()
    try:
        res = DB.delete_cf_option(target_ledger, body.get("record_id"))
    except LookupError as e:
        return api_err(str(e), "ERR_NOT_FOUND")
    except ValueError as e:
        return api_err(str(e), "ERR_BAD_REQUEST")
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return api_err(str(e)[:300], "ERR_INTERNAL")
    _clear_cf_cache()
    return res
