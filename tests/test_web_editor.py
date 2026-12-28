"""Editor routes: special characters, blocked folders, history, responsiveness."""
import html
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.core.change_log import ChangeLog
from src.core.gap_index import FileRow, GapIndex
from src.core.gap_scanner import GapScanner, row_from_meta
from src.core.photo_editor import PhotoEditor
from src.core.places import Places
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
    index = GapIndex(tmp_path / "index.sqlite")
    monkeypatch.setattr(main, "gap_index", index)
    monkeypatch.setattr(main, "change_log", log)
    monkeypatch.setattr(main, "editor", PhotoEditor(fake_exiftool, log))
    monkeypatch.setattr(main, "places", Places(tmp_path / "places.json"))
    monkeypatch.setattr(main, "_refresh_index", lambda paths: None)
    yield TestClient(main.app, follow_redirects=False)
    index.close()
    log.close()


def links(page):
    return [html.unescape(h) for h in re.findall(r'(?:href|src)="(/[^"]*)"', page.text)]


def body(**extra):
    return {"subdir": f"dir1/{FOLDER}", "files": [FILE], **extra}


def test_every_link_works_with_special_characters(client):
    page = client.get("/", params={"subdir": "dir1"})
    page = client.get(next(h for h in links(page) if "Rock" in h))
    assert "2 Fotos" in page.text
    image = html.unescape(re.search(r'data-src="([^"]*a%2Bb[^"]*)"', page.text).group(1))
    assert client.get(image).status_code == 200
    file_link = next(h for h in links(page) if "selected=a%2Bb" in h)
    assert f'data-selected="{html.escape(FILE)}"' in client.get(file_link).text
    assert "onclick" not in page.text


def row(relpath, has_date, has_gps, writable=1):
    return FileRow(relpath, "dir1", 1, 1, True, bool(has_date), bool(has_gps), True,
                   None, 1, None, None, None, bool(writable), "")


def test_folders_show_where_photos_need_work(client, tmp_path, monkeypatch):
    index = GapIndex(tmp_path / "gaps.sqlite")
    monkeypatch.setattr(main, "gap_index", index)
    base = main.BASE_PHOTOS_DIR
    (base / "dir1/Fertig").mkdir()
    (base / "dir1/Neu").mkdir()

    index.upsert_files([
        row(f"dir1/{FOLDER}/a.jpg", 0, 0), row(f"dir1/{FOLDER}/tief/b.jpg", 1, 0),
        row(f"dir1/{FOLDER}/nur-lesen/c.jpg", 0, 0, writable=0),
        row(f"dir1/{FOLDER}0/d.jpg", 0, 0), row("dir1/Fertig/e.jpg", 1, 1),
    ])
    index.rebuild_folders({})
    folders = client.get("/api/folders", params={"subdir": "dir1"}).json()["folders"]
    index.close()
    assert folders["dir1"] == {"date": 2, "gps": 3}
    assert folders[f"dir1/{FOLDER}"] == {"date": 1, "gps": 2}
    assert folders["dir1/Fertig"] == {"date": 0, "gps": 0}
    assert folders["dir1/Neu"] is None
    assert client.get("/api/folders", params={"subdir": "../x"}).status_code == 400


def test_sidebar_opens_the_path_to_the_current_folder(client):
    base = main.BASE_PHOTOS_DIR
    (base / "dir1" / FOLDER / "Tag 1").mkdir()
    (base / "dir1" / "Garten" / "Beet").mkdir(parents=True)
    (base / "dir1" / "library").mkdir()
    (base / "dir1" / "library" / ".immich").touch()
    paths = [node["path"] for node in main._folder_tree(f"dir1/{FOLDER}")]
    assert paths == ["dir1", "dir1/Garten", f"dir1/{FOLDER}", f"dir1/{FOLDER}/Tag 1"]
    page = client.get("/", params={"subdir": f"dir1/{FOLDER}"})
    assert page.text.count('class="current" aria-current="true"') == 1
    assert [n["path"] for n in main._folder_tree("dir1/Gar")][0:1] == ["dir1"]
    assert len(main._folder_tree("dir1/Gar")) == 3


