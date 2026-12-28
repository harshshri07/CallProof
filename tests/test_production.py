from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_PASSWORD, TEST_TOKEN, SignedClient, tomorrow
from callproof import maintenance, notifications, phone, schedule, security
from callproof.app import app
from callproof.engine import CallSession
from callproof.store import (
    connect,
    create_booking,
    get_call,
    get_call_by_sid,
    list_bookings,
    list_messages,
    save_call,
)


@pytest.fixture(autouse=True)
def no_voice(monkeypatch):
    monkeypatch.setattr("callproof.phone.cartesia_ready", lambda: False)


def start_phone(client, sid="CAprod", caller="+12405550111"):
    return client.post("/twilio/voice", data={"CallSid": sid, "From": caller})


def say(client, text="", sid="CAprod", digits=None):
    data = {"CallSid": sid}
    if digits is not None:
        data["Digits"] = digits
    elif text:
        data["SpeechResult"] = text
    return client.post(f"/twilio/gather?sid={sid}", data=data)


def test_dashboard_requires_login_and_logout_revokes_session():
    client = TestClient(app)
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.get("/login").status_code == 200
    assert client.get("/api/health").json() == {"ok": True}
    for path in ("/api/calls", "/api/bookings", "/api/messages", "/api/export/bookings.csv", "/static/app.js"):
        assert client.get(path).status_code == 401
    assert client.post("/api/calls").status_code == 401
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    response = client.post("/api/login", json={"password": TEST_PASSWORD})
    assert response.status_code == 200
    assert "httponly" in response.headers["set-cookie"].lower()
    token = client.cookies.get(security.COOKIE)
    assert client.get("/api/calls").status_code == 200
    assert client.post("/api/logout").status_code == 200
    client.cookies.set(security.COOKIE, token)
    assert client.get("/api/calls").status_code == 401


def test_login_rate_limit_and_cross_origin_requests():
    client = TestClient(app)
    assert client.post(
        "/api/login",
        json={"password": TEST_PASSWORD},
        headers={"Origin": "https://example.com"},
    ).status_code == 403
    for _ in range(8):
        assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert client.post("/api/login", json={"password": TEST_PASSWORD}).status_code == 429


def test_twilio_requires_valid_signature(monkeypatch):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", TEST_TOKEN)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://desk.example.com")
    client = TestClient(app)
    data = {"CallSid": "CAsigned", "From": "+12405550111"}
    assert client.post("/twilio/voice", data=data).status_code == 403
    assert client.post("/twilio/voice", data=data, headers={"X-Twilio-Signature": "bad"}).status_code == 403
    signature = security.twilio_signature(
        "https://desk.example.com/twilio/voice", list(data.items()), TEST_TOKEN
    )
    assert client.post("/twilio/voice", data=data, headers={"X-Twilio-Signature": signature}).status_code == 200
    assert client.post("/twilio/status", data={"CallSid": "CAsigned", "CallStatus": "completed"}).status_code == 403


def test_unsigned_twilio_rejected_when_public(monkeypatch):
    client = TestClient(app)
    assert client.post(
        "/twilio/voice", data={"CallSid": "CA1"}, headers={"X-Forwarded-For": "203.0.113.1"}
    ).status_code == 403
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://desk.example.com")
    assert client.post("/twilio/voice", data={"CallSid": "CA1"}).status_code == 403


def test_phone_resumes_after_restart_and_uses_caller_id():
    client = SignedClient(app)
    start_phone(client)
    response = say(client, "Luis")
    assert "ending in 0 1 1 1" in response.text
    phone.PHONE_SESSIONS.clear()
    response = say(client, "yes")
    assert response.status_code == 200
    call = get_call_by_sid("CAprod")
    assert call["intake"]["phone"] == "240-555-0111"
    assert call["step"] == "address"


def test_keypad_phone_and_confirmation():
    client = SignedClient(app)
    start_phone(client)
    say(client, "Luis")
    say(client, digits="3015550148")
    say(client, "18 Pine Street")
    say(client, "Kitchen sink is clogged")
    response = say(client, "Tomorrow 11 AM")
    assert "press 1" in response.text
    response = say(client, digits="1")
    assert "<Hangup" in response.text
    assert list_bookings()[0]["phone"] == "301-555-0148"


def test_partial_phone_number_and_repeat():
    session = CallSession()
    session.hear("Maya Chen")
    result = session.hear("301 555")
    assert result["step"] == "phone"
    assert "6 digits" in result["reply"]
    session = CallSession.restore(get_call(session.id))
    result = session.hear("0148")
    assert result["intake"]["phone"] == "301-555-0148"
    result = session.hear("repeat that")
    assert "service address" in result["reply"]


def test_silence_ends_call():
    client = SignedClient(app)
    start_phone(client)
    say(client, "Luis")
    assert "<Gather" in say(client).text
    assert "<Gather" in say(client).text
    assert "<Hangup" in say(client).text
    assert get_call_by_sid("CAprod")["status"] == "callback"
    assert list_messages()[0]["kind"] == "callback"


def test_choose_another_day_and_correct_address():
    session = CallSession()
    for turn in ["Maya Chen", "3015550148", "18 Pine Street", "Kitchen sink is clogged"]:
        session.hear(turn)
    result = session.hear("another day")
    second_day = schedule.now().date() + timedelta(days=2)
    assert schedule.day_label(second_day) in result["reply"]
    result = session.hear("10 AM")
    assert result["step"] == "slot"
    result = session.hear("2 PM")
    assert result["intake"]["slot"] == f"{second_day.isoformat()} 2:00 PM"
    session.hear("change my address")
    result = session.hear("25 Oak Avenue")
    assert result["step"] == "confirm"
    assert result["intake"]["address"] == "25 Oak Avenue"
    assert session.hear("yes")["status"] == "booked"


