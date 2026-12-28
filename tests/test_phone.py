import os
import tempfile
from pathlib import Path

from conftest import SignedClient as TestClient, tomorrow

from callproof.app import app
from callproof.phone import PHONE_SESSIONS


def setup_function() -> None:
    folder = Path(tempfile.mkdtemp(prefix="callproof-phone-"))
    os.environ["CALLPROOF_DB"] = str(folder / "callproof.db")
    PHONE_SESSIONS.clear()


def fake_play(monkeypatch) -> None:
    monkeypatch.setattr("callproof.phone.cartesia_ready", lambda: False)


def test_health_flags_are_booleans() -> None:
    client = TestClient(app)
    body = client.get("/api/health").json()
    assert body["ok"] is True
    assert isinstance(body["twilio"], bool)
    assert isinstance(body["deepgram"], bool)
    assert isinstance(body["cartesia"], bool)
    assert isinstance(body["public_base_url"], bool)
    assert isinstance(body["live_phone"], bool)
    assert body["elevenlabs"] is False


def test_twilio_voice_returns_gather(monkeypatch) -> None:
    fake_play(monkeypatch)
    client = TestClient(app)
    response = client.post("/twilio/voice", data={"CallSid": "CAtest1"})
    assert response.status_code == 200
    assert "<Gather" in response.text
    assert "after-hours plumbing desk" in response.text


def test_twilio_gather_collects_name(monkeypatch) -> None:
    fake_play(monkeypatch)
    client = TestClient(app)
    client.post("/twilio/voice", data={"CallSid": "CAtest2"})
    response = client.post("/twilio/gather?sid=CAtest2", data={"CallSid": "CAtest2", "SpeechResult": "Luis"})
    assert response.status_code == 200
    assert "<Gather" in response.text
    assert PHONE_SESSIONS["CAtest2"].intake["name"] == "Luis"


def test_twilio_can_book(monkeypatch) -> None:
    fake_play(monkeypatch)
    client = TestClient(app)
    sid = "CAbook"
    client.post("/twilio/voice", data={"CallSid": sid})
    last = None
    for turn in [
        "Maya Chen",
        "3015550148",
        "18 Pine Street",
        "Kitchen sink is clogged",
        "Tomorrow 9:00 AM",
        "yes",
    ]:
        last = client.post(f"/twilio/gather?sid={sid}", data={"CallSid": sid, "SpeechResult": turn})
    assert last is not None
    assert last.status_code == 200
    assert "<Hangup" in last.text
    assert PHONE_SESSIONS[sid].status == "booked"


def test_twilio_status_closes_unfinished_call(monkeypatch) -> None:
    fake_play(monkeypatch)
    client = TestClient(app)
    client.post("/twilio/voice", data={"CallSid": "CAstatus", "From": "+12405550111"})
    session = PHONE_SESSIONS["CAstatus"]
    assert session.source == "phone"
    assert session.caller_id == "+12405550111"
    client.post("/twilio/gather?sid=CAstatus", data={"CallSid": "CAstatus", "SpeechResult": "Luis"})
    closed = client.post("/twilio/status", data={"CallSid": "CAstatus", "CallStatus": "completed"})
    assert closed.status_code == 204
    from callproof.store import get_call_by_sid

    assert get_call_by_sid("CAstatus")["status"] == "abandoned"
