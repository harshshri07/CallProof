const $ = (id) => document.getElementById(id);

let SLOT_ORDER = [];
let selectedDay = "";
let shopToday = "";

function parseDay(value) {
  const [year, month, day] = value.split("-").map(Number);
  return new Date(year, month - 1, day);
}

function slotLabel(slot) {
  const match = /^(\d{4}-\d{2}-\d{2}) (\d{1,2}:\d{2} [AP]M)$/.exec(slot || "");
  if (!match) return slot || "";
  const day = parseDay(match[1]).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return `${day}, ${match[2]}`;
}

function slotTime(slot) {
  const match = /^\d{4}-\d{2}-\d{2} (.+)$/.exec(slot || "");
  return match ? match[1] : slot;
}

function slotSortKey(slot) {
  const match = /^(\d{4}-\d{2}-\d{2}) (\d{1,2}):(\d{2}) ([AP]M)$/.exec(slot || "");
  if (!match) return slot || "";
  let hour = Number(match[2]) % 12;
  if (match[4] === "PM") hour += 12;
  return `${match[1]} ${String(hour).padStart(2, "0")}:${match[3]}`;
}

function isPastSlot(slot) {
  return Boolean(shopToday && /^\d{4}-/.test(slot || "") && slot.slice(0, 10) < shopToday);
}

function callStatus(call) {
  if (call.status === "transferred") {
    return call.intake?.emergency_action === "transfer" ? "Emergency transfer" : "Urgent callback";
  }
  return STATUS_COPY[call.status] || call.status;
}

function messageKind(row) {
  if (row.kind === "transfer") {
    const call = shop.calls.find((item) => item.id === row.call_id);
    if (call?.intake?.emergency_action === "callback") return "Urgent callback";
  }
  return KIND_COPY[row.kind] || row.kind;
}

function deliveryText(row) {
  const names = { email: "Email", sms: "Text message", ntfy: "Push notification" };
  const states = { pending: "pending", sent: "sent", failed: "failed", skipped: "skipped" };
  return (row.notifications || [])
    .map((item) => `<span class="delivery">${esc(names[item.channel] || item.channel)}: ${esc(states[item.status] || item.status)}</span>`)
    .join("");
}

const STEPS = [
  ["name", "Name"],
  ["phone", "Callback"],
  ["address", "Address"],
  ["issue", "Issue"],
  ["slot", "Time"],
  ["confirm", "Confirm"],
];

const STEP_COPY = {
  name: "Waiting for the caller's name.",
  phone: "Waiting for a callback number.",
  address: "Waiting for the service address.",
  issue: "Waiting to hear what is wrong.",
  slot: "Waiting for an appointment time.",
  confirm: "Waiting for a yes or no.",
  emergency_phone: "Emergency: waiting for a callback number.",
  done: "This call is finished.",
};

const STATUS_COPY = {
  active: "On the line",
  booked: "Booked",
  transferred: "Urgent",
  callback: "Shop will call back",
  abandoned: "Hung up",
};

const KIND_COPY = {
  booking: "Booking",
  transfer: "Urgent",
  callback: "Callback",
  cancel: "Cancelled",
  reschedule: "Rescheduled",
  abandoned: "Hung up",
};

const PAGE_COPY = {
  today: ["Calls, follow-ups, and appointments", "Today"],
  calls: ["Customer conversations and contact details", "Calls"],
  jobs: ["Manage appointments and notes for the plumber", "Jobs"],
  inbox: ["Messages that need a response from the shop", "Inbox"],
};

const VOICE_HINTS = [
  "natural",
  "neural",
  "aria",
  "jenny",
  "guy",
  "davis",
  "jane",
  "sara",
  "google us english",
  "microsoft zira",
  "samantha",
];

let callId = null;
let currentCall = null;
let watchingPhone = false;
let listening = false;
let speaking = false;
let awaitingCaller = false;
let sending = false;
let listenBuffer = "";
let listenRestarts = 0;
let speakTimer = null;
let silenceTimer = null;
let preferredVoice = null;
let deskSpeech = { cartesia: false, deepgram: false };
let currentAudio = null;
let mediaStream = null;
let mediaRecorder = null;
let audioContext = null;
let analyser = null;
let deepgramChunks = [];
let deepgramActive = false;
let deepgramMeter = null;
let heardSpeech = false;
let deepgramQuietAt = 0;
let shop = { bookings: [], messages: [], calls: [], slots: [] };
let selectedBookingId = null;
let selectedHistoryId = null;
let searchTimer = null;
let pollTimer = null;
let shopStamp = "";
let shopBeforeRender = null;

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const recognizer = SpeechRecognition ? new SpeechRecognition() : null;
if (recognizer) {
  recognizer.lang = "en-US";
  recognizer.continuous = true;
  recognizer.interimResults = true;
  recognizer.maxAlternatives = 1;
}

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;" )
    .replaceAll("'", "&#39;");
}

function showBanner(message) {
  const banner = $("banner");
  if (!message) {
    banner.hidden = true;
    banner.textContent = "";
    return;
  }
  banner.hidden = false;
  banner.textContent = message;
  if (message === "Sign in to continue.") {
    const link = document.createElement("a");
    link.href = "/login";
    link.textContent = "Sign in";
    link.className = "banner-signin";
    banner.append(" ", link);
  }
}

function setHint(text) {
  $("hint").textContent = text;
}

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("Could not reach the desk. Confirm CallProof is running on port 43129.");
  }
  if (response.status === 401) {
    stopListening();
    cancelSpeech();
    window.location.replace("/login");
    throw new Error("Sign in to continue.");
  }
  if (!response.ok) {
    let detail = "The desk could not complete that request.";
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* keep the fallback */
    }
    throw new Error(detail);
  }
  const type = response.headers.get("content-type") || "";
  if (type.includes("application/json")) return response.json();
  return response.text();
}

function scoreVoice(voice) {
  const name = (voice.name || "").toLowerCase();
  const lang = (voice.lang || "").toLowerCase();
  let score = 0;
  if (lang.startsWith("en-us") || lang === "en_us") score += 6;
  else if (lang.startsWith("en")) score += 3;
  VOICE_HINTS.forEach((hint, index) => {
    if (name.includes(hint)) score += 12 - Math.min(index, 8);
  });
  if (voice.localService === false) score += 2;
  return score;
}

function refreshVoices() {
  if (!window.speechSynthesis) return;
  const voices = window.speechSynthesis.getVoices();
  if (!voices.length) return;
  preferredVoice = [...voices].sort((a, b) => scoreVoice(b) - scoreVoice(a))[0] || null;
}

function speakable(text) {
  return String(text || "")
    .replace(/\b(\d{3})-(\d{3})-(\d{4})\b/g, (_, a, b, c) => `${a.split("").join(" ")}, ${b.split("").join(" ")}, ${c.split("").join(" ")}`)
    .replace(/tomorrow at /gi, "tomorrow at ")
    .replace(/CallProof/g, "Call Proof");
}

function cancelSpeech() {
  speaking = false;
  if (speakTimer) {
    clearTimeout(speakTimer);
    speakTimer = null;
  }
  if (currentAudio) {
    currentAudio.pause();
    currentAudio = null;
  }
  if (window.speechSynthesis) window.speechSynthesis.cancel();
}

function speakBrowser(text) {
  return new Promise((resolve) => {
    if (!window.speechSynthesis || !text) {
      resolve();
      return;
    }
    refreshVoices();
    const utter = new SpeechSynthesisUtterance(speakable(text));
    if (preferredVoice) utter.voice = preferredVoice;
    utter.rate = 0.94;
    utter.pitch = 1;
    utter.volume = 1;
    speaking = true;
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      speaking = false;
      if (speakTimer) {
        clearTimeout(speakTimer);
        speakTimer = null;
      }
      resolve();
    };
    utter.onend = finish;
    utter.onerror = finish;
    speakTimer = setTimeout(finish, Math.min(18000, 900 + text.length * 75));
    window.speechSynthesis.speak(utter);
  });
}

