from django.urls import path

from . import handover, views

urlpatterns = [
    # --- sisi produksi
    path("permintaan", views.requests_index, name="requests.index"),
    path("permintaan/baru", views.requests_create, name="requests.create"),
    path("permintaan/<int:pk>", views.requests_show, name="requests.show"),
    path("permintaan/<int:pk>/batal", views.requests_cancel, name="requests.cancel"),
    path("permintaan/<int:pk>/terima", handover.receive_page, name="handover.receive"),
    path("permintaan/<int:pk>/terima/scan", handover.receive_scan, name="handover.receive.scan"),
    path("permintaan/<int:pk>/terima/ringkasan", handover.receive_summary, name="handover.receive.summary"),
    path("permintaan/<int:pk>/terima/tanda-tangan", handover.receive_sign, name="handover.receive.sign"),
    # --- sisi gudang
    path("outbound", views.outbound_index, name="outbound.index"),
    path("outbound/<int:pk>", views.outbound_show, name="outbound.show"),
    path("outbound/<int:pk>/scan", views.outbound_scan, name="outbound.scan"),
    path("outbound/<int:pk>/proses", views.outbound_process, name="outbound.process"),
    path("outbound/<int:pk>/alokasi", views.outbound_allocate, name="outbound.allocate"),
    path("outbound/<int:pk>/checklist", views.outbound_checklist, name="outbound.checklist"),
    path("outbound/<int:pk>/double-check", views.outbound_verify, name="outbound.verify"),
    path("outbound/<int:pk>/serah-terima", handover.dispatch_page, name="handover.dispatch"),
    path("outbound/<int:pk>/serah-terima/scan", handover.dispatch_scan, name="handover.dispatch.scan"),
    path("outbound/<int:pk>/serah-terima/tanda-tangan", handover.dispatch_sign, name="handover.dispatch.sign"),
    # --- bukti serah terima
    path("serah-terima", handover.handover_index, name="handover.index"),
    path("serah-terima/cetak-harian", handover.handover_daily_print, name="handover.daily_print"),
    path("serah-terima/selisih/ekspor", handover.discrepancy_export, name="handover.discrepancy.export"),
    path("serah-terima/<int:pk>", handover.handover_show, name="handover.show"),
    path("serah-terima/<int:pk>/cetak", handover.handover_print, name="handover.print"),
    path("serah-terima/<int:pk>/baris/<int:line_pk>/selesaikan", handover.line_resolve, name="handover.resolve"),
]
