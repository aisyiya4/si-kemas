from django.contrib import admin

from .models import Category, Material, Pallet, Supplier

for model in (Category, Material, Pallet, Supplier):
    admin.site.register(model)