function playWav(buffer) {
  return new Promise((resolve) => {
    const blob = new Blob([buffer], { type: "audio/wav" });
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    currentAudio = audio;
    speaking = true;
    const finish = () => {
      speaking = false;
      currentAudio = null;
      URL.revokeObjectURL(url);
      resolve();
    };
    audio.onended = finish;
    audio.onerror = finish;
    audio.play().catch(finish);
  });
}

let soundOff = false;
try { soundOff = localStorage.getItem("callproof.soundOff") === "1"; } catch {}

async function speak(text, force = false) {
  if (!text) return;
  cancelSpeech();
  if (soundOff && !force) return;
  if (deskSpeech.cartesia) {
    try {
      const response = await fetch("/api/tts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: speakable(text) }),
      });
      if (response.ok) {
        await playWav(await response.arrayBuffer());
        return;
      }
    } catch {
      /* fall back to the browser voice */
    }
  }
  await speakBrowser(text);
}

function callIsOpen() {
  return Boolean(currentCall && currentCall.status === "active" && !watchingPhone);
}

function setComposerEnabled(enabled) {
  $("utterance").disabled = !enabled;
  $("listen").disabled = !enabled;
  $("send").disabled = !enabled;
}

function formatWhen(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function callerName(call) {
  return call?.intake?.name || "Unnamed caller";
}

function sourceLabel(call) {
  return call?.source === "phone" ? "Phone line" : "Practice call";
}

function clearSilenceTimer() {
  if (silenceTimer) {
    clearTimeout(silenceTimer);
    silenceTimer = null;
  }
}

function armSilenceSend() {
  clearSilenceTimer();
  silenceTimer = setTimeout(() => {
    const heard = ($("utterance").value || listenBuffer).trim();
    if (!awaitingCaller || !heard || !recognizer) return;
    try {
      recognizer.stop();
    } catch {
      /* onend will send the heard line */
    }
  }, 1400);
}

function stopDeepgramMeter() {
  if (deepgramMeter) {
    clearInterval(deepgramMeter);
    deepgramMeter = null;
  }
}

function closeDeepgramMic() {
  stopDeepgramMeter();
  deepgramActive = false;
  heardSpeech = false;
  deepgramQuietAt = 0;
  deepgramChunks = [];
  if (mediaRecorder && mediaRecorder.state !== "inactive") {
    try {
      mediaRecorder.stop();
    } catch {
      /* already stopped */
    }
  }
  mediaRecorder = null;
  if (mediaStream) {
    mediaStream.getTracks().forEach((track) => track.stop());
    mediaStream = null;
  }
  if (audioContext) {
    audioContext.close().catch(() => {});
    audioContext = null;
  }
  analyser = null;
}

function stopListening() {
  awaitingCaller = false;
  listenBuffer = "";
  clearSilenceTimer();
  setActivity("");
  closeDeepgramMic();
  if (!recognizer || !listening) {
    listening = false;
    return;
  }
  try {
    recognizer.stop();
  } catch {
    /* already stopped */
  }
  listening = false;
}

function micLevel() {
  if (!analyser) return 0;
  const data = new Uint8Array(analyser.fftSize);
  analyser.getByteTimeDomainData(data);
  let sum = 0;
  for (let i = 0; i < data.length; i += 1) {
    const sample = (data[i] - 128) / 128;
    sum += sample * sample;
  }
  return Math.sqrt(sum / data.length);
}

async function sendDeepgramAudio(blob) {
  if (!blob || !blob.size) return "";
  const response = await fetch("/api/stt", {
    method: "POST",
    headers: { "Content-Type": blob.type || "audio/webm" },
    body: blob,
  });
  if (!response.ok) throw new Error("Deepgram could not hear that audio.");
  const body = await response.json();
  return String(body.text || "").trim();
}

async function finishDeepgramClip() {
  if (!deepgramActive || !mediaRecorder) return;
  const recorder = mediaRecorder;
  const chunks = deepgramChunks;
  deepgramActive = false;
  stopDeepgramMeter();
  const blob = await new Promise((resolve) => {
    recorder.onstop = () => resolve(new Blob(chunks, { type: recorder.mimeType || "audio/webm" }));
    try {
      recorder.stop();
    } catch {
      resolve(new Blob(chunks, { type: recorder.mimeType || "audio/webm" }));
    }
  });
  closeDeepgramMic();
  listening = false;
  if (!awaitingCaller || !callIsOpen() || speaking || sending) return;
  $("call-state").textContent = "Got it. One moment.";
  try {
    const heard = await sendDeepgramAudio(blob);
    if (heard) {
      awaitingCaller = false;
      await send(heard);
      return;
    }
  } catch {
    setHint("Deepgram missed that. Type the line, or press Listen.");
  }
  listenRestarts += 1;
  if (listenRestarts > 8) {
    awaitingCaller = false;
    $("call-state").textContent = STEP_COPY[currentCall.step] || "Waiting for a reply.";
    setHint("I didn't hear a reply. Press Listen, or type the line.");
    return;
  }
  setTimeout(() => startListening(), 450);
}

async function startDeepgramListening({ resetRestarts = false } = {}) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    throw new Error("no-mic");
  }
  if (resetRestarts) listenRestarts = 0;
  awaitingCaller = true;
  heardSpeech = false;
  deepgramQuietAt = 0;
  deepgramChunks = [];
  mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  audioContext = new AudioContext();
  const source = audioContext.createMediaStreamSource(mediaStream);
  analyser = audioContext.createAnalyser();
  analyser.fftSize = 2048;
  source.connect(analyser);
  const mime = MediaRecorder.isTypeSupported("audio/webm") ? "audio/webm" : "";
  mediaRecorder = mime ? new MediaRecorder(mediaStream, { mimeType: mime }) : new MediaRecorder(mediaStream);
  mediaRecorder.ondataavailable = (event) => {
    if (event.data && event.data.size) deepgramChunks.push(event.data);
  };
  mediaRecorder.start(250);
  deepgramActive = true;
  listening = true;
  $("call-state").textContent = "Listening. Take your time.";
  setHint("Listening for your reply…");
  setActivity("listening");
  const startedAt = Date.now();
  deepgramMeter = setInterval(() => {
    if (!deepgramActive) return;
    const level = micLevel();
    if (level > 0.035) {
      heardSpeech = true;
      deepgramQuietAt = 0;
    } else if (heardSpeech) {
      if (!deepgramQuietAt) deepgramQuietAt = Date.now();
      if (Date.now() - deepgramQuietAt > 1400) {
        finishDeepgramClip();
      }
    } else if (Date.now() - startedAt > 8000) {
      finishDeepgramClip();
    }
  }, 120);
}

function setMode(mode) {
  document.body.dataset.mode = mode || "idle";
}

function setActivity(activity) {
  document.body.dataset.activity = activity || "";
}

function setView(view) {
  if (!PAGE_COPY[view]) view = "today";
  document.body.dataset.view = view;
  if (location.hash !== `#${view}`) history.replaceState(null, "", `#${view}`);
  ["today", "calls", "jobs", "inbox"].forEach((name) => {
    $(`view-${name}`).hidden = name !== view;
  });
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.setAttribute("aria-selected", tab.dataset.view === view ? "true" : "false");
  });
  const copy = PAGE_COPY[view] || PAGE_COPY.today;
  $("page-kicker").textContent = view === "today" && shopToday
    ? parseDay(shopToday).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" })
    : copy[0];
  $("page-title").textContent = copy[1];
  document.title = `${copy[1]} · CallProof`;
  if (view === "calls") {
    if (!selectedHistoryId && shop.calls[0]) selectedHistoryId = shop.calls[0].id;
    if (selectedHistoryId) document.body.dataset.record = "open";
    renderHistory();
    if (selectedHistoryId) revealRecord();
  }
  if (view === "jobs") {
    if (selectedBookingId) document.body.dataset.record = "open";
    renderBookings();
    renderBookingDetail();
    if (selectedBookingId) revealRecord();
  }
}

