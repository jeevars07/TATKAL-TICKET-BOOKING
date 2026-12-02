"""Central settings for the Smart Tatkal Booking Assistant (simulator)."""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"

DATABASE_PATH = DATA_DIR / "tatkal.db"
LOG_FILE = LOG_DIR / "app.log"

# How many days of seats (starting today) the seed script creates.
SEED_DAYS = 10

# Simulator booking rules (fictional, for testing only)
MAX_PASSENGERS = 6
TATKAL_MAX_PASSENGERS = 4
TATKAL_SURCHARGE_PERCENT = 30
ADVANCE_BOOKING_DAYS = 60
SEAT_HOLD_MINUTES = 10



# Used to sign the browser session cookie (holds the simulated CAPTCHA answer).
# Fine for a local simulator; never reuse a key like this in a real app.
SECRET_KEY = "simulator-only-not-a-real-secret"


# Local server address (the bot refuses to run against anything else)
HOST = "127.0.0.1"
PORT = 5000
BASE_URL = f"http://{HOST}:{PORT}"

# Automation bot
BOT_PRELAUNCH_SECONDS = 20       # open the browser this long before the opening time
BOT_MISSED_GRACE_SECONDS = 120   # a job this late (server was off) is marked as missed
BOT_SLOW_MO_MS = 300             # small pause between bot actions so you can watch
BOT_KEEP_OPEN_SECONDS = 20       # keep the ticket page open this long after success


# A bot process running longer than this is killed and its job marked failed.
BOT_MAX_RUN_SECONDS = 25 * 60