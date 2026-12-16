from functools import wraps

from django.contrib.auth import logout
from django.shortcuts import redirect

from .exceptions import Abort


def roles(*allowed, feature: str | None = None):
    """Setara middleware auth + RoleMiddleware + sinkronisasi matriks hak akses (feature)."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            user = request.user
            if not user.is_authenticated:
                from django.contrib.auth.views import redirect_to_login

                return redirect_to_login(request.get_full_path(), "login")
            if not user.is_active:
                logout(request)
                return redirect("login")
            if feature:
                from . import permissions

                if permissions.has_feature(user, feature):
                    return view(request, *args, **kwargs)
                is_admin_allowed = any(r in ("kepala", "spv", "superadmin", "admin") for r in allowed) if allowed else True
                if user.is_superuser and is_admin_allowed:
                    return view(request, *args, **kwargs)
                raise Abort(403, "Anda tidak memiliki akses ke menu ini.")
            if allowed:
                is_admin_allowed = any(r in ("kepala", "spv", "superadmin", "admin") for r in allowed)
                if user.is_superuser and is_admin_allowed:
                    pass
                elif user.role in allowed:
                    pass
                elif user.role == "kepala" and is_admin_allowed:
                    pass
                else:
                    raise Abort(403, "Anda tidak memiliki akses ke menu ini.")
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
