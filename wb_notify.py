# -*- coding: utf-8 -*-
"""門號到期儲值提醒：到期掃描、Lark／飛書群組機器人推播、本機密鑰管理與每日排程。"""
from __future__ import annotations

import base64
import calendar
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import urllib.error
import urllib.request

from psycopg.types.json import Jsonb

import pg_db as DB
import v3_common as V

HERE = Path(__file__).resolve().parent
LOCAL_CFG_PATH = HERE / "config.local.json"
TAIPEI_TZ = timezone(timedelta(hours=8))

NOTIFY_TYPE_PHONE_DUE = "phone_due"
DEFAULT_CONFIG = {
    "enabled": False,
    "advance_days": 7,
    "urgent_days": 3,
    "send_time": "09:00",
    "bound_only": False,
    "include_nodate": False,
    "at_all": False,
}

# 僅允許官方 Lark（國際版）與飛書（中國版）自訂機器人 Webhook，防止 SSRF
LARK_WEBHOOK_RE = re.compile(
    r"^https://open\.(?:larksuite\.com|feishu\.cn)/open-apis/bot/v2/hook/[A-Za-z0-9_-]{8,128}$"
)
TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

_SECRET_LOCK = threading.Lock()
_SCHED_LOCK = threading.Lock()
_SCHED_STOP = threading.Event()
_SCHED_THREAD: threading.Thread | None = None
_MAX_DAILY_RETRIES = 3


def _taipei_now() -> datetime:
    return datetime.now(TAIPEI_TZ)


def _taipei_today() -> date:
    return _taipei_now().date()


def _parse_date(val) -> date | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)) and val > 1e11:
        try:
            return datetime.fromtimestamp(val / 1000.0, tz=TAIPEI_TZ).date()
        except Exception:
            return None
    s = str(val).strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _add_natural_months(d: date, months: int) -> date:
    total = (d.year * 12 + (d.month - 1)) + months
    y, m0 = divmod(total, 12)
    m = m0 + 1
    last_day = calendar.monthrange(y, m)[1]
    return date(y, m, min(d.day, last_day))


def _fmt_slash(d: date | None) -> str:
    if not d:
        return ""
    return f"{d.year:04d}/{d.month:02d}/{d.day:02d}"


def _fmt_ts(ts) -> str:
    if not ts:
        return ""
    if hasattr(ts, "astimezone"):
        return ts.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return str(ts)


def _clamp_int(val, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val)
    except Exception:
        return default
    return max(lo, min(hi, n))


def _sanitize_cfg(raw: dict | None) -> dict:
    src = raw if isinstance(raw, dict) else {}
    adv = _clamp_int(src.get("advance_days"), DEFAULT_CONFIG["advance_days"], 1, 60)
    urg = _clamp_int(src.get("urgent_days"), DEFAULT_CONFIG["urgent_days"], 0, adv)
    st = str(src.get("send_time") or DEFAULT_CONFIG["send_time"]).strip()
    if not TIME_HHMM_RE.match(st):
        st = DEFAULT_CONFIG["send_time"]
    return {
        "enabled": bool(src.get("enabled", DEFAULT_CONFIG["enabled"])),
        "advance_days": adv,
        "urgent_days": urg,
        "send_time": st,
        "bound_only": bool(src.get("bound_only", DEFAULT_CONFIG["bound_only"])),
        "include_nodate": bool(src.get("include_nodate", DEFAULT_CONFIG["include_nodate"])),
        "at_all": bool(src.get("at_all", DEFAULT_CONFIG["at_all"])),
    }


def validate_lark_webhook_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    if not LARK_WEBHOOK_RE.match(u):
        raise ValueError(
            "Lark／飛書 Webhook 網址格式不符，應為 "
            "https://open.larksuite.com/open-apis/bot/v2/hook/... 或 "
            "https://open.feishu.cn/open-apis/bot/v2/hook/..."
        )
    return u


