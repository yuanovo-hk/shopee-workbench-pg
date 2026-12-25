# -*- coding: utf-8 -*-
"""進帳報表四個 sheet 的解析與寫入（供上傳流程與 CLI 共用）

Excel 進帳報表的 4 個 sheet → PostgreSQL 4 張業務表：
    Summary            → Summary（由 v3_import_income 負責）
    Income             → Income（訂單級明細）
    Service Fee Details→ Service Fee Details（一行一訂單，四方案欄＋費用合計）
    Adjustment         → Adjustment（表頭）＋ Adjustment Detail（明細）

解析規則沿用既有一次性腳本，不重寫：
    v3_build_income_detail.do_import   （Income 表頭第 6 列、資料第 7 列起、ALIAS）
    _v3/rebuild_fee.py                 （Service Fee 表頭第 2 列、FEEMAP）
    _v3/write_adj.py                   （Adjustment 找表頭列、明細 7 欄）

去重鍵（用現有欄位，不新增）：
    Income             賣家帳號 + 期間起 + 訂單編號 + 序號
    Service Fee        賣家帳號 + 期間起 + 訂單編號
    Adjustment         賣家帳號 + 期間起
    Adjustment Detail  識別 = {帳號}_{期間起}_{序號}
"""
import os, re
from datetime import datetime, date

import openpyxl
import pg_db as DB
import v3_common as V

# Income sheet 欄名 → 標準名（報表版本差異）
ALIAS = {
    "賣家負擔優惠券": "賣場優惠券",
    "賣家負擔蝦幣回饋券": "賣家蝦幣回饋券",
    "賣家蝦皮補貼金額": "蝦皮補貼金額",
    "賣家蝦幣回饋金": "賣家蝦幣回饋券",
    "蝦皮補貼": "蝦皮補貼金額",
}

# Service Fee 方案欄（Excel 標題關鍵字 → 資料庫欄位；蝦幣回饋須在免運及進階賣家專案之前，避免減免0.5%括號字樣誤命中）
FEEMAP = {
    "免運補貼": "免運補貼方案(長期版) 7% 服務費",
    "蝦幣回饋": "蝦幣回饋專案(長期版5倍) 1.5%",
    "免運及進階賣家專案": "免運及進階賣家專案 6% 服務費",
    "物流隱碼": "物流隱碼服務費",
    "環保無包裝": "蝦皮店到店-環保無包裝訂單處理費",
    "預購訂單": "預購訂單服務費",
}

DATE_COLS = {"訂單成立日期", "錢包入帳日期", "撥款日期"}
NUM_COLS = {
    "序號", "商品原價", "賣場商品促銷折扣", "退款金額", "蝦皮補貼金額", "賣場優惠券",
    "賣家蝦幣回饋券", "買家支付運費", "蝦皮補助運費", "蝦皮代付運費", "退貨運費",
    "分期付款期數", "金流與系統處理費率", "AMS推廣費用", "成交手續費", "其他服務費",
    "金流與系統處理費", "錢包入帳金額", "損失賠償", "賣場運費補助(參考用)",
}


def dstr(x):
    if x is None or x == "":
        return None
    if isinstance(x, (datetime, date)):
        return f"{x.year}/{x.month:02d}/{x.day:02d}"
    s = str(x).strip()
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    return f"{m.group(1)}/{int(m.group(2)):02d}/{int(m.group(3)):02d}" if m else None


def clr(x):
    """清掉 Excel 文字儲存格常見的前導 apostrophe"""
    return str(x).strip().lstrip("'") if isinstance(x, str) else x


def ym_of(sd):
    return sd[:7].replace("/", "") if sd else None


