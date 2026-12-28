import datetime
import json

from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.formats import date_format
from django.views.decorators.http import require_POST
from django.conf import settings

from inbound.models import InboundSchedule, Receipt, StockBox
from inventory.models import StockMovement
from outbound.models import Handover, ProductionRequest, ProductionRequestItem
from qc.models import QcInspection

from . import permissions, realtime, stock, utils
from .decorators import roles


def home(request):
    return redirect("dashboard")


def _next_month(d):
    return (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)


def _movement_chart(today):
    """Barang masuk vs keluar untuk: bulan berjalan (harian), 6 bulan, tahun berjalan (bulanan), dan keseluruhan (tahunan).
    Mendukung pemisahan per satuan (UOM) dan per item (Material) agar tidak mencampur satuan berbeda.
    """
    from master.models import (
        OLD_DEMO_MATERIAL_CODES,
        OLD_DEMO_MATERIAL_NAMES,
        Material,
    )

    qs = Material.objects.order_by("name")
    if qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
        qs = qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)
    materials = list(qs.values("id", "name", "code", "uom"))
    mat_uom = {m["id"]: (m["uom"] or "").strip() for m in materials}
    uoms = sorted({(m["uom"] or "").strip() for m in materials if (m.get("uom") or "").strip()})

    by_day_all = {}
    by_day_uom = {u: {} for u in uoms}
    by_day_item = {str(m["id"]): {} for m in materials}

    rows = (
        StockMovement.objects.filter(type__in=["inbound", "outbound"])
        .values_list("created_at", "type", "qty", "material_id")
    )
    for created_at, mtype, qty, mat_id in rows:
        d = created_at.date()
        q = abs(qty)
        key = (d, mtype)
        by_day_all[key] = by_day_all.get(key, 0) + q

        u = mat_uom.get(mat_id)
        if u and u in by_day_uom:
            by_day_uom[u][key] = by_day_uom[u].get(key, 0) + q

        mid_str = str(mat_id)
        if mid_str in by_day_item:
            by_day_item[mid_str][key] = by_day_item[mid_str].get(key, 0) + q

    month0 = today.replace(day=1)
    days = [month0 + datetime.timedelta(days=i) for i in range((_next_month(month0) - month0).days)]
    six_starts = [utils.month_start(-i) for i in range(5, -1, -1)]
    year_starts = [datetime.date(today.year, mo, 1) for mo in range(1, 13)]

    earliest_date = min((d for (d, _) in by_day_all.keys()), default=today)
    start_year = min(earliest_date.year, today.year - 4)
    all_years = list(range(start_year, today.year + 1))
    all_years_starts = [datetime.date(y, 1, 1) for y in all_years]

    month_title = date_format(month0, "F Y")
    day_labels = [str(d.day) for d in days]
    six_labels = [date_format(s, "M") for s in six_starts]
    year_labels = [date_format(s, "M") for s in year_starts]
    all_labels = [str(y) for y in all_years]

    def build_series(by_day):
        def total(kind, start, end):
            return sum(v for (d, k), v in by_day.items() if k == kind and start <= d < end)

        return {
            "bulan": {
                "title": month_title,
                "labels": day_labels,
                "inbound": [by_day.get((d, "inbound"), 0) for d in days],
                "outbound": [by_day.get((d, "outbound"), 0) for d in days],
            },
            "enam": {
                "labels": six_labels,
                "inbound": [total("inbound", s, _next_month(s)) for s in six_starts],
                "outbound": [total("outbound", s, _next_month(s)) for s in six_starts],
            },
            "tahun": {
                "labels": year_labels,
                "inbound": [total("inbound", s, _next_month(s)) for s in year_starts],
                "outbound": [total("outbound", s, _next_month(s)) for s in year_starts],
            },
            "semua": {
                "labels": all_labels,
                "inbound": [total("inbound", s, datetime.date(s.year + 1, 1, 1)) for s in all_years_starts],
                "outbound": [total("outbound", s, datetime.date(s.year + 1, 1, 1)) for s in all_years_starts],
            },
        }

    base = build_series(by_day_all)
    return {
        **base,
        "uoms": uoms,
        "items": [{"id": str(m["id"]), "name": m["name"], "code": m["code"], "uom": (m["uom"] or "").strip()} for m in materials],
        "by_uom": {u: {"uom": u, **build_series(by_day_uom[u])} for u in uoms},
        "by_item": {
            str(m["id"]): {
                "name": m["name"],
                "code": m["code"],
                "uom": (m["uom"] or "").strip(),
                **build_series(by_day_item[str(m["id"])]),
            }
            for m in materials
        },
    }


def _annotate_po_remaining(sched_list):
    """
    Kalkulasi cerdas pemenuhan PO bertahap (Remaining Qty / Anti-Double).
    Jika satu PO memiliki beberapa jadwal kedatangan:
    - Jadwal awal yang sudah datang menampilkan kuantiti aktual yang diterima.
    - Jadwal berikutnya menampilkan sisa PO yang belum datang (Outstanding Qty).
    - Jika PO sudah terpenuhi 100%, jadwal sisa diberi kuantiti 0 (PO Terpenuhi)
      dan tidak menambah angka Total Kedatangan di dashboard.
    """
    from collections import defaultdict
    po_groups = defaultdict(list)
    for s in sched_list:
        po_key = (s.po_number.strip().upper(), s.material_id) if s.po_number else f"id_{s.id}"
        po_groups[po_key].append(s)

    total_effective_qty = 0
    count_done = 0
    count_scheduled = 0

    for po_key, group in po_groups.items():
        group.sort(key=lambda x: (x.expected_date or datetime.date.min, x.pk or 0))
        sum_planned = sum((s.planned_qty or 0) for s in group)
        max_planned = max(((s.planned_qty or 0) for s in group), default=0)
        # Jika sum planned melebihi max, berarti user menginput 1 total PO untuk multi-tanggal
        target_po_qty = max_planned if sum_planned > max_planned else sum_planned
        po_received = group[0].total_received if group else 0

        assigned_received = 0
        assigned_planned = 0

        for s in group:
            direct_recv = sum(r.total_qty for r in s.receipts.all() if r.status not in ("rejected", "retur"))
            if direct_recv == 0 and (s.status in ("selesai", "parsial", "barang_datang") or s.arrived_at):
                unassigned_recv = max(0, po_received - assigned_received)
                this_recv = min(unassigned_recv, s.planned_qty or 0)
            else:
                this_recv = direct_recv

            assigned_received += this_recv
            remaining_po = max(0, target_po_qty - po_received)

            if this_recv > 0:
                s.display_qty = this_recv
                s.status_badge_label = "Sudah Datang"
                is_done = True
            elif s.status == "selesai" or (po_received >= target_po_qty and target_po_qty > 0):
                s.display_qty = 0
                s.status_badge_label = "PO Terpenuhi (0 Sisa)"
                is_done = True
            elif s.status == "parsial" or (po_received > 0 and remaining_po > 0):
                s.display_qty = min(s.planned_qty or 0, remaining_po)
                s.status_badge_label = "Sisa Kirim PO"
                is_done = False
            else:
                if len(group) > 1 and sum_planned > max_planned:
                    avail_cap = max(0, target_po_qty - assigned_planned)
                    s.display_qty = min(s.planned_qty or 0, avail_cap)
                else:
                    s.display_qty = s.planned_qty or 0
                s.status_badge_label = "Dijadwalkan"
                is_done = False

            assigned_planned += (s.display_qty or 0)
            total_effective_qty += (s.display_qty or 0)
            if is_done:
                count_done += 1
            else:
                count_scheduled += 1

    return total_effective_qty, count_done, count_scheduled


