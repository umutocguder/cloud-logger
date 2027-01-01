# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""Local System Observability & Report Generator for personal and customer projects.

Aggregates:
- Project inventory and categories from ~/Job/ai-context/01-projeler.md
- Live web/backend HTTP reachability, latency (ms), and TLS expiry days
- Local test suite discovery, optional test execution, and coverage extraction
- Git working tree cleanliness, unpushed commits, and GitHub Actions CI status
- macOS LaunchAgent health from src.healthcheck

Generates a local-only Markdown report (REPORT.md) and JSON snapshot
(system_status.json). Neither file should ever be published to a public repo.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from src.healthcheck import (
    AgentStatus,
    enrich_agent_statuses,
    get_launchctl_output,
    parse_launchctl_list,
    send_macos_notification,
)

HOME = Path.home()
WORKSPACES_ROOT = HOME / "Job"
DEFAULT_INDEX_PATH = WORKSPACES_ROOT / "ai-context" / "01-projeler.md"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPORT_PATH = REPO_ROOT / "REPORT.md"
DEFAULT_JSON_PATH = REPO_ROOT / "system_status.json"
DEFAULT_OWNER = "umutocguder"
GH_BIN = "/opt/homebrew/bin/gh"
TLS_WARN_DAYS = 14

IGNORED_SCAN_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "out",
    "coverage",
    "graphify-out",
    "Pods",
    ".build",
    ".dart_tool",
    ".gradle",
    "DerivedData",
    "vendor",
}

TEST_FILE_PATTERNS = (
    re.compile(r"^test_.*\.py$", re.IGNORECASE),
    re.compile(r".*_test\.py$", re.IGNORECASE),
    re.compile(r".*\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs)$", re.IGNORECASE),
    re.compile(r".*Tests?\.swift$"),
    re.compile(r".*_test\.dart$"),
    re.compile(r".*_test\.go$"),
)

TIER_ORDER = ("P0", "P1", "P2", "P3", "ARCHIVE")
TIER_TITLES = {
    "P0": "P0 — Müşteri Servisleri (Kritik)",
    "P1": "P1 — Aile & Kurumsal Servisler",
    "P2": "P2 — 11Hopem SaaS Ürünleri",
    "P3": "P3 — Kişisel Sistemler & Kariyer Botları",
    "ARCHIVE": "Arşivlenen Projeler",
}


@dataclass(frozen=True)
class ProjectEntry:
    name: str
    category: str
    tier: str
    description: str
    repo: Optional[str]
    visibility: str
    url: Optional[str]
    archived: bool = False


@dataclass(frozen=True)
class EndpointProbe:
    url: str
    up: bool
    status: Optional[int]
    latency_ms: Optional[int]
    error: Optional[str] = None
    tls_days: Optional[int] = None


@dataclass(frozen=True)
class GitState:
    is_git: bool
    branch: Optional[str] = None
    dirty_files: int = 0
    ahead_commits: int = 0
    repo: Optional[str] = None


@dataclass(frozen=True)
class TestMetrics:
    test_file_count: int = 0
    framework: Optional[str] = None
    coverage_pct: Optional[float] = None
    coverage_source: Optional[str] = None
    run_status: Optional[str] = None  # "passed", "failed", "timeout", "skipped"
    passed_count: Optional[int] = None
    failed_count: Optional[int] = None
    pass_rate_pct: Optional[float] = None


@dataclass
class ProjectReport:
    entry: ProjectEntry
    local_path: str
    on_disk: bool
    probe: Optional[EndpointProbe]
    git: GitState
    ci_conclusion: Optional[str]
    tests: TestMetrics
    severity: str  # "critical", "warning", "healthy", "archived"
    issues: List[str] = field(default_factory=list)


def assign_priority_tier(category: str, archived: bool = False) -> str:
    """Map an index section heading to a priority tier."""
    if archived:
        return "ARCHIVE"
    lowered = category.lower()
    if "customer" in lowered or "müşteri" in lowered:
        return "P0"
    if "family" in lowered or "aile" in lowered:
        return "P1"
    if "saas" in lowered:
        return "P2"
    return "P3"


