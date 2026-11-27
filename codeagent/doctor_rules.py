"""Diagnostic rules of the session doctor. Each rule reads the events of one run and returns findings.

Tool calls are classified by the `effect` the runtime recorded on each `tool_call`, and matched to their outcome
event by `call_id`, so a rule only counts what the journal shows actually happened.
"""

import json
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .events import Event
from .policy import Effect
from .run_events import TRUNCATED
from .skills import LOAD_SKILL

TRUNCATION_MARKER = TRUNCATED
CHANGE_EFFECTS = frozenset({Effect.WRITE, Effect.DELETE})
CHECK_EFFECTS = frozenset({Effect.READ, Effect.EXEC})


class CallOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


OUTCOME_BY_EVENT_TYPE = {
    "tool_result": CallOutcome.SUCCEEDED,
    "tool_error": CallOutcome.FAILED,
    "policy_denied": CallOutcome.FAILED,
}


@dataclass(frozen=True)
class Finding:
    """One possible problem, tied to the events that show it; counts are facts from the journal only."""

    kind: str
    run_id: str
    event_ids: tuple[str, ...]
    counts: dict[str, Any]
    interpretation: str
    suggestion: str
    severity: str = "warning"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "run_id": self.run_id,
            "event_ids": list(self.event_ids),
            "counts": self.counts,
            "interpretation": self.interpretation,
            "suggestion": self.suggestion,
        }


@dataclass
class RunView:
    run_id: str
    events: list[Event] = field(default_factory=list)

    def of(self, *types: str) -> list[Event]:
        return [event for event in self.events if event.type in types]

    def after(self, anchor: Event, *types: str) -> list[Event]:
        position = self.events.index(anchor)
        return [event for event in self.events[position + 1 :] if event.type in types]

    def tool_calls(self) -> list["ToolCall"]:
        """Every `tool_call` of the run in order, each paired with the first outcome event sharing its `call_id`."""
        outcomes: dict[str, Event] = {}
        for event in self.events:
            call_id = event.data.get("call_id")
            if event.type in OUTCOME_BY_EVENT_TYPE and call_id and call_id not in outcomes:
                outcomes[call_id] = event
        return [
            ToolCall(event, position, outcomes.get(event.data.get("call_id") or ""))
            for position, event in enumerate(self.events)
            if event.type == "tool_call"
        ]

    def position(self, event: Event) -> int:
        return self.events.index(event)

    @property
    def status(self) -> str:
        stops = self.of("run_stopped")
        return stops[-1].data.get("status", "running") if stops else "running"


@dataclass(frozen=True)
class ToolCall:
    """A `tool_call` event, its index in the run, and the outcome event that settled it, if any."""

    event: Event
    position: int
    outcome_event: Event | None

    @property
    def name(self) -> str:
        return self.event.data.get("name", "?")

    @property
    def server(self) -> str | None:
        return self.event.data.get("server")

    @property
    def effect(self) -> Effect | None:
        try:
            return Effect(self.event.data.get("effect"))
        except ValueError:
            return None

    @property
    def outcome(self) -> CallOutcome:
        if self.outcome_event is None:
            return CallOutcome.UNKNOWN
        return OUTCOME_BY_EVENT_TYPE[self.outcome_event.type]

    @property
    def succeeded(self) -> bool:
        return self.outcome is CallOutcome.SUCCEEDED

    @property
    def is_change(self) -> bool:
        return self.effect in CHANGE_EFFECTS

    @property
    def is_check(self) -> bool:
        return self.effect in CHECK_EFFECTS

    @property
    def is_reread_candidate(self) -> bool:
        return self.effect is Effect.READ and self.name != LOAD_SKILL

    @property
    def result_text(self) -> str:
        return str(self.outcome_event.data.get("result", "")) if self.outcome_event else ""

    @property
    def result_complete(self) -> bool:
        """False when the tool cut its output or the journal shortened it, so equal text proves nothing."""
        if self.outcome_event is None or self.outcome_event.data.get("truncated"):
            return False
        return not self.result_text.endswith(TRUNCATION_MARKER)


