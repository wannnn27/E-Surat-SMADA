"""Blueprint aplikasi admin & staf TU dengan proteksi RBAC fail-closed."""

from __future__ import annotations

import csv
import io
from typing import Any, Mapping

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.utils import secure_filename

from backend.config import DATE_RE, MAX_QUERY_LENGTH, MAX_TEMPLATE_BYTES, TEMPLATE_KEY_RE
from backend.database import _is_postgres
from backend.errors import RequestValidationError
from backend.registry import JENIS_SURAT
from backend.repositories.archive_repository import document_response, load_document
from backend.repositories.history_repository import (
    load_admin_overview,
    load_archive_file_formats,
    load_history_detail,
    load_history_export,
    load_history_page,
)
from backend.repositories.letter_repository import cancel_letter
from backend.repositories.template_repository import (
    activate_custom_template,
    delete_custom_template,
    load_custom_template_blob,
    load_inactive_custom_templates,
    save_custom_template,
)
from backend.security import (
    AUTH_ROLES,
    USERNAME_RE,
    is_admin_host_request,
    public_portal_url,
    require_admin,
    require_staff,
    staff_access_denied_response,
)
from backend.services.letter_service import _json_error, _request_value
from backend.services.master_data_service import filter_master_directory
from backend.services.template_service import validate_custom_template
from backend.utils import _normalize_text, _now, _validate_safe_text, format_admin_timestamp, format_tanggal_indo

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


@admin_bp.before_request
def enforce_admin_portal_access():
    """Proteksi default untuk seluruh route di bawah /admin."""

    if current_app.extensions.get("admin_hosts") and not is_admin_host_request():
        if request.path.startswith("/admin/api/") or request.is_json:
            return jsonify({"error": "Halaman tidak ditemukan"}), 404
        return render_template("shared/error.html", message="Halaman tidak ditemukan", status=404), 404
    if not session.get("authenticated") or session.get("role") not in AUTH_ROLES:
        return staff_access_denied_response()
    return None


def _admin_shell_context(active_page: str) -> dict[str, Any]:
    registry = current_app.extensions["letter_registry"]
    custom_count = sum(1 for info in registry.values() if info.get("is_custom"))
    return {
        "active_page": active_page,
        "username": session.get("username", "admin"),
        "role": session.get("role", "admin"),
        "public_portal_url": public_portal_url(),
        "account_count": len(current_app.extensions["auth_users"]),
        "database_label": (
            "PostgreSQL / Supabase"
            if _is_postgres(current_app.config["DATABASE"])
            else "SQLite lokal"
        ),
        "auth_source": (
            "File akun privat"
            if current_app.config.get("AUTH_USERS_FILE")
            else "Environment deployment"
        ),
        "builtin_template_count": len(JENIS_SURAT),
        "custom_template_count": custom_count,
        "total_template_count": len(registry),
    }


def _render_templates_page(
    *, error: str | None = None, field_errors: Mapping[str, str] | None = None, status: int = 200
):
    state = current_app.extensions["esurat_data"]
    registry = current_app.extensions["letter_registry"]
    custom = [dict(info, key=key) for key, info in registry.items() if info.get("is_custom")]
    inactive_templates = load_inactive_custom_templates(current_app.config["DATABASE"])
    for item in inactive_templates:
        item["updated_at_display"] = format_admin_timestamp(item.get("updated_at"))
    builtin = [dict(info, key=key) for key, info in JENIS_SURAT.items()]
    context = _admin_shell_context("templates")
    context.update(
        {
            "custom_templates": custom,
            "inactive_templates": inactive_templates,
            "builtin_templates": builtin,
            "archive_codes": state["kode_arsip"],
            "error": error,
            "field_errors": dict(field_errors or {}),
            "success": request.args.get("success", ""),
        }
    )
    return render_template("admin/templates.html", **context), status


def _parse_page_param() -> int:
    try:
        return max(1, int(request.args.get("page", "1")))
    except ValueError:
        return 1


