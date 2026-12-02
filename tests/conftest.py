"""Shared test setup: a fresh temporary database with demo data for each test."""
from datetime import date

import pytest

from app import db, seed


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "service_test.db"


@pytest.fixture
def conn(db_path):
    connection = db.get_connection(db_path)
    db.init_db(connection)
    seed.seed_all(connection, start_date=date.today(), days=3)
    yield connection
    connection.close()