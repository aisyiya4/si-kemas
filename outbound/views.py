import datetime
import re

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import notify, stock, utils
from core.decorators import roles
from core.exceptions import Abort, Invalid
from core.utils import flash_error, flash_ok, payload, wants_json
from inbound.models import StockBox
from master.models import Material

from .models import Allocation, ProductionRequest, ProductionRequestItem

STATUS = {
    "diajukan": "Permintaan diajukan",
    "diproses": "Permintaan sedang diproses oleh gudang",
    "double_check": "Barang sedang dalam tahap Double Check",
    "siap_dikirim": "Barang siap dikirim — gudang menyiapkan serah terima",
    "dikirim": "Barang dalam pengiriman — hitung, scan, dan tanda tangani penerimaan",
    "selesai": "Selesai diserahkan",
    "dibatalkan": "Dibatalkan",
}
ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]


def _next_request_no():
    """Format PW/<yy>/<bulan romawi>/<urut 3 digit pada bulan berjalan>, contoh PW/26/X/001."""
    t = utils.today()
    seq = ProductionRequest.objects.filter(created_at__year=t.year, created_at__month=t.month).count() + 1
    while True:
        candidate = f"PW/{t:%y}/{ROMAN[t.month]}/{seq:03d}"
        if not ProductionRequest.objects.filter(request_no=candidate).exists():
            return candidate
        seq += 1


def _authorize_view(user, req):
    # Seluruh tim produksi berhak melihat & memproses permintaan bahan kemas
    pass


# ================================================================ Modul Terpadu Permintaan & Barang Keluar
ACTIVE = ["diajukan", "diproses", "double_check", "siap_dikirim", "dikirim"]


