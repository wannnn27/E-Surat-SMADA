"""Validasi request surat, penyusunan context template, dan penamaan berkas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Mapping

from flask import current_app, jsonify, request, session
from werkzeug.utils import secure_filename

from ..config import (
    ARCHIVE_CODE_RE,
    AUTO_NUMBER_PREVIEW,
    CUSTOM_NUMBER_RE,
    MAX_ID_LENGTH,
    MAX_TEXT_LENGTH,
    REQUEST_ID_RE,
)
from ..errors import RequestValidationError
from ..registry import JENIS_SURAT
from ..utils import _normalize_text, _now, _parse_iso_date, _validate_safe_text, format_tanggal_indo
from .master_data_service import public_person_payload


def _public_person(
    person: Mapping[str, str], kategori: str, *, directory: bool = False
) -> dict[str, str]:
    return public_person_payload(person, kategori, directory=directory)


def _common_fields(
    info: Mapping[str, Any], today_iso: str, *, role: str = "user"
) -> list[dict[str, Any]]:
    """Field bersama yang boleh dilihat sesuai peran pemanggil.

    Kode klasifikasi arsip dan nomor manual adalah data internal TU. Pengguna
    publik tidak menerima field tersebut; server mengisi kode arsip dari
    ``default_kode`` jenis surat.
    """

    fields: list[dict[str, Any]] = [
        {
            "name": "tanggal_surat",
            "label": "Tanggal Surat",
            "type": "date",
            "default": today_iso,
            "required": True,
        }
    ]
    if role in {"admin", "operator"}:
        fields.append(
            {
                "name": "kode_arsip",
                "label": "Kode Klasifikasi Arsip",
                "type": "archive",
                "default": info["default_kode"],
                "required": True,
            }
        )
    if role == "admin":
        fields.append(
            {
                "name": "nomor_surat_custom",
                "label": "Nomor Surat Manual (Opsional)",
                "type": "text",
                "default": "",
                "required": False,
                "max_length": 100,
            }
        )
    return fields


def _public_info(
    jenis: str,
    info: Mapping[str, Any],
    today_iso: str,
    *,
    combined: bool,
    role: str = "user",
) -> dict[str, Any]:
    public = {
        key: info[key]
        for key in (
            "label",
            "deskripsi",
            "kategori",
            "icon",
            "badge",
            "person_mode",
            "max_people",
            "is_custom",
        )
        if key in info
    }
    specific = []
    for raw_field in info["fields"]:
        field = dict(raw_field, required=raw_field.get("required", True))
        if "max_length" in field:
            field["maxlength"] = field["max_length"]
        specific.append(field)
    public["fields"] = (
        _common_fields(info, today_iso, role=role) + specific if combined else specific
    )
    public["key"] = jenis
    return public


def _json_error(message: str, status: int, field_errors: Mapping[str, str] | None = None):
    payload: dict[str, Any] = {"error": message}
    if field_errors:
        payload["field_errors"] = dict(field_errors)
    return jsonify(payload), status


def _request_value(form_data: Mapping[str, Any], name: str, default: str = "") -> str:
    value = form_data.get(name, default)
    return _normalize_text(value) if value is not None else ""


def _request_values(form_data: Mapping[str, Any], name: str) -> list[str]:
    if hasattr(form_data, "getlist"):
        raw_values = form_data.getlist(name)
    else:
        value = form_data.get(name, [])
        raw_values = value if isinstance(value, (list, tuple)) else [value]
    normalized = [_normalize_text(value) for value in raw_values]
    return [value for value in normalized if value]


def _person_mode(info: Mapping[str, Any]) -> str:
    mode = str(info.get("person_mode", "")).casefold()
    if mode in {"none", "single", "multiple"}:
        return mode
    try:
        return "multiple" if int(info.get("max_people", 1)) > 1 else "single"
    except (TypeError, ValueError):
        return "single"


def _max_people(info: Mapping[str, Any]) -> int | None:
    raw = info.get("max_people")
    if raw in {None, ""}:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _validate_request(form_data: Mapping[str, Any], *, preview: bool) -> dict[str, Any]:
    state = current_app.extensions["esurat_data"]
    field_errors: dict[str, str] = {}

    jenis = _request_value(form_data, "jenis_surat")
    registry = current_app.extensions.get("letter_registry", JENIS_SURAT)
    info = registry.get(jenis)
    if info is None:
        raise RequestValidationError(
            "Jenis surat tidak valid", {"jenis_surat": "pilih jenis yang tersedia"}
        )

    posted_category = _request_value(form_data, "kategori")
    if posted_category and posted_category not in {"guru", "murid", "umum"}:
        field_errors["kategori"] = "kategori harus guru, murid, atau umum"
    elif posted_category and posted_category != info["kategori"]:
        field_errors["kategori"] = "kategori tidak sesuai jenis surat"

    mode = _person_mode(info)
    id_value = _request_value(form_data, "id_value")
    people: list[dict[str, str]] = []
    person: dict[str, str] | None
    if mode == "none":
        person = None
        id_value = ""
    elif mode == "multiple":
        posted_person_ids = _request_values(form_data, "person_ids")
        legacy_student_ids = _request_values(form_data, "student_ids")
        identifier_field = "person_ids" if posted_person_ids else "student_ids"
        person_ids = posted_person_ids or legacy_student_ids or ([id_value] if id_value else [])
        maximum = _max_people(info)
        if not person_ids:
            field_errors[identifier_field] = "pilih minimal satu personel"
        elif maximum is not None and len(person_ids) > maximum:
            field_errors[identifier_field] = f"maksimal {maximum} personel dalam satu surat"
        elif len(set(person_ids)) != len(person_ids):
            field_errors[identifier_field] = "personel yang sama tidak boleh dipilih dua kali"
        else:
            for person_id in person_ids:
                if len(person_id) > MAX_ID_LENGTH or not person_id.isdigit():
                    field_errors[identifier_field] = "setiap identifier personel harus berupa angka"
                    break
                if info["kategori"] == "guru":
                    selected = state["guru_by_nip"].get(person_id)
                else:
                    selected = state["murid_by_nis"].get(person_id) or state[
                        "murid_by_nisn"
                    ].get(person_id)
                if selected is None:
                    field_errors[identifier_field] = f"data personel {person_id} tidak ditemukan"
                    break
                people.append(selected)
        person = people[0] if people else None
        if person is not None:
            id_value = person.get("nip") or person.get("nis") or id_value
    else:
        if not id_value or len(id_value) > MAX_ID_LENGTH or not id_value.isdigit():
            field_errors["id_value"] = "identifier wajib berupa angka yang valid"
            person = None
        elif info["kategori"] == "guru":
            person = state["guru_by_nip"].get(id_value)
        else:
            person = state["murid_by_nis"].get(id_value) or state["murid_by_nisn"].get(id_value)
        if id_value and person is None and "id_value" not in field_errors:
            field_errors["id_value"] = "data personel tidak ditemukan"
        if person is not None:
            people = [person]

    today_iso = _now().date().isoformat()
    tanggal_surat_iso = _request_value(form_data, "tanggal_surat", today_iso) or today_iso
    try:
        _parse_iso_date(tanggal_surat_iso)
    except ValueError:
        field_errors["tanggal_surat"] = "gunakan format tanggal YYYY-MM-DD yang valid"

    default_kode = str(info["default_kode"])
    posted_kode = _request_value(form_data, "kode_arsip")
    if session.get("authenticated") and session.get("role") in {"admin", "operator"}:
        kode_arsip = posted_kode or default_kode
    else:
        # Pengguna publik tidak boleh memilih atau menebak katalog kode arsip.
        kode_arsip = default_kode
        if posted_kode and posted_kode != default_kode:
            field_errors["kode_arsip"] = (
                "kode klasifikasi ditentukan otomatis oleh sistem"
            )
    if not ARCHIVE_CODE_RE.fullmatch(kode_arsip) or kode_arsip not in state["kode_by_value"]:
        field_errors["kode_arsip"] = "kode klasifikasi tidak terdaftar pada master arsip"

    custom_number = _request_value(form_data, "nomor_surat_custom")
    if custom_number and not CUSTOM_NUMBER_RE.fullmatch(custom_number):
        field_errors["nomor_surat_custom"] = (
            "gunakan 3-100 karakter berupa huruf, angka, spasi, titik, garis, atau slash"
        )
    elif custom_number and session.get("role") != "admin":
        field_errors["nomor_surat_custom"] = "nomor manual hanya dapat diisi oleh admin"

    for protected in ("nama_kepsek", "nip_kepsek"):
        if _request_value(form_data, protected):
            field_errors[protected] = "nilai penandatangan dikelola oleh sistem"

    normalized_fields: dict[str, str] = {}
    context_fields: dict[str, str] = {}
    date_values: dict[str, datetime] = {}
    for definition in info["fields"]:
        name = str(definition["name"])
        value = _request_value(form_data, name, str(definition.get("default", "")))
        required = bool(definition.get("required", True))
        if definition["type"] == "date":
            if not value and required:
                field_errors[name] = "tanggal wajib diisi"
                continue
            try:
                parsed = _parse_iso_date(value)
            except ValueError:
                field_errors[name] = "gunakan format tanggal YYYY-MM-DD yang valid"
                continue
            date_values[name] = parsed
            normalized_fields[name] = value
            context_fields[name] = format_tanggal_indo(value)
        elif definition["type"] == "select":
            if value not in definition.get("options", []):
                field_errors[name] = "pilihan tidak valid"
                continue
            normalized_fields[name] = value
            context_fields[name] = value
        else:
            error = _validate_safe_text(
                value,
                max_length=int(definition.get("max_length", MAX_TEXT_LENGTH)),
                allow_empty=not required,
            )
            if error:
                field_errors[name] = error
                continue
            normalized_fields[name] = value
            context_fields[name] = value

    if date_values.get("tanggal_mulai") and date_values.get("tanggal_selesai"):
        if date_values["tanggal_selesai"] < date_values["tanggal_mulai"]:
            field_errors["tanggal_selesai"] = "tidak boleh lebih awal dari tanggal mulai"

    request_id = _request_value(form_data, "request_id") or request.headers.get(
        "X-Request-ID", ""
    ).strip()
    if request_id and not REQUEST_ID_RE.fullmatch(request_id):
        field_errors["request_id"] = "request_id harus 8-64 karakter aman"
    if not request_id and not preview:
        request_id = str(uuid.uuid4())

    if field_errors:
        raise RequestValidationError("Data surat belum valid", field_errors, 422)
    if mode != "none" and person is None:
        raise RequestValidationError(
            "Data personel tidak tersedia", {"id_value": "pilih personel resmi"}, 422
        )

    context: dict[str, Any] = dict(person or {})
    for legacy_key in (
        "nip",
        "nis",
        "nisn",
        "kelas",
        "jabatan",
        "golongan",
        "ttl",
        "jk",
        "agama",
        "keperluan",
        "nama_wali",
    ):
        context.setdefault(legacy_key, "")
    context.update(context_fields)
    context["people"] = [dict(item) for item in people]
    context["students"] = [
        {
            "nama": student.get("nama", ""),
            "nis": student.get("nis", ""),
            "nisn": student.get("nisn", ""),
            "kelas": student.get("kelas", ""),
        }
        for student in people
        if info["kategori"] == "murid"
    ]
    context.update(
        {str(key): str(value) for key, value in info.get("context_defaults", {}).items()}
    )
    context["tanggal_surat"] = format_tanggal_indo(tanggal_surat_iso)
    context["tanggal_surat_iso"] = tanggal_surat_iso
    context["kode_arsip"] = kode_arsip
    context["nomor_surat_custom"] = custom_number
    context["nomor_surat"] = custom_number or AUTO_NUMBER_PREVIEW

    signer_kind = str(info["signer"])
    if signer_kind == "pemohon":
        if person is None:
            raise RequestValidationError(
                "Penandatangan pemohon memerlukan personel",
                {"id_value": "pilih personel resmi"},
                422,
            )
        signer = {
            "nama": person["nama"],
            "nip": person.get("nip", ""),
            "jabatan": person.get("jabatan", "Pemohon"),
            "peran": "Pemohon",
        }
    elif signer_kind == "wali":
        signer = {
            "nama": normalized_fields["nama_wali"],
            "nip": "",
            "jabatan": "Orang Tua / Wali",
            "peran": "Orang Tua / Wali",
        }
    else:
        kepsek = state["kepsek"]
        signer = {
            "nama": kepsek["nama"],
            "nip": kepsek["nip"],
            "jabatan": kepsek["jabatan"],
            "peran": "Kepala Sekolah",
        }
    context["penandatangan"] = signer
    context["nama_penandatangan"] = signer["nama"]
    context["nip_penandatangan"] = signer["nip"]
    context["jabatan_penandatangan"] = signer["jabatan"]
    context["peran_penandatangan"] = signer["peran"]
    context["penandatangan_nama"] = signer["nama"]
    context["penandatangan_jabatan"] = signer["peran"]
    context["penandatangan_id"] = signer["nip"]
    context["penandatangan_id_label"] = "NIP." if signer["nip"] else ""
    context["nama_kepsek"] = state["kepsek"]["nama"]
    context["nip_kepsek"] = state["kepsek"]["nip"]

    normalized = {
        "jenis_surat": jenis,
        "kategori": info["kategori"],
        "id_value": (person.get("nip") or person.get("nis") or id_value) if person else "",
        "person_ids": [item.get("nip") or item.get("nis") or "" for item in people]
        if mode == "multiple"
        else [],
        "student_ids": [student.get("nis", "") for student in people]
        if mode == "multiple" and info["kategori"] == "murid"
        else [],
        "tanggal_surat": tanggal_surat_iso,
        "kode_arsip": kode_arsip,
        "nomor_surat_custom": custom_number,
        "request_id": request_id,
        "fields": normalized_fields,
    }
    return {
        "jenis": jenis,
        "info": info,
        "person": person,
        "people": people,
        "signer": signer,
        "context": context,
        "normalized": normalized,
    }


def build_letter_filename(validated: Mapping[str, Any], output_format: str) -> str:
    """Bangun nama berkas unduhan aman sesuai subjek dan format keluaran."""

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
    return f"{validated['jenis']}_{safe_name}"[: 180 - len(extension)] + extension


def get_surat_context(form_data: Mapping[str, Any]):
    """Compatibility wrapper untuk pemanggil lama; route baru memakai exception JSON."""

    try:
        validated = _validate_request(form_data, preview=True)
    except RequestValidationError as exc:
        return None, None, exc.message, exc.status_code
    return validated["info"], validated["context"], validated["person"], 200
