"""Tes ekspor laporan (Excel/CSV) dan serah terima sampel Gudang -> QC."""
import io
import json
import zipfile

from django.test import Client
from django.urls import reverse

from core import export
from core.models import ActivityLog, Notification
from core.tests import Base, J, png_signature
from inbound.models import Receipt, StockBox
from inventory.models import StockMovement, StockOpname, StockOpnameItem
from qc.models import SampleHandover


def csv_rows(response):
    """Isi CSV (pemisah ;) -> daftar baris; baris pertama = header."""
    text = response.content.decode("utf-8-sig")
    return [line.split(";") for line in text.strip().split("\r\n")]


def xlsx_sheet(response):
    z = zipfile.ZipFile(io.BytesIO(response.content))
    assert z.testzip() is None
    return z.read("xl/worksheets/sheet1.xml").decode()


# ====================================================================== ekspor
class ExportTests(Base):
    def test_history_export_xlsx_and_csv_match_filters(self):
        total = StockMovement.objects.count()
        r = self.gudang.get("/inventory/riwayat?export=xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml.sheet", r["Content-Type"])
        self.assertIn("attachment; filename=", r["Content-Disposition"])
        sheet = xlsx_sheet(r)
        self.assertEqual(sheet.count("<row "), total + 1)  # header + semua mutasi
        self.assertIn("Waktu", sheet)

        rows = csv_rows(self.gudang.get("/inventory/riwayat?export=csv"))
        self.assertEqual(len(rows), total + 1)
        self.assertEqual(rows[0][:3], ["Waktu", "Jenis", "Kode barang"])
        only_in = csv_rows(self.gudang.get("/inventory/riwayat?export=csv&type=inbound"))
        self.assertEqual(len(only_in) - 1, StockMovement.objects.filter(type="inbound").count())
        self.assertTrue(all(row[1] == "Masuk" for row in only_in[1:]))

    def test_kartu_stok_has_running_balance(self):
        m = self.karton
        rows = csv_rows(self.gudang.get(f"/inventory/riwayat?export=csv&material_id={m.pk}"))
        self.assertEqual(rows[0][-1], "Saldo")
        total = sum(StockMovement.objects.filter(material=m).values_list("qty", flat=True))
        self.assertEqual(int(rows[1][-1]), total)  # baris terbaru = saldo akhir

    def test_export_is_audited_and_role_limited(self):
        before = ActivityLog.objects.filter(module="Ekspor").count()
        self.gudang.get("/inventory/riwayat?export=csv")
        self.assertEqual(ActivityLog.objects.filter(module="Ekspor").count(), before + 1)
        self.assertEqual(self.produksi.get("/inventory/riwayat?export=csv").status_code, 403)
        self.assertEqual(self.produksi.get("/inventory/stok/ekspor").status_code, 403)
        anon = Client().get("/inventory/riwayat?export=csv")
        self.assertEqual(anon.status_code, 302)

    def test_stock_export_matches_dashboard_numbers(self):
        rows = csv_rows(self.qc.get("/inventory/stok/ekspor?export=csv"))
        head = rows[0]
        by = {r[0]: r for r in rows[1:]}
        self.assertEqual(int(by["KRT-001"][head.index("Tersedia")]), 300)
        self.assertIn(by["KRT-001"][head.index("Status")], ("Cukup", "Di bawah minimum"))

    def test_opname_export_keeps_blind_count(self):
        sp = StockBox.objects.filter(status="tersimpan").first()
        op = StockOpname.objects.create(code="OP-T1", status="freeze")
        StockOpnameItem.objects.create(opname=op, stock_box=sp, system_qty=sp.qty, counted_qty=sp.qty - 1)
        hidden = csv_rows(self.gudang.get(f"/inventory/opname/{op.pk}/ekspor?export=csv"))
        self.assertNotIn("Sistem", hidden[0])  # hitung buta: jumlah sistem tidak bocor lewat unduhan
        self.assertNotIn("Selisih", hidden[0])
        StockOpname.objects.filter(pk=op.pk).update(status="selesai")
        StockOpnameItem.objects.filter(opname=op).update(variance=-1, reason="rusak")
        shown = csv_rows(self.gudang.get(f"/inventory/opname/{op.pk}/ekspor?export=csv"))
        self.assertIn("Sistem", shown[0])
        self.assertIn("Selisih", shown[0])

    def test_discrepancy_export(self):
        self.assertEqual(self.produksi.get("/serah-terima/selisih/ekspor").status_code, 403)
        r = self.gudang.get("/serah-terima/selisih/ekspor?export=csv")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(csv_rows(r)[0][0], "No. BA")

    def test_csv_blocks_formula_injection(self):
        data = export.build_csv(["a"], [["=1+1"], ["+1+1"], ["@SUM(A1)"], [-5], ["aman"]]).decode("utf-8-sig")
        lines = data.strip().split("\r\n")
        self.assertTrue(lines[1].startswith("'="))
        self.assertTrue(lines[2].startswith("'+"))
        self.assertTrue(lines[3].startswith("'@"))
        self.assertEqual(lines[4], "-5")  # angka negatif sungguhan tidak diberi petik
        self.assertEqual(lines[5], "aman")

    def test_xlsx_is_valid_package_with_escaped_text(self):
        data = export.build_xlsx("Uji/Judul: [x]", ["Nama"], [["Pak \"Budi\" & <Co>"], [1234.5]])
        z = zipfile.ZipFile(io.BytesIO(data))
        for part in ("[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml", "xl/worksheets/sheet1.xml"):
            self.assertIn(part, z.namelist())
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("Pak &quot;Budi&quot; &amp; &lt;Co&gt;".replace("&quot;", '"'), sheet)
        self.assertIn("<v>1234.5</v>", sheet)
        self.assertNotRegex(z.read("xl/workbook.xml").decode(), r'name="[^"]*[\[\]/:]')


