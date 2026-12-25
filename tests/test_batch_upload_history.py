#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""大量報表批次上傳：純邏輯／前端無關單元測試（不需資料庫）。

資料庫交易、併發、關帳、附件與 HTTP 端到端測試位於
tests/test_batch_upload_history_pg_isolated.py（獨立拋棄式 PostgreSQL 執行）。
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pg_db as DB
import wb_upload_batch as UB


def _make_wallet_xlsx(path, acct="shop_alpha", start="2026/12/01", end="2026/12/10", n_rows=5, file_name=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Transaction Report"
    ws.cell(6, 1, "蝦皮帳號(賣家)"); ws.cell(6, 2, acct)
    ws.cell(7, 1, "開始日期"); ws.cell(7, 2, start)
    ws.cell(8, 1, "結束日期"); ws.cell(8, 2, end)
    ws.cell(12, 1, "進帳總計"); ws.cell(12, 5, 0); ws.cell(12, 6, "TWD"); ws.cell(12, 7, 0)
    ws.cell(13, 1, "支出總計"); ws.cell(13, 5, -100 * n_rows); ws.cell(13, 7, n_rows)
    headers = ["交易日期", "交易類型", "描述", "訂單編號", "進帳/支出", "金額", "狀態", "損益", "待調整金額"]
    for ci, h in enumerate(headers, start=1):
        ws.cell(18, ci, h)
    for i in range(n_rows):
        r = 19 + i
        ws.cell(r, 1, f"{start} 10:{i % 60:02d}:00")
        ws.cell(r, 2, "撥款")
        ws.cell(r, 3, f"訂單 {i+1}")
        ws.cell(r, 4, f"ORDW{i+1:06d}")
        ws.cell(r, 5, "支出")
        ws.cell(r, 6, -100)
        ws.cell(r, 7, "已完成")
        ws.cell(r, 8, 0)
        ws.cell(r, 9, 0)
    wb.save(path)
    wb.close()


def _make_income_xlsx(path, acct="shop_alpha", start="2026/12/01", end="2026/12/31", n_rows=5):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.cell(6, 1, "賣家帳號"); ws.cell(6, 2, acct)
    ws.cell(7, 1, "銀行帳號的姓名"); ws.cell(7, 2, "測試戶名")
    ws.cell(8, 1, "您綁定的銀行帳號"); ws.cell(8, 2, "123456789")
    ws.cell(9, 1, "銀行名稱"); ws.cell(9, 2, "玉山銀行")
    ws.cell(10, 1, "從"); ws.cell(10, 2, start)
    ws.cell(11, 1, "至"); ws.cell(11, 2, end)
    ws.cell(12, 2, "商品原價"); ws.cell(12, 3, 1000 * n_rows)
    ws.cell(13, 2, "成交手續費"); ws.cell(13, 3, -50 * n_rows)
    ws.cell(20, 1, "1.營業額總計"); ws.cell(20, 4, 1000 * n_rows)
    ws.cell(21, 1, "2.總花費"); ws.cell(21, 4, -50 * n_rows)
    ws.cell(22, 1, "3.全部入帳金額"); ws.cell(22, 4, 950 * n_rows)

    wi = wb.create_sheet("Income")
    wi_hdr = ["序號", "訂單編號", "買家帳號", "訂單成立日期", "錢包入帳日期", "商品原價", "成交手續費", "錢包入帳金額"]
    for ci, h in enumerate(wi_hdr, start=1):
        wi.cell(6, ci, h)
    for i in range(n_rows):
        r = 7 + i
        wi.cell(r, 1, i + 1)
        wi.cell(r, 2, f"ORDI{start.replace('/', '')}{i+1:05d}")
        wi.cell(r, 3, f"buyer_{i+1}")
        wi.cell(r, 4, start)
        wi.cell(r, 5, end)
        wi.cell(r, 6, 1000)
        wi.cell(r, 7, -50)
        wi.cell(r, 8, 950)

    wf = wb.create_sheet("Service Fee Details")
    wf.cell(2, 1, "序號"); wf.cell(2, 2, "訂單編號"); wf.cell(2, 3, "免運補貼方案(長期版) 7% 服務費")
    for i in range(n_rows):
        r = 3 + i
        wf.cell(r, 1, i + 1)
        wf.cell(r, 2, f"ORDI{start.replace('/', '')}{i+1:05d}")
        wf.cell(r, 3, -20)

    wa = wb.create_sheet("Adjustment")
    wa.cell(2, 1, "累計帳款調整"); wa.cell(2, 2, -10)
    wa.cell(5, 1, "序號"); wa.cell(5, 2, "撥款日期(帳款調整)"); wa.cell(5, 3, "調整種類描述")
    wa.cell(5, 4, "調整原因"); wa.cell(5, 5, "金額"); wa.cell(5, 6, "相關訂單編號"); wa.cell(5, 7, "錢包入帳日期")
    wa.cell(6, 1, 1); wa.cell(6, 2, end); wa.cell(6, 3, "運費調整"); wa.cell(6, 4, "補扣"); wa.cell(6, 5, -10)
    wa.cell(6, 6, f"ORDI{start.replace('/', '')}00001"); wa.cell(6, 7, end)

    wb.save(path)
    wb.close()


class TestBatchUploadPureUnit(unittest.TestCase):
    def test_1_manifest_100k_segmented_leases_bounds_security_and_invalid_entries(self):
        mgr = UB.FolderSessionManager()
        entries = [
            {
                "relative_path": f"root/seg{i % 500}/sub{i}/same.pdf",
                "file_name": "same.pdf",
                "file_size": 100 + i,
                "file_mtime_ns": 1_700_000_000_000_000_000 + i,
                "file_mtime_ms": 1_700_000_000_000 + i,
                "file_fingerprint": f"{100 + i}:{1_700_000_000_000 + i}",
                "report_kind": "settlement",
            }
            for i in range(100_000)
        ]
        info = mgr.create_session_from_entries(str(Path(tempfile.gettempdir())), "十萬測試", entries)
        sid = info["session_id"]
        try:
            self.assertEqual(info["total_files"], 100_000)
            seg1 = mgr.get_segment(sid, offset=55_000, limit=200)
            seg2 = mgr.get_segment(sid, offset=99_999, limit=200)
            self.assertEqual(len(seg1["items"]), 200)
            self.assertEqual(seg1["items"][0]["relative_path"], "root/seg0/sub55000/same.pdf")
            self.assertEqual(len(seg2["items"]), 1)
            lease_id, tokens = mgr.acquire_segment_lease(sid, [x["relative_path"] for x in seg1["items"]])
            self.assertEqual(len(tokens), 200)
            self.assertEqual(mgr.active_lease_key_count(), 200)
            self.assertTrue(mgr.release_segment_lease(lease_id))
            self.assertEqual(mgr.active_lease_key_count(), 0)
        finally:
            mgr.close_session(sid)

        # 真實資料夾：空 PDF 等掃描失敗須完整保留於 invalid_entries，供建立永久 failed 歷史
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "selected"
            (root / "sub").mkdir(parents=True)
            (root / "empty.pdf").write_bytes(b"")
            (root / "ok.xlsx").write_bytes(b"not-empty")
            (root / "note.txt").write_bytes(b"ignored")
            (root / "sub" / "bad..name.pdf").write_bytes(b"data")
            res = mgr.create_session(str(root))
            sid2 = res["session_id"]
            sess = mgr.get_session(sid2)
            try:
                self.assertEqual(res["total_files"], 1)
                self.assertEqual(res["invalid_count"], 2)
                reasons = {x["file_name"]: x["reason"] for x in sess["invalid_entries"]}
                self.assertIn("empty.pdf", reasons)
                self.assertIn("空檔", reasons["empty.pdf"])
                self.assertTrue(any("bad" in k for k in reasons))
                self.assertEqual(sess["skipped_summary"]["ignored"], 1)
                # TOCTOU：選取後檔案被改動 → 授權讀取必須拒絕
                f_ok = root / "ok.xlsx"
                entry = mgr.get_entry(sid2, "selected/ok.xlsx")
                self.assertIsNotNone(entry)
                lease2, toks = mgr.acquire_segment_lease(sid2, ["selected/ok.xlsx"])
                f_ok.write_bytes(b"changed-content")
                with self.assertRaises(ValueError):
                    mgr.read_leased_file(lease2, next(iter(toks.values())), expected_rel_path="selected/ok.xlsx")
                mgr.release_segment_lease(lease2)
            finally:
                mgr.close_session(sid2)

        # 路徑穿越／磁碟機／空位元組一律拒絕
        for bad in ("../a.pdf", "root/../../x.pdf", "C:/x.pdf", "root/a\x00b.pdf", "", "root/./x.pdf"):
            with self.assertRaises(ValueError):
                UB.normalize_relative_path(bad)

        # 總量上限：超過上限時淘汰最舊會話，不無限累積記憶體
        mgr2 = UB.FolderSessionManager()
        with mock.patch.object(UB, "_MAX_TOTAL_SESSION_ENTRIES", 5):
            s1 = mgr2.create_session_from_entries("", "a", entries[:3])
            s2 = mgr2.create_session_from_entries("", "b", entries[:3])
            try:
                self.assertIsNone(mgr2.get_session(s1["session_id"]))
                self.assertIsNotNone(mgr2.get_session(s2["session_id"]))
            finally:
                mgr2.close_session(s1["session_id"])
                mgr2.close_session(s2["session_id"])

    def test_2_single_pass_xlsx_open_once_and_income_header_error(self):
        with tempfile.TemporaryDirectory() as td:
            wp = Path(td) / "wallet.xlsx"
            ip = Path(td) / "income.xlsx"
            _make_wallet_xlsx(wp, n_rows=4)
            _make_income_xlsx(ip, n_rows=3)
            real_load = openpyxl.load_workbook
            calls = []

            def counting_load(*args, **kwargs):
                calls.append(1)
                return real_load(*args, **kwargs)

            with mock.patch.object(UB.openpyxl, "load_workbook", side_effect=counting_load):
                kind, payload, err = UB.parse_xlsx_single_pass(str(wp))
            self.assertEqual(kind, "wallet")
            self.assertIsNone(err)
            self.assertEqual(len(calls), 1)
            self.assertEqual(payload["賣家帳號"], "shop_alpha")
            self.assertEqual(len(payload["rows"]), 4)

            calls.clear()
            with mock.patch.object(UB.openpyxl, "load_workbook", side_effect=counting_load):
                kind, payload, err = UB.parse_xlsx_single_pass(str(ip))
            self.assertEqual(kind, "income")
            self.assertIsNone(err)
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(payload["sheets"]["income"]), 3)
            self.assertNotIn("income_err", payload["sheets"])

            # Income 表頭欄名錯誤：必須回報 income_err 供流程於寫入前攔截
            bad = Path(td) / "income_bad_header.xlsx"
            wb = openpyxl.load_workbook(ip)
            wb["Income"].cell(6, 2, "錯誤欄名")
            wb.save(bad)
            wb.close()
            kind, payload, err = UB.parse_xlsx_single_pass(str(bad))
            self.assertEqual(kind, "income")
            self.assertIn("income_err", payload["sheets"])

    def test_3_sanitize_error_and_formula_guard(self):
        raw = (
            "Traceback (most recent call last):\n"
            '  File "C:\\\\Users\\\\alice\\\\private\\\\app.py", line 12\n'
            "RuntimeError: PyMuPDF 無法開啟 C:\\\\Users\\\\alice\\\\AppData\\\\Local\\\\Temp\\\\upitem_ab12\\\\bad.pdf "
            "postgresql://shopee:my_secret_pw@10.0.0.5:5432/prod password=abc12345"
        )
        safe = UB.sanitize_error_message(raw)
        self.assertNotIn("Traceback", safe)
        self.assertNotIn("alice", safe)
        self.assertNotIn("my_secret_pw", safe)
        self.assertNotIn("abc12345", safe)
        self.assertNotIn("C:\\", safe)
        self.assertNotIn("upitem_", safe)

        # 大小相同、mtime 不同不容許視為相同（取消「大小相等即放行」）
        target = {"file_size": 100, "file_mtime_ms": 111, "file_fingerprint": "100:111", "file_sha256": ""}
        cand_same_size_diff_time = {"file_size": 100, "file_mtime_ms": 222, "file_fingerprint": "100:222", "file_sha256": ""}
        cand_same = {"file_size": 100, "file_mtime_ms": 111, "file_fingerprint": "100:111", "file_sha256": ""}
        self.assertFalse(UB._cand_fp_match(target, cand_same_size_diff_time))
        self.assertTrue(UB._cand_fp_match(target, cand_same))
        target_sha = dict(target, file_sha256="a" * 64)
        self.assertTrue(UB._cand_fp_match(target_sha, dict(cand_same_size_diff_time, file_sha256="a" * 64)))
        self.assertFalse(UB._cand_fp_match(target_sha, dict(cand_same_size_diff_time, file_sha256="b" * 64)))

        # 公式注入防護
        for payload in ("=CMD|'/C calc'!A0", "+1+1", "-2+3", "@SUM(A1)", "\t=1", "\r=1"):
            self.assertTrue(UB.sanitize_excel_cell(payload).startswith("'"))
        self.assertEqual(UB.sanitize_excel_cell(123), 123)

        # 批次狀態：有失敗／中斷／待處理／待核對／未封存／缺尾段，絕不顯示 completed
        for args in (
            (10, 0, 0, 9, 0, 1, 0),
            (10, 0, 0, 9, 0, 0, 0),
            (10, 1, 0, 9, 0, 0, 0),
            (10, 1, 0, 0, 0, 0, 0),
            (10, 0, 1, 9, 0, 0, 0),
        ):
            self.assertNotEqual(DB.compute_upload_batch_status(*args), "completed")
        self.assertEqual(
            DB.compute_upload_batch_status(10, 0, 0, 9, 0, 0, 0, review_count=1),
            "completed_with_warnings",
        )
        self.assertEqual(
            DB.compute_upload_batch_status(9, 0, 0, 9, 0, 0, 0, expected_total=10, manifest_sealed=False),
            "interrupted",
        )
        self.assertEqual(DB.compute_upload_batch_status(10, 0, 0, 10, 0, 0, 0), "completed")

    def test_tax_lookup_survives_tax_writes_until_master_data_changes(self):
        UB._cache_clear()
        self.addCleanup(UB._cache_clear)
        with mock.patch.object(UB.TR, "company_index", return_value={}) as company, \
             mock.patch.object(UB.TR, "personal_company_index", return_value=[]):
            UB._get_tax_company_lookups("test")
            UB._cache_clear("tax", "taxstat", "tax_nos")
            UB._get_tax_company_lookups("test")
            self.assertEqual(company.call_count, 1)
            UB._cache_clear("dimensions")
            UB._get_tax_company_lookups("test")
            self.assertEqual(company.call_count, 2)

    def test_4_candidate_meta_invalid_and_safe_display(self):
        m = UB._candidate_to_meta({"relative_path": "root/dir..2026/two.pdf", "file_size": 3, "file_mtime_ms": 4}, 0)
        self.assertTrue(m["invalid"])
        self.assertNotIn("..", m["raw_rel"])
        m2 = UB._candidate_to_meta({"relative_path": "a/b/c.pdf", "file_name": "c.pdf", "file_size": 9, "file_mtime_ms": 8}, 1)
        self.assertFalse(m2["invalid"])
        self.assertEqual(m2["relative_path"], "a/b/c.pdf")
        self.assertEqual(m2["index"], 1)
        self.assertEqual(m2["file_fingerprint"], "9:8")

    def test_v09_01_server_bind_before_recovery_and_advisory_lock_liveness(self):
        import workbench_server as SRV

        # 1) 綁埠失敗時，不可呼叫 acquire_server_run_lock 或 recover_stale_upload_batches
        with mock.patch.object(DB, "get_pool"), \
             mock.patch.object(SRV, "_B", return_value="main"), \
             mock.patch.object(SRV, "ExclusiveThreadingHTTPServer", side_effect=OSError("Address already in use")), \
             mock.patch.object(DB, "acquire_server_run_lock") as m_acq, \
             mock.patch.object(DB, "recover_stale_upload_batches") as m_rec:
            with self.assertRaises(OSError):
                SRV.run_workbench_server()
            m_acq.assert_not_called()
            m_rec.assert_not_called()

        # 2) 綁埠成功後，依序：綁埠 → 取得獨立長連線諮詢鎖 → 啟動復原 → serve_forever → finally 釋放鎖
        order = []

        class _FakeServer:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def serve_forever(self):
                order.append("serve")

        def _fake_bind(addr, handler):
            order.append("bind")
            return _FakeServer()

        with mock.patch.object(DB, "get_pool"), \
             mock.patch.object(SRV, "_B", return_value="main"), \
             mock.patch.object(SRV, "ExclusiveThreadingHTTPServer", side_effect=_fake_bind), \
             mock.patch.object(DB, "acquire_server_run_lock", side_effect=lambda l, r: order.append("lock") or True), \
             mock.patch.object(DB, "recover_stale_upload_batches", side_effect=lambda l, r: order.append("recover") or 0), \
             mock.patch.object(DB, "release_server_run_lock", side_effect=lambda: order.append("release")):
            SRV.run_workbench_server()
        self.assertEqual(order, ["bind", "lock", "recover", "serve", "release"])

        # 3) 獨立長連線諮詢鎖啟用 TCP keepalive、不經連線池、不隨 close_pool 釋放；is_server_run_alive 用 xact 鎖單次往返
        fake_calls = []

        class _FakeCur:
            def __init__(self, acquire_result=True):
                self.acquire_result = acquire_result
                self._last = None

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                fake_calls.append((sql.strip(), params))
                if "pg_try_advisory" in sql:
                    self._last = {"acquired": self.acquire_result}
                else:
                    self._last = {"ok": 1}

            def fetchone(self):
                return self._last

        class _FakeConn:
            def __init__(self):
                self.closed = False

            def cursor(self):
                return _FakeCur(acquire_result=True)

            def close(self):
                self.closed = True

        fake_conn = _FakeConn()
        DB.release_server_run_lock()
        try:
            with mock.patch.object(DB.psycopg, "connect", return_value=fake_conn) as m_conn:
                self.assertTrue(DB.acquire_server_run_lock("main", "run_proc_a"))
                self.assertEqual(m_conn.call_count, 1)
                self.assertTrue(m_conn.call_args.kwargs.get("autocommit"))
                self.assertEqual(m_conn.call_args.kwargs.get("keepalives"), 1)
                DB.close_pool()
                self.assertFalse(fake_conn.closed, "close_pool 不得關閉獨立的行程諮詢鎖長連線")
            DB.release_server_run_lock()
            self.assertTrue(fake_conn.closed)
            self.assertTrue(any("pg_advisory_unlock" in sql for sql, _ in fake_calls))
        finally:
            DB.release_server_run_lock()

        # is_server_run_alive: 採單次 pg_try_advisory_xact_lock（絕不殘留 session 鎖）
        fake_calls.clear()
        self.assertTrue(DB.is_server_run_alive(_FakeCur(acquire_result=False), "main", "run_a", current_run_id="run_b"))
        self.assertTrue(any("pg_try_advisory_xact_lock" in sql for sql, _ in fake_calls))
        self.assertFalse(any("pg_advisory_unlock" in sql for sql, _ in fake_calls))
        fake_calls.clear()
        self.assertFalse(DB.is_server_run_alive(_FakeCur(acquire_result=True), "main", "run_dead", current_run_id="run_b"))
        self.assertTrue(any("pg_try_advisory_xact_lock" in sql for sql, _ in fake_calls))
        self.assertFalse(any("pg_advisory_unlock" in sql for sql, _ in fake_calls))
        self.assertTrue(DB.is_server_run_alive(_FakeCur(acquire_result=True), "main", "run_b", current_run_id="run_b"))

        # 4) _recover_stale_upload_batches_full：行程 A 存活時，行程 B 不得標記其 running 批次為 stale
        class _RecoveryFakeCur:
            def __init__(self):
                self._rows = []

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                if "FROM t_upload_batch\n" in sql or "FROM t_upload_batch\r\n" in sql:
                    self._rows = [
                        {"batch_id": "ub_alive", "server_run_id": "run_A"},
                        {"batch_id": "ub_dead", "server_run_id": "run_DEAD"},
                    ]
                else:
                    self._rows = []

            def fetchall(self):
                return list(self._rows)

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class _RecoveryFakeConn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def cursor(self):
                return _RecoveryFakeCur()

            def rollback(self):
                pass

        class _RecoveryFakePool:
            def connection(self):
                return _RecoveryFakeConn()

        interrupted_bids = []
        with mock.patch.object(DB, "_resolve_pending_commit_watches"), \
             mock.patch.object(DB, "get_pool", return_value=_RecoveryFakePool()), \
             mock.patch.object(DB, "_assert_single_ledger_write"), \
             mock.patch.object(DB, "is_server_run_alive", side_effect=lambda c, l, t, current_run_id="": t == "run_A"), \
             mock.patch.object(
                 DB, "_recover_interrupt_items_batch",
                 side_effect=lambda l, bid, stale=True, current_run_id="": interrupted_bids.append((bid, stale)) or "done",
             ):
            out = DB._recover_stale_upload_batches_full("main", "run_B")
        self.assertEqual(out["recovered"], 1)
        self.assertEqual(interrupted_bids, [("ub_dead", True)])

    def test_v09_02_writable_fields_sync_and_missing_catalog_guard(self):
        import income_sheets as IS
        import workbench_server as SRV

        # 1) WRITABLE_FIELDS 與各表必填查重／關聯鍵完全同步
        for tbl, req_cols in DB.REQUIRED_UPLOAD_FIELDS.items():
            wf = set(DB.WRITABLE_FIELDS.get(tbl, ()))
            missing = [c for c in req_cols if c not in wf]
            self.assertEqual(missing, [], f"WRITABLE_FIELDS[{tbl}] 缺少必要鍵：{missing}")

        # 2) 缺 table_fields.json 時，所有業務表守衛皆拋 ValueError
        with mock.patch.object(DB, "_FIELDS_CATALOG", {}):
            for tbl in ("10 對帳單彙總", "11 對帳單明細", "12 稅單明細", "Summary", "Income", "Service Fee Details", "Adjustment", "Adjustment Detail"):
                with self.assertRaises(ValueError) as cm:
                    DB.assert_required_upload_fields(tbl)
                self.assertIn("table_fields.json", str(cm.exception))

            # 批次對帳單寫入前即拒絕（不進入 DB.run_upload_item_transaction）
            with mock.patch.object(DB, "run_upload_item_transaction") as m_tx:
                with self.assertRaises(ValueError):
                    UB._process_settlement_prepared_atomic(
                        "main", "ub1", "it1", {}, 1,
                        {"賣場帳號": "shop_a", "銷帳序號": "S001"},
                        [{"訂單編號": "ORD1"}],
                        "shop_a", "S001", "STL-shop_a-S001",
                        "dummy.pdf", "dummy.pdf", "a" * 64,
                        UB._writable_fields_set("main", "T_STL"),
                        UB._writable_fields_set("main", "T_STD"),
                    )
                m_tx.assert_not_called()

            # 舊入口 income_sheets.collect(commit=True) 缺目錄拒絕且不呼叫 batch_create
            preparsed = [{
                "acct": "shop_a", "start": "2026/12/01", "end": "2026/12/31", "ym": "202612",
                "file": "inc.xlsx",
                "income": [{"序號": 1, "訂單編號": "ORD1"}],
                "fee": [],
                "adj_total": -10,
                "adj_rows": [{"序號": 1, "金額": -10}],
            }]
            with mock.patch.object(DB, "find_income_by_orders", return_value=[]), \
                 mock.patch.object(DB, "find_service_fees_by_orders", return_value=[]), \
                 mock.patch.object(DB, "find_adjustments_by_accts", return_value=[]), \
                 mock.patch.object(DB, "find_adjustment_details_by_idents", return_value=set()), \
                 mock.patch.object(DB, "find_income_summaries_by_accts", return_value=[]), \
                 mock.patch.object(IS.V, "batch_create") as m_bc:
                with self.assertRaises(ValueError):
                    IS.collect(
                        ["inc.xlsx"], "main",
                        {
                            "Summary": "Summary", "Income": "Income",
                            "Service Fee Details": "Service Fee Details",
                            "Adjustment": "Adjustment", "Adjustment Detail": "Adjustment Detail",
                        },
                        commit=True, preparsed=preparsed,
                    )
                m_bc.assert_not_called()

            # 舊入口 settlement_ingest 缺目錄拒絕且不建立對帳單
            with mock.patch.object(SRV, "_B", return_value="main"), \
                 mock.patch.object(SRV, "parse_settlement", return_value=({"賣場帳號": "shop_a", "銷帳序號": "S001"}, [{"訂單編號": "O1"}], [], "coord")), \
                 mock.patch("field_validate.validate", return_value=(True, [])), \
                 mock.patch.object(DB, "business_locks", return_value=mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: None)), \
                 mock.patch.object(SRV.V, "batch_create") as m_bc_stl:
                with self.assertRaises(ValueError):
                    SRV.settlement_ingest(["stl.pdf"])
                m_bc_stl.assert_not_called()

        # 3) 即使 table_fields.json 存在，若缺少關鍵查重或父表關聯欄位也必須拒絕
        with self.assertRaises(ValueError) as cm_key:
            DB.assert_required_upload_fields("11 對帳單明細", writable_cols={"訂單編號", "來源檔案"})
        self.assertIn("對帳單彙總", str(cm_key.exception))
        with self.assertRaises(ValueError) as cm_adj:
            DB.assert_required_upload_fields("Adjustment Detail", writable_cols={"賣家帳號", "關聯：Adjustment"})
        self.assertIn("識別", str(cm_adj.exception))

    def test_v09_03_namespaced_cache_epoch_and_single_flight_tax_lookups(self):
        import threading
        import wb_cache as WC

        WC._cache_clear()
        self.addCleanup(WC._cache_clear)

        # 1) 4 執行緒冷啟併發 + 查詢途中反覆呼叫 _cache_clear("tax", "taxstat", "tax_nos")
        #    → 單飛鎖保證僅掃描「01 公司」一次，且 tax 清除不影響 dimensions 寫入與命中
        calls = {"company": 0, "personal": 0}
        in_query = threading.Event()
        allow_finish = threading.Event()

        def slow_company_index(ledger):
            calls["company"] += 1
            in_query.set()
            allow_finish.wait(timeout=3.0)
            return {"12345678": {"測試公司"}}

        def slow_personal_index(ledger):
            calls["personal"] += 1
            return []

        barrier = threading.Barrier(4)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=3.0)
                results.append(UB._get_tax_company_lookups("main"))
            except Exception as exc:
                errors.append(exc)

        with mock.patch.object(UB.TR, "company_index", side_effect=slow_company_index), \
             mock.patch.object(UB.TR, "personal_company_index", side_effect=slow_personal_index):
            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            self.assertTrue(in_query.wait(timeout=3.0))
            for _ in range(5):
                WC._cache_clear("tax", "taxstat", "tax_nos")
            allow_finish.set()
            for t in threads:
                t.join(timeout=5.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 4)
            self.assertEqual(calls["company"], 1, "單飛鎖應保證 4 執行緒冷啟僅掃描 01 公司 1 次")
            self.assertEqual(calls["personal"], 1)
            # 快取應成功寫入並命中（不因中途 _cache_clear("tax", ...) 丟棄）
            hit = UB._get_tax_company_lookups("main")
            self.assertEqual(hit, ({"12345678": {"測試公司"}}, []))
            self.assertEqual(calls["company"], 1)

            # dimensions 清除或全清仍會正確失效
            WC._cache_clear("dimensions")
            UB._get_tax_company_lookups("main")
            self.assertEqual(calls["company"], 2)

            WC._cache_clear()
            UB._get_tax_company_lookups("main")
            self.assertEqual(calls["company"], 3)

    def test_v09_04_and_v09_09_rebind_paging_inplace_lockfree_hash_invalid_index_and_concurrency(self):
        import hashlib
        import threading

        # 1) FolderSessionManager.get_invalid_entry 使用 invalid_by_rel O(1) 查詢
        fm = UB.FolderSessionManager()
        invalids = [{"relative_path": f"root/bad_{i}.pdf", "file_name": f"bad_{i}.pdf", "reason": "空檔"} for i in range(500)]
        info = fm.create_session_from_entries("", "inv_test", [], invalid_entries=invalids)
        sid = info["session_id"]
        try:
            sess = fm.get_session(sid)
            self.assertIn("invalid_by_rel", sess)
            self.assertEqual(len(sess["invalid_by_rel"]), 500)
            hit = fm.get_invalid_entry(sid, "root/bad_499.pdf")
            self.assertIsNotNone(hit)
            self.assertEqual(hit["file_name"], "bad_499.pdf")
            self.assertIsNone(fm.get_invalid_entry(sid, "root/not_exists.pdf"))
        finally:
            fm.close_session(sid)

        # 2) get_match_page 在 REBIND_SESSIONS._lock 外算磁碟 SHA-256，且僅就地更新當頁切片
        mgr = UB.RebindSessionManager()
        rid = mgr.create("ub_perf", "local_session", session_id="fs_fake")
        unreg_list = [
            {
                "relative_path": f"root/f_{i:04d}.pdf",
                "file_name": f"f_{i:04d}.pdf",
                "file_size": 100 + i,
                "file_mtime_ms": 1000 + i,
                "file_fingerprint": f"{100 + i}:{1000 + i}",
                "file_sha256": "",
                "report_kind": "tax",
                "scan_failed": False,
            }
            for i in range(250)
        ]
        mgr.store_match_result(
            rid,
            {
                "ok": True, "batch_id": "ub_perf", "matched_total": 0,
                "matched_items": [], "changed_items": [],
                "unregistered_candidates": unreg_list,
                "batch_state": {"expected_total": 250, "total_files": 0, "manifest_sealed": False},
            },
            session_id="fs_fake",
            unregistered_map={c["relative_path"]: dict(c) for c in unreg_list},
        )
        hash_entered = threading.Event()
        hash_release = threading.Event()
        lock_acquired_while_hashing = {"ok": False}

        def fake_sha(session_id, rel):
            if rel == "root/f_0000.pdf":
                hash_entered.set()
                hash_release.wait(timeout=3.0)
            return hashlib.sha256(rel.encode("utf-8")).hexdigest()

        page_out = {}

        def fetch_page():
            page_out["res"] = mgr.get_match_page(rid, offset=0, limit=0, changed_limit=0, unregistered_offset=0, unregistered_limit=50)

        with mock.patch.object(UB.FOLDER_SESSIONS, "file_sha256_for_rel", side_effect=fake_sha):
            th = threading.Thread(target=fetch_page)
            th.start()
            self.assertTrue(hash_entered.wait(timeout=3.0))
            # 另一執行緒此時應能立即取得 mgr._lock（證明磁碟 SHA 計算在鎖外）
            if mgr._lock.acquire(timeout=1.0):
                lock_acquired_while_hashing["ok"] = True
                mgr._lock.release()
            hash_release.set()
            th.join(timeout=5.0)

        self.assertTrue(lock_acquired_while_hashing["ok"], "磁碟 SHA-256 必須在 REBIND_SESSIONS._lock 外計算")
        res = page_out["res"]
        self.assertEqual(len(res["unregistered_candidates"]), 50)
        self.assertEqual(res["unregistered_candidates"][0]["file_sha256"], hashlib.sha256(b"root/f_0000.pdf").hexdigest())
        # 第 2 頁尚未觸及，確認未全量重算或掃描其他頁
        with mgr._lock:
            raw_s = mgr._sessions[rid]
            self.assertEqual(raw_s["unregistered_candidates"][0]["file_sha256"], hashlib.sha256(b"root/f_0000.pdf").hexdigest())
            self.assertEqual(raw_s["unregistered_candidates"][60]["file_sha256"], "")

        # 3) register_rebind_missing 延遲壓縮 + 鎖內更新（與 get_match_page / prune_expired 併發安全）
        with mock.patch.object(UB, "REBIND_SESSIONS", mgr):
            rid_b = mgr.create("ub_conc", "browser_files")
            cands = []
            for i in range(60):
                rel = f"b/f_{i:03d}.pdf"
                sha = hashlib.sha256(rel.encode("utf-8")).hexdigest()
                cands.append({
                    "relative_path": rel, "file_name": f"f_{i:03d}.pdf",
                    "file_size": 10 + i, "file_mtime_ms": 2000 + i,
                    "file_fingerprint": f"{10 + i}:{2000 + i}",
                    "file_sha256": sha, "report_kind": "tax", "scan_failed": False,
                })
            mgr.store_match_result(
                rid_b,
                {
                    "ok": True, "batch_id": "ub_conc", "matched_total": 0,
                    "matched_items": [], "changed_items": [],
                    "unregistered_candidates": list(cands),
                    "batch_state": {"expected_total": 60, "total_files": 0, "manifest_sealed": False},
                },
                unregistered_map={c["relative_path"]: dict(c) for c in cands},
            )

            def fake_reg_db(ledger, bid, items, expected_total=None, seal_when_full=True, server_run_id=""):
                return {
                    "registered": [{"relative_path": it["relative_path"], "item_id": "it_" + it["file_name"]} for it in items],
                    "inserted_count": len(items),
                    "batch": {"batch_id": bid, "expected_total": 60, "total_files": len(items), "manifest_sealed": False},
                }

            conc_errs = []
            with mock.patch.object(DB, "register_rebind_batch_items", side_effect=fake_reg_db), \
                 mock.patch.object(DB, "mark_upload_items_rebind_required"), \
                 mock.patch.object(DB, "get_upload_batch_internal", return_value={"batch_id": "ub_conc", "expected_total": 60, "total_files": 20, "manifest_sealed": False}):
                # 先確認第一批 20 筆：commit_register_missing 標記 dirty 而非當場重建整份串列
                p_chunk1 = [c["relative_path"] for c in cands[:20]]
                c_chunk1 = {c["relative_path"]: {"file_size": c["file_size"], "file_fingerprint": c["file_fingerprint"], "file_sha256": c["file_sha256"]} for c in cands[:20]}
                r1 = UB.register_rebind_missing("main", "ub_conc", rid_b, p_chunk1, confirmations=c_chunk1)
                self.assertTrue(r1["ok"])
                with mgr._lock:
                    self.assertTrue(mgr._sessions[rid_b]["unregistered_dirty"])

                # 併發執行第二批補列、分頁讀取、過期清理，驗證無資料競態
                p_chunk2 = [c["relative_path"] for c in cands[20:40]]
                c_chunk2 = {c["relative_path"]: {"file_size": c["file_size"], "file_fingerprint": c["file_fingerprint"], "file_sha256": c["file_sha256"]} for c in cands[20:40]}

                def t_confirm():
                    try:
                        UB.register_rebind_missing("main", "ub_conc", rid_b, p_chunk2, confirmations=c_chunk2)
                    except Exception as e:
                        conc_errs.append(e)

                def t_page():
                    try:
                        for _ in range(15):
                            mgr.get_match_page(rid_b, offset=0, limit=0, changed_limit=0, unregistered_offset=0, unregistered_limit=10)
                    except Exception as e:
                        conc_errs.append(e)

                def t_prune():
                    try:
                        for _ in range(15):
                            mgr.prune_expired()
                    except Exception as e:
                        conc_errs.append(e)

                ts = [threading.Thread(target=t_confirm), threading.Thread(target=t_page), threading.Thread(target=t_prune)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join(timeout=5.0)
                self.assertEqual(conc_errs, [])
                pg_final = mgr.get_match_page(rid_b, offset=0, limit=0, changed_limit=0, unregistered_offset=0, unregistered_limit=100)
                self.assertEqual(pg_final["unregistered_total"], 20)
                self.assertEqual([c["relative_path"] for c in pg_final["unregistered_candidates"]], [c["relative_path"] for c in cands[40:]])

    def test_v09_08_escape_ilike_pattern_literals(self):
        self.assertEqual(DB._escape_ilike_pattern("shop_a"), r"shop\_a")
        self.assertEqual(DB._escape_ilike_pattern("100%_fee\\x"), r"100\%\_fee\\x")

        executed = []

        class _SqlCur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                executed.append((sql, list(params or [])))

            def fetchone(self):
                if executed and "FROM t_upload_batch WHERE ledger_code" in executed[-1][0]:
                    return {
                        "batch_id": "ub_1", "ledger_code": "main", "source_mode": "local_folder",
                        "source_label": "shop_a", "status": "completed", "total_files": 1,
                        "expected_total": 1, "manifest_sealed": True, "segment_size": 200,
                        "pending_count": 0, "running_count": 0, "success_count": 1,
                        "duplicate_count": 0, "review_count": 0, "failed_count": 0,
                        "interrupted_count": 0, "cancel_requested": False, "note": "",
                        "created_at": None, "updated_at": None, "finished_at": None,
                    }
                return {"c": 0, "total_batches": 0, "total_files": 0, "issue_batches": 0, "retryable_files": 0, "review_files": 0}

            def fetchall(self):
                return []

        class _SqlConn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def cursor(self):
                return _SqlCur()

        class _SqlPool:
            def connection(self):
                return _SqlConn()

        with mock.patch.object(DB, "get_pool", return_value=_SqlPool()):
            DB.list_upload_batches("main", q="shop_a%\\1")
            DB.get_upload_batch_detail("main", "ub_1", q="100%_a\\b")

        ilike_queries = [(sql, params) for sql, params in executed if "ILIKE" in sql]
        self.assertGreaterEqual(len(ilike_queries), 4)
        for sql, params in ilike_queries:
            self.assertIn("ESCAPE '\\'", sql)
            self.assertTrue(any(r"\_" in str(p) and r"\%" in str(p) and r"\\" in str(p) for p in params))

    def test_v09_10_removed_broken_fast_ledger_helper(self):
        self.assertFalse(hasattr(DB, "_check_single_ledger_fast"))
        self.assertFalse(hasattr(DB, "_build_fast_ledger_conflict_sql"))
        self.assertFalse(hasattr(DB, "_FAST_LEDGER_CONFLICT_SQL"))
        self.assertFalse(hasattr(DB, "_FAST_LEDGER_PARAM_COUNT"))
        self.assertTrue(callable(DB._supports_fast_ledger_probe))

    def test_v10_01_exclusive_http_server_rejects_same_port_double_bind(self):
        import workbench_server as SRV

        self.assertFalse(SRV.ExclusiveThreadingHTTPServer.allow_reuse_address)
        srv1 = SRV.ExclusiveThreadingHTTPServer(("127.0.0.1", 0), SRV.H)
        try:
            port = srv1.server_address[1]
            with self.assertRaises(OSError):
                srv2 = SRV.ExclusiveThreadingHTTPServer(("127.0.0.1", port), SRV.H)
                srv2.server_close()
        finally:
            srv1.server_close()

    def test_v10_01_server_run_lock_self_heal_and_throttle(self):
        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                pass

            def fetchone(self):
                return {"acquired": True}

        class _Conn:
            def __init__(self):
                self.closed = False

            def cursor(self):
                return _Cur()

            def close(self):
                self.closed = True

        DB.release_server_run_lock()
        self.addCleanup(DB.release_server_run_lock)
        c1, c2 = _Conn(), _Conn()
        with mock.patch.object(DB.psycopg, "connect", side_effect=[c1, OSError("pg down"), c2]) as m_conn:
            self.assertTrue(DB.acquire_server_run_lock("main", "run_heal"))
            # 模擬長連線已關閉；第一次自癒嘗試失敗，節流期間內第二次不得重複重連
            c1.closed = True
            self.assertFalse(DB._maybe_heal_server_run_lock("main", "run_heal"))
            self.assertEqual(m_conn.call_count, 2)
            self.assertFalse(DB._maybe_heal_server_run_lock("main", "run_heal"))
            self.assertEqual(m_conn.call_count, 2, "節流視窗內不應發生重連風暴")
            # 超過節流間隔後重試成功自癒
            DB._SERVER_RUN_LOCK_LAST_HEAL_TS = 0.0
            self.assertTrue(DB._maybe_heal_server_run_lock("main", "run_heal"))
            self.assertEqual(m_conn.call_count, 3)
            self.assertIs(DB._SERVER_RUN_LOCK_CONN, c2)

    def test_v11_01_create_batch_heals_lock_and_release_race_never_leaks_conn(self):
        import threading

        class _Cur:
            def __init__(self, log):
                self._log = log

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                self._log.append(sql.strip())

            def fetchone(self):
                return {"acquired": True}

        class _Conn:
            def __init__(self):
                self.closed = False
                self.sqls = []

            def cursor(self):
                return _Cur(self.sqls)

            def close(self):
                self.closed = True

        DB.release_server_run_lock()
        self.addCleanup(DB.release_server_run_lock)

        # 1) 啟動上鎖閃斷失敗後，呼叫 create_upload_batch 即觸發補鎖（消除首次 claim 前純 pending 空窗）
        healed_conn = _Conn()
        with mock.patch.object(DB.psycopg, "connect", side_effect=OSError("transient startup blip")):
            with self.assertRaises(OSError):
                DB.acquire_server_run_lock("main", "run_v11_create")
        self.assertIsNone(DB._SERVER_RUN_LOCK_CONN)

        class _BatchCur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                pass

            def fetchone(self):
                return {
                    "batch_id": "ub_v11", "ledger_code": "main", "source_mode": "remote_http",
                    "source_label": "lbl", "status": "running", "total_files": 0,
                    "expected_total": 10, "manifest_sealed": False, "segment_size": 200,
                    "pending_count": 0, "running_count": 0, "success_count": 0,
                    "duplicate_count": 0, "review_count": 0, "failed_count": 0,
                    "interrupted_count": 0, "cancel_requested": False, "note": "",
                    "created_at": None, "updated_at": None, "finished_at": None,
                }

        class _BatchConn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def cursor(self):
                return _BatchCur()

            def commit(self):
                pass

        class _BatchPool:
            def connection(self):
                return _BatchConn()

        DB._SERVER_RUN_LOCK_LAST_HEAL_TS = 0.0
        with mock.patch.object(DB.psycopg, "connect", return_value=healed_conn), \
             mock.patch.object(DB, "get_pool", return_value=_BatchPool()), \
             mock.patch.object(DB, "_assert_single_ledger_write"):
            b = DB.create_upload_batch("main", server_run_id="run_v11_create", expected_total=10)
        self.assertEqual(b["batch_id"], "ub_v11")
        self.assertIs(DB._SERVER_RUN_LOCK_CONN, healed_conn)

        # 2) 關機 release_server_run_lock() 與並發自癒重連交錯：新連上的臨時連線須立即解鎖並關閉，絕不殘留
        healed_conn.closed = True
        DB._SERVER_RUN_LOCK_LAST_HEAL_TS = 0.0
        in_connect = threading.Event()
        allow_connect_return = threading.Event()
        late_conn = _Conn()
        heal_result = {}

        def slow_connect(*args, **kwargs):
            in_connect.set()
            allow_connect_return.wait(timeout=3.0)
            return late_conn

        def run_heal():
            heal_result["ok"] = DB._maybe_heal_server_run_lock("main", "run_v11_create")

        with mock.patch.object(DB.psycopg, "connect", side_effect=slow_connect):
            th = threading.Thread(target=run_heal)
            th.start()
            self.assertTrue(in_connect.wait(timeout=3.0))
            DB.release_server_run_lock()
            allow_connect_return.set()
            th.join(timeout=5.0)

        self.assertFalse(heal_result.get("ok"))
        self.assertIsNone(DB._SERVER_RUN_LOCK_CONN)
        self.assertIsNone(DB._SERVER_RUN_LOCK_META)
        self.assertTrue(late_conn.closed, "關機後遲到的自癒連線必須立即關閉不殘留")
        self.assertTrue(any("pg_advisory_unlock" in s for s in late_conn.sqls))

    def test_v11_02_connect_timeout_and_invalid_fd_readable(self):
        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                pass

            def fetchone(self):
                return {"acquired": True}

        class _Conn:
            def __init__(self):
                self.closed = False

            def cursor(self):
                return _Cur()

            def close(self):
                self.closed = True

        DB.release_server_run_lock()
        self.addCleanup(DB.release_server_run_lock)
        with mock.patch.object(DB.psycopg, "connect", return_value=_Conn()) as m_conn:
            self.assertTrue(DB.acquire_server_run_lock("main", "run_v11_timeout"))
            self.assertEqual(m_conn.call_args.kwargs.get("connect_timeout"), 5)

        class _BrokenFilenoConn:
            def fileno(self):
                raise OSError("bad file descriptor")

        class _BadSelectConn:
            def fileno(self):
                return 99999

        self.assertTrue(DB._is_conn_socket_readable(_BrokenFilenoConn()))
        with mock.patch.object(DB.select, "select", side_effect=OSError("EBADF")):
            self.assertTrue(DB._is_conn_socket_readable(_BadSelectConn()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
