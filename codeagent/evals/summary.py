import json
from collections.abc import Sequence
from pathlib import Path
from statistics import mean
from typing import Any

from .suite import Suite


def aggregate(rows: Sequence[dict[str, Any]], variant: str, case: str | None = None) -> dict[str, Any]:
    """Pass counts, skill choice, tokens and calls of one variant, over one case or all of them.

    Token averages cover only trials with complete usage; `usage_trials` says how many that is.
    """
    chosen = [row for row in rows if row["variant"] == variant and (case is None or row["case_id"] == case)]
    complete = [row for row in chosen if row.get("usage_coverage") == "complete"]
    routed = [row for row in chosen if row["routing_pass_or_na"] != "n/a"]
    return {
        "trials": len(chosen),
        "passed": sum(row["outcome_pass"] for row in chosen),
        "routing_passed": sum(row["routing_pass_or_na"] is True for row in routed) if routed else None,
        "routing_trials": len(routed),
        "tools_passed": sum(row["tools_pass"] for row in chosen),
        "avg_input_tokens": round(mean(row["input_tokens"] for row in complete)) if complete else None,
        "avg_output_tokens": round(mean(row["output_tokens"] for row in complete)) if complete else None,
        "usage_trials": len(complete),
        "avg_requests": round(mean(row["model_requests"] for row in chosen), 1) if chosen else None,
        "avg_mcp_calls": round(mean(row["mcp_calls"] for row in chosen), 1) if chosen else None,
        "skill_activations": sum(len(row["skill_activations"]) for row in chosen),
        "errors": sum(bool(row["error"]) for row in chosen),
        "usage": _coverage(chosen, complete),
    }


def _coverage(chosen: Sequence[dict[str, Any]], complete: Sequence[dict[str, Any]]) -> str:
    if chosen and len(complete) == len(chosen):
        return "complete"
    if all(row.get("usage_coverage", "unknown") == "unknown" for row in chosen):
        return "unknown"
    return "partial"


def write_summary(out: Path, suite: Suite, rows: Sequence[dict[str, Any]]) -> Path:
    variants = [variant.name for variant in suite.variants]
    cases = [case.id for case in suite.cases]
    data = {
        "suite": suite.name,
        "variants": {name: aggregate(rows, name) for name in variants},
        "cases": {case: {name: aggregate(rows, name, case) for name in variants} for case in cases},
        "rows": len(rows),
        "expected_rows": len(cases) * len(variants) * suite.trials,
    }
    (out / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = _meta(out)
    lines = [
        f"# Eval summary: {suite.name}",
        "",
        f"Model `{meta.get('model', suite.model)}` via `{meta.get('endpoint', '?')}`, mode `{suite.mode.value}`, "
        f"{suite.trials} trials per variant, {data['rows']} of {data['expected_rows']} trials recorded.",
        "",
        "Variants: " + "; ".join(f"**{v.name}**: {v.describe()}" for v in suite.variants) + ".",
        "",
        f"Hypothesis: {suite.hypothesis}" if suite.hypothesis else "",
        "",
        "Token averages count only trials whose usage is complete; the usage column says how many that is.",
        "",
        "## By variant",
        "",
        "| variant | passed | skill choice | required tools | avg input tok | avg output tok | avg requests "
        "| avg MCP calls | errors | usage |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [_variant_line(name, data["variants"][name]) for name in variants]
    lines += [
        "",
        "## By case",
        "",
        "| case | variant | passed | skill choice | avg input tok | avg output tok | avg MCP calls | errors | usage |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for case in cases:
        for name in variants:
            item = data["cases"][case][name]
            lines.append(
                f"| {case} | {name} | {item['passed']}/{item['trials']} | {_routing(item)} | "
                f"{_number(item['avg_input_tokens'])} | {_number(item['avg_output_tokens'])} | "
                f"{_number(item['avg_mcp_calls'])} | {item['errors']} | {_usage(item)} |"
            )
    lines += ["", "## Comparison per case", ""]
    for case in cases:
        lines.append("- " + _comparison(case, variants, data["cases"][case]))
    misses = [row for row in rows if row["routing_pass_or_na"] is False]
    lines += ["", "## Skill choice errors", ""]
    lines += [
        f"- {row['case_id']}/{row['variant']}{row['trial']}: loaded "
        f"{', '.join(row['skill_activations']) or 'nothing'} ([log]({row['events']}))"
        for row in misses
    ] or ["- none"]
    lines += [
        "",
        "## All trials",
        "",
        "| case | variant | trial | run_id | outcome | skill choice | input | output | skills | MCP calls "
        "| error | log |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in sorted(
        rows, key=lambda r: (cases.index(r["case_id"]) if r["case_id"] in cases else 99, r["trial"], r["variant"])
    ):
        lines.append(
            f"| {row['case_id']} | {row['variant']} | {row['trial']} | `{row['run_id']}` | "
            f"{'pass' if row['outcome_pass'] else 'fail'} | {row['routing_pass_or_na']} | "
            f"{_number(row['input_tokens'])} | {_number(row['output_tokens'])} | "
            f"{', '.join(row['skill_activations']) or '-'} | {row['mcp_calls']} | "
            f"{_cell(row['error'])} | [events]({row['events']}) |"
        )
    path = out / "summary.md"
    path.write_text("\n".join(line for line in lines) + "\n", encoding="utf-8")
    return path


def _variant_line(name: str, item: dict[str, Any]) -> str:
    return (
        f"| {name} | {item['passed']}/{item['trials']} | {_routing(item)} | {item['tools_passed']}/{item['trials']} | "
        f"{_number(item['avg_input_tokens'])} | {_number(item['avg_output_tokens'])} | {_number(item['avg_requests'])} "
        f"| {_number(item['avg_mcp_calls'])} | {item['errors']} | {_usage(item)} |"
    )


def _comparison(case: str, variants: list[str], items: dict[str, dict[str, Any]]) -> str:
    parts = [
        f"{name} passed {items[name]['passed']} of {items[name]['trials']}, "
        f"avg {_number(items[name]['avg_input_tokens'])}+{_number(items[name]['avg_output_tokens'])} tokens "
        f"over {items[name]['usage_trials']} trials with complete usage"
        for name in variants
    ]
    return f"**{case}**: " + "; ".join(parts)


def _usage(item: dict[str, Any]) -> str:
    if item["usage"] == "complete":
        return "complete"
    return f"{item['usage']}, {item['usage_trials']}/{item['trials']} complete"


def _routing(item: dict[str, Any]) -> str:
    if item["routing_passed"] is None:
        return "n/a"
    return f"{item['routing_passed']}/{item['routing_trials']}"


def _number(value: Any) -> str:
    return "unknown" if value is None else str(value)


def _cell(text: str) -> str:
    text = (text or "").replace("|", "/").replace("\n", " ")
    return text if len(text) <= 80 else text[:80] + "..."


def _meta(out: Path) -> dict[str, Any]:
    try:
        return json.loads((out / "meta.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
