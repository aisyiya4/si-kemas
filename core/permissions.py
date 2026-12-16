import json
import sys
import tempfile
from pathlib import Path

from django.conf import settings

# Kolom peran pada Matriks Konfigurasi Hak Akses & Keamanan Sistem WMS
# Superadmin: #B282BF | Gudang: #2D7766 | Produksi: #7FA2FE | QC: #F6693C
MATRIX_ROLES = [
    ("kepala", "Superadmin", "badge-role-kepala"),
    ("spv", "SPV", "badge-role-spv"),
    ("gudang", "Gudang", "badge-role-gudang"),
    ("produksi", "Produksi", "badge-role-produksi"),
    ("qc", "QC", "badge-role-qc"),
]

# Daftar modul / wewenang spesifik beserta deskripsi & peran default (selaras dengan urutan menu sidebar)
MODULES = [
    (
        "dashboard",
        "Akses Dashboard Analitik",
        "Ringkasan stok, performa gudang, dan grafik mutasi",
        ("kepala", "spv", "gudang", "produksi", "qc"),
    ),
    (
        "inbound",
        "Barang Masuk",
        "Jadwal kedatangan, penerimaan barang, dan simpan barang",
        ("kepala", "spv", "gudang"),
    ),
    (
        "requests",
        "Form Permintaan",
        "Pengajuan permintaan produksi dan konfirmasi serah terima",
        ("kepala", "spv", "produksi"),
    ),
    (
        "outbound",
        "Barang Keluar",
        "Alokasi FIFO, scan pengeluaran, bukti serah terima, dan cetak",
        ("kepala", "spv", "gudang"),
    ),
    (
        "qc_inspect",
        "Quality Control",
        "Pengambilan sampel QC dan riwayat berita acara sampel",
        ("kepala", "spv", "qc", "gudang"),
    ),
    (
        "qc_approval",
        "Retur Barang",
        "Pengembalian bahan kemas reject ke supplier",
        ("kepala", "spv", "gudang"),
    ),
    (
        "inventory",
        "Stok & Inventaris",
        "Posisi stok, riwayat in/out, stock opname, dan cek palet",
        ("kepala", "spv", "gudang"),
    ),
    (
        "master_users",
        "Pengaturan Sistem",
        "Master data, pengguna & hak akses, dan log audit",
        ("kepala", "spv"),
    ),
]

# Rincian wewenang per fitur di dalam setiap modul (dapat dicentang satu per satu)
MODULE_FEATURES: dict[str, list[tuple[str, str, tuple[str, ...]]]] = {
    "dashboard": [
        ("dashboard.stock", "Ringkasan stok & status persediaan", ("kepala", "spv", "gudang", "produksi", "qc")),
        ("dashboard.performance", "Performa gudang & tingkat layanan", ("kepala", "spv", "gudang", "produksi", "qc")),
        ("dashboard.chart", "Grafik pergerakan barang & tren mutasi", ("kepala", "spv", "gudang", "produksi", "qc")),
    ],
    "inbound": [
        ("inbound.schedule", "Jadwal Kedatangan Barang", ("kepala", "spv", "gudang")),
        ("inbound.receipt", "Penerimaan Barang & Cetak Label", ("kepala", "spv", "gudang")),
        ("inbound.putaway", "Simpan Barang (Putaway FIFO)", ("kepala", "spv", "gudang")),
        ("inbound.edit_qty", "Koreksi Kuantiti Surat Jalan", ("kepala", "spv")),
        ("inbound.approve_reprint", "Approval Checklist & Cetak Ulang Barcode", ("kepala", "spv")),
    ],
    "outbound": [
        ("outbound.allocate", "Pengeluaran Barang (Alokasi FIFO & Scan)", ("kepala", "spv", "gudang")),
        ("outbound.dispatch", "Bukti Serah Terima & Tanda Tangan", ("kepala", "spv", "gudang")),
        ("outbound.print_doc", "Cetak Bukti & Rekap Harian", ("kepala", "spv", "gudang")),
    ],
    "qc_inspect": [
        ("qc_inspect.sample", "Pengambilan Sampel", ("kepala", "spv", "qc")),
        ("qc_inspect.print", "Riwayat Sampel & Pengembalian", ("kepala", "spv", "qc", "gudang")),
        ("qc_inspect.sample_return", "Persetujuan Retur Sampel QC ke Gudang", ("kepala", "spv", "gudang")),
    ],
    "qc_approval": [
        ("qc_approval.return", "Retur Barang Reject ke Supplier", ("kepala", "spv", "gudang")),
        ("qc_approval.exchange", "Tukar Guling & Penggabungan Box", ("kepala", "spv", "gudang")),
    ],
    "requests": [
        ("requests.create", "Ajukan Permintaan Bahan Kemas", ("kepala", "spv", "produksi")),
        ("requests.confirm", "Konfirmasi Penerimaan Serah Terima", ("kepala", "spv", "produksi")),
    ],
    "inventory": [
        ("inventory.stock", "Posisi Stok & Rekap Spreadsheet", ("kepala", "spv", "gudang")),
        ("inventory.history", "Riwayat In/Out & Kartu Stok", ("kepala", "spv", "gudang")),
        ("inventory.opname", "Stock Opname & Penyesuaian Fisik", ("kepala", "spv", "gudang")),
        ("inventory.pallet", "Cek Palet & Muatan", ("kepala", "spv", "gudang")),
    ],
    "master_users": [
        ("master_users.master", "Master Data (Item, Supplier, Palet, Lokasi)", ("kepala", "spv")),
        ("master_users.users", "Pengguna & Hak Akses", ("kepala",)),
        ("master_users.audit", "Audit & Log Aktivitas", ("kepala", "spv")),
    ],
}

