"""Phase 3 tests: booking rules, seat locking, duplicates and concurrency."""
import threading
import uuid
from datetime import date, timedelta

import pytest

from app import db
from app.errors import (
    DuplicateAttemptError,
    DuplicateBookingError,
    InvalidStateError,
    NotFoundError,
    SeatsUnavailableError,
    ValidationError,
)
from app.services import booking as bs
from app.services import passengers as ps


def tomorrow():
    return (date.today() + timedelta(days=1)).isoformat()


def new_passenger(conn, name="Asha", age=30, gender="F", berth="NO_PREF"):
    return ps.create_passenger(
        conn, {"name": name, "age": age, "gender": gender, "berth_preference": berth}
    )


def book(conn, passenger_ids, **overrides):
    args = dict(
        train_number="12675", journey_date=tomorrow(), class_code="SL", quota="GENERAL",
        source_code="MAS", destination_code="CBE", passenger_ids=passenger_ids,
        attempt_key=uuid.uuid4().hex,
    )
    args.update(overrides)
    return bs.create_booking(conn, **args)


def free(conn, class_code="SL", quota="GENERAL"):
    result = bs.get_availability(conn, "12675", tomorrow(), class_code)
    return result["classes"][class_code][quota]["available"]


# ---------------- passengers ----------------
def test_passenger_is_saved_and_listed(conn):
    saved = new_passenger(conn)
    assert saved["name"] == "Asha"
    assert [p["id"] for p in ps.list_passengers(conn)] == [saved["id"]]


@pytest.mark.parametrize("bad", [
    {"name": "", "age": 30, "gender": "F"},
    {"name": "A", "age": 0, "gender": "F"},
    {"name": "A", "age": "abc", "gender": "F"},
    {"name": "A", "age": 30, "gender": "X"},
    {"name": "A", "age": 30, "gender": "F", "berth_preference": "ZZ"},
])
def test_invalid_passenger_is_rejected(conn, bad):
    with pytest.raises(ValidationError):
        ps.create_passenger(conn, bad)


# ---------------- booking basics ----------------
def test_booking_locks_seats(conn):
    p1, p2 = new_passenger(conn, "Asha"), new_passenger(conn, "Ravi", 32, "M")
    assert free(conn) == 36
    booking = book(conn, [p1["id"], p2["id"]])
    assert booking["status"] == "CAPTCHA_PENDING"
    assert len(booking["passengers"]) == 2
    assert all(p["coach"] and p["seat_number"] for p in booking["passengers"])
    assert free(conn) == 34
    assert booking["total_fare"] == 800  # 2 x 400


def test_berth_preference_is_respected(conn):
    passenger = new_passenger(conn, berth="UB")
    booking = book(conn, [passenger["id"]])
    assert booking["passengers"][0]["berth_type"] == "UB"


def test_tatkal_adds_surcharge(conn):
    passenger = new_passenger(conn)
    booking = book(conn, [passenger["id"]], quota="TATKAL")
    assert booking["total_fare"] == 520  # 400 + 30%


def test_full_flow_to_confirmed(conn):
    passenger = new_passenger(conn)
    booking = book(conn, [passenger["id"]])
    bs.mark_captcha_verified(conn, booking["id"])
    confirmed = bs.confirm_payment(conn, booking["id"])
    assert confirmed["status"] == "CONFIRMED"
    assert confirmed["pnr"].startswith("DM") and len(confirmed["pnr"]) == 10
    events = [h["event_type"] for h in bs.get_history(conn, booking["id"])]
    assert events == ["ATTEMPT_STARTED", "SEATS_LOCKED", "CAPTCHA_VERIFIED", "CONFIRMED"]


def test_payment_requires_captcha_first(conn):
    passenger = new_passenger(conn)
    booking = book(conn, [passenger["id"]])
    with pytest.raises(InvalidStateError):
        bs.confirm_payment(conn, booking["id"])


