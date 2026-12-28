"""Small client for the Immich API (tested against the 3.4 specification)."""
from __future__ import annotations

import logging
import os
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

# Mehr Rechte braucht der API-Key nicht.
PERMISSIONS = ("asset.read", "asset.upload", "job.create")
PORTION = 200


class ImmichError(RuntimeError):
    """Immich answered with an error or not at all."""


class ImmichDenied(ImmichError):
    """The API key is invalid or lacks a permission."""


def parse_path_map(raw: str) -> dict[str, str]:
    """"dir2=/mnt/photo/Fotos,dir3=/x" -> {"dir2": "/mnt/photo/Fotos", ...}."""
    result = {}
    for part in raw.split(","):
        ours, sep, theirs = part.partition("=")
        if sep and ours.strip().strip("/") and theirs.strip():
            result[ours.strip().strip("/")] = theirs.strip().rstrip("/")
        elif part.strip():
            logger.error("IMMICH_PATH_MAP: Eintrag %r ignoriert", part.strip())
    return result


class Immich:
    def __init__(self, url: str, api_key: str, path_map: dict[str, str] | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.path_map = path_map or {}
        self._http = httpx.Client(
            base_url=url.rstrip("/").removesuffix("/api") + "/api/",
            headers={"x-api-key": api_key, "accept": "application/json"},
            timeout=httpx.Timeout(30, read=300, write=300),
            transport=transport,
        )

    @classmethod
    def from_env(cls) -> "Immich | None":
        url = os.environ.get("IMMICH_URL", "").strip()
        key = os.environ.get("IMMICH_API_KEY", "").strip()
        if not url or not key:
            return None
        return cls(url, key, parse_path_map(os.environ.get("IMMICH_PATH_MAP", "")))

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, **kwargs):
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ImmichError(f"Immich nicht erreichbar ({type(exc).__name__}).") from exc
        if response.status_code in (401, 403):
            raise ImmichDenied("Immich lehnt den API-Key ab oder ihm fehlt ein Recht.")
        if response.is_error:
            try:
                detail = response.json().get("message", "")
            except (ValueError, AttributeError):
                detail = ""
            raise ImmichError(f"Immich meldet Fehler {response.status_code}. {detail}".strip())
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ImmichError("Unerwartete Antwort – stimmt IMMICH_URL?") from exc

    def missing_permissions(self) -> list[str]:
        granted = self._call("GET", "api-keys/me")["permissions"]
        return [] if "all" in granted else [p for p in PERMISSIONS if p not in granted]

    # ── Externe Bibliothek ────────────────────────────────────────────────
    def library_path(self, relpath: str) -> str | None:
        """Where Immich sees our file, if IMMICH_PATH_MAP covers it."""
        for ours in sorted(self.path_map, key=len, reverse=True):
            if relpath.startswith(ours + "/"):
                return self.path_map[ours] + relpath[len(ours):]
        return None

    def find(self, paths: list[str]) -> dict[str, list[dict]]:
        """Library assets by path; one file can belong to several libraries."""
        found: dict[str, list[dict]] = {}
        for start in range(0, len(paths), PORTION):
            portion = paths[start:start + PORTION]
            data = self._call("POST", "search/metadata", json={
                "filter": {"originalPath": {"in": portion}}, "size": 1000,
            })
            for asset in data["assets"]["items"]:
                if asset["originalPath"] in portion:
                    found.setdefault(asset["originalPath"], []).append(asset)
        return found

    def run_job(self, ids: list[str], name: str) -> None:
        for start in range(0, len(ids), PORTION):
            self._call("POST", "assets/jobs", json={
                "assetIds": ids[start:start + PORTION], "name": name,
            })

    def refresh(self, paths: list[str]) -> int:
        """Let Immich read the given library files again; returns the matches."""
        found = self.find(paths)
        self.run_job([a["id"] for assets in found.values() for a in assets], "refresh-metadata")
        return len(found)

    # ── Übergabe ──────────────────────────────────────────────────────────
    def existing(self, checksums: list[str]) -> dict[str, dict]:
        """SHA1 -> {"id", "trashed"} for files Immich already has."""
        result = {}
        for start in range(0, len(checksums), PORTION):
            portion = checksums[start:start + PORTION]
            data = self._call("POST", "assets/bulk-upload-check", json={
                "assets": [{"id": c, "checksum": c} for c in portion],
            })
            for item in data["results"]:
                if item.get("assetId"):
                    result[item["id"]] = {
                        "id": item["assetId"], "trashed": bool(item.get("isTrashed")),
                    }
        return result

    def upload(self, path: Path, sha1: str) -> str:
        """Upload one file; Immich skips the transfer if it knows the checksum."""
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        stamp = modified.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with path.open("rb") as file:
            data = self._call(
                "POST", "assets",
                headers={"x-immich-checksum": sha1},
                data={"fileCreatedAt": stamp, "fileModifiedAt": stamp, "filename": path.name},
                files={"assetData": (path.name, file, "application/octet-stream")},
            )
        return data["id"]


class LibraryRefresher:
    """Tells Immich about written files in the background."""

    def __init__(self, immich: Immich):
        self.immich = immich
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._state = {"pending": 0, "updated": 0, "missing": 0, "error": None}
        threading.Thread(target=self._run, name="immich-refresh", daemon=True).start()

    def submit(self, relpaths: list[str]) -> None:
        paths = [p for rel in relpaths if (p := self.immich.library_path(rel))]
        if not paths:
            return
        with self._lock:
            if not self._state["pending"]:
                self._state = {"pending": 0, "updated": 0, "missing": 0, "error": None}
            self._state["pending"] += len(paths)
        self._queue.put(paths)

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _run(self) -> None:
        while True:
            paths = self._queue.get()
            found, error = 0, None
            try:
                found = self.immich.refresh(paths)
            except Exception as exc:
                logger.exception("Immich konnte nicht aktualisiert werden")
                error = str(exc)
            with self._lock:
                self._state["pending"] -= len(paths)
                self._state["updated"] += found
                if error:
                    self._state["error"] = error
                else:
                    self._state["missing"] += len(paths) - found
