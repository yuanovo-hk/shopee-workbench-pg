# -*- coding: utf-8 -*-
"""工作台後端讀取、彙總與查詢服務（對帳單、維度表、批次提領、稅單、進帳／錢包）。"""
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import os
import re
import ssl
import time
from urllib.parse import urlencode
import urllib.request

from parse_utils import parse_num, roc_to_iso as _pu_roc_to_iso
import pg_db as DB
import v3_common as V
from wb_cache import _cache, _cache_clear, _cache_get, _cache_put, _cache_version
import wb_core as C
from wb_core import (
    PORT, TABLES, UPLOAD_DIR, WD_BANK_OPTS, _att_info, _att_url, _ymd,
)


def _B():
    return C.get_base()


def _T(key):
    return C.tbl(key)


# ---------- 對帳單與維度讀取 ----------
def _page_records(table, limit, offset):
    """取一頁記錄（單頁上限 200）。"""
    recs, ended, more = V.record_list(_B(), _T(table), limit, offset)
    return recs, bool(more)


def _shop_map():
    """賣場帳號 → record_id。用快取，免得每翻一頁都重讀賣場表。"""
    b = _B()
    c = _cache_get("shop_map")
    if c is not None:
        return c
    m = {V.s(r.get("賣場帳號")): r["record_id"] for r in V.all_records(b, _T("T_SHOP"))}
    return _cache_put("shop_map", m)


def fetch_settlements(force=False, limit=200, offset=0, dlimit=200, doffset=0):
    """對帳單彙總＋明細，兩張表各自分頁。"""
    b = _B()
    key = f"settlements:{limit}:{offset}:{dlimit}:{doffset}"
    cached = _cache_get(key, force,
                        loader=lambda: fetch_settlements(True, limit, offset, dlimit, doffset))
    if cached is not None:
        return cached

    t_stl = _T("T_STL")
    t_std = _T("T_STD")
    shop_map = _shop_map()
    with ThreadPoolExecutor(4) as ex:
        f_sum = ex.submit(DB.record_list, b, t_stl, limit, offset)
        f_det = ex.submit(DB.record_list, b, t_std, dlimit, doffset)
        f_cnt = ex.submit(DB.settlement_detail_counts, b)
        f_stat = ex.submit(DB.settlement_stats, b)
        sum_recs, _, sum_more = f_sum.result()
        det_recs, _, det_more = f_det.result()
        sum_more = bool(sum_more)
        det_more = bool(det_more)
        det_counts = f_cnt.result()
        stats = f_stat.result()

    stl_atts = [_att_info(r.get("對帳單PDF")) for r in sum_recs]
    att_tokens = [a["token"] for a in stl_atts if a and a.get("token")]
    att_paths = DB.get_attachment_paths_batch(att_tokens, b) if att_tokens else {}

    summary = []
    for r, a in zip(sum_recs, stl_atts):
        d = {k: V.s(r.get(k)) for k in [
            "報表識別號", "賣場帳號", "會員編號", "銷帳序號", "對帳區間", "發票收件截止日",
            "來源檔案", "買家支付商品金額A", "買家支付運費金額B", "買家退款金額C",
            "賣場優惠券D", "非當月個案調整E", "服務費總金額", "合計總金額",
            "銷售金額未稅", "營業稅", "應開立發票金額", "發票筆數",
            "檢核1_合計", "檢核2_應開", "檢核3_未稅營業稅", "檢核4_營業稅率", "檢核結果"]}
        d["_rid"] = r["record_id"]
        d["_att"] = a["name"] if a else ""
        d["_att_url"] = _att_url(t_stl, r["record_id"], a["token"] if a else "",
                                 a["name"] if a else "")
        d["_att_local"] = bool(a and a["token"] in att_paths)
        if not d.get("報表識別號"):
            d["報表識別號"] = (f"STL-{d.get('賣場帳號','')}-{d.get('銷帳序號','')}"
                              .replace("--", "-"))
        sid = (V.record_ids(r.get("所屬賣場")) or [""])[0]
        d["_shop"] = sid or shop_map.get(d.get("賣場帳號"), "")
        d["_detail_n"] = det_counts.get(r["record_id"], 0)
        summary.append(d)

    detail = []
    for r in det_recs:
        d = {k: V.s(r.get(k)) for k in [
            "訂單編號", "蝦皮帳號", "對帳月份", "銷帳序號", "類型",
            "買家支付商品金額", "買家支付運費金額", "買家退款金額", "賣場優惠券", "來源檔案"]}
        if not d["買家支付運費金額"]:
            d["買家支付運費金額"] = V.s(r.get("买家支付運費金額"))
        if not d["買家退款金額"]:
            d["買家退款金額"] = V.s(r.get("买家退款金額"))
        d["_rid"] = r["record_id"]
        d["_parent"] = (V.record_ids(r.get("對帳單彙總")) or [""])[0]
        detail.append(d)

    out = {"ok": True, "summary": summary, "detail": detail,
           "stats": stats,
           "offset": offset, "limit": limit, "has_more": sum_more, "count": len(summary),
           "detail_offset": doffset, "detail_limit": dlimit,
           "detail_has_more": det_more, "detail_count": len(detail),
           "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
           "source": "PostgreSQL (local)"}
    return _cache_put(key, out)


def fetch_tables():
    ts = V.table_list(_B())
    return {"ok": True, "tables": [
        {"name": t["name"], "id": t["id"], "count": t.get("records_count", 0)}
        for t in ts]}


