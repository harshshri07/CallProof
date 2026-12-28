from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from callproof import notifications, schedule, security
from callproof.config import configured, env, load_env
from callproof.engine import SLOTS, CallSession, available_slots
from callproof.phone import CALL_LOCK
from callproof.phone import router as phone_router
from callproof.phone import session_by_id
from callproof.speech import cartesia_ready, deepgram_ready, synthesize, transcribe
from callproof.store import (
    ROOT,
    add_message,
    connect,
    db_path,
    bookings_csv,
    cancel_booking,
    get_booking,
    get_call,
    list_bookings,
    list_calls,
    list_messages,
    mark_message,
    messages_csv,
    reschedule_booking,
    save_booking_notes,
    save_call,
    search_records,
)

load_env()

WEB = ROOT / "web"
SESSIONS: dict[str, CallSession] = {}

log = logging.getLogger("callproof")


def setup_logging() -> None:
    if any(getattr(handler, "_callproof", False) for handler in log.handlers):
        return
    folder = db_path().parent / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    handlers = [
        RotatingFileHandler(folder / "callproof.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"),
        logging.StreamHandler(),
    ]
    for handler in handlers:
        handler.setFormatter(formatter)
        handler._callproof = True
        log.addHandler(handler)
    log.setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(application: FastAPI):
    from callproof.maintenance import Worker

    setup_logging()
    conn = connect()
    conn.close()
    password = env("CALLPROOF_ADMIN_PASSWORD")
    if password and len(password) < 12:
        raise RuntimeError("CALLPROOF_ADMIN_PASSWORD must be at least 12 characters.")
    security.admin_password()
    worker = None
    if os.environ.get("CALLPROOF_DISABLE_WORKER") != "1":
        worker = Worker()
        worker.start()
    log.info("CallProof started.")
    try:
        yield
    finally:
        if worker:
            worker.stop()
        log.info("CallProof stopped.")


app = FastAPI(title="CallProof", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB), name="static")
app.include_router(phone_router)

PUBLIC_PATHS = {
    "/login",
    "/api/login",
    "/api/health",
    "/static/styles.css",
    "/static/login.js",
    "/favicon.ico",
}


@app.middleware("http")
async def protect(request: Request, call_next):
    path = request.url.path
    try:
        if path.startswith("/twilio/"):
            # Each Twilio webhook verifies its own signature.
            response = await call_next(request)
        else:
            if request.method not in {"GET", "HEAD", "OPTIONS"} and not security.same_origin(request):
                response = JSONResponse({"detail": "Request origin is not allowed."}, status_code=403)
            elif path in PUBLIC_PATHS:
                response = await call_next(request)
            elif not await run_in_threadpool(security.authenticated, request):
                if path == "/":
                    response = RedirectResponse("/login", status_code=303)
                else:
                    response = JSONResponse({"detail": "Sign in to continue."}, status_code=401)
            else:
                response = await call_next(request)
    except Exception:
        log.exception("Unhandled error on %s %s.", request.method, path)
        response = JSONResponse({"detail": "The desk ran into an error. Try again."}, status_code=500)

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    if path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    else:
        response.headers["Cache-Control"] = "no-store"

    # Earlier versions allowed browsers to cache the dashboard without a sign-in page.
    if (
        not path.startswith("/twilio/")
        and (response.status_code == 401 or path == "/login" or (path == "/" and response.status_code == 303))
        and request.cookies.get("callproof_cache_reset") != "1"
    ):
        response.headers["Clear-Site-Data"] = '"cache"'
        response.set_cookie(
            "callproof_cache_reset",
            "1",
            max_age=365 * 24 * 60 * 60,
            httponly=True,
            secure=security.secure_request(request),
            samesite="lax",
            path="/",
        )
    return response


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@app.get("/login")
def login_page(request: Request) -> Response:
    if security.authenticated(request):
        return RedirectResponse("/", status_code=303)
    return FileResponse(WEB / "login.html")


@app.post("/api/login")
def login(payload: LoginIn, request: Request) -> Response:
    if not security.check_login(request, payload.password):
        raise HTTPException(status_code=401, detail="That password is incorrect.")
    response = JSONResponse({"ok": True})
    response.set_cookie(
        security.COOKIE,
        security.create_session(),
        max_age=security.SESSION_SECONDS,
        httponly=True,
        secure=security.secure_request(request),
        samesite="strict",
        path="/",
    )
    return response