_LOCKED_MODULES = tuple(m[0] for m in MODULES)

_STORE_FILE = (
    Path(tempfile.gettempdir()) / "sikemas_role_permissions_test.json"
    if "test" in sys.argv
    else Path(settings.BASE_DIR) / ".role_permissions.json"
)


def default_matrix() -> dict[str, list[str]]:
    base = {key: list(defaults) for key, _title, _desc, defaults in MODULES}
    for _mod_key, feats in MODULE_FEATURES.items():
        for feat_key, _feat_label, feat_defaults in feats:
            base[feat_key] = list(feat_defaults)
    return base


def _enforce_superadmin_locks(matrix: dict[str, list[str]]) -> None:
    # Superadmin selalu memiliki akses ke seluruh modul dan fitur sistem agar tidak terkunci
    for mod_key, _title, _desc, _def in MODULES:
        if "kepala" not in matrix.get(mod_key, []):
            matrix.setdefault(mod_key, []).append("kepala")
        for feat_key, _label, _fdef in MODULE_FEATURES.get(mod_key, []):
            if "kepala" not in matrix.get(feat_key, []):
                matrix.setdefault(feat_key, []).append("kepala")


def load_matrix() -> dict[str, list[str]]:
    base = default_matrix()
    if _STORE_FILE.exists():
        try:
            saved = json.loads(_STORE_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for key in base:
                    if key in saved and isinstance(saved[key], list):
                        base[key] = [str(r) for r in saved[key]]
                # Jika file lama belum memiliki key sub-fitur baru, pertahankan default yang relevan dengan modul induknya
                for mod_key, feats in MODULE_FEATURES.items():
                    if mod_key in saved and isinstance(saved[mod_key], list):
                        saved_mod = set(str(r) for r in saved[mod_key])
                        for feat_key, _label, feat_defaults in feats:
                            if feat_key not in saved:
                                base[feat_key] = [r for r in feat_defaults if r in saved_mod or r == "kepala"]
        except Exception:
            pass
    _enforce_superadmin_locks(base)
    return base


def save_matrix(matrix: dict[str, list[str]]) -> dict[str, list[str]]:
    clean = default_matrix()
    valid_roles = {r for r, _l, _c in MATRIX_ROLES}
    for key in clean:
        if key in matrix:
            clean[key] = [r for r in matrix[key] if r in valid_roles]

    # Sinkronkan antara modul induk dan sub-fitur:
    for mod_key, feats in MODULE_FEATURES.items():
        has_any_feat_in_input = any(fk in matrix for fk, _fl, _fd in feats)
        if has_any_feat_in_input:
            # Jika sub-fitur dikirim, untuk sub-fitur yang tidak ada di dict matrix namun induknya ada, ikuti induknya
            for fk, _fl, _fd in feats:
                if fk not in matrix and mod_key in matrix:
                    clean[fk] = [r for r in matrix[mod_key] if r in valid_roles]
            # Modul induk otomatis aktif bagi peran yang memiliki minimal 1 sub-fitur aktif
            union_roles = []
            for r, _l, _c in MATRIX_ROLES:
                if any(r in clean.get(fk, []) for fk, _fl, _fd in feats):
                    union_roles.append(r)
            clean[mod_key] = union_roles
        elif mod_key in matrix:
            # Jika hanya modul induk yang dikirim (mis. dari form lama/test), terapkan ke semua sub-fiturnya
            for fk, _fl, _fd in feats:
                clean[fk] = list(clean[mod_key])

    _enforce_superadmin_locks(clean)
    try:
        _STORE_FILE.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    except Exception:
        pass
    return clean


def reset_matrix():
    try:
        if _STORE_FILE.exists():
            _STORE_FILE.unlink()
    except Exception:
        pass


def has_feature(user_or_role, feat_key: str) -> bool:
    role = getattr(user_or_role, "role", user_or_role)
    if not role:
        return False
    current = load_matrix()
    if feat_key in current:
        return role in current[feat_key]
    mod_key = feat_key.split(".", 1)[0]
    return role in current.get(mod_key, [])


def matrix_rows() -> list[dict]:
    current = load_matrix()
    rows = []
    for key, title, desc, _defaults in MODULES:
        enabled = set(current.get(key, ()))
        feats_cfg = MODULE_FEATURES.get(key, [])
        feat_rows = []
        for feat_key, feat_label, _feat_defaults in feats_cfg:
            feat_enabled = set(current.get(feat_key, enabled))
            feat_rows.append({
                "key": feat_key,
                "parent_key": key,
                "label": feat_label,
                "cells": [
                    {
                        "role": role,
                        "label": label,
                        "checked": role in feat_enabled,
                        "locked": role == "kepala" and key in _LOCKED_MODULES,
                    }
                    for role, label, _cls in MATRIX_ROLES
                ],
            })
        rows.append({
            "key": key,
            "title": title,
            "desc": desc,
            "features": feat_rows,
            "cells": [
                {
                    "role": role,
                    "label": label,
                    "checked": role in enabled,
                    "locked": role == "kepala" and key in _LOCKED_MODULES,
                }
                for role, label, _cls in MATRIX_ROLES
            ],
        })
    return rows