def fetch_dimensions(force=False):
    """四張維度表的資料，組裝成前端需要的結構（含關聯解析）。"""
    b = _B()
    cached = _cache_get("dimensions", force, loader=lambda: fetch_dimensions(True))
    if cached is not None and "shop" in cached:
        return cached
    t_shop = _T("T_SHOP")
    t_comp = _T("company")
    t_pers = _T("person")
    t_bank = _T("bank")
    t_phon = _T("phone")
    with ThreadPoolExecutor(max_workers=5) as ex:
        f_shop = ex.submit(V.all_records, b, t_shop, 200, 100000, 1)
        f_comp = ex.submit(V.all_records, b, t_comp, 200, 100000, 1)
        f_pers = ex.submit(V.all_records, b, t_pers, 200, 100000, 1)
        f_bank = ex.submit(V.all_records, b, t_bank, 200, 100000, 1)
        f_phon = ex.submit(V.all_records, b, t_phon, 200, 100000, 1)
        shop_recs = f_shop.result()
        comp_recs = f_comp.result()
        pers_recs = f_pers.result()
        bank_recs = f_bank.result()
        phon_recs = f_phon.result()

    shop_rid2acct = {}
    shop_rid2label = {}
    for r in shop_recs:
        rid = r["record_id"]
        acct = V.s(r.get("賣場帳號"))
        shop_rid2acct[rid] = acct
        no = V.s(r.get("蝦皮賣場編號"))
        shop_rid2label[rid] = f"{acct} {no}".strip()

    bank_rid2obj = {}
    comp_banks = {}
    for r in bank_recs:
        full = V.s(r.get("銀行全稱"))
        m = re.search(r"-(\d{3})-", full)
        comp_rids = V.record_ids(r.get("所屬公司")) or []
        obj = {
            "id": V.s(r.get("編號")),
            "bank": V.s(r.get("銀行名稱")),
            "full": full,
            "code": V.s(r.get("銀行代號")) or (m.group(1) if m else ""),
            "acct": V.s(r.get("銀行帳號")),
            "holder": V.s(r.get("銀行戶名")),
            "type": V.s(r.get("類別")),
            "tax": V.s(r.get("身份證字號/統一編號")),
            "comp_rid": comp_rids[0] if comp_rids else "",
        }
        bank_rid2obj[r["record_id"]] = obj
        for cid in comp_rids:
            comp_banks.setdefault(cid, []).append(obj)

    phone_rid2obj = {}
    comp_phones = {}
    for r in phon_recs:
        comp_rids = V.record_ids(r.get("所屬公司")) or []
        obj = {
            "num": V.s(r.get("電話號碼")),
            "name": V.s(r.get("姓名")),
            "owner": V.s(r.get("門號者")),
            "tel": V.s(r.get("電信公司")),
            "stat": V.s(r.get("狀態")),
            "type": V.s(r.get("門號類型")),
            "mode": V.s(r.get("使用型態")),
            "fee": V.s(r.get("金額(月租or儲值)")),
            "start_date": _ymd(r.get("儲值/月租起始日")),
            "next_date": _ymd(r.get("下次儲值/續約日")),
            "comp_rid": comp_rids[0] if comp_rids else "",
        }
        phone_rid2obj[r["record_id"]] = obj
        for cid in comp_rids:
            comp_phones.setdefault(cid, []).append(obj)

    # 依「05 賣場」正向關聯動態建立各維度的反向賣場清單，編輯賣場時自動雙向同步
    comp_shops, op_shops, sales_shops, bank_shops, phone_shops = {}, {}, {}, {}, {}
    for r in shop_recs:
        acct = V.s(r.get("賣場帳號"))
        if not acct:
            continue
        for cid in (V.record_ids(r.get("關聯：公司")) or []):
            comp_shops.setdefault(cid, []).append(acct)
        for pid in (V.record_ids(r.get("關聯：營運商")) or []):
            op_shops.setdefault(pid, []).append(acct)
        for pid in (V.record_ids(r.get("關聯：業務")) or []):
            sales_shops.setdefault(pid, []).append(acct)
        for bid in (V.record_ids(r.get("關聯：銀行帳戶")) or []):
            bank_shops.setdefault(bid, []).append(acct)
        for phid in (V.record_ids(r.get("關聯：門號")) or []):
            phone_shops.setdefault(phid, []).append(acct)

    company_rid2label = {}
    company = []
    for r in comp_recs:
        rid = r["record_id"]
        cid = V.s(r.get("公司編號"))
        nm = V.s(r.get("名稱：公司／自然人"))
        company_rid2label[rid] = f"{cid} {nm}".strip()
        company.append({
            "id": cid, "name": nm,
            "type": V.s(r.get("公司類別")),
            "tax": V.s(r.get("統一編號／身分證字號")),
            "boss": V.s(r.get("負責人")),
            "biz": V.s(r.get("營運項目")),
            "stat": V.s(r.get("最新狀態")),
            "note": V.s(r.get("備註")),
            "en": V.s(r.get("公司英文名字")),
            "tel": V.s(r.get("登記電話")) or V.s(r.get("連絡電話")),
            "addr": V.s(r.get("登記地址")),
            "reg": V.s(r.get("稅籍編號")),
            "shops": comp_shops.get(rid, []),
            "banks": comp_banks.get(rid, []),
            "phones": comp_phones.get(rid, []),
            "_rid": rid,
        })

    person = []
    for r in pers_recs:
        rid = r["record_id"]
        person.append({
            "id": V.s(r.get("編號")),
            "name": V.s(r.get("名稱")),
            "role": V.s(r.get("角色")),
            "stat": V.s(r.get("合作狀態")),
            "biz": V.s(r.get("營運項目")),
            "tel": V.s(r.get("聯絡電話")),
            "wallet": V.s(r.get("錢包結算方式")),
            "note": V.s(r.get("備註")),
            "shopsOp": op_shops.get(rid, []),
            "shopsSales": sales_shops.get(rid, []),
            "_rid": rid,
        })

    bank = []
    for r in bank_recs:
        rid = r["record_id"]
        d = dict(bank_rid2obj[rid])
        d["shops"] = bank_shops.get(rid, [])
        d["comp"] = " ".join(company_rid2label[i]
                             for i in (V.record_ids(r.get("所屬公司")) or [])
                             if company_rid2label.get(i))
        d["biz"] = V.s(r.get("營運項目"))
        d["_rid"] = rid
        bank.append(d)

    phone = []
    for r in phon_recs:
        rid = r["record_id"]
        d = dict(phone_rid2obj[rid])
        d["shops"] = phone_shops.get(rid, [])
        d["comp"] = " ".join(company_rid2label[i]
                             for i in (V.record_ids(r.get("所屬公司")) or [])
                             if company_rid2label.get(i))
        d["platform"] = V.s(r.get("使用平台"))
        d["note"] = V.s(r.get("備註"))
        d["_rid"] = rid
        phone.append(d)

    person_rid2name = {r["record_id"]: V.s(r.get("名稱")) for r in pers_recs}
    company_rid2name = {r["record_id"]: V.s(r.get("名稱：公司／自然人")) for r in comp_recs}

    def _names(v, table):
        return [table[i] for i in (V.record_ids(v) or []) if table.get(i)]

    def _open_num(v):
        x = V.cell(v)
        if x in (None, ""):
            return 0.0
        try:
            return round(float(x), 2)
        except Exception:
            return 0.0

    shop = []
    for r in shop_recs:
        comp_rids = V.record_ids(r.get("關聯：公司")) or []
        op_rids = V.record_ids(r.get("關聯：營運商")) or []
        sales_rids = V.record_ids(r.get("關聯：業務")) or []
        bank_rids = V.record_ids(r.get("關聯：銀行帳戶")) or []
        phone_rids = V.record_ids(r.get("關聯：門號")) or []
        comp = _names(comp_rids, company_rid2name)
        op = _names(op_rids, person_rid2name)
        sales = _names(sales_rids, person_rid2name)
        banks = [bank_rid2obj[i]["bank"] for i in bank_rids if bank_rid2obj.get(i)]
        first_bank = next((bank_rid2obj[i] for i in bank_rids if bank_rid2obj.get(i)), None)
        phones = [phone_rid2obj[i]["num"] for i in phone_rids if phone_rid2obj.get(i)]
        miss = [n for n, vv in (("公司", comp), ("營運商", op), ("業務", sales),
                                ("銀行帳戶", banks), ("門號", phones)) if not vv]
        open_ym = re.sub(r"[^0-9]", "", V.s(r.get("期初基準年月")))[:6]
        open_bal = _open_num(r.get("期初餘額"))
        shop.append({
            "acct": V.s(r.get("賣場帳號")),
            "no": V.s(r.get("蝦皮賣場編號")),
            "name": V.s(r.get("賣場名稱")),
            "stat": V.s(r.get("賣場最新狀態")),
            "acct_type": V.s(r.get("進帳彙總類型")),
            "comp": "、".join(comp),
            "op": "、".join(op),
            "sales": "、".join(sales),
            "bank": "、".join(banks),
            "bank_acct": first_bank["acct"] if first_bank else "",
            "bank_holder": first_bank["holder"] if first_bank else "",
            "phone": "、".join(phones),
            "comp_rid": comp_rids[0] if comp_rids else "",
            "op_rid": op_rids[0] if op_rids else "",
            "sales_rid": sales_rids[0] if sales_rids else "",
            "bank_rid": bank_rids[0] if bank_rids else "",
            "phone_rid": phone_rids[0] if phone_rids else "",
            "open_ym": open_ym,
            "open_bal": open_bal,
            "dim": "全" if not miss else "缺" + "、".join(miss),
            "full": not miss,
            "_rid": r["record_id"],
        })
    out = {"ok": True, "company": company, "person": person,
           "bank": bank, "phone": phone, "shop": shop,
           "shop_count": len(shop_rid2acct),
           "label": {"company": "公司", "person": "人", "bank": "銀行帳戶",
                     "phone": "門號", "shop": "賣場"},
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    for key in TABLES:
        out[key + "_label"] = out["label"][key]
    return _cache_put("dimensions", out)


def compute_opening_balances(shops, tds, wds, target_ym="", exclude_wd_rid=""):
    """計算各賣場於指定年月（或跨年至年底）的期初結轉餘額。

    符號規則（人類直覺正負）：
      - 05 賣場.期初餘額：正數 = 上期結轉未提領（可提領餘額），負數 = 上期超領預支。
      - target_ym == ""（全部年月）：直接回傳各賣場設定的期初餘額。
      - target_ym == "YYYYMM"：
          若賣場設了 期初基準年月 (open_ym) 且 target_ym < open_ym → 回傳 0（不倒推）。
          否則：opening = open_base + Σ_{m in [open_ym, target_ym)} (-wlt_m - wd_m)
            （其中 wlt_m 為 Transaction Detail.金額加總，負值表入款，故 -wlt_m 為正入款）。
      - target_ym == "999999"：彙總整個 Base（m >= open_ym）得出年底期末結轉餘額，供 rollover_year.py 使用。
    """
    target_ym = re.sub(r"[^0-9]", "", str(target_ym or ""))[:6]

    def _fnum(v):
        x = V.cell(v)
        if x in (None, ""):
            return 0.0
        try:
            return float(x)
        except Exception:
            return 0.0

    shop_cfg = {}
    for r in (shops or []):
        a = V.s(r.get("賣場帳號"))
        if not a:
            continue
        oy = re.sub(r"[^0-9]", "", V.s(r.get("期初基準年月")))[:6]
        ob = round(_fnum(r.get("期初餘額")), 2)
        shop_cfg[a] = (oy, ob)

    wlt_ym = {}
    acct_months = {}
    for r in (tds or []):
        a = V.s(r.get("賣家帳號"))
        m = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        if not (a and len(m) == 6):
            continue
        wlt_ym[(a, m)] = wlt_ym.get((a, m), 0.0) + _fnum(r.get("金額"))
        acct_months.setdefault(a, set()).add(m)

    wd_ym = {}
    for r in (wds or []):
        if exclude_wd_rid and r.get("record_id") == exclude_wd_rid:
            continue
        a = V.s(r.get("賣場帳號"))
        m = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        if not (a and len(m) == 6):
            continue
        wd_ym[(a, m)] = wd_ym.get((a, m), 0.0) + _fnum(r.get("提款金額")) + _fnum(r.get("手續費"))
        acct_months.setdefault(a, set()).add(m)

    all_accts = set(shop_cfg.keys()) | set(acct_months.keys())
    out = {}
    for a in all_accts:
        open_ym, open_base = shop_cfg.get(a, ("", 0.0))
        if not target_ym:
            out[a] = {"opening": round(open_base, 2), "open_ym": open_ym,
                      "open_base": open_base, "rolled_months": 0}
            continue
        if open_ym and target_ym < open_ym:
            out[a] = {"opening": 0.0, "open_ym": open_ym,
                      "open_base": open_base, "rolled_months": 0}
            continue
        bal = open_base
        rolled = 0
        for m in sorted(acct_months.get(a, ())):
            if open_ym and m < open_ym:
                continue
            if m >= target_ym:
                continue
            m_in = -wlt_ym.get((a, m), 0.0)
            m_wd = wd_ym.get((a, m), 0.0)
            bal += (m_in - m_wd)
            rolled += 1
        out[a] = {"opening": round(bal, 2), "open_ym": open_ym,
                  "open_base": open_base, "rolled_months": rolled}
    return out


def fetch_withdraw_detail(force=False):
    """提領明細清單（對應「16 提領明細」表，供新增提領頁檢視與增刪改）。"""
    b = _B()
    cached = _cache_get("withdraw", force, loader=lambda: fetch_withdraw_detail(True))
    if cached is not None:
        return cached
    try:
        recs = V.all_records(b, _T("T_WD"), 200, 100000, 1)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    def _num(v):
        x = V.cell(v)
        if x in (None, ""):
            return 0.0
        try:
            return float(x)
        except Exception:
            return 0.0

    items = []
    max_no = 0
    for r in recs:
        wd_id = V.s(r.get("提領識別碼"))
        m = re.match(r"^WD-(\d+)$", wd_id)
        if m:
            max_no = max(max_no, int(m.group(1)))
        items.append({
            "_rid": r["record_id"],
            "id": wd_id,
            "acct": V.s(r.get("賣場帳號")),
            "date": _ymd(r.get("提款日期")),
            "ym": V.s(r.get("結算年月KEY")),
            "batch": V.s(r.get("批次選擇")),
            "amt": _num(r.get("提款金額")),
            "fee": _num(r.get("手續費")),
            "bank": V.s(r.get("銀行名稱")),
            "holder": V.s(r.get("銀行戶名")),
            "bank_acct": V.s(r.get("銀行帳號")),
            "op": V.s(r.get("營運商")),
            "shop_rid": (V.record_ids(r.get("關聯：賣場")) or [""])[0],
        })

    items.sort(key=lambda x: (x["date"], x["ym"], x["id"]), reverse=True)
    yms = sorted({x["ym"] for x in items if x["ym"]}, reverse=True)
    raw_batches = {x["batch"] for x in items if x["batch"]} | {"第一批", "第二批", "第三批"}
    batches = sorted(raw_batches, key=_batch_sort_key)
    ops = sorted({x["op"] for x in items if x["op"]})
    banks = list(WD_BANK_OPTS)
    for b in sorted({x["bank"] for x in items if x["bank"]}):
        if b not in banks:
            banks.append(b)

    out = {
        "ok": True,
        "items": items,
        "count": len(items),
        "yms": yms,
        "batches": batches,
        "ops": ops,
        "banks": banks,
        "max_no": max_no,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put("withdraw", out)


def fetch_withdraw_avail(acct="", ym="", exclude_rid="", force=False):
    """查詢單一賣場在指定年月各批次的錢包入款、已提領（含手續費）與剩餘可提領金額。"""
    acct = (acct or "").strip()
    ym = (ym or "").strip()
    exclude_rid = (exclude_rid or "").strip()
    if not acct:
        return {"ok": True, "acct": "", "ym": ym, "avail_yms": [], "batch_order": [],
                "batches": {}, "opening": 0.0, "open_ym": "", "open_base": 0.0, "rolled_months": 0,
                "total_in": 0.0, "total_wd": 0.0, "total_avail": 0.0, "total_remain": 0.0}

    raw = _batch_raw(force)
    shops = raw["shops"]
    tds = raw["tds"]
    trs = raw["trs"]
    wds = raw["wds"]

    def _ym(r):
        return V.s(r.get("結算年月KEY"))

    avail_yms = sorted(
        {_ym(r) for r in tds if _ym(r) and V.s(r.get("賣家帳號")) == acct}
        | {_ym(r) for r in trs if _ym(r) and V.s(r.get("賣家帳號")) == acct},
        reverse=True,
    )
    target_ym = ym or (avail_yms[0] if avail_yms else "")

    ob_info = compute_opening_balances(
        shops, tds, wds, target_ym=target_ym, exclude_wd_rid=exclude_rid
    ).get(acct) or {"opening": 0.0, "open_ym": "", "open_base": 0.0, "rolled_months": 0}
    opening = float(ob_info["opening"])

    tr_batch = {}
    batch_names = set()
    for r in trs:
        if V.s(r.get("賣家帳號")) != acct:
            continue
        if target_ym and _ym(r) != target_ym:
            continue
        b = V.s(r.get("批次"))
        tr_batch[r["record_id"]] = b
        if b:
            batch_names.add(b)

    wlt_by_b = {}
    for r in tds:
        if V.s(r.get("賣家帳號")) != acct:
            continue
        if target_ym and _ym(r) != target_ym:
            continue
        try:
            amt = float(r.get("金額") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        rid = (V.record_ids(r.get("關聯：Transaction Report")) or [None])[0]
        b = tr_batch.get(rid) or V.s(r.get("批次")) or "未分批"
        wlt_by_b[b] = wlt_by_b.get(b, 0.0) + amt
        batch_names.add(b)

    wd_by_b = {}
    for r in wds:
        if exclude_rid and r.get("record_id") == exclude_rid:
            continue
        if V.s(r.get("賣場帳號")) != acct:
            continue
        if target_ym and _ym(r) != target_ym:
            continue
        b = V.s(r.get("批次選擇")) or "未分批"
        try:
            amt = float(r.get("提款金額") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        try:
            fee = float(r.get("手續費") or 0)
        except (TypeError, ValueError):
            fee = 0.0
        wd_by_b[b] = wd_by_b.get(b, 0.0) + amt + fee
        batch_names.add(b)

    batch_order = sorted(batch_names, key=_batch_sort_key)
    batches = {}
    total_wlt = 0.0
    total_wd = 0.0
    for b in batch_order:
        wlt = round(wlt_by_b.get(b, 0.0), 2)
        in_amt = round(max(0.0, -wlt), 2)
        wd = round(wd_by_b.get(b, 0.0), 2)
        avail = round(max(0.0, in_amt - wd), 2)
        remain = round(wlt + wd, 2)
        batches[b] = {"wlt": wlt, "in": in_amt, "wd": wd, "avail": avail, "remain": remain}
        total_wlt += wlt
        total_wd += wd

    total_in = round(max(0.0, -total_wlt), 2)
    total_wd = round(total_wd, 2)
    total_avail = round(max(0.0, opening + total_in - total_wd), 2)
    total_remain = round(total_wlt + total_wd - opening, 2)
    return {
        "ok": True,
        "acct": acct,
        "ym": target_ym,
        "avail_yms": avail_yms,
        "batch_order": batch_order,
        "batches": batches,
        "opening": opening,
        "open_ym": ob_info["open_ym"],
        "open_base": ob_info["open_base"],
        "rolled_months": ob_info["rolled_months"],
        "total_in": total_in,
        "total_wd": total_wd,
        "total_avail": total_avail,
        "total_remain": total_remain,
    }


# ---------- 批次提領 ----------
BATCH_TAX_RATE = 0.08
BATCH_TURNOVER_FIELD = {1: "營業額總計", 3: "全部入帳金額"}
BATCH_TYPE_CODE = {"個人": 1, "公司": 3}

_CN_DIG = {c: i for i, c in enumerate("零一二三四五六七八九")}


def _cn_int(s):
    """中文數字 → int（十/十一/二十/二十一…）；解析失敗回 None"""
    s = (s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in _CN_DIG:
            cur = _CN_DIG[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        else:
            return None
    return total + cur


def _batch_sort_key(b):
    """整月排最前，第N批依數字排序，其餘放後面。"""
    if b == "整月":
        return (0, 0, b)
    m = re.match(r"^第(.+)批$", b or "")
    if m:
        n = _cn_int(m.group(1))
        if n is not None:
            return (1, n, b)
    return (2, 0, b or "")


def _batch_rate(ym, rates):
    """從匯率參數表找指定年月的匯率值（跳過 0 值），無精確相符則取最新非 0 筆。"""
    matched, cands = [], []
    ym_norm = (ym or "").replace("-", "").replace("/", "")
    for r in rates:
        rm = (V.s(r.get("結算年月KEY")) or V.s(r.get("年月"))
              or V.s(r.get("月份")) or V.s(r.get("日期")))
        fv = (V.s(r.get("實際結算匯率")) or V.s(r.get("定期報表匯率")) or V.s(r.get("匯率"))
              or V.s(r.get("數值")))
        if not fv:
            continue
        try:
            if float(fv) <= 0:
                continue
        except ValueError:
            continue
        try:
            no = int(V.s(r.get("記錄號碼")) or 0)
        except ValueError:
            no = 0
        cands.append((no, fv))
        if ym_norm and ym_norm in rm.replace("-", "").replace("/", ""):
            matched.append((no, fv))
    if matched:
        return max(matched)[1]
    return max(cands)[1] if cands else None


def _batch_raw(force=False):
    """快取批次提領計算所需的 8 張原始底表（含營運商匯差），切換年月／營運商／結算篩選時於記憶體重算。"""
    b = _B()
    cached = _cache_get("batch:raw", force)
    if cached is not None:
        return cached
    t_pers = _T("person")
    t_shop = _T("T_SHOP")
    t_incsum = _T("T_INCSUM")
    t_td = _T("T_TD")
    t_tr = _T("T_TR")
    t_rate = _T("T_RATE")
    t_wd = _T("T_WD")
    with ThreadPoolExecutor(max_workers=8) as ex:
        f_pers = ex.submit(V.all_records, b, t_pers, 200, 100000, 1)
        f_shop = ex.submit(V.all_records, b, t_shop, 200, 100000, 1)
        f_sum = ex.submit(V.all_records, b, t_incsum, 200, 100000, 1)
        f_td = ex.submit(V.all_records, b, t_td, 200, 100000, 1)
        f_tr = ex.submit(V.all_records, b, t_tr, 200, 100000, 1)
        f_rate = ex.submit(V.all_records, b, t_rate, 200, 100000, 1)
        f_wd = ex.submit(V.all_records, b, t_wd, 200, 100000, 1)
        f_spr = ex.submit(DB.list_operator_spreads, b)
        raw = {
            "pers": f_pers.result(),
            "shops": f_shop.result(),
            "sums": f_sum.result(),
            "tds": f_td.result(),
            "trs": f_tr.result(),
            "rates": f_rate.result(),
            "wds": f_wd.result(),
            "spreads": f_spr.result(),
        }
    return _cache_put("batch:raw", raw)


def fetch_batch_withdraw(ym="", op="", settle="", force=False):
    """批次提領彙總（對應 Excel「匯總表」上半部主表）。"""
    _B()
    key = "batch:%s|%s|%s" % (ym or "all", op, settle)
    cached = _cache_get(key, force)
    # 舊版混合戶別快取沒有分項金額，須從進帳報表重算。
    if cached is not None and not any(
        r.get("mixed_type") and "turnover_by_type" not in r for r in cached.get("rows", ())
    ):
        return cached

    raw = _batch_raw(force)
    pers = raw["pers"]
    shops = raw["shops"]
    sums = raw["sums"]
    tds = raw["tds"]
    trs = raw["trs"]
    rates = raw["rates"]
    wds = raw["wds"]
    spreads = raw.get("spreads") or []

    def _ym(r):
        return V.s(r.get("結算年月KEY"))

    pers_rid2name = {}
    operators = []
    for r in pers:
        nm = V.s(r.get("名稱"))
        if not nm:
            continue
        pers_rid2name[r["record_id"]] = nm
        if V.s(r.get("角色")) != "營運商":
            continue
        operators.append({"name": nm,
                          "settle": V.s(r.get("錢包結算方式")) or "未設定",
                          "rid": r["record_id"]})

    shop_bank = {}
    shop_rid = {}
    shop_acct2op = {}
    for r in shops:
        a = V.s(r.get("賣場帳號"))
        if not a:
            continue
        shop_bank[a] = V.s(r.get("銀行全稱"))
        shop_rid[a] = r["record_id"]
        ops = [pers_rid2name[i] for i in (V.record_ids(r.get("關聯：營運商")) or [])
               if pers_rid2name.get(i)]
        shop_acct2op[a] = ops

    op2accts = {}
    for a, ops in shop_acct2op.items():
        for nm in ops:
            op2accts.setdefault(nm, set()).add(a)
    for o in operators:
        o["accts"] = sorted(op2accts.get(o["name"], ()))
        o["n_shops"] = len(o["accts"])
    operators.sort(key=lambda x: x["name"])

    settles = sorted({o["settle"] for o in operators})
    if settle:
        operators = [o for o in operators if o["settle"] == settle]

    op_names = {o["name"] for o in operators}
    if op and op not in op_names:
        return {"ok": False, "error": "營運商「%s」不在清單中" % op}

    sel_accts = None
    if op:
        sel_accts = set(op2accts.get(op, ()))
    elif settle:
        sel_accts = set()
        for o in operators:
            sel_accts |= set(o["accts"])

    def _in_scope(r, field):
        return sel_accts is None or V.s(r.get(field)) in sel_accts

    yms = sorted({_ym(r) for r in sums if _ym(r) and _in_scope(r, "賣場帳號")} |
                 {_ym(r) for r in tds if _ym(r) and _in_scope(r, "賣家帳號")} |
                 {_ym(r) for r in trs if _ym(r) and _in_scope(r, "賣家帳號")} |
                 {_ym(r) for r in wds if _ym(r) and _in_scope(r, "賣場帳號")},
                 reverse=True)

    ob_map = compute_opening_balances(shops, raw["tds"], raw["wds"], target_ym=ym)

    if ym:
        sums = [r for r in sums if _ym(r) == ym]
        tds = [r for r in tds if _ym(r) == ym]
        trs = [r for r in trs if _ym(r) == ym]
        wds = [r for r in wds if _ym(r) == ym]

    shop_type = {}
    for r in shops:
        a = V.s(r.get("賣場帳號"))
        if a:
            shop_type[a] = V.s(r.get("進帳彙總類型"))

    inc = {}
    for r in sums:
        a = V.s(r.get("賣場帳號"))
        if not a:
            continue
        atype = V.s(r.get("帳號類型")) or shop_type.get(a, "")
        code = BATCH_TYPE_CODE.get(atype)
        if code is None:
            code, atype = 1, "個人"
            unknown = True
        else:
            unknown = False
        fname = BATCH_TURNOVER_FIELD[code]
        try:
            turn = float(r.get(fname) or 0)
        except (TypeError, ValueError):
            turn = 0.0
        cur = inc.setdefault(a, {"turnover": 0.0, "bank": "", "n": 0,
                                 "type": atype, "field": fname, "turnover_by_type": {},
                                 "type_unknown": False, "mixed_type": False})
        if cur["field"] != fname:
            cur["mixed_type"] = True
        cur["type_unknown"] = cur["type_unknown"] or unknown
        cur["turnover"] += turn
        by_type = cur["turnover_by_type"]
        by_type[atype] = by_type.get(atype, 0.0) + turn
        cur["n"] += 1
        cur["bank"] = cur["bank"] or V.s(r.get("銀行資訊"))

    tr_batch = {r["record_id"]: V.s(r.get("批次")) for r in trs}
    batches_by_acct = {}
    batch_names = set()
    n_td = {}
    for r in tds:
        a = V.s(r.get("賣家帳號"))
        if not a:
            continue
        try:
            amt = float(r.get("金額") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        rid = (V.record_ids(r.get("關聯：Transaction Report")) or [None])[0]
        bname = tr_batch.get(rid) or V.s(r.get("批次")) or "未分批"
        batches_by_acct.setdefault(a, {})
        batches_by_acct[a][bname] = batches_by_acct[a].get(bname, 0.0) + amt
        n_td[a] = n_td.get(a, 0) + 1
        if sel_accts is None or a in sel_accts:
            batch_names.add(bname)

    wd_by_acct = {}
    wd_n_by_acct = {}
    wd_batches = set()
    for r in wds:
        a = V.s(r.get("賣場帳號"))
        if not a:
            continue
        b = V.s(r.get("批次選擇")) or "未分批"
        try:
            amt = float(r.get("提款金額") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        try:
            fee = float(r.get("手續費") or 0)
        except (TypeError, ValueError):
            fee = 0.0
        m = wd_by_acct.setdefault(a, {})
        m[b] = m.get(b, 0.0) + amt + fee
        wd_n_by_acct[a] = wd_n_by_acct.get(a, 0) + 1
        if sel_accts is None or a in sel_accts:
            wd_batches.add(b)

    n_tr = {}
    for r in trs:
        a = V.s(r.get("賣家帳號"))
        if not a:
            continue
        n_tr[a] = n_tr.get(a, 0) + 1
        b = V.s(r.get("批次"))
        if b and (sel_accts is None or a in sel_accts):
            batch_names.add(b)

    batch_names |= wd_batches
    batches = sorted(batch_names, key=_batch_sort_key)

    if sel_accts is not None:
        accts = sorted(sel_accts)
    else:
        accts = sorted(
            set(inc) | set(batches_by_acct) | set(wd_by_acct)
            | {a for a, o in ob_map.items() if abs(o["opening"]) > 0.005}
        )

    _rp_all, _rm_all = _build_rate_periods(rates) if ym else ([], {})
    rows = []
    for a in accts:
        bmap = batches_by_acct.get(a, {})
        wmap = wd_by_acct.get(a, {})
        actual = sum(bmap.values())
        withdrawn = sum(wmap.values())
        ob = ob_map.get(a) or {"opening": 0.0, "open_ym": "", "open_base": 0.0, "rolled_months": 0}
        opening = float(ob["opening"])
        period_remain = round(actual + withdrawn, 2)
        cum_remain = round(actual + withdrawn - opening, 2)
        info = inc.get(a, {})
        turnover = info.get("turnover", 0.0)
        bank = shop_bank.get(a) or info.get("bank") or ""
        no_wd = sorted([b for b in bmap if bmap.get(b) and b not in wmap],
                       key=_batch_sort_key)
        no_wlt = sorted([b for b in wmap if wmap.get(b) and not bmap.get(b)],
                        key=_batch_sort_key)
        row_ops = shop_acct2op.get(a, [])
        row_op_primary = row_ops[0] if row_ops else ""
        row_base_r, row_spr_r, row_eff_r = None, 0.0, None
        if ym:
            _eff = resolve_effective_rate(row_op_primary, "", ym, _rp_all, spreads, _rm_all)
            if _eff["base_rate"] > 0:
                row_base_r = _eff["base_rate"]
                row_spr_r = _eff["spread"]
                row_eff_r = _eff["rate"]
        rows.append({
            "acct": a,
            "bank": bank,
            "op": "、".join(row_ops),
            "base_rate": row_base_r,
            "spread": row_spr_r,
            "effective_rate": row_eff_r,
            "turnover": turnover,
            "acct_type": info.get("type", "") or shop_type.get(a, ""),
            "turnover_field": info.get("field", ""),
            "turnover_by_type": info.get("turnover_by_type", {}),
            "type_unknown": bool(info.get("type_unknown")),
            "mixed_type": bool(info.get("mixed_type")),
            "opening": opening,
            "open_ym": ob["open_ym"],
            "open_base": ob["open_base"],
            "rolled_months": ob["rolled_months"],
            "batch": {b: bmap.get(b, 0.0) for b in batches},
            "wd_batch": {b: wmap.get(b, 0.0) for b in batches},
            "remain_batch": {b: bmap.get(b, 0.0) + wmap.get(b, 0.0) for b in batches},
            "actual": actual,
            "withdrawn": withdrawn,
            "period_remain": period_remain,
            "remain": cum_remain,
            "no_wd": no_wd,
            "no_wlt": no_wlt,
            "tax": turnover * BATCH_TAX_RATE,
            "shop_rid": shop_rid.get(a, ""),
            "n_inc": info.get("n", 0),
            "n_wlt": n_tr.get(a, 0),
            "n_td": n_td.get(a, 0),
            "n_wd": wd_n_by_acct.get(a, 0),
        })

    rows.sort(key=lambda r: (r["bank"] or "\uffff", r["acct"]))

    total = {
        "turnover": sum(x["turnover"] for x in rows),
        "opening": round(sum(x["opening"] for x in rows), 2),
        "batch": {b: sum(x["batch"][b] for x in rows) for b in batches},
        "wd_batch": {b: sum(x["wd_batch"][b] for x in rows) for b in batches},
        "remain_batch": {b: sum(x["remain_batch"][b] for x in rows) for b in batches},
        "actual": sum(x["actual"] for x in rows),
        "withdrawn": sum(x["withdrawn"] for x in rows),
        "period_remain": round(sum(x["period_remain"] for x in rows), 2),
        "remain": round(sum(x["remain"] for x in rows), 2),
    }
    total["tax"] = total["turnover"] * BATCH_TAX_RATE

    _base_str = _batch_rate(ym, rates) if ym else None
    _rp_all, _rm_all = _build_rate_periods(rates) if ym else ([], {})
    _eff_top = resolve_effective_rate(op, "", ym, _rp_all, spreads, _rm_all) if (ym and op) else None
    _top_rate = (
        f"{_eff_top['rate']:g}" if (_eff_top and _eff_top["base_rate"] > 0)
        else _base_str
    )
    out = {
        "ok": True,
        "ym": ym,
        "yms": yms,
        "op": op,
        "settle": settle,
        "operators": [{"name": o["name"], "settle": o["settle"],
                       "n_shops": o["n_shops"]} for o in operators],
        "settles": settles,
        "batches": batches,
        "rows": rows,
        "total": total,
        "rate": _top_rate,
        "base_rate": _base_str,
        "spread": (_eff_top["spread"] if _eff_top else 0.0),
        "rate_op": op if _eff_top else "",
        "tax_rate": BATCH_TAX_RATE,
        "n_type_unknown": sum(1 for x in rows if x["type_unknown"]),
        "n_type_mixed": sum(1 for x in rows if x["mixed_type"]),
        "n_no_wd": sum(1 for x in rows if x["no_wd"]),
        "n_no_wlt": sum(1 for x in rows if x["no_wlt"]),
        "count": len(rows),
        "n_inc": sum(x["n_inc"] for x in rows),
        "n_wlt": sum(x["n_wlt"] for x in rows),
        "n_wd": sum(x["n_wd"] for x in rows),
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put(key, out)


def commit_batch_withdraw(ym, rows):
    """把批次提領結果寫入「15 批次提領」表（帳號 × 批次 一筆，識別號 upsert）。"""
    if not ym:
        return {"ok": False, "error": "缺少年月"}
    if not rows:
        return {"ok": False, "error": "沒有可寫入的資料"}

    b = _B()
    t_batch = _T("T_BATCH")
    cur = V.all_records(b, t_batch, 200, 100000, 1)
    existing = {V.s(r.get("識別號")): r["record_id"] for r in cur}

    creates, updates = [], {}
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    for row in rows:
        a = row.get("acct") or ""
        if not a:
            continue
        wmap = row.get("wd_batch") or {}
        bmap = row.get("batch") or {}
        for bname in sorted(set(bmap.keys()) | set(wmap.keys())):
            amt = float(bmap.get(bname) or 0)
            wd = float(wmap.get(bname) or 0)
            if amt == 0 and wd == 0:
                continue
            key = "BATCH-%s-%s-%s" % (ym, a, bname)
            rec = {
                "識別號": key,
                "賣場帳號": a,
                "結算年月KEY": ym,
                "批次": bname,
                "提現金額": amt,
                "營業額": float(row.get("turnover") or 0),
                "銀行": row.get("bank") or "",
                "已提領金額": wd,
                "實際入款總額": float(row.get("actual") or 0),
                "未提領金額": amt + wd,
                "稅金8%": float(row.get("tax") or 0),
                "寫入時間": stamp,
            }
            if row.get("shop_rid"):
                rec["關聯：賣場"] = [row["shop_rid"]]
            if key in existing:
                updates[existing[key]] = rec
            else:
                creates.append(rec)

    if creates:
        V.batch_create(b, t_batch, creates)
    if updates:
        V.batch_update(b, t_batch, updates)
    _cache_clear("batch")
    return {"ok": True, "created": len(creates), "updated": len(updates),
            "ym": ym, "ts": stamp}


# ---------- 稅單讀取、統計與查詢 ----------
def _tax_flat(r, ledger=None, att_paths=None):
    g = lambda k: V.s(r.get(k))
    g2 = lambda *ks: next((V.s(r.get(k)) for k in ks if V.s(r.get(k))), "")
    a = _att_info(r.get("稅單PDF"))
    if att_paths is not None:
        att_local = bool(a and a["token"] in att_paths)
    else:
        att_local = bool(a and DB.get_attachment_path(a["token"], ledger=ledger))
    return {
        "no": g("稅單號碼"), "key": g("報表識別號"), "tax_id": g("統一編號"), "name": g("納稅義務人"),
        "date": g("進口貨物日期"), "ym": g("進口年月"),
        "bl": g2("提裝貨單號碼", "提裝貨單號", "提裝貨單"),
        "carrier": g("快遞業者"),
        "decl_no": g("報單號碼"),
        "box_no": g2("報關行箱號", "艙單行箱號"),
        "vessel": g2("船機名及呼號", "船(機)名及呼號(班次)"),
        "goods": g("貨名"),
        "pcs": g("件數"),
        "printer": g("列印者代號"),
        "issue_date": _ymd(g2("填發日期", "填發日期（繳款日期）")),
        "issue_officer": g("填發關員"),
        "note": g("備註"),
        "it": g("進口稅"), "pf": g("推廣貿易服務費"), "vat": g("營業稅"),
        "total": g("稅費合計"), "base": g("營業稅稅基"),
        "c1": g("檢核1_合計"), "c2": g("檢核2_營業稅"),
        "c3": g("檢核3_稅單號"), "c4": g("檢核4_統編"),
        "result": g("檢核結果"), "_rid": r["record_id"],
        "att": a["name"] if a else "",
        "att_url": _att_url(_T("T_TAX"), r["record_id"], a["token"] if a else "",
                            a["name"] if a else ""),
        "att_local": att_local,
    }


def fetch_tax(force=False, limit=200, offset=0, q="", stat="", ym="", tax_id=""):
    """分頁讀取稅單明細（PostgreSQL 索引查詢，支援關鍵字／狀態／進口年月／統編篩選）。"""
    b = _B()
    simple = (limit == 200 and offset == 0 and not q and not stat and not ym and not tax_id)
    if simple:
        cached = _cache_get("tax", force, loader=lambda: fetch_tax(force=True))
        if cached is not None:
            return cached
    try:
        recs, has_more, summary = DB.tax_page(
            b, limit=min(limit, 500), offset=offset, q=q, stat=stat, ym=ym, tax_id=tax_id
        )
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    tax_tokens = [a["token"] for r in recs for a in (_att_info(r.get("稅單PDF")),) if a and a.get("token")]
    att_paths = DB.get_attachment_paths_batch(tax_tokens, b) if tax_tokens else {}
    items = [_tax_flat(r, ledger=b, att_paths=att_paths) for r in recs]
    out = {"ok": True, "items": items, "count": len(items),
           "total": summary["total_all"], "filtered_total": summary["count"],
           "summary": summary,
           "all_yms": summary.get("all_yms", []),
           "all_tax_ids": summary.get("all_tax_ids", []),
           "offset": offset, "limit": limit, "has_more": has_more,
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    if simple:
        _cache_put("tax", out)
    return out


def fetch_tax_count():
    """PostgreSQL 原生 COUNT(*)。"""
    try:
        return DB.tax_count(_B())
    except DB.MultipleLedgersError:
        raise
    except Exception:
        return None


def fetch_tax_stat(force=False):
    """稅費統計：PostgreSQL 原生 SQL GROUP BY（「公司×月」交叉表）。"""
    b = _B()
    cached = _cache_get("taxstat", force, loader=lambda: fetch_tax_stat(force=True))
    if cached is not None:
        return cached
    try:
        rows, total = DB.tax_stat(b)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    out = {"ok": True, "rows": rows, "row_count": len(rows),
           "record_total": total,
           "sum_total": sum(r["total"] for r in rows),
           "sum_base": sum(r["base"] for r in rows),
           "sum_vat": sum(r["vat"] for r in rows),
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    return _cache_put("taxstat", out)


def _roc_to_iso(s):
    return _pu_roc_to_iso(s)


def query_tax(tax_id="", date_from="", date_to=""):
    """條件查詢：走 PostgreSQL (ledger_code, tax_id) 索引。"""
    b = _B()
    try:
        recs = DB.tax_query(b, tax_id=tax_id)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    tax_tokens = [a["token"] for r in recs for a in (_att_info(r.get("稅單PDF")),) if a and a.get("token")]
    att_paths = DB.get_attachment_paths_batch(tax_tokens, b) if tax_tokens else {}
    items = []
    for r in recs:
        f = _tax_flat(r, ledger=b, att_paths=att_paths)
        iso = _roc_to_iso(f["date"])
        if date_from and (not iso or iso < date_from):
            continue
        if date_to and (not iso or iso > date_to):
            continue
        items.append(f)
    return {"ok": True, "items": items, "count": len(items),
            "ts": time.strftime("%Y-%m-%d %H:%M:%S")}


# ---------- 進帳與錢包報表查詢／勾稽 ----------
GROUP_LEAVES = {
    "購買總金額": ["商品原價", "賣場商品促銷折扣", "退款金額"],
    "優惠碼 ＆ 回饋金": ["蝦皮補貼金額", "賣場優惠券", "賣家蝦幣回饋券",
                   "賣家負擔共資券", "賣家負擔蝦幣回饋共資券"],
    "賣家運費總支付": ["買家支付運費", "運費折扣", "蝦皮補助運費", "蝦皮代付運費", "退貨運費"],
    "成交 ＆ 金流手續費": ["AMS推廣費用", "成交手續費", "其他服務費", "金流與系統處理費"],
}
REV_GROUPS = ["購買總金額", "優惠碼 ＆ 回饋金"]
FEE_COLS = [
    "免運補貼方案(長期版) 7% 服務費",
    "免運及進階賣家專案 6% 服務費",
    "物流隱碼服務費",
    "蝦幣回饋專案(長期版5倍) 1.5%",
    "蝦皮店到店-環保無包裝訂單處理費",
    "預購訂單服務費",
]
COST_GROUPS = ["賣家運費總支付", "成交 ＆ 金流手續費"]


def _list_rows(tid, conds, limit=500000):
    """依關聯條件走 PostgreSQL 索引讀取子表，不設 5,000 筆上限。"""
    if conds and len(conds) == 1 and isinstance(conds[0], (list, tuple)) and len(conds[0]) == 3:
        val = conds[0][2]
        rid = val[0] if isinstance(val, list) and val else str(val or "")
        if rid:
            return DB.list_by_parent(_B(), _T(tid), rid)
    return DB.all_records(_B(), _T(tid))


def _detail_rows(tid, rid):
    return DB.list_by_parent(_B(), _T(tid), rid)


def _income_rows(rid):
    return DB.list_by_parent(_B(), _T("T_INCOME"), rid)


def _wallet_checks():
    return DB.wallet_checks(_B())


def _income_checks():
    return DB.income_checks(_B())


def _fee_checks():
    """依進帳報表識別號彙總 Service Fee Details 的費用合計與筆數。"""
    return DB.fee_checks(_B())


def _adj_checks():
    """依 (賣家帳號, 所屬結算年月KEY) 彙總 Adjustment Detail 的金額。"""
    return DB.adj_checks(_B())


def fetch_wallet_list(force=False):
    """錢包報表清單（Transaction Report）。"""
    b = _B()
    cached = _cache_get("wltlist", force, loader=lambda: fetch_wallet_list(True))
    if cached is not None:
        return cached
    t_tr = _T("T_TR")
    try:
        with ThreadPoolExecutor(2) as ex:
            f_reps = ex.submit(V.all_records, b, t_tr)
            f_ck = ex.submit(_wallet_checks)
            reps = f_reps.result()
            ck = f_ck.result()
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    def num(v):
        x = V.cell(v)
        try:
            return float(x) if x not in (None, "") else 0.0
        except Exception:
            return 0.0

    items = []
    for r in reps:
        ym = V.s(r.get("結算年月KEY"))
        it = {
            "rid": r["record_id"],
            "key": V.s(r.get("報表識別號")),
            "acct": V.s(r.get("賣家帳號")),
            "start": V.s(r.get("開始日期"))[:10].replace("-", "/"),
            "end": V.s(r.get("結束日期"))[:10].replace("-", "/"),
            "batch": V.s(r.get("批次")),
            "cur": V.s(r.get("幣值")),
            "inc": num(r.get("進帳總計")),
            "exp": num(r.get("支出總計")),
            "n_inc": int(num(r.get("進帳筆數"))),
            "n_exp": int(num(r.get("支出筆數"))),
            "ym": ym,
            "stored_check": V.s(r.get("彙總檢核")),
            "stored_d_amt": num(r.get("合計差異")),
            "stored_d_cnt": num(r.get("筆數差異")),
            "stored_note": V.s(r.get("檢核摘要")),
            "_att": "", "_att_url": "",
        }
        a = _att_info(r.get("來源檔案"))
        if a:
            ext = os.path.splitext(a["name"] or "")[1].lower()
            it["_att"] = a["name"]
            it["_att_url"] = ("/open-excel?" if ext in (".xlsx", ".xls", ".xlsm")
                              else "/att?") + urlencode(
                {"t": t_tr, "r": r["record_id"], "f": a["token"], "n": a["name"] or ""})
        items.append(it)

    for it in items:
        c = ck.get(it["key"])
        bad = []
        if not c:
            bad = ["無關聯明細"]
        else:
            if abs(c["amt"] - (it["inc"] + it["exp"])) > 0.01:
                bad.append("明細加總")
            if int(c["n"]) != it["n_exp"]:
                bad.append("支出筆數")
        it["ck_ok"] = not bad
        it["ck_bad"] = bad
        if it["stored_check"]:
            agree = it["ck_ok"] == (it["stored_check"] == "PASS")
            it["ck_agree"] = agree
            if not agree:
                it["ck_ok"] = False
                it["ck_bad"] = bad + ["檢核不一致"]

    items.sort(key=lambda x: (x["ym"], x["start"], x["acct"]), reverse=True)
    months = sorted({x["ym"] for x in items if x["ym"]}, reverse=True)
    try:
        total_shops = len(V.all_records(b, _T("T_SHOP")))
    except DB.MultipleLedgersError:
        raise
    except Exception:
        total_shops = 0
    res = {"ok": True, "items": items, "months": months, "total_shops": total_shops,
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    return _cache_put("wltlist", res)


def fetch_wallet_detail(rid="", force=False):
    """單一錢包報表的交易明細（Transaction Detail）。"""
    b = _B()
    if not rid:
        return {"ok": False, "error": "缺少 rid"}
    key = "wallet:" + rid
    cached = _cache_get(key, force)
    if cached is not None:
        return cached
    t_tr = _T("T_TR")
    try:
        reps = [r for r in V.all_records(b, t_tr) if r["record_id"] == rid]
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}
    if not reps:
        return {"ok": False, "error": "找不到錢包報表"}
    r = reps[0]

    def num(v):
        x = V.cell(v)
        try:
            return float(x) if x not in (None, "") else 0.0
        except Exception:
            return 0.0

    rows = _list_rows(_T("T_TD"), [["關聯：Transaction Report", "is", [rid]]])
    rows.sort(key=lambda x: V.s(x.get("交易日期")))

    det = []
    sum_amt = 0.0
    by_type = {}
    for x in rows:
        amt = num(x.get("金額"))
        sum_amt += amt
        t = V.s(x.get("交易類型")) or "(未填)"
        by_type[t] = by_type.get(t, 0.0) + amt
        det.append({
            "date": V.s(x.get("交易日期"))[:19].replace("T", " "),
            "type": V.s(x.get("交易類型")),
            "desc": V.s(x.get("描述")),
            "order": V.s(x.get("訂單編號")),
            "io": V.s(x.get("進帳/支出")),
            "amt": amt,
            "status": V.s(x.get("狀態")),
            "pnl": num(x.get("損益")),
            "adj": num(x.get("待調整金額")),
        })

    exp = num(r.get("支出總計"))
    inc = num(r.get("進帳總計"))
    checks = [
        {"label": "明細加總", "reported": round(exp + inc, 2), "calc": round(sum_amt, 2),
         "expr": "Σ Transaction Detail.金額", "parts": [{"n": "交易金額合計", "v": round(sum_amt, 2)}]},
        {"label": "支出筆數", "reported": int(num(r.get("支出筆數"))), "calc": len(rows),
         "expr": "Transaction Detail 列數", "parts": []},
    ]
    for c in checks:
        c["diff"] = round(c["reported"] - c["calc"], 2)
        c["ok"] = abs(c["diff"]) < 0.01

    a = _att_info(r.get("來源檔案"))
    att_url = ""
    if a:
        ext = os.path.splitext(a["name"] or "")[1].lower()
        att_url = ("/open-excel?" if ext in (".xlsx", ".xls", ".xlsm") else "/att?") + urlencode(
            {"t": t_tr, "r": rid, "f": a["token"], "n": a["name"] or ""})

    res = {"ok": True, "report": {
        "rid": rid,
        "acct": V.s(r.get("賣家帳號")),
        "start": V.s(r.get("開始日期"))[:10].replace("-", "/"),
        "end": V.s(r.get("結束日期"))[:10].replace("-", "/"),
        "batch": V.s(r.get("批次")),
        "cur": V.s(r.get("幣值")),
        "inc": inc, "exp": exp,
        "n_inc": int(num(r.get("進帳筆數"))),
        "n_exp": int(num(r.get("支出筆數"))),
        "rows": len(rows),
        "sum": round(sum_amt, 2),
        "by_type": [{"type": k, "amt": round(v, 2)} for k, v in
                    sorted(by_type.items(), key=lambda kv: -abs(kv[1]))],
        "details": det,
        "checks": checks,
        "_att": a["name"] if a else "",
        "_att_url": att_url,
    }, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    return _cache_put(key, res)


def fetch_income_list(force=False):
    """報表清單（只讀 Summary，不含科目）。"""
    b = _B()
    cached = _cache_get("inclist", force, loader=lambda: fetch_income_list(True))
    if cached is not None:
        return cached
    t_incsum = _T("T_INCSUM")
    try:
        with ThreadPoolExecutor(4) as ex:
            f_reps = ex.submit(V.all_records, b, t_incsum)
            f_ck = ex.submit(_income_checks)
            f_fee = ex.submit(_fee_checks)
            f_adj = ex.submit(_adj_checks)
            reps = f_reps.result()
            ck = f_ck.result()
            fee_ck = f_fee.result()
            adj_ck = f_adj.result()
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    def num(v):
        x = V.cell(v)
        try:
            return float(x) if x not in (None, "") else 0.0
        except Exception:
            return 0.0

    items = []
    for r in reps:
        rev = num(r.get("營業額總計"))
        cost = num(r.get("總花費"))
        net = num(r.get("全部入帳金額"))
        items.append({
            "rid": r["record_id"],
            "key": V.s(r.get("報表識別號")),
            "acct": V.s(r.get("賣場帳號")),
            "type": V.s(r.get("帳號類型")),
            "start": V.s(r.get("期間起"))[:10].replace("-", "/"),
            "end": V.s(r.get("期間迄"))[:10].replace("-", "/"),
            "bank": V.s(r.get("銀行名稱")),
            "acct_no": V.s(r.get("銀行帳號")),
            "holder": V.s(r.get("銀行帳號姓名")),
            "rev": rev,
            "buy": num(r.get("購買總金額 小計")),
            "disc": num(r.get("優惠碼 ＆ 回饋金 小計")),
            "ship": num(r.get("賣家運費總支付 小計")),
            "fee_sub": num(r.get("成交 ＆ 金流手續費 小計")),
            "cost": cost,
            "net": net,
            "adj": num(r.get("累計帳款調整")),
            "ym": V.s(r.get("結算年月KEY")),
            "apply": net,
            "check": "PASS" if abs(rev + cost - net) <= 0.01 else "",
            "stored_check": V.s(r.get("彙總檢核")),
            "stored_d_rev": num(r.get("營業額差異")),
            "stored_d_net": num(r.get("入帳差異")),
            "stored_note": V.s(r.get("檢核摘要")),
            "ack_ok": bool(r.get("原檔差異核可")),
            "ack_note": V.s(r.get("差異核可備註")),
            "ack_at": V.s(r.get("差異核可時間")),
        })
        a = _att_info(r.get("來源檔案"))
        if a:
            ext = os.path.splitext(a["name"] or "")[1].lower()
            q = urlencode({"t": t_incsum, "r": r["record_id"],
                           "f": a["token"], "n": a["name"] or ""})
            items[-1]["_att"] = a["name"]
            items[-1]["_att_url"] = ("/open-excel?" if ext in (".xlsx", ".xls", ".xlsm")
                                     else "/att?") + q
        else:
            items[-1]["_att"] = ""
            items[-1]["_att_url"] = ""

    for it in items:
        bad = []
        if abs(it["rev"] - (it["buy"] + it["disc"])) > 0.01:
            bad.append("營業額總計")
        if abs(it["cost"] - (it["ship"] + it["fee_sub"])) > 0.01:
            bad.append("總花費")
        c = None
        if not it["key"]:
            bad.append("缺識別號")
        else:
            c = ck.get(it["key"])
            if not c:
                bad.append("無關聯明細")
            elif abs(c["net"] - it["net"]) > 0.01:
                bad.append("全部入帳金額")
        core_ok = not bad
        if c is not None:
            fc = fee_ck.get(it["key"]) or {}
            if abs(c.get("fee", 0.0) - fc.get("fee_sum", 0.0)) > 0.01:
                bad.append("服務費拆項")
        adj_sum = adj_ck.get((it["acct"], it["ym"]))
        if adj_sum is not None or abs(it["adj"]) > 0.01:
            if abs(it["adj"] - (adj_sum or 0.0)) > 0.01:
                bad.append("調整明細")
        it["ck_ok"] = not bad
        it["ck_bad"] = bad
        it["ck_ack"] = False
        if it["stored_check"]:
            agree = core_ok == (it["stored_check"] == "PASS")
            it["ck_agree"] = agree
            if not agree:
                it["ck_ok"] = False
                it["ck_bad"] = bad + ["檢核不一致"]
        # 僅「服務費拆項」副表與實收有蝦皮原檔差異，且核心金額全數通過並經人工核可時，標記為已核可放行
        if (not it["ck_ok"]) and it["ack_ok"] and it["ck_bad"] == ["服務費拆項"] and core_ok:
            it["ck_ok"] = True
            it["ck_ack"] = True

    items.sort(key=lambda x: (x["ym"], x["acct"]), reverse=True)
    months = sorted({x["ym"] for x in items if x["ym"]}, reverse=True)
    try:
        total_shops = len(V.all_records(b, _T("T_SHOP")))
    except DB.MultipleLedgersError:
        raise
    except Exception:
        total_shops = 0
    res = {"ok": True, "items": items, "months": months,
           "total_shops": total_shops,
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    return _cache_put("inclist", res)


def fetch_income_report(rid="", force=False):
    """單一報表的科目樹：Summary 取表頭，Income 依科目結構即時聚合。"""
    b = _B()
    if not rid:
        return {"ok": False, "error": "缺少 rid"}
    key = "income:" + rid
    cached = _cache_get(key, force)
    if cached is not None:
        return cached

    t_incsum = _T("T_INCSUM")
    try:
        r = DB.get_record(b, t_incsum, rid)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}
    if not r:
        return {"ok": False, "error": "找不到報表"}
    acct, ym = V.s(r.get("賣場帳號")), V.s(r.get("結算年月KEY"))

    def num(v):
        x = V.cell(v)
        try:
            return float(x) if x not in (None, "") else 0.0
        except Exception:
            return 0.0

    _adj_rids = [x for x in V.record_ids(r.get("帳款調整")) if x]
    if not _adj_rids:
        _adj_rids = [a["record_id"] for a in DB.list_by_parent(b, _T("T_ADJ"), rid)]
    with ThreadPoolExecutor(3) as ex:
        f_inc = ex.submit(_income_rows, rid)
        f_fee = ex.submit(_detail_rows, _T("T_FEE"), rid)
        f_adj = ex.submit(
            lambda: DB.list_by_parent(b, _T("T_ADJD"), _adj_rids[0])
            if _adj_rids else [])
        rows = f_inc.result()
        fee_rows = f_fee.result()
        adj_rows = f_adj.result()

    def colsum(name):
        if name == "運費折扣":
            return 0.0
        return sum(num(x.get(name)) for x in rows)

    L = []

    def add(name, lv, kind, amt=None, src="", diff=None):
        L.append({"name": name, "lv": lv, "kind": kind, "amt": amt,
                  "src": src, "diff": diff})

    s_rev = num(r.get("營業額總計"))
    s_cost = num(r.get("總花費"))
    s_net = num(r.get("全部入帳金額"))
    s_buy = num(r.get("購買總金額 小計"))
    s_disc = num(r.get("優惠碼 ＆ 回饋金 小計"))

    gsum = {g: sum(colsum(l) for l in GROUP_LEAVES[g]) for g in GROUP_LEAVES}
    c_rev = gsum["購買總金額"] + gsum["優惠碼 ＆ 回饋金"]
    c_cost = gsum["賣家運費總支付"] + gsum["成交 ＆ 金流手續費"]
    c_net = colsum("錢包入帳金額")

    add("收入摘要", 0, "標題")
    add("1.營業額總計", 1, "大計", s_rev, "Summary 彙總", s_rev - c_rev)
    add("購買總金額", 1, "小計", s_buy, "系統公式", s_buy - gsum["購買總金額"])
    for leaf in GROUP_LEAVES["購買總金額"]:
        add(leaf, 3, "明細", colsum(leaf), "Income 加總")
    add("優惠碼 ＆ 回饋金", 1, "小計", s_disc, "系統公式", s_disc - gsum["優惠碼 ＆ 回饋金"])
    for leaf in GROUP_LEAVES["優惠碼 ＆ 回饋金"]:
        add(leaf, 3, "明細", colsum(leaf), "Income 加總")

    add("2.總花費", 1, "大計", s_cost, "Summary 彙總", s_cost - c_cost)
    add("賣家運費總支付", 1, "小計", gsum["賣家運費總支付"], "Income 加總")
    for leaf in GROUP_LEAVES["賣家運費總支付"]:
        add(leaf, 3, "明細", colsum(leaf), "Income 加總")
    add("成交 ＆ 金流手續費", 1, "小計", gsum["成交 ＆ 金流手續費"], "Income 加總")
    for leaf in GROUP_LEAVES["成交 ＆ 金流手續費"]:
        add(leaf, 3, "明細", colsum(leaf), "Income 加總")
        if leaf == "其他服務費":
            by_item = {}
            for fr in fee_rows:
                for col in FEE_COLS:
                    v = num(fr.get(col))
                    if v:
                        by_item[col] = by_item.get(col, 0.0) + v
            for it in sorted(by_item, key=lambda k: -abs(by_item[k])):
                add(it, 4, "拆項", by_item[it], "Service Fee 加總")
            fee_leaf_sum = sum(by_item.values())
            s_fee_check = {"label": "服務費拆項 vs 其他服務費",
                           "reported": round(colsum("其他服務費"), 2),
                           "calc": round(fee_leaf_sum, 2)}
            s_fee_check["diff"] = round(s_fee_check["reported"] - s_fee_check["calc"], 2)
            s_fee_check["ok"] = abs(s_fee_check["diff"]) < 0.01

    add("3.全部入帳金額", 1, "大計", s_net, "Summary 彙總", s_net - c_net)
    add("非撥款之參考資訊", 0, "標題")
    add("賣場運費補助(參考用)", 1, "小計", colsum("賣場運費補助(參考用)"), "Income 加總")

    s_adj = num(r.get("累計帳款調整"))
    adj_sum = sum(num(a.get("金額")) for a in adj_rows)
    add("帳款調整（表外，不計入全部入帳金額）", 0, "標題")
    add("累計帳款調整", 1, "小計", s_adj if adj_rows or s_adj else 0.0,
        "Summary 彙總", (s_adj - adj_sum) if (adj_rows or s_adj) else None)
    by_kind = {}
    for ar in adj_rows:
        k = V.s(ar.get("調整種類描述")) or "其他"
        by_kind[k] = by_kind.get(k, 0.0) + num(ar.get("金額"))
    for k in sorted(by_kind, key=lambda x: -abs(by_kind[x])):
        add(k, 3, "明細", by_kind[k], "Adjustment 加總")
    if adj_rows:
        s_adj_check = {"label": "調整明細 vs 累計帳款調整",
                       "reported": round(s_adj, 2), "calc": round(adj_sum, 2)}
        s_adj_check["diff"] = round(s_adj - adj_sum, 2)
        s_adj_check["ok"] = abs(s_adj_check["diff"]) < 0.01

    checks = [
        {"label": "營業額總計", "reported": s_rev, "calc": c_rev,
         "expr": "購買總金額 ＋ 優惠碼＆回饋金",
         "parts": [{"n": "購買總金額", "v": s_buy},
                   {"n": "優惠碼＆回饋金", "v": s_disc}]},
        {"label": "總花費", "reported": s_cost, "calc": c_cost,
         "expr": "賣家運費總支付 ＋ 成交＆金流手續費",
         "parts": [{"n": "賣家運費總支付", "v": gsum["賣家運費總支付"]},
                   {"n": "成交＆金流手續費", "v": gsum["成交 ＆ 金流手續費"]}]},
        {"label": "全部入帳金額", "reported": s_net, "calc": c_net,
         "expr": "Σ Income.錢包入帳金額",
         "parts": [{"n": "錢包入帳金額", "v": c_net}]},
    ]
    if "s_fee_check" in locals():
        s_fee_check["expr"] = "Σ Service Fee 方案拆項"
        checks.append(s_fee_check)
    if "s_adj_check" in locals():
        s_adj_check["expr"] = "Σ Adjustment 明細金額"
        checks.append(s_adj_check)
    for c in checks:
        c["diff"] = round(c["reported"] - c["calc"], 2)
        c["ok"] = abs(c["diff"]) < 0.01

    # 若「服務費拆項 vs 其他服務費」不符，逐筆訂單比對定位出實際差異訂單與拆項明細
    fee_diff_orders = []
    if "s_fee_check" in locals() and not s_fee_check["ok"]:
        inc_by_ord = {}
        for x in rows:
            ono = V.s(x.get("訂單編號")).strip()
            inc_by_ord[ono] = inc_by_ord.get(ono, 0.0) + num(x.get("其他服務費"))
        fee_by_ord = {}
        bd_by_ord = {}
        for fr in fee_rows:
            ono = V.s(fr.get("訂單編號")).strip()
            bd = bd_by_ord.setdefault(ono, {})
            s_row = 0.0
            for col in FEE_COLS:
                v = num(fr.get(col))
                if v:
                    s_row += v
                    bd[col] = bd.get(col, 0.0) + v
            fee_by_ord[ono] = fee_by_ord.get(ono, 0.0) + s_row
        for ono in sorted(set(inc_by_ord) | set(fee_by_ord)):
            iv = round(inc_by_ord.get(ono, 0.0), 2)
            fv = round(fee_by_ord.get(ono, 0.0), 2)
            dv = round(iv - fv, 2)
            if abs(dv) >= 0.01:
                bd_list = [
                    {"name": k, "amt": round(v, 2)}
                    for k, v in sorted((bd_by_ord.get(ono) or {}).items(), key=lambda kv: -abs(kv[1]))
                    if abs(v) >= 0.01
                ]
                fee_diff_orders.append({
                    "order_no": ono or "(無訂單編號)",
                    "income_fee": iv,
                    "detail_fee": fv,
                    "diff": dv,
                    "breakdown": bd_list,
                })
        fee_diff_orders.sort(key=lambda x: -abs(x["diff"]))

    ack_info = {
        "ok": bool(r.get("原檔差異核可")),
        "note": V.s(r.get("差異核可備註")),
        "at": V.s(r.get("差異核可時間")),
    }
    only_fee_diff = (
        "s_fee_check" in locals()
        and (not s_fee_check["ok"])
        and all(c["ok"] for c in checks if c is not s_fee_check)
    )

    res = {
        "ok": True,
        "report": {
            "rid": rid, "acct": acct, "ym": ym,
            "start": V.s(r.get("期間起"))[:10].replace("-", "/"),
            "end": V.s(r.get("期間迄"))[:10].replace("-", "/"),
            "bank": V.s(r.get("銀行名稱")), "holder": V.s(r.get("銀行帳號姓名")),
            "apply": num(r.get("全部入帳金額")),
            "check": "PASS" if all(c["ok"] for c in checks) else ("ACK" if only_fee_diff and ack_info["ok"] else "DIFF"),
            "orders": len(rows),
            "lines": L,
            "checks": checks,
            "fee_diff_orders": fee_diff_orders,
            "can_ack": only_fee_diff,
            "ack": ack_info,
            "_att": _att_info(r.get("來源檔案"))["name"] if _att_info(r.get("來源檔案")) else "",
            "_att_url": (("/open-excel?" if os.path.splitext(
                (_att_info(r.get("來源檔案")) or {}).get("name", ""))[1].lower()
                in (".xlsx", ".xls", ".xlsm") else "/att?")
                + urlencode({"t": t_incsum, "r": rid,
                             "f": (_att_info(r.get("來源檔案")) or {}).get("token", ""),
                             "n": (_att_info(r.get("來源檔案")) or {}).get("name", "")}))
                if _att_info(r.get("來源檔案")) else "",
        },
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put(key, res)


# ============================================================
# 雜支管理（單一統一表「17 雜支帳本」，整合雜支／廣告充值／預支）
# ============================================================
EXP_CAT_OPTS = ["雜支", "廣告充值", "預支"]
EXP_SUB_OPTS = list(DB.DEFAULT_EXPENSE_SUBITEMS)


def fetch_expense_subitems(force=False):
    """讀取雜支帳本啟用中的細項分類清單與各分類歷史帳目引用數（含失效版本防遲到回填）。"""
    b = _B()
    ck = "expense_subitems"
    if not force:
        hit = _cache_get(ck)
        if hit:
            return hit
    epoch = _cache_version()
    res = DB.list_expense_subitems(b)
    res["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return _cache_put(ck, res, expected_epoch=epoch)


def _expense_card_options():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_data", "expense_cards.json")
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8-sig") as fp:
            values = json.load(fp)
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(values, list):
        return []
    return [v for v in values if isinstance(v, str)]


def _fnum(v):
    n = parse_num(v)
    return float(n) if n is not None else 0.0


def fetch_expenses(force=False):
    """讀取單一統一表「17 雜支帳本」與「匯率參數」，即時計算營運商×月份總帳矩陣與明細清單。"""
    b = _B()
    ck = "expenses"
    if not force:
        hit = _cache_get(ck)
        if hit:
            return hit
    epoch = _cache_version()

    t_exp = _T("T_EXP")
    t_rate = _T("T_RATE")
    t_pers = _T("person")

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_exp = ex.submit(V.all_records, b, t_exp, 200, 50000, 1)
        f_rate = ex.submit(V.all_records, b, t_rate, 200, 2000, 1)
        f_pers = ex.submit(V.all_records, b, t_pers, 200, 2000, 1)
        f_spr = ex.submit(DB.list_operator_spreads, b)
        f_sub = ex.submit(DB.list_expense_subitems, b)
        recs = f_exp.result()
        rate_recs = f_rate.result()
        pers_recs = f_pers.result()
        spreads = f_spr.result()
        sub_res = f_sub.result()

    rate_periods, rates = _build_rate_periods(rate_recs)

    op_set = set()
    for r in pers_recs:
        nm = V.s(r.get("名稱")).strip()
        if nm and V.s(r.get("角色")).strip() == "營運商":
            op_set.add(nm)

    cards = set(_expense_card_options())
    active_subitems = sub_res.get("items") or []
    active_subs = [x["name"] for x in active_subitems]
    items = []
    matrix_map = {}

    for r in recs:
        dt = _ymd(r.get("日期"))
        ym = re.sub(r"[^0-9]", "", V.s(r.get("結算年月")))[:6] or re.sub(r"[^0-9]", "", dt)[:6]
        op = V.s(r.get("營運商")).strip()
        if op:
            op_set.add(op)
        cat = V.s(r.get("費用類別")).strip() or "雜支"
        sub = V.s(r.get("細項分類"))
        cur = V.s(r.get("幣別")).strip().upper() or "RMB"
        amt = round(_fnum(r.get("原幣金額")), 2)
        rate = round(_fnum(r.get("匯率")), 4)
        twd = round(_fnum(r.get("台幣TWD")), 2)
        eq_rmb = round(_fnum(r.get("折合RMB")), 2)
        if not eq_rmb and amt:
            eq_rmb = amt if cur == "RMB" else (round(amt / rate, 2) if rate > 0 else 0.0)
        card = V.s(r.get("信用卡")).strip()
        if card:
            cards.add(card)
        code = V.s(r.get("編號")).strip()
        note = V.s(r.get("備註")).strip()
        orig_no = V.s(r.get("原記錄號碼")).strip()

        row = {
            "_rid": r["record_id"],
            "code": code,
            "ym": ym,
            "op": op,
            "cat": cat,
            "date": dt,
            "sub": sub,
            "cur": cur,
            "amt": amt,
            "rate": rate,
            "base_rate": round(_fnum(r.get("基準匯率")), 4) if V.s(r.get("基準匯率")) else None,
            "spread": round(_fnum(r.get("營運商匯差")), 4) if V.s(r.get("營運商匯差")) else None,
            "twd": twd,
            "eq_rmb": eq_rmb,
            "card": card,
            "note": note,
            "orig_no": orig_no,
        }
        items.append(row)

        mk = (ym or "未分類", op or "未指定")
        m = matrix_map.get(mk)
        if not m:
            m = {
                "ym": ym, "op": op,
                "misc_n": 0, "misc_twd": 0.0, "misc_rmb": 0.0,
                "chg_n": 0, "chg_twd": 0.0, "chg_rmb": 0.0,
                "adv_n": 0, "adv_rmb": 0.0,
                "total_twd": 0.0, "total_rmb": 0.0, "total_n": 0,
            }
            matrix_map[mk] = m
        m["total_n"] += 1
        m["total_twd"] = round(m["total_twd"] + twd, 2)
        m["total_rmb"] = round(m["total_rmb"] + eq_rmb, 2)
        if cat == "廣告充值":
            m["chg_n"] += 1
            m["chg_twd"] = round(m["chg_twd"] + twd, 2)
            m["chg_rmb"] = round(m["chg_rmb"] + eq_rmb, 2)
        elif cat == "預支":
            m["adv_n"] += 1
            m["adv_rmb"] = round(m["adv_rmb"] + eq_rmb, 2)
        else:
            m["misc_n"] += 1
            m["misc_twd"] = round(m["misc_twd"] + twd, 2)
            m["misc_rmb"] = round(m["misc_rmb"] + eq_rmb, 2)

    items.sort(key=lambda x: (x["date"], x["ym"], x["code"]), reverse=True)
    matrix = sorted(matrix_map.values(), key=lambda x: (x["ym"], x["total_rmb"], x["op"]), reverse=True)
    yms = sorted({x["ym"] for x in items if x["ym"]}, reverse=True)

    out = {
        "ok": True,
        "items": items,
        "matrix": matrix,
        "yms": yms,
        "ops": sorted(op_set),
        "cats": EXP_CAT_OPTS,
        "subs": active_subs,
        "subitems": active_subitems,
        "cards": sorted(cards),
        "rates": rates,
        "rate_periods": rate_periods,
        "spreads": spreads,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put(ck, out, expected_epoch=epoch)


# ---------- 錢包自動提款一鍵轉提領 & 資金滯留警報 ----------

def _build_shop_enrich_maps(shops, pers, banks):
    """建立 賣場帳號 → {rid, shop_no, status, op, bank, bank_acct, holder, bank_full} 對照表。"""
    pers_map = {r["record_id"]: V.s(r.get("名稱")) for r in (pers or []) if r.get("record_id")}
    bank_map = {}
    for r in (banks or []):
        rid = r.get("record_id")
        if rid:
            bank_map[rid] = {
                "bank": V.s(r.get("銀行名稱")),
                "acct": V.s(r.get("銀行帳號")),
                "holder": V.s(r.get("銀行戶名")),
            }
    out = {}
    for r in (shops or []):
        a = V.s(r.get("賣場帳號"))
        if not a:
            continue
        ops = [pers_map[i] for i in (V.record_ids(r.get("關聯：營運商")) or []) if pers_map.get(i)]
        binfo = {}
        for bid in (V.record_ids(r.get("關聯：銀行帳戶")) or []):
            if bid in bank_map:
                binfo = bank_map[bid]
                break
        bank_full = V.s(r.get("銀行全稱"))
        bank_name = binfo.get("bank") or (bank_full.split("-")[0].strip() if "-" in bank_full else "")
        out[a] = {
            "rid": r.get("record_id") or "",
            "shop_no": V.s(r.get("蝦皮賣場編號")),
            "status": V.s(r.get("賣場最新狀態")) or "正常",
            "op": "、".join(ops),
            "bank": bank_name,
            "bank_acct": binfo.get("acct") or V.s(r.get("銀行帳號")),
            "holder": binfo.get("holder") or V.s(r.get("銀行戶名")),
            "bank_full": bank_full,
        }
    return out


def fetch_wallet_withdraw_candidates(ym="", batch="", acct="", status="",
                                     only_unlinked=True, force=False):
    """列出錢包報表中的提款明細，標記是否已轉入「16 提領明細」，供一鍵批次核銷。"""
    ym = re.sub(r"[^0-9]", "", str(ym or ""))[:6]
    batch = (batch or "").strip()
    acct = (acct or "").strip().lower()
    status = (status or "").strip()

    try:
        raw = _batch_raw(force)
        banks = V.all_records(_B(), _T("bank"), 200, 100000, 1)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    shop_info = _build_shop_enrich_maps(raw["shops"], raw["pers"], banks)
    wds = raw["wds"]
    tds = raw["tds"]

    # 建立已轉入對照：1) 精準來源交易識別 2) 舊手 key 紀錄（帳號+年月+日期+金額）
    by_txid = {}
    by_fuzzy = {}
    for w in wds:
        wid = V.s(w.get("提領識別碼")) or w.get("record_id", "")
        wrid = w.get("record_id") or ""
        src_tx = V.s(w.get("來源交易識別"))
        if src_tx:
            by_txid[src_tx] = (wid, wrid)
        wa = V.s(w.get("賣場帳號"))
        wym = re.sub(r"[^0-9]", "", V.s(w.get("結算年月KEY")))[:6]
        wdt = _ymd(w.get("提款日期"))
        try:
            wamt = round(float(V.cell(w.get("提款金額")) or 0), 2)
        except Exception:
            wamt = 0.0
        if wa and wym and wdt and wamt > 0:
            by_fuzzy.setdefault((wa, wym, wdt, wamt), []).append((wid, wrid))

    all_yms = set()
    all_batches = set()
    all_statuses = set()
    total_all = 0
    unlinked_count = 0
    unlinked_amt = 0.0
    linked_count = 0
    items = []
    fuzzy_used = {}

    for r in tds:
        try:
            raw_amt = float(V.cell(r.get("金額")) or 0)
        except Exception:
            raw_amt = 0.0
        tx_type = V.s(r.get("交易類型"))
        if raw_amt >= 0 and "提款" not in tx_type:
            continue
        amt = round(abs(raw_amt), 2)
        if amt <= 0:
            continue

        a = V.s(r.get("賣家帳號"))
        r_ym = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        r_batch = V.s(r.get("批次")) or "第一批"
        r_dt = _ymd(r.get("交易日期"))
        r_status = V.s(r.get("狀態"))
        r_desc = V.s(r.get("描述"))
        tx_id = V.s(r.get("交易識別")) or f"{a}_{r_dt}_{amt}"

        if r_ym:
            all_yms.add(r_ym)
        if r_batch:
            all_batches.add(r_batch)
        if r_status:
            all_statuses.add(r_status)

        linked_wd_id = ""
        linked_wd_rid = ""
        if tx_id in by_txid:
            linked_wd_id, linked_wd_rid = by_txid[tx_id]
        else:
            fk = (a, r_ym, r_dt, amt)
            cands = by_fuzzy.get(fk)
            if cands:
                idx = fuzzy_used.get(fk, 0)
                if idx < len(cands):
                    linked_wd_id, linked_wd_rid = cands[idx]
                    fuzzy_used[fk] = idx + 1

        is_linked = bool(linked_wd_rid)
        total_all += 1
        if is_linked:
            linked_count += 1
        else:
            unlinked_count += 1
            unlinked_amt += amt

        if only_unlinked and is_linked:
            continue
        if ym and r_ym != ym:
            continue
        if batch and r_batch != batch:
            continue
        if status and r_status != status:
            continue
        if acct and acct not in a.lower():
            continue

        si = shop_info.get(a) or {}
        items.append({
            "_rid": r.get("record_id") or "",
            "tx_id": tx_id,
            "acct": a,
            "shop_no": si.get("shop_no", ""),
            "shop_status": si.get("status", ""),
            "op": si.get("op", ""),
            "bank": si.get("bank", ""),
            "bank_acct": si.get("bank_acct", ""),
            "holder": si.get("holder", ""),
            "ym": r_ym,
            "batch": r_batch,
            "date": r_dt,
            "amt": amt,
            "status": r_status,
            "desc": r_desc,
            "linked": is_linked,
            "linked_wd_id": linked_wd_id,
            "linked_wd_rid": linked_wd_rid,
        })

    # 未核銷排前面，同組內日期新到舊
    items.sort(key=lambda x: (1 if x["linked"] else 0, -int(re.sub(r"[^0-9]", "", x["date"] or "") or "0"), x["acct"]))

    filtered_amt = round(sum(x["amt"] for x in items), 2)
    return {
        "ok": True,
        "items": items,
        "summary": {
            "total_all": total_all,
            "unlinked_count": unlinked_count,
            "unlinked_amt": round(unlinked_amt, 2),
            "linked_count": linked_count,
            "filtered_count": len(items),
            "filtered_amt": filtered_amt,
        },
        "yms": sorted(all_yms, reverse=True),
        "batches": sorted(all_batches, key=_batch_sort_key),
        "statuses": sorted(all_statuses),
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def convert_wallet_to_withdraw(td_rids):
    """將勾選的錢包提款明細批次轉換寫入「16 提領明細」（具冪等去重與關帳鎖定保護）。"""
    if not td_rids or not isinstance(td_rids, list):
        return {"ok": False, "error": "請至少勾選一筆錢包提款紀錄"}
    want = {str(x).strip() for x in td_rids if str(x).strip()}
    if not want:
        return {"ok": False, "error": "請至少勾選一筆錢包提款紀錄"}

    raw = _batch_raw(force=True)
    banks = V.all_records(_B(), _T("bank"), 200, 100000, 1)
    shop_info = _build_shop_enrich_maps(raw["shops"], raw["pers"], banks)

    wds = raw["wds"]
    existing_txids = {V.s(w.get("來源交易識別")) for w in wds if V.s(w.get("來源交易識別"))}
    max_no = 0
    for w in wds:
        m = re.match(r"^WD-(\d+)$", V.s(w.get("提領識別碼")))
        if m:
            max_no = max(max_no, int(m.group(1)))

    to_create = []
    created_ids = []
    skipped = 0
    total_amt = 0.0
    td_by_rid = {r["record_id"]: r for r in raw["tds"] if r.get("record_id")}

    for rid in td_rids:
        r = td_by_rid.get(rid)
        if not r:
            skipped += 1
            continue
        try:
            raw_amt = float(V.cell(r.get("金額")) or 0)
        except Exception:
            raw_amt = 0.0
        amt = round(abs(raw_amt), 2)
        if amt <= 0:
            skipped += 1
            continue
        a = V.s(r.get("賣家帳號"))
        r_ym = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        r_dt = _ymd(r.get("交易日期"))
        tx_id = V.s(r.get("交易識別")) or f"{a}_{r_dt}_{amt}"
        if tx_id in existing_txids:
            skipped += 1
            continue
        existing_txids.add(tx_id)

        max_no += 1
        wd_id = f"WD-{max_no}"
        si = shop_info.get(a) or {}
        dt_slash = r_dt.replace("-", "/") if r_dt else time.strftime("%Y/%m/%d")
        r_batch = V.s(r.get("批次")) or "第一批"
        r_status = V.s(r.get("狀態"))
        r_desc = V.s(r.get("描述"))

        fields = {
            "提領識別碼": wd_id,
            "賣場帳號": a,
            "提款日期": dt_slash,
            "結算年月KEY": r_ym,
            "批次選擇": r_batch,
            "提款金額": amt,
            "手續費": 0,
            "來源交易識別": tx_id,
            "備註": f"錢包報表一鍵轉入（{r_status or r_desc or '自動提款'}）",
        }
        if si.get("bank"):
            fields["銀行名稱"] = si["bank"]
        if si.get("holder"):
            fields["銀行戶名"] = si["holder"]
        if si.get("bank_acct"):
            fields["銀行帳號"] = si["bank_acct"]
        if si.get("op"):
            fields["營運商"] = si["op"]
        if si.get("rid"):
            fields["關聯：賣場"] = [si["rid"]]

        to_create.append(fields)
        created_ids.append(wd_id)
        total_amt += amt

    if not to_create:
        return {
            "ok": True,
            "created": 0,
            "skipped": skipped,
            "total_amt": 0.0,
            "ids": [],
            "message": "所選紀錄皆已轉換過或無有效金額，本次未新增。",
        }

    # 寫入 PostgreSQL（pg_db.batch_create 會自動檢查月度關帳鎖定並寫入稽核紀錄）
    rids = DB.batch_create(_B(), _T("T_WD"), to_create)
    _cache_clear("withdraw", "batch", "fund_alerts")
    return {
        "ok": True,
        "created": len(rids),
        "skipped": skipped,
        "total_amt": round(total_amt, 2),
        "ids": created_ids,
        "record_ids": rids,
    }


def fetch_fund_alerts(idle_days=15, force=False):
    """資金滯留與高風險賣場警報（凍結／異常／終止仍有餘額 ＋ 正常賣場超期未提領）。"""
    b = _B()
    try:
        idle_days = max(1, min(365, int(idle_days or 15)))
    except Exception:
        idle_days = 15

    ck = f"fund_alerts:{idle_days}"
    cached = _cache_get(ck, force)
    if cached is not None:
        return cached

    epoch = _cache_version()
    try:
        raw = _batch_raw(force)
        banks = V.all_records(b, _T("bank"), 200, 100000, 1)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    shops = raw["shops"]
    tds = raw["tds"]
    wds = raw["wds"]
    shop_info = _build_shop_enrich_maps(shops, raw["pers"], banks)
    ob_all = compute_opening_balances(shops, tds, wds, target_ym="999999")

    # 統計各賣場累計錢包入款、累計提領、最近錢包日、最近提領日
    in_sum = {}
    wd_sum = {}
    last_wlt_dt = {}
    last_wd_dt = {}
    shop_open_ym = {a: (ob_all.get(a) or {}).get("open_ym", "") for a in ob_all}

    for r in tds:
        a = V.s(r.get("賣家帳號"))
        m = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        if not a:
            continue
        oy = shop_open_ym.get(a, "")
        if oy and m and m < oy:
            continue
        try:
            v = float(V.cell(r.get("金額")) or 0)
        except Exception:
            v = 0.0
        in_sum[a] = in_sum.get(a, 0.0) + (-v)
        d = _ymd(r.get("交易日期"))
        if d and d > last_wlt_dt.get(a, ""):
            last_wlt_dt[a] = d

    for r in wds:
        a = V.s(r.get("賣場帳號"))
        m = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        if not a:
            continue
        oy = shop_open_ym.get(a, "")
        if oy and m and m < oy:
            continue
        try:
            v = float(V.cell(r.get("提款金額")) or 0) + float(V.cell(r.get("手續費")) or 0)
        except Exception:
            v = 0.0
        wd_sum[a] = wd_sum.get(a, 0.0) + v
        d = _ymd(r.get("提款日期"))
        if d and d > last_wd_dt.get(a, ""):
            last_wd_dt[a] = d

    today = datetime.date.today()

    def _days_since(ymd_str):
        if not ymd_str or len(ymd_str) < 10:
            return None
        try:
            dt = datetime.date.fromisoformat(ymd_str[:10].replace("/", "-"))
            return max(0, (today - dt).days)
        except Exception:
            return None

    items = []
    risk_count = 0
    risk_amt = 0.0
    frozen_count = 0
    frozen_amt = 0.0
    idle_count = 0
    idle_amt = 0.0

    for a, info in ob_all.items():
        bal = round(float(info.get("opening") or 0.0), 2)
        if bal <= 0.005:
            continue
        si = shop_info.get(a) or {}
        st = si.get("status") or "正常"
        lw_wd = last_wd_dt.get(a, "")
        lw_wlt = last_wlt_dt.get(a, "")
        ref_dt = lw_wd or lw_wlt
        days = _days_since(ref_dt)
        is_risk = st not in ("正常", "")
        is_idle = (not is_risk) and (days is not None and days >= idle_days)
        if not (is_risk or is_idle):
            continue

        if is_risk:
            risk_count += 1
            risk_amt += bal
            if "凍結" in st or "異常" in st:
                frozen_count += 1
                frozen_amt += bal
            kind = "risk"
            reason = f"賣場狀態「{st}」但仍有未提領餘額"
        else:
            idle_count += 1
            idle_amt += bal
            kind = "idle"
            reason = (
                f"距上次提領已 {days} 天" if lw_wd
                else f"尚未有提領紀錄（最近入款已 {days} 天）"
            )

        items.append({
            "kind": kind,
            "acct": a,
            "shop_rid": si.get("rid", ""),
            "shop_no": si.get("shop_no", ""),
            "status": st,
            "op": si.get("op", ""),
            "bank": si.get("bank", ""),
            "balance": bal,
            "open_base": round(float(info.get("open_base") or 0.0), 2),
            "total_in": round(in_sum.get(a, 0.0), 2),
            "total_wd": round(wd_sum.get(a, 0.0), 2),
            "last_wd_date": lw_wd,
            "last_wlt_date": lw_wlt,
            "days_idle": days,
            "reason": reason,
        })

    items.sort(key=lambda x: (0 if x["kind"] == "risk" else 1, -x["balance"], x["acct"]))

    out = {
        "ok": True,
        "idle_days": idle_days,
        "summary": {
            "risk_count": risk_count,
            "risk_amt": round(risk_amt, 2),
            "frozen_count": frozen_count,
            "frozen_amt": round(frozen_amt, 2),
            "idle_count": idle_count,
            "idle_amt": round(idle_amt, 2),
            "total_count": risk_count + idle_count,
            "total_amt": round(risk_amt + idle_amt, 2),
        },
        "items": items,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put(ck, out, expected_epoch=epoch)


def fetch_rates(force=False):
    """讀取「匯率參數」表（t_rate），供前端檢視、篩選與增刪改。"""
    b = _B()
    cached = _cache_get("rates", force)
    if cached is not None:
        return cached
    try:
        recs = V.all_records(b, _T("T_RATE"), 200, 100000, 1)
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}

    items = []
    max_no = 0
    for r in recs:
        no_raw = V.s(r.get("記錄號碼"))
        try:
            no_int = int(no_raw) if no_raw else 0
        except ValueError:
            no_int = 0
        if no_int > max_no:
            max_no = no_int
        rv = V.s(r.get("實際結算匯率")) or V.s(r.get("定期報表匯率")) or V.s(r.get("匯率"))
        try:
            rate_num = float(rv) if rv != "" else 0.0
        except ValueError:
            rate_num = 0.0
        qv = V.s(r.get("即期牌告匯率"))
        try:
            quoted_num = float(qv) if qv != "" else 0.0
        except ValueError:
            quoted_num = 0.0
        start_ymd = _ymd(r.get("起算日")).replace("/", "-")
        end_ymd = _ymd(r.get("結算日")).replace("/", "-")
        ym = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        if not ym and start_ymd:
            ym = start_ymd.replace("-", "")[:6]
        start_key = re.sub(r"[^0-9]", "", V.s(r.get("開始日期KEY")))[:8] or start_ymd.replace("-", "")
        upd = V.s(r.get("更新時間")) or V.s(r.get("建立時間"))
        if "T" in upd:
            upd = upd.replace("T", " ")[:19]
        items.append({
            "_rid": r["record_id"],
            "no": no_int,
            "no_str": no_raw or str(no_int or ""),
            "ym": ym,
            "start": start_ymd,
            "end": end_ymd,
            "start_key": start_key,
            "quoted_rate": quoted_num,
            "quoted_str": qv or "",
            "rate": rate_num,
            "rate_str": rv or "0",
            "note": V.s(r.get("備註")),
            "creator": V.s(r.get("更新人")) or V.s(r.get("建立人")),
            "updated_at": upd,
        })

    items.sort(key=lambda x: (x["ym"] or "", x["start_key"] or "", x["no"]), reverse=True)
    yms = sorted({x["ym"] for x in items if x["ym"]}, reverse=True)
    latest = next((x for x in items if x["rate"] > 0), None) or (items[0] if items else None)

    out = {
        "ok": True,
        "items": items,
        "count": len(items),
        "yms": yms,
        "max_no": max_no,
        "latest": latest,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put("rates", out)


def fetch_taishin_cny_rate():
    """即時抓取台新銀行官方牌告匯率（人民幣 CNY：即期／現金買賣價，預設採現金賣出價）。"""
    url = "https://www.taishinbank.com.tw/eServiceA/transactionrate/transactionrateExport.jsp?no=5"
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept-Language": "zh-TW,zh;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
    except Exception as e:
        return {"ok": False, "error": f"無法連線台新銀行匯率服務：{e}"}

    lines = re.findall(r"document\.writeln\('(.*)'\);", txt)
    html_body = "\n".join(lines).replace(r"\/", "/").replace(r"\'", "'").replace(r'\"', '"')

    # 解析牌告時間
    tm_m = re.search(r"(20\d{2}[/-]\d{1,2}[/-]\d{1,2}\s+\d{1,2}:\d{2}:\d{2})", html_body)
    quoted_at = tm_m.group(1) if tm_m else time.strftime("%Y/%m/%d %H:%M:%S")

    # 解析人民幣 CNY 橫列（台新表格依序為：即期買入、即期賣出、現金買入、現金賣出）
    nums = None
    for tr in re.findall(r"<tr[^>]*>.*?</tr>", html_body, flags=re.S | re.I):
        if "CNY" not in tr and "\\u4EBA\\u6C11\\u5E63" not in tr and "人民幣" not in tr:
            continue
        cells = [
            re.sub(
                r"\s+",
                " ",
                re.sub(r"<[^>]+>", " ", re.sub(r"<label[^>]*>.*?</label>", " ", td, flags=re.S | re.I)),
            ).strip()
            for td in re.findall(r"<t[dh][^>]*>.*?</t[dh]>", tr, flags=re.S | re.I)
        ]
        parsed = []
        for c in cells:
            m = re.search(r"(?<!\d)(\d+\.\d+)(?!\d)", c)
            if not m:
                continue
            v = float(m.group(1))
            if 1.0 < v < 20.0:
                parsed.append(v)
        if len(parsed) >= 4:
            nums = parsed[:4]
            break

    if not nums:
        return {"ok": False, "error": "台新銀行回傳頁面格式異常，無法解析人民幣（CNY）牌告匯率"}

    spot_buy, spot_sell, cash_buy, cash_sell = nums
    return {
        "ok": True,
        "bank": "台新銀行",
        "currency": "CNY",
        "quoted_at": quoted_at,
        "spot_buy": spot_buy,
        "spot_sell": spot_sell,
        "cash_buy": cash_buy,
        "cash_sell": cash_sell,
        "recommended": cash_sell,
        "recommended_label": "現金賣出價",
        "source_url": url,
    }


# ---------- 營運商匯差解析與歷史月份回溯重算 ----------

def _month_end_iso(ym):
    m = re.sub(r"[^0-9]", "", str(ym or ""))[:6]
    if len(m) != 6:
        return ""
    y, mo = int(m[:4]), int(m[4:6])
    if mo < 1 or mo > 12:
        return ""
    if mo == 12:
        nxt = datetime.date(y + 1, 1, 1)
    else:
        nxt = datetime.date(y, mo + 1, 1)
    return (nxt - datetime.timedelta(days=1)).strftime("%Y-%m-%d")


def _build_rate_periods(rate_recs):
    """將 t_rate 原始紀錄轉為排序後時段清單與 {ym: latest_rate}。"""
    rate_periods = []
    for r in (rate_recs or []):
        ym = re.sub(r"[^0-9]", "", V.s(r.get("結算年月KEY")))[:6]
        val = _fnum(r.get("實際結算匯率") or r.get("定期報表匯率") or r.get("匯率"))
        if val <= 0:
            continue
        st_d = _ymd(r.get("起算日")).replace("/", "-")
        ed_d = _ymd(r.get("結算日")).replace("/", "-")
        if not ym and st_d:
            ym = st_d.replace("-", "")[:6]
        try:
            no_int = int(V.s(r.get("記錄號碼")) or 0)
        except ValueError:
            no_int = 0
        rate_periods.append({
            "no": no_int,
            "ym": ym,
            "start": st_d,
            "end": ed_d,
            "rate": round(val, 4),
        })
    rate_periods.sort(key=lambda x: (x["ym"] or "", x["start"] or "", x["no"]), reverse=True)
    rates = {}
    for rp in rate_periods:
        if rp["ym"] and rp["ym"] not in rates:
            rates[rp["ym"]] = rp["rate"]
    return rate_periods, rates


def resolve_base_rate(dt_str, ym_str, rate_periods, rates_by_ym=None):
    """依日期區間或年月解析 t_rate 實際結算匯率。"""
    dt = str(dt_str or "").strip().replace("/", "-")[:10]
    ym = re.sub(r"[^0-9]", "", str(ym_str or ""))[:6] or (dt.replace("-", "")[:6] if len(dt) >= 7 else "")
    ps = rate_periods or []
    if len(dt) == 10:
        for p in ps:
            if p.get("start") and p.get("end") and p["start"] <= dt <= p["end"] and p.get("rate", 0) > 0:
                return float(p["rate"]), f"時段 {p['start']} ~ {p['end']}"
    rm = rates_by_ym or {}
    if ym and rm.get(ym, 0) > 0:
        return float(rm[ym]), f"月份 {ym[:4]}-{ym[4:]} 最新"
    if ps and ps[0].get("rate", 0) > 0:
        return float(ps[0]["rate"]), f"最新有效實際結算匯率（{ps[0].get('start') or ps[0].get('ym')}）"
    return 0.0, "無實際結算匯率"


def resolve_operator_spread(op_name, dt_str, ym_str, spreads):
    """依營運商與日期（或年月月底）查詢當下生效的固定加點匯差規則。"""
    op = str(op_name or "").strip()
    if not op or not spreads:
        return 0.0, None
    dt = str(dt_str or "").strip().replace("/", "-")[:10]
    if len(dt) != 10:
        dt = _month_end_iso(ym_str) or time.strftime("%Y-%m-%d")
    matches = []
    for sp in spreads:
        if sp.get("op_name") != op:
            continue
        ef = str(sp.get("effective_from") or "")[:10]
        et = str(sp.get("effective_to") or "")[:10]
        if ef and ef <= dt and (not et or dt <= et):
            matches.append(sp)
    if not matches:
        return 0.0, None
    matches.sort(key=lambda x: (x.get("effective_from") or "", x.get("updated_at") or "", x.get("record_id") or ""), reverse=True)
    best = matches[0]
    return float(best.get("spread") or 0.0), best


def resolve_effective_rate(op_name, dt_str, ym_str, rate_periods, spreads, rates_by_ym=None):
    """統一計算真實結算匯率 = 實際結算匯率 + 營運商固定加點匯差。"""
    base_rate, base_src = resolve_base_rate(dt_str, ym_str, rate_periods, rates_by_ym)
    spread, rule = resolve_operator_spread(op_name, dt_str, ym_str, spreads)
    eff = round(base_rate + spread, 4) if base_rate > 0 else 0.0
    if rule:
        sp_txt = f"{spread:+.4f}".rstrip("0").rstrip(".") if spread != 0 else "0"
        src = f"{base_src} · 實際結算匯率 {base_rate:g} {sp_txt} 匯差"
    else:
        src = f"{base_src} · 匯差 0（未設定）"
    return {
        "base_rate": round(base_rate, 4) if base_rate > 0 else 0.0,
        "spread": round(spread, 6),
        "rate": eff,
        "base_source": base_src,
        "source": src,
        "rule_id": rule["record_id"] if rule else "",
        "effective_from": rule["effective_from"] if rule else "",
        "effective_to": rule["effective_to"] if rule else "",
        "rule_note": rule.get("note", "") if rule else "",
    }


def fetch_operator_spreads(force=False):
    """回傳營運商匯差規則清單、全系統營運商即時試算總覽，以及當前基準匯率。"""
    b = _B()
    cached = _cache_get("op_spreads", force)
    if cached is not None:
        return cached
    with ThreadPoolExecutor(max_workers=4) as ex:
        f_pers = ex.submit(V.all_records, b, _T("person"), 200, 5000, 1)
        f_exp = ex.submit(V.all_records, b, _T("T_EXP"), 200, 50000, 1)
        f_rate = ex.submit(V.all_records, b, _T("T_RATE"), 200, 10000, 1)
        f_spr = ex.submit(DB.list_operator_spreads, b)
        pers_recs = f_pers.result()
        exp_recs = f_exp.result()
        rate_recs = f_rate.result()
        spreads = f_spr.result()

    rate_periods, rates_by_ym = _build_rate_periods(rate_recs)
    today_iso = time.strftime("%Y-%m-%d")
    base_rate, base_src = resolve_base_rate(today_iso, today_iso.replace("-", "")[:6], rate_periods, rates_by_ym)

    op_meta = {}
    for r in pers_recs:
        nm = V.s(r.get("名稱")).strip()
        if not nm:
            continue
        if V.s(r.get("角色")).strip() == "營運商":
            op_meta[nm] = {
                "name": nm,
                "source": "主檔",
                "settle": V.s(r.get("錢包結算方式")).strip(),
                "status": V.s(r.get("合作狀態")).strip(),
            }
    for r in exp_recs:
        nm = V.s(r.get("營運商")).strip()
        if nm and nm not in op_meta:
            op_meta[nm] = {"name": nm, "source": "雜支帳本", "settle": "", "status": ""}
    for sp in spreads:
        nm = sp.get("op_name", "").strip()
        if nm and nm not in op_meta:
            op_meta[nm] = {"name": nm, "source": "匯差規則", "settle": "", "status": ""}

    # 統計各營運商規則筆數
    rule_cnt = {}
    for sp in spreads:
        nm = sp.get("op_name", "")
        rule_cnt[nm] = rule_cnt.get(nm, 0) + 1

    overview = []
    for nm in sorted(op_meta.keys()):
        meta = op_meta[nm]
        eff = resolve_effective_rate(nm, today_iso, today_iso.replace("-", "")[:6], rate_periods, spreads, rates_by_ym)
        overview.append({
            "op_name": nm,
            "source": meta["source"],
            "settle": meta["settle"],
            "status": meta["status"],
            "base_rate": eff["base_rate"],
            "spread": eff["spread"],
            "spread_str": f"{eff['spread']:+.4f}".rstrip("0").rstrip(".") if eff["spread"] != 0 else "0",
            "effective_rate": eff["rate"],
            "effective_from": eff["effective_from"],
            "effective_to": eff["effective_to"],
            "rule_id": eff["rule_id"],
            "rule_note": eff["rule_note"],
            "rule_count": rule_cnt.get(nm, 0),
        })

    out = {
        "ok": True,
        "base_rate": base_rate,
        "base_source": base_src,
        "as_of": today_iso,
        "overview": overview,
        "rules": spreads,
        "configured_count": sum(1 for x in overview if x["rule_id"]),
        "operator_count": len(overview),
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _cache_put("op_spreads", out)


def recalc_expense_rates(op="", ym_from="", ym_to="", apply=False, operator="管理者"):
    """試算或執行「17 雜支帳本」歷史台幣（TW）紀錄之匯率與折合 RMB 回溯重算。"""
    b = _B()
    op_f = (op or "").strip()
    yf = re.sub(r"[^0-9]", "", str(ym_from or ""))[:6]
    yt = re.sub(r"[^0-9]", "", str(ym_to or ""))[:6]
    if yf and yt and yt < yf:
        return {"ok": False, "error": "結束年月不可早於起始年月"}

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_exp = ex.submit(V.all_records, b, _T("T_EXP"), 200, 50000, 1)
        f_rate = ex.submit(V.all_records, b, _T("T_RATE"), 200, 10000, 1)
        f_spr = ex.submit(DB.list_operator_spreads, b)
        f_lock = ex.submit(DB.get_locked_months_set, b)
        exp_recs = f_exp.result()
        rate_recs = f_rate.result()
        spreads = f_spr.result()
        locked_yms = f_lock.result()

    rate_periods, rates_by_ym = _build_rate_periods(rate_recs)

    scanned = 0
    updates = []
    locked_skipped = 0
    locked_hit_yms = set()
    sum_map = {}
    total_old_rmb = 0.0
    total_new_rmb = 0.0

    for r in exp_recs:
        cur = V.s(r.get("幣別")).strip().upper() or "RMB"
        if cur != "TW":
            continue
        r_op = V.s(r.get("營運商")).strip()
        if op_f and r_op != op_f:
            continue
        dt = _ymd(r.get("日期")).replace("/", "-")
        ym = re.sub(r"[^0-9]", "", V.s(r.get("結算年月")))[:6] or re.sub(r"[^0-9]", "", dt)[:6]
        if yf and ym < yf:
            continue
        if yt and ym > yt:
            continue
        amt = round(_fnum(r.get("原幣金額")), 2)
        if amt == 0:
            continue
        scanned += 1

        eff = resolve_effective_rate(r_op, dt, ym, rate_periods, spreads, rates_by_ym)
        if eff["rate"] <= 0:
            continue

        old_rate = round(_fnum(r.get("匯率")), 4)
        old_rmb = round(_fnum(r.get("折合RMB")), 2)
        if not old_rmb and old_rate > 0:
            old_rmb = round(amt / old_rate, 2)
        new_rate = round(eff["rate"], 4)
        new_rmb = round(amt / new_rate, 2)

        total_old_rmb += old_rmb
        total_new_rmb += new_rmb

        changed = (abs(new_rate - old_rate) >= 0.0001) or (abs(new_rmb - old_rmb) >= 0.01)
        if not changed:
            continue
        if ym in locked_yms:
            locked_skipped += 1
            locked_hit_yms.add(ym)
            continue

        updates.append({
            "record_id": r["record_id"],
            "code": V.s(r.get("編號")).strip(),
            "ym": ym,
            "date": dt,
            "op": r_op,
            "amt": amt,
            "old_rate": old_rate,
            "new_rate": new_rate,
            "base_rate": eff["base_rate"],
            "spread": eff["spread"],
            "old_eq_rmb": old_rmb,
            "new_eq_rmb": new_rmb,
            "diff_rmb": round(new_rmb - old_rmb, 2),
        })
        sk = (ym, r_op)
        sm = sum_map.get(sk)
        if not sm:
            sm = {
                "ym": ym,
                "op": r_op,
                "count": 0,
                "old_rmb": 0.0,
                "new_rmb": 0.0,
                "diff_rmb": 0.0,
                "sample_old_rate": old_rate,
                "sample_new_rate": new_rate,
                "sample_spread": eff["spread"],
            }
            sum_map[sk] = sm
        sm["count"] += 1
        sm["old_rmb"] = round(sm["old_rmb"] + old_rmb, 2)
        sm["new_rmb"] = round(sm["new_rmb"] + new_rmb, 2)
        sm["diff_rmb"] = round(sm["new_rmb"] - sm["old_rmb"], 2)

    updates.sort(key=lambda x: (x["ym"], x["date"], x["op"], x["code"]), reverse=True)
    summary_list = sorted(sum_map.values(), key=lambda x: (x["ym"], x["op"]), reverse=True)

    updated_count = 0
    if apply and updates:
        scope_txt = f"營運商={op_f or '全部'}，區間={yf or '最早'}~{yt or '最新'}"
        summary_msg = f"回溯修正雜支匯率（{scope_txt}）：更新 {len(updates)} 筆，折合RMB 差異 {round(total_new_rmb - total_old_rmb, 2):+,.2f}"
        updated_count = DB.batch_update_expense_rates(
            b, updates, operator=operator, summary=summary_msg,
            audit_meta={
                "op": op_f, "ym_from": yf, "ym_to": yt,
                "updated": len(updates),
                "locked_skipped": locked_skipped,
                "old_rmb": round(total_old_rmb, 2),
                "new_rmb": round(total_new_rmb, 2),
                "diff_rmb": round(total_new_rmb - total_old_rmb, 2),
            },
        )
        _cache_clear("expenses", "rates", "op_spreads", "batch")

    return {
        "ok": True,
        "applied": bool(apply),
        "scanned_count": scanned,
        "changed_count": len(updates),
        "updated_count": updated_count,
        "locked_skipped_count": locked_skipped,
        "locked_yms": sorted(locked_hit_yms),
        "total_old_rmb": round(total_old_rmb, 2),
        "total_new_rmb": round(total_new_rmb, 2),
        "diff_rmb": round(total_new_rmb - total_old_rmb, 2),
        "summary_by_ym_op": summary_list,
        "sample_changes": updates[:60],
    }

