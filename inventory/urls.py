from django.urls import path

from . import views

urlpatterns = [
    path("inventory/stok", views.stock_index, name="inventory.stock"),
    path("inventory/stok/rekap-sheets", views.stock_sheets_data, name="inventory.stock.sheets"),
    path("inventory/opname", views.opname_index, name="opname.index"),
    path("inventory/opname/<int:pk>", views.opname_show, name="opname.show"),
    path("inventory/opname/<int:pk>/ekspor", views.opname_export, name="opname.export"),
    path("inventory/stok/ekspor", views.stock_export, name="stock.export"),
    path("inventory/opname/<int:pk>/hitung", views.opname_count, name="opname.count"),
    path("inventory/opname/<int:pk>/rekonsiliasi", views.opname_reconcile, name="opname.reconcile"),
    path("inventory/opname/<int:pk>/batal", views.opname_cancel, name="opname.cancel"),
    path("inventory/opname/<int:pk>/approval", views.opname_approve, name="opname.approve"),
    path("inventory/cek-palet", views.pallet_check, name="pallets.check"),
    path("inventory/riwayat", views.history_index, name="history.index"),
]
