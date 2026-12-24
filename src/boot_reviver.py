# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under 11Hopem Proprietary License.

"""LaunchAgent Boot & Wake Reviver Module.

Waits for network/DNS readiness after macOS reboot or long sleep, then ensures
all personal LaunchAgents (com.11hopem.*, com.umut.*, ai.openclaw.*) are loaded
and revives any stopped daemon or failed automation.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import socket
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .healthcheck import MONITORED_PREFIXES, parse_launchctl_list, send_macos_notification

SELF_LABEL = "com.11hopem.boot-reviver"
EXCLUDED_LABELS = {SELF_LABEL, "com.11hopem.launchagent-healthcheck"}
LAUNCH_AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
DEFAULT_LOG_PATH = Path.home() / "Library" / "Logs" / "cloud-logger" / "boot_reviver.jsonl"


@dataclass(frozen=True)
class ManagedPlist:
    label: str
    path: Path
    keep_alive: bool
    run_at_load: bool


def discover_personal_plists(
    agents_dir: Path = LAUNCH_AGENTS_DIR,
    prefixes: Sequence[str] = MONITORED_PREFIXES,
) -> List[ManagedPlist]:
    """Scan LaunchAgents directory for personal automation plists."""
    if not agents_dir.exists():
        return []
    found: List[ManagedPlist] = []
    for plist_path in sorted(agents_dir.glob("*.plist")):
        if not any(plist_path.name.startswith(p) for p in prefixes):
            continue
        try:
            data = plistlib.loads(plist_path.read_bytes())
        except Exception:
            continue
        label = str(data.get("Label") or plist_path.stem)
        if label in EXCLUDED_LABELS:
            continue
        found.append(
            ManagedPlist(
                label=label,
                path=plist_path,
                keep_alive=bool(data.get("KeepAlive", False)),
                run_at_load=bool(data.get("RunAtLoad", False)),
            )
        )
    return found


def wait_for_network(
    timeout_seconds: int = 90,
    interval_seconds: float = 5.0,
    host: str = "github.com",
    port: int = 443,
    resolver=socket.getaddrinfo,
    sleeper=time.sleep,
) -> bool:
    """Wait until DNS resolution succeeds so bots do not fail right after boot."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            resolver(host, port)
            return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            sleeper(interval_seconds)


def _run_cmd(cmd: Sequence[str], timeout: int = 20) -> tuple[int, str]:
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = (res.stdout + "\n" + res.stderr).strip()
    return res.returncode, out


def revive_bots(
    agents_dir: Path = LAUNCH_AGENTS_DIR,
    dry_run: bool = False,
    wait_net: bool = True,
    notify: bool = True,
    log_path: Path = DEFAULT_LOG_PATH,
    uid: Optional[int] = None,
    cmd_runner=_run_cmd,
    net_waiter=wait_for_network,
    notifier=send_macos_notification,
) -> Dict:
    """Ensure all personal LaunchAgents are loaded and revive failed/stopped ones."""
    user_uid = os.getuid() if uid is None else uid
    domain = f"gui/{user_uid}"

    network_ready = True
    if wait_net and not dry_run:
        network_ready = net_waiter()

    plists = discover_personal_plists(agents_dir)
    rc, raw_list = cmd_runner(["launchctl", "list"])
    loaded = {a.label: a for a in parse_launchctl_list(raw_list)} if rc == 0 else {}

    bootstrapped: List[str] = []
    kickstarted: List[str] = []
    healthy: List[str] = []
    errors: List[str] = []

    for item in plists:
        status = loaded.get(item.label)
        if status is None:
            if not dry_run:
                code, out = cmd_runner(["launchctl", "bootstrap", domain, str(item.path)])
                if code != 0:
                    errors.append(f"bootstrap {item.label}: {out}")
                    continue
            bootstrapped.append(item.label)
        elif (item.keep_alive and status.pid is None) or (status.last_exit_code != 0):
            if not dry_run:
                code, out = cmd_runner(["launchctl", "kickstart", f"{domain}/{item.label}"])
                if code != 0:
                    errors.append(f"kickstart {item.label}: {out}")
                    continue
            kickstarted.append(item.label)
        else:
            healthy.append(item.label)

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "network_ready": network_ready,
        "dry_run": dry_run,
        "total_discovered": len(plists),
        "bootstrapped": bootstrapped,
        "kickstarted": kickstarted,
        "healthy_count": len(healthy),
        "errors": errors,
    }

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(report, ensure_ascii=False) + "\n")
    except OSError:
        pass

    revived_total = len(bootstrapped) + len(kickstarted)
    if notify and not dry_run and revived_total > 0:
        notifier(
            title="11Hopem Boot Reviver",
            message=f"{revived_total} bot yeniden ayağa kaldırıldı (loaded: {len(bootstrapped)}, restarted: {len(kickstarted)}).",
            subtitle="Startup Recovery",
        )

    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Revive all personal macOS LaunchAgent bots after boot/wake")
    parser.add_argument("--dry-run", action="store_true", help="Inspect without calling launchctl bootstrap/kickstart")
    parser.add_argument("--no-wait-network", action="store_true", help="Skip waiting for DNS/network readiness")
    parser.add_argument("--no-notify", action="store_true", help="Disable macOS notification")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG_PATH)
    args = parser.parse_args(argv)

    report = revive_bots(
        dry_run=args.dry_run,
        wait_net=not args.no_wait_network,
        notify=not args.no_notify,
        log_path=args.log,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
