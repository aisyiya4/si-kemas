from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.db.models.deletion import ProtectedError, RestrictedError
from django.forms import modelform_factory
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import realtime, stock
from core.decorators import roles
from core.exceptions import Abort
from core.stock import PHYSICAL
from core.utils import flash_error, flash_form_errors, flash_ok

from .models import Category, Location, Material, Pallet, Supplier

# Master data generik: item & supplier terpisah, kategori dihapus.
# fields: (nama, label, jenis input, wajib?)
CONFIG = {
    "material": {
        "title": "Item", "model": Material,
        "fields": [
            ("code", "Kode", "text", True), ("name", "Item", "text", True),
            ("uom", "Satuan (UoM)", "text", True),
            ("packaging_type", "Jenis Kemasan", "text", False),
            ("default_box_capacity", "Isi Standar per Barcode", "number", False),
            ("min_stock", "Stok minimum", "number", True),
            ("max_stock", "Stok maksimum", "number", False),
            ("track_batch", "Pakai nomor batch", "checkbox", False),
            ("use_pallet", "Disimpan di atas palet", "checkbox", False),
        ],
    },
    "supplier": {
        "title": "Supplier", "model": Supplier,
        "fields": [
            ("name", "Nama supplier", "text", True),
            ("phone", "Telepon", "text", False),
            ("address", "Alamat", "text", False),
        ],
    },
}
# Batas panjang sesuai validasi Laravel
MAXLEN = {"name": 100, "phone": 30, "address": 255, "code": 30, "uom": 10, "packaging_type": 50}


def _tabs():
    return [(k, c["title"]) for k, c in CONFIG.items()] + [("palet", "Palet"), ("lokasi", "Lokasi")]


def _cfg(type_):
    if type_ not in CONFIG:
        raise Abort(404, "Halaman tidak ditemukan.")
    return CONFIG[type_]


def _resolve_supplier(post, current=None):
    if "supplier" in post:
        sid = (post.get("supplier") or "").strip()
        if sid.isdigit():
            return Supplier.objects.filter(pk=int(sid)).first()
        if not sid and "supplier_name" not in post:
            return None
    if "supplier_name" in post:
        sname = (post.get("supplier_name") or "").strip()
        if not sname:
            return None
        sup = Supplier.objects.filter(name__iexact=sname).first()
        return sup or Supplier.objects.create(name=sname[:100])
    return current


def _form_class(cfg):
    names = [f[0] for f in cfg["fields"] if f[2] != "supplier"]
    Form = modelform_factory(cfg["model"], fields=names)
    labels = {f[0]: f[1] for f in cfg["fields"]}

    class MasterForm(Form):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            for name, field in self.fields.items():
                field.label = labels[name]
                if name in MAXLEN and hasattr(field, "max_length"):
                    field.max_length = MAXLEN[name]
                if name == "category":
                    field.empty_label = "—"
                if name in ("max_stock", "packaging_type", "default_box_capacity", "track_batch", "use_pallet"):
                    field.required = False
            if "name" in self.fields and cfg["model"] is Category:
                self.fields["name"].max_length = 60

        def clean_max_stock(self):
            val = self.cleaned_data.get("max_stock")
            return 0 if val is None else val

        def clean_packaging_type(self):
            val = (self.cleaned_data.get("packaging_type") or "").strip()
            return val or "Palet"

        def clean_default_box_capacity(self):
            val = self.cleaned_data.get("default_box_capacity")
            return 100 if not val or val < 1 else val

    return MasterForm


