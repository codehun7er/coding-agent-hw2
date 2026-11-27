from collections.abc import Sequence
from typing import Any

from .budget import Budget
from .events import EventLog, scrub
from .model import Reply
from .records import Call, Mode, Run
from .tools import Outcome, Tool

TEXT_LIMIT = 4000
TRUNCATED = "...[truncated in log]"


class RunJournal:
    """The runtime's events: one method per moment of a run, so every payload shape is defined in one place."""

    def __init__(self, log: EventLog | None) -> None:
        self.log = log or EventLog.disabled()

    def run_started(
        self,
        run_id: str,
        *,
        task: str,
        mode: Mode,
        plan_first: bool,
        model: str,
        history: int,
        skills: Sequence[dict[str, Any]],
    ) -> None:
        self.log.emit(
            "run_started",
            {
                "task": task,
                "mode": mode.value,
                "plan_first": plan_first,
                "model": model,
                "history_messages": history,
                "skills": [entry["name"] for entry in skills],
            },
            run_id=run_id,
        )

    def run_stopped(self, run: Run) -> None:
        budget = {
            name: {"used": getattr(run.used, name), "limit": getattr(run.limits, name)} for name in Budget.counters()
        }
        self.log.emit("run_stopped", {"status": run.status.value, "note": run.note, "budget": budget}, run_id=run.id)

    def model_request(self, run: Run, messages: int, tools: Sequence[dict[str, Any]]) -> None:
        self.log.emit(
            "model_request",
            {
                "number": run.used.model_requests + 1,
                "messages": messages,
                "tools": [spec["function"]["name"] for spec in tools],
            },
            run_id=run.id,
        )

    def model_error(self, run: Run, error: Exception) -> None:
        self.log.emit("model_error", {"error": clip(str(error))}, run_id=run.id)

    def model_response(self, run: Run, reply: Reply) -> None:
        self.log.emit(
            "model_response",
            {
                "usage": reply.usage.to_dict(),
                "tool_calls": [call.name for call in reply.tool_calls],
                "content_chars": len(reply.content),
            },
            run_id=run.id,
        )
        if reply.content:
            self.log.emit("assistant_message", {"text": reply.content}, run_id=run.id)

    def tool_call(self, call: Call, tool: Tool, arguments: dict[str, Any]) -> None:
        self.log.emit(
            "tool_call",
            {
                "name": call.name,
                "call_id": call.call_id,
                "arguments": arguments,
                "effect": tool.effect.value,
                **origin(tool),
            },
            run_id=call.run_id,
        )

    def tool_outcome(self, call: Call, tool: Tool, outcome: Outcome) -> None:
        for kind, note in outcome.notes:
            self.log.emit(kind, note, run_id=call.run_id)
        self.log.emit(
            "tool_result" if outcome.ok else "tool_error",
            {
                "name": call.name,
                "call_id": call.call_id,
                "ok": outcome.ok,
                **origin(tool),
                "truncated": outcome.truncated,
                "result": clip(outcome.render()),
            },
            run_id=call.run_id,
        )

    def call_rejected(self, call: Call, error: str) -> None:
        self.log.emit(
            "tool_error",
            {"name": call.name, "call_id": call.call_id, "arguments": call.parsed_arguments(), "error": error},
            run_id=call.run_id,
        )

    def policy_denied(self, call: Call, arguments: Any, reason: str) -> None:
        self.log.emit(
            "policy_denied",
            {"name": call.name, "call_id": call.call_id, "arguments": arguments, "reason": reason},
            run_id=call.run_id,
        )

    def approval_requested(self, call: Call, tool: Tool, arguments: dict[str, Any]) -> None:
        self.log.emit(
            "approval_requested",
            {"name": call.name, "call_id": call.call_id, "arguments": arguments, "effect": tool.effect.value},
            run_id=call.run_id,
        )

    def approval_decided(self, call: Call, *, approve: bool, reason: str) -> None:
        self.log.emit(
            "approval_decided",
            {
                "name": call.name,
                "call_id": call.call_id,
                "arguments": call.parsed_arguments(),
                "approved": approve,
                "reason": reason,
            },
            run_id=call.run_id,
        )

    def budget_exhausted(self, run: Run, counter: str) -> None:
        self.log.emit("budget_exhausted", {"counter": counter}, run_id=run.id)


def origin(tool: Tool) -> dict[str, str]:
    return {"server": tool.origin[0], "tool": tool.origin[1]} if tool.origin else {}


def clip(text: str) -> str:
    """Scrub credentials first, then shorten, so a cut can never leave half a secret unmasked."""
    text = scrub(text)
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT] + TRUNCATED
