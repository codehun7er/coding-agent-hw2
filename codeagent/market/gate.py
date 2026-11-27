import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..evals.runner import Runner
from ..evals.suite import Variant, load_suite
from ..model import Model
from .updater import Candidate, GateDecision

OLD, NEW = "old", "new"


@dataclass(frozen=True)
class GateRule:
    """When a new skill version may replace the old one, fixed before any comparison runs.

    In no case may the new version lose a passing trial, choose the skill or the required tools worse, or meet
    more policy denials, and it must not raise the average tokens per trial by more than `max_token_increase`
    (0.25 = 25 %). The threshold leaves room for a few added instructions in SKILL.md while refusing a version
    that makes every task noticeably more expensive. Without complete usage the token condition cannot be
    confirmed, so the update is rejected.
    """

    max_token_increase: float = 0.25


def decide(rows: Sequence[dict[str, Any]], rule: GateRule, plan: Sequence[tuple[str, int]]) -> tuple[bool, list[str]]:
    """Apply the rule to an old/new comparison and return the decision with its reasons.

    `plan` lists every (case, trial) that must have one row per version; a missing or extra row rejects the
    update, so a partial comparison can never accept. Constraints are compared case by case, so a regression in
    one case cannot be offset by an improvement in another.
    """
    reasons: list[str] = []
    expected = {(case, trial, variant) for case, trial in plan for variant in (OLD, NEW)}
    recorded = [(row["case_id"], int(row["trial"]), row["variant"]) for row in rows]
    if not plan or sorted(recorded) != sorted(expected):
        return False, [f"the comparison is incomplete: {len(recorded)} rows for {len(expected)} planned trials"]
    broken = [row for row in rows if str(row.get("error", "")).startswith("error:")]
    if broken:
        return False, [
            f"{len(broken)} trials stopped on an error before finishing, so the comparison is not valid: "
            f"{broken[0]['error'][:200]}"
        ]
    accept = True
    for case in sorted({case for case, _ in plan}):
        for label, measure, worse in _CONSTRAINTS:
            old, new = measure(rows, OLD, case), measure(rows, NEW, case)
            failed = worse(old, new)
            accept = accept and not failed
            reasons.append(f"{case}: {label} {old} -> {new}" + (" (worse)" if failed else ""))
    if any(row["usage_coverage"] != "complete" for row in rows):
        return False, [*reasons, "usage is incomplete, so the token threshold cannot be confirmed"]
    old_tokens, new_tokens = _average_tokens(rows, OLD), _average_tokens(rows, NEW)
    if old_tokens:
        growth = (new_tokens - old_tokens) / old_tokens
        within = growth <= rule.max_token_increase
        change = f"{growth:+.1%}"
    else:
        within = new_tokens == 0
        change = "baseline is zero"
    reasons.append(
        f"average tokens per trial {old_tokens:.0f} -> {new_tokens:.0f} ({change}, limit "
        f"{rule.max_token_increase:+.0%})" + ("" if within else " exceeds the limit")
    )
    return accept and within, reasons


def _count(field: str) -> Callable[[Sequence[dict[str, Any]], str, str], int]:
    def measure(rows: Sequence[dict[str, Any]], variant: str, case: str) -> int:
        return sum(row[field] is True for row in rows if row["variant"] == variant and row["case_id"] == case)

    return measure


def _denials(rows: Sequence[dict[str, Any]], variant: str, case: str) -> int:
    return sum(row.get("policy_denials", 0) for row in rows if row["variant"] == variant and row["case_id"] == case)


_CONSTRAINTS = (
    ("passing trials", _count("outcome_pass"), lambda old, new: new < old),
    ("right skill choice", _count("routing_pass_or_na"), lambda old, new: new < old),
    ("required tools used", _count("tools_pass"), lambda old, new: new < old),
    ("policy denials", _denials, lambda old, new: new > old),
)


class EvalGate:
    """Runs the eval suite with the old and the new version of one skill and decides by `GateRule`."""

    def __init__(
        self,
        suite_path: Path,
        out_root: Path,
        rule: GateRule,
        *,
        jobs: int = 1,
        model_factory: Callable[[], Model] | None = None,
        progress: Callable[[str], None] = print,
    ) -> None:
        self._suite_path = suite_path
        self._out_root = out_root
        self._rule = rule
        self._jobs = jobs
        self._model_factory = model_factory
        self._progress = progress

    def __call__(self, candidate: Candidate) -> GateDecision:
        label = f"{candidate.name}-{candidate.old.version}-to-{candidate.new.version}"
        variants = (
            Variant(OLD, True, {candidate.name: candidate.old_folder}),
            Variant(NEW, True, {candidate.name: candidate.new_folder}),
        )
        suite = load_suite(self._suite_path).with_variants(variants, f"gate-{label}")
        out = self._out_root / f"{label}-{datetime.now():%Y%m%d-%H%M%S}"
        rows = Runner(suite, out, jobs=self._jobs, model_factory=self._model_factory, progress=self._progress).run()
        plan = [(case.id, trial) for case in suite.cases for trial in range(1, suite.trials + 1)]
        accept, reasons = decide(rows, self._rule, plan)
        record = {
            "skill": candidate.name,
            "old": candidate.old.__dict__,
            "new": candidate.new.__dict__,
            "rule": self._rule.__dict__,
            "accept": accept,
            "reasons": reasons,
            "results": str(out),
        }
        (out / "decision.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        verdict = "accepted" if accept else "rejected"
        (out / "decision.md").write_text(
            f"# Update {label}: {verdict}\n\n" + "\n".join(f"- {reason}" for reason in reasons) + "\n", encoding="utf-8"
        )
        return GateDecision(accept, "; ".join(reasons), str(out / "decision.md"))


def _average_tokens(rows: Sequence[dict[str, Any]], variant: str) -> float:
    chosen = [row["input_tokens"] + row["output_tokens"] for row in rows if row["variant"] == variant]
    return sum(chosen) / len(chosen) if chosen else 0.0
