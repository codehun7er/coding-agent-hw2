from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from enum import StrEnum
from pathlib import Path
from typing import Any

from .. import stats
from ..agent import open_session
from ..config import AgentConfig
from ..events import Event, read_events
from ..records import CallStatus, Mode, Run, RunStatus
from ..sessions import Session, Sessions
from ..store import Store
from .host import Activity, Status, call_view
from .stream import masked


class Attention(StrEnum):
    """What a session needs from the user next, derived from its last run and the worker's activity."""

    READY = "ready"
    WORKING = "working"
    APPROVAL = "approval"
    INTERRUPTED = "interrupted"
    BLOCKED = "blocked"
    CUT_SHORT = "cut_short"
    PLAN = "plan"


_ATTENTION = {
    RunStatus.AWAITING_APPROVAL: Attention.APPROVAL,
    RunStatus.UNCERTAIN: Attention.INTERRUPTED,
    RunStatus.BLOCKED: Attention.BLOCKED,
    RunStatus.RUNNING: Attention.CUT_SHORT,
    RunStatus.AWAITING_PLAN: Attention.PLAN,
}


@contextmanager
def short_store(config: AgentConfig) -> Iterator[Store]:
    """A store connection of the calling thread, for reads that must not wait behind a running agent."""
    store = Store(config.state / "runs.db")
    try:
        yield store
    finally:
        store.close()


def create_session(config: AgentConfig, mode: Mode | None, skills_enabled: bool | None) -> dict[str, Any]:
    with short_store(config) as store:
        session = open_session(config, store, mode=mode, skills_enabled=skills_enabled)
        return session_view(session, [])


def list_sessions(config: AgentConfig, limit: int = 100) -> list[dict[str, Any]]:
    with short_store(config) as store:
        sessions = Sessions(store, config.state)
        return [
            session_view(session, [store.run(run_id) for run_id in sessions.run_ids(session.id)])
            for session in sessions.recent(limit)
        ]


def session_detail(config: AgentConfig, session_id: str, status: Status) -> dict[str, Any]:
    with short_store(config) as store:
        sessions = Sessions(store, config.state)
        session = sessions.get(session_id)
        runs = [store.run(run_id) for run_id in sessions.run_ids(session_id)]
        last = runs[-1] if runs else None
        pending = None
        if last is not None and last.status is RunStatus.AWAITING_APPROVAL:
            calls = store.calls_with_status(last.id, CallStatus.AWAITING_APPROVAL)
            pending = call_view(calls[0]) if calls else None
    working = status.activity is Activity.WORKING and status.session_id == session_id
    attention = _attention(last, working)
    return masked(
        {
            **session_view(session, runs),
            "runs": [run_view(run) for run in runs],
            "attention": attention.value,
            "pending": pending,
        }
    )


def _attention(last: Run | None, working: bool) -> Attention:
    if working:
        return Attention.WORKING
    return _ATTENTION.get(last.status, Attention.READY) if last is not None else Attention.READY


def session_events(config: AgentConfig, session_id: str) -> list[dict[str, Any]]:
    return [asdict(event) for event in journal(config, session_id)]


def session_stats(config: AgentConfig, session_id: str) -> dict[str, Any]:
    events = journal(config, session_id)
    totals = stats.compute(events)
    runs = []
    for run_id in totals.runs:
        computed = stats.compute(events, run_id=run_id)
        usage = computed.usage_by_run.get(run_id)
        runs.append(
            {
                "run_id": run_id,
                "status": totals.statuses.get(run_id),
                "usage": usage.to_dict() if usage else {"coverage": "unknown"},
                "tool_calls": dict(computed.tool_calls),
                "mcp_calls": computed.to_dict()["mcp_calls"],
                "skill_loads": dict(computed.skill_loads),
                "errors": sum(computed.tool_errors.values()) + sum(computed.mcp_errors.values()),
                "denials": sum(computed.denials.values()),
                "approvals": dict(computed.approvals),
            }
        )
    return {"session_id": session_id, "totals": totals.to_dict(), "runs": runs, "text": stats.render(totals)}


def journal(config: AgentConfig, session_id: str) -> list[Event]:
    path = events_path(config, session_id)
    return read_events(path) if path.exists() else []


def events_path(config: AgentConfig, session_id: str) -> Path:
    with short_store(config) as store:
        return Sessions(store, config.state).get(session_id).events_path


def session_view(session: Session, runs: list[Run]) -> dict[str, Any]:
    return masked(
        {
            "id": session.id,
            "created_at": session.created_at,
            "title": session.title,
            "mode": session.mode.value,
            "skills_enabled": session.skills_enabled,
            "run_count": len(runs),
            "last_status": runs[-1].status.value if runs else None,
        }
    )


def run_view(run: Run) -> dict[str, Any]:
    return {
        "id": run.id,
        "created_at": run.created_at,
        "task": run.task,
        "status": run.status.value,
        "note": run.note,
        "model": run.model,
        "used": asdict(run.used),
        "limits": asdict(run.limits),
    }
