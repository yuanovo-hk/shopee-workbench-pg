#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""單帳套架構清理 + 飛書殘留移除 + PostgreSQL 併發鎖等待保護 + 雜支細項管理 + 資金警報自動化測試。

絕不連線正式 PostgreSQL 資料庫或既有容器，完整覆蓋：
1. 全新空庫：初始化單一識別（非 2026）、雜支細項 CRUD 與雜支記帳增改刪全流程
2. 既有單庫（非 2026 如 '2025' 與 'shop_main'）：動態解析唯一 ledger_code，無硬編碼 2026
3. 舊多庫防誤讀寫：ledgers 或業務表存在 >=2 個 ledger_code 時安全阻擋（HTTP 409），零合併、零刪除、零改動
4. 原多帳套 API 失效（/api/bases* 回 404）、正常請求不帶 ledger_code 成功、舊參數不改歸屬
5. 歷史與關帳保護：改名／軟刪除不改歷史、併發停用與新增同交易列鎖互斥、快取 epoch 防遲到回填、Unicode 空白正規化與全形空白保留
6. 跨年報表與 GET /api/fund-alerts 三情境回歸（初次讀取 200、快取命中 200、force=1 200 無 NameError）
7. 無飛書設定啟動、pg_write/pg_delete 更名、歷史附件讀取與非 2026 單庫備份相容、全倉零飛書殘留掃描
8. 三種併發等鎖後覆寫／錯帳回歸時序（UPSERT 等鎖跨歸屬、POST /api/write 編輯等鎖跨歸屬、FOR SHARE 分類等鎖後外部提交他碼）與正常同碼回歸
"""
from __future__ import annotations

import copy
import datetime
from http.server import ThreadingHTTPServer
import json
import os
import re
import sys
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import psycopg
from psycopg.types.json import Jsonb
import pg_db as DB
import v3_build_wallet_report as WR
import v3_common as V
import wb_backup
import wb_cache
import wb_core as C
import wb_reports
import workbench_server as SRV


def _norm_sub_sql(val):
    s = str(val or "")
    return re.sub(r"[\s\u3000\u00a0\u202f]+", " ", s).strip().lower()


def _unwrap_jsonb(val):
    if isinstance(val, Jsonb):
        return copy.deepcopy(val.obj)
    return copy.deepcopy(val)


class InMemoryPGStore:
    """執行緒安全記憶體 PostgreSQL 模擬器（涵蓋全部 29 張表之單帳套掃描、交易提交／回滾、唯一索引與列鎖）。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._sub_row_lock = threading.Lock()
        self.state = {"ledgers": []}
        for pgt in DB._LEDGER_DATA_TABLES:
            self.state[pgt] = []
        self._exp_seq = 1
        self.on_subitem_for_share = None
        self.on_upsert_wait = None
        self.on_row_lock_wait = None
        self.forbid_expense_mutation = False
        self.pg_schema = {
            "t_wallet_report": {"record_id", "ledger_code", "seq", "fields", "report_key", "acct", "ym_key", "batch"},
            "t_wallet_detail": {"record_id", "ledger_code", "seq", "fields", "report_rid", "acct", "ym_key", "tx_id"},
            "t_05_shop": {"record_id", "ledger_code", "seq", "fields", "acct", "shop_no", "acct_type"},
        }

    def add_ledger_row(self, code, label="PostgreSQL 總帳庫", is_active=True):
        with self._lock:
            self.state["ledgers"].append({
                "code": code, "year": code, "label": label, "is_active": is_active,
            })

    def add_expense(self, ledger, record_id, fields):
        with self._lock:
            f = copy.deepcopy(fields)
            ym = str(f.get("結算年月") or f.get("結算年月KEY") or "")
            self.state["t_17_expense"].append({
                "record_id": record_id,
                "ledger_code": ledger,
                "seq": self._exp_seq,
                "fields": f,
                "ym_key": ym,
                "created_at": datetime.datetime(2026, 12, 1, 10, 0, 0),
                "updated_at": datetime.datetime(2026, 12, 1, 10, 0, 0),
            })
            self._exp_seq += 1

    def lock_month(self, ledger, ym_key):
        with self._lock:
            self.state["closed_months"].append({
                "ledger_code": ledger,
                "ym_key": ym_key,
                "locked_by": "測試管理者",
                "note": "測試關帳",
                "locked_at": datetime.datetime(2026, 12, 1, 12, 0, 0),
            })

    def add_person(self, ledger, record_id, name, role="營運商"):
        with self._lock:
            self.state["t_02_person"].append({
                "record_id": record_id,
                "ledger_code": ledger,
                "seq": len(self.state["t_02_person"]) + 1,
                "fields": {"名稱": name, "角色": role},
            })

    def add_shop(self, ledger, record_id, fields):
        with self._lock:
            self.state["t_05_shop"].append({
                "record_id": record_id,
                "ledger_code": ledger,
                "seq": len(self.state["t_05_shop"]) + 1,
                "fields": copy.deepcopy(fields),
            })

    def add_wallet_detail(self, ledger, record_id, fields):
        with self._lock:
            self.state["t_wallet_detail"].append({
                "record_id": record_id,
                "ledger_code": ledger,
                "seq": len(self.state["t_wallet_detail"]) + 1,
                "fields": copy.deepcopy(fields),
            })

    def add_attachment(self, ledger, token, table_name, record_id, filename):
        with self._lock:
            self.state["attachments"].append({
                "token": token,
                "ledger_code": ledger,
                "table_name": table_name,
                "record_id": record_id,
                "field_name": "來源檔案",
                "filename": filename,
                "storage_path": f"attachments/{ledger}/{token}.pdf",
            })

    def get_expense(self, ledger, record_id):
        with self._lock:
            for r in self.state["t_17_expense"]:
                if r["ledger_code"] == ledger and r["record_id"] == record_id:
                    out = copy.deepcopy(r["fields"])
                    out["record_id"] = r["record_id"]
                    return out
            return None

    def all_records_for(self, ledger, table_name):
        pgt = DB.pg_table(table_name)
        with self._lock:
            return [
                {"record_id": r["record_id"], **copy.deepcopy(r["fields"])}
                for r in self.state.get(pgt, [])
                if r["ledger_code"] == ledger
            ]

    def pool(self):
        return _FakePool(self)


class _FakePool:
    def __init__(self, store: InMemoryPGStore):
        self.store = store
        self.closed = False

    def connection(self):
        return _FakeConnCtx(self.store)

    def close(self):
        self.closed = True


class _FakeConnCtx:
    def __init__(self, store: InMemoryPGStore):
        self.store = store
        self.conn = None

    def __enter__(self):
        self.conn = _FakeConn(self.store)
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is not None:
                self.conn.rollback()
        finally:
            self.conn.release_locks()
        return False


class _FakeConn:
    def __init__(self, store: InMemoryPGStore):
        self.store = store
        self._holds_sub_lock = False
        self._staged = {}

    def _acquire_sub_lock(self):
        if not self._holds_sub_lock:
            self.store._sub_row_lock.acquire()
            self._holds_sub_lock = True

    def release_locks(self):
        if self._holds_sub_lock:
            self._holds_sub_lock = False
            self.store._sub_row_lock.release()

    def _table(self, name):
        if name not in self._staged:
            with self.store._lock:
                self._staged[name] = copy.deepcopy(self.store.state[name])
        return self._staged[name]

    def _read_table(self, name):
        if name in self._staged:
            return self._staged[name]
        with self.store._lock:
            return copy.deepcopy(self.store.state[name])

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        try:
            with self.store._lock:
                for k, v in self._staged.items():
                    self.store.state[k] = copy.deepcopy(v)
            self._staged.clear()
        finally:
            self.release_locks()

    def rollback(self):
        self._staged.clear()
        self.release_locks()


