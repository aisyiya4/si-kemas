"""Command untuk mereset data transaksi atau mereset ke kondisi demo awal.

Penggunaan:
    python manage.py reset_data --transactions   # Menghapus seluruh transaksi, stok jadi 0, master data tetap utuh
    python manage.py reset_data --demo           # Reset dan isi ulang data demo bawaan
"""
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection, transaction

from core.models import ActivityLog, Notification
from inbound.models import InboundSchedule, Receipt, StockBox
from inventory.models import StockMovement, StockOpname, StockOpnameItem
from outbound.models import (
    Allocation,
    Handover,
    HandoverExtraScan,
    HandoverLine,
    ProductionRequest,
    ProductionRequestItem,
)
from qc.models import (
    QcInspection,
    QcSample,
    SampleHandover,
    SampleHandoverLine,
    SampleReturn,
    SampleReturnLine,
    SupplierReturn,
)


class Command(BaseCommand):
    help = "Reset data transaksi ujicoba atau reset total ke data demo."

    def add_arguments(self, parser):
        parser.add_argument(
            "--transactions",
            action="store_true",
            help="Hapus semua data transaksi (inbound, outbound, qc, stok) dan kosongkan stok, tanpa menghapus master data.",
        )
        parser.add_argument(
            "--demo",
            action="store_true",
            help="Reset database dan isi ulang dengan data demo bawaan (seed_demo).",
        )
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Lewati konfirmasi prompt.",
        )

    def handle(self, *args, **options):
        reset_trans = options.get("transactions")
        reset_demo = options.get("demo")

        if not reset_trans and not reset_demo:
            self.stdout.write(self.style.WARNING("Harap tentukan opsi reset:"))
            self.stdout.write("  python manage.py reset_data --transactions  (Kosongkan transaksi & stok, master data aman)")
            self.stdout.write("  python manage.py reset_data --demo          (Kembalikan ke data demo bawaan)")
            return

        if not options.get("yes"):
            confirm = input("Apakah Anda yakin ingin mereset data? (ketik 'yes' untuk konfirmasi): ")
            if confirm.strip().lower() != "yes":
                self.stdout.write(self.style.NOTICE("Operasi dibatalkan."))
                return

        def _raw_clear(cursor, model):
            cursor.execute(f"DELETE FROM {model._meta.db_table}")

        tables_to_clear = [
            # Outbound
            HandoverExtraScan,
            HandoverLine,
            Handover,
            Allocation,
            ProductionRequestItem,
            ProductionRequest,
            # QC, Sampel, Retur
            SampleReturnLine,
            SampleReturn,
            SampleHandoverLine,
            SampleHandover,
            SupplierReturn,
            QcSample,
            QcInspection,
            # Stok & Opname
            StockOpnameItem,
            StockOpname,
            StockMovement,
            # Inbound
            StockBox,
            Receipt,
            InboundSchedule,
            # Activity Log & Notification
            ActivityLog,
            Notification,
        ]

        with connection.cursor() as cursor:
            # Matikan pengecekan Foreign Key agar tidak terkendala relasi tabel MySQL
            if connection.vendor == "mysql":
                cursor.execute("SET FOREIGN_KEY_CHECKS = 0;")
            elif connection.vendor == "sqlite":
                cursor.execute("PRAGMA foreign_keys = OFF;")

            try:
                # Lepaskan ikatan palet sebelum muatan dihapus
                StockBox.objects.update(pallet=None)

                for model in tables_to_clear:
                    _raw_clear(cursor, model)

                if connection.vendor == "mysql":
                    for model in tables_to_clear:
                        try:
                            cursor.execute(f"ALTER TABLE {model._meta.db_table} AUTO_INCREMENT = 1;")
                        except Exception:
                            pass
            finally:
                # Hidupkan kembali pengecekan Foreign Key
                if connection.vendor == "mysql":
                    cursor.execute("SET FOREIGN_KEY_CHECKS = 1;")
                elif connection.vendor == "sqlite":
                    cursor.execute("PRAGMA foreign_keys = ON;")

        self.stdout.write(self.style.SUCCESS("[OK] Seluruh data transaksi, mutasi stok, dan muatan berhasil dibersihkan!"))
        self.stdout.write(self.style.SUCCESS("[OK] Stok kini kosong (0). Master data (Item, Supplier, Palet, Pengguna) tetap utuh."))

        if reset_demo:
            call_command("seed_demo")
            self.stdout.write(self.style.SUCCESS("[OK] Data demo bawaan berhasil di-seed ulang."))
