import datetime
import json

from django.contrib import messages
from django.utils import timezone


def today() -> datetime.date:
    return datetime.date.today()


def now() -> datetime.datetime:
    # USE_TZ=False -> datetime naif dalam zona waktu proyek (Asia/Jakarta)
    return timezone.now()


def wants_json(request) -> bool:
    """Setara $request->expectsJson()."""
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or request.headers.get("X-Requested-With") == "XMLHttpRequest"


def payload(request):
    """Gabungan body JSON (fetch) atau form POST biasa, sebagai dict sederhana."""
    if request.content_type == "application/json":
        try:
            data = json.loads(request.body or b"{}")
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}
    return {k: v for k, v in request.POST.items()}


def client_ip(request) -> str | None:
    """Alamat IP klien. X-Forwarded-For hanya dipercaya bila WMS_TRUST_PROXY=True (di belakang reverse proxy)."""
    from django.conf import settings

    if request is None:
        return None
    if getattr(settings, "WMS_TRUST_PROXY", False):
        fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if fwd:
            return fwd.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def flash_ok(request, text):
    messages.success(request, text)


def flash_error(request, text):
    messages.error(request, text)


def flash_info(request, text):
    messages.info(request, text)


def flash_warning(request, text):
    messages.warning(request, text)


def flash_form_errors(request, form):
    """Tampilkan semua error form sebagai pesan merah (gaya $errors->all())."""
    for name, errs in form.errors.items():
        label = form.fields[name].label if name in form.fields and form.fields[name].label else name
        for e in errs:
            messages.error(request, e if name == "__all__" else f"{label}: {e}")


def month_start(offset: int = 0) -> datetime.date:
    """Tanggal 1 pada bulan (hari ini + offset bulan), offset boleh negatif."""
    t = today()
    idx = t.year * 12 + (t.month - 1) + offset
    return datetime.date(idx // 12, idx % 12 + 1, 1)


def back(request, fallback="dashboard"):
    """Setara back(): kembali ke halaman asal (hanya host yang sama), atau ke `fallback` (nama route)."""
    from django.shortcuts import redirect
    from django.utils.http import url_has_allowed_host_and_scheme

    ref = request.META.get("HTTP_REFERER")
    if ref and url_has_allowed_host_and_scheme(ref, allowed_hosts={request.get_host()}):
        return redirect(ref)
    return redirect(fallback)
