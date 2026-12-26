from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
DB = DATA / "callproof.db"


def db_path() -> Path:
    override = os.environ.get("CALLPROOF_DB")
    return Path(override) if override else DB


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _ensure_column(conn: sqlite3.Connection, table: str, name: str, ddl: str) -> None:
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if name not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS calls (
            id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            status TEXT NOT NULL,
            step TEXT NOT NULL DEFAULT 'name',
            intake_json TEXT NOT NULL,
            transcript_json TEXT NOT NULL,
            latency_json TEXT NOT NULL
        )
        """
    )
    _ensure_column(conn, "calls", "step", "step TEXT NOT NULL DEFAULT 'name'")
    _ensure_column(conn, "calls", "source", "source TEXT NOT NULL DEFAULT 'browser'")
    _ensure_column(conn, "calls", "caller_id", "caller_id TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "calls", "caller_sid", "caller_sid TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "calls", "updated_at", "updated_at TEXT")
    conn.execute("UPDATE calls SET step = 'done' WHERE status != 'active' AND (step IS NULL OR step = 'name')")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            call_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            issue TEXT NOT NULL,
            slot TEXT NOT NULL,
            status TEXT NOT NULL
        )
        """
    )
    _ensure_column(conn, "bookings", "notes", "notes TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "bookings", "updated_at", "updated_at TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            call_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            kind TEXT NOT NULL,
            body TEXT NOT NULL
        )
        """
    )
    _ensure_column(conn, "messages", "handled", "handled INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    return conn


def save_call(call: dict[str, Any]) -> None:
    conn = connect()
    conn.execute(
        """
        INSERT INTO calls(id, started_at, ended_at, status, step, source, caller_id, caller_sid, updated_at, intake_json, transcript_json, latency_json)
        VALUES (:id, :started_at, :ended_at, :status, :step, :source, :caller_id, :caller_sid, :updated_at, :intake_json, :transcript_json, :latency_json)
        ON CONFLICT(id) DO UPDATE SET
            ended_at = excluded.ended_at,
            status = excluded.status,
            step = excluded.step,
            source = excluded.source,
            caller_id = excluded.caller_id,
            caller_sid = excluded.caller_sid,
            updated_at = excluded.updated_at,
            intake_json = excluded.intake_json,
            transcript_json = excluded.transcript_json,
            latency_json = excluded.latency_json
        """,
        {
            "id": call["id"],
            "started_at": call["started_at"],
            "ended_at": call.get("ended_at"),
            "status": call["status"],
            "step": call.get("step") or "name",
            "source": call.get("source") or "browser",
            "caller_id": call.get("caller_id") or "",
            "caller_sid": call.get("caller_sid") or "",
            "updated_at": call.get("updated_at") or utcnow(),
            "intake_json": json.dumps(call["intake"]),
            "transcript_json": json.dumps(call["transcript"]),
            "latency_json": json.dumps(call["latency"]),
        },
    )
    conn.commit()
    conn.close()


def create_booking(call_id: str, intake: dict[str, str]) -> dict[str, Any]:
    conn = connect()
    existing = conn.execute("SELECT * FROM bookings WHERE call_id = ?", (call_id,)).fetchone()
    if existing:
        conn.close()
        return dict(existing)
    taken = conn.execute(
        "SELECT id FROM bookings WHERE slot = ? AND status = 'booked'",
        (intake["slot"],),
    ).fetchone()
    if taken:
        conn.close()
        raise ValueError("That time is already booked.")
    now = utcnow()
    conn.execute(
        """
        INSERT INTO bookings(call_id, created_at, customer_name, phone, address, issue, slot, status, notes, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'booked', '', ?)
        """,
        (
            call_id,
            now,
            intake["name"],
            intake["phone"],
            intake["address"],
            intake["issue"],
            intake["slot"],
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM bookings WHERE call_id = ?", (call_id,)).fetchone()
    conn.close()
    return dict(row)


def get_booking(booking_id: int) -> dict[str, Any] | None:
    conn = connect()
    row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def cancel_booking(booking_id: int) -> dict[str, Any]:
    conn = connect()
    row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError("Booking not found.")
    if row["status"] != "booked":
        conn.close()
        raise ValueError("That booking is already closed.")
    now = utcnow()
    conn.execute(
        "UPDATE bookings SET status = 'cancelled', updated_at = ? WHERE id = ?",
        (now, booking_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    conn.close()
    return dict(updated)


def reschedule_booking(booking_id: int, slot: str) -> dict[str, Any]:
    conn = connect()
    row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError("Booking not found.")
    if row["status"] != "booked":
        conn.close()
        raise ValueError("Only an open booking can be moved.")
    if row["slot"] == slot:
        conn.close()
        return dict(row)
    taken = conn.execute(
        "SELECT id FROM bookings WHERE slot = ? AND status = 'booked' AND id != ?",
        (slot, booking_id),
    ).fetchone()
    if taken:
        conn.close()
        raise ValueError("That time is already booked.")
    now = utcnow()
    conn.execute(
        "UPDATE bookings SET slot = ?, updated_at = ? WHERE id = ?",
        (slot, now, booking_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    conn.close()
    return dict(updated)


def save_booking_notes(booking_id: int, notes: str) -> dict[str, Any]:
    conn = connect()
    row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError("Booking not found.")
    now = utcnow()
    conn.execute(
        "UPDATE bookings SET notes = ?, updated_at = ? WHERE id = ?",
        (notes.strip(), now, booking_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    conn.close()
    return dict(updated)


def add_message(call_id: str, kind: str, body: str) -> dict[str, Any]:
    conn = connect()
    conn.execute(
        "INSERT INTO messages(call_id, created_at, kind, body, handled) VALUES (?, ?, ?, ?, 0)",
        (call_id, utcnow(), kind, body),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return dict(row)


def mark_message(message_id: int, handled: bool = True) -> dict[str, Any]:
    conn = connect()
    row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
    if not row:
        conn.close()
        raise KeyError("Message not found.")
    conn.execute("UPDATE messages SET handled = ? WHERE id = ?", (1 if handled else 0, message_id))
    conn.commit()
    updated = dict(conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone())
    conn.close()
    updated["handled"] = bool(updated.get("handled"))
    return updated


def list_bookings() -> list[dict[str, Any]]:
    conn = connect()
    rows = [dict(row) for row in conn.execute("SELECT * FROM bookings ORDER BY id DESC")]
    conn.close()
    return rows


def list_messages() -> list[dict[str, Any]]:
    conn = connect()
    rows = [dict(row) for row in conn.execute("SELECT * FROM messages ORDER BY id DESC")]
    conn.close()
    for row in rows:
        row["handled"] = bool(row.get("handled"))
    return rows


def _call_from_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["intake"] = json.loads(item.pop("intake_json"))
    item["transcript"] = json.loads(item.pop("transcript_json"))
    item["latency"] = json.loads(item.pop("latency_json"))
    item.setdefault("step", "done" if item.get("status") != "active" else "name")
    item.setdefault("source", "browser")
    item.setdefault("caller_id", "")
    item.setdefault("caller_sid", "")
    item["reply"] = item["transcript"][-1]["text"] if item["transcript"] else ""
    return item


def get_call(call_id: str) -> dict[str, Any] | None:
    conn = connect()
    row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
    conn.close()
    return _call_from_row(row) if row else None


def list_calls() -> list[dict[str, Any]]:
    conn = connect()
    rows = [_call_from_row(row) for row in conn.execute("SELECT * FROM calls ORDER BY started_at DESC")]
    conn.close()
    return rows


def get_call_by_sid(call_sid: str) -> dict[str, Any] | None:
    if not call_sid:
        return None
    conn = connect()
    row = conn.execute("SELECT * FROM calls WHERE caller_sid = ?", (call_sid,)).fetchone()
    conn.close()
    return _call_from_row(row) if row else None


def booked_slots() -> set[str]:
    conn = connect()
    rows = conn.execute("SELECT slot FROM bookings WHERE status = 'booked'").fetchall()
    conn.close()
    return {row["slot"] for row in rows}


def search_records(query: str) -> dict[str, list[dict[str, Any]]]:
    needle = f"%{query.strip()}%"
    if not query.strip():
        return {"calls": [], "bookings": [], "messages": []}
    conn = connect()
    calls = [
        _call_from_row(row)
        for row in conn.execute(
            """
            SELECT * FROM calls
            WHERE id LIKE ? OR intake_json LIKE ? OR transcript_json LIKE ?
            ORDER BY started_at DESC
            """,
            (needle, needle, needle),
        )
    ]
    bookings = [
        dict(row)
        for row in conn.execute(
            """
            SELECT * FROM bookings
            WHERE customer_name LIKE ? OR phone LIKE ? OR address LIKE ? OR issue LIKE ? OR slot LIKE ? OR notes LIKE ?
            ORDER BY id DESC
            """,
            (needle, needle, needle, needle, needle, needle),
        )
    ]
    messages = [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM messages WHERE body LIKE ? OR kind LIKE ? OR call_id LIKE ? ORDER BY id DESC",
            (needle, needle, needle),
        )
    ]
    conn.close()
    for row in messages:
        row["handled"] = bool(row.get("handled"))
    return {"calls": calls, "bookings": bookings, "messages": messages}


def bookings_csv() -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "created_at", "status", "slot", "customer_name", "phone", "address", "issue", "notes", "call_id"])
    for row in list_bookings():
        writer.writerow(
            [
                row["id"],
                row["created_at"],
                row["status"],
                row["slot"],
                row["customer_name"],
                row["phone"],
                row["address"],
                row["issue"],
                row.get("notes") or "",
                row["call_id"],
            ]
        )
    return buffer.getvalue()


def messages_csv() -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "created_at", "kind", "handled", "call_id", "body"])
    for row in list_messages():
        writer.writerow(
            [
                row["id"],
                row["created_at"],
                row["kind"],
                "yes" if row.get("handled") else "no",
                row["call_id"],
                row["body"],
            ]
        )
    return buffer.getvalue()
