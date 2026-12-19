"""Web views, REST endpoints, and SSE real-time stream for EventSync."""

from __future__ import annotations

import csv
import io
import uuid
from typing import Any

from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    stream_with_context,
    url_for,
)
from werkzeug.security import check_password_hash

from app.auth import get_current_user, login_required, roles_required
from app.db import get_db, utc_iso, write_audit
from app.realtime import broadcaster
from app.services import (
    ServiceError,
    build_live_snapshot,
    create_workshop_session,
    list_public_sessions,
    process_checkin,
    register_participant_token,
    register_student_for_event,
    revoke_code,
    update_workshop_session,
)

web_bp = Blueprint("web", __name__)


def _json_error(err: ServiceError) -> tuple[Response, int]:
    payload: dict[str, Any] = {"ok": False, "code": err.code, "error": err.message}
    if err.extra:
        payload.update(err.extra)
    return jsonify(payload), err.status_code


def _csv_safe(value: Any) -> str:
    text = str(value or "")
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


@web_bp.route("/healthz", methods=["GET"])
def healthz() -> Any:
    """Lightweight health check endpoint for Render."""
    get_db().execute("SELECT 1").fetchone()
    return jsonify({"ok": True, "status": "healthy", "server_time": utc_iso()}), 200


@web_bp.route("/login", methods=["GET", "POST"])
def login() -> Any:
    """Role-based sign-in and student event registration screen."""
    if get_current_user() is not None:
        return redirect(url_for("web.dashboard"))

    conn = get_db()
    error_msg: str | None = None
    active_tab = "signin" if request.args.get("tab") == "signin" else "register"

    if request.method == "POST":
        active_tab = "signin"
        username = (request.form.get("username") or "").strip().lower()
        password = request.form.get("password") or ""
        row = conn.execute(
            "SELECT * FROM users WHERE lower(username) = ?",
            (username,),
        ).fetchone()
        if row is None or not check_password_hash(row["password_hash"], password):
            write_audit(
                conn,
                actor_id=row["id"] if row else None,
                actor_name=username or "anonymous",
                actor_role="guest",
                action="LOGIN_FAILED",
                entity_type="user",
                entity_id=username or "unknown",
                old_state={"authenticated": False},
                new_state={"authenticated": False},
                result="DENIED",
                detail=f"Failed login attempt for username '{username}'.",
            )
            error_msg = "Invalid username or password."
        else:
            session.clear()
            session["user_id"] = row["id"]
            session.permanent = True
            write_audit(
                conn,
                actor_id=row["id"],
                actor_name=row["display_name"],
                actor_role=row["role"],
                action="LOGIN_SUCCESS",
                entity_type="user",
                entity_id=row["id"],
                old_state={"authenticated": False},
                new_state={"authenticated": True, "role": row["role"]},
                result="SUCCESS",
                detail=f"{row['display_name']} signed in as {row['role']}.",
            )
            next_url = request.args.get("next") or ""
            if not next_url.startswith("/") or next_url.startswith("//"):
                next_url = url_for("web.dashboard")
            return redirect(next_url)

    return render_template(
        "login.html",
        error_msg=error_msg,
        reg_error=None,
        reg_form={},
        active_tab=active_tab,
        public_sessions=list_public_sessions(conn),
    )


@web_bp.route("/register", methods=["GET"])
def register_page() -> Any:
    """Direct shortcut to the student event registration tab on /login."""
    if get_current_user() is not None:
        return redirect(url_for("web.dashboard"))
    return render_template(
        "login.html",
        error_msg=None,
        reg_error=None,
        reg_form={},
        active_tab="register",
        public_sessions=list_public_sessions(get_db()),
    )


