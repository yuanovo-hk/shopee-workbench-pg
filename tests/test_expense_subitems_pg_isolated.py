#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""完全獨立的真實 PostgreSQL 整合測試（嚴格禁止連線正式資料庫或在正式庫建立 schema）。

執行策略（二擇一，絕不回退到正式 config.json / .env 連線）：
1. 本機安裝有 PostgreSQL 伺服器二進位檔（initdb + pg_ctl）時：
   於系統臨時目錄啟動全新獨立臨時 PostgreSQL 實例（獨立 data dir + 隨機空閒 loopback port），
   執行完整真實 PostgreSQL 驗證後停止並刪除臨時目錄。
2. 顯式設定環境變數 TEST_PG_DSN 時：
   先嚴格比對 config.json / config.local.json / .env 與預設正式參數，若指向正式庫則直接拒絕；
   僅允許連線明確隔離的獨立測試資料庫。
若本機既無 initdb/pg_ctl 亦未設定 TEST_PG_DSN，則以 unittest.skip 跳過並清楚說明原因。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import pg_db as DB
import v3_build_wallet_report as WR
import wb_cache
import wb_core as C
import wb_reports


def _parse_dsn_target(dsn: str):
    """解析 libpq key=value 或 postgresql:// URL 為正規化 (host, port, dbname)。"""
    raw = (dsn or "").strip()
    if not raw:
        return ("", 0, "")
    if raw.startswith(("postgres://", "postgresql://")):
        u = urlparse(raw)
        host = (u.hostname or "127.0.0.1").lower()
        port = int(u.port or 5432)
        dbname = (u.path or "").lstrip("/")
        return (host, port, dbname)
    kv = {
        k.lower(): (v1 or v2)
        for k, v1, v2 in re.findall(r"(\w+)\s*=\s*(?:'([^']*)'|(\S+))", raw)
    }
    host = (kv.get("host") or "127.0.0.1").lower()
    port = int(kv.get("port") or 5432)
    dbname = kv.get("dbname") or kv.get("database") or ""
    return (host, port, dbname)


def _production_targets():
    """收集正式設定檔（config.json / config.local.json / .env）之 (host, port, dbname) 禁止清單。"""
    targets = {
        ("127.0.0.1", 5433, "shopee_finance"),
        ("localhost", 5433, "shopee_finance"),
    }
    for fn in ("config.json", "config.local.json"):
        p = ROOT / fn
        if p.is_file():
            try:
                pg = (json.loads(p.read_text(encoding="utf-8-sig")) or {}).get("pg") or {}
                h = str(pg.get("host") or "127.0.0.1").lower()
                pt = int(pg.get("port") or 5433)
                db = str(pg.get("dbname") or "shopee_finance")
                targets.add((h, pt, db))
                if h in ("127.0.0.1", "localhost"):
                    targets.add(("localhost" if h == "127.0.0.1" else "127.0.0.1", pt, db))
            except Exception:
                pass
    env_p = ROOT / ".env"
    if env_p.is_file():
        env_map = {}
        for line in env_p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env_map[k.strip()] = v.strip().strip('"').strip("'")
        if any(k in env_map for k in ("PGHOST", "PGPORT", "PGDATABASE", "DATABASE_URL")):
            if env_map.get("DATABASE_URL"):
                targets.add(_parse_dsn_target(env_map["DATABASE_URL"]))
            else:
                targets.add((
                    (env_map.get("PGHOST") or "127.0.0.1").lower(),
                    int(env_map.get("PGPORT") or 5433),
                    env_map.get("PGDATABASE") or "shopee_finance",
                ))
    return targets


def assert_not_production_dsn(dsn: str):
    """嚴格阻擋指向正式資料庫的 DSN，避免任何誤連正式庫的風險。"""
    target = _parse_dsn_target(dsn)
    if not target[2]:
        raise RuntimeError("TEST_PG_DSN 缺少 dbname，已拒絕連線")
    if target in _production_targets():
        raise RuntimeError(
            f"安全防護阻擋：TEST_PG_DSN 指向正式資料庫目標 {target}！禁止使用正式連線執行測試。"
        )