def test_unavailable_time_does_not_move_to_another_day():
    first = CallSession()
    for turn in ["Maya Chen", "3015550148", "18 Pine Street", "Clogged sink", "Tomorrow 9 AM", "yes"]:
        first.hear(turn)
    second = CallSession()
    for turn in ["Omar", "2405550100", "9 Cedar Road", "Leaking faucet"]:
        second.hear(turn)
    result = second.hear("9 AM")
    assert result["step"] == "slot"
    assert "slot" not in result["intake"]


def test_early_emergency_on_trial_records_callback(monkeypatch):
    monkeypatch.setenv("ONCALL_PHONE_NUMBER", "+12025550100")
    monkeypatch.setattr(notifications, "twilio_account_type", lambda: "Trial")
    client = SignedClient(app)
    start_phone(client)
    response = say(client, "My basement is flooding")
    assert "<Dial" not in response.text
    assert "<Hangup" in response.text
    call = get_call_by_sid("CAprod")
    assert call["status"] == "transferred"
    assert call["intake"]["phone"] == "240-555-0111"
    assert list_messages()[0]["kind"] == "transfer"


def test_emergency_without_number_collects_callback():
    client = SignedClient(app)
    start_phone(client, caller="anonymous")
    response = say(client, "I smell gas")
    assert "<Gather" in response.text
    assert get_call_by_sid("CAprod")["step"] == "emergency_phone"
    response = say(client, digits="3015550148")
    assert "<Hangup" in response.text
    assert get_call_by_sid("CAprod")["intake"]["phone"] == "301-555-0148"


def test_full_account_transfers_and_handles_failure(monkeypatch):
    monkeypatch.setenv("ONCALL_PHONE_NUMBER", "+12025550100")
    monkeypatch.setattr(notifications, "twilio_account_type", lambda: "Full")
    client = SignedClient(app)
    start_phone(client)
    response = say(client, "The basement is flooding")
    assert "<Dial" in response.text
    response = client.post(
        "/twilio/dial-status?sid=CAprod",
        data={"CallSid": "CAprod", "DialCallStatus": "no-answer"},
    )
    assert "reach the on-call plumber" in response.text
    assert len(list_messages()) == 2


def test_audio_survives_restart(monkeypatch):
    monkeypatch.setattr(phone, "cartesia_ready", lambda: True)
    monkeypatch.setattr(phone, "synthesize", lambda text: b"RIFFaudio")
    client = SignedClient(app)
    response = start_phone(client)
    import re

    match = re.search(r"/twilio/audio/[a-f0-9]+\.wav", response.text)
    assert match
    phone.PHONE_SESSIONS.clear()
    assert client.get(match.group(0)).content == b"RIFFaudio"


def test_concurrent_bookings_only_one_succeeds():
    connect().close()
    intake = {
        "name": "Maya",
        "phone": "301-555-0148",
        "address": "18 Pine Street",
        "issue": "Leak",
        "slot": tomorrow("9:00 AM"),
    }

    def attempt(index):
        try:
            create_booking(f"call{index}", intake)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))
    assert sum(results) == 1
    assert len(list_bookings()) == 1


def test_legacy_bookings_migrate_to_dates():
    session = CallSession()
    session.intake = {"name": "Maya", "slot": "Tomorrow 9:00 AM"}
    session.started_at = "2026-12-26T18:00:00+00:00"
    save_call(session.snapshot())
    create_booking(
        session.id,
        {
            "name": "Maya",
            "phone": "301-555-0148",
            "address": "18 Pine Street",
            "issue": "Leak",
            "slot": "Tomorrow 9:00 AM",
        },
    )
    conn = connect()
    conn.execute("UPDATE bookings SET created_at = ?", (session.started_at,))
    conn.execute("PRAGMA user_version = 0")
    conn.commit()
    conn.close()

    booking = list_bookings()[0]
    expected = (schedule.local_date(session.started_at) + timedelta(days=1)).isoformat()
    assert booking["slot"] == f"{expected} 9:00 AM"
    assert get_call(session.id)["intake"]["slot"] == booking["slot"]
    from callproof.store import db_path

    assert list((db_path().parent / "backups").glob("callproof-before-calendar-*.db"))


def test_notifications_retry_and_skip_practice_calls(monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "test-topic")
    monkeypatch.setattr(notifications, "kick", lambda: None)
    sent = []

    def fail(channel, kind, body):
        raise RuntimeError("offline")

    monkeypatch.setattr(notifications, "send", fail)
    practice = CallSession()
    practice.hear("My basement is flooding")
    assert list_messages()[0]["notifications"] == []

    client = SignedClient(app)
    start_phone(client)
    say(client, "My basement is flooding")
    notifications.deliver_pending()
    message = list_messages()[0]
    assert message["notifications"][0]["status"] == "pending"
    assert message["notifications"][0]["attempts"] == 1

    conn = connect()
    conn.execute("UPDATE notifications SET next_attempt = '2000-01-01T00:00:00+00:00'")
    conn.commit()
    conn.close()
    monkeypatch.setattr(notifications, "send", lambda *args: sent.append(args))
    notifications.deliver_pending()
    assert len(sent) == 1
    assert list_messages()[0]["notifications"][0]["status"] == "sent"


def test_reconcile_closes_stale_phone_calls():
    client = SignedClient(app)
    start_phone(client)
    call = get_call_by_sid("CAprod")
    call["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
    save_call(call)
    maintenance.reconcile_calls()
    assert get_call(call["id"])["status"] == "abandoned"
