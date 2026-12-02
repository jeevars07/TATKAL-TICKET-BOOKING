"use strict";

/* =====================================================================
   Smart Tatkal Booking Assistant: dashboard (simulator)
   Talks to the Flask JSON API under /api.
   ===================================================================== */

const API = "/api";
const SEED_DAYS = 10;          // same as SEED_DAYS in app/config.py
const TATKAL_SURCHARGE = 30;   // same as TATKAL_SURCHARGE_PERCENT in app/config.py
const MAX_PAX = { GENERAL: 6, TATKAL: 4 };
const POLL_MS = 10000;
const COUNTDOWN_KEY = "tatkal.openingTime";

const DOT = " \u00B7 ";
const ARROW = " \u2192 ";

const CLASSES = ["SL", "3A", "2A", "1A"];
const CLASS_NAMES = { SL: "Sleeper", "3A": "AC 3 Tier", "2A": "AC 2 Tier", "1A": "First AC" };
const GENDERS = { M: "Male", F: "Female", O: "Other" };
const BERTHS = {
  NO_PREF: "No preference", LB: "Lower", MB: "Middle", UB: "Upper", SL: "Side lower", SU: "Side upper",
};
const STATUS_LABELS = {
  PENDING: "Pending",
  CAPTCHA_PENDING: "Awaiting CAPTCHA",
  PAYMENT_PENDING: "Awaiting payment",
  CONFIRMED: "Confirmed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
};
const ACTIVE = ["PENDING", "CAPTCHA_PENDING", "PAYMENT_PENDING"];
const CANCELLABLE = [...ACTIVE, "CONFIRMED"];

const state = {
  trains: [],
  stations: [],
  passengers: [],
  bookings: [],
  history: [],
  selected: new Set(),     // ticked passenger ids
  editingId: null,         // passenger being edited
  currentTrain: null,
  seen: new Map(),         // booking id -> last known status (for notifications)
  latestKey: null,
  online: null,
  submitting: false,
  target: null,            // countdown target (ms since epoch)
  cdNotified: false,
};

/* ---------- tiny helpers ---------- */
const $ = (id) => document.getElementById(id);
const pad = (n) => String(n).padStart(2, "0");

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

