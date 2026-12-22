# -*- coding: utf-8 -*-
"""1:1 蝦皮原始 Excel (.xlsx) 試算表網頁預覽器（還原原件配色、合併儲存格、字體與多工作表分頁）。"""
import datetime
import html as _html
import os
import warnings

import openpyxl

import pg_db as DB


def _rgb_hex(color_obj):
    """從 openpyxl Color 物件取出 6 碼 #RRGGBB；無有效實色時回傳 None。"""
    if color_obj is None:
        return None
    if getattr(color_obj, "type", None) != "rgb":
        return None
    rgb = str(getattr(color_obj, "rgb", "") or "").upper()
    if len(rgb) == 8:
        # 00000000 代表透明無底色；部分蝦皮錢包檔會用 00FF6600 表示實色（alpha=00 但 RGB 非 0）
        if rgb == "00000000":
            return None
        return "#" + rgb[2:]
    if len(rgb) == 6 and rgb != "000000":
        return "#" + rgb
    return None


def _fmt_cell_val(val):
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, datetime.datetime):
        if val.hour == 0 and val.minute == 0 and val.second == 0:
            return val.strftime("%Y-%m-%d")
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, datetime.date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, int):
        return f"{val:,}"
    if isinstance(val, float):
        if abs(val - round(val)) < 1e-9:
            return f"{int(round(val)):,}"
        return f"{val:,.2f}".rstrip("0").rstrip(".")
    return str(val)


def _find_xlsx_attachment(ledger, table_name, record_id):
    """依 (ledger, table_name, record_id) 從 attachments 表找到本機 .xlsx 原件路徑（強制單帳套檢核）。"""
    resolved = DB.resolve_single_ledger()
    req_ledger = str(ledger or "").strip()
    if req_ledger and req_ledger != resolved:
        return None, None
    bname = DB.biz_table(table_name)
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT token, filename, storage_path
                FROM attachments
                WHERE ledger_code = %s AND table_name = %s AND record_id = %s
                  AND LOWER(filename) LIKE '%%.xlsx'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (resolved, bname, record_id),
            )
            row = cur.fetchone()
    if not row:
        return None, None
    fp = DB.storage_root() / row["storage_path"]
    if not fp.is_file():
        return None, None
    return str(fp), row["filename"]


