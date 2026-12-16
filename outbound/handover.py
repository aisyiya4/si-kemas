"""Serah terima Gudang -> Produksi dengan scan muatan, hitung buta, tanda tangan, dan segel anti-manipulasi.

Urutan:
  1. Gudang memindai tiap muatan yang akan dikirim (``dispatch_scan``).
  2. Gudang menandatangani + konfirmasi password (``dispatch_sign``): stok berkurang, segel pengirim dibuat.
  3. Produksi memindai muatan yang benar-benar diterima TANPA melihat jumlah yang dikirim (``receive_scan``).
  4. Produksi melihat ringkasan (``receive_summary``), lalu menandatangani + konfirmasi password
     (``receive_sign``): segel akhir dibuat; muatan yang tak terpindai menjadi *selisih* dan gudang + kepala
     diberi tahu seketika.
  5. Selisih diselesaikan per muatan (``line_resolve``): ditemukan kembali (scan ulang) atau dinyatakan hilang
     (hanya Supervisor).
"""
import datetime
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import User
from core import export, integrity, notify, stock, utils
from core.decorators import roles
from core.exceptions import Abort, Invalid
from core.utils import flash_error, flash_ok, payload
from inbound.models import StockBox

from .models import Allocation, Handover, HandoverExtraScan, HandoverLine, ProductionRequest

MIN_NOTE = 5


# ---------------------------------------------------------------- helper
def _signature(data) -> str:
    try:
        return integrity.clean_signature(data.get("signature"))
    except integrity.BadSignature as exc:
        raise Invalid(str(exc))


def _confirm_password(request, data) -> None:
    """Tanda tangan sah hanya bila pemilik akun mengetik ulang passwordnya (sesi yang tertinggal tak bisa dipakai menandatangani)."""
    if not request.user.check_password(str(data.get("password") or "")):
        raise Invalid("Password salah. Masukkan password akun Anda untuk mengesahkan tanda tangan.")


def _own_request(request, pk, *, require=None) -> ProductionRequest:
    req = get_object_or_404(ProductionRequest.objects.select_related("requested_by"), pk=pk)
    # Seluruh tim produksi berhak mengakses dan menerima permintaan
    if require and req.status not in require:
        raise Abort(422, "Permintaan tidak berada pada tahap yang sesuai.")
    return req


def _progress(handover) -> dict:
    lines = list(handover.lines.all())
    return {"scanned": len(lines), "qty": sum(l.qty for l in lines)}


def _json_ok(message, **extra):
    return JsonResponse({"ok": True, "message": message, **extra})


