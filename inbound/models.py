import re

from django.conf import settings
from django.db import models

from core import utils
from core.models import TimeStampedModel


class InboundSchedule(TimeStampedModel):
    """Jadwal barang masuk: dijadwalkan -> barang_datang."""

    supplier = models.ForeignKey("master.Supplier", on_delete=models.PROTECT)
    material = models.ForeignKey("master.Material", on_delete=models.PROTECT)
    po_number = models.CharField(max_length=50)
    planned_qty = models.PositiveIntegerField()
    expected_date = models.DateField()
    status = models.CharField(max_length=20, default="dijadwalkan")
    arrived_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    # Referensi ringkas dari PO Oracle (ConnectServices / CSV cadangan)
    po_header_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    line_number = models.PositiveIntegerField(null=True, blank=True)
    po_date = models.DateField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["expected_date", "status"])]

    @property
    def receipt(self):
        rows = list(self.receipts.all())  # aman dengan prefetch_related('receipts')
        if rows:
            return rows[-1]
        if self.po_number and self.material_id:
            from inbound.models import Receipt
            return Receipt.objects.filter(
                po_number__iexact=self.po_number,
                material_id=self.material_id
            ).order_by("-id").first()
        return None

    @property
    def total_received(self):
        direct_tot = sum(r.total_qty for r in self.receipts.all() if r.status not in ("rejected", "retur"))
        if self.po_number and self.material_id:
            from inbound.models import Receipt
            po_tot = Receipt.objects.filter(
                po_number__iexact=self.po_number,
                material_id=self.material_id
            ).exclude(status__in=["rejected", "retur"]).aggregate(s=models.Sum("total_qty"))["s"] or 0
            return max(direct_tot, po_tot)
        return direct_tot

    @property
    def remaining_qty(self):
        return max(0, self.planned_qty - self.total_received)

    @property
    def progress_pct(self):
        if not self.planned_qty:
            return 0
        return min(100.0, round((self.total_received / self.planned_qty) * 100, 1))

    @property
    def sibling_schedules(self):
        """Daftar jadwal lain dengan No. PO dan Material yang sama."""
        if not self.po_number or not self.material_id:
            return []
        return list(InboundSchedule.objects.filter(
            po_number__iexact=self.po_number,
            material_id=self.material_id
        ).exclude(id=self.id).order_by("expected_date", "id"))

    @property
    def is_split_po(self):
        return len(self.sibling_schedules) > 0

    @property
    def status_label(self):
        if self.status == "selesai":
            return "Selesai Diterima"
        elif self.status == "parsial":
            return "Sebagian Diterima"
        elif self.status == "barang_datang":
            return "Barang Datang"
        return "Menunggu Kedatangan"

    def update_fulfillment(self):
        """Update status otomatis dan progress real-time pemenuhan PO.
        Jika seluruh barang suatu PO dikirim dan diterima lengkap pada kedatangan awal,
        seluruh jadwal kedatangan terkait untuk PO tersebut otomatis diselesaikan (status: selesai).
        """
        from inbound.models import Receipt
        po_tot = Receipt.objects.filter(
            po_number__iexact=self.po_number,
            material_id=self.material_id
        ).exclude(status__in=["rejected", "retur"]).aggregate(s=models.Sum("total_qty"))["s"] or 0

        # Update semua schedule yang memiliki po_number & material yang sama
        schedules = list(InboundSchedule.objects.filter(
            po_number__iexact=self.po_number,
            material_id=self.material_id
        ).prefetch_related("receipts").order_by("expected_date", "id"))

        if not schedules:
            schedules = [self]

        # Target Total PO (kuantiti PO dari planned_qty)
        import datetime as dt_mod
        target_po_qty = max(sc.planned_qty for sc in schedules) if schedules else self.planned_qty
        all_po_fulfilled = (po_tot >= target_po_qty) and (target_po_qty > 0)
        now_time = utils.now()
        earliest_receipt = min((r.receipt_date for r in self.receipts.all()), default=None)
        arrival_time = dt_mod.datetime.combine(earliest_receipt, dt_mod.time(9, 0, 0)) if earliest_receipt else now_time

        for sc in schedules:
            sc_direct = sum(r.total_qty for r in sc.receipts.all() if r.status not in ("rejected", "retur"))
            tot = max(po_tot, sc_direct)
            if all_po_fulfilled or tot >= sc.planned_qty:
                sc.status = "selesai"
                if not sc.arrived_at:
                    sc.arrived_at = arrival_time
                elif earliest_receipt and sc.arrived_at.date() != earliest_receipt:
                    sc.arrived_at = arrival_time
            elif sc_direct > 0:
                sc.status = "parsial"
                if not sc.arrived_at:
                    sc.arrived_at = arrival_time
                elif earliest_receipt and sc.arrived_at.date() != earliest_receipt:
                    sc.arrived_at = arrival_time
            elif sc.status in ("selesai", "parsial"):
                sc.status = "parsial" if (tot > 0 and len(schedules) == 1) else ("barang_datang" if sc.arrived_at else "dijadwalkan")
            sc.save(update_fields=["status", "arrived_at", "updated_at"])


