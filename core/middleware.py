from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render

from . import context
from .exceptions import Abort, Invalid
from .utils import back, wants_json


_SCHEMA_CHECKED = False


def _ensure_schema():
    global _SCHEMA_CHECKED
    if _SCHEMA_CHECKED:
        return
    _SCHEMA_CHECKED = True
    try:
        from django.core.management import call_command
        from django.db import connection

        with connection.cursor() as cur:
            cols = {c.name for c in connection.introspection.get_table_description(cur, "master_material")}
            ucols = {c.name for c in connection.introspection.get_table_description(cur, "accounts_user")}
        if not {"track_batch", "use_pallet", "supplier_id"}.issubset(cols) or not {"must_change_password", "last_logout"}.issubset(ucols):
            call_command("migrate", interactive=False, verbosity=0)
        from master.views import sync_material_suppliers

        sync_material_suppliers(clean_obsolete=True)
    except Exception:
        pass


# Halaman yang tetap boleh dibuka selama pengguna belum mengganti password default
_PASSWORD_EXEMPT = ("/akun/ubah-password", "/logout", "/login", "/static/", "/inbox/poll")


class WmsContextMiddleware:
    """Tugas per-request:

    1. Menyimpan request aktif (agar log audit mencatat IP).
    2. Memaksa pengguna dengan password default / hasil reset untuk mengganti password lebih dulu.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        _ensure_schema()
        token = context.set_request(request)
        try:
            forced = self._must_change_password(request)
            if forced:
                return forced
            return self.get_response(request)
        finally:
            context.reset_request(token)

    @staticmethod
    def _must_change_password(request):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated or not getattr(user, "must_change_password", False):
            return None
        if request.path.startswith(_PASSWORD_EXEMPT):
            return None
        msg = "Anda wajib mengganti password default terlebih dahulu."
        if wants_json(request):
            return JsonResponse({"ok": False, "message": msg, "redirect": "/akun/ubah-password"}, status=403)
        return redirect("password.change")

    @staticmethod
    def _shift_violation(request):
        return None


class AbortMiddleware:
    """Mengubah core.exceptions.Abort menjadi halaman/JSON error (seperti abort() Laravel)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, Invalid):
            if wants_json(request):
                return JsonResponse({"ok": False, "message": " ".join(exception.messages), "errors": exception.messages}, status=422)
            for m in exception.messages:
                messages.error(request, m)
            return back(request, fallback=request.path)
        if not isinstance(exception, Abort):
            return None
        if wants_json(request):
            return JsonResponse({"ok": False, "message": exception.message}, status=exception.status)
        return render(request, "errors/abort.html", {"status": exception.status, "message": exception.message}, status=exception.status)
