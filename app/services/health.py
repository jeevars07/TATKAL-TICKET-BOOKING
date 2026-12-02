"""Data integrity check: do seats, bookings and passengers all agree?"""
from app import db
from app.services.booking import ACTIVE_STATUSES


def check_integrity(conn):
    """Return {'healthy': bool, 'problems': [...], 'counts': {...}}. Read-only."""
    problems = []
    marks = ",".join("?" * len(ACTIVE_STATUSES))

    # 1. A booked seat must belong to a booking that is still active.
    rows = conn.execute(
        f"""SELECT s.id FROM seats s
            LEFT JOIN bookings b ON b.id = s.booking_id
            WHERE s.status = 'BOOKED' AND (b.id IS NULL OR b.status NOT IN ({marks}))""",
        ACTIVE_STATUSES,
    ).fetchall()
    for row in rows:
        problems.append(f"Seat {row['id']} is booked, but its booking is missing or finished.")

    # 2. A passenger must never point at a seat that is marked available.
    rows = conn.execute(
        """SELECT bp.id, bp.booking_id, s.id AS seat_id
           FROM booking_passengers bp
           JOIN seats s ON s.id = bp.seat_id
           WHERE s.status = 'AVAILABLE'"""
    ).fetchall()
    for row in rows:
        problems.append(
            f"Booking {row['booking_id']} lists seat {row['seat_id']}, which is marked available."
        )

    # 3. A passenger's seat must be held by the same booking.
    rows = conn.execute(
        """SELECT bp.id, bp.booking_id, s.id AS seat_id
           FROM booking_passengers bp
           JOIN seats s ON s.id = bp.seat_id
           WHERE s.booking_id IS NOT bp.booking_id"""
    ).fetchall()
    for row in rows:
        problems.append(
            f"Seat {row['seat_id']} is shown on booking {row['booking_id']} "
            "but is held by a different booking."
        )

    # 4. Active bookings hold exactly one seat per passenger; finished ones hold none.
    rows = conn.execute(
        """SELECT b.id, b.status, b.passenger_count, COUNT(s.id) AS held
           FROM bookings b
           LEFT JOIN seats s ON s.booking_id = b.id
           GROUP BY b.id"""
    ).fetchall()
    for row in rows:
        expected = row["passenger_count"] if row["status"] in ACTIVE_STATUSES else 0
        if row["held"] != expected:
            problems.append(
                f"Booking {row['id']} ({row['status']}) holds {row['held']} seat(s); "
                f"expected {expected}."
            )

    # 5. A confirmed booking must have a PNR.
    rows = conn.execute(
        "SELECT id FROM bookings WHERE status = 'CONFIRMED' AND (pnr IS NULL OR pnr = '')"
    ).fetchall()
    for row in rows:
        problems.append(f"Booking {row['id']} is confirmed but has no PNR.")

    counts = db.table_counts(conn)
    counts["seats_booked"] = conn.execute(
        "SELECT COUNT(*) FROM seats WHERE status = 'BOOKED'"
    ).fetchone()[0]

    return {"healthy": not problems, "problems": problems, "counts": counts}