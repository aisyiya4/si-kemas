import re

from django import forms
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core import export, stock, utils
from core.decorators import roles
from core.exceptions import Abort, Invalid
from core.utils import flash_error, flash_info, flash_ok
from inbound.models import Receipt

from .models import CHECKS, QcInspection, QcSample, SampleHandover, SupplierReturn


def _receipt_qs():
    return Receipt.objects.select_related("material", "supplier").prefetch_related("qc_inspections")


def _batches(receipt):
    out = {}
    for sp in receipt.stock_boxes.all():
        b_no = (sp.batch_no or "-").strip()
        parts = re.findall(r'([^(+]+?)\s*\(([\d,.]+)\)', b_no)
        if parts and '+' in b_no:
            for sub_b, sub_q in parts:
                clean_b = sub_b.strip().upper()
                clean_q = int(float(str(sub_q).replace(',', '')))
                b = out.setdefault(clean_b, {"batch_no": clean_b, "qty": 0, "boxes": 0, "expiry": None})
                b["qty"] += clean_q
                b["boxes"] += 1
        else:
            clean_b = b_no.upper()
            b = out.setdefault(clean_b, {"batch_no": clean_b, "qty": 0, "boxes": 0, "expiry": None})
            b["qty"] += sp.qty
            b["boxes"] += 1
    res = list(out.values())
    res.sort(key=lambda x: x["batch_no"])
    return res


def _consolidate_checklist_batches(raw_samples, sample_map=None):
    """
    Menggabungkan muatan batch campuran (mis. '12345 (50) + 123456 (50)')
    ke masing-masing nomor batch induknya agar tidak terpisah menjadi baris tersendiri di checklist.
    """
    if sample_map is None:
        sample_map = {}
    consolidated = {}
    for s in raw_samples:
        b_no = (getattr(s, "batch_no", None) or (s.get("batch_no") if isinstance(s, dict) else "") or "-").strip()
        b_qty = getattr(s, "batch_qty", None) or (s.get("batch_qty") if isinstance(s, dict) else 0) or 0
        s_qty = getattr(s, "sample_qty", None) if hasattr(s, "sample_qty") else (s.get("sample_qty") if isinstance(s, dict) else 0)
        d_qty = getattr(s, "defect_qty", None) if hasattr(s, "defect_qty") else (s.get("defect_qty") if isinstance(s, dict) else "-")
        notes = getattr(s, "notes", "") if hasattr(s, "notes") else (s.get("notes") if isinstance(s, dict) else "")

        parts = re.findall(r'([^(+]+?)\s*\(([\d,.]+)\)', b_no)
        if parts and '+' in b_no:
            for sub_b, sub_q in parts:
                clean_b = sub_b.strip().upper()
                clean_q = int(float(str(sub_q).replace(',', '')))
                if clean_b not in consolidated:
                    consolidated[clean_b] = {
                        "batch_no": clean_b,
                        "batch_qty": 0,
                        "sample_qty": sample_map.get(clean_b, 0),
                        "defect_qty": d_qty or "-",
                        "notes": notes or "",
                    }
                consolidated[clean_b]["batch_qty"] += clean_q
        else:
            clean_b = b_no.upper()
            if clean_b not in consolidated:
                consolidated[clean_b] = {
                    "batch_no": clean_b,
                    "batch_qty": 0,
                    "sample_qty": sample_map.get(clean_b, 0),
                    "defect_qty": d_qty or "-",
                    "notes": notes or "",
                }
            consolidated[clean_b]["batch_qty"] += int(b_qty)
            if s_qty and str(s_qty).isdigit() and int(s_qty) > 0:
                consolidated[clean_b]["sample_qty"] = int(s_qty)
            elif s_qty and s_qty != "-":
                consolidated[clean_b]["sample_qty"] = s_qty

    result = list(consolidated.values())
    result.sort(key=lambda x: x["batch_no"])
    return result


# ---------------------------------------------------------------- 1. Antrean QC
# Status penerimaan yang sampelnya boleh diserahkan ke QC (sama dengan qc.sample.SAMPLEABLE).
SAMPLEABLE = ("menunggu_qc", "tersimpan")