def _unified_requests_context(request, active_tab=None):
    user = request.user
    current_name = getattr(getattr(request, "resolver_match", None), "url_name", "") or ""
    is_outbound = current_name.startswith("outbound")
    is_requests = current_name.startswith("requests")

    # 1. Antrean Pengeluaran / Barang Keluar Aktif
    # Jika sisi gudang/outbound: permintaan yang sudah 'dikirim' (menunggu penerima)
    # tidak perlu diproses lagi oleh gudang dan tidak masuk antrean operasional aktif.
    if is_outbound or user.role in ("gudang", "spv"):
        active_statuses = ["diajukan", "diproses", "double_check", "siap_dikirim"]
    else:
        active_statuses = ["diajukan", "diproses", "double_check", "siap_dikirim", "dikirim"]

    order = Case(
        When(status="diajukan", then=Value(1)), When(status="diproses", then=Value(2)),
        When(status="double_check", then=Value(3)), When(status="siap_dikirim", then=Value(4)),
        When(status="dikirim", then=Value(5)),
        output_field=IntegerField(),
    )
    active_qs = (
        ProductionRequest.objects.select_related("requested_by", "handover").prefetch_related("items__material")
        .filter(status__in=active_statuses)
    )
    active_requests = list(active_qs.annotate(_o=order).order_by("_o", "needed_at", "id"))

    # 2. Riwayat & Serah Terima Harian / Rentang Tanggal
    today = utils.today()
    from_param = (request.GET.get("from") or "").strip()
    to_param = (request.GET.get("to") or "").strip()
    date_param = (request.GET.get("date") or "").strip()

    date_from = None
    date_to = None

    if from_param or to_param:
        if from_param:
            try:
                date_from = datetime.date.fromisoformat(from_param)
            except ValueError:
                date_from = None
        if to_param:
            try:
                date_to = datetime.date.fromisoformat(to_param)
            except ValueError:
                date_to = None
        if date_from and not date_to:
            date_to = date_from
        elif date_to and not date_from:
            date_from = date_to
        elif date_from and date_to and date_from > date_to:
            date_from, date_to = date_to, date_from
    elif date_param:
        if date_param != "all":
            try:
                d = datetime.date.fromisoformat(date_param)
                date_from = d
                date_to = d
            except ValueError:
                date_from = None
                date_to = None
    else:
        # Default: tampilkan semua riwayat dengan urutan terbaru di atas
        date_from = None
        date_to = None

    date_from_str = date_from.isoformat() if date_from else ""
    date_to_str = date_to.isoformat() if date_to else ""
    is_today = (date_from == today and date_to == today)

    ref_date = date_from or today
    prev_date_str = (ref_date - datetime.timedelta(days=1)).isoformat()
    next_date_str = (ref_date + datetime.timedelta(days=1)).isoformat()
    today_str = today.isoformat()

    if date_from and date_to:
        if date_from == date_to:
            selected_date_display = date_from.strftime("%d/%m/%Y")
            date_str = date_from_str
        else:
            selected_date_display = f"{date_from.strftime('%d/%m/%Y')} - {date_to.strftime('%d/%m/%Y')}"
            date_str = f"{date_from_str} s/d {date_to_str}"
    else:
        selected_date_display = "Semua Tanggal"
        date_str = "all"

    all_qs = (
        ProductionRequest.objects.select_related("requested_by", "handover")
        .prefetch_related("items__material")
        .order_by("-created_at", "-id")
    )

    date_q = None
    if date_from and date_to:
        if date_from == date_to:
            target_date = date_from
            date_q = (
                Q(created_at__date=target_date)
                | Q(request_date=target_date)
                | Q(needed_at__date=target_date)
                | Q(handover__created_at__date=target_date)
                | Q(handover__sender_signed_at__date=target_date)
                | Q(handover__receiver_signed_at__date=target_date)
            )
            if target_date == today:
                date_q |= Q(status__in=ACTIVE)
        else:
            date_q = (
                Q(created_at__date__gte=date_from, created_at__date__lte=date_to)
                | Q(request_date__gte=date_from, request_date__lte=date_to)
                | Q(needed_at__date__gte=date_from, needed_at__date__lte=date_to)
                | Q(handover__created_at__date__gte=date_from, handover__created_at__date__lte=date_to)
                | Q(handover__sender_signed_at__date__gte=date_from, handover__sender_signed_at__date__lte=date_to)
                | Q(handover__receiver_signed_at__date__gte=date_from, handover__receiver_signed_at__date__lte=date_to)
            )
            if date_from <= today <= date_to:
                date_q |= Q(status__in=ACTIVE)
        all_qs = all_qs.filter(date_q)

    status = request.GET.get("status") or None
    if status:
        if status in ("selesai", "selisih", "selisih_selesai"):
            all_qs = all_qs.filter(Q(status=status) | Q(handover__status=status))
        elif status == "dikirim":
            all_qs = all_qs.filter(Q(status="dikirim") | Q(handover__status="dikirim"))
        elif status == "diproses":
            all_qs = all_qs.filter(status__in=["diproses", "double_check", "siap_dikirim"])
        else:
            all_qs = all_qs.filter(status=status)

    all_qs = all_qs.distinct()
    page = Paginator(all_qs, 20).get_page(request.GET.get("page"))

    # Hitung status untuk dropdown filter
    filter_base = ProductionRequest.objects.all()
    if date_q:
        filter_base = filter_base.filter(date_q)

    count_selesai = filter_base.filter(Q(status="selesai") & (Q(handover__isnull=True) | ~Q(handover__status__in=["selisih", "selisih_selesai"]))).distinct().count()
    count_selisih = filter_base.filter(Q(status="selisih") | Q(handover__status__in=["selisih", "selisih_selesai"])).distinct().count()
    count_dikirim = filter_base.filter(Q(status="dikirim") | Q(handover__status="dikirim")).distinct().count()
    count_diproses = filter_base.filter(status__in=["diproses", "double_check", "siap_dikirim"]).distinct().count()
    count_diajukan = filter_base.filter(status="diajukan").distinct().count()
    count_dibatalkan = filter_base.filter(status="dibatalkan").distinct().count()
    total_count = filter_base.distinct().count()

    counts = {
        "": total_count,
        "selesai": count_selesai,
        "selisih": count_selisih,
        "dikirim": count_dikirim,
        "diproses": count_diproses,
        "diajukan": count_diajukan,
        "dibatalkan": count_dibatalkan,
    }

    status_choices = [
        ("", "Semua Status", total_count),
        ("selesai", "Sesuai (Selesai)", count_selesai),
        ("selisih", "Selisih Terbuka", count_selisih),
        ("dikirim", "Menunggu Konfirmasi Produksi", count_dikirim),
        ("diproses", "Sedang Diproses", count_diproses),
        ("diajukan", "Diajukan", count_diajukan),
        ("dibatalkan", "Dibatalkan", count_dibatalkan),
    ]
    filters = status_choices

    if not active_tab:
        active_tab = request.GET.get("tab")
    if not active_tab:
        if request.GET.get("date") or request.GET.get("from") or request.GET.get("to") or request.GET.get("status"):
            active_tab = "riwayat"
        else:
            active_tab = "antrean"

    if is_outbound:
        heading = "Barang Keluar"
    else:
        heading = "Form Permintaan"

    can_create = user.role in ("produksi", "kepala")
    modal_materials = []
    modal_stock = {}
    request_no = ""
    now_dt = utils.now()
    if can_create and not is_outbound:
        from master.models import OLD_DEMO_MATERIAL_CODES, OLD_DEMO_MATERIAL_NAMES
        m_qs = Material.objects.order_by("name")
        if m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
            m_qs = m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)
        modal_materials = [{"id": m.id, "code": m.code, "name": m.name, "uom": m.uom} for m in m_qs]
        modal_stock = {r.material.id: r.available for r in stock.per_material()}
        request_no = _next_request_no()

    return {
        "active_requests": active_requests,
        "requests": page.object_list,
        "page_obj": page,
        "status": status,
        "filters": filters,
        "counts": counts,
        "total_count": total_count,
        "active_tab": active_tab,
        "heading": heading,
        "is_outbound": is_outbound,
        "is_requests": is_requests,
        "can_create": can_create,
        "is_produksi": user.role == "produksi",
        "is_gudang": user.role == "gudang",
        "is_superadmin": user.role == "kepala",
        "materials": modal_materials,
        "stock": modal_stock,
        "request_no": request_no,
        "today": today.isoformat(),
        "now_time": now_dt.strftime("%H:%M"),
        "now_datetime": now_dt.strftime("%Y-%m-%dT%H:%M"),
        "now_display": now_dt.strftime("%d-%m-%Y %H:%M"),
        "date_str": date_str,
        "date_from": date_from_str,
        "date_to": date_to_str,
        "from_val": date_from_str,
        "to_val": date_to_str,
        "selected_date": date_from,
        "selected_date_display": selected_date_display,
        "prev_date_str": prev_date_str,
        "next_date_str": next_date_str,
        "today_str": today_str,
        "is_today": is_today,
    }


