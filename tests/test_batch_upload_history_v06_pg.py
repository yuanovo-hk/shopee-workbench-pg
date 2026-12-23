#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v06 regression tests: four follow-up findings."""
from __future__ import annotations

import hashlib
import os
import threading
import time
import unittest
from unittest import mock

import psycopg
from psycopg.rows import dict_row

import pg_db as DB
import wb_upload_batch as UB
from tests.test_batch_upload_history_v05_pg import TestBatchUploadV05PG as _V05Base


_cls_setup = _V05Base.setUpClass.__func__
_cls_teardown = _V05Base.tearDownClass.__func__


class TestBatchUploadV06PG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        return _cls_setup(cls)

    @classmethod
    def tearDownClass(cls):
        return _cls_teardown(cls)

    setUp = _V05Base.setUp
    tearDown = _V05Base.tearDown
    _seed_master = _V05Base._seed_master
    _batch = _V05Base._batch
    _tax = _V05Base._tax
    _make_tax_pdf = _V05Base._make_tax_pdf

    def _count_tax(self, no):
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code = %s AND tax_no = %s", (self.ledger, no))
                return int(cur.fetchone()["c"])

    def _item(self, bid, iid):
        for it in DB.get_upload_batch_detail(self.ledger, bid, limit=50)["items"]:
            if it["item_id"] == iid:
                return it
        return None

    def test_V0604_confirmed_changed_source_failure_keeps_consistent_baseline(self):
        self._seed_master()
        b = self._batch(1, "v0604")
        bad = b"BAD"
        good = b"HOSPITAL baseline content for V0604 " * 4
        evil = b"X" * len(good)
        good_sha = hashlib.sha256(good).hexdigest()
        rel = "h/AXI96345678901.pdf"
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": rel, "file_name": "AXI96345678901.pdf",
            "file_size": len(bad), "file_mtime_ms": 1,
            "file_fingerprint": "3:1", "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        with mock.patch.object(UB, "_parse_tax_pdf_single", side_effect=RuntimeError("bad parse")):
            r0 = UB.process_upload_item(self.ledger, b, iid, raw_bytes=bad)
        self.assertEqual(r0["status"], "failed")
        it0 = self._item(b, iid)
        self.assertEqual(it0["file_size"], len(bad))
        self.assertEqual(it0["file_sha256"], hashlib.sha256(bad).hexdigest())
        rid = UB.create_rebind_browser_session(self.ledger, b)["rebind_id"]
        meta = {"file_size": len(good), "file_mtime_ms": 200, "file_fingerprint": f"{len(good)}:200"}
        UB.append_rebind_browser_candidates(rid, b, [{
            "relative_path": rel, "file_name": "AXI96345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 200,
            "file_fingerprint": f"{len(good)}:200", "file_sha256": good_sha,
        }], complete=True)
        mm = UB.match_rebind_browser_session(self.ledger, b, rid)
        self.assertEqual(mm["changed_fingerprint_count"], 1)
        tok = mm["matched_items"][0]["confirm_token"]
        self.assertTrue(tok)
        tax = self._tax("AXI96345678901")
        with mock.patch.object(UB, "_parse_tax_pdf_single", side_effect=ValueError("closed month")):
            rf = UB.process_upload_item(
                self.ledger, b, iid, raw_bytes=good, is_retry=True, allow_changed=True,
                rebind_id=rid, confirm_token=tok, confirm_meta=dict(meta),
            )
        self.assertEqual(rf["status"], "failed")
        it1 = self._item(b, iid)
        self.assertEqual(it1["file_sha256"], good_sha)
        self.assertEqual(it1["file_size"], len(good))
        self.assertEqual(it1["file_mtime_ms"], 200)
        self.assertEqual(it1["file_fingerprint"], f"{len(good)}:200")
        # different same-size content without valid token rejected; baseline unchanged
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            re1 = UB.process_upload_item(self.ledger, b, iid, raw_bytes=evil, is_retry=True)
            re2 = UB.process_upload_item(
                self.ledger, b, iid, raw_bytes=evil, is_retry=True, allow_changed=True,
                rebind_id=rid, confirm_token=tok,
                confirm_meta={"file_size": len(evil), "file_mtime_ms": 202, "file_fingerprint": f"{len(evil)}:202"},
            )
        self.assertEqual(re1["status"], "failed")
        self.assertEqual(re2["status"], "failed")
        self.assertEqual(re2["code"], "ERR_CONFIRM_REQUIRED")
        it2 = self._item(b, iid)
        self.assertEqual(it2["file_sha256"], good_sha)
        self.assertEqual(it2["file_size"], len(good))
        self.assertEqual(self._count_tax("AXI96345678901"), 0)
        # same accepted content resend without token succeeds via consistent baseline
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(dict(tax), "coord")):
            ro = UB.process_upload_item(self.ledger, b, iid, raw_bytes=good, is_retry=True, confirm_meta=dict(meta))
        self.assertEqual(ro["status"], "success", ro)
        self.assertEqual(self._count_tax("AXI96345678901"), 1)

    def test_V0602_same_run_resettle_does_not_interrupt_fresh_claim(self):
        self._seed_master()
        good = b"%PDF-1.4 DONE0602"
        sha = hashlib.sha256(good).hexdigest()
        b = self._batch(1, "v0602")
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "s/AXI97345678901.pdf", "file_name": "AXI97345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 1,
            "file_fingerprint": f"{len(good)}:1", "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        tax = self._tax("AXI97345678901")
        with mock.patch.object(UB, "_parse_tax_pdf_single", side_effect=RuntimeError("first fail")):
            r0 = UB.process_upload_item(self.ledger, b, iid, raw_bytes=good)
        self.assertEqual(r0["status"], "failed")
        self.assertEqual(DB.get_upload_batch_internal(self.ledger, b)["status"], "running")
        started = threading.Event()
        release = threading.Event()
        results = []
        def slow_parse(*a, **k):
            started.set()
            release.wait(5)
            return (dict(tax), "coord")
        orig = DB._resettle_upload_batch_bounded
        fired = [False]
        def interleave(ledger, bid):
            if bid == b and not fired[0]:
                fired[0] = True
                def retry():
                    results.append(UB.process_upload_item(self.ledger, b, iid, raw_bytes=good, is_retry=True))
                th = threading.Thread(target=retry, daemon=True)
                th.start()
                self.assertTrue(started.wait(5), "retry must claim and enter parsing before resettle")
                with self.pool.connection() as c0:
                    with c0.cursor() as q0:
                        q0.execute("SELECT running_count FROM t_upload_batch WHERE ledger_code=%s AND batch_id=%s", (self.ledger, b))
                        self.assertEqual(int(q0.fetchone()["running_count"]), 1)
                out = orig(ledger, bid)
                release.set()
                th.join(timeout=10)
                return out
            return orig(ledger, bid)
        with mock.patch.object(UB, "_parse_tax_pdf_single", slow_parse), \
             mock.patch.object(DB, "_resettle_upload_batch_bounded", side_effect=interleave):
            det = DB.get_upload_batch_detail(self.ledger, b, limit=5, current_run_id=UB.SERVER_RUN_ID)
        self.assertTrue(fired[0])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "success", results[0])
        it = self._item(b, iid)
        self.assertEqual(it["status"], "success")
        self.assertEqual(it["file_sha256"], sha)
        self.assertEqual(self._count_tax("AXI97345678901"), 1)
        self.assertNotIn("interrupted", [h.get("status") for h in (it.get("attempt_history") or [])])
        self.assertNotEqual(det["batch"]["status"], "interrupted")

    def test_V0603_resettle_lock_busy_does_not_block_history_query(self):
        self._seed_master()
        good = b"%PDF-1.4 DONE0603"
        b = self._batch(1, "v0603")
        iid = DB.register_upload_batch_items(self.ledger, b, [{
            "relative_path": "s/AXI92345678901.pdf", "file_name": "AXI92345678901.pdf",
            "file_size": len(good), "file_mtime_ms": 1,
            "file_fingerprint": f"{len(good)}:1", "report_kind": "tax",
        }], server_run_id=UB.SERVER_RUN_ID)["registered"][0]["item_id"]
        DB.seal_upload_batch_manifest(self.ledger, b, expected_total=1)
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax("AXI92345678901"), "coord")):
            r_ok = UB.process_upload_item(self.ledger, b, iid, raw_bytes=good)
        self.assertEqual(r_ok["status"], "success")
        self.assertEqual(DB.get_upload_batch_internal(self.ledger, b)["status"], "running")
        held = threading.Event()
        release = threading.Event()
        def hold_batch():
            with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE t_upload_batch SET updated_at=now() WHERE ledger_code=%s AND batch_id=%s", (self.ledger, b))
                held.set()
                release.wait(5)
                conn.rollback()
        th = threading.Thread(target=hold_batch, daemon=True)
        th.start()
        self.assertTrue(held.wait(3))
        try:
            with mock.patch.object(DB, "UPLOAD_BATCH_LOCK_TIMEOUT_MS", 80):
                fin = DB.finalize_upload_batch(self.ledger, b)
            self.assertTrue(fin.get("pending_verification"))
            self.assertEqual(fin["status"], "running")
            t0 = time.monotonic()
            det = DB.get_upload_batch_detail(self.ledger, b, limit=5, current_run_id=UB.SERVER_RUN_ID)
            e_det = time.monotonic() - t0
            t1 = time.monotonic()
            lst = DB.list_upload_batches(self.ledger, limit=10, offset=0, current_run_id=UB.SERVER_RUN_ID)
            e_lst = time.monotonic() - t1
            self.assertLess(e_det, 0.6, f"detail must not wait on held batch lock: {e_det}")
            self.assertLess(e_lst, 0.6, f"list must not wait on held batch lock: {e_lst}")
            self.assertEqual(det["batch"]["status"], "running")
            self.assertTrue(det["batch"].get("pending_verification"))
            row = next(x for x in lst["items"] if x["batch_id"] == b)
            self.assertTrue(row.get("pending_verification"))
            self.assertEqual(self._item(b, iid)["status"], "success")
        finally:
            release.set()
            th.join(timeout=5)
        det2 = DB.get_upload_batch_detail(self.ledger, b, limit=5, current_run_id=UB.SERVER_RUN_ID)
        self.assertEqual(det2["batch"]["status"], "completed")
        self.assertFalse(det2["batch"].get("pending_verification"))
        lst2 = DB.list_upload_batches(self.ledger, limit=10, offset=0, current_run_id=UB.SERVER_RUN_ID)
        row2 = next(x for x in lst2["items"] if x["batch_id"] == b)
        self.assertEqual(row2["status"], "completed")

    def test_V0601_confirm_retry_same_selection_returns_original_item_and_token(self):
        self._seed_master()
        good = b"%PDF-1.4 V0601 good source"
        sha = hashlib.sha256(good).hexdigest()
        b = self._batch(3, "v0601")
        paths = ["new/AXI94345678901.pdf", "new/AXI94345678902.pdf", "new/AXI95345678901.pdf"]
        cands = [{
            "relative_path": p, "file_name": os.path.basename(p),
            "file_size": len(good), "file_mtime_ms": 7,
            "file_fingerprint": f"{len(good)}:7", "file_sha256": sha,
        } for p in paths]
        rid = UB.create_rebind_browser_session(self.ledger, b)["rebind_id"]
        UB.append_rebind_browser_candidates(rid, b, cands, complete=True)
        m = UB.match_rebind_browser_session(self.ledger, b, rid)
        self.assertEqual(m["unregistered_count"], 3)
        r1 = UB.register_rebind_missing(self.ledger, b, rid, paths[:2])
        self.assertEqual(len(r1["registered"]), 2)
        self.assertFalse(r1["batch"]["manifest_sealed"])
        # simulate second chunk committed but response lost: result discarded
        r_lost = UB.register_rebind_missing(self.ledger, b, rid, [paths[2]])
        lost_iid = r_lost["registered"][0]["item_id"]
        lost_tok = r_lost["registered"][0]["confirm_token"]
        self.assertTrue(lost_tok)
        before = DB.get_upload_batch_detail(self.ledger, b, limit=10)
        self.assertEqual(before["total"], 3)
        self.assertTrue(before["batch"]["manifest_sealed"])
        ids_before = sorted(x["item_id"] for x in before["items"])
        # retry same selection on same session: must return original item and valid token, no duplicate
        r2 = UB.register_rebind_missing(self.ledger, b, rid, [paths[2]])
        self.assertEqual(len(r2["registered"]), 1)
        self.assertEqual(r2["registered"][0]["item_id"], lost_iid)
        self.assertTrue(r2["registered"][0]["confirm_token"])
        self.assertEqual(r2["inserted_count"], 0)
        after = DB.get_upload_batch_detail(self.ledger, b, limit=10)
        self.assertEqual(after["total"], 3)
        self.assertEqual(sorted(x["item_id"] for x in after["items"]), ids_before)
        # resending all already-registered paths returns all originals without DB mutation
        r3 = UB.register_rebind_missing(self.ledger, b, rid, paths)
        self.assertEqual([x["relative_path"] for x in r3["registered"]], paths)
        self.assertEqual([x["item_id"] for x in r3["registered"]], [r1["registered"][0]["item_id"], r1["registered"][1]["item_id"], lost_iid])
        self.assertEqual(r3["inserted_count"], 0)
        self.assertEqual(DB.get_upload_batch_detail(self.ledger, b, limit=10)["total"], 3)
        # original token from retry works for real processing (token from lost response also still valid)
        tok2 = r2["registered"][0]["confirm_token"]
        meta = {"file_size": len(good), "file_mtime_ms": 7, "file_fingerprint": f"{len(good)}:7"}
        with mock.patch.object(UB, "_parse_tax_pdf_single", return_value=(self._tax("AXI95345678901"), "coord")):
            rp = UB.process_upload_item(
                self.ledger, b, lost_iid, raw_bytes=good, is_retry=True,
                rebind_id=rid, confirm_token=tok2, confirm_meta=meta,
            )
        self.assertEqual(rp["status"], "success", rp)
        self.assertEqual(self._count_tax("AXI95345678901"), 1)
        # tampered/missing binding is rejected rather than returning a stale item
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE t_upload_batch_item SET file_sha256=%s WHERE ledger_code=%s AND batch_id=%s AND item_id=%s", ("0" * 64, self.ledger, b, lost_iid))
            conn.commit()
        with self.assertRaises(ValueError):
            UB.register_rebind_missing(self.ledger, b, rid, [paths[2]])
        # closed session cannot be reused
        UB.close_rebind_session(rid)
        with self.assertRaises(ValueError):
            UB.register_rebind_missing(self.ledger, b, rid, [paths[0]])


del _V05Base

if __name__ == "__main__":
    unittest.main()