def parse_project_index(text: str) -> List[ProjectEntry]:
    """Parse ~/Job/ai-context/01-projeler.md markdown tables into ProjectEntry records."""
    projects: List[ProjectEntry] = []
    current_category = "Personal"
    archived = False

    for line in text.splitlines():
        if line.startswith("## "):
            heading = line[3:].strip()
            if heading.startswith("Yardımcı") or heading.startswith("Proje klasörü olmayan"):
                break
            archived = heading.startswith("Arşiv")
            current_category = re.sub(r"\s*\([^)]*\)\s*$", "", heading).strip()
            continue

        if not line.startswith("|") or line.startswith("|---") or "| Klasör" in line or "| Proje" in line:
            continue

        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue

        name_match = re.match(r"\*\*([^*]+)\*\*(?:\s*\(`([^`]+)`\))?", cells[0])
        if not name_match:
            continue

        name = (name_match.group(2) or name_match.group(1)).strip()

        if archived:
            category = cells[1].strip("` ") if len(cells) > 1 else current_category
            description_raw = cells[2] if len(cells) > 2 else ""
            url_match = re.search(r"\]\((https?://[^)]+)\)", line)
            repo_match = re.search(r"GitHub\s*\(`([^`]+)`", line)
            projects.append(
                ProjectEntry(
                    name=name,
                    category=category,
                    tier="ARCHIVE",
                    description=re.sub(r"\s*\(\[.*?\]\(.*?\)\)", "", description_raw).strip(),
                    repo=repo_match.group(1) if repo_match else None,
                    visibility="Archived",
                    url=url_match.group(1) if url_match else None,
                    archived=True,
                )
            )
            continue

        description = cells[1]
        repo_match = re.search(r"`([^`]+)`", cells[2])
        repo = repo_match.group(1) if repo_match else None
        visibility = cells[3] if len(cells) > 3 else ""
        url_match = re.search(r"\]\((https?://[^)]+)\)", cells[4]) if len(cells) > 4 else None

        projects.append(
            ProjectEntry(
                name=name,
                category=current_category,
                tier=assign_priority_tier(current_category, archived=False),
                description=description,
                repo=repo,
                visibility=visibility,
                url=url_match.group(1) if url_match else None,
                archived=False,
            )
        )

    return projects


def _run_cmd(cmd: Sequence[str], timeout: int = 20, cwd: Optional[Path] = None) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as exc:
        return 127, "", str(exc)


