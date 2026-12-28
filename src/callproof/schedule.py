from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger("callproof")

TIMES = ("9:00 AM", "11:00 AM", "2:00 PM", "4:00 PM")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)


def now() -> datetime:
    name = (os.environ.get("CALLPROOF_TIMEZONE") or "").strip()
    if name:
        try:
            return datetime.now(ZoneInfo(name))
        except (ZoneInfoNotFoundError, ValueError):
            log.error("Unknown CALLPROOF_TIMEZONE %s; using the server's local time.", name)
    return datetime.now().astimezone()


def booking_days() -> int:
    try:
        value = int(os.environ.get("CALLPROOF_BOOKING_DAYS") or "7")
    except ValueError:
        value = 7
    return max(1, min(value, 30))


def closed_days() -> set[int]:
    raw = (os.environ.get("CALLPROOF_CLOSED_DAYS") or "").lower()
    names = {part.strip() for part in raw.split(",") if part.strip()}
    return {index for index, day in enumerate(WEEKDAYS) if day in names}


def make_slot(day: date, time: str) -> str:
    return f"{day.isoformat()} {time}"


def parse_slot(slot: str) -> tuple[date, str] | None:
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}) (\d{1,2}:\d{2} [AP]M)", slot or "")
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1)), match.group(2)
    except ValueError:
        return None


def slot_datetime(slot: str) -> datetime | None:
    parsed = parse_slot(slot)
    if not parsed:
        return None
    day, time = parsed
    try:
        clock = datetime.strptime(time, "%I:%M %p").time()
    except ValueError:
        return None
    return datetime.combine(day, clock)


def all_slots() -> list[str]:
    today = now().date()
    closed = closed_days()
    result: list[str] = []
    for offset in range(1, booking_days() + 1):
        day = today + timedelta(days=offset)
        if day.weekday() in closed:
            continue
        result.extend(make_slot(day, time) for time in TIMES)
    return result


def normalize_slot(slot: str) -> str:
    """Accept the spoken relative form and store a calendar date."""
    if slot.startswith("Tomorrow "):
        return make_slot(now().date() + timedelta(days=1), slot[len("Tomorrow "):])
    return slot


def day_label(day: date) -> str:
    return f"{day.strftime('%A')}, {MONTHS[day.month - 1].title()} {day.day}"


def speak_slot(slot: str) -> str:
    parsed = parse_slot(slot)
    if not parsed:
        return slot.replace("Tomorrow ", "tomorrow at ").replace(":00", "")
    day, time = parsed
    clock = time.replace(":00", "")
    today = now().date()
    if day == today + timedelta(days=1):
        return f"tomorrow, {day_label(day)}, at {clock}"
    return f"{day_label(day)} at {clock}"


def display_slot(slot: str) -> str:
    parsed = parse_slot(slot)
    if not parsed:
        return slot
    day, time = parsed
    return f"{day.strftime('%a')}, {MONTHS[day.month - 1][:3].title()} {day.day}, {time}"


def local_date(iso: str) -> date:
    try:
        value = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return now().date()
    if value.tzinfo is None:
        value = value.astimezone()
    name = (os.environ.get("CALLPROOF_TIMEZONE") or "").strip()
    if name:
        try:
            return value.astimezone(ZoneInfo(name)).date()
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return value.astimezone().date()
