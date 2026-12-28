from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from callproof.config import env
from callproof.store import connect, db_path

log = logging.getLogger("callproof")
COOKIE = "callproof_session"
SESSION_SECONDS = 12 * 60 * 60
_lock = threading.RLock()
_failures: dict[str, deque[float]] = defaultdict(deque)


def _private_file(name: str, create: bool = True) -> str:
    path: Path = db_path().parent / name
    with _lock:
        if path.exists():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
        if not create:
            return ""
        path.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_urlsafe(32 if "secret" in name else 18)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            existing = path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
            raise RuntimeError(f"Cannot read {path}. Remove the empty file and restart CallProof.")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
        if name == "admin-password.txt":
            log.warning("Created a dashboard password. Read it from %s", path)
        return value


def admin_password() -> str:
    return env("CALLPROOF_ADMIN_PASSWORD") or _private_file("admin-password.txt")


def signing_key() -> bytes:
    secret = _private_file("session-secret.txt")
    password = admin_password()
    return hashlib.sha256(f"{secret}\0{password}".encode("utf-8")).digest()


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def create_session() -> str:
    payload = _encode(
        json.dumps(
            {"id": secrets.token_urlsafe(18), "exp": int(time.time()) + SESSION_SECONDS},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signature = _encode(hmac.new(signing_key(), payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{signature}"


def read_session(token: str | None) -> dict | None:
    if not token or len(token) > 1000:
        return None
    try:
        payload, signature = token.split(".", 1)
        expected = _encode(hmac.new(signing_key(), payload.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if int(data["exp"]) <= int(time.time()):
            return None
        conn = connect()
        try:
            revoked = conn.execute("SELECT 1 FROM revoked_sessions WHERE id = ?", (data["id"],)).fetchone()
        finally:
            conn.close()
        return None if revoked else data
    except (ValueError, KeyError, TypeError, UnicodeError):
        return None


def authenticated(request: Request) -> bool:
    return read_session(request.cookies.get(COOKIE)) is not None


def revoke(token: str | None) -> None:
    data = read_session(token)
    if not data:
        return
    conn = connect()
    try:
        conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= ?", (int(time.time()),))
        conn.execute(
            "INSERT OR REPLACE INTO revoked_sessions(id, expires_at) VALUES (?, ?)",
            (data["id"], data["exp"]),
        )
        conn.commit()
    finally:
        conn.close()


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def check_login(request: Request, password: str) -> bool:
    key = client_key(request)
    now = time.monotonic()
    with _lock:
        attempts = _failures[key]
        while attempts and now - attempts[0] > 300:
            attempts.popleft()
        # A global limit also applies when requests arrive through different proxies.
        overall = _failures["*"]
        while overall and now - overall[0] > 300:
            overall.popleft()
        if len(attempts) >= 8 or len(overall) >= 40:
            raise HTTPException(status_code=429, detail="Too many sign-in attempts. Try again in five minutes.")
        valid = hmac.compare_digest(
            hashlib.sha256(password.encode("utf-8")).digest(),
            hashlib.sha256(admin_password().encode("utf-8")).digest(),
        )
        if valid:
            _failures.pop(key, None)
            return True
        attempts.append(now)
        overall.append(now)
        log.warning("Failed dashboard sign-in.")
        return False


def secure_request(request: Request) -> bool:
    return request.url.scheme == "https" or (
        request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
    )


def same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return request.headers.get("sec-fetch-site", "").lower() != "cross-site"
    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"}:
        return False
    allowed = {request.headers.get("host", "").lower()}
    public = env("PUBLIC_BASE_URL")
    if public:
        allowed.add(urlsplit(public).netloc.lower())
    return parsed.netloc.lower() in allowed


def twilio_signature(url: str, params: list[tuple[str, str]], token: str) -> str:
    grouped: dict[str, list[str]] = {}
    for key, value in params:
        grouped.setdefault(key, []).append(value)
    data = url
    for key in sorted(grouped):
        for value in sorted(set(grouped[key])):
            data += key + value
    digest = hmac.new(token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_twilio(request: Request, params: list[tuple[str, str]]) -> None:
    token = env("TWILIO_AUTH_TOKEN")
    if not token:
        # Local development without Twilio credentials may use unsigned requests.
        forwarded = any(
            name in request.headers
            for name in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto")
        )
        host = (request.url.hostname or "").lower()
        client = request.client.host if request.client else ""
        if (
            not forwarded
            and not env("PUBLIC_BASE_URL")
            and host in {"localhost", "127.0.0.1", "::1", "testserver"}
            and client in {"127.0.0.1", "::1", "testclient"}
        ):
            return
        raise HTTPException(status_code=403, detail="Twilio signature verification is not configured.")

    supplied = request.headers.get("x-twilio-signature", "")
    base = env("PUBLIC_BASE_URL").rstrip("/")
    if base:
        raw_path = request.scope.get("raw_path")
        path = raw_path.decode("latin-1") if raw_path else request.url.path
        url = base + path
        query = request.scope.get("query_string", b"").decode("latin-1")
        if query:
            url += "?" + query
    else:
        url = str(request.url)
    expected = twilio_signature(url, params, token)
    if not supplied or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        log.warning("Rejected Twilio request with an invalid signature: %s", request.url.path)
        raise HTTPException(status_code=403, detail="Invalid Twilio signature.")
