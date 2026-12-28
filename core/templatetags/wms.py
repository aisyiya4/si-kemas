"""Filter & tag template (didaftarkan sebagai builtins di settings)."""
from pathlib import Path
import re

from django import template
from django.conf import settings
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe

register = template.Library()
_ICON_CACHE = {}

_B_OK = "bg-[#A4C639] text-[#33401A] font-bold shadow-2xs"
_B_TEAL = "bg-[#2D7766] text-white font-bold shadow-2xs"
_B_WARN = "bg-[#F8A91F] text-[#3B2A22] font-bold shadow-2xs"
_B_ERR = "bg-[#EC6426] text-white font-bold shadow-2xs"
_B_INFO = "bg-[#3451A3] text-white font-bold shadow-2xs"
_B_COFFEE = "bg-[#3B2A22] text-[#F3E9D7] font-bold shadow-2xs"
_B_NEUTRAL = "bg-[#7A553A] text-[#F3E9D7] font-bold shadow-2xs"
_B_MUTED = "bg-[#64748B] text-white font-bold shadow-2xs"

BADGE = {
    "dijadwalkan": _B_NEUTRAL, "barang_datang": _B_INFO,
    "parsial": _B_WARN,
    "menunggu_qc": _B_WARN, "menunggu_approval": _B_COFFEE,
    "released": _B_INFO, "tersimpan": _B_OK,
    "rejected": _B_ERR, "retur": _B_ERR,
    "lolos": _B_OK, "reject": _B_ERR,
    "diajukan": _B_NEUTRAL, "diproses": _B_INFO,
    "double_check": _B_WARN, "siap_dikirim": _B_OK,
    "selesai": _B_TEAL, "dibatalkan": _B_MUTED,
    "menunggu": _B_WARN, "cocok": _B_OK,
    "selisih": _B_ERR, "disetujui": _B_OK,
    "ditolak": _B_ERR, "freeze": _B_COFFEE,
    "diretur": _B_NEUTRAL, "tukar_guling": _B_OK, "dialokasikan": _B_INFO,
    "terverifikasi": _B_WARN, "diserahkan": _B_OK,
    "terbuat": _B_NEUTRAL,
    "dikirim": _B_INFO, "disiapkan": _B_NEUTRAL, "habis": _B_MUTED,
    "selisih_selesai": _B_TEAL, "diterima": _B_OK,
    "siap": _B_NEUTRAL, "ditemukan": _B_OK, "hilang": _B_ERR,
}


def idnum(value):
    """number_format($n, 0, ',', '.') -> 1.234.567"""
    try:
        return f"{int(round(float(value))):,}".replace(",", ".")
    except (TypeError, ValueError):
        return value


register.filter("idnum", idnum)

DAYS_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
MONTHS_ID = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


@register.filter
def iddate(val):
    """Format tanggal Indonesia singkat: 'Kamis, 05 Nov 2026'."""
    if not val:
        return ""
    try:
        day_name = DAYS_ID[val.weekday()]
        month_name = MONTHS_ID[val.month - 1]
        return f"{day_name}, {val.day:02d} {month_name} {val.year}"
    except Exception:
        return str(val)



STATUS_LABELS = {
    "dijadwalkan": "Menunggu Kedatangan",
    "barang_datang": "Barang Datang",
    "parsial": "Sebagian Diterima",
    "selesai": "Selesai Diterima",
    "menunggu_qc": "Menunggu QC",
    "menunggu_approval": "Menunggu Approval",
    "released": "Belum di Lokasi",
    "cocok": "Sesuai",
    "tukar_guling": "✓ Tukar Guling",
}


@register.filter
def status_label(value):
    if value in STATUS_LABELS:
        return STATUS_LABELS[value]
    s = str(value or "").replace("_", " ")
    return s[:1].upper() + s[1:]


@register.filter
def badge_class(value):
    return BADGE.get(value, "bg-gray-200 text-gray-700")


@register.filter
def get_item(mapping, key):
    try:
        return mapping.get(key, "")
    except AttributeError:
        try:
            return mapping[key]
        except Exception:
            return ""


@register.filter
def has_role(user, roles):
    """{% if user|has_role:"gudang,kepala" %}"""
    if not bool(getattr(user, "is_authenticated", False)):
        return False
    role_list = [r.strip().lower() for r in str(roles).split(",") if r.strip()]
    if getattr(user, "is_superuser", False) and any(r in ("kepala", "spv", "admin", "superadmin") for r in role_list):
        return True
    user_role = getattr(user, "role", "").lower()
    if user_role in role_list:
        return True
    # Pemetaan alias: kepala == superadmin == admin
    if user_role == "kepala" and any(r in ("admin", "superadmin") for r in role_list):
        return True
    return False


@register.filter
def signed(value):
    """+12 / -3 (tanda plus untuk positif)."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return ""
    return f"+{v}" if v > 0 else str(v)


@register.filter
def initial(value):
    return (str(value or "?")[:1]).upper()


@register.filter
def dictget(d, key):
    try:
        return d[key]
    except Exception:
        return None


@register.filter
def mul(a, b):
    return a * b


@register.simple_tag
def query_replace(request, **kwargs):
    """Ubah/hapus parameter query tanpa kehilangan yang lain (untuk pagination)."""
    q = request.GET.copy()
    for k, v in kwargs.items():
        if v is None or v == "":
            q.pop(k, None)
        else:
            q[k] = v
    return q.urlencode()


@register.inclusion_tag("partials/pagination.html", takes_context=True)
def paginate(context, page_obj):
    return {
        "page_obj": page_obj,
        "request": context["request"],
        "user": context.get("user"),
        "role_dark_text": context.get("role_dark_text", False),
    }


@register.simple_tag
def badge(value):
    return format_html(
        '<span class="inline-block whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-semibold {}">{}</span>',
        badge_class(value),
        status_label(value),
    )


@register.simple_tag
def icon(name, cls="h-[18px] w-[18px] shrink-0", label=""):
    """Render built custom duotone SVG from static/icons/<name>.svg inline."""
    safe_name = re.sub(r"[^a-z0-9@_-]", "", str(name or "").lower())
    if not safe_name:
        return ""
    raw = None if settings.DEBUG else _ICON_CACHE.get(safe_name)
    if raw is None:
        svg_path = Path(settings.BASE_DIR) / "static" / "icons" / f"{safe_name}.svg"
        if not svg_path.is_file():
            return ""
        raw = svg_path.read_text(encoding="utf-8").strip()
        if not settings.DEBUG:
            _ICON_CACHE[safe_name] = raw
    attrs = f'class="{escape(cls)}"' if cls else ""
    if label:
        attrs += f' role="img" aria-label="{escape(label)}"'
    else:
        attrs += ' aria-hidden="true"'
    out = re.sub(r'\s+width="[^"]*"\s+height="[^"]*"', f" {attrs.strip()}", raw, count=1)
    return mark_safe(out)
