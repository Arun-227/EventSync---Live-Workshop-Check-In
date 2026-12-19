"""Core transactional domain services for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from werkzeug.security import generate_password_hash

from app.db import next_prefixed_id, parse_utc, utc_iso, utc_now, write_audit

STUDENT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,23}$")
USERNAME_RE = re.compile(r"^[a-z0-9_]{3,24}$")
TOKEN_CHARSET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class ServiceError(Exception):
    """Domain error mapped cleanly to structured HTTP responses."""

    def __init__(self, status_code: int, code: str, message: str, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


def _generate_token_code() -> str:
    part_a = "".join(secrets.choice(TOKEN_CHARSET) for _ in range(4))
    part_b = "".join(secrets.choice(TOKEN_CHARSET) for _ in range(2))
    return f"SYNC-{part_a}-{part_b}"


def _clean_text(value: str | None, field: str, min_len: int, max_len: int) -> str:
    cleaned = (value or "").strip()
    if len(cleaned) < min_len or len(cleaned) > max_len:
        raise ServiceError(
            400,
            "VALIDATION_ERROR",
            f"{field} must be between {min_len} and {max_len} characters.",
        )
    return cleaned


def _issue_token_in_tx(
    conn: sqlite3.Connection,
    *,
    actor: dict[str, Any],
    clean_session: str,
    clean_ref: str,
    clean_alias: str,
    clean_batch: str,
    now: datetime,
    now_str: str,
) -> dict[str, Any]:
    """Validate session/check-in state and issue a short-lived pass inside an open transaction."""
    sess = conn.execute(
        "SELECT id, title, status, token_ttl_seconds FROM workshop_sessions WHERE id = ?",
        (clean_session,),
    ).fetchone()
    if sess is None:
        raise ServiceError(404, "INVALID_SESSION", f"Session '{clean_session}' does not exist.")
    if sess["status"] == "closed":
        raise ServiceError(409, "SESSION_CLOSED", f"Session '{sess['title']}' is closed for registration.")

    existing_checkin = conn.execute(
        "SELECT id, checked_in_at FROM checkins WHERE session_id = ? AND student_ref = ?",
        (clean_session, clean_ref),
    ).fetchone()
    if existing_checkin is not None:
        write_audit(
            conn,
            actor_id=actor["id"],
            actor_name=actor["display_name"],
            actor_role=actor["role"],
            action="TOKEN_ISSUE_REJECTED",
            entity_type="participant_code",
            entity_id=clean_ref,
            old_state={"status": "checked_in"},
            new_state={"session_id": clean_session},
            result="CONFLICT",
            detail=f"{clean_ref} already checked in to {clean_session} at {existing_checkin['checked_in_at']}.",
            created_at=now_str,
        )
        conn.execute("COMMIT;")
        raise ServiceError(
            409,
            "ALREADY_CHECKED_IN",
            f"{clean_ref} is already checked in for this session.",
            {"checked_in_at": existing_checkin["checked_in_at"]},
        )

    prior_active = conn.execute(
        """
        SELECT id, token_code FROM participant_codes
        WHERE session_id = ? AND student_ref = ? AND status = 'active'
        """,
        (clean_session, clean_ref),
    ).fetchall()
    for prev in prior_active:
        conn.execute(
            "UPDATE participant_codes SET status = 'revoked', revoked_at = ? WHERE id = ?",
            (now_str, prev["id"]),
        )
        write_audit(
            conn,
            actor_id=actor["id"],
            actor_name=actor["display_name"],
            actor_role=actor["role"],
            action="TOKEN_SUPERSEDED",
            entity_type="participant_code",
            entity_id=prev["id"],
            old_state={"status": "active", "token_code": prev["token_code"]},
            new_state={"status": "revoked", "reason": "reissued"},
            result="SUCCESS",
            detail=f"Superseded previous active code {prev['token_code']} for {clean_ref}.",
            created_at=now_str,
        )

    ttl = int(sess["token_ttl_seconds"])
    expires_str = utc_iso(now + timedelta(seconds=ttl))
    code_id = next_prefixed_id(conn, "participant_codes", "PCD")
    token_code = _generate_token_code()
    while conn.execute("SELECT 1 FROM participant_codes WHERE token_code = ?", (token_code,)).fetchone():
        token_code = _generate_token_code()

    participant_uid = actor["id"] if actor["role"] == "participant" else None
    conn.execute(
        """
        INSERT INTO participant_codes (
            id, session_id, participant_user_id, student_ref,
            display_alias, batch, token_code, status, issued_at, expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
        """,
        (
            code_id,
            clean_session,
            participant_uid,
            clean_ref,
            clean_alias,
            clean_batch,
            token_code,
            now_str,
            expires_str,
        ),
    )
    write_audit(
        conn,
        actor_id=actor["id"],
        actor_name=actor["display_name"],
        actor_role=actor["role"],
        action="TOKEN_ISSUED",
        entity_type="participant_code",
        entity_id=code_id,
        old_state={"status": None},
        new_state={
            "status": "active",
            "session_id": clean_session,
            "student_ref": clean_ref,
            "token_code": token_code,
            "expires_at": expires_str,
        },
        result="SUCCESS",
        detail=f"Issued {ttl}s check-in token {token_code} for {clean_ref} ({clean_alias}).",
        created_at=now_str,
    )
    return {
        "id": code_id,
        "session_id": clean_session,
        "session_title": sess["title"],
        "student_ref": clean_ref,
        "display_alias": clean_alias,
        "batch": clean_batch,
        "token_code": token_code,
        "status": "active",
        "issued_at": now_str,
        "expires_at": expires_str,
        "ttl_seconds": ttl,
    }


def register_participant_token(
    conn: sqlite3.Connection,
    *,
    actor: dict[str, Any],
    session_id: str,
    student_ref: str,
    display_alias: str,
    batch: str,
) -> dict[str, Any]:
    """Register a participant for a workshop session and issue a short-lived check-in token."""
    clean_ref = (student_ref or "").strip().upper()
    if not STUDENT_REF_RE.match(clean_ref):
        raise ServiceError(
            400,
            "VALIDATION_ERROR",
            "Student ID must be 3-24 characters using letters, numbers, '-' or '_' (e.g., STU-26-104).",
        )
    clean_alias = _clean_text(display_alias, "Display alias", 2, 40)
    clean_batch = _clean_text(batch, "Batch", 2, 20)
    clean_session = _clean_text(session_id, "Session ID", 3, 40)

    now = utc_now()
    now_str = utc_iso(now)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        issued = _issue_token_in_tx(
            conn,
            actor=actor,
            clean_session=clean_session,
            clean_ref=clean_ref,
            clean_alias=clean_alias,
            clean_batch=clean_batch,
            now=now,
            now_str=now_str,
        )
        conn.execute("COMMIT;")
    except ServiceError:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise

    return issued


def list_public_sessions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return safe workshop session summary & seat availability for the student registration page."""
    rows = conn.execute(
        """
        SELECT s.id, s.title, s.room, s.instructor, s.status, s.token_ttl_seconds,
               c.max_seats,
               (SELECT COUNT(*) FROM checkins chk WHERE chk.session_id = s.id) AS verified_count
        FROM workshop_sessions s
        JOIN capacities c ON c.session_id = s.id
        WHERE s.status != 'closed'
        ORDER BY CASE s.status WHEN 'live' THEN 0 ELSE 1 END, s.id ASC
        """
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["remaining_seats"] = max(0, int(item["max_seats"]) - int(item["verified_count"]))
        result.append(item)
    return result


def register_student_for_event(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    display_name: str,
    student_ref: str,
    department: str,
    batch: str,
    session_id: str,
) -> dict[str, Any]:
    """Create a participant account and issue an initial workshop check-in pass atomically."""
    clean_username = (username or "").strip().lower()
    if not USERNAME_RE.match(clean_username):
        raise ServiceError(
            400,
            "VALIDATION_ERROR",
            "Username must be 3-24 characters using lowercase letters, numbers, or '_'.",
        )
    if len(password or "") < 6 or len(password or "") > 72:
        raise ServiceError(400, "VALIDATION_ERROR", "Password must be between 6 and 72 characters.")

    clean_name = _clean_text(display_name, "Student name", 2, 40)
    clean_ref = (student_ref or "").strip().upper()
    if not STUDENT_REF_RE.match(clean_ref):
        raise ServiceError(
            400,
            "VALIDATION_ERROR",
            "Student ID must be 3-24 characters using letters, numbers, '-' or '_' (e.g., STU-26-305).",
        )
    clean_dept = _clean_text(department, "Department", 2, 20).upper()
    clean_batch = _clean_text(batch, "Batch", 2, 20)
    clean_session = _clean_text(session_id, "Workshop session", 3, 40)

    now = utc_now()
    now_str = utc_iso(now)
    pw_hash = generate_password_hash(password)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing_user = conn.execute(
            "SELECT id FROM users WHERE lower(username) = ?",
            (clean_username,),
        ).fetchone()
        if existing_user is not None:
            raise ServiceError(
                409,
                "USERNAME_TAKEN",
                f"Username '{clean_username}' is already registered. Please sign in or pick another username.",
            )

        user_id = next_prefixed_id(conn, "users", "USR-PAR", pad=2)
        # Server enforces role='participant' so self-registration can never escalate privileges.
        conn.execute(
            """
            INSERT INTO users (id, username, display_name, role, department, batch, password_hash, created_at)
            VALUES (?, ?, ?, 'participant', ?, ?, ?, ?)
            """,
            (user_id, clean_username, clean_name, clean_dept, clean_batch, pw_hash, now_str),
        )
        actor = {
            "id": user_id,
            "username": clean_username,
            "display_name": clean_name,
            "role": "participant",
            "department": clean_dept,
            "batch": clean_batch,
        }
        write_audit(
            conn,
            actor_id=user_id,
            actor_name=clean_name,
            actor_role="participant",
            action="STUDENT_REGISTERED",
            entity_type="user",
            entity_id=user_id,
            old_state={"registered": False},
            new_state={"username": clean_username, "department": clean_dept, "batch": clean_batch, "role": "participant"},
            result="SUCCESS",
            detail=f"Student {clean_name} ({clean_username}) registered for event session {clean_session}.",
            created_at=now_str,
        )

        issued = _issue_token_in_tx(
            conn,
            actor=actor,
            clean_session=clean_session,
            clean_ref=clean_ref,
            clean_alias=clean_name,
            clean_batch=clean_batch,
            now=now,
            now_str=now_str,
        )
        conn.execute("COMMIT;")
    except ServiceError:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    except sqlite3.IntegrityError:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise ServiceError(409, "CONFLICT", "Account or pass conflict; please try again.")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise

    return {"user": actor, "code": issued}


def process_checkin(
    conn: sqlite3.Connection,
    *,
    actor: dict[str, Any],
    session_id: str,
    token_code: str,
    kiosk_id: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """Atomically validate and record a workshop check-in with idempotency and capacity guards."""
    clean_session = _clean_text(session_id, "Session ID", 3, 40)
    clean_token = _clean_text(token_code, "Check-in token", 4, 32).upper()
    clean_kiosk = _clean_text(kiosk_id or "KIOSK-MAIN", "Kiosk ID", 2, 32).upper()
    clean_idem = _clean_text(idempotency_key, "Idempotency key", 6, 80)

    now = utc_now()
    now_str = utc_iso(now)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        # 1. Exact retry idempotency check
        replay = conn.execute(
            """
            SELECT c.id, c.session_id, c.participant_code_id, c.student_ref,
                   c.kiosk_id, c.checked_in_at, p.token_code, p.display_alias, p.batch,
                   cap.max_seats, cap.checked_in_count
            FROM checkins c
            JOIN participant_codes p ON p.id = c.participant_code_id
            JOIN capacities cap ON cap.session_id = c.session_id
            WHERE c.idempotency_key = ?
            """,
            (clean_idem,),
        ).fetchone()
        if replay is not None:
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_IDEMPOTENT_REPLAY",
                entity_type="checkin",
                entity_id=replay["id"],
                old_state={"idempotency_key": clean_idem},
                new_state={"checkin_id": replay["id"], "checked_in_count": replay["checked_in_count"]},
                result="SUCCESS",
                detail=f"Idempotent retry matched existing check-in {replay['id']} from {replay['kiosk_id']}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            return {
                "idempotent_replay": True,
                "checkin": dict(replay),
            }

        # 2. Validate target session exists
        sess = conn.execute(
            "SELECT id, title, status FROM workshop_sessions WHERE id = ?",
            (clean_session,),
        ).fetchone()
        if sess is None:
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="session",
                entity_id=clean_session,
                old_state={"session_id": clean_session},
                new_state={"rejected_reason": "INVALID_SESSION"},
                result="REJECTED",
                detail=f"Check-in attempted against unknown session '{clean_session}' on {clean_kiosk}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(404, "INVALID_SESSION", f"Session '{clean_session}' was not found.")

        # 3. Lookup token
        code_row = conn.execute(
            "SELECT * FROM participant_codes WHERE token_code = ?",
            (clean_token,),
        ).fetchone()
        if code_row is None:
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="participant_code",
                entity_id=clean_token,
                old_state={"token_code": clean_token},
                new_state={"rejected_reason": "INVALID_TOKEN"},
                result="REJECTED",
                detail=f"Unknown token '{clean_token}' scanned at {clean_kiosk} for {clean_session}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(404, "INVALID_TOKEN", f"Check-in code '{clean_token}' is invalid or unrecognized.")

        # 4. Session match & live status
        if code_row["session_id"] != clean_session:
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="participant_code",
                entity_id=code_row["id"],
                old_state={"token_session": code_row["session_id"]},
                new_state={"attempted_session": clean_session, "rejected_reason": "SESSION_MISMATCH"},
                result="REJECTED",
                detail=f"Token {clean_token} belongs to {code_row['session_id']}, not {clean_session}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(
                422,
                "SESSION_MISMATCH",
                f"Token {clean_token} is registered for session {code_row['session_id']}, not {clean_session}.",
            )

        if sess["status"] != "live":
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="session",
                entity_id=clean_session,
                old_state={"status": sess["status"]},
                new_state={"rejected_reason": "SESSION_NOT_LIVE"},
                result="REJECTED",
                detail=f"Session {clean_session} is '{sess['status']}', not 'live'.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(
                409,
                "SESSION_NOT_LIVE",
                f"Session '{sess['title']}' is currently '{sess['status']}' and is not accepting check-ins.",
            )

        # 5. Token state checks (revoked, already checked in, expired)
        if code_row["status"] == "revoked":
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="participant_code",
                entity_id=code_row["id"],
                old_state={"status": "revoked"},
                new_state={"rejected_reason": "TOKEN_REVOKED"},
                result="REJECTED",
                detail=f"Revoked token {clean_token} rejected at {clean_kiosk}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(403, "TOKEN_REVOKED", f"Token {clean_token} was revoked and cannot be used.")

        if code_row["status"] == "checked_in":
            existing = conn.execute(
                "SELECT id, kiosk_id, checked_in_at FROM checkins WHERE participant_code_id = ?",
                (code_row["id"],),
            ).fetchone()
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="participant_code",
                entity_id=code_row["id"],
                old_state={"status": "checked_in", "kiosk_id": existing["kiosk_id"] if existing else None},
                new_state={"attempted_kiosk": clean_kiosk, "rejected_reason": "ALREADY_CHECKED_IN"},
                result="CONFLICT",
                detail=f"Duplicate scan of {clean_token} ({code_row['student_ref']}) blocked at {clean_kiosk}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(
                409,
                "ALREADY_CHECKED_IN",
                f"Duplicate scan blocked: {code_row['student_ref']} already checked in at {existing['checked_in_at'] if existing else 'earlier'}.",
                {"existing_checkin": dict(existing) if existing else None},
            )

        expires_at = parse_utc(code_row["expires_at"])
        if code_row["status"] == "expired" or now > expires_at:
            expired_sec = max(1, int((now - expires_at).total_seconds()))
            conn.execute(
                "UPDATE participant_codes SET status = 'expired' WHERE id = ? AND status = 'active'",
                (code_row["id"],),
            )
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="participant_code",
                entity_id=code_row["id"],
                old_state={"status": code_row["status"], "expires_at": code_row["expires_at"]},
                new_state={"status": "expired", "expired_seconds_ago": expired_sec},
                result="REJECTED",
                detail=f"Expired token {clean_token} ({expired_sec}s past expiry) rejected at {clean_kiosk}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(
                410,
                "TOKEN_EXPIRED",
                f"Token {clean_token} expired {expired_sec}s ago. Participant must issue a fresh code.",
                {"expired_seconds_ago": expired_sec},
            )

        # 6. Prevent double count per student per session across multiple codes
        student_dup = conn.execute(
            "SELECT id, kiosk_id, checked_in_at FROM checkins WHERE session_id = ? AND student_ref = ?",
            (clean_session, code_row["student_ref"]),
        ).fetchone()
        if student_dup is not None:
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="participant_code",
                entity_id=code_row["id"],
                old_state={"student_ref": code_row["student_ref"], "existing_checkin": student_dup["id"]},
                new_state={"rejected_reason": "DUPLICATE_STUDENT_CHECKIN"},
                result="CONFLICT",
                detail=f"Student {code_row['student_ref']} already checked into {clean_session}.",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(
                409,
                "ALREADY_CHECKED_IN",
                f"Student {code_row['student_ref']} already has a recorded check-in for {clean_session}.",
                {"existing_checkin": dict(student_dup)},
            )

        # 7. Capacity check reconciled directly from unique checkins table
        cap = conn.execute(
            "SELECT max_seats FROM capacities WHERE session_id = ?",
            (clean_session,),
        ).fetchone()
        actual_count = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM checkins WHERE session_id = ?",
                (clean_session,),
            ).fetchone()["cnt"]
        )
        max_seats = int(cap["max_seats"]) if cap else 0
        if actual_count >= max_seats:
            write_audit(
                conn,
                actor_id=actor["id"],
                actor_name=actor["display_name"],
                actor_role=actor["role"],
                action="CHECKIN_REJECTED",
                entity_type="capacity",
                entity_id=clean_session,
                old_state={"checked_in_count": actual_count, "max_seats": max_seats},
                new_state={"rejected_reason": "CAPACITY_FULL"},
                result="CONFLICT",
                detail=f"Session {clean_session} is at full capacity ({actual_count}/{max_seats}).",
                created_at=now_str,
            )
            conn.execute("COMMIT;")
            raise ServiceError(
                409,
                "CAPACITY_FULL",
                f"Session '{sess['title']}' has reached maximum capacity ({actual_count}/{max_seats} seats).",
            )

        # 8. Record atomic check-in and update reconciled capacity
        checkin_id = next_prefixed_id(conn, "checkins", "CHK")
        conn.execute(
            """
            INSERT INTO checkins (
                id, session_id, participant_code_id, student_ref,
                checked_in_by, kiosk_id, idempotency_key, checked_in_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                checkin_id,
                clean_session,
                code_row["id"],
                code_row["student_ref"],
                actor["id"],
                clean_kiosk,
                clean_idem,
                now_str,
            ),
        )
        conn.execute(
            "UPDATE participant_codes SET status = 'checked_in' WHERE id = ?",
            (code_row["id"],),
        )
        new_count = actual_count + 1
        conn.execute(
            "UPDATE capacities SET checked_in_count = ?, updated_at = ? WHERE session_id = ?",
            (new_count, now_str, clean_session),
        )
        write_audit(
            conn,
            actor_id=actor["id"],
            actor_name=actor["display_name"],
            actor_role=actor["role"],
            action="CHECKIN_ACCEPTED",
            entity_type="checkin",
            entity_id=checkin_id,
            old_state={"code_status": "active", "checked_in_count": actual_count},
            new_state={
                "code_status": "checked_in",
                "checked_in_count": new_count,
                "kiosk_id": clean_kiosk,
                "student_ref": code_row["student_ref"],
            },
            result="SUCCESS",
            detail=f"Checked in {code_row['student_ref']} ({code_row['display_alias']}) at {clean_kiosk} [{new_count}/{max_seats}].",
            created_at=now_str,
        )
        conn.execute("COMMIT;")
    except ServiceError:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    except sqlite3.IntegrityError:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise ServiceError(
            409,
            "CONCURRENT_CONFLICT",
            "Concurrent check-in detected by database constraint; duplicate count prevented.",
        )
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise

    return {
        "idempotent_replay": False,
        "checkin": {
            "id": checkin_id,
            "session_id": clean_session,
            "participant_code_id": code_row["id"],
            "student_ref": code_row["student_ref"],
            "display_alias": code_row["display_alias"],
            "batch": code_row["batch"],
            "token_code": clean_token,
            "kiosk_id": clean_kiosk,
            "checked_in_at": now_str,
            "max_seats": max_seats,
            "checked_in_count": new_count,
        },
    }


def revoke_code(
    conn: sqlite3.Connection,
    *,
    actor: dict[str, Any],
    code_id: str,
    reason: str = "Revoked by organizer",
) -> dict[str, Any]:
    """Revoke an active participant code (Organizer action)."""
    now_str = utc_iso()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        row = conn.execute(
            "SELECT * FROM participant_codes WHERE id = ?",
            (code_id,),
        ).fetchone()
        if row is None:
            raise ServiceError(404, "NOT_FOUND", f"Participant code '{code_id}' not found.")
        if row["status"] != "active":
            raise ServiceError(
                409,
                "INVALID_TRANSITION",
                f"Cannot revoke code '{row['token_code']}' because its status is '{row['status']}'.",
            )
        conn.execute(
            "UPDATE participant_codes SET status = 'revoked', revoked_at = ? WHERE id = ?",
            (now_str, code_id),
        )
        write_audit(
            conn,
            actor_id=actor["id"],
            actor_name=actor["display_name"],
            actor_role=actor["role"],
            action="TOKEN_REVOKED",
            entity_type="participant_code",
            entity_id=code_id,
            old_state={"status": "active", "token_code": row["token_code"]},
            new_state={"status": "revoked", "reason": reason},
            result="SUCCESS",
            detail=f"Revoked token {row['token_code']} ({row['student_ref']}): {reason}",
            created_at=now_str,
        )
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    return {"id": code_id, "token_code": row["token_code"], "status": "revoked", "revoked_at": now_str}


def create_workshop_session(
    conn: sqlite3.Connection,
    *,
    actor: dict[str, Any],
    event_id: str,
    title: str,
    room: str,
    instructor: str,
    max_seats: int,
    token_ttl_seconds: int = 120,
    status: str = "live",
) -> dict[str, Any]:
    """Create a new workshop session and its capacity record (Organizer only)."""
    clean_title = _clean_text(title, "Session title", 3, 80)
    clean_room = _clean_text(room, "Room", 2, 40)
    clean_instructor = _clean_text(instructor, "Instructor", 2, 60)
    if max_seats < 1 or max_seats > 500:
        raise ServiceError(400, "VALIDATION_ERROR", "Max seats must be between 1 and 500.")
    if token_ttl_seconds < 15 or token_ttl_seconds > 3600:
        raise ServiceError(400, "VALIDATION_ERROR", "Token TTL must be between 15 and 3600 seconds.")
    if status not in ("scheduled", "live", "closed"):
        raise ServiceError(400, "VALIDATION_ERROR", "Session status must be scheduled, live, or closed.")

    now = utc_now()
    now_str = utc_iso(now)
    ends_str = utc_iso(now + timedelta(hours=2))

    conn.execute("BEGIN IMMEDIATE;")
    try:
        ev = conn.execute("SELECT id FROM events WHERE id = ?", (event_id,)).fetchone()
        if ev is None:
            raise ServiceError(404, "NOT_FOUND", f"Event '{event_id}' not found.")

        session_id = next_prefixed_id(conn, "workshop_sessions", "SES", pad=3)
        conn.execute(
            """
            INSERT INTO workshop_sessions (
                id, event_id, title, room, instructor,
                starts_at, ends_at, status, token_ttl_seconds, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                event_id,
                clean_title,
                clean_room,
                clean_instructor,
                now_str,
                ends_str,
                status,
                token_ttl_seconds,
                now_str,
            ),
        )
        conn.execute(
            """
            INSERT INTO capacities (session_id, max_seats, checked_in_count, updated_at)
            VALUES (?, ?, 0, ?)
            """,
            (session_id, max_seats, now_str),
        )
        write_audit(
            conn,
            actor_id=actor["id"],
            actor_name=actor["display_name"],
            actor_role=actor["role"],
            action="SESSION_CREATED",
            entity_type="session",
            entity_id=session_id,
            old_state={"status": None},
            new_state={"title": clean_title, "status": status, "max_seats": max_seats, "ttl": token_ttl_seconds},
            result="SUCCESS",
            detail=f"Created session {session_id} '{clean_title}' ({max_seats} seats, TTL {token_ttl_seconds}s).",
            created_at=now_str,
        )
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise

    return {
        "id": session_id,
        "event_id": event_id,
        "title": clean_title,
        "room": clean_room,
        "instructor": clean_instructor,
        "status": status,
        "max_seats": max_seats,
        "token_ttl_seconds": token_ttl_seconds,
    }


