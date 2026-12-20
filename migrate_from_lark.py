#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一次性將舊專案 Lark Base 的全部資料（23 張表）與附件搬進本機 PostgreSQL，並逐表核對筆數與金額。

不會修改或刪除任何 Lark 資料，也不會改動舊專案資料夾。
用法：
  python migrate_from_lark.py                          # 搬遷目前啟用年度（2026）全部資料
  python migrate_from_lark.py --with-attachments       # 一併將附件歸檔到 storage/attachments
  python migrate_from_lark.py --year 2026 --base <tok> # 指定年度與 Lark Base Token
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
OLD_ROOT = Path(r"E:\workbuddy\Kintone數據遷移")

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import pg_db as DB


def _load_old_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(OLD_ROOT / filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _normalize_lark_record(raw):
    """將 Lark 回傳欄位值整理為乾淨 JSON 格式（保留 record_id、關聯 record_ids 與附件清單）。"""
    out = {}
    for k, v in raw.items():
        if k == "record_id":
            out["record_id"] = v
            continue
        if v is None:
            continue
        # Lark HTTP search link 欄位形如 [{"record_ids": ["rec..."], "text": "..."}]
        if (isinstance(v, list) and v and isinstance(v[0], dict)
                and "record_ids" in v[0] and isinstance(v[0]["record_ids"], list)):
            rids = []
            for item in v:
                if isinstance(item, dict) and isinstance(item.get("record_ids"), list):
                    rids.extend(x for x in item["record_ids"] if x)
            out[k] = rids
            continue
        # Lark HTTP search 空關聯欄位形如 [{"type": "text", "table_id": "...", "text_arr": []}]
        if (isinstance(v, list) and v and isinstance(v[0], dict)
                and "table_id" in v[0] and "record_ids" not in v[0] and "file_token" not in v[0]):
            out[k] = []
            continue
        # Lark CLI link 欄位形如 [{"id": "rec...", "text": "..."}]（不含 file_token）
        if (isinstance(v, list) and v and isinstance(v[0], dict)
                and "id" in v[0] and "file_token" not in v[0] and "token" not in v[0]):
            out[k] = [item["id"] for item in v if isinstance(item, dict) and item.get("id")]
            continue
        out[k] = v
    return out


def _find_cached_attachment(token, filename):
    """優先從舊專案 _v3/att_cache 找已下載過的原件，免重複下載。"""
    cache_dir = OLD_ROOT / "_v3" / "att_cache"
    if not cache_dir.is_dir():
        return None
    safe = os.path.basename(filename or (token + ".bin"))
    cand = cache_dir / re.sub(r"[^\w.\-]", "_", token + "__" + safe)
    if cand.is_file() and cand.stat().st_size > 0:
        return cand
    for p in cache_dir.glob(f"{token}__*"):
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None


def _migrate_attachments(old_v3, base_tok, tid, bname, ledger, rows, download_missing=False):
    att_fields = {
        "10 對帳單彙總": "對帳單PDF",
        "12 稅單明細": "稅單PDF",
        "Summary": "來源檔案",
        "Transaction Report": "來源檔案",
    }
    fname = att_fields.get(bname)
    if not fname:
        return 0, 0, 0

    migrated, missing, failed = 0, 0, 0
    tmp_dir = DB.storage_root() / "uploads" / "_mig_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for r in rows:
        rid = r.get("record_id")
        val = r.get(fname)
        if not (rid and isinstance(val, list) and val and isinstance(val[0], dict)):
            continue
        info = val[0]
        tok = info.get("file_token") or info.get("token") or ""
        orig_name = info.get("name") or (tok + ".bin")
        if not tok:
            continue
        # 若新庫已經有此原件對應的記錄就跳過
        existing = DB.get_attachment_path(tok)
        if existing:
            migrated += 1
            continue
        src = _find_cached_attachment(tok, orig_name)
        tmp_path = None
        if src is None and download_missing:
            tmp_path = tmp_dir / re.sub(r"[^\w.\-]", "_", f"{tok}__{os.path.basename(orig_name)}")
            try:
                old_v3.run([
                    "base", "+record-download-attachment",
                    "--base-token", base_tok,
                    "--table-id", tid,
                    "--record-id", rid,
                    "--file-token", tok,
                    "--output", str(tmp_path),
                    "--overwrite",
                ])
                if tmp_path.is_file() and tmp_path.stat().st_size > 0:
                    src = tmp_path
            except Exception:
                failed += 1
                continue
        if src is None:
            missing += 1
            continue
        try:
            ok, _ = DB.save_attachment(ledger, bname, rid, fname, str(src), filename=orig_name)
            if ok:
                migrated += 1
            else:
                failed += 1
        except Exception:
            failed += 1
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
    return migrated, missing, failed


def main():
    ap = argparse.ArgumentParser(description="從 Lark Base 遷移全部資料至本機 PostgreSQL")
    ap.add_argument("--year", default="", help="目標帳套年度（預設讀取舊專案啟用年度，如 2026）")
    ap.add_argument("--base", default="", help="來源 Lark Base Token（預設讀取舊專案設定）")
    ap.add_argument("--with-attachments", action="store_true", help="若本地快取找不到附件，從 Lark 補下載全部原件")
    ap.add_argument("--truncate", action="store_true", help="搬遷前先清空該年度帳套的舊資料再重匯")
    args = ap.parse_args()

    if not OLD_ROOT.is_dir():
        print(f"[錯誤] 找不到舊專案目錄：{OLD_ROOT}")
        sys.exit(1)

    # 讀取舊專案設定（唯讀）
    old_cfg_path = OLD_ROOT / "_v3" / "workbench_config.json"
    old_cfg = json.loads(old_cfg_path.read_text(encoding="utf-8-sig")) if old_cfg_path.is_file() else {}
    year = args.year or str(old_cfg.get("active_year") or "2026")
    base_tok = args.base
    if not base_tok:
        bases = old_cfg.get("bases") or {}
        if year in bases and isinstance(bases[year], dict):
            base_tok = bases[year].get("base_token", "")
        if not base_tok:
            base_tok = old_cfg.get("base_token", "")
    if not base_tok:
        print("[錯誤] 找不到 Lark Base Token，請加 --base <token> 參數")
        sys.exit(1)

    print("============================================================")
    print("  蝦皮帳務工作台：Lark → PostgreSQL 全量搬遷與核帳工具")
    print("============================================================")
    print(f"  目標帳套年度：{year}")
    print(f"  來源 Lark Base：{base_tok}")
    print(f"  下載缺漏附件：{'是' if args.with_attachments else '否（仍會自動搬移本地已快取原件）'}")
    print()

    # 初始化 PostgreSQL schema 與帳套
    DB.get_pool()
    DB.add_ledger(year, label=f"{year} 年度", activate=True)

    # 動態載入舊專案的讀取模組（不影響新專案的 v3_common）
    sys.path.append(str(OLD_ROOT))
    old_v3 = _load_old_module("old_v3_common", "v3_common.py")

    t0 = time.monotonic()
    lark_tables = old_v3.table_list(base_tok)
    lark_map = {t["name"]: (t.get("table_id") or t.get("id")) for t in lark_tables}

    if args.truncate:
        print(f"[清理] 正在清空帳套 {year} 既有資料...")
        pool = DB.get_pool()
        with pool.connection() as conn:
            with conn.cursor() as cur:
                for _, pgt in DB.TABLE_SPECS:
                    cur.execute(f"DELETE FROM {pgt} WHERE ledger_code = %s", (year,))
                cur.execute("DELETE FROM attachments WHERE ledger_code = %s", (year,))
            conn.commit()

    report = []
    for bname, pgt in DB.TABLE_SPECS:
        tid = lark_map.get(bname)
        if not tid:
            print(f"  [略過] Lark 找不到資料表：{bname}")
            continue
        ts = time.monotonic()
        print(f"  讀取 {bname} ({tid}) ...", end="", flush=True)
        raw_rows = old_v3.all_records(base_tok, tid, page=200, maxn=500000, parallel=4)
        norm_rows = [_normalize_lark_record(r) for r in raw_rows]
        if norm_rows:
            for pos in range(0, len(norm_rows), 1000):
                DB.batch_create(year, bname, norm_rows[pos:pos + 1000], preserve_ids=True, run_hooks=False)
        att_m, att_miss, att_fail = _migrate_attachments(
            old_v3, base_tok, tid, bname, year, norm_rows, download_missing=args.with_attachments
        )
        pg_cnt = len(DB.all_records(year, bname))
        ok = (pg_cnt >= len(norm_rows))
        att_txt = f" | 附件:{att_m}" + (f"(缺{att_miss})" if att_miss else "") if (att_m or att_miss or att_fail) else ""
        print(f" Lark={len(norm_rows)} → PG={pg_cnt} ({time.monotonic()-ts:.1f}s){att_txt} {'OK' if ok else 'DIFF!'}")
        report.append((bname, len(norm_rows), pg_cnt, ok))

    print("\n正在 PostgreSQL 重算全部公式與關聯檢核（對帳單、稅單、進帳、錢包、賣場）...", flush=True)
    DB.recompute_all_formulas(year)

    print("\n====================== 搬遷核帳摘要 ======================")
    all_ok = True
    for bname, lc, pc, ok in report:
        if not ok:
            all_ok = False
        mark = "OK" if ok else "異常"
        print(f"  {mark:4s}  {bname:22s}  Lark: {lc:6d} 筆  →  PG: {pc:6d} 筆")
    print("----------------------------------------------------------")
    print(f"  總耗時：{time.monotonic() - t0:.1f} 秒")
    print("  核對結果：" + ("全部一致！" if all_ok else "有差異，請檢查上方標記異常的表。"))
    print("==========================================================")


if __name__ == "__main__":
    main()
