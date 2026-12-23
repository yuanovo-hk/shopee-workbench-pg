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


if __name__ == "__main__":
    unittest.main(verbosity=2)
