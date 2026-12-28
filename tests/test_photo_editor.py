"""Journal, undo and lossless rotation."""
from datetime import datetime, timedelta

import pytest
from PIL import Image, ImageOps

from src.core.change_log import ChangeLog
from src.core.photo_editor import CLOCKWISE, COUNTERCLOCKWISE, Change, PhotoEditor

OLD = "2016:07:17 10:45:13"
NEW = "2024:08:15 12:30:00"
SET_OLD = Change("set", datetime(2016, 7, 17, 10, 45, 13))
SET_NEW = Change("set", datetime(2024, 8, 15, 12, 30))


@pytest.fixture
def log(tmp_path):
    journal = ChangeLog(tmp_path / "cfg" / "changes.sqlite")
    yield journal
    journal.close()


def photos(tmp_path, *names):
    folder = tmp_path.resolve() / "photos" / "dir1"
    folder.mkdir(parents=True, exist_ok=True)
    result = []
    for name in names:
        path = folder / name
        image = Image.linear_gradient("L").resize((60, 40)).convert("RGB")
        image.paste("red", (0, 0, 20, 10))
        image.save(path, quality=95)
        result.append(path)
    return folder.parent, result


def test_apply_and_undo_restore_exact_state(tmp_path, log, fake_exiftool):
    base, (a, b) = photos(tmp_path, "a.jpg", "b.jpg")
    fake_exiftool.data[str(a)] = {"ExifIFD:DateTimeOriginal": OLD}
    editor = PhotoEditor(fake_exiftool, log)
    result = editor.apply(base, [a, b], SET_NEW)
    assert (result.changed, result.total, result.error) == (2, 2, None)

    undone = editor.undo(base, result.batch_id)
    assert undone.skipped == []
    assert fake_exiftool.data[str(a)] == {"ExifIFD:DateTimeOriginal": OLD}
    assert fake_exiftool.data[str(b)] == {}
    assert editor.undo(base, result.batch_id).restored == []


def test_undo_skips_files_changed_since(tmp_path, log, fake_exiftool):
    base, (a, b) = photos(tmp_path, "a.jpg", "b.jpg")
    editor = PhotoEditor(fake_exiftool, log)
    first = editor.apply(base, [a, b], SET_OLD)
    editor.apply(base, [a], SET_NEW)
    undone = editor.undo(base, first.batch_id)
    assert undone.restored == [b]
    assert undone.skipped == [("dir1/a.jpg", "seither erneut geändert")]
    assert fake_exiftool.data[str(a)]["ExifIFD:DateTimeOriginal"] == NEW


def test_partial_failure_is_reported_and_undoable(tmp_path, log, fake_exiftool):
    base, (a, b) = photos(tmp_path, "a.jpg", "b.jpg")
    fake_exiftool.fail_on = {"b.jpg"}
    editor = PhotoEditor(fake_exiftool, log)
    result = editor.apply(base, [a, b], SET_NEW)
    assert result.changed == 1
    assert "kaputte Datei" in result.error
    editor.undo(base, result.batch_id)
    assert fake_exiftool.data[str(a)] == {}


def test_nothing_is_written_when_journal_fails(tmp_path, log, fake_exiftool, monkeypatch):
    base, (a,) = photos(tmp_path, "a.jpg")

    def broken(*args):
        raise OSError("Platte voll")

    monkeypatch.setattr(log, "begin", broken)
    with pytest.raises(OSError):
        PhotoEditor(fake_exiftool, log).apply(base, [a], SET_NEW)
    assert fake_exiftool.writes == 0


def test_undo_after_crash_uses_old_values(tmp_path, log, fake_exiftool):
    base, (a,) = photos(tmp_path, "a.jpg")
    batch = log.begin("Datum", "dir1", ["DateTimeOriginal"], {"dir1/a.jpg": {}})
    fake_exiftool.data[str(a)] = {"ExifIFD:DateTimeOriginal": NEW}
    assert PhotoEditor(fake_exiftool, log).undo(base, batch).restored == [a]
    assert fake_exiftool.data[str(a)] == {}


