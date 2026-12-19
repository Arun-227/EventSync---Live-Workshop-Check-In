"""Authentication and server-side RBAC decorators for EventSync."""

from __future__ import annotations

from functools import wraps
from typing import Any, Callable

from flask import g, jsonify, redirect, render_template, request, session, url_for

from app.db import get_db, write_audit


def get_current_user() -> dict[str, Any] | None:
    """Load the authenticated user from session['user_id'] once per request."""
    if hasattr(g, "current_user"):
        return g.current_user
    user_id = session.get("user_id")
    if not user_id:
        g.current_user = None
        return None
    row = get_db().execute(
        "SELECT id, username, display_name, role, department, batch FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        session.clear()
        g.current_user = None
        return None
    g.current_user = dict(row)
    return g.current_user


def _is_api_request() -> bool:
    return request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json"


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Require an authenticated session; never rely on frontend hiding."""

    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        user = get_current_user()
        if user is None:
            if _is_api_request():
                return jsonify({"ok": False, "error": "Authentication required", "code": "UNAUTHORIZED"}), 401
            return redirect(url_for("web.login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def roles_required(*allowed_roles: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Enforce server-side role authorization and audit denied attempts."""

    def decorator(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            user = get_current_user()
            if user is None:
                if _is_api_request():
                    return jsonify({"ok": False, "error": "Authentication required", "code": "UNAUTHORIZED"}), 401
                return redirect(url_for("web.login", next=request.path))

            if user["role"] not in allowed_roles:
                conn = get_db()
                write_audit(
                    conn,
                    actor_id=user["id"],
                    actor_name=user["display_name"],
                    actor_role=user["role"],
                    action="UNAUTHORIZED_ACCESS",
                    entity_type="route",
                    entity_id=f"{request.method} {request.path}",
                    old_state={"required_roles": list(allowed_roles)},
                    new_state={"attempted_role": user["role"]},
                    result="DENIED",
                    detail=f"Blocked {user['role']} from {request.method} {request.path}",
                )
                if _is_api_request():
                    return (
                        jsonify(
                            {
                                "ok": False,
                                "error": f"Permission denied for role '{user['role']}'. Required: {', '.join(allowed_roles)}.",
                                "code": "FORBIDDEN",
                            }
                        ),
                        403,
                    )
                return (
                    render_template(
                        "errors/403.html",
                        user=user,
                        required_roles=allowed_roles,
                        attempted_path=request.path,
                    ),
                    403,
                )
            return view(*args, **kwargs)

        return wrapped

    return decorator