// Local date as YYYY-MM-DD (toISOString would shift the day because it uses UTC).
function isoDate(d) {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function addDays(n) {
  const d = new Date();
  d.setDate(d.getDate() + n);
  return d;
}
function localDateTimeValue(d) {
  return `${isoDate(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function money(n) {
  return n == null ? "\u2014" : "\u20B9" + Number(n).toLocaleString("en-IN");
}
function formatDate(iso) {
  const d = new Date(iso + "T00:00:00");
  return isNaN(d) ? iso : d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
}
// The database stores UTC times like "2026-11-26 06:30:00"; show them in local time.
function formatDbTime(s) {
  if (!s) return "";
  const d = new Date(String(s).replace(" ", "T") + "Z");
  return isNaN(d) ? s : d.toLocaleString("en-IN", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}
function badge(status) {
  return `<span class="badge badge-${esc(String(status).toLowerCase())}">${esc(STATUS_LABELS[status] || status)}</span>`;
}
function perTicketFare(train, cls, quota) {
  const base = train && train.fares ? train.fares[cls] : null;
  if (!base) return null;
  return quota === "TATKAL" ? base + Math.floor((base * TATKAL_SURCHARGE + 50) / 100) : base;
}
function newAttemptKey() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replaceAll("-", "");
  return Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join("");
}

/* ---------- notifications ---------- */
function toast(message, type = "info", ms = 5000) {
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.setAttribute("role", type === "error" ? "alert" : "status");
  el.textContent = message;
  el.title = "Click to dismiss";
  el.addEventListener("click", () => el.remove());
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), ms);
}

/* ---------- API helper (with timeout and friendly errors) ---------- */
async function api(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const res = await fetch(API + path, {
      ...options,
      headers: options.body ? { "Content-Type": "application/json" } : {},
      signal: controller.signal,
    });
    let data = null;
    try { data = await res.json(); } catch { /* response was not JSON */ }
    if (!res.ok || !data || data.ok === false) {
      const err = new Error((data && data.error && data.error.message) || `Request failed (${res.status}).`);
      err.code = data && data.error ? data.error.code : null;
      err.bookingId = data ? data.booking_id : null;
      throw err;
    }
    return data;
  } catch (e) {
    if (e.name === "AbortError") throw new Error("The server took too long to respond (timeout).");
    if (e instanceof TypeError) throw new Error("Cannot reach the server. Is run.py still running?");
    throw e;
  } finally {
    clearTimeout(timer);
  }
}
const send = (method, path, obj) =>
  api(path, { method, body: obj === undefined ? undefined : JSON.stringify(obj) });

/* =====================================================================
   Reference data (stations and trains)
   ===================================================================== */
async function loadReference() {
  const [s, t] = await Promise.all([api("/stations"), api("/trains")]);
  state.stations = s.stations;
  state.trains = t.trains;

  const stationOptions = '<option value="">Select&hellip;</option>' + state.stations
    .map((st) => `<option value="${esc(st.code)}">${esc(st.name)} (${esc(st.code)})</option>`)
    .join("");
  $("source").innerHTML = stationOptions;
  $("destination").innerHTML = stationOptions;

  $("trainNumberList").innerHTML = state.trains
    .map((tr) => `<option value="${esc(tr.train_number)}">${esc(tr.train_name)}</option>`).join("");
  $("trainNameList").innerHTML = state.trains
    .map((tr) => `<option value="${esc(tr.train_name)}">${esc(tr.train_number)}</option>`).join("");
}

function onTrainChanged(from) {
  const prev = state.currentTrain;
  const typed = (from === "number" ? $("trainNumber").value : $("trainName").value).trim();
  const train = from === "number"
    ? state.trains.find((t) => t.train_number === typed)
    : state.trains.find((t) => t.train_name.toLowerCase() === typed.toLowerCase());

  state.currentTrain = train || null;
  if (train) {
    $("trainNumber").value = train.train_number;
    $("trainName").value = train.train_name;
    $("source").value = train.source_code;
    $("destination").value = train.destination_code;
  } else if (prev) {
    // The old match no longer applies: clear the other (auto-filled) field.
    if (from === "number") $("trainName").value = "";
    else $("trainNumber").value = "";
  }

  const long = typed.length >= (from === "number" ? 5 : 3);
  $("trainHint").textContent = !train && long
    ? "No such train in the simulator. Pick one from the suggestions." : "";

  renderTrainDetails();
  updateFareEstimate();
  refreshAvailability();
}

function renderTrainDetails() {
  const box = $("trainDetails");
  const t = state.currentTrain;
  if (!t) {
    box.innerHTML = '<p class="muted">Enter a train number or name to see its details.</p>';
    return;
  }
  const cls = $("classCode").value;
  const next = t.arrival_day_offset > 0
    ? ` <small>(+${t.arrival_day_offset} day${t.arrival_day_offset > 1 ? "s" : ""})</small>` : "";
  const fareRows = CLASSES.map((c) => `
    <tr class="${c === cls ? "selected" : ""}">
      <td>${c}${DOT}${CLASS_NAMES[c]}</td>
      <td>${money(perTicketFare(t, c, "GENERAL"))}</td>
      <td>${money(perTicketFare(t, c, "TATKAL"))}</td>
    </tr>`).join("");

  box.innerHTML = `
    <div class="train-title"><span class="train-no">${esc(t.train_number)}</span>${esc(t.train_name)}</div>
    <div class="route">
      <div><strong>${esc(t.departure_time)}</strong><span>${esc(t.source_name)} (${esc(t.source_code)})</span></div>
      <div class="route-line"><span>${t.distance_km} km</span></div>
      <div><strong>${esc(t.arrival_time)}${next}</strong><span>${esc(t.destination_name)} (${esc(t.destination_code)})</span></div>
    </div>
    <table class="fare-table">
      <thead><tr><th>Class</th><th>General fare</th><th>Tatkal fare</th></tr></thead>
      <tbody>${fareRows}</tbody>
    </table>`;
}

function updateFareEstimate() {
  const per = perTicketFare(state.currentTrain, $("classCode").value, $("quota").value);
  const count = parseInt($("paxCount").value, 10);
  $("fareEstimate").textContent = per && count > 0
    ? `${money(per * count)} (${count} \u00D7 ${money(per)})` : "\u2014";
}

/* =====================================================================
   Seat availability
   ===================================================================== */
let availToken = 0;

async function refreshAvailability() {
  const box = $("availability");
  const train = state.currentTrain;
  const date = $("journeyDate").value;
  if (!train || !date) {
    box.innerHTML = '<p class="muted">Choose a train and a journey date to see seats.</p>';
    return;
  }
  const token = ++availToken;
  try {
    const data = await api(
      `/availability?train_number=${encodeURIComponent(train.train_number)}&date=${encodeURIComponent(date)}`
    );
    if (token !== availToken) return;  // a newer request replaced this one
    renderAvailability(data.availability);
  } catch (e) {
    if (token === availToken) box.innerHTML = `<p class="error-text">${esc(e.message)}</p>`;
  }
}

function renderAvailability(av) {
  const selected = $("classCode").value;
  let total = 0;
  const count = (n) => `<b class="${n > 0 ? "ok" : "none"}">${n > 0 ? n : "Full"}</b>`;

  const tiles = CLASSES.map((c) => {
    const g = av.classes[c].GENERAL.available;
    const t = av.classes[c].TATKAL.available;
    total += g + t;
    return `
      <div class="avail ${c === selected ? "selected" : ""}">
        <div class="avail-class">${c}<small>${CLASS_NAMES[c]}</small></div>
        <div class="avail-row"><span>General</span>${count(g)}</div>
        <div class="avail-row"><span>Tatkal</span>${count(t)}</div>
      </div>`;
  }).join("");

  const note = total === 0
    ? '<p class="hint">No seats listed: sold out, or outside the 10-day demo window.</p>' : "";
  const stamp = new Date().toLocaleTimeString("en-IN");
  $("availability").innerHTML =
    `<div class="avail-grid">${tiles}</div>${note}<p class="hint">Updated ${esc(stamp)}</p>`;
}

/* =====================================================================
   Passengers
   ===================================================================== */
function maxPassengers() {
  return MAX_PAX[$("quota").value] || 6;
}

async function loadPassengers() {
  const data = await api("/passengers");
  state.passengers = data.passengers;
  const ids = new Set(state.passengers.map((p) => p.id));
  for (const id of [...state.selected]) if (!ids.has(id)) state.selected.delete(id);
  renderPassengers();
  syncPaxCount();
}

function renderPassengers() {
  const list = $("passengerList");
  if (!state.passengers.length) {
    list.innerHTML = '<p class="muted">No saved passengers yet. Add one below.</p>';
    return;
  }
  list.innerHTML = state.passengers.map((p) => `
    <div class="passenger">
      <label class="pcheck">
        <input type="checkbox" data-id="${p.id}" ${state.selected.has(p.id) ? "checked" : ""}>
        <span><strong>${esc(p.name)}</strong>
          <small>${p.age} yrs${DOT}${esc(GENDERS[p.gender] || p.gender)}${DOT}${esc(BERTHS[p.berth_preference] || p.berth_preference)}</small>
        </span>
      </label>
      <div class="row-actions">
        <button type="button" class="btn-link" data-edit="${p.id}">Edit</button>
        <button type="button" class="btn-link danger" data-delete="${p.id}">Delete</button>
      </div>
    </div>`).join("");
}

function syncPaxCount() {
  const n = state.selected.size;
  $("paxSelected").textContent = `${n} selected`;
  if (n > 0) $("paxCount").value = n;
  updateFareEstimate();
}

function onPassengerToggle(id, checked, input) {
  if (checked) {
    if (state.selected.size >= maxPassengers()) {
      input.checked = false;
      toast(`A ${$("quota").value} booking allows at most ${maxPassengers()} passengers.`, "error");
      return;
    }
    state.selected.add(id);
  } else {
    state.selected.delete(id);
  }
  syncPaxCount();
}

function resetPassengerForm() {
  state.editingId = null;
  $("passengerForm").reset();
  $("passengerFormTitle").textContent = "Add a passenger";
  $("passengerSaveBtn").textContent = "Save passenger";
  $("passengerCancelBtn").hidden = true;
}

function startEdit(id) {
  const p = state.passengers.find((x) => x.id === id);
  if (!p) return;
  state.editingId = id;
  $("pName").value = p.name;
  $("pAge").value = p.age;
  $("pGender").value = p.gender;
  $("pBerth").value = p.berth_preference;
  $("passengerFormTitle").textContent = `Edit passenger: ${p.name}`;
  $("passengerSaveBtn").textContent = "Update passenger";
  $("passengerCancelBtn").hidden = false;
  $("passengerForm").scrollIntoView({ behavior: "smooth", block: "center" });
  $("pName").focus();
}

async function savePassenger(ev) {
  ev.preventDefault();
  const body = {
    name: $("pName").value,
    age: $("pAge").value,
    gender: $("pGender").value,
    berth_preference: $("pBerth").value,
  };
  const btn = $("passengerSaveBtn");
  btn.disabled = true;
  try {
    if (state.editingId) {
      await send("PUT", `/passengers/${state.editingId}`, body);
      toast("Passenger updated.", "success");
    } else {
      const res = await send("POST", "/passengers", body);
      if (state.selected.size < maxPassengers()) state.selected.add(res.passenger.id);
      toast("Passenger saved.", "success");
    }
    resetPassengerForm();
    await loadPassengers();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
  }
}

async function deletePassenger(id) {
  const p = state.passengers.find((x) => x.id === id);
  if (!confirm(`Delete saved passenger "${p ? p.name : "#" + id}"? Existing bookings keep their own copy.`)) return;
  try {
    await send("DELETE", `/passengers/${id}`);
    state.selected.delete(id);
    if (state.editingId === id) resetPassengerForm();
    toast("Passenger deleted.", "success");
    await loadPassengers();
  } catch (e) {
    toast(e.message, "error");
  }
}

/* =====================================================================
   Creating a booking
   ===================================================================== */
function setSubmitting(on) {
  state.submitting = on;
  $("bookBtn").disabled = on;
  $("bookBtn").textContent = on ? "Booking\u2026" : "Book now (simulated)";
}

async function submitBooking(ev) {
  ev.preventDefault();
  if (state.submitting) return;  // blocks double clicks

  const train = state.currentTrain;
  const ids = [...state.selected];
  const count = parseInt($("paxCount").value, 10);
  const date = $("journeyDate").value;
  const problems = [];

  if (!train) problems.push("Enter a valid train number or pick a train name.");
  else if ($("source").value !== train.source_code || $("destination").value !== train.destination_code) {
    problems.push(`Train ${train.train_number} runs from ${train.source_code} to ${train.destination_code} in this simulator.`);
  }
  if (!date) problems.push("Choose a journey date.");
  else if (date < $("journeyDate").min || date > $("journeyDate").max) {
    problems.push("Journey date must be within the next 10 days (the demo seat window).");
  }
  if (!ids.length) problems.push("Tick at least one saved passenger (add one first if the list is empty).");
  else if (count !== ids.length) problems.push(`You entered ${count} passenger(s) but ticked ${ids.length}. Make them match.`);
  else if (ids.length > maxPassengers()) problems.push(`A ${$("quota").value} booking allows at most ${maxPassengers()} passengers.`);

  if (problems.length) {
    toast(problems[0], "error", 6000);
    return;
  }

  setSubmitting(true);
  try {
    const res = await send("POST", "/bookings", {
      train_number: train.train_number,
      journey_date: date,
      class_code: $("classCode").value,
      quota: $("quota").value,
      source_code: $("source").value,
      destination_code: $("destination").value,
      passenger_ids: ids,
      attempt_key: newAttemptKey(),
    });
    state.seen.set(res.booking.id, res.booking.status);
    window.location.href = `/booking/${res.booking.id}`;
    return;
  } catch (e) {
    toast(e.message, "error", 8000);
    if (e.bookingId) {
      state.seen.set(e.bookingId, "FAILED");
      await refreshBookings();
    }
  } finally {
    setSubmitting(false);
    refreshAvailability();
  }
}

/* =====================================================================
   Bookings, status, history
   ===================================================================== */
async function refreshBookings(manual = false) {
  try {
    const [b, h] = await Promise.all([api("/bookings"), api("/history")]);
    state.bookings = b.bookings;
    state.history = h.history;
    detectChanges(state.bookings);
    renderStats();
    renderBookings();
    renderHistory();
    renderLatest();
    if (manual) toast("Refreshed.", "info", 1500);
  } catch (e) {
    if (manual) toast(e.message, "error");
  }
}

function detectChanges(bookings) {
  for (const b of bookings) {
    const before = state.seen.get(b.id);
    if (before !== undefined && before !== b.status) notifyStatus(b);
    state.seen.set(b.id, b.status);
  }
}

function notifyStatus(b) {
  if (b.status === "CONFIRMED") toast(`Booking #${b.id} confirmed. Demo PNR ${b.pnr}.`, "success", 8000);
  else if (b.status === "FAILED") toast(`Booking #${b.id} failed: ${b.failure_reason || "unknown reason"}`, "error", 8000);
  else if (b.status === "CANCELLED") toast(`Booking #${b.id} was cancelled.`, "info");
  else toast(`Booking #${b.id} is now: ${STATUS_LABELS[b.status] || b.status}.`, "info");
}

function renderStats() {
  const list = state.bookings;
  $("statTotal").textContent = list.length;
  $("statConfirmed").textContent = list.filter((b) => b.status === "CONFIRMED").length;
  $("statActive").textContent = list.filter((b) => ACTIVE.includes(b.status)).length;
  $("statFailed").textContent = list.filter((b) => b.status === "FAILED" || b.status === "CANCELLED").length;
}

function renderBookings() {
  const body = $("bookingRows");
  if (!state.bookings.length) {
    body.innerHTML = '<tr><td colspan="8" class="empty">No bookings yet. Fill in the form and press Book now.</td></tr>';
    return;
  }
  body.innerHTML = state.bookings.map((b) => `
    <tr>
      <td>#${b.id}</td>
      <td><strong>${esc(b.train_number)}</strong><br><small>${esc(b.train_name)}</small></td>
      <td>${esc(formatDate(b.journey_date))}<br><small>${esc(b.class_code)}${DOT}${esc(b.quota)}</small></td>
      <td>${b.passenger_count}</td>
      <td>${b.total_fare ? money(b.total_fare) : "\u2014"}</td>
      <td>${badge(b.status)}${b.failure_reason ? `<br><small class="error-text">${esc(b.failure_reason)}</small>` : ""}</td>
      <td>${b.pnr ? `<code>${esc(b.pnr)}</code>` : "\u2014"}</td>
      <td class="row-actions">
      ${ACTIVE.includes(b.status) ? `<a class="btn-link" href="/booking/${b.id}">Continue</a>` : ""}
      ${b.status === "CONFIRMED" ? `<a class="btn-link" href="/booking/${b.id}/ticket">Ticket</a>` : ""}
      <button type="button" class="btn-link" data-view="${b.id}">View</button>
      ${CANCELLABLE.includes(b.status) ? `<button type="button" class="btn-link danger" data-cancel="${b.id}">Cancel</button>` : ""}
      </td>
    </tr>`).join("");
}

function activityItem(h, showBooking) {
  const who = showBooking && h.booking_id ? `<strong>#${h.booking_id}</strong> ` : "";
  return `<li>
    <span class="act-time">${esc(formatDbTime(h.created_at))}</span>
    <span class="evt">${esc(String(h.event_type).replaceAll("_", " "))}</span>
    <span class="act-text">${who}${esc(h.message)}</span>
  </li>`;
}

function renderHistory() {
  const ul = $("activityLog");
  if (!state.history.length) {
    ul.innerHTML = '<li class="empty">No activity yet.</li>';
    return;
  }
  ul.innerHTML = state.history.slice(0, 30).map((h) => activityItem(h, true)).join("");
}

function seatLabel(p) {
  return p.coach ? `${p.coach}-${p.seat_number} (${p.berth_type})` : "no seat (released)";
}

function stepper(status) {
  const steps = ["Seats locked", "CAPTCHA", "Payment", "Confirmed"];
  const dead = status === "FAILED" || status === "CANCELLED";
  let done = 0;
  if (status === "CAPTCHA_PENDING") done = 1;
  else if (status === "PAYMENT_PENDING") done = 2;
  else if (status === "CONFIRMED") done = 4;
  return `<ol class="steps ${dead ? "steps-dead" : ""}">` + steps.map((label, i) => {
    let cls = "";
    if (!dead && i < done) cls = "done";
    else if (!dead && i === done && done < 4) cls = "current";
    return `<li class="${cls}">${label}</li>`;
  }).join("") + "</ol>";
}

function bookingSummaryHtml(b) {
  const pax = (b.passengers || []).map((p) =>
    `<li>${esc(p.name)} (${p.age}, ${esc(GENDERS[p.gender] || p.gender)}) \u2014 ${esc(seatLabel(p))}</li>`
  ).join("");
  return `
    <div class="latest-head">${badge(b.status)} <span>Booking #${b.id}</span></div>
    ${stepper(b.status)}
    <dl class="kv">
      <dt>Train</dt><dd>${esc(b.train_number)} ${esc(b.train_name)}</dd>
      <dt>Route</dt><dd>${esc(b.source_code)}${ARROW}${esc(b.destination_code)}</dd>
      <dt>Journey</dt><dd>${esc(formatDate(b.journey_date))}${DOT}${esc(b.class_code)}${DOT}${esc(b.quota)}</dd>
      <dt>Fare</dt><dd>${b.total_fare ? money(b.total_fare) : "\u2014"}</dd>
      <dt>PNR</dt><dd>${b.pnr ? `<code>${esc(b.pnr)}</code>` : "\u2014"}</dd>
      ${b.failure_reason ? `<dt>Reason</dt><dd class="error-text">${esc(b.failure_reason)}</dd>` : ""}
    </dl>
    ${pax ? `<strong>Passengers</strong><ul class="pax-list">${pax}</ul>` : ""}
    ${ACTIVE.includes(b.status) ? `<p><a class="btn btn-primary" href="/booking/${b.id}">Continue booking</a></p>` : ""}
    ${b.status === "CONFIRMED" ? `<p><a class="btn btn-secondary" href="/booking/${b.id}/ticket">View ticket</a></p>` : ""}`;
}

async function renderLatest() {
  const box = $("latestBooking");
  const latest = state.bookings[0];
  if (!latest) {
    state.latestKey = null;
    box.innerHTML = '<p class="muted">No bookings yet.</p>';
    return;
  }
  const key = `${latest.id}:${latest.status}:${latest.updated_at}`;
  if (key === state.latestKey) return;  // nothing changed
  state.latestKey = key;

  let detail = latest;
  try {
    detail = (await api(`/bookings/${latest.id}`)).booking;
  } catch {
    state.latestKey = null;  // try again on the next refresh
  }
  if (state.bookings[0] && state.bookings[0].id !== latest.id) return;  // a newer booking arrived
  box.innerHTML = bookingSummaryHtml(detail);
}

async function showDetail(id) {
  try {
    const data = await api(`/bookings/${id}`);
    $("detailTitle").textContent = `Booking #${data.booking.id}`;
    $("detailBody").innerHTML =
      bookingSummaryHtml(data.booking) +
      '<h4>Timeline</h4><ul class="activity">' +
      data.history.map((h) => activityItem(h, false)).join("") + "</ul>";
    if (!$("detailDialog").open) $("detailDialog").showModal();
  } catch (e) {
    toast(e.message, "error");
  }
}

async function cancelBooking(id) {
  if (!confirm(`Cancel booking #${id}? Its seats will be released.`)) return;
  try {
    await send("POST", `/bookings/${id}/cancel`);
    state.seen.set(id, "CANCELLED");
    toast(`Booking #${id} cancelled. Seats released.`, "success");
    await refreshBookings();
    refreshAvailability();
  } catch (e) {
    toast(e.message, "error");
  }
}

/* =====================================================================
   Countdown (browser only for now; Phase 6 connects it to the bot)
   ===================================================================== */
function loadCountdown() {
  let saved = null;
  try { saved = localStorage.getItem(COUNTDOWN_KEY); } catch { /* storage blocked */ }
  const t = Number(saved);
  if (saved && !isNaN(t)) {
    state.target = t;
    state.cdNotified = t <= Date.now();
    $("openAt").value = localDateTimeValue(new Date(t));
  }
}

function startCountdown() {
  const value = $("openAt").value;
  if (!value) { toast("Choose an opening time first.", "error"); return; }
  const t = new Date(value).getTime();
  if (isNaN(t)) { toast("That opening time is not valid.", "error"); return; }
  if (t <= Date.now()) { toast("That time has already passed. Choose a future time.", "error"); return; }
  state.target = t;
  state.cdNotified = false;
  try { localStorage.setItem(COUNTDOWN_KEY, String(t)); } catch { /* storage blocked */ }
  toast("Countdown started.", "success", 2500);
  tickCountdown();
}

function clearCountdown() {
  state.target = null;
  state.cdNotified = false;
  try { localStorage.removeItem(COUNTDOWN_KEY); } catch { /* storage blocked */ }
  $("openAt").value = "";
  tickCountdown();
}

function tickCountdown() {
  const out = $("countdown");
  const label = $("countdownLabel");
  if (!state.target) {
    out.textContent = "--:--:--";
    out.classList.remove("open");
    label.textContent = "No opening time set";
    return;
  }
  const diff = state.target - Date.now();
  if (diff <= 0) {
    out.textContent = "00:00:00";
    out.classList.add("open");
    label.textContent = "Booking window is open";
    if (!state.cdNotified) {
      state.cdNotified = true;
      toast("The booking window is now open.", "success", 8000);
    }
    return;
  }
  out.classList.remove("open");
  const total = Math.floor(diff / 1000);
  const d = Math.floor(total / 86400);
  const h = Math.floor((total % 86400) / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  out.textContent = `${d > 0 ? d + "d " : ""}${pad(h)}:${pad(m)}:${pad(s)}`;
  label.textContent = `Opens ${new Date(state.target).toLocaleString("en-IN")}`;
}

/* =====================================================================
   Server status and polling
   ===================================================================== */
function setOnline(on) {
  const was = state.online;
  state.online = on;
  $("serverStatus").dataset.state = on ? "online" : "offline";
  $("serverStatusText").textContent = on ? "Server online" : "Server offline";
  if (was === false && on) toast("Server is back online.", "success", 3000);
  if (was === true && !on) toast("Lost connection to the server.", "error", 6000);
}

async function poll() {
  if (document.hidden) return;
  try {
    await api("/health");
    setOnline(true);
  } catch {
    setOnline(false);
    return;
  }
  await refreshBookings();
  await refreshAvailability();
}

/* =====================================================================
   Start-up
   ===================================================================== */
function bindEvents() {
  $("trainNumber").addEventListener("input", () => onTrainChanged("number"));
  $("trainName").addEventListener("input", () => onTrainChanged("name"));
  $("journeyDate").addEventListener("change", refreshAvailability);
  $("classCode").addEventListener("change", () => {
    renderTrainDetails();
    updateFareEstimate();
    refreshAvailability();
  });
  $("quota").addEventListener("change", () => {
    updateFareEstimate();
    if (state.selected.size > maxPassengers()) {
      toast(`Tatkal allows at most ${maxPassengers()} passengers. Untick some before booking.`, "error", 6000);
    }
  });
  $("paxCount").addEventListener("input", updateFareEstimate);
  $("bookingForm").addEventListener("submit", submitBooking);

  $("passengerForm").addEventListener("submit", savePassenger);
  $("passengerCancelBtn").addEventListener("click", resetPassengerForm);
  $("passengerList").addEventListener("change", (ev) => {
    const box = ev.target.closest("input[data-id]");
    if (box) onPassengerToggle(Number(box.dataset.id), box.checked, box);
  });
  $("passengerList").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-edit], button[data-delete]");
    if (!btn) return;
    if (btn.dataset.edit) startEdit(Number(btn.dataset.edit));
    else deletePassenger(Number(btn.dataset.delete));
  });

  $("bookingRows").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-view], button[data-cancel]");
    if (!btn) return;
    if (btn.dataset.view) showDetail(Number(btn.dataset.view));
    else cancelBooking(Number(btn.dataset.cancel));
  });
  $("refreshBtn").addEventListener("click", () => refreshBookings(true));

  $("cdStart").addEventListener("click", startCountdown);
  $("cdClear").addEventListener("click", clearCountdown);
  document.querySelectorAll("[data-add-min]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const minutes = Number(btn.dataset.addMin);
      $("openAt").value = localDateTimeValue(new Date(Date.now() + minutes * 60000));
      startCountdown();
    });
  });

  $("detailClose").addEventListener("click", () => $("detailDialog").close());
}

async function init() {
  // Journey date: today .. last day with demo seats; default to tomorrow.
  const dateInput = $("journeyDate");
  dateInput.min = isoDate(addDays(0));
  dateInput.max = isoDate(addDays(SEED_DAYS - 1));
  dateInput.value = isoDate(addDays(1));

  bindEvents();
  renderTrainDetails();
  renderAvailability_placeholder();
  loadCountdown();
  tickCountdown();
  setInterval(tickCountdown, 1000);

  try {
    await loadReference();
    setOnline(true);
  } catch (e) {
    setOnline(false);
    toast(e.message, "error", 10000);
    return;
  }

  try { await loadPassengers(); } catch (e) { toast(e.message, "error"); }
  await refreshBookings();
  updateFareEstimate();
  setInterval(poll, POLL_MS);
}

function renderAvailability_placeholder() {
  $("availability").innerHTML = '<p class="muted">Choose a train and a journey date to see seats.</p>';
}

document.addEventListener("DOMContentLoaded", init);