"""Serah terima SAMPEL (QC menentukan jumlah → Gudang menyerahkan) dengan tanda tangan & segel anti-manipulasi.

Urutan:
  1. QC membuka form untuk satu penerimaan, menentukan jumlah sampel per batch (``sample_form``),
     lalu menandatangani + konfirmasi password (``sample_store``): segel QC dibuat, Gudang diberi tahu.
  2. Gudang menyiapkan sampel sesuai jumlah yang diminta QC (``sample_receive`` menampilkan angkanya),
     lalu menandatangani + konfirmasi password (``sample_sign``) sebagai bukti penyerahan fisik: segel akhir dibuat.

Hanya QC yang mengisi kuantiti sampling; Gudang hanya menyerahkan fisik dan menandatangani.
Data sampel ini tidak mengubah stok; ia adalah bukti perpindahan tangan sampel sebelum pemeriksaan QC.

Catatan model: kolom ``sender_*`` dipakai untuk **QC (penentu jumlah)** dan ``receiver_*`` untuk
**Gudang (penyerah)**; ``qty_sent`` = jumlah yang diminta QC, ``qty_received`` = jumlah yang diserahkan Gudang.
"""
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import export, integrity, notify, stock, utils
from core.decorators import roles
from core.exceptions import Abort, Invalid
from core.utils import flash_error, flash_ok, payload, wants_json
from inbound.models import Receipt, StockBox

from .models import SampleHandover, SampleHandoverLine, SampleReturn, SampleReturnLine
from .views import _batches

# Penerimaan yang sampelnya boleh disampling oleh QC di lapangan (fleksibel sebelum/sesudah putaway)
SAMPLEABLE = ("terbuat", "menunggu_qc", "in_progress", "released", "tersimpan")


# ---------------------------------------------------------------- helper
def _signature(data) -> str:
    try:
        return integrity.clean_signature(data.get("signature"))
    except integrity.BadSignature as exc:
        raise Invalid(str(exc))


def _confirm_password(request, data) -> None:
    """Tanda tangan sah hanya bila pemilik akun mengetik ulang passwordnya."""
    if not request.user.check_password(str(data.get("password") or "")):
        raise Invalid("Password salah. Masukkan password akun Anda untuk mengesahkan tanda tangan.")


def _int(value, label):
    s = str(value if value is not None else "").strip()
    if not s.isdigit():
        raise Invalid(f"{label}: isi dengan angka 0 atau lebih.")
    return int(s)


def _json_ok(message, **extra):
    return JsonResponse({"ok": True, "message": message, **extra})


def _find_sample_origin_box(receipt, batch_no):
    """Cari StockBox asal muatan tempat sampel QC diambil untuk penerimaan dan batch ini.

    Kunci ID Muatan Asal & Kunci Kapasitas Maksimal Palet:
    1. Utamakan muatan dari histori StockMovement pengambilan sampel QC (type='outbound')
       yang batch-nya cocok dan masih memiliki kapasitas (box.qty < default_box_capacity).
    2. Jika tidak ada atau sudah penuh, cari muatan dari receipt ini yang batch-nya cocok
       dan masih muat (box.qty < default_box_capacity).
    3. Fallback: muatan manapun di dokumen penerimaan ini yang masih muat.
    """
    from inventory.models import StockMovement

    cap = (receipt.material.default_box_capacity if receipt and receipt.material else 150) or 150

    # 1. Cari dari histori mutasi StockMovement pengambilan sampel
    movements = (
        StockMovement.objects.filter(
            reference=receipt.receipt_no,
            type="outbound",
            notes__icontains="Pengambilan sampel QC",
            stock_box__isnull=False,
        )
        .filter(
            Q(stock_box__batch_no=batch_no)
            | Q(stock_box__batch_no__icontains=batch_no)
            | Q(notes__icontains=batch_no)
        )
        .order_by("-id")
    )
    for sm in movements:
        box = sm.stock_box
        if box and box.qty < cap:
            return box

    # 2. Muatan dari penerimaan ini dengan batch cocok & qty < cap
    candidate = (
        StockBox.objects.filter(receipt=receipt)
        .filter(Q(batch_no=batch_no) | Q(batch_no__icontains=batch_no))
        .filter(qty__lt=cap)
        .order_by("qty")
        .first()
    )
    if candidate:
        return candidate

    # 3. Fallback ke muatan manapun di dokumen penerimaan ini yang masih muat
    return StockBox.objects.filter(receipt=receipt, qty__lt=cap).order_by("qty").first()


# ================================================================ Daftar
@roles("gudang", "qc", "kepala", "spv")
def sample_index(request):
    """Aliased ke antrean QC terpadu (Serah Terima Sampel telah disatukan ke halaman Quality Control)."""
    from . import views
    return views.queue(request)


@roles("qc", "gudang", "kepala", "spv")
def sample_history(request):
    """Aliased / redirected ke Riwayat Hasil Pemeriksaan QC & Dokumen Sampling (satu tabel terpadu)."""
    from django.shortcuts import redirect
    from django.urls import reverse
    params = request.GET.urlencode()
    url = reverse("qc.history")
    if params:
        url = f"{url}?{params}"
    return redirect(url)


# ================================================================ 1. QC / Gudang: Form penyerahan sampling
def _sampleable_receipt(pk) -> Receipt:
    receipt = get_object_or_404(Receipt.objects.select_related("material", "supplier"), pk=pk)
    if not receipt.material.requires_qc:
        raise Abort(422, f"{receipt.material.name} tidak memerlukan sampling QC (khusus Plastik & Karton).")
    if receipt.status not in SAMPLEABLE:
        raise Abort(422, "Sampel hanya bisa diminta untuk penerimaan yang belum selesai diperiksa QC.")
    return receipt


