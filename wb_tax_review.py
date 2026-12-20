"""稅單的歷史重讀與重傳比對。瀏覽器只送回預覽憑證，不能指定寫入內容。"""
from collections import Counter, OrderedDict
import re
import secrets
import threading
import time
import unicodedata

import v3_common as V
import wb_core as C
from wb_cache import _cache_clear

NAME, CARRIER, TAX_ID = "納稅義務人", "快遞業者", "統一編號"
_lock = threading.Lock()
_scans, _pending = OrderedDict(), OrderedDict()


def _store(pool, base, data, limit):
    token = secrets.token_urlsafe(24)
    now = time.monotonic()
    with _lock:
        while pool and (len(pool) >= limit or next(iter(pool.values()))[0] < now):
            pool.popitem(last=False)
        pool[token] = (now + 86400, base, data)
    return token


def _get(pool, token, consume=False):
    with _lock:
        entry = pool.get(token)
        if not entry or entry[0] < time.monotonic() or entry[1] != C.get_base():
            raise ValueError("預覽已失效或年度已變更，請重新比對")
        if consume:
            del pool[token]
        return entry[2]


def tax_id(value):
    code = unicodedata.normalize("NFKC", V.s(value)).strip()
    return code if re.fullmatch(r"[0-9]{8}", code) else ""


def personal_id(value):
    code = unicodedata.normalize("NFKC", V.s(value)).strip().upper()
    return code if re.fullmatch(r"[A-Z][0-9*]{9}", code) else ""


def mask_id_matches(masked, full):
    m = personal_id(masked)
    u = personal_id(full)
    if not m or not u or "*" in u:
        return False
    return all(mc == "*" or mc == uc for mc, uc in zip(m, u))


def personal_company_index(base):
    """從「01 公司」建立自然人完整身分證清單 [(名稱, 負責人, 完整身分證)]。"""
    out = []
    for r in V.all_records(base, C.tbl("company", base)):
        code = personal_id(r.get("統一編號／身分證字號"))
        if not code or "*" in code:
            continue
        name = chinese_name(r.get("名稱：公司／自然人"))
        boss = chinese_name(r.get("負責人"))
        if name or boss:
            out.append((name, boss, code))
    return out


def resolve_personal_id(masked_pid, taxpayer, personal_companies):
    """將遮罩身分證（如 F******936）依納稅義務人比對 01 公司，唯一命中時回傳完整 10 碼身分證字號。"""
    m = personal_id(masked_pid)
    tp = chinese_name(taxpayer)
    if not m or "*" not in m or not tp or not personal_companies:
        return ""
    matches = {
        full_id
        for (name, boss, full_id) in personal_companies
        if (name == tp or boss == tp) and mask_id_matches(m, full_id)
    }
    return next(iter(matches)) if len(matches) == 1 else ""


def chinese_name(value):
    name = V.s(value).strip()
    if not re.search(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]", name):
        return ""
    return "" if name in {"不詳", "未知", "無", "未填", "待確認", NAME} else name


def company_index(base):
    index = {}
    for r in V.all_records(base, C.tbl("company", base)):
        code = tax_id(r.get("統一編號／身分證字號"))
        name = chinese_name(r.get("名稱：公司／自然人"))
        if code and name:
            index.setdefault(code, set()).add(name)
    return index


def snapshot(r):
    a = C._att_info(r.get("稅單PDF")) or {}
    return {"rid": r.get("record_id"), "no": V.s(r.get("稅單號碼")).strip(),
            "code": tax_id(r.get(TAX_ID)), "pid": personal_id(r.get(TAX_ID)),
            NAME: V.s(r.get(NAME)), CARRIER: V.s(r.get(CARRIER)),
            "file": a.get("name", ""), "token": a.get("token", ""), "files": a.get("n", 0)}


def read_rows(base):
    return [snapshot(r) for r in V.all_records(base, C.tbl("T_TAX", base))]


def by_number(rows):
    out = {}
    for row in rows:
        no = row["no"]
        if no:
            out[no] = None if no in out else row
    return out


