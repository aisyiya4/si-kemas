"""Tes fitur pencarian, filter tanggal, dan cetak rekap harian barang masuk."""
import datetime
import io
import zipfile

from django.contrib.auth import get_user_model

from core import utils
from core.tests import FlowBase
from inbound.models import Receipt, StockBox

User = get_user_model()


def xlsx_sheet(response):
    z = zipfile.ZipFile(io.BytesIO(response.content))
    assert z.testzip() is None
    return z.read("xl/worksheets/sheet1.xml").decode()


class InboundSearchAndDailyPrintTests(FlowBase):
    def test_search_and_date_filter_receipts(self):
        rec = self.create_receipt()
        today = utils.today().isoformat()

        # 1. Cari berdasarkan receipt_no
        r = self.gudang.get(f"/inbound/dokumen?q={rec.receipt_no}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, rec.receipt_no)

        # 2. Cari berdasarkan supplier
        r = self.gudang.get(f"/inbound/dokumen?q={rec.supplier.name}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, rec.receipt_no)

        # 3. Cari berdasarkan no. PO
        r = self.gudang.get(f"/inbound/dokumen?q={rec.po_number}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, rec.receipt_no)

        # 4. Filter tanggal hari ini
        r = self.gudang.get(f"/inbound/dokumen?from={today}&to={today}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, rec.receipt_no)

        # 5. Tanggal lampau tidak menemukan dokumen
        past = (utils.today() - datetime.timedelta(days=30)).isoformat()
        r = self.gudang.get(f"/inbound/dokumen?from={past}&to={past}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Tidak ada dokumen yang cocok")

    def test_action_buttons_tidy(self):
        rec = self.create_receipt()
        # Sebelum disetujui, baris rec tidak memunculkan tombol Cetak QC
        r = self.gudang.get(f"/inbound/dokumen?q={rec.receipt_no}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f"/inbound/dokumen/{rec.pk}")
        self.assertNotContains(r, "🖨️ Cetak QC")

        # Simpan ke rak (tersimpan), lalu periksa QC & approve
        self.store_all(rec)
        self.release(rec)
        rec.refresh_from_db()

        r = self.gudang.get(f"/inbound/dokumen?q={rec.receipt_no}")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "🖨️ Cetak QC")
        # Pastikan tombol Excel yang berdiri sendiri di kolom aksi sudah tidak ada (hanya ada di halaman cetak)
        self.assertNotContains(r, "title=\"Unduh Surat Checklist QC sebagai Excel\"")

    def test_waiting_info_indicators(self):
        rec = self.create_receipt()
        today = utils.today()

        # 1. Hari ini: normal
        rec.receipt_date = today
        rec.save()
        info = rec.waiting_info
        self.assertEqual(info["level"], "normal")
        self.assertIn("hari ini", info["label"])

        # 2. Dua hari lalu: warning (kuning)
        rec.receipt_date = today - datetime.timedelta(days=2)
        rec.save()
        info = rec.waiting_info
        self.assertEqual(info["level"], "warning")
        self.assertEqual(info["label"], "menunggu QC 2 hari")

        # 3. Tiga hari lalu: danger (merah)
        rec.receipt_date = today - datetime.timedelta(days=3)
        rec.save()
        info = rec.waiting_info
        self.assertEqual(info["level"], "danger")
        self.assertEqual(info["label"], "menunggu QC 3 hari")

        # Pastikan tag muncul di halaman HTML
        r = self.gudang.get(f"/inbound/dokumen?q={rec.receipt_no}")
        self.assertContains(r, "menunggu QC 3 hari")
        self.assertContains(r, "text-red-700")

    def test_stat_cards_and_filters(self):
        self.create_receipt()
        r = self.gudang.get("/inbound/dokumen")
        self.assertEqual(r.status_code, 200)

        # Kartu status utama ada di HTML (tanpa Menunggu approval)
        self.assertContains(r, "Antrean QC")
        self.assertNotContains(r, "Menunggu approval")
        self.assertContains(r, "Siap Scan Rak")
        self.assertContains(r, "Masuk Stok")

        # Kartu rejected dan masuk hari ini sudah dihilangkan dari baris statistik
        self.assertNotContains(r, "rc-s-rejected")
        self.assertNotContains(r, "rc-s-today")

        # Filter status rejected tetap berfungsi
        r_rej = self.gudang.get("/inbound/dokumen?status=rejected")
        self.assertEqual(r_rej.status_code, 200)

    def test_batch_display_and_ui_consistency(self):
        """Memastikan batch_display menampilkan 'N batch' jika multi batch, istilah Item/Box konsisten, dan kelas ui-* dipakai."""
        rec = self.create_receipt()
        # rec dibuat create_receipt() dengan 2 batch (B-1 dan B-2)
        self.assertEqual(rec.batch_display, "2 batch")

        # Single batch receipt
        u_gudang = User.objects.get(username="@gudang")
        r_single = Receipt.objects.create(
            receipt_no="RC-SINGLE-01",
            supplier=self.karton.suppliers.first(),
            material=self.karton,
            po_number="PO-SINGLE-01",
            delivery_note_no="SJ-SINGLE-01",
            batch_no="BAT-SINGLE-01",
            receipt_date=datetime.date.today(),
            total_qty=100,
            qty_per_box=100,
            boxes_needed=1,
            status="menunggu_qc",
            received_by=u_gudang,
        )
        today = datetime.date.today()
        StockBox.objects.create(receipt=r_single, material=self.karton, barcode="BOX-S-1", batch_no="BAT-SINGLE-01", qty=100, received_date=today)
        self.assertEqual(r_single.batch_display, "BAT-SINGLE-01")

        # Multi batch (3 batch)
        r_multi = Receipt.objects.create(
            receipt_no="RC-MULTI-01",
            supplier=self.karton.suppliers.first(),
            material=self.karton,
            po_number="PO-MULTI-01",
            delivery_note_no="SJ-MULTI-01",
            batch_no="MULTI-BATCH",
            receipt_date=today,
            total_qty=300,
            qty_per_box=100,
            boxes_needed=3,
            status="menunggu_qc",
            received_by=u_gudang,
        )
        StockBox.objects.create(receipt=r_multi, material=self.karton, barcode="BOX-M-1", batch_no="BAT-A", qty=100, received_date=today)
        StockBox.objects.create(receipt=r_multi, material=self.karton, barcode="BOX-M-2", batch_no="BAT-B", qty=100, received_date=today)
        StockBox.objects.create(receipt=r_multi, material=self.karton, barcode="BOX-M-3", batch_no="BAT-C", qty=100, received_date=today)
        self.assertEqual(r_multi.batch_display, "3 batch")

        # Tampilan dokumen receipts/index (kolom Batch tidak ditampilkan di tabel daftar kedatangan)
        r = self.gudang.get("/inbound/dokumen")
        self.assertEqual(r.status_code, 200)

        # Header istilah yang diselaraskan
        self.assertContains(r, "<th>Item</th>")
        self.assertNotContains(r, "<th>Batch</th>")
        self.assertContains(r, "Qty")

        # Menggunakan komponen standar ui-* dan tidak ada CSS lokal rc-*
        self.assertContains(r, "ui-table")
        self.assertContains(r, "ui-stats")
        self.assertContains(r, "ui-card")
        self.assertNotContains(r, "class=\"rc\"")
        self.assertNotContains(r, "rc-stats")
        self.assertNotContains(r, "rc-stat")

        # Tampilan detail receipts/show tetap menampilkan rincian batch muatan
        r_show = self.gudang.get(f"/inbound/dokumen/{r_multi.pk}")
        self.assertEqual(r_show.status_code, 200)
        self.assertContains(r_show, "Batch")
        self.assertContains(r_show, "BAT-A")
        self.assertContains(r_show, "BAT-B")
        self.assertContains(r_show, "BAT-C")

    def test_login_logout_history_moved_to_audit(self):
        """Memastikan Riwayat Login & Logout Pengguna dipindahkan dari pengguna ke sub-halaman audit."""
        # Di Pengguna & Hak Akses: sudah dihapus
        r_user = self.kepala.get("/pengaturan/pengguna")
        self.assertEqual(r_user.status_code, 200)
        self.assertNotContains(r_user, "Riwayat Login &amp; Logout Pengguna")

        # Di Audit & Integritas: tab sub-navigasi menghubungkan kedua halaman
        r_audit = self.kepala.get("/audit")
        self.assertEqual(r_audit.status_code, 200)
        self.assertContains(r_audit, "Integritas &amp; Audit Trail")
        self.assertContains(r_audit, "Riwayat Login &amp; Logout")

        # Halaman khusus Riwayat Login & Logout di audit
        r_login_logout = self.kepala.get("/audit/login-logout")
        self.assertEqual(r_login_logout.status_code, 200)
        self.assertContains(r_login_logout, "Daftar Aktivitas Login &amp; Sesi")
        self.assertContains(r_login_logout, "Total aktivitas sesi hari ini")
        self.assertContains(r_login_logout, "Jenis Aktivitas")
        self.assertContains(r_login_logout, "<th>Role</th>")
        self.assertContains(r_login_logout, "Semua Role")

        # Filter berdasarkan role
        r_filtered = self.kepala.get("/audit/login-logout?role=gudang")
        self.assertEqual(r_filtered.status_code, 200)
        self.assertContains(r_filtered, "value=\"gudang\" selected")

        # Pembatasan role: staf biasa tidak bisa akses
        self.assertEqual(self.gudang.get("/audit/login-logout").status_code, 403)

    def test_dashboard_cleanup_and_chart_uom_filter(self):
        """Memastikan expiring dihapus, banner #live-bar tidak ditampilkan tapi polling realtime tetap aktif, CSS duplikat dihapus, dan grafik In/Out mendukung filter UOM/Item."""
        r = self.gudang.get("/dashboard")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("expiring", r.context)

        # Banner #live-bar tidak ditampilkan di UI, namun script polling /dashboard/data tetap aktif di background
        self.assertNotContains(r, 'id="live-bar"')
        self.assertContains(r, "pollDashboard")
        self.assertContains(r, "/dashboard/data")
        self.assertNotContains(r, ".rc-card-item")
        self.assertNotContains(r, ".rc-stok")

        # Endpoint realtime berfungsi
        r_live = self.gudang.get("/dashboard/data")
        self.assertEqual(r_live.status_code, 200)
        self.assertTrue(r_live.json()["changed"])

        # Grafik In/Out memiliki filter spesifik per item
        self.assertContains(r, 'id="chart-filter"')
        self.assertContains(r, 'value="item:')
        self.assertNotContains(r, 'value="all"')
        self.assertNotContains(r, 'value="uom:')
        chart = r.context["chart"]
        self.assertIn("items", chart)
        self.assertIn("by_item", chart)

        # Grafik garis Ketepatan Pengiriman telah dihapus, namun tabel Skor Mitra Supplier tetap ditampilkan
        self.assertNotContains(r, 'id="otd-chart"')
        self.assertNotContains(r, 'id="otd-supplier-filter"')
        self.assertContains(r, "Skor Mitra Supplier")
        otd = r.context["otd"]
        self.assertIn("suppliers", otd)
        self.assertIn("by_supplier", otd)

    def test_doi_and_day_usage_analytics(self):
        """Memastikan fitur grafik DOI (Days of Inventory), stok, dan day usage berjalan akurat di backend dan dashboard."""
        from inventory.models import StockMovement
        from master.models import Material
        from core import realtime

        # 1. Dashboard memuat konteks doi dan komponen UI DOI
        r = self.gudang.get("/dashboard")
        self.assertEqual(r.status_code, 200)
        self.assertIn("doi", r.context)
        self.assertContains(r, 'id="doi-chart"')
        self.assertContains(r, 'id="doi-period-tabs"')
        self.assertContains(r, "Ketahanan Stok (DOI")

        # 2. Endpoint realtime /dashboard/data menyertakan data DOI
        r_live = self.gudang.get("/dashboard/data")
        self.assertEqual(r_live.status_code, 200)
        data = r_live.json()
        self.assertIn("doi", data)
        self.assertIn("kpi", data["doi"])
        self.assertIn("items", data["doi"])

        # 3. Pengujian kalkulasi DOI dengan pergerakan stok keluar (outbound)
        rec = self.create_receipt()
        self.store_all(rec)
        rec.refresh_from_db()
        mat = rec.material

        # Buat riwayat pemakaian (outbound) 60 unit dalam 30 hari terakhir
        StockMovement.objects.create(
            type="outbound",
            material=mat,
            qty=-60,
            reference="TEST-OUTBOUND",
            created_at=utils.now(),
        )

        doi_data = realtime.doi(utils.today())
        mat_item = next((it for it in doi_data["items"] if it["id"] == str(mat.id)), None)
        self.assertIsNotNone(mat_item)
        self.assertEqual(mat_item["periods"]["p30"]["total_usage"], 60)
        self.assertEqual(mat_item["periods"]["p30"]["day_usage"], 2.0)  # 60 / 30
        self.assertGreater(mat_item["periods"]["p30"]["doi"], 0)

        # 4. Saat ada item master baru / kustom di database, item demo lama (Isolasi, Kabelties, Karton, Plastik) disembunyikan dari grafik DOI
        new_mat = Material.objects.create(code="00K.KTKIN.TEST", name="Karton Box Baru", uom="Pcs")
        doi_with_new = realtime.doi(utils.today())
        doi_item_codes = [it["code"] for it in doi_with_new["items"]]
        self.assertIn("00K.KTKIN.TEST", doi_item_codes)
        for old_c in ("KRT-001", "PLS-001", "ISL-001", "KBT-001"):
            self.assertNotIn(old_c, doi_item_codes)
        new_mat.delete()

    def test_schedule_and_receipt_multi_supplier_dropdown(self):
        """Memastikan jika 1 item disuplai oleh lebih dari 1 supplier, data-suppliers dimuat dan dropdown mendukung multi-supplier."""
        from master.models import Material, Supplier

        mat = Material.objects.first()
        sup1 = Supplier.objects.first()
        sup2, _ = Supplier.objects.get_or_create(name="PT. Supplier Tambahan")
        sup1.materials.add(mat)
        sup2.materials.add(mat)

        r = self.gudang.get("/inbound/jadwal")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'id="sched_supplier_hint"')
        self.assertContains(r, f'data-suppliers="[{sup1.id},{sup2.id}]"')

        # Input jadwal baru dengan memilih supplier ke-2 dari item tersebut
        r_post = self.gudang.post("/inbound/jadwal", {
            "material_id": mat.id,
            "supplier_id": sup2.id,
            "po_number": "PO-MULTI-SUP-01",
            "planned_qty": 150,
            "expected_date": utils.today().isoformat(),
        })
        self.assertEqual(r_post.status_code, 302)
        from inbound.models import InboundSchedule
        sc = InboundSchedule.objects.get(po_number="PO-MULTI-SUP-01")
        self.assertEqual(sc.material_id, mat.id)
        self.assertEqual(sc.supplier_id, sup2.id)

        # Halaman penerimaan manual juga memuat data-suppliers
        r_rec = self.gudang.get("/inbound/dokumen/baru")
        self.assertEqual(r_rec.status_code, 200)
        self.assertContains(r_rec, f'data-suppliers="[{sup1.id},{sup2.id}]"')

    def test_supplier_score_follows_new_supplier_addition(self):
        """Memastikan penambahan supplier baru di master data langsung muncul di tabel Skor Mitra Supplier dashboard."""
        from master.models import Supplier

        # Tambah supplier baru via master endpoint
        r_post = self.kepala.post("/pengaturan/master/supplier", {
            "name": "PT. Mitra Logistik Baru",
            "phone": "0812345678",
            "address": "Surabaya",
        })
        self.assertEqual(r_post.status_code, 302)
        sup = Supplier.objects.get(name="PT. Mitra Logistik Baru")

        # Dashboard langsung memuat supplier baru di daftar performa supplier
        r_dash = self.gudang.get("/dashboard")
        self.assertEqual(r_dash.status_code, 200)
        self.assertContains(r_dash, "PT. Mitra Logistik Baru")
        self.assertContains(r_dash, "Belum Ada Jadwal")

        otd = r_dash.context["otd"]
        sup_perf_ids = [s["id"] for s in otd["suppliers_perf"]]
        self.assertIn(str(sup.id), sup_perf_ids)

    def test_po_partial_delivery_fulfillment_tracking(self):
        """Memastikan PO pengiriman bertahap (parsial) menghitung total diterima, sisa, progress %,
        dan otomatis beralih status: Dijadwalkan -> Parsial (In Progress) -> Selesai (Closed)."""
        from inbound.models import InboundSchedule, Receipt
        from master.models import Material, Supplier

        mat = Material.objects.first()
        sup = Supplier.objects.first()

        # 1. Buat jadwal PO 10.000 pcs
        user_gudang = User.objects.get(username="@gudang")
        sc = InboundSchedule.objects.create(
            supplier=sup,
            material=mat,
            po_number="PO-SPLIT-10K",
            planned_qty=10000,
            expected_date=utils.today(),
            created_by=user_gudang,
        )
        self.assertEqual(sc.status, "dijadwalkan")
        self.assertEqual(sc.total_received, 0)
        self.assertEqual(sc.remaining_qty, 10000)
        self.assertEqual(sc.progress_pct, 0)

        # 2. Kedatangan pertama: 1.000 pcs (Surat Jalan SJ-001)
        r1 = self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sc.pk,
            "receipt_date": utils.today().isoformat(),
            "material_id": mat.pk,
            "supplier_id": sup.pk,
            "po_number": sc.po_number,
            "delivery_note_no": "SJ-001",
            "vehicle_plate": "B 1001 ABC",
            "batches[0][batch_no]": "BATCH-1",
            "batches[0][total_qty]": "1000",
            "batches[0][qty_per_box]": "500",
        })
        self.assertEqual(r1.status_code, 302)

        sc.refresh_from_db()
        self.assertEqual(sc.status, "parsial")
        self.assertEqual(sc.status_label, "Sebagian Diterima")
        self.assertEqual(sc.total_received, 1000)
        self.assertEqual(sc.remaining_qty, 9000)
        self.assertEqual(sc.progress_pct, 10.0)

        # 3. Tampilan jadwal memuat indikator progress dan tombol aksi yang tepat
        r_list = self.gudang.get("/inbound/jadwal")
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, "PO-SPLIT-10K")
        self.assertContains(r_list, "Diterima:")
        self.assertContains(r_list, "1.000")
        self.assertContains(r_list, "Sisa PO: 9.000")
        self.assertContains(r_list, "Sebagian Diterima")

        # 4. Kedatangan kedua: 2.000 pcs (Surat Jalan SJ-002)
        r2 = self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sc.pk,
            "receipt_date": utils.today().isoformat(),
            "material_id": mat.pk,
            "supplier_id": sup.pk,
            "po_number": sc.po_number,
            "delivery_note_no": "SJ-002",
            "vehicle_plate": "B 1002 ABC",
            "batches[0][batch_no]": "BATCH-2",
            "batches[0][total_qty]": "2000",
            "batches[0][qty_per_box]": "500",
        })
        self.assertEqual(r2.status_code, 302)

        sc.refresh_from_db()
        self.assertEqual(sc.status, "parsial")
        self.assertEqual(sc.total_received, 3000)
        self.assertEqual(sc.remaining_qty, 7000)
        self.assertEqual(sc.progress_pct, 30.0)

        # 5. Kedatangan ketiga: 7.000 pcs (Surat Jalan SJ-003) -> Menggenapkan 10.000 pcs
        r3 = self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sc.pk,
            "receipt_date": utils.today().isoformat(),
            "material_id": mat.pk,
            "supplier_id": sup.pk,
            "po_number": sc.po_number,
            "delivery_note_no": "SJ-003",
            "vehicle_plate": "B 1003 ABC",
            "batches[0][batch_no]": "BATCH-3",
            "batches[0][total_qty]": "7000",
            "batches[0][qty_per_box]": "500",
        })
        self.assertEqual(r3.status_code, 302)

        sc.refresh_from_db()
        self.assertEqual(sc.status, "selesai")
        self.assertEqual(sc.status_label, "Selesai Diterima")
        self.assertEqual(sc.total_received, 10000)
        self.assertEqual(sc.remaining_qty, 0)
        self.assertEqual(sc.progress_pct, 100.0)

        # 6. Tampilan jadwal kini menampilkan status Selesai
        r_list_closed = self.gudang.get("/inbound/jadwal")
        self.assertEqual(r_list_closed.status_code, 200)
        self.assertContains(r_list_closed, "Selesai Diterima")
        self.assertContains(r_list_closed, "10.000")
        self.assertContains(r_list_closed, "Sisa PO: 0")

    def test_receipt_create_and_schedules_po_autofill_context_and_ui(self):
        """Uji form penerimaan barang & jadwal memuat metadata PO autofill dan box display item (bukan dropdown)."""
        from inbound.models import InboundSchedule
        from master.models import Material, Supplier

        mat = Material.objects.first()
        sup = Supplier.objects.first()
        user_gudang = User.objects.get(username="@gudang")

        sc = InboundSchedule.objects.create(
            supplier=sup,
            material=mat,
            po_number="PO-AUTO-999",
            planned_qty=5000,
            expected_date=utils.today(),
            created_by=user_gudang,
        )

        # GET /inbound/dokumen/baru tanpa parameter
        res_form = self.gudang.get("/inbound/dokumen/baru")
        self.assertEqual(res_form.status_code, 200)
        self.assertIn("schedules_by_po", res_form.context)
        self.assertNotContains(res_form, "Pilih PO / Jadwal kedatangan yang sedang berjalan:")
        self.assertContains(res_form, 'id="po_number"')
        self.assertContains(res_form, 'id="po_suggestions"')
        self.assertContains(res_form, 'id="material_display_box"')
        self.assertContains(res_form, 'id="supplier_display_box"')
        self.assertContains(res_form, 'id="schedules-by-po-data"')
        self.assertContains(res_form, "PO-AUTO-999")

        # GET /inbound/dokumen/baru?schedule=sc.id
        res_sched_form = self.gudang.get(f"/inbound/dokumen/baru?schedule={sc.pk}")
        self.assertEqual(res_sched_form.status_code, 200)
        self.assertContains(res_sched_form, mat.name)
        self.assertContains(res_sched_form, sup.name)
        self.assertContains(res_sched_form, "PO-AUTO-999")

        # GET /inbound/jadwal
        res_sched = self.gudang.get("/inbound/jadwal")
        self.assertEqual(res_sched.status_code, 200)
        self.assertIn("schedules_by_po", res_sched.context)
        self.assertContains(res_sched, 'id="sched_po_suggestions"')
        self.assertContains(res_sched, 'id="sched-pos-data"')

        # POST /inbound/dokumen/baru langsung auto-redirect ke halaman scan muatan (Opsi 1)
        res_post = self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sc.pk,
            "receipt_date": utils.today().isoformat(),
            "material_id": mat.pk,
            "supplier_id": sup.pk,
            "po_number": sc.po_number,
            "delivery_note_no": "SJ-AUTO-01",
            "vehicle_plate": "B 9999 XYZ",
            "batches[0][batch_no]": "BATCH-AUTO-1",
            "batches[0][total_qty]": "5000",
            "batches[0][qty_per_box]": "1000",
        })
        self.assertEqual(res_post.status_code, 302)
        created_receipt = sc.receipts.first()
        self.assertIsNotNone(created_receipt)
        self.assertEqual(res_post.url, f"/inbound/kotak/{created_receipt.pk}/scan")

        # Mengikuti redirect membuka layar Continuous Scan
        res_scan = self.gudang.get(res_post.url)
        self.assertEqual(res_scan.status_code, 200)
        self.assertContains(res_scan, 'id="box"')
        self.assertContains(res_scan, "data-scan-continuous")
        self.assertContains(res_scan, "Cetak Label Muatan")
        self.assertContains(res_scan, "Lihat Dokumen")

    def test_pallet_color_codes_and_generation_and_putaway(self):
        """Memastikan kode palet warna (PK, PB, PM, PA, PH) dapat digenerate, difilter, dan discan."""
        import json
        from master.models import Pallet

        # 1. Uji generator next_barcodes per warna
        self.assertEqual(Pallet.next_barcodes(2, prefix="PK"), ["PK-0001", "PK-0002"])
        self.assertEqual(Pallet.next_barcodes(2, prefix="PB"), ["PB-0001", "PB-0002"])
        self.assertEqual(Pallet.next_barcodes(2, prefix="PM"), ["PM-0001", "PM-0002"])
        self.assertEqual(Pallet.next_barcodes(2, prefix="PA"), ["PA-0001", "PA-0002"])
        self.assertEqual(Pallet.next_barcodes(2, prefix="PH"), ["PH-0001", "PH-0002"])

        # 2. Uji is_pallet_barcode
        self.assertTrue(Pallet.is_pallet_barcode("PK-0001"))
        self.assertTrue(Pallet.is_pallet_barcode("PB-0010"))
        self.assertTrue(Pallet.is_pallet_barcode("PM-0005"))
        self.assertTrue(Pallet.is_pallet_barcode("PA-0002"))
        self.assertTrue(Pallet.is_pallet_barcode("PH-0008"))
        self.assertFalse(Pallet.is_pallet_barcode("2026.00001-01"))

        # 3. Superadmin generate palet warna PK lewat web
        r_post_pk = self.kepala.post("/pengaturan/master/palet", {
            "action": "generate",
            "prefix": "PK",
            "count": "3",
        })
        self.assertEqual(r_post_pk.status_code, 302)
        self.assertTrue(Pallet.objects.filter(barcode="PK-0001").exists())
        self.assertTrue(Pallet.objects.filter(barcode="PK-0002").exists())
        self.assertTrue(Pallet.objects.filter(barcode="PK-0003").exists())

        # 4. Superadmin mendaftarkan palet manual spesifik
        r_post_man = self.kepala.post("/pengaturan/master/palet", {
            "action": "manual",
            "barcode": "PB-8888",
        })
        self.assertEqual(r_post_man.status_code, 302)
        self.assertTrue(Pallet.objects.filter(barcode="PB-8888").exists())

        # 5. Halaman daftar palet memuat chip warna & filter
        r_page = self.kepala.get("/pengaturan/master/palet")
        self.assertEqual(r_page.status_code, 200)
        self.assertContains(r_page, "Kuning PK")
        self.assertContains(r_page, "Biru PB")
        self.assertContains(r_page, "PK-0001")
        self.assertContains(r_page, "PB-8888")

        # 6. Filter per warna
        r_filter_pk = self.kepala.get("/pengaturan/master/palet?color=PK")
        self.assertEqual(r_filter_pk.status_code, 200)
        self.assertContains(r_filter_pk, "PK-0001")
        self.assertNotContains(r_filter_pk, "PB-8888")

        # 7. Scan palet warna PK-0001 langsung mengikat muatan di putaway
        from inbound.models import Receipt
        receipt = Receipt.objects.filter(material__use_pallet=True).first()
        if receipt:
            box = receipt.stock_boxes.filter(status="terbuat").first()
            if box:
                r_scan = self.gudang.post(
                    "/inbound/kotak/simpan",
                    json.dumps({"box_barcode": box.barcode, "pallet_barcode": "PK-0001"}),
                    content_type="application/json",
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                )
                self.assertEqual(r_scan.status_code, 200)
                box.refresh_from_db()
                self.assertEqual(box.pallet.barcode, "PK-0001")
                self.assertEqual(box.status, "tersimpan")

                # Palet yang berisi muatan aktif tidak boleh dihapus
                r_del_busy = self.kepala.post(f"/pengaturan/master/palet/{box.pallet.pk}/hapus")
                self.assertEqual(r_del_busy.status_code, 302)
                self.assertTrue(Pallet.objects.filter(barcode="PK-0001").exists())

        # 8. Hapus palet kosong permanen (misal PB-8888)
        p_empty = Pallet.objects.get(barcode="PB-8888")
        r_del_ok = self.kepala.post(f"/pengaturan/master/palet/{p_empty.pk}/hapus")
        self.assertEqual(r_del_ok.status_code, 302)
        self.assertFalse(Pallet.objects.filter(barcode="PB-8888").exists())

    def test_reset_data_command_clears_transactions_keeps_master(self):
        """Memastikan command reset_data --transactions membersihkan seluruh transaksi tanpa menghapus master data."""
        from django.core.management import call_command
        from inbound.models import Receipt, StockBox
        from inventory.models import StockMovement
        from master.models import Material, Pallet, Supplier

        mat_count = Material.objects.count()
        sup_count = Supplier.objects.count()
        pallet_count = Pallet.objects.count()

        # Jalankan command reset data transaksi
        call_command("reset_data", transactions=True, yes=True)

        # Transaksi & muatan menjadi 0
        self.assertEqual(Receipt.objects.count(), 0)
        self.assertEqual(StockBox.objects.count(), 0)
        self.assertEqual(StockMovement.objects.count(), 0)

        # Master data tetap utuh
        self.assertEqual(Material.objects.count(), mat_count)
        self.assertEqual(Supplier.objects.count(), sup_count)
        self.assertEqual(Pallet.objects.count(), pallet_count)

    def test_inbound_checklist_input_and_qc_inheritance(self):
        """Memastikan checklist pemeriksaan kedatangan berada di form input gudang dan diwarisi QC."""
        from inbound.models import InboundSchedule, Receipt

        # 1. Buka formulir input barang masuk (gudang)
        r_form = self.gudang.get("/inbound/dokumen/baru")
        self.assertEqual(r_form.status_code, 200)
        self.assertContains(r_form, "Checklist Pemeriksaan Barang Datang")
        self.assertContains(r_form, "Pengecekan Visual")
        self.assertContains(r_form, "Pengecekan Dokumen")
        self.assertContains(r_form, "CoA Sesuai")
        self.assertContains(r_form, "Logo Halal")
        self.assertContains(r_form, "Centang Semua Sesuai")

        # 2. Submit dokumen barang masuk dengan checklist
        sched = InboundSchedule.objects.first()
        exp = (datetime.date.today() + datetime.timedelta(days=100)).isoformat()
        r_post = self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sched.pk,
            "receipt_date": datetime.date.today().isoformat(),
            "material_id": sched.material_id,
            "supplier_id": sched.supplier_id,
            "po_number": sched.po_number,
            "delivery_note_no": "SJ-CHK-001",
            "vehicle_plate": "B 1234 CD",
            "delivery_note_total": "100",
            "batches[0][batch_no]": "BAT-CHK-1",
            "batches[0][total_qty]": "100",
            "batches[0][qty_per_box]": "100",
            "chk_visual_condition": "1",
            "chk_no_contamination": "1",
            "chk_box_logo": "1",
            "chk_qty_matches_sj": "1",
            "chk_type_matches_sj": "1",
            "chk_doc_delivery_note": "1",
            "chk_doc_coa": "1",
        })
        self.assertEqual(r_post.status_code, 302)

        # 3. Verifikasi data tersimpan di model Receipt
        rec = Receipt.objects.get(delivery_note_no="SJ-CHK-001")
        self.assertTrue(rec.chk_visual_condition)
        self.assertTrue(rec.chk_no_contamination)
        self.assertTrue(rec.chk_box_logo)
        self.assertTrue(rec.chk_qty_matches_sj)
        self.assertTrue(rec.chk_type_matches_sj)
        self.assertTrue(rec.chk_doc_delivery_note)
        self.assertTrue(rec.chk_doc_coa)

        # 4. Tampil di detail dokumen gudang (show)
        r_show = self.gudang.get(f"/inbound/dokumen/{rec.pk}")
        self.assertEqual(r_show.status_code, 200)
        self.assertContains(r_show, "Checklist Kedatangan (Gudang)")
        self.assertContains(r_show, "Kondisi fisik barang sesuai")

        # 5. QC form otomatis mewarisi checklist dari dokumen penerimaan
        r_qc = self.qc.get(f"/qc/{rec.pk}/periksa")
        self.assertEqual(r_qc.status_code, 200)
        for grp_title, grp_items in r_qc.context["groups"]:
            for item in grp_items:
                self.assertTrue(item["checked"], f"Checklist {item['key']} harusnya tercentang otomatis dari gudang")

    def test_strict_hari_h_supplier_score_and_overload_warning(self):
        """Memastikan kebijakan Strict Hari-H:
        1. Form kedatangan menampilkan peringatan overload jika barang datang lebih cepat dari jadwal.
        2. Kedatangan lebih cepat (early) atau terlambat (late) mengurangi skor ketepatan supplier."""
        import datetime
        from inbound.models import InboundSchedule
        from master.models import Material, Supplier
        from core.realtime import otd

        mat = Material.objects.first()
        # Buat supplier khusus untuk pengujian scoring
        sup = Supplier.objects.create(name="PT. Sumber Box Kemas", phone="08129999", address="Jakarta")
        user_gudang = User.objects.get(username="@gudang")
        today = utils.today()

        # 1. Jadwal A: Dijadwalkan lusa (H+2), namun datang hari ini (Lebih Cepat / Early)
        sc_early = InboundSchedule.objects.create(
            supplier=sup,
            material=mat,
            po_number="PO-EARLY-001",
            planned_qty=5000,
            expected_date=today + datetime.timedelta(days=2),
            created_by=user_gudang,
        )

        # Cek form kedatangan menampilkan peringatan overload
        r_form = self.gudang.get(f"/inbound/dokumen/baru?schedule={sc_early.pk}")
        self.assertEqual(r_form.status_code, 200)
        self.assertTrue(r_form.context["is_early_arrival"])
        self.assertContains(r_form, "Peringatan Risiko Overload Gudang!")
        self.assertContains(r_form, "Tiba Lebih Cepat Dari Jadwal")

        # Input kedatangan untuk jadwal A (kedatangan hari ini)
        r_post = self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sc_early.pk,
            "receipt_date": today.isoformat(),
            "material_id": mat.pk,
            "supplier_id": sup.pk,
            "po_number": sc_early.po_number,
            "delivery_note_no": "SJ-EARLY-01",
            "vehicle_plate": "B 9999 EARLY",
            "batches[0][batch_no]": "BATCH-E1",
            "batches[0][total_qty]": "5000",
            "batches[0][qty_per_box]": "500",
        })
        self.assertEqual(r_post.status_code, 302)

        # Evaluasi OTD untuk supplier:
        # Karena datang H-2 (lebih cepat), skor ketepatan HARUS 0% (tidak dihitung ontime)
        months = [today.replace(day=1)]
        res_otd = otd(months)
        perf = next((s for s in res_otd["suppliers_perf"] if s["id"] == str(sup.id)), None)
        self.assertIsNotNone(perf)
        self.assertEqual(perf["total"], 1)
        self.assertEqual(perf["ontime"], 0)
        self.assertEqual(perf["early"], 1)
        self.assertEqual(perf["pct"], 0.0)

        # 2. Jadwal B: Datang persis pada Hari-H (Tepat Waktu)
        sc_ontime = InboundSchedule.objects.create(
            supplier=sup,
            material=mat,
            po_number="PO-ONTIME-002",
            planned_qty=2000,
            expected_date=today,
            created_by=user_gudang,
        )
        r_post2 = self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sc_ontime.pk,
            "receipt_date": today.isoformat(),
            "material_id": mat.pk,
            "supplier_id": sup.pk,
            "po_number": sc_ontime.po_number,
            "delivery_note_no": "SJ-ONTIME-02",
            "vehicle_plate": "B 8888 ONTIME",
            "batches[0][batch_no]": "BATCH-O1",
            "batches[0][total_qty]": "2000",
            "batches[0][qty_per_box]": "500",
        })
        self.assertEqual(r_post2.status_code, 302)

        # Evaluasi ulang OTD: Total 2 jadwal, 1 tepat di Hari-H, 1 terlalu cepat
        # Skor ketepatan menjadi 50.0%
        res_otd2 = otd(months)
        perf2 = next((s for s in res_otd2["suppliers_perf"] if s["id"] == str(sup.id)), None)
        self.assertIsNotNone(perf2)
        self.assertEqual(perf2["total"], 2)
        self.assertEqual(perf2["ontime"], 1)
        self.assertEqual(perf2["early"], 1)
        self.assertEqual(perf2["pct"], 50.0)






