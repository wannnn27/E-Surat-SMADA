# Struktur template surat

- `backend/templates_surat/active/`: template yang boleh dirender aplikasi.
- `backend/templates_surat/legacy/`: dokumen referensi yang belum dimigrasikan.
- `backend/templates_surat/master/kop_smada.docx`: master immutable untuk
  builder template aktif.

Keberadaan DOCX di `legacy/` tidak mengaktifkannya di aplikasi. Jalankan
`python backend/scripts/build_docx_templates.py` untuk membangun ulang seluruh
isi `active/`, lalu ulangi test dan pemeriksaan visual.

Template dispensasi memakai daftar `students` dan mendukung 1–3 siswa.
Template tambahan yang diunggah melalui `/admin` disimpan di database privat,
bukan di folder template bawaan.
