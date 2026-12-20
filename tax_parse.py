# -*- coding: utf-8 -*-
"""海關進口快遞貨物稅費繳納證明 PDF 解析器（座標式）

為什麼不用 profile 的 regex 模式：
  稅單 PDF 的文字流順序是「標籤與金額交錯」的（例如「進口稅」標籤後面接的是
  統一編號、日期、船班號…），用行序正則會抓錯欄位（實測把船班號 250402 當成進口稅）。
  但版面座標非常穩定：標籤與其金額永遠在同一 y 值，金額固定落在 x > 500 的金額欄。

版面為三聯（收據聯／扣抵聯／副本），內容重複三次，只取第一聯（y < 280）。

用法：
  python tax_parse.py <pdf 或資料夾> [--json]
"""
import json
import re
import sys
from pathlib import Path

import pymupdf

# 第一聯的 y 上界；三聯版面每聯約 270 高
FIRST_COPY_Y_MAX = 280
# 金額欄的 x 範圍（支援五位數以上金額並避開右側直書法條）
AMOUNT_X_MIN, AMOUNT_X_MAX = 440, 535
# 標籤欄的 x 範圍
LABEL_X_MIN, LABEL_X_MAX = 340, 430

# 標籤 → 輸出欄位名
LABEL_TO_FIELD = {
    "進口稅": "進口稅",
    "推廣貿易服務費": "推廣貿易服務費",
    "營業稅": "營業稅",
    "稅費合計": "稅費合計",
    "營業稅稅基": "營業稅稅基",
}

NUM_RE = re.compile(r"^[\d,]+$")
TAX_NO_RE = re.compile(r"^A[A-Z]I[0-9A-Z]{11}$")
ROC_DATE_RE = re.compile(r"^\d{3}/\d{2}/\d{2}$")


def _amount_at(words, y, tol=8.0):
    """取同一 y 值、x 落在金額欄的金額文字"""
    cands = [w for w in words
             if AMOUNT_X_MIN < w[0] < AMOUNT_X_MAX and abs(w[1] - y) <= tol and NUM_RE.match(w[4])]
    if not cands:
        return None
    # 同列若有多個，取 x 最小的（最靠左的數字欄）
    cands.sort(key=lambda w: w[0])
    return cands[0][4].replace(",", "")


def _find(words, pred):
    return [w for w in words if pred(w)]


def parse_pdf(path):
    """解析單份稅單 PDF，回傳 dict（欄位可能為 None）"""
    doc = pymupdf.open(str(path))
    try:
        page = doc[0]
        words = [w for w in page.get_text("words") if w[1] < FIRST_COPY_Y_MAX]
    finally:
        doc.close()

    out = {}

    # 1) 稅費項目與結算區：標籤在 x 340-430，金額在同列 x>500
    for w in words:
        label = w[4]
        if label in LABEL_TO_FIELD and LABEL_X_MIN < w[0] < LABEL_X_MAX:
            field = LABEL_TO_FIELD[label]
            if field in out:
                continue  # 第一聯已取過
            amt = _amount_at(words, w[1])
            if amt is not None:
                out[field] = int(amt) if amt.isdigit() else amt

    # 2) 統一編號：標籤「統一編號:」右側同列的 8 碼公司統編或自然人身分證字號
    for w in words:
        if w[4].startswith("統一編號"):
            same = [x for x in words
                    if abs(x[1] - w[1]) <= 8 and x[0] > w[0] and re.fullmatch(r"\d{8}|[A-Z][0-9*]{9}", x[4])]
            if same:
                out["統一編號"] = same[0][4]
                break

    # 3) 納稅義務人：與「統一編號:」同列（y≈47），位於 x 60-200
    for w in words:
        if w[4].startswith("統一編號"):
            same = [x for x in words
                    if abs(x[1] - w[1]) <= 6 and 60 < x[0] < 200
                    and not x[4].startswith("統一編號") and not NUM_RE.match(x[4])]
            if same:
                out["納稅義務人"] = same[0][4]
            break

    # 4) 進口貨物日期：標籤「進口貨物日期」下一列（y+14）的民國日期
    for w in words:
        if w[4] == "進口貨物日期":
            below = [x for x in words if 8 < x[1] - w[1] < 22 and ROC_DATE_RE.match(x[4])]
            if below:
                out["進口貨物日期"] = below[0][4]
                break

    # 5) 提裝貨單號：「報單號碼」下一列（y+14），x 落在 210-280 的那段
    #    該列會拆成 'AY' 與 '146742153H' 兩個 word，取 x>210 且非純兩字母者
    for w in words:
        if w[4] == "報單號碼":
            below = [x for x in words
                     if 8 < x[1] - w[1] < 22 and 210 < x[0] < 290]
            if below:
                out["提裝貨單號"] = max((x[4] for x in below), key=len)
                break

    # 6) 備援解析也使用相同的快遞業者欄位範圍與跨行排序。
    from coord_profiles import TAX_CARRIER_RULE
    from pdf_coord import label_below
    carrier = label_below(words, TAX_CARRIER_RULE)
    if carrier:
        out["快遞業者"] = carrier

    # 7) 稅單號碼：A[XY]I + 11 碼
    for w in words:
        if TAX_NO_RE.match(w[4]):
            out["稅單號碼"] = w[4]
            break

    # 8) 進口年月（YYYY-MM）：供分組統計用
    d = out.get("進口貨物日期")
    m = re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", str(d or "").strip())
    if m:
        out["進口年月"] = f"{int(m.group(1)) + 1911}-{int(m.group(2)):02d}"

    # 9) 免徵留白預設補 0，避免驗證誤報空白
    if "稅費合計" in out:
        out.setdefault("進口稅", 0)
        out.setdefault("推廣貿易服務費", 0)

    return out


