# Final Project Report — EventSync - Live Workshop Check-In

**SRS Reference:** Cybernaut · Software Requirements Specification / Brief 03 of 13 (`SRS version 2.0`)  
**Mandatory Project Title:** `EventSync - Live Workshop Check-In`  
**Lead Student / Top Organizer Position:** **Arun** (`USR-ORG-01` · `arun`)  
**Framework:** Flask 3.1 (Python 3.12) + SQLite (WAL mode) + Server-Sent Events (SSE)

---

## 01 · Project Registration & Framework Decision

| Field | Detail |
| :--- | :--- |
| **Project Title** | EventSync - Live Workshop Check-In |
| **Lead Student / Organizer** | Arun (Top Chair / Lead Event Organizer) |
| **Batch / Department** | 2026 / Computer Science & Engineering |
| **Framework Decision** | **Flask 3.1** with explicit WSGI `threaded=True`, SQLite WAL + `BEGIN IMMEDIATE` serialization, `Flask-WTF` CSRF protection, and SSE (`/api/stream`). |
| **Why Flask?** | Flask avoids ORM abstraction overhead when enforcing strict SQLite `BEGIN IMMEDIATE` transaction boundaries, keeps RBAC decorators (`@login_required`, `@roles_required`) explicit per route, and cleanly streams Server-Sent Events (`text/event-stream`) alongside standard REST/HTML views. |

---

## 02 · Problem Description, Personas & Scope

At student technical workshops, organizers need fast, accurate seat counts and tamper-resistant check-ins without collecting sensitive personal data.

### Intended Users (Personas)
1. **Event Organizer — Arun (Top Position)**: Chairs the event (`EVT-2026-01`), creates and opens/closes sessions, tunes capacity and token TTL, revokes passes, inspects the audit ledger, and exports anonymized attendance CSVs.
2. **Volunteer Checker (`kiosk_a`, `kiosk_b`)**: Operates gate check-in terminals, validates short-lived participant tokens, handles rejected/expired scans, and views live seat counts.
3. **Participant (`maya_p`, `rohan_p`)**: Registers for workshop sessions using synthetic student references (`STU-26-XXX`), receives short-lived `SYNC-XXXX-XX` passes, and monitors live capacity.

### Measurable Objectives & Scope
- **0 double-counted check-ins**: Enforced by SQLite `UNIQUE` constraints and `BEGIN IMMEDIATE` transactions.
- **Two-browser real-time freshness**: Committed mutations immediately push SSE `state_changed` frames to all open browsers with a visible `LAST UPDATE` UTC timestamp and `DISCONNECTED / STALE` recovery banner.
- **Exclusions**: Payment gateways, external private OAuth accounts, Aadhaar, health, financial, or personal address fields are strictly excluded.

---

## 03 · SRS Requirements & Role-Permission Matrix

### Functional Coverage (FR-01 to FR-08)
- **FR-01**: Role-based login (`/login`) and validated create/read/update workflows (`/api/register`, `/api/checkin`, `/api/sessions`, `/api/codes/<id>/revoke`).
- **FR-02**: Normalized persistent SQLite database (`app/schema.sql`) with predictable IDs (`USR-`, `EVT-`, `SES-`, `PCD-`, `CHK-`) and UTC ISO-8601 timestamps.
- **FR-03**: Multi-user actions on shared sessions; unauthorized requests return HTTP `401`/`403` and log `UNAUTHORIZED_ACCESS` audit entries.
- **FR-04**: Real-time updates via SSE (`/api/stream`) with `/api/live-summary` fallback and `Simulate Disconnect` / staleness detector.
- **FR-05**: Client `idempotency_key` handling + SQLite `BEGIN IMMEDIATE` + composite `UNIQUE` constraints protect against duplicate/concurrent scans.
- **FR-06**: Server-side filters (`session_id`, `status`, `q`, `audit_result`) plus explicit empty, 403 denied, and disconnected/stale UI states.
- **FR-07**: Immutable `audit_entries` recording `actor_id`, `actor_name`, `actor_role`, `action`, `old_state`, `new_state`, `result`, and `created_at`.
- **FR-08**: Automated `pytest` suite (`tests/test_eventsync.py`), idempotent `seed.py`, `.env.example`, and clean setup instructions.

### Role-Permission Matrix

| Capability / Endpoint | Organizer (**Arun**) | Volunteer Checker | Participant |
| :--- | :---: | :---: | :---: |
| View Live Desk & Audit Ledger (`/`, `/audit`, `/api/live-summary`) | Allow | Allow | Allow |
| Subscribe to Live SSE Stream (`/api/stream`) | Allow | Allow | Allow |
| Issue Short-Lived Workshop Pass (`POST /api/register`) | Allow | Allow | Allow |
| Validate & Record Check-In (`POST /api/checkin`) | Allow | Allow | **403 Denied** |
| Create / Update Sessions, Capacity, TTL (`POST/PATCH /api/sessions`) | Allow | **403 Denied** | **403 Denied** |
| Revoke Active Pass (`POST /api/codes/<id>/revoke`) | Allow | **403 Denied** | **403 Denied** |
| Export Sanitized Attendance CSV (`GET /api/export/checkins.csv`) | Allow | **403 Denied** | **403 Denied** |

