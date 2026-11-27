import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from .policy import ConfigError
from .records import Mode
from .settings import check_server_name

_PYTHON = "{python}"
_SOURCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class GateMode(StrEnum):
    """How an automatic update of a marketplace skill is applied: at once, or only after the eval gate accepts it."""

    NONE = "none"
    EVAL = "eval"


def resolve_command(command: str) -> str:
    """Replace the `{python}` placeholder with the interpreter running the agent."""
    return sys.executable if command == _PYTHON else command


@dataclass(frozen=True)
class ServerConfig:
    """How to reach one MCP server. A stdio server starts with only PATH and the variables listed in `env`."""

    name: str
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    cwd: Path | None = None
    url: str = ""
    timeout_seconds: float = 15.0
    startup_seconds: float = 30.0
    enabled: bool = True

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"

    def describe(self) -> str:
        return self.url or " ".join((self.command, *self.args))


@dataclass(frozen=True)
class MarketSource:
    """One skill marketplace: a directory or git repository holding a marketplace.json catalog."""

    name: str
    location: str
    check: bool = True
    auto_update: bool = False
    gate: GateMode = GateMode.NONE
    interval_minutes: float = 60.0


@dataclass(frozen=True)
class AgentConfig:
    """Agent settings from agent.toml; relative paths resolve against the file's directory.

    Permissions do not live here: what any tool may do is decided only by the policy file.
    """

    path: Path
    root: Path
    workspace: Path
    policy: Path
    state: Path
    mode: Mode = Mode.SAFE
    model: str = ""
    skills_enabled: bool = True
    skill_dirs: tuple[Path, ...] = ()
    disabled_skills: tuple[str, ...] = ()
    servers: tuple[ServerConfig, ...] = ()
    markets: tuple[MarketSource, ...] = ()
    gate_max_token_increase: float = 0.25
    gate_suite: Path = Path("evals/suite.toml")

    @property
    def installed_skills(self) -> Path:
        return self.state / "skills"


def load_environment(config_path: Path) -> None:
    """Load `.env` next to the agent config, then `.env` in the working directory; set variables win."""
    for directory in dict.fromkeys((config_path.resolve().parent, Path.cwd().resolve())):
        load_dotenv(directory / ".env")


def load_dotenv(path: Path) -> None:
    """Read KEY=VALUE lines into the environment without overriding variables that are already set."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def load_config(path: Path) -> AgentConfig:
    path = path.resolve()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read agent config {path}: {error.strerror or error}") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"cannot parse agent config {path}: {error}") from None
    return parse_config(data, path)


def parse_config(data: dict[str, Any], path: Path) -> AgentConfig:
    root = path.parent
    agent = _table(data, "agent")
    skills = _table(data, "skills")
    market = _table(data, "market")
    mode = agent.get("mode", Mode.SAFE.value)
    if mode not in {item.value for item in Mode}:
        raise ConfigError(f"agent.mode must be one of: {', '.join(item.value for item in Mode)}")
    return AgentConfig(
        path=path,
        root=root,
        workspace=_path(root, agent.get("workspace", "workspace")),
        policy=_path(root, agent.get("policy", "policy.toml")),
        state=_path(root, agent.get("state", ".codeagent")),
        mode=Mode(mode),
        model=str(_table(data, "model").get("name", "")),
        skills_enabled=bool(skills.get("enabled", True)),
        skill_dirs=tuple(_path(root, item) for item in _strings(skills, "skills.dirs", ["skills"])),
        disabled_skills=tuple(_strings(skills, "skills.disabled", [])),
        servers=tuple(_server(name, table, root) for name, table in _table(_table(data, "mcp"), "servers").items()),
        markets=tuple(_market(table) for table in market.get("sources", [])),
        gate_max_token_increase=float(market.get("gate_max_token_increase", 0.25)),
        gate_suite=_path(root, market.get("gate_suite", "evals/suite.toml")),
    )


def _server(name: str, table: Any, root: Path) -> ServerConfig:
    check_server_name(name)
    if not isinstance(table, dict):
        raise ConfigError(f"mcp.servers.{name} must be a table")
    command = str(table.get("command", ""))
    url = str(table.get("url", ""))
    if bool(command) == bool(url):
        raise ConfigError(f"mcp.servers.{name} needs exactly one of command or url")
    env = table.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(value, str) for value in env.values()):
        raise ConfigError(f"mcp.servers.{name}.env must map names to strings")
    timeout = table.get("timeout_seconds", 15)
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0:
        raise ConfigError(f"mcp.servers.{name}.timeout_seconds must be a positive number")
    return ServerConfig(
        name=name,
        command=resolve_command(command),
        args=tuple(_strings(table, f"mcp.servers.{name}.args", [])),
        env={key: _expand(value, root) for key, value in env.items()},
        cwd=_path(root, table["cwd"]) if "cwd" in table else root,
        url=url,
        timeout_seconds=float(timeout),
        startup_seconds=float(table.get("startup_seconds", 30)),
        enabled=bool(table.get("enabled", True)),
    )


def _market(table: Any) -> MarketSource:
    if not isinstance(table, dict) or "name" not in table or "location" not in table:
        raise ConfigError("each market.sources entry needs a name and a location")
    if not _SOURCE_NAME.fullmatch(str(table["name"])):
        raise ConfigError(
            f"market source name {table['name']!r} must be letters, digits, '-' or '_' (it names a folder)"
        )
    gate = table.get("gate", GateMode.NONE.value)
    if gate not in {mode.value for mode in GateMode}:
        raise ConfigError("market.sources.gate must be 'none' or 'eval'")
    if gate == GateMode.EVAL and not table.get("auto_update", False):
        raise ConfigError(f"market source {table['name']}: gate = 'eval' needs auto_update = true")
    return MarketSource(
        name=str(table["name"]),
        location=str(table["location"]),
        check=bool(table.get("check", True)),
        auto_update=bool(table.get("auto_update", False)),
        gate=GateMode(gate),
        interval_minutes=float(table.get("interval_minutes", 60)),
    )


def _expand(value: str, root: Path) -> str:
    return str(root / value.removeprefix("./")) if value.startswith("./") else value


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{key} must be a table")
    return value


def _strings(table: dict[str, Any], label: str, default: list[str]) -> list[str]:
    value = table.get(label.rpartition(".")[2], default)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{label} must be a list of strings")
    return value


def _path(root: Path, raw: str) -> Path:
    path = Path(raw)
    return (path if path.is_absolute() else root / path).resolve()