def _arrival_calendar(request, today):
    """Kalender jadwal kedatangan 1 bulan penuh (Senin - Minggu), navigasi lewat ?bulan=YYYY-MM-01."""
    param = request.GET.get("bulan", "") or request.GET.get("minggu", "")
    try:
        ref = datetime.date.fromisoformat(param)
    except (ValueError, TypeError):
        ref = today

    first_day = ref.replace(day=1)
    next_month = _next_month(first_day)
    last_day = next_month - datetime.timedelta(days=1)
    prev_month = (first_day - datetime.timedelta(days=1)).replace(day=1)

    # Rentang grid penuh dari Senin minggu pertama hingga Minggu minggu terakhir
    grid_start = first_day - datetime.timedelta(days=first_day.weekday())
    grid_end = last_day + datetime.timedelta(days=(6 - last_day.weekday()))
    total_grid_days = (grid_end - grid_start).days + 1
    days = [grid_start + datetime.timedelta(days=i) for i in range(total_grid_days)]

    schedules = list(
        InboundSchedule.objects.select_related("supplier", "material")
        .prefetch_related("receipts")
        .filter(expected_date__range=(grid_start, grid_end))
        .order_by("expected_date", "pk")
    )
    for s in schedules:
        if s.total_received >= s.planned_qty and s.status != "selesai":
            s.status = "selesai"
            s.save(update_fields=["status", "updated_at"])
        elif 0 < s.total_received < s.planned_qty and s.status != "parsial":
            s.status = "parsial"
            s.save(update_fields=["status", "updated_at"])
        elif s.total_received == 0 and s.status in ("selesai", "parsial"):
            s.status = "barang_datang" if s.arrived_at else "dijadwalkan"
            s.save(update_fields=["status", "updated_at"])

    month_schedules = [s for s in schedules if first_day <= s.expected_date <= last_day]
    total_qty, count_done, count_scheduled = _annotate_po_remaining(schedules)

    by_day = {}
    for s in schedules:
        by_day.setdefault(s.expected_date, []).append(s)

    MONTH_SHORT = ["JAN", "FEB", "MAR", "APR", "MEI", "JUN", "JUL", "AGU", "SEP", "OKT", "NOV", "DES"]
    MONTH_FULL = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
    WEEKDAY_SHORT = ["SEN", "SEL", "RAB", "KAM", "JUM", "SAB", "MIN"]
    WEEKDAY_FULL = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]

    title = f"{MONTH_FULL[first_day.month - 1]} {first_day.year}"

    def _serialize_day_items(day_items):
        out = []
        for s in day_items:
            qty_val = s.display_qty if getattr(s, "display_qty", None) is not None else s.planned_qty
            lbl = getattr(s, "status_badge_label", "")
            if lbl in ("Sudah Datang", "PO Terpenuhi (0 Sisa)") or s.status in ("barang_datang", "parsial", "selesai") or s.arrived_at or s.total_received > 0:
                st_label, st_tone = "Tiba", "emerald"
            elif lbl == "Sisa Kirim PO":
                st_label, st_tone = "Sisa PO", "sky"
            else:
                st_label, st_tone = "Jadwal", "amber"
            out.append({
                "material": s.material.name,
                "supplier": s.supplier.name,
                "po": s.po_number or "",
                "qty": f"{int(qty_val or 0):,}".replace(",", "."),
                "uom": s.material.uom,
                "status": st_label,
                "tone": st_tone,
            })
        return out

    calendar_days = [
        {
            "date": d,
            "day": d.day,
            "year": d.year,
            "date_iso": d.isoformat(),
            "month_short": MONTH_SHORT[d.month - 1],
            "month_full": MONTH_FULL[d.month - 1],
            "weekday_name": WEEKDAY_SHORT[d.weekday()],
            "weekday_full": WEEKDAY_FULL[d.weekday()],
            "in_month": (d.month == first_day.month),
            "is_today": (d == today),
            "is_sunday": (d.weekday() == 6),
            "items": by_day.get(d, []),
            "items_json": json.dumps(_serialize_day_items(by_day.get(d, []))),
            "count": len(by_day.get(d, [])),
        }
        for d in days
    ]

    return {
        "title": title,
        "month_name": MONTH_FULL[first_day.month - 1],
        "year": first_day.year,
        "prev": prev_month.isoformat(),
        "next": next_month.isoformat(),
        "is_current": (first_day.year == today.year and first_day.month == today.month),
        "weekdays": WEEKDAY_SHORT,
        "days": calendar_days,
        "agenda": month_schedules,
        "total_count": len(month_schedules),
        "total_qty": total_qty,
        "count_done": count_done,
        "count_scheduled": count_scheduled,
        "today_iso": today.isoformat(),
    }


def _role_alerts(user):
    """Kartu peringatan di puncak dashboard sesuai peran (permintaan baru, menunggu penerimaan, selisih)."""
    from django.urls import reverse

    alerts = []
    today = utils.today()

    if user.role == "qc":
        from qc.models import SampleHandover
        from qc.sample import SAMPLEABLE
        sampled_ids = set(SampleHandover.objects.values_list("receipt_id", flat=True))
        n_qc = Receipt.objects.filter(status__in=SAMPLEABLE).exclude(id__in=sampled_ids).count()
        if n_qc:
            alerts.append({
                "level": "warn",
                "badge": "MENUNGGU SAMPLING",
                "title": f"Ada {n_qc} penerimaan barang baru belum diambil sampelnya oleh tim QC",
                "text": "Buka antrean pengambilan sampel untuk input pengujian bahan kemas.",
                "action_text": "Buka Antrean Sampling",
                "url": reverse("qc.sample.form"),
            })
        n_appr = QcInspection.objects.filter(approval_status="menunggu").count()
        if n_appr:
            alerts.append({
                "level": "info",
                "badge": "APPROVAL QC",
                "title": f"Ada {n_appr} hasil pengujian QC menunggu persetujuan Supervisor",
                "text": "Tinjau dan setujui atau tolak hasil pengujian kualitas bahan kemas.",
                "action_text": "Tinjau Hasil Uji",
                "url": reverse("qc.approvals"),
            })
        n_rej = Receipt.objects.filter(status="rejected").count()
        if n_rej:
            alerts.append({
                "level": "danger",
                "badge": "RETUR SUPPLIER",
                "title": f"Ada {n_rej} muatan ditolak QC (wajib retur)",
                "text": "Segera buat dokumen retur muatan yang tidak lolos QC ke supplier.",
                "action_text": "Proses Retur",
                "url": reverse("qc.returns"),
            })

    elif user.role == "gudang":
        n_sched = InboundSchedule.objects.filter(expected_date=today, status="dijadwalkan").count()
        if n_sched:
            alerts.append({
                "level": "info",
                "badge": "JADWAL HARI INI",
                "title": f"Ada {n_sched} jadwal kedatangan supplier hari ini",
                "text": "Pastikan area loading dock dan petugas siap menerima muatan.",
                "action_text": "Lihat Jadwal",
                "url": reverse("schedules.index"),
            })
        n_req = ProductionRequest.objects.filter(status="diajukan").count()
        if n_req:
            alerts.append({
                "level": "warn",
                "badge": "PERMINTAAN MASUK",
                "title": f"Ada {n_req} permintaan bahan kemas dari produksi menunggu diproses (alokasi FIFO)",
                "text": "Buka modul Barang Keluar untuk mengambil permintaan dan alokasi muatan.",
                "action_text": "Alokasi FIFO",
                "url": reverse("outbound.index"),
            })

    elif user.role == "produksi":
        mine = ProductionRequest.objects.filter(status="dikirim").first()
        if mine:
            alerts.append({
                "level": "warn",
                "badge": "KONFIRMASI MUATAN",
                "title": f"Muatan {mine.request_no} ({mine.department}) dari gudang sudah tiba",
                "text": "Segera hitung fisik dan konfirmasi penerimaan muatan oleh tim produksi.",
                "action_text": "Konfirmasi Penerimaan",
                "url": reverse("handover.receive", args=[mine.pk]),
            })

    # Alert bersama untuk Gudang & Kepala / Superadmin
    if user.role in ("gudang", "kepala", "spv"):
        n_sel = Handover.objects.filter(status="selisih").count()
        if n_sel:
            alerts.append({
                "level": "danger",
                "badge": "SELISIH FISIK",
                "title": f"PERINGATAN: Ada {n_sel} serah terima berselisih!",
                "text": "Jumlah fisik yang dihitung produksi tidak cocok dengan kiriman gudang.",
                "action_text": "Investigasi Selisih",
                "url": reverse("handover.index") + "?status=selisih",
            })

    if user.role in ("kepala", "spv"):
        n_appr = QcInspection.objects.filter(approval_status="menunggu").count()
        if n_appr:
            alerts.append({
                "level": "warn",
                "badge": "APPROVAL SUPERVISOR",
                "title": f"Ada {n_appr} hasil uji QC menunggu approval supervisor",
                "text": "Tinjau dan setujui atau tolak hasil pengujian kualitas bahan kemas.",
                "action_text": "Tinjau Approval",
                "url": reverse("qc.approvals"),
            })

    return alerts


