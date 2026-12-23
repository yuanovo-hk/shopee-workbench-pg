"""建立蝦皮錢包報表（Transaction Report）兩張原始表 + 匯入

結構照 Excel「Transaction Report」sheet：
  r6~r8   帳戶資訊  → Transaction Report（賣家帳號／開始日期／結束日期）
  r12~r13 總結資訊  → Transaction Report（進帳總計／支出總計／幣值／筆數）
  r19~    交易明細  → Transaction Detail（9 欄照原樣）

用法：
  python v3_build_wallet_report.py            只建表
  python v3_build_wallet_report.py --import   建表 + 匯入
"""
import sys, os, glob, json, re
from datetime import datetime, date
import warnings
warnings.filterwarnings("ignore")

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import openpyxl
import pg_db as DB
import v3_common as V
import wb_core
from parse_utils import is_full_month as _pu_is_full_month

SHOP = "05 賣場"
SRC_DIR = os.path.join(_HERE, "EXCEL VBA開發", "提款明細測試文件")

# 本機 PostgreSQL 實體表與必要欄位核對規格（涵蓋 seq、ledger_code 與全部查詢索引欄）
_PG_REQUIRED_COLS = {
    "t_wallet_report": ("record_id", "ledger_code", "seq", "fields", "report_key", "acct", "ym_key", "batch"),
    "t_wallet_detail": ("record_id", "ledger_code", "seq", "fields", "report_rid", "acct", "ym_key", "tx_id"),
    "t_05_shop": ("record_id", "ledger_code", "seq", "fields", "acct", "shop_no", "acct_type"),
}

DT = {"type": "datetime", "style": {"format": "yyyy/MM/dd"}}
DTS = {"type": "datetime", "style": {"format": "yyyy/MM/dd HH:mm"}}
TXT = {"type": "text"}
NUM = {"type": "number"}
NUM2 = {"type": "number", "style": {"type": "plain", "precision": 2}}


def F(name, spec):
    d = {"name": name}
    d.update(spec)
    return d


REPORT_FIELDS = [
    F("報表識別號", TXT),        # WLT-{帳號}-{YYYYMM} —— 主欄位（2026-12-10 統一命名）
    F("賣家帳號", TXT),
    F("開始日期", DT),
    F("結束日期", DT),
    F("進帳總計", NUM2),
    F("支出總計", NUM2),
    F("幣值", TXT),
    F("進帳筆數", NUM),
    F("支出筆數", NUM),
    F("批次", TXT),
    F("結算年月KEY", TXT),
]

DETAIL_FIELDS = [
    F("交易識別", TXT),          # {帳號}_{交易日期}_{金額} —— 主欄位
    F("交易日期", DTS),
    F("交易類型", TXT),
    F("描述", TXT),
    F("訂單編號", TXT),
    F("進帳/支出", TXT),
    F("金額", NUM2),
    F("狀態", TXT),
    F("損益", NUM2),
    F("待調整金額", NUM2),
    F("賣家帳號", TXT),
    F("結算年月KEY", TXT),
    F("批次", TXT),
]


def _verify_pg_table_schema(pgt, biz_name, required_cols):
    """直接向本機 PostgreSQL information_schema 核對實體資料表與必要欄位是否存在。"""
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = current_schema() AND table_name = %s
                LIMIT 1
                """,
                (pgt,),
            )
            if not cur.fetchone():
                raise RuntimeError(
                    f"本機 PostgreSQL 缺少資料表 {pgt}（對應業務表「{biz_name}」），請先執行 schema.sql 初始化資料庫"
                )
            cur.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = %s
                """,
                (pgt,),
            )
            existing_cols = {r["column_name"] for r in cur.fetchall() if r.get("column_name")}
    missing = [c for c in required_cols if c not in existing_cols]
    if missing:
        raise RuntimeError(
            f"本機 PostgreSQL 資料表 {pgt}（業務表「{biz_name}」）缺少必要欄位：{', '.join(missing)}，請先套用最新 schema.sql"
        )


