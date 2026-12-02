"""Playwright bot for the Smart Tatkal Booking Assistant SIMULATOR.

What it does: opens the local dashboard in a visible browser, fills in the journey
form, ticks the saved passengers, waits for the opening time, checks seats and books.
Then it STOPS at the simulated CAPTCHA and waits for a person to type it. After that
it reviews the booking and pays with the simulated gateway.

What it never does: visit any site except the local simulator, or read / solve the
CAPTCHA. It is started by automation/scheduler.py, not by hand.
"""
import argparse
import logging
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from app import config, db
from app.services import booking as bs
from app.services import jobs

log = logging.getLogger("tatkal.bot")

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
STEP_TIMEOUT_MS = 15_000
BOOKING_PATH = re.compile(r"^/booking/(\d+)")
PNR_FORMAT = re.compile(r"^DM\d{8}$")


class BotError(Exception):
    """A problem the bot understands and can explain to the person."""


class JobCancelled(BotError):
    """The person cancelled the job while the bot was running."""


def assert_local_url(base_url):
    """Hard safety rule: the bot only ever talks to the local simulator."""
    parts = urlparse(base_url)
    if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS:
        raise BotError(
            "Safety stop: this bot only runs against the local simulator "
            "(http://127.0.0.1 or http://localhost)."
        )


class Reporter:
    """Writes progress to the job row and notices if the job was cancelled."""

    def __init__(self, conn, job_id):
        self.conn = conn
        self.job_id = job_id
        self.last_step = "starting"

    def update(self, status, message, **fields):
        self.last_step = message
        log.info("job=%s [%s] %s", self.job_id, status, message)
        if not jobs.update_job(self.conn, self.job_id, status, message, **fields):
            raise JobCancelled("The job was cancelled.")

    def step(self, message):
        self.update("RUNNING", message)

    def check(self):
        if jobs.is_cancelled(self.conn, self.job_id):
            raise JobCancelled("The job was cancelled.")

    def finish(self, status, message, **fields):
        log.info("job=%s [%s] %s", self.job_id, status, message)
        jobs.update_job(self.conn, self.job_id, status, message, **fields)


