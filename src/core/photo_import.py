"""Check the import folder and hand its files over to Immich."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
from pathlib import Path

from src.core.exiftool import SCAN_TAGS, ExifToolWrapper
from src.core.filename_date import date_from_filename
from src.core.gap_index import utc_now
from src.core.immich import Immich, ImmichDenied, ImmichError
from src.core.paths import resolve_folder, walk_photos
from src.core.utils import IMAGE_EXTS, parse_exif_date

logger = logging.getLogger(__name__)

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".3gp", ".mts", ".m2ts"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS
PORTION = 50
MAX_FAILURES = 3

# open: noch nicht geprüft; new: fehlt in Immich; sent: in Immich;
# changed: nach der Übergabe geändert; trashed: in Immich im Papierkorb
STATES = ("open", "new", "sent", "changed", "trashed")


class ImportStore:
    """Last known state of every file in the import folder."""

    def __init__(self, db_path: Path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS files (
                relpath TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                sha1 TEXT NOT NULL,
                has_date INTEGER,
                has_gps INTEGER,
                name_date INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'open',
                asset_id TEXT,
                error TEXT,
                sent_at TEXT
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _query(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params)]

    def all(self) -> dict[str, dict]:
        return {r["relpath"]: r for r in self._query("SELECT * FROM files ORDER BY relpath")}

    def get(self, relpaths) -> dict[str, dict]:
        """Only the given files, at most one portion."""
        rels = list(relpaths)
        marks = ",".join("?" * len(rels))
        rows = self._query(f"SELECT * FROM files WHERE relpath IN ({marks})", rels)
        return {row["relpath"]: row for row in rows}

    def save(self, rows: list[dict]) -> None:
        """Store freshly read files; the known asset stays for comparison."""
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO files (relpath, fingerprint, sha1, has_date, has_gps, name_date)
                VALUES (:relpath, :fingerprint, :sha1, :has_date, :has_gps, :name_date)
                ON CONFLICT(relpath) DO UPDATE SET
                    fingerprint=excluded.fingerprint, sha1=excluded.sha1,
                    has_date=excluded.has_date, has_gps=excluded.has_gps,
                    name_date=excluded.name_date, state='open', error=NULL
                """,
                rows,
            )

    def set_state(self, relpath: str, state: str, asset_id: str | None = None,
                  error: str | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE files SET state=?, error=?, asset_id=COALESCE(?, asset_id),
                    sent_at=CASE WHEN ?='sent' THEN COALESCE(sent_at, ?) ELSE sent_at END
                WHERE relpath=?
                """,
                (state, error, asset_id, state, utc_now(), relpath),
            )

    def forget(self, relpaths: list[str]) -> None:
        """Files were edited: read them again on the next check."""
        with self._lock, self._conn:
            self._conn.executemany(
                "UPDATE files SET fingerprint='', state='open', error=NULL WHERE relpath=?",
                [(rel,) for rel in relpaths],
            )

    def delete(self, relpaths) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                "DELETE FROM files WHERE relpath=?", [(rel,) for rel in relpaths]
            )

    def gap_names(self, subdir: str, gap: str) -> set[str]:
        """Names directly in *subdir* without date or GPS."""
        column = {"date": "has_date", "gps": "has_gps"}[gap]
        return {
            rel.rsplit("/", 1)[-1]
            for rel, row in self.all().items()
            if rel.rpartition("/")[0] == subdir and row[column] == 0
        }

    def ready(self) -> dict:
        """How many files a hand-over would send, and how many it leaves out."""
        rows = self.all().values()
        new = [row for row in rows if row["state"] == "new"]
        undated = sum(row["has_date"] == 0 for row in new)
        changed = [row for row in rows if row["state"] == "changed"]
        return {"ready": len(new) - undated, "undated": undated, "changed": len(changed),
                "changed_undated": sum(row["has_date"] == 0 for row in changed)}

    def open_count(self) -> int:
        return self._query("SELECT COUNT(*) AS n FROM files WHERE state!='sent'")[0]["n"]

    def folders(self) -> list[dict]:
        result: dict[str, dict] = {}
        for rel, row in self.all().items():
            subdir = rel.rpartition("/")[0]
            folder = result.setdefault(subdir, {
                "subdir": subdir, "total": 0, "no_date": 0, "name_date": 0, "no_gps": 0,
                **dict.fromkeys(STATES, 0),
            })
            folder["total"] += 1
            folder[row["state"]] += 1
            folder["no_gps"] += row["has_gps"] == 0
            if row["has_date"] == 0:
                folder["no_date"] += 1
                folder["name_date"] += row["name_date"]
        return list(result.values())

    def problems(self, limit: int = 100) -> list[dict]:
        return self._query(
            "SELECT relpath, state, error FROM files "
            "WHERE state IN ('changed', 'trashed') OR error IS NOT NULL "
            "ORDER BY relpath LIMIT ?", (limit,),
        )


def fingerprint(path: Path) -> str:
    # ctime, weil mtime beim Schreiben von Metadaten absichtlich gleich bleibt.
    stat = path.stat()
    return f"{stat.st_size}-{stat.st_mtime_ns}-{stat.st_ctime_ns}"


class PhotoImport:
    """One background job at a time: check only, or check and hand over."""

    def __init__(self, store: ImportStore, immich: Immich, exiftool: ExifToolWrapper,
                 base: Path, subdir: str):
        self.store = store
        self.immich = immich
        self.exiftool = exiftool
        self.base = base.resolve()
        self.subdir = subdir.strip("/")
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = {"phase": None, "upload": False, "done": 0, "total": 0, "sent": 0, "failed": 0,
                       "error": None}

    @classmethod
    def from_env(cls, db_path: Path, immich, exiftool, base: Path) -> "PhotoImport | None":
        subdir = os.environ.get("IMPORT_DIR", "").strip().strip("/")
        if immich is None or not subdir:
            return None
        return cls(ImportStore(db_path), immich, exiftool, base, subdir)

    def contains(self, subdir: str) -> bool:
        return subdir == self.subdir or subdir.startswith(self.subdir + "/")

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        return {**self._state, "running": self.is_running(),
                "cancelled": self._cancel.is_set()}

    def start(self, upload: bool, include_undated: bool = False,
              include_changed: bool = False) -> bool:
        with self._lock:
            if self.is_running():
                return False
            self._cancel.clear()
            self._state = {"phase": "check", "upload": upload, "done": 0, "total": 0, "sent": 0,
                           "failed": 0, "error": None}
            self._thread = threading.Thread(
                target=self._run, args=(upload, include_undated, include_changed),
                name="photo-import", daemon=True,
            )
            self._thread.start()
            return True

    def cancel(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        self.cancel()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.store.close()

    def _run(self, upload: bool, include_undated: bool, include_changed: bool) -> None:
        try:
            self._check()
            if upload and not self._cancel.is_set():
                self._upload(include_undated, {"new", "changed"} if include_changed else {"new"})
            self._state["phase"] = "done"
        except Exception as exc:
            logger.exception("Import fehlgeschlagen")
            self._state.update(phase="error", error=str(exc))

    # ── Prüfen ────────────────────────────────────────────────────────────
    def _check(self) -> None:
        folder = resolve_folder(self.base, self.subdir)
        if not folder.is_dir():
            # Ohne diese Prüfung sähe ein fehlender Mount wie ein leerer Ordner aus.
            raise FileNotFoundError(f"Import-Ordner nicht gefunden: {self.subdir}")
        paths = {
            path.relative_to(self.base).as_posix(): path
            for path in sorted(walk_photos(folder, MEDIA_EXTS, self.base)[0])
        }
        self._state["total"] = len(paths)
        self.store.delete(set(self.store.all()) - set(paths))

        rels = list(paths)
        for start in range(0, len(rels), PORTION):
            if self._cancel.is_set():
                return
            portion = {rel: paths[rel] for rel in rels[start:start + PORTION]}
            self._read(portion)
            self._compare(set(portion))
            self._state["done"] += len(portion)

    def _read(self, paths: dict[str, Path]) -> None:
        known = self.store.get(paths)
        prints = {rel: fingerprint(path) for rel, path in paths.items()}
        stale = [rel for rel in paths if known.get(rel, {}).get("fingerprint") != prints[rel]]
        if not stale:
            return
        images = {str(paths[r]): r for r in stale if paths[r].suffix.lower() not in VIDEO_EXTS}
        meta = {}
        if images:
            meta = {
                images[str(Path(row["SourceFile"]))]: row
                for row in self.exiftool.read_metadata_batch(list(images), SCAN_TAGS)
            }
        rows = []
        for rel in stale:
            if self._cancel.is_set():
                break
            path = paths[rel]
            with path.open("rb") as file:
                sha1 = hashlib.file_digest(file, "sha1").hexdigest()
            row = {"relpath": rel, "fingerprint": prints[rel], "sha1": sha1,
                   "has_date": None, "has_gps": None,
                   "name_date": int(date_from_filename(path.name) is not None)}
            # Videos kann der Editor nicht ändern, daher zählen sie nicht als Lücke.
            if path.suffix.lower() not in VIDEO_EXTS:
                values = meta.get(rel, {})
                row["has_date"] = int(any(
                    parse_exif_date(str(values.get(tag, ""))[:19])
                    for tag in ("DateTimeOriginal", "CreateDate")
                ))
                row["has_gps"] = int(all(
                    values.get(tag) not in (None, "") for tag in ("GPSLatitude", "GPSLongitude")
                ))
            rows.append(row)
        self.store.save(rows)

    def _compare(self, rels: set[str]) -> None:
        rows = list(self.store.get(rels).values())
        existing = self.immich.existing(sorted({row["sha1"] for row in rows}))
        for row in rows:
            match = existing.get(row["sha1"])
            if match:
                state = "trashed" if match["trashed"] else "sent"
            else:
                # Früher übergeben, Inhalt seither anders: nicht doppelt hochladen.
                state = "changed" if row["asset_id"] else "new"
            self.store.set_state(row["relpath"], state, match["id"] if match else None)

    # ── Übergeben ─────────────────────────────────────────────────────────
    def _upload(self, include_undated: bool, states: set[str]) -> None:
        rows = [
            row for row in self.store.all().values()
            if row["state"] in states and (include_undated or row["has_date"] != 0)
        ]
        self._state.update(phase="upload", done=0, total=len(rows))
        failures = 0
        for row in rows:
            if self._cancel.is_set():
                return
            path = self.base / row["relpath"]
            try:
                if fingerprint(path) != row["fingerprint"]:
                    raise ImmichError("Datei wurde während der Übergabe geändert.")
                asset_id = self.immich.upload(path, row["sha1"])
            except ImmichDenied:
                raise
            except (ImmichError, OSError) as exc:
                self.store.set_state(row["relpath"], row["state"], error=str(exc))
                self._state["failed"] += 1
                failures += 1
                if failures >= MAX_FAILURES:
                    raise ImmichError(f"Nach {failures} Fehlern in Folge beendet: {exc}") from exc
            else:
                failures = 0
                self.store.set_state(row["relpath"], "sent", asset_id)
                self._state["sent"] += 1
            self._state["done"] += 1
