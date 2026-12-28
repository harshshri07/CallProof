from __future__ import annotations

import hashlib
import hmac
import logging
import re
import threading
from html import escape
from urllib.parse import parse_qsl, quote, urljoin

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from callproof.config import env
from callproof.engine import CallSession
from callproof.security import signing_key, verify_twilio
from callproof.speech import cartesia_ready, synthesize
from callproof.store import add_message, db_path, get_call, get_call_by_sid, save_call

router = APIRouter()
log = logging.getLogger("callproof")
PHONE_SESSIONS: dict[str, CallSession] = {}
CALL_LOCK = threading.RLock()
ENDED = {"completed", "busy", "failed", "no-answer", "canceled"}


def public_base(request: Request) -> str:
    configured = env("PUBLIC_BASE_URL").rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


def audio_folder():
    return db_path().parent / "audio" / "phone"


def clip_url(request: Request, text: str) -> str:
    audio = synthesize(text)
    clip_id = hmac.new(signing_key(), text.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    folder = audio_folder()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{clip_id}.wav"
    if not path.exists():
        temporary = folder / f"{clip_id}.{threading.get_ident()}.tmp"
        temporary.write_bytes(audio)
        temporary.replace(path)
    return urljoin(public_base(request) + "/", f"twilio/audio/{clip_id}.wav")


def prompt_play(request: Request, prompt: str) -> str:
    if cartesia_ready():
        try:
            return f"<Play>{escape(clip_url(request, prompt))}</Play>"
        except Exception as exc:
            log.warning("Phone speech generation failed; using Twilio voice: %s", type(exc).__name__)
    return f'<Say voice="Polly.Joanna">{escape(prompt)}</Say>'


def twiml(body: str) -> Response:
    xml = f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>'
    return Response(content=xml, media_type="application/xml")


def action_url(request: Request, route: str, session: CallSession) -> str:
    return escape(
        urljoin(
            public_base(request) + "/",
            f"twilio/{route}?sid={quote(session.caller_sid, safe='')}",
        )
    )


def gather_twiml(request: Request, prompt: str, session: CallSession) -> Response:
    action = action_url(request, "gather", session)
    play = prompt_play(request, prompt)
    inputs = "speech"
    extra = ""
    if session.step in {"phone", "emergency_phone"}:
        inputs = "speech dtmf"
        extra = ' finishOnKey="#" timeout="8"'
    elif session.step == "confirm":
        inputs = "speech dtmf"
        extra = ' numDigits="1" finishOnKey="#"'
    timeout = "" if 'timeout="' in extra else ' timeout="6"'
    return twiml(
        f'<Gather input="{inputs}" action="{action}" method="POST" language="en-US" '
        f'speechTimeout="auto"{timeout}{extra}>{play}</Gather>'
        f'<Redirect method="POST">{action}</Redirect>'
    )


async def read_form(request: Request) -> dict[str, str]:
    raw = await request.body()
    if len(raw) > 65536:
        raise HTTPException(status_code=413, detail="Request is too large.")
    try:
        pairs = parse_qsl(raw.decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid request body.") from exc
    verify_twilio(request, pairs)
    form: dict[str, str] = {}
    for key, value in pairs:
        form.setdefault(key, value)
    return form


def remember(session: CallSession) -> CallSession:
    if session.caller_sid:
        PHONE_SESSIONS[session.caller_sid] = session
    return session


def find_session(call_sid: str) -> CallSession | None:
    stored = get_call_by_sid(call_sid)
    if stored:
        return remember(CallSession.restore(stored))
    return None


def session_for(call_sid: str, form: dict[str, str] | None = None) -> CallSession:
    session = find_session(call_sid)
    if session:
        return session
    session = CallSession()
    session.source = "phone"
    session.caller_sid = call_sid
    if form:
        session.caller_id = str(form.get("From") or form.get("Caller") or "")
    save_call(session.snapshot())
    return remember(session)


def session_by_id(call_id: str) -> CallSession | None:
    stored = get_call(call_id)
    if stored and stored.get("source") == "phone":
        return remember(CallSession.restore(stored))
    return None


def final_response(request: Request, session: CallSession) -> Response:
    prompt = session.snapshot()["reply"]
    play = prompt_play(request, prompt)
    if (
        session.status == "transferred"
        and session.intake.get("emergency_action") == "transfer"
        and env("ONCALL_PHONE_NUMBER")
    ):
        number = escape(env("ONCALL_PHONE_NUMBER"))
        action = action_url(request, "dial-status", session)
        return twiml(
            f'{play}<Dial timeout="25" action="{action}" method="POST">'
            f"<Number>{number}</Number></Dial>"
        )
    return twiml(f"{play}<Hangup/>")


@router.post("/twilio/voice")
async def incoming(request: Request) -> Response:
    form = await read_form(request)

    def handle() -> Response:
        with CALL_LOCK:
            call_sid = str(form.get("CallSid") or "local-test")
            session = session_for(call_sid, form)
            prompt = session.transcript[-1]["text"]
            if session.status != "active":
                return twiml(f"{prompt_play(request, prompt)}<Hangup/>")
            return gather_twiml(request, prompt, session)

    return await run_in_threadpool(handle)


@router.post("/twilio/gather")
async def gather(request: Request, sid: str = "") -> Response:
    form = await read_form(request)

    def handle() -> Response:
        with CALL_LOCK:
            call_sid = sid or str(form.get("CallSid") or "")
            if form.get("CallSid") and sid and form["CallSid"] != sid:
                raise HTTPException(status_code=400, detail="Call identifiers do not match.")
            session = find_session(call_sid)
            if not session:
                play = prompt_play(request, "Sorry, I couldn't find this call. Please call back. Goodbye.")
                return twiml(f"{play}<Hangup/>")
            if session.status != "active":
                return twiml("<Hangup/>")
            digits = str(form.get("Digits") or "").strip()
            heard = str(form.get("SpeechResult") or "").strip()
            if digits:
                if session.step == "confirm":
                    heard = {"1": "yes", "2": "no"}.get(digits, "unknown keypad entry")
                elif session.step in {"phone", "emergency_phone"}:
                    heard = digits
                else:
                    heard = digits
            result = session.hear(heard) if heard else session.silence()
            if result["status"] != "active":
                return final_response(request, session)
            prompt = result["reply"]
            if session.step == "confirm":
                prompt += " You can also press 1 to book or 2 to choose another time."
            return gather_twiml(request, prompt, session)

    return await run_in_threadpool(handle)


@router.post("/twilio/dial-status")
async def dial_status(request: Request, sid: str = "") -> Response:
    form = await read_form(request)

    def handle() -> Response:
        with CALL_LOCK:
            session = find_session(sid or str(form.get("CallSid") or ""))
            status = str(form.get("DialCallStatus") or "").lower()
            if status in {"completed", "answered"}:
                return twiml("<Hangup/>")
            if session:
                add_message(
                    session.id,
                    "transfer",
                    (
                        f"Emergency transfer did not connect. Call "
                        f"{session.intake.get('name') or 'Unknown caller'} at {session._callback_number()}. "
                        f"{session.intake.get('issue', '')}"
                    ),
                )
            play = prompt_play(
                request,
                "I couldn't reach the on-call plumber. The shop still has your emergency. "
                "If anyone is in immediate danger, call 911.",
            )
            return twiml(f"{play}<Hangup/>")

    return await run_in_threadpool(handle)


@router.get("/twilio/audio/{clip_id}.wav")
def audio(clip_id: str) -> Response:
    if not re.fullmatch(r"[a-f0-9]{32}", clip_id):
        raise HTTPException(status_code=404, detail="Audio clip not found.")
    path = audio_folder() / f"{clip_id}.wav"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audio clip not found.")
    return Response(content=path.read_bytes(), media_type="audio/wav")


def close_phone_call(call_sid: str) -> None:
    with CALL_LOCK:
        session = find_session(call_sid)
        if session and session.status == "active":
            session.hang_up()
        PHONE_SESSIONS.pop(call_sid, None)


@router.post("/twilio/status")
async def call_status(request: Request) -> Response:
    form = await read_form(request)
    call_sid = str(form.get("CallSid") or "")
    status = str(form.get("CallStatus") or "").lower()
    if status in ENDED and call_sid:
        await run_in_threadpool(close_phone_call, call_sid)
    return Response(status_code=204)
