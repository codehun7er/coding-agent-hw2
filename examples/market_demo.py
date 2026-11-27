"""Publish one of the two prepared marketplace versions into a local git repository for the demo.

    python examples/market_demo.py v1   # first version: tracker-report 1.0.0, release-notes 1.0.0
    python examples/market_demo.py v2   # second version: tracker-report 1.1.0 and the new write-unit-tests

agent.toml points its "demo" marketplace at .codeagent/demo-market, so each call is a new marketplace revision.
examples/agent-gate.toml uses --into .codeagent/gate-market for the eval-gated update demo.
"""

import argparse
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKET = ROOT / ".codeagent" / "demo-market"
VERSIONS = {"v1": ROOT / "examples" / "market-v1", "v2": ROOT / "examples" / "market-v2"}
IDENTITY = {
    "GIT_AUTHOR_NAME": "demo",
    "GIT_AUTHOR_EMAIL": "demo@localhost",
    "GIT_COMMITTER_NAME": "demo",
    "GIT_COMMITTER_EMAIL": "demo@localhost",
    "PATH": "/usr/bin:/bin",
}


def git(market: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments], cwd=market, check=True, capture_output=True, text=True, env=IDENTITY
    )
    return completed.stdout.strip()


def publish(version: str, market: Path = MARKET) -> str:
    market.mkdir(parents=True, exist_ok=True)
    if not (market / ".git").exists():
        git(market, "init", "-q")
    for child in market.iterdir():
        if child.name != ".git":
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    shutil.copytree(VERSIONS[version], market, dirs_exist_ok=True)
    git(market, "add", "-A")
    if git(market, "status", "--porcelain"):
        git(market, "commit", "-qm", f"marketplace {version}")
    return git(market, "rev-parse", "HEAD")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("version", choices=sorted(VERSIONS))
    parser.add_argument("--into", type=Path, default=MARKET, help="marketplace repository to publish into")
    arguments = parser.parse_args()
    target = arguments.into if arguments.into.is_absolute() else ROOT / arguments.into
    revision = publish(arguments.version, target)
    print(f"published {arguments.version} at {target} revision {revision}")
