import json
import shutil
import threading
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from codeagent.config import load_config
from codeagent.market.updater import GateDecision
from codeagent.skills import directory_digest
from codeagent.ui.stream import Listener, Message

from .support import FIXED_ORDER, ROOT, RecordingModel, call, final, reply
from .ui_support import (
    API_KEY,
    WAIT_SECONDS,
    Recorded,
    event_types,
    local_client,
    scripted_app,
    wait_for,
)


@pytest.fixture
def secret_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", API_KEY)


@pytest.fixture
def dialog(tmp_path: Path, secret_env: None) -> Iterator[tuple[Recorded, Listener, RecordingModel, Path]]:
    steps = [
        reply({"id": "c1", "name": "load_skill", "arguments": {"name": "fix-failing-test"}}),
        reply(call("c2", "write_file", path="order.py", content=FIXED_ORDER)),
        final("Fixed the discount."),
    ]
    app, model = scripted_app(tmp_path, steps)
    with local_client(app) as client:
        listener = app.state.ui.broadcaster.listen()
        yield Recorded(client), listener, model, tmp_path
        listener.close()


def test_dialog_streams_events_stops_for_approval_and_continues(dialog) -> None:
    client, listener, _, root = dialog
    session = client.post("/api/sessions", json={"mode": "safe", "skills_enabled": True}).json()
    assert (session["mode"], session["skills_enabled"]) == ("safe", True)

    seen: list[Message] = []
    sent = client.post(f"/api/sessions/{session['id']}/messages", json={"text": f"fix the tests, key {API_KEY}"})
    assert sent.status_code == 202
    turn = wait_for(listener, "turn", seen).data
    assert turn["status"] == "awaiting_approval"
    assert turn["pending"]["name"] == "write_file"
    assert {"skills_discovered", "skill_loaded", "tool_call", "approval_requested"} <= set(event_types(seen))

    detail = client.get(f"/api/sessions/{session['id']}").json()
    assert detail["attention"] == "approval"
    assert detail["pending"]["arguments"]["path"] == "order.py"

    approved = client.post(f"/api/sessions/{session['id']}/runs/{turn['run_id']}/decision", json={"approve": True})
    assert approved.status_code == 202
    turn = wait_for(listener, "turn", seen).data
    assert turn["status"] == "completed"
    assert (root / "workspace" / "order.py").read_text(encoding="utf-8") == FIXED_ORDER
    assert "approval_decided" in event_types(seen)

    history = client.get(f"/api/sessions/{session['id']}/events").json()
    assert [e["type"] for e in history].count("tool_call") == 2
    assert client.get(f"/api/sessions/{session['id']}").json()["attention"] == "ready"
    listed = client.get("/api/sessions").json()
    assert listed[0]["id"] == session["id"] and listed[0]["last_status"] == "completed"

    stats = client.get(f"/api/sessions/{session['id']}/stats").json()
    assert stats["totals"]["tool_calls"]["write_file"] == 1
    assert stats["totals"]["skill_loads"] == {"fix-failing-test": 1}
    assert stats["runs"][0]["usage"]["coverage"] in {"unknown", "partial", "complete"}
    assert stats["runs"][0]["approvals"]

    settled = client.get(f"/api/sessions/{session['id']}/runs/{turn['run_id']}/interruption")
    assert settled.status_code == 400

    report = client.get(f"/api/sessions/{session['id']}/doctor").json()
    assert report["report"]["session_id"] == session["id"]
    assert report["report"]["runs"][0]["status"] == "completed"

    assert all(API_KEY not in body for body in client.bodies)
    assert all(API_KEY not in message.sse() for message in seen)


def test_denial_reason_reaches_the_journal_and_busy_actions_are_refused(dialog) -> None:
    client, listener, _, _ = dialog
    session = client.post("/api/sessions", json={"mode": "safe"}).json()
    seen: list[Message] = []
    client.post(f"/api/sessions/{session['id']}/messages", json={"text": "fix it"})
    turn = wait_for(listener, "turn", seen).data
    second = client.post(f"/api/sessions/{session['id']}/messages", json={"text": "again"})
    assert second.status_code == 202
    failure = wait_for(listener, "failure", seen).data
    assert "settle it" in failure["error"]

    client.post(
        f"/api/sessions/{session['id']}/runs/{turn['run_id']}/decision",
        json={"approve": False, "reason": "not now"},
    )
    wait_for(listener, "turn", seen)
    decided = [m.data["data"] for m in seen if m.kind == "event" and m.data["type"] == "approval_decided"]
    assert decided[-1]["approved"] is False and decided[-1]["reason"] == "not now"