function setCallButtons() {
  const open = callIsOpen();
  $("start").disabled = open;
  $("hangup").hidden = !open;
  $("repeat").disabled = !currentCall || watchingPhone;
  $("copy-call").disabled = !currentCall;
}

function renderProgress(call) {
  const bar = $("progress");
  if (!call) {
    bar.hidden = true;
    bar.innerHTML = "";
    return;
  }
  bar.hidden = false;
  const current = call.step === "done" ? STEPS.length : STEPS.findIndex(([step]) => step === call.step);
  bar.innerHTML = STEPS.map(([step, label], index) => {
    let state = index < current ? "done" : index === current ? "now" : "";
    if (call.status !== "active") {
      const field = step === "confirm" ? null : call.intake?.[step];
      state = call.status === "booked" || field ? "done" : "";
    }
    return `<li class="${state}"${state === "now" ? ' aria-current="step"' : ""}>${esc(label)}</li>`;
  }).join("");
}

function renderIdle() {
  stopListening();
  cancelSpeech();
  currentCall = null;
  callId = null;
  watchingPhone = false;
  setMode("idle");
  setActivity("");
  $("status").textContent = "No call on the line";
  $("line-kind").textContent = "Live line";
  $("call-heading").textContent = "No caller yet";
  $("call-state").textContent = "Waiting for an incoming call.";
  $("intake").hidden = true;
  renderProgress(null);
  $("transcript").innerHTML = `<p class="empty">The line is quiet. A practice call lets you walk the same intake a customer hears.</p>`;
  setHint("");
  $("quick-replies").hidden = true;
  $("call-links").innerHTML = "";
  setComposerEnabled(false);
  setCallButtons();
}

function fillIntakeField(id, value) {
  const field = $(id);
  field.textContent = value || "—";
  field.parentElement.classList.toggle("filled", Boolean(value));
}

function renderIntake(intake) {
  $("intake").hidden = false;
  fillIntakeField("intake-name", intake.name);
  fillIntakeField("intake-phone", intake.phone);
  fillIntakeField("intake-address", intake.address);
  fillIntakeField("intake-issue", intake.issue);
  fillIntakeField("intake-slot", slotLabel(intake.slot));
}

function transcriptHtml(call) {
  return (call.transcript || [])
    .map((line) => {
      const who = line.role === "caller" ? "Caller" : "Desk";
      return `<div class="line ${esc(line.role)}"><span class="who">${who}</span><p>${esc(line.text)}</p></div>`;
    })
    .join("");
}

function outcomeCopy(call) {
  if (call.status === "active") return STEP_COPY[call.step] || "On the line.";
  if (call.status === "booked") return `Appointment booked for ${slotLabel(call.intake?.slot)}.`;
  if (call.status === "transferred") {
    if (call.intake?.emergency_action === "transfer") return "This was an emergency. The desk tried to transfer the caller to the on-call plumber.";
    if (call.intake?.emergency_action === "callback") return "This was an emergency. The shop needs to call the customer back.";
    return "This sounded urgent, so the call was transferred. Nothing was booked.";
  }
  if (call.status === "callback") return "The shop has a callback message for this caller.";
  if (call.status === "abandoned") return "The call ended before the job was finished.";
  return STEP_COPY.done;
}

function renderCall(call, { phoneWatch = false } = {}) {
  currentCall = call;
  const booking = call.status === "booked" ? shop.bookings.find((row) => row.call_id === call.id) : null;
  const displayed = booking ? { ...call, intake: { ...call.intake, slot: booking.slot } } : call;
  callId = call.id;
  watchingPhone = phoneWatch;
  if (!phoneWatch) sessionStorage.setItem("callproof.callId", call.id);
  setMode(call.status);
  $("status").textContent = phoneWatch
    ? (call.status === "active" ? "Customer on the phone line" : callStatus(call))
    : callStatus(call);
  $("line-kind").textContent = sourceLabel(call);
  $("call-heading").textContent = callerName(call);
  $("call-state").textContent = booking && booking.status === "cancelled"
    ? `The appointment for ${slotLabel(booking.slot)} was cancelled.`
    : outcomeCopy(displayed);
  renderProgress(call);
  renderIntake(displayed.intake || {});
  $("transcript").innerHTML = transcriptHtml(call);
  $("transcript").scrollTop = $("transcript").scrollHeight;
  setComposerEnabled(call.status === "active" && !phoneWatch);
  setCallButtons();
  renderCallExtras(call);
  if (phoneWatch) {
    setHint("This customer is on the shop phone line. The desk is following the conversation.");
  }
}

function bookedBySlot() {
  const taken = new Map();
  shop.bookings.filter((row) => row.status === "booked").forEach((row) => taken.set(row.slot, row));
  return taken;
}

function renderSlots() {
  const taken = bookedBySlot();
  const days = [...new Set(SLOT_ORDER.map((slot) => slot.slice(0, 10)))];
  if (!days.includes(selectedDay)) selectedDay = days[0] || "";
  const select = $("schedule-day");
  select.innerHTML = days.map((day) => {
    const label = parseDay(day).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
    const open = SLOT_ORDER.filter((slot) => slot.startsWith(day) && !taken.has(slot)).length;
    return `<option value="${esc(day)}">${esc(label)} (${open} open)</option>`;
  }).join("");
  select.value = selectedDay;
  select.disabled = !days.length;

  const week = $("week-schedule");
  if (!days.length) {
    week.innerHTML = `<div class="week-empty">No appointment days are available.</div>`;
    $("slots").innerHTML = `<li class="empty">No appointment days are available.</li>`;
    return;
  }
  const times = [...new Set(SLOT_ORDER.map(slotTime))];
  week.style.setProperty("--days", String(days.length));
  let html = `<div class="week-cell week-head first"><strong>Time</strong></div>`;
  days.forEach((day) => {
    const date = parseDay(day);
    html += `<div class="week-cell week-head"><strong>${esc(date.toLocaleDateString([], { weekday: "short" }))}</strong><span>${esc(date.toLocaleDateString([], { month: "short", day: "numeric" }))}</span></div>`;
  });
  times.forEach((time) => {
    html += `<div class="week-cell week-time first">${esc(time)}</div>`;
    days.forEach((day) => {
      const slot = `${day} ${time}`;
      const booking = taken.get(slot);
      let content = `<div class="week-open">Open</div>`;
      if (!SLOT_ORDER.includes(slot)) content = "";
      else if (booking) {
        content = `<button type="button" class="week-booking" data-booking="${booking.id}" title="${esc(`${booking.customer_name} · ${booking.issue}`)}"><strong>${esc(booking.customer_name)}</strong><span>${esc(booking.issue)}</span></button>`;
      }
      html += `<div class="week-cell">${content}</div>`;
    });
  });
  week.innerHTML = html;

  $("slots").innerHTML = SLOT_ORDER.filter((slot) => slot.startsWith(selectedDay)).map((slot) => {
    const booking = taken.get(slot);
    const who = booking ? booking.customer_name : "Open";
    const bookingAttr = booking ? ` data-booking="${booking.id}"` : "";
    return `<li class="${booking ? "taken" : "open"}"><button type="button" class="slot-row"${bookingAttr}><span class="when">${esc(slotTime(slot))}</span><span class="who">${esc(who)}</span></button></li>`;
  }).join("");
}

function renderList(node, rows, empty, line) {
  node.innerHTML = rows.length ? rows.map(line).join("") : `<p class="empty">${esc(empty)}</p>`;
}