@admin_bp.get("")
def dashboard():
    state = current_app.extensions["esurat_data"]
    context = _admin_shell_context("dashboard")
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
    return render_template("admin/dashboard.html", **context)


@admin_bp.get("/master-data")
def master_data():
    state = current_app.extensions["esurat_data"]
    kind = _request_value(request.args, "kind", "guru") or "guru"
    query = _request_value(request.args, "q")
    if len(query) > MAX_QUERY_LENGTH:
        raise RequestValidationError("Pencarian data master maksimal 100 karakter")
    directory = filter_master_directory(state, kind, query, _parse_page_param())
    page = directory["page"]
    pages = directory["pages"]
    context = _admin_shell_context("master")
    context.update(
        {
            "directory": directory,
            "directory_previous": (
                url_for("admin.master_data", kind=kind, q=query, page=page - 1)
                if page > 1
                else ""
            ),
            "directory_next": (
                url_for("admin.master_data", kind=kind, q=query, page=page + 1)
                if page < pages
                else ""
            ),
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
    return render_template("admin/master.html", **context)


@admin_bp.get("/guide")
def guide():
    return render_template("admin/guide.html", **_admin_shell_context("guide"))


@admin_bp.get("/templates")
@require_admin
def templates():
    return _render_templates_page()


@admin_bp.post("/templates")
@require_admin
def template_upload():
    state = current_app.extensions["esurat_data"]
    upload = request.files.get("template_file")
    raw_filename = (upload.filename or "").strip() if upload else ""
    filename = secure_filename(raw_filename) if raw_filename else ""
    content = upload.read(MAX_TEMPLATE_BYTES + 1) if upload else b""
    if raw_filename and not filename.casefold().endswith(".docx"):
        return _render_templates_page(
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
        existing_template = current_app.extensions["letter_registry"].get(template["key"])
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
                raise RequestValidationError("Template belum valid", {"key": key_error}, 422)
        save_custom_template(current_app.config["DATABASE"], template)
        current_app.extensions["refresh_custom_templates"]()
    except RequestValidationError as exc:
        return _render_templates_page(
            error=exc.message,
            field_errors=exc.field_errors,
            status=exc.status_code,
        )
    return redirect(url_for("admin.templates", success="Template berhasil disimpan"))


@admin_bp.post("/templates/<key>/delete")
@require_admin
def template_delete(key: str):
    if request.form.get("confirm") != "DELETE":
        raise RequestValidationError("Konfirmasi penonaktifan diperlukan", status_code=422)
    info = current_app.extensions["letter_registry"].get(key)
    if info is None or not info.get("is_custom"):
        raise RequestValidationError("Template kustom tidak ditemukan", status_code=404)
    delete_custom_template(current_app.config["DATABASE"], key)
    current_app.extensions["refresh_custom_templates"]()
    return redirect(url_for("admin.templates", success="Template berhasil dinonaktifkan"))


@admin_bp.post("/templates/<key>/activate")
@require_admin
def template_activate(key: str):
    if not TEMPLATE_KEY_RE.fullmatch(key):
        raise RequestValidationError("Template kustom tidak ditemukan", status_code=404)
    if request.form.get("confirm") != "ACTIVATE":
        raise RequestValidationError("Konfirmasi pengaktifan kembali diperlukan", status_code=422)
    if not activate_custom_template(current_app.config["DATABASE"], key):
        raise RequestValidationError("Template nonaktif tidak ditemukan", status_code=404)
    current_app.extensions["refresh_custom_templates"]()
    return redirect(url_for("admin.templates", success="Template berhasil diaktifkan kembali"))


@admin_bp.get("/templates/<key>/download")
@require_admin
def template_download(key: str):
    if not TEMPLATE_KEY_RE.fullmatch(key):
        raise RequestValidationError("Template kustom tidak ditemukan", status_code=404)
    template_file = load_custom_template_blob(current_app.config["DATABASE"], key)
    if template_file is None:
        raise RequestValidationError("Template kustom tidak ditemukan", status_code=404)
    filename = secure_filename(str(template_file["filename"])) or f"{key}.docx"
    return send_file(
        io.BytesIO(template_file["content"]),
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@admin_bp.get("/history")
def history():
    page = _parse_page_param()
    history_data = load_history_page(page, 20, request.args, clamp_page=True)
    archive_formats = (
        load_archive_file_formats([item["id"] for item in history_data["items"]])
        if session.get("role") == "admin"
        else {}
    )
    for item in history_data["items"]:
        item["created_at_display"] = format_admin_timestamp(item.get("created_at"))
        item["has_file"] = item["id"] in archive_formats
        item["file_format"] = archive_formats.get(item["id"], "")

    filters = {
        "q": _request_value(request.args, "q"),
        "status": _request_value(request.args, "status").casefold(),
        "jenis": _request_value(request.args, "jenis"),
        "operator": _request_value(request.args, "operator"),
        "start": _request_value(request.args, "start"),
        "end": _request_value(request.args, "end"),
    }
    filter_args: dict[str, Any] = {key: value for key, value in filters.items() if value}
    context = _admin_shell_context("history")
    context.update(
        {
            "history": history_data,
            "filters": filters,
            "letter_types": [
                {"key": key, "label": info["label"]}
                for key, info in current_app.extensions["letter_registry"].items()
            ],
            "export_url": url_for("admin.api_export_history", **filter_args),
            "previous_url": (
                url_for("admin.history", page=history_data["page"] - 1, **filter_args)
                if history_data["page"] > 1
                else ""
            ),
            "next_url": (
                url_for("admin.history", page=history_data["page"] + 1, **filter_args)
                if history_data["page"] < history_data["pages"]
                else ""
            ),
            "success": _request_value(request.args, "success"),
            "error": _request_value(request.args, "error"),
        }
    )
    return render_template("admin/history.html", **context)


@admin_bp.get("/archive")
@require_admin
def archive():
    page = _parse_page_param()
    history_data = load_history_page(
        page, 20, request.args, clamp_page=True, force_status="generated"
    )
    archive_formats = load_archive_file_formats([item["id"] for item in history_data["items"]])
    for item in history_data["items"]:
        item["created_at_display"] = format_admin_timestamp(item.get("created_at"))
        item["has_file"] = item["id"] in archive_formats
        item["file_format"] = archive_formats.get(item["id"], "")

    filters = {
        "q": _request_value(request.args, "q"),
        "jenis": _request_value(request.args, "jenis"),
        "operator": _request_value(request.args, "operator"),
        "start": _request_value(request.args, "start"),
        "end": _request_value(request.args, "end"),
    }
    filter_args: dict[str, Any] = {key: value for key, value in filters.items() if value}
    context = _admin_shell_context("archive")
    context.update(
        {
            "history": history_data,
            "filters": filters,
            "letter_types": [
                {"key": key, "label": info["label"]}
                for key, info in current_app.extensions["letter_registry"].items()
            ],
            "export_url": url_for("admin.api_export_history", status="generated", **filter_args),
            "previous_url": (
                url_for("admin.archive", page=history_data["page"] - 1, **filter_args)
                if history_data["page"] > 1
                else ""
            ),
            "next_url": (
                url_for("admin.archive", page=history_data["page"] + 1, **filter_args)
                if history_data["page"] < history_data["pages"]
                else ""
            ),
            "success": _request_value(request.args, "success"),
            "error": _request_value(request.args, "error"),
        }
    )
    return render_template("admin/archive.html", **context)


@admin_bp.get("/archive/<int:record_id>/download")
@require_admin
def archive_download(record_id: int):
    document = load_document(record_id)
    if document is None:
        raise RequestValidationError(
            "File surat tidak tersedia pada arsip digital",
            {"archive": "record lama hanya memiliki metadata riwayat"},
            404,
        )
    return document_response(document)


@admin_bp.get("/history/<int:record_id>")
def history_detail(record_id: int):
    item = load_history_detail(record_id)
    if item is None:
        raise RequestValidationError("Riwayat surat tidak ditemukan", status_code=404)
    archive_formats = (
        load_archive_file_formats([record_id])
        if session.get("role") == "admin" and item.get("status") == "generated"
        else {}
    )
    has_archive_file = record_id in archive_formats
    return render_template(
        "admin/history_detail.html",
        item=item,
        has_archive_file=has_archive_file,
        archive_format=archive_formats.get(record_id, ""),
        success=_request_value(request.args, "success"),
        error=_request_value(request.args, "error"),
        **_admin_shell_context("history"),
    )


def _extract_history_return_args() -> dict[str, Any]:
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
    return return_args


@admin_bp.post("/history/<int:record_id>/cancel")
@require_admin
def history_cancel(record_id: int):
    return_to_detail = request.form.get("return_to") == "detail"
    return_args = {} if return_to_detail else _extract_history_return_args()

    def redirect_target(**extra: Any):
        if return_to_detail:
            return redirect(url_for("admin.history_detail", record_id=record_id, **extra))
        return redirect(url_for("admin.history", **return_args, **extra))

    reason = _normalize_text(request.form.get("reason", ""))
    reason_error = _validate_safe_text(reason, max_length=300)
    if request.form.get("confirm") != "CANCEL":
        return redirect_target(
            error="Centang konfirmasi bahwa nomor surat tidak akan digunakan kembali."
        )
    if reason_error or len(reason) < 5:
        return redirect_target(error=reason_error or "Alasan pembatalan minimal 5 karakter.")
    try:
        cancel_letter(record_id, reason)
    except RequestValidationError as exc:
        return redirect_target(error=exc.message)
    return redirect_target(
        success="Surat berhasil dibatalkan; nomor tetap tersimpan dalam riwayat."
    )


def _export_history_csv_response():
    rows = load_history_export(request.args)

    def safe_csv_cell(value: Any) -> str:
        text_value = "" if value is None else str(value)
        if text_value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")) or text_value.startswith(
            ("\t", "\r", "\n")
        ):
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
    writer.writerows([safe_csv_cell(row[column]) for column in export_columns] for row in rows)
    filename = f"riwayat-surat-{_now().date().isoformat()}.csv"
    return current_app.response_class(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@admin_bp.get("/api/history")
def api_list_history():
    try:
        page = int(request.args.get("page", "1"))
        per_page = int(request.args.get("per_page", "25"))
    except ValueError:
        return _json_error("Paginasi riwayat tidak valid", 400)
    if page < 1 or not 1 <= per_page <= 100:
        return _json_error("Paginasi riwayat di luar batas", 400)
    return jsonify(load_history_page(page, per_page, request.args))


@admin_bp.get("/api/history/export.csv")
def api_export_history():
    return _export_history_csv_response()


@admin_bp.post("/api/history/<int:record_id>/cancel")
@require_admin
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
    cancelled = cancel_letter(record_id, reason)
    return jsonify(
        {
            "ok": True,
            "id": cancelled.get("id"),
            "status": cancelled.get("status"),
            "cancelled_at": cancelled.get("cancelled_at"),
            "cancelled_by": cancelled.get("cancelled_by"),
        }
    )


def register_admin_api_aliases(app) -> None:
    """Daftarkan alias API riwayat lama di bawah /api/* dengan otorisasi identik."""

    app.add_url_rule(
        "/api/list/riwayat",
        endpoint="api_list_riwayat",
        view_func=require_staff(api_list_history),
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/history/export.csv",
        endpoint="api_export_history",
        view_func=require_staff(api_export_history),
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/history/<int:record_id>/cancel",
        endpoint="api_cancel_history",
        view_func=require_admin(api_cancel_history),
        methods=["POST"],
    )
