# EventSync - Live Workshop Check-In

**SRS 03 · Cybernaut Mini Project**  
**Mandatory Project Title:** `EventSync - Live Workshop Check-In`  
**Lead Event Organizer (Top Position):** **Arun** (`arun`)  
**Framework:** Flask 3.1 + SQLite (WAL mode) + Server-Sent Events (SSE)

---

## 1. Why Flask + SQLite WAL + SSE?

- **Flask**: Lightweight explicit routing, zero hidden ORM magic, clean decorator-based server-side RBAC (`@login_required`, `@roles_required`), `Flask-WTF` CSRF protection, and built-in WSGI `threaded=True` support for concurrent check-ins and SSE streams.
- **SQLite WAL + `BEGIN IMMEDIATE`**: Serializes concurrent write transactions across multiple kiosks with `UNIQUE(session_id, participant_code_id)`, `UNIQUE(session_id, student_ref)`, and `UNIQUE(idempotency_key)` constraints—guaranteeing **0 double-counted check-ins**.
- **Server-Sent Events (SSE) + Polling Fallback**: Pushes committed updates from `/api/stream` to all connected browsers in real time, displays the exact `LAST UPDATE` UTC timestamp, and switches to a visible **DISCONNECTED / STALE** warning banner if the stream drops.

---

## 2. Clean-Environment Setup & Run

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
python -m pip install -r requirements.txt

# 3. Copy environment template (optional; dev ephemeral SECRET_KEY is generated if unset)
Copy-Item .env.example .env

# 4. Seed synthetic workshop data (idempotent)
python seed.py

# 5. Start the threaded Flask server
python run.py
```

Open `http://127.0.0.1:5000` in two separate browsers (e.g., Chrome + Edge/Incognito) to demonstrate live multi-browser freshness.

---

## 3. Seeded Synthetic Accounts

> Default local demo password: `SyncDemo@2026` (override via `EVENTSYNC_DEMO_PASSWORD` before running `seed.py`).

| Role | Username | Display Name | Capabilities |
| :--- | :--- | :--- | :--- |
| **Organizer (Top Chair)** | `arun` | **Arun · Lead Event Organizer** | Full command: create/update sessions, change capacity/TTL, revoke codes, check-in, export CSV, audit ledger |
| **Volunteer Checker** | `kiosk_a` | Priya V. · Gate Kiosk-A | Operate check-in kiosk, issue passes, view live counts & audit |
| **Volunteer Checker** | `kiosk_b` | Karthik R. · Gate Kiosk-B | Operate second check-in kiosk concurrently |
| **Participant** | `maya_p` | Maya S. (`STU-26-101`) | Issue short-lived check-in pass, view live capacity (blocked from kiosk/organizer routes) |

---

## 4. Database Entities (SRS Section 4)

1. `users` — Role-scoped operators (`organizer`, `volunteer`, `participant`) with PBKDF2/scrypt password hashes.
2. `events` — Chaired by **Arun** (`EVT-2026-01`).
3. `workshop_sessions` — Sessions (`SES-001`, `SES-002`, `SES-003`) with configurable `token_ttl_seconds` and lifecycle (`scheduled`, `live`, `closed`).
4. `capacities` — 1:1 seat limits reconciled with unique `checkins`.
5. `participant_codes` — Short-lived `SYNC-XXXX-XX` passes with `issued_at`, `expires_at`, `revoked_at`, and synthetic `student_ref` (no PII).
6. `checkins` — Immutable attendance records with `kiosk_id`, `idempotency_key`, and composite `UNIQUE` constraints.
7. `audit_entries` — Every accepted, rejected, conflicted, or denied (`403`) action with `actor`, `old_state`, `new_state`, `result`, and UTC timestamp.

---

## 5. Automated Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

Covers:
- Authentication & server-side RBAC (`401`/`403` + `UNAUTHORIZED_ACCESS` audit trail)
- CSRF token enforcement on state-changing requests
- Short-lived token issuance & automatic superseding of prior active tokens
- Seeded **20s-expired code** (`SYNC-EXP20-D4` -> `410 TOKEN_EXPIRED`), revoked code (`403`), invalid session (`404`), session mismatch (`422`), non-live session (`409`), and full capacity (`409`)
- Idempotent retry (`200 idempotent_replay: true`) & second-browser duplicate scan rejection (`409`)
- True multi-threaded dual-kiosk concurrency race (strictly 1 check-in recorded, 0 double-counts)
- Server-side filters & sanitized CSV export

---

## 6. Hosting on Render (`render.yaml` + Gunicorn)

EventSync is configured for one-click **Render** deployment via [render.yaml](render.yaml) and [wsgi.py](wsgi.py):

- **Option A — Render Blueprint (Recommended)**:
  1. Push this repository to GitHub/GitLab.
  2. In Render Dashboard, click **New + -> Blueprint** and select your repo. Render automatically reads `render.yaml`, generates `SECRET_KEY`, seeds the 41 demo check-in slots, and starts Gunicorn with threaded SSE support (`--workers 1 --worker-class gthread --threads 16 --timeout 0`).
- **Option B — Manual Render Web Service**:
  - **Runtime**: Python 3 (`3.12.10` via `.python-version`)
  - **Build Command**: `pip install --upgrade pip && pip install -r requirements.txt && python seed.py`
  - **Start Command**: `gunicorn wsgi:app --workers 1 --worker-class gthread --threads 16 --timeout 0 --bind 0.0.0.0:$PORT`
  - **Health Check Path**: `/healthz`
  - **Environment Variables**: `FLASK_ENV=production`, `SECRET_KEY=<random-hex>`, `SESSION_COOKIE_SECURE=true`

> **Note on Render Free Tier vs. Persistent Disk**: On the free plan, Render uses an ephemeral filesystem (re-seeded cleanly on startup by `wsgi.py`). If you upgrade to a paid Render plan and attach a Persistent Disk at `/var/data`, set `DATABASE_PATH=/var/data/eventsync.db` in Render environment variables so live check-ins persist across redeploys.

---

## 7. Mentor Checkpoint Demo Script (CP-4 & CP-5)

1. **Two-Browser Freshness (CP-4)**: Sign in as **Arun** (`arun`) in Browser A and **Kiosk-B** (`kiosk_b`) in Browser B. Issue a pass in Browser A and check in `SYNC-R102-B2` in Browser B—both browsers update live via SSE with new `LAST UPDATE` timestamps.
2. **Disconnected / Stale State (CP-4)**: Click `Simulate Disconnect` in the top telemetry bar (or stop the server) to display the vermilion `DISCONNECTED / STALE` banner with exact time elapsed since last sync.
3. **Hidden Challenge (CP-5)**:
   - Submit `SYNC-EXP20-D4` (expired 20 seconds ago) -> rejected with `410 TOKEN_EXPIRED` (`expired_seconds_ago >= 20`).
   - Submit the same checked-in token from Browser B -> blocked with `409 ALREADY_CHECKED_IN`.
   - Click `Retry Key` in the same kiosk -> safe `200 IDEMPOTENT REPLAY` with zero double-counting.
