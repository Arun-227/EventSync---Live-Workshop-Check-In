"""Application runner for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import os

from app import create_app
from seed import seed_database

app = create_app()

if __name__ == "__main__":
    seed_database(app.config["DATABASE_PATH"])
    port = int(os.environ.get("APP_PORT", 5000))
    debug = os.environ.get("FLASK_ENV", "development") == "development"
    app.run(host="127.0.0.1", port=port, debug=debug, threaded=True)