class _FakeCursor:
    def __init__(self, conn: _FakeConn):
        self.conn = conn
        self._rows = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def executemany(self, sql, params_seq):
        for p in params_seq:
            self.execute(sql, p)

    def _check_active_unique(self, ledger, norm_name, exclude_rid=None):
        for r in self.conn._table("t_expense_subitem"):
            if (
                r["ledger_code"] == ledger
                and r["is_active"]
                and r["norm_name"] == norm_name
                and r["record_id"] != exclude_rid
            ):
                raise psycopg.errors.UniqueViolation(
                    'duplicate key value violates unique constraint "uq_exp_subitem_ledger_norm_active"'
                )

    def execute(self, sql, params=None):
        q = " ".join(sql.split())
        p = tuple(params or ())
        self._rows = []
        self.rowcount = 0

        if q.startswith("SELECT pg_advisory_xact_lock"):
            self._rows = [{"pg_advisory_xact_lock": None}]
            return

        # 單帳套掃描：ledgers 與所有業務／系統表
        if q == "SELECT DISTINCT BTRIM(COALESCE(code, '')) AS c FROM ledgers WHERE BTRIM(COALESCE(code, '')) <> ''":
            vals = sorted({str(r.get("code") or "").strip() for r in self.conn._read_table("ledgers") if str(r.get("code") or "").strip()})
            self._rows = [{"c": v} for v in vals]
            return

        m_scan = re.fullmatch(
            r"SELECT DISTINCT BTRIM\(COALESCE\(ledger_code, ''\)\) AS c FROM (\w+) WHERE BTRIM\(COALESCE\(ledger_code, ''\)\) <> ''",
            q,
        )
        if m_scan:
            tbl = m_scan.group(1)
            if tbl in ("t_wallet_report", "t_wallet_detail", "t_05_shop"):
                if tbl not in self.conn.store.pg_schema:
                    raise psycopg.errors.UndefinedTable(f'relation "{tbl}" does not exist')
                if "ledger_code" not in self.conn.store.pg_schema[tbl]:
                    raise psycopg.errors.UndefinedColumn(f'column "ledger_code" does not exist in {tbl}')
            vals = sorted({
                str(r.get("ledger_code") or "").strip()
                for r in self.conn._read_table(tbl)
                if str(r.get("ledger_code") or "").strip()
            })
            self._rows = [{"c": v} for v in vals]
            return

        if q.startswith("INSERT INTO ledgers (code, year, label, is_active)"):
            code, year = p
            tbl = self.conn._table("ledgers")
            if not any(r["code"] == code for r in tbl):
                tbl.append({"code": code, "year": year, "label": "PostgreSQL 總帳庫", "is_active": True})
                self.rowcount = 1
            return

        if q == "SELECT 1 FROM t_expense_subitem WHERE ledger_code = %s LIMIT 1":
            ledger = p[0]
            hit = any(r["ledger_code"] == ledger for r in self.conn._read_table("t_expense_subitem"))
            self._rows = [{"?column?": 1}] if hit else []
            return

        if "SELECT DISTINCT COALESCE(fields->>'細項分類', '') AS sub_name FROM t_17_expense" in q:
            ledger = p[0]
            names = sorted({
                str((r["fields"] or {}).get("細項分類") or "")
                for r in self.conn._read_table("t_17_expense")
                if r["ledger_code"] == ledger and _norm_sub_sql((r["fields"] or {}).get("細項分類"))
            })
            self._rows = [{"sub_name": nm} for nm in names]
            return

        if q.startswith("INSERT INTO t_expense_subitem"):
            rid, ledger, name, norm_name, sort_order = p
            on_conflict_ignore = "ON CONFLICT DO NOTHING" in q
            try:
                self._check_active_unique(ledger, norm_name)
            except psycopg.errors.UniqueViolation:
                if on_conflict_ignore:
                    return
                raise
            now = datetime.datetime(2026, 12, 22, 2, 0, 0)
            row = {
                "record_id": rid, "ledger_code": ledger, "name": name, "norm_name": norm_name,
                "sort_order": int(sort_order), "is_active": True, "deleted_at": None,
                "created_at": now, "updated_at": now,
            }
            self.conn._table("t_expense_subitem").append(row)
            self.rowcount = 1
            if "RETURNING" in q:
                self._rows = [copy.deepcopy(row)]
            return

        if q.startswith("SELECT name FROM t_expense_subitem WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE LIMIT 1"):
            ledger, norm = p
            if "FOR SHARE" in q:
                if self.conn.store.on_subitem_for_share:
                    self.conn.store.on_subitem_for_share(ledger, norm)
                self.conn._acquire_sub_lock()
            for r in self.conn._read_table("t_expense_subitem"):
                if r["ledger_code"] == ledger and r["norm_name"] == norm and r["is_active"]:
                    self._rows = [{"name": r["name"]}]
                    break
            return

        if "FROM t_expense_subitem WHERE ledger_code = %s AND is_active = TRUE ORDER BY" in q:
            ledger = p[0]
            rows = [
                copy.deepcopy(r)
                for r in self.conn._read_table("t_expense_subitem")
                if r["ledger_code"] == ledger and r["is_active"]
            ]
            rows.sort(key=lambda r: (r["sort_order"], r["created_at"], r["record_id"]))
            self._rows = rows
            return

        if "SELECT COUNT(*) AS c FROM t_expense_subitem WHERE ledger_code = %s AND is_active = FALSE" in q:
            ledger = p[0]
            cnt = sum(1 for r in self.conn._read_table("t_expense_subitem") if r["ledger_code"] == ledger and not r["is_active"])
            self._rows = [{"c": cnt}]
            return

        if "AS norm_sub, COUNT(*) AS cnt FROM t_17_expense" in q:
            ledger = p[0]
            counts = {}
            for r in self.conn._read_table("t_17_expense"):
                if r["ledger_code"] != ledger:
                    continue
                nm = _norm_sub_sql((r["fields"] or {}).get("細項分類"))
                if nm:
                    counts[nm] = counts.get(nm, 0) + 1
            self._rows = [{"norm_sub": k, "cnt": v} for k, v in counts.items()]
            return

        if "SELECT COUNT(*) AS cnt FROM t_17_expense WHERE ledger_code = %s AND" in q and "= %s" in q:
            ledger, target_norm = p
            cnt = sum(
                1 for r in self.conn._read_table("t_17_expense")
                if r["ledger_code"] == ledger and _norm_sub_sql((r["fields"] or {}).get("細項分類")) == target_norm
            )
            self._rows = [{"cnt": cnt}]
            return

        if "FROM t_expense_subitem WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE AND record_id <> %s LIMIT 1" in q:
            ledger, norm, exclude_rid = p
            for r in self.conn._read_table("t_expense_subitem"):
                if r["ledger_code"] == ledger and r["norm_name"] == norm and r["is_active"] and r["record_id"] != exclude_rid:
                    self._rows = [{"record_id": r["record_id"], "name": r["name"]}]
                    break
            return

        if "FROM t_expense_subitem WHERE ledger_code = %s AND norm_name = %s AND is_active = TRUE LIMIT 1" in q:
            ledger, norm = p
            for r in self.conn._read_table("t_expense_subitem"):
                if r["ledger_code"] == ledger and r["norm_name"] == norm and r["is_active"]:
                    self._rows = [{"record_id": r["record_id"], "name": r["name"]}]
                    break
            return

        if "SELECT COALESCE(MAX(sort_order), 0) AS mx FROM t_expense_subitem" in q:
            ledger = p[0]
            vals = [r["sort_order"] for r in self.conn._read_table("t_expense_subitem") if r["ledger_code"] == ledger and r["is_active"]]
            self._rows = [{"mx": max(vals) if vals else 0}]
            return

        if "FROM t_expense_subitem WHERE ledger_code = %s AND record_id = %s AND is_active = TRUE" in q and q.startswith("SELECT"):
            ledger, rid = p
            if "FOR UPDATE" in q:
                self.conn._acquire_sub_lock()
            for r in self.conn._read_table("t_expense_subitem"):
                if r["ledger_code"] == ledger and r["record_id"] == rid and r["is_active"]:
                    self._rows = [copy.deepcopy(r)]
                    break
            return

        if q.startswith("UPDATE t_expense_subitem SET name = %s, norm_name = %s, sort_order = %s"):
            name, norm_name, sort_order, ledger, rid = p
            self._check_active_unique(ledger, norm_name, exclude_rid=rid)
            for r in self.conn._table("t_expense_subitem"):
                if r["ledger_code"] == ledger and r["record_id"] == rid and r["is_active"]:
                    r["name"] = name
                    r["norm_name"] = norm_name
                    r["sort_order"] = int(sort_order)
                    r["updated_at"] = datetime.datetime(2026, 12, 22, 2, 5, 0)
                    self.rowcount = 1
                    self._rows = [copy.deepcopy(r)]
                    break
            return

        if q.startswith("UPDATE t_expense_subitem SET is_active = FALSE"):
            ledger, rid = p
            for r in self.conn._table("t_expense_subitem"):
                if r["ledger_code"] == ledger and r["record_id"] == rid and r["is_active"]:
                    r["is_active"] = False
                    r["deleted_at"] = datetime.datetime(2026, 12, 22, 2, 10, 0)
                    r["updated_at"] = datetime.datetime(2026, 12, 22, 2, 10, 0)
                    self.rowcount = 1
                    break
            return

        if q == "SELECT ym_key FROM closed_months WHERE ledger_code = %s":
            ledger = p[0]
            self._rows = [{"ym_key": r["ym_key"]} for r in self.conn._read_table("closed_months") if r["ledger_code"] == ledger]
            return

        if q.startswith("SELECT record_id, fields FROM t_17_expense WHERE ledger_code = %s AND record_id = %s"):
            ledger, rid = p
            for r in self.conn._read_table("t_17_expense"):
                if r["ledger_code"] == ledger and r["record_id"] == rid:
                    self._rows = [{"record_id": r["record_id"], "fields": copy.deepcopy(r["fields"])}]
                    break
            return

        if q.startswith("SELECT record_id, fields FROM t_17_expense WHERE ledger_code = %s AND record_id = ANY(%s)"):
            ledger, rids = p
            rid_set = set(rids)
            self._rows = [
                {"record_id": r["record_id"], "fields": copy.deepcopy(r["fields"])}
                for r in self.conn._read_table("t_17_expense")
                if r["ledger_code"] == ledger and r["record_id"] in rid_set
            ]
            return

        if q.startswith("INSERT INTO t_17_expense (record_id, ledger_code, fields)"):
            if self.conn.store.forbid_expense_mutation:
                raise AssertionError(f"FORBIDDEN t_17_expense mutation: {q}")
            rid, ledger, f_raw = p
            if "ON CONFLICT" in q and self.conn.store.on_upsert_wait:
                self.conn.store.on_upsert_wait("t_17_expense", rid, ledger)
                # READ COMMITTED：等鎖醒來後重新讀入最新已提交版本（保留本交易先前已寫入的其他列）
                with self.conn.store._lock:
                    committed_by_rid = {r["record_id"]: copy.deepcopy(r) for r in self.conn.store.state["t_17_expense"]}
                if rid in committed_by_rid:
                    tbl = self.conn._table("t_17_expense")
                    tbl[:] = [r for r in tbl if r["record_id"] != rid] + [committed_by_rid[rid]]
            f = _unwrap_jsonb(f_raw)
            ym = str(f.get("結算年月") or f.get("結算年月KEY") or "")
            tbl = self.conn._table("t_17_expense")
            existing_row = next((r for r in tbl if r["record_id"] == rid), None)
            if existing_row is not None and "ON CONFLICT" in q:
                if "WHERE t_17_expense.ledger_code = EXCLUDED.ledger_code" in q:
                    if existing_row["ledger_code"] != ledger:
                        self.rowcount = 0
                        return
                existing_row["fields"] = f
                existing_row["ym_key"] = ym
                existing_row["updated_at"] = datetime.datetime(2026, 12, 22, 2, 16, 0)
                self.rowcount = 1
                return
            tbl.append({
                "record_id": rid, "ledger_code": ledger,
                "seq": len(tbl) + 1,
                "fields": f, "ym_key": ym,
                "created_at": datetime.datetime(2026, 12, 22, 2, 15, 0),
                "updated_at": datetime.datetime(2026, 12, 22, 2, 15, 0),
            })
            self.rowcount = 1
            return

        # 通用業務表（如 t_02_person / t_01_company）之 FOR UPDATE 查詢、UPSERT、UPDATE
        m_sel_any = re.fullmatch(
            r"SELECT record_id, fields FROM (\w+) WHERE ledger_code = %s AND record_id = ANY\(%s\)(?: FOR UPDATE)?",
            q,
        )
        if m_sel_any:
            tbl_name = m_sel_any.group(1)
            ledger, rids = p
            if "FOR UPDATE" in q and self.conn.store.on_row_lock_wait:
                self.conn.store.on_row_lock_wait(tbl_name, list(rids), ledger)
            rid_set = set(rids)
            self._rows = [
                {"record_id": r["record_id"], "fields": copy.deepcopy(r["fields"])}
                for r in self.conn._read_table(tbl_name)
                if r["ledger_code"] == ledger and r["record_id"] in rid_set
            ]
            return

        m_ins_gen = re.match(r"INSERT INTO (\w+) \(record_id, ledger_code, fields\)", q)
        if m_ins_gen:
            tbl_name = m_ins_gen.group(1)
            rid, ledger, f_raw = p
            if "ON CONFLICT" in q and self.conn.store.on_upsert_wait:
                self.conn.store.on_upsert_wait(tbl_name, rid, ledger)
            f = _unwrap_jsonb(f_raw)
            tbl = self.conn._table(tbl_name)
            existing_row = next((r for r in tbl if r["record_id"] == rid), None)
            if existing_row is not None and "ON CONFLICT" in q:
                if f"WHERE {tbl_name}.ledger_code = EXCLUDED.ledger_code" in q and existing_row["ledger_code"] != ledger:
                    self.rowcount = 0
                    return
                existing_row["fields"] = f
                self.rowcount = 1
                return
            tbl.append({"record_id": rid, "ledger_code": ledger, "seq": len(tbl) + 1, "fields": f})
            self.rowcount = 1
            return

        m_upd_gen = re.fullmatch(
            r"UPDATE (\w+) SET fields = %s, updated_at = now\(\) WHERE ledger_code = %s AND record_id = %s",
            q,
        )
        if m_upd_gen:
            tbl_name = m_upd_gen.group(1)
            if tbl_name == "t_17_expense" and self.conn.store.forbid_expense_mutation:
                raise AssertionError(f"FORBIDDEN t_17_expense mutation: {q}")
            f_raw, ledger, rid = p
            f = _unwrap_jsonb(f_raw)
            for r in self.conn._table(tbl_name):
                if r["ledger_code"] == ledger and r["record_id"] == rid:
                    r["fields"] = f
                    if tbl_name == "t_17_expense":
                        r["ym_key"] = str(f.get("結算年月") or f.get("結算年月KEY") or "")
                    r["updated_at"] = datetime.datetime(2026, 12, 22, 2, 16, 0)
                    self.rowcount = 1
                    break
            return

        if q == "SELECT storage_path, filename FROM attachments WHERE ledger_code = %s AND token = %s":
            ledger, tok = p
            for r in self.conn._read_table("attachments"):
                if r["ledger_code"] == ledger and r["token"] == tok:
                    self._rows = [{"storage_path": r["storage_path"], "filename": r["filename"]}]
                    break
            return

        if q == "SELECT token, storage_path, filename FROM attachments WHERE ledger_code = %s AND token = ANY(%s)":
            ledger, toks = p
            tok_set = set(toks or [])
            self._rows = [
                {"token": r["token"], "storage_path": r["storage_path"], "filename": r["filename"]}
                for r in self.conn._read_table("attachments")
                if r["ledger_code"] == ledger and r["token"] in tok_set
            ]
            return

        if q == "SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = %s LIMIT 1":
            pgt = p[0]
            self._rows = [{"?column?": 1}] if pgt in self.conn.store.pg_schema else []
            return

        if q == "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = ANY(%s)":
            targets = set(p[0] or [])
            self._rows = [{"table_name": t} for t in sorted(self.conn.store.pg_schema) if t in targets]
            return

        if q == "SELECT table_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = ANY(%s) AND column_name = 'ledger_code'":
            targets = set(p[0] or [])
            self._rows = [
                {"table_name": t}
                for t in sorted(self.conn.store.pg_schema)
                if t in targets and "ledger_code" in (self.conn.store.pg_schema.get(t) or set())
            ]
            return

        if q == "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = %s":
            pgt = p[0]
            cols = self.conn.store.pg_schema.get(pgt) or set()
            self._rows = [{"column_name": c} for c in sorted(cols)]
            return

        if "CREATE TABLE IF NOT EXISTS ledgers" in q and "CREATE TABLE IF NOT EXISTS t_wallet_report" in q:
            # 模擬冷啟套用 schema.sql：僅對尚不存在的表建立完整欄位，絕不對既有缺欄表補 ledger_code
            defaults = {
                "t_wallet_report": {"record_id", "ledger_code", "seq", "fields", "report_key", "acct", "ym_key", "batch"},
                "t_wallet_detail": {"record_id", "ledger_code", "seq", "fields", "report_rid", "acct", "ym_key", "tx_id"},
                "t_05_shop": {"record_id", "ledger_code", "seq", "fields", "acct", "shop_no", "acct_type"},
            }
            for tbl_name, cols in defaults.items():
                self.conn.store.pg_schema.setdefault(tbl_name, set(cols))
            return

        if q.startswith("ALTER TABLE t_11_settlement_detail") or q.startswith("CREATE INDEX IF NOT EXISTS idx_t11_ledger_parent"):
            return

        if q.startswith("SELECT record_id, fields FROM t_05_shop WHERE ledger_code = %s"):
            ledger = p[0]
            self._rows = [
                {"record_id": r["record_id"], "fields": copy.deepcopy(r["fields"])}
                for r in self.conn._read_table("t_05_shop")
                if r["ledger_code"] == ledger
            ]
            return

        if q.startswith("SELECT record_id, fields FROM t_01_company WHERE ledger_code = %s") or \
           q.startswith("SELECT record_id, fields FROM t_02_person WHERE ledger_code = %s") or \
           q.startswith("SELECT record_id, fields FROM t_03_bank WHERE ledger_code = %s") or \
           q.startswith("SELECT record_id, fields FROM t_04_phone WHERE ledger_code = %s"):
            tbl_name = q.split("FROM ")[1].split(" WHERE")[0]
            ledger = p[0]
            self._rows = [
                {"record_id": r["record_id"], "fields": copy.deepcopy(r["fields"])}
                for r in self.conn._read_table(tbl_name)
                if r["ledger_code"] == ledger
            ]
            return

        if q.startswith("DELETE FROM t_17_expense WHERE ledger_code = %s AND record_id = ANY(%s)"):
            if self.conn.store.forbid_expense_mutation:
                raise AssertionError(f"FORBIDDEN t_17_expense mutation: {q}")
            ledger, rids = p
            rid_set = set(rids)
            tbl = self.conn._table("t_17_expense")
            before_n = len(tbl)
            tbl[:] = [r for r in tbl if not (r["ledger_code"] == ledger and r["record_id"] in rid_set)]
            self.rowcount = before_n - len(tbl)
            return

        if q.startswith("SAVEPOINT ") or q.startswith("RELEASE SAVEPOINT ") or q.startswith("ROLLBACK TO SAVEPOINT "):
            return
        if "CREATE OR REPLACE FUNCTION" in q or q.startswith("CREATE TRIGGER ") or q.startswith("DROP TRIGGER "):
            return
        if q.startswith("INSERT INTO t_single_ledger_guard") or q.startswith("DELETE FROM t_single_ledger_guard"):
            self.rowcount = 1
            return
        if q.startswith("INSERT INTO audit_logs"):
            self.conn._table("audit_logs").append({"sql": q, "params": p, "ledger_code": p[0] if p else ""})
            self.rowcount = 1
            return

        if q.startswith("INSERT INTO closed_months"):
            ledger, ym, who, nt = p
            tbl = self.conn._table("closed_months")
            tbl[:] = [r for r in tbl if not (r["ledger_code"] == ledger and r["ym_key"] == ym)]
            tbl.append({
                "ledger_code": ledger, "ym_key": ym, "locked_by": who, "note": nt,
                "locked_at": datetime.datetime(2026, 12, 22, 2, 20, 0),
            })
            self.rowcount = 1
            return

        raise AssertionError(f"Unhandled SQL in InMemoryPGStore: {q}")


