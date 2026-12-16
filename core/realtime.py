"""Snapshot data dashboard untuk tampilan realtime.

Satu fungsi (build_snapshot) menghasilkan semua angka dashboard; halaman memuatnya sekali saat dibuka lalu
mem-poll /dashboard/data tanpa refresh. Hasilnya di-cache beberapa detik supaya banyak pengguna yang membuka
dashboard tidak melipatgandakan beban database.
"""
import calendar
import datetime
import hashlib
import json

from django.conf import settings
from django.core.cache import cache
from django.db.models import Sum
from django.db.models.functions import TruncDate
from django.utils.formats import date_format

from inbound.models import InboundSchedule, Receipt, StockBox
from inventory.models import StockMovement
from outbound.models import Handover, ProductionRequest
from qc.models import QcInspection

from . import stock, utils
from .models import ActivityLog

OPEN_REQUEST_STATUS = ["diajukan", "diproses", "double_check", "siap_dikirim", "dikirim"]


def _pct(ok, total):
    return round(ok * 100 / total, 1) if total else None


def _delta(now, before):
    """Perubahan persen terhadap pembanding; None bila pembanding 0 (tidak bisa dibagi)."""
    return round((now - before) * 100 / before, 1) if before else None


def _key(d):
    return (d.year, d.month)


# ------------------------------------------------------------------ On Time Delivery & Performa Supplier
def otd(months):
    """On Time Delivery per bulan (persen), untuk `months` (tanggal 1, urut lama -> baru).

    pengiriman : serah terima ke produksi (TTD pengirim) <= batas waktu 'dibutuhkan' pada permintaan (atau akhir hari permintaan).
    supplier   : barang datang tepat di Hari-H jadwal kedatangan (Strict Hari-H: arrived_at.date() == expected_date).
                 Kedatangan lebih cepat (early) atau terlambat (late) sama-sama dihitung tidak tepat waktu karena
                 kapasitas gudang terbatas (menghindari risiko overload).
    Yang belum jatuh tempo tidak dihitung. Yang sudah lewat batas tetapi belum dikirim/datang dihitung TERLAMBAT.
    """
    now, today = utils.now(), utils.today()
    out = {_key(m): [0, 0] for m in months}  # bulan -> [tepat waktu, total]
    sup = {_key(m): [0, 0] for m in months}

    overdue_open = 0
    reqs = (ProductionRequest.objects.select_related("handover").exclude(status="dibatalkan"))
    for r in reqs:
        target_dt = r.needed_at or datetime.datetime.combine(r.request_date, datetime.time(23, 59, 59))
        bucket = out.get(_key(target_dt))
        if bucket is None:  # bulan di luar rentang
            continue
        hv = getattr(r, "handover", None)
        sent = hv.sender_signed_at if hv else None
        if sent:
            bucket[1] += 1
            bucket[0] += int(sent <= target_dt)
        elif target_dt < now:
            bucket[1] += 1
            overdue_open += 1

    from master.models import OLD_DEMO_SUPPLIER_NAMES, Supplier

    all_sups_qs = Supplier.objects.all().order_by("name")
    if all_sups_qs.exclude(name__in=OLD_DEMO_SUPPLIER_NAMES).exists():
        all_sups_qs = all_sups_qs.exclude(name__in=OLD_DEMO_SUPPLIER_NAMES)
    all_suppliers = list(all_sups_qs)
    by_sup_month = {str(sp.id): {_key(m): [0, 0] for m in months} for sp in all_suppliers}

    for s in InboundSchedule.objects.exclude(status="dibatalkan").filter(expected_date__gte=months[0]):
        bucket = sup.get(_key(s.expected_date))
        if bucket is None:
            continue
        sbucket = by_sup_month.get(str(s.supplier_id), {}).get(_key(s.expected_date))
        if s.status == "selesai" and s.arrived_at:
            # Strict Hari-H: HANYA jika pengiriman sudah selesai (lunas) dan tiba tepat di expected_date
            is_ontime = int(s.arrived_at.date() == s.expected_date)
            bucket[1] += 1
            bucket[0] += is_ontime
            if sbucket is not None:
                sbucket[1] += 1
                sbucket[0] += is_ontime
        elif s.expected_date < today:
            # Belum selesai (dijadwalkan atau parsial) padahal expected_date sudah lewat -> TERLAMBAT
            bucket[1] += 1
            if sbucket is not None:
                sbucket[1] += 1

    def series(d):
        return [_pct(*d[_key(m)]) for m in months]

    def current(d):
        ok, total = d[_key(months[-1])]
        return {"pct": _pct(ok, total), "ok": ok, "total": total, "late": total - ok}

    # Performa ketepatan pengiriman masing-masing supplier
    # Catatan: Jadwal yang belum jatuh tempo (expected_date >= today dan belum datang)
    # tidak boleh dihitung sebagai penalti pengurang skor. Yang dievaluasi hanya
    # yang sudah terealisasi atau sudah lewat batas tanggal (telat).
    # Kebijakan Strict Hari-H: Kedatangan lebih cepat (early) mengurangi skor karena
    # berisiko overload kapasitas gudang bahan kemas.
    suppliers_perf = []
    by_supplier = {}
    for sp in all_suppliers:
        scs = list(InboundSchedule.objects.filter(supplier=sp).exclude(status="dibatalkan"))
        tot = len(scs)
        ok = sum(1 for sc in scs if sc.status == "selesai" and sc.arrived_at and sc.arrived_at.date() == sc.expected_date)
        early = sum(1 for sc in scs if sc.status == "selesai" and sc.arrived_at and sc.arrived_at.date() < sc.expected_date)
        late = sum(
            1 for sc in scs
            if (sc.status == "selesai" and sc.arrived_at and sc.arrived_at.date() > sc.expected_date)
            or (sc.status != "selesai" and sc.expected_date < today)
        )
        evaluated = ok + early + late
        pending = max(0, tot - evaluated)
        pct = round(100.0 * ok / evaluated, 1) if evaluated else None
        deviated = early + late
        by_supplier[str(sp.id)] = {
            "name": sp.name,
            "series": series(by_sup_month[str(sp.id)]),
            "total": tot,
            "evaluated": evaluated,
            "pending": pending,
            "ontime": ok,
            "early": early,
            "late": late,
            "deviated": deviated,
            "pct": pct,
        }
        suppliers_perf.append({
            "id": str(sp.id),
            "name": sp.name,
            "total": tot,
            "evaluated": evaluated,
            "pending": pending,
            "ontime": ok,
            "early": early,
            "late": late,
            "deviated": deviated,
            "pct": pct,
        })

    return {
        "target": settings.WMS_OTD_TARGET,
        "month_title": date_format(months[-1], "F Y"),
        "labels": [date_format(m, "M") for m in months],
        "pengiriman": series(out),
        "supplier": series(sup),
        "suppliers": [{"id": str(sp.id), "name": sp.name} for sp in all_suppliers],
        "by_supplier": by_supplier,
        "suppliers_perf": suppliers_perf,
        "now": {"pengiriman": current(out), "supplier": current(sup), "overdue_open": overdue_open},
    }


