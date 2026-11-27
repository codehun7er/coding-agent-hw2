from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..config import AgentConfig
from ..market.service import build_market
from ..market.updater import Market
from ..policy import ConfigError
from ..records import Mode
from .agent_toml import ensure_table, masked_env, merged_env, settings_view, table_of
from .context import Ui, UiContext
from .eval_jobs import skill_versions
from .host import Activity
from .market_views import market_view, skills_view, updates_view
from .stream import masked

router = APIRouter(prefix="/api")

_APPLY_SECONDS = 120


class GeneralSettings(BaseModel):
    mode: Mode | None = None
    model: str | None = None
    skills_enabled: bool | None = None
    skill_dirs: list[str] | None = None
    gate_suite: str | None = None
    gate_max_token_increase: float | None = Field(default=None, ge=0)


class Toggle(BaseModel):
    enabled: bool


class SourceSettings(BaseModel):
    check: bool | None = None
    auto_update: bool | None = None
    gate: Literal["none", "eval"] | None = None
    interval_minutes: float | None = Field(default=None, gt=0)


class NewSource(BaseModel):
    name: str = Field(min_length=1)
    location: str = Field(min_length=1)
    check: bool = True
    auto_update: bool = False
    gate: Literal["none", "eval"] = "none"
    interval_minutes: float = Field(default=60, gt=0)


class InstallRequest(BaseModel):
    name: str = Field(min_length=1)
    source: str | None = None


class CompareRequest(BaseModel):
    name: str = Field(min_length=1)
    old_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    new_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class NewServer(BaseModel):
    name: str = Field(min_length=1)
    command: str = Field(min_length=1)
    args: list[str] = []
    env: dict[str, str] = {}
    timeout_seconds: float = Field(default=15, gt=0)
    enabled: bool = True


@router.get("/settings")
def settings(context: Ui) -> dict[str, Any]:
    return masked(settings_view(context.toml.read(), context.config))


@router.put("/settings")
def save_settings(body: GeneralSettings, context: Ui) -> dict[str, Any]:
    def edit(data: dict[str, Any]) -> None:
        if body.mode is not None:
            ensure_table(data, "agent")["mode"] = body.mode.value
        if body.model is not None:
            ensure_table(data, "model")["name"] = body.model
        if body.skills_enabled is not None:
            ensure_table(data, "skills")["enabled"] = body.skills_enabled
        if body.skill_dirs is not None:
            ensure_table(data, "skills")["dirs"] = body.skill_dirs
        if body.gate_suite is not None:
            ensure_table(data, "market")["gate_suite"] = body.gate_suite
        if body.gate_max_token_increase is not None:
            ensure_table(data, "market")["gate_max_token_increase"] = body.gate_max_token_increase

    return _save(context, edit)


@router.get("/skills")
def skills(context: Ui) -> dict[str, Any]:
    return skills_view(context.config)


@router.post("/skills/{name}/enabled")
def toggle_skill(name: str, body: Toggle, context: Ui) -> dict[str, Any]:
    def edit(data: dict[str, Any]) -> None:
        table = ensure_table(data, "skills")
        disabled = [item for item in table.get("disabled", []) if item != name]
        table["disabled"] = disabled if body.enabled else [*disabled, name]

    return _save(context, edit)


@router.get("/skills/{name}/versions")
def versions(name: str, context: Ui) -> list[dict[str, Any]]:
    return skill_versions(context.config, name)


@router.post("/skills/{name}/rollback")
def rollback(name: str, context: Ui) -> dict[str, Any]:
    restored = (context.host.market or build_market(context.config)).rollback(name)
    return {"name": restored.name, "version": restored.version, "sha256": restored.sha256}


@router.get("/market")
def market(context: Ui) -> dict[str, Any]:
    return masked(market_view(context.config))


@router.put("/market/sources/{name}")
def save_source(name: str, body: SourceSettings, context: Ui) -> dict[str, Any]:
    def edit(data: dict[str, Any]) -> None:
        source = next((item for item in table_of(data, "market").get("sources", []) if item.get("name") == name), None)
        if source is None:
            raise LookupError(f"no marketplace named {name}")
        source.update(body.model_dump(exclude_none=True))

    return _save(context, edit)


@router.post("/market/sources", status_code=201)
def add_source(body: NewSource, context: Ui) -> dict[str, Any]:
    def edit(data: dict[str, Any]) -> None:
        sources = ensure_table(data, "market").setdefault("sources", [])
        if any(item.get("name") == body.name for item in sources):
            raise ConfigError(f"a marketplace named {body.name} already exists")
        sources.append(body.model_dump())

    return _save(context, edit)