class _HTTPTestMixin:
    def _start_server(self, store: InMemoryPGStore):
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        self._store = store
        self._patches = [
            mock.patch.object(DB, "get_pool", return_value=store.pool()),
            mock.patch.object(DB, "list_operator_spreads", return_value=[]),
            mock.patch.object(wb_reports.V, "all_records", side_effect=lambda b, t, *a, **k: store.all_records_for(b, t)),
            mock.patch.object(SRV.V, "all_records", side_effect=lambda b, t, *a, **k: store.all_records_for(b, t)),
            mock.patch.object(SRV.H, "log_message", lambda *a, **kw: None),
        ]
        for p in self._patches:
            p.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), SRV.H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        for p in reversed(self._patches):
            p.stop()
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()

    def _req(self, method, path, payload=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=8) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))


class TestSingleLedgerResolutionAndSafety(unittest.TestCase, _HTTPTestMixin):
    """情境 1/2/3/4：全新空庫、既有非 2026 單庫、舊多庫防誤讀寫、原多帳套 API 404 與舊參數無效。"""

    def test_1_brand_new_empty_db_initializes_single_non_2026_ledger_and_full_crud(self):
        store = InMemoryPGStore()
        self._start_server(store)
        try:
            # 正常請求完全不需帶 ledger_code
            st, subs = self._req("GET", "/api/expense-subitems")
            self.assertEqual(st, 200)
            resolved = DB.resolve_single_ledger()
            self.assertEqual(resolved, "main")
            self.assertNotEqual(resolved, "2026")
            self.assertEqual([r["code"] for r in store.state["ledgers"]], ["main"])

            # 新增、修改、刪除細項 + 新增、修改、刪除雜支（不帶 ledger_code）
            st, r_c = self._req("POST", "/api/expense-subitems/create", {"record": {"name": "包材費"}})
            self.assertEqual(st, 200)
            rid_sub = r_c["item"]["record_id"]

            st, r_exp = self._req("POST", "/api/expenses/create", {
                "record": {
                    "cat": "雜支", "op": "營運商甲", "ym": "202612",
                    "date": "2026-12-20", "sub": "包材費",
                    "cur": "RMB", "amt": "120", "rate": "1", "note": "紙箱",
                },
            })
            self.assertEqual(st, 200)
            self.assertEqual(store.state["t_17_expense"][0]["ledger_code"], "main")

            st, r_upd = self._req("POST", "/api/expense-subitems/update", {
                "record_id": rid_sub, "record": {"name": "包裝材料"},
            })
            self.assertEqual(st, 200)
            st, r_del = self._req("POST", "/api/expense-subitems/delete", {"record_id": rid_sub})
            self.assertEqual(st, 200)
            self.assertEqual(len(store.state["t_17_expense"]), 1)
        finally:
            self._stop_server()

    def test_2_existing_non_2026_single_ledgers_2025_and_shop_main(self):
        # 2a. 既有單庫為 "2025"（含關帳月份與歷史帳目）
        store25 = InMemoryPGStore()
        store25.add_ledger_row("2025")
        store25.add_expense("2025", "e25", {
            "編號": "202511-雜-1", "結算年月": "202511", "營運商": "營運商甲",
            "費用類別": "雜支", "日期": "2025/11/10", "細項分類": "舊分類2025",
            "幣別": "RMB", "原幣金額": 99.0, "匯率": 1.0, "台幣TWD": 0.0, "折合RMB": 99.0,
        })
        store25.lock_month("2025", "202511")
        self._start_server(store25)
        try:
            self.assertEqual(DB.resolve_single_ledger(), "2025")
            st, exp_res = self._req("GET", "/api/expenses")
            self.assertEqual(st, 200)
            self.assertIn("舊分類2025", exp_res["subs"])
            self.assertEqual(len(exp_res["items"]), 1)
            # 已關帳月份 202511 在 "2025" 單庫仍受保護回 423
            st_lock, _ = self._req("POST", "/api/expenses/create", {
                "record": {
                    "cat": "雜支", "op": "營運商甲", "ym": "202511",
                    "date": "2025-11-20", "sub": "舊分類2025",
                    "cur": "RMB", "amt": "10", "rate": "1",
                },
            })
            self.assertEqual(st_lock, 423)
        finally:
            self._stop_server()

        # 2b. 既有單庫僅於業務表存在 "shop_main"（ledgers 表為空），且請求帶舊 ledger_code=2027 不可改變歸屬
        store_sm = InMemoryPGStore()
        store_sm.add_expense("shop_main", "esm1", {
            "編號": "202512-雜-1", "結算年月": "202512", "營運商": "營運商甲",
            "費用類別": "雜支", "日期": "2025/12/01", "細項分類": "倉儲費",
            "幣別": "RMB", "原幣金額": 50.0, "匯率": 1.0, "台幣TWD": 0.0, "折合RMB": 50.0,
        })
        self._start_server(store_sm)
        try:
            self.assertEqual(DB.resolve_single_ledger(), "shop_main")
            # 帶入舊多帳套參數 ledger_code=2027 / base=other / base_id=999 均不可改變資料歸屬
            st, r_add = self._req("POST", "/api/expense-subitems/create?ledger_code=2027&base=other", {
                "ledger_code": "2027", "base": "other", "base_id": "999",
                "record": {"name": "運費", "ledger_code": "2027"},
            })
            self.assertEqual(st, 200)
            self.assertTrue(all(r["ledger_code"] == "shop_main" for r in store_sm.state["t_expense_subitem"]))
            st, r_exp = self._req("POST", "/api/expenses/create", {
                "ledger_code": "2027", "base": "other",
                "record": {
                    "cat": "雜支", "op": "營運商甲", "ym": "202601",
                    "date": "2026-01-15", "sub": "運費",
                    "cur": "RMB", "amt": "80", "rate": "1",
                },
            })
            self.assertEqual(st, 200)
            self.assertTrue(all(r["ledger_code"] == "shop_main" for r in store_sm.state["t_17_expense"]))
        finally:
            self._stop_server()

    def test_3_multi_ledger_db_blocked_without_merging_or_deleting_data(self):
        # 3a. ledgers 表含 2025 與 2026 共存；t_17_expense 亦各有資料
        store = InMemoryPGStore()
        store.add_ledger_row("2025", is_active=False)
        store.add_ledger_row("2026", is_active=True)
        store.add_expense("2025", "e25", {"編號": "25-1", "結算年月": "202512", "細項分類": "A", "原幣金額": 10})
        store.add_expense("2026", "e26", {"編號": "26-1", "結算年月": "202612", "細項分類": "B", "原幣金額": 20})
        snap = copy.deepcopy(store.state)

        self._start_server(store)
        try:
            for method, path, body in [
                ("GET", "/health", None),
                ("GET", "/api/expenses", None),
                ("GET", "/api/expense-subitems", None),
                ("GET", "/api/fund-alerts", None),
                ("POST", "/api/expense-subitems/create", {"record": {"name": "測試"}}),
                ("POST", "/api/expenses/create", {"record": {"cat": "雜支", "op": "甲", "ym": "202612", "date": "2026-12-01", "amt": "10"}}),
            ]:
                st, resp = self._req(method, path, body)
                self.assertEqual(st, 409, f"Multi-ledger DB must block {method} {path} with 409")
                self.assertEqual(resp["code"], "ERR_MULTIPLE_LEDGERS")
                self.assertEqual(resp["ledger_codes"], ["2025", "2026"])
                self.assertIn("2025", resp["error"])
                self.assertIn("2026", resp["error"])

            # 嚴格驗證原資料零合併、零刪除、零改動
            self.assertEqual(store.state, snap)
        finally:
            self._stop_server()

        # 3b. ledgers 僅有 2026，但業務表出現 2025 → 同樣阻擋且零改動
        store2 = InMemoryPGStore()
        store2.add_ledger_row("2026", is_active=True)
        store2.add_expense("2025", "e25", {"編號": "25-1", "結算年月": "202512", "細項分類": "A", "原幣金額": 10})
        snap2 = copy.deepcopy(store2.state)
        self._start_server(store2)
        try:
            st, resp = self._req("GET", "/api/expense-subitems")
            self.assertEqual(st, 409)
            self.assertEqual(resp["code"], "ERR_MULTIPLE_LEDGERS")
            self.assertIn("t_17_expense", resp["sources"])
            self.assertEqual(store2.state, snap2)
        finally:
            self._stop_server()

    def test_4_removed_multi_ledger_endpoints_return_404(self):
        store = InMemoryPGStore()
        self._start_server(store)
        try:
            for method, path, body in [
                ("GET", "/api/bases", None),
                ("POST", "/api/bases/switch", {"year": "2027"}),
                ("POST", "/api/bases/add", {"year": "2027"}),
                ("POST", "/api/bases/create", {"year": "2027"}),
            ]:
                st, resp = self._req(method, path, body)
                self.assertEqual(st, 404, f"Removed endpoint {method} {path} must return 404")
                self.assertEqual(resp["code"], "ERR_NOT_FOUND")
        finally:
            self._stop_server()