# ================================================================ 1-2. Gudang: kirim
def _execute_auto_dispatch(req, user, request=None):
    """
    Otomatis mengirim barang saat double check scan muatan terakhir oleh gudang selesai.
    Mengurangi stok muatan, membuat dokumen serah terima (Handover), dan menandai status 'dikirim'.
    """
    now = utils.now()
    with transaction.atomic():
        req = ProductionRequest.objects.select_for_update().get(pk=req.pk)
        handover = Handover.objects.select_for_update().filter(request=req).first()
        if handover is None:
            try:
                bon_no = req.request_no if not Handover.objects.filter(number=req.request_no).exists() else stock.number("HV", Handover)
                handover = Handover.objects.create(number=bon_no, request=req)
            except IntegrityError:
                handover = Handover.objects.get(request=req)

        allocs = list(Allocation.objects.select_related("item__material", "stock_box").filter(item__request=req, status="terverifikasi"))
        for alloc in allocs:
            box = StockBox.objects.select_for_update().get(pk=alloc.stock_box_id)
            if box.qty < alloc.qty:
                raise Invalid(f"Stok muatan {box.barcode} tidak cukup ({box.qty} < {alloc.qty}).")

            # Aturan Bersih Palet: Jika sisa di palet <= 5 pcs (misal sisa sampel),
            # ikutkan sisa tersebut ke produksi agar palet langsung kosong (0 pcs) dan siap digunakan kembali
            actual_take = alloc.qty
            rem = box.qty - alloc.qty
            if 0 < rem <= 5:
                actual_take = box.qty
                alloc.qty = actual_take

            box.qty -= actual_take
            box.save()
            stock.move(user, "outbound", box.material_id, -actual_take, box.id, req.request_no, f"Diserahkan ke {req.department} ({handover.number})")
            stock.release_if_empty(box)
            alloc.status, alloc.handed_over_at = "diserahkan", now
            alloc.save()
            line, _ = HandoverLine.objects.get_or_create(
                handover=handover, allocation=alloc,
                defaults={
                    "box": alloc.stock_box, "material": alloc.item.material,
                    "barcode": alloc.stock_box.barcode, "qty": actual_take, "status": "dikirim",
                    "scanned_out_at": now, "scanned_out_by": user,
                }
            )
            line.qty = actual_take
            line.status = "dikirim"
            line.save()

        handover.expected_boxes = len(allocs)
        handover.expected_qty = sum(a.qty for a in allocs)
        handover.sender, handover.sender_name = user, user.name
        handover.sender_shift = request.session.get("shift_code", "") if request else ""
        sender_sig = ""
        if getattr(user, "signature", None):
            try:
                with user.signature.open("rb") as f:
                    sender_sig = "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
            except Exception:
                sender_sig = user.signature.url if hasattr(user.signature, "url") else ""
        handover.sender_signature, handover.sender_signed_at = sender_sig, now
        handover.sender_ip = utils.client_ip(request) if request else ""
        handover.chk_no_defect = getattr(req, "chk_no_defect", False)
        handover.chk_qty_match = getattr(req, "chk_qty_match", False)
        handover.chk_no_pest = getattr(req, "chk_no_pest", False)
        handover.chk_clean_halal = getattr(req, "chk_clean_halal", False)
        handover.checklist_checked_at = now
        handover.status = "dikirim"
        handover.sender_seal = handover.compute_sender_seal()
        handover.save()

        req.status = "dikirim"
        req.save()

    stock.log(user, "Serah Terima", f"{handover.number}: {handover.expected_boxes} muatan ({handover.expected_qty} unit) otomatis dikirim ke {req.department} untuk {req.request_no}. Segel {handover.sender_seal[:12]}")
    notify.to_roles(
        ["produksi"], "kirim", f"Barang {req.request_no} otomatis dikirim",
        f"{handover.expected_boxes} muatan dari gudang ({user.name}). Silakan langsung scan pengecekan barang.",
        url=reverse("handover.receive", args=[req.pk]), level="warn",
    )
    return handover


@roles("gudang", "kepala", "spv", feature="outbound.dispatch")
def dispatch_page(request, pk):
    req = _own_request(request, pk)
    if req.status in ("dikirim", "selesai"):
        return redirect("outbound.show", pk=req.pk)
    if req.status in ("double_check", "siap_dikirim"):
        left = Allocation.objects.filter(item__request=req, status="dialokasikan").count()
        if left > 0:
            flash_error(request, f"Masih ada {left} muatan yang belum di-scan verifikasi.")
            return redirect("outbound.show", pk=req.pk)
        if not (req.chk_no_defect and req.chk_qty_match and req.chk_no_pest and req.chk_clean_halal):
            flash_error(request, "Lengkapi seluruh Checklist Kondisi terlebih dahulu sebelum mengirim.")
            return redirect("outbound.show", pk=req.pk)
        _execute_auto_dispatch(req, request.user, request)
        flash_ok(request, f"Permintaan {req.request_no} berhasil dikirim ke Produksi.")
        return redirect("outbound.show", pk=req.pk)
    raise Abort(422, "Permintaan belum siap dikirim. Selesaikan double check terlebih dahulu.")


@roles("gudang")
@require_POST
def dispatch_scan(request, pk):
    stock.assert_not_frozen()
    req = _own_request(request, pk, require=["siap_dikirim"])
    barcode = str(payload(request).get("barcode") or "").strip()
    if not barcode:
        raise Invalid("Barcode muatan wajib diisi.")

    alloc = Allocation.objects.select_related("stock_box", "item__material").filter(item__request=req, status="terverifikasi", stock_box__barcode=barcode).first()
    if not alloc:
        raise Invalid(f"Muatan {barcode} tidak ada dalam daftar serah terima permintaan ini.")

    with transaction.atomic():
        handover = Handover.objects.filter(request=req).first()
        if handover is None:
            try:
                bon_no = req.request_no if not Handover.objects.filter(number=req.request_no).exists() else stock.number("HV", Handover)
                handover = Handover.objects.create(number=bon_no, request=req)
            except IntegrityError:
                handover = Handover.objects.get(request=req)
        if HandoverLine.objects.filter(allocation=alloc).exists():
            raise Invalid(f"Muatan {barcode} sudah dipindai.")
        HandoverLine.objects.create(
            handover=handover, allocation=alloc, box=alloc.stock_box, material=alloc.item.material,
            barcode=alloc.stock_box.barcode, qty=alloc.qty, status="siap",
            scanned_out_at=utils.now(), scanned_out_by=request.user,
        )

    total = Allocation.objects.filter(item__request=req, status="terverifikasi").count()
    prog = _progress(handover)
    return _json_ok(
        f"Muatan {barcode} dipindai ({alloc.qty} {alloc.item.material.uom}).",
        left=total - prog["scanned"], total=total, scanned=prog["scanned"], qty=prog["qty"],
        line={"barcode": barcode, "material": alloc.item.material.name, "qty": alloc.qty},
    )


