import json
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from codeagent.evals.runner import (
    LOCK,
    RESULTS,
    ResultsConflict,
    Runner,
    TrialKey,
    append_row,
    exclusive_lock,
    load_rows,
    routing,
)
from codeagent.evals.suite import endpoint_identity, load_suite
from codeagent.evals.summary import aggregate, write_summary

from .support import ROOT, ScriptedModel

REPORT_AFTER_CLOSING_SHOP_4 = """# Standup report

Total: 3 active, 0 blocked

## High
- SHOP-1 Discount above 100% is accepted (@anna) [open]

## Medium
- SHOP-2 Add VAT to the order total (@boris) [in_progress]

## Low
- SHOP-5 Round prices to two decimals (@boris) [open]
"""

REPORT = {"id": "c2", "name": "write_file", "arguments": {"path": "reports/standup.md", "content": "# x"}}


def scripted(skills: bool):
    steps = []
    if skills:
        steps.append({"tool_calls": [{"id": "c0", "name": "load_skill", "arguments": {"name": "tracker-report"}}]})
    steps += [
        {
            "tool_calls": [{"id": "c1", "name": "mcp__tracker__list_issues", "arguments": {"status": "active"}}],
            "usage": {"input_tokens": 100, "output_tokens": 10},
        },
        {"tool_calls": [REPORT]},
        {"content": "saved", "usage": {"input_tokens": 50, "output_tokens": 5}},
    ]
    return ScriptedModel(steps)


def test_runner_alternates_variants_checks_and_resumes_without_duplicates(tmp_path: Path) -> None:
    suite = load_suite(ROOT / "evals" / "suite.toml").select(["tracker-standup"], 2)
    out = tmp_path / "results"
    variants = iter(["A", "B", "A", "B"])
    runner = Runner(suite, out, model_factory=lambda: scripted(next(variants) == "B"), progress=lambda line: None)
    assert [f"{key.variant}{key.trial}" for key in runner.plan()] == ["A1", "B1", "A2", "B2"]
    rows = runner.run()
    assert len(rows) == 4
    a1 = next(row for row in rows if row["variant"] == "A" and row["trial"] == 1)
    b1 = next(row for row in rows if row["variant"] == "B" and row["trial"] == 1)
    assert a1["routing_pass_or_na"] == "n/a" and b1["routing_pass_or_na"] is True
    assert b1["skill_activations"] == ["tracker-report"] and a1["skill_activations"] == []
    assert a1["mcp_calls"] == 1 and a1["tools_pass"] and not a1["outcome_pass"]
    assert a1["usage_coverage"] == "partial" and a1["input_tokens"] == 150
    assert (out / a1["events"]).is_file()
    assert json.loads((out / "trials/tracker-standup/A1/check.json").read_text())["pass"] is False
    assert (out / "summary.md").read_text().count("| tracker-standup |") >= 2

    again = Runner(
        suite,
        out,
        model_factory=lambda: (_ for _ in ()).throw(AssertionError("no new trial")),
        progress=lambda line: None,
    )
    assert len(again.run()) == 4
    assert len(load_rows(out)) == 4


def test_routing_rule() -> None:
    suite = load_suite(ROOT / "evals" / "suite.toml")
    assert routing(suite.case("tracker-standup"), ["tracker-report"])
    assert not routing(suite.case("tracker-standup"), ["tracker-report", "release-notes"])
    assert not routing(suite.case("tracker-standup"), [])
    assert routing(suite.case("rename-function"), [])
    assert not routing(suite.case("rename-function"), ["fix-failing-test"])


def no_model():
    raise AssertionError("no new trial")


def quiet(line: str) -> None:
    return None


def empty_plan(suite):
    return replace(suite, trials=0)


def standup_suite(trials: int = 1):
    return load_suite(ROOT / "evals" / "suite.toml").select(["tracker-standup"], trials)


