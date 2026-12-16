from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    ROLES = {
        "gudang": "Tim Gudang",
        "qc": "Petugas QC",
        "produksi": "Tim Produksi",
        "spv": "Supervisor (SPV)",
        "kepala": "Superadmin",
    }

    name = models.CharField("Nama", max_length=255)
    role = models.CharField(max_length=20, default="gudang", choices=list(ROLES.items()))
    signature = models.ImageField("Tanda Tangan Digital", upload_to="signatures/", null=True, blank=True)
    # Penguncian sementara setelah terlalu banyak salah sandi.
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    # Pengguna baru / hasil reset memakai password default dan wajib menggantinya saat login pertama.
    must_change_password = models.BooleanField("Wajib ganti password", default=False)
    # last_login sudah ada di AbstractUser (diisi otomatis saat login); last_logout dicatat saat keluar.
    last_logout = models.DateTimeField("Logout terakhir", null=True, blank=True)
    # is_active & username (unik, mendukung karakter seperti "@gudang") sudah ada di AbstractUser

    REQUIRED_FIELDS = ["name"]

    def has_role(self, *roles) -> bool:
        return self.role in roles

    def role_label(self) -> str:
        return self.ROLES.get(self.role, self.role)

    @property
    def role_badge_class(self) -> str:
        badges = {
            "kepala": "badge-role-kepala",
            "spv": "badge-role-spv",
            "gudang": "badge-role-gudang",
            "produksi": "badge-role-produksi",
            "qc": "badge-role-qc",
        }
        return badges.get(self.role, "bg-gray-100 text-gray-700 border-gray-200")

    @property
    def shift_bound(self) -> bool:
        return False

    def shift_label(self) -> str:
        return ""

    def __str__(self):
        return self.name or self.username
