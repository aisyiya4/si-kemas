"""Request aktif disimpan per-konteks agar log audit bisa mencatat alamat IP tanpa mengubah tiap pemanggil."""
from contextvars import ContextVar

_current_request: ContextVar = ContextVar("wms_current_request", default=None)


def set_request(request):
    return _current_request.set(request)


def reset_request(token):
    _current_request.reset(token)


def current_request():
    return _current_request.get()
