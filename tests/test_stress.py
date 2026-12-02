"""Phase 7 tests: simultaneous attempts, locked database and random operations."""
import random
import threading
import uuid
from datetime import date, timedelta

import pytest

from app import db
from app.errors import BookingError, SystemBusyError
from app.services import booking as bs
from app.services import passengers as ps
from app.services.health import check_integrity


def tomorrow():
    return (date.today() + timedelta(days=1)).isoformat()


def new_passenger(conn, name):
    return ps.create_passenger(conn, {"name": name, "age": 30, "gender": "F"})


def book(conn, passenger_ids, **overrides):
    args = dict(
        train_number="12675", journey_date=tomorrow(), class_code="SL", quota="GENERAL",
        source_code="MAS", destination_code="CBE", passenger_ids=passenger_ids,
        attempt_key=uuid.uuid4().hex,
    )
    args.update(overrides)
    return bs.create_booking(conn, **args)


def run_threads(db_path, work, args_list):
    """Run work(connection, args) in one thread per item, all released at the same moment.

    Returns a list of outcomes: whatever work() returned, or the name of the
    BookingError it raised, or 'UNEXPECTED ...' for any other error.
    """
    barrier = threading.Barrier(len(args_list))
    outcomes = []
    lock = threading.Lock()

    def target(args):
        connection = db.get_connection(db_path)  # every thread needs its own connection
        try:
            try:
                barrier.wait(timeout=10)
                result = work(connection, args)
            except BookingError as exc:
                result = type(exc).__name__
            except Exception as exc:
                result = "UNEXPECTED " + repr(exc)
        finally:
            connection.close()
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=target, args=(a,)) for a in args_list]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return outcomes


def test_twenty_simultaneous_bookings_never_oversell(db_path, conn):
    ids = [new_passenger(conn, f"P{i}")["id"] for i in range(40)]
    pairs = [ids[i:i + 2] for i in range(0, 40, 2)]  # 20 attempts x 2 seats = 40 > 36 seats

    def work(connection, pair):
        book(connection, pair)
        return "ok"

    outcomes = run_threads(db_path, work, pairs)

    assert len(outcomes) == 20
    assert outcomes.count("ok") == 18
    assert outcomes.count("SeatsUnavailableError") == 2
    booked = conn.execute("SELECT COUNT(*) FROM seats WHERE status = 'BOOKED'").fetchone()[0]
    assert booked == 36
    report = check_integrity(conn)
    assert report["healthy"], report["problems"]


def test_same_attempt_sent_five_times_books_once(db_path, conn):
    passenger_id = new_passenger(conn, "Asha")["id"]
    key = uuid.uuid4().hex

    def work(connection, _):
        book(connection, [passenger_id], attempt_key=key)
        return "ok"

    outcomes = run_threads(db_path, work, list(range(5)))

    assert outcomes.count("ok") == 1
    assert outcomes.count("DuplicateAttemptError") == 4
    assert conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
    assert check_integrity(conn)["healthy"]


def test_five_simultaneous_payments_make_one_pnr(db_path, conn):
    passenger_id = new_passenger(conn, "Asha")["id"]
    booking = book(conn, [passenger_id])
    bs.mark_captcha_verified(conn, booking["id"])

    def work(connection, _):
        bs.confirm_payment(connection, booking["id"])
        return "ok"

    outcomes = run_threads(db_path, work, list(range(5)))

    assert outcomes.count("ok") == 1
    assert outcomes.count("InvalidStateError") == 4
    events = [h["event_type"] for h in bs.get_history(conn, booking["id"])]
    assert events.count("CONFIRMED") == 1


def test_locked_database_gives_system_busy(db_path, conn):
    passenger_id = new_passenger(conn, "Asha")["id"]
    conn.execute("PRAGMA busy_timeout = 200")  # fail fast instead of waiting 10 s

    blocker = db.get_connection(db_path)
    blocker.execute("BEGIN IMMEDIATE")  # another process holds the write lock
    try:
        with pytest.raises(SystemBusyError):
            book(conn, [passenger_id])
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    # Once the lock is gone, the same request works.
    assert book(conn, [passenger_id])["status"] == "CAPTCHA_PENDING"


def test_integrity_check_detects_a_broken_seat(conn):
    passenger_id = new_passenger(conn, "Asha")["id"]
    booking = book(conn, [passenger_id])
    assert check_integrity(conn)["healthy"]

    # Simulate corruption: free the seat behind the booking's back.
    conn.execute(
        "UPDATE seats SET status = 'AVAILABLE', booking_id = NULL WHERE booking_id = ?",
        (booking["id"],),
    )
    report = check_integrity(conn)
    assert report["healthy"] is False
    assert report["problems"]


def test_random_operations_keep_data_consistent(conn):
    rng = random.Random(7)
    pax = [new_passenger(conn, f"P{i}")["id"] for i in range(30)]
    made = []

    for _ in range(200):
        action = rng.choice(["book", "book", "captcha", "pay", "cancel", "fail"])
        try:
            if action == "book":
                booking = book(
                    conn, rng.sample(pax, rng.randint(1, 3)),
                    class_code=rng.choice(["SL", "1A"]),
                    quota=rng.choice(["GENERAL", "TATKAL"]),
                )
                made.append(booking["id"])
            elif made:
                booking_id = rng.choice(made)
                if action == "captcha":
                    bs.mark_captcha_verified(conn, booking_id)
                elif action == "pay":
                    bs.confirm_payment(conn, booking_id)
                elif action == "cancel":
                    bs.cancel_booking(conn, booking_id)
                else:
                    bs.fail_booking(conn, booking_id, "test failure")
        except BookingError:
            pass  # refused actions are expected; they must not corrupt anything

    assert len(made) >= 3
    report = check_integrity(conn)
    assert report["healthy"], report["problems"]