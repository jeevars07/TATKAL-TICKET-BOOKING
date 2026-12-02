"""Phase 3 tests for the JSON API."""
import uuid
from datetime import date, timedelta

import pytest

from app import create_app, db, seed


@pytest.fixture
def client(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE_PATH": str(tmp_path / "api_test.db"),
        "AUTO_SEED": False,
    })
    connection = db.get_connection(app.config["DATABASE_PATH"])
    seed.seed_all(connection, start_date=date.today(), days=3)
    connection.close()
    return app.test_client()


def tomorrow():
    return (date.today() + timedelta(days=1)).isoformat()


def add_passenger(client, name="Asha"):
    response = client.post("/api/passengers", json={"name": name, "age": 30, "gender": "F"})
    assert response.status_code == 201
    return response.get_json()["passenger"]


def booking_payload(passenger_ids, **overrides):
    payload = {
        "train_number": "12675", "journey_date": tomorrow(), "class_code": "SL",
        "quota": "GENERAL", "source_code": "MAS", "destination_code": "CBE",
        "passenger_ids": passenger_ids, "attempt_key": uuid.uuid4().hex,
    }
    payload.update(overrides)
    return payload


def test_health(client):
    body = client.get("/api/health").get_json()
    assert body == {"ok": True, "status": "running"}


def test_search_and_availability(client):
    trains = client.get("/api/trains?number=12675").get_json()["trains"]
    assert len(trains) == 1 and trains[0]["train_name"] == "Kovai Express"
    assert trains[0]["fares"]["SL"] == 400

    response = client.get(f"/api/availability?train_number=12675&date={tomorrow()}&class=SL")
    slot = response.get_json()["availability"]["classes"]["SL"]
    assert slot["GENERAL"]["available"] == 36 and slot["TATKAL"]["available"] == 12


def test_passenger_crud(client):
    saved = add_passenger(client)
    assert client.get("/api/passengers").get_json()["passengers"][0]["id"] == saved["id"]
    updated = client.put(f"/api/passengers/{saved['id']}",
                         json={"name": "Asha K", "age": 31, "gender": "F"})
    assert updated.get_json()["passenger"]["age"] == 31
    assert client.delete(f"/api/passengers/{saved['id']}").status_code == 200
    assert client.get(f"/api/passengers/{saved['id']}").status_code == 404


def test_invalid_passenger_returns_400(client):
    response = client.post("/api/passengers", json={"name": "", "age": 30, "gender": "F"})
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "VALIDATION_ERROR"


def test_booking_and_duplicate_attempt(client):
    passenger = add_passenger(client)
    payload = booking_payload([passenger["id"]])

    created = client.post("/api/bookings", json=payload)
    assert created.status_code == 201
    booking = created.get_json()["booking"]
    assert booking["status"] == "CAPTCHA_PENDING"

    repeated = client.post("/api/bookings", json=payload)  # same attempt_key
    assert repeated.status_code == 409
    assert repeated.get_json()["error"]["code"] == "DUPLICATE_ATTEMPT"

    detail = client.get(f"/api/bookings/{booking['id']}").get_json()
    assert [h["event_type"] for h in detail["history"]] == ["ATTEMPT_STARTED", "SEATS_LOCKED"]


def test_unavailable_seats_returns_409(client):
    ids = [add_passenger(client, f"P{i}")["id"] for i in range(3)]
    response = client.post("/api/bookings",
                           json=booking_payload(ids, class_code="1A", quota="TATKAL"))
    body = response.get_json()
    assert response.status_code == 409
    assert body["error"]["code"] == "SEATS_UNAVAILABLE"
    assert body["booking_id"] is not None


def test_cancel_over_api(client):
    passenger = add_passenger(client)
    booking = client.post("/api/bookings", json=booking_payload([passenger["id"]])).get_json()["booking"]
    cancelled = client.post(f"/api/bookings/{booking['id']}/cancel").get_json()["booking"]
    assert cancelled["status"] == "CANCELLED"


def test_missing_fields_and_bad_json(client):
    assert client.post("/api/bookings", json={"train_number": "12675"}).status_code == 400
    assert client.post("/api/bookings", data="not json",
                       content_type="application/json").status_code == 400


def test_unknown_route_returns_json_404(client):
    response = client.get("/api/nothing-here")
    assert response.status_code == 404
    assert response.get_json()["ok"] is False