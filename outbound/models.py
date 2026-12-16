from django.conf import settings
from django.db import models

from core import integrity
from core.models import AppendOnlyModel, TimeStampedModel


class ProductionRequest(TimeStampedModel):
    """status: diajukan | diproses | double_check | siap_dikirim | dikirim | selesai | dibatalkan"""

    request_no = models.CharField(max_length=30, unique=True)
    department = models.CharField(max_length=50)
    request_date = models.DateField()
    needed_at = models.DateTimeField(null=True, blank=True)
    method = models.CharField(max_length=4, null=True, blank=True)  # FIFO | FEFO
    status = models.CharField(max_length=20, default="diajukan", db_index=True)
    notes = models.TextField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    # --- Checklist Kondisi Fisik (Standar Bon Bahan Packing PT. Santos Jaya Abadi)
    chk_no_defect = models.BooleanField("Tidak terdapat cacat", default=False)
    chk_qty_match = models.BooleanField("Jumlah fisik sesuai", default=False)
    chk_no_pest = models.BooleanField("Tidak ditemukannya hama", default=False)
    chk_clean_halal = models.BooleanField("Barang bersih dari kotoran dan najis", default=False)

    @property
    def requester(self):
        return self.requested_by

    @property
    def items_summary(self):
        from core.templatetags.wms import idnum

        return ", ".join(f"{i.material.name} {idnum(i.qty)}" for i in self.items.all())

    @property
    def total_qty(self):
        return sum(i.qty for i in self.items.all())

    @property
    def current_handover(self):
        """Berita acara serah terima permintaan ini (atau None)."""
        return getattr(self, "handover", None) if hasattr(self, "handover") else None


class ProductionRequestItem(TimeStampedModel):
    request = models.ForeignKey(ProductionRequest, on_delete=models.CASCADE, related_name="items", db_column="production_request_id")
    material = models.ForeignKey("master.Material", on_delete=models.PROTECT)
    qty = models.PositiveIntegerField()

    class Meta:
        ordering = ["id"]

    @property
    def allocation_summary(self):
        return ", ".join(f"{a.stock_box.barcode}{' @' + a.stock_box.pallet.barcode if a.stock_box.pallet_id else ''} ({a.qty})" for a in self.allocations.all())