def test_static_files_carry_their_version(client):
    for path in ("/", "/history"):
        assets = [h for h in links(client.get(path)) if h.startswith("/static/")]
        assert assets and all("?v=" in h for h in assets)
        assert all(client.get(h).status_code == 200 for h in assets)


def test_gaps_come_from_the_index_or_the_file(client, tmp_path, monkeypatch, fake_exiftool):
    index = GapIndex(tmp_path / "gaps.sqlite")
    monkeypatch.setattr(main, "gap_scanner", GapScanner(index, fake_exiftool, main.BASE_PHOTOS_DIR))
    folder = main.BASE_PHOTOS_DIR / "dir1" / FOLDER
    fake_exiftool.data[str(folder / FILE)] = {"ExifIFD:DateTimeOriginal": "2020:01:01 10:00:00"}
    request = {"subdir": f"dir1/{FOLDER}", "files": [FILE, "z.png", "weg.jpg"]}
    expected = [{"name": FILE, "date": False, "gps": True}, {"name": "z.png", "date": True, "gps": True}]
    # Auch ohne Schreibrecht und ohne vorherigen Scan
    monkeypatch.setattr(main, "is_writable_dir", lambda path: False)
    assert client.post("/api/gaps", json=request).json()["items"] == expected

    stat = (folder / "z.png").stat()
    meta = {"DateTimeOriginal": "2020:01:01 10:00:00", "GPSLatitude": 1.0, "GPSLongitude": 2.0}
    index.upsert_files([row_from_meta(f"dir1/{FOLDER}/z.png", stat.st_mtime, stat.st_size, True, meta)])
    expected[1].update(date=False, gps=False)
    assert client.post("/api/gaps", json=request).json()["items"] == expected
    # Von aussen geaendert: der Index gilt nicht mehr
    (folder / "z.png").write_bytes(b"neu")
    expected[1].update(date=True, gps=True)
    assert client.post("/api/gaps", json=request).json()["items"] == expected
    assert client.post("/api/gaps", json={"subdir": "../..", "files": ["x.jpg"]}).status_code == 400
    index.close()


def test_unscanned_files_are_read_only_once(client, tmp_path, monkeypatch, fake_exiftool):
    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(index, fake_exiftool, main.BASE_PHOTOS_DIR)
    monkeypatch.setattr(main, "gap_scanner", scanner)
    path = main.BASE_PHOTOS_DIR / "dir1" / FOLDER / FILE
    request = {"subdir": f"dir1/{FOLDER}", "files": [FILE]}
    calls = []
    read = fake_exiftool.read_metadata_batch
    monkeypatch.setattr(fake_exiftool, "read_metadata_batch", lambda *a: calls.append(a) or read(*a))
    for _ in range(2):
        assert client.post("/api/gaps", json=request).json()["items"][0]["date"] is True
    assert len(calls) == 1
    # Schreiben lässt mtime und Größe unverändert
    fake_exiftool.data[str(path)] = {"ExifIFD:DateTimeOriginal": "2020:01:01 10:00:00"}
    scanner.refresh(main.BASE_PHOTOS_DIR, [path], fake_exiftool)
    assert client.post("/api/gaps", json=request).json()["items"][0]["date"] is False
    index.close()


def test_large_folder_with_real_exiftool(client, tmp_path, monkeypatch, real_exiftool):
    folder = main.BASE_PHOTOS_DIR / "dir1" / "gross"
    folder.mkdir()
    dated = tmp_path / "dated.jpg"
    Image.new("RGB", (8, 8), "blue").save(dated)
    plain = dated.read_bytes()
    real_exiftool.write_metadata([str(dated)], date="2020:01:01 10:00:00")
    names = [f"{i:04}.jpg" for i in range(2000)]
    for i, name in enumerate(names):
        (folder / name).write_bytes(dated.read_bytes() if i % 2 else plain)
    (folder / names[0]).write_bytes(b"kaputt")
    index = GapIndex(tmp_path / "gaps.sqlite")
    monkeypatch.setattr(main, "exiftool", real_exiftool)
    monkeypatch.setattr(main, "gap_scanner", GapScanner(index, real_exiftool, main.BASE_PHOTOS_DIR))
    assert "2000 Fotos" in client.get("/", params={"subdir": "dir1/gross"}).text
    found = []
    for start in range(0, len(names), 50):
        answer = client.post("/api/gaps", json={"subdir": "dir1/gross", "files": names[start:start + 50]})
        assert answer.status_code == 200
        found += answer.json()["items"]
    assert [row["name"] for row in found] == names
    assert sum(row["date"] for row in found) == 1000
    index.close()


