# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""Unit tests for the customer watchdog, Telegram splitter, and full-status bot handler."""

import json
import tempfile
import unittest
from pathlib import Path

from src.customer_watchdog import compute_transitions, run_watchdog
from src.system_report import EndpointProbe, ProjectEntry
from src.telegram_bot import handle_command
from src.telegram_notifier import split_telegram_message

MINI_INDEX = """# Proje dizini

## 11Hopem Customers (`~/mycodespaces`)

| Klasör | Ne işe yarar | Depo | Görünürlük | Not / Canlı |
|---|---|---|---|---|
| **boutique-platform** | E-ticaret | `boutique-platform` | Public | [missbetyy.com](https://missbetyy.com) |
| **nmg-sondaj** | Sondaj | `nmg-sondaj` | Public | [sondaj.11hopem.com](https://sondaj.11hopem.com) |
"""


class TestCustomerWatchdog(unittest.TestCase):
    def test_offline_detection_suppresses_false_alarm(self):
        e1 = ProjectEntry("boutique-platform", "11Hopem Customers", "P0", "x", None, "", "https://missbetyy.com")
        e2 = ProjectEntry("nmg-sondaj", "11Hopem Customers", "P0", "x", None, "", "https://sondaj.11hopem.com")
        p1 = EndpointProbe("https://missbetyy.com", False, None, None, "DNS error")
        p2 = EndpointProbe("https://sondaj.11hopem.com", False, None, None, "DNS error")
        newly_down, recovered, tls = compute_transitions([(e1, p1), (e2, p2)], [], {}, "2026-12-24")
        self.assertIsNone(newly_down)
        self.assertEqual(recovered, [])
        self.assertEqual(tls, [])

    def test_only_notifies_on_problems_and_never_spams_or_sends_all_good(self):
        with tempfile.TemporaryDirectory() as tmp:
            idx = Path(tmp) / "index.md"
            idx.write_text(MINI_INDEX, encoding="utf-8")
            state_path = Path(tmp) / "state.json"

            sent_tg = []
            sent_mac = []

            def probe_one_down(url: str) -> EndpointProbe:
                if "missbetyy" in url:
                    return EndpointProbe(url, False, 502, None, "HTTP 502")
                return EndpointProbe(url, True, 200, 120, None, tls_days=45)

            # 1st run: new outage triggers alert
            r1 = run_watchdog(
                index_path=idx,
                tiers=("P0",),
                state_path=state_path,
                notify=True,
                probe_fn=probe_one_down,
                telegram_sender=lambda m: sent_tg.append(m) or True,
                macos_notifier=lambda t, m, s: sent_mac.append((t, m)) or True,
            )
            self.assertEqual(r1["newly_down"], ["boutique-platform"])
            self.assertEqual(len(sent_tg), 1)
            self.assertIn("ACİL: P0 MÜŞTERİ", sent_tg[0])
            self.assertEqual(len(sent_mac), 1)

            # 2nd run: same outage should NOT spam
            r2 = run_watchdog(
                index_path=idx,
                tiers=("P0",),
                state_path=state_path,
                notify=True,
                probe_fn=probe_one_down,
                telegram_sender=lambda m: sent_tg.append(m) or True,
                macos_notifier=lambda t, m, s: sent_mac.append((t, m)) or True,
            )
            self.assertEqual(r2["newly_down"], [])
            self.assertEqual(len(sent_tg), 1)

            # 3rd run: recovery updates state silently (no unsolicited "all good" message)
            r3 = run_watchdog(
                index_path=idx,
                tiers=("P0",),
                state_path=state_path,
                notify=True,
                probe_fn=lambda url: EndpointProbe(url, True, 200, 110, None, tls_days=45),
                telegram_sender=lambda m: sent_tg.append(m) or True,
                macos_notifier=lambda t, m, s: sent_mac.append((t, m)) or True,
            )
            self.assertEqual(r3["recovered"], ["boutique-platform"])
            self.assertEqual(len(sent_tg), 1)

    def test_telegram_bot_returns_full_itemized_report_on_durum_and_natural_text(self):
        self.assertIn("/durum", handle_command("/yardim"))
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "status.json"
            snap.write_text(
                json.dumps(
                    {
                        "generated_at": "2026-12-24T21:00:00",
                        "alerts": {"p0_critical": [], "service_critical": [], "agent_failures": []},
                        "agents": [{"label": "com.11hopem.customer-watchdog", "pid": None, "last_exit_code": 0}],
                        "projects": [
                            {
                                "entry": {
                                    "name": "boutique-platform",
                                    "tier": "P0",
                                    "url": "https://missbetyy.com",
                                    "archived": False,
                                },
                                "probe": {"up": True, "status": 200, "latency_ms": 200, "tls_days": 50},
                                "tests": {"test_file_count": 28, "framework": "npm-test", "coverage_pct": None},
                                "git": {"branch": "dev"},
                                "ci_conclusion": "success",
                                "severity": "healthy",
                                "issues": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            fake_backend = lambda: (True, 404, 180, None)
            reply = handle_command("sistem ne durumda", json_path=snap, backend_prober=fake_backend)
            self.assertIn("11Hopem Tam Sistem Durumu", reply)
            self.assertIn("hopem-software-cloud", reply)
            self.assertIn("missbetyy.com", reply)
            self.assertIn("28 test/npm-test", reply)
            self.assertIn("com.11hopem.customer-watchdog", reply)

    def test_split_telegram_message_preserves_all_lines(self):
        long_text = "\n".join(f"Line {i:03d}: " + ("x" * 80) for i in range(100))
        chunks = split_telegram_message(long_text, max_chars=1000)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 1000)
        self.assertIn("Line 000:", chunks[0])
        self.assertIn("Line 099:", chunks[-1])


if __name__ == "__main__":
    unittest.main()
