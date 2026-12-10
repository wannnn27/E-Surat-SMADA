# SIPENA

SIPENA adalah aplikasi internal Tata Usaha untuk membuat surat Word (DOCX) dan PDF dari
data master resmi. Aplikasi memvalidasi identitas, mengalokasikan nomor secara
transaksional, mencatat aktor, dan menyediakan riwayat yang dapat dicari,
dibatalkan tanpa memakai ulang nomor, serta diekspor ke CSV.

## Peta repository

```text
app.py                 Entry point WSGI dan server lokal
backend/               Seluruh backend, tooling, data, dan template surat
  api/                 Blueprint publik, admin, autentikasi, dan sistem
  repositories/        Query database untuk satu domain
  services/            Aturan bisnis dan orkestrasi fitur
  scripts/             Operasi import, backup, migrasi, dan QA
  tests/               Test alur dan fixture sintetis
  data/                Data operasional lokal (diabaikan Git)
  templates_surat/     DOCX aktif, referensi legacy, dan master kop
  supabase/            Migrasi PostgreSQL
frontend/              UI publik/admin, template, dan aset browser
  templates/           Halaman Jinja publik/admin/shared
  static/              JavaScript, CSS, dan aset browser
docs/                  Dokumentasi, audit, dan spesifikasi proyek
esurat.py              Facade kompatibilitas untuk import lama
```

Pola penempatan pekerjaan: route hanya mengurus HTTP dan otorisasi; query
berparameter ditempatkan pada repository; aturan bisnis lintas langkah berada
pada service; `backend/database.py` mengelola koneksi serta skema. Letakkan fixture
sintetis di `backend/tests/fixtures/`; master produksi, secret, database, backup, dan
hasil render sementara tetap di luar Git.

> **Status rilis:** kode saat ini adalah kandidat **pilot internal terbatas**,
> belum rilis produksi. Data pribadi telah dikeluarkan dari Git index pada
> working tree ini, tetapi data masih pernah masuk history/remote GitHub. History,
> cache, fork, clone, deployment lama, dan respons insiden harus ditangani oleh
> pemilik repository sebelum aplikasi diberikan kepada sekolah. Lihat
> [Audit Produksi](docs/AUDIT_PRODUKSI.md) dan
> [Checklist Rilis](docs/RELEASE_CHECKLIST.md).

## Cakupan fitur

Tiga belas template bawaan telah menjadi template dinamis; administrator juga mendapat
dashboard operasional di `/admin` dan dapat menambahkan template DOCX sendiri dari
halaman `/admin/templates`:

| Kategori | Jenis surat | Penandatangan |
| --- | --- | --- |
| Guru/staf | Permohonan izin | Pemohon |
| Guru/staf | Permohonan cuti | Pemohon |
| Guru/staf | Pemberitahuan sakit | Pemohon |
| Guru/staf | Surat tugas | Kepala Sekolah |
| Guru/staf | Surat keterangan | Kepala Sekolah |
| Siswa | Izin tidak masuk | Orang tua/wali |
| Siswa (1–3 siswa/surat) | Dispensasi kegiatan | Kepala Sekolah |
| Umum | Surat pengantar, permohonan penceramah, undangan | Kepala Sekolah |
| Guru/staf | Surat pengantar cuti | Kepala Sekolah |
| Siswa | Surat keterangan kehilangan, rekomendasi | Kepala Sekolah |

Delapan belas DOCX di `backend/templates_surat/legacy/` belum aktif dan tidak boleh
dianggap siap generate. Ringkasan layar juga bukan pratinjau visual dokumen;
hasil Word atau PDF tetap wajib diperiksa sebelum diterbitkan.

Kontrol yang tersedia pada kandidat ini:

- login staf wajib secara default ketika akun dikonfigurasi; role `operator`
  untuk pembuatan surat, data master, riwayat, dan ekspor; role `admin` juga
  menangani pembatalan, nomor manual, serta pengelolaan template;
- session admin 8 jam, login throttling, CSRF, cookie aman, dan retry token CSRF
  satu kali di browser;
- nomor otomatis unik/idempoten pada satu instance SQLite atau PostgreSQL;
- nomor manual hanya untuk admin;
- audit aktor bernama, filter tanggal WIB/operator dan detail riwayat,
  pencarian/pagination data master, panduan TU dalam aplikasi, pembatalan bernomor,
  ekspor CSV, arsip dokumen DOCX/PDF yang dapat diunduh admin, dan template tambahan persisten di database privat;
