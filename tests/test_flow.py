"""Phase 5 tests: the CAPTCHA -> review -> payment -> ticket flow."""
import uuid
from datetime import date, timedelta

import pytest

from app import create_app, db, seed


@pytest.fixture
def client(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE_PATH": str(tmp_path / "flow_test.db"),
        "AUTO_SEED": False,
    })
    connection = db.get_connection(app.config["DATABASE_PATH"])
    seed.seed_all(connection, start_date=date.today(), days=3)
    connection.close()
    return app.test_client()


def tomorrow():
    return (date.today() + timedelta(days=1)).isoformat()


def new_booking(client):
    passenger = client.post(
        "/api/passengers", json={"name": "Asha", "age": 30, "gender": "F"}
    ).get_json()["passenger"]
    response = client.post("/api/bookings", json={
        "train_number": "12675", "journey_date": tomorrow(), "class_code": "SL",
        "quota": "GENERAL", "source_code": "MAS", "destination_code": "CBE",
        "passenger_ids": [passenger["id"]], "attempt_key": uuid.uuid4().hex,
    })
    assert response.status_code == 201
    return response.get_json()["booking"]["id"]


def status_of(client, booking_id):
    return client.get(f"/api/bookings/{booking_id}").get_json()["booking"]["status"]


def general_free(client):
    url = f"/api/availability?train_number=12675&date={tomorrow()}&class=SL"
    return client.get(url).get_json()["availability"]["classes"]["SL"]["GENERAL"]["available"]


def current_code(client, booking_id):
    with client.session_transaction() as sess:
        return sess[f"captcha_{booking_id}"]["code"]


def pass_captcha(client, booking_id):
    client.get(f"/booking/{booking_id}/captcha")  # creates the challenge
    code = current_code(client, booking_id)
    return client.post(f"/booking/{booking_id}/captcha", data={"captcha": code.lower()})


def test_booking_home_goes_to_captcha(client):
    booking_id = new_booking(client)
    response = client.get(f"/booking/{booking_id}")
    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/booking/{booking_id}/captcha")


def test_captcha_page_shows_picture_and_input(client):
    booking_id = new_booking(client)
    response = client.get(f"/booking/{booking_id}/captcha")
    assert response.status_code == 200
    assert b"<svg" in response.data
    assert b'id="captchaInput"' in response.data


def test_wrong_then_correct_captcha(client):
    booking_id = new_booking(client)
    client.get(f"/booking/{booking_id}/captcha")

    wrong = client.post(f"/booking/{booking_id}/captcha", data={"captcha": "!!!!!"})
    assert wrong.status_code == 200
    assert b"did not match" in wrong.data
    assert status_of(client, booking_id) == "CAPTCHA_PENDING"

    right = pass_captcha(client, booking_id)
    assert right.status_code == 302
    assert status_of(client, booking_id) == "PAYMENT_PENDING"
    assert client.get(f"/booking/{booking_id}/review").status_code == 200


def test_three_wrong_captchas_fail_the_booking(client):
    booking_id = new_booking(client)
    assert general_free(client) == 35
    client.get(f"/booking/{booking_id}/captcha")
    for _ in range(3):
        response = client.post(f"/booking/{booking_id}/captcha", data={"captcha": "!!!!!"})
    assert response.status_code == 302
    assert status_of(client, booking_id) == "FAILED"
    assert general_free(client) == 36  # seats released
    assert client.get(f"/booking/{booking_id}/ended").status_code == 200


def test_steps_cannot_be_skipped(client):
    booking_id = new_booking(client)
    review = client.get(f"/booking/{booking_id}/review")
    assert review.status_code == 302
    pay = client.post(f"/booking/{booking_id}/payment", data={"outcome": "success"})
    assert pay.status_code == 302
    assert status_of(client, booking_id) == "CAPTCHA_PENDING"


def test_declined_payment_can_be_retried(client):
    booking_id = new_booking(client)
    pass_captcha(client, booking_id)

    declined = client.post(f"/booking/{booking_id}/payment", data={"outcome": "decline"})
    assert declined.status_code == 200
    assert b"declined" in declined.data
    assert status_of(client, booking_id) == "PAYMENT_PENDING"

    paid = client.post(f"/booking/{booking_id}/payment", data={"outcome": "success"})
    assert paid.status_code == 302
    ticket = client.get(f"/booking/{booking_id}/ticket")
    assert ticket.status_code == 200
    assert b"DEMO TICKET" in ticket.data

    booking = client.get(f"/api/bookings/{booking_id}").get_json()["booking"]
    assert booking["status"] == "CONFIRMED"
    assert booking["pnr"].startswith("DM")
    assert booking["pnr"].encode() in ticket.data


def test_double_payment_makes_only_one_confirmation(client):
    booking_id = new_booking(client)
    pass_captcha(client, booking_id)
    client.post(f"/booking/{booking_id}/payment", data={"outcome": "success"})
    second = client.post(f"/booking/{booking_id}/payment", data={"outcome": "success"})
    assert second.status_code == 302

    history = client.get(f"/api/bookings/{booking_id}").get_json()["history"]
    assert [h["event_type"] for h in history].count("CONFIRMED") == 1


def test_cancel_from_the_flow(client):
    booking_id = new_booking(client)
    assert general_free(client) == 35
    response = client.post(f"/booking/{booking_id}/cancel")
    assert response.status_code == 302
    assert status_of(client, booking_id) == "CANCELLED"
    assert general_free(client) == 36
    home = client.get(f"/booking/{booking_id}")
    assert home.headers["Location"].endswith("/ended")
    assert client.get(f"/booking/{booking_id}/ended").status_code == 200


def test_unknown_booking_page_is_html_but_api_stays_json(client):
    page = client.get("/booking/9999")
    assert page.status_code == 404
    assert "text/html" in page.content_type
    api = client.get("/api/bookings/9999")
    assert api.status_code == 404
    assert api.get_json()["error"]["code"] == "NOT_FOUND"