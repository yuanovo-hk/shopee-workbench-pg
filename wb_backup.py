# -*- coding: utf-8 -*-
"""網頁內建一鍵資料庫備份與備份狀態管理（相容 Windows 本機與群暉 NAS Docker 容器）。"""
import datetime
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

import pg_db as DB

HERE = Path(__file__).resolve().parent
BACKUP_DIR = HERE / "backups"
_BACKUP_LOCK = threading.Lock()
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.(sql|sql\.gz)$")

# 原件庫統計快取（避免每次開啟頁面都掃描 3,000 份檔案）
_STOR_CACHE = {"ts": 0.0, "files": 0, "bytes": 0}


def _ensure_backup_dir():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return BACKUP_DIR


def _storage_stats(force=False):
    now = time.time()
    if not force and (now - _STOR_CACHE["ts"]) < 60:
        return _STOR_CACHE["files"], _STOR_CACHE["bytes"]
    att_dir = DB.storage_root() / "attachments"
    n_files = 0
    n_bytes = 0
    if att_dir.is_dir():
        for root, _, files in os.walk(att_dir):
            for fn in files:
                fp = os.path.join(root, fn)
                try:
                    n_bytes += os.path.getsize(fp)
                    n_files += 1
                except OSError:
                    pass
    _STOR_CACHE["ts"] = now
    _STOR_CACHE["files"] = n_files
    _STOR_CACHE["bytes"] = n_bytes
    return n_files, n_bytes


def _human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} GB"


def _sql_literal(val):
    """將 Python 值轉為合法的 PostgreSQL SQL 常值（支援 NULL/bool/int/float/dict/list/datetime/str）。"""
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, (dict, list)):
        s = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
        return "'" + s.replace("'", "''") + "'::jsonb"
    if isinstance(val, (datetime.datetime, datetime.date)):
        s = val.isoformat()
        return "'" + s.replace("'", "''") + "'"
    s = str(val)
    return "'" + s.replace("'", "''") + "'"