def _cells(cfg, form_or_obj, categories):
    """Siapkan sel input (jenis, nama, nilai) agar template tinggal merender."""
    cells = []
    for name, label, kind, required in cfg["fields"]:
        if kind == "supplier":
            if hasattr(form_or_obj, "fields"):
                value = form_or_obj.data.get("supplier_name", "") if getattr(form_or_obj, "is_bound", False) else ""
            else:
                sup = getattr(form_or_obj, "supplier", None)
                value = sup.name if sup else ""
        elif hasattr(form_or_obj, "fields"):
            value = form_or_obj[name].value()
        else:
            value = getattr(form_or_obj, f"{name}_id" if kind in ("select", "select_supplier") else name, "")
        cells.append({"name": name, "label": label, "kind": kind, "required": required, "value": "" if value is None else value})
    return cells


_SEED_SUPPLIER_NAMES = (
    "PT. Kedawung Setia",
    "PT. Multiaca Cahaya Plastindo",
    "PT. Nachindo",
    "PT. Surya Bhakti",
)


def sync_material_suppliers(clean_obsolete=False, extra_old_ids=None):
    """Supplier dan Item di Master Data berdiri terpisah; fungsi ini dipertahankan sebagai no-op untuk kompatibilitas."""
    return


@roles("kepala")
def master_root(request):
    return redirect("master.index", type="material")


@roles("kepala")
def master_index(request, type):
    if type == "palet":
        return redirect("master.pallets")
    cfg = _cfg(type)
    Form = _form_class(cfg)

    bound = None
    if request.method == "POST":  # tambah data
        bound = Form(request.POST)
        if bound.is_valid():
            obj = bound.save(commit=False)
            if type == "material":
                if Material.matches_no_batch_rule(obj.name, obj.code):
                    if "track_batch" not in request.POST:
                        obj.track_batch = False
                    if "use_pallet" not in request.POST:
                        obj.use_pallet = False
            obj.save()
            if type == "supplier":
                mat_ids = [int(x) for x in request.POST.getlist("materials") if x.isdigit()]
                obj.materials.set(Material.objects.filter(id__in=mat_ids))
            realtime.invalidate_cache()
            stock.log(request.user, "Master Data", f"{cfg['title']} ditambah")
            flash_ok(request, "Data ditambahkan.")
            return redirect("master.index", type=type)
        flash_form_errors(request, bound)

    from master.models import OLD_DEMO_MATERIAL_CODES, OLD_DEMO_MATERIAL_NAMES, OLD_DEMO_SUPPLIER_NAMES

    qs = cfg["model"].objects.all()
    if type == "material":
        if qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
            qs = qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)
        qs = qs.select_related("category").prefetch_related("suppliers")
    elif type == "supplier":
        if qs.exclude(name__in=OLD_DEMO_SUPPLIER_NAMES).exists():
            qs = qs.exclude(name__in=OLD_DEMO_SUPPLIER_NAMES)
        qs = qs.prefetch_related("materials")
    page = Paginator(qs.order_by(cfg["fields"][0][0]), 20).get_page(request.GET.get("page"))
    categories = list(Category.objects.order_by("name").values_list("id", "name"))
    if type == "supplier":
        m_qs = Material.objects.order_by("name")
        if m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
            m_qs = m_qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)
        all_materials = list(m_qs)
    else:
        all_materials = []

    new_form = bound if bound is not None else Form()
    rows = []
    for r in page.object_list:
        sup_list = []
        if type == "material":
            sup_list = [s.name for s in r.suppliers.all()]
        rows.append({
            "obj": r,
            "cells": _cells(cfg, r, categories),
            "material_ids": list(r.materials.values_list("id", flat=True)) if type == "supplier" else [],
            "materials_list": list(r.materials.all()) if type == "supplier" else [],
            "suppliers_list": sup_list,
        })
    suppliers_by_material = []
    if type == "supplier":
        all_active_suppliers = list(qs)
        all_sup_rows = []
        for s in all_active_suppliers:
            all_sup_rows.append({
                "obj": s,
                "cells": _cells(cfg, s, categories),
                "material_ids": list(s.materials.values_list("id", flat=True)),
                "materials_list": list(s.materials.all()),
            })

        for mat in all_materials:
            mat_rows = [sr for sr in all_sup_rows if mat.id in sr["material_ids"]]
            suppliers_by_material.append({
                "material": mat,
                "rows": mat_rows,
                "count": len(mat_rows),
            })

        unassigned_rows = [sr for sr in all_sup_rows if not sr["material_ids"]]
        if unassigned_rows:
            suppliers_by_material.append({
                "material": None,
                "rows": unassigned_rows,
                "count": len(unassigned_rows),
            })

    return render(request, "master/index.html", {
        "type": type, "cfg": cfg, "page_obj": page, "rows": rows,
        "new_cells": _cells(cfg, new_form, categories),
        "tabs": _tabs(),
        "categories": categories,
        "all_materials": all_materials,
        "suppliers_by_material": suppliers_by_material,
    })