@web_bp.route("/register-student", methods=["POST"])
def register_student() -> Any:
    """Self-register a student participant for an event session and issue a check-in pass."""
    if get_current_user() is not None:
        return redirect(url_for("web.dashboard"))

    conn = get_db()
    form_data = {
        "display_name": (request.form.get("display_name") or "").strip(),
        "student_ref": (request.form.get("student_ref") or "").strip().upper(),
        "department": (request.form.get("department") or "").strip(),
        "batch": (request.form.get("batch") or "").strip(),
        "username": (request.form.get("username") or "").strip().lower(),
        "session_id": (request.form.get("session_id") or "").strip(),
    }
    password = request.form.get("password") or ""

    try:
        created = register_student_for_event(
            conn,
            username=form_data["username"],
            password=password,
            display_name=form_data["display_name"],
            student_ref=form_data["student_ref"],
            department=form_data["department"],
            batch=form_data["batch"],
            session_id=form_data["session_id"],
        )
    except ServiceError as err:
        return (
            render_template(
                "login.html",
                error_msg=None,
                reg_error=err.message,
                reg_form=form_data,
                active_tab="register",
                public_sessions=list_public_sessions(conn),
            ),
            err.status_code,
        )

    session.clear()
    session["user_id"] = created["user"]["id"]
    session.permanent = True
    broadcaster.publish(
        "state_changed",
        {
            "reason": "STUDENT_REGISTERED",
            "session_id": created["code"]["session_id"],
            "code_id": created["code"]["id"],
        },
    )
    flash(
        f"Registered for {created['code']['session_title']}! Your check-in pass is {created['code']['token_code']} (valid {created['code']['ttl_seconds']}s).",
        "info",
    )
    return redirect(url_for("web.dashboard"))


@web_bp.route("/logout", methods=["POST"])
@login_required
def logout() -> Any:
    """Clear session and redirect to login."""
    user = get_current_user()
    if user:
        write_audit(
            get_db(),
            actor_id=user["id"],
            actor_name=user["display_name"],
            actor_role=user["role"],
            action="LOGOUT",
            entity_type="user",
            entity_id=user["id"],
            old_state={"authenticated": True},
            new_state={"authenticated": False},
            result="SUCCESS",
            detail=f"{user['display_name']} signed out.",
        )
    session.clear()
    flash("Signed out safely.", "info")
    return redirect(url_for("web.login"))


@web_bp.route("/")
@login_required
def dashboard() -> Any:
    """Main EventSync live check-in & workshop command desk."""
    user = get_current_user()
    session_id = (request.args.get("session_id") or "").strip() or None
    search = (request.args.get("q") or "").strip()
    status_filter = (request.args.get("status") or "").strip()
    audit_result = (request.args.get("audit_result") or "").strip()

    snapshot = build_live_snapshot(
        get_db(),
        session_id=session_id,
        search=search,
        status_filter=status_filter,
        audit_result=audit_result,
    )
    return render_template(
        "dashboard.html",
        user=user,
        snapshot=snapshot,
        filters={
            "session_id": session_id or "",
            "q": search,
            "status": status_filter,
            "audit_result": audit_result,
        },
        active_page="desk",
    )


@web_bp.route("/audit")
@login_required
def audit_ledger() -> Any:
    """Dedicated server-filtered Audit & State-Transition Ledger view."""
    user = get_current_user()
    search = (request.args.get("q") or "").strip()
    audit_result = (request.args.get("audit_result") or "").strip()
    snapshot = build_live_snapshot(
        get_db(),
        search=search,
        audit_result=audit_result,
    )
    return render_template(
        "audit.html",
        user=user,
        snapshot=snapshot,
        filters={"q": search, "audit_result": audit_result},
        active_page="audit",
    )


@web_bp.route("/api/live-summary", methods=["GET"])
@login_required
def api_live_summary() -> Any:
    """Server-filtered live telemetry snapshot (used for initial sync, filters, and SSE reconnect)."""
    session_id = (request.args.get("session_id") or "").strip() or None
    search = (request.args.get("q") or "").strip()
    status_filter = (request.args.get("status") or "").strip()
    audit_result = (request.args.get("audit_result") or "").strip()
    snapshot = build_live_snapshot(
        get_db(),
        session_id=session_id,
        search=search,
        status_filter=status_filter,
        audit_result=audit_result,
    )
    return jsonify({"ok": True, **snapshot})


