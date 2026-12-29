# -*- coding: utf-8 -*-
"""收支管理回歸與整合測試（驗證、彙總、HTTP API、憑證圖片上傳／讀取／刪除、軟刪除保護與關帳鎖定）。"""
import base64
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib import request as urlreq
from urllib.error import HTTPError

import pg_db as DB
import wb_cache as CACHE
import wb_cashflow as CF
import workbench_server as WS


# 1x1 合法 PNG 圖片位元組
SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=="
)


class TestCashflowValidationAndSummary(unittest.TestCase):
    def test_validate_entry_basic_and_fx(self):
        data, err = CF.validate_cf_entry_payload({
            "date": "2026-12-01",
            "ym": "202611",
            "subject_code": "c001",
            "summary": "西平100號租金",
            "voucher": "收據",
            "txn_type": "支出",
            "amount": "62000",
            "channel": "存/匯",
            "payer": "BOSS",
        })
        self.assertIsNone(err)
        self.assertEqual(data["ym_key"], "202611")
        self.assertEqual(data["entry_date"], "2026-12-01")
        self.assertEqual(data["subject_code"], "C001")
        self.assertEqual(float(data["amount"]), 62000.0)

        # 外幣自動換算台幣（省略 amount）
        data2, err2 = CF.validate_cf_entry_payload({
            "date": "2026-11-12",
            "subject_code": "L002",
            "txn_type": "支出",
            "orig_cur": "RMB",
            "orig_amt": "15593",
            "fx_rate": "4.98",
            "channel": "存/匯",
        })
        self.assertIsNone(err2)
        self.assertEqual(data2["ym_key"], "202611")
        self.assertAlmostEqual(float(data2["amount"]), 77653.14, places=2)
        self.assertEqual(data2["orig_cur"], "RMB")

    def test_validate_entry_rejects_bad_inputs(self):
        _, err = CF.validate_cf_entry_payload({"date": "2026-11-01", "subject_code": "C001", "amount": "0"})
        self.assertIn("大於 0", err)
        _, err = CF.validate_cf_entry_payload({"date": "bad", "subject_code": "C001", "amount": "100"})
        self.assertIn("日期", err)
        _, err = CF.validate_cf_entry_payload({"date": "2026-11-01", "subject_code": "C001", "amount": "100", "txn_type": "暫付"})
        self.assertIn("收/支", err)

    def test_build_summary_exact_totals(self):
        items = [
            {"ym": "202611", "project_code": "C", "project_name": "辦公室", "subject_code": "C001", "subject_name": "辦公室", "txn_type": "支出", "amount": 62000.0, "channel": "存/匯"},
            {"ym": "202611", "project_code": "C", "project_name": "辦公室", "subject_code": "C002", "subject_name": "辦公室人事費用", "txn_type": "支出", "amount": 579.25, "channel": "零用金"},
            {"ym": "202611", "project_code": "L", "project_name": "倉儲項目", "subject_code": "L002", "subject_name": "現貨倉儲", "txn_type": "收入", "amount": 8827.0, "channel": "存/匯"},
            {"ym": "202610", "project_code": "E", "project_name": "蝦皮", "subject_code": "E001", "subject_name": "蝦皮管銷", "txn_type": "支出", "amount": 1000.0, "channel": "零用金"},
        ]
        s_nov = CF.build_cashflow_summary(items, ym="202611")
        self.assertEqual(s_nov["total_count"], 3)
        self.assertAlmostEqual(s_nov["income_total"], 8827.0, places=2)
        self.assertAlmostEqual(s_nov["expense_total"], 62579.25, places=2)
        self.assertAlmostEqual(s_nov["net_total"], 8827.0 - 62579.25, places=2)

        ch_map = {c["channel"]: c for c in s_nov["channels"]}
        self.assertAlmostEqual(ch_map["存/匯"]["expense"], 62000.0, places=2)
        self.assertAlmostEqual(ch_map["存/匯"]["income"], 8827.0, places=2)
        self.assertAlmostEqual(ch_map["零用金"]["expense"], 579.25, places=2)

        p_map = {p["code"]: p for p in s_nov["projects"]}
        self.assertAlmostEqual(p_map["C"]["expense"], 62579.25, places=2)
        self.assertAlmostEqual(p_map["L"]["balance"], 8827.0, places=2)


