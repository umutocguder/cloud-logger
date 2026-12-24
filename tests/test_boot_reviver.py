# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under 11Hopem Proprietary License.

import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from src.boot_reviver import discover_personal_plists, revive_bots, wait_for_network


def _write_plist(path: Path, label: str, keep_alive: bool = False, run_at_load: bool = True) -> None:
    data = {
        "Label": label,
        "ProgramArguments": ["/bin/echo", label],
        "KeepAlive": keep_alive,
        "RunAtLoad": run_at_load,
    }
    path.write_bytes(plistlib.dumps(data))


class TestBootReviver(unittest.TestCase):
    def test_wait_for_network_retries_until_resolved(self):
        attempts = {"n": 0}

        def fake_resolver(_host, _port):
            attempts["n"] += 1
            if attempts["n"] < 2:
                raise OSError("DNS not ready")
            return [("ok",)]

        ok = wait_for_network(
            timeout_seconds=10,
            interval_seconds=0.01,
            resolver=fake_resolver,
            sleeper=lambda _s: None,
        )
        self.assertTrue(ok)
        self.assertEqual(attempts["n"], 2)

    def test_revive_bots_bootstraps_unloaded_and_kickstarts_failed_or_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_plist(tmp_path / "com.11hopem.healthy.plist", "com.11hopem.healthy")
            _write_plist(tmp_path / "com.11hopem.unloaded.plist", "com.11hopem.unloaded")
            _write_plist(tmp_path / "com.umut.failed.plist", "com.umut.failed")
            _write_plist(tmp_path / "ai.openclaw.gateway.plist", "ai.openclaw.gateway", keep_alive=True)
            _write_plist(tmp_path / "com.11hopem.boot-reviver.plist", "com.11hopem.boot-reviver")

            self.assertEqual(len(discover_personal_plists(tmp_path)), 4)

            launchctl_list = (
                "-\t0\tcom.11hopem.healthy\n"
                "-\t1\tcom.umut.failed\n"
                "-\t0\tai.openclaw.gateway\n"
            )
            calls = []

            def fake_cmd(cmd):
                calls.append(list(cmd))
                if cmd == ["launchctl", "list"]:
                    return 0, launchctl_list
                return 0, ""

            notifier = MagicMock(return_value=True)
            log_path = tmp_path / "boot_reviver.jsonl"
            report = revive_bots(
                agents_dir=tmp_path,
                dry_run=False,
                wait_net=True,
                notify=True,
                log_path=log_path,
                uid=501,
                cmd_runner=fake_cmd,
                net_waiter=lambda: True,
                notifier=notifier,
            )

            self.assertEqual(report["bootstrapped"], ["com.11hopem.unloaded"])
            self.assertEqual(sorted(report["kickstarted"]), ["ai.openclaw.gateway", "com.umut.failed"])
            self.assertEqual(report["healthy_count"], 1)
            self.assertEqual(report["errors"], [])
            notifier.assert_called_once()
            self.assertTrue(log_path.exists())


if __name__ == "__main__":
    unittest.main()