@roles("qc", "gudang", "kepala", "spv")
def sample_form(request, receipt_pk=None):
    """Form Pengambilan Sampling QC (scan barcode muatan, ambil sampel, potong stok)."""
    sampled_receipt_ids = set(SampleHandover.objects.values_list("receipt_id", flat=True))
    waiting = [
        r for r in Receipt.objects.filter(status__in=SAMPLEABLE, qc_inspections__isnull=True)
        .exclude(id__in=sampled_receipt_ids)
        .select_related("material", "supplier")
        .order_by("created_at", "id")
        if r.material and r.material.requires_qc
    ]
    if receipt_pk is None:
        raw_id = request.GET.get("receipt") or request.GET.get("receipt_id")
        if raw_id and str(raw_id).isdigit():
            receipt_pk = int(raw_id)
        elif waiting:
            receipt_pk = waiting[0].pk
        else:
            if request.headers.get("x-requested-with") == "XMLHttpRequest" or wants_json(request) or request.GET.get("format") == "json":
                return JsonResponse({"ok": False, "message": "Tidak ada penerimaan yang menunggu sampling."})
            return render(request, "qc/sample_form.html", {
                "receipt": None,
                "waiting": [],
                "batches": [],
                "boxes": [],
                "open_h": None,
                "total_sampled": 0,
                "uom": "Pcs",
                "available_receipts": [],
            })

    receipt = _sampleable_receipt(receipt_pk)
    open_h = SampleHandover.objects.filter(receipt=receipt, status__in=["dikirim", "diterima"]).order_by("-id").first()
    boxes = list(receipt.stock_boxes.select_related("pallet").order_by("id"))
    from django.db.models import Sum
    total_sampled = (
        SampleHandoverLine.objects.filter(handover__receipt=receipt).aggregate(Sum("qty_received"))["qty_received__sum"]
        or 0
    )
    batches = _batches(receipt)

    if request.headers.get("x-requested-with") == "XMLHttpRequest" or wants_json(request) or request.GET.get("format") == "json":
        return JsonResponse({
            "ok": True,
            "receipt": {
                "id": receipt.id,
                "receipt_no": receipt.delivery_note_no or receipt.receipt_no,
                "delivery_note_no": receipt.delivery_note_no or receipt.receipt_no,
                "raw_receipt_no": receipt.receipt_no,
                "material_name": receipt.material.name,
                "material_code": receipt.material.code,
                "supplier_name": receipt.supplier.name,
                "total_qty": receipt.total_qty,
                "uom": receipt.material.uom,
            },
            "batches": batches,
            "boxes": [
                {
                    "id": b.id,
                    "barcode": b.barcode,
                    "batch_no": b.batch_no,
                    "qty": b.qty,
                    "pallet_barcode": b.pallet.barcode if b.pallet else "",
                    "status": b.status,
                }
                for b in boxes
            ],
            "total_sampled": total_sampled,
            "open_h": {"id": open_h.id, "number": open_h.number} if open_h else None,
        })

    return render(request, "qc/sample_form.html", {
        "receipt": receipt,
        "waiting": waiting,
        "batches": batches,
        "boxes": boxes,
        "open_h": open_h,
        "total_sampled": total_sampled,
        "uom": receipt.material.uom,
        "available_receipts": waiting,
    })


@roles("qc", "gudang", "kepala", "spv")
def sample_handover_form(request, receipt_pk):
    """Form Penyerahan Sampling ke Gudang."""
    receipt = _sampleable_receipt(receipt_pk)
    open_h = SampleHandover.objects.filter(receipt=receipt, status__in=["dikirim", "diterima"]).order_by("-id").first()
    from django.db.models import Sum
    total_sampled = (
        SampleHandoverLine.objects.filter(handover__receipt=receipt).aggregate(Sum("qty_received"))["qty_received__sum"]
        or 0
    )
    total_returned = (
        SampleReturn.objects.filter(receipt=receipt, status="disetujui").aggregate(Sum("return_qty"))["return_qty__sum"]
        or 0
    )
    if total_sampled > 0 and total_returned >= total_sampled:
        flash_ok(
            request,
            f"Seluruh sampel untuk penerimaan {receipt.delivery_note_no or receipt.receipt_no} telah selesai diperiksa dan dikembalikan ke gudang."
        )
        return redirect("qc.queue")
    batches = _batches(receipt)
    line_map = {}
    if open_h:
        import re
        for ln in open_h.lines.all():
            clean_b = str(ln.batch_no or "").strip().upper()
            parts = re.findall(r'([^(+]+?)\s*\(([\d,.]+)\)', clean_b)
            qty = ln.qty_received or ln.qty_sent or 1
            if parts and '+' in clean_b:
                n_subs = len(parts)
                base_q = qty // n_subs
                rem_q = qty % n_subs
                for idx, (sub_b, _) in enumerate(parts):
                    sb = sub_b.strip().upper()
                    allocated = base_q + (1 if idx < rem_q else 0)
                    line_map[sb] = line_map.get(sb, 0) + allocated
            else:
                clean_b = re.sub(r'\s*\([\d,.]+\s*\w*\)', '', clean_b).strip().upper()
                line_map[clean_b] = line_map.get(clean_b, 0) + qty
    for b in batches:
        clean_batch_name = str(b["batch_no"]).strip().upper()
        b["default_sample_qty"] = line_map.get(clean_batch_name, 1)

    return render(request, "qc/sample_handover_form.html", {
        "receipt": receipt,
        "batches": batches,
        "open_h": open_h,
        "total_sampled": total_sampled,
        "uom": receipt.material.uom,
    })


