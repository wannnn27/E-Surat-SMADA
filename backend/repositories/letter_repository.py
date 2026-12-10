"""Transaksi reservasi nomor surat, pembaruan status, dan pembatalan."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Mapping

from flask import current_app

from .. import database as db
from ..config import WIB
from ..errors import RequestValidationError
from ..security import _current_actor
from ..utils import _now, _parse_iso_date


def _payload_hash(normalized: Mapping[str, Any]) -> str:
    material = {key: value for key, value in normalized.items() if key != "request_id"}
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def reserve_letter(validated: Mapping[str, Any]) -> dict[str, Any]:
    """Alokasikan nomor surat secara transaksional & idempoten berdasarkan request_id."""

    db_path = current_app.config["DATABASE"]
    postgres = db._is_postgres(db_path)
    history_table = db._table("riwayat_surat", postgres)
    counter_table = db._table("nomor_counter", postgres)
    normalized = validated["normalized"]
    info = validated["info"]
    person = validated["person"]
    people = list(validated.get("people") or ([] if person is None else [person]))
    request_id = str(normalized["request_id"])
    payload_hash = "v2:" + _payload_hash({
        "form": {key: value for key, value in normalized.items() if key != "request_id"},
        "context": validated["context"],
    })
    now_iso = _now().isoformat(timespec="seconds")
    custom_number = str(normalized["nomor_surat_custom"])
    kode = str(normalized["kode_arsip"])
    year = _parse_iso_date(str(normalized["tanggal_surat"])).year
    template_hash = (
        hashlib.sha256(bytes(info["template_blob"])).hexdigest()
        if info.get("template_blob")
        else current_app.extensions["template_hashes"][validated["jenis"]]
    )
    actor, actor_role = _current_actor()

    conn = db._connect_db(db_path)
    try:
        db._begin_write(conn, postgres)
        if postgres:
            lock_key = int.from_bytes(hashlib.sha256(request_id.encode()).digest()[:8], "big", signed=True)
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key,))
        existing = conn.execute(
            db._sql(f"SELECT * FROM {history_table} WHERE request_id = ?" + (" FOR UPDATE" if postgres else ""), postgres),
            (request_id,),
        ).fetchone()
        if existing is not None:
            if existing["created_by"] != actor or existing["created_by_role"] != actor_role:
                raise RequestValidationError(
                    "Permintaan ini milik operator lain. Mulai surat baru dengan akun Anda.",
                    {"request_id": "permintaan milik operator lain"},
                    403,
                )
            if existing["payload_hash"] != payload_hash:
                raise RequestValidationError(
                    "Data surat atau data master telah berubah, atau permintaan berasal dari versi lama. Periksa surat sebelumnya sebelum membuat permintaan baru.",
                    {"request_id": "isi surat tidak lagi sama"},
                    409,
                )
            if existing["hash"] != template_hash:
                raise RequestValidationError(
                    "Template surat telah berubah sejak permintaan pertama. Hubungi admin untuk memeriksa surat sebelumnya.",
                    {"request_id": "versi template berubah"},
                    409,
                )
            status = existing["status"] or "legacy"
            if status == "rendering":
                updated_raw = existing["updated_at"] or existing["created_at"] or ""
                try:
                    updated_at = (
                        updated_raw
                        if isinstance(updated_raw, datetime)
                        else datetime.fromisoformat(str(updated_raw))
                    )
                    if updated_at.tzinfo is None:
                        updated_at = updated_at.replace(tzinfo=WIB)
                except (TypeError, ValueError):
                    updated_at = _now()
                if _now() - updated_at.astimezone(WIB) < timedelta(minutes=10):
                    raise RequestValidationError(
                        "Permintaan yang sama masih sedang diproses",
                        {"request_id": "sedang diproses"},
                        409,
                    )
                conn.execute(
                    db._sql(
                        f"UPDATE {history_table} SET error = NULL, updated_at = ? WHERE id = ?",
                        postgres,
                    ),
                    (now_iso, existing["id"]),
                )
                action = "retry"
            elif status == "failed":
                conn.execute(
                    db._sql(
                        f"UPDATE {history_table} SET status = 'rendering', "
                        "error = NULL, updated_at = ? WHERE id = ?",
                        postgres,
                    ),
                    (now_iso, existing["id"]),
                )
                action = "retry"
            elif status == "generated":
                action = "generated"
            else:
                raise RequestValidationError(
                    "Status idempotensi tidak dapat diproses", {"request_id": "status tidak valid"}, 409
                )
            conn.commit()
            return {
                "id": existing["id"],
                "number": existing["nomor_surat"],
                "request_id": request_id,
                "payload_hash": payload_hash,
                "action": action,
            }

        if custom_number:
            duplicate = conn.execute(
                db._sql(
                    f"SELECT request_id FROM {history_table} WHERE nomor_surat = ? LIMIT 1",
                    postgres,
                ),
                (custom_number,),
            ).fetchone()
            if duplicate is not None:
                raise RequestValidationError(
                    "Nomor surat sudah digunakan",
                    {"nomor_surat_custom": "nomor harus unik"},
                    409,
                )
            number = custom_number
        else:
            number = ""
            for _ in range(100):
                if postgres:
                    counter = conn.execute(
                        f"""
                        INSERT INTO {counter_table} AS counter
                            (kode, tahun, last_seq, updated_at)
                        VALUES (%s, %s, 1, %s)
                        ON CONFLICT (kode, tahun) DO UPDATE
                        SET last_seq = counter.last_seq + 1,
                            updated_at = EXCLUDED.updated_at
                        RETURNING last_seq
                        """,
                        (kode, year, now_iso),
                    ).fetchone()
                    if counter is None:
                        raise RuntimeError("Counter nomor PostgreSQL tidak dikembalikan")
                    sequence = int(counter["last_seq"])
                else:
                    counter = conn.execute(
                        "SELECT last_seq FROM nomor_counter WHERE kode = ? AND tahun = ?",
                        (kode, year),
                    ).fetchone()
                    sequence = int(counter["last_seq"]) + 1 if counter else 1
                    if counter:
                        conn.execute(
                            "UPDATE nomor_counter SET last_seq = ?, updated_at = ? "
                            "WHERE kode = ? AND tahun = ?",
                            (sequence, now_iso, kode, year),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO nomor_counter(kode, tahun, last_seq, updated_at) "
                            "VALUES (?, ?, ?, ?)",
                            (kode, year, sequence, now_iso),
                        )
                candidate = (
                    f"{kode}/{sequence:03d}/{current_app.config['NUMBER_SUFFIX']}/{year}"
                )
                duplicate = conn.execute(
                    db._sql(
                        f"SELECT 1 FROM {history_table} WHERE nomor_surat = ? LIMIT 1",
                        postgres,
                    ),
                    (candidate,),
                ).fetchone()
                if duplicate is None:
                    number = candidate
                    break
            if not number:
                raise RuntimeError("Tidak dapat mengalokasikan nomor surat unik")

        person_id = ", ".join(
            item.get("nip") or item.get("nis") or "" for item in people
        )
        person_name = ", ".join(item.get("nama", "") for item in people)
        if not person_name:
            person_name = str(
                validated["context"].get("penerima")
                or validated["context"].get("tujuan")
                or info["label"]
            )
        insert_sql = f"""
            INSERT INTO {history_table} (
                created_at, updated_at, jenis_surat, jenis_key, template, hash,
                nomor_surat, nama_pemohon, id_pemohon, kategori, keperluan,
                request_id, status, payload_hash, error, created_by, created_by_role
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'rendering', ?, NULL, ?, ?)
            """ + (" RETURNING id" if postgres else "")
        cursor = conn.execute(
            db._sql(insert_sql, postgres),
            (
                now_iso,
                now_iso,
                info["label"],
                validated["jenis"],
                info["template"],
                template_hash,
                number,
                person_name,
                person_id,
                info["kategori"],
                validated["context"].get("keperluan")
                or validated["context"].get("acara")
                or validated["context"].get("jenis_barang")
                or validated["context"].get("perihal")
                or "-",
                request_id,
                payload_hash,
                actor,
                actor_role,
            ),
        )
        if postgres:
            inserted = cursor.fetchone()
            if inserted is None:
                raise RuntimeError("ID riwayat PostgreSQL tidak dikembalikan")
            record_id = inserted["id"]
        else:
            record_id = getattr(cursor, "lastrowid", None)
            if record_id is None:
                raise RuntimeError("ID riwayat SQLite tidak dikembalikan")
        conn.commit()
        return {
            "id": record_id,
            "number": number,
            "request_id": request_id,
            "payload_hash": payload_hash,
            "action": "new",
        }
    except Exception as exc:
        conn.rollback()
        if isinstance(exc, sqlite3.IntegrityError) or (postgres and getattr(exc, "sqlstate", None) == "23505"):
            raise RequestValidationError(
                "Nomor surat atau permintaan sudah digunakan. Periksa riwayat sebelum mengulang.",
                {"request_id": "konflik reservasi nomor"},
                409,
            ) from exc
        raise
    finally:
        conn.close()


def mark_letter_status(record_id: int, status: str, error: str | None = None) -> None:
    if status not in {"generated", "failed"}:
        raise ValueError("status final tidak valid")
    database = current_app.config["DATABASE"]
    postgres = db._is_postgres(database)
    history_table = db._table("riwayat_surat", postgres)
    conn = db._connect_db(database)
    try:
        db._begin_write(conn, postgres)
        cursor = conn.execute(
            db._sql(
                f"UPDATE {history_table} SET status = ?, error = ?, updated_at = ? WHERE id = ? "
                + ("AND status IN ('rendering', 'generated')" if status == "generated" else "AND status = 'rendering'"),
                postgres,
            ),
            (status, error[:1000] if error else None, _now().isoformat(timespec="seconds"), record_id),
        )
        if status == "generated" and cursor.rowcount != 1:
            raise RequestValidationError(
                "Surat tidak dapat diunduh karena statusnya telah berubah. Periksa riwayat surat.",
                {"status": "surat tidak aktif"},
                409,
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def cancel_letter(record_id: int, reason: str) -> dict[str, Any]:
    actor, actor_role = _current_actor()
    if actor_role != "admin":
        raise RequestValidationError(
            "Hanya admin yang dapat membatalkan surat",
            {"role": "otorisasi tidak mencukupi"},
            403,
        )

    database = current_app.config["DATABASE"]
    postgres = db._is_postgres(database)
    history_table = db._table("riwayat_surat", postgres)
    conn = db._connect_db(database)
    try:
        db._begin_write(conn, postgres)
        row = conn.execute(
            db._sql(f"SELECT * FROM {history_table} WHERE id = ?" + (" FOR UPDATE" if postgres else ""), postgres),
            (record_id,),
        ).fetchone()
        if row is None:
            raise RequestValidationError(
                "Riwayat surat tidak ditemukan", {"id": "tidak ditemukan"}, 404
            )
        status = str(row["status"] or "legacy")
        if status == "cancelled":
            conn.commit()
            return dict(row)
        if status not in {"generated", "failed"}:
            raise RequestValidationError(
                "Surat dengan status ini tidak dapat dibatalkan",
                {"status": status},
                409,
            )
        cancelled_at = _now().isoformat(timespec="seconds")
        conn.execute(
            db._sql(f"""
            UPDATE {history_table}
            SET status = 'cancelled', cancelled_at = ?, cancelled_by = ?,
                cancel_reason = ?, updated_at = ?
            WHERE id = ?
            """, postgres),
            (cancelled_at, actor, reason, cancelled_at, record_id),
        )
        conn.commit()
        updated = conn.execute(
            db._sql(f"SELECT * FROM {history_table} WHERE id = ?", postgres),
            (record_id,),
        ).fetchone()
        return dict(updated) if updated is not None else {}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
