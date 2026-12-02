"""Flask application factory."""
import logging

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from app import config, db, seed
from app.errors import BookingError
from app.logging_setup import setup_logging


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        DATABASE_PATH=str(config.DATABASE_PATH),
        AUTO_SEED=True,
        SECRET_KEY=config.SECRET_KEY,
    )
    if test_config:
        app.config.update(test_config)

    if not app.config.get("TESTING"):
        setup_logging()

    # Make sure the tables exist (and demo data is topped up) on startup.
    conn = db.get_connection(app.config["DATABASE_PATH"])
    try:
        db.init_db(conn)
        if app.config["AUTO_SEED"]:
            seed.seed_all(conn)
    finally:
        conn.close()

    app.teardown_appcontext(db.close_db)

    from app.routes.api import api_bp
    from app.routes.pages import pages_bp

    app.register_blueprint(api_bp)
    app.register_blueprint(pages_bp)
    register_error_handlers(app)
    return app


def register_error_handlers(app):
    log = logging.getLogger("tatkal.web")

    def wants_json():
        return request.path.startswith("/api/")

    def page_error(code, message, status):
        return render_template("error.html", code=code, message=message, status=status), status

    @app.errorhandler(BookingError)
    def handle_booking_error(exc):
        log.warning("%s: %s", exc.code, exc.message)
        if not wants_json():
            return page_error(exc.code, exc.message, exc.status_code)
        body = {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        if exc.booking_id is not None:
            body["booking_id"] = exc.booking_id
        return jsonify(body), exc.status_code

    @app.errorhandler(HTTPException)
    def handle_http_error(exc):
        code = exc.name.upper().replace(" ", "_")
        if not wants_json():
            return page_error(code, exc.description, exc.code)
        return jsonify({"ok": False, "error": {"code": code, "message": exc.description}}), exc.code

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc):
        log.exception("Unexpected error")
        message = "Something went wrong on the server."
        if not wants_json():
            return page_error("SERVER_ERROR", message, 500)
        return jsonify({"ok": False, "error": {"code": "SERVER_ERROR", "message": message}}), 500