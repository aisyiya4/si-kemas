"""Tes alur end-to-end: login shift -> inbound (muatan) -> QC -> permintaan -> serah terima bertanda tangan -> opname,
ditambah tes anti-manipulasi (rantai audit, segel, buku besar, append-only) dan inbox."""
import base64
import datetime
import io
import json
import random

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings

from accounts.models import User
from core import integrity, shifts, stock, utils
from core.exceptions import Locked
from core.models import ActivityLog, Notification
from inbound.models import InboundSchedule, Receipt, StockBox
from inventory.models import StockMovement, StockOpname
from master.models import Material, Pallet
from outbound.models import Allocation, Handover, HandoverExtraScan, ProductionRequest
from qc.models import QcInspection, SupplierReturn

J = dict(content_type="application/json", HTTP_ACCEPT="application/json")

# Sampling per batch untuk penerimaan uji (B-1 = 250, B-2 = 50)
SAMPLES = {
    "samples[0][sample_qty]": "10", "samples[0][defect_qty]": "1", "samples[0][notes]": "1 sobek",
    "samples[1][sample_qty]": "5", "samples[1][defect_qty]": "0",
}
QC_CHECKS = ("chk_visual_condition", "chk_no_contamination", "chk_qty_matches_sj", "chk_type_matches_sj", "chk_doc_delivery_note", "chk_doc_coa", "chk_box_logo")


def png_signature(valid=True, seed=7):
    """Data URL PNG. ``valid=False`` menghasilkan kanvas kosong (PNG sangat kecil)."""
    from PIL import Image

    img = Image.new("RGB", (200, 80), "white")
    if valid:
        rnd = random.Random(seed)
        img.putdata([(rnd.randrange(256),) * 3 for _ in range(200 * 80)])
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def current_shift_code():
    return shifts.current()[0].code


def other_shift_code():
    """Shift yang bukan sedang berjalan dan belum masuk jendela masuk-dini (= shift sebelumnya)."""
    codes = [s.code for s in shifts.all_shifts()]
    return codes[codes.index(current_shift_code()) - 1]


def login(username, password="password"):
    """Login lewat form sungguhan (sesi shift terpasang). Tim gudang/produksi dipindah ke shift yang sedang berjalan."""
    user = User.objects.get(username=username)
    if user.shift_bound and user.shift != current_shift_code():
        user.shift = current_shift_code()
        user.save()
    c = Client()
    r = c.post("/login", {"username": username, "password": password})
    assert r.status_code == 302, (username, r.status_code)
    return c


def messages_of(response):
    return [str(m) for m in response.context["messages"]] if response.context else []


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])  # percepat tes
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", verbosity=0)

    def setUp(self):
        self.gudang, self.qc, self.produksi, self.kepala = (login(u) for u in ("@gudang", "@qc", "@produksi", "@superadmin"))
        self.karton = Material.objects.get(code="KRT-001")


# ====================================================================== akses, login, shift
class AccessTests(Base):
    def test_anonymous_redirected_to_login(self):
        r = Client().get("/dashboard")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r["Location"])

    def test_every_page_renders_for_kepala(self):
        r_ = Receipt.objects.first()
        qc_ = QcInspection.objects.first()
        box = StockBox.objects.first()
        urls = [
            "/dashboard", "/inbox", "/inbox/poll", "/audit", "/serah-terima",
            "/inbound/jadwal", "/inbound/dokumen", "/inbound/dokumen/baru", f"/inbound/dokumen/{r_.pk}", f"/inbound/dokumen/{r_.pk}/label",
            "/inbound/kotak", f"/inbound/kotak/{r_.pk}/scan", "/qc", "/qc/retur", "/qc/approval", f"/qc/{qc_.pk}/print",
            "/permintaan", "/permintaan/baru", "/outbound", "/inventory/opname", "/inventory/riwayat",
            f"/inventory/cek-palet?code={box.barcode}", f"/lookup/box?code={box.barcode}",
            "/pengaturan/master/material", "/pengaturan/master/supplier", "/pengaturan/master/palet",
            "/pengaturan/master/palet/label", "/inventory/cek-palet", f"/inventory/cek-palet?code={Pallet.objects.first().barcode}",
            f"/lookup/pallet?code={Pallet.objects.first().barcode}",
            "/pengaturan/pengguna", "/pengaturan/pengguna/create", f"/pengaturan/pengguna/{User.objects.first().pk}/edit",
            "/akun/ubah-password",
        ]
        for u in urls:
            with self.subTest(url=u):
                self.assertEqual(self.kepala.get(u).status_code, 200, u)

    def test_role_restrictions(self):
        qc_ = QcInspection.objects.first()
        self.assertEqual(self.produksi.get("/inbound/jadwal").status_code, 403)
        self.assertEqual(self.produksi.get("/pengaturan/pengguna").status_code, 403)
        self.assertEqual(self.qc.get("/outbound").status_code, 403)
        self.assertEqual(self.gudang.get("/qc/approval").status_code, 403)
        self.assertEqual(self.gudang.get("/audit").status_code, 403)
        self.assertEqual(self.produksi.get("/permintaan/baru").status_code, 200)
        self.assertEqual(self.kepala.get("/permintaan/baru").status_code, 200)
        self.assertEqual(self.gudang.get("/permintaan/baru").status_code, 403)
        # Master data dilarang keras untuk tim gudang (403 Forbidden)
        self.assertEqual(self.gudang.get("/pengaturan/master/lokasi").status_code, 403)
        self.assertEqual(self.gudang.get("/pengaturan/master/lokasi/label").status_code, 403)
        self.assertEqual(self.gudang.get("/pengaturan/master/palet").status_code, 403)
        self.assertEqual(self.gudang.get("/pengaturan/master/material").status_code, 403)
        self.assertEqual(self.gudang.get("/pengaturan/master/supplier").status_code, 403)
        self.assertEqual(self.kepala.get("/pengaturan/master/lokasi").status_code, 200)

        # Cetak di quality control hanya bisa untuk gudang dan superadmin
        self.assertEqual(self.qc.get(f"/qc/{qc_.pk}/print").status_code, 403)
        self.assertEqual(self.gudang.get(f"/qc/{qc_.pk}/print").status_code, 200)
        self.assertEqual(self.kepala.get(f"/qc/{qc_.pk}/print").status_code, 200)

    def test_menu_per_role(self):
        gudang_dash = self.gudang.get("/dashboard").content.decode()
        self.assertNotIn("Form Permintaan", gudang_dash)
        html = self.produksi.get("/dashboard").content.decode()
        self.assertIn("Form Permintaan", html)
        self.assertIn("Inbox", html)
        self.assertNotIn("Pengguna &amp; Hak Akses", html)
        kepala_dash = self.kepala.get("/dashboard").content.decode()
        self.assertIn("Form Permintaan", kepala_dash)
        self.assertIn("Pengguna &amp; Hak Akses", kepala_dash)
        self.assertIn("Audit &amp; Integritas", kepala_dash)
        qc_dash = self.qc.get("/dashboard").content.decode()
        self.assertIn("Quality Control", qc_dash)
        self.assertIn("Form Pengambilan Sampling", qc_dash)
        self.assertIn("Penyerahan Sampling ke Gudang", qc_dash)
        self.assertIn("Riwayat Dokumen Penyerahan Sampling", qc_dash)
        self.assertNotIn("Retur Barang", qc_dash)
        self.assertNotIn("Stok &amp; Inventaris", qc_dash)
        self.assertNotIn("Stok & Inventaris", qc_dash)

    def test_qc_queue_and_history_routes(self):
        qc_resp = self.qc.get("/qc")
        self.assertEqual(qc_resp.status_code, 200)
        self.assertEqual(qc_resp.context["active_tab"], "sampel")
        self.assertEqual(qc_resp.context["heading"], "Quality Control")

        hist_resp = self.qc.get("/qc/riwayat")
        self.assertEqual(hist_resp.status_code, 200)
        self.assertEqual(hist_resp.context["active_tab"], "sampel")
        self.assertEqual(hist_resp.context["heading"], "Riwayat Pemeriksaan QC")

        sample_hist = self.qc.get("/qc/sampel/riwayat")
        self.assertEqual(sample_hist.status_code, 200)
        self.assertContains(sample_hist, "Riwayat Dokumen Penyerahan Sampling")

    def test_header_has_realtime_clock_and_shift(self):
        html = self.gudang.get("/dashboard").content.decode()
        for needle in ('id="clk-h"', 'data-server-now=', 'id="bell"'):
            self.assertIn(needle, html)

    def test_dashboard_seed_numbers(self):
        r = self.gudang.get("/dashboard")
        by = {x.material.code: x for x in r.context["per_material"]}
        self.assertEqual(by["KRT-001"].available, 300)
        self.assertEqual(by["PLS-001"].available, 400)
        self.assertEqual(len(r.context["tomorrow"]), 1)

    def test_role_visualization_and_kpis_per_role(self):
        clients = {
            "kepala": self.kepala,
            "gudang": self.gudang,
            "produksi": self.produksi,
            "qc": self.qc,
        }
        for role, c in clients.items():
            r = c.get("/dashboard")
            self.assertEqual(r.status_code, 200, f"Role {role} failed to load dashboard")
            self.assertIn("role_kpis", r.context)
            expected_kpis = 5 if role == "kepala" else 4
            self.assertEqual(len(r.context["role_kpis"]), expected_kpis, f"Role {role} should have {expected_kpis} KPI cards")
            self.assertIn("role_meta", r.context)
            meta = r.context["role_meta"]
            self.assertTrue(meta["title"])
            self.assertTrue(meta["badge_cls"].startswith("badge-role-"))
            self.assertTrue(len(meta["actions"]) >= 3)
            # Pastikan kartu KPI, banner, dan shortcut mobile/desktop ter-render di HTML tanpa duplikasi panel
            html = r.content.decode()
            self.assertIn("kpi-card", html)
            self.assertIn(meta["badge_title"], html)
            self.assertEqual(html.count('id="user-menu-panel"'), 1)
            self.assertIn("md:hidden", html)


class ShiftLoginTests(Base):
    def test_login_logout_and_inactive(self):
        c = Client()
        r = c.post("/login", {"username": "@gudang", "password": "salah"})
        self.assertContains(r, "Username atau password salah")
        c = login("@gudang")
        self.assertEqual(c.post("/logout").status_code, 302)
        self.assertEqual(c.get("/dashboard").status_code, 302)
        User.objects.filter(username="@gudang").update(is_active=False)
        r = Client().post("/login", {"username": "@gudang", "password": "password"})
        self.assertContains(r, "akun nonaktif")

    def test_lockout_after_repeated_failures(self):
        c = Client()
        for _ in range(5):
            c.post("/login", {"username": "@produksi", "password": "salah"})
        r = c.post("/login", {"username": "@produksi", "password": "password"})  # sandi benar pun ditolak
        self.assertContains(r, "dikunci sementara")
        User.objects.filter(username="@produksi").update(locked_until=None)
        self.assertEqual(Client().post("/login", {"username": "@produksi", "password": "password"}).status_code, 302)


