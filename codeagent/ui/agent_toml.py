import copy
import os
import re
import tempfile
import threading
import tomllib
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import tomli_w

from ..config import AgentConfig, load_config
from ..policy import ConfigError

MASK = "***"
_SECRET_KEY = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)$", re.IGNORECASE)
_SECRET_VALUE = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}|\bBearer\s+\S{8,}|\bgh[pousr]_[A-Za-z0-9]{20,}")
_MIN_SECRET_LENGTH = 8

Edit = Callable[[dict[str, Any]], None]


class SecretRefused(ConfigError):
    """A value that looks like a credential was about to be written to agent.toml."""


class AgentToml:
    """Reads and rewrites agent.toml. Every write is validated by loading the new file before it replaces the old.

    Comments in the file are not preserved: the file is rewritten from its parsed content.
    """

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self._lock = threading.Lock()

    def read(self) -> dict[str, Any]:
        try:
            return tomllib.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise ConfigError(f"cannot read {self.path}: {error}") from None

    def update(self, edit: Edit) -> AgentConfig:
        with self._lock:
            before = self.read()
            data = copy.deepcopy(before)
            edit(data)
            refuse_secrets(data, before)
            handle, temporary = tempfile.mkstemp(prefix=".agent-", suffix=".toml", dir=self.path.parent)
            try:
                with os.fdopen(handle, "wb") as stream:
                    tomli_w.dump(data, stream)
                load_config(Path(temporary))
                os.replace(temporary, self.path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
            return load_config(self.path)


def secret_key(name: str) -> bool:
    return bool(_SECRET_KEY.search(name))


def refuse_secrets(data: dict[str, Any], before: dict[str, Any]) -> None:
    """Refuse credentials an edit adds: credential-shaped values, live secret values and secret env entries.

    Values the file already held are left alone, so a hand-written file does not block every later edit.
    """
    known = _secret_environment()
    existing = {value for _, value in _strings(before, ())}
    for path, value in _strings(data, ()):
        if value in existing:
            continue
        if _SECRET_VALUE.search(value) or any(secret in value for secret in known):
            raise SecretRefused(f"{'.'.join(path)} looks like a credential; keep secrets in .env, not agent.toml")
    for name, table in table_of(data, "mcp", "servers").items():
        previous = table_of(before, "mcp", "servers", name, "env")
        for key, value in table_of(table, "env").items():
            if secret_key(key) and value and previous.get(key) != value:
                raise SecretRefused(
                    f"mcp.servers.{name}.env.{key} would store a credential in agent.toml; keep secrets in .env"
                )


def masked_env(env: dict[str, str]) -> dict[str, str]:
    return {key: MASK if secret_key(key) else value for key, value in env.items()}


def merged_env(submitted: dict[str, str], existing: dict[str, str]) -> dict[str, str]:
    """Submitted env with each masked value replaced by the value already in the file."""
    return {key: existing.get(key, "") if value == MASK else value for key, value in submitted.items()}


def table_of(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    current: Any = data
    for key in keys:
        current = current.get(key, {}) if isinstance(current, dict) else {}
    return current if isinstance(current, dict) else {}


def ensure_table(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    current = data
    for key in keys:
        current = current.setdefault(key, {})
        if not isinstance(current, dict):
            raise ConfigError(f"{'.'.join(keys)} must be a table")
    return current


def settings_view(data: dict[str, Any], config: AgentConfig) -> dict[str, Any]:
    """What the settings form shows: the file's values with credential-like env values masked."""
    agent = table_of(data, "agent")
    skills = table_of(data, "skills")
    market = table_of(data, "market")
    servers = table_of(data, "mcp", "servers")
    return {
        "path": str(config.path),
        "agent": {
            "mode": agent.get("mode", config.mode.value),
            "workspace": agent.get("workspace", "workspace"),
            "policy": agent.get("policy", "policy.toml"),
            "state": agent.get("state", ".codeagent"),
        },
        "model": {"name": table_of(data, "model").get("name", config.model)},
        "skills": {
            "enabled": skills.get("enabled", True),
            "dirs": skills.get("dirs", ["skills"]),
            "disabled": skills.get("disabled", []),
        },
        "market": {
            "gate_suite": market.get("gate_suite", "evals/suite.toml"),
            "gate_max_token_increase": market.get("gate_max_token_increase", 0.25),
            "sources": [dict(source) for source in market.get("sources", [])],
        },
        "mcp": {name: {**table, "env": masked_env(table.get("env", {}))} for name, table in servers.items()},
        "secrets": {"openai_api_key_set": bool(os.environ.get("OPENAI_API_KEY"))},
    }


def _secret_environment() -> list[str]:
    return [value for name, value in os.environ.items() if secret_key(name) and len(value) >= _MIN_SECRET_LENGTH]


def _strings(value: Any, path: tuple[str, ...]) -> Iterable[tuple[tuple[str, ...], str]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, (*path, str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, (*path, str(index)))
    elif isinstance(value, str):
        yield path, value
