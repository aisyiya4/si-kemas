"""Inbox / notifikasi antar-pengguna.

Pesan dikirim per penerima (fan-out) sehingga status "sudah dibaca" masing-masing orang terpisah, dan
pesan tetap ada untuk tim shift berikutnya yang belum login saat pesan dibuat.
"""
from django.contrib.auth import get_user_model

from . import utils
from .models import Notification


def send(users, kind: str, title: str, body: str = "", url: str = "", level: str = "info") -> int:
    """Kirim ke daftar pengguna (objek User). Mengembalikan jumlah pesan yang dibuat."""
    now = utils.now()
    rows = [
        Notification(user=u, kind=kind, level=level, title=title[:120], body=body[:300], url=url[:200], created_at=now)
        for u in users
        if u is not None
    ]
    Notification.objects.bulk_create(rows)
    return len(rows)


def to_roles(roles, kind: str, title: str, body: str = "", url: str = "", level: str = "info", exclude=None) -> int:
    """Kirim ke semua pengguna aktif dengan salah satu peran."""
    qs = get_user_model().objects.filter(role__in=roles, is_active=True)
    if exclude is not None:
        qs = qs.exclude(pk=getattr(exclude, "pk", exclude))
    return send(list(qs), kind, title, body, url, level)


def unread_count(user) -> int:
    return Notification.objects.filter(user=user, read_at__isnull=True).count()


def latest_id(user) -> int:
    """ID notifikasi terbaru milik user (penanda agar polling tidak memunculkan toast untuk pesan lama)."""
    return Notification.objects.filter(user=user).order_by("-id").values_list("id", flat=True).first() or 0
