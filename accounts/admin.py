from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class WmsUserAdmin(UserAdmin):
    list_display = ("username", "name", "role", "is_active")
    fieldsets = UserAdmin.fieldsets + (("WMS", {"fields": ("name", "role")}),)
    add_fieldsets = UserAdmin.add_fieldsets + (("WMS", {"fields": ("name", "role")}),)
