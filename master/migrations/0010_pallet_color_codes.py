from django.db import migrations


def replace_plt_pallets_with_color_codes(apps, schema_editor):
    Pallet = apps.get_model("master", "Pallet")

    # Mapping palet PLT lama ke kode warna baru
    new_codes = [f"{p}-{n:04d}" for p in ["PK", "PB", "PM", "PA", "PH"] for n in range(1, 6)]
    idx = 0
    for p in Pallet.objects.filter(barcode__startswith="PLT-").order_by("id"):
        target_code = new_codes[idx % len(new_codes)]
        counter = 1
        while Pallet.objects.filter(barcode=target_code).exclude(pk=p.pk).exists():
            pref = target_code.split("-")[0]
            counter += 1
            target_code = f"{pref}-{counter:04d}"
        p.barcode = target_code
        p.save(update_fields=["barcode"])
        idx += 1


class Migration(migrations.Migration):
    dependencies = [
        ("master", "0009_populate_supplier_materials"),
    ]

    operations = [
        migrations.RunPython(replace_plt_pallets_with_color_codes, migrations.RunPython.noop),
    ]
