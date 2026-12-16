import re
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from inbound.models import Receipt


class Command(BaseCommand):
    help = "Perbarui nomor penerimaan / nomor dokumen (format tanggal seperti 10.11.26.01) langsung ke Nomor Surat Jalan"

    def handle(self, *args, **options):
        receipts = Receipt.objects.all().order_by("receipt_date", "id")
        updated_count = 0

        with transaction.atomic():
            with connection.cursor() as cursor:
                for r in receipts:
                    target_no = (r.delivery_note_no or "").strip()
                    if not target_no:
                        continue

                    if r.receipt_no != target_no:
                        old_no = r.receipt_no
                        r.receipt_no = target_no
                        r.save(update_fields=["receipt_no"])

                        # Update reference pada histori StockMovement via SQL langsung
                        cursor.execute(
                            "UPDATE inventory_stockmovement SET reference = %s WHERE reference = %s",
                            [target_no, old_no]
                        )
                        sm_updated = cursor.rowcount
                        
                        self.stdout.write(f"Updated Receipt: {old_no} -> {target_no} (StockMovement ref updated: {sm_updated})")
                        updated_count += 1

        self.stdout.write(self.style.SUCCESS(f"Selesai! {updated_count} dokumen penerimaan berhasil diperbarui ke Nomor Surat Jalan."))
