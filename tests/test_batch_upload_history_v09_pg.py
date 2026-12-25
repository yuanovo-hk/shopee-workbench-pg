#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v09 審查修正 PostgreSQL 實庫隔離整合測試（V09-01 / V09-02 / V09-03 / V09-08 / V09-10）。"""
from __future__ import annotations

import hashlib
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest import mock

import income_sheets as IS
import pg_db as DB
import wb_cache as WC
import wb_upload_batch as UB
import workbench_server as SRV
from tests.test_batch_upload_history import _make_income_xlsx
from tests.test_batch_upload_history_v06_pg import TestBatchUploadV06PG as _V06Base


_cls_setup = _V06Base.setUpClass.__func__
_cls_teardown = _V06Base.tearDownClass.__func__
_inst_setup = _V06Base.setUp
_inst_teardown = _V06Base.tearDown
_inst_seed_master = _V06Base._seed_master
_inst_batch = _V06Base._batch
_inst_make_tax_pdf = _V06Base._make_tax_pdf
del _V06Base


class TestBatchUploadV09PG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        return _cls_setup(cls)

    @classmethod
    def tearDownClass(cls):
        return _cls_teardown(cls)

    def setUp(self):
        _inst_setup(self)
        p_dsn = mock.patch.object(DB, "pg_dsn", return_value=self.iso_dsn)
        p_dsn.start()
        self._patches.append(p_dsn)

    tearDown = _inst_teardown
    _seed_master = _inst_seed_master
    _batch = _inst_batch
    _make_tax_pdf = _inst_make_tax_pdf

    def _count_rows(self, pg_table: str) -> int:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) AS c FROM {pg_table} WHERE ledger_code = %s", (self.ledger,))
                return int(cur.fetchone()["c"])

    def test_v09_01_pg_advisory_lock_protects_live_process_and_recovers_dead_or_expired(self):
        self._seed_master()
        run_a = "run_proc_A_" + secrets.token_hex(4)
        run_b = "run_proc_B_" + secrets.token_hex(4)
        self.addCleanup(DB.release_server_run_lock)

        # 行程 A 以獨立長連線持有 PostgreSQL session 諮詢鎖
        self.assertTrue(DB.acquire_server_run_lock(self.ledger, run_a))

        bid = self._batch(3, "v0901-live")
        items_in = [
            {"relative_path": f"a/f{i}.pdf", "file_name": f"f{i}.pdf", "file_size": 100 + i, "file_mtime_ms": 10 + i, "report_kind": "tax"}
            for i in range(3)
        ]
        reg = DB.register_upload_batch_items(self.ledger, bid, items_in, server_run_id=run_a)
        DB.seal_upload_batch_manifest(self.ledger, bid, expected_total=3)
        ids = {r["relative_path"]: r["item_id"] for r in reg["registered"]}
        c0 = DB.claim_upload_batch_item(self.ledger, bid, ids["a/f0.pdf"], server_run_id=run_a, lease_seconds=120)
        self.assertTrue(c0["claimed"])
        cv0 = c0["item"]["claim_version"]

        # 驗證 close_pool() 不會釋放獨立長連線的行程諮詢鎖
        DB.close_pool()
        self.assertIsNotNone(DB._SERVER_RUN_LOCK_CONN)
        self.assertFalse(DB._SERVER_RUN_LOCK_CONN.closed)

        # 行程 B 執行啟動復原與歷史查詢：行程 A 仍存活，不得中斷其 running 或 pending 明細
        rec_b = DB.recover_stale_upload_batches(self.ledger, run_b)
        self.assertEqual(rec_b, 0)
        lst_b = DB.list_upload_batches(self.ledger, limit=10, offset=0, current_run_id=run_b)
        b_snap = next(x for x in lst_b["items"] if x["batch_id"] == bid)
        self.assertEqual(b_snap["status"], "running")
        self.assertEqual(b_snap["running_count"], 1)
        self.assertEqual(b_snap["pending_count"], 2)
        self.assertEqual(b_snap["interrupted_count"], 0)

        # 行程 A 活躍 worker 可正常回報成功，不吃 StaleClaimError
        done0 = DB.mark_upload_batch_item_result(
            self.ledger, bid, ids["a/f0.pdf"], status="success", stage="done", claim_version=cv0,
            file_sha256="a" * 64,
        )
        self.assertEqual(done0["item"]["status"], "success")

        # 模擬行程 A 仍存活但單筆明細租約逾時：僅該逾時明細被回收為 interrupted，其餘 pending 不受影響
        c1 = DB.claim_upload_batch_item(self.ledger, bid, ids["a/f1.pdf"], server_run_id=run_a, lease_seconds=120)
        self.assertTrue(c1["claimed"])
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE t_upload_batch_item SET lease_expires_at = now() - interval '5 seconds' WHERE ledger_code = %s AND item_id = %s",
                    (self.ledger, ids["a/f1.pdf"]),
                )
            conn.commit()
        rec_exp = DB.recover_stale_upload_batches(self.ledger, run_b)
        self.assertEqual(rec_exp, 1)
        det_exp = DB.get_upload_batch_detail(self.ledger, bid, limit=10)
        by_rel = {x["relative_path"]: x["status"] for x in det_exp["items"]}
        self.assertEqual(by_rel["a/f0.pdf"], "success")
        self.assertEqual(by_rel["a/f1.pdf"], "interrupted")
        self.assertEqual(by_rel["a/f2.pdf"], "pending")
        self.assertEqual(det_exp["batch"]["status"], "running")

        # 行程 A 釋放／結束後，行程 B 執行復原才將殘留 pending 標記為 interrupted
        DB.release_server_run_lock()
        rec_dead = DB.recover_stale_upload_batches(self.ledger, run_b)
        self.assertEqual(rec_dead, 1)
        det_dead = DB.get_upload_batch_detail(self.ledger, bid, limit=10)
        by_rel_dead = {x["relative_path"]: x["status"] for x in det_dead["items"]}
        self.assertEqual(by_rel_dead["a/f2.pdf"], "interrupted")
        self.assertEqual(det_dead["batch"]["status"], "interrupted")

    def test_v09_02_pg_missing_table_fields_blocks_settlement_and_income_adj_no_orphans(self):
        self._seed_master()
        stl_raw = b"%PDF-1.4\n%settlement-v0902\n"
        stl_fields = {
            "賣場帳號": "shop_alpha",
            "蝦皮帳號": "shop_alpha",
            "銷帳序號": "STL20261201",
            "對帳區間": "2026/12/01~2026/12/31",
            "買家支付商品金額A": 1000,
            "買家支付運費金額B": 60,
            "買家退款金額C": 0,
            "賣場優惠券D": 0,
            "合計總金額": 1060,
            "非當月個案調整E": 0,
            "應開立發票金額": 1060,
            "銷售金額未稅": 1010,
            "營業稅": 50,
            "發票筆數": 1,
            "服務費總金額": 50,
        }
        stl_details = [
            {"類型": "一般訂單", "訂單編號": "ORDSTL2026120001", "對帳月份": "2026-12", "買家支付商品金額": 1000, "買家支付運費金額": 60, "買家退款金額": 0, "賣場優惠券": 0},
        ]

        # 1) 缺 table_fields.json 時，批次對帳單寫入前拒絕，不留表頭也不留孤兒明細
        b_stl = self._batch(1, "v0902-stl")
        iid_stl = DB.register_upload_batch_items(self.ledger, b_stl, [{
            "relative_path": "stl/shop_alpha_202612.pdf", "file_name": "shop_alpha_202612.pdf",
            "file_size": len(stl_raw), "file_mtime_ms": 1, "report_kind": "settlement",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b_stl, expected_total=1)

        with mock.patch.object(DB, "_FIELDS_CATALOG", {}), \
             mock.patch.object(UB, "_parse_settlement_pdf_single", return_value=(dict(stl_fields), list(stl_details), [], "coord")), \
             mock.patch("field_validate.validate", return_value=(True, [])):
            res_stl = UB.process_upload_item(self.ledger, b_stl, iid_stl, raw_bytes=stl_raw)
        self.assertEqual(res_stl["status"], "failed")
        self.assertIn("table_fields.json", res_stl["item"]["last_error"])
        self.assertEqual(self._count_rows("t_10_settlement"), 0)
        self.assertEqual(self._count_rows("t_11_settlement_detail"), 0)

        # 恢復 table_fields.json 後重試成功，再重傳同份正確辨識為 duplicate（不誤判 cross_parent_order_conflict）
        with mock.patch.object(UB, "_parse_settlement_pdf_single", return_value=(dict(stl_fields), list(stl_details), [], "coord")), \
             mock.patch("field_validate.validate", return_value=(True, [])):
            res_ok = UB.process_upload_item(self.ledger, b_stl, iid_stl, raw_bytes=stl_raw, is_retry=True)
            self.assertIn(res_ok["status"], ("success", "needs_review"))
            self.assertEqual(self._count_rows("t_10_settlement"), 1)
            self.assertEqual(self._count_rows("t_11_settlement_detail"), 1)
            b_stl2 = self._batch(1, "v0902-stl-dup")
            iid_stl2 = DB.register_upload_batch_items(self.ledger, b_stl2, [{
                "relative_path": "stl/shop_alpha_202612.pdf", "file_name": "shop_alpha_202612.pdf",
                "file_size": len(stl_raw), "file_mtime_ms": 2, "report_kind": "settlement",
            }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
            DB.seal_upload_batch_manifest(self.ledger, b_stl2, expected_total=1)
            res_dup = UB.process_upload_item(self.ledger, b_stl2, iid_stl2, raw_bytes=stl_raw)
            self.assertEqual(res_dup["status"], "duplicate")
            self.assertNotEqual(
                ((res_dup.get("item") or {}).get("review_data") or {}).get("reason"),
                "cross_parent_order_conflict",
            )

        # 2) 缺 table_fields.json 時，批次進帳（含 Adjustment／Adjustment Detail）與舊入口皆拒絕且零孤兒列
        with tempfile.TemporaryDirectory() as td:
            inc_path = Path(td) / "income_v0902.xlsx"
            _make_income_xlsx(inc_path, acct="shop_alpha", start="2026/12/01", end="2026/12/31", n_rows=2)
            inc_raw = inc_path.read_bytes()

            b_inc = self._batch(1, "v0902-inc")
            iid_inc = DB.register_upload_batch_items(self.ledger, b_inc, [{
                "relative_path": "inc/income_v0902.xlsx", "file_name": "income_v0902.xlsx",
                "file_size": len(inc_raw), "file_mtime_ms": 3, "report_kind": "income",
            }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
            DB.seal_upload_batch_manifest(self.ledger, b_inc, expected_total=1)
            with mock.patch.object(DB, "_FIELDS_CATALOG", {}):
                res_inc = UB.process_upload_item(self.ledger, b_inc, iid_inc, raw_bytes=inc_raw)
            self.assertEqual(res_inc["status"], "failed")
            self.assertIn("table_fields.json", res_inc["item"]["last_error"])
            for pgt in ("t_income_summary", "t_income", "t_service_fee", "t_adjustment", "t_adjustment_detail"):
                self.assertEqual(self._count_rows(pgt), 0, f"缺目錄拒絕後 {pgt} 不得殘留孤兒列")

            # 舊入口 income_sheets.collect(commit=True) 與 workbench_server.xlsx_ingest(commit=True) 亦拒絕且零殘留
            tis = {
                "Summary": "Summary", "Income": "Income", "Service Fee Details": "Service Fee Details",
                "Adjustment": "Adjustment", "Adjustment Detail": "Adjustment Detail",
            }
            with mock.patch.object(DB, "_FIELDS_CATALOG", {}):
                with self.assertRaises(ValueError):
                    IS.collect([str(inc_path)], self.ledger, tis, commit=True)
                with self.assertRaises(ValueError):
                    SRV.xlsx_ingest([str(inc_path)], commit=True)
            for pgt in ("t_income_summary", "t_income", "t_service_fee", "t_adjustment", "t_adjustment_detail"):
                self.assertEqual(self._count_rows(pgt), 0, f"舊入口缺目錄拒絕後 {pgt} 不得殘留孤兒列")

    def test_v09_03_pg_concurrent_tax_uploads_single_flight_and_cache_preserved(self):
        self._seed_master()
        WC._cache_clear()
        self.addCleanup(WC._cache_clear)

        n_files = 12
        bid = self._batch(n_files, "v0903-tax-conc")
        pdfs = [self._make_tax_pdf(f"AXI9300000{i:04d}") for i in range(n_files)]
        reg = DB.register_upload_batch_items(
            self.ledger,
            bid,
            [
                {
                    "relative_path": f"tax/AXI9300000{i:04d}.pdf",
                    "file_name": f"AXI9300000{i:04d}.pdf",
                    "file_size": len(pdfs[i]),
                    "file_mtime_ms": 100 + i,
                    "report_kind": "tax",
                }
                for i in range(n_files)
            ],
            server_run_id=UB.SERVER_RUN_ID,
        )
        DB.seal_upload_batch_manifest(self.ledger, bid, expected_total=n_files)
        iids = [r["item_id"] for r in reg["registered"]]

        real_company_index = UB.TR.company_index
        comp_calls = {"n": 0}
        comp_lock = threading.Lock()

        def counting_company_index(ledger):
            with comp_lock:
                comp_calls["n"] += 1
            return real_company_index(ledger)

        barrier = threading.Barrier(4)
        errs = []
        statuses = []
        st_lock = threading.Lock()

        def worker(worker_idx):
            try:
                barrier.wait(timeout=5.0)
                for idx in range(worker_idx, n_files, 4):
                    r = UB.process_upload_item(self.ledger, bid, iids[idx], raw_bytes=pdfs[idx])
                    with st_lock:
                        statuses.append(r["status"])
            except Exception as exc:
                with st_lock:
                    errs.append(repr(exc))

        with mock.patch.object(UB.TR, "company_index", side_effect=counting_company_index):
            ts = [threading.Thread(target=worker, args=(w,)) for w in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(timeout=60.0)

        self.assertEqual(errs, [])
        self.assertEqual(len(statuses), n_files)
        self.assertTrue(all(s == "success" for s in statuses), statuses)
        self.assertEqual(self._count_rows("t_12_tax"), n_files)
        self.assertEqual(comp_calls["n"], 1, "4 執行緒冷啟併發且每筆清 tax 快取，01 公司僅應掃描 1 次")

    def test_v09_08_pg_ilike_wildcards_escaped_literally(self):
        b1 = self._batch(4, "shop_a_100%_dir\\x")
        b2 = self._batch(1, "shopXa_1000_dirx")
        DB.register_upload_batch_items(self.ledger, b1, [
            {"relative_path": "d/shop_a.pdf", "file_name": "shop_a.pdf", "file_size": 10, "file_mtime_ms": 1, "report_kind": "settlement"},
            {"relative_path": "d/shopXa.pdf", "file_name": "shopXa.pdf", "file_size": 10, "file_mtime_ms": 2, "report_kind": "settlement"},
            {"relative_path": "d/100%_fee.xlsx", "file_name": "100%_fee.xlsx", "file_size": 10, "file_mtime_ms": 3, "report_kind": "income"},
            {"relative_path": "d/1000_fee.xlsx", "file_name": "1000_fee.xlsx", "file_size": 10, "file_mtime_ms": 4, "report_kind": "income"},
        ], server_run_id=UB.SERVER_RUN_ID)
        DB.seal_upload_batch_manifest(self.ledger, b1, expected_total=4)
        DB.register_upload_batch_items(self.ledger, b2, [
            {"relative_path": "d/a\\b.pdf", "file_name": "a\\b.pdf", "file_size": 10, "file_mtime_ms": 5, "report_kind": "settlement"},
        ], server_run_id=UB.SERVER_RUN_ID)
        DB.seal_upload_batch_manifest(self.ledger, b2, expected_total=1)

        # 明細搜尋：shop_a 不誤配 shopXa；100% 不誤配 1000；反斜線可字面命中
        det_u = DB.get_upload_batch_detail(self.ledger, b1, q="shop_a")
        self.assertEqual([x["file_name"] for x in det_u["items"]], ["shop_a.pdf"])
        self.assertEqual(det_u["total"], 1)

        det_p = DB.get_upload_batch_detail(self.ledger, b1, q="100%")
        self.assertEqual([x["file_name"] for x in det_p["items"]], ["100%_fee.xlsx"])
        self.assertEqual(det_p["total"], 1)

        det_bs = DB.get_upload_batch_detail(self.ledger, b2, q="a\\b")
        self.assertEqual([x["file_name"] for x in det_bs["items"]], ["a\\b.pdf"])
        self.assertEqual(det_bs["total"], 1)

        # 批次列表搜尋：含 _、%、\ 皆不誤配
        lst_u = DB.list_upload_batches(self.ledger, q="shop_a")
        self.assertEqual([x["batch_id"] for x in lst_u["items"]], [b1])
        lst_p = DB.list_upload_batches(self.ledger, q="100%")
        self.assertEqual([x["batch_id"] for x in lst_p["items"]], [b1])
        lst_bs = DB.list_upload_batches(self.ledger, q="dir\\x")
        self.assertEqual([x["batch_id"] for x in lst_bs["items"]], [b1])

    def test_v10_01_pg_terminated_lock_conn_protected_by_active_lease_and_self_heals(self):
        import time

        self._seed_master()
        run_a = "run_v10_A_" + secrets.token_hex(4)
        run_b = "run_v10_B_" + secrets.token_hex(4)
        self.addCleanup(DB.release_server_run_lock)

        self.assertTrue(DB.acquire_server_run_lock(self.ledger, run_a))
        with DB._SERVER_RUN_LOCK_CONN.cursor() as cur:
            cur.execute("SELECT pg_backend_pid() AS pid")
            lock_pid_1 = int(cur.fetchone()["pid"])

        bid = self._batch(3, "v1001-lock-drop")
        reg = DB.register_upload_batch_items(
            self.ledger,
            bid,
            [
                {"relative_path": f"v10/f{i}.pdf", "file_name": f"f{i}.pdf", "file_size": 100 + i, "file_mtime_ms": 1 + i, "report_kind": "tax"}
                for i in range(3)
            ],
            server_run_id=run_a,
        )
        DB.seal_upload_batch_manifest(self.ledger, bid, expected_total=3)
        ids = {r["relative_path"]: r["item_id"] for r in reg["registered"]}
        c0 = DB.claim_upload_batch_item(self.ledger, bid, ids["v10/f0.pdf"], server_run_id=run_a, lease_seconds=120)
        self.assertTrue(c0["claimed"])
        cv0 = c0["item"]["claim_version"]

        # 刻意以 pg_terminate_backend 切斷行程 A 的諮詢鎖長連線（模擬 PG 閃斷）
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_terminate_backend(%s)", (lock_pid_1,))
            conn.commit()
        time.sleep(0.15)

        # 1) 即使鎖連線已斷，行程 A 仍有有效 120s 租約，行程 B 執行啟動復原絕不可誤殺活躍批次與 pending
        rec_b = DB.recover_stale_upload_batches(self.ledger, run_b)
        self.assertEqual(rec_b, 0)
        det1 = DB.get_upload_batch_detail(self.ledger, bid, limit=10)
        by_rel1 = {x["relative_path"]: x["status"] for x in det1["items"]}
        self.assertEqual(det1["batch"]["status"], "running")
        self.assertEqual(by_rel1["v10/f0.pdf"], "running")
        self.assertEqual(by_rel1["v10/f1.pdf"], "pending")
        self.assertEqual(by_rel1["v10/f2.pdf"], "pending")

        # 2) 行程 A 呼叫 renew_upload_item_lease 時自動偵測斷線並自癒重取同一 run_a 諮詢鎖
        self.assertTrue(DB.renew_upload_item_lease(self.ledger, bid, ids["v10/f0.pdf"], cv0))
        self.assertIsNotNone(DB._SERVER_RUN_LOCK_CONN)
        with DB._SERVER_RUN_LOCK_CONN.cursor() as cur:
            cur.execute("SELECT pg_backend_pid() AS pid")
            lock_pid_2 = int(cur.fetchone()["pid"])
        self.assertNotEqual(lock_pid_2, lock_pid_1, "續約後應已建立全新長連線並重取鎖")

        # 行程 A 完成 f0（暫時無 running 明細，僅剩 pending），因鎖已自癒，行程 B 仍不得誤中斷
        DB.mark_upload_batch_item_result(
            self.ledger, bid, ids["v10/f0.pdf"], status="success", stage="done", claim_version=cv0, file_sha256="a" * 64,
        )
        self.assertEqual(DB.recover_stale_upload_batches(self.ledger, run_b), 0)

        # 3) 再次切斷鎖連線並重置節流時間，驗證 claim_upload_batch_item 亦可自癒重取鎖
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_terminate_backend(%s)", (lock_pid_2,))
            conn.commit()
        time.sleep(0.15)
        DB._SERVER_RUN_LOCK_LAST_HEAL_TS = 0.0
        c1 = DB.claim_upload_batch_item(self.ledger, bid, ids["v10/f1.pdf"], server_run_id=run_a, lease_seconds=120)
        self.assertTrue(c1["claimed"])
        with DB._SERVER_RUN_LOCK_CONN.cursor() as cur:
            cur.execute("SELECT pg_backend_pid() AS pid")
            lock_pid_3 = int(cur.fetchone()["pid"])
        self.assertNotEqual(lock_pid_3, lock_pid_2, "認領後應已自癒重連並重取諮詢鎖")

    def test_v10_02_pg_is_server_run_alive_xact_lock_zero_leak_after_rollback(self):
        dead_run = "run_dead_xact_" + secrets.token_hex(4)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                alive = DB.is_server_run_alive(cur, self.ledger, dead_run, current_run_id="run_probe_caller")
                self.assertFalse(alive)
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*) AS c
                    FROM pg_locks
                    WHERE pid = pg_backend_pid()
                      AND locktype = 'advisory'
                    """
                )
                leaked = int(cur.fetchone()["c"])
            conn.rollback()
        self.assertEqual(leaked, 0, "pg_try_advisory_xact_lock 於 rollback 後必須零殘留")

    def test_v11_01_pg_create_upload_batch_heals_after_startup_blip_and_protects_pending(self):
        self._seed_master()
        run_a = "run_v11_A_" + secrets.token_hex(4)
        run_b = "run_v11_B_" + secrets.token_hex(4)
        DB.release_server_run_lock()
        self.addCleanup(DB.release_server_run_lock)

        # 模擬啟動時取得諮詢鎖短暫失敗（meta 已記住 run_a，但 _SERVER_RUN_LOCK_CONN 為 None）
        with mock.patch.object(DB.psycopg, "connect", side_effect=OSError("startup pg blip")):
            with self.assertRaises(OSError):
                DB.acquire_server_run_lock(self.ledger, run_a)
        self.assertIsNone(DB._SERVER_RUN_LOCK_CONN)

        # 呼叫 create_upload_batch 即自癒取得真實 PG16 諮詢鎖，保護尚未 claim 的純 pending 批次
        DB._SERVER_RUN_LOCK_LAST_HEAL_TS = 0.0
        b = DB.create_upload_batch(
            self.ledger,
            source_mode="remote_http",
            source_label="v1101-pending",
            expected_total=2,
            manifest_sealed=False,
            server_run_id=run_a,
        )
        self.assertIsNotNone(DB._SERVER_RUN_LOCK_CONN)
        self.assertFalse(DB._SERVER_RUN_LOCK_CONN.closed)
        DB.register_upload_batch_items(
            self.ledger,
            b["batch_id"],
            [
                {"relative_path": "p/1.pdf", "file_name": "1.pdf", "file_size": 10, "file_mtime_ms": 1, "report_kind": "tax"},
                {"relative_path": "p/2.pdf", "file_name": "2.pdf", "file_size": 10, "file_mtime_ms": 2, "report_kind": "tax"},
            ],
            server_run_id=run_a,
        )
        # 行程 B 執行復原：因 create_upload_batch 已補鎖，純 pending 批次不可被誤中斷
        self.assertEqual(DB.recover_stale_upload_batches(self.ledger, run_b), 0)
        det = DB.get_upload_batch_detail(self.ledger, b["batch_id"], limit=10)
        self.assertEqual(det["batch"]["status"], "running")
        self.assertEqual([x["status"] for x in det["items"]], ["pending", "pending"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
