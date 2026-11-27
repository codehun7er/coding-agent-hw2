import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .policy import Action, Effect
from .schema import object_schema
from .tools import Outcome, Tool, ToolFailure

SKILL_FILE = "SKILL.md"
LOAD_SKILL = "load_skill"

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", re.DOTALL)


class SkillError(ValueError):
    """A SKILL.md that does not follow the Agent Skills format; the message says what to fix."""


@dataclass(frozen=True)
class Skill:
    """A parsed skill: catalog fields the model sees first, and the instructions it loads on demand."""

    name: str
    description: str
    version: str
    body: str
    path: Path
    digest: str
    source: str = "local"

    def entry(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "digest": self.digest,
            "source": self.source,
            "path": str(self.path),
        }


@dataclass(frozen=True)
class Problem:
    path: Path
    message: str


@dataclass(frozen=True)
class Discovery:
    skills: tuple[Skill, ...] = ()
    problems: tuple[Problem, ...] = ()
    disabled: tuple[str, ...] = ()
    shadowed: tuple[Problem, ...] = ()

    def names(self) -> tuple[str, ...]:
        return tuple(skill.name for skill in self.skills)

    def get(self, name: str) -> Skill | None:
        return next((skill for skill in self.skills if skill.name == name), None)


def parse_skill(directory: Path, *, source: str = "local") -> Skill:
    """Read and validate `directory/SKILL.md` against the Agent Skills specification."""
    path = directory / SKILL_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SkillError(f"cannot read {SKILL_FILE}: {error.strerror or error}") from None
    except UnicodeDecodeError:
        raise SkillError(f"{SKILL_FILE} is not UTF-8 text") from None
    match = _FRONTMATTER.match(text)
    if match is None:
        raise SkillError(f"{SKILL_FILE} must start with YAML frontmatter between '---' lines")
    try:
        meta = yaml.safe_load(match.group(1))
    except yaml.YAMLError as error:
        raise SkillError(f"frontmatter is not valid YAML: {_first_line(error)}") from None
    if not isinstance(meta, dict):
        raise SkillError("frontmatter must be a mapping with name and description")
    name = _required_text(meta, "name", 64)
    if not _NAME.fullmatch(name):
        raise SkillError(f"name {name!r} must use lowercase letters, digits and single hyphens")
    if name != directory.name:
        raise SkillError(f"name {name!r} must match the directory name {directory.name!r}")
    description = _required_text(meta, "description", 1024)
    metadata = meta.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise SkillError("metadata must be a mapping")
    allowed = meta.get("allowed-tools") or ""
    if not isinstance(allowed, str):
        raise SkillError("allowed-tools must be a space-separated string")
    body = match.group(2).strip()
    if not body:
        raise SkillError(f"{SKILL_FILE} has no instructions after the frontmatter")
    return Skill(
        name=name,
        description=" ".join(description.split()),
        version=str(metadata.get("version", "0")),
        body=body,
        path=directory.resolve(),
        digest=directory_digest(directory),
        source=source,
    )


def discover(sources: Iterable[tuple[Path, str]], disabled: Iterable[str] = ()) -> Discovery:
    """Find skills in each `(directory, source)`; a broken skill becomes a problem and the rest still load.

    A name found twice keeps its first occurrence, so earlier directories take precedence. A symlinked skill
    folder is resolved once before anything is read, so a version switch cannot mix two versions in one skill.
    """
    off = set(disabled)
    skills: dict[str, Skill] = {}
    problems: list[Problem] = []
    skipped: list[str] = []
    shadowed: list[Problem] = []
    for root, source in sources:
        if not root.is_dir():
            continue
        for entry in sorted(child for child in root.iterdir() if child.is_dir() and not child.name.startswith(".")):
            directory = entry.resolve()
            if directory.name != entry.name or not (directory / SKILL_FILE).exists():
                continue
            try:
                skill = parse_skill(directory, source=source)
            except SkillError as error:
                problems.append(Problem(directory, str(error)))
                continue
            if skill.name in skills:
                winner = skills[skill.name]
                shadowed.append(Problem(directory, f"{skill.name} from {winner.source} takes precedence"))
            elif skill.name in off:
                skipped.append(skill.name)
            else:
                skills[skill.name] = skill
    return Discovery(tuple(skills.values()), tuple(problems), tuple(sorted(set(skipped))), tuple(shadowed))


