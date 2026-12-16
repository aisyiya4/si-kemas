"""Model dasar WMS: pencatat waktu, model append-only, jejak audit berantai, dan inbox notifikasi."""
from django.conf import settings
from django.db import IntegrityError, models, transaction

from . import integrity
from .exceptions import Locked


class TimeStampedModel(models.Model):
    """Setara timestamps() Laravel: created_at & updated_at."""

    created_at = models.DateTimeField(auto_now_add=True, null=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    class Meta:
        abstract = True


# ---------------------------------------------------------------- data append-only
class AppendOnlyQuerySet(models.QuerySet):
    """Tolak perubahan massal lewat ORM (update/delete/bulk_update)."""

    def update(self, **kwargs):
        raise Locked(f"{self.model.__name__} bersifat append-only dan tidak boleh diubah.")

    def delete(self):
        raise Locked(f"{self.model.__name__} bersifat append-only dan tidak boleh dihapus.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise Locked(f"{self.model.__name__} bersifat append-only dan tidak boleh diubah.")


class AppendOnlyModel(models.Model):
    """Baris hanya boleh DITAMBAH. Mengubah / menghapus lewat ORM akan ditolak.

    Ini lapisan pencegahan di aplikasi. Lapisan pendeteksi (hash berantai HMAC, lihat
    ``core.integrity``) menangkap perubahan yang dilakukan langsung di database.
    """

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise Locked(f"{type(self).__name__} bersifat append-only dan tidak boleh diubah.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise Locked(f"{type(self).__name__} bersifat append-only dan tidak boleh dihapus.")


# ---------------------------------------------------------------- jejak audit berantai
class ActivityLog(AppendOnlyModel):
    """Log aktivitas dengan rantai hash HMAC: setiap baris memuat hash baris sebelumnya.

    Mengubah, menyisipkan, atau menghapus satu baris memutus rantai dan terdeteksi oleh
    ``integrity.verify_audit_chain()`` (halaman Audit & Integritas / perintah ``verify_audit``).
    """

    GENESIS = "GENESIS"

    seq = models.BigIntegerField(unique=True, null=True, blank=True)  # null = baris lama sebelum rantai dipasang
    created_at = models.DateTimeField(db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    actor = models.CharField(max_length=150, blank=True, default="")  # salinan username agar hash tetap stabil
    module = models.CharField(max_length=30)
    description = models.CharField(max_length=255)
    ip = models.GenericIPAddressField(null=True, blank=True)
    prev_hash = models.CharField(max_length=64, blank=True, default="")
    hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.module}: {self.description}"

    def compute_hash(self) -> str:
        return integrity.digest(self.seq, self.created_at.isoformat(), self.actor, self.module, self.description, self.ip or "", self.prev_hash)

    @classmethod
    def append(cls, user, module: str, description: str, ip: str | None = None):
        from . import utils

        actor = user.get_username() if getattr(user, "is_authenticated", False) else ""
        for attempt in range(5):
            try:
                with transaction.atomic():
                    last = cls.objects.select_for_update().exclude(hash="").order_by("-seq").first()
                    row = cls(
                        seq=(last.seq + 1) if last else 1,
                        created_at=utils.now(),
                        user=user if actor else None,
                        actor=actor,
                        module=module,
                        description=description[:255],
                        ip=ip,
                        prev_hash=last.hash if last else cls.GENESIS,
                    )
                    row.hash = row.compute_hash()
                    row.save()
                    return row
            except IntegrityError:  # dua proses mengambil seq yang sama -> ulangi
                if attempt == 4:
                    raise


# ---------------------------------------------------------------- inbox notifikasi
class Notification(models.Model):
    """Satu pesan inbox untuk satu pengguna (fan-out per penerima, status baca masing-masing)."""

    KINDS = {
        "permintaan": "Permintaan",
        "status": "Status",
        "kirim": "Pengiriman",
        "selisih": "Selisih",
        "sampel": "Sampel QC",
        "sistem": "Sistem",
    }
    LEVELS = ("info", "ok", "warn", "danger")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=15, default="sistem")
    level = models.CharField(max_length=6, default="info")
    title = models.CharField(max_length=120)
    body = models.CharField(max_length=300, blank=True, default="")
    url = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "read_at"], name="core_notif_user_read_idx")]

    @property
    def kind_label(self) -> str:
        return self.KINDS.get(self.kind, self.kind)

    @property
    def unread(self) -> bool:
        return self.read_at is None