def check_tls_expiry_days(url: str, timeout: int = 8) -> Optional[int]:
    """Return remaining validity days for an HTTPS endpoint's TLS certificate."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 443), timeout=timeout) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=parsed.hostname) as sock:
                cert = sock.getpeercert()
                if not cert or "notAfter" not in cert:
                    return None
                expires_at = ssl.cert_time_to_seconds(cert["notAfter"])
                return int((expires_at - time.time()) // 86400)
    except (OSError, ValueError):
        return None


def check_http_endpoint(url: str, attempts: int = 2, timeout: int = 12) -> EndpointProbe:
    """Probe an HTTP/HTTPS URL and return reachability, status, latency, and TLS days."""
    last_probe = EndpointProbe(url=url, up=False, status=None, latency_ms=None, error="unknown")
    for attempt in range(attempts):
        start = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "cloud-logger-observer/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as res:
                res.read(1)
                latency = round((time.monotonic() - start) * 1000)
                tls_days = check_tls_expiry_days(url)
                return EndpointProbe(
                    url=url,
                    up=res.status < 400,
                    status=res.status,
                    latency_ms=latency,
                    error=None if res.status < 400 else f"HTTP {res.status}",
                    tls_days=tls_days,
                )
        except urllib.error.HTTPError as exc:
            last_probe = EndpointProbe(url=url, up=False, status=exc.code, latency_ms=None, error=f"HTTP {exc.code}")
        except (OSError, ValueError) as exc:
            reason = str(getattr(exc, "reason", exc))[:80]
            last_probe = EndpointProbe(url=url, up=False, status=None, latency_ms=None, error=reason)
        if attempt + 1 < attempts:
            time.sleep(1.5)
    return last_probe


def inspect_git_state(path: Path, owner: str = DEFAULT_OWNER) -> GitState:
    """Inspect local git repository branch, dirty files, and unpushed commits."""
    if not path.is_dir():
        return GitState(is_git=False)

    rc, top, _ = _run_cmd(["git", "-C", str(path), "rev-parse", "--show-toplevel"], timeout=10)
    if rc != 0 or not top:
        return GitState(is_git=False)
    try:
        if not Path(top).samefile(path):
            return GitState(is_git=False)
    except OSError:
        return GitState(is_git=False)

    _, branch, _ = _run_cmd(["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"], timeout=10)
    _, dirty_out, _ = _run_cmd(
        ["git", "-C", str(path), "status", "--porcelain", "--", ".", ":!graphify-out"],
        timeout=10,
    )
    _, remote_url, _ = _run_cmd(["git", "-C", str(path), "remote", "get-url", "origin"], timeout=10)
    rc_ahead, ahead_out, _ = _run_cmd(["git", "-C", str(path), "rev-list", "--count", "@{u}..HEAD"], timeout=10)

    dirty_count = len([ln for ln in dirty_out.splitlines() if ln.strip()]) if dirty_out else 0
    ahead_count = int(ahead_out) if rc_ahead == 0 and ahead_out.isdigit() else 0
    repo = None
    if remote_url and f"/{owner}/" in remote_url:
        repo = re.sub(r"\.git$", "", remote_url.rsplit("/", 1)[-1])

    return GitState(
        is_git=True,
        branch=branch or None,
        dirty_files=dirty_count,
        ahead_commits=ahead_count,
        repo=repo,
    )


def inspect_last_ci(repo: Optional[str], owner: str = DEFAULT_OWNER) -> Optional[str]:
    """Fetch the latest GitHub Actions conclusion for a repository via `gh`."""
    if not repo or not Path(GH_BIN).exists():
        return None
    rc, out, _ = _run_cmd(
        [GH_BIN, "run", "list", "-R", f"{owner}/{repo}", "-L", "1", "--json", "conclusion"],
        timeout=15,
    )
    if rc != 0 or not out:
        return None
    try:
        runs = json.loads(out)
        return runs[0].get("conclusion") if runs else None
    except (json.JSONDecodeError, IndexError, TypeError):
        return None


def _read_existing_coverage(path: Path) -> Tuple[Optional[float], Optional[str]]:
    """Read coverage percentage from standard JS/TS or Python coverage artifacts if present."""
    summary_json = path / "coverage" / "coverage-summary.json"
    if summary_json.is_file():
        try:
            data = json.loads(summary_json.read_text(encoding="utf-8"))
            pct = data.get("total", {}).get("lines", {}).get("pct")
            if isinstance(pct, (int, float)):
                return round(float(pct), 1), "coverage-summary.json"
        except (OSError, json.JSONDecodeError, AttributeError):
            pass

    py_cov_json = path / "coverage.json"
    if py_cov_json.is_file():
        try:
            data = json.loads(py_cov_json.read_text(encoding="utf-8"))
            pct = data.get("totals", {}).get("percent_covered")
            if isinstance(pct, (int, float)):
                return round(float(pct), 1), "coverage.json"
        except (OSError, json.JSONDecodeError, AttributeError):
            pass

    cov_xml = path / "coverage.xml"
    if cov_xml.is_file():
        try:
            root = ET.parse(cov_xml).getroot()
            line_rate = root.attrib.get("line-rate")
            if line_rate is not None:
                return round(float(line_rate) * 100.0, 1), "coverage.xml"
        except (OSError, ET.ParseError, ValueError):
            pass

    return None, None


def _detect_test_framework(path: Path, test_files: Sequence[Path]) -> Optional[str]:
    pkg_json = path / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            scripts = pkg.get("scripts", {}) or {}
            test_script = str(scripts.get("test", ""))
            deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
            if "vitest" in test_script or "vitest" in deps:
                return "vitest"
            if "jest" in test_script or "jest" in deps:
                return "jest"
            if "playwright" in test_script:
                return "playwright"
            if "node --test" in test_script:
                return "node-test"
            if test_script and "no test specified" not in test_script:
                return "npm-test"
        except (OSError, json.JSONDecodeError):
            pass

    if any(f.suffix == ".py" for f in test_files):
        if (path / "pytest.ini").exists() or (path / "pyproject.toml").exists():
            return "pytest/unittest"
        return "unittest"
    if any(f.suffix == ".swift" for f in test_files):
        return "swift-test"
    if any(f.suffix == ".dart" for f in test_files):
        return "flutter-test"
    return None


def _execute_local_tests(path: Path, framework: Optional[str], timeout: int = 45) -> Tuple[Optional[str], Optional[int], Optional[int]]:
    """Run lightweight local unit tests when explicitly requested."""
    if not framework:
        return None, None, None

    if framework in ("node-test", "vitest", "jest", "npm-test"):
        if not (path / "node_modules").exists() and framework != "node-test":
            return "skipped", None, None
        rc, out, err = _run_cmd(["npm", "test", "--silent"], timeout=timeout, cwd=path)
        combined = f"{out}\n{err}"
        if rc == 124:
            return "timeout", None, None
        passed, failed = _parse_test_counts(combined)
        return ("passed" if rc == 0 else "failed"), passed, failed

    if framework in ("pytest/unittest", "unittest"):
        venv_py = path / ".venv" / "bin" / "python"
        py_bin = str(venv_py) if venv_py.exists() else "/usr/bin/python3"
        rc, out, err = _run_cmd([py_bin, "-m", "unittest", "discover", "-s", "tests"], timeout=timeout, cwd=path)
        combined = f"{out}\n{err}"
        if rc == 124:
            return "timeout", None, None
        passed, failed = _parse_test_counts(combined)
        return ("passed" if rc == 0 else "failed"), passed, failed

    return "skipped", None, None


def _parse_test_counts(output: str) -> Tuple[Optional[int], Optional[int]]:
    """Extract (passed, failed) counts from unittest, pytest, vitest, jest, or node --test output."""
    # node --test: "pass 12" / "fail 0"
    m_node_pass = re.search(r"ℹ\s+pass\s+(\d+)", output)
    m_node_fail = re.search(r"ℹ\s+fail\s+(\d+)", output)
    if m_node_pass and m_node_fail:
        return int(m_node_pass.group(1)), int(m_node_fail.group(1))

    # Python unittest: "Ran 14 tests in 0.02s" + "OK" or "FAILED (failures=1, errors=2)"
    m_uni = re.search(r"Ran\s+(\d+)\s+tests?\s+in", output)
    if m_uni:
        total = int(m_uni.group(1))
        m_fail = re.search(r"failures=(\d+)", output)
        m_err = re.search(r"errors=(\d+)", output)
        failed = (int(m_fail.group(1)) if m_fail else 0) + (int(m_err.group(1)) if m_err else 0)
        return max(0, total - failed), failed

    # pytest / vitest / jest: "12 passed, 1 failed"
    m_passed = re.search(r"(\d+)\s+passed", output)
    m_failed = re.search(r"(\d+)\s+failed", output)
    if m_passed or m_failed:
        return (int(m_passed.group(1)) if m_passed else 0), (int(m_failed.group(1)) if m_failed else 0)

    return None, None


def inspect_test_suite(path: Path, run_tests: bool = False, timeout: int = 45) -> TestMetrics:
    """Discover test files, framework, existing coverage reports, and optionally run tests."""
    if not path.is_dir():
        return TestMetrics()

    test_files: List[Path] = []
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in IGNORED_SCAN_DIRS and not d.startswith(".")]
        for fname in files:
            if any(pat.match(fname) for pat in TEST_FILE_PATTERNS):
                test_files.append(Path(root) / fname)

    framework = _detect_test_framework(path, test_files)
    cov_pct, cov_source = _read_existing_coverage(path)

    run_status: Optional[str] = None
    passed_count: Optional[int] = None
    failed_count: Optional[int] = None
    pass_rate_pct: Optional[float] = None

    if run_tests and test_files:
        run_status, passed_count, failed_count = _execute_local_tests(path, framework, timeout=timeout)
        if passed_count is not None and failed_count is not None and (passed_count + failed_count) > 0:
            pass_rate_pct = round((passed_count / (passed_count + failed_count)) * 100.0, 1)

    return TestMetrics(
        test_file_count=len(test_files),
        framework=framework,
        coverage_pct=cov_pct,
        coverage_source=cov_source,
        run_status=run_status,
        passed_count=passed_count,
        failed_count=failed_count,
        pass_rate_pct=pass_rate_pct,
    )


CATEGORY_SUBDIRS = (
    "personal",
    "*-bots",
    "11hopem-saas",
    "11hopem-family",
    "11hopem-customers",
)


def resolve_project_path(workspaces_root: Path, name: str) -> Path:
    """Locate a project folder directly under workspaces_root or inside its category subfolder."""
    direct = workspaces_root / name
    if direct.is_dir():
        return direct
    for sub in CATEGORY_SUBDIRS:
        for category in sorted(workspaces_root.glob(sub)):
            candidate = category / name
            if candidate.is_dir():
                return candidate
    return direct


def evaluate_project(
    entry: ProjectEntry,
    workspaces_root: Path = WORKSPACES_ROOT,
    check_ci: bool = True,
    run_tests: bool = False,
) -> ProjectReport:
    """Collect full health telemetry for a single project."""
    local_path = resolve_project_path(workspaces_root, entry.name)
    on_disk = local_path.is_dir()
    probe = check_http_endpoint(entry.url) if entry.url and not entry.archived else None
    git = inspect_git_state(local_path) if on_disk else GitState(is_git=False)
    repo_name = git.repo or entry.repo
    ci = inspect_last_ci(repo_name) if (check_ci and not entry.archived) else None
    tests = inspect_test_suite(local_path, run_tests=run_tests) if (on_disk and not entry.archived) else TestMetrics()

    issues: List[str] = []
    if entry.archived:
        return ProjectReport(
            entry=entry,
            local_path=str(local_path),
            on_disk=on_disk,
            probe=probe,
            git=git,
            ci_conclusion=ci,
            tests=tests,
            severity="archived",
            issues=[],
        )

    severity = "healthy"
    if probe and not probe.up:
        severity = "critical"
        issues.append(f"Site kapalı ({probe.error})")
    if probe and probe.tls_days is not None and probe.tls_days < TLS_WARN_DAYS:
        if severity != "critical":
            severity = "warning"
        issues.append(f"SSL {probe.tls_days} gün içinde bitiyor")
    if ci in ("failure", "timed_out", "startup_failure"):
        if entry.tier == "P0":
            severity = "critical"
        elif severity == "healthy":
            severity = "warning"
        issues.append(f"CI kırık ({ci})")
    if tests.run_status == "failed":
        if entry.tier == "P0":
            severity = "critical"
        elif severity == "healthy":
            severity = "warning"
        issues.append("Lokal testler başarısız")
    if not on_disk:
        if severity == "healthy":
            severity = "warning"
        issues.append("Klasör diskte yok")
    elif not git.is_git:
        if severity == "healthy":
            severity = "warning"
        issues.append("Git deposu yok")
    if git.dirty_files:
        if severity == "healthy":
            severity = "warning"
        issues.append(f"{git.dirty_files} dosya commit'lenmemiş")
    if git.ahead_commits:
        if severity == "healthy":
            severity = "warning"
        issues.append(f"{git.ahead_commits} commit push'lanmamış")

    return ProjectReport(
        entry=entry,
        local_path=str(local_path),
        on_disk=on_disk,
        probe=probe,
        git=git,
        ci_conclusion=ci,
        tests=tests,
        severity=severity,
        issues=issues,
    )


def evaluate_alerts(projects: Sequence[ProjectReport], agents: Sequence[AgentStatus]) -> Dict[str, List[str]]:
    """Separate P0 customer incidents from general service/agent warnings."""
    p0_critical: List[str] = []
    service_critical: List[str] = []
    agent_failures: List[str] = []

    for p in projects:
        if p.entry.archived:
            continue
        if p.probe and not p.probe.up:
            msg = f"{p.entry.name} ({p.entry.url}): {p.probe.error}"
            if p.entry.tier == "P0":
                p0_critical.append(msg)
            else:
                service_critical.append(msg)
        elif p.entry.tier == "P0" and p.severity == "critical":
            p0_critical.append(f"{p.entry.name}: {', '.join(p.issues)}")

    for a in agents:
        if not a.is_healthy:
            agent_failures.append(f"{a.label} (exit {a.last_exit_code})")

    return {
        "p0_critical": p0_critical,
        "service_critical": service_critical,
        "agent_failures": agent_failures,
    }


def _severity_icon(severity: str) -> str:
    return {
        "critical": "🔴",
        "warning": "🟡",
        "healthy": "🟢",
        "archived": "⚪",
    }.get(severity, "⚪")


def _format_live_cell(probe: Optional[EndpointProbe], url: Optional[str]) -> str:
    if not url:
        return "—"
    if not probe:
        return f"[arşiv]({url})"
    if probe.up:
        tls_txt = f" · SSL {probe.tls_days}g" if probe.tls_days is not None else ""
        return f"✅ [{probe.status} · {probe.latency_ms} ms]({url}){tls_txt}"
    return f"🔴 [kapalı ({probe.error})]({url})"


def _format_test_cell(tests: TestMetrics, ci: Optional[str]) -> str:
    parts: List[str] = []
    if tests.test_file_count > 0:
        fw = f" ({tests.framework})" if tests.framework else ""
        parts.append(f"{tests.test_file_count} dosya{fw}")
    else:
        parts.append("test yok")

    if tests.run_status == "passed":
        if tests.pass_rate_pct is not None:
            parts.append(f"lokal %{tests.pass_rate_pct:g} ({tests.passed_count}/{tests.passed_count + (tests.failed_count or 0)})")
        else:
            parts.append("lokal geçti")
    elif tests.run_status == "failed":
        parts.append("lokal KALDI")

    if tests.coverage_pct is not None:
        parts.append(f"cov %{tests.coverage_pct:g}")

    if ci:
        ci_icon = "✅" if ci == "success" else ("🔴" if ci in ("failure", "timed_out", "startup_failure") else "⚪")
        parts.append(f"CI {ci_icon}")

    return " · ".join(parts)


def render_markdown_report(
    projects: Sequence[ProjectReport],
    agents: Sequence[AgentStatus],
    generated_at: datetime,
) -> str:
    """Render a professional local-only Markdown system status report."""
    active_projects = [p for p in projects if not p.entry.archived]
    live_projects = [p for p in active_projects if p.probe is not None]
    live_up = sum(1 for p in live_projects if p.probe and p.probe.up)

    p0_projects = [p for p in active_projects if p.entry.tier == "P0"]
    p0_live = [p for p in p0_projects if p.probe is not None]
    p0_up = sum(1 for p in p0_live if p.probe and p.probe.up)

    healthy_projects = sum(1 for p in active_projects if p.severity == "healthy")
    with_tests = [p for p in active_projects if p.tests.test_file_count > 0]
    with_cov = [p for p in active_projects if p.tests.coverage_pct is not None]
    total_test_files = sum(p.tests.test_file_count for p in active_projects)
    avg_cov = round(sum(p.tests.coverage_pct for p in with_cov if p.tests.coverage_pct is not None) / len(with_cov), 1) if with_cov else None

    healthy_agents = sum(1 for a in agents if a.is_healthy)
    alerts = evaluate_alerts(projects, agents)
    has_incident = bool(alerts["p0_critical"] or alerts["service_critical"] or alerts["agent_failures"])

    lines: List[str] = [
        "# 11Hopem Sistem Durumu ve Gözlemlenebilirlik Raporu",
        "",
        f"> 🔒 **Gizli Yerel Rapor** — Bu dosya `.gitignore` altındadır, dışarıya açılmaz.  ",
        f"> Son güncelleme: **{generated_at:%d.%m.%Y %H:%M:%S}**",
        "",
        "## Yönetici Özeti",
        "",
        "| Metrik | Durum | Detay |",
        "|---|---|---|",
        f"| **P0 Müşteri Servisleri** | {'🟢 Sorunsuz' if p0_up == len(p0_live) and not alerts['p0_critical'] else '🔴 ACİL MÜDAHALE'} | **{p0_up}/{len(p0_live)}** canlı müşteri sitesi ayakta ({len(p0_projects)} toplam müşteri projesi) |",
        f"| **Tüm Canlı Web / Servisler** | {'🟢 Tümü Ayakta' if live_up == len(live_projects) else '🔴 Kesinti Var'} | **{live_up}/{len(live_projects)}** canlı uç yanıt veriyor |",
        f"| **Mac Otomasyonları (LaunchAgents)** | {'🟢 Sağlıklı' if healthy_agents == len(agents) else '🔴 Hatalı Servis'} | **{healthy_agents}/{len(agents)}** servis `exit 0` |",
        f"| **Genel Proje Sağlığı (Git/CI/Site)** | {'🟢 Temiz' if healthy_projects == len(active_projects) else '🟡 Dikkat'} | **{healthy_projects}/{len(active_projects)}** aktif proje tamamen temiz |",
        f"| **Test Envanteri & Coverage** | {'🟢 Aktif' if with_tests else '🟡 Eksik'} | **{len(with_tests)}/{len(active_projects)}** projede test var ({total_test_files} test dosyası)"
        + (f" · Ölçülen ortalama coverage: **%{avg_cov}** ({len(with_cov)} proje)" if avg_cov is not None else " · Lokal coverage raporu henüz üretilmemiş")
        + " |",
        "",
    ]

    lines.append("## Kritik Uyarılar")
    lines.append("")
    if not has_incident:
        lines.append("- 🟢 **Aktif kritik kesinti yok.** Tüm müşteri servisleri, canlı web siteleri ve Mac otomasyonları sağlıklı çalışıyor.")
    else:
        for item in alerts["p0_critical"]:
            lines.append(f"- 🔴 **[P0 MÜŞTERİ]** {item}")
        for item in alerts["service_critical"]:
            lines.append(f"- 🔴 **[CANLI SİTE]** {item}")
        for item in alerts["agent_failures"]:
            lines.append(f"- 🔴 **[LAUNCHAGENT]** {item}")
    lines.append("")

    severity_rank = {"critical": 0, "warning": 1, "healthy": 2, "archived": 3}

    for tier in ("P0", "P1", "P2", "P3"):
        tier_items = sorted(
            [p for p in active_projects if p.entry.tier == tier],
            key=lambda x: (severity_rank.get(x.severity, 9), x.entry.name.lower()),
        )
        if not tier_items:
            continue

        lines.extend([
            f"## {TIER_TITLES[tier]}",
            "",
            "| Durum | Proje | Ne Yapar | Canlılık & SSL | Testler & CI | Konum / Sorunlar |",
            "|---|---|---|---|---|---|",
        ])

        for p in tier_items:
            icon = _severity_icon(p.severity)
            live_cell = _format_live_cell(p.probe, p.entry.url)
            test_cell = _format_test_cell(p.tests, p.ci_conclusion)
            branch_txt = f"`{p.git.branch}`" if p.git.branch else "—"
            issue_txt = ", ".join(p.issues) if p.issues else "Sorun yok"
            rel_loc = p.local_path.replace(str(HOME), "~")
            loc_cell = f"`{rel_loc}` ({branch_txt}) — {issue_txt}"
            desc = p.entry.description.replace("|", "\\|")
            lines.append(f"| {icon} | **{p.entry.name}** | {desc} | {live_cell} | {test_cell} | {loc_cell} |")

        lines.append("")

    # LaunchAgents section
    lines.extend([
        "## Mac Otomasyonları (LaunchAgents)",
        "",
        "| Durum | Servis Etiketi | Çalışma | Zamanlama | Son Çalışma | Exit |",
        "|---|---|---|---|---|---|",
    ])
    for agent in sorted(agents, key=lambda a: (0 if not a.is_healthy else 1, a.label)):
        icon = "🟢" if agent.is_healthy else "🔴"
        state_str = f"aktif (PID {agent.pid})" if agent.pid is not None else "beklemede"
        sched_str = agent.schedule or "—"
        last_str = agent.last_run or "—"
        lines.append(f"| {icon} | `{agent.label}` | {state_str} | {sched_str} | {last_str} | `{agent.last_exit_code}` |")
    lines.append("")

    # Test & coverage summary
    no_tests_p0_p2 = [p.entry.name for p in active_projects if p.entry.tier in ("P0", "P1", "P2") and p.tests.test_file_count == 0]
    lines.extend([
        "## Test & Coverage Görünümü",
        "",
        f"- **Test dosyası bulunan aktif projeler:** {len(with_tests)}/{len(active_projects)} (toplam {total_test_files} test dosyası)",
        f"- **Test dosyası olmayan P0/P1/P2 (müşteri, aile, SaaS) projeleri ({len(no_tests_p0_p2)}):** "
        + (", ".join(f"`{n}`" for n in no_tests_p0_p2) if no_tests_p0_p2 else "yok"),
        "- **Lokal testleri çalıştırarak raporu yenilemek için:** `python3 -m src.system_report --run-tests`",
        "",
    ])

    archived_projects = [p for p in projects if p.entry.archived]
    if archived_projects:
        lines.extend([
            "## Arşivlenen Projeler (Alarm Üretmez)",
            "",
            ", ".join(f"`{p.entry.name}`" for p in archived_projects),
            "",
        ])

    return "\n".join(lines)


def generate_system_report(
    index_path: Path = DEFAULT_INDEX_PATH,
    workspaces_root: Path = WORKSPACES_ROOT,
    report_path: Path = DEFAULT_REPORT_PATH,
    json_path: Path = DEFAULT_JSON_PATH,
    check_ci: bool = True,
    run_tests: bool = False,
    notify_macos: bool = False,
) -> dict:
    """Run full local system inspection, write REPORT.md and system_status.json, and return snapshot."""
    entries = parse_project_index(index_path.read_text(encoding="utf-8"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        projects = list(
            pool.map(
                lambda e: evaluate_project(e, workspaces_root=workspaces_root, check_ci=check_ci, run_tests=run_tests),
                entries,
            )
        )

    try:
        agents = enrich_agent_statuses(parse_launchctl_list(get_launchctl_output()))
    except Exception:
        agents = []

    now = datetime.now()
    markdown = render_markdown_report(projects, agents, now)
    report_path.write_text(markdown, encoding="utf-8")

    alerts = evaluate_alerts(projects, agents)
    snapshot = {
        "generated_at": now.isoformat(),
        "alerts": alerts,
        "agents": [asdict(a) for a in agents],
        "projects": [asdict(p) for p in projects],
    }
    json_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")

    if notify_macos and (alerts["p0_critical"] or alerts["service_critical"] or alerts["agent_failures"]):
        if alerts["p0_critical"]:
            send_macos_notification(
                title="ACİL: Müşteri Servisi Hatası!",
                message="; ".join(alerts["p0_critical"][:2]),
                subtitle="11Hopem P0 Alert",
            )
        else:
            combined = alerts["service_critical"] + alerts["agent_failures"]
            send_macos_notification(
                title="11Hopem Sistem Uyarısı",
                message="; ".join(combined[:2]),
                subtitle="System Status Report",
            )

    return snapshot


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate local 11Hopem system status REPORT.md")
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX_PATH)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON_PATH)
    parser.add_argument("--no-ci", action="store_true", help="Skip GitHub Actions CI lookups")
    parser.add_argument("--run-tests", action="store_true", help="Run local unit tests for discovered suites")
    parser.add_argument("--notify", action="store_true", help="Send macOS notification on critical incidents")
    args = parser.parse_args(argv)

    snapshot = generate_system_report(
        index_path=args.index,
        report_path=args.report,
        json_path=args.json_out,
        check_ci=not args.no_ci,
        run_tests=args.run_tests,
        notify_macos=args.notify,
    )
    alerts = snapshot["alerts"]
    has_p0 = bool(alerts["p0_critical"])
    print(f"Report written to {args.report} (P0 alerts: {len(alerts['p0_critical'])}, service alerts: {len(alerts['service_critical'])}, agent failures: {len(alerts['agent_failures'])})")
    return 2 if has_p0 else (1 if alerts["service_critical"] or alerts["agent_failures"] else 0)


if __name__ == "__main__":
    raise SystemExit(main())
