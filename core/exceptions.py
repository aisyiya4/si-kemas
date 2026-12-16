class Abort(Exception):
    """Setara abort(status, pesan) di Laravel. Ditangkap oleh core.middleware.AbortMiddleware."""

    def __init__(self, status=422, message=""):
        super().__init__(message)
        self.status = status
        self.message = message


class Invalid(Exception):
    """Setara ValidationException Laravel: pesan ditampilkan sebagai error lalu kembali ke halaman sebelumnya."""

    def __init__(self, *messages):
        super().__init__("; ".join(messages))
        self.messages = [m for m in messages if m]


class Locked(Abort):
    """Data sudah disegel / bersifat append-only dan tidak boleh diubah atau dihapus (HTTP 423)."""

    def __init__(self, message="Data ini sudah disegel dan tidak boleh diubah atau dihapus."):
        super().__init__(423, message)