@roles("qc", "kepala", "gudang", "spv", feature="qc_inspect.print")
def queue(request, default_tab=""):
    """Antrean QC terpadu: Pemeriksaan QC & Serah Terima Sampel (Gudang ↔ QC).

    Pemeriksaan QC dan serah terima sampel adalah satu rangkaian kerja, sehingga disatukan
    dalam satu halaman terpadu: QC menentukan sampel, gudang menyerahkan fisik sampel,
    QC memeriksa, dan riwayat seluruh serah terima sampel dapat dipantau & diekspor langsung di sini.
    """
    from django.core.paginator import Paginator
    from django.db.models import Q

    current_name = getattr(getattr(request, "resolver_match", None), "url_name", "") or ""
    active_tab = request.GET.get("tab") or default_tab or ""

    is_history_page = True
    heading = "Antrean Inspeksi & Sampel Menunggu" if active_tab == "menunggu" else "Dokumen Serah Terima & Sampling"

    # 2. Serah Terima Sampel
    qs = SampleHandover.objects.select_related("receipt__material", "receipt__supplier")
    counts = {st: qs.filter(status=st).count() for st in ("dikirim", "diterima", "selisih")}
    sample_status = request.GET.get("status") or None
    shown_samples = qs.filter(status=sample_status) if sample_status in counts else qs

    # 1. Antrean & Pemeriksaan QC
    # Masuk antrean jika sudah tersimpan di gudang ATAU sampelnya sudah diambil/diserahkan
    sampled_receipt_ids = set(qs.values_list("receipt_id", flat=True))
    waiting = [
        r for r in _receipt_qs()
        .filter(Q(status="tersimpan") | Q(status="menunggu_qc", id__in=sampled_receipt_ids))
        .order_by("created_at", "id")
        if r.material and r.material.requires_qc
    ]
    approval = _receipt_qs().filter(status="menunggu_approval").order_by("-created_at")
    done = list(
        QcInspection.objects.select_related("receipt__material", "receipt__supplier", "inspector")
        .prefetch_related("receipt__sample_handovers")
        .order_by("-created_at", "-id")[:50]
    )

    pending_samples = list(qs.filter(status="dikirim").order_by("created_at", "id"))
    from .models import SampleReturn
    pending_returns = list(
        SampleReturn.objects.filter(status="menunggu")
        .select_related("receipt__material", "receipt__supplier", "returned_by")
        .prefetch_related("lines")
        .order_by("created_at", "id")
    )
    handled_receipt_ids = set(qs.values_list("receipt_id", flat=True))
    ready_samples = [
        r for r in Receipt.objects.select_related("material", "supplier")
        .filter(status__in=SAMPLEABLE).order_by("created_at", "id")
        if r.id not in handled_receipt_ids and r.material and r.material.requires_qc
    ]

    # Penerimaan yang sudah dicek/diambil sampelnya oleh QC, siap diinput penyerahan sampling ke gudang
    form_submitted_ids = set(
        qs.exclude(sender_note="SAMPEL DIAMBIL VIA SCAN", sender_signature="").values_list("receipt_id", flat=True)
    )
    # Kecualikan juga penerimaan yang sampelnya sudah dikembalikan ke gudang (SampleReturn disetujui)
    returned_receipt_ids = set(
        SampleReturn.objects.filter(status="disetujui").values_list("receipt_id", flat=True)
    )
    handover_ready_ids = (handled_receipt_ids - form_submitted_ids) - returned_receipt_ids
    handover_ready_samples = list(
        Receipt.objects.select_related("material", "supplier")
        .filter(id__in=handover_ready_ids)
        .order_by("created_at", "id")
    )

    sample_page = Paginator(shown_samples.order_by("-created_at", "-id"), 15).get_page(request.GET.get("page"))
    labels = [("", "Semua"), ("dikirim", "Menunggu diserahkan"), ("diterima", "Selesai"), ("selisih", "Selisih")]
    sample_filters = [(k, l, sum(counts.values()) if not k else counts.get(k, 0)) for k, l in labels]

    # Filter pencarian & tanggal untuk Riwayat Terpadu
    q = (request.GET.get("q") or "").strip()
    date_from = request.GET.get("from") or None
    date_to = request.GET.get("to") or None

    insp_qs = (
        QcInspection.objects.select_related("receipt__material", "receipt__supplier", "inspector")
        .prefetch_related("receipt__sample_handovers")
        .order_by("-created_at", "-id")
    )
    handover_qs = (
        SampleHandover.objects.select_related("receipt__material", "receipt__supplier")
        .order_by("-created_at", "-id")
    )

    if q:
        insp_qs = insp_qs.filter(
            Q(receipt__receipt_no__icontains=q)
            | Q(receipt__material__name__icontains=q)
            | Q(receipt__material__code__icontains=q)
            | Q(receipt__supplier__name__icontains=q)
            | Q(inspector__username__icontains=q)
            | Q(inspector__name__icontains=q)
            | Q(receipt__sample_handovers__number__icontains=q)
        ).distinct()
        handover_qs = handover_qs.filter(
            Q(number__icontains=q)
            | Q(receipt__receipt_no__icontains=q)
            | Q(receipt__material__name__icontains=q)
            | Q(receipt__material__code__icontains=q)
            | Q(receipt__supplier__name__icontains=q)
            | Q(sender_name__icontains=q)
            | Q(receiver_name__icontains=q)
        ).distinct()

    if date_from:
        insp_qs = insp_qs.filter(created_at__date__gte=date_from)
        handover_qs = handover_qs.filter(created_at__date__gte=date_from)

    if date_to:
        insp_qs = insp_qs.filter(created_at__date__lte=date_to)
        handover_qs = handover_qs.filter(created_at__date__lte=date_to)

    # Gabungkan Riwayat Hasil Pemeriksaan QC & Dokumen Sampling menjadi SATU daftar terpadu
    pending_return_receipt_ids = set(
        SampleReturn.objects.filter(status="menunggu").values_list("receipt_id", flat=True)
    )
    approved_return_receipt_ids = set(
        SampleReturn.objects.filter(status="disetujui").values_list("receipt_id", flat=True)
    )
    latest_returns = {
        sr.receipt_id: sr
        for sr in SampleReturn.objects.select_related("returned_by", "approved_by").order_by("id")
    }

    unified_items = []
    seen_receipt_ids = set()
    for insp in insp_qs:
        seen_receipt_ids.add(insp.receipt_id)
        h = insp.receipt.sample_handovers.order_by("-id").first()
        sr = latest_returns.get(insp.receipt_id)
        unified_items.append({
            "receipt": insp.receipt,
            "inspection": insp,
            "handover": h,
            "return_doc": sr,
            "created_at": insp.created_at,
            "has_pending_return": insp.receipt_id in pending_return_receipt_ids,
            "has_returned": insp.receipt_id in approved_return_receipt_ids,
        })
    for h in handover_qs:
        if h.receipt_id not in seen_receipt_ids:
            seen_receipt_ids.add(h.receipt_id)
            sr = latest_returns.get(h.receipt_id)
            unified_items.append({
                "receipt": h.receipt,
                "inspection": None,
                "handover": h,
                "return_doc": sr,
                "created_at": h.created_at,
                "has_pending_return": h.receipt_id in pending_return_receipt_ids,
                "has_returned": h.receipt_id in approved_return_receipt_ids,
            })
    unified_items.sort(key=lambda x: x["created_at"], reverse=True)
    if active_tab == "menunggu":
        shown_items = [
            item for item in unified_items
            if item["has_pending_return"]
            or (item["handover"] and item["handover"].status == "dikirim")
            or not item["inspection"]
        ]
    else:
        shown_items = unified_items
    total_records = len(shown_items)
    unified_page = Paginator(shown_items, 20).get_page(request.GET.get("page"))

    # Format ekspor data
    fmt = export.requested(request)
    if fmt:
        headers = [
            "No. Penerimaan", "Barang", "Kode Barang", "Supplier",
            "Jumlah Sampel", "No. Dokumen Serah Terima", "Status Dokumen", "Petugas", "Tanggal"
        ]
        rows = []
        for item in shown_items:
            r = item["receipt"]
            insp = item["inspection"]
            h = item["handover"]
            qty = (
                f"{insp.sample_qty} {r.material.uom}" if insp and insp.sample_qty
                else f"{h.received_qty or h.sent_qty} {r.material.uom}" if h and (h.received_qty or h.sent_qty)
                else "-"
            )
            ba_num = h.number if h else "-"
            ba_status = h.status if h else "-"
            petugas = (
                (insp.inspector.name or insp.inspector.username) if insp and insp.inspector
                else h.sender_name if h
                else "-"
            )
            tgl = item["created_at"].strftime("%d/%m/%Y %H:%M") if item["created_at"] else "-"
            rows.append([
                r.receipt_no, r.material.name, r.material.code, r.supplier.name,
                qty, ba_num, ba_status, petugas, tgl
            ])
        return export.response(request, "dokumen-serah-terima-sampling", "Dokumen Serah Terima & Sampling", headers, rows, fmt)

    return render(request, "qc/queue.html", {
        "waiting": waiting,
        "approval": approval,
        "done": done,
        "unified_items": unified_page.object_list,
        "unified_total": total_records,
        "unified_page": unified_page,
        "q": q,
        "date_from": date_from,
        "date_to": date_to,
        "is_filtered": bool(q or date_from or date_to or active_tab == "menunggu"),
        "pending_samples": pending_samples,
        "pending_returns": pending_returns,
        "ready_samples": ready_samples,
        "handover_ready_samples": handover_ready_samples,
        "recent_samples": list(qs.exclude(status="dikirim").order_by("-created_at", "-id")[:5]),
        "can_request_sample": request.user.role in ("qc", "kepala"),
        "completed_count": counts.get("diterima", 0),
        # Fitur Serah Terima Sampel lengkap
        "handovers": sample_page.object_list,
        "page_obj": sample_page,
        "status": sample_status,
        "filters": sample_filters,
        "total_samples_count": sum(counts.values()),
        "active_tab": active_tab,
        "heading": heading,
        "is_history_page": is_history_page,
    })


