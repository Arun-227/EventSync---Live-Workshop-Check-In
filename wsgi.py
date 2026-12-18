"""WSGI production entrypoint for Render / Gunicorn."""

from __future__ import annotations

from app import create_app
from seed import seed_database

app = create_app()
seed_database(app.config["DATABASE_PATH"])
