from django.conf import settings
from django.db import models

from core import integrity
from core.models import TimeStampedModel


class QcInspection(TimeStampedModel):
    """Hasil QC + approval Supervisor."""

    receipt = models.ForeignKey("inbound.Receipt", on_delete=models.CASCADE, related_name="qc_inspections")
    inspector = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    photo = models.ImageField(upload_to="qc-photos", null=True, blank=True)
    sample_qty = models.PositiveIntegerField(default=0)
    chk_visual_condition = models.BooleanField(default=False)
    chk_no_contamination = models.BooleanField(default=False)
    chk_qty_matches_sj = models.BooleanField(default=False)
    chk_type_matches_sj = models.BooleanField(default=False)
    chk_doc_delivery_note = models.BooleanField(default=False)
    chk_doc_coa = models.BooleanField(default=False)
    chk_box_logo = models.BooleanField(default=False)
    result = models.CharField(max_length=10)  # lolos | reject
    notes = models.TextField(null=True, blank=True)
    approval_status = models.CharField(max_length=15, default="menunggu")  # menunggu | disetujui | ditolak
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approval_notes = models.TextField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    def check_values(self):
        return {k: getattr(self, k) for k in CHECKS}


class QcSample(TimeStampedModel):
    """Form sampling QC: satu baris per batch pada penerimaan."""

    inspection = models.ForeignKey(QcInspection, on_delete=models.CASCADE, related_name="samples")
    batch_no = models.CharField(max_length=50)
    batch_qty = models.PositiveIntegerField()  # jumlah batch yang diterima (snapshot)
    sample_qty = models.PositiveIntegerField()  # jumlah yang disampling
    defect_qty = models.PositiveIntegerField(default=0)  # jumlah sampel cacat / tidak sesuai
    notes = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        ordering = ["id"]


class SampleHandover(TimeStampedModel):
    """Berita acara serah terima SAMPEL (QC menentukan jumlah -> Gudang menyerahkan; bertanda tangan, bersegel).

    Alur:  QC menentukan jumlah sampel per batch dari penerimaan, lalu menandatangani permintaan
           (TTD + konfirmasi password; disimpan di kolom ``sender_*``) -> Gudang menyiapkan sampel sesuai jumlah
           yang diminta QC lalu menandatangani penyerahannya (TTD + konfirmasi password; kolom ``receiver_*``).
           Hanya QC yang mengisi kuantiti sampling; gudang hanya menyerahkan fisik.

    status: dikirim (diminta QC, menunggu diserahkan) | diterima (sudah diserahkan gudang, selesai)
    ``qty_sent`` = jumlah diminta QC; ``qty_received`` = jumlah diserahkan gudang.
    Dua segel HMAC (sender_seal, final_seal) mengunci isi dan tanda tangan; periksa lewat ``verify()``.
    """

    number = models.CharField(max_length=30, unique=True)
    receipt = models.ForeignKey("inbound.Receipt", on_delete=models.PROTECT, related_name="sample_handovers")
    status = models.CharField(max_length=10, default="dikirim", db_index=True)

    # --- pengirim (gudang)
    sent_qty = models.PositiveIntegerField(default=0)
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    sender_name = models.CharField(max_length=255, blank=True, default="")
    sender_shift = models.CharField(max_length=6, blank=True, default="")
    sender_note = models.CharField(max_length=500, blank=True, default="")
    sender_signature = models.TextField(blank=True, default="")
    sender_signed_at = models.DateTimeField(null=True, blank=True)
    sender_ip = models.GenericIPAddressField(null=True, blank=True)
    sender_seal = models.CharField(max_length=64, blank=True, default="")

    # --- penerima (QC)
    received_qty = models.PositiveIntegerField(default=0)
    receiver = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    receiver_name = models.CharField(max_length=255, blank=True, default="")
    receiver_shift = models.CharField(max_length=6, blank=True, default="")
    receiver_note = models.CharField(max_length=500, blank=True, default="")
    receiver_signature = models.TextField(blank=True, default="")
    receiver_signed_at = models.DateTimeField(null=True, blank=True)
    receiver_ip = models.GenericIPAddressField(null=True, blank=True)
    final_seal = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.number

    @property
    def has_discrepancy(self) -> bool:
        return self.status == "selisih"

    @property
    def diff_qty(self) -> int:
        """Selisih total (diterima - dikirim); negatif = QC menerima lebih sedikit."""
        return self.received_qty - self.sent_qty

    # ---- segel
    def _sent_manifest(self):
        return sorted((ln.batch_no, ln.qty_sent) for ln in self.lines.all())

    def _received_manifest(self):
        return sorted((ln.batch_no, ln.qty_received if ln.qty_received is not None else -1) for ln in self.lines.all())

    def compute_sender_seal(self) -> str:
        return integrity.digest(
            "SS-KIRIM", self.number, self.receipt.receipt_no, self.sender_name, self.sender_shift,
            self.sender_signed_at.isoformat() if self.sender_signed_at else "",
            integrity.sha256(self.sender_signature), integrity.canonical(self._sent_manifest()),
            self.sender_note, self.sent_qty,
        )

    def compute_final_seal(self) -> str:
        return integrity.digest(
            "SS-TERIMA", self.sender_seal, self.receiver_name, self.receiver_shift,
            self.receiver_signed_at.isoformat() if self.receiver_signed_at else "",
            integrity.sha256(self.receiver_signature), integrity.canonical(self._received_manifest()),
            self.receiver_note, self.received_qty,
        )

    def verify(self) -> list[str]:
        """Daftar kosong = utuh; selain itu berisi temuan manipulasi."""
        problems = []
        if self.sender_seal and self.compute_sender_seal() != self.sender_seal:
            problems.append("Segel pengirim tidak cocok: jumlah sampel, catatan, atau tanda tangan gudang telah diubah.")
        if self.final_seal and self.compute_final_seal() != self.final_seal:
            problems.append("Segel penerima tidak cocok: hasil hitung, catatan, atau tanda tangan QC telah diubah.")
        return problems


