"""Factory Flask, konfigurasi middleware, error handler, dan registrasi blueprint."""

from __future__ import annotations

import hmac
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, cast

from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from backend.api import admin_bp, auth_bp, public_bp, system_bp
from backend.api.admin import register_admin_api_aliases
from .config import (
    ARCHIVE_CODE_RE,
    AUTO_NUMBER_PREVIEW,
    BASE_DIR,
    CUSTOM_NUMBER_RE,
    DATA_DIR,
    DATA_ROOT,
    DB_PATH,
    MAX_TEMPLATE_BYTES,
    PROJECT_ROOT,
    TEMPLATE_DIR,
    TEMPLATE_ROOT,
    UNRESOLVED_TOKEN_RE,
    WIB,
    _env_bool,
)
from .database import POSTGRES_ERROR, init_db, verify_postgres_runtime
from .errors import DataValidationError, RequestValidationError
from .registry import JENIS_SURAT
from .repositories.template_repository import (
    custom_templates_fingerprint,
    load_custom_templates,
    load_custom_templates_fingerprint,
)
from .security import (
    LoginRateLimiter,
    _auth_version,
    _csrf_token,
    _is_loopback_address,
    _is_loopback_bind,
    _load_auth_users,
    _parse_host_list,
    is_admin_host_request,
    is_api_request,
    public_portal_url,
    safe_next_path,
)
from .services.letter_service import _json_error, get_surat_context
from .services.master_data_service import _load_master_state, _validate_templates, validate_master_data
from .services.rendering_service import _check_rendered_docx, _render_letter
from .utils import _normalize_text, format_tanggal_indo


def _environment_integer(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except ValueError as exc:
        raise DataValidationError(f"{name} harus berupa bilangan bulat") from exc


def _validate_app_configuration(app: Flask, is_vercel: bool) -> tuple[set[str], set[str]]:
    if is_vercel and not str(app.config["DATABASE"]).startswith(("postgresql://", "postgres://")):
        raise DataValidationError(
            "DATABASE_URL PostgreSQL wajib diatur pada Vercel; database demo sementara tidak didukung"
        )

    admin_hosts = _parse_host_list(app.config.get("ADMIN_HOSTS"))
    public_hosts = _parse_host_list(app.config.get("PUBLIC_HOSTS"))
    public_url = str(app.config.get("PUBLIC_URL") or "").strip()
    if public_url and not public_url.startswith(("https://", "http://")):
        raise DataValidationError("ESURAT_PUBLIC_URL harus diawali http:// atau https://")
    app.config["PUBLIC_URL"] = public_url

    auth_users = _load_auth_users(app.config)
    if app.config.get("AUTH_ENABLED") is None:
        app.config["AUTH_ENABLED"] = bool(auth_users)
    if app.config["AUTH_ENABLED"] and not auth_users:
        raise DataValidationError("AUTH_ENABLED memerlukan setidaknya satu akun aktif")
    if is_vercel and not app.config["AUTH_ENABLED"]:
        raise DataValidationError("Akun admin wajib dikonfigurasi pada deployment Vercel")

    stable_secret_required = bool(app.config["AUTH_ENABLED"] or is_vercel)
    if stable_secret_required and not app.config.get("SECRET_KEY"):
        raise DataValidationError(
            "ESURAT_SECRET_KEY wajib diatur untuk autentikasi atau deployment publik/serverless"
        )
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = secrets.token_hex(32)
    if app.config["AUTH_ENABLED"] and app.config.get("TRUST_PROXY"):
        app.wsgi_app = cast(Any, ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1))
    if not app.config["AUTH_ENABLED"] and not _is_loopback_bind(str(app.config["BIND_HOST"])):
        raise DataValidationError("Aplikasi tanpa autentikasi hanya boleh bind ke loopback")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", str(app.config["NUMBER_SUFFIX"])):
        raise DataValidationError("ESURAT_NUMBER_SUFFIX harus 1-20 karakter huruf/angka/_/-")
    if not 1 <= int(app.config["SERVER_THREADS"]) <= 32:
        raise DataValidationError("ESURAT_THREADS harus berada pada rentang 1-32")
    if not 3600 <= app.permanent_session_lifetime.total_seconds() <= 24 * 3600:
        raise DataValidationError("ESURAT_SESSION_HOURS harus berada pada rentang 1-24")
    if not 1 <= int(app.config["LOGIN_MAX_ATTEMPTS"]) <= 20:
        raise DataValidationError("ESURAT_LOGIN_MAX_ATTEMPTS harus berada pada rentang 1-20")
    if not 60 <= int(app.config["LOGIN_WINDOW_SECONDS"]) <= 3600:
        raise DataValidationError("ESURAT_LOGIN_WINDOW_SECONDS harus 60-3600 detik")

    app.extensions["auth_users"] = auth_users
    app.extensions["admin_hosts"] = admin_hosts
    app.extensions["public_hosts"] = public_hosts
    return admin_hosts, public_hosts