def _role_kpis(user, today):
    """Ringkasan 4 kartu KPI di puncak dashboard yang disesuaikan secara visual dan operasional per peran."""
    from django.urls import reverse

    role = user.role
    if role == "qc":
        from qc.models import SampleHandover, SampleReturn
        from qc.sample import SAMPLEABLE
        sampled_ids = set(SampleHandover.objects.values_list("receipt_id", flat=True))
        pending_qc = Receipt.objects.filter(status__in=SAMPLEABLE).exclude(id__in=sampled_ids).count()
        pending_returns = SampleReturn.objects.filter(status="menunggu").count()
        sampled_month = SampleHandover.objects.filter(status="diterima", created_at__month=today.month, created_at__year=today.year).count()
        rejected = Receipt.objects.filter(status="rejected").count()
        return [
            {
                "label": "Menunggu Sampling QC",
                "value": pending_qc,
                "uom": "dokumen",
                "sub": "Penerimaan baru siap sampling",
                "url": reverse("qc.sample.form"),
                "badge": "Prioritas" if pending_qc > 0 else "Clear",
                "badge_cls": "bg-amber-100 text-amber-800" if pending_qc > 0 else "bg-emerald-50 text-emerald-700",
                "icon": "clipboard",
            },
            {
                "label": "Retur Sampel Menunggu",
                "value": pending_returns,
                "uom": "dokumen",
                "sub": "Menunggu persetujuan gudang",
                "url": reverse("qc.queue"),
                "badge": f"{pending_returns} antrean" if pending_returns > 0 else "Clear",
                "badge_cls": "bg-amber-100 text-amber-800" if pending_returns > 0 else "bg-emerald-50 text-emerald-700",
                "icon": "check-badge",
            },
            {
                "label": "Sampling Selesai Bulan Ini",
                "value": sampled_month,
                "uom": "dokumen",
                "sub": "BA sampling disetujui",
                "url": reverse("qc.history"),
                "badge": "Bulan Ini",
                "badge_cls": "bg-emerald-50 text-emerald-700",
                "icon": "shield-check",
            },
            {
                "label": "Retur Muatan",
                "value": rejected,
                "uom": "batch",
                "sub": "Muatan reject ke supplier",
                "url": reverse("qc.returns"),
                "badge": "Perhatian" if rejected > 0 else "Nol",
                "badge_cls": "bg-red-100 text-red-700" if rejected > 0 else "bg-gray-100 text-gray-600",
                "icon": "exclamation",
            },
        ]
    elif role == "produksi":
        active_req = ProductionRequest.objects.filter(status__in=["diajukan", "diproses", "double_check"]).count()
        waiting_receive = ProductionRequest.objects.filter(status__in=["siap_dikirim", "dikirim"]).count()
        done_month = ProductionRequest.objects.filter(status="selesai", updated_at__month=today.month, updated_at__year=today.year).count()
        total_qty_month = sum(
            it.qty for it in ProductionRequestItem.objects.filter(
                request__status="selesai",
                request__updated_at__month=today.month,
                request__updated_at__year=today.year
            )
        )
        return [
            {
                "label": "Permintaan Diproses",
                "value": active_req,
                "uom": "permintaan",
                "sub": "Sedang disiapkan tim gudang",
                "url": reverse("requests.index"),
                "badge": "Berjalan" if active_req > 0 else "Standby",
                "badge_cls": "bg-blue-100 text-blue-800" if active_req > 0 else "bg-gray-100 text-gray-600",
                "icon": "clock",
            },
            {
                "label": "Siap / Sedang Dikirim",
                "value": waiting_receive,
                "uom": "permintaan",
                "sub": "Perlu scan serah terima fisik",
                "url": reverse("requests.index"),
                "badge": "Konfirmasi" if waiting_receive > 0 else "Nol",
                "badge_cls": "bg-amber-100 text-amber-800" if waiting_receive > 0 else "bg-gray-100 text-gray-600",
                "icon": "truck",
            },
            {
                "label": "Selesai Bulan Ini",
                "value": done_month,
                "uom": "permintaan",
                "sub": "Serah terima berhasil",
                "url": reverse("requests.index"),
                "badge": "Bulan ini",
                "badge_cls": "bg-emerald-50 text-emerald-700",
                "icon": "check-badge",
            },
            {
                "label": "Total Bahan Diterima",
                "value": total_qty_month,
                "uom": "unit",
                "sub": "Akumulasi bulan berjalan",
                "url": reverse("requests.index"),
                "badge": "Terealisasi",
                "badge_cls": "bg-purple-100 text-purple-700",
                "icon": "cube",
            },
        ]
    elif role == "gudang":
        sched_today = InboundSchedule.objects.filter(expected_date=today, status="dijadwalkan").count()
        open_requests = ProductionRequest.objects.filter(status="diajukan").count()
        total_boxes = StockBox.objects.filter(status__in=stock.PHYSICAL).count()
        from master.models import Pallet
        active_pallets_qs = Pallet.objects.filter(is_active=True)
        total_active_pallets = active_pallets_qs.count()
        empty_pallets = active_pallets_qs.annotate(
            load=Count("boxes", filter=Q(boxes__status__in=stock.PHYSICAL))
        ).filter(load=0).count()
        return [
            {
                "label": "Jadwal Masuk Hari Ini",
                "value": sched_today,
                "uom": "pengiriman",
                "sub": "Penerimaan supplier di dock",
                "url": reverse("schedules.index"),
                "badge": "Hari ini",
                "badge_cls": "bg-emerald-50 text-emerald-700" if sched_today > 0 else "bg-gray-100 text-gray-600",
                "icon": "calendar",
            },
            {
                "label": "Permintaan Masuk",
                "value": open_requests,
                "uom": "permintaan",
                "sub": "Menunggu alokasi muatan FIFO",
                "url": reverse("outbound.index"),
                "badge": f"{open_requests} antrean" if open_requests > 0 else "Clear",
                "badge_cls": "bg-amber-100 text-amber-800" if open_requests > 0 else "bg-emerald-50 text-emerald-700",
                "icon": "document-text",
            },
            {
                "label": "Total Barcode Aktif",
                "value": total_boxes,
                "uom": "barcode",
                "sub": "Tersimpan di rak & palet",
                "url": "",
                "badge": "Aktif",
                "badge_cls": "bg-purple-100 text-purple-700",
                "icon": "barcode",
            },
            {
                "label": "Palet Belum Terisi",
                "value": empty_pallets,
                "uom": "palet",
                "sub": f"Dari {total_active_pallets} palet aktif",
                "url": "",
                "badge": "Siap Pakai" if empty_pallets > 0 else "Penuh",
                "badge_cls": "bg-emerald-50 text-emerald-700" if empty_pallets > 0 else "bg-red-100 text-red-700",
                "icon": "pallet",
            },
        ]
    else:  # kepala / superadmin / spv
        total_boxes = StockBox.objects.filter(status__in=stock.PHYSICAL).count()
        in_today = int(StockMovement.objects.filter(type="inbound", created_at__date=today).aggregate(s=Sum("qty"))["s"] or 0)
        out_today = abs(int(StockMovement.objects.filter(type="outbound", created_at__date=today).aggregate(s=Sum("qty"))["s"] or 0))
        from qc.models import SampleHandover
        from qc.sample import SAMPLEABLE
        sampled_ids = set(SampleHandover.objects.values_list("receipt_id", flat=True))
        qc_queue_total = (
            Receipt.objects.filter(status__in=SAMPLEABLE).exclude(id__in=sampled_ids).count()
            + QcInspection.objects.filter(approval_status="menunggu").count()
        )
        discrepancy = Handover.objects.filter(status="selisih").count()
        from master.models import Pallet
        active_pallets_qs = Pallet.objects.filter(is_active=True)
        total_active_pallets = active_pallets_qs.count()
        empty_pallets = active_pallets_qs.annotate(
            load=Count("boxes", filter=Q(boxes__status__in=stock.PHYSICAL))
        ).filter(load=0).count()
        return [
            {
                "label": "Total Barcode Aktif",
                "value": total_boxes,
                "uom": "barcode",
                "sub": "Tersimpan di rak & palet",
                "url": "",
                "badge": "Aktif",
                "badge_cls": "bg-purple-100 text-purple-700",
                "icon": "barcode",
            },
            {
                "label": "Palet Belum Terisi",
                "value": empty_pallets,
                "uom": "palet",
                "sub": f"Dari {total_active_pallets} palet aktif",
                "url": "",
                "badge": "Siap Pakai" if empty_pallets > 0 else "Penuh",
                "badge_cls": "bg-emerald-50 text-emerald-700" if empty_pallets > 0 else "bg-red-100 text-red-700",
                "icon": "pallet",
            },
        ]