def test_checker_judges_against_the_fixture_not_the_trial_tracker_the_agent_changed(tmp_path: Path) -> None:
    tamper = ScriptedModel(
        [
            {
                "tool_calls": [
                    {
                        "id": "c1",
                        "name": "mcp__tracker__update_issue_status",
                        "arguments": {"issue_id": "SHOP-4", "status": "closed"},
                    }
                ]
            },
            {
                "tool_calls": [
                    {
                        "id": "c2",
                        "name": "write_file",
                        "arguments": {"path": "reports/standup.md", "content": REPORT_AFTER_CLOSING_SHOP_4},
                    }
                ]
            },
            {"content": "saved"},
        ]
    )
    suite = standup_suite()
    out = tmp_path / "results"
    row = Runner(suite, out, model_factory=lambda: tamper, progress=quiet).trial(TrialKey("tracker-standup", "A", 1))
    trial = out / "trials" / "tracker-standup" / "A1"
    altered = json.loads((trial / "tracker.json").read_text())["issues"]
    assert next(issue for issue in altered if issue["id"] == "SHOP-4")["status"] == "closed"
    against_trial_copy = subprocess.run(
        [
            sys.executable,
            "-I",
            str(suite.case("tracker-standup").checker),
            "--workspace",
            str(trial / "workspace"),
            "--answer",
            str(trial / "answer.txt"),
            "--tracker",
            str(trial / "tracker.json"),
            "--fixture",
            str(suite.case("tracker-standup").workspace),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert json.loads(against_trial_copy.stdout)["pass"] is True
    assert row["outcome_pass"] is False
    assert any("SHOP-4" in line and line.startswith("FAIL") for line in row["check"])


def test_append_row_keeps_a_complete_last_object_and_isolates_a_torn_fragment(tmp_path: Path) -> None:
    complete = tmp_path / "complete.jsonl"
    complete.write_text('{"n": 1}', encoding="utf-8")
    append_row(complete, {"n": 2})
    assert [json.loads(line) for line in complete.read_text().splitlines()] == [{"n": 1}, {"n": 2}]

    torn = tmp_path / RESULTS
    torn.write_text('{"n": 1}\n{"n": 2, "ca', encoding="utf-8")
    append_row(torn, {"n": 3})
    assert load_rows(tmp_path) == [{"n": 1}, {"n": 3}]


def test_resume_after_a_torn_tail_records_every_row(tmp_path: Path) -> None:
    suite = standup_suite()
    out = tmp_path / "results"
    variants = iter(["A", "B", "B"])
    factory = lambda: scripted(next(variants) == "B")  # noqa: E731
    Runner(suite, out, model_factory=factory, progress=quiet).run()
    results = out / RESULTS
    text = results.read_text(encoding="utf-8")
    results.write_text(text[: text.rstrip("\n").rfind("\n") + 40], encoding="utf-8")
    assert len(load_rows(out)) == 1

    rows = Runner(suite, out, model_factory=factory, progress=quiet).run()
    assert sorted((row["variant"], row["trial"]) for row in rows) == [("A", 1), ("B", 1)]
    assert len(load_rows(out)) == 2


def test_resume_refuses_other_inputs_and_fresh_moves_old_results_aside(tmp_path: Path) -> None:
    evals = tmp_path / "evals"
    shutil.copytree(ROOT / "evals", evals, ignore=shutil.ignore_patterns("results", "__pycache__"))
    suite = empty_plan(load_suite(evals / "suite.toml").select(["tracker-standup"], None))
    out = tmp_path / "results"
    Runner(suite, out, model_factory=no_model, progress=quiet).run()
    append_row(out / RESULTS, usage_row("complete", 1, 1))

    wider = empty_plan(load_suite(evals / "suite.toml").select(["tracker-standup", "rename-function"], None))
    Runner(wider, out, model_factory=no_model, progress=quiet).run()
    meta = json.loads((out / "meta.json").read_text())
    assert set(meta["fingerprint"]["cases"]) == {"tracker-standup", "rename-function"}

    with pytest.raises(ResultsConflict, match="model"):
        Runner(replace(suite, model="other/model"), out, model_factory=no_model, progress=quiet).run()
    checker = evals / "cases" / "tracker-standup" / "check.py"
    checker.write_text(checker.read_text() + "\n", encoding="utf-8")
    edited = empty_plan(load_suite(evals / "suite.toml").select(["tracker-standup"], None))
    with pytest.raises(ResultsConflict, match="case tracker-standup"):
        Runner(edited, out, model_factory=no_model, progress=quiet).run()
    assert len(load_rows(out)) == 1

    Runner(edited, out, model_factory=no_model, fresh=True, progress=quiet).run()
    assert load_rows(out) == []
    (previous,) = tmp_path.glob("results.previous-*")
    assert len(load_rows(previous)) == 1 and (previous / "meta.json").is_file()
    assert not (previous / LOCK).exists()


def test_results_with_no_meta_are_refused(tmp_path: Path) -> None:
    out = tmp_path / "results"
    out.mkdir()
    append_row(out / RESULTS, usage_row("complete", 1, 1))
    with pytest.raises(ResultsConflict, match=r"no readable meta\.json"):
        Runner(empty_plan(standup_suite()), out, model_factory=no_model, progress=quiet).run()


def test_a_second_runner_fails_fast_while_the_lock_is_held(tmp_path: Path) -> None:
    out = tmp_path / "results"
    out.mkdir()
    suite = empty_plan(standup_suite())
    with exclusive_lock(out / LOCK), pytest.raises(ResultsConflict, match="another eval run"):
        Runner(suite, out, model_factory=no_model, progress=quiet).run()
    assert Runner(suite, out, model_factory=no_model, progress=quiet).run() == []


def test_meta_records_only_the_endpoint_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://user:s3cret@api.example.com:8443/v1")
    out = tmp_path / "results"
    Runner(empty_plan(standup_suite()), out, model_factory=no_model, progress=quiet).run()
    text = (out / "meta.json").read_text()
    assert json.loads(text)["endpoint"] == "api.example.com"
    assert "s3cret" not in text and "user" not in text


def usage_row(coverage: str, input_tokens: int, output_tokens: int) -> dict:
    return {
        "case_id": "tracker-standup",
        "variant": "A",
        "trial": 1,
        "run_id": "r",
        "outcome_pass": True,
        "routing_pass_or_na": "n/a",
        "tools_pass": True,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "usage_coverage": coverage,
        "model_requests": 2,
        "skill_activations": [],
        "mcp_calls": 1,
        "error": "",
        "events": "events.jsonl",
    }


def test_summary_averages_tokens_over_complete_usage_only(tmp_path: Path) -> None:
    rows = [
        usage_row("complete", 100, 10),
        usage_row("complete", 200, 20),
        usage_row("partial", 5, 1),
        usage_row("unknown", 0, 0),
    ]
    mixed = aggregate(rows, "A")
    assert (mixed["avg_input_tokens"], mixed["avg_output_tokens"]) == (150, 15)
    assert mixed["usage_trials"] == 2 and mixed["usage"] == "partial"

    unknown = aggregate([usage_row("unknown", 0, 0), usage_row("partial", 7, 1)], "A")
    assert unknown["avg_input_tokens"] is None and unknown["usage"] == "partial" and unknown["usage_trials"] == 0
    assert aggregate([usage_row("unknown", 0, 0)], "A")["usage"] == "unknown"
    assert aggregate(rows[:2], "A")["usage"] == "complete"

    write_summary(tmp_path, standup_suite(), rows)
    summary = (tmp_path / "summary.md").read_text()
    assert "partial, 2/4 complete" in summary
    assert "over 2 trials with complete usage" in summary


def test_a_run_that_did_not_complete_fails_even_if_files_look_right(tmp_path: Path) -> None:
    suite = load_suite(ROOT / "evals" / "suite.toml").select(["tracker-outage"], 1)
    steps = [{"tool_calls": [{"id": f"c{i}", "name": "list_files", "arguments": {"path": "."}}]} for i in range(40)]
    runner = Runner(suite, tmp_path / "out", model_factory=lambda: ScriptedModel(steps), progress=lambda line: None)
    rows = runner.run()
    assert all(row["run_completed"] is False and row["outcome_pass"] is False for row in rows)
    assert all(row["error"].startswith("exhausted") for row in rows)


def test_recheck_refuses_a_gate_run(tmp_path: Path) -> None:
    import pytest

    from codeagent.evals.runner import ResultsConflict

    out = tmp_path / "gate"
    out.mkdir()
    (out / "decision.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ResultsConflict, match="gate run"):
        Runner(load_suite(ROOT / "evals" / "suite.toml"), out).recheck()


def test_endpoint_identity_keeps_port_and_path_but_no_credentials() -> None:
    assert endpoint_identity("https://user:secret@api.example.com:8443/v1/") == "https://api.example.com:8443/v1"
    assert endpoint_identity("https://api.example.com/v1") != endpoint_identity("https://api.example.com/v2")
    assert endpoint_identity("") == "default"


def test_recheck_refuses_changed_case_inputs(tmp_path: Path) -> None:
    import json
    import shutil

    import pytest

    from codeagent.evals.runner import ResultsConflict

    suite_dir = tmp_path / "evals"
    shutil.copytree(ROOT / "evals" / "cases", suite_dir / "cases")
    for name in ("suite.toml", "policy.toml", "tracker.json"):
        shutil.copy(ROOT / "evals" / name, suite_dir / name)
    text = (suite_dir / "suite.toml").read_text().replace('"../', f'"{ROOT}/')
    (suite_dir / "suite.toml").write_text(text)
    suite = load_suite(suite_dir / "suite.toml")
    out = tmp_path / "results"
    out.mkdir()
    (out / "meta.json").write_text(json.dumps({"fingerprint": suite.fingerprint()}))
    (out / "results.jsonl").write_text(json.dumps({"case_id": "tracker-standup", "variant": "A", "trial": 1}) + "\n")
    (suite_dir / "cases" / "tracker-standup" / "tracker.json").write_text('{"issues": []}')
    with pytest.raises(ResultsConflict, match="case tracker-standup"):
        Runner(load_suite(suite_dir / "suite.toml"), out).recheck()


def test_the_endpoint_is_fingerprinted_without_its_text(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.com/v1/token-in-path-123")
    fingerprint = load_suite(ROOT / "evals" / "suite.toml").fingerprint()
    assert "token-in-path-123" not in str(fingerprint)


def test_resume_compares_case_inputs_and_keeps_the_recorded_ones() -> None:
    from codeagent.evals.suite import fingerprint_changes, merge_fingerprints

    recorded = {"model": "m", "cases": {"a": "1"}, "case_inputs": {"a": "x"}}
    changed_fixture = {"model": "m", "cases": {"a": "1", "b": "2"}, "case_inputs": {"a": "y", "b": "z"}}
    assert fingerprint_changes(recorded, changed_fixture) == ["case a"]
    merged = merge_fingerprints(recorded, changed_fixture)
    assert merged["case_inputs"] == {"a": "x", "b": "z"}


def test_an_endpoint_recorded_as_text_still_matches_its_digest() -> None:
    from codeagent.evals.suite import endpoint_digest, fingerprint_changes

    identity = "https://api.example.com/v1"
    assert fingerprint_changes({"endpoint": identity}, {"endpoint": endpoint_digest(identity)}) == []
    assert fingerprint_changes({"endpoint": identity}, {"endpoint": endpoint_digest("https://other.example/v1")}) == [
        "endpoint"
    ]


def test_recheck_needs_recorded_inputs_for_every_case_it_rewrites(tmp_path: Path) -> None:
    import pytest

    from codeagent.evals.runner import ResultsConflict

    suite = load_suite(ROOT / "evals" / "suite.toml")
    fingerprint = suite.fingerprint()
    fingerprint["case_inputs"].pop("tracker-standup")
    out = tmp_path / "results"
    out.mkdir()
    (out / "meta.json").write_text(json.dumps({"fingerprint": fingerprint}))
    (out / "results.jsonl").write_text(json.dumps({"case_id": "tracker-standup", "variant": "A", "trial": 1}) + "\n")
    with pytest.raises(ResultsConflict, match="tracker-standup inputs were not recorded"):
        Runner(suite, out).recheck()
