"""Journaled metadata changes: read old values, write, verify, undo."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

from src.core.change_log import ChangeLog
from src.core.exiftool import ExifToolWrapper
from src.core.paths import resolve_file, resolve_folder
from src.core.writable import is_writable_dir

DATE_TAGS = ["DateTimeOriginal", "CreateDate", "ModifyDate"]
LAT_TAGS = ["GPSLatitude", "GPSLatitudeRef"]
LON_TAGS = ["GPSLongitude", "GPSLongitudeRef"]

# EXIF orientation -> orientation after another quarter turn clockwise.
CLOCKWISE = {1: 6, 6: 3, 3: 8, 8: 1, 2: 7, 7: 4, 4: 5, 5: 2}
COUNTERCLOCKWISE = {new: old for old, new in CLOCKWISE.items()}
# HEIC steuert die Anzeige nicht über das EXIF-Tag, daher nur JPEG.
ROTATABLE = {".jpg", ".jpeg", ".jpe", ".jfif"}


@dataclass
class ChangeResult:
    batch_id: int
    changed: int
    total: int
    error: str | None = None


@dataclass
class UndoResult:
    restored: list[Path] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def same_value(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) < 1e-6
    return str(a) == str(b)


def same_values(a: dict, b: dict) -> bool:
    return a.keys() == b.keys() and all(same_value(a[k], b[k]) for k in a)


class PhotoEditor:
    def __init__(self, exiftool: ExifToolWrapper, log: ChangeLog):
        self.exiftool = exiftool
        self.log = log
        # Ein Schreibvorgang nach dem anderen, sonst passen alte Werte nicht.
        self._lock = threading.Lock()

    def _change(self, base: Path, files: list[Path], action: str, tags: list[str], write):
        base = base.resolve()
        rels = {str(path): path.relative_to(base).as_posix() for path in files}
        before = self.exiftool.read_groups(list(rels), tags)
        folder = files[0].parent.relative_to(base).as_posix()
        batch_id = self.log.begin(
            action,
            "" if folder == "." else folder,
            tags,
            {rels[path]: values for path, values in before.items()},
        )
        error = None
        try:
            write(before)
        except Exception as exc:
            error = str(exc)
        try:
            after = self.exiftool.read_groups(list(rels), tags)
        except Exception as exc:
            self.log.finish(batch_id, {}, error or str(exc))
            raise
        self.log.finish(
            batch_id, {rels[path]: values for path, values in after.items()}, error
        )
        changed = sum(not same_values(before[p], after[p]) for p in before)
        return ChangeResult(batch_id, changed, len(files), error)

    def apply(
        self,
        base: Path,
        files: list[Path],
        date: str | None = None,
        lat: str | None = None,
        lon: str | None = None,
    ) -> ChangeResult:
        tags: list[str] = []
        parts = []
        if date:
            tags += DATE_TAGS
            parts.append("Datum")
        if lat:
            tags += LAT_TAGS
        if lon:
            tags += LON_TAGS
        if lat or lon:
            parts.append("GPS")
        names = [str(path) for path in files]
        with self._lock:
            return self._change(
                base, files, " + ".join(parts), tags,
                lambda _before: self.exiftool.write_metadata(
                    names, date=date, lat=lat, lon=lon
                ),
            )

    def rotate(self, base: Path, file: Path, direction: str) -> ChangeResult:
        """Turn the picture by changing only the orientation tag (lossless)."""
        turn = COUNTERCLOCKWISE if direction == "ccw" else CLOCKWISE

        def write(before: dict[str, dict]) -> None:
            current = before[str(file)].get("IFD0:Orientation", 1)
            new = turn.get(current, turn[1])
            self.exiftool.write_values(str(file), {"IFD0:Orientation": new})

        action = "Links gedreht" if direction == "ccw" else "Rechts gedreht"
        with self._lock:
            return self._change(base, [file], action, ["Orientation"], write)

    def undo(self, base: Path, batch_id: int) -> UndoResult:
        """Restore old values; files changed again in the meantime are skipped."""
        result = UndoResult()
        with self._lock:
            batch = self.log.get_batch(batch_id)
            if batch is None:
                raise LookupError("Änderung nicht gefunden.")
            for entry in batch["entries"]:
                if entry["undone_at"]:
                    continue
                rel = entry["relpath"]
                try:
                    path = self._undo_entry(base, entry, batch["tags"])
                except Exception as exc:
                    result.skipped.append((rel, str(exc)))
                    continue
                self.log.mark_undone(entry["id"])
                result.restored.append(path)
        return result

    def _undo_entry(self, base: Path, entry: dict, tags: list[str]) -> Path:
        parent, _, name = entry["relpath"].rpartition("/")
        path = resolve_file(resolve_folder(base, parent), name)
        if path is None:
            raise RuntimeError("Datei nicht mehr vorhanden")
        if not is_writable_dir(path.parent):
            raise RuntimeError("Ordner ist nur lesbar")
        before, after = entry["before"], entry["after"]
        current = self.exiftool.read_groups([str(path)], tags)[str(path)]
        if after is not None and not same_values(current, after):
            raise RuntimeError("seither erneut geändert")
        values = {key: None for key in current if key not in before}
        values.update(
            (key, value)
            for key, value in before.items()
            if key not in current or not same_value(current[key], value)
        )
        if values:
            self.exiftool.write_values(str(path), values)
            restored = self.exiftool.read_groups([str(path)], tags)[str(path)]
            if not same_values(restored, before):
                raise RuntimeError("alte Werte konnten nicht vollständig wiederhergestellt werden")
        return path