@roles("produksi", "gudang", "kepala", "spv")
def requests_index(request):
    return render(request, "requests/index.html", _unified_requests_context(request))


@roles("produksi", "kepala", "spv", feature="requests.create")
def requests_create(request):
    if request.method == "POST":
        return _request_store(request)
    return _create_form(request)


def _create_form(request, old=None):
    from urllib.parse import urlparse
    from django.urls import reverse
    from master.models import OLD_DEMO_MATERIAL_CODES, OLD_DEMO_MATERIAL_NAMES

    now = utils.now()
    m_qs = Material.objects.order_by("name")
    if m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
        m_qs = m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)

    raw_back = (request.GET.get("next") or request.POST.get("back_url") or "").strip()
    if raw_back.startswith("/") and not raw_back.startswith("//"):
        back_url = raw_back
    else:
        ref = request.META.get("HTTP_REFERER", "")
        ref_path = urlparse(ref).path.rstrip("/") if ref else ""
        if ref_path in ("", "/dashboard"):
            back_url = reverse("dashboard")
        else:
            back_url = reverse("requests.index")

    return render(request, "requests/create.html", {
        "materials": [{"id": m.id, "code": m.code, "name": m.name, "uom": m.uom} for m in m_qs],
        "stock": {r.material.id: r.available for r in stock.per_material()},
        "request_no": _next_request_no(),
        "today": utils.today().isoformat(),
        "now_time": now.strftime("%H:%M"),
        "now_datetime": now.strftime("%Y-%m-%dT%H:%M"),
        "now_display": now.strftime("%d-%m-%Y %H:%M"),
        "old": old or {},
        "back_url": back_url,
    })