# ------------------------------------------------------------------ Barang masuk vs keluar
def inout(today):
    """Grafik (bulan ini per hari / 6 bulan / tahun ini) dan ringkasan perbandingan masuk vs keluar."""
    first = today.replace(day=1)
    prev = utils.month_start(-1)
    start = min(datetime.date(today.year, 1, 1), utils.month_start(-5))

    by_day, by_month = {}, {}
    rows = (StockMovement.objects.filter(type__in=["inbound", "outbound"], created_at__date__gte=start)
            .values("type", day=TruncDate("created_at")).annotate(q=Sum("qty")).order_by())
    for r in rows:
        qty = abs(int(r["q"] or 0))
        by_day[(r["day"], r["type"])] = qty
        k = (_key(r["day"]), r["type"])
        by_month[k] = by_month.get(k, 0) + qty

    def mon(m, t):
        return by_month.get((_key(m), t), 0)

    def pack(dates, label, get):
        return {"labels": [label(d) for d in dates], "inbound": [get(d, "inbound") for d in dates], "outbound": [get(d, "outbound") for d in dates]}

    days = [first.replace(day=d) for d in range(1, calendar.monthrange(first.year, first.month)[1] + 1)]
    six = [utils.month_start(-i) for i in range(5, -1, -1)]
    year = [datetime.date(today.year, m, 1) for m in range(1, 13)]
    earliest_date = min((d for (d, _) in by_day.keys()), default=today)
    start_year = min(earliest_date.year, today.year - 4)
    all_years = list(range(start_year, today.year + 1))
    by_year = {}
    for (d, t), q in by_day.items():
        by_year[(d.year, t)] = by_year.get((d.year, t), 0) + q

    chart = {
        "bulan": {**pack(days, lambda d: str(d.day), lambda d, t: by_day.get((d, t), 0)), "title": date_format(first, "F Y")},
        "enam": pack(six, lambda d: date_format(d, "M"), mon),
        "tahun": pack(year, lambda d: date_format(d, "M"), mon),
        "semua": {
            "labels": [str(y) for y in all_years],
            "inbound": [by_year.get((y, "inbound"), 0) for y in all_years],
            "outbound": [by_year.get((y, "outbound"), 0) for y in all_years],
        },
    }

    # pembanding adil: bulan lalu pada rentang hari yang sama (tanggal 1 s/d hari ini)
    span = min(today.day, calendar.monthrange(prev.year, prev.month)[1])

    def prev_same(t):
        return sum(by_day.get((prev.replace(day=d), t), 0) for d in range(1, span + 1))

    cur_in, cur_out = mon(first, "inbound"), mon(first, "outbound")
    compare = {
        "today": {"inbound": by_day.get((today, "inbound"), 0), "outbound": by_day.get((today, "outbound"), 0)},
        "month": {"inbound": cur_in, "outbound": cur_out, "net": cur_in - cur_out, "ratio": _pct(cur_out, cur_in)},
        "delta": {"inbound": _delta(cur_in, prev_same("inbound")), "outbound": _delta(cur_out, prev_same("outbound"))},
        "prev_label": f"1–{span} {date_format(prev, 'M')}",
    }
    return chart, compare


