import datetime

from django.conf import settings
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import export, stock, utils
from core.decorators import roles
from core.exceptions import Abort, Invalid
from core.utils import flash_ok
from inbound.models import StockBox
from master.models import Material, Pallet, OLD_DEMO_MATERIAL_CODES, OLD_DEMO_MATERIAL_NAMES

from .models import StockMovement, StockOpname, StockOpnameItem

STAFF = ("gudang", "kepala", "spv")


# ================================================================ Stock opname
@roles(*STAFF, feature="inventory.opname")
def opname_index(request):
    if request.method == "POST":
        return _opname_start(request)
    page = Paginator(StockOpname.objects.select_related("started_by").annotate(items_count=Count("items")).order_by("-created_at", "-id"), 10).get_page(request.GET.get("page"))
    return render(request, "inventory/opname_index.html", {
        "page_obj": page, "opnames": page.object_list,
        "active": StockOpname.objects.filter(status__in=["freeze", "menunggu_approval"]).first(),
    })


def _opname_start(request):
    """Mulai opname: stok dibekukan dan snapshot jumlah sistem disimpan."""
    if StockOpname.objects.filter(status__in=["freeze", "menunggu_approval"]).exists():
        raise Abort(422, "Masih ada stok opname yang berjalan.")
    with transaction.atomic():
        opname = StockOpname.objects.create(
            code=stock.number("SO", StockOpname), status="freeze", frozen_at=utils.now(),
            started_by=request.user, notes=(request.POST.get("notes") or "").strip() or None,
        )
        StockOpnameItem.objects.bulk_create([
            StockOpnameItem(opname=opname, stock_box=sp, system_qty=sp.qty)
            for sp in StockBox.objects.filter(status__in=stock.PHYSICAL).order_by("id")
        ])
    stock.log(request.user, "Stock Opname", f"{opname.code} dimulai — stok dibekukan")
    flash_ok(request, "Stok dibekukan. Mulai hitung fisik (jumlah sistem disembunyikan).")
    return redirect("opname.show", pk=opname.pk)


@roles(*STAFF, feature="inventory.opname")
def opname_show(request, pk):
    opname = get_object_or_404(StockOpname, pk=pk)
    items = list(opname.items.select_related("stock_box__material"))
    # Hitung buta: jumlah sistem hanya ditampilkan setelah rekonsiliasi
    reveal = opname.status in ("menunggu_approval", "selesai")
    return render(request, "inventory/opname_show.html", {
        "opname": opname, "items": items, "reveal": reveal, "show_variance": reveal or opname.status == "freeze",
    })


@roles(*STAFF, feature="inventory.opname")
def opname_export(request, pk):
    """Unduh hasil opname. Hitung buta tetap berlaku: kolom Sistem & Selisih baru ada setelah rekonsiliasi."""
    opname = get_object_or_404(StockOpname, pk=pk)
    fmt = export.requested(request) or "xlsx"
    reveal = opname.status in ("menunggu_approval", "selesai")
    headers = ["Muatan", "Kode barang", "Barang", "Batch"] + (["Sistem"] if reveal else []) + ["Fisik"] + (["Selisih", "Alasan"] if reveal else [])
    rows = []
    for it in opname.items.select_related("stock_box__material"):
        sp = it.stock_box
        row = [sp.barcode, sp.material.code, sp.material.name, sp.batch_no]
        if reveal:
            row.append(it.system_qty)
        row.append(it.counted_qty if it.counted_qty is not None else "")
        if reveal:
            row += [it.variance if it.variance is not None else "", it.reason or ""]
        rows.append(row)
    return export.response(request, f"opname-{opname.code}", f"Opname {opname.code}", headers, rows, fmt)