function openBookings() {
  return shop.bookings.filter((row) => row.status === "booked");
}

function selectedBooking() {
  return shop.bookings.find((row) => row.id === selectedBookingId) || null;
}

function renderBookingDetail() {
  const booking = selectedBooking();
  const panel = $("booking-detail");
  if (!booking) {
    panel.hidden = true;
    document.body.dataset.record = document.body.dataset.view === "jobs" ? "" : document.body.dataset.record;
    return;
  }
  panel.hidden = false;
  renderedBookingId = booking.id;
  shopBeforeRender = { notes: booking.notes, slot: booking.slot };
  $("booking-summary").textContent = booking.customer_name;
  $("booking-time").textContent = slotLabel(booking.slot);
  $("booking-status").innerHTML = bookingChip(booking);
  $("booking-meta").innerHTML = `<dl class="facts">
    <div><dt>Issue</dt><dd>${esc(booking.issue)}</dd></div>
    <div><dt>Callback</dt><dd>${phoneLink(booking.phone)}</dd></div>
    <div><dt>Address</dt><dd>${esc(booking.address)}</dd></div>
    <div><dt>Booked on</dt><dd>${esc(formatWhen(booking.created_at))}</dd></div>
  </dl>`;
  $("booking-notes").value = booking.notes || "";
  const open = [...SLOT_ORDER.filter((slot) => slot === booking.slot || !bookedBySlot().has(slot))];
  if (!open.includes(booking.slot)) open.unshift(booking.slot);
  $("booking-slot").innerHTML = open.map((slot) => `<option value="${esc(slot)}">${esc(slotLabel(slot))}</option>`).join("");
  $("booking-slot").value = booking.slot;
  const active = booking.status === "booked";
  $("save-notes").disabled = false;
  $("move-booking").disabled = !active || open.length < 2;
  $("cancel-booking").disabled = !active;
  $("booking-slot").disabled = !active;
}

function relatedCall(callIdValue) {
  return shop.calls.find((call) => call.id === callIdValue) || null;
}

function prioritizedMessages(rows) {
  return [...rows].sort((a, b) => {
    const priority = (row) => !row.handled && row.kind === "transfer" ? 1 : 0;
    return priority(b) - priority(a);
  });
}

function renderOpenWork() {
  const open = prioritizedMessages(shop.messages.filter((row) => !row.handled)).slice(0, 4);
  renderList($("open-work"), open, "You're all caught up. No follow-ups are waiting.", (row) => {
    const call = relatedCall(row.call_id);
    const who = call ? callerName(call) : "Customer";
    return `<article class="item ${esc(row.kind)}">
      <div class="item-head"><strong>${esc(who)}</strong><span class="chip ${esc(row.kind)}">${esc(messageKind(row))}</span></div>
      <span class="item-body">${esc(row.body)}</span>
      ${deliveryText(row)}
      <time>${esc(formatWhen(row.created_at))}</time>
      <div class="item-actions">
        <button type="button" data-open-call="${esc(row.call_id)}">View call</button>
        <button type="button" data-handle="${row.id}" data-handled="1">Mark handled</button>
      </div>
    </article>`;
  });
}

function historyRows() {
  const filter = $("call-filter").value;
  const query = $("search").value.trim().toLowerCase();
  return shop.calls.filter((call) => {
    if (filter === "open" && call.status !== "active") return false;
    if (filter === "booked" && call.status !== "booked") return false;
    if (filter === "transferred" && call.status !== "transferred") return false;
    if (filter === "phone" && call.source !== "phone") return false;
    if (!query) return true;
    const blob = `${call.id} ${JSON.stringify(call.intake)} ${JSON.stringify(call.transcript)}`.toLowerCase();
    return blob.includes(query);
  });
}

function initials(name) {
  if (!name || name === "Unnamed caller") return "?";
  return name.trim().split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
}

function phoneLink(phone) {
  if (!phone) return "No callback yet";
  const digits = String(phone).replace(/[^\d+]/g, "");
  if (digits.replace(/\D/g, "").length < 7) return esc(phone);
  return `<a href="tel:${esc(digits)}">${esc(phone)}</a>`;
}

function bookingChip(booking) {
  if (booking.status === "cancelled") return `<span class="chip cancel">Cancelled</span>`;
  if (isPastSlot(booking.slot)) return `<span class="chip">Past</span>`;
  return `<span class="chip booked">Booked</span>`;
}

function renderHistory() {
  const rows = historyRows();
  $("calls-count").textContent = rows.length;
  if (selectedHistoryId && !rows.some((call) => call.id === selectedHistoryId) && rows[0]) {
    selectedHistoryId = rows[0].id;
  }
  renderList($("history"), rows, "No calls in this view.", (call) => {
    const selected = call.id === selectedHistoryId ? " selected" : "";
    return `<button type="button" class="record ${esc(call.status)}${selected}" data-call="${esc(call.id)}"${selected ? ' aria-current="true"' : ""}>
      <span class="record-top"><strong>${esc(callerName(call))}</strong><time>${esc(formatWhen(call.started_at))}</time></span>
      <span class="record-sub">${esc(call.intake?.issue || call.intake?.address || "No service details yet")}</span>
      <span class="record-bottom"><span class="chip ${esc(call.status)}">${esc(callStatus(call))}</span><span class="record-sub">${esc(sourceLabel(call))}</span></span>
    </button>`;
  });
  const selected = shop.calls.find((call) => call.id === selectedHistoryId);
  if (!selected || !rows.some((call) => call.id === selected.id)) {
    $("history-detail").innerHTML = `<p class="empty">Choose a call to open the customer record.</p>`;
    return;
  }
  const intake = selected.intake || {};
  const booking = shop.bookings.find((row) => row.call_id === selected.id);
  const messages = shop.messages.filter((row) => row.call_id === selected.id);
  const previous = $("history-detail");
  const oldTranscript = previous.querySelector(".transcript");
  const same = previous.dataset.callId === selected.id;
  const scroll = oldTranscript ? oldTranscript.scrollTop : 0;
  previous.dataset.callId = selected.id;
  previous.innerHTML = `
    <button type="button" class="quiet back-calls" data-back-calls="1">Back to calls</button>
    <div class="detail-head">
      <div>
        <p class="kicker">${esc(sourceLabel(selected))} · ${esc(formatWhen(selected.started_at))}</p>
        <h2 class="record-lead">${esc(callerName(selected))}</h2>
      </div>
      <span class="chip ${esc(selected.status)}">${esc(callStatus(selected))}</span>
    </div>
    <dl class="facts">
      <div><dt>Callback</dt><dd>${phoneLink(intake.phone || selected.caller_id)}</dd></div>
      <div><dt>Address</dt><dd>${esc(intake.address || "No address yet")}</dd></div>
      <div><dt>Issue</dt><dd>${esc(intake.issue || "No issue recorded")}</dd></div>
      <div><dt>Appointment</dt><dd>${esc(booking ? slotLabel(booking.slot) : intake.slot ? slotLabel(intake.slot) : "Not booked")}${booking?.status === "cancelled" ? " (cancelled)" : ""}</dd></div>
    </dl>
    <div class="record-actions">
      ${booking ? `<button type="button" class="quiet" data-open-booking="${booking.id}">Open job</button>` : ""}
      <button type="button" class="quiet" data-copy-call="${esc(selected.id)}">Copy details</button>
      ${selected.status === "active" ? `<button type="button" class="danger" data-close-call="${esc(selected.id)}">Close unfinished call</button>` : ""}
    </div>
    ${messages.length ? `<h3 class="detail-label">Follow-up</h3>${messages.map((row) => `<article class="item ${esc(row.kind)}"><div class="item-head"><span class="chip ${esc(row.kind)}">${esc(messageKind(row))}</span><button type="button" class="text-button" data-handle="${row.id}" data-handled="${row.handled ? "0" : "1"}">${row.handled ? "Reopen" : "Mark handled"}</button></div><span>${esc(row.body)}</span>${deliveryText(row)}</article>`).join("")}` : ""}
    <h3 class="detail-label">Conversation</h3>
    <div class="transcript">${transcriptHtml(selected)}</div>
  `;
  if (same) previous.querySelector(".transcript").scrollTop = scroll;
}

