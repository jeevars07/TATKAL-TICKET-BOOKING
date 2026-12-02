"use strict";

/* Phase 6: automation bot panel (schedule, list, cancel).
   Re-uses helpers from app.js ($, api, send, toast, esc, state ...). */
(function () {
  const JOB_POLL_MS = 3000;
  const ACTIVE_JOBS = ["SCHEDULED", "RUNNING", "WAITING_CAPTCHA"];
  const JOB_LABELS = {
    SCHEDULED: "Scheduled",
    RUNNING: "Bot running",
    WAITING_CAPTCHA: "Needs your CAPTCHA",
    COMPLETED: "Completed",
    FAILED: "Failed",
    CANCELLED: "Cancelled",
  };

  const seen = new Map();   // job id -> last known status
  let creating = false;

  function jobBadge(status) {
    return `<span class="badge badge-${esc(status.toLowerCase())}">${esc(JOB_LABELS[status] || status)}</span>`;
  }

  function buildRequest(runAtMs) {
    const train = state.currentTrain;
    const ids = [...state.selected];
    const date = $("journeyDate").value;
    if (!train) throw new Error("Enter a valid train number or name first.");
    if (!date) throw new Error("Choose a journey date.");
    if (!ids.length) throw new Error("Tick at least one saved passenger.");
    if (ids.length > maxPassengers()) {
      throw new Error(`A ${$("quota").value} booking allows at most ${maxPassengers()} passengers.`);
    }
    return {
      train_number: train.train_number,
      journey_date: date,
      class_code: $("classCode").value,
      quota: $("quota").value,
      source_code: train.source_code,
      destination_code: train.destination_code,
      passenger_ids: ids,
      run_at: new Date(runAtMs).toISOString(),
    };
  }

  async function createJob(runAtMs) {
    if (creating) return false;
    creating = true;
    try {
      const res = await send("POST", "/jobs", buildRequest(runAtMs));
      toast(`Bot attempt #${res.job.id} scheduled.`, "success");
      await refreshJobs();
      return true;
    } catch (e) {
      toast(e.message, "error", 7000);
      return false;
    } finally {
      creating = false;
    }
  }

  async function scheduleAtOpening() {
    const value = $("openAt").value;
    if (!value) { toast("Set an opening time in the countdown card first.", "error"); return; }
    const t = new Date(value).getTime();
    if (isNaN(t) || t <= Date.now()) { toast("Choose an opening time in the future.", "error"); return; }
    if (await createJob(t)) startCountdown();   // startCountdown() lives in app.js
  }

  async function cancelJob(id) {
    if (!confirm(`Cancel bot attempt #${id}?`)) return;
    try {
      await send("POST", `/jobs/${id}/cancel`);
      toast(`Bot attempt #${id} cancelled.`, "success");
      await refreshJobs();
    } catch (e) {
      toast(e.message, "error");
    }
  }

  function announce(job) {
    switch (job.status) {
      case "RUNNING":
        toast(`Bot attempt #${job.id} started. A browser window is opening.`, "info", 6000); break;
      case "WAITING_CAPTCHA":
        toast(`Bot attempt #${job.id} needs you: type the CAPTCHA in the bot's browser window.`, "info", 12000); break;
      case "COMPLETED":
        toast(`Bot attempt #${job.id} finished. Demo PNR ${job.pnr}.`, "success", 9000); break;
      case "FAILED":
        toast(`Bot attempt #${job.id} failed: ${job.message || "unknown reason"}`, "error", 10000); break;
      case "CANCELLED":
        toast(`Bot attempt #${job.id} was cancelled.`, "info"); break;
    }
  }

  function renderJobs(list) {
    const box = $("jobList");
    if (!list.length) {
      box.innerHTML = '<p class="muted">No bot attempts yet.</p>';
      return;
    }
    box.innerHTML = '<ul class="job-list">' + list.slice(0, 8).map((j) => `
      <li class="job">
        <div class="job-top">
          <strong>#${j.id}</strong>
          <span>${esc(j.train_number)} ${esc(j.train_name || "")}</span>
          ${jobBadge(j.status)}
        </div>
        <div class="job-meta">
          ${esc(formatDate(j.journey_date))}${DOT}${esc(j.class_code)}${DOT}${esc(j.quota)}${DOT}${j.passenger_ids.length} pax${DOT}opens ${esc(formatDbTime(j.run_at))}
        </div>
        <div class="job-msg">${esc(j.message || "")}${j.pnr ? ` <code>${esc(j.pnr)}</code>` : ""}</div>
        <div class="row-actions">
          ${j.booking_id ? `<a class="btn-link" href="/booking/${j.booking_id}">Booking #${j.booking_id}</a>` : ""}
          ${ACTIVE_JOBS.includes(j.status) ? `<button type="button" class="btn-link danger" data-job-cancel="${j.id}">Cancel</button>` : ""}
        </div>
      </li>`).join("") + "</ul>";
  }

  async function refreshJobs() {
    try {
      const data = await api("/jobs");
      for (const job of data.jobs) {
        const before = seen.get(job.id);
        if (before !== undefined && before !== job.status) announce(job);
        seen.set(job.id, job.status);
      }
      renderJobs(data.jobs);
    } catch (e) {
      /* the server-status indicator in app.js already shows connection problems */
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("scheduleBtn").addEventListener("click", scheduleAtOpening);
    $("runNowBtn").addEventListener("click", () => createJob(Date.now() + 3000));
    $("jobList").addEventListener("click", (ev) => {
      const btn = ev.target.closest("button[data-job-cancel]");
      if (btn) cancelJob(Number(btn.dataset.jobCancel));
    });
    refreshJobs();
    setInterval(() => { if (!document.hidden) refreshJobs(); }, JOB_POLL_MS);
  });
})();