@roles("gudang", "kepala", "spv", feature="inventory.stock")
def stock_index(request):
    """Tampilan terpadu: Posisi stok item lengkap dan Riwayat Mutasi In/Out."""
    tab = (request.GET.get("tab") or "").strip().lower()
    if tab not in ("stok", "riwayat", "sheets"):
        if request.GET.get("type") or request.GET.get("from") or request.GET.get("to") or request.GET.get("page"):
            tab = "riwayat"
        else:
            tab = "stok"
    active_tab = tab

    q = (request.GET.get("q") or "").strip().lower()
    selected_mid = request.GET.get("material_id", "").strip()

    all_rows = stock.per_material()
    rows = all_rows
    if selected_mid.isdigit() and active_tab == "stok":
        rows = [r for r in rows if str(r.material.id) == selected_mid]
    elif q and active_tab == "stok":
        rows = [
            r for r in rows
            if q in r.material.name.lower()
            or q in (r.material.code or "").lower()
            or (r.material.category and q in r.material.category.name.lower())
        ]

    total_physical = sum(r.physical for r in all_rows)
    total_available = sum(r.available for r in all_rows)
    total_allocated = sum(r.allocated for r in all_rows)
    total_pending = sum(r.pending for r in all_rows)
    count_low = sum(1 for r in all_rows if r.available < r.material.min_stock)

    all_materials = Material.objects.order_by("name")
    if all_materials.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
        all_materials = all_materials.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)

    # Data Riwayat In/Out (Mutasi)
    history_g = request.GET
    history_qs = _history_qs(history_g)
    history_page_num = history_g.get("page") or 1
    history_page = Paginator(history_qs.order_by("-created_at", "-id"), 10).get_page(history_page_num)

    # Saldo berjalan jika satu item dipilih pada riwayat
    history_mid = int(history_g["material_id"]) if history_g.get("material_id", "").isdigit() else None
    saldo = None
    selected_material_obj = None
    if history_mid:
        selected_material_obj = Material.objects.filter(id=history_mid).first()
        running, saldo = 0, {}
        for mid, qty in StockMovement.objects.filter(material_id=history_mid).order_by("created_at", "id").values_list("id", "qty"):
            running += qty
            saldo[mid] = running

    return render(request, "inventory/stock_index.html", {
        "active_tab": active_tab,
        # Tab Stok
        "rows": rows,
        "all_rows": all_rows,
        "all_materials": all_materials,
        "selected_mid": selected_mid,
        "q": q,
        "total_physical": total_physical,
        "total_available": total_available,
        "total_allocated": total_allocated,
        "total_pending": total_pending,
        "count_low": count_low,
        # Tab Riwayat
        "history_page_obj": history_page,
        "movements": history_page.object_list,
        "history_total": history_page.paginator.count,
        "types": [("inbound", "Masuk"), ("outbound", "Keluar"), ("adjustment", "Penyesuaian")],
        "type_labels": TYPE_LABELS,
        "type_classes": {
            "inbound": "bg-[#A4C639]/25 text-[#33401A] border border-[#A4C639]/55",
            "outbound": "bg-[#FDE3CF] text-[#EC6426] border border-[#EC6426]/40",
            "adjustment": "bg-[#F8A91F]/22 text-[#632713] border border-[#F8A91F]/55",
        },
        "f": {
            "type": history_g.get("type", ""),
            "material_id": history_g.get("material_id", ""),
            "from": history_g.get("from", ""),
            "to": history_g.get("to", ""),
        },
        "saldo": saldo,
        "selected_material_obj": selected_material_obj,
        "gsheets_embed_url": getattr(settings, "GSHEETS_EMBED_URL", ""),
    })


@roles("gudang", "kepala", "spv", feature="inventory.stock")
def stock_export(request):
    """Posisi stok per barang: fisik, dialokasikan, kedaluwarsa, karantina, menunggu QC, tersedia."""
    fmt = export.requested(request) or "xlsx"
    headers = ["Kode", "Barang", "Kategori", "Satuan", "Fisik", "Dialokasikan", "Kedaluwarsa", "Reject/Retur", "Menunggu QC", "Tersedia", "Stok minimum", "Stok maksimum", "Status"]
    rows = []
    for r in stock.per_material():
        m = r.material
        if r.available < m.min_stock:
            status_str = "Di bawah minimum"
        elif m.max_stock > 0 and r.available > m.max_stock:
            status_str = "Melebihi maksimum"
        else:
            status_str = "Cukup"
        rows.append([
            m.code, m.name, m.category.name if m.category_id else "", m.uom, r.physical, r.allocated, r.expired, r.quarantine, r.pending,
            r.available, m.min_stock, m.max_stock, status_str,
        ])
    return export.response(request, "stok-per-barang", "Stok per Barang", headers, rows, fmt)


@roles(*STAFF, feature="inventory.opname")
@require_POST
def opname_count(request, pk):
    opname = get_object_or_404(StockOpname, pk=pk)
    if opname.status != "freeze":
        raise Abort(422, "Opname tidak dalam tahap penghitungan.")
    ids = set(opname.items.values_list("id", flat=True))
    for key, value in request.POST.items():
        if not key.startswith("counts[") or not key.endswith("]"):
            continue
        item_id = key[7:-1]
        value = value.strip()
        if not item_id.isdigit() or int(item_id) not in ids or value == "":
            continue
        if not value.isdigit():
            raise Invalid("Hasil hitung harus berupa angka 0 atau lebih.")
        opname.items.filter(pk=int(item_id)).update(counted_qty=int(value))
    stock.log(request.user, "Stock Opname", f"{opname.code}: Penginputan hasil hitung fisik opname")
    flash_ok(request, "Hasil hitung disimpan.")
    return redirect("opname.show", pk=opname.pk)