class TestMiscExpenseCrossYearAndFundAlerts(unittest.TestCase, _HTTPTestMixin):
    """情境 5/6/7 + Item 5：跨年報表、併發停用列鎖、快取 epoch、Unicode 空白、全形保留與 /api/fund-alerts 三情境。"""

    def setUp(self):
        self.store = InMemoryPGStore()
        self.ledger = "shop_main"
        self.store.add_ledger_row(self.ledger)
        self.store.add_person(self.ledger, "per_1", "營運商甲", "營運商")
        # 同一單帳套內共存 2025 與 2026 跨年雜支，以及 NBSP/NNBSP/全形空白歷史資料
        self.store.add_expense(self.ledger, "exp_2025", {
            "編號": "202512-雜-00001", "結算年月": "202512", "營運商": "營運商甲",
            "費用類別": "雜支", "日期": "2025/12/18", "細項分類": "其他雜項",
            "幣別": "RMB", "原幣金額": 150.0, "匯率": 1.0, "台幣TWD": 0.0, "折合RMB": 150.0, "備註": "2025跨年帳",
        })
        self.store.add_expense(self.ledger, "exp_2026_fw", {
            "編號": "202601-雜-00002", "結算年月": "202601", "營運商": "營運商甲",
            "費用類別": "雜支", "日期": "2026/01/15", "細項分類": "\u3000郵資\u3000",
            "幣別": "RMB", "原幣金額": 100.0, "匯率": 1.0, "台幣TWD": 0.0, "折合RMB": 100.0, "備註": "原備註",
        })
        self.store.add_expense(self.ledger, "exp_u_nbsp", {
            "編號": "202601-雜-00003", "結算年月": "202601", "營運商": "營運商甲",
            "費用類別": "雜支", "日期": "2026/01/16", "細項分類": "\u00a0郵\u202f\u3000資\u00a0",
            "幣別": "RMB", "原幣金額": 40.0, "匯率": 1.0, "台幣TWD": 0.0, "折合RMB": 40.0, "備註": "Unicode空白",
        })
        self.store.add_expense(self.ledger, "exp_u_dbl", {
            "編號": "202601-雜-00004", "結算年月": "202601", "營運商": "營運商甲",
            "費用類別": "雜支", "日期": "2026/01/17", "細項分類": "郵  資",
            "幣別": "RMB", "原幣金額": 30.0, "匯率": 1.0, "台幣TWD": 0.0, "折合RMB": 30.0, "備註": "雙空白",
        })
        self.store.lock_month(self.ledger, "202512")

        # 為 /api/fund-alerts 準備一間凍結賣場與錢包入款資料
        self.store.add_shop(self.ledger, "sh_1", {
            "賣場帳號": "shop_risk_01",
            "蝦皮賣場編號": "S001",
            "賣場最新狀態": "凍結",
            "關聯：營運商": ["per_1"],
        })
        self.store.add_wallet_detail(self.ledger, "wd_td_1", {
            "賣家帳號": "shop_risk_01",
            "結算年月KEY": "202601",
            "交易日期": "2026/01/10",
            "金額": -5000.0,
            "交易類型": "訂單進帳",
        })
        self._start_server(self.store)

    def tearDown(self):
        self._stop_server()

    def test_cross_year_data_coexists_in_single_ledger_and_filters_by_time(self):
        st, exp = self._req("GET", "/api/expenses")
        self.assertEqual(st, 200)
        # 202512 與 202601 共存在同一單帳套中，yms 涵蓋跨年月份供報表篩選
        self.assertEqual(exp["yms"], ["202601", "202512"])
        self.assertEqual(len(exp["items"]), 4)
        by_ym = {m["ym"]: m["total_rmb"] for m in exp["matrix"]}
        self.assertAlmostEqual(by_ym["202512"], 150.0, places=2)
        self.assertAlmostEqual(by_ym["202601"], 170.0, places=2)

    def test_history_protection_concurrency_unicode_and_cache_epoch(self):
        # 1) Unicode 空白正規化計數
        st, ls = self._req("GET", "/api/expense-subitems")
        self.assertEqual(st, 200)
        by_name = {x["name"]: x for x in ls["items"]}
        self.assertEqual(by_name["郵 資"]["usage_count"], 2)
        self.assertEqual(by_name["郵資"]["usage_count"], 1)

        # 2) 僅改備註完整保留前後全形空白「　郵資　」
        st, upd = self._req("POST", "/api/expenses/update", {
            "record_id": "exp_2026_fw",
            "record": {
                "cat": "雜支", "op": "營運商甲", "ym": "202601",
                "date": "2026-01-15", "sub": "\u3000郵資\u3000",
                "cur": "RMB", "amt": "100", "rate": "1", "note": "已改備註",
            },
        })
        self.assertEqual(st, 200)
        self.assertEqual(upd["fields"]["細項分類"], "\u3000郵資\u3000")

        # 3) 併發停用分類 vs 新增雜支（同交易列鎖）
        st, r_c = self._req("POST", "/api/expense-subitems/create", {"record": {"name": "紙箱"}})
        self.assertEqual(st, 200)
        carton_rid = r_c["item"]["record_id"]

        waiting = threading.Event()
        del_done = threading.Event()

        def pause_for_share(ledger, norm):
            if norm == "紙箱" and not waiting.is_set():
                waiting.set()
                del_done.wait(timeout=5)

        self.store.on_subitem_for_share = pause_for_share
        box = {}

        def do_create():
            box["resp"] = self._req("POST", "/api/expenses/create", {
                "record": {
                    "cat": "雜支", "op": "營運商甲", "ym": "202601",
                    "date": "2026-01-20", "sub": "紙箱",
                    "cur": "RMB", "amt": "99", "rate": "1", "note": "併發紙箱",
                },
            })

        t = threading.Thread(target=do_create)
        t.start()
        self.assertTrue(waiting.wait(timeout=3))
        st_del, _ = self._req("POST", "/api/expense-subitems/delete", {"record_id": carton_rid})
        self.assertEqual(st_del, 200)
        del_done.set()
        t.join(timeout=5)
        self.store.on_subitem_for_share = None
        self.assertEqual(box["resp"][0], 400)

        # 4) 改名與軟刪除絕不改動 t_17_expense（包含已關帳 202512）
        before_exp = copy.deepcopy(self.store.state["t_17_expense"])
        self.store.forbid_expense_mutation = True
        try:
            misc_rid = by_name["其他雜項"]["record_id"]
            st_u, _ = self._req("POST", "/api/expense-subitems/update", {
                "record_id": misc_rid, "record": {"name": "日常雜支"},
            })
            self.assertEqual(st_u, 200)
            st_d, _ = self._req("POST", "/api/expense-subitems/delete", {"record_id": misc_rid})
            self.assertEqual(st_d, 200)
        finally:
            self.store.forbid_expense_mutation = False
        self.assertEqual(self.store.state["t_17_expense"], before_exp)

        # 5) 後端 cache epoch 阻擋遲到查詢回填已停用分類
        st_k, r_k = self._req("POST", "/api/expense-subitems/create", {"record": {"name": "膠帶"}})
        tape_rid = r_k["item"]["record_id"]
        wb_cache._cache_clear()
        entered = threading.Event()
        release = threading.Event()
        orig_list = DB.list_expense_subitems

        def slow_list(ledger):
            res = orig_list(ledger)
            if not entered.is_set():
                entered.set()
                release.wait(timeout=5)
            return res

        with mock.patch.object(DB, "list_expense_subitems", side_effect=slow_list):
            t2 = threading.Thread(target=lambda: wb_reports.fetch_expenses(force=True))
            t2.start()
            self.assertTrue(entered.wait(timeout=3))
            DB.delete_expense_subitem(self.ledger, tape_rid)
            wb_cache._cache_clear("expenses", "expense_subitems")
            release.set()
            t2.join(timeout=3)
        self.assertIsNone(wb_cache._cache_get("expenses"))
        self.assertNotIn("膠帶", wb_reports.fetch_expenses(force=False)["subs"])

    # ---------- Item 5 回歸：GET /api/fund-alerts 初次讀取 / 快取命中 / force=1 ----------

    def test_fund_alerts_initial_cache_hit_and_force_refresh(self):
        wb_cache._cache_clear()
        # 1) 一般初次讀取（無快取 -> 寫入快取 -> HTTP 200）
        st1, d1 = self._req("GET", "/api/fund-alerts?idle_days=15")
        self.assertEqual(st1, 200)
        self.assertTrue(d1["ok"])
        self.assertEqual(d1["summary"]["risk_count"], 1)
        self.assertEqual(d1["items"][0]["acct"], "shop_risk_01")
        self.assertIsNotNone(wb_cache._cache_get("fund_alerts:15"))

        # 2) 快取命中讀取（不重查 DB 且內容與初次一致 -> HTTP 200）
        with mock.patch.object(wb_reports, "_batch_raw", side_effect=AssertionError("Should hit cache")):
            st2, d2 = self._req("GET", "/api/fund-alerts?idle_days=15")
        self.assertEqual(st2, 200)
        self.assertEqual(d2["items"], d1["items"])
        self.assertEqual(d2["summary"], d1["summary"])

        # 3) 強制更新 force=1（繞過快取重算並寫回快取 -> HTTP 200，無 NameError）
        self.store.add_shop(self.ledger, "sh_2", {
            "賣場帳號": "shop_risk_02",
            "蝦皮賣場編號": "S002",
            "賣場最新狀態": "異常",
            "關聯：營運商": ["per_1"],
        })
        self.store.add_wallet_detail(self.ledger, "wd_td_2", {
            "賣家帳號": "shop_risk_02",
            "結算年月KEY": "202601",
            "交易日期": "2026/01/11",
            "金額": -3000.0,
            "交易類型": "訂單進帳",
        })
        st3, d3 = self._req("GET", "/api/fund-alerts?idle_days=15&force=1")
        self.assertEqual(st3, 200)
        self.assertTrue(d3["ok"])
        self.assertEqual(d3["summary"]["risk_count"], 2)
        self.assertEqual({x["acct"] for x in d3["items"]}, {"shop_risk_01", "shop_risk_02"})
        self.assertEqual(wb_cache._cache_get("fund_alerts:15")["summary"]["risk_count"], 2)


