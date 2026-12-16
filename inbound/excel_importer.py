"""Shared importer Excel Stok & Penerimaan Gudang (.xls) -> Receipt + StockBox + StockMovement.

Mendukung file dengan format sheet 'DATA KEMAS PACKING' maupun sheet standar berkolom:
Tgl Kedatangan, Nama Barang, Status, No PO, No Surat Jalan, Suplier, No. Batch,
Plat Nomor, Pallet, Jumlah Barang, Satuan, (opsional: Sisa Saldo).
Dilengkapi anti-duplikasi berdasarkan kombinasi (Material, No PO, No Surat Jalan).
"""

from __future__ import annotations

import collections
import datetime
from pathlib import Path
from typing import Any

import xlrd
from django.db import transaction

from accounts.models import User
from core import stock, utils
from inbound.connect_services import match_material, match_supplier
from inbound.models import Receipt, StockBox
from inbound.views import plan_receipt_boxes
from master.models import Location, Material, Pallet, Supplier
from qc.models import SupplierReturn

ITEM_CODE_MAP = {
    "karton": "00K.KTKIN.X0000002XX",
    "plastik": "00K.PLKIN.X0000004XX",
    "isolasi": "00K.UMTPU.X0000014XX",
    "kabelties": "00K.UMCTI.X0000002XX",
}


def _norm_header(val: Any) -> str:
    return "".join(ch for ch in str(val or "").lower() if ch.isalnum())


def _excel_date(wb, val: Any) -> datetime.date:
    if isinstance(val, (int, float)) and val > 1000:
        try:
            y, m, d, *_ = xlrd.xldate_as_tuple(val, wb.datemode)
            return datetime.date(y, m, d)
        except Exception:
            pass
    s = str(val or "").strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d/%m/%y", "%d.%m.%y", "%d-%b-%y", "%d-%b-%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return utils.today()


def _detect_layout(sh) -> tuple[int, dict[str, int]]:
    """Deteksi baris header dan indeks kolom dari sheet Excel secara otomatis."""
    aliases = {
        "tglkedatangan": "date",
        "tanggalkedatangan": "date",
        "tanggal": "date",
        "namabarang": "item",
        "barang": "item",
        "status": "status",
        "nopo": "po",
        "nosuratjalan": "sj",
        "suratjalan": "sj",
        "suplier": "supplier",
        "supplier": "supplier",
        "nobatch": "batch",
        "batch": "batch",
        "platnomor": "plate",
        "nopol": "plate",
        "jumlahbarang": "qty",
        "jumlah": "qty",
        "sisasaldo": "sisa",
        "saldo": "sisa",
    }
    scan_limit = min(sh.nrows, 12)
    for r in range(scan_limit):
        col_map: dict[str, int] = {}
        for c in range(sh.ncols):
            key = aliases.get(_norm_header(sh.cell_value(r, c)))
            if key and key not in col_map:
                col_map[key] = c
        if "item" in col_map and ("sj" in col_map or "po" in col_map):
            return r + 1, col_map

    # Fallback tata letak bawaan sheet DATA KEMAS PACKING
    return 4, {
        "date": 0,
        "item": 1,
        "status": 2,
        "po": 3,
        "sj": 4,
        "supplier": 5,
        "batch": 6,
        "plate": 7,
        "qty": 9,
        "sisa": 15,
    }


def _open_workbook(source: Any):
    if isinstance(source, (str, Path)):
        return xlrd.open_workbook(str(source), on_demand=True)
    raw = source.read()
    if not raw:
        raise ValueError("File Excel kosong.")
    return xlrd.open_workbook(file_contents=raw)