def _request_store(request):
    d = request.POST
    errors = []
    dept = (d.get("department") or "").strip().upper()
    req_date = None
    try:
        req_date = datetime.date.fromisoformat(d.get("request_date", ""))
    except ValueError:
        errors.append("Tanggal: wajib diisi dengan tanggal valid.")
    needed_at = None
    if d.get("needed_at"):
        try:
            needed_at = datetime.datetime.fromisoformat(d["needed_at"])
        except ValueError:
            errors.append("Dibutuhkan pada: format tanggal/waktu tidak valid.")
    else:
        # Otomatis gunakan tanggal & jam saat ini saat produksi membuat permintaan
        needed_at = utils.now()
    if not dept or len(dept) > 50:
        errors.append("Bagian: wajib diisi (maks. 50 karakter).")
    notes = (d.get("notes") or "").strip().upper()
    if len(notes) > 500:
        errors.append("Catatan: maksimal 500 karakter.")

    items, seen = [], set()
    idx = sorted({int(m.group(1)) for k in d for m in [re.match(r"^items\[(\d+)\]\[(?:material_id|qty)\]$", k)] if m})
    for i in idx:
        mid, qty = d.get(f"items[{i}][material_id]", ""), d.get(f"items[{i}][qty]", "")
        material = Material.objects.filter(pk=mid).first() if str(mid).isdigit() else None
        if not material:
            errors.append(f"Barang baris {i + 1}: pilih barang yang valid.")
            continue
        if material.id in seen:
            errors.append(f"Barang baris {i + 1}: barang tidak boleh dobel.")
            continue
        seen.add(material.id)
        if not str(qty).isdigit() or int(qty) < 1:
            errors.append(f"Jumlah baris {i + 1}: minimal 1.")
            continue
        items.append((material, int(qty)))
    if not items and not any("baris" in e for e in errors):
        errors.append("Daftar barang: minimal satu barang.")

    if errors:
        for e in errors:
            flash_error(request, e)
        return _create_form(request, old=d)

    number = (d.get("request_number") or "").strip().upper()
    if not number or len(number) > 30 or ProductionRequest.objects.filter(request_no=number).exists():
        number = _next_request_no()  # nomor bentrok / kosong: terbitkan ulang di server

    with transaction.atomic():
        req = ProductionRequest.objects.create(
            request_no=number, department=dept, request_date=req_date, needed_at=needed_at,
            notes=notes or None, requested_by=request.user, status="diajukan",
        )
        for material, qty in items:
            ProductionRequestItem.objects.create(request=req, material=material, qty=qty)

    # Peringatan (bukan penolakan) jika melebihi stok tersedia
    avail = {r.material.id: r.available for r in stock.per_material()}
    short = sum(1 for m, q in items if q > avail.get(m.id, 0))
    stock.log(request.user, "Permintaan", f"Permintaan {req.request_no} diajukan oleh {req.department}")
    when = f" · dibutuhkan {needed_at:%d/%m %H:%M}" if needed_at else ""
    notify.to_roles(
        ["gudang"], "permintaan", f"Permintaan baru {req.request_no}",
        f"{req.department} · {request.user.name} · {req.items_summary}{when}",
        url=reverse("outbound.show", args=[req.pk]), level="warn" if short else "info",
    )
    msg = "Permintaan diajukan."
    if short:
        msg += f" Perhatian: {short} item melebihi stok tersedia; gudang akan memutuskan pemenuhan sebagian."
    flash_ok(request, msg)
    return redirect("requests.show", pk=req.pk)