- fail-fast bila data/template/database persisten tidak tersedia;
- unduhan Word dan PDF memakai template, nomor surat, serta entri riwayat yang sama;
- hasil DOCX/PDF baru tersimpan di tabel arsip database privat; hanya admin dapat
  membuka `/admin/archive` dan mengunduh berkasnya. Riwayat sebelum fitur ini
  hanya memiliki metadata dan tidak memiliki file yang bisa dipulihkan;
- CI dengan fixture sintetis dan pemeriksaan agar data operasional tidak masuk
  kembali ke Git.

## Arsitektur yang didukung

Aplikasi mendukung dua profil penyimpanan:

```text
Lokal/LAN: browser --> HTTPS/reverse proxy --> satu proses Flask --> SQLite persisten
Cloud: browser --> HTTPS Vercel --> Flask Function --> Supabase PostgreSQL
```

SQLite tetap ditujukan untuk satu proses dan tidak boleh ditempatkan pada network
share. Vercel hanya didukung bila `DATABASE_URL` menunjuk PostgreSQL persisten dan
akun staf serta secret stabil aktif. Dashboard dan API admin selalu memerlukan
login; wizard surat publik tetap terbuka kecuali `ESURAT_REQUIRE_LOGIN=1`.
Tanpa PostgreSQL aplikasi menolak startup;
fallback database demo/sementara sudah dihapus.

## Instalasi pengembangan

Persyaratan: Python 3.11+, browser modern, serta Microsoft Word/aplikasi DOCX
yang ditetapkan sekolah untuk pemeriksaan hasil.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

`import esurat` tidak membaca data produksi dan tidak membuat database. Aplikasi
baru memuat master dan menginisialisasi database ketika `create_app()`/`app.py`
dijalankan.

## Provision data secara privat

Direkomendasikan memakai root di luar repository:

```text
D:\E-Surat-Private\
|-- source\       # tiga workbook sumber resmi
|-- master\       # tiga JSON hasil import
|-- runtime\      # surat_smada.db
`-- config\       # users.json
```

Atur environment pada konfigurasi service/secret manager:

```powershell
$env:ESURAT_DATA_ROOT='D:\E-Surat-Private'
python backend/scripts/import_excel_data.py          # validasi/check-only
python backend/scripts/import_excel_data.py --write  # publikasi JSON setelah disetujui
```

Nama file workbook default dijelaskan oleh output skrip import. Gunakan
`--guru-file`, `--murid-file`, dan `--kode-file` bila namanya berbeda. Override
`ESURAT_SOURCE_DIR`, `ESURAT_DATA_DIR`, dan `ESURAT_DB_PATH` tersedia untuk tata
letak nonstandar.

## Migrasi ke Supabase PostgreSQL

Gunakan **Transaction Pooler** Supabase (port `6543`) untuk runtime Vercel. Simpan
connection string sebagai secret `DATABASE_URL`; jangan menaruh password database
di `.env`, Git, screenshot, atau chat. Driver menonaktifkan named prepared
statements agar kompatibel dengan transaction pooling. Tambahkan
`sslmode=require` pada URI dan pertahankan `ESURAT_AUTO_MIGRATE_DATABASE=0` di
runtime; cold start hanya memverifikasi schema dan tidak menjalankan DDL.

Sebelum migrasi, buat dan verifikasi backup lokal. Script migrasi hanya menerima
target kosong dan menulis master, riwayat, serta seed counter dalam satu transaksi:

```powershell
python backend/scripts/backup_data.py --include-excel
python backend/scripts/verify_backup.py <folder-backup>
python backend/scripts/migrate_sqlite_to_postgres.py --dry-run
$env:DATABASE_URL='<transaction-pooler-secret>'
python backend/scripts/migrate_sqlite_to_postgres.py
Remove-Item Env:DATABASE_URL
```

Tabel berada di schema privat `esurat`, RLS aktif, dan akses Data API untuk
`anon`, `authenticated`, serta `service_role` dicabut. Aplikasi tidak memakai
REST/GraphQL Supabase; Data API sebaiknya dinonaktifkan pada project ini.

Migrasi remote awal ke project **E-Surat-SMADA** selesai diverifikasi pada
29 Agustus 2026: 50 guru, 750 murid, 146 kode arsip, 9 riwayat, dan 3 seed
counter. Uji rollback memastikan counter atomik dan indeks nomor baru bekerja;
data legacy yang sudah terduplikasi tetap dipertahankan sebagai arsip.

Environment minimum Vercel selain `DATABASE_URL`:

```text
ESURAT_SECRET_KEY=<acak-panjang-dan-stabil>
ESURAT_USERNAME=<akun-bootstrap>
ESURAT_PASSWORD_HASH=<hash-werkzeug>
ESURAT_DEFAULT_ROLE=admin
ESURAT_HTTPS=1
ESURAT_NUMBER_SUFFIX=SMADA
ESURAT_AUTO_MIGRATE_DATABASE=0
```

Kredensial bootstrap tunggal dapat dipakai sebagai akun admin. Untuk beberapa
staf, gunakan akun individual dengan role `operator` atau `admin` dalam file akun
privat. Secara default `ESURAT_REQUIRE_LOGIN=0`: pengguna membuka web, memilih
jenis surat, mencari NIP/NIS, dan membuat surat tanpa login. Panel admin,
riwayat, ekspor, pengelolaan template, nomor manual, dan pembatalan tetap
memerlukan otorisasi. Mode `1` tersedia jika seluruh aplikasi ingin dibatasi
dengan login, tetapi bukan alur pengguna default.

Untuk provisioning awal tanpa menyalin secret ke chat atau command history,
hubungkan folder ke project Vercel lalu jalankan prompt lokal berikut. Script
mengaktifkan role `esurat_runtime` berhak minimum, menguji read/write dengan
rollback, dan menyimpan seluruh environment hanya untuk Production:

```powershell
python backend/scripts/provision_vercel.py --project-ref <project-ref> --region <region>
```

Jalankan seluruh migrasi di `backend/supabase/migrations/` secara berurutan, termasuk
migrasi role runtime, tabel `custom_templates`, dan arsip surat, sebelum provisioning.
Migrasi arsip memberi role `esurat_runtime` akses baca/tulis minimum yang dibutuhkan
aplikasi dan tetap membatasi akses melalui RLS.
Untuk deployment yang sudah berjalan, terapkan migrasi baru sebelum memperbarui
versi aplikasi karena startup PostgreSQL sekarang memverifikasi tabel arsip.
Password
database Supabase hanya dipakai selama proses dan tidak disimpan; password login
admin dipilih oleh administrator pada prompt lokal.

## Akun dan secret

Buat hash untuk setiap administrator pada mesin admin. Script memakai input password
tersembunyi dan konfirmasi sehingga plaintext tidak masuk command history:

```powershell
python backend/scripts/generate_password_hash.py
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Simpan akun di `D:\E-Surat-Private\config\users.json`, bukan di Git:

