from django.core.management.base import BaseCommand

from inbound.excel_importer import import_gudang_excel


class Command(BaseCommand):
    help = "Impor saldo awal stok gudang dari file Excel (.xls) ke Receipt + StockBox + StockMovement."

    def add_arguments(self, parser):
        parser.add_argument("filepath", type=str, help="Path file Excel (.xls)")
        parser.add_argument("--dry-run", action="store_true", help="Uji baca & validasi tanpa menyimpan ke database")
        parser.add_argument("--location", type=str, default="AREA 1", help="Kode lokasi awal stok OK (default: AREA 1)")
        parser.add_argument("--hold-resolved-date", type=str, default="2026-12-01", help="Tanggal pengembalian tukar guling HOLD (YYYY-MM-DD)")

    def handle(self, *args, **opts):
        res = import_gudang_excel(
            opts["filepath"],
            dry_run=opts["dry_run"],
            location_code=opts["location"],
            hold_resolved_date=opts["hold_resolved_date"],
        )

        self.stdout.write(f"=== {'DRY-RUN (UJI COBA)' if opts['dry_run'] else 'COMMIT IMPOR'} ===")
        self.stdout.write(f"Baris HABIS dilewati     : {res['skipped_habis']:,}")
        self.stdout.write(f"Duplikat (SJ+PO) dilewati: {res['skipped_duplicates']:,}")
        self.stdout.write(f"Dokumen SJ aktif         : {res['planned_docs']}")
        self.stdout.write(f"Plastik HOLD->OK         : {res['hold_total']:,} Pcs (tercatat selesai tukar guling {opts['hold_resolved_date']})")
        self.stdout.write(f"Baris RETUR dilewati     : {res['skipped_retur']} baris")
        self.stdout.write(f"Lokasi awal stok         : {res['location']}")
        self.stdout.write(f"Error validasi           : {len(res['errors'])}")
        for e in res["errors"][:20]:
            self.stdout.write(f"  ERROR: {e}")

        self.stdout.write("\nRingkasan per Item:")
        for mname, s in res["by_material"].items():
            self.stdout.write(f"  - {mname}: {s['sj']} SJ | {s['qty']:,} qty | {s['boxes']} barcode/muatan | butuh {s['pallets_needed']} palet")

        if res["errors"]:
            self.stderr.write("Impor dibatalkan karena ada error validasi.")
            return
        if not opts["dry_run"]:
            self.stdout.write(self.style.SUCCESS(
                f"\nCOMMIT BERHASIL: {res['created_docs']} dokumen SJ tersimpan, {res['created_boxes']} muatan, {res['pallets_used']} palet dipakai."
            ))
