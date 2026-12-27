"""Editor routes: special characters, blocked folders, history, responsiveness."""
import html
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.core.change_log import ChangeLog
from src.core.photo_editor import PhotoEditor
from src.web import main

FOLDER = "Rock'n'Roll & Prag #1 50%+"
FILE = "a+b & c#1 100%.jpg"


@pytest.fixture
def client(tmp_path, monkeypatch, fake_exiftool):
    base = tmp_path.resolve() / "photos"
    folder = base / "dir1" / FOLDER
    folder.mkdir(parents=True)
    Image.new("RGB", (8, 8), "blue").save(folder / FILE, "JPEG")
    Image.new("RGB", (8, 8), "blue").save(folder / "z.png")
    log = ChangeLog(tmp_path / "changes.sqlite")
    monkeypatch.setattr(main, "BASE_PHOTOS_DIR", base)
    monkeypatch.setattr(main, "exiftool", fake_exiftool)
    monkeypatch.setattr(main, "change_log", log)
    monkeypatch.setattr(main, "editor", PhotoEditor(fake_exiftool, log))
    monkeypatch.setattr(main, "_refresh_index", lambda paths: None)
    yield TestClient(main.app, follow_redirects=False)
    log.close()


def links(page):
    return [html.unescape(h) for h in re.findall(r'(?:href|src)="(/[^"]*)"', page.text)]


def test_every_link_works_with_special_characters(client):
    page = client.get("/", params={"subdir": "dir1"})
    target = next(h for h in links(page) if "Rock" in h)
    page = client.get(target)
    assert f"({2})" in page.text
    image = next(h for h in links(page) if h.startswith("/thumb") and "a%2Bb" in h)
    assert client.get(image).status_code == 200
    file_link = next(h for h in links(page) if "selected=a%2Bb" in h)
    assert html.escape(FILE) in client.get(file_link).text
    assert "onclick=\"navigate" not in page.text


def test_apply_returns_to_the_same_folder_and_can_be_undone(client, fake_exiftool):
    response = client.post("/apply", data={
        "subdir": f"dir1/{FOLDER}", "selected_files": [FILE],
        "exif_datetime": "2024:08:15 12:30:00", "lat": "48,401", "lon": "16.168",
    })
    location = response.headers["location"]
    query = parse_qs(urlsplit(location).query)
    assert query["subdir"] == [f"dir1/{FOLDER}"]
    page = client.get(location)
    undo = re.search(r'action="(/history/\d+/undo)"', page.text).group(1)
    (stored,) = fake_exiftool.data.values()
    assert stored["GPS:GPSLatitude"] == 48.401

    history = client.get(client.post(undo).headers["location"])
    assert "1 Datei(en) zurückgesetzt" in history.text
    assert "2024:08:15 12:30:00" in history.text
    assert stored == {}


@pytest.mark.parametrize("lat", ["abc", "91", "nan"])
def test_apply_rejects_bad_coordinates(client, fake_exiftool, lat):
    response = client.post("/apply", data={
        "subdir": f"dir1/{FOLDER}", "selected_files": [FILE], "lat": lat,
    })
    assert "Breitengrad" in client.get(response.headers["location"]).text
    assert fake_exiftool.writes == 0


def test_blocked_and_outside_folders_are_refused(client, fake_exiftool, tmp_path):
    library = main.BASE_PHOTOS_DIR / "dir1" / "library"
    library.mkdir()
    (library / ".immich").touch()
    Image.new("RGB", (8, 8)).save(library / "x.jpg")
    (tmp_path / "photos_geheim").mkdir()

    assert "library" not in client.get("/", params={"subdir": "dir1"}).text
    assert "gesperrt" in client.get("/", params={"subdir": "dir1/library"}).text
    assert client.get("/browse", params={"subdir": "dir1/library"}).status_code == 403
    assert client.get("/browse", params={"subdir": "../photos_geheim"}).status_code == 400
    where = {"subdir": "dir1/library", "file": "x.jpg"}
    assert client.get("/thumb", params=where).status_code == 403
    assert client.post("/rotate", data=where).status_code == 403
    client.post("/apply", data={
        "subdir": "dir1/library", "selected_files": ["x.jpg"], "lat": "48",
    })
    assert fake_exiftool.writes == 0


def test_rotate_journals_and_refuses_other_formats(client, fake_exiftool):
    where = {"subdir": f"dir1/{FOLDER}", "file": FILE, "direction": "ccw"}
    assert client.post("/rotate", data=where).json()["ok"] is True
    assert list(fake_exiftool.data.values()) == [{"IFD0:Orientation": 8}]
    assert "Links gedreht" in client.get("/history").text
    assert client.post("/rotate", data={**where, "file": "z.png"}).status_code == 400


def test_unknown_undo_is_reported(client):
    assert "nicht gefunden" in client.get(
        client.post("/history/99/undo").headers["location"]
    ).text


def test_scan_uses_its_own_exiftool_process():
    assert main.gap_scanner.exiftool is not main.exiftool


def test_health_answers_while_editor_waits(client, fake_exiftool, monkeypatch):
    waiting, release = threading.Event(), threading.Event()

    def slow(path):
        waiting.set()
        release.wait(10)
        return {}

    monkeypatch.setattr(fake_exiftool, "read_metadata_extended", slow)
    with client:
        monkeypatch.setattr(main.gap_index, "latest_job", lambda: {})
        page = threading.Thread(
            target=client.get, args=("/",), kwargs={"params": {"subdir": f"dir1/{FOLDER}"}}
        )
        page.start()
        assert waiting.wait(5)
        started = time.monotonic()
        assert client.get("/health").status_code == 200
        assert time.monotonic() - started < 2
        release.set()
        page.join()
