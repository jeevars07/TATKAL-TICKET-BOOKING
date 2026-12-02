"""Demo data for the simulator.

IMPORTANT: every train, timing and fare below is fictional demo data.
It is NOT a real railway timetable or fare chart.
Running the seed again is safe: it only adds rows that are missing
(for example seats for new dates).
"""
from datetime import date, timedelta

from app import config
from app.db import transaction

# (code, name, city, state)
STATIONS = [
    ("MAS", "Chennai Central", "Chennai", "Tamil Nadu"),
    ("CBE", "Coimbatore Junction", "Coimbatore", "Tamil Nadu"),
    ("MDU", "Madurai Junction", "Madurai", "Tamil Nadu"),
    ("TPJ", "Tiruchirappalli Junction", "Tiruchirappalli", "Tamil Nadu"),
    ("SA", "Salem Junction", "Salem", "Tamil Nadu"),
    ("ED", "Erode Junction", "Erode", "Tamil Nadu"),
    ("TEN", "Tirunelveli Junction", "Tirunelveli", "Tamil Nadu"),
    ("SBC", "KSR Bengaluru City", "Bengaluru", "Karnataka"),
    ("ERS", "Ernakulam Junction", "Kochi", "Kerala"),
    ("NDLS", "New Delhi", "New Delhi", "Delhi"),
]

# (number, name, source code, destination code, departs, arrives, arrival day offset, km)
TRAINS = [
    ("12675", "Kovai Express", "MAS", "CBE", "06:10", "13:15", 0, 500),
    ("12635", "Vaigai Express", "MAS", "MDU", "13:50", "21:35", 0, 497),
    ("12637", "Pandian Express", "MAS", "MDU", "21:40", "06:20", 1, 497),
    ("12608", "Lalbagh Express", "MAS", "SBC", "15:30", "21:20", 0, 362),
    ("12621", "Tamil Nadu Express", "MAS", "NDLS", "22:00", "06:30", 2, 2182),
]

# Fare = BASE_FARE[class] + distance * RATE_PER_KM[class]  (rounded)
BASE_FARE = {"SL": 100, "3A": 200, "2A": 300, "1A": 500}
RATE_PER_KM = {"SL": 0.60, "3A": 1.60, "2A": 2.30, "1A": 3.90}

# Seat layout per class. Berth types repeat in the order listed.
LAYOUT = {
    "SL": {
        "coaches": ["S1", "S2"],
        "seats_per_coach": 24,
        "berths": ["LB", "MB", "UB", "LB", "MB", "UB", "SL", "SU"],
    },
    "3A": {
        "coaches": ["B1"],
        "seats_per_coach": 24,
        "berths": ["LB", "MB", "UB", "LB", "MB", "UB", "SL", "SU"],
    },
    "2A": {
        "coaches": ["A1"],
        "seats_per_coach": 18,
        "berths": ["LB", "UB", "LB", "UB", "SL", "SU"],
    },
    "1A": {
        "coaches": ["H1"],
        "seats_per_coach": 8,
        "berths": ["LB", "UB"],
    },
}

SEATS_PER_TRAIN_PER_DAY = sum(
    len(cfg["coaches"]) * cfg["seats_per_coach"] for cfg in LAYOUT.values()
)  # = 98


def seed_stations(conn):
    conn.executemany(
        "INSERT OR IGNORE INTO stations (code, name, city, state) VALUES (?, ?, ?, ?)",
        STATIONS,
    )


def seed_trains(conn):
    station_ids = {
        row["code"]: row["id"] for row in conn.execute("SELECT id, code FROM stations")
    }
    for number, name, src, dst, dep, arr, offset, km in TRAINS:
        conn.execute(
            """INSERT OR IGNORE INTO trains
               (train_number, train_name, source_station_id, destination_station_id,
                departure_time, arrival_time, arrival_day_offset, distance_km)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (number, name, station_ids[src], station_ids[dst], dep, arr, offset, km),
        )

    for train in conn.execute("SELECT id, distance_km FROM trains").fetchall():
        for class_code in LAYOUT:
            fare = BASE_FARE[class_code] + round(train["distance_km"] * RATE_PER_KM[class_code])
            conn.execute(
                "INSERT OR IGNORE INTO train_classes (train_id, class_code, base_fare) "
                "VALUES (?, ?, ?)",
                (train["id"], class_code, fare),
            )


def seed_seats(conn, start_date=None, days=None):
    """Create seats for every train, class and date. Every 4th seat is Tatkal quota."""
    start_date = start_date or date.today()
    days = days if days is not None else config.SEED_DAYS

    train_ids = [row["id"] for row in conn.execute("SELECT id FROM trains")]
    rows = []
    for offset in range(days):
        journey_date = (start_date + timedelta(days=offset)).isoformat()
        for train_id in train_ids:
            for class_code, cfg in LAYOUT.items():
                for coach in cfg["coaches"]:
                    for seat_no in range(1, cfg["seats_per_coach"] + 1):
                        berth = cfg["berths"][(seat_no - 1) % len(cfg["berths"])]
                        quota = "TATKAL" if seat_no % 4 == 0 else "GENERAL"
                        rows.append(
                            (train_id, journey_date, class_code, quota, coach, seat_no, berth)
                        )

    conn.executemany(
        """INSERT OR IGNORE INTO seats
           (train_id, journey_date, class_code, quota, coach, seat_number, berth_type)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )


def seed_all(conn, start_date=None, days=None):
    """Seed everything inside one transaction (all or nothing)."""
    with transaction(conn):
        seed_stations(conn)
        seed_trains(conn)
        seed_seats(conn, start_date, days)