@roles("qc", "gudang", "kepala", "spv")
@require_POST
def sample_store(request, receipt_pk):
    """Mencatat kuantiti penyerahan sampling ke gudang/QC secara sederhana tanpa tanda tangan digital."""
    receipt = _sampleable_receipt(receipt_pk)
    batches = _batches(receipt)
    by_batch = {b["batch_no"]: b for b in batches}
    picked = {}
    note = (request.POST.get("note") or "").strip().upper()[:500]

    # 1. Parse dari Form POST sederhana (HTML form)
    for b in batches:
        b_no = b["batch_no"]
        val = request.POST.get(f"batch_{b_no}_qty")
        if val is not None:
            try:
                qty_val = int(str(val).strip())
            except (ValueError, TypeError):
                qty_val = 0
            if qty_val > b["qty"]:
                flash_error(request, f"Sampel batch {b_no} ({qty_val}) melebihi kuantiti batch ({b['qty']}).")
                return redirect("qc.sample.new", receipt_pk=receipt.pk)
            b_note = (request.POST.get(f"batch_{b_no}_note") or "").strip().upper()[:255]
            if qty_val > 0:
                picked[b_no] = (qty_val, b_note)

    # 2. Fallback JSON (untuk API & kompatibilitas tes otomasi lama)
    is_json = False
    if not picked and (request.content_type == "application/json" or wants_json(request)):
        is_json = True
        if SampleHandover.objects.filter(receipt=receipt, status="dikirim").exists():
            raise Abort(422, "Permintaan sampel untuk penerimaan ini sudah ada dan menunggu diserahkan gudang.")
        data = payload(request)
        for item in data.get("lines", []):
            b_no = str((item or {}).get("batch_no") or "")
            if b_no not in by_batch:
                raise Invalid(f"Batch {b_no or '(kosong)'} tidak ada pada penerimaan ini.")
            q = _int((item or {}).get("qty"), f"Sampel batch {b_no}")
            if q > by_batch[b_no]["qty"]:
                raise Invalid(f"Sampel batch {b_no} ({q}) melebihi jumlah batch ({by_batch[b_no]['qty']}).")
            if q > 0:
                picked[b_no] = (q, str((item or {}).get("note") or "").strip().upper()[:255])
        if data.get("note"):
            note = str(data.get("note")).strip().upper()[:500]

    if not picked:
        if is_json:
            raise Invalid("Isi jumlah sampel minimal satu batch.")
        flash_error(request, "Isi jumlah sampel minimal satu batch.")
        return redirect("qc.sample.new", receipt_pk=receipt.pk)

    total_qty = sum(q for q, _ in picked.values())
    now = utils.now()
    is_gudang = request.user.role in ("gudang", "kepala")

    with transaction.atomic():
        # Pengambilan sampel oleh QC langsung sah & selesai ('diterima'). Persetujuan gudang hanya saat pengembalian sampel.
        scan_h = SampleHandover.objects.filter(
            receipt=receipt, sender_note__startswith="SAMPEL DIAMBIL VIA SCAN", sender_signature=""
        ).first()
        if scan_h and not is_json:
            h = scan_h
            h.status = "diterima"
            h.sent_qty = total_qty
            h.received_qty = total_qty
            h.sender = request.user
            h.sender_name = request.user.name
            h.sender_shift = request.session.get("shift_code", "")
            h.sender_note = note or ("SAMPEL DIAMBIL QC" if not is_gudang else "SAMPEL DISERAHKAN GUDANG")
            h.sender_signature = "SYSTEM"
            h.sender_signed_at = now
            h.sender_ip = utils.client_ip(request)
            h.receiver = request.user
            h.receiver_name = request.user.name
            h.receiver_shift = request.session.get("shift_code", "")
            h.receiver_note = note or ("SAMPEL DIAMBIL QC" if not is_gudang else "SAMPEL DISERAHKAN GUDANG")
            h.receiver_signature = "SYSTEM"
            h.receiver_signed_at = now
            h.receiver_ip = utils.client_ip(request)
            h.save()
            h.lines.all().delete()
        else:
            h = SampleHandover(
                number=stock.number("STS", SampleHandover),
                receipt=receipt,
                status="diterima",
                sent_qty=total_qty,
                received_qty=total_qty,
                sender=request.user,
                sender_name=request.user.name,
                sender_shift=request.session.get("shift_code", ""),
                sender_note=note or ("SAMPEL DIAMBIL QC" if not is_gudang else "SAMPEL DISERAHKAN GUDANG"),
                sender_signature="SYSTEM" if not is_json else "",
                sender_signed_at=now,
                sender_ip=utils.client_ip(request),
                receiver=request.user,
                receiver_name=request.user.name,
                receiver_shift=request.session.get("shift_code", ""),
                receiver_note=note or ("SAMPEL DIAMBIL QC" if not is_gudang else "SAMPEL DISERAHKAN GUDANG"),
                receiver_signature="SYSTEM" if not is_json else "",
                receiver_signed_at=now,
                receiver_ip=utils.client_ip(request),
            )
            h.save()

        lines = [
            SampleHandoverLine(
                handover=h,
                batch_no=b_no,
                batch_qty=by_batch[b_no]["qty"],
                qty_sent=qty,
                qty_received=qty,
                note=b_note,
            )
            for b_no, (qty, b_note) in picked.items()
        ]
        SampleHandoverLine.objects.bulk_create(lines)

        h.sender_seal = h.compute_sender_seal()
        h.final_seal = h.compute_final_seal()
        h.save()

        # Opsi A: Jika pengambilan sampling langsung 'diterima'
        if h.status == "diterima" and receipt.status not in ("rejected", "retur"):
            all_stored = not StockBox.objects.filter(receipt=receipt, status="terbuat").exists()
            receipt.status = "tersimpan" if all_stored else "released"
            receipt.save(update_fields=["status", "updated_at"])

    uom = receipt.material.uom
    stock.log(request.user, "Sampel QC", f"{h.number}: Penyerahan sampling {receipt.receipt_no} ({total_qty} {uom}). Status: {h.status.upper()}")
    url = reverse("qc.sample.show", args=[h.pk])

    if h.status == "dikirim":
        notify.to_roles(
            ["gudang", "kepala"], "sampel", f"Permintaan/Pengambilan sampel {receipt.receipt_no}",
            f"QC ({request.user.name}) meminta {h.sent_qty} {uom} sampel. Silakan setujui penyerahan sampel.",
            url=url, level="warn",
        )
        if is_json:
            return _json_ok("Permintaan sampel berhasil dikirim. Menunggu persetujuan Gudang.", redirect=url)
        flash_ok(request, f"Penyerahan sampling {h.number} berhasil dicatat ({total_qty} {uom}). Menunggu persetujuan Gudang.")
        return redirect("qc.sample.show", pk=h.pk)

    notify.to_roles(
        ["gudang", "kepala"], "sampel", f"Pengambilan sampel {receipt.receipt_no}",
        f"QC ({request.user.name}) telah mengambil {total_qty} {uom} sampel.",
        url=url, level="info",
    )
    flash_ok(request, f"Pengambilan sampling {h.number} berhasil disimpan ({total_qty} {uom}).")
    return redirect("qc.sample.show", pk=h.pk)


# ================================================================ 1B. QC: Scan barcode muatan -> ambil sampel -> stok otomatis berkurang
@roles("qc", "gudang", "kepala", "spv")
def sample_scan_page(request):
    """Halaman scan barcode muatan untuk langsung ambil sampel QC."""
    code = request.GET.get("code", "").strip()
    return render(request, "qc/scan.html", {"initial_code": code})


def _batch_matches(box_batch, expected_batch):
    b1 = str(box_batch or "").strip().upper()
    b2 = str(expected_batch or "").strip().upper()
    if not b1 or not b2 or b1 == b2:
        return True
    import re
    # Ekstrak sub-batch jika format campuran misal '12345 (50) + 123456 (50)' atau '12345, 123456'
    sub1 = [re.sub(r'\s*\([\d,.]+\s*\w*\)', '', p).strip().upper() for p in re.split(r'[+,;/]', b1) if p.strip()]
    sub2 = [re.sub(r'\s*\([\d,.]+\s*\w*\)', '', p).strip().upper() for p in re.split(r'[+,;/]', b2) if p.strip()]
    if b2 in sub1 or b1 in sub2:
        return True
    if any(s in sub2 for s in sub1):
        return True
    return False


