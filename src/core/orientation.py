"""Find photos that are probably shown sideways or upside down."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path
from typing import Callable, Iterable

from PIL import Image, ImageOps

from src.core.paths import resolve_folder, walk_photos
from src.core.photo_editor import ROTATABLE

logger = logging.getLogger(__name__)

# Unter diesem Wert waren in der Stichprobe kaum noch richtige Vorschläge.
MIN_SCORE = 0.915
PORTION = 24
LOADERS = 3


def model_path() -> Path | None:
    """The model file, or None if this installation cannot check photos."""
    path = Path(os.environ.get("ORIENTATION_MODEL") or "models/orientation.onnx")
    return path if os.access(path, os.R_OK) and find_spec("onnxruntime") else None


def fingerprint(stat: os.stat_result) -> tuple[int, int, int]:
    """ctime also reveals a turn that keeps the modification time and size."""
    return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns


def picture_id(path: Path) -> str | None:
    """Same value for copies of a JPEG, whatever their metadata says."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        if file.read(2) != b"\xff\xd8":
            return None
        while True:
            marker = file.read(2)
            while marker == b"\xff\xff":  # Füllbytes
                marker = b"\xff" + file.read(1)
            size = int.from_bytes(file.read(2), "big")
            if len(marker) < 2 or marker[0] != 0xFF or size < 2:
                return None
            if marker[1] == 0xDA:  # ab hier nur noch Bilddaten
                break
            segment = file.read(size - 2)
            if not (0xE0 <= marker[1] <= 0xEF or marker[1] == 0xFE):  # Metadaten, Kommentar
                digest.update(marker + segment)
        while chunk := file.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


class Detector:
    """Runs the model; it names the quarter turns a picture needs to stand upright."""

    # Klasse des Modells -> nötige Vierteldrehungen im Uhrzeigersinn: 0, 1, 2, 3
    SIZE, CROP = 416, 16

    def __init__(self, model: Path):
        import numpy
        import onnxruntime

        self.np = numpy
        options = onnxruntime.SessionOptions()
        # Die Hälfte der Kerne bleibt für die Oberfläche und andere Dienste frei.
        options.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        self.session = onnxruntime.InferenceSession(
            str(model), options, providers=["CPUExecutionProvider"]
        )
        self.input = self.session.get_inputs()[0].name
        self.mean = numpy.array([0.485, 0.456, 0.406], "f4")
        self.std = numpy.array([0.229, 0.224, 0.225], "f4")

    def load(self, path: Path):
        """The picture the way it is shown now, prepared for the model."""
        with Image.open(path) as source:
            source.draft("RGB", (640, 640))
            image = ImageOps.exif_transpose(source).convert("RGB")
        image = image.resize((self.SIZE, self.SIZE), Image.Resampling.BILINEAR)
        end = self.SIZE - self.CROP
        image = image.crop((self.CROP, self.CROP, end, end))
        return (self.np.asarray(image, "f4") / 255 - self.mean) / self.std

    def judge(self, picture) -> tuple[int, float]:
        """(quarter turns clockwise, score from 0 to 1)."""
        np = self.np
        first = self._classes(picture, 0)
        if first.argmax() == 0:
            return 0, float(first.max())
        # Verdacht: In allen vier Lagen muss dasselbe herauskommen.
        votes = [first, *(self._classes(picture, turned) for turned in (1, 2, 3))]
        scores = np.exp([
            np.mean([np.log(votes[turned][(turns - turned) % 4] + 1e-6) for turned in range(4)])
            for turns in range(4)
        ])
        scores /= scores.sum()
        return int(scores.argmax()), float(scores.max())

    def _classes(self, picture, turned: int):
        np = self.np
        batch = np.ascontiguousarray(np.rot90(picture, -turned).transpose(2, 0, 1)[None])
        output = self.session.run(None, {self.input: batch})[0][0]
        output = np.exp(output - output.max())
        return output / output.sum()