function renderBookings() {
  const filter = $("booking-filter").value;
  const query = $("search").value.trim().toLowerCase();
  const rows = shop.bookings.filter((row) => {
    if (filter === "booked" && (row.status !== "booked" || isPastSlot(row.slot))) return false;
    if (filter === "past" && (row.status !== "booked" || !isPastSlot(row.slot))) return false;
    if (filter === "cancelled" && row.status !== "cancelled") return false;
    if (!query) return true;
    return `${row.customer_name} ${row.phone} ${row.address} ${row.issue} ${row.slot} ${slotLabel(row.slot)} ${row.notes || ""}`.toLowerCase().includes(query);
  });
  if (filter === "booked") rows.sort((a, b) => slotSortKey(a.slot).localeCompare(slotSortKey(b.slot)));
  if (filter === "past") rows.sort((a, b) => slotSortKey(b.slot).localeCompare(slotSortKey(a.slot)));
  $("jobs-count").textContent = rows.length;
  renderList($("bookings"), rows, "No jobs in this view.", (row) => {
    const selected = row.id === selectedBookingId ? " selected" : "";
    return `<button type="button" class="record${selected}" data-open-booking="${row.id}"${selected ? ' aria-current="true"' : ""}>
      <span class="record-top"><strong>${esc(row.customer_name)}</strong>${bookingChip(row)}</span>
      <span class="record-sub">${esc(slotLabel(row.slot))}</span>
      <span class="record-sub">${esc(row.issue)} · ${esc(row.address)}</span>
      ${row.notes ? `<span class="record-sub">Note: ${esc(row.notes)}</span>` : ""}
    </button>`;
  });
}

function renderInbox() {
  const filter = $("inbox-filter").value;
  const type = $("inbox-type").value;
  const query = $("search").value.trim().toLowerCase();
  const rows = prioritizedMessages(shop.messages.filter((row) => {
    if (filter === "open" && row.handled) return false;
    if (filter === "handled" && !row.handled) return false;
    if (type === "changes" && !["cancel", "reschedule"].includes(row.kind)) return false;
    if (type !== "all" && type !== "changes" && row.kind !== type) return false;
    if (!query) return true;
    const call = relatedCall(row.call_id);
    return `${row.kind} ${row.body} ${row.call_id} ${call ? callerName(call) : ""}`.toLowerCase().includes(query);
  }));
  $("inbox-count").textContent = rows.length;
  renderList($("messages"), rows, filter === "open" && !query && type === "all" ? "You're all caught up. No messages need attention." : "No messages in this view.", (row) => {
    const call = relatedCall(row.call_id);
    const who = call ? callerName(call) : "Customer";
    const phone = call ? call.intake?.phone || call.caller_id : "";
    return `<article class="item ${esc(row.kind)}${row.handled ? " handled" : ""}">
      <div class="inbox-content">
        <div class="inbox-meta"><strong>${esc(who)}</strong><span class="chip ${esc(row.kind)}">${esc(messageKind(row))}</span><time>${esc(formatWhen(row.created_at))}</time>${row.handled ? '<span class="chip">Handled</span>' : ""}</div>
        <p>${esc(row.body)}</p>
        ${deliveryText(row)}
      </div>
      <div class="item-actions">
        ${phone && /\d{7}/.test(phone.replace(/\D/g, "")) ? `<a class="button-link" href="tel:${esc(phone.replace(/[^\d+]/g, ""))}">Call customer</a>` : ""}
        <button type="button" class="quiet" data-open-call="${esc(row.call_id)}">View call</button>
        <button type="button" class="quiet" data-handle="${row.id}" data-handled="${row.handled ? "0" : "1"}">${row.handled ? "Reopen" : "Mark handled"}</button>
      </div>
    </article>`;
  });
}

function renderDeskMeta() {
  const taken = bookedBySlot();
  const openSlots = SLOT_ORDER.filter((slot) => !taken.has(slot)).length;
  const waiting = shop.messages.filter((row) => !row.handled);
  const urgent = waiting.filter((row) => row.kind === "transfer").length;
  const upcoming = shop.bookings.filter((row) => row.status === "booked" && !isPastSlot(row.slot)).length;
  $("desk-meta").textContent = `${openSlots} open ${openSlots === 1 ? "time" : "times"} · ${waiting.length} waiting`;
  $("sum-inbox").textContent = waiting.length;
  $("sum-urgent").textContent = urgent;
  $("sum-jobs").textContent = upcoming;
  $("sum-slots").textContent = openSlots;
  document.querySelector(".urgent-summary").classList.toggle("has-urgent", urgent > 0);
  $("nav-inbox-count").textContent = waiting.length;
  $("nav-inbox-count").hidden = waiting.length === 0;
  if (document.body.dataset.view === "today" && shopToday) {
    $("page-kicker").textContent = parseDay(shopToday).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
  }
  renderList($("recent-calls"), shop.calls.slice(0, 5), "No calls yet. New calls will appear here.", (call) =>
    `<button type="button" class="recent-call" data-recent-call="${esc(call.id)}">
      <span class="avatar" aria-hidden="true">${esc(initials(callerName(call)))}</span>
      <span style="min-width:0"><strong>${esc(callerName(call))}</strong><span class="record-sub">${esc(call.intake?.issue || sourceLabel(call))}</span></span>
      <span class="chip ${esc(call.status)}">${esc(callStatus(call))}</span>
      <time>${esc(formatWhen(call.started_at))}</time>
    </button>`
  );
}

function renderCallExtras(call) {
  const box = $("quick-replies");
  const links = $("call-links");
  links.innerHTML = "";
  if (call.status !== "active") {
    const booking = shop.bookings.find((row) => row.call_id === call.id);
    links.innerHTML = `<button type="button" class="quiet" data-extra-call="${esc(call.id)}">View call record</button>${booking ? `<button type="button" class="quiet" data-extra-job="${booking.id}">Open job</button>` : ""}`;
  }
  let replies = [];
  if (call.status === "active" && !watchingPhone) {
    if (call.step === "slot") {
      const taken = bookedBySlot();
      const available = SLOT_ORDER.filter((slot) => !taken.has(slot));
      const day = call.state?.day || (available[0] || "").slice(0, 10);
      replies = available.filter((slot) => slot.startsWith(day)).slice(0, 4).map((slot) => [slotLabel(slot), slot]);
      replies.push(["Another day", "another day"]);
    } else if (call.step === "confirm") {
      replies = [["Yes, book it", "yes"], ["Choose another time", "no"]];
    }
  }
  box.hidden = !replies.length;
  box.innerHTML = replies.map(([label, value]) => `<button type="button" data-reply="${esc(value)}">${esc(label)}</button>`).join("");
}

function livePhoneCall() {
  return shop.calls.find((call) => call.source === "phone" && call.status === "active") || null;
}

function syncLiveLine() {
  if (callIsOpen()) return;
  if (currentCall && currentCall.status === "booked" && !watchingPhone) {
    const booking = shop.bookings.find((row) => row.call_id === currentCall.id);
    if (booking) {
      fillIntakeField("intake-slot", slotLabel(booking.slot));
      if (!speaking) {
        $("call-state").textContent = booking.status === "cancelled"
          ? `The appointment for ${slotLabel(booking.slot)} was cancelled.`
          : `Appointment booked for ${slotLabel(booking.slot)}.`;
      }
    }
  }
  const live = livePhoneCall();
  if (live) {
    renderCall(live, { phoneWatch: true });
    return;
  }
  if (watchingPhone && currentCall) {
    const latest = shop.calls.find((call) => call.id === currentCall.id);
    if (latest) renderCall(latest, { phoneWatch: true });
    return;
  }
  if (!currentCall) renderIdle();
}