def update_workshop_session(
    conn: sqlite3.Connection,
    *,
    actor: dict[str, Any],
    session_id: str,
    status: str | None = None,
    max_seats: int | None = None,
    token_ttl_seconds: int | None = None,
) -> dict[str, Any]:
    """Update session status, seat capacity, or token TTL (Organizer only)."""
    now_str = utc_iso()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        sess = conn.execute(
            """
            SELECT s.*, c.max_seats, c.checked_in_count
            FROM workshop_sessions s
            JOIN capacities c ON c.session_id = s.id
            WHERE s.id = ?
            """,
            (session_id,),
        ).fetchone()
        if sess is None:
            raise ServiceError(404, "NOT_FOUND", f"Session '{session_id}' not found.")

        old_state = {
            "status": sess["status"],
            "max_seats": sess["max_seats"],
            "token_ttl_seconds": sess["token_ttl_seconds"],
        }
        new_status = status if status is not None else sess["status"]
        new_seats = int(max_seats) if max_seats is not None else int(sess["max_seats"])
        new_ttl = int(token_ttl_seconds) if token_ttl_seconds is not None else int(sess["token_ttl_seconds"])

        if new_status not in ("scheduled", "live", "closed"):
            raise ServiceError(400, "VALIDATION_ERROR", "Invalid session status.")
        if new_seats < int(sess["checked_in_count"]):
            raise ServiceError(
                409,
                "CAPACITY_BELOW_CHECKINS",
                f"Cannot reduce capacity below current checked-in count ({sess['checked_in_count']}).",
            )
        if new_seats < 1 or new_seats > 500:
            raise ServiceError(400, "VALIDATION_ERROR", "Max seats must be between 1 and 500.")
        if new_ttl < 15 or new_ttl > 3600:
            raise ServiceError(400, "VALIDATION_ERROR", "Token TTL must be between 15 and 3600 seconds.")

        conn.execute(
            "UPDATE workshop_sessions SET status = ?, token_ttl_seconds = ? WHERE id = ?",
            (new_status, new_ttl, session_id),
        )
        conn.execute(
            "UPDATE capacities SET max_seats = ?, updated_at = ? WHERE session_id = ?",
            (new_seats, now_str, session_id),
        )
        new_state = {
            "status": new_status,
            "max_seats": new_seats,
            "token_ttl_seconds": new_ttl,
        }
        write_audit(
            conn,
            actor_id=actor["id"],
            actor_name=actor["display_name"],
            actor_role=actor["role"],
            action="SESSION_UPDATED",
            entity_type="session",
            entity_id=session_id,
            old_state=old_state,
            new_state=new_state,
            result="SUCCESS",
            detail=f"Updated {session_id}: status={new_status}, max_seats={new_seats}, ttl={new_ttl}s.",
            created_at=now_str,
        )
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    return {"id": session_id, **new_state}