@roles(*STAFF, feature="inventory.opname")
@require_POST
def opname_reconcile(request, pk):
    """Rekonsiliasi: bandingkan fisik vs sistem, selisih wajib beralasan, lalu ajukan approval."""
    opname = get_object_or_404(StockOpname, pk=pk)
    if opname.status != "freeze":
        raise Abort(422, "Opname tidak dalam tahap penghitungan.")
    if opname.items.filter(counted_qty__isnull=True).exists():
        raise Invalid("Masih ada muatan yang belum dihitung.")

    with transaction.atomic():
        for item in opname.items.all():
            item.variance = item.counted_qty - item.system_qty
            reason = (request.POST.get(f"reasons[{item.id}]") or "").strip()
            if reason:
                item.reason = reason[:255]
            item.save()

    with_variance = list(opname.items.exclude(variance=0))
    if any(not (i.reason or "").strip() for i in with_variance):
        raise Invalid("Isi alasan untuk setiap muatan yang selisih (hasil hitung ulang / telusur riwayat).")

    if not with_variance:
        opname.status = "selesai"
        opname.closed_at = utils.now()
        opname.save()
        stock.log(request.user, "Stock Opname", f"{opname.code} selesai tanpa selisih")
        flash_ok(request, "Tidak ada selisih. Opname selesai dan stok dibuka kembali.")
        return redirect("opname.show", pk=opname.pk)

    opname.status = "menunggu_approval"
    opname.save()
    stock.log(request.user, "Stock Opname", f"{opname.code}: {len(with_variance)} selisih, menunggu approval Supervisor")
    flash_ok(request, "Rekonsiliasi selesai. Menunggu approval Supervisor.")
    return redirect("opname.show", pk=opname.pk)


@roles("kepala")
@require_POST
def opname_approve(request, pk):
    """Approval penyesuaian stok (adjustment) oleh Supervisor."""
    opname = get_object_or_404(StockOpname, pk=pk)
    if opname.status != "menunggu_approval":
        raise Abort(422, "Opname tidak menunggu approval.")
    decision = request.POST.get("decision")
    if decision not in ("setuju", "tolak"):
        raise Invalid("Keputusan tidak valid.")

    if decision == "tolak":
        opname.status = "freeze"
        opname.save()
        stock.log(request.user, "Stock Opname", f"{opname.code} ditolak, hitung ulang")
        flash_ok(request, "Ditolak. Petugas diminta menghitung ulang.")
        return redirect("opname.show", pk=opname.pk)

    with transaction.atomic():
        for item in opname.items.select_related("stock_box").exclude(variance=0):
            sp = item.stock_box
            sp.qty = item.counted_qty
            sp.save()
            stock.move(request.user, "adjustment", sp.material_id, item.variance, sp.id, opname.code, item.reason)
            stock.release_if_empty(sp)
        opname.status = "selesai"
        opname.approved_by = request.user
        opname.closed_at = utils.now()
        opname.save()

    stock.log(request.user, "Stock Opname", f"{opname.code} disetujui — stok disesuaikan dan dibuka kembali")
    flash_ok(request, "Penyesuaian stok disetujui dan diterapkan. Stok dibuka kembali.")
    return redirect("opname.show", pk=opname.pk)


@roles(*STAFF, feature="inventory.opname")
@require_POST
def opname_cancel(request, pk):
    opname = get_object_or_404(StockOpname, pk=pk)
    if opname.status != "freeze":
        raise Abort(422, "Opname tidak dalam tahap penghitungan.")
    opname.status = "dibatalkan"
    opname.closed_at = utils.now()
    opname.save()
    stock.log(request.user, "Stock Opname", f"{opname.code} dibatalkan")
    flash_ok(request, "Opname dibatalkan dan stok dibuka.")
    return redirect("opname.index")


# ================================================================ Riwayat in/out
TYPE_LABELS = {"inbound": "Masuk", "outbound": "Keluar", "adjustment": "Penyesuaian"}


def _history_qs(g):
    """Filter riwayat mutasi (dipakai tampilan layar dan ekspor agar hasilnya identik)."""
    qs = StockMovement.objects.select_related("material", "user", "stock_box")
    if g.get("type"):
        qs = qs.filter(type=g["type"])
    if g.get("material_id", "").isdigit():
        qs = qs.filter(material_id=int(g["material_id"]))
    for param, lookup in (("from", "created_at__date__gte"), ("to", "created_at__date__lte")):
        try:
            qs = qs.filter(**{lookup: datetime.date.fromisoformat(g[param])})
        except (KeyError, ValueError):
            pass
    return qs