---

## 04 · System Design

### Architecture Diagram
```mermaid
flowchart LR
    B1["Browser A (Arun · Organizer)"] -->|HTTPS / Fetch + X-CSRFToken| Flask["Flask 3.1 Threaded App"]
    B2["Browser B (Kiosk-B · Volunteer)"] -->|HTTPS / Fetch + X-CSRFToken| Flask
    B3["Browser C (Maya · Participant)"] -->|EventSource GET /api/stream| SSE["LiveEventBroadcaster (SSE)"]
    Flask -->|BEGIN IMMEDIATE + WAL| DB["SQLite (instance/eventsync.db)"]
    Flask -->|Publish state_changed| SSE
    SSE -->|Push SSE frames| B1
    SSE -->|Push SSE frames| B2
```

### Entity-Relationship Model
```mermaid
erDiagram
    USERS ||--o{ EVENTS : organizes
    EVENTS ||--o{ WORKSHOP_SESSIONS : contains
    WORKSHOP_SESSIONS ||--|| CAPACITIES : tracks
    WORKSHOP_SESSIONS ||--o{ PARTICIPANT_CODES : issues
    USERS ||--o{ PARTICIPANT_CODES : owns
    WORKSHOP_SESSIONS ||--o{ CHECKINS : records
    PARTICIPANT_CODES ||--o| CHECKINS : redeems
    USERS ||--o{ CHECKINS : verifies
    USERS ||--o{ AUDIT_ENTRIES : triggers
```

### Check-In & Token State Transitions
```mermaid
stateDiagram-v2
    [*] --> active : Register (TTL = 120s)
    active --> checked_in : Valid Kiosk Scan (Capacity < Max)
    active --> revoked : Organizer Revokes OR Re-issued
    active --> expired : Current UTC > expires_at
    checked_in --> checked_in : Same idempotency_key -> 200 Replay
    checked_in --> checked_in : Different key -> 409 Conflict
```

---

## 05 · Implementation & Security Controls

- **Password Security**: Hashed via `werkzeug.security.generate_password_hash` and verified with `check_password_hash`; no secrets committed (`.env.example` only).
- **CSRF & Session Hardening**: `Flask-WTF` `CSRFProtect` validates all HTML form POSTs and `X-CSRFToken` JSON API mutations; cookies use `HttpOnly=True` and `SameSite=Lax`.
- **CSV Formula Injection Defense**: Exported attendance CSVs prefix leading `=`, `+`, `-`, `@`, `\t`, `\r` cells with `'` and omit all sensitive PII.
- **Safe Error Pages**: Custom `403.html`, `404.html`, and `500.html` templates prevent stack-trace or secret leakage.

---

## 06 · Evidence & Viva Quick Answers

### Key Viva Answers (SRS Section 12)
1. **Why Flask?** Explicit transaction control with SQLite `BEGIN IMMEDIATE`, clean decorator RBAC, minimal overhead, and native SSE streaming without heavy framework lock-in.
2. **What happens on simultaneous update?** Two kiosks hitting `POST /api/checkin` at the same instant are serialized by SQLite `BEGIN IMMEDIATE` (`busy_timeout=5000`) plus `UNIQUE(session_id, participant_code_id)` and `UNIQUE(session_id, student_ref)`. The first commits (`200 OK`), and the second sees `status='checked_in'` or hits capacity/constraint and returns `409 Conflict`—producing 0 double-counts.
3. **Who can change the record?** Only authenticated roles authorized by `@roles_required(...)` on the server: Participants can only issue passes; Volunteers can check in participants; only Lead Organizer **Arun** can create/update sessions, change capacity/TTL, revoke passes, or export CSVs.
4. **What if the client disconnects?** The browser detects `EventSource` errors or >18s without a server heartbeat/update, displays the vermilion **DISCONNECTED / STALE STATE DETECTED** banner with seconds elapsed since the last verified sync, and allows immediate reconnection via `/api/live-summary` + `/api/stream`.

---

## 07 · Testing Summary

Automated verification is implemented in `tests/test_eventsync.py` and executed with `.\.venv\Scripts\python.exe -m pytest -v`:
- Auth enforcement & Arun's top organizer position
- Server-side RBAC (`403 Forbidden`) + `UNAUTHORIZED_ACCESS` audit trail
- CSRF protection rejection (`400 CSRF_ERROR`)
- Short-lived token issuance & superseding of prior active codes
- Expired-20s-ago (`410 TOKEN_EXPIRED`), revoked (`403`), invalid session (`404`), session mismatch (`422`), and non-live session (`409`) checks
- Idempotent retry (`200 idempotent_replay: true`) & second-browser duplicate scan rejection (`409`)
- Multi-threaded concurrent dual-kiosk race & 1-seat capacity cap
- Server-side search/filter, CSV export, SSE `/api/stream` frame, and safe `404` page

---

## 08 · Originality & AI Disclosure

- Built specifically for **EventSync - Live Workshop Check-In (SRS 03)** under **Arun** as Lead Event Organizer, using synthetic student references (`STU-26-XXX`) and an original Architectural Swiss Ticket-Desk UI/UX.
- All code, schema, tests, and documentation are inspectable, modifiable, and reproducible from a clean environment.