def _role_meta(user):
    """Metadata identitas visual tiap role untuk header dashboard dan aksen UI."""
    meta = {
        "kepala": {
            "title": "Dashboard Superadmin",
            "desc": "Ringkasan operasional stok bahan kemas, jadwal kedatangan, dan aktivitas gudang.",
            "badge_title": "Superadmin",
            "badge_cls": "badge-role-kepala",
            "dot_cls": "role-dot-kepala",
            "actions": [
                {"label": "Jadwal Masuk", "short": "Jadwal", "url": "/inbound/jadwal"},
                {"label": "Penerimaan Barang", "short": "Penerimaan", "url": "/inbound/dokumen"},
                {"label": "Barang Keluar", "short": "Keluar", "url": "/outbound"},
            ],
        },
        "gudang": {
            "title": "Dashboard Gudang",
            "desc": "Penerimaan barang supplier, penyimpanan muatan rak palet, dan serah terima muatan produksi.",
            "badge_title": "Tim Gudang",
            "badge_cls": "badge-role-gudang",
            "dot_cls": "role-dot-gudang",
            "actions": [
                {"label": "Input Penerimaan", "short": "Terima", "url": "/inbound/dokumen/baru", "primary": True},
                {"label": "Simpan Muatan", "short": "Simpan", "url": "/inbound/kotak"},
                {"label": "Barang Keluar", "short": "Keluar", "url": "/outbound"},
            ],
        },
        "produksi": {
            "title": "Dashboard Produksi",
            "desc": "Permintaan bahan kemas, tracking alokasi gudang, dan serah terima muatan produksi.",
            "badge_title": "Tim Produksi",
            "badge_cls": "badge-role-produksi",
            "dot_cls": "role-dot-produksi",
            "actions": [
                {"label": "Buat Permintaan", "short": "Buat", "url": "/permintaan/baru", "primary": True},
                {"label": "Daftar Permintaan", "short": "Daftar", "url": "/permintaan"},
                {"label": "Cetak Serah Terima", "short": "Cetak", "url": "/serah-terima/cetak-harian"},
            ],
        },
        "qc": {
            "title": "Dashboard Quality Control",
            "desc": "Inspeksi kualitas bahan kemas, antrean sampling penerimaan, dan monitoring kelayakan barang.",
            "badge_title": "Quality Control",
            "badge_cls": "badge-role-qc",
            "dot_cls": "role-dot-qc",
            "actions": [
                {"label": "Kembali ke Dashboard", "url": "/dashboard"},
            ],
        },
    }
    return meta.get(user.role, meta["kepala"])


