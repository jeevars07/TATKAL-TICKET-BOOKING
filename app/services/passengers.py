"""Saved passengers: validation and create / read / update / delete."""
from app.db import transaction
from app.errors import NotFoundError, ValidationError

VALID_GENDERS = ("M", "F", "O")
VALID_BERTHS = ("NO_PREF", "LB", "MB", "UB", "SL", "SU")


def _clean(data):
    if not isinstance(data, dict):
        raise ValidationError("Passenger data must be a JSON object.")

    name = " ".join(str(data.get("name") or "").split())
    if not name or len(name) > 60:
        raise ValidationError("Passenger name is required (maximum 60 characters).")

    try:
        age = int(str(data.get("age")).strip())
    except ValueError:
        raise ValidationError("Age must be a whole number.") from None
    if not 1 <= age <= 120:
        raise ValidationError("Age must be between 1 and 120.")

    gender = str(data.get("gender") or "").strip().upper()
    if gender not in VALID_GENDERS:
        raise ValidationError("Gender must be M, F or O.")

    berth = str(data.get("berth_preference") or "NO_PREF").strip().upper()
    if berth not in VALID_BERTHS:
        raise ValidationError("Berth preference must be one of: " + ", ".join(VALID_BERTHS) + ".")

    return {"name": name, "age": age, "gender": gender, "berth_preference": berth}


def list_passengers(conn):
    rows = conn.execute("SELECT * FROM passengers ORDER BY name, id").fetchall()
    return [dict(r) for r in rows]


def get_passenger(conn, passenger_id):
    row = conn.execute("SELECT * FROM passengers WHERE id = ?", (passenger_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Passenger {passenger_id} was not found.")
    return dict(row)


def create_passenger(conn, data):
    clean = _clean(data)
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO passengers (name, age, gender, berth_preference) VALUES (?, ?, ?, ?)",
            (clean["name"], clean["age"], clean["gender"], clean["berth_preference"]),
        )
        passenger_id = cursor.lastrowid
    return get_passenger(conn, passenger_id)


def update_passenger(conn, passenger_id, data):
    clean = _clean(data)
    with transaction(conn):
        cursor = conn.execute(
            "UPDATE passengers SET name = ?, age = ?, gender = ?, berth_preference = ? WHERE id = ?",
            (clean["name"], clean["age"], clean["gender"], clean["berth_preference"], passenger_id),
        )
        if cursor.rowcount != 1:
            raise NotFoundError(f"Passenger {passenger_id} was not found.")
    return get_passenger(conn, passenger_id)


def delete_passenger(conn, passenger_id):
    with transaction(conn):
        cursor = conn.execute("DELETE FROM passengers WHERE id = ?", (passenger_id,))
        if cursor.rowcount != 1:
            raise NotFoundError(f"Passenger {passenger_id} was not found.")