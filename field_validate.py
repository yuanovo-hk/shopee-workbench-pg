# -*- coding: utf-8 -*-
"""逐欄位格式驗證（解析層第一道防線）

與「四則運算勾稽」互補：
  - 勾稽（檢核1~4）能發現「有錯」，但無法定位是哪個欄位錯。
  - 本模組逐欄位檢查型別/格式/範圍，能直接指出「稅單號碼格式錯誤」這種具體問題。

設計原則：
  1. 只驗證「格式是否合理」，不驗證業務關係（那是勾稽的事）。
  2. 每條規則回傳明確的中文訊息，讓使用者知道要看哪一欄。
  3. 不修改資料，只回報問題。
"""
import re
from datetime import datetime

# ---------- 單值檢查器 ----------

def _is_num(v):
    if isinstance(v, (int, float)):
        return True
    if v is None:
        return False
    s = str(v).replace(",", "").strip()
    if s in ("", "-"):
        return False
    try:
        float(s)
        return True
    except ValueError:
        return False


def _to_num(v):
    s = str(v).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def chk_required(name, v):
    """必填：不可為空"""
    if v is None or str(v).strip() in ("", "None", "nan"):
        return f"{name} 空白（應有值）"
    return None


def chk_pattern(name, v, pattern, hint):
    """正則格式"""
    s = "" if v is None else str(v).strip()
    if not re.fullmatch(pattern, s):
        return f"{name} 格式錯誤：「{s}」不符合 {hint}"
    return None


def chk_number(name, v, allow_negative=False, min_v=None, max_v=None):
    """數字型別與範圍"""
    if not _is_num(v):
        return f"{name} 不是數字：「{v}」"
    x = _to_num(v)
    if not allow_negative and x < 0:
        return f"{name} 為負數（{x:.0f}），此欄不應為負"
    if min_v is not None and x < min_v:
        return f"{name} 低於下限（{x:.0f} < {min_v}）"
    if max_v is not None and x > max_v:
        return f"{name} 超過上限（{x:.0f} > {max_v}）"
    return None


def chk_int(name, v, min_v=None):
    """整數（發票筆數、件數等）"""
    if not _is_num(v):
        return f"{name} 不是數字：「{v}」"
    x = _to_num(v)
    if abs(x - round(x)) > 1e-9:
        return f"{name} 應為整數，實際 {x}"
    if min_v is not None and x < min_v:
        return f"{name} 低於下限（{x:.0f}）"
    return None


def chk_roc_date(name, v, allow_blank=False):
    """民國年日期 YYY/MM/DD，且月日合法"""
    s = "" if v is None else str(v).strip()
    if not s:
        return None if allow_blank else f"{name} 空白"
    m = re.fullmatch(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", s)
    if not m:
        return f"{name} 格式錯誤：「{s}」應為 民國年/月/日（如 114/04/03）"
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12):
        return f"{name} 月份不合法：「{s}」"
    if not (1 <= d <= 31):
        return f"{name} 日期不合法：「{s}」"
    if mo in (4, 6, 9, 11) and d > 30:
        return f"{name} 日期不存在：{mo} 月沒有 {d} 日"
    if mo == 2 and d > 29:
        return f"{name} 日期不存在：2 月沒有 {d} 日"
    return None


def chk_west_date(name, v, allow_blank=True):
    """西元日期 YYYY/MM/DD 或 YYYY-MM-DD"""
    s = "" if v is None else str(v).strip()
    if not s:
        return None if allow_blank else f"{name} 空白"
    m = re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s)
    if not m:
        return f"{name} 格式錯誤：「{s}」應為 YYYY/MM/DD"
    try:
        datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return f"{name} 日期不存在：「{s}」"
    return None


def chk_period(name, v):
    """期間格式：YYYY/MM/DD - YYYY/MM/DD，且起日不晚於迄日"""
    s = "" if v is None else str(v).strip()
    if not s:
        return f"{name} 空白"
    m = re.fullmatch(r"(\d{4}/\d{2}/\d{2})\s*[-~]\s*(\d{4}/\d{2}/\d{2})", s)
    if not m:
        return f"{name} 格式錯誤：「{s}」應為 YYYY/MM/DD - YYYY/MM/DD"
    try:
        a = datetime.strptime(m.group(1), "%Y/%m/%d")
        b = datetime.strptime(m.group(2), "%Y/%m/%d")
    except ValueError:
        return f"{name} 含不存在的日期：「{s}」"
    if a > b:
        return f"{name} 起日晚於迄日：「{s}」"
    return None


