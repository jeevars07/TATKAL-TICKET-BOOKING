"""Phase 4 tests: dashboard page, static files and the history endpoint."""
import uuid
from datetime import date, timedelta

import pytest

from app import create_app, db, seed


@pytest.fixture
def client(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE_PATH": str(tmp_path / "pages_test.db"),
        "AUTO_SEED": False,
    })
    connection = db.get_connection(app.config["DATABASE_PATH"])
    seed.seed_all(connection, start_date=date.today(), days=3)
    connection.close()
    return app.test_client()


def test_dashboard_page_loads(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Smart Tatkal Booking Assistant" in response.data
    assert b'id="bookingForm"' in response.data
    assert b'id="passengerList"' in response.data
    response.close()


def test_static_files_are_served(client):
    for path in ("/static/css/style.css", "/static/js/app.js"):
        response = client.get(path)
        assert response.status_code == 200, path
        response.close()


def test_history_lists_events_newest_first(client):
    assert client.get("/api/history").get_json()["history"] == []

    passenger = client.post(
        "/api/passengers", json={"name": "Asha", "age": 30, "gender": "F"}
    ).get_json()["passenger"]
    client.post("/api/bookings", json={
        "train_number": "12675",
        "journey_date": (date.today() + timedelta(days=1)).isoformat(),
        "class_code": "SL", "quota": "GENERAL",
        "source_code": "MAS", "destination_code": "CBE",
        "passenger_ids": [passenger["id"]], "attempt_key": uuid.uuid4().hex,
    })

    events = [h["event_type"] for h in client.get("/api/history").get_json()["history"]]
    assert events == ["SEATS_LOCKED", "ATTEMPT_STARTED"]