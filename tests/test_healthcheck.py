# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under 11Hopem Proprietary License.

import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from src.healthcheck import (
    AgentStatus,
    enrich_agent_statuses,
    format_plist_schedule,
    parse_launchctl_list,
    run_healthcheck,
)

SAMPLE_LAUNCHCTL = """PID\tStatus\tLabel
-\t0\tcom.11hopem.demo-bot
-\t1\tcom.11hopem.mac-auto-topgrade
1234\t0\tcom.umut.gitbot
-\t0\tcom.apple.Finder
-\t0\tcom.11hopem.launchagent-healthcheck
"""


class TestLaunchAgentHealthcheck(unittest.TestCase):
    def test_parse_filters_only_personal_prefixes_and_excludes_self(self):
        agents = parse_launchctl_list(SAMPLE_LAUNCHCTL)
        labels = [a.label for a in agents]
        self.assertEqual(
            labels,
            [
                "com.11hopem.demo-bot",
                "com.11hopem.mac-auto-topgrade",
                "com.umut.gitbot",
            ],
        )
        failing = [a for a in agents if not a.is_healthy]
        self.assertEqual(len(failing), 1)
        self.assertEqual(failing[0].label, "com.11hopem.mac-auto-topgrade")
        self.assertEqual(failing[0].last_exit_code, 1)

    def test_run_healthcheck_alerts_on_failure_and_logs(self):
        notifier = MagicMock(return_value=True)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "healthcheck.jsonl"
            report = run_healthcheck(
                notify=True,
                log_path=log_path,
                launchctl_provider=lambda: SAMPLE_LAUNCHCTL,
                notifier=notifier,
            )
            self.assertEqual(report["total_monitored"], 3)
            self.assertEqual(report["failing_count"], 1)
            notifier.assert_called_once()
            self.assertTrue(log_path.exists())

    def test_run_healthcheck_silent_when_all_healthy(self):
        notifier = MagicMock(return_value=True)
        healthy_out = "-\t0\tcom.11hopem.demo-bot\n100\t0\tcom.umut.gitbot\n"
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "healthcheck.jsonl"
            report = run_healthcheck(
                notify=True,
                log_path=log_path,
                launchctl_provider=lambda: healthy_out,
                notifier=notifier,
            )
            self.assertEqual(report["failing_count"], 0)
            notifier.assert_not_called()

    def test_format_plist_schedule_variants(self):
        self.assertEqual(format_plist_schedule({"KeepAlive": True}), "sürekli (daemon)")
        self.assertEqual(format_plist_schedule({"StartInterval": 300}), "her 5 dk")
        self.assertEqual(format_plist_schedule({"StartInterval": 3600}), "saatte bir")
        self.assertEqual(
            format_plist_schedule({"StartCalendarInterval": {"Hour": 9, "Minute": 0}}),
            "her gün 09:00",
        )
        self.assertEqual(
            format_plist_schedule(
                {
                    "StartCalendarInterval": [
                        {"Weekday": 1, "Hour": 9, "Minute": 15},
                        {"Weekday": 4, "Hour": 9, "Minute": 15},
                    ]
                }
            ),
            "Pzt 09:15, Per 09:15",
        )

    def test_enrich_agent_statuses_reads_schedule_and_last_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            agents_dir = Path(tmp) / "agents"
            agents_dir.mkdir()
            log_file = Path(tmp) / "bot.out.log"
            log_file.write_text("ok\n", encoding="utf-8")

            plist_data = {
                "Label": "com.11hopem.example-bot",
                "StartCalendarInterval": {"Hour": 9, "Minute": 0},
                "StandardOutPath": str(log_file),
            }
            (agents_dir / "com.11hopem.example-bot.plist").write_bytes(plistlib.dumps(plist_data))

            enriched = enrich_agent_statuses(
                [AgentStatus(label="com.11hopem.example-bot", pid=None, last_exit_code=0)],
                agents_dir=agents_dir,
            )
            self.assertEqual(enriched[0].schedule, "her gün 09:00")
            self.assertIsNotNone(enriched[0].last_run)


if __name__ == "__main__":
    unittest.main()
