from django.contrib import admin

from .models import Allocation, Handover, HandoverExtraScan, HandoverLine, ProductionRequest, ProductionRequestItem

for model in (ProductionRequest, ProductionRequestItem, Allocation):
    admin.site.register(model)


class ReadOnlyAdmin(admin.ModelAdmin):
    """Berita acara serah terima disegel: admin hanya boleh melihat."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Handover)
class HandoverAdmin(ReadOnlyAdmin):
    list_display = ("number", "request", "status", "expected_boxes", "counted_boxes", "sender_name", "receiver_name")
    exclude = ("sender_signature", "receiver_signature")


@admin.register(HandoverLine)
class HandoverLineAdmin(ReadOnlyAdmin):
    list_display = ("handover", "barcode", "qty", "status")


@admin.register(HandoverExtraScan)
class HandoverExtraScanAdmin(ReadOnlyAdmin):
    list_display = ("handover", "barcode", "scanned_by", "scanned_at")
