# Struktur data operasional

Untuk pilot atau produksi, letakkan data di luar checkout Git dan atur
`ESURAT_DATA_ROOT`, misalnya `D:\E-Surat-Private`:

```text
D:\E-Surat-Private\
|-- source\       # workbook Excel resmi untuk import
|-- master\       # guru.json, murid.json, kode_arsip.json
|-- runtime\      # surat_smada.db (riwayat dan counter nomor)
`-- config\       # users.json dan konfigurasi privat lain
```

`ESURAT_DATA_DIR`, `ESURAT_DB_PATH`, dan `ESURAT_SOURCE_DIR` dapat dipakai
sebagai override granular. Data dan backup mengandung informasi pribadi;
batasi ACL ke akun service/admin, enkripsi media/backup, dan kirim melalui
kanal privat.

Folder `backend/data/` adalah lokasi default lokal dan seluruh isinya
diabaikan Git. Pemeriksaan CI menolak data operasional yang ditambahkan ke Git.
Aturan ini tidak membersihkan data yang pernah masuk ke Git history atau remote;
respons insiden tetap menjadi tanggung jawab pemilik repository.
