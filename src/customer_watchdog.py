# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""High-frequency customer & priority service watchdog with anti-spam alerting.

Checks P0 (Customer) and P1 (Family) live endpoints every 5 minutes.
Sends immediate Telegram + macOS notifications when:
- A service goes down (new outage)
- A previously down service recovers
- A TLS certificate has fewer than TLS_WARN_DAYS remaining (once per day)

Prevents false alarms when the host machine is offline (all endpoints unreachable).
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from src.healthcheck import send_macos_notification
from src.system_report import (
    DEFAULT_INDEX_PATH,
    TLS_WARN_DAYS,
    EndpointProbe,
    ProjectEntry,
    check_http_endpoint,
    parse_project_index,
)
from src.telegram_notifier import send_telegram_message

DEFAULT_STATE_PATH = Path.home() / "Library" / "Logs" / "cloud-logger" / "watchdog_state.json"


def load_state(path: Path) -> Dict[str, object]:
    if not path.is_file():
        return {"down": [], "tls_warned_date": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "down": list(data.get("down", [])),
            "tls_warned_date": dict(data.get("tls_warned_date", {})),
        }
    except (OSError, json.JSONDecodeError, TypeError):
        return {"down": [], "tls_warned_date": {}}


def save_state(path: Path, state: Dict[str, object]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def compute_transitions(
    results: Sequence[Tuple[ProjectEntry, EndpointProbe]],
    previous_down: Sequence[str],
    tls_warned_date: Dict[str, str],
    today_str: str,
) -> Tuple[Optional[List[Tuple[ProjectEntry, EndpointProbe]]], List[Tuple[ProjectEntry, EndpointProbe]], List[Tuple[ProjectEntry, EndpointProbe]]]:
    """Compute newly down, recovered, and TLS-expiring services.

    Returns (None, [], []) when every checked endpoint fails (likely local offline).
    """
    if not results:
        return [], [], []

    down_now = [(e, p) for e, p in results if not p.up]
    if len(down_now) == len(results):
        return None, [], []

    prev_set: Set[str] = set(previous_down)
    newly_down = [(e, p) for e, p in down_now if e.name not in prev_set]
    down_names = {e.name for e, _ in down_now}
    recovered = [(e, p) for e, p in results if p.up and e.name in prev_set and e.name not in down_names]

    tls_warnings = [
        (e, p)
        for e, p in results
        if p.up and p.tls_days is not None and p.tls_days < TLS_WARN_DAYS and tls_warned_date.get(e.name) != today_str
    ]
    return newly_down, recovered, tls_warnings


def format_outage_alert(newly_down: Sequence[Tuple[ProjectEntry, EndpointProbe]]) -> str:
    has_p0 = any(e.tier == "P0" for e, _ in newly_down)
    header = "🚨 <b>ACİL: P0 MÜŞTERİ SERVİSİ KESİNTİSİ!</b>" if has_p0 else "🔴 <b>11Hopem Servis Kesintisi</b>"
    lines = [header, ""]
    for entry, probe in newly_down:
        lines.append(f"• <b>[{entry.tier}] {entry.name}</b> — {probe.error or 'Erişilemiyor'}")
        lines.append(f"  {entry.url}")
    lines.append("")
    lines.append(f"<i>Zaman: {datetime.now():%d.%m.%Y %H:%M:%S}</i>")
    return "\n".join(lines)


def format_recovery_alert(recovered: Sequence[Tuple[ProjectEntry, EndpointProbe]]) -> str:
    lines = ["🟢 <b>Servis Tekrar Ayakta (Düzeldi)</b>", ""]
    for entry, probe in recovered:
        lines.append(f"• <b>[{entry.tier}] {entry.name}</b> — HTTP {probe.status} ({probe.latency_ms} ms)")
    lines.append("")
    lines.append(f"<i>Zaman: {datetime.now():%d.%m.%Y %H:%M:%S}</i>")
    return "\n".join(lines)


def format_tls_alert(tls_warnings: Sequence[Tuple[ProjectEntry, EndpointProbe]]) -> str:
    lines = ["⚠️ <b>SSL Sertifikası Süresi Yaklaşıyor</b>", ""]
    for entry, probe in tls_warnings:
        lines.append(f"• <b>[{entry.tier}] {entry.name}</b> — {probe.tls_days} gün kaldı ({entry.url})")
    return "\n".join(lines)


def run_watchdog(
    index_path: Path = DEFAULT_INDEX_PATH,
    tiers: Sequence[str] = ("P0", "P1"),
    state_path: Path = DEFAULT_STATE_PATH,
    notify: bool = True,
    probe_fn: Callable[[str], EndpointProbe] = check_http_endpoint,
    telegram_sender: Callable[[str], bool] = send_telegram_message,
    macos_notifier: Callable[[str, str, str], bool] = send_macos_notification,
) -> dict:
    """Check live URLs for selected priority tiers and dispatch alerts on state transitions."""
    tier_set = {t.upper() for t in tiers}
    entries = [
        e for e in parse_project_index(index_path.read_text(encoding="utf-8"))
        if not e.archived and e.url and e.tier in tier_set
    ]

    with ThreadPoolExecutor(max_workers=6) as pool:
        probes = list(pool.map(lambda e: probe_fn(e.url), entries))

    results = list(zip(entries, probes))
    state = load_state(state_path)
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    newly_down, recovered, tls_warnings = compute_transitions(
        results=results,
        previous_down=state["down"],
        tls_warned_date=state["tls_warned_date"],
        today_str=today_str,
    )

    if newly_down is None:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "offline_suspected": True,
            "checked": len(results),
            "down": [],
        }

    if notify:
        if newly_down:
            msg = format_outage_alert(newly_down)
            telegram_sender(msg)
            has_p0 = any(e.tier == "P0" for e, _ in newly_down)
            title = "ACİL: Müşteri Servisi Kapalı!" if has_p0 else "11Hopem Servis Kesintisi"
            summary = ", ".join(f"{e.name} ({p.error})" for e, p in newly_down[:3])
            macos_notifier(title, summary, "Customer Watchdog")

        if recovered:
            telegram_sender(format_recovery_alert(recovered))
            summary = ", ".join(e.name for e, _ in recovered[:3])
            macos_notifier("Servis Düzeldi", f"Tekrar ayakta: {summary}", "Customer Watchdog")

        if tls_warnings:
            telegram_sender(format_tls_alert(tls_warnings))

    updated_tls = dict(state["tls_warned_date"])
    for e, _ in tls_warnings:
        updated_tls[e.name] = today_str

    down_now_names = [e.name for e, p in results if not p.up]
    save_state(state_path, {"down": down_now_names, "tls_warned_date": updated_tls})

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "offline_suspected": False,
        "checked": len(results),
        "up": sum(1 for _, p in results if p.up),
        "down": down_now_names,
        "newly_down": [e.name for e, _ in newly_down],
        "recovered": [e.name for e, _ in recovered],
        "tls_warnings": [e.name for e, _ in tls_warnings],
        "results": [{"name": e.name, "tier": e.tier, **asdict(p)} for e, p in results],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="5-minute P0/P1 customer service watchdog")
    parser.add_argument("--tiers", default="P0,P1", help="Comma-separated priority tiers (default: P0,P1)")
    parser.add_argument("--no-notify", action="store_true", help="Disable Telegram and macOS notifications")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH)
    args = parser.parse_args(argv)

    tiers = [t.strip().upper() for t in args.tiers.split(",") if t.strip()]
    summary = run_watchdog(tiers=tiers, state_path=args.state, notify=not args.no_notify)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 1 if summary.get("down") else 0


if __name__ == "__main__":
    raise SystemExit(main())