def import_gudang_excel(
    source: Any,
    user=None,
    dry_run: bool = False,
    location_code: str = "AREA 1",
    hold_resolved_date: str = "2026-12-01",
) -> dict[str, Any]:
    """Baca file .xls stok gudang dan simpan ke Receipt + StockBox + StockMovement dengan cek anti-duplikasi."""
    hold_resolved_dt = datetime.datetime.strptime(hold_resolved_date, "%Y-%m-%d").replace(hour=10, minute=0)
    wb = _open_workbook(source)
    sh = wb.sheet_by_name("DATA KEMAS PACKING") if "DATA KEMAS PACKING" in wb.sheet_names() else wb.sheet_by_index(0)

    start_row, col_map = _detect_layout(sh)
    has_sisa_col = "sisa" in col_map and col_map["sisa"] < sh.ncols

    materials = list(Material.objects.all())
    materials_by_code = {m.code: m for m in materials}
    suppliers = list(Supplier.objects.all())
    default_loc = Location.objects.filter(code__iexact=(location_code or "AREA 1").strip()).first() or Location.objects.first()
    actor = user if (user and getattr(user, "is_authenticated", False)) else (
        User.objects.filter(role="kepala").order_by("id").first() or User.objects.first()
    )

    # Indeks anti-duplikasi dari database: (material_id, po_number_upper, sj_upper)
    existing_keys = {
        (
            r["material_id"],
            (r["po_number"] or "").strip().upper(),
            (r["delivery_note_no"] or "").strip().upper(),
        )
        for r in Receipt.objects.values("material_id", "po_number", "delivery_note_no")
    }

    groups = collections.OrderedDict()
    errors: list[str] = []
    skipped_habis = 0
    skipped_duplicates = 0
    skipped_retur = 0
    hold_total = 0

    for r in range(start_row, sh.nrows):
        item_raw = str(sh.cell_value(r, col_map["item"])).strip() if "item" in col_map else ""
        if not item_raw:
            continue

        qty_col = col_map["sisa"] if has_sisa_col else col_map.get("qty", 9)
        try:
            qty_val = int(round(float(sh.cell_value(r, qty_col) or 0)))
        except Exception:
            qty_val = 0

        st = str(sh.cell_value(r, col_map.get("status", 2))).strip().upper() if "status" in col_map else "OK"
        if qty_val <= 0 or st == "HABIS":
            skipped_habis += 1
            continue
        if st == "RETUR":
            skipped_retur += 1
            continue

        mat_code = ITEM_CODE_MAP.get(item_raw.lower())
        mat = materials_by_code.get(mat_code) if mat_code else match_material(item_raw, item_raw, materials=materials)
        if not mat:
            errors.append(f"Baris {r + 1}: Item tidak dikenal '{item_raw}'")
            continue

        sup_raw = str(sh.cell_value(r, col_map.get("supplier", 5))).strip() if "supplier" in col_map else ""
        sup = match_supplier(sup_raw, suppliers=suppliers)
        if not sup:
            errors.append(f"Baris {r + 1}: Supplier tidak dikenal '{sup_raw}'")
            continue

        po = (str(sh.cell_value(r, col_map["po"])).strip() if "po" in col_map else "") or "-"
        sj = (str(sh.cell_value(r, col_map["sj"])).strip() if "sj" in col_map else "") or f"MIG-{r + 1}"
        batch = str(sh.cell_value(r, col_map["batch"])).strip().upper() if "batch" in col_map else ""
        if not mat.uses_batch:
            batch = "-"
        elif not batch:
            batch = f"BATCH-{sj}"
        plate = (str(sh.cell_value(r, col_map["plate"])).strip()[:20]) if "plate" in col_map else ""
        rdate = _excel_date(wb, sh.cell_value(r, col_map["date"])) if "date" in col_map else utils.today()

        dup_key = (mat.id, po.upper(), sj.upper())
        if dup_key in existing_keys:
            if dup_key not in groups:
                skipped_duplicates += 1
            continue

        if st == "HOLD":
            hold_total += qty_val

        gkey = (mat.code, po.upper(), sj.upper())
        if gkey not in groups:
            groups[gkey] = {
                "mat": mat,
                "sup": sup,
                "po": po,
                "sj": sj,
                "plate": plate,
                "date": rdate,
                "batches": collections.defaultdict(int),
                "hold_qty": 0,
            }
        groups[gkey]["batches"][batch] += qty_val
        if st == "HOLD":
            groups[gkey]["hold_qty"] += qty_val
        if rdate < groups[gkey]["date"]:
            groups[gkey]["date"] = rdate

    if wb.sheet_loaded(sh.name):
        wb.unload_sheet(sh.name)

    summary_by_mat = collections.defaultdict(lambda: {"sj": 0, "qty": 0, "boxes": 0, "pallets_needed": 0})
    planned_docs = []
    for g in groups.values():
        mat = g["mat"]
        cap = mat.default_box_capacity or 150
        clean_batches = [(b_no, qty, cap) for b_no, qty in g["batches"].items() if qty > 0]
        plans = plan_receipt_boxes(clean_batches, cap, combine_residuals=True)
        total_qty = sum(qty for _, qty, _ in clean_batches)
        pallets_needed = 0
        if mat.uses_pallet:
            max_per_pal = mat.max_boxes_per_pallet or 1
            pallets_needed = (len(plans) + max_per_pal - 1) // max_per_pal

        planned_docs.append({**g, "plans": plans, "total_qty": total_qty, "cap": cap, "pallets_needed": pallets_needed})
        s = summary_by_mat[mat.name]
        s["sj"] += 1
        s["qty"] += total_qty
        s["boxes"] += len(plans)
        s["pallets_needed"] += pallets_needed

    created_boxes = 0
    pal_cursor = 0
    if not dry_run and not errors and planned_docs:
        avail_pallets = list(Pallet.objects.filter(location__isnull=True).order_by("id"))
        with transaction.atomic():
            for doc in planned_docs:
                mat = doc["mat"]
                plans = doc["plans"]
                unique_batches = list(doc["batches"].keys())
                receipt_batch = unique_batches[0] if len(unique_batches) == 1 else "MULTI-BATCH"
                receipt_no = stock.receipt_number(date=doc["date"], delivery_note_no=doc["sj"])

                receipt = Receipt.objects.create(
                    receipt_no=receipt_no,
                    delivery_note_no=doc["sj"][:50],
                    supplier=doc["sup"],
                    material=mat,
                    po_number=doc["po"][:50],
                    batch_no=receipt_batch[:255],
                    vehicle_plate=doc["plate"] or None,
                    receipt_date=doc["date"],
                    total_qty=doc["total_qty"],
                    qty_per_box=doc["cap"],
                    boxes_needed=len(plans),
                    status="tersimpan",
                    received_by=actor,
                    checklist_approved_by=actor,
                    checklist_approved_at=utils.now(),
                    checklist_approval_status="disetujui",
                    chk_visual_condition=True,
                    chk_no_contamination=True,
                    chk_qty_matches_sj=True,
                    chk_type_matches_sj=True,
                    chk_doc_delivery_note=True,
                    chk_doc_coa=True,
                    chk_box_logo=True,
                )

                max_per_pal = mat.max_boxes_per_pallet or 1
                current_pallet = None
                boxes_on_current = 0

                for idx, p in enumerate(plans, start=1):
                    box_pallet = None
                    box_loc = None
                    if mat.uses_pallet:
                        if current_pallet is None or boxes_on_current >= max_per_pal:
                            if pal_cursor < len(avail_pallets):
                                current_pallet = avail_pallets[pal_cursor]
                                pal_cursor += 1
                                current_pallet.location = default_loc
                                current_pallet.save(update_fields=["location"])
                                boxes_on_current = 0
                            else:
                                current_pallet = None
                        box_pallet = current_pallet
                        boxes_on_current += 1
                    else:
                        box_loc = default_loc

                    box = StockBox.objects.create(
                        receipt=receipt,
                        material=mat,
                        batch_no=p["batch_no"],
                        qty=p["qty"],
                        received_date=doc["date"],
                        status="tersimpan",
                        stored_at=utils.now(),
                        pallet=box_pallet,
                        location=box_loc,
                        barcode=StockBox.make_barcode(receipt.receipt_no, idx, date=doc["date"]),
                    )
                    stock.move(
                        actor,
                        "inbound",
                        mat.id,
                        box.qty,
                        box.id,
                        receipt.receipt_no,
                        f"Impor Excel Stok Gudang (SJ {doc['sj']})",
                    )
                    created_boxes += 1

                if doc["hold_qty"] > 0:
                    SupplierReturn.objects.create(
                        receipt=receipt,
                        qty=doc["hold_qty"],
                        reason="HOLD (EXCEL) - SUDAH DIKEMBALIKAN / TUKAR GULING",
                        status="tukar_guling",
                        returned_at=hold_resolved_dt,
                    )

            stock.log(
                actor,
                "Inbound",
                f"Impor Excel Stok Gudang: {len(planned_docs)} dokumen SJ, {created_boxes} muatan, {pal_cursor} palet di {default_loc.code if default_loc else '-'}.",
            )

    return {
        "created_docs": len(planned_docs) if not dry_run and not errors else 0,
        "planned_docs": len(planned_docs),
        "created_boxes": created_boxes if not dry_run and not errors else sum(len(d["plans"]) for d in planned_docs),
        "pallets_used": pal_cursor if not dry_run and not errors else sum(d["pallets_needed"] for d in planned_docs),
        "skipped_habis": skipped_habis,
        "skipped_duplicates": skipped_duplicates,
        "skipped_retur": skipped_retur,
        "hold_total": hold_total,
        "location": default_loc.code if default_loc else "-",
        "errors": errors,
        "by_material": dict(summary_by_mat),
    }