@roles("qc", "gudang", "kepala", "spv")
@require_POST
def sample_take_box(request):
    """QC scan muatan -> muncul kuantiti & batch -> klik 'Ambil' -> stok muatan otomatis berkurang."""
    data = payload(request) if request.content_type == "application/json" else request.POST
    barcode = str(data.get("barcode") or "").strip()
    receipt_id = data.get("receipt_id")
    expected_batch = str(data.get("expected_batch") or "").strip()

    try:
        take_qty = int(data.get("qty") or 0)
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "message": "Kuantiti yang diambil harus berupa angka lebih dari 0."}, status=422)

    if not barcode:
        return JsonResponse({"ok": False, "message": "Barcode muatan wajib diisi atau di-scan."}, status=422)
    if take_qty <= 0:
        return JsonResponse({"ok": False, "message": "Jumlah yang diambil harus lebih dari 0."}, status=422)

    with transaction.atomic():
        box = (
            StockBox.objects.select_for_update()
            .select_related("material", "receipt", "pallet")
            .filter(Q(barcode=barcode) | Q(barcode__startswith=f"{barcode}-"))
            .first()
        )
        if not box:
            return JsonResponse({"ok": False, "message": f"Muatan dengan barcode {barcode} tidak ditemukan."}, status=404)
        if box.material and not box.material.requires_qc:
            return JsonResponse({"ok": False, "message": f"{box.material.name} tidak memerlukan sampling QC (khusus Plastik & Karton)."}, status=422)

        # Proteksi batch & dokumen: pastikan muatan sesuai dengan receipt dan batch yang sedang disampling
        if receipt_id:
            try:
                r_id = int(receipt_id)
                if box.receipt_id != r_id:
                    receipt_obj = Receipt.objects.filter(pk=r_id).first()
                    r_no = (receipt_obj.delivery_note_no or receipt_obj.receipt_no) if receipt_obj else f"ID {r_id}"
                    box_r_no = (box.receipt.delivery_note_no or box.receipt.receipt_no) if box.receipt else "-"
                    return JsonResponse({
                        "ok": False,
                        "message": f"Proteksi Dokumen: Muatan {box.barcode} bukan bagian dari Surat Jalan {r_no} (berasal dari Surat Jalan {box_r_no})."
                    }, status=422)

                if box.receipt:
                    receipt_batches = set(box.receipt.stock_boxes.values_list("batch_no", flat=True))
                    if receipt_batches and box.batch_no not in receipt_batches:
                        return JsonResponse({
                            "ok": False,
                            "message": f"Proteksi Batch: Muatan {box.barcode} memiliki batch {box.batch_no} yang tidak terdaftar di penerimaan ini."
                        }, status=422)
            except (ValueError, TypeError):
                pass

        if expected_batch and not _batch_matches(box.batch_no, expected_batch):
            return JsonResponse({
                "ok": False,
                "message": f"Proteksi Batch: Muatan {box.barcode} memiliki batch {box.batch_no}, tidak sesuai dengan batch yang diminta ({expected_batch})."
            }, status=422)

        if box.status == "habis" or box.qty <= 0:
            return JsonResponse({"ok": False, "message": f"Muatan {box.barcode} sudah habis (stok 0)."}, status=422)

        import re
        parts = re.findall(r'([^(+]+?)\s*\(([\d,.]+)\)', box.batch_no)
        is_mixed = bool(parts and '+' in box.batch_no)

        if is_mixed:
            # take_qty adalah total sampel yang diambil dari muatan ini (dibagi rata ke sub-batch)
            n_subs = len(parts)
            base_take = take_qty // n_subs
            rem_take = take_qty % n_subs

            for idx, (sub_b, sub_q_str) in enumerate(parts):
                sub_q = int(float(str(sub_q_str).replace(',', '')))
                this_take = base_take + (1 if idx < rem_take else 0)
                if this_take > sub_q:
                    return JsonResponse({
                        "ok": False,
                        "message": f"Jumlah diambil ({this_take} {box.material.uom}) melebihi sisa stok batch {sub_b.strip()} ({sub_q} {box.material.uom})."
                    }, status=422)

            new_parts = []
            batches_deducted = []
            new_box_qty = 0
            actual_total_taken = 0

            for idx, (sub_b, sub_q_str) in enumerate(parts):
                clean_b = sub_b.strip().upper()
                sub_q = int(float(str(sub_q_str).replace(',', '')))
                this_take = base_take + (1 if idx < rem_take else 0)
                new_q = max(0, sub_q - this_take)
                new_parts.append(f"{clean_b} ({new_q})")
                new_box_qty += new_q
                actual_total_taken += this_take
                if this_take > 0:
                    batches_deducted.append({"batch_no": clean_b, "deducted": this_take, "remaining": new_q})

            box.batch_no = " + ".join(new_parts)
            box.qty = new_box_qty
            box.save(update_fields=["qty", "batch_no", "updated_at"])
        else:
            if take_qty > box.qty:
                return JsonResponse({
                    "ok": False,
                    "message": f"Jumlah diambil ({take_qty} {box.material.uom}) melebihi sisa stok muatan ({box.qty} {box.material.uom})."
                }, status=422)
            actual_total_taken = take_qty
            clean_b = box.batch_no.strip().upper()
            box.qty -= take_qty
            box.save(update_fields=["qty", "updated_at"])
            batches_deducted = [{"batch_no": clean_b, "deducted": take_qty, "remaining": box.qty}]

        old_qty = box.qty + actual_total_taken

        # Jika muatan habis (0), lepas palet
        stock.release_if_empty(box)

        # Catat mutasi stok keluar otomatis
        stock.move(
            request.user,
            "outbound",
            box.material_id,
            -actual_total_taken,
            box.id,
            box.receipt.receipt_no if box.receipt else box.barcode,
            f"Pengambilan sampel QC: {actual_total_taken} {box.material.uom} dari muatan {box.barcode} (Batch {box.batch_no})"
        )

        # Hubungkan ke Serah Terima Sampel (SampleHandover) jika muatan memiliki receipt
        is_gudang = request.user.role in ("gudang", "kepala")
        h = None
        if box.receipt:
            now = utils.now()
            h = SampleHandover.objects.filter(receipt=box.receipt).first()
            # Pengambilan sampel langsung sah/selesai ('diterima'). Persetujuan gudang hanya saat pengembalian sampel.
            if not h:
                h = SampleHandover(
                    number=stock.number("STS", SampleHandover),
                    receipt=box.receipt,
                    status="diterima",
                    sent_qty=actual_total_taken,
                    received_qty=actual_total_taken,
                    sender=request.user,
                    sender_name=request.user.name,
                    sender_signed_at=now,
                    receiver=request.user,
                    receiver_name=request.user.name,
                    receiver_signed_at=now,
                    sender_note="SAMPEL DIAMBIL VIA SCAN",
                    receiver_note="SAMPEL DIAMBIL VIA SCAN",
                )
                h.save()
            else:
                h.sent_qty += actual_total_taken
                h.received_qty += actual_total_taken
                h.status = "diterima"
                if not h.receiver:
                    h.receiver = request.user
                    h.receiver_name = request.user.name
                    h.receiver_signed_at = now
                h.save()

            if is_mixed:
                for b_info in batches_deducted:
                    line, created = SampleHandoverLine.objects.get_or_create(
                        handover=h,
                        batch_no=b_info["batch_no"],
                        defaults={
                            "batch_qty": b_info["remaining"] + b_info["deducted"],
                            "qty_sent": b_info["deducted"],
                            "qty_received": b_info["deducted"],
                            "note": f"Scan muatan {box.barcode}",
                        }
                    )
                    if not created:
                        line.qty_sent += b_info["deducted"]
                        line.qty_received = (line.qty_received or 0) + b_info["deducted"]
                        line.save()
            else:
                line, created = SampleHandoverLine.objects.get_or_create(
                    handover=h,
                    batch_no=box.batch_no,
                    defaults={
                        "batch_qty": old_qty,
                        "qty_sent": take_qty,
                        "qty_received": take_qty,
                        "note": f"Scan muatan {box.barcode}",
                    }
                )
                if not created:
                    line.qty_sent += take_qty
                    line.qty_received = (line.qty_received or 0) + take_qty
                    line.save()

            h.sender_seal = h.compute_sender_seal()
            h.final_seal = h.compute_final_seal()
            h.save()

            if not is_gudang:
                notify.to_roles(
                    ["gudang", "kepala"],
                    "sampel",
                    f"Pengambilan sampel {box.receipt.receipt_no}",
                    f"QC telah mengambil {actual_total_taken} {box.material.uom} sampel ({request.user.name}).",
                    url=reverse("qc.sample.show", args=[h.pk]),
                    level="info",
                )

        where_pallet = f" (Palet {box.pallet.barcode})" if box.pallet else ""
        stock.log(
            request.user,
            "Sampel QC",
            f"QC mengambil sampel {actual_total_taken} {box.material.uom} dari muatan {box.barcode}{where_pallet}. Sisa stok muatan: {box.qty} {box.material.uom}."
        )

    return JsonResponse({
        "ok": True,
        "message": f"Berhasil mengambil {actual_total_taken} {box.material.uom} dari muatan {box.barcode} (Batch {box.batch_no}). Sisa stok: {box.qty:,} {box.material.uom}.".replace(",", "."),
        "barcode": box.barcode,
        "batch_no": box.batch_no,
        "batches_deducted": batches_deducted,
        "taken_qty": actual_total_taken,
        "new_qty": box.qty,
        "new_qty_fmt": f"{box.qty:,}".replace(",", "."),
        "uom": box.material.uom,
        "material_name": box.material.name,
        "pallet": box.pallet.barcode if box.pallet else "-",
        "box_status": box.status,
        "handover_id": h.pk if h else None,
        "needs_approval": False,
    })


