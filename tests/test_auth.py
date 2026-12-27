"""Login, CSRF check and dashboard token."""
import time

import pytest
from fastapi.testclient import TestClient

from src.core.change_log import ChangeLog
from src.core.gap_index import GapIndex
from src.core.photo_editor import PhotoEditor
from src.web import main
from src.web.auth import COOKIE, MAX_ATTEMPTS, Login, hash_password, safe_target

HTML = {"accept": "text/html"}
HASH = hash_password("richtig-lang")


@pytest.fixture
def login(monkeypatch, tmp_path):
    login = Login(HASH, "geheim-token")
    monkeypatch.setattr(main, "login", login)
    monkeypatch.setattr(main, "gap_index", GapIndex(tmp_path / "g.sqlite"))
    monkeypatch.setattr(main, "change_log", ChangeLog(tmp_path / "c.sqlite"))
    monkeypatch.setattr(main, "editor", PhotoEditor(None, main.change_log))
    return login


@pytest.fixture
def client(login):
    return TestClient(main.app, follow_redirects=False)


def test_everything_is_protected(client):
    page = client.get("/?subdir=dir1", headers=HTML)
    assert page.status_code == 303
    assert page.headers["location"] == "/login?next=%2F%3Fsubdir%3Ddir1"
    for path in ("/thumb?subdir=&file=a.jpg", "/api/summary", "/openapi.json", "/gaps/export.csv"):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/undo/1").status_code == 401
    assert client.get("/health").status_code == 200
    assert client.get("/static/main.css").status_code == 200


def test_login_and_logout(client):
    assert client.post("/login", data={"password": "falsch"}).status_code == 401
    done = client.post("/login", data={"password": "richtig-lang", "next": "/history"})
    assert (done.status_code, done.headers["location"]) == (303, "/history")
    cookie = done.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    page = client.get("/history", headers=HTML)
    assert page.status_code == 200 and "Abmelden" in page.text
    client.post("/logout")
    assert client.get("/history", headers=HTML).status_code == 303


def test_cookie_is_secure_behind_https_proxy(client):
    done = client.post("/login", data={"password": "richtig-lang"},
                       headers={"x-forwarded-proto": "https"})
    assert "secure" in done.headers["set-cookie"].lower()


def test_forged_expired_and_old_sessions(client, login, monkeypatch):
    session = login.new_session()
    assert login.valid_session(session)
    assert not Login(hash_password("anderes-passwort")).valid_session(session)
    expires, signature = session.split(".")
    for bad in (None, "", ".", "x.y", f"{int(expires) + 1}.{signature}", "9999999999.ü"):
        assert not login.valid_session(bad)
    monkeypatch.setattr(time, "time", lambda: int(expires) + 1)
    assert not login.valid_session(session)
    client.cookies.set(COOKIE, "x.y")
    assert client.get("/api/summary").status_code == 401


def test_too_many_attempts(client):
    for _ in range(MAX_ATTEMPTS):
        assert client.post("/login", data={"password": "x"}).status_code == 401
    assert client.post("/login", data={"password": "richtig-lang"}).status_code == 429


@pytest.mark.parametrize("target", [
    "https://boese.example", "//boese.example", "/\\boese.example", "javascript:x", "", "/a\nb",
])
def test_login_never_leaves_the_site(target):
    assert safe_target(target) == "/"


def test_token_only_opens_summary(client):
    token = {"authorization": "Bearer geheim-token"}
    assert set(client.get("/api/summary", headers=token).json()) >= {
        "photos", "missing_date", "missing_gps", "last_scan",
    }
    assert client.get("/api/places", headers=token).status_code == 401
    assert client.get("/api/summary", headers={"authorization": "Bearer x"}).status_code == 401


def test_foreign_site_cannot_change_anything(login, monkeypatch):
    monkeypatch.setattr(main, "login", Login())
    client = TestClient(main.app)
    foreign = {"origin": "https://andere.zellergasse.example"}
    assert client.post("/api/undo/999", headers=foreign).status_code == 403
    assert client.post("/api/undo/999", headers={"origin": "null"}).status_code == 403
    assert client.post("/api/undo/999", headers={"origin": "http://testserver"}).status_code == 404
    assert client.get("/history", headers=foreign).status_code == 200


def test_broken_hash_stops_the_start():
    for bad in ("klartext", "scrypt:zz:zz", "scrypt::"):
        with pytest.raises(RuntimeError):
            Login(bad)
    assert not Login("").enabled