def chk_not_placeholder(name, v, bad=("—", "-", "N/A", "null", "None")):
    """不可為佔位符"""
    s = "" if v is None else str(v).strip()
    if s in bad:
        return f"{name} 為佔位符「{s}」，未取到實際值"
    return None


# ---------- 報表專用規則 ----------

TAX_RULES = [
    ("稅單號碼", lambda v: chk_required("稅單號碼", v)
        or chk_pattern("稅單號碼", v, r"A[A-Z]I[0-9A-Z]{11}", "A[XY]I + 11 碼"),
     True),
    ("統一編號", lambda v: chk_required("統一編號", v)
        or chk_pattern("統一編號", v, r"\d{8}|[A-Z][0-9*]{9}", "8 碼統編或自然人身分證字號"),
     True),
    ("納稅義務人", lambda v: chk_required("納稅義務人", v), True),
    ("進口貨物日期", lambda v: chk_roc_date("進口貨物日期", v), True),
    ("提裝貨單號", lambda v: chk_required("提裝貨單號", v)
        or chk_pattern("提裝貨單號", v,
                       r"[0-9A-Za-z]{6,}(?:\s+[0-9A-Za-z]{6,})?",
                       "至少 6 碼英數（可為兩段，以空白分隔）"), True),
    ("快遞業者", lambda v: chk_required("快遞業者", v), True),
    ("進口稅", lambda v: chk_number("進口稅", v), True),
    ("推廣貿易服務費", lambda v: chk_number("推廣貿易服務費", v), True),
    ("營業稅", lambda v: chk_number("營業稅", v), True),
    ("稅費合計", lambda v: chk_number("稅費合計", v), True),
    ("營業稅稅基", lambda v: chk_number("營業稅稅基", v), True),
]

SETTLEMENT_RULES = [
    ("賣場帳號", lambda v: chk_required("賣場帳號", v), True),
    ("銷帳序號", lambda v: chk_required("銷帳序號", v)
        or chk_pattern("銷帳序號", v, r"\d{4,8}", "4~8 碼數字"), True),
    ("對帳區間", lambda v: chk_period("對帳區間", v), True),
    ("買家支付商品金額A", lambda v: chk_number("買家支付商品金額A", v), True),
    ("買家支付運費金額B", lambda v: chk_number("買家支付運費金額B", v), True),
    ("買家退款金額C", lambda v: chk_number("買家退款金額C", v, allow_negative=True), True),
    ("賣場優惠券D", lambda v: chk_number("賣場優惠券D", v, allow_negative=True), True),
    ("非當月個案調整E", lambda v: chk_number("非當月個案調整E", v, allow_negative=True), True),
    ("合計總金額", lambda v: chk_number("合計總金額", v), True),
    ("銷售金額未稅", lambda v: chk_number("銷售金額未稅", v), True),
    ("營業稅", lambda v: chk_number("營業稅", v), True),
    ("應開立發票金額", lambda v: chk_number("應開立發票金額", v), True),
    ("發票筆數", lambda v: chk_int("發票筆數", v, min_v=0), True),
    ("服務費總金額", lambda v: chk_number("服務費總金額", v, allow_negative=True), False),
    ("發票收件截止日", lambda v: chk_west_date("發票收件截止日", v), False),
]


def validate(rec, rules, schema_name=""):
    """對單筆記錄套用規則，回傳 (是否通過, 問題清單)

    問題清單元素：{"field": 欄位名, "msg": 中文訊息}

    選填欄位（required=False）若值為空，直接跳過不驗證——
    否則空的數字欄會被誤報成「不是數字：None」。
    """
    problems = []
    for field, fn, required in rules:
        v = rec.get(field)
        blank = v is None or str(v).strip() in ("", "None", "nan")
        if blank:
            if required:
                problems.append({"field": field, "msg": f"{field} 空白（應有值）"})
            continue
        try:
            msg = fn(v)
        except Exception as e:
            msg = f"{field} 驗證時發生例外：{e}"
        if msg:
            problems.append({"field": field, "msg": msg})
    return (not problems), problems


def summarize(results, id_field=None):
    """批次彙總：results 為 [(識別值, ok, problems)]"""
    bad = [(i, p) for i, ok, p in results if not ok]
    return {
        "ok": not bad, "total": len(results), "passed": len(results) - len(bad),
        "failed": len(bad),
        "items": [{"id": i, "problems": p} for i, p in bad],
    }
