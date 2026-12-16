"""Tes fitur cetak bukti serah terima per hari dan per dokumen."""
import datetime
import io
import zipfile

from core import utils
from core.tests import FlowBase


def xlsx_sheet(response):
    z = zipfile.ZipFile(io.BytesIO(response.content))
    assert z.testzip() is None
    return z.read("xl/worksheets/sheet1.xml").decode()


class HandoverDailyPrintTests(FlowBase):
    def test_handover_daily_print_page(self):
        req, h, allocs = self.dispatched()
        r = self.gudang.get("/serah-terima/cetak-harian")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "BUKTI SERAH TERIMA BARANG (HARIAN)")
        self.assertContains(r, h.number)
        self.assertContains(r, req.request_no)
        self.assertContains(r, req.department)

        # Hanya staf gudang dan superadmin (kepala) yang berhak mengakses cetak rekap harian
        self.assertEqual(self.gudang.get("/serah-terima/cetak-harian").status_code, 200)
        self.assertEqual(self.kepala.get("/serah-terima/cetak-harian").status_code, 200)

        # Produksi dan QC tidak memiliki akses cetak serah terima barang keluar
        self.assertEqual(self.produksi.get("/serah-terima/cetak-harian").status_code, 403)
        self.assertEqual(self.qc.get("/serah-terima/cetak-harian").status_code, 403)

    def test_handover_daily_print_filter_by_date(self):
        req, h, allocs = self.dispatched()
        today = utils.today()
        # Hari ini memiliki data serah terima
        r_today = self.gudang.get(f"/serah-terima/cetak-harian?date={today.isoformat()}")
        self.assertEqual(r_today.status_code, 200)
        self.assertContains(r_today, h.number)

        # Tanggal lain kosong
        past_date = today - datetime.timedelta(days=10)
        r_past = self.gudang.get(f"/serah-terima/cetak-harian?date={past_date.isoformat()}")
        self.assertEqual(r_past.status_code, 200)
        self.assertContains(r_past, "Tidak ada bukti serah terima")

    def test_handover_daily_print_mode_lengkap(self):
        req, h, allocs = self.dispatched()
        r = self.gudang.get(f"/serah-terima/cetak-harian?date={utils.today().isoformat()}&mode=lengkap")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Pengirim (Gudang Bahan Kemas)")
        self.assertContains(r, h.number)
        self.assertContains(r, "page-break")

    def test_handover_daily_print_excel_and_csv_export(self):
        req, h, allocs = self.dispatched()
        today = utils.today().isoformat()

        # Excel (.xlsx)
        r_xlsx = self.gudang.get(f"/serah-terima/cetak-harian?date={today}&export=xlsx")
        self.assertEqual(r_xlsx.status_code, 200)
        self.assertIn("spreadsheetml.sheet", r_xlsx["Content-Type"])
        self.assertIn(f"rekap-bukti-serah-terima-{today}", r_xlsx["Content-Disposition"])
        sheet = xlsx_sheet(r_xlsx)
        self.assertIn(h.number, sheet)

        # CSV
        r_csv = self.gudang.get(f"/serah-terima/cetak-harian?date={today}&export=csv")
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("text/csv", r_csv["Content-Type"])
        self.assertIn(h.number, r_csv.content.decode("utf-8-sig"))

    def test_handover_print_single_document(self):
        req, h, allocs = self.dispatched()
        r = self.gudang.get(f"/serah-terima/{h.pk}/cetak")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f"Bukti Serah Terima - {h.number}")
        self.assertContains(r, req.request_no)
        self.assertContains(r, allocs[0].stock_box.barcode)

        # Superadmin berhak mencetak, produksi dilarang mencetak dokumen
        self.assertEqual(self.kepala.get(f"/serah-terima/{h.pk}/cetak").status_code, 200)
        self.assertEqual(self.produksi.get(f"/serah-terima/{h.pk}/cetak").status_code, 403)

        # Ekspor Excel dokumen tunggal
        r_xlsx = self.gudang.get(f"/serah-terima/{h.pk}/cetak?export=xlsx")
        self.assertEqual(r_xlsx.status_code, 200)
        self.assertIn("spreadsheetml.sheet", r_xlsx["Content-Type"])

    def test_handover_index_date_filter_and_print_links(self):
        req, h, allocs = self.dispatched()
        today = utils.today().isoformat()

        # Daftar dengan filter tanggal hari ini
        r_index = self.gudang.get(f"/serah-terima?date={today}")
        self.assertEqual(r_index.status_code, 200)
        self.assertContains(r_index, h.number)
        self.assertContains(r_index, "Cetak Bukti Serah Terima Per Hari")
        self.assertContains(r_index, f"/serah-terima/{h.pk}/cetak")

        # Detail show page memiliki tautan cetak
        r_show = self.gudang.get(f"/serah-terima/{h.pk}")
        self.assertEqual(r_show.status_code, 200)
        self.assertContains(r_show, f"/serah-terima/{h.pk}/cetak")
        self.assertContains(r_show, "/serah-terima/cetak-harian")