def validate(rec):
    """回傳 (是否通過, 問題清單)

    分兩層：
      1) 逐欄位格式驗證（field_validate）— 能定位是哪個欄位出問題
      2) 四則運算勾稽 — 只能發現金額對不起來
    問題清單為字串 list，格式為「欄位｜訊息」或勾稽訊息。
    """
    errs = []
    try:
        import field_validate as FV
        ok, probs = FV.validate(rec, FV.TAX_RULES)
        for p in probs:
            errs.append(f"{p['field']}｜{p['msg']}")
    except Exception as e:
        errs.append(f"欄位驗證無法執行｜{e}")

    # 勾稽只在欄位格式都通過時才有意義（否則會產生連鎖誤報）
    if not errs:
        from decimal import Decimal
        import math
        it = rec["進口稅"] + rec["推廣貿易服務費"] + rec["營業稅"]
        if abs(it - rec["稅費合計"]) > 0.01:
            errs.append(f"勾稽｜稅費合計不符：{it} != {rec['稅費合計']}")
        # 台灣海關多項貨物進口時採逐項計稅再加總，營業稅落於 [floor, ceil] 區間即合法。
        exact_vat = Decimal(str(rec["營業稅稅基"])) * Decimal("0.05")
        vat_lo, vat_hi = math.floor(exact_vat), math.ceil(exact_vat)
        if not (vat_lo <= round(rec["營業稅"]) <= vat_hi):
            rng = f"{vat_lo}" if vat_lo == vat_hi else f"{vat_lo}～{vat_hi}"
            errs.append(
                f"勾稽｜營業稅不符：{rec['營業稅稅基']}*5% 合法區間 {rng} != {rec['營業稅']}")
    return (not errs), errs


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print("用法：python tax_parse.py <pdf 或資料夾> [--json]", file=sys.stderr)
        return 2
    targets = []
    for a in args:
        p = Path(a)
        if p.is_dir():
            targets += sorted(p.glob("*.pdf"))
        elif p.suffix.lower() == ".pdf":
            targets.append(p)
    results = []
    for t in targets:
        rec = parse_pdf(t)
        ok, errs = validate(rec)
        rec["_file"] = t.name
        rec["_ok"] = ok
        rec["_errs"] = errs
        results.append(rec)
    if "--json" in sys.argv:
        print(json.dumps(results, ensure_ascii=False, indent=1))
    else:
        fields = ["稅單號碼", "統一編號", "納稅義務人", "進口貨物日期", "提裝貨單號",
                  "快遞業者", "進口稅", "推廣貿易服務費", "營業稅", "稅費合計", "營業稅稅基"]
        print(f"{'檔案':42}" + "".join(f"{f[:6]:>9}" for f in fields) + "  檢核")
        for r in results:
            row = f"{r['_file'][:40]:42}"
            for f in fields:
                v = r.get(f)
                row += f"{(v if v is not None else '—'):>9}"[:9].rjust(9)
            row += "  " + ("OK" if r["_ok"] else "FAIL: " + "; ".join(r["_errs"]))
            print(row)
        okc = sum(1 for r in results if r["_ok"])
        print(f"\n通過 {okc}/{len(results)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
