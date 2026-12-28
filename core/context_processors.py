import fnmatch

from django.urls import reverse

from . import notify, utils
from .inbox import _item
from .models import Notification

# Inbox ditaruh tepat di bawah Dashboard oleh layout() (punya lencana belum-dibaca)
INBOX_ICON = "inbox"

# Struktur Sidebar bertingkat (Sub Sidebar / Dropdown Accordion):
MENU_STRUCTURE = [
    {
        "type": "item",
        "label": "Dashboard",
        "url_name": "dashboard",
        "url_kwargs": {},
        "pattern": "dashboard*",
        "allowed": ["gudang", "qc", "produksi", "kepala", "spv"],
        "perm_key": "dashboard",
        "icon": "home",
    },
    {
        "type": "group",
        "label": "Barang Masuk",
        "icon": "truck",
        "allowed": ["gudang", "kepala", "spv"],
        "perm_key": "inbound",
        "children": [
            {
                "label": "Jadwal Kedatangan Barang",
                "url_name": "schedules.index",
                "url_kwargs": {},
                "pattern": "schedules*",
                "allowed": ["gudang", "kepala", "spv"],
                "perm_key": "inbound.schedule",
            },
            {
                "label": "Kedatangan Barang",
                "url_name": "receipts.index",
                "url_kwargs": {},
                "pattern": "receipts*",
                "allowed": ["gudang", "kepala", "spv"],
                "perm_key": "inbound.receipt",
            },
            {
                "label": "Simpan Barang",
                "url_name": "putaway.index",
                "url_kwargs": {},
                "pattern": "putaway*",
                "allowed": ["gudang", "kepala", "spv"],
                "perm_key": "inbound.putaway",
            },
        ],
    },
    {
        "type": "item",
        "label": "Form Permintaan",
        "url_name": "requests.index",
        "url_kwargs": {},
        "pattern": "requests*",
        "allowed": ["produksi", "kepala", "spv"],
        "perm_key": "requests",
        "icon": "file-text",
    },
    {
        "type": "item",
        "label": "Barang Keluar",
        "url_name": "outbound.index",
        "url_kwargs": {},
        "pattern": "outbound*|handover*",
        "allowed": ["gudang", "kepala", "spv"],
        "perm_key": "outbound",
        "icon": "tray-out",
    },
    {
        "type": "group",
        "label": "Quality Control",
        "icon": "clipboard-check",
        "allowed": ["qc", "gudang", "kepala", "spv"],
        "perm_key": "qc_inspect",
        "children": [
            {
                "label": "Pengambilan Sampel",
                "url_name": "qc.sample.form",
                "url_kwargs": {},
                "pattern": "qc.sample.form*|qc.scan*|qc.sample.take*|qc.sample.new*",
                "allowed": ["qc", "kepala", "spv"],
                "perm_key": "qc_inspect.sample",
            },
            {
                "label": "Pemeriksaan QC",
                "url_name": "qc.inspect.next",
                "url_kwargs": {},
                "pattern": "qc.inspect.next*|qc.form*",
                "allowed": ["qc", "kepala", "spv"],
                "perm_key": "qc_inspect.sample",
            },
            {
                "label": "Riwayat Sampel",
                "url_name": "qc.queue",
                "url_kwargs": {},
                "pattern": "qc.queue*|qc.history*|qc.sample.show*|qc.sample.print*|qc.sample.return*",
                "allowed": ["qc", "gudang", "kepala", "spv"],
                "perm_key": "qc_inspect.print",
            },
        ],
    },
    {
        "type": "item",
        "label": "Retur Barang",
        "url_name": "qc.returns",
        "url_kwargs": {},
        "pattern": "qc.returns*",
        "allowed": ["gudang", "kepala", "spv"],
        "perm_key": "qc_approval.return",
        "icon": "rotate-ccw",
    },
    {
        "type": "group",
        "label": "Stok & Inventaris",
        "icon": "bar-chart",
        "allowed": ["gudang", "kepala", "spv"],
        "perm_key": "inventory",
        "children": [
            {
                "label": "Stok & Riwayat In/Out",
                "url_name": "inventory.stock",
                "url_kwargs": {},
                "pattern": "inventory.stock*|history*|pallets*",
                "allowed": ["gudang", "kepala", "spv"],
                "perm_key": "inventory.stock",
            },
            {
                "label": "Stock Opname",
                "url_name": "opname.index",
                "url_kwargs": {},
                "pattern": "opname*",
                "allowed": ["gudang", "kepala", "spv"],
                "perm_key": "inventory.opname",
            },
        ],
    },
    {
        "type": "group",
        "label": "Pengaturan Sistem",
        "icon": "gear",
        "allowed": ["kepala", "spv"],
        "perm_key": "master_users",
        "children": [
            {
                "label": "Master Data",
                "url_name": "master.index",
                "url_kwargs": {"type": "material"},
                "pattern": "master*",
                "allowed": ["kepala"],
                "perm_key": "master_users.master",
            },
            {
                "label": "Pengguna & Hak Akses",
                "url_name": "users.index",
                "url_kwargs": {},
                "pattern": "users*",
                "allowed": ["kepala"],
                "perm_key": "master_users.users",
            },
            {
                "label": "Audit & Integritas",
                "url_name": "audit.index",
                "url_kwargs": {},
                "pattern": "audit*",
                "allowed": ["kepala", "spv"],
                "perm_key": "master_users.audit",
            },
        ],
    },
]

