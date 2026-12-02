"""Booking logic: search, availability, seat locking, status changes, demo PNR.

Every change to bookings or seats happens inside db.transaction(), so it is
all-or-nothing and two attempts can never grab the same seat.
"""
import logging
import re
import secrets
import sqlite3
from datetime import date, timedelta

from app import config
from app.db import transaction
from app.errors import (
    BookingError,
    DuplicateAttemptError,
    DuplicateBookingError,
    InvalidStateError,
    NotFoundError,
    SeatsUnavailableError,
    SystemBusyError,
    ValidationError,
)

log = logging.getLogger("tatkal.booking")

CLASS_CODES = ("SL", "3A", "2A", "1A")
QUOTAS = ("GENERAL", "TATKAL")
HOLD_STATUSES = ("PENDING", "CAPTCHA_PENDING", "PAYMENT_PENDING")
ACTIVE_STATUSES = HOLD_STATUSES + ("CONFIRMED",)
ATTEMPT_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------
def log_event(conn, booking_id, event_type, status, message):
    """Write to the booking_history table and to the log file."""
    conn.execute(
        "INSERT INTO booking_history (booking_id, event_type, status, message) "
        "VALUES (?, ?, ?, ?)",
        (booking_id, event_type, status, message),
    )
    log.info("booking=%s %s [%s] %s", booking_id, event_type, status, message)


def _parse_date(value):
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValidationError("Journey date must be in YYYY-MM-DD format.") from None


def _validate_journey_date(value):
    journey = _parse_date(value)
    today = date.today()
    if journey < today:
        raise ValidationError("Journey date cannot be in the past.")
    if journey > today + timedelta(days=config.ADVANCE_BOOKING_DAYS):
        raise ValidationError(
            f"Bookings open only {config.ADVANCE_BOOKING_DAYS} days in advance."
        )
    return journey


def _clean_passenger_ids(passenger_ids):
    if not isinstance(passenger_ids, list) or not passenger_ids:
        raise ValidationError("Select at least one passenger.")
    ids = []
    for raw in passenger_ids:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            raise ValidationError(f"Invalid passenger id: {raw!r}.") from None
    if len(set(ids)) != len(ids):
        raise ValidationError("The same passenger was selected twice.")
    return ids


def _generate_pnr(conn):
    """A PNR-like DEMO number: 'DM' + 8 digits. Not a real PNR."""
    for _ in range(20):
        pnr = "DM" + "".join(secrets.choice("0123456789") for _ in range(8))
        if conn.execute("SELECT 1 FROM bookings WHERE pnr = ?", (pnr,)).fetchone() is None:
            return pnr
    raise BookingError("Could not generate a unique demo PNR. Please try again.")


# ----------------------------------------------------------------------
# Read-only queries
# ----------------------------------------------------------------------
def list_stations(conn):
    rows = conn.execute("SELECT code, name, city, state FROM stations ORDER BY name").fetchall()
    return [dict(r) for r in rows]


def search_trains(conn, number=None, name=None, source=None, destination=None):
    sql = """
        SELECT t.id, t.train_number, t.train_name,
               s.code AS source_code, s.name AS source_name,
               d.code AS destination_code, d.name AS destination_name,
               t.departure_time, t.arrival_time, t.arrival_day_offset, t.distance_km
        FROM trains t
        JOIN stations s ON s.id = t.source_station_id
        JOIN stations d ON d.id = t.destination_station_id
        WHERE 1 = 1
    """
    params = []
    if number:
        sql += " AND t.train_number = ?"
        params.append(number.strip())
    if name:
        sql += " AND t.train_name LIKE ?"
        params.append(f"%{name.strip()}%")
    if source:
        sql += " AND s.code = ?"
        params.append(source.strip().upper())
    if destination:
        sql += " AND d.code = ?"
        params.append(destination.strip().upper())
    sql += " ORDER BY t.train_number"

    trains = [dict(r) for r in conn.execute(sql, params)]
    for train in trains:
        fares = conn.execute(
            "SELECT class_code, base_fare FROM train_classes WHERE train_id = ?", (train["id"],)
        )
        train["fares"] = {row["class_code"]: row["base_fare"] for row in fares}
    return trains


