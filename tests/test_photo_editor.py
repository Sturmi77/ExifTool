"""Journal, undo and lossless rotation."""
import pytest
from PIL import Image, ImageOps

from src.core.change_log import ChangeLog
from src.core.photo_editor import CLOCKWISE, COUNTERCLOCKWISE, PhotoEditor

OLD = "2016:07:17 10:45:13"
NEW = "2024:08:15 12:30:00"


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
    result = editor.apply(base, [a, b], date=NEW)
    assert (result.changed, result.total, result.error) == (2, 2, None)

    undone = editor.undo(base, result.batch_id)
    assert undone.skipped == []
    assert fake_exiftool.data[str(a)] == {"ExifIFD:DateTimeOriginal": OLD}
    assert fake_exiftool.data[str(b)] == {}
    assert editor.undo(base, result.batch_id).restored == []


def test_undo_skips_files_changed_since(tmp_path, log, fake_exiftool):
    base, (a, b) = photos(tmp_path, "a.jpg", "b.jpg")
    editor = PhotoEditor(fake_exiftool, log)
    first = editor.apply(base, [a, b], date=OLD)
    editor.apply(base, [a], date=NEW)
    undone = editor.undo(base, first.batch_id)
    assert undone.restored == [b]
    assert undone.skipped == [("dir1/a.jpg", "seither erneut geändert")]
    assert fake_exiftool.data[str(a)]["ExifIFD:DateTimeOriginal"] == NEW


def test_partial_failure_is_reported_and_undoable(tmp_path, log, fake_exiftool):
    base, (a, b) = photos(tmp_path, "a.jpg", "b.jpg")
    fake_exiftool.fail_on = {"b.jpg"}
    editor = PhotoEditor(fake_exiftool, log)
    result = editor.apply(base, [a, b], date=NEW)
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
        PhotoEditor(fake_exiftool, log).apply(base, [a], date=NEW)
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
    result = editor.apply(base, [a], date=NEW)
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


# ── Mit echtem ExifTool ─────────────────────────────────────────────────────

ALL_TAGS = [
    "DateTimeOriginal", "CreateDate", "ModifyDate", "Orientation", "Make",
    "GPSLatitude", "GPSLatitudeRef", "GPSLongitude", "GPSLongitudeRef",
]


@pytest.mark.parametrize("name", ["a.jpg", "Ä & b+c #1 100%.jpg", "a.png"])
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

    result = editor.apply(base, [path], date=NEW, lat="48.401", lon="16.168")
    assert result.error is None and result.changed == 1
    written = real_exiftool.read_metadata(str(path))
    assert written["DateTimeOriginal"] == NEW
    assert abs(written["GPSLatitude"] - 48.401) < 1e-4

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
