"""Modul sinkronisasi otomatis SI-KEMAS -> Google Sheets (Apps Script Web App).

Mengirim 3 sheet terhubung ke Google Sheets via POST JSON:
1. Outstanding  (PO Oracle + jadwal kedatangan aktif)
2. Barang Masuk (dokumen penerimaan Receipt)
3. Barang Keluar (serah terima keluar ke produksi HandoverLine)
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

SHEET_OUTSTANDING = "Outstanding"
SHEET_BARANG_MASUK = "Barang Masuk"
SHEET_BARANG_KELUAR = "Barang Keluar"
ALL_SHEETS = (SHEET_OUTSTANDING, SHEET_BARANG_MASUK, SHEET_BARANG_KELUAR)

_LOCK = threading.Lock()
_TIMERS: dict[str, threading.Timer] = {}


def is_configured() -> bool:
    return bool(getattr(settings, "GSHEETS_WEBHOOK_URL", "").strip())


def _fmt_date(val) -> str:
    if not val:
        return ""
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    return str(val)


def _fmt_dt(val) -> str:
    if not val:
        return ""
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d %H:%M")
    return str(val)


def build_outstanding_rows() -> list[list[Any]]:
    """Bangun tabel sheet Outstanding (Jadwal aktif + PO ERP Oracle yang belum dijadwalkan)."""
    from inbound.models import InboundSchedule

    headers = [
        "poNumber", "lineNumber", "poDate", "supplierName",
        "itemCode", "itemDescription", "orderedQuantity",
        "receivedQuantity", "outstandingQuantity", "Jadwal Datang", "Status",
    ]
    rows: list[list[Any]] = [headers]

    # Coba tarik live data Oracle dari cache / API (jika offline, tetap lanjut pakai data DB)
    erp_by_key: dict[tuple[Any, Any], dict[str, Any]] = {}
    erp_unscheduled: list[dict[str, Any]] = []
    try:
        from inbound import connect_services

        erp_res = connect_services.get_outstanding_pos(force_refresh=False)
        for it in erp_res.get("items") or []:
            key = (it.get("poHeaderId"), it.get("lineNumber"))
            erp_by_key[key] = it
            if not it.get("already_scheduled"):
                erp_unscheduled.append(it)
    except Exception:
        pass

    schedules = (
        InboundSchedule.objects.select_related("supplier", "material")
        .prefetch_related("receipts")
        .exclude(status="selesai")
        .order_by("expected_date", "id")
    )
    for sc in schedules:
        erp = erp_by_key.get((sc.po_header_id, sc.line_number), {})
        ordered = erp.get("orderedQuantity") if erp else sc.planned_qty
        received = erp.get("receivedQuantity") if erp else sc.total_received
        outstanding = erp.get("outstandingQuantity") if erp else sc.remaining_qty
        rows.append([
            sc.po_number or "",
            sc.line_number or "",
            _fmt_date(sc.po_date) or erp.get("poDate", ""),
            sc.supplier.name if sc.supplier_id else "",
            sc.material.code if sc.material_id else "",
            sc.material.name if sc.material_id else "",
            int(ordered or 0),
            int(received or 0),
            int(outstanding or 0),
            _fmt_date(sc.expected_date),
            sc.status_label,
        ])

    for it in erp_unscheduled:
        rows.append([
            it.get("poNumber") or "",
            it.get("lineNumber") or "",
            it.get("poDate") or "",
            it.get("supplierName") or "",
            it.get("itemCode") or "",
            it.get("itemDescription") or it.get("matched_material_name") or "",
            int(it.get("orderedQuantity") or 0),
            int(it.get("receivedQuantity") or 0),
            int(it.get("outstandingQuantity") or 0),
            "Belum Dijadwalkan",
            it.get("status") or "APPROVED",
        ])
    return rows


def _parse_inbound_notes(notes: str) -> tuple[str, str, str]:
    """Ekstrak (po, batch, supplier) dari notes 'Riwayat Excel (PO ...) · Batch ... · Supplier'."""
    po = ""
    batch = "-"
    supplier = ""
    txt = (notes or "").strip()
    if not txt:
        return po, batch, supplier
    parts = [p.strip() for p in txt.split("·")]
    if parts:
        p0 = parts[0]
        if "(PO " in p0 and ")" in p0:
            po = p0.split("(PO ", 1)[1].split(")", 1)[0].strip()
    for p in parts[1:]:
        if p.lower().startswith("batch "):
            batch = p[6:].strip() or "-"
        elif not supplier:
            supplier = p
    return po, batch, supplier


def _parse_outbound_notes(notes: str) -> tuple[str, str]:
    """Ekstrak (departemen, sj) dari notes 'Keluar ke DEPT (SJ ...)'."""
    dept = ""
    sj = ""
    txt = (notes or "").strip()
    if txt.lower().startswith("keluar ke "):
        rest = txt[10:].strip()
        if "(SJ " in rest and ")" in rest:
            dept = rest.split("(SJ ", 1)[0].strip()
            sj = rest.split("(SJ ", 1)[1].split(")", 1)[0].strip()
        else:
            dept = rest
    return dept, sj


def build_barang_masuk_rows() -> list[list[Any]]:
    """Bangun tabel sheet Barang Masuk dari Receipt aktif (pecah per batch jika multi-batch + info Tukar Guling) + riwayat historis Excel."""
    from collections import OrderedDict
    from django.db.models import Sum
    from core.templatetags.wms import status_label
    from inbound.models import Receipt
    from inventory.models import StockMovement
    from master.models import Material

    headers = [
        "Tgl Kedatangan", "No. PO", "No. Surat Jalan", "Supplier",
        "Kode Item", "Nama Barang", "No. Batch", "Qty Masuk",
        "Satuan", "Status", "Plat Nomor", "Petugas",
    ]
    rows: list[list[Any]] = [headers]
    migrated_refs = set(
        StockMovement.objects.filter(notes__startswith="Impor Excel").values_list("reference", flat=True)
    )
    receipts = (
        Receipt.objects.select_related("supplier", "material", "received_by")
        .prefetch_related("stock_boxes", "supplier_returns")
        .order_by("-receipt_date", "-id")
    )
    for r in receipts:
        base_status = status_label(r.status)
        returns = list(r.supplier_returns.all())
        tg_qty = sum(int(sr.qty or 0) for sr in returns if sr.status == "tukar_guling")
        pending_ret_qty = sum(int(sr.qty or 0) for sr in returns if sr.status != "tukar_guling")
        if tg_qty > 0:
            st_display = f"{base_status} · Tukar Guling {tg_qty:,}".replace(",", ".")
        elif pending_ret_qty > 0:
            st_display = f"{base_status} · Retur {pending_ret_qty:,}".replace(",", ".")
        else:
            st_display = base_status

        batch_totals: OrderedDict[str, int] = OrderedDict()
        for b in r.stock_boxes.all():
            bno = (b.batch_no or "-").strip() or "-"
            batch_totals[bno] = batch_totals.get(bno, 0) + int(b.qty or 0)

        if len(batch_totals) > 1:
            batch_entries = list(batch_totals.items())
        else:
            single_batch = next(iter(batch_totals.keys()), r.batch_no or "-")
            batch_entries = [(single_batch, int(r.total_qty or 0))]

        petugas = "Migrasi Excel" if r.receipt_no in migrated_refs else (r.received_by.name if r.received_by_id else "")
        for batch_no, b_qty in batch_entries:
            rows.append([
                _fmt_date(r.receipt_date),
                r.po_number or "",
                r.delivery_note_no or r.receipt_no or "",
                r.supplier.name if r.supplier_id else "",
                r.material.code if r.material_id else "",
                r.material.name if r.material_id else "",
                batch_no,
                int(b_qty or 0),
                r.material.uom if r.material_id else "Pcs",
                st_display,
                r.vehicle_plate or "",
                petugas,
            ])

    # Gabungkan riwayat masuk historis (impor Excel HABIS yang tidak punya StockBox/Receipt aktif)
    mat_map = {m.id: m for m in Material.objects.all()}
    hist_in = (
        StockMovement.objects.filter(type="inbound", stock_box__isnull=True)
        .values("created_at", "reference", "material_id", "notes")
        .annotate(total=Sum("qty"))
        .order_by("-created_at")
    )
    for h in hist_in:
        mat = mat_map.get(h["material_id"])
        po, batch, supplier = _parse_inbound_notes(h["notes"])
        rows.append([
            _fmt_date(h["created_at"]),
            po,
            h["reference"] or "",
            supplier,
            mat.code if mat else "",
            mat.name if mat else "",
            batch,
            abs(int(h["total"] or 0)),
            mat.uom if mat else "Pcs",
            "Habis (Riwayat)",
            "",
            "Migrasi Excel",
        ])
    return rows


def build_barang_keluar_rows() -> list[list[Any]]:
    """Bangun tabel sheet Barang Keluar dari HandoverLine aktif + riwayat historis Excel."""
    from django.db.models import Sum
    from inventory.models import StockMovement
    from master.models import Material
    from outbound.models import HandoverLine

    headers = [
        "Waktu Keluar", "No. Permintaan", "No. Serah Terima", "Departemen",
        "Kode Item", "Nama Barang", "No. Batch", "Qty Keluar",
        "Satuan", "Barcode", "Diserahkan Oleh", "Diterima Oleh",
    ]
    rows: list[list[Any]] = [headers]
    lines = (
        HandoverLine.objects.select_related(
            "handover__request", "handover__sender", "handover__receiver", "material", "box"
        )
        .filter(handover__status__in=["dikirim", "selesai", "selisih", "selisih_selesai"])
        .order_by("-scanned_out_at", "-id")
    )
    for ln in lines:
        hv = ln.handover
        req = hv.request
        rows.append([
            _fmt_dt(ln.scanned_out_at or hv.sender_signed_at or ln.created_at),
            req.request_no if req else "",
            hv.number,
            req.department if req else "",
            ln.material.code if ln.material_id else "",
            ln.material.name if ln.material_id else "",
            ln.box.batch_no if ln.box_id else "-",
            int(ln.qty or 0),
            ln.material.uom if ln.material_id else "Pcs",
            ln.barcode,
            hv.sender_name or (hv.sender.name if hv.sender_id else ""),
            hv.receiver_name or (hv.receiver.name if hv.receiver_id else ""),
        ])

    # Gabungkan riwayat keluar historis (impor Excel HABIS)
    mat_map = {m.id: m for m in Material.objects.all()}
    hist_out = (
        StockMovement.objects.filter(type="outbound", stock_box__isnull=True)
        .values("created_at", "reference", "material_id", "notes")
        .annotate(total=Sum("qty"))
        .order_by("-created_at")
    )
    for h in hist_out:
        mat = mat_map.get(h["material_id"])
        dept, sj = _parse_outbound_notes(h["notes"])
        rows.append([
            _fmt_dt(h["created_at"]),
            h["reference"] or "",
            f"SJ {sj}" if sj else "-",
            dept or "-",
            mat.code if mat else "",
            mat.name if mat else "",
            "-",
            abs(int(h["total"] or 0)),
            mat.uom if mat else "Pcs",
            "-",
            "Migrasi Excel",
            dept or "-",
        ])
    return rows


_BUILDERS = {
    SHEET_OUTSTANDING: build_outstanding_rows,
    SHEET_BARANG_MASUK: build_barang_masuk_rows,
    SHEET_BARANG_KELUAR: build_barang_keluar_rows,
}


def build_sheet_rows(sheet_name: str) -> list[list[Any]]:
    builder = _BUILDERS.get(sheet_name)
    if not builder:
        raise ValueError(f"Nama sheet tidak dikenal: {sheet_name}")
    return builder()


def push_sheet(sheet_name: str) -> dict[str, Any]:
    """Kirim data 1 sheet ke Google Apps Script Web App secara sinkron."""
    url = getattr(settings, "GSHEETS_WEBHOOK_URL", "").strip()
    if not url:
        return {"ok": False, "skipped": True, "reason": "GSHEETS_WEBHOOK_URL belum diisi."}

    rows = build_sheet_rows(sheet_name)
    payload = {
        "token": getattr(settings, "GSHEETS_WEBHOOK_TOKEN", "").strip(),
        "sheet": sheet_name,
        "mode": "replace",
        "rows": rows,
    }
    resp = requests.post(url, json=payload, timeout=60)
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError:
        data = {"ok": True}
    return {"ok": bool(data.get("ok", True)), "sheet": sheet_name, "rows": len(rows) - 1, "response": data}


def sync_all() -> list[dict[str, Any]]:
    """Kirim semua sheet secara paralel agar waktu sinkronisasi jauh lebih cepat."""
    from concurrent.futures import ThreadPoolExecutor
    from django.db import close_old_connections

    def _task(name: str) -> dict[str, Any]:
        close_old_connections()
        try:
            return push_sheet(name)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=len(ALL_SHEETS)) as pool:
        return list(pool.map(_task, ALL_SHEETS))


def _run_bg(sheet_name: str) -> None:
    try:
        from django.db import close_old_connections

        close_old_connections()
        push_sheet(sheet_name)
    except Exception as exc:
        logger.warning("Gagal sinkron Google Sheets (%s): %s", sheet_name, exc)
    finally:
        with _LOCK:
            _TIMERS.pop(sheet_name, None)


def trigger_sync(*sheet_names: str, delay: float = 1.5) -> None:
    """Jadwalkan sinkron background dengan debounce agar transaksi massal tidak spam HTTP."""
    import sys

    if "test" in sys.argv or not is_configured():
        return
    targets = sheet_names or ALL_SHEETS
    with _LOCK:
        for name in targets:
            if name not in _BUILDERS:
                continue
            old = _TIMERS.pop(name, None)
            if old is not None:
                old.cancel()
            t = threading.Timer(delay, _run_bg, args=(name,))
            t.daemon = True
            _TIMERS[name] = t
            t.start()