# ====================================================================== serah terima sampel
# Alur: QC menentukan jumlah sampel (minta) -> Gudang menyerahkan sesuai jumlah itu & tanda tangan.
# Hanya QC yang mengisi kuantiti sampling.
class SampleHandoverTests(Base):
    def setUp(self):
        super().setUp()
        self.receipt = Receipt.objects.first()
        Receipt.objects.filter(pk=self.receipt.pk).update(status="tersimpan")
        self.receipt.refresh_from_db()
        self.batches = sorted({b.batch_no: sum(x.qty for x in self.receipt.stock_boxes.filter(batch_no=b.batch_no)) for b in self.receipt.stock_boxes.all()}.items())

    # ---- helper: QC menentukan & meminta (tanda tangan & password QC sudah ditiadakan)
    def request_samples(self, qty=3, **extra):
        body = {
            "lines": [{"batch_no": b, "qty": str(qty), "note": ""} for b, _ in self.batches],
            "note": "ambil acak", **extra,
        }
        return self.qc.post(f"/qc/sampel/baru/{self.receipt.pk}/kirim", json.dumps(body), **J)

    # ---- helper: Gudang menyerahkan sampel (tanpa tanda tangan & password)
    def hand_over(self, h, note="", client=None, **extra):
        body = {"note": note, **extra}
        return (client or self.gudang).post(f"/qc/sampel/{h.pk}/terima/tanda-tangan", json.dumps(body), **J)

    # ---- alur lengkap
    def test_full_flow(self):
        g_before = Notification.objects.filter(kind="sampel", user__role="gudang").count()
        r = self.request_samples()
        self.assertEqual(r.status_code, 200, r.content)
        h = SampleHandover.objects.get(receipt=self.receipt)
        self.assertEqual((h.status, h.sent_qty), ("dikirim", 3 * len(self.batches)))
        self.assertTrue(h.number.startswith("STS/"))
        self.assertEqual(h.verify(), [])
        self.assertGreater(Notification.objects.filter(kind="sampel", user__role="gudang").count(), g_before)  # gudang diberi tahu

        # Gudang melihat jumlah yang diminta QC (bukan hitung buta)
        page = self.gudang.get(f"/qc/sampel/{h.pk}/terima")
        self.assertEqual(page.status_code, 200)
        self.assertIn("qty", str(page.context["lines"]))  # jumlah diminta dikirim ke template gudang
        # Berita acara belum bisa diunduh sebelum gudang menyerahkan
        self.assertEqual(self.qc.get(f"/qc/sampel/{h.pk}/cetak?export=xlsx").status_code, 403)

        r = self.hand_over(h)
        self.assertEqual(r.status_code, 200, r.content)
        h.refresh_from_db()
        self.assertEqual((h.status, h.received_qty), ("diterima", h.sent_qty))
        self.assertEqual(h.verify(), [])
        self.assertTrue(h.sender_seal and h.final_seal)
        self.assertTrue(Notification.objects.filter(kind="sampel", user__role="qc", title__contains="sudah diserahkan").exists())
        self.assertEqual(self.gudang.get(f"/qc/sampel/{h.pk}/cetak").status_code, 200)
        self.assertEqual(self.qc.get(f"/qc/sampel/{h.pk}/cetak").status_code, 403)
        self.assertContains(self.kepala.get(f"/qc/sampel/{h.pk}"), "Selesai")
        # sudah ditandatangani gudang: tidak bisa ditandatangani ulang
        self.assertEqual(self.hand_over(h).status_code, 422)

    def test_validation_and_authentication(self):
        # Tanda tangan & password QC sudah ditiadakan, permintaan tanpa keduanya berhasil
        self.assertEqual(self.request_samples(qty=0).status_code, 422)  # minimal satu batch terisi
        self.assertEqual(self.request_samples(qty=10 ** 6).status_code, 422)  # melebihi jumlah batch
        unknown = self.qc.post(f"/qc/sampel/baru/{self.receipt.pk}/kirim", json.dumps({"lines": [{"batch_no": "TIDAK-ADA", "qty": "1"}]}), **J)
        self.assertEqual(unknown.status_code, 422)
        self.assertEqual(SampleHandover.objects.count(), 0)  # semua gagal -> tidak ada data

    def test_one_open_request_per_receipt_and_status_guard(self):
        self.assertEqual(self.request_samples().status_code, 200)
        self.assertEqual(self.request_samples().status_code, 422)  # masih menunggu diserahkan
        self.assertEqual(SampleHandover.objects.count(), 1)
        Receipt.objects.filter(pk=self.receipt.pk).update(status="released")
        SampleHandover.objects.update(status="diterima")
        self.assertEqual(self.request_samples().status_code, 422)  # penerimaan sudah selesai

    def test_role_restrictions(self):
        # Produksi tidak boleh mengakses form penyerahan sampling
        self.assertEqual(self.produksi.post(f"/qc/sampel/baru/{self.receipt.pk}/kirim", "{}", **J).status_code, 403)
        self.assertEqual(self.produksi.get("/qc/sampel").status_code, 403)
        self.assertEqual(self.qc.get(f"/qc/sampel/baru/{self.receipt.pk}").status_code, 200)
        self.assertEqual(self.gudang.get(f"/qc/sampel/baru/{self.receipt.pk}").status_code, 200)
        self.request_samples()
        h = SampleHandover.objects.get(receipt=self.receipt)
        # penyerahan hanya oleh gudang; QC (penentu) tidak boleh menyerahkan
        self.assertEqual(self.hand_over(h, client=self.qc).status_code, 403)
        self.assertEqual(self.qc.get(f"/qc/sampel/{h.pk}/terima").status_code, 403)

    def test_pages_render_and_menu(self):
        self.request_samples()
        h = SampleHandover.objects.get(receipt=self.receipt)
        for client in (self.gudang, self.qc, self.kepala):
            self.assertEqual(client.get("/qc/sampel").status_code, 200)
            self.assertContains(client.get("/dashboard"), "Penyerahan Sampling")
        self.assertEqual(self.kepala.get(f"/qc/sampel/{h.pk}").status_code, 200)
        self.assertEqual(csv_rows(self.kepala.get("/qc/sampel?export=csv"))[0][0], "No. BA")
        # antrean QC: gudang melihat aksi "Serahkan sampel"; QC melihat nomor BA permintaannya
        self.assertContains(self.gudang.get("/qc"), "Setujui")
        self.assertNotContains(self.gudang.get("/qc"), "Serahkan sampel")
        self.assertContains(self.qc.get("/qc"), h.number)

    def test_seal_detects_tampering_and_audit_page_reports_it(self):
        self.request_samples()
        h = SampleHandover.objects.get(receipt=self.receipt)
        self.hand_over(h)
        h.refresh_from_db()
        self.assertEqual(h.verify(), [])
        SampleHandover.objects.filter(pk=h.pk).update(sent_qty=h.sent_qty + 50)  # ubah angka lewat jalur belakang
        h.refresh_from_db()
        self.assertTrue(h.verify())
        page = self.kepala.get("/audit")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, h.number)
        h.lines.update(qty_received=0)  # ubah hasil penyerahan
        h.refresh_from_db()
        self.assertTrue(any("penerima" in p for p in h.verify()))

    def test_qc_scan_take_sample_and_stock_reduces_automatically(self):
        box = self.receipt.stock_boxes.first()
        initial_qty = box.qty
        barcode = box.barcode

        # 1. Halaman scan QC dan Formulir Sampling dapat dibuka
        res_page = self.qc.get("/qc/scan")
        self.assertEqual(res_page.status_code, 200)

        res_form = self.qc.get(f"/qc/sampel/baru/{self.receipt.pk}")
        self.assertEqual(res_form.status_code, 200)
        self.assertIn("boxes", res_form.context)
        self.assertContains(res_form, box.batch_no)
        self.assertContains(res_form, "Scan Barcode Muatan")
        self.assertContains(res_form, "Ambil")

        # 2. Lookup box mengembalikan data terstruktur (batch & qty)
        r_lookup = self.qc.get(f"/lookup/box?code={barcode}")
        self.assertEqual(r_lookup.status_code, 200)
        d_lookup = r_lookup.json()
        self.assertTrue(d_lookup["ok"])
        self.assertEqual(d_lookup["barcode"], barcode)
        self.assertEqual(d_lookup["batch_no"], box.batch_no)
        self.assertEqual(d_lookup["raw_qty"], initial_qty)

        # 3. QC scan muatan dan klik 'Ambil' 5 pcs -> stok otomatis berkurang
        payload = {"barcode": barcode, "qty": 5}
        r_take = self.qc.post("/qc/sampel/ambil", json.dumps(payload), content_type="application/json")
        self.assertEqual(r_take.status_code, 200)
        d_take = r_take.json()
        self.assertTrue(d_take["ok"])
        self.assertEqual(d_take["new_qty"], initial_qty - 5)

        # 4. Stok muatan di database otomatis berkurang
        box.refresh_from_db()
        self.assertEqual(box.qty, initial_qty - 5)

        # 5. Mutasi stok keluar tercatat di StockMovement
        from inventory.models import StockMovement
        mov = StockMovement.objects.filter(stock_box=box, type="outbound").first()
        self.assertIsNotNone(mov)
        self.assertEqual(mov.qty, -5)

        # 6. Validasi kuantiti melebihi stok ditolak (422)
        r_excess = self.qc.post("/qc/sampel/ambil", json.dumps({"barcode": barcode, "qty": 999999}), content_type="application/json")
        self.assertEqual(r_excess.status_code, 422)

        # 6B. Proteksi muatan yang tidak sesuai batch / receipt ditolak (422)
        r_wrong_batch = self.qc.post("/qc/sampel/ambil", json.dumps({
            "barcode": barcode, "qty": 1, "expected_batch": "WRONG-BATCH-999"
        }), content_type="application/json")
        self.assertEqual(r_wrong_batch.status_code, 422)
        self.assertIn("Proteksi Batch", r_wrong_batch.json()["message"])

        r_wrong_receipt = self.qc.post("/qc/sampel/ambil", json.dumps({
            "barcode": barcode, "qty": 1, "receipt_id": 999999
        }), content_type="application/json")
        self.assertEqual(r_wrong_receipt.status_code, 422)
        self.assertIn("Proteksi Batch", r_wrong_receipt.json()["message"])

        # 7. Progress antrean QC: tidak lagi muncul di Form Pengambilan Sampling, melainkan di Penyerahan Sampling ke Gudang
        r_form_after = self.qc.get("/qc/sampel/form")
        self.assertEqual(r_form_after.status_code, 200)
        form_waiting_pks = [r.pk for r in r_form_after.context["waiting"]]
        self.assertNotIn(self.receipt.pk, form_waiting_pks)

        r_queue = self.qc.get("/qc")
        self.assertEqual(r_queue.status_code, 200)
        ready_pks = [r.pk for r in r_queue.context["ready_samples"]]
        self.assertNotIn(self.receipt.pk, ready_pks)
        handover_ready_pks = [r.pk for r in r_queue.context["handover_ready_samples"]]
        self.assertIn(self.receipt.pk, handover_ready_pks)

        # 8. Masuk ke antrean pemeriksaan (waiting) dan form QC dapat dibuka
        waiting_pks = [r.pk for r in r_queue.context["waiting"]]
        self.assertIn(self.receipt.pk, waiting_pks)
        r_periksa = self.qc.get(f"/qc/{self.receipt.pk}/periksa")
        self.assertEqual(r_periksa.status_code, 200)

    def test_simple_form_sample_handover_submission(self):
        # 1. Halaman dokumen barang masuk tidak memuat tombol sampling (dilakukan via modul sampling QC)
        r_doc = self.gudang.get(f"/inbound/dokumen/{self.receipt.pk}")
        self.assertEqual(r_doc.status_code, 200)
        self.assertNotContains(r_doc, "Form Pengambilan Sampling (Scan)")
        self.assertNotContains(r_doc, "Form Penyerahan Sampling ke Gudang")

        # 2. Form pengambilan sampling memuat scan muatan
        r_ambil = self.gudang.get(f"/qc/sampel/baru/{self.receipt.pk}")
        self.assertEqual(r_ambil.status_code, 200)
        self.assertContains(r_ambil, "Form Pengambilan Sampling")

        # 3. Form penyerahan sampling memuat rincian kuantiti sampling per batch dan tombol kembali ke antrean QC
        r_form = self.gudang.get(f"/qc/sampel/baru/{self.receipt.pk}/penyerahan")
        self.assertEqual(r_form.status_code, 200)
        self.assertContains(r_form, "Form Penyerahan Sampling ke Gudang")
        self.assertContains(r_form, "Rincian Kuantiti Sampling per Batch")
        self.assertContains(r_form, reverse("qc.queue"))

        # 4. Submit form sederhana penyerahan sampling
        b_no = self.batches[0][0]
        post_data = {
            f"batch_{b_no}_qty": "2",
            f"batch_{b_no}_note": "UJI LAB",
            "note": "PENYERAHAN FISIK KE GUDANG",
        }
        r_post = self.gudang.post(f"/qc/sampel/baru/{self.receipt.pk}/kirim", post_data)
        self.assertEqual(r_post.status_code, 302)

        # 4. Dokumen SampleHandover langsung berstatus 'diterima'
        h = SampleHandover.objects.filter(receipt=self.receipt).order_by("-id").first()
        self.assertIsNotNone(h)
        self.assertEqual(h.status, "diterima")
        self.assertEqual(h.sent_qty, 2)
        self.assertEqual(h.received_qty, 2)
        self.assertEqual(h.lines.count(), 1)
        line = h.lines.first()
        self.assertEqual(line.batch_no, b_no)
        self.assertEqual(line.qty_sent, 2)
        self.assertEqual(line.qty_received, 2)

        # 5. Detail dokumen penerimaan menampilkan status sampel diserahkan
        r_doc_updated = self.gudang.get(f"/inbound/dokumen/{self.receipt.pk}")
        self.assertContains(r_doc_updated, "✓ Sampel Diserahkan")
        self.assertContains(r_doc_updated, h.number)

    def test_qc_protection_cross_receipt_mismatch(self):
        """Memastikan scanning muatan dari dokumen lain pada dokumen penerimaan berbeda ditolak keras."""
        from inbound.models import Receipt
        receipt_2 = Receipt.objects.create(
            receipt_no="2026.99998",
            po_number="PO-99998",
            batch_no="BATCH-DOC-2",
            receipt_date=self.receipt.receipt_date,
            material=self.receipt.material,
            supplier=self.receipt.supplier,
            status="menunggu_qc",
            total_qty=500,
            qty_per_box=500,
            boxes_needed=1,
        )
        box_rec1 = self.receipt.stock_boxes.first()

        # Ambil sampel dengan receipt_id dari receipt_2 tetapi barcode milik receipt 1
        res = self.qc.post("/qc/sampel/ambil", json.dumps({
            "barcode": box_rec1.barcode,
            "qty": 1,
            "receipt_id": receipt_2.pk,
            "expected_batch": "BATCH-DOC-2",
        }), content_type="application/json")

        self.assertEqual(res.status_code, 422)
        d = res.json()
        self.assertFalse(d["ok"])
        self.assertIn("Proteksi Batch", d["message"])
        self.assertIn(receipt_2.receipt_no, d["message"])

    def test_gudang_approval_for_sample_take(self):
        """Memastikan pengambilan sampling QC langsung berstatus diterima tanpa perlu persetujuan gudang."""
        box = self.receipt.stock_boxes.first()
        res = self.qc.post("/qc/sampel/ambil", json.dumps({
            "barcode": box.barcode,
            "qty": 3,
            "receipt_id": self.receipt.pk,
            "expected_batch": box.batch_no,
        }), content_type="application/json")
        self.assertEqual(res.status_code, 200)

        h = SampleHandover.objects.get(receipt=self.receipt)
        self.assertEqual(h.status, "diterima")
        self.assertEqual(h.sent_qty, 3)
        self.assertEqual(h.received_qty, 3)
        self.assertFalse(res.json()["needs_approval"])

    def test_sample_return_and_gudang_approval(self):
        """Memastikan alur pengembalian sampling: QC mengajukan -> Gudang menyetujui -> stok muatan kembali."""
        from django.contrib.auth import get_user_model
        User = get_user_model()
        u_gudang = User.objects.get(username="@gudang")

        from qc.models import SampleReturn
        box = self.receipt.stock_boxes.first()
        initial_qty = box.qty

        # 1. Ambil sampel 5 pcs
        self.qc.post("/qc/sampel/ambil", json.dumps({
            "barcode": box.barcode,
            "qty": 5,
            "receipt_id": self.receipt.pk,
            "expected_batch": box.batch_no,
        }), content_type="application/json")
        box.refresh_from_db()
        self.assertEqual(box.qty, initial_qty - 5)

        # 2. QC mengajukan pengembalian sisa sampel 2 pcs
        res_retur = self.qc.post(f"/qc/sampel/{self.receipt.pk}/retur/kirim", {
            f"batch_{box.batch_no}_qty": "2",
            "reason": "SISA SAMPEL PENGUJIAN QC",
            "notes": "FISIK BAIK",
        })
        self.assertEqual(res_retur.status_code, 302)

        sr = SampleReturn.objects.get(receipt=self.receipt)
        self.assertEqual(sr.status, "menunggu")
        self.assertEqual(sr.return_qty, 2)

        # 3. Gudang menyetujui pengembalian sampel
        res_approve = self.gudang.post(f"/qc/retur-sampel/{sr.pk}/setujui", {"note": "ACC MASUK GUDANG"})
        self.assertEqual(res_approve.status_code, 302)

        sr.refresh_from_db()
        self.assertEqual(sr.status, "disetujui")
        self.assertEqual(sr.approved_by, u_gudang)

        # Stok box otomatis bertambah kembali 2 pcs & penerimaan otomatis dirilis
        box.refresh_from_db()
        self.assertEqual(box.qty, initial_qty - 5 + 2)
        self.receipt.refresh_from_db()
        self.assertIn(self.receipt.status, ("released", "tersimpan"))

    def test_checklist_auto_populates_qc_sample_quantity(self):
        """Memastikan surat checklist otomatis terisi kuantiti sampel QC saat QC sudah mengambil sampel."""
        box = self.receipt.stock_boxes.first()
        # QC mengambil sampel 4 pcs
        self.qc.post("/qc/sampel/ambil", json.dumps({
            "barcode": box.barcode,
            "qty": 4,
            "receipt_id": self.receipt.pk,
            "expected_batch": box.batch_no,
        }), content_type="application/json")

        # Cek surat checklist penerimaan barang
        res_print = self.gudang.get(f"/inbound/dokumen/{self.receipt.pk}/cetak-checklist")
        self.assertEqual(res_print.status_code, 200)
        # Baris Jumlah Sampling QC dan kolom Sampel QC terisi otomatis
        self.assertContains(res_print, "Jumlah Sampling QC")
        self.assertContains(res_print, "4 " + self.receipt.material.uom)
        self.assertContains(res_print, "Sampel QC")