class SampleHandoverLine(TimeStampedModel):
    """Satu baris per batch pada serah terima sampel."""

    handover = models.ForeignKey(SampleHandover, on_delete=models.CASCADE, related_name="lines")
    batch_no = models.CharField(max_length=50)
    batch_qty = models.PositiveIntegerField()  # jumlah batch yang diterima (snapshot, untuk konteks)
    qty_sent = models.PositiveIntegerField()
    qty_received = models.PositiveIntegerField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["handover", "batch_no"], name="uniq_sample_handover_batch")]

    @property
    def diff(self):
        return None if self.qty_received is None else self.qty_received - self.qty_sent


class SupplierReturn(TimeStampedModel):
    receipt = models.ForeignKey("inbound.Receipt", on_delete=models.CASCADE, related_name="supplier_returns")
    qty = models.PositiveIntegerField()
    reason = models.CharField(max_length=255)
    photo = models.FileField(upload_to="returns/%Y/%m/", null=True, blank=True, verbose_name="Foto Bukti Kerusakan")
    status = models.CharField(max_length=15, default="diproses")  # diproses | diretur
    returned_at = models.DateTimeField(null=True, blank=True)


class SampleReturn(TimeStampedModel):
    """Pengembalian sisa sampel dari QC ke Gudang.

    Alur:
      1. QC mengajukan pengembalian sisa sampel (status: 'menunggu').
      2. Gudang memeriksa barang fisik dan mengklik 'Setujui Pengembalian' (status: 'disetujui').
      3. Stok muatan gudang (StockBox) otomatis bertambah kembali dan mutasi stok inbound dicatat.
    """

    number = models.CharField(max_length=30, unique=True)
    handover = models.ForeignKey(SampleHandover, on_delete=models.CASCADE, related_name="returns", null=True, blank=True)
    receipt = models.ForeignKey("inbound.Receipt", on_delete=models.PROTECT, related_name="sample_returns")
    status = models.CharField(max_length=15, default="menunggu", db_index=True)  # menunggu | disetujui | ditolak

    # Pengaju (QC)
    return_qty = models.PositiveIntegerField(default=0)
    returned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    returner_name = models.CharField(max_length=255, blank=True, default="")
    reason = models.CharField(max_length=500, blank=True, default="Pengembalian sisa sampel pengujian")
    notes = models.TextField(blank=True, default="")

    # Persetujuan (Gudang)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approver_name = models.CharField(max_length=255, blank=True, default="")
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.number


class SampleReturnLine(TimeStampedModel):
    sample_return = models.ForeignKey(SampleReturn, on_delete=models.CASCADE, related_name="lines")
    box = models.ForeignKey("inbound.StockBox", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    batch_no = models.CharField(max_length=50)
    qty = models.PositiveIntegerField()
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["id"]


# Standar item pengecekan QC (Visual & Dokumen) — urutan dipakai form, approval & cetak
CHECKS = {
    "chk_visual_condition": "Kondisi fisik barang sesuai",
    "chk_no_contamination": "Tidak ada kontaminasi",
    "chk_qty_matches_sj": "Jumlah fisik sesuai surat jalan",
    "chk_type_matches_sj": "Jenis fisik barang sesuai surat jalan",
    "chk_doc_delivery_note": "Tanggal surat jalan sesuai",
    "chk_doc_coa": "CoA terlampir",
    "chk_box_logo": "Logo / label muatan sesuai",
}
