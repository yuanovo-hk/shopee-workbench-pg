#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""輕量記憶體快取（PostgreSQL 查詢本身為毫秒級，此快取僅減少高頻畫面重算）。"""
import threading
import time

_cache = {}
_cache_lock = threading.Lock()
_upload_lock = threading.Lock()
_cache_epoch = 0
CACHE_TTL = 120
CACHE_MAX_ENTRIES = 128


def _cache_boot():
    pass


def _cache_version():
    """回傳目前快取共用失效版本號，用於防止遲到查詢回填過期資料。"""
    with _cache_lock:
        return _cache_epoch


def _cache_get(key, force=False, loader=None):
    if force:
        return None
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if not entry:
            return None
        if now - entry["ts"] > CACHE_TTL:
            _cache.pop(key, None)
            return None
        return entry["data"]


def _cache_put(key, data, expected_epoch=None):
    with _cache_lock:
        if expected_epoch is not None and _cache_epoch != expected_epoch:
            return data
        if len(_cache) >= CACHE_MAX_ENTRIES and key not in _cache:
            oldest = min(_cache.items(), key=lambda kv: kv[1]["ts"])[0]
            _cache.pop(oldest, None)
        _cache[key] = {"ts": time.monotonic(), "data": data}
    return data


def _cache_clear(*prefixes):
    global _cache_epoch
    with _cache_lock:
        _cache_epoch += 1
        if not prefixes:
            _cache.clear()
            return
        for k in list(_cache):
            if any(k == p or k.startswith(p + ":") or k.startswith(p) for p in prefixes):
                _cache.pop(k, None)


import pg_db as _pg_db
_pg_db.register_multi_ledger_conflict_hook(_cache_clear)