def get_availability(conn, train_number, journey_date, class_code=None):
    train = conn.execute(
        "SELECT id, train_number, train_name FROM trains WHERE train_number = ?",
        (str(train_number).strip(),),
    ).fetchone()
    if train is None:
        raise NotFoundError(f"Train {train_number} was not found.")

    journey = _parse_date(journey_date).isoformat()

    classes = CLASS_CODES
    if class_code:
        class_code = str(class_code).strip().upper()
        if class_code not in CLASS_CODES:
            raise ValidationError("Class must be one of: " + ", ".join(CLASS_CODES) + ".")
        classes = (class_code,)

    result = {c: {q: {"available": 0, "berths": {}} for q in QUOTAS} for c in classes}
    rows = conn.execute(
        """SELECT class_code, quota, berth_type, COUNT(*) AS n
           FROM seats
           WHERE train_id = ? AND journey_date = ? AND status = 'AVAILABLE'
           GROUP BY class_code, quota, berth_type""",
        (train["id"], journey),
    )
    for row in rows:
        if row["class_code"] in result:
            slot = result[row["class_code"]][row["quota"]]
            slot["available"] += row["n"]
            slot["berths"][row["berth_type"]] = row["n"]

    return {
        "train_number": train["train_number"],
        "train_name": train["train_name"],
        "journey_date": journey,
        "classes": result,
    }


_BOOKING_SELECT = """
    SELECT b.id, b.pnr, b.train_id, b.journey_date, b.class_code, b.quota,
           b.passenger_count, b.total_fare, b.status, b.failure_reason,
           b.created_at, b.updated_at,
           t.train_number, t.train_name, t.departure_time, t.arrival_time,
           s.code AS source_code, s.name AS source_name,
           d.code AS destination_code, d.name AS destination_name
    FROM bookings b
    JOIN trains t ON t.id = b.train_id
    JOIN stations s ON s.id = b.source_station_id
    JOIN stations d ON d.id = b.destination_station_id
"""


