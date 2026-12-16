import datetime
import re
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.conf import settings
from django.db.models import Case, Count, IntegerField, Q, Sum, Value, When
from django.views.decorators.http import require_POST

from core import stock, utils
from core.stock import PHYSICAL
from core.decorators import roles
from core.exceptions import Abort
from core.utils import back, flash_error, flash_ok, flash_info, payload, wants_json
from master.models import Location, Material, Pallet, Supplier

from .models import InboundSchedule, Receipt, StockBox

STAFF = ("gudang", "kepala", "spv")


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _date(value):
    try:
        return datetime.date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- Jadwal barang masuk
NOTIFY_DAYS = 7  # jendela notifikasi: jadwal yang jatuh dalam N hari ke depan (+ yang sudah terlambat)


def _schedule_level(days):
    """Selisih hari (tanggal datang - hari ini) -> (level, label singkat)."""
    if days < 0:
        return "overdue", f"Terlambat {-days} hari"
    if days == 0:
        return "today", "Hari ini"
    if days == 1:
        return "tomorrow", "Besok \u00b7 H-1"
    return "soon", f"H-{days}"


def _names(items, limit=2):
    """'Karton (PT A), Plastik (PT B) dan 3 lainnya' untuk ringkasan toast."""
    names = [f"{i['obj'].material.name} ({i['obj'].supplier.name})" for i in items]
    text = ", ".join(names[:limit])
    return text + (f" dan {len(names) - limit} lainnya" if len(names) > limit else "")


def _build_notifications(today):
    """Notifikasi jadwal barang masuk yang masih berstatus 'dijadwalkan'.

    Mengembalikan (items, counts, toasts):
      items  : daftar kartu notifikasi, urut dari yang paling mendesak
      counts : jumlah per level (overdue/today/tomorrow/soon)
      toasts : ringkasan per level untuk popup (dikirim sebagai JSON ke template)
    """
    qs = (InboundSchedule.objects.select_related("supplier", "material")
          .filter(status="dijadwalkan", expected_date__lte=today + datetime.timedelta(days=NOTIFY_DAYS))
          .order_by("expected_date", "id"))
    items = []
    for s in qs:
        days = (s.expected_date - today).days
        level, label = _schedule_level(days)
        # persentase "kedekatan" untuk bar progres: H-7 = 0%, hari H / terlambat = 100%
        progress = 100 if days <= 0 else round((NOTIFY_DAYS - days) / NOTIFY_DAYS * 100)
        items.append({"obj": s, "days": days, "level": level, "label": label, "progress": progress})

    counts = {k: sum(1 for i in items if i["level"] == k) for k in ("overdue", "today", "tomorrow", "soon")}
    counts["total"] = len(items)

    by = {k: [i for i in items if i["level"] == k] for k in counts if k != "total"}
    toasts = []
    if by["overdue"]:
        toasts.append({"level": "overdue", "title": f"{len(by['overdue'])} jadwal terlambat",
                       "text": f"{_names(by['overdue'])} belum ditandai datang."})
    if by["today"]:
        toasts.append({"level": "today", "title": f"{len(by['today'])} kedatangan hari ini",
                       "text": f"{_names(by['today'])}. Pastikan area bongkar siap."})
    if by["tomorrow"]:
        toasts.append({"level": "tomorrow", "title": f"Notifikasi H-1: {len(by['tomorrow'])} kedatangan besok",
                       "text": f"{_names(by['tomorrow'])}. Siapkan area simpan & label muatan."})
    if not toasts and by["soon"]:
        nxt = by["soon"][0]
        toasts.append({"level": "soon", "title": f"Kedatangan berikutnya H-{nxt['days']}",
                       "text": _names(by["soon"])})
    return items, counts, toasts


_SUPPLIER_HINTS = (
    (("krt", "karton"), ("kedawung",)),
    (("pls", "plastik"), ("multiaca", "plastindo")),
    (("isl", "sol", "isolasi", "solasi"), ("nachindo",)),
    (("kbt", "kabel"), ("surya", "bhakti")),
)


def _default_supplier_id(material, suppliers, latest_by_material):
    if not material:
        return ""
    m_sups = list(material.suppliers.values_list("id", flat=True)) if hasattr(material, "suppliers") else []
    if len(m_sups) == 1:
        return str(m_sups[0])
    if len(m_sups) > 1:
        return ""
    sid = latest_by_material.get(material.id)
    if sid:
        return str(sid)
    code = (material.code or "").strip().lower()
    name = (material.name or "").strip().lower()
    for mat_keys, sup_keys in _SUPPLIER_HINTS:
        if any(code.startswith(k) or k in name for k in mat_keys):
            for sp in suppliers:
                sname = (sp.name or "").lower()
                if any(sk in sname for sk in sup_keys):
                    return str(sp.id)
    return str(suppliers[0].id) if suppliers else ""


def _materials_with_supplier(suppliers=None):
    from master.models import OLD_DEMO_MATERIAL_CODES, OLD_DEMO_MATERIAL_NAMES, OLD_DEMO_SUPPLIER_NAMES
    from master.views import sync_material_suppliers

    sync_material_suppliers(clean_obsolete=True)
    s_qs = Supplier.objects.order_by("name")
    if s_qs.exclude(name__in=OLD_DEMO_SUPPLIER_NAMES).exists():
        s_qs = s_qs.exclude(name__in=OLD_DEMO_SUPPLIER_NAMES)
    suppliers = list(suppliers) if suppliers is not None else list(s_qs)

    m_qs = Material.objects.prefetch_related("suppliers").order_by("name")
    if m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
        m_qs = m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)
    materials = list(m_qs)
    latest = {}
    for mid, sid in Receipt.objects.order_by("id").values_list("material_id", "supplier_id"):
        if mid and sid:
            latest[mid] = sid
    for mid, sid in InboundSchedule.objects.order_by("id").values_list("material_id", "supplier_id"):
        if mid and sid:
            latest[mid] = sid
    for m in materials:
        m_sups = list(m.suppliers.values_list("id", flat=True))
        m.supplier_ids_list = m_sups
        if len(m_sups) == 1:
            m.default_supplier_id = str(m_sups[0])
        elif len(m_sups) > 1:
            m.default_supplier_id = ""
        else:
            m.default_supplier_id = _default_supplier_id(m, suppliers, latest)
    return materials, suppliers


def _get_active_schedules_by_po():
    """Mengambil jadwal PO aktif untuk dropdown / datalist input kedatangan barang.
    PO yang sudah selesai (status 'selesai' atau sisa PO <= 0) TIDAK AKAN ditampilkan.
    """
    po_counts = {}
    for row in InboundSchedule.objects.values("po_number", "material_id").annotate(c=Count("id")):
        po_key = ((row["po_number"] or "").strip().upper(), row["material_id"])
        po_counts[po_key] = row["c"]

    schedules_by_po = []
    seen_pos = set()

    # Hanya ambil jadwal yang belum selesai (exclude status selesai)
    qs = (
        InboundSchedule.objects.select_related("supplier", "material")
        .prefetch_related("receipts")
        .exclude(status="selesai")
        .order_by("expected_date", "id")
    )

    for sc in qs:
        # Cek sisa kuantiti real-time
        if sc.remaining_qty <= 0:
            if sc.status != "selesai":
                sc.status = "selesai"
                sc.save(update_fields=["status"])
            continue

        po_up = (sc.po_number or "").strip().upper()
        if not po_up:
            continue

        po_mat_key = (po_up, sc.material_id)
        if po_mat_key in seen_pos:
            continue
        seen_pos.add(po_mat_key)

        split_c = po_counts.get(po_mat_key, 1)

        schedules_by_po.append({
            "id": sc.id,
            "schedule_id": sc.id,
            "po_number": sc.po_number,
            "material_id": str(sc.material_id),
            "material_name": sc.material.name,
            "material_code": sc.material.code,
            "material_uom": sc.material.uom,
            "packaging_name": sc.material.packaging_name or "Palet",
            "packaging_type": sc.material.packaging_name or "Palet",
            "box_capacity": sc.material.default_box_capacity or 150,
            "default_box_capacity": sc.material.default_box_capacity or 150,
            "uses_batch": "1" if sc.material.uses_batch else "0",
            "uses_pallet": "1" if sc.material.uses_pallet else "0",
            "supplier_id": str(sc.supplier_id),
            "supplier_name": sc.supplier.name,
            "planned_qty": sc.planned_qty,
            "total_received": sc.total_received,
            "remaining_qty": sc.remaining_qty,
            "status": sc.status,
            "status_label": sc.status_label,
            "progress_pct": sc.progress_pct,
            "is_split": split_c > 1,
            "split_count": split_c,
            "expected_date": sc.expected_date.isoformat() if sc.expected_date else "",
            "expected_date_fmt": sc.expected_date.strftime("%d-%m-%Y") if sc.expected_date else "",
            "expected_date_formatted": sc.expected_date.strftime("%d-%m-%Y") if sc.expected_date else "",
        })

    return schedules_by_po


@roles(*STAFF, feature="inbound.schedule")
def schedules_index(request):
    old = {}
    if request.method == "POST":
        resp = _schedule_store(request)
        if resp is not None:
            return resp
        old = request.POST  # gagal validasi: tampilkan lagi dengan isian lama

    status = request.GET.get("status") or None
    all_qs = list(
        InboundSchedule.objects.select_related("supplier", "material")
        .prefetch_related("receipts")
        .order_by("-created_at", "-id")
    )
    today = utils.today()

    # Sinkronisasi status real-time & kelompokkan jadwal dengan Nomor PO yang sama menjadi 1 baris
    # Urutan mengikuti jadwal penginputan terbaru (-created_at, -id)
    po_groups = {}
    for s in all_qs:
        if s.total_received >= s.planned_qty and s.status != "selesai":
            s.status = "selesai"
            if not s.arrived_at:
                s.arrived_at = utils.now()
            s.save(update_fields=["status", "arrived_at", "updated_at"])
        elif 0 < s.total_received < s.planned_qty and s.status != "parsial":
            s.status = "parsial"
            s.save(update_fields=["status", "updated_at"])
        elif s.total_received == 0 and s.status in ("selesai", "parsial"):
            s.status = "barang_datang" if s.arrived_at else "dijadwalkan"
            s.save(update_fields=["status", "updated_at"])

        po_key = (s.po_number.strip().upper(), s.material_id) if (s.po_number and s.po_number.strip()) else (f"__ID_{s.id}", s.material_id)
        po_groups.setdefault(po_key, []).append(s)

    grouped_all = []
    for po_key, group_list in po_groups.items():
        chronological = sorted(group_list, key=lambda x: (x.expected_date, x.id))
        active_scheds = [x for x in chronological if x.status != "selesai"]
        rep = active_scheds[0] if active_scheds else chronological[-1]
        rep.group_schedules = chronological
        rep.schedule_dates = [x.expected_date for x in chronological]
        rep.is_split = len(chronological) > 1
        rep.split_total = len(chronological)
        rep.split_index = (chronological.index(rep) + 1) if rep in chronological else 1

        if rep.status in ("dijadwalkan", "parsial"):
            days = (rep.expected_date - today).days
            rep.days_left = days
            rep.level, rep.level_label = _schedule_level(days)
            if days > NOTIFY_DAYS:
                rep.level = ""
        else:
            rep.level = ""
        grouped_all.append(rep)

    # Urutkan isinya: jadwal yang belum selesai datang di bagian atas (diurutkan dari jadwal terlama),
    # diikuti jadwal yang sudah selesai datang di bagian bawah
    grouped_all.sort(
        key=lambda s: (
            1 if s.status == "selesai" else 0,
            s.expected_date if s.status != "selesai" else -s.expected_date.toordinal(),
            s.id if s.status != "selesai" else -s.id,
        )
    )

    # Sembunyikan jadwal yang sudah selesai diterima dari daftar kedatangan barang
    active_groups = [x for x in grouped_all if x.status != "selesai"]

    status_counts = {
        "": len(active_groups),
        "semua": len(active_groups),
        "dijadwalkan": sum(1 for x in active_groups if x.status in ("dijadwalkan", "barang_datang")),
        "parsial": sum(1 for x in active_groups if x.status == "parsial"),
    }

    if status == "dijadwalkan":
        filtered_groups = [x for x in active_groups if x.status in ("dijadwalkan", "barang_datang")]
    elif status == "parsial":
        filtered_groups = [x for x in active_groups if x.status == "parsial"]
    else:
        # Default: tampilkan hanya jadwal aktif (belum selesai diterima)
        filtered_groups = active_groups
    page = Paginator(filtered_groups, 10).get_page(request.GET.get("page"))
    rows = list(page.object_list)

    notifications, notif_counts, notif_toasts = _build_notifications(today)
    tomorrow = InboundSchedule.objects.select_related("supplier", "material").filter(status="dijadwalkan", expected_date=today + datetime.timedelta(days=1))
    materials, suppliers = _materials_with_supplier()
    schedules_by_po = _get_active_schedules_by_po()
    return render(request, "schedules/index.html", {
        "page_obj": page, "schedules": rows, "status": status,
        "notifications": notifications, "notif_counts": notif_counts, "notif_toasts": notif_toasts, "notify_days": NOTIFY_DAYS,
        "suppliers": suppliers, "materials": materials, "schedules_by_po": schedules_by_po,
        "tomorrow": tomorrow, "tomorrow_text": ", ".join(f"{s.material.name} ({s.supplier.name})" for s in tomorrow),
        "today": today.isoformat(), "old": old,
        "sel_supplier": str(old.get("supplier_id", "")), "sel_material": str(old.get("material_id", "")),
        "status_counts": status_counts,
        "filters": [
            ("", "Semua Jadwal Aktif"),
            ("dijadwalkan", "Menunggu Kedatangan"),
            ("parsial", "Sebagian Diterima"),
        ],
    })


def _schedule_store(request):
    from . import connect_services

    d = request.POST
    errors = []
    erp_supplier_name = (d.get("erp_supplier_name") or "").strip()
    erp_item_code = (d.get("erp_item_code") or "").strip()
    erp_item_description = (d.get("erp_item_description") or "").strip()
    po_header_id = _int(d.get("po_header_id") or d.get("erp_po_header_id")) or None
    line_number = _int(d.get("line_number") or d.get("erp_line_number")) or None
    po_date = _date(d.get("po_date") or d.get("erp_po_date"))
    erp_outstanding_qty = _int(d.get("erp_outstanding_qty")) if (d.get("erp_outstanding_qty") or "").strip() != "" else None

    material = Material.objects.filter(pk=_int(d.get("material_id"))).first()
    if not material and (erp_item_code or erp_item_description):
        material = connect_services.match_material(erp_item_code, erp_item_description)

    supplier = Supplier.objects.filter(pk=_int(d.get("supplier_id"))).first()
    if not supplier and erp_supplier_name:
        supplier = connect_services.match_supplier(erp_supplier_name)
    if not supplier and material:
        m_sups = list(material.suppliers.values_list("id", flat=True)) if hasattr(material, "suppliers") else []
        if len(m_sups) == 1:
            supplier = Supplier.objects.filter(pk=m_sups[0]).first()
    if not supplier and erp_supplier_name:
        supplier = Supplier.objects.create(name=erp_supplier_name[:255])

    po = (d.get("po_number") or "").strip().upper()

    if not supplier:
        errors.append("Supplier: pilih supplier yang valid.")
    if not material:
        errors.append("Nama item: pilih item yang valid.")
    if not po or len(po) > 50:
        errors.append("No. PO: wajib diisi (maks. 50 karakter).")

    # Ambil kuantiti PO dan daftar tanggal rencana kedatangan
    raw_qtys = request.POST.getlist("planned_qty")
    raw_dates = request.POST.getlist("expected_date")

    # PO Total Qty: satu input di form (atau per baris jika data lama/khusus)
    is_per_row_qty = len(raw_qtys) == len(raw_dates) and len(raw_qtys) > 1
    if is_per_row_qty:
        po_qty = sum(_int(q) for q in raw_qtys)
    else:
        po_qty = _int(raw_qtys[0]) if raw_qtys else _int(d.get("planned_qty"))
    # Default planned_qty = outstandingQuantity bila berasal dari PO ERP dan qty kosong
    if (not po_qty or po_qty < 1) and erp_outstanding_qty and erp_outstanding_qty > 0:
        po_qty = erp_outstanding_qty

    if not po_qty or po_qty < 1:
        errors.append("Jumlah Total Tiap PO (Qty): minimal 1.")

    today = utils.today()
    schedule_rows = []
    seen_dates = set()

    for idx, d_raw in enumerate(raw_dates, start=1):
        d_val = _date(d_raw)
        prefix = f"Jadwal #{idx}: " if len(raw_dates) > 1 else ""

        if not d_val:
            errors.append(f"{prefix}Tanggal kedatangan tidak valid.")
            continue
        if d_val.year < today.year - 1 or d_val.year > today.year + 5:
            errors.append(f"{prefix}Tahun tanggal kedatangan ({d_val:%d/%m/%Y}) tidak valid.")
            continue
        if d_val in seen_dates:
            errors.append(f"{prefix}Tanggal {d_val:%d/%m/%Y} diinput lebih dari satu kali. Gunakan tanggal berbeda untuk tiap jadwal kedatangan.")
            continue

        seen_dates.add(d_val)
        if is_per_row_qty:
            row_qty = _int(raw_qtys[idx - 1])
        elif len(raw_dates) > 1 and po_qty > 0:
            base_q = po_qty // len(raw_dates)
            rem_q = po_qty % len(raw_dates)
            row_qty = base_q + (rem_q if idx == 1 else 0)
        else:
            row_qty = po_qty
        schedule_rows.append((row_qty, d_val))

    if not schedule_rows and not errors:
        errors.append("Isi minimal satu tanggal rencana kedatangan.")

    if not errors and po and material:
        for q_val, d_val in schedule_rows:
            same_date_sc = InboundSchedule.objects.filter(
                po_number__iexact=po, material=material, expected_date=d_val
            ).exclude(status="selesai").first()
            if not same_date_sc and po_header_id and line_number:
                same_date_sc = InboundSchedule.objects.filter(
                    po_header_id=po_header_id,
                    line_number=line_number,
                    expected_date=d_val,
                ).exclude(status="selesai").first()
            if same_date_sc:
                errors.append(
                    f"Jadwal untuk No. PO '{po}' ({material.name}) pada tanggal {d_val:%d/%m/%Y} sudah ada di jadwal aktif "
                    f"[{same_date_sc.status_label}]. "
                    f"Gunakan tanggal rencana kedatangan yang berbeda."
                )

    if errors:
        for e in errors:
            flash_error(request, e)
        return None

    created_schedules = []
    with transaction.atomic():
        for q_val, d_val in schedule_rows:
            sc = InboundSchedule.objects.create(
                supplier=supplier, material=material, po_number=po,
                planned_qty=q_val, expected_date=d_val, created_by=request.user,
                po_header_id=po_header_id,
                line_number=line_number,
                po_date=po_date,
            )
            created_schedules.append(sc)
            stock.log(request.user, "Inbound", f"Jadwal barang masuk dibuat: PO {sc.po_number} - Total PO {q_val:,} {material.uom} ({sc.expected_date:%d/%m/%Y})")

    if len(created_schedules) > 1:
        dates_str = ", ".join(s.expected_date.strftime("%d/%m/%Y") for s in created_schedules)
        flash_ok(request, f"{len(created_schedules)} jadwal kedatangan berhasil disimpan untuk PO {po} ({dates_str}) dengan Total PO {po_qty:,} {material.uom}.".replace(",", "."))
    else:
        flash_ok(request, f"Jadwal kedatangan PO {po} disimpan (Total PO {po_qty:,} {material.uom}). Notifikasi H-1 akan tampil di dashboard.".replace(",", "."))
    return redirect("schedules.index")