# ================================================================ 2. Gudang: serahkan sampel & tanda tangan
@roles("gudang", "kepala", "spv")
def sample_receive(request, pk):
    h = get_object_or_404(SampleHandover.objects.select_related("receipt__material", "receipt__supplier"), pk=pk)
    if h.status != "dikirim":
        return redirect("qc.sample.show", pk=h.pk)
    # Gudang MELIHAT jumlah yang diminta QC (hanya QC yang menentukan angka; gudang menyiapkan sesuai itu).
    lines = [{"id": ln.id, "batch_no": ln.batch_no, "qty": ln.qty_sent} for ln in h.lines.all()]
    return render(request, "qc/sample_receive.html", {"h": h, "receipt": h.receipt, "lines": lines, "uom": h.receipt.material.uom})


@roles("gudang", "kepala", "spv")
@require_POST
def sample_sign(request, pk):
    """Gudang menyerahkan fisik sampel sesuai jumlah yang diminta QC (segel akhir)."""
    data = payload(request)
    signature = ""
    if data.get("signature"):
        try:
            signature = integrity.clean_signature(data.get("signature"))
        except integrity.BadSignature:
            signature = ""
    note = str(data.get("note") or "").strip().upper()[:500]

    with transaction.atomic():
        h = get_object_or_404(SampleHandover.objects.select_for_update().select_related("receipt__material"), pk=pk)
        if h.status != "dikirim":
            raise Abort(422, "Serah terima sampel ini sudah diserahkan oleh gudang.")
        now = utils.now()
        # Gudang menyerahkan sesuai jumlah yang diminta QC (tidak mengisi angka).
        for ln in h.lines.select_for_update():
            ln.qty_received = ln.qty_sent
            ln.save()
        h.received_qty = h.sent_qty
        h.receiver, h.receiver_name = request.user, request.user.name
        h.receiver_shift = request.session.get("shift_code", "")
        h.receiver_note, h.receiver_signature, h.receiver_signed_at = note, signature, now
        h.receiver_ip = utils.client_ip(request)
        h.status = "diterima"
        h.final_seal = h.compute_final_seal()
        h.save()

        receipt = h.receipt
        if receipt and receipt.status not in ("rejected", "retur"):
            all_stored = not StockBox.objects.filter(receipt=receipt, status="terbuat").exists()
            receipt.status = "tersimpan" if all_stored else "released"
            receipt.save(update_fields=["status", "updated_at"])

        # Opsi A: Saat serah terima sampel selesai, otomatis rilis dokumen kedatangan
        receipt = h.receipt
        if receipt and receipt.status not in ("rejected", "retur"):
            all_stored = not StockBox.objects.filter(receipt=receipt, status="terbuat").exists()
            receipt.status = "tersimpan" if all_stored else "released"
            receipt.save(update_fields=["status", "updated_at"])

        # Opsi A: Saat pengambilan sampling disetujui, otomatis rilis dokumen kedatangan
        receipt = h.receipt
        if receipt and receipt.status not in ("rejected", "retur"):
            all_stored = not StockBox.objects.filter(receipt=receipt, status="terbuat").exists()
            receipt.status = "tersimpan" if all_stored else "released"
            receipt.save(update_fields=["status", "updated_at"])

    receipt = h.receipt
    url = reverse("qc.sample.show", args=[h.pk])
    stock.log(request.user, "Sampel QC", f"{h.number}: gudang menyerahkan {h.received_qty} sampel ke QC (selesai). Segel {h.final_seal[:12]}")
    notify.to_roles(["qc"], "sampel", f"Sampel {receipt.receipt_no} sudah diserahkan", f"{h.number}: gudang menyerahkan {h.received_qty} sampel sesuai permintaan.", url=url, level="info")
    return _json_ok("Sampel berhasil diserahkan ke QC.", redirect=url)


