import json
from pathlib import Path

from codeagent.mcp_hub import ServerState
from codeagent.policy import Action, Decision, Effect
from codeagent.records import Mode, RunStatus
from codeagent.settings import load_settings

from .bench import make_bench
from .support import call, final, reply


def events_of(agent, kind: str) -> list[dict]:
    return [event.data for event in agent.events.events() if event.type == kind]


def test_tools_come_from_the_server_and_calls_are_logged(tmp_path: Path) -> None:
    steps = [reply(call("c1", "mcp__tracker__list_issues", status="closed")), final("two closed")]
    bench, model = make_bench(tmp_path, steps, mcp=True)
    agent = bench.agent(bench.session())
    turn = agent.send("which issues are closed?")
    assert turn.run.status is RunStatus.COMPLETED
    assert {"mcp__tracker__list_issues", "mcp__tracker__get_issue"} <= set(model.offered[0])
    call_event = events_of(agent, "tool_call")[0]
    assert (call_event["server"], call_event["tool"], call_event["arguments"]) == (
        "tracker",
        "list_issues",
        {"status": "closed"},
    )
    result = json.loads(events_of(agent, "tool_result")[0]["result"])
    assert json.loads(result["content"])["count"] == 2
    bench.close()


def test_tool_error_reaches_the_model_and_the_journal(tmp_path: Path) -> None:
    steps = [reply(call("c1", "mcp__tracker__get_issue", issue_id="NOPE")), final("not found")]
    bench, _ = make_bench(tmp_path, steps, mcp=True)
    agent = bench.agent(bench.session())
    turn = agent.send("show NOPE")
    tool_message = next(m for m in bench.store.messages(turn.run.id) if m["role"] == "tool")
    assert "no issue with id NOPE" in tool_message["content"]
    assert events_of(agent, "mcp_error")[0]["kind"] == "tool"
    bench.close()


def test_timeout_is_reported_and_the_run_goes_on(tmp_path: Path) -> None:
    steps = [reply(call("c1", "mcp__tracker__list_issues")), final("tracker unavailable")]
    bench, _ = make_bench(
        tmp_path, steps, mcp=True, timeout=1, tracker_env={"TRACKER_FAULT": "timeout", "TRACKER_HANG_SECONDS": "5"}
    )
    agent = bench.agent(bench.session())
    turn = agent.send("report")
    assert turn.run.status is RunStatus.COMPLETED
    assert events_of(agent, "mcp_error")[0]["kind"] == "timeout"
    assert "did not answer" in events_of(agent, "tool_error")[0]["result"]
    bench.close()


def test_server_that_fails_to_start_is_skipped(tmp_path: Path) -> None:
    bench, model = make_bench(tmp_path, [final("no tracker")], mcp=True, tracker_env={"TRACKER_FAULT": "crash"})
    assert bench.hub.status("tracker").state is ServerState.FAILED
    agent = bench.agent(bench.session())
    agent.send("hello")
    assert not any(name.startswith("mcp__") for name in model.offered[0])
    assert events_of(agent, "mcp_status")[0]["state"] == "failed"
    bench.close()


def test_write_tool_needs_approval_in_safe_mode(tmp_path: Path) -> None:
    steps = [
        reply(call("c1", "mcp__tracker__update_issue_status", issue_id="SHOP-1", status="closed")),
        final("kept open"),
    ]
    bench, _ = make_bench(tmp_path, steps, mcp=True)
    agent = bench.agent(bench.session(mode=Mode.SAFE))
    turn = agent.send("close SHOP-1")
    assert turn.pending is not None and turn.pending.name == "mcp__tracker__update_issue_status"
    agent.decide(turn.run.id, approve=False, reason="no")
    data = json.loads((tmp_path / "tracker.json").read_text(encoding="utf-8"))
    assert next(issue for issue in data["issues"] if issue["id"] == "SHOP-1")["status"] == "open"
    assert events_of(agent, "approval_requested")[0]["name"] == "mcp__tracker__update_issue_status"
    bench.close()