def _request_detail_context(request, pk):
    req = get_object_or_404(
        ProductionRequest.objects.select_related("requested_by").prefetch_related(
            "items__material",
            "items__allocations__stock_box__pallet",
        ),
        pk=pk,
    )
    _authorize_view(request.user, req)
    steps = ["diajukan", "diproses", "double_check", "dikirim", "selesai"]
    effective_status = "double_check" if req.status == "siap_dikirim" else req.status
    cur = steps.index(effective_status) if effective_status in steps else None

    plans = []
    if req.status == "diproses" and request.user.role in ("gudang", "kepala"):
        for item in req.items.all():
            plan = stock.recommend(item.material_id, item.qty, "FIFO")
            total = sum(r["qty"] for r in plan)
            cols = [{"method": "FIFO", "desc": "First In First Out (urut tanggal masuk)", "plan": plan, "short": max(0, item.qty - total)}]
            plans.append({"item": item, "cols": cols})

    # Izin pembatalan:
    # 1. Produksi & Kepala dapat membatalkan saat masih diajukan
    # 2. Kepala (Superadmin) memiliki hak override membatalkan sebelum selesai
    can_cancel = False
    if req.status == "diajukan" and request.user.role in ("produksi", "kepala"):
        can_cancel = True
    elif request.user.role == "kepala" and req.status not in ("selesai", "dibatalkan"):
        can_cancel = True

    can_process = request.user.role in ("gudang", "kepala", "spv")
    can_receive = (request.user.role in ("produksi", "kepala")) and req.status == "dikirim"

    allocs = [a for item in req.items.all() for a in item.allocations.all()]
    verified_allocs = sum(1 for a in allocs if a.status != "dialokasikan")

    return {
        "req": req,
        "plans": plans,
        "label": STATUS.get(req.status, ""),
        "handover": req.current_handover,
        "steps": [{"name": s, "reached": cur is not None and i <= cur} for i, s in enumerate(steps)],
        "can_cancel": can_cancel,
        "can_process": can_process,
        "can_receive": can_receive,
        "allocs": allocs,
        "verified_allocs": verified_allocs,
        "total_allocs": len(allocs),
        "is_produksi": request.user.role == "produksi",
        "is_gudang": request.user.role == "gudang",
        "is_superadmin": request.user.role == "kepala",
    }


@roles("produksi", "gudang", "kepala", "spv")
def requests_show(request, pk):
    return render(request, "requests/show.html", _request_detail_context(request, pk))


@roles("produksi", "kepala", "spv")
@require_POST
def requests_cancel(request, pk):
    req = get_object_or_404(ProductionRequest, pk=pk)
    _authorize_view(request.user, req)
    if request.user.role == "kepala":
        if req.status in ("selesai", "dibatalkan"):
            raise Abort(422, "Permintaan sudah selesai atau sudah dibatalkan.")
    else:
        if req.status != "diajukan":
            raise Abort(422, "Permintaan sudah diproses gudang dan tidak bisa dibatalkan.")

    if req.status in ("diproses", "double_check", "siap_dikirim"):
        Allocation.objects.filter(item__request=req).delete()

    req.status = "dibatalkan"
    req.save()
    stock.log(request.user, "Permintaan", f"Permintaan {req.request_no} dibatalkan")
    notify.to_roles(["gudang"], "permintaan", f"Permintaan {req.request_no} dibatalkan", f"Dibatalkan oleh {request.user.name} ({req.department}).", level="warn")
    flash_ok(request, "Permintaan dibatalkan.")
    return redirect("requests.index")


# ================================================================ Sisi Gudang (outbound)
@roles("gudang", "kepala", "spv", feature="outbound.allocate")
def outbound_index(request):
    return render(request, "requests/index.html", _unified_requests_context(request))


