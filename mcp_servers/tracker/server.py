"""A small issue tracker served over MCP stdio.

The server reads and writes only the JSON file named by TRACKER_DATA. TRACKER_FAULT simulates outages:
`error` makes every tool fail, `timeout` makes every tool hang, `crash` stops the process before it serves.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

STATUSES = ("open", "in_progress", "blocked", "closed")
ACTIVE = ("open", "in_progress", "blocked")

server = MCPServer("tracker")


class TrackerError(ToolError):
    pass


def _data_path() -> Path:
    raw = os.environ.get("TRACKER_DATA")
    if not raw:
        raise TrackerError("TRACKER_DATA is not set")
    path = Path(raw)
    if not path.is_file():
        raise TrackerError(f"tracker data file not found: {path.name}")
    return path


def _fault() -> None:
    fault = os.environ.get("TRACKER_FAULT", "")
    if fault == "error":
        raise TrackerError("tracker backend is unavailable (HTTP 503)")
    if fault == "timeout":
        time.sleep(float(os.environ.get("TRACKER_HANG_SECONDS", "120")))


def _load() -> list[dict[str, Any]]:
    _fault()
    return json.loads(_data_path().read_text(encoding="utf-8"))["issues"]


def _save(issues: list[dict[str, Any]]) -> None:
    path = _data_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["issues"] = issues
    staging = path.with_suffix(".partial")
    staging.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    staging.replace(path)


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_issues(status: Literal["active", "closed", "all"] = "active") -> str:
    """List tracker issues as JSON. `active` returns every issue that is not closed: open, in_progress or blocked."""
    issues = _load()
    if status == "active":
        issues = [issue for issue in issues if issue.get("status") in ACTIVE]
    elif status == "closed":
        issues = [issue for issue in issues if issue.get("status") == "closed"]
    return json.dumps({"count": len(issues), "issues": issues}, ensure_ascii=False)


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def get_issue(issue_id: str) -> str:
    """Return one issue with all its fields as JSON."""
    for issue in _load():
        if issue.get("id") == issue_id:
            return json.dumps(issue, ensure_ascii=False)
    raise TrackerError(f"no issue with id {issue_id}")


@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
def update_issue_status(issue_id: str, status: Literal["open", "in_progress", "blocked", "closed"]) -> str:
    """Change the status of one issue and return the updated issue as JSON."""
    issues = _load()
    for issue in issues:
        if issue.get("id") == issue_id:
            issue["status"] = status
            _save(issues)
            return json.dumps(issue, ensure_ascii=False)
    raise TrackerError(f"no issue with id {issue_id}")


if __name__ == "__main__":
    if os.environ.get("TRACKER_FAULT") == "crash":
        print("tracker: simulated crash on start", file=sys.stderr)
        sys.exit(3)
    server.run("stdio")