@roles("qc", "kepala", "gudang", "spv", feature="qc_inspect.print")
def history(request):
    """Halaman khusus Riwayat Pemeriksaan QC & Dokumen Serah Terima Sampling."""
    return queue(request)


# ---------------------------------------------------------------- 2. Form & Simpan QC (Serah Terima + Pemeriksaan Jadi Satu)
class QcForm(forms.Form):
    photo = forms.ImageField(label="Foto bukti", required=False)
    result = forms.ChoiceField(
        label="Hasil",
        choices=[("lolos", "Lolos"), ("reject", "Reject")],
        error_messages={"required": "Pilih Lolos atau Reject.", "invalid_choice": "Hasil tidak valid."}
    )
    notes = forms.CharField(label="Catatan", required=False, max_length=1000)


def _auto_checks(receipt):
    return {k: bool(getattr(receipt, k, False)) for k in CHECKS}


def _parse_samples(receipt, post):
    rows, errors = [], []
    sample_taken_map = {}
    if post is None:
        from .models import SampleHandoverLine, QcSample
        for ln in SampleHandoverLine.objects.filter(handover__receipt=receipt):
            clean_b = str(ln.batch_no or "").strip().upper()
            parts = re.findall(r'([^(+]+?)\s*\(([\d,.]+)\)', clean_b)
            qty = ln.qty_received or ln.qty_sent or 0
            if parts and '+' in clean_b:
                n_subs = len(parts)
                base_q = qty // n_subs
                rem_q = qty % n_subs
                for idx, (sub_b, _) in enumerate(parts):
                    sb = sub_b.strip().upper()
                    allocated = base_q + (1 if idx < rem_q else 0)
                    sample_taken_map[sb] = sample_taken_map.get(sb, 0) + allocated
            else:
                clean_b = re.sub(r'\s*\([\d,.]+\s*\w*\)', '', clean_b).strip().upper()
                sample_taken_map[clean_b] = sample_taken_map.get(clean_b, 0) + qty

        for qs in QcSample.objects.filter(inspection__receipt=receipt):
            clean_b = str(qs.batch_no or "").strip().upper()
            clean_b = re.sub(r'\s*\([\d,.]+\s*\w*\)', '', clean_b).strip().upper()
            if qs.sample_qty:
                sample_taken_map[clean_b] = qs.sample_qty

    for i, b in enumerate(_batches(receipt)):
        clean_batch_name = str(b["batch_no"]).strip().upper()
        default_qty = sample_taken_map.get(clean_batch_name, 1) if post is None else ""
        raw_s = (post.get(f"samples[{i}][sample_qty]") or "").strip() if post is not None else str(default_qty)
        raw_d = (post.get(f"samples[{i}][defect_qty]") or "").strip() if post is not None else ""
        note = (post.get(f"samples[{i}][notes]") or "").strip().upper()[:255] if post is not None else ""
        row = {**b, "i": i, "sample_qty": raw_s, "defect_qty": raw_d, "notes": note}
        rows.append(row)
        if post is None:
            continue
        if not raw_s.isdigit() or not (1 <= int(raw_s) <= b["qty"]):
            errors.append(f"Sampling batch {b['batch_no']}: jumlah sampel harus 1–{b['qty']}.")
        elif raw_d and (not raw_d.isdigit() or int(raw_d) > int(raw_s)):
            errors.append(f"Sampling batch {b['batch_no']}: jumlah cacat tidak boleh melebihi jumlah sampel.")
    return rows, errors


