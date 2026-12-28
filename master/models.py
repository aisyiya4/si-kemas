from django.db import models

from core.models import TimeStampedModel


OLD_DEMO_MATERIAL_CODES = ("KRT-001", "PLS-001", "ISL-001", "KBT-001")
OLD_DEMO_MATERIAL_NAMES = ("Karton", "Plastik", "Isolasi", "Kabelties")
OLD_DEMO_SUPPLIER_NAMES = (
    "PT. Kedawung Setia",
    "PT. Multiaca Cahaya Plastindo",
    "PT. Nachindo",
    "PT. Surya Bhakti",
)


class Category(TimeStampedModel):
    name = models.CharField(max_length=255, unique=True)

    class Meta:
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name


class Supplier(TimeStampedModel):
    name = models.CharField(max_length=255)
    phone = models.CharField(max_length=255, null=True, blank=True)
    address = models.CharField(max_length=255, null=True, blank=True)
    materials = models.ManyToManyField("Material", related_name="suppliers", blank=True, verbose_name="Item yang disuplai")

    def __str__(self):
        return self.name


class Material(TimeStampedModel):
    NO_BATCH_KEYWORDS = (
        "solasi", "isolasi", "lakban", "selotip", "tape",
        "kabelties", "kabel ties", "kabel tie", "kabeltie",
        "cable ties", "cable tie", "cableties", "cabletie",
    )
    NO_BATCH_PREFIXES = ("ISL", "SOL", "KBT", "CBT", "CBL", "LKB", "00K.UMCTI", "00K.UMTPU", "UMCTI", "UMTPU")

    code = models.CharField(max_length=60, unique=True)
    name = models.CharField(max_length=255)
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL, related_name="materials")
    uom = models.CharField(max_length=10, default="Pcs")
    min_stock = models.PositiveIntegerField(default=0)
    max_stock = models.PositiveIntegerField(default=0)
    # Barang tertentu (mis. Solasi/Isolasi & Kabelties) tidak memakai nomor batch dan tidak perlu disimpan di palet:
    # saat input penerimaan nomor batch tidak diminta, dan saat simpan muatan tidak perlu memindai palet.
    # Barcode per muatan & peringatan scan ganda tetap berlaku untuk semua barang.
    track_batch = models.BooleanField("Pakai nomor batch", default=True)
    use_pallet = models.BooleanField("Disimpan di atas palet", default=True)
    packaging_type = models.CharField("Jenis Kemasan / Muatan", max_length=50, default="Palet")
    default_box_capacity = models.PositiveIntegerField("Kapasitas Standar per Barcode", default=100)

    @property
    def packaging_name(self) -> str:
        if self.packaging_type and self.packaging_type.strip():
            return self.packaging_type.strip()
        return "Palet" if self.uses_pallet else "Box"

    def save(self, *args, **kwargs):
        if not self.packaging_type or not self.packaging_type.strip():
            low = (self.name or "").lower()
            if "karton" in low:
                self.packaging_type = "Palet"
            elif "plastik" in low:
                self.packaging_type = "Bal"
            elif any(k in low for k in ("solasi", "isolasi", "lakban", "selotip", "tape")):
                self.packaging_type = "Box"
            elif any(k in low for k in ("kabel", "cable")):
                self.packaging_type = "Box"
            else:
                self.packaging_type = "Palet" if self.uses_pallet else "Box"

        if not self.default_box_capacity or self.default_box_capacity < 1:
            low = (self.name or "").lower()
            if "karton" in low:
                self.default_box_capacity = 150
            elif "plastik" in low:
                self.default_box_capacity = 50
            elif any(k in low for k in ("solasi", "isolasi", "lakban", "selotip", "tape")):
                self.default_box_capacity = 72
            elif any(k in low for k in ("kabel", "cable")):
                self.default_box_capacity = 10000
            else:
                self.default_box_capacity = 100

        super().save(*args, **kwargs)

    @classmethod
    def matches_no_batch_rule(cls, name: str = "", code: str = "") -> bool:
        low = (name or "").strip().lower()
        up = (code or "").strip().upper()
        return any(k in low for k in cls.NO_BATCH_KEYWORDS) or any(up.startswith(p) for p in cls.NO_BATCH_PREFIXES)

    @property
    def uses_batch(self) -> bool:
        return bool(self.track_batch and not self.matches_no_batch_rule(self.name, self.code))

    @property
    def uses_pallet(self) -> bool:
        return bool(self.use_pallet and not self.matches_no_batch_rule(self.name, self.code))

    @property
    def requires_qc(self) -> bool:
        """Hanya bahan kemas Plastik & Karton yang memerlukan sampling QC.
        Kabelties dan Solasi/Isolasi bebas QC dan langsung released."""
        if self.matches_no_batch_rule(self.name, self.code):
            return False
        low = (self.name or "").strip().lower()
        pkg = (self.packaging_type or "").strip().lower()
        return ("plastik" in low) or ("karton" in low) or ("bal" in pkg)

    @property
    def is_plastic(self) -> bool:
        low = (self.name or "").lower()
        pkg = (self.packaging_type or "").lower()
        return "plastik" in low or "bal" in pkg

    @property
    def allows_multi_box_pallet(self) -> bool:
        """Khusus bahan kemas plastik/bal: 1 palet dapat memuat hingga 40 bal."""
        return self.is_plastic

    @property
    def max_boxes_per_pallet(self) -> int:
        return 40 if self.allows_multi_box_pallet else 1

    def __str__(self):
        return f"{self.code} - {self.name}"


