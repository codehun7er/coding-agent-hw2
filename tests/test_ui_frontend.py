from pathlib import Path

import pytest

from codeagent.cli import main
from codeagent.market.updater import UpdateOutcome

from .support import final
from .ui_support import (
    API_KEY,
    LOCAL,
    local_client,
    run_js,
    scripted_app,
)


def test_api_refuses_foreign_hosts_cross_origin_writes_and_public_binds(tmp_path: Path, capsys) -> None:
    app, _ = scripted_app(tmp_path, [final()])
    with local_client(app) as client:
        for host in ("localhost:8765", "127.0.0.1", "[::1]:8765"):
            assert client.get("/api/status", headers={"Host": host}).status_code == 200
        for host in ("evil.example", "127.0.0.1.evil.example:8765", "localhost:80x"):
            assert client.get("/api/status", headers={"Host": host}).status_code == 403
        assert client.post("/api/sessions", json={}, headers={"X-Codeagent": ""}).status_code == 403
        foreign = client.post("/api/sessions", json={}, headers={"Origin": "http://evil.example"})
        assert foreign.status_code == 403 and "cross-origin" in foreign.json()["error"]
        assert client.post("/api/sessions", json={}, headers={"Origin": f"http://{LOCAL}"}).status_code == 201
        assert client.get("/").status_code == 200

    with pytest.raises(SystemExit) as exit_info:
        main(["ui", "--host", "0.0.0.0"])
    assert exit_info.value.code == 2 and "not a loopback address" in capsys.readouterr().err

    sent = run_js(
        {"lib.js": "api"},
        """let headers = null;
globalThis.fetch = async (path, options) => { headers = options.headers; return { ok: true, text: async () => "{}" }; };
await api("POST", "/api/sessions", {});
const result = headers;""",
    )
    assert sent["X-Codeagent"] == "1"


def test_validation_errors_do_not_echo_the_submitted_values(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()])
    with local_client(app) as client:
        refused = client.put("/api/settings", json={"gate_max_token_increase": API_KEY, "model": ["x"]})
    assert refused.status_code == 422
    assert API_KEY not in refused.text and '"input"' not in refused.text
    locations = [problem["loc"] for problem in refused.json()["detail"]]
    assert ["body", "gate_max_token_increase"] in locations and "gate_max_token_increase" in refused.json()["error"]


def test_update_history_shows_the_journal_outcome_and_reason() -> None:
    rendered = run_js(
        {"insight.js": "historyRow", "lib.js": "TONES"},
        """const result = {
  row: historyRow({ time: "t", type: "update_decided", name: "x", old_version: "1.0.0", new_version: "1.1.0",
                    outcome: "rejected", reason: "pass rate dropped" }),
  tones: Object.keys(TONES),
};""",
    )
    assert rendered["row"]["outcome"] == "rejected" and rendered["row"]["reason"] == "pass rate dropped"
    assert rendered["row"]["versions"] == "1.0.0 → 1.1.0"
    assert {outcome.value for outcome in UpdateOutcome} <= set(rendered["tones"])


def test_dialog_merges_history_with_live_events_and_resyncs_after_a_lost_stream() -> None:
    outcome = run_js(
        {"timeline.js": "SessionFeed, nextLink"},
        """const event = (id, session_id = "s1") => ({ id, session_id, type: "tool_call", data: {} });
const feed = new SessionFeed();
feed.begin("s1");
const buffered = [feed.receive(event("e3")), feed.receive(event("x1", "s2"))];
feed.load("s1", [event("e1"), event("e2"), event("e3")]);
const afterLoad = feed.events.map((e) => e.id);
const live = [feed.receive(event("e3")), feed.receive(event("e4"))];
feed.load("s1", [event("e1"), event("e2"), event("e3")]);
let link = "connecting";
const steps = ["open", "error", "error", "open", "open"].map((signal) => {
  const next = nextLink(link, signal);
  link = next.state;
  return next.resync;
});
const result = { buffered, afterLoad, live, afterResync: feed.events.map((e) => e.id), steps };""",
    )
    assert outcome["buffered"] == [False, False]
    assert outcome["afterLoad"] == ["e1", "e2", "e3"]
    assert outcome["live"] == [False, True]
    assert outcome["afterResync"] == ["e1", "e2", "e3", "e4"]
    assert outcome["steps"] == [False, False, False, True, False]


def test_model_review_is_a_guarded_write_and_origin_scheme_must_match(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final("hello")])
    with local_client(app) as client:
        session = client.post("/api/sessions", json={"mode": "safe"}).json()["id"]
        assert client.get(f"/api/sessions/{session}/doctor").status_code == 200
        assert client.get(f"/api/sessions/{session}/doctor?review=true").json()["report"]["narrative"] == ""
        assert client.post(f"/api/sessions/{session}/doctor/review", headers={"X-Codeagent": ""}).status_code == 403
        other_scheme = client.post("/api/sessions", json={}, headers={"Origin": f"https://{LOCAL}"})
        assert other_scheme.status_code == 403


def test_validation_locations_stop_at_the_field_name(tmp_path: Path) -> None:
    app, _ = scripted_app(tmp_path, [final()])
    with local_client(app) as client:
        response = client.post("/api/mcp/servers", json={"name": "x", "command": "y", "env": {"SECRET_NAME_KEY": 5}})
        assert response.status_code in (400, 422)
        assert "SECRET_NAME_KEY" not in response.text
