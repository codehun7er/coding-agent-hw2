import threading
from typing import Any

from .updater import Market


class Scheduler:
    """Checks the due marketplaces once at start and then every minute for sources whose interval has passed.

    Checks run on a background thread one at a time, so a slow gated update never blocks the dialog.
    """

    def __init__(self, market: Market, tick_seconds: float = 60.0) -> None:
        self._market = market
        self._tick = tick_seconds
        self._stop = threading.Event()
        self._busy = threading.Lock()
        self._thread = threading.Thread(target=self._loop, name="market-scheduler", daemon=True)

    def start(self) -> "Scheduler":
        if self._market.sources():
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def check_now(self) -> list[dict[str, Any]]:
        with self._busy:
            return self._market.check_all()

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._busy:
                try:
                    self._market.check_all(only_due=True)
                except Exception as error:
                    self._market.note("market_error", {"stage": "schedule", "error": str(error)})
            self._stop.wait(self._tick)
