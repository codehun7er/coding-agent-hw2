import shutil
import sys
from pathlib import Path
from typing import Any

from codeagent.config import load_config
from codeagent.workbench import Workbench

from .support import ROOT, RecordingModel, policy_text

TRACKER_POLICY = """
[tools]
read = ["load_skill"]

[mcp.tracker]
read = ["list_issues", "get_issue"]
write = ["update_issue_status"]
"""


def make_bench(
    root: Path,
    steps: list[dict[str, Any]],
    *,
    mcp: bool = False,
    tracker_env: dict[str, str] | None = None,
    timeout: float = 10,
    extra_policy: str = TRACKER_POLICY,
    skills: bool = True,
) -> tuple[Workbench, RecordingModel]:
    """A temporary project with the repository's skills and tracker server, driven by scripted model replies."""
    shutil.copytree(ROOT / "workspace", root / "workspace", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "skills", root / "skills")
    shutil.copy(ROOT / "data" / "tracker.json", root / "tracker.json")
    (root / "policy.toml").write_text(policy_text() + "\n" + extra_policy, encoding="utf-8")
    env = {"TRACKER_DATA": str(root / "tracker.json"), **(tracker_env or {})}
    env_text = ", ".join(f'{key} = "{value}"' for key, value in env.items())
    (root / "agent.toml").write_text(
        "\n".join(
            [
                "[agent]",
                'mode = "auto"',
                "[skills]",
                f"enabled = {'true' if skills else 'false'}",
                "[mcp.servers.tracker]",
                f'command = "{sys.executable}"',
                f'args = ["{ROOT / "mcp_servers" / "tracker" / "server.py"}"]',
                f"env = {{ {env_text} }}",
                f"timeout_seconds = {timeout}",
            ]
        ),
        encoding="utf-8",
    )
    model = RecordingModel(steps)
    return Workbench(load_config(root / "agent.toml"), mcp=mcp, model=model), model
