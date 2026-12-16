from django.apps import AppConfig
from django.db.models.signals import post_delete, post_save


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        from core import gsheets
        from inbound.models import InboundSchedule, Receipt
        from outbound.models import Handover
        from qc.models import SupplierReturn

        def on_schedule_change(sender, **kwargs):
            gsheets.trigger_sync(gsheets.SHEET_OUTSTANDING)

        def on_receipt_change(sender, **kwargs):
            gsheets.trigger_sync(gsheets.SHEET_BARANG_MASUK, gsheets.SHEET_OUTSTANDING)

        def on_supplier_return_change(sender, **kwargs):
            gsheets.trigger_sync(gsheets.SHEET_BARANG_MASUK)

        def on_handover_change(sender, instance, **kwargs):
            if instance.status in ("dikirim", "selesai", "selisih", "selisih_selesai"):
                gsheets.trigger_sync(gsheets.SHEET_BARANG_KELUAR)

        post_save.connect(on_schedule_change, sender=InboundSchedule, weak=False)
        post_delete.connect(on_schedule_change, sender=InboundSchedule, weak=False)
        post_save.connect(on_receipt_change, sender=Receipt, weak=False)
        post_delete.connect(on_receipt_change, sender=Receipt, weak=False)
        post_save.connect(on_supplier_return_change, sender=SupplierReturn, weak=False)
        post_delete.connect(on_supplier_return_change, sender=SupplierReturn, weak=False)
        post_save.connect(on_handover_change, sender=Handover, weak=False)
