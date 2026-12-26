const $ = (id) => document.getElementById(id);

const SLOT_ORDER = [
  "Tomorrow 9:00 AM",
  "Tomorrow 11:00 AM",
  "Tomorrow 2:00 PM",
  "Tomorrow 4:00 PM",
];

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
  done: "This call is finished.",
};

const STATUS_COPY = {
  active: "On the line",
  booked: "Booked",
  transferred: "Transferred",
  callback: "Shop will call back",
  abandoned: "Hung up",
};

const KIND_COPY = {
  booking: "Booking",
  transfer: "Urgent transfer",
  callback: "Callback",
  cancel: "Cancelled",
  reschedule: "Rescheduled",
  abandoned: "Hung up",
};

const PAGE_COPY = {
  today: ["Shop floor", "Today"],
  calls: ["Customer records", "Calls"],
  jobs: ["Tomorrow", "Jobs"],
  inbox: ["Follow-up", "Inbox"],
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
    .replaceAll(">", "&gt;");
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

async function speak(text) {
  if (!text) return;
  cancelSpeech();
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

function tomorrowLabel() {
  const date = new Date();
  date.setDate(date.getDate() + 1);
  return date.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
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
  document.body.dataset.view = view;
  ["today", "calls", "jobs", "inbox"].forEach((name) => {
    $(`view-${name}`).hidden = name !== view;
  });
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.setAttribute("aria-selected", tab.dataset.view === view ? "true" : "false");
  });
  const copy = PAGE_COPY[view] || PAGE_COPY.today;
  $("page-kicker").textContent = copy[0];
  $("page-title").textContent = copy[1];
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
    const state = call.status !== "active" || index < current ? "done" : index === current ? "now" : "";
    return `<li class="${state}">${esc(label)}</li>`;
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
  $("call-state").textContent = "When a customer calls the shop number, their conversation will show here.";
  $("intake").hidden = true;
  renderProgress(null);
  $("transcript").innerHTML = `<p class="empty">The line is quiet. A practice call lets you walk the same intake a customer hears.</p>`;
  setHint("A real inbound call runs on the phone line. Practice call is for this desk. Say “go back” to correct the last answer.");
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
  fillIntakeField("intake-slot", intake.slot);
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
  if (call.status === "booked") return "The appointment is on tomorrow’s book.";
  if (call.status === "transferred") return "This sounded urgent, so the call was transferred. Nothing was booked.";
  if (call.status === "callback") return "No times were open. The shop has a callback message.";
  if (call.status === "abandoned") return "The call ended before the job was finished.";
  return STEP_COPY.done;
}

