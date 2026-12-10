"""Repository CRUD dan fingerprinting template DOCX kustom di database."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from .. import database as db
from ..errors import RequestValidationError
from ..security import _current_actor
from ..utils import _now


def load_custom_templates(database: Path | str) -> dict[str, dict[str, Any]]:
    postgres = db._is_postgres(database)
    table = db._table("custom_templates", postgres)
    conn = db._connect_db(database)
    try:
        rows = conn.execute(
            f"SELECT key, label, description, category, default_code, signer, "
            f"person_mode, max_people, fields_json, "
            f"filename, content, sha256 FROM {table} WHERE active = "
            + ("TRUE" if postgres else "1")
        ).fetchall()
    finally:
        conn.close()
    templates: dict[str, dict[str, Any]] = {}
    for row in rows:
        fields = row["fields_json"]
        if isinstance(fields, str):
            fields = json.loads(fields)
        templates[str(row["key"])] = {
            "label": str(row["label"]),
            "deskripsi": str(row["description"]),
            "kategori": str(row["category"]),
            "icon": "fa-file-word",
            "badge": "Template Admin",
            "template": str(row["filename"]),
            "default_kode": str(row["default_code"]),
            "signer": str(row["signer"]),
            "person_mode": str(row["person_mode"] or "single"),
            "max_people": row["max_people"],
            "fields": list(fields),
            "template_blob": bytes(row["content"]),
            "template_hash": str(row["sha256"]),
            "is_custom": True,
        }
    return templates


def load_inactive_custom_templates(database: Path | str) -> list[dict[str, Any]]:
    """Muat metadata template kustom yang sedang dinonaktifkan tanpa blob DOCX."""

    postgres = db._is_postgres(database)
    table = db._table("custom_templates", postgres)
    conn = db._connect_db(database)
    try:
        rows = conn.execute(
            f"SELECT key, label, description, category, default_code, signer, "
            f"person_mode, max_people, filename, updated_at, created_by "
            f"FROM {table} WHERE active = "
            + ("FALSE" if postgres else "0")
            + " ORDER BY updated_at DESC, key"
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "key": str(row["key"]),
            "label": str(row["label"]),
            "deskripsi": str(row["description"]),
            "kategori": str(row["category"]),
            "default_kode": str(row["default_code"]),
            "signer": str(row["signer"]),
            "person_mode": str(row["person_mode"] or "single"),
            "max_people": row["max_people"],
            "template": str(row["filename"]),
            "updated_at": row["updated_at"],
            "created_by": str(row["created_by"] or ""),
        }
        for row in rows
    ]


def load_custom_template_blob(database: Path | str, key: str) -> dict[str, Any] | None:
    """Ambil nama berkas dan isi DOCX template kustom berdasarkan key."""

    postgres = db._is_postgres(database)
    table = db._table("custom_templates", postgres)
    conn = db._connect_db(database)
    try:
        row = conn.execute(
            db._sql(
                f"SELECT key, filename, content FROM {table} WHERE key = ?",
                postgres,
            ),
            (key,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "key": str(row["key"]),
        "filename": str(row["filename"]),
        "content": bytes(row["content"]),
    }


def custom_templates_fingerprint(templates: Mapping[str, Mapping[str, Any]]) -> str:
    """Fingerprint metadata katalog tanpa menyertakan blob DOCX."""

    material = [
        {
            "key": key,
            "label": str(info["label"]),
            "description": str(info["deskripsi"]),
            "category": str(info["kategori"]),
            "default_code": str(info["default_kode"]),
            "signer": str(info["signer"]),
            "person_mode": str(info.get("person_mode", "single")),
            "max_people": info.get("max_people"),
            "fields": list(info["fields"]),
            "filename": str(info["template"]),
            "sha256": str(info["template_hash"]),
        }
        for key, info in sorted(templates.items())
    ]
    encoded = json.dumps(
        material,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_custom_templates_fingerprint(database: Path | str) -> str:
    """Baca fingerprint katalog dengan query ringan, tanpa mengambil content BYTEA/BLOB."""

    postgres = db._is_postgres(database)
    table = db._table("custom_templates", postgres)
    conn = db._connect_db(database)
    try:
        rows = conn.execute(
            db._sql(
                f"SELECT key, label, description, category, default_code, signer, "
                f"person_mode, max_people, fields_json, filename, sha256 FROM {table} "
                f"WHERE active = {'TRUE' if postgres else '1'} ORDER BY key",
                postgres,
            )
        ).fetchall()
    finally:
        conn.close()
    templates: dict[str, dict[str, Any]] = {}
    for row in rows:
        fields = row["fields_json"]
        if isinstance(fields, str):
            fields = json.loads(fields)
        templates[str(row["key"])] = {
            "label": str(row["label"]),
            "deskripsi": str(row["description"]),
            "kategori": str(row["category"]),
            "default_kode": str(row["default_code"]),
            "signer": str(row["signer"]),
            "person_mode": str(row["person_mode"] or "single"),
            "max_people": row["max_people"],
            "fields": list(fields),
            "template": str(row["filename"]),
            "template_hash": str(row["sha256"]),
        }
    return custom_templates_fingerprint(templates)


def save_custom_template(database: Path | str, template: Mapping[str, Any]) -> None:
    postgres = db._is_postgres(database)
    table = db._table("custom_templates", postgres)
    actor, actor_role = _current_actor()
    if actor_role != "admin":
        raise RequestValidationError("Akses admin diperlukan", {"role": "admin diperlukan"}, 403)
    now_iso = _now().isoformat(timespec="seconds")
    content = bytes(template["template_blob"])
    digest = hashlib.sha256(content).hexdigest()
    fields_json = json.dumps(template["fields"], ensure_ascii=False, separators=(",", ":"))
    values = (
        template["key"],
        template["label"],
        template["deskripsi"],
        template["kategori"],
        template["default_kode"],
        template["signer"],
        template.get("person_mode", "single"),
        template.get("max_people"),
        fields_json,
        template["template"],
        content,
        digest,
        now_iso,
        now_iso,
        actor,
    )
    placeholder = "?::jsonb" if postgres else "?"
    query = f"""
        INSERT INTO {table} (
            key, label, description, category, default_code, signer, person_mode,
            max_people, fields_json,
            filename, content, sha256, active, created_at, updated_at, created_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, {placeholder}, ?, ?, ?, {'TRUE' if postgres else '1'}, ?, ?, ?)
        ON CONFLICT (key) DO UPDATE SET
            label = EXCLUDED.label,
            description = EXCLUDED.description,
            category = EXCLUDED.category,
            default_code = EXCLUDED.default_code,
            signer = EXCLUDED.signer,
            person_mode = EXCLUDED.person_mode,
            max_people = EXCLUDED.max_people,
            fields_json = EXCLUDED.fields_json,
            filename = EXCLUDED.filename,
            content = EXCLUDED.content,
            sha256 = EXCLUDED.sha256,
            active = EXCLUDED.active,
            updated_at = EXCLUDED.updated_at,
            created_by = EXCLUDED.created_by
    """
    conn = db._connect_db(database)
    try:
        db._begin_write(conn, postgres)
        conn.execute(db._sql(query, postgres), values)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _set_custom_template_active(database: Path | str, key: str, *, active: bool) -> bool:
    actor_role = _current_actor()[1]
    if actor_role != "admin":
        raise RequestValidationError("Akses admin diperlukan", {"role": "admin diperlukan"}, 403)
    postgres = db._is_postgres(database)
    table = db._table("custom_templates", postgres)
    conn = db._connect_db(database)
    try:
        db._begin_write(conn, postgres)
        target_state = ("TRUE" if postgres else "1") if active else ("FALSE" if postgres else "0")
        previous_state = ("FALSE" if postgres else "0") if active else ("TRUE" if postgres else "1")
        cursor = conn.execute(
            db._sql(
                f"UPDATE {table} SET active = {target_state}, updated_at = ? "
                f"WHERE key = ? AND active = {previous_state}",
                postgres,
            ),
            (_now().isoformat(timespec="seconds"), key),
        )
        changed = cursor.rowcount > 0
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_custom_template(database: Path | str, key: str) -> bool:
    """Nonaktifkan template kustom sambil mempertahankan berkas sumber untuk audit."""

    return _set_custom_template_active(database, key, active=False)


def activate_custom_template(database: Path | str, key: str) -> bool:
    """Aktifkan kembali template kustom yang sebelumnya dinonaktifkan."""

    return _set_custom_template_active(database, key, active=True)
