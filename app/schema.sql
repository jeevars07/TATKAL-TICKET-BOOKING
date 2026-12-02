PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------
-- Stations
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stations (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    code  TEXT NOT NULL UNIQUE,
    name  TEXT NOT NULL,
    city  TEXT NOT NULL,
    state TEXT NOT NULL
);

-- ---------------------------------------------------------------
-- Trains
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trains (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    train_number           TEXT NOT NULL UNIQUE,
    train_name             TEXT NOT NULL,
    source_station_id      INTEGER NOT NULL REFERENCES stations(id),
    destination_station_id INTEGER NOT NULL REFERENCES stations(id),
    departure_time         TEXT NOT NULL,              -- 'HH:MM'
    arrival_time           TEXT NOT NULL,              -- 'HH:MM'
    arrival_day_offset     INTEGER NOT NULL DEFAULT 0, -- 0 = same day, 1 = next day...
    distance_km            INTEGER NOT NULL CHECK (distance_km > 0),
    CHECK (source_station_id <> destination_station_id)
);

-- Fare per class for each train
CREATE TABLE IF NOT EXISTS train_classes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    train_id   INTEGER NOT NULL REFERENCES trains(id) ON DELETE CASCADE,
    class_code TEXT NOT NULL CHECK (class_code IN ('SL', '3A', '2A', '1A')),
    base_fare  INTEGER NOT NULL CHECK (base_fare > 0),
    UNIQUE (train_id, class_code)
);

-- ---------------------------------------------------------------
-- Passengers (saved locally for reuse)
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS passengers (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL CHECK (length(trim(name)) > 0),
    age              INTEGER NOT NULL CHECK (age BETWEEN 1 AND 120),
    gender           TEXT NOT NULL CHECK (gender IN ('M', 'F', 'O')),
    berth_preference TEXT NOT NULL DEFAULT 'NO_PREF'
                     CHECK (berth_preference IN ('NO_PREF', 'LB', 'MB', 'UB', 'SL', 'SU')),
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------
-- Bookings
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bookings (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    pnr                    TEXT UNIQUE,                 -- NULL until confirmed
    attempt_key            TEXT NOT NULL UNIQUE,        -- blocks duplicate attempts
    train_id               INTEGER NOT NULL REFERENCES trains(id),
    journey_date           TEXT NOT NULL,               -- 'YYYY-MM-DD'
    class_code             TEXT NOT NULL CHECK (class_code IN ('SL', '3A', '2A', '1A')),
    quota                  TEXT NOT NULL CHECK (quota IN ('GENERAL', 'TATKAL')),
    source_station_id      INTEGER NOT NULL REFERENCES stations(id),
    destination_station_id INTEGER NOT NULL REFERENCES stations(id),
    passenger_count        INTEGER NOT NULL CHECK (passenger_count BETWEEN 1 AND 6),
    total_fare             INTEGER NOT NULL DEFAULT 0,
    status                 TEXT NOT NULL DEFAULT 'PENDING'
                           CHECK (status IN ('PENDING', 'CAPTCHA_PENDING', 'PAYMENT_PENDING',
                                             'CONFIRMED', 'FAILED', 'CANCELLED')),
    failure_reason         TEXT,
    created_at             TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at             TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------
-- Seats (one row per physical seat, per train, per journey date)
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS seats (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    train_id     INTEGER NOT NULL REFERENCES trains(id) ON DELETE CASCADE,
    journey_date TEXT NOT NULL,
    class_code   TEXT NOT NULL CHECK (class_code IN ('SL', '3A', '2A', '1A')),
    quota        TEXT NOT NULL CHECK (quota IN ('GENERAL', 'TATKAL')),
    coach        TEXT NOT NULL,
    seat_number  INTEGER NOT NULL,
    berth_type   TEXT NOT NULL CHECK (berth_type IN ('LB', 'MB', 'UB', 'SL', 'SU')),
    status       TEXT NOT NULL DEFAULT 'AVAILABLE' CHECK (status IN ('AVAILABLE', 'BOOKED')),
    booking_id   INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
    UNIQUE (train_id, journey_date, class_code, coach, seat_number),
    CHECK (
        (status = 'AVAILABLE' AND booking_id IS NULL) OR
        (status = 'BOOKED'    AND booking_id IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_seats_lookup
    ON seats (train_id, journey_date, class_code, quota, status);

-- ---------------------------------------------------------------
-- Passengers inside one booking (a snapshot, plus the seat given)
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS booking_passengers (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id       INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    passenger_id     INTEGER REFERENCES passengers(id) ON DELETE SET NULL,
    name             TEXT NOT NULL,
    age              INTEGER NOT NULL,
    gender           TEXT NOT NULL,
    berth_preference TEXT NOT NULL DEFAULT 'NO_PREF',
    seat_id          INTEGER UNIQUE REFERENCES seats(id)   -- UNIQUE = one seat, one passenger
);

-- ---------------------------------------------------------------
-- Booking history (an audit log of everything that happens)
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS booking_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,      -- e.g. ATTEMPT_STARTED, SEATS_LOCKED, CONFIRMED, FAILED
    status     TEXT,
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_history_booking ON booking_history (booking_id);



-- ---------------------------------------------------------------
-- Scheduled bot attempts (jobs)
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS scheduled_jobs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    train_number     TEXT NOT NULL,
    journey_date     TEXT NOT NULL,
    class_code       TEXT NOT NULL CHECK (class_code IN ('SL', '3A', '2A', '1A')),
    quota            TEXT NOT NULL CHECK (quota IN ('GENERAL', 'TATKAL')),
    source_code      TEXT NOT NULL,
    destination_code TEXT NOT NULL,
    passenger_ids    TEXT NOT NULL,                -- JSON list, e.g. [1,2]
    run_at           TEXT NOT NULL,                -- UTC 'YYYY-MM-DD HH:MM:SS'
    status           TEXT NOT NULL DEFAULT 'SCHEDULED'
                     CHECK (status IN ('SCHEDULED', 'RUNNING', 'WAITING_CAPTCHA',
                                       'COMPLETED', 'FAILED', 'CANCELLED')),
    booking_id       INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
    pnr              TEXT,
    message          TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_jobs_due ON scheduled_jobs (status, run_at);