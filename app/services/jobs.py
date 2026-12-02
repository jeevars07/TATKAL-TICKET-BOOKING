"""Scheduled booking attempts: the 'jobs' that the automation bot runs."""
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from app import config
from app.db import transaction
from app.errors import (
    BookingError,
    DuplicateAttemptError,
    InvalidStateError,
    NotFoundError,
    SystemBusyError,
    ValidationError,
)
from app.services import booking as bs

log = logging.getLogger("tatkal.jobs")

ACTIVE_JOB_STATUSES = ("SCHEDULED", "RUNNING", "WAITING_CAPTCHA")
DB_TIME = "%Y-%m-%d %H:%M:%S"  # same format SQLite's datetime('now') uses (UTC)

_JOB_SELECT = """
    SELECT j.*, t.train_name
    FROM scheduled_jobs j
    LEFT JOIN trains t ON t.train_number = j.train_number
"""


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def utc_now():
    return datetime.now(timezone.utc)


def parse_db_time(text):
    """'2026-11-27 04:30:00' (UTC) -> timezone-aware datetime."""
    return datetime.strptime(text, DB_TIME).replace(tzinfo=timezone.utc)


def _parse_run_at(value):
    text = str(value or "").strip()
    if not text:
        raise ValidationError("Opening time is required.")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationError("Opening time is not valid.") from None
    if parsed.tzinfo is None:
        raise ValidationError("Opening time must include a time zone (the dashboard adds it).")
    return parsed.astimezone(timezone.utc)


def _row_to_job(row):
    job = dict(row)
    job["passenger_ids"] = json.loads(job["passenger_ids"])
    return job


