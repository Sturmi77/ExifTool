"""Tests for the gap scanner (ExifTool mocked)."""
import threading
from pathlib import Path

from PIL import Image

from src.core.gap_index import GapIndex, GapQuery
from src.core.gap_scanner import GapScanner, row_from_meta, walk_images


class FakeExif:
    def __init__(self, by_path: dict[str, dict] | None = None):
        self.by_path = by_path or {}
        self.calls: list[list[str]] = []

    def read_metadata_batch(self, paths, tags=None):
        self.calls.append(list(paths))
        rows = []
        resolved_map = {str(Path(key).resolve()): value for key, value in self.by_path.items()}
        for path in paths:
            meta = dict(resolved_map.get(str(Path(path).resolve()), {}))
            meta.setdefault("SourceFile", path)
            rows.append(meta)
        return rows


def _jpg(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), color="red").save(path, "JPEG")


def test_walk_images_skips_hidden(tmp_path):
    _jpg(tmp_path / "dir1" / "a.jpg")
    _jpg(tmp_path / "dir1" / ".hidden.jpg")
    _jpg(tmp_path / "dir1" / ".trash" / "b.jpg")
    found = {p.name for p in walk_images(tmp_path)}
    assert found == {"a.jpg"}


def test_empty_date_and_zero_position_are_gaps():
    def read(**meta):
        return row_from_meta("a.jpg", 1.0, 1, True, meta)

    empty = read(DateTimeOriginal="0000:00:00 00:00:00", GPSLatitude=0, GPSLongitude=0)
    assert (empty.has_date, empty.datetime) == (False, None)
    assert (empty.has_gps, empty.lat, empty.lon) == (False, None, None)
    # Ein gültiges CreateDate zählt, auch wenn DateTimeOriginal leer ist.
    row = read(DateTimeOriginal="0000:00:00 00:00:00", CreateDate="2008:05:01 10:00:00.50+02:00",
               GPSLatitude=0, GPSLongitude=9.4)
    assert (row.datetime, row.has_gps) == ("2008:05:01 10:00:00", True)


def test_row_from_meta_gap_flags():
    row = row_from_meta(
        "dir1/a.jpg",
        mtime=1.0,
        size=10,
        writable=False,
        meta={"DateTimeOriginal": "2024:01:01 00:00:00", "Make": "Canon"},
    )
    assert row.has_date is True
    assert row.has_exif is False
    assert row.has_gps is False
    assert row.has_make is True
    assert row.writable is False

    partial = row_from_meta(
        "dir1/b.jpg",
        mtime=1.0,
        size=10,
        writable=True,
        meta={"GPSLatitude": 48.4},
    )
    assert partial.has_gps is False
    complete = row_from_meta(
        "dir1/c.jpg",
        mtime=1.0,
        size=10,
        writable=True,
        meta={"GPSLatitude": 48.4, "GPSLongitude": 16.2},
    )
    assert complete.has_gps is True


def test_scan_indexes_files_and_skips_unchanged(tmp_path):
    photos = tmp_path / "photos"
    one = photos / "dir1" / "one.jpg"
    two = photos / "dir1" / "sub" / "two.jpg"
    _jpg(one)
    _jpg(two)

    fake = FakeExif({
        str(one): {
            "SourceFile": str(one),
            "ExifByteOrder": "MM",
            "DateTimeOriginal": "2024:01:01 00:00:00",
            "GPSLatitude": 48.4,
            "Make": "Canon",
        },
        str(two): {"SourceFile": str(two)},
    })
    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(
        index, fake, photos, batch_size=10, writable_fn=lambda p: True
    )
    scanner._scan(index.create_job())

    assert len(fake.calls) == 1
    folders = {f["relpath"]: f for f in index.list_folders()}
    assert folders["dir1"]["photo_count"] == 2
    assert folders["dir1/sub"]["missing_gps_count"] == 1
    assert folders["dir1/sub"]["missing_date_count"] == 1

    fake.calls.clear()
    scanner._scan(index.create_job())
    assert fake.calls == []
    job = index.latest_job()
    assert job["skipped"] == 2
    assert job["status"] == "done"
    index.close()


def test_scan_marks_read_only_folder(tmp_path):
    photos = tmp_path / "photos"
    path = photos / "dir1" / "ro" / "a.jpg"
    _jpg(path)
    fake = FakeExif({str(path): {"SourceFile": str(path)}})
    index = GapIndex(tmp_path / "gaps.sqlite")

    def writable_fn(folder: Path) -> bool:
        return folder.name != "ro"

    scanner = GapScanner(index, fake, photos, writable_fn=writable_fn)
    scanner._scan(index.create_job())
    folders = {f["relpath"]: f for f in index.list_folders()}
    assert folders["dir1/ro"]["is_writable"] == 0
    assert folders["dir1"]["is_writable"] == 1
    known = index.known_fingerprints()
    assert known["dir1/ro/a.jpg"][2] == 0
    index.close()


