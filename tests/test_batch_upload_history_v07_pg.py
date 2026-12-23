#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v07 regression tests: auto-rematch snapshot binding, pagination, cleanup and retry bound."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pg_db as DB
import wb_upload_batch as UB
import workbench_server as SRV
from tests.test_batch_upload_history_v06_pg import TestBatchUploadV06PG as _V06Base


_cls_setup = _V06Base.setUpClass.__func__
_cls_teardown = _V06Base.tearDownClass.__func__


class TestBatchUploadV07PG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        return _cls_setup(cls)

    @classmethod
    def tearDownClass(cls):
        return _cls_teardown(cls)

    setUp = _V06Base.setUp
    tearDown = _V06Base.tearDown
    _seed_master = _V06Base._seed_master
    _batch = _V06Base._batch
    _make_tax_pdf = _V06Base._make_tax_pdf

    def _count_tax(self, no):
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_12_tax WHERE ledger_code = %s AND tax_no = %s", (self.ledger, no))
                return int(cur.fetchone()["c"])

    def _total_files(self, bid):
        return int(DB.get_upload_batch_detail(self.ledger, bid, limit=5)["batch"]["total_files"])

    def test_V0701_http_confirm_requires_session_bound_snapshot_with_real_pdf(self):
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
                with urlopen(req, timeout=30) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            pdf_a = self._make_tax_pdf("AXI76345678901")
            pdf_b = self._make_tax_pdf("AXI76345678902")
            self.assertEqual(len(pdf_a), len(pdf_b), "replacement fixture must have equal size")
            sha_a = hashlib.sha256(pdf_a).hexdigest()
            sha_b = hashlib.sha256(pdf_b).hexdigest()
            rel = "v7/AXI76345678901.pdf"
            meta = {"file_size": len(pdf_a), "file_mtime_ms": 100, "file_fingerprint": f"{len(pdf_a)}:100"}
            snap_a = {"file_sha256": sha_a, "file_size": len(pdf_a), "file_mtime_ms": 100, "file_fingerprint": f"{len(pdf_a)}:100"}

            st, created = call("POST", "/api/upload-batches/create", {"source_mode": "remote_http", "source_label": "v0701-a", "expected_total": 1})
            self.assertEqual(st, 200)
            b1 = created["batch"]["batch_id"]
            st, op = call("POST", "/api/upload-batches/rebind-open", {"batch_id": b1})
            self.assertEqual(st, 200)
            rid1 = op["rebind_id"]
            st, _ = call("POST", "/api/upload-batches/rebind-candidates", {
                "rebind_id": rid1, "batch_id": b1, "complete": True,
                "candidates": [{"relative_path": rel, "file_name": "AXI76345678901.pdf", **meta, "file_sha256": sha_a}],
            })
            self.assertEqual(st, 200)
            st, mm = call("POST", "/api/upload-batches/rebind-match", {"batch_id": b1, "rebind_id": rid1})
            self.assertEqual(st, 200)
            self.assertEqual(mm["unregistered_count"], 1)

            # missing confirmation summary rejected, nothing inserted
            st, cf_missing = call("POST", "/api/upload-batches/rebind-confirm", {"batch_id": b1, "rebind_id": rid1, "paths": [rel]})
            self.assertEqual(st, 400)
            self.assertFalse(cf_missing.get("ok"))
            self.assertEqual(self._total_files(b1), 0)
            wrong = {"file_sha256": sha_b, "file_size": len(pdf_a), "file_mtime_ms": 100, "file_fingerprint": f"{len(pdf_a)}:100"}
            st, cf_wrong = call("POST", "/api/upload-batches/rebind-confirm", {
                "batch_id": b1, "rebind_id": rid1, "paths": [rel], "confirmations": {rel: wrong},
            })
            self.assertEqual(st, 400)
            self.assertFalse(cf_wrong.get("ok"))
            self.assertEqual(self._total_files(b1), 0)
            # size mismatch rejected
            bad_size = dict(snap_a, file_size=len(pdf_a) + 1)
            st, cf_size = call("POST", "/api/upload-batches/rebind-confirm", {
                "batch_id": b1, "rebind_id": rid1, "paths": [rel], "confirmations": {rel: bad_size},
            })
            self.assertEqual(st, 400)
            self.assertEqual(self._total_files(b1), 0)
            # snapshot from selection time accepted, real PDF parses into the correct tax record and attachment
            st, cf_ok = call("POST", "/api/upload-batches/rebind-confirm", {
                "batch_id": b1, "rebind_id": rid1, "paths": [rel], "confirmations": {rel: snap_a},
            })
            self.assertEqual(st, 200)
            self.assertTrue(cf_ok.get("ok"), cf_ok)
            reg = cf_ok["registered"][0]
            self.assertEqual(reg["relative_path"], rel)
            self.assertTrue(reg["confirm_token"])
            st, r1 = call("POST", "/api/upload-batches/process-item", {
                "batch_id": b1, "item_id": reg["item_id"], "data": base64.b64encode(pdf_a).decode("ascii"),
                "is_retry": True, "rebind_id": rid1, "confirm_token": reg["confirm_token"], **meta,
            })
            self.assertEqual(st, 200)
            self.assertEqual(r1["status"], "success", r1)
            self.assertEqual(self._count_tax("AXI76345678901"), 1)
            self.assertEqual(self._count_tax("AXI76345678902"), 0)
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT record_id FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI76345678901"))
                    rec = cur.fetchone()["record_id"]
                    cur.execute("SELECT storage_path, sha256 FROM attachments WHERE ledger_code=%s AND table_name=%s AND record_id=%s", (self.ledger, "12 \u7a05\u55ae\u660e\u7d30", rec))
                    att = cur.fetchone()
            self.assertEqual(att["sha256"], sha_a)
            self.assertTrue((self.storage_dir / att["storage_path"]).is_file())

            # replacement before confirm: new session holds new digest; stale original snapshot is rejected
            rel2 = "v7/AXI76345678902.pdf"
            st2, c2 = call("POST", "/api/upload-batches/create", {"source_mode": "remote_http", "source_label": "v0701-b", "expected_total": 1})
            self.assertEqual(st2, 200)
            b2 = c2["batch"]["batch_id"]
            st2, o2 = call("POST", "/api/upload-batches/rebind-open", {"batch_id": b2})
            rid2 = o2["rebind_id"]
            call("POST", "/api/upload-batches/rebind-candidates", {
                "rebind_id": rid2, "batch_id": b2, "complete": True,
                "candidates": [{"relative_path": rel2, "file_name": "AXI76345678902.pdf", **meta, "file_sha256": sha_a}],
            })
            st2, m2 = call("POST", "/api/upload-batches/rebind-match", {"batch_id": b2, "rebind_id": rid2})
            self.assertEqual(st2, 200)
            st2, o3 = call("POST", "/api/upload-batches/rebind-open", {"batch_id": b2})
            rid3 = o3["rebind_id"]
            call("POST", "/api/upload-batches/rebind-candidates", {
                "rebind_id": rid3, "batch_id": b2, "complete": True,
                "candidates": [{"relative_path": rel2, "file_name": "AXI76345678902.pdf", **meta, "file_sha256": sha_b}],
            })
            st2, m3 = call("POST", "/api/upload-batches/rebind-match", {"batch_id": b2, "rebind_id": rid3})
            self.assertEqual(st2, 200)
            self.assertEqual(m3["unregistered_candidates"][0]["file_sha256"], sha_b)
            st2, cf_stale = call("POST", "/api/upload-batches/rebind-confirm", {
                "batch_id": b2, "rebind_id": rid3, "paths": [rel2], "confirmations": {rel2: snap_a},
            })
            self.assertEqual(st2, 400)
            self.assertEqual(self._total_files(b2), 0)
            snap_b = {"file_sha256": sha_b, "file_size": len(pdf_b), "file_mtime_ms": 100, "file_fingerprint": f"{len(pdf_b)}:100"}
            st2, cf_b = call("POST", "/api/upload-batches/rebind-confirm", {
                "batch_id": b2, "rebind_id": rid3, "paths": [rel2], "confirmations": {rel2: snap_b},
            })
            self.assertEqual(st2, 200)
            reg_b = cf_b["registered"][0]
            st2, rb = call("POST", "/api/upload-batches/process-item", {
                "batch_id": b2, "item_id": reg_b["item_id"], "data": base64.b64encode(pdf_b).decode("ascii"),
                "is_retry": True, "rebind_id": rid3, "confirm_token": reg_b["confirm_token"], **meta,
            })
            self.assertEqual(st2, 200)
            self.assertEqual(rb["status"], "success", rb)
            self.assertEqual(self._count_tax("AXI76345678902"), 1)
            self.assertEqual(self._count_tax("AXI76345678901"), 1)
            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT record_id FROM t_12_tax WHERE ledger_code=%s AND tax_no=%s", (self.ledger, "AXI76345678902"))
                    rec_b = cur.fetchone()["record_id"]
                    cur.execute("SELECT storage_path, sha256 FROM attachments WHERE ledger_code=%s AND table_name=%s AND record_id=%s", (self.ledger, "12 \u7a05\u55ae\u660e\u7d30", rec_b))
                    att_b = cur.fetchone()
            self.assertEqual(att_b["sha256"], sha_b)
            self.assertTrue((self.storage_dir / att_b["storage_path"]).is_file())

            # local folder unregistered candidate: same name/size/mtime replacement gets new digest on rematch
            folder = Path(self.tmpdir.name) / "v07_local"
            folder.mkdir()
            fp = folder / "AXI76345678901.pdf"
            fp.write_bytes(pdf_a)
            os.utime(fp, ns=(1_700_000_000_000_000_000, 1_700_000_000_123_000_000))
            b3 = self._batch(1, "v0701-local", mode="local_folder")
            sid = UB.FOLDER_SESSIONS.create_session(str(folder))["session_id"]
            try:
                lm1 = UB.match_rebound_local_session(self.ledger, b3, sid, limit=0, changed_limit=0, unregistered_limit=100)
                self.assertEqual(lm1["unregistered_total"], 1)
                self.assertEqual(lm1["unregistered_candidates"][0]["file_sha256"], sha_a)
                fp.write_bytes(pdf_b)
                os.utime(fp, ns=(1_700_000_000_000_000_000, 1_700_000_000_123_000_000))
                lm2 = UB.match_rebound_local_session(self.ledger, b3, sid, limit=0, changed_limit=0, unregistered_limit=100)
                r2_id = lm2["rebind_id"]
                new_meta = lm2["unregistered_candidates"][0]
                new_rel = new_meta["relative_path"]
                self.assertEqual(new_meta["file_sha256"], sha_b)
                self.assertEqual(new_meta["file_size"], len(pdf_a))
                self.assertEqual(new_meta["file_fingerprint"], f"{len(pdf_a)}:1700000000123")
                with self.assertRaises(ValueError):
                    UB.register_rebind_missing(self.ledger, b3, r2_id, [new_rel], confirmations={new_rel: snap_a})
                self.assertEqual(self._total_files(b3), 0)
                reg_l = UB.register_rebind_missing(self.ledger, b3, r2_id, [new_rel], confirmations={
                    new_rel: {"file_sha256": sha_b, "file_size": len(pdf_b), "file_fingerprint": new_meta["file_fingerprint"]},
                })
                self.assertEqual(len(reg_l["registered"]), 1)
                self.assertEqual(self._total_files(b3), 1)
                it_l = DB.get_upload_batch_detail(self.ledger, b3, limit=5)["items"][0]
                self.assertEqual(it_l["file_sha256"], sha_b)
            finally:
                UB.FOLDER_SESSIONS.close_session(sid)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=5)


del _V06Base

if __name__ == "__main__":
    unittest.main()
