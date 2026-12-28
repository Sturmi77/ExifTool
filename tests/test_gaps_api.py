"""API tests for /gaps scan endpoints."""
from fastapi.testclient import TestClient
from PIL import Image

from src.core.change_log import ChangeLog
from src.core.gap_index import GapIndex
from src.core.gap_scanner import GapScanner, row_from_meta
from src.web import main


class FakeExif:
    def read_metadata_batch(self, paths, tags=None):
        return [{"SourceFile": p} for p in paths]


def test_gaps_scan_and_status(tmp_path, monkeypatch):
    photos = tmp_path / "photos"
    jpg = photos / "dir1" / "a.jpg"
    jpg.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8), color="blue").save(jpg, "JPEG")

    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(index, FakeExif(), photos, writable_fn=lambda p: True)
    monkeypatch.setattr(main, "gap_scanner", scanner)
    monkeypatch.setattr(main, "gap_index", index)

    with TestClient(main.app) as client:
        started = client.post("/gaps/scan")
        assert started.status_code == 200
        job_id = started.json()["job_id"]
        assert scanner._thread is not None
        scanner._thread.join(timeout=5)
        status = client.get("/gaps/status")
        assert status.status_code == 200
        body = status.json()
        assert body["id"] == job_id
        assert body["status"] == "done"
        assert body["total"] == 1
        folders = client.get("/gaps/folders").json()["folders"]
        assert any(f["relpath"] == "dir1" and f["photo_count"] == 1 for f in folders)

    index.close()


def _seeded_scanner(tmp_path, monkeypatch):
    from src.core.gap_index import FileRow, root_of, utc_now

    def row(relpath, **kwargs):
        has_gps = kwargs.get("has_gps", 0)
        has_date = kwargs.get("has_date", 1)
        return FileRow(
            relpath=relpath,
            root=root_of(relpath),
            mtime=1.0,
            size=10,
            has_exif=bool(kwargs.get("has_exif", 1)),
            has_date=bool(has_date),
            has_gps=bool(has_gps),
            has_make=bool(kwargs.get("has_make", 1)),
            datetime="2024:01:01 00:00:00" if has_date else None,
            file_mtime=1.0,
            lat=48.4 if has_gps else None,
            lon=16.2 if has_gps else None,
            mime="image/jpeg",
            writable=kwargs.get("writable", True),
            scanned_at=utc_now(),
        )

    index = GapIndex(tmp_path / "gaps.sqlite")
    index.upsert_files([
        row("dir1/a.jpg", has_gps=0),
        row("dir1/sub/b.jpg", has_gps=0, has_date=0, writable=False),
        row("dir2/c.jpg", has_gps=1),
    ])
    index.rebuild_folders({"": True, "dir1": True, "dir1/sub": False, "dir2": True})
    scanner = GapScanner(index, FakeExif(), tmp_path, writable_fn=lambda p: True)
    monkeypatch.setattr(main, "gap_scanner", scanner)
    monkeypatch.setattr(main, "gap_index", index)
    monkeypatch.setattr(main, "change_log", ChangeLog(tmp_path / "changes.sqlite"))
    return index


def test_gaps_html_nav_and_filters(tmp_path, monkeypatch):
    index = _seeded_scanner(tmp_path, monkeypatch)
    with TestClient(main.app) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert 'href="/gaps"' in home.text
        assert "Lückenfinder" in home.text

        # Ohne Angaben zeigt die Seite die Ordner mit Fotos ohne Datum.
        start = client.get("/gaps").text
        assert 'href="/?subdir=dir1%2Fsub&amp;gap=date"' in start
        assert "1 von 1" in start and "Ansehen" in start
        assert "ohne Ort" in start and "a.jpg" not in start

        page = client.get("/gaps", params={"view": "files"})
        assert page.status_code == 200
        assert "<title>ExifTool – Lückenfinder" in page.text
        assert "dir1/a.jpg" in page.text
        assert "Im Editor" in page.text
        assert 'href="/?subdir=dir1&amp;selected=a.jpg"' in page.text or \
            'href="/?subdir=dir1&selected=a.jpg"' in page.text

        filtered = client.get("/gaps/files", params={"missing_gps": "1", "missing_date": "1"})
        assert filtered.status_code == 200
        body = filtered.json()
        assert body["total"] == 1
        assert body["files"][0]["relpath"] == "dir1/sub/b.jpg"
        assert body["files"][0]["editor_subdir"] == "dir1/sub"
        assert body["files"][0]["editor_name"] == "b.jpg"

        paged = client.get("/gaps/files", params={"per_page": 1, "page": 2})
        assert paged.json()["total"] == 3
        assert len(paged.json()["files"]) == 1

        csv_resp = client.get("/gaps/export.csv", params={"missing_gps": "1"})
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers["content-type"]
        text = csv_resp.text
        assert "writable" in text.splitlines()[0]
        assert "dir1/a.jpg" in text
        assert "dir1/sub/b.jpg" in text
        assert "dir2/c.jpg" not in text

        html_filtered = client.get("/gaps", params={"writable": "ro", "view": "files"})
        assert "dir1/sub/b.jpg" in html_filtered.text
        assert "dir2/c.jpg" not in html_filtered.text
        assert "nur lesen" in html_filtered.text
        assert 'class="gap-select"' not in html_filtered.text

        assert 'class="gap-select"' in page.text
        assert "Auswahl im Editor öffnen" in page.text

        # Zählt je Ordner nur die Fotos direkt darin, größte Lücke zuerst.
        gps = client.get("/gaps", params={"missing_gps": "1", "prefix": "dir1"}).text
        assert gps.count("1 von 1") == 2
        assert 'data-scan="dir1"' in gps
        many = client.get("/gaps", params={"missing_gps": "1", "min_count": "2"}).text
        assert "Kein Ordner passt" in many
        assert client.get("/gaps", params={"page": "99", "missing_gps": "1"}).status_code == 200

        status = client.get("/gaps/status")
        assert status.status_code == 200
        assert "running" in status.json()
        assert "eta_seconds" in status.json()

    index.close()


