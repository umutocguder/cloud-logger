# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""Unit tests for the local system observability report generator."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from src.healthcheck import AgentStatus
from src.system_report import (
    EndpointProbe,
    GitState,
    ProjectEntry,
    ProjectReport,
    TestMetrics,
    _parse_test_counts,
    assign_priority_tier,
    evaluate_alerts,
    inspect_test_suite,
    parse_project_index,
    render_markdown_report,
)

SAMPLE_INDEX = """# Proje dizini

## 11Hopem Customers (`~/mycodespaces`)

| Klasör | Ne işe yarar | Depo | Görünürlük | Not / Canlı |
|---|---|---|---|---|
| **boutique-platform** | Butik e-ticaret platformu | `boutique-platform` | 🌐 Public | [boutique-platform](projeler/boutique-platform.md) · [missbetyy.com](https://missbetyy.com) |
| **zootech** | Saha takip iOS uygulaması | `eleman-takip` | 🌐 Public | [eleman-takip](projeler/eleman-takip-zootech.md) |

## 11Hopem SaaS (`~/mycodespaces`)

| Klasör | Ne işe yarar | Depo | Görünürlük | Not / Canlı |
|---|---|---|---|---|
| **11hopem-software** | Ana kurumsal site | `11hopem-software` | 🌐 Public | [11hopem](projeler/11hopem-software.md) · [11hopem.com](https://11hopem.com) |

## Arşivlenen (Deaktif) Projeler

| Proje / Sohbet | Kategori | Ne işe yarar | Nerede duruyor |
|---|---|---|---|
| **asanat** (`custom-rugs`) | `11Hopem Customers` | Halı e-ticaret | Disk + GitHub (`custom-rugs`) |
"""


class TestSystemReport(unittest.TestCase):
    def test_parse_project_index_and_tiers(self):
        entries = parse_project_index(SAMPLE_INDEX)
        self.assertEqual(len(entries), 4)

        by_name = {e.name: e for e in entries}
        self.assertEqual(by_name["boutique-platform"].tier, "P0")
        self.assertEqual(by_name["boutique-platform"].url, "https://missbetyy.com")
        self.assertEqual(by_name["zootech"].tier, "P0")
        self.assertIsNone(by_name["zootech"].url)
        self.assertEqual(by_name["11hopem-software"].tier, "P2")
        self.assertTrue(by_name["custom-rugs"].archived)
        self.assertEqual(by_name["custom-rugs"].tier, "ARCHIVE")

    def test_assign_priority_tier(self):
        self.assertEqual(assign_priority_tier("11Hopem Customers"), "P0")
        self.assertEqual(assign_priority_tier("11Hopem Family"), "P1")
        self.assertEqual(assign_priority_tier("11Hopem SaaS"), "P2")
        self.assertEqual(assign_priority_tier("Personal"), "P3")
        self.assertEqual(assign_priority_tier("11Hopem Customers", archived=True), "ARCHIVE")

    def test_inspect_test_suite_reads_coverage_and_counts_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            (root / "tests" / "test_app.py").write_text("def test_ok(): pass\n", encoding="utf-8")
            (root / "coverage.json").write_text(
                json.dumps({"totals": {"percent_covered": 84.56}}),
                encoding="utf-8",
            )
            metrics = inspect_test_suite(root, run_tests=False)
            self.assertEqual(metrics.test_file_count, 1)
            self.assertEqual(metrics.framework, "unittest")
            self.assertEqual(metrics.coverage_pct, 84.6)
            self.assertEqual(metrics.coverage_source, "coverage.json")

    def test_parse_test_counts_multiple_runners(self):
        self.assertEqual(_parse_test_counts("Ran 12 tests in 0.04s\n\nOK"), (12, 0))
        self.assertEqual(_parse_test_counts("Ran 10 tests in 0.1s\nFAILED (failures=2, errors=1)"), (7, 3))
        self.assertEqual(_parse_test_counts("ℹ tests 8\nℹ pass 7\nℹ fail 1"), (7, 1))
        self.assertEqual(_parse_test_counts("15 passed, 2 failed in 1.2s"), (15, 2))

    def test_evaluate_alerts_prioritizes_p0_customer_outage(self):
        p0_down = ProjectReport(
            entry=ProjectEntry("boutique-platform", "11Hopem Customers", "P0", "E-ticaret", "boutique-platform", "Public", "https://missbetyy.com"),
            local_path="/tmp/boutique-platform",
            on_disk=True,
            probe=EndpointProbe("https://missbetyy.com", up=False, status=503, latency_ms=None, error="HTTP 503"),
            git=GitState(is_git=True, branch="master"),
            ci_conclusion="success",
            tests=TestMetrics(test_file_count=3, framework="vitest", coverage_pct=78.0),
            severity="critical",
            issues=["Site kapalı (HTTP 503)"],
        )
        agents = [AgentStatus(label="com.11hopem.mail-checker", pid=None, last_exit_code=1)]
        alerts = evaluate_alerts([p0_down], agents)
        self.assertEqual(len(alerts["p0_critical"]), 1)
        self.assertIn("boutique-platform", alerts["p0_critical"][0])
        self.assertEqual(len(alerts["agent_failures"]), 1)

        md = render_markdown_report([p0_down], agents, datetime(2026, 12, 24, 19, 0, 0))
        self.assertIn("P0 — Müşteri Servisleri (Kritik)", md)
        self.assertIn("🔴 **[P0 MÜŞTERİ]**", md)
        self.assertIn("cov %78", md)


if __name__ == "__main__":
    unittest.main()
