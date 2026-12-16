from django.db import migrations, models


def set_non_batch_items(apps, schema_editor):
    """Solasi/Isolasi & Kabelties: tanpa nomor batch & tanpa palet (sesuai kebutuhan operasional)."""
    Material = apps.get_model("master", "Material")
    for code_prefix in ("ISL", "SOL", "KBT"):
        Material.objects.filter(code__istartswith=code_prefix).update(track_batch=False, use_pallet=False)
    # Cadangan: cocokkan berdasarkan nama bila kode berbeda
    for kw in ("solasi", "isolasi", "kabelties", "kabel ties", "cable ties"):
        Material.objects.filter(name__icontains=kw).update(track_batch=False, use_pallet=False)


class Migration(migrations.Migration):
    dependencies = [("master", "0005_repair_pallet_table")]

    operations = [
        migrations.AddField(
            model_name="material",
            name="track_batch",
            field=models.BooleanField(default=True, verbose_name="Pakai nomor batch"),
        ),
        migrations.AddField(
            model_name="material",
            name="use_pallet",
            field=models.BooleanField(default=True, verbose_name="Disimpan di atas palet"),
        ),
        migrations.RunPython(set_non_batch_items, migrations.RunPython.noop),
    ]
