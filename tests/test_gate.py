import re
from pathlib import Path

from codeagent.market.gate import EvalGate, GateRule, decide
from codeagent.market.library import Installed
from codeagent.market.updater import Candidate

from .support import ROOT, ScriptedModel


def row(
    variant: str,
    case: str,
    passed: bool,
    tokens: int = 1000,
    *,
    trial: int = 1,
    coverage: str = "complete",
    routing: bool = True,
    denials: int = 0,
) -> dict:
    return {
        "variant": variant,
        "case_id": case,
        "trial": trial,
        "outcome_pass": passed,
        "routing_pass_or_na": routing,
        "tools_pass": True,
        "input_tokens": tokens,
        "output_tokens": 0,
        "usage_coverage": coverage,
        "policy_denials": denials,
    }


PLAN_AB = [("a", 1), ("b", 1)]


def test_accepts_when_nothing_gets_worse_and_tokens_stay_in_bounds() -> None:
    rows = [row("old", "a", True), row("new", "a", True, 1100), row("old", "b", False), row("new", "b", True, 1200)]
    accept, reasons = decide(rows, GateRule(0.25), PLAN_AB)
    assert accept, reasons


def test_rejects_a_drop_in_any_case() -> None:
    rows = [row("old", "a", True), row("new", "a", False), row("old", "b", False), row("new", "b", True)]
    accept, reasons = decide(rows, GateRule(), PLAN_AB)
    assert not accept
    assert "a: passing trials 1 -> 0 (worse)" in reasons


def test_rejects_token_growth_above_the_threshold() -> None:
    rows = [row("old", "a", True, 1000), row("new", "a", True, 1300)]
    accept, reasons = decide(rows, GateRule(0.25), [("a", 1)])
    assert not accept and "exceeds the limit" in reasons[-1]


def test_rejects_when_usage_is_incomplete() -> None:
    rows = [row("old", "a", True), row("new", "a", True, coverage="partial")]
    accept, reasons = decide(rows, GateRule(), [("a", 1)])
    assert not accept and "cannot be confirmed" in reasons[-1]


def test_rejects_worse_skill_choice_even_if_another_case_improves() -> None:
    rows = [
        row("old", "a", True),
        row("new", "a", True, routing=False),
        row("old", "b", True, routing=False),
        row("new", "b", True),
    ]
    assert not decide(rows, GateRule(), PLAN_AB)[0]


def test_rejects_more_policy_denials() -> None:
    rows = [row("old", "a", True), row("new", "a", True, denials=2)]
    assert not decide(rows, GateRule(), [("a", 1)])[0]


def test_rejects_an_incomplete_or_empty_comparison() -> None:
    assert not decide([], GateRule(), [])[0]
    rows = [row("old", "a", True), row("new", "a", True), row("old", "b", True)]
    accept, reasons = decide(rows, GateRule(), PLAN_AB)
    assert not accept and "incomplete" in reasons[0]


def test_trials_that_crashed_invalidate_the_comparison() -> None:
    rows = [row("old", "a", True), {**row("new", "a", True), "error": "error: Error code: 401"}]
    accept, reasons = decide(rows, GateRule(), [("a", 1)])
    assert not accept and "not valid" in reasons[0]


def test_zero_baseline_rejects_any_new_cost() -> None:
    rows = [row("old", "a", True, 0), row("new", "a", True, 10)]
    assert not decide(rows, GateRule(), [("a", 1)])[0]


def test_eval_gate_runs_old_and_new_and_writes_the_decision(tmp_path: Path) -> None:
    def model() -> ScriptedModel:
        return ScriptedModel(
            [
                {
                    "tool_calls": [{"id": "c0", "name": "load_skill", "arguments": {"name": "tracker-report"}}],
                    "usage": {"input_tokens": 100, "output_tokens": 10},
                },
                {"content": "tracker unavailable", "usage": {"input_tokens": 100, "output_tokens": 10}},
            ]
        )

    old = Installed("tracker-report", "1.0.0", "demo", "r1", "a" * 64, "x", "now")
    new = Installed("tracker-report", "1.1.0", "demo", "r2", "b" * 64, "y", "now")
    candidate = Candidate(
        "tracker-report",
        old,
        new,
        ROOT / "examples/market-v1/skills/tracker-report",
        ROOT / "examples/market-v2/skills/tracker-report",
    )
    suite = tmp_path / "suite.toml"
    text = re.sub(r"^cases = .*$", 'cases = ["tracker-outage"]', (ROOT / "evals/suite.toml").read_text(), flags=re.M)
    text = text.replace("trials = 3", "trials = 1")
    suite.write_text(
        text.replace('"../', f'"{ROOT}/').replace('policy = "policy.toml"', f'policy = "{ROOT}/evals/policy.toml"')
    )
    (tmp_path / "cases").symlink_to(ROOT / "evals" / "cases")
    (tmp_path / "tracker.json").symlink_to(ROOT / "evals" / "tracker.json")
    gate = EvalGate(suite, tmp_path / "gates", GateRule(), model_factory=model, progress=lambda line: None)
    decision = gate(candidate)
    assert decision.accept, decision.reason
    results = next((tmp_path / "gates").iterdir())
    assert (results / "decision.json").is_file() and (results / "summary.md").is_file()
    versions = {line for line in (results / "results.jsonl").read_text().splitlines()}
    assert len(versions) == 2


def test_ui_and_market_read_gate_runs_from_the_same_folder(tmp_path: Path) -> None:
    from codeagent.config import AgentConfig
    from codeagent.market.service import gate_results, gates_root
    from codeagent.ui.market_views import gate_runs

    config = AgentConfig(
        path=tmp_path / "examples" / "agent.toml",
        root=tmp_path / "examples",
        workspace=tmp_path,
        policy=tmp_path / "p.toml",
        state=tmp_path / "state",
        gate_suite=tmp_path / "evals" / "suite.toml",
    )
    run = gates_root(config) / "skill-1.0.0-to-1.1.0"
    run.mkdir(parents=True)
    (run / "decision.md").write_text("# accepted\n", encoding="utf-8")
    (run / "decision.json").write_text('{"accept": true}', encoding="utf-8")
    assert gates_root(config) == tmp_path / "evals" / "results" / "gates"
    assert [path.parent.name for path in gate_results(config)] == ["skill-1.0.0-to-1.1.0"]
    assert [item["label"] for item in gate_runs(config)] == ["skill-1.0.0-to-1.1.0"]
