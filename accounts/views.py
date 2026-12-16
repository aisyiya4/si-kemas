import base64
import datetime
import time

from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db.models.deletion import ProtectedError, RestrictedError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from core import stock, utils
from core.decorators import roles
from core.exceptions import Abort
from core.utils import flash_error, flash_form_errors, flash_ok

from .forms import DEFAULT_PASSWORD, ChangePasswordForm, UserForm
from .models import User

MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 5

def _fail(username: str):
    """Catat salah sandi; kunci akun sementara bila berulang. Pesan ke pengguna tetap seragam (anti-enumerasi)."""
    user = User.objects.filter(username=username, is_active=True).first()
    if not user:
        return
    user.failed_attempts += 1
    if user.failed_attempts >= MAX_FAILED_LOGINS:
        user.locked_until = utils.now() + datetime.timedelta(minutes=LOCK_MINUTES)
        user.failed_attempts = 0
        stock.log(user, "Akses", f"Akun {user.username} dikunci {LOCK_MINUTES} menit setelah {MAX_FAILED_LOGINS} kali salah sandi")
    user.save(update_fields=["failed_attempts", "locked_until"])

def _login_context(request, **extra):
    return {"next": request.GET.get("next", ""), **extra}

@never_cache
def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    if request.method != "POST":
        return render(request, "auth/login.html", _login_context(request))

    username = request.POST.get("username", "").strip()
    if username and not username.startswith("@") and not User.objects.filter(username=username).exists():
        if User.objects.filter(username=f"@{username}").exists():
            username = f"@{username}"
    password = request.POST.get("password", "")

    def refuse(message):
        return render(request, "auth/login.html", _login_context(request, error=message))

    existing = User.objects.filter(username=username).first()
    if existing and existing.locked_until and existing.locked_until > utils.now():
        return refuse(f"Akun dikunci sementara karena terlalu banyak salah sandi. Coba lagi pukul {existing.locked_until:%H:%M}.")

    # authenticate() menolak akun nonaktif (is_active=False), setara Auth::attempt(is_active=true)
    user = authenticate(request, username=username, password=password) if username and password else None
    if user is None:
        _fail(username)
        return refuse("Username atau password salah, atau akun nonaktif.")

    login(request, user)
    if request.POST.get("remember"):
        request.session.set_expiry(60 * 60 * 24 * 7)
    else:
        request.session.set_expiry(0)  # berakhir saat browser ditutup

    user.failed_attempts, user.locked_until = 0, None
    user.save(update_fields=["failed_attempts", "locked_until"])
    stock.log(user, "Akses", f"Login {user.name} ({user.role_label()})")

    if user.must_change_password:
        flash_error(request, "Anda masih memakai password default. Silakan ganti password terlebih dahulu.")
        return redirect("password.change")

    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect("dashboard")


def record_logout(user):
    """Catat waktu logout terakhir (dipakai logout manual maupun sesi berakhir otomatis)."""
    if user and user.is_authenticated:
        User.objects.filter(pk=user.pk).update(last_logout=utils.now())


@require_POST
def logout_view(request):
    if request.user.is_authenticated:
        stock.log(request.user, "Akses", f"Logout {request.user.name}")
        record_logout(request.user)
    logout(request)
    return redirect("login")


