# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""Unit tests for the customer watchdog and Telegram bot command handler."""

import json
import tempfile
import unittest
from pathlib import Path

from src.customer_watchdog import compute_transitions, format_outage_alert, run_watchdog
from src.system_report import EndpointProbe, ProjectEntry
from src.telegram_bot import handle_command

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

    def test_outage_and_recovery_transitions_with_anti_spam(self):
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

            # 3rd run: recovery triggers recovery notification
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
            self.assertEqual(len(sent_tg), 2)
            self.assertIn("Düzeldi", sent_tg[1])

    def test_telegram_bot_help_and_durum_from_snapshot(self):
        self.assertIn("/musteri", handle_command("/yardim"))
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "status.json"
            snap.write_text(
                json.dumps(
                    {
                        "generated_at": "2026-12-24T19:00:00",
                        "alerts": {"p0_critical": [], "service_critical": [], "agent_failures": []},
                        "agents": [{"label": "com.11hopem.test", "last_exit_code": 0}],
                        "projects": [
                            {
                                "entry": {"name": "boutique-platform", "tier": "P0", "archived": False},
                                "probe": {"up": True, "status": 200, "latency_ms": 200},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            reply = handle_command("/durum", json_path=snap)
            self.assertIn("P0 Müşteri: <b>1/1</b>", reply)
            self.assertIn("Aktif kritik sorun yok", reply)


if __name__ == "__main__":
    unittest.main()
