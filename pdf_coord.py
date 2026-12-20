# -*- coding: utf-8 -*-
"""通用座標式 PDF 解析引擎。

為什麼有這個檔案：
  稅單（tax_parse.py）與對帳單（settlement_parse_proto.py）都是「固定版面 + 座標取值」，
  但各自寫了一套。兩者需要的取法其實只有 5 種，抽成引擎後：
    - 新文件只要寫一份 profile（純資料），不必再寫程式
    - 版面變更時改 profile 即可，不動引擎
    - 兩條上傳路徑共用同一份解析邏輯，行為一致

五種規則（rule kind）：
  row          固定 y，取該列某 x 區間的值
  label_row    以標籤定位，取同一列的值（可指定相對標籤的 x 範圍）
  label_below  以標籤定位，取下一列的值
  scan         全頁 regex 掃描（帶 x/y 邊界）
  table        以 regex 錨點定位每一列，再依 x 區間取各欄（可跨頁）

profile 是純資料（dict），欄位：
  name        profile 名稱
  pages       要掃的頁碼 list（None = 全部）
  y_max       只取 y 小於此值的 word（稅單用：只讀第一聯）
  rules       單值欄位規則 list
  table       明細表格規則（可無）
  derive      衍生欄位 list，元素為 (欄位名, 函式)
"""
import re

import pymupdf

NUM_RE = re.compile(r"^-?[\d,]+$")


# ---------------------------------------------------------------- 取值工具
def _num(s):
    s = (s or "").replace(",", "").replace("NT$", "").strip()
    if not s or s == "-":
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _coerce(tok, typ):
    if typ == "num":
        return _num(tok)
    return tok.strip() if isinstance(tok, str) else tok


def _pick(cands, how):
    """cands: 已依 x 排序的 word list"""
    if not cands:
        return None
    if how == "leftmost":
        return cands[0][4]
    if how == "rightmost":
        return cands[-1][4]
    if how == "longest":
        return max((c[4] for c in cands), key=len)
    if how == "join_lines":
        # PDF 文字流不保證行序。同一行允許小幅基線偏移，再依 x 從左到右串接。
        # 中文直接串接；相鄰兩段若皆為英數（例：DHL + EXPRESS），補一個空白以免黏字。
        lines = []
        for word in sorted(cands, key=lambda w: w[1]):
            if not lines or word[1] - lines[-1][0][1] > 3:
                lines.append([])
            lines[-1].append(word)
        parts = [w[4].strip() for row in lines for w in sorted(row, key=lambda w: w[0]) if w[4].strip()]
        out = ""
        for part in parts:
            if out and out[-1].isascii() and out[-1].isalnum() and part[0].isascii() and part[0].isalnum():
                out += " " + part
            else:
                out += part
        return out
    if how == "join":
        return " ".join(c[4] for c in cands)
    return cands[0][4]


def _match_anchor(w, anchor):
    """anchor 可為 str（完全相等）或 ('startswith', str)"""
    if isinstance(anchor, tuple):
        return w[4].startswith(anchor[1])
    return w[4] == anchor


# ---------------------------------------------------------------- 規則執行
def _rule_row(words, r):
    x0, x1 = r.get("x", (0, 10000))
    tol = r.get("tol", 8)
    cands = [w for w in words
             if abs(w[1] - r["y"]) <= tol and x0 <= w[0] < x1]
    if r.get("pattern"):
        cands = [w for w in cands if re.fullmatch(r["pattern"], w[4])]
    cands.sort(key=lambda w: w[0])
    tok = _pick(cands, r.get("pick", "leftmost"))
    return _coerce(tok, r.get("type", "text")) if tok is not None else None


def _rule_label_row(words, r):
    ax0, ax1 = r.get("anchor_x", (0, 10000))
    tol = r.get("tol", 8)
    for a in words:
        if not _match_anchor(a, r["anchor"]):
            continue
        if not (ax0 < a[0] < ax1):
            continue
        x0, x1 = r.get("x", (0, 10000))
        cands = [w for w in words
                 if abs(w[1] - a[1]) <= tol and x0 <= w[0] < x1]
        if r.get("relative_to_anchor"):
            cands = [w for w in cands if w[0] > a[0]]
        if r.get("pattern"):
            cands = [w for w in cands if re.fullmatch(r["pattern"], w[4])]
        if r.get("exclude"):
            cands = [w for w in cands
                     if not any(w[4].startswith(e) for e in r["exclude"])]
        if r.get("not_num") and any(NUM_RE.match(w[4]) for w in cands):
            cands = [w for w in cands if not NUM_RE.match(w[4])]
        cands.sort(key=lambda w: w[0])
        tok = _pick(cands, r.get("pick", "leftmost"))
        return _coerce(tok, r.get("type", "text")) if tok is not None else None
    return None