# ----------------------------------------------------------------------
# Create / read / cancel
# ----------------------------------------------------------------------
def get_job(conn, job_id):
    row = conn.execute(_JOB_SELECT + " WHERE j.id = ?", (job_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Job {job_id} was not found.")
    return _row_to_job(row)


def list_jobs(conn, limit=20):
    rows = conn.execute(_JOB_SELECT + " ORDER BY j.id DESC LIMIT ?", (int(limit),)).fetchall()
    return [_row_to_job(r) for r in rows]


def create_job(conn, data):
    """Validate and save a scheduled booking attempt. Returns the job as a dict."""
    if not isinstance(data, dict):
        raise ValidationError("Job data must be a JSON object.")

    train_number = str(data.get("train_number") or "").strip()
    source = str(data.get("source_code") or "").strip().upper()
    destination = str(data.get("destination_code") or "").strip().upper()
    class_code = str(data.get("class_code") or "").strip().upper()
    quota = str(data.get("quota") or "").strip().upper()

    if class_code not in bs.CLASS_CODES:
        raise ValidationError("Class must be one of: " + ", ".join(bs.CLASS_CODES) + ".")
    if quota not in bs.QUOTAS:
        raise ValidationError("Quota must be GENERAL or TATKAL.")

    ids = bs._clean_passenger_ids(data.get("passenger_ids"))
    limit = config.TATKAL_MAX_PASSENGERS if quota == "TATKAL" else config.MAX_PASSENGERS
    if len(ids) > limit:
        raise ValidationError(f"A {quota} booking allows at most {limit} passengers.")

    journey = bs._validate_journey_date(data.get("journey_date")).isoformat()

    run_at = _parse_run_at(data.get("run_at"))
    if run_at < utc_now() - timedelta(seconds=60):
        raise ValidationError("The opening time has already passed.")

    train = conn.execute(
        """SELECT s.code AS source_code, d.code AS destination_code
           FROM trains t
           JOIN stations s ON s.id = t.source_station_id
           JOIN stations d ON d.id = t.destination_station_id
           WHERE t.train_number = ?""",
        (train_number,),
    ).fetchone()
    if train is None:
        raise NotFoundError(f"Train {train_number} was not found.")
    if (source, destination) != (train["source_code"], train["destination_code"]):
        raise ValidationError(
            f"Train {train_number} runs from {train['source_code']} "
            f"to {train['destination_code']} in this simulator."
        )

    marks = ",".join("?" * len(ids))
    found = conn.execute(
        f"SELECT COUNT(*) FROM passengers WHERE id IN ({marks})", ids
    ).fetchone()[0]
    if found != len(ids):
        raise NotFoundError("One or more selected passengers were not found.")

    try:
        with transaction(conn):
            active = ",".join("?" * len(ACTIVE_JOB_STATUSES))
            rows = conn.execute(
                "SELECT id, passenger_ids FROM scheduled_jobs "
                f"WHERE train_number = ? AND journey_date = ? AND status IN ({active})",
                (train_number, journey, *ACTIVE_JOB_STATUSES),
            ).fetchall()
            for row in rows:
                if set(json.loads(row["passenger_ids"])) & set(ids):
                    raise DuplicateAttemptError(
                        f"Bot attempt #{row['id']} already covers one of these passengers "
                        "on this train and date. Cancel it first."
                    )
            cursor = conn.execute(
                """INSERT INTO scheduled_jobs
                   (train_number, journey_date, class_code, quota, source_code,
                    destination_code, passenger_ids, run_at, message)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Waiting for the opening time.')""",
                (train_number, journey, class_code, quota, source, destination,
                 json.dumps(ids), run_at.strftime(DB_TIME)),
            )
            job_id = cursor.lastrowid
    except sqlite3.OperationalError as exc:
        log.error("Database busy while creating a job: %s", exc)
        raise SystemBusyError("The system is busy. Please try again in a moment.") from exc

    log.info("job=%s scheduled for %s UTC (train %s, %s)", job_id,
             run_at.strftime(DB_TIME), train_number, journey)
    return get_job(conn, job_id)


def cancel_job(conn, job_id, reason="Cancelled by user."):
    """Cancel an unfinished job. A running bot notices and stops within a second."""
    with transaction(conn):
        row = conn.execute("SELECT status FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Job {job_id} was not found.")
        if row["status"] not in ACTIVE_JOB_STATUSES:
            raise InvalidStateError(f"Job {job_id} is already {row['status']}.")
        conn.execute(
            "UPDATE scheduled_jobs SET status = 'CANCELLED', message = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (reason, job_id),
        )
    log.info("job=%s cancelled", job_id)
    return get_job(conn, job_id)


# ----------------------------------------------------------------------
# Used by the scheduler and the bot
# ----------------------------------------------------------------------
def update_job(conn, job_id, status, message=None, booking_id=None, pnr=None):
    """Move an UNFINISHED job to a new status.

    Returns False if the job was already finished (for example cancelled), so the
    bot knows to stop. Fields passed as None are left unchanged.
    """
    marks = ",".join("?" * len(ACTIVE_JOB_STATUSES))
    with transaction(conn):
        cursor = conn.execute(
            f"""UPDATE scheduled_jobs
                SET status = ?, message = COALESCE(?, message),
                    booking_id = COALESCE(?, booking_id), pnr = COALESCE(?, pnr),
                    updated_at = datetime('now')
                WHERE id = ? AND status IN ({marks})""",
            (status, message, booking_id, pnr, job_id, *ACTIVE_JOB_STATUSES),
        )
        return cursor.rowcount == 1


def is_cancelled(conn, job_id):
    row = conn.execute("SELECT status FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
    return row is not None and row["status"] == "CANCELLED"


def claim_due_job(conn, now=None, lead_seconds=None):
    """Atomically take the next job whose opening time is near. Returns it, or None.

    The bot is started a little BEFORE the opening time (lead_seconds) so the browser
    is already open and the form filled in when the time arrives.
    """
    lead = config.BOT_PRELAUNCH_SECONDS if lead_seconds is None else lead_seconds
    cutoff = ((now or utc_now()) + timedelta(seconds=lead)).strftime(DB_TIME)
    row = conn.execute(
        "SELECT id FROM scheduled_jobs WHERE status = 'SCHEDULED' AND run_at <= ? "
        "ORDER BY run_at, id LIMIT 1",
        (cutoff,),
    ).fetchone()
    if row is None:
        return None
    with transaction(conn):
        cursor = conn.execute(
            "UPDATE scheduled_jobs SET status = 'RUNNING', message = 'Bot is starting.', "
            "updated_at = datetime('now') WHERE id = ? AND status = 'SCHEDULED'",
            (row["id"],),
        )
        claimed = cursor.rowcount == 1
    return get_job(conn, row["id"]) if claimed else None


def expire_missed_jobs(conn, now=None, grace_seconds=None):
    """Fail SCHEDULED jobs whose opening time passed long ago. Returns how many."""
    grace = config.BOT_MISSED_GRACE_SECONDS if grace_seconds is None else grace_seconds
    cutoff = ((now or utc_now()) - timedelta(seconds=grace)).strftime(DB_TIME)
    due = conn.execute(
        "SELECT 1 FROM scheduled_jobs WHERE status = 'SCHEDULED' AND run_at < ? LIMIT 1",
        (cutoff,),
    ).fetchone()
    if due is None:
        return 0
    cursor = conn.execute(
        "UPDATE scheduled_jobs SET status = 'FAILED', message = ?, "
        "updated_at = datetime('now') WHERE status = 'SCHEDULED' AND run_at < ?",
        ("Missed: the server was not running at the opening time.", cutoff),
    )
    return cursor.rowcount


def release_held_booking(conn, booking_id, reason, cancelled=False):
    """If the booking still holds seats (before payment), release them."""
    if booking_id is None:
        return
    try:
        booking = bs.get_booking(conn, booking_id)
        if booking["status"] in bs.HOLD_STATUSES:
            if cancelled:
                bs.cancel_booking(conn, booking_id, reason)
            else:
                bs.fail_booking(conn, booking_id, reason)
    except BookingError as exc:
        log.warning("Could not release booking %s: %s", booking_id, exc)


def fail_interrupted_jobs(conn):
    """At start-up: jobs left running by a previous run can never finish. Fail them."""
    rows = conn.execute(
        "SELECT id, booking_id FROM scheduled_jobs WHERE status IN ('RUNNING', 'WAITING_CAPTCHA')"
    ).fetchall()
    for row in rows:
        update_job(conn, row["id"], "FAILED",
                   "Interrupted: the server was restarted while this job was running.")
        release_held_booking(conn, row["booking_id"], "Bot job was interrupted.")
    return len(rows)