let renderedBookingId = null;

function renderShop() {
  const sameBooking = selectedBookingId && renderedBookingId === selectedBookingId;
  const previous = sameBooking ? shopBeforeRender : null;
  const notes = $("booking-notes").value;
  const moveTo = $("booking-slot").value;
  renderSlots();
  renderBookingDetail();
  if (previous) {
    if (notes !== (previous.notes || "")) $("booking-notes").value = notes;
    const current = selectedBooking();
    if (current && moveTo !== previous.slot && [...$("booking-slot").options].some((option) => option.value === moveTo)) {
      $("booking-slot").value = moveTo;
    }
  }
  renderOpenWork();
  renderHistory();
  renderBookings();
  renderInbox();
  renderDeskMeta();
  syncLiveLine();
  if (currentCall) renderCallExtras(currentCall);
}

function currentShopStamp(bookings, messages, calls) {
  return JSON.stringify({
    slots: SLOT_ORDER,
    today: shopToday,
    bookings,
    messages,
    calls: calls.map((call) => [call.id, call.status, call.step, call.updated_at, (call.transcript || []).length, call.intake]),
  });
}

async function refreshShop() {
  const [bookings, messages, calls, schedule] = await Promise.all([
    api("/api/bookings"),
    api("/api/messages"),
    api("/api/calls"),
    api("/api/slots"),
  ]);
  SLOT_ORDER = schedule.slots.map((row) => row.slot);
  shopToday = schedule.today;
  const stamp = currentShopStamp(bookings, messages, calls);
  shop = { bookings, messages, calls, slots: SLOT_ORDER };
  if (selectedBookingId && !shop.bookings.some((row) => row.id === selectedBookingId)) {
    selectedBookingId = null;
  }
  if (selectedHistoryId && !shop.calls.some((row) => row.id === selectedHistoryId)) {
    selectedHistoryId = shop.calls[0]?.id || null;
  }
  if (stamp === shopStamp) {
    syncLiveLine();
    return;
  }
  shopStamp = stamp;
  renderShop();
}

function startBrowserListening({ resetRestarts = false } = {}) {
  if (!recognizer) {
    setHint("This browser has no speech recognition. Type the caller line instead.");
    $("call-state").textContent = STEP_COPY[currentCall.step] || "Waiting for a typed reply.";
    return;
  }
  if (listening) return;
  if (resetRestarts) listenRestarts = 0;
  awaitingCaller = true;
  try {
    recognizer.start();
    listening = true;
    setActivity("listening");
    $("call-state").textContent = "Listening. Take your time.";
    setHint("Listening for your reply…");
  } catch {
    listening = false;
    setHint("Could not start listening. Type the line or press Listen.");
  }
}

async function startListening({ resetRestarts = false } = {}) {
  if (!callIsOpen() || speaking || sending) return;
  if (listening || deepgramActive) return;
  if (deskSpeech.deepgram) {
    try {
      await startDeepgramListening({ resetRestarts });
      return;
    } catch {
      setHint("Deepgram could not open the mic. Using the browser listener.");
    }
  }
  startBrowserListening({ resetRestarts });
}

async function speakThenListen(call, { listenAfter = true } = {}) {
  const last = [...call.transcript].reverse().find((line) => line.role === "agent");
  if (last) {
    $("call-state").textContent = "Speaking…";
    setHint("The desk is speaking. It will wait for your reply.");
    setActivity("speaking");
    await speak(last.text);
    setActivity("");
  }
  if (listenAfter && call.status === "active") {
    await new Promise((resolve) => setTimeout(resolve, 350));
    startListening({ resetRestarts: true });
  } else if (call.status !== "active") {
    renderCall(call);
    setHint("Call ended. Start a practice call when the next caller is ready.");
  }
}

async function send(text) {
  if (!callIsOpen()) {
    showBanner("Start a practice call before sending a line.");
    return;
  }
  if (sending) return;
  sending = true;
  stopListening();
  cancelSpeech();
  setActivity("");
  showBanner("");
  $("call-state").textContent = "Got it. One moment.";
  try {
    const call = await api(`/api/calls/${callId}/hear`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    renderCall(call);
    await refreshShop();
    sending = false;
    await speakThenListen(call);
  } catch (error) {
    sending = false;
    showBanner(error.message);
    if (callIsOpen()) startListening({ resetRestarts: true });
  }
}

function callSummary(call) {
  const intake = call.intake || {};
  return [
    `Call ${call.id}`,
    `Status: ${call.status}`,
    `Name: ${intake.name || ""}`,
    `Callback: ${intake.phone || ""}`,
    `Address: ${intake.address || ""}`,
    `Issue: ${intake.issue || ""}`,
    `Time: ${slotLabel(intake.slot)}`,
  ].join("\n");
}

function revealRecord() {
  if (!window.matchMedia("(max-width: 860px)").matches) return;
  const detail = document.body.dataset.view === "jobs" ? $("booking-detail") : $("history-detail");
  detail?.scrollIntoView({ block: "start" });
}

function openCallRecord(id) {
  selectedHistoryId = id;
  const target = shop.calls.find((call) => call.id === id);
  if (target && !historyRows().some((call) => call.id === id)) {
    $("call-filter").value = "all";
    clearSearch();
  }
  document.body.dataset.record = "open";
  setView("calls");
  $("search-results").hidden = true;
  revealRecord();
}

function openJob(id) {
  selectedBookingId = Number(id);
  const booking = selectedBooking();
  if (booking) {
    const filter = $("booking-filter").value;
    if (
      (filter === "booked" && (booking.status !== "booked" || isPastSlot(booking.slot))) ||
      (filter === "past" && (booking.status !== "booked" || !isPastSlot(booking.slot))) ||
      (filter === "cancelled" && booking.status !== "cancelled")
    ) {
      $("booking-filter").value = "all";
    }
    if ($("search").value.trim()) clearSearch();
  }
  document.body.dataset.record = "open";
  setView("jobs");
  revealRecord();
}

async function runSearch() {
  const query = $("search").value.trim();
  renderHistory();
  renderBookings();
  renderInbox();
  const box = $("search-results");
  if (!query) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  try {
    const result = await api(`/api/search?q=${encodeURIComponent(query)}`);
    const bits = [];
    result.calls.slice(0, 4).forEach((call) => {
      bits.push(`<button type="button" data-search-call="${esc(call.id)}">Call · ${esc(call.intake?.name || call.id)} · ${esc(callStatus(call))}</button>`);
    });
    result.bookings.slice(0, 4).forEach((row) => {
      bits.push(`<button type="button" data-search-booking="${row.id}">Job · ${esc(row.customer_name)} · ${esc(slotLabel(row.slot))}</button>`);
    });
    result.messages.slice(0, 4).forEach((row) => {
      bits.push(`<button type="button" data-search-inbox="1">Inbox · ${esc(KIND_COPY[row.kind] || row.kind)}</button>`);
    });
    box.hidden = false;
    box.innerHTML = bits.length ? `<h2>Search results</h2>${bits.join("")}` : `<p class="empty">No matches.</p>`;
  } catch (error) {
    showBanner(error.message);
  }
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    if (window.matchMedia("(max-width: 860px)").matches || (tab.dataset.view !== "calls" && tab.dataset.view !== "jobs")) {
      document.body.dataset.record = "";
      if (window.matchMedia("(max-width: 860px)").matches && tab.dataset.view === "jobs") {
        selectedBookingId = null;
      }
    }
    setView(tab.dataset.view);
    if (window.matchMedia("(max-width: 860px)").matches && tab.dataset.view === "calls") {
      document.body.dataset.record = "";
    }
    window.scrollTo(0, 0);
  });
});

