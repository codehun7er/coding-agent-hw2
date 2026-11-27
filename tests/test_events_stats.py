import json
from pathlib import Path

from codeagent import stats
from codeagent.events import EventLog, read_events
from codeagent.usage import Coverage, Tally, Usage


def test_events_are_jsonl_with_ids_and_links(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    log = EventLog(path, "s1")
    log.emit("user_message", {"text": "hi"}, run_id="r1")
    log.emit("tool_call", {"name": "read_file", "arguments": {"path": "a.py"}}, run_id="r1")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert {"id", "time", "type", "data", "session_id", "run_id"} <= first.keys()
    assert (first["session_id"], first["run_id"], first["type"]) == ("s1", "r1", "user_message")


def test_ids_keep_growing_after_reopening(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    EventLog(path, "s1").emit("a")
    EventLog(path, "s1").emit("b")
    assert [event.id for event in read_events(path)] == ["s1-e00001", "s1-e00002"]


def test_credentials_are_masked_but_token_counts_are_not(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "events.jsonl", "s1")
    event = log.emit("x", {"api_key": "sk-1", "headers": {"Authorization": "Bearer x"}, "usage": {"input_tokens": 5}})
    assert event.data["api_key"] == "***"
    assert event.data["headers"]["Authorization"] == "***"
    assert event.data["usage"]["input_tokens"] == 5
    assert "sk-1" not in (tmp_path / "events.jsonl").read_text(encoding="utf-8")


def test_torn_last_line_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    EventLog(path, "s1").emit("a")
    with path.open("a", encoding="utf-8") as stream:
        stream.write('{"id": "s1-e00002", "ti')
    assert [event.type for event in read_events(path)] == ["a"]


def test_tally_marks_unknown_and_partial_usage() -> None:
    assert Tally.of([Usage(10, 2), Usage(5, 1, 3)]).coverage is Coverage.COMPLETE
    partial = Tally.of([Usage(10, 2), Usage()])
    assert partial.coverage is Coverage.PARTIAL
    assert "incomplete: 1 of 2" in partial.describe()
    assert Tally.of([Usage()]).coverage is Coverage.UNKNOWN
    assert Tally.of([Usage()]).to_dict()["input_tokens"] is None
    assert Tally.of([Usage(10, 2, 8)]).input_tokens == 10


def test_stats_count_skills_tools_mcp_and_split_doctor_usage(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "events.jsonl", "s1")
    log.emit("skills_discovered", {"skills": [{"name": "a"}, {"name": "b"}]}, run_id="r1")
    log.emit("skill_loaded", {"name": "a"}, run_id="r1")
    log.emit("tool_call", {"name": "read_file"}, run_id="r1")
    log.emit("tool_call", {"name": "read_file"}, run_id="r1")
    log.emit(
        "tool_call", {"name": "mcp__tracker__list_issues", "server": "tracker", "tool": "list_issues"}, run_id="r1"
    )
    log.emit("mcp_error", {"server": "tracker", "tool": "list_issues", "error": "x"}, run_id="r1")
    log.emit("policy_denied", {"name": "bash", "reason": "x"}, run_id="r1")
    log.emit("model_response", {"usage": {"input_tokens": 100, "output_tokens": 10}}, run_id="r1")
    log.emit("model_response", {"usage": {"input_tokens": 50, "output_tokens": 5}}, run_id="r2")
    log.emit("model_response", {"usage": {"input_tokens": 7, "output_tokens": 1}}, run_id="r2", actor="doctor")
    result = stats.compute(log.events())
    assert result.runs == ["r1", "r2"]
    assert result.skill_loads == {"a": 1}
    assert result.tool_calls["read_file"] == 2
    assert result.mcp_calls[("tracker", "list_issues")] == 1
    assert result.mcp_errors[("tracker", "list_issues")] == 1
    assert result.denials["bash"] == 1
    assert result.agent_usage.input_tokens == 150
    assert result.doctor_usage.input_tokens == 7
    assert result.usage_by_run["r2"].input_tokens == 50
    assert stats.compute(log.events(), run_id="r2").tool_calls == {}


def test_failed_request_and_missing_fields_make_totals_lower_bounds(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "events.jsonl", "s1")
    log.emit("model_response", {"usage": {"input_tokens": 100, "output_tokens": 10}}, run_id="r1")
    log.emit("model_error", {"error": "timeout"}, run_id="r1")
    log.emit("model_response", {"usage": {"input_tokens": 40}}, run_id="r1")
    tally = stats.compute(log.events()).usage_by_run["r1"]
    assert tally.responses == 3
    assert tally.coverage is Coverage.PARTIAL
    assert tally.to_dict()["lower_bound"] is True
    assert tally.to_dict()["cached_input_tokens"] is None
    assert "lower bounds" in tally.describe() and "cached unknown" in tally.describe()


def test_secret_values_from_the_environment_are_scrubbed_from_text(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890abcdef")
    log = EventLog(tmp_path / "events.jsonl", "s1")
    log.emit(
        "tool_call", {"arguments": {"content": '{"key": "sk-test-1234567890abcdef"}'}, "note": "Bearer abcdefgh123"}
    )
    text = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "sk-test-1234567890abcdef" not in text and "abcdefgh123" not in text


def test_writing_after_a_torn_line_keeps_the_new_event(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    EventLog(path, "s1").emit("a")
    with path.open("a", encoding="utf-8") as stream:
        stream.write('{"id": "s1-e00002", "ti')
    EventLog(path, "s1").emit("b")
    assert [event.type for event in read_events(path)] == ["a", "b"]
