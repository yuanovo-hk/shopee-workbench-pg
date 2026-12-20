# -*- coding: utf-8 -*-
"""蝦皮「進帳報表」Summary 頁的取值工具（純資料＋純函式）

來源：`build_income_base.py` 的 parse() 內嵌邏輯（2026-11 已用它成功匯入 Kfwob
23 表 / 進帳報表 125 筆）。該函式嵌在 parse() 裡無法 import，故抽出來共用；
**不修改 build_income_base.py**，避免動到已完成的一次性腳本。

為什麼不用固定座標（B6/B7/D14/D41）：
  實際樣本有三種佈局並存——大項在 (col0, col3)、細項在 (col1, col2)、
  7 欄摘要在 (col0, col4)。固定座標只對其中一種成立，換一份報表就抓錯。
"""


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def pick(row):
    """從一列取出 (標籤, 數值)。涵蓋三種佈局，取不到回 (None, None)。"""
    if row and isinstance(row[0], str):
        for j in (3, 4):
            if len(row) > j and is_num(row[j]):
                return row[0].strip(), row[j]
    if len(row) > 2 and isinstance(row[1], str):
        for j in (2, 3):
            if len(row) > j and is_num(row[j]):
                return row[1].strip(), row[j]
    return None, None


def read_meta(ws, start_row=6):
    """Summary 頁 → dict{標籤: 數值}，標籤保持原樣（含「1.」前綴）

    注意：只收「標籤＋數字」的列。文字類（銀行名稱、從／至）用 read_text_meta。
    """
    meta = {}
    for r in ws.iter_rows(min_row=start_row, values_only=True):
        k, v = pick(r)
        if k:
            meta[k] = v
    return meta


def read_text_meta(ws, start_row=4):
    """Summary 頁 → dict{標籤: 文字}，處理「標籤在 col A、值在 col B」的列。

    build_income_base.parse() 的 pick() 只認數字，所以銀行名稱與期間在該腳本裡
    一直是 None（當時不需要）。這裡補上，供 19 進帳報表的期間與銀行欄使用。
    """
    out = {}
    for r in ws.iter_rows(min_row=start_row, max_row=20, values_only=True):
        if not r or not isinstance(r[0], str):
            continue
        k = r[0].strip()
        if not k or k in out:
            continue
        for v in r[1:4]:
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            out[k] = v
            break
    return out


# 19 進帳報表 需要的四個金額：報表標籤 → 欄位名
AMOUNT_MAP = {
    "營業額總計(個)": "1.營業額總計",
    "總花費": "2.總花費",
    "全部入帳金額(公)": "3.全部入帳金額",
}