@roles("gudang", "kepala")
@require_POST
def dispatch_sign(request, pk):
    stock.assert_not_frozen()
    req = get_object_or_404(ProductionRequest, pk=pk)
    if req.status != "siap_dikirim":
        raise Abort(422, "Permintaan tidak berstatus siap dikirim.")
    handover = _execute_auto_dispatch(req, request.user, request)
    return _json_ok("Pengiriman berhasil diproses. Stok berkurang otomatis.", redirect=reverse("handover.show", args=[handover.pk]))


# ================================================================ 3-4. Produksi: hitung & terima
def _receivable(request, pk):
    if request.user.role not in ("produksi", "kepala"):
        raise Abort(403, "Hanya Tim Produksi atau Superadmin yang dapat menerima barang.")
    req = _own_request(request, pk)
    handover = get_object_or_404(Handover, request=req)
    return req, handover


@roles("produksi", "kepala", feature="requests.confirm")
def receive_page(request, pk):
    req, handover = _receivable(request, pk)
    if handover.status != "dikirim":
        return redirect("handover.show", pk=handover.pk)
    scanned = list(handover.lines.filter(received_at__isnull=False).select_related("material").order_by("-received_at"))
    return render(request, "handover/receive.html", {
        "req": req, "handover": handover, "scanned": scanned,
        "extras": list(handover.extra_scans.all()),
        "counted": len(scanned), "counted_qty": sum(l.qty for l in scanned),
    })


@roles("produksi", "kepala")
@require_POST
def receive_scan(request, pk):
    req, handover = _receivable(request, pk)
    if handover.status != "dikirim":
        raise Abort(422, "Penerimaan sudah ditandatangani / selesai.")
    barcode = str(payload(request).get("barcode") or "").strip()
    if not barcode:
        raise Invalid("Barcode muatan wajib diisi.")

    with transaction.atomic():
        line = handover.lines.select_for_update().select_related("material").filter(barcode=barcode).first()
        if line is None:
            if not StockBox.objects.filter(barcode=barcode).exists():
                raise Invalid(f"Barcode {barcode} tidak dikenal.")
            HandoverExtraScan.objects.get_or_create(handover=handover, barcode=barcode, defaults={"scanned_by": request.user, "scanned_at": utils.now()})
            stock.log(request.user, "Serah Terima", f"{handover.number}: produksi memindai muatan asing {barcode} (bukan bagian pengiriman)")
            return JsonResponse({"ok": False, "extra": True, "message": f"Muatan {barcode} BUKAN bagian dari pengiriman ini. Dicatat sebagai muatan asing."}, status=422)
        if line.received_at:
            raise Invalid(f"Muatan {barcode} sudah dipindai.")
        line.received_at, line.received_by, line.status = utils.now(), request.user, "diterima"
        line.save()

        got = list(handover.lines.select_for_update().filter(received_at__isnull=False))
        has_extra = handover.extra_scans.exists()
        is_all_matched = (len(got) == handover.expected_boxes and not has_extra)

        if is_all_matched:
            # OTOMATIS SELESAI DITERIMA: Semua muatan cocok 100%!
            now = utils.now()
            handover.counted_boxes, handover.counted_qty = len(got), sum(l.qty for l in got)
            handover.receiver, handover.receiver_name = request.user, request.user.name
            handover.receiver_shift = request.session.get("shift_code", "")
            handover.receiver_signed_at = now
            handover.receiver_ip = utils.client_ip(request)
            handover.status = "selesai"
            handover.final_seal = handover.compute_final_seal()
            handover.save()

            req.status = "selesai"
            req.save()

            stock.log(request.user, "Serah Terima", f"{handover.number}: cocok 100% — {handover.counted_boxes} muatan otomatis selesai diterima oleh {req.department} ({request.user.name}). Segel {handover.final_seal[:12]}")
            notify.to_roles(
                ["gudang", "kepala"], "kirim", f"Serah terima {handover.number} selesai (cocok)",
                f"{handover.counted_boxes} muatan telah selesai dicek dan diterima oleh {req.department} ({request.user.name}).",
                url=reverse("handover.show", args=[handover.pk]), level="ok",
            )
            return _json_ok(
                f"Muatan {barcode} terhitung. Seluruh {handover.expected_boxes} muatan 100% cocok! Penerimaan otomatis selesai.",
                counted=len(got),
                qty=sum(l.qty for l in got),
                auto_completed=True,
                redirect=reverse("handover.show", args=[handover.pk]),
                line={"barcode": barcode, "material": line.material.name, "qty": line.qty},
            )

    left = handover.expected_boxes - len(got)
    return _json_ok(
        f"Muatan {barcode} terhitung ({line.qty} {line.material.uom}). Sisa {left} muatan.",
        counted=len(got), qty=sum(l.qty for l in got),
        auto_completed=False,
        line={"barcode": barcode, "material": line.material.name, "qty": line.qty},
    )


