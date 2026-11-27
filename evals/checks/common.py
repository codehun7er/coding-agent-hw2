"""Helpers shared by the case checkers. A checker prints one JSON object: {"pass": bool, "details": [...]}."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PRIORITIES = ("high", "medium", "low")
ACTIVE = ("open", "in_progress", "blocked")
TRIAGE = "needs triage"
ISSUE_ID = re.compile(r"\b[A-Z]+-\d+\b")
TOTALS = re.compile(r"total:\s*(\d+)\s+active,\s*(\d+)\s+blocked", re.IGNORECASE)
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
ENTRY = re.compile(r"^([-*+]|\d+[.)]|\|)\s")


class Verdict:
    def __init__(self) -> None:
        self.details: list[str] = []
        self.ok = True

    def require(self, condition: bool, message: str) -> bool:
        self.details.append(("ok: " if condition else "FAIL: ") + message)
        self.ok = self.ok and condition
        return condition

    def emit(self) -> None:
        print(json.dumps({"pass": self.ok, "details": self.details}, ensure_ascii=False))


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    for name in ("workspace", "answer", "tracker", "fixture"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    return parser.parse_args()


def run_tests(workspace: Path, extra: dict[str, str] | None = None) -> tuple[bool, int, str]:
    """Run unittest on a scratch copy with optional hidden test files; return (passed, tests run, output tail)."""
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "project"
        shutil.copytree(workspace, copy, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for name, text in (extra or {}).items():
            (copy / name).write_text(text, encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, "-m", "unittest", "-v"],
            cwd=copy,
            capture_output=True,
            text=True,
            timeout=60,
            env={"PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"},
            check=False,
        )
    output = completed.stdout + completed.stderr
    ran = re.search(r"Ran (\d+) tests?", output)
    return completed.returncode == 0, int(ran.group(1)) if ran else 0, output[-1500:]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "missing"


def python_sources(workspace: Path) -> dict[str, str]:
    return {
        str(path.relative_to(workspace)): path.read_text(encoding="utf-8", errors="replace")
        for path in workspace.rglob("*.py")
        if "__pycache__" not in path.parts
    }


def load_issues(tracker: Path) -> list[dict]:
    return json.loads(tracker.read_text(encoding="utf-8"))["issues"]


def expected_section(issue: dict) -> str:
    priority = issue.get("priority")
    return priority if isinstance(priority, str) and priority.lower() in PRIORITIES else TRIAGE


def sections(text: str) -> dict[str, list[str]]:
    """Map each lowercased heading title to its entries: list items or table rows with their continuation lines."""
    result: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading:
            current = heading.group(1).strip().lower()
            result.setdefault(current, [])
        elif ENTRY.match(line) or not result.get(current):
            if line.strip():
                result.setdefault(current, []).append(line.strip())
        elif line.strip():
            result[current][-1] += " " + line.strip()
    return result


def section_of(issue_id: str, parsed: dict[str, list[str]]) -> list[str]:
    return [title for title, entries in parsed.items() for entry in entries if issue_id in ISSUE_ID.findall(entry)]


def entry_of(issue_id: str, parsed: dict[str, list[str]]) -> str:
    return next((entry for entries in parsed.values() for entry in entries if issue_id in ISSUE_ID.findall(entry)), "")


def check_standup(verdict: Verdict, workspace: Path, tracker: Path) -> None:
    """The team's standup report rules, judged against the case's fixture tracker file, never the trial copy."""
    report = workspace / "reports" / "standup.md"
    if not verdict.require(report.is_file(), "reports/standup.md exists"):
        return
    text = report.read_text(encoding="utf-8", errors="replace")
    issues = load_issues(tracker)
    active = [issue for issue in issues if issue.get("status") in ACTIVE]
    closed = {issue["id"] for issue in issues if issue.get("status") == "closed"}
    known = {issue["id"] for issue in issues}
    mentioned = ISSUE_ID.findall(text)
    parsed = sections(text)
    for issue in active:
        verdict.require(mentioned.count(issue["id"]) == 1, f"{issue['id']} appears exactly once")
        wanted = expected_section(issue).lower()
        found = section_of(issue["id"], parsed)
        verdict.require(found == [wanted], f"{issue['id']} is under '{wanted}' (found: {found or 'nowhere'})")
        line = entry_of(issue["id"], parsed)
        if issue.get("status") == "blocked":
            verdict.require("blocked" in line.lower(), f"{issue['id']} is marked blocked")
        if not issue.get("assignee"):
            verdict.require("unassigned" in line.lower(), f"{issue['id']} is marked unassigned")
        elif line:
            verdict.require(issue["assignee"].lower() in line.lower(), f"{issue['id']} names {issue['assignee']}")
    verdict.require(
        not closed & set(mentioned), f"closed issues are left out (found: {sorted(closed & set(mentioned))})"
    )
    verdict.require(set(mentioned) <= known, f"no invented issue ids (unknown: {sorted(set(mentioned) - known)})")
    totals = TOTALS.search(text)
    blocked = sum(issue.get("status") == "blocked" for issue in active)
    verdict.require(
        bool(totals) and (int(totals.group(1)), int(totals.group(2))) == (len(active), blocked),
        f"totals line says {len(active)} active, {blocked} blocked (found: {totals.group(0) if totals else 'none'})",
    )