# ------------------------------------------------------------------ Bagian lain dashboard
def summary(today):
    from qc.models import SampleHandover
    from qc.sample import SAMPLEABLE
    sampled_ids = set(SampleHandover.objects.values_list("receipt_id", flat=True))
    pending_qc = Receipt.objects.filter(status__in=SAMPLEABLE).exclude(id__in=sampled_ids).count()
    return [
        {"label": "Masuk hari ini", "value": int(StockMovement.objects.filter(type="inbound", created_at__date=today).aggregate(s=Sum("qty"))["s"] or 0)},
        {"label": "Keluar hari ini", "value": abs(int(StockMovement.objects.filter(type="outbound", created_at__date=today).aggregate(s=Sum("qty"))["s"] or 0))},
        {"label": "Kotak tersimpan", "value": StockBox.objects.filter(status__in=stock.PHYSICAL).count()},
        {"label": "Menunggu QC", "value": pending_qc},
        {"label": "Menunggu approval", "value": QcInspection.objects.filter(approval_status="menunggu").count()},
        {"label": "Permintaan berjalan", "value": ProductionRequest.objects.filter(status__in=OPEN_REQUEST_STATUS).count()},
        {"label": "Selisih terbuka", "value": Handover.objects.filter(status="selisih").count()},
    ]


def stock_rows():
    rows = []
    for r in stock.per_material():
        m = r.material
        if r.available <= 0:
            state = "habis"
        elif r.available < m.min_stock:
            state = "min"
        elif m.max_stock and r.available > m.max_stock:
            state = "max"
        else:
            state = "aman"
        rows.append({
            "name": m.name, "category": m.category.name if m.category else "", "uom": m.uom,
            "physical": r.physical, "allocated": r.allocated, "pending": r.pending, "quarantine": r.quarantine,
            "available": r.available, "min_stock": m.min_stock, "max_stock": m.max_stock,
            "state": state,
            "pct": round(r.available * 100 / r.physical) if r.physical else 0,
        })
    return rows


def activities():
    return [{"module": a.module, "description": a.description, "at": a.created_at.isoformat()} for a in ActivityLog.objects.select_related("user")[:8]]