def ensure_table(name, fields=None, check_ledger=True):
    try:
        pgt = DB.pg_table(name)
    except (KeyError, ValueError) as exc:
        raise RuntimeError(f"本機 PostgreSQL 未定義業務表「{name}」之資料表對應") from exc
    req_cols = _PG_REQUIRED_COLS.get(pgt, ("record_id", "ledger_code", "seq", "fields"))
    # 先核對本機 PostgreSQL 表與欄位完整性（含 seq、ledger_code），再執行單帳套衝突檢核，
    # 避免缺表或缺 ledger_code 時提前在單帳套掃描拋出原始 SQL UndefinedTable/UndefinedColumn 錯誤。
    _verify_pg_table_schema(pgt, name, req_cols)
    if check_ledger:
        wb_core.get_base()
    print(f"  已核對本機 PostgreSQL 資料表 {name} -> {pgt}")
    return name


def ensure_link(src_tid, fname, dst_tid, rev_name, check_ledger=True):
    ensure_table(src_tid, check_ledger=False)
    ensure_table(dst_tid, check_ledger=False)
    src_pgt = DB.pg_table(src_tid)
    if src_pgt == "t_wallet_detail" and fname == "關聯：Transaction Report":
        _verify_pg_table_schema(src_pgt, src_tid, ("report_rid",))
    if check_ledger:
        wb_core.get_base()
    print(f"  已核對本機 PostgreSQL 關聯 {src_tid}.{fname} ↔ {dst_tid}.{rev_name}")


def build():
    print("=== 核對本機 PostgreSQL 錢包報表結構 ===")
    rep = ensure_table("Transaction Report", REPORT_FIELDS, check_ledger=False)
    det = ensure_table("Transaction Detail", DETAIL_FIELDS, check_ledger=False)

    print("=== 核對本機 PostgreSQL 關聯結構 ===")
    ensure_link(rep, "關聯：賣場", SHOP, "錢包報表", check_ledger=False)
    ensure_link(det, "關聯：Transaction Report", rep, "交易明細", check_ledger=False)

    # 確認三張表與必要欄位皆齊全後，再執行單帳套完整性檢核（保留 MultipleLedgersError 保護）
    wb_core.get_base()
    return rep, det


# ---------------------------------------------------------------- 解析
def dstr(v, with_time=False):
    """Excel 日期 → 標準日期字串（yyyy/MM/dd，不補不合法前導格式）"""
    if isinstance(v, (datetime, date)):
        d = v if isinstance(v, datetime) else datetime(v.year, v.month, v.day)
    elif isinstance(v, str):
        s = v.strip()
        m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
        if not m:
            return None
        d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                     int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0))
    else:
        return None
    if with_time:
        return f"{d.year}/{d.month:02d}/{d.day:02d} {d.hour:02d}:{d.minute:02d}:{d.second:02d}"
    return f"{d.year}/{d.month:02d}/{d.day:02d}"


CN = "零一二三四五六七八九十"


def cn_num(n):
    """1→一 2→二 … 10→十 11→十一 20→二十 21→二十一"""
    n = int(n)
    if n <= 0:
        return str(n)
    if n <= 10:
        return CN[n]
    if n < 20:
        return "十" + CN[n - 10]
    if n < 100:
        t, o = divmod(n, 10)
        return CN[t] + "十" + (CN[o] if o else "")
    return str(n)


def batch_label(n):
    return "第%s批" % cn_num(n)


def _day(v):
    """任何日期表示 → YYYY-MM-DD（比對用；資料庫回傳與解析結果格式可能不同）"""
    s = str(v or "").strip()
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if not m:
        return ""
    return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _ymof(v):
    d = _day(v)
    return d[:4] + d[5:7] if d else ""


def content_key(acct, start, end):
    """錢包報表的自然身分：帳號 + 開始日期 + 結束日期。

    2026-12-10 改：原本用「帳號 + 結算年月」當鍵，同月分批上傳會撞鍵，
    第二、三批的表頭被當成已存在而跳過。改用內容比對後，
    同名檔（檔名一樣、期間不同）可以各自建立表頭。
    """
    return (str(acct or "").strip(), _day(start), _day(end))


