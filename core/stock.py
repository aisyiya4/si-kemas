"""Pusat logika stok (port dari app/Support/Stock.php).

Semua angka stok dihitung dari tabel StockBox (muatan berbarcode) yang hanya berubah lewat
scan/transaksi, bukan diketik manual. Setiap perubahan qty wajib punya baris StockMovement.
"""
from types import SimpleNamespace

from django.db.models import F, Sum

from . import utils
from .context import current_request
from .exceptions import Abort
from .models import ActivityLog

NEAR_EXPIRY_DAYS = 30  # hari ambang "mendekati expired" (FEFO warning)
PHYSICAL = ["tersimpan", "dialokasikan"]  # status muatan yang dihitung sebagai stok fisik


def log(user, module: str, description: str):
    """Catat ke jejak audit berantai (alamat IP diambil dari request aktif)."""
    return ActivityLog.append(user, module, description, ip=utils.client_ip(current_request()))


def move(user, type_: str, material_id: int, qty: int, stock_box_id, reference, notes=None):
    from inventory.models import StockMovement

    # Pastikan pergerakan barang keluar (outbound) selalu bernilai negatif
    if type_ == "outbound" and qty > 0:
        qty = -qty
    elif type_ == "inbound" and qty < 0:
        qty = abs(qty)

    return StockMovement.objects.create(
        type=type_,
        material_id=material_id,
        stock_box_id=stock_box_id,
        qty=qty,
        reference=reference,
        notes=(notes[:255] if notes else None),
        user=user if getattr(user, "is_authenticated", False) else None,
    )


def number(prefix: str, model) -> str:
    """Nomor dokumen harian: PREFIX/yymmdd/NNN (urut berdasarkan jumlah data yang dibuat hari ini)."""
    count = model.objects.filter(created_at__date=utils.today()).count() + 1
    return f"{prefix}/{utils.today():%y%m%d}/{count:03d}"


def receipt_number(date=None, delivery_note_no=None) -> str:
    """Mengembalikan nomor penerimaan barang (menggunakan Nomor Surat Jalan).
    Jika delivery_note_no diberikan, gunakan nomor surat jalan tersebut.
    Jika nomor tersebut sudah pernah ada di database, tambahkan suffix unik (-1, -2, dst).
    Jika tidak ada Surat Jalan, gunakan format surat jalan fallback: SJ-YYMMDD-NN.
    """
    from inbound.models import Receipt

    if delivery_note_no:
        clean = str(delivery_note_no).strip().upper()
        if clean:
            if not Receipt.objects.filter(receipt_no=clean).exists():
                return clean
            suffix = 1
            while Receipt.objects.filter(receipt_no=f"{clean}-{suffix}").exists():
                suffix += 1
            return f"{clean}-{suffix}"

    today = date or utils.today()
    prefix = f"SJ-{today:%y%m%d}-"
    last = (
        Receipt.objects.filter(receipt_no__startswith=prefix)
        .order_by("-receipt_no")
        .values_list("receipt_no", flat=True)
        .first()
    )
    if last:
        try:
            seq = int(last.split("-")[-1]) + 1
        except (IndexError, ValueError):
            seq = Receipt.objects.filter(receipt_no__startswith=prefix).count() + 1
    else:
        seq = 1
    return f"{prefix}{seq:02d}"


# ------------------------------------------------------------------ freeze opname
def frozen() -> bool:
    from inventory.models import StockOpname

    return StockOpname.objects.filter(status__in=["freeze", "menunggu_approval"]).exists()


def assert_not_frozen() -> None:
    if frozen():
        raise Abort(423, "Stok sedang dibekukan karena stok opname berjalan. Transaksi masuk/keluar dijeda.")


# ------------------------------------------------------------------ statistik
def allocated_qty(stock_box_id: int) -> int:
    """Jumlah yang sudah dialokasikan tetapi belum diserahkan, per muatan."""
    from outbound.models import Allocation

    return int(Allocation.objects.filter(stock_box_id=stock_box_id, status__in=["dialokasikan", "terverifikasi"]).aggregate(s=Sum("qty"))["s"] or 0)