def _role_tasks(user, today, per_material):
    """Daftar tugas (task list) per dokumen dengan progress 6 tahap:
    1. Barang Datang -> 2. Input Kedatangan -> 3. Simpan Barang -> 4. Sampling QC -> 5. Permintaan Produksi -> 6. Barang Keluar.
    Superadmin & SPV melihat semua tahap; peran lain melihat tahap sesuai wewenangnya.
    """
    from django.urls import reverse
    from qc.models import SampleHandover

    STAGES = [
        {"num": 1, "key": "datang", "label": "Barang Datang"},
        {"num": 2, "key": "kedatangan", "label": "Input Kedatangan"},
        {"num": 3, "key": "simpan", "label": "Simpan Barang"},
        {"num": 4, "key": "qc", "label": "Sampling QC"},
        {"num": 5, "key": "permintaan", "label": "Permintaan Produksi"},
        {"num": 6, "key": "keluar", "label": "Barang Keluar"},
    ]

    role = user.role

    # Khusus role Produksi: Task List melacak alur Proses Permintaan Produksi sendiri
    # (Diajukan -> Diproses -> Double Check -> Siap Dikirim -> Dikirim -> Selesai)
    if role == "produksi":
        PROD_STAGES = [
            {"num": 1, "key": "diajukan", "label": "Diajukan"},
            {"num": 2, "key": "diproses", "label": "Diproses"},
            {"num": 3, "key": "double_check", "label": "Double Check"},
            {"num": 4, "key": "siap_dikirim", "label": "Siap Dikirim"},
            {"num": 5, "key": "dikirim", "label": "Dikirim"},
        ]
        PROD_TREE_LABELS = ["Diajukan", "Diproses", "Double Check", "Siap Dikirim", "Dikirim", "Selesai"]
        stage_map = {st["key"]: st for st in PROD_STAGES}
        status_meta = {
            "diajukan": ("Menunggu diproses gudang", "sky", "Lihat Progres"),
            "diproses": ("Sedang alokasi stok gudang", "sky", "Lihat Progres"),
            "double_check": ("Scan & checklist verifikasi gudang", "amber", "Lihat Progres"),
            "siap_dikirim": ("Siap dikirim ke produksi", "amber", "Lihat Progres"),
            "dikirim": ("Dikirim · menunggu konfirmasi terima", "amber", "Konfirmasi Terima"),
        }

        items = []
        seen_req_ids = set()
        req_qs = (
            ProductionRequest.objects.prefetch_related("items__material")
            .select_related("handover")
            .filter(status__in=["diajukan", "diproses", "double_check", "siap_dikirim", "dikirim"])
            .order_by("-created_at", "-id")[:20]
        )
        for req in req_qs:
            seen_req_ids.add(req.id)
            st = stage_map.get(req.status, PROD_STAGES[0])
            mats = [it.material.name for it in req.items.all() if it.material_id]
            title = mats[0] + (f" (+{len(mats) - 1} item)" if len(mats) > 1 else "") if mats else "Permintaan Bahan Kemas"
            st_txt, tone, action_lbl = status_meta.get(req.status, ("Dalam proses", "sky", "Lihat Progres"))
            ho = getattr(req, "handover", None)
            if ho and ho.status == "selisih":
                st_txt, tone, action_lbl = "Ada selisih serah terima", "rose", "Tindak Lanjuti"
            items.append({
                "step": st["num"],
                "stage_key": st["key"],
                "stage_label": st["label"],
                "ref": req.request_no,
                "title": title,
                "sub": f"{req.department} · {st_txt}",
                "party": req.department,
                "status": st_txt,
                "tone": tone,
                "url": reverse("requests.show", args=[req.pk]),
                "action_label": action_lbl,
            })

        ho_qs = (
            Handover.objects.select_related("request")
            .filter(status="selisih")
            .order_by("-created_at", "-id")[:6]
        )
        for ho in ho_qs:
            if ho.request_id and ho.request_id in seen_req_ids:
                continue
            dept = ho.request.department if ho.request_id else "Produksi"
            ho_url = reverse("requests.show", args=[ho.request_id]) if ho.request_id else reverse("requests.index")
            items.append({
                "step": 5,
                "stage_key": "dikirim",
                "stage_label": "Dikirim",
                "ref": ho.number,
                "title": f"Serah Terima · {dept}",
                "sub": f"{dept} · Ada selisih serah terima",
                "party": dept,
                "status": "Ada selisih serah terima",
                "tone": "rose",
                "url": ho_url,
                "action_label": "Tindak Lanjuti",
            })

        by_stage = {st["key"]: [] for st in PROD_STAGES}
        for it in items:
            by_stage[it["stage_key"]].append(it)

        visible_stages = []
        for st in PROD_STAGES:
            st_items = by_stage[st["key"]]
            visible_stages.append({
                **st,
                "url": reverse("requests.index"),
                "items": st_items,
                "count": len(st_items),
            })

        return {
            "title": "Proses Permintaan Produksi",
            "stage_labels": PROD_TREE_LABELS,
            "stages": visible_stages,
            "items": items,
            "total": len(items),
        }

    # Khusus role QC: Task List melacak alur Proses Sampling & Inspeksi QC sendiri
    # (Pengambilan Sampel -> Serah Terima Sampel -> Inspeksi QC -> Menunggu Approval -> Selesai)
    if role == "qc":
        QC_STAGES = [
            {"num": 1, "key": "permintaan_sampel", "label": "Pengambilan Sampel"},
            {"num": 2, "key": "serah_terima", "label": "Serah Terima Sampel"},
            {"num": 3, "key": "inspeksi", "label": "Inspeksi QC"},
            {"num": 4, "key": "approval", "label": "Menunggu Approval"},
        ]
        QC_TREE_LABELS = [
            "Pengambilan Sampel",
            "Serah Terima Sampel",
            "Inspeksi QC",
            "Menunggu Approval",
            "Selesai",
        ]
        items = []
        seen_rcp_ids = set()

        # Tahap 2: Serah Terima Sampel (dikirim / selisih)
        sh_active = (
            SampleHandover.objects.select_related("receipt__material", "receipt__supplier")
            .filter(status__in=["dikirim", "selisih"])
            .order_by("created_at", "id")[:12]
        )
        for sh in sh_active:
            rcp = sh.receipt
            if rcp:
                seen_rcp_ids.add(rcp.id)
                ref = f"SJ {rcp.delivery_note_no or rcp.receipt_no}"
                title = rcp.material.name
                party = rcp.supplier.name
            else:
                ref = sh.number
                title = "Sampel QC"
                party = sh.number
            is_selisih = sh.status == "selisih"
            st_txt = "Ada selisih serah terima sampel" if is_selisih else "Menunggu serah terima sampel"
            items.append({
                "step": 2,
                "stage_key": "serah_terima",
                "stage_label": "Serah Terima Sampel",
                "ref": ref,
                "title": title,
                "sub": f"{party} · {st_txt}",
                "party": party,
                "status": st_txt,
                "tone": "rose" if is_selisih else "sky",
                "url": reverse("qc.sample.show", args=[sh.pk]),
                "action_label": "Tindak Lanjuti" if is_selisih else "Lihat Serah Terima",
            })

        # Tahap 4: Menunggu Approval Supervisor
        app_rcps = (
            Receipt.objects.select_related("material", "supplier")
            .filter(status="menunggu_approval")
            .exclude(id__in=seen_rcp_ids)
            .order_by("receipt_date", "id")[:12]
        )
        for r in app_rcps:
            seen_rcp_ids.add(r.id)
            sj = r.delivery_note_no or r.receipt_no
            st_txt = "Menunggu approval supervisor"
            items.append({
                "step": 4,
                "stage_key": "approval",
                "stage_label": "Menunggu Approval",
                "ref": f"SJ {sj}",
                "title": r.material.name,
                "sub": f"{r.supplier.name} · {st_txt}",
                "party": r.supplier.name,
                "status": st_txt,
                "tone": "sky",
                "url": reverse("qc.queue"),
                "action_label": "Lihat Antrean",
            })

        # Tahap 1 (Pengambilan Sampel) & Tahap 3 (Pemeriksaan QC) dari seluruh Receipt SAMPLEABLE yang belum diuji QC
        from qc.sample import SAMPLEABLE
        received_sample_rcp_ids = set(
            SampleHandover.objects.filter(status="diterima").values_list("receipt_id", flat=True)
        )
        wait_qc_rcps = [
            r for r in Receipt.objects.select_related("material", "supplier")
            .filter(status__in=SAMPLEABLE, qc_inspections__isnull=True)
            .exclude(id__in=seen_rcp_ids)
            .order_by("receipt_date", "id")[:24]
            if r.material and r.material.requires_qc
        ]
        for r in wait_qc_rcps:
            seen_rcp_ids.add(r.id)
            sj = r.delivery_note_no or r.receipt_no
            if r.id in received_sample_rcp_ids:
                items.append({
                    "step": 3,
                    "stage_key": "inspeksi",
                    "stage_label": "Pemeriksaan QC",
                    "ref": f"SJ {sj}",
                    "title": r.material.name,
                    "sub": f"{r.supplier.name} · Sampel diterima · siap pemeriksaan QC",
                    "party": r.supplier.name,
                    "status": "Sampel diterima · siap pemeriksaan QC",
                    "tone": "amber",
                    "url": reverse("qc.form", args=[r.pk]),
                    "action_label": "Periksa QC",
                })
            else:
                items.append({
                    "step": 1,
                    "stage_key": "permintaan_sampel",
                    "stage_label": "Pengambilan Sampel",
                    "ref": f"SJ {sj}",
                    "title": r.material.name,
                    "sub": f"{r.supplier.name} · Menunggu pengambilan sampel",
                    "party": r.supplier.name,
                    "status": "Menunggu pengambilan sampel",
                    "tone": "amber",
                    "url": reverse("qc.sample.new", args=[r.pk]),
                    "action_label": "Ambil Sampel",
                })

        by_stage = {st["key"]: [] for st in QC_STAGES}
        for it in items:
            by_stage[it["stage_key"]].append(it)

        qc_stage_urls = {
            "permintaan_sampel": reverse("qc.sample.form"),
            "serah_terima": reverse("qc.samples"),
            "inspeksi": reverse("qc.inspect.next"),
            "approval": reverse("qc.approvals"),
        }
        visible_stages = []
        for st in QC_STAGES:
            st_items = by_stage[st["key"]]
            visible_stages.append({
                **st,
                "url": qc_stage_urls.get(st["key"], reverse("qc.queue")),
                "items": st_items,
                "count": len(st_items),
            })

        return {
            "title": "Task List QC",
            "stage_labels": QC_TREE_LABELS,
            "stages": visible_stages,
            "items": items,
            "total": len(items),
        }

    if role in ("kepala", "spv"):
        allowed_steps = {1, 2, 3, 4, 5, 6}
    elif role == "gudang":
        allowed_steps = {1, 2, 3, 5, 6}
    else:
        allowed_steps = {1, 2, 3, 4, 5, 6}

    items = []
    seen_receipt_ids = set()

    def push(step_num, ref, title, sub, url):
        if step_num not in allowed_steps:
            return
        st = STAGES[step_num - 1]
        # sub berformat "Pihak · Keterangan status" -> dipecah untuk kolom tabel detail
        party, _, status_txt = (sub or "").partition(" · ")
        if not status_txt:
            party, status_txt = "", party
        low = status_txt.lower()
        if "terlambat" in low or "selisih" in low:
            tone = "rose"
        elif "hari ini" in low or "menunggu" in low or "belum" in low:
            tone = "amber"
        else:
            tone = "sky"
        items.append({
            "step": step_num,
            "stage_key": st["key"],
            "stage_label": st["label"],
            "ref": ref,
            "title": title,
            "sub": sub,
            "party": party,
            "status": status_txt,
            "tone": tone,
            "url": url,
        })

    # 1. Barang Datang (Jadwal kedatangan aktif s.d. hari ini)
    if 1 in allowed_steps:
        sched_qs = (
            InboundSchedule.objects.select_related("material", "supplier")
            .filter(status__in=["dijadwalkan", "parsial"], expected_date__lte=today)
            .order_by("expected_date", "id")[:8]
        )
        for s in sched_qs:
            days_late = (today - s.expected_date).days
            if days_late > 0:
                status_str = f"Terlambat {days_late} hari"
            else:
                status_str = f"Hari ini ({s.expected_date.strftime('%d/%m')})"
            sub = f"{s.supplier.name} · {status_str}"
            push(1, f"PO {s.po_number}", s.material.name, sub, reverse("schedules.index"))

    # 2. Input Kedatangan (SJ yang baru diinput & belum diikat palet)
    if 2 in allowed_steps:
        unassigned_qs = (
            Receipt.objects.select_related("material", "supplier")
            .filter(
                stock_boxes__pallet__isnull=True,
                stock_boxes__material__use_pallet=True,
                stock_boxes__status__in=["terbuat", *stock.PHYSICAL],
            )
            .distinct()
            .order_by("-receipt_date", "-id")[:8]
        )
        for r in unassigned_qs:
            seen_receipt_ids.add(r.id)
            sj = r.delivery_note_no or r.receipt_no
            push(2, f"SJ {sj}", r.material.name, f"{r.supplier.name} · Belum diikat palet", reverse("receipts.show", args=[r.pk]))

    # 3. Simpan Barang (SJ yang muatannya sudah siap disimpan ke lokasi rak / Putaway)
    if 3 in allowed_steps:
        putaway_box_rcp_ids = (
            StockBox.objects.filter(status__in=stock.PHYSICAL)
            .filter(Q(pallet__isnull=True, location__isnull=True) | Q(pallet__isnull=False, pallet__location__isnull=True))
            .values_list("receipt_id", flat=True)
            .distinct()
        )
        putaway_rcps = (
            Receipt.objects.select_related("material", "supplier")
            .filter(id__in=putaway_box_rcp_ids)
            .exclude(id__in=seen_receipt_ids)
            .order_by("-receipt_date", "-id")[:8]
        )
        for r in putaway_rcps:
            seen_receipt_ids.add(r.id)
            sj = r.delivery_note_no or r.receipt_no
            push(3, f"SJ {sj}", r.material.name, f"{r.supplier.name} · Siap disimpan ke lokasi", reverse("putaway.index"))

    # 4. Sampling QC (SJ menunggu QC atau sampel belum dikembalikan ke gudang)
    if 4 in allowed_steps:
        qc_rcps = (
            Receipt.objects.select_related("material", "supplier")
            .filter(status="menunggu_qc")
            .exclude(id__in=seen_receipt_ids)
            .order_by("-receipt_date", "-id")[:8]
        )
        for r in qc_rcps:
            seen_receipt_ids.add(r.id)
            sj = r.delivery_note_no or r.receipt_no
            push(4, f"SJ {sj}", r.material.name, f"{r.supplier.name} · Menunggu pengambilan sampel", reverse("qc.sample.new", args=[r.pk]))

        sh_qs = (
            SampleHandover.objects.select_related("receipt__material", "receipt__supplier")
            .filter(status="dikirim")
            .order_by("created_at", "id")[:8]
        )
        for sh in sh_qs:
            rcp = sh.receipt
            if rcp and rcp.id in seen_receipt_ids:
                continue
            if rcp:
                seen_receipt_ids.add(rcp.id)
                sj = f"SJ {rcp.delivery_note_no or rcp.receipt_no}"
                mat_name = rcp.material.name
            else:
                sj = sh.number
                mat_name = "Sampel QC"
            push(4, sj, mat_name, f"{sh.number} · Sampel belum kembali ke gudang", reverse("qc.sample.show", args=[sh.pk]))

    # 5. Permintaan Produksi (Permintaan baru diajukan atau sedang diproses/alokasi gudang)
    if 5 in allowed_steps:
        req_qs = (
            ProductionRequest.objects.prefetch_related("items__material")
            .filter(status__in=["diajukan", "diproses"])
            .order_by("-created_at", "-id")[:8]
        )
        for req in req_qs:
            mats = [it.material.name for it in req.items.all() if it.material_id]
            title = mats[0] + (f" (+{len(mats) - 1} item)" if len(mats) > 1 else "") if mats else "Permintaan Bahan Kemas"
            st_txt = "Menunggu alokasi stok" if req.status == "diproses" else "Permintaan baru diajukan"
            req_url = reverse("requests.show", args=[req.pk]) if role == "produksi" else reverse("outbound.show", args=[req.pk])
            push(5, req.request_no, title, f"{req.department} · {st_txt}", req_url)

    # 6. Barang Keluar (Double check scan, siap kirim, atau sedang dikirim / selisih)
    if 6 in allowed_steps:
        out_qs = (
            ProductionRequest.objects.prefetch_related("items__material")
            .filter(status__in=["double_check", "siap_dikirim", "dikirim"])
            .order_by("-created_at", "-id")[:8]
        )
        seen_req_ids = set()
        for req in out_qs:
            seen_req_ids.add(req.id)
            mats = [it.material.name for it in req.items.all() if it.material_id]
            title = mats[0] + (f" (+{len(mats) - 1} item)" if len(mats) > 1 else "") if mats else "Pengeluaran Barang"
            if req.status == "dikirim":
                st_txt = "Dikirim · menunggu konfirmasi produksi"
            elif req.status == "siap_dikirim":
                st_txt = "Siap dikirim ke produksi"
            else:
                st_txt = "Double check · scan & checklist gudang"
            out_url = reverse("requests.show", args=[req.pk]) if role == "produksi" else reverse("outbound.show", args=[req.pk])
            push(6, req.request_no, title, f"{req.department} · {st_txt}", out_url)

        ho_qs = (
            Handover.objects.select_related("request")
            .filter(status="selisih")
            .order_by("-created_at", "-id")[:6]
        )
        for ho in ho_qs:
            if ho.request_id and ho.request_id in seen_req_ids:
                continue
            ho_url = reverse("requests.index") if role == "produksi" else reverse("handover.index")
            dept = ho.request.department if ho.request_id else "Produksi"
            push(6, ho.number, f"Serah Terima · {dept}", "Ada selisih serah terima", ho_url)

    # Kelompokkan item per tahap ke dalam 1 progress bar terpadu
    by_stage = {st["key"]: [] for st in STAGES}
    for it in items:
        by_stage[it["stage_key"]].append(it)

    stage_urls = {
        "datang": reverse("schedules.index"),
        "kedatangan": reverse("receipts.index"),
        "simpan": reverse("putaway.index"),
        "qc": reverse("qc.queue"),
        "permintaan": reverse("outbound.index"),
        "keluar": reverse("requests.index") if role == "produksi" else reverse("handover.index"),
    }

    visible_stages = []
    for st in STAGES:
        if st["num"] not in allowed_steps:
            continue
        st_items = by_stage[st["key"]]
        visible_stages.append({
            **st,
            "url": stage_urls.get(st["key"], "#"),
            "items": st_items,
            "count": len(st_items),
        })

    active_indices = [i for i, st in enumerate(visible_stages) if st["count"] > 0]
    if not active_indices:
        for i, st in enumerate(visible_stages):
            st["state"] = "done"
            st["line_active"] = i < len(visible_stages) - 1
    else:
        last_active = max(active_indices)
        for i, st in enumerate(visible_stages):
            if st["count"] > 0:
                st["state"] = "active"
            elif i < last_active:
                st["state"] = "done"
            else:
                st["state"] = "pending"
            st["line_active"] = i < last_active

    return {
        "stages": visible_stages,
        "items": items,
        "total": len(items),
    }


