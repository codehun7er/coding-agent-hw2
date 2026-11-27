import json
from collections.abc import Callable
from typing import Any

from .events import Event
from .usage import Tally, Usage

_ARGUMENT_LIMIT = 160


class ConsolePrinter:
    """Prints a short line for each journal event worth showing while the agent works."""

    def __init__(self, write: Callable[[str], None] = print) -> None:
        self._write = write
        self._usage: dict[str, Tally] = {}

    def __call__(self, event: Event) -> None:
        handler = getattr(self, f"_on_{event.type}", None)
        if handler is not None:
            handler(event.data, event)

    def _on_skills_discovered(self, data: dict[str, Any], event: Event) -> None:
        names = ", ".join(skill["name"] for skill in data.get("skills", []))
        self._write(f"[skills] found {data.get('count', 0)}: {names or '-'}")

    def _on_skill_invalid(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[skills] skipped invalid skill {data['path']}: {data['error']}")

    def _on_skill_shadowed(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[skills] not used: {data['path']} ({data['reason']})")

    def _on_skill_warning(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[skills] {data['error']}")

    def _on_skill_loaded(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[skills] loaded {data['name']} v{data.get('version', '?')}")

    def _on_tool_call(self, data: dict[str, Any], event: Event) -> None:
        label = f"[mcp] {data['server']}/{data['tool']}" if "server" in data else f"[tool] {data['name']}"
        self._write(f"{label} {_short(data.get('arguments'))}")

    def _on_tool_result(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"  -> ok: {_result_summary(data.get('result', ''))}")

    def _on_tool_error(self, data: dict[str, Any], event: Event) -> None:
        error = data.get("error") or _result_error(data.get("result", ""))
        self._write(f"  -> error in {data.get('name', '?')}: {error}")

    def _on_policy_denied(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[policy] denied {data['name']}: {data['reason']}")

    def _on_approval_decided(self, data: dict[str, Any], event: Event) -> None:
        verdict = "approved" if data["approved"] else "denied"
        self._write(f"[policy] user {verdict} {data['name']}" + (f": {data['reason']}" if data.get("reason") else ""))

    def _on_mcp_connected(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[mcp] {data['server']} connected ({data['transport']}), tools: {', '.join(data['tools'])}")

    def _on_mcp_error(self, data: dict[str, Any], event: Event) -> None:
        where = data.get("tool") or data.get("stage", "")
        self._write(f"[mcp] {data['server']} {where} error: {data['error']}")

    def _on_mcp_status(self, data: dict[str, Any], event: Event) -> None:
        detail = f"tools: {', '.join(data['tools'])}" if data["state"] == "ready" else data.get("error", "")
        self._write(f"[mcp] {data['server']} {data['state']} ({data['transport']}) {detail}")

    def _on_mcp_tools_withheld(self, data: dict[str, Any], event: Event) -> None:
        reasons = "; ".join(f"{name}: {reason}" for name, reason in data["tools"].items())
        self._write(f"[mcp] not offered: {reasons}")

    def _on_assistant_message(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"agent> {data['text']}")

    def _on_model_response(self, data: dict[str, Any], event: Event) -> None:
        run = event.run_id or "?"
        self._usage[run] = self._usage.get(run, Tally()).add(Usage.from_dict(data.get("usage")))

    def _on_model_error(self, data: dict[str, Any], event: Event) -> None:
        run = event.run_id or "?"
        self._usage[run] = self._usage.get(run, Tally()).add(Usage())
        self._write(f"[model] error: {data['error']}")

    def _on_budget_exhausted(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[budget] exhausted: {data['counter']}")

    def _on_run_stopped(self, data: dict[str, Any], event: Event) -> None:
        tally = self._usage.get(event.run_id or "?", Tally())
        if data["status"] not in ("completed", "awaiting_approval"):
            self._write(f"[run] {data['status']}: {data.get('note', '')}")
        if data["status"] != "awaiting_approval":
            self._write(f"[usage] {tally.describe()}")

    def _on_market_notice(self, data: dict[str, Any], event: Event) -> None:
        self._write(f"[market] {data['message']}")


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return text if len(text) <= _ARGUMENT_LIMIT else text[:_ARGUMENT_LIMIT] + "..."


def _result_summary(raw: str) -> str:
    try:
        result = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return _short(raw)
    parts = [f"{key}={result[key]}" for key in ("path", "exit_code", "bytes", "count", "version") if key in result]
    for stream in ("content", "entries", "instructions", "stdout"):
        if isinstance(result.get(stream), str):
            parts.append(f"{stream}: {len(result[stream])} chars")
            break
    return ", ".join(parts) or "done"


def _result_error(raw: str) -> str:
    try:
        return json.loads(raw).get("error", raw)
    except (json.JSONDecodeError, AttributeError, TypeError):
        return raw
