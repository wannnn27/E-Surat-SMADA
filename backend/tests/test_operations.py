from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import esurat
from esurat import database as database_module
from esurat.repositories import archive_repository as archive_service
from esurat.repositories import history_repository
from esurat.errors import RequestValidationError
from esurat.security import LoginRateLimiter, safe_next_path
from esurat.utils import _normalize_text
from flask import Flask
from backend.scripts.backup_data import create_backup
from backend.scripts.migrate_sqlite_to_postgres import _counter_seeds, _timestamp
from backend.scripts.provision_vercel import _pooler_url
from backend.scripts.verify_backup import BackupVerificationError, verify_backup


class BackupWorkflowTests(unittest.TestCase):
    def test_backup_and_verification_use_explicit_private_layout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esurat-backup-tests-") as temp_dir:
            root = Path(temp_dir)
            private_root = root / "private"
            master_dir = private_root / "custom-master"
            master_dir.mkdir(parents=True)
            for name in ("guru.json", "murid.json", "kode_arsip.json"):
                (master_dir / name).write_text("[]\n", encoding="utf-8")

            database_path = private_root / "custom-runtime" / "history.sqlite3"
            database_path.parent.mkdir(parents=True)
            connection = sqlite3.connect(database_path)
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("CREATE TABLE sample(value TEXT)")
                connection.execute("INSERT INTO sample(value) VALUES ('aman')")
                connection.commit()
            finally:
                connection.close()

            destination = create_backup(
                root / "backups",
                data_dir=private_root,
                master_dir=master_dir,
                database_path=database_path,
                now=datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc),
            )
            manifest = verify_backup(destination)
            self.assertEqual(len(manifest["files"]), 4)
            self.assertEqual(verify_backup(destination), manifest)
            self.assertFalse((destination / "history.sqlite3-wal").exists())
            self.assertFalse((destination / "history.sqlite3-shm").exists())

            snapshot_path = (destination / "history.sqlite3").as_uri()
            snapshot = sqlite3.connect(
                f"{snapshot_path}?mode=ro&immutable=1",
                uri=True,
            )
            try:
                value = snapshot.execute("SELECT value FROM sample").fetchone()[0]
            finally:
                snapshot.close()
            self.assertEqual(value, "aman")

            (destination / "guru.json").write_text("diubah\n", encoding="utf-8")
            with self.assertRaisesRegex(BackupVerificationError, "Ukuran file berubah"):
                verify_backup(destination)