class Allocation(TimeStampedModel):
    """Alokasi muatan ke item permintaan (hasil FIFO/FEFO). status: dialokasikan | terverifikasi | diserahkan"""

    item = models.ForeignKey(ProductionRequestItem, on_delete=models.CASCADE, related_name="allocations", db_column="production_request_item_id")
    stock_box = models.ForeignKey("inbound.StockBox", on_delete=models.PROTECT, related_name="allocations")
    qty = models.PositiveIntegerField()
    status = models.CharField(max_length=15, default="dialokasikan")
    override_reason = models.CharField(max_length=255, null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    handed_over_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


# ================================================================ Serah terima (berita acara bertanda tangan)
class Handover(TimeStampedModel):
    """Berita acara serah terima Gudang -> Produksi.

    Alur:  gudang memindai tiap muatan yang dikirim, menandatangani (TTD pengirim, stok berkurang)
           -> produksi memindai muatan yang benar-benar diterima (hitung buta), menandatangani (TTD penerima)
           -> selisih (muatan yang tidak terpindai) langsung diketahui gudang & kepala.

    status: disiapkan | dikirim | selesai | selisih | selisih_selesai
    Dua segel HMAC (sender_seal, final_seal) mengunci isi pengiriman & penerimaan beserta tanda tangannya.
    """

    number = models.CharField(max_length=30, unique=True)
    request = models.OneToOneField(ProductionRequest, on_delete=models.PROTECT, related_name="handover")
    status = models.CharField(max_length=16, default="disiapkan", db_index=True)

    # --- pengirim (gudang)
    expected_boxes = models.PositiveIntegerField(default=0)
    expected_qty = models.PositiveIntegerField(default=0)
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    sender_name = models.CharField(max_length=255, blank=True, default="")
    sender_shift = models.CharField(max_length=6, blank=True, default="")
    sender_signature = models.TextField(blank=True, default="")
    sender_signed_at = models.DateTimeField(null=True, blank=True)
    sender_ip = models.GenericIPAddressField(null=True, blank=True)
    sender_seal = models.CharField(max_length=64, blank=True, default="")

    # --- penerima (produksi)
    counted_boxes = models.PositiveIntegerField(default=0)
    counted_qty = models.PositiveIntegerField(default=0)
    receiver = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    receiver_name = models.CharField(max_length=255, blank=True, default="")
    receiver_shift = models.CharField(max_length=6, blank=True, default="")
    receiver_signature = models.TextField(blank=True, default="")
    receiver_signed_at = models.DateTimeField(null=True, blank=True)
    receiver_ip = models.GenericIPAddressField(null=True, blank=True)
    receiver_note = models.CharField(max_length=500, blank=True, default="")
    final_seal = models.CharField(max_length=64, blank=True, default="")

    # --- Checklist Kondisi Fisik (Standar Bon Bahan Packing PT. Santos Jaya Abadi)
    chk_no_defect = models.BooleanField("Tidak terdapat cacat", default=False)
    chk_qty_match = models.BooleanField("Jumlah fisik sesuai", default=False)
    chk_no_pest = models.BooleanField("Tidak ditemukannya hama", default=False)
    chk_clean_halal = models.BooleanField("Barang bersih dari kotoran dan najis", default=False)
    checklist_checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.number

    # ---- status
    @property
    def has_discrepancy(self) -> bool:
        return self.status in ("selisih", "selisih_selesai")

    @property
    def missing_boxes(self) -> int:
        return max(0, self.expected_boxes - self.counted_boxes)

    @property
    def missing_qty(self) -> int:
        return max(0, self.expected_qty - self.counted_qty)

    # ---- segel
    def _sent_manifest(self):
        return sorted((ln.barcode, ln.qty, ln.material_id) for ln in self.lines.all())

    def _received_manifest(self):
        return sorted(
            (ln.barcode, ln.received_at.isoformat() if ln.received_at else "", ln.received_by_id or "")
            for ln in self.lines.all()
        )

    def compute_sender_seal(self) -> str:
        return integrity.digest(
            "HV-KIRIM", self.number, self.request.request_no, self.sender_name, self.sender_shift,
            self.sender_signed_at.isoformat() if self.sender_signed_at else "",
            integrity.sha256(self.sender_signature), integrity.canonical(self._sent_manifest()),
            self.expected_boxes, self.expected_qty,
        )

    def compute_final_seal(self) -> str:
        extras = sorted(x.barcode for x in self.extra_scans.all())
        return integrity.digest(
            "HV-TERIMA", self.sender_seal, self.receiver_name, self.receiver_shift,
            self.receiver_signed_at.isoformat() if self.receiver_signed_at else "",
            integrity.sha256(self.receiver_signature), integrity.canonical(self._received_manifest()),
            integrity.canonical(extras), self.receiver_note, self.counted_boxes, self.counted_qty,
        )

    def verify(self) -> list[str]:
        """Periksa segel. Daftar kosong = utuh; selain itu berisi temuan manipulasi."""
        problems = []
        if self.sender_seal and self.compute_sender_seal() != self.sender_seal:
            problems.append("Segel pengirim tidak cocok: daftar muatan, jumlah, atau tanda tangan pengirim telah diubah.")
        if self.final_seal and self.compute_final_seal() != self.final_seal:
            problems.append("Segel penerima tidak cocok: hasil hitung, catatan, atau tanda tangan penerima telah diubah.")
        return problems


class HandoverLine(TimeStampedModel):
    """Satu muatan dalam berita acara. status: siap | dikirim | diterima | selisih | ditemukan | hilang"""

    handover = models.ForeignKey(Handover, on_delete=models.CASCADE, related_name="lines")
    allocation = models.OneToOneField(Allocation, on_delete=models.PROTECT, related_name="handover_line")
    box = models.ForeignKey("inbound.StockBox", on_delete=models.PROTECT, related_name="handover_lines")
    material = models.ForeignKey("master.Material", on_delete=models.PROTECT)
    barcode = models.CharField(max_length=50)  # salinan barcode saat dikirim
    qty = models.PositiveIntegerField()
    status = models.CharField(max_length=10, default="siap")

    scanned_out_at = models.DateTimeField()
    scanned_out_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    received_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    resolution_note = models.CharField(max_length=300, blank=True, default="")
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["handover", "barcode"], name="uniq_handover_barcode")]


class HandoverExtraScan(AppendOnlyModel, TimeStampedModel):
    """Muatan yang dipindai produksi tetapi TIDAK ada dalam pengiriman (muatan asing) — bukti, tidak bisa dihapus."""

    handover = models.ForeignKey(Handover, on_delete=models.CASCADE, related_name="extra_scans")
    barcode = models.CharField(max_length=50)
    scanned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    scanned_at = models.DateTimeField()

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["handover", "barcode"], name="uniq_handover_extra")]