@app.post("/api/logout")
def logout(request: Request) -> Response:
    security.revoke(request.cookies.get(security.COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(security.COOKIE, path="/")
    return response


class HearIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class NotesIn(BaseModel):
    notes: str = Field(default="", max_length=500)


class SlotIn(BaseModel):
    slot: str = Field(min_length=1, max_length=80)


class HandleIn(BaseModel):
    handled: bool = True


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health(request: Request) -> dict:
    if not security.authenticated(request):
        conn = connect()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return {"ok": True}
    flags = configured()
    return {
        "ok": True,
        "notifications": notifications.channels(),
        "speech": "deepgram" if flags["deepgram"] else "browser",
        "tts": "cartesia" if flags["cartesia"] else "browser",
        "elevenlabs": False,
        "twilio": flags["twilio"],
        "deepgram": flags["deepgram"],
        "cartesia": flags["cartesia"],
        "public_base_url": flags["public_base_url"],
        "live_phone": flags["twilio"] and flags["public_base_url"],
    }


@app.post("/api/tts")
def tts(payload: SpeakIn) -> Response:
    if not cartesia_ready():
        raise HTTPException(status_code=503, detail="Cartesia is not configured.")
    try:
        audio = synthesize(payload.text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Cartesia could not speak that line.") from exc
    return Response(content=audio, media_type="audio/wav")


@app.post("/api/stt")
async def stt(request: Request) -> dict:
    if not deepgram_ready():
        raise HTTPException(status_code=503, detail="Deepgram is not configured.")
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > 10 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="The recording is too large.")
    payload = bytes(chunks)
    if not payload:
        raise HTTPException(status_code=400, detail="No audio was sent.")
    content_type = request.headers.get("content-type") or "audio/webm"
    try:
        text = await run_in_threadpool(transcribe, payload, content_type)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Deepgram could not hear that audio.") from exc
    return {"text": text}


def load_session(call_id: str) -> CallSession | None:
    stored = get_call(call_id)
    if not stored:
        return None
    session = CallSession.restore(stored)
    return session


@app.post("/api/calls")
def start_call() -> dict:
    session = CallSession()
    save_call(session.snapshot())
    return session.snapshot()


@app.get("/api/calls/{call_id}")
def read_call(call_id: str) -> dict:
    session = load_session(call_id)
    if not session:
        raise HTTPException(status_code=404, detail="Call not found.")
    return session.snapshot()


@app.post("/api/calls/{call_id}/hear")
def hear(call_id: str, payload: HearIn) -> dict:
    with CALL_LOCK:
        session = load_session(call_id)
        if not session:
            raise HTTPException(status_code=404, detail="Call not found. Start a new call.")
        if session.source == "phone":
            raise HTTPException(status_code=409, detail="This is a phone call. The caller must answer on the phone.")
        return session.hear(payload.text)


@app.post("/api/calls/{call_id}/hangup")
def hangup(call_id: str) -> dict:
    with CALL_LOCK:
        session = session_by_id(call_id) or load_session(call_id)
        if not session:
            raise HTTPException(status_code=404, detail="Call not found.")
        return session.hang_up()


@app.get("/api/bookings")
def bookings() -> list[dict]:
    return list_bookings()


@app.get("/api/bookings/{booking_id}")
def read_booking(booking_id: int) -> dict:
    row = get_booking(booking_id)
    if not row:
        raise HTTPException(status_code=404, detail="Booking not found.")
    return row


@app.post("/api/bookings/{booking_id}/cancel")
def cancel(booking_id: int) -> dict:
    try:
        row = cancel_booking(booking_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Booking not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    add_message(
        row["call_id"],
        "cancel",
        f"Cancelled {row['customer_name']} at {schedule.display_slot(row['slot'])}. {row['issue']} at {row['address']}. Call {row['phone']}.",
    )
    return row


@app.post("/api/bookings/{booking_id}/reschedule")
def reschedule(booking_id: int, payload: SlotIn) -> dict:
    slot = schedule.normalize_slot(payload.slot)
    if slot not in SLOTS:
        raise HTTPException(status_code=400, detail="That time is not available for booking.")
    try:
        row = reschedule_booking(booking_id, slot)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Booking not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    add_message(
        row["call_id"],
        "reschedule",
        f"Moved {row['customer_name']} to {schedule.display_slot(row['slot'])}. {row['issue']} at {row['address']}. Call {row['phone']}.",
    )
    return row


@app.post("/api/bookings/{booking_id}/notes")
def notes(booking_id: int, payload: NotesIn) -> dict:
    try:
        return save_booking_notes(booking_id, payload.notes)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Booking not found.") from exc


@app.get("/api/messages")
def messages() -> list[dict]:
    return list_messages()


@app.post("/api/messages/{message_id}/handle")
def handle_message(message_id: int, payload: HandleIn) -> dict:
    try:
        return mark_message(message_id, payload.handled)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Message not found.") from exc


@app.get("/api/calls")
def calls() -> list[dict]:
    return list_calls()


@app.get("/api/slots")
def slots() -> dict:
    taken = {row["slot"]: row for row in list_bookings() if row["status"] == "booked"}
    return {
        "slots": [
            {
                "slot": slot,
                "date": schedule.parse_slot(slot)[0].isoformat(),
                "time": schedule.parse_slot(slot)[1],
                "label": schedule.display_slot(slot),
                "open": slot not in taken,
                "booking": taken.get(slot),
            }
            for slot in SLOTS
        ],
        "open": available_slots(),
        "today": schedule.now().date().isoformat(),
    }


@app.get("/api/search")
def search(q: str = Query(default="", max_length=80)) -> dict:
    return search_records(q)


@app.get("/api/export/bookings.csv")
def export_bookings() -> PlainTextResponse:
    return PlainTextResponse(
        bookings_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=callproof-bookings.csv"},
    )


@app.get("/api/export/messages.csv")
def export_messages() -> PlainTextResponse:
    return PlainTextResponse(
        messages_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=callproof-messages.csv"},
    )


def main() -> None:
    import uvicorn

    uvicorn.run(
        "callproof.app:app",
        host=env("CALLPROOF_HOST") or "127.0.0.1",
        port=int(env("PORT") or "43129"),
        reload=False,
    )
