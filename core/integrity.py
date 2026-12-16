"""Perlindungan anti-manipulasi: HMAC, validasi tanda tangan, verifikasi rantai audit, dan rekonsiliasi buku besar.

Prinsip:
  * Pencegahan  - alur disusun agar tidak ada satu orang yang bisa mengubah hasil sendirian (hitung buta,
                  pemisahan tugas pengirim/penerima, model append-only, stok hanya berubah lewat transaksi).
  * Pendeteksian - segel HMAC-SHA256 (kunci rahasia server) pada rantai audit dan berita acara serah terima.
                  Orang yang hanya memegang akses database tidak bisa memalsukan segel tanpa kunci.
"""
import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass, field

from django.conf import settings

SEP = "\x1f"
MAX_SIGNATURE_CHARS = 250_000  # ~180 KB PNG
MIN_SIGNATURE_BYTES = 900      # kanvas kosong menghasilkan PNG yang jauh lebih kecil
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _key() -> bytes:
    return (getattr(settings, "WMS_INTEGRITY_KEY", "") or settings.SECRET_KEY).encode()


def digest(*parts) -> str:
    """HMAC-SHA256 dari bagian-bagian yang digabung dengan pemisah tak tercetak."""
    msg = SEP.join("" if p is None else str(p) for p in parts).encode()
    return hmac.new(_key(), msg, hashlib.sha256).hexdigest()


def canonical(obj) -> str:
    """JSON deterministik (kunci terurut, tanpa spasi) untuk dihash."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class BadSignature(ValueError):
    pass


def clean_signature(data_url: str) -> str:
    """Validasi tanda tangan (data URL PNG dari kanvas). Mengembalikan string yang siap disimpan."""
    data_url = (data_url or "").strip()
    prefix = "data:image/png;base64,"
    if not data_url.startswith(prefix):
        raise BadSignature("Tanda tangan wajib diisi.")
    if len(data_url) > MAX_SIGNATURE_CHARS:
        raise BadSignature("Tanda tangan terlalu besar.")
    try:
        raw = base64.b64decode(data_url[len(prefix):], validate=True)
    except (binascii.Error, ValueError):
        raise BadSignature("Tanda tangan tidak valid.")
    if not raw.startswith(PNG_MAGIC):
        raise BadSignature("Tanda tangan harus berupa gambar PNG.")
    if len(raw) < MIN_SIGNATURE_BYTES:
        raise BadSignature("Tanda tangan masih kosong. Goreskan tanda tangan pada kotak.")
    return data_url


# ---------------------------------------------------------------- verifikasi rantai audit
@dataclass
class ChainReport:
    ok: bool = True
    checked: int = 0
    legacy: int = 0
    head: str = ""
    problems: list = field(default_factory=list)


def verify_audit_chain(limit_problems: int = 20) -> ChainReport:
    from .models import ActivityLog

    rep = ChainReport()
    rep.legacy = ActivityLog.objects.filter(hash="").count()
    expected_prev, expected_seq = ActivityLog.GENESIS, None
    for row in ActivityLog.objects.exclude(hash="").order_by("seq").iterator(chunk_size=500):
        rep.checked += 1
        if expected_seq is not None and row.seq != expected_seq:
            rep.problems.append(f"Nomor urut loncat: seharusnya #{expected_seq}, ditemukan #{row.seq} (baris dihapus / disisipkan).")
        elif row.prev_hash != expected_prev:
            rep.problems.append(f"Baris #{row.seq}: rantai terputus (hash sebelumnya tidak cocok).")
        if row.compute_hash() != row.hash:
            rep.problems.append(f"Baris #{row.seq}: isi log diubah ({row.module}: {row.description[:60]}).")
        expected_prev, expected_seq = row.hash, row.seq + 1
        rep.head = row.hash
        if len(rep.problems) >= limit_problems:
            break
    rep.ok = not rep.problems
    return rep


# ---------------------------------------------------------------- rekonsiliasi buku besar stok
def ledger_mismatches():
    """Muatan yang qty-nya tidak sama dengan jumlah mutasi (buku besar) — tanda stok diubah di luar transaksi."""
    from django.db.models import Sum

    from inbound.models import StockBox
    from inventory.models import StockMovement

    sums = {r["stock_box_id"]: int(r["s"] or 0) for r in StockMovement.objects.filter(stock_box__isnull=False).values("stock_box_id").annotate(s=Sum("qty"))}
    bad = []
    for box in StockBox.objects.exclude(status="terbuat").select_related("material"):
        if sums.get(box.id, 0) != box.qty:
            bad.append({"box": box, "ledger": sums.get(box.id, 0), "qty": box.qty})
    return bad
