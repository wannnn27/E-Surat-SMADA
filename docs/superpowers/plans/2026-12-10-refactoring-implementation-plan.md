# E-Surat SMADA Refactoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Refactor E-Surat SMADA into a clean layered architecture with strict Public/Admin separation, legible unified UI, comprehensive tests, and accurate documentation.

**Architecture:** Extract `repositories/`, `services/`, and `blueprints/` from `esurat/application.py` and `esurat/database.py`; enforce fail-closed RBAC on `admin_bp`; split frontend templates, CSS (`tokens.css`, `public.css`, `admin.css`), and JS (`app.js`, `admin.js`, `login.js`, `session.js`).

**Tech Stack:** Python 3.11+, Flask 3.1.3, SQLite / PostgreSQL (`psycopg`), `docxtpl`, ReportLab, Vanilla JS, CSS custom properties, `unittest`, `pyrefly`, `bandit`.

**Spec:** `docs/superpowers/specs/2026-12-10-refactoring-architecture-design.md`

## Global Constraints

- Preserve all goals and school numbering rules in `about_project.md`.
- Maintain compatibility for `app.py`, `esurat.__init__`, `scripts/*`, and all existing HTTP contracts.
- Keep `pyrefly check --config pyrefly.toml --min-severity warn` at 0 diagnostics.
- Keep `scripts/check_no_sensitive_tracking.py` passing with zero operational data in Git.

## Review Focus

- `_normalize_text(None)` must return `""` rather than `"None"` so JSON `null` fields cannot become literal `"None"`.
- `favicon.ico` must not leak open file descriptors (`ResourceWarning`).
- Admin dashboard links must not redirect-loop when `ADMIN_HOSTS` and `PUBLIC_HOSTS` are separated.
- Admin blueprint must fail-closed (`401`/`403`/`302` to `/admin/login`) for unauthenticated/non-admin callers, including all admin API endpoints.
- Admin tables and forms must use readable typography (`>= 12px–14px`), no inline styles, and zero conflicting dark-theme overrides.

---

### Task 1: Core Utilities, Security Decorators, and Repository Layer

**Files:**
- Modify: `esurat/utils.py`, `esurat/security.py`, `esurat/database.py`
- Create: `esurat/repositories/__init__.py`, `esurat/repositories/history_repository.py`, `esurat/repositories/archive_repository.py`, `esurat/repositories/template_repository.py`, `esurat/repositories/letter_repository.py`
- Test: `tests/test_operations.py`

- [x] Fix `_normalize_text(None)` in `esurat/utils.py` to return `""`.
- [x] Add `require_staff`, `require_admin`, `LoginRateLimiter`, and `safe_next_path` helpers in `esurat/security.py`.
- [x] Extract DB repository functions into `esurat/repositories/` (moving overview/detail SQL out of `application.py`, adding mimetype/format lookup for archives, moving custom template and letter reservation queries out of `database.py`).
- [x] Run unit tests for repository & security modules.

### Task 2: Service Layer

**Files:**
- Create: `esurat/services/__init__.py`, `esurat/services/master_data_service.py`, `esurat/services/letter_service.py`, `esurat/services/template_service.py`, `esurat/services/rendering_service.py`, `esurat/services/pdf_rendering.py`
- Test: `tests/test_app.py`, `tests/test_audit_regressions.py`

- [x] Move master data loading/validation, letter request validation/context building, custom template DOCX inspection, Jinja DOCX rendering, and PDF conversion into `esurat/services/`.
- [x] Ensure `application._render_letter` / `application._load_master_state` hooks remain compatible with existing test monkeypatches.

### Task 3: Blueprints & App Factory Refactoring

**Files:**
- Create: `esurat/blueprints/__init__.py`, `esurat/blueprints/public.py`, `esurat/blueprints/admin.py`, `esurat/blueprints/auth.py`, `esurat/blueprints/system.py`
- Modify: `esurat/application.py`, `esurat/__init__.py`
- Test: `tests/test_public_workflow.py`, `tests/test_tu_workflow.py`

