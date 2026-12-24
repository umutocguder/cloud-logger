# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under 11Hopem Proprietary License.

"""LaunchAgent Healthcheck Module for macOS personal automations.

Monitors com.11hopem.*, com.umut.*, and ai.openclaw.* LaunchAgents and sends
a native macOS notification immediately whenever any service exits non-zero.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

MONITORED_PREFIXES = ("com.11hopem.", "com.umut.", "ai.openclaw.")
SELF_LABEL = "com.11hopem.launchagent-healthcheck"
DEFAULT_LOG_PATH = Path.home() / "Library" / "Logs" / "cloud-logger" / "healthcheck.jsonl"


@dataclass(frozen=True)
class AgentStatus:
    label: str
    pid: Optional[int]
    last_exit_code: int

    @property
    def is_healthy(self) -> bool:
        return self.last_exit_code == 0


def parse_launchctl_list(output: str, prefixes: Sequence[str] = MONITORED_PREFIXES) -> List[AgentStatus]:
    """Parse `launchctl list` tab-separated output into AgentStatus entries."""
    results: List[AgentStatus] = []
    for line in output.splitlines():
        parts = line.strip().split("\t")
        if len(parts) < 3:
            continue
        pid_raw, status_raw, label = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if label == SELF_LABEL or not any(label.startswith(p) for p in prefixes):
            continue
        pid = int(pid_raw) if pid_raw.isdigit() else None
        try:
            exit_code = int(status_raw)
        except ValueError:
            exit_code = 0
        results.append(AgentStatus(label=label, pid=pid, last_exit_code=exit_code))
    return sorted(results, key=lambda x: x.label)


def get_launchctl_output() -> str:
    res = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=15, check=True)
    return res.stdout


def send_macos_notification(title: str, message: str, subtitle: str = "LaunchAgent Healthcheck") -> bool:
    """Display a native macOS notification without crashing if GUI is unavailable."""
    safe_title = title.replace('"', "'")
    safe_sub = subtitle.replace('"', "'")
    safe_msg = message.replace('"', "'")
    script = f'display notification "{safe_msg}" with title "{safe_title}" subtitle "{safe_sub}"'
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
        return res.returncode == 0
    except Exception:
        return False


def append_health_log(log_path: Path, report: dict) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(report, ensure_ascii=False) + "\n")
    except OSError:
        pass


def run_healthcheck(
    notify: bool = True,
    log_path: Path = DEFAULT_LOG_PATH,
    launchctl_provider=get_launchctl_output,
    notifier=send_macos_notification,
) -> dict:
    """Inspect all personal LaunchAgents and alert on non-zero exit codes."""
    raw = launchctl_provider()
    agents = parse_launchctl_list(raw)
    failing = [a for a in agents if not a.is_healthy]

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "total_monitored": len(agents),
        "healthy_count": len(agents) - len(failing),
        "failing_count": len(failing),
        "failing": [asdict(a) for a in failing],
    }

    append_health_log(log_path, report)

    if notify and failing:
        summary = ", ".join(f"{a.label} (exit {a.last_exit_code})" for a in failing[:3])
        if len(failing) > 3:
            summary += f" +{len(failing) - 3} more"
        notifier(
            title="11Hopem Automation Alert",
            message=f"{len(failing)} automation(s) failed: {summary}",
            subtitle="LaunchAgent Healthcheck",
        )

    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check personal macOS LaunchAgent health")
    parser.add_argument("--no-notify", action="store_true", help="Disable macOS alert notifications")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG_PATH)
    args = parser.parse_args(argv)

    report = run_healthcheck(notify=not args.no_notify, log_path=args.log)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["failing_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
