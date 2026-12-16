"""Tes unduhan dokumen spreadsheet: surat checklist QC dan berita acara serah terima sampel."""
import io
import json
import zipfile

from core import export
from core.models import ActivityLog
from core.tests import Base, J, png_signature
from inbound.models import Receipt
from qc.models import QcInspection, SampleHandover

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def sheet_xml(response) -> str:
    z = zipfile.ZipFile(io.BytesIO(response.content))
    assert z.testzip() is None
    return z.read("xl/worksheets/sheet1.xml").decode()


class FormBuilderTests(Base):
    def test_form_xlsx_is_valid_and_escapes_text(self):
        data = export.build_form_xlsx("Uji/Form", [
            ("title", "Judul <&>"),
            ("kv", [("Label", 'Nilai "x" & y'), ("Angka", 1500)]),
            ("gap",),
            ("table", ["A", "B"], [["=cmd", 12], ["ok", 3.5]]),
        ])
        z = zipfile.ZipFile(io.BytesIO(data))
        for part in ("[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml", "xl/worksheets/sheet1.xml"):
            self.assertIn(part, z.namelist())
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("Judul &lt;&amp;&gt;", sheet)
        self.assertIn("<v>1500</v>", sheet)
        self.assertIn("<v>3.5</v>", sheet)
        self.assertIn("fitToPage", sheet)  # muat satu halaman lebar bila dicetak dari Excel


class QcLetterExportTests(Base):
    def setUp(self):
        super().setUp()
        self.qc_row = QcInspection.objects.first()

    def test_letter_downloads_as_spreadsheet_and_is_audited(self):
        r = self.gudang.get(f"/qc/{self.qc_row.pk}/print?export=xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], XLSX)
        self.assertIn(".xlsx", r["Content-Disposition"])
        sheet = sheet_xml(r)
        self.assertIn("Checklist Terima Barang", sheet)
        self.assertIn(self.qc_row.receipt.receipt_no, sheet)
        self.assertIn(self.qc_row.receipt.material.name, sheet)
        self.assertTrue(ActivityLog.objects.filter(description__contains="Checklist Terima Barang").exists())

    def test_letter_without_export_is_still_the_print_page(self):
        r = self.gudang.get(f"/qc/{self.qc_row.pk}/print")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Cetak Form")
        self.assertContains(r, "export=xlsx")  # tombol unduh Excel tersedia di halaman cetak

    def test_checks_are_marked_v_or_x(self):
        QcInspection.objects.filter(pk=self.qc_row.pk).update(chk_doc_coa=False, chk_visual_condition=True)
        sheet = sheet_xml(self.kepala.get(f"/qc/{self.qc_row.pk}/print?export=xlsx"))
        self.assertIn(">V<", sheet)
        self.assertIn(">X<", sheet)

    def test_role_limits(self):
        self.assertEqual(self.produksi.get(f"/qc/{self.qc_row.pk}/print?export=xlsx").status_code, 403)
        self.assertEqual(self.qc.get(f"/qc/{self.qc_row.pk}/print?export=xlsx").status_code, 403)
        self.assertEqual(self.gudang.get(f"/qc/{self.qc_row.pk}/print?export=xlsx").status_code, 200)
        self.assertEqual(self.kepala.get(f"/qc/{self.qc_row.pk}/print?export=xlsx").status_code, 200)


class SampleReportExportTests(Base):
    def setUp(self):
        super().setUp()
        self.receipt = Receipt.objects.first()
        Receipt.objects.filter(pk=self.receipt.pk).update(status="tersimpan")
        self.receipt.refresh_from_db()
        self.batches = sorted({b.batch_no for b in self.receipt.stock_boxes.all()})

    def _request(self):
        body = {"lines": [{"batch_no": b, "qty": "3", "note": ""} for b in self.batches], "note": "acak",
                "signature": png_signature(), "password": "password"}
        r = self.qc.post(f"/qc/sampel/baru/{self.receipt.pk}/kirim", json.dumps(body), **J)
        self.assertEqual(r.status_code, 200, r.content)
        return SampleHandover.objects.get(receipt=self.receipt)

    def _hand_over(self, h):
        body = {"note": "sesuai permintaan", "signature": png_signature(seed=11), "password": "password"}
        r = self.gudang.post(f"/qc/sampel/{h.pk}/terima/tanda-tangan", json.dumps(body), **J)
        self.assertEqual(r.status_code, 200, r.content)

    def test_report_blocked_until_handed_over_then_downloads(self):
        h = self._request()
        # berita acara belum bisa diunduh sebelum gudang menyerahkan
        self.assertEqual(self.gudang.get(f"/qc/sampel/{h.pk}/cetak?export=xlsx").status_code, 403)
        self._hand_over(h)
        # cetak di quality control hanya bisa untuk gudang dan superadmin
        self.assertEqual(self.qc.get(f"/qc/sampel/{h.pk}/cetak?export=xlsx").status_code, 403)
        r = self.gudang.get(f"/qc/sampel/{h.pk}/cetak?export=xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], XLSX)
        sheet = sheet_xml(r)
        self.assertIn(h.number, sheet)
        self.assertIn("SELESAI", sheet)
        h.refresh_from_db()
        self.assertIn(h.sender_seal, sheet)
        self.assertIn(h.final_seal, sheet)

    def test_requested_equals_delivered_in_report(self):
        h = self._request()
        self._hand_over(h)
        sheet = sheet_xml(self.kepala.get(f"/qc/sampel/{h.pk}/cetak?export=xlsx"))
        self.assertIn("Diminta QC", sheet)
        self.assertIn("Diserahkan gudang", sheet)
        h.refresh_from_db()
        self.assertEqual(h.received_qty, h.sent_qty)  # gudang menyerahkan sesuai jumlah yang diminta

    def test_tampering_is_flagged_in_report(self):
        h = self._request()
        self._hand_over(h)  # berita acara tersedia setelah diserahkan
        SampleHandover.objects.filter(pk=h.pk).update(sent_qty=999)
        h.refresh_from_db()
        # segel mencakup daftar minta; ubah baris langsung di database -> peringatan di dokumen
        h.lines.update(qty_sent=999)
        sheet = sheet_xml(self.gudang.get(f"/qc/sampel/{h.pk}/cetak?export=xlsx"))
        self.assertIn("PERINGATAN", sheet)

    def test_role_limits(self):
        h = self._request()
        self._hand_over(h)
        self.assertEqual(self.produksi.get(f"/qc/sampel/{h.pk}/cetak?export=xlsx").status_code, 403)