@roles("gudang", "kepala", "spv")
@require_POST
def sample_approve_take(request, pk):
    """Fitur Setujui Pengambilan Sampling oleh staf Gudang."""
    with transaction.atomic():
        h = get_object_or_404(SampleHandover.objects.select_for_update().select_related("receipt__material"), pk=pk)
        if h.status != "dikirim":
            raise Abort(422, "Pengambilan sampel ini sudah disetujui sebelumnya.")
        now = utils.now()
        note = (request.POST.get("note") or "Disetujui oleh staf Gudang").strip().upper()[:500]
        for ln in h.lines.select_for_update():
            ln.qty_received = ln.qty_sent
            ln.save()
        h.received_qty = h.sent_qty
        h.receiver = request.user
        h.receiver_name = request.user.name
        h.receiver_shift = request.session.get("shift_code", "")
        h.receiver_note = note
        h.receiver_signature = "SYSTEM"
        h.receiver_signed_at = now
        h.receiver_ip = utils.client_ip(request)
        h.status = "diterima"
        h.final_seal = h.compute_final_seal()
        h.save()

        receipt = h.receipt
        if receipt and receipt.status not in ("rejected", "retur"):
            all_stored = not StockBox.objects.filter(receipt=receipt, status="terbuat").exists()
            receipt.status = "tersimpan" if all_stored else "released"
            receipt.save(update_fields=["status", "updated_at"])

    stock.log(request.user, "Sampel QC", f"{h.number}: Gudang ({request.user.name}) menyetujui pengambilan {h.received_qty} sampel {h.receipt.receipt_no}.")
    notify.to_roles(
        ["qc"], "sampel", f"Pengambilan sampel disetujui",
        f"{h.number}: Gudang ({request.user.name}) telah menyetujui pengambilan {h.received_qty} sampel untuk penerimaan {h.receipt.receipt_no}.",
        url=reverse("qc.sample.show", args=[h.pk]), level="info"
    )

    if wants_json(request):
        return _json_ok(f"Pengambilan sampel {h.number} berhasil disetujui.", redirect=reverse("qc.sample.show", args=[h.pk]))

    flash_ok(request, f"Pengambilan sampel {h.number} berhasil disetujui.")
    return redirect("qc.sample.show", pk=h.pk)


# ================================================================ 3. Pengembalian Sampel QC & Persetujuan Gudang
@roles("qc", "gudang", "kepala", "spv")
def sample_return_form(request, receipt_pk):
    """Halaman/Form pengajuan pengembalian sisa sampel dari QC ke Gudang."""
    receipt = _sampleable_receipt(receipt_pk)
    batches = _batches(receipt)
    sh_lines = SampleHandoverLine.objects.filter(handover__receipt=receipt)
    sample_taken = {}
    for sl in sh_lines:
        sample_taken[sl.batch_no] = sample_taken.get(sl.batch_no, 0) + (sl.qty_sent or sl.qty_received or 0)

    returned_lines = SampleReturnLine.objects.filter(sample_return__receipt=receipt, sample_return__status="disetujui")
    returned_map = {}
    for rl in returned_lines:
        returned_map[rl.batch_no] = returned_map.get(rl.batch_no, 0) + rl.qty

    batch_returns = []
    total_available_return = 0
    for b in batches:
        taken = sample_taken.get(b["batch_no"], 0)
        ret = returned_map.get(b["batch_no"], 0)
        avail = max(0, taken - ret)
        total_available_return += avail
        batch_returns.append({
            "batch_no": b["batch_no"],
            "batch_qty": b["qty"],
            "taken_qty": taken,
            "returned_qty": ret,
            "available_qty": avail,
        })

    returns_history = list(receipt.sample_returns.prefetch_related("lines", "returned_by", "approved_by").order_by("-created_at", "-id"))

    if wants_json(request):
        return JsonResponse({
            "ok": True,
            "receipt_no": receipt.receipt_no,
            "batches": batch_returns,
            "total_available": total_available_return,
        })

    return render(request, "qc/sample_return_form.html", {
        "receipt": receipt,
        "batch_returns": batch_returns,
        "total_available": total_available_return,
        "returns_history": returns_history,
        "uom": receipt.material.uom,
    })


@roles("qc", "gudang", "kepala", "spv")
@require_POST
def sample_return_create(request, receipt_pk):
    """QC mengajukan pengembalian sisa sampel ke Gudang."""
    receipt = _sampleable_receipt(receipt_pk)
    batches = _batches(receipt)
    reason = (request.POST.get("reason") or "Pengembalian sisa sampel pengujian").strip().upper()[:500]
    notes = (request.POST.get("notes") or "").strip().upper()

    sh_lines = SampleHandoverLine.objects.filter(handover__receipt=receipt)
    sample_taken = {}
    for sl in sh_lines:
        sample_taken[sl.batch_no] = sample_taken.get(sl.batch_no, 0) + (sl.qty_sent or sl.qty_received or 0)

    returned_lines = SampleReturnLine.objects.filter(sample_return__receipt=receipt, sample_return__status="disetujui")
    returned_map = {}
    for rl in returned_lines:
        returned_map[rl.batch_no] = returned_map.get(rl.batch_no, 0) + rl.qty

    # Cek jika sudah ada pengembalian yang sedang menunggu persetujuan
    if SampleReturn.objects.filter(receipt=receipt, status="menunggu").exists():
        flash_error(request, f"Pengembalian sampel {receipt.receipt_no} sedang menunggu persetujuan Gudang.")
        return redirect("qc.queue")

    picked = {}
    return_qty_raw = request.POST.get("return_qty")

    if return_qty_raw is not None and return_qty_raw.strip() != "":
        try:
            target_return = int(return_qty_raw.strip())
        except (ValueError, TypeError):
            target_return = 0

        total_avail = 0
        avail_per_batch = {}
        for b in batches:
            b_no = b["batch_no"]
            avail = max(0, sample_taken.get(b_no, 0) - returned_map.get(b_no, 0))
            avail_per_batch[b_no] = avail
            total_avail += avail

        if target_return <= 0:
            flash_error(request, "Jumlah pengembalian harus lebih besar dari 0.")
            return redirect("qc.queue")
        if target_return > total_avail:
            flash_error(request, f"Jumlah pengembalian ({target_return}) melebihi total sisa sampel yang tersedia ({total_avail}).")
            return redirect("qc.queue")

        remaining = target_return
        for b in batches:
            b_no = b["batch_no"]
            avail = avail_per_batch[b_no]
            if avail > 0 and remaining > 0:
                take_alloc = min(avail, remaining)
                picked[b_no] = (take_alloc, notes)
                remaining -= take_alloc
    else:
        for b in batches:
            b_no = b["batch_no"]
            val = request.POST.get(f"batch_{b_no}_qty")
            avail = max(0, sample_taken.get(b_no, 0) - returned_map.get(b_no, 0))
            if val is not None:
                try:
                    qty_val = int(str(val).strip())
                except (ValueError, TypeError):
                    qty_val = 0
                if qty_val > 0:
                    if qty_val > avail:
                        flash_error(request, f"Jumlah pengembalian batch {b_no} ({qty_val}) melebihi sisa sampel ({avail}).")
                        return redirect("qc.queue")
                    b_note = (request.POST.get(f"batch_{b_no}_note") or "").strip().upper()[:255]
                    picked[b_no] = (qty_val, b_note)
            else:
                # Fallback: kembalikan semua sisa sampel yang tersedia
                if avail > 0:
                    picked[b_no] = (avail, "")

    if not picked:
        flash_error(request, "Tidak ada sisa sampel yang dapat dikembalikan.")
        return redirect("qc.queue")

    total_return_qty = sum(q for q, _ in picked.values())
    handover = SampleHandover.objects.filter(receipt=receipt).order_by("-id").first()

    with transaction.atomic():
        sr = SampleReturn.objects.create(
            number=stock.number("RSP", SampleReturn),
            receipt=receipt,
            handover=handover,
            status="menunggu",
            return_qty=total_return_qty,
            returned_by=request.user,
            returner_name=request.user.name,
            reason=reason,
            notes=notes,
        )
        for b_no, (q, b_note) in picked.items():
            origin_box = _find_sample_origin_box(receipt, b_no)
            SampleReturnLine.objects.create(
                sample_return=sr,
                box=origin_box,
                batch_no=b_no,
                qty=q,
                note=b_note,
            )

    # Opsi A: Saat pengembalian sampel diajukan, otomatis rilis dokumen jika belum
    if receipt.status not in ("rejected", "retur"):
        all_stored = not StockBox.objects.filter(receipt=receipt, status="terbuat").exists()
        receipt.status = "tersimpan" if all_stored else "released"
        receipt.save(update_fields=["status", "updated_at"])

    notify.to_roles(
        ["gudang", "kepala"], "sampel", f"Pengembalian Sampel {receipt.receipt_no}",
        f"QC ({request.user.name}) mengajukan pengembalian sampel {total_return_qty} {receipt.material.uom}. Menunggu persetujuan Gudang.",
        url=reverse("qc.queue"), level="warn"
    )
    stock.log(request.user, "Sampel QC", f"{sr.number}: QC mengajukan pengembalian sampel {receipt.receipt_no} ({total_return_qty} {receipt.material.uom})")
    flash_ok(request, f"Pengajuan pengembalian sampel {sr.number} ({total_return_qty} {receipt.material.uom}) berhasil diajukan. Menunggu persetujuan Gudang.")
    return redirect("qc.queue")


