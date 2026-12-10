"""Migrasi SQLite, reservasi nomor, idempotensi, dan riwayat surat."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from typing_extensions import LiteralString

if TYPE_CHECKING:
    from psycopg import Connection as PsycopgConnection
    from psycopg.rows import DictRow

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - instalasi lokal lama tetap memberi pesan jelas saat dipakai
    psycopg = None
    dict_row = None

from .config import DB_PATH

# Backward-compatible re-exports from repository layer; repositories import
# ``database`` dynamically so test patches on ``database._connect_db`` apply.
__all__ = [
    "DATABASE_ERRORS",
    "POSTGRES_ERROR",
    "POSTGRES_SCHEMA",
    "_begin_write",
    "_cancel_letter",
    "_connect_db",
    "_is_postgres",
    "_mark_letter_status",
    "_reserve_letter",
    "_sql",
    "_table",
    "activate_custom_template",
    "custom_templates_fingerprint",
    "delete_custom_template",
    "init_db",
    "load_custom_template_blob",
    "load_custom_templates",
    "load_custom_templates_fingerprint",
    "load_inactive_custom_templates",
    "load_master_records",
    "save_custom_template",
    "verify_postgres_runtime",
]


POSTGRES_SCHEMA = "esurat"
POSTGRES_ERROR = psycopg.Error if psycopg is not None else None
DATABASE_ERRORS = (
    (sqlite3.Error, psycopg.Error) if psycopg is not None else (sqlite3.Error,)
)


def _is_postgres(database: Path | str) -> bool:
    return str(database).startswith(("postgresql://", "postgres://"))


def _table(name: str, postgres: bool) -> LiteralString:
    """Kembalikan nama tabel statis yang aman untuk backend aktif."""

    if name not in {
        "custom_templates",
        "master_data",
        "nomor_counter",
        "riwayat_surat",
        "arsip_surat",
    }:
        raise ValueError(f"Nama tabel tidak dikenal: {name}")
    # ``name`` hanya boleh berasal dari allowlist di atas. Cast ini memberi tahu
    # type checker bahwa hasilnya aman dipakai sebagai identifier SQL internal.
    return cast(LiteralString, f"{POSTGRES_SCHEMA}.{name}" if postgres else name)


def _connect_db(
    db_path: Path | str,
) -> "sqlite3.Connection | PsycopgConnection[DictRow]":
    if _is_postgres(db_path):
        if psycopg is None:
            raise RuntimeError("Driver PostgreSQL psycopg belum terpasang")
        # Supabase Transaction Pooler tidak mendukung named prepared statements.
        # Menonaktifkannya juga mencegah state statement bocor antar koneksi pool.
        return cast(
            "PsycopgConnection[DictRow]",
            psycopg.connect(
                str(db_path),
                row_factory=dict_row,
                prepare_threshold=None,
                connect_timeout=10,
            ),
        )
    conn = sqlite3.connect(db_path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def _begin_write(conn, postgres: bool) -> None:
    conn.execute("BEGIN" if postgres else "BEGIN IMMEDIATE")


def _sql(query: str, postgres: bool) -> LiteralString:
    """Adaptasi placeholder untuk query internal yang sudah dipercaya.

    Seluruh identifier dinamis dibentuk oleh :func:`_table` atau allowlist
    migrasi lokal; nilai dari pengguna tetap dikirim sebagai parameter query.
    """

    return cast(LiteralString, query.replace("?", "%s") if postgres else query)


def init_db(db_path: Path | str = DB_PATH) -> None:
    """Migrasi database secara kompatibel tanpa menghilangkan record lama."""

    if _is_postgres(db_path):
        _init_postgres(str(db_path))
        return

    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect_db(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS riwayat_surat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT,
                jenis_surat TEXT,
                nomor_surat TEXT,
                nama_pemohon TEXT,
                id_pemohon TEXT,
                kategori TEXT,
                keperluan TEXT,
                request_id TEXT,
                status TEXT,
                jenis_key TEXT,
                template TEXT,
                hash TEXT,
                payload_hash TEXT,
                error TEXT,
                updated_at TEXT,
                created_by TEXT,
                created_by_role TEXT,
                cancelled_at TEXT,
                cancelled_by TEXT,
                cancel_reason TEXT
            )
            """
        )
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(riwayat_surat)")}
        additions = {
            "request_id": "TEXT",
            "status": "TEXT",
            "jenis_key": "TEXT",
            "template": "TEXT",
            "hash": "TEXT",
            "payload_hash": "TEXT",
            "error": "TEXT",
            "updated_at": "TEXT",
            "created_by": "TEXT",
            "created_by_role": "TEXT",
            "cancelled_at": "TEXT",
            "cancelled_by": "TEXT",
            "cancel_reason": "TEXT",
        }
        for column, column_type in additions.items():
            if column not in existing:
                conn.execute(
                    _sql(
                        f'ALTER TABLE riwayat_surat ADD COLUMN "{column}" {column_type}',
                        False,
                    )
                )

        # Record sebelum schema status/audit dianggap surat legacy yang telah
        # dibuat. Backfill ini membuat filter dan ekspor konsisten tanpa
        # menghapus atau mengalokasikan ulang nomor.
        conn.execute(
            "UPDATE riwayat_surat SET status = 'generated' WHERE status IS NULL OR status = ''"
        )
        conn.execute(
            "UPDATE riwayat_surat SET created_by = 'legacy' "
            "WHERE created_by IS NULL OR created_by = ''"
        )
        conn.execute(
            "UPDATE riwayat_surat SET created_by_role = 'unknown' "
            "WHERE created_by_role IS NULL OR created_by_role = ''"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS nomor_counter (
                kode TEXT NOT NULL,
                tahun INTEGER NOT NULL,
                last_seq INTEGER NOT NULL CHECK(last_seq > 0),
                updated_at TEXT NOT NULL,
                PRIMARY KEY (kode, tahun)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS custom_templates (
                key TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                description TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category IN ('guru', 'murid', 'umum')),
                default_code TEXT NOT NULL,
                signer TEXT NOT NULL CHECK (signer IN ('kepsek', 'pemohon', 'wali')),
                person_mode TEXT NOT NULL DEFAULT 'single'
                    CHECK (person_mode IN ('none', 'single', 'multiple')),
                max_people INTEGER CHECK (max_people IS NULL OR max_people >= 2),
                fields_json TEXT NOT NULL,
                filename TEXT NOT NULL,
                content BLOB NOT NULL,
                sha256 TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                created_by TEXT NOT NULL
            )
            """
        )
        custom_table_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'custom_templates'"
        ).fetchone()
        if custom_table_row is None:
            raise RuntimeError("Schema custom_templates SQLite tidak dapat dibaca")
        custom_table_sql = str(custom_table_row["sql"])
        custom_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(custom_templates)")
        }
        if "'umum'" not in custom_table_sql or {
            "person_mode",
            "max_people",
        } - custom_columns:
            # SQLite tidak dapat memperluas CHECK constraint dengan ALTER TABLE.
            # Salin seluruh record ke schema baru di dalam transaksi yang sama.
            person_mode_expr = (
                "person_mode" if "person_mode" in custom_columns else "'single'"
            )
            max_people_expr = "max_people" if "max_people" in custom_columns else "NULL"
            conn.execute("DROP TABLE IF EXISTS custom_templates_migrated")
            conn.execute(
                """
                CREATE TABLE custom_templates_migrated (
                    key TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    description TEXT NOT NULL,
                    category TEXT NOT NULL CHECK (category IN ('guru', 'murid', 'umum')),
                    default_code TEXT NOT NULL,
                    signer TEXT NOT NULL CHECK (signer IN ('kepsek', 'pemohon', 'wali')),
                    person_mode TEXT NOT NULL DEFAULT 'single'
                        CHECK (person_mode IN ('none', 'single', 'multiple')),
                    max_people INTEGER CHECK (max_people IS NULL OR max_people >= 2),
                    fields_json TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    content BLOB NOT NULL,
                    sha256 TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    created_by TEXT NOT NULL
                )
                """
            )
            conn.execute(
                _sql(
                    f"""
                INSERT INTO custom_templates_migrated (
                    key, label, description, category, default_code, signer,
                    person_mode, max_people, fields_json, filename, content,
                    sha256, active, created_at, updated_at, created_by
                )
                SELECT key, label, description, category, default_code, signer,
                    {person_mode_expr}, {max_people_expr}, fields_json, filename,
                    content, sha256, active, created_at, updated_at, created_by
                FROM custom_templates
                """,
                    False,
                )
            )
            conn.execute("DROP TABLE custom_templates")
            conn.execute("ALTER TABLE custom_templates_migrated RENAME TO custom_templates")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_riwayat_request_id_new
            ON riwayat_surat(request_id)
            WHERE request_id IS NOT NULL
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS uq_riwayat_nomor_new
            ON riwayat_surat(nomor_surat)
            WHERE request_id IS NOT NULL AND nomor_surat IS NOT NULL
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_status_updated ON riwayat_surat(status, updated_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_created_at ON riwayat_surat(created_at)"
        )
        # Filter tanggal memakai datetime(created_at); expression index menjaga
        # query tetap terindeks tanpa mengubah format timestamp tersimpan.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_created_at_dt "
            "ON riwayat_surat(datetime(created_at))"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_jenis_key ON riwayat_surat(jenis_key)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_created_by ON riwayat_surat(created_by)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS arsip_surat (
                riwayat_id INTEGER PRIMARY KEY REFERENCES riwayat_surat(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                mimetype TEXT NOT NULL,
                content BLOB NOT NULL,
                sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS ix_arsip_surat_created ON arsip_surat(created_at)")
        conn.execute("PRAGMA user_version = 6")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _init_postgres(database_url: str) -> None:
    conn = _connect_db(database_url)
    try:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {POSTGRES_SCHEMA}")
        conn.execute(f"REVOKE ALL ON SCHEMA {POSTGRES_SCHEMA} FROM PUBLIC")
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_table('riwayat_surat', True)} (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                jenis_surat TEXT,
                nomor_surat TEXT,
                nama_pemohon TEXT,
                id_pemohon TEXT,
                kategori TEXT,
                keperluan TEXT,
                request_id TEXT,
                status TEXT NOT NULL DEFAULT 'generated'
                    CHECK (status IN ('rendering', 'generated', 'failed', 'cancelled')),
                jenis_key TEXT,
                template TEXT,
                hash TEXT,
                payload_hash TEXT,
                error TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                created_by TEXT,
                created_by_role TEXT,
                cancelled_at TIMESTAMPTZ,
                cancelled_by TEXT,
                cancel_reason TEXT
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_table('nomor_counter', True)} (
                kode TEXT NOT NULL,
                tahun INTEGER NOT NULL CHECK (tahun BETWEEN 2000 AND 2200),
                last_seq INTEGER NOT NULL CHECK(last_seq > 0),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (kode, tahun)
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_table('master_data', True)} (
                kind TEXT PRIMARY KEY CHECK (kind IN ('guru', 'murid', 'kode_arsip')),
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_table('custom_templates', True)} (
                key TEXT PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{{2,49}}$'),
                label TEXT NOT NULL,
                description TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category IN ('guru', 'murid', 'umum')),
                default_code TEXT NOT NULL,
                signer TEXT NOT NULL CHECK (signer IN ('kepsek', 'pemohon', 'wali')),
                person_mode TEXT NOT NULL DEFAULT 'single'
                    CHECK (person_mode IN ('none', 'single', 'multiple')),
                max_people INTEGER CHECK (max_people IS NULL OR max_people >= 2),
                fields_json JSONB NOT NULL,
                filename TEXT NOT NULL,
                content BYTEA NOT NULL,
                sha256 TEXT NOT NULL,
                active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                created_by TEXT NOT NULL
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_table('arsip_surat', True)} (
                riwayat_id BIGINT PRIMARY KEY REFERENCES {_table('riwayat_surat', True)}(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                mimetype TEXT NOT NULL,
                content BYTEA NOT NULL,
                sha256 TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        custom_table = _table("custom_templates", True)
        conn.execute(
            f"ALTER TABLE {custom_table} ADD COLUMN IF NOT EXISTS person_mode "
            "TEXT NOT NULL DEFAULT 'single'"
        )
        conn.execute(
            f"ALTER TABLE {custom_table} ADD COLUMN IF NOT EXISTS max_people INTEGER"
        )
        conn.execute(
            f"ALTER TABLE {custom_table} DROP CONSTRAINT IF EXISTS custom_templates_category_check"
        )
        conn.execute(
            f"ALTER TABLE {custom_table} ADD CONSTRAINT custom_templates_category_check "
            "CHECK (category IN ('guru', 'murid', 'umum'))"
        )
        conn.execute(
            f"ALTER TABLE {custom_table} DROP CONSTRAINT IF EXISTS custom_templates_person_mode_check"
        )
        conn.execute(
            f"ALTER TABLE {custom_table} ADD CONSTRAINT custom_templates_person_mode_check "
            "CHECK (person_mode IN ('none', 'single', 'multiple'))"
        )
        conn.execute(
            f"ALTER TABLE {custom_table} DROP CONSTRAINT IF EXISTS custom_templates_max_people_check"
        )
        conn.execute(
            f"ALTER TABLE {custom_table} ADD CONSTRAINT custom_templates_max_people_check "
            "CHECK (max_people IS NULL OR max_people >= 2)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_riwayat_request_id_new "
            f"ON {_table('riwayat_surat', True)}(request_id) WHERE request_id IS NOT NULL"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_riwayat_nomor_new "
            f"ON {_table('riwayat_surat', True)}(nomor_surat) "
            "WHERE request_id IS NOT NULL AND nomor_surat IS NOT NULL"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_status_updated "
            f"ON {_table('riwayat_surat', True)}(status, updated_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_created_at "
            f"ON {_table('riwayat_surat', True)}(created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_jenis_key "
            f"ON {_table('riwayat_surat', True)}(jenis_key)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_riwayat_created_by "
            f"ON {_table('riwayat_surat', True)}(created_by)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_arsip_surat_created "
            f"ON {_table('arsip_surat', True)}(created_at DESC)"
        )
        for table_name in ("riwayat_surat", "nomor_counter", "master_data", "custom_templates", "arsip_surat"):
            table = _table(table_name, True)
            conn.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            conn.execute(f"REVOKE ALL ON TABLE {table} FROM anon, authenticated, service_role")
        conn.execute(
            f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {POSTGRES_SCHEMA} "
            "FROM anon, authenticated, service_role"
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def verify_postgres_runtime(database_url: str) -> None:
    """Pastikan schema runtime siap tanpa menjalankan DDL saat cold start."""

    if not _is_postgres(database_url):
        raise ValueError("Verifikasi runtime PostgreSQL memerlukan DATABASE_URL PostgreSQL")
    conn = _connect_db(database_url)
    try:
        # SELECT tanpa baris memverifikasi keberadaan tabel, kolom penting, schema
        # usage, dan privilege runtime. DDL tetap menjadi tanggung jawab migrasi.
        conn.execute(
            f"SELECT kind, payload FROM {_table('master_data', True)} LIMIT 0"
        ).fetchall()
        conn.execute(
            f"SELECT kode, tahun, last_seq FROM {_table('nomor_counter', True)} LIMIT 0"
        ).fetchall()
        conn.execute(
            f"SELECT id, request_id, nomor_surat, status "
            f"FROM {_table('riwayat_surat', True)} LIMIT 0"
        ).fetchall()
        conn.execute(
            f"SELECT riwayat_id, filename, mimetype, content, sha256 "
            f"FROM {_table('arsip_surat', True)} LIMIT 0"
        ).fetchall()
        conn.execute(
            f"SELECT key, person_mode, max_people, fields_json, content "
            f"FROM {_table('custom_templates', True)} LIMIT 0"
        ).fetchall()
    finally:
        conn.close()


def load_master_records(database_url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    conn = _connect_db(database_url)
    try:
        rows = conn.execute(
            f"SELECT kind, payload FROM {_table('master_data', True)}"
        ).fetchall()
    finally:
        conn.close()
    values = {row["kind"]: row["payload"] for row in rows}
    missing = {"guru", "murid", "kode_arsip"} - set(values)
    if missing:
        raise RuntimeError(f"Data master PostgreSQL belum lengkap: {', '.join(sorted(missing))}")
    return values["guru"], values["murid"], values["kode_arsip"]


from .repositories.letter_repository import (  # noqa: E402
    cancel_letter as _cancel_letter,
    mark_letter_status as _mark_letter_status,
    reserve_letter as _reserve_letter,
)
from .repositories.template_repository import (  # noqa: E402
    activate_custom_template,
    custom_templates_fingerprint,
    delete_custom_template,
    load_custom_template_blob,
    load_custom_templates,
    load_custom_templates_fingerprint,
    load_inactive_custom_templates,
    save_custom_template,
)
