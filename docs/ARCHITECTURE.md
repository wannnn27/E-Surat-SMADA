# Arsitektur repository

Source aplikasi dikelompokkan menjadi dua area utama:

- `frontend/` berisi template Jinja (`public/`, `admin/`, `shared/`) dan aset
  browser (`static/css`, `static/js`, `static/vendor`).
- `backend/` berisi Flask app, API, repository, service, test, script, migrasi,
  template DOCX, serta data operasional lokal.

`app.py` tetap menjadi entry point WSGI Vercel/Waitress. `esurat.py` meneruskan
import lama ke package `backend`, sehingga CLI dan pemanggil yang masih memakai
`esurat.*` tetap kompatibel.

## Lapisan backend

| Lapisan | Lokasi | Tanggung jawab |
| --- | --- | --- |
| HTTP/otorisasi | `backend/api/` | Blueprint publik, admin, autentikasi, sistem; parsing request dan status code |
| Aturan bisnis | `backend/services/` | Validasi request, resolusi penandatangan, konteks template, render DOCX, konversi PDF |
| Akses data | `backend/repositories/` | Query berparameter, pagination, transaksi penomoran, arsip, template |
| Infrastruktur | `backend/config.py`, `backend/database.py` | Env, path, koneksi SQLite/PostgreSQL, skema, indeks, migrasi ringan |
| Registry | `backend/registry.py` | 13 jenis surat bawaan; template kustom digabung saat runtime |

Route tidak menulis SQL dan repository tidak menyusun response HTTP.

## Siklus request

`backend/application.py` memasang satu `before_request` dan satu `after_request`:

1. Sesi yang sudah login divalidasi ulang terhadap `users.json` (username, role,
   `auth_version`, dan batas usia sesi absolut).
2. Tanpa autentikasi, request hanya diterima dari alamat loopback.
3. Bila `ESURAT_REQUIRE_LOGIN=1`, request non-exempt diarahkan ke login.
4. Request `POST`/`PUT`/`PATCH`/`DELETE` wajib menyertakan token CSRF.
5. Database dipastikan siap, lalu fingerprint template kustom dibandingkan agar
   perubahan dari instance lain langsung terlihat tanpa restart.
6. `after_request` menambahkan CSP, `X-Frame-Options`, `nosniff`,
   `Referrer-Policy`, `Permissions-Policy`, dan `Cache-Control: no-store` untuk
   response non-static.

## Batas publik dan admin

- Publik: `/`, `/api/search`, `/api/list/{guru,murid,kode_arsip}`,
  `/api/fields/<jenis>`, `/api/preview_render`, `/generate`.
- Admin: seluruh `/admin/*` dilindungi `before_request` fail-closed; route
  administratif tertentu menambah `@require_admin`. Alias lama di `/api/*`
  memakai decorator otorisasi yang sama.
- `ADMIN_HOSTS`/`PUBLIC_HOSTS` memisahkan domain portal admin dari portal publik.
- Portal publik tidak memerlukan login secara default; panel admin, riwayat,
  ekspor, arsip, template, nomor manual, dan pembatalan selalu memerlukan staf.

## Alur pembuatan surat

1. Request divalidasi dan identitas dicocokkan dengan master resmi (NIP/NIS/NISN).
2. Nomor surat dialokasikan dalam transaksi; `request_id` membuat proses idempoten
   dan nomor yang dibatalkan tidak pernah dipakai ulang.
3. DOCX dirender dengan `docxtpl` di sandbox Jinja, lalu diverifikasi agar tidak
   ada placeholder tersisa.
4. Salinan pertama disimpan ke arsip database privat; unduhan format lain
   dirender ulang dari sumber yang sama agar nomor dan isi tetap konsisten.
5. PDF dibuat dari DOCX hasil render, bukan dari jalur terpisah.

## Data dan persistensi

- Master JSON dimuat saat startup dan divalidasi; template dihitung hash-nya.
- SQLite untuk satu proses; PostgreSQL untuk Vercel/multi-instance.
- PostgreSQL memakai schema privat `esurat`, RLS, dan role runtime
  `esurat_runtime`; aplikasi tidak memakai REST/GraphQL Supabase.
- Indeks riwayat mencakup `created_at`, `jenis_key`, `created_by`, serta indeks
  ekspresi `datetime(created_at)` pada SQLite untuk filter tanggal.
- Data operasional, backup, dan QA berada di luar Git melalui `ESURAT_DATA_ROOT`.

## Verifikasi

Perintah lengkap ada di `README.md` dan `docs/RELEASE_CHECKLIST.md`. Ringkasnya:

```powershell
python -m unittest discover -s backend/tests -t . -v
python -m pyrefly check --config pyrefly.toml --min-severity warn
python backend/scripts/generate_qa_letters.py
python -m compileall -q app.py backend esurat.py
node --check frontend/static/app.js
```
