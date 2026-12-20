#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""工作台 GitHub 自動檢查與一鍵更新模組（支援群暉 NAS Docker 與 Windows 本機）。"""
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import json
from pathlib import Path

import pg_db as DB

HERE = Path(__file__).resolve().parent
DEFAULT_REPO = "https://github.com/yuanovo-hk/shopee-workbench-pg.git"
DEFAULT_BRANCH = "main"

_lock = threading.Lock()
_cache = {"ts": 0.0, "data": None}
_CACHE_TTL = 600.0
_restarting = False


def _update_cfg():
    cfg = DB.load_config().get("update") or {}
    repo = (os.environ.get("SHOPEE_UPDATE_REPO") or cfg.get("repo") or DEFAULT_REPO).strip()
    branch = (os.environ.get("SHOPEE_UPDATE_BRANCH") or cfg.get("branch") or DEFAULT_BRANCH).strip() or DEFAULT_BRANCH
    return repo, branch


def _repo_slug(repo_url):
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", repo_url or "")
    return m.group(1) if m else ""


def _auth_repo_url(repo_url):
    tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if tok and repo_url.startswith("https://") and "@" not in repo_url.split("//", 1)[1]:
        return repo_url.replace("https://", f"https://x-access-token:{tok}@", 1)
    return repo_url


def current_version():
    vf = HERE / "VERSION"
    if vf.is_file():
        v = vf.read_text(encoding="utf-8-sig").strip().splitlines()
        if v and v[0].strip():
            return v[0].strip()
    return "v1.0.0-pg"


def _git(*args, timeout=20):
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not env.get("HTTPS_PROXY") and not env.get("https_proxy"):
        proxies = urllib.request.getproxies()
        p_https = proxies.get("https") or proxies.get("http")
        p_http = proxies.get("http") or p_https
        if p_http:
            env["HTTP_PROXY"] = p_http
        if p_https:
            env["HTTPS_PROXY"] = p_https
    cmd = ["git", "-C", str(HERE), "-c", f"safe.directory={HERE}"] + list(args)
    kw = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "timeout": timeout, "env": env}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, **kw)


def _has_git():
    return (HERE / ".git").exists()


