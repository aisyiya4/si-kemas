from django.core.management.base import BaseCommand
from django.db import transaction

from inbound.models import InboundSchedule, Receipt, StockBox
from inventory.models import StockMovement
from master.models import Category, Material
from outbound.models import ProductionRequestItem


class Command(BaseCommand):
    help = "Memperbarui master item demo lama ke kode & nama item riil pengguna, serta meremapping transaksi lama."

    def handle(self, *args, **options):
        cat = Category.objects.filter(name="Bahan Kemas").first()
        if not cat:
            cat = Category.objects.create(name="Bahan Kemas")

        items = [
            (
                "KRT-001",
                "00K.KTKIN.X0000002XX",
                "KARTON KI 595 x 395 x 520 MM",
                "Pcs",
                True,
                True,
            ),
            (
                "PLS-001",
                "00K.PLKIN.X0000004XX",
                "PLASTIK KI 0,015 X 100/60 X 138 CM",
                "Pcs",
                True,
                True,
            ),
            (
                "KBT-001",
                "00K.UMCTI.X0000002XX",
                "CABLE TIE 300 MM X 4.8 MM x 100 PCS/PACK",
                "Pcs",
                False,
                False,
            ),
            (
                "ISL-001",
                "00K.UMTPU.X0000014XX",
                'ISOLASI BENING 3" X 100M',
                "Roll",
                False,
                False,
            ),
        ]

        with transaction.atomic():
            for old_code, new_code, new_name, uom, tb, up in items:
                new_item = Material.objects.filter(code=new_code).first()
                old_item = Material.objects.filter(code=old_code).first()

                if not new_item and old_item:
                    # Rename langsung old_item ke new_code
                    old_item.code = new_code
                    old_item.name = new_name
                    old_item.uom = uom
                    old_item.track_batch = tb
                    old_item.use_pallet = up
                    old_item.save()
                    self.stdout.write(self.style.SUCCESS(f"[OK] Item {old_code} diubah menjadi {new_code} ({new_name})"))
                    continue

                if not new_item and not old_item:
                    new_item = Material.objects.create(
                        code=new_code,
                        name=new_name,
                        category=cat,
                        uom=uom,
                        track_batch=tb,
                        use_pallet=up,
                    )
                    self.stdout.write(self.style.SUCCESS(f"[OK] Item baru dibuat: {new_code} ({new_name})"))
                    continue

                # Keduanya ada, update data new_item dan pindahkan transaksi dari old_item
                new_item.name = new_name
                new_item.uom = uom
                new_item.track_batch = tb
                new_item.use_pallet = up
                new_item.save()

                if old_item:
                    InboundSchedule.objects.filter(material=old_item).update(material=new_item)
                    Receipt.objects.filter(material=old_item).update(material=new_item)
                    StockBox.objects.filter(material=old_item).update(material=new_item)
                    StockMovement.objects.filter(material=old_item).update(material=new_item)
                    ProductionRequestItem.objects.filter(material=old_item).update(material=new_item)
                    try:
                        old_item.delete()
                        self.stdout.write(self.style.SUCCESS(f"[OK] Transaksi {old_code} dipindahkan ke {new_code}, {old_code} dihapus."))
                    except Exception as e:
                        self.stdout.write(self.style.WARNING(f"[WARN] Tidak dapat menghapus {old_code}: {e}"))
                else:
                    self.stdout.write(self.style.SUCCESS(f"[OK] Item {new_code} ({new_name}) sudah aktif."))

        self.stdout.write(self.style.SUCCESS("[SELESAI] Sinkronisasi kode item riil berhasil!"))
