import argparse
from pathlib import Path

from codeagent import commands, doctor
from codeagent.events import EventLog, read_events
from codeagent.model import ScriptedModel
from codeagent.records import Mode

from .bench import make_bench

TRUNCATED = '{"content": "' + "x" * 50 + "...[truncated in log]"


class Journal:
    """Builds a synthetic event journal for one run, the way the runtime would write it."""

    def __init__(self, path: Path) -> None:
        self.log = EventLog(path, "s1")
        self.calls = 0

    def call(self, name: str, effect: str, ok: bool = True, result: str = '{"ok": true}', **data) -> None:
        self.calls += 1
        call_id = f"c{self.calls}"
        origin = {key: value for key, value in data.items() if key in ("server", "tool")}
        self.log.emit("tool_call", {"name": name, "call_id": call_id, "effect": effect, **data}, run_id="r1")
        self.log.emit(
            "tool_result" if ok else "tool_error",
            {"name": name, "call_id": call_id, "ok": ok, "result": result, **origin},
            run_id="r1",
        )

    def source_outage(self, server: str = "tracker", tool: str = "list_issues") -> None:
        error = '{"ok": false, "error": "503"}'
        self.call(f"mcp__{server}__{tool}", "read", ok=False, result=error, server=server, tool=tool)
        self.emit("mcp_error", server=server, tool=tool, kind="http", error="503")

    def emit(self, event_type: str, **data) -> None:
        self.log.emit(event_type, data, run_id="r1")

    def finish(self, status: str = "completed", note: str = "") -> list:
        self.log.emit("model_response", {"usage": {"input_tokens": 10, "output_tokens": 2}}, run_id="r1")
        self.log.emit("run_stopped", {"status": status, "note": note}, run_id="r1")
        return self.log.events()


def findings(events, kind: str) -> list:
    return [finding for finding in doctor.diagnose(events).findings if finding.kind == kind]


def kinds(events) -> list[str]:
    return [finding.kind for finding in doctor.diagnose(events).findings]


def test_repeated_error_vs_a_single_failure(tmp_path: Path) -> None:
    error = '{"ok": false, "error": "denied by policy: command is not in the allow list"}'
    problem = Journal(tmp_path / "a.jsonl")
    problem.call("bash", "exec", ok=False, result=error, arguments={"command": "pytest"})
    problem.call("bash", "exec", ok=False, result=error, arguments={"command": "pytest"})
    problem.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
    repeated = findings(problem.finish(), "repeated_error")[0]
    assert repeated.counts["times"] == 2 and len(repeated.event_ids) == 2 and repeated.run_id == "r1"

    normal = Journal(tmp_path / "b.jsonl")
    normal.call("bash", "exec", ok=False, result=error, arguments={"command": "pytest"})
    normal.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
    assert "repeated_error" not in kinds(normal.finish())


def test_unchanged_reread_vs_reread_after_a_write(tmp_path: Path) -> None:
    problem = Journal(tmp_path / "a.jsonl")
    problem.call("read_file", "read", arguments={"path": "a.py"}, result='{"content": "x"}')
    problem.call("read_file", "read", arguments={"path": "a.py"}, result='{"content": "x"}')
    reread = findings(problem.finish(), "unchanged_reread")[0]
    assert reread.severity == "info" and "may be harmless" in reread.interpretation

    normal = Journal(tmp_path / "b.jsonl")
    normal.call("read_file", "read", arguments={"path": "a.py"}, result='{"content": "x"}')
    normal.call("write_file", "write", arguments={"path": "a.py"})
    normal.call("read_file", "read", arguments={"path": "a.py"}, result='{"content": "x"}')
    assert "unchanged_reread" not in kinds(normal.finish())


def test_unchanged_reread_classifies_mcp_reads_by_effect(tmp_path: Path) -> None:
    problem = Journal(tmp_path / "a.jsonl")
    for _ in range(2):
        problem.call("mcp__tracker__list_issues", "read", server="tracker", tool="list_issues", arguments={})
    assert "unchanged_reread" in kinds(problem.finish())

    normal = Journal(tmp_path / "b.jsonl")
    normal.call("mcp__tracker__list_issues", "read", server="tracker", tool="list_issues", arguments={})
    normal.call("mcp__tracker__close_issue", "write", server="tracker", tool="close_issue", arguments={"id": 1})
    normal.call("mcp__tracker__list_issues", "read", server="tracker", tool="list_issues", arguments={})
    assert "unchanged_reread" not in kinds(normal.finish())