def compare(base, row, companies, parsed=None, mode="both", filename="", personal_companies=None):
    """按稅單號碼和統編（或自然人身分證／姓名）核實身分。無法確認的結果不產生可寫入憑證。"""
    is_personal = not row["code"] and bool(row.get("pid") or chinese_name(row[NAME]))
    disp_code = row["code"] or row.get("pid") or ""
    out = {"no": row["no"], "code": disp_code, "file": filename or row["file"]}
    if not row["rid"] or not row["no"] or (not row["code"] and not is_personal):
        return dict(out, error="原紀錄缺少稅單號碼或有效身分資料")
    if mode != "name" and not isinstance(parsed, dict):
        return dict(out, error="未取得有效 PDF 內容")
    if parsed is not None:
        if V.s(parsed.get("稅單號碼")).strip() != row["no"]:
            return dict(out, error="PDF 的稅單號碼與原紀錄不符")
        if is_personal:
            p_pid = personal_id(parsed.get(TAX_ID))
            p_name = chinese_name(parsed.get(NAME))
            if row.get("pid") and p_pid != row["pid"]:
                # 若原紀錄已還原為完整身分證字號，而 PDF 原件仍是遮罩格式，只要符合遮罩規則即視為一致
                if not (p_pid and "*" in p_pid and "*" not in row["pid"] and mask_id_matches(p_pid, row["pid"])):
                    return dict(out, error="PDF 的自然人身分證字號與原紀錄不符")
            if not row.get("pid") and (not p_name or p_name != chinese_name(row[NAME])):
                return dict(out, error="PDF 的自然人姓名與原紀錄不符")
        elif tax_id(parsed.get(TAX_ID)) != row["code"]:
            return dict(out, error="PDF 的稅單號碼或統編與原紀錄不符")
    values = {}
    if is_personal:
        p_pid = personal_id((parsed or {}).get(TAX_ID))
        p_name = chinese_name((parsed or {}).get(NAME)) if mode != "carrier" and mode != "name" else ""
        eff_name = p_name or chinese_name(row[NAME])
        eff_pid = row.get("pid") or p_pid
        unmasked = resolve_personal_id(eff_pid, eff_name, personal_companies) if eff_pid else ""
        if unmasked:
            values[TAX_ID] = unmasked
        elif not row.get("pid") and p_pid:
            values[TAX_ID] = p_pid
        if p_name:
            values[NAME] = p_name
    elif mode != "carrier":
        names = companies.get(row["code"], set())
        if len(names) > 1:
            return dict(out, error="統編對應多個中文名稱，請核對「01 公司」")
        name = next(iter(names), "")
        if not name:
            if mode == "name":
                return dict(out, error="「01 公司」查無對應中文名稱")
            name = chinese_name((parsed or {}).get(NAME))
            if not name:
                return dict(out, error="公司表與 PDF 均無可用中文名稱")
        values[NAME] = name
    if mode != "name":
        carrier = V.s((parsed or {}).get(CARRIER)).strip()
        if not carrier or carrier in (CARRIER, "不詳", "未知", "無", "待確認"):
            return dict(out, error="未識別到快遞業者")
        if len(re.sub(r"\s", "", carrier)) < len(re.sub(r"\s", "", row[CARRIER])):
            return dict(out, error="新識別的快遞業者較短，請人工核對")
        values[CARRIER] = carrier
    def _cur_val(k):
        return (row["code"] or row.get("pid") or "") if k == TAX_ID else row[k].strip()
    changes = {k: v for k, v in values.items() if _cur_val(k) != v}
    if changes:
        if base != C.get_base():
            raise ValueError("帳務年度已切換，請重新比對")
        out["changes"] = [{"field": k, "old": _cur_val(k), "new": v} for k, v in changes.items()]
        out["ticket"] = _store(_pending, base, (row, changes, companies.get(row["code"], set())), 30000)
    return out


def start(body):
    base, year = C.get_base(), str(C.get_year())
    mode = body.get("mode")
    if mode not in ("both", "name", "carrier") or body.get("scope") not in ("page", "year"):
        raise ValueError("請選擇範圍及欄位")
    if body.get("year") and str(body["year"]) != year:
        raise ValueError("帳務年度已切換，請重新整理工作台")
    rows = read_rows(base)
    counts = Counter(r["no"] for r in rows)
    if body["scope"] == "page":
        ids = set(body.get("ids") or [])
        rows = [r for r in rows if r["rid"] in ids]
        if not ids or len(ids) != len(rows):
            raise ValueError("當頁資料為空或已變動，請重新整理")
    companies = company_index(base) if mode != "carrier" else {}
    personal_companies = personal_company_index(base) if mode != "carrier" else []
    if base != C.get_base():
        raise ValueError("帳務年度已切換，請重新比對")
    scan = _store(_scans, base, (base, rows, counts, companies, personal_companies, mode), 8)
    return {"ok": True, "scan": scan, "total": len(rows), "year": year}


