"""Wrapper around the ExifTool CLI via a persistent PyExifTool process."""
from __future__ import annotations

import atexit
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import exiftool.exiftool as pyexiftool
from exiftool import ExifToolHelper
from exiftool.exceptions import ExifToolExecuteError

from src.core.writable import is_writable_dir

# Tags fetched for the preview panel (leading dash optional)
PREVIEW_TAGS = [
    "-FileName", "-DateTimeOriginal", "-CreateDate", "-ModifyDate",
    "-GPSLatitude", "-GPSLongitude", "-GPSAltitude",
    "-Make", "-Model", "-LensModel",
    "-FocalLength", "-Aperture", "-ExposureTime", "-ISO",
    "-ImageSize", "-FileSize", "-MIMEType",
]

# Groups ExifTool derives itself; they cannot be written back.
DERIVED_GROUPS = {"Composite", "File", "System", "ExifTool"}

BASIC_TAGS = ["DateTimeOriginal", "GPSLatitude", "GPSLongitude"]

# Tags for the gap indexer. ExifByteOrder is present only when an EXIF IFD exists.
SCAN_TAGS = [
    "DateTimeOriginal",
    "CreateDate",
    "GPSLatitude",
    "GPSLongitude",
    "Make",
    "MIMEType",
    "ExifByteOrder",
]

# Stay-open defaults: numeric values. No -G so existing unprefixed keys
# (DateTimeOriginal, GPSLatitude, …) stay unchanged.
COMMON_ARGS = ["-n"]
# Skips MakerNotes and trailers. Reads only: writing must see the whole file,
# otherwise ExifTool fails on PNG ("Error writing output file").
READ_ARGS = ["-fast2"]


# Reads give up after this many seconds plus one per file. Writes have no
# limit: stopping ExifTool in the middle of a file could damage it.
READ_TIMEOUT = 20.0


def _read_until(fd: int, end: bytes, block_size: int) -> bytes:
    """Read a pipe up to *end*; PyExifTool's own loop never stops at EOF."""
    output = bytearray()
    while not output[-len(end) - 4:].strip().endswith(end):
        block = os.read(fd, block_size)
        if not block:
            raise RuntimeError("ExifTool wurde unerwartet beendet.")
        output += block
    return bytes(output)


pyexiftool._read_fd_endswith = _read_until


def _normalize_tags(tags: list[str]) -> list[str]:
    """Strip a leading dash so callers can pass '-DateTimeOriginal' or the name."""
    return [t[1:] if t.startswith("-") else t for t in tags]


