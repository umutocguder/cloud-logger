# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""Private Telegram command bot for full on-demand 11Hopem system status reports.

Security:
- Runs via outbound HTTPS long-polling (no open inbound ports or public URLs).
- Strictly authorized to a single TELEGRAM_CHAT_ID; all other chats are ignored.
- Credentials are loaded from environment variables or macOS Keychain only.

Behavior:
- Never sends unsolicited "all good" messages.
- When the user asks for status (/durum, /rapor, or natural Turkish prompts like
  "sistem ne durumda"), returns the complete itemized breakdown: executive summary,
  shared Firebase backend health, every P0/P1/P2/P3 project (live link, HTTP, ms,
  SSL days, test files, CI, git issues), and every macOS LaunchAgent.
"""

from __future__ import annotations

import html
import json
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.customer_watchdog import run_watchdog
from src.healthcheck import enrich_agent_statuses, get_launchctl_output, parse_launchctl_list
from src.system_report import DEFAULT_JSON_PATH, TIER_TITLES, generate_system_report
from src.telegram_notifier import (
    TELEGRAM_API_BASE,
    TelegramCredentials,
    load_telegram_credentials,
    send_telegram_message,
)

FIREBASE_BACKEND_URL = "https://firestore.googleapis.com/v1/projects/hopem-software-cloud/databases/(default)/documents"


def probe_firebase_backend(timeout: int = 8) -> Tuple[bool, Optional[int], Optional[int], Optional[str]]:
    """Verify reachability of the shared hopem-software-cloud Firestore REST endpoint."""
    start = time.monotonic()
    req = urllib.request.Request(FIREBASE_BACKEND_URL, headers={"User-Agent": "cloud-logger-bot/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return True, res.status, round((time.monotonic() - start) * 1000), None
    except urllib.error.HTTPError as exc:
        # 401/403/404 on root collection means Firestore API is reachable and security rules are active.
        latency = round((time.monotonic() - start) * 1000)
        if exc.code in (401, 403, 404):
            return True, exc.code, latency, None
        return False, exc.code, latency, f"HTTP {exc.code}"
    except (OSError, ValueError) as exc:
        return False, None, None, str(getattr(exc, "reason", exc))[:60]


def _esc(value: object) -> str:
    return html.escape(str(value or ""))


def _format_project_line(p: Dict) -> str:
    entry = p.get("entry") or {}
    probe = p.get("probe")
    tests = p.get("tests") or {}
    git = p.get("git") or {}
    ci = p.get("ci_conclusion")
    issues = p.get("issues") or []
    sev = p.get("severity", "healthy")

    icon = {"critical": "🔴", "warning": "🟡", "healthy": "🟢", "archived": "⚪"}.get(sev, "⚪")
    name = _esc(entry.get("name", ""))
    url = entry.get("url")

    parts: List[str] = [f"{icon} <b>{name}</b>"]

    if url and probe:
        if probe.get("up"):
            tls = f", SSL {probe['tls_days']}g" if probe.get("tls_days") is not None else ""
            parts.append(f'<a href="{_esc(url)}">{_esc(url.replace("https://", ""))}</a> ({probe.get("status")} · {probe.get("latency_ms")}ms{tls})')
        else:
            parts.append(f'<a href="{_esc(url)}">KAPALI</a> ({_esc(probe.get("error"))})')

    test_count = tests.get("test_file_count", 0)
    fw = tests.get("framework")
    test_str = f"{test_count} test" + (f"/{fw}" if fw else "") if test_count else "test yok"
    if tests.get("coverage_pct") is not None:
        test_str += f" cov %{tests['coverage_pct']:g}"
    if ci:
        ci_icon = "✅" if ci == "success" else ("🔴" if ci in ("failure", "timed_out", "startup_failure") else "⚪")
        test_str += f" · CI {ci_icon}"
    parts.append(test_str)

    branch = git.get("branch")
    if issues:
        parts.append(f"⚠️ {_esc(', '.join(issues))}")
    elif branch:
        parts.append(f"<code>{_esc(branch)}</code>")

    return " — ".join(parts)


def format_full_status_report(
    snapshot: Dict,
    backend_status: Optional[Tuple[bool, Optional[int], Optional[int], Optional[str]]] = None,
    refreshed: bool = False,
) -> str:
    """Build a complete, itemized HTML report covering every site, backend, test, CI, and LaunchAgent."""
    all_projects = snapshot.get("projects", [])
    active = [p for p in all_projects if not (p.get("entry") or {}).get("archived")]
    live = [p for p in active if p.get("probe")]
    live_up = sum(1 for p in live if (p.get("probe") or {}).get("up"))
    p0_live = [p for p in live if (p.get("entry") or {}).get("tier") == "P0"]
    p0_up = sum(1 for p in p0_live if (p.get("probe") or {}).get("up"))

    agents = snapshot.get("agents", [])
    agents_ok = sum(1 for a in agents if a.get("pid") is not None or a.get("last_exit_code") == 0)
    with_tests = sum(1 for p in active if (p.get("tests") or {}).get("test_file_count", 0) > 0)
    total_test_files = sum((p.get("tests") or {}).get("test_file_count", 0) for p in active)
    clean_projects = sum(1 for p in active if p.get("severity") == "healthy")
    alerts = snapshot.get("alerts") or {}

    gen_at = str(snapshot.get("generated_at", ""))[:19].replace("T", " ")

    lines: List[str] = [
        "📊 <b>11Hopem Tam Sistem Durumu</b>" + (" (canlı tarama)" if refreshed else ""),
        f"<i>Zaman: {_esc(gen_at)}</i>",
        "",
        "<b>Yönetici Özeti</b>",
        f"• P0 Müşteri: <b>{p0_up}/{len(p0_live)}</b> {'🟢' if p0_up == len(p0_live) else '🔴'}",
        f"• Canlı Web Siteleri: <b>{live_up}/{len(live)}</b> {'🟢' if live_up == len(live) else '🔴'}",
        f"• Mac Otomasyonları: <b>{agents_ok}/{len(agents)}</b> {'🟢' if agents_ok == len(agents) else '🔴'}",
        f"• Genel Proje Sağlığı: <b>{clean_projects}/{len(active)}</b> temiz",
        f"• Test Envanteri: <b>{with_tests}/{len(active)}</b> projede ({total_test_files} test dosyası)",
    ]

    if backend_status is not None:
        b_ok, b_code, b_ms, b_err = backend_status
        if b_ok:
            lines.append(f"• Ortak Backend (Firebase <code>hopem-software-cloud</code>): 🟢 erişilebilir ({b_ms} ms, güvenlik kuralları aktif)")
        else:
            lines.append(f"• Ortak Backend (Firebase <code>hopem-software-cloud</code>): 🔴 SORUN ({_esc(b_err or b_code)})")

    p0_alerts = alerts.get("p0_critical") or []
    svc_alerts = alerts.get("service_critical") or []
    ag_alerts = alerts.get("agent_failures") or []
    if p0_alerts or svc_alerts or ag_alerts:
        lines.extend(["", "<b>🚨 Aktif Kritik Uyarılar</b>"])
        for item in p0_alerts:
            lines.append(f"🔴 [P0] {_esc(item)}")
        for item in svc_alerts:
            lines.append(f"🔴 [Site] {_esc(item)}")
        for item in ag_alerts:
            lines.append(f"🔴 [Bot] {_esc(item)}")
    else:
        lines.append("• Kritik Kesinti: 🟢 Yok")

    sev_rank = {"critical": 0, "warning": 1, "healthy": 2, "archived": 3}

    for tier in ("P0", "P1", "P2", "P3"):
        tier_items = sorted(
            [p for p in active if (p.get("entry") or {}).get("tier") == tier],
            key=lambda x: (sev_rank.get(x.get("severity", "healthy"), 9), (x.get("entry") or {}).get("name", "").lower()),
        )
        if not tier_items:
            continue
        lines.extend(["", f"<b>{_esc(TIER_TITLES[tier])} ({len(tier_items)})</b>"])
        for p in tier_items:
            lines.append(_format_project_line(p))

    lines.extend(["", f"<b>Mac Otomasyonları / LaunchAgents ({agents_ok}/{len(agents)})</b>"])
    for a in sorted(agents, key=lambda x: (0 if (x.get("pid") is None and x.get("last_exit_code", 0) != 0) else 1, x.get("label", ""))):
        is_ok = a.get("pid") is not None or a.get("last_exit_code") == 0
        a_icon = "🟢" if is_ok else "🔴"
        pid_txt = f"aktif PID {a['pid']}" if a.get("pid") else "beklemede"
        sched_txt = f" · ⏰ {_esc(a['schedule'])}" if a.get("schedule") else ""
        last_txt = f" · son: {_esc(a['last_run'])}" if a.get("last_run") else ""
        lines.append(f"{a_icon} <code>{_esc(a.get('label'))}</code> ({pid_txt}, exit {a.get('last_exit_code')}{sched_txt}{last_txt})")

    return "\n".join(lines)


def handle_command(
    command: str,
    json_path: Path = DEFAULT_JSON_PATH,
    backend_prober=probe_firebase_backend,
) -> str:
    """Execute an authorized bot command and return an HTML-formatted Telegram reply."""
    raw = (command or "").strip()
    lower = raw.lower()
    first = lower.split()[0] if lower else ""
    if "@" in first:
        first = first.split("@", 1)[0]

    if first in ("/start", "/yardim", "/help"):
        return (
            "📡 <b>11Hopem Sistem Durumu Botu</b>\n\n"
            "• /durum — Tüm siteler, backend, testler, CI ve Mac botları (eksiksiz tek tek)\n"
            "• /rapor — Tüm sistemi canlıdan yeniden tarayıp eksiksiz rapor gönder\n"
            "• /musteri — P0 müşteri servislerine anlık canlı ping\n"
            "• /botlar — Mac LaunchAgent durumları\n"
            "• /yardim — Bu menü\n\n"
            "<i>Not: Otomatik mesajlar yalnızca bir sıkıntı olduğunda gönderilir.</i>"
        )

    if first == "/musteri":
        summary = run_watchdog(tiers=("P0",), notify=False)
        if summary.get("offline_suspected"):
            return "⚠️ Mac şu an internete erişemiyor görünüyor."
        lines = ["🏢 <b>P0 Müşteri Servisleri (Anlık)</b>", ""]
        for r in summary.get("results", []):
            if r["up"]:
                tls = f" · SSL {r['tls_days']}g" if r.get("tls_days") is not None else ""
                lines.append(f'🟢 <b>{_esc(r["name"])}</b> — <a href="{_esc(r["url"])}">{_esc(r["url"].replace("https://", ""))}</a> (HTTP {r["status"]} · {r["latency_ms"]} ms{tls})')
            else:
                lines.append(f'🔴 <b>{_esc(r["name"])}</b> — KAPALI ({_esc(r.get("error"))}) · {_esc(r["url"])}')
        lines.append(f"\n<i>{datetime.now():%d.%m.%Y %H:%M:%S}</i>")
        return "\n".join(lines)

    if first == "/botlar":
        try:
            agents = enrich_agent_statuses(parse_launchctl_list(get_launchctl_output()))
        except Exception:
            return "⚠️ launchctl okunamadı."
        failing = [a for a in agents if not a.is_healthy]
        lines = [f"🤖 <b>Mac Otomasyonları ({len(agents) - len(failing)}/{len(agents)} sağlıklı)</b>", ""]
        for a in sorted(agents, key=lambda x: (0 if not x.is_healthy else 1, x.label)):
            icon = "🟢" if a.is_healthy else "🔴"
            pid_txt = f"aktif PID {a.pid}" if a.pid is not None else "beklemede"
            sched_txt = f" · ⏰ {_esc(a.schedule)}" if a.schedule else ""
            last_txt = f" · son: {_esc(a.last_run)}" if a.last_run else ""
            lines.append(f"{icon} <code>{_esc(a.label)}</code> ({pid_txt}, exit {a.last_exit_code}{sched_txt}{last_txt})")
        return "\n".join(lines)

    if first == "/rapor":
        snapshot = generate_system_report(check_ci=True, run_tests=False, notify_macos=False)
        return format_full_status_report(snapshot, backend_status=backend_prober(), refreshed=True)

    is_status_query = first == "/durum" or any(
        kw in lower for kw in ("durum", "sistem", "rapor", "status", "health", "hepsi")
    )
    if is_status_query:
        if json_path.is_file():
            try:
                snapshot = json.loads(json_path.read_text(encoding="utf-8"))
                return format_full_status_report(snapshot, backend_status=backend_prober(), refreshed=False)
            except (OSError, json.JSONDecodeError):
                pass
        snapshot = generate_system_report(check_ci=True, run_tests=False, notify_macos=False)
        return format_full_status_report(snapshot, backend_status=backend_prober(), refreshed=True)

    return "Kullanım için /durum (tam rapor), /rapor (canlı tarama), /musteri veya /yardim yazabilirsin."


def _poll_updates(creds: TelegramCredentials, offset: int, timeout_sec: int = 30) -> List[Dict]:
    url = f"{TELEGRAM_API_BASE}/bot{creds.bot_token}/getUpdates?timeout={timeout_sec}&offset={offset}"
    req = urllib.request.Request(url, headers={"User-Agent": "cloud-logger-bot/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec + 10) as res:
            data = json.loads(res.read().decode("utf-8"))
            if data.get("ok"):
                return data.get("result", [])
    except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError):
        time.sleep(5)
    return []


def run_polling_loop(creds: Optional[TelegramCredentials] = None) -> int:
    """Run the authorized Telegram long-polling loop indefinitely."""
    active_creds = creds or load_telegram_credentials()
    if not active_creds:
        print("Telegram credentials not configured in env or Keychain. Exiting cleanly.")
        return 0

    offset = 0
    authorized_chat = str(active_creds.chat_id)

    while True:
        updates = _poll_updates(active_creds, offset=offset)
        for upd in updates:
            offset = max(offset, int(upd.get("update_id", 0)) + 1)
            msg = upd.get("message") or {}
            chat_id = str((msg.get("chat") or {}).get("id", ""))
            text = (msg.get("text") or "").strip()
            if not text or chat_id != authorized_chat:
                continue
            reply = handle_command(text)
            send_telegram_message(reply, credentials=active_creds)


if __name__ == "__main__":
    raise SystemExit(run_polling_loop())