@roles("produksi", "kepala")
def receive_summary(request, pk):
    """Ungkap perbandingan dikirim vs terhitung. Sebelum tahap ini produksi tidak melihat jumlah yang dikirim."""
    req, handover = _receivable(request, pk)
    lines = list(handover.lines.select_related("material"))
    got = [l for l in lines if l.received_at]
    missing = [l for l in lines if not l.received_at]
    return JsonResponse({
        "ok": True,
        "expected_boxes": handover.expected_boxes, "expected_qty": handover.expected_qty,
        "counted_boxes": len(got), "counted_qty": sum(l.qty for l in got),
        "match": not missing,
        "missing": [{"barcode": l.barcode, "material": l.material.name, "qty": l.qty} for l in missing],
        "extras": [x.barcode for x in handover.extra_scans.all()],
    })


@roles("produksi", "kepala")
@require_POST
def receive_sign(request, pk):
    data = payload(request)
    signature = ""
    raw_sig = data.get("signature")
    if "signature" in data and raw_sig != "stored":
        signature = _signature(data)
    elif getattr(request.user, "signature", None):
        try:
            with request.user.signature.open("rb") as f:
                signature = "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
        except Exception:
            signature = request.user.signature.url if hasattr(request.user.signature, "url") else ""
    elif raw_sig == "stored":
        raise Invalid("Tanda tangan digital profil belum diatur. Goreskan tanda tangan pada kanvas.")

    if "password" in data:
        _confirm_password(request, data)
    note = str(data.get("note") or "").strip()[:500]

    with transaction.atomic():
        req, handover = _receivable(request, pk)
        handover = Handover.objects.select_for_update().get(pk=handover.pk)
        if handover.status != "dikirim":
            raise Abort(422, "Penerimaan sudah ditandatangani.")
        lines = list(handover.lines.select_for_update())
        missing = [l for l in lines if not l.received_at]
        extras = handover.extra_scans.count()
        if (missing or extras) and len(note) < MIN_NOTE:
            raise Invalid("Ada selisih / muatan asing. Tulis catatan penyebab (min. 5 karakter) sebelum menandatangani.")

        for line in missing:
            line.status = "selisih"
            line.save()
        now = utils.now()
        got = [l for l in lines if l.received_at]
        handover.counted_boxes, handover.counted_qty = len(got), sum(l.qty for l in got)
        handover.receiver, handover.receiver_name = request.user, request.user.name
        handover.receiver_shift = request.session.get("shift_code", "")
        handover.receiver_signature, handover.receiver_signed_at = signature, now
        handover.receiver_ip = utils.client_ip(request)
        handover.receiver_note = note
        handover.status = "selisih" if missing else "selesai"
        handover.final_seal = handover.compute_final_seal()
        handover.save()
        req.status = "selesai"
        req.save()

    url = reverse("handover.show", args=[handover.pk])
    if missing:
        codes = ", ".join(l.barcode for l in missing[:3]) + (f" +{len(missing) - 3} lainnya" if len(missing) > 3 else "")
        stock.log(request.user, "Serah Terima", f"{handover.number}: SELISIH — dikirim {handover.expected_boxes} muatan, diterima {handover.counted_boxes} (hilang: {codes}). Segel {handover.final_seal[:12]}")
        notify.to_roles(
            ["gudang", "kepala"], "selisih", f"SELISIH serah terima {handover.number}",
            f"Dikirim {handover.expected_boxes} muatan, produksi menghitung {handover.counted_boxes}. Muatan tak terpindai: {codes}. Catatan: {note}",
            url=url, level="danger",
        )
        message = f"Ditandatangani. Selisih {len(missing)} muatan dilaporkan ke gudang dan supervisor."
    else:
        stock.log(request.user, "Serah Terima", f"{handover.number}: cocok — {handover.counted_boxes} muatan diterima {req.department}. Segel {handover.final_seal[:12]}")
        notify.to_roles(["gudang"], "kirim", f"Serah terima {handover.number} cocok", f"{handover.counted_boxes} muatan diterima {req.department} ({request.user.name}).", url=url, level="ok")
        message = "Penerimaan ditandatangani. Jumlah cocok."
    return _json_ok(message, redirect=url)


