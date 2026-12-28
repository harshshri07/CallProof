import os
import tempfile
from pathlib import Path

from conftest import SignedClient as TestClient, tomorrow

from callproof.app import SESSIONS, app
from callproof.engine import CallSession
from callproof.store import list_bookings, list_messages


def setup_function() -> None:
    folder = Path(tempfile.mkdtemp(prefix="callproof-desk-"))
    os.environ["CALLPROOF_DB"] = str(folder / "callproof.db")
    SESSIONS.clear()


def book(client: TestClient, slot: str = "Tomorrow 9:00 AM") -> dict:
    call = client.post("/api/calls").json()
    for turn in ["Maya Chen", "3015550148", "18 Pine Street", "Kitchen sink is clogged", slot, "yes"]:
        call = client.post(f"/api/calls/{call['id']}/hear", json={"text": turn}).json()
    return call


def test_hangup_ends_call() -> None:
    client = TestClient(app)
    call = client.post("/api/calls").json()
    client.post(f"/api/calls/{call['id']}/hear", json={"text": "Maya Chen"})
    ended = client.post(f"/api/calls/{call['id']}/hangup").json()
    assert ended["status"] == "abandoned"
    again = client.post(f"/api/calls/{call['id']}/hear", json={"text": "3015550148"}).json()
    assert again["status"] == "abandoned"


def test_cancel_frees_slot() -> None:
    client = TestClient(app)
    booked = book(client, "Tomorrow 9:00 AM")
    assert booked["status"] == "booked"
    booking = client.get("/api/bookings").json()[0]
    cancelled = client.post(f"/api/bookings/{booking['id']}/cancel").json()
    assert cancelled["status"] == "cancelled"
    slots = client.get("/api/slots").json()
    assert tomorrow("9:00 AM") in slots["open"]
    second = book(client, "Tomorrow 9:00 AM")
    assert second["status"] == "booked"
    assert len([row for row in list_bookings() if row["status"] == "booked"]) == 1


def test_reschedule_and_notes() -> None:
    client = TestClient(app)
    book(client, "Tomorrow 9:00 AM")
    booking = client.get("/api/bookings").json()[0]
    moved = client.post(f"/api/bookings/{booking['id']}/reschedule", json={"slot": "Tomorrow 2:00 PM"}).json()
    assert moved["slot"] == tomorrow("2:00 PM")
    noted = client.post(f"/api/bookings/{booking['id']}/notes", json={"notes": "Side gate"}).json()
    assert noted["notes"] == "Side gate"
    slots = client.get("/api/slots").json()
    assert tomorrow("9:00 AM") in slots["open"]
    assert tomorrow("2:00 PM") not in slots["open"]


def test_handle_search_and_export() -> None:
    client = TestClient(app)
    book(client)
    message = client.get("/api/messages").json()[0]
    handled = client.post(f"/api/messages/{message['id']}/handle", json={"handled": True}).json()
    assert handled["handled"] is True
    found = client.get("/api/search", params={"q": "Pine"}).json()
    assert found["bookings"]
    csv_text = client.get("/api/export/bookings.csv").text
    assert "Maya Chen" in csv_text
    inbox = client.get("/api/export/messages.csv").text
    assert "Booked Maya Chen" in inbox


def test_go_back_reasks_phone() -> None:
    session = CallSession()
    session.hear("Maya Chen")
    session.hear("3015550148")
    result = session.hear("go back")
    assert result["step"] == "phone"
    assert "phone" not in result["intake"]
    again = session.hear("3015550199")
    assert again["intake"]["phone"] == "301-555-0199"


def test_emergency_during_slot_transfers() -> None:
    session = CallSession()
    session.hear("Luis")
    session.hear("2025550199")
    session.hear("4 Oak Avenue")
    session.hear("Kitchen sink is clogged")
    result = session.hear("wait, the basement is flooding")
    assert result["status"] == "transferred"
    assert list_bookings() == []
    assert any(row["kind"] == "transfer" for row in list_messages())
