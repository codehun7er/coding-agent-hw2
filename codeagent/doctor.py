import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from . import stats
from .doctor_rules import RULES, Finding, RunView
from .events import Event, EventLog
from .model import Model
from .skills import LOAD_SKILL
from .usage import Coverage

DOCTOR_PROMPT = (
    "You review the event journal of a coding agent. You get rule-based findings with counts and a compact list "
    "of events. For each finding, say in one or two sentences whether the evidence supports it and propose one "
    "concrete change to a skill, the prompt or the policy. Do not invent numbers that are not in the input; if "
    "something cannot be measured from it, say so. Answer in plain text, at most 12 lines."
)


@dataclass
class Report:
    session_id: str
    runs: list[dict[str, Any]] = field(default_factory=list)
    totals: dict[str, Any] = field(default_factory=dict)
    skills: dict[str, int] = field(default_factory=dict)
    mcp: dict[str, int] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    narrative: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "runs": self.runs,
            "totals": self.totals,
            "skill_loads": self.skills,
            "mcp_calls": self.mcp,
            "findings": [finding.to_dict() for finding in self.findings],
            "limitations": self.limitations,
            "narrative": self.narrative,
        }


def diagnose(events: Sequence[Event]) -> Report:
    """Apply every rule to every run of the journal; events written by the doctor itself are left out."""
    agent_events = [event for event in events if event.actor == "agent"]
    computed = stats.compute(events)
    report = Report(session_id=events[0].session_id if events else "-")
    views: dict[str, RunView] = {}
    for event in agent_events:
        if event.run_id:
            views.setdefault(event.run_id, RunView(event.run_id)).events.append(event)
    for run_id, view in views.items():
        tally = computed.usage_by_run.get(run_id)
        calls = view.of("tool_call")
        report.runs.append(
            {
                "run_id": run_id,
                "status": view.status,
                "model_requests": tally.responses if tally else 0,
                "usage": tally.to_dict() if tally else {"coverage": Coverage.UNKNOWN.value},
                "tool_calls": {
                    "workspace": sum(1 for e in calls if not e.data.get("server") and e.data.get("name") != LOAD_SKILL),
                    "mcp": sum(1 for e in calls if e.data.get("server")),
                    "skill_loads": sum(1 for e in calls if e.data.get("name") == LOAD_SKILL),
                },
                "errors": len(view.of("tool_error", "mcp_error", "model_error")),
                "denials": len(view.of("policy_denied")),
            }
        )
        for rule in RULES:
            report.findings.extend(rule(view))
    report.totals = {"agent": computed.agent_usage.to_dict(), "doctor": computed.doctor_usage.to_dict()}
    report.skills = dict(computed.skill_loads)
    report.mcp = {f"{server}/{tool}": count for (server, tool), count in computed.mcp_calls.items()}
    report.limitations = _limitations(report, computed)
    return report


def consult(report: Report, events: Sequence[Event], model: Model, log: EventLog | None) -> Report:
    """Ask a model to weigh the rule findings; its usage is journaled with actor 'doctor', apart from the agent."""
    compact = [
        {"id": e.id, "run": e.run_id, "type": e.type, "data": _compact(e.data)}
        for e in events
        if e.actor == "agent" and e.type not in ("model_request", "session_opened")
    ][-120:]
    payload = json.dumps(
        {"findings": [f.to_dict() for f in report.findings], "runs": report.runs, "events": compact}, ensure_ascii=False
    )
    messages = [{"role": "system", "content": DOCTOR_PROMPT}, {"role": "user", "content": payload}]
    reply = model.complete(messages, [])
    if log is not None:
        log.emit("model_response", {"usage": reply.usage.to_dict(), "purpose": "doctor"}, actor="doctor")
        log.emit("doctor_report", {"findings": len(report.findings), "narrative": reply.content}, actor="doctor")
    report.narrative = reply.content
    report.totals["doctor"] = {**reply.usage.to_dict(), "responses": 1}
    return report


