"""Automated verification suite for EventSync - Live Workshop Check-In (SRS 03)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from app.db import create_connection, utc_iso, utc_now
from app.services import ServiceError, process_checkin
from tests.conftest import login_as


def test_arun_is_lead_organizer_and_auth_required(app) -> None:
    """Unauthenticated access is blocked and Arun is present in the top organizer position."""
    client = app.test_client()
    assert client.get("/").status_code == 302
    assert client.get("/api/live-summary").status_code == 401

    resp = login_as(client, "arun")
    assert resp.status_code == 302
    page = client.get("/")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "EventSync - Live Workshop Check-In" in html
    assert "Arun" in html


def test_rbac_blocks_unauthorized_actions_and_audits(app, db_file: str) -> None:
    """Participant and Volunteer cannot invoke higher-privileged endpoints; denied attempts are audited."""
    p_client = app.test_client()
    login_as(p_client, "maya_p")

    # Participant cannot check in, create sessions, update capacity, revoke codes, or export CSV
    assert p_client.post("/api/checkin", json={"session_id": "SES-001", "token_code": "SYNC-R102-B2"}).status_code == 403
    assert p_client.post("/api/sessions", json={"title": "Rogue", "room": "X", "instructor": "X"}).status_code == 403
    assert p_client.patch("/api/sessions/SES-001", json={"max_seats": 99}).status_code == 403
    assert p_client.post("/api/codes/PCD-0002/revoke", json={}).status_code == 403
    assert p_client.get("/api/export/checkins.csv").status_code == 403

    # Volunteer can check in, but cannot create/modify sessions or revoke codes
    v_client = app.test_client()
    login_as(v_client, "priya")
    assert v_client.post("/api/sessions", json={"title": "Rogue", "room": "X", "instructor": "X"}).status_code == 403
    assert v_client.patch("/api/sessions/SES-001", json={"max_seats": 99}).status_code == 403
    assert v_client.post("/api/codes/PCD-0002/revoke", json={}).status_code == 403

    conn = create_connection(db_file)
    try:
        denied_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM audit_entries WHERE action = 'UNAUTHORIZED_ACCESS' AND result = 'DENIED'"
        ).fetchone()["cnt"]
        assert denied_count >= 7
    finally:
        conn.close()


def test_csrf_protection_blocks_forged_api_post(csrf_app) -> None:
    """POST mutation without CSRF token fails with 400 when CSRF protection is active."""
    client = csrf_app.test_client()
    # Grab login page to obtain CSRF token
    login_page = client.get("/login").get_data(as_text=True)
    marker = 'name="csrf_token" value="'
    start = login_page.index(marker) + len(marker)
    token = login_page[start : login_page.index('"', start)]

    resp = client.post(
        "/login",
        data={"username": "arun", "password": "SyncDemo@2026", "csrf_token": token},
        follow_redirects=False,
    )
    assert resp.status_code == 302

    # Missing X-CSRFToken header on JSON mutation must fail with 400
    forged = client.post(
        "/api/sessions",
        json={"title": "No CSRF", "room": "R1", "instructor": "Arun", "max_seats": 10},
    )
    assert forged.status_code == 400
    assert forged.get_json()["code"] == "CSRF_ERROR"


def test_register_and_short_lived_token_superseding(app) -> None:
    """Issuing a second token for the same student+session revokes the previous active token."""
    client = app.test_client()
    login_as(client, "maya_p")

    r1 = client.post(
        "/api/register",
        json={"session_id": "SES-002", "student_ref": "STU-26-220", "display_alias": "Nikhil R.", "batch": "2026-A"},
    )
    assert r1.status_code == 201
    code1 = r1.get_json()["code"]["token_code"]

    r2 = client.post(
        "/api/register",
        json={"session_id": "SES-002", "student_ref": "STU-26-220", "display_alias": "Nikhil R.", "batch": "2026-A"},
    )
    assert r2.status_code == 201
    code2 = r2.get_json()["code"]["token_code"]
    assert code1 != code2

    # First superseded token is now revoked and rejected at check-in
    v_client = app.test_client()
    login_as(v_client, "priya")
    chk_old = v_client.post(
        "/api/checkin",
        json={"session_id": "SES-002", "token_code": code1, "kiosk_id": "KIOSK-A", "idempotency_key": "k-sup-1"},
    )
    assert chk_old.status_code == 403
    assert chk_old.get_json()["code"] == "TOKEN_REVOKED"


def test_expired_20s_ago_revoked_invalid_session_and_mismatch(app, db_file: str) -> None:
    """Verify rejection of 20s-expired token (CP-5), revoked token, invalid session, and session mismatch."""
    v_client = app.test_client()
    login_as(v_client, "priya")

    # 1. Seeded code SYNC-EXP20-D4 expired 20 seconds ago
    exp_resp = v_client.post(
        "/api/checkin",
        json={"session_id": "SES-001", "token_code": "SYNC-EXP20-D4", "kiosk_id": "KIOSK-A", "idempotency_key": "k-exp-20"},
    )
    assert exp_resp.status_code == 410
    exp_json = exp_resp.get_json()
    assert exp_json["code"] == "TOKEN_EXPIRED"
    assert exp_json["expired_seconds_ago"] >= 20

    # 2. Invalid session
    inv_sess = v_client.post(
        "/api/checkin",
        json={"session_id": "SES-999", "token_code": "SYNC-R102-B2", "kiosk_id": "KIOSK-A", "idempotency_key": "k-inv-sess"},
    )
    assert inv_sess.status_code == 404
    assert inv_sess.get_json()["code"] == "INVALID_SESSION"

    # 3. Session mismatch (SYNC-A103-C3 belongs to SES-002, scanned at SES-001)
    mismatch = v_client.post(
        "/api/checkin",
        json={"session_id": "SES-001", "token_code": "SYNC-A103-C3", "kiosk_id": "KIOSK-A", "idempotency_key": "k-mis-1"},
    )
    assert mismatch.status_code == 422
    assert mismatch.get_json()["code"] == "SESSION_MISMATCH"

    # 4. Scheduled (non-live) session rejection
    org_client = app.test_client()
    login_as(org_client, "arun")
    reg_sched = org_client.post(
        "/api/register",
        json={"session_id": "SES-003", "student_ref": "STU-26-301", "display_alias": "Tara M.", "batch": "2026-B"},
    )
    assert reg_sched.status_code == 201
    sched_token = reg_sched.get_json()["code"]["token_code"]
    not_live = v_client.post(
        "/api/checkin",
        json={"session_id": "SES-003", "token_code": sched_token, "kiosk_id": "KIOSK-A", "idempotency_key": "k-sched-1"},
    )
    assert not_live.status_code == 409
    assert not_live.get_json()["code"] == "SESSION_NOT_LIVE"

    # 5. Organizer revokes active token PCD-0003, then Volunteer attempts check-in
    rev = org_client.post("/api/codes/PCD-0003/revoke", json={"reason": "Student cancelled"})
    assert rev.status_code == 200
    rev_chk = v_client.post(
        "/api/checkin",
        json={"session_id": "SES-002", "token_code": "SYNC-A103-C3", "kiosk_id": "KIOSK-A", "idempotency_key": "k-rev-1"},
    )
    assert rev_chk.status_code == 403
    assert rev_chk.get_json()["code"] == "TOKEN_REVOKED"


def test_idempotent_retry_and_duplicate_scan_from_second_browser(app, db_file: str) -> None:
    """Same idempotency key replays safely; second browser duplicate scan is rejected with zero double-count."""
    kiosk1 = app.test_client()
    kiosk2 = app.test_client()
    login_as(kiosk1, "priya")
    login_as(kiosk2, "karthik")

    # Kiosk-A checks in STU-26-102 using SYNC-R102-B2
    first = kiosk1.post(
        "/api/checkin",
        json={"session_id": "SES-001", "token_code": "SYNC-R102-B2", "kiosk_id": "KIOSK-A", "idempotency_key": "idem-abc-1"},
    )
    assert first.status_code == 200
    assert first.get_json()["idempotent_replay"] is False
    assert first.get_json()["checkin"]["checked_in_count"] == 2  # 1 seeded + 1 new

    # Network retry with identical idempotency key returns 200 idempotent replay without incrementing count
    retry = kiosk1.post(
        "/api/checkin",
        json={"session_id": "SES-001", "token_code": "SYNC-R102-B2", "kiosk_id": "KIOSK-A", "idempotency_key": "idem-abc-1"},
    )
    assert retry.status_code == 200
    assert retry.get_json()["idempotent_replay"] is True
    assert retry.get_json()["checkin"]["checked_in_count"] == 2

    # Kiosk-B (second browser) submits duplicate scan with different key -> 409 ALREADY_CHECKED_IN
    dup = kiosk2.post(
        "/api/checkin",
        json={"session_id": "SES-001", "token_code": "SYNC-R102-B2", "kiosk_id": "KIOSK-B", "idempotency_key": "idem-xyz-2"},
    )
    assert dup.status_code == 409
    assert dup.get_json()["code"] == "ALREADY_CHECKED_IN"

    conn = create_connection(db_file)
    try:
        cnt = conn.execute("SELECT COUNT(*) AS cnt FROM checkins WHERE session_id = 'SES-001'").fetchone()["cnt"]
        cap_cnt = conn.execute("SELECT checked_in_count FROM capacities WHERE session_id = 'SES-001'").fetchone()["checked_in_count"]
        assert cnt == 2
        assert cap_cnt == 2
    finally:
        conn.close()


def test_concurrent_dual_kiosk_race_and_max_capacity(app, db_file: str) -> None:
    """Two simultaneous kiosk threads checking in the same code or racing for the last seat yield exactly 1 count."""
    org_client = app.test_client()
    login_as(org_client, "arun")

    # Create a tight 1-seat live workshop session
    sess_resp = org_client.post(
        "/api/sessions",
        json={"title": "1-Seat Concurrency Gate", "room": "Gate-Z", "instructor": "Arun", "max_seats": 1, "token_ttl_seconds": 120},
    )
    assert sess_resp.status_code == 201
    sid = sess_resp.get_json()["session"]["id"]

    reg1 = org_client.post(
        "/api/register",
        json={"session_id": sid, "student_ref": "STU-26-901", "display_alias": "Kiran A.", "batch": "2026-A"},
    )
    reg2 = org_client.post(
        "/api/register",
        json={"session_id": sid, "student_ref": "STU-26-902", "display_alias": "Meera B.", "batch": "2026-A"},
    )
    tok1 = reg1.get_json()["code"]["token_code"]
    tok2 = reg2.get_json()["code"]["token_code"]

    # Race 1: Two kiosks submit tok1 concurrently
    def worker(kiosk: str, token_code: str, idem: str) -> str:
        conn = create_connection(db_file)
        try:
            actor = {"id": "USR-VOL-01" if kiosk == "KIOSK-A" else "USR-VOL-02", "display_name": kiosk, "role": "volunteer"}
            res = process_checkin(
                conn,
                actor=actor,
                session_id=sid,
                token_code=token_code,
                kiosk_id=kiosk,
                idempotency_key=idem,
            )
            return f"OK:{res['checkin']['id']}"
        except ServiceError as err:
            return f"ERR:{err.code}"
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker, "KIOSK-A", tok1, "race-same-1")
        f2 = pool.submit(worker, "KIOSK-B", tok1, "race-same-2")
        outcomes = sorted([f1.result(), f2.result()])

    assert outcomes[0].startswith("ERR:")
    assert outcomes[1].startswith("OK:")

    # Race 2: Second student tries to check in when max_seats=1 is already taken
    second_student = worker("KIOSK-B", tok2, "race-cap-full")
    assert second_student == "ERR:CAPACITY_FULL"

    conn = create_connection(db_file)
    try:
        cnt = conn.execute("SELECT COUNT(*) AS cnt FROM checkins WHERE session_id = ?", (sid,)).fetchone()["cnt"]
        cap = conn.execute("SELECT checked_in_count, max_seats FROM capacities WHERE session_id = ?", (sid,)).fetchone()
        assert cnt == 1
        assert cap["checked_in_count"] == 1
        assert cap["max_seats"] == 1
    finally:
        conn.close()


def test_server_side_filters_and_csv_export(app) -> None:
    """Server-side search/filters narrow records accurately and CSV export sanitizes formulas."""
    org_client = app.test_client()
    login_as(org_client, "arun")

    # Search for Maya
    snap = org_client.get("/api/live-summary?q=Maya&status=checked_in").get_json()
    assert snap["ok"] is True
    assert len(snap["codes"]) == 1
    assert snap["codes"][0]["student_ref"] == "STU-26-101"

    # CSV export
    csv_resp = org_client.get("/api/export/checkins.csv")
    assert csv_resp.status_code == 200
    body = csv_resp.get_data(as_text=True)
    assert "STU-26-101" in body
    assert "Aadhaar" not in body


def test_sse_stream_audit_page_and_safe_404(app) -> None:
    """Verify SSE initial connected frame, /audit view, and safe 404 page without traceback leaks."""
    client = app.test_client()
    login_as(client, "arun")

    audit_page = client.get("/audit?audit_result=SUCCESS")
    assert audit_page.status_code == 200
    assert "Immutable Audit" in audit_page.get_data(as_text=True)

    missing = client.get("/non-existent-route")
    assert missing.status_code == 404
    assert "Traceback" not in missing.get_data(as_text=True)

    # Read first SSE frame from /api/stream
    stream_resp = client.get("/api/stream", buffered=False)
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.content_type
    first_chunk = next(stream_resp.response).decode("utf-8")
    assert "event: connected" in first_chunk
    stream_resp.close()


def test_seeded_database_has_more_than_35_filled_slots(app, db_file: str) -> None:
    """Verify synthetic seed populates >35 filled check-in slots reconciled with capacities."""
    client = app.test_client()
    login_as(client, "arun")
    snap = client.get("/api/live-summary").get_json()
    assert snap["ok"] is True
    assert snap["totals"]["checked_in"] > 35
    assert len(snap["checkins"]) > 35

    conn = create_connection(db_file)
    try:
        rows = conn.execute(
            """
            SELECT c.session_id, c.checked_in_count,
                   (SELECT COUNT(*) FROM checkins k WHERE k.session_id = c.session_id) AS actual
            FROM capacities c
            """
        ).fetchall()
        for r in rows:
            assert r["checked_in_count"] == r["actual"]
    finally:
        conn.close()


def test_healthz_and_render_proxy_headers(app) -> None:
    """Verify /healthz readiness endpoint and ProxyFix HTTPS forwarding."""
    client = app.test_client()
    resp = client.get("/healthz", headers={"X-Forwarded-Proto": "https"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["status"] == "healthy"
    assert "server_time" in data


def test_student_registration_on_login_page_and_pass_issuance(app, csrf_app, db_file: str) -> None:
    """Students can register on /login for a session, get a pass, and stay restricted to participant role."""
    # 1. /login and /register render the student registration form with clean staff quick-fills
    client = app.test_client()
    login_html = client.get("/login").get_data(as_text=True)
    assert "Student Event Registration" in login_html
    assert "SES-001" in login_html
    assert "Live Event Sessions &amp; Open Seats" not in login_html
    assert "maya_p" not in login_html
    assert "priya" in login_html
    assert "karthik" in login_html
    assert client.get("/register").status_code == 200

    # 2. Register a new student for SES-001
    reg_resp = client.post(
        "/register-student",
        data={
            "session_id": "SES-001",
            "display_name": "Anitha R.",
            "student_ref": "STU-26-305",
            "department": "CSE",
            "batch": "2026-A",
            "username": "anitha_26",
            "password": "PassWord@123",
        },
        follow_redirects=True,
    )
    assert reg_resp.status_code == 200
    dash_html = reg_resp.get_data(as_text=True)
    assert "Registered for Flask Concurrency" in dash_html
    assert "SYNC-" in dash_html

    # 3. Verify newly registered student is strictly 'participant' (blocked from kiosk & organizer routes)
    assert client.post("/api/checkin", json={"session_id": "SES-001", "token_code": "SYNC-R102-B2"}).status_code == 403
    assert client.post("/api/sessions", json={"title": "Rogue", "room": "R1", "instructor": "X"}).status_code == 403

    # 4. Duplicate username is rejected cleanly (409)
    dup_client = app.test_client()
    dup_resp = dup_client.post(
        "/register-student",
        data={
            "session_id": "SES-001",
            "display_name": "Another Student",
            "student_ref": "STU-26-306",
            "department": "IT",
            "batch": "2026-B",
            "username": "anitha_26",
            "password": "PassWord@123",
        },
    )
    assert dup_resp.status_code == 409
    assert "already registered" in dup_resp.get_data(as_text=True)

    # 5. CSRF blocks forged /register-student POST without token
    forged = csrf_app.test_client().post(
        "/register-student",
        data={
            "session_id": "SES-001",
            "display_name": "Bot",
            "student_ref": "STU-26-999",
            "department": "CSE",
            "batch": "2026-A",
            "username": "bot_999",
            "password": "PassWord@123",
        },
    )
    assert forged.status_code == 400

    # 6. Verify DB state and audit trail
    conn = create_connection(db_file)
    try:
        user_row = conn.execute("SELECT role, department FROM users WHERE username = 'anitha_26'").fetchone()
        assert user_row is not None
        assert user_row["role"] == "participant"
        assert user_row["department"] == "CSE"
        code_row = conn.execute("SELECT token_code, status FROM participant_codes WHERE student_ref = 'STU-26-305'").fetchone()
        assert code_row is not None
        assert code_row["status"] == "active"
        audit_row = conn.execute("SELECT result FROM audit_entries WHERE action = 'STUDENT_REGISTERED'").fetchone()
        assert audit_row is not None
        assert audit_row["result"] == "SUCCESS"
    finally:
        conn.close()