def _mask_webhook(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    idx = u.rfind("/")
    if idx < 0 or len(u) - idx <= 10:
        return u[:32] + "…"
    return f"{u[:idx + 1]}****{u[-6:]}"


def _read_local_secrets() -> tuple[str, str, bool]:
    """回傳 (webhook_url, secret, from_env)。環境變數優先，其次讀本機 config.local.json。"""
    env_url = (os.environ.get("LARK_WEBHOOK_URL") or "").strip()
    env_sec = (os.environ.get("LARK_WEBHOOK_SECRET") or "").strip()
    file_url, file_sec = "", ""
    with _SECRET_LOCK:
        if LOCAL_CFG_PATH.is_file():
            try:
                data = json.loads(LOCAL_CFG_PATH.read_text(encoding="utf-8"))
                nd = ((data.get("notify") or {}).get(NOTIFY_TYPE_PHONE_DUE)) or {}
                file_url = str(nd.get("lark_webhook_url") or "").strip()
                file_sec = str(nd.get("lark_secret") or "").strip()
            except Exception:
                pass
    url = env_url or file_url
    sec = env_sec or file_sec
    return url, sec, bool(env_url)


def _save_local_secrets(*, webhook_url=None, secret=None, clear_webhook=False, clear_secret=False) -> None:
    """僅將 Webhook／簽名密鑰存於本機 config.local.json（已列 .gitignore，不進資料庫備份）。"""
    with _SECRET_LOCK:
        data = {}
        if LOCAL_CFG_PATH.is_file():
            try:
                data = json.loads(LOCAL_CFG_PATH.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
        notify_root = data.setdefault("notify", {})
        if not isinstance(notify_root, dict):
            notify_root = {}
            data["notify"] = notify_root
        entry = notify_root.setdefault(NOTIFY_TYPE_PHONE_DUE, {})
        if not isinstance(entry, dict):
            entry = {}
            notify_root[NOTIFY_TYPE_PHONE_DUE] = entry

        if clear_webhook:
            entry.pop("lark_webhook_url", None)
        elif webhook_url is not None and str(webhook_url).strip():
            entry["lark_webhook_url"] = str(webhook_url).strip()

        if clear_secret:
            entry.pop("lark_secret", None)
        elif secret is not None and str(secret).strip():
            entry["lark_secret"] = str(secret).strip()

        tmp = LOCAL_CFG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(LOCAL_CFG_PATH)


# ==================== 資料庫存取（t_notify_config / t_notify_log） ====================

def get_db_config(ledger: str) -> tuple[dict, str]:
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT enabled, config, updated_at
                FROM t_notify_config
                WHERE ledger_code = %s AND notify_type = %s
                """,
                (ledger, NOTIFY_TYPE_PHONE_DUE),
            )
            row = cur.fetchone()
    if not row:
        return dict(DEFAULT_CONFIG), ""
    merged = dict(DEFAULT_CONFIG)
    if isinstance(row.get("config"), dict):
        merged.update(row["config"])
    merged["enabled"] = bool(row.get("enabled"))
    return _sanitize_cfg(merged), _fmt_ts(row.get("updated_at"))


def save_config(ledger: str, body: dict) -> dict:
    cur_cfg, _ = get_db_config(ledger)
    merged = dict(cur_cfg)
    for k in ("enabled", "advance_days", "urgent_days", "send_time", "bound_only", "include_nodate", "at_all"):
        if k in body:
            merged[k] = body[k]
    clean = _sanitize_cfg(merged)

    clear_wh = bool(body.get("clear_webhook"))
    clear_sc = bool(body.get("clear_secret"))
    raw_wh = str(body.get("webhook_url") or "").strip() if "webhook_url" in body else ""
    raw_sc = str(body.get("secret") or "").strip() if "secret" in body else ""
    if raw_wh and not clear_wh:
        validate_lark_webhook_url(raw_wh)

    # 若啟用通知，確認已有可用 Webhook
    cur_url, _, _ = _read_local_secrets()
    eff_url = "" if clear_wh else (raw_wh or cur_url)
    if clean["enabled"] and not eff_url:
        raise ValueError("啟用每日自動通知前，請先填寫有效的 Lark／飛書群組機器人 Webhook 網址")

    if clear_wh or clear_sc or raw_wh or raw_sc:
        _save_local_secrets(
            webhook_url=raw_wh if raw_wh else None,
            secret=raw_sc if raw_sc else None,
            clear_webhook=clear_wh,
            clear_secret=clear_sc,
        )

    cfg_json = {k: v for k, v in clean.items() if k != "enabled"}
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO t_notify_config (ledger_code, notify_type, enabled, config, updated_at)
                VALUES (%s, %s, %s, %s, now())
                ON CONFLICT (ledger_code, notify_type) DO UPDATE
                    SET enabled = EXCLUDED.enabled,
                        config = EXCLUDED.config,
                        updated_at = now()
                """,
                (ledger, NOTIFY_TYPE_PHONE_DUE, clean["enabled"], Jsonb(cfg_json)),
            )
    return get_status_payload(ledger)


def list_logs(ledger: str, limit: int = 20) -> list[dict]:
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, send_date, trigger_mode, status, due_count, overdue_cnt, soon_cnt,
                       summary, error_msg, created_at
                FROM t_notify_log
                WHERE ledger_code = %s AND notify_type = %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                (ledger, NOTIFY_TYPE_PHONE_DUE, max(1, min(100, int(limit or 20)))),
            )
            rows = cur.fetchall()
    return [
        {
            "id": r["id"],
            "send_date": r.get("send_date") or "",
            "trigger_mode": r.get("trigger_mode") or "schedule",
            "status": r.get("status") or "",
            "due_count": int(r.get("due_count") or 0),
            "overdue_cnt": int(r.get("overdue_cnt") or 0),
            "soon_cnt": int(r.get("soon_cnt") or 0),
            "summary": r.get("summary") or "",
            "error_msg": r.get("error_msg") or "",
            "created_at": _fmt_ts(r.get("created_at")),
        }
        for r in rows
    ]


