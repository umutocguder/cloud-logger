# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under 11Hopem Proprietary License.

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from src.healthcheck import parse_launchctl_list, run_healthcheck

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


if __name__ == "__main__":
    unittest.main()