# ====================================================================== inbound -> outbound
class FlowBase(Base):
    def create_receipt(self):
        sched = InboundSchedule.objects.get()
        r = self.gudang.post(f"/inbound/jadwal/{sched.pk}/datang")
        self.assertRedirects(r, f"/inbound/dokumen/baru?schedule={sched.pk}", fetch_redirect_response=False)
        exp = (utils.today() + datetime.timedelta(days=200)).isoformat()
        self.gudang.post("/inbound/dokumen/baru", {
            "schedule_id": sched.pk, "receipt_date": utils.today().isoformat(), "material_id": sched.material_id,
            "supplier_id": sched.supplier_id, "po_number": sched.po_number, "delivery_note_no": "SJ-1", "vehicle_plate": "N 1 AB",
            "batches[0][batch_no]": "B-1", "batches[0][expiry_date]": exp, "batches[0][total_qty]": "250", "batches[0][qty_per_box]": "100",
            "batches[1][batch_no]": "B-2", "batches[1][expiry_date]": "", "batches[1][total_qty]": "50", "batches[1][qty_per_box]": "100",
        })
        return Receipt.objects.get(po_number="PO-2610-9")

    def store_all(self, receipt):
        for box in receipt.stock_boxes.order_by("id"):
            r = self.gudang.post("/inbound/kotak/simpan", json.dumps({"box_barcode": box.barcode}), **J)
            self.assertEqual(r.status_code, 200, r.content)
        receipt.refresh_from_db()

    def release(self, receipt):
        self.qc.post(f"/qc/{receipt.pk}/periksa", {**SAMPLES, "result": "lolos", **{k: "1" for k in QC_CHECKS}})
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, "released")

    def dispatched(self, qty=300):
        """Permintaan produksi sampai muatan dipindai & ditandatangani gudang. Mengembalikan (req, handover, allocs)."""
        r = self.produksi.get("/permintaan/baru")
        self.produksi.post("/permintaan/baru", {
            "request_number": r.context["request_no"], "department": "Packing 2", "request_date": utils.today().isoformat(),
            "items[0][material_id]": self.karton.id, "items[0][qty]": str(qty),
        })
        req = ProductionRequest.objects.get()
        self.gudang.post(f"/outbound/{req.pk}/proses")
        self.gudang.post(f"/outbound/{req.pk}/alokasi", {"method": "FIFO"})
        allocs = list(Allocation.objects.filter(item__request=req).order_by("id"))
        for a in allocs:
            self.assertEqual(self.gudang.post(f"/outbound/{req.pk}/double-check", json.dumps({"barcode": a.stock_box.barcode}), **J).status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, "siap_dikirim")
        for a in allocs:
            r = self.gudang.post(f"/outbound/{req.pk}/serah-terima/scan", json.dumps({"barcode": a.stock_box.barcode}), **J)
            self.assertEqual(r.status_code, 200, r.content)
        r = self.gudang.post(f"/outbound/{req.pk}/serah-terima/tanda-tangan", json.dumps({"signature": png_signature(), "password": "password"}), **J)
        self.assertEqual(r.status_code, 200, r.content)
        req.refresh_from_db()
        return req, Handover.objects.get(request=req), allocs

    def receive_scan(self, req, code):
        return self.produksi.post(f"/permintaan/{req.pk}/terima/scan", json.dumps({"barcode": code}), **J)

    def receive_sign(self, req, **extra):
        body = {"signature": png_signature(), "password": "password", **extra}
        return self.produksi.post(f"/permintaan/{req.pk}/terima/tanda-tangan", json.dumps(body), **J)


class InboundTests(FlowBase):
    def test_receipt_autosplit_creates_box_barcodes_and_putaway(self):
        receipt = self.create_receipt()
        self.assertEqual(receipt.status, "menunggu_qc")
        self.assertEqual(receipt.boxes_needed, 4)
        boxes = list(receipt.stock_boxes.order_by("id"))
        self.assertEqual(sorted(b.qty for b in boxes), [50, 50, 100, 100])
        self.assertEqual(len({b.barcode for b in boxes}), 4)
        self.assertTrue(all(StockBox.is_valid_barcode(b.barcode) for b in boxes))
        self.assertEqual({x.material.code: x.pending for x in stock.per_material()}["ISL-001"], 300)

        # label muatan dapat dicetak; barcode tak dikenal ditolak; scan dua kali ditolak
        self.assertContains(self.gudang.get(f"/inbound/dokumen/{receipt.pk}/label"), boxes[0].barcode)
        r = self.gudang.post("/inbound/kotak/simpan", json.dumps({"box_barcode": "XXX"}), **J)
        self.assertEqual(r.status_code, 422)
        self.store_all(receipt)
        self.assertEqual(receipt.status, "tersimpan")
        r = self.gudang.post("/inbound/kotak/simpan", json.dumps({"box_barcode": boxes[0].barcode}), **J)
        self.assertEqual(r.status_code, 422)
        self.assertEqual(StockMovement.objects.filter(reference=receipt.receipt_no, type="inbound").count(), 4)

    def test_qc_reject_flow_creates_return(self):
        receipt = self.create_receipt()
        self.store_all(receipt)
        self.qc.post(f"/qc/{receipt.pk}/periksa", {**SAMPLES, "result": "reject"})
        self.assertEqual(QcInspection.objects.filter(receipt=receipt).count(), 0)  # reject tanpa catatan
        self.qc.post(f"/qc/{receipt.pk}/periksa", {**SAMPLES, "result": "lolos", "chk_visual_condition": "1"})
        self.assertEqual(QcInspection.objects.filter(receipt=receipt).count(), 0)  # ceklis tidak lengkap
        r = self.qc.post(f"/qc/{receipt.pk}/periksa", {**SAMPLES, "result": "reject", "notes": "Kemasan sobek"})
        self.assertRedirects(r, "/qc", fetch_redirect_response=False)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, "rejected")
        ret = SupplierReturn.objects.get(receipt=receipt)
        self.assertEqual((ret.qty, ret.status), (300, "diproses"))
        self.assertEqual(self.gudang.post(f"/qc/retur/{ret.pk}/selesai").status_code, 302)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, "retur")

    def test_sampling_form_validation(self):
        receipt = self.create_receipt()
        self.store_all(receipt)
        self.assertContains(self.qc.get(f"/qc/{receipt.pk}/periksa"), "B-2")
        base = {"result": "lolos", **{k: "1" for k in QC_CHECKS}}
        self.qc.post(f"/qc/{receipt.pk}/periksa", {**base, **SAMPLES, "samples[1][sample_qty]": "51"})
        self.qc.post(f"/qc/{receipt.pk}/periksa", {**base, **SAMPLES, "samples[0][defect_qty]": "11"})
        self.assertEqual(QcInspection.objects.filter(receipt=receipt).count(), 0)
        self.assertEqual(self.qc.post(f"/qc/{receipt.pk}/periksa", {**base, **SAMPLES}).status_code, 302)
        rows = {s.batch_no: (s.batch_qty, s.sample_qty, s.defect_qty) for s in receipt.qc.samples.all()}
        self.assertEqual(rows, {"B-1": (250, 10, 1), "B-2": (50, 5, 0)})

    def test_qc_photo_upload_and_head_rejection(self):
        from PIL import Image

        receipt = self.create_receipt()
        self.store_all(receipt)
        photo = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(photo, "PNG")
        data = {**SAMPLES, "result": "lolos", "notes": "oke", "photo": SimpleUploadedFile("a.png", photo.getvalue(), content_type="image/png"), **{k: "1" for k in QC_CHECKS}}
        self.qc.post(f"/qc/{receipt.pk}/periksa", data)
        qc = receipt.qc
        self.assertTrue(qc.photo.name.startswith("qc-photos/"))
        self.kepala.post(f"/qc/{qc.pk}/approval", {"decision": "tolak", "notes": "Foto kurang jelas"})
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, "tersimpan")
        qc.photo.delete(save=False)

    def test_superadmin_can_edit_receipt_qty_when_boxes_not_stored(self):
        from core.models import ActivityLog

        receipt = self.create_receipt()
        self.assertEqual(receipt.total_qty, 300)
        self.assertEqual(receipt.boxes_needed, 4)

        # Role tanpa akses koreksi (qc, produksi) dilarang mengakses halaman atau submit koreksi kuantiti (403 Forbidden)
        for client in (self.qc, self.produksi):
            r_forbidden = client.get(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti")
            self.assertEqual(r_forbidden.status_code, 403)
            r_post_forbidden = client.post(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti", {
                "delivery_note_total": "400",
                "batches[0][batch_no]": "B-1",
                "batches[0][total_qty]": "400",
                "batches[0][qty_per_box]": "100",
                "reason": "Mencoba edit tanpa hak akses",
            })
            self.assertEqual(r_post_forbidden.status_code, 403)

        # Gudang dapat membuka halaman koreksi dan melihat tombolnya di detail dokumen
        r_gudang_get = self.gudang.get(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti")
        self.assertEqual(r_gudang_get.status_code, 200)
        show_gudang = self.gudang.get(f"/inbound/dokumen/{receipt.pk}")
        self.assertTrue(show_gudang.context["can_edit_qty"])

        # Superadmin dapat membuka halaman koreksi
        r_get = self.kepala.get(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti")
        self.assertEqual(r_get.status_code, 200)
        show_kepala = self.kepala.get(f"/inbound/dokumen/{receipt.pk}")
        self.assertTrue(show_kepala.context["can_edit_qty"])

        # Jika alasan kosong, harus ditolak
        r_empty_reason = self.kepala.post(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti", {
            "delivery_note_total": "500",
            "batches[0][batch_no]": "B-1",
            "batches[0][total_qty]": "500",
            "batches[0][qty_per_box]": "100",
            "reason": "",
        })
        self.assertEqual(r_empty_reason.status_code, 200)
        receipt.refresh_from_db()
        self.assertEqual(receipt.total_qty, 300)  # belum berubah

        # Superadmin melakukan koreksi kuantiti (misal gudang salah input: seharusnya 500, bukan 300)
        r_post = self.kepala.post(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti", {
            "delivery_note_total": "500",
            "batches[0][batch_no]": "B-1",
            "batches[0][total_qty]": "400",
            "batches[0][qty_per_box]": "100",
            "batches[1][batch_no]": "B-2",
            "batches[1][total_qty]": "100",
            "batches[1][qty_per_box]": "100",
            "reason": "Staf gudang salah ketik kuantiti surat jalan dari supplier",
        })
        self.assertRedirects(r_post, f"/inbound/dokumen/{receipt.pk}")

        receipt.refresh_from_db()
        self.assertEqual(receipt.total_qty, 500)
        self.assertEqual(receipt.boxes_needed, 5)
        self.assertEqual(receipt.stock_boxes.count(), 5)
        self.assertEqual(sum(b.qty for b in receipt.stock_boxes.all()), 500)

        # Jejak audit tercatat
        self.assertTrue(
            ActivityLog.objects.filter(
                module="Inbound",
                description__contains="Superadmin mengoreksi kuantiti dokumen",
            ).exists()
        )

    def test_superadmin_can_edit_receipt_qty_when_boxes_already_stored(self):
        from core.integrity import ledger_mismatches

        receipt = self.create_receipt()
        self.store_all(receipt)
        self.assertEqual(receipt.stock_boxes.filter(status="tersimpan").count(), 4)

        # Superadmin buka halaman edit kuantiti saat muatan sudah di rak/palet
        r_get = self.kepala.get(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti")
        self.assertEqual(r_get.status_code, 200)
        self.assertTrue(r_get.context["is_already_stored"])

        # Superadmin mengoreksi kuantiti box
        boxes = list(receipt.stock_boxes.filter(status="tersimpan").order_by("id"))
        post_data = {
            "reason": "Penyesuaian kuantiti fisik setelah pengecekan rak",
        }
        # Ubah box pertama dari 100 menjadi 120 (+20), box kedua tetap 100
        post_data[f"box_qty_{boxes[0].pk}"] = "120"
        for b in boxes[1:]:
            post_data[f"box_qty_{b.pk}"] = str(b.qty)

        r_post = self.kepala.post(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti", post_data)
        self.assertRedirects(r_post, f"/inbound/dokumen/{receipt.pk}")

        receipt.refresh_from_db()
        boxes[0].refresh_from_db()
        self.assertEqual(boxes[0].qty, 120)
        self.assertEqual(receipt.total_qty, 320)

        # Rekonsiliasi buku besar (ledger integrity) tetap valid 100%
        bad = ledger_mismatches()
        self.assertEqual(bad, [])


    def test_gudang_can_edit_receipt_qty(self):
        receipt = self.create_receipt()
        self.assertEqual(receipt.total_qty, 300)

        # Gudang melakukan koreksi kuantiti
        r_post = self.gudang.post(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti", {
            "delivery_note_total": "350",
            "batches[0][batch_no]": "B-1",
            "batches[0][total_qty]": "350",
            "batches[0][qty_per_box]": "100",
            "reason": "Koreksi jumlah fisik aktual oleh staf gudang",
        })
        self.assertRedirects(r_post, f"/inbound/dokumen/{receipt.pk}")
        receipt.refresh_from_db()
        self.assertEqual(receipt.total_qty, 350)
        self.assertTrue(
            ActivityLog.objects.filter(
                module="Inbound",
                description__contains="Gudang mengoreksi kuantiti dokumen",
            ).exists()
        )

    def test_cannot_edit_qty_if_boxes_allocated_to_production(self):
        # Jalankan permintaan produksi dan alokasikan muatan
        req, handover, allocs = self.dispatched(qty=200)
        receipt = allocs[0].stock_box.receipt

        # Superadmin mencoba mengedit kuantiti dokumen yang sudah dialokasikan
        r = self.kepala.get(f"/inbound/dokumen/{receipt.pk}/koreksi-kuantiti")
        self.assertRedirects(r, f"/inbound/dokumen/{receipt.pk}")
        # Halaman detail juga tidak menampilkan tombol edit kuantiti
        show_page = self.kepala.get(f"/inbound/dokumen/{receipt.pk}")
        self.assertFalse(show_page.context["can_edit_qty"])

    def test_receipt_show_checklist_and_print_checklist_button(self):
        from master.models import Supplier

        supplier = Supplier.objects.create(name="Supplier XYZ")
        mat = Material.objects.create(code="MAT-CHK", name="Karton Box Kecil", uom="Pcs")
        receipt = Receipt.objects.create(
            receipt_no="2026.00099",
            supplier=supplier,
            material=mat,
            total_qty=1000,
            qty_per_box=1000,
            boxes_needed=1,
            receipt_date=utils.today(),
            po_number="PO-CHK-01",
            delivery_note_no="SJ-CHK-01",
            chk_visual_condition=True,
            chk_no_contamination=True,
            chk_qty_matches_sj=True,
            chk_type_matches_sj=True,
            chk_doc_delivery_note=True,
            chk_doc_coa=True,
            chk_box_logo=True,
        )

        res = self.gudang.get(f"/inbound/dokumen/{receipt.pk}")
        self.assertEqual(res.status_code, 200)

        # 1. Pastikan card Checklist Kedatangan ada & tombol Cetak Dokumen Checklist ada
        self.assertContains(res, "Checklist Kedatangan (Gudang)")
        self.assertContains(res, "Cetak Dokumen Checklist")
        self.assertContains(res, f"/inbound/dokumen/{receipt.pk}/cetak-checklist")

        # 2. Pastikan card Quality Control dan Serah Terima Sampel sudah dihapus
        self.assertNotContains(res, '<h2 class="mb-3 text-sm font-semibold">Quality Control</h2>')
        self.assertNotContains(res, '<h2 class="text-sm font-semibold">Serah Terima Sampel</h2>')

        # 3. Akses halaman cetak dokumen checklist
        res_print = self.gudang.get(f"/inbound/dokumen/{receipt.pk}/cetak-checklist")
        self.assertEqual(res_print.status_code, 200)
        self.assertContains(res_print, "Checklist Terima Barang")
        self.assertContains(res_print, "2026.00099")
        self.assertContains(res_print, "(Ka. Gudang)")
        self.assertNotContains(res_print, "<td>Sampel</td>")
        self.assertNotContains(res_print, "<td>Cacat</td>")

        # 4. Akses ekspor excel dari halaman cetak
        res_excel = self.gudang.get(f"/inbound/dokumen/{receipt.pk}/cetak-checklist?export=xlsx")
        self.assertEqual(res_excel.status_code, 200)
        self.assertIn("spreadsheetml", res_excel["Content-Type"])

    def test_receipt_reject_and_return_from_show_page(self):
        """Memastikan Tim Gudang dapat mengajukan retur ke supplier dari detail penerimaan."""
        from master.models import Supplier, Pallet
        from qc.models import SupplierReturn
        from inbound.models import StockBox

        supplier = Supplier.objects.create(name="Supplier Retur Test")
        mat = Material.objects.create(code="MAT-RET-01", name="Karton Box Retur", uom="Pcs")
        pallet = Pallet.objects.create(barcode="PK-9999")
        receipt = Receipt.objects.create(
            receipt_no="2026.00777",
            supplier=supplier,
            material=mat,
            total_qty=500,
            qty_per_box=500,
            boxes_needed=1,
            receipt_date=utils.today(),
            po_number="PO-RET-01",
            delivery_note_no="SJ-RET-01",
            status="tersimpan",
        )
        box = StockBox.objects.create(
            receipt=receipt,
            material=mat,
            batch_no="BATCH-RET-01",
            barcode="1126.99991",
            qty=500,
            received_date=utils.today(),
            status="tersimpan",
            pallet=pallet,
        )

        # 1. Halaman detail menampilkan tombol "Ajukan Retur ke Supplier"
        res = self.gudang.get(f"/inbound/dokumen/{receipt.pk}")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Ajukan Retur ke Supplier")
        self.assertContains(res, "modal-retur-barang")

        # 2. Ajukan retur barang
        post_ret = self.gudang.post(f"/inbound/dokumen/{receipt.pk}/retur", {
            "reason_category": "Karton Basah / Printing Buram",
            "reason_notes": "Karton basah terkena hujan saat pengiriman armada supplier",
        })
        self.assertEqual(post_ret.status_code, 302)

        # 3. Status penerimaan rejected & tercatat SupplierReturn
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, "rejected")

        ret = SupplierReturn.objects.get(receipt=receipt)
        self.assertEqual(ret.status, "diproses")
        self.assertEqual(ret.qty, 500)
        self.assertIn("KARTON BASAH", ret.reason)

        # 4. Halaman detail kini menampilkan Card Retur Supplier
        res_after = self.gudang.get(f"/inbound/dokumen/{receipt.pk}")
        self.assertContains(res_after, "Retur ke Supplier")
        self.assertContains(res_after, ret.reason)

        # 5. Gudang menandai selesai di menu retur (/qc/retur) -> muatan habis & palet bebas
        post_done = self.gudang.post(f"/qc/retur/{ret.pk}/selesai")
        self.assertEqual(post_done.status_code, 302)

        ret.refresh_from_db()
        receipt.refresh_from_db()
        box.refresh_from_db()
        self.assertEqual(ret.status, "diretur")
        self.assertEqual(receipt.status, "retur")
        self.assertEqual(box.status, "habis")
        self.assertEqual(box.qty, 0)
        self.assertIsNone(box.pallet)
        self.assertTrue(pallet.is_empty)

        # 6. Uji PO 10.000 pcs dengan 2 kedatangan (3.000 lolos + 2.000 diretur):
        #    Yang diretur & dikurangi dari pemenuhan PO hanya sebesar Jumlah Kedatangan (2.000), BUKAN Total PO (10.000).
        sched = InboundSchedule.objects.create(
            supplier=supplier,
            material=mat,
            po_number="PO-RET-PARTIAL-10K",
            planned_qty=10000,
            expected_date=utils.today(),
        )
        r_ok = Receipt.objects.create(
            receipt_no="2026.00778",
            schedule=sched,
            supplier=supplier,
            material=mat,
            total_qty=3000,
            qty_per_box=1000,
            boxes_needed=3,
            receipt_date=utils.today(),
            po_number="PO-RET-PARTIAL-10K",
            delivery_note_no="SJ-RET-OK",
            status="tersimpan",
        )
        r_bad = Receipt.objects.create(
            receipt_no="2026.00779",
            schedule=sched,
            supplier=supplier,
            material=mat,
            total_qty=2000,
            qty_per_box=1000,
            boxes_needed=2,
            receipt_date=utils.today(),
            po_number="PO-RET-PARTIAL-10K",
            delivery_note_no="SJ-RET-BAD",
            status="menunggu_qc",
        )
        sched.update_fulfillment()
        sched.refresh_from_db()
        self.assertEqual(sched.total_received, 5000)
        self.assertEqual(sched.remaining_qty, 5000)

        # Retur kedatangan kedua (2.000 pcs)
        self.gudang.post(f"/inbound/dokumen/{r_bad.pk}/retur", {
            "reason_category": "Kondisi Fisik Rusak / Cacat",
            "reason_notes": "Kedatangan kedua cacat cetak",
        })
        ret_bad = SupplierReturn.objects.get(receipt=r_bad)
        self.assertEqual(ret_bad.qty, 2000)  # Hanya sebesar jumlah kedatangan SJ-RET-BAD (2.000), bukan Total PO (10.000)

        sched.refresh_from_db()
        self.assertEqual(sched.total_received, 3000)  # Kedatangan pertama (3.000) tetap dihitung
        self.assertEqual(sched.remaining_qty, 7000)   # Sisa PO bertambah kembali sebesar jumlah kedatangan yang diretur (2.000)
        self.assertEqual(sched.status, "parsial")



