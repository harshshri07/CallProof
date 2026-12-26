from __future__ import annotations

import hashlib
from html import escape
from urllib.parse import parse_qs, urljoin

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from callproof.config import env
from callproof.engine import CallSession
from callproof.speech import cartesia_ready, synthesize
from callproof.store import get_call_by_sid, save_call

router = APIRouter()
PHONE_SESSIONS: dict[str, CallSession] = {}
AUDIO_CLIPS: dict[str, bytes] = {}


def public_base(request: Request) -> str:
    configured = env("PUBLIC_BASE_URL").rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


def clip_url(request: Request, text: str) -> str:
    audio = synthesize(text)
    clip_id = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    AUDIO_CLIPS[clip_id] = audio
    return urljoin(public_base(request) + "/", f"twilio/audio/{clip_id}.wav")


def prompt_play(request: Request, prompt: str) -> str:
    if cartesia_ready():
        try:
            return f"<Play>{escape(clip_url(request, prompt))}</Play>"
        except Exception:
            pass
    return f'<Say voice="Polly.Joanna">{escape(prompt)}</Say>'


def twiml(body: str) -> Response:
    xml = f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>'
    return Response(content=xml, media_type="application/xml")


def gather_twiml(request: Request, prompt: str, call_sid: str) -> Response:
    action = escape(urljoin(public_base(request) + "/", f"twilio/gather?sid={call_sid}"))
    play = prompt_play(request, prompt)
    return twiml(
        f"{play}"
        f'<Gather input="speech" action="{action}" method="POST" speechTimeout="auto" timeout="6"></Gather>'
        f'<Redirect method="POST">{action}</Redirect>'
    )


async def read_form(request: Request) -> dict[str, str]:
    raw = (await request.body()).decode("utf-8")
    parsed = parse_qs(raw, keep_blank_values=True)
    return {key: values[0] if values else "" for key, values in parsed.items()}


def session_for(call_sid: str, form: dict[str, str] | None = None) -> CallSession:
    session = PHONE_SESSIONS.get(call_sid)
    if session:
        return session
    stored = get_call_by_sid(call_sid)
    if stored:
        session = CallSession.restore(stored)
        PHONE_SESSIONS[call_sid] = session
        return session
    session = CallSession()
    session.source = "phone"
    session.caller_sid = call_sid
    if form:
        session.caller_id = str(form.get("From") or form.get("Caller") or "")
    PHONE_SESSIONS[call_sid] = session
    save_call(session.snapshot())
    return session


def session_by_id(call_id: str) -> CallSession | None:
    for session in PHONE_SESSIONS.values():
        if session.id == call_id:
            return session
    return None


@router.post("/twilio/voice")
async def incoming(request: Request) -> Response:
    form = await read_form(request)
    call_sid = str(form.get("CallSid") or "local-test")
    session = session_for(call_sid, form)
    prompt = session.transcript[-1]["text"]
    return gather_twiml(request, prompt, call_sid)


@router.post("/twilio/gather")
async def gather(request: Request, sid: str = "") -> Response:
    form = await read_form(request)
    call_sid = sid or str(form.get("CallSid") or "local-test")
    session = PHONE_SESSIONS.get(call_sid)
    if not session:
        raise HTTPException(status_code=404, detail="Call not found.")
    heard = str(form.get("SpeechResult") or form.get("Digits") or "").strip()
    if not heard:
        prompt = "Sorry, I didn't catch that. Could you say it again?"
        if session.status == "active":
            return gather_twiml(request, prompt, call_sid)
        return twiml("<Hangup/>")
    result = session.hear(heard)
    prompt = result["reply"]
    if result["status"] == "transferred" and env("ONCALL_PHONE_NUMBER"):
        play = prompt_play(request, prompt)
        number = escape(env("ONCALL_PHONE_NUMBER"))
        return twiml(f"{play}<Dial>{number}</Dial>")
    if result["status"] != "active":
        play = prompt_play(request, prompt)
        return twiml(f"{play}<Hangup/>")
    return gather_twiml(request, prompt, call_sid)


@router.get("/twilio/audio/{clip_id}.wav")
def audio(clip_id: str) -> Response:
    payload = AUDIO_CLIPS.get(clip_id)
    if not payload:
        raise HTTPException(status_code=404, detail="Audio clip not found.")
    return Response(content=payload, media_type="audio/wav")


@router.post("/twilio/status")
async def call_status(request: Request) -> Response:
    form = await read_form(request)
    call_sid = str(form.get("CallSid") or "")
    call_status_value = str(form.get("CallStatus") or "").lower()
    if call_status_value not in {"completed", "busy", "failed", "no-answer", "canceled"}:
        return Response(status_code=204)
    session = PHONE_SESSIONS.get(call_sid)
    if not session and call_sid:
        stored = get_call_by_sid(call_sid)
        if stored:
            session = CallSession.restore(stored)
            PHONE_SESSIONS[call_sid] = session
    if session and session.status == "active":
        session.hang_up()
    return Response(status_code=204)
