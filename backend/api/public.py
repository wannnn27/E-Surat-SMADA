"""Blueprint aplikasi publik untuk pencarian NIP/NIS, pratinjau, dan pembuatan surat."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, send_file, session, url_for

from backend.config import MAX_QUERY_LENGTH
from backend.database import DATABASE_ERRORS
from backend.errors import RequestValidationError
from backend.repositories.archive_repository import store_generated_document
from backend.repositories.letter_repository import mark_letter_status, reserve_letter
from backend.security import is_admin_host_request, is_public_host_request, require_staff
from backend.services.letter_service import (
    _json_error,
    _public_info,
    _public_person,
    _request_value,
    _validate_request,
    build_letter_filename,
)
from backend.services.master_data_service import (
    list_kode_arsip_records,
    search_person_records,
)
from backend.services.pdf_rendering import render_pdf_from_docx
from backend.utils import _normalize_text, _now

public_bp = Blueprint("public", __name__)


def _current_role() -> str:
    """Peran efektif request; pengguna anonim selalu ``user``."""

    if session.get("authenticated"):
        role = str(session.get("role", "user"))
        if role in {"admin", "operator"}:
            return role
    return "user"


@public_bp.get("/")
def index():
    if (
        current_app.extensions.get("admin_hosts")
        and is_admin_host_request()
        and not is_public_host_request()
    ):
        return redirect(url_for("admin.dashboard"))

    role = _current_role()
    today_iso = _now().date().isoformat()
    registry = {
        key: _public_info(key, info, today_iso, combined=False, role=role)
        for key, info in current_app.extensions["letter_registry"].items()
    }
    return render_template(
        "public/index.html",
        jenis_surat=registry,
        auth_enabled=bool(current_app.config["AUTH_ENABLED"]),
        username=session.get("username", ""),
        role=role,
    )


@public_bp.get("/api/search")
def api_search():
    kategori = _request_value(request.args, "kategori", "guru")
    if kategori not in {"guru", "murid"}:
        return _json_error("Kategori pencarian tidak valid", 400, {"kategori": "guru atau murid"})
    query = _request_value(request.args, "q")
    if len(query) < 2:
        return jsonify([])
    if len(query) > MAX_QUERY_LENGTH:
        return _json_error("Kueri pencarian terlalu panjang", 400, {"q": "maksimal 100 karakter"})
    state = current_app.extensions["esurat_data"]
    return jsonify(search_person_records(state, kategori, query))


@public_bp.get("/api/list/kode_arsip")
@require_staff
def api_list_kode_arsip():
    """Katalog klasifikasi arsip hanya untuk staf TU, bukan pengguna publik."""

    query = _request_value(request.args, "q")
    if len(query) > MAX_QUERY_LENGTH:
        return _json_error("Kueri pencarian terlalu panjang", 400, {"q": "maksimal 100 karakter"})
    state = current_app.extensions["esurat_data"]
    return jsonify(list_kode_arsip_records(state, query))


@public_bp.get("/api/fields/<jenis>")
def api_fields(jenis: str):
    info = current_app.extensions["letter_registry"].get(jenis)
    if info is None:
        return _json_error("Jenis surat tidak ditemukan", 404, {"jenis_surat": "tidak terdaftar"})
    return jsonify(
        _public_info(
            jenis,
            info,
            _now().date().isoformat(),
            combined=True,
            role=_current_role(),
        )
    )


@public_bp.post("/api/preview_render")
def api_preview_render():
    role = _current_role()
    validated = _validate_request(request.form, preview=True)
    info = _public_info(
        validated["jenis"],
        validated["info"],
        validated["normalized"]["tanggal_surat"],
        combined=True,
        role=role,
    )
    context = dict(validated["context"])
    if role not in {"admin", "operator"}:
        # Katalog kode arsip adalah data internal TU; ringkasan publik tidak perlu memuatnya.
        context.pop("kode_arsip", None)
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
            "context": context,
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


@public_bp.post("/generate")
def generate():
    from backend import application as app_module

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
        template_bytes = (Path(current_app.config["TEMPLATE_DIR"]) / str(info["template"])).read_bytes()
        expected_hash = current_app.extensions["builtin_template_hashes"][validated["jenis"]]
        if hashlib.sha256(template_bytes).hexdigest() != expected_hash:
            raise RequestValidationError(
                "Template surat telah berubah di server. Hubungi admin untuk memeriksa dan memuat ulang template.",
                {"jenis_surat": "template bawaan berubah"},
                409,
            )
        info["template_blob"] = template_bytes
    validated["info"] = info

    reservation = reserve_letter(validated)
    validated["context"]["nomor_surat"] = reservation["number"]
    should_mark = reservation["action"] != "generated"
    try:
        docx_buffer = app_module._render_letter(validated, reservation["number"])
        buf = render_pdf_from_docx(docx_buffer) if output_format == "pdf" else docx_buffer
    except Exception as exc:
        if should_mark:
            try:
                mark_letter_status(reservation["id"], "failed", str(exc))
            except DATABASE_ERRORS:
                current_app.logger.exception("Gagal mencatat status render failed")
        current_app.logger.exception("Gagal merender template %s", validated["jenis"])
        if output_format == "pdf":
            return _json_error("PDF gagal dibuat; silakan coba unduh format Word", 500)
        return _json_error("Dokumen gagal dirender; tidak ada surat sukses yang dicatat", 500)

    # Revalidate even for repeated downloads in case an admin cancelled during render.
    mark_letter_status(reservation["id"], "generated")

    filename = build_letter_filename(validated, output_format)
    mimetype = (
        "application/pdf"
        if output_format == "pdf"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    document_content = buf.getvalue()
    try:
        store_generated_document(int(reservation["id"]), filename, mimetype, document_content)
    except DATABASE_ERRORS:
        current_app.logger.exception("Gagal menyimpan hasil surat ke arsip digital")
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
