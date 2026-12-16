from django.contrib import admin

from .models import InboundSchedule, Receipt, StockBox

for model in (InboundSchedule, Receipt):
    admin.site.register(model)


@admin.register(StockBox)
class StockBoxAdmin(admin.ModelAdmin):
    """Stok hanya boleh berubah lewat transaksi (scan), bukan lewat admin."""

    list_display = ("barcode", "material", "batch_no", "qty", "status")
    search_fields = ("barcode", "batch_no")
    list_filter = ("status", "material")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
