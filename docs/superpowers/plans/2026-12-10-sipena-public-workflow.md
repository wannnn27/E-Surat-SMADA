# SIPENA Public Workflow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebrand the product-facing interface as SIPENA and simplify the public portal so users focus on the existing letter-creation wizard without access to the archive-code catalogue.

**Architecture:** Keep the existing wizard and staff/admin workspace. Remove duplicate public sidebar directories and clickable summary tiles, retain the archive-code selector only for authenticated staff, and preserve the existing server-side default code behavior for public generation.

**Tech Stack:** Flask/Jinja templates, vanilla JavaScript, Python `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-10-simplify-public-letter-workflow-design.md`

## Global Constraints

- Public users keep the existing letter type, person search, detail, and download workflow.
- Public fields and previews do not expose archive codes; the server uses the configured default archive code.
- The archive-code catalogue API remains staff-protected, and assigned codes remain on generated official documents.
- Keep school identity and technical identifiers (`esurat`, `ESURAT_*`) unchanged.
- Do not change roles, authorization rules, letter templates, or database contracts.

## Review Focus

- Anonymous users must not see the archive-code catalogue, its count, or its trigger; test rendered public HTML and `GET /api/list/kode_arsip`.
- Anonymous fields and preview must not reveal the code; assert `kode_arsip` is absent from public field schemas and preview context.
- Authenticated staff must retain code lookup in the form; assert the endpoint remains available after staff login.
- The wizard's template and person selection must remain intact after removing the duplicate navigation.
- Public and staff-facing page titles must display SIPENA, while official school naming and technical identifiers remain unchanged.

---

### Task 1: Simplify and rebrand the public portal

**Files:**
- Modify: `frontend/templates/public/index.html`
- Modify: `frontend/templates/admin/base.html`
- Modify: `frontend/templates/admin/login.html`
- Modify: `frontend/templates/shared/error.html`
- Modify: `frontend/static/app.js`
- Modify: `frontend/static/css/public.css`
- Modify: `README.md`
- Test: `backend/tests/test_public_workflow.py`
- Test: `backend/tests/test_tu_workflow.py`

**Interfaces:**
- Consumes: Existing `_public_info(...)`, `api_list_kode_arsip`, `require_staff`, and the four-step wizard.
- Produces: Public HTML with only creation-focused navigation; staff-only archive-code picker remains usable in the form.

- [x] **Step 1: Write focused failing tests**

  In `PublicWorkflowTests`, assert that anonymous `/` retains the wizard but omits the Guru/Staff, Siswa, Jenis Surat, and Kode Arsip sidebar actions, the summary strip, and the archive-code modal. Assert `kode_arsip` is absent from anonymous `/api/fields/izin_guru` fields and preview context; assert `GET /api/list/kode_arsip` returns 403. Replace the stale expectation that `/api/list/guru` and `/api/list/murid` are available to anonymous users with their actual not-found behavior. Check SIPENA branding on `/` and `/admin/login`.

  In `TUWorkflowTests`, assert an authenticated operator can still fetch `/api/list/kode_arsip` and that the admin dashboard displays SIPENA branding.

  Assert the public page and admin login page display `SIPENA` rather than `E-Surat SMADA`.

- [x] **Step 2: Run the focused tests and confirm they fail for the expected UI/branding assertions**

  Run: `py -3.14 -m unittest backend.tests.test_public_workflow backend.tests.test_tu_workflow -v`

  Expected: existing sidebar and branding assertions fail; no test should fail due to import or fixture setup.

- [x] **Step 3: Remove duplicate public navigation and markup**

  In `frontend/templates/public/index.html`, keep `Buat Surat` and staff-only TU links. Remove the Guru/Staff, Siswa, Jenis Surat, and Kode Arsip sidebar actions, the redundant summary strip, and the standalone Guru/Siswa directory dialogs. Render the archive-code dialog only when `role` is `admin` or `operator`; retain the wizard, mobile template picker, and staff archive-code field picker.

- [x] **Step 4: Remove JavaScript that only served removed public directories**

  In `frontend/static/app.js`, remove unused person-directory loaders/cards, summary-strip counting/updating, old directory event handlers, and `guru`/`murid`/public `kode` query-panel handlers. Keep the template modal used by the mobile wizard and `openKodeArsipDirectory` used by the staff-only archive field.

- [x] **Step 5: Remove styles for deleted public summaries and directories**

  In `frontend/static/css/public.css`, remove the stat-strip and stat-item rules plus person-directory-only text rules. Keep shared modal-grid styling and archive-code field/modal styles.

- [x] **Step 6: Apply SIPENA product branding**

  Replace visible product labels in the listed templates and the README heading with `SIPENA`. Keep `SMAN 2 Wonosari`, official document content, Python imports, environment variables, and technical filenames unchanged.

- [x] **Step 7: Run focused verification**

  Run: `py -3.14 -m unittest backend.tests.test_public_workflow backend.tests.test_tu_workflow -v`

  Expected: all focused public workflow and staff workflow tests pass.

  Run: `node --check frontend/static/app.js`

  Expected: exit code 0.

- [x] **Step 8: Run full regression verification**

  Run: `py -3.14 -m unittest discover -s backend/tests -t . -v`

  Expected: all backend tests pass, including the updated anonymous API expectations.

No commit is included in this plan because the repository already contains unrelated uncommitted restructuring changes.

Verification completed: `py -3.14 -m unittest discover -s backend/tests -t . -v` passed all 89 tests, `node --check frontend/static/app.js` passed, and `git diff --check` reported no whitespace errors.