def _form_ctx(receipt, values=None, errors=None):
    auto = _auto_checks(receipt)
    keys = list(CHECKS)
    rows = [{"key": k, "label": CHECKS[k], "checked": (values.get(k) == "1") if values is not None else auto[k], "auto": auto[k]} for k in keys]
    uom = receipt.material.uom
    return {
        "receipt": receipt, "qc": receipt.qc, "uom": uom,
        "groups": [("Pengecekan visual", rows[:4]), ("Pengecekan dokumen", rows[4:])],
        "facts": [
            ("Barang", receipt.material.name), ("Supplier", receipt.supplier.name), ("No. PO", receipt.po_number),
            ("Surat jalan", receipt.delivery_note_no), ("No. batch", receipt.batch_no),
            ("Jumlah", f"{int(receipt.total_qty):,}".replace(",", ".") + f" {uom}"),
        ],
        "old": values or {},
        "field_errors": errors or {},
        "sample_rows": _parse_samples(receipt, values)[0],
    }


@roles("qc", "kepala", feature="qc_inspect.sample")
def inspect_next(request):
    """Daftar dokumen yang sampelnya sudah diambil dan siap diperiksa QC."""
    from .models import SampleHandover
    from .sample import SAMPLEABLE

    waiting = list(
        SampleHandover.objects.filter(
            receipt__status__in=SAMPLEABLE,
            receipt__qc_inspections__isnull=True,
        )
        .select_related("receipt__material", "receipt__supplier")
        .order_by("created_at", "id")
    )
    return render(request, "qc/inspect_list.html", {"waiting": waiting})


