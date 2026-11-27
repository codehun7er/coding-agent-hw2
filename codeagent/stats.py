from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .events import Event
from .usage import Tally, Usage


@dataclass
class Stats:
    """Counters derived from the event journal alone, so they can always be checked against it."""

    runs: list[str] = field(default_factory=list)
    discovered: set[str] = field(default_factory=set)
    skill_loads: Counter = field(default_factory=Counter)
    tool_calls: Counter = field(default_factory=Counter)
    mcp_calls: Counter = field(default_factory=Counter)
    tool_errors: Counter = field(default_factory=Counter)
    mcp_errors: Counter = field(default_factory=Counter)
    denials: Counter = field(default_factory=Counter)
    approvals: Counter = field(default_factory=Counter)
    usage_by_run: dict[str, Tally] = field(default_factory=dict)
    usage_by_actor: dict[str, Tally] = field(default_factory=dict)
    statuses: dict[str, str] = field(default_factory=dict)

    @property
    def agent_usage(self) -> Tally:
        return self.usage_by_actor.get("agent", Tally())

    @property
    def doctor_usage(self) -> Tally:
        return self.usage_by_actor.get("doctor", Tally())

    def to_dict(self) -> dict[str, Any]:
        return {
            "runs": self.runs,
            "statuses": self.statuses,
            "skills_discovered": sorted(self.discovered),
            "skill_loads": dict(self.skill_loads),
            "unique_skills_loaded": len(self.skill_loads),
            "tool_calls": dict(self.tool_calls),
            "mcp_calls": {f"{server}/{tool}": count for (server, tool), count in self.mcp_calls.items()},
            "unique_tools": len(self.tool_calls),
            "tool_errors": dict(self.tool_errors),
            "mcp_errors": {f"{server}/{tool}": count for (server, tool), count in self.mcp_errors.items()},
            "policy_denials": dict(self.denials),
            "approvals": dict(self.approvals),
            "usage_by_run": {run: tally.to_dict() for run, tally in self.usage_by_run.items()},
            "agent_usage": self.agent_usage.to_dict(),
            "doctor_usage": self.doctor_usage.to_dict(),
        }


def compute(events: Iterable[Event], run_id: str | None = None) -> Stats:
    stats = Stats()
    for event in events:
        if run_id is not None and event.run_id != run_id:
            continue
        if event.run_id and event.actor == "agent" and event.run_id not in stats.runs:
            stats.runs.append(event.run_id)
        _count(stats, event)
    return stats


def _count(stats: Stats, event: Event) -> None:
    data = event.data
    match event.type:
        case "skills_discovered":
            stats.discovered.update(skill["name"] for skill in data.get("skills", []))
        case "skill_loaded":
            stats.skill_loads[data["name"]] += 1
        case "tool_call":
            stats.tool_calls[data["name"]] += 1
            if "server" in data:
                stats.mcp_calls[(data["server"], data["tool"])] += 1
        case "tool_error":
            stats.tool_errors[data.get("name", "?")] += 1
        case "mcp_error":
            stats.mcp_errors[(data.get("server", "?"), data.get("tool", data.get("stage", "?")))] += 1
        case "policy_denied":
            stats.denials[data.get("name", "?")] += 1
        case "approval_decided":
            stats.approvals["approved" if data.get("approved") else "denied"] += 1
        case "model_response" | "model_error":
            usage = Usage.from_dict(data.get("usage")) if event.type == "model_response" else Usage()
            stats.usage_by_actor[event.actor] = stats.usage_by_actor.get(event.actor, Tally()).add(usage)
            if event.actor == "agent" and event.run_id:
                stats.usage_by_run[event.run_id] = stats.usage_by_run.get(event.run_id, Tally()).add(usage)
        case "run_stopped":
            stats.statuses[event.run_id or "?"] = data.get("status", "?")


def render(stats: Stats) -> str:
    lines = [f"runs: {len(stats.runs)}"]
    for run in stats.runs:
        tally = stats.usage_by_run.get(run, Tally())
        lines.append(f"  {run} [{stats.statuses.get(run, 'running')}] {tally.describe()}")
    lines.append(f"agent usage: {stats.agent_usage.describe()}")
    doctor = stats.doctor_usage
    lines.append(f"doctor usage: {doctor.describe()}" if doctor.responses else "doctor usage: the doctor used no model")
    lines.append(f"skills discovered: {', '.join(sorted(stats.discovered)) or '-'}")
    lines.append(f"skill loads ({len(stats.skill_loads)} unique): {_counter(stats.skill_loads)}")
    lines.append(f"tool calls ({len(stats.tool_calls)} unique): {_counter(stats.tool_calls)}")
    mcp = {f"{server}/{tool}": count for (server, tool), count in stats.mcp_calls.items()}
    lines.append(f"mcp calls by server/tool: {_counter(Counter(mcp))}")
    lines.append(f"tool errors: {_counter(stats.tool_errors)}")
    mcp_errors = {f"{server}/{tool}": count for (server, tool), count in stats.mcp_errors.items()}
    lines.append(f"mcp errors: {_counter(Counter(mcp_errors))}")
    lines.append(f"policy denials: {_counter(stats.denials)}; approvals: {_counter(stats.approvals)}")
    return "\n".join(lines)


def _counter(counter: Counter) -> str:
    return ", ".join(f"{name} x{count}" for name, count in counter.most_common()) or "-"