def test_undo_respects_blocked_folder(tmp_path, log, fake_exiftool):
    base, (a,) = photos(tmp_path, "a.jpg")
    editor = PhotoEditor(fake_exiftool, log)
    result = editor.apply(base, [a], SET_NEW)
    (a.parent / ".immich").touch()
    undone = editor.undo(base, result.batch_id)
    assert undone.restored == []
    assert "gesperrt" in undone.skipped[0][1]


@pytest.mark.parametrize("start", range(1, 9))
@pytest.mark.parametrize(
    "table, pil_turn",
    [(CLOCKWISE, Image.Transpose.ROTATE_270), (COUNTERCLOCKWISE, Image.Transpose.ROTATE_90)],
)
def test_orientation_tables_turn_the_visible_picture(start, table, pil_turn):
    image = Image.new("L", (3, 2))
    image.putdata([1, 2, 3, 4, 5, 6])

    def shown(orientation):
        copy = image.copy()
        copy.getexif()[274] = orientation
        return ImageOps.exif_transpose(copy)

    turned = shown(table[start])
    expected = shown(start).transpose(pil_turn)
    assert turned.size == expected.size
    assert turned.tobytes() == expected.tobytes()


def plan_one(tool, log, path, change):
    (item,) = PhotoEditor(tool, log).plan([path], change)
    return item


def test_shift_keeps_distance_and_skips_undated(tmp_path, log, fake_exiftool):
    base, (a, b, c) = photos(tmp_path, "a.jpg", "b.jpg", "c.jpg")
    fake_exiftool.data[str(a)] = {"ExifIFD:DateTimeOriginal": "2024:12:31 23:30:00"}
    fake_exiftool.data[str(b)] = {"ExifIFD:CreateDate": "2024:12:31 23:30:05"}
    change = Change("shift", shift=timedelta(hours=1))
    editor = PhotoEditor(fake_exiftool, log)
    assert [i.notes for i in editor.plan([a, b, c], change)] == [
        [], [], ["kein Datum zum Verschieben"],
    ]
    result = editor.apply(base, [a, b, c], change)
    assert (result.changed, result.total) == (2, 2)
    assert fake_exiftool.data[str(a)]["ExifIFD:DateTimeOriginal"] == "2025:01:01 00:30:00"
    assert fake_exiftool.data[str(b)]["ExifIFD:DateTimeOriginal"] == "2025:01:01 00:30:05"
    assert str(c) not in fake_exiftool.data


def test_filename_mode_keeps_existing_date(tmp_path, log, fake_exiftool):
    _, (path,) = photos(tmp_path, "2016-07-17 17.48.28.jpg")
    change = Change("filename", keep_date=True)
    assert plan_one(fake_exiftool, log, path, change).new_date == datetime(2016, 7, 17, 17, 48, 28)
    fake_exiftool.data[str(path)] = {"ExifIFD:DateTimeOriginal": NEW}
    item = plan_one(fake_exiftool, log, path, change)
    assert not item.changed and item.notes == ["Datum vorhanden, bleibt"]


def test_zero_date_counts_as_missing(tmp_path, log, fake_exiftool):
    _, (path,) = photos(tmp_path, "a.jpg")
    fake_exiftool.data[str(path)] = {"ExifIFD:DateTimeOriginal": "0000:00:00 00:00:00"}
    assert plan_one(fake_exiftool, log, path, Change("set", SET_NEW.date, keep_date=True)).changed


def test_keep_gps_replaces_position_zero(tmp_path, log, fake_exiftool):
    path = tmp_path / "null.jpg"
    path.write_bytes(b"x")
    fake_exiftool.data[str(path)] = {"GPS:GPSLatitude": 0.0, "GPS:GPSLongitude": 0.0}
    change = Change(gps=(48.0, 16.0), keep_gps=True)
    [item] = PhotoEditor(fake_exiftool, log).plan([path], change)
    assert (item.old_gps, item.new_gps) == (None, (48.0, 16.0))


