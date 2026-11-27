import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .config import AgentConfig
from .events import EventLog
from .ids import new_id
from .market.library import Library
from .mcp_hub import McpHub
from .model import Model, load_model
from .records import Call, CallStatus, Mode, Run, RunStatus
from .runtime import Interruption, Reporter, Resolution, Runtime
from .sessions import Session, Sessions
from .settings import Settings, load_settings, parse_settings
from .skills import LOAD_SKILL, Catalog, Discovery, Skill, catalog_from_entries, discover
from .store import Store
from .tools import Tool, Toolbox

_SKILL_BLOB = "skill:"


class CatalogState(StrEnum):
    """Whether a run gets the skill catalog: off for the session, withheld by policy, or offered."""

    OFF = "off"
    WITHHELD = "withheld"
    OFFERED = "offered"


@dataclass(frozen=True)
class CatalogChoice:
    state: CatalogState
    catalog: Catalog
    discovery: Discovery | None = None


@dataclass(frozen=True)
class Turn:
    """The outcome of one user message: the run it started and where that run stopped."""

    run: Run
    pending: Call | None = None


class Agent:
    """Builds runtimes for the runs of one session: skill catalog, MCP tools and the session's event journal.

    Skills are discovered anew for every run, so a skill folder added on disk is picked up by the next run
    without touching the loop. The catalog a run starts with is stored with the run and never changes after.
    """

    def __init__(
        self,
        config: AgentConfig,
        store: Store,
        session: Session,
        events: EventLog,
        *,
        model: Model | None = None,
        hub: McpHub | None = None,
        reporter: Reporter | None = None,
        extra_tools: Callable[[], Sequence[Tool]] | None = None,
        skill_overrides: dict[str, Skill] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.session = session
        self.events = events
        self.hub = hub
        self._model = model
        self._reporter = reporter
        self._extra_tools = extra_tools or (lambda: ())
        self._overrides = skill_overrides or {}

    @property
    def sessions(self) -> Sessions:
        return Sessions(self.store, self.config.state)

    def discover(self) -> Discovery:
        Library(self.config.installed_skills).reconcile()
        sources = [(self.config.installed_skills / "active", "market")]
        sources += [(directory, "local") for directory in self.config.skill_dirs]
        return discover(sources, self.config.disabled_skills)

    def last_run(self) -> Run | None:
        run_id = self.sessions.last_run_id(self.session.id)
        return self.store.run(run_id) if run_id else None

    def send(self, text: str) -> Turn:
        """Start a run for the user's message with the session's conversation so far, and drive it to a stop."""
        previous = self.last_run()
        if previous is not None and previous.status in UNSETTLED:
            raise RuntimeError(f"run {previous.id} is {previous.status}; settle it before the next message")
        run_id = new_id("r")
        self.events.emit("user_message", {"text": text}, run_id=run_id)
        self.sessions.set_title(self.session.id, text)
        settings = load_settings(self.config.policy, self.config.workspace)
        choice = self._choose(settings)
        self._journal_choice(choice, run_id)
        tools, withheld = self._extensions(settings, choice.catalog)
        if withheld:
            self.events.emit("mcp_tools_withheld", {"tools": withheld}, run_id=run_id)
        runtime = self._build(settings, tools, withheld)
        runtime.start(
            text,
            run_id=run_id,
            mode=self.session.mode,
            plan_first=False,
            session_id=self.session.id,
            history=self._history(previous),
            prompt_sections=[choice.catalog.prompt()],
            skills=[skill.entry() for skill in choice.catalog.skills],
        )
        return self._turn(runtime.advance(run_id))

    def decide(self, run_id: str, *, approve: bool, reason: str = "") -> Turn:
        return self._turn(self.runtime_for(run_id).decide_action(run_id, approve=approve, reason=reason))

    def interruption(self, run_id: str) -> Interruption:
        return self.runtime_for(run_id).interruption(run_id)

    def resolve(self, run_id: str, resolution: Resolution, *, adopt: bool | None = None) -> Turn:
        return self._turn(self.runtime_for(run_id).resolve(run_id, resolution, adopt=adopt))

    def resume(self, run_id: str) -> Turn:
        return self._turn(self.runtime_for(run_id).resume(run_id))

    def abort(self, run_id: str, reason: str) -> Turn:
        return self._turn(self.runtime_for(run_id).abort(run_id, reason))

    def runtime_for(self, run_id: str) -> Runtime:
        """Rebuild the runtime of a stored run: its own policy text and its pinned skill catalog."""
        run = self.store.run(run_id)
        settings = parse_settings(run.policy_text, run.policy_path, run.workspace)
        bodies = {entry["digest"]: self.store.blob(_SKILL_BLOB + entry["digest"]).decode() for entry in run.skills}
        tools, withheld = self._extensions(settings, catalog_from_entries(run.skills, bodies))
        return self._build(settings, tools, withheld, model=self._model or load_model(run.model))

    def pending(self, run_id: str) -> Call | None:
        calls = self.store.calls_with_status(run_id, CallStatus.AWAITING_APPROVAL)
        return calls[0] if calls else None

    def offered_tools(self) -> list[str]:
        """Names of the tools a new run of this session would offer the model, without starting one."""
        settings = load_settings(self.config.policy, self.config.workspace)
        tools, _ = self._extensions(settings, self._choose(settings).catalog)
        effects = settings.policy.allowed_effects(planning=False)
        return [spec["function"]["name"] for spec in Toolbox(settings, tools).specs(effects)]

    def _turn(self, run: Run) -> Turn:
        return Turn(run, self.pending(run.id) if run.status is RunStatus.AWAITING_APPROVAL else None)

    def _choose(self, settings: Settings) -> CatalogChoice:
        if not self.session.skills_enabled:
            return CatalogChoice(CatalogState.OFF, Catalog())
        discovery = self.discover()
        found = {skill.name for skill in discovery.skills}
        skills = tuple(self._overrides.get(skill.name, skill) for skill in discovery.skills)
        skills += tuple(skill for name, skill in self._overrides.items() if name not in found)
        if skills and settings.policy.tool_effect(LOAD_SKILL) is None:
            return CatalogChoice(CatalogState.WITHHELD, Catalog(), discovery)
        return CatalogChoice(CatalogState.OFFERED, Catalog(skills), discovery)

    def _journal_choice(self, choice: CatalogChoice, run_id: str) -> None:
        if choice.discovery is None:
            return
        skills = choice.catalog.skills or choice.discovery.skills
        self.events.emit(
            "skills_discovered",
            {
                "count": len(skills),
                "skills": [{"name": s.name, "version": s.version, "source": s.source} for s in skills],
                "disabled": list(choice.discovery.disabled),
            },
            run_id=run_id,
        )
        for problem in choice.discovery.problems:
            self.events.emit("skill_invalid", {"path": str(problem.path), "error": problem.message}, run_id=run_id)
        for copy in choice.discovery.shadowed:
            self.events.emit("skill_shadowed", {"path": str(copy.path), "reason": copy.message}, run_id=run_id)
        if choice.state is CatalogState.WITHHELD:
            self.events.emit(
                "skill_warning", {"error": f"policy does not grant {LOAD_SKILL}; skills are not offered"}, run_id=run_id
            )
        for skill in choice.catalog.skills:
            self.store.put_blob(_SKILL_BLOB + skill.digest, skill.body.encode())

    def _history(self, previous: Run | None) -> list[dict[str, Any]]:
        if previous is None:
            return []
        return [message for message in self.store.messages(previous.id) if message["role"] != "system"]

    def _extensions(self, settings: Settings, catalog: Catalog) -> tuple[list[Tool], dict[str, str]]:
        tools: list[Tool] = [catalog.tool()] if catalog.skills else []
        withheld: dict[str, str] = {}
        if self.hub is not None:
            remote, withheld = self.hub.runtime_tools(settings.policy)
            tools += remote
        tools += list(self._extra_tools())
        return tools, withheld

    def _build(
        self, settings: Settings, tools: list[Tool], withheld: dict[str, str], *, model: Model | None = None
    ) -> Runtime:
        return Runtime(
            self.store,
            settings,
            model or self._model or load_model(f"openai:{model_name(self.config)}"),
            reporter=self._reporter,
            extensions=tools,
            events=self.events,
            withheld=withheld,
        )


def model_name(config: AgentConfig) -> str:
    return os.environ.get("OPENAI_MODEL") or config.model


UNSETTLED = {
    RunStatus.RUNNING,
    RunStatus.AWAITING_APPROVAL,
    RunStatus.AWAITING_PLAN,
    RunStatus.UNCERTAIN,
    RunStatus.BLOCKED,
}


def open_session(
    config: AgentConfig,
    store: Store,
    *,
    session_id: str | None = None,
    mode: Mode | None = None,
    skills_enabled: bool | None = None,
) -> Session:
    sessions = Sessions(store, config.state)
    if session_id is not None:
        return sessions.get(session_id)
    enabled = config.skills_enabled if skills_enabled is None else skills_enabled
    return sessions.create(mode=mode or config.mode, skills_enabled=enabled)
