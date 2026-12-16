from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import User
from master.models import Category, Material


class InventoryStockViewTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create(
            username="gudang_test",
            name="Staf Gudang",
            role="gudang",
            is_active=True,
        )
        self.user.set_password("password")
        self.user.save()

        self.category = Category.objects.create(name="Bahan Kemas")
        self.mat1 = Material.objects.create(
            code="00K.KTKIN.X0000002XX",
            name="KARTON KI 595 x 395 x 520 MM",
            category=self.category,
            uom="Pcs",
            min_stock=100,
        )
        self.mat2 = Material.objects.create(
            code="00K.UMCTI.X0000002XX",
            name="CABLE TIE 300 MM X 4.8 MM x 100 PCS/PACK",
            category=self.category,
            uom="Pcs",
            min_stock=50,
        )

    def test_stock_index_access(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse("inventory.stock"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Posisi Stok Gudang")
        self.assertContains(res, "00K.KTKIN.X0000002XX")
        self.assertContains(res, "CABLE TIE")
        # Periksa sidebar stok item di context
        self.assertIn("sidebar_stock_items", res.context)
        stock_items = res.context["sidebar_stock_items"]
        self.assertEqual(len(stock_items), 2)

    def test_stock_index_filter(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse("inventory.stock"), {"material_id": self.mat1.id})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.context["rows"]), 1)
        self.assertEqual(res.context["rows"][0].material.id, self.mat1.id)

