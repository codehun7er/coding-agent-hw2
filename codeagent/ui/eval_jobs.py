import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..config import AgentConfig
from ..evals.runner import RESULTS, Runner
from ..evals.suite import Suite, load_suite, results_dir
from ..ids import new_id
from ..market.library import Installed, Library
from ..market.service import eval_gate
from ..market.updater import Candidate
from ..model import Model
from ..policy import ConfigError
from .host import Busy
from .market_views import read_json, read_text
from .stream import Broadcaster

ModelFactory = Callable[[], Model]

_LINE_LIMIT = 500


class JobKind(StrEnum):
    SUITE = "suite"
    GATE = "gate"


class JobState(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"


@dataclass
class EvalJob:
    id: str
    kind: JobKind
    label: str
    out: Path | None
    state: JobState = JobState.RUNNING
    lines: list[str] = field(default_factory=list)
    error: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    started_at: str = field(default_factory=lambda: _now())
    finished_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "label": self.label,
            "out": str(self.out) if self.out else None,
            "state": self.state.value,
            "lines": self.lines[-_LINE_LIMIT:],
            "error": self.error,
            "result": self.result,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class EvalJobs:
    """Runs one evaluation at a time on its own thread; the runner builds its own workbench for every trial."""

    def __init__(self, broadcaster: Broadcaster, model_factory: ModelFactory | None = None) -> None:
        self._broadcaster = broadcaster
        self._model_factory = model_factory
        self._lock = threading.Lock()
        self._job: EvalJob | None = None

    @property
    def job(self) -> EvalJob | None:
        return self._job

    def start_suite(self, suite_path: Path, cases: list[str], trials: int | None, *, fresh: bool) -> EvalJob:
        suite = load_suite(suite_path).select(cases or None, trials)
        out = results_dir(suite_path) / suite.name
        job = self._claim(JobKind.SUITE, f"{suite.name}: {len(suite.cases)} cases x {suite.trials} trials", out)

        def work() -> dict[str, Any]:
            rows = Runner(suite, out, model_factory=self._model_factory, fresh=fresh, progress=self._line(job)).run()
            return {"trials": len(rows), "summary": read_json(out / "summary.json")}

        self._spawn(job, work)
        return job

    def start_gate(self, config: AgentConfig, name: str, old_sha256: str, new_sha256: str) -> EvalJob:
        """Compare two stored versions of a skill, named by digest so a same-version republish stays distinct."""
        if old_sha256 == new_sha256:
            raise ConfigError(f"pick two different versions of {name} to compare")
        library = Library(config.installed_skills)
        old, new = _version(library, name, old_sha256), _version(library, name, new_sha256)
        job = self._claim(JobKind.GATE, f"{name} {_label(old)} vs {_label(new)}", None)
        candidate = Candidate(name, old, new, old.folder(library.root), new.folder(library.root))
        gate = eval_gate(config, self._line(job), self._model_factory)

        def work() -> dict[str, Any]:
            decision = gate(candidate)
            return {"accept": decision.accept, "reason": decision.reason, "report": decision.report}

        self._spawn(job, work)
        return job

    def _claim(self, kind: JobKind, label: str, out: Path | None) -> EvalJob:
        with self._lock:
            if self._job is not None and self._job.state is JobState.RUNNING:
                raise Busy(f"evaluation {self._job.label} is still running")
            self._job = EvalJob(new_id("ev"), kind, label, out)
            return self._job

    def _spawn(self, job: EvalJob, work: Callable[[], dict[str, Any]]) -> None:
        def run() -> None:
            try:
                job.result = work()
                job.state = JobState.FINISHED
            except Exception as error:
                job.error = str(error)
                job.state = JobState.FAILED
            job.finished_at = _now()
            self._broadcaster.publish("eval_finished", job.to_dict())

        self._broadcaster.publish("eval_started", job.to_dict())
        threading.Thread(target=run, name=f"eval-{job.id}", daemon=True).start()

    def _line(self, job: EvalJob) -> Callable[[str], None]:
        def progress(line: str) -> None:
            job.lines.append(line)
            self._broadcaster.publish("eval_progress", {"id": job.id, "line": line})

        return progress


def suite_view(suite_path: Path) -> dict[str, Any]:
    suite: Suite = load_suite(suite_path)
    return {
        "path": str(suite.path),
        "name": suite.name,
        "hypothesis": suite.hypothesis,
        "model": suite.model,
        "trials": suite.trials,
        "cases": [case.id for case in suite.cases],
        "variants": [{"name": variant.name, "describe": variant.describe()} for variant in suite.variants],
    }


def results_index(suite_path: Path) -> list[dict[str, Any]]:
    root = results_dir(suite_path)
    if not root.is_dir():
        return []
    found = []
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.name == "gates":
            continue
        rows = directory / RESULTS
        found.append(
            {
                "name": directory.name,
                "trials": _count_lines(rows),
                "has_summary": (directory / "summary.json").exists(),
                "modified": datetime.fromtimestamp(directory.stat().st_mtime, UTC).isoformat(timespec="seconds"),
            }
        )
    return found


def result_detail(suite_path: Path, name: str) -> dict[str, Any]:
    if name not in {item["name"] for item in results_index(suite_path)}:
        raise LookupError(f"no eval results named {name}")
    directory = results_dir(suite_path) / name
    return {
        "name": name,
        "summary": read_json(directory / "summary.json"),
        "summary_md": read_text(directory / "summary.md"),
        "meta": read_json(directory / "meta.json"),
    }


def skill_versions(config: AgentConfig, name: str) -> list[dict[str, Any]]:
    return [asdict(record) for record in Library(config.installed_skills).versions(name)]


def _version(library: Library, name: str, sha256: str) -> Installed:
    for record in library.versions(name):
        if record.sha256 == sha256:
            return record
    raise ConfigError(f"the library holds no version of {name} with digest {sha256[:12]}")


def _label(record: Installed) -> str:
    return f"{record.version} ({record.sha256[:8]})"


def _count_lines(path: Path) -> int:
    try:
        with path.open(encoding="utf-8") as stream:
            return sum(1 for line in stream if line.strip())
    except OSError:
        return 0


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
