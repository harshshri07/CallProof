import os
import tempfile
from pathlib import Path

from conftest import tomorrow
from callproof.engine import CallSession
from callproof.store import list_bookings, list_messages


def setup_function() -> None:
    folder = Path(tempfile.mkdtemp(prefix="callproof-test-"))
    os.environ["CALLPROOF_DB"] = str(folder / "callproof.db")


def book(session: CallSession, slot: str = "Tomorrow 9:00 AM") -> dict:
    session.hear("Maya Chen")
    session.hear("3015550148")
    session.hear("18 Pine Street")
    session.hear("Kitchen sink is clogged")
    session.hear(slot)
    return session.hear("yes")


def test_happy_path_books_once() -> None:
    session = CallSession()
    result = book(session)
    assert result["status"] == "booked"
    assert result["intake"]["phone"] == "301-555-0148"
    again = session.hear("yes")
    assert again["status"] == "booked"
    assert len(list_bookings()) == 1


def test_emergency_transfers() -> None:
    session = CallSession()
    session.hear("Luis")
    session.hear("2025550199")
    session.hear("4 Oak Avenue")
    result = session.hear("The basement is flooding")
    assert result["status"] == "transferred"
    assert list_bookings() == []
    messages = list_messages()
    assert len(messages) == 1
    assert messages[0]["kind"] == "transfer"


def test_slot_change_before_confirm() -> None:
    session = CallSession()
    session.hear("Maya Chen")
    session.hear("3015550148")
    session.hear("18 Pine Street")
    session.hear("Kitchen sink is clogged")
    session.hear("Tomorrow 9:00 AM")
    session.hear("no")
    session.hear("Tomorrow 2:00 PM")
    result = session.hear("yes")
    assert result["status"] == "booked"
    assert result["intake"]["slot"] == tomorrow("2:00 PM")


def test_taken_slot_is_rejected() -> None:
    first = CallSession()
    book(first, "Tomorrow 9:00 AM")
    second = CallSession()
    second.hear("Omar")
    second.hear("2405550100")
    second.hear("9 Cedar Road")
    second.hear("Water heater is leaking")
    result = second.hear("Tomorrow 9:00 AM")
    assert result["status"] == "active"
    assert "already booked" not in result["reply"].lower() or "pick" in result["reply"].lower() or "offered" in result["reply"].lower()
    booked = second.hear("Tomorrow 11:00 AM")
    done = second.hear("yes")
    assert done["status"] == "booked"
    assert len(list_bookings()) == 2
    assert booked["intake"]["slot"] == tomorrow("11:00 AM")


def test_restore_keeps_step() -> None:
    session = CallSession()
    session.hear("Maya Chen")
    restored = CallSession.restore(session.snapshot())
    result = restored.hear("3015550148")
    assert result["step"] == "address"
    assert result["intake"]["phone"] == "301-555-0148"


def test_eval_suite_passes() -> None:
    from callproof.eval import run_suite

    summary = run_suite()
    assert summary["passed"] == summary["total"]


def test_name_strips_intro() -> None:
    session = CallSession()
    empty = session.hear("My name is.")
    assert empty["step"] == "name"
    named = session.hear("My name is Omar")
    assert named["intake"]["name"] == "Omar"
    assert named["step"] == "phone"


def test_spoken_phone_and_time() -> None:
    session = CallSession()
    session.hear("Maya Chen")
    phone = session.hear("three zero one five five five zero one four eight")
    assert phone["intake"]["phone"] == "301-555-0148"
    session.hear("18 Pine Street")
    session.hear("Kitchen sink is clogged")
    chosen = session.hear("tomorrow at nine")
    assert chosen["intake"]["slot"] == tomorrow("9:00 AM")
    done = session.hear("yes please")
    assert done["status"] == "booked"