def build_live_snapshot(
    conn: sqlite3.Connection,
    *,
    session_id: str | None = None,
    search: str = "",
    status_filter: str = "",
    audit_result: str = "",
) -> dict[str, Any]:
    """Return reconciled real-time attendance telemetry, codes, check-ins, and audit feed."""
    now = utc_now()
    now_str = utc_iso(now)

    # Mark visibly expired active tokens lazily on read? Keep reads side-effect free; compute effective status.
    event_row = conn.execute(
        """
        SELECT e.*, u.display_name AS organizer_name
        FROM events e
        JOIN users u ON u.id = e.organizer_id
        ORDER BY e.created_at ASC LIMIT 1
        """
    ).fetchone()

    sessions_rows = conn.execute(
        """
        SELECT s.id, s.event_id, s.title, s.room, s.instructor, s.starts_at, s.ends_at,
               s.status, s.token_ttl_seconds,
               c.max_seats,
               (SELECT COUNT(*) FROM checkins chk WHERE chk.session_id = s.id) AS verified_count,
               (SELECT COUNT(*) FROM participant_codes pc
                WHERE pc.session_id = s.id AND pc.status = 'active' AND pc.expires_at > ?) AS active_tokens_count
        FROM workshop_sessions s
        JOIN capacities c ON c.session_id = s.id
        ORDER BY CASE s.status WHEN 'live' THEN 0 WHEN 'scheduled' THEN 1 ELSE 2 END, s.id ASC
        """,
        (now_str,),
    ).fetchall()

    sessions = []
    total_checked_in = 0
    total_capacity = 0
    for row in sessions_rows:
        item = dict(row)
        verified = int(item["verified_count"])
        max_seats = int(item["max_seats"])
        item["remaining_seats"] = max(0, max_seats - verified)
        item["fill_pct"] = round((verified / max_seats) * 100, 1) if max_seats else 0.0
        total_checked_in += verified
        total_capacity += max_seats
        sessions.append(item)

    # Server-side filtered codes & check-ins
    code_where = ["1=1"]
    code_params: list[Any] = []
    if session_id:
        code_where.append("pc.session_id = ?")
        code_params.append(session_id)
    if search.strip():
        q = f"%{search.strip()}%"
        code_where.append("(pc.student_ref LIKE ? OR pc.display_alias LIKE ? OR pc.token_code LIKE ? OR pc.batch LIKE ?)")
        code_params.extend([q, q, q, q])
    if status_filter in ("active", "checked_in", "revoked", "expired"):
        if status_filter == "active":
            code_where.append("pc.status = 'active' AND pc.expires_at > ?")
            code_params.append(now_str)
        elif status_filter == "expired":
            code_where.append("(pc.status = 'expired' OR (pc.status = 'active' AND pc.expires_at <= ?))")
            code_params.append(now_str)
        else:
            code_where.append("pc.status = ?")
            code_params.append(status_filter)

    codes_rows = conn.execute(
        f"""
        SELECT pc.*, ws.title AS session_title
        FROM participant_codes pc
        JOIN workshop_sessions ws ON ws.id = pc.session_id
        WHERE {' AND '.join(code_where)}
        ORDER BY pc.issued_at DESC, pc.id DESC
        LIMIT 120
        """,
        code_params,
    ).fetchall()

    codes = []
    for row in codes_rows:
        item = dict(row)
        exp_dt = parse_utc(item["expires_at"])
        remaining_sec = int((exp_dt - now).total_seconds())
        if item["status"] == "active" and remaining_sec <= 0:
            item["effective_status"] = "expired"
            item["seconds_remaining"] = 0
        else:
            item["effective_status"] = item["status"]
            item["seconds_remaining"] = max(0, remaining_sec)
        codes.append(item)

    chk_where = ["1=1"]
    chk_params: list[Any] = []
    if session_id:
        chk_where.append("c.session_id = ?")
        chk_params.append(session_id)
    if search.strip():
        q = f"%{search.strip()}%"
        chk_where.append("(c.student_ref LIKE ? OR pc.display_alias LIKE ? OR pc.token_code LIKE ? OR c.kiosk_id LIKE ?)")
        chk_params.extend([q, q, q, q])

    checkins_rows = conn.execute(
        f"""
        SELECT c.id, c.session_id, ws.title AS session_title, c.student_ref,
               pc.display_alias, pc.batch, pc.token_code, c.kiosk_id,
               u.display_name AS checker_name, c.checked_in_at
        FROM checkins c
        JOIN participant_codes pc ON pc.id = c.participant_code_id
        JOIN workshop_sessions ws ON ws.id = c.session_id
        JOIN users u ON u.id = c.checked_in_by
        WHERE {' AND '.join(chk_where)}
        ORDER BY c.checked_in_at DESC, c.id DESC
        LIMIT 120
        """,
        chk_params,
    ).fetchall()

    audit_where = ["1=1"]
    audit_params: list[Any] = []
    if audit_result in ("SUCCESS", "REJECTED", "CONFLICT", "DENIED"):
        audit_where.append("result = ?")
        audit_params.append(audit_result)
    if search.strip():
        q = f"%{search.strip()}%"
        audit_where.append("(actor_name LIKE ? OR action LIKE ? OR entity_id LIKE ? OR detail LIKE ?)")
        audit_params.extend([q, q, q, q])

    audit_rows = conn.execute(
        f"""
        SELECT * FROM audit_entries
        WHERE {' AND '.join(audit_where)}
        ORDER BY id DESC
        LIMIT 40
        """,
        audit_params,
    ).fetchall()

    return {
        "server_time": now_str,
        "event": dict(event_row) if event_row else None,
        "totals": {
            "checked_in": total_checked_in,
            "capacity": total_capacity,
            "live_sessions": sum(1 for s in sessions if s["status"] == "live"),
        },
        "sessions": sessions,
        "codes": codes,
        "checkins": [dict(r) for r in checkins_rows],
        "audit_entries": [dict(r) for r in audit_rows],
    }