@roles("gudang", "kepala", "spv", feature="outbound.allocate")
def outbound_show(request, pk):
    return render(request, "requests/show.html", _request_detail_context(request, pk))


@roles("gudang", "kepala", "spv")
@require_POST
def outbound_checklist(request, pk):
    """Simpan verifikasi checklist kondisi fisik & halal saat memproses barang keluar."""
    req = get_object_or_404(ProductionRequest, pk=pk)

    # Dukung baik AJAX JSON maupun form POST tradisional
    if request.content_type == "application/json":
        data = payload(request)
        def _val(k): return bool(data.get(k, False))
    else:
        def _val(k): return k in request.POST

    req.chk_no_defect = _val("chk_no_defect")
    req.chk_qty_match = _val("chk_qty_match")
    req.chk_no_pest = _val("chk_no_pest")
    req.chk_clean_halal = _val("chk_clean_halal")
    req.save(update_fields=["chk_no_defect", "chk_qty_match", "chk_no_pest", "chk_clean_halal"])

    # Sinkronisasi ke Handover jika sudah terbuat
    handover = getattr(req, "handover", None)
    if handover:
        handover.chk_no_defect = req.chk_no_defect
        handover.chk_qty_match = req.chk_qty_match
        handover.chk_no_pest = req.chk_no_pest
        handover.chk_clean_halal = req.chk_clean_halal
        handover.checklist_checked_at = utils.now()
        handover.save(update_fields=["chk_no_defect", "chk_qty_match", "chk_no_pest", "chk_clean_halal", "checklist_checked_at"])

    msg = "Checklist kondisi barang berhasil disimpan."
    if wants_json(request):
        return JsonResponse({"ok": True, "message": msg})
    flash_ok(request, msg)
    return redirect("outbound.show", pk=req.pk)


@roles("gudang", "kepala", "spv")
@require_POST
def outbound_process(request, pk):
    req = get_object_or_404(ProductionRequest, pk=pk)
    if req.status != "diajukan":
        raise Abort(422, "Permintaan tidak berstatus diajukan.")
    req.status = "diproses"
    req.save()
    stock.log(request.user, "Outbound", f"Permintaan {req.request_no} diproses gudang")
    notify.to_roles(["produksi"], "status", f"{req.request_no} sedang diproses", f"Diambil oleh {request.user.name} (gudang).", url=reverse("requests.show", args=[req.pk]))
    flash_ok(request, "Permintaan diproses. Lakukan alokasi stok FIFO.")
    return redirect("outbound.show", pk=req.pk)