def _render_wallet_from_db(ledger, record_id, offset=0, limit=250):
    """當該批次無對應 .xlsx 原件（或原件日期與批次不符）時，直接由資料庫 1:1 還原蝦皮錢包報表原件樣式。"""
    rec = DB.get_record(ledger, "Transaction Report", record_id)
    if not rec:
        return {"ok": False, "no_file": True, "error": "找不到該錢包報表紀錄"}

    def _s(v):
        return "" if v is None else str(v).strip()

    def _n(v):
        try:
            return float(v)
        except Exception:
            return 0.0

    acct = _s(rec.get("賣家帳號"))
    start_d = _s(rec.get("開始日期"))[:10]
    end_d = _s(rec.get("結束日期"))[:10]
    cur_code = _s(rec.get("幣值")) or "TWD"
    inc_sum = _n(rec.get("進帳總計"))
    exp_sum = _n(rec.get("支出總計"))
    n_inc = int(_n(rec.get("進帳筆數")))
    n_exp = int(_n(rec.get("支出筆數")))

    details = DB.list_by_parent(ledger, "Transaction Detail", record_id)
    details.sort(key=lambda x: _s(x.get("交易日期")), reverse=True)

    rows = []
    # 1:1 蝦皮錢包報表原件結構（A1:I4 標題 → 帳戶資訊 → 總結資訊 → 交易明細）
    rows.append('<tr><td colspan="9" style="font-weight:700;font-size:16px;text-align:right;padding:10px 12px">蝦皮錢包報表</td></tr>')
    rows.append('<tr><td colspan="9" style="background:#FF6600;font-weight:700;font-size:14px;color:#111111">帳戶資訊</td></tr>')
    rows.append(f'<tr><td style="background:#E6E6E6">蝦皮帳號(賣家)</td><td colspan="3">{_html.escape(acct)}</td><td colspan="5"></td></tr>')
    rows.append(f'<tr><td style="background:#E6E6E6">開始日期</td><td colspan="3">{_html.escape(start_d)}</td><td colspan="5"></td></tr>')
    rows.append(f'<tr><td style="background:#E6E6E6">結束日期</td><td colspan="3">{_html.escape(end_d)}</td><td colspan="5"></td></tr>')
    rows.append('<tr><td colspan="9" style="font-weight:700;color:#FF0000">** 賣方將對匯出文件中的資料所做的任何修改負責。</td></tr>')
    rows.append('<tr class="x-blank"><td colspan="9"></td></tr>')
    rows.append('<tr><td colspan="4" style="background:#FF6600;font-weight:700;font-size:14px;color:#111111">總結資訊</td><td style="background:#FF6600;font-weight:700;text-align:right;color:#111111">$</td><td style="background:#FF6600;font-weight:700;text-align:center;color:#111111">幣值</td><td style="background:#FF6600;font-weight:700;text-align:right;color:#111111">交易數量</td><td colspan="2" style="background:#FF6600"></td></tr>')
    rows.append(f'<tr><td colspan="4">進帳總計</td><td style="text-align:right;font-variant-numeric:tabular-nums">{_fmt_cell_val(inc_sum)}</td><td style="text-align:center">{_html.escape(cur_code)}</td><td style="text-align:right">{n_inc}</td><td colspan="2"></td></tr>')
    rows.append(f'<tr><td colspan="4">支出總計</td><td style="text-align:right;font-variant-numeric:tabular-nums">{_fmt_cell_val(exp_sum)}</td><td style="text-align:center">{_html.escape(cur_code)}</td><td style="text-align:right">{n_exp}</td><td colspan="2"></td></tr>')
    rows.append('<tr class="x-blank"><td colspan="9"></td></tr>')
    rows.append('<tr><td colspan="9" style="background:#FF6600;font-weight:700;font-size:14px;color:#111111">交易明細</td></tr>')
    rows.append('<tr style="background:#F8FAFC;font-weight:600"><td>交易日期</td><td>交易類型</td><td>描述</td><td>訂單編號</td><td>進帳/支出</td><td style="text-align:right">金額</td><td>狀態</td><td style="text-align:right">損益</td><td style="text-align:right">待調整金額</td></tr>')

    total_det = len(details)
    page_det = details[offset:offset + limit]
    for d in page_det:
        dt_txt = _s(d.get("交易日期")).replace("T", " ")[:19]
        amt_txt = _fmt_cell_val(_n(d.get("金額")))
        pnl_txt = _fmt_cell_val(_n(d.get("損益")))
        adj_txt = _fmt_cell_val(_n(d.get("待調整金額")))
        rows.append(
            f"<tr>"
            f"<td>{_html.escape(dt_txt)}</td>"
            f"<td>{_html.escape(_s(d.get('交易類型')))}</td>"
            f"<td>{_html.escape(_s(d.get('描述')))}</td>"
            f"<td>{_html.escape(_s(d.get('訂單編號')) or '-')}</td>"
            f"<td>{_html.escape(_s(d.get('進帳/支出')))}</td>"
            f"<td style=\"text-align:right;font-variant-numeric:tabular-nums\">{amt_txt}</td>"
            f"<td>{_html.escape(_s(d.get('狀態')))}</td>"
            f"<td style=\"text-align:right;font-variant-numeric:tabular-nums\">{pnl_txt}</td>"
            f"<td style=\"text-align:right;font-variant-numeric:tabular-nums\">{adj_txt}</td>"
            f"</tr>"
        )

    total_rows = 13 + total_det
    return {
        "ok": True,
        "filename": f"{acct}_{start_d}~{end_d}（依資料庫明細 1:1 還原）",
        "sheets": [{"name": "Transaction Report", "rows": total_rows, "cols": 9}],
        "active_sheet": "Transaction Report",
        "total_rows": total_rows,
        "total_cols": 9,
        "offset": offset,
        "limit": limit,
        "rendered_from": 1 if total_rows else 0,
        "rendered_to": min(total_rows, 13 + offset + len(page_det)),
        "has_more": (offset + len(page_det)) < total_det,
        "html": '<table class="xlsx-sheet"><tbody>' + "".join(rows) + "</tbody></table>",
    }


