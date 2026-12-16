"""Periksa keutuhan data: rantai log audit, buku besar stok, dan segel berita acara serah terima.

Jalankan berkala (mis. cron harian):  python manage.py verify_audit
Keluar dengan kode 1 bila ada temuan, sehingga bisa dipasang pada monitoring.
"""
import sys

from django.core.management.base import BaseCommand

from core import integrity
from outbound.models import Handover


class Command(BaseCommand):
    help = "Verifikasi rantai audit, buku besar stok, dan segel serah terima."

    def handle(self, *args, **opts):
        bad = 0
        chain = integrity.verify_audit_chain()
        self.stdout.write(f"Rantai audit : {chain.checked} baris terverifikasi" + (f", {chain.legacy} baris lama (sebelum rantai)" if chain.legacy else ""))
        for p in chain.problems:
            bad += 1
            self.stdout.write(self.style.ERROR(f"  ✗ {p}"))

        ledger = integrity.ledger_mismatches()
        self.stdout.write(f"Buku besar   : {len(ledger)} muatan tidak cocok")
        for m in ledger:
            bad += 1
            self.stdout.write(self.style.ERROR(f"  ✗ {m['box'].barcode}: qty {m['qty']} ≠ buku besar {m['ledger']}"))

        handovers = Handover.objects.exclude(sender_seal="")
        broken = 0
        for h in handovers:
            for p in h.verify():
                broken += 1
                bad += 1
                self.stdout.write(self.style.ERROR(f"  ✗ {h.number}: {p}"))
        self.stdout.write(f"Segel serah terima : {handovers.count()} berita acara, {broken} bermasalah")

        from qc.models import SampleHandover

        samples = SampleHandover.objects.exclude(sender_seal="")
        broken = 0
        for s in samples:
            for p in s.verify():
                broken += 1
                bad += 1
                self.stdout.write(self.style.ERROR(f"  ✗ {s.number}: {p}"))
        self.stdout.write(f"Segel serah terima sampel : {samples.count()} berita acara, {broken} bermasalah")

        if bad:
            self.stdout.write(self.style.ERROR(f"\n{bad} temuan — data kemungkinan telah dimanipulasi."))
            sys.exit(1)
        self.stdout.write(self.style.SUCCESS("\nSemua pemeriksaan integritas lulus."))
