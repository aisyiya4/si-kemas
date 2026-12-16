import sys
from django.db import migrations


def remap_and_delete_old_materials(apps, schema_editor):
    if "test" in sys.argv:
        return

    Material = apps.get_model("master", "Material")
    InboundSchedule = apps.get_model("inbound", "InboundSchedule")
    Receipt = apps.get_model("inbound", "Receipt")
    StockBox = apps.get_model("inbound", "StockBox")
    StockMovement = apps.get_model("inventory", "StockMovement")
    ProductionRequestItem = apps.get_model("outbound", "ProductionRequestItem")

    pairs = [
        ("ISL-001", "00K.UMTPU.X0000014XX"),
        ("KBT-001", "00K.UMCTI.X0000002XX"),
        ("PLS-001", "00K.PLKIN.X0000004XX"),
        ("KRT-001", "00K.KTKIN.X0000002XX"),
    ]

    for old_c, new_c in pairs:
        old_m = Material.objects.filter(code=old_c).first()
        new_m = Material.objects.filter(code=new_c).first()
        if old_m and new_m:
            InboundSchedule.objects.filter(material=old_m).update(material=new_m)
            Receipt.objects.filter(material=old_m).update(material=new_m)
            StockBox.objects.filter(material=old_m).update(material=new_m)
            StockMovement.objects.filter(material=old_m).update(material=new_m)
            ProductionRequestItem.objects.filter(material=old_m).update(material=new_m)
            try:
                old_m.delete()
            except Exception:
                pass


class Migration(migrations.Migration):

    dependencies = [
        ("master", "0013_update_real_item_codes"),
        ("inbound", "0005_receipt_chk_box_logo_receipt_chk_doc_coa_and_more"),
        ("inventory", "0003_delete_cyclecount"),
        ("outbound", "0002_handover"),
    ]

    operations = [
        migrations.RunPython(remap_and_delete_old_materials, reverse_code=migrations.RunPython.noop),
    ]
