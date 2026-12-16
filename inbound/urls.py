from django.urls import path

from . import views

urlpatterns = [
    path("inbound/jadwal", views.schedules_index, name="schedules.index"),
    path("inbound/jadwal/<int:pk>/datang", views.schedules_arrive, name="schedules.arrive"),
    path("inbound/jadwal/<int:pk>/hapus", views.schedules_destroy, name="schedules.destroy"),
    path("inbound/dokumen", views.receipts_index, name="receipts.index"),
    path("inbound/dokumen/import-excel", views.receipts_import_excel, name="receipts.import_excel"),
    path("inbound/dokumen/baru", views.receipts_create, name="receipts.create"),
    path("inbound/dokumen/<int:pk>", views.receipts_show, name="receipts.show"),
    path("inbound/dokumen/<int:pk>/ikat-palet", views.receipts_assign_pallet, name="receipts.assign_pallet"),
    path("inbound/dokumen/<int:pk>/simpan-rak", views.receipts_assign_rack, name="receipts.assign_rack"),
    path("inbound/dokumen/<int:pk>/retur", views.receipts_reject_and_return, name="receipts.reject_return"),
    path("inbound/dokumen/<int:pk>/setujui-checklist", views.receipts_approve_checklist, name="receipts.approve_checklist"),
    path("inbound/dokumen/<int:pk>/upload-lampiran", views.receipts_upload_docs, name="receipts.upload_docs"),
    path("inbound/dokumen/<int:pk>/setujui-ganti-lampiran", views.receipts_approve_doc_replacement, name="receipts.approve_doc_replacement"),
    path("inbound/dokumen/<int:pk>/tolak-ganti-lampiran", views.receipts_reject_doc_replacement, name="receipts.reject_doc_replacement"),
    path("inbound/dokumen/<int:pk>/cetak-checklist", views.receipts_print_checklist, name="receipts.print_checklist"),
    path("inbound/dokumen/<int:pk>/koreksi-kuantiti", views.receipts_edit_qty, name="receipts.edit_qty"),
    path("inbound/dokumen/<int:pk>/minta-cetak-ulang", views.receipts_request_reprint, name="receipts.request_reprint"),
    path("inbound/dokumen/<int:pk>/approve-cetak-ulang", views.receipts_approve_reprint, name="receipts.approve_reprint"),
    path("inbound/dokumen/<int:pk>/label", views.labels_show, name="labels.show"),
    path("inbound/kotak", views.putaway_index, name="putaway.index"),
    path("inbound/putaway", views.putaway_index, name="receipts.putaway"),
    path("inbound/kotak/simpan", views.putaway_store, name="putaway.store"),
    path("inbound/putaway/simpan", views.putaway_store, name="receipts.putaway.store"),
    path("inbound/kotak/<int:pk>/scan", views.putaway_scan, name="putaway.scan"),
    path("api/schedules/<int:pk>/", views.api_schedule_detail, name="api.schedules.detail"),
    path("api/erp/outstanding-po/", views.api_erp_outstanding_po, name="api.erp.outstanding_po"),
]
