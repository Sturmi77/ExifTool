"""Immich client, library refresh and hand-over of the import folder."""
import os
import time

import pytest
from tests.fake_immich import FakeImmich

from src.core.immich import Immich, ImmichDenied, ImmichError, LibraryRefresher, parse_path_map
from src.core.photo_import import MEDIA_EXTS, VIDEO_EXTS, ImportStore, PhotoImport
from src.core.utils import IMAGE_EXTS


@pytest.fixture
def server():
    return FakeImmich()


@pytest.fixture
def immich(server):
    client = Immich("http://immich:2283/", "key", {"dir2": "/mnt/photo/Fotos"}, server.transport)
    yield client
    client.close()


def wait_for(done):
    end = time.time() + 5
    while not done():
        assert time.time() < end, "Zeit abgelaufen"
        time.sleep(0.01)


def test_path_map():
    assert parse_path_map("dir2=/mnt/a/, dir2/x = /b ,quatsch,") == {"dir2": "/mnt/a", "dir2/x": "/b"}
    client = Immich("http://x", "key", {"dir2": "/a", "dir2/x": "/b"})
    assert client.library_path("dir2/c/1.jpg") == "/a/c/1.jpg"
    assert client.library_path("dir2/x/1.jpg") == "/b/1.jpg"
    assert client.library_path("dir22/1.jpg") is None


def test_permissions_and_errors(server, immich):
    assert immich.missing_permissions() == []
    server.permissions = ["asset.read"]
    assert immich.missing_permissions() == ["asset.upload", "job.create"]
    server.permissions = ["all"]
    assert immich.missing_permissions() == []
    with pytest.raises(ImmichDenied):
        Immich("http://immich", "falsch", transport=server.transport).missing_permissions()
    server.down = True
    with pytest.raises(ImmichError, match="nicht erreichbar"):
        immich.missing_permissions()


def test_refresh_only_touches_mapped_library_files(server, immich):
    server.library = {"/mnt/photo/Fotos/a.jpg": "id-a", "/mnt/photo/Fotos/b.jpg": "id-b"}
    refresher = LibraryRefresher(immich)
    refresher.submit(["dir1/a.jpg"])
    assert refresher.status()["pending"] == 0
    refresher.submit(["dir2/a.jpg", "dir2/fehlt.jpg"], thumbnails=True)
    wait_for(lambda: not refresher.status()["pending"])
    assert server.jobs == [("refresh-metadata", ["id-a"]), ("regenerate-thumbnail", ["id-a"])]
    assert refresher.status() == {"pending": 0, "updated": 1, "missing": 1, "error": None}

    server.down = True
    refresher.submit(["dir2/b.jpg"])
    wait_for(lambda: not refresher.status()["pending"])
    assert "nicht erreichbar" in refresher.status()["error"]


@pytest.fixture
def folder(tmp_path):
    path = tmp_path.resolve() / "photos" / "dir1"
    (path / "Prag #1").mkdir(parents=True)
    (path / "a.jpg").write_bytes(b"a")
    (path / "2016-07-17 17.48.28.jpg").write_bytes(b"b")
    (path / "Prag #1" / "übung.mp4").write_bytes(b"c")
    (path / "notiz.txt").write_bytes(b"d")
    return path


@pytest.fixture
def job(tmp_path, folder, immich, fake_exiftool):
    fake_exiftool.data[str(folder / "a.jpg")] = {
        "ExifIFD:DateTimeOriginal": "2024:08:15 12:30:00",
        "GPS:GPSLatitude": 48.0, "GPS:GPSLongitude": 16.0,
    }
    job = PhotoImport(ImportStore(tmp_path / "i.sqlite"), immich, fake_exiftool,
                      folder.parent, "dir1")
    yield job
    job.close()


def run(job, *args, **kwargs):
    assert job.start(*args, **kwargs)
    wait_for(lambda: not job.is_running())
    return job.status()


def states(job):
    return {rel.rsplit("/", 1)[-1]: row["state"] for rel, row in job.store.all().items()}


