from django.contrib import admin

from .models import ActivityLog, Notification


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    """Jejak audit: hanya baca (rantai hash tidak boleh diubah dari admin)."""

    list_display = ("seq", "created_at", "actor", "module", "description")
    list_filter = ("module",)
    search_fields = ("description", "actor")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(Notification)
