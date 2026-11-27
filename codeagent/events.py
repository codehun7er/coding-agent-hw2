import json
import os
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

_SECRET_NAMES = frozenset({"authorization", "token", "access_token", "refresh_token", "password", "secret"})
_SECRET_SUFFIXES = ("api_key", "_secret", "_password", "_token")
_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$")
_SECRET_PATTERNS = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}|\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_MIN_SECRET_LENGTH = 8
_JSON_SCRUB_LIMIT = 200_000


@dataclass(frozen=True)
class Event:
    """One line of the event journal: what happened, when, and which session and run it belongs to."""

    id: str
    time: str
    session_id: str
    run_id: str | None
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    actor: str = "agent"

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=str)

    @classmethod
    def from_json(cls, line: str) -> "Event":
        raw = json.loads(line)
        return cls(
            id=raw["id"],
            time=raw["time"],
            session_id=raw["session_id"],
            run_id=raw.get("run_id"),
            type=raw["type"],
            data=raw.get("data") or {},
            actor=raw.get("actor", "agent"),
        )


Subscriber = Callable[[Event], None]


class EventLog:
    """Appends events of one session to a JSONL file and hands each one to the subscribers in order.

    Before anything is written or delivered, values under credential-like keys are masked, and every string is
    scrubbed of the values of credential-like environment variables and of common key formats.
    """

    def __init__(self, path: Path | None, session_id: str) -> None:
        self.path = path
        self.session_id = session_id
        self._subscribers: list[Subscriber] = []
        self._lock = threading.Lock()
        self._counter = self._last_number()
        self._torn = False
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._torn = _ends_without_newline(path)

    @classmethod
    def disabled(cls) -> "EventLog":
        return cls(None, "none")

    def subscribe(self, subscriber: Subscriber) -> Callable[[], None]:
        self._subscribers.append(subscriber)
        return lambda: self._subscribers.remove(subscriber)

    def emit(
        self, type_: str, data: dict[str, Any] | None = None, *, run_id: str | None = None, actor: str = "agent"
    ) -> Event:
        with self._lock:
            self._counter += 1
            event = Event(
                id=f"{self.session_id}-e{self._counter:05d}",
                time=datetime.now().astimezone().isoformat(timespec="milliseconds"),
                session_id=self.session_id,
                run_id=run_id,
                type=type_,
                data=_masked(data or {}, _secret_values()),
                actor=actor,
            )
            if self.path is not None:
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(("\n" if self._torn else "") + event.to_json() + "\n")
                self._torn = False
        for subscriber in list(self._subscribers):
            subscriber(event)
        return event

    def events(self) -> list[Event]:
        return [] if self.path is None else read_events(self.path)

    def _last_number(self) -> int:
        if self.path is None or not self.path.exists():
            return 0
        last = 0
        for event in iter_events(self.path):
            _, _, number = event.id.rpartition("-e")
            if number.isdigit():
                last = max(last, int(number))
        return last


def iter_events(path: Path) -> Iterator[Event]:
    """Read a JSONL journal line by line, skipping a torn line that a crash may leave behind."""
    for record in read_json_lines(path):
        try:
            yield Event.from_json(json.dumps(record))
        except KeyError:
            continue


def read_json_lines(path: Path) -> Iterator[dict[str, Any]]:
    """Decode each line on its own, so a line torn inside a multibyte character or a JSON value is skipped."""
    with path.open("rb") as stream:
        for raw in stream:
            try:
                record = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(record, dict):
                yield record


def read_events(path: Path) -> list[Event]:
    return list(iter_events(path))


def append_line(path: Path, line: str) -> None:
    """Append one JSONL line, first ending a torn last line so it cannot swallow the new record."""
    prefix = "\n" if _ends_without_newline(path) else ""
    with path.open("a", encoding="utf-8") as stream:
        stream.write(prefix + line + "\n")


def _ends_without_newline(path: Path) -> bool:
    if not path.exists() or path.stat().st_size == 0:
        return False
    with path.open("rb") as stream:
        stream.seek(-1, os.SEEK_END)
        return stream.read(1) != b"\n"


def _secret_values() -> list[str]:
    return sorted(
        (
            value
            for name, value in os.environ.items()
            if _SECRET_ENV.search(name.upper()) and len(value) >= _MIN_SECRET_LENGTH
        ),
        key=len,
        reverse=True,
    )


def _masked(value: Any, secrets_: list[str]) -> Any:
    if isinstance(value, dict):
        return {key: "***" if _secret(str(key)) else _masked(item, secrets_) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_masked(item, secrets_) for item in value]
    if isinstance(value, str):
        return _scrub_text(value, secrets_)
    return value


def redact(value: Any) -> Any:
    """Mask credentials anywhere in a JSON-like value, the same way journal events are masked."""
    return _masked(value, _secret_values())


def scrub(text: str) -> str:
    """Mask credentials in free text, including credential fields inside a JSON document held as text."""
    return _scrub_text(text, _secret_values())


def _scrub_text(text: str, secrets_: list[str]) -> str:
    stripped = text.lstrip()
    if stripped[:1] in ("{", "[") and len(text) <= _JSON_SCRUB_LIMIT:
        try:
            document = json.loads(text)
        except json.JSONDecodeError:
            document = None
        if isinstance(document, dict | list):
            masked = _masked(document, secrets_)
            if masked != document:
                text = json.dumps(masked, ensure_ascii=False)
    for secret in secrets_:
        text = text.replace(secret, "***")
    return _SECRET_PATTERNS.sub("***", text)


def _secret(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SECRET_NAMES or lowered.endswith(_SECRET_SUFFIXES)
