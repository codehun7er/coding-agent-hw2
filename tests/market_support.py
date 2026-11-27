import shutil
import subprocess
from pathlib import Path

from codeagent.config import AgentConfig, MarketSource

from .support import ROOT

V1 = ROOT / "examples" / "market-v1"


V2 = ROOT / "examples" / "market-v2"


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def __call__(self, kind: str, data: dict) -> None:
        self.events.append((kind, data))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.events]

    def of(self, kind: str) -> list[dict]:
        return [data for event, data in self.events if event == kind]


def git(*arguments: str, cwd: Path) -> None:
    subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "PATH": "/usr/bin:/bin",
        },
    )


def publish(market: Path, version: Path) -> None:
    """Replace the market repository content with one prepared version and commit it."""
    for child in market.iterdir():
        if child.name != ".git":
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    shutil.copytree(version, market, dirs_exist_ok=True)
    git("add", "-A", cwd=market)
    git("commit", "-qm", version.name, cwd=market)


def make_market(tmp_path: Path, *, auto_update: bool = True, gate: str = "none", check: bool = True):
    repository = tmp_path / "market"
    repository.mkdir()
    git("init", "-q", cwd=repository)
    publish(repository, V1)
    source = MarketSource("demo", str(repository), check=check, auto_update=auto_update, gate=gate)
    config = AgentConfig(
        path=tmp_path / "agent.toml",
        root=tmp_path,
        workspace=tmp_path,
        policy=tmp_path / "p.toml",
        state=tmp_path / "state",
        markets=(source,),
    )
    return config, repository