def test_preview_writes_nothing_then_apply_and_undo(client, fake_exiftool):
    change = body(date_mode="set", date="2024:08:15 12:30:00", lat=48.401, lon=16.168)
    (item,) = client.post("/api/preview", json=change).json()["items"]
    assert item["name"] == FILE and item["changed"]
    assert (item["old_date"], item["new_date"]) == (None, "2024-08-15T12:30:00")
    assert item["new_gps"] == [48.401, 16.168]
    assert fake_exiftool.writes == 0

    result = client.post("/api/apply", json=change).json()
    assert (result["changed"], result["error"]) == (1, None)
    (stored,) = fake_exiftool.data.values()
    assert stored["GPS:GPSLatitude"] == 48.401
    assert "Datum gesetzt + GPS gesetzt" in client.get("/history").text
    detail = client.get("/history", params={"batch": result["batch"]}).text
    assert "2024:08:15 12:30:00" in detail

    undone = client.post(f"/api/undo/{result['batch']}").json()
    assert undone == {"restored": 1, "skipped": [], "next": None}
    assert stored == {}


@pytest.mark.parametrize("extra", [
    {"lat": 91, "lon": 16}, {"lat": 48}, {},
    {"date_mode": "set", "date": "2024:13:01 00:00:00"},
    {"date_mode": "set", "date": "2024:08:15 12:30:00\n-o\n/tmp/x"},
    {"date_mode": "shift"},
    {"files": ["fehlt.jpg"], "lat": 48, "lon": 16},
    {"files": [], "lat": 48, "lon": 16},
])
def test_apply_rejects_bad_input(client, fake_exiftool, extra):
    assert client.post("/api/apply", json=body(**extra)).status_code in (400, 422)
    assert fake_exiftool.writes == 0


