"""Walk photo trees and fill the gap index via batched ExifTool reads."""
from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from src.core.exiftool import SCAN_TAGS, ExifToolWrapper
from src.core.gap_index import FileRow, GapIndex, root_of, utc_now
from src.core.paths import resolve_folder, walk_photos
from src.core.utils import IMAGE_EXTS
from src.core.writable import is_writable_dir

logger = logging.getLogger(__name__)

BATCH_SIZE = 200
READ_CACHE_SIZE = 50_000


class ScanInProgress(RuntimeError):
    """Raised when a scan is already running."""


def _to_float(value) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_str(value) -> Optional[str]:
    if value is None or value == "":
        return None
    return str(value)


def row_from_meta(
    relpath: str,
    mtime: float,
    size: int,
    writable: bool,
    meta: dict,
) -> FileRow:
    dto = _to_str(meta.get("DateTimeOriginal"))
    created = _to_str(meta.get("CreateDate"))
    return FileRow(
        relpath=relpath,
        root=root_of(relpath),
        mtime=mtime,
        size=size,
        has_exif=bool(meta.get("ExifByteOrder")),
        has_date=bool(dto or created),
        has_gps=(
            meta.get("GPSLatitude") not in (None, "")
            and meta.get("GPSLongitude") not in (None, "")
        ),
        has_make=bool(meta.get("Make")),
        datetime=dto or created,
        file_mtime=mtime,
        lat=_to_float(meta.get("GPSLatitude")),
        lon=_to_float(meta.get("GPSLongitude")),
        mime=_to_str(meta.get("MIMEType")),
        writable=writable,
        scanned_at=utc_now(),
    )


def walk_images(photos_dir: Path, extensions: set[str] = IMAGE_EXTS) -> list[Path]:
    """Return image files under photos_dir; skip hidden and blocked folders."""
    return walk_photos(photos_dir, extensions)[0]


def _eta_seconds(job: dict) -> int | None:
    if not job.get("running"):
        return None
    done = int(job.get("done") or 0)
    total = int(job.get("total") or 0)
    started = job.get("started_at")
    if done <= 0 or total <= done or not started:
        return None
    try:
        started_dt = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
        if started_dt.tzinfo is None:
            started_dt = started_dt.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - started_dt).total_seconds()
    except ValueError:
        return None
    if elapsed < 1:
        return None
    return max(0, int((total - done) * (elapsed / done)))