def examine(events: Sequence[Event], *, model: Model | None = None, log: EventLog | None = None) -> Report:
    """Rule findings for a journal, reviewed by `model` when one is given."""
    report = diagnose(events)
    return consult(report, events, model, log) if model is not None else report


def render(report: Report) -> str:
    lines = [
        f"# Doctor report for session {report.session_id}",
        "",
        "## Cost by run",
        "",
        "| run | status | requests | input tok | cached | output tok | usage | workspace calls | MCP calls "
        "| skill loads | errors | denials |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for run in report.runs:
        usage, calls = run["usage"], run["tool_calls"]
        lines.append(
            f"| `{run['run_id']}` | {run['status']} | {run['model_requests']} | {_value(usage.get('input_tokens'))} | "
            f"{_cached(usage)} | {_value(usage.get('output_tokens'))} | "
            f"{usage.get('coverage')} | {calls['workspace']} | {calls['mcp']} | {calls['skill_loads']} | "
            f"{run['errors']} | {run['denials']} |"
        )
    agent, doctor = report.totals.get("agent", {}), report.totals.get("doctor", {})
    doctor_text = (
        f"Doctor: {_value(doctor.get('input_tokens'))} input, {_value(doctor.get('output_tokens'))} output tokens "
        f"({doctor.get('coverage')})."
        if doctor.get("responses")
        else "Doctor used no model (rules only)."
    )
    lines += [
        "",
        f"Agent total: {_value(agent.get('input_tokens'))} input, {_value(agent.get('output_tokens'))} output "
        f"tokens ({agent.get('coverage')}). {doctor_text}",
        "",
        "## Frequency",
        "",
        "Skill loads: " + (", ".join(f"{k} x{v}" for k, v in report.skills.items()) or "none"),
        "",
        "MCP calls: " + (", ".join(f"{k} x{v}" for k, v in report.mcp.items()) or "none"),
        "",
        f"## Findings ({len(report.findings)})",
        "",
    ]
    if not report.findings:
        lines += [
            "No rule matched. That does not prove the runs were good, only that none of the known problem "
            "patterns appeared.",
            "",
        ]
    for number, finding in enumerate(report.findings, 1):
        lines += [
            f"### {number}. {finding.kind} ({finding.severity})",
            "",
            f"- run: `{finding.run_id}`",
            f"- events: {', '.join(f'`{event_id}`' for event_id in finding.event_ids)}",
            f"- counts: `{json.dumps(finding.counts, ensure_ascii=False)}`",
            f"- interpretation: {finding.interpretation}",
            f"- suggestion: {finding.suggestion}",
            "",
        ]
    if report.limitations:
        lines += ["## Limitations", "", *(f"- {item}" for item in report.limitations), ""]
    if report.narrative:
        lines += ["## Model review", "", report.narrative, ""]
    return "\n".join(lines)


def _limitations(report: Report, computed: stats.Stats) -> list[str]:
    notes = [
        "Token usage is reported per model request, so the cost of a single tool result cannot be separated; "
        "the doctor names repeated calls but does not estimate wasted tokens."
    ]
    unknown = [run["run_id"] for run in report.runs if run["usage"].get("coverage") != Coverage.COMPLETE.value]
    if unknown:
        notes.append(f"Usage is incomplete or unknown for runs: {', '.join(unknown)}; their totals are lower bounds.")
    if not report.runs:
        notes.append("The journal has no runs to analyse.")
    return notes


def _compact(data: dict[str, Any]) -> dict[str, Any]:
    return {key: (value[:300] if isinstance(value, str) else value) for key, value in data.items()}


def _cached(usage: dict[str, Any]) -> str:
    value = usage.get("cached_input_tokens")
    if value is None:
        return "unknown"
    return str(value) if usage.get("cached_complete", True) else f"at least {value}"


def _value(value: Any) -> str:
    return "unknown" if value is None else str(value)