@roles("gudang", "kepala", "spv")
@require_POST
def outbound_allocate(request, pk):
    """Kunci alokasi berdasarkan metode yang dipilih.
    Jika stok kurang atau ada item yang stoknya 0 (sementara item lain ada),
    alokasikan stok yang tersedia dan otomatis buat Backorder (permintaan susulan) untuk sisanya.
    """
    from django.contrib.auth import get_user_model

    stock.assert_not_frozen()
    req = get_object_or_404(ProductionRequest.objects.select_related("requested_by"), pk=pk)
    if req.status != "diproses":
        raise Abort(422, "Permintaan tidak berstatus diproses.")
    method = request.POST.get("method") or "FIFO"
    if method not in ("FIFO", "FEFO"):
        method = "FIFO"

    backorder_req = None
    short_summary = ""

    with transaction.atomic():
        items = list(req.items.select_related("material"))
        planned = []
        for item in items:
            plan = stock.recommend(item.material_id, item.qty, method)
            alloc_qty = sum(r["qty"] for r in plan)
            planned.append((item, plan, alloc_qty))

        if not planned or all(alloc_qty <= 0 for _, _, alloc_qty in planned):
            first_name = planned[0][0].material.name if planned else "permintaan ini"
            raise Invalid(f"Tidak ada stok tersedia (Released) untuk {first_name}.")

        backorder_items = []
        for item, plan, alloc_qty in planned:
            short_qty = max(0, item.qty - alloc_qty)
            if alloc_qty > 0:
                for row in plan:
                    Allocation.objects.create(item=item, stock_box=row["box"], qty=row["qty"], status="dialokasikan")
                if short_qty > 0:
                    item.qty = alloc_qty
                    item.save(update_fields=["qty", "updated_at"])
                    backorder_items.append((item.material, short_qty))
                elif alloc_qty > item.qty:
                    # Aturan Bersih Palet: sinkronkan item.qty jika sisa kecil (<= 5 pcs) diikutsertakan
                    item.qty = alloc_qty
                    item.save(update_fields=["qty", "updated_at"])
            else:
                # Stok item ini 0, namun ada item lain yang punya stok: pindahkan penuh ke Backorder
                backorder_items.append((item.material, item.qty))
                item.delete()

        if backorder_items:
            short_summary = ", ".join(f"{m.name} {q} {m.uom}" for m, q in backorder_items)
            bo_no = _next_request_no()
            bo_notes = f"Backorder otomatis dari {req.request_no} (kekurangan stok: {short_summary})."
            if req.notes:
                bo_notes += f" Catatan awal: {req.notes}"
            backorder_req = ProductionRequest.objects.create(
                request_no=bo_no,
                department=req.department,
                request_date=utils.today(),
                needed_at=req.needed_at,
                notes=bo_notes[:500],
                requested_by=req.requested_by,
                status="diajukan",
            )
            for mat, s_qty in backorder_items:
                ProductionRequestItem.objects.create(request=backorder_req, material=mat, qty=s_qty)

            orig_note = f"Dialokasikan sebagian; kekurangan masuk Backorder {backorder_req.request_no} ({short_summary})."
            req.notes = f"{req.notes}\n{orig_note}".strip()[:500] if req.notes else orig_note[:500]

        req.method = method
        req.status = "double_check"
        req.save()

    stock.log(request.user, "Outbound", f"Alokasi {method} untuk {req.request_no}, masuk tahap Double Check")
    if backorder_req:
        stock.log(
            request.user,
            "Permintaan",
            f"Backorder {backorder_req.request_no} otomatis dibuat dari {req.request_no} ({short_summary})",
        )
        User = get_user_model()
        recipients = list(User.objects.filter(role="produksi", is_active=True))
        if req.requested_by and req.requested_by.is_active and req.requested_by not in recipients:
            recipients.append(req.requested_by)
        notify.send(
            recipients,
            "permintaan",
            f"Backorder {backorder_req.request_no} dari {req.request_no}",
            f"Stok gudang kurang/habis. Sisa dibuatkan permintaan susulan {backorder_req.request_no} ({short_summary}).",
            url=reverse("requests.show", args=[backorder_req.pk]),
            level="warn",
        )
        notify.to_roles(
            ["gudang"],
            "permintaan",
            f"Backorder baru {backorder_req.request_no}",
            f"Permintaan susulan otomatis dari {req.request_no} ({req.department}): {short_summary}.",
            url=reverse("outbound.show", args=[backorder_req.pk]),
            level="warn",
        )
        flash_ok(
            request,
            f"Alokasi {method} dibuat untuk stok yang ada. Kekurangan ({short_summary}) otomatis masuk ke Backorder {backorder_req.request_no} dan dinotifikasikan ke Produksi.",
        )
    else:
        flash_ok(request, f"Alokasi {method} dibuat. Lanjutkan Double Check dengan scan muatan.")
    return redirect("outbound.show", pk=req.pk)


