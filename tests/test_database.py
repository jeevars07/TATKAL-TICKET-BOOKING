"""Phase 2 tests: schema rules, seeding, transactions and double-booking protection."""
import sqlite3
from datetime import date

import pytest

from app import db, seed

DAYS = 2
TRAIN_COUNT = len(seed.TRAINS)


@pytest.fixture
def conn(tmp_path):
    connection = db.get_connection(tmp_path / "test.db")
    db.init_db(connection)
    seed.seed_all(connection, start_date=date(2026, 12, 1), days=DAYS)
    yield connection
    connection.close()


def make_booking(conn, attempt_key):
    train = conn.execute(
        "SELECT id, source_station_id, destination_station_id FROM trains LIMIT 1"
    ).fetchone()
    cursor = conn.execute(
        """INSERT INTO bookings
           (attempt_key, train_id, journey_date, class_code, quota,
            source_station_id, destination_station_id, passenger_count, total_fare)
           VALUES (?, ?, '2026-12-01', 'SL', 'GENERAL', ?, ?, 1, 500)""",
        (attempt_key, train["id"], train["source_station_id"], train["destination_station_id"]),
    )
    return cursor.lastrowid


def test_seed_counts(conn):
    counts = db.table_counts(conn)
    assert counts["stations"] == len(seed.STATIONS)
    assert counts["trains"] == TRAIN_COUNT
    assert counts["train_classes"] == TRAIN_COUNT * 4
    assert counts["seats"] == TRAIN_COUNT * DAYS * seed.SEATS_PER_TRAIN_PER_DAY


def test_seed_is_idempotent(conn):
    before = db.table_counts(conn)
    seed.seed_all(conn, start_date=date(2026, 12, 1), days=DAYS)
    assert db.table_counts(conn) == before


def test_both_quotas_exist(conn):
    quotas = {row["quota"] for row in conn.execute("SELECT DISTINCT quota FROM seats")}
    assert quotas == {"GENERAL", "TATKAL"}


def test_foreign_keys_are_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """INSERT INTO bookings
               (attempt_key, train_id, journey_date, class_code, quota,
                source_station_id, destination_station_id, passenger_count)
               VALUES ('bad', 9999, '2026-12-01', 'SL', 'GENERAL', 1, 2, 1)"""
        )


def test_duplicate_attempt_key_is_rejected(conn):
    make_booking(conn, "attempt-1")
    with pytest.raises(sqlite3.IntegrityError):
        make_booking(conn, "attempt-1")


def test_seat_cannot_be_claimed_twice(conn):
    seat_id = conn.execute(
        "SELECT id FROM seats WHERE status = 'AVAILABLE' LIMIT 1"
    ).fetchone()["id"]
    booking_a = make_booking(conn, "A")
    booking_b = make_booking(conn, "B")

    claim = (
        "UPDATE seats SET status = 'BOOKED', booking_id = ? "
        "WHERE id = ? AND status = 'AVAILABLE'"
    )
    first = conn.execute(claim, (booking_a, seat_id))
    second = conn.execute(claim, (booking_b, seat_id))

    assert first.rowcount == 1   # first attempt wins
    assert second.rowcount == 0  # second attempt gets nothing


def test_seat_status_rule_is_enforced(conn):
    seat_id = conn.execute("SELECT id FROM seats LIMIT 1").fetchone()["id"]
    with pytest.raises(sqlite3.IntegrityError):
        # BOOKED without a booking_id breaks the CHECK rule
        conn.execute("UPDATE seats SET status = 'BOOKED' WHERE id = ?", (seat_id,))


def test_one_seat_one_passenger(conn):
    seat_id = conn.execute("SELECT id FROM seats LIMIT 1").fetchone()["id"]
    booking_id = make_booking(conn, "C")
    insert = (
        "INSERT INTO booking_passengers "
        "(booking_id, name, age, gender, berth_preference, seat_id) "
        "VALUES (?, ?, 30, 'M', 'NO_PREF', ?)"
    )
    conn.execute(insert, (booking_id, "Passenger One", seat_id))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (booking_id, "Passenger Two", seat_id))


def test_invalid_passenger_data_is_rejected(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO passengers (name, age, gender) VALUES ('Test', 200, 'M')"
        )


def test_transaction_rolls_back_on_error(conn):
    before = db.table_counts(conn)["stations"]
    with pytest.raises(RuntimeError):
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO stations (code, name, city, state) VALUES ('XXX', 'Temp', 'T', 'T')"
            )
            raise RuntimeError("something went wrong")
    assert db.table_counts(conn)["stations"] == before