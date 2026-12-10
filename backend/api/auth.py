"""Route autentikasi, sesi staf/admin, logout, dan bootstrap CSRF."""

from __future__ import annotations

import secrets
import time
from typing import Mapping

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session, url_for

from backend.errors import RequestValidationError
from backend.security import (
    LoginRateLimiter,
    _auth_version,
    _csrf_token,
    _password_matches,
    is_admin_host_request,
    public_portal_url,
    safe_next_path,
)
from backend.services.letter_service import _json_error
from backend.utils import _normalize_text

auth_bp = Blueprint("auth", __name__)


@auth_bp.get("/api/csrf")
def api_csrf():
    authenticated = bool(session.get("authenticated"))
    auth_enabled = bool(current_app.config["AUTH_ENABLED"])
    login_required = bool(auth_enabled and current_app.config["REQUIRE_LOGIN"])
    show_login_url = (
        auth_enabled
        and is_admin_host_request()
        and (login_required or authenticated)
    )
    return jsonify(
        {
            "csrf_token": _csrf_token(),
            "authenticated": authenticated,
            "auth_enabled": auth_enabled,
            "login_required": login_required,
            "login_url": url_for("auth.admin_login", next="/") if show_login_url else None,
            "role": session.get("role", "user") if authenticated else "user",
        }
    )


@auth_bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if current_app.extensions.get("admin_hosts") and not is_admin_host_request():
        return render_template("shared/error.html", message="Halaman tidak ditemukan", status=404), 404

    if not current_app.config["AUTH_ENABLED"]:
        return (
            redirect(url_for("public.index"))
            if request.method == "GET"
            else _json_error("Login admin belum dikonfigurasi; aplikasi berjalan local-only", 400)
        )

    if request.method == "GET":
        if session.get("authenticated"):
            return redirect(url_for("admin.dashboard"))
        notice = (
            "Sesi sebelumnya telah berakhir. Silakan masuk kembali."
            if request.args.get("notice") == "session_expired"
            else None
        )
        return render_template(
            "admin/login.html",
            error=None,
            notice=notice,
            next_path=safe_next_path(request.args.get("next"), ""),
            public_portal_url=public_portal_url(),
        )

    data = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(data, Mapping):
        raise RequestValidationError("Isi permintaan harus berupa object JSON", status_code=400)
    username = _normalize_text(data.get("username", ""))
    raw_password = data.get("password", "")
    password = "" if raw_password is None else str(raw_password)
    attempt_key = f"{request.remote_addr or 'unknown'}|{username[:80].casefold()}"
    rate_limiter: LoginRateLimiter = current_app.extensions["login_rate_limiter"]

    if rate_limiter.is_limited(attempt_key):
        message = "Terlalu banyak percobaan login. Tunggu sebelum mencoba kembali."
        if request.is_json:
            return _json_error(message, 429)
        return (
            render_template(
                "admin/login.html",
                error=message,
                notice=None,
                next_path=safe_next_path(request.form.get("next"), ""),
                public_portal_url=public_portal_url(),
            ),
            429,
        )

    auth_users: dict[str, dict[str, str]] = current_app.extensions["auth_users"]
    user = (
        auth_users.get(username.casefold())
        if len(username) <= 80 and len(password) <= 512
        else None
    )
    if user is None or not _password_matches(user, password):
        rate_limiter.record_failure(attempt_key)
        if request.is_json:
            return _json_error("Username atau password salah", 401)
        return (
            render_template(
                "admin/login.html",
                error="Username atau password salah.",
                notice=None,
                next_path=safe_next_path(request.form.get("next"), ""),
                public_portal_url=public_portal_url(),
            ),
            401,
        )

    rate_limiter.clear(attempt_key)
    session.clear()
    session.permanent = True
    session["authenticated"] = True
    session["username"] = user["username"]
    session["role"] = user["role"]
    session["auth_version"] = _auth_version(user)
    session["login_started_at"] = time.time()
    session["csrf_token"] = secrets.token_urlsafe(32)
    if request.is_json:
        return jsonify(
            {
                "ok": True,
                "csrf_token": session["csrf_token"],
                "username": user["username"],
                "role": user["role"],
            }
        )
    next_path = safe_next_path(request.form.get("next"), url_for("admin.dashboard"))
    return redirect(next_path)


@auth_bp.post("/logout")
def logout():
    session.clear()
    if request.is_json:
        return jsonify({"ok": True})
    if (
        request.form.get("next") == "login"
        and current_app.config["AUTH_ENABLED"]
        and is_admin_host_request()
    ):
        return redirect(url_for("auth.admin_login"))
    return redirect(public_portal_url() or url_for("public.index"))
