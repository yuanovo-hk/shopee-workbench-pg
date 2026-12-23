#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""批次上傳 v05 五項延伸回歸：本機新候選摘要、可信狀態重綁驗證、同行程鎖逾時結算。"""
from __future__ import annotations

import base64
import hashlib
import json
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
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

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


class TestBatchUploadV05PG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls._pgdata = None
        cls._pg_ctl = None
        cls._dsn = None
        env_dsn = (os.environ.get("TEST_PG_DSN") or "").strip()
        if env_dsn:
            assert_not_production_dsn(env_dsn)
            cls._dsn = env_dsn
            return
        initdb, pg_ctl = _find_local_pg_binaries()
        if not (initdb and pg_ctl):
            raise unittest.SkipTest("本機無獨立 PostgreSQL 二進位且未提供 TEST_PG_DSN；略過 v05 隔離測試。")
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="shopee_up_v05_pg_")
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
        self.schema = "v05_" + secrets.token_hex(6)
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{self.schema}"')
        self.iso_dsn = f"{self._dsn} options=-csearch_path={self.schema}"
        self.pool = ConnectionPool(conninfo=self.iso_dsn, min_size=1, max_size=16, kwargs={"row_factory": dict_row, "autocommit": False}, open=True, timeout=30.0)
        DB._apply_schema(self.pool)
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        self.tmpdir = tempfile.TemporaryDirectory(prefix="shopee_v05_files_")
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

    def _batch(self, expected=0, label="t", mode="remote_http"):
        return DB.create_upload_batch(
            self.ledger, source_mode=mode, source_label=label, expected_total=expected,
            manifest_sealed=False, server_run_id=UB.SERVER_RUN_ID,
        )["batch_id"]

    def _tax(self, no):
        return {
            "稅單號碼": no, "統一編號": "12345678", "納稅義務人": "達鑫國際電商有限公司",
            "進口貨物日期": "115/12/01", "進口年月": "2026-12", "提裝貨單號": "AB12345678",
            "快遞業者": "黑貓宅急便", "進口稅": 100, "推廣貿易服務費": 10,
            "營業稅": 50, "稅費合計": 160, "營業稅稅基": 1000,
        }

    # ---------- P0 第2組：本機未登記候選按頁先算摘要；確認使用同摘要；缺摘要拒補列 ----------
    def test_G_local_unregistered_preview_digest_confirm_and_swap_or_missing(self):
        self._seed_master()
        folder = Path(self.tmpdir.name) / "local_v05"
        folder.mkdir()
        good = b"%PDF-1.4 LOCAL901"
        evil = b"%PDF-1.4 LOCAL902"
        self.assertEqual(len(good), len(evil))
        good_sha = hashlib.sha256(good).hexdigest()
        fp = folder / "AXI52345678901.pdf"
        fp.write_bytes(good)
        st = fp.stat()
        b = self._batch(1, "local-preview-sha", mode="local_folder")
        sess = UB.FOLDER_SESSIONS.create_session(str(folder))
        sid = sess["session_id"]
        try:
            m1 = UB.match_rebound_local_session(self.ledger, b, sid, limit=0, changed_limit=0, unregistered_limit=100)
            self.assertEqual(m1["unregistered_total"], 1)
            cand = m1["unregistered_candidates"][0]
            self.assertEqual(cand["file_sha256"], good_sha, "本機新候選在呈現供勾選前必須已按頁計算摘要")
            self.assertFalse(cand.get("source_sha_error"))
            rid = m1["rebind_id"]
            # 確認期間先暫時移開來源：補列交易仍使用已保存摘要，不得即時重讀成其他內容或空白
            stash = fp.with_name("stash.pdf")
            fp.replace(stash)
            reg = UB.register_rebind_missing(self.ledger, b, rid, [cand["relative_path"]])
            self.assertEqual(len(reg["registered"]), 1)
            self.assertTrue(reg["registered"][0]["confirm_token"])
            iid = reg["registered"][0]["item_id"]
            it_pre = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
            self.assertEqual(it_pre["file_sha256"], good_sha)
            self.assertEqual(it_pre["status"], "pending")
            self.assertTrue(it_pre["rebind_required"])
            # 放回等長 902 並還原 mtime_ns，實際讀檔必須比對補列時保存的摘要
            fp.write_bytes(evil)
            os.utime(fp, ns=(st.st_atime_ns, st.st_mtime_ns))
            tax_b = self._tax("AXI52345678901")
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax_b), "coord")):
                sr_bad = UB.process_local_batch_segment(
                    self.ledger, b, sid, segment_size=5, statuses=("pending",),
                    is_retry=False, rebind_id=rid, allow_changed=False,
                )
            it_bad = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
            self.assertEqual(it_bad["status"], "failed")
            self.assertIn("ERR_CONFIRM_REQUIRED", it_bad["error_message"])
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI52345678901"))
                    self.assertEqual(cur.fetchone()["c"], 0)
            # 放回原件 901 後重試成功
            fp.write_bytes(good)
            os.utime(fp, ns=(st.st_atime_ns, st.st_mtime_ns))
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax_b), "coord")):
                UB.process_local_batch_segment(
                    self.ledger, b, sid, segment_size=5, statuses=("failed", "pending"),
                    is_retry=True, rebind_id=rid, allow_changed=False,
                )
            it_ok = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
            self.assertEqual(it_ok["status"], "success", it_ok)
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI52345678901"))
                    self.assertEqual(cur.fetchone()["c"], 1)
        finally:
            UB.FOLDER_SESSIONS.close_session(sid)

        # 讀取失敗：呈現頁標示缺摘要且不可補列為 pending；檔案放回後重新取得頁面摘要才可補列
        folder2 = Path(self.tmpdir.name) / "local_v05_missing"
        folder2.mkdir()
        fp2 = folder2 / "AXI53345678902.pdf"
        fp2.write_bytes(good)
        st2 = fp2.stat()
        b2 = self._batch(1, "local-missing-sha", mode="local_folder")
        sess2 = UB.FOLDER_SESSIONS.create_session(str(folder2))
        sid2 = sess2["session_id"]
        try:
            fp2.replace(folder2.with_name("moved501.pdf"))
            m_missing = UB.match_rebound_local_session(self.ledger, b2, sid2, limit=0, changed_limit=0, unregistered_limit=100)
            cm = m_missing["unregistered_candidates"][0]
            self.assertEqual(cm["file_sha256"], "")
            self.assertTrue(cm.get("source_sha_error"))
            rid2 = m_missing["rebind_id"]
            with self.assertRaises(ValueError):
                UB.register_rebind_missing(self.ledger, b2, rid2, [cm["relative_path"]])
            det0 = DB.get_upload_batch_detail(self.ledger, b2, limit=5)
            self.assertEqual(det0["total"], 0, "缺摘要不得補列成可入帳 pending")
            # 放回原件（即使 mtime 改變）重新取得頁面，頁面重新計算摘要後才可確認
            fp2.write_bytes(good)
            os.utime(fp2, ns=(st2.st_atime_ns, st2.st_mtime_ns))
            m_retry = UB.match_rebound_local_session(
                self.ledger, b2, sid2, limit=0, changed_limit=0, unregistered_limit=100, rebind_id=rid2
            )
            cr = m_retry["unregistered_candidates"][0]
            self.assertEqual(cr["file_sha256"], good_sha)
            self.assertFalse(cr.get("source_sha_error"))
            reg2 = UB.register_rebind_missing(self.ledger, b2, rid2, [cr["relative_path"]])
            self.assertEqual(len(reg2["registered"]), 1)
        finally:
            UB.FOLDER_SESSIONS.close_session(sid2)

    # ---------- P0 第2組：HTTP 無核對識別仍須依可信狀態強制驗證 ----------
    def test_G_server_trusted_state_forces_binding_without_client_flags(self):
        self._seed_master()
        good = b"%PDF-1.4 HTTP901"
        evil = b"%PDF-1.4 HTTP902"
        bad = b"%PDF-1.4 BAD0001"
        good_sha = hashlib.sha256(good).hexdigest()
        bad_sha = hashlib.sha256(bad).hexdigest()
        # a) 已登記後取消（interrupted、無舊 SHA）：HTTP 重試不帶 rebind_id/token（即使 is_retry=true）不可寫入替換內容
        b = self._batch(1, "http-canceled")
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "h/AXI63345678901.pdf", "file_name": "AXI63345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 100, "file_fingerprint": f"{len(good)}:100",
            "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.finalize_upload_batch(self.ledger, b, mark_cancelled=True)
        rid = UB.create_rebind_browser_session(self.ledger, b)["rebind_id"]
        UB.append_rebind_browser_candidates(rid, b, [{
            "relative_path": "h/AXI63345678901.pdf", "file_name": "AXI63345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 100, "file_fingerprint": f"{len(good)}:100",
            "file_sha256": good_sha,
        }], complete=True)
        m = UB.match_rebind_browser_session(self.ledger, b, rid)
        tok = m["matched_items"][0]["confirm_token"]
        tax_no = "AXI63345678901"
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax(tax_no), "coord")):
            r_noid = UB.process_upload_item(self.ledger, b, iid, raw_bytes=evil, is_retry=True)
        self.assertEqual(r_noid["status"], "failed")
        self.assertEqual(r_noid["code"], "ERR_CONFIRM_REQUIRED")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 0)
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax(tax_no), "coord")):
            r_ok = UB.process_upload_item(
                self.ledger, b, iid, raw_bytes=good, is_retry=True, rebind_id=rid,
                confirm_token=tok, confirm_meta={"file_size": len(good), "file_mtime_ms": 100, "file_fingerprint": f"{len(good)}:100"},
            )
        self.assertEqual(r_ok["status"], "success", r_ok)

        # b) 有等長壞檔舊 SHA 的失敗項目：HTTP 重試只帶 allow_changed=true 無 token 仍不可接受新內容
        b2 = self._batch(1, "http-old-sha")
        iid2 = DB.register_upload_batch_items(self.ledger, b2, [{
            "relative_path": "h/AXI64345678901.pdf", "file_name": "AXI64345678901.pdf",
            "file_size": len(bad), "file_mtime_ms": 200, "file_fingerprint": f"{len(bad)}:200",
            "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        with mock.patch.object(UB, "_parse_tax_pdf_single", side_effect=RuntimeError("壞檔")):
            r_bad = UB.process_upload_item(self.ledger, b2, iid2, raw_bytes=bad)
        self.assertEqual(r_bad["status"], "failed")
        rid2 = UB.create_rebind_browser_session(self.ledger, b2)["rebind_id"]
        UB.append_rebind_browser_candidates(rid2, b2, [{
            "relative_path": "h/AXI64345678901.pdf", "file_name": "AXI64345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 999, "file_fingerprint": f"{len(good)}:999",
            "file_sha256": good_sha,
        }], complete=True)
        m2 = UB.match_rebind_browser_session(self.ledger, b2, rid2)
        self.assertEqual(m2["changed_fingerprint_count"], 1)
        tax2 = "AXI64345678901"
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax(tax2), "coord")):
            r_allow_no_tok = UB.process_upload_item(
                self.ledger, b2, iid2, raw_bytes=evil, is_retry=True, allow_changed=True,
                confirm_meta={"file_size": len(evil), "file_mtime_ms": 999, "file_fingerprint": f"{len(evil)}:999"},
            )
        self.assertEqual(r_allow_no_tok["status"], "failed")
        self.assertEqual(r_allow_no_tok["code"], "ERR_CONFIRM_REQUIRED")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, tax2))
                self.assertEqual(cur.fetchone()["c"], 0)
        # 有可信舊摘要且內容一致的安全重送（不帶 token）仍可處理
        b3 = self._batch(1, "http-safe-resend")
        iid3 = DB.register_upload_batch_items(self.ledger, b3, [{
            "relative_path": "h/AXI65345678901.pdf", "file_name": "AXI65345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 300, "file_fingerprint": f"{len(good)}:300",
            "file_sha256": good_sha, "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE t_upload_batch_item SET status='failed', stage='parsing', error_message='前次失敗' WHERE ledger_code=%s AND batch_id=%s AND item_id=%s", (self.ledger, b3, iid3))
            conn.commit()
        tax3 = "AXI65345678901"
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax(tax3), "coord")):
            r_safe = UB.process_upload_item(
                self.ledger, b3, iid3, raw_bytes=good, is_retry=True,
                confirm_meta={"file_size": len(good), "file_mtime_ms": 300, "file_fingerprint": f"{len(good)}:300"},
            )
        self.assertEqual(r_safe["status"], "success", r_safe)
        # 已成功明細的冪等略過（不同內容也不重寫）
        tax3_dup = "AXI99999999999"
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax(tax3_dup), "coord")):
            r_skip = UB.process_upload_item(self.ledger, b3, iid3, raw_bytes=evil, is_retry=True)
        self.assertTrue(r_skip.get("skipped"))
        self.assertEqual(r_skip.get("status"), "success")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, tax3_dup))
                self.assertEqual(cur.fetchone()["c"], 0)
        # 普通首次上傳（pending 無舊摘要、無 token）仍可處理
        b4 = self._batch(1, "http-first")
        iid4 = DB.register_upload_batch_items(self.ledger, b4, [{
            "relative_path": "h/AXI66345678901.pdf", "file_name": "AXI66345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 400, "file_fingerprint": f"{len(good)}:400",
            "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax("AXI66345678901"), "coord")):
            r_first = UB.process_upload_item(self.ledger, b4, iid4, raw_bytes=good)
        self.assertEqual(r_first["status"], "success", r_first)


    def _make_tax_pdf(self, tax_no="AXI73345678901"):
        import pymupdf
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)

        def put(x, y, t, size=9):
            page.insert_text((x, y), t, fontsize=size, fontname="china-s")

        put(400, 50, tax_no)
        put(50, 100, "統一編號"); put(120, 100, "12345678")
        put(50, 106, "納稅義務人 測試甲公司")
        put(50, 140, "進口貨物日期"); put(50, 158, "115/12/01")
        put(50, 180, "提裝貨單號碼"); put(100, 198, "AB12345678")
        put(50, 220, "快遞業者"); put(50, 238, "黑貓宅急便")
        for y, k, v in [(100, "進口稅", "100"), (115, "推廣貿易服務費", "10"), (130, "營業稅", "50"),
                        (145, "稅費合計", "160"), (160, "營業稅稅基", "1000")]:
            put(350, y, k); put(460, y, v)
        put(210, 50, "船(機)名及呼號(班次)"); put(220, 68, "TESTVESSEL")
        put(50, 50, "件數"); put(100, 50, "2")
        put(50, 20, "列印者代號"); put(150, 20, "PRINTER1")
        put(50, 260, "報關行箱號"); put(30, 278, "12345")
        put(350, 120, "報單號碼"); put(210, 138, "AY123456789")
        put(350, 180, "貨名"); put(210, 198, "測試貨物")
        put(350, 250, "填發日期（繳款日期）"); put(140, 268, "115/12/01")
        put(50, 230, "備註"); put(80, 230, "測試")
        data = doc.tobytes()
        doc.close()
        return data

    def test_HTTP_real_pdf_parse_v05_flow_tax_attachment_and_policy(self):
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
            pdf = self._make_tax_pdf("AXI73345678901")
            # 普通首傳：真 HTTP + 真 PDF 解析（coord profile）→ 稅號、附件、狀態
            st, created = call("POST", "/api/upload-batches/create", {"source_mode": "remote_http", "source_label": "real-pdf", "expected_total": 1})
            self.assertEqual(st, 200)
            bid = created["batch"]["batch_id"]
            st, reg = call("POST", "/api/upload-batches/register-segment", {
                "batch_id": bid,
                "items": [{"relative_path": "real/AXI73345678901.pdf", "file_name": "AXI73345678901.pdf",
                           "file_size": len(pdf), "file_mtime_ms": 1000, "file_fingerprint": f"{len(pdf)}:1000"}],
            })
            self.assertEqual(st, 200)
            iid = reg["registered"][0]["item_id"]
            st, r1 = call("POST", "/api/upload-batches/process-item", {
                "batch_id": bid, "item_id": iid, "data": base64.b64encode(pdf).decode("ascii"),
            })
            self.assertEqual(st, 200)
            self.assertEqual(r1["status"], "success", r1)
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT record_id, tax_no FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI73345678901"))
                    row = cur.fetchone()
            self.assertIsNotNone(row)
            self.assertTrue(DB.verify_record_attachment_readable(self.ledger, "12 稅單明細", row["record_id"], "稅單PDF"))
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT storage_path, sha256 FROM attachments WHERE ledger_code=%s AND table_name=%s AND record_id=%s", (self.ledger, "12 稅單明細", row["record_id"]))
                    att = cur.fetchone()
            self.assertEqual(att["sha256"], hashlib.sha256(pdf).hexdigest())
            self.assertTrue((self.storage_dir / att["storage_path"]).is_file())

            # 已登記後取消（interrupted、無舊 SHA）：真 HTTP 未帶 rebind_id/token 的替換檔不得入帳
            good2 = self._make_tax_pdf("AXI74345678901")
            evil2 = self._make_tax_pdf("AXI74345678902")
            good2_sha = hashlib.sha256(good2).hexdigest()
            st, cb = call("POST", "/api/upload-batches/create", {"source_mode": "remote_http", "source_label": "real-pdf-cancel", "expected_total": 1})
            self.assertEqual(st, 200)
            bid2 = cb["batch"]["batch_id"]
            st, reg2 = call("POST", "/api/upload-batches/register-segment", {
                "batch_id": bid2,
                "items": [{"relative_path": "real/AXI74345678901.pdf", "file_name": "AXI74345678901.pdf",
                           "file_size": len(good2), "file_mtime_ms": 2000, "file_fingerprint": f"{len(good2)}:2000"}],
            })
            self.assertEqual(st, 200)
            iid2 = reg2["registered"][0]["item_id"]
            st, _ = call("POST", "/api/upload-batches/cancel", {"batch_id": bid2})
            self.assertEqual(st, 200)
            st, op = call("POST", "/api/upload-batches/rebind-open", {"batch_id": bid2})
            rid = op["rebind_id"]
            st, _ = call("POST", "/api/upload-batches/rebind-candidates", {
                "rebind_id": rid, "batch_id": bid2, "complete": True,
                "candidates": [{"relative_path": "real/AXI74345678901.pdf", "file_name": "AXI74345678901.pdf",
                                "file_size": len(good2), "file_mtime_ms": 2000, "file_fingerprint": f"{len(good2)}:2000",
                                "file_sha256": good2_sha}],
            })
            self.assertEqual(st, 200)
            st, mm = call("POST", "/api/upload-batches/rebind-match", {"batch_id": bid2, "rebind_id": rid})
            self.assertEqual(st, 200)
            tok = mm["matched_items"][0]["confirm_token"]
            self.assertTrue(tok)
            # HTTP 相容請求：未傳 rebind_id / confirm_token，只帶 is_retry 與替換內容
            st, r_bad = call("POST", "/api/upload-batches/process-item", {
                "batch_id": bid2, "item_id": iid2, "data": base64.b64encode(evil2).decode("ascii"),
                "is_retry": True, "file_size": len(evil2), "file_mtime_ms": 2000,
                "file_fingerprint": f"{len(evil2)}:2000",
            })
            self.assertEqual(st, 200)
            self.assertEqual(r_bad["status"], "failed")
            self.assertEqual(r_bad["code"], "ERR_CONFIRM_REQUIRED")
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no IN (%s,%s)", (self.ledger, "AXI74345678901", "AXI74345678902"))
                    self.assertEqual(cur.fetchone()["c"], 0)
            # 帶本次綁定憑證重送正確原件 → 成功且附件 SHA 正確
            st, r_good = call("POST", "/api/upload-batches/process-item", {
                "batch_id": bid2, "item_id": iid2, "data": base64.b64encode(good2).decode("ascii"),
                "is_retry": True, "rebind_id": rid, "confirm_token": tok,
                "file_size": len(good2), "file_mtime_ms": 2000, "file_fingerprint": f"{len(good2)}:2000",
            })
            self.assertEqual(st, 200)
            self.assertEqual(r_good["status"], "success", r_good)
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT record_id, tax_no FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI74345678901"))
                    row2 = cur.fetchone()
                    cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI74345678902"))
                    self.assertEqual(cur.fetchone()["c"], 0)
            self.assertTrue(DB.verify_record_attachment_readable(self.ledger, "12 稅單明細", row2["record_id"], "稅單PDF"))
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=5)

    # ---------- P2 第5組：無 watch 鎖逾時後，同一行程查詢／歷史要自動結算 ----------
    def test_P2_finalize_lock_timeout_same_run_query_reconciles(self):
        self._seed_master()
        good = b"%PDF-1.4 LOCK05"
        sha = hashlib.sha256(good).hexdigest()
        b = self._batch(1, "same-run-lock")
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "s/AXI92345678901.pdf", "file_name": "AXI92345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 1, "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax("AXI92345678901"), "coord")):
            r_ok = UB.process_upload_item(self.ledger, b, iid, raw_bytes=good)
        self.assertEqual(r_ok["status"], "success")
        self.assertEqual(DB.get_upload_batch_internal(self.ledger, b)["status"], "running")
        held = threading.Event(); release = threading.Event()
        def hold_batch():
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE t_upload_batch SET updated_at=now() WHERE ledger_code=%s AND batch_id=%s", (self.ledger, b))
                held.set(); release.wait(5); conn.rollback()
        th = threading.Thread(target=hold_batch, daemon=True); th.start(); self.assertTrue(held.wait(3))
        try:
            with mock.patch.object(DB, "UPLOAD_BATCH_LOCK_TIMEOUT_MS", 80):
                fin = DB.finalize_upload_batch(self.ledger, b)
            self.assertTrue(fin.get("pending_verification"))
            self.assertEqual(fin["status"], "running")
        finally:
            release.set(); th.join(timeout=5)
        # 放鎖後同一行程重新查詢歷史與明細（same current_run_id）即自動結算，不需重啟或手動 finalize
        lst = DB.list_upload_batches(self.ledger, limit=10, offset=0, current_run_id=UB.SERVER_RUN_ID)
        row = next(x for x in lst["items"] if x["batch_id"] == b)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["pending_verification"] if "pending_verification" in row else False, False)
        det = DB.get_upload_batch_detail(self.ledger, b, limit=5, current_run_id=UB.SERVER_RUN_ID)
        self.assertEqual(det["batch"]["status"], "completed")
        # 另一批次直接由 detail 同 run 自動回收
        b2 = self._batch(1, "same-run-lock-detail")
        iid2 = DB.register_upload_batch_items(self.ledger, b2, [{
            "relative_path": "s/AXI92345678902.pdf", "file_name": "AXI92345678902.pdf",
            "file_size": len(good), "file_mtime_ms": 1, "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b2, expected_total=1)
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax("AXI92345678902"), "coord")):
            self.assertEqual(UB.process_upload_item(self.ledger, b2, iid2, raw_bytes=good)["status"], "success")
        det2 = DB.get_upload_batch_detail(self.ledger, b2, limit=5, current_run_id=UB.SERVER_RUN_ID)
        self.assertEqual(det2["batch"]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
