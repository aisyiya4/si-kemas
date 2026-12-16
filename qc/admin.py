from django.contrib import admin

from .models import QcInspection, SupplierReturn

admin.site.register(QcInspection)
admin.site.register(SupplierReturn)
