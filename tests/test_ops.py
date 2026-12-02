"""Phase 7 tests: log viewer and integrity endpoints."""
from datetime import date

import pytest

from app import config, create_app, db, seed
from app.errors import ValidationError
from app.services import logs as log_service


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    folder = tmp_path / "logs"
    folder.mkdir()
    monkeypatch.setattr(config, "LOG_DIR", folder)
    return folder


@pytest.fixture
def client(tmp_path, log_dir):
    app = create_app({
        "TESTING": True,
        "DATABASE_PATH": str(tmp_path / "ops_test.db"),
        "AUTO_SEED": False,
    })
    connection = db.get_connection(app.config["DATABASE_PATH"])
    seed.seed_all(connection, start_date=date.today(), days=3)
    connection.close()
    return app.test_client()


def test_tail_returns_the_last_lines(log_dir):
    (log_dir / "app.log").write_text(
        "\n".join(f"line {i}" for i in range(1, 6)) + "\n", encoding="utf-8"
    )
    assert log_service.tail("app.log", 2) == ["line 4", "line 5"]
    assert len(log_service.tail("app.log", 100)) == 5


@pytest.mark.parametrize("name", ["../app.log", "passwd.txt", "app.log.bak"])
def test_unsafe_log_names_are_rejected(log_dir, name):
    with pytest.raises(ValidationError):
        log_service.tail(name)


def test_logs_api_lists_and_tails(client, log_dir):
    (log_dir / "app.log").write_text("a\nb\nc\n", encoding="utf-8")
    (log_dir / "bot_job_1.log").write_text("bot line\n", encoding="utf-8")
    (log_dir / "notes.txt").write_text("not a log", encoding="utf-8")

    files = client.get("/api/logs").get_json()["files"]
    assert {f["name"] for f in files} == {"app.log", "bot_job_1.log"}

    body = client.get("/api/logs/app.log?lines=2").get_json()
    assert body["lines"] == ["b", "c"]


def test_log_api_errors(client):
    assert client.get("/api/logs/bot_job_99.log").status_code == 404
    assert client.get("/api/logs/passwd.txt").status_code == 400
    assert client.get("/api/logs/app.log?lines=abc").status_code == 400


def test_logs_page_loads(client):
    response = client.get("/logs")
    assert response.status_code == 200
    assert b'id="logView"' in response.data
    response.close()


def test_integrity_api_on_a_fresh_database(client):
    body = client.get("/api/integrity").get_json()
    assert body["ok"] is True
    assert body["healthy"] is True
    assert body["problems"] == []
    assert body["counts"]["seats_booked"] == 0