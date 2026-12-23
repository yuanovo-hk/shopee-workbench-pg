#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""批次上傳 v02 複審 A–O 真實獨立 PostgreSQL 16 回歸測試。"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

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
from tests.test_batch_upload_history_pg_isolated import (
    _CommitBoomPool,
    _CountingPool,
    _good_settlement,
    _good_tax,
)
from tests.test_expense_subitems_pg_isolated import (
    assert_not_production_dsn,
    _find_local_pg_binaries,
    _pick_free_port,
)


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


class TestBatchUploadV02PG(unittest.TestCase):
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
            raise unittest.SkipTest("本機無獨立 PostgreSQL 二進位且未提供 TEST_PG_DSN；略過 v02 整合測試。")
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="shopee_up_v02_pg_")
        cls._pgdata = str(Path(cls._tmpdir.name) / "pgdata")
        port = _pick_free_port()
        subprocess.run([initdb, "-D", cls._pgdata, "-U", "pgtest", "--auth=trust", "--encoding=UTF8", "--no-locale"], check=True, capture_output=True, text=True)
        subprocess.run([pg_ctl, "-D", cls._pgdata, "-l", str(Path(cls._tmpdir.name) / "pg.log"), "-o", f"-h 127.0.0.1 -p {port} -k ''", "start"], check=True, capture_output=True, text=True)
        cls._pg_ctl = pg_ctl
        cls._dsn = f"host=127.0.0.1 port={port} dbname=postgres user=pgtest"

    @classmethod
    def tearDownClass(cls):
        if cls._pg_ctl and cls._pgdata:
            subprocess.run([cls._pg_ctl, "-D", cls._pgdata, "-m", "fast", "stop"], capture_output=True, text=True)
        if cls._tmpdir:
            cls._tmpdir.cleanup()

    def setUp(self):
        self.schema = "v02_" + secrets.token_hex(6)
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{self.schema}"')
        self.iso_dsn = f"{self._dsn} options=-csearch_path={self.schema}"
        self.pool = ConnectionPool(conninfo=self.iso_dsn, min_size=1, max_size=16, kwargs={"row_factory": dict_row, "autocommit": False}, open=True, timeout=30.0)
        DB._apply_schema(self.pool)
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        self.tmpdir = tempfile.TemporaryDirectory(prefix="shopee_v02_files_")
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

    def _seed_master(self):
        DB.batch_create(self.ledger, "01 公司", [{"名稱：公司／自然人": "達鑫國際電商有限公司", "統一編號／身分證字號": "12345678"}])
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

    def _new_batch(self, expected=0, sealed=False, label="t", mode="remote_http"):
        b = DB.create_upload_batch(self.ledger, source_mode=mode, source_label=label, expected_total=expected, manifest_sealed=False, server_run_id=UB.SERVER_RUN_ID)
        DB._TEST_AUTO_SEAL_MAP[b["batch_id"]] = expected if sealed else None
        return b["batch_id"]

    def _register_file(self, bid, rel, raw, name=None, mtime=1000, kind="wallet", status="pending"):
        name = name or os.path.basename(rel)
        res = DB.register_upload_batch_items(self.ledger, bid, [{
            "relative_path": rel, "file_name": name, "file_size": len(raw), "file_mtime_ms": mtime,
            "file_fingerprint": f"{len(raw)}:{mtime}", "report_kind": kind, "status": status,
        }], server_run_id=UB.SERVER_RUN_ID)
        return res["registered"][0]["item_id"], res

    def _settlement_fixture(self, acct, serial, order_no, start="2026/12/01", end="2026/12/10"):
        fields, details = _good_settlement()
        fields = dict(fields)
        fields.update({"賣場帳號": acct, "銷帳序號": serial, "對帳區間": f"{start} - {end}"})
        details = [dict(details[0], 訂單編號=order_no)]
        return fields, details

    # ---------- Schema：舊庫既有重複鍵保留並列出未建唯一索引 ----------
    def test_0_legacy_duplicate_keys_preserved_and_unbuilt_unique_indexes_reported(self):
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DROP INDEX IF EXISTS uq_t12_ledger_taxno_nonempty")
                cur.execute(
                    "INSERT INTO t_12_tax (record_id, ledger_code, fields) VALUES ('legacy1', %s, %s::jsonb), ('legacy2', %s, %s::jsonb)",
                    (self.ledger, json.dumps({"稅單號碼": "AXI00000000001"}), self.ledger, json.dumps({"稅單號碼": "AXI00000000001"})),
                )
            conn.commit()
        DB._apply_schema(self.pool)
        unbuilt = {x["index"] for x in DB.get_unbuilt_unique_indexes()}
        self.assertIn("uq_t12_ledger_taxno_nonempty", unbuilt)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI00000000001"))
                self.assertEqual(cur.fetchone()["c"], 2, "舊重複資料必須完整保留，不自動刪改")
                cur.execute("SELECT COUNT(*) AS c FROM pg_indexes WHERE schemaname=current_schema() AND indexname='uq_tincome_ledger_acct_start_order_seq_nonempty'")
                self.assertEqual(cur.fetchone()["c"], 1)

    # ---------- A. 新舊入口共用業務鎖與鎖後查重 ----------
    def test_A_old_new_entry_interleave_tax_and_income_clean_and_without_unique_index(self):
        self._seed_master()
        # A-1 稅單：舊 /api/tax-upload 與新批次同號交錯（先乾淨庫，再移除唯一索引模擬舊髒庫）
        for idx, drop_unique in enumerate((False, True)):
            if drop_unique:
                with self.pool.connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("DROP INDEX IF EXISTS uq_t12_ledger_taxno_nonempty")
                    conn.commit()
            tax_no = f"AXI9234567890{idx}"
            tax = _good_tax()
            tax.update({"稅單號碼": tax_no})
            b = self._new_batch(1, True, f"tax-oldnew-{idx}")
            raw = b"%PDF-1.4 oldnew"
            iid, _ = self._register_file(b, f"t/{tax_no}.pdf", raw, name=f"{tax_no}.pdf", kind="tax")
            pdf_path = self.upload_dir / f"{tax_no}_old.pdf"
            pdf_path.write_bytes(b"%PDF-1.4 oldentry")
            orig_lookup = SRV._tax_lookup_number
            paused, release = threading.Event(), threading.Event()
            state = {"n": 0}

            def hooked_lookup(base, no):
                res = orig_lookup(base, no)
                state["n"] += 1
                if state["n"] == 1 and no == tax_no:
                    paused.set()
                    release.wait(10)
                return res

            old_res = {}

            def old_thread():
                with mock.patch.object(SRV, "_parse_tax_pdf", return_value=(dict(tax), "coord")), \
                     mock.patch.object(SRV, "_tax_lookup_number", side_effect=hooked_lookup):
                    old_res["r"] = SRV.tax_create_record(pdf_path.name, str(pdf_path))

            th_old = threading.Thread(target=old_thread, name="old-tax", daemon=True)
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
                th_old.start()
                self.assertTrue(paused.wait(5), "舊入口應已進入鎖後查重")
                new_res = {}
                th_new = threading.Thread(target=lambda: new_res.setdefault("r", UB.process_upload_item(self.ledger, b, iid, raw_bytes=raw)), daemon=True)
                th_new.start()
                time.sleep(0.35)
                self.assertTrue(th_new.is_alive(), "新批次必須等待舊入口持有的同一業務鍵鎖，不得交錯提交")
                release.set()
                th_old.join(timeout=10)
                th_new.join(timeout=10)
            self.assertIn("r", old_res)
            self.assertTrue(old_res["r"].get("ok"))
            self.assertEqual(new_res["r"].get("status") in ("duplicate", "needs_review", "success"), True)
            if idx == 0:
                self.assertEqual(new_res["r"].get("status"), "duplicate")
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code = %s AND tax_no = %s", (self.ledger, tax_no))
                    self.assertEqual(cur.fetchone()["c"], 1, f"新舊入口交錯不可重複寫入稅單 ({tax_no})")

        # A-2 進帳：舊 xlsx_ingest（2 列）與新批次（3 列 extra）交錯；乾淨與無唯一索引皆不得重帳
        for idx, drop_unique in enumerate((False, True)):
            if drop_unique:
                with self.pool.connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("DROP INDEX IF EXISTS uq_tincome_ledger_acct_start_order_seq_nonempty")
                        cur.execute("DROP INDEX IF EXISTS uq_tfee_ledger_acct_start_order_nonempty")
                    conn.commit()
            start = f"2027/0{idx + 1}/01"
            end = f"2027/0{idx + 1}/31"
            old_raw = self._income_bytes("shop_alpha", start, end, 2)
            new_raw = self._income_bytes("shop_alpha", start, end, 3)
            old_path = Path(self.tmpdir.name) / f"old_inc_{idx}.xlsx"
            old_path.write_bytes(old_raw)
            b = self._new_batch(1, True, f"inc-oldnew-{idx}")
            iid, _ = self._register_file(b, f"i/inc_{idx}.xlsx", new_raw, kind="income")
            orig_find = DB.find_income_by_orders
            paused, release = threading.Event(), threading.Event()
            state = {"n": 0}

            def hooked_find(ledger, orders):
                res = orig_find(ledger, orders)
                state["n"] += 1
                if state["n"] == 1:
                    paused.set()
                    release.wait(10)
                return res

            old_res = {}

            def old_thread():
                with mock.patch.object(DB, "find_income_by_orders", side_effect=hooked_find):
                    old_res["r"] = SRV.xlsx_ingest([str(old_path)], commit=True)

            th_old = threading.Thread(target=old_thread, name="old-inc", daemon=True)
            th_old.start()
            self.assertTrue(paused.wait(5), "舊 xlsx 入口應已進入鎖後查重")
            new_res = {}
            th_new = threading.Thread(target=lambda: new_res.setdefault("r", UB.process_upload_item(self.ledger, b, iid, raw_bytes=new_raw)), daemon=True)
            th_new.start()
            time.sleep(0.35)
            self.assertTrue(th_new.is_alive(), "新批次進帳必須等待舊入口的進帳業務鍵鎖")
            release.set()
            th_old.join(timeout=15)
            th_new.join(timeout=15)
            self.assertTrue(old_res["r"].get("ok", True))
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT COALESCE(fields->>'訂單編號','') AS ono, COUNT(*) AS c FROM t_income WHERE ledger_code=%s AND fields->>'期間起'=%s GROUP BY 1",
                        (self.ledger, start),
                    )
                    inc_counts = {r["ono"]: r["c"] for r in cur.fetchall()}
                    cur.execute(
                        "SELECT COALESCE(fields->>'訂單編號','') AS ono, COUNT(*) AS c FROM t_service_fee WHERE ledger_code=%s AND fields->>'期間起'=%s GROUP BY 1",
                        (self.ledger, start),
                    )
                    fee_counts = {r["ono"]: r["c"] for r in cur.fetchall()}
            self.assertEqual(len(inc_counts), 3, f"應為舊 2 列＋新第 3 列，不得重複：{inc_counts}")
            self.assertTrue(all(c == 1 for c in inc_counts.values()), f"Income 同訂單重複：{inc_counts}")
            self.assertTrue(all(c == 1 for c in fee_counts.values()), f"Fee 同訂單重複：{fee_counts}")

    # ---------- B. 對帳單跨賣場同訂單 ----------
    def test_B_settlement_cross_seller_same_order_no_double_and_no_empty_header(self):
        self._seed_master()
        # 模擬缺少訂單唯一索引的舊庫：只靠共用業務鍵鎖與鎖後查父表防重
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DROP INDEX IF EXISTS uq_t11_ledger_order_nonempty")
            conn.commit()
        order = "260301AXX10222"
        fa, da = self._settlement_fixture("shop_alpha", "10222", order)
        fb, db = self._settlement_fixture("shop_beta", "10223", order)
        ba, bb = self._new_batch(1, True, "stl-a"), self._new_batch(1, True, "stl-b")
        ia, _ = self._register_file(ba, "s/a.pdf", b"%PDF-1.4 stl a", kind="settlement")
        ib, _ = self._register_file(bb, "s/b.pdf", b"%PDF-1.4 stl b", kind="settlement")
        barrier = threading.Barrier(2)
        out = []

        def _parse_by_name(tmp_path):
            if str(tmp_path).endswith("a.pdf"):
                return (dict(fa), da, [], "coord")
            return (dict(fb), db, [], "coord")

        def run(bid, iid, raw):
            barrier.wait()
            out.append(UB.process_upload_item(self.ledger, bid, iid, raw_bytes=raw))

        with mock.patch.object(UB, "_parse_settlement_pdf_single", side_effect=_parse_by_name):
            ts = [
                threading.Thread(target=run, args=(ba, ia, b"%PDF-1.4 stl a")),
                threading.Thread(target=run, args=(bb, ib, b"%PDF-1.4 stl b")),
            ]
            for t in ts: t.start()
            for t in ts: t.join(timeout=20)
        statuses = sorted(x["status"] for x in out)
        self.assertEqual(statuses, ["needs_review", "success"], statuses)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_10_settlement WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 1)
                cur.execute("SELECT COUNT(*) AS c FROM t_11_settlement_detail WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 1)
        # 另一份新序號但唯一訂單已屬其他表頭 → 不得建立空表頭
        fc, dc = self._settlement_fixture("shop_beta", "10224", order)
        bc = self._new_batch(1, True, "stl-c")
        ic, _ = self._register_file(bc, "s/c.pdf", b"%PDF-1.4 stl c", kind="settlement")
        with mock.patch.object(UB, "_parse_settlement_pdf_single", return_value=(fc, dc, [], "coord")):
            rc = UB.process_upload_item(self.ledger, bc, ic, raw_bytes=b"%PDF-1.4 stl c")
        self.assertEqual(rc["status"], "needs_review")
        self.assertEqual((rc["item"]["review_data"] or {}).get("reason"), "cross_parent_order_conflict")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_10_settlement WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 1)
        # 舊入口 settlement_ingest 遇到跨父表訂單：不寫空表頭並回報衝突
        fx, dx = self._settlement_fixture("shop_beta", "10225", order)
        p_old = Path(self.tmpdir.name) / "old_stl.pdf"
        p_old.write_bytes(b"%PDF-1.4 old stl")
        with mock.patch.object(SRV, "parse_settlement", return_value=(fx, dx, [], "coord")):
            old_r = SRV.settlement_ingest([str(p_old)])
        self.assertTrue(old_r.get("cross_sell_conflicts"))
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_10_settlement WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 1)

    # ---------- C. 關帳與上傳共用月份鎖；關帳後不可自動補件改帳 ----------
    def test_C_month_lock_ordering_and_no_attachment_repair_after_lock(self):
        self._seed_master()
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE OR REPLACE FUNCTION test_sleep_t12() RETURNS trigger AS $$
                    BEGIN PERFORM pg_sleep(0.6); RETURN NEW; END;
                    $$ LANGUAGE plpgsql
                """)
                cur.execute("DROP TRIGGER IF EXISTS trg_test_sleep_t12 ON t_12_tax")
                cur.execute("CREATE TRIGGER trg_test_sleep_t12 BEFORE INSERT ON t_12_tax FOR EACH ROW EXECUTE FUNCTION test_sleep_t12()")
            conn.commit()
        tax = _good_tax()
        tax.update({"稅單號碼": "AXI62345678901", "進口年月": "2026-04", "進口貨物日期": "115/04/01"})
        b = self._new_batch(1, True, "month-race")
        raw = b"%PDF-1.4 month race"
        iid, _ = self._register_file(b, "t/AXI62345678901.pdf", raw, name="AXI62345678901.pdf", kind="tax")
        up_res, lock_res, times = {}, {}, {}

        def run_upload():
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
                up_res["r"] = UB.process_upload_item(self.ledger, b, iid, raw_bytes=raw)
            times["upload_done"] = time.monotonic()

        def run_lock():
            time.sleep(0.15)
            times["lock_start"] = time.monotonic()
            lock_res["r"] = DB.lock_month(self.ledger, "202604", locked_by="race-test")
            times["lock_done"] = time.monotonic()

        tu = threading.Thread(target=run_upload, daemon=True)
        tl = threading.Thread(target=run_lock, daemon=True)
        tu.start(); tl.start(); tu.join(timeout=15); tl.join(timeout=15)
        self.assertEqual(up_res.get("r", {}).get("status"), "success", up_res)
        self.assertGreaterEqual(times["lock_done"], times["upload_done"] - 0.02, "關帳必須等待已持有月份鎖的上傳交易結束，不得插隊")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DROP TRIGGER trg_test_sleep_t12 ON t_12_tax")
            conn.commit()
        # 關帳後下一份同月稅單必被拒
        tax2 = dict(tax, 稅單號碼="AXI62345678902")
        b2 = self._new_batch(1, True, "month-after")
        iid2, _ = self._register_file(b2, "t/AXI62345678902.pdf", raw, name="AXI62345678902.pdf", kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(tax2, "coord")):
            r2 = UB.process_upload_item(self.ledger, b2, iid2, raw_bytes=raw)
        self.assertEqual(r2["status"], "failed")
        self.assertEqual(r2["code"], "ERR_MONTH_LOCKED")

        # 關帳後原件缺失：同號重傳不可替換 token 或改動帳務欄位
        tax3 = dict(tax, 稅單號碼="AXI62345678902" if False else "AXI62345678903", 進口年月="2026-05", 進口貨物日期="115/05/01")
        b3 = self._new_batch(1, True, "repair-base")
        raw3 = b"%PDF-1.4 repair case"
        iid3, _ = self._register_file(b3, "t/AXI62345678903.pdf", raw3, name="AXI62345678903.pdf", kind="tax")
        # 先解除 202604 不影響 202605；以 202605 未鎖前成功寫入
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax3), "coord")):
            r3 = UB.process_upload_item(self.ledger, b3, iid3, raw_bytes=raw3)
        self.assertEqual(r3["status"], "success", r3)
        rid = r3["target_record_ids"][0]
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT fields FROM t_12_tax WHERE ledger_code=%s AND record_id=%s", (self.ledger, rid))
                before_fields = cur.fetchone()["fields"]
                cur.execute("SELECT token, storage_path FROM attachments WHERE ledger_code=%s AND record_id=%s", (self.ledger, rid))
                att_before = cur.fetchone()
        fp = self.storage_dir / att_before["storage_path"]
        moved = Path(self.tmpdir.name) / "moved_tax.pdf"
        shutil.move(str(fp), str(moved))
        DB.lock_month(self.ledger, "202605", locked_by="lock-test")
        b4 = self._new_batch(1, True, "repair-after-lock")
        iid4, _ = self._register_file(b4, "t/AXI62345678903.pdf", raw3, name="AXI62345678903.pdf", kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax3), "coord")):
            r4 = UB.process_upload_item(self.ledger, b4, iid4, raw_bytes=raw3)
        self.assertEqual(r4["status"], "needs_review", r4)
        self.assertIn("已關帳", r4["item"]["error_message"])
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT fields FROM t_12_tax WHERE ledger_code=%s AND record_id=%s", (self.ledger, rid))
                self.assertEqual(cur.fetchone()["fields"], before_fields)
                cur.execute("SELECT COUNT(*) AS c FROM attachments WHERE ledger_code=%s AND record_id=%s", (self.ledger, rid))
                self.assertEqual(cur.fetchone()["c"], 1)
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 2)

    # ---------- D. 真實 COMMIT 進行中先等交易終結；失敗寫回不得覆寫終態 ----------
    def test_D_commit_in_progress_waits_for_transaction_and_terminal_guard(self):
        if not os.environ.get("TEST_PG_DSN"):
            pass
        self._seed_master()
        b = self._new_batch(2, False, "commit-lock")
        res = DB.register_upload_batch_items(self.ledger, b, [
            {"relative_path": "c/1.pdf", "file_name": "1.pdf", "file_size": 1, "file_mtime_ms": 1},
            {"relative_path": "c/2.pdf", "file_name": "2.pdf", "file_size": 1, "file_mtime_ms": 2},
        ], server_run_id=UB.SERVER_RUN_ID)
        ids = {x["relative_path"]: x["item_id"] for x in res["registered"]}
        iid1, iid2 = ids["c/1.pdf"], ids["c/2.pdf"]
        c1 = DB.claim_upload_batch_item(self.ledger, b, iid1, server_run_id=UB.SERVER_RUN_ID)
        cv1 = c1["item"]["claim_version"]
        data = b"%PDF-1.4 commit-wait"
        sha = hashlib.sha256(data).hexdigest()
        rel_path = f"attachments/ledger/{secrets.token_hex(4)}_1.pdf"
        abs_path = self.storage_dir / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(data)
        token = "att_" + secrets.token_hex(10)
        started = threading.Event()

        def commit_later(item_id, token_):
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE t_upload_batch_item SET status='success', stage='done', finished_at=now(), error_message='' WHERE ledger_code=%s AND batch_id=%s AND item_id=%s", (self.ledger, b, item_id))
                    cur.execute(
                        "INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path) VALUES (%s,%s,'12 稅單明細','r1','稅單PDF','1.pdf',%s,%s,%s)",
                        (token_, self.ledger, sha, len(data), rel_path),
                    )
                started.set()
                time.sleep(0.8)
                conn.commit()

        th = threading.Thread(target=commit_later, args=(iid1, token), daemon=True)
        th.start()
        self.assertTrue(started.wait(4))
        t0 = time.monotonic()
        outcome, item_snap, _batch = DB._verify_upload_tx_after_commit_error(self.ledger, b, iid1, cv1, [(str(abs_path), token, sha)])
        elapsed = time.monotonic() - t0
        th.join(timeout=5)
        self.assertEqual(outcome, "committed")
        self.assertGreaterEqual(elapsed, 0.5, "核對提交結果必須等待原交易釋放明細列鎖，不可提前判回滾")
        self.assertEqual(item_snap["status"], "success")
        self.assertTrue(abs_path.is_file(), "已提交交易的原件絕不可被誤刪")
        # 失敗寫回同時限定 claim_version 與 status=running：不得把成功降為 failed
        with self.assertRaises(DB.StaleClaimError):
            DB.mark_upload_batch_item_result(self.ledger, b, iid1, status="failed", stage="writing", error_message="late failure", claim_version=cv1)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT status FROM t_upload_batch_item WHERE ledger_code=%s AND batch_id=%s AND item_id=%s", (self.ledger, b, iid1))
                self.assertEqual(cur.fetchone()["status"], "success")

        # 有界等待逾時：無法證實回滾 → unknown（呼叫端保留原件）
        c2 = DB.claim_upload_batch_item(self.ledger, b, iid2, server_run_id=UB.SERVER_RUN_ID)
        cv2 = c2["item"]["claim_version"]
        token2 = "att_" + secrets.token_hex(10)
        rel_path2 = f"attachments/ledger/{secrets.token_hex(4)}_2.pdf"
        abs_path2 = self.storage_dir / rel_path2
        abs_path2.write_bytes(data)
        started2 = threading.Event()

        def commit_later2():
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE t_upload_batch_item SET status='success', stage='done', finished_at=now() WHERE ledger_code=%s AND batch_id=%s AND item_id=%s", (self.ledger, b, iid2))
                    cur.execute(
                        "INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path) VALUES (%s,%s,'12 稅單明細','r2','稅單PDF','2.pdf',%s,%s,%s)",
                        (token2, self.ledger, sha, len(data), rel_path2),
                    )
                started2.set()
                time.sleep(0.8)
                conn.commit()

        th2 = threading.Thread(target=commit_later2, daemon=True)
        th2.start()
        self.assertTrue(started2.wait(4))
        with mock.patch.object(DB, "UPLOAD_VERIFY_LOCK_TIMEOUT_MS", 100):
            t0 = time.monotonic()
            outcome2, _, _ = DB._verify_upload_tx_after_commit_error(self.ledger, b, iid2, cv2, [(str(abs_path2), token2, sha)])
            self.assertEqual(outcome2, "unknown")
            self.assertLess(time.monotonic() - t0, 0.6)
        th2.join(timeout=5)
        self.assertTrue(abs_path2.is_file())

    # ---------- F/G/H/I/K/L/M/O ----------
    def test_FG_rebind_confirm_explicit_and_source_baseline_preserved(self):
        self._seed_master()
        # F：未封存尾段不自動補列；多個候選需明確確認所選路徑，不按順序截斷
        b = self._new_batch(2, False, "tail-only")
        first_raw = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/10", 2)
        reg_f = DB.register_upload_batch_items(self.ledger, b, [
            {"relative_path": "root/first.xlsx", "file_name": "first.xlsx", "file_size": len(first_raw), "file_mtime_ms": 1},
        ], server_run_id=UB.SERVER_RUN_ID)
        first_id = reg_f["registered"][0]["item_id"]
        cl_f = DB.claim_upload_batch_item(self.ledger, b, first_id, server_run_id=UB.SERVER_RUN_ID)
        DB.mark_upload_batch_item_result(self.ledger, b, first_id, status="duplicate", stage="done", error_message="重複", claim_version=cl_f["item"]["claim_version"])
        opened = UB.create_rebind_browser_session(self.ledger, b)
        rid = opened["rebind_id"]
        UB.append_rebind_browser_candidates(rid, b, [
            {"relative_path": "root/first.xlsx", "file_name": "first.xlsx", "file_size": len(first_raw), "file_mtime_ms": 1},
            {"relative_path": "else/wrong.pdf", "file_name": "wrong.pdf", "file_size": 99, "file_mtime_ms": 2},
            {"relative_path": "root/last.pdf", "file_name": "last.pdf", "file_size": 88, "file_mtime_ms": 3, "file_sha256": "a" * 64},
        ], complete=True)
        m = UB.match_rebind_browser_session(self.ledger, b, rid, offset=0, limit=200)
        self.assertEqual(m["matched_count"], 0)
        self.assertEqual(sorted(x["relative_path"] for x in m["unregistered_candidates"]), ["else/wrong.pdf", "root/last.pdf"])
        self.assertTrue(m["requires_confirmation"])
        self.assertFalse(DB.get_upload_batch_internal(self.ledger, b)["manifest_sealed"])
        # 只確認 last.pdf，wrong.pdf 不得被加入
        cf = UB.register_rebind_missing(self.ledger, b, rid, ["root/last.pdf"])
        self.assertEqual([x["relative_path"] for x in cf["registered"]], ["root/last.pdf"])
        det = DB.get_upload_batch_detail(self.ledger, b, limit=10)
        self.assertEqual({x["relative_path"] for x in det["items"]}, {"root/first.xlsx", "root/last.pdf"})
        self.assertTrue(det["batch"]["manifest_sealed"])

        # G：拒絕來源變更不得改寫指紋/SHA 基準；確認 token 綁定 item + 本次候選
        tax = dict(_good_tax(), 稅單號碼="AXI72345678901", 進口年月="2026-12", 進口貨物日期="115/12/01")
        bg = self._new_batch(1, True, "source-baseline")
        bad = b"%PDF-1.4 BADD"
        good = b"%PDF-1.4 GOOD"
        self.assertEqual(len(bad), len(good))
        iid, _ = self._register_file(bg, "t/AXI72345678901.pdf", bad, name="AXI72345678901.pdf", mtime=500, kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", side_effect=RuntimeError("壞檔")):
            r_bad = UB.process_upload_item(self.ledger, bg, iid, raw_bytes=bad)
        self.assertEqual(r_bad["status"], "failed")
        baseline_sha = hashlib.sha256(bad).hexdigest()
        item0 = DB.get_upload_batch_detail(self.ledger, bg, limit=5)["items"][0]
        self.assertEqual(item0["file_sha256"], baseline_sha)
        good_sha = hashlib.sha256(good).hexdigest()
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            for _ in range(2):
                r_g1 = UB.process_upload_item(self.ledger, bg, iid, raw_bytes=good, is_retry=True)
                self.assertEqual(r_g1["status"], "failed")
                self.assertEqual(r_g1["code"], "ERR_CONFIRM_REQUIRED")
                item1 = DB.get_upload_batch_detail(self.ledger, bg, limit=5)["items"][0]
                self.assertEqual(item1["file_sha256"], baseline_sha, "被拒絕的來源不得改寫原 SHA 基準")
            # 錯誤／別檔的確認 token 不可用
            rb_open = UB.create_rebind_browser_session(self.ledger, bg)
            rbid = rb_open["rebind_id"]
            wrong_tok = UB.REBIND_SESSIONS.issue_confirm_token(rbid, bg, "other-item", f"{len(good)}:500", good_sha)
            r_wrong = UB.process_upload_item(
                self.ledger, bg, iid, raw_bytes=good, is_retry=True, allow_changed=True,
                confirm_token=wrong_tok, confirm_meta={"file_size": len(good), "file_mtime_ms": 500, "file_fingerprint": f"{len(good)}:500"},
                rebind_id=rbid,
            )
            self.assertEqual(r_wrong["status"], "failed")
            self.assertEqual(r_wrong["code"], "ERR_CONFIRM_REQUIRED")
            tok = UB.REBIND_SESSIONS.issue_confirm_token(rbid, bg, iid, f"{len(good)}:500", good_sha)
            r_g2 = UB.process_upload_item(
                self.ledger, bg, iid, raw_bytes=good, is_retry=True, allow_changed=True,
                confirm_token=tok, confirm_meta={"file_size": len(good), "file_mtime_ms": 500, "file_fingerprint": f"{len(good)}:500"},
                rebind_id=rbid,
            )
        self.assertEqual(r_g2["status"], "success", r_g2)
        item2 = DB.get_upload_batch_detail(self.ledger, bg, limit=5)["items"][0]
        self.assertEqual(item2["file_sha256"], good_sha, "確認後才更新來源基準")

    def test_H_local_rebind_claim_first_prevents_success_downgrade(self):
        self._seed_master()
        folder = Path(self.tmpdir.name) / "rebind_h"
        folder.mkdir()
        wf = folder / "A.xlsx"
        wf.write_bytes(self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/05", 2))
        b = self._new_batch(1, True, "local-claim", mode="local_folder")
        st = wf.stat()
        res = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "rebind_h/A.xlsx", "file_name": "A.xlsx", "file_size": st.st_size,
            "file_mtime_ms": int(st.st_mtime * 1000), "status": "failed", "error_message": "舊錯誤",
        }], server_run_id=UB.SERVER_RUN_ID)
        iid = res["registered"][0]["item_id"]
        sess = UB.FOLDER_SESSIONS.create_session(str(folder))
        sid = sess["session_id"]
        try:
            m = UB.match_rebound_local_session(self.ledger, b, sid, limit=0)
            self.assertEqual(m["matched_count"], 1)
            self.assertEqual(m["matched_total"], 1)
            orig_read = UB.FOLDER_SESSIONS.read_leased_file
            entered, release = threading.Event(), threading.Event()

            def slow_read(*a, **k):
                entered.set()
                release.wait(10)
                return orig_read(*a, **k)

            out = {}

            def run_local():
                out["local"] = UB.process_local_batch_segment(
                    self.ledger, b, sid, segment_size=5, statuses=("failed", "interrupted", "pending"),
                    is_retry=True, rebind_id=m["rebind_id"], allow_changed=False,
                )

            with mock.patch.object(UB.FOLDER_SESSIONS, "read_leased_file", side_effect=slow_read):
                t = threading.Thread(target=run_local, daemon=True)
                t.start()
                self.assertTrue(entered.wait(5), "本機分段應先 claim 再讀取授權來源")
                raw = wf.read_bytes()
                r_b = UB.process_upload_item(self.ledger, b, iid, raw_bytes=raw, is_retry=True)
                self.assertTrue(r_b.get("skipped"))
                self.assertEqual(r_b.get("already_running"), True, "已 claim 的 item 不可被另一路徑搶先完成")
                release.set()
                t.join(timeout=15)
            det = DB.get_upload_batch_detail(self.ledger, b, limit=5)
            self.assertEqual(det["items"][0]["status"], "success")
            self.assertEqual(det["items"][0]["error_message"], "")
            self.assertFalse(any(h.get("stage") == "scanning" and h.get("status") == "failed" for h in (det["items"][0]["attempt_history"] or [])[-1:]))
        finally:
            UB.FOLDER_SESSIONS.close_session(sid)

    def test_IK_local_empty_only_browser_scan_failures_and_tax_raw_taxpayer_conflict(self):
        self._seed_master()
        # I：只含 empty.pdf 的本機資料夾仍建立批次並永久記錄掃描失敗
        folder = Path(self.tmpdir.name) / "empty_only"
        folder.mkdir()
        (folder / "empty.pdf").write_bytes(b"")
        sess = UB.FOLDER_SESSIONS.create_session(str(folder))
        try:
            self.assertEqual(sess["invalid_count"], 1)
            batch = UB.register_local_session_to_batch(self.ledger, sess["session_id"])
            self.assertEqual(batch["expected_total"], 1)
            self.assertEqual(batch["total_files"], 1)
            self.assertEqual(batch["failed_count"], 1)
            self.assertTrue(batch["manifest_sealed"])
            self.assertEqual(batch["status"], "failed")
            det = DB.get_upload_batch_detail(self.ledger, batch["batch_id"], status="failed")
            self.assertEqual(det["total"], 1)
            self.assertEqual(det["items"][0]["stage"], "scanning")
            self.assertTrue(det["items"][0]["error_message"].startswith("ERR_SCAN_FAILED｜"))
            self.assertIn("空檔", det["items"][0]["error_message"])
        finally:
            UB.FOLDER_SESSIONS.close_session(sess["session_id"])

        # K：同號稅單 PDF 原值納稅人（乙）與主檔／既有值（甲）不同 → needs_review 並提供兩者，不覆寫
        tax = dict(_good_tax(), 稅單號碼="AXI82345678901", 納稅義務人="測試乙公司")
        bg = self._new_batch(2, True, "tax-name")
        raw = b"%PDF-1.4 name test"
        i1, _ = self._register_file(bg, "t/AXI82345678901.pdf", raw, name="AXI82345678901.pdf", kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            r1 = UB.process_upload_item(self.ledger, bg, i1, raw_bytes=raw)
        self.assertEqual(r1["status"], "success", r1)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT fields FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI82345678901"))
                saved = cur.fetchone()["fields"]
        self.assertEqual(saved.get("納稅義務人"), "達鑫國際電商有限公司")
        i2, _ = self._register_file(bg, "t/AXI82345678901_b.pdf", raw, name="AXI82345678901_b.pdf", kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            r2 = UB.process_upload_item(self.ledger, bg, i2, raw_bytes=raw)
        self.assertEqual(r2["status"], "needs_review", r2)
        diffs = (r2["item"].get("review_data") or {}).get("differences") or []
        nm = next((x for x in diffs if "納稅義務人" in str(x.get("field"))), None)
        self.assertIsNotNone(nm)
        self.assertEqual(nm.get("old"), "達鑫國際電商有限公司")
        self.assertEqual(nm.get("new"), "測試乙公司")
        self.assertEqual(nm.get("master_suggested"), "達鑫國際電商有限公司")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI82345678901"))
                self.assertEqual(cur.fetchone()["c"], 1)

    def test_L_cancel_then_retry_no_per_item_full_aggregate_and_M_rebind_paging_memory(self):
        self._seed_master()
        raw1 = self._wallet_bytes("shop_alpha", "2026/12/01", "2026/12/05", 2)
        raw2 = self._wallet_bytes("shop_beta", "2026/12/01", "2026/12/05", 2)
        b = self._new_batch(2, True, "cancel-retry")
        res = DB.register_upload_batch_items(self.ledger, b, [
            {"relative_path": "c/1.xlsx", "file_name": "1.xlsx", "file_size": len(raw1), "file_mtime_ms": 10, "file_fingerprint": f"{len(raw1)}:10", "file_sha256": hashlib.sha256(raw1).hexdigest()},
            {"relative_path": "c/2.xlsx", "file_name": "2.xlsx", "file_size": len(raw2), "file_mtime_ms": 11, "file_fingerprint": f"{len(raw2)}:11", "file_sha256": hashlib.sha256(raw2).hexdigest()},
        ], server_run_id=UB.SERVER_RUN_ID)
        ids = [x["item_id"] for x in res["registered"]]
        can = DB.finalize_upload_batch(self.ledger, b, mark_cancelled=True)
        self.assertEqual(can["status"], "cancelled")
        self.assertTrue(DB.get_upload_batch_internal(self.ledger, b)["cancel_requested"])
        box = {"n": 0, "sql": []}
        with mock.patch.object(DB, "get_pool", return_value=_CountingPool(self.pool, box)):
            r_a = UB.process_upload_item(self.ledger, b, ids[0], raw_bytes=raw1, is_retry=True)
            box_a = list(box["sql"])
            box["n"] = 0; box["sql"].clear()
            r_b = UB.process_upload_item(self.ledger, b, ids[1], raw_bytes=raw2, is_retry=True)
            box_b = list(box["sql"])
        self.assertEqual(r_a["status"], "success", r_a)
        self.assertEqual(r_b["status"], "success", r_b)
        self.assertFalse(DB.get_upload_batch_internal(self.ledger, b)["cancel_requested"], "重試 claim 鎖內應重設取消狀態")
        for sqls in (box_a, box_b):
            self.assertFalse(any("SELECT COUNT(*) AS total_files" in q for q in sqls), f"重試逐件不得觸發整批聚合：{sqls}")
        self.assertLessEqual(len(box_a), 40)
        self.assertLessEqual(len(box_b), 40)
        # 明確 begin_upload_retry_round 在鎖內重設取消旗標
        DB.finalize_upload_batch(self.ledger, b, mark_cancelled=True)
        self.assertTrue(DB.get_upload_batch_internal(self.ledger, b)["cancel_requested"])
        DB.begin_upload_retry_round(self.ledger, b)
        self.assertFalse(DB.get_upload_batch_internal(self.ledger, b)["cancel_requested"])

        # M：重綁結果游標分頁、完成後伺服器丟棄候選與配對陣列、close 端點清除會話
        bm = self._new_batch(5, True, "rebind-mem")
        item_meta = []
        for i in range(5):
            item_meta.append({"relative_path": f"m/{i}.pdf", "file_name": f"{i}.pdf", "file_size": 10 + i, "file_mtime_ms": 100 + i, "status": "failed", "error_message": "x"})
        DB.register_upload_batch_items(self.ledger, bm, item_meta, server_run_id=UB.SERVER_RUN_ID)
        op = UB.create_rebind_browser_session(self.ledger, bm)
        rid = op["rebind_id"]
        cands = [{"relative_path": f"m/{i}.pdf", "file_name": f"{i}.pdf", "file_size": 10 + i, "file_mtime_ms": 100 + i} for i in range(5)]
        UB.append_rebind_browser_candidates(rid, bm, cands[:3], complete=False)
        UB.append_rebind_browser_candidates(rid, bm, cands[3:], complete=True)
        p1 = UB.match_rebind_browser_session(self.ledger, bm, rid, offset=0, limit=2)
        self.assertEqual(len(p1["matched_items"]), 2)
        self.assertEqual(p1["matched_total"], 5)
        self.assertEqual(p1["next_offset"], 2)
        sess_obj = UB.REBIND_SESSIONS.get(rid)
        self.assertNotIn("candidates", sess_obj, "瀏覽器模式完成核對後應立即丟棄候選清單")
        p2 = UB.match_rebind_browser_session(self.ledger, bm, rid, offset=2, limit=2)
        self.assertEqual(len(p2["matched_items"]), 2)
        p3 = UB.match_rebind_browser_session(self.ledger, bm, rid, offset=4, limit=2)
        self.assertEqual(len(p3["matched_items"]), 1)
        self.assertIsNone(p3["next_offset"])
        self.assertEqual(sess_obj["matched_items"], [])
        self.assertEqual(sess_obj["changed_items"], [])
        self.assertEqual(sess_obj["unregistered_candidates"], [])
        self.assertNotIn("candidates", sess_obj)
        cp = call_close = UB.close_rebind_session(rid)
        self.assertTrue(cp["ok"])
        self.assertIsNone(UB.REBIND_SESSIONS.get(rid))
        # 定時回收與總量上限：過期立即清、超過候選總量淘汰最舊
        op2 = UB.create_rebind_browser_session(self.ledger, bm)
        rid2 = op2["rebind_id"]
        s2 = UB.REBIND_SESSIONS.get(rid2)
        s2["expires_at"] = time.monotonic() - 1
        UB.REBIND_SESSIONS.prune_expired()
        self.assertIsNone(UB.REBIND_SESSIONS.get(rid2))
        UB.REBIND_SESSIONS.clear_all()
        with mock.patch.object(UB, "_REBIND_MAX_CANDIDATES", 5):
            o1 = UB.create_rebind_browser_session(self.ledger, bm)
            UB.append_rebind_browser_candidates(o1["rebind_id"], bm, cands[:3], complete=False)
            o2 = UB.create_rebind_browser_session(self.ledger, bm)
            UB.append_rebind_browser_candidates(o2["rebind_id"], bm, cands[:3], complete=False)
            self.assertIsNone(UB.REBIND_SESSIONS.get(o1["rebind_id"]), "超過跨會話候選總量應淘汰最舊會話")
            self.assertIsNotNone(UB.REBIND_SESSIONS.get(o2["rebind_id"]))
        UB.REBIND_SESSIONS.clear_all()

    def test_O_timezone_iso_and_export_display_consistency(self):
        # E：尾段缺漏 backend 狀態／unregistered_count／has_issues（retryable_count 可為 0 但不得 completed）
        b_tail = self._new_batch(2, False, "tail-backend")
        r_tail = DB.register_upload_batch_items(self.ledger, b_tail, [
            {"relative_path": "tail/1.pdf", "file_name": "1.pdf", "file_size": 1, "file_mtime_ms": 1},
        ], server_run_id=UB.SERVER_RUN_ID)
        i_tail = r_tail["registered"][0]["item_id"]
        c_tail = DB.claim_upload_batch_item(self.ledger, b_tail, i_tail, server_run_id=UB.SERVER_RUN_ID)
        DB.mark_upload_batch_item_result(self.ledger, b_tail, i_tail, status="duplicate", stage="done", error_message="重複", claim_version=c_tail["item"]["claim_version"])
        fin_tail = DB.finalize_upload_batch(self.ledger, b_tail)
        self.assertEqual(fin_tail["status"], "interrupted")
        self.assertEqual(fin_tail["unregistered_count"], 1)
        self.assertEqual(fin_tail["retryable_count"], 0)
        self.assertTrue(fin_tail["has_issues"])
        lst_tail = DB.list_upload_batches(self.ledger, limit=50, offset=0, status="has_issues")
        self.assertIn(b_tail, {x["batch_id"] for x in lst_tail["items"]})

        b = self._new_batch(1, True, "tz")
        iid, _ = self._register_file(b, "tz/1.pdf", b"bad", name="1.pdf")
        cl = DB.claim_upload_batch_item(self.ledger, b, iid, server_run_id=UB.SERVER_RUN_ID)
        DB.mark_upload_batch_item_result(self.ledger, b, iid, status="failed", stage="parsing", error_message="ERR_X｜1.pdf｜bad", claim_version=cl["item"]["claim_version"])
        det = DB.get_upload_batch_detail(self.ledger, b, limit=5)
        it = det["items"][0]
        iso_re = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$"
        for val in (it["started_at"], it["finished_at"], it["last_error_at"], (it["attempt_history"][-1] or {}).get("at")):
            self.assertRegex(val, iso_re)
        fin = datetime.datetime.fromisoformat(it["finished_at"])
        att = datetime.datetime.fromisoformat(it["attempt_history"][-1]["at"])
        self.assertLess(abs((fin - att).total_seconds()), 5.0)
        path, fname, cnt = UB.export_failed_items_xlsx(self.ledger, b)
        try:
            wb = openpyxl.load_workbook(path, read_only=True)
            try:
                rows = list(wb.active.iter_rows(values_only=True))
            finally:
                wb.close()
            self.assertEqual(cnt, 1)
            row = rows[1]
            expected = fin.astimezone(DB.TZ_TAIPEI).strftime("%Y-%m-%d %H:%M:%S")
            self.assertEqual(row[8], expected)
            self.assertNotIn("T", str(row[8]))
            self.assertNotIn("+08", str(row[8]))
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
