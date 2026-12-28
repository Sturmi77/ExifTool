"""Lets Immich look for faces again in photos that were turned."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable

from src.core.gap_index import utc_now
from src.core.immich import Immich

logger = logging.getLogger(__name__)

WINDOW = 200  # so viele Fotos bearbeitet Immich höchstens gleichzeitig für uns
POLL = 10
RETRY = 60
PATIENCE = 15 * 60


class FaceRefresher:
    """Metadata and preview first, faces once the new preview exists.

    Immich looks for faces in its preview, so an early request would still see
    the photo lying on its side. The waiting list survives a restart.
    """

    def __init__(self, db_path: Path, immich: Immich):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.immich = immich
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        # state: '' wartet, 'preview' Vorschau angefordert, 'done', 'missing' nicht in Immich
        # rev: Stand, für den die Zeile gilt.
        # again: Noch einmal gedreht, während Immich an der Vorschau saß. Diese muss erst
        # fertig sein, sonst gälte sie als die Vorschau zur neuen Drehung.
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS photos (
                relpath TEXT PRIMARY KEY,
                added_at TEXT NOT NULL,
                rev INTEGER NOT NULL,
                state TEXT NOT NULL DEFAULT '',
                previews TEXT,
                since REAL,
                again INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.commit()
        self._error: str | None = None
        self._progress = 0.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ── Warteliste ────────────────────────────────────────────────────────
    def submit(self, relpaths: Iterable[str]) -> int:
        """Queue turned photos; files outside the library are ignored."""
        now, rev = utc_now(), time.time_ns()
        rows = [(rel, now, rev) for rel in relpaths if self.immich.library_path(rel)]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO photos (relpath, added_at, rev) VALUES (?, ?, ?)
                ON CONFLICT(relpath) DO UPDATE SET added_at=excluded.added_at, rev=excluded.rev,
                    again=(state='preview'), state=CASE state WHEN 'preview' THEN state ELSE '' END
                """,
                rows,
            )
        self._wake.set()
        return len(rows)

    def unreported(self, turned: dict[str, str]) -> list[str]:
        """Photos of the library turned (path -> time) without Immich knowing."""
        with self._lock:
            known = dict(self._conn.execute("SELECT relpath, added_at FROM photos").fetchall())
        return [
            rel for rel, when in turned.items()
            if self.immich.library_path(rel) and when > known.get(rel, "")
        ]

    def missing(self) -> list[str]:
        return [row["relpath"] for row in self._rows("missing", -1)]

    def status(self) -> dict:
        with self._lock:
            counts = dict(self._conn.execute("SELECT state, COUNT(*) FROM photos GROUP BY state").fetchall())
        return {
            "waiting": counts.get("", 0) + counts.get("preview", 0),
            "done": counts.get("done", 0),
            "missing": counts.get("missing", 0),
            "error": self._error,
        }

    def _rows(self, state: str, limit: int) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM photos WHERE state=? ORDER BY rev, relpath LIMIT ?", (state, limit)
            ).fetchall()

    def _set(self, rows: list[sqlite3.Row], state: str) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                "UPDATE photos SET state=?, again=0 WHERE relpath=? AND rev=?",
                [(state, row["relpath"], row["rev"]) for row in rows],
            )

    def _set_requested(self, rows: list[sqlite3.Row], assets: dict[str, list[dict]]) -> None:
        """Remember the old previews; a turn since *rows* were read needs another round."""
        with self._lock, self._conn:
            self._conn.executemany(
                "UPDATE photos SET state='preview', previews=?, since=?, again=(rev<>?) WHERE relpath=?",
                [(json.dumps(self._previews(assets[row["relpath"]])), time.time(), row["rev"], row["relpath"])
                 for row in rows],
            )

    # ── Ablauf ────────────────────────────────────────────────────────────
    def step(self) -> bool:
        """Move every photo on as far as Immich is; True while some are waiting."""
        self._check_previews()
        self._request_previews()
        return self.status()["waiting"] > 0

    def _assets(self, rows: list[sqlite3.Row]) -> dict[str, list[dict]]:
        """relpath -> its assets; paths that Immich does not know are left out."""
        # Ist der Ordner nicht mehr zugeordnet, gilt das Foto als nicht gefunden.
        paths = {row["relpath"]: self.immich.library_path(row["relpath"]) for row in rows}
        found = self.immich.find([path for path in paths.values() if path])
        return {rel: found[path] for rel, path in paths.items() if path in found}

    @staticmethod
    def _previews(assets: list[dict]) -> dict[str, str | None]:
        return {asset["id"]: asset.get("thumbhash") for asset in assets}

    def _is_renewed(self, row: sqlite3.Row, assets: list[dict]) -> bool:
        """Every asset of the file has another preview than before."""
        before = json.loads(row["previews"])
        return all(before.get(id_) != now for id_, now in self._previews(assets).items())

    def _request_previews(self) -> None:
        with self._lock:
            busy = self._conn.execute("SELECT COUNT(*) FROM photos WHERE state='preview'").fetchone()[0]
        rows = self._rows("", max(0, WINDOW - busy))
        if not rows:
            return
        assets = self._assets(rows)
        self._set([row for row in rows if row["relpath"] not in assets], "missing")
        ids = [asset["id"] for found in assets.values() for asset in found]
        if ids:
            self.immich.run_job(ids, "refresh-metadata")
            self.immich.run_job(ids, "regenerate-thumbnail")
            # Erst jetzt weiterrücken: Nach einem Abbruch wird lieber doppelt angefragt.
            self._set_requested([row for row in rows if row["relpath"] in assets], assets)
            self._progress = time.time()

    def _check_previews(self) -> None:
        rows = self._rows("preview", -1)
        if not rows:
            return
        assets = self._assets(rows)
        self._set([row for row in rows if row["relpath"] not in assets], "missing")
        ready = [
            row for row in rows
            if row["relpath"] in assets and self._is_renewed(row, assets[row["relpath"]])
        ]
        if ready:
            self._progress = time.time()
        else:
            # Manche Vorschau ändert sich nicht, etwa weil sie schon stimmte.
            # Solange Immich andere Fotos abarbeitet, ist aber nur die Schlange lang.
            ready = [
                row for row in rows
                if row["relpath"] in assets
                and time.time() - max(row["since"], self._progress) > PATIENCE
            ]
        self._set([row for row in ready if row["again"]], "")
        ready = [row for row in ready if not row["again"]]
        if ready:
            self.immich.run_job(
                [asset["id"] for row in ready for asset in assets[row["relpath"]]], "refresh-faces"
            )
            self._set(ready, "done")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="immich-faces", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                pause = POLL if self.step() else None
                self._error = None
            except Exception as exc:
                logger.warning("Gesichter konnten nicht angefordert werden: %s", exc)
                self._error, pause = str(exc), RETRY
            if not self._stop.is_set():
                self._wake.wait(pause)

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        with self._lock:
            self._conn.close()