$("start").addEventListener("click", async () => {
  if (callIsOpen()) {
    showBanner("Hang up the current practice call before starting another.");
    return;
  }
  showBanner("");
  stopListening();
  cancelSpeech();
  watchingPhone = false;
  setView("today");
  try {
    const call = await api("/api/calls", { method: "POST" });
    renderCall(call);
    await speakThenListen(call);
  } catch (error) {
    showBanner(error.message);
  }
});

$("hangup").addEventListener("click", async () => {
  if (!callIsOpen()) return;
  showBanner("");
  stopListening();
  cancelSpeech();
  try {
    const call = await api(`/api/calls/${callId}/hangup`, { method: "POST" });
    renderCall(call);
    await refreshShop();
    setHint("Call ended. Start a practice call when the next caller is ready.");
  } catch (error) {
    showBanner(error.message);
  }
});

$("repeat").addEventListener("click", async () => {
  if (!currentCall || watchingPhone) return;
  const last = [...currentCall.transcript].reverse().find((line) => line.role === "agent");
  if (!last) return;
  stopListening();
  await speak(last.text, true);
  if (callIsOpen()) startListening({ resetRestarts: true });
});

$("copy-call").addEventListener("click", async () => {
  if (!currentCall) return;
  try {
    await navigator.clipboard.writeText(callSummary(currentCall));
    toast("Call details copied.");
  } catch {
    showBanner("Could not copy the call details.");
  }
});

$("say-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("utterance").value.trim();
  if (!text) return;
  if (sending) {
    showBanner("Wait a moment for the previous reply, then send this line again.");
    return;
  }
  $("utterance").value = "";
  await send(text);
});

$("utterance").addEventListener("input", () => {
  if ($("utterance").value.trim()) stopListening();
});

$("listen").addEventListener("click", () => {
  if (!callIsOpen()) {
    showBanner("Start a practice call before listening.");
    return;
  }
  if (!recognizer && !deskSpeech.deepgram) {
    setHint("This browser has no speech recognition. Type the caller line instead.");
    return;
  }
  cancelSpeech();
  startListening({ resetRestarts: true });
});

$("slots").addEventListener("click", (event) => {
  const row = event.target.closest("[data-booking]");
  if (!row) return;
  openJob(row.dataset.booking);
});

$("save-notes").addEventListener("click", async () => {
  if (!selectedBookingId) return;
  try {
    await api(`/api/bookings/${selectedBookingId}/notes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ notes: $("booking-notes").value }),
    });
    await refreshShop();
    toast("Note saved.");
  } catch (error) {
    showBanner(error.message);
  }
});

$("move-booking").addEventListener("click", async () => {
  if (!selectedBookingId) return;
  try {
    await api(`/api/bookings/${selectedBookingId}/reschedule`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slot: $("booking-slot").value }),
    });
    await refreshShop();
    toast("Appointment rescheduled.");
  } catch (error) {
    showBanner(error.message);
  }
});

$("cancel-booking").addEventListener("click", async () => {
  if (!selectedBookingId) return;
  const booking = selectedBooking();
  if (!booking) return;
  const confirmed = await confirmCancel(booking);
  if (!confirmed) return;
  try {
    await api(`/api/bookings/${booking.id}/cancel`, { method: "POST" });
    selectedBookingId = null;
    document.body.dataset.record = "";
    await refreshShop();
    toast("Job cancelled. The appointment is open again.");
  } catch (error) {
    showBanner(error.message);
  }
});

$("schedule-day").addEventListener("change", () => {
  selectedDay = $("schedule-day").value;
  renderSlots();
});

$("logout").addEventListener("click", async () => {
  try {
    await api("/api/logout", { method: "POST" });
    clearInterval(pollTimer);
    stopListening();
    cancelSpeech();
    sessionStorage.removeItem("callproof.callId");
    window.location.replace("/login");
  } catch (error) {
    showBanner(error.message);
  }
});

$("booking-filter").addEventListener("change", renderBookings);
$("inbox-filter").addEventListener("change", renderInbox);
$("call-filter").addEventListener("change", () => {
  selectedHistoryId = null;
  renderHistory();
});

$("history").addEventListener("click", (event) => {
  const row = event.target.closest("[data-call]");
  if (!row) return;
  selectedHistoryId = row.dataset.call;
  document.body.dataset.record = "open";
  renderHistory();
  revealRecord();
});

$("history-detail").addEventListener("click", async (event) => {
  const back = event.target.closest("[data-back-calls]");
  const job = event.target.closest("[data-open-booking]");
  const close = event.target.closest("[data-close-call]");
  if (back) {
    document.body.dataset.record = "";
    return;
  }
  if (job) {
    openJob(job.dataset.openBooking);
    return;
  }
  if (close) {
    try {
      await api(`/api/calls/${close.dataset.closeCall}/hangup`, { method: "POST" });
      await refreshShop();
    } catch (error) {
      showBanner(error.message);
    }
  }
});

$("bookings").addEventListener("click", (event) => {
  const button = event.target.closest("[data-open-booking]");
  if (!button) return;
  openJob(button.dataset.openBooking);
});

$("open-work").addEventListener("click", (event) => {
  const button = event.target.closest("[data-open-call]");
  if (!button) return;
  openCallRecord(button.dataset.openCall);
});

$("messages").addEventListener("click", async (event) => {
  const open = event.target.closest("[data-open-call]");
  if (open) {
    openCallRecord(open.dataset.openCall);
    return;
  }
  const button = event.target.closest("[data-handle]");
  if (!button) return;
  try {
    await api(`/api/messages/${button.dataset.handle}/handle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ handled: button.dataset.handled === "1" }),
    });
    await refreshShop();
  } catch (error) {
    showBanner(error.message);
  }
});

$("search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 180);
});

$("search-results").addEventListener("click", (event) => {
  const callBtn = event.target.closest("[data-search-call]");
  const bookingBtn = event.target.closest("[data-search-booking]");
  const inboxBtn = event.target.closest("[data-search-inbox]");
  if (callBtn) openCallRecord(callBtn.dataset.searchCall);
  else if (bookingBtn) openJob(bookingBtn.dataset.searchBooking);
  else if (inboxBtn) setView("inbox");
  $("search-results").hidden = true;
});

if (recognizer) {
  recognizer.onresult = (event) => {
    let interim = "";
    for (let i = event.resultIndex; i < event.results.length; i += 1) {
      const piece = event.results[i][0].transcript.trim();
      if (!piece) continue;
      if (event.results[i].isFinal) {
        listenBuffer = `${listenBuffer} ${piece}`.trim();
      } else {
        interim = `${interim} ${piece}`.trim();
      }
    }
    $("utterance").value = listenBuffer || interim;
    if (listenBuffer || interim) armSilenceSend();
  };

  recognizer.onerror = (event) => {
    listening = false;
    const error = event.error || "";
    if (error === "not-allowed" || error === "service-not-allowed") {
      awaitingCaller = false;
      setHint("Microphone access is blocked. Type the caller line instead.");
      if (currentCall && currentCall.status === "active") {
        $("call-state").textContent = STEP_COPY[currentCall.step] || "Waiting for a typed reply.";
      }
      return;
    }
    if (error === "aborted") return;
    if (error === "no-speech") {
      setHint("Still listening. Say the reply, or type it.");
      return;
    }
    setHint("Could not hear that. Type the line or press Listen.");
  };

  recognizer.onend = async () => {
    listening = false;
    if (!awaitingCaller || !callIsOpen() || speaking || sending) return;
    const heard = ($("utterance").value || listenBuffer).trim();
    if (heard) {
      listenBuffer = "";
      $("utterance").value = "";
      awaitingCaller = false;
      await send(heard);
      return;
    }
    listenRestarts += 1;
    if (listenRestarts > 8) {
      awaitingCaller = false;
      $("call-state").textContent = STEP_COPY[currentCall.step] || "Waiting for a reply.";
      setHint("I didn't hear a reply. Press Listen, or type the line.");
      return;
    }
    setTimeout(() => startListening(), 450);
  };
}

