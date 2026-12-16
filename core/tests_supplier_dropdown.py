from django.test import TestCase, Client
from master.models import Material, Supplier
from accounts.models import User
from inbound.views import _materials_with_supplier, _default_supplier_id

class SupplierDropdownTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create(username="gudang_user", role="gudang")
        self.client.force_login(self.user)

        # Supplier 1 & 2
        self.sup1 = Supplier.objects.create(name="Supplier Alpha")
        self.sup2 = Supplier.objects.create(name="Supplier Beta")

        # Material with 1 supplier
        self.mat_single = Material.objects.create(
            code="MAT-SINGLE",
            name="Single Supplier Material",
            uom="Pcs"
        )
        self.mat_single.suppliers.add(self.sup1)

        # Material with 2 suppliers
        self.mat_multi = Material.objects.create(
            code="MAT-MULTI",
            name="Multi Supplier Material",
            uom="Pcs"
        )
        self.mat_multi.suppliers.add(self.sup1, self.sup2)

    def test_default_supplier_id_logic(self):
        # Multi-supplier material should have empty default_supplier_id
        materials, suppliers = _materials_with_supplier()
        multi = next(m for m in materials if m.id == self.mat_multi.id)
        single = next(m for m in materials if m.id == self.mat_single.id)

        self.assertEqual(len(multi.supplier_ids_list), 2)
        self.assertEqual(multi.default_supplier_id, "")

        self.assertEqual(len(single.supplier_ids_list), 1)
        self.assertEqual(single.default_supplier_id, str(self.sup1.id))

    def test_schedule_page_renders_empty_default_for_multi_supplier(self):
        res = self.client.get("/inbound/jadwal")
        self.assertEqual(res.status_code, 200)
        content = res.content.decode("utf-8")

        # In option for mat_multi, data-supplier should be empty
        self.assertIn(f'value="{self.mat_multi.id}"', content)
        self.assertIn('data-supplier=""', content)

    def test_receipt_create_page_renders_empty_default_for_multi_supplier(self):
        res = self.client.get("/inbound/dokumen/baru")
        self.assertEqual(res.status_code, 200)
        content = res.content.decode("utf-8")

        # In option for mat_multi, data-supplier should be empty
        self.assertIn(f'value="{self.mat_multi.id}"', content)
        self.assertIn('data-supplier=""', content)
