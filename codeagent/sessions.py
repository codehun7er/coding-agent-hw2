from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .events import scrub
from .ids import new_id
from .records import Mode
from .store import Store

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL,
    skills_enabled INTEGER NOT NULL,
    events_path TEXT NOT NULL
)
"""


@dataclass(frozen=True)
class Session:
    """A dialog: an ordered series of runs that share one conversation and one event journal."""

    id: str
    created_at: str
    title: str
    mode: Mode
    skills_enabled: bool
    events_path: Path


def describe(session: Session, runs: int) -> str:
    return f"{session.id}  {session.created_at}  runs={runs}  {session.title}"


class UnknownSession(LookupError):
    pass


class Sessions:
    def __init__(self, store: Store, state: Path) -> None:
        self._store = store
        self._state = state
        store.execute(_SCHEMA)

    def create(self, *, mode: Mode, skills_enabled: bool, events_path: Path | None = None) -> Session:
        session_id = new_id("s")
        path = events_path or self._state / "sessions" / session_id / "events.jsonl"
        self._store.execute(
            "INSERT INTO sessions (id, created_at, mode, skills_enabled, events_path) VALUES (?, ?, ?, ?, ?)",
            (session_id, datetime.now(UTC).isoformat(timespec="seconds"), mode, int(skills_enabled), str(path)),
        )
        return self.get(session_id)

    def get(self, session_id: str) -> Session:
        row = self._store.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            raise UnknownSession(f"unknown session: {session_id}")
        return _session(row)

    def recent(self, limit: int = 50) -> list[Session]:
        rows = self._store.execute("SELECT * FROM sessions ORDER BY created_at DESC, id DESC LIMIT ?", (limit,))
        return [_session(row) for row in rows]

    def set_title(self, session_id: str, title: str) -> None:
        clean = scrub(title)[:80]
        self._store.execute("UPDATE sessions SET title = ? WHERE id = ? AND title = ''", (clean, session_id))

    def set_mode(self, session_id: str, mode: Mode) -> None:
        self._store.execute("UPDATE sessions SET mode = ? WHERE id = ?", (mode, session_id))

    def run_ids(self, session_id: str) -> list[str]:
        return self._store.run_ids(session_id)

    def last_run_id(self, session_id: str) -> str | None:
        ids = self.run_ids(session_id)
        return ids[-1] if ids else None


def _session(row: object) -> Session:
    return Session(
        id=row["id"],
        created_at=row["created_at"],
        title=row["title"],
        mode=Mode(row["mode"]),
        skills_enabled=bool(row["skills_enabled"]),
        events_path=Path(row["events_path"]),
    )
