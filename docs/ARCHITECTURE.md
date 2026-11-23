# Panduan struktur dan debugging

Dokumen ini menjelaskan batas modul repository agar perubahan mudah ditelusuri
dan diuji.

## Struktur utama

| Lokasi | Tanggung jawab |
| --- | --- |
| `app.py` | Entry point WSGI dan server Waitress lokal |
| `esurat/application.py` | Factory Flask, middleware, autentikasi request, dan HTTP routes |
| `esurat/*_repository.py` | Query dan akses persisten untuk domain tertentu |
| `esurat/*_service.py` | Aturan bisnis dan orkestrasi operasi domain |
| `esurat/database.py` | Koneksi, migrasi schema, dan operasi inti surat/template |
| `esurat/registry.py` | Kontrak 13 jenis surat bawaan |
| `templates/`, `static/` | UI Jinja, JavaScript, CSS, dan aset web |
| `templates_surat/` | DOCX aktif, legacy, dan master teknis |
| `tests/` | Test unit/integrasi dengan data sintetis |
| `scripts/` | Import, backup, migrasi, provisioning, dan QA |
| `docs/` | Panduan operator, audit, release, dan arsitektur |

## Alur debugging fitur surat

1. Validasi field, identitas, dan kategori: `esurat/letters.py`.
2. Reservasi nomor, idempotensi, serta status render: `esurat/database.py`.
3. Render DOCX/PDF: `esurat/rendering.py` dan `esurat/pdf_rendering.py`.
4. Arsip file final dan verifikasi checksum: `esurat/archive_service.py`.
5. Query daftar/filter/ekspor riwayat: `esurat/history_repository.py`.
6. HTTP response, nama unduhan, header request, dan otorisasi route:
   `esurat/application.py`.

Jika unduhan gagal, gunakan `X-Request-ID` dari respons/riwayat untuk menemukan
record; periksa `status`, `error`, dan `updated_at`; lalu cocokkan apakah arsip
digital tersedia dan checksum-nya cocok. File arsip ditulis hanya setelah
status `generated` dan disimpan satu kali per record agar retry idempoten tidak
mengganti berkas yang sudah diarsipkan.

## Batas tanggung jawab

- Route memvalidasi protokol HTTP dan role; jangan menaruh SQL atau aturan domain
  panjang di fungsi route.
- Repository menerima filter/parameter dan memakai placeholder SQL untuk nilai.
- Service menjadi tempat aturan domain seperti status yang boleh diarsipkan,
  checksum, atau orkestrasi beberapa operasi.
- Database/migrasi berjalan untuk SQLite lokal dan PostgreSQL privat; tabel
  PostgreSQL harus masuk schema `esurat`, RLS, dan revoke akses publik.
- Template DOCX dan fixture test tidak boleh berisi data pribadi produksi.

## Perintah verifikasi lokal

```powershell
python -m unittest discover -s tests -v
python -m compileall -q app.py esurat scripts tests
node --check static/app.js
node --check static/login.js
node --check static/session.js
python -m pyrefly check --config pyrefly.toml --min-severity warn
```

Mulai dengan test terdekat pada domain yang diubah, lalu jalankan suite penuh
sebelum membuka PR atau membuat kandidat rilis.