def test_folder_scan_leaves_the_rest_alone(tmp_path):
    photos = tmp_path / "photos"
    names = ["dir1/a.jpg", "dir1/sub/b.jpg", "dir1/sub/c.jpg", "dir1/sub2/d.jpg", "dir2/ro/e.jpg"]
    for name in names:
        _jpg(photos / name)
    fake = FakeExif()
    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(index, fake, photos, writable_fn=lambda p: p.name != "ro")
    scanner._scan(index.create_job())
    last_full = index.totals()["last_scan"]
    assert last_full

    # Gelöscht und neu: beides zählt nur im gescannten Ordner.
    for name in ("dir1/sub/b.jpg", "dir1/sub2/d.jpg"):
        (photos / name).unlink()
    _jpg(photos / "dir1/sub/neu.jpg")
    _jpg(photos / "dir1/sub2/neu.jpg")
    fake.calls.clear()
    scanner._scan(index.create_job("dir1/sub"), "dir1/sub")
    assert [Path(p).name for call in fake.calls for p in call] == ["neu.jpg"]
    assert set(index.known_fingerprints()) == {
        "dir1/a.jpg", "dir1/sub/c.jpg", "dir1/sub/neu.jpg", "dir1/sub2/d.jpg", "dir2/ro/e.jpg",
    }
    folders = {f["relpath"]: f for f in index.list_folders()}
    assert folders["dir1"]["photo_count"] == 4
    assert folders["dir2/ro"]["is_writable"] == 0
    # Ein Ordner-Scan gilt nicht als vollständige Prüfung.
    index._conn.execute("UPDATE jobs SET finished_at='2099' WHERE folder!=''")
    assert index.totals()["last_scan"] == last_full
    index.close()


def test_full_scan_reads_unchanged_files_again(tmp_path):
    photos = tmp_path / "photos"
    path = photos / "dir1" / "a.jpg"
    _jpg(path)
    fake = FakeExif()
    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(index, fake, photos, writable_fn=lambda p: True)
    scanner._scan(index.create_job())
    assert _has_date(index) == {"dir1/a.jpg": 0}
    fake.by_path = {str(path): {"DateTimeOriginal": "2024:01:01 00:00:00"}}
    scanner._scan(index.create_job())
    assert _has_date(index) == {"dir1/a.jpg": 0}
    scanner._scan(index.create_job(full=True), full=True)
    assert _has_date(index) == {"dir1/a.jpg": 1}
    assert index.latest_job()["skipped"] == 0
    index.close()


def test_eta_seconds_from_progress():
    from datetime import datetime, timedelta, timezone

    from src.core.gap_scanner import _eta_seconds

    started = (datetime.now(timezone.utc) - timedelta(seconds=10)).replace(microsecond=0).isoformat()
    eta = _eta_seconds({"running": True, "done": 10, "total": 100, "started_at": started})
    assert eta is not None and eta > 0
    assert _eta_seconds({"running": False, "done": 10, "total": 100, "started_at": started}) is None
    assert _eta_seconds({"running": True, "done": 0, "total": 100, "started_at": started}) is None


def test_refresh_updates_only_known_files(tmp_path):
    photos = (tmp_path / "photos").resolve()
    known, unknown = photos / "dir1" / "a.jpg", photos / "dir1" / "neu.jpg"
    _jpg(known)
    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(index, FakeExif(), photos, writable_fn=lambda p: True)
    scanner._scan(index.create_job())
    _jpg(unknown)
    edited = FakeExif({str(known): {"DateTimeOriginal": "2024:01:01 00:00:00"}})
    scanner.refresh(photos, [known, unknown], edited)
    rows = {r["relpath"]: r for r in index.iter_files(GapQuery())}
    assert list(rows) == ["dir1/a.jpg"]
    assert rows["dir1/a.jpg"]["has_date"] == 1
    index.close()


DATED = {"DateTimeOriginal": "2024:01:01 00:00:00"}


def _has_date(index):
    return {r["relpath"]: r["has_date"] for r in index.iter_files(GapQuery())}


def test_concurrent_refreshes_keep_the_newest_values(tmp_path):
    photos = (tmp_path / "photos").resolve()
    path = photos / "dir1" / "a.jpg"
    _jpg(path)
    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(index, FakeExif(), photos, writable_fn=lambda p: True)
    scanner._scan(index.create_job())
    reading, go_on = threading.Event(), threading.Event()

    class Slow(FakeExif):
        def read_metadata_batch(self, paths, tags=None):
            rows = super().read_metadata_batch(paths, tags)
            reading.set()
            go_on.wait(5)
            return rows

    first = threading.Thread(target=scanner.refresh, args=(photos, [path], Slow()))
    first.start()
    assert reading.wait(5)
    second = threading.Thread(
        target=scanner.refresh, args=(photos, [path], FakeExif({str(path): DATED}))
    )
    second.start()
    second.join(0.2)
    go_on.set()
    first.join(5)
    second.join(5)
    assert _has_date(index) == {"dir1/a.jpg": 1}
    index.close()


def test_edit_during_scan_is_not_overwritten(tmp_path):
    photos = (tmp_path / "photos").resolve()
    path = photos / "dir1" / "a.jpg"
    _jpg(path)
    index = GapIndex(tmp_path / "gaps.sqlite")

    class EditedWhileReading(FakeExif):
        def read_metadata_batch(self, paths, tags=None):
            rows = super().read_metadata_batch(paths, tags)
            if len(self.calls) == 1:
                self.by_path[str(path)] = DATED
                scanner.refresh(photos, [path], FakeExif(self.by_path))
            return rows

    scanner = GapScanner(index, EditedWhileReading(), photos, writable_fn=lambda p: True)
    scanner._scan(index.create_job())
    assert _has_date(index) == {"dir1/a.jpg": 1}
    index.close()