def per_material():
    """Stok per material: fisik, dialokasikan, expired, karantina, tersedia."""
    from inbound.models import StockBox
    from master.models import (
        OLD_DEMO_MATERIAL_CODES,
        OLD_DEMO_MATERIAL_NAMES,
        Material,
    )
    from outbound.models import Allocation

    qs = Material.objects.select_related("category").order_by("name")
    if qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES).exists():
        qs = qs.exclude(code__in=OLD_DEMO_MATERIAL_CODES).exclude(name__in=OLD_DEMO_MATERIAL_NAMES)
    materials = list(qs)
    by_material = {}
    for box in StockBox.objects.filter(status__in=PHYSICAL):
        by_material.setdefault(box.material_id, []).append(box)

    allocated = {
        r["stock_box__material_id"]: r["q"]
        for r in Allocation.objects.filter(status__in=["dialokasikan", "terverifikasi"]).values("stock_box__material_id").annotate(q=Sum("qty"))
    }
    quarantine = {
        r["material_id"]: r["q"]
        for r in StockBox.objects.filter(receipt__status__in=["rejected", "retur"]).values("material_id").annotate(q=Sum("qty"))
    }
    pending = {
        r["material_id"]: r["q"]
        for r in StockBox.objects.filter(receipt__status__in=["menunggu_qc", "menunggu_approval"]).values("material_id").annotate(q=Sum("qty"))
    }
    from django.db.models import Case, When
    from qc.models import SampleHandover, SampleReturn

    qc_taken = {
        r["receipt__material_id"]: int(r["q"] or 0)
        for r in SampleHandover.objects.filter(status="diterima")
        .values("receipt__material_id")
        .annotate(q=Sum(Case(When(received_qty__gt=0, then="received_qty"), default="sent_qty")))
    }
    qc_returned = {
        r["receipt__material_id"]: int(r["q"] or 0)
        for r in SampleReturn.objects.filter(status="disetujui")
        .values("receipt__material_id")
        .annotate(q=Sum("return_qty"))
    }

    today = utils.today()
    rows = []
    for m in materials:
        boxes = by_material.get(m.id, [])
        physical = sum(b.qty for b in boxes)
        expired = 0
        alloc = int(allocated.get(m.id, 0) or 0)
        qc_held = max(0, qc_taken.get(m.id, 0) - qc_returned.get(m.id, 0))
        rows.append(
            SimpleNamespace(
                material=m,
                physical=int(physical),
                allocated=alloc,
                expired=int(expired),
                quarantine=int(quarantine.get(m.id, 0) or 0),
                pending=int(pending.get(m.id, 0) or 0),
                qc_samples=qc_held,
                # Stok tersedia = fisik - dialokasikan - expired
                available=max(0, int(physical) - alloc - int(expired)),
            )
        )
    return rows


def available(material_id: int) -> int:
    for r in per_material():
        if r.material.id == material_id:
            return r.available
    return 0


def recommend(material_id: int, needed: int, method: str):
    """Rekomendasi alokasi FIFO untuk satu item permintaan.
    Hanya muatan Tersimpan yang masih punya sisa bebas.

    Mengembalikan list of {"box": StockBox, "qty": int}.
    """
    from inbound.models import StockBox

    qs = (
        StockBox.objects
        .filter(material_id=material_id, status="tersimpan", qty__gt=0)
        .order_by("received_date", "id")
    )

    picked = []
    for box in qs:
        if needed <= 0:
            break
        free = box.qty - allocated_qty(box.id)
        if free <= 0:
            continue
        take = min(free, needed)

        # Aturan Bersih Palet: Jika sisa di palet <= 5 pcs (misal sisa sampel),
        # ikutkan sisa tersebut ke alokasi agar palet langsung bersih (0 pcs)
        rem = free - take
        if 0 < rem <= 5:
            take = free

        picked.append({"box": box, "qty": take})
        needed = max(0, needed - take)
    return picked


def expiring_boxes(days: int = NEAR_EXPIRY_DAYS):
    """Bahan kemas tidak memakai tanggal kedaluwarsa (FIFO berdasarkan tanggal terima)."""
    return []


def release_if_empty(box) -> None:
    """Tandai muatan habis bila isinya sudah nol dan bersihkan ikatan palet/lokasi."""
    if box.qty <= 0:
        box.qty = 0
        changed = False
        update_fields = ["qty", "updated_at"]
        if box.status != "habis":
            box.status = "habis"
            update_fields.append("status")
            changed = True
        pallet = box.pallet
        if box.pallet_id is not None:
            box.pallet = None
            update_fields.append("pallet")
            changed = True
        if box.location_id is not None:
            box.location = None
            update_fields.append("location")
            changed = True

        if changed or len(update_fields) > 2:
            box.save(update_fields=update_fields)

        if pallet and pallet.is_empty:
            if pallet.location_id is not None:
                pallet.location = None
                pallet.save(update_fields=["location", "updated_at"])