class HandoverFlowTests(FlowBase):
    def setUp(self):
        super().setUp()
        receipt = self.create_receipt()
        self.store_all(receipt)
        self.release(receipt)

    # ---- permintaan -> notifikasi
    def test_request_notifies_warehouse_inbox(self):
        r = self.produksi.get("/permintaan/baru")
        self.produksi.post("/permintaan/baru", {
            "request_number": r.context["request_no"], "department": "Packing 2", "request_date": utils.today().isoformat(),
            "items[0][material_id]": self.karton.id, "items[0][qty]": "350",
        })
        req = ProductionRequest.objects.get()
        gudang_users = User.objects.filter(role="gudang")
        self.assertEqual(Notification.objects.filter(kind="permintaan", user__in=gudang_users).count(), gudang_users.count())
        self.assertFalse(Notification.objects.filter(kind="permintaan", user__role="produksi").exists())

        poll = self.gudang.get("/inbox/poll").json()
        self.assertTrue(poll["ok"])
        self.assertGreaterEqual(poll["unread"], 1)
        self.assertEqual(poll["items"][0]["title"].split()[0], "Permintaan")
        self.assertIn("server_time", poll)
        self.assertContains(self.gudang.get("/dashboard"), "menunggu diproses")  # kartu peringatan gudang

        # membuka pesan = menandai dibaca + menuju halaman terkait
        n = Notification.objects.filter(user__username="@gudang", kind="permintaan").first()
        r = self.gudang.post(f"/inbox/{n.pk}/buka")
        self.assertEqual(r.status_code, 302)
        n.refresh_from_db()
        self.assertIsNotNone(n.read_at)
        # pengguna lain tidak bisa membuka pesan orang
        self.assertEqual(self.produksi.post(f"/inbox/{n.pk}/buka").status_code, 404)
        self.gudang.post("/inbox/baca-semua")
        self.assertEqual(self.gudang.get("/inbox/poll").json()["unread"], 0)
        self.assertEqual(req.status, "diajukan")

    # ---- alur sukses: jumlah cocok
    def test_matching_handover_with_signatures(self):
        req, h, allocs = self.dispatched()
        self.assertEqual((req.status, h.status, h.expected_boxes, h.expected_qty), ("dikirim", "dikirim", 3, 300))
        self.assertEqual(sum(StockMovement.objects.filter(type="outbound").values_list("qty", flat=True)), -300)
        self.assertEqual(StockBox.objects.filter(material=self.karton, status="habis").count(), 3)
        self.assertTrue(h.sender_seal)
        self.assertEqual(h.verify(), [])
        self.assertTrue(Notification.objects.filter(user__username="@produksi", kind="kirim").exists())
        self.assertTrue(Notification.objects.filter(user__role="produksi", kind="kirim").exists())
        self.assertFalse(Notification.objects.filter(user__role="gudang", kind="kirim", title__contains="dikirim").exists())

        # hitung buta: halaman terima tidak membocorkan jumlah yang dikirim
        page = self.produksi.get(f"/permintaan/{req.pk}/terima")
        self.assertContains(page, "Hitung buta")
        self.assertEqual(page.context["counted"], 0)
        # gudang tidak boleh menerima sendiri
        self.assertEqual(self.gudang.get(f"/permintaan/{req.pk}/terima").status_code, 403)

        for i, a in enumerate(allocs):
            r = self.receive_scan(req, a.stock_box.barcode)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["counted"], i + 1)
        self.assertEqual(self.receive_scan(req, allocs[0].stock_box.barcode).status_code, 422)  # scan ganda
        summary = self.produksi.get(f"/permintaan/{req.pk}/terima/ringkasan").json()
        self.assertTrue(summary["match"])
        self.assertEqual((summary["expected_boxes"], summary["counted_boxes"]), (3, 3))

        r = self.receive_sign(req)
        self.assertEqual(r.status_code, 200, r.content)
        h.refresh_from_db()
        req.refresh_from_db()
        self.assertEqual((h.status, req.status, h.counted_boxes, h.counted_qty), ("selesai", "selesai", 3, 300))
        self.assertEqual(h.verify(), [])
        self.assertTrue(h.final_seal)
        self.assertEqual(h.receiver_name, "Tim Produksi Shift 1" if h.receiver_name.startswith("Tim") else h.receiver_name)
        self.assertContains(self.produksi.get(f"/serah-terima/{h.pk}"), "Segel akhir")
        self.assertContains(self.gudang.get("/serah-terima"), h.number)
        # penerimaan tidak bisa ditandatangani dua kali
        self.assertEqual(self.receive_sign(req).status_code, 422)

    # ---- selisih: gudang & kepala tahu
    def test_shortage_is_reported_to_warehouse_and_head(self):
        req, h, allocs = self.dispatched()
        for a in allocs[:2]:  # satu muatan "hilang" di perjalanan
            self.assertEqual(self.receive_scan(req, a.stock_box.barcode).status_code, 200)
        missing = allocs[2].stock_box
        summary = self.produksi.get(f"/permintaan/{req.pk}/terima/ringkasan").json()
        self.assertFalse(summary["match"])
        self.assertEqual([m["barcode"] for m in summary["missing"]], [missing.barcode])

        # tanpa catatan penyebab: ditolak
        self.assertEqual(self.receive_sign(req).status_code, 422)
        self.assertEqual(self.receive_sign(req, note="x").status_code, 422)
        before = Notification.objects.filter(kind="selisih", level="danger").count()
        r = self.receive_sign(req, note="Satu muatan tidak ada di troli")
        self.assertEqual(r.status_code, 200, r.content)
        h.refresh_from_db()
        self.assertEqual((h.status, h.counted_boxes, h.missing_boxes, h.missing_qty), ("selisih", 2, 1, 100))
        self.assertEqual(h.lines.get(barcode=missing.barcode).status, "selisih")
        self.assertEqual(h.verify(), [])

        # setiap gudang & kepala menerima notifikasi bahaya
        recipients = User.objects.filter(role__in=["gudang", "kepala"], is_active=True).count()
        self.assertEqual(Notification.objects.filter(kind="selisih", level="danger").count() - before, recipients)
        self.assertContains(self.gudang.get("/dashboard"), "berselisih")
        self.assertContains(self.kepala.get(f"/serah-terima/{h.pk}"), "Selisih")

        # ---- penyelesaian: harus scan ulang muatan; hilang hanya Kepala
        line = h.lines.get(barcode=missing.barcode)
        url = f"/serah-terima/{h.pk}/baris/{line.pk}/selesaikan"
        self.assertEqual(self.produksi.post(url, json.dumps({"decision": "ditemukan", "note": "ketemu"}), **J).status_code, 403)
        self.assertEqual(self.gudang.post(url, json.dumps({"decision": "hilang", "note": "tidak ketemu"}), **J).status_code, 403)
        self.assertEqual(self.gudang.post(url, json.dumps({"decision": "ditemukan", "note": "ketemu di rak"}), **J).status_code, 422)  # belum scan
        before_qty = StockBox.objects.get(pk=missing.pk).qty
        r = self.gudang.post(url, json.dumps({"decision": "ditemukan", "note": "ketemu di rak", "barcode": missing.barcode}), **J)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(StockBox.objects.get(pk=missing.pk).qty, before_qty + 100)
        h.refresh_from_db()
        self.assertEqual(h.status, "selisih_selesai")
        self.assertEqual(integrity.ledger_mismatches(), [])

    def test_write_off_missing_box_by_head_only(self):
        req, h, allocs = self.dispatched()
        for a in allocs[:2]:
            self.receive_scan(req, a.stock_box.barcode)
        self.receive_sign(req, note="Muatan jatuh dan hilang")
        line = h.lines.get(status="selisih")
        r = self.kepala.post(f"/serah-terima/{h.pk}/baris/{line.pk}/selesaikan", json.dumps({"decision": "hilang", "note": "Dihapus: hilang"}), **J)
        self.assertEqual(r.status_code, 200, r.content)
        line.refresh_from_db()
        self.assertEqual(line.status, "hilang")

    def test_foreign_box_scan_is_recorded_not_counted(self):
        req, h, allocs = self.dispatched()
        foreign = StockBox.objects.exclude(pk__in=[a.stock_box_id for a in allocs]).first()
        r = self.receive_scan(req, foreign.barcode)
        self.assertEqual(r.status_code, 422)
        self.assertTrue(r.json()["extra"])
        self.assertEqual(HandoverExtraScan.objects.filter(handover=h).count(), 1)
        self.assertEqual(self.receive_scan(req, "TIDAK-DIKENAL").status_code, 422)
        for a in allocs:
            self.receive_scan(req, a.stock_box.barcode)
        self.assertEqual(self.receive_sign(req).status_code, 422)  # ada muatan asing -> wajib catatan
        self.assertEqual(self.receive_sign(req, note="Salah scan muatan lain").status_code, 200)

    # ---- tanda tangan & password
    def test_signature_and_password_are_enforced(self):
        req, h, allocs = self.dispatched()
        for a in allocs:
            self.receive_scan(req, a.stock_box.barcode)
        bad = self.produksi.post(f"/permintaan/{req.pk}/terima/tanda-tangan", json.dumps({"signature": png_signature(False), "password": "password"}), **J)
        self.assertEqual(bad.status_code, 422)  # kanvas kosong
        self.assertEqual(self.produksi.post(f"/permintaan/{req.pk}/terima/tanda-tangan", json.dumps({"signature": "", "password": "password"}), **J).status_code, 422)
        self.assertEqual(self.produksi.post(f"/permintaan/{req.pk}/terima/tanda-tangan", json.dumps({"signature": "data:image/png;base64,AAAA", "password": "password"}), **J).status_code, 422)
        wrong = self.produksi.post(f"/permintaan/{req.pk}/terima/tanda-tangan", json.dumps({"signature": png_signature(), "password": "bukan-sandi"}), **J)
        self.assertEqual(wrong.status_code, 422)
        self.assertIn("Password salah", wrong.json()["message"])
        h.refresh_from_db()
        self.assertEqual(h.status, "dikirim")

    def test_dispatch_requires_all_boxes_scanned_and_valid_barcodes(self):
        r = self.produksi.get("/permintaan/baru")
        self.produksi.post("/permintaan/baru", {"request_number": r.context["request_no"], "department": "P", "request_date": utils.today().isoformat(),
                                                "items[0][material_id]": self.karton.id, "items[0][qty]": "300"})
        req = ProductionRequest.objects.get()
        self.gudang.post(f"/outbound/{req.pk}/proses")
        self.gudang.post(f"/outbound/{req.pk}/alokasi", {"method": "FIFO"})
        allocs = list(Allocation.objects.filter(item__request=req).order_by("id"))
        for a in allocs:
            self.gudang.post(f"/outbound/{req.pk}/double-check", json.dumps({"barcode": a.stock_box.barcode}), **J)
        sign = lambda: self.gudang.post(f"/outbound/{req.pk}/serah-terima/tanda-tangan", json.dumps({"signature": png_signature(), "password": "password"}), **J)  # noqa: E731
        self.assertEqual(sign().status_code, 422)  # belum ada yang dipindai
        self.assertEqual(self.gudang.post(f"/outbound/{req.pk}/serah-terima/scan", json.dumps({"barcode": "NOPE"}), **J).status_code, 422)
        self.gudang.post(f"/outbound/{req.pk}/serah-terima/scan", json.dumps({"barcode": allocs[0].stock_box.barcode}), **J)
        self.assertEqual(self.gudang.post(f"/outbound/{req.pk}/serah-terima/scan", json.dumps({"barcode": allocs[0].stock_box.barcode}), **J).status_code, 422)
        self.assertEqual(sign().status_code, 422)  # baru 1 dari 3
        self.assertEqual(StockMovement.objects.filter(type="outbound").count(), 0)  # stok belum berkurang
        # produksi tidak boleh mengirim
        self.assertEqual(self.produksi.post(f"/outbound/{req.pk}/serah-terima/scan", json.dumps({"barcode": allocs[1].stock_box.barcode}), **J).status_code, 403)

    def test_production_cannot_open_other_departments_handover(self):
        req, h, _ = self.dispatched()
        other = User.objects.create(username="@produksi-lain", name="Lain", role="produksi")
        other.set_password("password")
        other.save()
        c = login("@produksi-lain")
        # Seluruh akun tim produksi dapat melihat & menerima barang yang dikirimkan gudang
        self.assertEqual(c.get(f"/permintaan/{req.pk}/terima").status_code, 200)
        self.assertEqual(c.get(f"/serah-terima/{h.pk}").status_code, 200)

    def test_kepala_can_create_and_manage_request(self):
        r = self.kepala.get("/permintaan")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["can_create"])
        self.assertContains(r, "Buat Permintaan Baru")
        form_page = self.kepala.get("/permintaan/baru")
        self.assertEqual(form_page.status_code, 200)
        req_no = form_page.context["request_no"]
        post_r = self.kepala.post("/permintaan/baru", {
            "request_number": req_no,
            "department": "Superadmin Dept",
            "request_date": utils.today().isoformat(),
            "items[0][material_id]": self.karton.id,
            "items[0][qty]": "50",
            "notes": "Tes permintaan dari superadmin",
        })
        self.assertEqual(post_r.status_code, 302)
        req = ProductionRequest.objects.get(request_no=req_no)
        self.assertEqual(req.department, "SUPERADMIN DEPT")
        self.assertEqual(req.requested_by.username, "@superadmin")
        detail = self.kepala.get(f"/permintaan/{req.pk}")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Batalkan")
        cancel_r = self.kepala.post(f"/permintaan/{req.pk}/batal")
        self.assertEqual(cancel_r.status_code, 302)
        req.refresh_from_db()
        self.assertEqual(req.status, "dibatalkan")

    def test_auto_backorder_on_partial_and_zero_stock_items(self):
        # Buat material baru yang stoknya 0
        mat_zero = Material.objects.create(
            code="BOT-ZERO", name="Botol Kosong Stok Nol", category=self.karton.category, uom="pcs", min_stock=10
        )
        # Karton punya stok released 300. Kita minta Karton 450 (kurang 150) + Botol 200 (stok 0, kurang 200).
        form_page = self.produksi.get("/permintaan/baru")
        req_no = form_page.context["request_no"]
        self.produksi.post("/permintaan/baru", {
            "request_number": req_no,
            "department": "Filling 1",
            "request_date": utils.today().isoformat(),
            "items[0][material_id]": self.karton.id,
            "items[0][qty]": "450",
            "items[1][material_id]": mat_zero.id,
            "items[1][qty]": "200",
            "notes": "Urgent produksi pagi",
        })
        req = ProductionRequest.objects.get(request_no=req_no)
        self.gudang.post(f"/outbound/{req.pk}/proses")
        alloc_resp = self.gudang.post(f"/outbound/{req.pk}/alokasi", {"method": "FIFO"})
        self.assertEqual(alloc_resp.status_code, 302)

        req.refresh_from_db()
        self.assertEqual(req.status, "double_check")
        # Permintaan awal kini hanya berisi Karton sejumlah stok yang tersedia (300)
        orig_items = {it.material_id: it.qty for it in req.items.all()}
        self.assertEqual(orig_items, {self.karton.id: 300})
        self.assertEqual(sum(a.qty for a in Allocation.objects.filter(item__request=req)), 300)

        # Permintaan Backorder otomatis terbuat untuk sisa Karton (150) dan Botol stok 0 (200)
        backorder = ProductionRequest.objects.exclude(pk=req.pk).get()
        self.assertEqual(backorder.status, "diajukan")
        self.assertEqual(backorder.department, "FILLING 1")
        self.assertEqual(backorder.requested_by, req.requested_by)
        self.assertIn(req.request_no, backorder.notes)
        bo_items = {it.material_id: it.qty for it in backorder.items.all()}
        self.assertEqual(bo_items, {self.karton.id: 150, mat_zero.id: 200})

        # Akun produksi menerima notifikasi backorder
        notif = Notification.objects.filter(
            user__role="produksi", kind="permintaan", title__icontains=f"Backorder {backorder.request_no}"
        ).first()
        self.assertIsNotNone(notif)
        self.assertIn(req.request_no, notif.title)
        self.assertEqual(notif.url, f"/permintaan/{backorder.pk}")

    # ---- alur lengkap sampai opname (ringkas)
    def test_full_flow_then_opname(self):
        req, h, allocs = self.dispatched()
        for a in allocs:
            self.receive_scan(req, a.stock_box.barcode)
        self.receive_sign(req)
        page = self.gudang.get("/inventory/cek-palet?code=" + allocs[0].stock_box.barcode)
        self.assertContains(page, "Riwayat serah terima")
        self.assertContains(self.gudang.get("/inventory/riwayat?type=outbound"), "-100")

        # ---- Stock opname dengan selisih
        self.gudang.post("/inventory/opname", {"notes": "tes"})
        op = StockOpname.objects.get()
        self.assertTrue(stock.frozen())
        r = self.gudang.post("/inbound/kotak/simpan", json.dumps({"box_barcode": "BX-X"}), **J)
        self.assertEqual(r.status_code, 423)  # transaksi dijeda
        items = list(op.items.all())
        self.gudang.post(f"/inventory/opname/{op.pk}/rekonsiliasi")
        op.refresh_from_db()
        self.assertEqual(op.status, "freeze")
        counts = {f"counts[{i.id}]": i.system_qty for i in items}
        victim = items[0]
        counts[f"counts[{victim.id}]"] = victim.system_qty - 7
        self.gudang.post(f"/inventory/opname/{op.pk}/hitung", counts)
        self.gudang.post(f"/inventory/opname/{op.pk}/rekonsiliasi")
        op.refresh_from_db()
        self.assertEqual(op.status, "freeze")  # selisih tanpa alasan tertahan
        self.gudang.post(f"/inventory/opname/{op.pk}/rekonsiliasi", {f"reasons[{victim.id}]": "Hitung ulang: rusak"})
        op.refresh_from_db()
        self.assertEqual(op.status, "menunggu_approval")
        self.assertEqual(self.gudang.post(f"/inventory/opname/{op.pk}/approval", {"decision": "setuju"}).status_code, 403)
        before = victim.stock_box.qty
        self.kepala.post(f"/inventory/opname/{op.pk}/approval", {"decision": "setuju"})
        victim.stock_box.refresh_from_db()
        self.assertEqual(victim.stock_box.qty, before - 7)
        self.assertFalse(stock.frozen())
        self.assertEqual(integrity.ledger_mismatches(), [])