@roles("qc", "kepala", feature="qc_inspect.sample")
def form(request, pk):
    receipt = get_object_or_404(_receipt_qs().prefetch_related("stock_boxes"), pk=pk)
    if receipt.status not in SAMPLEABLE:
        raise Abort(422, "Penerimaan ini belum bisa diperiksa QC.")

    if request.method != "POST":
        return render(request, "qc/form.html", _form_ctx(receipt))

    f = QcForm(request.POST, request.FILES)
    sample_rows, sample_errors = _parse_samples(receipt, request.POST)
    checks = {k: request.POST.get(k) == "1" if k in request.POST else bool(getattr(receipt, k, False)) for k in CHECKS}
    errors = {}
    if sample_errors:
        errors["samples"] = " ".join(sample_errors)

    if f.is_valid():
        data = f.cleaned_data
        if data["result"] == "lolos":
            missing = [k for k, v in checks.items() if not v and k != "chk_box_logo"]
            if missing:
                errors["result"] = "Status Lolos hanya bisa dipilih jika semua pengecekan wajib tercentang."
        elif not (data["notes"] or "").strip():
            errors["notes"] = "Alasan Reject wajib diisi."

        if not errors:
            with transaction.atomic():
                now = utils.now()
                cleaned_notes = (data["notes"] or "").strip().upper() or None
                insp = QcInspection.objects.create(
                    receipt=receipt, inspector=request.user, approval_status="disetujui",
                    approved_by=request.user, approved_at=now,
                    sample_qty=sum(int(r["sample_qty"]) for r in sample_rows), photo=data["photo"] or None,
                    result=data["result"], notes=cleaned_notes, **checks,
                )
                if data["result"] == "lolos":
                    receipt.status = "released"
                else:
                    receipt.status = "rejected"
                    ret, created = SupplierReturn.objects.get_or_create(
                        receipt=receipt,
                        defaults={"qty": receipt.total_qty, "reason": cleaned_notes or "Tidak sesuai spesifikasi", "status": "diproses"},
                    )
                    if not created:
                        ret.qty = receipt.total_qty
                        ret.reason = cleaned_notes or "Tidak sesuai spesifikasi"
                        ret.status = "diproses"
                        ret.save(update_fields=["qty", "reason", "status", "updated_at"])
                receipt.save()
                receipt.sync_po_fulfillment()
                QcSample.objects.bulk_create([
                    QcSample(
                        inspection=insp, batch_no=r["batch_no"], batch_qty=r["qty"],
                        sample_qty=int(r["sample_qty"]), defect_qty=int(r["defect_qty"] or 0),
                        notes=r["notes"] or None
                    ) for r in sample_rows
                ])
            stock.log(request.user, "QC", f"Pemeriksaan QC {receipt.receipt_no}: {data['result'].upper()}")
            flash_ok(request, f"Pemeriksaan QC disimpan ({data['result'].upper()}).")
            return redirect("qc.queue")

    for msg in errors.values():
        flash_error(request, msg)
    return render(request, "qc/form.html", _form_ctx(receipt, values=request.POST, errors=errors))


# ---------------------------------------------------------------- 3. Approval & Cetak
@roles("kepala")
def approvals(request):
    pending = QcInspection.objects.select_related("receipt__material", "receipt__supplier", "inspector").prefetch_related("samples").filter(approval_status="menunggu").order_by("-created_at", "-id")
    rows = [{"qc": q, "samples": list(q.samples.all()), "checks": [(label, getattr(q, key)) for key, label in CHECKS.items()]} for q in pending]
    return render(request, "qc/approvals.html", {"rows": rows})


@roles("kepala")
@require_POST
def decide(request, pk):
    qc = get_object_or_404(QcInspection.objects.select_related("receipt"), pk=pk)
    decision = request.POST.get("decision")
    notes = (request.POST.get("notes") or "").strip()[:500]

    if decision not in ("setuju", "tolak"):
        raise Invalid("Keputusan tidak valid.")
    if decision == "tolak" and not notes:
        raise Invalid("Komentar wajib diisi jika hasil QC ditolak.")

    receipt = qc.receipt
    approved = decision == "setuju"
    with transaction.atomic():
        qc.approval_status = "disetujui" if approved else "ditolak"
        qc.approved_by = request.user
        qc.approval_notes = notes or None
        qc.approved_at = utils.now()
        qc.save()

        if approved:
            receipt.status = "released" if qc.result == "lolos" else "rejected"
            if qc.result != "lolos":
                ret, created = SupplierReturn.objects.get_or_create(
                    receipt=receipt,
                    defaults={"qty": receipt.total_qty, "reason": qc.notes or "Tidak sesuai spesifikasi", "status": "diproses"},
                )
                if not created:
                    ret.qty = receipt.total_qty
                    ret.reason = qc.notes or "Tidak sesuai spesifikasi"
                    ret.status = "diproses"
                    ret.save(update_fields=["qty", "reason", "status", "updated_at"])
        else:
            receipt.status = "tersimpan"
            SupplierReturn.objects.filter(receipt=receipt, status="diproses").delete()
        receipt.save()
        receipt.sync_po_fulfillment()

    stock.log(
        request.user,
        "QC",
        f"Keputusan approval QC {receipt.receipt_no}: {'DISETUJUI' if approved else 'DITOLAK'} ({notes or 'tanpa catatan'})",
    )
    flash_ok(request, f"Hasil QC {receipt.receipt_no} {'disetujui' if approved else 'ditolak'}.")
    return utils.back(request, "qc.approvals")


LETTER_TITLE = "Checklist Terima Barang"