@roles("kepala")
@require_POST
def master_update(request, type, pk):
    cfg = _cfg(type)
    obj = get_object_or_404(cfg["model"], pk=pk)
    form = _form_class(cfg)(request.POST, instance=obj)
    if form.is_valid():
        try:
            updated = form.save(commit=False)
            if type == "material":
                updated.track_batch = "track_batch" in request.POST
                updated.use_pallet = "use_pallet" in request.POST
            updated.save()
            if type == "supplier":
                mat_ids = [int(x) for x in request.POST.getlist("materials") if x.isdigit()]
                updated.materials.set(Material.objects.filter(id__in=mat_ids))
            realtime.invalidate_cache()
            stock.log(request.user, "Master Data", f"{cfg['title']} diperbarui: {updated}")
            flash_ok(request, "Data diperbarui.")
        except IntegrityError:
            flash_error(request, f"Gagal memperbarui {cfg['title']}. Pastikan kode atau nama tidak duplikat.")
    else:
        flash_form_errors(request, form)
    return redirect("master.index", type=type)


@roles("kepala")
@require_POST
def master_destroy(request, type, pk):
    cfg = _cfg(type)
    obj = get_object_or_404(cfg["model"], pk=pk)
    try:
        obj.delete()
        realtime.invalidate_cache()
    except (ProtectedError, RestrictedError, IntegrityError):
        flash_error(request, "Data masih dipakai transaksi dan tidak bisa dihapus (namun tetap bisa diubah).")
        return redirect("master.index", type=type)
    flash_ok(request, "Data dihapus.")
    return redirect("master.index", type=type)


# ---------------------------------------------------------------- Palet permanen
MAX_GENERATE = 200