def current_commit():
    if not _has_git():
        return ""
    try:
        r = _git("rev-parse", "--short", "HEAD", timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def is_docker():
    return os.path.exists("/.dockerenv")


def is_supervised():
    # Docker 容器由 restart: unless-stopped 自動重啟；本機 Windows 亦支援平滑重啟
    return _has_git()


def version_info():
    repo, branch = _update_cfg()
    return {
        "ok": True,
        "version": current_version(),
        "commit": current_commit(),
        "supervised": is_supervised(),
        "docker": is_docker(),
        "restarting": _restarting,
        "repo": _repo_slug(repo),
        "branch": branch,
    }


def _check_via_github_api(repo_url, branch, cur_ver):
    slug = _repo_slug(repo_url)
    if not slug:
        return {"ok": False, "error": "尚未設定有效的 GitHub 倉庫網址。"}
    raw_url = f"https://raw.githubusercontent.com/{slug}/{branch}/VERSION"
    req = urllib.request.Request(raw_url, headers={"User-Agent": "shopee-workbench-pg"})
    tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            remote_ver = resp.read().decode("utf-8", "replace").strip().splitlines()[0].strip()
    except Exception as e:
        return {"ok": False, "error": f"無法連線至 GitHub 檢查更新：{str(e)[:120]}"}
    avail = bool(remote_ver and remote_ver != cur_ver)
    return {
        "ok": True,
        "current": cur_ver,
        "latest": remote_ver or cur_ver,
        "commit": "",
        "notes": "（目前資料夾非 Git 倉庫，僅可檢查版本；請以 Git 方式部署至群暉 NAS 以啟用一鍵更新）",
        "available": avail,
    }


def check_update(force=False):
    now = time.monotonic()
    with _lock:
        if not force and _cache["data"] is not None and (now - _cache["ts"]) < _CACHE_TTL:
            return _cache["data"]

    repo, branch = _update_cfg()
    cur_ver = current_version()
    cur_sha = current_commit()

    if not _has_git():
        res = _check_via_github_api(repo, branch, cur_ver)
        if res.get("ok"):
            with _lock:
                _cache["ts"] = now
                _cache["data"] = res
        return res

    auth_url = _auth_repo_url(repo)
    try:
        r_fetch = _git("fetch", auth_url, f"refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=25)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "連線 GitHub 逾時，請確認網路連線後重試。"}
    except FileNotFoundError:
        return {"ok": False, "error": "系統未安裝 git，無法檢查更新。"}
    except Exception as e:
        return {"ok": False, "error": f"檢查更新失敗：{str(e)[:120]}"}

    if r_fetch.returncode != 0:
        err = (r_fetch.stderr or r_fetch.stdout or "").strip()
        if "Repository not found" in err or "not found" in err.lower():
            return {"ok": False, "error": f"找不到 GitHub 倉庫（{_repo_slug(repo)}），請確認倉庫已建立且已推送初始版本。"}
        return {"ok": False, "error": f"無法從 GitHub 拉取版本資訊：{err[:160]}"}

    r_sha = _git("rev-parse", "--short", f"origin/{branch}", timeout=5)
    rem_sha = r_sha.stdout.strip() if r_sha.returncode == 0 else ""

    r_ver = _git("show", f"origin/{branch}:VERSION", timeout=5)
    rem_ver = (r_ver.stdout.strip().splitlines()[0].strip()
               if r_ver.returncode == 0 and r_ver.stdout.strip() else cur_ver)

    r_cnt = _git("rev-list", "--count", f"HEAD..origin/{branch}", timeout=5)
    try:
        behind = int((r_cnt.stdout or "0").strip()) if r_cnt.returncode == 0 else 0
    except ValueError:
        behind = 0

    notes = ""
    if behind > 0:
        r_log = _git("log", f"HEAD..origin/{branch}", "--pretty=format:• %s (%ad)", "--date=short", "-n", "12", timeout=5)
        if r_log.returncode == 0 and r_log.stdout.strip():
            notes = r_log.stdout.strip()
        else:
            notes = f"有 {behind} 筆新更新可安裝。"
    else:
        r_last = _git("log", "-1", "--pretty=format:目前版本提交：%s (%ad)", "--date=short", timeout=5)
        notes = r_last.stdout.strip() if r_last.returncode == 0 else ""

    latest_label = rem_ver if (rem_ver != cur_ver or behind == 0) else f"{rem_ver} ({rem_sha})"
    res = {
        "ok": True,
        "current": cur_ver,
        "latest": latest_label,
        "commit": rem_sha,
        "local_commit": cur_sha,
        "behind": behind,
        "notes": notes,
        "available": behind > 0,
    }
    with _lock:
        _cache["ts"] = now
        _cache["data"] = res
    return res


def _schedule_restart(shutdown_cb=None):
    global _restarting
    _restarting = True

    def _worker():
        time.sleep(0.7)
        try:
            if callable(shutdown_cb):
                shutdown_cb()
        except Exception:
            pass
        if is_docker():
            # Docker 容器設定 restart: unless-stopped，結束後會於 1~2 秒內自動重啟載入新版
            os._exit(0)
        # Windows 本機：啟動獨立重啟小幫手，待 8766 釋放後重新拉起 workbench_server.py
        helper = (
            "import os, subprocess, sys, time; "
            "time.sleep(1.2); "
            f"os.chdir({str(HERE)!r}); "
            "subprocess.Popen([sys.executable, '-B', 'workbench_server.py'], "
            "creationflags=getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))"
        )
        try:
            subprocess.Popen(
                [sys.executable, "-B", "-c", helper],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0),
            )
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=_worker, daemon=True).start()


def install_update(tag="", shutdown_cb=None):
    if not _has_git():
        return {"ok": False, "error": "目前資料夾不是 Git 倉庫，無法執行一鍵更新。"}
    repo, branch = _update_cfg()
    auth_url = _auth_repo_url(repo)

    with _lock:
        if _restarting:
            return {"ok": False, "error": "正在重新啟動中，請稍候。"}
        old_sha = current_commit()
        r_fetch = _git("fetch", auth_url, f"refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=30)
        if r_fetch.returncode != 0:
            err = (r_fetch.stderr or r_fetch.stdout or "").strip()
            return {"ok": False, "error": f"下載更新失敗：{err[:160]}"}

        r_req_diff = _git("diff", "--name-only", f"HEAD..origin/{branch}", "--", "requirements.txt", timeout=5)
        req_changed = bool(r_req_diff.returncode == 0 and "requirements.txt" in (r_req_diff.stdout or ""))

        r_pull = _git("merge", "--ff-only", f"origin/{branch}", timeout=20)
        if r_pull.returncode != 0:
            err = (r_pull.stderr or r_pull.stdout or "").strip()
            return {"ok": False, "error": f"無法自動合併更新（可能有未提交的本機修改）：{err[:160]}"}

        if req_changed:
            pip_res = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--no-cache-dir", "-r", str(HERE / "requirements.txt")],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
            )
            if pip_res.returncode != 0:
                return {"ok": False, "error": f"安裝新版 Python 套件失敗：{(pip_res.stderr or '')[:160]}"}

        _cache["ts"] = 0.0
        _cache["data"] = None
        new_ver = current_version()
        new_sha = current_commit()
        _schedule_restart(shutdown_cb=shutdown_cb)
        return {
            "ok": True,
            "old_commit": old_sha,
            "new_version": new_ver,
            "new_commit": new_sha,
            "restarting": True,
        }
