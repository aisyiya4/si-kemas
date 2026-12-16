import os
from pathlib import Path

from django.contrib.messages import constants as msg

BASE_DIR = Path(__file__).resolve().parent.parent

try:  # .env opsional
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:  # pragma: no cover
    pass


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# Driver MySQL: default mysqlclient. Bila tidak bisa dikompilasi (mis. di Windows tanpa build tools),
# pasang PyMySQL lalu set DB_DRIVER=pymysql di .env.
if os.environ.get("DB_DRIVER", "").lower() == "pymysql":
    import pymysql

    pymysql.version_info = (2, 2, 1, "final", 0)  # lolos pemeriksaan versi mysqlclient di Django
    pymysql.install_as_MySQLdb()

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = ['*']

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "accounts",
    "master",
    "inbound",
    "qc",
    "outbound",
    "inventory",
    "dashboard",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.WmsContextMiddleware",  # request aktif untuk audit + penegakan shift
    "core.middleware.AbortMiddleware",
]

if DEBUG:
    INSTALLED_APPS.append("django_browser_reload")
    MIDDLEWARE.append("django_browser_reload.middleware.BrowserReloadMiddleware")

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.layout",
            ],
            "builtins": ["core.templatetags.wms"],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# ---------------------------------------------------------------- Database
# Default MySQL (sama seperti .env Laravel: DB_HOST/DB_PORT/DB_DATABASE/...).
# DB_ENGINE=sqlite hanya untuk uji cepat tanpa server MySQL.
if os.environ.get("DB_ENGINE", "mysql").lower() == "sqlite":
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.mysql",
            "NAME": os.environ.get("DB_DATABASE", "wms_bahan_kemas"),
            "USER": os.environ.get("DB_USERNAME", "root"),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("DB_PORT", "3306"),
            "OPTIONS": {
                "charset": "utf8mb4",
                "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
            },
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------- Auth
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
AUTH_PASSWORD_VALIDATORS = []  # aturan sandi (min. 8 karakter) ditegakkan di form pengguna

# ---------------------------------------------------------------- i18n / waktu
LANGUAGE_CODE = "id"
TIME_ZONE = "Asia/Jakarta"
USE_I18N = True
USE_L10N = True
# USE_TZ=False sengaja dipilih: perilaku sama dengan Laravel (waktu lokal disimpan apa adanya) dan
# lookup __date/__month di MySQL tidak butuh tabel zona waktu (CONVERT_TZ) yang sering kosong.
USE_TZ = False

# ---------------------------------------------------------------- File statis & unggahan
STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"  # foto bukti QC -> media/qc-photos/

# pesan flash: success -> "ok" (hijau), error -> "error" (merah)
MESSAGE_TAGS = {msg.SUCCESS: "ok", msg.ERROR: "error", msg.WARNING: "warning", msg.INFO: "info"}

# ---------------------------------------------------------------- Dashboard realtime
WMS_DASHBOARD_POLL_SECONDS = int(os.environ.get("WMS_DASHBOARD_POLL_SECONDS", "10"))  # jeda polling /dashboard/data (detik)
WMS_DASHBOARD_CACHE_SECONDS = int(os.environ.get("WMS_DASHBOARD_CACHE_SECONDS", "3"))  # umur cache snapshot (0 = tanpa cache)
WMS_OTD_TARGET = float(os.environ.get("WMS_OTD_TARGET", "95"))  # target On Time Delivery (persen)

# ---------------------------------------------------------------- Shift kerja & keamanan
# Tim Gudang & Produksi hanya bisa login pada jam shift-nya; sesi berakhir otomatis saat shift selesai.
# (kode, nama, mulai, selesai) — shift yang selesainya <= mulai berarti melewati tengah malam.
WMS_SHIFTS = [
    ("1", "Shift 1", "07:00", "15:00"),
    ("2", "Shift 2", "15:00", "23:00"),
    ("3", "Shift 3", "23:00", "07:00"),
]
WMS_SHIFT_EARLY_MIN = int(os.environ.get("WMS_SHIFT_EARLY_MIN", "10"))  # boleh login N menit sebelum shift mulai
# Kunci HMAC untuk segel audit & berita acara. Simpan rahasia & JANGAN diganti setelah ada data
# (mengganti kunci membuat segel lama gagal diverifikasi). Kosong = memakai DJANGO_SECRET_KEY.
WMS_INTEGRITY_KEY = os.environ.get("WMS_INTEGRITY_KEY", "")
WMS_REQUIRE_PALLET = env_bool("WMS_REQUIRE_PALLET", False)  # True = scan simpan muatan wajib menyertakan barcode palet
WMS_TRUST_PROXY = env_bool("WMS_TRUST_PROXY", False)  # True bila di belakang reverse proxy tepercaya (X-Forwarded-For)


CSRF_TRUSTED_ORIGINS = [
    'http://127.0.0.1:8080',
    'http://localhost:8080',
    'http://10.13.14.30:8080',
    'https://*.trycloudflare.com',
    'https://*.ngrok-free.dev',
    'https://*.ngrok-free.app',
    'https://*.ngrok.app',
    'https://*.ngrok.io',
]
CSRF_FAILURE_VIEW = "core.views.csrf_failure"

SESSION_COOKIE_AGE = 60 * 60 * 12  # batas atas; peran terikat-shift dibatasi lagi oleh jam selesai shift
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

# ---------------------------------------------------------------- Integrasi API ConnectServices (Outstanding PO ERP)
CONNECT_SERVICES_BASE_URL = os.environ.get("CONNECT_SERVICES_BASE_URL", "http://192.168.2.111:8010/ConnectServices").rstrip("/")
CONNECT_SERVICES_USERNAME = os.environ.get("CONNECT_SERVICES_USERNAME", "")
CONNECT_SERVICES_PASSWORD = os.environ.get("CONNECT_SERVICES_PASSWORD", "")
CONNECT_SERVICES_TIMEOUT = int(os.environ.get("CONNECT_SERVICES_TIMEOUT", "15"))
CONNECT_SERVICES_CACHE_SECONDS = int(os.environ.get("CONNECT_SERVICES_CACHE_SECONDS", "120"))

# ---------------------------------------------------------------- Sinkronisasi Otomatis Google Sheets (Apps Script Web App)
GSHEETS_WEBHOOK_URL = os.environ.get("GSHEETS_WEBHOOK_URL", "").strip()
GSHEETS_WEBHOOK_TOKEN = os.environ.get("GSHEETS_WEBHOOK_TOKEN", "").strip()
GSHEETS_EMBED_URL = os.environ.get("GSHEETS_EMBED_URL", "").strip()
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_SAVE_EVERY_REQUEST = False
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
LOGIN_REDIRECT_URL = '/'  # ganti '/' sesuai rute halaman utama/dashboard kamu

if not DEBUG:
    SECRET_KEY_DEFAULT = "dev-only-insecure-key-change-me"
    if SECRET_KEY == SECRET_KEY_DEFAULT:
        raise RuntimeError("Set DJANGO_SECRET_KEY yang kuat sebelum menjalankan dengan DJANGO_DEBUG=False.")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"