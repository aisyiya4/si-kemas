from django.core.management.base import BaseCommand

from core import gsheets


class Command(BaseCommand):
    help = "Sinkronkan sheet Outstanding, Barang Masuk, dan Barang Keluar ke Google Sheets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--sheet",
            type=str,
            choices=list(gsheets.ALL_SHEETS),
            help="Sinkronkan satu sheet tertentu saja.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Hitung jumlah baris tanpa mengirim ke Google Sheets.",
        )

    def handle(self, *args, **opts):
        targets = [opts["sheet"]] if opts.get("sheet") else list(gsheets.ALL_SHEETS)

        if opts["dry_run"]:
            for name in targets:
                rows = gsheets.build_sheet_rows(name)
                self.stdout.write(f"[DRY-RUN] {name}: {len(rows) - 1} baris data (+ 1 header)")
            return

        if not gsheets.is_configured():
            self.stderr.write(
                self.style.WARNING("GSHEETS_WEBHOOK_URL belum diisi di .env. Isi URL Web App Apps Script terlebih dahulu.")
            )
            return

        for name in targets:
            res = gsheets.push_sheet(name)
            if res.get("ok"):
                self.stdout.write(self.style.SUCCESS(f"OK {name}: {res.get('rows', 0)} baris tersinkron."))
            else:
                self.stderr.write(f"GAGAL {name}: {res}")
