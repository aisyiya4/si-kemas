# WMS Bahan Kemas — Django + MySQL

Sistem gudang bahan kemas (Django 5.2 + MySQL) dengan **login per shift**, **jam realtime**, **barcode per kotak**,
**serah terima bertanda tangan dengan hitung buta**, **inbox/notifikasi**, dan **perlindungan anti-manipulasi**.

## Menjalankan

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

mysql -u root -p -e "CREATE DATABASE wms_bahan_kemas CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
cp .env.example .env        # isi DB_USERNAME / DB_PASSWORD / DJANGO_SECRET_KEY / WMS_INTEGRITY_KEY

python manage.py migrate
python manage.py seed_demo  # pengguna per shift, master data, kotak berbarcode, 2 penerimaan contoh
python manage.py runserver
```

Password semua akun contoh: `password`.

| Akun | Peran | Shift |
|---|---|---|
| `@gudang`, `@gudang2`, `@gudang3` | Tim Gudang | 1 (07–15), 2 (15–23), 3 (23–07) |
| `@produksi`, `@produksi2`, `@produksi3` | Tim Produksi | 1, 2, 3 |
| `@qc`, `@superadmin` | QC, Superadmin | tidak terikat shift |

Akun **@superadmin** (Superadmin) berperan admin penuh. Pada halaman login pilih tab yang sesuai (Gudang / Produksi / QC-Kepala). Jam shift diatur di `WMS_SHIFTS` (`config/settings.py`).

> **Upgrade dari versi sebelumnya (palet):** `python manage.py migrate` mengubah palet menjadi kotak (nama tabel, kolom, dan barcode
> dipertahankan datanya) dan menempatkan semua akun gudang/produksi lama di **Shift 1**. Atur ulang shift di *Pengguna & Hak Akses*.

## Alur utama

1. **Barang masuk** — pilih **nama barang** → **kode item muncul otomatis**. Dokumen dipecah otomatis menjadi **kotak** (isi per kotak diatur per batch), tiap kotak punya barcode Code 128.
   Barang tertentu (mis. **Isolasi & Kabelties**) ditandai *tanpa nomor batch* dan *tanpa palet*: form tidak meminta nomor batch, dan saat simpan kotak tidak perlu memindai palet (cukup scan barcode per kotak; scan ganda tetap ditolak). Baris di bawah ini tetap berlaku untuk barang berbatch:
   Dokumen masuk dipecah otomatis menjadi **kotak**, tiap kotak punya barcode Code 128
   (`K<no.dokumen>-<urut>`). **Cetak label kotak** dari daftar *Simpan Kotak*.
2. **Simpan Kotak** — scan label tiap kotak: status menjadi *Tersimpan* dan stok masuk tercatat di buku besar.
3. **Serah terima sampel → QC → Approval Supervisor** — satu rangkaian di menu *Quality Control*:
   gudang menyerahkan sampel per batch dengan **tanda tangan + password**, QC **menghitung ulang tanpa melihat jumlah kirim**
   (hitung buta) lalu menandatangani penerimaan, baru kemudian mengisi form QC (sampling per batch, foto bukti,
   ceklis termasuk logo di kotak). Jumlah sampel berbeda → status *selisih*, gudang & Supervisor diberi tahu seketika.
4. **Permintaan produksi** — Tim Produksi membuat permintaan; **seluruh Tim Gudang langsung mendapat notifikasi** (lonceng + toast + inbox).
5. **Gudang** memproses → alokasi FIFO/FEFO → **double check** (scan kotak).
6. **Serah terima keluar** — gudang memindai semua kotak, lalu **tanda tangan + konfirmasi password**. Stok berkurang, pengiriman **disegel**.
7. **Hitung & terima (Produksi)** — produksi memindai kotak yang benar-benar diterima **tanpa melihat jumlah yang dikirim** (hitung buta),
   lalu melihat ringkasan, mengisi catatan bila beda, **tanda tangan + password**.
8. **Selisih** — kotak yang tidak terpindai menjadi *Selisih*; **Gudang dan Supervisor diberi tahu seketika** (notifikasi bahaya).
   Gudang menyelesaikan dengan *scan ulang* kotak yang ditemukan; menyatakan **hilang** (hapus stok) hanya boleh Supervisor.
   Berita acara (`/serah-terima/<id>`) berisi kedua tanda tangan, shift, IP, waktu, dan segel; bisa dicetak.

## Palet permanen

Palet fisik punya **barcode permanen** (`PLT-0001`, ...): label dicetak sekali, ditempel selamanya, lalu dipakai ulang.

- **Buat & cetak** — *Master Data → Palet* (Supervisor): isi jumlah, sistem membuat kode berurutan dan membuka halaman cetak label (Code 128).
  Kode tidak pernah dipakai ulang. Palet rusak **dinonaktifkan** (bukan dihapus) agar riwayat tetap utuh; palet yang masih berisi tidak bisa dinonaktifkan.
- **Simpan kotak** — di halaman scan, scan **palet tujuan sekali**, lalu scan kotak satu per satu; kotak tersimpan di palet itu dan tercatat di buku besar & log.
  Aturan: palet harus aktif dan **satu palet hanya untuk satu jenis barang** (batch boleh berbeda).
- **Kosong otomatis** — isi palet dihitung dari kotak berstatus tersimpan/dialokasikan. Begitu semua kotaknya habis dikirim, palet kosong dan siap dipakai lagi tanpa langkah manual.
- **Cek Palet** (menggantikan *Cek Kotak*) — scan **palet** untuk melihat kotak di atasnya, total isi, alokasi aktif, dan riwayat mutasi; scan **kotak** untuk detail kotak (status, QC, alokasi, serah terima, mutasi) beserta palet tempatnya. Penerimaan dan layar picking/serah terima ikut menampilkan palet lokasi kotak.
- **Wajib atau opsional** — default palet opsional (alur lama tetap jalan). Set `WMS_REQUIRE_PALLET=True` di `.env` agar scan simpan kotak wajib menyertakan palet. **Barang yang ditandai tanpa palet (Isolasi/Kabelties) tetap tidak meminta palet** meski setelan ini aktif.

Upgrade: `python manage.py migrate` (master `0004`, inbound `0004`). Kotak lama tetap tanpa palet sampai dipindai ulang; data contoh (`seed_demo`) menyertakan 6 palet.

## Serah terima sampel menyatu dengan Quality Control

Serah terima sampel bukan modul terpisah: ia dilayani di bawah prefiks `/qc` dan tampil di dalam
halaman **Quality Control** (`/qc`), bersama antrean pemeriksaan. **Hanya QC yang menentukan kuantiti sampling**;
gudang hanya menyiapkan & menyerahkan fisik sesuai jumlah yang diminta QC.

| Langkah | Pelaku | Halaman |
|---|---|---|
| **Tentukan jumlah** sampel per batch + TTD & password | QC | *Quality Control* → **Tentukan & minta sampel** (`/qc/sampel/baru/<penerimaan>`) |
| Serahkan sampel sesuai jumlah yang diminta + TTD & password | Gudang | *Quality Control* → **Serahkan sampel** (`/qc/sampel/<id>/terima`) |
| Periksa & isi ceklis QC | QC | **Periksa QC** (`/qc/<penerimaan>/periksa`) |
| Berita acara bersegel (cetak / Excel) | Gudang, QC, Kepala | `/qc/sampel/<id>` dan `/qc/sampel/<id>/cetak` |
| Semua berita acara + ekspor | Gudang, QC, Kepala | *Serah Terima Sampel* (`/qc/sampel`) |

- Satu penerimaan hanya boleh punya **satu** permintaan sampel yang masih menunggu diserahkan.
- Pemisahan tugas: penentu jumlah (QC) **bukan** penyerah (Gudang). Berita acara lengkap baru bisa diunduh
  setelah gudang menyerahkan & menandatangani, dan dokumen dikunci **dua segel HMAC** (`sender_seal` = QC, `final_seal` = Gudang).
- Kartu *Serah Terima Sampel* juga tampil di halaman dokumen penerimaan, di bawah kartu Quality Control.
- Sampel **tidak mengubah stok**; ia adalah bukti perpindahan tangan sampel sebelum pemeriksaan.

## Jenis barang: batch & palet (per master data)

Di **Master Data → Material**, tiap barang punya dua tanda:

- **Pakai nomor batch** — matikan untuk barang tanpa batch (Isolasi, Kabelties). Saat input penerimaan, kolom nomor batch & kedaluwarsa disembunyikan dan tidak diwajibkan; dokumen cukup satu rincian kuantiti.
- **Disimpan di atas palet** — matikan agar barang tersebut tidak perlu dipindai ke palet saat Simpan Muatan (langsung scan barcode kotak satu per satu). Barcode per kotak & peringatan **scan ganda** tetap berlaku untuk semua barang.

`seed_demo` menandai Isolasi (`ISL-001`) dan Kabelties (`KBT-001`) sebagai tanpa batch & tanpa palet.

## Koreksi kuantiti oleh Superadmin

Bila **gudang salah input** jumlah, **Superadmin** (peran `kepala`) dapat mengoreksi kuantiti sebuah kotak dari halaman **Dokumen Barang Masuk → (buka dokumen)**: tombol *Koreksi qty* di tiap baris kotak (hanya status *terbuat* atau *tersimpan*, dan belum dialokasikan). Setiap koreksi:

- **wajib menyertakan alasan** dan tercatat di **jejak audit** (modul *Koreksi Qty*);
- untuk kotak yang sudah tersimpan, selisihnya dicatat sebagai mutasi **Penyesuaian** di buku besar sehingga `qty kotak = jumlah mutasi` tetap terjaga (tidak memicu peringatan di Audit & Integritas);
- total pada dokumen penerimaan ikut disesuaikan.

## Login shift & jam realtime

- Tim Gudang/Produksi hanya bisa masuk pada **shift yang ditugaskan** (boleh masuk dini 10 menit; `WMS_SHIFT_EARLY_MIN`).
- Sesi **otomatis berakhir saat shift selesai** (cookie ikut kedaluwarsa, dan middleware mengecek di tiap request).
  Peringatan 10 menit & 1 menit sebelum selesai, lalu layar "shift berakhir" dan kembali ke login.
- Jam di header dan login memakai **jam server** (bukan jam perangkat), lengkap dengan sisa waktu dan bilah progres shift.
- Supervisor memindah shift seseorang → sesinya langsung diakhiri.

## Anti-manipulasi

| Ancaman | Perlindungan |
|---|---|
| Produksi menyesuaikan hitungan dengan jumlah kirim | **Hitung buta**: jumlah kirim tak ditampilkan sebelum selesai menghitung |
| Satu orang mengubah hasil sendirian | Pemisahan tugas: pengirim ≠ penerima; hilang hanya oleh Supervisor; stok hanya berubah lewat transaksi |
| Menandatangani atas nama orang lain / sesi tertinggal | Tanda tangan wajib **konfirmasi password**; kanvas kosong ditolak; tercatat shift, IP, waktu |
| Mengubah angka/tanda tangan di database | **Segel HMAC-SHA256** (kunci `WMS_INTEGRITY_KEY`) atas daftar kotak, jumlah, nama, shift, waktu, dan hash tanda tangan |
| Menghapus/mengubah log | **Log aktivitas berantai HMAC** + nomor urut; ubah/hapus/sisip satu baris memutus rantai. Model log & mutasi stok **append-only** |
| Mengubah qty kotak lewat jalur belakang | Rekonsiliasi: `qty kotak = jumlah mutasi buku besar` |
| Tebak sandi | Akun terkunci 5 menit setelah 5 kali salah; pesan galat seragam |
| Memalsukan IP / jam | IP dari `REMOTE_ADDR` (header proxy hanya bila `WMS_TRUST_PROXY=True`); waktu memakai jam server |
| Konfigurasi lemah di produksi | Dengan `DJANGO_DEBUG=False`, `SECRET_KEY` bawaan ditolak; cookie aman & header keamanan aktif |

Periksa kapan saja: halaman **Audit & Integritas** (Supervisor) atau

```bash
python manage.py verify_audit      # keluar dengan kode 1 bila ada indikasi manipulasi (cocok untuk cron)
```

Pencegahan di aplikasi tidak bisa menghentikan orang yang memegang akses penuh ke database; karena itu ada lapisan **pendeteksi**
(HMAC dengan kunci yang tidak ada di database). **Simpan `WMS_INTEGRITY_KEY` di luar database dan jangan diganti setelah ada data**,
dan batasi akses langsung ke MySQL.

## Inbox & notifikasi

Lonceng di header (angka belum dibaca, toast saat pesan baru, polling ±10 detik, bunyi opsional) dan halaman **Inbox** dengan filter.
Pemicu: permintaan baru (→ gudang), diproses/dibatalkan (→ produksi), barang dikirim (→ produksi), selisih (→ gudang + kepala),
selisih diselesaikan, serah terima cocok.

## Struktur kode

| Folder | Isi |
|---|---|
| `core/` | `shifts.py` (jadwal shift), `integrity.py` (HMAC, rantai audit, buku besar), `notify.py`, `inbox.py`, `stock.py` (stok & FIFO/FEFO), `middleware.py`, dashboard, audit |
| `accounts/` | login shift + penguncian, pengguna |
| `master/` | supplier, kategori, material, **palet permanen** |
| `inbound/` | jadwal, dokumen masuk (kotak), simpan kotak, label |
| `qc/` | QC, approval, retur, dan `sample.py` (serah terima sampel Gudang → QC: TTD, hitung buta, segel) |
| `outbound/` | permintaan, alokasi, `handover.py` (serah terima, TTD, selisih) |
| `inventory/` | cycle count, opname, riwayat, cek kotak |
| `static/css/ui.css`, `static/js/app.js`, `static/js/signature.js` | animasi & komponen UI, jam/inbox, kotak tanda tangan |

## Tes

```bash
python manage.py test core      # login shift, alur lengkap, serah terima barang & sampel, selisih, notifikasi,
                                # ekspor laporan, dokumen checklist QC, anti-manipulasi
```

## Produksi

`DJANGO_DEBUG=False`, isi `DJANGO_SECRET_KEY` (acak panjang), `WMS_INTEGRITY_KEY`, dan `DJANGO_ALLOWED_HOSTS`;
`python manage.py collectstatic`; jalankan dengan gunicorn di belakang HTTPS (kamera scanner butuh HTTPS atau `localhost`);
sajikan `media/` lewat web server. Bila di belakang reverse proxy tepercaya, set `WMS_TRUST_PROXY=True`.
Tailwind, Chart.js, JsBarcode, dan html5-qrcode dimuat dari CDN (butuh internet di sisi browser).

> Windows tanpa compiler: `pip install PyMySQL` lalu `DB_DRIVER=pymysql`. `DB_ENGINE=sqlite` hanya untuk uji cepat.