```json
[
  {
    "username": "admin-esurat",
    "password_hash": "<hash-yang-dihasilkan>",
    "role": "admin",
    "active": true
  },
  {
    "username": "operator-tu",
    "password_hash": "<hash-unik-untuk-operator>",
    "role": "operator",
    "active": true
  }
]
```

Konfigurasi minimum LAN:

```powershell
$env:ESURAT_HOST='127.0.0.1'
$env:ESURAT_PORT='5000'
$env:ESURAT_DATA_ROOT='D:\E-Surat-Private'
$env:ESURAT_USERS_FILE='D:\E-Surat-Private\config\users.json'
$env:ESURAT_SECRET_KEY='<secret-acak-stabil>'
$env:ESURAT_HTTPS='1'
python app.py
```

Jangan mengubah `ESURAT_SECRET_KEY` pada restart biasa. Perubahan secret memang
mengakhiri semua session/token CSRF. Browser menangani token CSRF kedaluwarsa
dengan meminta token baru dan mengulangi satu request; jika session login sudah
berakhir, staf harus login ulang. Sesi berakhir paling lambat sesuai batas jam
sejak login, termasuk jika terus digunakan. Saat sesi berakhir pada formulir surat,
login kembali di tab baru agar formulir tetap terbuka. Lihat seluruh variabel di
[.env.example](.env.example).

## Menjalankan dan memeriksa

Untuk evaluasi satu PC, `ESURAT_HOST=127.0.0.1` tanpa akun admin masih didukung.
Mode tersebut tidak menyediakan dashboard admin dan request dari alamat
non-loopback akan ditolak.

```powershell
python app.py
```