# ------------------------------------------------------------------ 解析
def parse(path):
    """解析一份進帳 xlsx 的 Income / Service Fee / Adjustment 三個 sheet。

    回傳 (data, err)。data = {acct, start, end, ym, income[], fee[], adj_total, adj_rows[]}
    """
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:
        return None, f"無法開啟：{str(e)[:80]}"
    try:
        if "Summary" not in wb.sheetnames:
            return None, f"無 Summary sheet（實際：{wb.sheetnames}）"

        ws = wb["Summary"]
        acct = ws.cell(row=6, column=2).value
        if not acct:
            return None, "Summary B6 賣家帳號空白"
        acct = str(acct).strip()
        sd = dstr(ws.cell(row=10, column=2).value)
        ed = dstr(ws.cell(row=11, column=2).value)
        if not sd:
            return None, "Summary B10 開始日期空白"

        out = {"acct": acct, "start": sd, "end": ed, "ym": ym_of(sd),
               "file": os.path.basename(path),
               "income": [], "fee": [], "adj_total": None, "adj_rows": []}

        # ---- Income：表頭第 6 列、資料第 7 列起
        if "Income" in wb.sheetnames:
            wi = wb["Income"]
            hdr = [c.value for c in wi[6]]
            idx = {h: i for i, h in enumerate(hdr) if h}
            for src, dst in ALIAS.items():
                if src in idx and dst not in idx:
                    idx[dst] = idx[src]
            if "訂單編號" in idx:
                for r in wi.iter_rows(min_row=7, values_only=True):
                    if not r or not r[idx["訂單編號"]]:
                        continue
                    row = {}
                    for name, i in idx.items():
                        if name in ("序號",) or name not in (NUM_COLS | DATE_COLS |
                                                             {"訂單編號", "退款編號", "買家帳號",
                                                              "買家付款方式", "撥款來源", "優惠代碼"}):
                            continue
                        v = r[i] if i < len(r) else None
                        if v is None or v == "":
                            continue
                        if name in DATE_COLS:
                            dv = dstr(v)
                            if dv:
                                row[name] = dv
                        elif name in NUM_COLS:
                            try:
                                row[name] = float(v)
                            except Exception:
                                pass
                        else:
                            row[name] = clr(v)
                    if "序號" in idx:
                        try:
                            row["序號"] = float(r[idx["序號"]])
                        except Exception:
                            pass
                    row["訂單編號"] = clr(r[idx["訂單編號"]])
                    out["income"].append(row)
            else:
                out["income_err"] = "Income 表頭找不到「訂單編號」"

        # ---- Service Fee Details：表頭第 2 列、資料第 3 列起
        if "Service Fee Details" in wb.sheetnames:
            wf = wb["Service Fee Details"]
            hdr = [c.value for c in wf[2]]
            cols = {}
            for j, h in enumerate(hdr):
                if not isinstance(h, str):
                    continue
                for k, field in FEEMAP.items():
                    if k in h:
                        cols.setdefault(field, []).append(j)
                        break
            for r in wf.iter_rows(min_row=3, values_only=True):
                if not r or not r[1]:
                    continue
                row = {"訂單編號": clr(r[1])}
                s = 0.0
                for field, js in cols.items():
                    has_v, fsum = False, 0.0
                    for j in js:
                        v = r[j] if j < len(r) else None
                        if isinstance(v, (int, float)):
                            fsum += float(v)
                            has_v = True
                    if has_v:
                        row[field] = fsum
                        s += fsum
                row["費用合計"] = s
                out["fee"].append(row)

        # ---- Adjustment：找「累計帳款調整」與明細表頭
        if "Adjustment" in wb.sheetnames:
            wa = wb["Adjustment"]
            for r in wa.iter_rows(min_row=1, max_row=25, values_only=True):
                if r and clr(r[0]) == "累計帳款調整":
                    for v in r[1:]:
                        if isinstance(v, (int, float)):
                            out["adj_total"] = float(v)
                            break
                    break
            hdr_row = None
            for i, r in enumerate(wa.iter_rows(min_row=1, max_row=25, values_only=True), 1):
                if r and clr(r[0]) == "序號" and len(r) > 2 and "帳款調整" in str(r[1]):
                    hdr_row = i
            if hdr_row:
                for r in wa.iter_rows(min_row=hdr_row + 1, values_only=True):
                    if not r or not isinstance(r[0], (int, float)):
                        continue
                    out["adj_rows"].append({
                        "序號": float(r[0]),
                        "撥款日期": dstr(r[1]),
                        "調整種類描述": clr(r[2]),
                        "調整原因": clr(r[3]),
                        "金額": float(r[4]) if isinstance(r[4], (int, float)) else 0.0,
                        "相關訂單編號": clr(r[5]),
                        "錢包入帳日期": dstr(r[6]),
                    })
        return out, None
    finally:
        wb.close()


