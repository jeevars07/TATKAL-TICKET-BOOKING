# Smart Tatkal Booking Assistant (practice simulator)

A local railway-booking **simulator** with a scheduled automation bot, built with
Flask, SQLite, HTML/CSS/JavaScript and Playwright.

**Safety scope:** everything runs on your own computer at `http://127.0.0.1:5000`.
Trains, fares and PNRs are fictional demo data. The CAPTCHA and payment are
simulated. The bot refuses to run against anything but `127.0.0.1` / `localhost`,
never reads or solves the CAPTCHA (a person types it), and has no connection to IRCTC.

## Quick start (Windows 11)

1. Install Python and create the virtual environment (see the setup steps).
2. `pip install -r requirements.txt` then `playwright install chromium`
3. Double-click `start.bat`, or run `python run.py` and open http://127.0.0.1:5000

## What it does

- Dashboard: train, stations, date, class (SL/3A/2A/1A), quota (General/Tatkal), passengers
- Saved passengers (add, edit, delete, reuse)
- Live seat availability, booking history, activity log, notifications, countdown
- Booking flow: simulated CAPTCHA -> review -> simulated payment -> demo ticket (`DM########`)
- Automation bot: opens its own browser at the scheduled opening time, fills the form,
  checks seats, books, **stops at the CAPTCHA for you**, then reviews and pays (simulated)
- Logs page (`/logs`) and a data integrity check (`/api/integrity`)

## Reliability features

- Every booking change runs in a SQLite `BEGIN IMMEDIATE` transaction
- Seats are claimed with `UPDATE ... WHERE status = 'AVAILABLE'`, backed by UNIQUE and CHECK rules
- Duplicate attempts are blocked by a unique attempt key and by an "active booking" rule
- Seat holds expire after 10 minutes; missed, crashed and interrupted bot jobs are cleaned up
- Locked database -> clear "system busy" error; API calls time out after 15 s; bot runs are capped at 25 min

## Project layout

| Path | Purpose |
|---|---|
| `run.py` | Starts the web server and the scheduler |
| `init_db.py` | Creates / resets the database and demo data |
| `app\` | Flask app: routes, services, templates, static files, schema |
| `automation\` | `scheduler.py` (timing) and `bot.py` (Playwright) |
| `data\` | SQLite database |
| `logs\` | `app.log` and one `bot_job_N.log` per bot run |
| `tests\` | pytest suite (database, API, flow, bot end-to-end, stress) |

## Commands

| Command | What it does |
|---|---|
| `start.bat` | Set up the database and start everything |
| `run_tests.bat` | Run all tests |
| `reset_demo.bat` | Delete all data and rebuild the demo data |
| `python -m pytest -v` | Run the tests manually |

## Troubleshooting

- **Port 5000 in use:** close the old `run.py` window.
- **Bot job failed:** open `logs\bot_job_N.log` (or the `/logs` page).
- **No Chromium:** `playwright install chromium`
- **Database locked:** keep the project out of OneDrive and close any DB viewer.