@roles("gudang", "kepala", "spv")
@require_POST
def sample_return_approve(request, pk):
    """Gudang menyetujui pengembalian sampel QC (stok otomatis bertambah kembali ke muatan box)."""
    with transaction.atomic():
        sr = get_object_or_404(
            SampleReturn.objects.select_for_update().select_related("receipt__material"),
            pk=pk
        )
        if sr.status != "menunggu":
            raise Abort(422, "Pengembalian sampel ini sudah diproses sebelumnya.")

        now = utils.now()
        approval_note = (request.POST.get("note") or "Disetujui staf Gudang").strip().upper()[:500]

        # Tambah stok kembali ke muatan box yang sesuai
        for line in sr.lines.select_for_update():
            box = line.box
            cap = (sr.receipt.material.default_box_capacity if sr.receipt and sr.receipt.material else 150) or 150

            # 1. Kunci ID Muatan Asal: Utamakan box yang tercatat di line, atau cari origin box
            if not box:
                box = _find_sample_origin_box(sr.receipt, line.batch_no)

            # 2. Kunci Kapasitas Maksimal Palet:
            # Palet yang sudah mencapai kapasitas maksimal (cap) DILARANG ditambah sampel lagi!
            if not box or (box.qty + line.qty > cap):
                # Cari muatan lain yang masih muat (qty + line.qty <= cap)
                candidate = (
                    StockBox.objects.select_for_update()
                    .filter(receipt=sr.receipt)
                    .filter(Q(batch_no=line.batch_no) | Q(batch_no__icontains=line.batch_no))
                    .filter(qty__lte=cap - line.qty)
                    .order_by("qty")
                    .first()
                )
                if candidate:
                    box = candidate
                elif not box or box.qty >= cap:
                    box = (
                        StockBox.objects.select_for_update()
                        .filter(receipt=sr.receipt, qty__lte=cap - line.qty)
                        .order_by("qty")
                        .first()
                    )

            if not box:
                raise Invalid(f"Kapasitas muatan penerimaan {sr.receipt.receipt_no} sudah penuh ({cap} {sr.receipt.material.uom}). Tidak dapat mengembalikan sampel.")

            # Perbarui kuantiti muatan
            box.qty += line.qty

            # Jika muatan pecahan (mixed sub-batches), pulihkan rincian batch
            import re
            parts = re.findall(r'([^(+]+?)\s*\(([\d,.]+)\)', box.batch_no)
            if parts and '+' in box.batch_no:
                new_parts = []
                matched = False
                for b_name, b_qty_str in parts:
                    clean_b = b_name.strip()
                    sub_q = int(float(str(b_qty_str).replace(',', '')))
                    if clean_b == line.batch_no and not matched:
                        new_q = sub_q + line.qty
                        matched = True
                    else:
                        new_q = sub_q
                    new_parts.append(f"{clean_b} ({new_q})")
                box.batch_no = " + ".join(new_parts)

            # Pulihkan status jika sebelumnya habis
            if box.status == "habis":
                box.status = "tersimpan" if (box.pallet and box.pallet.location) else "terbuat"

            box.save(update_fields=["qty", "batch_no", "status", "updated_at"])
            line.box = box
            line.save(update_fields=["box"])

            stock.move(
                request.user,
                "inbound",
                box.material_id,
                line.qty,
                box.id,
                sr.receipt.receipt_no,
                f"Pengembalian sampel QC disetujui Gudang: +{line.qty} {box.material.uom} ke muatan {box.barcode} (Batch {line.batch_no})"
            )

        sr.status = "disetujui"
        sr.approved_by = request.user
        sr.approver_name = request.user.name
        sr.approved_at = now
        sr.approval_notes = approval_note
        sr.save()

        # Finalisasi SampleHandover draft jika sampel sebelumnya diambil via scan
        handover = sr.handover or SampleHandover.objects.filter(receipt=sr.receipt).order_by("-id").first()
        if handover and handover.sender_signature == "":
            handover.sender_signature = "SYSTEM"
            handover.sender_note = f"SAMPEL DIKEMBALIKAN KE GUDANG ({sr.number})"
            handover.save(update_fields=["sender_signature", "sender_note", "updated_at"])

        # Opsi A: Saat gudang menyetujui pengembalian sampel QC,
        # dokumen kedatangan otomatis dirilis (Hasil & Rilis QC: Lolos).
        receipt = sr.receipt
        if receipt.status not in ("rejected", "retur"):
            all_stored = not StockBox.objects.filter(receipt=receipt, status="terbuat").exists()
            receipt.status = "tersimpan" if all_stored else "released"
            receipt.save(update_fields=["status", "updated_at"])

    stock.log(request.user, "Sampel QC", f"{sr.number}: Gudang ({request.user.name}) menyetujui pengembalian {sr.return_qty} {sr.receipt.material.uom} sampel {sr.receipt.receipt_no}.")
    notify.to_roles(
        ["qc"], "sampel", f"Pengembalian sampel {sr.receipt.receipt_no} disetujui",
        f"{sr.number}: Gudang ({request.user.name}) telah menyetujui pengembalian {sr.return_qty} {sr.receipt.material.uom} sampel.",
        url=reverse("qc.queue"), level="info"
    )
    flash_ok(request, f"Pengembalian sampel {sr.number} ({sr.return_qty} {sr.receipt.material.uom}) berhasil disetujui. Stok muatan gudang otomatis bertambah kembali.")
    return utils.back(request, "qc.queue")


