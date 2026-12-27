"""Favourite places, stored as a small JSON file next to the databases."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path


class Places:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        try:
            places = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        return sorted(places, key=lambda place: place["name"].casefold())

    def save(self, name: str, lat: float, lon: float) -> None:
        """Add a place; an existing one with the same name is replaced."""
        with self._lock:
            places = [p for p in self.all() if p["name"] != name]
            self._write([*places, {"name": name, "lat": lat, "lon": lon}])

    def delete(self, name: str) -> None:
        with self._lock:
            self._write([p for p in self.all() if p["name"] != name])

    def _write(self, places: list[dict]) -> None:
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(places, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)