class Receipt(TimeStampedModel):
    """Dokumen barang masuk.
    status: menunggu_qc | menunggu_approval | released | rejected | retur | tersimpan
    """

    receipt_no = models.CharField(max_length=50, unique=True)
    schedule = models.ForeignKey(InboundSchedule, null=True, blank=True, on_delete=models.SET_NULL, related_name="receipts")
    supplier = models.ForeignKey("master.Supplier", on_delete=models.PROTECT)
    material = models.ForeignKey("master.Material", on_delete=models.PROTECT)
    po_number = models.CharField(max_length=50)
    delivery_note_no = models.CharField(max_length=50, null=True, blank=True)
    batch_no = models.CharField(max_length=255)
    vehicle_plate = models.CharField(max_length=20, null=True, blank=True)
    receipt_date = models.DateField()
    total_qty = models.PositiveIntegerField()
    qty_per_box = models.PositiveIntegerField()
    boxes_needed = models.PositiveIntegerField()
    status = models.CharField(max_length=20, default="menunggu_qc", db_index=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    checklist_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    checklist_approved_at = models.DateTimeField(null=True, blank=True)
    checklist_approval_status = models.CharField(max_length=20, default="menunggu", choices=[("menunggu", "Menunggu"), ("disetujui", "Disetujui")])

    # Checklist pemeriksaan barang datang (dilakukan gudang saat kedatangan)
    chk_visual_condition = models.BooleanField(default=False)
    chk_no_contamination = models.BooleanField(default=False)
    chk_qty_matches_sj = models.BooleanField(default=False)
    chk_type_matches_sj = models.BooleanField(default=False)
    chk_doc_delivery_note = models.BooleanField(default=False)
    chk_doc_coa = models.BooleanField(default=False)
    chk_box_logo = models.BooleanField(default=False)

    # Lampiran Dokumen Checklist (Surat Jalan & CoA)
    doc_delivery_note_file = models.FileField("Foto/File Surat Jalan", upload_to="inbound/receipt_docs/", null=True, blank=True)
    doc_coa_file = models.FileField("Foto/File CoA", upload_to="inbound/receipt_docs/", null=True, blank=True)

    # Pengajuan Penggantian Lampiran (Memerlukan Persetujuan Superadmin / SPV)
    pending_delivery_note_file = models.FileField(
        "Pending Foto/File Surat Jalan",
        upload_to="inbound/receipt_docs_pending/",
        null=True,
        blank=True,
    )
    pending_coa_file = models.FileField(
        "Pending Foto/File CoA",
        upload_to="inbound/receipt_docs_pending/",
        null=True,
        blank=True,
    )
    doc_replacement_reason = models.TextField("Alasan Penggantian Dokumen", blank=True, null=True)
    doc_replacement_status = models.CharField(
        max_length=20,
        default="none",
        choices=[("none", "Tidak Ada"), ("menunggu", "Menunggu Persetujuan"), ("disetujui", "Disetujui"), ("ditolak", "Ditolak")],
    )
    doc_replacement_requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    doc_replacement_requested_at = models.DateTimeField(null=True, blank=True)
    doc_replacement_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    doc_replacement_approved_at = models.DateTimeField(null=True, blank=True)
    doc_replacement_reject_notes = models.TextField("Catatan Penolakan Penggantian", blank=True, null=True)

    def check_values(self):
        return {
            "chk_visual_condition": self.chk_visual_condition,
            "chk_no_contamination": self.chk_no_contamination,
            "chk_qty_matches_sj": self.chk_qty_matches_sj,
            "chk_type_matches_sj": self.chk_type_matches_sj,
            "chk_doc_delivery_note": self.chk_doc_delivery_note,
            "chk_doc_coa": self.chk_doc_coa,
            "chk_box_logo": self.chk_box_logo,
            "doc_delivery_note_file": self.doc_delivery_note_file,
            "doc_coa_file": self.doc_coa_file,
        }

    @property
    def has_delivery_note_file(self):
        return bool(self.doc_delivery_note_file)

    @property
    def has_coa_file(self):
        return bool(self.doc_coa_file)

    @property
    def qc(self):
        """Pemeriksaan QC terbaru (latestOfMany). Aman dipakai bersama prefetch_related('qc_inspections')."""
        rows = list(self.qc_inspections.all())
        return max(rows, key=lambda q: q.id) if rows else None

    @property
    def supplier_return(self):
        rows = list(self.supplier_returns.all())
        return rows[0] if rows else None

    @property
    def batch_display(self):
        """Tampilan ringkas nomor batch:
        - Jika terdiri dari >1 batch: 'N batch' (mis. '2 batch')
        - Jika 1 batch: nomor batch tersebut
        - Jika multi-batch tanpa detail box: 'Multi batch'
        - Jika tanpa batch: '-'
        """
        boxes = list(self.stock_boxes.all())
        if boxes:
            actual_batches = set()
            for b in boxes:
                no = (b.batch_no or "").strip()
                if not no or no == "-":
                    continue
                parts = re.findall(r'([^(+]+?)\s*\((?:[\d,.]+)\)', no)
                if parts and '+' in no:
                    for p in parts:
                        p_clean = p.strip()
                        if p_clean and p_clean != "-":
                            actual_batches.add(p_clean)
                else:
                    actual_batches.add(no)
            batches = sorted(actual_batches)
            if len(batches) > 1:
                return f"{len(batches)} batch"
            elif len(batches) == 1:
                return batches[0]
        if self.batch_no == "MULTI-BATCH":
            return "Multi batch"
        return self.batch_no if (self.batch_no and self.batch_no != "-") else "-"

    @property
    def waiting_info(self):
        """Informasi durasi dokumen menunggu/tertahan beserta level warnanya."""
        today = utils.today()
        if self.status == "menunggu_qc":
            days = max(0, (today - self.receipt_date).days)
            label = "menunggu QC hari ini" if days == 0 else f"menunggu QC {days} hari"
            level = "danger" if days >= 3 else ("warning" if days >= 2 else "normal")
            return {"days": days, "label": label, "level": level, "is_waiting": True}
        elif self.status == "menunggu_approval":
            qc = self.qc
            ref = qc.created_at.date() if qc and qc.created_at else self.receipt_date
            days = max(0, (today - ref).days)
            label = "menunggu approval hari ini" if days == 0 else f"menunggu approval {days} hari"
            level = "danger" if days >= 2 else ("warning" if days >= 1 else "normal")
            return {"days": days, "label": label, "level": level, "is_waiting": True}
        elif self.status == "released":
            qc = self.qc
            ref = qc.approved_at.date() if qc and qc.approved_at else self.receipt_date
            days = max(0, (today - ref).days)
            label = "siap simpan hari ini" if days == 0 else f"belum disimpan {days} hari"
            level = "danger" if days >= 3 else ("warning" if days >= 2 else "normal")
            return {"days": days, "label": label, "level": level, "is_waiting": True}
        return {"days": 0, "label": "", "level": "normal", "is_waiting": False}

    @property
    def print_logs(self):
        """Riwayat pencetakan barcode label untuk dokumen penerimaan ini (dari audit log)."""
        from core.models import ActivityLog
        return ActivityLog.objects.filter(
            module="Barcode",
            description__contains=f"label: Dokumen {self.receipt_no}"
        ).select_related("user").order_by("-id")

    @property
    def print_count(self):
        return self.print_logs.count()

    @property
    def printed_boxes_count(self):
        return self.stock_boxes.filter(print_count__gt=0).count()

    @property
    def unprinted_boxes_count(self):
        return self.stock_boxes.filter(print_count=0).count()

    @property
    def is_all_barcode_printed(self):
        total = self.stock_boxes.count()
        return total > 0 and self.unprinted_boxes_count == 0

    @property
    def is_barcode_printed(self):
        return self.printed_boxes_count > 0 or self.print_count > 0

    @property
    def last_print_log(self):
        return self.print_logs.first()

    @property
    def latest_reprint_request(self):
        """Mengecek apakah ada permohonan cetak ulang dari staf gudang yang sedang menunggu persetujuan atasan."""
        from django.db.models import Q
        from core.models import ActivityLog
        doc_no = str(self.receipt_no)
        sj_no = str(self.delivery_note_no or "")

        q_filter = Q(description__contains=f"Dokumen {doc_no}")
        if sj_no:
            q_filter |= Q(description__contains=f"Dokumen {sj_no}")

        req_log = ActivityLog.objects.filter(
            module="Barcode",
            description__contains="Pengajuan cetak ulang barcode:"
        ).filter(q_filter).select_related("user").order_by("-id").first()

        if not req_log:
            return None

        # Cek apakah permohonan ini sudah disetujui setelahnya
        has_approved = ActivityLog.objects.filter(
            module="Barcode",
            description__contains="Cetak ulang barcode label: Dokumen",
            id__gt=req_log.id
        ).filter(q_filter).exists()

        if has_approved:
            return None
        return req_log

    def sync_po_fulfillment(self):
        """Sinkronkan status dan sisa PO berdasarkan kedatangan yang valid (bukan reject/retur)."""
        if self.schedule:
            self.schedule.update_fulfillment()
        elif self.po_number and self.material_id:
            sc = InboundSchedule.objects.filter(
                po_number__iexact=self.po_number,
                material_id=self.material_id,
            ).first()
            if sc:
                sc.update_fulfillment()

    def __str__(self):
        return self.receipt_no


class StockBox(TimeStampedModel):
    """Satu muatan fisik berbarcode (hasil auto-split penerimaan) yang membawa material & batch tertentu.

    Barcode dibuat otomatis saat dokumen penerimaan disimpan, dicetak sebagai label, lalu ditempel di muatan.
    Saat disimpan, muatan boleh dikaitkan ke palet permanen (``pallet``).
    status: terbuat | tersimpan | dialokasikan | habis
    """

    receipt = models.ForeignKey(Receipt, on_delete=models.CASCADE, related_name="stock_boxes")
    material = models.ForeignKey("master.Material", on_delete=models.PROTECT, related_name="stock_boxes")
    barcode = models.CharField(max_length=50, unique=True)
    batch_no = models.CharField(max_length=255)
    qty = models.PositiveIntegerField()
    received_date = models.DateField()
    status = models.CharField(max_length=20, default="terbuat")
    stored_at = models.DateTimeField(null=True, blank=True)
    # Palet permanen tempat muatan ini disimpan (diisi saat scan simpan). Tetap tercatat setelah muatan habis
    # sebagai riwayat; isi palet yang sebenarnya dihitung dari muatan berstatus tersimpan/dialokasikan.
    pallet = models.ForeignKey("master.Pallet", null=True, blank=True, on_delete=models.PROTECT, related_name="boxes")
    # Lokasi langsung (khusus muatan yang tidak memakai palet, mis. Solasi / Kabelties)
    location = models.ForeignKey("master.Location", null=True, blank=True, on_delete=models.SET_NULL, related_name="boxes", verbose_name="Lokasi (Langsung)")
    print_count = models.PositiveIntegerField(default=0, verbose_name="Jumlah Cetak Label")

    class Meta:
        indexes = [models.Index(fields=["material", "status"])]
        ordering = ["id"]

    def __str__(self):
        return self.barcode

    @property
    def is_printed(self) -> bool:
        return (self.print_count or 0) > 0

    @property
    def current_location(self):
        """Mengembalikan objek lokasi penyimpanan muatan ini.
        Jika diikat di palet dan palet memiliki lokasi, mengembalikan lokasi palet.
        Jika non-palet, mengembalikan lokasi langsung box.
        """
        if self.pallet and self.pallet.location:
            return self.pallet.location
        return self.location

    @property
    def current_location_code(self) -> str:
        loc = self.current_location
        return loc.code if loc else "-"

    @staticmethod
    def is_valid_barcode(code: str) -> bool:
        """True bila barcode sudah berformat YY3111NNNNNNN (mis. 2631110000001)."""
        import re

        return bool(code and re.match(r"^\d{2}3111\d{7}$", str(code)))

    @classmethod
    def make_barcode(cls, receipt_no: str = "", index: int = 1, qty: int = None, date=None) -> str:
        """Format barcode muatan: YY3111NNNNNNN (mis. 2631110000001).
        - YY: 2 digit tahun (mis. 26 untuk 2026)
        - 3111: kode tetap (tidak berubah)
        - NNNNNNN: counting 7 digit setiap kedatangan selama setahun (mulai 0000001)
        """
        import re

        ref_date = date or utils.today()
        yy = f"{ref_date.year % 100:02d}"
        prefix = f"{yy}3111"
        pattern = re.compile(rf"^{yy}3111(\d+)$")

        max_seq = 0
        for bc in cls.objects.filter(barcode__startswith=prefix).values_list("barcode", flat=True):
            m = pattern.match(bc or "")
            if m:
                seq = int(m.group(1))
                if seq > max_seq:
                    max_seq = seq

        next_seq = max_seq + 1 if max_seq > 0 else max(1, int(index or 1))
        candidate = f"{prefix}{next_seq:07d}"
        while cls.objects.filter(barcode=candidate).exists():
            next_seq += 1
            candidate = f"{prefix}{next_seq:07d}"
        return candidate
