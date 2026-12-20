# -*- coding: utf-8 -*-
"""座標式解析 profile：海關稅單 + 蝦皮對帳單。

兩份都是純資料，交給 pdf_coord.parse() 執行。
版面座標皆為實測值（稅單 8 份、對帳單 4 份樣本一致）。
"""
from parse_utils import roc_ym as _roc_ym

# =====================================================================
# 稅單：海關進口快遞貨物稅費繳納證明
# 三聯版面（收據聯／扣抵聯／副本），只取第一聯（y < 280）
# =====================================================================
# 兩種實單的業者名稱在標籤下方約 13、25 或 30、42 點。
# 右欄從 x=132 起，備註位於下方約 57 點，皆不併入業者名稱。
TAX_CARRIER_RULE = {
    "kind": "label_below", "name": "快遞業者", "anchor": "快遞業者",
    "dy": (8, 51), "x": (12, 132), "pick": "join_lines",
    "exclude": ["填發關員", "備註", "備註：", "備註:"],
}

TAX_PROFILE = {
    "name": "tax",
    "pages": [0],
    "y_max": 280,
    "rules": [
        # 稅費項目：標籤在 x 340-430，金額右對齊於 x 440-535（支援五位數以上金額並避開右側直書法條）
        {"kind": "label_row", "name": "進口稅",
         "anchor": "進口稅", "anchor_x": (340, 430), "x": (440, 535),
         "pattern": r"[\d,]+", "pick": "leftmost", "type": "num", "optional": True},
        {"kind": "label_row", "name": "推廣貿易服務費",
         "anchor": "推廣貿易服務費", "anchor_x": (340, 430), "x": (440, 535),
         "pattern": r"[\d,]+", "pick": "leftmost", "type": "num", "optional": True},
        {"kind": "label_row", "name": "營業稅",
         "anchor": "營業稅", "anchor_x": (340, 430), "x": (440, 535),
         "pattern": r"[\d,]+", "pick": "leftmost", "type": "num"},
        {"kind": "label_row", "name": "稅費合計",
         "anchor": "稅費合計", "anchor_x": (340, 430), "x": (440, 535),
         "pattern": r"[\d,]+", "pick": "leftmost", "type": "num"},
        {"kind": "label_row", "name": "營業稅稅基",
         "anchor": "營業稅稅基", "anchor_x": (340, 430), "x": (440, 535),
         "pattern": r"[\d,]+", "pick": "leftmost", "type": "num"},
        # 統一編號：標籤右側同列的 8 碼公司統編或自然人（含遮罩）身分證字號
        {"kind": "label_row", "name": "統一編號",
         "anchor": ("startswith", "統一編號"), "relative_to_anchor": True,
         "pattern": r"\d{8}|[A-Z][0-9*]{9}", "pick": "leftmost"},
        # 納稅義務人：與「統一編號」同列，x 75-200，非數字
        {"kind": "label_row", "name": "納稅義務人",
         "anchor": ("startswith", "統一編號"), "x": (75, 200),
         "not_num": True, "exclude": ["統一編號"], "pick": "leftmost",
         "tol": 6},
        # 進口貨物日期：標籤下一列的民國日期
        {"kind": "label_below", "name": "進口貨物日期",
         "anchor": "進口貨物日期", "dy": (8, 22),
         "pattern": r"\d{3}/\d{2}/\d{2}", "pick": "leftmost"},
        # 船(機)名及呼號(班次)：標籤下一列，x 210-260
        {"kind": "label_below", "name": "船(機)名及呼號(班次)",
         "anchor": "船(機)名及呼號(班次)", "dy": (8, 22), "x": (210, 260),
         "pick": "leftmost"},
        # 報關行箱號：標籤下一列，x 20-60
        {"kind": "label_below", "name": "報關行箱號",
         "anchor": "報關行箱號", "dy": (8, 22), "x": (20, 60),
         "pick": "leftmost"},
        # 提裝貨單號碼：標籤下方兩列（dy 8-32），x 88-165，可能有兩個值
        {"kind": "label_below", "name": "提裝貨單號",
         "anchor": "提裝貨單號碼", "dy": (8, 32), "x": (88, 165),
         "pick": "join"},
        # 報單號碼：標籤下一列，x 195-280（AY 與號碼分開，需串接）
        {"kind": "label_below", "name": "報單號碼",
         "anchor": "報單號碼", "dy": (8, 22), "x": (195, 280),
         "pick": "join"},
        # 貨名：標籤下一列，x 195-260
        {"kind": "label_below", "name": "貨名",
         "anchor": "貨名", "dy": (8, 22), "x": (195, 260),
         "pick": "leftmost"},
        # 件數：標籤右側同列
        {"kind": "label_row", "name": "件數",
         "anchor": "件數", "relative_to_anchor": True,
         "pattern": r"\d+", "pick": "leftmost"},
        # 列印者代號：標籤右側同列
        {"kind": "label_row", "name": "列印者代號",
         "anchor": "列印者代號", "relative_to_anchor": True,
         "pick": "leftmost"},
        # 填發日期（繳款日期）：標籤下一列，x 130-190
        {"kind": "label_below", "name": "填發日期（繳款日期）",
         "anchor": ("startswith", "填發日期"), "dy": (8, 22), "x": (130, 190),
         "pattern": r"\d{3}/\d{2}/\d{2}", "pick": "leftmost"},
        TAX_CARRIER_RULE,
        # 備註：標籤右側同列（例：頻繁進口扣稅）
        # x 限 48-200，避免抓到右側的「（請勿持向銀行繳款）」或「第一聯收據聯」
        {"kind": "label_row", "name": "備註",
         "anchor": ("startswith", "備註"), "relative_to_anchor": True,
         "x": (48, 200), "exclude": ["第一聯", "（請勿"], "pick": "leftmost"},
        # 稅單號碼：A[XY]I + 11 碼
        {"kind": "scan", "name": "稅單號碼",
         "pattern": r"A[A-Z]I[0-9A-Z]{11}"},
    ],
    "derive": [
        ("進口稅", lambda f: 0 if f.get("進口稅") is None and f.get("稅費合計") is not None else None),
        ("推廣貿易服務費", lambda f: 0 if f.get("推廣貿易服務費") is None and f.get("稅費合計") is not None else None),
        ("進口年月", lambda f: _roc_ym(f.get("進口貨物日期"))),
    ],
}