def test_keep_gps_and_identical_values_are_not_written(tmp_path, log, fake_exiftool):
    base, (path,) = photos(tmp_path, "a.jpg")
    fake_exiftool.data[str(path)] = {"GPS:GPSLatitude": 48.0, "GPS:GPSLongitude": 16.0}
    editor = PhotoEditor(fake_exiftool, log)
    for change in (Change(gps=(1.0, 2.0), keep_gps=True), Change(gps=(48.0, 16.0))):
        assert editor.apply(base, [path], change).batch_id is None
    assert fake_exiftool.writes == 0
    assert log.list_batches()[1] == 0


@pytest.mark.parametrize("stored", [
    {"ExifIFD:CreateDate": NEW},
    {"ExifIFD:DateTimeOriginal": NEW},
    {"ExifIFD:DateTimeOriginal": NEW, "ExifIFD:CreateDate": OLD, "IFD0:ModifyDate": NEW},
    {"ExifIFD:DateTimeOriginal": NEW, "ExifIFD:CreateDate": NEW, "IFD0:ModifyDate": OLD},
])
def test_same_date_still_repairs_other_date_tags(tmp_path, log, fake_exiftool, stored):
    base, (path,) = photos(tmp_path, "a.jpg")
    fake_exiftool.data[str(path)] = dict(stored)
    editor = PhotoEditor(fake_exiftool, log)
    assert editor.apply(base, [path], SET_NEW).changed == 1
    assert set(fake_exiftool.data[str(path)].values()) == {NEW}
    assert plan_one(fake_exiftool, log, path, SET_NEW).notes == ["Datum stimmt bereits"]


def test_portions_form_one_change_and_undo_in_portions(tmp_path, log, fake_exiftool):
    base, files = photos(tmp_path, *(f"{i}.jpg" for i in range(5)))
    editor = PhotoEditor(fake_exiftool, log)
    first = editor.apply(base, files[:3], SET_NEW)
    second = editor.apply(base, files[3:], SET_NEW, first.batch_id)
    assert second.batch_id == first.batch_id
    assert log.list_batches()[0][0]["files"] == 5
    with pytest.raises(ValueError):
        editor.apply(base, files[:1], Change(gps=(1.0, 1.0)), first.batch_id)

    fake_exiftool.data[str(files[0])]["ExifIFD:DateTimeOriginal"] = OLD
    after, restored, rounds = 0, 0, 0
    while after is not None:
        part = editor.undo(base, first.batch_id, after, limit=2)
        after, restored, rounds = part.next_entry, restored + len(part.restored), rounds + 1
    assert (restored, rounds) == (4, 3)


# ── Mit echtem ExifTool ─────────────────────────────────────────────────────

ALL_TAGS = [
    "DateTimeOriginal", "CreateDate", "ModifyDate", "Orientation", "Make",
    "GPSLatitude", "GPSLatitudeRef", "GPSLongitude", "GPSLongitudeRef",
]


@pytest.mark.parametrize("name", [
    "a.jpg", "Ä & b+c #1 100%.jpg", "a.png", "a.webp", "a.gif", "a.avif",
])
@pytest.mark.parametrize("prefilled", [False, True])
def test_real_apply_and_undo(tmp_path, log, real_exiftool, name, prefilled):
    base, (path,) = photos(tmp_path, name)
    if prefilled:
        real_exiftool.write_values(str(path), {
            "ExifIFD:DateTimeOriginal": OLD, "IFD0:Make": "TestCam",
            "GPS:GPSLatitude": 33.865143, "GPS:GPSLatitudeRef": "S",
            "GPS:GPSLongitude": 151.2099, "GPS:GPSLongitudeRef": "E",
            "XMP-exif:DateTimeOriginal": OLD,
        })
    before = real_exiftool.read_groups([str(path)], ALL_TAGS)[str(path)]
    assert bool(before) is prefilled
    editor = PhotoEditor(real_exiftool, log)

    result = editor.apply(base, [path], Change("set", SET_NEW.date, gps=(48.401, 16.168)))
    assert result.error is None and result.changed == 1
    written = real_exiftool.read_metadata(str(path))
    assert written["DateTimeOriginal"] == NEW
    assert abs(written["GPSLatitude"] - 48.401) < 1e-4

    again = editor.plan([path], Change("set", SET_NEW.date))[0]
    assert again.notes == ["Datum stimmt bereits"]

    undone = editor.undo(base, result.batch_id)
    assert undone.skipped == []
    after = real_exiftool.read_groups([str(path)], ALL_TAGS)[str(path)]
    assert after == pytest.approx(before) if not prefilled else after.keys() == before.keys()
    for key, value in before.items():
        assert after[key] == (pytest.approx(value) if isinstance(value, float) else value)