def _dump_pure_python_gz(out_path: Path):
    """純 Python 經由 psycopg 匯出完整 PostgreSQL SQL（gzip 壓縮），免依賴 pg_dump。"""
    schema_path = HERE / "schema.sql"
    schema_sql = schema_path.read_text(encoding="utf-8") if schema_path.is_file() else ""

    pool = DB.get_pool()
    total_rows = 0
    table_counts = {}

    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    try:
        with gzip.open(tmp_path, "wt", encoding="utf-8", compresslevel=6) as gz:
            gz.write("-- Shopee Finance Workbench PostgreSQL Backup (Pure-Python SQL Dump)\n")
            gz.write(f"-- Generated at: {time.strftime('%Y-%m-%d %H:%M:%S %z')}\n")
            gz.write("SET client_encoding = 'UTF8';\n")
            gz.write("SET standard_conforming_strings = on;\n\n")
            if schema_sql:
                gz.write(schema_sql.rstrip() + "\n\n")

            gz.write("BEGIN;\n")
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    # 取得所有 public schema 的實體資料表
                    cur.execute(
                        """
                        SELECT tablename
                        FROM pg_tables
                        WHERE schemaname = 'public'
                        ORDER BY tablename
                        """
                    )
                    tables = [r["tablename"] for r in cur.fetchall()]

                    # 取得每張表非 GENERATED 的欄位清單
                    for tbl in tables:
                        cur.execute(
                            """
                            SELECT a.attname
                            FROM pg_attribute a
                            JOIN pg_class c ON c.oid = a.attrelid
                            JOIN pg_namespace n ON n.oid = c.relnamespace
                            WHERE n.nspname = 'public'
                              AND c.relname = %s
                              AND a.attnum > 0
                              AND NOT a.attisdropped
                              AND a.attgenerated = ''
                            ORDER BY a.attnum
                            """,
                            (tbl,),
                        )
                        cols = [r["attname"] for r in cur.fetchall()]
                        if not cols:
                            continue
                        col_sql = ", ".join(f'"{c}"' for c in cols)
                        gz.write(f'\n-- Table: {tbl}\nTRUNCATE TABLE "{tbl}" RESTART IDENTITY CASCADE;\n')

                        # 分批串流讀取，避免大表一次佔用過多記憶體
                        cnt = 0
                        with conn.cursor(name=f"bkp_{tbl[:24]}") as sc:
                            sc.itersize = 500
                            sc.execute(f'SELECT {col_sql} FROM "{tbl}"')
                            batch_vals = []
                            for row in sc:
                                vals = ", ".join(_sql_literal(row[c]) for c in cols)
                                batch_vals.append(f"({vals})")
                                cnt += 1
                                if len(batch_vals) >= 100:
                                    gz.write(f'INSERT INTO "{tbl}" ({col_sql}) VALUES\n  ' + ",\n  ".join(batch_vals) + ";\n")
                                    batch_vals.clear()
                            if batch_vals:
                                gz.write(f'INSERT INTO "{tbl}" ({col_sql}) VALUES\n  ' + ",\n  ".join(batch_vals) + ";\n")
                        table_counts[tbl] = cnt
                        total_rows += cnt

                    # 重設所有序列（BIGSERIAL）避免還原後主鍵衝突
                    cur.execute(
                        """
                        SELECT c.relname AS tbl, a.attname AS col,
                               pg_get_serial_sequence(format('public.%I', c.relname), a.attname) AS seq_name
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        JOIN pg_attribute a ON a.attrelid = c.oid
                        WHERE n.nspname = 'public' AND c.relkind = 'r'
                          AND a.attnum > 0 AND NOT a.attisdropped
                        """
                    )
                    for r in cur.fetchall():
                        if r.get("seq_name"):
                            t, c, s = r["tbl"], r["col"], r["seq_name"]
                            gz.write(
                                f"SELECT setval('{s}', COALESCE((SELECT MAX(\"{c}\") FROM \"{t}\"), 1), true);\n"
                            )
            gz.write("\nCOMMIT;\n")
        tmp_path.replace(out_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return {"engine": "pure_python_sql_gz", "tables": len(table_counts), "rows": total_rows}


def _try_pg_dump_gz(out_path: Path):
    """若系統 PATH 已有 pg_dump，優先使用 pg_dump 串流壓縮；失敗則回傳 None 由純 Python 接手。"""
    exe = shutil.which("pg_dump")
    if not exe:
        return None
    cfg = DB.load_config().get("pg") or {}
    host = os.environ.get("PGHOST") or cfg.get("host") or "127.0.0.1"
    port = str(os.environ.get("PGPORT") or cfg.get("port") or "5433")
    dbname = os.environ.get("PGDATABASE") or cfg.get("database") or "shopee_finance"
    user = os.environ.get("PGUSER") or cfg.get("user") or "shopee"
    password = os.environ.get("PGPASSWORD") or cfg.get("password") or "shopee_local_2026"

    env = dict(os.environ)
    env["PGPASSWORD"] = password
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    try:
        proc = subprocess.Popen(
            [exe, "-h", host, "-p", port, "-U", user, "-d", dbname, "--clean", "--if-exists"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        with gzip.open(tmp_path, "wb", compresslevel=6) as gz:
            assert proc.stdout is not None
            shutil.copyfileobj(proc.stdout, gz, length=65536)
        _, err = proc.communicate(timeout=180)
        if proc.returncode != 0:
            tmp_path.unlink(missing_ok=True)
            return None
        tmp_path.replace(out_path)
        return {"engine": "pg_dump_gz"}
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        return None


def get_backup_status(force=False):
    """掃描 backups/ 資料夾與附件庫，回傳備份健康狀態與歷史備份清單。"""
    bdir = _ensure_backup_dir()
    files = []
    total_bytes = 0
    for p in bdir.iterdir():
        if not p.is_file() or not _SAFE_NAME_RE.match(p.name):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        total_bytes += st.st_size
        mtime = st.st_mtime
        files.append({
            "name": p.name,
            "size_bytes": st.st_size,
            "size_text": _human_size(st.st_size),
            "mtime": mtime,
            "created_at": datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    files.sort(key=lambda x: x["mtime"], reverse=True)

    if files:
        latest = files[0]
        age_sec = max(0.0, time.time() - latest["mtime"])
        days_since = int(age_sec // 86400)
        hours_since = round(age_sec / 3600.0, 1)
        if days_since <= 3:
            level = "ok"
            label = "今天已備份" if days_since == 0 else f"{days_since} 天前備份"
        elif days_since <= 7:
            level = "warn"
            label = f"已 {days_since} 天未備份"
        else:
            level = "danger"
            label = f"已 {days_since} 天未備份（建議立即備份）"
        last_at = latest["created_at"]
        last_name = latest["name"]
    else:
        days_since = None
        hours_since = None
        level = "never"
        label = "尚未建立備份"
        last_at = ""
        last_name = ""

    att_files, att_bytes = _storage_stats(force=force)
    return {
        "ok": True,
        "backup_dir": str(bdir),
        "level": level,
        "label": label,
        "days_since": days_since,
        "hours_since": hours_since,
        "last_backup_at": last_at,
        "last_backup_file": last_name,
        "backup_count": len(files),
        "total_size_bytes": total_bytes,
        "total_size_text": _human_size(total_bytes),
        "attachments_count": att_files,
        "attachments_size_bytes": att_bytes,
        "attachments_size_text": _human_size(att_bytes),
        "running": _BACKUP_LOCK.locked(),
        "files": files[:50],
    }


def run_backup(ledger=None, operator="管理者"):
    """立即執行資料庫備份，產出壓縮 SQL 檔至 backups/ 並寫入稽核紀錄。"""
    if not _BACKUP_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "目前已有備份任務進行中，請稍候片刻再試"}
    t0 = time.time()
    try:
        ledger = (ledger or "").strip() or DB.resolve_single_ledger()
        bdir = _ensure_backup_dir()
        ts = time.strftime("%Y%m%d_%H%M%S")
        fname = f"shopee_finance_{ts}.sql.gz"
        out_path = bdir / fname

        info = _try_pg_dump_gz(out_path)
        if info is None:
            info = _dump_pure_python_gz(out_path)

        size_bytes = out_path.stat().st_size if out_path.is_file() else 0
        elapsed = round(time.time() - t0, 2)
        try:
            DB.log_system_audit(
                ledger,
                action="BACKUP",
                table_name="系統備份",
                record_id=fname,
                summary=f"建立資料庫備份 {fname}（{_human_size(size_bytes)}，耗時 {elapsed}s）",
                operator=operator,
                after_data={"file": fname, "size_bytes": size_bytes, "elapsed_sec": elapsed, **info},
            )
        except DB.MultipleLedgersError:
            raise
        except Exception:
            pass
        return {
            "ok": True,
            "file": fname,
            "size_bytes": size_bytes,
            "size_text": _human_size(size_bytes),
            "elapsed_sec": elapsed,
            **info,
        }
    except DB.MultipleLedgersError:
        raise
    except Exception as e:
        return {"ok": False, "error": f"備份失敗：{e}"}
    finally:
        _BACKUP_LOCK.release()


def get_backup_file_path(filename):
    fn = (filename or "").strip()
    if not _SAFE_NAME_RE.match(fn):
        return None
    p = (_ensure_backup_dir() / fn).resolve()
    if p.parent != _ensure_backup_dir().resolve() or not p.is_file():
        return None
    return p


def delete_backup_file(filename, ledger=None, operator="管理者"):
    p = get_backup_file_path(filename)
    if not p:
        return {"ok": False, "error": "找不到指定的備份檔案或檔名不合法"}
    ledger = (ledger or "").strip() or DB.resolve_single_ledger()
    sz = p.stat().st_size
    p.unlink()
    try:
        DB.log_system_audit(
            ledger,
            action="DELETE_BACKUP",
            table_name="系統備份",
            record_id=p.name,
            summary=f"刪除備份檔 {p.name}（{_human_size(sz)}）",
            operator=operator,
        )
    except DB.MultipleLedgersError:
        raise
    except Exception:
        pass
    return {"ok": True, "deleted": p.name}
