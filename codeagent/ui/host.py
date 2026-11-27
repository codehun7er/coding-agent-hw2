import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar

from ..agent import Agent, Turn
from ..config import AgentConfig, load_config
from ..market.service import build_market
from ..market.updater import Market
from ..mcp_hub import ServerStatus
from ..policy import ConfigError
from ..records import Call, RunStatus
from ..runtime import Interruption, Resolution
from ..workbench import Workbench
from .stream import Broadcaster

OpenBench = Callable[[Path], Workbench]
Result = TypeVar("Result")

_CLOSE_SECONDS = 30


class Activity(StrEnum):
    """What the worker thread is doing: a dialog action holds it until its run stops."""

    STARTING = "starting"
    IDLE = "idle"
    WORKING = "working"
    CLOSED = "closed"


class Action(StrEnum):
    SEND = "send"
    DECIDE = "decide"
    RESOLVE = "resolve"
    RESUME = "resume"
    ABORT = "abort"


@dataclass(frozen=True)
class Status:
    activity: Activity
    session_id: str | None = None
    action: Action | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "activity": self.activity.value,
            "session_id": self.session_id,
            "action": self.action.value if self.action else None,
        }


class Busy(RuntimeError):
    """The worker is driving a run; dialog actions wait until it stops."""


def opener(*, mcp: bool = True) -> OpenBench:
    return lambda path: Workbench.open(path, mcp=mcp)