Buka `http://127.0.0.1:5000` dan cek health lokal di `/healthz`. Endpoint health
tidak menampilkan jumlah guru/siswa dan tetap harus dibatasi pada reverse proxy.
Staf login untuk membuka dashboard `/admin` dan membuat surat dari `/`.
Dashboard menampilkan metrik dan aktivitas
surat, status sistem, ringkasan data master, halaman riwayat terfilter di
`/admin/history`, panduan TU di `/admin/guide`, serta halaman admin untuk template di
`/admin/templates`. Keluar dari panel admin mengakhiri sesi dan mengembalikan
pengguna ke layar login.

Pemeriksaan kandidat rilis:

```powershell
python -m pip install -r requirements-dev.txt
python backend/scripts/check_no_sensitive_tracking.py
python -m pip check
python -m unittest discover -s backend/tests -t . -v
python backend/scripts/generate_qa_letters.py
python -m compileall app.py backend esurat.py
node --check frontend/static/app.js
node --check frontend/static/admin.js
node --check frontend/static/login.js
node --check frontend/static/session.js
python -m pyrefly check --config pyrefly.toml --min-severity warn
```

QA DOCX selalu memakai data sintetis dari `backend/tests/fixtures/`, bukan master
produksi. Workflow CI menjalankan pemeriksaan yang sama pada Python 3.11 dan
3.14. Pemeriksaan Word, Print Preview, printer nyata, HTTPS, backup/restore, dan
rekonsiliasi nomor tetap gate manual sekolah.

## Backup dan pemeliharaan

```powershell
python backend/scripts/backup_data.py
python backend/scripts/backup_data.py --include-excel
python backend/scripts/backup_data.py --output-dir D:\Backup-E-Surat
python backend/scripts/verify_backup.py D:\Backup-E-Surat\surat-smada-YYYYMMDD-HHMMSS
```

Skrip mengikuti `ESURAT_DATA_ROOT` beserta override granular. Verifikator
memeriksa daftar file, ukuran, SHA-256, file tambahan/hilang, dan SQLite
`quick_check`. Backup mengandung
PII: enkripsi, batasi akses, simpan di media terpisah, tetapkan retensi, dan uji
restore. Jangan edit SQLite atau JSON hasil import secara manual.

Untuk rebuild seluruh 13 template aktif:

```powershell
python backend/scripts/build_docx_templates.py
```

Jalankan dalam maintenance window, kemudian ulangi test, QA DOCX, pemeriksaan
Word, dan persetujuan dua orang.

## Dokumentasi

- [Arsitektur repository](docs/ARCHITECTURE.md) — struktur frontend/backend,
  batas modul, dan kompatibilitas entry point.
- [Struktur data operasional](docs/DATA_PROVISIONING.md) — lokasi data privat,
  konfigurasi, dan perlindungan dari tracking Git.
- [Struktur template surat](docs/TEMPLATE_SURAT.md) — template aktif, legacy,
  dan proses rebuild.
- [Desain refactoring](docs/superpowers/specs/2026-12-10-refactoring-architecture-design.md)
  — keputusan arsitektur dan pemisahan publik/admin.
- [Rencana implementasi refactoring](docs/superpowers/plans/2026-12-10-refactoring-implementation-plan.md)
  — urutan pekerjaan dan kriteria verifikasi.

Dokumen audit dan status di bawah adalah catatan historis pada tanggalnya. Untuk
kondisi kode saat ini, gunakan README ini dan `docs/ARCHITECTURE.md`.

- [Alur pengguna dan admin 8 Oktober 2026](docs/AKSES_PENGGUNA_2026-10-08.md) —
  pengguna tanpa login, akses admin, dan konfigurasi server yang sudah terpasang.
- [Audit sistem 2 Oktober 2026](docs/AUDIT_SISTEM_2026-10-02.html) —
  perbaikan bug, keputusan fitur, bukti pengujian, dan batas kesiapan terbaru.
- [Upgrade ruang kerja TU 2 Oktober 2026](docs/UPGRADE_TU_2026-10-02.md) —
  login staf, hak operator/admin, rekap periode, dan batas kesiapan terbaru.
- [Panduan TU](docs/PANDUAN_TU.md) — operasi harian, role, pembatalan, backup,
  restore, dan troubleshooting.
- [Audit Produksi](docs/AUDIT_PRODUKSI.md) — keputusan kesiapan, risiko tersisa,
  dan scope template.
- [Checklist Rilis](docs/RELEASE_CHECKLIST.md) — langkah teknis dan persetujuan
  yang harus selesai sebelum serah terima.
- [Status Serah Terima 10 September 2026](docs/STATUS_SERAH_TERIMA_2026-09-10.md)
  — hasil audit terakhir dan tindakan wajib sebelum memakai data nyata.
