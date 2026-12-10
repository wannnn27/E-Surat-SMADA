# Architecture & Refactoring Design — E-Surat SMADA

**Date:** 2026-12-10
**Reference:** `about_project.md` (Sistem Informasi Persuratan Otomatis Berbasis Web — Tata Usaha SMAN 2 Wonosari)

## 1. Intent & Goals

Align the E-Surat SMADA codebase with professional fullstack engineering standards while strictly preserving all project objectives in `about_project.md`:

- Fast automated letter generation via NIP (teachers/staff) and NIS/NISN (students) lookup.
- Accurate auto-fill of official `.docx` templates and consistent PDF export without altering school numbering rules (`kode/seq/SMADA/year` or admin manual numbers).
- Integrated archival and audit history (`/admin/history`, `/admin/archive`, `/admin/templates`, `/admin/master-data`).
- Clear structural separation between the **Public Application** (letter creation without login by default, or login-gated when `ESURAT_REQUIRE_LOGIN=1`) and the **Admin Application** (authenticated TU staff & admin workspace).

### Non-Goals

- Replacing Flask, SQLite/PostgreSQL, `docxtpl`, or ReportLab (existing stack is fit for purpose).
- Modifying official DOCX templates in `backend/templates_surat/` or master data contracts.
- Breaking backward compatibility for WSGI (`app.py`), CLI scripts (`scripts/*`), or documented API/route contracts.

## 2. Approaches Considered

1. **Minimal Cleanup in `backend/application.py`:** Extract a few helper functions inside the Flask app module and patch CSS inline. *Rejected:* Leaves a 1,400-line God module, fragile endpoint-name RBAC checks, and 4,388 lines of conflicting CSS.
2. **Layered Modular Flask Blueprints + Separated Public/Admin UI (Recommended):** Keep all backend source in `backend/`, organized into `api/`, `repositories/`, and `services/`; enforce fail-closed RBAC at the Blueprint boundary, and split templates/CSS/JS under `frontend/`. *Selected:* Right-sized for Flask, testable, easy to maintain, zero unnecessary framework churn.
3. **Separate Microservices / SPA Rewrite:** Split backend API and React/Vite frontend. *Rejected:* Over-engineered for school TU deployment on single-process Waitress or Vercel Python serverless.

## 3. Target Backend Architecture

```text
app.py                          # WSGI & Waitress entry point
esurat.py                       # Compatibility facade for legacy imports
backend/
  __init__.py                   # Backend application facade
  application.py                # Flask app factory, config validation, middleware, error handlers
  config.py                     # Constants, env parsing, path resolution, regexes
  errors.py                     # Domain exceptions
  utils.py                      # Text/date normalization & validation
  security.py                   # Auth users, password check, host isolation, CSRF, RBAC decorators
  database.py                   # SQLite & PostgreSQL connections, schema init, runtime checks
  registry.py                   # 13 built-in official letter definitions
  api/
    public.py                   # Public letter wizard & lookup/generation APIs
    admin.py                    # Fail-closed /admin/* portal + staff/admin APIs
    auth.py                     # /admin/login, /logout, /api/csrf
    system.py                   # /healthz, /favicon.ico, /robots.txt
  repositories/
    history_repository.py       # History queries, filtering, pagination, CSV export, dashboard overview, detail
    archive_repository.py       # Digital archive storage, retrieval, SHA-256 verification
    template_repository.py      # Custom template CRUD, activation, fingerprinting
    letter_repository.py        # Transactional number reservation, status updates, cancellation
  services/
    master_data_service.py      # Master JSON/PostgreSQL loading & integrity checks
    letter_service.py           # Request validation, signer resolution, template context, generation flow
    template_service.py         # Custom DOCX inspection (zip bombs, macros, external rels) & schema extraction
    rendering_service.py        # Sandboxed Jinja2 DOCX rendering + unresolved token verification
    pdf_rendering.py            # ReportLab DOCX-to-PDF conversion
  scripts/                      # Import, backup, migration, and QA commands
  tests/                        # Workflow tests and synthetic fixtures
  data/                         # Local operational data (ignored by Git)
  templates_surat/              # Active and legacy DOCX templates
  supabase/                     # PostgreSQL migrations
frontend/
  templates/
  static/
docs/                           # Project documentation
```

## 4. Public vs Admin Separation

- **Public Blueprint (`public_bp`)**: `/`, `/api/search`, `/api/list/guru`, `/api/list/murid`, `/api/list/kode_arsip`, `/api/fields/<jenis>`, `/api/preview_render`, `/generate`.
- **Auth Blueprint (`auth_bp`)**: `/admin/login`, `/logout`, `/api/csrf`.
- **Admin Blueprint (`admin_bp`)**:
  - `@admin_bp.before_request` enforces host isolation (`404` on non-admin hosts when `ADMIN_HOSTS` is set) and staff authentication (`admin` or `operator` role) for every `/admin` route by default.
  - `@require_admin` decorator protects admin-only actions (`/admin/archive*`, `/admin/templates*`, `/admin/history/<id>/cancel`, `/admin/api/history/<id>/cancel`, `/api/history/<id>/cancel`).
  - Canonical admin APIs live under `/admin/api/history`, `/admin/api/history/export.csv`, `/admin/api/history/<id>/cancel`, with protected compatibility aliases at `/api/list/riwayat`, `/api/history/export.csv`, and `/api/history/<id>/cancel`.

## 5. Frontend Design & Separation

- **Templates**: Organized into `frontend/templates/public/`, `frontend/templates/admin/`, and `frontend/templates/shared/`, with all inline `style="..."` removed.
- **Stylesheets**: Split monolithic `frontend/static/style.css` (4,388 lines with conflicting themes and unreadable `8px–11px` admin fonts) into:
  - `frontend/static/css/tokens.css` (design tokens, reset, accessible focus rings, shared utilities)
  - `frontend/static/css/public.css` (public wizard layout, stepper, cards, modals)
  - `frontend/static/css/admin.css` (login portal, admin sidebar, readable 13–14px tables/forms, badges, detail view)
- **Scripts**:
  - `frontend/static/session.js` (shared CSRF refresh for forms)
  - `frontend/static/login.js` (login portal UX)
  - `frontend/static/app.js` (public letter wizard)
  - `frontend/static/admin.js` (admin UX: template form category/person_mode/signer sync, slug auto-suggestion, cancellation confirmation)
