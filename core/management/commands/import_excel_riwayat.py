import collections
import datetime
import xlrd
from django.core.management.base import BaseCommand
from django.db import connection, transaction

from accounts.models import User
from core import stock
from master.models import Material

ITEM_CODE_MAP = {
    "karton": "00K.KTKIN.X0000002XX",
    "plastik": "00K.PLKIN.X0000004XX",
    "isolasi": "00K.UMTPU.X0000014XX",
    "kabelties": "00K.UMCTI.X0000002XX",
}


def _parse_date(wb, val, fallback=None):
    if isinstance(val, (int, float)) and val > 1000:
        try:
            y, m, d, *_ = xlrd.xldate_as_tuple(val, wb.datemode)
            return datetime.date(y, m, d)
        except Exception:
            pass
    s = str(val or "").strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d/%m/%y", "%d.%m.%y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return fallback


class Command(BaseCommand):
    help = "Impor riwayat mutasi (Masuk + Keluar) per baris persis Excel untuk baris HABIS ke StockMovement tanpa mengubah stok aktif."

    def add_arguments(self, parser):
        parser.add_argument("filepath", type=str, help="Path file Excel (.xls)")
        parser.add_argument("--year", type=str, default="2026", help="Filter tahun transaksi ('2026' atau 'all', default: 2026)")
        parser.add_argument("--dry-run", action="store_true", help="Uji baca & tampilkan ringkasan tanpa menyimpan ke DB")

    def handle(self, *args, **opts):
        filepath = opts["filepath"]
        year_opt = opts["year"].strip().lower()
        dry_run = opts["dry_run"]

        wb = xlrd.open_workbook(filepath, on_demand=True)
        sh = wb.sheet_by_name("DATA KEMAS PACKING")
        materials_by_code = {m.code: m for m in Material.objects.all()}
        admin_user = User.objects.filter(role="kepala").order_by("id").first() or User.objects.first()

        movements = []
        summary = collections.defaultdict(lambda: {"pairs": 0, "in_qty": 0, "out_qty": 0})
        skipped_active = 0
        errors = []

        for r in range(4, sh.nrows):
            item_raw = str(sh.cell_value(r, 1)).strip()
            if not item_raw:
                continue
            try:
                sisa = int(round(float(sh.cell_value(r, 15) or 0)))
            except Exception:
                sisa = 0
            try:
                q_out = int(round(float(sh.cell_value(r, 14) or 0)))
            except Exception:
                q_out = 0
            try:
                q_in = int(round(float(sh.cell_value(r, 9) or 0)))
            except Exception:
                q_in = 0

            # Hanya ambil transaksi lama yang sudah selesai (HABIS)
            if sisa != 0 or q_out <= 0:
                skipped_active += 1
                continue

            mat_code = ITEM_CODE_MAP.get(item_raw.lower())
            mat = materials_by_code.get(mat_code) if mat_code else None
            if not mat:
                errors.append(f"Baris {r+1}: Item tidak dikenal '{item_raw}'")
                continue

            d_in = _parse_date(wb, sh.cell_value(r, 0))
            d_out = _parse_date(wb, sh.cell_value(r, 11), fallback=d_in)
            if not d_in:
                d_in = d_out
            if not d_in or not d_out:
                errors.append(f"Baris {r+1}: Tanggal tidak valid")
                continue

            if year_opt != "all":
                target_year = int(year_opt)
                if d_out.year != target_year:
                    continue

            po = str(sh.cell_value(r, 3)).strip() or "-"
            sj = str(sh.cell_value(r, 4)).strip() or "-"
            sup = str(sh.cell_value(r, 5)).strip()
            batch = str(sh.cell_value(r, 6)).strip()
            bon = str(sh.cell_value(r, 12)).strip() or "-"
            tujuan = str(sh.cell_value(r, 13)).strip() or "-"

            qty_val = q_in if q_in == q_out else q_out
            dt_in = datetime.datetime.combine(d_in, datetime.time(8, 0, 0))
            dt_out = datetime.datetime.combine(d_out, datetime.time(14, 0, 0))

            in_note_parts = [f"Riwayat Excel (PO {po})"]
            if batch and batch != "-":
                in_note_parts.append(f"Batch {batch}")
            if sup:
                in_note_parts.append(sup)
            in_notes = " · ".join(in_note_parts)[:255]

            out_notes = f"Keluar ke {tujuan} (SJ {sj})"[:255]

            # Simpan pasangan (Masuk, Keluar) per baris persis Excel
            movements.append((dt_in, 0, r, "inbound", mat.id, qty_val, sj[:50], in_notes))
            movements.append((dt_out, 1, r, "outbound", mat.id, -qty_val, bon[:50], out_notes))

            summary[mat.name]["pairs"] += 1
            summary[mat.name]["in_qty"] += qty_val
            summary[mat.name]["out_qty"] += qty_val

        wb.unload_sheet("DATA KEMAS PACKING")

        # Urutkan kronologis agar id & created_at urut waktu (Saldo Berjalan rapi)
        movements.sort(key=lambda x: (x[0], x[1], x[2]))

        self.stdout.write(f"=== {'DRY-RUN' if dry_run else 'COMMIT'} RIWAYAT EXCEL (year={year_opt}) ===")
        self.stdout.write(f"Total pasang baris Excel : {len(movements) // 2:,} pasang ({len(movements):,} baris mutasi)")
        self.stdout.write(f"Baris aktif/kosong skip  : {skipped_active:,}")
        self.stdout.write(f"Error validasi           : {len(errors)}")
        for e in errors[:10]:
            self.stdout.write(f"  ERROR: {e}")

        self.stdout.write("\nRingkasan per Item (Masuk == Keluar, Saldo Akhir = 0):")
        for mname, s in summary.items():
            self.stdout.write(f"  - {mname}: {s['pairs']:,} baris Excel | +{s['in_qty']:,} / -{s['out_qty']:,}")

        if dry_run or errors or not movements:
            return

        sql = """
            INSERT INTO inventory_stockmovement
                (type, material_id, stock_box_id, qty, reference, notes, user_id, created_at, updated_at)
            VALUES (%s, %s, NULL, %s, %s, %s, %s, %s, %s)
        """
        uid = admin_user.id if admin_user else None
        payload = [
            (mtype, mid, qty, ref, notes, uid, dt, dt)
            for (dt, _ord, _row, mtype, mid, qty, ref, notes) in movements
        ]

        with transaction.atomic():
            with connection.cursor() as cur:
                chunk_size = 2000
                for i in range(0, len(payload), chunk_size):
                    cur.executemany(sql, payload[i : i + chunk_size])
            stock.log(
                admin_user,
                "Migrasi",
                f"Impor riwayat mutasi Excel (year={year_opt}): {len(movements) // 2:,} transaksi ({len(movements):,} baris mutasi).",
            )

        self.stdout.write(self.style.SUCCESS(f"\nCOMMIT BERHASIL: {len(movements):,} baris mutasi riwayat tersimpan."))