# ------------------------------------------------------------------ 寫入
def _cols(base, tid):
    # 排除 formula/lookup 等唯讀欄位：若 payload 剛好帶了同名鍵，
    # 「k in cols」會放行並讓整批寫入失敗（2026-12-10 加 KEY 公式欄後有此風險）。
    ro = {"formula", "lookup", "auto_number", "created_time", "modified_time"}
    return {f["name"] for f in V.field_list(base, tid)
            if str(f.get("type") or "").lower() not in ro and f.get("type") != 20}


def _seq_key(v):
    """正規化序號鍵，避免資料庫字串 '9' 與 Excel 浮點數 9.0 去重比對失敗。"""
    if v in (None, ""):
        return ""
    try:
        f = float(v)
        return str(int(f)) if f.is_integer() else str(f)
    except (TypeError, ValueError):
        return str(v).strip()


def _keep(row, cols):
    return {k: v for k, v in row.items() if k in cols and v is not None}


def collect(paths, base, tables, commit=False, preparsed=None):
    """解析並（可選）寫入 Income / Service Fee / Adjustment(+Detail)（索引批次預取取代全表掃描）。

    tables: {"Summary": tid, "Income": tid, "Service Fee Details": tid,
             "Adjustment": tid, "Adjustment Detail": tid}
    回傳 (ok_list, bad_list, stats)
    """
    ok, bad, parsed = [], [], []
    if preparsed is not None:
        parsed = list(preparsed)
    else:
        for p in paths:
            d, err = parse(p)
            if err:
                bad.append((os.path.basename(p), err))
                continue
            parsed.append(d)

    st = {"income_new": 0, "income_dup": 0, "fee_new": 0, "fee_dup": 0,
          "adj_new": 0, "adj_det_new": 0, "adj_det_dup": 0}
    if not parsed:
        return ok, bad, st

    def d10(v):
        return V.s(v)[:10].replace("-", "/")

    # 僅依本批賣場帳號、訂單編號與調整識別走索引預取，避免全表掃描百萬筆明細
    accts = list(dict.fromkeys(d["acct"] for d in parsed if d.get("acct")))
    inc_orders = [row.get("訂單編號") for d in parsed for row in d["income"] if row.get("訂單編號")]
    fee_orders = [row.get("訂單編號") for d in parsed for row in d["fee"] if row.get("訂單編號")]
    adj_idents = [f"{d['acct']}_{d['start'].replace('/', '')}_{int(row['序號'])}"
                  for d in parsed for row in d["adj_rows"]]

    have_inc = {
        (V.s(r.get("賣家帳號")), d10(r.get("期間起")), V.s(r.get("訂單編號")), _seq_key(V.cell(r.get("序號"))))
        for r in DB.find_income_by_orders(base, inc_orders)
    }
    have_fee = {
        (V.s(r.get("賣家帳號")), d10(r.get("期間起")), V.s(r.get("訂單編號")))
        for r in DB.find_service_fees_by_orders(base, fee_orders)
    }
    exist_adjs = DB.find_adjustments_by_accts(base, accts)
    adj_map = {(V.s(r.get("賣家帳號")), d10(r.get("期間起"))): r["record_id"] for r in exist_adjs}
    have_adj = set(adj_map.keys())
    have_det = DB.find_adjustment_details_by_idents(base, adj_idents)

    inc_cols = _cols(base, tables["Income"])
    fee_cols = _cols(base, tables["Service Fee Details"])
    adj_cols = _cols(base, tables["Adjustment"])
    det_cols = _cols(base, tables["Adjustment Detail"])
    if commit:
        DB.assert_required_upload_tables(
            {
                tables["Income"]: inc_cols,
                tables["Service Fee Details"]: fee_cols,
                tables["Adjustment"]: adj_cols,
                tables["Adjustment Detail"]: det_cols,
            },
            ledger=base,
        )

    sum_idx = {(V.s(r.get("賣場帳號")), d10(r.get("期間起"))): r["record_id"]
               for r in DB.find_income_summaries_by_accts(base, accts)}

    new_inc, new_fee, new_adj, new_det = [], [], [], []
    for d in parsed:
        srid = sum_idx.get((d["acct"], d["start"]))
        d["_sum_rid"] = srid
        d["_inc_new"] = d["_inc_dup"] = 0
        d["_fee_new"] = d["_fee_dup"] = 0
        d["_det_new"] = d["_det_dup"] = 0

        # Income
        for row in d["income"]:
            k = (d["acct"], d["start"], row.get("訂單編號"), _seq_key(row.get("序號")))
            if k in have_inc:
                d["_inc_dup"] += 1
                continue
            have_inc.add(k)
            r = dict(row)
            r.update({"賣家帳號": d["acct"], "期間起": d["start"], "期間迄": d["end"],
                      "來源檔案": d["file"]})
            if srid:
                r["關聯：進帳報表"] = [srid]
            new_inc.append(_keep(r, inc_cols))
            d["_inc_new"] += 1

        # Service Fee
        for row in d["fee"]:
            k = (d["acct"], d["start"], row.get("訂單編號"))
            if k in have_fee:
                d["_fee_dup"] += 1
                continue
            have_fee.add(k)
            r = dict(row)
            r.update({"賣家帳號": d["acct"], "期間起": d["start"], "期間迄": d["end"],
                      "來源檔案": d["file"]})
            if srid:
                r["關聯：進帳報表"] = [srid]
            new_fee.append(_keep(r, fee_cols))
            d["_fee_new"] += 1

        # Adjustment 表頭（累計帳款調整是公式，不寫值）
        akey = (d["acct"], d["start"])
        if d["adj_rows"] or d["adj_total"] is not None:
            if akey not in have_adj:
                have_adj.add(akey)
                r = {"賣家帳號": d["acct"], "期間起": d["start"], "期間迄": d["end"],
                     "來源檔案": d["file"]}
                if srid:
                    r["關聯：進帳報表"] = [srid]
                new_adj.append((akey, _keep(r, adj_cols)))
                st["adj_new"] += 1

        # Adjustment Detail
        for row in d["adj_rows"]:
            ident = f"{d['acct']}_{d['start'].replace('/', '')}_{int(row['序號'])}"
            if ident in have_det:
                d["_det_dup"] += 1
                continue
            have_det.add(ident)
            r = dict(row)
            r.update({"識別": ident, "賣家帳號": d["acct"],
                      "期間起": d["start"], "期間迄": d["end"],
                      "來源檔案": d["file"]})
            new_det.append(_keep(r, det_cols))
            d["_det_new"] += 1

        ok.append(d)

    st["income_new"] = len(new_inc)
    st["income_dup"] = sum(d["_inc_dup"] for d in parsed)
    st["fee_new"] = len(new_fee)
    st["fee_dup"] = sum(d["_fee_dup"] for d in parsed)
    st["adj_det_new"] = len(new_det)
    st["adj_det_dup"] = sum(d["_det_dup"] for d in parsed)

    if not commit:
        return ok, bad, st

    if new_inc:
        V.batch_create(base, tables["Income"], new_inc)
    if new_fee:
        V.batch_create(base, tables["Service Fee Details"], new_fee)
    if new_adj:
        created_adj_ids = V.batch_create(base, tables["Adjustment"], [row for _, row in new_adj])
        for (akey, _), arid in zip(new_adj, created_adj_ids):
            adj_map[akey] = arid
    if new_det:
        for r in new_det:
            a = adj_map.get((r.get("賣家帳號"), r.get("期間起")))
            if a:
                r["關聯：Adjustment"] = [a]
        V.batch_create(base, tables["Adjustment Detail"], new_det)
    return ok, bad, st