def test_thumb_sizes_and_revalidation(client):
    params = {"subdir": f"dir1/{FOLDER}", "file": FILE, "size": 240}
    first = client.get("/thumb", params=params)
    assert first.status_code == 200
    again = client.get("/thumb", params=params, headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b""
    assert client.get("/thumb", params={**params, "size": 9999}).status_code == 400


def test_places_survive_and_replace(client, tmp_path):
    client.post("/api/places", json={"name": "Zuhause", "lat": 1, "lon": 2})
    client.post("/api/places", json={"name": "Alm", "lat": 3, "lon": 4})
    client.post("/api/places", json={"name": "Zuhause", "lat": 5, "lon": 6})
    assert Places(tmp_path / "places.json").all() == [
        {"name": "Alm", "lat": 3, "lon": 4}, {"name": "Zuhause", "lat": 5, "lon": 6},
    ]
    assert client.delete("/api/places", params={"name": "Alm"}).json() == [
        {"name": "Zuhause", "lat": 5, "lon": 6},
    ]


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
    assert client.post("/rotate", json=where).status_code == 403
    change = {"subdir": "dir1/library", "files": ["x.jpg"], "lat": 48, "lon": 16}
    assert client.post("/api/apply", json=change).status_code == 403
    assert client.get("/api/meta", params=where).status_code == 403
    assert fake_exiftool.writes == 0


def test_blocked_photo_root_shows_nothing(client):
    base = main.BASE_PHOTOS_DIR
    (base / ".immich").touch()
    Image.new("RGB", (8, 8)).save(base / "geheim.jpg")
    page = client.get("/", params={"selected": "geheim.jpg"})
    assert page.status_code == 200 and "gesperrt" in page.text
    assert 'class="file ' not in page.text
    assert not [h for h in links(page) if "subdir=dir1" in h or "geheim" in h]


def test_rotate_journals_and_refuses_other_formats(client, fake_exiftool):
    where = {"subdir": f"dir1/{FOLDER}", "file": FILE, "direction": "ccw"}
    assert client.post("/rotate", json=where).json()["ok"] is True
    assert list(fake_exiftool.data.values()) == [{"IFD0:Orientation": 8}]
    assert "Links gedreht" in client.get("/history").text
    assert client.post("/rotate", json={**where, "file": "z.png"}).status_code == 400


def test_history_shows_readable_values(client, monkeypatch):
    entry = {
        "before": {"IFD0:Orientation": 1},
        "after": {"GPS:GPSLatitude": 48.2, "GPS:GPSLatitudeRef": "N", "XMP-exif:GPSLatitude": 48.2,
                  "IFD0:Orientation": 6},
    }
    rows = [(r["label"], r["before"], r["after"]) for r in main._change_rows(entry)]
    assert rows == [("Breite", "—", "48.2 N"), ("Drehung", "keine", "90° rechts"),
                    ("Breite (XMP)", "—", "48.2")]
    # Auch ohne neue Werte, etwa nach einem Abbruch.
    assert main._change_rows({"before": {}, "after": None}) == []

    # Lange Änderungen zeigen einen Teil, Rückgängig gilt für alle.
    monkeypatch.setattr(main, "HISTORY_DETAIL_SIZE", 2)
    batch = main.change_log.begin("Datum gesetzt", "dir1", [], {f"dir1/{i}.jpg": {} for i in range(3)})
    page = client.get("/history", params={"batch": batch}).text
    assert "1.jpg" in page and "2.jpg" not in page and "ersten 2 von 3 Fotos" in page
    assert 'data-files="3"' in page
    assert len(main.change_log.get_batch(batch)["entries"]) == 3
    assert client.get("/history", params={"batch": 999}).status_code == 200


def test_unknown_undo_is_reported(client):
    assert client.post("/api/undo/99").status_code == 404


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
            target=client.get, args=("/api/meta",), kwargs={"params": {"subdir": f"dir1/{FOLDER}", "file": FILE}}
        )
        page.start()
        assert waiting.wait(5)
        started = time.monotonic()
        assert client.get("/health").status_code == 200
        assert time.monotonic() - started < 2
        release.set()
        page.join()


def test_import_page_leads_to_preselected_editor(client, tmp_path, monkeypatch, fake_exiftool):
    from src.core.gap_index import GapIndex
    from tests.fake_immich import FakeImmich

    from src.core.immich import Immich
    from src.core.photo_import import ImportStore, PhotoImport

    assert client.get("/import").status_code == 404
    assert "/import" not in client.get("/").text
    job = PhotoImport(
        ImportStore(tmp_path / "import.sqlite"),
        Immich("http://immich", "key", transport=FakeImmich().transport),
        fake_exiftool, main.BASE_PHOTOS_DIR, "dir1",
    )
    monkeypatch.setattr(main, "photo_import", job)
    monkeypatch.setattr(main, "gap_index", GapIndex(tmp_path / "gaps.sqlite"))
    monkeypatch.setattr(main, "immich", job.immich)
    assert client.get("/api/immich").json() == {"configured": True, "error": None}
    assert client.post("/api/import", json={}).status_code == 200
    deadline = time.time() + 5
    while client.get("/api/import").json()["running"]:
        assert time.time() < deadline
        time.sleep(0.01)
    page = client.get("/import")
    assert "<b>2</b> neu für Immich" in page.text and 'data-undated="2"' in page.text
    editor = client.get(next(h for h in links(page) if "gap=date" in h)).text
    assert editor.count(" checked") == 2 and 'data-gap="date"' in editor
    assert client.get("/api/summary").json()["import_open"] == 2

    # Nachträglich geändert und ohne Datum: braucht beide Haken.
    for rel in job.store.all():
        job.store.set_state(rel, "changed", "id")
    page = client.get("/import").text
    assert 'data-changed="2" data-changed-undated="2"' in page
    assert 'id="include-undated"' in page and "davon 2 ohne Datum" in page
    job.close()