def label_below(words, r):
    for a in words:
        if not _match_anchor(a, r["anchor"]):
            continue
        dy0, dy1 = r.get("dy", (8, 22))
        x0, x1 = r.get("x", (0, 10000))
        cands = [w for w in words
                 if dy0 < w[1] - a[1] < dy1 and x0 <= w[0] < x1]
        if r.get("pattern"):
            cands = [w for w in cands if re.fullmatch(r["pattern"], w[4])]
        if r.get("exclude"):
            cands = [w for w in cands
                     if not any(w[4].startswith(e) for e in r["exclude"])]
        cands.sort(key=lambda w: w[0])
        tok = _pick(cands, r.get("pick", "leftmost"))
        return _coerce(tok, r.get("type", "text")) if tok is not None else None
    return None


def _rule_scan(words, r):
    x0, x1 = r.get("x", (0, 10000))
    y0, y1 = r.get("y", (0, 10000))
    for w in sorted(words, key=lambda w: (w[1], w[0])):
        if not (x0 <= w[0] < x1 and y0 <= w[1] < y1):
            continue
        if re.fullmatch(r["pattern"], w[4]):
            return _coerce(w[4], r.get("type", "text"))
    return None


RULES = {
    "row": _rule_row,
    "label_row": _rule_label_row,
    "label_below": label_below,
    "scan": _rule_scan,
}


def _run_table(doc, t, words_of=None):
    """以 anchor_re 定位每一列，再依欄位 x 區間取值。"""
    pages = t.get("pages")
    if pages is None:
        pages = range(doc.page_count)
    tol = t.get("tol", 6)
    anchor_re = re.compile(t["anchor_re"])
    cols = t["cols"]           # [(name, x0, x1, type)]
    recs = []
    for pi in pages:
        if pi >= doc.page_count:
            continue
        words = words_of(pi) if words_of else doc[pi].get_text("words")
        for a in words:
            if not anchor_re.fullmatch(a[4] or ""):
                continue
            row = {}
            for name, x0, x1, typ in cols:
                cands = [w for w in words
                         if abs(w[1] - a[1]) <= tol and x0 <= w[0] < x1]
                cands.sort(key=lambda w: w[0])
                if not cands:
                    continue
                tok = (cands[0][4] if len(cands) == 1
                       else " ".join(c[4] for c in cands))
                row[name] = _coerce(tok, typ)
            if row.get(t.get("key", cols[0][0])):
                recs.append(row)
    return recs


# ---------------------------------------------------------------- 對外入口
def parse(path, profile):
    """依 profile 解析 PDF。

    回傳 {"fields": {...}, "details": [...], "warnings": [...], "pages": n}
    """
    doc = pymupdf.open(str(path))
    warns = []
    try:
        pages = profile.get("pages")
        if pages is None:
            pages = list(range(doc.page_count))
        y_max = profile.get("y_max")

        # 每頁 words 只取一次（規則很多時可省下大量重複掃描）
        _wc = {}

        def words_of(pi):
            if pi not in _wc:
                ws = doc[pi].get_text("words")
                if y_max is not None:
                    ws = [w for w in ws if w[1] < y_max]
                _wc[pi] = ws
            return _wc[pi]

        fields = {}
        for r in profile.get("rules", []):
            pi = r.get("page", pages[0])
            val = RULES[r["kind"]](words_of(pi), r)
            if val is None:
                if not r.get("optional"):
                    warns.append(f"欄位取不到值：{r['name']}")
            else:
                fields[r["name"]] = val

        details = []
        if profile.get("table"):
            details = _run_table(doc, profile["table"], words_of)

        for name, fn in profile.get("derive", []):
            try:
                v = fn(fields)
            except Exception as e:
                warns.append(f"衍生欄位 {name} 失敗：{e}")
                v = None
            if v is not None:
                fields[name] = v

        return {"fields": fields, "details": details,
                "warnings": warns, "pages": doc.page_count}
    finally:
        doc.close()
