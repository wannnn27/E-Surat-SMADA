"""Query dan filter riwayat/arsip surat serta ringkasan dashboard."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Mapping

from flask import current_app

from .. import database as db
from ..config import DATE_RE, MAX_QUERY_LENGTH, TEMPLATE_KEY_RE, WIB
from ..errors import RequestValidationError
from ..security import USERNAME_RE
from ..utils import _normalize_text, _now, format_admin_timestamp, format_tanggal_indo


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
        raise RequestValidationError(
            "Operator riwayat tidak valid", {"operator": "username tidak valid"}
        )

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

    postgres = db._is_postgres(current_app.config["DATABASE"])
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
    postgres = db._is_postgres(database)
    history_table = db._table("riwayat_surat", postgres)
    conn = db._connect_db(database)
    try:
        count_row = conn.execute(
            db._sql(f"SELECT COUNT(*) AS total FROM {history_table}{where_sql}", postgres),
            params,
        ).fetchone()
        if count_row is None:
            raise RuntimeError("Database tidak mengembalikan jumlah riwayat surat")
        total = int(count_row["total"])
        pages = (total + per_page - 1) // per_page
        if clamp_page:
            page = min(page, max(pages, 1))
        rows = conn.execute(
            db._sql(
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


def load_history_detail(record_id: int) -> dict[str, Any] | None:
    """Ambil detail satu record riwayat surat berdasarkan ID."""

    database = current_app.config["DATABASE"]
    postgres = db._is_postgres(database)
    history_table = db._table("riwayat_surat", postgres)
    conn = db._connect_db(database)
    try:
        row = conn.execute(
            db._sql(
                f"SELECT id, created_at, updated_at, jenis_surat, nomor_surat, nama_pemohon, "
                f"id_pemohon, kategori, keperluan, status, error, created_by, created_by_role, "
                f"cancelled_at, cancelled_by, cancel_reason FROM {history_table} WHERE id = ?",
                postgres,
            ),
            (record_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    item = dict(row)
    for name in ("created_at", "updated_at", "cancelled_at"):
        item[name + "_display"] = format_admin_timestamp(item.get(name))
    return item


ACTIVITY_WINDOW_DAYS = 30


def _wib_date(value: Any) -> date | None:
    """Normalisasi timestamp database (teks ISO atau datetime) ke tanggal WIB."""

    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(WIB)
    return parsed.date()


def load_admin_overview() -> dict[str, Any]:
    """Ambil ringkasan metrik, tren 30 hari, dan 8 surat terbaru untuk dashboard TU/Admin."""

    database = current_app.config["DATABASE"]
    postgres = db._is_postgres(database)
    history_table = db._table("riwayat_surat", postgres)
    today = _now().date()
    window_start = today - timedelta(days=ACTIVITY_WINDOW_DAYS - 1)
    month_start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    next_month_start = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    previous_month_start = (month_start - timedelta(days=1)).replace(day=1)
    conn = db._connect_db(database)
    try:
        status_rows = conn.execute(
            f"SELECT status, COUNT(*) AS total FROM {history_table} GROUP BY status"
        ).fetchall()
        month_row = conn.execute(
            db._sql(
                f"SELECT COUNT(*) AS total FROM {history_table} WHERE "
                + (
                    "created_at >= ? AND created_at < ?"
                    if postgres
                    else "datetime(created_at) >= datetime(?) AND datetime(created_at) < datetime(?)"
                ),
                postgres,
            ),
            (month_start.isoformat(), next_month_start.isoformat()),
        ).fetchone()
        if month_row is None:
            raise RuntimeError("Database tidak mengembalikan ringkasan surat bulan berjalan")
        month_total = int(month_row["total"])
        previous_month_row = conn.execute(
            db._sql(
                f"SELECT COUNT(*) AS total FROM {history_table} WHERE "
                + (
                    "created_at >= ? AND created_at < ?"
                    if postgres
                    else "datetime(created_at) >= datetime(?) AND datetime(created_at) < datetime(?)"
                ),
                postgres,
            ),
            (previous_month_start.isoformat(), month_start.isoformat()),
        ).fetchone()
        previous_month_total = int(previous_month_row["total"]) if previous_month_row else 0
        # Tarik jendela lebih lebar agar konversi zona waktu offset dihitung di Python.
        activity_rows = conn.execute(
            db._sql(
                f"SELECT created_at, status FROM {history_table} WHERE "
                + ("created_at >= ?" if postgres else "datetime(created_at) >= datetime(?)"),
                postgres,
            ),
            ((window_start - timedelta(days=2)).isoformat(),),
        ).fetchall()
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

    buckets: dict[date, dict[str, int]] = {
        window_start + timedelta(days=offset): {
            "generated": 0,
            "cancelled": 0,
            "failed": 0,
            "rendering": 0,
        }
        for offset in range(ACTIVITY_WINDOW_DAYS)
    }
    for row in activity_rows:
        row_date = _wib_date(row["created_at"])
        if row_date is None:
            continue
        bucket = buckets.get(row_date)
        if bucket is None:
            continue
        status = str(row["status"] or "generated")
        bucket[status if status in bucket else "generated"] += 1

    activity: list[dict[str, Any]] = []
    for day, counts in buckets.items():
        activity.append(
            {
                "date": day.isoformat(),
                "label": str(day.day),
                "full_label": format_tanggal_indo(day.isoformat()),
                "total": counts["generated"] + counts["cancelled"] + counts["failed"] + counts["rendering"],
                "generated": counts["generated"],
                "cancelled": counts["cancelled"],
                "failed": counts["failed"],
                "rendering": counts["rendering"],
            }
        )
    activity_max = max((item["generated"] + item["cancelled"] for item in activity), default=0)
    activity_generated = sum(item["generated"] for item in activity)
    activity_cancelled = sum(item["cancelled"] for item in activity)
    total = sum(status_counts.values())
    success_rate = round(status_counts["generated"] / total * 100) if total else 0
    month_delta = (
        round((month_total - previous_month_total) / previous_month_total * 100)
        if previous_month_total
        else None
    )

    return {
        "total": total,
        "month_total": month_total,
        "previous_month_total": previous_month_total,
        "month_delta": month_delta,
        "status": status_counts,
        "needs_attention": status_counts["failed"] + status_counts["rendering"],
        "success_rate": success_rate,
        "activity": activity,
        "activity_max": activity_max,
        "activity_generated": activity_generated,
        "activity_cancelled": activity_cancelled,
        "activity_window_days": ACTIVITY_WINDOW_DAYS,
        "recent": recent,
    }


def load_archive_file_formats(record_ids: list[int]) -> dict[int, str]:
    """Kembalikan mapping ID surat -> format berkas ('PDF' atau 'DOCX')."""

    if not record_ids:
        return {}
    database = current_app.config["DATABASE"]
    postgres = db._is_postgres(database)
    archive_table = db._table("arsip_surat", postgres)
    placeholders = ",".join("?" for _ in record_ids)
    conn = db._connect_db(database)
    try:
        rows = conn.execute(
            db._sql(
                f"SELECT riwayat_id, mimetype FROM {archive_table} WHERE riwayat_id IN ({placeholders})",
                postgres,
            ),
            record_ids,
        ).fetchall()
        formats: dict[int, str] = {}
        for row in rows:
            mime = str(row["mimetype"] or "").casefold()
            formats[int(row["riwayat_id"])] = "PDF" if "pdf" in mime else "DOCX"
        return formats
    finally:
        conn.close()


def load_archive_file_ids(record_ids: list[int]) -> set[int]:
    """Kembalikan ID surat pada halaman yang memiliki berkas digital."""

    return set(load_archive_file_formats(record_ids))


def load_history_export(
    filters: Mapping[str, Any], *, force_status: str | None = None
) -> list[dict[str, Any]]:
    """Ambil baris riwayat untuk ekspor CSV sesuai filter yang sama dengan UI."""

    where_sql, params = build_history_filter(filters, force_status=force_status)
    database = current_app.config["DATABASE"]
    postgres = db._is_postgres(database)
    history_table = db._table("riwayat_surat", postgres)
    conn = db._connect_db(database)
    try:
        rows = conn.execute(
            db._sql(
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