@roles("kepala")
def pallets_index(request):
    """Daftar palet + pembuatan massal / custom berdasarkan kode warna (PK, PB, PM, PA, PH, dll)."""
    from django.db import transaction
    from django.db.models import Count, Q
    from core.stock import PHYSICAL

    if request.method == "POST":
        action = request.POST.get("action") or "generate"

        if action == "manual":
            code = (request.POST.get("barcode") or "").strip().upper()
            if not code:
                flash_error(request, "Kode palet wajib diisi.")
                return redirect("master.pallets")
            if Pallet.objects.filter(barcode=code).exists():
                flash_error(request, f"Palet dengan kode {code} sudah terdaftar.")
                return redirect("master.pallets")
            pallet = Pallet.objects.create(barcode=code)
            stock.log(request.user, "Master Data", f"Palet permanen {code} dibuat manual")
            flash_ok(request, f"Palet {code} berhasil didaftarkan. Cetak labelnya lalu tempel permanen di palet.")
            return redirect(f"{reverse('master.pallets.labels')}?ids={pallet.pk}")
        elif action == "bulk_delete":
            ids = [int(x) for x in (request.POST.get("bulk_ids") or "").split(",") if x.strip().isdigit()]
            if not ids:
                flash_error(request, "Pilih palet yang ingin dihapus.")
                return redirect("master.pallets")
            pallets_to_delete = list(Pallet.objects.filter(pk__in=ids))
            busy = [p.barcode for p in pallets_to_delete if not p.is_empty]
            if busy:
                flash_error(request, f"Palet {', '.join(busy)} masih berisi muatan aktif dan tidak dapat dihapus.")
                return redirect("master.pallets")
            count = 0
            with transaction.atomic():
                for p in pallets_to_delete:
                    p.boxes.update(pallet=None)
                    p.delete()
                    count += 1
                stock.log(request.user, "Master Data", f"{count} palet permanen dihapus massal")
            flash_ok(request, f"{count} palet berhasil dihapus permanen.")
            return redirect("master.pallets")
        else:
            raw_prefix = (request.POST.get("prefix") or "").strip().upper()
            if raw_prefix == "__CUSTOM__" or not raw_prefix:
                prefix = (request.POST.get("custom_prefix") or Pallet.PREFIX).strip().upper()
            else:
                prefix = raw_prefix
            if not prefix:
                prefix = Pallet.PREFIX
            try:
                n = int(request.POST.get("count", ""))
            except ValueError:
                n = 0
            if not 1 <= n <= MAX_GENERATE:
                flash_error(request, f"Jumlah palet harus 1 sampai {MAX_GENERATE}.")
                return redirect("master.pallets")

            with transaction.atomic():
                codes = Pallet.next_barcodes(n, prefix=prefix)
                Pallet.objects.bulk_create([Pallet(barcode=c) for c in codes])
            stock.log(request.user, "Master Data", f"{n} palet permanen dibuat ({codes[0]} s/d {codes[-1]})")
            flash_ok(request, f"{n} palet dibuat ({codes[0]} s/d {codes[-1]}). Cetak labelnya lalu tempel permanen di palet.")
            ids = ",".join(str(pk) for pk in Pallet.objects.filter(barcode__in=codes).values_list("pk", flat=True))
            return redirect(f"{reverse('master.pallets.labels')}?ids={ids}")

    all_pallets_qs = Pallet.objects.annotate(load=Count("boxes", filter=Q(boxes__status__in=PHYSICAL)))
    qs = all_pallets_qs.order_by("barcode")
    q = (request.GET.get("q") or "").strip()
    color_filter = (request.GET.get("color") or "").strip().upper()
    if q:
        qs = qs.filter(barcode__icontains=q)
    if color_filter:
        qs = qs.filter(barcode__startswith=f"{color_filter}-")

    page = Paginator(qs, 30).get_page(request.GET.get("page"))

    # Hitung jumlah palet per warna & statistik KPI palet
    all_pallet_rows = list(all_pallets_qs.values("barcode", "is_active", "load"))
    color_counts = {}
    pallets_occupied = 0
    pallets_empty = 0
    pallets_inactive = 0
    for row in all_pallet_rows:
        bc = row["barcode"]
        p = bc.split("-")[0].upper() if "-" in bc else "LAIN"
        color_counts[p] = color_counts.get(p, 0) + 1
        if not row["is_active"]:
            pallets_inactive += 1
        elif row["load"] > 0:
            pallets_occupied += 1
        else:
            pallets_empty += 1

    return render(request, "master/pallets.html", {
        "type": "palet", "tabs": _tabs(), "page_obj": page, "pallets": page.object_list,
        "q": q, "color_filter": color_filter, "color_counts": color_counts,
        "total": len(all_pallet_rows),
        "pallets_occupied": pallets_occupied,
        "pallets_empty": pallets_empty,
        "pallets_inactive": pallets_inactive,
        "max_generate": MAX_GENERATE,
        "color_choices": Pallet.COLOR_CHOICES,
    })


