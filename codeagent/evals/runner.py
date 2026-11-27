import fcntl
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .. import stats
from ..config import AgentConfig, ServerConfig, resolve_command
from ..events import read_events, read_json_lines
from ..model import Model, ModelError, OpenAIModel
from ..policy import ConfigError
from ..records import RunStatus
from ..skills import parse_skill
from ..workbench import Workbench
from .suite import Case, Suite, Variant, fingerprint_changes, merge_fingerprints
from .summary import write_summary

RESULTS = "results.jsonl"
META = "meta.json"
_RECHECK_INPUTS = ("model", "suite", "tracker_data", "variants")
LOCK = "run.lock"
DENY_REASON = "evaluation runs deny every approval request, the same way in every variant"
_CHECK_TIMEOUT = 180


class ResultsConflict(ConfigError):
    """The output directory holds results this run must not resume: other inputs, or another runner using it."""


@dataclass(frozen=True)
class TrialKey:
    case: str
    variant: str
    trial: int

    @property
    def label(self) -> str:
        return f"{self.case}/{self.variant}{self.trial}"


class Runner:
    """Runs every case for every variant and trial, checks each result and keeps one result row per trial.

    Trials alternate variants (A1, B1, A2, B2, ...). A finished trial has a row in results.jsonl and is never
    run again, so an interrupted series resumes where it stopped. Each trial gets a fresh copy of the case
    files, a fresh tracker data file, a new session, a new run and its own event journal.

    meta.json records a fingerprint of the trial inputs; a run with other inputs refuses to resume unless `fresh`
    moves the old results aside. A lock file keeps a second runner out of the same directory.
    """

    def __init__(
        self,
        suite: Suite,
        out: Path,
        *,
        model_factory: Callable[[], Model] | None = None,
        jobs: int = 1,
        fresh: bool = False,
        progress: Callable[[str], None] = print,
    ) -> None:
        self.suite = suite
        self.out = out.resolve()
        self._model_factory = model_factory or (lambda: OpenAIModel(suite.model))
        self._jobs = max(1, jobs)
        self._fresh = fresh
        self._progress = progress
        self._lock = threading.Lock()

    def plan(self) -> list[TrialKey]:
        return [
            TrialKey(case.id, variant.name, trial)
            for case in self.suite.cases
            for trial in range(1, self.suite.trials + 1)
            for variant in self.suite.variants
        ]

    def run(self) -> list[dict[str, Any]]:
        self.out.mkdir(parents=True, exist_ok=True)
        with exclusive_lock(self.out / LOCK):
            if self._fresh:
                self._move_previous_results()
            self._write_meta()
            done = {_key(row) for row in load_rows(self.out)}
            pending = [key for key in self.plan() if key not in done]
            self._progress(f"{len(done)} trials already recorded, {len(pending)} to run")
            with ThreadPoolExecutor(max_workers=self._jobs) as pool:
                list(pool.map(self._run_and_record, pending))
            rows = load_rows(self.out)
            write_summary(self.out, self.suite, rows)
            return rows

    def recheck(self) -> list[dict[str, Any]]:
        """Run the checkers again on the saved trial files without calling the model, and rewrite the rows.

        Used after a checker fix: the agent's outputs stay exactly as they were recorded, only the verdicts and
        their details are recomputed. Each changed verdict is reported through `progress`.
        """
        with exclusive_lock(self.out / LOCK):
            rows = load_rows(self.out)
            self._check_recheck_provenance({row["case_id"] for row in rows})
            for row in rows:
                case = self.suite.case(row["case_id"])
                directory = (self.out / row["events"]).parent
                check = self._check(case, directory, directory / "workspace")
                (directory / "check.json").write_text(json.dumps(check, ensure_ascii=False, indent=2), encoding="utf-8")
                verdict = bool(check.get("pass")) and row.get("run_completed", not row["error"])
                if verdict != row["outcome_pass"]:
                    self._progress(
                        f"{row['case_id']}/{row['variant']}{row['trial']}: verdict changed to "
                        f"{'pass' if verdict else 'fail'}"
                    )
                row["outcome_pass"], row["check"] = verdict, check.get("details", [])
            staging = self.out / (RESULTS + ".partial")
            staging.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            staging.replace(self.out / RESULTS)
            write_summary(self.out, self.suite, rows)
            return rows

    def _check_recheck_provenance(self, case_ids: set[str]) -> None:
        """Recheck only rows of the same experiment: same suite file, model, variants and tracker data.

        Checker code may differ, since fixing a checker is the reason to recheck, but each case's request, starting
        files and tracker data must be the recorded ones. Inputs the checkers never read (the tracker server script,
        the endpoint) are not compared. Gate runs are final and are never rechecked.
        """
        if (self.out / "decision.json").exists():
            raise ResultsConflict(f"{self.out} is a gate run; its decision is final and is not rechecked")
        recorded = (_read_json(self.out / META) or {}).get("fingerprint")
        if not isinstance(recorded, dict):
            raise ResultsConflict(f"{self.out} has no recorded fingerprint to recheck against")
        current = self.suite.fingerprint()
        changed = [key for key in _RECHECK_INPUTS if recorded.get(key) != current.get(key)]
        inputs = recorded.get("case_inputs")
        inputs = inputs if isinstance(inputs, dict) else {}
        for case_id in sorted(case_ids):
            if case_id not in inputs:
                changed.append(f"case {case_id} inputs were not recorded")
            elif inputs[case_id] != current["case_inputs"].get(case_id):
                changed.append(f"case {case_id}")
        if changed:
            raise ResultsConflict(f"these inputs differ from the recorded run: {', '.join(changed)}")

    def _run_and_record(self, key: TrialKey) -> None:
        started = time.monotonic()
        row = self.trial(key)
        row["seconds"] = round(time.monotonic() - started, 1)
        with self._lock:
            append_row(self.out / RESULTS, row)
        verdict = "pass" if row["outcome_pass"] else "FAIL"
        self._progress(f"{key.label}: {verdict} routing={row['routing_pass_or_na']} {row['error'] or ''}".rstrip())

    def trial(self, key: TrialKey) -> dict[str, Any]:
        case = self.suite.case(key.case)
        variant = next(variant for variant in self.suite.variants if variant.name == key.variant)
        directory = self.out / "trials" / case.id / f"{variant.name}{key.trial}"
        shutil.rmtree(directory, ignore_errors=True)
        workspace = directory / "workspace"
        shutil.copytree(case.workspace, workspace)
        tracker = directory / "tracker.json"
        shutil.copy(self.suite.tracker_data(case), tracker)
        bench = Workbench(self._config(case, workspace, tracker, directory), mcp=True, model=self._model_factory())
        error, run_id, session_id = "", "", ""
        try:
            session = bench.sessions.create(
                mode=self.suite.mode, skills_enabled=variant.skills, events_path=directory / "events.jsonl"
            )
            session_id = session.id
            overrides = {name: parse_skill(path, source="candidate") for name, path in variant.overrides.items()}
            agent = bench.agent(session, skill_overrides=overrides)
            agent.events.emit(
                "trial_started",
                {"case": case.id, "variant": variant.name, "trial": key.trial, "variant_config": variant.describe()},
            )
            turn = agent.send(case.prompt)
            run_id = turn.run.id
            while turn.pending is not None:
                turn = agent.decide(turn.run.id, approve=False, reason=DENY_REASON)
            if turn.run.status is not RunStatus.COMPLETED:
                error = f"{turn.run.status}: {turn.run.note}"
            answer = _final_answer(bench, run_id)
        except (ModelError, OSError, RuntimeError) as failure:
            error = f"error: {failure}"
            run_id = run_id or bench.sessions.last_run_id(session_id) or ""
            answer = _final_answer(bench, run_id) if run_id else ""
        finally:
            bench.close()
        (directory / "answer.txt").write_text(answer, encoding="utf-8")
        check = self._check(case, directory, workspace)
        (directory / "check.json").write_text(json.dumps(check, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.rmtree(directory / "state", ignore_errors=True)
        return self._row(key, case, variant, directory, run_id, session_id, check, error)

    def _config(self, case: Case, workspace: Path, tracker: Path, directory: Path) -> AgentConfig:
        environment = {"TRACKER_DATA": str(tracker)}
        if case.tracker_fault:
            environment["TRACKER_FAULT"] = case.tracker_fault
        command = resolve_command(self.suite.tracker_command)
        server = ServerConfig(
            name="tracker",
            command=command,
            args=self.suite.tracker_args,
            env=environment,
            cwd=directory,
            timeout_seconds=self.suite.tracker_timeout,
        )
        return AgentConfig(
            path=self.suite.path,
            root=self.suite.path.parent,
            workspace=workspace,
            policy=self.suite.policy,
            state=directory / "state",
            mode=self.suite.mode,
            model=self.suite.model,
            skill_dirs=self.suite.skill_dirs,
            servers=(server,),
        )

    def _check(self, case: Case, directory: Path, workspace: Path) -> dict[str, Any]:
        command = [
            sys.executable,
            "-I",
            str(case.checker),
            "--workspace",
            str(workspace),
            "--answer",
            str(directory / "answer.txt"),
            "--tracker",
            str(self.suite.tracker_data(case)),
            "--fixture",
            str(case.workspace),
        ]
        environment = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, timeout=_CHECK_TIMEOUT, env=environment, check=False
            )
            if completed.returncode != 0:
                return {
                    "pass": False,
                    "details": [f"checker exited with code {completed.returncode}", completed.stderr[-500:]],
                }
            return json.loads(completed.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as error:
            return {"pass": False, "details": [f"checker failed: {error}"]}

    def _row(
        self,
        key: TrialKey,
        case: Case,
        variant: Variant,
        directory: Path,
        run_id: str,
        session_id: str,
        check: dict[str, Any],
        error: str,
    ) -> dict[str, Any]:
        events = read_events(directory / "events.jsonl")
        computed = stats.compute(events)
        loaded = [event.data["name"] for event in events if event.type == "skill_loaded"]
        called = [event.data["name"] for event in events if event.type == "tool_call"]
        usage = computed.agent_usage
        return {
            "case_id": case.id,
            "variant": variant.name,
            "trial": key.trial,
            "run_id": run_id,
            "session_id": session_id,
            "outcome_pass": bool(check.get("pass")) and not error,
            "run_completed": not error,
            "routing_pass_or_na": routing(case, loaded) if variant.skills else "n/a",
            "tools_pass": all(tool in called for tool in case.required_tools),
            "input_tokens": usage.to_dict()["input_tokens"],
            "output_tokens": usage.to_dict()["output_tokens"],
            "cached_input_tokens": usage.cached_input_tokens,
            "usage_coverage": usage.coverage.value,
            "model_requests": usage.responses,
            "skill_activations": loaded,
            "mcp_calls": sum(computed.mcp_calls.values()),
            "mcp_errors": sum(computed.mcp_errors.values()),
            "tool_calls": sum(computed.tool_calls.values()),
            "policy_denials": sum(computed.denials.values()),
            "error": error,
            "events": str((directory / "events.jsonl").relative_to(self.out)),
            "check": check.get("details", []),
        }

    def _write_meta(self) -> None:
        path = self.out / META
        current = self.suite.fingerprint()
        meta = _read_json(path)
        if meta is None:
            if load_rows(self.out):
                raise ResultsConflict(
                    f"{self.out} has results but no readable {META}, so its inputs are unknown; "
                    "rerun with --fresh to move them aside, or pass a new --out"
                )
            path.write_text(json.dumps(self._new_meta(current), ensure_ascii=False, indent=2), encoding="utf-8")
            return
        recorded = meta.get("fingerprint")
        changed = fingerprint_changes(recorded, current) if isinstance(recorded, dict) else ["fingerprint missing"]
        if changed:
            raise ResultsConflict(
                f"{self.out} holds results from different inputs ({', '.join(changed)}); "
                "rerun with --fresh to move them aside, or pass a new --out"
            )
        merged = merge_fingerprints(recorded, current)
        if merged != recorded:
            meta["fingerprint"] = merged
            meta["cases"] = list(merged["cases"])
            path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def _new_meta(self, fingerprint: dict[str, Any]) -> dict[str, Any]:
        return {
            "suite": self.suite.name,
            "hypothesis": self.suite.hypothesis,
            "model": self.suite.model,
            "endpoint": urlparse(os.environ.get("OPENAI_BASE_URL", "")).hostname or "default",
            "mode": self.suite.mode.value,
            "trials_per_variant": self.suite.trials,
            "variants": {variant.name: variant.describe() for variant in self.suite.variants},
            "cases": [case.id for case in self.suite.cases],
            "python": platform.python_version(),
            "packages": {name: _version(name) for name in ("openai", "mcp", "pyyaml")},
            "started": datetime.now(UTC).isoformat(timespec="seconds"),
            "fingerprint": fingerprint,
        }

    def _move_previous_results(self) -> None:
        previous = [entry for entry in self.out.iterdir() if entry.name != LOCK]
        if not previous:
            return
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        target = self.out.with_name(f"{self.out.name}.previous-{stamp}")
        target.mkdir()
        for entry in previous:
            entry.rename(target / entry.name)
        self._progress(f"moved previous results to {target}")


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive flock on `path` for the block; fail at once if another runner holds it."""
    with path.open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ResultsConflict(
                f"another eval run is using {path.parent}; wait for it to finish or pass a different --out"
            ) from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def append_row(path: Path, row: dict[str, Any]) -> None:
    """Append one JSON line, first ending a torn last line so it cannot swallow the new row."""
    line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("a+b") as stream:
        size = stream.seek(0, os.SEEK_END)
        if size:
            stream.seek(size - 1)
            if stream.read(1) != b"\n":
                line = b"\n" + line
        stream.write(line)


def routing(case: Case, loaded: list[str]) -> bool:
    """Skill choice is right when every expected skill loaded and nothing forbidden did; none expected means none."""
    chosen = set(loaded)
    if not case.expected_skills:
        return not chosen
    return set(case.expected_skills) <= chosen and not chosen & set(case.forbidden_skills)


def load_rows(out: Path) -> list[dict[str, Any]]:
    path = out / RESULTS
    if not path.exists():
        return []
    return list(read_json_lines(path))


def _key(row: dict[str, Any]) -> TrialKey:
    return TrialKey(row["case_id"], row["variant"], int(row["trial"]))


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _final_answer(bench: Workbench, run_id: str) -> str:
    replies = [m for m in bench.store.messages(run_id) if m["role"] == "assistant" and m.get("content")]
    return replies[-1]["content"] if replies else ""


def _version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "missing"