def create_app(config: Mapping[str, Any] | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(PROJECT_ROOT / "frontend" / "templates"),
        static_folder=str(PROJECT_ROOT / "frontend" / "static"),
    )
    app.config.from_mapping(
        DATA_DIR=DATA_DIR,
        TEMPLATE_DIR=TEMPLATE_DIR,
        DATABASE=os.getenv("DATABASE_URL", str(DB_PATH)),
        MAX_CONTENT_LENGTH=MAX_TEMPLATE_BYTES + 128 * 1024,
        NOW_FUNC=lambda: datetime.now(WIB),
        KEPSEK_NIP=os.getenv("ESURAT_KEPSEK_NIP", ""),
        AUTH_USERNAME=os.getenv("ESURAT_USERNAME", ""),
        AUTH_PASSWORD=os.getenv("ESURAT_PASSWORD", ""),
        AUTH_PASSWORD_HASH=os.getenv("ESURAT_PASSWORD_HASH", ""),
        AUTH_USERS_FILE=os.getenv("ESURAT_USERS_FILE", ""),
        AUTH_DEFAULT_ROLE=os.getenv("ESURAT_DEFAULT_ROLE", "admin"),
        AUTH_ENABLED=None,
        REQUIRE_LOGIN=_env_bool("ESURAT_REQUIRE_LOGIN", False),
        BIND_HOST=os.getenv("ESURAT_HOST", "127.0.0.1"),
        BIND_PORT=_environment_integer("ESURAT_PORT", 5000),
        SERVER_THREADS=_environment_integer("ESURAT_THREADS", 4),
        NUMBER_SUFFIX=os.getenv("ESURAT_NUMBER_SUFFIX", "SMADA"),
        SECRET_KEY=os.getenv("ESURAT_SECRET_KEY", ""),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=_env_bool("ESURAT_HTTPS", False),
        PERMANENT_SESSION_LIFETIME=timedelta(
            hours=_environment_integer("ESURAT_SESSION_HOURS", 8)
        ),
        SESSION_REFRESH_EACH_REQUEST=True,
        LOGIN_MAX_ATTEMPTS=_environment_integer("ESURAT_LOGIN_MAX_ATTEMPTS", 5),
        LOGIN_WINDOW_SECONDS=_environment_integer("ESURAT_LOGIN_WINDOW_SECONDS", 900),
        ADMIN_HOSTS=os.getenv("ESURAT_ADMIN_HOSTS", ""),
        PUBLIC_HOSTS=os.getenv("ESURAT_PUBLIC_HOSTS", ""),
        PUBLIC_URL=os.getenv("ESURAT_PUBLIC_URL", ""),
        TRUST_PROXY=_env_bool("ESURAT_TRUST_PROXY", bool(os.getenv("VERCEL"))),
        AUTO_MIGRATE_DATABASE=_env_bool("ESURAT_AUTO_MIGRATE_DATABASE", False),
        INIT_DB_ON_CREATE=False,
    )
    if config:
        app.config.update(config)

    is_vercel = bool(os.getenv("VERCEL") and not app.config.get("TESTING"))
    app.config["VERCEL_DEMO"] = False
    _validate_app_configuration(app, is_vercel)

    state = _load_master_state(app)
    app.extensions["esurat_data"] = state
    builtin_template_hashes = _validate_templates(Path(app.config["TEMPLATE_DIR"]))
    app.extensions["builtin_template_hashes"] = builtin_template_hashes
    app.extensions["template_hashes"] = dict(builtin_template_hashes)
    app.extensions["letter_registry"] = dict(JENIS_SURAT)
    app.extensions["login_rate_limiter"] = LoginRateLimiter(
        int(app.config["LOGIN_MAX_ATTEMPTS"]),
        int(app.config["LOGIN_WINDOW_SECONDS"]),
    )

    cast(dict[str, Any], app.jinja_env.globals)["csrf_token"] = _csrf_token
    cast(dict[str, Any], app.jinja_env.globals)["login_required"] = bool(
        app.config["AUTH_ENABLED"] and app.config["REQUIRE_LOGIN"]
    )
    cast(dict[str, Any], app.jinja_env.globals)["session_hours"] = int(
        app.permanent_session_lifetime.total_seconds() / 3600
    )

    database_lock = threading.Lock()
    app.extensions["database_initialized"] = False

    def refresh_custom_templates() -> None:
        registry = dict(JENIS_SURAT)
        custom_templates = load_custom_templates(app.config["DATABASE"])
        registry.update(custom_templates)
        hashes = dict(app.extensions["builtin_template_hashes"])
        hashes.update(
            {key: str(info["template_hash"]) for key, info in custom_templates.items()}
        )
        app.extensions["letter_registry"] = registry
        app.extensions["template_hashes"] = hashes
        app.extensions["custom_template_fingerprint"] = custom_templates_fingerprint(
            custom_templates
        )

    def refresh_custom_templates_if_changed() -> None:
        # Query ini hanya membaca metadata (tanpa blob) dan diperlukan agar
        # instance lain melihat perubahan template tanpa restart. Cache lokal
        # sengaja tidak dipakai: deployment multi-instance harus tetap konsisten.
        database = app.config["DATABASE"]
        fingerprint = load_custom_templates_fingerprint(database)
        if fingerprint == app.extensions.get("custom_template_fingerprint"):
            return
        with database_lock:
            if fingerprint != app.extensions.get("custom_template_fingerprint"):
                refresh_custom_templates()

    def ensure_database_initialized() -> None:
        if app.extensions["database_initialized"]:
            return
        with database_lock:
            if not app.extensions["database_initialized"]:
                database = app.config["DATABASE"]
                if str(database).startswith(("postgresql://", "postgres://")) and not app.config["AUTO_MIGRATE_DATABASE"]:
                    verify_postgres_runtime(str(database))
                else:
                    init_db(database)
                refresh_custom_templates()
                app.extensions["database_initialized"] = True

    app.extensions["refresh_custom_templates"] = refresh_custom_templates
    app.extensions["ensure_database"] = ensure_database_initialized
    if app.config["INIT_DB_ON_CREATE"]:
        ensure_database_initialized()

    def error_response(message: str, status: int, field_errors=None):
        if is_api_request():
            return _json_error(message, status, field_errors)
        return render_template("shared/error.html", message=message, status=status), status

    def csrf_failure_response(endpoint: str):
        message = "Sesi keamanan telah diperbarui. Silakan ulangi tindakan Anda."
        if endpoint == "auth.logout" and not request.is_json:
            session.clear()
            if app.config["AUTH_ENABLED"] and is_admin_host_request():
                return redirect(url_for("auth.admin_login", notice="session_expired"), code=303)
            return redirect(public_portal_url() or url_for("public.index"), code=303)

        browser_form_targets = {
            "admin.template_upload": "admin.templates",
            "admin.template_delete": "admin.templates",
            "admin.template_activate": "admin.templates",
            "admin.history_cancel": "admin.history",
        }
        if not request.is_json and endpoint == "auth.admin_login":
            session["csrf_token"] = secrets.token_urlsafe(32)
            return (
                render_template(
                    "admin/login.html",
                    error=message,
                    notice=None,
                    next_path=safe_next_path(request.form.get("next"), ""),
                    public_portal_url=public_portal_url(),
                ),
                403,
            )
        if not request.is_json and endpoint in browser_form_targets:
            session["csrf_token"] = secrets.token_urlsafe(32)
            return redirect(
                url_for(browser_form_targets[endpoint], error=message),
                code=303,
            )
        return jsonify(
            {
                "error": "Token CSRF tidak valid atau kedaluwarsa",
                "code": "csrf_invalid",
            }
        ), 403

    @app.before_request
    def enforce_access_and_csrf():
        endpoint = request.endpoint or ""
        auth_users = app.extensions["auth_users"]
        if app.config["AUTH_ENABLED"] and session.get("authenticated"):
            session_username = _normalize_text(session.get("username", ""))
            configured_user = auth_users.get(session_username.casefold())
            if (
                configured_user is None
                or session.get("role") != configured_user.get("role")
                or session.get("auth_version") != _auth_version(configured_user)
                or not isinstance(session.get("login_started_at"), (int, float))
                or time.time() - session.get("login_started_at", 0)
                >= app.permanent_session_lifetime.total_seconds()
            ):
                session.clear()

        if not app.config["AUTH_ENABLED"] and not _is_loopback_address(request.remote_addr):
            return _json_error("Akses tanpa autentikasi hanya diizinkan dari komputer lokal", 403)

        authenticated = bool(session.get("authenticated"))
        exempt_endpoints = {
            "auth.admin_login",
            "auth.api_csrf",
            "auth.logout",
            "static",
            "system.healthz",
            "system.favicon",
            "system.robots_txt",
        }
        if (
            app.config["AUTH_ENABLED"]
            and app.config["REQUIRE_LOGIN"]
            and not authenticated
            and endpoint not in exempt_endpoints
        ):
            if request.method == "GET" and not is_api_request():
                return redirect(url_for("auth.admin_login", next=request.full_path.rstrip("?")))
            return jsonify(
                {
                    "error": "Sesi telah berakhir atau Anda belum masuk. Silakan login kembali.",
                    "code": "auth_required",
                    "login_url": url_for("auth.admin_login", next="/"),
                }
            ), 401

        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            supplied = (
                request.headers.get("X-CSRF-Token", "")
                or request.headers.get("X-CSRFToken", "")
                or request.form.get("_csrf_token")
                or request.form.get("csrf_token")
            )
            expected = session.get("csrf_token", "")
            if (
                not supplied
                or not expected
                or not isinstance(supplied, str)
                or not isinstance(expected, str)
                or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
            ):
                return csrf_failure_response(endpoint)

        if endpoint in exempt_endpoints:
            if endpoint == "system.healthz":
                ensure_database_initialized()
            return None

        ensure_database_initialized()
        if endpoint != "static":
            refresh_custom_templates_if_changed()
        return None

    @app.after_request
    def add_security_headers(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store, max-age=0"
            response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'; "
            "img-src 'self' data:; "
            "script-src 'self'; "
            "style-src 'self'; "
            "font-src 'self'"
        )
        if request.is_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @app.errorhandler(RequestValidationError)
    def handle_validation_error(exc: RequestValidationError):
        return error_response(exc.message, exc.status_code, exc.field_errors)

    @app.errorhandler(413)
    def handle_too_large(_exc):
        return error_response("Ukuran berkas melebihi batas aplikasi. Gunakan DOCX maksimal 4 MB.", 413)

    @app.errorhandler(sqlite3.Error)
    def handle_database_error(exc: Exception):
        app.logger.exception("Kesalahan database", exc_info=exc)
        return error_response(
            "Database belum dapat diakses. Coba lagi atau hubungi administrator.", 503
        )

    if POSTGRES_ERROR is not None:
        app.register_error_handler(POSTGRES_ERROR, handle_database_error)

    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        return error_response(
            "Halaman tidak ditemukan" if exc.code == 404 else "Permintaan tidak dapat diproses",
            exc.code or 500,
        )

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc: Exception):
        app.logger.exception("Kesalahan aplikasi tidak terduga", exc_info=exc)
        return error_response(
            "Terjadi kesalahan internal. Silakan coba lagi atau hubungi administrator.", 500
        )

    app.register_blueprint(system_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(public_bp)
    app.register_blueprint(admin_bp)
    register_admin_api_aliases(app)
    return app


def run(app_instance: Flask | None = None) -> None:
    """Jalankan server Waitress; ``app.py`` memasok instance WSGI produksi."""

    logging.basicConfig(level=logging.INFO)
    web_app = app_instance or create_app()
    web_app.extensions["ensure_database"]()
    from waitress import serve

    web_app.logger.info(
        "E-Surat berjalan di http://%s:%s (auth=%s)",
        web_app.config["BIND_HOST"],
        web_app.config["BIND_PORT"],
        "aktif" if web_app.config["AUTH_ENABLED"] else "local-only",
    )
    serve(
        web_app,
        host=str(web_app.config["BIND_HOST"]),
        port=int(web_app.config["BIND_PORT"]),
        threads=int(web_app.config["SERVER_THREADS"]),
        clear_untrusted_proxy_headers=True,
    )
