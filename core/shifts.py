"""Definisi & perhitungan shift kerja.

Tim Gudang dan Tim Produksi hanya bisa masuk pada shift yang ditugaskan kepadanya, dan sesi
otomatis berakhir ketika shift selesai. Jam shift diatur lewat ``settings.WMS_SHIFTS``.
"""
import datetime
from dataclasses import dataclass

from django.conf import settings

# Peran yang terikat shift (login hanya pada jam shift-nya).
SHIFT_ROLES = ("gudang", "produksi")

ANY = "semua"  # nilai shift untuk peran yang tidak terikat shift (QC, Supervisor)


@dataclass(frozen=True)
class Shift:
    code: str
    name: str
    start: datetime.time
    end: datetime.time

    @property
    def overnight(self) -> bool:
        return self.end <= self.start

    @property
    def label(self) -> str:
        return f"{self.name} ({self.start:%H:%M}–{self.end:%H:%M})"

    def window(self, day: datetime.date):
        """(mulai, selesai) untuk shift yang DIMULAI pada tanggal `day`."""
        begin = datetime.datetime.combine(day, self.start)
        finish = datetime.datetime.combine(day, self.end)
        if self.overnight:
            finish += datetime.timedelta(days=1)
        return begin, finish


def _parse(value: str) -> datetime.time:
    h, m = value.split(":")
    return datetime.time(int(h), int(m))


def all_shifts() -> list[Shift]:
    cfg = getattr(settings, "WMS_SHIFTS", None) or [
        ("1", "Shift 1", "07:00", "15:00"),
        ("2", "Shift 2", "15:00", "23:00"),
        ("3", "Shift 3", "23:00", "07:00"),
    ]
    return [Shift(code, name, _parse(start), _parse(end)) for code, name, start, end in cfg]


def get(code) -> Shift | None:
    return next((s for s in all_shifts() if s.code == str(code)), None)


def choices() -> list[tuple[str, str]]:
    return [(s.code, s.label) for s in all_shifts()]


def active_window(now: datetime.datetime, shift: Shift):
    """Jendela (mulai, selesai) shift yang sedang berjalan pada `now`, atau None."""
    for day in (now.date() - datetime.timedelta(days=1), now.date()):
        begin, finish = shift.window(day)
        if begin <= now < finish:
            return begin, finish
    return None


def current(now: datetime.datetime | None = None):
    """Shift yang sedang berjalan: (Shift, mulai, selesai). Selalu ada karena shift menutup 24 jam."""
    now = now or datetime.datetime.now()
    for shift in all_shifts():
        win = active_window(now, shift)
        if win:
            return shift, win[0], win[1]
    return None, None, None


def can_login(user_shift: str, now: datetime.datetime | None = None):
    """Boleh masuk sekarang? Mengembalikan (boleh, shift_aktif, mulai, selesai).

    Masuk diizinkan pada shift yang ditugaskan, dan sampai ``WMS_SHIFT_EARLY_MIN`` menit sebelum
    shift itu mulai (agar serah-terima antar-shift tidak terhambat).
    """
    now = now or datetime.datetime.now()
    cur, start, end = current(now)
    if cur and cur.code == str(user_shift):
        return True, cur, start, end
    early = datetime.timedelta(minutes=getattr(settings, "WMS_SHIFT_EARLY_MIN", 10))
    mine = get(user_shift)
    if mine:
        probe = now + early
        win = active_window(probe, mine)
        if win and now < win[0]:  # shift milik user baru mulai dalam hitungan menit
            return True, mine, win[0], win[1]
    return False, cur, start, end


def snapshot(now: datetime.datetime | None = None) -> dict:
    """Data ringkas shift berjalan untuk template / JSON (jam realtime di header & login)."""
    now = now or datetime.datetime.now()
    cur, start, end = current(now)
    total = (end - start).total_seconds() if cur else 0
    left = max(0, int((end - now).total_seconds())) if cur else 0
    return {
        "code": cur.code if cur else "",
        "name": cur.name if cur else "—",
        "label": cur.label if cur else "—",
        "start": start.isoformat() if cur else "",
        "end": end.isoformat() if cur else "",
        "seconds_left": left,
        "progress": round(100 * (1 - left / total), 1) if total else 0,
        "all": [{"code": s.code, "name": s.name, "range": f"{s.start:%H:%M}–{s.end:%H:%M}"} for s in all_shifts()],
    }