@pytest.mark.parametrize("direction, pil_turn", [
    ("cw", Image.Transpose.ROTATE_270), ("ccw", Image.Transpose.ROTATE_90),
])
def test_real_rotation_is_lossless(tmp_path, log, real_exiftool, direction, pil_turn):
    base, (path,) = photos(tmp_path, "a.jpg")
    real_exiftool.write_metadata([str(path)], date=OLD, lat="48.4", lon="16.1")
    real_exiftool.write_values(str(path), {"IFD0:Make": "TestCam"})
    stored = Image.open(path).convert("RGB")
    kept = [t for t in ALL_TAGS if t != "Orientation"]
    metadata = real_exiftool.read_groups([str(path)], kept)
    editor = PhotoEditor(real_exiftool, log)

    for _ in range(4):
        shown = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        result = editor.rotate(base, path, direction)
        assert result.error is None
        turned = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        assert turned.tobytes() == shown.transpose(pil_turn).tobytes()
    assert Image.open(path).convert("RGB").tobytes() == stored.tobytes()
    assert real_exiftool.read_groups([str(path)], kept) == metadata


@pytest.mark.parametrize("name", ["a.jpg", "a.png"])
@pytest.mark.parametrize("gps", [(48.401, 16.168), (-33.865143, -70.5)])
@pytest.mark.parametrize("with_xmp", [False, True])
def test_real_gps_keeps_sign(tmp_path, log, real_exiftool, name, gps, with_xmp):
    base, (path,) = photos(tmp_path, name)
    if with_xmp:
        real_exiftool.write_values(
            str(path), {"XMP-exif:GPSLatitude": 1.5, "XMP-exif:GPSLongitude": 2.5}
        )
    editor = PhotoEditor(real_exiftool, log)
    assert editor.apply(base, [path], Change(gps=gps)).error is None
    row = real_exiftool.read_metadata(str(path))
    assert (row["GPSLatitude"], row["GPSLongitude"]) == pytest.approx(gps, abs=1e-5)
    stored = real_exiftool.read_groups(
        [str(path)], ["GPSLatitude", "GPSLongitude", "GPSLatitudeRef", "GPSLongitudeRef"]
    )[str(path)]
    assert stored["GPS:GPSLatitude"] == pytest.approx(abs(gps[0]), abs=1e-5)
    assert stored["GPS:GPSLatitudeRef"] == ("S" if gps[0] < 0 else "N")
    assert stored["GPS:GPSLongitudeRef"] == ("W" if gps[1] < 0 else "E")
    if with_xmp:
        assert stored["XMP-exif:GPSLatitude"] == pytest.approx(gps[0], abs=1e-5)
        assert stored["XMP-exif:GPSLongitude"] == pytest.approx(gps[1], abs=1e-5)


def test_real_filename_date_and_shift(tmp_path, log, real_exiftool):
    base, files = photos(tmp_path, "2016-07-17 17.48.28.jpg", "2016-07-17 17.48.31.jpg")
    editor = PhotoEditor(real_exiftool, log)
    assert editor.apply(base, files, Change("filename")).changed == 2
    assert editor.apply(base, files, Change("shift", shift=timedelta(hours=-1))).changed == 2
    dates = [r["DateTimeOriginal"] for r in real_exiftool.read_metadata_batch([str(f) for f in files])]
    assert dates == ["2016:07:17 16:48:28", "2016:07:17 16:48:31"]