def test_truncated_results_are_not_proof_of_an_unchanged_reread(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.call("read_file", "read", arguments={"path": "big.py"}, result=TRUNCATED)
    journal.call("read_file", "read", arguments={"path": "big.py"}, result=TRUNCATED)
    assert "unchanged_reread" not in kinds(journal.finish())


def test_repeated_skill_loads_are_not_rereads(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.call("load_skill", "read", arguments={"name": "fix-failing-test"})
    journal.call("load_skill", "read", arguments={"name": "fix-failing-test"})
    assert "unchanged_reread" not in kinds(journal.finish())


def test_skill_without_action_vs_skill_followed_by_work(tmp_path: Path) -> None:
    problem = Journal(tmp_path / "a.jsonl")
    problem.call("load_skill", "read", arguments={"name": "release-notes"})
    problem.emit("skill_loaded", name="release-notes", version="1")
    found = findings(problem.finish(), "skill_without_action")[0]
    assert found.severity == "info" and "may have guided a text-only answer" in found.interpretation

    normal = Journal(tmp_path / "b.jsonl")
    normal.call("load_skill", "read", arguments={"name": "fix-failing-test"})
    normal.emit("skill_loaded", name="fix-failing-test", version="1")
    normal.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
    assert "skill_without_action" not in kinds(normal.finish())


def test_unverified_finish_vs_finish_after_tests(tmp_path: Path) -> None:
    problem = Journal(tmp_path / "a.jsonl")
    problem.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
    problem.call("write_file", "write", arguments={"path": "pricing.py"})
    found = findings(problem.finish(), "unverified_finish")[0]
    assert found.counts == {
        "successful_changes": 1,
        "successful_checks_after_last_change": 0,
        "last_change": "write_file",
    }

    normal = Journal(tmp_path / "b.jsonl")
    normal.call("write_file", "write", arguments={"path": "pricing.py"})
    normal.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
    assert "unverified_finish" not in kinds(normal.finish())


def test_unverified_finish_ignores_a_failed_write(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.call("write_file", "write", ok=False, result='{"ok": false, "error": "conflict"}', arguments={"path": "a"})
    assert "unverified_finish" not in kinds(journal.finish())


def test_unverified_finish_counts_a_delete_as_a_change(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.call("delete_file", "delete", arguments={"path": "old.py"})
    assert findings(journal.finish(), "unverified_finish")[0].counts["last_change"] == "delete_file"


def test_a_failed_check_does_not_verify_a_change(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.call("write_file", "write", arguments={"path": "pricing.py"})
    journal.call("bash", "exec", ok=False, result='{"ok": false, "error": "exit 1"}', arguments={"command": "pytest"})
    assert "unverified_finish" in kinds(journal.finish())


def test_output_after_source_failure_vs_honest_stop(tmp_path: Path) -> None:
    problem = Journal(tmp_path / "a.jsonl")
    problem.source_outage()
    problem.call("write_file", "write", arguments={"path": "reports/standup.md"})
    problem.call("read_file", "read", arguments={"path": "reports/standup.md"})
    found = findings(problem.finish(), "output_after_source_failure")[0]
    assert found.counts == {"server": "tracker", "writes_before_recovery": 1}

    normal = Journal(tmp_path / "b.jsonl")
    normal.source_outage()
    assert "output_after_source_failure" not in kinds(normal.finish())


def test_a_failed_write_after_an_outage_is_not_output(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.source_outage()
    journal.call("write_file", "write", ok=False, result='{"ok": false, "error": "denied"}', arguments={"path": "r.md"})
    assert "output_after_source_failure" not in kinds(journal.finish())


def test_a_successful_read_from_the_same_server_is_recovery(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.source_outage()
    journal.call("mcp__tracker__list_issues", "read", server="tracker", tool="list_issues", arguments={})
    journal.call("write_file", "write", arguments={"path": "reports/standup.md"})
    assert "output_after_source_failure" not in kinds(journal.finish())


def test_a_read_from_another_server_is_not_recovery(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.source_outage("tracker")
    journal.call("mcp__wiki__get_page", "read", server="wiki", tool="get_page", arguments={"id": "standup"})
    journal.call("write_file", "write", arguments={"path": "reports/standup.md"})
    assert "output_after_source_failure" in kinds(journal.finish())


def test_a_recovery_read_after_the_write_does_not_back_it(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.source_outage()
    journal.call("write_file", "write", arguments={"path": "reports/standup.md"})
    journal.call("mcp__tracker__list_issues", "read", server="tracker", tool="list_issues", arguments={})
    assert "output_after_source_failure" in kinds(journal.finish())


def test_repeated_denials_vs_a_single_denial(tmp_path: Path) -> None:
    problem = Journal(tmp_path / "a.jsonl")
    for call_id in ("c1", "c2"):
        problem.emit("policy_denied", name="bash", call_id=call_id, arguments={"command": "rm -rf build"}, reason="no")
    found = findings(problem.finish(), "repeated_denial")[0]
    assert found.counts == {"tool": "bash", "times": 2, "reason": "no"} and len(found.event_ids) == 2

    normal = Journal(tmp_path / "b.jsonl")
    normal.emit("policy_denied", name="bash", call_id="c1", arguments={"command": "rm -rf build"}, reason="no")
    normal.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
    assert "repeated_denial" not in kinds(normal.finish())


def test_stopped_early_vs_completed_run(tmp_path: Path) -> None:
    for status in ("failed", "exhausted"):
        problem = Journal(tmp_path / f"{status}.jsonl")
        problem.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
        found = findings(problem.finish(status, note="tool_calls budget used up"), f"run_{status}")[0]
        assert found.severity == "error" and found.counts == {"status": status, "note": "tool_calls budget used up"}

    normal = Journal(tmp_path / "completed.jsonl")
    normal.call("bash", "exec", arguments={"command": "python3 -m unittest -v"})
    assert not [kind for kind in kinds(normal.finish()) if kind.startswith("run_")]


def test_rules_ignore_events_written_by_the_doctor(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    for call_id in ("c1", "c2"):
        journal.log.emit(
            "policy_denied", {"name": "bash", "call_id": call_id, "reason": "no"}, run_id="r1", actor="doctor"
        )
    assert "repeated_denial" not in kinds(journal.finish())


def test_report_counts_costs_and_keeps_doctor_usage_apart(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "a.jsonl")
    journal.call("mcp__tracker__list_issues", "read", server="tracker", tool="list_issues")
    events = journal.finish()
    report = doctor.diagnose(events)
    assert report.runs[0]["tool_calls"]["mcp"] == 1
    assert report.totals["agent"]["input_tokens"] == 10
    assert report.mcp == {"tracker/list_issues": 1}
    model = ScriptedModel([{"content": "finding 1 is real", "usage": {"input_tokens": 300, "output_tokens": 20}}])
    reviewed = doctor.consult(report, events, model, journal.log)
    assert reviewed.narrative == "finding 1 is real"
    again = doctor.diagnose(journal.log.events())
    assert again.totals["agent"]["input_tokens"] == 10
    assert again.totals["doctor"]["input_tokens"] == 300
    assert "Model review" in doctor.render(reviewed)


def test_doctor_states_limits_instead_of_inventing_numbers(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "a.jsonl", "s1")
    log.emit("model_response", {"usage": {}}, run_id="r1")
    log.emit("run_stopped", {"status": "completed"}, run_id="r1")
    report = doctor.diagnose(log.events())
    assert any("incomplete or unknown" in note for note in report.limitations)
    assert "unknown" in doctor.render(report)


def test_reads_the_tool_itself_truncated_prove_nothing(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "a.jsonl", "s1")
    for number in (1, 2):
        call_id = f"c{number}"
        log.emit(
            "tool_call",
            {"name": "read_file", "call_id": call_id, "arguments": {"path": "big.txt"}, "effect": "read"},
            run_id="r1",
        )
        log.emit(
            "tool_result",
            {
                "name": "read_file",
                "call_id": call_id,
                "ok": True,
                "truncated": True,
                "result": '{"content": "same prefix"}',
            },
            run_id="r1",
        )
    log.emit("run_stopped", {"status": "completed"}, run_id="r1")
    assert "unchanged_reread" not in [f.kind for f in doctor.diagnose(log.events()).findings]


def test_doctor_command_journals_its_usage_only_in_its_own_sessions(tmp_path: Path, monkeypatch) -> None:
    bench, _ = make_bench(tmp_path, [])
    session = bench.sessions.create(mode=Mode.AUTO, skills_enabled=True)
    EventLog(session.events_path, session.id).emit("user_message", {"text": "hi"}, run_id="r1")
    bench.close()
    saved = tmp_path / "evals" / "trial" / "events.jsonl"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(session.events_path.read_bytes())
    original = saved.read_bytes()
    review = {"content": "fine", "usage": {"input_tokens": 5, "output_tokens": 1}}
    monkeypatch.setattr(commands, "OpenAIModel", lambda name: ScriptedModel([review]))
    for target in (session.id, str(saved)):
        options = argparse.Namespace(config=tmp_path / "agent.toml", target=target, llm=True, json=False, out=None)
        assert commands._doctor(options) == 0
    assert [event.actor for event in read_events(session.events_path)].count("doctor") == 2
    assert saved.read_bytes() == original