@roles("kepala")
@require_POST
def pallets_toggle(request, pk):
    """Nonaktifkan palet rusak / aktifkan kembali. Palet tidak pernah dihapus (riwayat muatan tetap utuh)."""
    pallet = get_object_or_404(Pallet, pk=pk)
    if pallet.is_active and not pallet.is_empty:
        flash_error(request, f"Palet {pallet.barcode} masih berisi muatan aktif dan tidak bisa dinonaktifkan.")
        return redirect("master.pallets")
    pallet.is_active = not pallet.is_active
    pallet.save(update_fields=["is_active", "updated_at"])
    stock.log(request.user, "Master Data", f"Palet {pallet.barcode} {'diaktifkan' if pallet.is_active else 'dinonaktifkan'}")
    flash_ok(request, f"Palet {pallet.barcode} {'diaktifkan' if pallet.is_active else 'dinonaktifkan'}.")
    return redirect("master.pallets")


@roles("kepala")
@require_POST
def pallets_destroy(request, pk):
    """Hapus palet secara permanen. Hanya diperbolehkan jika palet kosong (tidak ada muatan aktif)."""
    from django.db import transaction

    pallet = get_object_or_404(Pallet, pk=pk)
    if not pallet.is_empty:
        flash_error(request, f"Palet {pallet.barcode} masih berisi muatan aktif dan tidak dapat dihapus.")
        return redirect("master.pallets")

    barcode = pallet.barcode
    with transaction.atomic():
        pallet.boxes.update(pallet=None)
        pallet.delete()
        stock.log(request.user, "Master Data", f"Palet permanen {barcode} dihapus permanen")

    flash_ok(request, f"Palet {barcode} berhasil dihapus permanen.")
    return redirect("master.pallets")


@roles("kepala")
def pallets_labels(request):
    """Cetak label Code 128 palet. ?ids=1,2,3 untuk sebagian; tanpa ids = semua palet aktif."""
    ids = [int(x) for x in (request.GET.get("ids") or "").split(",") if x.strip().isdigit()]
    qs = Pallet.objects.filter(pk__in=ids) if ids else Pallet.objects.filter(is_active=True)
    items = []
    for p in qs.order_by("barcode"):
        color_text = f" · Warna: {p.color_name}" if p.color_name else ""
        items.append({
            "value": p.barcode,
            "title": f"PALET PERMANEN ({p.color_name.upper()})",
            "sub": f"Kode: {p.barcode}{color_text} · Jangan dilepas / ditimpa label lain",
        })
    return render(request, "master/labels.html", {"type": "palet", "items": items})