@router.post("/market/check")
def check(context: Ui) -> dict[str, Any]:
    return masked({"results": context.host.check_markets()})


@router.get("/market/search")
def search(context: Ui, q: str = "") -> list[dict[str, Any]]:
    return _market(context).search(q)


@router.post("/market/install")
def install(body: InstallRequest, context: Ui) -> dict[str, Any]:
    record = _market(context).install(body.name, body.source)
    return {"name": record.name, "version": record.version, "source": record.source, "sha256": record.sha256}


@router.get("/market/updates")
def updates(context: Ui) -> dict[str, Any]:
    return masked(updates_view(context.config))


@router.post("/market/compare", status_code=202)
def compare(body: CompareRequest, context: Ui) -> dict[str, Any]:
    return context.evals.start_gate(context.config, body.name, body.old_sha256, body.new_sha256).to_dict()


@router.get("/mcp")
def mcp(context: Ui) -> dict[str, Any]:
    return masked(_servers(context))


@router.post("/mcp/servers", status_code=201)
def add_server(body: NewServer, context: Ui) -> dict[str, Any]:
    def edit(data: dict[str, Any]) -> None:
        servers = ensure_table(data, "mcp", "servers")
        if body.name in servers:
            raise ConfigError(f"an MCP server named {body.name} already exists")
        servers[body.name] = {
            "command": body.command,
            "args": body.args,
            "env": body.env,
            "timeout_seconds": body.timeout_seconds,
            "enabled": body.enabled,
        }

    return _save(context, edit, view=_servers)


@router.put("/mcp/servers/{name}")
def edit_server(name: str, body: NewServer, context: Ui) -> dict[str, Any]:
    def edit(data: dict[str, Any]) -> None:
        servers = ensure_table(data, "mcp", "servers")
        if name not in servers:
            raise LookupError(f"no MCP server named {name}")
        if body.name != name and body.name in servers:
            raise ConfigError(f"an MCP server named {body.name} already exists")
        existing = servers.pop(name)
        servers[body.name] = {
            **existing,
            "command": body.command,
            "args": body.args,
            "env": merged_env(body.env, existing.get("env", {})),
            "timeout_seconds": body.timeout_seconds,
            "enabled": body.enabled,
        }

    return _save(context, edit, view=_servers)


@router.post("/mcp/servers/{name}/enabled")
def toggle_server(name: str, body: Toggle, context: Ui) -> dict[str, Any]:
    def edit(data: dict[str, Any]) -> None:
        servers = ensure_table(data, "mcp", "servers")
        if name not in servers:
            raise LookupError(f"no MCP server named {name}")
        servers[name]["enabled"] = body.enabled

    return _save(context, edit, view=_servers)


@router.post("/mcp/servers/{name}/reconnect")
def reconnect(name: str, context: Ui) -> dict[str, Any]:
    future = context.host.reconnect(name)
    applied = _settle(context, future)
    return masked({"applied": applied, **_servers(context)})


def _save(context: UiContext, edit: Any, view: Any = None) -> dict[str, Any]:
    """Write agent.toml and apply it on the worker in the same order as other saves, now or after the running action."""
    config, applying = context.host.reconfigure(lambda: context.toml.update(edit))
    applied = _settle(context, applying)
    body = view(context) if view else {"settings": settings_view(context.toml.read(), config)}
    return masked({"saved": True, "applied": applied, **body})


def _settle(context: UiContext, future: Any) -> str:
    if context.host.status.activity is Activity.WORKING:
        return "queued"
    future.result(timeout=_APPLY_SECONDS)
    return "now"


def _market(context: UiContext) -> Market:
    current = context.host.market
    if current is not None:
        return current
    config: AgentConfig = context.config
    if not config.markets:
        raise ConfigError("no marketplace is configured; add one under Skills & Market")
    return build_market(config)


def _servers(context: UiContext) -> dict[str, Any]:
    statuses = {status.name: status for status in context.host.hub_statuses()}
    servers = []
    for server in context.config.servers:
        status = statuses.get(server.name)
        if not context.host.mcp_running:
            state = "mcp_off"
        elif not server.enabled:
            state = "disabled"
        else:
            state = status.state.value if status else "stopped"
        servers.append(
            {
                "name": server.name,
                "transport": server.transport,
                "command": server.command or server.url,
                "args": list(server.args),
                "env": masked_env(server.env),
                "timeout_seconds": server.timeout_seconds,
                "enabled": server.enabled,
                "state": state,
                "error": status.error if status else "",
                "tools": [
                    {"name": tool.name, "description": tool.description, "read_only": tool.read_only}
                    for tool in (status.tools if status else ())
                ],
            }
        )
    return {"mcp_running": context.host.mcp_running, "servers": servers}
