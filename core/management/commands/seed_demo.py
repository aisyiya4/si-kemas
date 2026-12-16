"""Isi data contoh (idempoten).

Jalankan:  python manage.py seed_demo
Membuat pengguna per shift (password: "password"), master data, dua penerimaan contoh yang sudah
Released & tersimpan (dengan muatan berbarcode), dan satu jadwal barang masuk untuk besok.
"""
import datetime

from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import User
from core import shifts, utils
from inbound.models import InboundSchedule, Receipt, StockBox
from inventory.models import StockMovement
from master.models import Category, Material, Pallet, Supplier
from qc.models import QcInspection

USERS = [
    # (nama, username, role, shift)
    ("Tim Gudang Shift 1", "@gudang", "gudang", "1"),
    ("Tim Gudang Shift 2", "@gudang2", "gudang", "2"),
    ("Tim Gudang Shift 3", "@gudang3", "gudang", "3"),
    ("Tim Produksi Shift 1", "@produksi", "produksi", "1"),
    ("Tim Produksi Shift 2", "@produksi2", "produksi", "2"),
    ("Tim Produksi Shift 3", "@produksi3", "produksi", "3"),
    ("Petugas QC", "@qc", "qc", shifts.ANY),
    # Superadmin: peran "kepala" (akses penuh, termasuk koreksi kuantiti bila gudang salah input).
    ("Superadmin", "@superadmin", "kepala", shifts.ANY),
]


class Command(BaseCommand):
    help = "Isi data awal/contoh (idempoten)."

    @transaction.atomic
    def handle(self, *args, **opts):
        say = self.stdout.write if opts.get("verbosity", 1) > 0 else (lambda *_a, **_k: None)

        for name, username, role, shift in USERS:
            u, _ = User.objects.get_or_create(username=username, defaults={"name": name, "role": role})
            u.name, u.role, u.shift, u.is_active = name, role, shift, True
            u.is_staff = role == "kepala"
            u.is_superuser = role == "kepala"
            u.set_password("password")
            u.must_change_password = False  # akun demo siap pakai
            u.save()

        cat, _ = Category.objects.get_or_create(name="Bahan Kemas")
        # (kode, nama, satuan, pakai_batch, pakai_palet, nama_supplier_default) — Isolasi/Solasi & Kabelties tanpa batch & tanpa palet
        seed_items = [
            ("KRT-001", "Karton", "Pcs", True, True, "PT. Kedawung Setia"),
            ("PLS-001", "Plastik", "Pcs", True, True, "PT. Multiaca Cahaya Plastindo"),
            ("ISL-001", "Isolasi", "Roll", False, False, "PT. Nachindo"),
            ("KBT-001", "Kabelties", "Pcs", False, False, "PT. Surya Bhakti"),
        ]
        materials = []
        suppliers = []
        for c, n, u, tb, up, sname in seed_items:
            m = Material.objects.filter(code=c).first()
            sup, _ = Supplier.objects.get_or_create(name=sname)
            if not m:
                m = Material.objects.create(
                    code=c,
                    name=n,
                    uom=u,
                    category=cat,
                    min_stock=500,
                    track_batch=tb,
                    use_pallet=up,
                )
            sup.materials.add(m)
            materials.append(m)
            suppliers.append(sup)
        # Pastikan flag tetap benar meski material sudah pernah dibuat sebelumnya
        for kw in ("solasi", "isolasi", "kabelties", "kabel ties", "cable ties"):
            Material.objects.filter(name__icontains=kw).update(track_batch=False, use_pallet=False)
        Material.objects.filter(code__in=["ISL-001", "KBT-001"]).update(track_batch=False, use_pallet=False)
        Material.objects.filter(name__icontains="karton").update(default_box_capacity=150, packaging_type="Palet")
        Material.objects.filter(code="KRT-001").update(default_box_capacity=150, packaging_type="Palet")
        Material.objects.filter(name__icontains="plastik").update(default_box_capacity=50, packaging_type="Bal")
        Material.objects.filter(code="PLS-001").update(default_box_capacity=50, packaging_type="Bal")

        if Receipt.objects.exists():
            say("Data contoh sudah ada; hanya master data & pengguna yang dipastikan.")
            return

        gudang, qc, kepala = (User.objects.get(username=x) for x in ("@gudang", "@qc", "@superadmin"))
        today = utils.today()
        # Palet permanen contoh: 1 muatan = 1 palet
        pallets = [Pallet.objects.get_or_create(barcode=code)[0] for code in Pallet.next_barcodes(10)]
        pallet_idx = 0
        for n, (mi, si, total, per, expiry_days) in enumerate([(0, 0, 300, 100, 120), (1, 1, 400, 200, 40)]):
            m = materials[mi]
            needed = -(-total // per)
            sj_no = f"SJ-{900 + n}"
            receipt = Receipt.objects.create(
                receipt_no=sj_no, supplier=suppliers[si], material=m,
                po_number=f"PO-2610-{n + 1}", delivery_note_no=sj_no, batch_no=f"19283{74 + n}",
                vehicle_plate="N 1234 AB", receipt_date=today - datetime.timedelta(days=3),
                expiry_date=today + datetime.timedelta(days=expiry_days), total_qty=total, qty_per_box=per,
                boxes_needed=needed, status="tersimpan", received_by=gudang,
            )
            QcInspection.objects.create(
                receipt=receipt, inspector=qc, sample_qty=10, chk_visual_condition=True, chk_no_contamination=True,
                chk_qty_matches_sj=True, chk_type_matches_sj=True, chk_doc_delivery_note=True, chk_doc_coa=True,
                chk_box_logo=True, result="lolos", approval_status="disetujui", approved_by=kepala, approved_at=utils.now(),
            )
            left = total
            for index in range(1, needed + 1):
                qty = min(per, left)
                left -= qty
                p = pallets[pallet_idx] if pallet_idx < len(pallets) else None
                pallet_idx += 1
                box = StockBox.objects.create(
                    receipt=receipt, material=m, barcode=StockBox.make_barcode(receipt.receipt_no, index), batch_no=receipt.batch_no,
                    qty=qty, received_date=receipt.receipt_date, expiry_date=receipt.expiry_date, status="tersimpan", stored_at=utils.now(), pallet=p,
                )
                StockMovement.objects.create(type="inbound", material=m, stock_box=box, qty=qty, reference=receipt.receipt_no, user=gudang)

        # Jadwal besok -> muncul sebagai notifikasi H-1
        InboundSchedule.objects.create(
            supplier=suppliers[2], material=materials[2], po_number="PO-2610-9", planned_qty=600,
            expected_date=today + datetime.timedelta(days=1), created_by=gudang,
        )
        say(self.style.SUCCESS("Data contoh dibuat. Password semua akun: password"))
        say("Gudang/Produksi hanya bisa login pada jam shift-nya: " + ", ".join(f"{s.label} -> @gudang{'' if s.code == '1' else s.code} / @produksi{'' if s.code == '1' else s.code}" for s in shifts.all_shifts()))
        say("QC (@qc) dan Supervisor (@superadmin) tidak terikat shift.")
