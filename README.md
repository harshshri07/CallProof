# CallProof

After-hours plumbing desk. A caller can speak or type, the agent collects the job, books an open appointment, and writes a shop message.

Cartesia speaks when `CARTESIA_API_KEY` is set, and the browser or Twilio voice is the fallback. Deepgram hears the browser mic when `DEEPGRAM_API_KEY` is set, and browser speech recognition is the fallback. Twilio handles inbound phone calls.

English only.

## Run (PowerShell)

```powershell
cd "C:\Users\shris\OneDrive\Desktop\Personal project\CallProof"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:PYTHONPATH = "src"
python -m pytest -q
python -m callproof.eval
python -m callproof
```

Open [http://127.0.0.1:43129](http://127.0.0.1:43129) and sign in.

On first start, CallProof generates a dashboard password. To read it:

```powershell
Get-Content .\data\admin-password.txt
```

You can set your own password with `CALLPROOF_ADMIN_PASSWORD` in `.env`. It must be at least 12 characters. Copy `.env.example` to `.env` for a new installation. Do not commit `.env`.

## Appointments

The desk offers 9:00 AM, 11:00 AM, 2:00 PM, and 4:00 PM for each of the next seven days, starting tomorrow. Appointments are stored with calendar dates. Existing appointments are converted automatically on the first start, after a database backup.

- `CALLPROOF_TIMEZONE`: shop time zone, such as `America/Los_Angeles`. Defaults to the server's local time.
- `CALLPROOF_BOOKING_DAYS`: number of days ahead, from 1 to 30.
- `CALLPROOF_CLOSED_DAYS`: comma-separated weekdays, such as `sunday`.

Today shows the current caller, appointments, and work that needs a person. Calls opens a full customer record. Jobs lets you add notes, reschedule, or cancel appointments. Inbox holds bookings, emergencies, and callbacks.

Try a practice call:

1. Maya Chen
2. 3015550148
3. 18 Pine Street
4. Kitchen sink is clogged
5. Tomorrow 9:00 AM
6. yes

Callers can say "repeat", "go back", "another day", "change my address", "call me back", or "goodbye". Phone callers can use their caller ID as the callback number and enter numbers on the keypad.

## Phone line

Set `PUBLIC_BASE_URL` to the public HTTPS address of the desk. Configure Twilio's incoming voice webhook as `POST https://your-host/twilio/voice`. Optionally set the call status callback to `https://your-host/twilio/status`.

CallProof rejects Twilio webhooks that do not have a valid signature. Unsigned local webhook requests are accepted only when neither `TWILIO_AUTH_TOKEN` nor `PUBLIC_BASE_URL` is set.

Phone calls and generated audio are stored on disk, so an active call can continue after a restart. Every 15 seconds, the server checks active phone calls with Twilio and closes calls that have ended. Three consecutive silences end a call and leave a callback message.

## Emergencies and notifications

An emergency reported at any point is saved to the inbox. Twilio trial accounts cannot transfer calls, so CallProof asks the shop to call the customer back. With a full Twilio account, it transfers the caller to `ONCALL_PHONE_NUMBER`. Set `CALLPROOF_TRANSFERS` to `auto`, `enabled`, or `disabled` to control this behavior.

Optional notifications are sent for emergencies, callbacks, and unfinished calls from the phone line. Practice calls do not send notifications.

- **Push:** Install the ntfy app, subscribe to a long random topic, and set `NTFY_TOPIC` to that topic. The notification contains no customer details.
- **Email:** Set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, and `ALERT_EMAIL`.
- **Text message:** Set `CALLPROOF_SMS_ALERTS=true` to send a Twilio message to `ONCALL_PHONE_NUMBER`. Twilio may charge for these messages.

Failed notifications are retried up to four times. The inbox shows the delivery status.

## Backups and logs

CallProof backs up the database once a day and keeps the latest 14 automatic backups in `data\backups`. Logs are in `data\logs\callproof.log`.

Create a manual backup:

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m callproof.maintenance backup
```

To restore a backup, stop CallProof and copy the backup over `data\callproof.db`.

## Docker

Set `CALLPROOF_TIMEZONE` in `.env`, then run:

```powershell
docker compose up -d --build
```

The container stores its database in a separate Docker volume. Read its generated password with:

```powershell
docker compose exec callproof cat /app/data/admin-password.txt
```

Put the container behind an HTTPS reverse proxy or tunnel before connecting Twilio. Run a single server process because call updates are coordinated within one process.

## Local use

The default setup runs on this computer. If the computer sleeps or the tunnel stops, incoming calls cannot reach the desk. Continuous phone service requires a host that stays online.