class Location(TimeStampedModel):
    """Master Lokasi Gudang penyimpanan bahan kemas.

    Menyimpan kode lokasi fisik (misal A-01-1, B-02-2, STAGING-IN, RAK-KECIL-01).
    Palet diletakkan di lokasi ini (LPN WMS), atau box non-palet diletakkan langsung ke lokasi.
    """

    ZONE_CHOICES = [
        ("Area Transit", "Area Transit"),
        ("Area Non Palet", "Area Non Palet"),
        ("Area Palet", "Area Palet"),
    ]

    ZONE_COLORS = {
        "Area Transit": {"badge": "bg-purple-100 text-purple-800 border-purple-300", "dot": "bg-purple-500"},
        "Area Non Palet": {"badge": "bg-amber-100 text-amber-800 border-amber-300", "dot": "bg-amber-500"},
        "Area Palet": {"badge": "bg-blue-100 text-blue-800 border-blue-300", "dot": "bg-blue-500"},
        # Kompatibilitas data lama jika ada
        "Staging": {"badge": "bg-purple-100 text-purple-800 border-purple-300", "dot": "bg-purple-500"},
        "Non-Palet": {"badge": "bg-amber-100 text-amber-800 border-amber-300", "dot": "bg-amber-500"},
        "Fast Moving": {"badge": "bg-blue-100 text-blue-800 border-blue-300", "dot": "bg-blue-500"},
        "Slow Moving": {"badge": "bg-blue-100 text-blue-800 border-blue-300", "dot": "bg-blue-500"},
        "Karton": {"badge": "bg-blue-100 text-blue-800 border-blue-300", "dot": "bg-blue-500"},
        "Plastik": {"badge": "bg-blue-100 text-blue-800 border-blue-300", "dot": "bg-blue-500"},
        "Karantina": {"badge": "bg-rose-100 text-rose-800 border-rose-300", "dot": "bg-rose-500"},
    }

    code = models.CharField("Kode Lokasi", max_length=50, unique=True)
    name = models.CharField("Nama Lokasi / Deskripsi", max_length=100, blank=True)
    zone = models.CharField("Zona Area", max_length=50, choices=ZONE_CHOICES, default="Area Palet")
    aisle = models.CharField("Lorong", max_length=20, blank=True)
    rack = models.CharField("Nomor Rak", max_length=20, blank=True)
    level = models.CharField("Tingkat / Tier", max_length=20, blank=True)
    capacity_pallets = models.PositiveIntegerField("Kapasitas Palet", default=1)
    is_active = models.BooleanField("Status Aktif", default=True)
    notes = models.TextField("Catatan", blank=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "Lokasi"
        verbose_name_plural = "Lokasi"

    def __str__(self):
        return f"{self.code} ({self.zone})" if self.zone else self.code

    @property
    def zone_style(self) -> dict:
        return self.ZONE_COLORS.get(self.zone, {
            "badge": "bg-slate-100 text-slate-800 border-slate-300",
            "dot": "bg-slate-400",
        })

    def active_pallets(self):
        """Daftar palet aktif yang saat ini ditempatkan di lokasi ini."""
        return self.pallets.filter(is_active=True)

    @property
    def occupied_count(self) -> int:
        return self.active_pallets().count()

    @property
    def is_full(self) -> bool:
        return self.occupied_count >= self.capacity_pallets

    @property
    def available_slots(self) -> int:
        return max(0, self.capacity_pallets - self.occupied_count)

    @property
    def status_label(self) -> str:
        if not self.is_active:
            return "Nonaktif"
        c = self.occupied_count
        if c == 0:
            return "Kosong"
        elif c >= self.capacity_pallets:
            return "Penuh"
        return f"Terisi ({c}/{self.capacity_pallets})"


class Pallet(TimeStampedModel):
    """Palet fisik dengan barcode PERMANEN berdasarkan kode warna (PK, PB, PM, PA, PH, dll).

    Label dicetak sekali dan menempel di palet selamanya; isi palet (muatan) berganti-ganti
    seiring barang masuk dan keluar. Palet dianggap *kosong* bila tidak ada muatan aktif di atasnya.
    """

    PREFIX = "PLT-"
    DEFAULT_COLOR_PREFIX = "PK"

    COLOR_CHOICES = [
        ("PK", "Kuning (PK)"),
        ("PB", "Biru (PB)"),
        ("PM", "Merah (PM)"),
        ("PA", "Abu-abu (PA)"),
        ("PH", "Hijau (PH)"),
    ]

    COLOR_MAP = {
        "PK": "Kuning",
        "PB": "Biru",
        "PM": "Merah",
        "PA": "Abu-abu",
        "PH": "Hijau",
    }

    COLOR_STYLES = {
        "PK": {
            "badge": "bg-amber-200/80 text-amber-950 border-amber-400",
            "dot": "bg-amber-500",
            "card": "bg-amber-50 border-amber-200 border-l-4 border-l-amber-500 hover:bg-amber-100/70",
            "label": "Kuning",
        },
        "PB": {
            "badge": "bg-blue-200/80 text-blue-950 border-blue-400",
            "dot": "bg-blue-500",
            "card": "bg-blue-50 border-blue-200 border-l-4 border-l-blue-500 hover:bg-blue-100/70",
            "label": "Biru",
        },
        "PM": {
            "badge": "bg-red-200/80 text-red-950 border-red-400",
            "dot": "bg-red-500",
            "card": "bg-red-50 border-red-200 border-l-4 border-l-red-500 hover:bg-red-100/70",
            "label": "Merah",
        },
        "PA": {
            "badge": "bg-slate-300/80 text-slate-900 border-slate-400",
            "dot": "bg-slate-600",
            "card": "bg-slate-200/65 border-slate-300 border-l-4 border-l-slate-600 hover:bg-slate-200/90",
            "label": "Abu-abu",
        },
        "PH": {
            "badge": "bg-emerald-200/80 text-emerald-950 border-emerald-400",
            "dot": "bg-emerald-500",
            "card": "bg-emerald-50 border-emerald-200 border-l-4 border-l-emerald-500 hover:bg-emerald-100/70",
            "label": "Hijau",
        },
    }

    barcode = models.CharField(max_length=50, unique=True)
    is_active = models.BooleanField(default=True)
    location = models.ForeignKey(
        Location,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pallets",
        verbose_name="Lokasi",
    )

    class Meta:
        ordering = ["barcode"]

    def __str__(self):
        return self.barcode

    @property
    def prefix(self) -> str:
        if "-" in self.barcode:
            return self.barcode.split("-")[0].upper()
        return "LAIN"

    @property
    def color_name(self) -> str:
        return self.COLOR_MAP.get(self.prefix, self.prefix)

    @property
    def color_style(self) -> dict:
        return self.COLOR_STYLES.get(self.prefix, {
            "badge": "bg-purple-200/80 text-purple-950 border-purple-400",
            "dot": "bg-purple-500",
            "card": "bg-purple-50 border-purple-200 border-l-4 border-l-purple-500 hover:bg-purple-100/70",
            "label": self.prefix,
        })

    @classmethod
    def is_pallet_barcode(cls, code: str) -> bool:
        if not code:
            return False
        c = code.strip().upper()
        if cls.objects.filter(barcode__iexact=c).exists():
            return True
        import re
        return bool(re.match(r"^P[A-Z]+-\d+", c)) or c.startswith("PLT-")

    @classmethod
    def next_barcodes(cls, count: int, prefix: str = None) -> list[str]:
        """Kode berikutnya berurutan setelah nomor terbesar yang pernah dipakai (misal PK-0001, PB-0001, PLT-0001, ...)."""
        clean_prefix = (prefix or cls.PREFIX).strip().upper()
        if not clean_prefix.endswith("-"):
            clean_prefix += "-"
        biggest = 0
        for code in cls.objects.filter(barcode__startswith=clean_prefix).values_list("barcode", flat=True):
            tail = code[len(clean_prefix):]
            if tail.isdigit():
                biggest = max(biggest, int(tail))
        return [f"{clean_prefix}{n:04d}" for n in range(biggest + 1, biggest + count + 1)]

    def active_boxes(self):
        """Muatan yang sekarang benar-benar berada di palet ini (bukan yang sudah habis)."""
        from core.stock import PHYSICAL

        return self.boxes.filter(status__in=PHYSICAL)

    @property
    def is_empty(self) -> bool:
        return not self.active_boxes().exists()

    @property
    def contents_label(self) -> str:
        """Ringkasan isi bahan kemas di palet ini (nama item + kuantiti)."""
        boxes = list(self.active_boxes().select_related("material"))
        if not boxes:
            return "Palet Kosong (Tanpa Muatan)"
        names = sorted(set(b.material.name for b in boxes))
        tot_qty = sum(b.qty for b in boxes)
        uom = boxes[0].material.uom if boxes else "Pcs"
        names_str = ", ".join(names[:2]) + (f" +{len(names)-2} item" if len(names) > 2 else "")
        return f"{names_str} · {tot_qty:,} {uom}".replace(",", ".")

    @property
    def batches_label(self) -> str:
        """Daftar batch muatan pada palet ini."""
        boxes = list(self.active_boxes())
        batches = sorted(set(b.batch_no for b in boxes if b.batch_no and b.batch_no != "-"))
        if not batches:
            return ""
        return ", ".join(batches[:3]) + (f" +{len(batches)-3}" if len(batches) > 3 else "")

    @property
    def total_qty_stored(self) -> int:
        return sum(b.qty for b in self.active_boxes())
