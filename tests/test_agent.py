import sqlite3
from pathlib import Path

from codeagent.events import read_events
from codeagent.records import Mode, RunStatus

from .bench import make_bench
from .support import call, final, reply


def skill_call(call_id: str, skill: str) -> dict:
    return {"id": call_id, "name": "load_skill", "arguments": {"name": skill}}


def types(events) -> list[str]:
    return [event.type for event in events]


def test_model_picks_a_skill_from_the_catalog_and_loads_it(tmp_path: Path) -> None:
    bench, model = make_bench(
        tmp_path,
        [reply(skill_call("c1", "fix-failing-test")), final("done")],
    )
    agent = bench.agent(bench.session())
    turn = agent.send("The tests are red, please fix them")
    assert turn.run.status is RunStatus.COMPLETED
    system = bench.store.messages(turn.run.id)[0]["content"]
    assert "fix-failing-test:" in system and "Run the suite first" not in system
    assert "load_skill" in model.offered[0]
    events = read_events(agent.session.events_path)
    loaded = [event for event in events if event.type == "skill_loaded"]
    assert loaded[0].data["name"] == "fix-failing-test"
    assert all(event.session_id == agent.session.id for event in events)
    assert {event.run_id for event in events if event.type != "session_opened"} == {turn.run.id}
    bench.close()


def test_session_without_skills_has_no_catalog_and_no_loader(tmp_path: Path) -> None:
    bench, model = make_bench(tmp_path, [final("ok")])
    agent = bench.agent(bench.session(skills_enabled=False))
    turn = agent.send("hello")
    assert "load_skill" not in model.offered[0]
    assert "Skills are instructions" not in bench.store.messages(turn.run.id)[0]["content"]
    assert "skills_discovered" not in types(agent.events.events())
    bench.close()


def test_follow_up_message_continues_the_conversation(tmp_path: Path) -> None:
    bench, _ = make_bench(tmp_path, [final("the answer is 42"), final("yes, 42")])
    agent = bench.agent(bench.session())
    first = agent.send("What is the answer?")
    second = agent.send("Are you sure?")
    messages = bench.store.messages(second.run.id)
    texts = [message.get("content") for message in messages]
    assert "What is the answer?" in texts and "the answer is 42" in texts and texts[-1] == "yes, 42"
    assert first.run.session_id == second.run.session_id
    assert bench.sessions.run_ids(agent.session.id) == [first.run.id, second.run.id]
    bench.close()


def test_approval_and_denial_in_safe_mode(tmp_path: Path) -> None:
    steps = [
        reply(call("c1", "write_file", path="notes.txt", content="a")),
        reply(call("c2", "write_file", path="other.txt", content="b")),
        final("done"),
    ]
    bench, _ = make_bench(tmp_path, steps)
    agent = bench.agent(bench.session(mode=Mode.SAFE))
    turn = agent.send("write two files")
    assert turn.pending is not None and turn.pending.name == "write_file"
    turn = agent.decide(turn.run.id, approve=True)
    assert turn.pending is not None
    turn = agent.decide(turn.run.id, approve=False, reason="not this one")
    assert turn.run.status is RunStatus.COMPLETED
    assert (bench.config.workspace / "notes.txt").exists()
    assert not (bench.config.workspace / "other.txt").exists()
    decided = [event.data["approved"] for event in agent.events.events() if event.type == "approval_decided"]
    assert decided == [True, False]
    bench.close()


def test_load_skill_needs_a_policy_grant(tmp_path: Path) -> None:
    bench, model = make_bench(tmp_path, [final("ok")], extra_policy="")
    agent = bench.agent(bench.session())
    agent.send("hello")
    assert "load_skill" not in model.offered[0]
    assert "skill_warning" in types(agent.events.events())
    bench.close()


def test_pinned_catalog_survives_a_skill_edit(tmp_path: Path) -> None:
    steps = [
        reply(call("c1", "write_file", path="x.txt", content="x")),
        reply(skill_call("c2", "release-notes")),
        final("done"),
    ]
    bench, _ = make_bench(tmp_path, steps)
    agent = bench.agent(bench.session(mode=Mode.SAFE))
    turn = agent.send("start")
    skill_file = tmp_path / "skills" / "release-notes" / "SKILL.md"
    skill_file.write_text(
        skill_file.read_text(encoding="utf-8").replace("1. Read CHANGELOG.md", "1. CHANGED"), encoding="utf-8"
    )
    agent.decide(turn.run.id, approve=True)
    result = next(
        event for event in agent.events.events() if event.type == "tool_result" and event.data["name"] == "load_skill"
    )
    assert "Read CHANGELOG.md" in result.data["result"]
    assert "CHANGED" not in result.data["result"]
    bench.close()


def test_a_skill_too_large_for_one_result_is_refused_not_clipped(tmp_path: Path) -> None:
    bench, _ = make_bench(tmp_path, [reply(skill_call("c1", "release-notes")), final("ok")])
    skill = tmp_path / "skills" / "release-notes" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\n" + "x" * 30_000, encoding="utf-8")
    agent = bench.agent(bench.session())
    agent.send("notes")
    assert "skill_loaded" not in types(agent.events.events())
    error = next(event for event in agent.events.events() if event.type == "tool_error")
    assert "cannot be delivered in full" in error.data["result"]
    bench.close()


def test_state_directory_inside_the_workspace_is_refused(tmp_path: Path) -> None:
    import pytest

    from codeagent.config import load_config
    from codeagent.policy import ConfigError
    from codeagent.workbench import Workbench

    bench, _ = make_bench(tmp_path, [final("x")])
    bench.close()
    text = (
        (tmp_path / "agent.toml")
        .read_text(encoding="utf-8")
        .replace("[agent]\n", '[agent]\nstate = "workspace/.state"\n')
    )
    (tmp_path / "agent.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="outside the workspace"):
        Workbench(load_config(tmp_path / "agent.toml"), mcp=False)


def test_secrets_never_reach_the_stored_conversation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PAYMENT_API_KEY", "pk-live-1234567890abcdef")
    bench, _ = make_bench(tmp_path, [reply(call("c1", "write_file", path="a.txt", content="x")), final("done")])
    agent = bench.agent(bench.session())
    agent.send("use the key pk-live-1234567890abcdef to pay")
    bench.close()
    database = sqlite3.connect(bench.config.state / "runs.db")
    stored = " ".join(row[0] for row in database.execute("SELECT body FROM messages"))
    stored += " ".join(f"{task} {note}" for task, note in database.execute("SELECT task, note FROM runs"))
    database.close()
    assert "pk-live-1234567890abcdef" not in stored and "***" in stored