class _InMemoryCashflowBackend:
    """用於測試 HTTP 層與憑證檔案存取之輕量記憶體替身。"""

    def __init__(self, tmp_dir):
        self.root = Path(tmp_dir)
        self.projects = [
            {"record_id": f"p_{c}", "code": c, "name": n, "label": f"{c}{n}", "sort_order": s, "is_active": True, "subject_count": 0, "usage_count": 0}
            for c, n, s in DB.DEFAULT_CF_PROJECTS
        ]
        self.subjects = [
            {"record_id": f"s_{c}", "code": c, "name": n, "label": f"{c}{n}", "project_code": p, "project_name": "", "project_label": p, "txn_scope": sc, "txn_scope_label": DB.CF_TXN_SCOPES.get(sc, "收支皆可"), "sort_order": s, "is_active": True, "usage_count": 0}
            for c, n, p, s, sc in DB.DEFAULT_CF_SUBJECTS
        ]
        self.entries = {}
        self.attachments = {}
        self.locked_yms = set()
        self.options = []
        for ot, (_lbl, _col, defs) in DB.CF_OPTION_TYPES.items():
            for idx, nm in enumerate(defs, start=1):
                self.options.append({
                    "record_id": f"opt_{ot}_{idx}", "opt_type": ot, "name": nm,
                    "sort_order": idx * 10, "is_active": True, "usage_count": 0,
                })
        self._seq = 0

    def list_cf_options(self, ledger, opt_type=None, include_inactive=False):
        grouped = {"payer": [], "channel": [], "voucher": []}
        items = []
        for o in self.options:
            if opt_type and o["opt_type"] != opt_type:
                continue
            if not include_inactive and not o["is_active"]:
                continue
            items.append(dict(o))
            grouped[o["opt_type"]].append(dict(o))
        return {"ok": True, "items": items, "options": grouped}

    def create_cf_option(self, ledger, opt_type, name, sort_order=100, operator="管理者"):
        ot = DB._cf_clean_opt_type(opt_type)
        nm = DB._cf_clean_name(name, max_len=40)
        if any(o["is_active"] and o["opt_type"] == ot and o["name"].lower() == nm.lower() for o in self.options):
            raise ValueError(f"{nm} 已存在")
        item = {"record_id": f"opt_{len(self.options)+1}", "opt_type": ot, "name": nm, "sort_order": int(sort_order or 100), "is_active": True, "usage_count": 0}
        self.options.append(item)
        return {"ok": True, "item": dict(item)}

    def update_cf_option(self, ledger, record_id, name=None, sort_order=None, operator="管理者"):
        o = next((x for x in self.options if x["record_id"] == record_id and x["is_active"]), None)
        if not o:
            raise LookupError("找不到此設定選項")
        if name is not None:
            o["name"] = DB._cf_clean_name(name, max_len=40)
        if sort_order is not None:
            o["sort_order"] = int(sort_order)
        return {"ok": True, "item": dict(o)}

    def delete_cf_option(self, ledger, record_id, operator="管理者"):
        o = next((x for x in self.options if x["record_id"] == record_id and x["is_active"]), None)
        if not o:
            raise LookupError("找不到此設定選項")
        o["is_active"] = False
        return {"ok": True, "record_id": record_id, "opt_type": o["opt_type"], "name": o["name"], "usage_count": 0}

    def list_cf_projects(self, ledger, include_inactive=False):
        return {"ok": True, "items": [dict(p) for p in self.projects if include_inactive or p["is_active"]]}

    def list_cf_subjects(self, ledger, include_inactive=False):
        return {"ok": True, "items": [dict(s) for s in self.subjects if include_inactive or s["is_active"]]}

    def list_cf_entries(self, ledger):
        return [dict(v) for v in reversed(list(self.entries.values()))]

    def create_cf_entry(self, ledger, data, operator="管理者"):
        if data["ym_key"] in self.locked_yms:
            raise DB.MonthLockedError([data["ym_key"]], "收支帳本")
        subj = next((s for s in self.subjects if s["is_active"] and s["code"] == data["subject_code"]), None)
        if not subj:
            raise ValueError(f"找不到啟用中的會計科目「{data['subject_code']}」")
        DB._assert_cf_subject_scope(subj, data["txn_type"])
        self._seq += 1
        rid = f"cf_{self._seq}"
        item = {
            "record_id": rid, "seq": self._seq,
            "ym": data["ym_key"], "date": data["entry_date"],
            "project_code": subj["project_code"], "subject_code": subj["code"],
            "subject_name": subj["name"], "subject_label": subj["label"],
            "summary": data["summary"], "voucher": data["voucher"],
            "txn_type": data["txn_type"], "amount": float(data["amount"]),
            "orig_cur": data.get("orig_cur") or "",
            "orig_amt": float(data["orig_amt"]) if data.get("orig_amt") is not None else None,
            "fx_rate": float(data["fx_rate"]) if data.get("fx_rate") is not None else None,
            "channel": data["channel"], "vendor": data.get("vendor") or "",
            "payer": data.get("payer") or "", "note": data.get("note") or "",
            "attachments": [], "created_at": "", "updated_at": "",
        }
        self.entries[rid] = item
        return dict(item)

    def update_cf_entry(self, ledger, record_id, data, operator="管理者"):
        if record_id not in self.entries:
            raise LookupError("找不到此筆收支紀錄")
        old = self.entries[record_id]
        if old["ym"] in self.locked_yms or data["ym_key"] in self.locked_yms:
            raise DB.MonthLockedError([data["ym_key"]], "收支帳本")
        subj = next((s for s in self.subjects if s["code"] == data["subject_code"]), None)
        old.update({
            "ym": data["ym_key"], "date": data["entry_date"],
            "project_code": subj["project_code"] if subj else old["project_code"],
            "subject_code": data["subject_code"],
            "subject_name": subj["name"] if subj else old["subject_name"],
            "subject_label": f"{data['subject_code']}{subj['name'] if subj else old['subject_name']}",
            "summary": data["summary"], "voucher": data["voucher"],
            "txn_type": data["txn_type"], "amount": float(data["amount"]),
            "channel": data["channel"], "vendor": data.get("vendor") or "",
            "payer": data.get("payer") or "", "note": data.get("note") or "",
        })
        return dict(old)

    def delete_cf_entry(self, ledger, record_id, operator="管理者"):
        if record_id not in self.entries:
            raise LookupError("找不到此筆收支紀錄")
        old = self.entries[record_id]
        if old["ym"] in self.locked_yms:
            raise DB.MonthLockedError([old["ym"]], "收支帳本")
        for a in list(old.get("attachments") or []):
            tok = a.get("file_token")
            p = self.attachments.pop(tok, None)
            if p and Path(p).is_file():
                Path(p).unlink(missing_ok=True)
        del self.entries[record_id]
        return {"ok": True, "record_id": record_id}

    def add_cf_attachment(self, ledger, record_id, filename, raw_bytes, mime="", operator="管理者"):
        if record_id not in self.entries:
            raise LookupError("找不到對應的收支紀錄")
        ent = self.entries[record_id]
        if ent["ym"] in self.locked_yms:
            raise DB.MonthLockedError([ent["ym"]], "收支帳本")
        ext = Path(filename).suffix.lower()
        if ext not in DB.CF_ALLOWED_ATT_EXTS:
            raise ValueError("憑證僅支援 JPG、PNG、WEBP、GIF 圖片或 PDF 檔案")
        tok = f"att_{len(self.attachments) + 1}"
        fp = self.root / f"{tok}{ext}"
        fp.write_bytes(raw_bytes)
        self.attachments[tok] = str(fp)
        att_obj = {"name": filename, "file_token": tok, "size": len(raw_bytes), "mime": mime or "image/png", "uploaded_at": "2026-12-30 00:00:00"}
        ent["attachments"].append(att_obj)
        return {"ok": True, "record_id": record_id, "attachment": att_obj, "attachments": list(ent["attachments"])}

    def delete_cf_attachment(self, ledger, record_id, token, operator="管理者"):
        if record_id not in self.entries:
            raise LookupError("找不到對應的收支紀錄")
        ent = self.entries[record_id]
        if ent["ym"] in self.locked_yms:
            raise DB.MonthLockedError([ent["ym"]], "收支帳本")
        before = len(ent["attachments"])
        ent["attachments"] = [a for a in ent["attachments"] if a["file_token"] != token]
        if len(ent["attachments"]) == before:
            raise LookupError("找不到指定的憑證附件")
        p = self.attachments.pop(token, None)
        if p and Path(p).is_file():
            Path(p).unlink(missing_ok=True)
        return {"ok": True, "record_id": record_id, "file_token": token, "attachments": list(ent["attachments"])}

    def get_attachment_path(self, token, ledger=None):
        p = self.attachments.get(token)
        return p if p and Path(p).is_file() else None


