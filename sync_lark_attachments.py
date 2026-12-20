#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""高速多執行緒補下載工具：將尚未落地到本機 storage/attachments 的全部 Lark 原件（PDF / Excel）補齊。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
OLD_ROOT = Path(r"E:\workbuddy\Kintone數據遷移")

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(OLD_ROOT) not in sys.path:
    sys.path.append(str(OLD_ROOT))

import pg_db as DB
import lark_http

ATT_TABLES = [
    ("12 稅單明細", "t_12_tax", "稅單PDF"),
    ("10 對帳單彙總", "t_10_settlement", "對帳單PDF"),
    ("Summary", "t_income_summary", "來源檔案"),
    ("Transaction Report", "t_wallet_report", "來源檔案"),
]


def _download_bytes(host, lark_tok, table_id, retries=4):
    extra = json.dumps({"bitablePerm": {"tableId": table_id, "rev": 0}}, separators=(",", ":"))
    url = f"{host}/open-apis/drive/v1/medias/{lark_tok}/download?extra=" + urllib.parse.quote(extra)
    last_err = ""
    for attempt in range(retries):
        try:
            auth = lark_http.token()
            req = urllib.request.Request(url, headers={"Authorization": "Bearer " + auth})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
                if data:
                    return data, None
                last_err = "empty response"
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
            if e.code == 401:
                lark_http._tok["exp"] = 0.0
            elif e.code == 429 or e.code >= 500:
                time.sleep(0.8 * (attempt + 1))
                continue
            else:
                break
        except Exception as e:
            last_err = str(e)[:120]
        time.sleep(0.6 * (attempt + 1))
    return None, last_err


def _store_bytes(ledger, bname, pgt, record_id, field_name, filename, data):
    sha = hashlib.sha256(data).hexdigest()
    token = "att_" + secrets.token_hex(12)
    ext = Path(filename).suffix.lower()
    safe_ext = "".join(ch for ch in ext if ch.isalnum() or ch == ".")[:10]
    rel_dir = Path("attachments") / ledger / sha[:2]
    abs_dir = DB.storage_root() / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    rel_path = (rel_dir / f"{token}{safe_ext}").as_posix()
    (DB.storage_root() / rel_path).write_bytes(data)

    att_entry = [{"name": filename, "file_token": token, "size": len(data)}]
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (token, ledger, bname, record_id, field_name, filename, sha, len(data), rel_path),
            )
            cur.execute(
                f"UPDATE {pgt} SET fields = fields || %s::jsonb, updated_at = now() WHERE ledger_code = %s AND record_id = %s",
                (json.dumps({field_name: att_entry}, ensure_ascii=False), ledger, record_id),
            )
        conn.commit()
    return token


def main():
    year = "2026"
    workers = 8
    old_cfg = json.loads((OLD_ROOT / "_v3" / "workbench_config.json").read_text(encoding="utf-8-sig"))
    base_tok = (old_cfg.get("bases", {}).get(year, {}) or {}).get("base_token") or old_cfg.get("base_token")
    if not base_tok or not lark_http.available():
        print("[錯誤] 無法讀取 Lark HTTP 憑證或 Base Token")
        sys.exit(1)

    spec = importlib.util.spec_from_file_location("old_v3", str(OLD_ROOT / "v3_common.py"))
    old_v3 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old_v3)
    tmap = {x["name"]: (x.get("table_id") or x.get("id")) for x in old_v3.table_list(base_tok)}
    host = lark_http._cfg()["host"]

    # 收集所有待補下載任務
    pool = DB.get_pool()
    tasks = []
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT token FROM attachments WHERE ledger_code = %s", (year,))
            have = {r["token"] for r in cur.fetchall()}
            for bname, pgt, fname in ATT_TABLES:
                tid = tmap.get(bname)
                if not tid:
                    continue
                cur.execute(f"SELECT record_id, fields->%s AS att FROM {pgt} WHERE ledger_code = %s", (fname, year))
                for r in cur.fetchall():
                    v = r["att"]
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        tok = v[0].get("file_token") or v[0].get("token") or ""
                        nm = v[0].get("name") or (tok + ".bin")
                        if tok and tok not in have:
                            tasks.append((bname, pgt, tid, r["record_id"], fname, tok, nm))

    print(f"待補下載原件總數：{len(tasks)} 份（並行數：{workers}）", flush=True)
    if not tasks:
        print("全部附件都已存在於本機檔案庫，無需下載！")
        return

    t0 = time.monotonic()
    ok_n, fail_n = 0, 0
    per_tbl = {}
    failed_list = []

    def _work(job):
        bname, pgt, tid, rid, fname, tok, nm = job
        data, err = _download_bytes(host, tok, tid)
        if not data:
            return False, bname, nm, err or "download failed"
        try:
            _store_bytes(year, bname, pgt, rid, fname, nm, data)
            return True, bname, nm, len(data)
        except Exception as e:
            return False, bname, nm, str(e)[:120]

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_work, job) for job in tasks]
        for idx, fut in enumerate(as_completed(futs), 1):
            ok, bname, nm, info = fut.result()
            if ok:
                ok_n += 1
                per_tbl[bname] = per_tbl.get(bname, 0) + 1
            else:
                fail_n += 1
                failed_list.append((bname, nm, info))
            if idx % 150 == 0 or idx == len(tasks):
                elapsed = time.monotonic() - t0
                rate = idx / max(elapsed, 0.1)
                print(f"  進度 {idx}/{len(tasks)}（成功 {ok_n}、失敗 {fail_n}，{rate:.1f} 份/秒，已耗時 {elapsed:.1f}s）", flush=True)

    print("\n================ 補下載結果摘要 ================")
    for bname, _, _ in ATT_TABLES:
        print(f"  {bname:20s}：本次補齊 {per_tbl.get(bname, 0)} 份")
    print(f"  合計成功：{ok_n} 份，失敗：{fail_n} 份，總耗時：{time.monotonic()-t0:.1f} 秒")
    if failed_list:
        print("  失敗清單（前 10 筆）：")
        for bname, nm, err in failed_list[:10]:
            print(f"    [{bname}] {nm}: {err}")


if __name__ == "__main__":
    main()