def _letter_blocks(qc):
    """Surat checklist terima barang sebagai blok spreadsheet (isi sama dengan halaman cetak)."""
    receipt, uom = qc.receipt, qc.receipt.material.uom
    samples = _consolidate_checklist_batches(list(qc.samples.all()))
    mark = lambda flag: "V" if flag else "X"
    body = [[s["batch_no"], s["batch_qty"], s["sample_qty"] or "-", s["defect_qty"] or "-", s["notes"] or "-"] for s in samples]
    if not body:
        body = [[receipt.batch_no or "-", receipt.total_qty, qc.sample_qty, "-", "-"]]
    body.append(["TOTAL", receipt.total_qty, qc.sample_qty, sum(int(s["defect_qty"]) for s in samples if str(s["defect_qty"]).isdigit()), ""])
    stamp = lambda t: t.strftime("%d-%m-%Y %H:%M") if t else "-"
    return [
        ("title", LETTER_TITLE),
        ("kv", [
            ("No. penerimaan", receipt.receipt_no), ("Tanggal", receipt.created_at.strftime("%d-%m-%Y")),
            ("Nomor surat jalan", receipt.delivery_note_no or "-"), ("Nomor PO", receipt.po_number or "-"),
            ("Jenis barang", f"{receipt.material.name} ({receipt.material.code})"),
            ("Supplier", receipt.supplier.name),
            ("Jumlah barang", f"{receipt.total_qty} {uom}"), ("Nomor kendaraan", receipt.vehicle_plate or "-"),
            ("Jumlah sampling QC", f"{qc.sample_qty} {uom}"),
        ]),
        ("gap",),
        ("table", ["Nomor Batch", "Jumlah", "Sampel", "Cacat", "Catatan"], body),
        ("gap",),
        ("table", ["Pengecekan", "Sesuai (V) / Tidak (X)"], [[label, mark(getattr(qc, key))] for key, label in CHECKS.items()]),
        ("gap",),
        ("kv", [
            ("Hasil QC", qc.result.upper()), ("Keterangan", qc.notes or "-"),
            ("Status approval", qc.approval_status.upper()), ("Catatan approval", qc.approval_notes or "-"),
        ]),
        ("gap",),
        ("kv", [
            ("Dibuat oleh (QC)", qc.inspector.name if qc.inspector else "-"), ("Waktu pemeriksaan", stamp(qc.created_at)),
            ("Mengetahui (Supervisor)", qc.approved_by.name if qc.approved_by else "-"), ("Waktu approval", stamp(qc.approved_at)),
        ]),
    ]


@roles("gudang", "kepala", "spv")
def print_form(request, pk):
    qc = get_object_or_404(QcInspection.objects.select_related("receipt__material", "receipt__supplier", "inspector", "approved_by").prefetch_related("samples"), pk=pk)
    if export.requested(request):
        return export.form_response(request, f"checklist-terima-barang-{qc.receipt.receipt_no}", LETTER_TITLE, _letter_blocks(qc))
    from .models import SampleHandoverLine
    sh_lines = SampleHandoverLine.objects.filter(handover__receipt=qc.receipt)
    sample_map = {}
    for shl in sh_lines:
        q = shl.qty_sent or shl.qty_received or 0
        sample_map[shl.batch_no] = sample_map.get(shl.batch_no, 0) + q

    samples = _consolidate_checklist_batches(list(qc.samples.all()), sample_map)
    total_sampling_qc = (qc.sample_qty or 0) or sum(sample_map.values()) or 0

    return render(request, "qc/print.html", {
        "qc": qc,
        "receipt": qc.receipt,
        "samples": samples,
        "total_sampling_qc": total_sampling_qc,
    })


# ---------------------------------------------------------------- 4. Retur
@roles("kepala", "gudang", "spv", feature="qc_approval.return")
def returns(request):
    from django.core.paginator import Paginator
    status = (request.GET.get("status") or "").strip()
    base_qs = SupplierReturn.objects.select_related("receipt__material", "receipt__supplier").order_by("-created_at", "-id")
    counts = {
        "all": base_qs.count(),
        "diproses": base_qs.filter(status="diproses").count(),
        "diretur": base_qs.filter(status="diretur").count(),
        "tukar_guling": base_qs.filter(status="tukar_guling").count(),
    }
    qs = base_qs.filter(status=status) if status in ("diproses", "diretur", "tukar_guling") else base_qs
    page = Paginator(qs, 10).get_page(request.GET.get("page"))
    return render(request, "qc/returns.html", {
        "page_obj": page,
        "returns": page.object_list,
        "status": status,
        "counts": counts,
    })


@roles("gudang", "kepala", "spv")
@require_POST
def mark_returned(request, pk):
    ret = get_object_or_404(SupplierReturn.objects.select_related("receipt__supplier", "receipt__material"), pk=pk)
    with transaction.atomic():
        ret.status = "diretur"
        ret.returned_at = utils.now()
        ret.save()

        # Jika retur adalah retur total (seluruh kedatangan ditolak)
        if ret.qty >= ret.receipt.total_qty and ret.receipt.status == "rejected":
            ret.receipt.status = "retur"
            ret.receipt.save(update_fields=["status", "updated_at"])
            for box in ret.receipt.stock_boxes.all():
                if box.qty > 0:
                    stock.move(
                        request.user,
                        "outbound",
                        box.material_id,
                        -box.qty,
                        box.id,
                        f"RETUR-{ret.receipt.receipt_no}",
                        f"Barang diretur ke supplier {ret.receipt.supplier.name}: {ret.reason}"
                    )
                    box.qty = 0
                box.status = "habis"
                box.pallet = None
                box.save(update_fields=["qty", "status", "pallet", "updated_at"])
        ret.receipt.sync_po_fulfillment()

    stock.log(
        request.user,
        "Retur",
        f"Barang retur {ret.qty:,} {ret.receipt.material.uom} ({ret.receipt.material.name}) untuk dokumen {ret.receipt.receipt_no} berhasil diserahkan ke supplier {ret.receipt.supplier.name}",
    )
    flash_ok(request, f"Retur {ret.qty:,} {ret.receipt.material.uom} ditandai sudah dikirim ke supplier {ret.receipt.supplier.name}.")
    return redirect("qc.returns")


