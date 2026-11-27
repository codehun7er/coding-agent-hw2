from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ..config import AgentConfig, GateMode
from ..events import EventLog, Subscriber
from ..model import Model
from .gate import EvalGate, GateRule
from .updater import Gate, Market

MARKET_SESSION = "market"
GATE_JOBS = 3


def market_journal(config: AgentConfig) -> EventLog:
    return EventLog(config.state / "market" / "events.jsonl", MARKET_SESSION)


def gates_root(config: AgentConfig) -> Path:
    return config.gate_suite.parent / "results" / "gates"


def build_market(
    config: AgentConfig,
    relay: Callable[[str, dict[str, Any]], None] | None = None,
    gate: Gate | None = None,
    subscribers: Sequence[Subscriber] = (),
) -> Market:
    """A market whose events go to its own journal, to `subscribers` and, through `relay`, to open sessions."""
    journal = market_journal(config)
    for subscriber in subscribers:
        journal.subscribe(subscriber)

    def emit(kind: str, data: dict[str, Any]) -> None:
        journal.emit(kind, data)
        if relay is not None:
            relay(kind, data)

    if gate is None and any(source.gate == GateMode.EVAL for source in config.markets):
        gate = eval_gate(config, lambda line: emit("gate_progress", {"line": line}))
    return Market(config, emit, gate)


def eval_gate(
    config: AgentConfig, progress: Callable[[str], None], model_factory: Callable[[], Model] | None = None
) -> EvalGate:
    """The eval gate every entry point uses: same suite, results folder, rule and parallelism."""
    return EvalGate(
        config.gate_suite,
        gates_root(config),
        GateRule(config.gate_max_token_increase),
        jobs=GATE_JOBS,
        model_factory=model_factory,
        progress=progress,
    )


def gate_results(config: AgentConfig) -> list[Path]:
    root = gates_root(config)
    return sorted(root.glob("*/decision.md")) if root.is_dir() else []
