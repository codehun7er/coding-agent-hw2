import argparse
from pathlib import Path

from ..config import load_environment
from .runner import Runner, load_rows
from .suite import default_out, load_suite
from .summary import write_summary


def register(commands: argparse._SubParsersAction) -> None:
    evaluate = commands.add_parser("eval", help="run the A/B evaluation or rebuild its summary")
    actions = evaluate.add_subparsers(required=True, metavar="action")
    run = actions.add_parser("run", help="prepare state, run every trial, check results and write the summary")
    run.add_argument("--suite", type=Path, default=Path("evals/suite.toml"))
    run.add_argument("--out", type=Path, help="results directory (default evals/results/<suite name>)")
    run.add_argument("--cases", nargs="*", help="only these case ids")
    run.add_argument("--trials", type=int, help="trials per variant (default from the suite)")
    run.add_argument("--jobs", type=int, default=1, help="trials to run in parallel")
    run.add_argument(
        "--fresh",
        action="store_true",
        help="move results recorded with other inputs aside to <out>.previous-<time> and start over",
    )
    run.set_defaults(handler=_run, standalone=True)
    recheck = actions.add_parser("recheck", help="rerun the checkers on saved trials without calling the model")
    recheck.add_argument("out", type=Path)
    recheck.add_argument("--suite", type=Path, default=Path("evals/suite.toml"))
    recheck.set_defaults(handler=_recheck, standalone=True)
    summary = actions.add_parser("summary", help="rebuild summary.md from results.jsonl")
    summary.add_argument("out", type=Path)
    summary.add_argument("--suite", type=Path, default=Path("evals/suite.toml"))
    summary.set_defaults(handler=_summary, standalone=True)


def _run(arguments: argparse.Namespace) -> int:
    load_environment(arguments.suite)
    suite = load_suite(arguments.suite).select(arguments.cases, arguments.trials)
    out = arguments.out or default_out(arguments.suite, suite.name)
    rows = Runner(suite, out, jobs=arguments.jobs, fresh=arguments.fresh).run()
    print(f"{len(rows)} trials recorded; summary: {out / 'summary.md'}")
    return 0


def _summary(arguments: argparse.Namespace) -> int:
    suite = load_suite(arguments.suite)
    path = write_summary(arguments.out, suite, load_rows(arguments.out))
    print(path)
    return 0


def _recheck(arguments: argparse.Namespace) -> int:
    rows = Runner(load_suite(arguments.suite), arguments.out).recheck()
    print(f"{len(rows)} trials rechecked; summary: {arguments.out / 'summary.md'}")
    return 0