@roles("gudang", "kepala", "spv")
def return_exchange_candidates(request, pk):
    """Smart Searching kandidat box/muatan tujuan untuk Tukar Guling (Prioritas 1 -> 4)."""
    from django.http import JsonResponse
    from inbound.models import StockBox
    from outbound.models import Allocation

    ret = get_object_or_404(
        SupplierReturn.objects.select_related("receipt__material", "receipt__supplier"),
        pk=pk,
    )
    receipt = ret.receipt
    mat = receipt.material
    cap = (mat.default_box_capacity or 150)
    need_qty = ret.qty

    # Ambil batch asal dari surat jalan retur (untuk Prioritas #2)
    origin_batches = set(
        b.strip().upper()
        for b in receipt.stock_boxes.values_list("batch_no", flat=True)
        if b and b.strip() not in ("", "-", "MULTI-BATCH")
    )
    if receipt.batch_no and receipt.batch_no.strip() not in ("", "-", "MULTI-BATCH"):
        origin_batches.add(receipt.batch_no.strip().upper())

    # Exclude box yang sedang dialokasikan ke produksi
    allocated_box_ids = set(
        Allocation.objects.filter(
            stock_box__material=mat,
            status__in=["dialokasikan", "terverifikasi", "diserahkan"],
        ).values_list("stock_box_id", flat=True)
    )

    qs = (
        StockBox.objects.filter(
            material=mat,
            status__in=["tersimpan", "terbuat"],
            qty__gt=0,
        )
        .exclude(id__in=allocated_box_ids)
        .select_related("receipt", "pallet", "pallet__location", "location")
        .order_by("-received_date", "-id")
    )

    scored = []
    for box in qs:
        # Gunakan kapasitas fisik box sesuai dokumen asalnya (mis. SJ lama 100/pack vs SJ baru 10.000/box)
        box_cap = box.receipt.qty_per_box or cap
        if box.qty >= box_cap or (box.qty + need_qty > box_cap):
            continue
        space_after = box_cap - (box.qty + need_qty)
        box_batch = (box.batch_no or "").strip().upper()

        if box.receipt_id == receipt.id and box.qty < box_cap:
            priority = 1
            reason_tag = "Rekomendasi Utama · SJ Asal"
        elif mat.uses_batch and origin_batches and box_batch in origin_batches and box.qty < box_cap:
            priority = 2
            reason_tag = "Batch Sama"
        elif box.qty < box_cap:
            priority = 3
            reason_tag = "Box Belum Penuh"
        else:
            continue

        loc_code = (
            box.pallet.location.code if (box.pallet and box.pallet.location)
            else (box.location.code if box.location else "Transit")
        )
        scored.append({
            "priority": priority,
            "space_after": space_after,
            "id": box.id,
            "barcode": box.barcode,
            "receipt_no": box.receipt.delivery_note_no or box.receipt.receipt_no,
            "batch_no": box.batch_no or "-",
            "qty": box.qty,
            "new_qty": box.qty + need_qty,
            "cap": box_cap,
            "status": box.status,
            "pallet_code": box.pallet.barcode if box.pallet else "",
            "location_code": loc_code,
            "tag": reason_tag,
        })

    scored.sort(key=lambda x: (x["priority"], x["space_after"], -x["id"]))
    recommended_mode = "merge" if (need_qty < cap and len(scored) > 0) else "new"

    return JsonResponse({
        "ok": True,
        "return_id": ret.id,
        "qty": need_qty,
        "uom": mat.uom,
        "cap": cap,
        "packaging_name": mat.packaging_name,
        "uses_batch": mat.uses_batch,
        "requires_qc": mat.requires_qc,
        "recommended_mode": recommended_mode,
        "candidates": scored[:20],
    })


