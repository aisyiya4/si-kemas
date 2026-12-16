"""Client & helper integrasi API ConnectServices (Outstanding PO ERP).

Alur autentikasi sesuai manual:
1. POST /api/auth/login dengan body {"email": username, "password": password}
   -> simpan accessToken, refreshToken, dan waktu kedaluwarsa di memori.
2. GET /api/outstanding-po dengan header Authorization: Bearer <accessToken>.
3. Sebelum kedaluwarsa atau saat menerima 401 -> POST /api/auth/refresh; bila gagal -> login ulang.
"""

from __future__ import annotations

import datetime
import re
import threading
import time
from typing import Any

import requests
from django.conf import settings
from django.core.cache import cache

from core import utils

_LOCK = threading.Lock()
_TOKEN_STATE: dict[str, Any] = {
    "access_token": "",
    "refresh_token": "",
    "expires_at": 0.0,
}

_PO_CACHE_KEY = "connect_services:outstanding_po:v1"
_PO_COOLDOWN_KEY = "connect_services:outstanding_po:cooldown"
_LEGAL_ENTITY_RE = re.compile(r"\b(pt|cv|ud|tbk|persero|pd|fa|koperasi|ltd|inc|corp|co)\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class ConnectServicesError(Exception):
    """Error terstruktur dari komunikasi API ConnectServices."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _config() -> tuple[str, str, str, int, int]:
    base_url = (getattr(settings, "CONNECT_SERVICES_BASE_URL", "") or "").rstrip("/")
    username = (getattr(settings, "CONNECT_SERVICES_USERNAME", "") or "").strip()
    password = getattr(settings, "CONNECT_SERVICES_PASSWORD", "") or ""
    timeout = int(getattr(settings, "CONNECT_SERVICES_TIMEOUT", 15) or 15)
    cache_sec = int(getattr(settings, "CONNECT_SERVICES_CACHE_SECONDS", 120) or 120)
    return base_url, username, password, timeout, cache_sec


def _friendly_http_error(status_code: int, context: str = "data") -> str:
    if status_code == 400:
        return "Format permintaan ke server ERP tidak valid (400 Bad Request)."
    if status_code == 401:
        if context == "login":
            return "Login ERP ditolak (401). Periksa username/password ConnectServices di konfigurasi .env atau akun mungkin terkunci."
        return "Tiket akses ERP tidak valid atau kedaluwarsa (401 Unauthorized)."
    if status_code == 403:
        return "Akun ERP tidak memiliki hak akses ke endpoint outstanding-po atau akun terkunci (403 Forbidden)."
    if status_code == 404:
        return "Endpoint API ConnectServices tidak ditemukan (404). Periksa CONNECT_SERVICES_BASE_URL."
    if status_code == 429:
        return "Terlalu banyak permintaan ke server ERP (429). Tunggu 1 menit sebelum mencoba lagi."
    if status_code == 503:
        return "Database sumber data ERP sedang tidak dapat dihubungi (503 Service Unavailable). Coba lagi beberapa saat."
    if status_code >= 500:
        return f"Terjadi kesalahan pada server ERP ({status_code}). Lapor tim IT bila berlanjut."
    return f"Gagal menghubungi server ERP (HTTP {status_code})."


def _store_tokens(payload: dict[str, Any]) -> str:
    access = (payload.get("accessToken") or "").strip()
    refresh = (payload.get("refreshToken") or "").strip()
    expires_in = int(payload.get("expiresIn") or 3600)
    if not access:
        raise ConnectServicesError("Respons login ERP tidak mengandung accessToken.", 502)
    # Perbarui 60 detik lebih awal sebelum kedaluwarsa
    _TOKEN_STATE["access_token"] = access
    if refresh:
        _TOKEN_STATE["refresh_token"] = refresh
    _TOKEN_STATE["expires_at"] = time.time() + max(60, expires_in - 60)
    return access


def _login_locked() -> str:
    base_url, username, password, timeout, _ = _config()
    if not base_url or not username or not password:
        raise ConnectServicesError(
            "Konfigurasi API ConnectServices belum lengkap. Isi CONNECT_SERVICES_BASE_URL, "
            "CONNECT_SERVICES_USERNAME, dan CONNECT_SERVICES_PASSWORD di file .env.",
            503,
        )
    url = f"{base_url}/api/auth/login"
    try:
        resp = requests.post(
            url,
            json={"email": username, "password": password},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=timeout,
        )
    except requests.RequestException:
        raise ConnectServicesError(
            "Tidak dapat terhubung ke server ConnectServices. Pastikan berada di jaringan internal kantor.",
            503,
        )
    if resp.status_code != 200:
        raise ConnectServicesError(_friendly_http_error(resp.status_code, context="login"), resp.status_code)
    try:
        data = resp.json()
    except ValueError:
        raise ConnectServicesError("Respons login ERP bukan format JSON yang valid.", 502)
    return _store_tokens(data)


def _refresh_locked() -> str:
    refresh_token = _TOKEN_STATE.get("refresh_token") or ""
    if not refresh_token:
        return _login_locked()
    base_url, _, _, timeout, _ = _config()
    url = f"{base_url}/api/auth/refresh"
    try:
        resp = requests.post(
            url,
            json={"refreshToken": refresh_token},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=timeout,
        )
    except requests.RequestException:
        raise ConnectServicesError("Tidak dapat terhubung ke server ConnectServices saat refresh token.", 503)
    if resp.status_code == 200:
        try:
            return _store_tokens(resp.json())
        except ValueError:
            pass
    # Bila refresh ditolak (mis. lewat 8 jam), fallback ke login ulang
    _TOKEN_STATE["access_token"] = ""
    _TOKEN_STATE["refresh_token"] = ""
    _TOKEN_STATE["expires_at"] = 0.0
    return _login_locked()


def _get_valid_token(force_refresh: bool = False) -> str:
    with _LOCK:
        now_ts = time.time()
        if not force_refresh and _TOKEN_STATE["access_token"] and now_ts < _TOKEN_STATE["expires_at"]:
            return _TOKEN_STATE["access_token"]
        if _TOKEN_STATE["refresh_token"]:
            return _refresh_locked()
        return _login_locked()


def fetch_raw_outstanding_po() -> list[dict[str, Any]]:
    """Ambil daftar mentah Outstanding PO dari GET /api/outstanding-po."""
    base_url, _, _, timeout, _ = _config()
    if not base_url:
        raise ConnectServicesError("CONNECT_SERVICES_BASE_URL belum diatur di .env.", 503)

    url = f"{base_url}/api/outstanding-po"
    token = _get_valid_token(force_refresh=False)

    for attempt in range(2):
        try:
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=timeout,
            )
        except requests.RequestException:
            raise ConnectServicesError(
                "Gagal menghubungi endpoint Outstanding PO ConnectServices. Periksa koneksi jaringan internal.",
                503,
            )

        if resp.status_code == 401 and attempt == 0:
            # Token habis / invalid: refresh atau login ulang 1 kali
            token = _get_valid_token(force_refresh=True)
            continue

        if resp.status_code != 200:
            raise ConnectServicesError(_friendly_http_error(resp.status_code, context="data"), resp.status_code)

        try:
            data = resp.json()
        except ValueError:
            raise ConnectServicesError("Respons Outstanding PO ERP bukan format JSON yang valid.", 502)

        if not isinstance(data, list):
            raise ConnectServicesError("Format data Outstanding PO ERP tidak sesuai (harus berupa daftar/array).", 502)
        return data

    raise ConnectServicesError(_friendly_http_error(401, context="data"), 401)


# ---------------------------------------------------------------- Helpers Pencocokan Master Data
def normalize_company_name(name: str) -> str:
    """Normalisasi nama perusahaan agar 'PT. Kedawung Setia' cocok dengan 'KEDAWUNG SETIA, PT'."""
    if not name:
        return ""
    cleaned = _NON_ALNUM_RE.sub(" ", name.lower()).strip()
    cleaned = _LEGAL_ENTITY_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def normalize_text(text: str) -> str:
    if not text:
        return ""
    return " ".join(_NON_ALNUM_RE.sub(" ", text.lower()).split())


def match_supplier(supplier_name: str, suppliers=None):
    """Cocokkan supplierName dari ERP dengan record master.Supplier."""
    from master.models import Supplier

    raw = (supplier_name or "").strip()
    if not raw:
        return None

    sup_list = list(suppliers) if suppliers is not None else list(Supplier.objects.all())
    raw_low = raw.lower()
    # 1. Cocok persis (case-insensitive)
    for s in sup_list:
        if (s.name or "").strip().lower() == raw_low:
            return s

    # 2. Cocok setelah normalisasi (abaikan PT/CV/titik/koma)
    norm_target = normalize_company_name(raw)
    if norm_target:
        for s in sup_list:
            if normalize_company_name(s.name) == norm_target:
                return s
        # 2b. Cocok tanpa spasi (misal 'Mutiara Cahaya' vs 'MUTIARACAHAYA')
        compact_target = norm_target.replace(" ", "")
        for s in sup_list:
            if normalize_company_name(s.name).replace(" ", "") == compact_target:
                return s
        # 3. Fallback: substring tunggal bila jelas merujuk ke 1 supplier
        partial = [
            s for s in sup_list
            if (ns := normalize_company_name(s.name)) and (norm_target in ns or ns in norm_target)
        ]
        if len(partial) == 1:
            return partial[0]

    return None


def match_material(item_code: str, item_description: str = "", materials=None):
    """Cocokkan itemCode (utama) atau itemDescription (cadangan) dari ERP ke master.Material."""
    from master.models import Material

    code_clean = (item_code or "").strip().upper()
    desc_clean = (item_description or "").strip()
    mat_list = list(materials) if materials is not None else list(Material.objects.all())

    # 1. Pencocokan utama: kode barang (case-insensitive)
    if code_clean:
        for m in mat_list:
            if (m.code or "").strip().upper() == code_clean:
                return m

    # 2. Cadangan: nama barang persis setelah normalisasi
    norm_desc = normalize_text(desc_clean)
    if norm_desc:
        for m in mat_list:
            if normalize_text(m.name) == norm_desc:
                return m

    return None


def _parse_iso_date(val: Any) -> str:
    if not val:
        return ""
    s = str(val).strip()
    if len(s) >= 10:
        try:
            datetime.date.fromisoformat(s[:10])
            return s[:10]
        except ValueError:
            pass
    return ""


def _safe_int(val: Any) -> int:
    try:
        return max(0, int(round(float(val))))
    except (TypeError, ValueError):
        return 0


def enrich_outstanding_pos(
    raw_items: list[dict[str, Any]],
    synced_at: str = "",
    cached: bool = False,
    source: str = "oracle",
) -> dict[str, Any]:
    """Perkaya daftar PO mentah (API Oracle / CSV / Excel) dengan Master Supplier, Material, & status jadwal."""
    from inbound.models import InboundSchedule
    from master.models import Material, Supplier

    suppliers = list(Supplier.objects.all())
    materials = list(Material.objects.all())

    active_schedules = list(
        InboundSchedule.objects.exclude(status="selesai").values(
            "id", "po_number", "material_id", "po_header_id", "line_number", "expected_date"
        )
    )
    erp_keys = {
        (s["po_header_id"], s["line_number"])
        for s in active_schedules
        if s["po_header_id"] is not None and s["line_number"] is not None
    }
    po_mat_keys = {
        ((s["po_number"] or "").strip().upper(), s["material_id"])
        for s in active_schedules
        if s["po_number"] and s["material_id"]
    }

    enriched = []
    for row in raw_items:
        po_number = str(row.get("poNumber") or "").strip().upper()
        po_header_id = row.get("poHeaderId")
        line_number = row.get("lineNumber")
        supplier_name = str(row.get("supplierName") or "").strip()
        item_code = str(row.get("itemCode") or "").strip()
        item_desc = str(row.get("itemDescription") or "").strip()
        po_date = _parse_iso_date(row.get("poDate"))

        ordered_qty = _safe_int(row.get("orderedQuantity"))
        received_qty = _safe_int(row.get("receivedQuantity"))
        outstanding_qty = _safe_int(row.get("outstandingQuantity"))

        sup = match_supplier(supplier_name, suppliers=suppliers)
        mat = match_material(item_code, item_desc, materials=materials)

        already_scheduled = False
        if po_header_id is not None and line_number is not None and (po_header_id, line_number) in erp_keys:
            already_scheduled = True
        elif po_number and mat and (po_number, mat.id) in po_mat_keys:
            already_scheduled = True

        enriched.append({
            "poHeaderId": po_header_id,
            "lineNumber": line_number,
            "poNumber": po_number,
            "poDate": po_date,
            "status": str(row.get("status") or "APPROVED"),
            "supplierName": supplier_name,
            "itemCode": item_code,
            "itemDescription": item_desc,
            "orderedQuantity": ordered_qty,
            "receivedQuantity": received_qty,
            "outstandingQuantity": outstanding_qty,
            "planned_qty": outstanding_qty,
            "matched_supplier_id": sup.id if sup else None,
            "matched_supplier_name": sup.name if sup else "",
            "matched_material_id": mat.id if mat else None,
            "matched_material_code": mat.code if mat else "",
            "matched_material_name": mat.name if mat else "",
            "matched_material_uom": mat.uom if mat else "Pcs",
            "already_scheduled": already_scheduled,
            "ready": bool(sup and mat),
        })

    return {
        "items": enriched,
        "total": len(enriched),
        "synced_at": synced_at or utils.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cached": cached,
        "source": source,
    }


def get_outstanding_pos(force_refresh: bool = False) -> dict[str, Any]:
    """Ambil Outstanding PO dari ConnectServices + perkaya dengan pencocokan Supplier, Material, & Jadwal aktif."""
    _, _, _, _, cache_sec = _config()

    raw_payload = None
    from_cache = False
    if not force_refresh and cache_sec > 0:
        raw_payload = cache.get(_PO_CACHE_KEY)
        if raw_payload is not None:
            from_cache = True
    elif force_refresh and cache.get(_PO_COOLDOWN_KEY):
        # Lindungi dari spam refresh (cooldown 10 detik)
        cached_now = cache.get(_PO_CACHE_KEY)
        if cached_now is not None:
            raw_payload = cached_now
            from_cache = True

    if raw_payload is None:
        raw_items = fetch_raw_outstanding_po()
        synced_at = utils.now().strftime("%Y-%m-%d %H:%M:%S")
        raw_payload = {"items": raw_items, "synced_at": synced_at}
        if cache_sec > 0:
            cache.set(_PO_CACHE_KEY, raw_payload, timeout=cache_sec)
        cache.set(_PO_COOLDOWN_KEY, True, timeout=10)

    return enrich_outstanding_pos(
        raw_payload["items"],
        synced_at=raw_payload["synced_at"],
        cached=from_cache,
        source="oracle",
    )