# ----------------------------------------------------------------------
# Small browser helpers
# ----------------------------------------------------------------------
def _wait_until(page, reporter, when):
    """Wait (checking for cancellation every second) until `when` (UTC)."""
    while True:
        remaining = (when - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            return
        reporter.check()
        page.wait_for_timeout(max(1, int(min(remaining, 1.0) * 1000)))


def _available_seats(page, base_url, job):
    response = page.request.get(
        f"{base_url}/api/availability",
        params={
            "train_number": job["train_number"],
            "date": job["journey_date"],
            "class": job["class_code"],
        },
    )
    if not response.ok:
        raise BotError(f"Seat availability check failed (HTTP {response.status}).")
    data = response.json()["availability"]
    return data["classes"][job["class_code"]][job["quota"]]["available"]


def _wait_for_booking_page(page, timeout_s=20.0):
    """Return (booking_id, None) once a /booking/<id> page opens,
    or (None, message) if the dashboard shows a red error notification."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        match = BOOKING_PATH.search(urlparse(page.url).path)
        if match:
            return int(match.group(1)), None
        try:
            toasts = page.locator(".toast-error")
            if toasts.count():
                return None, toasts.first.inner_text()
        except PlaywrightError:
            pass  # the page was busy navigating; look again
        page.wait_for_timeout(200)
    raise BotError("The booking page did not open in time.")


def _wait_for_captcha(page, conn, reporter, booking_id, timeout_s):
    """Wait for a PERSON to solve the CAPTCHA in the bot's browser window."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        reporter.check()
        booking = bs.get_booking(conn, booking_id)
        if booking["status"] in ("PAYMENT_PENDING", "CONFIRMED"):
            return
        if booking["status"] in ("FAILED", "CANCELLED"):
            raise BotError(
                f"Booking #{booking_id} ended before the CAPTCHA was solved: "
                f"{booking['failure_reason'] or booking['status'].lower()}"
            )
        page.wait_for_timeout(1000)
    raise BotError("Timed out waiting for the CAPTCHA to be solved.")


# ----------------------------------------------------------------------
# The whole booking journey
# ----------------------------------------------------------------------
def _drive(page, conn, rep, job, base_url, state, on_captcha, captcha_timeout):
    ids = job["passenger_ids"]
    count = len(ids)

    # 1. Open the dashboard and make sure it is the simulator
    rep.step("Opening the booking website.")
    page.goto(base_url + "/", wait_until="domcontentloaded")
    if page.locator(".pill-demo").count() == 0:
        raise BotError("Safety stop: this page does not look like the simulator dashboard.")
    page.wait_for_selector('#serverStatus[data-state="online"]')
    page.wait_for_function("() => document.querySelectorAll('#trainNumberList option').length > 0")
    page.wait_for_selector("#passengerList .passenger, #passengerList .muted")
    for passenger_id in ids:
        if page.locator(f'input[data-id="{passenger_id}"]').count() == 0:
            raise BotError(f"Saved passenger #{passenger_id} was not found on the dashboard.")

    # 2. Search by train number (the page fills in the name and route)
    rep.step("Searching for the train.")
    page.fill("#trainNumber", job["train_number"])
    try:
        page.wait_for_function("() => document.getElementById('trainName').value !== ''")
    except PlaywrightTimeout:
        raise BotError(f"Train {job['train_number']} was not found in the simulator.") from None

    # 3. Journey details
    rep.step("Entering the journey details.")
    page.fill("#journeyDate", job["journey_date"])
    page.select_option("#quota", job["quota"])
    page.select_option("#classCode", job["class_code"])

    # 4. Passengers (saved passengers are ticked, which fills in their details)
    rep.step("Selecting the saved passengers.")
    for passenger_id in ids:
        page.check(f'input[data-id="{passenger_id}"]')
    if page.input_value("#paxCount") != str(count):
        raise BotError("The passenger count on the form does not match the selected passengers.")

    # 5. Wait for the configured opening time
    opens_at = jobs.parse_db_time(job["run_at"])
    if opens_at > datetime.now(timezone.utc):
        rep.step(f"Form ready. Waiting for the opening time ({opens_at.astimezone():%H:%M:%S}).")
        _wait_until(page, rep, opens_at)

    # 6. Check seat availability
    rep.step("Checking seat availability.")
    page.wait_for_selector("#availability .avail")
    available = _available_seats(page, base_url, job)
    if available < count:
        raise BotError(
            f"Only {available} {job['quota']} seat(s) available in {job['class_code']}; "
            f"{count} needed."
        )

    # 7. Book (the simulator picks and locks the seats)
    rep.step(f"{available} seat(s) available. Submitting the booking form.")
    page.click("#bookBtn")
    booking_id, refused = _wait_for_booking_page(page)
    if refused:
        raise BotError(f"The simulator refused the booking: {refused}")
    state["booking_id"] = booking_id

    # 8. STOP at the simulated CAPTCHA: a person must solve it
    page.wait_for_selector("#captchaInput")
    page.bring_to_front()
    rep.update(
        "WAITING_CAPTCHA",
        f"Booking #{booking_id} created and seats locked. "
        "Type the CAPTCHA in the bot's browser window.",
        booking_id=booking_id,
    )
    if on_captcha is not None:  # used only by the automated tests (see tests\test_bot_e2e.py)
        on_captcha(page)
    _wait_for_captcha(page, conn, rep, booking_id, captcha_timeout)

    # 9. Review screen
    rep.step("CAPTCHA verified. Reviewing the booking.")
    page.wait_for_selector("#reviewContinue")
    shown = page.locator("#reviewPassengers tbody tr").count()
    if shown != count:
        raise BotError(f"The review screen lists {shown} passenger(s); expected {count}.")
    booking = bs.get_booking(conn, booking_id)
    log.info("job=%s review ok: %s passenger(s), total Rs %s", job["id"], shown, booking["total_fare"])

    # 10. Simulated payment
    page.click("#reviewContinue")
    page.wait_for_selector("#payBtn")
    rep.step("Paying with the simulated gateway.")
    page.check('input[name="outcome"][value="success"]')
    page.click("#payBtn")

    # 11. Ticket with the demo PNR
    page.wait_for_selector("#pnr")
    pnr = page.inner_text("#pnr").strip()
    if not PNR_FORMAT.match(pnr):
        raise BotError(f"Unexpected PNR format on the ticket page: {pnr!r}")
    if bs.get_booking(conn, booking_id)["status"] != "CONFIRMED":
        raise BotError("The ticket page appeared but the booking is not CONFIRMED.")
    return pnr


def _describe(exc, reporter):
    if isinstance(exc, BotError):
        return str(exc)
    step = reporter.last_step.rstrip(".")
    if isinstance(exc, PlaywrightTimeout):
        return f"Timed out. Last step: {step}."
    if isinstance(exc, PlaywrightError):
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else "unknown"
        return f"Browser problem during '{step}': {first_line}"
    return f"Unexpected error during '{step}': {exc}"


def run_job(job_id, *, db_path=None, base_url=None, headless=False, slow_mo=None,
            keep_open_seconds=None, on_captcha=None, captcha_timeout=None):
    """Run one claimed job. Returns 'COMPLETED', 'FAILED' or 'CANCELLED'."""
    base_url = (base_url or config.BASE_URL).rstrip("/")
    assert_local_url(base_url)
    slow_mo = config.BOT_SLOW_MO_MS if slow_mo is None else slow_mo
    keep_open = config.BOT_KEEP_OPEN_SECONDS if keep_open_seconds is None else keep_open_seconds
    captcha_timeout = captcha_timeout or (config.SEAT_HOLD_MINUTES * 60 + 30)

    conn = db.get_connection(db_path)
    reporter = Reporter(conn, job_id)
    state = {"booking_id": None}
    try:
        job = jobs.get_job(conn, job_id)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=headless, slow_mo=slow_mo)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                page.set_default_timeout(STEP_TIMEOUT_MS)
                pnr = _drive(page, conn, reporter, job, base_url, state, on_captcha, captcha_timeout)
                reporter.finish("COMPLETED", f"Booking confirmed. Demo PNR {pnr}.", pnr=pnr)
                if keep_open > 0:  # leave the ticket on screen for a moment
                    try:
                        page.wait_for_timeout(keep_open * 1000)
                    except PlaywrightError:
                        pass  # the person closed the window; that is fine
            finally:
                browser.close()
        return "COMPLETED"

    except JobCancelled:
        log.info("job=%s cancelled by the user", job_id)
        jobs.release_held_booking(conn, state["booking_id"], "Bot job cancelled by user.", cancelled=True)
        return "CANCELLED"

    except KeyboardInterrupt:
        message = "Stopped by the user (Ctrl+C)."
        reporter.finish("FAILED", message)
        jobs.release_held_booking(conn, state["booking_id"], message)
        return "FAILED"

    except Exception as exc:
        message = _describe(exc, reporter)
        if isinstance(exc, (BotError, PlaywrightError)):
            log.error("job=%s failed: %s", job_id, message)
        else:
            log.exception("job=%s failed unexpectedly", job_id)
        reporter.finish("FAILED", message)
        jobs.release_held_booking(conn, state["booking_id"], message)
        return "FAILED"

    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run one scheduled job in the simulator (started by the scheduler)."
    )
    parser.add_argument("--job", type=int, required=True)
    parser.add_argument("--base-url", default=config.BASE_URL)
    parser.add_argument("--db", default=None)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--slow-mo", type=int, default=None)
    parser.add_argument("--keep-open", type=int, default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    try:
        result = run_job(
            args.job, db_path=args.db, base_url=args.base_url, headless=args.headless,
            slow_mo=args.slow_mo, keep_open_seconds=args.keep_open,
        )
    except BotError as exc:
        log.error("%s", exc)
        return 2
    return 0 if result == "COMPLETED" else 1


if __name__ == "__main__":
    sys.exit(main())