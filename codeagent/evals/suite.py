import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..policy import ConfigError
from ..records import Mode


@dataclass(frozen=True)
class Variant:
    """One agent configuration under test. `overrides` pins a skill name to a specific skill directory."""

    name: str
    skills: bool = True
    overrides: dict[str, Path] = field(default_factory=dict)

    def describe(self) -> str:
        if not self.skills:
            return "no skill catalog, no loader"
        pinned = ", ".join(f"{name}={path.name}" for name, path in self.overrides.items())
        return "skills on" + (f", pinned {pinned}" if pinned else "")


@dataclass(frozen=True)
class Case:
    """A prepared scenario: starting files, optional tracker data, the request and how to judge the result."""

    id: str
    title: str
    prompt: str
    directory: Path
    expected_skills: tuple[str, ...]
    forbidden_skills: tuple[str, ...]
    required_tools: tuple[str, ...]
    tracker: Path | None = None
    tracker_fault: str = ""

    @property
    def workspace(self) -> Path:
        return self.directory / "workspace"

    @property
    def checker(self) -> Path:
        return self.directory / "check.py"


@dataclass(frozen=True)
class Suite:
    name: str
    path: Path
    hypothesis: str
    model: str
    policy: Path
    mode: Mode
    trials: int
    cases: tuple[Case, ...]
    variants: tuple[Variant, ...]
    skill_dirs: tuple[Path, ...]
    tracker_command: str
    tracker_args: tuple[str, ...]
    tracker_timeout: float

    def tracker_data(self, case: Case) -> Path:
        """The case's fixture tracker file, or the suite default; checkers judge against this, never a trial copy."""
        return case.tracker or self.path.parent / "tracker.json"

    def fingerprint(self) -> dict[str, Any]:
        """Hashes of every input that shapes a trial, so results from different experiments are never mixed."""
        return {
            "model": self.model,
            "endpoint": endpoint_digest(endpoint_identity(os.environ.get("OPENAI_BASE_URL", ""))),
            "mode": self.mode.value,
            "suite": file_hash(self.path),
            "policy": file_hash(self.policy),
            "tracker_data": file_hash(self.path.parent / "tracker.json"),
            "tracker_server": {
                "command": self.tracker_command,
                "args": list(self.tracker_args),
                "scripts": {arg: file_hash(Path(arg)) for arg in self.tracker_args if arg.endswith(".py")},
            },
            "skill_dirs": {str(path): tree_hash(path) for path in self.skill_dirs},
            "variants": {
                variant.name: {
                    "skills": variant.skills,
                    "overrides": {name: tree_hash(path) for name, path in variant.overrides.items()},
                }
                for variant in self.variants
            },
            "cases": {case.id: tree_hash(case.directory) for case in self.cases},
            "case_inputs": {case.id: case_inputs_hash(case, self.tracker_data(case)) for case in self.cases},
        }

    def case(self, case_id: str) -> Case:
        for case in self.cases:
            if case.id == case_id:
                return case
        raise ConfigError(f"unknown case {case_id}")

    def with_variants(self, variants: tuple[Variant, ...], name: str) -> "Suite":
        return Suite(**{**self.__dict__, "variants": variants, "name": name})

    def select(self, case_ids: list[str] | None, trials: int | None) -> "Suite":
        cases = tuple(self.case(case_id) for case_id in case_ids) if case_ids else self.cases
        return Suite(**{**self.__dict__, "cases": cases, "trials": trials or self.trials})


def endpoint_identity(url: str) -> str:
    """Scheme, host, port and path of the model endpoint, without any credentials it may carry."""
    if not url:
        return "default"
    parts = urlparse(url)
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}{parts.path.rstrip('/')}"


def results_dir(suite_path: Path) -> Path:
    """The folder next to a suite file that holds the results of its runs."""
    return suite_path.parent / "results"


def default_out(suite_path: Path, name: str) -> Path:
    """Where a suite's results go unless the caller names a folder: `results/<suite name>` next to the suite."""
    return results_dir(suite_path) / name