@roles(*STAFF)
@require_POST
def schedules_arrive(request, pk):
    """Ubah status Dijadwalkan -> Barang Datang, lalu lanjut ke input dokumen."""
    sc = get_object_or_404(InboundSchedule, pk=pk)
    if sc.status == "selesai":
        raise Abort(422, "Jadwal PO ini sudah selesai dipenuhi.")
    if sc.status == "dijadwalkan":
        sc.status = "barang_datang"
    if not sc.arrived_at:
        sc.arrived_at = utils.now()
    sc.save()
    stock.log(request.user, "Inbound", f"Barang datang: PO {sc.po_number}")
    flash_ok(request, "Status diubah menjadi Barang Datang. Lanjutkan dengan input penerimaan barang.")
    return redirect(f"{reverse('receipts.create')}?schedule={sc.pk}")


@roles("kepala", "spv")
@require_POST
def schedules_destroy(request, pk):
    sc = get_object_or_404(InboundSchedule, pk=pk)
    if sc.status != "dijadwalkan" or sc.total_received > 0:
        raise Abort(422, "Jadwal yang sudah datang tidak bisa dihapus.")
    po_txt = f"PO {sc.po_number}" if sc.po_number else f"Jadwal #{sc.id}"
    mat_txt = f" ({sc.material.name})" if sc.material else ""
    if sc.po_number and sc.po_number.strip():
        InboundSchedule.objects.filter(
            po_number__iexact=sc.po_number.strip(),
            material_id=sc.material_id,
            status="dijadwalkan",
        ).delete()
    else:
        sc.delete()
    stock.log(request.user, "Inbound", f"Jadwal barang masuk {po_txt}{mat_txt} dihapus")
    flash_ok(request, "Jadwal dihapus.")
    return redirect("schedules.index")


# ---------------------------------------------------------------- Dokumen barang masuk
RECEIPT_STATUS_LABELS = {
    "menunggu_qc": "Menunggu QC", "menunggu_approval": "Menunggu approval", "released": "Released",
    "tersimpan": "Tersimpan", "rejected": "Reject", "retur": "Retur",
}


def _receipt_search(qs, q):
    """Cari no. dokumen, item (nama/kode), supplier, no. PO, atau surat jalan."""
    q = (q or "").strip()
    if not q:
        return qs
    return qs.filter(
        Q(receipt_no__icontains=q) | Q(material__name__icontains=q) | Q(material__code__icontains=q)
        | Q(supplier__name__icontains=q) | Q(po_number__icontains=q) | Q(delivery_note_no__icontains=q)
    )