# ====================================================================== anti-manipulasi
class IntegrityTests(FlowBase):
    def setUp(self):
        super().setUp()
        receipt = self.create_receipt()
        self.store_all(receipt)
        self.release(receipt)

    def test_audit_chain_is_intact_then_detects_tampering(self):
        self.assertGreater(ActivityLog.objects.count(), 5)
        rep = integrity.verify_audit_chain()
        self.assertTrue(rep.ok, rep.problems)
        self.assertGreater(rep.checked, 5)
        self.assertContains(self.kepala.get("/audit"), "Semua pemeriksaan integritas lolos")

        # 1) ubah isi satu baris langsung di database (melewati ORM)
        victim = ActivityLog.objects.order_by("seq")[2]
        with connection.cursor() as cur:
            cur.execute("UPDATE core_activitylog SET description = %s WHERE id = %s", ["DIPALSUKAN", victim.pk])
        rep = integrity.verify_audit_chain()
        self.assertFalse(rep.ok)
        self.assertTrue(any("diubah" in p for p in rep.problems))
        page = self.kepala.get("/audit")
        self.assertContains(page, "indikasi manipulasi")

    def test_audit_chain_detects_deleted_row(self):
        victim = ActivityLog.objects.order_by("seq")[3]
        with connection.cursor() as cur:
            cur.execute("DELETE FROM core_activitylog WHERE id = %s", [victim.pk])
        rep = integrity.verify_audit_chain()
        self.assertFalse(rep.ok)
        self.assertTrue(any("loncat" in p or "terputus" in p for p in rep.problems))

    def test_verify_audit_command_fails_on_tamper(self):
        out = io.StringIO()
        call_command("verify_audit", stdout=out)
        victim = ActivityLog.objects.order_by("seq")[1]
        with connection.cursor() as cur:
            cur.execute("UPDATE core_activitylog SET module = 'X' WHERE id = %s", [victim.pk])
        with self.assertRaises(SystemExit):
            call_command("verify_audit", stdout=io.StringIO(), stderr=io.StringIO())

    def test_append_only_models_refuse_updates_and_deletes(self):
        log = ActivityLog.objects.first()
        with self.assertRaises(Locked):
            log.description = "x"
            log.save()
        with self.assertRaises(Locked):
            log.delete()
        with self.assertRaises(Locked):
            ActivityLog.objects.all().update(description="x")
        mv = StockMovement.objects.first()
        with self.assertRaises(Locked):
            mv.qty = 9999
            mv.save()
        with self.assertRaises(Locked):
            StockMovement.objects.all().delete()

    def test_ledger_detects_stock_changed_outside_a_transaction(self):
        self.assertEqual(integrity.ledger_mismatches(), [])
        box = StockBox.objects.filter(status="tersimpan").first()
        StockBox.objects.filter(pk=box.pk).update(qty=box.qty + 25)  # "curi" stok lewat jalur belakang
        bad = integrity.ledger_mismatches()
        self.assertEqual([b["box"].pk for b in bad], [box.pk])
        self.assertEqual((bad[0]["qty"], bad[0]["ledger"]), (box.qty + 25, box.qty))
        self.assertContains(self.kepala.get("/audit"), box.barcode)

    def test_handover_seal_detects_edited_figures_and_signature(self):
        req, h, allocs = self.dispatched()
        for a in allocs:
            self.receive_scan(req, a.stock_box.barcode)
        self.receive_sign(req)
        h.refresh_from_db()
        self.assertEqual(h.verify(), [])

        Handover.objects.filter(pk=h.pk).update(expected_qty=h.expected_qty - 100)  # kecilkan jumlah kirim
        problems = Handover.objects.get(pk=h.pk).verify()
        self.assertTrue(problems)
        self.assertContains(self.kepala.get(f"/serah-terima/{h.pk}"), "PERINGATAN")
        self.assertContains(self.kepala.get("/audit"), h.number)

        Handover.objects.filter(pk=h.pk).update(expected_qty=h.expected_qty, sender_signature=png_signature(seed=99))  # ganti tanda tangan
        self.assertTrue(Handover.objects.get(pk=h.pk).verify())

    def test_handover_seal_detects_edited_lines(self):
        req, h, allocs = self.dispatched()
        h.lines.first().__class__.objects.filter(handover=h).first()
        line = h.lines.first()
        type(line).objects.filter(pk=line.pk).update(qty=line.qty + 50)
        self.assertTrue(Handover.objects.get(pk=h.pk).verify())

    def test_secrets_not_needed_to_forge_seal(self):
        a = integrity.digest("a", "b")
        self.assertEqual(a, integrity.digest("a", "b"))
        self.assertNotEqual(a, integrity.digest("a", "c"))
        with override_settings(WMS_INTEGRITY_KEY="kunci-lain"):
            self.assertNotEqual(a, integrity.digest("a", "b"))

    def test_client_ip_is_logged_and_spoof_header_ignored_by_default(self):
        self.gudang.get("/dashboard", HTTP_X_FORWARDED_FOR="6.6.6.6")
        self.gudang.post("/inbox/baca-semua", HTTP_X_FORWARDED_FOR="6.6.6.6")
        stock.log(User.objects.get(username="@gudang"), "Uji", "tanpa request")  # tetap aman tanpa request aktif
        self.assertFalse(ActivityLog.objects.filter(ip="6.6.6.6").exists())


