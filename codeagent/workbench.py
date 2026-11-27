from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .agent import Agent, open_session
from .config import AgentConfig, load_config, load_environment
from .events import EventLog, Subscriber
from .market.scheduler import Scheduler
from .market.tools import market_tools
from .market.updater import Market
from .mcp_hub import McpHub
from .model import Model
from .policy import ConfigError
from .records import Mode
from .runtime import Reporter
from .sessions import Session, Sessions
from .store import Store
from .tools import Tool


class Workbench:
    """Services one process shares across sessions: the agent config, the run store and the MCP hub.

    MCP servers start once per process. Their connection events are copied into every session journal that
    is open, and a session opened later gets the current server states as its first events.
    """

    def __init__(self, config: AgentConfig, *, mcp: bool = True, model: Model | None = None) -> None:
        if config.state.resolve().is_relative_to(config.workspace.resolve()):
            raise ConfigError("the state directory must live outside the workspace")
        self.config = config
        self.store = Store(config.state / "runs.db")
        self.model = model
        self.market: Market | None = None
        self.scheduler: Scheduler | None = None
        self._journals: list[EventLog] = []
        self.hub = McpHub(config.state / "mcp-logs", notify=self.relay) if mcp else None
        if self.hub is not None:
            self.hub.start(config.servers)

    def attach_market(self, market: Market) -> None:
        """Offer the market's tools to new runs and check its sources at start and on their intervals."""
        self.market = market
        self.scheduler = Scheduler(market).start()

    def detach_market(self) -> None:
        """Stop the market's checks and stop offering its tools, for example before the config changes."""
        if self.scheduler is not None:
            self.scheduler.stop()
        if self.market is not None:
            self.market.stop()
        self.market = None
        self.scheduler = None

    def extra_tools(self) -> list[Tool]:
        return market_tools(self.market) if self.market is not None else []

    @classmethod
    def open(cls, path: Path, **options: Any) -> "Workbench":
        load_environment(path)
        return cls(load_config(path), **options)

    @property
    def sessions(self) -> Sessions:
        return Sessions(self.store, self.config.state)

    def session(
        self, session_id: str | None = None, *, mode: Mode | None = None, skills_enabled: bool | None = None
    ) -> Session:
        return open_session(self.config, self.store, session_id=session_id, mode=mode, skills_enabled=skills_enabled)

    def agent(
        self,
        session: Session,
        *,
        subscribers: Sequence[Subscriber] = (),
        reporter: Reporter | None = None,
        skill_overrides: dict[str, Any] | None = None,
    ) -> Agent:
        events = EventLog(session.events_path, session.id)
        for subscriber in subscribers:
            events.subscribe(subscriber)
        self._journals.append(events)
        events.emit("session_opened", {"mode": session.mode.value, "skills_enabled": session.skills_enabled})
        for status in self.hub.statuses() if self.hub else ():
            events.emit(
                "mcp_status",
                {
                    "server": status.name,
                    "state": status.state.value,
                    "error": status.error,
                    "transport": status.transport,
                    "tools": [tool.name for tool in status.tools],
                },
            )
        return Agent(
            self.config,
            self.store,
            session,
            events,
            model=self.model,
            hub=self.hub,
            reporter=reporter,
            extra_tools=self.extra_tools,
            skill_overrides=skill_overrides,
        )

    def release(self, agent: Agent) -> None:
        if agent.events in self._journals:
            self._journals.remove(agent.events)

    def close(self) -> None:
        if self.scheduler is not None:
            self.scheduler.stop()
        if self.hub is not None:
            self.hub.close()
        self.store.close()

    def relay(self, kind: str, data: dict[str, Any]) -> None:
        """Copy an event that belongs to no session, such as an MCP or market event, into every open journal."""
        for journal in list(self._journals):
            journal.emit(kind, data)