def directory_digest(directory: Path) -> str:
    """Hash every file of a skill directory with its relative path, so any edit gives a new digest."""
    digest = hashlib.sha256()
    for path in sorted(p for p in directory.rglob("*") if p.is_file() and not _hidden(p, directory)):
        digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


@dataclass(frozen=True)
class Catalog:
    """The skills one run may load, frozen when the run starts so later installs or updates do not affect it."""

    skills: tuple[Skill, ...] = field(default_factory=tuple)

    def get(self, name: str) -> Skill | None:
        return next((skill for skill in self.skills if skill.name == name), None)

    def prompt(self) -> str:
        if not self.skills:
            return ""
        lines = "\n".join(f"- {skill.name}: {skill.description}" for skill in self.skills)
        return (
            "Skills are instructions for specific kinds of work. Only their names and descriptions are listed here:\n"
            f"{lines}\n"
            f"If one fits the user's request, call {LOAD_SKILL} with its name before you start and follow the "
            "instructions it returns. If none fits, work without a skill. Skills never change what the runtime allows."
        )

    def tool(self) -> Tool:
        return Tool(
            name=LOAD_SKILL,
            description="Load the full instructions of a skill from the catalog in the system prompt.",
            parameters=object_schema(
                {"name": {"type": "string", "minLength": 1, "enum": [skill.name for skill in self.skills]}},
                ("name",),
            ),
            effect=Effect.READ,
            retryable=True,
            metered=False,
            execute=self._load,
            act=lambda arguments: Action(Effect.READ, tool=LOAD_SKILL),
        )

    def _load(self, arguments: dict[str, Any], limit: int) -> Outcome:
        skill = self.get(arguments["name"])
        if skill is None:
            raise ToolFailure(f"unknown skill: {arguments['name']}")
        size = len(skill.body.encode())
        if size > limit:
            raise ToolFailure(
                f"skill {skill.name} has {size} bytes of instructions, more than the {limit} bytes a tool result may "
                "carry; it cannot be delivered in full, so it is not loaded"
            )
        resources = (
            sorted(
                path.relative_to(skill.path).as_posix()
                for path in skill.path.rglob("*")
                if path.is_file() and path.name != SKILL_FILE and not _hidden(path, skill.path)
            )
            if skill.path.is_dir()
            else []
        )
        fields = {"name": skill.name, "version": skill.version, "digest": skill.digest[:12], "resources": resources}
        note = {"name": skill.name, "version": skill.version, "digest": skill.digest, "source": skill.source}
        return Outcome(True, fields, {"instructions": skill.body}, notes=(("skill_loaded", note),))


def catalog_from_entries(entries: Sequence[dict[str, Any]], bodies: dict[str, str]) -> Catalog:
    """Rebuild a pinned catalog from what a run stored: catalog entries and instruction bodies by digest."""
    return Catalog(
        tuple(
            Skill(
                name=entry["name"],
                description=entry["description"],
                version=entry["version"],
                body=bodies[entry["digest"]],
                path=Path(entry["path"]),
                digest=entry["digest"],
                source=entry.get("source", "local"),
            )
            for entry in entries
        )
    )


def _required_text(meta: dict[str, Any], key: str, limit: int) -> str:
    if key not in meta or meta[key] is None:
        raise SkillError(f"frontmatter needs a non-empty '{key}'")
    value = meta[key]
    if not isinstance(value, str):
        raise SkillError(f"'{key}' must be text, YAML read {value!r}; put the value in quotes")
    if not value.strip():
        raise SkillError(f"frontmatter needs a non-empty '{key}'")
    if len(value) > limit:
        raise SkillError(f"'{key}' is longer than {limit} characters")
    return value.strip()


def _hidden(path: Path, root: Path) -> bool:
    return any(part.startswith(".") for part in path.relative_to(root).parts)


def _first_line(error: Exception) -> str:
    return str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