def test_settings_are_saved_to_agent_toml_and_secrets_are_refused(dialog) -> None:
    client, _, _, root = dialog
    view = client.get("/api/settings").json()
    assert view["secrets"] == {"openai_api_key_set": True}
    assert view["agent"]["mode"] == "auto"

    saved = client.put("/api/settings", json={"mode": "safe", "model": "openai/test-model"})
    assert saved.status_code == 200 and saved.json()["applied"] == "now"
    data = tomllib.loads((root / "agent.toml").read_text(encoding="utf-8"))
    assert data["agent"]["mode"] == "safe" and data["model"]["name"] == "openai/test-model"
    assert load_config(root / "agent.toml").mode.value == "safe"
    assert client.get("/api/status").json()["default_mode"] == "safe"

    toggled = client.post("/api/skills/release-notes/enabled", json={"enabled": False})
    assert toggled.status_code == 200
    assert load_config(root / "agent.toml").disabled_skills == ("release-notes",)
    skills = {item["name"]: item for item in client.get("/api/skills").json()["skills"]}
    assert skills["release-notes"]["enabled"] is False and skills["fix-failing-test"]["enabled"] is True

    before = (root / "agent.toml").read_text(encoding="utf-8")
    assert client.put("/api/settings", json={"model": API_KEY}).status_code == 400
    leaky = {"name": "leaky", "command": "echo", "env": {"SERVICE_TOKEN": "abcdefgh12345"}}
    assert client.post("/api/mcp/servers", json=leaky).status_code == 400
    assert client.post("/api/mcp/servers", json={"name": "bad name!", "command": "echo"}).status_code == 400
    assert (root / "agent.toml").read_text(encoding="utf-8") == before
    assert all(API_KEY not in body for body in client.bodies)


def test_mcp_servers_list_and_toggle(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()], mcp=True)
    with local_client(app) as client:
        servers = client.get("/api/mcp").json()["servers"]
        tracker = next(server for server in servers if server["name"] == "tracker")
        assert tracker["state"] == "ready"
        assert {"list_issues", "get_issue"} <= {tool["name"] for tool in tracker["tools"]}

        off = client.post("/api/mcp/servers/tracker/enabled", json={"enabled": False}).json()
        assert off["applied"] == "now"
        assert next(s for s in off["servers"] if s["name"] == "tracker")["state"] == "disabled"
        assert load_config(tmp_path / "agent.toml").servers[0].enabled is False

        on = client.post("/api/mcp/servers/tracker/enabled", json={"enabled": True}).json()
        assert next(s for s in on["servers"] if s["name"] == "tracker")["state"] == "ready"

        added = client.post(
            "/api/mcp/servers",
            json={"name": "spare", "command": "{python}", "args": ["-c", "pass"], "timeout_seconds": 3},
        )
        assert added.status_code == 201
        assert {s["name"] for s in added.json()["servers"]} == {"tracker", "spare"}


def test_market_check_install_and_rollback(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()])
    market = tmp_path / "demo-market"
    shutil.copytree(ROOT / "examples" / "market-v1", market)
    with local_client(app) as client:
        added = client.post(
            "/api/market/sources",
            json={"name": "demo", "location": str(market), "auto_update": True, "check": True},
        )
        assert added.status_code == 201
        assert client.post("/api/market/check", json={}).json()["results"][0]["result"] == "ok"
        offered = client.get("/api/market/search").json()
        assert {"release-notes", "tracker-report"} <= {item["name"] for item in offered}
        installed = client.post("/api/market/install", json={"name": "tracker-report"}).json()
        first = installed["version"]

        shutil.rmtree(market)
        shutil.copytree(ROOT / "examples" / "market-v2", market)
        result = client.post("/api/market/check").json()["results"][0]
        assert [update["name"] for update in result["updates"]] == ["tracker-report"]
        versions = [item["version"] for item in client.get("/api/skills/tracker-report/versions").json()]
        assert first in versions and len(versions) == 2

        rolled = client.post("/api/skills/tracker-report/rollback").json()
        assert rolled["version"] == first
        history = client.get("/api/market/updates").json()["history"]
        assert {"skill_installed", "skill_updated", "skill_rolled_back"} <= {item["type"] for item in history}

        source = client.put("/api/market/sources/demo", json={"auto_update": False, "interval_minutes": 5}).json()
        assert source["saved"] is True
        data = tomllib.loads((tmp_path / "agent.toml").read_text(encoding="utf-8"))
        assert data["market"]["sources"][0]["auto_update"] is False
        assert data["market"]["sources"][0]["interval_minutes"] == 5


def test_page_and_stream_are_served(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()])
    with local_client(app) as client:
        page = client.get("/")
        assert page.status_code == 200 and "<title>codeagent</title>" in page.text
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/style.css").status_code == 200
        status = client.get("/api/status").json()
        assert status["activity"] == "idle" and status["openai_api_key_set"] in (True, False)
        assert client.get("/api/sessions/s-missing").status_code == 404
        assert client.get("/api/evals").json() == {"suite": None, "results": [], "job": None}
        message = Message(1, "turn", {"status": "completed"})
        assert message.sse() == f"id: 1\nevent: turn\ndata: {json.dumps({'status': 'completed'})}\n\n"


