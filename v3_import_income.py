#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""蝦皮進帳報表（Summary）→ 19 進帳報表

來源：蝦皮後台「進帳報表」xlsx，一檔一賣場一期
  [Summary] B6 賣家帳號 / B7 銀行帳號的姓名 / B9 銀行名稱 / B10 從 / B11 至
  金額用標籤取值（見 xlsx_summary.py），不用固定座標

設計重點：**營業額總計(個) 與 全部入帳金額(公) 兩個值都存**，
19 表的「適用營業額」是公式欄位：IF(帳號類型="個人", 個, 公)。
改 05 賣場的進帳彙總類型後自動重算，不必像 Excel 一樣重跑 VBA。

用法：
  python v3_import_income.py <檔案或資料夾>            # 乾跑
  python v3_import_income.py <檔案或資料夾> --commit   # 真寫入
"""
import sys, os, re, glob, argparse, warnings
warnings.filterwarnings("ignore")
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import openpyxl
import pg_db as DB
import v3_common as V
import wb_core
from xlsx_summary import read_meta, read_text_meta, AMOUNT_MAP


def num(x):
    if x is None or x == "":
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).replace(",", "").replace("$", "").replace("NT", "").strip()
    try:
        return float(s)
    except Exception:
        return None


DETAIL_MAP = {
    "商品原價": "商品原價", "賣場商品促銷折扣": "賣場商品促銷折扣", "退款金額": "退款金額",
    "蝦皮補貼金額": "蝦皮補貼金額", "賣家蝦皮補貼金額": "蝦皮補貼金額",
    "賣場優惠券": "賣場優惠券", "賣家負擔優惠券": "賣場優惠券",
    "賣家蝦幣回饋券": "賣家蝦幣回饋券", "賣家負擔蝦幣回饋券": "賣家蝦幣回饋券",
    "賣家負擔共資券": "賣家負擔共資券",
    "賣家負擔蝦幣回饋共資券": "賣家負擔蝦幣回饋共資券",
    "買家支付運費": "買家支付運費", "運費折扣": "運費折扣", "蝦皮補助運費": "蝦皮補助運費",
    "蝦皮代付運費": "蝦皮代付運費", "退貨運費": "退貨運費",
    "AMS推廣費用": "AMS推廣費用", "成交手續費": "成交手續費",
    "其他服務費": "其他服務費", "金流與系統處理費": "金流與系統處理費",
    "賣場運費補助(參考用)": "賣場運費補助(參考用)",
}


def dstr(x):
    if x is None:
        return None
    s = str(x).strip()
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    return f"{m.group(1)}/{int(m.group(2)):02d}/{int(m.group(3)):02d}" if m else None


def ym_of(d):
    return d[:7].replace("/", "") if d else None


def parse(path):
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
            return None, "B6 賣家帳號空白"
        acct = str(acct).strip()

        meta = read_meta(ws)
        tmeta = read_text_meta(ws)
        sd, ed = dstr(tmeta.get("從")), dstr(tmeta.get("至"))
        if not sd or not ed:
            return None, f"期間空白（從={tmeta.get('從')} 至={tmeta.get('至')}）"

        rec = {
            "賣場帳號": acct,
            "期間起": sd, "期間迄": ed,
            "結算年月KEY": ym_of(sd),
            # 2026-12-10 S5：識別鍵統一為 報表識別號（四張表同名）
            "報表識別號": f"INC-{acct}-{ym_of(sd)}",
            "銀行帳號姓名": (str(tmeta.get("銀行帳號的姓名")).strip()
                       if tmeta.get("銀行帳號的姓名") else None),
            "銀行名稱": (str(tmeta.get("銀行名稱")).strip() if tmeta.get("銀行名稱") else None),
        }
        rec["銀行帳號"] = (str(tmeta.get("您綁定的銀行帳號")).strip()
                       if tmeta.get("您綁定的銀行帳號") else None)
        # 明細科目：照 Excel Summary 的 B 欄標籤（含版本別名）
        for rr in ws.iter_rows(min_row=11, max_row=50, values_only=True):
            b = rr[1] if len(rr) > 1 else None
            c = rr[2] if len(rr) > 2 else None
            if isinstance(b, str) and b.strip() in DETAIL_MAP and isinstance(c, (int, float)):
                rec[DETAIL_MAP[b.strip()]] = float(c)

        missing = []
        for field, label in AMOUNT_MAP.items():
            v = num(meta.get(label))
            if v is None:
                missing.append(label)
            rec[field] = v
        if missing:
            return None, f"取不到金額標籤：{missing}（可能是新版版面）"
        return rec, None
    finally:
        wb.close()


def collect(paths, B, T, preparsed=None):
    """解析→對映→去重（以索引批次預取取代全表掃描）。preview 與 commit 共用，保證兩者結果一致。"""
    parsed_list = []
    ok, bad, new, dup = [], [], [], 0
    if preparsed is not None:
        parsed_list = [dict(d) for d in preparsed]
    else:
        for p in paths:
            d, err = parse(p)
            if err:
                bad.append((os.path.basename(p), err))
                continue
            d["_file"] = os.path.basename(p)
            parsed_list.append(d)
    if not parsed_list:
        return ok, bad, new, dup

    accts = list(dict.fromkeys(d["賣場帳號"] for d in parsed_list if d.get("賣場帳號")))
    shops = DB.find_shops_by_accts(B, accts)
    ro = {"formula", "lookup", "auto_number", "created_time", "modified_time"}
    cols = {f["name"] for f in V.field_list(B, T["Summary"])
            if str(f.get("type") or "").lower() not in ro and f.get("type") != 20}
    existing = {(V.s(r.get("賣場帳號")), V.s(r.get("期間起"))[:10].replace("-", "/"))
                for r in DB.find_income_summaries_by_accts(B, accts)}

    for d in parsed_list:
        fname = d.get("_file") or ""
        if d["賣場帳號"] not in shops:
            bad.append((fname,
                        f"賣家帳號「{d['賣場帳號']}」在「05 賣場」主檔查無此賣場帳號，請先至「賣場」頁面新增")); continue
        d["_rid"] = d["報表識別號"]
        if (d["賣場帳號"], d["期間起"]) in existing:
            d["_dup"] = True
            dup += 1
            ok.append(d)
            continue
        existing.add((d["賣場帳號"], d["期間起"]))
        row = {k: v for k, v in d.items() if k in cols and v is not None}
        row["關聯：賣場"] = [shops[d["賣場帳號"]]]
        d["_row"] = row
        ok.append(d)
        new.append(row)
    return ok, bad, new, dup


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--commit", action="store_true")
    a = ap.parse_args()

    B = wb_core.get_base(); T = wb_core.list_base_tables(B)
    files = []
    if os.path.isdir(a.src):
        for ext in ("*.xlsx", "*.xls"):
            files += glob.glob(os.path.join(a.src, "**", ext), recursive=True)
    else:
        files = [a.src]
    files = sorted(f for f in files if not os.path.basename(f).startswith("~$"))
    if not files:
        print("找不到 xlsx 檔"); return

    ok, bad, new, dup = collect(files, B, T)
    print(f"=== 解析 ===  檔案 {len(files)}，成功 {len(ok)}，失敗 {len(bad)}")
    for f, e in bad:
        print(f"  ✗ {f}: {e}")
    for d in ok:
        flag = "重複" if d.get("_dup") else "新增"
        print(f"  {flag} {d['_file']:24} {d['賣場帳號']:16} {d['結算年月KEY']} "
              f"個={d['營業額總計(個)']:>10,.0f} 公={d['全部入帳金額(公)']:>10,.0f} "
              f"總花費={d['總花費']:>9,.0f}")

    print(f"\n待寫入 19 進帳報表：新增 {len(new)}，重複跳過 {dup}")
    if not a.commit:
        print("（乾跑，未寫入。加 --commit 真寫入）")
        return
    if new:
        V.batch_create(B, T["Summary"], new)
    print("寫入完成")


if __name__ == "__main__":
    main()