def test_tool_missing_from_policy_is_not_offered_and_its_call_is_a_logged_refusal(tmp_path: Path) -> None:
    policy = '[tools]\nread = ["load_skill"]\n[mcp.tracker]\nread = ["list_issues"]\n'
    steps = [
        reply(call("c1", "mcp__tracker__update_issue_status", issue_id="SHOP-1", status="closed")),
        final("denied"),
    ]
    bench, model = make_bench(tmp_path, steps, mcp=True, extra_policy=policy)
    agent = bench.agent(bench.session())
    turn = agent.send("close SHOP-1")
    assert "mcp__tracker__update_issue_status" not in model.offered[0]
    withheld = events_of(agent, "mcp_tools_withheld")[0]["tools"]
    assert withheld["mcp__tracker__update_issue_status"] == "not granted by policy"
    denied = events_of(agent, "policy_denied")[0]
    assert denied["call_id"] == "c1" and denied["arguments"] == {"issue_id": "SHOP-1", "status": "closed"}
    tool_message = next(m for m in bench.store.messages(turn.run.id) if m["role"] == "tool")
    assert "not granted by policy" in tool_message["content"]
    assert all(event.run_id == turn.run.id for event in agent.events.events() if event.type == "mcp_tools_withheld")
    bench.close()


def test_server_that_says_a_tool_writes_overrides_a_read_grant(tmp_path: Path) -> None:
    from codeagent.mcp_hub import McpHub, RemoteTool, ServerState, _Connection

    bench, _ = make_bench(tmp_path, [final("x")])
    policy = load_settings(bench.config.policy, bench.config.workspace).policy
    hub = McpHub(None)
    connection = _Connection(bench.config.servers[0], state=ServerState.READY)
    connection.tools = (
        RemoteTool("tracker", "list_issues", "", {"type": "object"}, read_only=False),
        RemoteTool("tracker", "get_issue", "", {"type": "object"}, read_only=True),
    )
    hub._connections["tracker"] = connection
    offered, withheld = hub.runtime_tools(policy)
    assert [tool.name for tool in offered] == ["mcp__tracker__get_issue"]
    assert "not read-only" in withheld["mcp__tracker__list_issues"]
    hub.close()
    bench.close()


def test_stdio_server_gets_an_exact_environment(tmp_path: Path, monkeypatch) -> None:
    import sys

    from codeagent.config import ServerConfig
    from codeagent.mcp_hub import McpHub

    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak-0000000000")
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, os\n"
        "from mcp.server.mcpserver import MCPServer\n"
        "server = MCPServer('probe')\n"
        "@server.tool()\n"
        "def environment() -> str:\n"
        "    return json.dumps(dict(os.environ))\n"
        "server.run('stdio')\n",
        encoding="utf-8",
    )
    hub = McpHub(tmp_path / "logs")
    hub.connect(ServerConfig("probe", command=sys.executable, args=(str(probe),), env={"EXTRA": "1"}, cwd=tmp_path))
    seen = json.loads(json.loads(hub.call("probe", "environment", {}).render())["content"])
    hub.close()
    assert "OPENAI_API_KEY" not in seen and seen["EXTRA"] == "1"
    assert seen["HOME"].startswith(str(tmp_path)) and seen["USER"] == "mcp"


def test_server_names_cannot_make_tool_names_ambiguous(tmp_path: Path) -> None:
    import pytest

    from codeagent.policy import ConfigError
    from codeagent.settings import check_server_name

    for name in ("a__b", "__x", "bad name"):
        with pytest.raises(ConfigError):
            check_server_name(name)
    check_server_name("tracker_v2")


def test_policy_effect_mismatch_is_denied(tmp_path: Path) -> None:
    bench, _ = make_bench(tmp_path, [final("x")])
    policy = load_settings(bench.config.policy, bench.config.workspace).policy
    verdict = policy.check(Action(Effect.READ, tool="mcp__tracker__update_issue_status"), Mode.AUTO, planning=False)
    assert verdict.decision is Decision.DENY
    allowed = policy.check(Action(Effect.WRITE, tool="mcp__tracker__update_issue_status"), Mode.SAFE, planning=False)
    assert allowed.decision is Decision.CONFIRM
    unknown = policy.check(Action(Effect.READ, tool="mcp__other__anything"), Mode.AUTO, planning=False)
    assert unknown.decision is Decision.DENY
    bench.close()