class GapScanner:
    def __init__(
        self,
        index: GapIndex,
        exiftool: ExifToolWrapper,
        photos_dir: Path,
        extensions: set[str] = IMAGE_EXTS,
        batch_size: int = BATCH_SIZE,
        writable_fn: Callable[[Path], bool] = is_writable_dir,
    ):
        self.index = index
        self.exiftool = exiftool
        self.photos_dir = photos_dir
        self.extensions = extensions
        self.batch_size = batch_size
        self.writable_fn = writable_fn
        self._lock = threading.Lock()
        # Lesen und Eintragen gehören zusammen, sonst überholt ein alter Stand
        # den neuen. mtime und Größe verraten eine Änderung nicht immer.
        self._refresh_lock = threading.Lock()
        self._edited: set[str] = set()
        # Vom Editor gelesene Dateien, die noch in keinem Scan waren.
        self._read: dict[str, tuple[tuple, tuple[bool, bool]]] = {}
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._job_id: int | None = None

    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def status(self) -> dict:
        job = self.index.latest_job() or {}
        job["running"] = self.is_running()
        job["eta_seconds"] = _eta_seconds(job)
        return job

    def start(self, folder: str = "", full: bool = False) -> int:
        """Scan everything or only *folder*; *full* also re-reads unchanged files."""
        base = self.photos_dir.resolve()
        target = resolve_folder(base, folder)
        if folder and not target.is_dir():
            raise ValueError("Diesen Ordner gibt es nicht mehr.")
        folder = "" if target == base else target.relative_to(base).as_posix()
        with self._lock:
            if self.is_running():
                raise ScanInProgress("Ein Scan läuft bereits.")
            self._cancel.clear()
            with self._refresh_lock:
                self._edited.clear()
            job_id = self.index.create_job(folder, full)
            self._job_id = job_id
            self._thread = threading.Thread(
                target=self._run,
                args=(job_id, folder, full),
                name="gap-scanner",
                daemon=True,
            )
            self._thread.start()
            return job_id

    def cancel(self) -> bool:
        if not self.is_running():
            return False
        self._cancel.set()
        return True

    def refresh(self, base: Path, paths: list[Path], exiftool: ExifToolWrapper) -> None:
        """Re-read edited files that are already in the index."""
        base = base.resolve()
        rels = {str(path): path.relative_to(base).as_posix() for path in paths}
        with self._refresh_lock:
            self._edited.update(rels.values())
            for rel in rels.values():
                self._read.pop(rel, None)
            known = self.index.known_fingerprints()
            writable = {
                path: bool(known[rel][2]) for path, rel in rels.items() if rel in known
            }
            self.index.upsert_files(self._read_rows(rels, writable, exiftool))

    def gaps(
        self, base: Path, paths: list[Path], exiftool: ExifToolWrapper
    ) -> dict[Path, tuple[bool, bool]]:
        """path -> (date missing, GPS missing); reads only what the index lacks."""
        base = base.resolve()
        rels = {str(path): path.relative_to(base).as_posix() for path in paths}
        known = self.index.lookup(list(rels.values()))
        result = {}
        stamps = {}
        for path in paths:
            rel = rels[str(path)]
            try:
                stat = path.stat()
            except OSError:
                continue  # inzwischen gelöscht
            row = known.get(rel)
            # ctime, weil mtime beim Schreiben von Metadaten gleich bleibt.
            stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
            cached = self._read.get(rel)
            if row and (row["mtime"], row["size"]) == (stat.st_mtime, stat.st_size):
                result[path] = (not row["has_date"], not row["has_gps"])
            elif cached and cached[0] == stamp:
                result[path] = cached[1]
            else:
                stamps[str(path)] = stamp
        if len(self._read) > READ_CACHE_SIZE:
            self._read.clear()
        for row in self._read_rows(rels, dict.fromkeys(stamps, True), exiftool):
            path = base / row.relpath
            result[path] = (not row.has_date, not row.has_gps)
            self._read[row.relpath] = (stamps[str(path)], result[path])
        return result

    @staticmethod
    def _read_rows(
        rels: dict[str, str], writable: dict[str, bool], exiftool: ExifToolWrapper
    ) -> list[FileRow]:
        """Read the files in *writable* (path -> flag) as they are right now."""
        if not writable:
            return []
        rows = []
        for meta in exiftool.read_metadata_batch(list(writable), SCAN_TAGS):
            path = str(Path(meta["SourceFile"]))
            try:
                stat = os.stat(path)
            except OSError:
                continue  # inzwischen gelöscht
            rows.append(
                row_from_meta(rels[path], stat.st_mtime, stat.st_size, writable[path], meta)
            )
        return rows

    def _run(self, job_id: int, folder: str, full: bool) -> None:
        try:
            self._scan(job_id, folder, full)
        except Exception as exc:
            logger.exception("Gap scan failed")
            self.index.update_job(
                job_id, status="error", error=str(exc), finished=True
            )

    def _scan(self, job_id: int, folder: str = "", full: bool = False) -> None:
        photos_dir = self.photos_dir.resolve()
        start_dir = photos_dir / folder
        files, folders = walk_photos(start_dir, self.extensions, photos_dir)
        total = len(files)
        self.index.update_job(job_id, total=total)

        known = self.index.known_fingerprints()
        writable_cache: dict[str, bool] = {}
        seen: set[str] = set()
        done = 0
        skipped = 0
        pending: list[tuple[Path, str, float, int, bool]] = []

        def folder_rel(path: Path) -> str:
            try:
                rel = path.resolve().relative_to(photos_dir).as_posix()
            except ValueError:
                return ""
            return "" if rel == "." else rel

        def writable_for(folder: Path) -> bool:
            key = folder_rel(folder)
            if key not in writable_cache:
                writable_cache[key] = self.writable_fn(folder)
            return writable_cache[key]

        def flush(batch: list[tuple[Path, str, float, int, bool]]) -> None:
            if not batch:
                return
            paths = [str(item[0]) for item in batch]
            metas = self.exiftool.read_metadata_batch(paths, SCAN_TAGS)
            by_src = {}
            for meta in metas:
                src = meta.get("SourceFile")
                if not src:
                    continue
                by_src[str(Path(src).resolve())] = meta
            rows = []
            for abs_path, relpath, mtime, size, writable in batch:
                meta = by_src.get(str(abs_path.resolve()), {})
                rows.append(row_from_meta(relpath, mtime, size, writable, meta))
            with self._refresh_lock:
                # Während des Lesens bearbeitet: diese Dateien noch einmal lesen.
                edited = {
                    str(item[0]): item for item in batch if item[1] in self._edited
                }
                fresh = self._read_rows(
                    {path: item[1] for path, item in edited.items()},
                    {path: item[4] for path, item in edited.items()},
                    self.exiftool,
                )
                done_again = {row.relpath for row in fresh}
                self.index.upsert_files(
                    [row for row in rows if row.relpath not in done_again] + fresh
                )

        for abs_path in files:
            if self._cancel.is_set():
                break
            try:
                relpath = abs_path.resolve().relative_to(photos_dir).as_posix()
            except ValueError:
                continue
            seen.add(relpath)
            try:
                stat = abs_path.stat()
            except OSError:
                done += 1
                continue
            mtime = stat.st_mtime
            size = stat.st_size
            writable = writable_for(abs_path.parent) and os.access(abs_path, os.W_OK)
            fingerprint = known.get(relpath)
            unchanged = fingerprint and fingerprint[:2] == (mtime, size)
            if unchanged and not full:
                if int(writable) != fingerprint[2]:
                    self.index.update_writable(relpath, writable)
                skipped += 1
                done += 1
                if done % 50 == 0:
                    self.index.update_job(job_id, done=done, skipped=skipped)
                continue
            pending.append((abs_path, relpath, mtime, size, writable))
            if len(pending) >= self.batch_size:
                flush(pending)
                done += len(pending)
                pending.clear()
                self.index.update_job(job_id, done=done, skipped=skipped)

        if not self._cancel.is_set() and pending:
            flush(pending)
            done += len(pending)
            pending.clear()

        # Ensure every walked folder (even empty) is in writable_cache
        if not self._cancel.is_set() and photos_dir.is_dir():
            writable_for(photos_dir)
            for visited in folders:
                if self._cancel.is_set():
                    break
                writable_for(visited)

        if not self._cancel.is_set():
            self.index.delete_missing(seen, folder)

        partial = bool(folder) or self._cancel.is_set()
        self.index.rebuild_folders(writable_cache, partial)
        status = "cancelled" if self._cancel.is_set() else "done"
        self.index.update_job(
            job_id,
            status=status,
            done=done,
            skipped=skipped,
            finished=True,
        )
