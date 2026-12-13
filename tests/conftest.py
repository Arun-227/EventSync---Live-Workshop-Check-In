"""Pytest fixtures for EventSync - Live Workshop Check-In."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import create_app
from seed import seed_database


@pytest.fixture()
def db_file(tmp_path: Path) -> str:
    """Return an isolated temporary SQLite database path seeded with synthetic data."""
    path = str(tmp_path / "test_eventsync.db")
    seed_database(path)
    return path


@pytest.fixture()
def app(db_file: str) -> Any:
    """Flask app configured with isolated test DB and CSRF disabled for API unit convenience."""
    application = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_file,
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "test-secret-key-not-used-in-prod",
        }
    )
    return application


@pytest.fixture()
def csrf_app(db_file: str) -> Any:
    """Flask app with CSRF protection enabled to verify CSRF enforcement."""
    return create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_file,
            "WTF_CSRF_ENABLED": True,
            "SECRET_KEY": "test-csrf-secret-key",
        }
    )


def login_as(client: Any, username: str, password: str = "SyncDemo@2026") -> Any:
    """Helper to sign a Flask test client in as a specific role account."""
    return client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