function renderCall(call, { phoneWatch = false } = {}) {
  currentCall = call;
  callId = call.id;
  watchingPhone = phoneWatch;
  if (!phoneWatch) sessionStorage.setItem("callproof.callId", call.id);
  setMode(call.status);
  $("status").textContent = phoneWatch
    ? (call.status === "active" ? "Customer on the phone line" : STATUS_COPY[call.status] || call.status)
    : (STATUS_COPY[call.status] || call.status);
  $("line-kind").textContent = sourceLabel(call);
  $("call-heading").textContent = callerName(call);
  $("call-state").textContent = outcomeCopy(call);
  renderProgress(call);
  renderIntake(call.intake || {});
  $("transcript").innerHTML = transcriptHtml(call);
  $("transcript").scrollTop = $("transcript").scrollHeight;
  setComposerEnabled(call.status === "active" && !phoneWatch);
  setCallButtons();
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
  $("slots").innerHTML = SLOT_ORDER.map((slot) => {
    const booking = taken.get(slot);
    const who = booking ? booking.customer_name : "Open";
    const selected = booking && booking.id === selectedBookingId ? " selected" : "";
    const bookingAttr = booking ? ` data-booking="${booking.id}"` : "";
    return `<li class="${booking ? "taken" : "open"}${selected}"><button type="button" class="slot-row"${bookingAttr}><span class="when">${esc(slot.replace("Tomorrow ", ""))}</span><span class="who">${esc(who)}</span></button></li>`;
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
  $("booking-summary").textContent = `${booking.customer_name} · ${booking.slot.replace("Tomorrow ", "")}`;
  $("booking-meta").textContent = `${booking.issue} · ${booking.address} · ${booking.phone}${booking.status === "cancelled" ? " · cancelled" : ""}`;
  $("booking-notes").value = booking.notes || "";
  const open = SLOT_ORDER.filter((slot) => slot === booking.slot || !bookedBySlot().has(slot));
  $("booking-slot").innerHTML = open.map((slot) => `<option value="${esc(slot)}">${esc(slot)}</option>`).join("");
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

function renderOpenWork() {
  const open = shop.messages.filter((row) => !row.handled).slice(0, 6);
  renderList($("open-work"), open, "Nothing waiting.", (row) => {
    const call = relatedCall(row.call_id);
    const who = call ? callerName(call) : "Customer";
    return `<article class="item ${esc(row.kind)}"><strong>${esc(who)} · ${esc(KIND_COPY[row.kind] || row.kind)}</strong><span>${esc(row.body)}</span><time>${esc(formatWhen(row.created_at))}</time><div class="item-actions"><button type="button" class="quiet" data-open-call="${esc(row.call_id)}">Open call</button></div></article>`;
  });
}

function historyRows() {
  const filter = $("call-filter").value;
  const query = $("search").value.trim().toLowerCase();
  return shop.calls.filter((call) => {
    if (filter === "open" && call.status !== "active") return false;
    if (filter === "booked" && call.status !== "booked") return false;
    if (filter === "transferred" && call.status !== "transferred") return false;
    if (!query) return true;
    const blob = `${call.id} ${JSON.stringify(call.intake)} ${JSON.stringify(call.transcript)}`.toLowerCase();
    return blob.includes(query);
  });
}

function renderHistory() {
  const rows = historyRows();
  if (selectedHistoryId && !rows.some((call) => call.id === selectedHistoryId) && rows[0]) {
    selectedHistoryId = rows[0].id;
  }
  renderList($("history"), rows, "No calls in this view.", (call) => {
    const selected = call.id === selectedHistoryId ? " selected" : "";
    return `<button type="button" class="record ${esc(call.status)}${selected}" data-call="${esc(call.id)}"><strong>${esc(callerName(call))}</strong><span><span class="chip ${esc(call.status)}">${esc(STATUS_COPY[call.status] || call.status)}</span> · ${esc(sourceLabel(call))}</span><time>${esc(formatWhen(call.started_at))}</time></button>`;
  });
  const selected = shop.calls.find((call) => call.id === selectedHistoryId);
  if (!selected) {
    $("history-detail").innerHTML = `<p class="empty">Choose a call to open the customer record.</p>`;
    return;
  }
  const intake = selected.intake || {};
  const booking = shop.bookings.find((row) => row.call_id === selected.id);
  const messages = shop.messages.filter((row) => row.call_id === selected.id);
  $("history-detail").innerHTML = `
    <button type="button" class="quiet back-calls" data-back-calls="1">Back to calls</button>
    <p class="kicker">${esc(sourceLabel(selected))} · ${esc(formatWhen(selected.started_at))}</p>
    <p class="record-lead">${esc(callerName(selected))}</p>
    <p class="section-note"><span class="chip ${esc(selected.status)}">${esc(STATUS_COPY[selected.status] || selected.status)}</span></p>
    <dl class="facts">
      <div><dt>Callback</dt><dd>${esc(intake.phone || selected.caller_id || "No callback yet")}</dd></div>
      <div><dt>Address</dt><dd>${esc(intake.address || "No address yet")}</dd></div>
      <div><dt>Issue</dt><dd>${esc(intake.issue || "No issue recorded")}</dd></div>
      <div><dt>Time</dt><dd>${esc(intake.slot || (booking ? booking.slot : "Not booked"))}</dd></div>
    </dl>
    <div class="record-actions">
      ${booking ? `<button type="button" class="quiet" data-open-booking="${booking.id}">Open job</button>` : ""}
      ${selected.status === "active" ? `<button type="button" class="danger" data-close-call="${esc(selected.id)}">Close unfinished call</button>` : ""}
    </div>
    ${messages.length ? `<p class="section-note">${esc(messages.map((row) => KIND_COPY[row.kind] || row.kind).join(" · "))}</p>` : ""}
    <div class="transcript">${transcriptHtml(selected)}</div>
  `;
}

function renderBookings() {
  const filter = $("booking-filter").value;
  const query = $("search").value.trim().toLowerCase();
  const rows = shop.bookings.filter((row) => {
    if (filter !== "all" && row.status !== filter) return false;
    if (!query) return true;
    return `${row.customer_name} ${row.phone} ${row.address} ${row.issue} ${row.slot} ${row.notes || ""}`.toLowerCase().includes(query);
  });
  renderList($("bookings"), rows, "No jobs in this view.", (row) => {
    const selected = row.id === selectedBookingId ? " selected" : "";
    return `<button type="button" class="record${selected}" data-open-booking="${row.id}"><strong>${esc(row.customer_name)} · ${esc(row.slot.replace("Tomorrow ", ""))}</strong><span>${esc(row.issue)} · ${esc(row.address)}</span><span>${esc(row.phone)}${row.notes ? ` · ${esc(row.notes)}` : ""}</span><time>${esc(row.status)}</time></button>`;
  });
}

function renderInbox() {
  const filter = $("inbox-filter").value;
  const query = $("search").value.trim().toLowerCase();
  const rows = shop.messages.filter((row) => {
    if (filter === "open" && row.handled) return false;
    if (filter === "handled" && !row.handled) return false;
    if (!query) return true;
    const call = relatedCall(row.call_id);
    return `${row.kind} ${row.body} ${row.call_id} ${call ? callerName(call) : ""}`.toLowerCase().includes(query);
  });
  renderList($("messages"), rows, "No messages in this view.", (row) => {
    const call = relatedCall(row.call_id);
    const who = call ? callerName(call) : "Customer";
    return `<article class="item ${esc(row.kind)}"><strong>${esc(who)} · ${esc(KIND_COPY[row.kind] || row.kind)}</strong><span>${esc(row.body)}</span><time>${esc(formatWhen(row.created_at))}</time><div class="item-actions"><button type="button" class="quiet" data-open-call="${esc(row.call_id)}">Open call</button><button type="button" class="quiet" data-handle="${row.id}" data-handled="${row.handled ? "0" : "1"}">${row.handled ? "Reopen" : "Mark handled"}</button></div></article>`;
  });
}

function renderDeskMeta() {
  const openSlots = SLOT_ORDER.length - openBookings().length;
  const waiting = shop.messages.filter((row) => !row.handled).length;
  $("desk-meta").textContent = `${openSlots} open ${openSlots === 1 ? "time" : "times"} · ${waiting} waiting`;
  $("tomorrow-date").textContent = tomorrowLabel();
}

function livePhoneCall() {
  return shop.calls.find((call) => call.source === "phone" && call.status === "active") || null;
}

function syncLiveLine() {
  if (callIsOpen()) return;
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

function renderShop() {
  renderSlots();
  renderBookingDetail();
  renderOpenWork();
  renderHistory();
  renderBookings();
  renderInbox();
  renderDeskMeta();
  syncLiveLine();
}

function currentShopStamp(bookings, messages, calls) {
  return JSON.stringify({
    bookings,
    messages,
    calls: calls.map((call) => [call.id, call.status, call.step, call.updated_at, (call.transcript || []).length, call.intake]),
  });
}

async function refreshShop() {
  const [bookings, messages, calls] = await Promise.all([
    api("/api/bookings"),
    api("/api/messages"),
    api("/api/calls"),
  ]);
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
    `Time: ${intake.slot || ""}`,
  ].join("\n");
}

function revealRecord() {
  if (!window.matchMedia("(max-width: 860px)").matches) return;
  const detail = document.body.dataset.view === "jobs" ? $("booking-detail") : $("history-detail");
  detail?.scrollIntoView({ block: "start" });
}

function openCallRecord(id) {
  selectedHistoryId = id;
  document.body.dataset.record = "open";
  setView("calls");
  $("search-results").hidden = true;
  revealRecord();
}

function openJob(id) {
  selectedBookingId = Number(id);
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
      bits.push(`<button type="button" data-search-call="${esc(call.id)}">Call · ${esc(call.intake?.name || call.id)} · ${esc(STATUS_COPY[call.status] || call.status)}</button>`);
    });
    result.bookings.slice(0, 4).forEach((row) => {
      bits.push(`<button type="button" data-search-booking="${row.id}">Job · ${esc(row.customer_name)} · ${esc(row.slot)}</button>`);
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
    if (tab.dataset.view !== "calls" && tab.dataset.view !== "jobs") {
      document.body.dataset.record = "";
    }
    setView(tab.dataset.view);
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
  await speak(last.text);
  if (callIsOpen()) startListening({ resetRestarts: true });
});

$("copy-call").addEventListener("click", async () => {
  if (!currentCall) return;
  try {
    await navigator.clipboard.writeText(callSummary(currentCall));
    setHint("Call details copied.");
  } catch {
    showBanner("Could not copy the call details.");
  }
});

$("say-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("utterance").value.trim();
  if (!text) return;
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
    setHint("Shop note saved.");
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
    setHint("Job moved.");
  } catch (error) {
    showBanner(error.message);
  }
});

$("cancel-booking").addEventListener("click", async () => {
  if (!selectedBookingId) return;
  const booking = selectedBooking();
  if (!booking) return;
  try {
    await api(`/api/bookings/${selectedBookingId}/cancel`, { method: "POST" });
    selectedBookingId = null;
    document.body.dataset.record = "";
    await refreshShop();
    setHint("Job cancelled. That time is open again.");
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
  setView("today");
  renderIdle();
  $("tomorrow-date").textContent = tomorrowLabel();
  try {
    const health = await api("/api/health");
    deskSpeech.cartesia = Boolean(health.cartesia);
    deskSpeech.deepgram = Boolean(health.deepgram);
    if ($("inbox-note")) {
      $("inbox-note").textContent = health.live_phone
        ? "The phone line can take inbound calls. Handle these before the next customer."
        : "Messages stay in this app. A live phone line still needs a public URL.";
    }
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
    pollTimer = setInterval(() => {
      refreshShop().catch(() => {});
    }, 2000);
  } catch (error) {
    $("slots").innerHTML = "";
    $("open-work").innerHTML = `<p class="empty">The shop book could not be loaded.</p>`;
    showBanner(error.message);
  }
}

boot();