if (window.speechSynthesis) {
  refreshVoices();
  window.speechSynthesis.addEventListener("voiceschanged", refreshVoices);
}

async function boot() {
  const saved = sessionStorage.getItem("callproof.callId");
  setView(location.hash.slice(1) || "today");
  renderIdle();
  updateMuteButton();
  try {
    const health = await api("/api/health");
    deskSpeech.cartesia = Boolean(health.cartesia);
    deskSpeech.deepgram = Boolean(health.deepgram);
    if ($("inbox-note")) {
      $("inbox-note").textContent = "Urgent messages appear first.";
    }
    const alerts = Array.isArray(health.notifications) ? health.notifications : [];
    $("service-status").innerHTML = `
      <div><span>Phone line</span><strong>${health.live_phone ? "Configured" : "Not set up"}</strong></div>
      <div><span>Alerts</span><strong>${alerts.length ? "Configured" : "Off"}</strong></div>`;
    await refreshShop();
    if (saved) {
      try {
        const call = await api(`/api/calls/${saved}`);
        if (call.status === "active" && call.source !== "phone") {
          renderCall(call);
          setHint("Practice call restored. Press Listen, or type the reply. The desk will wait.");
        } else {
          sessionStorage.removeItem("callproof.callId");
          syncLiveLine();
        }
      } catch {
        sessionStorage.removeItem("callproof.callId");
        renderIdle();
      }
    }
    if (window.matchMedia("(max-width: 860px)").matches) {
      document.body.dataset.record = "";
    }
    pollTimer = setInterval(() => {
      refreshShop()
        .then(() => { $("connection").hidden = true; })
        .catch(() => { $("connection").hidden = false; });
    }, 2000);
  } catch (error) {
    $("slots").innerHTML = "";
    $("open-work").innerHTML = `<p class="empty">The shop book could not be loaded.</p>`;
    showBanner(error.message);
  }
}

let toastTimer = null;
function toast(message) {
  const node = $("toast");
  clearTimeout(toastTimer);
  node.textContent = message;
  node.hidden = false;
  toastTimer = setTimeout(() => { node.hidden = true; }, 3200);
}

function clearSearch() {
  clearTimeout(searchTimer);
  $("search").value = "";
  $("search-results").hidden = true;
  $("search-results").innerHTML = "";
}

function confirmCancel(booking) {
  const dialog = $("confirm-dialog");
  $("confirm-text").textContent = `${booking.customer_name}'s appointment on ${slotLabel(booking.slot)} will be cancelled, and the time will become available again.`;
  return new Promise((resolve) => {
    const finish = (value) => {
      dialog.close();
      cleanup();
      resolve(value);
    };
    const yes = () => finish(true);
    const no = () => finish(false);
    const cancel = (event) => { event.preventDefault(); finish(false); };
    function cleanup() {
      $("confirm-yes").removeEventListener("click", yes);
      $("confirm-no").removeEventListener("click", no);
      dialog.removeEventListener("cancel", cancel);
    }
    $("confirm-yes").addEventListener("click", yes);
    $("confirm-no").addEventListener("click", no);
    dialog.addEventListener("cancel", cancel);
    dialog.showModal();
    $("confirm-no").focus();
  });
}

function updateMuteButton() {
  $("mute").textContent = soundOff ? "Sound off" : "Sound on";
  $("mute").setAttribute("aria-pressed", soundOff ? "true" : "false");
}

$("mute").addEventListener("click", () => {
  soundOff = !soundOff;
  try { localStorage.setItem("callproof.soundOff", soundOff ? "1" : "0"); } catch {}
  if (soundOff) {
    cancelSpeech();
    setActivity("");
    if (callIsOpen()) {
      $("call-state").textContent = STEP_COPY[currentCall.step] || "Waiting for a reply.";
      setHint("Sound is off. Press Listen, or type the reply.");
    }
  }
  updateMuteButton();
});

$("idle-start").addEventListener("click", () => $("start").click());
$("inbox-type").addEventListener("change", renderInbox);

document.querySelectorAll("[data-go]").forEach((button) => {
  button.addEventListener("click", () => {
    document.body.dataset.record = "";
    if (button.dataset.go === "jobs") selectedBookingId = null;
    setView(button.dataset.go);
    if (window.matchMedia("(max-width: 860px)").matches) document.body.dataset.record = "";
  });
});

document.querySelectorAll("[data-summary]").forEach((button) => {
  button.addEventListener("click", () => {
    const target = button.dataset.summary;
    if (target === "slots") {
      $("schedule-panel").scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    clearSearch();
    document.body.dataset.record = "";
    if (target === "jobs") {
      selectedBookingId = null;
      $("booking-filter").value = "booked";
      setView("jobs");
    } else {
      $("inbox-filter").value = "open";
      $("inbox-type").value = target === "urgent" ? "transfer" : "all";
      setView("inbox");
    }
    renderHistory();
    renderBookings();
    renderInbox();
  });
});

$("recent-calls").addEventListener("click", (event) => {
  const button = event.target.closest("[data-recent-call]");
  if (button) openCallRecord(button.dataset.recentCall);
});

$("week-schedule").addEventListener("click", (event) => {
  const button = event.target.closest("[data-booking]");
  if (button) openJob(button.dataset.booking);
});

$("back-jobs").addEventListener("click", () => {
  selectedBookingId = null;
  document.body.dataset.record = "";
  renderBookings();
  renderBookingDetail();
});

$("booking-open-call").addEventListener("click", () => {
  const booking = selectedBooking();
  if (booking) openCallRecord(booking.call_id);
});

$("quick-replies").addEventListener("click", (event) => {
  const button = event.target.closest("[data-reply]");
  if (button && !sending) send(button.dataset.reply);
});

$("call-links").addEventListener("click", (event) => {
  const call = event.target.closest("[data-extra-call]");
  const job = event.target.closest("[data-extra-job]");
  if (call) openCallRecord(call.dataset.extraCall);
  if (job) openJob(job.dataset.extraJob);
});

["open-work", "history-detail"].forEach((id) => {
  $(id).addEventListener("click", async (event) => {
    const copy = event.target.closest("[data-copy-call]");
    if (copy) {
      const call = relatedCall(copy.dataset.copyCall);
      if (!call) return;
      try {
        await navigator.clipboard.writeText(callSummary(call));
        toast("Call details copied.");
      } catch {
        showBanner("Could not copy the call details.");
      }
      return;
    }
    const button = event.target.closest("[data-handle]");
    if (!button) return;
    button.disabled = true;
    try {
      await api(`/api/messages/${button.dataset.handle}/handle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ handled: button.dataset.handled === "1" }),
      });
      await refreshShop();
      toast(button.dataset.handled === "1" ? "Message marked as handled." : "Message reopened.");
    } catch (error) {
      button.disabled = false;
      showBanner(error.message);
    }
  });
});

document.addEventListener("keydown", (event) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "");
  if (event.key === "/" && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault();
    $("search").focus();
  }
  if (event.key === "Escape") $("search-results").hidden = true;
});

document.addEventListener("click", (event) => {
  if (!event.target.closest(".search-wrap")) $("search-results").hidden = true;
});

$("search").addEventListener("focus", () => {
  if ($("search").value.trim() && $("search-results").innerHTML) $("search-results").hidden = false;
});

window.addEventListener("hashchange", () => {
  setView(location.hash.slice(1) || "today");
});

boot();
