"""Phase 6 end-to-end tests: the real bot drives the real dashboard in a headless browser."""
import re
import threading
from datetime import date, datetime, timedelta, timezone

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from app import create_app, db, seed
from app.services import booking as bs
from app.services import jobs
from app.services import passengers as ps
from automation import bot


@pytest.fixture(scope="module")
def browser_available():
    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
    except Exception as exc:  # browser not installed or cannot start
        pytest.skip(f"Chromium is not available ({exc}). Run: playwright install chromium")


@pytest.fixture
def live_server(tmp_path):
    db_path = tmp_path / "e2e.db"
    app = create_app({"TESTING": True, "DATABASE_PATH": str(db_path), "AUTO_SEED": False})
    connection = db.get_connection(db_path)
    seed.seed_all(connection, start_date=date.today(), days=3)
    connection.close()

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield app, db_path, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)


def make_claimed_job(conn, passenger_ids, **overrides):
    data = {
        "train_number": "12675",
        "journey_date": (date.today() + timedelta(days=1)).isoformat(),
        "class_code": "SL", "quota": "GENERAL",
        "source_code": "MAS", "destination_code": "CBE",
        "passenger_ids": passenger_ids,
        "run_at": datetime.now(timezone.utc).isoformat(),
    }
    data.update(overrides)
    job = jobs.create_job(conn, data)
    claimed = jobs.claim_due_job(conn)
    assert claimed["id"] == job["id"]
    return claimed


def new_passenger(conn, name):
    return ps.create_passenger(conn, {"name": name, "age": 30, "gender": "F"})


def test_bot_refuses_non_local_addresses():
    with pytest.raises(bot.BotError):
        bot.assert_local_url("https://example.com")
    bot.assert_local_url("http://127.0.0.1:5000")
    bot.assert_local_url("http://localhost:5000")


def test_bot_stops_at_captcha_then_completes(live_server, browser_available):
    app, db_path, base_url = live_server
    conn = db.get_connection(db_path)
    seen = {}
    try:
        passenger = new_passenger(conn, "Asha")
        claimed = make_claimed_job(conn, [passenger["id"]])

        def person(page):
            """Stands in for the human. The real bot only waits here."""
            check = db.get_connection(db_path)
            try:
                seen["status_at_captcha"] = jobs.get_job(check, claimed["id"])["status"]
            finally:
                check.close()
            booking_id = int(re.search(r"/booking/(\d+)", page.url).group(1))
            cookie = next(c for c in page.context.cookies() if c["name"] == "session")
            serializer = app.session_interface.get_signing_serializer(app)
            code = serializer.loads(cookie["value"])[f"captcha_{booking_id}"]["code"]
            page.fill("#captchaInput", code)
            page.click("#captchaSubmit")

        result = bot.run_job(
            claimed["id"], db_path=db_path, base_url=base_url, headless=True,
            slow_mo=0, keep_open_seconds=0, on_captcha=person,
        )

        assert result == "COMPLETED"
        assert seen["status_at_captcha"] == "WAITING_CAPTCHA"  # it really paused there
        final = jobs.get_job(conn, claimed["id"])
        assert final["status"] == "COMPLETED"
        assert final["pnr"].startswith("DM")
        booking = bs.get_booking(conn, final["booking_id"])
        assert booking["status"] == "CONFIRMED"
        assert booking["pnr"] == final["pnr"]
    finally:
        conn.close()


def test_bot_fails_cleanly_when_seats_are_short(live_server, browser_available):
    _, db_path, base_url = live_server
    conn = db.get_connection(db_path)
    try:
        ids = [new_passenger(conn, f"P{i}")["id"] for i in range(3)]
        # Only 2 Tatkal seats exist in 1A, so 3 passengers cannot be booked.
        claimed = make_claimed_job(conn, ids, class_code="1A", quota="TATKAL")

        result = bot.run_job(
            claimed["id"], db_path=db_path, base_url=base_url, headless=True,
            slow_mo=0, keep_open_seconds=0,
        )

        assert result == "FAILED"
        final = jobs.get_job(conn, claimed["id"])
        assert final["status"] == "FAILED"
        assert "seat" in final["message"].lower()
        assert conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0
    finally:
        conn.close()