@roles()
def dashboard(request):
    """Halaman dashboard: angka awal dirender di server, selanjutnya di-poll lewat /dashboard/data."""
    import json
    user = request.user
    today = utils.today()
    per_material = stock.per_material()

    snapshot = realtime.cached_snapshot()
    dash_perms = {
        "stock": permissions.has_feature(user, "dashboard.stock"),
        "performance": permissions.has_feature(user, "dashboard.performance"),
        "chart": permissions.has_feature(user, "dashboard.chart"),
    }

    chart_data = _movement_chart(today)
    chart_items = chart_data.get("items", [])

    palette = [
        {"in": "#8878EA", "out": "#8878EA"},  # Ungu Lembut
        {"in": "#EB4A24", "out": "#EB4A24"},  # Oranye Merah
        {"in": "#14B8A6", "out": "#14B8A6"},  # Teal
        {"in": "#F59E0B", "out": "#F59E0B"},  # Amber
        {"in": "#3B82F6", "out": "#3B82F6"},  # Biru
        {"in": "#EC4899", "out": "#EC4899"},  # Pink
        {"in": "#10B981", "out": "#10B981"},  # Hijau Emerald
        {"in": "#6366F1", "out": "#6366F1"},  # Indigo
    ]

    period_defs = [
        ("bulan", "Grafik Bulan Ini"),
        ("enam", "Grafik 6 Bulan"),
        ("tahun", "Grafik 1 Tahun"),
        ("semua", "Grafik Semua Tahun"),
    ]
    periods_payload = {}
    for pkey, ptitle in period_defs:
        p_items = []
        p_in_all = 0
        p_out_all = 0
        for idx, it in enumerate(chart_items):
            it_id = str(it["id"])
            it_entry = chart_data.get("by_item", {}).get(it_id, {})
            color = palette[idx % len(palette)]
            in_arr = it_entry.get(pkey, {}).get("inbound", [])
            out_arr = it_entry.get(pkey, {}).get("outbound", [])
            s_in = sum(in_arr)
            s_out = sum(out_arr)
            p_in_all += s_in
            p_out_all += s_out
            p_items.append({
                "id": it_id,
                "name": it["name"],
                "code": it.get("code", ""),
                "uom": it.get("uom", "Pcs"),
                "color_in": color["in"],
                "color_out": color["out"],
                "inbound": in_arr,
                "outbound": out_arr,
                "total_in": s_in,
                "total_out": s_out,
            })
        periods_payload[pkey] = {
            "title": ptitle,
            "labels": chart_data.get(pkey, {}).get("labels", []),
            "items": p_items,
            "total_in": p_in_all,
            "total_out": p_out_all,
        }

    by_item_6m = periods_payload["enam"]["items"]
    total_in_all = periods_payload["enam"]["total_in"]
    total_out_all = periods_payload["enam"]["total_out"]

    stacked_chart_payload = {
        "labels": periods_payload["enam"]["labels"] or ["Jun", "Jul", "Agu", "Sep", "Okt", "Nov"],
        "items": by_item_6m,
        "total_in": total_in_all,
        "total_out": total_out_all,
        "periods": periods_payload,
    }

    # Data Bento Grid Dashboard (Total Stok Tersedia, Kapasitas Palet, OTD Ringkas)
    from master.models import Pallet

    total_available_qty = sum(int(r.available or 0) for r in per_material)
    materials_in_stock = sum(1 for r in per_material if int(r.available or 0) > 0)
    sorted_materials = sorted(per_material, key=lambda r: int(r.available or 0), reverse=True)
    top_materials = sorted_materials[:3]

    total_pallets = Pallet.objects.filter(is_active=True).count()
    used_pallets = (
        StockBox.objects.filter(status__in=stock.PHYSICAL, pallet__isnull=False, pallet__is_active=True)
        .values("pallet_id")
        .distinct()
        .count()
    )
    empty_pallets = max(0, total_pallets - used_pallets)
    pallet_used_pct = min(100, int(round((used_pallets / total_pallets) * 100))) if total_pallets > 0 else 0
    arc_len = 235.62
    pallet_arc_offset = round(arc_len * (1 - pallet_used_pct / 100), 2)

    otd_data = snapshot.get("otd", {})
    sup_perf = otd_data.get("suppliers_perf", [])
    otd_tot = sum(int(sp.get("evaluated") or 0) for sp in sup_perf)
    otd_ok = sum(int(sp.get("ontime") or 0) for sp in sup_perf)
    otd_pct = int(round((otd_ok / otd_tot) * 100)) if otd_tot > 0 else None

    _sup_palette = ["#EC6426", "#F8A91F", "#A4C639", "#3451A3", "#7A553A", "#2D7766"]
    # Tampilkan SEMUA supplier dari Master: yang sudah terevaluasi di depan (urut skor terendah -> tertinggi agar yang terlambat langsung terlihat),
    # diikuti supplier yang belum punya realisasi jadwal (ditandai "—").
    _all_sups_sorted = sorted(
        sup_perf,
        key=lambda sp: (
            0 if sp.get("pct") is not None else 1,
            float(sp.get("pct") or 0),
            (sp.get("name") or "").lower(),
        ),
    )
    otd_chart_suppliers = []
    for idx, sp in enumerate(_all_sups_sorted):
        raw_name = (sp.get("name") or "").strip()
        short = raw_name.replace(", PT", "").replace(",PT", "").replace(", CV", "").replace(",CV", "").replace("PT. ", "").replace("PT ", "").replace("CV. ", "").replace("CV ", "").strip()
        parts = short.split()
        short_label = " ".join(parts[:2]) if len(parts) > 2 else (short or raw_name)
        has_eval = sp.get("pct") is not None
        pct_int = int(round(float(sp.get("pct") or 0))) if has_eval else None
        otd_chart_suppliers.append({
            "name": raw_name,
            "short_name": short_label.title() if short_label.isupper() else short_label,
            "has_eval": has_eval,
            "pct_int": pct_int,
            "bar_pct": max(10, pct_int) if has_eval else 0,
            "ontime": int(sp.get("ontime") or 0),
            "evaluated": int(sp.get("evaluated") or 0),
            "late": int(sp.get("late") or 0),
            "color": _sup_palette[idx % len(_sup_palette)],
        })

    bento = {
        "total_available_qty": total_available_qty,
        "total_materials": len(per_material),
        "materials_in_stock": materials_in_stock,
        "top_materials": [
            {"name": r.material.name, "available": int(r.available or 0), "uom": r.material.uom}
            for r in top_materials
        ],
        "all_materials": [
            {"name": r.material.name, "available": int(r.available or 0), "uom": r.material.uom}
            for r in sorted_materials
        ],
        "total_pallets": total_pallets,
        "used_pallets": used_pallets,
        "empty_pallets": empty_pallets,
        "pallet_used_pct": pallet_used_pct,
        "pallet_arc_offset": pallet_arc_offset,
        "otd_pct": otd_pct,
        "otd_top_suppliers": [sp for sp in sup_perf if sp.get("pct") is not None][:3],
        "otd_chart_suppliers": otd_chart_suppliers,
    }

    if user.role == "qc":
        from qc.models import QcInspection, SampleHandover, SampleReturn
        from qc.sample import SAMPLEABLE

        sampled_ids = set(SampleHandover.objects.values_list("receipt_id", flat=True))
        waiting_sampling = sum(
            1
            for r in Receipt.objects.filter(status__in=SAMPLEABLE, qc_inspections__isnull=True)
            .exclude(id__in=sampled_ids)
            .select_related("material")
            if r.material and r.material.requires_qc
        )
        waiting_qc = Receipt.objects.filter(status="menunggu_qc").count()
        waiting_approval = Receipt.objects.filter(status="menunggu_approval").count()
        sample_pending = SampleHandover.objects.filter(status="dikirim").count()
        ready_inspect = (
            SampleHandover.objects.filter(receipt__qc_inspections__isnull=True).count()
            + SampleReturn.objects.filter(status="menunggu").count()
        )
        sample_received = SampleHandover.objects.filter(status="diterima").count()
        sample_discrepancy = SampleHandover.objects.filter(status="selisih").count()
        sample_total = SampleHandover.objects.count()
        qc_history_total = QcInspection.objects.count() or sample_total
        sample_month = SampleHandover.objects.filter(created_at__year=today.year, created_at__month=today.month).count()
        return render(request, "dashboard/qc_home.html", {
            "qc_home": {
                "waiting_sampling": waiting_sampling,
                "waiting_qc": waiting_qc,
                "waiting_approval": waiting_approval,
                "ready_inspect": ready_inspect,
                "sample_pending": sample_pending,
                "sample_received": sample_received,
                "sample_discrepancy": sample_discrepancy,
                "sample_total": sample_total,
                "qc_history_total": qc_history_total,
                "sample_month": sample_month,
            },
            "role_tasks": _role_tasks(user, today, per_material),
            "poll_seconds": settings.WMS_DASHBOARD_POLL_SECONDS,
            "today_date": today,
        })

    if user.role == "produksi":
        from outbound.models import Handover

        req_active = ProductionRequest.objects.filter(
            status__in=("diajukan", "diproses", "double_check", "siap_dikirim")
        ).count()
        req_shipped = ProductionRequest.objects.filter(status="dikirim").count()
        handover_total = Handover.objects.count()
        return render(request, "dashboard/produksi_home.html", {
            "prod_home": {
                "req_active": req_active,
                "req_shipped": req_shipped,
                "handover_total": handover_total,
            },
            "role_tasks": _role_tasks(user, today, per_material),
            "poll_seconds": settings.WMS_DASHBOARD_POLL_SECONDS,
            "today_date": today,
        })

    ctx = {
        "snapshot": snapshot,  # data awal dashboard realtime
        "poll_seconds": settings.WMS_DASHBOARD_POLL_SECONDS,
        "per_material": per_material,
        "bento": bento,
        "chart": chart_data,
        "chart_items": by_item_6m,
        "stacked_chart_json": json.dumps(stacked_chart_payload),
        "total_in_6m": total_in_all,
        "total_out_6m": total_out_all,
        "tomorrow": InboundSchedule.objects.select_related("supplier", "material").filter(status="dijadwalkan", expected_date=today + datetime.timedelta(days=1)),
        "today_date": today,
        "my_requests": ProductionRequest.objects.all().order_by("-created_at")[:5] if user.role == "produksi" else [],
        "alerts": _role_alerts(user),
        "calendar": _arrival_calendar(request, today),
        "otd": otd_data,
        "po_progress": snapshot.get("po_progress") or realtime.po_progress_summary(),
        "doi": snapshot.get("doi", {}),
        "dash_perms": dash_perms,
        "role_kpis": _role_kpis(user, today),
        "role_meta": _role_meta(user),
        "role_tasks": _role_tasks(user, today, per_material),
        "is_superadmin": user.role == "kepala",
        "is_management": user.role in ("kepala", "spv"),
    }
    return render(request, "dashboard/index.html", ctx)


