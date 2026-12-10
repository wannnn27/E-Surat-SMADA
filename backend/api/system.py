"""Route sistem: healthcheck, favicon, dan robots.txt."""

from __future__ import annotations

import io
from pathlib import Path

from flask import Blueprint, current_app, jsonify, send_file

from backend.config import PROJECT_ROOT
from backend.database import DATABASE_ERRORS, _connect_db

system_bp = Blueprint("system", __name__)


@system_bp.get("/favicon.ico")
def favicon():
    icon_path = Path(current_app.static_folder or str(PROJECT_ROOT / "frontend" / "static")) / "smada.png"
    return send_file(io.BytesIO(icon_path.read_bytes()), mimetype="image/png", max_age=86400)


@system_bp.get("/robots.txt")
def robots_txt():
    return current_app.response_class(
        "User-agent: *\nDisallow: /admin/\nDisallow: /api/\n",
        mimetype="text/plain; charset=utf-8",
    )


@system_bp.get("/healthz")
def healthz():
    problems: list[str] = []
    try:
        conn = _connect_db(current_app.config["DATABASE"])
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
    except DATABASE_ERRORS:
        problems.append("database")
    letter_registry = current_app.extensions["letter_registry"]
    if len(current_app.extensions["template_hashes"]) != len(letter_registry):
        problems.append("templates")
    payload = {
        "status": "ok" if not problems else "degraded",
        "checks": {
            "database": "ok" if "database" not in problems else "error",
            "templates": "ok" if "templates" not in problems else "error",
        },
    }
    return jsonify(payload), 200 if not problems else 503