def _find_local_pg_binaries():
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if initdb and pg_ctl:
        return initdb, pg_ctl
    pg_root = Path(r"C:\Program Files\PostgreSQL")
    if pg_root.is_dir():
        for ver_dir in sorted(pg_root.iterdir(), reverse=True):
            cand_init = ver_dir / "bin" / "initdb.exe"
            cand_ctl = ver_dir / "bin" / "pg_ctl.exe"
            if cand_init.is_file() and cand_ctl.is_file():
                return str(cand_init), str(cand_ctl)
    return None, None


def _pick_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestProductionDsnGuard(unittest.TestCase):
    """確保測試安全防護永遠拒絕連線正式資料庫。"""

    def test_guard_blocks_production_config_dsn(self):
        with self.assertRaises(RuntimeError):
            assert_not_production_dsn(
                "host=127.0.0.1 port=5433 dbname=shopee_finance user=shopee password=shopee_local_2026"
            )
        with self.assertRaises(RuntimeError):
            assert_not_production_dsn("postgresql://shopee:pw@localhost:5433/shopee_finance")
        # 指向完全獨立的測試庫與埠號才放行
        assert_not_production_dsn("host=127.0.0.1 port=55432 dbname=shopee_unit_test user=postgres")


class TestExpenseSubitemsStandalonePG(unittest.TestCase):
    """完全獨立 PostgreSQL 實例／測試庫整合測試（零接觸正式資料庫）。"""

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls._pg_ctl = None
        cls._pgdata = None
        cls._dsn = None
        cls._mode = None

        env_dsn = (os.environ.get("TEST_PG_DSN") or "").strip()
        if env_dsn:
            assert_not_production_dsn(env_dsn)
            cls._dsn = env_dsn
            cls._mode = "external_test_db"
            return

        initdb, pg_ctl = _find_local_pg_binaries()
        if not (initdb and pg_ctl):
            raise unittest.SkipTest(
                "本機未安裝獨立 PostgreSQL 二進位檔（initdb/pg_ctl）且未提供獨立 TEST_PG_DSN；"
                "依安全規範嚴格禁止連線正式資料庫或在正式庫建立測試 schema，故略過本整合測試。"
            )

        cls._tmpdir = tempfile.TemporaryDirectory(prefix="shopee_ephemeral_pg_")
        cls._pgdata = str(Path(cls._tmpdir.name) / "pgdata")
        logfile = str(Path(cls._tmpdir.name) / "pg.log")
        port = _pick_free_port()

        subprocess.run(
            [initdb, "-D", cls._pgdata, "-U", "pgtest", "--auth=trust", "--encoding=UTF8", "--no-locale"],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            [pg_ctl, "-D", cls._pgdata, "-l", logfile, "-o", f"-h 127.0.0.1 -p {port} -k ''", "start"],
            check=True, capture_output=True, text=True,
        )
        cls._pg_ctl = pg_ctl
        cls._dsn = f"host=127.0.0.1 port={port} dbname=postgres user=pgtest"
        cls._mode = "ephemeral_local_pg"

    @classmethod
    def tearDownClass(cls):
        if cls._pg_ctl and cls._pgdata:
            subprocess.run(
                [cls._pg_ctl, "-D", cls._pgdata, "-m", "fast", "stop"],
                capture_output=True, text=True,
            )
        if cls._tmpdir:
            cls._tmpdir.cleanup()

    def setUp(self):
        self.schema = "iso_test_" + secrets.token_hex(6)
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{self.schema}"')

        iso_dsn = f"{self._dsn} options=-csearch_path={self.schema}"
        self.iso_dsn = iso_dsn
        self.pool = ConnectionPool(
            conninfo=iso_dsn,
            min_size=1,
            max_size=4,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
            timeout=10.0,
        )
        DB._apply_schema(self.pool)
        DB.reset_single_ledger_cache()
        wb_cache._cache_clear()
        self.ledger = "shop_main"
        self._patches = [
            mock.patch.object(DB, "get_pool", return_value=self.pool),
        ]
        for p in self._patches:
            p.start()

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

    def _insert_expense(self, rid, ym, sub, amt=100.0):
        fields = {
            "編號": f"{ym}-雜-{rid}",
            "結算年月": ym,
            "營運商": "營運商甲",
            "費用類別": "雜支",
            "日期": f"{ym[:4]}/{ym[4:6]}/10",
            "細項分類": sub,
            "幣別": "RMB",
            "原幣金額": amt,
            "匯率": 1.0,
            "台幣TWD": 0.0,
            "折合RMB": amt,
        }
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO t_17_expense (record_id, ledger_code, fields) VALUES (%s, %s, %s::jsonb)",
                    (rid, self.ledger, json.dumps(fields, ensure_ascii=False)),
                )
            conn.commit()

    def test_standalone_pg_normalization_unique_index_and_immutable_history(self):
        self._insert_expense("e1", "202612", "郵  資", 40.0)
        self._insert_expense("e2", "202612", "\u00a0郵\u202f\u3000資\u00a0", 50.0)
        self._insert_expense("e3", "202612", "Ads Fee", 60.0)
        self._insert_expense("e4", "202611", "ads\u00a0\u202ffee", 70.0)
        self._insert_expense("e5", "202612", "\u3000運費\u3000", 80.0)

        ls = DB.list_expense_subitems(self.ledger)
        by_name = {x["name"]: x for x in ls["items"]}
        self.assertEqual(by_name["郵 資"]["usage_count"], 2)
        self.assertEqual(by_name["Ads Fee"]["usage_count"], 2)
        self.assertEqual(by_name["運費"]["usage_count"], 1)

        # 更名不改歷史帳目
        DB.update_expense_subitem(self.ledger, by_name["郵 資"]["record_id"], "快遞郵資")
        # 刪除已引用分類不改歷史帳目
        d = DB.delete_expense_subitem(self.ledger, by_name["Ads Fee"]["record_id"])
        self.assertEqual(d["preserved_expense_count"], 2)

        # 原子新增驗證：停用分類必拒、啟用分類可寫入
        with self.assertRaises(ValueError):
            DB.create_expense_record_validated(self.ledger, {"結算年月": "202612", "營運商": "甲", "原幣金額": 10}, raw_sub="Ads Fee")
        rid_ok, f_ok = DB.create_expense_record_validated(
            self.ledger, {"結算年月": "202612", "營運商": "甲", "原幣金額": 10}, raw_sub="快遞郵資"
        )
        self.assertEqual(f_ok["細項分類"], "快遞郵資")

        # 原子編輯保留原前後全形空白
        upd_fw = DB.update_expense_record_validated(
            self.ledger, "e5", {"備註": "僅改備註"}, raw_sub="\u3000運費\u3000", sub_provided=True
        )
        self.assertEqual(upd_fw["細項分類"], "\u3000運費\u3000")

        # sort_order=999999 後再新增自動鉗制
        DB.create_expense_subitem(self.ledger, "尾項A", sort_order=999999)
        b = DB.create_expense_subitem(self.ledger, "尾項B")["item"]
        self.assertEqual(b["sort_order"], 999999)

        # 驗證歷史帳目 5 筆 + 新建 1 筆完整存在
        exp = wb_reports.fetch_expenses(force=True)
        self.assertEqual(len(exp["items"]), 6)
        self.assertNotIn("Ads Fee", exp["subs"])

    def _wait_for_lock_waiter(self, blocker_pid, timeout=5.0):
        deadline = time.monotonic() + timeout
        with psycopg.connect(self.iso_dsn, autocommit=True, row_factory=dict_row) as obs:
            while time.monotonic() < deadline:
                with obs.cursor() as cur:
                    cur.execute(
                        """
                        SELECT pid FROM pg_stat_activity
                        WHERE wait_event_type = 'Lock'
                          AND %s = ANY(pg_blocking_pids(pid))
                        """,
                        (blocker_pid,),
                    )
                    if cur.fetchone():
                        return True
                time.sleep(0.05)
        return False

    def test_dual_connection_lock_wait_scenarios_1_2_3_and_same_ledger(self):
        """真實雙 psycopg 連線併發等鎖回歸（時序 ① UPSERT、時序 ② UPDATE、時序 ③ FOR SHARE、正常同碼）。"""
        # 初始化 shop_main 單庫基礎資料
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ledgers (code, year, label, is_active) VALUES (%s, %s, '測試單庫', TRUE)",
                    (self.ledger, self.ledger),
                )
                cur.execute(
                    "INSERT INTO t_02_person (record_id, ledger_code, fields) VALUES ('P', %s, %s::jsonb)",
                    (self.ledger, json.dumps({"名稱": "原人員", "角色": "營運商"}, ensure_ascii=False)),
                )
            conn.commit()
        DB.create_expense_subitem(self.ledger, "紙箱")

        # ---------- 正常同碼操作回歸 ----------
        DB.batch_create(self.ledger, "17 雜支帳本", [
            {"record_id": "E_SAME", "結算年月": "202512", "原幣金額": 100.0},
        ], preserve_ids=True, run_hooks=False)
        DB.batch_create(self.ledger, "17 雜支帳本", [
            {"record_id": "E_SAME", "結算年月": "202512", "原幣金額": 220.0},
        ], preserve_ids=True, run_hooks=False)
        self.assertEqual(DB.get_record(self.ledger, "17 雜支帳本", "E_SAME")["原幣金額"], 220.0)
        DB.batch_update(self.ledger, "02 人", {"P": {"名稱": "原人員_同碼"}}, run_hooks=True, audit=True)
        self.assertEqual(DB.get_record(self.ledger, "02 人", "P")["名稱"], "原人員_同碼")
        rid_ok, _ = DB.create_expense_record_validated(
            self.ledger, {"結算年月": "202612", "營運商": "原人員_同碼", "原幣金額": 50.0}, raw_sub="紙箱"
        )
        self.assertTrue(rid_ok)

        # 本測試模擬「既有舊庫已含多帳套」的遷移相容情境：暫時停用單帳套觸發器並清空守衛列，
        # 驗證應用層仍會即時全庫偵測 MultipleLedgersError 並回滾（正式庫由觸發器直接從源頭阻擋）。
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                for _tbl in ("t_17_expense", "t_02_person", "t_01_company"):
                    cur.execute(f"ALTER TABLE {_tbl} DISABLE TRIGGER trg_single_ledger_guard")
                cur.execute("DELETE FROM t_single_ledger_guard")
            conn.commit()
        DB.reset_single_ledger_cache()

        # ---------- 時序 ①：連線 1 插入未提交 2024 EOLD(202412, 888)；連線 2 UPSERT 等鎖後提交 ----------
        box1 = {}
        with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as c1:
            with c1.cursor() as cur1:
                cur1.execute("SELECT pg_backend_pid() AS pid")
                pid1 = cur1.fetchone()["pid"]
                cur1.execute(
                    "INSERT INTO t_17_expense (record_id, ledger_code, fields) VALUES ('EOLD', '2024', %s::jsonb)",
                    (json.dumps({"結算年月": "202412", "原幣金額": 888.0}, ensure_ascii=False),),
                )

                def run_s1():
                    try:
                        DB.batch_create(self.ledger, "17 雜支帳本", [
                            {"record_id": "E_PRE", "結算年月": "202512", "原幣金額": 10.0},
                            {"record_id": "EOLD", "結算年月": "202512", "原幣金額": 30.0},
                        ], preserve_ids=True, run_hooks=False)
                    except Exception as exc:
                        box1["exc"] = exc

                t1 = threading.Thread(target=run_s1)
                t1.start()
                self.assertTrue(self._wait_for_lock_waiter(pid1))
                c1.commit()
                t1.join(timeout=5)
        self.assertIsInstance(box1.get("exc"), DB.MultipleLedgersError)
        with psycopg.connect(self.iso_dsn, autocommit=True, row_factory=dict_row) as chk:
            with chk.cursor() as cur:
                cur.execute("SELECT ledger_code, fields FROM t_17_expense WHERE record_id = 'EOLD'")
                r = cur.fetchone()
                self.assertEqual(r["ledger_code"], "2024")
                self.assertEqual(r["fields"]["結算年月"], "202412")
                self.assertEqual(r["fields"]["原幣金額"], 888.0)
                cur.execute("SELECT 1 FROM t_17_expense WHERE record_id = 'E_PRE'")
                self.assertIsNone(cur.fetchone())
                # 清理 2024 測項回到乾淨單庫以續測時序 ②
                cur.execute("DELETE FROM t_17_expense WHERE ledger_code = '2024'")

        # ---------- 時序 ②：連線 1 將人員 P 改為 2024 未提交；連線 2 batch_update 等鎖後提交 ----------
        with psycopg.connect(self.iso_dsn, autocommit=True, row_factory=dict_row) as chk:
            with chk.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM audit_logs")
                audit_before2 = cur.fetchone()["c"]
        box2 = {}
        with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as c1:
            with c1.cursor() as cur1:
                cur1.execute("SELECT pg_backend_pid() AS pid")
                pid1 = cur1.fetchone()["pid"]
                cur1.execute("UPDATE t_02_person SET ledger_code = '2024' WHERE record_id = 'P'")

                def run_s2():
                    try:
                        DB.batch_update(self.ledger, "02 人", {"P": {"名稱": "不該覆寫"}}, run_hooks=True, audit=True)
                    except Exception as exc:
                        box2["exc"] = exc

                t2 = threading.Thread(target=run_s2)
                t2.start()
                self.assertTrue(self._wait_for_lock_waiter(pid1))
                c1.commit()
                t2.join(timeout=5)
        self.assertIsInstance(box2.get("exc"), DB.MultipleLedgersError)
        with psycopg.connect(self.iso_dsn, autocommit=True, row_factory=dict_row) as chk:
            with chk.cursor() as cur:
                cur.execute("SELECT ledger_code, fields FROM t_02_person WHERE record_id = 'P'")
                pr = cur.fetchone()
                self.assertEqual(pr["ledger_code"], "2024")
                self.assertEqual(pr["fields"]["名稱"], "原人員_同碼")
                cur.execute("SELECT COUNT(*) AS c FROM audit_logs")
                self.assertEqual(cur.fetchone()["c"], audit_before2)
                # 還原人員 P 回到 shop_main 續測時序 ③
                cur.execute("UPDATE t_02_person SET ledger_code = %s WHERE record_id = 'P'", (self.ledger,))

        # ---------- 時序 ③：連線 1 鎖住紙箱列並插入 2024 列未提交；連線 2 FOR SHARE 等鎖後提交 ----------
        with psycopg.connect(self.iso_dsn, autocommit=True, row_factory=dict_row) as chk:
            with chk.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_17_expense")
                exp_before3 = cur.fetchone()["c"]
                cur.execute("SELECT COUNT(*) AS c FROM audit_logs")
                audit_before3 = cur.fetchone()["c"]
        box3 = {}
        with psycopg.connect(self.iso_dsn, autocommit=False, row_factory=dict_row) as c1:
            with c1.cursor() as cur1:
                cur1.execute("SELECT pg_backend_pid() AS pid")
                pid1 = cur1.fetchone()["pid"]
                cur1.execute(
                    "SELECT record_id FROM t_expense_subitem WHERE ledger_code = %s AND norm_name = '紙箱' FOR UPDATE",
                    (self.ledger,),
                )
                cur1.execute(
                    "INSERT INTO t_01_company (record_id, ledger_code, fields) VALUES ('C_EXT_24', '2024', '{}'::jsonb)"
                )

                def run_s3():
                    try:
                        DB.create_expense_record_validated(
                            self.ledger, {"結算年月": "202612", "營運商": "原人員_同碼", "原幣金額": 77.0}, raw_sub="紙箱"
                        )
                    except Exception as exc:
                        box3["exc"] = exc

                t3 = threading.Thread(target=run_s3)
                t3.start()
                self.assertTrue(self._wait_for_lock_waiter(pid1))
                c1.commit()
                t3.join(timeout=5)
        self.assertIsInstance(box3.get("exc"), DB.MultipleLedgersError)
        with psycopg.connect(self.iso_dsn, autocommit=True, row_factory=dict_row) as chk:
            with chk.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM t_17_expense")
                self.assertEqual(cur.fetchone()["c"], exp_before3)
                cur.execute("SELECT COUNT(*) AS c FROM audit_logs")
                self.assertEqual(cur.fetchone()["c"], audit_before3)

    def test_standalone_pg_wallet_schema_check_and_attachment_single_ledger_guard(self):
        """真實 PG 驗證：錢包報表 schema（含 seq/ledger_code/缺表順序與多帳套衝突）、批次附件 O(1) 掃描與異碼 409 防護。"""
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ledgers (code, year, label, is_active) VALUES (%s, %s, '測試單庫', TRUE)",
                    (self.ledger, self.ledger),
                )
            conn.commit()

        # 1) 空欄位目錄下 build() 仍透過 information_schema 核對成功
        with mock.patch.object(DB, "_fields_catalog", return_value={}):
            self.assertEqual(WR.build(), ("Transaction Report", "Transaction Detail"))

        # 2) 真實 PG 批次附件 O(1) 掃描（200 對帳單 + 20 稅單含缺檔）與 attachments 異碼衝突阻擋
        with tempfile.TemporaryDirectory() as tmp_stor:
            p_ok = Path(tmp_stor) / "attachments" / self.ledger
            p_bad = Path(tmp_stor) / "attachments" / "2024"
            p_ok.mkdir(parents=True, exist_ok=True)
            p_bad.mkdir(parents=True, exist_ok=True)
            (p_bad / "bad.pdf").write_bytes(b"%PDF-1.4\n%bad\n")

            with self.pool.connection() as conn:
                with conn.cursor() as cur:
                    for i in range(200):
                        tok = "att_stl_dup" if i in (0, 1) else (f"att_stl_disk_miss" if i == 198 else (f"att_stl_db_miss" if i == 199 else f"att_stl_{i}"))
                        if i not in (1, 199):
                            if i != 198:
                                (p_ok / f"{tok}.pdf").write_bytes(b"%PDF-1.4\n%ok\n")
                            cur.execute(
                                """
                                INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path)
                                VALUES (%s, %s, '10 對帳單彙總', %s, '對帳單PDF', %s, 'a', 12, %s)
                                """,
                                (tok, self.ledger, f"stl_{i}", f"{tok}.pdf", f"attachments/{self.ledger}/{tok}.pdf"),
                            )
                        cur.execute(
                            "INSERT INTO t_10_settlement (record_id, ledger_code, fields) VALUES (%s, %s, %s::jsonb)",
                            (f"stl_{i}", self.ledger, json.dumps({
                                "報表識別號": f"STL-s-{i:04d}", "賣場帳號": "s", "銷帳序號": f"{i:04d}",
                                "對帳單PDF": [{"name": f"{tok}.pdf", "file_token": tok}],
                            }, ensure_ascii=False)),
                        )
                    for i in range(20):
                        tok = "att_tax_disk_miss" if i == 18 else ("att_tax_db_miss" if i == 19 else f"att_tax_{i}")
                        if i != 19:
                            if i != 18:
                                (p_ok / f"{tok}.pdf").write_bytes(b"%PDF-1.4\n%ok\n")
                            cur.execute(
                                """
                                INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path)
                                VALUES (%s, %s, '12 稅單明細', %s, '稅單PDF', %s, 'a', 12, %s)
                                """,
                                (tok, self.ledger, f"tax_{i}", f"{tok}.pdf", f"attachments/{self.ledger}/{tok}.pdf"),
                            )
                        cur.execute(
                            "INSERT INTO t_12_tax (record_id, ledger_code, fields) VALUES (%s, %s, %s::jsonb)",
                            (f"tax_{i}", self.ledger, json.dumps({
                                "稅單號碼": f"AAI000000000{i:02d}", "統一編號": "12345678",
                                "進口貨物日期": "2026/01/15", "進口年月": "202601",
                                "稅單PDF": [{"name": f"{tok}.pdf", "file_token": tok}],
                            }, ensure_ascii=False)),
                        )
                conn.commit()

            scan_calls = []
            orig_resolve = DB.resolve_single_ledger

            def counting_resolve(force=False):
                scan_calls.append(force)
                return orig_resolve(force=force)

            with (
                mock.patch.object(DB, "storage_root", return_value=Path(tmp_stor)),
                mock.patch.object(DB, "resolve_single_ledger", side_effect=counting_resolve),
            ):
                wb_cache._cache_clear()
                scan_calls.clear()
                stl_res = wb_reports.fetch_settlements(force=True)
                self.assertEqual(len(stl_res["summary"]), 200)
                self.assertLessEqual(len(scan_calls), 3)
                stl_map = {x["_rid"]: x["_att_local"] for x in stl_res["summary"]}
                self.assertTrue(stl_map["stl_0"])
                self.assertTrue(stl_map["stl_1"])
                self.assertFalse(stl_map["stl_198"])
                self.assertFalse(stl_map["stl_199"])

                wb_cache._cache_clear()
                scan_calls.clear()
                tax_res = wb_reports.fetch_tax(force=True)
                self.assertEqual(len(tax_res["items"]), 20)
                self.assertLessEqual(len(scan_calls), 2)
                tax_map = {x["_rid"]: x["att_local"] for x in tax_res["items"]}
                self.assertTrue(tax_map["tax_0"])
                self.assertFalse(tax_map["tax_18"])
                self.assertFalse(tax_map["tax_19"])

                scan_calls.clear()
                q_res = wb_reports.query_tax(tax_id="12345678")
                self.assertEqual(len(q_res["items"]), 20)
                self.assertLessEqual(len(scan_calls), 2)

                self.assertIsNotNone(DB.get_attachment_path("att_stl_dup"))
                self.assertIsNone(DB.get_attachment_path("att_stl_dup", ledger="2024"))

                # 僅在 attachments 表插入第二個 ledger_code='2024'
                # 模擬既有舊庫已含多帳套：停用觸發器並清除守衛，驗證應用層仍即時偵測
                with self.pool.connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("ALTER TABLE attachments DISABLE TRIGGER trg_single_ledger_guard")
                        cur.execute("DELETE FROM t_single_ledger_guard")
                    conn.commit()
                DB.reset_single_ledger_cache()
                with self.pool.connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO attachments (token, ledger_code, table_name, record_id, field_name, filename, sha256, size_bytes, storage_path)
                            VALUES ('att_bad', '2024', '10 對帳單彙總', 'r2', '對帳單PDF', 'bad.pdf', 'b', 13, 'attachments/2024/bad.pdf')
                            """
                        )
                    conn.commit()
                with self.assertRaises(DB.MultipleLedgersError):
                    DB.get_attachment_path("att_stl_dup")
                with self.assertRaises(DB.MultipleLedgersError):
                    DB.get_attachment_path("att_bad")
                with self.assertRaises(DB.MultipleLedgersError):
                    wb_reports.fetch_settlements(force=True)
                with self.assertRaises(DB.MultipleLedgersError):
                    wb_reports.fetch_tax(force=True)
                with self.assertRaises(DB.MultipleLedgersError):
                    WR.build()

        # 3) 真實 PG DDL 破壞驗證：缺 seq、缺 ledger_code、缺表皆先拋準確 RuntimeError（非 UndefinedColumn/UndefinedTable）
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM attachments WHERE ledger_code = '2024'")
                cur.execute("ALTER TABLE t_wallet_report DROP COLUMN seq")
            conn.commit()
        with self.assertRaises(RuntimeError) as cm_seq:
            WR.build()
        self.assertIn("t_wallet_report", str(cm_seq.exception))
        self.assertIn("seq", str(cm_seq.exception))

        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE t_wallet_report ADD COLUMN seq BIGSERIAL")
                cur.execute("ALTER TABLE t_wallet_report DROP COLUMN ledger_code CASCADE")
            conn.commit()
        with self.assertRaises(RuntimeError) as cm_lc:
            WR.build()
        self.assertIn("t_wallet_report", str(cm_lc.exception))
        self.assertIn("ledger_code", str(cm_lc.exception))

        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DROP TABLE t_wallet_report")
            conn.commit()
        with self.assertRaises(RuntimeError) as cm_tbl:
            WR.build()
        self.assertIn("t_wallet_report", str(cm_tbl.exception))
        self.assertIn("schema.sql", str(cm_tbl.exception))

    def test_cold_start_wallet_build_missing_ledger_code_and_empty_db(self):
        """真正冷啟回歸（不預套 schema.sql、不替換 get_pool）：驗證 3 張表缺 ledger_code 精確報錯與全新空庫冷啟成功。"""
        # 暫時停用 setUp 中對 DB.get_pool 的 mock，走真實 DB.get_pool() -> _apply_schema()
        for p in reversed(self._patches):
            p.stop()
        try:
            # 案例 1~3：既有單一表已存在但缺 ledger_code，冷啟呼叫 WR.build() 精確指出表名與 ledger_code
            for bad_tbl in ("t_wallet_report", "t_wallet_detail", "t_05_shop"):
                with self.subTest(cold_start_missing_ledger_code=bad_tbl):
                    cold_schema = "iso_cold_" + secrets.token_hex(6)
                    cold_dsn = f"{self._dsn} options=-csearch_path={cold_schema}"
                    with psycopg.connect(self._dsn, autocommit=True) as adm:
                        with adm.cursor() as cur:
                            cur.execute(f'CREATE SCHEMA "{cold_schema}"')
                            cur.execute(
                                f"""
                                CREATE TABLE "{cold_schema}"."{bad_tbl}" (
                                    record_id TEXT PRIMARY KEY,
                                    seq BIGSERIAL,
                                    fields JSONB NOT NULL DEFAULT '{{}}'::jsonb
                                )
                                """
                            )
                    DB.close_pool()
                    DB.reset_single_ledger_cache()
                    wb_cache._cache_clear()
                    try:
                        with mock.patch.object(DB, "pg_dsn", return_value=cold_dsn):
                            with self.assertRaises(RuntimeError) as cm:
                                WR.build()
                        msg = str(cm.exception)
                        self.assertIn(bad_tbl, msg)
                        self.assertIn("ledger_code", msg)
                        self.assertIsNone(DB._POOL)
                        self.assertFalse(DB._SCHEMA_READY)
                        # 確認系統未擅自補欄或改動既有表結構
                        with psycopg.connect(cold_dsn, autocommit=True, row_factory=dict_row) as chk:
                            with chk.cursor() as cur:
                                cur.execute(
                                    """
                                    SELECT 1 FROM information_schema.columns
                                    WHERE table_schema = %s AND table_name = %s AND column_name = 'ledger_code'
                                    """,
                                    (cold_schema, bad_tbl),
                                )
                                self.assertIsNone(cur.fetchone())
                    finally:
                        DB.close_pool()
                        DB.reset_single_ledger_cache()
                        with psycopg.connect(self._dsn, autocommit=True) as adm:
                            with adm.cursor() as cur:
                                cur.execute(f'DROP SCHEMA IF EXISTS "{cold_schema}" CASCADE')

            # 案例 4：全新空庫冷啟呼叫 WR.build() -> 正常執行 schema.sql 建表建索引並初始化 'main'
            empty_schema = "iso_empty_" + secrets.token_hex(6)
            empty_dsn = f"{self._dsn} options=-csearch_path={empty_schema}"
            with psycopg.connect(self._dsn, autocommit=True) as adm:
                with adm.cursor() as cur:
                    cur.execute(f'CREATE SCHEMA "{empty_schema}"')
            DB.close_pool()
            DB.reset_single_ledger_cache()
            wb_cache._cache_clear()
            try:
                with mock.patch.object(DB, "pg_dsn", return_value=empty_dsn):
                    rep, det = WR.build()
                    self.assertEqual((rep, det), ("Transaction Report", "Transaction Detail"))
                    self.assertTrue(DB._SCHEMA_READY)
                    self.assertIsNotNone(DB._POOL)
                    self.assertEqual(DB.resolve_single_ledger(), "main")
            finally:
                DB.close_pool()
                DB.reset_single_ledger_cache()
                with psycopg.connect(self._dsn, autocommit=True) as adm:
                    with adm.cursor() as cur:
                        cur.execute(f'DROP SCHEMA IF EXISTS "{empty_schema}" CASCADE')
        finally:
            for p in self._patches:
                p.start()


if __name__ == "__main__":
    unittest.main(verbosity=2)
