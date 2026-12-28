from __future__ import annotations

import re
import time
import uuid
from datetime import date, timedelta
from typing import Any

from callproof import schedule
from callproof.schedule import all_slots, day_label, display_slot, parse_slot, speak_slot
from callproof.store import add_message, booked_slots, create_booking, save_call, utcnow

EMERGENCY_RE = re.compile(
    r"\b(?:emergency|emergencies|flood(?:s|ed|ing)?|burst(?:ing)?|gas|"
    r"sewage|no heat|sparking|overflow(?:s|ed|ing)?)\b",
    re.IGNORECASE,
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
    "emergency_phone": "What's a 10-digit number the plumber can use to call you back?",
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
HOUR_TIMES = {9: "9:00 AM", 11: "11:00 AM", 2: "2:00 PM", 4: "4:00 PM", 14: "2:00 PM", 16: "4:00 PM"}
MAX_SILENCES = 3
MAX_FAILURES = 4
END_PHRASES = {"goodbye", "good bye", "bye", "hang up", "end the call", "end call", "cancel the call", "stop the call"}
REPEAT_PHRASES = (
    "repeat", "say that again", "say it again", "what times", "which times",
    "what are the times", "available times", "what do you have", "pardon",
)


class _Slots:
    """Current bookable slots, recalculated so the list changes at midnight."""

    def __iter__(self):
        return iter(all_slots())

    def __contains__(self, value):
        return value in all_slots()

    def __len__(self):
        return len(all_slots())

    def __getitem__(self, index):
        return all_slots()[index]


SLOTS = _Slots()


def available_slots() -> list[str]:
    taken = booked_slots()
    return [slot for slot in SLOTS if slot not in taken]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


NAME_PREFIX = re.compile(
    r"^(?:(?:hi|hello|hey|um|uh)[,.\s]+)*(?:my name is|my name's|the name is|this is|i am|i'm|it's|it is|call me)[\s.,]*",
    re.IGNORECASE,
)


def clean_name(text: str) -> str:
    value = normalize(text).replace("’", "'")
    value = NAME_PREFIX.sub("", value).strip(" .,!?")
    lower = value.lower()
    if lower in {
        "my name", "my name is", "my name's", "this is", "i am", "i'm", "it's",
        "hello", "hi", "hey", "um", "uh", "yes", "no", "what", "okay", "ok",
    }:
        return ""
    if re.search(r"\d", value) or not re.search(r"[^\W\d_]", value):
        return ""
    return value


def spoken_digits(text: str) -> str:
    tokens = re.findall(r"[a-z]+|\d+", (text or "").lower())
    parts: list[str] = []
    multiplier = 1
    for token in tokens:
        if token in {"double", "triple"}:
            multiplier = 2 if token == "double" else 3
            continue
        digit = token if token.isdigit() else WORD_DIGITS.get(token)
        if digit is not None:
            parts.append(digit * multiplier)
        multiplier = 1
    return "".join(parts)


def format_phone(digits: str) -> str | None:
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return None


def extract_phone(text: str) -> str | None:
    return format_phone(spoken_digits(text))


def has_word(text: str, words: set[str]) -> bool:
    lower = text.lower()
    return any(re.search(rf"\b{re.escape(word)}\b", lower) for word in words)


def is_emergency(text: str) -> bool:
    lower = text.lower().replace("’", "'")
    for match in EMERGENCY_RE.finditer(lower):
        before = lower[max(0, match.start() - 35):match.start()]
        if re.search(r"(?:\bnot|\bno|\bisn't|\bis not|\bwithout)(?:\s+(?:a|an|any|the))?\s*$", before):
            continue
        return True
    return False


def slots_on(slots: list[str], day: date) -> list[str]:
    return [slot for slot in slots if (parse_slot(slot) or (None,))[0] == day]


def offer_text(slots: list[str], preferred: date | None = None) -> str:
    if not slots:
        return "There are no open times."
    days = list(dict.fromkeys(parse_slot(slot)[0] for slot in slots if parse_slot(slot)))
    day = preferred if preferred in days else days[0]
    chosen = slots_on(slots, day)
    times = [parse_slot(slot)[1].replace(":00", "") for slot in chosen]
    joined = times[0] if len(times) == 1 else ", ".join(times[:-1]) + " or " + times[-1]
    if day == schedule.now().date() + timedelta(days=1):
        label = f"tomorrow, {day_label(day)},"
    else:
        label = f"on {day_label(day)}"
    text = f"I can book {label} at {joined}."
    if any(other != day for other in days):
        text += " You can also ask for another day this week."
    return text


def requested_day(text: str) -> tuple[date | None, str, bool]:
    """Return the requested date, the remaining text, and whether a date was invalid."""
    lower = text.lower().replace("a.m.", "am").replace("p.m.", "pm")
    today = schedule.now().date()
    found: date | None = None
    invalid = False

    def take(pattern: str) -> re.Match | None:
        nonlocal lower
        match = re.search(pattern, lower)
        if match:
            lower = lower[:match.start()] + " " + lower[match.end():]
        return match

    match = take(r"\b\d{4}-\d{2}-\d{2}\b")
    if match:
        try:
            found = date.fromisoformat(match.group(0))
        except ValueError:
            invalid = True
        return found, lower, invalid

    month_pattern = "|".join(
        sorted({*schedule.MONTHS, *(month[:3] for month in schedule.MONTHS), "sept"}, key=len, reverse=True)
    )
    match = take(rf"\b({month_pattern})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}})\b)?")
    month_name = ""
    day_number = 0
    year = None
    if match:
        month_name, day_number = match.group(1), int(match.group(2))
        year = int(match.group(3)) if match.group(3) else None
    else:
        match = take(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({month_pattern})\b")
        if match:
            day_number, month_name = int(match.group(1)), match.group(2)
    if month_name:
        month = next(i + 1 for i, name in enumerate(schedule.MONTHS) if name.startswith(month_name[:3]))
        try:
            found = date(year or today.year, month, day_number)
            if year is None and found < today - timedelta(days=60):
                found = date(today.year + 1, month, day_number)
        except ValueError:
            invalid = True
        # A weekday may accompany the date; remove it without changing the date.
        take(r"\b(?:" + "|".join(schedule.WEEKDAYS) + r")\b")
        return found, lower, invalid

    match = take(r"(?<!\d)(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?!\d)")
    if match:
        try:
            found = date(int(match.group(3) or today.year), int(match.group(1)), int(match.group(2)))
        except ValueError:
            invalid = True
        return found, lower, invalid

    if take(r"\bday after tomorrow\b"):
        return today + timedelta(days=2), lower, False
    if take(r"\btomorrow\b"):
        return today + timedelta(days=1), lower, False
    if take(r"\btoday\b|\btonight\b"):
        return today, lower, False
    match = take(r"\b(" + "|".join(schedule.WEEKDAYS) + r")\b")
    if match:
        weekday = schedule.WEEKDAYS.index(match.group(1))
        offset = (weekday - today.weekday()) % 7 or 7
        return today + timedelta(days=offset), lower, False
    return None, lower, False


def requested_time(text: str) -> tuple[int | None, int, str]:
    lower = text.lower()
    words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
        "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
        "noon": 12,
    }
    for word, number in words.items():
        lower = re.sub(rf"\b{word}\b", str(number), lower)
    match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|o'clock)?\b", lower)
    if not match:
        return None, 0, ""
    period = match.group(3) or ""
    return int(match.group(1)), int(match.group(2) or 0), period


def match_slot(text: str, slots: list[str], preferred: date | None = None) -> str | None:
    lower = normalize(text).lower()
    for slot in slots:
        if slot.lower() == lower:
            return slot
    day, rest, invalid = requested_day(lower)
    if invalid:
        return None
    candidates = slots_on(slots, day) if day else slots
    if not candidates:
        return None

    if re.search(r"\b(earliest|soonest|first available|as soon as possible)\b", rest):
        return candidates[0]

    ordinal = re.search(r"\b(first|second|third|fourth|last)\s+(?:one|option|time|slot)\b", rest)
    if ordinal or rest.strip(" .!?") == "first":
        name = ordinal.group(1) if ordinal else "first"
        if not day:
            first_day = preferred if preferred and slots_on(slots, preferred) else parse_slot(slots[0])[0]
            candidates = slots_on(slots, first_day)
        index = {"first": 0, "second": 1, "third": 2, "fourth": 3, "last": -1}[name]
        if index < len(candidates):
            return candidates[index]
        return None

    hour, minute, period = requested_time(rest)
    if hour is not None:
        if minute != 0:
            return None
        time_value = HOUR_TIMES.get(hour)
        if not time_value:
            return None
        if period in {"am", "pm"} and not time_value.lower().endswith(period):
            return None
        matches = [slot for slot in candidates if parse_slot(slot)[1] == time_value]
    elif "morning" in rest:
        matches = [slot for slot in candidates if parse_slot(slot)[1].endswith("AM")]
    elif "afternoon" in rest or "evening" in rest:
        matches = [slot for slot in candidates if parse_slot(slot)[1].endswith("PM")]
    else:
        return None

    if day:
        return matches[0] if matches else None

    # Without a named day, use the day the caller was just offered.
    target = preferred
    if target is None and slots:
        target = parse_slot(slots[0])[0]
    return next((slot for slot in matches if parse_slot(slot)[0] == target), None)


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
        self.state: dict[str, Any] = {}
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
        session.state = dict(data.get("state") or {})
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
            "state": self.state,
            "reply": self.transcript[-1]["text"] if self.transcript else "",
        }

    def hear(self, text: str) -> dict[str, Any]:
        started = time.perf_counter()
        heard = normalize(text)
        if not heard:
            return self.silence()
        self.transcript.append({"role": "caller", "text": heard})
        if self.status != "active":
            self._say("This call is already finished. Start a new call if you need another booking.")
            return self._finish_turn(started)

        self.state["silences"] = 0
        lower = heard.lower().replace("’", "'").strip(" .!?")
        if lower in END_PHRASES:
            return self.hang_up()

        if self.step != "emergency_phone" and is_emergency(heard):
            self._transfer(heard)
            return self._finish_turn(started)

        if self.step == "emergency_phone":
            self._step_emergency_phone(heard)
            return self._finish_turn(started)

        if any(phrase in lower for phrase in REPEAT_PHRASES) and self.step != "issue":
            self._say(self._current_prompt())
            return self._finish_turn(started)

        if lower in {"call me back", "leave a message", "i want a callback", "have someone call me", "talk to a person", "speak to a person", "representative"}:
            self._callback("Caller asked for a callback.", "I've left a message for the shop to call you back.")
            return self._finish_turn(started)

        if self._maybe_go_back(heard):
            self.state["failures"] = 0
            return self._finish_turn(started)

        before = (self.step, dict(self.intake), self.state.get("phone_digits"), self.state.get("day"))
        getattr(self, f"_step_{self.step}")(heard)
        after = (self.step, dict(self.intake), self.state.get("phone_digits"), self.state.get("day"))
        if self.status == "active" and before == after:
            self.state["failures"] = int(self.state.get("failures", 0)) + 1
            if self.state["failures"] >= MAX_FAILURES:
                self._callback(
                    "The desk could not complete the intake.",
                    "I'm sorry we're having trouble with this. I've left a message for the shop to follow up.",
                )
        else:
            self.state["failures"] = 0
        return self._finish_turn(started)

    def silence(self) -> dict[str, Any]:
        started = time.perf_counter()
        if self.status != "active":
            return self.snapshot()
        count = int(self.state.get("silences", 0)) + 1
        self.state["silences"] = count
        if count >= MAX_SILENCES:
            if self.step == "emergency_phone":
                self._close("transferred")
                self._say("I've recorded the emergency for the shop. If anyone is in immediate danger, call 911. Goodbye.")
            else:
                self._callback(
                    "Caller stopped responding.",
                    "I haven't heard a response, so I'll end the call. Please call again if you still need help. Goodbye.",
                )
        else:
            self._say(f"Sorry, I didn't catch that. {self._current_prompt()}")
        return self._finish_turn(started)

    def hang_up(self) -> dict[str, Any]:
        started = time.perf_counter()
        if self.status != "active":
            return self.snapshot()
        if self.step == "emergency_phone":
            self._close("transferred")
            self._say("This call is ended. The emergency is saved in the inbox.")
        else:
            if self.intake or (self.source == "phone" and self.caller_id):
                who = self.intake.get("name") or "Unknown caller"
                phone = self._callback_number()
                add_message(self.id, "abandoned", f"Call ended early for {who}. Callback {phone}.")
            self._close("abandoned")
            self._say("This call is ended. Start a new call when the next caller is ready.")
        return self._finish_turn(started)

    def _callback_number(self) -> str:
        return self.intake.get("phone") or extract_phone(self.caller_id) or "no callback yet"

    def _callback(self, reason: str, reply: str) -> None:
        who = self.intake.get("name") or "Unknown caller"
        details = [f"{reason} {who}. Callback {self._callback_number()}."]
        if self.intake.get("address"):
            details.append(f"Address: {self.intake['address']}.")
        if self.intake.get("issue"):
            details.append(f"Issue: {self.intake['issue']}.")
        add_message(self.id, "callback", " ".join(details))
        self._close("callback")
        if self._callback_number() == "no callback yet" and "call you back" in reply:
            reply = "I've left a message for the shop. I don't have your callback number, so please call again if you need help."
        self._say(reply)

    def _preferred_day(self) -> date | None:
        value = self.state.get("day")
        if value:
            try:
                return date.fromisoformat(value)
            except ValueError:
                return None
        return None

    def _offer(self) -> str:
        slots = available_slots()
        preferred = self._preferred_day()
        if slots and (not preferred or not slots_on(slots, preferred)):
            preferred = parse_slot(slots[0])[0]
        if preferred:
            self.state["day"] = preferred.isoformat()
        return offer_text(slots, preferred)

    def _phone_prompt(self) -> str:
        caller = extract_phone(self.caller_id) if self.caller_id else None
        if self.source == "phone" and caller:
            ending = " ".join(caller[-4:])
            return (
                f"Can we call you back at the number you're calling from, ending in {ending}? "
                "Say yes, or give me another 10-digit number."
            )
        if self.source == "phone":
            return "What's the best number to call you back? You can say it or enter it on your keypad."
        return STEP_PROMPTS["phone"]

    def _current_prompt(self) -> str:
        if self.step == "slot":
            return f"{self._offer()} Which time works for you?"
        if self.step == "phone":
            return self._phone_prompt()
        if self.step == "confirm":
            return self._confirmation()
        return STEP_PROMPTS.get(self.step, "Could you say that again?")

    def _confirmation(self) -> str:
        return (
            f"Just to confirm: {self.intake['name']}, {self.intake['issue']}, at {self.intake['address']}, "
            f"{speak_slot(self.intake['slot'])}. Should I book that?"
        )

    def _maybe_go_back(self, text: str) -> bool:
        lower = text.lower().replace("’", "'")
        correction = re.search(
            r"\b(?:change|correct|fix)\s+(?:my\s+|the\s+)?(name|phone(?: number)?|number|address|issue|problem|time|appointment)\b",
            lower,
        )
        if correction:
            target = {
                "name": "name", "phone": "phone", "phone number": "phone", "number": "phone",
                "address": "address", "issue": "issue", "problem": "issue",
                "time": "slot", "appointment": "slot",
            }[correction.group(1)]
            if target == "slot" and not all(self.intake.get(key) for key in ("name", "phone", "address", "issue")):
                self._say(self._current_prompt())
                return True
            self.intake.pop(target, None)
            self.state.pop("phone_digits", None)
            self.step = target
            self.state["correcting"] = True
            self._say(f"No problem. {self._current_prompt()}")
            return True
        if not any(phrase in lower for phrase in BACK):
            return False
        if self.step == "name":
            self._say("We're just getting started. Who am I speaking with?")
            return True
        index = STEP_ORDER.index(self.step)
        previous = STEP_ORDER[index - 1]
        self.intake.pop(previous, None)
        self.state.pop("phone_digits", None)
        self.step = previous
        self._say(f"No problem. {self._current_prompt()}")
        return True

    def _transfer(self, text: str) -> None:
        from callproof.notifications import transfers_enabled

        self.intake["emergency"] = "yes"
        previous = self.intake.get("issue")
        if not previous:
            self.intake["issue"] = text
        elif text != previous and not is_emergency(previous):
            self.intake["issue"] = f"{previous}. {text}"

        can_transfer = self.source == "phone" and transfers_enabled()
        self.intake["emergency_action"] = "transfer" if can_transfer else "callback"
        if not self.intake.get("phone"):
            caller = extract_phone(self.caller_id) if self.caller_id else None
            if caller:
                self.intake["phone"] = caller

        safety = "If you smell gas or anyone is in immediate danger, leave the area and call 911."
        add_message(
            self.id,
            "transfer",
            (
                f"Emergency from {self.intake.get('name') or 'Unknown caller'} "
                f"at {self.intake.get('address') or 'an unknown address'}: {text}. "
                f"Call {self._callback_number()}."
            ),
        )
        if can_transfer:
            self._close("transferred")
            self._say(f"That sounds urgent. I'm transferring you to the on-call plumber now. {safety}")
            return
        if self.source == "browser":
            self._close("transferred")
            self._say(f"That sounds urgent. I've marked this practice call as an emergency in the inbox. {safety}")
            return
        if not self.intake.get("phone"):
            self.step = "emergency_phone"
            self._say(
                f"That sounds urgent. I've recorded it for the shop. {safety} "
                f"{STEP_PROMPTS['emergency_phone']}"
            )
            return
        self._close("transferred")
        ending = " ".join(self.intake["phone"][-4:])
        self._say(
            f"That sounds urgent. I've marked this as an emergency for the shop, "
            f"and they have your callback number ending in {ending}. {safety}"
        )

    def _step_emergency_phone(self, text: str) -> None:
        phone = extract_phone(text)
        if not phone:
            self.state["failures"] = int(self.state.get("failures", 0)) + 1
            if self.state["failures"] >= 2:
                self._close("transferred")
                self._say("I've recorded the emergency, but I still don't have your number. Please call again or call 911 if you are in danger.")
            else:
                self._say(STEP_PROMPTS["emergency_phone"])
            return
        self.intake["phone"] = phone
        add_message(
            self.id,
            "transfer",
            f"Emergency callback number for {self.intake.get('name') or 'Unknown caller'}: {phone}. {self.intake.get('issue', '')}",
        )
        self._close("transferred")
        self._say("Thank you. The shop has your emergency and your callback number.")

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

    def _advance(self, following: str) -> None:
        if self.state.pop("correcting", False):
            for step in STEP_ORDER[:-1]:
                if not self.intake.get(step):
                    following = step
                    break
            else:
                following = "confirm"
        self.step = following
        if following == "confirm":
            self._say(self._confirmation())
        elif following == "slot":
            slots = available_slots()
            if not slots:
                self._callback(
                    "No open slots.",
                    "All of the available times are taken. I've asked the shop to call you back.",
                )
                return
            self._say(self._current_prompt())
        else:
            self._say(self._current_prompt())

    def _step_name(self, text: str) -> None:
        name = clean_name(text)
        if len(name) < 2:
            self._say("Sorry, I still need a name. Who am I speaking with?")
            return
        self.intake["name"] = name
        if self.state.get("correcting"):
            self._advance("phone")
            return
        self.step = "phone"
        self._say(f"Thanks, {name}. {self._phone_prompt()}")

    def _collect_phone(self, text: str) -> str | None:
        lower = text.lower()
        caller = extract_phone(self.caller_id) if self.caller_id else None
        digits = spoken_digits(text)
        if caller and not digits:
            if (
                (has_word(lower, YES) and not has_word(lower, NO))
                or "this number" in lower
                or "calling from" in lower
                or "same number" in lower
            ):
                return caller
        if re.search(r"\b(start over|start again|clear)\b", lower):
            self.state.pop("phone_digits", None)
            self._say("Okay, let's start the number again. What's your 10-digit callback number?")
            return None
        whole = format_phone(digits)
        if whole:
            self.state.pop("phone_digits", None)
            return whole
        previous = self.state.get("phone_digits", "")
        if digits:
            combined = previous + digits
            whole = format_phone(combined)
            if whole:
                self.state.pop("phone_digits", None)
                return whole
            if len(combined) < 10:
                self.state["phone_digits"] = combined
                self._say(
                    f"I have {' '.join(combined)}, which is {len(combined)} digits. "
                    "Please give me the rest, or say the full 10-digit number."
                )
                return None
        self.state.pop("phone_digits", None)
        if self.source == "phone":
            self._say("I need a 10-digit callback number. Please say it again or enter it on your keypad followed by pound.")
        else:
            self._say("I need a 10-digit callback number. Could you say it again?")
        return None

    def _step_phone(self, text: str) -> None:
        phone = self._collect_phone(text)
        if not phone:
            return
        self.intake["phone"] = phone
        if self.state.get("correcting"):
            self._advance("address")
            return
        self.step = "address"
        self._say("Got it. What's the service address?")

    def _step_address(self, text: str) -> None:
        if len(text) < 6:
            self._say("I need the street address. Where should the plumber go?")
            return
        self.intake["address"] = text
        if self.state.get("correcting"):
            self._advance("issue")
            return
        self.step = "issue"
        self._say("Thanks. What's going on with the plumbing?")

    def _step_issue(self, text: str) -> None:
        self.intake["issue"] = text
        if is_emergency(text):
            self._transfer(text)
            return
        self._advance("slot")

    def _step_slot(self, text: str) -> None:
        slots = available_slots()
        if not slots:
            self._callback("No open slots.", "All of the available times are taken. I've asked the shop to call you back.")
            return
        lower = text.lower()
        days = list(dict.fromkeys(parse_slot(slot)[0] for slot in slots))
        preferred = self._preferred_day()
        if not preferred or preferred not in days:
            preferred = days[0]
            self.state["day"] = preferred.isoformat()

        if re.search(r"\b(another day|other days?|next day|later day|different day|previous day|earlier day)\b", lower):
            index = days.index(preferred)
            if "previous" in lower or "earlier" in lower:
                index = max(0, index - 1)
            elif index + 1 < len(days):
                index += 1
            else:
                self._say(f"That's the last day with open times. {self._offer()} Which time works for you?")
                return
            self.state["day"] = days[index].isoformat()
            self._say(f"{self._offer()} Which time works for you?")
            return

        slot = match_slot(text, slots, preferred)
        day, rest, invalid = requested_day(text)
        if not slot and day and not invalid:
            day_slots = slots_on(slots, day)
            if day_slots:
                self.state["day"] = day.isoformat()
                hour, _, _ = requested_time(rest)
                prefix = "That time isn't available. " if hour is not None else ""
                self._say(f"{prefix}{offer_text(slots, day)} Which time works for you?")
                return
            self._say(f"I don't have any open times on {day_label(day)}. {self._offer()} Which time works for you?")
            return
        if not slot:
            self._say(f"I didn't catch a time I can book. {self._offer()} Which time works for you?")
            return
        self.intake["slot"] = slot
        self.state.pop("correcting", None)
        self.step = "confirm"
        self._say(self._confirmation())

    def _step_confirm(self, text: str) -> None:
        lower = text.lower()
        negative = has_word(text, NO) or bool(re.search(r"\b(don't|do not|not yet|cancel)\b", lower.replace("’", "'")))
        if negative:
            self.intake.pop("slot", None)
            self.step = "slot"
            # If the caller names a replacement time, use it directly.
            replacement = match_slot(text, available_slots(), self._preferred_day())
            if replacement:
                self._step_slot(text)
                return
            self._say(f"No problem. {self._offer()} Which time works for you?")
            return
        if not has_word(text, YES):
            self._say("Please say yes to book, or no to pick another time.")
            return
        if self.intake.get("slot") not in SLOTS:
            self.intake.pop("slot", None)
            self.step = "slot"
            self._say(f"That time is no longer available. {self._offer()} Which time works for you?")
            return
        try:
            booking = create_booking(self.id, self.intake)
        except ValueError:
            self.intake.pop("slot", None)
            if not available_slots():
                self._callback("No open slots.", "That time was just taken, and no times remain. I've asked the shop to call you back.")
                return
            self.step = "slot"
            self._say(f"That time was just taken. {self._offer()} Which time works for you?")
            return
        add_message(
            self.id,
            "booking",
            (
                f"Booked {booking['customer_name']} for {display_slot(booking['slot'])}. "
                f"{booking['issue']} at {booking['address']}. Call {booking['phone']}."
            ),
        )
        self._close("booked")
        self._say(f"You're booked for {speak_slot(booking['slot'])}. The shop has the details. Thanks for calling.")