def render_xlsx_preview(ledger, table_name, record_id, sheet_name="", offset=0, limit=250):
    """讀取本機原始 .xlsx 並渲染為 1:1 Excel 樣式 HTML 表格（支援多工作表分頁與大表分頁）。"""
    bname = DB.biz_table(table_name)
    fp, filename = _find_xlsx_attachment(ledger, bname, record_id)
    if not fp:
        if bname == "Transaction Report":
            return _render_wallet_from_db(ledger, record_id, offset=offset, limit=limit)
        return {"ok": False, "no_file": True, "error": "此筆紀錄尚無本機 Excel 原件"}

    offset = max(0, int(offset or 0))
    limit = max(20, min(1000, int(limit or 250)))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        wb = openpyxl.load_workbook(fp, data_only=True)

    try:
        # 錢包報表防呆：若原件內開始日期與該筆資料庫紀錄不符，自動改由資料庫明細 1:1 還原，絕不顯示錯位金額
        if bname == "Transaction Report" and wb.sheetnames:
            rec = DB.get_record(ledger, bname, record_id) or {}
            db_start = str(rec.get("開始日期") or "")[:10]
            ws0 = wb[wb.sheetnames[0]]
            xlsx_start = str(ws0["B7"].value or "")[:10]
            if db_start and xlsx_start and db_start != xlsx_start:
                wb.close()
                return _render_wallet_from_db(ledger, record_id, offset=offset, limit=limit)
        sheets = []
        for sname in wb.sheetnames:
            w = wb[sname]
            sheets.append({"name": sname, "rows": int(w.max_row or 0), "cols": int(w.max_column or 0)})

        target = sheet_name if sheet_name in wb.sheetnames else wb.sheetnames[0]
        ws = wb[target]
        max_r = int(ws.max_row or 0)
        max_c = int(ws.max_column or 0)

        # 建立合併儲存格查表：(r, c) -> (rowspan, colspan) 或 None（被合併隱藏）
        merge_head = {}
        merge_skip = set()
        for rng in ws.merged_cells.ranges:
            r1, c1, r2, c2 = rng.min_row, rng.min_col, rng.max_row, rng.max_col
            merge_head[(r1, c1)] = (r2 - r1 + 1, c2 - c1 + 1)
            for rr in range(r1, r2 + 1):
                for cc in range(c1, c2 + 1):
                    if rr != r1 or cc != c1:
                        merge_skip.add((rr, cc))

        # 過濾掉尾部全空白欄位，避免寬度過度拉長
        eff_c = max_c
        while eff_c > 1:
            has_any = False
            for rr in range(1, min(max_r, 80) + 1):
                if ws.cell(rr, eff_c).value is not None or (rr, eff_c) in merge_skip:
                    has_any = True
                    break
            if has_any:
                break
            eff_c -= 1

        start_r = min(max_r, offset + 1) if max_r > 0 else 1
        end_r = min(max_r, offset + limit)

        # 大表分頁（offset > 0）時自動保留前幾列表頭方便對照
        rows_to_render = list(range(start_r, end_r + 1))

        trs = []
        for r in rows_to_render:
            # 跳過完全空白且無底色、無合併的列（保留單一空行間隔）
            tds = []
            row_has_content = False
            for c in range(1, eff_c + 1):
                if (r, c) in merge_skip:
                    continue
                cell = ws.cell(r, c)
                val = cell.value
                txt = _fmt_cell_val(val)
                if txt != "":
                    row_has_content = True

                styles = []
                # 背景色
                fill = cell.fill
                bg = None
                if fill and getattr(fill, "fill_type", None) not in (None, "none"):
                    bg = _rgb_hex(getattr(fill, "fgColor", None)) or _rgb_hex(getattr(fill, "start_color", None))
                if bg and bg.upper() not in ("#FFFFFF",):
                    styles.append(f"background:{bg}")
                    row_has_content = True

                # 字體樣式
                fnt = cell.font
                if fnt:
                    if fnt.bold:
                        styles.append("font-weight:700")
                    if fnt.size and fnt.size >= 13:
                        styles.append(f"font-size:{min(int(fnt.size), 18)}px")
                    fc = _rgb_hex(fnt.color)
                    if fc:
                        styles.append(f"color:{fc}")
                # 橘色標頭底色若是蝦皮 #FF6600，維持高對比黑字/白字
                if bg and bg.upper() == "#FF6600" and not any(s.startswith("color:") for s in styles):
                    styles.append("color:#111111")

                # 對齊
                al = getattr(cell.alignment, "horizontal", None) if cell.alignment else None
                is_num = isinstance(val, (int, float)) and not isinstance(val, bool)
                if al == "right" or (is_num and al not in ("left", "center")):
                    styles.append("text-align:right;font-variant-numeric:tabular-nums")
                elif al == "center":
                    styles.append("text-align:center")

                span_attr = ""
                if (r, c) in merge_head:
                    rs, cs = merge_head[(r, c)]
                    # 全寬標題合併格（如 A1:I4）在 HTML 中不跨空列，避免後續空 <tr> 導致標題高度塌陷為 0
                    if c == 1 and cs >= eff_c and rs > 1:
                        rs = 1
                        styles.append("padding:10px 12px")
                    else:
                        rs = min(rs, end_r - r + 1)
                    cs = min(cs, eff_c - c + 1)
                    if rs > 1:
                        span_attr += f' rowspan="{rs}"'
                    if cs > 1:
                        span_attr += f' colspan="{cs}"'

                st_attr = f' style="{";".join(styles)}"' if styles else ""
                tds.append(f"<td{span_attr}{st_attr}>{_html.escape(txt)}</td>")

            if not tds:
                continue
            cls = "" if row_has_content else ' class="x-blank"'
            trs.append(f"<tr{cls}>{''.join(tds)}</tr>")

        table_html = '<table class="xlsx-sheet"><tbody>' + "".join(trs) + "</tbody></table>"
        return {
            "ok": True,
            "filename": filename,
            "sheets": sheets,
            "active_sheet": target,
            "total_rows": max_r,
            "total_cols": eff_c,
            "offset": offset,
            "limit": limit,
            "rendered_from": start_r if max_r else 0,
            "rendered_to": end_r,
            "has_more": end_r < max_r,
            "html": table_html,
        }
    finally:
        wb.close()
