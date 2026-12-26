from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from callproof.config import configured, load_env
from callproof.engine import SLOTS, CallSession, available_slots
from callproof.phone import router as phone_router
from callproof.phone import session_by_id
from callproof.speech import cartesia_ready, deepgram_ready, synthesize, transcribe
from callproof.store import (
    ROOT,
    add_message,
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

app = FastAPI(title="CallProof", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=WEB), name="static")
app.include_router(phone_router)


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
def health() -> dict:
    flags = configured()
    return {
        "ok": True,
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
    payload = await request.body()
    if not payload:
        raise HTTPException(status_code=400, detail="No audio was sent.")
    content_type = request.headers.get("content-type") or "audio/webm"
    try:
        text = transcribe(payload, content_type=content_type)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Deepgram could not hear that audio.") from exc
    return {"text": text}


def load_session(call_id: str) -> CallSession | None:
    session = SESSIONS.get(call_id)
    if session:
        return session
    stored = get_call(call_id)
    if not stored:
        return None
    session = CallSession.restore(stored)
    SESSIONS[call_id] = session
    return session


@app.post("/api/calls")
def start_call() -> dict:
    session = CallSession()
    SESSIONS[session.id] = session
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
    session = load_session(call_id)
    if not session:
        raise HTTPException(status_code=404, detail="Call not found. Start a new call.")
    return session.hear(payload.text)


@app.post("/api/calls/{call_id}/hangup")
def hangup(call_id: str) -> dict:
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
        f"Cancelled {row['customer_name']} at {row['slot']}. {row['issue']} at {row['address']}. Call {row['phone']}.",
    )
    return row


@app.post("/api/bookings/{booking_id}/reschedule")
def reschedule(booking_id: int, payload: SlotIn) -> dict:
    if payload.slot not in SLOTS:
        raise HTTPException(status_code=400, detail="That time is not on tomorrow's book.")
    try:
        row = reschedule_booking(booking_id, payload.slot)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Booking not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    add_message(
        row["call_id"],
        "reschedule",
        f"Moved {row['customer_name']} to {row['slot']}. {row['issue']} at {row['address']}. Call {row['phone']}.",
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
                "open": slot not in taken,
                "booking": taken.get(slot),
            }
            for slot in SLOTS
        ],
        "open": available_slots(),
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

    uvicorn.run("callproof.app:app", host="127.0.0.1", port=43129, reload=False)
