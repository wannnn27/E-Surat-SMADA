"""Helper autentikasi, otorisasi RBAC, CSRF, isolasi host, dan rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Mapping

from flask import current_app, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from .errors import DataValidationError
from .utils import _normalize_text


AUTH_ROLES = {"admin", "operator"}
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,79}$")


def _is_loopback_address(address: str | None) -> bool:
    if not address:
        return False
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return address.casefold() == "localhost"
    if parsed.is_loopback:
        return True
    return bool(getattr(parsed, "ipv4_mapped", None) and parsed.ipv4_mapped.is_loopback)


def _is_loopback_bind(host: str) -> bool:
    return host.casefold() == "localhost" or _is_loopback_address(host)


def _parse_host_list(raw: Any) -> set[str]:
    """Parse daftar hostname dipisah koma menjadi set lowercase tanpa port."""

    if not raw:
        return set()
    items = raw if isinstance(raw, (list, tuple, set)) else str(raw).split(",")
    hosts: set[str] = set()
    for item in items:
        host = _request_hostname(str(item))
        if host:
            hosts.add(host)
    return hosts


def _request_hostname(host_header: str | None) -> str:
    """Ambil hostname lowercase tanpa port dari header Host."""

    text = (host_header or "").strip().casefold()
    if not text:
        return ""
    if text.startswith("["):
        end = text.find("]")
        return text[1:end] if end != -1 else text
    return text.split(":", 1)[0]


def is_admin_host_request() -> bool:
    """Periksa apakah request berasal dari host yang diizinkan mengakses admin."""

    admin_hosts: set[str] = current_app.extensions.get("admin_hosts", set())
    if not admin_hosts:
        return True
    return _request_hostname(request.host) in admin_hosts


def is_public_host_request() -> bool:
    """Periksa apakah request berasal dari host portal publik."""

    host = _request_hostname(request.host)
    public_hosts: set[str] = current_app.extensions.get("public_hosts", set())
    admin_hosts: set[str] = current_app.extensions.get("admin_hosts", set())
    if public_hosts:
        return host in public_hosts
    if admin_hosts and host in admin_hosts:
        return False
    return True


def public_portal_url() -> str:
    """Kembalikan URL portal publik yang aman untuk navigasi lintas portal."""

    configured = str(current_app.config.get("PUBLIC_URL") or "").strip()
    if configured:
        return configured
    if is_public_host_request():
        return url_for("public.index")
    return ""


def safe_next_path(raw_next: str | None, fallback: str | None = None) -> str:
    """Pastikan target redirect setelah login hanya menuju path internal aman."""

    target = (raw_next or "").strip()
    default_target = fallback or url_for("admin.dashboard")
    if (
        not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or any(ord(char) < 32 for char in target)
        or target.split("?", 1)[0] == "/admin/login"
    ):
        return default_target
    return target


def _csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return str(token)


def _load_auth_users(config: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Muat akun bernama dari file privat, atau satu akun environment legacy."""

    users_file = str(config.get("AUTH_USERS_FILE") or "").strip()
    legacy_username = _normalize_text(config.get("AUTH_USERNAME", ""))
    legacy_password = str(config.get("AUTH_PASSWORD") or "")
    legacy_hash = str(config.get("AUTH_PASSWORD_HASH") or "")
    has_legacy_password = bool(legacy_password or legacy_hash)

    if bool(legacy_username) != has_legacy_password:
        raise DataValidationError("Konfigurasi autentikasi harus berisi username dan password/hash")
    if legacy_username and not USERNAME_RE.fullmatch(legacy_username):
        raise DataValidationError("Username environment harus 3-80 karakter aman")
    if legacy_password and not config.get("TESTING"):
        raise DataValidationError(
            "ESURAT_PASSWORD plaintext tidak didukung; gunakan ESURAT_PASSWORD_HASH"
        )
    if users_file and (legacy_username or has_legacy_password):
        raise DataValidationError(
            "Gunakan ESURAT_USERS_FILE atau kredensial tunggal environment, bukan keduanya"
        )

    users: dict[str, dict[str, str]] = {}
    seen_usernames: set[str] = set()
    if users_file:
        path = Path(users_file).expanduser()
        try:
            raw_users = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise DataValidationError(f"File akun tidak ditemukan: {path}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise DataValidationError(f"File akun tidak dapat dibaca: {path}") from exc
        if not isinstance(raw_users, list) or not raw_users:
            raise DataValidationError("File akun harus berupa array JSON yang tidak kosong")

        for position, raw in enumerate(raw_users, start=1):
            if not isinstance(raw, dict):
                raise DataValidationError(f"Akun record {position} harus berupa object JSON")
            username = _normalize_text(raw.get("username", ""))
            password_hash = str(raw.get("password_hash") or "").strip()
            role = _normalize_text(raw.get("role", "admin")).casefold()
            active = raw.get("active", True)
            if not USERNAME_RE.fullmatch(username):
                raise DataValidationError(
                    f"Akun record {position}: username harus 3-80 karakter aman"
                )
            if not password_hash:
                raise DataValidationError(f"Akun {username}: password_hash wajib diisi")
            if role not in AUTH_ROLES:
                raise DataValidationError(
                    f"Akun {username}: role harus admin atau operator"
                )
            if not isinstance(active, bool):
                raise DataValidationError(f"Akun {username}: active harus boolean")
            key = username.casefold()
            if key in seen_usernames:
                raise DataValidationError(f"Username duplikat: {username}")
            seen_usernames.add(key)
            if active:
                users[key] = {
                    "username": username,
                    "password_hash": password_hash,
                    "password": "",
                    "role": role,
                }
        if not users:
            raise DataValidationError("File akun harus memiliki setidaknya satu akun aktif")
    elif legacy_username:
        role = _normalize_text(config.get("AUTH_DEFAULT_ROLE", "admin")).casefold()
        if role not in AUTH_ROLES:
            raise DataValidationError("AUTH_DEFAULT_ROLE harus admin atau operator")
        users[legacy_username.casefold()] = {
            "username": legacy_username,
            "password_hash": legacy_hash,
            "password": legacy_password,
            "role": role,
        }
    return users


def _password_matches(user: Mapping[str, str], password: str) -> bool:
    password_hash = user.get("password_hash") or ""
    if password_hash:
        try:
            return check_password_hash(password_hash, password)
        except (ValueError, TypeError):
            return False
    configured = user.get("password") or ""
    return hmac.compare_digest(configured.encode("utf-8"), password.encode("utf-8"))


def _auth_version(user: Mapping[str, str]) -> str:
    """Invalidate signed sessions when loaded account credentials change."""

    material = "\0".join(user.get(key, "") for key in ("username", "role", "password_hash", "password"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _current_actor() -> tuple[str, str]:
    if session.get("authenticated") and session.get("role") in AUTH_ROLES:
        return str(session.get("username") or "operator"), str(session["role"])
    return "public", "user"


def is_api_request() -> bool:
    return (
        request.path.startswith("/api/")
        or request.path.startswith("/admin/api/")
        or request.path == "/generate"
        or request.is_json
    )


def staff_access_denied_response():
    """Respons standar ketika request belum terautentikasi sebagai staf/admin."""

    if request.method == "GET" and not is_api_request():
        return redirect(url_for("auth.admin_login", next=request.full_path.rstrip("?")))
    return jsonify({"error": "Akses staf TU diperlukan"}), 403


def admin_access_denied_response():
    """Respons standar ketika aksi khusus admin diakses oleh non-admin."""

    if not session.get("authenticated") and request.method == "GET" and not is_api_request():
        return redirect(url_for("auth.admin_login", next=request.full_path.rstrip("?")))
    if is_api_request():
        return jsonify(
            {"error": "Akses admin diperlukan", "field_errors": {"role": "admin diperlukan"}}
        ), 403
    return render_template("shared/error.html", message="Akses admin diperlukan", status=403), 403


def require_staff(view: Callable[..., Any]) -> Callable[..., Any]:
    """Proteksi route untuk peran staf TU (`admin` atau `operator`)."""

    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any):
        if current_app.extensions.get("admin_hosts") and not is_admin_host_request():
            if is_api_request():
                return jsonify({"error": "Halaman tidak ditemukan"}), 404
            return render_template("shared/error.html", message="Halaman tidak ditemukan", status=404), 404
        if not session.get("authenticated") or session.get("role") not in AUTH_ROLES:
            return staff_access_denied_response()
        return view(*args, **kwargs)

    return wrapped


def require_admin(view: Callable[..., Any]) -> Callable[..., Any]:
    """Proteksi route khusus peran `admin`."""

    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any):
        if current_app.extensions.get("admin_hosts") and not is_admin_host_request():
            if is_api_request():
                return jsonify({"error": "Halaman tidak ditemukan"}), 404
            return render_template("shared/error.html", message="Halaman tidak ditemukan", status=404), 404
        if not session.get("authenticated") or session.get("role") != "admin":
            return admin_access_denied_response()
        return view(*args, **kwargs)

    return wrapped


class LoginRateLimiter:
    """Pembatas percobaan login gagal per alamat IP dan username."""

    def __init__(self, max_attempts: int, window_seconds: int, max_keys: int = 1024) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, now_monotonic: float) -> None:
        cutoff = now_monotonic - self.window_seconds
        stale_keys = [
            key
            for key, values in self._attempts.items()
            if not values or values[-1] < cutoff
        ]
        for key in stale_keys:
            self._attempts.pop(key, None)
        while len(self._attempts) >= self.max_keys:
            self._attempts.pop(next(iter(self._attempts)))

    def is_limited(self, key: str) -> bool:
        now_monotonic = time.monotonic()
        with self._lock:
            if key not in self._attempts and len(self._attempts) >= self.max_keys:
                self._prune(now_monotonic)
            attempts = self._attempts[key]
            cutoff = now_monotonic - self.window_seconds
            while attempts and attempts[0] < cutoff:
                attempts.popleft()
            return len(attempts) >= self.max_attempts

    def record_failure(self, key: str) -> None:
        now_monotonic = time.monotonic()
        with self._lock:
            self._attempts[key].append(now_monotonic)

    def clear(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)