class OrientationStore:
    """What was found for each photo and what the user decided."""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        # state: '' offen, 'kept' passt so, 'turned' hier gedreht
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS photos (
                relpath TEXT PRIMARY KEY,
                mtime INTEGER NOT NULL,
                size INTEGER NOT NULL,
                ctime INTEGER NOT NULL,
                turns INTEGER NOT NULL,
                score REAL NOT NULL,
                state TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS folders (relpath TEXT PRIMARY KEY);
            """
        )
        # content: picture_id der Vorschläge, um Kopien zu erkennen
        if "content" not in {row["name"] for row in self._conn.execute("PRAGMA table_info(photos)")}:
            self._conn.execute("ALTER TABLE photos ADD COLUMN content TEXT")
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _write(self, sql: str, rows: Iterable[tuple]) -> None:
        with self._lock, self._conn:
            self._conn.executemany(sql, list(rows))

    def _read(self, sql: str, values: Iterable = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(values)).fetchall()

    def fingerprints(self) -> dict[str, tuple[int, int, int]]:
        return {
            row["relpath"]: (row["mtime"], row["size"], row["ctime"])
            for row in self._read("SELECT relpath, mtime, size, ctime FROM photos")
        }

    def get(self, relpath: str) -> dict | None:
        rows = self._read("SELECT * FROM photos WHERE relpath=?", (relpath,))
        return dict(rows[0]) if rows else None

    def matches(self, relpath: str, stat: os.stat_result) -> bool:
        """The file is still the one that was checked."""
        photo = self.get(relpath)
        return photo is not None and fingerprint(stat) == (
            photo["mtime"], photo["size"], photo["ctime"]
        )

    def save(self, rows: Iterable[tuple[str, int, int, int, int, float, str | None]]) -> None:
        """Store results; a decision stays as long as the picture seems the same."""
        self._write(
            """
            INSERT INTO photos (relpath, mtime, size, ctime, turns, score, content)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(relpath) DO UPDATE SET
                state=CASE WHEN mtime=excluded.mtime AND size=excluded.size
                    AND turns=excluded.turns THEN state ELSE '' END,
                mtime=excluded.mtime, size=excluded.size, ctime=excluded.ctime,
                turns=excluded.turns, score=excluded.score, content=excluded.content
            """,
            rows,
        )

    def touch(self, stats: dict[str, os.stat_result]) -> None:
        """Other metadata was written: the result is still valid."""
        self._write(
            "UPDATE photos SET mtime=?, size=?, ctime=? WHERE relpath=?",
            [(*fingerprint(stat), rel) for rel, stat in stats.items()],
        )

    def set_state(self, relpaths: Iterable[str], state: str) -> None:
        self._write("UPDATE photos SET state=? WHERE relpath=?", [(state, r) for r in relpaths])

    def forget(self, relpaths: Iterable[str]) -> None:
        self._write("DELETE FROM photos WHERE relpath=?", [(r,) for r in relpaths])

    def reopen(self, relpaths: Iterable[str]) -> None:
        """A turn was undone: suggest it again, or check the photo again."""
        relpaths = [(r,) for r in relpaths]
        self._write("DELETE FROM photos WHERE relpath=? AND state<>'turned'", relpaths)
        self._write("UPDATE photos SET state='' WHERE relpath=?", relpaths)

    def candidates(self) -> list[dict]:
        """Open suggestions, sorted by path."""
        return [dict(row) for row in self._read(
            "SELECT * FROM photos WHERE state='' AND turns>0 AND score>=? ORDER BY relpath",
            (MIN_SCORE,),
        )]

    def suggestions(self, folder: str = "") -> list[dict]:
        """Open suggestions below *folder*; copies that need the same turn are one suggestion.

        copies: the other open files, done: copies that were already decided.
        """
        found = self.candidates()
        groups: dict[tuple, list[str]] = {}
        for photo in found:
            if photo["content"]:
                groups.setdefault((photo["content"], photo["turns"]), []).append(photo["relpath"])
        done: dict[str, list[dict]] = {}
        for row in self._read(
            "SELECT relpath, state, content FROM photos"
            " WHERE state<>'' AND content IS NOT NULL ORDER BY relpath"
        ):
            done.setdefault(row["content"], []).append({"relpath": row["relpath"], "state": row["state"]})
        result, covered = [], set()
        for photo in found:
            rel = photo["relpath"]
            if rel in covered or (folder and not rel.startswith(f"{folder}/")):
                continue
            group = groups.get((photo["content"], photo["turns"]), [rel])
            covered.update(group)
            photo["copies"] = [other for other in group if other != rel]
            photo["done"] = done.get(photo["content"], [])
            result.append(photo)
        return result

    def open_count(self) -> int:
        """Number of open suggestions, copies count once."""
        return self._read(
            "SELECT COUNT(DISTINCT COALESCE(content || ':' || turns, relpath)) FROM photos"
            " WHERE state='' AND turns>0 AND score>=?", (MIN_SCORE,)
        )[0][0]

    def without_content(self) -> list[str]:
        """Suggestions, open or decided, from before copies were recognised."""
        return [row["relpath"] for row in self._read(
            "SELECT relpath FROM photos WHERE content IS NULL AND turns>0 AND score>=?", (MIN_SCORE,)
        )]

    def set_content(self, relpath: str, stat: os.stat_result, content: str) -> None:
        """Only while the entry still describes the file that was read."""
        self._write(
            "UPDATE photos SET content=? WHERE relpath=? AND mtime=? AND size=? AND ctime=?",
            [(content, relpath, *fingerprint(stat))],
        )

    def checked(self) -> int:
        return self._read("SELECT COUNT(*) FROM photos")[0][0]

    def remember(self, folder: str) -> None:
        """The daily scan looks for new photos in every folder checked before."""
        self._write("INSERT OR IGNORE INTO folders VALUES (?)", [(folder,)])

    def folders(self) -> list[str]:
        """Remembered folders without those inside another one."""
        found: list[str] = []
        for (path,) in self._read("SELECT relpath FROM folders ORDER BY relpath"):
            if not any(not parent or f"{path}/".startswith(f"{parent}/") for parent in found):
                found.append(path)
        return found


class OrientationCheck:
    """Goes through folders in the background, one run at a time."""

    def __init__(
        self,
        store: OrientationStore,
        make_detector: Callable[[], Detector],
        base: Path,
        writable_fn: Callable[[Path], bool],
    ):
        self.store = store
        self.make_detector = make_detector
        self.base = base
        self.writable_fn = writable_fn
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._closing = threading.Event()
        self._copies: threading.Thread | None = None
        self._state: dict = {"phase": ""}

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        state = {**self._state, "running": self.is_running()}
        done, started = state.get("done"), state.pop("started", None)
        if state["running"] and done and started:
            state["eta_seconds"] = (time.monotonic() - started) / done * (state["total"] - done)
        return state

    def start(self, folder: str = "") -> bool:
        """Check *folder* and everything below; False if a run is going on."""
        base = self.base.resolve()
        target = resolve_folder(base, folder)
        if not target.is_dir():
            raise ValueError("Diesen Ordner gibt es nicht mehr.")
        folder = "" if target == base else target.relative_to(base).as_posix()
        if not self._launch([folder], folder):
            return False
        self.store.remember(folder)
        return True

    def start_again(self) -> bool:
        """Look for new photos in the folders checked before."""
        folders = self.store.folders()
        return bool(folders) and self._launch(folders, "")

    def _launch(self, folders: list[str], shown: str) -> bool:
        with self._lock:
            if self.is_running():
                return False
            self._cancel.clear()
            self._state = {"phase": "search", "folder": shown, "done": 0, "total": 0,
                           "found": 0, "failed": 0, "error": None}
            self._thread = threading.Thread(
                target=self._run, args=(folders,), name="orientation", daemon=True
            )
            self._thread.start()
            return True

    def cancel(self) -> None:
        self._cancel.set()

    def find_copies(self) -> None:
        """Read the suggestions of earlier versions once more, in the background."""
        self._copies = threading.Thread(target=self._find_copies, name="copies", daemon=True)
        self._copies.start()

    def _find_copies(self) -> None:
        for rel in self.store.without_content():
            if self._closing.is_set():
                return
            try:
                path = resolve_folder(self.base, rel)
                stat = path.stat()
                content = picture_id(path)
            except (OSError, ValueError):
                continue  # gesperrt oder gerade nicht erreichbar
            if content:
                self.store.set_content(rel, stat, content)

    def close(self) -> None:
        self.cancel()
        self._closing.set()
        if self._copies is not None:
            self._copies.join(timeout=10)
        if self._thread is not None:
            self._thread.join(timeout=10)
        self.store.close()

    def _run(self, folders: list[str]) -> None:
        try:
            for folder in folders:
                try:
                    resolve_folder(self.base, folder)
                except ValueError:
                    continue  # seit der letzten Prüfung gesperrt
                self._check(folder)
            self._state["phase"] = "cancelled" if self._cancel.is_set() else "done"
        except Exception as exc:
            logger.exception("Drehung konnte nicht geprüft werden")
            self._state.update(phase="error", error=str(exc))

    def _check(self, folder: str) -> None:
        base = self.base.resolve()
        paths = {
            path.relative_to(base).as_posix(): path
            for path in sorted(walk_photos(base / folder, ROTATABLE, base)[0])
            if not path.is_symlink()  # sonst käme dasselbe Foto zweimal
        }
        known = self.store.fingerprints()
        writable: dict[Path, bool] = {}
        todo: list[tuple[str, Path]] = []
        for rel, path in paths.items():
            if self._cancel.is_set():
                return
            if path.parent not in writable:
                writable[path.parent] = self.writable_fn(path.parent)
            try:
                stat = path.stat()
            except OSError:
                continue  # inzwischen gelöscht
            # Was sich nicht drehen lässt, braucht keinen Vorschlag.
            if writable[path.parent] and known.get(rel) != fingerprint(stat):
                todo.append((rel, path))
        # Ein Foto-Verzeichnis ganz ohne Fotos kann auch ein fehlender Mount sein.
        roots = {rel.partition("/")[0] for rel in paths}
        below = f"{folder}/" if folder else ""
        self.store.forget(
            r for r in known
            if r.startswith(below) and r not in paths and r.partition("/")[0] in roots
        )
        if not todo:
            return

        self._state.update(phase="check", total=self._state["total"] + len(todo))
        self._state.setdefault("started", time.monotonic())
        detector = self.make_detector()
        with ThreadPoolExecutor(LOADERS) as pool:
            for start in range(0, len(todo), PORTION):
                if self._cancel.is_set():
                    return
                portion = todo[start:start + PORTION]
                rows = []
                for (rel, path), loaded in zip(
                    portion, pool.map(lambda item: self._load(detector, item[1]), portion)
                ):
                    if loaded is None:
                        self._state["failed"] += 1
                        continue
                    stat, picture = loaded
                    turns, score = detector.judge(picture)
                    rows.append((rel, path, stat, turns, score))
                self._save(rows)
                self._state["done"] += len(portion)

    @staticmethod
    def _load(detector: Detector, path: Path):
        try:
            return path.stat(), detector.load(path)
        except Exception as exc:
            logger.info("%s nicht lesbar: %s", path.name, exc)
            return None

    def _save(self, rows: list[tuple]) -> None:
        fresh = []
        for rel, path, stat, turns, score in rows:
            suggested = turns > 0 and score >= MIN_SCORE
            try:
                content = picture_id(path) if suggested else None
                now = path.stat()
            except OSError:
                continue
            if fingerprint(now) != fingerprint(stat):
                continue
            fresh.append((rel, *fingerprint(stat), turns, score, content))
            self._state["found"] += suggested
        self.store.save(fresh)
