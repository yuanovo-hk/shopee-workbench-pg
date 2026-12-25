#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大量報表批次上傳：真實獨立 PostgreSQL 16 整合測試（涵蓋獨立審查 1–22 項核心行為）。

嚴格沿用 assert_not_production_dsn()，絕不連線正式資料庫或既有 Docker 容器。
若本機未安裝獨立 PostgreSQL 二進位檔（initdb/pg_ctl）且未設定隔離 TEST_PG_DSN，則略過。
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import openpyxl
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pg_db as DB
import wb_cache
import wb_core as C
import wb_upload_batch as UB
import workbench_server as SRV
from tests.test_batch_upload_history import _make_wallet_xlsx, _make_income_xlsx
from tests.test_expense_subitems_pg_isolated import (
    assert_not_production_dsn,
    _find_local_pg_binaries,
    _pick_free_port,
)


def _good_settlement():
    fields = {
        "賣場帳號": "shop_alpha", "銷帳序號": "10013",
        "對帳區間": "2026/12/01 - 2026/12/10",
        "買家支付商品金額A": 100, "買家支付運費金額B": 10, "買家退款金額C": -5,
        "賣場優惠券D": 2, "非當月個案調整E": 3, "合計總金額": 107,
        "銷售金額未稅": 105, "營業稅": 5, "應開立發票金額": 110,
        "發票筆數": 1, "服務費總金額": 0,
    }
    details = [{
        "類型": "訂單", "訂單編號": "ORD-1001", "對帳月份": "202612",
        "買家支付商品金額": 100, "買家支付運費金額": 10, "買家退款金額": -5, "賣場優惠券": 2,
    }]
    return fields, details


def _good_tax():
    return {
        "稅單號碼": "AXI12345678901", "統一編號": "12345678",
        "納稅義務人": "達鑫國際電商有限公司", "進口貨物日期": "115/12/01",
        "進口年月": "2026-12", "提裝貨單號": "AB123456", "快遞業者": "黑貓宅急便",
        "進口稅": 10, "推廣貿易服務費": 0, "營業稅": 50, "稅費合計": 60, "營業稅稅基": 1000,
    }


# 測試佈景：舊測試以 create(manifest_sealed=True) 當種子；正式規則封存後不得新增，改為註冊達預期後才封存（僅測試進程）
if not getattr(DB, "_TEST_AUTO_SEAL_WRAPPED", False):
    DB._TEST_AUTO_SEAL_MAP = {}
    _TEST_ORIG_REGISTER = DB.register_upload_batch_items
    def _test_auto_seal_register(ledger, batch_id, items, server_run_id="", allow_non_pending_internal=False):
        res = _TEST_ORIG_REGISTER(ledger, batch_id, items, server_run_id=server_run_id, allow_non_pending_internal=allow_non_pending_internal)
        exp = DB._TEST_AUTO_SEAL_MAP.get(batch_id)
        if exp is not None and res.get("batch") and not res["batch"].get("manifest_sealed"):
            if int(res["batch"].get("total_files") or 0) >= int(exp or 0):
                try:
                    res["batch"] = DB.seal_upload_batch_manifest(ledger, batch_id, expected_total=int(exp) or None)
                except Exception:
                    pass
        return res
    DB.register_upload_batch_items = _test_auto_seal_register
    DB._TEST_AUTO_SEAL_WRAPPED = True


class _BoomConn:
    def __init__(self, conn):
        self._c = conn

    def cursor(self, *a, **k):
        return self._c.cursor(*a, **k)

    def commit(self):
        owner = getattr(self, "_owner", None)
        if owner is not None:
            owner._commits += 1
            if owner._commits <= owner.skip_commits:
                self._c.commit()
                return
        self._c.commit()
        raise psycopg.OperationalError("simulated connection loss after commit")

    def rollback(self):
        return self._c.rollback()


class _CommitBoomPool:
    def __init__(self, real_pool, skip_commits=1):
        self.real = real_pool
        self.skip_commits = skip_commits
        self._commits = 0

    @contextmanager
    def connection(self):
        with self.real.connection() as conn:
            proxy = _BoomConn(conn)
            proxy._owner = self
            yield proxy


class _CountingCursor:
    _supports_fast_ledger_check = True

    def __init__(self, cur, box):
        self._c = cur
        self._box = box

    def __enter__(self):
        self._c.__enter__()
        return self

    def __exit__(self, *a):
        return self._c.__exit__(*a)

    def execute(self, sql, params=None, *a, **k):
        self._box["n"] += 1
        self._box["sql"].append(" ".join(str(sql).split())[:120])
        return self._c.execute(sql, params, *a, **k)

    def __getattr__(self, k):
        return getattr(self._c, k)


class _CountingConn:
    def __init__(self, conn, box):
        self._c = conn
        self._box = box

    def cursor(self, *a, **k):
        return _CountingCursor(self._c.cursor(*a, **k), self._box)

    def __getattr__(self, k):
        return getattr(self._c, k)


class _CountingPool:
    def __init__(self, real, box):
        self.real = real
        self.box = box

    @contextmanager
    def connection(self):
        with self.real.connection() as conn:
            yield _CountingConn(conn, self.box)


