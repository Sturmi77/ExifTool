"""SQLite journal of metadata changes; the basis for undo."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from src.core.gap_index import utc_now


class ChangeLog:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                action TEXT NOT NULL,
                folder TEXT NOT NULL,
                tags TEXT NOT NULL,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL REFERENCES batches(id),
                relpath TEXT NOT NULL,
                before TEXT NOT NULL,
                after TEXT,
                undone_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_entries_batch ON entries(batch_id);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def begin(
        self,
        action: str,
        folder: str,
        tags: list[str],
        before: dict[str, dict],
        batch_id: int | None = None,
    ) -> int:
        """Store the old values. Must succeed before any file is written.

        Large selections arrive in portions; *batch_id* adds to the same change.
        """
        with self._lock, self._conn:
            if batch_id is None:
                cur = self._conn.execute(
                    "INSERT INTO batches (created_at, action, folder, tags) VALUES (?, ?, ?, ?)",
                    (utc_now(), action, folder, json.dumps(tags)),
                )
                batch_id = int(cur.lastrowid)
            elif not self._conn.execute(
                "SELECT 1 FROM batches WHERE id=? AND action=? AND folder=? AND tags=?",
                (batch_id, action, folder, json.dumps(tags)),
            ).fetchone():
                raise ValueError("Die Portion passt nicht zur begonnenen Änderung.")
            self._conn.executemany(
                "INSERT INTO entries (batch_id, relpath, before) VALUES (?, ?, ?)",
                [(batch_id, rel, json.dumps(values)) for rel, values in before.items()],
            )
        return batch_id

    def finish(
        self, batch_id: int, after: dict[str, dict], error: str | None = None
    ) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                "UPDATE entries SET after=? WHERE batch_id=? AND relpath=?",
                [(json.dumps(values), batch_id, rel) for rel, values in after.items()],
            )
            if error:
                self._conn.execute(
                    "UPDATE batches SET error=? WHERE id=?", (error, batch_id)
                )

    def mark_undone(self, entry_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE entries SET undone_at=? WHERE id=?", (utc_now(), entry_id)
            )

    def get_batch(self, batch_id: int, limit: int = -1) -> dict | None:
        """One change with its first *limit* entries, all by default."""
        with self._lock:
            batch = self._conn.execute(
                "SELECT * FROM batches WHERE id=?", (batch_id,)
            ).fetchone()
            rows = self._conn.execute(
                "SELECT * FROM entries WHERE batch_id=? ORDER BY id LIMIT ?", (batch_id, limit)
            ).fetchall()
            files, undone = self._conn.execute(
                "SELECT COUNT(*), COUNT(undone_at) FROM entries WHERE batch_id=?", (batch_id,)
            ).fetchone()
        if batch is None:
            return None
        result = dict(batch)
        result.update(tags=json.loads(result["tags"]), files=files, undone=undone)
        result["entries"] = [
            {
                **dict(row),
                "before": json.loads(row["before"]),
                "after": json.loads(row["after"]) if row["after"] else None,
            }
            for row in rows
        ]
        return result

    def turned(self) -> dict[str, str]:
        """Photos that are turned differently than before -> time of the last change."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT e.relpath, MAX(b.created_at) FROM entries e JOIN batches b ON b.id = e.batch_id
                WHERE b.tags LIKE '%"Orientation"%' AND e.after IS NOT NULL AND e.undone_at IS NULL
                    -- Nach einem Fehler beim Schreiben ist der Wert gleich geblieben.
                    AND CAST(COALESCE(json_extract(e.before, '$."IFD0:Orientation"'), 1) AS TEXT)
                     <> CAST(COALESCE(json_extract(e.after, '$."IFD0:Orientation"'), 1) AS TEXT)
                GROUP BY e.relpath
                """
            ).fetchall()
        return dict(rows)

    def list_batches(self, limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
            rows = self._conn.execute(
                """
                SELECT b.*, COUNT(e.id) AS files, COUNT(e.undone_at) AS undone
                FROM batches b LEFT JOIN entries e ON e.batch_id = b.id
                GROUP BY b.id ORDER BY b.id DESC LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [dict(row) for row in rows], int(total)