def _history_export(request, fmt):
    """Riwayat mutasi sesuai filter. Bila satu barang dipilih, ditambah kolom saldo berjalan (kartu stok)."""
    g = request.GET
    rows_qs = list(_history_qs(g).order_by("-created_at", "-id"))
    headers = ["Waktu", "Jenis", "Kode barang", "Item", "Muatan", "Qty", "Referensi", "Catatan", "Oleh"]
    saldo = None
    material_id = int(g["material_id"]) if g.get("material_id", "").isdigit() else None
    if material_id:
        running, saldo = 0, {}
        for mid, qty in StockMovement.objects.filter(material_id=material_id).order_by("created_at", "id").values_list("id", "qty"):
            running += qty
            saldo[mid] = running
        headers.append("Saldo")
    rows = []
    for m in rows_qs:
        row = [m.created_at, TYPE_LABELS.get(m.type, m.type), m.material.code, m.material.name, m.stock_box.barcode if m.stock_box_id else "",
               m.qty, m.reference or "", m.notes or "", m.user.name if m.user_id else ""]
        if saldo is not None:
            row.append(saldo.get(m.id, ""))
        rows.append(row)
    title = "Kartu Stok" if material_id else "Riwayat Mutasi"
    return export.response(request, "kartu-stok" if material_id else "riwayat-mutasi", title, headers, rows, fmt)


@roles("gudang", "kepala", "spv", feature="inventory.history")
def history_index(request):
    fmt = export.requested(request)
    if fmt:
        return _history_export(request, fmt)
    params = request.GET.copy()
    params["tab"] = "riwayat"
    return redirect(f"{reverse('inventory.stock')}?{params.urlencode()}")


# ================================================================ Cek muatan (hasil scan)
@roles("gudang", "kepala", "spv", feature="inventory.pallet")
def pallet_check(request):
    """Cek Palet. Terima barcode palet ATAU barcode muatan.

    Barcode palet  -> muatan di atasnya, total isi, alokasi aktif, riwayat mutasi.
    Barcode muatan  -> detail muatan (status, qty, QC, alokasi, serah terima, mutasi) + palet tempatnya berada.
    """
    from outbound.models import Allocation, HandoverLine

    code = (request.GET.get("code") or "").strip()
    ctx = {"code": code, "searched": bool(code)}
    if not code:
        return render(request, "inventory/pallet_check.html", ctx)

    pallet = Pallet.objects.filter(barcode=code).first()
    box = None
    if not pallet:
        box = StockBox.objects.select_related("material", "receipt", "pallet").filter(barcode=code).first()
        pallet = box.pallet if box else None
    ctx.update(pallet=pallet, box=box)

    if box:
        allocated = stock.allocated_qty(box.id)
        ctx.update(
            box_allocated=allocated, box_free=max(0, box.qty - allocated),
            box_expired=False, qc=box.receipt.qc,
            box_allocations=Allocation.objects.select_related("item__request").filter(stock_box=box, status__in=["dialokasikan", "terverifikasi"]),
            handovers=HandoverLine.objects.select_related("handover__request").filter(box=box).order_by("-id")[:10],
            box_history=StockMovement.objects.select_related("material", "user").filter(stock_box=box).order_by("-created_at", "-id")[:15],
        )

    if pallet:
        boxes = list(pallet.active_boxes().select_related("material", "receipt").order_by("received_date", "id"))
        for b in boxes:
            b.allocated = stock.allocated_qty(b.id)
            b.free = max(0, b.qty - b.allocated)
            b.expired = False
        ctx.update(
            boxes=boxes, total_qty=sum(b.qty for b in boxes),
            materials=sorted({b.material.name for b in boxes}),
            allocations=Allocation.objects.select_related("item__request", "stock_box").filter(
                stock_box__pallet=pallet, status__in=["dialokasikan", "terverifikasi"]),
            history=StockMovement.objects.select_related("material", "user", "stock_box").filter(stock_box__pallet=pallet).order_by("-created_at", "-id")[:20],
        )
    return render(request, "inventory/pallet_check.html", ctx)