@roles("gudang", "kepala", "spv")
@require_POST
def sample_return_reject(request, pk):
    """Gudang menolak pengembalian sampel (misal kondisi sampel rusak / tidak sesuai)."""
    with transaction.atomic():
        sr = get_object_or_404(SampleReturn.objects.select_for_update(), pk=pk)
        if sr.status != "menunggu":
            raise Abort(422, "Pengembalian sampel ini sudah diproses sebelumnya.")
        note = (request.POST.get("note") or "Ditolak oleh staf Gudang (sampel rusak/tidak sesuai)").strip().upper()[:500]
        sr.status = "ditolak"
        sr.approved_by = request.user
        sr.approver_name = request.user.name
        sr.approved_at = utils.now()
        sr.approval_notes = note
        sr.save()

    stock.log(request.user, "Sampel QC", f"{sr.number}: Gudang menolak pengembalian sampel {sr.receipt.receipt_no} ({note})")
    flash_ok(request, f"Pengembalian sampel {sr.number} ditolak.")
    return utils.back(request, "qc.queue")


# ================================================================ Berita acara
def _form_blocks(h):
    """Berita acara serah terima sampel sebagai blok spreadsheet (sama dengan halaman cetak)."""
    receipt, uom = h.receipt, h.receipt.material.uom
    status = {"diterima": "SELESAI", "selisih": "SELISIH"}.get(h.status, "MENUNGGU PENYERAHAN GUDANG")
    lines = list(h.lines.all())
    body = [
        [i, ln.batch_no, ln.batch_qty, ln.qty_sent, "-" if ln.qty_received is None else ln.qty_received, ln.note]
        for i, ln in enumerate(lines, start=1)
    ]
    handed = h.status != "dikirim"  # sebelum gudang menyerahkan, kolom "diserahkan" belum bermakna
    body.append(["", "TOTAL", "", h.sent_qty, h.received_qty if handed else "-", ""])
    stamp = lambda t: t.strftime("%d-%m-%Y %H:%M") if t else "-"
    blocks = [("title", "Serah Terima Sampel (QC meminta → Gudang menyerahkan)")]
    if h.verify():
        blocks += [("kv", [("PERINGATAN", " ".join(h.verify()))]), ("gap",)]
    blocks += [
        ("kv", [
            ("No. dokumen", h.number), ("Tanggal", h.created_at.strftime("%d-%m-%Y")),
            ("No. penerimaan", receipt.receipt_no), ("Barang", f"{receipt.material.name} ({receipt.material.code})"),
            ("Supplier", receipt.supplier.name),
            ("Surat jalan / PO", f"{receipt.delivery_note_no or '-'} / {receipt.po_number or '-'}"),
            ("Status", status),
        ]),
        ("gap",),
        ("table", ["No", "Batch", "Jumlah batch", f"Diminta QC ({uom})", f"Diserahkan gudang ({uom})", "Catatan"], body),
        ("gap",),
        ("kv", [("Catatan QC", h.sender_note or "-"), ("Catatan gudang", h.receiver_note or "-")]),
        ("gap",),
        ("kv", [
            ("Diminta oleh", h.sender_name or "-"), ("Waktu & IP QC", f"Shift {h.sender_shift or '-'} · {stamp(h.sender_signed_at)} · IP {h.sender_ip or '-'}"),
            ("Segel QC", h.sender_seal or "-"),
            ("Diserahkan oleh (Gudang)", h.receiver_name or "-"), ("Waktu & IP Gudang", f"Shift {h.receiver_shift or '-'} · {stamp(h.receiver_signed_at)} · IP {h.receiver_ip or '-'}"),
            ("Segel akhir", h.final_seal or "-"),
        ]),
    ]
    return blocks


def _show_ctx(h):
    sample_returns = list(h.receipt.sample_returns.prefetch_related("lines", "returned_by", "approved_by").order_by("-created_at", "-id"))
    latest_return = sample_returns[0] if sample_returns else None
    total_returned = sum(sr.return_qty for sr in sample_returns if sr.status == "disetujui")

    handover_qty_by_batch = {}
    for hl in SampleHandoverLine.objects.filter(handover__receipt=h.receipt):
        handover_qty_by_batch[hl.batch_no] = handover_qty_by_batch.get(hl.batch_no, 0) + hl.qty_sent

    if latest_return:
        for rl in latest_return.lines.all():
            rl.qty_taken = handover_qty_by_batch.get(rl.batch_no, 0)
        total_taken = sum(getattr(rl, "qty_taken", 0) for rl in latest_return.lines.all())
    else:
        total_taken = sum(hl.qty_sent for hl in h.lines.all())

    for hl in h.lines.all():
        hl.qty_taken = hl.qty_sent

    return {
        "h": h,
        "receipt": h.receipt,
        "uom": h.receipt.material.uom,
        "lines": list(latest_return.lines.all()) if latest_return else list(h.lines.all()),
        "problems": h.verify(),
        "done": latest_return.status == "disetujui" if latest_return else False,
        "sample_returns": sample_returns,
        "latest_return": latest_return,
        "total_returned": total_returned,
        "total_taken": total_taken,
    }


@roles("gudang", "qc", "kepala", "spv")
def sample_show(request, pk):
    h = get_object_or_404(SampleHandover.objects.select_related("receipt__material", "receipt__supplier", "sender", "receiver"), pk=pk)
    ctx = _show_ctx(h)
    latest_return = ctx.get("latest_return")
    ctx["can_approve"] = (
        request.user.role in ("gudang", "kepala")
        and latest_return is not None
        and latest_return.status == "menunggu"
    )
    return render(request, "qc/sample_show.html", ctx)


@roles("gudang", "qc", "kepala", "spv")
def sample_print(request, pk):
    h = get_object_or_404(SampleHandover.objects.select_related("receipt__material", "receipt__supplier", "sender", "receiver"), pk=pk)
    # Dokumen serah terima sampel lengkap tersedia setelah gudang menyerahkan & menandatangani.
    if h.status == "dikirim" and export.requested(request):
        raise Abort(403, "Dokumen serah terima sampel tersedia setelah gudang menyerahkan & menandatangani sampel.")
    if export.requested(request):
        return export.form_response(request, f"serah-terima-sampel-{h.number}", "Serah Terima Sampel", _form_blocks(h))
    return render(request, "qc/sample_print.html", _show_ctx(h))
