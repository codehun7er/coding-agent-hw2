import contextlib
import fcntl
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..files import write_atomically
from ..skills import SkillError, directory_digest, parse_skill
from .catalog import Listing, MarketError, Snapshot


@dataclass(frozen=True)
class Installed:
    """A skill version kept in the library: where it came from and the immutable folder holding its files."""

    name: str
    version: str
    source: str
    revision: str
    sha256: str
    path: str
    installed_at: str

    def folder(self, root: Path) -> Path:
        return root / self.path

    @property
    def identity(self) -> str:
        return f"{self.version}:{self.sha256}"


@dataclass
class Lock:
    """The library's record: active versions with their history, and what each marketplace looked like last time."""

    skills: dict[str, dict[str, Any]] = field(default_factory=dict)
    markets: dict[str, dict[str, Any]] = field(default_factory=dict)


class Library:
    """Installed skills. Every version lives in its own folder that never changes after it is written.

    lock.json is the record of which version is active; `active/<name>` is a symlink to that version's folder
    for the skill loader, switched after the record is saved. Every change happens under an exclusive file lock,
    so a scheduler, a chat command and a separate CLI process cannot interleave their updates.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.active = root / "active"
        self._lock_path = root / "lock.json"

    @contextlib.contextmanager
    def mutation(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".mutation.lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def lock(self) -> Lock:
        try:
            raw = json.loads(self._lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return Lock()
        return Lock(raw.get("skills", {}), raw.get("markets", {}))

    def save(self, lock: Lock) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        write_atomically(self._lock_path, (json.dumps(asdict(lock), ensure_ascii=False, indent=2) + "\n").encode())

    def installed(self) -> dict[str, Installed]:
        return {name: Installed(**entry["current"]) for name, entry in self.lock().skills.items()}

    def get(self, name: str) -> Installed | None:
        return self.installed().get(name)

    def history(self, name: str) -> list[Installed]:
        """Earlier versions of a skill, oldest first; rollback returns to the last one."""
        return [Installed(**item) for item in self.lock().skills.get(name, {}).get("history", [])]

    def versions(self, name: str) -> list[Installed]:
        """Every stored version of a skill once, oldest first: history, rolled-back ones and the current one."""
        entry = self.lock().skills.get(name)
        if not entry:
            return []
        unique: dict[str, Installed] = {}
        for item in [*entry.get("history", []), *entry.get("rolled_back", []), entry["current"]]:
            unique[item["sha256"]] = Installed(**item)
        return list(unique.values())

    def held(self, name: str) -> str | None:
        """Identity of a version the user rolled back from; checks do not reinstall it."""
        return self.lock().skills.get(name, {}).get("held")

    def stage(self, snapshot: Snapshot, listing: Listing) -> Installed:
        """Copy a package into a private folder, verify that copy, then publish it as an immutable version folder.

        Symlinks and special files anywhere in the package are refused, so a package cannot pull in files from
        outside its marketplace, and the hash and SKILL.md checked are those of the copy that gets installed.
        """
        source = snapshot.folder(listing)
        _refuse_links(source, listing.name)
        parent = self.root / "store" / listing.name
        parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=parent))
        try:
            copy = staging / listing.name
            shutil.copytree(source, copy, symlinks=True, ignore=shutil.ignore_patterns(".*"))
            _refuse_links(copy, listing.name)
            digest = _verify(copy, listing)
            target = parent / f"{listing.version}-{digest[:12]}"
            if target.exists():
                if directory_digest(target / listing.name) != digest:
                    raise MarketError(f"{listing.name} {listing.version}: stored copy differs from its hash")
            else:
                os.replace(staging, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        relative = (target / listing.name).relative_to(self.root).as_posix()
        return Installed(listing.name, listing.version, snapshot.source, snapshot.revision, digest, relative, now())

    def add(self, record: Installed) -> None:
        """Activate the first version of a skill; refuses if another process installed it meanwhile."""
        with self.mutation():
            if record.name in self.lock().skills:
                raise MarketError(f"{record.name} is already installed; newer versions come through the market check")
            self._replace(record, expected=None)

    def activate(self, record: Installed, *, expected: Installed, permitted: Callable[[], bool] = lambda: True) -> bool:
        """Replace the active version `expected` with `record`; return False if `permitted` says no under the lock.

        Everything is checked under the library lock: `expected` must still be active, so a decision made against
        one baseline cannot overwrite a version someone activated meanwhile, a version the user rolled back from
        stays out, and a caller that withdrew permission (a stopped market) is seen before anything changes.
        """
        with self.mutation():
            if not permitted():
                return False
            entry = self.lock().skills.get(record.name, {})
            if entry.get("held") == record.identity:
                raise MarketError(f"{record.name} {record.version} is held after a rollback")
            self._replace(record, expected=expected)
            return True

    def reconcile(self) -> None:
        """Point every `active/<name>` link at the version lock.json records, repairing a change a crash cut short."""
        if not self._lock_path.exists():
            return
        with self.mutation():
            for name, record in self.installed().items():
                link = self.active / name
                if not link.is_symlink() or link.resolve() != record.folder(self.root).resolve():
                    self._link(record)

    def _replace(self, record: Installed, *, expected: Installed | None) -> Installed | None:
        lock = self.lock()
        entry = lock.skills.get(record.name, {"history": []})
        previous = Installed(**entry["current"]) if "current" in entry else None
        if expected is not None and (previous is None or previous.sha256 != expected.sha256):
            raise MarketError(f"{record.name}: the active version changed while the update was evaluated")
        replaced = previous if previous is not None and previous.sha256 != record.sha256 else None
        if replaced is not None:
            entry["history"] = [*entry.get("history", []), asdict(replaced)]
        entry["current"] = asdict(record)
        entry.pop("held", None)
        lock.skills[record.name] = entry
        self._commit(lock, record)
        return replaced

    def install(self, snapshot: Snapshot, listing: Listing) -> Installed:
        record = self.stage(snapshot, listing)
        self.add(record)
        return record

    def rollback(self, name: str) -> tuple[Installed, Installed]:
        """Return to the version before the current one and hold the rolled-back version out of later checks."""
        with self.mutation():
            lock = self.lock()
            entry = lock.skills.get(name)
            if not entry or not entry.get("history"):
                raise MarketError(f"{name} has no earlier version to roll back to")
            current = Installed(**entry["current"])
            previous = Installed(**entry["history"][-1])
            entry["history"] = entry["history"][:-1]
            entry["current"] = asdict(previous)
            entry["held"] = current.identity
            entry.setdefault("rolled_back", []).append(asdict(current))
            self._commit(lock, previous)
            return previous, current

    def update_market(self, source: str, state: dict[str, Any]) -> None:
        with self.mutation():
            lock = self.lock()
            lock.markets[source] = state
            self.save(lock)

    def _commit(self, lock: Lock, record: Installed) -> None:
        before = self._lock_path.read_bytes() if self._lock_path.exists() else None
        self.save(lock)
        try:
            self._link(record)
        except OSError:
            if before is None:
                self._lock_path.unlink(missing_ok=True)
            else:
                write_atomically(self._lock_path, before)
            raise

    def _link(self, record: Installed) -> None:
        self.active.mkdir(parents=True, exist_ok=True)
        link = self.active / record.name
        temporary = self.active / f".{record.name}.{os.getpid()}"
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(record.folder(self.root).resolve(), target_is_directory=True)
        os.replace(temporary, link)


def _refuse_links(folder: Path, name: str) -> None:
    if folder.is_symlink():
        raise MarketError(f"{name}: the package folder is a symlink")
    for directory, subdirectories, files in os.walk(folder):
        for entry in (*subdirectories, *files):
            mode = os.lstat(Path(directory) / entry).st_mode
            if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise MarketError(f"{name}: {entry} is a symlink or special file, which packages may not contain")


def _verify(copy: Path, listing: Listing) -> str:
    try:
        skill = parse_skill(copy)
    except SkillError as error:
        raise MarketError(f"{listing.name} {listing.version} is not a valid skill package: {error}") from None
    if skill.name != listing.name:
        raise MarketError(f"package folder holds skill {skill.name!r}, the catalog says {listing.name!r}")
    if skill.version != listing.version:
        raise MarketError(f"{listing.name}: SKILL.md says version {skill.version}, catalog says {listing.version}")
    digest = directory_digest(copy)
    if listing.sha256 and listing.sha256 != digest:
        raise MarketError(f"{listing.name} {listing.version}: content hash does not match the catalog")
    return digest


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