class TestBatchUploadHistoryStandalonePG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls._pg_ctl = None
        cls._pgdata = None
        cls._dsn = None

        env_dsn = (os.environ.get("TEST_PG_DSN") or "").strip()
        if env_dsn:
            assert_not_production_dsn(env_dsn)
            cls._dsn = env_dsn
            return

        initdb, pg_ctl = _find_local_pg_binaries()
        if not (initdb and pg_ctl):
            raise unittest.SkipTest(
                "本機未安裝獨立 PostgreSQL 二進位檔（initdb/pg_ctl）且未提供獨立 TEST_PG_DSN；"
                "依安全規範嚴格禁止連線正式資料庫或在正式庫建立測試 schema，故略過本整合測試。"
            )

        cls._tmpdir = tempfile.TemporaryDirectory(prefix="shopee_up_ephemeral_pg_")
        cls._pgdata = str(Path(cls._tmpdir.name) / "pgdata")
        logfile = str(Path(cls._tmpdir.name) / "pg.log")
        port = _pick_free_port()

        subprocess.run(
            [initdb, "-D", cls._pgdata, "-U", "pgtest", "--auth=trust", "--encoding=UTF8", "--no-locale"],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            [pg_ctl, "-D", cls._pgdata, "-l", logfile, "-o", f"-h 127.0.0.1 -p {port} -k ''", "start"],
            check=True, capture_output=True, text=True,
        )
        cls._pg_ctl = pg_ctl
        cls._dsn = f"host=127.0.0.1 port={port} dbname=postgres user=pgtest"

    @classmethod
    def tearDownClass(cls):
        if cls._pg_ctl and cls._pgdata:
            subprocess.run(
                [cls._pg_ctl, "-D", cls._pgdata, "-m", "fast", "stop"],
                capture_output=True, text=True,
            )
        if cls._tmpdir:
            cls._tmpdir.cleanup()

    def setUp(self):
        self.schema = "iso_up_" + secrets.token_hex(6)
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{self.schema}"')
        iso_dsn = f"{self._dsn} options=-csearch_path={self.schema}"
        self.iso_dsn = iso_dsn
        self.pool = ConnectionPool(
            conninfo=iso_dsn, min_size=1, max_size=16,
            kwargs={"row_factory": dict_row, "autocommit": False}, open=True, timeout=30.0,
        )
        DB._apply_schema(self.pool)
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        self.tmpdir = tempfile.TemporaryDirectory(prefix="shopee_up_files_")
        self.storage_dir = Path(self.tmpdir.name) / "storage"
        self.upload_dir = self.storage_dir / "uploads"
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._patches = [
            mock.patch.object(DB, "get_pool", return_value=self.pool),
            mock.patch.object(DB, "storage_root", return_value=self.storage_dir),
            mock.patch.object(C, "UPLOAD_DIR", str(self.upload_dir)),
            mock.patch.object(SRV, "UPLOAD_DIR", str(self.upload_dir)),
            mock.patch.object(SRV.H, "log_message", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()
        self.ledger = DB.resolve_single_ledger()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        try:
            self.pool.close()
        finally:
            with psycopg.connect(self._dsn, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
            self.tmpdir.cleanup()

    # ---------- helpers ----------
    def _seed_master(self):
        DB.batch_create(self.ledger, "01 公司", [{
            "名稱：公司／自然人": "達鑫國際電商有限公司", "統一編號／身分證字號": "12345678",
        }])
        DB.batch_create(self.ledger, "05 賣場", [
            {"賣場帳號": "shop_alpha", "進帳彙總類型": "公司"},
            {"賣場帳號": "shop_beta", "進帳彙總類型": "公司"},
        ])

    def _wallet_bytes(self, acct="shop_alpha", start="2026/12/01", end="2026/12/10", n=3, name="w.xlsx"):
        p = Path(self.tmpdir.name) / f"{secrets.token_hex(4)}_{name}"
        _make_wallet_xlsx(p, acct=acct, start=start, end=end, n_rows=n)
        return p.read_bytes()

    def _income_bytes(self, acct="shop_alpha", start="2026/12/01", end="2026/12/31", n=2):
        p = Path(self.tmpdir.name) / f"{secrets.token_hex(4)}_inc.xlsx"
        _make_income_xlsx(p, acct=acct, start=start, end=end, n_rows=n)
        return p.read_bytes()

    def _new_batch(self, expected=0, sealed=False, label="t"):
        b = DB.create_upload_batch(
            self.ledger, source_mode="remote_http", source_label=label,
            expected_total=expected, manifest_sealed=False, server_run_id=UB.SERVER_RUN_ID,
        )
        DB._TEST_AUTO_SEAL_MAP[b["batch_id"]] = expected if sealed else None
        return b["batch_id"]

    def _register(self, bid, items):
        res = DB.register_upload_batch_items(self.ledger, bid, items, server_run_id=UB.SERVER_RUN_ID)
        return {x["relative_path"]: x["item_id"] for x in res["registered"]}, res

    def _register_file(self, bid, rel, raw, name=None, mtime=1000, kind="wallet"):
        name = name or os.path.basename(rel)
        ids, res = self._register(bid, [{
            "relative_path": rel, "file_name": name, "file_size": len(raw),
            "file_mtime_ms": mtime, "file_fingerprint": f"{len(raw)}:{mtime}", "report_kind": kind,
        }])
        return ids[rel], res

    def _finalize_sealed(self, bid, expected):
        b = DB.seal_upload_batch_manifest(self.ledger, bid, expected_total=expected)
        return DB.finalize_upload_batch(self.ledger, bid)

    # ---------- 1) schema / guard / unique constraints ----------
    def test_1_schema_guard_triggers_and_unique_constraints(self):
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT ledger_code FROM t_single_ledger_guard WHERE id = 1")
                self.assertEqual(cur.fetchone()["ledger_code"], self.ledger)
                cur.execute(
                    """
                    SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()
                      AND indexname IN (
                        'uq_t12_ledger_taxno_nonempty','uq_t10_ledger_acct_serial_nonempty',
                        'uq_t11_ledger_order_nonempty','uq_twr_ledger_period_nonempty',
                        'uq_twd_ledger_txid_nonempty','uq_tincsum_ledger_acct_start_nonempty',
                        'uq_tadj_ledger_acct_start_nonempty','uq_tadjd_ledger_ident_nonempty',
                        'uq_attachments_storage_path','idx_t12_ledger_fields_taxno',
                        'idx_t10_ledger_acct_serial','idx_twd_ledger_txid','idx_t12_ledger_ym'
                      )
                    """
                )
                names = {r["indexname"] for r in cur.fetchall()}
        for need in (
            "uq_t12_ledger_taxno_nonempty", "uq_t10_ledger_acct_serial_nonempty",
            "uq_t11_ledger_order_nonempty", "uq_twr_ledger_period_nonempty",
            "uq_twd_ledger_txid_nonempty", "uq_tincsum_ledger_acct_start_nonempty",
            "uq_tadj_ledger_acct_start_nonempty", "uq_tadjd_ledger_ident_nonempty",
            "uq_attachments_storage_path", "idx_t12_ledger_fields_taxno",
            "idx_t10_ledger_acct_serial", "idx_twd_ledger_txid", "idx_t12_ledger_ym",
        ):
            self.assertIn(need, names)

        # 任何來源寫入第二個帳套碼，由資料庫觸發器立即拒絕（不只靠應用層）
        with psycopg.connect(self.iso_dsn, autocommit=True, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                with self.assertRaises(psycopg.errors.CheckViolation):
                    cur.execute(
                        "INSERT INTO t_upload_batch (batch_id, ledger_code, source_mode, source_label) VALUES ('ub_foreign', '2024_foreign', 'remote_http', 'x')"
                    )
                with self.assertRaises(psycopg.errors.CheckViolation):
                    cur.execute("INSERT INTO ledgers (code, year, label, is_active) VALUES ('2024_foreign', '2024', 'x', TRUE)")
                # 業務鍵唯一約束：同 ledger 重複稅單號／附件 storage_path 被拒
                cur.execute(
                    "INSERT INTO t_12_tax (record_id, ledger_code, fields) VALUES ('t1', %s, %s::jsonb)",
                    (self.ledger, json.dumps({"稅單號碼": "AXI12345678901"})),
                )
                with self.assertRaises(psycopg.errors.UniqueViolation):
                    cur.execute(
                        "INSERT INTO t_12_tax (record_id, ledger_code, fields) VALUES ('t2', %s, %s::jsonb)",
                        (self.ledger, json.dumps({"稅單號碼": "AXI12345678901"})),
                    )
                cur.execute(
                    "INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path) "
                    "VALUES ('a1', %s, 'x', 'r1', 'f', 'a.pdf', 's', 1, 'attachments/x/a.pdf')",
                    (self.ledger,),
                )
                with self.assertRaises(psycopg.errors.UniqueViolation):
                    cur.execute(
                        "INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path) "
                        "VALUES ('a2', %s, 'x', 'r2', 'f', 'a.pdf', 's', 1, 'attachments/x/a.pdf')",
                        (self.ledger,),
                    )

    # ---------- 2) 跨批併發零重帳（四種報表）與同批併發 ----------
    def test_2_cross_batch_idempotency_wallet_income_settlement_tax_and_same_batch_no_deadlock(self):
        self._seed_master()

        def run_pair(kind, raw, name, report_kind, parse_ctx=None):
            b1, b2 = self._new_batch(1, True, "A-" + kind), self._new_batch(1, True, "B-" + kind)
            i1 = self._register(bid=b1, items=[{"relative_path": f"r1/{name}", "file_name": name, "file_size": len(raw), "file_mtime_ms": 1000, "file_fingerprint": f"{len(raw)}:1000", "report_kind": report_kind}])[0][f"r1/{name}"]
            i2 = self._register(bid=b2, items=[{"relative_path": f"r2/{name}", "file_name": name, "file_size": len(raw), "file_mtime_ms": 1001, "file_fingerprint": f"{len(raw)}:1001", "report_kind": report_kind}])[0][f"r2/{name}"]
            barrier = threading.Barrier(2)
            out = []

            def wk(bid, iid):
                barrier.wait()
                out.append(UB.process_upload_item(self.ledger, bid, iid, raw_bytes=raw))

            ts = [threading.Thread(target=wk, args=(b1, i1)), threading.Thread(target=wk, args=(b2, i2))]
            for t in ts:
                t.start()
            for t in ts:
                t.join(timeout=30)
            self.assertEqual(len(out), 2)
            self.assertEqual(sorted(x.get("status") for x in out), ["duplicate", "success"])
            return b1, b2

        # wallet
        wraw = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/10", 4)
        run_pair("wallet", wraw, "wallet.xlsx", "wallet")
        self.assertEqual(len(DB.find_wallet_reports_by_accts(self.ledger, ["shop_alpha"])), 1)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_wallet_detail WHERE ledger_code = %s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 4)
        # 同批兩個相同內容不同路徑併發（同批搶占不得死鎖）
        sb = self._new_batch(2, True, "same-batch")
        wraw_same = self._wallet_bytes("shop_beta", "2026/12/01", "2026/12/10", 3)
        ids, _ = self._register(sb, [
            {"relative_path": "s/a.xlsx", "file_name": "wallet.xlsx", "file_size": len(wraw_same), "file_mtime_ms": 50, "file_fingerprint": f"{len(wraw_same)}:50", "report_kind": "wallet"},
            {"relative_path": "s/b.xlsx", "file_name": "wallet.xlsx", "file_size": len(wraw_same), "file_mtime_ms": 51, "file_fingerprint": f"{len(wraw_same)}:51", "report_kind": "wallet"},
        ])
        barrier = threading.Barrier(2)
        out2 = []

        def wk2(iid):
            barrier.wait()
            out2.append(UB.process_upload_item(self.ledger, sb, iid, raw_bytes=wraw_same))

        ts = [threading.Thread(target=wk2, args=(ids["s/a.xlsx"],)), threading.Thread(target=wk2, args=(ids["s/b.xlsx"],))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=30)
        self.assertEqual(len(out2), 2)
        self.assertEqual(sorted(x.get("status") for x in out2), ["duplicate", "success"])
        self.assertEqual(len(DB.find_wallet_reports_by_accts(self.ledger, ["shop_alpha"])), 1)
        self.assertEqual(len(DB.find_wallet_reports_by_accts(self.ledger, ["shop_beta"])), 1)

        # income
        iraw = self._income_bytes("shop_alpha", "2026/12/01", "2026/12/31", 2)
        run_pair("income", iraw, "income.xlsx", "income")
        ex_sum = DB.find_income_summaries_by_accts(self.ledger, ["shop_alpha"])
        self.assertEqual(len(ex_sum), 1)
        sid_inc = ex_sum[0]["record_id"]
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                for tbl, n in (("t_income", 2), ("t_service_fee", 2), ("t_adjustment", 1), ("t_adjustment_detail", 1)):
                    cur.execute(f"SELECT COUNT(*) AS c FROM {tbl} WHERE ledger_code = %s", (self.ledger,))
                    self.assertEqual(cur.fetchone()["c"], n, tbl)
        self.assertTrue(DB.verify_record_attachment_readable(self.ledger, "Summary", sid_inc, "來源檔案"))

        # settlement
        stl_fields, stl_details = _good_settlement()
        with mock.patch.object(UB, "_parse_settlement_pdf_single", return_value=(stl_fields, stl_details, [], "coord")):
            run_pair("settlement", b"%PDF-1.4 fake settlement", "settle.pdf", "settlement")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_10_settlement WHERE ledger_code = %s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 1)
                cur.execute("SELECT COUNT(*) AS c FROM t_11_settlement_detail WHERE ledger_code = %s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 1)
        # 同號同內容第二次上傳（新批次）→ duplicate，不新增
        b3 = self._new_batch(1, True, "settle-dup")
        i3, _ = self._register_file(b3, "r3/settle.pdf", b"%PDF-1.4 fake settlement", kind="settlement")
        with mock.patch.object(UB, "_parse_settlement_pdf_single", return_value=(stl_fields, stl_details, [], "coord")):
            r3 = UB.process_upload_item(self.ledger, b3, i3, raw_bytes=b"%PDF-1.4 fake settlement")
        self.assertEqual(r3["status"], "duplicate")
        self.assertEqual(DB.find_settlements_by_serials(self.ledger, ["10013"]).__len__(), 1)

        # tax（新稅單通過檢核）
        traw = b"%PDF-1.4 fake tax"
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(_good_tax(), "coord")):
            run_pair("tax", traw, "AXI12345678901.pdf", "tax")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT record_id, check_result FROM t_12_tax WHERE ledger_code = %s", (self.ledger,))
                rows = cur.fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["check_result"], "已歸檔")
        self.assertTrue(DB.verify_record_attachment_readable(self.ledger, "12 稅單明細", rows[0]["record_id"], "稅單PDF"))

    # ---------- 3) 關帳保護（對帳/進帳子表繼承父表年月、舊入口 batch_*） ----------
    def test_3_locked_month_details_parent_inheritance_and_legacy_write_guards(self):
        self._seed_master()
        # 建立未關帳月份父表
        sum_rid = DB.batch_create(self.ledger, "Summary", [{
            "賣場帳號": "shop_alpha", "期間起": "2026/10/01", "期間迄": "2026/10/31",
            "結算年月KEY": "202610", "報表識別號": "INC-shop_alpha-202610",
        }])[0]
        stl_rid = DB.batch_create(self.ledger, "10 對帳單彙總", [{
            "賣場帳號": "shop_alpha", "銷帳序號": "20001", "對帳區間": "2026/09/01 - 2026/09/30",
            "合計總金額": 100, "應開立發票金額": 100, "買家支付商品金額A": 100,
        }])[0]
        adj_rid = DB.batch_create(self.ledger, "Adjustment", [{
            "賣家帳號": "shop_alpha", "期間起": "2026/10/01", "期間迄": "2026/10/31",
            "關聯：進帳報表": [sum_rid],
        }])[0]
        DB.lock_month(self.ledger, "202610", locked_by="test")
        DB.lock_month(self.ledger, "202609", locked_by="test")
        DB.lock_month(self.ledger, "202611", locked_by="test")

        # 進帳子表未帶期間，只連結父表 → 必須先由父表繼承年月再驗關帳鎖
        for table, payload in (
            ("Income", {"訂單編號": "ORD-L1", "關聯：進帳報表": [sum_rid]}),
            ("Service Fee Details", {"訂單編號": "ORD-L1", "關聯：進帳報表": [sum_rid]}),
            ("Adjustment Detail", {"識別": "x_1", "關聯：Adjustment": [adj_rid]}),
        ):
            with self.assertRaises(DB.MonthLockedError, msg=f"{table} 應被關帳鎖擋下"):
                DB.batch_create(self.ledger, table, [payload])
        # 對帳明細只連結父表 → 繼承父表對帳區間年月後擋下
        with self.assertRaises(DB.MonthLockedError):
            DB.batch_create(self.ledger, "11 對帳單明細", [{
                "訂單編號": "ORD-L2", "對帳單彙總": [stl_rid],
            }])
        # 修改既有 Summary 搬入已關帳月份 → 擋下
        with self.assertRaises(DB.MonthLockedError):
            DB.batch_update(self.ledger, "Summary", {sum_rid: {"期間起": "2026/10/01", "期間迄": "2026/10/31"}})
        # 已鎖月份存在但紀錄缺年月 → 不允許模糊放行
        with self.assertRaises(ValueError):
            DB.batch_create(self.ledger, "Transaction Report", [{"賣家帳號": "shop_alpha", "進帳總計": 0}])
        # 批次入口：202611 進帳檔失敗 ERR_MONTH_LOCKED 且零寫入
        raw = self._income_bytes("shop_alpha", "2026/11/01", "2026/11/30", 2)
        b = self._new_batch(1, True, "locked")
        iid, _ = self._register_file(b, "r/locked_inc.xlsx", raw, kind="income")
        r = UB.process_upload_item(self.ledger, b, iid, raw_bytes=raw)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["code"], "ERR_MONTH_LOCKED")
        inc_summaries = DB.find_income_summaries_by_accts(self.ledger, ["shop_alpha"])
        self.assertFalse(any("2026/11" in str(x.get("期間起") or "") for x in inc_summaries))

    # ---------- 4) claim 版本／租約／取消／統計原子增量／重試歷史 ----------
    def test_4_claim_lease_version_cancel_atomic_stats_and_attempt_history(self):
        bid = self._new_batch(4, False, "claims")
        ids, res = self._register(bid, [
            {"relative_path": "p/a.xlsx", "file_name": "a.xlsx", "file_size": 10, "file_mtime_ms": 1, "status": "success"},
            {"relative_path": "p/b.xlsx", "file_name": "b.xlsx", "file_size": 10, "file_mtime_ms": 2, "status": "duplicate"},
            {"relative_path": "p/c.xlsx", "file_name": "c.xlsx", "file_size": 10, "file_mtime_ms": 3, "status": "running"},
            {"relative_path": "p/d.xlsx", "file_name": "d.xlsx", "file_size": 10, "file_mtime_ms": 4, "status": "failed", "stage": "scanning", "error_message": "空檔"},
        ])
        # 用戶端不能自行宣告成功／重複／執行中，只允許 pending 或伺服器掃描失敗
        self.assertEqual(res["batch"]["pending_count"], 3)
        self.assertEqual(res["batch"]["failed_count"], 1)
        det = DB.get_upload_batch_detail(self.ledger, bid, limit=10)
        st_by_rel = {x["relative_path"]: x for x in det["items"]}
        self.assertEqual(st_by_rel["p/a.xlsx"]["status"], "pending")
        self.assertEqual(st_by_rel["p/b.xlsx"]["status"], "pending")
        self.assertEqual(st_by_rel["p/c.xlsx"]["status"], "pending")
        self.assertEqual(st_by_rel["p/d.xlsx"]["status"], "failed")
        self.assertEqual(st_by_rel["p/d.xlsx"]["stage"], "scanning")

        iid = ids["p/a.xlsx"]
        c1 = DB.claim_upload_batch_item(self.ledger, bid, iid, server_run_id="run_1")
        self.assertTrue(c1["claimed"])
        v1 = c1["item"]["claim_version"]
        self.assertEqual(c1["item"]["status"], "running")
        # 未到期且同 run：第二次 claim 必須 already_running
        c2 = DB.claim_upload_batch_item(self.ledger, bid, iid, server_run_id="run_1")
        self.assertFalse(c2["claimed"])
        self.assertTrue(c2["already_running"])
        self.assertTrue(DB.renew_upload_item_lease(self.ledger, bid, iid, v1))
        # 模擬租約到期（工作消失）→ 換 run 可接管、claim_version 遞增
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE t_upload_batch_item SET lease_expires_at = now() - interval '1 second' WHERE item_id = %s", (iid,))
            conn.commit()
        c3 = DB.claim_upload_batch_item(self.ledger, bid, iid, server_run_id="run_2")
        self.assertTrue(c3["claimed"])
        v2 = c3["item"]["claim_version"]
        self.assertGreater(v2, v1)
        # 舊版本工作送結果必須被拒（StaleClaimError），不得覆寫新狀態
        with self.assertRaises(DB.StaleClaimError):
            DB.mark_upload_batch_item_result(self.ledger, bid, iid, status="success", claim_version=v1)
        # 先失敗再成功：保留 last_error / last_error_at 與 append-only attempt_history
        f1 = DB.mark_upload_batch_item_result(
            self.ledger, bid, iid, status="failed", stage="parsing",
            error_message="ERR_ITEM_FAILED｜a.xlsx｜解析失敗", claim_version=v2,
        )
        self.assertTrue(f1["item"]["last_error"])
        self.assertTrue(f1["item"]["last_error_at"])
        c4 = DB.claim_upload_batch_item(self.ledger, bid, iid, server_run_id="run_2", is_retry=True)
        v3 = c4["item"]["claim_version"]
        ok1 = DB.mark_upload_batch_item_result(
            self.ledger, bid, iid, status="success", stage="done", error_message="", claim_version=v3,
        )
        it = ok1["item"]
        self.assertEqual(it["status"], "success")
        self.assertEqual(it["error_message"], "")
        self.assertIn("解析失敗", it["last_error"])
        self.assertTrue(it["last_error_at"])
        hist = it["attempt_history"]
        self.assertGreaterEqual(len(hist), 2)
        self.assertTrue(any(h.get("status") == "failed" and "解析失敗" in h.get("error", "") for h in hist))
        self.assertTrue(any(h.get("status") == "success" for h in hist))

        # 併發原子增量統計：8 個不同明細同時 claim + mark success，表頭統計不得丟更新
        cb = self._new_batch(8, True, "stats")
        items = [{"relative_path": f"s/{i}.xlsx", "file_name": f"{i}.xlsx", "file_size": 1, "file_mtime_ms": i + 1} for i in range(8)]
        cids, _ = self._register(cb, items)
        barrier = threading.Barrier(8)
        errs = []

        def w_stat(i):
            try:
                barrier.wait()
                cl = DB.claim_upload_batch_item(self.ledger, cb, cids[f"s/{i}.xlsx"], server_run_id="run_s")
                DB.mark_upload_batch_item_result(self.ledger, cb, cids[f"s/{i}.xlsx"], status="success", claim_version=cl["item"]["claim_version"])
            except Exception as exc:
                errs.append(repr(exc))

        ts = [threading.Thread(target=w_stat, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=30)
        self.assertEqual(errs, [])
        fin = DB.finalize_upload_batch(self.ledger, cb)
        self.assertEqual((fin["status"], fin["success_count"], fin["pending_count"], fin["running_count"]), ("completed", 8, 0, 0))

        # 取消：只把 pending 轉 interrupted，不覆寫在途 running；在途工作收斂後狀態不可卡 running
        xb = self._new_batch(3, False, "cancel")
        xids, _ = self._register(xb, [
            {"relative_path": "c/1.xlsx", "file_name": "1.xlsx", "file_size": 1, "file_mtime_ms": 1},
            {"relative_path": "c/2.xlsx", "file_name": "2.xlsx", "file_size": 1, "file_mtime_ms": 2},
            {"relative_path": "c/3.xlsx", "file_name": "3.xlsx", "file_size": 1, "file_mtime_ms": 3},
        ])
        DB.seal_upload_batch_manifest(self.ledger, xb, expected_total=3)
        run_claim = DB.claim_upload_batch_item(self.ledger, xb, xids["c/1.xlsx"], server_run_id=UB.SERVER_RUN_ID)
        can = DB.finalize_upload_batch(self.ledger, xb, mark_cancelled=True)
        self.assertEqual(can["status"], "running")
        det_c = {x["relative_path"]: x for x in DB.get_upload_batch_detail(self.ledger, xb, limit=10)["items"]}
        self.assertEqual(det_c["c/1.xlsx"]["status"], "running")
        self.assertEqual(det_c["c/2.xlsx"]["status"], "interrupted")
        self.assertEqual(det_c["c/3.xlsx"]["status"], "interrupted")
        DB.mark_upload_batch_item_result(
            self.ledger, xb, xids["c/1.xlsx"], status="success",
            claim_version=run_claim["item"]["claim_version"],
        )
        det_c2 = DB.get_upload_batch_detail(self.ledger, xb, limit=10)
        self.assertEqual(det_c2["batch"]["status"], "cancelled")
        self.assertEqual(det_c2["batch"]["running_count"], 0)
        # 已取消批次：非重試 claim 不再搶佔待處理項目
        c_after = DB.claim_upload_batch_item(self.ledger, xb, xids["c/2.xlsx"], server_run_id=UB.SERVER_RUN_ID)
        self.assertFalse(c_after["claimed"])
        self.assertTrue(c_after.get("cancelled"))

        # 舊 run 殘留 running：尚有有效未過期租約時不得遭 stale 誤殺；租約到期後經 recover 回收（保留原因）
        rb = self._new_batch(1, True, "recover")
        rids, _ = self._register(rb, [{"relative_path": "r/1.xlsx", "file_name": "1.xlsx", "file_size": 1, "file_mtime_ms": 1}])
        DB.claim_upload_batch_item(self.ledger, rb, rids["r/1.xlsx"], server_run_id="run_old_stale")
        rec_n = DB.recover_stale_upload_batches(self.ledger, "run_new_fresh")
        self.assertGreaterEqual(rec_n, 1)
        # 尚有有效租約之 rb 不被誤中斷，而僅剩 pending 的舊 bid 仍被安全回收
        rdet_live = DB.get_upload_batch_detail(self.ledger, rb, limit=5)
        self.assertEqual(rdet_live["batch"]["status"], "running")
        self.assertEqual(rdet_live["items"][0]["status"], "running")
        det_old = DB.get_upload_batch_detail(self.ledger, bid, limit=10)
        self.assertEqual(det_old["batch"]["status"], "interrupted")
        # 租約到期後，recover 正確將 rb 回收為 interrupted 並保留原因
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE t_upload_batch_item SET lease_expires_at = now() - interval '1 second' WHERE item_id = %s",
                    (rids["r/1.xlsx"],),
                )
            conn.commit()
        rec_n2 = DB.recover_stale_upload_batches(self.ledger, "run_new_fresh")
        self.assertGreaterEqual(rec_n2, 1)
        rdet = DB.get_upload_batch_detail(self.ledger, rb, limit=5)
        self.assertEqual(rdet["batch"]["status"], "interrupted")
        self.assertEqual(rdet["items"][0]["status"], "interrupted")
        self.assertTrue(rdet["items"][0]["last_error"])

    # ---------- 5) 附件：同名不同路徑不覆寫、提交結果不明不誤刪、回滾清理、重試補件 ----------
    def test_5_attachment_exclusive_commit_unknown_rollback_and_readability_repair(self):
        self._seed_master()
        # 兩個不同期間、同帳號同月、同檔名 c.xlsx 併發 → 2 份獨立原件，互不覆寫
        raw1 = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/05", 2, name="c.xlsx")
        raw2 = self._wallet_bytes("shop_alpha", "2026/12/06", "2026/12/10", 3, name="c.xlsx")
        b1, b2 = self._new_batch(1, True, "att1"), self._new_batch(1, True, "att2")
        i1, _ = self._register_file(b1, "dir1/c.xlsx", raw1, name="c.xlsx", mtime=100)
        i2, _ = self._register_file(b2, "dir2/c.xlsx", raw2, name="c.xlsx", mtime=101)
        barrier = threading.Barrier(2)
        out = []

        def wk(bid, iid, raw):
            barrier.wait()
            out.append(UB.process_upload_item(self.ledger, bid, iid, raw_bytes=raw))

        ts = [threading.Thread(target=wk, args=(b1, i1, raw1)), threading.Thread(target=wk, args=(b2, i2, raw2))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=30)
        self.assertEqual([x.get("status") for x in out], ["success", "success"])
        reports = DB.find_wallet_reports_by_accts(self.ledger, ["shop_alpha"])
        self.assertEqual(len(reports), 2)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT token, storage_path, sha256 FROM attachments WHERE ledger_code = %s", (self.ledger,))
                atts = cur.fetchall()
        self.assertEqual(len(atts), 2)
        self.assertEqual(len({a["storage_path"] for a in atts}), 2)

        # 提交回應遺失（實際 commit 成功後才拋連線例外）：不得刪原件或降 failed
        raw3 = self._wallet_bytes("shop_beta", "2026/12/01", "2026/12/10", 3)
        b3 = self._new_batch(1, True, "commit-unknown")
        i3, _ = self._register_file(b3, "x/unknown.xlsx", raw3)
        boom = _CommitBoomPool(self.pool, skip_commits=1)
        with mock.patch.object(DB, "get_pool", return_value=boom):
            r3 = UB.process_upload_item(self.ledger, b3, i3, raw_bytes=raw3)
        self.assertEqual(r3["status"], "success")
        rep_beta = DB.find_wallet_reports_by_accts(self.ledger, ["shop_beta"])
        self.assertEqual(len(rep_beta), 1)
        rid_beta = rep_beta[0]["record_id"]
        self.assertTrue(DB.verify_record_attachment_readable(self.ledger, "Transaction Report", rid_beta, "來源檔案"))
        det3 = DB.get_upload_batch_detail(self.ledger, b3, limit=5)
        self.assertEqual(det3["items"][0]["status"], "success")
        att_files_after_unknown = [p for p in (self.storage_dir / "attachments").rglob("*") if p.is_file()]
        self.assertGreaterEqual(len(att_files_after_unknown), 1)

        # 提交前例外（明確回滾）：業務列、附件列、實體檔全數回滾/清理
        raw4 = self._wallet_bytes("shop_beta", "2026/12/11", "2026/12/20", 2)
        b4 = self._new_batch(1, True, "rollback")
        i4, _ = self._register_file(b4, "x/rollback.xlsx", raw4)
        cl = DB.claim_upload_batch_item(self.ledger, b4, i4, server_run_id=UB.SERVER_RUN_ID)
        files_before = {str(p) for p in (self.storage_dir / "attachments").rglob("*") if p.is_file()}
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM attachments WHERE ledger_code = %s", (self.ledger,))
                att_n_before = cur.fetchone()["c"]

        def bad_work(tx):
            rid = tx.create("Transaction Report", [{
                "賣家帳號": "shop_beta", "開始日期": "2026/12/11", "結束日期": "2026/12/20",
                "進帳總計": 0, "支出總計": -200, "進帳筆數": 0, "支出筆數": 2,
                "批次": "第一批", "結算年月KEY": "202612", "報表識別號": "WLT-ROLLBACK",
            }], run_hooks=True, audit=True)[0]
            # 直接以暫存檔附加後立即拋錯，驗證整筆交易與孤兒附件回滾
            tmpf = Path(self.tmpdir.name) / "tmp_att.xlsx"
            tmpf.write_bytes(raw4)
            tx.attach("Transaction Report", rid, "來源檔案", str(tmpf), filename="rollback.xlsx")
            raise ValueError("inject failure after attach")

        with self.assertRaises(ValueError):
            DB.run_upload_item_transaction(self.ledger, b4, i4, bad_work, claim_version=cl["item"]["claim_version"])
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM attachments WHERE ledger_code = %s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], att_n_before)
                cur.execute("SELECT COUNT(*) AS c FROM t_wallet_report WHERE ledger_code = %s AND fields->>'報表識別號' = 'WLT-ROLLBACK'", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 0)
        files_after = {str(p) for p in (self.storage_dir / "attachments").rglob("*") if p.is_file()}
        self.assertEqual(files_after, files_before)

        # 既有附件被移走／刪除後重傳：必須偵測不可讀、重新補件，不得只回 duplicate 而讓原件永久缺失
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT token, storage_path FROM attachments WHERE ledger_code = %s AND table_name = 'Transaction Report' AND record_id = %s LIMIT 1",
                    (self.ledger, rid_beta),
                )
                row_beta = cur.fetchone()
        fp_beta = self.storage_dir / row_beta["storage_path"]
        moved_to = Path(self.tmpdir.name) / "moved_original.xlsx"
        shutil.move(str(fp_beta), str(moved_to))
        b5 = self._new_batch(1, True, "repair")
        i5, _ = self._register_file(b5, "y/unknown_copy.xlsx", raw3)
        r5 = UB.process_upload_item(self.ledger, b5, i5, raw_bytes=raw3)
        self.assertIn(r5["status"], ("duplicate", "success"))
        self.assertTrue(DB.verify_record_attachment_readable(self.ledger, "Transaction Report", rid_beta, "來源檔案"))
        self.assertTrue(any(p.is_file() for p in (self.storage_dir / "attachments").rglob("*")))

    # ---------- 6) 漏報防呆、待核對、重綁分頁/差異、本機分段隔離與匯出 ----------
    def test_6_validation_review_mix_rebind_paging_local_segment_and_export(self):
        self._seed_master()
        # 6-1 進帳 Income 表頭錯誤：寫入前攔截，不得留下 Summary/Fee/Adj
        ip = Path(self.tmpdir.name) / "inc_bad_header.xlsx"
        _make_income_xlsx(ip, acct="shop_alpha", start="2026/12/01", end="2026/12/31", n_rows=2)
        wb = openpyxl.load_workbook(ip)
        wb["Income"].cell(6, 2, "錯誤欄名")
        wb.save(ip)
        wb.close()
        raw_bad = ip.read_bytes()
        b = self._new_batch(1, True, "bad-income")
        iid, _ = self._register_file(b, "z/inc_bad.xlsx", raw_bad, kind="income")
        r = UB.process_upload_item(self.ledger, b, iid, raw_bytes=raw_bad)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["stage"], "parsing")
        self.assertIn("解析錯誤", r["error"])
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                for tbl in ("t_income_summary", "t_income", "t_service_fee", "t_adjustment", "t_adjustment_detail"):
                    cur.execute(f"SELECT COUNT(*) AS c FROM {tbl} WHERE ledger_code = %s", (self.ledger,))
                    self.assertEqual(cur.fetchone()["c"], 0, tbl)

        # 6-2 錢包混用（先分批 12/1-10 再整月 12/1-31）→ 整月列待核對且不寫入
        raw_part = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/10", 2)
        bp = self._new_batch(1, True, "w-part")
        ipart, _ = self._register_file(bp, "m/part.xlsx", raw_part)
        self.assertEqual(UB.process_upload_item(self.ledger, bp, ipart, raw_bytes=raw_part)["status"], "success")
        raw_full = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/31", 2)
        bf = self._new_batch(1, True, "w-full")
        ifull, _ = self._register_file(bf, "m/full.xlsx", raw_full)
        rfull = UB.process_upload_item(self.ledger, bf, ifull, raw_bytes=raw_full)
        self.assertEqual(rfull["status"], "needs_review")
        self.assertEqual((rfull["item"]["review_data"] or {}).get("reason"), "mix_conflict")
        self.assertEqual(len(DB.find_wallet_reports_by_accts(self.ledger, ["shop_alpha"])), 1)
        finf = DB.finalize_upload_batch(self.ledger, bf)
        self.assertEqual(finf["status"], "completed_with_warnings")
        self.assertEqual(finf["review_count"], 1)

        # 6-3 對帳單檢核 FAIL → needs_review（非 success），重傳仍 needs_review 且不重複寫入
        bad_fields, stl_details = _good_settlement()
        bad_fields = dict(bad_fields)
        bad_fields["合計總金額"] = 105  # 與 104 不符 → 檢核1 FAIL
        bs = self._new_batch(1, True, "stl-bad")
        is1, _ = self._register_file(bs, "s/bad.pdf", b"%PDF-1.4 fake stl", kind="settlement")
        with mock.patch.object(UB, "_parse_settlement_pdf_single", return_value=(bad_fields, stl_details, [], "coord")):
            rs1 = UB.process_upload_item(self.ledger, bs, is1, raw_bytes=b"%PDF-1.4 fake stl")
        self.assertEqual(rs1["status"], "needs_review")
        rev = rs1["item"]["review_data"] or {}
        self.assertIn("檢核1_合計", rev.get("failed_checks") or [])
        # 再上傳同檔（新批次）→ 因既有檢核待確認，仍標待核對而不是 success/duplicate 假成功
        bs2 = self._new_batch(1, True, "stl-bad-2")
        is2, _ = self._register_file(bs2, "s/bad.pdf", b"%PDF-1.4 fake stl", kind="settlement")
        with mock.patch.object(UB, "_parse_settlement_pdf_single", return_value=(bad_fields, stl_details, [], "coord")):
            rs2 = UB.process_upload_item(self.ledger, bs2, is2, raw_bytes=b"%PDF-1.4 fake stl")
        self.assertEqual(rs2["status"], "needs_review")
        self.assertEqual(len(DB.find_settlements_by_serials(self.ledger, ["10013"])), 1)

        # 6-4 稅單缺必要欄位 → 格式驗證失敗不寫入；同號不同內容 → needs_review + 差異持久化
        bad_tax = _good_tax()
        bad_tax.pop("提裝貨單號")
        bad_tax.pop("快遞業者")
        bt = self._new_batch(1, True, "tax-invalid")
        it1, _ = self._register_file(bt, "t/AXI12345678901.pdf", b"%PDF-1.4 fake tax", kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(bad_tax, "coord")):
            rt_bad = UB.process_upload_item(self.ledger, bt, it1, raw_bytes=b"%PDF-1.4 fake tax")
        self.assertEqual(rt_bad["status"], "failed")
        self.assertIn("格式驗證未通過", rt_bad["error"])
        bt2 = self._new_batch(1, True, "tax-valid")
        it2, _ = self._register_file(bt2, "t/AXI12345678901.pdf", b"%PDF-1.4 fake tax", kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(_good_tax(), "coord")):
            rt_ok = UB.process_upload_item(self.ledger, bt2, it2, raw_bytes=b"%PDF-1.4 fake tax")
        self.assertEqual(rt_ok["status"], "success")
        diff_tax = _good_tax()
        diff_tax["進口稅"] = 99
        diff_tax["稅費合計"] = 149
        bt3 = self._new_batch(1, True, "tax-diff")
        it3, _ = self._register_file(bt3, "t/AXI12345678902.pdf", b"%PDF-1.4 fake tax", kind="tax")
        # 用不同檔名仍解析出同稅單號 AXI12345678901（同號不同內容）
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(diff_tax, "coord")):
            rt_diff = UB.process_upload_item(self.ledger, bt3, it3, raw_bytes=b"%PDF-1.4 fake tax")
        self.assertEqual(rt_diff["status"], "needs_review")
        rd = rt_diff["item"]["review_data"] or {}
        self.assertEqual(rd.get("reason"), "content_diff")
        self.assertIn("進口稅", {x["field"] for x in rd.get("differences") or []})
        det_rev = DB.get_upload_batch_detail(self.ledger, bt3, status="needs_review")
        self.assertEqual(det_rev["total"], 1)

        # 6-5 重新核對：分頁候選、缺漏尾段補註冊、差異確認、精確匹配優先
        rb = self._new_batch(4, False, "rebind-paged")
        reg = DB.register_upload_batch_items(self.ledger, rb, [
            {"relative_path": f"old/{i}/f{i}.pdf", "file_name": f"f{i}.pdf", "file_size": 100 + i, "file_mtime_ms": 1000 + i, "status": "failed", "error_message": "舊錯"}
            for i in range(3)
        ], server_run_id=UB.SERVER_RUN_ID)["registered"]
        old_by_rel = {x["relative_path"]: x["item_id"] for x in reg}
        opened = UB.create_rebind_browser_session(self.ledger, rb)
        rid = opened["rebind_id"]
        cands = [
            {"relative_path": "old/0/f0.pdf", "file_name": "f0.pdf", "file_size": 100, "file_mtime_ms": 1000},
            {"relative_path": "old/1/f1.pdf", "file_name": "f1.pdf", "file_size": 101, "file_mtime_ms": 1001},
            {"relative_path": "old/2/f2.pdf", "file_name": "f2.pdf", "file_size": 102, "file_mtime_ms": 1002},
            {"relative_path": "old/3/f3.pdf", "file_name": "f3.pdf", "file_size": 103, "file_mtime_ms": 1003, "file_sha256": "a" * 64},
        ]
        UB.append_rebind_browser_candidates(rid, rb, cands[:2], complete=False)
        UB.append_rebind_browser_candidates(rid, rb, cands[2:], complete=True)
        m1 = UB.match_rebind_browser_session(self.ledger, rb, rid)
        # 新候選僅列出供確認，不再按候選順序自動補列或封存
        self.assertEqual(m1["matched_count"], 3)
        self.assertEqual(m1["unregistered_count"], 1)
        self.assertEqual([x["relative_path"] for x in m1["unregistered_candidates"]], ["old/3/f3.pdf"])
        self.assertTrue(m1["requires_confirmation"])
        st = DB.get_upload_batch_internal(self.ledger, rb)
        self.assertFalse(st["manifest_sealed"])
        self.assertEqual(st["total_files"], 3)
        conf1 = UB.register_rebind_missing(self.ledger, rb, m1["rebind_id"], ["old/3/f3.pdf"])
        self.assertEqual(len(conf1["registered"]), 1)
        st2 = DB.get_upload_batch_internal(self.ledger, rb)
        self.assertTrue(st2["manifest_sealed"])
        self.assertEqual(st2["total_files"], 4)

        # 同名同大小但 mtime 不同 → 不算符合、要列出差異並需確認
        rb2 = self._new_batch(1, True, "rebind-diff")
        r2ids, _ = self._register(rb2, [{"relative_path": "abc/bad.pdf", "file_name": "bad.pdf", "file_size": 100, "file_mtime_ms": 111, "file_fingerprint": "100:111", "status": "failed", "error_message": "舊錯"}])
        m2 = UB.match_rebound_candidates(self.ledger, rb2, [
            {"relative_path": "other/bad.pdf", "file_name": "bad.pdf", "file_size": 100, "file_mtime_ms": 222, "file_fingerprint": "100:222"},
            {"relative_path": "abc/bad.pdf", "file_name": "bad.pdf", "file_size": 100, "file_mtime_ms": 222, "file_fingerprint": "100:222"},
        ])
        # 精確路徑優先：abc/bad.pdf 綁到精確候選（即使 mtime 不同也標差異），other/bad.pdf 不被誤綁
        self.assertEqual(m2["matched_count"], 1)
        self.assertEqual(m2["matched_items"][0]["candidate_relative_path"], "abc/bad.pdf")
        self.assertFalse(m2["matched_items"][0]["fingerprint_match"])
        self.assertEqual(m2["changed_fingerprint_count"], 1)
        self.assertTrue(m2["requires_confirmation"])
        self.assertEqual(m2["ignored_count"], 1)
        self.assertEqual(m2["missing_count"], 0)

        # 6-6 本機重新選取＋分段重試：缺漏保留原錯、變更需確認、單檔讀取失敗隔離不拖垮整段
        rebind_root = Path(self.tmpdir.name) / "rebind_local"
        rebind_root.mkdir()
        w_ok = rebind_root / "ok.xlsx"
        w_chg = rebind_root / "chg.xlsx"
        w_late = rebind_root / "late.xlsx"
        w_ok.write_bytes(self._wallet_bytes("shop_alpha", "2026/12/16", "2026/12/20", 2))
        w_chg.write_bytes(self._wallet_bytes("shop_beta", "2026/12/01", "2026/12/05", 2))
        w_late.write_bytes(self._wallet_bytes("shop_alpha", "2026/12/11", "2026/12/15", 2))
        b_loc = self._new_batch(4, True, "local-rebind")
        lreg = DB.register_upload_batch_items(self.ledger, b_loc, [
            {"relative_path": "rebind_local/ok.xlsx", "file_name": "ok.xlsx", "file_size": w_ok.stat().st_size, "file_mtime_ms": int(w_ok.stat().st_mtime * 1000), "status": "failed", "error_message": "原本 ok 錯誤"},
            {"relative_path": "rebind_local/chg.xlsx", "file_name": "chg.xlsx", "file_size": w_chg.stat().st_size, "file_mtime_ms": int(w_chg.stat().st_mtime * 1000), "status": "failed", "error_message": "原本 chg 錯誤"},
            {"relative_path": "rebind_local/late.xlsx", "file_name": "late.xlsx", "file_size": w_late.stat().st_size, "file_mtime_ms": int(w_late.stat().st_mtime * 1000), "status": "failed", "error_message": "原本 late 錯誤"},
            {"relative_path": "rebind_local/missing.pdf", "file_name": "missing.pdf", "file_size": 10, "file_mtime_ms": 1, "status": "failed", "error_message": "保留缺漏錯誤"},
        ], server_run_id=UB.SERVER_RUN_ID)["registered"]
        # 重新選取前 chg.xlsx 內容已被改動（大小不同）→ 核對須標差異；late.xlsx 於選取後才改動 → 讀檔 TOCTOU 隔離
        w_chg.write_bytes(self._wallet_bytes("shop_beta", "2026/12/01", "2026/12/05", 4))
        sess = UB.FOLDER_SESSIONS.create_session(str(rebind_root))
        sid_loc = sess["session_id"]
        try:
            w_late.write_bytes(self._wallet_bytes("shop_alpha", "2026/12/11", "2026/12/15", 4))
            mloc = UB.match_rebound_local_session(self.ledger, b_loc, sid_loc)
            confirm_tokens = {c["item_id"]: c["confirm_token"] for c in (mloc.get("changed_items") or []) if c.get("confirm_token")}
            self.assertEqual(mloc["matched_count"], 3)
            self.assertEqual(mloc["missing_count"], 1)
            self.assertGreaterEqual(mloc["changed_fingerprint_count"], 1)
            chg_m = next(x for x in mloc["matched_items"] if x["relative_path"] == "rebind_local/chg.xlsx")
            self.assertFalse(chg_m["fingerprint_match"])
            self.assertTrue(mloc["requires_confirmation"])
            # 未確認 → 拒絕整段（避免未確認變更）
            with self.assertRaises(ValueError):
                UB.process_local_batch_segment(
                    self.ledger, b_loc, sid_loc, segment_size=5,
                    statuses=("failed", "interrupted", "pending"), is_retry=True,
                    rebind_id=mloc["rebind_id"], allow_changed=False,
                )
            # 確認後：ok 與已變更但穩定的 chg 成功；選取後才改動的 late 單檔 failed，不影響其他檔
            after_seq = 0
            has_more = True
            loops = 0
            while has_more:
                loops += 1
                self.assertLessEqual(loops, 5)
                sr = UB.process_local_batch_segment(
                    self.ledger, b_loc, sid_loc, segment_size=5,
                    statuses=("failed", "interrupted", "pending"), is_retry=True,
                    rebind_id=mloc["rebind_id"], allow_changed=True,
                    confirm_tokens=confirm_tokens, after_seq=after_seq,
                )
                self.assertEqual(UB.FOLDER_SESSIONS.active_lease_key_count(), 0)
                has_more = sr["has_more"]
                after_seq = sr["next_after_seq"]
            det_l = {x["relative_path"]: x for x in DB.get_upload_batch_detail(self.ledger, b_loc, limit=10)["items"]}
            self.assertEqual(det_l["rebind_local/ok.xlsx"]["status"], "success")
            self.assertEqual(det_l["rebind_local/chg.xlsx"]["status"], "success")
            self.assertEqual(det_l["rebind_local/late.xlsx"]["status"], "failed")
            self.assertTrue(det_l["rebind_local/late.xlsx"]["error_message"])
            self.assertEqual(det_l["rebind_local/late.xlsx"]["stage"], "scanning")
            # 缺漏檔不重跑也不覆寫原本錯誤
            self.assertEqual(det_l["rebind_local/missing.pdf"]["error_message"], "保留缺漏錯誤")
            self.assertEqual(det_l["rebind_local/missing.pdf"]["retry_count"], 0)
        finally:
            UB.FOLDER_SESSIONS.close_session(sid_loc)

        # 6-7 匯出失敗清單：資料庫分頁 + write_only + 公式注入防護
        be = self._new_batch(1200, True, "export")
        chunk_items = [
            {"relative_path": ("=SUM(1,1)" if i == 0 else f"exp/{i:05d}.pdf"), "file_name": "bad.pdf",
             "file_size": 10, "file_mtime_ms": i, "status": "failed", "stage": "scanning",
             "error_message": "+cmd|' /C calc'!A0 C:\\\\Users\\\\alice\\\\secret password=abc12345"}
            for i in range(1200)
        ]
        for off in range(0, len(chunk_items), 400):
            DB.register_upload_batch_items(self.ledger, be, chunk_items[off:off + 400], server_run_id=UB.SERVER_RUN_ID)
        path, fname, cnt = UB.export_failed_items_xlsx(self.ledger, be)
        try:
            self.assertEqual(cnt, 1200)
            self.assertTrue(fname.endswith(".xlsx"))
            wb = openpyxl.load_workbook(path, read_only=True)
            try:
                ws = wb.active
                rows = list(ws.iter_rows(values_only=True))
            finally:
                wb.close()
            self.assertEqual(len(rows), 1201)
            self.assertEqual(rows[1][0], "'=SUM(1,1)")
            self.assertTrue(str(rows[1][5]).startswith("'"))
            self.assertNotIn("alice", str(rows[1][5]))
            self.assertNotIn("abc12345", str(rows[1][5]))
        finally:
            os.unlink(path)

    # ---------- 7) HTTP 端到端：無效檔逐檔隔離、錯誤階段/脫敏、串流匯出清理、重綁 API、未封存禁 completed ----------
    def test_7_http_segment_invalid_isolated_sanitized_stage_and_export_stream_cleanup(self):
        self._seed_master()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), SRV.H)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        def call(method, path, body=None):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            headers = {"Content-Type": "application/json"} if data is not None else {}
            req = Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
            try:
                with urlopen(req, timeout=20) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            st, created = call("POST", "/api/upload-batches/create", {
                "source_mode": "drag_drop", "source_label": "HTTP混合", "expected_total": 4,
            })
            self.assertEqual(st, 200)
            bid = created["batch"]["batch_id"]
            wraw = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/10", 2)
            # 同時送出有效檔、目錄穿越型無效路徑、含公式字元路徑：不可整段 400 吃掉有效檔
            st, reg = call("POST", "/api/upload-batches/register-segment", {
                "batch_id": bid,
                "items": [
                    {"relative_path": "root/w.xlsx", "file_name": "w.xlsx", "file_size": len(wraw), "file_mtime_ms": 1000, "file_fingerprint": f"{len(wraw)}:1000", "report_kind": "wallet"},
                    {"relative_path": "root/dir..2026/two.pdf", "file_name": "two.pdf", "file_size": 12, "file_mtime_ms": 1001},
                    {"relative_path": "=SUM(1,1)|bad.pdf", "file_name": "bad.pdf", "file_size": 13, "file_mtime_ms": 1002},
                ],
            })
            self.assertEqual(st, 200)
            self.assertEqual(reg["inserted_count"], 3)
            self.assertEqual(reg["batch"]["failed_count"], 2)
            self.assertEqual(reg["batch"]["pending_count"], 1)
            by_rel = {x["relative_path"]: x for x in reg["registered"]}
            w_id = next(x["item_id"] for x in reg["registered"] if x["relative_path"] == "root/w.xlsx")

            st, r_w = call("POST", "/api/upload-batches/process-item", {
                "batch_id": bid, "item_id": w_id,
                "data": base64.b64encode(wraw).decode("ascii"),
            })
            self.assertEqual(st, 200)
            self.assertEqual(r_w["status"], "success")

            # 解析例外含雙反斜線 Windows 路徑與密碼：錯誤階段 must parsing、不可洩漏路徑/密碼
            st, reg2 = call("POST", "/api/upload-batches/register-segment", {
                "batch_id": bid,
                "items": [{"relative_path": "root/err.pdf", "file_name": "err.pdf", "file_size": 12, "file_mtime_ms": 1003, "report_kind": "settlement"}],
            })
            self.assertEqual(st, 200)
            err_id = reg2["registered"][0]["item_id"]
            with mock.patch.object(
                UB, "_parse_settlement_pdf_single",
                side_effect=RuntimeError(
                    "Traceback (most recent call last):\n"
                    '  File "C:\\\\Users\\\\alice\\\\private\\\\app.py", line 12\n'
                    "RuntimeError: PyMuPDF 開啟 C:\\\\Users\\\\alice\\\\AppData\\\\Local\\\\Temp\\\\upitem_zz9\\\\err.pdf 失敗 password=secret777"
                ),
            ):
                st, r_err = call("POST", "/api/upload-batches/process-item", {
                    "batch_id": bid, "item_id": err_id,
                    "data": base64.b64encode(b"%PDF-1.4 bad").decode("ascii"),
                })
            self.assertEqual(st, 200)
            self.assertEqual(r_err["status"], "failed")
            self.assertEqual(r_err["stage"], "parsing")
            self.assertTrue(str(r_err["error"]).startswith("ERR_ITEM_FAILED｜err.pdf｜"))
            for leak in ("alice", "secret777", "Traceback", "C:\\\\", "C:\\"):
                self.assertNotIn(leak, r_err["error"])

            # 無效路徑項目已持久化為掃描失敗（安全顯示名，無 .. 與公式前導）
            st, det = call("GET", f"/api/upload-batches/detail?batch_id={bid}&status=failed&limit=20")
            self.assertEqual(st, 200)
            self.assertEqual(det["total"], 3)
            for it in det["items"]:
                self.assertNotIn("..", it["relative_path"])
                if it["stage"] == "scanning":
                    self.assertTrue(str(it["error_message"]).startswith("ERR_SCAN_FAILED｜"))
                if it["relative_path"] == "root/err.pdf":
                    self.assertEqual(it["stage"], "parsing")
                    self.assertTrue(str(it["error_message"]).startswith("ERR_ITEM_FAILED｜err.pdf｜"))

            # 未封存／補齊前 finalize 不得 completed（缺 1 檔 expected 3 vs registered 4? 這裡 expected 3、已 4 筆含失敗）
            st, fin = call("POST", "/api/upload-batches/finalize", {"batch_id": bid})
            self.assertEqual(st, 200)
            self.assertNotEqual(fin["batch"]["status"], "completed")

            # 匯出失敗清單（串流）且暫存檔清除
            req = Request(f"http://127.0.0.1:{port}/api/upload-batches/export-failed?batch_id={bid}")
            with urlopen(req, timeout=20) as resp:
                self.assertEqual(resp.status, 200)
                xbytes = resp.read()
            wb = openpyxl.load_workbook(io.BytesIO(xbytes), read_only=True)
            try:
                rows = list(wb.active.iter_rows(values_only=True))
            finally:
                wb.close()
            self.assertGreaterEqual(len(rows), 4)
            self.assertEqual(list(self.upload_dir.glob("upexp_*")), [])

            # 重綁 API（分頁候選）：未封存批次補註冊缺漏尾段後封存
            st, created2 = call("POST", "/api/upload-batches/create", {
                "source_mode": "remote_http", "source_label": "HTTP重綁", "expected_total": 2,
            })
            bid2 = created2["batch"]["batch_id"]
            st, reg_b = call("POST", "/api/upload-batches/register-segment", {
                "batch_id": bid2,
                "items": [{"relative_path": "new/a.xlsx", "file_name": "a.xlsx", "file_size": 10, "file_mtime_ms": 1}],
            })
            self.assertEqual(st, 200)
            st, op = call("POST", "/api/upload-batches/rebind-open", {"batch_id": bid2})
            self.assertEqual(st, 200)
            rbid = op["rebind_id"]
            p1 = [{"relative_path": "new/a.xlsx", "file_name": "a.xlsx", "file_size": 10, "file_mtime_ms": 1, "file_sha256": "a" * 64}]
            p2 = [{"relative_path": "new/b.xlsx", "file_name": "b.xlsx", "file_size": 11, "file_mtime_ms": 2, "file_sha256": "b" * 64}]
            st, a1 = call("POST", "/api/upload-batches/rebind-candidates", {"rebind_id": rbid, "batch_id": bid2, "candidates": p1, "complete": False})
            self.assertEqual(st, 200)
            st, a2 = call("POST", "/api/upload-batches/rebind-candidates", {"rebind_id": rbid, "batch_id": bid2, "candidates": p2, "complete": True})
            self.assertEqual(st, 200)
            st, mm = call("POST", "/api/upload-batches/rebind-match", {"batch_id": bid2, "rebind_id": rbid})
            self.assertEqual(st, 200)
            self.assertEqual(mm["matched_count"], 1)
            self.assertEqual(mm["unregistered_count"], 1)
            self.assertEqual([x["relative_path"] for x in mm["unregistered_candidates"]], ["new/b.xlsx"])
            st, ib = call("GET", f"/api/upload-batches/detail?batch_id={bid2}")
            self.assertFalse(ib["batch"]["manifest_sealed"])
            self.assertEqual(ib["batch"]["total_files"], 1)
            st, cf = call("POST", "/api/upload-batches/rebind-confirm", {
                "batch_id": bid2, "rebind_id": rbid, "paths": ["new/b.xlsx"],
                "confirmations": {"new/b.xlsx": {"file_sha256": "b" * 64, "file_size": 11, "file_fingerprint": "11:2"}},
            })
            self.assertEqual(st, 200)
            self.assertEqual([x["relative_path"] for x in cf["registered"]], ["new/b.xlsx"])
            st, ib2 = call("GET", f"/api/upload-batches/detail?batch_id={bid2}")
            self.assertTrue(ib2["batch"]["manifest_sealed"])
            self.assertEqual(ib2["batch"]["total_files"], 2)
            st, cl = call("POST", "/api/upload-batches/rebind-close", {"rebind_id": rbid})
            self.assertEqual(st, 200)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=5)

    # ---------- 8) SQL 次數上限／單帳套守衛 O(1)／本機掃描失敗持久化／檢核 FAIL 待核對 ----------
    def test_8_sql_budget_register_and_duplicate_item_local_invalid_persisted_and_wallet_check_fail(self):
        self._seed_master()
        # 8-1 分段註冊 200 筆：多列 INSERT + 一次計數更新，SQL 次數固定不隨筆數線性增加
        b200 = self._new_batch(200, False, "bulk-reg")
        box = {"n": 0, "sql": []}
        with mock.patch.object(DB, "get_pool", return_value=_CountingPool(self.pool, box)):
            items = [{
                "relative_path": f"bulk/{i:04d}/same.pdf", "file_name": "same.pdf",
                "file_size": 100 + i, "file_mtime_ms": i, "report_kind": "settlement",
            } for i in range(200)]
            res = DB.register_upload_batch_items(self.ledger, b200, items, server_run_id=UB.SERVER_RUN_ID)
        self.assertEqual(res["inserted_count"], 200)
        self.assertLessEqual(box["n"], 8, f"200 筆註冊 SQL 次數應為常數級，實際 {box['n']}")
        self.assertFalse(any("SELECT DISTINCT BTRIM" in x for x in box["sql"]), "註冊不得全庫逐表 DISTINCT 掃描")

        # 8-2 重複檔處理：單帳套守衛 O(1)（不再每輪 31 條 DISTINCT），整體 SQL 次數有界
        raw = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/10", 3)
        b1 = self._new_batch(1, True, "dup-first")
        i1, _ = self._register_file(b1, "d1/w.xlsx", raw)
        self.assertEqual(UB.process_upload_item(self.ledger, b1, i1, raw_bytes=raw)["status"], "success")
        b2 = self._new_batch(1, True, "dup-second")
        i2, _ = self._register_file(b2, "d2/w.xlsx", raw)
        box2 = {"n": 0, "sql": []}
        with mock.patch.object(DB, "get_pool", return_value=_CountingPool(self.pool, box2)):
            r2 = UB.process_upload_item(self.ledger, b2, i2, raw_bytes=raw)
        self.assertEqual(r2["status"], "duplicate")
        self.assertLessEqual(box2["n"], 30, f"重複檔單件 SQL 次數過高：{box2['n']}")
        self.assertFalse(any("SELECT DISTINCT BTRIM" in x for x in box2["sql"]), "處理單檔不得反覆全庫掃描帳套")
        self.assertTrue(any("FROM t_single_ledger_guard WHERE id = 1" in x for x in box2["sql"]), "應走單列守衛快速路徑")

        # 8-3 本機資料夾：空 PDF 等掃描失敗永久寫入歷史（不再只存在記憶體略過摘要）
        folder = Path(self.tmpdir.name) / "local_invalid"
        folder.mkdir()
        (folder / "empty.pdf").write_bytes(b"")
        _make_wallet_xlsx(folder / "good.xlsx", acct="shop_beta", start="2026/12/01", end="2026/12/10", n_rows=2)
        sess = UB.FOLDER_SESSIONS.create_session(str(folder))
        sid = sess["session_id"]
        try:
            batch = UB.register_local_session_to_batch(self.ledger, sid, segment_size=50)
            self.assertEqual(batch["expected_total"], 2)
            self.assertEqual(batch["total_files"], 2)
            self.assertEqual(batch["failed_count"], 1)
            self.assertEqual(batch["pending_count"], 1)
            self.assertTrue(batch["manifest_sealed"])
            det = DB.get_upload_batch_detail(self.ledger, batch["batch_id"], status="failed")
            self.assertEqual(det["total"], 1)
            fitem = det["items"][0]
            self.assertEqual(fitem["stage"], "scanning")
            self.assertTrue(fitem["error_message"].startswith("ERR_SCAN_FAILED｜"))
            self.assertIn("空檔", fitem["error_message"])
        finally:
            UB.FOLDER_SESSIONS.close_session(sid)

        # 8-4 錢包報表金額不符 → 交易內讀回「彙總檢核 FAIL」列待核對，不誤報成功
        badw = self._wallet_bytes("shop_beta", "2026/12/11", "2026/12/20", 2)
        tmp_wb = Path(self.tmpdir.name) / "bad_check_wallet.xlsx"
        tmp_wb.write_bytes(badw)
        wb = openpyxl.load_workbook(tmp_wb)
        ws = wb["Transaction Report"]
        ws.cell(13, 5, -999)  # 支出總計與明細加總不符
        wb.save(tmp_wb)
        wb.close()
        badw = tmp_wb.read_bytes()
        bw = self._new_batch(1, True, "wallet-check-fail")
        iw, _ = self._register_file(bw, "chk/badw.xlsx", badw)
        rw = UB.process_upload_item(self.ledger, bw, iw, raw_bytes=badw)
        self.assertEqual(rw["status"], "needs_review")
        rev = rw["item"]["review_data"] or {}
        self.assertEqual(rev.get("reason"), "check_pending")
        self.assertEqual(rev.get("check"), "FAIL")
        finw = DB.finalize_upload_batch(self.ledger, bw)
        self.assertEqual(finw["status"], "completed_with_warnings")
        # 待核對不列入可重試狀態，避免被當成待重寫而重複入帳
        self.assertEqual(finw["retryable_count"], 0)



    def test_bulk_registration_replay_capacity_and_filtered_counts(self):
        bid = self._new_batch(4)
        rows = [{"relative_path": f"d/{n}.pdf"} for n in range(5)]
        rows[1].update(status="failed", stage="scanning", error_message="ERR_SCAN_FAILED")
        box = {"n": 0, "sql": []}
        with mock.patch.object(DB, "get_pool", return_value=_CountingPool(self.pool, box)):
            first, _ = self._register(bid, rows[:2])
        self.assertFalse(any("relative_path = ANY" in q for q in box["sql"]))
        # 預計未超額時走 ON CONFLICT，可能超額時預查。兩者都必須保留舊 ID。
        second, res = self._register(bid, rows[1:3])
        self.assertEqual(second["d/1.pdf"], first["d/1.pdf"])
        self.assertEqual(res["inserted_count"], 1)
        with self.assertRaises(ValueError):
            self._register(bid, rows[2:])
        self.assertEqual(DB.get_upload_batch_snapshot(self.ledger, bid)["total_files"], 3)
        merged, res = self._register(bid, rows[:4])
        self.assertEqual(res["inserted_count"], 1)
        DB.seal_upload_batch_manifest(self.ledger, bid, expected_total=4)
        self.assertEqual(self._register(bid, rows[:4])[0], merged)
        with self.assertRaises(ValueError):
            self._register(bid, rows[4:])
        for status, count in [("", 4), ("retryable", 4), ("pending", 3), ("failed", 1),
                              ("needs_review", 0), ("unknown", 0)]:
            box = {"n": 0, "sql": []}
            with mock.patch.object(DB, "get_pool", return_value=_CountingPool(self.pool, box)):
                detail = DB.get_upload_batch_detail(self.ledger, bid, status=status, limit=1)
            self.assertEqual(detail["total"], count, status)
            self.assertFalse(any("COUNT(*)" in q for q in box["sql"]))
        self.assertEqual(DB.get_upload_batch_detail(self.ledger, bid, q="ERR_SCAN")["total"], 1)

    def test_income_without_dedup_fields_is_blocked_before_writing(self):
        self._seed_master()
        raw = self._income_bytes()
        bid = self._new_batch(1, True)
        iid, _ = self._register_file(bid, "income.xlsx", raw, kind="income")
        with mock.patch.object(DB, "_FIELDS_CATALOG", {}):
            result = UB.process_upload_item(self.ledger, bid, iid, raw_bytes=raw)
        self.assertEqual(result["status"], "failed")
        self.assertIn("table_fields.json", result["item"]["last_error"])
        self.assertEqual(DB.find_income_summaries_by_accts(self.ledger, ["shop_alpha"]), [])
        self.assertEqual(DB.all_records(self.ledger, "Income"), [])
        retry = UB.process_upload_item(self.ledger, bid, iid, raw_bytes=raw, is_retry=True)
        self.assertEqual(retry["status"], "success")
        self.assertEqual(DB.get_upload_batch_detail(self.ledger, bid, status="failed")["total"], 0)
        detail = DB.get_upload_batch_detail(self.ledger, bid, status="has_error_history")
        self.assertEqual(detail["total"], 1)
        self.assertIn("table_fields.json", detail["items"][0]["last_error"])
        self.assertEqual([h["status"] for h in detail["items"][0]["attempt_history"]], ["failed", "success"])

if __name__ == "__main__":
    unittest.main()
