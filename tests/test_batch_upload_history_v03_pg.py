#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""批次上傳 v03 複審修正之隔離 PostgreSQL 16／真實交易回歸測試。"""
from __future__ import annotations

import hashlib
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
from tests.test_batch_upload_history import _make_wallet_xlsx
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


class TestBatchUploadV03PG(unittest.TestCase):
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
            raise unittest.SkipTest("本機無獨立 PostgreSQL 二進位且未提供 TEST_PG_DSN；略過 v03 隔離測試。")
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="shopee_up_v03_pg_")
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
        self.schema = "v03_" + secrets.token_hex(6)
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{self.schema}"')
        self.iso_dsn = f"{self._dsn} options=-csearch_path={self.schema}"
        self.pool = ConnectionPool(conninfo=self.iso_dsn, min_size=1, max_size=16, kwargs={"row_factory": dict_row, "autocommit": False}, open=True, timeout=30.0)
        DB._apply_schema(self.pool)
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        self.tmpdir = tempfile.TemporaryDirectory(prefix="shopee_v03_files_")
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

    def _new_batch(self, expected=0, sealed=False, label="t", mode="remote_http"):
        b = DB.create_upload_batch(
            self.ledger, source_mode=mode, source_label=label,
            expected_total=expected, manifest_sealed=False, server_run_id=UB.SERVER_RUN_ID,
        )
        DB._TEST_AUTO_SEAL_MAP[b["batch_id"]] = expected if sealed else None
        return b["batch_id"]

    def _register_file(self, bid, rel, raw, name=None, mtime=1000, kind="tax", status="pending", sha=None):
        name = name or os.path.basename(rel)
        res = DB.register_upload_batch_items(self.ledger, bid, [{
            "relative_path": rel, "file_name": name, "file_size": len(raw), "file_mtime_ms": mtime,
            "file_fingerprint": f"{len(raw)}:{mtime}", "file_sha256": sha or "",
            "report_kind": kind, "status": status,
        }], server_run_id=UB.SERVER_RUN_ID)
        return res["registered"][0]["item_id"]

    def _good_tax(self, no="AXI52345678901", name="達鑫國際電商有限公司"):
        return {
            "稅單號碼": no, "統一編號": "12345678", "納稅義務人": name,
            "進口貨物日期": "115/12/01", "進口年月": "2026-12", "提裝貨單號": "AB12345678",
            "快遞業者": "黑貓宅急便", "進口稅": 100, "推廣貿易服務費": 10,
            "營業稅": 50, "稅費合計": 160, "營業稅稅基": 1000,
        }

    # ---------- G：確認內容摘要綁定、關閉失效、無舊 SHA 也必驗、同內容時間變化不重複卡核對 ----------
    def test_G_browser_confirm_content_binding_close_and_sha_same_time_change(self):
        self._seed_master()
        bad = b"%PDF-1.4 BAD000"
        good = b"%PDF-1.4 GOOD00"
        evil = b"%PDF-1.4 EVIL00"
        self.assertEqual((len(bad), len(good), len(evil)), (15, 15, 15))
        bad_sha = hashlib.sha256(bad).hexdigest()
        good_sha = hashlib.sha256(good).hexdigest()
        tax = self._good_tax("AXI52345678901")
        b = self._new_batch(1, True, "g-bind")
        iid = self._register_file(b, "t/AXI52345678901.pdf", bad, name="AXI52345678901.pdf", mtime=500, kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", side_effect=RuntimeError("壞檔")):
            r_bad = UB.process_upload_item(self.ledger, b, iid, raw_bytes=bad)
        self.assertEqual(r_bad["status"], "failed")
        it0 = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
        self.assertEqual(it0["file_sha256"], bad_sha)

        opened = UB.create_rebind_browser_session(self.ledger, b)
        rid = opened["rebind_id"]
        UB.append_rebind_browser_candidates(rid, b, [{
            "relative_path": "t/AXI52345678901.pdf", "file_name": "AXI52345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 500, "file_fingerprint": f"{len(good)}:500",
            "file_sha256": good_sha,
        }], complete=True)
        m = UB.match_rebind_browser_session(self.ledger, b, rid)
        self.assertEqual(m["matched_count"], 1)
        self.assertEqual(m["changed_fingerprint_count"], 1)
        tok = (m["matched_items"][0] or {}).get("confirm_token") or ""
        self.assertTrue(tok.startswith("cf_"))
        self.assertEqual((m["changed_items"][0]["actual"] or {}).get("file_sha256"), good_sha)
        meta = {"file_size": len(good), "file_mtime_ms": 500, "file_fingerprint": f"{len(good)}:500"}
        # 同大小同時間但內容不同：即使請求自行附任何 sha，仍必須與確認時摘要一致
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            r_evil = UB.process_upload_item(
                self.ledger, b, iid, raw_bytes=evil, is_retry=True, allow_changed=True,
                confirm_token=tok, confirm_meta=meta, rebind_id=rid,
            )
        self.assertEqual(r_evil["status"], "failed")
        self.assertEqual(r_evil["code"], "ERR_CONFIRM_REQUIRED")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 0)
        it1 = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
        self.assertEqual(it1["file_sha256"], bad_sha, "拒絕的內容不得改寫原 SHA 基準")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            r_ok = UB.process_upload_item(
                self.ledger, b, iid, raw_bytes=good, is_retry=True, allow_changed=True,
                confirm_token=tok, confirm_meta=meta, rebind_id=rid,
            )
        self.assertEqual(r_ok["status"], "success", r_ok)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI52345678901"))
                self.assertEqual(cur.fetchone()["c"], 1)
        it2 = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
        self.assertEqual(it2["file_sha256"], good_sha)

        # 關閉會話後舊 token 立即失效
        b2 = self._new_batch(1, True, "g-close")
        iid2 = self._register_file(b2, "t/AXI52345678902.pdf", bad, name="AXI52345678902.pdf", mtime=500, kind="tax")
        tax2 = self._good_tax("AXI52345678902")
        with mock.patch.object(UB, "_parse_tax_pdf_single", side_effect=RuntimeError("壞檔")):
            UB.process_upload_item(self.ledger, b2, iid2, raw_bytes=bad)
        rid2 = UB.create_rebind_browser_session(self.ledger, b2)["rebind_id"]
        UB.append_rebind_browser_candidates(rid2, b2, [{
            "relative_path": "t/AXI52345678902.pdf", "file_name": "AXI52345678902.pdf",
            "file_size": len(good), "file_mtime_ms": 500, "file_fingerprint": f"{len(good)}:500",
            "file_sha256": good_sha,
        }], complete=True)
        m2 = UB.match_rebind_browser_session(self.ledger, b2, rid2)
        tok2 = m2["matched_items"][0]["confirm_token"]
        UB.close_rebind_session(rid2)
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax2), "coord")):
            r_closed = UB.process_upload_item(
                self.ledger, b2, iid2, raw_bytes=good, is_retry=True, allow_changed=True,
                confirm_token=tok2, confirm_meta=meta, rebind_id=rid2,
            )
        self.assertEqual(r_closed["status"], "failed")
        self.assertEqual(r_closed["code"], "ERR_CONFIRM_REQUIRED")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI52345678902"))
                self.assertEqual(cur.fetchone()["c"], 0)

        # 舊 SHA 存在、內容相同僅時間不同 → 預覽不列差異且執行不得再要求確認
        good2 = b"%PDF-1.4 SAME12"
        good2_sha = hashlib.sha256(good2).hexdigest()
        b3 = self._new_batch(1, True, "g-same-time")
        iid3 = self._register_file(b3, "t/AXI52345678903.pdf", good2, name="AXI52345678903.pdf", mtime=100, kind="tax", status="failed", sha=good2_sha)
        rid3 = UB.create_rebind_browser_session(self.ledger, b3)["rebind_id"]
        UB.append_rebind_browser_candidates(rid3, b3, [{
            "relative_path": "t/AXI52345678903.pdf", "file_name": "AXI52345678903.pdf",
            "file_size": len(good2), "file_mtime_ms": 999, "file_fingerprint": f"{len(good2)}:999",
            "file_sha256": good2_sha,
        }], complete=True)
        m3 = UB.match_rebind_browser_session(self.ledger, b3, rid3)
        self.assertEqual(m3["matched_count"], 1)
        self.assertEqual(m3["changed_fingerprint_count"], 0)
        self.assertTrue(m3["matched_items"][0]["fingerprint_match"])
        tax3 = self._good_tax("AXI52345678903")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax3), "coord")):
            self.assertTrue(m3["matched_items"][0]["confirm_token"])
            r_time = UB.process_upload_item(
                self.ledger, b3, iid3, raw_bytes=good2, is_retry=True, allow_changed=False,
                confirm_meta={"file_size": len(good2), "file_mtime_ms": 999, "file_fingerprint": f"{len(good2)}:999"},
                rebind_id=rid3, confirm_token=m3["matched_items"][0]["confirm_token"],
            )
        self.assertEqual(r_time["status"], "success", r_time)
        UB.close_rebind_session(rid3)

    def test_G_local_no_old_sha_confirmed_sha_and_same_content_time_change(self):
        self._seed_master()
        folder = Path(self.tmpdir.name) / "local_g"
        folder.mkdir()
        good = b"%PDF-1.4 LOCALG1"
        evil = b"%PDF-1.4 LOCALE1"
        self.assertEqual(len(good), len(evil))
        tax = self._good_tax("AXI62345678901")
        fp = folder / "AXI62345678901.pdf"
        fp.write_bytes(good)
        st = fp.stat()
        new_mtime_ns = st.st_mtime_ns + 5_000_000_000
        os.utime(fp, ns=(st.st_atime_ns, new_mtime_ns))
        st2 = fp.stat()
        b = self._new_batch(1, True, "local-g", mode="local_folder")
        # 從未處理項目：無舊 SHA，登錄之 fingerprint 為較舊時間（與新選取不同）
        rel = f"local_g/AXI62345678901.pdf"
        res = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": rel, "file_name": "AXI62345678901.pdf",
            "file_size": len(good), "file_mtime_ms": int(st.st_mtime * 1000),
            "file_fingerprint": f"{len(good)}:{int(st.st_mtime * 1000)}",
        }], server_run_id=UB.SERVER_RUN_ID)
        iid = res["registered"][0]["item_id"]
        sess = UB.FOLDER_SESSIONS.create_session(str(folder))
        sid = sess["session_id"]
        try:
            mloc = UB.match_rebound_local_session(self.ledger, b, sid, limit=0)
            self.assertEqual(mloc["matched_count"], 1)
            self.assertEqual(mloc["changed_fingerprint_count"], 1)
            rid = mloc["rebind_id"]
            self.assertEqual(mloc["matched_items"], [])
            self.assertTrue(mloc["changed_items"])
            self.assertEqual((mloc["changed_items"][0]["actual"] or {}).get("file_sha256"), hashlib.sha256(good).hexdigest())
            # 未確認 → 拒絕
            with self.assertRaises(ValueError):
                UB.process_local_batch_segment(
                    self.ledger, b, sid, segment_size=5, statuses=("failed", "interrupted", "pending"),
                    is_retry=True, rebind_id=rid, allow_changed=False,
                )
            # 確認後、讀取前替換為同長度內容並保留核對時 mtime → 仍須以已確認 SHA 驗證失敗
            fp.write_bytes(evil)
            os.utime(fp, ns=(st2.st_atime_ns, st2.st_mtime_ns))
            sr_bad = UB.process_local_batch_segment(
                self.ledger, b, sid, segment_size=5, statuses=("failed", "interrupted", "pending"),
                is_retry=True, rebind_id=rid, allow_changed=True,
            )
            det_bad = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
            self.assertEqual(det_bad["status"], "failed")
            self.assertIn("ERR_CONFIRM_REQUIRED", det_bad["error_message"])
            self.assertEqual(det_bad["file_sha256"], "", "拒絕的內容不得建立新 SHA 基準")
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s", (self.ledger,))
                    self.assertEqual(cur.fetchone()["c"], 0)
            # 還原已確認內容後重試成功
            fp.write_bytes(good)
            os.utime(fp, ns=(st2.st_atime_ns, st2.st_mtime_ns))
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
                sr_ok = UB.process_local_batch_segment(
                    self.ledger, b, sid, segment_size=5, statuses=("failed", "interrupted", "pending"),
                    is_retry=True, rebind_id=rid, allow_changed=True,
                )
            det_ok = DB.get_upload_batch_detail(self.ledger, b, limit=5)["items"][0]
            self.assertEqual(det_ok["status"], "success", (det_ok, sr_ok))
        finally:
            UB.FOLDER_SESSIONS.close_session(sid)

        # 本機：已有舊 SHA 且內容相同，僅 mtime 不同 → 不列差異、免再確認即可重試
        folder2 = Path(self.tmpdir.name) / "local_g2"
        folder2.mkdir()
        good2 = b"%PDF-1.4 LOCALG2"
        good2_sha = hashlib.sha256(good2).hexdigest()
        fp2 = folder2 / "AXI62345678902.pdf"
        fp2.write_bytes(good2)
        stn = fp2.stat()
        b2 = self._new_batch(1, True, "local-g2", mode="local_folder")
        DB.register_upload_batch_items(self.ledger, b2, [{
            "relative_path": "local_g2/AXI62345678902.pdf", "file_name": "AXI62345678902.pdf",
            "file_size": len(good2), "file_mtime_ms": 123, "file_fingerprint": f"{len(good2)}:123",
            "file_sha256": good2_sha, "status": "failed", "error_message": "關帳鎖舊錯",
        }], server_run_id=UB.SERVER_RUN_ID)
        sess2 = UB.FOLDER_SESSIONS.create_session(str(folder2))
        sid2 = sess2["session_id"]
        try:
            m2 = UB.match_rebound_local_session(self.ledger, b2, sid2, limit=0)
            self.assertEqual(m2["changed_fingerprint_count"], 0)
            self.assertEqual(m2["matched_count"], 1)
            tax2 = self._good_tax("AXI62345678902")
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax2), "coord")):
                UB.process_local_batch_segment(
                    self.ledger, b2, sid2, segment_size=5, statuses=("failed", "interrupted", "pending"),
                    is_retry=True, rebind_id=m2["rebind_id"], allow_changed=False,
                )
            det2 = DB.get_upload_batch_detail(self.ledger, b2, limit=5)["items"][0]
            self.assertEqual(det2["status"], "success", det2)
        finally:
            UB.FOLDER_SESSIONS.close_session(sid2)

    # ---------- D：提交不明之第二段有界等待、回滾確認可重試與清理、成功維持終態 ----------
    def test_D_commit_watch_second_wait_bounded_resolution_and_retryable(self):
        self._seed_master()
        data = b"%PDF-1.4 DTEST1"
        sha = hashlib.sha256(data).hexdigest()
        b = self._new_batch(1, True, "d-watch")
        iid = self._register_file(b, "t/AXI72345678901.pdf", data, name="AXI72345678901.pdf", mtime=10, kind="tax")
        cl = DB.claim_upload_batch_item(self.ledger, b, iid, server_run_id=UB.SERVER_RUN_ID)
        cv = cl["item"]["claim_version"]
        rel_att = f"attachments/ledger/{secrets.token_hex(4)}_orphan.pdf"
        abs_att = self.storage_dir / rel_att
        abs_att.parent.mkdir(parents=True, exist_ok=True)
        abs_att.write_bytes(data)
        tok = "att_" + secrets.token_hex(10)
        locked = threading.Event()
        release = threading.Event()

        def hold_tx(commit_it):
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE t_upload_batch_item SET status='success', stage='done' WHERE ledger_code=%s AND batch_id=%s AND item_id=%s",
                        (self.ledger, b, iid),
                    )
                locked.set()
                release.wait(5)
                if commit_it:
                    conn.commit()
                else:
                    conn.rollback()

        th = threading.Thread(target=hold_tx, args=(True,), daemon=True)
        th.start()
        self.assertTrue(locked.wait(3))
        t0 = time.monotonic()
        outcome, _, _ = DB._verify_upload_tx_after_commit_error(
            self.ledger, b, iid, cv, [(str(abs_att), tok, sha)], waits_ms=[80, 80]
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(outcome, "unknown")
        self.assertLess(elapsed, 0.5, "第二次有界等待不得無限等待")
        # 寫入待核對識別；原交易仍在提交中，再核對必有界回 unknown、不得宣稱入帳
        DB._watch_upload_commit_unknown(self.ledger, b, iid, cv, [(str(abs_att), tok, sha)])
        with mock.patch.object(DB, "UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS", 80):
            rv = DB.resolve_upload_commit_watch(self.ledger, b, iid)
        self.assertEqual(rv["outcome"], "unknown")
        release.set()
        th.join(timeout=5)
        # 原交易已提交成功 → 維持 success 終態、不刪原件、清除 watch
        rv2 = DB.resolve_upload_commit_watch(self.ledger, b, iid)
        self.assertEqual(rv2["outcome"], "committed")
        self.assertEqual(rv2["item"]["status"], "success")
        self.assertTrue(abs_att.is_file())
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_upload_commit_watch WHERE ledger_code=%s AND batch_id=%s", (self.ledger, b))
                self.assertEqual(cur.fetchone()["c"], 0)

        # 回滾情境：等待逾時未知 → 原交易回滾後確認 rolled_back → 可重試並清理孤兒原件
        b2 = self._new_batch(1, True, "d-rollback")
        iid2 = self._register_file(b2, "t/AXI72345678902.pdf", data, name="AXI72345678902.pdf", mtime=10, kind="tax")
        c2 = DB.claim_upload_batch_item(self.ledger, b2, iid2, server_run_id=UB.SERVER_RUN_ID)
        cv2 = c2["item"]["claim_version"]
        rel2 = f"attachments/ledger/{secrets.token_hex(4)}_orphan2.pdf"
        abs2 = self.storage_dir / rel2
        abs2.parent.mkdir(parents=True, exist_ok=True)
        abs2.write_bytes(data)
        tok2 = "att_" + secrets.token_hex(10)
        locked.clear(); release.clear()

        def hold_tx2():
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE t_upload_batch_item SET status='success', stage='done' WHERE ledger_code=%s AND batch_id=%s AND item_id=%s",
                        (self.ledger, b2, iid2),
                    )
                locked.set()
                release.wait(5)
                conn.rollback()

        th2 = threading.Thread(target=hold_tx2, daemon=True)
        th2.start()
        self.assertTrue(locked.wait(3))
        outcome2, _, _ = DB._verify_upload_tx_after_commit_error(
            self.ledger, b2, iid2, cv2, [(str(abs2), tok2, sha)], waits_ms=[80, 80]
        )
        self.assertEqual(outcome2, "unknown")
        DB._watch_upload_commit_unknown(self.ledger, b2, iid2, cv2, [(str(abs2), tok2, sha)], file_sha256=sha)
        with mock.patch.object(DB, "UPLOAD_COMMIT_WATCH_LOCK_TIMEOUT_MS", 80):
            rv_locked = DB.resolve_upload_commit_watch(self.ledger, b2, iid2)
            # 待核對未確認前，不可被當成已入帳或直接略過重試
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._good_tax("AXI72345678902"), "coord")):
                r_pending = UB.process_upload_item(self.ledger, b2, iid2, raw_bytes=data, is_retry=True)
            self.assertTrue(r_pending.get("pending_verification"))
            self.assertFalse(r_pending.get("skipped", False))
            self.assertEqual(r_pending.get("status"), "running")
        release.set()
        th2.join(timeout=5)
        rv_rb = DB.resolve_upload_commit_watch(self.ledger, b2, iid2)
        self.assertEqual(rv_rb["outcome"], "rolled_back")
        self.assertEqual(rv_rb["item"]["status"], "failed")
        self.assertFalse(abs2.exists(), "已確認回滾的本次孤兒原件應清理")
        det = DB.get_upload_batch_detail(self.ledger, b2, limit=5)
        self.assertEqual(det["batch"]["retryable_count"], 1)
        self.assertIn(det["batch"]["status"], ("failed", "partial_failed"))
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s", (self.ledger,))
                self.assertEqual(cur.fetchone()["c"], 0)
        self.assertFalse(any((self.storage_dir / "attachments").rglob("*orphan2*")) if (self.storage_dir / "attachments").exists() else False)
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._good_tax("AXI72345678902"), "coord")):
            r_retry = UB.process_upload_item(self.ledger, b2, iid2, raw_bytes=data, is_retry=True)
        self.assertEqual(r_retry["status"], "success", r_retry)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI72345678902"))
                self.assertEqual(cur.fetchone()["c"], 1)

    def test_D_run_transaction_commit_exception_rollback_cleans_exclusive_file(self):
        self._seed_master()
        b = self._new_batch(1, True, "d-tx-rb")
        iid = self._register_file(b, "t/AXI72345678903.pdf", b"tx-data", name="AXI72345678903.pdf")
        cl = DB.claim_upload_batch_item(self.ledger, b, iid, server_run_id=UB.SERVER_RUN_ID)
        cv = cl["item"]["claim_version"]
        tmp_file = self.storage_dir / "tx_exclusive_orphan.bin"
        tmp_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file.write_bytes(b"tx-data")
        real_pool = self.pool
        state = {"commits": 0}

        class _ConnProxy:
            def __init__(self, conn):
                self._c = conn
            def cursor(self, *a, **k):
                return self._c.cursor(*a, **k)
            def commit(self):
                state["commits"] += 1
                if state["commits"] == 1:
                    self._c.rollback()
                    raise psycopg.OperationalError("simulated connection lost after commit attempt")
                return self._c.commit()
            def __getattr__(self, k):
                return getattr(self._c, k)

        class _PoolProxy:
            def __init__(self, pool):
                self._p = pool
            def connection(self):
                return _ConnProxy(self._p.connection().__enter__())
            def __getattr__(self, k):
                return getattr(self._p, k)

        # 使用真實 pool 包裝：第一次 commit 實際回滾並拋例外，後續核對連線正常
        class _PoolCtx:
            def __init__(self, pool):
                self._p = pool
            def __enter__(self):
                self._cm = self._p.connection()
                return _ConnProxy(self._cm.__enter__())
            def __exit__(self, exc_type, exc, tb):
                return self._cm.__exit__(exc_type, exc, tb)

        class _PoolWrap:
            def __init__(self, pool):
                self._p = pool
            def connection(self):
                return _PoolCtx(self._p)
            def close(self):
                pass

        def work(tx):
            tx.created_attachments.append((str(tmp_file), "att_" + secrets.token_hex(8), hashlib.sha256(b"tx-data").hexdigest()))
            tx.mark_item("success", stage="done", error_message="", file_sha256=hashlib.sha256(b"tx-data").hexdigest())
            return {"ok": True}

        with mock.patch.object(DB, "get_pool", return_value=_PoolWrap(real_pool)):
            with self.assertRaises(DB.CommitRolledBackError):
                DB.run_upload_item_transaction(self.ledger, b, iid, work, claim_version=cv)
        self.assertFalse(tmp_file.exists(), "確認回滾後本次專屬排他附件必須清理")
        det = DB.get_upload_batch_detail(self.ledger, b, limit=5)
        self.assertEqual(det["items"][0]["status"], "running", "原交易已回滾，明細仍維持 running（由呼叫端轉可重試）")
        self.assertEqual(det["batch"]["running_count"], 1)

    # ---------- E/F：只補封存、競態不超收、5001 筆末檔可選、掃描失敗尾檔補錄 ----------
    def test_EF_seal_only_race_5001_and_local_invalid_tail(self):
        self._seed_master()
        # F1：已註冊齊全但未封存 → 只補封存不重傳；未達預期拒絕封存
        b_seal = self._new_batch(1, False, "seal-only")
        iid_s = self._register_file(b_seal, "s/1.pdf", b"x", name="1.pdf")
        cl = DB.claim_upload_batch_item(self.ledger, b_seal, iid_s, server_run_id=UB.SERVER_RUN_ID)
        DB.mark_upload_batch_item_result(self.ledger, b_seal, iid_s, status="duplicate", stage="done", error_message="重複", claim_version=cl["item"]["claim_version"])
        rid_s = UB.create_rebind_browser_session(self.ledger, b_seal)["rebind_id"]
        UB.append_rebind_browser_candidates(rid_s, b_seal, [{"relative_path": "s/1.pdf", "file_name": "1.pdf", "file_size": 1, "file_mtime_ms": 1}], complete=True)
        ms = UB.match_rebind_browser_session(self.ledger, b_seal, rid_s)
        self.assertEqual(ms["matched_count"], 0)
        self.assertEqual(ms["unregistered_count"], 0)
        self.assertTrue(ms["needs_sealing"])
        res_seal = UB.register_rebind_missing(self.ledger, b_seal, rid_s, [])
        self.assertTrue(res_seal["batch"]["manifest_sealed"])
        self.assertEqual(res_seal["batch"]["total_files"], 1)
        b_short = self._new_batch(2, False, "short")
        self._register_file(b_short, "s/2.pdf", b"y", name="2.pdf")
        with self.assertRaises(ValueError):
            DB.seal_upload_batch_manifest(self.ledger, b_short, expected_total=2)

        # F2：兩個會話搶最後名額，同一資料庫交易鎖批次列，後送出者重核失敗、不得超收
        b_race = self._new_batch(2, False, "race")
        r0 = DB.register_upload_batch_items(self.ledger, b_race, [
            {"relative_path": "r/already.pdf", "file_name": "already.pdf", "file_size": 1, "file_mtime_ms": 1},
        ], server_run_id=UB.SERVER_RUN_ID)["registered"][0]
        c0 = DB.claim_upload_batch_item(self.ledger, b_race, r0["item_id"], server_run_id=UB.SERVER_RUN_ID)
        DB.mark_upload_batch_item_result(self.ledger, b_race, r0["item_id"], status="duplicate", stage="done", error_message="重複", claim_version=c0["item"]["claim_version"])
        sessions = []
        for path in ("new/a.pdf", "new/b.pdf"):
            rid = UB.create_rebind_browser_session(self.ledger, b_race)["rebind_id"]
            UB.append_rebind_browser_candidates(rid, b_race, [{
                "relative_path": path, "file_name": os.path.basename(path), "file_size": 9, "file_mtime_ms": 2,
                "file_sha256": "c" * 64,
            }], complete=True)
            mr = UB.match_rebind_browser_session(self.ledger, b_race, rid)
            self.assertEqual(mr["unregistered_count"], 1)
            sessions.append((rid, [x["relative_path"] for x in mr["unregistered_candidates"]]))
        barrier = threading.Barrier(2)
        outcomes = []

        def run_confirm(rid, paths):
            barrier.wait()
            try:
                r = UB.register_rebind_missing(self.ledger, b_race, rid, paths)
                outcomes.append(("ok", r))
            except Exception as exc:
                outcomes.append(("err", str(exc)))

        ts = [threading.Thread(target=run_confirm, args=s) for s in sessions]
        for t in ts: t.start()
        for t in ts: t.join(timeout=15)
        oks = [o for o in outcomes if o[0] == "ok"]
        errs = [o for o in outcomes if o[0] == "err"]
        self.assertEqual(len(oks), 1, outcomes)
        self.assertEqual(len(errs), 1, outcomes)
        det_r = DB.get_upload_batch_detail(self.ledger, b_race, limit=10)
        self.assertEqual(det_r["batch"]["total_files"], 2, "不得超收名額")
        self.assertTrue(det_r["batch"]["manifest_sealed"])
        self.assertEqual(det_r["total"], 2)

        # F3：5,001 候選可游標分頁並選取最後一筆封存（瀏覽器與本機）
        b5001 = self._new_batch(1, False, "c5001")
        rid5 = UB.create_rebind_browser_session(self.ledger, b5001)["rebind_id"]
        cands = [{"relative_path": f"many/{i:04d}.pdf", "file_name": f"{i:04d}.pdf", "file_size": 10 + i, "file_mtime_ms": 1, "file_sha256": "a" * 64} for i in range(5001)]
        UB.append_rebind_browser_candidates(rid5, b5001, cands, complete=True)
        p_first = UB.match_rebind_browser_session(self.ledger, b5001, rid5, offset=0, limit=200, changed_limit=0, unregistered_offset=0, unregistered_limit=200)
        self.assertEqual(p_first["unregistered_count"], 5001)
        self.assertEqual(len(p_first["unregistered_candidates"]), 200)
        self.assertEqual(p_first["unregistered_next_offset"], 200)
        self.assertFalse(p_first["unregistered_truncated"])
        p_last = UB.match_rebind_browser_session(self.ledger, b5001, rid5, offset=0, limit=0, changed_limit=0, unregistered_offset=5000, unregistered_limit=200)
        self.assertEqual([x["relative_path"] for x in p_last["unregistered_candidates"]], ["many/5000.pdf"])
        r_last = UB.register_rebind_missing(self.ledger, b5001, rid5, ["many/5000.pdf"])
        self.assertEqual(r_last["registered"][0]["relative_path"], "many/5000.pdf")
        self.assertTrue(r_last["batch"]["manifest_sealed"])
        self.assertEqual(r_last["batch"]["total_files"], 1)

        b5001l = self._new_batch(1, False, "c5001-local", mode="local_folder")
        root5 = Path(self.tmpdir.name) / "many5"
        root5.mkdir()
        (root5 / "5000.pdf").write_bytes(b"%PDF-1.4 local-5000")
        entries = [{
            "relative_path": f"many5/{i:04d}.pdf", "inner_rel": f"{i:04d}.pdf", "file_name": f"{i:04d}.pdf",
            "file_size": 10, "file_mtime_ms": 1, "file_fingerprint": "10:1", "report_kind": "tax",
        } for i in range(5001)]
        sess5 = UB.FOLDER_SESSIONS.create_session_from_entries(str(root5), "many5", entries)
        sid5 = sess5["session_id"]
        try:
            lp_last = UB.match_rebound_local_session(self.ledger, b5001l, sid5, limit=0, unregistered_offset=5000, unregistered_limit=200)
            self.assertEqual(lp_last["unregistered_count"], 5001)
            self.assertEqual([x["relative_path"] for x in lp_last["unregistered_candidates"]], ["many5/5000.pdf"])
            rl = UB.register_rebind_missing(self.ledger, b5001l, lp_last["rebind_id"], ["many5/5000.pdf"])
            self.assertTrue(rl["batch"]["manifest_sealed"])
            self.assertEqual(rl["batch"]["total_files"], 1)
        finally:
            UB.FOLDER_SESSIONS.close_session(sid5)

        # F4：本機掃描失敗尾檔（空檔）參與未註冊候選核對，確認後補記 scanning failed 並封存
        folder = Path(self.tmpdir.name) / "invalid_tail"
        folder.mkdir()
        wraw = (lambda p: (p.write_bytes(b"w"), p)[1])(Path(self.tmpdir.name) / "tmp_w.xlsx")
        _make_wallet_xlsx(wraw, acct="shop_alpha", start="2026/12/01", end="2026/12/10", n_rows=2)
        (folder / "wallet.xlsx").write_bytes(wraw.read_bytes())
        (folder / "empty.pdf").write_bytes(b"")
        sess = UB.FOLDER_SESSIONS.create_session(str(folder))
        sid = sess["session_id"]
        try:
            sess_full = UB.FOLDER_SESSIONS.get_session(sid)
            self.assertEqual(len(sess_full.get("entries") or []), 1)
            self.assertEqual(len(sess_full.get("invalid_entries") or []), 1)
            ve = sess_full["entries"][0]
            b_inv = self._new_batch(2, False, "invalid-tail", mode="local_folder")
            DB.register_upload_batch_items(self.ledger, b_inv, [{
                "relative_path": ve["relative_path"], "file_name": ve["file_name"],
                "file_size": ve["file_size"], "file_mtime_ms": ve["file_mtime_ms"],
                "file_fingerprint": ve.get("file_fingerprint") or f"{ve['file_size']}:{ve['file_mtime_ms']}",
                "status": "pending",
            }], server_run_id=UB.SERVER_RUN_ID)
            ml = UB.match_rebound_local_session(self.ledger, b_inv, sid, limit=0, changed_limit=0, unregistered_limit=100)
            self.assertEqual(ml["matched_count"], 1)
            inv_cands = [c for c in ml["unregistered_candidates"] if c.get("scan_failed")]
            self.assertEqual(len(inv_cands), 1)
            self.assertIn("空檔", inv_cands[0]["reason"])
            inv_path = inv_cands[0]["relative_path"]
            cr = UB.register_rebind_missing(self.ledger, b_inv, ml["rebind_id"], [inv_path])
            self.assertTrue(cr["batch"]["manifest_sealed"])
            self.assertEqual(cr["batch"]["total_files"], 2)
            det_i = DB.get_upload_batch_detail(self.ledger, b_inv, limit=10)
            inv_row = next(x for x in det_i["items"] if x["relative_path"] == inv_path)
            self.assertEqual(inv_row["status"], "failed")
            self.assertEqual(inv_row["stage"], "scanning")
            self.assertTrue(inv_row["error_message"].startswith("ERR_SCAN_FAILED｜"))
            self.assertIn("空檔", inv_row["error_message"])
            # 重試本機分段不得把未註冊掃描失敗項目當一般檔讀取
            with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._good_tax(), "coord")):
                sr = UB.process_local_batch_segment(
                    self.ledger, b_inv, sid, segment_size=5, statuses=("pending",),
                    is_retry=False, rebind_id=ml["rebind_id"], allow_changed=True,
                )
            inv_row2 = next(x for x in DB.get_upload_batch_detail(self.ledger, b_inv, limit=10)["items"] if x["relative_path"] == inv_path)
            self.assertIn("ERR_SCAN_FAILED", inv_row2["error_message"])
            self.assertEqual(inv_row2["stage"], "scanning")
        finally:
            UB.FOLDER_SESSIONS.close_session(sid)

    # ---------- K/M：三方名稱全保留；差異與候選游標分頁、HMAC 憑證不過早淘汰 ----------
    def test_KM_tax_three_values_and_paged_diffs_tokens(self):
        self._seed_master()
        # K：既有值（丙）、PDF 原值（乙）、主檔建議（甲）全部保留於同一筆差異
        tax = self._good_tax("AXI93345678901", name="測試乙公司")
        existing = dict(tax)
        existing["納稅義務人"] = "測試丙公司"
        DB.batch_create(self.ledger, "12 稅單明細", [existing])
        b = self._new_batch(1, True, "k-three")
        raw = b"%PDF-1.4 THREE"
        iid = self._register_file(b, "t/AXI93345678901.pdf", raw, name="AXI93345678901.pdf", kind="tax")
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            rk = UB.process_upload_item(self.ledger, b, iid, raw_bytes=raw)
        self.assertEqual(rk["status"], "needs_review", rk)
        diffs = (rk["item"].get("review_data") or {}).get("differences") or []
        name_diffs = [d for d in diffs if d.get("field") == "納稅義務人"]
        self.assertEqual(len(name_diffs), 1)
        nd = name_diffs[0]
        self.assertEqual(nd.get("old"), "測試丙公司")
        self.assertEqual(nd.get("new"), "測試乙公司")
        self.assertEqual(nd.get("pdf_raw"), "測試乙公司")
        self.assertEqual(nd.get("master_suggested"), "達鑫國際電商有限公司")
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT fields FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI93345678901"))
                self.assertEqual(cur.fetchone()["fields"].get("納稅義務人"), "測試丙公司")

        # M：401 差異 + 5,000 新候選，首包不再全載；各游標獨立；關閉清除；憑證無 O(n) 掃描／無 20000 淘汰
        bm = self._new_batch(5401, False, "m-page")
        retry_items = [
            {"relative_path": f"old/{i:03d}.pdf", "file_name": f"{i:03d}.pdf", "file_size": 100 + i,
             "file_mtime_ms": 1000 + i, "file_fingerprint": f"{100 + i}:{1000 + i}", "status": "failed", "error_message": "舊錯"}
            for i in range(401)
        ]
        DB.register_upload_batch_items(self.ledger, bm, retry_items, server_run_id=UB.SERVER_RUN_ID)
        ridm = UB.create_rebind_browser_session(self.ledger, bm)["rebind_id"]
        cs = [{"relative_path": f"old/{i:03d}.pdf", "file_name": f"{i:03d}.pdf", "file_size": 100 + i,
               "file_mtime_ms": 2000 + i, "file_fingerprint": f"{100 + i}:{2000 + i}"} for i in range(401)]
        cs += [{"relative_path": f"new/{i:04d}.pdf", "file_name": f"{i:04d}.pdf", "file_size": 50, "file_mtime_ms": 1}
               for i in range(5000)]
        UB.append_rebind_browser_candidates(ridm, bm, cs, complete=True)
        m1 = UB.match_rebind_browser_session(self.ledger, bm, ridm, offset=0, limit=200, changed_offset=0, changed_limit=200, unregistered_offset=0, unregistered_limit=200)
        self.assertEqual(m1["matched_total"], 401)
        self.assertEqual(len(m1["matched_items"]), 200)
        self.assertEqual(m1["changed_total"], 401)
        self.assertEqual(len(m1["changed_items"]), 200)
        self.assertEqual(m1["changed_next_offset"], 200)
        self.assertEqual(m1["unregistered_total"], 5000)
        self.assertEqual(len(m1["unregistered_candidates"]), 200)
        self.assertEqual(m1["unregistered_next_offset"], 200)
        self.assertLess(len(json.dumps(m1, ensure_ascii=False).encode("utf-8")), 400_000)
        m2 = UB.match_rebind_browser_session(self.ledger, bm, ridm, offset=200, limit=200)
        self.assertEqual(len(m2["matched_items"]), 200)
        self.assertEqual(len(m2["changed_items"]), 0, "配對次頁不得重送差異")
        self.assertEqual(len(m2["unregistered_candidates"]), 0, "配對次頁不得重送新候選")
        mchg = UB.match_rebind_browser_session(self.ledger, bm, ridm, offset=0, limit=0, changed_offset=200, changed_limit=200, unregistered_limit=0)
        self.assertEqual(len(mchg["changed_items"]), 200)
        self.assertEqual(mchg["changed_next_offset"], 400)
        mchg2 = UB.match_rebind_browser_session(self.ledger, bm, ridm, offset=0, limit=0, changed_offset=400, changed_limit=200, unregistered_limit=0)
        self.assertEqual(len(mchg2["changed_items"]), 1)
        self.assertIsNone(mchg2["changed_next_offset"])
        tok_first = None
        t0 = time.monotonic()
        for i in range(20001):
            t = UB.REBIND_SESSIONS.issue_confirm_token(ridm, bm, f"mem-item-{i}", f"10:{i}", "d" * 64)
            if i == 0:
                tok_first = t
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.0, f"憑證簽發應為 O(1)，20001 張耗時 {elapsed:.3f}s")
        self.assertTrue(UB.REBIND_SESSIONS.verify_confirm_token(tok_first, ridm, bm, "mem-item-0", "10:0", "d" * 64), "最早簽發之憑證不得被淘汰")
        self.assertEqual(UB.REBIND_SESSIONS.token_count(), 0)
        UB.close_rebind_session(ridm)
        self.assertFalse(UB.REBIND_SESSIONS.verify_confirm_token(tok_first, ridm, bm, "mem-item-0", "10:0", "d" * 64), "關閉會話後所有憑證立即失效")
        self.assertIsNone(UB.REBIND_SESSIONS.get(ridm))


if __name__ == "__main__":
    unittest.main()