def test_writes_are_reported_to_immich(client, monkeypatch):
    from src.core.immich import Immich

    calls = []

    class Library:
        def __init__(self, name):
            self.name = name

        def submit(self, relpaths):
            calls.append((self.name, relpaths))

    monkeypatch.setattr(main, "library", Library("library"))
    monkeypatch.setattr(main, "faces", Library("faces"))
    monkeypatch.setattr(main, "immich", Immich("http://immich", "key", {"dir1": "/mnt"}))
    batch = client.post("/api/apply", json=body(lat=1, lon=2)).json()["batch"]
    client.post(f"/api/undo/{batch}")
    rel = f"dir1/{FOLDER}/{FILE}"
    assert calls == [("library", [rel]), ("library", [rel])]

    # Gedrehte Fotos brauchen auch neue Gesichter, ebenso nach dem Zurücksetzen.
    calls.clear()
    result = client.post("/rotate", json={"subdir": f"dir1/{FOLDER}", "file": FILE}).json()
    assert result["immich"] is True
    client.post(f"/api/undo/{result['batch']}")
    assert calls == [("faces", [rel]), ("faces", [rel])]


@pytest.mark.parametrize("path", ["/", "/?subdir=dir1", "/history"])
def test_browser_tab_names_the_tool(client, path):
    page = client.get(path)
    assert "<title>ExifTool – " in page.text
    for link in re.findall(r'<link rel="(?:icon|apple-touch-icon|manifest)" href="([^"]+)"', page.text):
        assert client.get(link).status_code == 200


def test_overview_counts_open_work(client):
    assert "Noch kein Scan" in client.get("/").text
    main.gap_index.upsert_files([
        row("dir1/a.jpg", 0, 0), row("dir1/b.jpg", 1, 0), row("dir1/c.jpg", 0, 0, writable=0),
    ])
    client.post("/api/apply", json=body(lat=1, lon=2))
    page = client.get("/")
    numbers = re.findall(r"<b>([^<]+)</b>", page.text)
    assert numbers[:2] == ["1", "2"]
    assert "/history?batch=1" in page.text
    for link in links(page):
        if not link.startswith("/gaps"):  # eigener Index, siehe test_gaps_api
            assert client.get(link).status_code == 200, link


def test_next_folder_follows_the_tree_and_starts_over(client):
    base = main.BASE_PHOTOS_DIR
    for name in ("A", "B & C", "Ort"):
        (base / "dir1" / name).mkdir()
    main.gap_index.upsert_files([
        row("dir1/A/x.jpg", 0, 1), row("dir1/B & C/x.jpg", 0, 0), row("dir1/Ort/x.jpg", 1, 0),
        row("dir1/weg/x.jpg", 0, 0), row("dir1/nur-lesen/x.jpg", 0, 0, writable=0),
    ])

    def after(subdir, gap=""):
        return client.get("/api/folders/next", params={"subdir": subdir, "gap": gap}).json()["folder"]

    assert after("") == "dir1/A"
    assert after("dir1/A") == "dir1/B & C"
    assert after("dir1/B & C", "date") == "dir1/A"
    assert after("dir1/B & C", "gps") == "dir1/Ort"


def test_navigation_shows_running_jobs(client, monkeypatch):
    class Job:
        def __init__(self, running):
            self.running = running

        def is_running(self):
            return self.running

        def status(self):
            return {"done": 5, "total": 40, "eta_seconds": 60, "folder": "geheim"}

    monkeypatch.setattr(main, "gap_scanner", Job(False))
    monkeypatch.setattr(main, "orientation", Job(True))
    assert client.get("/api/jobs").json() == {"rotation": {"done": 5, "total": 40, "eta_seconds": 60}}
