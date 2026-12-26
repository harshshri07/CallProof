# CallProof

Local after-hours plumbing desk. A caller can speak or type, the agent collects the job, books an open slot, and writes a shop message.

The desk runs on this machine. Cartesia speaks when `CARTESIA_API_KEY` is set, and the browser voice is the fallback. Deepgram hears the browser mic when `DEEPGRAM_API_KEY` is set, and browser speech recognition is the fallback. Twilio webhooks are in the app. A real inbound call still needs a public HTTPS URL in `PUBLIC_BASE_URL`.

English only. ElevenLabs is not used.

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

Open [http://127.0.0.1:43129](http://127.0.0.1:43129).

Put keys in `.env`. Do not commit that file. Leave `PUBLIC_BASE_URL` empty until you have a tunnel.

The desk follows a customer from the live line to tomorrow's job and the shop inbox. Today shows the current caller, the book, and work that still needs a person. Calls opens a full customer record. After Practice call, the desk speaks, waits, then listens for the reply. If speech is unavailable, type each caller line. Say "go back" to correct the last answer. Hang up ends a call early.

On the shop side you can open a booking, save a note, move it to another open time, or cancel it so the slot is free again. Inbox items can be marked handled. Search looks through calls, bookings, and messages. Bookings and the inbox can be exported as CSV.

Try:

1. Practice call
2. Maya Chen
3. 3015550148
4. 18 Pine Street
5. Kitchen sink is clogged
6. An open time from the Tomorrow list, such as Tomorrow 9:00 AM
7. yes

If that time is already booked, the desk will ask for another open time. Say "basement is flooding" at the problem step to test an emergency transfer.

You can exercise the Twilio routes locally without a public URL:

```powershell
curl.exe -s -X POST "http://127.0.0.1:43129/twilio/voice" -H "Content-Type: application/x-www-form-urlencoded" --data "CallSid=CAlocal1"
```

## What is in this slice

- Browser call with typed fallback
- Cartesia speech out, with browser fallback
- Deepgram speech in, with browser fallback
- Deterministic intake, booking, and emergency transfer
- Double-book protection
- Hang up, go back, and call history
- Cancel, reschedule, and shop notes on a booking
- Inbox handling, search, and CSV export
- Call traces with per-turn latency
- Local shop inbox
- Golden-path eval
- Twilio `/twilio/voice` and `/twilio/gather` webhooks for local testing

Spanish and a live Twilio number wait until `PUBLIC_BASE_URL` points at this desk.