@roles()
def dashboard_data(request):
    """JSON dashboard realtime. ?v=<versi terakhir> -> {"changed": false} bila belum ada perubahan data."""
    data = realtime.cached_snapshot()
    tasks_payload = _role_tasks(request.user, utils.today(), stock.per_material())
    if request.GET.get("v") == data["v"] and request.GET.get("tasks") != "1":
        body = {"changed": False, "v": data["v"], "generated": data["generated"], "role_tasks": tasks_payload}
    else:
        body = {"changed": True, **data, "role_tasks": tasks_payload}
    resp = JsonResponse(body)
    resp["Cache-Control"] = "no-store"
    return resp


@roles()
def dashboard_3d(request):
    """Alihkan ke dashboard utama karena monitoring sudah terintegrasi langsung."""
    from django.shortcuts import redirect
    return redirect("dashboard")


@roles()
def lookup_box(request):
    """Barcode muatan -> status dan isi saat ini (JSON untuk komponen scanner)."""
    code = request.GET.get("code", "").strip()
    box = (
        StockBox.objects.select_related("material", "pallet", "receipt")
        .filter(Q(barcode=code) | Q(barcode__startswith=f"{code}-") | Q(receipt__receipt_no=code))
        .first()
    )
    if not box:
        return JsonResponse({"ok": False, "message": f"Muatan {code} tidak terdaftar."}, status=404)
    qty = f"{box.qty:,}".replace(",", ".")
    return JsonResponse({
        "ok": True,
        "barcode": box.barcode,
        "status": box.status,
        "box_id": box.id,
        "raw_qty": box.qty,
        "batch_no": box.batch_no,
        "material_name": box.material.name,
        "material_code": box.material.code,
        "uom": box.material.uom,
        "pallet_barcode": box.pallet.barcode if box.pallet else "",
        "receipt_no": (box.receipt.delivery_note_no or box.receipt.receipt_no) if box.receipt else "",
        "delivery_note_no": box.receipt.delivery_note_no if box.receipt else "",
        "raw_receipt_no": box.receipt.receipt_no if box.receipt else "",
        "receipt_id": box.receipt_id,
        "message": f"Muatan {box.barcode}: {box.material.name} · batch {box.batch_no} · {qty} {box.material.uom} · {box.status}"
                   + (f" · palet {box.pallet.barcode}" if box.pallet_id else ""),
    })


