#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""批次上傳 v04 複審延伸時序／競態／效能回歸測試（隔離 PostgreSQL 16）。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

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
from tests.test_expense_subitems_pg_isolated import (
    assert_not_production_dsn,
    _find_local_pg_binaries,
    _pick_free_port,
)


class TestBatchUploadV04PG(unittest.TestCase):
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
            raise unittest.SkipTest("本機無獨立 PostgreSQL 二進位且未提供 TEST_PG_DSN；略過 v04 隔離測試。")
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="shopee_up_v04_pg_")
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
        self.schema = "v04_" + secrets.token_hex(6)
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{self.schema}"')
        iso_dsn = f"{self._dsn} options=-csearch_path={self.schema}"
        self.pool = ConnectionPool(conninfo=iso_dsn, min_size=1, max_size=16, kwargs={"row_factory": dict_row, "autocommit": False}, open=True, timeout=30.0)
        self.iso_dsn = iso_dsn
        DB._apply_schema(self.pool)
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        self.tmpdir = tempfile.TemporaryDirectory(prefix="shopee_v04_files_")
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
        UB.REBIND_SESSIONS.clear_all()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        UB.REBIND_SESSIONS.clear_all()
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
        DB.batch_create(self.ledger, "05 賣場", [{"賣場帳號": "shop_alpha", "進帳彙總類型": "公司"}])

    def _batch(self, expected=0, label="t", mode="remote_http", sealed=False):
        return DB.create_upload_batch(
            self.ledger, source_mode=mode, source_label=label, expected_total=expected,
            manifest_sealed=sealed, server_run_id=UB.SERVER_RUN_ID,
        )["batch_id"]

    def _tax(self, no="AXI12345678901"):
        return {
            "稅單號碼": no, "統一編號": "12345678", "納稅義務人": "達鑫國際電商有限公司",
            "進口貨物日期": "115/12/01", "進口年月": "2026-12", "提裝貨單號": "AB12345678",
            "快遞業者": "黑貓宅急便", "進口稅": 100, "推廣貿易服務費": 10,
            "營業稅": 50, "稅費合計": 160, "營業稅稅基": 1000,
        }

    # ---------- G：無舊 SHA 且指紋相同，核對後換檔兩路皆拒 ----------
    def test_G_no_old_sha_same_fingerprint_post_preview_swap_rejected_both_paths(self):
        self._seed_master()
        good = b"%PDF-1.4 ALPHA01"
        evil = b"%PDF-1.4 BETA002"
        self.assertEqual(len(good), len(evil))
        good_sha = hashlib.sha256(good).hexdigest()
        tax_b = self._tax("AXI97345678901")
        b = self._batch(1, "g-same-fp-browser")
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "t/AXI97345678901.pdf", "file_name": "AXI97345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 1000000, "file_fingerprint": f"{len(good)}:1000000",
            "report_kind": "tax", "status": "pending",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        rid = UB.create_rebind_browser_session(self.ledger, b)["rebind_id"]
        UB.append_rebind_browser_candidates(rid, b, [{
            "relative_path": "t/AXI97345678901.pdf", "file_name": "AXI97345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 1000000, "file_fingerprint": f"{len(good)}:1000000",
            "file_sha256": good_sha,
        }], complete=True)
        m = UB.match_rebind_browser_session(self.ledger, b, rid)
        self.assertEqual((m["matched_count"], m["changed_fingerprint_count"]), (1, 0))
        tok = m["matched_items"][0]["confirm_token"]
        self.assertTrue(tok, "即使 changed=0 也必須簽發來源摘要驗證憑證")
        meta = {"file_size": len(good), "file_mtime_ms": 1000000, "file_fingerprint": f"{len(good)}:1000000"}
        # 無憑證不可處理
        r_no_tok = UB.process_upload_item(
            self.ledger, b, iid, raw_bytes=good, is_retry=True, rebind_id=rid, confirm_meta=meta,
        )
        self.assertEqual(r_no_tok["status"], "failed")
        self.assertEqual(r_no_tok["code"], "ERR_CONFIRM_REQUIRED")
        # 同長度同時間（同指紋）換成另一份 PDF：即使帶有效憑證仍須以實際位元組摘要擋下
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax_b), "coord")):
            r_evil = UB.process_upload_item(
                self.ledger, b, iid, raw_bytes=evil, is_retry=True, rebind_id=rid,
                confirm_token=tok, confirm_meta=meta,
            )
        self.assertEqual(r_evil["status"], "failed")
        self.assertEqual(r_evil["code"], "ERR_CONFIRM_REQUIRED")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 0)
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax_b), "coord")):
            r_ok = UB.process_upload_item(
                self.ledger, b, iid, raw_bytes=good, is_retry=True, rebind_id=rid,
                confirm_token=tok, confirm_meta=meta,
            )
        self.assertEqual(r_ok["status"], "success", r_ok)
        UB.close_rebind_session(rid)

        # 本機：matched=1 changed=0，預覽後替換等長內容並還原 mtime_ns
        folder = Path(self.tmpdir.name) / "local_v04"
        folder.mkdir()
        fp = folder / "AXI97345678902.pdf"
        fp.write_bytes(good)
        fixed_ns = 1_000_000_000
        os.utime(fp, ns=(fixed_ns, fixed_ns))
        st = fp.stat()
        b2 = self._batch(1, "g-same-fp-local", mode="local_folder")
        iid2 = DB.register_upload_batch_items(self.ledger, b2, [{
            "relative_path": "local_v04/AXI97345678902.pdf", "file_name": "AXI97345678902.pdf",
            "file_size": len(good), "file_mtime_ms": st.st_mtime_ns // 1_000_000,
            "file_fingerprint": f"{len(good)}:{st.st_mtime_ns // 1_000_000}", "report_kind": "tax",
            "status": "pending",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b2, expected_total=1)
        sess = UB.FOLDER_SESSIONS.create_session(str(folder))
        sid = sess["session_id"]
        try:
            ml = UB.match_rebound_local_session(self.ledger, b2, sid, limit=0)
            self.assertEqual((ml["matched_count"], ml["changed_fingerprint_count"]), (1, 0))
            rid2 = ml["rebind_id"]
            fp.write_bytes(evil)
            os.utime(fp, ns=(fixed_ns, fixed_ns))
            tax_local = self._tax("AXI97345678902")
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax_local), "coord")):
                sr_bad = UB.process_local_batch_segment(
                    self.ledger, b2, sid, segment_size=5, statuses=("pending",),
                    is_retry=True, rebind_id=rid2, allow_changed=False,
                )
            det_bad = DB.get_upload_batch_detail(self.ledger, b2, limit=5)["items"][0]
            self.assertEqual(det_bad["status"], "failed")
            self.assertIn("ERR_CONFIRM_REQUIRED", det_bad["error_message"])
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI97345678902"))
                    self.assertEqual(cur.fetchone()["c"], 0)
            fp.write_bytes(good)
            os.utime(fp, ns=(fixed_ns, fixed_ns))
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax_local), "coord")):
                sr_ok = UB.process_local_batch_segment(
                    self.ledger, b2, sid, segment_size=5, statuses=("failed", "interrupted", "pending"),
                    is_retry=True, rebind_id=rid2, allow_changed=False,
                )
            det_ok = DB.get_upload_batch_detail(self.ledger, b2, limit=5)["items"][0]
            self.assertEqual(det_ok["status"], "success", (det_ok, sr_ok))
        finally:
            UB.FOLDER_SESSIONS.close_session(sid)

    # ---------- F：普通 register-segment 共用鎖與容量；封存後拒收新路徑、既有路徑冪等 ----------
    def test_Fordinary_register_lock_sealed_capacity_and_idempotent(self):
        b = self._batch(1, "cap")
        item = {"relative_path": "c/one.pdf", "file_name": "one.pdf", "file_size": 1, "file_mtime_ms": 1}
        res1 = DB.register_upload_batch_items(self.ledger, b, [item], server_run_id=UB.SERVER_RUN_ID)
        self.assertEqual(res1["inserted_count"], 1)
        # 已達預期再新增未登錄路徑 → 拒絕
        with self.assertRaises(ValueError):
            DB.register_upload_batch_items(self.ledger, b, [{
                "relative_path": "c/two.pdf", "file_name": "two.pdf", "file_size": 1, "file_mtime_ms": 1,
            }], server_run_id=UB.SERVER_RUN_ID)
        # 既有路徑重送冪等
        res_dup = DB.register_upload_batch_items(self.ledger, b, [item], server_run_id=UB.SERVER_RUN_ID)
        self.assertEqual(res_dup["inserted_count"], 0)
        self.assertEqual(res_dup["registered"][0]["relative_path"], "c/one.pdf")
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        # 封存後新路徑拒收，既有路徑仍冪等
        with self.assertRaises(ValueError):
            DB.register_upload_batch_items(self.ledger, b, [{
                "relative_path": "c/two.pdf", "file_name": "two.pdf", "file_size": 1, "file_mtime_ms": 1,
            }], server_run_id=UB.SERVER_RUN_ID)
        res_sealed_dup = DB.register_upload_batch_items(self.ledger, b, [item], server_run_id=UB.SERVER_RUN_ID)
        self.assertEqual(res_sealed_dup["inserted_count"], 0)
        det = DB.get_upload_batch_detail(self.ledger, b, limit=10)
        self.assertEqual((det["batch"]["total_files"], det["batch"]["manifest_sealed"], det["total"]), (1, True, 1))

    # ---------- D：watch 成功解除校正批次；重啟收斂舊 run 已終結批次；未決 watch 保護 ----------
    def test_D_watch_success_recompute_and_restart_recovery(self):
        self._seed_master()
        good = b"%PDF-1.4 DONE001"
        sha = hashlib.sha256(good).hexdigest()
        # a) watch 解除時明細已成功但批次 running → committed 後批次自動 completed
        b = self._batch(1, "d-success-batch")
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "d/AXI12345678901.pdf", "file_name": "AXI12345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 1, "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        cl = DB.claim_upload_batch_item(self.ledger, b, iid, server_run_id=UB.SERVER_RUN_ID)
        cv = cl["item"]["claim_version"]
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE t_upload_batch_item SET status='success', stage='done', file_sha256=%s, finished_at=now() WHERE ledger_code=%s AND batch_id=%s AND item_id=%s",
                    (sha, self.ledger, b, iid),
                )
            conn.commit()
        DB._watch_upload_commit_unknown(self.ledger, b, iid, cv, [], created_records={})
        rv = DB.resolve_upload_commit_watch(self.ledger, b, iid)
        self.assertEqual(rv["outcome"], "committed")
        self.assertEqual(rv["batch"]["status"], "completed")
        self.assertEqual(rv["batch"]["running_count"], 0)

        # b) 新 Python run 啟動恢復：舊 run 批次無 watch、明細已終結但批次 running → completed
        b2 = self._batch(1, "d-old-run-terminal")
        iid2 = DB.register_upload_batch_items(self.ledger, b2, [{
            "relative_path": "d2/AXI12345678902.pdf", "file_name": "AXI12345678902.pdf",
            "file_size": len(good), "file_mtime_ms": 1, "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b2, expected_total=1)
        c2 = DB.claim_upload_batch_item(self.ledger, b2, iid2, server_run_id=UB.SERVER_RUN_ID)
        DB.mark_upload_batch_item_result(
            self.ledger, b2, iid2, status="success", stage="done", claim_version=c2["item"]["claim_version"],
            file_sha256=sha,
        )
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE t_upload_batch SET status='running', finished_at=NULL WHERE ledger_code=%s AND batch_id=%s", (self.ledger, b2))
            conn.commit()
        DB.recover_stale_upload_batches(self.ledger, "run_restarted_" + secrets.token_hex(4))
        b2_after = DB.get_upload_batch_internal(self.ledger, b2)
        self.assertEqual(b2_after["status"], "completed")
        self.assertEqual(b2_after["total_files"], 1)

        # c) 舊 run running + 未決 watch：重啟不得回收為 interrupted
        b3 = self._batch(1, "d-old-run-watch")
        iid3 = DB.register_upload_batch_items(self.ledger, b3, [{
            "relative_path": "d3/AXI12345678903.pdf", "file_name": "AXI12345678903.pdf",
            "file_size": len(good), "file_mtime_ms": 1, "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b3, expected_total=1)
        c3 = DB.claim_upload_batch_item(self.ledger, b3, iid3, server_run_id=UB.SERVER_RUN_ID)
        DB._watch_upload_commit_unknown(self.ledger, b3, iid3, c3["item"]["claim_version"], [], created_records={})
        locked = threading.Event(); release = threading.Event()
        def hold():
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE t_upload_batch_item SET started_at=now() WHERE ledger_code=%s AND batch_id=%s AND item_id=%s", (self.ledger, b3, iid3))
                locked.set(); release.wait(5); conn.rollback()
        th = threading.Thread(target=hold, daemon=True); th.start(); self.assertTrue(locked.wait(3))
        try:
            with mock.patch.object(DB, "UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS", 80):
                DB.recover_stale_upload_batches(self.ledger, "run_restarted_watch")
            det3 = DB.get_upload_batch_detail(self.ledger, b3, limit=5)
            self.assertEqual(det3["items"][0]["status"], "running", "未決 watch 期間不得回收成 interrupted／可重試")
            self.assertEqual(det3["batch"]["status"], "running")
        finally:
            release.set(); th.join(timeout=5)

    # ---------- D：finalize／seal 先查未決 watch；批次鎖有期限；之後可續接結算 ----------
    def test_D_finalize_seal_precheck_watch_and_bounded_batch_lock(self):
        self._seed_master()
        good = b"%PDF-1.4 LOCK01"
        sha = hashlib.sha256(good).hexdigest()
        b = self._batch(1, "d-finalize-watch")
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "dl/AXI12345678904.pdf", "file_name": "AXI12345678904.pdf",
            "file_size": len(good), "file_mtime_ms": 1, "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        cl = DB.claim_upload_batch_item(self.ledger, b, iid, server_run_id=UB.SERVER_RUN_ID)
        cv = cl["item"]["claim_version"]
        DB._watch_upload_commit_unknown(self.ledger, b, iid, cv, [], created_records={})
        locked = threading.Event(); release = threading.Event()
        def hold_commit():
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE t_upload_batch_item SET status='success', stage='done', file_sha256=%s, finished_at=now() WHERE ledger_code=%s AND batch_id=%s AND item_id=%s",
                        (sha, self.ledger, b, iid),
                    )
                    cur.execute(
                        "UPDATE t_upload_batch SET success_count=1, running_count=0, status='running' WHERE ledger_code=%s AND batch_id=%s",
                        (self.ledger, b),
                    )
                locked.set(); release.wait(5); conn.commit()
        th = threading.Thread(target=hold_commit, daemon=True); th.start(); self.assertTrue(locked.wait(3))
        try:
            with mock.patch.object(DB, "UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS", 80), \
                 mock.patch.object(DB, "UPLOAD_BATCH_LOCK_TIMEOUT_MS", 80):
                t0 = time.monotonic()
                fin = DB.finalize_upload_batch(self.ledger, b)
                e_fin = time.monotonic() - t0
                self.assertLess(e_fin, 0.6, f"finalize 遇未決 watch 不應等待原交易鎖：{e_fin}")
                self.assertTrue(fin.get("pending_verification"))
                self.assertNotEqual(fin.get("status"), "completed")
                t1 = time.monotonic()
                with self.assertRaises(ValueError):
                    DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
                self.assertLess(time.monotonic() - t1, 0.6, "seal 遇未決 watch 應快速回待核對")
        finally:
            release.set(); th.join(timeout=5)
        # 原交易結束後：watch 收斂→自動校正 completed；finalize 再呼叫亦可
        rv = DB.resolve_upload_commit_watch(self.ledger, b, iid)
        self.assertEqual(rv["outcome"], "committed")
        self.assertEqual(rv["batch"]["status"], "completed")
        fin2 = DB.finalize_upload_batch(self.ledger, b)
        self.assertEqual(fin2["status"], "completed")

        # 無 watch 但批次列被其他交易鎖住：finalize/seal 均應有界
        b2 = self._batch(1, "d-lock-bound", sealed=True)
        held = threading.Event(); done = threading.Event()
        def hold_batch():
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE t_upload_batch SET updated_at=now() WHERE ledger_code=%s AND batch_id=%s", (self.ledger, b2))
                held.set(); done.wait(5); conn.rollback()
        th2 = threading.Thread(target=hold_batch, daemon=True); th2.start(); self.assertTrue(held.wait(3))
        try:
            with mock.patch.object(DB, "UPLOAD_BATCH_LOCK_TIMEOUT_MS", 80):
                t2 = time.monotonic()
                fin_b = DB.finalize_upload_batch(self.ledger, b2)
                self.assertLess(time.monotonic() - t2, 0.6)
                self.assertTrue(fin_b.get("pending_verification"))
                t3 = time.monotonic()
                with self.assertRaises(ValueError):
                    DB.seal_upload_batch_manifest(self.ledger, b2, expected_total=1)
                self.assertLess(time.monotonic() - t3, 0.6)
        finally:
            done.set(); th2.join(timeout=5)

    # ---------- M：大量補列線性成本與去重 ----------
    def test_M_large_rebind_confirmation_linear_and_dedup(self):
        n = 8000
        b = self._batch(n, "m-large", sealed=False)
        rid = UB.create_rebind_browser_session(self.ledger, b)["rebind_id"]
        cands = [{
            "relative_path": f"bulk/{i:05d}.pdf", "file_name": f"{i:05d}.pdf",
            "file_size": 1, "file_mtime_ms": 1, "file_sha256": "a" * 64,
        } for i in range(n)]
        UB.append_rebind_browser_candidates(rid, b, cands, complete=True)
        m = UB.match_rebind_browser_session(self.ledger, b, rid, offset=0, limit=0, changed_limit=0, unregistered_limit=0)
        self.assertEqual(m["unregistered_total"], n)
        paths = [c["relative_path"] for c in UB.REBIND_SESSIONS.get(rid)["unregistered_candidates"]]
        self.assertEqual(len(paths), n)
        # 重複路徑也需去重且保持線性；timed 含 8000 路徑確認
        timed_paths = paths + paths[:100]
        t0 = time.monotonic()
        res = UB.register_rebind_missing(self.ledger, b, rid, timed_paths)
        elapsed = time.monotonic() - t0
        self.assertEqual(len(res["registered"]), n)
        self.assertEqual(res["inserted_count"], n)
        self.assertTrue(res["batch"]["manifest_sealed"])
        self.assertEqual(res["batch"]["total_files"], n)
        self.assertLess(elapsed, 10.0, f"8000 筆補列不應為平方級（實測 {elapsed:.2f}s）")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_upload_batch_item WHERE ledger_code=%s AND batch_id=%s", (self.ledger, b))
                self.assertEqual(int(cur.fetchone()["c"]), n)


if __name__ == "__main__":
    unittest.main()
