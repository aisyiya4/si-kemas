from django.urls import path

from . import audit_views, inbox, views

urlpatterns = [
    path("", views.home),
    path("dashboard", views.dashboard, name="dashboard"),
    path("dashboard/3d", views.dashboard_3d, name="dashboard.3d"),
    path("dashboard/monitor", views.dashboard_3d, name="dashboard.monitor"),
    path("dashboard/data", views.dashboard_data, name="dashboard.data"),
    path("lookup/box", views.lookup_box, name="lookup.box"),
    path("lookup/pallet", views.lookup_pallet, name="lookup.pallet"),
    path("api/gsheets/sync/", views.gsheets_sync, name="api.gsheets.sync"),
    # inbox / notifikasi
    path(r"inbox", inbox.inbox_index, name="inbox.index"),
    path("inbox/poll", inbox.inbox_poll, name="inbox.poll"),
    path("inbox/baca-semua", inbox.inbox_read_all, name="inbox.read_all"),
    path("inbox/<int:pk>/buka", inbox.inbox_open, name="inbox.open"),
    path("inbox/<int:pk>/baca", inbox.inbox_read, name="inbox.read"),
    # audit & integritas
    path("audit", audit_views.audit_index, name="audit.index"),
    path("audit/login-logout", audit_views.audit_login_logout, name="audit.login_logout"),
    path("audit/rekonsiliasi-buku-besar", audit_views.audit_reconcile_ledger, name="audit.reconcile_ledger"),
    path("audit/sinkronkan", audit_views.audit_sync_all, name="audit.sync_all"),
]