@roles()
def lookup_pallet(request):
    """Barcode palet -> status dan isi saat ini (JSON untuk komponen scanner)."""
    from master.models import Pallet

    code = request.GET.get("code", "").strip()
    pallet = Pallet.objects.filter(barcode=code).first()
    if not pallet:
        return JsonResponse({"ok": False, "message": f"Palet {code} tidak terdaftar."}, status=404)
    if not pallet.is_active:
        return JsonResponse({"ok": False, "message": f"Palet {pallet.barcode} dinonaktifkan."}, status=422)
    boxes = list(pallet.active_boxes().select_related("material"))
    if boxes:
        first_box = boxes[0]
        if first_box.material.allows_multi_box_pallet and len(boxes) < first_box.material.max_boxes_per_pallet:
            text = (
                f"Palet {pallet.barcode}: terisi {len(boxes)}/{first_box.material.max_boxes_per_pallet} bal "
                f"({first_box.material.name}, Batch {first_box.batch_no or '-'}). "
                f"Masih bisa menampung {first_box.material.max_boxes_per_pallet - len(boxes)} bal lagi."
            )
        else:
            names = ", ".join(sorted({b.material.name for b in boxes}))
            text = f"Palet {pallet.barcode}: sudah terikat dengan {len(boxes)} muatan ({names}). Tidak bisa digunakan sampai muatan dikirim ke produksi."
    else:
        text = f"Palet {pallet.barcode}: kosong, siap dipakai"
    return JsonResponse({"ok": True, "barcode": pallet.barcode, "boxes": len(boxes), "message": text})


def error_403(request, exception=None):
    return render(request, "errors/abort.html", {"status": 403, "message": "Anda tidak memiliki akses ke halaman ini."}, status=403)


def error_404(request, exception=None):
    return render(request, "errors/abort.html", {"status": 404, "message": "Halaman tidak ditemukan."}, status=404)


def csrf_failure(request, reason=""):
    """Tangani token CSRF kedaluwarsa/usang secara ramah tanpa halaman 403 teknis."""
    if request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in (request.headers.get("accept") or ""):
        return JsonResponse(
            {"ok": False, "message": "Sesi halaman diperbarui. Silakan muat ulang halaman dan coba lagi."},
            status=403,
        )
    from django.contrib import messages
    from django.shortcuts import redirect
    from django.utils.http import url_has_allowed_host_and_scheme

    messages.warning(request, "Sesi halaman sudah diperbarui. Silakan ulangi aksi Anda.")
    ref = request.META.get("HTTP_REFERER", "")
    if ref and url_has_allowed_host_and_scheme(ref, allowed_hosts={request.get_host()}):
        return redirect(ref)
    return redirect("dashboard" if getattr(request.user, "is_authenticated", False) else "login")


@roles("gudang", "kepala", "spv")
@require_POST
def gsheets_sync(request):
    """Sinkronkan seluruh 3 sheet (Outstanding, Barang Masuk, Barang Keluar) ke Google Sheets."""
    import requests as http_requests
    from core import gsheets

    if not gsheets.is_configured():
        return JsonResponse(
            {"ok": False, "error": "GSHEETS_WEBHOOK_URL belum diisi di .env."},
            status=400,
        )

    try:
        results = gsheets.sync_all()
        failed = [r for r in results if not r.get("ok")]
        if failed:
            err_detail = "; ".join(
                f"{r.get('sheet')}: {(r.get('response') or {}).get('error') or r.get('reason') or 'Error'}"
                for r in failed
            )
            return JsonResponse({"ok": False, "results": results, "error": f"Apps Script error: {err_detail}"}, status=502)
        summary = ", ".join(f"{r['sheet']}: {r['rows']}" for r in results if r.get("ok"))
        return JsonResponse({
            "ok": True,
            "results": results,
            "message": f"Sinkronisasi Google Sheets selesai ({summary}).",
        })
    except http_requests.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else 502
        if code == 401:
            msg = "Google Sheets menolak akses (401). Pastikan Apps Script sudah di-deploy ulang dengan 'Who has access: Anyone'."
        else:
            msg = f"Gagal mengirim ke Google Sheets (HTTP {code})."
        return JsonResponse({"ok": False, "error": msg}, status=502)
    except http_requests.RequestException:
        return JsonResponse(
            {"ok": False, "error": "Tidak dapat terhubung ke server Google Apps Script. Periksa koneksi internet."},
            status=503,
        )