class DatabaseMigrationTests(unittest.TestCase):
    def test_normalize_none_returns_empty_and_security_helpers_are_safe(self) -> None:
        self.assertEqual(_normalize_text(None), "")

        limiter = LoginRateLimiter(max_attempts=2, window_seconds=60)
        limiter.record_failure("127.0.0.1")
        self.assertFalse(limiter.is_limited("127.0.0.1"))
        limiter.record_failure("127.0.0.1")
        self.assertTrue(limiter.is_limited("127.0.0.1"))
        limiter.clear("127.0.0.1")
        self.assertFalse(limiter.is_limited("127.0.0.1"))

        app = Flask(__name__)
        app.add_url_rule("/admin", "admin.dashboard", lambda: "")
        with app.test_request_context("/admin/login"):
            self.assertEqual(safe_next_path("//evil.example/admin"), "/admin")
            self.assertEqual(safe_next_path("\\\\evil.example\\admin"), "/admin")
            self.assertEqual(safe_next_path("/admin/history"), "/admin/history")

    def test_archive_file_format_lookup_handles_empty_record_ids(self) -> None:
        app = Flask(__name__)
        app.config["DATABASE"] = ":memory:"
        with app.app_context():
            self.assertEqual(history_repository.load_archive_file_formats([]), {})

    def test_archive_migration_grants_runtime_access_under_rls(self) -> None:
        migration_path = (
            Path(__file__).resolve().parents[1]
            / "supabase"
            / "migrations"
            / "20261123090000_add_letter_archive.sql"
        )
        migration = migration_path.read_text(encoding="utf-8").lower()

        self.assertIn(
            "grant select, insert on table esurat.arsip_surat to esurat_runtime;",
            migration,
        )
        self.assertIn("create policy esurat_runtime_select_archive", migration)
        self.assertIn("create policy esurat_runtime_insert_archive", migration)

    def test_archive_integrity_is_verified_before_download(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esurat-archive-integrity-") as temp_dir:
            database = Path(temp_dir) / "archive.sqlite3"
            esurat.init_db(database)
            conn = sqlite3.connect(database)
            try:
                conn.execute(
                    "INSERT INTO riwayat_surat (created_at, status) VALUES (?, 'generated')",
                    ("2026-08-23T10:30:00+07:00",),
                )
                conn.commit()
            finally:
                conn.close()
            app = Flask(__name__)
            app.config.update(DATABASE=database, NOW_FUNC=lambda: datetime(2026, 8, 23, 10, 30, tzinfo=esurat.WIB))
            content = b"dokumen-sintetis"
            with app.app_context():
                archive_service.store_generated_document(
                    1, "contoh.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", content
                )
                self.assertEqual(archive_service.load_document(1)["content"], content)
                conn = sqlite3.connect(database)
                try:
                    conn.execute("UPDATE arsip_surat SET sha256 = ? WHERE riwayat_id = 1", ("0" * 64,))
                    conn.commit()
                finally:
                    conn.close()
                with self.assertRaises(RequestValidationError):
                    archive_service.load_document(1)

    def test_history_filter_escapes_like_wildcards_and_forces_archive_status(self) -> None:
        with Flask(__name__).app_context():
            from flask import current_app

            current_app.config["DATABASE"] = Path("local-test.sqlite3")
            where, params = history_repository.build_history_filter(
                {"q": "100%_!", "status": "failed", "jenis": "izin_guru"},
                force_status="generated",
            )
        self.assertIn("status = ?", where)
        self.assertIn("jenis_key = ?", where)
        self.assertEqual(params[0], "%100!%!_!!%")
        self.assertIn("generated", params)
        self.assertNotIn("failed", params)

    def test_pooler_url_encodes_credentials_and_requires_ssl(self) -> None:
        url = _pooler_url(
            "abcdefghijklmnopqrst",
            "ap-southeast-1",
            "esurat_runtime",
            "rahasia:/?& dengan-spasi",
        )
        self.assertEqual(
            url,
            "postgresql://esurat_runtime.abcdefghijklmnopqrst:"
            "rahasia%3A%2F%3F%26%20dengan-spasi@"
            "aws-0-ap-southeast-1.pooler.supabase.com:6543/"
            "postgres?sslmode=require",
        )

    def test_postgres_schema_is_private_and_rls_enabled(self) -> None:
        connection = MagicMock()
        with patch.object(database_module, "_connect_db", return_value=connection):
            database_module._init_postgres("postgresql://example.invalid/database")
        statements = "\n".join(
            str(call.args[0]) for call in connection.execute.call_args_list
        ).casefold()
        self.assertIn("create schema if not exists esurat", statements)
        self.assertIn("create table if not exists esurat.master_data", statements)
        self.assertIn("create table if not exists esurat.custom_templates", statements)
        self.assertIn("create table if not exists esurat.arsip_surat", statements)
        self.assertIn("alter table esurat.riwayat_surat enable row level security", statements)
        self.assertIn("alter table esurat.arsip_surat enable row level security", statements)
        self.assertIn("revoke all on table esurat.master_data", statements)
        connection.commit.assert_called_once_with()
        connection.close.assert_called_once_with()

    def test_postgres_connection_disables_named_prepared_statements(self) -> None:
        sentinel = object()
        with patch.object(database_module.psycopg, "connect", return_value=sentinel) as connect:
            result = database_module._connect_db("postgresql://example.invalid/database")
        self.assertIs(result, sentinel)
        self.assertIsNone(connect.call_args.kwargs["prepare_threshold"])
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 10)

    def test_postgres_runtime_verification_is_read_only(self) -> None:
        connection = MagicMock()
        with patch.object(database_module, "_connect_db", return_value=connection):
            database_module.verify_postgres_runtime(
                "postgresql://example.invalid/database"
            )
        statements = [
            str(call.args[0]).strip().casefold()
            for call in connection.execute.call_args_list
        ]
        self.assertEqual(len(statements), 5)
        self.assertTrue(all(statement.startswith("select ") for statement in statements))
        self.assertTrue(all("esurat." in statement for statement in statements))
        connection.commit.assert_not_called()
        connection.close.assert_called_once_with()

    def test_postgres_seed_preserves_highest_legacy_number(self) -> None:
        seeds = _counter_seeds(
            [
                {"nomor_surat": "800/045/SMADA/2026"},
                {"nomor_surat": "800/012/SMADA/2026"},
                {"nomor_surat": "00.1.2.3/0822/SMADA/2026"},
                {"nomor_surat": "format-manual"},
            ],
            [{"kode": "421", "tahun": 2026, "last_seq": 88}],
            "SMADA",
        )
        self.assertEqual(seeds[("800", 2026)], 45)
        self.assertEqual(seeds[("00.1.2.3", 2026)], 822)
        self.assertEqual(seeds[("421", 2026)], 88)

    def test_legacy_timestamp_is_converted_to_wib(self) -> None:
        parsed = _timestamp("22-08-2026 13:10")
        self.assertEqual(parsed.isoformat(), "2026-08-22T13:10:00+07:00")

    def test_legacy_history_is_backfilled_without_reusing_number(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esurat-migration-tests-") as temp_dir:
            database = Path(temp_dir) / "legacy.sqlite3"
            connection = sqlite3.connect(database)
            try:
                connection.execute(
                    """
                    CREATE TABLE riwayat_surat (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT,
                        jenis_surat TEXT,
                        nomor_surat TEXT,
                        nama_pemohon TEXT,
                        id_pemohon TEXT,
                        kategori TEXT,
                        keperluan TEXT
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO riwayat_surat (
                        created_at, jenis_surat, nomor_surat, nama_pemohon,
                        id_pemohon, kategori, keperluan
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "2026-08-20T08:00:00+07:00",
                        "Surat Lama",
                        "800/001/SMADA/2026",
                        "DATA LEGACY",
                        "123",
                        "guru",
                        "Migrasi",
                    ),
                )
                connection.commit()
            finally:
                connection.close()

            esurat.init_db(database)
            migrated = sqlite3.connect(database)
            migrated.row_factory = sqlite3.Row
            try:
                row = migrated.execute("SELECT * FROM riwayat_surat").fetchone()
                version = migrated.execute("PRAGMA user_version").fetchone()[0]
            finally:
                migrated.close()
            self.assertEqual(version, 6)
            self.assertEqual(row["nomor_surat"], "800/001/SMADA/2026")
            self.assertEqual(row["status"], "generated")
            self.assertEqual(row["created_by"], "legacy")
            self.assertEqual(row["created_by_role"], "unknown")

    def test_custom_template_schema_migration_preserves_existing_templates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esurat-template-migration-") as temp_dir:
            database = Path(temp_dir) / "legacy.sqlite3"
            connection = sqlite3.connect(database)
            try:
                connection.execute(
                    """
                    CREATE TABLE custom_templates (
                        key TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        description TEXT NOT NULL,
                        category TEXT NOT NULL CHECK (category IN ('guru', 'murid')),
                        default_code TEXT NOT NULL,
                        signer TEXT NOT NULL CHECK (signer IN ('kepsek', 'pemohon', 'wali')),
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
                connection.execute(
                    """
                    INSERT INTO custom_templates (
                        key, label, description, category, default_code, signer,
                        fields_json, filename, content, sha256, active,
                        created_at, updated_at, created_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "template_lama",
                        "Template Lama",
                        "Data template sebelum migrasi.",
                        "guru",
                        "800",
                        "kepsek",
                        "[]",
                        "template_lama.docx",
                        b"legacy-docx",
                        "abc123",
                        1,
                        "2026-09-01T08:00:00+07:00",
                        "2026-09-01T08:00:00+07:00",
                        "admin-lama",
                    ),
                )
                connection.commit()
            finally:
                connection.close()

            esurat.init_db(database)
            migrated = sqlite3.connect(database)
            migrated.row_factory = sqlite3.Row
            try:
                row = migrated.execute(
                    "SELECT * FROM custom_templates WHERE key = 'template_lama'"
                ).fetchone()
                columns = {
                    item["name"]
                    for item in migrated.execute("PRAGMA table_info(custom_templates)")
                }
            finally:
                migrated.close()
            self.assertIsNotNone(row)
            self.assertEqual(row["label"], "Template Lama")
            self.assertEqual(row["content"], b"legacy-docx")
            self.assertEqual(row["person_mode"], "single")
            self.assertIsNone(row["max_people"])
            self.assertTrue({"person_mode", "max_people"}.issubset(columns))


if __name__ == "__main__":
    unittest.main(verbosity=2)
