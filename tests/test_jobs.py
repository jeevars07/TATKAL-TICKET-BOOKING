"""Phase 6 tests: scheduled jobs and the scheduler (no browser needed)."""
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app import create_app, db, seed
from app.errors import (
    DuplicateAttemptError,
    InvalidStateError,
    NotFoundError,
    ValidationError,
)
from app.services import booking as bs
from app.services import jobs
from app.services import passengers as ps
from automation.scheduler import Scheduler


def tomorrow():
    return (date.today() + timedelta(days=1)).isoformat()


def in_seconds(n):
    return (datetime.now(timezone.utc) + timedelta(seconds=n)).isoformat()


def new_passenger(conn, name="Asha"):
    return ps.create_passenger(conn, {"name": name, "age": 30, "gender": "F"})


def job_data(passenger_ids, **overrides):
    data = {
        "train_number": "12675", "journey_date": tomorrow(), "class_code": "SL",
        "quota": "GENERAL", "source_code": "MAS", "destination_code": "CBE",
        "passenger_ids": passenger_ids, "run_at": in_seconds(120),
    }
    data.update(overrides)
    return data


def general_free(conn):
    result = bs.get_availability(conn, "12675", tomorrow(), "SL")
    return result["classes"]["SL"]["GENERAL"]["available"]


# ---------------- creating jobs ----------------
def test_job_is_created_and_listed(conn):
    passenger = new_passenger(conn)
    job = jobs.create_job(conn, job_data([passenger["id"]]))
    assert job["status"] == "SCHEDULED"
    assert job["passenger_ids"] == [passenger["id"]]
    assert job["train_name"] == "Kovai Express"
    assert [j["id"] for j in jobs.list_jobs(conn)] == [job["id"]]


@pytest.mark.parametrize("overrides", [
    {"class_code": "XX"},
    {"quota": "VIP"},
    {"run_at": "not a time"},
    {"run_at": datetime.now().isoformat()},   # no time zone
    {"run_at": in_seconds(-600)},             # already passed
    {"journey_date": "bad-date"},
    {"source_code": "MDU"},                   # wrong route for this train
])
def test_invalid_job_is_rejected(conn, overrides):
    passenger = new_passenger(conn)
    with pytest.raises(ValidationError):
        jobs.create_job(conn, job_data([passenger["id"]], **overrides))


def test_unknown_train_is_rejected(conn):
    passenger = new_passenger(conn)
    with pytest.raises(NotFoundError):
        jobs.create_job(conn, job_data([passenger["id"]], train_number="00000"))


def test_unknown_passenger_is_rejected(conn):
    with pytest.raises(NotFoundError):
        jobs.create_job(conn, job_data([9999]))


def test_tatkal_passenger_limit(conn):
    with pytest.raises(ValidationError):
        jobs.create_job(conn, job_data([1, 2, 3, 4, 5], quota="TATKAL"))


def test_duplicate_job_is_rejected_until_cancelled(conn):
    passenger = new_passenger(conn)
    first = jobs.create_job(conn, job_data([passenger["id"]]))
    with pytest.raises(DuplicateAttemptError):
        jobs.create_job(conn, job_data([passenger["id"]]))
    jobs.cancel_job(conn, first["id"])
    assert jobs.create_job(conn, job_data([passenger["id"]]))["status"] == "SCHEDULED"


def test_cancel_job(conn):
    passenger = new_passenger(conn)
    job = jobs.create_job(conn, job_data([passenger["id"]]))
    assert jobs.cancel_job(conn, job["id"])["status"] == "CANCELLED"
    with pytest.raises(InvalidStateError):
        jobs.cancel_job(conn, job["id"])


# ---------------- claiming and timing ----------------
def test_due_job_is_claimed_once(conn):
    passenger = new_passenger(conn)
    job = jobs.create_job(conn, job_data([passenger["id"]], run_at=in_seconds(5)))
    claimed = jobs.claim_due_job(conn)
    assert claimed["id"] == job["id"]
    assert claimed["status"] == "RUNNING"
    assert jobs.claim_due_job(conn) is None  # nobody can claim it twice