FULL_MONTH_LABEL = "整月"


def is_full_month(start, end):
    """整月報表：開始日為 1 號，且結束日為同一個月的最後一天。

    2026-12-11 新增。使用者反映月結營運商（02 人 有 7 位）會上傳整月報表，
    舊規則只看開始日期落在哪個 10 天區間，會把 12/01-12/31 標成「第一批」，
    語意錯誤；與分批報表混用時還會把後面的批次全部擠位、金額重複計算。
    """
    return _pu_is_full_month(_day(start) or start, _day(end) or end)


def _bucket(day):
    """日期落在哪個 10 天區間：1-10→1、11-20→2、21-31→3"""
    if day <= 10:
        return 1
    if day <= 20:
        return 2
    return 3


def rank_batches(items):
    """依開始日期決定第幾批 —— 日期優先、序號補位；整月報表獨立標「整月」。

    items: [{賣家帳號, 開始日期, 結束日期, ...}]
    回傳 {(帳號, 開始, 結束): "第一批"/"第二批"/.../"整月"}

    規則（使用者 2026-12-10 確認「本來就是根據它的日期來判斷它是第幾批次」）：
      1. 同一帳號同一年月內，把所有報表（線上既有 + 這次要匯入）依開始日期排序。
      2. 日期落在 1-10 / 11-20 / 21-31 → 基準序號 1 / 2 / 3。
      3. 同一個區間內若有多份（例如月結分五批），序號往後遞增。
      4. 整月報表（1 號 ~ 該月最後一天）標「整月」，不參與第N批編號，
         也不會擠掉其他批次的序號。

    效果：
      只上傳 11/21~11/30 一份 → 第三批（保留日期語意，不會被誤標成第一批）
      上傳 1-10、11-20、21-31 → 第一批、第二批、第三批
      上傳 1-6、7-12、13-18、19-24、25-31 → 第一批…第五批
      上傳 12/01~12/31 → 整月（不佔第N批）
    """
    groups = {}
    out = {}
    for it in items:
        k = content_key(it.get("賣家帳號"), it.get("開始日期"), it.get("結束日期"))
        if not k[0] or not k[1]:
            continue
        g = groups.setdefault((k[0], _ymof(it.get("開始日期"))), {"full": [], "part": {}})
        if is_full_month(it.get("開始日期"), it.get("結束日期")):
            out[k] = FULL_MONTH_LABEL
            g["full"].append(k)
        else:
            g["part"][k] = True
    for _, g in groups.items():
        n = 0
        for k in sorted(g["part"], key=lambda x: (x[1], x[2])):
            day = int(k[1][8:10])
            n = max(n + 1, _bucket(day))
            out[k] = batch_label(n)
    return out


def find_mix_conflicts(items):
    """同一帳號同年月同時存在「整月」與「分批」報表 → 金額會重複計算。

    回傳 [{acct, ym, full:[期間], part:[期間]}]
    """
    g = {}
    for it in items:
        k = content_key(it.get("賣家帳號"), it.get("開始日期"), it.get("結束日期"))
        if not k[0] or not k[1]:
            continue
        ym = _ymof(it.get("開始日期"))
        slot = g.setdefault((k[0], ym), {"full": [], "part": []})
        (slot["full"] if is_full_month(it.get("開始日期"), it.get("結束日期"))
         else slot["part"]).append(k)
    out = []
    for (acct, ym), v in sorted(g.items()):
        if v["full"] and v["part"]:
            out.append({
                "acct": acct, "ym": ym,
                "full": ["%s~%s" % (k[1], k[2]) for k in sorted(v["full"])],
                "part": ["%s~%s" % (k[1], k[2]) for k in sorted(v["part"])],
            })
    return out


def batch_of(start, end=None):
    """解析階段的預設批次（寫入時會被 rank_batches 覆蓋）。

    舊的日期硬分法（1-10/11-20/21-31）；整月報表回「整月」。
    """
    if end and is_full_month(start, end):
        return FULL_MONTH_LABEL
    if not start:
        return None
    s = str(start).strip()
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    day = int(m.group(3)) if m else None
    if day is None:
        return None
    if day <= 10:
        return "第一批"
    if day <= 20:
        return "第二批"
    return "第三批"


