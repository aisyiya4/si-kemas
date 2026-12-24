# SI-KEMAS — Sistem Informasi Gudang Bahan Kemas

[![SI-KEMAS CI](https://github.com/aisyiya4/si-kemas/actions/workflows/ci.yml/badge.svg)](https://github.com/aisyiya4/si-kemas/actions/workflows/ci.yml)

**SI-KEMAS** adalah sistem manajemen gudang bahan kemas berbasis **Django 5.2 + MySQL** (mendukung SQLite untuk pengujian cepat / CI) dengan pelacakan **barcode per muatan & palet permanen berkode warna**, **serah terima bertanda tangan digital (hitung buta)**, **audit trail berantai HMAC**, **sinkronisasi Google Sheets**, dan **matriks hak akses per fitur**.

---

## Fitur Utama

1. **Jadwal & Kedatangan Barang (`inbound/`)**
   - Jadwal kedatangan PO (mendukung pengiriman parsial/bertahap dan integrasi data PO Oracle/Connect).
   - Pembuatan dokumen penerimaan barang masuk dengan checklist SOP kedatangan, lampiran foto/PDF Surat Jalan & CoA, serta peringatan kedatangan lebih cepat dari jadwal (*overload risk*).
   - Pemecahan otomatis per batch & muatan dengan **barcode Code 128** (`YYMMDD...`) serta opsi penggabungan sisa batch.
2. **Palet Permanen & Lokasi Rak (`master/`, `inbound/`)**
   - Palet permanen berkode warna (`PK` Kuning, `PB` Biru, `PM` Merah, `PA` Abu-abu, `PH` Hijau) yang dapat dipakai ulang.
   - Aturan kapasitas dinamis per jenis kemasan (misal plastik bal hingga 40 bal/palet dalam 1 batch & material, karton 1 muatan 1 palet) serta barang non-palet/non-batch.
   - Penyimpanan ke lokasi rak (*Putaway*) dan pengecekan isi palet/muatan secara real-time (**Cek Palet**).
3. **Quality Control & Serah Terima Sampel (`qc/`)**
   - Terintegrasi di bawah menu **Quality Control** (`/qc`): QC menentukan jumlah sampel per batch → Gudang menyerahkan fisik sampel dengan **tanda tangan digital + konfirmasi password** → QC memeriksa & melakukan approval.
   - Mendukung **pengembalian sisa sampel** ke gudang, **retur barang reject** ke supplier, serta **tukar guling** penggantian batch.
4. **Permintaan Produksi & Serah Terima Keluar (`outbound/`)**
   - Tim Produksi mengajukan permintaan bahan kemas → notifikasi real-time ke Tim Gudang.
   - Alokasi stok otomatis berbasis **FIFO / FEFO**, *double check* scan muatan, dan berita acara serah terima bersegel HMAC.
   - **Hitung buta** saat serah terima di produksi; selisih pengiriman langsung memicu notifikasi ke Gudang dan Supervisor/Superadmin.
5. **Stok, Opname & Rekap Google Sheets (`inventory/`, `core/gsheets.py`)**
   - Posisi stok real-time, riwayat mutasi *append-only*, *Stock Opname* & *Cycle Count*, serta tab **Spreadsheet (Mode Lihat)** dengan filter langsung di halaman Stok.
   - Sinkronisasi otomatis/manual ke **Google Sheets** (*Outstanding*, *Barang Masuk*, *Barang Keluar*).
6. **Hak Akses, Audit & Anti-Manipulasi (`accounts/`, `core/`)**
   - Pengaturan hak akses granular per role & per fitur ([core/permissions.py](core/permissions.py)).
   - **Append-only** pada buku besar stok (`StockMovement`) dan log aktivitas (`ActivityLog`) dengan rantai hash **HMAC-SHA256** (`verify_audit_chain`) + segel dokumen berita acara.
   - Halaman **Audit & Integritas** (`/audit`) terpisah dari **Riwayat Login & Logout** (`/audit/login-logout`).
   - Penguncian akun sementara setelah beberapa kali gagal login.

---

## Menjalankan Secara Lokal

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate

pip install -r requirements.txt
```

Buat database MySQL lalu salin `.env.example` menjadi `.env`:

```bash
mysql -u root -p -e "CREATE DATABASE wms_bahan_kemas CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
cp .env.example .env
```

Jalankan migrasi, isi data demo (opsional), dan jalankan server:

```bash
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

> **Mode Uji Cepat (SQLite):** set `DB_ENGINE=sqlite` di `.env` atau environment variable tanpa perlu menjalankan server MySQL.  
> **Windows tanpa compiler C:** pasang `PyMySQL` lalu set `DB_DRIVER=pymysql` di `.env`.

---

## Role & Akun Demo

Password bawaan seluruh akun hasil `seed_demo`: **`password`**

| Role | Label | Akun Demo |
|---|---|---|
| `kepala` | Superadmin | `@superadmin` |
| `spv` | Supervisor (SPV) | *(dapat dibuat dari Pengguna & Hak Akses)* |
| `gudang` | Tim Gudang | `@gudang`, `@gudang2`, `@gudang3` |
| `produksi` | Tim Produksi | `@produksi`, `@produksi2`, `@produksi3` |
| `qc` | Petugas QC | `@qc` |

---

## Struktur Modul

| Folder | Tanggung Jawab |
|---|---|
| `core/` | Dashboard, audit & integritas (`integrity.py`, `audit_views.py`), hak akses fitur (`permissions.py`), notifikasi & inbox, utilitas stok (`stock.py`), sinkronisasi Google Sheets (`gsheets.py`), dan test suite |
| `accounts/` | Autentikasi, penguncian login gagal, manajemen pengguna & tanda tangan digital |
| `master/` | Master Supplier, Kategori, Material/Item, Palet Permanen, dan Lokasi Rak |
| `inbound/` | Jadwal PO, penerimaan barang masuk, barcode muatan, koreksi qty berjejak, dan putaway |
| `qc/` | Antrean QC, serah terima & pengembalian sampel (`sample.py`), inspeksi, cetak BA, dan retur/tukar guling |
| `outbound/` | Permintaan produksi, alokasi FIFO/FEFO, picking/scan, dan berita acara serah terima (`handover.py`) |
| `inventory/` | Posisi stok, riwayat mutasi *append-only*, cek palet, opname/cycle count, dan tampilan Spreadsheet |
| `templates/` & `static/` | Antarmuka Tailwind CSS, Chart.js, JsBarcode, html5-qrcode, dan komponen UI kustom |

---

## Pengujian & CI

Proyek ini dilengkapi **GitHub Actions CI** ([.github/workflows/ci.yml](.github/workflows/ci.yml)) yang otomatis menjalankan `check`, `makemigrations --check --dry-run`, dan seluruh test suite pada setiap push/PR ke `main`.

Untuk menjalankan seluruh pengujian secara lokal (PowerShell):

```powershell
$env:DB_ENGINE="sqlite"
$env:DJANGO_SECRET_KEY="ci-test-secret-key"
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

Verifikasi integritas rantai audit & buku besar stok:

```bash
python manage.py verify_audit
```

---

## Catatan Produksi

- Set `DJANGO_DEBUG=False`, isi `DJANGO_SECRET_KEY` (acak & panjang), `WMS_INTEGRITY_KEY`, dan `DJANGO_ALLOWED_HOSTS`.
- **Jangan mengubah `WMS_INTEGRITY_KEY`** setelah data produksi tercatat karena digunakan untuk verifikasi segel HMAC berita acara dan rantai audit.
- Jalankan `python manage.py collectstatic` dan sajikan aplikasi di belakang HTTPS (kamera pemindai barcode membutuhkan HTTPS atau `localhost`).
- Jika berada di belakang *reverse proxy* tepercaya, set `WMS_TRUST_PROXY=True`.
