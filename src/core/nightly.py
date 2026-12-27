"""Start the gap scan once a day at a fixed local time."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, time, timedelta

logger = logging.getLogger(__name__)


def parse_time(raw: str) -> time | None:
    if not raw.strip():
        return None
    try:
        return datetime.strptime(raw.strip(), "%H:%M").time()
    except ValueError:
        logger.error("SCAN_TIME %r ist keine Uhrzeit (HH:MM), kein täglicher Scan", raw)
        return None


def next_run(at: time, now: datetime) -> datetime:
    candidate = datetime.combine(now.date(), at)
    return candidate if candidate > now else candidate + timedelta(days=1)


class DailyTask:
    def __init__(self, at: time, action: Callable[[], object]):
        self.at = at
        self.action = action
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="daily-scan", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        due = next_run(self.at, datetime.now())
        # Kurze Schritte, damit Zeitumstellung und Uhrkorrekturen nicht stören.
        while not self._stop.wait(30):
            now = datetime.now()
            if now < due:
                continue
            due = next_run(self.at, now)
            try:
                self.action()
            except Exception as exc:
                logger.warning("Täglicher Scan nicht gestartet: %s", exc)
