"""Aturan penyimpanan, verifikasi, dan pembacaan dokumen arsip."""

from __future__ import annotations

import hashlib
import hmac
import io
from typing import Any

from flask import current_app, send_file

from .database import _connect_db, _is_postgres, _sql, _table
from .errors import RequestValidationError
from .utils import _now


def store_generated_document(
    record_id: int, filename: str, mimetype: str, content: bytes
) -> None:
    """Simpan satu salinan final untuk surat yang statusnya generated."""

    database = current_app.config["DATABASE"]
    postgres = _is_postgres(database)
    history_table = _table("riwayat_surat", postgres)
    archive_table = _table("arsip_surat", postgres)
    digest = hashlib.sha256(content).hexdigest()
    created_at = _now().isoformat(timespec="seconds")
    conn = _connect_db(database)
    try:
        conn.execute("BEGIN" if postgres else "BEGIN IMMEDIATE")
        status_row = conn.execute(
            _sql(f"SELECT status FROM {history_table} WHERE id = ?", postgres),
            (record_id,),
        ).fetchone()
        if status_row is None or status_row["status"] != "generated":
            raise RequestValidationError(
                "Hanya surat yang berhasil dibuat dapat disimpan ke arsip",
                {"status": "surat belum berstatus generated"},
                409,
            )
        conn.execute(
            _sql(
                f"""INSERT INTO {archive_table}
                    (riwayat_id, filename, mimetype, content, sha256, created_at)
                    VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (riwayat_id) DO NOTHING""",
                postgres,
            ),
            (record_id, filename, mimetype, content, digest, created_at),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def load_document(record_id: int) -> dict[str, Any] | None:
    """Ambil file arsip dan pastikan byte-nya cocok dengan checksum."""

    database = current_app.config["DATABASE"]
    postgres = _is_postgres(database)
    archive_table = _table("arsip_surat", postgres)
    conn = _connect_db(database)
    try:
        row = conn.execute(
            _sql(
                f"SELECT filename, mimetype, content, sha256 FROM {archive_table} WHERE riwayat_id = ?",
                postgres,
            ),
            (record_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    document = dict(row)
    content = bytes(document["content"])
    if not hmac.compare_digest(hashlib.sha256(content).hexdigest(), str(document["sha256"])):
        current_app.logger.error("Hash file arsip tidak cocok untuk riwayat %s", record_id)
        raise RequestValidationError("Integritas file arsip gagal diverifikasi", status_code=500)
    document["content"] = content
    return document


def document_response(document: dict[str, Any]):
    """Bentuk respons unduhan setelah otorisasi route admin berhasil."""

    return send_file(
        io.BytesIO(document["content"]),
        as_attachment=True,
        download_name=str(document["filename"]),
        mimetype=str(document["mimetype"]),
    )