def test_future_job_is_not_claimed(conn):
    passenger = new_passenger(conn)
    jobs.create_job(conn, job_data([passenger["id"]], run_at=in_seconds(300)))
    assert jobs.claim_due_job(conn) is None


def test_missed_job_is_expired(conn):
    passenger = new_passenger(conn)
    job = jobs.create_job(conn, job_data([passenger["id"]], run_at=in_seconds(5)))
    later = datetime.now(timezone.utc) + timedelta(minutes=10)
    assert jobs.expire_missed_jobs(conn, now=later) == 1
    expired = jobs.get_job(conn, job["id"])
    assert expired["status"] == "FAILED"
    assert "Missed" in expired["message"]


def test_cancelled_job_cannot_be_updated(conn):
    passenger = new_passenger(conn)
    job = jobs.create_job(conn, job_data([passenger["id"]]))
    jobs.cancel_job(conn, job["id"])
    assert jobs.update_job(conn, job["id"], "RUNNING", "x") is False
    assert jobs.is_cancelled(conn, job["id"]) is True


# ---------------- scheduler ----------------
def test_scheduler_runs_a_due_job(conn):
    passenger = new_passenger(conn)
    job = jobs.create_job(conn, job_data([passenger["id"]], run_at=in_seconds(1)))

    def runner(claimed):
        assert claimed["status"] == "RUNNING"
        jobs.update_job(conn, claimed["id"], "COMPLETED", "done", pnr="DM12345678")
        return 0

    scheduler = Scheduler(runner=runner)
    assert scheduler.run_once(conn) is True
    assert jobs.get_job(conn, job["id"])["status"] == "COMPLETED"
    assert scheduler.run_once(conn) is False  # nothing left to do


def test_crashed_bot_fails_job_and_releases_seats(conn):
    passenger = new_passenger(conn)
    job = jobs.create_job(conn, job_data([passenger["id"]], run_at=in_seconds(1)))
    booking = bs.create_booking(
        conn, train_number="12675", journey_date=tomorrow(), class_code="SL",
        quota="GENERAL", source_code="MAS", destination_code="CBE",
        passenger_ids=[passenger["id"]], attempt_key=uuid.uuid4().hex,
    )
    assert general_free(conn) == 35

    def crashing_runner(claimed):
        jobs.update_job(conn, claimed["id"], "WAITING_CAPTCHA", "waiting",
                        booking_id=booking["id"])
        return 1  # exits without finishing the job

    assert Scheduler(runner=crashing_runner).run_once(conn) is True
    final = jobs.get_job(conn, job["id"])
    assert final["status"] == "FAILED"
    assert "unexpectedly" in final["message"]
    assert bs.get_booking(conn, booking["id"])["status"] == "FAILED"
    assert general_free(conn) == 36


# ---------------- API ----------------
@pytest.fixture
def client(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE_PATH": str(tmp_path / "jobs_api.db"),
        "AUTO_SEED": False,
    })
    connection = db.get_connection(app.config["DATABASE_PATH"])
    seed.seed_all(connection, start_date=date.today(), days=3)
    connection.close()
    return app.test_client()


def test_api_create_list_cancel(client):
    passenger = client.post(
        "/api/passengers", json={"name": "Asha", "age": 30, "gender": "F"}
    ).get_json()["passenger"]

    created = client.post("/api/jobs", json=job_data([passenger["id"]]))
    assert created.status_code == 201
    job = created.get_json()["job"]
    assert job["status"] == "SCHEDULED"

    listed = client.get("/api/jobs").get_json()["jobs"]
    assert [j["id"] for j in listed] == [job["id"]]

    cancelled = client.post(f"/api/jobs/{job['id']}/cancel").get_json()["job"]
    assert cancelled["status"] == "CANCELLED"


def test_api_rejects_bad_job(client):
    response = client.post("/api/jobs", json={})
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "VALIDATION_ERROR"


def test_api_unknown_job_is_404(client):
    assert client.post("/api/jobs/999/cancel").status_code == 404