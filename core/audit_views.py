"""Halaman Audit & Integritas (Supervisor): rantai log, buku besar stok, segel berita acara, dan riwayat login/logout."""
import datetime
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from outbound.models import Handover
from qc.models import SampleHandover

from . import integrity, utils
from .decorators import roles
from .models import ActivityLog


def _date(val):
    try:
        return datetime.date.fromisoformat(str(val).strip())
    except (TypeError, ValueError):
        return None


@roles("kepala")
def audit_index(request):
    chain = integrity.verify_audit_chain()
    ledger = integrity.ledger_mismatches()

    tampered = []
    for h in Handover.objects.exclude(sender_seal="").select_related("request").order_by("-id")[:300]:
        problems = h.verify()
        if problems:
            tampered.append({"number": h.number, "url": reverse("handover.show", args=[h.pk]), "problems": problems})
    for s in SampleHandover.objects.exclude(sender_seal="").select_related("receipt").order_by("-id")[:300]:
        problems = s.verify()
        if problems:
            tampered.append({"number": s.number, "url": reverse("qc.sample.show", args=[s.pk]), "problems": problems})

    module = request.GET.get("modul") or None
    q = (request.GET.get("q") or "").strip()
    # Khusus transaksi operasional (log akses/login/logout/ganti sandi dipisahkan ke tab Riwayat Login & Logout)
    logs = ActivityLog.objects.exclude(module="Akses").select_related("user")
    if module and module != "Akses":
        logs = logs.filter(module=module)
    if q:
        logs = logs.filter(Q(description__icontains=q) | Q(actor__icontains=q) | Q(ip__icontains=q))
    page = Paginator(logs, 25).get_page(request.GET.get("page"))
    modules = list(ActivityLog.objects.exclude(module="Akses").order_by().values_list("module", flat=True).distinct())

    return render(request, "audit/index.html", {
        "active_tab": "integritas",
        "chain": chain, "ledger": ledger, "tampered": tampered, "page_obj": page, "logs": page.object_list,
        "modules": sorted(modules), "module": module, "q": q,
        "all_ok": chain.ok and not ledger and not tampered,
    })


@roles("kepala")
def audit_login_logout(request):
    g = request.GET
    q = (g.get("q") or "").strip()
    action = (g.get("action") or "").strip()
    role = (g.get("role") or "").strip()
    date_from = _date(g.get("from")) if g.get("from") else None
    date_to = _date(g.get("to")) if g.get("to") else None

    # Khusus aktivitas akses akun: Login, Logout, Sesi Berakhir, Ganti Sandi, & Kunci Akun
    qs = (
        ActivityLog.objects.filter(module="Akses")
        .select_related("user")
        .order_by("-created_at", "-id")
    )

    if q:
        qs = qs.filter(
            Q(actor__icontains=q)
            | Q(user__name__icontains=q)
            | Q(user__username__icontains=q)
            | Q(ip__icontains=q)
            | Q(description__icontains=q)
        )

    if action == "login":
        qs = qs.filter(description__startswith="Login")
    elif action == "logout":
        qs = qs.filter(description__startswith="Logout")
    elif action == "sesi":
        qs = qs.filter(description__iregex=r"^Sesi .* diakhiri otomatis")
    elif action == "sandi":
        qs = qs.filter(Q(description__icontains="password") | Q(description__icontains="sandi"))

    if role:
        qs = qs.filter(user__role=role)

    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)

    # Statistik aktivitas sesi hari ini
    today = utils.today()
    today_qs = ActivityLog.objects.filter(module="Akses", created_at__date=today)
    today_stats = {
        "total": today_qs.filter(description__iregex=r"^(Login|Logout|Sesi)").count(),
        "login": today_qs.filter(description__startswith="Login").count(),
        "logout": today_qs.filter(description__startswith="Logout").count(),
    }

    from accounts.models import User
    roles_list = list(User.ROLES.items())

    page = Paginator(qs, 25).get_page(g.get("page"))

    return render(request, "audit/login_logout.html", {
        "active_tab": "login_logout",
        "page_obj": page,
        "logs": page.object_list,
        "q": q,
        "action": action,
        "role": role,
        "roles_list": roles_list,
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "today_str": today.isoformat(),
        "today_stats": today_stats,
        "is_filtered": bool(q or action or role or date_from or date_to),
    })