@roles("kepala", "spv")
def locations_index(request):
    """Daftar Master Lokasi Gudang penyimpanan bahan kemas."""
    if request.method == "POST":
        if not getattr(request.user, "is_authenticated", False) or getattr(request.user, "role", "") not in ("kepala", "spv"):
            flash_error(request, "Hanya Kepala Gudang atau SPV yang dapat menambah atau mengubah master lokasi.")
            return redirect("master.locations")

        action = request.POST.get("action", "")
        if action == "single":
            code = (request.POST.get("code") or "").strip().upper()
            name = (request.POST.get("name") or "").strip()
            zone = (request.POST.get("zone") or "Area Palet").strip()
            aisle = (request.POST.get("aisle") or "").strip().upper()
            rack = (request.POST.get("rack") or "").strip().upper()
            level = (request.POST.get("level") or "").strip().upper()
            notes = (request.POST.get("notes") or "").strip()
            try:
                capacity = max(1, int(request.POST.get("capacity_pallets", 1)))
            except (ValueError, TypeError):
                capacity = 1

            if not code:
                flash_error(request, "Kode lokasi wajib diisi.")
                return redirect("master.locations")

            if Location.objects.filter(code=code).exists():
                flash_error(request, f"Lokasi dengan kode '{code}' sudah ada.")
                return redirect("master.locations")

            loc = Location.objects.create(
                code=code,
                name=name,
                zone=zone,
                aisle=aisle,
                rack=rack,
                level=level,
                capacity_pallets=capacity,
                notes=notes,
            )
            stock.log(request.user, "Master Data", f"Lokasi {code} dibuat")
            flash_ok(request, f"Lokasi {code} berhasil ditambahkan.")
            return redirect(f"{reverse('master.locations.labels')}?ids={loc.pk}")

        elif action == "generate":
            prefix = (request.POST.get("gen_prefix") or request.POST.get("gen_aisle") or "").strip().upper()
            zone = (request.POST.get("gen_zone") or "Area Palet").strip()
            try:
                from_num = max(1, int(request.POST.get("from_num") or request.POST.get("from_rack") or 1))
                to_num = max(from_num, int(request.POST.get("to_num") or request.POST.get("to_rack") or 1))
                capacity = max(1, int(request.POST.get("gen_capacity", 1)))
            except (ValueError, TypeError):
                flash_error(request, "Input angka rentang lokasi tidak valid.")
                return redirect("master.locations")

            if not prefix:
                flash_error(request, "Awalan / Prefix kode lokasi wajib diisi.")
                return redirect("master.locations")

            created_codes = []
            with transaction.atomic():
                for num in range(from_num, to_num + 1):
                    code = f"{prefix}-{num:02d}" if not prefix.endswith("-") else f"{prefix}{num:02d}"
                    if not Location.objects.filter(code=code).exists():
                        Location.objects.create(
                            code=code,
                            name=f"Lokasi {code}",
                            zone=zone,
                            capacity_pallets=capacity,
                        )
                        created_codes.append(code)

            if created_codes:
                stock.log(request.user, "Master Data", f"{len(created_codes)} lokasi dibuat massal ({created_codes[0]} s/d {created_codes[-1]})")
                flash_ok(request, f"{len(created_codes)} lokasi berhasil dibuat ({created_codes[0]} s/d {created_codes[-1]}). Cetak label untuk dipasang di fisik lokasi.")
                loc_ids = ",".join(str(x) for x in Location.objects.filter(code__in=created_codes).values_list("pk", flat=True))
                return redirect(f"{reverse('master.locations.labels')}?ids={loc_ids}")
            else:
                flash_error(request, "Semua kode lokasi dalam rentang tersebut sudah ada sebelumnya.")
                return redirect("master.locations")

        elif action == "bulk_delete":
            ids = [int(x) for x in (request.POST.get("bulk_ids") or "").split(",") if x.strip().isdigit()]
            if not ids:
                flash_error(request, "Pilih lokasi yang ingin dihapus.")
                return redirect("master.locations")
            locs_to_delete = list(Location.objects.filter(pk__in=ids).prefetch_related("pallets", "boxes"))
            busy = [l.code for l in locs_to_delete if l.occupied_count > 0 or l.boxes.filter(status__in=PHYSICAL).exists()]
            if busy:
                flash_error(request, f"Lokasi {', '.join(busy)} masih terisi palet/muatan dan tidak dapat dihapus.")
                return redirect("master.locations")

            count = 0
            with transaction.atomic():
                for l in locs_to_delete:
                    l.delete()
                    count += 1
                stock.log(request.user, "Master Data", f"{count} lokasi dihapus massal")
            flash_ok(request, f"{count} lokasi berhasil dihapus permanen.")
            return redirect("master.locations")

    qs = Location.objects.prefetch_related("pallets__boxes__material").order_by("code")
    q = (request.GET.get("q") or "").strip()
    zone_filter = (request.GET.get("zone") or "").strip()
    if q:
        qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q))
    if zone_filter:
        qs = qs.filter(zone=zone_filter)

    total_locations = Location.objects.count()
    all_locs = list(Location.objects.prefetch_related("pallets__boxes__material").all().order_by("code"))
    total_pallets_stored = sum(l.occupied_count for l in all_locs)
    staging_pallets_count = Pallet.objects.filter(is_active=True, location__isnull=True).annotate(
        active_box_count=Count("boxes", filter=Q(boxes__status__in=PHYSICAL))
    ).filter(active_box_count__gt=0).count()

    zone_counts = {}
    for l in all_locs:
        zone_counts[l.zone] = zone_counts.get(l.zone, 0) + 1

    page = Paginator(qs, 30).get_page(request.GET.get("page"))

    return render(request, "master/locations.html", {
        "type": "lokasi",
        "tabs": _tabs(),
        "page_obj": page,
        "locations": page.object_list,
        "all_locs": all_locs,
        "q": q,
        "zone_filter": zone_filter,
        "zone_choices": Location.ZONE_CHOICES,
        "total_locations": total_locations,
        "total_pallets_stored": total_pallets_stored,
        "staging_pallets_count": staging_pallets_count,
        "zone_counts": zone_counts,
    })


