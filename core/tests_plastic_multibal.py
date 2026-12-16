from django.test import TestCase, Client
from django.urls import reverse
from accounts.models import User
from core import utils
from master.models import Material, Pallet, Supplier, Category, Location
from inbound.models import Receipt, StockBox


class PlasticMultiBalTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="@gudang_test",
            password="password",
            role="gudang",
            name="Gudang Test",
        )
        self.cat = Category.objects.create(name="Bahan Kemas")
        self.sup = Supplier.objects.create(name="Supplier Plastik")

        # Material 1: Plastik (Bal @50 pcs, 45 bal per palet)
        self.plastic = Material.objects.create(
            code="PLS-TEST",
            name="PLASTIK TEST 100x120",
            category=self.cat,
            uom="Pcs",
            packaging_type="Bal",
            default_box_capacity=50,
            track_batch=True,
            use_pallet=True,
        )

        # Material 2: Karton (1 muatan 1 palet)
        self.karton = Material.objects.create(
            code="KRT-TEST",
            name="KARTON TEST 500x400",
            category=self.cat,
            uom="Pcs",
            packaging_type="Palet",
            default_box_capacity=150,
            track_batch=True,
            use_pallet=True,
        )

        self.pallet1 = Pallet.objects.create(barcode="PK-0001")
        self.pallet2 = Pallet.objects.create(barcode="PK-0002")
        self.loc = Location.objects.create(
            code="RAK-TEST-01",
            name="Rak Test 01",
            capacity_pallets=20,
            is_active=True,
        )

        self.client = Client()
        self.client.force_login(self.user)

    def test_material_properties(self):
        self.assertTrue(self.plastic.allows_multi_box_pallet)
        self.assertEqual(self.plastic.max_boxes_per_pallet, 40)

        self.assertFalse(self.karton.allows_multi_box_pallet)
        self.assertEqual(self.karton.max_boxes_per_pallet, 1)

    def test_plastic_multi_bal_putaway(self):
        # Buat penerimaan plastik dengan 3 bal
        receipt = Receipt.objects.create(
            supplier=self.sup,
            material=self.plastic,
            receipt_no="RCP-PLS-001",
            batch_no="BATCH-PLS-A",
            receipt_date=utils.today(),
            total_qty=150,
            qty_per_box=50,
            boxes_needed=3,
            status="menunggu_qc",
            received_by=self.user,
        )
        b1 = StockBox.objects.create(
            receipt=receipt,
            material=self.plastic,
            batch_no="BATCH-PLS-A",
            qty=50,
            received_date=utils.today(),
            barcode="2631110000001",
            status="terbuat",
        )
        b2 = StockBox.objects.create(
            receipt=receipt,
            material=self.plastic,
            batch_no="BATCH-PLS-A",
            qty=50,
            received_date=utils.today(),
            barcode="2631110000002",
            status="terbuat",
        )
        b3 = StockBox.objects.create(
            receipt=receipt,
            material=self.plastic,
            batch_no="BATCH-PLS-A",
            qty=50,
            received_date=utils.today(),
            barcode="2631110000003",
            status="terbuat",
        )

        url = reverse("receipts.assign_pallet", args=[receipt.pk])

        # Ikat bal 1 ke palet PK-0001
        res1 = self.client.post(
            url,
            {"pallet_code": self.pallet1.barcode, "selected_boxes": [b1.id]},
        )
        self.assertEqual(res1.status_code, 302)
        b1.refresh_from_db()
        self.assertEqual(b1.pallet_id, self.pallet1.id)
        self.assertEqual(self.pallet1.active_boxes().count(), 1)

        # Ikat bal 2 ke palet yang SAMA (PK-0001) -> Harus BERHASIL!
        res2 = self.client.post(
            url,
            {"pallet_code": self.pallet1.barcode, "selected_boxes": [b2.id]},
        )
        self.assertEqual(res2.status_code, 302)
        b2.refresh_from_db()
        self.assertEqual(b2.pallet_id, self.pallet1.id)
        self.assertEqual(self.pallet1.active_boxes().count(), 2)

        # Bal 3 coba diikat ke palet PK-0001 juga -> Berhasil (3 bal)
        res3 = self.client.post(
            url,
            {"pallet_code": self.pallet1.barcode, "selected_boxes": [b3.id]},
        )
        self.assertEqual(res3.status_code, 302)
        b3.refresh_from_db()
        self.assertEqual(b3.pallet_id, self.pallet1.id)

        self.assertEqual(self.pallet1.active_boxes().count(), 3)

    def test_plastic_rejects_different_batch_or_material_on_same_pallet(self):
        # Palet 1 sudah berisi Bal Plastik Batch A
        receipt_a = Receipt.objects.create(
            supplier=self.sup,
            material=self.plastic,
            receipt_no="RCP-PLS-A",
            batch_no="BATCH-A",
            receipt_date=utils.today(),
            total_qty=50,
            qty_per_box=50,
            boxes_needed=1,
            status="menunggu_qc",
            received_by=self.user,
        )
        b_a = StockBox.objects.create(
            receipt=receipt_a,
            material=self.plastic,
            batch_no="BATCH-A",
            qty=50,
            received_date=utils.today(),
            barcode="2631110000010",
            status="terbuat",
        )
        url_a = reverse("receipts.assign_pallet", args=[receipt_a.pk])
        res_a = self.client.post(
            url_a,
            {"pallet_code": self.pallet1.barcode, "selected_boxes": [b_a.id]},
        )
        self.assertEqual(res_a.status_code, 302)
        b_a.refresh_from_db()
        self.assertEqual(b_a.pallet_id, self.pallet1.id)

        # Bal dari Batch B (material sama, tapi beda batch) coba masuk ke palet 1
        b_diff_batch = StockBox.objects.create(
            receipt=receipt_a,
            material=self.plastic,
            batch_no="BATCH-B",
            qty=50,
            received_date=utils.today(),
            barcode="2631110000011",
            status="terbuat",
        )
        res_diff_batch = self.client.post(
            url_a,
            {"pallet_code": self.pallet1.barcode, "selected_boxes": [b_diff_batch.id]},
            follow=True,
        )
        self.assertEqual(res_diff_batch.status_code, 200)
        self.assertContains(res_diff_batch, "Tidak boleh mencampur batch berbeda")
        b_diff_batch.refresh_from_db()
        self.assertIsNone(b_diff_batch.pallet_id)

        # Muatan dari Karton (material beda) coba masuk ke palet 1
        receipt_k_mix = Receipt.objects.create(
            supplier=self.sup,
            material=self.karton,
            receipt_no="RCP-KRT-MIX",
            batch_no="BATCH-A",
            receipt_date=utils.today(),
            total_qty=100,
            qty_per_box=100,
            boxes_needed=1,
            status="menunggu_qc",
            received_by=self.user,
        )
        b_diff_mat = StockBox.objects.create(
            receipt=receipt_k_mix,
            material=self.karton,
            batch_no="BATCH-A",
            qty=100,
            received_date=utils.today(),
            barcode="2631110000012",
            status="terbuat",
        )
        res_diff_mat = self.client.post(
            reverse("receipts.assign_pallet", args=[receipt_k_mix.pk]),
            {"pallet_code": self.pallet1.barcode, "selected_boxes": [b_diff_mat.id]},
            follow=True,
        )
        self.assertEqual(res_diff_mat.status_code, 200)
        b_diff_mat.refresh_from_db()
        self.assertIsNone(b_diff_mat.pallet_id)

    def test_karton_strictly_enforces_one_box_one_pallet(self):
        receipt_k = Receipt.objects.create(
            supplier=self.sup,
            material=self.karton,
            receipt_no="RCP-KRT-001",
            batch_no="BATCH-K",
            receipt_date=utils.today(),
            total_qty=300,
            qty_per_box=150,
            boxes_needed=2,
            status="menunggu_qc",
            received_by=self.user,
        )
        k1 = StockBox.objects.create(
            receipt=receipt_k,
            material=self.karton,
            batch_no="BATCH-K",
            qty=150,
            received_date=utils.today(),
            barcode="2631110000021",
            status="terbuat",
        )
        k2 = StockBox.objects.create(
            receipt=receipt_k,
            material=self.karton,
            batch_no="BATCH-K",
            qty=150,
            received_date=utils.today(),
            barcode="2631110000022",
            status="terbuat",
        )

        url = reverse("receipts.assign_pallet", args=[receipt_k.pk])
        # Muatan karton 1 disimpan di pallet2 -> Berhasil
        res1 = self.client.post(
            url,
            {"pallet_code": self.pallet2.barcode, "selected_boxes": [k1.id]},
        )
        self.assertEqual(res1.status_code, 302)
        k1.refresh_from_db()
        self.assertEqual(k1.pallet_id, self.pallet2.id)

        # Muatan karton 2 coba disimpan di pallet2 yang sama -> Harus DITOLAK!
        res2 = self.client.post(
            url,
            {"pallet_code": self.pallet2.barcode, "selected_boxes": [k2.id]},
            follow=True,
        )
        self.assertEqual(res2.status_code, 200)
        self.assertContains(res2, "tidak dapat dipakai lagi")
        k2.refresh_from_db()
        self.assertIsNone(k2.pallet_id)

    def test_karton_residual_batches_combined_into_one_mixed_pallet(self):
        # Skenario User: 1000 karton, 2 batch @500 pcs, kapasitas palet = 150 pcs.
        # Batch 1 (500) -> 3 palet @150 (450) + sisa 50
        # Batch 2 (500) -> 3 palet @150 (450) + sisa 50
        # Sisa 50 + 50 = 100 disatukan menjadi 1 palet campur -> Total 7 palet (hemat 1 palet).
        url = reverse("receipts.create")
        data = {
            "supplier_id": self.sup.id,
            "material_id": self.karton.id,
            "po_number": "PO-KRT-1000",
            "delivery_note_no": "SJ-KRT-1000",
            "vehicle_plate": "B 1234 CD",
            "receipt_date": utils.today().strftime("%Y-%m-%d"),
            "delivery_note_total": 1000,
            "combine_residual_batches": "1",
            "batches[0][batch_no]": "12345",
            "batches[0][total_qty]": "500",
            "batches[1][batch_no]": "12346",
            "batches[1][total_qty]": "500",
            "chk_visual_condition": "1",
            "chk_no_contamination": "1",
            "chk_qty_matches_sj": "1",
            "chk_type_matches_sj": "1",
            "chk_doc_delivery_note": "1",
            "chk_doc_coa": "1",
            "chk_box_logo": "1",
        }
        res = self.client.post(url, data)
        self.assertEqual(res.status_code, 302)

        receipt = Receipt.objects.get(delivery_note_no="SJ-KRT-1000")
        self.assertEqual(receipt.total_qty, 1000)
        # Total harus 7 muatan/palet (bukan 8!)
        self.assertEqual(receipt.boxes_needed, 7)
        boxes = list(receipt.stock_boxes.all().order_by("id"))
        self.assertEqual(len(boxes), 7)

        # 3 box pertama = Batch 12345 @150
        for b in boxes[0:3]:
            self.assertEqual(b.batch_no, "12345")
            self.assertEqual(b.qty, 150)

        # 3 box berikutnya = Batch 12346 @150
        for b in boxes[3:6]:
            self.assertEqual(b.batch_no, "12346")
            self.assertEqual(b.qty, 150)

        # Box ke-7 = Palet Campur Sisa (50 pcs Batch 12345 + 50 pcs Batch 12346 = 100 pcs)
        mixed_box = boxes[6]
        self.assertEqual(mixed_box.qty, 100)
        self.assertIn("12345 (50)", mixed_box.batch_no)
        self.assertIn("12346 (50)", mixed_box.batch_no)

    def test_karton_residual_batches_not_combined_when_toggle_off(self):
        # Jika toggle combine_residual_batches dimatikan, dipisah murni per batch (4 + 4 = 8 palet)
        url = reverse("receipts.create")
        data = {
            "supplier_id": self.sup.id,
            "material_id": self.karton.id,
            "po_number": "PO-KRT-OFF",
            "delivery_note_no": "SJ-KRT-OFF",
            "vehicle_plate": "B 1234 OFF",
            "receipt_date": utils.today().strftime("%Y-%m-%d"),
            "delivery_note_total": 1000,
            "combine_residual_batches": "0",
            "batches[0][batch_no]": "12345",
            "batches[0][total_qty]": "500",
            "batches[1][batch_no]": "12346",
            "batches[1][total_qty]": "500",
            "chk_visual_condition": "1",
            "chk_no_contamination": "1",
            "chk_qty_matches_sj": "1",
            "chk_type_matches_sj": "1",
            "chk_doc_delivery_note": "1",
            "chk_doc_coa": "1",
            "chk_box_logo": "1",
        }
        res = self.client.post(url, data)
        self.assertEqual(res.status_code, 302)

        receipt = Receipt.objects.get(delivery_note_no="SJ-KRT-OFF")
        self.assertEqual(receipt.boxes_needed, 8)
        self.assertEqual(receipt.stock_boxes.count(), 8)