def step(body, fetch, parse):
    base, rows, counts, companies, personal_companies, mode = _get(_scans, body.get("scan"))
    offset = body.get("offset")
    if type(offset) is not int or not 0 <= offset <= len(rows):
        raise ValueError("進度無效")
    part = rows[offset:offset + (200 if mode == "name" else 5)]
    items = []
    fetch_fails = 0
    for row in part:
        if C.get_base() != base:
            raise ValueError("帳務年度已切換，請重新比對")
        item = {"no": row["no"], "code": row["code"] or row.get("pid") or "", "file": row["file"]}
        has_id = bool(row["code"] or row.get("pid") or chinese_name(row[NAME]))
        if not row["no"] or not has_id or not row["rid"]:
            item["error"] = "原紀錄缺少稅單號碼或有效身分資料"
        elif counts[row["no"]] != 1:
            item["error"] = "稅單號碼重複，請人工核對"
        elif mode != "name" and (not row["token"] or row["files"] != 1):
            item["error"] = "缺少 PDF 或有多份附件"
        else:
            parsed = None
            if mode != "name":
                try:
                    path = fetch(C.tbl("T_TAX", base), row["rid"], row["token"], row["file"])
                except Exception:
                    path = None
                if not path:
                    fetch_fails += 1
                    if fetch_fails >= 3:
                        raise ValueError("本機檔案庫連續缺少多份稅單 PDF 原件（若剛從 Lark 搬遷，請先補下載尚未歸檔的 PDF 原件）")
                    item["error"] = "本機檔案庫找不到 PDF 原件，保留原資料"
                else:
                    fetch_fails = 0
                    try:
                        parsed, _ = parse(path)
                    except Exception:
                        item["error"] = "PDF 解析失敗，保留原資料"
            if "error" not in item:
                item = compare(base, row, companies, parsed, mode, personal_companies=personal_companies)
        if item.get("error") or item.get("ticket"):
            items.append(item)
    return {"ok": True, "items": items, "offset": offset + len(part)}


def apply(body):
    """外層持有稅單寫入鎖，每次確認前重讀原紀錄並檢查預覽版本。"""
    keys = body.get("tickets")
    if body.get("confirmed") is not True or not isinstance(keys, list) or not keys:
        raise ValueError("請先預覽並勾選要更新的稅單")
    base = C.get_base()
    plans = [_get(_pending, key) for key in keys]
    if len({r["rid"] for r, _, _ in plans}) != len(plans):
        raise ValueError("同一張稅單有多份預覽，請只勾選一份")
    fresh = by_number(read_rows(base))
    companies = company_index(base) if any(NAME in changes for _, changes, _ in plans) else {}
    updates, results = {}, {}
    for key, (row, changes, names) in zip(keys, plans):
        if fresh.get(row["no"]) != row:
            results[key] = "原紀錄已變更或號碼重複，請重新比對"
        elif NAME in changes and companies.get(row["code"], set()) != names:
            results[key] = "公司名稱已變更，請重新比對"
        elif not changes or set(changes) - {NAME, CARRIER, TAX_ID} or not all(changes.values()):
            raise ValueError("預覽欄位無效")
        else:
            updates[key] = (row["rid"], changes)
    if base != C.get_base():
        raise ValueError("帳務年度已切換，請重新比對")
    # 僅立即消耗已核對未通過的預覽；待送出的批次改於實際送出前逐批消耗，未送出的項目保留可重試。
    for key in list(results):
        _get(_pending, key, consume=True)
    retryable = []
    try:
        pending = list(updates)
        for pos in range(0, len(pending), 100):
            chunk = pending[pos:pos + 100]
            if base != C.get_base():
                retryable = pending[pos:]
                results.update(dict.fromkeys(retryable, "帳務年度已切換，未送出"))
                break
            for key in chunk:
                _get(_pending, key, consume=True)
            try:
                V.batch_update(base, C.tbl("T_TAX", base), dict(updates[t] for t in chunk))
                results.update(dict.fromkeys(chunk, ""))
            except Exception:
                results.update(dict.fromkeys(chunk, "寫入結果未確認，請重新比對"))
                retryable = pending[pos + 100:]
                results.update(dict.fromkeys(retryable, "尚未送出，可直接重試"))
                break
    finally:
        if updates:
            _cache_clear("tax", "taxstat", "tax_nos")
    return {"ok": True, "results": results, "updated": sum(not e for e in results.values()),
            "retryable": retryable}

