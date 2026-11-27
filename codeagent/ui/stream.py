import contextlib
import json
import queue
import threading
from dataclasses import asdict, dataclass
from typing import Any

from ..events import Event, EventLog

_LISTENER_CAPACITY = 2000


def masked(data: dict[str, Any]) -> dict[str, Any]:
    """The same credential masking the event journal applies, for data that never passes through a journal."""
    return EventLog.disabled().emit("masked", data).data


@dataclass(frozen=True)
class Message:
    """One item of the browser stream: `event` for journal events, other kinds for UI and system notices."""

    seq: int
    kind: str
    data: dict[str, Any]

    def sse(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False, default=str)
        return f"id: {self.seq}\nevent: {self.kind}\ndata: {payload}\n\n"


class Listener:
    """The queue of one connected client; a client too slow to keep up loses messages instead of blocking agents."""

    def __init__(self, owner: "Broadcaster") -> None:
        self._owner = owner
        self._queue: queue.Queue[Message] = queue.Queue(maxsize=_LISTENER_CAPACITY)

    def offer(self, message: Message) -> None:
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(message)

    def next(self, timeout: float) -> Message | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self._owner.drop(self)


class Broadcaster:
    """Fans messages out to every connected client; safe to call from any thread."""

    def __init__(self) -> None:
        self._listeners: set[Listener] = set()
        self._lock = threading.Lock()
        self._seq = 0

    def listen(self) -> Listener:
        listener = Listener(self)
        with self._lock:
            self._listeners.add(listener)
        return listener

    def drop(self, listener: Listener) -> None:
        with self._lock:
            self._listeners.discard(listener)

    def publish(self, kind: str, data: dict[str, Any]) -> Message:
        with self._lock:
            self._seq += 1
            message = Message(self._seq, kind, masked(data))
            listeners = list(self._listeners)
        for listener in listeners:
            listener.offer(message)
        return message

    def journal(self, event: Event) -> None:
        """Subscriber for a session journal: the event is already masked by the journal."""
        with self._lock:
            self._seq += 1
            message = Message(self._seq, "event", asdict(event))
            listeners = list(self._listeners)
        for listener in listeners:
            listener.offer(message)