def _insert_log(cur, ledger: str, *, send_date: str, trigger_mode: str, status: str,
                due_count: int = 0, overdue_cnt: int = 0, soon_cnt: int = 0,
                summary: str = "", error_msg: str = "") -> None:
    cur.execute(
        """
        INSERT INTO t_notify_log (
            ledger_code, notify_type, send_date, trigger_mode, status,
            due_count, overdue_cnt, soon_cnt, summary, error_msg
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            ledger, NOTIFY_TYPE_PHONE_DUE, send_date, trigger_mode, status,
            int(due_count), int(overdue_cnt), int(soon_cnt),
            str(summary or "")[:400], str(error_msg or "")[:500],
        ),
    )


# ==================== 門號到期掃描（與前端 phoneDueInfo 邏輯一致） ====================

def scan_phone_due(ledger: str, advance_days: int = 7, urgent_days: int = 3,
                   bound_only: bool = False, today: date | None = None) -> dict:
    ref_day = today or _taipei_today()
    adv = _clamp_int(advance_days, 7, 1, 60)
    urg = _clamp_int(urgent_days, 3, 0, adv)

    comp_recs = DB.all_records(ledger, "01 公司")
    phon_recs = DB.all_records(ledger, "04 門號")
    shop_recs = DB.all_records(ledger, "05 賣場")

    comp_map = {}
    for r in comp_recs:
        rid = r.get("record_id")
        if rid:
            cid = V.s(r.get("公司編號"))
            nm = V.s(r.get("名稱：公司／自然人"))
            comp_map[rid] = f"{cid} {nm}".strip()

    phone_shops: dict[str, list[str]] = {}
    for r in shop_recs:
        acct = V.s(r.get("賣場帳號"))
        if not acct:
            continue
        for phid in (V.record_ids(r.get("關聯：門號")) or []):
            phone_shops.setdefault(phid, []).append(acct)

    overdue = []
    soon = []
    nodate = []
    active_total = 0

    for r in phon_recs:
        stat = V.s(r.get("狀態"))
        if stat != "使用中":
            continue
        active_total += 1
        rid = r.get("record_id") or ""
        shops = phone_shops.get(rid, [])
        if bound_only and not shops:
            continue

        ptype = V.s(r.get("門號類型"))
        due = _parse_date(r.get("下次儲值/續約日"))
        est = False
        if not due and ptype == "預付卡":
            st = _parse_date(r.get("儲值/月租起始日"))
            if st:
                due = _add_natural_months(st, 1)
                est = True

        comp = " ".join(
            comp_map[i] for i in (V.record_ids(r.get("所屬公司")) or []) if comp_map.get(i)
        )
        base_item = {
            "num": V.s(r.get("電話號碼")),
            "name": V.s(r.get("姓名")),
            "owner": V.s(r.get("門號者")),
            "tel": V.s(r.get("電信公司")),
            "type": ptype,
            "mode": V.s(r.get("使用型態")),
            "fee": V.s(r.get("金額(月租or儲值)")),
            "shops": shops,
            "comp": comp,
            "due": _fmt_slash(due),
            "est": est,
        }
        if not due:
            if ptype == "預付卡":
                nodate.append(dict(base_item, status="nodate", days=None, urgent=False))
            continue

        days = (due - ref_day).days
        if days < 0:
            overdue.append(dict(base_item, status="overdue", days=days, urgent=True))
        elif days <= adv:
            soon.append(dict(base_item, status="soon", days=days, urgent=(days <= urg)))

    def _sort_key(x):
        return (0 if x["shops"] else 1, x["days"] if x["days"] is not None else 9999, x["num"])

    overdue.sort(key=_sort_key)
    soon.sort(key=_sort_key)
    nodate.sort(key=lambda x: (0 if x["shops"] else 1, x["num"]))

    need = overdue + soon
    urgent_list = [x for x in need if x["urgent"]]
    bound_need = sum(1 for x in need if x["shops"])
    return {
        "today": _fmt_slash(ref_day),
        "today_iso": ref_day.isoformat(),
        "advance_days": adv,
        "urgent_days": urg,
        "bound_only": bool(bound_only),
        "active_total": active_total,
        "overdue": overdue,
        "soon": soon,
        "nodate": nodate,
        "overdue_count": len(overdue),
        "soon_count": len(soon),
        "due_count": len(need),
        "urgent_count": len(urgent_list),
        "bound_need_count": bound_need,
        "nodate_count": len(nodate),
    }


# ==================== Lark／飛書群組機器人卡片與簽名 ====================

def _lark_sign(timestamp: int, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def _format_phone_line(item: dict) -> str:
    who = item.get("name") or item.get("owner") or "未填"
    tel = item.get("tel") or "—"
    fee = f"｜${item['fee']}" if item.get("fee") else ""
    est = " (推算)" if item.get("est") else ""
    if item["status"] == "overdue":
        st_txt = f"**逾期 {abs(item['days'])} 天**（{item['due']}{est}）"
    elif item["days"] == 0:
        st_txt = f"**今日到期**（{item['due']}{est}）"
    else:
        urg_tag = "🔥 " if item.get("urgent") else ""
        st_txt = f"{urg_tag}**剩 {item['days']} 天**（{item['due']}{est}）"
    shops = item.get("shops") or []
    sh_txt = f"｜🏷️ 賣場：`{'、'.join(shops[:3])}{'…' if len(shops) > 3 else ''}`" if shops else ""
    return f"• `{item['num']}`（{who} · {tel}）｜{st_txt}{fee}{sh_txt}"


def build_lark_card(scan: dict, cfg: dict, *, is_test: bool = False) -> dict:
    over = scan.get("overdue") or []
    soon = scan.get("soon") or []
    nodate = scan.get("nodate") or []
    adv = int(scan.get("advance_days") or 7)
    urg = int(scan.get("urgent_days") or 3)
    today_s = scan.get("today") or _fmt_slash(_taipei_today())

    if is_test:
        template = "blue"
        title = "🔔 門號儲值通知測試成功"
        elements = [
            {
                "tag": "markdown",
                "content": (
                    f"蝦皮帳務工作台已成功連線至您的 Lark／飛書群組機器人。\n\n"
                    f"**目前門號即時狀態（{today_s}）**\n"
                    f"• 已逾期：**{len(over)}** 支\n"
                    f"• {adv} 天內即將到期：**{len(soon)}** 支（含 {urg} 天內急件 **{max(0, scan.get('urgent_count', 0) - len(over))}** 支）\n"
                    f"• 已綁定賣場需儲值：**{scan.get('bound_need_count', 0)}** 支\n"
                    f"• 排程設定：每日 `{cfg.get('send_time', '09:00')}`（台北時間）"
                ),
            }
        ]
    else:
        has_over = len(over) > 0
        has_urg = scan.get("urgent_count", 0) > 0
        template = "red" if has_over else ("orange" if has_urg else "blue")
        title = f"🔔 門號儲值提醒：{scan['due_count']} 支需處理（逾期 {len(over)} · {adv}天內 {len(soon)}）"

        elements = []
        at_line = "<at id=all></at> " if (cfg.get("at_all") and (has_over or has_urg)) else ""
        summary_lines = [
            f"{at_line}**掃描日期**：{today_s}　｜　**已逾期**：{len(over)} 支　｜　**{adv} 天內到期**：{len(soon)} 支　｜　**影響賣場門號**：{scan.get('bound_need_count', 0)} 支"
        ]
        if cfg.get("bound_only"):
            summary_lines.append("（僅篩選已綁定賣場之使用中門號）")
        elements.append({"tag": "markdown", "content": "\n".join(summary_lines)})

        if over:
            shown = over[:15]
            lines = ["**🔴 已逾期門號（請立即儲值避免停話收不到驗證碼）**"] + [_format_phone_line(x) for x in shown]
            if len(over) > len(shown):
                lines.append(f"… 另有 {len(over) - len(shown)} 支已逾期門號，請至工作台「門號」頁查看全部。")
            elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": "\n".join(lines)})

        if soon:
            shown = soon[:15]
            lines = [f"**🟠 {adv} 天內即將到期門號**"] + [_format_phone_line(x) for x in shown]
            if len(soon) > len(shown):
                lines.append(f"… 另有 {len(soon) - len(shown)} 支即將到期門號，請至工作台「門號」頁查看全部。")
            elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": "\n".join(lines)})

        if cfg.get("include_nodate") and nodate:
            shown = nodate[:8]
            nums = "、".join(f"`{x['num']}`" for x in shown)
            more = f" 等共 {len(nodate)} 支" if len(nodate) > len(shown) else f"（共 {len(nodate)} 支）"
            elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": f"**ℹ️ 尚未填寫儲值日期的預付卡**：{nums}{more}"})

        if not over and not soon and not (cfg.get("include_nodate") and nodate):
            elements.append({"tag": "markdown", "content": f"✅ 目前所有使用中門號皆在 {adv} 天效期以上，無需儲值。"})

        elements.append({"tag": "hr"})
        elements.append({
            "tag": "note",
            "elements": [{
                "tag": "plain_text",
                "content": "儲值完成後，請至工作台「基礎資訊 → 門號」點擊該門號並按「今日已儲值 +1個月」即可解除提醒。",
            }],
        })

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": title},
            },
            "elements": elements,
        },
    }


def send_lark_webhook(webhook_url: str, payload: dict, secret: str = "") -> tuple[bool, str]:
    url = validate_lark_webhook_url(webhook_url)
    if not url:
        return False, "尚未設定 Lark／飛書群組機器人 Webhook 網址"
    body_obj = dict(payload)
    if secret:
        ts = int(time.time())
        body_obj["timestamp"] = str(ts)
        body_obj["sign"] = _lark_sign(ts, secret)
    raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "shopee-workbench-pg"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp_txt = resp.read().decode("utf-8", "replace")
            if resp.status < 200 or resp.status >= 300:
                return False, f"HTTP {resp.status}：{resp_txt[:160]}"
            try:
                jd = json.loads(resp_txt)
            except Exception:
                return True, ""
            code = jd.get("code", jd.get("StatusCode", 0))
            if int(code or 0) != 0:
                msg = jd.get("msg") or jd.get("StatusMessage") or resp_txt[:160]
                return False, f"Lark 回傳錯誤（code={code}）：{msg}"
            return True, ""
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:160]
        except Exception:
            pass
        return False, f"HTTP {e.code}：{detail or e.reason}"
    except Exception as e:
        return False, f"連線 Lark 失敗：{str(e)[:180]}"


# ==================== 公開操作：查詢狀態 / 測試 / 手動寄送 / 定時排程 ====================

def get_status_payload(ledger: str) -> dict:
    cfg, updated_at = get_db_config(ledger)
    url, sec, from_env = _read_local_secrets()
    scan = scan_phone_due(
        ledger,
        advance_days=cfg["advance_days"],
        urgent_days=cfg["urgent_days"],
        bound_only=cfg["bound_only"],
    )
    logs = list_logs(ledger, limit=20)
    return {
        "ok": True,
        "config": cfg,
        "updated_at": updated_at,
        "has_webhook": bool(url),
        "webhook_masked": _mask_webhook(url),
        "has_secret": bool(sec),
        "secret_from_env": from_env,
        "scan": {
            "today": scan["today"],
            "active_total": scan["active_total"],
            "overdue_count": scan["overdue_count"],
            "soon_count": scan["soon_count"],
            "due_count": scan["due_count"],
            "urgent_count": scan["urgent_count"],
            "bound_need_count": scan["bound_need_count"],
            "nodate_count": scan["nodate_count"],
            "preview_overdue": scan["overdue"][:10],
            "preview_soon": scan["soon"][:10],
        },
        "logs": logs,
    }


def send_test(ledger: str, webhook_url: str = "", secret: str = "") -> dict:
    cfg, _ = get_db_config(ledger)
    saved_url, saved_sec, _ = _read_local_secrets()
    use_url = str(webhook_url or "").strip() or saved_url
    use_sec = str(secret or "").strip() or saved_sec
    if not use_url:
        raise ValueError("請先輸入或儲存 Lark／飛書群組機器人 Webhook 網址")
    validate_lark_webhook_url(use_url)

    scan = scan_phone_due(
        ledger,
        advance_days=cfg["advance_days"],
        urgent_days=cfg["urgent_days"],
        bound_only=cfg["bound_only"],
    )
    card = build_lark_card(scan, cfg, is_test=True)
    ok, err = send_lark_webhook(use_url, card, secret=use_sec)
    today_iso = scan["today_iso"]
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _insert_log(
                cur, ledger,
                send_date=today_iso,
                trigger_mode="test",
                status="sent" if ok else "failed",
                due_count=scan["due_count"],
                overdue_cnt=scan["overdue_count"],
                soon_cnt=scan["soon_count"],
                summary="Lark 群組機器人測試訊息" if ok else "Lark 測試發送失敗",
                error_msg=err,
            )
    if not ok:
        return {"ok": False, "error": err, "logs": list_logs(ledger, 20)}
    return {"ok": True, "message": "已成功發送測試訊息到 Lark 群組！", "logs": list_logs(ledger, 20)}


def trigger_phone_due_notify(ledger: str, trigger_mode: str = "manual") -> dict:
    """執行門號到期掃描與 Lark 推播；排程模式內建資料庫交易鎖與當日防重機制。"""
    cfg, _ = get_db_config(ledger)
    url, sec, _ = _read_local_secrets()
    today_iso = _taipei_today().isoformat()

    if trigger_mode == "schedule":
        if not cfg["enabled"] or not url:
            return {"ok": True, "skipped": True, "reason": "disabled_or_no_webhook"}
        pool = DB.get_pool()
        with pool.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    DB.acquire_business_locks(cur, ledger, [("notify_phone_due", today_iso)])
                    cur.execute(
                        """
                        SELECT status, COUNT(*) AS c
                        FROM t_notify_log
                        WHERE ledger_code = %s AND notify_type = %s
                          AND send_date = %s AND trigger_mode = 'schedule'
                        GROUP BY status
                        """,
                        (ledger, NOTIFY_TYPE_PHONE_DUE, today_iso),
                    )
                    counts = {r["status"]: int(r["c"]) for r in cur.fetchall()}
                    if counts.get("sent", 0) > 0 or counts.get("skipped", 0) > 0:
                        return {"ok": True, "skipped": True, "reason": "already_handled_today"}
                    if counts.get("failed", 0) >= _MAX_DAILY_RETRIES:
                        return {"ok": True, "skipped": True, "reason": "max_retries_reached"}

                    scan = scan_phone_due(
                        ledger,
                        advance_days=cfg["advance_days"],
                        urgent_days=cfg["urgent_days"],
                        bound_only=cfg["bound_only"],
                    )
                    has_items = scan["due_count"] > 0 or (cfg["include_nodate"] and scan["nodate_count"] > 0)
                    if not has_items:
                        _insert_log(
                            cur, ledger,
                            send_date=today_iso, trigger_mode="schedule", status="skipped",
                            summary=f"今日掃描 {scan['active_total']} 支使用中門號，無逾期或 {cfg['advance_days']} 天內到期門號",
                        )
                        return {"ok": True, "skipped": True, "reason": "no_due_phones"}

                    card = build_lark_card(scan, cfg, is_test=False)
                    ok, err = send_lark_webhook(url, card, secret=sec)
                    summary = (
                        f"已推播 {scan['due_count']} 支需儲值門號（逾期 {scan['overdue_count']} · "
                        f"{cfg['advance_days']}天內 {scan['soon_count']}）"
                    )
                    _insert_log(
                        cur, ledger,
                        send_date=today_iso, trigger_mode="schedule",
                        status="sent" if ok else "failed",
                        due_count=scan["due_count"],
                        overdue_cnt=scan["overdue_count"],
                        soon_cnt=scan["soon_count"],
                        summary=summary if ok else "排程推播失敗",
                        error_msg=err,
                    )
                    return {"ok": ok, "summary": summary, "error": err}

    # 手動立即推播：不鎖當日一次，隨時可補發
    if not url:
        raise ValueError("尚未設定 Lark／飛書群組機器人 Webhook 網址，請先填寫並儲存")
    scan = scan_phone_due(
        ledger,
        advance_days=cfg["advance_days"],
        urgent_days=cfg["urgent_days"],
        bound_only=cfg["bound_only"],
    )
    card = build_lark_card(scan, cfg, is_test=False)
    ok, err = send_lark_webhook(url, card, secret=sec)
    summary = (
        f"手動推播：共 {scan['due_count']} 支需儲值門號（逾期 {scan['overdue_count']} · "
        f"{cfg['advance_days']}天內 {scan['soon_count']}）"
    )
    pool = DB.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            _insert_log(
                cur, ledger,
                send_date=today_iso, trigger_mode="manual",
                status="sent" if ok else "failed",
                due_count=scan["due_count"],
                overdue_cnt=scan["overdue_count"],
                soon_cnt=scan["soon_count"],
                summary=summary if ok else "手動推播失敗",
                error_msg=err,
            )
    if not ok:
        return {"ok": False, "error": err, "logs": list_logs(ledger, 20)}
    return {"ok": True, "message": summary, "logs": list_logs(ledger, 20)}


def _scheduler_loop(get_ledger_fn) -> None:
    # 啟動後稍待 15 秒讓服務初始化完畢
    if _SCHED_STOP.wait(15.0):
        return
    while not _SCHED_STOP.is_set():
        try:
            ledger = get_ledger_fn()
            if ledger:
                cfg, _ = get_db_config(ledger)
                if cfg.get("enabled"):
                    now_hm = _taipei_now().strftime("%H:%M")
                    target_hm = str(cfg.get("send_time") or "09:00")
                    if now_hm >= target_hm:
                        res = trigger_phone_due_notify(ledger, trigger_mode="schedule")
                        if not res.get("skipped"):
                            if res.get("ok"):
                                print(f"  [門號提醒] {res.get('summary')}", file=sys.stderr)
                            else:
                                print(f"  [門號提醒失敗] {res.get('error')}", file=sys.stderr)
        except Exception as exc:
            print(f"  [門號提醒排程略過] {exc}", file=sys.stderr)
        if _SCHED_STOP.wait(60.0):
            break


def start_scheduler(get_ledger_fn) -> None:
    global _SCHED_THREAD
    with _SCHED_LOCK:
        if _SCHED_THREAD is not None and _SCHED_THREAD.is_alive():
            return
        _SCHED_STOP.clear()
        _SCHED_THREAD = threading.Thread(
            target=_scheduler_loop,
            args=(get_ledger_fn,),
            name="phone-due-lark-scheduler",
            daemon=True,
        )
        _SCHED_THREAD.start()


def stop_scheduler() -> None:
    _SCHED_STOP.set()
