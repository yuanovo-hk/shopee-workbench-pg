#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""輕量記憶體快取（PostgreSQL 查詢本身為毫秒級，此快取僅減少高頻畫面重算）。"""
import threading
import time

_cache: dict[str, dict] = {}
_cache_lock = threading.Lock()
_upload_lock = threading.Lock()
_cache_epoch = 0
_global_clear_epoch = 0
_namespace_epochs: dict[str, int] = {}
CACHE_TTL = 120
CACHE_MAX_ENTRIES = 128


def _cache_boot():
    pass


def _cache_namespace(key: str) -> str:
    """從快取鍵或前綴萃取命名空間（冒號前第一段）。"""
    s = str(key or "").strip()
    if not s:
        return ""
    return s.split(":", 1)[0]


def _cache_version(namespace: str | None = None) -> int | tuple[int, int]:
    """回傳快取失效版本號，用於防止遲到查詢回填過期資料。

    - 指定 namespace（或完整 key）時回傳 (global_clear_epoch, ns_epoch)，
      僅於全清 _cache_clear() 或同命名空間／涵蓋前綴清除時遞增；
    - 未指定時回傳全域 _cache_epoch 以相容既有無參數呼叫端。
    """
    with _cache_lock:
        if namespace is None:
            return _cache_epoch
        ns = _cache_namespace(namespace)
        if ns not in _namespace_epochs:
            _namespace_epochs[ns] = 0
        return (_global_clear_epoch, _namespace_epochs[ns])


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
        if expected_epoch is not None:
            if isinstance(expected_epoch, tuple):
                ns = _cache_namespace(key)
                cur_ep = (_global_clear_epoch, _namespace_epochs.get(ns, 0))
                if cur_ep != expected_epoch:
                    return data
            elif _cache_epoch != expected_epoch:
                return data
        if len(_cache) >= CACHE_MAX_ENTRIES and key not in _cache:
            oldest = min(_cache.items(), key=lambda kv: kv[1]["ts"])[0]
            _cache.pop(oldest, None)
        _cache[key] = {"ts": time.monotonic(), "data": data}
    return data


def _cache_clear(*prefixes):
    global _cache_epoch, _global_clear_epoch
    with _cache_lock:
        _cache_epoch += 1
        if not prefixes:
            _global_clear_epoch += 1
            _cache.clear()
            return
        touched_ns = set()
        for p in prefixes:
            ps = str(p or "").strip()
            if not ps:
                continue
            ns = _cache_namespace(ps)
            if ns:
                touched_ns.add(ns)
            for existing_ns in list(_namespace_epochs):
                if existing_ns == ps or existing_ns.startswith(ps + ":") or existing_ns.startswith(ps):
                    touched_ns.add(existing_ns)
        for ns in touched_ns:
            _namespace_epochs[ns] = _namespace_epochs.get(ns, 0) + 1
        for k in list(_cache):
            if any(k == p or k.startswith(p + ":") or k.startswith(p) for p in prefixes):
                _cache.pop(k, None)


import pg_db as _pg_db
_pg_db.register_multi_ledger_conflict_hook(_cache_clear)