def get_booking(conn, booking_id):
    row = conn.execute(_BOOKING_SELECT + " WHERE b.id = ?", (booking_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Booking {booking_id} was not found.")
    booking = dict(row)
    passengers = conn.execute(
        """SELECT bp.name, bp.age, bp.gender, bp.berth_preference,
                  se.coach, se.seat_number, se.berth_type
           FROM booking_passengers bp
           LEFT JOIN seats se ON se.id = bp.seat_id
           WHERE bp.booking_id = ?
           ORDER BY bp.id""",
        (booking_id,),
    ).fetchall()
    booking["passengers"] = [dict(p) for p in passengers]
    return booking


def list_bookings(conn, limit=50):
    rows = conn.execute(_BOOKING_SELECT + " ORDER BY b.id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def get_history(conn, booking_id=None, limit=200):
    if booking_id is None:
        rows = conn.execute(
            "SELECT * FROM booking_history ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM booking_history WHERE booking_id = ? ORDER BY id", (booking_id,)
        ).fetchall()
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------
# Creating a booking (locks the seats)
# ----------------------------------------------------------------------
def create_booking(conn, *, train_number, journey_date, class_code, quota,
                   source_code, destination_code, passenger_ids, attempt_key):
    """Validate, then lock seats for the passengers. Returns the booking as a dict.

    The new booking starts at CAPTCHA_PENDING. Raises a BookingError subclass
    (see errors.py) if anything is wrong.
    """
    if not isinstance(attempt_key, str) or not ATTEMPT_KEY_RE.match(attempt_key):
        raise ValidationError("attempt_key must be 8-64 letters, digits, '-' or '_'.")

    class_code = str(class_code).strip().upper()
    if class_code not in CLASS_CODES:
        raise ValidationError("Class must be one of: " + ", ".join(CLASS_CODES) + ".")

    quota = str(quota).strip().upper()
    if quota not in QUOTAS:
        raise ValidationError("Quota must be GENERAL or TATKAL.")

    ids = _clean_passenger_ids(passenger_ids)
    limit = config.TATKAL_MAX_PASSENGERS if quota == "TATKAL" else config.MAX_PASSENGERS
    if len(ids) > limit:
        raise ValidationError(f"A {quota} booking allows at most {limit} passengers.")

    journey = _validate_journey_date(journey_date).isoformat()

    ctx = {
        "train_number": str(train_number).strip(),
        "journey_date": journey,
        "class_code": class_code,
        "quota": quota,
        "source_code": str(source_code).strip().upper(),
        "destination_code": str(destination_code).strip().upper(),
        "passenger_ids": ids,
        "attempt_key": attempt_key,
    }

    try:
        release_expired_holds(conn)  # free seats from old, abandoned attempts
        with transaction(conn):
            booking_id = _create_locked(conn, ctx)
    except SeatsUnavailableError as exc:
        exc.booking_id = _record_failed_attempt(conn, ctx, exc.message)
        raise
    except sqlite3.OperationalError as exc:
        log.error("Database busy or unavailable: %s", exc)
        raise SystemBusyError("The booking system is busy. Please try again in a moment.") from exc
    except sqlite3.IntegrityError as exc:
        log.error("Integrity error while booking: %s", exc)
        raise BookingError("The booking conflicts with existing data. Please retry.") from exc

    return get_booking(conn, booking_id)


def _create_locked(conn, ctx):
    """Runs inside a transaction (write lock held). Returns the new booking id."""
    train = conn.execute(
        """SELECT t.id, t.train_number, t.source_station_id, t.destination_station_id,
                  s.code AS source_code, d.code AS destination_code
           FROM trains t
           JOIN stations s ON s.id = t.source_station_id
           JOIN stations d ON d.id = t.destination_station_id
           WHERE t.train_number = ?""",
        (ctx["train_number"],),
    ).fetchone()
    if train is None:
        raise NotFoundError(f"Train {ctx['train_number']} was not found.")

    if (ctx["source_code"], ctx["destination_code"]) != (train["source_code"], train["destination_code"]):
        raise ValidationError(
            f"Train {train['train_number']} runs from {train['source_code']} "
            f"to {train['destination_code']} in this simulator."
        )

    if conn.execute(
        "SELECT 1 FROM bookings WHERE attempt_key = ?", (ctx["attempt_key"],)
    ).fetchone():
        raise DuplicateAttemptError("This booking attempt was already submitted.")

    fare_row = conn.execute(
        "SELECT base_fare FROM train_classes WHERE train_id = ? AND class_code = ?",
        (train["id"], ctx["class_code"]),
    ).fetchone()
    if fare_row is None:
        raise ValidationError(f"Train {train['train_number']} has no {ctx['class_code']} class.")

    passengers = []
    for passenger_id in ctx["passenger_ids"]:
        row = conn.execute("SELECT * FROM passengers WHERE id = ?", (passenger_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Passenger {passenger_id} was not found.")
        passengers.append(row)

    marks = ",".join("?" * len(passengers))
    clash = conn.execute(
        f"""SELECT bp.name, b.id AS booking_id
            FROM booking_passengers bp
            JOIN bookings b ON b.id = bp.booking_id
            WHERE bp.passenger_id IN ({marks})
              AND b.train_id = ? AND b.journey_date = ?
              AND b.status IN ({",".join("?" * len(ACTIVE_STATUSES))})""",
        (*ctx["passenger_ids"], train["id"], ctx["journey_date"], *ACTIVE_STATUSES),
    ).fetchone()
    if clash:
        raise DuplicateBookingError(
            f"{clash['name']} already has an active booking (#{clash['booking_id']}) "
            "on this train and date."
        )

    available = conn.execute(
        """SELECT id, coach, seat_number, berth_type FROM seats
           WHERE train_id = ? AND journey_date = ? AND class_code = ? AND quota = ?
             AND status = 'AVAILABLE'
           ORDER BY coach, seat_number""",
        (train["id"], ctx["journey_date"], ctx["class_code"], ctx["quota"]),
    ).fetchall()
    if len(available) < len(passengers):
        raise SeatsUnavailableError(
            f"Only {len(available)} {ctx['quota']} seat(s) left in {ctx['class_code']}; "
            f"{len(passengers)} requested."
        )
    seats = _choose_seats(list(available), passengers)

    base = fare_row["base_fare"]
    per_ticket = base
    if ctx["quota"] == "TATKAL":
        per_ticket = base + (base * config.TATKAL_SURCHARGE_PERCENT + 50) // 100
    total_fare = per_ticket * len(passengers)

    cursor = conn.execute(
        """INSERT INTO bookings
           (attempt_key, train_id, journey_date, class_code, quota,
            source_station_id, destination_station_id, passenger_count,
            total_fare, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'CAPTCHA_PENDING')""",
        (ctx["attempt_key"], train["id"], ctx["journey_date"], ctx["class_code"], ctx["quota"],
         train["source_station_id"], train["destination_station_id"], len(passengers), total_fare),
    )
    booking_id = cursor.lastrowid
    log_event(conn, booking_id, "ATTEMPT_STARTED", "PENDING",
              f"{ctx['quota']} {ctx['class_code']} on train {train['train_number']} "
              f"for {ctx['journey_date']}, {len(passengers)} passenger(s).")

    for passenger, seat in zip(passengers, seats):
        claim = conn.execute(
            "UPDATE seats SET status = 'BOOKED', booking_id = ? "
            "WHERE id = ? AND status = 'AVAILABLE'",
            (booking_id, seat["id"]),
        )
        if claim.rowcount != 1:  # someone else got it: undo everything
            raise SeatsUnavailableError("A seat was taken while booking. Please try again.")
        conn.execute(
            """INSERT INTO booking_passengers
               (booking_id, passenger_id, name, age, gender, berth_preference, seat_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (booking_id, passenger["id"], passenger["name"], passenger["age"],
             passenger["gender"], passenger["berth_preference"], seat["id"]),
        )

    log_event(conn, booking_id, "SEATS_LOCKED", "CAPTCHA_PENDING",
              "Seats locked: " + ", ".join(
                  f"{s['coach']}-{s['seat_number']} ({s['berth_type']})" for s in seats))
    return booking_id


def _choose_seats(available, passengers):
    """Give each passenger a seat, honouring berth preference where possible."""
    chosen = {}
    for index, passenger in enumerate(passengers):
        wanted = passenger["berth_preference"]
        if wanted == "NO_PREF":
            continue
        match = next((s for s in available if s["berth_type"] == wanted), None)
        if match is not None:
            chosen[index] = match
            available.remove(match)
    for index in range(len(passengers)):
        if index not in chosen:
            chosen[index] = available.pop(0)
    return [chosen[i] for i in range(len(passengers))]


def _record_failed_attempt(conn, ctx, reason):
    """Save a FAILED booking so the failure shows in history. Returns its id (or None)."""
    try:
        with transaction(conn):
            train = conn.execute(
                "SELECT id, source_station_id, destination_station_id FROM trains "
                "WHERE train_number = ?",
                (ctx["train_number"],),
            ).fetchone()
            if train is None:
                return None
            cursor = conn.execute(
                """INSERT INTO bookings
                   (attempt_key, train_id, journey_date, class_code, quota,
                    source_station_id, destination_station_id, passenger_count,
                    total_fare, status, failure_reason)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'FAILED', ?)""",
                (ctx["attempt_key"], train["id"], ctx["journey_date"], ctx["class_code"],
                 ctx["quota"], train["source_station_id"], train["destination_station_id"],
                 len(ctx["passenger_ids"]), reason),
            )
            booking_id = cursor.lastrowid
            log_event(conn, booking_id, "FAILED", "FAILED", reason)
            return booking_id
    except sqlite3.Error as exc:
        log.error("Could not record failed attempt: %s", exc)
        return None


# ----------------------------------------------------------------------
# Status changes after the seats are locked
# ----------------------------------------------------------------------
def _require_status(conn, booking_id, allowed):
    row = conn.execute("SELECT status FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Booking {booking_id} was not found.")
    if row["status"] not in allowed:
        raise InvalidStateError(
            f"Booking {booking_id} is {row['status']}; this action needs "
            + " or ".join(allowed) + ".",
            booking_id,
        )
    return row["status"]


def _set_status(conn, booking_id, expected, new_status, failure_reason=None):
    cursor = conn.execute(
        "UPDATE bookings SET status = ?, failure_reason = ?, updated_at = datetime('now') "
        "WHERE id = ? AND status = ?",
        (new_status, failure_reason, booking_id, expected),
    )
    if cursor.rowcount != 1:
        raise InvalidStateError("The booking changed while processing. Please retry.", booking_id)


def _release_seats(conn, booking_id):
    """Free the booking's seats. Returns how many were released."""
    cursor = conn.execute(
        "UPDATE seats SET status = 'AVAILABLE', booking_id = NULL WHERE booking_id = ?",
        (booking_id,),
    )
    conn.execute("UPDATE booking_passengers SET seat_id = NULL WHERE booking_id = ?", (booking_id,))
    return cursor.rowcount


def mark_captcha_verified(conn, booking_id):
    """CAPTCHA_PENDING -> PAYMENT_PENDING (called after the simulated CAPTCHA)."""
    with transaction(conn):
        current = _require_status(conn, booking_id, ("CAPTCHA_PENDING",))
        _set_status(conn, booking_id, current, "PAYMENT_PENDING")
        log_event(conn, booking_id, "CAPTCHA_VERIFIED", "PAYMENT_PENDING",
                  "Simulated CAPTCHA verified.")
    return get_booking(conn, booking_id)


def confirm_payment(conn, booking_id):
    """PAYMENT_PENDING -> CONFIRMED and generate the demo PNR (simulated payment)."""
    with transaction(conn):
        current = _require_status(conn, booking_id, ("PAYMENT_PENDING",))
        pnr = _generate_pnr(conn)
        _set_status(conn, booking_id, current, "CONFIRMED")
        conn.execute("UPDATE bookings SET pnr = ? WHERE id = ?", (pnr, booking_id))
        log_event(conn, booking_id, "CONFIRMED", "CONFIRMED",
                  f"Simulated payment accepted. Demo PNR {pnr}.")
    return get_booking(conn, booking_id)


def fail_booking(conn, booking_id, reason):
    """Give up on a booking that is still being processed and free its seats."""
    with transaction(conn):
        current = _require_status(conn, booking_id, HOLD_STATUSES)
        released = _release_seats(conn, booking_id)
        _set_status(conn, booking_id, current, "FAILED", reason)
        log_event(conn, booking_id, "FAILED", "FAILED", f"{reason} ({released} seat(s) released)")
    return get_booking(conn, booking_id)


def cancel_booking(conn, booking_id, reason="Cancelled by user."):
    """Cancel a booking (even a confirmed one) and free its seats."""
    with transaction(conn):
        current = _require_status(conn, booking_id, ACTIVE_STATUSES)
        released = _release_seats(conn, booking_id)
        _set_status(conn, booking_id, current, "CANCELLED", reason)
        log_event(conn, booking_id, "CANCELLED", "CANCELLED", f"{reason} ({released} seat(s) released)")
    return get_booking(conn, booking_id)


def release_expired_holds(conn, minutes=None):
    """Fail bookings stuck before payment for too long and free their seats.

    Returns the list of booking ids that were released.
    """
    minutes = config.SEAT_HOLD_MINUTES if minutes is None else int(minutes)
    marks = ",".join("?" * len(HOLD_STATUSES))
    with transaction(conn):
        rows = conn.execute(
            f"SELECT id, status FROM bookings WHERE status IN ({marks}) "
            "AND updated_at <= datetime('now', ?)",
            (*HOLD_STATUSES, f"-{minutes} minutes"),
        ).fetchall()
        for row in rows:
            released = _release_seats(conn, row["id"])
            _set_status(conn, row["id"], row["status"], "FAILED", "Seat hold expired.")
            log_event(conn, row["id"], "HOLD_EXPIRED", "FAILED",
                      f"Seat hold expired ({released} seat(s) released).")
    return [row["id"] for row in rows]



def record_event(conn, booking_id, event_type, message):
    """Add a line to the booking's history without changing its status."""
    with transaction(conn):
        row = conn.execute("SELECT status FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Booking {booking_id} was not found.")
        log_event(conn, booking_id, event_type, row["status"], message)