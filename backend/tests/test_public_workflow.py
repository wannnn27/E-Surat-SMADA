"""Users generate without login; administrative actions stay protected."""

from __future__ import annotations

import os
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

import esurat
from backend.tests import test_tu_workflow as fixtures


class PublicWorkflowTests(unittest.TestCase):
    login = fixtures.TUWorkflowTests.login
    form = fixtures.TUWorkflowTests.form
    generate = fixtures.TUWorkflowTests.generate

    def setUp(self):
        fixtures.TUWorkflowTests.setUp(self)
        config = dict(self.app.config)
        config.pop("REQUIRE_LOGIN", None)
        with patch.dict(os.environ):
            os.environ.pop("ESURAT_REQUIRE_LOGIN", None)
            self.app = esurat.create_app(config)
        self.client = self.app.test_client()

    def test_user_can_preview_and_download_without_login(self):
        self.assertFalse(self.app.config["REQUIRE_LOGIN"])
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        home_html = home.get_data(as_text=True)
        self.assertNotIn("Login Admin", home_html)
        self.assertNotIn("/admin/login", home_html)
        self.assertNotIn('href="/login', home_html)
        self.assertEqual(self.client.get("/login").status_code, 404)
        for path in ("/api/fields/surat_keterangan_guru", "/api/search?q=GURU&kategori=guru"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        for path in ("/api/list/guru", "/api/list/murid"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.get("/api/list/kode_arsip").status_code, 403)
        state = self.client.get("/api/csrf").get_json()
        self.assertFalse(state["authenticated"])
        self.assertFalse(state["login_required"])
        self.assertIsNone(state["login_url"])
        fields = self.client.get("/api/fields/surat_keterangan_guru").get_json()["fields"]
        self.assertNotIn("kode_arsip", [field["name"] for field in fields])
        form = self.form()
        preview = self.client.post("/api/preview_render", data=form, headers={"X-CSRFToken": state["csrf_token"]})
        self.assertEqual(preview.status_code, 200)
        self.assertNotIn("kode_arsip", preview.get_json()["context"])
        word = self.generate(form=form)
        self.assertEqual(word.status_code, 200)
        pdf = self.generate(form={**form, "output_format": "pdf"})
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(word.headers["X-Letter-Number"], pdf.headers["X-Letter-Number"])
        with closing(sqlite3.connect(self.database)) as conn:
            rows = conn.execute("SELECT created_by, created_by_role FROM riwayat_surat").fetchall()
        self.assertEqual(rows, [("public", "user")])

    def test_public_homepage_focuses_on_creation_and_hides_internal_directories(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('class="workspace-brand" href="/" aria-label="SIPENA, halaman utama"', page)
        self.assertNotIn('class="workspace-nav"', page)
        self.assertIn('id="stepPanel1"', page)
        for action in ("guru", "murid", "templates", "arsip"):
            self.assertNotIn(f'data-nav-action="{action}"', page)
        self.assertNotIn("data-stat-action", page)
        self.assertNotIn('class="stats-summary-strip"', page)
        self.assertNotIn('id="statsDataJson"', page)
        for dialog_id in ("modalGuru", "modalMurid", "modalKodeArsip"):
            self.assertNotIn(f'id="{dialog_id}"', page)
        self.assertIn("SIPENA", page)
        self.assertNotIn("E-Surat SMADA", page)

        admin_login = self.client.get("/admin/login")
        self.assertEqual(admin_login.status_code, 200)
        self.assertIn("SIPENA", admin_login.get_data(as_text=True))
        self.assertNotIn("E-Surat SMADA", admin_login.get_data(as_text=True))

        self.login()
        staff_page = self.client.get("/").get_data(as_text=True)
        self.assertIn('data-nav-action="home"', staff_page)
        self.assertIn('href="/admin/history"', staff_page)

    def test_anonymous_user_cannot_access_admin_actions(self):
        for path in ("/admin", "/admin/history", "/admin/history/1", "/admin/master-data", "/admin/templates"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/admin/login", response.headers["Location"])
        for path in ("/api/list/riwayat", "/api/history/export.csv"):
            self.assertEqual(self.client.get(path).status_code, 403, path)
        token = self.client.get("/api/csrf").get_json()["csrf_token"]
        for path in ("/admin/templates", "/api/history/1/cancel", "/admin/templates/sample/delete"):
            self.assertEqual(self.client.post(path, data={"csrf_token": token}).status_code, 403, path)
        form = self.form()
        form["nomor_surat_custom"] = "MANUAL/TEST/2026"
        self.assertEqual(self.generate(form=form).status_code, 422)
        self.assertEqual(self.generate(token="incorrect-token").status_code, 403)

    def test_admin_can_login_and_manage_while_public_access_stays_open(self):
        self.login("admin-tu")
        self.assertEqual(self.client.get("/admin").status_code, 200)
        self.assertEqual(self.client.get("/admin/templates").status_code, 200)
        self.assertEqual(self.client.get("/api/list/riwayat").status_code, 200)
        self.assertEqual(self.app.test_client().get("/").status_code, 200)

    def test_host_separation_isolates_admin_routes_from_esurat_domain(self):
        config = dict(self.app.config)
        config["ADMIN_HOSTS"] = "admin.esurat.example"
        config["PUBLIC_HOSTS"] = "esurat.example"
        config["PUBLIC_URL"] = "https://esurat.example"
        separated = esurat.create_app(config)
        client = separated.test_client()

        public_home = client.get("/", headers={"Host": "esurat.example"})
        self.assertEqual(public_home.status_code, 200)
        public_html = public_home.get_data(as_text=True)
        self.assertNotIn("Login Admin", public_html)
        self.assertNotIn("/admin/login", public_html)
        for hidden_path in ("/admin", "/admin/login", "/admin/history", "/api/list/riwayat"):
            self.assertEqual(
                client.get(hidden_path, headers={"Host": "esurat.example"}).status_code,
                404,
                hidden_path,
            )

        admin_root = client.get("/", headers={"Host": "admin.esurat.example"}, follow_redirects=False)
        self.assertEqual(admin_root.status_code, 302)
        self.assertEqual(admin_root.headers["Location"], "/admin")
        admin_login_page = client.get("/admin/login", headers={"Host": "admin.esurat.example"})
        self.assertEqual(admin_login_page.status_code, 200)
        self.assertIn("https://esurat.example", admin_login_page.get_data(as_text=True))