def ymkey(start):
    s = str(start).strip()
    m = re.match(r"(\d{4})[-/](\d{1,2})", s)
    return f"{m.group(1)}{int(m.group(2)):02d}" if m else None


def num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except Exception:
        return None


def parse(path):
    wb = None
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb["Transaction Report"] if "Transaction Report" in wb.sheetnames else wb.worksheets[0]

        # 掃前 20 列找「帳戶資訊」「總結資訊」「交易明細」
        acct = start = end = None
        inc_tot = exp_tot = cur = None
        inc_n = exp_n = None
        hdr_row = None
        for i in range(1, min(ws.max_row, 30) + 1):
            a = ws.cell(i, 1).value
            b = ws.cell(i, 2).value
            if a is None:
                continue
            key = str(a).strip()
            if key == "蝦皮帳號(賣家)":
                acct = str(b).strip() if b else None
            elif key == "開始日期":
                start = dstr(b)
            elif key == "結束日期":
                end = dstr(b)
            elif key == "進帳總計":
                inc_tot = num(ws.cell(i, 5).value)
                cur = str(ws.cell(i, 6).value).strip() if ws.cell(i, 6).value else None
                inc_n = num(ws.cell(i, 7).value)
            elif key == "支出總計":
                exp_tot = num(ws.cell(i, 5).value)
                exp_n = num(ws.cell(i, 7).value)
            elif key == "交易日期":
                hdr_row = i

        if not acct or not start:
            return None, "缺賣家帳號或開始日期"
        if hdr_row is None:
            return None, "找不到交易明細表頭（交易日期）"

        hdr = {}
        for c in range(1, ws.max_column + 1):
            h = ws.cell(hdr_row, c).value
            if h:
                hdr[str(h).strip()] = c

        want = ["交易日期", "交易類型", "描述", "訂單編號", "進帳/支出", "金額", "狀態", "損益", "待調整金額"]
        missing = [w for w in want if w not in hdr]
        if missing:
            return None, f"表頭缺欄：{missing}"

        rows = []
        for i in range(hdr_row + 1, ws.max_row + 1):
            dv = ws.cell(i, hdr["交易日期"]).value
            dt = dstr(dv, with_time=True)
            if not dt:
                continue
            amount = num(ws.cell(i, hdr["金額"]).value)
            rows.append({
                "交易日期": dt,
                "交易類型": (str(ws.cell(i, hdr["交易類型"]).value).strip()
                         if ws.cell(i, hdr["交易類型"]).value else None),
                "描述": (str(ws.cell(i, hdr["描述"]).value).strip()
                       if ws.cell(i, hdr["描述"]).value else None),
                "訂單編號": (str(ws.cell(i, hdr["訂單編號"]).value).strip()
                         if ws.cell(i, hdr["訂單編號"]).value else None),
                "進帳/支出": (str(ws.cell(i, hdr["進帳/支出"]).value).strip()
                          if ws.cell(i, hdr["進帳/支出"]).value else None),
                "金額": amount,
                "狀態": (str(ws.cell(i, hdr["狀態"]).value).strip()
                       if ws.cell(i, hdr["狀態"]).value else None),
                "損益": num(ws.cell(i, hdr["損益"]).value),
                "待調整金額": num(ws.cell(i, hdr["待調整金額"]).value),
            })

        return {
            "檔名": os.path.basename(path),
            "賣家帳號": acct,
            "開始日期": start,
            "結束日期": end,
            "進帳總計": inc_tot,
            "支出總計": exp_tot,
            "幣值": cur,
            "進帳筆數": inc_n,
            "支出筆數": exp_n,
            "批次": batch_of(start, end),
            "結算年月KEY": ymkey(start),
            "rows": rows,
        }, None
    except Exception as e:
        return None, f"Excel 解析失敗：{e}"
    finally:
        if wb is not None:
            wb.close()