@login_required
def password_change(request):
    """Ganti password sendiri. Wajib bagi pengguna yang masih memakai password default / hasil reset."""
    user = request.user
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    form = ChangePasswordForm(user, request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            user.set_password(form.cleaned_data["new_password"])
            user.must_change_password = False
            user.failed_attempts, user.locked_until = 0, None
            user.save()
            update_session_auth_hash(request, user)  # tetap login setelah ganti password
            stock.log(user, "Akses", f"{user.name} mengganti password")
            if is_ajax:
                return JsonResponse({"ok": True, "message": "Password berhasil diganti."})
            flash_ok(request, "Password berhasil diganti.")
            return redirect("dashboard")
        if is_ajax:
            return JsonResponse(
                {
                    "ok": False,
                    "errors": {field: [str(e) for e in errs] for field, errs in form.errors.items()},
                },
                status=400,
            )
        flash_form_errors(request, form)
    return render(request, "auth/password_change.html", {"form": form, "forced": user.must_change_password})


# ---------------------------------------------------------------- Pengguna (Supervisor)
@roles("kepala")
def users_index(request):
    from core import permissions

    active_tab = request.GET.get("tab", "pengguna")
    if active_tab not in ("pengguna", "akses"):
        active_tab = "pengguna"
    status_tab = request.GET.get("status", "aktif")
    if status_tab not in ("aktif", "nonaktif", "semua"):
        status_tab = "aktif"

    users_qs = list(User.objects.order_by("name"))
    users_active = [u for u in users_qs if u.is_active]
    users_inactive = [u for u in users_qs if not u.is_active]

    return render(request, "users/index.html", {
        "users": users_qs,
        "users_active": users_active,
        "users_inactive": users_inactive,
        "status_tab": status_tab,
        "roles": User.ROLES,
        "default_password": DEFAULT_PASSWORD,
        "matrix_roles": permissions.MATRIX_ROLES,
        "matrix_rows": permissions.matrix_rows(),
        "active_tab": active_tab,
    })


@roles("kepala")
@require_POST
def users_permissions(request):
    """Simpan Matriks Konfigurasi Hak Akses & Keamanan Sistem WMS."""
    from django.urls import reverse
    from core import permissions

    if request.POST.get("reset") == "1":
        permissions.reset_matrix()
        stock.log(request.user, "Pengguna", "Matriks konfigurasi hak akses dikembalikan ke pengaturan awal")
        flash_ok(request, "Matriks hak akses dikembalikan ke pengaturan awal.")
        return redirect(f"{reverse('users.index')}?tab=akses")

    new_matrix = {}
    per_feature = request.POST.get("per_feature_mode") == "1"
    for key, _title, _desc, _defaults in permissions.MODULES:
        if not per_feature or f"perm_{key}" in request.POST:
            new_matrix[key] = request.POST.getlist(f"perm_{key}")
        for feat_key, _feat_label, _feat_defaults in permissions.MODULE_FEATURES.get(key, []):
            if per_feature or f"perm_{feat_key}" in request.POST:
                new_matrix[feat_key] = request.POST.getlist(f"perm_{feat_key}")
    permissions.save_matrix(new_matrix)
    stock.log(request.user, "Pengguna", "Matriks konfigurasi hak akses & keamanan sistem diperbarui")
    flash_ok(request, "Konfigurasi hak akses berhasil disimpan.")
    return redirect(f"{reverse('users.index')}?tab=akses")


def _form_context(form, user, is_self):
    qs = User.objects.all()
    if user and user.pk:
        qs = qs.exclude(pk=user.pk)
    existing_users = list(qs.values("username", "name"))
    return {
        "form": form,
        "target": user,
        "roles": User.ROLES,
        "is_self": is_self,
        "default_password": DEFAULT_PASSWORD,
        "existing_users": existing_users,
    }


@roles("kepala")
def users_create(request):
    user = User(is_active=True, role="gudang")
    form = UserForm(request.POST or None, instance=user)
    if request.method == "POST":
        if form.is_valid():
            saved = form.save()
            stock.log(request.user, "Pengguna", f"Pengguna {saved.username} ({saved.role_label()}) ditambahkan dengan password default")
            flash_ok(request, f"Pengguna ditambahkan. Password awal: {DEFAULT_PASSWORD} (wajib diganti saat login pertama).")
            return redirect("users.index")
        flash_form_errors(request, form)
    return render(request, "users/form.html", _form_context(form, user, False))


@roles("kepala")
def users_edit(request, pk):
    user = get_object_or_404(User, pk=pk)
    is_self = user.pk == request.user.pk
    data = request.POST.copy() if request.method == "POST" else None
    if data is not None and is_self:
        # Jangan sampai Supervisor menonaktifkan / menurunkan dirinya sendiri
        data["role"] = user.role
        data["is_active"] = "on"
    form = UserForm(data, instance=user)
    if request.method == "POST":
        if form.is_valid():
            saved = form.save()
            if saved.is_active and (saved.locked_until or saved.failed_attempts):
                saved.locked_until = None
                saved.failed_attempts = 0
                saved.save(update_fields=["locked_until", "failed_attempts"])
            stock.log(request.user, "Pengguna", f"Pengguna {saved.username} diperbarui (role {saved.role_label()})")
            flash_ok(request, "Pengguna diperbarui.")
            return redirect("users.index")
        flash_form_errors(request, form)
    return render(request, "users/form.html", _form_context(form, user, is_self))


@roles("kepala")
@require_POST
def users_destroy(request, pk):
    user = get_object_or_404(User, pk=pk)
    if user.pk == request.user.pk:
        raise Abort(422, "Tidak bisa menghapus akun sendiri.")
    try:
        user.delete()
    except (ProtectedError, RestrictedError):
        flash_error(request, "Pengguna masih dipakai transaksi dan tidak bisa dihapus.")
        return redirect("users.index")
    stock.log(request.user, "Pengguna", f"Pengguna {user.username} dihapus")
    flash_ok(request, "Pengguna dihapus.")
    return redirect("users.index")


@roles("kepala")
@require_POST
def users_toggle_status(request, pk):
    """Aktifkan atau nonaktifkan akun pengguna langsung dari daftar pengguna."""
    from django.urls import reverse

    user = get_object_or_404(User, pk=pk)
    if user.pk == request.user.pk:
        flash_error(request, "Anda tidak bisa menonaktifkan akun sendiri.")
        return redirect("users.index")

    user.is_active = not user.is_active
    if user.is_active:
        user.locked_until = None
        user.failed_attempts = 0
        action_msg = f"Akun {user.name} ({user.username}) berhasil diaktifkan kembali."
        target_tab = "aktif"
    else:
        action_msg = f"Akun {user.name} ({user.username}) dinonaktifkan."
        target_tab = "nonaktif"

    user.save(update_fields=["is_active", "locked_until", "failed_attempts"])
    stock.log(request.user, "Pengguna", f"Status akun {user.username} diubah menjadi {'Aktif' if user.is_active else 'Nonaktif'}")
    flash_ok(request, action_msg)
    return redirect(f"{reverse('users.index')}?status={target_tab}")


@roles("kepala")
@require_POST
def users_reset_password(request, pk):
    """Superadmin mereset password pengguna ke password default; pengguna wajib menggantinya saat login."""
    user = get_object_or_404(User, pk=pk)
    if user.pk == request.user.pk:
        flash_error(request, "Untuk akun sendiri gunakan menu Ubah Password.")
        return redirect("users.index")
    user.set_password(DEFAULT_PASSWORD)
    user.must_change_password = True
    user.failed_attempts, user.locked_until = 0, None  # sekaligus membuka kunci akun
    user.save()
    stock.log(request.user, "Pengguna", f"Password {user.username} direset ke default oleh {request.user.name}")
    flash_ok(request, f"Password {user.username} direset ke {DEFAULT_PASSWORD}. Pengguna wajib mengganti saat login berikutnya.")
    return redirect("users.index")


@login_required
def signature_manage(request):
    """Halaman / Modal pengaturan tanda tangan digital mandiri bagi pengguna (Upload PNG atau Coret Tangan)."""
    user = request.user
    next_url = request.POST.get("next") or request.GET.get("next") or request.META.get("HTTP_REFERER") or "/dashboard"
    if not next_url or "/akun/tanda-tangan" in next_url or next_url == "/":
        next_url = "/dashboard"

    if request.method == "POST":
        action = request.POST.get("action", "")

        # 1. Aksi Hapus Tanda Tangan
        if action == "delete":
            if user.signature:
                user.signature.delete(save=False)
                user.signature = None
                user.save(update_fields=["signature"])
                stock.log(user, "Profil", f"Tanda tangan digital pengguna {user.name} dihapus.")
                flash_ok(request, "Tanda tangan digital Anda berhasil dihapus.")
            return redirect(next_url)

        # 2. Aksi Simpan dari Canvas Coretan Tangan (Data URL Base64)
        signature_data = request.POST.get("signature_data", "").strip()
        if signature_data and signature_data.startswith("data:image/"):
            try:
                format_info, imgstr = signature_data.split(";base64,")
                ext = format_info.split("/")[-1]
                if ext not in ["png", "jpeg", "jpg"]:
                    ext = "png"
                file_name = f"sig_{user.pk}_{int(time.time())}.{ext}"
                if user.signature:
                    user.signature.delete(save=False)
                user.signature.save(file_name, ContentFile(base64.b64decode(imgstr)), save=True)
                stock.log(user, "Profil", f"Tanda tangan digital {user.name} diperbarui via kanvas sentuh.")
                flash_ok(request, "Tanda tangan digital berhasil disimpan.")
                return redirect(next_url)
            except Exception as e:
                flash_error(request, f"Gagal memproses tanda tangan kanvas: {e}")
                return redirect(next_url)

        # 3. Aksi Simpan dari Upload File Gambar
        signature_file = request.FILES.get("signature_file")
        if signature_file:
            allowed_extensions = [".png", ".jpg", ".jpeg"]
            ext = "." + signature_file.name.split(".")[-1].lower() if "." in signature_file.name else ""
            if ext not in allowed_extensions:
                flash_error(request, "Format file tidak didukung. Harap upload gambar berformat .png atau .jpg/.jpeg.")
                return redirect(next_url)
            if signature_file.size > 2 * 1024 * 1024:
                flash_error(request, "Ukuran file terlalu besar (maksimal 2MB).")
                return redirect(next_url)

            if user.signature:
                user.signature.delete(save=False)
            file_name = f"sig_{user.pk}_{int(time.time())}{ext}"
            user.signature.save(file_name, signature_file, save=True)
            stock.log(user, "Profil", f"Tanda tangan digital {user.name} diperbarui via upload file gambar.")
            flash_ok(request, "Tanda tangan digital berhasil diupload dan disimpan.")
            return redirect(next_url)

        flash_error(request, "Silakan pilih file gambar atau buat coretan tanda tangan terlebih dahulu.")
        return redirect(next_url)

    # Jika GET request ke /akun/tanda-tangan: arahkan ke halaman asal / dashboard sambil memunculkan modal
    sep = "&" if "?" in next_url else "?"
    return redirect(f"{next_url}{sep}open_signature=1")
