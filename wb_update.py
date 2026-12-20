#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""工作台 GitHub 自動檢查與一鍵更新模組（支援群暉 NAS Docker 與 Windows 本機）。"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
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


def _sanitize_err(msg):
    text = str(msg or "")
    tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if tok:
        text = text.replace(tok, "***")
    return re.sub(r"https://[^/@\s]+@", "https://***@", text)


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
    cmd = [
        "git",
        "-C", str(HERE),
        "-c", f"safe.directory={HERE}",
        "-c", "core.fileMode=false",
        "-c", "core.autocrlf=false",
    ] + list(args)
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


def is_appliance():
    return bool(is_docker() or os.environ.get("SHOPEE_APPLIANCE_UPDATE") == "1")


def is_supervised():
    # Docker / NAS 裝置模式即使上傳時漏掉 .git，也能自動補建並一鍵更新；本機 Windows 具備 .git 亦支援平滑重啟
    return bool(_has_git() or is_appliance())


def version_info():
    repo, branch = _update_cfg()
    return {
        "ok": True,
        "version": current_version(),
        "commit": current_commit(),
        "supervised": is_supervised(),
        "docker": is_docker(),
        "appliance": is_appliance(),
        "local_desktop": bool(os.name == "nt" and not is_docker()),
        "restarting": _restarting,
        "repo": _repo_slug(repo),
        "branch": branch,
    }


def _ensure_git_repo(repo_url, auth_url, branch):
    """當 NAS 上傳遺漏 .git 目錄時自動初始化 Git 並對接遠端（不將 GITHUB_TOKEN 寫入 .git/config）。"""
    if _has_git():
        return True, ""

    created_git = False
    try:
        r_init = _git("init", "-b", branch, timeout=15)
        if r_init.returncode != 0:
            r_init = _git("init", timeout=15)
            if r_init.returncode != 0:
                return False, _sanitize_err((r_init.stderr or r_init.stdout or "git init failed").strip())
            created_git = True
            r_br = _git("checkout", "-B", branch, timeout=10)
            if r_br.returncode != 0:
                _git("symbolic-ref", "HEAD", f"refs/heads/{branch}", timeout=10)
        else:
            created_git = True

        _git("config", "core.fileMode", "false", timeout=5)
        _git("config", "core.autocrlf", "false", timeout=5)

        r_rem = _git("remote", "set-url", "origin", repo_url, timeout=5)
        if r_rem.returncode != 0:
            r_rem = _git("remote", "add", "origin", repo_url, timeout=5)
            if r_rem.returncode != 0:
                raise RuntimeError(_sanitize_err((r_rem.stderr or r_rem.stdout or "git remote add failed").strip()))

        r_fetch = _git("fetch", auth_url, f"refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=30)
        if r_fetch.returncode != 0:
            raise RuntimeError(_sanitize_err((r_fetch.stderr or r_fetch.stdout or "git fetch failed").strip()))

        r_rst = _git("reset", "--mixed", f"origin/{branch}", timeout=15)
        if r_rst.returncode != 0:
            raise RuntimeError(_sanitize_err((r_rst.stderr or r_rst.stdout or "git reset failed").strip()))

        return True, ""
    except Exception as e:
        if created_git:
            shutil.rmtree(HERE / ".git", ignore_errors=True)
        return False, _sanitize_err(str(e))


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
        return {"ok": False, "error": f"無法連線至 GitHub 檢查更新：{_sanitize_err(str(e))[:120]}"}
    avail = bool(remote_ver and remote_ver != cur_ver)
    if is_appliance():
        notes = (
            "（偵測到未含 .git 資料夾；點選「立即更新」將自動補建 Git 並同步最新程式碼，不影響資料庫與原件）"
            if avail
            else "（目前版本已是最新；未含 .git 資料夾，日後有新版時按「立即更新」會自動補建 Git 同步）"
        )
    else:
        notes = "（目前資料夾非 Git 倉庫，僅可檢查版本；請以 Git 方式部署至群暉 NAS 以啟用一鍵更新）"
    return {
        "ok": True,
        "current": cur_ver,
        "latest": remote_ver or cur_ver,
        "commit": "",
        "notes": notes,
        "available": avail,
    }


def _check_via_ls_remote(repo_url, auth_url, branch, cur_ver):
    try:
        r_ls = _git("ls-remote", auth_url, f"refs/heads/{branch}", timeout=20)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "連線更新來源逾時，請確認網路連線後重試。"}
    except FileNotFoundError:
        return {"ok": False, "error": "系統未安裝 git，無法檢查更新。"}
    except Exception as e:
        return {"ok": False, "error": f"檢查更新失敗：{_sanitize_err(str(e))[:120]}"}
    if r_ls.returncode != 0:
        err = _sanitize_err((r_ls.stderr or r_ls.stdout or "").strip())
        return {"ok": False, "error": f"無法連線更新來源：{err[:160]}"}
    first = (r_ls.stdout or "").strip().splitlines()
    rem_sha = first[0].split()[0][:7] if first and first[0].split() else ""
    if not rem_sha:
        return {"ok": False, "error": f"遠端找不到分支 {branch}。"}
    notes = (
        "（偵測到未含 .git 資料夾；點選「立即更新」將自動補建 Git 並同步最新程式碼）"
        if is_appliance()
        else "（目前資料夾非 Git 倉庫，僅可透過遠端檢查）"
    )
    return {
        "ok": True,
        "current": cur_ver,
        "latest": f"{cur_ver} ({rem_sha})",
        "commit": rem_sha,
        "notes": notes,
        "available": True,
    }