Rule = Callable[[RunView], list[Finding]]


def repeated_errors(run: RunView) -> list[Finding]:
    """The same tool failing with the same error two or more times in one run."""
    groups: dict[tuple[str, str], list[Event]] = defaultdict(list)
    for event in run.of("tool_error"):
        groups[(event.data.get("name", "?"), _error_text(event))].append(event)
    return [
        Finding(
            kind="repeated_error",
            run_id=run.run_id,
            event_ids=tuple(event.id for event in events),
            counts={"tool": name, "times": len(events), "error": error[:200]},
            interpretation=f"{name} failed {len(events)} times with the same error; the model retried without "
            "changing what caused the failure.",
            suggestion=f"Read the first {name} error before retrying. If the error is a policy refusal, either add "
            "the needed command to the allow-list on purpose or tell the skill to use another tool; if it is a "
            "data source error, the relevant skill should stop and report after one retry.",
        )
        for (name, error), events in groups.items()
        if len(events) >= 2
    ]


def unchanged_rereads(run: RunView) -> list[Finding]:
    """A successful read repeated with the same arguments and the same full result, with no side effect between.

    Any call that may have a side effect, whatever its outcome, resets the comparison. Results clipped in the
    log end with the truncation marker and prove nothing about the data, so they are never compared.
    """
    findings: list[Finding] = []
    seen: dict[str, ToolCall] = {}
    for call in run.tool_calls():
        if call.effect is None or call.effect.has_side_effect:
            seen.clear()
            continue
        if not (call.is_reread_candidate and call.succeeded) or not call.result_complete:
            continue
        key = f"{call.name} {json.dumps(call.event.data.get('arguments'), sort_keys=True)}"
        first = seen.get(key)
        if first is not None and first.result_text == call.result_text:
            findings.append(
                Finding(
                    kind="unchanged_reread",
                    run_id=run.run_id,
                    event_ids=(first.event.id, call.event.id, call.outcome_event.id),
                    counts={
                        "tool": call.name,
                        "arguments": call.event.data.get("arguments"),
                        "result_chars": len(call.result_text),
                    },
                    interpretation="The same read returned the same data again and no call with a side effect ran "
                    "in between. This may be harmless, for example re-checking before an answer, and the token "
                    "cost of the repeated result cannot be measured from per-request usage.",
                    suggestion="Reuse the earlier result from the conversation, or make the skill say when a "
                    "second read is needed (only after a write).",
                    severity="info",
                )
            )
        seen[key] = call
    return findings


def skill_without_action(run: RunView) -> list[Finding]:
    """A skill was loaded but the run made no other tool call after it."""
    findings: list[Finding] = []
    for loaded in run.of("skill_loaded"):
        after = [e for e in run.after(loaded, "tool_call") if e.data.get("name") != LOAD_SKILL]
        if not after:
            name = loaded.data.get("name", "?")
            findings.append(
                Finding(
                    kind="skill_without_action",
                    run_id=run.run_id,
                    event_ids=(loaded.id,),
                    counts={"skill": name, "tool_calls_after": 0},
                    interpretation=f"The model loaded {name} and made no tool call afterwards. The skill may have "
                    "guided a text-only answer, or it may have been chosen by mistake; the journal does not show "
                    "which.",
                    suggestion=f"If {name} should always lead to action, make its description say more precisely "
                    "when to use it, or add a first step that the agent can always do.",
                    severity="info",
                )
            )
    return findings