@web_bp.route("/api/stream", methods=["GET"])
@login_required
def api_stream() -> Response:
    """Server-Sent Events stream pushing committed check-in, token, and capacity updates."""
    client_queue = broadcaster.subscribe()
    return Response(
        stream_with_context(broadcaster.stream(client_queue)),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@web_bp.route("/api/register", methods=["POST"])
@login_required
def api_register() -> Any:
    """Register a participant for a session and issue a short-lived check-in token."""
    user = get_current_user()
    assert user is not None
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        issued = register_participant_token(
            get_db(),
            actor=user,
            session_id=data.get("session_id", ""),
            student_ref=data.get("student_ref", ""),
            display_alias=data.get("display_alias", ""),
            batch=data.get("batch", ""),
        )
    except ServiceError as err:
        return _json_error(err)

    broadcaster.publish(
        "state_changed",
        {"reason": "TOKEN_ISSUED", "session_id": issued["session_id"], "code_id": issued["id"]},
    )
    return jsonify({"ok": True, "code": issued, "server_time": utc_iso()}), 201


@web_bp.route("/api/checkin", methods=["POST"])
@roles_required("volunteer", "organizer")
def api_checkin() -> Any:
    """Validate and atomically record a participant check-in (Volunteer or Organizer only)."""
    user = get_current_user()
    assert user is not None
    data = request.get_json(silent=True) or request.form.to_dict()
    idem_key = (data.get("idempotency_key") or "").strip() or f"srv-{uuid.uuid4().hex}"
    kiosk_id = (data.get("kiosk_id") or "").strip() or (
        "KIOSK-ARUN" if user["role"] == "organizer" else user["username"].upper()
    )
    try:
        result = process_checkin(
            get_db(),
            actor=user,
            session_id=data.get("session_id", ""),
            token_code=data.get("token_code", ""),
            kiosk_id=kiosk_id,
            idempotency_key=idem_key,
        )
    except ServiceError as err:
        broadcaster.publish(
            "state_changed",
            {"reason": err.code, "session_id": data.get("session_id", "")},
        )
        return _json_error(err)

    if not result["idempotent_replay"]:
        broadcaster.publish(
            "state_changed",
            {
                "reason": "CHECKIN_ACCEPTED",
                "session_id": result["checkin"]["session_id"],
                "checkin_id": result["checkin"]["id"],
            },
        )
    return jsonify({"ok": True, **result, "server_time": utc_iso()}), 200


@web_bp.route("/api/codes/<code_id>/revoke", methods=["POST"])
@roles_required("organizer")
def api_revoke_code(code_id: str) -> Any:
    """Revoke an active check-in token (Organizer only)."""
    user = get_current_user()
    assert user is not None
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "Revoked from command desk").strip()[:120]
    try:
        revoked = revoke_code(get_db(), actor=user, code_id=code_id, reason=reason)
    except ServiceError as err:
        return _json_error(err)

    broadcaster.publish("state_changed", {"reason": "TOKEN_REVOKED", "code_id": code_id})
    return jsonify({"ok": True, "code": revoked, "server_time": utc_iso()}), 200