class Host:
    """Owns the Workbench and makes every call on it from one worker thread, as the store's connection requires.

    Dialog actions (send, approve, resolve, resume, abort) take the worker until their run stops and report the
    outcome over the stream; quick calls queue behind them. Configuration changes are applied on the worker too,
    so a run never sees half of a change.
    """

    def __init__(self, config_path: Path, open_bench: OpenBench, broadcaster: Broadcaster) -> None:
        self.config_path = config_path.resolve()
        self.config: AgentConfig = load_config(self.config_path)
        self._open_bench = open_bench
        self._broadcaster = broadcaster
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="codeagent-ui-worker")
        self._lock = threading.Lock()
        self._reconfigure_lock = threading.Lock()
        self._status = Status(Activity.STARTING)
        self._bench: Workbench | None = None
        self._agents: dict[str, Agent] = {}

    @property
    def status(self) -> Status:
        return self._status

    @property
    def market(self) -> Market | None:
        return self._bench.market if self._bench is not None else None

    @property
    def mcp_running(self) -> bool:
        return self._bench is not None and self._bench.hub is not None

    def start(self) -> None:
        self._executor.submit(self._open).result()
        self._set(Status(Activity.IDLE))

    def close(self) -> None:
        if self._status.activity is Activity.CLOSED:
            return
        future = self._executor.submit(self._close)
        try:
            future.result(timeout=_CLOSE_SECONDS)
        finally:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._set(Status(Activity.CLOSED))

    def call(self, work: Callable[[], Result], timeout: float = 60) -> Result:
        """Run a quick piece of work on the worker and wait for it; refused while a run holds the worker."""
        if self._status.activity is Activity.WORKING:
            raise Busy(self._describe())
        return self._executor.submit(work).result(timeout=timeout)

    def submit(self, work: Callable[[], Result]) -> Future[Result]:
        return self._executor.submit(work)

    def journal_for(self, session_id: str) -> Any:
        agent = self._agents.get(session_id)
        return agent.events if agent is not None else None

    def hub_statuses(self) -> list[ServerStatus]:
        bench = self._bench
        if bench is None or bench.hub is None:
            return []
        return bench.hub.statuses()

    def send(self, session_id: str, text: str) -> None:
        self._begin(session_id, Action.SEND, lambda agent: agent.send(text))

    def decide(self, session_id: str, run_id: str, *, approve: bool, reason: str) -> None:
        self._begin(
            session_id,
            Action.DECIDE,
            lambda agent: agent.decide(self._owned(agent, run_id), approve=approve, reason=reason),
        )

    def resolve(self, session_id: str, run_id: str, resolution: Resolution, adopt: bool | None) -> None:
        self._begin(
            session_id, Action.RESOLVE, lambda agent: agent.resolve(self._owned(agent, run_id), resolution, adopt=adopt)
        )

    def resume(self, session_id: str, run_id: str) -> None:
        self._begin(session_id, Action.RESUME, lambda agent: agent.resume(self._owned(agent, run_id)))

    def abort(self, session_id: str, run_id: str, reason: str) -> None:
        self._begin(session_id, Action.ABORT, lambda agent: agent.abort(self._owned(agent, run_id), reason))

    def interruption(self, session_id: str, run_id: str) -> dict[str, Any]:
        def inspect() -> dict[str, Any]:
            agent = self._agent(session_id)
            return interruption_view(agent.interruption(self._owned(agent, run_id)))

        return self.call(inspect)

    def offered_tools(self, session_id: str) -> list[str]:
        return self.call(lambda: self._agent(session_id).offered_tools())

    def reconfigure(self, write: Callable[[], AgentConfig]) -> tuple[AgentConfig, Future[None]]:
        """Write the configuration and queue its application as one ordered step.

        The worker applies queued work in submission order, so holding one lock from the write to the submission
        makes concurrent saves reach the running process in the order they reached agent.toml.
        """
        with self._reconfigure_lock:
            config = write()
            return config, self._executor.submit(self._apply, config)

    def check_markets(self) -> list[dict[str, Any]]:
        """Check every marketplace now through the scheduler, which never overlaps two checks; returns each result."""
        bench = self._require()
        scheduler = bench.scheduler
        if scheduler is None:
            raise ConfigError("no marketplace is configured; add one under Skills & Market")
        return scheduler.check_now()

    def reconnect(self, name: str) -> Future[None]:
        return self._executor.submit(self._reconnect, name)

    def _begin(self, session_id: str, action: Action, job: Callable[[Agent], Turn]) -> None:
        with self._lock:
            if self._status.activity is not Activity.IDLE:
                raise Busy(self._describe())
            self._status = Status(Activity.WORKING, session_id, action)
        self._publish_status()
        self._executor.submit(self._drive, session_id, action, job)

    def _drive(self, session_id: str, action: Action, job: Callable[[Agent], Turn]) -> None:
        outcome: tuple[str, dict[str, Any]] = ("failure", {"session_id": session_id, "error": "interrupted"})
        try:
            outcome = self._outcome(session_id, action, job)
        finally:
            self._set(Status(Activity.IDLE))
            self._broadcaster.publish(*outcome)

    def _outcome(self, session_id: str, action: Action, job: Callable[[Agent], Turn]) -> tuple[str, dict[str, Any]]:
        try:
            return "turn", turn_view(session_id, job(self._agent(session_id)))
        except Exception as error:
            self._stop_cut_short(session_id, error)
            return "failure", {"session_id": session_id, "action": action.value, "error": str(error)}

    def _stop_cut_short(self, session_id: str, error: Exception) -> None:
        agent = self._agents.get(session_id)
        if agent is None:
            return
        try:
            last = agent.last_run()
            if last is not None and last.status is RunStatus.RUNNING:
                agent.abort(last.id, f"stopped after an error: {error}")
        except Exception as follow_up:
            self._broadcaster.publish("failure", {"session_id": session_id, "error": str(follow_up)})

    def _owned(self, agent: Agent, run_id: str) -> str:
        if run_id not in agent.sessions.run_ids(agent.session.id):
            raise LookupError(f"run {run_id} does not belong to session {agent.session.id}")
        return run_id

    def _agent(self, session_id: str) -> Agent:
        agent = self._agents.get(session_id)
        if agent is None:
            bench = self._require()
            agent = bench.agent(bench.session(session_id), subscribers=[self._broadcaster.journal])
            self._agents[session_id] = agent
        return agent

    def _open(self) -> None:
        bench = self._open_bench(self.config_path)
        self._bench = bench
        self.config = bench.config
        self._attach_market(bench)

    def _close(self) -> None:
        bench, self._bench = self._bench, None
        self._agents.clear()
        if bench is not None:
            bench.close()

    def _apply(self, config: AgentConfig) -> None:
        bench = self._require()
        previous = bench.config
        bench.config = config
        self.config = config
        for agent in self._agents.values():
            bench.release(agent)
        self._agents.clear()
        if bench.hub is not None:
            self._sync_servers(bench, previous, config)
        if (previous.markets, previous.gate_suite, previous.gate_max_token_increase) != (
            config.markets,
            config.gate_suite,
            config.gate_max_token_increase,
        ):
            self._attach_market(bench)
        self._broadcaster.publish("config_applied", {"path": str(config.path)})

    def _sync_servers(self, bench: Workbench, previous: AgentConfig, config: AgentConfig) -> None:
        hub = bench.hub
        before = {server.name: server for server in previous.servers}
        after = {server.name: server for server in config.servers}
        running = {status.name for status in hub.statuses()}
        for name in before.keys() - after.keys():
            hub.disconnect(name)
        for name, server in after.items():
            if not server.enabled:
                hub.disconnect(name)
            elif before.get(name) != server or name not in running:
                hub.connect(server)
        self._broadcaster.publish("mcp_changed", {})

    def _reconnect(self, name: str) -> None:
        bench = self._require()
        if bench.hub is None:
            raise ConfigError("MCP is off for this UI process; start it without --no-mcp")
        server = next((server for server in self.config.servers if server.name == name), None)
        if server is None:
            raise LookupError(f"no MCP server named {name} in {self.config.path.name}")
        if not server.enabled:
            raise ConfigError(f"MCP server {name} is disabled in {self.config.path.name}; enable it first")
        bench.hub.connect(server)
        self._broadcaster.publish("mcp_changed", {"server": name})

    def _attach_market(self, bench: Workbench) -> None:
        bench.detach_market()
        if bench.config.markets:
            bench.attach_market(build_market(bench.config, relay=self._relay))

    def _relay(self, kind: str, data: dict[str, Any]) -> None:
        bench = self._bench
        if bench is not None:
            bench.relay(kind, data)
        self._broadcaster.publish("system", {"type": kind, "data": data})

    def _require(self) -> Workbench:
        if self._bench is None:
            raise RuntimeError("the workbench is not open")
        return self._bench

    def _set(self, status: Status) -> None:
        with self._lock:
            self._status = status
        self._publish_status()

    def _publish_status(self) -> None:
        self._broadcaster.publish("activity", self._status.to_dict())

    def _describe(self) -> str:
        status = self._status
        if status.activity is Activity.WORKING:
            return f"the agent is busy with {status.action} in session {status.session_id}; wait until the run stops"
        return f"the agent is {status.activity.value}"


def call_view(call: Call | None) -> dict[str, Any] | None:
    if call is None:
        return None
    return {
        "seq": call.seq,
        "run_id": call.run_id,
        "call_id": call.call_id,
        "name": call.name,
        "arguments": call.parsed_arguments(),
        "status": call.status.value,
    }


def turn_view(session_id: str, turn: Turn) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "run_id": turn.run.id,
        "status": turn.run.status.value,
        "note": turn.run.note,
        "pending": call_view(turn.pending),
    }


def interruption_view(interruption: Interruption) -> dict[str, Any]:
    return {
        "call": call_view(interruption.call),
        "drift_paths": list(interruption.drift.paths),
        "drift": interruption.drift.text,
        "options": [option.value for option in interruption.options],
    }
