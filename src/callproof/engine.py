from __future__ import annotations

import re
import time
import uuid
from typing import Any

from callproof.store import add_message, booked_slots, create_booking, save_call, utcnow

EMERGENCY = (
    "emergency",
    "flood",
    "flooding",
    "burst",
    "gas",
    "sewage",
    "no heat",
    "sparking",
    "overflow",
)
YES = {"yes", "yeah", "yep", "correct", "right", "ok", "okay", "sure", "please", "book"}
NO = {"no", "nope", "wrong", "change"}
BACK = ("go back", "that's wrong", "that is wrong", "change that", "back up")
STEP_ORDER = ("name", "phone", "address", "issue", "slot", "confirm")
STEP_PROMPTS = {
    "name": "Who am I speaking with?",
    "phone": "What's the best number to call you back?",
    "address": "What's the service address?",
    "issue": "What's going on with the plumbing?",
    "slot": "Which of the open times works for you?",
    "confirm": "Should I book that?",
}
WORD_DIGITS = {
    "zero": "0",
    "oh": "0",
    "o": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}
SLOTS = [
    "Tomorrow 9:00 AM",
    "Tomorrow 11:00 AM",
    "Tomorrow 2:00 PM",
    "Tomorrow 4:00 PM",
]


def available_slots() -> list[str]:
    taken = booked_slots()
    return [slot for slot in SLOTS if slot not in taken]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


NAME_PREFIX = re.compile(
    r"^(?:hi[,.]?\s+)?(?:my name is|this is|i am|i'm|it's|it is)[\s.]*",
    re.IGNORECASE,
)


def clean_name(text: str) -> str:
    value = NAME_PREFIX.sub("", normalize(text)).strip(" .,!")
    return value


def spoken_digits(text: str) -> str:
    tokens = re.findall(r"[a-z]+|\d+", (text or "").lower())
    parts: list[str] = []
    for token in tokens:
        if token.isdigit():
            parts.append(token)
        elif token in WORD_DIGITS:
            parts.append(WORD_DIGITS[token])
    return "".join(parts)


def extract_phone(text: str) -> str | None:
    digits = re.sub(r"\D", "", text)
    if len(digits) < 10:
        digits = spoken_digits(text)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return None


def has_word(text: str, words: set[str]) -> bool:
    lower = text.lower()
    return any(re.search(rf"\b{re.escape(word)}\b", lower) for word in words)


def speak_slot(slot: str) -> str:
    return slot.replace("Tomorrow ", "tomorrow at ").replace(":00", "")


def is_emergency(text: str) -> bool:
    lower = text.lower()
    return any(word in lower for word in EMERGENCY)


def match_slot(text: str, slots: list[str]) -> str | None:
    lower = text.lower()
    for slot in slots:
        if slot.lower() in lower:
            return slot
    if "9" in lower or "nine" in lower or "morning" in lower:
        return next((slot for slot in slots if "9:00" in slot), None)
    if "11" in lower or "eleven" in lower:
        return next((slot for slot in slots if "11:00" in slot), None)
    if re.search(r"\b2\b", lower) or "two" in lower or "afternoon" in lower:
        return next((slot for slot in slots if "2:00" in slot), None)
    if re.search(r"\b4\b", lower) or "four" in lower or "evening" in lower:
        return next((slot for slot in slots if "4:00" in slot), None)
    if lower in {"1", "first"} and slots:
        return slots[0]
    return None


