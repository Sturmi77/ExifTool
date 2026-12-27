"""Optional password login with a signed cookie.

Create the value for AUTH_PASSWORD_HASH with: python -m src.web.auth
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

logger = logging.getLogger(__name__)

COOKIE = "exiftool_session"
MAX_AGE = 30 * 24 * 3600
MAX_ATTEMPTS = 5
ATTEMPT_WINDOW = 15 * 60
OPEN_PATHS = {"/login", "/health"}


def _scrypt(password: str, salt: str) -> str:
    return hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1
    ).hex()


def hash_password(password: str) -> str:
    # Ohne $, damit Compose den Wert nicht als Variable liest.
    salt = secrets.token_hex(16)
    return f"scrypt:{salt}:{_scrypt(password, salt)}"


class Login:
    def __init__(self, password_hash: str = "", api_token: str = ""):
        self.password_hash = password_hash.strip()
        self.api_token = api_token.strip()
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        if self.password_hash:
            parts = self.password_hash.split(":")
            try:
                valid = parts[0] == "scrypt" and len(parts) == 3 and bool(
                    bytes.fromhex(parts[1]) and bytes.fromhex(parts[2])
                )
            except ValueError:
                valid = False
            if not valid:
                # Lieber nicht starten als ungeschützt laufen.
                raise RuntimeError(
                    "AUTH_PASSWORD_HASH ist ungültig. Neu erzeugen: python -m src.web.auth"
                )

    @classmethod
    def from_env(cls) -> "Login":
        return cls(os.environ.get("AUTH_PASSWORD_HASH", ""), os.environ.get("API_TOKEN", ""))

    @property
    def enabled(self) -> bool:
        return bool(self.password_hash)

    def _sign(self, expires: str) -> str:
        # Der Schlüssel hängt am Passwort: Ein neues beendet alle Sitzungen.
        return hmac.new(self.password_hash.encode(), expires.encode(), "sha256").hexdigest()

    def new_session(self) -> str:
        expires = str(int(time.time()) + MAX_AGE)
        return f"{expires}.{self._sign(expires)}"

    def valid_session(self, cookie: str | None) -> bool:
        expires, _, signature = (cookie or "").partition(".")
        return (
            hmac.compare_digest(signature.encode(), self._sign(expires).encode())
            and int(expires) > time.time()
        )

    def valid_token(self, request: Request) -> bool:
        given = request.headers.get("authorization", "")
        return bool(self.api_token) and hmac.compare_digest(
            given.encode(), f"Bearer {self.api_token}".encode()
        )

    def check_password(self, password: str, client: str) -> bool | None:
        """True or False; None if there were too many wrong attempts."""
        # Unter Sperre: begrenzt auch den Speicherbedarf von scrypt.
        with self._lock:
            now = time.time()
            self._attempts = {
                key: recent for key, times in self._attempts.items()
                if (recent := [t for t in times if now - t < ATTEMPT_WINDOW])
            }
            if len(self._attempts.get(client, [])) >= MAX_ATTEMPTS:
                return None
            _, salt, expected = self.password_hash.split(":")
            if hmac.compare_digest(_scrypt(password, salt), expected):
                self._attempts.pop(client, None)
                return True
            self._attempts.setdefault(client, []).append(now)
            return False


def safe_target(target: str) -> str:
    """Only paths on this site, so /login cannot redirect elsewhere."""
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or not target.startswith("/"):
        return "/"
    if target.startswith("//") or "\\" in target or any(ord(c) < 32 for c in target):
        return "/"
    return target


def _foreign_origin(request: Request) -> bool:
    """True if another website triggers a change (CSRF)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return False
    origin = request.headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != request.headers.get("host")


def install_login(app: FastAPI, templates: Jinja2Templates, get_login) -> None:
    @app.middleware("http")
    async def guard(request: Request, call_next):
        login: Login = get_login()
        path = request.url.path
        if _foreign_origin(request):
            return JSONResponse({"error": "Anfrage von fremder Seite abgelehnt."}, 403)
        if (
            not login.enabled
            or path in OPEN_PATHS
            or path.startswith("/static/")
            or login.valid_session(request.cookies.get(COOKIE))
            or (path == "/api/summary" and login.valid_token(request))
        ):
            return await call_next(request)
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            target = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?{urlencode({'next': target})}", 303)
        return JSONResponse({"error": "Bitte neu anmelden."}, 401)

    def page(request: Request, target: str, error: str = "", status: int = 200):
        return templates.TemplateResponse(
            request=request, name="login.html",
            context={"next": safe_target(target), "error": error}, status_code=status,
        )

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    def login_page(request: Request, next: str = "/"):
        if not get_login().enabled:
            return RedirectResponse("/", 303)
        return page(request, next)

    @app.post("/login", include_in_schema=False)
    def do_login(request: Request, password: str = Form(""), next: str = Form("/")):
        login: Login = get_login()
        if not login.enabled:
            return RedirectResponse("/", 303)
        client = request.client.host if request.client else ""
        result = login.check_password(password, client)
        if result is None:
            return page(request, next, "Zu viele Versuche. Bitte 15 Minuten warten.", 429)
        if not result:
            logger.warning("Fehlgeschlagene Anmeldung von %s", client)
            return page(request, next, "Falsches Passwort.", 401)
        response = RedirectResponse(safe_target(next), 303)
        secure = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
        response.set_cookie(COOKIE, login.new_session(), max_age=MAX_AGE,
                            httponly=True, samesite="lax", secure=secure)
        return response

    @app.post("/logout", include_in_schema=False)
    def logout():
        response = RedirectResponse("/login", 303)
        response.delete_cookie(COOKIE)
        return response


if __name__ == "__main__":
    first = getpass.getpass("Neues Passwort: ")
    if len(first) < 8:
        raise SystemExit("Bitte mindestens 8 Zeichen.")
    if first != getpass.getpass("Wiederholen: "):
        raise SystemExit("Die Passwörter stimmen nicht überein.")
    print(f"AUTH_PASSWORD_HASH={hash_password(first)}")
