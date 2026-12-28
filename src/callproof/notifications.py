from __future__ import annotations

import logging
import smtplib
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import quote

import httpx

from callproof.config import env
from callproof.store import connect, utcnow

log = logging.getLogger("callproof")
_delivery_lock = threading.Lock()
_account_cache: dict[str, tuple[float, str]] = {}
MAX_ATTEMPTS = 4


def channels() -> list[str]:
    result = []
    if env("SMTP_HOST") and env("ALERT_EMAIL") and (env("SMTP_FROM") or env("SMTP_USER")):
        result.append("email")
    if env("NTFY_TOPIC"):
        result.append("ntfy")
    if (
        env("CALLPROOF_SMS_ALERTS").lower() in {"1", "true", "yes"}
        and env("TWILIO_ACCOUNT_SID")
        and env("TWILIO_AUTH_TOKEN")
        and env("TWILIO_PHONE_NUMBER")
        and env("ONCALL_PHONE_NUMBER")
    ):
        result.append("sms")
    return result


def enqueue(conn: sqlite3.Connection, message_id: int, call_id: str, kind: str) -> bool:
    if kind not in {"transfer", "callback", "abandoned"}:
        return False
    configured = channels()
    if not configured:
        return False
    call = conn.execute("SELECT source FROM calls WHERE id = ?", (call_id,)).fetchone()
    if not call or call["source"] != "phone":
        return False
    now = utcnow()
    for channel in configured:
        conn.execute(
            """
            INSERT OR IGNORE INTO notifications(message_id, channel, status, attempts, next_attempt, updated_at)
            VALUES (?, ?, 'pending', 0, ?, ?)
            """,
            (message_id, channel, now, now),
        )
    return True


def twilio_auth() -> tuple[str, str]:
    return env("TWILIO_ACCOUNT_SID"), env("TWILIO_AUTH_TOKEN")


def twilio_account_type() -> str:
    sid, token = twilio_auth()
    if not sid or not token:
        return "unknown"
    cached = _account_cache.get(sid)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    try:
        response = httpx.get(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json",
            auth=(sid, token),
            timeout=4.0,
        )
        response.raise_for_status()
        kind = str(response.json().get("type") or "unknown")
        ttl = 3600
    except Exception as exc:
        log.warning("Could not check Twilio account type: %s", type(exc).__name__)
        kind = "unknown"
        ttl = 60
    _account_cache[sid] = (time.monotonic() + ttl, kind)
    return kind


def transfers_enabled() -> bool:
    if not env("ONCALL_PHONE_NUMBER"):
        return False
    mode = (env("CALLPROOF_TRANSFERS") or "auto").lower()
    if mode == "enabled":
        return True
    if mode == "disabled":
        return False
    return twilio_account_type().lower() == "full"


def send(channel: str, kind: str, body: str) -> None:
    urgent = kind == "transfer"
    subject = "CallProof: urgent plumbing call" if urgent else "CallProof: customer callback needed"
    if channel == "email":
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = env("SMTP_FROM") or env("SMTP_USER")
        message["To"] = env("ALERT_EMAIL")
        message.set_content(body)
        port = int(env("SMTP_PORT") or "587")
        if port == 465:
            client = smtplib.SMTP_SSL(env("SMTP_HOST"), port, timeout=10)
        else:
            client = smtplib.SMTP(env("SMTP_HOST"), port, timeout=10)
        with client:
            if port != 465:
                client.starttls()
            if env("SMTP_USER"):
                client.login(env("SMTP_USER"), env("SMTP_PASSWORD"))
            client.send_message(message)
    elif channel == "ntfy":
        server = (env("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
        headers = {
            "Title": subject,
            "Priority": "urgent" if urgent else "default",
            "Tags": "warning" if urgent else "telephone_receiver",
        }
        if env("NTFY_TOKEN"):
            headers["Authorization"] = f"Bearer {env('NTFY_TOKEN')}"
        # Public ntfy topics can be read by anyone who knows the topic name.
        text = "Open the CallProof inbox to see the customer details and call them back."
        response = httpx.post(
            f"{server}/{quote(env('NTFY_TOPIC'), safe='')}",
            content=text.encode("utf-8"),
            headers=headers,
            timeout=10,
        )
        response.raise_for_status()
    elif channel == "sms":
        sid = env("TWILIO_ACCOUNT_SID")
        response = httpx.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            auth=twilio_auth(),
            data={
                "From": env("TWILIO_PHONE_NUMBER"),
                "To": env("ONCALL_PHONE_NUMBER"),
                "Body": f"{subject}. {body}"[:1000],
            },
            timeout=10,
        )
        response.raise_for_status()
    else:
        raise ValueError("Unknown notification channel.")


def deliver_pending() -> None:
    if not _delivery_lock.acquire(blocking=False):
        return
    try:
        conn = connect()
        try:
            rows = conn.execute(
                """
                SELECT n.*, m.kind, m.body, m.handled
                FROM notifications n JOIN messages m ON m.id = n.message_id
                WHERE n.status = 'pending' AND n.next_attempt <= ?
                ORDER BY n.id
                """,
                (utcnow(),),
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            attempts = row["attempts"] + 1
            error = ""
            if row["handled"]:
                status = "skipped"
            else:
                try:
                    send(row["channel"], row["kind"], row["body"])
                    status = "sent"
                except Exception as exc:
                    error = type(exc).__name__
                    if isinstance(exc, httpx.HTTPStatusError):
                        error += f" ({exc.response.status_code})"
                    status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
                    log.warning("Notification %s via %s failed: %s", row["id"], row["channel"], error)
            next_attempt = (
                datetime.now(timezone.utc) + timedelta(seconds=30 * (2 ** (attempts - 1)))
            ).replace(microsecond=0).isoformat()
            conn = connect()
            try:
                conn.execute(
                    """
                    UPDATE notifications
                    SET status = ?, attempts = ?, next_attempt = ?, last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, attempts, next_attempt, error, utcnow(), row["id"]),
                )
                conn.commit()
            finally:
                conn.close()
    finally:
        _delivery_lock.release()


def kick() -> None:
    def run() -> None:
        try:
            deliver_pending()
        except Exception:
            log.exception("Notification delivery stopped unexpectedly.")

    threading.Thread(target=run, name="callproof-notify", daemon=True).start()