class CallSession:
    def __init__(self) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.started_at = utcnow()
        self.ended_at: str | None = None
        self.status = "active"
        self.step = "name"
        self.intake: dict[str, str] = {}
        self.transcript: list[dict[str, str]] = []
        self.latency: list[dict[str, Any]] = []
        self.source = "browser"
        self.caller_id = ""
        self.caller_sid = ""
        self.updated_at = self.started_at
        self._say("Hi, this is the after-hours plumbing desk. Can I get your name?")

    @classmethod
    def restore(cls, data: dict[str, Any]) -> "CallSession":
        session = cls.__new__(cls)
        session.id = data["id"]
        session.started_at = data["started_at"]
        session.ended_at = data.get("ended_at")
        session.status = data["status"]
        session.step = data.get("step") or ("done" if data["status"] != "active" else "name")
        session.intake = dict(data.get("intake") or {})
        session.transcript = list(data.get("transcript") or [])
        session.latency = list(data.get("latency") or [])
        session.source = data.get("source") or "browser"
        session.caller_id = data.get("caller_id") or ""
        session.caller_sid = data.get("caller_sid") or ""
        session.updated_at = data.get("updated_at") or data.get("started_at")
        return session

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "status": self.status,
            "step": self.step,
            "intake": self.intake,
            "transcript": self.transcript,
            "latency": self.latency,
            "source": self.source,
            "caller_id": self.caller_id,
            "caller_sid": self.caller_sid,
            "updated_at": self.updated_at,
            "reply": self.transcript[-1]["text"] if self.transcript else "",
        }

    def hear(self, text: str) -> dict[str, Any]:
        started = time.perf_counter()
        heard = normalize(text)
        if not heard:
            self._say("Sorry, I didn't catch that. Could you say it again?")
            return self._finish_turn(started)
        self.transcript.append({"role": "caller", "text": heard})
        if self.status != "active":
            self._say("This call is already finished. Start a new call if you need another booking.")
            return self._finish_turn(started)
        if self._maybe_go_back(heard):
            save_call(self.snapshot())
            return self._finish_turn(started)
        if self.step in {"slot", "confirm"} and is_emergency(heard):
            self._transfer(heard)
            save_call(self.snapshot())
            return self._finish_turn(started)
        handler = getattr(self, f"_step_{self.step}")
        handler(heard)
        save_call(self.snapshot())
        return self._finish_turn(started)

    def hang_up(self) -> dict[str, Any]:
        started = time.perf_counter()
        if self.status != "active":
            return self.snapshot()
        if self.intake:
            who = self.intake.get("name") or "Unknown caller"
            phone = self.intake.get("phone") or "no callback yet"
            add_message(self.id, "abandoned", f"Call ended early for {who}. Callback {phone}.")
        self._close("abandoned")
        self._say("This call is ended. Start a new call when the next caller is ready.")
        save_call(self.snapshot())
        return self._finish_turn(started)

    def _maybe_go_back(self, text: str) -> bool:
        lower = text.lower()
        if not any(phrase in lower for phrase in BACK):
            return False
        if self.step == "name":
            self._say("We're just getting started. Who am I speaking with?")
            return True
        index = STEP_ORDER.index(self.step)
        previous = STEP_ORDER[index - 1]
        field = {"name": "name", "phone": "phone", "address": "address", "issue": "issue", "slot": "slot"}.get(previous)
        if field:
            self.intake.pop(field, None)
        if previous == "slot":
            self.intake.pop("slot", None)
        self.step = previous
        if previous == "slot":
            offered = ", ".join(speak_slot(slot) for slot in available_slots()) or "no remaining times"
            self._say(f"No problem. I can book {offered}. Which time works for you?")
        else:
            self._say(f"No problem. {STEP_PROMPTS[previous]}")
        return True

    def _transfer(self, text: str) -> None:
        self.intake["emergency"] = "yes"
        self.intake["issue"] = self.intake.get("issue") or text
        add_message(
            self.id,
            "transfer",
            f"Emergency from {self.intake['name']} at {self.intake['address']}: {text}. Call {self.intake['phone']}.",
        )
        self._close("transferred")
        self._say("That sounds urgent. I'm transferring you to the on-call plumber now. Please stay on the line.")

    def _finish_turn(self, started: float) -> dict[str, Any]:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        self.latency.append({"turn": len(self.latency) + 1, "ms": elapsed_ms})
        save_call(self.snapshot())
        payload = self.snapshot()
        payload["turn_ms"] = elapsed_ms
        return payload

    def _say(self, text: str) -> None:
        self.updated_at = utcnow()
        self.transcript.append({"role": "agent", "text": text})

    def _close(self, status: str) -> None:
        self.status = status
        self.ended_at = utcnow()
        self.updated_at = self.ended_at
        self.step = "done"

    def _step_name(self, text: str) -> None:
        name = clean_name(text)
        if len(name) < 2:
            self._say("Sorry, I still need a name. Who am I speaking with?")
            return
        self.intake["name"] = name
        text = name
        self.step = "phone"
        self._say(f"Thanks, {text}. What's the best number to call you back?")

    def _step_phone(self, text: str) -> None:
        phone = extract_phone(text)
        if not phone:
            self._say("I need a 10-digit callback number. Could you say it again?")
            return
        self.intake["phone"] = phone
        self.step = "address"
        self._say("Got it. What's the service address?")

    def _step_address(self, text: str) -> None:
        if len(text) < 6:
            self._say("I need the street address. Where should the plumber go?")
            return
        self.intake["address"] = text
        self.step = "issue"
        self._say("Thanks. What's going on with the plumbing?")

    def _step_issue(self, text: str) -> None:
        self.intake["issue"] = text
        if is_emergency(text):
            self._transfer(text)
            return
        slots = available_slots()
        if not slots:
            add_message(
                self.id,
                "callback",
                f"No open slots for {self.intake['name']} at {self.intake['address']}. Call {self.intake['phone']}.",
            )
            self._close("callback")
            self._say("All of tomorrow's times are taken. I've asked the shop to call you back.")
            return
        self.step = "slot"
        offered = ", ".join(speak_slot(slot) for slot in slots)
        self._say(f"I can book {offered}. Which time works for you?")

    def _step_slot(self, text: str) -> None:
        slots = available_slots()
        slot = match_slot(text, slots)
        if not slot:
            self._say("I didn't catch a time I can book. Please pick one of the times I offered.")
            return
        self.intake["slot"] = slot
        self.step = "confirm"
        self._say(
            f"Just to confirm: {self.intake['name']}, {self.intake['issue']}, at {self.intake['address']}, {speak_slot(slot)}. Should I book that?"
        )

    def _step_confirm(self, text: str) -> None:
        if has_word(text, NO) and not has_word(text, YES):
            self.step = "slot"
            offered = ", ".join(speak_slot(slot) for slot in available_slots())
            self._say(f"No problem. I can book {offered}. Which time works for you?")
            return
        if not has_word(text, YES):
            self._say("Please say yes to book, or no to pick another time.")
            return
        try:
            booking = create_booking(self.id, self.intake)
        except ValueError:
            self.step = "slot"
            offered = ", ".join(speak_slot(slot) for slot in available_slots()) or "no remaining times"
            self._say(f"That time was just taken. I can book {offered}. Which time works for you?")
            return
        add_message(
            self.id,
            "booking",
            (
                f"Booked {booking['customer_name']} for {booking['slot']}. "
                f"{booking['issue']} at {booking['address']}. Call {booking['phone']}."
            ),
        )
        self._close("booked")
        self._say(f"You're booked for {speak_slot(booking['slot'])}. The shop has the details. Thanks for calling.")
