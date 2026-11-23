"""Query dan filter riwayat/arsip surat, terpisah dari HTTP route."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Mapping

from flask import current_app

from .config import DATE_RE, MAX_QUERY_LENGTH, TEMPLATE_KEY_RE, WIB
from .database import _connect_db, _is_postgres, _sql, _table
from .errors import RequestValidationError
from .security import USERNAME_RE
from .utils import _normalize_text


def build_history_filter(
    filters: Mapping[str, Any], *, force_status: str | None = None
) -> tuple[str, list[Any]]:
    """Validasi filter dan susun klausa SQL berparameter untuk riwayat."""

    query = _normalize_text(filters.get("q", "")).casefold()
    status = force_status or _normalize_text(filters.get("status", "")).casefold()
    jenis = _normalize_text(filters.get("jenis", ""))
    operator = _normalize_text(filters.get("operator", ""))
    start_text = _normalize_text(filters.get("start", ""))
    end_text = _normalize_text(filters.get("end", ""))
    if len(query) > MAX_QUERY_LENGTH:
        raise RequestValidationError(
            "Kueri riwayat terlalu panjang", {"q": "maksimal 100 karakter"}
        )
    if status and status not in {"rendering", "generated", "failed", "cancelled"}:
        raise RequestValidationError("Status riwayat tidak valid", {"status": "tidak dikenal"})
    if jenis and not TEMPLATE_KEY_RE.fullmatch(jenis):
        raise RequestValidationError("Jenis surat riwayat tidak valid", {"jenis": "tidak dikenal"})
    if operator and not USERNAME_RE.fullmatch(operator):
        raise RequestValidationError("Operator riwayat tidak valid", {"operator": "username tidak valid"})

    dates: dict[str, date] = {}
    for name, value in (("start", start_text), ("end", end_text)):
        if not value:
            continue
        try:
            if not DATE_RE.fullmatch(value):
                raise ValueError("format")
            dates[name] = date.fromisoformat(value)
        except ValueError as exc:
            raise RequestValidationError(
                "Tanggal filter tidak valid",
                {name: "gunakan tanggal YYYY-MM-DD yang valid"},
            ) from exc
    if "start" in dates and "end" in dates and dates["start"] > dates["end"]:
        raise RequestValidationError(
            "Tanggal awal harus sebelum atau sama dengan tanggal akhir",
            {"end": "rentang terbalik"},
        )

    clauses: list[str] = []
    params: list[Any] = []
    if query:
        clauses.append(
            "(LOWER(nomor_surat) LIKE ? ESCAPE '!' OR LOWER(nama_pemohon) LIKE ? ESCAPE '!' "
            "OR LOWER(id_pemohon) LIKE ? ESCAPE '!' OR LOWER(keperluan) LIKE ? ESCAPE '!')"
        )
        pattern = "%" + query.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        params.extend([pattern] * 4)
    for column, value in (("status", status), ("jenis_key", jenis), ("created_by", operator)):
        if value:
            clauses.append(f"{column} = ?")
            params.append(value)

    postgres = _is_postgres(current_app.config["DATABASE"])
    for name, comparison in (("start", ">="), ("end", "<")):
        if name not in dates:
            continue
        boundary = datetime.combine(dates[name], datetime.min.time(), tzinfo=WIB)
        if name == "end":
            try:
                boundary += timedelta(days=1)
            except OverflowError as exc:
                raise RequestValidationError(
                    "Tanggal akhir di luar jangkauan", {"end": "tanggal terlalu besar"}
                ) from exc
        clauses.append(
            f"created_at {comparison} ?"
            if postgres
            else f"datetime(created_at) {comparison} datetime(?)"
        )
        params.append(boundary.isoformat())
    return (f" WHERE {' AND '.join(clauses)}" if clauses else ""), params


def load_history_page(
    page: int,
    per_page: int,
    filters: Mapping[str, Any],
    *,
    clamp_page: bool = False,
    force_status: str | None = None,
) -> dict[str, Any]:
    """Ambil satu halaman metadata riwayat menggunakan query berparameter."""

    where_sql, params = build_history_filter(filters, force_status=force_status)
    database = current_app.config["DATABASE"]
    postgres = _is_postgres(database)
    history_table = _table("riwayat_surat", postgres)
    conn = _connect_db(database)
    try:
        count_row = conn.execute(
            _sql(f"SELECT COUNT(*) AS total FROM {history_table}{where_sql}", postgres),
            params,
        ).fetchone()
        if count_row is None:
            raise RuntimeError("Database tidak mengembalikan jumlah riwayat surat")
        total = int(count_row["total"])
        pages = (total + per_page - 1) // per_page
        if clamp_page:
            page = min(page, max(pages, 1))
        rows = conn.execute(
            _sql(
                f"""SELECT id, created_at, updated_at, jenis_surat, jenis_key, nomor_surat,
                           nama_pemohon, id_pemohon, kategori, keperluan, status, request_id,
                           created_by, created_by_role, cancelled_at, cancelled_by, cancel_reason
                    FROM {history_table}{where_sql} ORDER BY id DESC LIMIT ? OFFSET ?""",
                postgres,
            ),
            [*params, per_page, (page - 1) * per_page],
        ).fetchall()
    finally:
        conn.close()
    return {
        "items": [dict(row) for row in rows],
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": pages,
    }


def load_archive_file_ids(record_ids: list[int]) -> set[int]:
    """Kembalikan ID surat pada halaman yang memiliki berkas digital."""

    if not record_ids:
        return set()
    database = current_app.config["DATABASE"]
    postgres = _is_postgres(database)
    archive_table = _table("arsip_surat", postgres)
    placeholders = ",".join("?" for _ in record_ids)
    conn = _connect_db(database)
    try:
        rows = conn.execute(
            _sql(
                f"SELECT riwayat_id FROM {archive_table} WHERE riwayat_id IN ({placeholders})",
                postgres,
            ),
            record_ids,
        ).fetchall()
        return {int(row["riwayat_id"]) for row in rows}
    finally:
        conn.close()


def load_history_export(filters: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Ambil baris riwayat untuk ekspor CSV sesuai filter yang sama dengan UI."""

    where_sql, params = build_history_filter(filters)
    database = current_app.config["DATABASE"]
    postgres = _is_postgres(database)
    history_table = _table("riwayat_surat", postgres)
    conn = _connect_db(database)
    try:
        rows = conn.execute(
            _sql(
                f"""SELECT created_at, nomor_surat, jenis_surat, status, nama_pemohon,
                           id_pemohon, kategori, keperluan, created_by, created_by_role,
                           cancelled_at, cancelled_by, cancel_reason
                    FROM {history_table}{where_sql} ORDER BY id DESC""",
                postgres,
            ),
            params,
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()
