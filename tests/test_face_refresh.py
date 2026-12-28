"""Faces of turned photos: order of the jobs, restart and catching up."""
import pytest
from fastapi.testclient import TestClient

from src.core import face_refresh
from src.core.change_log import ChangeLog
from src.core.face_refresh import FaceRefresher
from src.core.immich import Immich, ImmichError
from src.web import main
from tests.fake_immich import FakeImmich

A, B = "dir2/Prag #1/a+b.jpg", "dir2/b.jpg"


@pytest.fixture
def server():
    server = FakeImmich()
    server.library = {"/mnt/photo/Fotos/Prag #1/a+b.jpg": "id-a", "/mnt/photo/Fotos/b.jpg": "id-b"}
    return server


@pytest.fixture
def immich(server):
    client = Immich("http://immich", "key", {"dir2": "/mnt/photo/Fotos"}, server.transport)
    yield client
    client.close()


@pytest.fixture
def faces(tmp_path, immich):
    faces = FaceRefresher(tmp_path / "faces.sqlite", immich)
    yield faces
    faces.close()


def names(server):
    return [name for name, _ in server.jobs]


def test_faces_wait_for_the_new_preview(server, faces):
    assert faces.submit([A, "dir1/fremd.jpg", "dir2/fehlt.jpg"]) == 2
    assert faces.step() and faces.step()
    assert server.jobs == [("refresh-metadata", ["id-a"]), ("regenerate-thumbnail", ["id-a"])]
    server.previews["id-a"] = "neu"
    assert not faces.step()
    assert server.jobs[2:] == [("refresh-faces", ["id-a"])]
    assert faces.status() == {"waiting": 0, "done": 1, "missing": 1, "error": None}


def test_waiting_photos_survive_a_restart(server, faces, immich, tmp_path):
    faces.submit([A])
    faces.step()
    again = FaceRefresher(tmp_path / "faces.sqlite", immich)
    server.previews["id-a"] = "neu"
    assert not again.step()
    assert names(server)[-1] == "refresh-faces"
    again.close()


def test_photo_turned_again_starts_over(server, faces):
    faces.submit([A])
    faces.step()
    server.previews["id-a"] = "neu"
    faces.submit([A])
    assert faces.step()
    assert "refresh-faces" not in names(server)
    server.previews["id-a"] = "noch neuer"
    assert not faces.step()


def test_unchanged_preview_does_not_wait_forever(server, faces, monkeypatch):
    faces.submit([A])
    faces.step()
    monkeypatch.setattr(face_refresh, "PATIENCE", -1)
    assert not faces.step()
    assert names(server)[-1] == "refresh-faces"


def test_long_lists_go_out_in_portions(server, faces, monkeypatch):
    monkeypatch.setattr(face_refresh, "WINDOW", 1)
    faces.submit([A])
    faces.submit([B])
    faces.step()
    faces.step()
    assert server.jobs == [("refresh-metadata", ["id-a"]), ("regenerate-thumbnail", ["id-a"])]
    server.previews["id-a"] = "neu"
    faces.step()
    assert ("regenerate-thumbnail", ["id-b"]) in server.jobs


def test_unreachable_immich_loses_nothing(server, faces):
    faces.submit([A])
    server.down = True
    with pytest.raises(ImmichError):
        faces.step()
    server.down = False
    faces.step()
    server.previews["id-a"] = "neu"
    assert not faces.step() and faces.status()["done"] == 1


def test_earlier_turns_can_be_reported(server, faces, immich, tmp_path, monkeypatch):
    log = ChangeLog(tmp_path / "changes.sqlite")
    for rel, tags in ((A, ["Orientation"]), (B, ["GPSLatitude"]), ("dir1/fremd.jpg", ["Orientation"])):
        log.finish(log.begin("x", "", tags, {rel: {}}), {rel: {}})
    undone = log.begin("x", "", ["Orientation"], {B: {}})
    log.finish(undone, {B: {}})
    log.mark_undone(log.get_batch(undone)["entries"][0]["id"])
    monkeypatch.setattr(main, "change_log", log)
    client = TestClient(main.app)

    monkeypatch.setattr(main, "faces", None)
    assert client.get("/api/immich/faces").status_code == 404
    monkeypatch.setattr(main, "faces", faces)
    assert client.get("/api/immich/faces").json()["todo"] == 1
    state = client.post("/api/immich/faces").json()
    assert (state["waiting"], state["todo"]) == (1, 0)
    assert faces._rows("", -1)[0]["relpath"] == A
    log.close()
