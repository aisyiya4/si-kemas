from django.contrib import admin

from .models import StockMovement, StockOpname, StockOpnameItem

for model in (StockOpname, StockOpnameItem):
    admin.site.register(model)


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    """Buku besar stok: hanya baca."""

    list_display = ("created_at", "type", "material", "qty", "reference", "user")
    list_filter = ("type", "material")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