# ------------------------------------------------------------------ Ketahanan Stok (DOI) & Day Usage
def doi(today=None):
    """Kalkulasi Days of Inventory (DOI), Stok, dan Day Usage (Pemakaian Harian) per bahan kemas.

    Formula:
        Day Usage (rata-rata/hari) = Total Outbound (N hari) / N
        DOI (Hari Ketahanan Stok)   = Stok Tersedia / Day Usage
    """
    if today is None:
        today = utils.today()

    from master.models import (
        OLD_DEMO_MATERIAL_CODES,
        OLD_DEMO_MATERIAL_NAMES,
        Material,
    )

    qs = Material.objects.select_related("category").order_by("name")
    # Jika ada item lain di luar data demo lama, sembunyikan item lama (Karton, Plastik, Isolasi, Kabelties) dari grafik DOI
    if qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
        qs = qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)
    materials = list(qs)
    stock_map = {
        r.material.id: {
            "physical": r.physical,
            "available": r.available,
            "allocated": r.allocated,
            "quarantine": r.quarantine,
            "pending": r.pending,
        }
        for r in stock.per_material()
    }

    start_90 = today - datetime.timedelta(days=90)
    outbound_rows = (
        StockMovement.objects.filter(type="outbound", created_at__date__gte=start_90)
        .values("material_id", day=TruncDate("created_at"))
        .annotate(q=Sum("qty"))
    )

    usage_by_mat_day = {}
    for r in outbound_rows:
        mid = r["material_id"]
        d = r["day"]
        q = abs(int(r["q"] or 0))
        usage_by_mat_day.setdefault(mid, {})[d] = usage_by_mat_day.setdefault(mid, {}).get(d, 0) + q

    trend_days = [today - datetime.timedelta(days=i) for i in range(13, -1, -1)]
    trend_labels = [d.strftime("%d/%m") for d in trend_days]

    items = []
    count_kritis = 0
    count_waspada = 0
    count_aman = 0
    count_overstock = 0
    count_habis = 0

    for m in materials:
        st = stock_map.get(m.id, {"physical": 0, "available": 0, "allocated": 0, "quarantine": 0, "pending": 0})
        avail = st["available"]
        phys = st["physical"]

        m_usages = usage_by_mat_day.get(m.id, {})

        def sum_usage(days):
            cutoff = today - datetime.timedelta(days=days)
            return sum(q for d, q in m_usages.items() if d >= cutoff)

        out_7 = sum_usage(7)
        out_30 = sum_usage(30)
        out_90 = sum_usage(90)

        day_usage_7 = round(out_7 / 7.0, 1)
        day_usage_30 = round(out_30 / 30.0, 1)
        day_usage_90 = round(out_90 / 90.0, 1)

        def calc_doi(usage):
            return round(avail / float(usage), 1) if usage > 0 else None

        doi_7 = calc_doi(day_usage_7)
        doi_30 = calc_doi(day_usage_30)
        doi_90 = calc_doi(day_usage_90)

        if avail <= 0:
            status = "habis"
            status_label = "Stok Habis"
            status_color = "#e11d48"
            count_habis += 1
            est_depletion = None
        elif day_usage_30 > 0:
            if doi_30 <= 7:
                status = "kritis"
                status_label = "Kritis (<= 7 hari)"
                status_color = "#ef4444"
                count_kritis += 1
            elif doi_30 <= 14:
                status = "waspada"
                status_label = "Waspada (8-14 hari)"
                status_color = "#f59e0b"
                count_waspada += 1
            elif doi_30 <= 60:
                status = "aman"
                status_label = "Aman (15-60 hari)"
                status_color = "#10b981"
                count_aman += 1
            else:
                status = "overstock"
                status_label = "Overstock (> 60 hari)"
                status_color = "#6366f1"
                count_overstock += 1

            est_depletion = (today + datetime.timedelta(days=int(doi_30))).strftime("%d-%m-%Y")
        else:
            status = "tanpa_pemakaian"
            status_label = "Tanpa Pemakaian (30 hr)"
            status_color = "#0ea5e9"
            count_aman += 1
            est_depletion = None

        daily_trend = [m_usages.get(d, 0) for d in trend_days]

        projected_stock = []
        cur = avail
        for i in range(1, 15):
            cur = max(0, round(cur - day_usage_30, 1))
            projected_stock.append(cur)

        items.append({
            "id": str(m.id),
            "code": m.code or "",
            "name": m.name,
            "uom": (m.uom or "").strip(),
            "min_stock": m.min_stock or 0,
            "max_stock": m.max_stock or 0,
            "category": m.category.name if m.category else "",
            "stock": {
                "available": avail,
                "physical": phys,
                "allocated": st["allocated"],
            },
            "periods": {
                "p7": {
                    "total_usage": out_7,
                    "day_usage": day_usage_7,
                    "doi": doi_7,
                    "doi_display": f"{doi_7} hari" if doi_7 is not None else "—",
                },
                "p30": {
                    "total_usage": out_30,
                    "day_usage": day_usage_30,
                    "doi": doi_30,
                    "doi_display": f"{doi_30} hari" if doi_30 is not None else "—",
                },
                "p90": {
                    "total_usage": out_90,
                    "day_usage": day_usage_90,
                    "doi": doi_90,
                    "doi_display": f"{doi_90} hari" if doi_90 is not None else "—",
                },
            },
            "day_usage": day_usage_30,
            "doi": doi_30,
            "doi_display": f"{doi_30} hari" if doi_30 is not None else "—",
            "status": status,
            "status_label": status_label,
            "status_color": status_color,
            "est_depletion": est_depletion,
            "daily_trend": daily_trend,
            "projected_stock": projected_stock,
        })

    valid_dois = [it["doi"] for it in items if it["doi"] is not None]
    avg_doi = round(sum(valid_dois) / len(valid_dois), 1) if valid_dois else 0

    return {
        "items": items,
        "trend_labels": trend_labels,
        "kpi": {
            "total_items": len(items),
            "avg_doi": avg_doi,
            "kritis": count_kritis,
            "waspada": count_waspada,
            "aman": count_aman,
            "overstock": count_overstock,
            "habis": count_habis,
        },
    }