# Warna tema utama sistem berdasarkan peran pengguna:
# Superadmin: #3B2A22 (#7A553A / #B08968 / #D6BFA6 / #F3E9D7) | Gudang: #33401A (#A4C639 / #F4F8E9) | Produksi: #3451A3 (#132441 / #87BBD7 / #DAF561) | QC: #EC6426 (#F8A91F / #FDE3CF / #632713)
ROLE_COLORS = {
    "kepala": "#461010",    # Superadmin: Deep Burgundy
    "spv": "#461010",       # Supervisor: Deep Burgundy
    "gudang": "#33401A",    # Gudang: Olive Green
    "produksi": "#3451A3",  # Produksi: Lapis Blue
    "qc": "#F8A91F",        # QC: Golden Yellow
}

ROLE_BG_COLORS = {
    "kepala": "#FCFBF9",    # Superadmin: Clean Warm White
    "spv": "#FCFBF9",       # Supervisor: Clean Warm White
    "gudang": "#F4F8E9",    # Gudang: Pistachio Cream
    "produksi": "#EEF5FA",  # Produksi: Soft Powder Blue Tint (#87BBD7 base)
    "qc": "#FFF9EB",        # QC: Warm Golden Cream
}

ROLE_DARK_TEXT = {
    "kepala": False,   # #461010 -> teks terang Vanilla Light (#FFF1D6)
    "spv": False,      # #461010 -> teks terang Vanilla Light (#FFF1D6)
    "gudang": False,   # #33401A -> teks kontras pistachio cream / putih
    "produksi": False, # #3451A3 -> teks terang putih / powder blue
    "qc": True,        # #F8A91F -> teks gelap dark chestnut (#632713)
}


def layout(request):
    """Menu sidebar sesuai role dengan dukungan sub sidebar (accordion) + penanda menu aktif, lencana inbox, dan jam server."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {}
    current = getattr(getattr(request, "resolver_match", None), "url_name", "") or ""
    unread = notify.unread_count(user)

    def match_pat(pat):
        if not pat:
            return False
        return any(fnmatch.fnmatch(current, p) for p in pat.split("|")) if "|" in pat else fnmatch.fnmatch(current, pat)

    from core import permissions

    menu = []
    for entry in MENU_STRUCTURE:
        perm_k = entry.get("perm_key")
        if perm_k and not permissions.has_feature(user, perm_k):
            continue
        if "allowed" in entry and user.role not in entry["allowed"]:
            continue

        if entry.get("type") == "group":
            children = []
            for child in entry.get("children", []):
                child_perm = child.get("perm_key")
                if child_perm and not permissions.has_feature(user, child_perm):
                    continue
                if "allowed" in child and user.role not in child["allowed"]:
                    continue
                is_sub_active = match_pat(child.get("pattern", ""))
                try:
                    url = reverse(child["url_name"], kwargs=child.get("url_kwargs", {}))
                except Exception:
                    url = "#"
                children.append({
                    "label": child["label"],
                    "url": url,
                    "active": is_sub_active,
                })

            if not children:
                continue

            is_group_active = any(c["active"] for c in children)
            menu.append({
                "is_group": True,
                "label": entry["label"],
                "icon": entry["icon"],
                "active": is_group_active,
                "expanded": is_group_active,
                "children": children,
            })
        else:
            is_active = match_pat(entry.get("pattern", ""))
            try:
                url = reverse(entry["url_name"], kwargs=entry.get("url_kwargs", {}))
            except Exception:
                url = "#"
            menu.append({
                "is_group": False,
                "label": entry["label"],
                "url": url,
                "icon": entry["icon"],
                "active": is_active,
                "badge": unread if entry.get("badge_key") == "inbox" else 0,
                "badge_id": "nav-inbox-badge" if entry.get("badge_key") == "inbox" else "",
            })

    sidebar_stock_items = []
    if user.role in ("gudang", "qc", "kepala", "spv") or permissions.has_feature(user, "inventory"):
        try:
            from core import stock
            for r in stock.per_material():
                m = r.material
                state = "habis" if r.available <= 0 else ("min" if r.available < m.min_stock else "aman")
                sidebar_stock_items.append({
                    "id": m.id,
                    "code": m.code,
                    "name": m.name,
                    "uom": m.uom,
                    "available": r.available,
                    "physical": r.physical,
                    "allocated": r.allocated,
                    "state": state,
                })
        except Exception:
            sidebar_stock_items = []

    now = utils.now()
    latest = notify.latest_id(user)
    recent_notifications = [
        _item(n)
        for n in Notification.objects.filter(user=user).order_by("-id")[:6]
    ]
    # Gunakan format ISO dengan offset zona waktu (+07:00) agar Date.parse di browser selalu akurat
    server_now_iso = now.strftime("%Y-%m-%dT%H:%M:%S+07:00")
    user_role = getattr(user, "role", None)
    role_color = ROLE_COLORS.get(user_role, "#B282BF")
    role_bg = ROLE_BG_COLORS.get(user_role, "#F5EFF7")
    role_dark_text = ROLE_DARK_TEXT.get(user_role, True)

    role_meta = {}
    if getattr(user, "is_authenticated", False):
        try:
            from core.views import _role_meta
            role_meta = _role_meta(user)
        except Exception:
            role_meta = {}

    return {
        "menu": menu,
        "sidebar_stock_items": sidebar_stock_items,
        "unread_count": unread,
        "latest_notification_id": latest,
        "recent_notifications": recent_notifications,
        "server_now": server_now_iso,
        "role_color": role_color,
        "role_bg": role_bg,
        "role_dark_text": role_dark_text,
        "role_meta": role_meta,
    }