@roles("gudang", "kepala", "spv")
@require_POST
def outbound_verify(request, pk):
    """Double check: scan muatan fisik yang diambil, cocokkan dengan alokasi."""
    req = get_object_or_404(ProductionRequest, pk=pk)
    if req.status != "double_check":
        raise Abort(422, "Permintaan tidak dalam tahap double check.")
    data = payload(request)
    barcode = str(data.get("barcode") or "").strip()
    override = str(data.get("override_reason") or "").strip()[:255]
    if not barcode:
        raise Invalid("Barcode muatan wajib diisi.")

    box = StockBox.objects.filter(barcode=barcode, status="tersimpan").first()
    if not box:
        raise Invalid("Barcode muatan tidak ditemukan atau belum tersimpan.")

    allocs = list(Allocation.objects.select_related("item", "stock_box").filter(item__request=req, status="dialokasikan"))
    match = next((a for a in allocs if a.stock_box_id == box.id), None)

    if match is None:
        if Allocation.objects.filter(item__request=req, stock_box=box, status="terverifikasi").exists():
            raise Invalid(f"Peringatan Double Scan! Muatan {barcode} sudah pernah diverifikasi.")

        # Boleh scan Bal mana saja selama masih di Palet & Batch FIFO yang sama tanpa perlu isi alasan override
        scanned_batch = (box.batch_no or "").strip().upper()
        same_fifo_swap = None
        if box.pallet_id is not None:
            for a in allocs:
                if (
                    a.item.material_id == box.material_id
                    and a.stock_box.pallet_id == box.pallet_id
                    and (a.stock_box.batch_no or "").strip().upper() == scanned_batch
                    and (box.qty - stock.allocated_qty(box.id)) >= a.qty
                ):
                    same_fifo_swap = a
                    break

        if same_fifo_swap is not None:
            old_barcode = same_fifo_swap.stock_box.barcode
            same_fifo_swap.stock_box = box
            same_fifo_swap.save(update_fields=["stock_box", "updated_at"])
            match = same_fifo_swap
            stock.log(
                request.user,
                "Outbound",
                f"{req.request_no}: tukar otomatis bal {old_barcode} -> {box.barcode} (palet & batch FIFO sama)",
            )
        else:
            # Muatan berbeda palet/batch dari rekomendasi: wajib alasan, dan material harus sama.
            swap = next((a for a in allocs if a.item.material_id == box.material_id), None)
            if swap is None:
                raise Invalid("Muatan ini bukan material yang diminta.")
            if not override:
                raise Invalid("Muatan berbeda dari alokasi FIFO/FEFO. Isi alasan penggantian.")
            if box.qty - stock.allocated_qty(box.id) < swap.qty:
                raise Invalid("Sisa stok muatan pengganti tidak cukup.")
            swap.stock_box = box
            swap.override_reason = override
            swap.save()
            match = swap
            stock.log(request.user, "Outbound", f"{req.request_no}: muatan diganti ke {box.barcode} ({override})")

    match.status = "terverifikasi"
    match.verified_at = utils.now()
    match.save()

    left = Allocation.objects.filter(item__request=req, status="dialokasikan").count()
    if left == 0:
        msg = "Semua muatan terverifikasi! Pastikan Checklist Kondisi sudah dicentang, lalu klik Kirim ke Produksi."
    else:
        msg = f"Muatan {barcode} terverifikasi. Sisa {left} muatan."
    if wants_json(request):
        return JsonResponse({"ok": True, "message": msg, "left": left})
    flash_ok(request, msg)
    return redirect("outbound.show", pk=req.pk)


@roles("gudang", "kepala", "spv", feature="outbound.allocate")
def outbound_scan(request, pk):
    """Mode Continuous Scan double check, muatan demi muatan."""
    req = get_object_or_404(
        ProductionRequest.objects.select_related("requested_by").prefetch_related("items__material", "items__allocations__stock_box"),
        pk=pk,
    )
    if req.status not in ("double_check", "siap_dikirim", "dikirim", "selesai"):
        raise Abort(422, "Alokasi belum dibuat. Proses dan alokasikan permintaan terlebih dahulu.")
    allocs = [(it, a) for it in req.items.all() for a in it.allocations.all()]
    return render(request, "requests/scan.html", {
        "req": req, "allocs": allocs, "label": STATUS.get(req.status, ""),
        "action": "verify" if req.status == "double_check" else None,
        "verified": sum(1 for _, a in allocs if a.status != "dialokasikan"), "total": len(allocs),
    })