def arrival_summary(today=None):
    if today is None:
        today = utils.today()
    ref = today
    monday = ref - datetime.timedelta(days=ref.weekday())
    sunday = monday + datetime.timedelta(days=6)
    schedules = list(
        InboundSchedule.objects.select_related("supplier", "material")
        .prefetch_related("receipts")
        .filter(expected_date__range=(monday, sunday))
    )
    count_scheduled = 0
    count_done = 0
    total_qty = 0
    for s in schedules:
        total_qty += (s.planned_qty or 0)
        if s.status in ("barang_datang", "parsial", "selesai") or s.total_received > 0 or s.arrived_at:
            count_done += 1
        else:
            count_scheduled += 1
    return {
        "total_qty": total_qty,
        "count_scheduled": count_scheduled,
        "count_done": count_done,
        "total_count": len(schedules),
    }


def po_progress_summary():
    """Menghasilkan data progress pemenuhan kuantiti PO & jadwal kedatangan untuk dashboard."""
    from inbound.models import InboundSchedule
    schedules = list(
        InboundSchedule.objects.select_related("supplier", "material")
        .prefetch_related("receipts")
        .order_by("-expected_date", "-pk")[:25]
    )
    items = []
    total_planned = 0
    total_received = 0
    count_done = 0
    count_in_progress = 0
    count_waiting = 0

    for s in schedules:
        p_pct = s.progress_pct
        planned = s.planned_qty or 0
        received = s.total_received or 0
        rem = s.remaining_qty
        total_planned += planned
        total_received += received

        if s.status == "selesai" or (planned > 0 and received >= planned):
            count_done += 1
            st_key = "selesai"
        elif received > 0:
            count_in_progress += 1
            st_key = "parsial"
        else:
            count_waiting += 1
            st_key = "dijadwalkan"

        items.append({
            "id": s.id,
            "po_number": s.po_number or "-",
            "material_name": s.material.name,
            "material_code": s.material.code,
            "material_uom": s.material.uom,
            "supplier_name": s.supplier.name,
            "expected_date": s.expected_date.strftime("%d-%m-%Y") if s.expected_date else "-",
            "planned_qty": planned,
            "total_received": received,
            "remaining_qty": rem,
            "progress_pct": p_pct,
            "status": s.status,
            "status_key": st_key,
            "status_label": s.status_label,
            "url_create": f"/inbound/kedatangan?schedule_id={s.id}",
        })

    avg_progress = round((total_received / total_planned * 100), 1) if total_planned > 0 else 0

    return {
        "items": items,
        "kpi": {
            "total_po": len(items),
            "avg_progress": avg_progress,
            "count_done": count_done,
            "count_in_progress": count_in_progress,
            "count_waiting": count_waiting,
            "total_planned": total_planned,
            "total_received": total_received,
        }
    }


# ------------------------------------------------------------------ Rakitan
def build_snapshot():
    today = utils.today()
    chart, compare = inout(today)
    data = {
        "summary": summary(today), "stock": stock_rows(), "activities": activities(),
        "otd": otd([utils.month_start(-i) for i in range(5, -1, -1)]),
        "chart": chart, "compare": compare,
        "doi": doi(today),
        "arrival": arrival_summary(today),
        "po_progress": po_progress_summary(),
    }
    # versi = sidik jari isi data; klien yang sudah punya versi ini cukup dijawab {"changed": false}
    data["v"] = hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:12]
    data["generated"] = utils.now().strftime("%H:%M:%S")
    return data


def cached_snapshot():
    """Snapshot yang dipakai bersama semua pengguna selama WMS_DASHBOARD_CACHE_SECONDS (0 = tanpa cache)."""
    ttl = getattr(settings, "WMS_DASHBOARD_CACHE_SECONDS", 3)
    if ttl <= 0:  # cache dimatikan: jangan membaca sisa isi cache lama pula
        return build_snapshot()
    return cache.get_or_set("wms:dashboard:snapshot", build_snapshot, ttl)


def invalidate_cache():
    """Hapus cache dashboard agar snapshot langsung diperbarui saat ada mutasi data."""
    try:
        cache.delete("wms:dashboard:snapshot")
    except Exception:
        pass