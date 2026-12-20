# -*- coding: utf-8 -*-
"""共用數值與日期解析／月結判定工具。"""
import calendar
from datetime import date, datetime
import re

_ROC_RE = re.compile(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$")
_YMD_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})")


def parse_num(v, default=None):
    """解析金額或數字（移除 NT$、$、逗號與空白）；失敗回傳 default。"""
    if v is None or isinstance(v, bool):
        return default
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else v
    s = str(v).replace("NT$", "").replace("$", "").replace(",", "").strip()
    if not s or s in ("—", "-", "--"):
        return default
    try:
        f = float(s)
        return int(f) if f.is_integer() else f
    except ValueError:
        return default


def roc_to_iso(s):
    """民國日期 114/04/03 -> 2025-04-03；不符合格式回傳空字串。"""
    m = _ROC_RE.match(str(s or "").strip())
    if not m:
        return ""
    return f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def roc_ym(s):
    """民國日期 114/04/03 -> 2025-04；不符合格式回傳 None。"""
    iso = roc_to_iso(s)
    return iso[:7] if iso else None


def to_date(v):
    """將 datetime / date / 常見日期字串轉為 datetime；失敗回傳 None。"""
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, str):
        raw = v.strip()
        for f in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
            try:
                return datetime.strptime(raw[:19], f)
            except Exception:
                pass
        m = _YMD_RE.match(raw)
        if m:
            try:
                return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
    return None


def is_full_month(start, end):
    """起迄日是否剛好涵蓋同一公曆月的 1 日至月底最後一日。"""
    s = to_date(start)
    e = to_date(end)
    if not s or not e:
        return False
    if s.year != e.year or s.month != e.month:
        return False
    last_day = calendar.monthrange(s.year, s.month)[1]
    return s.day == 1 and e.day == last_day