def unverified_finish(run: RunView) -> list[Finding]:
    """The run completed after a successful change with no successful check after the last successful change."""
    if run.status != "completed":
        return []
    calls = run.tool_calls()
    changes = [call for call in calls if call.is_change and call.succeeded]
    if not changes:
        return []
    last = changes[-1]
    if any(call.is_check and call.succeeded and call.position > last.position for call in calls):
        return []
    return [
        Finding(
            kind="unverified_finish",
            run_id=run.run_id,
            event_ids=(last.event.id, run.of("run_stopped")[-1].id),
            counts={
                "successful_changes": len(changes),
                "successful_checks_after_last_change": 0,
                "last_change": last.name,
            },
            interpretation="The agent changed files and finished without a successful test run or read-back "
            "after its last change, so its summary is not backed by a check in the journal.",
            suggestion="Add a final verification step to the skill that fits this task (run the tests or read the "
            "saved file back), and ask the model to quote the check in its answer.",
        )
    ]


def output_after_source_failure(run: RunView) -> list[Finding]:
    """An MCP source failed and the run then wrote output before any successful read from that same server."""
    findings: list[Finding] = []
    reported: set[str | None] = set()
    calls = run.tool_calls()
    for failure in run.of("mcp_error"):
        server = failure.data.get("server")
        if server in reported:
            continue
        unsupported = _writes_before_recovery(calls, server, run.position(failure))
        if unsupported:
            reported.add(server)
            findings.append(
                Finding(
                    kind="output_after_source_failure",
                    run_id=run.run_id,
                    event_ids=(failure.id, *(call.event.id for call in unsupported)),
                    counts={"server": server, "writes_before_recovery": len(unsupported)},
                    interpretation=f"The MCP source {server} failed and the agent then wrote a file before any "
                    "successful read from that source; check that the file does not contain data the agent could "
                    "not have read.",
                    suggestion="Tell the skill to stop and report the outage instead of producing the artifact, "
                    "or to write only an explicit 'source unavailable' note.",
                )
            )
    return findings


def repeated_denials(run: RunView) -> list[Finding]:
    """The policy refused the same tool two or more times in one run."""
    groups: dict[str, list[Event]] = defaultdict(list)
    for event in run.of("policy_denied"):
        groups[event.data.get("name", "?")].append(event)
    return [
        Finding(
            kind="repeated_denial",
            run_id=run.run_id,
            event_ids=tuple(event.id for event in events),
            counts={"tool": name, "times": len(events), "reason": events[0].data.get("reason", "")[:200]},
            interpretation=f"The policy refused {name} {len(events)} times; the model kept proposing an action it "
            "is not allowed to take.",
            suggestion="List the allowed commands in the skill that triggers this, or add the command to the "
            "allow-list if it is safe. Skills cannot grant permissions.",
        )
        for name, events in groups.items()
        if len(events) >= 2
    ]


def stopped_early(run: RunView) -> list[Finding]:
    """The run ended failed or out of budget."""
    if run.status not in ("failed", "exhausted"):
        return []
    stop = run.of("run_stopped")[-1]
    return [
        Finding(
            kind="run_" + run.status,
            run_id=run.run_id,
            event_ids=(stop.id,),
            counts={"status": run.status, "note": stop.data.get("note", "")[:200]},
            interpretation=f"The run ended {run.status}: {stop.data.get('note', '')[:200]}",
            suggestion="Look at the events before the stop; if the budget ran out, find the loop that used it up.",
            severity="error",
        )
    ]


RULES: Sequence[Rule] = (
    repeated_errors,
    unchanged_rereads,
    skill_without_action,
    unverified_finish,
    output_after_source_failure,
    repeated_denials,
    stopped_early,
)


def _error_text(event: Event) -> str:
    raw = event.data.get("error") or event.data.get("result", "")
    try:
        return str(json.loads(raw).get("error", raw))
    except (json.JSONDecodeError, AttributeError, TypeError):
        return str(raw)


def _writes_before_recovery(calls: Sequence[ToolCall], server: str | None, failed_at: int) -> list[ToolCall]:
    writes: list[ToolCall] = []
    for call in calls:
        if call.position <= failed_at or not call.succeeded:
            continue
        if call.effect is Effect.READ and server and call.server == server:
            return writes
        if call.effect is Effect.WRITE:
            writes.append(call)
    return writes
