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
import plistlib
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

MONITORED_PREFIXES = ("com.11hopem.", "com.umut.", "ai.openclaw.")
SELF_LABEL = "com.11hopem.launchagent-healthcheck"
DEFAULT_LOG_PATH = Path.home() / "Library" / "Logs" / "cloud-logger" / "healthcheck.jsonl"
DEFAULT_LAUNCH_AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
WEEKDAY_NAMES_TR = {0: "Paz", 1: "Pzt", 2: "Sal", 3: "Çar", 4: "Per", 5: "Cum", 6: "Cmt", 7: "Paz"}


@dataclass(frozen=True)
class AgentStatus:
    label: str
    pid: Optional[int]
    last_exit_code: int
    schedule: Optional[str] = None
    last_run: Optional[str] = None

    @property
    def is_healthy(self) -> bool:
        return self.pid is not None or self.last_exit_code == 0


def _format_calendar_entry(entry: dict) -> str:
    hour = entry.get("Hour")
    minute = entry.get("Minute", 0)
    weekday = entry.get("Weekday")
    day = entry.get("Day")

    time_part = f"{int(hour):02d}:{int(minute):02d}" if hour is not None else f":{int(minute):02d}"
    if day is not None:
        return f"ayın {int(day)}'i {time_part}"
    if weekday is not None:
        day_name = WEEKDAY_NAMES_TR.get(int(weekday), f"G{weekday}")
        return f"{day_name} {time_part}"
    if hour is not None:
        return f"her gün {time_part}"
    return f"her saat {time_part}"


def format_plist_schedule(plist_data: dict) -> str:
    """Format LaunchAgent plist scheduling keys into a concise Turkish schedule label."""
    keep_alive = plist_data.get("KeepAlive")
    if keep_alive is True or (isinstance(keep_alive, dict) and keep_alive):
        return "sürekli (daemon)"

    parts: List[str] = []
    cal = plist_data.get("StartCalendarInterval")
    if isinstance(cal, dict):
        parts.append(_format_calendar_entry(cal))
    elif isinstance(cal, list) and cal:
        formatted = [_format_calendar_entry(item) for item in cal if isinstance(item, dict)]
        if formatted:
            parts.append(", ".join(formatted[:4]) + (f" (+{len(formatted) - 4})" if len(formatted) > 4 else ""))

    interval = plist_data.get("StartInterval")
    if isinstance(interval, int) and interval > 0:
        if interval < 60:
            parts.append(f"her {interval} sn")
        elif interval < 3600:
            parts.append(f"her {interval // 60} dk")
        else:
            hours = interval // 3600
            parts.append("saatte bir" if hours == 1 else f"her {hours} saat")

    if not parts and plist_data.get("RunAtLoad"):
        return "açılışta"
    return " · ".join(parts) if parts else "manuel / tanımsız"


def load_plist_metadata(agents_dir: Path = DEFAULT_LAUNCH_AGENTS_DIR) -> Dict[str, Tuple[str, Optional[str]]]:
    """Read schedule and latest log modification time for each LaunchAgent plist."""
    metadata: Dict[str, Tuple[str, Optional[str]]] = {}
    if not agents_dir.is_dir():
        return metadata

    for plist_path in sorted(agents_dir.glob("*.plist")):
        try:
            data = plistlib.loads(plist_path.read_bytes())
        except Exception:
            continue
        label = str(data.get("Label") or "").strip()
        if not label:
            continue

        schedule = format_plist_schedule(data)
        latest_mtime: Optional[float] = None
        for key in ("StandardOutPath", "StandardErrorPath"):
            log_raw = data.get(key)
            if not log_raw:
                continue
            log_file = Path(str(log_raw)).expanduser()
            try:
                if log_file.is_file() and log_file.stat().st_size > 0:
                    mtime = log_file.stat().st_mtime
                    if latest_mtime is None or mtime > latest_mtime:
                        latest_mtime = mtime
            except OSError:
                continue

        last_run = datetime.fromtimestamp(latest_mtime).strftime("%d.%m %H:%M") if latest_mtime is not None else None
        metadata[label] = (schedule, last_run)

    return metadata


def enrich_agent_statuses(
    agents: Sequence[AgentStatus],
    agents_dir: Path = DEFAULT_LAUNCH_AGENTS_DIR,
) -> List[AgentStatus]:
    """Attach plist schedule and last log run timestamp to parsed AgentStatus items."""
    meta = load_plist_metadata(agents_dir)
    enriched: List[AgentStatus] = []
    for agent in agents:
        schedule, last_run = meta.get(agent.label, (agent.schedule, agent.last_run))
        enriched.append(
            AgentStatus(
                label=agent.label,
                pid=agent.pid,
                last_exit_code=agent.last_exit_code,
                schedule=schedule,
                last_run=last_run,
            )
        )
    return enriched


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
