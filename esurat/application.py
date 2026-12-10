"""Factory, route, dan facade kompatibilitas E-Surat SMADA."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, cast

from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

from .config import (
    ARCHIVE_CODE_RE,
    AUTO_NUMBER_PREVIEW,
    BASE_DIR,
    CUSTOM_NUMBER_RE,
    DATE_RE,
    DATA_DIR,
    DATA_ROOT,
    DB_PATH,
    MAX_QUERY_LENGTH,
    MAX_TEMPLATE_BYTES,
    PROJECT_ROOT,
    TEMPLATE_DIR,
    TEMPLATE_KEY_RE,
    TEMPLATE_ROOT,
    UNRESOLVED_TOKEN_RE,
    WIB,
    _env_bool,
)
from .database import (
    DATABASE_ERRORS,
    POSTGRES_ERROR,
    _cancel_letter,
    _connect_db,
    _is_postgres,
    _mark_letter_status,
    _reserve_letter,
    _sql,
    _table,
    activate_custom_template,
    custom_templates_fingerprint,
    delete_custom_template,
    init_db,
    load_custom_template_blob,
    load_custom_templates,
    load_custom_templates_fingerprint,
    load_inactive_custom_templates,
    save_custom_template,
    verify_postgres_runtime,
)
from .errors import DataValidationError, RequestValidationError
from .archive_service import document_response, load_document, store_generated_document
from .history_repository import (
    load_archive_file_ids,
    load_history_export,
    load_history_page as query_history_page,
)
from .letters import (
    _json_error,
    _public_info,
    _public_person,
    _request_value,
    _validate_request,
    get_surat_context,
)
from .master_data import _load_master_state, _validate_templates, validate_master_data
from .pdf_rendering import render_pdf_from_docx
from .registry import JENIS_SURAT
from .rendering import _check_rendered_docx, _render_letter
from .security import (
    _auth_version,
    _csrf_token,
    _is_loopback_address,
    _is_loopback_bind,
    _load_auth_users,
    _parse_host_list,
    _password_matches,
    _request_hostname,
    USERNAME_RE,
)
from .template_management import validate_custom_template
from .utils import _normalize_text, _now, _validate_safe_text, format_tanggal_indo


def _environment_integer(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except ValueError as exc:
        raise DataValidationError(f"{name} harus berupa bilangan bulat") from exc


def create_app(config: Mapping[str, Any] | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(PROJECT_ROOT / "templates"),
        static_folder=str(PROJECT_ROOT / "static"),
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
    if is_vercel and not _is_postgres(app.config["DATABASE"]):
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
        # Aman untuk satu proses local-only; deployment publik/auth wajib memberi secret stabil.
        app.config["SECRET_KEY"] = secrets.token_hex(32)
    if app.config["AUTH_ENABLED"] and app.config.get("TRUST_PROXY"):
        app.wsgi_app = cast(Any, ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1))
    if (
        not app.config["AUTH_ENABLED"]
        and not _is_loopback_bind(str(app.config["BIND_HOST"]))
    ):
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

    state = _load_master_state(app)
    app.extensions["esurat_data"] = state
    app.extensions["auth_users"] = auth_users
    builtin_template_hashes = _validate_templates(Path(app.config["TEMPLATE_DIR"]))
    app.extensions["builtin_template_hashes"] = builtin_template_hashes
    app.extensions["template_hashes"] = dict(builtin_template_hashes)
    app.extensions["letter_registry"] = dict(JENIS_SURAT)
    cast(dict[str, Any], app.jinja_env.globals)["csrf_token"] = _csrf_token
    cast(dict[str, Any], app.jinja_env.globals)["login_required"] = bool(
        app.config["AUTH_ENABLED"] and app.config["REQUIRE_LOGIN"]
    )
    cast(dict[str, Any], app.jinja_env.globals)["session_hours"] = int(
        app.permanent_session_lifetime.total_seconds() / 3600
    )
    database_lock = threading.Lock()
    login_attempts: dict[str, deque[float]] = defaultdict(deque)
    login_attempts_lock = threading.Lock()
    app.extensions["database_initialized"] = False

    def is_admin_host_request() -> bool:
        if not admin_hosts:
            return True
        return _request_hostname(request.host) in admin_hosts

    def is_public_host_request() -> bool:
        host = _request_hostname(request.host)
        if public_hosts:
            return host in public_hosts
        if admin_hosts and host in admin_hosts:
            return False
        return True

    def public_portal_url() -> str:
        configured = str(app.config.get("PUBLIC_URL") or "").strip()
        if configured:
            return configured
        if is_public_host_request():
            return url_for("index")
        return ""

    def safe_next_path(raw_next: str | None, fallback: str | None = None) -> str:
        target = (raw_next or "").strip()
        default_target = fallback or url_for("admin_dashboard")
        if (
            not target.startswith("/")
            or target.startswith("//")
            or "\\" in target
            or any(ord(char) < 32 for char in target)
            or target.split("?", 1)[0] == "/admin/login"
        ):
            return default_target
        return target

    def csrf_failure_response(endpoint: str):
        """Keep API errors machine-readable and browser form failures user-friendly."""

        message = "Sesi keamanan telah diperbarui. Silakan ulangi tindakan Anda."
        if endpoint == "logout" and not request.is_json:
            session.clear()
            if app.config["AUTH_ENABLED"] and is_admin_host_request():
                return redirect(url_for("admin_login", notice="session_expired"), code=303)
            return redirect(public_portal_url() or url_for("index"), code=303)

        browser_form_targets = {
            "admin_template_upload": "admin_templates",
            "admin_template_delete": "admin_templates",
            "admin_template_activate": "admin_templates",
            "admin_history_cancel": "admin_history",
        }
        if not request.is_json and endpoint == "admin_login":
            session["csrf_token"] = secrets.token_urlsafe(32)
            return (
                render_template(
                    "login.html",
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
        database = app.config["DATABASE"]
        fingerprint = load_custom_templates_fingerprint(database)
        if fingerprint == app.extensions.get("custom_template_fingerprint"):
            return
        with database_lock:
            if fingerprint != app.extensions.get("custom_template_fingerprint"):
                refresh_custom_templates()

    def letter_registry() -> dict[str, dict[str, Any]]:
        return app.extensions["letter_registry"]

    def ensure_database_initialized() -> None:
        if app.extensions["database_initialized"]:
            return
        with database_lock:
            if not app.extensions["database_initialized"]:
                database = app.config["DATABASE"]
                if _is_postgres(database) and not app.config["AUTO_MIGRATE_DATABASE"]:
                    verify_postgres_runtime(str(database))
                else:
                    init_db(database)
                refresh_custom_templates()
                app.extensions["database_initialized"] = True

    app.extensions["ensure_database"] = ensure_database_initialized
    if app.config["INIT_DB_ON_CREATE"]:
        ensure_database_initialized()

    @app.before_request
    def enforce_access_and_csrf():
        endpoint = request.endpoint or ""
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
        if not app.config["AUTH_ENABLED"]:
            if not _is_loopback_address(request.remote_addr):
                return _json_error("Akses tanpa autentikasi hanya diizinkan dari komputer lokal", 403)
        staff_endpoints = {
            "admin_dashboard",
            "admin_history",
            "admin_history_detail",
            "admin_master_data",
            "staff_guide",
            "api_export_history",
            "api_list_riwayat",
        }
        admin_endpoints = {
            "admin_archive",
            "admin_archive_download",
            "admin_history_cancel",
            "admin_templates",
            "admin_template_activate",
            "admin_template_delete",
            "admin_template_download",
            "admin_template_upload",
            "api_cancel_history",
        }
        admin_portal_endpoints = staff_endpoints | admin_endpoints | {"admin_login"}
        if admin_hosts and not is_admin_host_request() and (
            endpoint in admin_portal_endpoints or request.path.startswith("/admin")
        ):
            return error_response("Halaman tidak ditemukan", 404)
        if endpoint == "index" and admin_hosts and is_admin_host_request() and not is_public_host_request():
            return redirect(url_for("admin_dashboard"))

        authenticated = bool(session.get("authenticated"))
        public_endpoints = {"admin_login", "api_csrf", "static", "logout", "healthz", "favicon", "robots_txt"}
        if (
            app.config["AUTH_ENABLED"]
            and app.config["REQUIRE_LOGIN"]
            and not authenticated
            and endpoint not in public_endpoints
        ):
            if request.method == "GET" and not request.path.startswith("/api/"):
                return redirect(url_for("admin_login", next=request.full_path.rstrip("?")))
            return jsonify({
                "error": "Sesi telah berakhir atau Anda belum masuk. Silakan login kembali.",
                "code": "auth_required",
                "login_url": url_for("admin_login", next="/"),
            }), 401
        if endpoint in staff_endpoints and (
            not authenticated or session.get("role") not in {"admin", "operator"}
        ):
            if request.method == "GET" and not request.path.startswith("/api/"):
                return redirect(url_for("admin_login", next=request.full_path.rstrip("?")))
            return _json_error("Akses staf TU diperlukan", 403)
        if endpoint in admin_endpoints and session.get("role") != "admin":
            if not authenticated and request.method == "GET" and not request.path.startswith("/api/"):
                return redirect(url_for("admin_login", next=request.full_path.rstrip("?")))
            return error_response("Akses admin diperlukan", 403, {"role": "admin diperlukan"})

        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            supplied = (
                request.headers.get("X-CSRF-Token", "")
                or request.headers.get("X-CSRFToken", "")
                or request.form.get("_csrf_token")
                or request.form.get("csrf_token")
            )
            expected = session.get("csrf_token", "")
            if (not supplied or not expected or not isinstance(supplied, str)
                or not isinstance(expected, str)
                or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))):
                return csrf_failure_response(endpoint)
        if endpoint in public_endpoints:
            if endpoint == "healthz":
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
            "style-src 'self' 'unsafe-inline'; "
            "font-src 'self'"
        )
        if request.is_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @app.errorhandler(RequestValidationError)
    def handle_validation_error(exc: RequestValidationError):
        return error_response(exc.message, exc.status_code, exc.field_errors)

    def error_response(message: str, status: int, field_errors=None):
        if request.path.startswith("/api/") or request.path == "/generate" or request.is_json:
            return _json_error(message, status, field_errors)
        return render_template("error.html", message=message, status=status), status

    @app.errorhandler(413)
    def handle_too_large(_exc):
        return error_response("Ukuran berkas melebihi batas aplikasi. Gunakan DOCX maksimal 4 MB.", 413)

    @app.errorhandler(sqlite3.Error)
    def handle_database_error(exc: Exception):
        app.logger.exception("Kesalahan database", exc_info=exc)
        return error_response("Database belum dapat diakses. Coba lagi atau hubungi administrator.", 503)

    if POSTGRES_ERROR is not None:
        app.register_error_handler(POSTGRES_ERROR, handle_database_error)

    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        return error_response("Halaman tidak ditemukan" if exc.code == 404 else "Permintaan tidak dapat diproses", exc.code or 500)

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc: Exception):
        app.logger.exception("Kesalahan aplikasi tidak terduga", exc_info=exc)
        return error_response("Terjadi kesalahan internal. Silakan coba lagi atau hubungi administrator.", 500)

    @app.get("/favicon.ico")
    def favicon():
        icon_path = Path(app.static_folder or str(PROJECT_ROOT / "static")) / "smada.png"
        return send_file(str(icon_path), mimetype="image/png", max_age=86400)

    @app.get("/robots.txt")
    def robots_txt():
        return app.response_class(
            "User-agent: *\nDisallow: /admin/\nDisallow: /api/\n",
            mimetype="text/plain; charset=utf-8",
        )

    @app.get("/")
    def index():
        today_iso = _now().date().isoformat()
        registry = {
            key: _public_info(key, info, today_iso, combined=False)
            for key, info in letter_registry().items()
        }
        stats = {
            "guru": len(state["guru"]),
            "murid": len(state["murid"]),
            "template": len(registry),
            "kode_arsip": len(state["kode_arsip"]),
        }
        return render_template(
            "index.html",
            jenis_surat=registry,
            stats=stats,
            auth_enabled=bool(app.config["AUTH_ENABLED"]),
            username=session.get("username", ""),
            role=session.get("role", "user") if session.get("authenticated") else "user",
        )

    @app.get("/api/csrf")
    def api_csrf():
        authenticated = bool(session.get("authenticated"))
        login_required = bool(app.config["AUTH_ENABLED"] and app.config["REQUIRE_LOGIN"])
        show_login_url = bool(
            app.config["AUTH_ENABLED"]
            and is_admin_host_request()
            and (login_required or authenticated)
        )
        return jsonify(
            {
                "csrf_token": _csrf_token(),
                "authenticated": authenticated,
                "auth_enabled": bool(app.config["AUTH_ENABLED"]),
                "login_required": login_required,
                "login_url": url_for("admin_login", next="/") if show_login_url else None,
                "role": session.get("role", "user") if authenticated else "user",
            }
        )

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if not app.config["AUTH_ENABLED"]:
            return redirect(url_for("index")) if request.method == "GET" else _json_error(
                "Login admin belum dikonfigurasi; aplikasi berjalan local-only", 400
            )
        if request.method == "GET":
            if session.get("authenticated"):
                return redirect(url_for("admin_dashboard"))
            notice = (
                "Sesi sebelumnya telah berakhir. Silakan masuk kembali."
                if request.args.get("notice") == "session_expired"
                else None
            )
            return render_template(
                "login.html",
                error=None,
                notice=notice,
                next_path=safe_next_path(request.args.get("next"), ""),
                public_portal_url=public_portal_url(),
            )

        data = request.get_json(silent=True) if request.is_json else request.form
        if not isinstance(data, Mapping):
            raise RequestValidationError("Isi permintaan harus berupa object JSON", status_code=400)
        username = _normalize_text(data.get("username", ""))
        password = str(data.get("password", ""))
        attempt_key = f"{request.remote_addr or 'unknown'}|{username[:80].casefold()}"
        now_monotonic = time.monotonic()
        with login_attempts_lock:
            if attempt_key not in login_attempts and len(login_attempts) >= 1024:
                global_cutoff = now_monotonic - int(app.config["LOGIN_WINDOW_SECONDS"])
                stale_keys = [
                    key
                    for key, values in login_attempts.items()
                    if not values or values[-1] < global_cutoff
                ]
                for key in stale_keys:
                    login_attempts.pop(key, None)
                while len(login_attempts) >= 1024:
                    login_attempts.pop(next(iter(login_attempts)))
            attempts = login_attempts[attempt_key]
            cutoff = now_monotonic - int(app.config["LOGIN_WINDOW_SECONDS"])
            while attempts and attempts[0] < cutoff:
                attempts.popleft()
            if len(attempts) >= int(app.config["LOGIN_MAX_ATTEMPTS"]):
                message = "Terlalu banyak percobaan login. Tunggu sebelum mencoba kembali."
                response = (
                    _json_error(message, 429)
                    if request.is_json
                    else (
                        render_template(
                            "login.html",
                            error=message,
                            notice=None,
                            next_path=safe_next_path(request.form.get("next"), ""),
                            public_portal_url=public_portal_url(),
                        ),
                        429,
                    )
                )
                return response

        user = (
            auth_users.get(username.casefold())
            if len(username) <= 80 and len(password) <= 512
            else None
        )
        if user is None or not _password_matches(user, password):
            with login_attempts_lock:
                login_attempts[attempt_key].append(now_monotonic)
            if request.is_json:
                return _json_error("Username atau password salah", 401)
            return (
                render_template(
                    "login.html",
                    error="Username atau password salah.",
                    notice=None,
                    next_path=safe_next_path(request.form.get("next"), ""),
                    public_portal_url=public_portal_url(),
                ),
                401,
            )
        with login_attempts_lock:
            login_attempts.pop(attempt_key, None)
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
        next_path = safe_next_path(request.form.get("next"), url_for("admin_dashboard"))
        return redirect(next_path)

    @app.post("/logout")
    def logout():
        session.clear()
        if request.is_json:
            return jsonify({"ok": True})
        if request.form.get("next") == "login" and app.config["AUTH_ENABLED"] and is_admin_host_request():
            return redirect(url_for("admin_login"))
        return redirect(public_portal_url() or url_for("index"))

    def admin_shell_context(active_page: str) -> dict[str, Any]:
        registry = letter_registry()
        custom_count = sum(1 for info in registry.values() if info.get("is_custom"))
        return {
            "active_page": active_page,
            "username": session.get("username", "admin"),
            "role": session.get("role", "admin"),
            "public_portal_url": public_portal_url(),
            "account_count": len(auth_users),
            "database_label": (
                "PostgreSQL / Supabase"
                if _is_postgres(app.config["DATABASE"])
                else "SQLite lokal"
            ),
            "auth_source": (
                "File akun privat"
                if app.config.get("AUTH_USERS_FILE")
                else "Environment deployment"
            ),
            "builtin_template_count": len(JENIS_SURAT),
            "custom_template_count": custom_count,
            "total_template_count": len(registry),
        }

    def format_admin_timestamp(value: Any) -> str:
        if not value:
            return "-"
        if isinstance(value, datetime):
            parsed = value
        else:
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                return str(value)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(WIB)
        return parsed.strftime("%d/%m/%Y %H:%M")

    def load_admin_overview() -> dict[str, Any]:
        database = app.config["DATABASE"]
        postgres = _is_postgres(database)
        history_table = _table("riwayat_surat", postgres)
        month_start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        conn = _connect_db(database)
        try:
            status_rows = conn.execute(
                f"SELECT status, COUNT(*) AS total FROM {history_table} GROUP BY status"
            ).fetchall()
            month_row = conn.execute(
                _sql(
                    f"SELECT COUNT(*) AS total FROM {history_table} WHERE "
                    + ("created_at >= ? AND created_at < ?" if postgres else
                       "datetime(created_at) >= datetime(?) AND datetime(created_at) < datetime(?)"),
                    postgres,
                ),
                (month_start.isoformat(), (month_start.replace(day=28) + timedelta(days=4)).replace(day=1).isoformat()),
            ).fetchone()
            if month_row is None:
                raise RuntimeError("Database tidak mengembalikan ringkasan surat bulan berjalan")
            month_total = int(month_row["total"])
            recent_rows = conn.execute(
                f"""
                SELECT id, created_at, jenis_surat, nomor_surat, nama_pemohon,
                       kategori, status, created_by
                FROM {history_table}
                ORDER BY id DESC LIMIT 8
                """
            ).fetchall()
        finally:
            conn.close()

        status_counts = {
            "rendering": 0,
            "generated": 0,
            "failed": 0,
            "cancelled": 0,
        }
        for row in status_rows:
            key = str(row["status"] or "generated")
            if key in status_counts:
                status_counts[key] = int(row["total"])
        recent = []
        for row in recent_rows:
            item = dict(row)
            item["created_at_display"] = format_admin_timestamp(item.get("created_at"))
            recent.append(item)
        return {
            "total": sum(status_counts.values()),
            "month_total": month_total,
            "status": status_counts,
            "needs_attention": status_counts["failed"] + status_counts["rendering"],
            "recent": recent,
        }

    def render_admin_templates(
        *, error: str | None = None, field_errors=None, status: int = 200
    ):
        custom = [
            dict(info, key=key)
            for key, info in letter_registry().items()
            if info.get("is_custom")
        ]
        inactive_templates = load_inactive_custom_templates(app.config["DATABASE"])
        for item in inactive_templates:
            item["updated_at_display"] = format_admin_timestamp(item.get("updated_at"))
        builtin = [dict(info, key=key) for key, info in JENIS_SURAT.items()]
        context = admin_shell_context("templates")
        context.update(
            {
                "custom_templates": custom,
                "inactive_templates": inactive_templates,
                "builtin_templates": builtin,
                "archive_codes": state["kode_arsip"],
                "error": error,
                "field_errors": field_errors or {},
                "success": request.args.get("success", ""),
            }
        )
        return render_template("admin_templates.html", **context), status

    @app.get("/admin")
    def admin_dashboard():
        context = admin_shell_context("dashboard")
        context.update(
            {
                "overview": load_admin_overview(),
                "master_stats": {
                    "guru": len(state["guru"]),
                    "murid": len(state["murid"]),
                    "kode_arsip": len(state["kode_arsip"]),
                },
                "today_label": format_tanggal_indo(_now().date().isoformat()),
                "success": request.args.get("success", ""),
                "error": "",
            }
        )
        return render_template("admin.html", **context)

    @app.get("/admin/master-data")
    def admin_master_data():
        kind = _request_value(request.args, "kind", "guru") or "guru"
        query = _request_value(request.args, "q")
        if kind not in {"guru", "murid", "kode_arsip"}:
            raise RequestValidationError("Kategori data master tidak valid")
        if len(query) > MAX_QUERY_LENGTH:
            raise RequestValidationError("Pencarian data master maksimal 100 karakter")
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        searchable = {
            "guru": ("nama", "nip", "jabatan"),
            "murid": ("nama", "nis", "nisn", "kelas"),
            "kode_arsip": ("kode", "keterangan"),
        }[kind]
        matches = [item for item in state[kind] if not query or any(
            query.casefold() in str(item.get(field, "")).casefold() for field in searchable
        )]
        pages = max(1, (len(matches) + 24) // 25)
        page = min(page, pages)
        context = admin_shell_context("master")
        context.update(
            {
                "directory": {
                    "kind": kind, "q": query, "page": page, "pages": pages,
                    "total": len(matches), "items": matches[(page - 1) * 25:page * 25],
                },
                "directory_previous": url_for("admin_master_data", kind=kind, q=query, page=page-1) if page > 1 else "",
                "directory_next": url_for("admin_master_data", kind=kind, q=query, page=page+1) if page < pages else "",
                "kepsek": state["kepsek"],
                "master_stats": {
                    "guru": len(state["guru"]),
                    "murid": len(state["murid"]),
                    "kode_arsip": len(state["kode_arsip"]),
                },
                "success": "",
                "error": "",
            }
        )
        return render_template("admin_master.html", **context)

    @app.get("/admin/guide")
    def staff_guide():
        return render_template("staff_guide.html", **admin_shell_context("guide"))

    @app.get("/admin/templates")
    def admin_templates():
        return render_admin_templates()

    @app.post("/admin/templates")
    def admin_template_upload():
        upload = request.files.get("template_file")
        filename = secure_filename(upload.filename or "") if upload else ""
        content = upload.read(MAX_TEMPLATE_BYTES + 1) if upload else b""
        if filename and not filename.casefold().endswith(".docx"):
            return render_admin_templates(
                error="Template belum valid",
                field_errors={"template_file": "file harus berformat .docx"},
                status=422,
            )
        try:
            template = validate_custom_template(
                request.form,
                content,
                set(state["kode_by_value"]),
            )
            existing_template = letter_registry().get(template["key"])
            if existing_template:
                if not existing_template.get("is_custom"):
                    key_error = "key tersebut dipakai template bawaan dan tidak dapat ditimpa"
                elif request.form.get("confirm_replace") != "REPLACE":
                    key_error = (
                        "key sudah digunakan; centang konfirmasi penggantian jika memang ingin memperbarui"
                    )
                else:
                    key_error = ""
                if key_error:
                    raise RequestValidationError(
                        "Template belum valid",
                        {"key": key_error},
                        422,
                    )
            save_custom_template(app.config["DATABASE"], template)
            refresh_custom_templates()
        except RequestValidationError as exc:
            return render_admin_templates(
                error=exc.message,
                field_errors=exc.field_errors,
                status=exc.status_code,
            )
        return redirect(url_for("admin_templates", success="Template berhasil disimpan"))

    @app.post("/admin/templates/<key>/delete")
    def admin_template_delete(key: str):
        if request.form.get("confirm") != "DELETE":
            return error_response("Konfirmasi penonaktifan diperlukan", 422)
        info = letter_registry().get(key)
        if info is None or not info.get("is_custom"):
            return error_response("Template kustom tidak ditemukan", 404)
        delete_custom_template(app.config["DATABASE"], key)
        refresh_custom_templates()
        return redirect(url_for("admin_templates", success="Template berhasil dinonaktifkan"))

    @app.post("/admin/templates/<key>/activate")
    def admin_template_activate(key: str):
        if not TEMPLATE_KEY_RE.fullmatch(key):
            return error_response("Template kustom tidak ditemukan", 404)
        if request.form.get("confirm") != "ACTIVATE":
            return error_response("Konfirmasi pengaktifan kembali diperlukan", 422)
        if not activate_custom_template(app.config["DATABASE"], key):
            return error_response("Template nonaktif tidak ditemukan", 404)
        refresh_custom_templates()
        return redirect(url_for("admin_templates", success="Template berhasil diaktifkan kembali"))

    @app.get("/admin/templates/<key>/download")
    def admin_template_download(key: str):
        if not TEMPLATE_KEY_RE.fullmatch(key):
            return error_response("Template kustom tidak ditemukan", 404)
        template_file = load_custom_template_blob(app.config["DATABASE"], key)
        if template_file is None:
            return error_response("Template kustom tidak ditemukan", 404)
        filename = secure_filename(str(template_file["filename"])) or f"{key}.docx"
        return send_file(
            io.BytesIO(template_file["content"]),
            as_attachment=True,
            download_name=filename,
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    @app.get("/healthz")
    def healthz():
        problems: list[str] = []
        try:
            conn = _connect_db(app.config["DATABASE"])
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
        except DATABASE_ERRORS:
            problems.append("database")
        if len(app.extensions["template_hashes"]) != len(letter_registry()):
            problems.append("templates")
        payload = {
            "status": "ok" if not problems else "degraded",
            "checks": {
                "database": "ok" if "database" not in problems else "error",
                "templates": "ok" if "templates" not in problems else "error",
            },
        }
        return jsonify(payload), 200 if not problems else 503

    @app.get("/api/search")
    def api_search():
        kategori = _request_value(request.args, "kategori", "guru")
        if kategori not in {"guru", "murid"}:
            return _json_error("Kategori pencarian tidak valid", 400, {"kategori": "guru atau murid"})
        query = _request_value(request.args, "q").casefold()
        if len(query) < 2:
            return jsonify([])
        if len(query) > MAX_QUERY_LENGTH:
            return _json_error("Kueri pencarian terlalu panjang", 400, {"q": "maksimal 100 karakter"})
        source = state["guru"] if kategori == "guru" else state["murid"]
        results: list[dict[str, str]] = []
        for record in source:
            identifiers = record["nip"] if kategori == "guru" else f"{record['nis']} {record['nisn']}"
            haystack = f"{record['nama']} {identifiers}".casefold()
            if query in haystack:
                results.append(_public_person(record, kategori))
            if len(results) >= 15:
                break
        return jsonify(results)

    @app.get("/api/list/guru")
    def api_list_guru():
        query = _request_value(request.args, "q").casefold()
        if len(query) > MAX_QUERY_LENGTH:
            return _json_error("Kueri pencarian terlalu panjang", 400, {"q": "maksimal 100 karakter"})
        records = [
            _public_person(record, "guru", directory=True)
            for record in state["guru"]
            if not query or query in f"{record['nama']} {record['nip']} {record['jabatan']}".casefold()
        ]
        return jsonify(records[:100])

    @app.get("/api/list/murid")
    def api_list_murid():
        query = _request_value(request.args, "q").casefold()
        kelas = _request_value(request.args, "kelas").casefold()
        if len(query) > MAX_QUERY_LENGTH or len(kelas) > MAX_QUERY_LENGTH:
            return _json_error("Filter pencarian terlalu panjang", 400)
        results: list[dict[str, str]] = []
        for record in state["murid"]:
            haystack = f"{record['nama']} {record['nis']} {record['nisn']} {record['kelas']}".casefold()
            if query and query not in haystack:
                continue
            if kelas and kelas not in record["kelas"].casefold():
                continue
            results.append(_public_person(record, "murid", directory=True))
            if len(results) >= 100:
                break
        return jsonify(results)

    @app.get("/api/list/kode_arsip")
    def api_list_kode_arsip():
        query = _request_value(request.args, "q").casefold()
        if len(query) > MAX_QUERY_LENGTH:
            return _json_error("Kueri pencarian terlalu panjang", 400, {"q": "maksimal 100 karakter"})
        records = [
            {"kode": record["kode"], "keterangan": record["keterangan"]}
            for record in state["kode_arsip"]
            if not query or query in f"{record['kode']} {record['keterangan']}".casefold()
        ]
        return jsonify(records[:30])

    def load_history_page(
        page: int,
        per_page: int,
        *,
        clamp_page: bool = False,
        force_status: str | None = None,
    ):
        return query_history_page(
            page,
            per_page,
            request.args,
            clamp_page=clamp_page,
            force_status=force_status,
        )

    @app.get("/admin/history")
    def admin_history():
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        history = load_history_page(page, 20, clamp_page=True)
        stored_ids = (
            load_archive_file_ids([item["id"] for item in history["items"]])
            if session.get("role") == "admin"
            else set()
        )
        for item in history["items"]:
            item["created_at_display"] = format_admin_timestamp(item.get("created_at"))
            item["has_file"] = item["id"] in stored_ids

        filters = {
            "q": _request_value(request.args, "q"),
            "status": _request_value(request.args, "status").casefold(),
            "jenis": _request_value(request.args, "jenis"),
            "operator": _request_value(request.args, "operator"),
            "start": _request_value(request.args, "start"),
            "end": _request_value(request.args, "end"),
        }
        filter_args: dict[str, Any] = {
            key: value for key, value in filters.items() if value
        }
        context = admin_shell_context("history")
        context.update(
            {
                "history": history,
                "filters": filters,
                "letter_types": [
                    {"key": key, "label": info["label"]}
                    for key, info in letter_registry().items()
                ],
                "export_url": url_for("api_export_history", **filter_args),
                "previous_url": (
                    url_for(
                        "admin_history",
                        page=history["page"] - 1,
                        **filter_args,
                    )
                    if history["page"] > 1
                    else ""
                ),
                "next_url": (
                    url_for(
                        "admin_history",
                        page=history["page"] + 1,
                        **filter_args,
                    )
                    if history["page"] < history["pages"]
                    else ""
                ),
                "success": _request_value(request.args, "success"),
                "error": _request_value(request.args, "error"),
            }
        )
        return render_template("admin_history.html", **context)

    @app.get("/admin/archive")
    def admin_archive():
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        history = load_history_page(page, 20, clamp_page=True, force_status="generated")
        stored_ids = load_archive_file_ids([item["id"] for item in history["items"]])
        for item in history["items"]:
            item["created_at_display"] = format_admin_timestamp(item.get("created_at"))
            item["has_file"] = item["id"] in stored_ids

        filters = {
            "q": _request_value(request.args, "q"),
            "jenis": _request_value(request.args, "jenis"),
            "start": _request_value(request.args, "start"),
            "end": _request_value(request.args, "end"),
        }
        filter_args: dict[str, Any] = {key: value for key, value in filters.items() if value}
        context = admin_shell_context("archive")
        context.update(
            {
                "history": history,
                "filters": filters,
                "letter_types": [
                    {"key": key, "label": info["label"]}
                    for key, info in letter_registry().items()
                ],
                "export_url": url_for(
                    "api_export_history", status="generated", **filter_args
                ),
                "previous_url": (
                    url_for("admin_archive", page=history["page"] - 1, **filter_args)
                    if history["page"] > 1
                    else ""
                ),
                "next_url": (
                    url_for("admin_archive", page=history["page"] + 1, **filter_args)
                    if history["page"] < history["pages"]
                    else ""
                ),
                "success": _request_value(request.args, "success"),
                "error": _request_value(request.args, "error"),
            }
        )
        return render_template("admin_archive.html", **context)

    @app.get("/admin/archive/<int:record_id>/download")
    def admin_archive_download(record_id: int):
        document = load_document(record_id)
        if document is None:
            raise RequestValidationError(
                "File surat tidak tersedia pada arsip digital",
                {"archive": "record lama hanya memiliki metadata riwayat"},
                404,
            )
        return document_response(document)

    @app.get("/admin/history/<int:record_id>")
    def admin_history_detail(record_id: int):
        database = app.config["DATABASE"]
        postgres = _is_postgres(database)
        conn = _connect_db(database)
        try:
            row = conn.execute(_sql(
                f"SELECT id, created_at, updated_at, jenis_surat, nomor_surat, nama_pemohon, "
                f"id_pemohon, kategori, keperluan, status, error, created_by, created_by_role, "
                f"cancelled_at, cancelled_by, cancel_reason FROM {_table('riwayat_surat', postgres)} WHERE id = ?",
                postgres,
            ), (record_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return error_response("Riwayat surat tidak ditemukan", 404)
        item = dict(row)
        for name in ("created_at", "updated_at", "cancelled_at"):
            item[name + "_display"] = format_admin_timestamp(item.get(name))
        has_archive_file = (
            session.get("role") == "admin"
            and item.get("status") == "generated"
            and record_id in load_archive_file_ids([record_id])
        )
        return render_template(
            "admin_history_detail.html",
            item=item,
            has_archive_file=has_archive_file,
            **admin_shell_context("history"),
        )

    @app.post("/admin/history/<int:record_id>/cancel")
    def admin_history_cancel(record_id: int):
        return_args: dict[str, Any] = {}
        return_query = _normalize_text(request.form.get("q", ""))
        return_status = _normalize_text(request.form.get("status", "")).casefold()
        return_type = _normalize_text(request.form.get("jenis", ""))
        if return_query and len(return_query) <= MAX_QUERY_LENGTH:
            return_args["q"] = return_query
        if return_status in {"rendering", "generated", "failed", "cancelled"}:
            return_args["status"] = return_status
        if return_type and TEMPLATE_KEY_RE.fullmatch(return_type):
            return_args["jenis"] = return_type
        for name in ("start", "end"):
            value = _normalize_text(request.form.get(name, ""))
            if DATE_RE.fullmatch(value):
                return_args[name] = value
        operator = _normalize_text(request.form.get("operator", ""))
        if USERNAME_RE.fullmatch(operator):
            return_args["operator"] = operator
        try:
            page = max(1, int(request.form.get("page", "1")))
        except ValueError:
            page = 1
        if page > 1:
            return_args["page"] = page

        reason = _normalize_text(request.form.get("reason", ""))
        reason_error = _validate_safe_text(reason, max_length=300)
        if request.form.get("confirm") != "CANCEL":
            message = "Centang konfirmasi bahwa nomor surat tidak akan digunakan kembali."
            return redirect(url_for("admin_history", error=message, **return_args))
        if reason_error or len(reason) < 5:
            message = reason_error or "Alasan pembatalan minimal 5 karakter."
            return redirect(url_for("admin_history", error=message, **return_args))
        try:
            _cancel_letter(record_id, reason)
        except RequestValidationError as exc:
            return redirect(url_for("admin_history", error=exc.message, **return_args))
        return redirect(
            url_for(
                "admin_history",
                success="Surat berhasil dibatalkan; nomor tetap tersimpan dalam riwayat.",
                **return_args,
            )
        )

    @app.get("/api/list/riwayat")
    def api_list_riwayat():
        try:
            page = int(request.args.get("page", "1"))
            per_page = int(request.args.get("per_page", "25"))
        except ValueError:
            return _json_error("Paginasi riwayat tidak valid", 400)
        if page < 1 or not 1 <= per_page <= 100:
            return _json_error("Paginasi riwayat di luar batas", 400)
        return jsonify(load_history_page(page, per_page))

    @app.get("/api/history/export.csv")
    def api_export_history():
        rows = load_history_export(request.args)

        def safe_csv_cell(value: Any) -> str:
            text_value = "" if value is None else str(value)
            if text_value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")) or text_value.startswith(("\t", "\r", "\n")):
                return "'" + text_value
            return text_value

        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(
            [
                "Tanggal dibuat",
                "Nomor surat",
                "Jenis surat",
                "Status",
                "Nama pemohon",
                "ID pemohon",
                "Kategori",
                "Keperluan",
                "Operator",
                "Peran operator",
                "Tanggal pembatalan",
                "Dibatalkan oleh",
                "Alasan pembatalan",
            ]
        )
        export_columns = (
            "created_at",
            "nomor_surat",
            "jenis_surat",
            "status",
            "nama_pemohon",
            "id_pemohon",
            "kategori",
            "keperluan",
            "created_by",
            "created_by_role",
            "cancelled_at",
            "cancelled_by",
            "cancel_reason",
        )
        writer.writerows(
            [safe_csv_cell(row[column]) for column in export_columns] for row in rows
        )
        filename = f"riwayat-surat-{_now().date().isoformat()}.csv"
        return app.response_class(
            "\ufeff" + output.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/history/<int:record_id>/cancel")
    def api_cancel_history(record_id: int):
        data = request.get_json(silent=True) if request.is_json else request.form
        if not isinstance(data, Mapping):
            raise RequestValidationError("Isi permintaan harus berupa object JSON", status_code=400)
        reason = _normalize_text(data.get("reason", ""))
        reason_error = _validate_safe_text(reason, max_length=300)
        if reason_error or len(reason) < 5:
            return _json_error(
                "Alasan pembatalan belum valid",
                422,
                {"reason": reason_error or "minimal 5 karakter"},
            )
        cancelled = _cancel_letter(record_id, reason)
        return jsonify(
            {
                "ok": True,
                "id": cancelled.get("id"),
                "status": cancelled.get("status"),
                "cancelled_at": cancelled.get("cancelled_at"),
                "cancelled_by": cancelled.get("cancelled_by"),
            }
        )

    @app.get("/api/fields/<jenis>")
    def api_fields(jenis: str):
        info = letter_registry().get(jenis)
        if info is None:
            return _json_error("Jenis surat tidak ditemukan", 404, {"jenis_surat": "tidak terdaftar"})
        return jsonify(_public_info(jenis, info, _now().date().isoformat(), combined=True))

    @app.post("/api/preview_render")
    def api_preview_render():
        validated = _validate_request(request.form, preview=True)
        info = _public_info(
            validated["jenis"], validated["info"], validated["normalized"]["tanggal_surat"], combined=True
        )
        person = (
            _public_person(validated["person"], validated["info"]["kategori"], directory=True)
            if validated["person"] is not None
            else {}
        )
        people = [
            _public_person(item, validated["info"]["kategori"], directory=True)
            for item in validated["people"]
        ]
        return jsonify(
            {
                "info": info,
                "context": validated["context"],
                "person": person,
                "people": people,
                "students": people
                if validated["info"]["kategori"] == "murid"
                and validated["info"].get("person_mode") == "multiple"
                else [],
                "signer": validated["signer"],
                "request_id": validated["normalized"]["request_id"],
                "preview_notice": "Ringkasan tervalidasi; nomor otomatis dialokasikan saat unduh.",
            }
        )

    @app.post("/generate")
    def generate():
        output_format = _normalize_text(request.form.get("output_format", "docx")).casefold()
        if output_format not in {"docx", "pdf"}:
            return _json_error(
                "Format dokumen tidak didukung",
                422,
                {"output_format": "pilih format docx atau pdf"},
            )
        validated = _validate_request(request.form, preview=False)
        info = dict(validated["info"])
        if not info.get("is_custom"):
            template_bytes = (Path(app.config["TEMPLATE_DIR"]) / str(info["template"])).read_bytes()
            if hashlib.sha256(template_bytes).hexdigest() != app.extensions["builtin_template_hashes"][validated["jenis"]]:
                raise RequestValidationError("Template surat telah berubah di server. Hubungi admin untuk memeriksa dan memuat ulang template.", {"jenis_surat": "template bawaan berubah"}, 409)
            info["template_blob"] = template_bytes
        validated["info"] = info
        reservation = _reserve_letter(validated)
        validated["context"]["nomor_surat"] = reservation["number"]
        should_mark = reservation["action"] != "generated"
        try:
            docx_buffer = _render_letter(validated, reservation["number"])
            if output_format == "pdf":
                buf = render_pdf_from_docx(docx_buffer)
            else:
                buf = docx_buffer
        except Exception as exc:
            if should_mark:
                try:
                    _mark_letter_status(reservation["id"], "failed", str(exc))
                except DATABASE_ERRORS:
                    app.logger.exception("Gagal mencatat status render failed")
            app.logger.exception("Gagal merender template %s", validated["jenis"])
            if output_format == "pdf":
                return _json_error("PDF gagal dibuat; silakan coba unduh format Word", 500)
            return _json_error("Dokumen gagal dirender; tidak ada surat sukses yang dicatat", 500)

        # Revalidate even for a repeated download: an admin may have cancelled
        # the letter while its document was being rendered.
        _mark_letter_status(reservation["id"], "generated")

        subject_name = (
            validated["person"]["nama"]
            if validated["person"] is not None
            else validated["context"].get("penerima")
            or validated["context"].get("tujuan")
            or validated["info"]["label"]
        )
        safe_name = secure_filename(subject_name) or "surat"
        if len(validated["people"]) > 1:
            group_noun = "siswa" if validated["info"]["kategori"] == "murid" else "orang"
            safe_name = f"{safe_name}-dan-{len(validated['people']) - 1}-{group_noun}"
        extension = ".pdf" if output_format == "pdf" else ".docx"
        filename = f"{validated['jenis']}_{safe_name}"[: 180 - len(extension)] + extension
        mimetype = (
            "application/pdf"
            if output_format == "pdf"
            else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        document_content = buf.getvalue()
        try:
            store_generated_document(
                int(reservation["id"]), filename, mimetype, document_content
            )
        except DATABASE_ERRORS:
            app.logger.exception("Gagal menyimpan hasil surat ke arsip digital")
            return _json_error(
                "Dokumen gagal disimpan ke arsip; unduhan belum dapat diberikan",
                500,
            )
        response = send_file(
            io.BytesIO(document_content),
            as_attachment=True,
            download_name=filename,
            mimetype=mimetype,
        )
        response.headers["X-Letter-Number"] = reservation["number"]
        response.headers["X-Request-ID"] = reservation["request_id"]
        response.headers["X-Document-Format"] = output_format
        return response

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
