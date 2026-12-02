"""JSON API used by the dashboard (Phase 4) and the automation bot (Phase 6)."""
from flask import Blueprint, jsonify, request

from app.db import get_db
from app.errors import ValidationError
from app.services import booking as bookings
from app.services import passengers
from app.services import jobs as job_service
from app.services import health as health_service
from app.services import logs as log_service
api_bp = Blueprint("api", __name__, url_prefix="/api")

BOOKING_FIELDS = (
    "train_number", "journey_date", "class_code", "quota",
    "source_code", "destination_code", "passenger_ids", "attempt_key",
)


def ok(http_status=200, **data):
    return jsonify({"ok": True, **data}), http_status


def json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object.")
    return data


@api_bp.get("/health")
def health():
    get_db().execute("SELECT 1")
    return ok(status="running")


@api_bp.get("/stations")
def stations():
    return ok(stations=bookings.list_stations(get_db()))


@api_bp.get("/trains")
def trains():
    found = bookings.search_trains(
        get_db(),
        number=request.args.get("number"),
        name=request.args.get("name"),
        source=request.args.get("source"),
        destination=request.args.get("destination"),
    )
    return ok(trains=found)


@api_bp.get("/availability")
def availability():
    number = request.args.get("train_number")
    journey = request.args.get("date")
    if not number or not journey:
        raise ValidationError("train_number and date are required.")
    result = bookings.get_availability(get_db(), number, journey, request.args.get("class"))
    return ok(availability=result)


# ---------------- passengers ----------------
@api_bp.get("/passengers")
def passengers_list():
    return ok(passengers=passengers.list_passengers(get_db()))


@api_bp.post("/passengers")
def passengers_create():
    return ok(201, passenger=passengers.create_passenger(get_db(), json_body()))


@api_bp.get("/passengers/<int:passenger_id>")
def passengers_get(passenger_id):
    return ok(passenger=passengers.get_passenger(get_db(), passenger_id))


@api_bp.put("/passengers/<int:passenger_id>")
def passengers_update(passenger_id):
    return ok(passenger=passengers.update_passenger(get_db(), passenger_id, json_body()))


@api_bp.delete("/passengers/<int:passenger_id>")
def passengers_delete(passenger_id):
    passengers.delete_passenger(get_db(), passenger_id)
    return ok(deleted=passenger_id)


# ---------------- bookings ----------------
@api_bp.get("/bookings")
def bookings_list():
    return ok(bookings=bookings.list_bookings(get_db()))


@api_bp.post("/bookings")
def bookings_create():
    data = json_body()
    missing = [field for field in BOOKING_FIELDS if field not in data]
    if missing:
        raise ValidationError("Missing field(s): " + ", ".join(missing))
    booking = bookings.create_booking(get_db(), **{field: data[field] for field in BOOKING_FIELDS})
    return ok(201, booking=booking)


@api_bp.get("/bookings/<int:booking_id>")
def bookings_get(booking_id):
    conn = get_db()
    return ok(booking=bookings.get_booking(conn, booking_id),
              history=bookings.get_history(conn, booking_id))


@api_bp.post("/bookings/<int:booking_id>/cancel")
def bookings_cancel(booking_id):
    return ok(booking=bookings.cancel_booking(get_db(), booking_id))



# ---------------- activity log ----------------
@api_bp.get("/history")
def history_list():
    return ok(history=bookings.get_history(get_db(), limit=100))



# ---------------- scheduled bot jobs ----------------
@api_bp.get("/jobs")
def jobs_list():
    return ok(jobs=job_service.list_jobs(get_db()))


@api_bp.post("/jobs")
def jobs_create():
    return ok(201, job=job_service.create_job(get_db(), json_body()))


@api_bp.get("/jobs/<int:job_id>")
def jobs_get(job_id):
    return ok(job=job_service.get_job(get_db(), job_id))


@api_bp.post("/jobs/<int:job_id>/cancel")
def jobs_cancel(job_id):
    return ok(job=job_service.cancel_job(get_db(), job_id))


# ---------------- logs and integrity ----------------
@api_bp.get("/logs")
def logs_list():
    return ok(files=log_service.list_log_files())


@api_bp.get("/logs/<name>")
def logs_tail(name):
    try:
        lines = int(request.args.get("lines", 200))
    except ValueError:
        raise ValidationError("lines must be a whole number.") from None
    return ok(name=name, lines=log_service.tail(name, lines))


@api_bp.get("/integrity")
def integrity():
    return ok(**health_service.check_integrity(get_db()))