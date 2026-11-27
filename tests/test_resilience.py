import json
from pathlib import Path

from codeagent.events import EventLog, read_events
from codeagent.policy import Action, Decision, Effect
from codeagent.records import Mode
from codeagent.run_events import TEXT_LIMIT, clip
from codeagent.schema import validate
from codeagent.settings import load_settings
from codeagent.usage import Tally, Usage

from .bench import make_bench
from .support import final


def test_credentials_inside_json_text_are_masked(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "events.jsonl", "s1")
    log.emit("tool_call", {"arguments": {"content": json.dumps({"api_key": "plain-value-123", "x": 1})}})
    text = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "plain-value-123" not in text


def test_clipping_never_leaves_part_of_a_secret(monkeypatch) -> None:
    secret = "sk-" + "a" * 40
    monkeypatch.setenv("SERVICE_TOKEN", secret)
    text = "x" * (TEXT_LIMIT - 10) + secret
    assert secret[:10] not in clip(text)


def test_a_line_torn_inside_a_multibyte_character_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    EventLog(path, "s1").emit("a", {"text": "привет"})
    with path.open("ab") as stream:
        stream.write('{"id": "s1-e00002", "type": "b", "data": {"text": "при'.encode()[:-1])
    EventLog(path, "s1").emit("c")
    assert [event.type for event in read_events(path)] == ["a", "c"]


def test_one_of_requires_exactly_one_match() -> None:
    schema = {"oneOf": [{"type": "integer"}, {"type": "number"}]}
    assert validate(1.5, schema) == []
    assert validate(2, schema) != []


def test_unreported_output_tokens_stay_unknown() -> None:
    tally = Tally.of([Usage(input_tokens=40)])
    assert tally.to_dict()["output_tokens"] is None
    assert "output tokens: unknown" in tally.describe()


def test_real_tracker_write_tool_is_withheld_when_granted_as_read(tmp_path: Path) -> None:
    policy = '[tools]\nread = ["load_skill"]\n[mcp.tracker]\nread = ["list_issues", "update_issue_status"]\n'
    bench, _ = make_bench(tmp_path, [final("x")], mcp=True, extra_policy=policy)
    settings = load_settings(bench.config.policy, bench.config.workspace)
    offered, withheld = bench.hub.runtime_tools(settings.policy)
    assert "mcp__tracker__update_issue_status" in withheld
    assert "mcp__tracker__list_issues" in [tool.name for tool in offered]
    verdict = settings.policy.check(Action(Effect.READ, tool="mcp__tracker__list_issues"), Mode.SAFE, planning=False)
    assert verdict.decision is Decision.ALLOW
    bench.close()


def test_disconnect_fails_queued_calls_at_once(tmp_path: Path) -> None:
    import threading
    import time

    bench, _ = make_bench(
        tmp_path,
        [final("x")],
        mcp=True,
        timeout=5,
        tracker_env={"TRACKER_FAULT": "timeout", "TRACKER_HANG_SECONDS": "3"},
    )
    hub = bench.hub
    results = []
    first = threading.Thread(target=lambda: results.append(hub.call("tracker", "list_issues", {})))
    first.start()
    time.sleep(0.5)
    second = threading.Thread(target=lambda: results.append(hub.call("tracker", "get_issue", {"issue_id": "X"})))
    second.start()
    time.sleep(0.3)
    started = time.monotonic()
    hub.disconnect("tracker")
    second.join(timeout=2)
    assert time.monotonic() - started < 2
    assert any("disconnected" in json.loads(outcome.render())["error"] for outcome in results)
    first.join(timeout=10)
    bench.close()
