"""SQLite helpers: connections, schema creation and safe transactions."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app import config

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

TABLES = [
    "stations",
    "trains",
    "train_classes",
    "passengers",
    "seats",
    "bookings",
    "booking_passengers",
    "booking_history",
    "scheduled_jobs",
]


def get_connection(db_path=None):
    """Open a SQLite connection with safe settings.

    isolation_level=None means Python will NOT start transactions behind our back;
    we control them explicitly using transaction() below.
    """
    path = Path(db_path) if db_path else config.DATABASE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")    # enforce relationships
    conn.execute("PRAGMA journal_mode = WAL")   # readers don't block the writer
    conn.execute("PRAGMA busy_timeout = 10000") # wait up to 10 s if the DB is locked
    return conn


@contextmanager
def transaction(conn):
    """All-or-nothing block of database work.

    BEGIN IMMEDIATE takes the write lock straight away, so two booking attempts
    can never read the same 'free' seat at the same time. If anything inside the
    block raises an error, every change is rolled back.

    Usage:
        with transaction(conn):
            conn.execute(...)
            conn.execute(...)

    Do not nest transaction() blocks.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init_db(conn):
    """Create all tables if they do not exist yet."""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema)


def table_counts(conn):
    """Return {table_name: row_count} for every table."""
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in TABLES
    }



def get_db():
    """Return this request's database connection (opened on first use)."""
    from flask import current_app, g

    if "db" not in g:
        g.db = get_connection(current_app.config["DATABASE_PATH"])
    return g.db


def close_db(exception=None):
    """Close the request's connection when the request ends."""
    from flask import g

    conn = g.pop("db", None)
    if conn is not None:
        conn.close()