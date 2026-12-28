"""Rotation check: results, decisions and the /rotation page."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.core.change_log import ChangeLog
from src.core.orientation import OrientationCheck, OrientationStore, fingerprint, model_path, picture_id
from src.core.photo_editor import PhotoEditor
from src.web import main

FOLDER = "dir1/Rock & Prag #1"


class FakeDetector:
    """The file name says how often a photo must be turned."""

    def __init__(self):
        self.seen = []

    def load(self, path):
        if "kaputt" in path.name:
            raise OSError("kein Bild")
        self.seen.append(path.name)
        return path.name

    def judge(self, name):
        return int(name[0]), 0.5 if "unsicher" in name else 0.95


@pytest.fixture
def setup(tmp_path, monkeypatch, fake_exiftool):
    base = tmp_path.resolve() / "photos"
    for rel in (f"{FOLDER}/1 a+b.jpg", f"{FOLDER}/2.jpg", f"{FOLDER}/0.jpg", f"{FOLDER}/1 unsicher.jpg",
                f"{FOLDER}/kaputt.jpg", f"{FOLDER}/3.png", "dir2/3.jpg", "gesperrt/1.jpg"):
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8), "blue").save(path)
    detector = FakeDetector()
    store = OrientationStore(tmp_path / "orientation.sqlite")
    check = OrientationCheck(store, lambda: detector, base, lambda p: p.name != "gesperrt")
    log = ChangeLog(tmp_path / "changes.sqlite")
    monkeypatch.setattr(main, "BASE_PHOTOS_DIR", base)
    monkeypatch.setattr(main, "orientation", check)
    monkeypatch.setattr(main, "exiftool", fake_exiftool)
    monkeypatch.setattr(main, "change_log", log)
    monkeypatch.setattr(main, "editor", PhotoEditor(fake_exiftool, log))
    monkeypatch.setattr(main, "_refresh_index", lambda paths: None)
    yield TestClient(main.app), check, detector, base
    check.close()
    log.close()


def run(check, folder=""):
    assert check.start(folder)
    check._thread.join(timeout=5)
    return check.status()


def open_files(check):
    return [photo["relpath"] for photo in check.store.candidates()]


def orientation_of(main_exiftool, path):
    return main_exiftool.data.get(str(path), {}).get("IFD0:Orientation")


def test_check_reads_only_new_and_changed_photos(setup):
    _, check, detector, base = setup
    status = run(check, "dir1")
    assert (status["phase"], status["total"], status["found"], status["failed"]) == ("done", 5, 2, 1)
    assert open_files(check) == [f"{FOLDER}/1 a+b.jpg", f"{FOLDER}/2.jpg"]
    detector.seen.clear()
    os.utime(base / FOLDER / "2.jpg", (1, 1))
    (base / FOLDER / "1 a+b.jpg").unlink()
    run(check)
    # Nur lesbare Ordner und PNG fehlen, Gelöschtes verschwindet.
    assert sorted(detector.seen) == ["2.jpg", "3.jpg"]
    assert open_files(check) == [f"{FOLDER}/2.jpg", "dir2/3.jpg"]


def test_missing_mount_does_not_erase_decisions(setup, monkeypatch):
    _, check, _, _ = setup
    run(check)
    monkeypatch.setattr("src.core.orientation.walk_photos", lambda *a: ([], []))
    run(check)
    assert len(open_files(check)) == 3


def test_one_missing_mount_keeps_its_decisions(setup):
    _, check, _, base = setup
    run(check)
    check.store.set_state(["dir2/3.jpg"], "kept")
    (base / "dir2").rename(base.parent / "weg")
    (base / FOLDER / "2.jpg").unlink()
    run(check)
    assert check.store.get("dir2/3.jpg")["state"] == "kept"
    assert check.store.get(f"{FOLDER}/2.jpg") is None


def test_links_to_photos_are_not_suggested_twice(setup):
    _, check, _, base = setup
    try:
        (base / FOLDER / "2 link.jpg").symlink_to(base / FOLDER / "2.jpg")
    except OSError:
        pytest.skip("Symlinks sind hier nicht erlaubt")
    run(check)
    assert f"{FOLDER}/2.jpg" in open_files(check)
    assert f"{FOLDER}/2 link.jpg" not in check.store.fingerprints()


def test_daily_run_covers_the_folders_checked_before(setup):
    _, check, detector, base = setup
    assert not check.start_again()
    run(check, "dir1")
    run(check, FOLDER)
    assert check.store.folders() == ["dir1"]
    detector.seen.clear()
    Image.new("RGB", (8, 8)).save(base / FOLDER / "1 neu.jpg")
    assert check.start_again()
    check._thread.join(timeout=5)
    assert detector.seen == ["1 neu.jpg"]


def test_photo_changed_during_the_check_is_not_stored(setup):
    _, check, detector, base = setup
    judge = detector.judge

    def slow(name):
        if name == "2.jpg":
            os.utime(base / FOLDER / name, (5, 5))
        return judge(name)

    detector.judge = slow
    run(check)
    assert f"{FOLDER}/2.jpg" not in check.store.fingerprints()


def test_turn_and_undo(setup, fake_exiftool):
    client, check, _, base = setup
    first, second = base / FOLDER / "1 a+b.jpg", base / FOLDER / "2.jpg"
    fake_exiftool.data[str(second)] = {"IFD0:Orientation": 6}
    run(check)
    files = open_files(check)
    result = client.post("/api/rotation/turn", json={"files": files[:1], "folder": ""}).json()
    result = client.post(
        "/api/rotation/turn", json={"files": files[1:], "folder": "", "batch": result["batch"]}
    ).json()
    assert (result["changed"], result["skipped"], result["error"]) == (2, [], None)
    assert orientation_of(fake_exiftool, first) == 6
    assert orientation_of(fake_exiftool, second) == 8
    assert orientation_of(fake_exiftool, base / "dir2/3.jpg") == 8
    assert open_files(check) == []

    # Ein zweiter Klick darf nicht noch einmal drehen.
    status = client.get("/api/rotation").json()
    assert (status["found"], status["open"]) == (len(files), 0)
    again = client.post("/api/rotation/turn", json={"files": files, "folder": ""}).json()
    assert again["changed"] == 0 and len(again["skipped"]) == 3

    assert client.post(f"/api/undo/{result['batch']}").json()["restored"] == 3
    assert orientation_of(fake_exiftool, first) is None
    assert orientation_of(fake_exiftool, second) == 6
    assert open_files(check) == files


def test_two_requests_at_once_turn_only_once(setup, monkeypatch, fake_exiftool):
    client, check, _, base = setup
    run(check)
    write = fake_exiftool.write_values

    def slow(path, values):
        time.sleep(0.2)
        write(path, values)

    monkeypatch.setattr(fake_exiftool, "write_values", slow)
    body = {"files": [f"{FOLDER}/1 a+b.jpg"]}
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(
            lambda _: client.post("/api/rotation/turn", json=body).json()["changed"], range(2)
        ))
    assert sorted(results) == [0, 1]
    assert orientation_of(fake_exiftool, base / FOLDER / "1 a+b.jpg") == 6


def test_change_with_the_same_time_and_size_is_noticed():
    def stat(ctime):
        return SimpleNamespace(st_mtime_ns=1, st_size=2, st_ctime_ns=ctime)

    assert fingerprint(stat(3)) != fingerprint(stat(4))


@pytest.mark.parametrize("result, kept", [
    ((1, 2, 9, 1), True),  # nur Rechte geändert
    ((1, 3, 9, 1), False),  # andere Größe
    ((1, 2, 9, 2), False),  # anderes Ergebnis
])
def test_decision_ends_when_the_picture_changes(tmp_path, result, kept):
    store = OrientationStore(tmp_path / "o.sqlite")
    store.save([("a.jpg", 1, 2, 3, 1, 0.95, None)])
    store.set_state(["a.jpg"], "kept")
    store.save([("a.jpg", *result, 0.95, None)])
    assert (store.candidates() == []) is kept
    store.close()


def test_daily_run_skips_folders_blocked_meanwhile(setup):
    _, check, detector, base = setup
    run(check, FOLDER)
    run(check, "dir2")
    (base / "dir1/.immich").touch()
    Image.new("RGB", (8, 8)).save(base / FOLDER / "1 neu.jpg")
    Image.new("RGB", (8, 8)).save(base / "dir2/1 neu.jpg")
    detector.seen.clear()
    check.start_again()
    check._thread.join(timeout=5)
    assert detector.seen == ["1 neu.jpg"] and check.status()["phase"] == "done"
    assert f"{FOLDER}/1 neu.jpg" not in check.store.fingerprints()


def test_changed_photo_is_not_turned(setup, fake_exiftool):
    client, check, _, base = setup
    run(check)
    os.utime(base / FOLDER / "2.jpg", (5, 5))
    result = client.post("/api/rotation/turn", json={"files": [f"{FOLDER}/2.jpg"]}).json()
    assert result["skipped"][0]["reason"] == "seit der Prüfung geändert"
    assert fake_exiftool.writes == 0


def test_keep_survives_other_edits(setup, monkeypatch, fake_exiftool):
    client, check, detector, base = setup
    run(check)
    file, path = f"{FOLDER}/2.jpg", base / FOLDER / "2.jpg"
    client.post("/api/rotation/keep", json={"files": [file]})
    assert file not in open_files(check)
    # Ein Ort macht die Datei größer, das Bild bleibt gleich.
    write = fake_exiftool.write_metadata

    def grow(files, **values):
        stat = path.stat()
        path.write_bytes(path.read_bytes() + b"x")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        write(files, **values)

    monkeypatch.setattr(fake_exiftool, "write_metadata", grow)
    change = {"subdir": FOLDER, "files": ["2.jpg"], "lat": 48.0, "lon": 16.0}
    assert client.post("/api/apply", json=change).json()["changed"] == 1
    detector.seen.clear()
    run(check)
    assert detector.seen == [] and file not in open_files(check)
    client.post("/api/rotation/keep", json={"files": [file], "keep": False})
    assert file in open_files(check)


def test_editing_a_photo_changed_elsewhere_keeps_it_due(setup):
    client, check, detector, base = setup
    run(check)
    os.utime(base / FOLDER / "2.jpg", (5, 5))  # z. B. in einem anderen Programm gedreht
    batch = client.post("/api/apply", json={
        "subdir": FOLDER, "files": ["2.jpg"], "lat": 48.0, "lon": 16.0,
    }).json()["batch"]
    client.post(f"/api/undo/{batch}")
    detector.seen.clear()
    run(check)
    assert detector.seen == ["2.jpg"]


def test_turning_in_the_editor_drops_the_suggestion(setup):
    client, check, _, _ = setup
    run(check)
    client.post("/rotate", json={"subdir": FOLDER, "file": "2.jpg", "direction": "cw"})
    assert f"{FOLDER}/2.jpg" not in check.store.fingerprints()


def test_failed_write_is_reported_and_checked_again(setup, monkeypatch, fake_exiftool):
    client, check, _, _ = setup
    run(check)

    write, reported = fake_exiftool.write_values, []

    def fail(path, values):
        if not path.endswith("2.jpg"):
            raise RuntimeError("Platte voll")
        write(path, values)

    monkeypatch.setattr(fake_exiftool, "write_values", fail)
    monkeypatch.setattr(main, "faces", SimpleNamespace(submit=reported.extend))
    result = client.post("/api/rotation/turn", json={"files": open_files(check)}).json()
    assert result["changed"] == 1 and "Platte voll" in result["error"]
    assert reported == [f"{FOLDER}/2.jpg"]  # Immich erfährt nur, was wirklich gedreht ist
    assert open_files(check) == []


def test_page_lists_suggestions_per_folder(setup):
    client, check, _, _ = setup
    assert "Noch nichts" not in client.get("/rotation").text  # Text setzt das Skript
    run(check)
    page = client.get("/rotation").text
    assert page.count("data-file=") == 3 and "rotate: 270deg" in page
    page = client.get("/rotation", params={"folder": FOLDER, "page": 99}).text
    assert page.count("data-file=") == 2
    assert "file=1%20a%2Bb.jpg" in page and "Rock%20%26%20Prag%20%231" in page


def test_picture_id_ignores_metadata(tmp_path):
    exif = Image.Exif()
    exif[0x0112], exif[0x010F] = 6, "Kamera"
    image = Image.linear_gradient("L")
    image.save(tmp_path / "a.jpg")
    image.save(tmp_path / "b.jpg", exif=exif, comment="Notiz")
    image.rotate(90).save(tmp_path / "c.jpg")
    (tmp_path / "d.jpg").write_bytes(b"\xff\xd8\xff")
    first = picture_id(tmp_path / "a.jpg")
    assert first and first == picture_id(tmp_path / "b.jpg") != picture_id(tmp_path / "c.jpg")
    assert picture_id(tmp_path / "d.jpg") is None


def test_copies_are_one_suggestion(setup):
    client, check, _, base = setup
    first, copy = f"{FOLDER}/2.jpg", "dir2/2 Kopie & mehr.jpg"
    (base / copy).write_bytes((base / first).read_bytes())
    run(check)
    assert len(open_files(check)) == 4 and check.store.open_count() == 3
    [shown] = [p for p in check.store.suggestions() if p["copies"]]
    assert (shown["relpath"], shown["copies"], shown["done"]) == (first, [copy], [])
    # Im Ordner der Kopie steht sie vorn.
    assert copy in [p["relpath"] for p in check.store.suggestions("dir2")]
    assert "Kopien mitnehmen" in client.get("/rotation").text

    client.post("/api/rotation/turn", json={"files": [first]})
    [rest] = [p for p in check.store.suggestions() if p["relpath"] == copy]
    assert rest["copies"] == [] and rest["done"] == [{"relpath": first, "state": "turned"}]
    page = client.get("/rotation").text
    assert "Kopie schon gedreht" in page and "Kopien mitnehmen" not in page


def test_copies_are_found_in_results_of_older_versions(setup, tmp_path):
    _, check, _, base = setup
    run(check)
    known = check.store.get(f"{FOLDER}/2.jpg")["content"]
    check.store._write("UPDATE photos SET content=?", [(None,)])
    os.utime(base / "dir2/3.jpg", (1, 1))  # seither geändert
    check.find_copies()
    check._copies.join(timeout=5)
    assert known and check.store.get(f"{FOLDER}/2.jpg")["content"] == known
    assert check.store.without_content() == ["dir2/3.jpg"]


def test_paths_outside_are_refused(setup):
    client, _, _, _ = setup
    assert client.post("/api/rotation/check", json={"folder": "../x"}).status_code >= 400
    assert client.post("/api/rotation/turn", json={"files": ["../../x/1.jpg"]}).status_code >= 400


def test_section_is_hidden_without_the_model(monkeypatch, tmp_path):
    monkeypatch.setenv("ORIENTATION_MODEL", str(tmp_path / "fehlt.onnx"))
    assert model_path() is None
    monkeypatch.setattr(main, "orientation", None)
    assert TestClient(main.app).get("/rotation").status_code == 404
    assert "/rotation" not in [href for href, _, _ in main._nav_items()]


def test_real_model_loads_and_answers(tmp_path, monkeypatch):
    """Runs in the Docker image, where the model must exist."""
    required = os.environ.get("REQUIRE_MODEL")
    monkeypatch.setenv("ORIENTATION_MODEL", required or "models/orientation.onnx")
    model = model_path()
    if model is None:
        assert not required, "Modell fehlt, ist hier aber vorgeschrieben"
        pytest.skip("Modell nicht vorhanden")
    from src.core.orientation import Detector

    path = tmp_path / "a.jpg"
    Image.linear_gradient("L").resize((600, 400)).convert("RGB").save(path)
    detector = Detector(model)
    turns, score = detector.judge(detector.load(path))
    assert turns in range(4) and 0 < score <= 1