class TestRound5CodexRegressions(unittest.TestCase, _HTTPTestMixin):
    """第 5/6 輪抓蟲 CODEX 回歸：無飛書殘留、歷史附件與備份相容、暖機衝突 409、雙連線鎖等待保護。"""

    _LEGACY_LARK_DATA_PAT = re.compile(
        r"bitable|lark-cli|--base-token|\+table-create|\+field-create|\+record-|\bbase\s+\+[a-z]"
        r"|tenant_access_token|app_token|base_token|OLD_ROOT|Kintone數據遷移|多維表格|多维表格"
        r"|lark_write|lark_delete|open-apis/bitable",
        re.I,
    )
    _GENERAL_LARK_PAT = re.compile(
        r"飛書|飞书|lark|feishu|open\.feishu\.cn|open\.larksuite\.com",
        re.I,
    )
    _PHONE_NOTIFY_UI_FILES = frozenset({
        "workbench_ui.html",
        "static/js/pages/settings.js",
        "static/css/pages.css",
    })
    _PHONE_NOTIFY_LINE_PAT = re.compile(
        r"phoneUrgentCfg|data-gov=\"notify\"|nfy|門號|群組機器人|群機器人|Webhook|bot/v2/hook"
        r"|每日排程狀態|Lark\s*推播|Lark\s*急件|Lark\s*群組|Lark\s*通知設定|Lark\s*國際版",
        re.I,
    )

    @classmethod
    def _scan_lark_data_access_residuals(cls, rel_posix: str, txt: str):
        hits = []
        for i, line in enumerate(txt.splitlines(), 1):
            if cls._LEGACY_LARK_DATA_PAT.search(line):
                hits.append(f"{rel_posix}:L{i}")
                continue
            if not cls._GENERAL_LARK_PAT.search(line):
                continue
            if rel_posix == "wb_notify.py":
                continue
            if rel_posix in cls._PHONE_NOTIFY_UI_FILES and cls._PHONE_NOTIFY_LINE_PAT.search(line):
                continue
            hits.append(f"{rel_posix}:L{i}")
        return hits

    def test_1_no_lark_residuals_and_zero_lark_config_startup_crud(self):
        from pathlib import Path

        # 1) 飛書專用工具檔案皆已刪除
        for deleted in ("migrate_from_lark.py", "sync_lark_attachments.py", "遷移Lark資料到PostgreSQL.bat"):
            self.assertFalse((Path(ROOT) / deleted).exists(), f"{deleted} must be deleted")

        # 2) pg_write / pg_delete 更名完成，舊名不存在；v3_common 已移除 run / use_http 舊包裝
        self.assertTrue(callable(getattr(SRV, "pg_write", None)))
        self.assertTrue(callable(getattr(SRV, "pg_delete", None)))
        self.assertFalse(hasattr(SRV, "lark_write"))
        self.assertFalse(hasattr(SRV, "lark_delete"))
        self.assertFalse(hasattr(V, "run"))
        self.assertFalse(hasattr(V, "use_http"))

        # 3) 全倉非測試檔掃描：嚴禁多維表格／舊版資料存取／遷移殘留（含共用 UI 與通知模組），
        #    僅允許門號到期提醒 Webhook 推播模組與其專用通知設定介面文案
        hits = []
        for p in sorted(Path(ROOT).rglob("*")):
            if not p.is_file():
                continue
            if any(part in (".git", "__pycache__", "storage", "backups", "tests") for part in p.parts):
                continue
            if p.name == "config.local.json" or p.name.startswith("工作總結_"):
                continue
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".ico", ".pdf", ".xlsx", ".xls", ".woff", ".woff2", ".ttf", ".gz", ".zip", ".rar", ".exe", ".pyc"):
                continue
            rel = p.relative_to(ROOT).as_posix()
            txt = p.read_text(encoding="utf-8", errors="ignore")
            hits.extend(self._scan_lark_data_access_residuals(rel, txt))
        self.assertEqual(hits, [], f"Found residual Lark/Feishu data-access references: {hits}")

    def test_1b_zero_lark_config_startup_crud(self):
        # 獨立驗證：無任何 Lark 設定／憑證環境下啟動並完成 PostgreSQL CRUD
        store = InMemoryPGStore()
        self._start_server(store)
        try:
            st_h, h = self._req("GET", "/health")
            self.assertEqual(st_h, 200)
            self.assertTrue(h["ok"])
            st_p, r_p = self._req("POST", "/api/write", {
                "table": "person", "mode": "create",
                "record": {"name": "純PG人員", "role": "營運商"},
            })
            self.assertEqual(st_p, 200)
            self.assertTrue(r_p["ok"])
            rid_p = r_p["data"]["record_id_list"][0]
            st_u, r_u = self._req("POST", "/api/write", {
                "table": "person", "mode": "update", "record_id": rid_p,
                "record": {"name": "純PG人員_修", "role": "營運商"},
            })
            self.assertEqual(st_u, 200)
            self.assertTrue(r_u["ok"])
        finally:
            self._stop_server()

    def test_1c_lark_scanner_catches_legacy_bitable_and_non_notify_references(self):
        # 負向驗證：確保舊版多維表格讀寫或非門號提醒用途的 Lark 參考仍會被攔截
        self.assertEqual(
            self._scan_lark_data_access_residuals("wb_notify.py", "url = 'https://open.larksuite.com/open-apis/bitable/v1/apps'"),
            ["wb_notify.py:L1"],
        )
        self.assertEqual(
            self._scan_lark_data_access_residuals("pg_db.py", "token = get_tenant_access_token()"),
            ["pg_db.py:L1"],
        )
        self.assertEqual(
            self._scan_lark_data_access_residuals("wb_cashflow.py", "# sync from lark sheet"),
            ["wb_cashflow.py:L1"],
        )
        self.assertEqual(
            self._scan_lark_data_access_residuals("workbench_ui.html", "<button>同步飛書多維表格</button>"),
            ["workbench_ui.html:L1"],
        )
        self.assertEqual(
            self._scan_lark_data_access_residuals("static/js/pages/settings.js", "fetch('/api/lark-sync')"),
            ["static/js/pages/settings.js:L1"],
        )
        # 合法門號到期提醒 Webhook 文案放行
        self.assertEqual(
            self._scan_lark_data_access_residuals("workbench_ui.html", '<button id="phoneUrgentCfg">Lark 通知設定</button>'),
            [],
        )

    def test_2_post_warmup_multi_ledger_conflict_blocks_reads_cache_and_writes_with_409(self):
        for initial_ledger in ("main", "2025"):
            with self.subTest(initial_ledger=initial_ledger):
                store = InMemoryPGStore()
                store.add_ledger_row(initial_ledger)
                store.add_person(initial_ledger, "per_1", "營運商甲", "營運商")
                store.add_shop(initial_ledger, "sh_1", {
                    "賣場帳號": "shop_warm_01", "賣場最新狀態": "凍結", "關聯：營運商": ["per_1"],
                })
                store.add_wallet_detail(initial_ledger, "td_1", {
                    "賣家帳號": "shop_warm_01", "結算年月KEY": "202601",
                    "交易日期": "2026/01/10", "金額": -1000.0, "交易類型": "訂單進帳",
                })
                store.add_expense(initial_ledger, "e_init", {
                    "編號": "202601-雜-1", "結算年月": "202601", "營運商": "營運商甲",
                    "費用類別": "雜支", "日期": "2026/01/15", "細項分類": "其他雜項",
                    "幣別": "RMB", "原幣金額": 50.0, "匯率": 1.0, "折合RMB": 50.0,
                })
                self._start_server(store)
                try:
                    for path in ("/api/fund-alerts?idle_days=15", "/api/expenses", "/api/expense-subitems", "/api/dimensions", "/api/rates"):
                        st, data = self._req("GET", path)
                        self.assertEqual(st, 200, f"Warm-up {path} failed")
                        self.assertTrue(data.get("ok"))
                    self.assertIsNotNone(wb_cache._cache_get("fund_alerts:15"))
                    self.assertIsNotNone(wb_cache._cache_get("expenses"))
                    self.assertIsNotNone(wb_cache._cache_get("expense_subitems"))
                    self.assertIsNotNone(wb_cache._cache_get("dimensions"))
                    self.assertIsNotNone(wb_cache._cache_get("rates"))

                    store.add_expense("2024", "ext_2024", {
                        "編號": "202412-雜-99", "結算年月": "202412", "營運商": "營運商甲",
                        "費用類別": "雜支", "日期": "2024/12/31", "細項分類": "其他雜項",
                        "幣別": "RMB", "原幣金額": 88.0, "匯率": 1.0, "折合RMB": 88.0,
                    })
                    conflict_snap = copy.deepcopy(store.state)

                    checks = [
                        ("GET", "/api/fund-alerts?idle_days=15", None),
                        ("GET", "/api/expenses", None),
                        ("GET", "/api/expense-subitems", None),
                        ("GET", "/api/dimensions", None),
                        ("GET", "/api/rates", None),
                        ("POST", "/api/expenses/create", {
                            "record": {
                                "cat": "雜支", "op": "營運商甲", "ym": "202601",
                                "date": "2026-01-20", "sub": "其他雜項",
                                "cur": "RMB", "amt": "10", "rate": "1",
                            },
                        }),
                        ("POST", "/api/write", {
                            "table": "person", "mode": "create",
                            "record": {"name": "新人員", "role": "營運商"},
                        }),
                        ("POST", "/api/withdraw-detail/delete", {"record_id": "wd_nonexist"}),
                        ("POST", "/api/tax-review", {"action": "start"}),
                    ]
                    for method, path, body in checks:
                        st, resp = self._req(method, path, body)
                        self.assertEqual(st, 409, f"{method} {path} must return 409 on conflict, got {st}: {resp}")
                        self.assertEqual(resp.get("code"), "ERR_MULTIPLE_LEDGERS")
                        self.assertEqual(set(resp.get("ledger_codes") or []), {initial_ledger, "2024"})

                    self.assertIsNone(wb_cache._cache_get("fund_alerts:15"))
                    with self.assertRaises(DB.MultipleLedgersError):
                        wb_reports.fetch_fund_alerts(idle_days=15, force=False)
                    self.assertEqual(store.state, conflict_snap)
                finally:
                    self._stop_server()

    def test_3_prevent_second_ledger_write_and_preserve_non_2026_attachments_and_backup_compat(self):
        import tempfile
        from pathlib import Path

        store = InMemoryPGStore()
        store.add_ledger_row("2025")
        self._start_server(store)
        try:
            rids = DB.batch_create("2025", "17 雜支帳本", [{
                "編號": "202512-雜-1", "結算年月": "202512", "營運商": "營運商甲",
                "費用類別": "雜支", "日期": "2025/12/01", "細項分類": "其他雜項",
                "幣別": "RMB", "原幣金額": 10.0, "匯率": 1.0, "折合RMB": 10.0,
            }], run_hooks=False)
            self.assertEqual(len(rids), 1)
            snap = copy.deepcopy(store.state)

            with self.assertRaises(ValueError):
                DB.batch_create("2024", "17 雜支帳本", [{"編號": "BAD"}], run_hooks=False)
            with self.assertRaises(ValueError):
                DB.create_expense_record_validated("2026", {"日期": "2026/01/01"}, raw_sub="其他雜項")
            with self.assertRaises(ValueError):
                DB.create_expense_subitem("2024", "違規分類")
            with self.assertRaises(ValueError):
                DB.lock_month("2026", "202601")
            with self.assertRaises(ValueError):
                DB.log_system_audit("2024", "TEST", "t", "bad")
            self.assertEqual(store.state, snap)

            # 驗證既有非 2026 單庫的歷史附件讀取相容
            with tempfile.TemporaryDirectory() as tmp_stor:
                att_dir = Path(tmp_stor) / "attachments" / "2025"
                att_dir.mkdir(parents=True, exist_ok=True)
                pdf_bytes = b"%PDF-1.4\n%isolated-attachment-test\n"
                (att_dir / "att_hist_1.pdf").write_bytes(pdf_bytes)
                store.add_attachment("2025", "att_hist_1", "10 對帳單彙總", "stl_25", "202512_statement.pdf")
                with mock.patch.object(DB, "storage_root", return_value=Path(tmp_stor)):
                    got_path = DB.get_attachment_path("att_hist_1")
                    self.assertIsNotNone(got_path)
                    self.assertEqual(Path(got_path).read_bytes(), pdf_bytes)
                    url = f"http://127.0.0.1:{self.port}/att?t=10%20%E5%B0%8D%E5%B8%B3%E5%96%AE%E5%BD%99%E7%B8%BD&r=stl_25&f=att_hist_1&n=202512_statement.pdf"
                    with urlopen(url, timeout=8) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.read(), pdf_bytes)

            lk = DB.lock_month("2025", "202510")
            self.assertTrue(lk["ok"])
            self.assertEqual(DB.resolve_single_ledger(), "2025")

            # 多帳套衝突時 wb_backup.run_backup 不吞 MultipleLedgersError
            store.add_ledger_row("2024")
            with self.assertRaises(DB.MultipleLedgersError):
                wb_backup.run_backup(ledger=None)
        finally:
            self._stop_server()

    def test_4_concurrent_lock_wait_scenarios_1_2_3_and_same_ledger_regression(self):
        # ---------- 時序 ①：UPSERT 等鎖跨歸屬不覆寫、不轉移歸屬、整批回滾 ----------
        store1 = InMemoryPGStore()
        store1.add_ledger_row("shop_main")
        self._start_server(store1)
        try:
            # 正常同碼 UPSERT（先建 EOLD，再以同碼重匯更新）成功
            DB.batch_create("shop_main", "17 雜支帳本", [{
                "record_id": "E_SAME", "結算年月": "202512", "原幣金額": 100.0,
            }], preserve_ids=True, run_hooks=False)
            DB.batch_create("shop_main", "17 雜支帳本", [{
                "record_id": "E_SAME", "結算年月": "202512", "原幣金額": 250.0,
            }], preserve_ids=True, run_hooks=False)
            e_same = store1.get_expense("shop_main", "E_SAME")
            self.assertEqual(e_same["原幣金額"], 250.0)

            # 雙執行緒模擬：連線 1 插入未提交 2024 EOLD(202412, 888)；連線 2 等鎖後連線 1 提交
            t2_waiting = threading.Event()
            t1_committed = threading.Event()

            def on_upsert_wait(pgt, rid, ledger):
                if pgt == "t_17_expense" and rid == "EOLD" and not t2_waiting.is_set():
                    t2_waiting.set()
                    t1_committed.wait(timeout=5)

            store1.on_upsert_wait = on_upsert_wait
            box1 = {}

            def run_upsert():
                try:
                    DB.batch_create("shop_main", "17 雜支帳本", [
                        {"record_id": "E_PRE_ROLLBACK", "結算年月": "202512", "原幣金額": 10.0},
                        {"record_id": "EOLD", "結算年月": "202512", "原幣金額": 30.0},
                    ], preserve_ids=True, run_hooks=False)
                    box1["ok"] = True
                except Exception as exc:
                    box1["exc"] = exc

            th = threading.Thread(target=run_upsert)
            th.start()
            self.assertTrue(t2_waiting.wait(timeout=3))
            # 連線 1 提交 2024 EOLD
            store1.add_expense("2024", "EOLD", {"結算年月": "202412", "原幣金額": 888.0})
            t1_committed.set()
            th.join(timeout=5)
            store1.on_upsert_wait = None

            self.assertIsInstance(box1.get("exc"), DB.MultipleLedgersError)
            # EOLD 原樣維持 2024 / 202412 / 888，且前序同交易列 E_PRE_ROLLBACK 已原子回滾
            eold_rows = [r for r in store1.state["t_17_expense"] if r["record_id"] == "EOLD"]
            self.assertEqual(len(eold_rows), 1)
            self.assertEqual(eold_rows[0]["ledger_code"], "2024")
            self.assertEqual(eold_rows[0]["fields"]["結算年月"], "202412")
            self.assertEqual(eold_rows[0]["fields"]["原幣金額"], 888.0)
            self.assertIsNone(store1.get_expense("shop_main", "E_PRE_ROLLBACK"))
        finally:
            self._stop_server()

        # ---------- 時序 ②：POST /api/write 編輯人員 P 等鎖期間外部改為 2024 -> 回 409、P 不覆寫、稽核零誤記 ----------
        store2 = InMemoryPGStore()
        store2.add_ledger_row("shop_main")
        store2.add_person("shop_main", "P", "原人員", "營運商")
        self._start_server(store2)
        try:
            # 正常同碼編輯人員 P 成功
            st_ok, r_ok = self._req("POST", "/api/write", {
                "table": "person", "mode": "update", "record_id": "P",
                "record": {"name": "原人員_同碼更新", "role": "營運商"},
            })
            self.assertEqual(st_ok, 200)
            self.assertTrue(r_ok["ok"])
            audit_before = len(store2.state["audit_logs"])

            t2_wait2 = threading.Event()
            t1_commit2 = threading.Event()

            def on_row_lock_wait(pgt, rids, ledger):
                if pgt == "t_02_person" and "P" in rids and not t2_wait2.is_set():
                    t2_wait2.set()
                    t1_commit2.wait(timeout=5)

            store2.on_row_lock_wait = on_row_lock_wait
            box2 = {}

            def run_write():
                box2["resp"] = self._req("POST", "/api/write", {
                    "table": "person", "mode": "update", "record_id": "P",
                    "record": {"name": "不該寫入的覆寫名", "role": "營運商"},
                })

            th2 = threading.Thread(target=run_write)
            th2.start()
            self.assertTrue(t2_wait2.wait(timeout=3))
            # 連線 1 將人員 P 改為 2024 並提交
            with store2._lock:
                for r in store2.state["t_02_person"]:
                    if r["record_id"] == "P":
                        r["ledger_code"] = "2024"
            t1_commit2.set()
            th2.join(timeout=5)
            store2.on_row_lock_wait = None

            self.assertEqual(box2["resp"][0], 409)
            self.assertEqual(box2["resp"][1]["code"], "ERR_MULTIPLE_LEDGERS")
            p_row = next(r for r in store2.state["t_02_person"] if r["record_id"] == "P")
            self.assertEqual(p_row["ledger_code"], "2024")
            self.assertEqual(p_row["fields"]["名稱"], "原人員_同碼更新")
            # audit_logs 零新增 shop_main 誤記
            self.assertEqual(len(store2.state["audit_logs"]), audit_before)
        finally:
            self._stop_server()

        # ---------- 時序 ③：紙箱分類 FOR SHARE 等鎖期間外部提交 2024 -> 回 409、雜支零寫入、稽核零殘留 ----------
        store3 = InMemoryPGStore()
        store3.add_ledger_row("shop_main")
        store3.add_person("shop_main", "per_1", "營運商甲", "營運商")
        self._start_server(store3)
        try:
            st_sub, _ = self._req("POST", "/api/expense-subitems/create", {"record": {"name": "紙箱"}})
            self.assertEqual(st_sub, 200)
            # 正常同碼紙箱新增雜支成功
            st_exp_ok, r_exp_ok = self._req("POST", "/api/expenses/create", {
                "record": {
                    "cat": "雜支", "op": "營運商甲", "ym": "202612",
                    "date": "2026-12-10", "sub": "紙箱",
                    "cur": "RMB", "amt": "66", "rate": "1", "note": "同碼紙箱",
                },
            })
            self.assertEqual(st_exp_ok, 200)
            self.assertTrue(r_exp_ok["ok"])
            exp_before = len(store3.state["t_17_expense"])
            audit_before3 = len(store3.state["audit_logs"])

            t2_wait3 = threading.Event()
            t1_commit3 = threading.Event()

            def on_for_share(ledger, norm):
                if norm == "紙箱" and not t2_wait3.is_set():
                    t2_wait3.set()
                    t1_commit3.wait(timeout=5)

            store3.on_subitem_for_share = on_for_share
            box3 = {}

            def run_exp_create():
                box3["resp"] = self._req("POST", "/api/expenses/create", {
                    "record": {
                        "cat": "雜支", "op": "營運商甲", "ym": "202612",
                        "date": "2026-12-11", "sub": "紙箱",
                        "cur": "RMB", "amt": "77", "rate": "1", "note": "等鎖後不該寫入",
                    },
                })

            th3 = threading.Thread(target=run_exp_create)
            th3.start()
            self.assertTrue(t2_wait3.wait(timeout=3))
            # 連線 1 在持有紙箱鎖期間插入他碼 2024 業務列並提交
            store3.add_person("2024", "per_ext_2024", "他碼人員", "營運商")
            t1_commit3.set()
            th3.join(timeout=5)
            store3.on_subitem_for_share = None

            self.assertEqual(box3["resp"][0], 409)
            self.assertEqual(box3["resp"][1]["code"], "ERR_MULTIPLE_LEDGERS")
            self.assertEqual(len(store3.state["t_17_expense"]), exp_before)
            self.assertEqual(len(store3.state["audit_logs"]), audit_before3)
        finally:
            self._stop_server()

    def test_5_attachment_single_ledger_guard_and_409_on_foreign_attachment_row(self):
        import tempfile
        from pathlib import Path

        store = InMemoryPGStore()
        store.add_ledger_row("main")
        self._start_server(store)
        try:
            with tempfile.TemporaryDirectory() as tmp_stor:
                p_main = Path(tmp_stor) / "attachments" / "main"
                p_2024 = Path(tmp_stor) / "attachments" / "2024"
                p_main.mkdir(parents=True, exist_ok=True)
                p_2024.mkdir(parents=True, exist_ok=True)
                main_bytes = b"%PDF-1.4\n%main-ledger-attachment\n"
                ext_bytes = b"%PDF-1.4\n%foreign-2024-secret\n"
                (p_main / "att_main_1.pdf").write_bytes(main_bytes)
                (p_2024 / "att_ext_2024.pdf").write_bytes(ext_bytes)
                store.add_attachment("main", "att_main_1", "10 對帳單彙總", "stl_main", "main.pdf")

                with mock.patch.object(DB, "storage_root", return_value=Path(tmp_stor)):
                    # 1) 單帳套正常狀態：/att 回 HTTP 200 且位元組正確；跨帳套參數回 None
                    url_main = f"http://127.0.0.1:{self.port}/att?t=10%20%E5%B0%8D%E5%B8%B3%E5%96%AE%E5%BD%99%E7%B8%BD&r=stl_main&f=att_main_1&n=main.pdf"
                    with urlopen(url_main, timeout=8) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.read(), main_bytes)
                    self.assertIsNotNone(DB.get_attachment_path("att_main_1"))
                    self.assertIsNone(DB.get_attachment_path("att_main_1", ledger="2024"))

                    # 2) 僅在 attachments 表插入另一 ledger_code='2024' 的假附件
                    store.add_attachment("2024", "att_ext_2024", "10 對帳單彙總", "stl_24", "ext.pdf")

                    # /att 不論請求 main 舊 token 或 2024 假 token 皆回 HTTP 409 且不傳檔
                    url_ext = f"http://127.0.0.1:{self.port}/att?t=10%20%E5%B0%8D%E5%B8%B3%E5%96%AE%E5%BD%99%E7%B8%BD&r=stl_24&f=att_ext_2024&n=ext.pdf"
                    for u_att in (url_main, url_ext):
                        with self.assertRaises(HTTPError) as cm:
                            urlopen(u_att, timeout=8)
                        self.assertEqual(cm.exception.code, 409)
                        raw_body = cm.exception.read()
                        self.assertNotIn(b"%PDF-1.4", raw_body)
                        body_json = json.loads(raw_body.decode("utf-8"))
                        self.assertEqual(body_json["code"], "ERR_MULTIPLE_LEDGERS")
                        self.assertEqual(set(body_json["ledger_codes"]), {"main", "2024"})

                    # /open-excel 與 /api/xlsx-preview 同樣回 HTTP 409
                    st_ox, r_ox = self._req("POST", "/open-excel", {
                        "t": "10 對帳單彙總", "r": "stl_main", "f": "att_main_1", "n": "main.pdf",
                    })
                    self.assertEqual(st_ox, 409)
                    self.assertEqual(r_ox["code"], "ERR_MULTIPLE_LEDGERS")

                    st_xp, r_xp = self._req("GET", "/api/xlsx-preview?table=Summary&rid=s1")
                    self.assertEqual(st_xp, 409)
                    self.assertEqual(r_xp["code"], "ERR_MULTIPLE_LEDGERS")

                    # 直接呼叫 DB.get_attachment_path 皆拋出 MultipleLedgersError
                    with self.assertRaises(DB.MultipleLedgersError):
                        DB.get_attachment_path("att_main_1")
                    with self.assertRaises(DB.MultipleLedgersError):
                        DB.get_attachment_path("att_ext_2024")
        finally:
            self._stop_server()

    def test_6_wallet_report_build_local_pg_schema_check_no_cli(self):
        store = InMemoryPGStore()
        store.add_ledger_row("main")
        self._start_server(store)
        try:
            # 1) 即使舊欄位目錄快取為空（{}），build() 仍直接核對本機 PostgreSQL schema 並成功回傳
            with mock.patch.object(DB, "_fields_catalog", return_value={}):
                rep, det = WR.build()
            self.assertEqual((rep, det), ("Transaction Report", "Transaction Detail"))

            # 2) 三張表任一缺少 seq 均先拋出準確本機 schema 缺失錯誤（絕不誤過關）
            for tbl_name in ("t_wallet_report", "t_wallet_detail", "t_05_shop"):
                store.pg_schema[tbl_name].discard("seq")
                with self.assertRaises(RuntimeError) as cm_seq:
                    WR.build()
                self.assertIn(tbl_name, str(cm_seq.exception))
                self.assertIn("seq", str(cm_seq.exception))
                store.pg_schema[tbl_name].add("seq")

            # 3) 缺少 report_rid 拋出準確本機 schema 錯誤（非舊 CLI 錯）
            store.pg_schema["t_wallet_detail"].discard("report_rid")
            with self.assertRaises(RuntimeError) as cm_col:
                WR.build()
            self.assertIn("t_wallet_detail", str(cm_col.exception))
            self.assertIn("report_rid", str(cm_col.exception))
            self.assertNotIn("CLI", str(cm_col.exception))
            store.pg_schema["t_wallet_detail"].add("report_rid")

            # 4) 缺少 ledger_code 時先核對 schema 報準確 RuntimeError（絕不外洩原始 SQL UndefinedColumn）
            store.pg_schema["t_wallet_report"].discard("ledger_code")
            with self.assertRaises(RuntimeError) as cm_lc:
                WR.build()
            self.assertIn("t_wallet_report", str(cm_lc.exception))
            self.assertIn("ledger_code", str(cm_lc.exception))
            store.pg_schema["t_wallet_report"].add("ledger_code")

            # 5) 缺資料表時先核對 schema 報準確 RuntimeError（絕不外洩原始 SQL UndefinedTable）
            saved_cols = store.pg_schema.pop("t_wallet_report")
            with self.assertRaises(RuntimeError) as cm_tbl:
                WR.build()
            self.assertIn("t_wallet_report", str(cm_tbl.exception))
            self.assertIn("schema.sql", str(cm_tbl.exception))
            store.pg_schema["t_wallet_report"] = saved_cols

            # 6) 表與欄位齊全但存在多帳套衝突時，仍正確拋出 DB.MultipleLedgersError
            store.add_ledger_row("2024")
            with self.assertRaises(DB.MultipleLedgersError):
                WR.build()
        finally:
            self._stop_server()

    def test_7_reports_batch_attachments_o1_scan_missing_files_and_409(self):
        import tempfile
        from pathlib import Path

        store = InMemoryPGStore()
        store.add_ledger_row("main")
        self._start_server(store)
        try:
            with tempfile.TemporaryDirectory() as tmp_stor:
                att_dir = Path(tmp_stor) / "attachments" / "main"
                att_dir.mkdir(parents=True, exist_ok=True)
                pdf_ok = b"%PDF-1.4\n%batch-att-ok\n"

                # 構造 200 筆對帳單（含重複 token、正常存在檔、磁碟遺失檔、DB 無此 token）
                stl_recs = []
                for i in range(200):
                    if i == 198:
                        tok = "att_stl_disk_missing"
                        store.add_attachment("main", tok, "10 對帳單彙總", f"stl_{i}", f"s_{i}.pdf")
                    elif i == 199:
                        tok = "att_stl_db_missing"
                    else:
                        tok = "att_stl_dup" if i in (0, 1) else f"att_stl_{i}"
                        fp = att_dir / f"{tok}.pdf"
                        if not fp.exists():
                            fp.write_bytes(pdf_ok)
                            store.add_attachment("main", tok, "10 對帳單彙總", f"stl_{i}", f"{tok}.pdf")
                    stl_recs.append({
                        "record_id": f"stl_{i}",
                        "報表識別號": f"STL-shop1-{i:04d}",
                        "賣場帳號": "shop1",
                        "銷帳序號": f"{i:04d}",
                        "對帳單PDF": [{"name": f"{tok}.pdf", "file_token": tok}],
                    })

                # 構造 20 筆稅單（含正常存在檔、磁碟遺失檔、DB 無此 token）
                tax_recs = []
                for i in range(20):
                    if i == 18:
                        tok = "att_tax_disk_missing"
                        store.add_attachment("main", tok, "12 稅單明細", f"tax_{i}", f"t_{i}.pdf")
                    elif i == 19:
                        tok = "att_tax_db_missing"
                    else:
                        tok = f"att_tax_{i}"
                        (att_dir / f"{tok}.pdf").write_bytes(pdf_ok)
                        store.add_attachment("main", tok, "12 稅單明細", f"tax_{i}", f"{tok}.pdf")
                    tax_recs.append({
                        "record_id": f"tax_{i}",
                        "稅單號碼": f"AAI000000000{i:02d}",
                        "統一編號": "12345678",
                        "納稅義務人": "測試公司",
                        "進口貨物日期": "2026/01/15",
                        "進口年月": "202601",
                        "稅單PDF": [{"name": f"{tok}.pdf", "file_token": tok}],
                    })

                scan_calls = []
                orig_resolve = DB.resolve_single_ledger

                def counting_resolve(force=False):
                    scan_calls.append(force)
                    return orig_resolve(force=force)

                def fake_record_list(ledger, table, limit=200, offset=0):
                    if DB.biz_table(table) == "10 對帳單彙總":
                        return stl_recs, True, False
                    return [], True, False

                with (
                    mock.patch.object(DB, "storage_root", return_value=Path(tmp_stor)),
                    mock.patch.object(DB, "resolve_single_ledger", side_effect=counting_resolve),
                    mock.patch.object(DB, "record_list", side_effect=fake_record_list),
                    mock.patch.object(DB, "settlement_detail_counts", return_value={}),
                    mock.patch.object(DB, "settlement_stats", return_value={"total": 200}),
                    mock.patch.object(DB, "tax_page", return_value=(tax_recs, False, {"total_all": 20, "count": 20, "all_yms": ["202601"], "all_tax_ids": ["12345678"]})),
                    mock.patch.object(DB, "tax_query", return_value=tax_recs),
                ):
                    # 1) 200 附檔對帳單強刷：掃描次數為常數 O(1)（<= 3，絕非 200+），且正常／缺檔狀態準確
                    wb_cache._cache_clear()
                    scan_calls.clear()
                    st_s, d_s = self._req("GET", "/api/settlements?force=1")
                    self.assertEqual(st_s, 200)
                    self.assertEqual(len(d_s["summary"]), 200)
                    self.assertLessEqual(len(scan_calls), 3, f"Expected O(1) <= 3 scans for 200 settlements, got {len(scan_calls)}")
                    by_stl = {x["_rid"]: x["_att_local"] for x in d_s["summary"]}
                    self.assertTrue(by_stl["stl_0"])
                    self.assertTrue(by_stl["stl_1"])   # 重複 token 同樣命中
                    self.assertTrue(by_stl["stl_197"])
                    self.assertFalse(by_stl["stl_198"])  # 磁碟遺失
                    self.assertFalse(by_stl["stl_199"])  # DB 無此 token

                    # 2) 20 附檔稅單強刷：掃描次數為常數 O(1)（<= 2，絕非 21），正常／缺檔狀態準確
                    wb_cache._cache_clear()
                    scan_calls.clear()
                    st_t, d_t = self._req("GET", "/api/tax?force=1")
                    self.assertEqual(st_t, 200)
                    self.assertEqual(len(d_t["items"]), 20)
                    self.assertLessEqual(len(scan_calls), 2, f"Expected O(1) <= 2 scans for 20 tax rows, got {len(scan_calls)}")
                    by_tax = {x["_rid"]: x["att_local"] for x in d_t["items"]}
                    self.assertTrue(by_tax["tax_0"])
                    self.assertTrue(by_tax["tax_17"])
                    self.assertFalse(by_tax["tax_18"])   # 磁碟遺失
                    self.assertFalse(by_tax["tax_19"])   # DB 無此 token

                    # 3) query_tax 20 附檔查詢：掃描次數同樣為 O(1)（<= 2）
                    scan_calls.clear()
                    st_q, d_q = self._req("GET", "/api/tax/query?tax_id=12345678")
                    self.assertEqual(st_q, 200)
                    self.assertEqual(len(d_q["items"]), 20)
                    self.assertLessEqual(len(scan_calls), 2, f"Expected O(1) <= 2 scans for query_tax, got {len(scan_calls)}")
                    by_q = {x["_rid"]: x["att_local"] for x in d_q["items"]}
                    self.assertTrue(by_q["tax_0"])
                    self.assertFalse(by_q["tax_18"])
                    self.assertFalse(by_q["tax_19"])

                    # 4) attachments 插入異碼 2024 後，報表與 /att 下載全部回 HTTP 409
                    store.add_attachment("2024", "att_foreign_24", "10 對帳單彙總", "stl_f", "f.pdf")
                    for path in ("/api/settlements?force=1", "/api/tax?force=1", "/api/tax/query?tax_id=12345678"):
                        st_c, r_c = self._req("GET", path)
                        self.assertEqual(st_c, 409, f"{path} must return 409 on foreign attachment row")
                        self.assertEqual(r_c["code"], "ERR_MULTIPLE_LEDGERS")
                    url_att = f"http://127.0.0.1:{self.port}/att?t=10%20%E5%B0%8D%E5%B8%B3%E5%96%AE%E5%BD%99%E7%B8%BD&r=stl_0&f=att_stl_dup&n=att_stl_dup.pdf"
                    with self.assertRaises(HTTPError) as cm_att:
                        urlopen(url_att, timeout=8)
                    self.assertEqual(cm_att.exception.code, 409)
                    self.assertNotIn(b"%PDF-1.4", cm_att.exception.read())
        finally:
            self._stop_server()

    def test_8_cold_start_apply_schema_reports_missing_ledger_code_table_and_cleans_pool(self):
        # 案例 1~3：冷啟時既有 t_wallet_report / t_wallet_detail / t_05_shop 缺 ledger_code
        # 須在執行 schema.sql 索引前精確指出表名與 ledger_code，並關閉失敗連線池、不留半初始化狀態
        for bad_tbl in ("t_wallet_report", "t_wallet_detail", "t_05_shop"):
            with self.subTest(missing_ledger_code_table=bad_tbl):
                DB.close_pool()
                DB.reset_single_ledger_cache()
                store = InMemoryPGStore()
                store.pg_schema[bad_tbl].discard("ledger_code")
                fake_pool = store.pool()
                try:
                    with mock.patch.object(DB, "ConnectionPool", return_value=fake_pool):
                        with self.assertRaises(RuntimeError) as cm:
                            WR.build()
                    msg = str(cm.exception)
                    self.assertIn(bad_tbl, msg)
                    self.assertIn("ledger_code", msg)
                    # 驗證失敗建立的連線池已關閉、全域狀態乾淨且未自動補欄
                    self.assertTrue(fake_pool.closed)
                    self.assertIsNone(DB._POOL)
                    self.assertFalse(DB._SCHEMA_READY)
                    self.assertNotIn("ledger_code", store.pg_schema[bad_tbl])
                finally:
                    DB.close_pool()
                    DB.reset_single_ledger_cache()

        # 案例 4：全新空庫（無任何既有表）冷啟呼叫 WR.build() -> 正常套用 schema.sql 建表並初始化單帳套
        DB.close_pool()
        DB.reset_single_ledger_cache()
        empty_store = InMemoryPGStore()
        empty_store.pg_schema.clear()
        empty_pool = empty_store.pool()
        try:
            with mock.patch.object(DB, "ConnectionPool", return_value=empty_pool):
                rep, det = WR.build()
            self.assertEqual((rep, det), ("Transaction Report", "Transaction Detail"))
            self.assertFalse(empty_pool.closed)
            self.assertIs(DB._POOL, empty_pool)
            self.assertTrue(DB._SCHEMA_READY)
            self.assertEqual(DB.resolve_single_ledger(), "main")
        finally:
            DB.close_pool()
            DB.reset_single_ledger_cache()


if __name__ == "__main__":
    unittest.main(verbosity=2)