class TestCashflowHTTPAndVoucherUpload(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = _InMemoryCashflowBackend(self._tmp.name)
        CACHE._cache_clear()
        self._patches = [
            mock.patch.object(DB, "resolve_single_ledger", return_value="main"),
            mock.patch.object(DB, "list_cf_projects", side_effect=self.store.list_cf_projects),
            mock.patch.object(DB, "list_cf_subjects", side_effect=self.store.list_cf_subjects),
            mock.patch.object(DB, "list_cf_options", side_effect=self.store.list_cf_options),
            mock.patch.object(DB, "create_cf_option", side_effect=self.store.create_cf_option),
            mock.patch.object(DB, "update_cf_option", side_effect=self.store.update_cf_option),
            mock.patch.object(DB, "delete_cf_option", side_effect=self.store.delete_cf_option),
            mock.patch.object(DB, "list_cf_entries", side_effect=self.store.list_cf_entries),
            mock.patch.object(DB, "create_cf_entry", side_effect=self.store.create_cf_entry),
            mock.patch.object(DB, "update_cf_entry", side_effect=self.store.update_cf_entry),
            mock.patch.object(DB, "delete_cf_entry", side_effect=self.store.delete_cf_entry),
            mock.patch.object(DB, "add_cf_attachment", side_effect=self.store.add_cf_attachment),
            mock.patch.object(DB, "delete_cf_attachment", side_effect=self.store.delete_cf_attachment),
            mock.patch.object(DB, "get_attachment_path", side_effect=self.store.get_attachment_path),
        ]
        for p in self._patches:
            p.start()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), WS.H)
        self.port = self.srv.server_address[1]
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        for p in reversed(self._patches):
            p.stop()
        CACHE._cache_clear()
        self._tmp.cleanup()

    def _req(self, path, payload=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        if payload is not None:
            req = urlreq.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        else:
            req = urlreq.Request(url, method="GET")
        try:
            with urlreq.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except HTTPError as e:
            return e.code, e.headers.get("Content-Type", ""), e.read()

    def test_crud_voucher_upload_preview_delete_and_lock(self):
        # 1. 新增收支
        st, _, raw = self._req("/api/cashflow/create", {
            "record": {
                "date": "2026-11-06", "ym": "202611", "subject_code": "C001",
                "summary": "西平100號租金", "voucher": "收據", "txn_type": "支出",
                "amount": 62000, "channel": "存/匯", "payer": "BOSS",
            }
        })
        self.assertEqual(st, 200)
        created = json.loads(raw)
        self.assertTrue(created["ok"])
        rid = created["record_id"]

        # 2. 上傳憑證圖片（含 data URL 前綴）
        data_url = "data:image/png;base64," + base64.b64encode(SAMPLE_PNG).decode("ascii")
        st, _, raw = self._req("/api/cashflow/attachment/upload", {
            "record_id": rid, "name": "rent_receipt.png", "data": data_url
        })
        self.assertEqual(st, 200)
        up = json.loads(raw)
        self.assertTrue(up["ok"])
        att = up["attachment"]
        self.assertTrue(att["is_image"])
        self.assertIn("/att?", att["url"])

        # 3. 透過 /att 實際讀取圖片原檔
        st, ctype, img_bytes = self._req(att["url"])
        self.assertEqual(st, 200)
        self.assertEqual(ctype, "image/png")
        self.assertEqual(img_bytes, SAMPLE_PNG)

        # 4. 拒絕不允許的副檔名
        st, _, raw = self._req("/api/cashflow/attachment/upload", {
            "record_id": rid, "name": "bad.exe", "data": base64.b64encode(b"123").decode("ascii")
        })
        self.assertEqual(st, 400)
        self.assertFalse(json.loads(raw)["ok"])

        # 5. GET /api/cashflow 包含該筆與其附件
        st, _, raw = self._req("/api/cashflow")
        self.assertEqual(st, 200)
        cf = json.loads(raw)
        self.assertEqual(len(cf["items"]), 1)
        self.assertEqual(len(cf["items"][0]["attachments"]), 1)
        self.assertAlmostEqual(cf["summary"]["expense_total"], 62000.0, places=2)

        # 6. 關帳鎖定月份後，禁止編輯／上傳附件／刪除
        self.store.locked_yms.add("202611")
        st, _, raw = self._req("/api/cashflow/attachment/upload", {
            "record_id": rid, "name": "second.png", "data": data_url
        })
        self.assertEqual(st, 423)
        st, _, raw = self._req("/api/cashflow/delete", {"record_id": rid})
        self.assertEqual(st, 423)

        # 7. 解鎖後移除單一附件與刪除收支
        self.store.locked_yms.remove("202611")
        st, _, raw = self._req("/api/cashflow/attachment/delete", {
            "record_id": rid, "file_token": att["file_token"]
        })
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(raw)["attachments"]), 0)

        st, _, raw = self._req("/api/cashflow/delete", {"record_id": rid})
        self.assertEqual(st, 200)
        st, _, raw = self._req("/api/cashflow")
        self.assertEqual(len(json.loads(raw)["items"]), 0)

    def test_option_crud_and_meta_endpoint(self):
        st, _, raw = self._req("/api/cashflow/meta")
        self.assertEqual(st, 200)
        meta = json.loads(raw)
        self.assertIn("options", meta)
        self.assertIn("payer", meta["options"])
        self.assertIn("channel", meta["options"])
        self.assertIn("voucher", meta["options"])

        st, _, raw = self._req("/api/cashflow/options/create", {"opt_type": "channel", "name": "LINE Pay"})
        self.assertEqual(st, 200)
        oid = json.loads(raw)["item"]["record_id"]

        st, _, raw = self._req("/api/cashflow/options/update", {"record_id": oid, "name": "LINE Pay 商業版", "sort_order": 55})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["item"]["name"], "LINE Pay 商業版")

        # 允許使用自訂金流記帳
        st, _, raw = self._req("/api/cashflow/create", {
            "record": {
                "date": "2026-11-10", "ym": "202611", "subject_code": "E001",
                "summary": "測試自訂金流", "voucher": "收據", "txn_type": "支出",
                "amount": 250, "channel": "LINE Pay 商業版", "payer": "BOSS",
            }
        })
        self.assertEqual(st, 200)

        st, _, raw = self._req("/api/cashflow/options/delete", {"record_id": oid})
        self.assertEqual(st, 200)

        # 驗證第 1 層防呆：C001 為僅限支出，不可記為收入
        st, _, raw = self._req("/api/cashflow/create", {
            "record": {
                "date": "2026-11-10", "ym": "202611", "subject_code": "C001",
                "summary": "誤記收入", "voucher": "無", "txn_type": "收入",
                "amount": 500, "channel": "零用金",
            }
        })
        self.assertEqual(st, 400)
        self.assertIn("僅限支出", json.loads(raw)["error"])


if __name__ == "__main__":
    unittest.main()