def load_suite(path: Path) -> Suite:
    path = path.resolve()
    root = path.parent
    data = _toml(path)
    tracker = data.get("tracker", {})
    variants = tuple(
        Variant(
            str(item["name"]),
            bool(item.get("skills", True)),
            {name: (root / raw).resolve() for name, raw in item.get("overrides", {}).items()},
        )
        for item in data.get("variants", [])
    )
    if len({variant.name for variant in variants}) != len(variants) or not variants:
        raise ConfigError("suite needs variants with unique names")
    return Suite(
        name=str(data.get("name", path.stem)),
        path=path,
        hypothesis=str(data.get("hypothesis", "")),
        model=str(data["model"]),
        policy=(root / data.get("policy", "policy.toml")).resolve(),
        mode=Mode(data.get("mode", "auto")),
        trials=int(data.get("trials", 3)),
        cases=tuple(load_case(root / "cases" / case_id) for case_id in data["cases"]),
        variants=variants,
        skill_dirs=tuple((root / raw).resolve() for raw in data.get("skill_dirs", ["../skills"])),
        tracker_command=str(tracker.get("command", "{python}")),
        tracker_args=tuple(
            (str((root / arg).resolve()) if arg.endswith(".py") else arg) for arg in tracker.get("args", [])
        ),
        tracker_timeout=float(tracker.get("timeout_seconds", 10)),
    )


def load_case(directory: Path) -> Case:
    data = _toml(directory / "case.toml")
    tracker = data.get("tracker")
    case = Case(
        id=str(data["id"]),
        title=str(data.get("title", data["id"])),
        prompt=str(data["prompt"]).strip(),
        directory=directory.resolve(),
        expected_skills=tuple(data.get("expected_skills", [])),
        forbidden_skills=tuple(data.get("forbidden_skills", [])),
        required_tools=tuple(data.get("required_tools", [])),
        tracker=(directory / tracker).resolve() if tracker else None,
        tracker_fault=str(data.get("tracker_fault", "")),
    )
    if case.id != directory.name:
        raise ConfigError(f"case id {case.id} must match its directory {directory.name}")
    if not case.workspace.is_dir() or not case.checker.is_file():
        raise ConfigError(f"case {case.id} needs a workspace directory and check.py")
    return case


def fingerprint_changes(recorded: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Names of the inputs that differ; cases are compared only where both runs include them."""
    changed = [
        key
        for key in sorted(set(recorded) | set(current))
        if key not in ("cases", "case_inputs") and _comparable(key, recorded.get(key)) != current.get(key)
    ]
    for section in ("cases", "case_inputs"):
        before, after = recorded.get(section, {}), current.get(section, {})
        changed += [
            f"case {case_id}"
            for case_id in sorted(set(before) & set(after))
            if before[case_id] != after[case_id] and f"case {case_id}" not in changed
        ]
    return changed


def merge_fingerprints(recorded: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Add cases seen for the first time; hashes already recorded are kept, so a later change stays detectable."""
    return {
        **recorded,
        "endpoint": current.get("endpoint", recorded.get("endpoint")),
        "cases": {**current.get("cases", {}), **recorded.get("cases", {})},
        "case_inputs": {**current.get("case_inputs", {}), **recorded.get("case_inputs", {})},
    }


def endpoint_digest(identity: str) -> str:
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def _comparable(key: str, value: Any) -> Any:
    """Older results stored the endpoint identity as text; compare it in today's hashed form."""
    if key == "endpoint" and isinstance(value, str) and not re.fullmatch(r"[0-9a-f]{16}", value):
        return endpoint_digest(value)
    return value


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "missing"


def case_inputs_hash(case: Case, tracker: Path) -> str:
    """What a case is judged against: its request, its starting files and its tracker data, never the checker."""
    digest = hashlib.sha256()
    digest.update(case.prompt.encode() + b"\0" + tree_hash(case.workspace).encode() + b"\0")
    digest.update(hashlib.sha256(tracker.read_bytes()).digest() if tracker.is_file() else b"missing")
    return digest.hexdigest()


def tree_hash(directory: Path) -> str:
    """One hash over the relative paths and bytes of every file in a directory, skipping Python caches."""
    if not directory.is_dir():
        return "missing"
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            digest.update(str(path.relative_to(directory)).encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from None
