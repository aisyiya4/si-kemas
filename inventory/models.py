from django.conf import settings
from django.db import models

from core.models import AppendOnlyModel, TimeStampedModel


class StockMovement(AppendOnlyModel, TimeStampedModel):
    """Buku besar stok (append-only): sumber tunggal statistik & riwayat. type: inbound | outbound | adjustment.

    Koreksi dilakukan dengan menambah baris baru, bukan mengubah / menghapus baris lama.
    """

    type = models.CharField(max_length=15)
    material = models.ForeignKey("master.Material", on_delete=models.PROTECT)
    stock_box = models.ForeignKey("inbound.StockBox", null=True, blank=True, on_delete=models.SET_NULL)
    qty = models.IntegerField()  # bertanda: + masuk, - keluar
    reference = models.CharField(max_length=50, null=True, blank=True)
    notes = models.CharField(max_length=255, null=True, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        indexes = [models.Index(fields=["type", "created_at"])]
        ordering = ["-created_at", "-id"]


class StockOpname(TimeStampedModel):
    """status: freeze | penghitungan | rekonsiliasi | menunggu_approval | selesai | dibatalkan"""

    code = models.CharField(max_length=30, unique=True)
    status = models.CharField(max_length=20, default="freeze")
    frozen_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    notes = models.TextField(null=True, blank=True)

    @property
    def starter(self):
        return self.started_by


class StockOpnameItem(TimeStampedModel):
    opname = models.ForeignKey(StockOpname, on_delete=models.CASCADE, related_name="items", db_column="stock_opname_id")
    stock_box = models.ForeignKey("inbound.StockBox", on_delete=models.CASCADE)
    system_qty = models.PositiveIntegerField()  # disembunyikan dari petugas saat hitung buta
    counted_qty = models.PositiveIntegerField(null=True, blank=True)
    variance = models.IntegerField(null=True, blank=True)
    reason = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        ordering = ["id"]
