from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

import httpx

from callproof import notifications
from callproof.config import env
from callproof.engine import CallSession
from callproof.phone import CALL_LOCK, ENDED, PHONE_SESSIONS, audio_folder
from callproof.store import backup_database, connect, db_path

log = logging.getLogger("callproof")


def age_seconds(iso: str | None) -> float:
    if not iso:
        return 0
    try:
        value = datetime.fromisoformat(iso)
    except ValueError:
        return 0
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - value).total_seconds()


def reconcile_calls() -> None:
    conn = connect()
    try:
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT id, caller_sid, started_at, updated_at FROM calls WHERE source = 'phone' AND status = 'active'"
            )
        ]
    finally:
        conn.close()

    sid, token = env("TWILIO_ACCOUNT_SID"), env("TWILIO_AUTH_TOKEN")
    for row in rows:
        ended = False
        call_sid = row["caller_sid"]
        if sid and token and call_sid.startswith("CA"):
            try:
                response = httpx.get(
                    f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls/{call_sid}.json",
                    auth=(sid, token),
                    timeout=5,
                )
                response.raise_for_status()
                ended = str(response.json().get("status") or "").lower() in ENDED
            except Exception as exc:
                log.warning("Could not check phone call %s: %s", row["id"], type(exc).__name__)

        with CALL_LOCK:
            from callproof.store import get_call

            stored = get_call(row["id"])
            if not stored or stored["status"] != "active":
                continue
            stale = age_seconds(stored.get("updated_at") or stored["started_at"]) > 15 * 60
            if ended or stale:
                session = CallSession.restore(stored)
                session.hang_up()
                if call_sid:
                    PHONE_SESSIONS[call_sid] = session
                log.info("Closed ended phone call %s.", session.id)


def daily_backup() -> None:
    folder = db_path().parent / "backups"
    backups = sorted(folder.glob("callproof-auto-*.db")) if folder.exists() else []
    if backups and time.time() - backups[-1].stat().st_mtime < 24 * 60 * 60:
        return
    conn = connect()
    conn.close()
    path = backup_database()
    log.info("Created database backup %s.", path.name)

    audio = audio_folder()
    if audio.exists():
        cutoff = time.time() - 7 * 24 * 60 * 60
        for path in audio.glob("*.wav"):
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)


class Worker:
    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="callproof-maintenance", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=5)

    def run(self) -> None:
        while not self.stop_event.is_set():
            for task in (reconcile_calls, notifications.deliver_pending, daily_backup):
                if self.stop_event.is_set():
                    break
                try:
                    task()
                except Exception:
                    log.exception("Background task %s failed.", task.__name__)
            self.stop_event.wait(15)


def main() -> None:
    import argparse

    from callproof.config import load_env

    load_env()
    parser = argparse.ArgumentParser(description="Create a CallProof database backup.")
    parser.add_argument("command", choices=["backup"])
    parser.parse_args()
    conn = connect()
    conn.close()
    print(backup_database(label="manual"))


if __name__ == "__main__":
    main()