# =====================================================================
# 對帳單：蝦皮台灣「代收轉付開立發票對帳單」
# 第1頁彙總（標籤 x≈27、值 x≈301、金額右對齊），第2頁起明細表格
# =====================================================================
SETTLEMENT_PROFILE = {
    "name": "settlement",
    "pages": [0],
    "rules": [
        {"kind": "row", "name": "賣場帳號", "y": 126, "x": (290, 10000),
         "pick": "join"},
        {"kind": "row", "name": "銷帳序號", "y": 150, "x": (290, 10000),
         "pick": "join"},
        {"kind": "row", "name": "對帳區間", "y": 177, "x": (290, 10000),
         "pick": "join"},
        {"kind": "row", "name": "發票收件截止日", "y": 204, "x": (290, 10000),
         "pick": "join"},
        {"kind": "row", "name": "買家支付商品金額A", "y": 296, "x": (500, 10000),
         "pattern": r"-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "買家支付運費金額B", "y": 320, "x": (500, 10000),
         "pattern": r"-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "買家退款金額C", "y": 344, "x": (500, 10000),
         "pattern": r"-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "賣場優惠券D", "y": 368, "x": (500, 10000),
         "pattern": r"-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "合計總金額", "y": 393, "x": (500, 10000),
         "pattern": r"-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "非當月個案調整E", "y": 416, "x": (500, 10000),
         "pattern": r"-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "銷售金額未稅", "y": 440, "x": (500, 10000),
         "pattern": r"NT\$-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "營業稅", "y": 464, "x": (500, 10000),
         "pattern": r"NT\$-?[\d,]+", "pick": "rightmost", "type": "num"},
        {"kind": "row", "name": "應開立發票金額", "y": 488, "x": (500, 10000),
         "pattern": r"NT\$-?[\d,]+", "pick": "rightmost", "type": "num"},
        # 發票筆數與服務費總金額：以標題字元相對定位（支援單行／雙行地址造成的 y 位移）
        {"kind": "label_below", "name": "發票筆數",
         "anchor": "筆", "dy": (12, 30), "x": (200, 400),
         "pattern": r"[\d,]+", "pick": "leftmost", "type": "num"},
        {"kind": "label_below", "name": "服務費總金額",
         "anchor": "總", "dy": (12, 30), "x": (500, 10000),
         "pattern": r"[\d,]+", "pick": "leftmost", "type": "num"},
    ],
    "derive": [
        # 賣場帳號欄位原文是「帳號/會員編號」；明細表要存完整字串，彙總表要拆兩欄。
        # 順序有意義：蝦皮帳號必須在賣場帳號被覆寫前先取原文。
        ("蝦皮帳號", lambda f: f.get("賣場帳號")),
        ("會員編號", lambda f: (f.get("賣場帳號") or "").split("/")[-1]
         if "/" in (f.get("賣場帳號") or "") else None),
        ("賣場帳號", lambda f: (f.get("賣場帳號") or "").split("/")[0]
         if "/" in (f.get("賣場帳號") or "") else f.get("賣場帳號")),
    ],
    "table": {
        "pages": None,            # 第2頁起到最後一頁
        "anchor_re": r"\d{6}[A-Z0-9]{8}",
        "key": "訂單編號",
        "tol": 6,
        "cols": [
            ("類型", 40, 95, "text"),
            ("訂單編號", 95, 190, "text"),
            ("對帳月份", 190, 240, "text"),
            ("買家支付商品金額", 300, 395, "num"),
            ("買家支付運費金額", 395, 470, "num"),
            ("買家退款金額", 470, 540, "num"),
            ("賣場優惠券", 540, 600, "num"),
        ],
    },
}

PROFILES = {"tax": TAX_PROFILE, "settlement": SETTLEMENT_PROFILE}