- [x] Implement `public_bp`, `admin_bp`, `auth_bp`, `system_bp` with fail-closed `@admin_bp.before_request` and `@require_admin` checks.
- [x] Fix `/admin` & `/admin/archive` cross-links to use `admin.master_data` and `public_portal_url`.
- [x] Fix `/favicon.ico` to serve bytes from memory (no `FileIO` leak).
- [x] Remove obsolete duplicate files in `esurat/` after updating imports across `scripts/` and `tests/`.

### Task 4: Frontend Refactoring, Design Overhaul, & Public/Admin Separation

**Files:**
- Create: `static/css/tokens.css`, `static/css/public.css`, `static/css/admin.css`, `static/admin.js`
- Create: `templates/public/index.html`, `templates/admin/base.html`, `templates/admin/dashboard.html`, `templates/admin/history.html`, `templates/admin/history_detail.html`, `templates/admin/archive.html`, `templates/admin/master.html`, `templates/admin/templates.html`, `templates/admin/guide.html`, `templates/admin/login.html`, `templates/shared/error.html`
- Modify: `static/app.js`
- Delete: obsolete `static/style.css` and flat `templates/*.html` once migrated

- [x] Build clean, unified CSS (`tokens.css`, `public.css`, `admin.css`) eliminating conflicting themes and fixing admin typography (`13–14px` body, `tabular-nums`, proper contrast).
- [x] Organize Jinja templates into `public/`, `admin/`, `shared/` without inline styles.
- [x] Add `static/admin.js` for dynamic template upload form constraints (`category` <-> `person_mode` <-> `signer`), key auto-fill, and detail-page cancellation UX.
- [x] Add field inspection badges on `/admin/templates`, operator filter + file format indicator on `/admin/archive`, and cancellation panel on `/admin/history/<id>`.

### Task 5: Comprehensive Testing, Static Analysis, & Documentation

**Files:**
- Create/Update: `tests/test_public_admin_separation.py`, `tests/test_app.py`, `tests/test_tu_workflow.py`, `tests/test_public_workflow.py`, `tests/test_operations.py`, `tests/test_audit_regressions.py`
- Restore/Update: `.env.example`, `README.md`, `templates_surat/README.md`, `docs/ARCHITECTURE.md`, `docs/PANDUAN_TU.md`

- [x] Add tests for Blueprint RBAC isolation, `/admin/api/*` endpoints, detail-page cancellation, archive operator filter & format metadata, `_normalize_text(None)`, and asset/template separation.
- [x] Run full test suite, `generate_qa_letters.py`, `pyrefly`, `bandit`, `node --check`, `compileall`, and `check_no_sensitive_tracking.py`.
- [ ] Live browser/HTTP smoke checks on the target deployment (requires the school server or Vercel/Supabase credentials).

## Execution status (2026-12-10)

Implemented paths use `backend/` and `frontend/`; the old `esurat/`, `scripts/`,
`static/`, `templates/`, and `tests/` locations no longer exist.

- Automated gates pass locally: 87 unit/integration tests, `pyrefly` (0 diagnostics),
  `compileall`, `node --check`, QA DOCX generation, and the sensitive-tracking check.
- `tests/test_public_admin_separation.py` was not created as a separate module;
  its coverage lives in `backend/tests/test_public_workflow.py` and
  `backend/tests/test_tu_workflow.py` (host isolation, anonymous denial, RBAC,
  legacy `/api/*` aliases, cancellation).
- A per-request TTL cache for the custom-template fingerprint was evaluated and
  rejected: it broke the cross-instance refresh regression test, so freshness wins.
- History filter indexes were added for SQLite and PostgreSQL (`created_at`,
  `jenis_key`, `created_by`, plus a SQLite expression index on `datetime(created_at)`).
- `.env.example` and the historical audit/status documents were restored because
  `README.md` still links to them; operational command paths in the guides were
  updated to `backend/scripts/` and `frontend/static/`.
- Live browser, printer, Word, Vercel, and Supabase verification remains a manual
  gate; it was not executed in this environment.
