from django.db import migrations


def populate_supplier_materials(apps, schema_editor):
    Material = apps.get_model("master", "Material")
    Supplier = apps.get_model("master", "Supplier")
    for m in Material.objects.filter(supplier__isnull=False):
        m.supplier.materials.add(m)


class Migration(migrations.Migration):
    dependencies = [
        ("master", "0008_supplier_materials_alter_material_supplier"),
    ]

    operations = [
        migrations.RunPython(populate_supplier_materials, migrations.RunPython.noop),
    ]