def test_photo_in_the_root_and_page_past_the_end(tmp_path, monkeypatch):
    index = _seeded_scanner(tmp_path, monkeypatch)
    index.upsert_files([row_from_meta("oben.jpg", 1.0, 1, True, {})])
    with TestClient(main.app) as client:
        assert "Hauptordner" in client.get("/gaps").text
        page = client.get("/gaps", params={"view": "files", "page": "99"}).text
        assert "oben.jpg" in page and "dir1/a.jpg" in page
    index.close()


def test_scan_rejects_folders_it_must_not_touch(tmp_path, monkeypatch):
    photos = tmp_path / "photos"
    (photos / "dir1" / "library").mkdir(parents=True)
    (photos / "dir1" / "library" / ".immich").touch()
    index = GapIndex(tmp_path / "gaps.sqlite")
    monkeypatch.setattr(main, "gap_scanner", GapScanner(index, FakeExif(), photos))
    with TestClient(main.app) as client:
        for folder, status in (("..", 400), ("dir1/weg", 400), ("dir1/library", 403)):
            answer = client.post("/gaps/scan", json={"folder": folder})
            assert answer.status_code == status and answer.json()["error"]
        assert index.latest_job() is None
        assert client.post("/gaps/scan", json={"folder": "dir1", "full": True}).status_code == 200
        main.gap_scanner._thread.join(timeout=5)
        job = client.get("/gaps/status").json()
        assert (job["folder"], job["full"], job["status"]) == ("dir1", 1, "done")
    index.close()


def test_editor_read_only_disables_writes(tmp_path, monkeypatch):
    photos = tmp_path / "photos"
    jpg = photos / "dir1" / "a.jpg"
    jpg.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8), color="blue").save(jpg, "JPEG")
    monkeypatch.setattr(main, "BASE_PHOTOS_DIR", photos)
    monkeypatch.setattr(main, "is_writable_dir", lambda p: False)

    with TestClient(main.app) as client:
        page = client.get("/", params={"subdir": "dir1", "selected": "a.jpg"})
        assert page.status_code == 200
        assert "nur lesen" in page.text
        assert "Schreiben deaktiviert" in page.text
        rotate = client.post(
            "/rotate",
            json={"subdir": "dir1", "file": "a.jpg", "direction": "cw"},
        )
        assert rotate.status_code == 403


def test_editor_prechecks_writable_selection(tmp_path, monkeypatch):
    photos = tmp_path / "photos"
    jpg = photos / "dir1" / "a.jpg"
    jpg.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8), color="blue").save(jpg, "JPEG")
    other = photos / "dir1" / "b.jpg"
    Image.new("RGB", (8, 8), color="green").save(other, "JPEG")
    monkeypatch.setattr(main, "BASE_PHOTOS_DIR", photos)

    with TestClient(main.app) as client:
        page = client.get(
            "/",
            params=[("subdir", "dir1"), ("selected", "a.jpg"), ("checked", "a.jpg"), ("checked", "b.jpg")],
        )
        assert page.status_code == 200
        assert page.text.count(" checked") == 2
        assert 'data-name="a.jpg"' in page.text
        assert 'data-selected="a.jpg"' in page.text


def test_gaps_scan_conflict_when_running(tmp_path, monkeypatch):
    index = GapIndex(tmp_path / "gaps.sqlite")
    scanner = GapScanner(index, FakeExif(), tmp_path, writable_fn=lambda p: True)
    monkeypatch.setattr(scanner, "is_running", lambda: True)
    monkeypatch.setattr(main, "gap_scanner", scanner)

    with TestClient(main.app) as client:
        response = client.post("/gaps/scan")
        assert response.status_code == 409
        assert response.json()["running"] is True

    index.close()