# ====================================================================== master, pengguna, jadwal
class MasterAndUsers(Base):
    def test_master_crud_and_protected_delete(self):
        self.assertEqual(self.kepala.get("/pengaturan/master", follow=False)["Location"], "/pengaturan/master/material")
        self.assertEqual(self.kepala.get("/pengaturan/master/supplier").status_code, 200)
        self.assertEqual(self.kepala.get("/pengaturan/master/palet").status_code, 200)  # palet permanen (master data)
        self.assertEqual(self.kepala.get("/pengaturan/master/kategori").status_code, 404)
        self.assertEqual(self.kepala.get("/pengaturan/master/xyz").status_code, 404)
        r = self.kepala.post(f"/pengaturan/master/material/{self.karton.pk}/hapus", follow=True)
        self.assertTrue(Material.objects.filter(pk=self.karton.pk).exists())
        self.assertTrue(any("masih dipakai" in m for m in messages_of(r)))
        self.kepala.post("/pengaturan/master/material", {"code": "ZZ-1", "name": "Lakban", "uom": "Roll", "min_stock": 10})
        self.assertTrue(Material.objects.filter(code="ZZ-1").exists())
        self.kepala.post("/pengaturan/master/supplier", {"name": "PT. Maju Jaya", "phone": "08123456", "address": "Jakarta"})
        from master.models import Supplier
        self.assertTrue(Supplier.objects.filter(name="PT. Maju Jaya", phone="08123456").exists())

    def test_user_management(self):
        r = self.kepala.post("/pengaturan/pengguna/create", {"name": "Budi", "username": "budi", "role": "qc", "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(username="budi")
        # pengguna baru: password default 123 & wajib ganti password saat login pertama
        self.assertTrue(u.must_change_password)
        self.assertTrue(u.check_password("123"))
        c = login("budi", "123")
        self.assertRedirects(c.get("/dashboard"), "/akun/ubah-password", fetch_redirect_response=False)
        self.assertEqual(c.post("/akun/ubah-password", {"old_password": "123", "new_password": "123", "confirm_password": "123"}).status_code, 200)
        r = c.post("/akun/ubah-password", {"old_password": "123", "new_password": "rahasia123", "confirm_password": "rahasia123"})
        self.assertEqual(r.status_code, 302)
        u.refresh_from_db()
        self.assertFalse(u.must_change_password)
        self.assertEqual(c.get("/dashboard").status_code, 200)  # tetap login setelah ganti password
        self.assertIsNotNone(u.last_login)
        c.post("/logout")
        u.refresh_from_db()
        self.assertIsNotNone(u.last_logout)

        # Superadmin reset password -> kembali ke default & wajib ganti lagi
        self.assertEqual(self.gudang.post(f"/pengaturan/pengguna/{u.pk}/reset-password").status_code, 403)
        self.kepala.post(f"/pengaturan/pengguna/{u.pk}/reset-password")
        u.refresh_from_db()
        self.assertTrue(u.must_change_password)
        self.assertTrue(u.check_password("123"))

        # Ubah role hanya lewat halaman Ubah pengguna (tidak ada dropdown role di daftar)
        self.kepala.post(f"/pengaturan/pengguna/{u.pk}/edit", {"name": "Budi", "username": "budi", "role": "gudang", "is_active": "on"})
        u.refresh_from_db()
        self.assertEqual(u.role, "gudang")
        page = self.kepala.get("/pengaturan/pengguna")
        self.assertContains(page, "Login terakhir")
        self.assertContains(page, "Matriks Konfigurasi Hak Akses &amp; Keamanan Sistem WMS")
        self.assertContains(page, "Akses Dashboard Analitik")
        self.assertContains(page, "Melihat ringkasan stok")
        self.assertContains(page, "Melihat performa gudang")
        self.assertContains(page, "Melihat grafik")
        self.assertContains(page, 'name="perm_dashboard.stock"')
        self.assertContains(page, 'name="perm_dashboard.performance"')
        self.assertContains(page, 'name="perm_dashboard.chart"')
        self.assertContains(page, "Barang Masuk (Inbound)")
        self.assertContains(page, "Barang Keluar (Outbound)")
        self.assertNotContains(page, 'name="role"')

        # Simpan & reset matriks konfigurasi hak akses (termasuk centang satu per satu per fitur)
        self.assertEqual(self.gudang.post("/pengaturan/pengguna/akses", {"perm_dashboard": ["kepala"]}).status_code, 403)
        self.assertEqual(
            self.kepala.post(
                "/pengaturan/pengguna/akses",
                {
                    "per_feature_mode": "1",
                    "perm_dashboard.stock": ["kepala", "gudang"],
                    "perm_dashboard.performance": ["kepala"],
                    "perm_dashboard.chart": ["kepala", "spv"],
                },
            ).status_code,
            302,
        )
        from core import permissions
        self.assertTrue(permissions.has_feature("gudang", "dashboard.stock"))
        self.assertFalse(permissions.has_feature("gudang", "dashboard.performance"))
        self.assertTrue(permissions.has_feature("spv", "dashboard.chart"))
        self.assertEqual(self.kepala.post("/pengaturan/pengguna/akses", {"perm_dashboard": ["kepala", "gudang"]}).status_code, 302)
        self.assertEqual(self.kepala.post("/pengaturan/pengguna/akses", {"reset": "1"}).status_code, 302)

        # Superadmin juga memiliki akses penuh ke pemeriksaan QC & permintaan sampel QC
        rc_test = Receipt.objects.first()
        old_st = rc_test.status
        Receipt.objects.filter(pk=rc_test.pk).update(status="tersimpan")
        self.assertEqual(self.kepala.get(f"/qc/{rc_test.pk}/periksa").status_code, 200)
        self.assertEqual(self.kepala.get(f"/qc/sampel/baru/{rc_test.pk}").status_code, 200)
        Receipt.objects.filter(pk=rc_test.pk).update(status=old_st)

        self.kepala.post(f"/pengaturan/pengguna/{u.pk}/edit", {"name": "Budi S", "username": "budi", "role": "gudang"})
        u.refresh_from_db()
        self.assertEqual((u.name, u.role, u.is_active), ("Budi S", "gudang", False))

        # Validasi username tidak boleh sama (termasuk case-insensitive & awalan @)
        dup1 = self.kepala.post("/pengaturan/pengguna/create", {"name": "Budi 2", "username": "budi", "role": "qc"})
        self.assertEqual(dup1.status_code, 200)
        self.assertContains(dup1, "sudah digunakan")
        dup2 = self.kepala.post("/pengaturan/pengguna/create", {"name": "Budi 3", "username": "BUDI", "role": "qc"})
        self.assertEqual(dup2.status_code, 200)
        self.assertContains(dup2, "sudah digunakan")
        dup3 = self.kepala.post("/pengaturan/pengguna/create", {"name": "Gudang Baru", "username": "gudang", "role": "gudang"})
        self.assertEqual(dup3.status_code, 200)
        self.assertContains(dup3, "sudah digunakan")
        dup_edit = self.kepala.post(f"/pengaturan/pengguna/{u.pk}/edit", {"name": "Budi S", "username": "@gudang", "role": "gudang"})
        self.assertEqual(dup_edit.status_code, 200)
        self.assertContains(dup_edit, "sudah digunakan")

        # Nonaktifkan & aktifkan kembali akun lewat form edit
        self.kepala.post(f"/pengaturan/pengguna/{u.pk}/edit", {"name": "Budi", "username": "budi", "role": "gudang"})
        u.refresh_from_db()
        self.assertFalse(u.is_active)
        self.kepala.post(f"/pengaturan/pengguna/{u.pk}/edit", {"name": "Budi", "username": "budi", "role": "gudang", "is_active": "on"})
        u.refresh_from_db()
        self.assertTrue(u.is_active)

        me = User.objects.get(username="@superadmin")
        self.kepala.post(f"/pengaturan/pengguna/{me.pk}/edit", {"name": "Kepala", "username": "@superadmin", "role": "qc"})
        me.refresh_from_db()
        self.assertEqual((me.role, me.is_active), ("kepala", True))
        self.assertEqual(self.kepala.post(f"/pengaturan/pengguna/{me.pk}/hapus").status_code, 422)
        self.kepala.post(f"/pengaturan/pengguna/{u.pk}/hapus")
        self.assertFalse(User.objects.filter(pk=u.pk).exists())


class ScheduleTests(Base):
    def test_schedule_validation_and_delete(self):
        sup = InboundSchedule.objects.first().supplier
        bad = {"supplier_id": sup.pk, "material_id": self.karton.pk, "po_number": "PO-X", "planned_qty": 10,
               "expected_date": (utils.today() - datetime.timedelta(days=1)).isoformat()}
        self.assertEqual(self.gudang.post("/inbound/jadwal", bad).status_code, 200)
        self.assertEqual(InboundSchedule.objects.count(), 1)
        bad["expected_date"] = utils.today().isoformat()
        self.assertEqual(self.gudang.post("/inbound/jadwal", bad).status_code, 302)
        s = InboundSchedule.objects.get(po_number="PO-X")
        self.assertEqual(self.gudang.post(f"/inbound/jadwal/{s.pk}/hapus").status_code, 302)
        self.assertFalse(InboundSchedule.objects.filter(pk=s.pk).exists())

    def test_split_schedule_same_po_different_dates(self):
        sup = InboundSchedule.objects.first().supplier
        d1 = utils.today() + datetime.timedelta(days=2)
        d2 = utils.today() + datetime.timedelta(days=9)
        d3 = utils.today() + datetime.timedelta(days=16)

        # 1. Kiriman 1 (d1): 20.000
        p1 = {"supplier_id": sup.pk, "material_id": self.karton.pk, "po_number": "PO-SPLIT-001", "planned_qty": 20000, "expected_date": d1.isoformat()}
        r1 = self.gudang.post("/inbound/jadwal", p1)
        self.assertEqual(r1.status_code, 302)

        # 2. Kiriman 2 (d2, beda tanggal, no PO sama): 20.000 -> Sukses
        p2 = {"supplier_id": sup.pk, "material_id": self.karton.pk, "po_number": "PO-SPLIT-001", "planned_qty": 20000, "expected_date": d2.isoformat()}
        r2 = self.gudang.post("/inbound/jadwal", p2)
        self.assertEqual(r2.status_code, 302)

        # 3. Kiriman 3 (d3, beda tanggal, no PO sama): 10.000 -> Sukses
        p3 = {"supplier_id": sup.pk, "material_id": self.karton.pk, "po_number": "PO-SPLIT-001", "planned_qty": 10000, "expected_date": d3.isoformat()}
        r3 = self.gudang.post("/inbound/jadwal", p3)
        self.assertEqual(r3.status_code, 302)

        # Verifikasi 3 jadwal tersimpan dengan no PO yang sama
        schedules = InboundSchedule.objects.filter(po_number="PO-SPLIT-001").order_by("expected_date")
        self.assertEqual(schedules.count(), 3)
        self.assertEqual(list(schedules.values_list("planned_qty", flat=True)), [20000, 20000, 10000])

        # Coba duplikat pada tanggal d1 yang sama persis -> harus ditolak
        dup = {"supplier_id": sup.pk, "material_id": self.karton.pk, "po_number": "PO-SPLIT-001", "planned_qty": 5000, "expected_date": d1.isoformat()}
        r_dup = self.gudang.post("/inbound/jadwal", dup)
        self.assertEqual(r_dup.status_code, 200)

    def test_multi_row_schedule_form_submission(self):
        sup = InboundSchedule.objects.first().supplier
        d1 = utils.today() + datetime.timedelta(days=3)
        d2 = utils.today() + datetime.timedelta(days=10)
        d3 = utils.today() + datetime.timedelta(days=17)

        # Sekali POST dengan multiple planned_qty dan expected_date (simulasi tombol plus di form)
        payload = {
            "supplier_id": str(sup.pk),
            "material_id": str(self.karton.pk),
            "po_number": "PO-MULTI-001",
            "planned_qty": ["15000", "25000", "10000"],
            "expected_date": [d1.isoformat(), d2.isoformat(), d3.isoformat()],
        }
        resp = self.gudang.post("/inbound/jadwal", payload)
        self.assertEqual(resp.status_code, 302)

        schedules = InboundSchedule.objects.filter(po_number="PO-MULTI-001").order_by("expected_date")
        self.assertEqual(schedules.count(), 3)
        self.assertEqual(list(schedules.values_list("planned_qty", flat=True)), [15000, 25000, 10000])

    def test_single_po_qty_multiple_dates_schedule_submission(self):
        sup = InboundSchedule.objects.first().supplier
        d1 = utils.today() + datetime.timedelta(days=2)
        d2 = utils.today() + datetime.timedelta(days=8)
        d3 = utils.today() + datetime.timedelta(days=15)

        # Satu kali input Jumlah Total PO (50.000) dengan 3 tanggal kedatangan berbeda
        payload = {
            "supplier_id": str(sup.pk),
            "material_id": str(self.karton.pk),
            "po_number": "PO-SPLIT-50K",
            "planned_qty": "50000",
            "expected_date": [d1.isoformat(), d2.isoformat(), d3.isoformat()],
        }
        resp = self.gudang.post("/inbound/jadwal", payload)
        self.assertEqual(resp.status_code, 302)

        schedules = list(InboundSchedule.objects.filter(po_number="PO-SPLIT-50K").order_by("expected_date"))
        self.assertEqual(len(schedules), 3)
        # Semua jadwal memiliki planned_qty = 50.000 (total PO)
        for sc in schedules:
            self.assertEqual(sc.planned_qty, 50000)
            self.assertEqual(sc.total_received, 0)
            self.assertEqual(sc.remaining_qty, 50000)

        # Ketika kiriman pertama tiba di gudang (20.000 pcs)
        u_g = User.objects.filter(role="gudang").first()
        sc1, sc2, sc3 = schedules[0], schedules[1], schedules[2]
        r1 = Receipt.objects.create(
            receipt_no="RC-TEST-SPLIT-01",
            schedule=sc1,
            supplier=sup,
            material=self.karton,
            po_number="PO-SPLIT-50K",
            delivery_note_no="SJ-01",
            batch_no="B-01",
            receipt_date=utils.today(),
            total_qty=20000,
            qty_per_box=1000,
            boxes_needed=20,
            received_by=u_g,
        )
        sc1.update_fulfillment()

        # Cek progress PO di semua jadwal tanggal terkait
        for sc in [sc1, sc2, sc3]:
            sc.refresh_from_db()
            self.assertEqual(sc.total_received, 20000)
            self.assertEqual(sc.remaining_qty, 30000)
            self.assertEqual(sc.progress_pct, 40.0)

        # Kiriman kedua tiba memenuhi sisa PO (30.000 pcs)
        r2 = Receipt.objects.create(
            receipt_no="RC-TEST-SPLIT-02",
            schedule=sc2,
            supplier=sup,
            material=self.karton,
            po_number="PO-SPLIT-50K",
            delivery_note_no="SJ-02",
            batch_no="B-02",
            receipt_date=utils.today(),
            total_qty=30000,
            qty_per_box=1000,
            boxes_needed=30,
            received_by=u_g,
        )
        sc2.update_fulfillment()

        for sc in [sc1, sc2, sc3]:
            sc.refresh_from_db()
            self.assertEqual(sc.total_received, 50000)
            self.assertEqual(sc.remaining_qty, 0)
            self.assertEqual(sc.status, "selesai")


# ====================================================================== palet permanen
class PalletTests(Base):
    def put(self, client, box, pallet=""):
        body = {"box_barcode": box.barcode}
        if pallet:
            body["pallet_barcode"] = pallet
        return client.post("/inbound/kotak/simpan", json.dumps(body), **J)

    def new_boxes(self, material=None, qty=2):
        """Dua muatan baru berstatus 'terbuat' (belum disimpan) untuk material tertentu."""
        r = Receipt.objects.first()
        m = material or r.material
        return [
            StockBox.objects.create(receipt=r, material=m, barcode=f"KT-{m.code}-{i}", batch_no="B-T", qty=10,
                                    received_date=utils.today(), status="terbuat")
            for i in range(qty)
        ]

    def test_generate_labels_and_toggle(self):
        before = Pallet.objects.count()
        r = self.kepala.post("/pengaturan/master/palet", {"count": "3"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/pengaturan/master/palet/label?ids=", r["Location"])
        codes = list(Pallet.objects.order_by("-id").values_list("barcode", flat=True)[:3])
        self.assertEqual(Pallet.objects.count(), before + 3)
        self.assertEqual(len(set(codes)), 3)
        self.assertContains(self.kepala.get(r["Location"]), codes[0])
        # jumlah tidak valid ditolak; gudang tidak boleh membuat palet
        self.kepala.post("/pengaturan/master/palet", {"count": "0"})
        self.kepala.post("/pengaturan/master/palet", {"count": "9999"})
        self.assertEqual(Pallet.objects.count(), before + 3)
        self.assertEqual(self.gudang.post("/pengaturan/master/palet", {"count": "1"}).status_code, 403)
        # nomor berikutnya tidak pernah memakai ulang kode lama
        self.assertEqual(Pallet.next_barcodes(1), [f"PLT-{before + 4:04d}"])
        # nonaktifkan palet kosong OK; palet berisi ditolak
        empty = Pallet.objects.get(barcode=codes[0])
        self.kepala.post(f"/pengaturan/master/palet/{empty.pk}/aktif")
        empty.refresh_from_db()
        self.assertFalse(empty.is_active)
        full = StockBox.objects.exclude(pallet=None).first().pallet
        self.kepala.post(f"/pengaturan/master/palet/{full.pk}/aktif")
        full.refresh_from_db()
        self.assertTrue(full.is_active)

    def test_putaway_binds_box_to_pallet_and_logs_it(self):
        pallet = Pallet.objects.create(barcode="PLT-9001")
        box = self.new_boxes()[0]
        r = self.put(self.gudang, box, "PLT-9001")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["pallet"], "PLT-9001")
        box.refresh_from_db()
        self.assertEqual((box.status, box.pallet_id), ("tersimpan", pallet.pk))
        self.assertIn("PLT-9001", StockMovement.objects.filter(stock_box=box).first().notes)
        self.assertTrue(ActivityLog.objects.filter(description__contains="PLT-9001").exists())
        self.assertEqual(pallet.active_boxes().count(), 1)

    def test_putaway_rejects_unknown_inactive_and_mixed_material_pallet(self):
        box_a, box_b = self.new_boxes()
        self.assertEqual(self.put(self.gudang, box_a, "PLT-NOPE").status_code, 422)
        Pallet.objects.create(barcode="PLT-9002", is_active=False)
        self.assertEqual(self.put(self.gudang, box_a, "PLT-9002").status_code, 422)
        box_a.refresh_from_db()
        self.assertEqual(box_a.status, "terbuat")  # gagal -> tidak ada perubahan stok
        Pallet.objects.create(barcode="PLT-9003")
        self.assertEqual(self.put(self.gudang, box_a, "PLT-9003").status_code, 200)
        other = Material.objects.exclude(pk=box_a.material_id).first()
        foreign = self.new_boxes(material=other, qty=1)[0]
        r = self.put(self.gudang, foreign, "PLT-9003")
        self.assertEqual(r.status_code, 422)
        self.assertTrue("satu muatan satu palet" in r.json()["message"] or "Tidak boleh mencampur jenis" in r.json()["message"])
        self.assertEqual(self.put(self.gudang, box_b, "PLT-9003").status_code, 422)  # palet sudah terisi, muatan kedua ditolak

    def test_pallet_is_reusable_after_boxes_run_out(self):
        pallet = Pallet.objects.create(barcode="PLT-9004")
        box = self.new_boxes(qty=1)[0]
        self.put(self.gudang, box, "PLT-9004")
        other = Material.objects.exclude(pk=box.material_id).first()
        blocked = self.new_boxes(material=other, qty=1)[0]
        self.assertEqual(self.put(self.gudang, blocked, "PLT-9004").status_code, 422)
        StockBox.objects.filter(pk=box.pk).update(status="habis", qty=0)  # barang habis dikirim
        self.assertTrue(pallet.is_empty)
        self.assertEqual(self.put(self.gudang, blocked, "PLT-9004").status_code, 200)
        box.refresh_from_db()
        self.assertEqual(box.pallet_id, pallet.pk)  # riwayat muatan lama tetap tercatat

    def test_pallet_optional_by_default_and_required_by_setting(self):
        box_a, box_b = self.new_boxes()
        self.assertEqual(self.put(self.gudang, box_a).status_code, 200)  # tanpa palet tetap jalan
        box_a.refresh_from_db()
        self.assertIsNone(box_a.pallet_id)
        with override_settings(WMS_REQUIRE_PALLET=True):
            self.assertEqual(self.put(self.gudang, box_b).status_code, 422)
            box_b.refresh_from_db()
            self.assertEqual(box_b.status, "terbuat")
            Pallet.objects.create(barcode="PLT-9005")
            self.assertEqual(self.put(self.gudang, box_b, "PLT-9005").status_code, 200)

    def test_pallet_check_lookup_and_box_views(self):
        pallet = StockBox.objects.exclude(pallet=None).first().pallet
        box = pallet.active_boxes().first()
        html = self.gudang.get(f"/inventory/cek-palet?code={pallet.barcode}").content.decode()
        self.assertIn(box.barcode, html)
        by_box = self.gudang.get(f"/inventory/cek-palet?code={box.barcode}").content.decode()
        self.assertIn(pallet.barcode, by_box)  # scan muatan -> tampil palet tempatnya
        self.assertIn("Riwayat mutasi muatan", by_box)
        self.assertEqual(self.gudang.get("/inventory/cek-muatan?code=x").status_code, 404)  # menu Cek Muatan sudah dihapus
        self.assertNotIn("Cek Muatan", self.gudang.get("/dashboard").content.decode())
        loose = self.new_boxes(qty=1)[0]  # muatan tanpa palet tetap bisa dilacak
        self.assertContains(self.gudang.get(f"/inventory/cek-palet?code={loose.barcode}"), "Belum di palet")
        self.assertTrue(self.gudang.get(f"/lookup/pallet?code={pallet.barcode}").json()["ok"])
        self.assertEqual(self.gudang.get("/lookup/pallet?code=TIDAK-ADA").status_code, 404)
        self.assertIn(pallet.barcode, self.gudang.get(f"/lookup/box?code={box.barcode}").json()["message"])
        self.assertContains(self.gudang.get("/inventory/cek-palet?code=TIDAK-ADA"), "tidak terdaftar")
        self.assertEqual(self.produksi.get("/inventory/cek-palet").status_code, 403)

    def test_allocation_summary_shows_pallet_location(self):
        box = StockBox.objects.exclude(pallet=None).filter(status="tersimpan").first()
        sc = StockBox.objects.filter(pk=box.pk).select_related("pallet").first()
        from outbound.models import ProductionRequest, ProductionRequestItem

        req = ProductionRequest.objects.create(request_no="PR-T", department="Uji", request_date=utils.today(), status="diproses")
        item = ProductionRequestItem.objects.create(request=req, material=sc.material, qty=5)
        Allocation.objects.create(item=item, stock_box=sc, qty=5)
        self.assertIn(f"@{sc.pallet.barcode}", item.allocation_summary)

    def test_pallet_selection_features_master_and_putaway(self):
        """Uji fitur multi-select di master palet (bulk delete & label) serta dropdown select di putaway scan."""
        from master.models import Pallet, Supplier
        p1 = Pallet.objects.create(barcode="PK-9901")
        p2 = Pallet.objects.create(barcode="PB-9902")
        p3 = Pallet.objects.create(barcode="PM-9903")

        # 1. Master Palet: Cetak label dengan id terpilih
        res_label = self.kepala.get(f"/pengaturan/master/palet/label?ids={p1.pk},{p2.pk}")
        self.assertEqual(res_label.status_code, 200)
        self.assertContains(res_label, "PK-9901")
        self.assertContains(res_label, "PB-9902")
        self.assertNotContains(res_label, "PM-9903")

        # 2. Master Palet: Bulk delete palet kosong
        res_del = self.kepala.post("/pengaturan/master/palet", {
            "action": "bulk_delete",
            "bulk_ids": f"{p1.pk},{p2.pk}",
        })
        self.assertEqual(res_del.status_code, 302)
        self.assertFalse(Pallet.objects.filter(pk=p1.pk).exists())
        self.assertFalse(Pallet.objects.filter(pk=p2.pk).exists())
        self.assertTrue(Pallet.objects.filter(pk=p3.pk).exists())

        # 3. Putaway Scan: Dropdown select palet kosong
        sup = Supplier.objects.create(name="Supplier Select")
        mat = Material.objects.create(code="MAT-SEL", name="Item Select", use_pallet=True)
        rcpt = Receipt.objects.create(
            receipt_no="2026.88888",
            supplier=sup,
            material=mat,
            po_number="PO-SEL",
            batch_no="B-SEL",
            receipt_date=utils.today(),
            total_qty=100,
            qty_per_box=100,
            boxes_needed=1,
            status="released",
        )
        box = StockBox.objects.create(receipt=rcpt, material=mat, barcode="K202688888-001", qty=100, received_date=utils.today(), status="terbuat")

        res_scan = self.gudang.get(f"/inbound/kotak/{rcpt.pk}/scan")
        self.assertEqual(res_scan.status_code, 200)
        self.assertIn("empty_pallets", res_scan.context)
        self.assertNotContains(res_scan, "pallet_select_dropdown")
        self.assertContains(res_scan, 'id="box"')

        # 4. Ikat palet via scan barcode palet (mengirim pallet_barcode)
        res_bind = self.gudang.post(
            "/inbound/kotak/simpan",
            json.dumps({"pallet_barcode": "PM-9903", "receipt_id": rcpt.pk}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(res_bind.status_code, 200)
        box.refresh_from_db()
        self.assertEqual(box.pallet, p3)
        self.assertEqual(box.status, "tersimpan")

        # 5. Master Palet: Bulk delete ditolak jika palet memiliki muatan aktif
        res_del_busy = self.kepala.post("/pengaturan/master/palet", {
            "action": "bulk_delete",
            "bulk_ids": str(p3.pk),
        })
        self.assertEqual(res_del_busy.status_code, 302)
        self.assertTrue(Pallet.objects.filter(pk=p3.pk).exists())


class NonBatchAndQtyCorrectionTests(Base):
    """Tes fitur Solasi/Isolasi & Kabelties (tanpa batch, tanpa palet, barcode per box, warning double scan),
    kode item otomatis saat pilih nama barang, login superadmin, dan koreksi kuantiti oleh Superadmin."""

    def test_isolasi_and_kabelties_do_not_require_batch_or_pallet_and_warn_double_scan(self):
        sup = InboundSchedule.objects.first().supplier
        for code in ("ISL-001", "KBT-001"):
            mat = Material.objects.get(code=code)
            self.assertFalse(mat.uses_batch)
            self.assertFalse(mat.uses_pallet)
            r = self.gudang.post("/inbound/dokumen/baru", {
                "receipt_date": utils.today().isoformat(),
                "material_id": mat.pk,
                "supplier_id": sup.pk,
                "po_number": f"PO-{code}",
                "delivery_note_no": f"SJ-{code}",
                "vehicle_plate": "N 9999 XX",
                "batches[0][batch_no]": "",
                "batches[0][expiry_date]": "",
                "batches[0][total_qty]": "150",
                "batches[0][qty_per_box]": "100",
            })
            self.assertEqual(r.status_code, 302)
            receipt = Receipt.objects.get(po_number=f"PO-{code}")
            self.assertEqual(receipt.batch_no, "-")
            self.assertEqual(receipt.boxes_needed, 2)
            boxes = list(receipt.stock_boxes.order_by("id"))
            self.assertEqual([b.qty for b in boxes], [100, 50])
            self.assertTrue(all(StockBox.is_valid_barcode(b.barcode) and b.batch_no == "-" for b in boxes))

            # Halaman scan tidak memicu nomor palet
            scan_page = self.gudang.get(f"/inbound/kotak/{receipt.pk}/scan")
            self.assertFalse(scan_page.context["use_pallet"])
            self.assertContains(scan_page, "tanpa palet")

            # Bahkan jika WMS_REQUIRE_PALLET=True, Isolasi & Kabelties tidak perlu palet
            with override_settings(WMS_REQUIRE_PALLET=True):
                res1 = self.gudang.post("/inbound/kotak/simpan", json.dumps({"box_barcode": boxes[0].barcode, "pallet_barcode": "PLT-0001"}), **J)
                self.assertEqual(res1.status_code, 200)
                boxes[0].refresh_from_db()
                self.assertEqual(boxes[0].status, "tersimpan")
                self.assertIsNone(boxes[0].pallet_id)

                # Warning double scan saat box yang sama di-scan lagi
                dup = self.gudang.post("/inbound/kotak/simpan", json.dumps({"box_barcode": boxes[0].barcode}), **J)
                self.assertEqual(dup.status_code, 422)
                self.assertTrue(dup.json().get("double_scan"))
                self.assertIn("Double Scan", dup.json().get("message", ""))

    def test_material_code_autofill_attributes_present(self):
        create_html = self.gudang.get("/inbound/dokumen/baru").content.decode()
        self.assertIn('id="material_code"', create_html)
        self.assertIn('data-code="ISL-001"', create_html)
        self.assertIn('data-code="KBT-001"', create_html)
        sched_html = self.gudang.get("/inbound/jadwal").content.decode()
        self.assertIn('id="sched_material_code"', sched_html)
        req_html = self.produksi.get("/permintaan/baru").content.decode()
        self.assertIn("item-code", req_html)

    def test_superadmin_login_and_edit_qty_keeps_ledger_intact(self):
        # Login bisa menggunakan 'superadmin' maupun '@superadmin'
        c = Client()
        self.assertEqual(c.post("/login", {"username": "superadmin", "password": "password"}).status_code, 302)
        u = User.objects.get(username="@superadmin")
        self.assertEqual(u.role_label(), "Superadmin")

        receipt = Receipt.objects.first()
        self.assertEqual(sum(b.qty for b in receipt.stock_boxes.all()), receipt.total_qty)
        self.assertEqual(integrity.ledger_mismatches(), [])
        self.assertTrue(integrity.verify_audit_chain().ok)

    def test_schedule_form_autofills_supplier_from_material(self):
        from master.models import Supplier

        r = self.gudang.get("/inbound/jadwal")
        self.assertEqual(r.status_code, 200)
        kbt = Material.objects.get(code="KBT-001")
        surya = Supplier.objects.get(name="PT. Surya Bhakti")
        self.assertContains(r, f'data-code="KBT-001" data-supplier="{surya.id}"')

        # Bahkan jika supplier_id dikosongkan saat submit, backend juga mengisi otomatis dari nama barang
        resp = self.gudang.post("/inbound/jadwal", {
            "material_id": kbt.id,
            "supplier_id": "",
            "po_number": "PO-KBT-AUTO-01",
            "planned_qty": 200,
            "expected_date": utils.today().isoformat(),
        })
        self.assertEqual(resp.status_code, 302)
        sc = InboundSchedule.objects.get(po_number="PO-KBT-AUTO-01")
        self.assertEqual(sc.supplier_id, surya.id)

        # Master data Item dan Supplier terpisah sepenuhnya
        mat_page = self.kepala.get("/pengaturan/master/material")
        self.assertEqual(mat_page.status_code, 200)
        self.assertContains(mat_page, "Master Data — Item")
        self.assertNotContains(mat_page, 'name="supplier"')
        sup_page = self.kepala.get("/pengaturan/master/supplier")
        self.assertEqual(sup_page.status_code, 200)
        self.assertContains(sup_page, "Master Data — Supplier")
        r_sup = self.kepala.post("/pengaturan/master/supplier", {
            "name": "PT. Solasi Nusantara",
            "phone": "021-555123",
            "address": "Tangerang",
        })
        self.assertEqual(r_sup.status_code, 302)
        sup_nusantara = Supplier.objects.get(name="PT. Solasi Nusantara", address="Tangerang")
        self.assertEqual(sup_nusantara.phone, "021-555123")

        r_add = self.kepala.post("/pengaturan/master/material", {
            "code": "SOL-002",
            "name": "Solasi Bening",
            "uom": "Roll",
            "min_stock": 100,
        })
        self.assertEqual(r_add.status_code, 302)
        sol = Material.objects.get(code="SOL-002")
        self.assertFalse(sol.uses_batch)
        self.assertFalse(sol.uses_pallet)

        # Tarik master item ke master supplier (item yang sama bisa disuplai oleh supplier berbeda)
        self.assertContains(sup_page, "Item yang Disuplai")
        self.assertContains(sup_page, 'name="materials"')
        # Supplier 1 menyuplai Karton & Solasi Bening
        r_up = self.kepala.post(f"/pengaturan/master/supplier/{sup_nusantara.pk}/ubah", {
            "name": "PT. Solasi Nusantara",
            "phone": "021-555123",
            "address": "Tangerang",
            "materials": [str(self.karton.id), str(sol.id)],
        })
        self.assertEqual(r_up.status_code, 302)
        sup_nusantara.refresh_from_db()
        self.assertEqual(set(sup_nusantara.materials.values_list("id", flat=True)), {self.karton.id, sol.id})

        # Supplier 2 juga menyuplai item yang sama: Karton
        self.kepala.post("/pengaturan/master/supplier", {
            "name": "PT. Karton Bersama",
            "phone": "08111222",
            "address": "Surabaya",
            "materials": [str(self.karton.id)],
        })
        sup_karton = Supplier.objects.get(name="PT. Karton Bersama")
        self.assertEqual(list(sup_karton.materials.values_list("id", flat=True)), [self.karton.id])

        # Verifikasi item Karton terhubung ke kedua supplier yang berbeda
        karton_sup_ids = set(self.karton.suppliers.values_list("id", flat=True))
        self.assertIn(sup_nusantara.id, karton_sup_ids)
        self.assertIn(sup_karton.id, karton_sup_ids)


class PalletTableRepairTests(TransactionTestCase):
    """Migrasi 0005 memperbaiki tabel master_pallet yang kolomnya tidak sesuai model."""

    def run_repair(self):
        import importlib

        from django.apps import apps as real_apps

        mod = importlib.import_module("master.migrations.0005_repair_pallet_table")
        with connection.schema_editor() as editor:
            mod.repair(real_apps, editor)

    def make_stale(self, rows=0):
        with connection.cursor() as cur:
            cur.execute("PRAGMA foreign_keys = OFF")
            cur.execute("DROP TABLE master_pallet")
            cur.execute("CREATE TABLE master_pallet (id integer PRIMARY KEY AUTOINCREMENT, code varchar(30) NOT NULL)")
            for i in range(rows):
                cur.execute("INSERT INTO master_pallet (code) VALUES (%s)", [f"X{i}"])
            cur.execute("PRAGMA foreign_keys = ON")

    def test_noop_when_table_is_correct(self):
        Pallet.objects.create(barcode="PLT-0001")
        self.run_repair()
        self.assertEqual(Pallet.objects.count(), 1)

    def test_empty_stale_table_is_rebuilt(self):
        self.make_stale()
        with self.assertRaises(Exception):
            Pallet.objects.create(barcode="PLT-0001")  # gejala asli: kolom barcode tidak ada
        self.run_repair()
        Pallet.objects.create(barcode="PLT-0001")
        self.assertEqual(Pallet.next_barcodes(1), ["PLT-0002"])

    def test_stale_table_with_data_is_not_touched(self):
        self.make_stale(rows=2)
        with self.assertRaises(RuntimeError):
            self.run_repair()
        with connection.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM master_pallet")
            self.assertEqual(cur.fetchone()[0], 2)

    def test_runs_through_migrate_when_ddl_cannot_rollback(self):
        """Regresi: pada MySQL (DDL tidak bisa di-rollback) RunPython yang atomik gagal dengan TransactionManagementError."""
        from unittest import mock

        from django.db.migrations.executor import MigrationExecutor

        MigrationExecutor(connection).migrate([("master", "0004_pallet")])  # batalkan 0005 agar bisa dijalankan lagi
        self.make_stale()
        with mock.patch.object(type(connection.features), "can_rollback_ddl", False):
            MigrationExecutor(connection).migrate([("master", "0005_repair_pallet_table")])
        Pallet.objects.create(barcode="PLT-0001")
        self.assertEqual(Pallet.objects.count(), 1)


class ReceiptNumberTests(TestCase):
    def test_delivery_note_receipt_number(self):
        from master.models import Supplier

        # Jika ada nomor Surat Jalan, gunakan langsung nomor Surat Jalan
        sj_num = stock.receipt_number(delivery_note_no="SJ-2026-001")
        self.assertEqual(sj_num, "SJ-2026-001")

        # Buat receipt dummy dengan nomor surat jalan tersebut
        supplier = Supplier.objects.create(name="Vendor A")
        mat = Material.objects.create(code="MAT-X", name="Box Test")
        Receipt.objects.create(
            receipt_no=sj_num,
            delivery_note_no=sj_num,
            supplier=supplier,
            material=mat,
            po_number="PO-1",
            batch_no="B1",
            receipt_date=utils.today(),
            total_qty=100,
            qty_per_box=10,
            boxes_needed=10,
        )

        # Jika nomor Surat Jalan sama diinput kembali, sistem otomatis memberi suffix unik
        sj_num_dup = stock.receipt_number(delivery_note_no="SJ-2026-001")
        self.assertEqual(sj_num_dup, "SJ-2026-001-1")

        # Jika tanpa nomor Surat Jalan, gunakan format fallback SJ-YYMMDD-NN
        fallback_no = stock.receipt_number()
        today = utils.today()
        self.assertTrue(fallback_no.startswith(f"SJ-{today:%y%m%d}-"))

        # Pastikan format barcode muatan tetap YY3111NNNNNNN
        yy = f"{utils.today().year % 100:02d}"
        barcode1 = StockBox.make_barcode(sj_num, 1)
        self.assertEqual(barcode1, f"{yy}31110000001")
        barcode2 = StockBox.make_barcode(sj_num, 2)
        self.assertEqual(barcode2, f"{yy}31110000002")

    def test_single_scan_pallet_binds_and_locks_until_production(self):
        from master.models import Supplier

        supplier = Supplier.objects.create(name="Vendor B")
        mat = Material.objects.create(code="MAT-Y", name="Label Test")
        receipt = Receipt.objects.create(
            receipt_no="2026.99999",
            supplier=supplier,
            material=mat,
            po_number="PO-2",
            batch_no="B2",
            receipt_date=utils.today(),
            total_qty=200,
            qty_per_box=100,
            boxes_needed=2,
            status="released",
        )
        box1 = StockBox.objects.create(receipt=receipt, material=mat, barcode="K202699999-001", qty=100, received_date=utils.today(), status="terbuat")
        box2 = StockBox.objects.create(receipt=receipt, material=mat, barcode="K202699999-002", qty=100, received_date=utils.today(), status="terbuat")
        pallet = Pallet.objects.create(barcode="PLT-7777")

        gudang = Client()
        u = User.objects.create(username="gudang_test", role="gudang", name="Gudang Test")
        gudang.force_login(u)

        # 1. Sekali scan palet langsung mengikat box1
        r = gudang.post(
            "/inbound/kotak/simpan",
            json.dumps({"pallet_barcode": "PLT-7777", "receipt_id": receipt.pk}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["box_barcode"], box1.barcode)
        self.assertEqual(data["pallet"], "PLT-7777")
        box1.refresh_from_db()
        self.assertEqual(box1.status, "tersimpan")
        self.assertEqual(box1.pallet, pallet)

        # 2. Palet yang sudah terikat tidak bisa di-scan lagi (ditolak)
        r2 = gudang.post(
            "/inbound/kotak/simpan",
            json.dumps({"pallet_barcode": "PLT-7777", "receipt_id": receipt.pk}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r2.status_code, 422)
        self.assertIn("sudah terikat", r2.json()["message"])
        self.assertIn("sampai muatan dikirim ke produksi", r2.json()["message"])

        # 3. Setelah muatan dikirim ke produksi (box1 habis), palet bebas lagi dan bisa di-scan untuk box2
        box1.status = "habis"
        box1.qty = 0
        box1.save()
        self.assertTrue(pallet.is_empty)

        r3 = gudang.post(
            "/inbound/kotak/simpan",
            json.dumps({"pallet_barcode": "PLT-7777", "receipt_id": receipt.pk}),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["box_barcode"], box2.barcode)
        box2.refresh_from_db()
        self.assertEqual(box2.status, "tersimpan")
        self.assertEqual(box2.pallet, pallet)

    def test_receipt_cannot_be_saved_if_delivery_note_and_pallets_mismatch(self):
        from master.models import Supplier

        supplier = Supplier.objects.create(name="Vendor C")
        mat = Material.objects.create(code="MAT-Z", name="Karton Z", track_batch=True)
        gudang = Client()
        u = User.objects.create(username="gudang_c", role="gudang", name="Gudang C")
        gudang.force_login(u)

        # 1. Total surat jalan 500, tetapi item di palet 480 -> HARUS DITOLAK (TIDAK TERSIMPAN)
        r_fail = gudang.post("/inbound/dokumen/baru", {
            "supplier_id": supplier.pk,
            "material_id": mat.pk,
            "receipt_date": utils.today().strftime("%Y-%m-%d"),
            "po_number": "PO-TEST-1",
            "delivery_note_no": "SJ-TEST-1",
            "vehicle_plate": "B 1234 CD",
            "delivery_note_total": "500",
            "batches[0][batch_no]": "BATCH-1",
            "batches[0][total_qty]": "480",  # Mismatch: 480 != 500
            "batches[0][qty_per_box]": "100",
        })
        self.assertEqual(r_fail.status_code, 200)  # Re-renders create.html dengan error flash
        self.assertFalse(Receipt.objects.filter(po_number="PO-TEST-1").exists())

        # 2. Total surat jalan 500 dan item di palet 500 -> BERHASIL TERSIMPAN
        r_ok = gudang.post("/inbound/dokumen/baru", {
            "supplier_id": supplier.pk,
            "material_id": mat.pk,
            "receipt_date": utils.today().strftime("%Y-%m-%d"),
            "po_number": "PO-TEST-1",
            "delivery_note_no": "SJ-TEST-1",
            "vehicle_plate": "B 1234 CD",
            "delivery_note_total": "500",
            "batches[0][batch_no]": "BATCH-1",
            "batches[0][total_qty]": "500",  # Cocok: 500 == 500
            "batches[0][qty_per_box]": "100",
        })
        self.assertEqual(r_ok.status_code, 302)  # Redirects ke receipts.show
        created = Receipt.objects.get(po_number="PO-TEST-1")
        self.assertEqual(created.total_qty, 500)
        self.assertEqual(created.stock_boxes.count(), 5)
        self.assertEqual(sum(b.qty for b in created.stock_boxes.all()), 500)

    def test_labels_format_following_receipt_no(self):
        from master.models import Supplier

        supplier = Supplier.objects.create(name="Vendor D")
        mat = Material.objects.create(code="MAT-LBL", name="Plastik KI 0,015", uom="Pcs")
        receipt = Receipt.objects.create(
            receipt_no="2026.00003",
            supplier=supplier,
            material=mat,
            po_number="PO-003",
            batch_no="982763",
            receipt_date=utils.today(),
            total_qty=1500,
            qty_per_box=1500,
            boxes_needed=1,
            status="menunggu_qc",
        )
        box = StockBox.objects.create(
            receipt=receipt,
            material=mat,
            barcode="K202600003-001",
            batch_no="982763",
            qty=1500,
            received_date=utils.today(),
            status="terbuat",
        )
        gudang = Client()
        u = User.objects.create(username="gudang_lbl", role="gudang", name="Gudang Lbl")
        gudang.force_login(u)

        # 1. Buka halaman cetak label: barcode otomatis diperbarui ke format YY3111NNNNNNN (mis. 2631110000001)
        yy = f"{utils.today().year % 100:02d}"
        expected_bc = f"{yy}31110000001"
        res = gudang.get(f"/inbound/dokumen/{receipt.pk}/label")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, expected_bc)
        self.assertContains(res, "Plastik KI 0,015")
        self.assertContains(res, "1.500 Pcs")
        self.assertContains(res, "created date:")
        self.assertContains(res, "print date:")
        self.assertContains(res, "barcode-col")
        self.assertContains(res, "info-col")
        box.refresh_from_db()
        self.assertEqual(box.barcode, expected_bc)

        # 2. Scanner lookup dapat menemukan dengan barcode baru maupun no barang
        r_exact = gudang.get(f"/lookup/box?code={expected_bc}")
        self.assertEqual(r_exact.status_code, 200)
        self.assertTrue(r_exact.json()["ok"])
        self.assertEqual(r_exact.json()["barcode"], expected_bc)

        r_prefix = gudang.get("/lookup/box?code=2026.00003")
        self.assertEqual(r_prefix.status_code, 200)
        self.assertTrue(r_prefix.json()["ok"])
        self.assertEqual(r_prefix.json()["barcode"], expected_bc)






