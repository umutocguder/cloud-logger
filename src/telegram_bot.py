# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""Private Telegram command bot for on-demand 11Hopem system status queries.

Security:
- Runs via outbound HTTPS long-polling (no open inbound ports or public URLs).
- Strictly authorized to a single TELEGRAM_CHAT_ID; all other chats are ignored.
- Credentials are loaded from environment variables or macOS Keychain only.

Commands:
- /durum   : Executive summary of live sites, P0 customers, and LaunchAgents
- /musteri : Live probe of P0 customer services right now (HTTP, ms, SSL)
- /botlar  : Current macOS LaunchAgent health list
- /rapor   : Regenerate local REPORT.md and return compact summary
- /yardim  : List available commands
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from src.customer_watchdog import run_watchdog
from src.healthcheck import get_launchctl_output, parse_launchctl_list
from src.system_report import DEFAULT_JSON_PATH, generate_system_report
from src.telegram_notifier import (
    TELEGRAM_API_BASE,
    TelegramCredentials,
    load_telegram_credentials,
    send_telegram_message,
)


def handle_command(command: str, json_path: Path = DEFAULT_JSON_PATH) -> str:
    """Execute an authorized bot command and return an HTML-formatted Telegram reply."""
    cmd = (command or "").strip().split()[0].lower() if command else ""
    if "@" in cmd:
        cmd = cmd.split("@", 1)[0]

    if cmd in ("/start", "/yardim", "/help"):
        return (
            "📡 <b>11Hopem Sistem Durumu Botu</b>\n\n"
            "• /durum — Genel sistem özeti\n"
            "• /musteri — P0 müşteri servislerine anlık canlı kontrol\n"
            "• /botlar — Mac LaunchAgent durumları\n"
            "• /rapor — REPORT.md'yi tazele ve özet gönder\n"
            "• /yardim — Bu menü"
        )

    if cmd == "/musteri":
        summary = run_watchdog(tiers=("P0",), notify=False)
        if summary.get("offline_suspected"):
            return "⚠️ Mac şu an internete erişemiyor görünüyor."
        lines = ["🏢 <b>P0 Müşteri Servisleri (Anlık)</b>", ""]
        for r in summary.get("results", []):
            if r["up"]:
                tls = f" · SSL {r['tls_days']}g" if r.get("tls_days") is not None else ""
                lines.append(f"🟢 <b>{r['name']}</b> — HTTP {r['status']} ({r['latency_ms']} ms{tls})")
            else:
                lines.append(f"🔴 <b>{r['name']}</b> — KAPALI ({r.get('error')})")
        lines.append(f"\n<i>{datetime.now():%d.%m.%Y %H:%M:%S}</i>")
        return "\n".join(lines)

    if cmd == "/botlar":
        try:
            agents = parse_launchctl_list(get_launchctl_output())
        except Exception:
            return "⚠️ launchctl okunamadı."
        failing = [a for a in agents if not a.is_healthy]
        lines = [
            f"🤖 <b>Mac Otomasyonları:</b> {len(agents) - len(failing)}/{len(agents)} sağlıklı",
            "",
        ]
        if failing:
            lines.append("<b>Hatalı servisler:</b>")
            for a in failing:
                lines.append(f"🔴 <code>{a.label}</code> (exit {a.last_exit_code})")
        else:
            lines.append("🟢 Tüm LaunchAgent servisleri <code>exit 0</code>.")
        return "\n".join(lines)

    if cmd == "/rapor":
        snapshot = generate_system_report(check_ci=False, run_tests=False, notify_macos=False)
        return _format_snapshot_summary(snapshot, refreshed=True)

    if cmd == "/durum":
        if json_path.is_file():
            try:
                snapshot = json.loads(json_path.read_text(encoding="utf-8"))
                return _format_snapshot_summary(snapshot, refreshed=False)
            except (OSError, json.JSONDecodeError):
                pass
        snapshot = generate_system_report(check_ci=False, run_tests=False, notify_macos=False)
        return _format_snapshot_summary(snapshot, refreshed=True)

    return "Bilinmeyen komut. Kullanım için /yardim yazabilirsin."


def _format_snapshot_summary(snapshot: Dict, refreshed: bool = False) -> str:
    projects = [p for p in snapshot.get("projects", []) if not p.get("entry", {}).get("archived")]
    live = [p for p in projects if p.get("probe")]
    live_up = sum(1 for p in live if p["probe"].get("up"))
    p0_live = [p for p in live if p["entry"].get("tier") == "P0"]
    p0_up = sum(1 for p in p0_live if p["probe"].get("up"))
    agents = snapshot.get("agents", [])
    agents_ok = sum(1 for a in agents if a.get("last_exit_code") == 0)
    alerts = snapshot.get("alerts", {})

    p0_alerts: List[str] = alerts.get("p0_critical", [])
    svc_alerts: List[str] = alerts.get("service_critical", [])
    ag_alerts: List[str] = alerts.get("agent_failures", [])

    header = "📊 <b>11Hopem Sistem Özeti</b>" + (" (taze)" if refreshed else "")
    lines = [
        header,
        f"• P0 Müşteri: <b>{p0_up}/{len(p0_live)}</b> {'🟢' if p0_up == len(p0_live) else '🔴'}",
        f"• Tüm Canlılar: <b>{live_up}/{len(live)}</b> {'🟢' if live_up == len(live) else '🔴'}",
        f"• Mac Botları: <b>{agents_ok}/{len(agents)}</b> {'🟢' if agents_ok == len(agents) else '🔴'}",
    ]

    if p0_alerts or svc_alerts or ag_alerts:
        lines.append("")
        lines.append("<b>Aktif Uyarılar:</b>")
        for item in p0_alerts[:5]:
            lines.append(f"🔴 [P0] {item}")
        for item in svc_alerts[:5]:
            lines.append(f"🔴 [Site] {item}")
        for item in ag_alerts[:5]:
            lines.append(f"🔴 [Bot] {item}")
    else:
        lines.append("\n🟢 Aktif kritik sorun yok.")

    gen_at = snapshot.get("generated_at", "")[:19].replace("T", " ")
    lines.append(f"\n<i>Son tarama: {gen_at}</i>")
    return "\n".join(lines)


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