def check_update(force=False):
    now = time.monotonic()
    with _lock:
        if not force and _cache["data"] is not None and (now - _cache["ts"]) < _CACHE_TTL:
            return _cache["data"]

    repo, branch = _update_cfg()
    cur_ver = current_version()
    cur_sha = current_commit()
    auth_url = _auth_repo_url(repo)

    if not _has_git():
        if _repo_slug(repo):
            res = _check_via_github_api(repo, branch, cur_ver)
        else:
            res = _check_via_ls_remote(repo, auth_url, branch, cur_ver)
        if res.get("ok"):
            with _lock:
                _cache["ts"] = now
                _cache["data"] = res
        return res

    try:
        r_fetch = _git("fetch", auth_url, f"refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=25)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "連線 GitHub 逾時，請確認網路連線後重試。"}
    except FileNotFoundError:
        return {"ok": False, "error": "系統未安裝 git，無法檢查更新。"}
    except Exception as e:
        return {"ok": False, "error": f"檢查更新失敗：{_sanitize_err(str(e))[:120]}"}

    if r_fetch.returncode != 0:
        err = _sanitize_err((r_fetch.stderr or r_fetch.stdout or "").strip())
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
    repo, branch = _update_cfg()
    auth_url = _auth_repo_url(repo)
    appliance = is_appliance()

    if not _has_git() and not appliance:
        return {"ok": False, "error": "目前資料夾不是 Git 倉庫，無法執行一鍵更新。"}

    with _lock:
        if _restarting:
            return {"ok": False, "error": "正在重新啟動中，請稍候。"}

        old_sha = current_commit()
        req_path = HERE / "requirements.txt"
        old_req_bytes = req_path.read_bytes() if req_path.is_file() else b""

        bootstrapped = False
        if not _has_git():
            ok_boot, err_boot = _ensure_git_repo(repo, auth_url, branch)
            if not ok_boot:
                return {"ok": False, "error": f"初始化 Git 更新環境失敗：{err_boot[:160]}"}
            bootstrapped = True

        if not bootstrapped:
            try:
                r_fetch = _git("fetch", auth_url, f"refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=30)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "下載更新逾時，請確認網路連線後重試。"}
            except FileNotFoundError:
                return {"ok": False, "error": "系統未安裝 git，無法執行一鍵更新。"}
            except Exception as e:
                return {"ok": False, "error": f"下載更新失敗：{_sanitize_err(str(e))[:160]}"}
            if r_fetch.returncode != 0:
                err = _sanitize_err((r_fetch.stderr or r_fetch.stdout or "").strip())
                return {"ok": False, "error": f"下載更新失敗：{err[:160]}"}

        if appliance:
            # 群暉 Docker / 裝置模式：強制對齊追蹤檔案至遠端最新版本，絕不執行 git clean，
            # 以 100% 保留未追蹤/忽略的 pgdata/、storage/、backups/、initdb/、.env、config.local.json
            r_co = _git("checkout", "-f", "-B", branch, f"origin/{branch}", timeout=20)
            if r_co.returncode != 0:
                err = _sanitize_err((r_co.stderr or r_co.stdout or "").strip())
                return {"ok": False, "error": f"切換更新分支失敗：{err[:160]}"}
            r_rst = _git("reset", "--hard", f"origin/{branch}", timeout=20)
            if r_rst.returncode != 0:
                err = _sanitize_err((r_rst.stderr or r_rst.stdout or "").strip())
                return {"ok": False, "error": f"套用更新檔案失敗：{err[:160]}"}
        else:
            r_pull = _git("merge", "--ff-only", f"origin/{branch}", timeout=20)
            if r_pull.returncode != 0:
                err = _sanitize_err((r_pull.stderr or r_pull.stdout or "").strip())
                return {"ok": False, "error": f"無法自動合併更新（可能有未提交的本機修改）：{err[:160]}"}

        new_req_bytes = req_path.read_bytes() if req_path.is_file() else b""
        req_changed = bool(req_path.is_file() and new_req_bytes != old_req_bytes)
        if req_changed:
            pip_res = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--default-timeout=100", "-r", str(req_path)],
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