class ExifToolWrapper:
    """One stay_open ExifTool process for reads and writes."""

    BINARY = "exiftool"

    def __init__(self) -> None:
        self._helper: ExifToolHelper | None = None
        self._lock = threading.Lock()
        atexit.register(self.close)

    def is_available(self) -> bool:
        """Check whether exiftool is installed and in PATH."""
        return shutil.which(self.BINARY) is not None

    def _get_helper(self) -> ExifToolHelper:
        if self._helper is None or not self._helper.running:
            self._helper = ExifToolHelper(
                executable=self.BINARY,
                common_args=list(COMMON_ARGS),
                auto_start=True,
                check_execute=True,
            )
            # auto_start startet erst beim ersten Befehl, das Zeitlimit braucht den Prozess vorher.
            self._helper.run()
        return self._helper

    def close(self) -> None:
        """Stop the stay_open process if it is running."""
        with self._lock:
            helper = self._helper
            self._helper = None
            if helper is None:
                return
            try:
                helper.terminate()
            except Exception:
                pass

    def read_metadata_batch(
        self,
        paths: list[str],
        tags: list[str] | None = None,
    ) -> list[dict]:
        """Return selected tags for many files in one ExifTool round-trip."""
        if not paths:
            return []
        tag_names = _normalize_tags(tags if tags is not None else BASIC_TAGS)
        return self._read_json(
            lambda helper: helper.get_tags(paths, tag_names, READ_ARGS), len(paths)
        )

    def _read_json(
        self, query: Callable[[ExifToolHelper], list[dict]], count: int
    ) -> list[dict]:
        """Run a read; keep partial results when single files fail."""
        with self._lock:
            helper = self._get_helper()
            process = helper._process
            # Beendet ExifTool, damit das Lesen der Ausgabe zurückkehrt.
            timer = threading.Timer(READ_TIMEOUT + count, process.kill)
            timer.daemon = True
            timer.start()
            started = time.monotonic()
            try:
                return query(helper)
            except ExifToolExecuteError as exc:
                stdout = getattr(exc, "stdout", None) or helper.last_stdout
                if stdout:
                    data = json.loads(stdout)
                    if isinstance(data, list):
                        return data
                stderr = getattr(exc, "stderr", None) or helper.last_stderr or str(exc)
                raise RuntimeError(f"ExifTool error:\n{stderr}") from exc
            except (RuntimeError, OSError) as exc:
                # Der nächste Aufruf startet einen neuen Prozess.
                process.kill()
                process.wait(5)
                if time.monotonic() - started >= READ_TIMEOUT + count:
                    raise RuntimeError("ExifTool antwortet nicht, Lesen abgebrochen.") from exc
                raise
            finally:
                timer.cancel()

    def read_groups(self, paths: list[str], tags: list[str]) -> dict[str, dict]:
        """Return {path: {"Group:Tag": value}} for every place a tag is stored."""
        args = [*READ_ARGS, "-G1", "-a", *(f"-{tag}" for tag in tags), *paths]
        rows = self._read_json(lambda helper: helper.execute_json(*args), len(paths))
        by_path = {str(Path(row["SourceFile"])): row for row in rows}
        result = {}
        for path in paths:
            row = by_path.get(str(Path(path)))
            if row is None:
                raise RuntimeError(f"Metadaten nicht lesbar: {Path(path).name}")
            result[path] = {
                key: value
                for key, value in row.items()
                if ":" in key and key.split(":", 1)[0] not in DERIVED_GROUPS
            }
        return result

    def read_metadata(self, filepath: str) -> dict:
        """Return basic EXIF tags (date + GPS) for a single file."""
        rows = self.read_metadata_batch([filepath], BASIC_TAGS)
        return rows[0] if rows else {}

    def read_metadata_extended(self, filepath: str) -> dict:
        """Return extended EXIF tags for the preview panel."""
        rows = self.read_metadata_batch([filepath], PREVIEW_TAGS)
        return rows[0] if rows else {}

    def write_metadata(
        self,
        files: list[str],
        date: Optional[str] = None,
        lat: Optional[str] = None,
        lon: Optional[str] = None
    ) -> None:
        """
        Write date and/or GPS coordinates to one or more files.
        The originals are overwritten; PhotoEditor journals the old values.
        """
        if not files:
            return

        for path in files:
            if not is_writable_dir(Path(path).parent):
                raise PermissionError(
                    "Ordner ist nur lesbar – Metadaten können nicht geschrieben werden."
                )

        args = ["-overwrite_original_in_place", "-preserve"]

        if date:
            args += [
                f"-DateTimeOriginal={date}",
                f"-CreateDate={date}",
                f"-ModifyDate={date}",
            ]
        # Mit Vorzeichen: EXIF speichert den Betrag plus Ref, XMP nur den Wert.
        if lat:
            ref = "S" if float(lat) < 0 else "N"
            args += [f"-GPSLatitude={float(lat)}", f"-GPSLatitudeRef={ref}"]
        if lon:
            ref = "W" if float(lon) < 0 else "E"
            args += [f"-GPSLongitude={float(lon)}", f"-GPSLongitudeRef={ref}"]

        self._write([*args, *files])

    def write_values(self, path: str, values: dict) -> None:
        """Set exact "Group:Tag" values in one file; None deletes the tag."""
        args = ["-overwrite_original_in_place", "-preserve"]
        for key, value in values.items():
            args.append(f"-{key}={'' if value is None else value}")
        self._write([*args, path])

    def _write(self, args: list[str]) -> None:
        with self._lock:
            helper = self._get_helper()
            try:
                helper.execute(*args)
            except ExifToolExecuteError as exc:
                stderr = getattr(exc, "stderr", None) or helper.last_stderr or str(exc)
                raise RuntimeError(f"ExifTool error:\n{stderr}") from exc