def test_concurrent_saves_reach_the_process_in_file_order(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()])
    with local_client(app) as client:
        context = app.state.ui
        write = context.toml.update
        first_written, second_saved = threading.Event(), threading.Event()

        def write_then_stall_once(edit):
            config = write(edit)
            if not first_written.is_set():
                first_written.set()
                second_saved.wait(1.0)
            return config

        context.toml.update = write_then_stall_once

        def save(mode: str) -> None:
            assert client.put("/api/settings", json={"mode": mode}).status_code == 200

        first = threading.Thread(target=save, args=("safe",))
        first.start()
        assert first_written.wait(WAIT_SECONDS)
        second = threading.Thread(target=lambda: (save("auto"), second_saved.set()))
        second.start()
        first.join(WAIT_SECONDS)
        second.join(WAIT_SECONDS)
        assert load_config(tmp_path / "agent.toml").mode == context.host.config.mode


def test_manual_market_check_goes_through_the_scheduler(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()])
    market = tmp_path / "demo-market"
    shutil.copytree(ROOT / "examples" / "market-v1", market)
    with local_client(app) as client:
        client.post("/api/market/sources", json={"name": "demo", "location": str(market), "check": False})
        scheduler = app.state.ui.host._bench.scheduler
        scheduled = scheduler.check_now
        calls: list[str] = []
        scheduler.check_now = lambda: (calls.append("check_now"), scheduled())[1]
        results = client.post("/api/market/check", json={}).json()["results"]
    assert calls == ["check_now"] and results == []


def test_compare_names_versions_by_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    compared = []

    def recording_gate(config, progress, model_factory):
        return lambda candidate: compared.append(candidate) or GateDecision(True, "no regression")

    monkeypatch.setattr("codeagent.ui.eval_jobs.eval_gate", recording_gate)
    app, _ = scripted_app(tmp_path, [final()])
    market = tmp_path / "demo-market"
    shutil.copytree(ROOT / "examples" / "market-v1", market)
    with local_client(app) as client:
        client.post("/api/market/sources", json={"name": "demo", "location": str(market), "auto_update": True})
        client.post("/api/market/check")
        client.post("/api/market/install", json={"name": "tracker-report"})
        skill = market / "skills" / "tracker-report"
        with (skill / "SKILL.md").open("a", encoding="utf-8") as stream:
            stream.write("\nRepublished without a version bump.\n")
        catalog = json.loads((market / "marketplace.json").read_text(encoding="utf-8"))
        catalog["skills"][1]["sha256"] = directory_digest(skill)
        (market / "marketplace.json").write_text(json.dumps(catalog), encoding="utf-8")
        assert client.post("/api/market/check").json()["results"][0]["updates"]

        old, new = client.get("/api/skills/tracker-report/versions").json()
        assert old["version"] == new["version"] and old["sha256"] != new["sha256"]
        request = {"name": "tracker-report", "old_sha256": old["sha256"]}
        assert client.post("/api/market/compare", json={**request, "new_sha256": old["sha256"]}).status_code == 400
        assert client.post("/api/market/compare", json={**request, "new_sha256": "0" * 64}).status_code == 400
        assert client.post("/api/market/compare", json={**request, "new_sha256": new["sha256"]}).status_code == 202
        deadline = time.monotonic() + WAIT_SECONDS
        while client.get("/api/evals/job").json()["job"]["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
    assert [(c.old.sha256, c.new.sha256) for c in compared] == [(old["sha256"], new["sha256"])]


def test_mcp_reconnect_and_rename_respect_agent_toml(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()], mcp=True)
    with local_client(app) as client:
        client.post("/api/mcp/servers/tracker/enabled", json={"enabled": False})
        refused = client.post("/api/mcp/servers/tracker/reconnect")
        assert refused.status_code == 400 and "disabled" in refused.json()["error"]
        tracker = next(s for s in client.get("/api/mcp").json()["servers"] if s["name"] == "tracker")
        assert tracker["state"] == "disabled"

        spare = {"name": "spare", "command": "echo", "enabled": False}
        assert client.post("/api/mcp/servers", json=spare).status_code == 201
        renamed = client.put("/api/mcp/servers/spare", json={**spare, "name": "tracker"})
        assert renamed.status_code == 400 and "already exists" in renamed.json()["error"]
    servers = tomllib.loads((tmp_path / "agent.toml").read_text(encoding="utf-8"))["mcp"]["servers"]
    assert set(servers) == {"tracker", "spare"} and servers["tracker"]["command"] != "echo"