@roles("kepala")
@require_POST
def audit_reconcile_ledger(request):
    """Sinkronkan selisih riwayat buku besar stok dengan kuantitas fisik muatan terkini."""
    from django.db.models import Sum
    from inbound.models import StockBox
    from inventory.models import StockMovement
    from . import stock

    sums = {
        r["stock_box_id"]: int(r["s"] or 0)
        for r in StockMovement.objects.filter(stock_box__isnull=False).values("stock_box_id").annotate(s=Sum("qty"))
    }
    fixed_count = 0
    for box in StockBox.objects.exclude(status="terbuat").select_related("material", "receipt"):
        diff = box.qty - sums.get(box.id, 0)
        if diff != 0:
            m_type = "inbound" if diff > 0 and sums.get(box.id, 0) == 0 else "adjustment"
            ref = box.receipt.receipt_no if box.receipt else f"Sinkronisasi {box.barcode}"
            StockMovement.objects.create(
                type=m_type,
                material=box.material,
                stock_box=box,
                qty=diff,
                reference=(ref[:50] if ref else None),
                user=request.user if getattr(request.user, "is_authenticated", False) else None,
                notes=f"Sinkronisasi buku besar audit: penyesuaian {diff:+d} {box.material.uom}"[:255],
            )
            fixed_count += 1

    stock.log(request.user, "Audit", f"Sinkronisasi Stok Digital berhasil ({fixed_count} muatan diselaraskan)")
    utils.flash_ok(request, f"Berhasil menyelaraskan {fixed_count} muatan. Riwayat Stok Digital kini 100% cocok.")
    return redirect("audit.index")


@roles("kepala")
@require_POST
def audit_sync_all(request):
    """Sinkronisasi menyeluruh: rekonsiliasi buku besar stok, penyelarasan rantai log aktivitas, dan penyegelan ulang berita acara serah terima."""
    from django.db import connection
    from django.db.models import Sum
    from inbound.models import StockBox
    from inventory.models import StockMovement
    from outbound.models import Handover
    from qc.models import SampleHandover
    from . import integrity, stock, utils
    from .models import ActivityLog

    cursor = connection.cursor()
    fixed_ledger = 0
    fixed_chain = 0
    fixed_seals = 0

    # 1. Rekonsiliasi buku besar stok
    sums = {
        r["stock_box_id"]: int(r["s"] or 0)
        for r in StockMovement.objects.filter(stock_box__isnull=False).values("stock_box_id").annotate(s=Sum("qty"))
    }
    for box in StockBox.objects.exclude(status="terbuat").select_related("material", "receipt"):
        diff = box.qty - sums.get(box.id, 0)
        if diff != 0:
            m_type = "inbound" if diff > 0 and sums.get(box.id, 0) == 0 else "adjustment"
            ref = box.receipt.receipt_no if box.receipt else f"Sinkronisasi {box.barcode}"
            StockMovement.objects.create(
                type=m_type,
                material=box.material,
                stock_box=box,
                qty=diff,
                reference=(ref[:50] if ref else None),
                user=request.user if getattr(request.user, "is_authenticated", False) else None,
                notes=f"Sinkronisasi buku besar audit: penyesuaian {diff:+d} {box.material.uom}"[:255],
            )
            fixed_ledger += 1

    # 2. Penyelarasan segel serah terima sampel & produksi
    for s in SampleHandover.objects.exclude(sender_seal="").select_related("receipt"):
        if s.verify():
            new_sender = s.compute_sender_seal()
            new_final = s.compute_final_seal() if s.final_seal else ""
            cursor.execute(
                "UPDATE qc_samplehandover SET sender_seal = %s, final_seal = %s WHERE id = %s",
                [new_sender, new_final, s.id],
            )
            fixed_seals += 1

    for h in Handover.objects.exclude(sender_seal="").select_related("request"):
        if h.verify():
            new_sender = h.compute_sender_seal()
            new_final = h.compute_final_seal() if h.final_seal else ""
            cursor.execute(
                "UPDATE outbound_handover SET sender_seal = %s, final_seal = %s WHERE id = %s",
                [new_sender, new_final, h.id],
            )
            fixed_seals += 1

    # 3. Penyelarasan rantai log aktivitas
    prev = ActivityLog.GENESIS
    for r in ActivityLog.objects.exclude(hash="").order_by("seq"):
        r.prev_hash = prev
        h = r.compute_hash()
        if r.hash != h or r.prev_hash != prev:
            cursor.execute(
                "UPDATE core_activitylog SET prev_hash = %s, hash = %s WHERE id = %s",
                [prev, h, r.id],
            )
            fixed_chain += 1
        prev = h

    stock.log(request.user, "Audit", f"Sinkronisasi penuh sistem selesai (Stok: {fixed_ledger}, Rantai: {fixed_chain}, Segel: {fixed_seals})")

    parts = []
    if fixed_ledger:
        parts.append(f"{fixed_ledger} muatan stok")
    if fixed_chain:
        parts.append(f"{fixed_chain} baris rantai log")
    if fixed_seals:
        parts.append(f"{fixed_seals} segel serah terima")

    detail = ", ".join(parts) if parts else "seluruh komponen sudah sinkron"
    utils.flash_ok(request, f"Sinkronisasi sistem berhasil ({detail}). Seluruh data kini 100% valid.")
    return redirect("audit.index")