@roles(*STAFF, feature="inbound.receipt")
def receipts_index(request):
    g = request.GET
    status = g.get("status") or None
    q = (g.get("q") or "").strip()
    date_from = _date(g.get("from")) if g.get("from") else None
    date_to = _date(g.get("to")) if g.get("to") else None

    # Auto-release receipts yang serah terima samplingnya sudah selesai atau ada pengembalian sampel
    Receipt.objects.filter(
        status="menunggu_qc"
    ).filter(
        Q(sample_returns__status__in=["disetujui", "menunggu"]) | Q(sample_handovers__status="diterima")
    ).distinct().update(status="released")

    qs = Receipt.objects.select_related("supplier", "material", "checklist_approved_by").prefetch_related("qc_inspections", "stock_boxes").order_by("-created_at", "-id")
    qs = _receipt_search(qs, q)
    if date_from:
        qs = qs.filter(receipt_date__gte=date_from)
    if date_to:
        qs = qs.filter(receipt_date__lte=date_to)

    # Hitungan status mengikuti pencarian & tanggal, agar angka di pill cocok dengan isi tabel
    counts = dict(qs.order_by().values_list("status").annotate(n=Count("id")))
    counts["semua"] = sum(counts.values())
    counts["rejected_retur"] = counts.get("rejected", 0) + counts.get("retur", 0)
    # Kedatangan aktif: belum tersimpan, rejected, atau retur
    active_count = sum(v for k, v in counts.items() if k not in ("tersimpan", "rejected", "retur", "semua", "rejected_retur"))
    counts["aktif"] = active_count
    counts[""] = counts["semua"]

    # Dokumen yang barangnya berpalet tetapi masih ada koli yang tercecer / belum diikat ke palet fisik
    unassigned_doc_ids = set()
    for doc in qs.filter(material__use_pallet=True, stock_boxes__pallet__isnull=True).exclude(status__in=["rejected", "retur"]).select_related("material").distinct():
        if doc.material.uses_pallet:
            unassigned_doc_ids.add(doc.id)
    counts["belum_berpalet"] = len(unassigned_doc_ids)

    # Dokumen yang belum ditempatkan di lokasi rak (status released atau palet/muatan belum masuk rak)
    not_stored_doc_ids = set(
        qs.exclude(status__in=["rejected", "retur", "tersimpan"]).filter(
            Q(status="released")
            | Q(material__use_pallet=True, stock_boxes__pallet__isnull=False, stock_boxes__pallet__location__isnull=True)
            | Q(material__use_pallet=False, stock_boxes__location__isnull=True)
        ).values_list("id", flat=True).distinct()
    )
    counts["belum_di_lokasi"] = len(not_stored_doc_ids)

    # Statistik masuk hari ini (jumlah dokumen dan total qty)
    today = utils.today()
    today_qs = Receipt.objects.filter(receipt_date=today)
    today_stats = {
        "docs": today_qs.count(),
        "qty": today_qs.aggregate(s=Sum("total_qty"))["s"] or 0,
    }

    if status == "belum_berpalet":
        qs = qs.filter(id__in=unassigned_doc_ids)
    elif status in ("belum_di_lokasi", "released"):
        qs = qs.filter(id__in=not_stored_doc_ids)
    elif status == "aktif":
        qs = qs.exclude(status__in=["tersimpan", "rejected", "retur"])
    elif status in ("rejected", "retur", "rejected_retur"):
        qs = qs.filter(status__in=["rejected", "retur"])
    elif status and status != "semua":
        qs = qs.filter(status=status)
    else:
        # DEFAULT: Tampilkan Semua Dokumen, prioritas yang belum selesai / butuh tindakan di paling atas
        pass

    qs = qs.annotate(
        is_completed_sort=Case(
            When(id__in=unassigned_doc_ids, then=Value(0)),
            When(~Q(status__in=["tersimpan", "rejected", "retur"]), then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    ).order_by("is_completed_sort", "-receipt_date", "-created_at", "-id")
    page = Paginator(qs, 10).get_page(g.get("page"))

    # Hitung status palet per baris untuk badge anti-barang tercecer
    for r in page.object_list:
        if r.material.uses_pallet:
            boxes = list(r.stock_boxes.all())
            r.unassigned_boxes_count = sum(1 for b in boxes if b.pallet_id is None)
            r.total_boxes_count = len(boxes)
            r.has_unassigned_boxes = r.unassigned_boxes_count > 0
        else:
            r.unassigned_boxes_count = 0
            r.total_boxes_count = len(list(r.stock_boxes.all()))
            r.has_unassigned_boxes = False

    keep = {k: v for k, v in (("q", q), ("from", g.get("from", "")), ("to", g.get("to", ""))) if v}

    # Data jadwal PO aktif untuk modal pop-up Input Kedatangan Bahan Kemas
    schedules_by_po = _get_active_schedules_by_po()

    return render(request, "receipts/index.html", {
        "page_obj": page, "receipts": page.object_list, "status": status, "counts": counts,
        "today_stats": today_stats,
        "filters": [
            ("", "Semua", counts["semua"]),
            ("belum_berpalet", "Belum Berpalet", counts["belum_berpalet"]),
            ("belum_di_lokasi", "Belum di Lokasi", counts["belum_di_lokasi"]),
            ("menunggu_qc", "Menunggu QC", counts.get("menunggu_qc", 0)),
            ("tersimpan", "Tersimpan", counts.get("tersimpan", 0)),
            ("retur", "Retur", counts["rejected_retur"]),
        ],
        "q": q, "date_from": date_from.isoformat() if date_from else "", "date_to": date_to.isoformat() if date_to else "",
        "keep_qs": urlencode(keep), "today_str": today.isoformat(), "today": today.isoformat(),
        "is_filtered": bool(keep),
        "schedules_by_po": schedules_by_po,
    })


_BATCH_KEY = re.compile(r"^batches\[(\d+)\]\[(\w+)\]$")


def plan_receipt_boxes(batch_items, default_cap, combine_residuals=True):
    """
    batch_items: list of (batch_no, total_qty, cap_for_this_batch)
    default_cap: int (kapasitas standar kemasan/palet)
    combine_residuals: bool (apakah sisa batch < cap disatukan ke 1 palet campur)
    Returns: list of dict {'batch_no': str, 'qty': int, 'is_mixed': bool}
    """
    plans = []
    residuals = []

    for item in batch_items:
        no = str(item[0]).strip().upper()
        total = int(item[1])
        c = int(item[2]) if len(item) > 2 and item[2] else default_cap
        c = max(1, c)

        if total <= 0:
            continue

        if not combine_residuals:
            rem = total
            while rem > 0:
                q = min(c, rem)
                plans.append({'batch_no': no, 'qty': q, 'is_mixed': False})
                rem -= q
        else:
            full_boxes = total // c
            rem_qty = total % c
            for _ in range(full_boxes):
                plans.append({'batch_no': no, 'qty': c, 'is_mixed': False})
            if rem_qty > 0:
                residuals.append({'batch_no': no, 'qty': rem_qty, 'cap': c})

    if combine_residuals and residuals:
        if len(residuals) == 1:
            r = residuals[0]
            plans.append({'batch_no': r['batch_no'], 'qty': r['qty'], 'is_mixed': False})
        else:
            # Satukan sisa-sisa batch ke dalam palet campur hingga batas kapasitas
            current_qty = 0
            current_parts = []
            for r in residuals:
                rem_batch_qty = r['qty']
                b_no = r['batch_no']
                box_limit = max(default_cap, r.get('cap', default_cap))

                while rem_batch_qty > 0:
                    space = box_limit - current_qty
                    take = min(space, rem_batch_qty)
                    current_parts.append((b_no, take))
                    current_qty += take
                    rem_batch_qty -= take

                    if current_qty >= box_limit:
                        if len(current_parts) == 1:
                            b_str = current_parts[0][0]
                            is_m = False
                        else:
                            b_str = " + ".join(f"{b} ({q})" for b, q in current_parts)
                            is_m = True
                        plans.append({'batch_no': b_str, 'qty': current_qty, 'is_mixed': is_m})
                        current_qty = 0
                        current_parts = []

            if current_qty > 0:
                if len(current_parts) == 1:
                    b_str = current_parts[0][0]
                    is_m = False
                else:
                    b_str = " + ".join(f"{b} ({q})" for b, q in current_parts)
                    is_m = True
                plans.append({'batch_no': b_str, 'qty': current_qty, 'is_mixed': is_m})

    return plans


def _parse_batches(post):
    rows = {}
    for key in post:
        m = _BATCH_KEY.match(key)
        if m:
            rows.setdefault(int(m.group(1)), {})[m.group(2)] = post.get(key, "").strip()
    if rows:
        return [rows[i] for i in sorted(rows)]
    if hasattr(post, "getlist"):
        nos = post.getlist("batch_numbers[]")
        qtys = post.getlist("batch_quantities[]")
        if nos or qtys:
            return [
                {
                    "batch_no": (nos[i] if i < len(nos) else "").strip(),
                    "total_qty": (qtys[i] if i < len(qtys) else "").strip(),
                }
                for i in range(max(len(nos), len(qtys)))
            ]
    return []


def _receipt_form_ctx(schedule, old):
    # Kuantiti penerimaan diisi sesuai jumlah fisik kedatangan (Surat Jalan), bukan otomatis seluruh Total PO
    suggested_qty = ""
    if old:
        batch_rows = _parse_batches(old)
    else:
        batch_rows = [{}]

    materials, suppliers = _materials_with_supplier()
    if schedule and schedule.material_id and not any(m.id == schedule.material_id for m in materials):
        m = schedule.material
        m.supplier_ids_list = list(m.suppliers.values_list("id", flat=True))
        m.default_supplier_id = str(schedule.supplier_id)
        materials.insert(0, m)

    schedules_by_po = _get_active_schedules_by_po()

    from master.models import Pallet
    all_active_pallets = Pallet.objects.filter(is_active=True).prefetch_related("boxes__material").order_by("barcode")
    available_pallets = [p for p in all_active_pallets if not list(p.active_boxes())]

    today_dt = utils.today()
    is_early_arrival = bool(schedule and schedule.expected_date and schedule.expected_date > today_dt)
    schedule_expected_date = schedule.expected_date.strftime("%d-%m-%Y") if (schedule and schedule.expected_date) else ""

    return {
        "schedule": schedule,
        "is_early_arrival": is_early_arrival,
        "schedule_expected_date": schedule_expected_date,
        "suppliers": suppliers,
        "materials": materials,
        "schedules_by_po": schedules_by_po,
        "available_pallets": available_pallets,
        "arrived": InboundSchedule.objects.select_related("supplier", "material").prefetch_related("receipts").filter(
            status__in=["dijadwalkan", "barang_datang", "parsial"]
        ).order_by("expected_date"),
        "today": utils.today().isoformat(),
        "old": old,
        "sel_material": str(old.get("material_id") or (schedule.material_id if schedule else "")),
        "sel_supplier": str(old.get("supplier_id") or (schedule.supplier_id if schedule else "")),
        "po_default": old.get("po_number") or (schedule.po_number if schedule else ""),
        "suggested_qty": suggested_qty,
        "batch_rows": batch_rows,
    }


@roles(*STAFF)
@require_POST
def receipts_import_excel(request):
    """Impor Excel Stok & Penerimaan Gudang (.xls) dengan cek anti-duplikasi SJ + PO."""
    from .excel_importer import import_gudang_excel

    uploaded = request.FILES.get("file")
    if not uploaded:
        flash_error(request, "Pilih file Excel (.xls) terlebih dahulu.")
        return redirect("receipts.index")
    if not (uploaded.name or "").lower().endswith(".xls"):
        flash_error(request, "Format file harus .xls (Excel 97-2003).")
        return redirect("receipts.index")
    source_label = uploaded.name

    try:
        res = import_gudang_excel(uploaded, user=request.user, dry_run=False)
    except Exception as exc:
        flash_error(request, f"Gagal membaca file Excel ({source_label}): {exc}")
        return redirect("receipts.index")

    if res["errors"]:
        flash_error(request, f"Impor dibatalkan ({len(res['errors'])} error). Contoh: {res['errors'][0]}")
        return redirect("receipts.index")

    if res["created_docs"] == 0 and res["skipped_duplicates"] > 0:
        flash_info(
            request,
            f"Semua {res['skipped_duplicates']} dokumen SJ dari '{source_label}' sudah ada di database (anti-duplikasi aktif, 0 data ganda ditambahkan).",
        )
    elif res["created_docs"] == 0:
        flash_info(request, f"Tidak ada baris stok aktif baru untuk diimpor dari '{source_label}'.")
    else:
        flash_ok(
            request,
            f"Impor '{source_label}' berhasil: {res['created_docs']} SJ ({res['created_boxes']} muatan) masuk ke MySQL. "
            f"Duplikat dilewati: {res['skipped_duplicates']} SJ.",
        )
    return redirect("receipts.index")


@roles(*STAFF, feature="inbound.receipt")
def receipts_create(request):
    sched_id = _int(request.GET.get("schedule") or request.POST.get("schedule_id"))
    schedule = InboundSchedule.objects.select_related("supplier", "material").filter(pk=sched_id).first() if sched_id else None
    if request.GET.get("schedule") and not schedule:
        raise Abort(404, "Jadwal tidak ditemukan.")

    old = {}
    if request.method == "POST":
        resp = _receipt_store(request, schedule)
        if resp is not None:
            return resp
        old = request.POST

    back_url = request.POST.get("back_url") or request.GET.get("next") or ""
    if not (back_url and back_url.startswith("/")):
        ref = request.META.get("HTTP_REFERER", "")
        if "/inbound/jadwal" in ref or schedule:
            back_url = reverse("schedules.index")
        else:
            back_url = reverse("receipts.index")

    ctx = _receipt_form_ctx(schedule, old)
    ctx["back_url"] = back_url
    return render(request, "receipts/create.html", ctx)


def _format_vehicle_plate(val):
    if not val:
        return ""
    clean = re.sub(r'[^a-zA-Z0-9]', '', str(val)).upper()
    m = re.match(r'^([A-Z]{1,2})(\d{1,4})([A-Z]{0,3})(.*)$', clean)
    if m:
        res = m.group(1) + " " + m.group(2)
        if m.group(3):
            res += " " + m.group(3)
        if m.group(4):
            res += " " + m.group(4)
        return res
    m2 = re.match(r'^([A-Z]{1,2})(\d{1,4})$', clean)
    if m2:
        return m2.group(1) + " " + m2.group(2)
    return clean


def _receipt_store(request, schedule):
    d = request.POST

    # Jika schedule belum di-pass dari URL, ambil dari dropdown form
    if not schedule and d.get("schedule_id"):
        schedule = InboundSchedule.objects.filter(pk=_int(d.get("schedule_id"))).first()

    errors = []
    receipt_date = _date(d.get("receipt_date"))
    po = (d.get("po_number") or "").strip().upper()
    sj = (d.get("delivery_note_no") or "").strip().upper()
    plate = _format_vehicle_plate(d.get("vehicle_plate"))

    # Jika schedule belum ditemukan tapi ada no PO, cocokkan dengan jadwal PO aktif
    if not schedule and po:
        schedule = InboundSchedule.objects.filter(
            po_number__iexact=po
        ).exclude(status="selesai").order_by("expected_date").first()

    supplier = Supplier.objects.filter(pk=_int(d.get("supplier_id"))).first() or (schedule.supplier if schedule else None)
    material = Material.objects.filter(pk=_int(d.get("material_id"))).first() or (schedule.material if schedule else None)

    if not material and schedule:
        material = schedule.material
    if not supplier and schedule:
        supplier = schedule.supplier

    if not material:
        errors.append("Nama barang wajib dipilih.")
    if not supplier:
        errors.append("Nama supplier wajib dipilih.")
    if not receipt_date:
        errors.append("Tanggal terima tidak valid.")
    if not po:
        errors.append("Nomor PO / FO wajib diisi.")
    if not sj:
        errors.append("Nomor surat jalan wajib diisi.")

    # Barang seperti Solasi/Isolasi & Kabelties tidak memakai nomor batch.
    needs_batch = bool(material and material.uses_batch)

    # Kumpulkan nomor batch yang dimasukkan (Solusi 1: palet campur multi-batch)
    parsed_rows = _parse_batches(d)
    raw_batches = []
    for r in parsed_rows:
        no = (r.get("batch_no") or "").strip().upper()
        if no and no != "-" and no not in raw_batches:
            raw_batches.append(no)

    if needs_batch and not raw_batches:
        errors.append("Nomor batch wajib diisi.")

    if not needs_batch:
        combined_batch = "-"
    elif len(raw_batches) == 1:
        combined_batch = raw_batches[0]
    else:
        combined_batch = ", ".join(raw_batches)

    delivery_note_total = _int(d.get("delivery_note_total"))

    cap = material.default_box_capacity if (material and material.default_box_capacity) else 150
    if cap < 1:
        cap = 150

    # Dukung juga jika ada data legacy/pengujian yang mengirim total_qty per baris batch
    clean_legacy = []
    for r in parsed_rows:
        t = _int(r.get("total_qty"))
        c = cap  # Standar per barcode selalu terkunci sesuai master barang
        n = (r.get("batch_no") or "").strip().upper() or combined_batch
        if t and t >= 1:
            clean_legacy.append((n, t, c))

    if clean_legacy:
        batch_total = sum(t for _, t, _ in clean_legacy)
        uses_batch = material.uses_batch if material else True
        if uses_batch and delivery_note_total and batch_total != delivery_note_total:
            diff = abs(batch_total - delivery_note_total)
            if batch_total > delivery_note_total:
                errors.append(f"Total kuantiti batch ({batch_total:,}) melebihi Qty Surat Jalan ({delivery_note_total:,}) sebesar {diff:,}. Total batch harus sama persis dengan Qty Surat Jalan.")
            else:
                errors.append(f"Total kuantiti batch ({batch_total:,}) kurang dari Qty Surat Jalan ({delivery_note_total:,}) sebesar {diff:,}. Total batch harus sama persis dengan Qty Surat Jalan.")
        grand_total = delivery_note_total or batch_total
    else:
        grand_total = delivery_note_total or 0

    if grand_total < 1:
        errors.append("Total penerimaan (surat jalan) harus lebih dari 0.")

    if errors:
        for e in errors:
            flash_error(request, e)
        return None

    raw_combine = d.get("combine_residual_batches") if "combine_residual_batches" in d else d.get("combine_residuals", "0")
    combine_residuals = raw_combine in ("1", "true", "on", True)

    with transaction.atomic():
        if clean_legacy:
            plans = plan_receipt_boxes(clean_legacy, cap, combine_residuals=combine_residuals)
            boxes_needed = len(plans)
        else:
            boxes_needed = -(-grand_total // cap)
            plans = []
            remaining = grand_total
            for _ in range(boxes_needed):
                qty = min(cap, remaining)
                remaining -= qty
                plans.append({'batch_no': combined_batch, 'qty': qty})

        # Nomor batch pada dokumen (jika multi-batch gabungkan nomornya):
        receipt_batch = combined_batch

        checks = {
            "chk_visual_condition": d.get("chk_visual_condition") == "1",
            "chk_no_contamination": d.get("chk_no_contamination") == "1",
            "chk_qty_matches_sj": d.get("chk_qty_matches_sj") == "1",
            "chk_type_matches_sj": d.get("chk_type_matches_sj") == "1",
            "chk_doc_delivery_note": d.get("chk_doc_delivery_note") == "1",
            "chk_doc_coa": d.get("chk_doc_coa") == "1",
            "chk_box_logo": d.get("chk_box_logo") == "1",
        }

        # Lampiran Dokumen Checklist (Surat Jalan & CoA)
        doc_sj_file = request.FILES.get("doc_delivery_note_file")
        doc_coa_file = request.FILES.get("doc_coa_file")

        receipt = Receipt.objects.create(
            schedule=schedule,
            supplier=supplier,
            material=material,
            po_number=po,
            delivery_note_no=sj,
            batch_no=receipt_batch,
            vehicle_plate=plate,
            receipt_date=receipt_date,
            total_qty=grand_total,
            qty_per_box=cap,
            boxes_needed=boxes_needed,
            status="menunggu_qc" if material.requires_qc else "released",
            received_by=request.user,
            receipt_no=stock.receipt_number(date=receipt_date, delivery_note_no=sj),
            doc_delivery_note_file=doc_sj_file,
            doc_coa_file=doc_coa_file,
            **checks,
        )

        created_boxes = []
        index = 0
        for p in plans:
            index += 1
            b = StockBox.objects.create(
                receipt=receipt,
                material=material,
                batch_no=p['batch_no'],
                qty=p['qty'],
                received_date=receipt_date,
                status="terbuat",
                barcode=StockBox.make_barcode(receipt.receipt_no, index, date=receipt_date),
            )
            created_boxes.append(b)

        # Barang non-palet (Cable ties, isolasi): langsung tersimpan di rak, tidak perlu proses simpan muatan ke palet
        if not material.uses_pallet:
            now_ts = utils.now()
            for b in created_boxes:
                b.status = "tersimpan"
                b.stored_at = now_ts
                b.save(update_fields=["status", "stored_at"])
                stock.move(request.user, "inbound", material.id, b.qty, b.id, receipt.receipt_no, f"Disimpan: muatan {b.barcode} langsung ke rak (tanpa palet)")
            # Biarkan status dokumen tetap 'menunggu_qc' sampai proses sampling/rilis QC berjalan

        # Barang dengan palet (Karton, plastik): alokasi palet langsung saat kedatangan (Multi-Palet Slot / Single Palet)
        assigned_boxes_count = 0
        used_pallets = set()

        raw_pallet_codes = request.POST.getlist("pallet_codes[]") or request.POST.getlist("pallet_codes")
        if not raw_pallet_codes:
            single_code = (d.get("pallet_code") or "").strip().upper()
            if single_code:
                raw_pallet_codes = [single_code]

        if material.uses_pallet and raw_pallet_codes:
            from master.models import Pallet
            now_ts = utils.now()

            # Bersihkan dan siapkan map pallet aktif
            cleaned_codes = [c.strip().upper() for c in raw_pallet_codes if c and c.strip()]
            all_target_codes = set(cleaned_codes) | {f"PLT-{c}" for c in cleaned_codes if not c.startswith("PLT-")}
            pallet_map = {}
            if all_target_codes:
                for p in Pallet.objects.filter(barcode__in=all_target_codes, is_active=True):
                    pallet_map[p.barcode] = p
                    if p.barcode.startswith("PLT-"):
                        pallet_map[p.barcode[4:]] = p

            # Skenario 1: Khusus barang plastik yang membolehkan banyak koli per palet (allows_multi_box_pallet)
            # Jika user hanya scan 1 palet untuk seluruh muatan plastik
            if material.allows_multi_box_pallet and len(cleaned_codes) == 1:
                first_code = cleaned_codes[0]
                p_obj = pallet_map.get(first_code)
                if p_obj:
                    for b in created_boxes:
                        b.pallet = p_obj
                        b.status = "tersimpan"
                        b.stored_at = now_ts
                        b.save(update_fields=["pallet", "status", "stored_at"])
                        stock.move(
                            request.user,
                            "inbound",
                            material.id,
                            b.qty,
                            b.id,
                            receipt.receipt_no,
                            f"Disimpan saat kedatangan: muatan {b.barcode} di palet {p_obj.barcode}",
                        )
                        assigned_boxes_count += 1
                        used_pallets.add(p_obj.barcode)

            # Skenario 2: Alokasi per slot palet (Karton 1:1 atau Plastik multi-palet berurutan)
            else:
                pallet_box_counts = {}
                for idx, b in enumerate(created_boxes):
                    code = cleaned_codes[idx] if idx < len(cleaned_codes) else ""
                    if code:
                        p_obj = pallet_map.get(code)
                        if p_obj:
                            current_alloc = pallet_box_counts.get(p_obj.barcode, 0)
                            if not material.allows_multi_box_pallet and current_alloc >= 1:
                                continue  # Material karton/non-plastik hanya boleh 1 muatan per palet
                            if material.allows_multi_box_pallet and current_alloc >= material.max_boxes_per_pallet:
                                continue  # Jangan melebihi kapasitas palet

                            b.pallet = p_obj
                            b.status = "tersimpan"
                            b.stored_at = now_ts
                            b.save(update_fields=["pallet", "status", "stored_at"])
                            stock.move(
                                request.user,
                                "inbound",
                                material.id,
                                b.qty,
                                b.id,
                                receipt.receipt_no,
                                f"Disimpan saat kedatangan: muatan {b.barcode} di palet {p_obj.barcode}",
                            )
                            assigned_boxes_count += 1
                            used_pallets.add(p_obj.barcode)
                            pallet_box_counts[p_obj.barcode] = current_alloc + 1

        # UPDATE OTOMATIS: Update status & progress real-time pemenuhan PO pada jadwal
        receipt.sync_po_fulfillment()

    stock.log(request.user, "Inbound", f"Penerimaan barang {receipt.receipt_no} dibuat ({receipt.boxes_needed} muatan berbarcode)")
    if schedule and receipt.receipt_date and schedule.expected_date and receipt.receipt_date < schedule.expected_date:
        stock.log(request.user, "Inbound", f"Peringatan Overload: Kedatangan {receipt.receipt_no} (PO {po}) tiba LEBIH CEPAT dari jadwal ({schedule.expected_date:%d/%m/%Y}). Skor performa supplier berkurang.")
    doc_label = f"Surat Jalan {receipt.delivery_note_no}" if receipt.delivery_note_no else f"Dokumen {receipt.receipt_no}"

    # Siapkan info progress PO jika ada jadwal terkait
    progress_msg = ""
    auto_completed_note = ""
    if schedule:
        progress_msg = f"Progress PO {schedule.po_number}: {schedule.total_received:,} / {schedule.planned_qty:,} ({schedule.progress_pct}%) · Sisa: {schedule.remaining_qty:,} {receipt.material.uom} [{schedule.status_label}].".replace(",", ".")
        if schedule.expected_date and receipt.receipt_date and receipt.receipt_date < schedule.expected_date:
            progress_msg += f" ⚠️ Peringatan: Tiba lebih cepat dari jadwal ({schedule.expected_date:%d/%m/%Y}) - Risiko overload gudang."
        if schedule.status == "selesai" and schedule.sibling_schedules:
            auto_completed_note = " Seluruh jadwal kedatangan untuk PO ini otomatis diselesaikan karena barang telah lengkap."

    # 1. Barang Non-Palet (Isolasi, Kabelties)
    if not receipt.material.uses_pallet:
        flash_ok(request, f"{doc_label} tersimpan ({receipt.boxes_needed} muatan dibuat langsung ke rak). {progress_msg}{auto_completed_note} Barang ini tidak memerlukan palet. Silakan cetak label barcode muatan.")
        return redirect("receipts.show", pk=receipt.pk)

    # 2. Barang Palet yang LANGSUNG DI-SCAN / DIINPUT KODE PALETNYA
    if assigned_boxes_count > 0:
        pallets_str = ", ".join(sorted(used_pallets))
        if assigned_boxes_count == receipt.boxes_needed:
            flash_ok(
                request,
                f"{doc_label} berhasil disimpan dan seluruh {receipt.boxes_needed} muatan diikat ke {len(used_pallets)} palet fisik ({pallets_str}). {progress_msg}{auto_completed_note} Status: Menunggu QC."
            )
        else:
            flash_ok(
                request,
                f"{doc_label} tersimpan. Sebanyak {assigned_boxes_count} dari {receipt.boxes_needed} muatan telah diikat ke {len(used_pallets)} palet ({pallets_str}). Sisa {receipt.boxes_needed - assigned_boxes_count} muatan dapat diikat di halaman detail. {progress_msg}{auto_completed_note}"
            )
        return redirect("receipts.show", pk=receipt.pk)

    # 3. Barang Palet (Alur Standar: Input & Checklist -> Cetak Barcode Box -> Baru Ikat ke Palet)
    flash_ok(
        request,
        f"{doc_label} tersimpan ({receipt.boxes_needed} box). {progress_msg}{auto_completed_note}".strip(),
    )
    return redirect("receipts.show", pk=receipt.pk)


@roles(*STAFF, feature="inbound.receipt")
def receipts_show(request, pk):
    from outbound.models import Allocation

    receipt = get_object_or_404(
        Receipt.objects.select_related("supplier", "material", "received_by", "checklist_approved_by", "schedule").prefetch_related("qc_inspections__inspector", "qc_inspections__approved_by", "stock_boxes__pallet", "supplier_returns", "sample_handovers", "schedule__receipts"),
        pk=pk,
    )
    uom = receipt.material.uom
    facts = [
        ("Barang", receipt.material.name), ("Kode item", receipt.material.code), ("Supplier", receipt.supplier.name), ("No. PO", receipt.po_number),
        ("Surat jalan", receipt.delivery_note_no), ("No. batch", receipt.batch_no), ("Plat kendaraan", receipt.vehicle_plate),
        ("Tanggal terima", f"{receipt.receipt_date:%d-%m-%Y}"),
        ("Total", f"{receipt.total_qty:,}".replace(",", ".") + f" {uom}"),
        ("Jumlah muatan", receipt.boxes_needed),
        ("Diterima oleh", receipt.received_by.name if receipt.received_by else "—"),
    ]
    if receipt.schedule:
        sc = receipt.schedule
        facts.append(("Progress PO", f"{sc.total_received:,} / {sc.planned_qty:,} ({sc.progress_pct}%) · Sisa: {sc.remaining_qty:,} {uom} [{sc.status_label}]".replace(",", ".")))
    # Pengambilan sampel fisik oleh tim QC di area transit inbound:
    handovers = list(receipt.sample_handovers.all())  # ordering model: terbaru lebih dulu
    sample_handover = handovers[0] if handovers else None

    # Status sampling QC dianggap selesai jika ada serah terima sampel diterima atau pengembalian sampel atau hasil uji QC lolos
    has_sample_done = bool(
        receipt.sample_returns.filter(status__in=["disetujui", "menunggu"]).exists()
        or receipt.sample_handovers.filter(status="diterima").exists()
        or receipt.qc_inspections.filter(result="lolos").exists()
    )

    # Hitung muatan dan status fisik palet & lokasi rak
    stock_boxes_list = list(receipt.stock_boxes.select_related("pallet__location", "location").all())
    unassigned_boxes = [b for b in stock_boxes_list if b.pallet_id is None]
    unassigned_count = len(unassigned_boxes)
    assigned_count = len(stock_boxes_list) - unassigned_count

    from master.models import Pallet
    distinct_pallets = list(
        Pallet.objects.filter(boxes__receipt=receipt).distinct().select_related("location")
    )
    total_pallets_count = len(distinct_pallets)
    stored_pallets_count = sum(1 for p in distinct_pallets if p.location_id is not None)
    staging_pallets_count = total_pallets_count - stored_pallets_count

    if receipt.material.uses_pallet:
        is_all_stored_to_rack = (total_pallets_count > 0 and staging_pallets_count == 0 and unassigned_count == 0)
    else:
        is_all_stored_to_rack = not any(b.location_id is None for b in stock_boxes_list)

    # Penyelarasan status dokumen dengan alur fisik 4 tahap gudang & pemeriksaan QC
    if receipt.status in ("rejected", "retur"):
        pass
    elif is_all_stored_to_rack:
        if has_sample_done and receipt.status != "tersimpan":
            receipt.status = "tersimpan"
            receipt.save(update_fields=["status", "updated_at"])
    elif has_sample_done:
        if receipt.status != "released" and receipt.status != "tersimpan":
            receipt.status = "released"
            receipt.save(update_fields=["status", "updated_at"])

    # Tentukan Active Step SOP Fisik Gudang (1..4: Input, Label, Palet, Putaway)
    if receipt.status in ("rejected", "retur"):
        active_sop_step = 4
        sop_step_status = "rejected"
    elif is_all_stored_to_rack:
        active_sop_step = 4
        sop_step_status = "completed"
    elif receipt.material.uses_pallet and unassigned_count > 0:
        active_sop_step = 3
        sop_step_status = "need_pallet"
    elif staging_pallets_count > 0 or (not receipt.material.uses_pallet and not is_all_stored_to_rack):
        active_sop_step = 4
        sop_step_status = "putaway_ready"
    else:
        active_sop_step = 2
        sop_step_status = "in_progress"

    # Superadmin / SPV bisa mengoreksi kuantiti jika staf gudang salah input, selama belum dialokasikan ke produksi
    has_allocations = Allocation.objects.filter(
        stock_box__receipt=receipt,
        status__in=["dialokasikan", "terverifikasi", "diserahkan"],
    ).exists()
    can_edit_qty = (
        request.user.role in ("kepala", "spv")
        and not has_allocations
        and receipt.status not in ("rejected", "retur")
    )

    stored_boxes = []
    is_already_stored = False
    batch_rows = []
    if can_edit_qty:
        all_boxes = list(receipt.stock_boxes.select_related("pallet").order_by("id"))
        is_already_stored = any(b.status == "tersimpan" or b.pallet_id is not None for b in all_boxes)
        if is_already_stored:
            stored_boxes = all_boxes
        else:
            mat_cap = receipt.material.default_box_capacity or 150
            grouped = {}
            for b in all_boxes:
                g = grouped.setdefault(b.batch_no, {"batch_no": b.batch_no, "total_qty": 0, "qty_per_box": mat_cap})
                g["total_qty"] += b.qty

            batch_rows = list(grouped.values())
            if not batch_rows:
                batch_rows = [{
                    "batch_no": receipt.batch_no if receipt.batch_no != "MULTI-BATCH" else "",
                    "total_qty": receipt.total_qty,
                    "qty_per_box": mat_cap
                }]

    checks_list = [
        ("Pengecekan Visual", [
            ("Kondisi fisik barang sesuai", receipt.chk_visual_condition),
            ("Tidak ada kontaminasi", receipt.chk_no_contamination),
            ("Jumlah fisik sesuai surat jalan", receipt.chk_qty_matches_sj),
            ("Jenis barang sesuai surat jalan", receipt.chk_type_matches_sj),
        ]),
        ("Pengecekan Dokumen", [
            ("Tanggal surat jalan sesuai", receipt.chk_doc_delivery_note),
            ("CoA Sesuai", receipt.chk_doc_coa),
            ("Logo Halal", receipt.chk_box_logo),
        ]),
    ]
    checks_groups = [
        {
            "title": title,
            "kind": "visual" if idx == 0 else "doc",
            "items": items,
            "passed": sum(1 for _, ok in items if ok),
            "total": len(items),
            "all_ok": all(ok for _, ok in items),
        }
        for idx, (title, items) in enumerate(checks_list)
    ]

    alloc_qty = sum(
        a.qty for a in Allocation.objects.filter(
            stock_box__receipt=receipt,
            status__in=["dialokasikan", "terverifikasi", "diserahkan"],
        )
    )
    max_returnable = max(0, receipt.total_qty - alloc_qty)

    can_return = (
        request.user.role in ("gudang", "kepala", "spv")
        and max_returnable > 0
        and receipt.status not in ("rejected", "retur")
    )

    from django.urls import reverse
    next_url = request.GET.get("next")
    back_url = next_url if (next_url and next_url.startswith("/")) else None
    if not back_url:
        ref = request.META.get("HTTP_REFERER", "")
        if ref and request.path not in ref:
            back_url = ref
    if not back_url:
        back_url = reverse("receipts.index")

    first_staging_pallet = next((p.barcode for p in distinct_pallets if p.location_id is None), "")
    first_staging_box = next((b.barcode for b in stock_boxes_list if b.location_id is None), "")

    available_pallets = []
    if receipt.material.uses_pallet:
        from master.models import Pallet
        all_active = Pallet.objects.filter(is_active=True).prefetch_related("boxes__material")
        for p in all_active:
            active_b = list(p.active_boxes().select_related("material"))
            if not active_b:
                available_pallets.append(p)
            elif receipt.material.allows_multi_box_pallet:
                if len(active_b) < receipt.material.max_boxes_per_pallet and all(b.material_id == receipt.material_id for b in active_b):
                    p.current_count = len(active_b)
                    p.remaining_capacity = receipt.material.max_boxes_per_pallet - len(active_b)
                    available_pallets.append(p)

    staging_pallets = [p for p in distinct_pallets if p.location_id is None]
    staging_boxes = [b for b in stock_boxes_list if b.location_id is None]
    from master.models import Location
    available_locations = list(
        Location.objects.filter(is_active=True).order_by("zone", "code")
    )

    qty_edited_alert = None
    sess_alert = request.session.get("qty_edited_alert")
    if sess_alert and sess_alert.get("receipt_pk") == receipt.pk:
        qty_edited_alert = request.session.pop("qty_edited_alert")

    return render(request, "receipts/show.html", {
        "receipt": receipt, "facts": facts, "qc": receipt.qc, "supplier_return": receipt.supplier_return,
        "supplier_returns": list(receipt.supplier_returns.all().order_by("-id")),
        "sample_handover": sample_handover,
        "has_sample_done": has_sample_done,
        "can_edit_qty": can_edit_qty,
        "qty_edited_alert": qty_edited_alert,
        "can_return": can_return,
        "max_returnable": max_returnable,
        "checks_list": checks_list,
        "checks_groups": checks_groups,
        "back_url": back_url,
        "unassigned_count": unassigned_count,
        "assigned_count": assigned_count,
        "total_pallets_count": total_pallets_count,
        "stored_pallets_count": stored_pallets_count,
        "staging_pallets_count": staging_pallets_count,
        "staging_pallets": staging_pallets,
        "staging_boxes": staging_boxes,
        "is_all_stored_to_rack": is_all_stored_to_rack,
        "active_sop_step": active_sop_step,
        "sop_step_status": sop_step_status,
        "first_staging_pallet": first_staging_pallet,
        "first_staging_box": first_staging_box,
        "available_pallets": available_pallets,
        "available_locations": available_locations,
        "is_already_stored": is_already_stored,
        "stored_boxes": stored_boxes,
        "batch_rows": batch_rows,
        "delivery_note_total": receipt.total_qty,
    })


@roles("gudang", "kepala", "spv")
@require_POST
def receipts_assign_pallet(request, pk):
    """
    Mengikat satu atau banyak muatan fisik (StockBox) ke sebuah palet permanen
    langsung dari halaman Detail Kedatangan Barang.
    Mendukung pengikatan bertahap (misal 50 koli ke palet A, 50 koli ke palet B).
    """
    receipt = get_object_or_404(Receipt.objects.select_related("material"), pk=pk)

    if not receipt.material.uses_pallet:
        flash_info(request, f"Barang {receipt.material.name} adalah barang non-palet (langsung ke rak). Tidak memerlukan palet.")
        return redirect("receipts.show", pk=receipt.pk)

    # Mode Multi-Palet Beruntun (Continuous Multi-Pallet Scan)
    multi_pallet_raw = request.POST.get("multi_pallet_data")
    if multi_pallet_raw:
        import json
        try:
            pallet_batches = json.loads(multi_pallet_raw)
        except Exception:
            pallet_batches = []

        if not pallet_batches:
            flash_error(request, "Data multi-palet kosong atau tidak valid.")
            return redirect("receipts.show", pk=receipt.pk)

        from master.models import Pallet
        now_ts = utils.now()
        total_boxes_assigned = 0
        assigned_pallets_list = []

        with transaction.atomic():
            for item in pallet_batches:
                p_code = (item.get("pallet_code") or "").strip().upper()
                box_ids = [_int(x) for x in item.get("box_ids", []) if _int(x)]
                if not p_code or not box_ids:
                    continue

                pallet = Pallet.objects.filter(barcode=p_code).first()
                if not pallet and not p_code.startswith("PLT-"):
                    pallet = Pallet.objects.filter(barcode=f"PLT-{p_code}").first()

                if not pallet:
                    flash_error(request, f"Barcode palet '{p_code}' tidak terdaftar di sistem Master Palet.")
                    return redirect("receipts.show", pk=receipt.pk)

                if not pallet.is_active:
                    flash_error(request, f"Palet {pallet.barcode} berstatus NON-AKTIF dan tidak dapat digunakan.")
                    return redirect("receipts.show", pk=receipt.pk)

                boxes_to_assign = list(
                    StockBox.objects.select_for_update()
                    .filter(receipt=receipt, id__in=box_ids, pallet__isnull=True)
                    .order_by("id")
                )

                if not boxes_to_assign:
                    continue

                active_boxes = list(pallet.active_boxes().exclude(id__in=[b.id for b in boxes_to_assign]).select_related("material"))
                if not receipt.material.allows_multi_box_pallet:
                    if len(boxes_to_assign) > 1:
                        flash_error(
                            request,
                            f"Palet {pallet.barcode}: Material {receipt.material.name} hanya mengizinkan 1 muatan per palet. "
                            f"Anda mencoba mengikat {len(boxes_to_assign)} muatan."
                        )
                        return redirect("receipts.show", pk=receipt.pk)
                    if active_boxes:
                        occupied = active_boxes[0]
                        flash_error(
                            request,
                            f"Palet {pallet.barcode} sudah terisi muatan {occupied.barcode} ({occupied.material.name}). "
                            f"Material karton/non-plastik tidak boleh digabung di satu palet."
                        )
                        return redirect("receipts.show", pk=receipt.pk)
                else:
                    max_cap = receipt.material.max_boxes_per_pallet
                    total_box_after = len(active_boxes) + len(boxes_to_assign)
                    if total_box_after > max_cap:
                        sisa_slot = max(0, max_cap - len(active_boxes))
                        flash_error(
                            request,
                            f"Palet {pallet.barcode} hanya tersisa {sisa_slot} slot (maks. {max_cap} bal). "
                            f"Anda mencoba memasukkan {len(boxes_to_assign)} muatan."
                        )
                        return redirect("receipts.show", pk=receipt.pk)
                    if active_boxes:
                        diff_mat = next((b for b in active_boxes if b.material_id != receipt.material_id), None)
                        if diff_mat:
                            flash_error(
                                request,
                                f"Palet {pallet.barcode} sudah terisi {diff_mat.material.name}. "
                                f"Tidak boleh mencampur jenis bahan kemas berbeda di satu palet."
                            )
                            return redirect("receipts.show", pk=receipt.pk)

                for b in boxes_to_assign:
                    is_first_store = (b.status == "terbuat")
                    b.pallet = pallet
                    b.status = "tersimpan"
                    b.stored_at = now_ts
                    b.save(update_fields=["pallet", "status", "stored_at"])

                    if is_first_store:
                        stock.move(
                            request.user,
                            "inbound",
                            receipt.material_id,
                            b.qty,
                            b.id,
                            receipt.receipt_no,
                            f"Disimpan ke palet {pallet.barcode}",
                        )

                total_boxes_assigned += len(boxes_to_assign)
                assigned_pallets_list.append(f"{pallet.barcode} ({len(boxes_to_assign)} muatan)")

            unassigned_left = StockBox.objects.filter(receipt=receipt, pallet__isnull=True).count()
            has_sample_done = bool(
                receipt.sample_returns.filter(status__in=["disetujui", "menunggu"]).exists()
                or receipt.sample_handovers.filter(status="diterima").exists()
                or receipt.qc_inspections.filter(result="lolos").exists()
            )
            distinct_pallets = list(Pallet.objects.filter(boxes__receipt=receipt).distinct())
            staging_pallets_exist = any(p.location_id is None for p in distinct_pallets)

            if unassigned_left == 0 and not staging_pallets_exist and has_sample_done and receipt.status not in ("rejected", "retur"):
                receipt.status = "tersimpan"
                receipt.save(update_fields=["status", "updated_at"])
            elif has_sample_done and receipt.status not in ("rejected", "retur", "tersimpan"):
                receipt.status = "released"
                receipt.save(update_fields=["status", "updated_at"])

            pallets_desc = ", ".join(assigned_pallets_list)
            stock.log(
                request.user,
                "Inbound",
                f"{total_boxes_assigned} muatan dokumen {receipt.receipt_no} berhasil diikat ke {len(assigned_pallets_list)} palet [{pallets_desc}].",
            )

            if unassigned_left > 0:
                flash_ok(
                    request,
                    f"Berhasil mengikat {total_boxes_assigned} muatan ke {len(assigned_pallets_list)} palet ({pallets_desc}). "
                    f"Masih tersisa {unassigned_left} muatan belum berpalet.",
                )
            else:
                flash_ok(
                    request,
                    f"Luar biasa! Seluruh {total_boxes_assigned} muatan dokumen {receipt.receipt_no} kini telah selesai diikat ke "
                    f"{len(assigned_pallets_list)} palet ({pallets_desc}).",
                )

        return redirect("receipts.show", pk=receipt.pk)

    pallet_code = (request.POST.get("pallet_code") or "").strip().upper()
    if not pallet_code:
        flash_error(request, "Barcode palet wajib diisi atau discan.")
        return redirect("receipts.show", pk=receipt.pk)

    from master.models import Pallet
    pallet = Pallet.objects.filter(barcode=pallet_code).first()
    if not pallet and not pallet_code.startswith("PLT-"):
        pallet = Pallet.objects.filter(barcode=f"PLT-{pallet_code}").first()

    if not pallet:
        flash_error(request, f"Barcode palet '{pallet_code}' tidak terdaftar di sistem Master Palet.")
        return redirect("receipts.show", pk=receipt.pk)

    if not pallet.is_active:
        flash_error(request, f"Palet {pallet.barcode} berstatus NON-AKTIF dan tidak dapat digunakan.")
        return redirect("receipts.show", pk=receipt.pk)

    # Ambil box yang dipilih
    raw_box_ids = request.POST.getlist("selected_boxes") or request.POST.getlist("selected_box")
    # Jika dikirim dalam format koma-separated (misal dari input hidden JS)
    if len(raw_box_ids) == 1 and "," in raw_box_ids[0]:
        raw_box_ids = [x.strip() for x in raw_box_ids[0].split(",") if x.strip()]

    target_box_ids = [_int(x) for x in raw_box_ids if _int(x)]

    with transaction.atomic():
        if target_box_ids:
            boxes_to_assign = list(
                StockBox.objects.select_for_update()
                .filter(receipt=receipt, id__in=target_box_ids)
                .order_by("id")
            )
        else:
            # Jika staf tidak memilih koli tertentu, ambil semua koli dokumen ini yang belum punya palet
            boxes_to_assign = list(
                StockBox.objects.select_for_update()
                .filter(receipt=receipt, pallet__isnull=True)
                .order_by("id")
            )

        if not boxes_to_assign:
            flash_info(request, "Tidak ada muatan yang perlu diikat ke palet.")
            return redirect("receipts.show", pk=receipt.pk)

        # Cek validasi kapasitas & muatan lain di palet
        active_boxes = list(pallet.active_boxes().exclude(id__in=[b.id for b in boxes_to_assign]).select_related("material"))
        if not receipt.material.allows_multi_box_pallet:
            if len(boxes_to_assign) > 1:
                flash_error(
                    request,
                    f"Palet {pallet.barcode}: Material {receipt.material.name} hanya mengizinkan 1 muatan per palet. "
                    f"Anda mencoba memasukkan {len(boxes_to_assign)} muatan. Silakan pilih 1 muatan saja."
                )
                return redirect("receipts.show", pk=receipt.pk)
            if active_boxes:
                occupied = active_boxes[0]
                flash_error(
                    request,
                    f"Palet {pallet.barcode} sudah terisi muatan {occupied.barcode} ({occupied.material.name}). "
                    f"Palet ini tidak dapat dipakai lagi sampai muatan sebelumnya dikirim ke produksi."
                )
                return redirect("receipts.show", pk=receipt.pk)
        else:
            max_cap = receipt.material.max_boxes_per_pallet
            total_box_after = len(active_boxes) + len(boxes_to_assign)
            if total_box_after > max_cap:
                sisa_slot = max(0, max_cap - len(active_boxes))
                flash_error(
                    request,
                    f"Palet {pallet.barcode} hanya tersisa {sisa_slot} slot (maks. {max_cap} bal). "
                    f"Anda mencoba memasukkan {len(boxes_to_assign)} muatan. Silakan pilih maksimal {sisa_slot} muatan."
                )
                return redirect("receipts.show", pk=receipt.pk)
            if active_boxes:
                # Validasi kesamaan material
                diff_mat = next((b for b in active_boxes if b.material_id != receipt.material_id), None)
                if diff_mat:
                    flash_error(
                        request,
                        f"Palet {pallet.barcode} sudah terisi {diff_mat.material.name}. "
                        f"Tidak boleh mencampur jenis bahan kemas berbeda di satu palet."
                    )
                    return redirect("receipts.show", pk=receipt.pk)

                # Validasi kesamaan batch jika material uses_batch
                if receipt.material.uses_batch:
                    target_batch = (boxes_to_assign[0].batch_no or "").strip()
                    diff_batch = next((b for b in active_boxes if (b.batch_no or "").strip() != target_batch), None)
                    if diff_batch:
                        flash_error(
                            request,
                            f"Palet {pallet.barcode} sudah terisi Batch {diff_batch.batch_no or '-'}. "
                            f"Tidak boleh mencampur batch berbeda di satu palet."
                        )
                        return redirect("receipts.show", pk=receipt.pk)

        # Simpan & ikat ke palet
        now_ts = utils.now()
        for b in boxes_to_assign:
            is_first_store = (b.status == "terbuat")
            b.pallet = pallet
            b.status = "tersimpan"
            b.stored_at = now_ts
            b.save(update_fields=["pallet", "status", "stored_at"])

            if is_first_store:
                stock.move(
                    request.user,
                    "inbound",
                    receipt.material_id,
                    b.qty,
                    b.id,
                    receipt.receipt_no,
                    f"Disimpan ke palet {pallet.barcode}",
                )

        # Cek apakah seluruh muatan dokumen ini sudah berpalet dan berstatus tersimpan
        unassigned_left = StockBox.objects.filter(receipt=receipt, pallet__isnull=True).count()
        boxes_terbuat_left = StockBox.objects.filter(receipt=receipt, status="terbuat").count()

        # Update receipt status bila relevan sesuai alur 5 tahap fisik
        has_sample_done = bool(
            receipt.sample_returns.filter(status__in=["disetujui", "menunggu"]).exists()
            or receipt.sample_handovers.filter(status="diterima").exists()
            or receipt.qc_inspections.filter(result="lolos").exists()
        )
        distinct_pallets = list(Pallet.objects.filter(boxes__receipt=receipt).distinct())
        staging_pallets_exist = any(p.location_id is None for p in distinct_pallets)

        if unassigned_left == 0 and not staging_pallets_exist and has_sample_done and receipt.status not in ("rejected", "retur"):
            receipt.status = "tersimpan"
            receipt.save(update_fields=["status", "updated_at"])
        elif has_sample_done and receipt.status not in ("rejected", "retur", "tersimpan"):
            receipt.status = "released"
            receipt.save(update_fields=["status", "updated_at"])

        stock.log(
            request.user,
            "Inbound",
            f"{len(boxes_to_assign)} muatan dokumen {receipt.receipt_no} berhasil diikat ke palet {pallet.barcode}.",
        )

        if unassigned_left > 0:
            flash_ok(
                request,
                f"Berhasil mengikat {len(boxes_to_assign)} muatan ke palet {pallet.barcode}. "
                f"Masih tersisa {unassigned_left} muatan belum berpalet.",
            )
        else:
            flash_ok(
                request,
                f"Luar biasa! Seluruh muatan dokumen {receipt.receipt_no} kini telah lengkap diikat ke palet "
                f"({len(boxes_to_assign)} muatan ke palet {pallet.barcode}).",
            )

    return redirect("receipts.show", pk=receipt.pk)


@roles("gudang", "kepala", "spv")
@require_POST
def receipts_assign_rack(request, pk):
    """Menyimpan satu atau banyak palet / muatan fisik dari dokumen penerimaan ke rak gudang (Putaway)
    langsung dari popup di halaman Detail Penerimaan Barang.
    Mendukung continuous scan / multi-putaway data (JSON array).
    """
    stock.assert_not_frozen()
    receipt = get_object_or_404(
        Receipt.objects.select_related("material"),
        pk=pk,
    )
    from master.models import Pallet, Location

    # Cek payload multi-putaway (JSON array)
    raw_multi = request.POST.get("multi_putaway_data")
    putaway_items = []
    if raw_multi:
        try:
            putaway_items = json.loads(raw_multi)
        except Exception:
            putaway_items = []

    # Fallback single putaway
    if not putaway_items:
        pallet_code = (request.POST.get("pallet_code") or "").strip().upper()
        location_code = (request.POST.get("location_code") or "").strip().upper()
        if pallet_code and location_code:
            putaway_items = [{"pallet_code": pallet_code, "location_code": location_code}]

    if not putaway_items:
        flash_error(request, "Silakan scan atau tentukan lokasi tujuan terlebih dahulu.")
        return redirect("receipts.show", pk=receipt.pk)

    now_ts = utils.now()
    stored_count = 0
    assigned_details = []

    with transaction.atomic():
        for item in putaway_items:
            p_code = (item.get("pallet_code") or "").strip().upper()
            l_code = (item.get("location_code") or "").strip().upper()

            if not l_code:
                continue

            location = Location.objects.filter(code=l_code).first()
            if not location:
                flash_error(request, f"Lokasi '{l_code}' tidak terdaftar di sistem Master Lokasi.")
                return redirect("receipts.show", pk=receipt.pk)
            if not location.is_active:
                flash_error(request, f"Lokasi '{location.code}' sedang nonaktif.")
                return redirect("receipts.show", pk=receipt.pk)

            if receipt.material.uses_pallet and p_code:
                pallet = Pallet.objects.select_for_update().filter(barcode=p_code).first()
                if not pallet and not p_code.startswith("PLT-"):
                    pallet = Pallet.objects.select_for_update().filter(barcode=f"PLT-{p_code}").first()
                if not pallet:
                    flash_error(request, f"Palet '{p_code}' tidak ditemukan di sistem.")
                    return redirect("receipts.show", pk=receipt.pk)

                # Validasi kapasitas lokasi jika pindah lokasi
                if location.is_full and pallet.location_id != location.id:
                    flash_error(
                        request,
                        f"Lokasi {location.code} sudah penuh (kapasitas {location.capacity_pallets} palet)."
                    )
                    return redirect("receipts.show", pk=receipt.pk)

                old_loc = pallet.location.code if pallet.location else "Staging Transit"
                pallet.location = location
                pallet.save(update_fields=["location", "updated_at"])

                # Muatan aktif di palet ini milik receipt
                boxes = list(pallet.boxes.filter(receipt=receipt))
                for b in boxes:
                    if b.status == "terbuat":
                        b.status = "tersimpan"
                        b.stored_at = now_ts
                        b.save(update_fields=["status", "stored_at"])
                        stock.move(
                            request.user,
                            "inbound",
                            receipt.material_id,
                            b.qty,
                            b.id,
                            receipt.receipt_no,
                            f"Disimpan ke lokasi {location.code} via palet {pallet.barcode}",
                        )

                stored_count += 1
                assigned_details.append(f"{pallet.barcode} -> {location.code}")
                stock.log(
                    request.user,
                    "Putaway",
                    f"Palet {pallet.barcode} dokumen {receipt.receipt_no} disimpan ke Lokasi {location.code} (dari {old_loc})",
                )
            else:
                # Barang non-palet (simpan box langsung ke rak)
                box_id = item.get("box_id")
                if box_id:
                    b = StockBox.objects.select_for_update().filter(id=box_id, receipt=receipt).first()
                    if b:
                        b.location = location
                        if b.status == "terbuat":
                            b.status = "tersimpan"
                            b.stored_at = now_ts
                        b.save(update_fields=["location", "status", "stored_at"])
                        stock.move(
                            request.user,
                            "inbound",
                            receipt.material_id,
                            b.qty,
                            b.id,
                            receipt.receipt_no,
                            f"Disimpan ke rak {location.code}",
                        )
                        stored_count += 1
                        assigned_details.append(f"Muatan {b.barcode} ➔ {location.code}")

        # Sinkronkan status dokumen bila seluruh muatan dan palet sudah berada di rak
        distinct_pallets = list(Pallet.objects.filter(boxes__receipt=receipt).distinct().select_related("location"))
        staging_pallets_left = sum(1 for p in distinct_pallets if p.location_id is None)
        unassigned_left = StockBox.objects.filter(receipt=receipt, pallet__isnull=True).count()

        if receipt.material.uses_pallet:
            is_all_stored = (len(distinct_pallets) > 0 and staging_pallets_left == 0 and unassigned_left == 0)
        else:
            is_all_stored = not StockBox.objects.filter(receipt=receipt, location__isnull=True).exists()

        has_sample_done = bool(
            receipt.sample_returns.filter(status__in=["disetujui", "menunggu"]).exists()
            or receipt.sample_handovers.filter(status="diterima").exists()
            or receipt.qc_inspections.filter(result="lolos").exists()
        )

        if is_all_stored and has_sample_done and receipt.status not in ("rejected", "retur"):
            receipt.status = "tersimpan"
            receipt.save(update_fields=["status", "updated_at"])
        elif has_sample_done and receipt.status not in ("rejected", "retur", "tersimpan"):
            receipt.status = "released"
            receipt.save(update_fields=["status", "updated_at"])

        if stored_count > 0:
            details_str = ", ".join(assigned_details[:3])
            if len(assigned_details) > 3:
                details_str += f", dan {len(assigned_details)-3} lainnya"
            flash_ok(
                request,
                f"Berhasil menyimpan {stored_count} palet/muatan ke rak gudang [{details_str}]."
            )
        else:
            flash_info(request, "Tidak ada data palet yang diproses.")

    return redirect("receipts.show", pk=receipt.pk)


@roles("gudang", "kepala", "spv")
@require_POST
def receipts_reject_and_return(request, pk):
    """Gudang / Kepala / SPV mengajukan retur bahan kemas ke supplier dari detail penerimaan (bisa sebagian atau total)."""
    from qc.models import SupplierReturn
    from outbound.models import Allocation
    from core import notify
    from django.urls import reverse

    receipt = get_object_or_404(
        Receipt.objects.select_related("material", "supplier"),
        pk=pk,
    )
    if receipt.status in ("rejected", "retur"):
        raise Abort(422, "Dokumen penerimaan ini sudah berstatus reject / retur.")

    alloc_qty = sum(
        a.qty for a in Allocation.objects.filter(
            stock_box__receipt=receipt,
            status__in=["dialokasikan", "terverifikasi", "diserahkan"],
        )
    )
    max_returnable = max(0, receipt.total_qty - alloc_qty)
    if max_returnable <= 0:
        raise Abort(422, "Seluruh muatan dari dokumen ini sudah dialokasikan ke produksi dan tidak dapat diretur.")

    raw_qty = request.POST.get("return_qty")
    return_qty = _int(raw_qty) if raw_qty else receipt.total_qty
    if not return_qty or return_qty < 1:
        raise Invalid("Jumlah barang yang diretur harus berupa angka lebih dari 0.")
    if return_qty > max_returnable:
        raise Invalid(f"Jumlah retur ({return_qty:,} {receipt.material.uom}) melebihi stok yang tersedia untuk diretur ({max_returnable:,} {receipt.material.uom}).")

    reason_cat = (request.POST.get("reason_category") or "").strip()
    reason_notes = (request.POST.get("reason_notes") or "").strip()

    parts = []
    if reason_cat and reason_cat != "Lainnya":
        parts.append(reason_cat)
    if reason_notes:
        parts.append(reason_notes)

    final_reason = " - ".join(parts).strip().upper() if parts else "TIDAK SESUAI SPESIFIKASI"
    is_full_return = (return_qty >= receipt.total_qty)

    photo_file = request.FILES.get("photo")
    if photo_file:
        if photo_file.size > 10 * 1024 * 1024:
            raise Invalid("Ukuran foto bukti kerusakan maksimal 10 MB.")
        allowed_ext = (".jpg", ".jpeg", ".png", ".webp", ".heic")
        if not photo_file.name.lower().endswith(allowed_ext):
            raise Invalid("Format foto harus berupa JPG, PNG, atau WEBP.")

    with transaction.atomic():
        if is_full_return:
            # Mode Retur Total: Seluruh kedatangan ditolak
            receipt.status = "rejected"
            receipt.save(update_fields=["status", "updated_at"])
            defaults = {
                "qty": return_qty,
                "reason": final_reason,
                "status": "diproses",
            }
            if photo_file:
                defaults["photo"] = photo_file
            ret, created = SupplierReturn.objects.get_or_create(
                receipt=receipt,
                defaults=defaults,
            )
            if not created:
                ret.qty = return_qty
                ret.reason = final_reason
                ret.status = "diproses"
                upd = ["qty", "reason", "status", "updated_at"]
                if photo_file:
                    ret.photo = photo_file
                    upd.append("photo")
                ret.save(update_fields=upd)
            receipt.sync_po_fulfillment()
        else:
            # Mode Retur Sebagian: Potong hanya barang yang rusak, sisa barang bagus tetap disimpan
            remaining_to_deduct = return_qty
            for box in receipt.stock_boxes.filter(qty__gt=0).order_by("-id"):
                deduct = min(box.qty, remaining_to_deduct)
                box.qty -= deduct
                remaining_to_deduct -= deduct
                if box.qty == 0:
                    box.status = "habis"
                    box.pallet = None
                    box.save(update_fields=["qty", "status", "pallet", "updated_at"])
                else:
                    box.save(update_fields=["qty", "updated_at"])

                # Jika muatan sudah tersimpan di sistem, catat pergerakan stok keluar (retur)
                if box.status == "tersimpan" or box.stockmovement_set.exists():
                    stock.move(
                        request.user,
                        "outbound",
                        box.material_id,
                        -deduct,
                        box.id,
                        f"RETUR-{receipt.receipt_no}",
                        f"Retur barang rusak ke supplier {receipt.supplier.name}: {final_reason}",
                    )
                if remaining_to_deduct <= 0:
                    break

            receipt.total_qty -= return_qty
            receipt.save(update_fields=["total_qty", "updated_at"])
            receipt.sync_po_fulfillment()

            SupplierReturn.objects.create(
                receipt=receipt,
                qty=return_qty,
                reason=final_reason,
                photo=photo_file,
                status="diproses",
            )

        log_type = "retur total" if is_full_return else "retur sebagian barang rusak"
        stock.log(
            request.user,
            "Retur",
            f"Pengajuan {log_type} {receipt.receipt_no} ({receipt.material.name}): {return_qty} {receipt.material.uom} diretur ke supplier {receipt.supplier.name} ({final_reason}). Sisa barang bagus: {receipt.total_qty} {receipt.material.uom}."
        )

        ret_doc = f"Surat Jalan {receipt.delivery_note_no}" if receipt.delivery_note_no else f"Dokumen {receipt.receipt_no}"
        notify.to_roles(
            ["gudang", "kepala", "qc"],
            "retur",
            f"Pengajuan Retur {ret_doc}",
            f"{request.user.name} mengajukan retur {return_qty} {receipt.material.uom} ke supplier {receipt.supplier.name}: {final_reason}",
            url=reverse("qc.returns"),
            level="warn",
        )

    if is_full_return:
        ret_doc = f"Surat Jalan {receipt.delivery_note_no}" if receipt.delivery_note_no else f"Dokumen {receipt.receipt_no}"
        flash_ok(request, f"Pengajuan retur total untuk {ret_doc} ({return_qty} {receipt.material.uom}) berhasil dibuat. Dokumen masuk ke daftar Retur Barang.")
    else:
        flash_ok(request, f"Pengajuan retur {return_qty} {receipt.material.uom} berhasil dibuat. Sisa {receipt.total_qty} {receipt.material.uom} barang bagus tetap aktif disimpan di gudang.")

    return redirect("receipts.show", pk=receipt.pk)


@roles("kepala", "spv")
@require_POST
def receipts_approve_checklist(request, pk):
    """Persetujuan / Approval dokumen checklist kedatangan barang oleh WH Supervisor / Superadmin."""
    receipt = get_object_or_404(Receipt, pk=pk)

    receipt.checklist_approved_by = request.user
    receipt.checklist_approved_at = utils.now()
    receipt.checklist_approval_status = "disetujui"
    receipt.save(update_fields=["checklist_approved_by", "checklist_approved_at", "checklist_approval_status"])

    stock.log(
        request.user,
        "Penerimaan",
        f"Checklist kedatangan barang {receipt.receipt_no} (Surat Jalan: {receipt.delivery_note_no or '-'}) disetujui & ditandatangani oleh {request.user.name}",
    )
    flash_ok(request, f"Checklist kedatangan barang berhasil disetujui & ditandatangani oleh {request.user.name}.")
    return redirect("receipts.show", pk=pk)


@roles(*STAFF)
@require_POST
def receipts_upload_docs(request, pk):
    """Unggah atau ajukan penggantian berkas foto/dokumen Surat Jalan & CoA pada dokumen penerimaan."""
    receipt = get_object_or_404(Receipt, pk=pk)
    is_admin_or_spv = request.user.role in ("kepala", "spv") or request.user.is_superuser

    has_new_sj = "doc_delivery_note_file" in request.FILES
    has_new_coa = "doc_coa_file" in request.FILES

    if not has_new_sj and not has_new_coa:
        flash_error(request, "Tidak ada file lampiran yang dipilih untuk diunggah.")
        return redirect("receipts.show", pk=pk)

    # Cek apakah aksi ini merupakan penggantian berkas yang sudah ada sebelumnya
    is_replacing_sj = has_new_sj and bool(receipt.doc_delivery_note_file)
    is_replacing_coa = has_new_coa and bool(receipt.doc_coa_file)
    is_replacement = is_replacing_sj or is_replacing_coa

    # Skenario 1: Dilakukan langsung oleh Superadmin / SPV
    if is_admin_or_spv:
        updated_fields = []
        if has_new_sj:
            receipt.doc_delivery_note_file = request.FILES["doc_delivery_note_file"]
            updated_fields.append("doc_delivery_note_file")
            if receipt.pending_delivery_note_file:
                receipt.pending_delivery_note_file.delete(save=False)
                receipt.pending_delivery_note_file = None
                updated_fields.append("pending_delivery_note_file")
        if has_new_coa:
            receipt.doc_coa_file = request.FILES["doc_coa_file"]
            updated_fields.append("doc_coa_file")
            if receipt.pending_coa_file:
                receipt.pending_coa_file.delete(save=False)
                receipt.pending_coa_file = None
                updated_fields.append("pending_coa_file")

        if receipt.doc_replacement_status == "menunggu":
            receipt.doc_replacement_status = "disetujui"
            receipt.doc_replacement_approved_by = request.user
            receipt.doc_replacement_approved_at = utils.now()
            updated_fields.extend(["doc_replacement_status", "doc_replacement_approved_by", "doc_replacement_approved_at"])

        receipt.save(update_fields=updated_fields)
        stock.log(
            request.user,
            "Penerimaan",
            f"Memperbarui lampiran dokumen checklist penerimaan {receipt.receipt_no} (Superadmin/SPV)",
        )
        flash_ok(request, "Lampiran dokumen checklist (Surat Jalan / CoA) berhasil disimpan langsung oleh Superadmin/SPV.")
        return redirect("receipts.show", pk=pk)

    # Skenario 2: Dilakukan oleh Staf Biasa (Gudang/QC)
    # 2a. Mengganti berkas yang sudah ada -> WAJIB PERSETUJUAN SUPERADMIN/SPV
    if is_replacement:
        reason = request.POST.get("replacement_reason", "").strip()
        if not reason:
            flash_error(request, "Mengganti berkas lampiran yang sudah ada memerlukan persetujuan Superadmin/SPV. Mohon isi Alasan Penggantian.")
            return redirect("receipts.show", pk=pk)

        updated_fields = ["doc_replacement_reason", "doc_replacement_status", "doc_replacement_requested_by", "doc_replacement_requested_at"]
        receipt.doc_replacement_reason = reason
        receipt.doc_replacement_status = "menunggu"
        receipt.doc_replacement_requested_by = request.user
        receipt.doc_replacement_requested_at = utils.now()

        if has_new_sj:
            if is_replacing_sj:
                receipt.pending_delivery_note_file = request.FILES["doc_delivery_note_file"]
                updated_fields.append("pending_delivery_note_file")
            else:
                # Berkas SJ sebelumnya kosong, langsung simpan
                receipt.doc_delivery_note_file = request.FILES["doc_delivery_note_file"]
                updated_fields.append("doc_delivery_note_file")

        if has_new_coa:
            if is_replacing_coa:
                receipt.pending_coa_file = request.FILES["doc_coa_file"]
                updated_fields.append("pending_coa_file")
            else:
                # Berkas CoA sebelumnya kosong, langsung simpan
                receipt.doc_coa_file = request.FILES["doc_coa_file"]
                updated_fields.append("doc_coa_file")

        receipt.save(update_fields=updated_fields)
        stock.log(
            request.user,
            "Penerimaan",
            f"Mengajukan penggantian lampiran checklist penerimaan {receipt.receipt_no}. Alasan: {reason}",
        )
        flash_ok(request, "Pengajuan penggantian lampiran berhasil dikirim. Menunggu persetujuan Superadmin / SPV.")
        return redirect("receipts.show", pk=pk)

    # 2b. Upload berkas awal (sebelumnya masih kosong) -> Boleh langsung tanpa approval
    updated_fields = []
    if has_new_sj:
        receipt.doc_delivery_note_file = request.FILES["doc_delivery_note_file"]
        updated_fields.append("doc_delivery_note_file")
    if has_new_coa:
        receipt.doc_coa_file = request.FILES["doc_coa_file"]
        updated_fields.append("doc_coa_file")

    receipt.save(update_fields=updated_fields)
    stock.log(
        request.user,
        "Penerimaan",
        f"Mengunggah lampiran berkas checklist penerimaan {receipt.receipt_no}",
    )
    flash_ok(request, "Lampiran berkas checklist berhasil diunggah.")
    return redirect("receipts.show", pk=pk)


@roles("kepala", "spv")
@require_POST
def receipts_approve_doc_replacement(request, pk):
    """Persetujuan penggantian lampiran dokumen checklist oleh Superadmin / SPV."""
    receipt = get_object_or_404(Receipt, pk=pk)

    if receipt.doc_replacement_status != "menunggu":
        flash_error(request, "Tidak ada pengajuan penggantian lampiran yang sedang menunggu persetujuan.")
        return redirect("receipts.show", pk=pk)

    updated_fields = [
        "doc_replacement_status",
        "doc_replacement_approved_by",
        "doc_replacement_approved_at",
    ]

    # Gantikan berkas lama dengan berkas yang diajukan
    if receipt.pending_delivery_note_file:
        receipt.doc_delivery_note_file = receipt.pending_delivery_note_file
        receipt.pending_delivery_note_file = None
        updated_fields.extend(["doc_delivery_note_file", "pending_delivery_note_file"])

    if receipt.pending_coa_file:
        receipt.doc_coa_file = receipt.pending_coa_file
        receipt.pending_coa_file = None
        updated_fields.extend(["doc_coa_file", "pending_coa_file"])

    receipt.doc_replacement_status = "disetujui"
    receipt.doc_replacement_approved_by = request.user
    receipt.doc_replacement_approved_at = utils.now()
    receipt.save(update_fields=updated_fields)

    stock.log(
        request.user,
        "Penerimaan",
        f"Menyetujui penggantian lampiran dokumen checklist penerimaan {receipt.receipt_no}",
    )
    flash_ok(request, "Penggantian lampiran dokumen checklist berhasil disetujui & diterapkan.")
    return redirect("receipts.show", pk=pk)


@roles("kepala", "spv")
@require_POST
def receipts_reject_doc_replacement(request, pk):
    """Penolakan pengajuan penggantian lampiran dokumen checklist oleh Superadmin / SPV."""
    receipt = get_object_or_404(Receipt, pk=pk)

    if receipt.doc_replacement_status != "menunggu":
        flash_error(request, "Tidak ada pengajuan penggantian lampiran yang sedang menunggu persetujuan.")
        return redirect("receipts.show", pk=pk)

    reject_notes = request.POST.get("reject_notes", "").strip()

    updated_fields = [
        "doc_replacement_status",
        "doc_replacement_reject_notes",
        "doc_replacement_approved_by",
        "doc_replacement_approved_at",
    ]

    # Hapus berkas usulan yang ditolak
    if receipt.pending_delivery_note_file:
        receipt.pending_delivery_note_file.delete(save=False)
        receipt.pending_delivery_note_file = None
        updated_fields.append("pending_delivery_note_file")

    if receipt.pending_coa_file:
        receipt.pending_coa_file.delete(save=False)
        receipt.pending_coa_file = None
        updated_fields.append("pending_coa_file")

    receipt.doc_replacement_status = "ditolak"
    receipt.doc_replacement_reject_notes = reject_notes
    receipt.doc_replacement_approved_by = request.user
    receipt.doc_replacement_approved_at = utils.now()
    receipt.save(update_fields=updated_fields)

    stock.log(
        request.user,
        "Penerimaan",
        f"Menolak penggantian lampiran dokumen checklist penerimaan {receipt.receipt_no}. Catatan: {reject_notes or '-'}",
    )
    flash_ok(request, "Pengajuan penggantian lampiran dokumen berhasil ditolak.")
    return redirect("receipts.show", pk=pk)


@roles("gudang", "kepala", "spv", "qc")
def receipts_print_checklist(request, pk):
    """Cetak dokumen checklist pemeriksaan barang kedatangan."""
    from qc.views import CHECKS, LETTER_TITLE, _consolidate_checklist_batches
    from qc.models import SampleHandoverLine
    from core import export

    receipt = get_object_or_404(
        Receipt.objects.select_related("material", "supplier", "received_by", "checklist_approved_by")
        .prefetch_related("qc_inspections__inspector", "qc_inspections__approved_by", "qc_inspections__samples", "stock_boxes"),
        pk=pk,
    )
    qc = receipt.qc

    # Ambil data kuantiti sampling yang sudah diambil QC (dari serah terima & scan muatan)
    sh_lines = SampleHandoverLine.objects.filter(handover__receipt=receipt)
    sample_map = {}
    for shl in sh_lines:
        q = shl.qty_sent or shl.qty_received or 0
        sample_map[shl.batch_no] = sample_map.get(shl.batch_no, 0) + q

    raw_samples = list(qc.samples.all()) if qc else []
    if not raw_samples:
        raw_samples = [
            {"batch_no": b.batch_no, "batch_qty": b.qty, "sample_qty": sample_map.get(b.batch_no, 0), "defect_qty": "-"}
            for b in receipt.stock_boxes.all()
        ]
    else:
        for s in raw_samples:
            if not getattr(s, "sample_qty", 0):
                s.sample_qty = sample_map.get(s.batch_no, 0)

    # Konsolidasi batch campuran (mis. '12345 (50) + 123456 (50)') ke batch induk masing-masing
    samples = _consolidate_checklist_batches(raw_samples, sample_map)

    total_sampling_qc = (
        (qc.sample_qty if qc and qc.sample_qty else 0)
        or sum(sample_map.values())
        or 0
    )

    if export.requested(request):
        uom = receipt.material.uom
        mark = lambda flag: "V" if flag else "X"
        body = [
            [
                s["batch_no"],
                s["batch_qty"],
                s["sample_qty"] or "-",
            ]
            for s in samples
        ]
        if not body:
            body = [[receipt.batch_no or "-", receipt.total_qty, total_sampling_qc or "-"]]
        body.append(["TOTAL", receipt.total_qty, total_sampling_qc or "-"])
        stamp = lambda t: t.strftime("%d-%m-%Y %H:%M") if t else "-"
        blocks = [
            ("title", LETTER_TITLE),
            ("kv", [
                ("No. penerimaan", receipt.receipt_no), ("Tanggal", receipt.created_at.strftime("%d-%m-%Y")),
                ("Nomor surat jalan", receipt.delivery_note_no or "-"), ("Nomor PO", receipt.po_number or "-"),
                ("Jenis barang", f"{receipt.material.name} ({receipt.material.code})"),
                ("Supplier", receipt.supplier.name),
                ("Jumlah barang", f"{receipt.total_qty} {uom}"), ("Nomor kendaraan", receipt.vehicle_plate or "-"),
                ("Jumlah sampling QC", f"{total_sampling_qc} {uom}" if total_sampling_qc else "-"),
            ]),
            ("gap",),
            ("table", ["Nomor Batch", "Jumlah", "Sampel QC"], body),
            ("gap",),
            ("table", ["Pengecekan", "Sesuai (V) / Tidak (X)"], [
                [label, mark(getattr(qc, key) if qc else getattr(receipt, key, False))] for key, label in CHECKS.items()
            ]),
            ("gap",),
            ("kv", [
                ("Hasil QC", qc.result.upper() if qc else "-"), ("Keterangan", (qc.notes if qc else "") or "-"),
                ("Status approval", qc.approval_status.upper() if qc else "-"), ("Catatan approval", (qc.approval_notes if qc else "") or "-"),
            ]),
            ("gap",),
            ("kv", [
                ("Dibuat oleh (Ka. Gudang)", qc.inspector.name if (qc and qc.inspector) else (receipt.received_by.name if receipt.received_by else "-")),
                ("Waktu", stamp(qc.created_at if qc else receipt.created_at)),
                ("Mengetahui (Supervisor)", qc.approved_by.name if (qc and qc.approved_by) else "-"),
                ("Waktu approval", stamp(qc.approved_at) if qc else "-"),
            ]),
        ]
        return export.form_response(request, f"checklist-terima-barang-{receipt.receipt_no}", LETTER_TITLE, blocks)

    return render(request, "qc/print.html", {
        "qc": qc,
        "receipt": receipt,
        "samples": samples,
        "total_sampling_qc": total_sampling_qc,
    })


@roles("kepala", "spv", feature="inbound.edit_qty")
def receipts_edit_qty(request, pk):
    """Koreksi kuantiti dokumen barang masuk oleh Superadmin / SPV jika staf gudang melakukan kesalahan input."""
    from outbound.models import Allocation

    receipt = get_object_or_404(
        Receipt.objects.select_related("supplier", "material", "received_by"),
        pk=pk,
    )

    # Periksa apakah muatan sudah dialokasikan / digunakan produksi
    has_allocations = Allocation.objects.filter(
        stock_box__receipt=receipt,
        status__in=["dialokasikan", "terverifikasi", "diserahkan"],
    ).exists()
    if has_allocations:
        flash_error(request, "Kuantiti dokumen tidak dapat diedit karena muatan sudah dialokasikan ke permintaan produksi.")
        return redirect("receipts.show", pk=pk)

    if receipt.status in ("rejected", "retur"):
        flash_error(request, f"Dokumen dengan status '{receipt.status}' tidak dapat diedit kuantitinya.")
        return redirect("receipts.show", pk=pk)

    all_boxes = list(receipt.stock_boxes.select_related("pallet").order_by("id"))
    is_already_stored = any(b.status == "tersimpan" or b.pallet_id is not None for b in all_boxes)
    stored_boxes = all_boxes if is_already_stored else []

    if request.method == "POST":
        d = request.POST
        reason = (d.get("reason") or "").strip()
        errors = []

        if not reason:
            errors.append("Alasan / catatan koreksi kuantiti wajib diisi untuk jejak audit.")

        if is_already_stored:
            # Mode A: Minimal 1 muatan sudah diikat palet / tersimpan di rak -> koreksi qty per box untuk SELURUH box
            new_box_qtys = {}
            for b in stored_boxes:
                field_val = d.get(f"box_qty_{b.pk}")
                val = _int(field_val)
                if val is None or val < 1:
                    errors.append(f"Kuantiti untuk box {b.barcode} harus angka lebih dari 0.")
                else:
                    new_box_qtys[b.pk] = val

            if errors:
                for e in errors:
                    flash_error(request, e)
                if request.POST.get("from_modal") or "inbound/dokumen" in request.META.get("HTTP_REFERER", ""):
                    return redirect("receipts.show", pk=receipt.pk)
            else:
                old_total = receipt.total_qty
                new_total = sum(new_box_qtys.values())
                with transaction.atomic():
                    for b in stored_boxes:
                        new_q = new_box_qtys[b.pk]
                        diff = new_q - b.qty
                        if diff != 0:
                            b.qty = new_q
                            b.save(update_fields=["qty"])
                            # Catat adjustment stok hanya untuk box yang sudah tersimpan di rak
                            if b.status == "tersimpan":
                                stock.move(
                                    request.user,
                                    "adjustment",
                                    b.material_id,
                                    diff,
                                    b.id,
                                    receipt.receipt_no,
                                    f"Koreksi kuantiti oleh {request.user.name}: {reason}",
                                )
                    receipt.total_qty = new_total
                    receipt.save(update_fields=["total_qty"])
                    if receipt.schedule:
                        receipt.schedule.update_fulfillment()

                    actor_role = "Gudang" if request.user.role == "gudang" else ("Supervisor" if request.user.role == "spv" else "Superadmin")
                    stock.log(
                        request.user,
                        "Inbound",
                        f"{actor_role} mengoreksi kuantiti dokumen {receipt.receipt_no} (per muatan) dari {old_total:,} menjadi {new_total:,} {receipt.material.uom}. Alasan: {reason}",
                    )
                request.session["qty_edited_alert"] = {
                    "receipt_pk": receipt.pk,
                    "old_total": old_total,
                    "new_total": new_total,
                    "uom": receipt.material.uom,
                }
                flash_ok(
                    request,
                    f"Kuantiti dokumen {receipt.receipt_no} berhasil dikoreksi dari {old_total:,} menjadi {new_total:,} {receipt.material.uom}. Disarankan cetak ulang label barcode jika memerlukan penyesuaian label fisik.",
                )
                return redirect("receipts.show", pk=receipt.pk)

        else:
            # Mode B: Muatan belum disimpan ke palet (status terbuat) -> koreksi batch & split ulang muatan
            needs_batch = bool(receipt.material and receipt.material.uses_batch)
            mat_cap = (receipt.material.default_box_capacity if receipt.material else 150) or 150
            clean = []
            for i, row in enumerate(_parse_batches(d), start=1):
                total = _int(row.get("total_qty"))
                no = (row.get("batch_no") or "").strip().upper()
                if not any([total, no]):
                    continue
                if needs_batch and not no:
                    errors.append(f"Batch #{i}: nomor batch wajib diisi.")
                if not needs_batch:
                    no = no or "-"
                if not total or total < 1:
                    errors.append(f"Batch #{i}: total qty harus lebih dari 0.")
                if total and total >= 1:
                    clean.append((no, total, mat_cap))

            pallet_total = sum(t for _, t, _ in clean)
            delivery_note_total = _int(d.get("delivery_note_total"))
            if delivery_note_total is not None:
                if delivery_note_total < 1:
                    errors.append("Total penerimaan (surat jalan) harus lebih dari 0.")
                elif delivery_note_total != pallet_total:
                    errors.append(
                        f"Ketidakcocokan Qty! Total penerimaan surat jalan ({delivery_note_total:,}) "
                        f"tidak sama dengan total item di rincian muatan ({pallet_total:,}). "
                        f"Selisih: {abs(pallet_total - delivery_note_total):,}."
                    )
            elif not errors and clean:
                delivery_note_total = pallet_total

            if not clean and not errors:
                errors.append("Isi minimal satu rincian batch / muatan.")

            if errors:
                for e in errors:
                    flash_error(request, e)
                if request.POST.get("from_modal") or "inbound/dokumen" in request.META.get("HTTP_REFERER", ""):
                    return redirect("receipts.show", pk=receipt.pk)
            else:
                old_total = receipt.total_qty
                old_boxes = receipt.boxes_needed
                grand_total = sum(t for _, t, _ in clean)
                combine_residuals = request.POST.get("combine_residual_batches", "1") in ("1", "true", "on", True)
                plans = plan_receipt_boxes(clean, mat_cap, combine_residuals=combine_residuals)
                boxes_needed = len(plans)

                unique_batches = list(dict.fromkeys(b for b, _, _ in clean))
                if len(unique_batches) == 1:
                    receipt_batch = unique_batches[0]
                else:
                    receipt_batch = "MULTI-BATCH"

                with transaction.atomic():
                    # Hapus stock_boxes lama yang masih status 'terbuat'
                    receipt.stock_boxes.filter(status="terbuat").delete()

                    # Re-generate stock boxes baru
                    index = 0
                    for p in plans:
                        index += 1
                        StockBox.objects.create(
                            receipt=receipt,
                            material=receipt.material,
                            batch_no=p['batch_no'],
                            qty=p['qty'],
                            received_date=receipt.receipt_date,
                            status="terbuat",
                            barcode=StockBox.make_barcode(receipt.receipt_no, index, date=receipt.receipt_date),
                        )

                    receipt.total_qty = grand_total
                    receipt.qty_per_box = mat_cap
                    receipt.boxes_needed = boxes_needed
                    receipt.batch_no = receipt_batch
                    receipt.save()
                    if receipt.schedule:
                        receipt.schedule.update_fulfillment()

                    actor_role = "Gudang" if request.user.role == "gudang" else ("Supervisor" if request.user.role == "spv" else "Superadmin")
                    stock.log(
                        request.user,
                        "Inbound",
                        f"{actor_role} mengoreksi kuantiti dokumen {receipt.receipt_no}: total {old_total:,} -> {grand_total:,} {receipt.material.uom} ({old_boxes} -> {boxes_needed} box). Alasan: {reason}",
                    )

                request.session["qty_edited_alert"] = {
                    "receipt_pk": receipt.pk,
                    "old_total": old_total,
                    "new_total": grand_total,
                    "uom": receipt.material.uom,
                }
                flash_ok(
                    request,
                    f"Kuantiti dokumen {receipt.receipt_no} berhasil dikoreksi dari {old_total:,} menjadi {grand_total:,} {receipt.material.uom} ({boxes_needed} muatan dibuat). Disarankan cetak ulang label barcode jika memerlukan penyesuaian label fisik.",
                )
                return redirect("receipts.show", pk=receipt.pk)

    # Menyiapkan data awal form untuk GET
    if is_already_stored:
        batch_rows = []
    else:
        # Kelompokkan batch yang sudah ada
        mat_cap = (receipt.material.default_box_capacity if receipt.material else 150) or 150
        boxes = list(receipt.stock_boxes.all().order_by("id"))
        grouped = {}
        for b in boxes:
            g = grouped.setdefault(b.batch_no, {"batch_no": b.batch_no, "total_qty": 0, "qty_per_box": mat_cap})
            g["total_qty"] += b.qty

        batch_rows = list(grouped.values())
        if not batch_rows:
            batch_rows = [{"batch_no": receipt.batch_no if receipt.batch_no != "MULTI-BATCH" else "", "total_qty": receipt.total_qty, "qty_per_box": mat_cap}]

    return render(
        request,
        "receipts/edit_qty.html",
        {
            "receipt": receipt,
            "is_already_stored": is_already_stored,
            "stored_boxes": stored_boxes,
            "batch_rows": batch_rows,
            "delivery_note_total": receipt.total_qty,
        },
    )


@roles(*STAFF)
@require_POST
def receipts_request_reprint(request, pk):
    """Staf gudang mengajukan permohonan cetak ulang barcode ke Supervisor/Admin."""
    receipt = get_object_or_404(Receipt.objects.select_related("material"), pk=pk)
    reason = (request.POST.get("reason") or "Kendala fisik pada stiker barcode").strip()
    target_label = (request.POST.get("target_label") or "Semua Muatan").strip()

    doc_label = receipt.delivery_note_no or receipt.receipt_no
    user_name = request.user.get_full_name() or request.user.username

    from core import notify
    notify.to_roles(
        roles=["kepala", "spv", "superadmin"],
        kind="permintaan",
        level="warn",
        title=f"Permohonan Cetak Ulang Barcode: {doc_label}",
        body=f"Diajukan oleh {user_name} ({target_label}). Alasan: {reason}.",
        url=f"/inbound/dokumen/{receipt.pk}",
        exclude=request.user,
    )

    stock.log(request.user, "Barcode", f"Pengajuan cetak ulang barcode: Dokumen {receipt.receipt_no} ({target_label}) - Alasan: {reason}")

    return JsonResponse({
        "ok": True,
        "message": "Permohonan cetak ulang berhasil dikirim ke atasan.",
    })


@roles("kepala", "spv", "superadmin")
@require_POST
def receipts_approve_reprint(request, pk):
    """Supervisor/Admin menyetujui cetak ulang barcode dan mencatatnya ke log serta notifikasi."""
    from core.models import ActivityLog
    receipt = get_object_or_404(Receipt.objects.select_related("material").prefetch_related("stock_boxes"), pk=pk)
    reason = (request.POST.get("reason") or "Persetujuan Supervisor").strip()
    target_label = (request.POST.get("target_label") or "Semua Muatan").strip()
    box_id = (request.POST.get("box") or "").strip()
    boxes_param = (request.POST.get("boxes") or "").strip()

    doc_label = receipt.delivery_note_no or receipt.receipt_no
    approver_name = request.user.get_full_name() or request.user.username

    boxes = list(receipt.stock_boxes.all())
    selected_raw = [x.strip() for x in (boxes_param or box_id).split(",") if x.strip()]
    if selected_raw:
        boxes = [b for b in boxes if str(b.id) in selected_raw or b.barcode in selected_raw]

    print_logs = ActivityLog.objects.filter(
        module="Barcode",
        description__contains=f"label: Dokumen {receipt.receipt_no}"
    ).order_by("id")
    current_print_number = print_logs.count() + 1
    subset_txt = f" [Sebagian {len(boxes)} box]" if selected_raw else ""
    stock.log(request.user, "Barcode", f"Cetak ulang barcode label: Dokumen {receipt.receipt_no} (ke-{current_print_number}, {len(boxes)} box){subset_txt} - Alasan: {reason}")

    from core import notify
    notify.to_roles(
        roles=["gudang", "kepala", "spv"],
        kind="status",
        level="ok",
        title=f"Cetak Ulang Barcode Disetujui: {doc_label}",
        body=f"Disetujui oleh {approver_name} ({len(boxes)} box). Alasan: {reason}. Stiker fisik sedang dicetak di mesin printer.",
        url=f"/inbound/dokumen/{receipt.pk}",
    )

    return JsonResponse({
        "ok": True,
        "message": f"Cetak ulang barcode Dokumen {doc_label} berhasil disetujui.",
    })


@roles(*STAFF, feature="inbound.receipt")
def labels_show(request, pk):
    """Cetak label barcode (QR Code) untuk semua muatan pada satu penerimaan."""
    from core.models import ActivityLog
    receipt = get_object_or_404(Receipt.objects.select_related("material").prefetch_related("stock_boxes"), pk=pk)

    # Sinkronisasi barcode muatan lama ke format YY3111NNNNNNN (mis. 2631110000001)
    boxes = list(receipt.stock_boxes.all().order_by("id"))
    for idx, b in enumerate(boxes, start=1):
        if not StockBox.is_valid_barcode(b.barcode):
            new_bc = StockBox.make_barcode(receipt.receipt_no, idx, date=receipt.receipt_date)
            if not StockBox.objects.filter(barcode=new_bc).exclude(pk=b.pk).exists():
                b.barcode = new_bc
                b.save(update_fields=["barcode"])

    # Filter muatan tertentu jika ada parameter boxes / box (ID atau barcode) atau only_unprinted=1
    selected_raw = request.GET.getlist('boxes') or request.GET.getlist('box')
    if not selected_raw and request.GET.get('boxes'):
        selected_raw = [x.strip() for x in request.GET.get('boxes').split(',') if x.strip()]
    elif not selected_raw and request.GET.get('box'):
        selected_raw = [x.strip() for x in request.GET.get('box').split(',') if x.strip()]

    is_subset = bool(selected_raw)
    if selected_raw:
        boxes = [b for b in boxes if str(b.id) in selected_raw or b.barcode in selected_raw]
    elif request.GET.get("only_unprinted") == "1":
        boxes = [b for b in boxes if (b.print_count or 0) == 0]
        is_subset = True

    if not boxes:
        flash_error(request, "Semua barcode muatan yang diminta sudah pernah dicetak atau tidak ditemukan.")
        return redirect("receipts.show", pk=receipt.pk)

    # Cek riwayat cetak barcode per-muatan (StockBox.print_count) + audit log dokumen
    print_logs = ActivityLog.objects.filter(
        module="Barcode",
        description__contains=f"label: Dokumen {receipt.receipt_no}"
    ).order_by("id")
    prev_print_count = print_logs.count()
    already_printed_boxes = [b for b in boxes if (b.print_count or 0) > 0]
    is_reprint_param = request.GET.get("is_reprint") == "1"
    is_reprint = is_reprint_param or bool(already_printed_boxes)
    reprint_reason = (request.GET.get("reason") or "").strip()

    # Cetak barcode per muatan hanya sekali.
    # - Operator Gudang: terkunci total bila sudah pernah dicetak.
    # - SPV/Kepala/Admin: wajib melalui alur Cetak Ulang (is_reprint=1 & alasan terisi).
    if already_printed_boxes:
        is_approver = getattr(request.user, "role", None) in ("kepala", "spv", "superadmin") or getattr(request.user, "is_superuser", False)
        if not is_approver:
            flash_error(request, "Barcode muatan yang dipilih sudah pernah dicetak dan terkunci. Pencetakan ulang (reprint) wajib melalui persetujuan Supervisor atau Admin.")
            return redirect("receipts.show", pk=receipt.pk)
        if not is_reprint_param or not reprint_reason:
            flash_error(request, "Barcode muatan ini sudah pernah dicetak. Untuk cetak ulang, gunakan tombol Cetak Ulang dan isi alasannya.")
            return redirect("receipts.show", pk=receipt.pk)

    # Cegah double logging jika browser me-refresh halaman cetak yang sama dalam 15 detik
    last_log = print_logs.last()
    should_log = bool(boxes)
    if should_log and already_printed_boxes and last_log and last_log.user_id == request.user.id and not reprint_reason:
        from django.utils import timezone
        if (timezone.now() - last_log.created_at).total_seconds() < 15:
            should_log = False

    if should_log:
        from django.db.models import F
        StockBox.objects.filter(pk__in=[b.pk for b in boxes]).update(print_count=F("print_count") + 1)
        if not is_reprint:
            subset_txt = f" [Sebagian {len(boxes)} box]" if is_subset else ""
            stock.log(request.user, "Barcode", f"Cetak barcode label: Dokumen {receipt.receipt_no} ({len(boxes)} box){subset_txt}")
            current_print_number = prev_print_count + 1
        else:
            current_print_number = prev_print_count + 1
            reason_txt = f" - Alasan: {reprint_reason}" if reprint_reason else ""
            subset_txt = f" [Sebagian {len(boxes)} box]" if is_subset else ""
            stock.log(request.user, "Barcode", f"Cetak ulang barcode label: Dokumen {receipt.receipt_no} (ke-{current_print_number}, {len(boxes)} box){subset_txt}{reason_txt}")

            from core import notify
            doc_label = receipt.delivery_note_no or receipt.receipt_no
            approver_name = request.user.get_full_name() or request.user.username
            notify.to_roles(
                roles=["gudang", "kepala", "spv"],
                kind="status",
                level="ok",
                title=f"Cetak Ulang Barcode Disetujui: {doc_label}",
                body=f"Disetujui oleh {approver_name} ({len(boxes)} box). Alasan: {reprint_reason or 'Persetujuan Supervisor'}.",
                url=f"/inbound/dokumen/{receipt.pk}",
            )
    else:
        current_print_number = prev_print_count or 1

    now_str = utils.now().strftime("%d/%m/%Y %H:%M")
    items = []
    for b in boxes:
        created_dt = b.created_at if (hasattr(b, "created_at") and b.created_at) else getattr(receipt, "created_at", None)
        if created_dt:
            created_str = created_dt.strftime("%d/%m/%Y %H:%M")
        elif b.received_date:
            created_str = b.received_date.strftime("%d/%m/%Y")
        elif receipt.receipt_date:
            created_str = receipt.receipt_date.strftime("%d/%m/%Y")
        else:
            created_str = "-"
        items.append({
            "value": b.barcode,
            "title": receipt.material.name,
            "material_code": receipt.material.code,
            "batch_no": b.batch_no if (b.batch_no and b.batch_no != "-") else None,
            "qty_idnum": f"{b.qty:,}".replace(",", "."),
            "qty": b.qty,
            "uom": receipt.material.uom,
            "sub": (f"Batch {b.batch_no} · " if b.batch_no and b.batch_no != "-" else "") + f"{b.qty:,} {receipt.material.uom}".replace(",", "."),
            "created_date": created_str,
            "print_date": now_str,
        })
    return render(request, "receipts/labels.html", {
        "receipt": receipt,
        "items": items,
        "is_reprint": is_reprint,
        "print_number": current_print_number,
        "reprint_reason": reprint_reason,
    })


# ---------------------------------------------------------------- Penyimpanan muatan (putaway) ke rak gudang
@roles(*STAFF, feature="inbound.putaway")
def putaway_index(request):
    """Halaman Putaway: Simpan Palet / Muatan ke Rak Gudang.
    Mendukung pemindaian cepat handheld barcode scanner (Scan Palet -> Scan Rak).
    """
    from core.stock import PHYSICAL

    prefill_pallet = (request.GET.get("pallet") or "").strip().upper()
    prefill_box = (request.GET.get("box") or "").strip()

    # Otomatis tandai muatan lama non-palet yang masih 'terbuat' menjadi 'tersimpan'
    old_non_pallet_boxes = list(StockBox.objects.filter(status="terbuat").select_related("material", "receipt"))
    if old_non_pallet_boxes:
        now_ts = utils.now()
        for b in old_non_pallet_boxes:
            if not b.material.uses_pallet:
                b.status = "tersimpan"
                b.stored_at = now_ts
                b.save(update_fields=["status", "stored_at"])
                stock.move(request.user, "inbound", b.material_id, b.qty, b.id, b.receipt.receipt_no, f"Disimpan: muatan {b.barcode} (tanpa palet)")
                if not StockBox.objects.filter(receipt_id=b.receipt_id, status="terbuat").exists():
                    Receipt.objects.filter(pk=b.receipt_id, status="released").update(status="tersimpan")

    # Ambil palet yang memiliki muatan aktif dan belum diletakkan di rak (Staging Gudang)
    staging_pallets = list(
        Pallet.objects.filter(is_active=True, location__isnull=True)
        .prefetch_related("boxes__material", "boxes__receipt__supplier")
        .annotate(active_box_count=Count("boxes", filter=Q(boxes__status__in=PHYSICAL)))
        .filter(active_box_count__gt=0)
        .order_by("-updated_at")
    )

    # Kelompokkan palet transit / staging per Kedatangan (Receipt / Surat Jalan)
    staging_by_receipt = []
    receipt_groups = {}

    for p in staging_pallets:
        active_b = list(p.active_boxes())
        p.cached_active_boxes = active_b
        first_b = active_b[0] if active_b else None
        rcpt = first_b.receipt if first_b else None
        r_id = rcpt.id if rcpt else 0

        if r_id not in receipt_groups:
            if rcpt:
                all_rcpt_pallets = list(
                    Pallet.objects.filter(boxes__receipt=rcpt, boxes__status__in=PHYSICAL).distinct()
                )
                tot_p = len(all_rcpt_pallets)
                stored_p = sum(1 for pl in all_rcpt_pallets if pl.location_id is not None)
            else:
                tot_p = 0
                stored_p = 0

            receipt_groups[r_id] = {
                "receipt": rcpt,
                "pallets": [],
                "total_boxes": 0,
                "total_qty": 0,
                "total_pallets": tot_p,
                "stored_pallets": stored_p,
                "materials": set(),
                "batches": set(),
                "delivery_note_no": (rcpt.delivery_note_no or rcpt.receipt_no) if rcpt else "Tanpa Surat Jalan",
                "po_number": rcpt.po_number if rcpt else "",
                "supplier_name": rcpt.supplier.name if (rcpt and rcpt.supplier) else "Supplier Umum",
                "receipt_date": rcpt.receipt_date if rcpt else None,
                "uom": rcpt.material.uom if (rcpt and rcpt.material) else "",
            }
            staging_by_receipt.append(receipt_groups[r_id])

        grp = receipt_groups[r_id]
        grp["pallets"].append(p)
        grp["total_boxes"] += len(active_b)
        grp["total_qty"] += sum(b.qty for b in active_b)
        for b in active_b:
            if b.material:
                grp["materials"].add(b.material.name)
            if b.batch_no:
                grp["batches"].add(b.batch_no)

    # Ambil juga dokumen kedatangan aktif yang memiliki muatan untuk disimpan ke rak
    active_rcpts = list(
        Receipt.objects.filter(status__in=["released", "menunggu_qc", "terbuat", "in_progress"])
        .select_related("supplier", "material")
        .order_by("-receipt_date", "-id")[:30]
    )
    for rcpt in active_rcpts:
        if rcpt.id not in receipt_groups:
            all_rcpt_pallets = list(
                Pallet.objects.filter(boxes__receipt=rcpt, boxes__status__in=PHYSICAL).distinct()
            )
            tot_p = len(all_rcpt_pallets)
            stored_p = sum(1 for pl in all_rcpt_pallets if pl.location_id is not None)
            staging_p = [p for p in all_rcpt_pallets if p.location_id is None]
            rcpt_b = list(rcpt.stock_boxes.filter(status__in=PHYSICAL).select_related("material"))
            tot_b = len(rcpt_b)
            tot_q = sum(b.qty for b in rcpt_b)
            mats = set(b.material.name for b in rcpt_b if b.material)
            batches = set(b.batch_no for b in rcpt_b if b.batch_no)

            # Hanya tampilkan jika masih ada muatan/palet yang belum tersimpan di rak
            if (rcpt.material and rcpt.material.uses_pallet and staging_p) or (rcpt.material and not rcpt.material.uses_pallet and any(b.location_id is None for b in rcpt_b)):
                receipt_groups[rcpt.id] = {
                    "receipt": rcpt,
                    "pallets": staging_p,
                    "total_boxes": tot_b,
                    "total_qty": tot_q,
                    "total_pallets": tot_p,
                    "stored_pallets": stored_p,
                    "materials": mats,
                    "batches": batches,
                    "delivery_note_no": (rcpt.delivery_note_no or rcpt.receipt_no),
                    "po_number": rcpt.po_number or "",
                    "supplier_name": rcpt.supplier.name if rcpt.supplier else "Supplier Umum",
                    "receipt_date": rcpt.receipt_date,
                    "uom": rcpt.material.uom if rcpt.material else "",
                }
                staging_by_receipt.append(receipt_groups[rcpt.id])

    # Ambil seluruh detail muatan box untuk setiap Surat Jalan agar dapat ditampilkan di popup modal
    rcpt_ids = [grp["receipt"].id for grp in staging_by_receipt if grp["receipt"]]
    boxes_by_rcpt = {}
    if rcpt_ids:
        all_rcpt_boxes = (
            StockBox.objects.filter(receipt_id__in=rcpt_ids, status__in=PHYSICAL)
            .select_related("material", "pallet__location", "location")
            .order_by("pallet__barcode", "id")
        )
        for b in all_rcpt_boxes:
            boxes_by_rcpt.setdefault(b.receipt_id, []).append(b)

    for grp in staging_by_receipt:
        rcpt = grp["receipt"]
        r_id = rcpt.id if rcpt else 0
        r_boxes = boxes_by_rcpt.get(r_id, [])
        tot_b = len(r_boxes)
        stored_b = sum(1 for b in r_boxes if (b.location_id is not None or (b.pallet_id and b.pallet and b.pallet.location_id is not None)))
        remaining_b = max(0, tot_b - stored_b)
        tot_q = sum(b.qty for b in r_boxes)

        grp["total_boxes"] = tot_b
        grp["stored_boxes"] = stored_b
        grp["remaining_boxes"] = remaining_b
        if tot_q > 0:
            grp["total_qty"] = tot_q

        def _clean_unique_batches(raw_batches):
            uniq = []
            seen = set()
            for raw in sorted(raw_batches):
                for part in str(raw or "").split("+"):
                    code = re.sub(r"\s*\([^)]*\)\s*$", "", part).strip()
                    if code and code != "-" and code not in seen:
                        seen.add(code)
                        uniq.append(code)
            return ", ".join(uniq) or "-"

        def _format_box_batch(raw):
            s_raw = (raw or "").strip()
            if not s_raw or s_raw == "-":
                return "-"
            if "+" in s_raw:
                parts = [p.strip() for p in s_raw.split("+") if p.strip()]
                return "Campur: " + " & ".join(parts)
            return s_raw

        grp["materials_display"] = ", ".join(sorted(grp["materials"])) or "Bahan Kemas"
        grp["batches_display"] = _clean_unique_batches(grp["batches"])
        s = grp["stored_pallets"]
        t = max(grp["total_pallets"] or len(grp["pallets"]), s)
        grp["total_pallets"] = t
        grp["remaining_pallets"] = max(0, t - s)

        uses_pallet = bool(rcpt and rcpt.material and rcpt.material.uses_pallet and t > 0)
        grp["uses_pallet"] = uses_pallet
        grp["is_carton"] = bool(rcpt and rcpt.material and "karton" in (rcpt.material.name or "").lower())

        if uses_pallet:
            grp["unit_label"] = "Palet"
            grp["stored_count"] = s
            grp["total_count"] = t
            grp["remaining_count"] = grp["remaining_pallets"]
            grp["progress_pct"] = int((s / t) * 100) if t > 0 else 0
            grp["is_complete"] = (t > 0 and grp["remaining_count"] == 0)
        else:
            grp["unit_label"] = "Box"
            grp["stored_count"] = stored_b
            grp["total_count"] = tot_b
            grp["remaining_count"] = remaining_b
            grp["progress_pct"] = int((stored_b / tot_b) * 100) if tot_b > 0 else 0
            grp["is_complete"] = (tot_b > 0 and remaining_b == 0)

        grp["detail_script_id"] = f"receipt-boxes-json-{r_id}"
        r_boxes = boxes_by_rcpt.get(r_id, [])
        detail_list = []
        for b in r_boxes:
            p = b.pallet
            loc = p.location if p else b.location
            p_style = p.color_style() if (p and callable(getattr(p, "color_style", None))) else (getattr(p, "color_style", {}) if p else {})
            z_style = loc.zone_style() if (loc and callable(getattr(loc, "zone_style", None))) else (getattr(loc, "zone_style", {}) if loc else {})
            detail_list.append({
                "id": b.id,
                "box_barcode": b.barcode,
                "pallet_barcode": p.barcode if p else "Non-Palet",
                "pallet_badge": p_style.get("badge", "bg-purple-100 text-purple-900 border-purple-300") if p else "bg-gray-100 text-gray-700 border-gray-300",
                "pallet_dot": p_style.get("dot", "bg-purple-500") if p else "bg-gray-400",
                "location_code": loc.code if loc else "Area Transit / Staging",
                "is_stored": bool(loc),
                "zone": loc.zone if loc else "Area Transit",
                "zone_badge": z_style.get("badge", "bg-amber-100 text-amber-800 border-amber-300") if loc else "bg-amber-100 text-amber-800 border-amber-300",
                "batch_no": _format_box_batch(b.batch_no),
                "qty": b.qty,
                "uom": b.material.uom if b.material else "",
            })
        grp["boxes_detail"] = detail_list

    # 1. Ambil palet yang sudah diletakkan di lokasi (untuk riwayat / opsi relokasi pindah lokasi)
    stored_pallets_qs = (
        Pallet.objects.filter(is_active=True, location__isnull=False)
        .select_related("location")
        .prefetch_related("boxes__material", "boxes__receipt")
        .annotate(active_box_count=Count("boxes", filter=Q(boxes__status__in=PHYSICAL)))
        .filter(active_box_count__gt=0)
    )
    total_stored_pallets = stored_pallets_qs.count()
    stored_pallets = list(stored_pallets_qs.order_by("-updated_at")[:50])

    # 2. Ambil box non-palet (Isolasi, Kabelties) yang diletakkan langsung di lokasi
    stored_non_pallet_boxes = list(
        StockBox.objects.filter(
            status__in=PHYSICAL,
            location__isnull=False,
            pallet__isnull=True,
        )
        .select_related("location", "material", "receipt")
        .order_by("-stored_at", "-id")[:100]
    )

    # Struktur per Lokasi dengan daftar palet & muatan di dalamnya (Dropdown / Accordion)
    stored_locations_map = {}
    for p in stored_pallets:
        loc = p.location
        if not loc:
            continue
        if loc.id not in stored_locations_map:
            stored_locations_map[loc.id] = {
                "location": loc,
                "code": loc.code,
                "name": loc.name or "—",
                "pallets": [],
                "non_pallet_boxes": [],
                "total_boxes": 0,
                "materials_set": set(),
            }

        active_boxes = [b for b in p.boxes.all() if b.status in PHYSICAL]
        box_count = len(active_boxes)
        tot_qty = sum(b.qty for b in active_boxes)
        first_b = active_boxes[0] if active_boxes else None
        mat = first_b.material if first_b else None
        uom = mat.uom if mat else "Pcs"
        is_carton = bool(mat and "karton" in (mat.name or "").lower())

        stored_locations_map[loc.id]["total_boxes"] += box_count
        stored_locations_map[loc.id].setdefault("total_qty", 0)
        stored_locations_map[loc.id]["total_qty"] += tot_qty
        if uom:
            stored_locations_map[loc.id]["primary_uom"] = uom

        mat_names = ", ".join(sorted({b.material.name for b in active_boxes if b.material}))
        batch_nos = ", ".join(sorted({b.batch_no for b in active_boxes if b.batch_no}))
        if mat_names:
            stored_locations_map[loc.id]["materials_set"].add(mat_names)

        # Karton disimpan langsung di atas palet per lembar/pcs (bukan di dalam box)
        if is_carton:
            qty_label = f"{tot_qty:,} {uom}".replace(",", ".")
        elif mat and mat.uses_pallet:
            qty_label = f"{tot_qty:,} {uom}".replace(",", ".")
        else:
            qty_label = f"{box_count} Box"

        stored_locations_map[loc.id]["pallets"].append({
            "pallet": p,
            "barcode": p.barcode,
            "color_style": p.color_style,
            "box_count": box_count,
            "total_qty": tot_qty,
            "uom": uom,
            "qty_label": qty_label,
            "is_carton": is_carton,
            "material_name": mat_names or "—",
            "batch_no": batch_nos or "-",
        })

    # Masukkan box non-palet ke dalam lokasi
    for b in stored_non_pallet_boxes:
        loc = b.location
        if not loc:
            continue
        if loc.id not in stored_locations_map:
            stored_locations_map[loc.id] = {
                "location": loc,
                "code": loc.code,
                "name": loc.name or "—",
                "pallets": [],
                "non_pallet_boxes": [],
                "total_boxes": 0,
                "total_qty": 0,
                "materials_set": set(),
            }
        stored_locations_map[loc.id]["total_boxes"] += 1
        stored_locations_map[loc.id].setdefault("total_qty", 0)
        stored_locations_map[loc.id]["total_qty"] += b.qty
        if b.material and b.material.uom:
            stored_locations_map[loc.id]["primary_uom"] = b.material.uom
        if b.material and b.material.name:
            stored_locations_map[loc.id]["materials_set"].add(b.material.name)
        stored_locations_map[loc.id]["non_pallet_boxes"].append({
            "box": b,
            "barcode": b.barcode,
            "box_count": 1,
            "qty": b.qty,
            "uom": b.material.uom if b.material else "",
            "material_name": b.material.name if b.material else "—",
            "batch_no": b.batch_no or "-",
        })

    stored_locations = []
    for loc_id, item in stored_locations_map.items():
        item["pallet_count"] = len(item["pallets"])
        item["non_pallet_count"] = len(item["non_pallet_boxes"])
        item["materials_summary"] = " · ".join(sorted(item["materials_set"])) if item["materials_set"] else "—"
        
        # Hitung kuantiti per satuan (UOM) agar tidak mencampur Pcs karton dengan Roll isolasi
        uom_totals = {}
        for plt in item["pallets"]:
            u = plt.get("uom") or "Pcs"
            uom_totals[u] = uom_totals.get(u, 0) + plt.get("total_qty", 0)
        for bx in item["non_pallet_boxes"]:
            u = bx.get("uom") or "Box"
            uom_totals[u] = uom_totals.get(u, 0) + bx.get("qty", 0)

        if uom_totals:
            parts = [f"{q:,} {u}".replace(",", ".") for u, q in uom_totals.items() if q > 0]
            item["total_muatan_display"] = " · ".join(parts) if parts else "-"
        elif item["pallet_count"] > 0:
            item["total_muatan_display"] = f"{item['pallet_count']} Palet"
        elif item["non_pallet_count"] > 0:
            item["total_muatan_display"] = f"{item['non_pallet_count']} Box"
        else:
            item["total_muatan_display"] = "-"
        stored_locations.append(item)
    stored_locations.sort(key=lambda x: x["code"])

    # Muatan non-palet (Kabel Ties, Isolasi, dll) yang belum punya lokasi
    non_pallet_boxes = list(
        StockBox.objects.filter(
            status__in=PHYSICAL,
            pallet__isnull=True,
            location__isnull=True,
            material__use_pallet=False,
        )
        .select_related("material", "receipt")
        .order_by("-id")[:30]
    )

    # Hitung ringkasan muatan di staging (belum disimpan)
    staging_pallets_count = len(staging_pallets)
    staging_non_pallet_count = StockBox.objects.filter(
        status__in=PHYSICAL,
        pallet__isnull=True,
        location__isnull=True,
        material__use_pallet=False,
    ).count()

    # Hitung ringkasan muatan di lokasi (sudah disimpan)
    stored_pallets_count = total_stored_pallets
    stored_non_pallet_count = StockBox.objects.filter(
        status__in=PHYSICAL,
        pallet__isnull=True,
        location__isnull=False,
    ).count()

    # Urutkan staging_by_receipt secara FIFO (Surat Jalan yang datang paling awal di atas)
    staging_by_receipt.sort(
        key=lambda g: (
            g["receipt_date"] or datetime.date.max,
            g["receipt"].id if g.get("receipt") else 999999999,
        )
    )

    # Cari Surat Jalan paling lama (FIFO) yang masih memiliki muatan berpalet belum diikat ke palet
    oldest_unassigned_receipt = None
    unassigned_receipts_qs = (
        Receipt.objects.filter(
            material__use_pallet=True,
            stock_boxes__pallet__isnull=True,
            stock_boxes__status__in=PHYSICAL,
        )
        .exclude(status__in=["rejected", "retur"])
        .select_related("material", "supplier")
        .order_by("receipt_date", "created_at", "id")
        .distinct()
    )
    for rc in unassigned_receipts_qs:
        if rc.material.uses_pallet:
            oldest_unassigned_receipt = rc
            break

    # Surat Jalan paling lama (FIFO) yang siap disimpan ke lokasi
    oldest_staging_receipt_id = None
    for grp in staging_by_receipt:
        if not grp.get("is_complete") and grp.get("receipt"):
            oldest_staging_receipt_id = grp["receipt"].id
            break

    # Data lokasi aktif
    all_locations = list(Location.objects.filter(is_active=True).prefetch_related("pallets").order_by("zone", "code"))
    available_locations = [loc for loc in all_locations if not loc.is_full]
    full_locations_count = sum(1 for loc in all_locations if loc.is_full)

    return render(request, "receipts/putaway.html", {
        "staging_pallets": staging_pallets,
        "staging_by_receipt": staging_by_receipt,
        "oldest_unassigned_receipt": oldest_unassigned_receipt,
        "oldest_staging_receipt_id": oldest_staging_receipt_id,
        "stored_pallets": stored_pallets,
        "stored_locations": stored_locations,
        "non_pallet_boxes": non_pallet_boxes,
        "all_locations": all_locations,
        "available_locations": available_locations,
        "total_staging": staging_pallets_count,
        "staging_pallets_count": staging_pallets_count,
        "staging_non_pallet_count": staging_non_pallet_count,
        "total_stored": stored_pallets_count,
        "total_stored_pallets": stored_pallets_count,
        "stored_pallets_count": stored_pallets_count,
        "stored_non_pallet_count": stored_non_pallet_count,
        "total_available_racks": len(available_locations),
        "total_full_racks": full_locations_count,
        "prefill_pallet": prefill_pallet,
        "prefill_box": prefill_box,
    })


@roles(*STAFF, feature="inbound.putaway")
def putaway_scan(request, pk):
    """Halaman Mode Continuous Scan untuk perangkat PDA / scanner."""
    receipt = get_object_or_404(Receipt.objects.select_related("material"), pk=pk)
    return redirect(f"{reverse('putaway.index')}?receipt_id={receipt.pk}")


@roles(*STAFF)
@require_POST
def putaway_store(request):
    """Proses simpan / relokasi palet atau muatan ke rak gudang.
    Mendukung scan Palet -> Scan Rak, serta scan Muatan Box non-palet -> Scan Rak.
    """
    stock.assert_not_frozen()
    data = payload(request)
    pallet_code = (data.get("pallet_code") or data.get("pallet_barcode") or "").strip().upper()
    box_barcode = (data.get("box_barcode") or data.get("barcode") or "").strip()
    loc_code = (data.get("location_code") or data.get("location") or "").strip().upper()

    def fail(msg, **extra):
        if wants_json(request):
            return JsonResponse({"ok": False, "message": msg, **extra}, status=422)
        flash_error(request, msg)
        return back(request, "putaway.index")

    # Deteksi jika yang discan di box_barcode adalah barcode palet
    if box_barcode and (Pallet.is_pallet_barcode(box_barcode) or Pallet.objects.filter(barcode=box_barcode.upper()).exists()):
        pallet_code = box_barcode.upper()
        box_barcode = ""

    # Deteksi jika di kolom pallet discan barcode box (misal barang non-palet seperti Isolasi / Kabelties)
    if pallet_code:
        is_pallet = Pallet.is_pallet_barcode(pallet_code) or Pallet.objects.filter(barcode=pallet_code).exists() or Pallet.objects.filter(barcode=f"PLT-{pallet_code}").exists()
        if not is_pallet:
            box_match = StockBox.objects.filter(barcode=pallet_code).first()
            if box_match:
                box_barcode = box_match.barcode
                pallet_code = ""

    # Jika ada loc_code, proses simpan ke lokasi
    if loc_code:
        location = Location.objects.filter(code=loc_code).first()
        if not location:
            return fail(f"Kode lokasi '{loc_code}' tidak terdaftar di sistem Master Lokasi.")
        if not location.is_active:
            return fail(f"Lokasi '{location.code}' berstatus nonaktif dan tidak dapat digunakan.")

        with transaction.atomic():
            if pallet_code:
                pallet = Pallet.objects.select_for_update().filter(barcode=pallet_code).first()
                if not pallet and not pallet_code.startswith("PLT-"):
                    pallet = Pallet.objects.select_for_update().filter(barcode=f"PLT-{pallet_code}").first()
                if not pallet:
                    return fail(f"Barcode palet '{pallet_code}' tidak terdaftar.")
                if not pallet.is_active:
                    return fail(f"Palet {pallet.barcode} berstatus nonaktif.")

                if location.is_full and pallet.location_id != location.id:
                    return fail(f"Lokasi {location.code} sudah penuh (kapasitas maksimal {location.capacity_pallets} palet).")

                old_loc = pallet.location.code if pallet.location else "Staging (Belum di Lokasi)"
                pallet.location = location
                pallet.save(update_fields=["location", "updated_at"])

                # Muatan aktif di palet ini
                active_b = list(pallet.active_boxes().select_related("material", "receipt"))
                now_ts = utils.now()
                for b in active_b:
                    if b.status == "terbuat":
                        b.status = "tersimpan"
                        b.stored_at = now_ts
                        b.save(update_fields=["status", "stored_at"])
                        stock.move(
                            request.user, "inbound", b.material_id, b.qty, b.id,
                            b.receipt.receipt_no, f"Disimpan ke lokasi {location.code} via palet {pallet.barcode}"
                        )

                # Sinkronkan status dokumen receipt jika seluruh muatan telah berada di rak
                affected_receipts = {b.receipt for b in active_b if b.receipt}
                for rc in affected_receipts:
                    if rc.status not in ("rejected", "retur"):
                        has_unlocated = StockBox.objects.filter(
                            receipt=rc, status__in=PHYSICAL
                        ).filter(Q(pallet__location__isnull=True, pallet__isnull=False) | Q(pallet__isnull=True, location__isnull=True)).exists()
                        if not has_unlocated:
                            has_sample_done = (
                                rc.sample_returns.filter(status__in=["disetujui", "menunggu"]).exists()
                                or rc.sample_handovers.filter(status="diterima").exists()
                                or rc.qc_inspections.filter(result="lolos").exists()
                            )
                            if has_sample_done and rc.status != "tersimpan":
                                rc.status = "tersimpan"
                                rc.save(update_fields=["status", "updated_at"])

                mat_names = ", ".join(sorted(set(b.material.name for b in active_b))) if active_b else "Palet Kosong"
                stock.log(request.user, "Putaway", f"Palet {pallet.barcode} ({mat_names}) disimpan ke Lokasi {location.code} (dari {old_loc})")

                msg = f"Palet {pallet.barcode} ({mat_names}) berhasil disimpan di Lokasi {location.code} ({location.zone})."
                if wants_json(request):
                    first_box = active_b[0] if active_b else None
                    rcpt_obj = first_box.receipt if first_box else None
                    z_style = location.zone_style() if callable(getattr(location, "zone_style", None)) else getattr(location, "zone_style", {})
                    p_style = pallet.color_style() if callable(getattr(pallet, "color_style", None)) else getattr(pallet, "color_style", {})
                    tot_q = sum(b.qty for b in active_b)
                    uom_str = first_box.material.uom if (first_box and first_box.material) else ""
                    is_carton_item = bool(first_box and first_box.material and "karton" in (first_box.material.name or "").lower())
                    if is_carton_item or (first_box and first_box.material and first_box.material.uses_pallet):
                        qty_label_resp = f"{tot_q:,} {uom_str}".replace(",", ".")
                    else:
                        qty_label_resp = f"{len(active_b)} Box"
                    return JsonResponse({
                        "ok": True,
                        "message": msg,
                        "pallet": pallet.barcode,
                        "location": location.code,
                        "zone": location.zone,
                        "zone_badge": z_style.get("badge", "bg-slate-100 text-slate-800 border-slate-300"),
                        "pallet_badge": p_style.get("badge", "bg-purple-100 text-purple-900 border-purple-300"),
                        "pallet_dot": p_style.get("dot", "bg-purple-500"),
                        "old_location": old_loc,
                        "material_names": mat_names,
                        "boxes_count": len(active_b),
                        "total_qty": tot_q,
                        "uom": uom_str,
                        "is_carton": is_carton_item,
                        "qty_label": qty_label_resp,
                        "receipt_id": rcpt_obj.id if rcpt_obj else None,
                        "receipt_no": (rcpt_obj.delivery_note_no or rcpt_obj.receipt_no) if rcpt_obj else "-",
                        "batch_no": (first_box.batch_no or "-") if first_box else "-",
                        "timestamp": utils.now().strftime("%H:%M:%S"),
                    })
                flash_ok(request, msg)
                return redirect("putaway.index")

            elif box_barcode:
                box = StockBox.objects.select_for_update().select_related("material", "receipt", "pallet").filter(barcode=box_barcode).first()
                if not box:
                    return fail(f"Barcode muatan '{box_barcode}' tidak ditemukan.")

                if box.pallet:
                    if location.is_full and box.pallet.location_id != location.id:
                        return fail(f"Lokasi {location.code} sudah penuh (kapasitas maksimal {location.capacity_pallets} palet).")
                    old_loc = box.pallet.location.code if box.pallet.location else "Staging (Belum di Lokasi)"
                    box.pallet.location = location
                    box.pallet.save(update_fields=["location", "updated_at"])
                    stock.log(request.user, "Putaway", f"Muatan {box.barcode} di palet {box.pallet.barcode} disimpan ke Lokasi {location.code}")
                    msg = f"Muatan {box.barcode} (Palet {box.pallet.barcode}) berhasil disimpan di Lokasi {location.code} ({location.zone})."
                else:
                    if box.material and box.material.uses_pallet:
                        return fail(f"Muatan {box.barcode} ({box.material.name}) wajib diikat ke palet terlebih dahulu sebelum disimpan ke lokasi.")
                    old_loc = box.location.code if box.location else "Staging"
                    box.location = location
                    if box.status == "terbuat":
                        box.status = "tersimpan"
                        box.stored_at = utils.now()
                        stock.move(request.user, "inbound", box.material_id, box.qty, box.id, box.receipt.receipt_no, f"Disimpan ke lokasi {location.code}")
                    box.save(update_fields=["location", "status", "stored_at", "updated_at"])
                    stock.log(request.user, "Putaway", f"Muatan non-palet {box.barcode} ({box.material.name}) disimpan ke Lokasi {location.code}")
                    msg = f"Muatan {box.barcode} ({box.material.name}) berhasil disimpan di Lokasi {location.code} ({location.zone})."

                if box.receipt and box.receipt.status not in ("rejected", "retur"):
                    rc = box.receipt
                    has_unlocated = StockBox.objects.filter(
                        receipt=rc, status__in=PHYSICAL
                    ).filter(Q(pallet__location__isnull=True, pallet__isnull=False) | Q(pallet__isnull=True, location__isnull=True)).exists()
                    if not has_unlocated:
                        has_sample_done = (
                            rc.sample_returns.filter(status__in=["disetujui", "menunggu"]).exists()
                            or rc.sample_handovers.filter(status="diterima").exists()
                            or rc.qc_inspections.filter(result="lolos").exists()
                        )
                        if has_sample_done and rc.status != "tersimpan":
                            rc.status = "tersimpan"
                            rc.save(update_fields=["status", "updated_at"])

                if wants_json(request):
                    rcpt_obj = box.receipt
                    z_style = location.zone_style() if callable(getattr(location, "zone_style", None)) else getattr(location, "zone_style", {})
                    p_style = box.pallet.color_style() if (box.pallet and callable(getattr(box.pallet, "color_style", None))) else {}
                    is_carton_item = bool(box.material and "karton" in (box.material.name or "").lower())
                    uom_str = box.material.uom if box.material else ""
                    if is_carton_item or (box.material and box.material.uses_pallet):
                        qty_label_resp = f"{box.qty:,} {uom_str}".replace(",", ".")
                    else:
                        qty_label_resp = f"{box.qty} {uom_str}" if uom_str else "1 Box"
                    return JsonResponse({
                        "ok": True,
                        "message": msg,
                        "box_barcode": box.barcode,
                        "pallet": box.pallet.barcode if box.pallet else "",
                        "location": location.code,
                        "zone": location.zone,
                        "zone_badge": z_style.get("badge", "bg-slate-100 text-slate-800 border-slate-300"),
                        "pallet_badge": p_style.get("badge", "bg-purple-100 text-purple-900 border-purple-300"),
                        "pallet_dot": p_style.get("dot", "bg-purple-500"),
                        "material_names": box.material.name,
                        "boxes_count": 1,
                        "total_qty": box.qty,
                        "uom": uom_str,
                        "is_carton": is_carton_item,
                        "qty_label": qty_label_resp,
                        "receipt_id": rcpt_obj.id if rcpt_obj else None,
                        "receipt_no": (rcpt_obj.delivery_note_no or rcpt_obj.receipt_no) if rcpt_obj else "-",
                        "batch_no": box.batch_no or "-",
                        "timestamp": utils.now().strftime("%H:%M:%S"),
                    })
                flash_ok(request, msg)
                return redirect("putaway.index")

            else:
                return fail("Barcode palet atau barcode muatan wajib diisi.")

    # Jika tidak ada loc_code
    return fail("Barcode lokasi tujuan wajib diisi atau discan.")


@roles(*STAFF)
def api_schedule_detail(request, pk):
    """API endpoint JSON untuk auto-fill form penerimaan saat jadwal dipilih."""
    sc = get_object_or_404(InboundSchedule.objects.select_related("supplier", "material"), pk=pk)
    return JsonResponse({
        "id": sc.id,
        "supplier_id": sc.supplier_id,
        "supplier_name": sc.supplier.name,
        "material_id": sc.material_id,
        "material_code": sc.material.code,
        "material_name": sc.material.name,
        "uses_batch": sc.material.uses_batch,
        "uses_pallet": sc.material.uses_pallet,
        "po_number": sc.po_number,
        "planned_qty": sc.planned_qty,
        "po_header_id": sc.po_header_id,
        "line_number": sc.line_number,
        "po_date": sc.po_date.isoformat() if sc.po_date else "",
    })


@roles(*STAFF)
def api_erp_outstanding_po(request):
    """API proxy internal: ambil Outstanding PO dari ConnectServices + pencocokan Master Supplier & Material."""
    from . import connect_services

    force_refresh = request.GET.get("refresh") == "1"
    try:
        result = connect_services.get_outstanding_pos(force_refresh=force_refresh)
        return JsonResponse({"ok": True, **result})
    except connect_services.ConnectServicesError as exc:
        return JsonResponse({"ok": False, "error": exc.message, "status_code": exc.status_code}, status=exc.status_code)