@web_bp.route("/api/sessions", methods=["GET", "POST"])
@login_required
def api_sessions() -> Any:
    """List sessions or create a new workshop session (POST restricted to Organizer)."""
    if request.method == "GET":
        snap = build_live_snapshot(get_db())
        return jsonify({"ok": True, "sessions": snap["sessions"], "server_time": snap["server_time"]})

    user = get_current_user()
    assert user is not None
    if user["role"] != "organizer":
        write_audit(
            get_db(),
            actor_id=user["id"],
            actor_name=user["display_name"],
            actor_role=user["role"],
            action="UNAUTHORIZED_ACCESS",
            entity_type="route",
            entity_id="POST /api/sessions",
            old_state={"required_roles": ["organizer"]},
            new_state={"attempted_role": user["role"]},
            result="DENIED",
            detail=f"Blocked {user['role']} from creating workshop session.",
        )
        return jsonify({"ok": False, "code": "FORBIDDEN", "error": "Only the Event Organizer can create sessions."}), 403

    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        max_seats = int(data.get("max_seats", 20))
        ttl = int(data.get("token_ttl_seconds", 120))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "code": "VALIDATION_ERROR", "error": "Capacity and TTL must be integers."}), 400

    try:
        created = create_workshop_session(
            get_db(),
            actor=user,
            event_id=(data.get("event_id") or "EVT-2026-01").strip(),
            title=data.get("title", ""),
            room=data.get("room", ""),
            instructor=data.get("instructor", ""),
            max_seats=max_seats,
            token_ttl_seconds=ttl,
            status=(data.get("status") or "live").strip(),
        )
    except ServiceError as err:
        return _json_error(err)

    broadcaster.publish("state_changed", {"reason": "SESSION_CREATED", "session_id": created["id"]})
    return jsonify({"ok": True, "session": created, "server_time": utc_iso()}), 201


@web_bp.route("/api/sessions/<session_id>", methods=["PATCH"])
@roles_required("organizer")
def api_update_session(session_id: str) -> Any:
    """Update session status, capacity, or token TTL (Organizer only)."""
    user = get_current_user()
    assert user is not None
    data = request.get_json(silent=True) or {}
    try:
        max_seats = int(data["max_seats"]) if "max_seats" in data and data["max_seats"] is not None else None
        ttl = (
            int(data["token_ttl_seconds"])
            if "token_ttl_seconds" in data and data["token_ttl_seconds"] is not None
            else None
        )
    except (TypeError, ValueError):
        return jsonify({"ok": False, "code": "VALIDATION_ERROR", "error": "Numeric fields must be integers."}), 400

    try:
        updated = update_workshop_session(
            get_db(),
            actor=user,
            session_id=session_id,
            status=data.get("status"),
            max_seats=max_seats,
            token_ttl_seconds=ttl,
        )
    except ServiceError as err:
        return _json_error(err)

    broadcaster.publish("state_changed", {"reason": "SESSION_UPDATED", "session_id": session_id})
    return jsonify({"ok": True, "session": updated, "server_time": utc_iso()}), 200


@web_bp.route("/api/export/checkins.csv", methods=["GET"])
@roles_required("organizer")
def export_checkins_csv() -> Response:
    """Download sanitized attendance CSV (Organizer only; contains no PII)."""
    user = get_current_user()
    assert user is not None
    session_id = (request.args.get("session_id") or "").strip() or None
    snapshot = build_live_snapshot(get_db(), session_id=session_id)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["CheckIn ID", "Session ID", "Session Title", "Student Ref", "Display Alias", "Batch", "Token", "Kiosk", "Checked In By", "Timestamp UTC"])
    for row in snapshot["checkins"]:
        writer.writerow(
            [
                _csv_safe(row["id"]),
                _csv_safe(row["session_id"]),
                _csv_safe(row["session_title"]),
                _csv_safe(row["student_ref"]),
                _csv_safe(row["display_alias"]),
                _csv_safe(row["batch"]),
                _csv_safe(row["token_code"]),
                _csv_safe(row["kiosk_id"]),
                _csv_safe(row["checker_name"]),
                _csv_safe(row["checked_in_at"]),
            ]
        )

    write_audit(
        get_db(),
        actor_id=user["id"],
        actor_name=user["display_name"],
        actor_role=user["role"],
        action="ATTENDANCE_EXPORTED",
        entity_type="export",
        entity_id=session_id or "ALL_SESSIONS",
        old_state={"format": "csv"},
        new_state={"rows": len(snapshot["checkins"])},
        result="SUCCESS",
        detail=f"Exported {len(snapshot['checkins'])} anonymized attendance rows.",
    )
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=eventsync_attendance.csv"},
    )
