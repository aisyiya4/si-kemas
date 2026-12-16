"""Inbox notifikasi: daftar, tandai dibaca, dan endpoint polling untuk lonceng & toast realtime."""
import datetime

from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import shifts, utils
from .decorators import roles
from .models import Notification
from .utils import back


def _item(n: Notification) -> dict:
    return {
        "id": n.id, "kind": n.kind, "kind_label": Notification.KINDS.get(n.kind, n.kind), "level": n.level,
        "title": n.title, "body": n.body, "url": n.url, "unread": n.unread,
        "time": n.created_at.strftime("%H:%M"), "date": n.created_at.strftime("%d/%m"),
    }


@roles()
def inbox_index(request):
    flt = request.GET.get("f", "unread")
    role_flt = request.GET.get("role", "")

    # Kepala (Superadmin) dapat memantau notifikasi per-role
    if request.user.role == "kepala" and role_flt in ("gudang", "produksi", "qc"):
        base_qs = Notification.objects.filter(user__role=role_flt)
    elif request.user.role == "kepala" and request.GET.get("view_all") == "1":
        base_qs = Notification.objects.all()
    else:
        # User role gudang/produksi/qc hanya melihat notifikasi miliknya sendiri
        base_qs = Notification.objects.filter(user=request.user)

    counts = {
        "all": base_qs.count(),
        "unread": base_qs.filter(read_at__isnull=True).count(),
    }

    qs = base_qs
    if flt == "unread":
        qs = qs.filter(read_at__isnull=True)
    elif flt in Notification.KINDS:
        qs = qs.filter(kind=flt)

    page = Paginator(qs, 20).get_page(request.GET.get("page"))

    # Filter jenis notifikasi sesuai role aktif
    user_role = request.user.role if not (request.user.role == "kepala" and role_flt) else role_flt
    if user_role == "gudang":
        allowed_kinds = ["permintaan", "kirim", "selisih", "sampel"]
    elif user_role == "produksi":
        allowed_kinds = ["kirim", "status", "selisih"]
    elif user_role == "qc":
        allowed_kinds = ["sampel"]
    else:
        allowed_kinds = [k for k in Notification.KINDS if k != "sistem"]

    filters = [
        ("unread", "Belum dibaca", counts["unread"]),
        ("all", "Semua", counts["all"]),
    ] + [
        (k, Notification.KINDS[k], base_qs.filter(kind=k).count())
        for k in allowed_kinds
        if k in Notification.KINDS
    ]

    role_tabs = []
    if request.user.role == "kepala":
        role_tabs = [
            ("", "Saya", Notification.objects.filter(user=request.user).count()),
            ("gudang", "Gudang", Notification.objects.filter(user__role="gudang").count()),
            ("produksi", "Produksi", Notification.objects.filter(user__role="produksi").count()),
            ("qc", "QC", Notification.objects.filter(user__role="qc").count()),
        ]

    return render(
        request,
        "inbox/index.html",
        {
            "page_obj": page,
            "items": page.object_list,
            "flt": flt,
            "filters": filters,
            "counts": counts,
            "user_role": request.user.role,
            "role_flt": role_flt,
            "role_tabs": role_tabs,
        },
    )


@roles()
@require_POST
def inbox_open(request, pk):
    """Tandai dibaca lalu buka tautan tujuan pesan."""
    n = get_object_or_404(Notification, pk=pk, user=request.user)
    if n.read_at is None:
        n.read_at = utils.now()
        n.save(update_fields=["read_at"])
    return redirect(n.url or "inbox.index")


@roles()
@require_POST
def inbox_read(request, pk):
    n = get_object_or_404(Notification, pk=pk, user=request.user)
    if n.read_at is None:
        n.read_at = utils.now()
        n.save(update_fields=["read_at"])
    return back(request, "inbox.index")


@roles()
@require_POST
def inbox_read_all(request):
    Notification.objects.filter(user=request.user, read_at__isnull=True).update(read_at=utils.now())
    if request.headers.get("Accept") == "application/json" or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"ok": True, "unread": 0})
    return back(request, "inbox.index")


@roles()
def inbox_poll(request):
    """Dipanggil berkala oleh header: jumlah belum dibaca, pesan terbaru, jam server, dan sisa waktu shift."""
    mine = Notification.objects.filter(user=request.user)
    latest = list(mine.order_by("-id")[:6])
    now = utils.now()
    snap = shifts.snapshot(now)
    if request.user.shift_bound:
        end = request.session.get("shift_end")
        if end:  # tampilkan batas shift sesi (bukan sekadar shift yang kebetulan berjalan)
            left = max(0, int((datetime.datetime.fromisoformat(end) - now).total_seconds()))
            snap["seconds_left"] = left
    return JsonResponse({
        "ok": True,
        "unread": mine.filter(read_at__isnull=True).count(),
        "latest_id": latest[0].id if latest else 0,
        "items": [_item(n) for n in latest],
        "server_time": now.isoformat(),
        "shift": snap,
    })