# ---------------- duplicates ----------------
def test_same_attempt_key_is_rejected(conn):
    p1, p2 = new_passenger(conn, "Asha"), new_passenger(conn, "Ravi", 32, "M")
    book(conn, [p1["id"]], attempt_key="same-key-12345")
    with pytest.raises(DuplicateAttemptError):
        book(conn, [p2["id"]], attempt_key="same-key-12345")


def test_passenger_cannot_have_two_active_bookings(conn):
    passenger = new_passenger(conn)
    first = book(conn, [passenger["id"]])
    with pytest.raises(DuplicateBookingError):
        book(conn, [passenger["id"]])
    bs.cancel_booking(conn, first["id"])
    assert book(conn, [passenger["id"]])["status"] == "CAPTCHA_PENDING"


# ---------------- unavailable seats ----------------
def test_not_enough_seats_fails_cleanly(conn):
    ids = [new_passenger(conn, f"P{i}")["id"] for i in range(3)]
    with pytest.raises(SeatsUnavailableError) as info:
        book(conn, ids, class_code="1A", quota="TATKAL")  # only 2 Tatkal seats exist
    failed = bs.get_booking(conn, info.value.booking_id)
    assert failed["status"] == "FAILED"
    assert "seat" in failed["failure_reason"].lower()
    assert free(conn, "1A", "TATKAL") == 2  # nothing was partially booked
    events = [h["event_type"] for h in bs.get_history(conn, failed["id"])]
    assert events == ["FAILED"]


# ---------------- cancel / expiry ----------------
def test_cancel_releases_seats(conn):
    passenger = new_passenger(conn)
    booking = book(conn, [passenger["id"]])
    assert free(conn) == 35
    cancelled = bs.cancel_booking(conn, booking["id"])
    assert cancelled["status"] == "CANCELLED"
    assert free(conn) == 36
    with pytest.raises(InvalidStateError):
        bs.cancel_booking(conn, booking["id"])


def test_expired_hold_is_released(conn):
    passenger = new_passenger(conn)
    booking = book(conn, [passenger["id"]])
    assert bs.release_expired_holds(conn, minutes=0) == [booking["id"]]
    assert bs.get_booking(conn, booking["id"])["status"] == "FAILED"
    assert free(conn) == 36


# ---------------- validation ----------------
def test_validation_errors(conn):
    p = new_passenger(conn)
    pid = [p["id"]]
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    with pytest.raises(ValidationError):
        book(conn, pid, journey_date=yesterday)
    with pytest.raises(ValidationError):
        book(conn, pid, journey_date="not-a-date")
    with pytest.raises(ValidationError):
        book(conn, pid, class_code="XX")
    with pytest.raises(ValidationError):
        book(conn, pid, quota="VIP")
    with pytest.raises(ValidationError):
        book(conn, pid, source_code="MDU")  # wrong route for this train
    with pytest.raises(ValidationError):
        book(conn, [1, 2, 3, 4, 5], quota="TATKAL")  # max 4 for Tatkal
    with pytest.raises(ValidationError):
        book(conn, pid, attempt_key="short")
    with pytest.raises(ValidationError):
        book(conn, [])
    with pytest.raises(NotFoundError):
        book(conn, pid, train_number="00000")
    with pytest.raises(NotFoundError):
        book(conn, [9999])


# ---------------- concurrency ----------------
def test_two_simultaneous_attempts_only_one_wins(db_path, conn):
    ids = [new_passenger(conn, f"P{i}")["id"] for i in range(4)]
    barrier = threading.Barrier(2)
    outcomes = []

    def attempt(passenger_ids):
        connection = db.get_connection(db_path)  # each thread needs its own connection
        try:
            barrier.wait(timeout=5)
            try:
                book(connection, passenger_ids, class_code="1A", quota="TATKAL")
                outcomes.append("ok")
            except SeatsUnavailableError:
                outcomes.append("failed")
        except Exception as exc:  # anything unexpected should fail the test
            outcomes.append(repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt, args=(ids[:2],)),
               threading.Thread(target=attempt, args=(ids[2:],))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(outcomes) == ["failed", "ok"]
    booked = conn.execute("SELECT COUNT(*) FROM seats WHERE status = 'BOOKED'").fetchone()[0]
    assert booked == 2
    