def test_check_finds_gaps_and_uploads_nothing(server, job):
    assert run(job, False)["phase"] == "done"
    assert server.uploads == []
    assert set(states(job).values()) == {"new"}
    by_name = {f["subdir"]: f for f in job.store.folders()}
    root, sub = by_name["dir1"], by_name["dir1/Prag #1"]
    assert (root["total"], root["no_date"], root["name_date"], root["no_gps"]) == (2, 1, 1, 1)
    assert (sub["total"], sub["no_date"], sub["no_gps"]) == (1, 0, 0)
    assert job.store.gap_names("dir1", "date") == {"2016-07-17 17.48.28.jpg"}
    assert job.store.ready() == {"ready": 2, "undated": 1, "changed": 0, "changed_undated": 0}


def test_every_counted_gap_can_be_edited():
    assert MEDIA_EXTS - VIDEO_EXTS == IMAGE_EXTS


def test_check_reads_only_the_current_portion(job, folder, monkeypatch):
    for i in range(120):
        (folder / f"{i}.mp4").write_bytes(str(i).encode())
    calls = []
    original = job.store.all
    monkeypatch.setattr(job.store, "all", lambda: calls.append(1) or original())
    assert run(job, False)["done"] == 123
    assert len(calls) == 1
    assert len(original()) == 123


def test_import_ignores_links_leaving_the_photo_folder(job, folder, server):
    (folder.parent.parent / "geheim.jpg").write_bytes(b"geheim")
    try:
        (folder / "link.jpg").symlink_to(folder.parent.parent / "geheim.jpg")
    except OSError:
        pytest.skip("Symlinks nicht erlaubt")
    run(job, True, include_undated=True)
    assert "link.jpg" not in {u["name"] for u in server.uploads}


def test_handover_leaves_undated_until_wanted(server, job, folder):
    os.utime(folder / "a.jpg", (1_700_000_000, 1_700_000_000))
    assert run(job, True)["sent"] == 2
    assert {u["name"] for u in server.uploads} == {"a.jpg", "übung.mp4"}
    assert next(u for u in server.uploads if u["name"] == "a.jpg")["created"] == "2023-11-14T22:13:20.000Z"
    assert job.store.open_count() == 1
    assert run(job, True, include_undated=True)["sent"] == 1
    assert len(server.uploads) == 3
    assert job.store.open_count() == 0
    assert all(path.exists() for path in folder.iterdir())


def test_file_changed_after_handover_is_not_duplicated(server, job, folder):
    run(job, True)
    (folder / "a.jpg").write_bytes(b"neu und laenger")
    job.store.forget(["dir1/a.jpg"])
    assert run(job, True)["sent"] == 0
    assert states(job)["a.jpg"] == "changed"
    assert run(job, True, include_changed=True)["sent"] == 1
    assert states(job)["a.jpg"] == "sent"


def test_known_and_trashed_files_are_recognised(server, job):
    run(job, True)
    for asset in server.assets.values():
        asset["trashed"] = True
    run(job, True)
    assert states(job)["a.jpg"] == "trashed"
    assert len(server.uploads) == 2


def test_failed_file_is_reported_and_retried(server, job):
    server.fail_names = {"a.jpg"}
    status = run(job, True)
    assert (status["sent"], status["failed"]) == (1, 1)
    assert "kaputt" in job.store.problems()[0]["error"]
    server.fail_names = set()
    assert run(job, True)["sent"] == 1
    assert job.store.problems() == []


def test_missing_mount_keeps_known_state(job, folder):
    run(job, True)
    before = states(job)
    folder.rename(folder.with_name("weg"))
    status = run(job, True)
    assert status["phase"] == "error" and "nicht gefunden" in status["error"]
    assert states(job) == before


def test_unreachable_immich_ends_with_error(server, job):
    server.down = True
    assert "nicht erreichbar" in run(job, True)["error"]


def test_real_exiftool_reads_import(tmp_path, immich, real_exiftool):
    from PIL import Image
    base = tmp_path.resolve()
    (base / "dir1").mkdir()
    for name in ("mit.jpg", "ohne.jpg"):
        Image.new("RGB", (8, 8)).save(base / "dir1" / name)
    real_exiftool.write_metadata([str(base / "dir1/mit.jpg")], date="2024:08:15 12:30:00",
                                 lat="48.4", lon="16.1")
    job = PhotoImport(ImportStore(tmp_path / "i.sqlite"), immich, real_exiftool, base, "dir1")
    run(job, False)
    assert job.store.gap_names("dir1", "date") == {"ohne.jpg"}
    assert job.store.gap_names("dir1", "gps") == {"ohne.jpg"}
    job.close()