@roles("gudang", "kepala", "spv")
@require_POST
def return_exchange(request, pk):
    """Proses Tukar Guling Retur Supplier: Mode 'merge' (gabung box) atau 'new' (muatan & barcode baru)."""
    from inbound.models import StockBox
    from inbound.views import plan_receipt_boxes
    from outbound.models import Allocation

    ret = get_object_or_404(
        SupplierReturn.objects.select_related("receipt__material", "receipt__supplier", "receipt__schedule"),
        pk=pk,
    )
    if ret.status == "tukar_guling":
        flash_error(request, "Retur ini sudah diselesaikan dengan Tukar Guling.")
        return redirect("qc.returns")

    orig_receipt = ret.receipt
    mat = orig_receipt.material
    cap = (mat.default_box_capacity or 150)
    mode = (request.POST.get("mode") or "merge").strip()
    note = (request.POST.get("notes") or "").strip()

    if mode == "merge":
        target_box_id = request.POST.get("target_box_id")
        if not target_box_id or not str(target_box_id).isdigit():
            flash_error(request, "Pilih box/muatan tujuan untuk menggabungkan barang pengganti.")
            return redirect("qc.returns")

        target_box = get_object_or_404(
            StockBox.objects.select_related("receipt", "pallet", "location"),
            pk=int(target_box_id),
            material=mat,
            status__in=["tersimpan", "terbuat"],
        )
        has_alloc = Allocation.objects.filter(
            stock_box=target_box,
            status__in=["dialokasikan", "terverifikasi", "diserahkan"],
        ).exists()
        if has_alloc:
            flash_error(request, f"Muatan {target_box.barcode} sedang dialokasikan ke produksi dan tidak dapat digabung.")
            return redirect("qc.returns")

        box_cap = target_box.receipt.qty_per_box or cap
        if target_box.qty + ret.qty > box_cap:
            flash_error(
                request,
                f"Kapasitas muatan {target_box.barcode} tidak mencukupi ({target_box.qty:,} + {ret.qty:,} > {box_cap:,} {mat.uom}). Gunakan mode Buat Muatan Baru.",
            )
            return redirect("qc.returns")

        with transaction.atomic():
            old_q = target_box.qty
            target_box.qty += ret.qty
            target_box.save(update_fields=["qty", "updated_at"])

            # Jika target box sudah tersimpan di rak, catat mutasi inbound
            if target_box.status == "tersimpan":
                stock.move(
                    request.user,
                    "inbound",
                    mat.id,
                    ret.qty,
                    target_box.id,
                    f"TG-{orig_receipt.receipt_no}",
                    f"Tukar guling +{ret.qty:,} {mat.uom} dari retur SJ {orig_receipt.delivery_note_no or orig_receipt.receipt_no} digabung ke {target_box.barcode}"
                    + (f" ({note})" if note else ""),
                )

            target_receipt = target_box.receipt
            target_receipt.total_qty += ret.qty
            target_receipt.save(update_fields=["total_qty", "updated_at"])
            target_receipt.sync_po_fulfillment()
            if orig_receipt.pk != target_receipt.pk:
                orig_receipt.sync_po_fulfillment()

            ret.status = "tukar_guling"
            ret.returned_at = utils.now()
            ret.save(update_fields=["status", "returned_at", "updated_at"])

        stock.log(
            request.user,
            "Retur",
            f"Tukar guling +{ret.qty:,} {mat.uom} ({mat.name}) digabung ke muatan {target_box.barcode} ({old_q:,} -> {target_box.qty:,} {mat.uom}).",
        )
        flash_ok(
            request,
            f"Tukar guling +{ret.qty:,} {mat.uom} berhasil digabung ke {target_box.barcode} (sekarang {target_box.qty:,} {mat.uom}).",
        )
        return redirect("qc.returns")

    # Mode 'new': Buat dokumen penerimaan & barcode baru terhubung ke PO lama
    sj_no = (request.POST.get("delivery_note_no") or "").strip() or f"TG-{orig_receipt.delivery_note_no or orig_receipt.receipt_no}"
    batch_no = (request.POST.get("batch_no") or "").strip().upper()
    if mat.uses_batch and not batch_no:
        batch_no = f"TG-{utils.today().strftime('%d%m%y')}"
    elif not mat.uses_batch:
        batch_no = "-"

    plans = plan_receipt_boxes([(batch_no, ret.qty, cap)], cap, combine_residuals=True)
    with transaction.atomic():
        new_receipt_no = Receipt.next_no(utils.today())
        new_status = "menunggu_qc" if mat.requires_qc else "released"
        new_receipt = Receipt.objects.create(
            receipt_no=new_receipt_no,
            delivery_note_no=sj_no,
            schedule=orig_receipt.schedule,
            supplier=orig_receipt.supplier,
            material=mat,
            po_number=orig_receipt.po_number,
            batch_no=batch_no,
            receipt_date=utils.today(),
            total_qty=ret.qty,
            qty_per_box=cap,
            boxes_needed=len(plans),
            status=new_status,
            received_by=request.user,
            chk_visual_condition=True,
            chk_no_contamination=True,
            chk_qty_matches_sj=True,
            chk_type_matches_sj=True,
            chk_doc_delivery_note=True,
            chk_doc_coa=True,
            chk_box_logo=True,
            notes=f"Pengganti Tukar Guling Retur SJ {orig_receipt.delivery_note_no or orig_receipt.receipt_no}" + (f" · {note}" if note else ""),
        )
        for idx, p in enumerate(plans, start=1):
            StockBox.objects.create(
                receipt=new_receipt,
                material=mat,
                batch_no=p["batch_no"],
                qty=p["qty"],
                received_date=new_receipt.receipt_date,
                status="terbuat",
                barcode=StockBox.make_barcode(new_receipt.receipt_no, idx, date=new_receipt.receipt_date),
            )

        new_receipt.sync_po_fulfillment()
        ret.status = "tukar_guling"
        ret.returned_at = utils.now()
        ret.save(update_fields=["status", "returned_at", "updated_at"])

    stock.log(
        request.user,
        "Retur",
        f"Tukar guling {ret.qty:,} {mat.uom} ({mat.name}) diterima sebagai dokumen baru {new_receipt.receipt_no} ({len(plans)} {mat.packaging_name}).",
    )
    flash_ok(
        request,
        f"Pengganti tukar guling {ret.qty:,} {mat.uom} berhasil diterima ({new_receipt.receipt_no} · {len(plans)} {mat.packaging_name}). Silakan cetak barcode & simpan ke lokasi.",
    )
    return redirect("receipts.show", pk=new_receipt.pk)