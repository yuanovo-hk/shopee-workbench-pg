# -*- coding: utf-8 -*-
"""inbox 掃描器：不靠檔名、不靠資料夾，靠檔案內容識別報表類型 / 賣場帳號 / 賬期

用法：
    python inbox_scan.py            # 掃 inbox/
    python inbox_scan.py --path X   # 掃指定目錄（測試用）
"""
import sys, os, glob, json, argparse

from parse_utils import to_date, is_full_month

D = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(D, "原始檔", "inbox")


def period_of(start, end=None):
    """由起訖日推賬期：202610P1 / 202610P2 / 202610P3，整月則 202610（與錢包報表同規則）"""
    if not start:
        return ""
    m = f"{start.year}{start.month:02d}"
    if end and is_full_month(start, end):
        return m
    if start.day <= 10:
        return m + "P1"
    if start.day <= 20:
        return m + "P2"
    return m + "P3"


def scan_xlsx(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = wb.sheetnames
        info = {"file": os.path.basename(path), "sheets": sheets}

        if "Transaction Report" in sheets:
            ws = wb["Transaction Report"]
            acct, start, end = "", None, None
            for row in ws.iter_rows(max_row=20, values_only=True):
                cells = [c for c in row if c is not None]
                for i, c in enumerate(cells):
                    s = str(c).strip()
                    if s in ("蝦皮帳號(賣家)", "賣家帳號", "帳號") and not acct and i + 1 < len(cells):
                        acct = str(cells[i + 1]).strip()
                    if s in ("開始日期", "起始日期") and i + 1 < len(cells):
                        start = start or to_date(cells[i + 1])
                    if s in ("結束日期", "截止日期") and i + 1 < len(cells):
                        end = end or to_date(cells[i + 1])
            info.update(type="錢包報表", acct=acct, period=period_of(start, end))
        elif "Summary" in sheets:
            ws = wb["Summary"]
            acct, start, end = "", None, None
            for row in ws.iter_rows(max_row=40, values_only=True):
                cells = [c for c in row if c is not None]
                for i, c in enumerate(cells):
                    s = str(c).strip()
                    if s in ("賣家帳號", "蝦皮帳號", "帳號") and not acct and i + 1 < len(cells):
                        acct = str(cells[i + 1]).strip()
                    if s in ("從", "自", "開始日期") and i + 1 < len(cells):
                        start = start or to_date(cells[i + 1])
                    if s in ("至", "迄", "結束日期") and i + 1 < len(cells):
                        end = end or to_date(cells[i + 1])
                    if "期間" in s:
                        for c2 in cells[i + 1:i + 3]:
                            d = to_date(c2)
                            if d and not start:
                                start = d
                            elif d and not end and d != start:
                                end = d
            info.update(type="進帳報表", acct=acct, period=period_of(start, end))
        else:
            info.update(type="未識別", acct="", period="")
        return info
    finally:
        wb.close()


def scan_pdf(path):
    try:
        from pypdf import PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader
        except ImportError:
            return {"file": os.path.basename(path), "type": "對帳單(待解析)",
                    "acct": "", "period": "", "note": "無 PDF 解析庫"}
    try:
        t = (PdfReader(path).pages[0].extract_text() or "")
    except Exception as e:
        return {"file": os.path.basename(path), "type": "解析失敗", "acct": "", "period": "", "note": str(e)[:60]}
    import re
    acct = ""
    m = re.search(r"(?:蝦皮使用者帳號|蝦皮帳號)[／/：:\s]*([a-zA-Z0-9_\-]+)", t)
    if m:
        acct = m.group(1)
    ym = re.search(r"(\d{4})/(\d{1,2})/\d{1,2}\s*-\s*(\d{4})/(\d{1,2})/\d{1,2}", t)
    period = f"{ym.group(1)}{int(ym.group(2)):02d}" if ym else ""
    return {"file": os.path.basename(path), "type": "對帳單", "acct": acct, "period": period}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", default=INBOX)
    a = ap.parse_args()
    root = a.path
    if not os.path.isdir(root):
        print(f"目錄不存在：{root}")
        return

    files = []
    for ext in ("*.xlsx", "*.xls", "*.pdf"):
        files.extend(glob.glob(os.path.join(root, "**", ext), recursive=True))
    files = [f for f in files if not os.path.basename(f).startswith("~$")]

    if not files:
        print(f"{root} 裡沒有檔案")
        return

    rows = []
    for f in sorted(files):
        ext = os.path.splitext(f)[1].lower()
        try:
            info = scan_xlsx(f) if ext in (".xlsx", ".xls") else scan_pdf(f)
        except Exception as e:
            info = {"file": os.path.basename(f), "type": "解析失敗", "acct": "", "period": "", "note": str(e)[:60]}
        rows.append(info)

    print(f"掃描 {root}：{len(rows)} 個檔案\n")
    print(f"{'檔案':<34}{'類型':<12}{'賣場帳號':<15}{'賬期':<10}")
    print("-" * 74)
    for r in rows:
        print(f"{r['file'][:33]:<34}{r['type']:<12}{r.get('acct',''):<15}{r.get('period',''):<10}")

    ok = [r for r in rows if r["type"] in ("錢包報表", "進帳報表", "對帳單") and r.get("acct")]
    bad = [r for r in rows if r not in ok]
    print(f"\n可識別 {len(ok)} / {len(rows)}")
    if bad:
        print("需人工確認：")
        for r in bad:
            print(f"  × {r['file']}（{r['type']}）")
    shops = sorted({r["acct"] for r in ok})
    print(f"涉及賣場：{len(shops)} 家 → {', '.join(shops[:8])}{'…' if len(shops) > 8 else ''}")


if __name__ == "__main__":
    main()
