"""Flask application factory for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import os
import secrets
from datetime import timedelta
from typing import Any

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

from app.auth import get_current_user
from app.db import close_db, init_db
from app.routes import web_bp

csrf = CSRFProtect()


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    """Create and configure the EventSync Flask application."""
    load_dotenv()

    app = Flask(__name__, instance_relative_config=True)
    default_db = os.path.join(app.instance_path, "eventsync.db")

    secret = os.environ.get("SECRET_KEY")
    if not secret:
        # Ephemeral dev/test secret so no real credential is ever committed to source.
        secret = secrets.token_hex(32)

    is_render = os.environ.get("RENDER", "").lower() == "true"
    cookie_secure = os.environ.get("SESSION_COOKIE_SECURE", "true" if is_render else "false").lower() == "true"

    app.config.from_mapping(
        SECRET_KEY=secret,
        DATABASE_PATH=os.environ.get("DATABASE_PATH", default_db),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=cookie_secure,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        WTF_CSRF_TIME_LIMIT=3600,
    )

    if test_config:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)
    if app.config["DATABASE_PATH"] != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(app.config["DATABASE_PATH"])), exist_ok=True)
    init_db(app.config["DATABASE_PATH"])

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)  # type: ignore[method-assign]
    csrf.init_app(app)
    app.teardown_appcontext(close_db)
    app.register_blueprint(web_bp)

    @app.context_processor
    def inject_globals() -> dict[str, Any]:
        return {
            "app_title": "EventSync - Live Workshop Check-In",
            "lead_organizer": "Arun",
            "current_user": get_current_user(),
        }

    @app.errorhandler(CSRFError)
    def handle_csrf_error(err: CSRFError) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "code": "CSRF_ERROR", "error": err.description}), 400
        return render_template("errors/403.html", user=get_current_user(), required_roles=[], attempted_path=request.path, csrf_reason=err.description), 400

    @app.errorhandler(404)
    def handle_not_found(_err: Any) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "code": "NOT_FOUND", "error": "Requested resource was not found."}), 404
        return render_template("errors/404.html", user=get_current_user()), 404

    @app.errorhandler(500)
    def handle_server_error(_err: Any) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "code": "INTERNAL_ERROR", "error": "An internal error occurred."}), 500
        return render_template("errors/500.html", user=get_current_user()), 500

    return app