@roles("kepala", "spv")
@require_POST
def locations_update(request, pk):
    """Perbarui informasi master lokasi."""
    loc = get_object_or_404(Location, pk=pk)
    loc.name = (request.POST.get("name") or "").strip()
    loc.zone = (request.POST.get("zone") or loc.zone).strip()
    loc.notes = (request.POST.get("notes") or "").strip()
    try:
        loc.capacity_pallets = max(1, int(request.POST.get("capacity_pallets", loc.capacity_pallets)))
    except (ValueError, TypeError):
        pass
    loc.save()
    stock.log(request.user, "Master Data", f"Lokasi {loc.code} diperbarui")
    flash_ok(request, f"Data lokasi {loc.code} berhasil diperbarui.")
    return redirect("master.locations")


@roles("kepala", "spv")
@require_POST
def locations_toggle(request, pk):
    """Aktifkan / nonaktifkan lokasi."""
    loc = get_object_or_404(Location, pk=pk)
    if loc.is_active and loc.occupied_count > 0:
        flash_error(request, f"Lokasi {loc.code} masih terisi {loc.occupied_count} palet aktif dan tidak dapat dinonaktifkan.")
        return redirect("master.locations")
    loc.is_active = not loc.is_active
    loc.save(update_fields=["is_active", "updated_at"])
    stock.log(request.user, "Master Data", f"Lokasi {loc.code} {'diaktifkan' if loc.is_active else 'dinonaktifkan'}")
    flash_ok(request, f"Lokasi {loc.code} {'diaktifkan' if loc.is_active else 'dinonaktifkan'}.")
    return redirect("master.locations")


@roles("kepala", "spv")
@require_POST
def locations_destroy(request, pk):
    """Hapus master lokasi secara permanen bila tidak memiliki palet/muatan."""
    loc = get_object_or_404(Location, pk=pk)
    if loc.occupied_count > 0 or loc.boxes.filter(status__in=PHYSICAL).exists():
        flash_error(request, f"Lokasi {loc.code} masih berisi palet/muatan dan tidak dapat dihapus.")
        return redirect("master.locations")
    code = loc.code
    loc.delete()
    stock.log(request.user, "Master Data", f"Lokasi {code} dihapus permanen")
    flash_ok(request, f"Lokasi {code} berhasil dihapus permanen.")
    return redirect("master.locations")


@roles("kepala", "spv")
def locations_labels(request):
    """Cetak label QR / Barcode Kode Lokasi untuk ditempel di fisik lokasi gudang."""
    ids = [int(x) for x in (request.GET.get("ids") or "").split(",") if x.strip().isdigit()]
    qs = Location.objects.filter(pk__in=ids) if ids else Location.objects.filter(is_active=True)
    items = []
    for loc in qs.order_by("code"):
        desc = f"Zona: {loc.zone}"
        if loc.name:
            desc += f" · {loc.name}"
        items.append({
            "value": loc.code,
            "title": f"LOKASI GUDANG ({loc.zone.upper()})",
            "sub": desc,
            "extra": f"Kapasitas: {loc.capacity_pallets} Palet",
        })
    return render(request, "master/labels.html", {"type": "lokasi", "items": items})
