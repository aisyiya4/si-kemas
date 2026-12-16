import sys
from django.db import migrations


def update_materials_to_real_codes(apps, schema_editor):
    # Lewati jika sedang menjalankan automated test runner agar test fixtures tidak terganggu
    if "test" in sys.argv:
        return

    Material = apps.get_model("master", "Material")
    Category = apps.get_model("master", "Category")

    cat = Category.objects.filter(name="Bahan Kemas").first()

    updates = [
        (
            ["KRT-001"],
            ["Karton", "KARTON"],
            "00K.KTKIN.X0000002XX",
            "KARTON KI 595 x 395 x 520 MM",
            "Pcs",
            True,
            True,
        ),
        (
            ["PLS-001"],
            ["Plastik", "PLASTIK"],
            "00K.PLKIN.X0000004XX",
            "PLASTIK KI 0,015 X 100/60 X 138 CM",
            "Pcs",
            True,
            True,
        ),
        (
            ["KBT-001"],
            ["Kabelties", "KABELTIES", "Kabel Ties", "Cable Ties"],
            "00K.UMCTI.X0000002XX",
            "CABLE TIE 300 MM X 4.8 MM x 100 PCS/PACK",
            "Pcs",
            False,
            False,
        ),
        (
            ["ISL-001"],
            ["Isolasi", "ISOLASI", "Solasi", "Lakban"],
            "00K.UMTPU.X0000014XX",
            'ISOLASI BENING 3" X 100M',
            "Roll",
            False,
            False,
        ),
    ]

    for old_codes, old_names, new_code, new_name, uom, tb, up in updates:
        existing = Material.objects.filter(code=new_code).first()
        if existing:
            existing.name = new_name
            existing.uom = uom
            existing.track_batch = tb
            existing.use_pallet = up
            existing.save()
            continue

        old_item = Material.objects.filter(code__in=old_codes).first()
        if not old_item:
            old_item = Material.objects.filter(name__in=old_names).first()

        if old_item:
            old_item.code = new_code
            old_item.name = new_name
            old_item.uom = uom
            old_item.track_batch = tb
            old_item.use_pallet = up
            old_item.save()
        else:
            Material.objects.create(
                code=new_code,
                name=new_name,
                category=cat,
                uom=uom,
                track_batch=tb,
                use_pallet=up,
            )


class Migration(migrations.Migration):

    dependencies = [
        ("master", "0012_remove_old_demo_data"),
    ]

    operations = [
        migrations.RunPython(update_materials_to_real_codes, reverse_code=migrations.RunPython.noop),
    ]
