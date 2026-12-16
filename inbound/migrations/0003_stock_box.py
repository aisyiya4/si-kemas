"""Palet permanen -> kotak berbarcode: StockPallet menjadi StockBox dengan barcode sendiri."""
import django.db.models.deletion
from django.db import migrations, models


def fill_barcodes(apps, schema_editor):
    """Barcode palet lama dipakai sebagai barcode kotak; baris tanpa palet diberi barcode baru."""
    StockBox = apps.get_model("inbound", "StockBox")
    Pallet = apps.get_model("master", "Pallet")
    used = set()
    for box in StockBox.objects.all().order_by("id"):
        code = None
        if box.pallet_id:
            code = Pallet.objects.filter(pk=box.pallet_id).values_list("barcode", flat=True).first()
        if not code or code in used:
            code = f"K{box.id:09d}"
        used.add(code)
        box.barcode = code
        if box.status == "terikat":  # sudah terikat tapi belum disimpan -> menunggu scan simpan
            box.status = "terbuat"
        box.save(update_fields=["barcode", "status"])


class Migration(migrations.Migration):

    dependencies = [
        ("inbound", "0002_remove_stockpallet_rack"),
        ("master", "0002_delete_rack"),
        # FK ke StockPallet dibuat di migrasi awal berikut; ganti nama model baru boleh setelah itu
        ("inventory", "0001_initial"),
        ("outbound", "0001_initial"),
    ]

    operations = [
        migrations.RenameModel("StockPallet", "StockBox"),
        migrations.RenameField("receipt", "qty_per_pallet", "qty_per_box"),
        migrations.RenameField("receipt", "pallets_needed", "boxes_needed"),
        migrations.AddField(model_name="stockbox", name="barcode", field=models.CharField(max_length=50, null=True)),
        migrations.RunPython(fill_barcodes, migrations.RunPython.noop),
        migrations.AlterField(model_name="stockbox", name="barcode", field=models.CharField(max_length=50, unique=True)),
        migrations.RemoveField(model_name="stockbox", name="pallet"),
        migrations.AlterField(
            model_name="stockbox", name="receipt",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="stock_boxes", to="inbound.receipt"),
        ),
        migrations.AlterField(
            model_name="stockbox", name="material",
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="stock_boxes", to="master.material"),
        ),
        migrations.RenameIndex(model_name="stockbox", new_name="inbound_sto_materia_519b24_idx", old_name="inbound_sto_materia_592ecf_idx"),
    ]
