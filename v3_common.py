#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PostgreSQL 相容層（取代舊版 lark-cli 包裝，提供相同介面供所有報表與匯入模組使用）。"""
import pg_db as DB


def use_http():
    return False


def run(*args, **kwargs):
    raise RuntimeError("PostgreSQL 版不呼叫 lark-cli")


def table_list(base):
    return DB.table_list(base)


def field_list(base, table):
    return DB.field_list(base, table)


def record_list(base, table, limit=200, offset=0, sort=None, filter_json=None):
    return DB.record_list(base, table, limit=limit, offset=offset)


def all_records(base, table, page=200, maxn=10000000, parallel=1):
    return DB.all_records(base, table)


def batch_create(base, table, records, chunk=1000):
    ids = []
    for i in range(0, len(records), chunk):
        part = records[i:i + chunk]
        # 支援兩種輸入：[{fields: {...}}] 或直接 [{...}]
        clean = [r["fields"] if isinstance(r, dict) and set(r.keys()) == {"fields"} and isinstance(r["fields"], dict) else r
                 for r in part]
        ids.extend(DB.batch_create(base, table, clean))
    return ids


def batch_update(base, table, mapping, chunk=1000):
    items = list(mapping.items())
    for i in range(0, len(items), chunk):
        DB.batch_update(base, table, dict(items[i:i + chunk]))


def batch_delete(base, table, record_ids):
    return DB.batch_delete(base, table, record_ids)


def cell(v):
    """取出儲存格純值"""
    if v is None:
        return None
    if isinstance(v, list):
        vals = []
        for x in v:
            if isinstance(x, dict):
                vals.append(x.get("text") or x.get("name") or x.get("id") or "")
            else:
                vals.append(str(x))
        return vals
    if isinstance(v, dict):
        return v.get("text") or v.get("name") or v.get("id")
    return v


def s(v):
    """轉單一字串"""
    x = cell(v)
    if isinstance(x, list):
        return " / ".join([str(i) for i in x if i not in (None, "")])
    return "" if x is None else str(x)


def record_ids(v):
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, dict):
                if isinstance(x.get("record_ids"), list):
                    out.extend(str(i) for i in x["record_ids"] if i)
                elif x.get("id"):
                    out.append(str(x["id"]))
                elif x.get("record_id"):
                    out.append(str(x["record_id"]))
            elif x:
                out.append(str(x))
        return out
    if isinstance(v, dict):
        if isinstance(v.get("record_ids"), list):
            return [str(i) for i in v["record_ids"] if i]
        if v.get("id"):
            return [str(v["id"])]
    if isinstance(v, str) and v:
        return [v]
    return []
