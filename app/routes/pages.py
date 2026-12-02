"""Dashboard and the booking-flow pages (simulated CAPTCHA, review, payment, ticket)."""
import logging
from datetime import datetime, timezone

from flask import Blueprint, redirect, render_template, request, session, url_for

from app import config
from app.db import get_db
from app.errors import InvalidStateError
from app.services import booking as bs
from app.services import captcha

log = logging.getLogger("tatkal.web")
pages_bp = Blueprint("pages", __name__)

MAX_CAPTCHA_TRIES = 3

# Which page a booking belongs on, by status. Anything else shows the "ended" page.
PAGE_FOR_STATUS = {
    "CAPTCHA_PENDING": "pages.captcha_page",
    "PAYMENT_PENDING": "pages.review_page",
    "CONFIRMED": "pages.ticket_page",
}


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _booking_for(booking_id):
    """Load a booking (after freeing any expired seat holds). 404 page if missing."""
    conn = get_db()
    bs.release_expired_holds(conn)
    return bs.get_booking(conn, booking_id)


def _home(booking_id):
    return redirect(url_for("pages.booking_home", booking_id=booking_id))


def _hold_seconds_left(booking):
    """Seconds until the seat hold runs out (0 once the booking is over)."""
    if booking["status"] not in bs.HOLD_STATUSES:
        return 0
    updated = datetime.strptime(booking["updated_at"], "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc
    )
    elapsed = (datetime.now(timezone.utc) - updated).total_seconds()
    return max(0, int(config.SEAT_HOLD_MINUTES * 60 - elapsed))


def _page(template, booking, step=None, **extra):
    return render_template(
        template, booking=booking, step=step, hold_left=_hold_seconds_left(booking), **extra
    )


# ----------------------------------------------------------------------
# Dashboard
# ----------------------------------------------------------------------
@pages_bp.get("/")
def index():
    return render_template("index.html")


# ----------------------------------------------------------------------
# Booking flow
# ----------------------------------------------------------------------
@pages_bp.get("/booking/<int:booking_id>")
def booking_home(booking_id):
    """Send the person to whichever step this booking is on."""
    booking = _booking_for(booking_id)
    endpoint = PAGE_FOR_STATUS.get(booking["status"], "pages.ended_page")
    return redirect(url_for(endpoint, booking_id=booking_id))


# ---------------- step 1: CAPTCHA ----------------
def _render_captcha(booking, data, error=None):
    return _page(
        "captcha.html", booking, step=1,
        captcha_svg=captcha.render_svg(data["code"]),
        tries_left=MAX_CAPTCHA_TRIES - data["tries"],
        error=error,
    )


@pages_bp.get("/booking/<int:booking_id>/captcha")
def captcha_page(booking_id):
    booking = _booking_for(booking_id)
    if booking["status"] != "CAPTCHA_PENDING":
        return _home(booking_id)

    key = f"captcha_{booking_id}"
    data = session.get(key)
    if data is None or request.args.get("refresh") == "1":
        data = {"code": captcha.new_code(), "tries": data["tries"] if data else 0}
        session[key] = data
    return _render_captcha(booking, data)


@pages_bp.post("/booking/<int:booking_id>/captcha")
def captcha_submit(booking_id):
    conn = get_db()
    booking = _booking_for(booking_id)
    if booking["status"] != "CAPTCHA_PENDING":
        return _home(booking_id)

    key = f"captcha_{booking_id}"
    data = session.get(key)
    answer = request.form.get("captcha", "").strip().upper()

    if data and answer == data["code"]:
        session.pop(key, None)
        try:
            bs.mark_captcha_verified(conn, booking_id)
        except InvalidStateError:
            pass  # already moved on (for example a double submit)
        return _home(booking_id)

    tries = (data["tries"] if data else 0) + 1
    log.warning("booking=%s wrong CAPTCHA (%s/%s)", booking_id, tries, MAX_CAPTCHA_TRIES)
    bs.record_event(conn, booking_id, "CAPTCHA_FAILED",
                    f"Wrong CAPTCHA (attempt {tries} of {MAX_CAPTCHA_TRIES}).")

    if tries >= MAX_CAPTCHA_TRIES:
        session.pop(key, None)
        try:
            bs.fail_booking(conn, booking_id, "Too many wrong CAPTCHA attempts.")
        except InvalidStateError:
            pass
        return _home(booking_id)

    data = {"code": captcha.new_code(), "tries": tries}
    session[key] = data
    return _render_captcha(booking, data, error="That did not match. Here is a new image.")


# ---------------- step 2: review ----------------
@pages_bp.get("/booking/<int:booking_id>/review")
def review_page(booking_id):
    booking = _booking_for(booking_id)
    if booking["status"] != "PAYMENT_PENDING":
        return _home(booking_id)
    return _page("review.html", booking, step=2,
                 per_ticket=booking["total_fare"] // booking["passenger_count"])


# ---------------- step 3: simulated payment ----------------
@pages_bp.get("/booking/<int:booking_id>/payment")
def payment_page(booking_id):
    booking = _booking_for(booking_id)
    if booking["status"] != "PAYMENT_PENDING":
        return _home(booking_id)
    return _page("payment.html", booking, step=3, error=None)


@pages_bp.post("/booking/<int:booking_id>/payment")
def payment_submit(booking_id):
    conn = get_db()
    booking = _booking_for(booking_id)
    if booking["status"] != "PAYMENT_PENDING":
        return _home(booking_id)  # also makes a double click harmless

    try:
        if request.form.get("outcome", "success") == "decline":
            bs.record_event(conn, booking_id, "PAYMENT_DECLINED",
                            "Simulated payment was declined. You can try again.")
            return _page("payment.html", booking, step=3,
                         error="The simulated payment was declined. You can try again or cancel.")
        bs.confirm_payment(conn, booking_id)
    except InvalidStateError:
        pass
    return _home(booking_id)


# ---------------- step 4: ticket ----------------
@pages_bp.get("/booking/<int:booking_id>/ticket")
def ticket_page(booking_id):
    booking = _booking_for(booking_id)
    if booking["status"] != "CONFIRMED":
        return _home(booking_id)
    return _page("ticket.html", booking, step=4,
                 per_ticket=booking["total_fare"] // booking["passenger_count"])


# ---------------- cancelled / failed ----------------
@pages_bp.get("/booking/<int:booking_id>/ended")
def ended_page(booking_id):
    booking = _booking_for(booking_id)
    history = bs.get_history(get_db(), booking_id)
    return _page("ended.html", booking, history=history)


@pages_bp.post("/booking/<int:booking_id>/cancel")
def cancel_flow(booking_id):
    _booking_for(booking_id)
    try:
        bs.cancel_booking(get_db(), booking_id)
    except InvalidStateError:
        pass
    return _home(booking_id)



# ---------------- log viewer ----------------
@pages_bp.get("/logs")
def logs_page():
    return render_template("logs.html")