@roles(*STAFF, feature="inventory.stock")
def stock_sheets_data(request):
    """Data JSON terfilter & terpaginasi untuk tab Rekap Spreadsheet (Mode Lihat)."""
    from core import gsheets

    sheet_cfg = {
        "masuk": {
            "name": gsheets.SHEET_BARANG_MASUK,
            "date_col": 0,
            "date_cols": [0],
            "qty_cols": [7],
            "filter_col": 9,
            "filter_label": "Status",
            "sum_cols": [(7, "Total Qty Masuk")],
        },
        "keluar": {
            "name": gsheets.SHEET_BARANG_KELUAR,
            "date_col": 0,
            "date_cols": [0],
            "qty_cols": [7],
            "filter_col": 3,
            "filter_label": "Departemen",
            "sum_cols": [(7, "Total Qty Keluar")],
        },
        "outstanding": {
            "name": gsheets.SHEET_OUTSTANDING,
            "date_col": 2,
            "date_cols": [2, 9],
            "qty_cols": [6, 7, 8],
            "filter_col": 10,
            "filter_label": "Status",
            "sum_cols": [(6, "Order"), (7, "Diterima"), (8, "Sisa")],
        },
    }

    sheet_key = (request.GET.get("sheet") or "masuk").strip().lower()
    if sheet_key not in sheet_cfg:
        sheet_key = "masuk"
    cfg = sheet_cfg[sheet_key]

    all_rows = gsheets.build_sheet_rows(cfg["name"])
    headers = all_rows[0] if all_rows else []
    data_rows = all_rows[1:] if len(all_rows) > 1 else []

    f_col = cfg["filter_col"]
    raw_opts = sorted({str(r[f_col]).strip() for r in data_rows if len(r) > f_col and str(r[f_col]).strip()})
    filter_options = [{"value": v, "label": v} for v in raw_opts]
    if sheet_key == "masuk":
        filter_options = [
            {"value": "__tukar_guling__", "label": "Tukar Guling"},
            {"value": "__retur__", "label": "Retur / Ditolak"},
        ] + filter_options

    q = (request.GET.get("q") or "").strip().lower()
    status_val = (request.GET.get("status") or "").strip()
    date_from = (request.GET.get("from") or "").strip()
    date_to = (request.GET.get("to") or "").strip()

    filtered = []
    d_col = cfg["date_col"]
    for row in data_rows:
        if q and q not in " ".join(str(c or "") for c in row).lower():
            continue
        if status_val:
            if status_val == "__tukar_guling__":
                po_txt = str(row[1] if len(row) > 1 else "").upper()
                st_txt = str(row[9] if len(row) > 9 else "").upper()
                if "TUKAR GULING" not in po_txt and "TUKAR GULING" not in st_txt:
                    continue
            elif status_val == "__retur__":
                st_txt = str(row[9] if len(row) > 9 else "").upper()
                if "RETUR" not in st_txt and "DITOLAK" not in st_txt:
                    continue
            elif len(row) <= f_col or str(row[f_col]).strip() != status_val:
                continue
        if date_from or date_to:
            d_str = str(row[d_col] if len(row) > d_col else "")[:10]
            if len(d_str) == 10 and d_str[4] == "-":
                if date_from and d_str < date_from:
                    continue
                if date_to and d_str > date_to:
                    continue
            else:
                continue
        filtered.append(row)

    summary = [
        {"label": label, "value": sum(int(r[col] or 0) for r in filtered if len(r) > col)}
        for col, label in cfg["sum_cols"]
    ]

    page_obj = Paginator(filtered, 50).get_page(request.GET.get("page") or 1)
    page_rows = list(page_obj.object_list)

    row_styles = []
    for r in page_rows:
        style = ""
        if sheet_key == "masuk":
            po_u = str(r[1] if len(r) > 1 else "").upper()
            st_u = str(r[9] if len(r) > 9 else "").upper()
            if "TUKAR GULING" in po_u or "TUKAR GULING" in st_u:
                style = "tukar_guling"
            elif "RETUR" in st_u or "DITOLAK" in st_u:
                style = "retur"
        elif sheet_key == "outstanding":
            rem = int(r[8] or 0) if len(r) > 8 else 0
            style = "done" if rem <= 0 else "open"
        row_styles.append(style)

    return JsonResponse({
        "ok": True,
        "sheet": sheet_key,
        "headers": headers,
        "rows": page_rows,
        "row_styles": row_styles,
        "page": page_obj.number,
        "num_pages": page_obj.paginator.num_pages,
        "total_rows": len(filtered),
        "start_index": page_obj.start_index() if filtered else 0,
        "end_index": page_obj.end_index() if filtered else 0,
        "summary": summary,
        "filter_label": cfg["filter_label"],
        "filter_options": filter_options,
        "date_cols": cfg["date_cols"],
        "qty_cols": cfg["qty_cols"],
    })
