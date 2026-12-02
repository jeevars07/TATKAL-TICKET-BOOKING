"""Background thread that starts the bot when a job's opening time is near."""
import logging
import os
import subprocess
import sys
import threading

from app import config, db
from app.services import jobs

log = logging.getLogger("tatkal.scheduler")


class Scheduler(threading.Thread):
    """Checks the database every second and runs due jobs, one at a time."""

    def __init__(self, db_path=None, base_url=None, poll_seconds=1.0, runner=None):
        super().__init__(name="tatkal-scheduler", daemon=True)
        self.db_path = str(db_path or config.DATABASE_PATH)
        self.base_url = base_url or config.BASE_URL
        self.poll_seconds = poll_seconds
        self.runner = runner or self._spawn_bot  # runner(job) -> exit code
        self._stop_event = threading.Event()
        self._proc = None

    # ---- thread entry point ----
    def run(self):
        log.info("Scheduler started.")
        conn = db.get_connection(self.db_path)
        try:
            interrupted = jobs.fail_interrupted_jobs(conn)
            if interrupted:
                log.warning("Marked %s interrupted job(s) as failed.", interrupted)
            while not self._stop_event.is_set():
                try:
                    self.run_once(conn)
                except Exception:
                    log.exception("Scheduler error (will keep running).")
                self._stop_event.wait(self.poll_seconds)
        finally:
            conn.close()
            log.info("Scheduler stopped.")

    def stop(self):
        self._stop_event.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()

    # ---- one scheduler tick (also used by the tests) ----
    def run_once(self, conn, now=None):
        """Run one due job if there is one. Returns True if a job was processed."""
        jobs.expire_missed_jobs(conn, now=now)
        job = jobs.claim_due_job(conn, now=now)
        if job is None:
            return False

        log.info("job=%s claimed (train %s, %s)", job["id"], job["train_number"], job["journey_date"])
        try:
            code = self.runner(job)
        except Exception:
            log.exception("job=%s runner crashed", job["id"])
            code = -1

        # If the bot ended without finishing the job, fail it and free the seats.
        current = jobs.get_job(conn, job["id"])
        if current["status"] in jobs.ACTIVE_JOB_STATUSES:
            jobs.update_job(
                conn, job["id"], "FAILED",
                f"The bot stopped unexpectedly (exit code {code}). "
                f"See logs\\bot_job_{job['id']}.log.",
            )
            jobs.release_held_booking(conn, current["booking_id"], "The bot stopped unexpectedly.")
        log.info("job=%s finished with status %s", job["id"], jobs.get_job(conn, job["id"])["status"])
        return True

    # ---- the real runner: start the bot as a separate process ----
    def _spawn_bot(self, job):
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = config.LOG_DIR / f"bot_job_{job['id']}.log"
        command = [
            sys.executable, "-m", "automation.bot",
            "--job", str(job["id"]),
            "--base-url", self.base_url,
            "--db", self.db_path,
        ]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        with open(log_path, "w", encoding="utf-8") as log_file:
            self._proc = subprocess.Popen(
                command, cwd=str(config.BASE_DIR), env=env,
                stdout=log_file, stderr=subprocess.STDOUT,
            )
            try:
                return self._proc.wait(timeout=config.BOT_MAX_RUN_SECONDS)
            except subprocess.TimeoutExpired:
                log.error("job=%s bot ran longer than %s s and was killed",
                          job["id"], config.BOT_MAX_RUN_SECONDS)
                self._proc.kill()
                self._proc.wait()
                return -9
            finally:
                self._proc = None