"""Journaled metadata changes: read old values, write, verify, undo."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from src.core.change_log import ChangeLog
from src.core.exiftool import ExifToolWrapper
from src.core.filename_date import date_from_filename
from src.core.paths import resolve_file, resolve_folder
from src.core.utils import format_exif_date, parse_exif_date, position, taken_at
from src.core.writable import is_writable_dir

DATE_TAGS = ["DateTimeOriginal", "CreateDate", "ModifyDate"]
GPS_TAGS = ["GPSLatitude", "GPSLatitudeRef", "GPSLongitude", "GPSLongitudeRef"]
PLAN_TAGS = [*DATE_TAGS, "GPSLatitude", "GPSLongitude"]
DATE_ACTIONS = {
    "set": "Datum gesetzt",
    "shift": "Datum verschoben",
    "filename": "Datum aus Dateiname",
}

# EXIF orientation -> orientation after another quarter turn clockwise.
CLOCKWISE = {1: 6, 6: 3, 3: 8, 8: 1, 2: 7, 7: 4, 4: 5, 5: 2}
COUNTERCLOCKWISE = {new: old for old, new in CLOCKWISE.items()}
# HEIC steuert die Anzeige nicht über das EXIF-Tag, daher nur JPEG.
ROTATABLE = {".jpg", ".jpeg", ".jpe", ".jfif"}


@dataclass
class Change:
    """What to change. date_mode is none, set, shift or filename."""

    date_mode: str = "none"
    date: datetime | None = None
    shift: timedelta = timedelta()
    keep_date: bool = False
    gps: tuple[float, float] | None = None
    keep_gps: bool = False

    @property
    def action(self) -> str:
        parts = [DATE_ACTIONS[self.date_mode]] if self.date_mode != "none" else []
        return " + ".join([*parts, "GPS gesetzt"] if self.gps else parts)

    @property
    def tags(self) -> list[str]:
        return [
            *(DATE_TAGS if self.date_mode != "none" else []),
            *(GPS_TAGS if self.gps else []),
        ]


@dataclass
class PlanItem:
    path: Path
    old_date: datetime | None
    new_date: datetime | None
    old_gps: tuple[float, float] | None
    new_gps: tuple[float, float] | None
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.new_date is not None or self.new_gps is not None


@dataclass
class ChangeResult:
    batch_id: int | None
    changed: int
    total: int
    error: str | None = None
    files: list[Path] = field(default_factory=list)  # tatsächlich geändert


@dataclass
class UndoResult:
    restored: list[Path] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    next_entry: int | None = None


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

    def _change(self, base: Path, files: list[Path], action: str, tags: list[str], write,
                batch_id: int | None = None, folder: str | None = None):
        base = base.resolve()
        rels = {str(path): path.relative_to(base).as_posix() for path in files}
        before = self.exiftool.read_groups(list(rels), tags)
        if folder is None:
            folder = files[0].parent.relative_to(base).as_posix()
        batch_id = self.log.begin(
            action,
            "" if folder == "." else folder,
            tags,
            {rels[path]: values for path, values in before.items()},
            batch_id,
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
        changed = [path for path in files if not same_values(before[str(path)], after[str(path)])]
        return ChangeResult(batch_id, len(changed), len(files), error, changed)

    def plan(self, files: list[Path], change: Change) -> list[PlanItem]:
        """Work out old and new values without writing anything."""
        rows = {
            str(Path(row["SourceFile"])): row
            for row in self.exiftool.read_metadata_batch([str(p) for p in files], PLAN_TAGS)
        }
        return [self._plan_file(path, rows.get(str(path)), change) for path in files]

    @staticmethod
    def _plan_file(path: Path, row: dict | None, change: Change) -> PlanItem:
        if row is None:
            return PlanItem(path, None, None, None, None, ["Metadaten nicht lesbar"])
        dates = {tag: parse_exif_date(str(row.get(tag, ""))[:19]) for tag in DATE_TAGS}
        old_date = taken_at(row)
        old_gps = position(row)
        item = PlanItem(path, old_date, None, old_gps, None)

        if change.date_mode == "shift":
            if old_date is None:
                item.notes.append("kein Datum zum Verschieben")
            else:
                try:
                    item.new_date = old_date + change.shift
                except OverflowError:
                    item.notes.append("Datum außerhalb des gültigen Bereichs")
        elif change.date_mode != "none":
            if change.keep_date and old_date is not None:
                item.notes.append("Datum vorhanden, bleibt")
            elif change.date_mode == "set":
                item.new_date = change.date
            elif found := date_from_filename(path.name):
                item.new_date = found[0]
                if found[1]:
                    item.notes.append(found[1])
            else:
                item.notes.append("kein Datum im Dateinamen")
        if item.new_date is not None and item.new_date == old_date:
            # Geschrieben werden alle Felder, also müssen auch alle stimmen.
            if all(date == old_date for date in dates.values()):
                item.new_date = None
                item.notes.append("Datum stimmt bereits")
            else:
                item.notes.append("übrige Datumsfelder werden angeglichen")

        if change.gps:
            if change.keep_gps and old_gps:
                item.notes.append("GPS vorhanden, bleibt")
            elif old_gps and all(abs(a - b) < 1e-6 for a, b in zip(old_gps, change.gps)):
                item.notes.append("GPS stimmt bereits")
            else:
                item.new_gps = change.gps
        return item

    def apply(
        self, base: Path, files: list[Path], change: Change, batch_id: int | None = None
    ) -> ChangeResult:
        with self._lock:
            items = [item for item in self.plan(files, change) if item.changed]
            if not items:
                return ChangeResult(batch_id, 0, 0)

            # Gleiche Zielwerte in einem ExifTool-Aufruf schreiben.
            groups: dict[tuple, list[str]] = {}
            for item in items:
                groups.setdefault((item.new_date, item.new_gps), []).append(str(item.path))

            def write(_before) -> None:
                errors = []
                for (date, gps), names in groups.items():
                    try:
                        self.exiftool.write_metadata(
                            names,
                            date=format_exif_date(date) if date else None,
                            lat=f"{gps[0]:.7f}" if gps else None,
                            lon=f"{gps[1]:.7f}" if gps else None,
                        )
                    except Exception as exc:
                        errors.append(str(exc))
                if errors:
                    raise RuntimeError("\n".join(errors))

            return self._change(
                base, [item.path for item in items], change.action, change.tags, write, batch_id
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

    def turn(
        self, base: Path, turns: dict[Path, int], folder: str, batch_id: int | None = None
    ) -> ChangeResult:
        """Turn several photos below *folder* by quarter turns clockwise (lossless)."""

        def write(before: dict[str, dict]) -> None:
            errors = []
            for file, count in turns.items():
                value = before[str(file)].get("IFD0:Orientation", 1)
                for _ in range(count):
                    value = CLOCKWISE.get(value, CLOCKWISE[1])
                try:
                    self.exiftool.write_values(str(file), {"IFD0:Orientation": value})
                except Exception as exc:
                    errors.append(str(exc))
            if errors:
                raise RuntimeError("\n".join(errors))

        with self._lock:
            return self._change(
                base, list(turns), "Nach Vorschlag gedreht", ["Orientation"], write, batch_id, folder
            )

    def undo(
        self, base: Path, batch_id: int, after_entry: int = 0, limit: int | None = None
    ) -> UndoResult:
        """Restore old values; files changed again in the meantime are skipped.

        With *limit* only a portion is processed; pass next_entry to go on.
        """
        result = UndoResult()
        with self._lock:
            batch = self.log.get_batch(batch_id)
            if batch is None:
                raise LookupError("Änderung nicht gefunden.")
            todo = [
                e for e in batch["entries"]
                if not e["undone_at"] and e["id"] > after_entry
            ]
            if limit is not None and len(todo) > limit:
                todo = todo[:limit]
                result.next_entry = todo[-1]["id"]
            for entry in todo:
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
