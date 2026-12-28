"""Rute Quality Control.

Pemeriksaan QC dan **serah terima sampel Gudang -> QC** dilayani sebagai satu modul di bawah
prefiks ``/qc`` supaya keduanya tampil sebagai satu rangkaian kerja bagi pengguna:
antrean QC (``/qc``) memuat sekaligus daftar sampel yang perlu diserahkan & diterima.
"""
from django.urls import path

from . import sample, views

urlpatterns = [
    # --- antrean & pemeriksaan
    path("qc", views.queue, name="qc.queue"),
    path("qc/riwayat", views.history, name="qc.history"),
    path("qc/approval", views.approvals, name="qc.approvals"),
    path("qc/retur", views.returns, name="qc.returns"),
    path("qc/retur/<int:pk>/selesai", views.mark_returned, name="qc.returned"),
    path("qc/retur/<int:pk>/kandidat", views.return_exchange_candidates, name="qc.return.candidates"),
    path("qc/retur/<int:pk>/tukar-guling", views.return_exchange, name="qc.return.exchange"),

    # --- serah terima sampel (harus sebelum rute generik "qc/<int:pk>/...")
    path("qc/scan", sample.sample_scan_page, name="qc.scan"),
    path("qc/sampel", sample.sample_index, name="qc.samples"),
    path("qc/sampel/riwayat", sample.sample_history, name="qc.sample.history"),
    path("qc/sampel/ambil", sample.sample_take_box, name="qc.sample.take"),
    path("qc/sampel/form", sample.sample_form, name="qc.sample.form"),
    path("qc/sampel/baru/<int:receipt_pk>", sample.sample_form, name="qc.sample.new"),
    path("qc/sampel/baru/<int:receipt_pk>/penyerahan", sample.sample_handover_form, name="qc.sample.handover"),
    path("qc/sampel/baru/<int:receipt_pk>/kirim", sample.sample_store, name="qc.samples.request"),
    path("qc/sampel/<int:pk>", sample.sample_show, name="qc.sample.show"),
    path("qc/sampel/<int:pk>/setujui", sample.sample_approve_take, name="qc.sample.approve"),
    path("qc/sampel/<int:pk>/terima", sample.sample_receive, name="qc.sample.receive"),
    path("qc/sampel/<int:pk>/terima/tanda-tangan", sample.sample_sign, name="qc.sample.sign"),
    path("qc/sampel/<int:pk>/cetak", sample.sample_print, name="qc.sample.print"),

    # --- pengembalian sampel (QC mengembalikan sisa sampel -> Gudang menyetujui)
    path("qc/sampel/<int:receipt_pk>/retur", sample.sample_return_form, name="qc.sample.return.form"),
    path("qc/sampel/<int:receipt_pk>/retur/kirim", sample.sample_return_create, name="qc.sample.return.create"),
    path("qc/retur-sampel/<int:pk>/setujui", sample.sample_return_approve, name="qc.sample.return.approve"),
    path("qc/retur-sampel/<int:pk>/tolak", sample.sample_return_reject, name="qc.sample.return.reject"),

    # --- rute per dokumen / per pemeriksaan
    path("qc/periksa", views.inspect_next, name="qc.inspect.next"),
    path("qc/<int:pk>/periksa", views.form, name="qc.form"),
    path("qc/<int:pk>/approval", views.decide, name="qc.decide"),
    path("qc/<int:pk>/print", views.print_form, name="qc.print"),
]