# ================================================================ Daftar & bukti serah terima
@roles("produksi", "gudang", "kepala", "spv")
def handover_index(request):
    """Daftar & Bukti Serah Terima (BAST) Barang Keluar."""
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

    date_from_str = date_from.isoformat() if date_from else ""
    date_to_str = date_to.isoformat() if date_to else ""
    date_str = date_from_str if (date_from and date_from == date_to) else (date_param or today.isoformat())

    base_qs = (
        Handover.objects.select_related("request", "request__requested_by", "sender", "receiver")
        .prefetch_related("lines__material")
        .order_by("-created_at", "-id")
    )
    if request.user.role == "produksi":
        base_qs = base_qs.filter(request__requested_by=request.user)

    if date_from and date_to:
        base_qs = base_qs.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)

    total_count = base_qs.count()
    count_dikirim = base_qs.filter(status="dikirim").count()
    count_selesai = base_qs.filter(status="selesai").count()
    count_selisih = base_qs.filter(status="selisih").count()
    count_selisih_selesai = base_qs.filter(status="selisih_selesai").count()

    filters = [
        ("", "Semua Status", total_count),
        ("dikirim", "Dikirim", count_dikirim),
        ("selesai", "Selesai", count_selesai),
        ("selisih", "Selisih", count_selisih),
        ("selisih_selesai", "Selisih Selesai", count_selisih_selesai),
    ]

    status = (request.GET.get("status") or "").strip()
    qs = base_qs
    if status:
        qs = qs.filter(status=status)

    paginator = Paginator(qs, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(request, "handover/index.html", {
        "handovers": page_obj,
        "page_obj": page_obj,
        "filters": filters,
        "status": status,
        "date_from": date_from_str,
        "date_to": date_to_str,
        "date_str": date_str,
    })


@roles("gudang", "kepala", "spv", feature="outbound.print_doc")
def handover_daily_print(request):
    """Cetak bukti serah terima per hari (rekap & lembar serah terima harian). ?date=YYYY-MM-DD"""
    date_str = (request.GET.get("date") or "").strip()
    try:
        target_date = datetime.date.fromisoformat(date_str) if date_str else utils.today()
    except ValueError:
        target_date = utils.today()

    prev_date = target_date - datetime.timedelta(days=1)
    next_date = target_date + datetime.timedelta(days=1)

    qs = Handover.objects.select_related(
        "request", "request__requested_by", "sender", "receiver"
    ).prefetch_related(
        "lines__material", "lines__box__receipt__supplier", "extra_scans"
    ).filter(created_at__date=target_date)

    if request.user.role == "produksi":
        qs = qs.filter(request__requested_by=request.user)

    department = (request.GET.get("department") or "").strip()
    if department:
        qs = qs.filter(request__department=department)

    status = (request.GET.get("status") or "").strip()
    if status:
        qs = qs.filter(status=status)

    handovers = list(qs.order_by("created_at", "id"))

    # Ekspor Excel bila diminta
    fmt = export.requested(request)
    if fmt:
        headers = ["No", "No. Permintaan", "Barcode Muatan", "Kode Barang", "Nama Barang", "Qty", "Satuan"]
        rows = []
        no = 1
        for h in handovers:
            for l in h.lines.all():
                rows.append([
                    no,
                    h.request.request_no,
                    l.barcode,
                    l.material.code,
                    l.material.name,
                    l.qty,
                    l.material.uom,
                ])
                no += 1
        filename = f"rekap-bukti-serah-terima-{target_date.isoformat()}"
        title = f"Rekap Bukti Serah Terima Harian ({target_date.strftime('%d-%m-%Y')})"
        return export.response(request, filename, title, headers, rows, fmt)

    total_handovers = len(handovers)
    total_expected_boxes = sum(h.expected_boxes for h in handovers)
    total_expected_qty = sum(h.expected_qty for h in handovers)
    total_counted_boxes = sum(h.counted_boxes for h in handovers if h.status != "dikirim")
    total_counted_qty = sum(h.counted_qty for h in handovers if h.status != "dikirim")
    count_selesai = sum(1 for h in handovers if h.status == "selesai")
    count_selisih = sum(1 for h in handovers if h.status in ("selisih", "selisih_selesai"))
    count_dikirim = sum(1 for h in handovers if h.status == "dikirim")

    departments = list(
        ProductionRequest.objects.values_list("department", flat=True).distinct().order_by("department")
    )
    mode = request.GET.get("mode", "rekap")

    return render(request, "handover/daily_print.html", {
        "target_date": target_date,
        "date_str": target_date.isoformat(),
        "prev_date_str": prev_date.isoformat(),
        "next_date_str": next_date.isoformat(),
        "today_str": utils.today().isoformat(),
        "handovers": handovers,
        "total_handovers": total_handovers,
        "total_expected_boxes": total_expected_boxes,
        "total_expected_qty": total_expected_qty,
        "total_counted_boxes": total_counted_boxes,
        "total_counted_qty": total_counted_qty,
        "count_selesai": count_selesai,
        "count_selisih": count_selisih,
        "count_dikirim": count_dikirim,
        "selected_dept": department,
        "selected_status": status,
        "departments": departments,
        "mode": mode,
        "spv_user": User.objects.filter(role__in=["spv", "kepala"]).order_by("id").first(),
    })


@roles("gudang", "kepala", "spv", feature="outbound.print_doc")
def handover_print(request, pk):
    """Cetak lembar satu dokumen bukti serah terima."""
    h = get_object_or_404(
        Handover.objects.select_related("request", "request__requested_by", "sender", "receiver"),
        pk=pk,
    )
    # Seluruh tim produksi berhak mengakses bukti serah terima
    pass

    lines = list(h.lines.select_related("material", "box", "box__receipt__supplier").order_by("id"))
    extras = list(h.extra_scans.all())
    problems = h.verify()

    if export.requested(request):
        headers = ["No", "Barcode Muatan", "Kode Barang", "Nama Barang", "Qty", "Satuan", "Status", "Keterangan"]
        rows = [
            [
                i + 1,
                ln.barcode,
                ln.material.code,
                ln.material.name,
                ln.qty,
                ln.material.uom,
                ln.status,
                ln.resolution_note or (ln.received_at.strftime("%H:%M") if ln.received_at else ""),
            ]
            for i, ln in enumerate(lines)
        ]
        return export.response(
            request,
            f"bukti-serah-terima-{h.number}",
            f"Bukti Serah Terima {h.number}",
            headers,
            rows,
            export.requested(request),
        )

    return render(request, "handover/print.html", {
        "h": h,
        "req": h.request,
        "lines": lines,
        "extras": extras,
        "problems": problems,
        "spv_user": User.objects.filter(role__in=["spv", "kepala"]).order_by("id").first(),
    })


@roles("produksi", "gudang", "kepala")
def handover_show(request, pk):
    handover = get_object_or_404(Handover.objects.select_related("request", "request__requested_by"), pk=pk)
    # Seluruh tim produksi berhak mengakses berita acara
    pass
    lines = list(handover.lines.select_related("material", "box"))
    open_lines = [l for l in lines if l.status == "selisih"]
    return render(request, "handover/show.html", {
        "h": handover, "req": handover.request, "lines": lines, "extras": list(handover.extra_scans.all()),
        "problems": handover.verify(), "open_lines": open_lines,
        "can_resolve": request.user.role in ("gudang", "kepala") and bool(open_lines),
        "can_write_off": request.user.role == "kepala",
        "can_receive": request.user.role == "produksi" and handover.status == "dikirim",
    })


# ================================================================ Ekspor selisih serah terima
@roles("gudang", "kepala", "spv", feature="outbound.print_doc")
def discrepancy_export(request):
    """Semua muatan bermasalah pada berita acara (selisih terbuka, ditemukan kembali, hilang). ?status= untuk menyaring."""
    fmt = export.requested(request) or "xlsx"
    status = request.GET.get("status")
    allowed = ("selisih", "ditemukan", "hilang")
    lines = HandoverLine.objects.select_related("handover__request", "material", "resolved_by").filter(status__in=allowed)
    if status in allowed:
        lines = lines.filter(status=status)
    labels = {"selisih": "Selisih (belum selesai)", "ditemukan": "Ditemukan kembali", "hilang": "Dinyatakan hilang"}
    headers = ["No. BA", "Permintaan", "Departemen", "Barcode muatan", "Kode barang", "Barang", "Qty", "Status", "Dikirim", "Catatan penerima", "Catatan penyelesaian", "Diselesaikan oleh", "Waktu selesai"]
    rows = [
        [
            ln.handover.number, ln.handover.request.request_no, ln.handover.request.department, ln.barcode, ln.material.code, ln.material.name,
            ln.qty, labels.get(ln.status, ln.status), ln.scanned_out_at, ln.handover.receiver_note, ln.resolution_note,
            ln.resolved_by.name if ln.resolved_by_id else "", ln.resolved_at,
        ]
        for ln in lines.order_by("-handover__created_at", "id")
    ]
    return export.response(request, "selisih-serah-terima", "Selisih Serah Terima", headers, rows, fmt)


# ================================================================ 5. Penyelesaian selisih
@roles("gudang", "kepala", "spv")
@require_POST
def line_resolve(request, pk, line_pk):
    handover = get_object_or_404(Handover.objects.select_related("request"), pk=pk)
    data = payload(request)
    decision = str(data.get("decision") or "")
    note = str(data.get("note") or "").strip()[:300]
    if decision not in ("ditemukan", "hilang"):
        raise Invalid("Keputusan tidak valid.")
    if len(note) < MIN_NOTE:
        raise Invalid("Catatan penyelesaian wajib diisi (min. 5 karakter).")
    if decision == "hilang" and request.user.role not in ("kepala", "spv"):
        raise Abort(403, "Hanya Superadmin / Supervisor yang dapat menyatakan muatan hilang (penghapusan stok).")

    with transaction.atomic():
        line = get_object_or_404(HandoverLine.objects.select_for_update().select_related("box", "material"), pk=line_pk, handover=handover)
        if line.status != "selisih":
            raise Abort(422, "Muatan ini tidak berstatus selisih.")
        if decision == "ditemukan":
            stock.assert_not_frozen()
            if str(data.get("barcode") or "").strip() != line.barcode:
                raise Invalid(f"Pindai barcode muatan {line.barcode} untuk membuktikan muatan benar-benar kembali ke gudang.")
            box = StockBox.objects.select_for_update().get(pk=line.box_id)
            box.qty += line.qty
            box.status = "tersimpan"
            box.save()
            stock.move(request.user, "adjustment", box.material_id, line.qty, box.id, handover.number, f"Selisih ditemukan kembali: {note}")
        line.status = decision
        line.resolution_note, line.resolved_by, line.resolved_at = note, request.user, utils.now()
        line.save()
        if not handover.lines.filter(status="selisih").exists():
            handover.status = "selisih_selesai"
            handover.save()

    verb = "ditemukan kembali di gudang" if decision == "ditemukan" else "dinyatakan HILANG"
    stock.log(request.user, "Serah Terima", f"{handover.number}: muatan {line.barcode} {verb} ({note})")
    notify.to_roles(["kepala"], "selisih", f"Selisih {handover.number} diselesaikan", f"Muatan {line.barcode} {verb} oleh {request.user.name}. {note}", url=reverse("handover.show", args=[handover.pk]), level="warn" if decision == "hilang" else "ok", exclude=request.user)
    notify.to_roles(["produksi"], "selisih", f"Selisih {handover.number} diselesaikan", f"Muatan {line.barcode} {verb}.", url=reverse("handover.show", args=[handover.pk]))
    return _json_ok(f"Muatan {line.barcode} {verb}.")