def main():
    commit = "--import" in sys.argv
    rep, det = build()

    files = [f for f in sorted(glob.glob(os.path.join(SRC_DIR, "*.xlsx")))
             if not os.path.basename(f).startswith("~$")]

    print(f"\n=== 解析 {len(files)} 份 ===")
    ok, bad, n_new, n_dup = collect(files, commit=commit)
    for d in ok:
        print(f"  {d['檔名']:18}{d['賣家帳號']:14}{d['開始日期']}~{d['結束日期']} "
              f"{d['批次']:5} {d['rows']:>2} 筆 支出總計={d['支出總計'] or 0:>11,.0f} "
              f"新增 {d['new']} 重複 {d['dup']} 表頭{'新' if d['head_new'] else '既有'}")
    for f, e in bad:
        print(f"  ✗ {f:18}{e}")

    if not commit:
        print(f"\n（乾跑，未寫入。加 --import 真寫入）")
        return
    print(f"\n明細新增 {n_new} 筆（跳過重複 {n_dup} 筆）")
    print(f"失敗 {len(bad)} 份")


def collect(paths, commit=False, base=None, preparsed=None):
    """供工作台呼叫：解析一批錢包報表並（可選）寫入兩張表（以索引批次預取取代全表掃描）。

    回傳 (ok_list, bad_list, new_count, dup_count)
      ok_list 每筆：{檔名, 賣家帳號, 開始日期, 結束日期, 批次, 支出總計, rows, new, dup}
    """
    base_tok = base or wb_core.get_base()
    tbl = wb_core.list_base_tables(base_tok)
    rep, det = tbl["Transaction Report"], tbl["Transaction Detail"]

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
    if not parsed:
        return ok, bad, 0, 0

    accts = list(dict.fromkeys(d["賣家帳號"] for d in parsed if d.get("賣家帳號")))
    shops = DB.find_shops_by_accts(base_tok, accts)
    heads = DB.find_wallet_reports_by_accts(base_tok, accts)
    exist_rid, exist_batch, exist_no = {}, {}, set()
    for r in heads:
        ck = content_key(V.s(r.get("賣家帳號")), r.get("開始日期"), r.get("結束日期"))
        if ck[0] and ck[1]:
            exist_rid.setdefault(ck, r["record_id"])
            exist_batch.setdefault(ck, V.s(r.get("批次")))
        no = V.s(r.get("報表識別號"))
        if no:
            exist_no.add(no)

    # 批次排名：線上既有表頭（同帳號） + 這次要匯入的，一起依開始日期排序
    items = [{"賣家帳號": V.s(r.get("賣家帳號")), "開始日期": r.get("開始日期"),
              "結束日期": r.get("結束日期")} for r in heads]
    items += [{"賣家帳號": d["賣家帳號"], "開始日期": d["開始日期"],
               "結束日期": d["結束日期"]} for d in parsed]
    rank = rank_batches(items)

    # 整月與分批混用 → 金額重複計算，標記起來讓前端警告
    conflicts = find_mix_conflicts(items)
    conflict_map = {(c["acct"], c["ym"]): c for c in conflicts}

    # 既有表頭的批次若位移 → 更新
    upd_rep = {}
    for r in heads:
        ck = content_key(V.s(r.get("賣家帳號")), r.get("開始日期"), r.get("結束日期"))
        want = rank.get(ck)
        if want and V.s(r.get("批次")) != want:
            upd_rep[r["record_id"]] = {"批次": want}

    # 僅依本批出現之交易識別走索引預取，避免掃描全表百萬筆錢包明細
    all_tx_keys = []
    for d in parsed:
        for x in d["rows"]:
            all_tx_keys.append(
                f"{d['賣家帳號']}_{x['交易日期'].replace('/', '').replace(':', '').replace(' ', '')}_{int(x['金額'] or 0)}"
            )
    exist_det = DB.find_wallet_details_by_txids(base_tok, all_tx_keys)
    seen_ck = set(exist_rid.keys())

    new_rep, new_det, rid_map = [], [], {}
    for d in parsed:
        ck = content_key(d["賣家帳號"], d["開始日期"], d["結束日期"])
        bname = rank.get(ck) or d.get("批次") or "未分批"
        d["批次"] = bname

        rows_new = 0
        pending_det = []
        for x in d["rows"]:
            k = f"{d['賣家帳號']}_{x['交易日期'].replace('/', '').replace(':', '').replace(' ', '')}_{int(x['金額'] or 0)}"
            if k in exist_det:
                continue
            exist_det.add(k)
            rows_new += 1
            row = {"交易識別": k}
            row.update(x)
            row["賣家帳號"] = d["賣家帳號"]
            row["結算年月KEY"] = d["結算年月KEY"]
            row["批次"] = bname
            pending_det.append((ck, row))
        dup = len(d["rows"]) - rows_new
        head_new = ck not in seen_ck
        if head_new:
            seen_ck.add(ck)
        cf = conflict_map.get((d["賣家帳號"], _ymof(d["開始日期"])))
        ok.append({"檔名": d["檔名"], "賣家帳號": d["賣家帳號"],
                   "開始日期": d["開始日期"], "結束日期": d["結束日期"],
                   "批次": bname, "支出總計": d["支出總計"],
                   "rows": len(d["rows"]), "new": rows_new, "dup": dup,
                   "head_new": head_new,
                   "整月": is_full_month(d["開始日期"], d["結束日期"]),
                   "混用": cf,
                   "支出筆數": d["支出筆數"], "結算年月KEY": d["結算年月KEY"]})

        if head_new:
            no = "WLT-%s-%s" % (d["賣家帳號"], _day(d["開始日期"]).replace("-", ""))
            if no in exist_no:      # 同帳號同開始日但結束日不同 → 加結束日區分
                no = "%s-%s" % (no, _day(d["結束日期"]).replace("-", ""))
            exist_no.add(no)
            row = {"報表識別號": no, "賣家帳號": d["賣家帳號"],
                   "開始日期": d["開始日期"], "結束日期": d["結束日期"],
                   "進帳總計": d["進帳總計"], "支出總計": d["支出總計"],
                   "幣值": d["幣值"], "進帳筆數": d["進帳筆數"],
                   "支出筆數": d["支出筆數"], "批次": bname,
                   "結算年月KEY": d["結算年月KEY"]}
            if d["賣家帳號"] in shops:
                row["關聯：賣場"] = [shops[d["賣家帳號"]]]
            new_rep.append((ck, row))
        elif ck in exist_rid:
            rid_map[ck] = exist_rid[ck]

        new_det.extend(pending_det)

    if not commit:
        return ok, bad, len(new_det), sum(x["dup"] for x in ok)

    rid_by_ck = dict(exist_rid)
    if new_rep:
        created_ids = V.batch_create(base_tok, rep, [row for _, row in new_rep])
        for (ck, _), rid in zip(new_rep, created_ids):
            rid_by_ck[ck] = rid
    if upd_rep:
        V.batch_update(base_tok, rep, upd_rep)
        # 僅依受位移影響的表頭走索引讀取對應明細，不掃全表
        upd_det = {}
        for r in DB.find_wallet_details_by_report_rids(base_tok, list(upd_rep.keys())):
            link = r.get("關聯：Transaction Report")
            lids = [x.get("id") if isinstance(x, dict) else x
                    for x in (link if isinstance(link, list) else [])]
            for rep_rid in lids:
                if rep_rid in upd_rep:
                    want_b = upd_rep[rep_rid]["批次"]
                    if V.s(r.get("批次")) != want_b:
                        upd_det[r["record_id"]] = {"批次": want_b}
                    break
        if upd_det:
            V.batch_update(base_tok, det, upd_det)

    rows = []
    for ck, row in new_det:
        rid = rid_by_ck.get(ck)
        if rid:
            row["關聯：Transaction Report"] = [rid]
        rows.append(row)
    if rows:
        V.batch_create(base_tok, det, rows)
    return ok, bad, len(rows), sum(x["dup"] for x in ok)


if __name__ == "__main__":
    main()
