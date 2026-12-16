from django.db import migrations


def remove_old_demo_data(apps, schema_editor):
    Material = apps.get_model("master", "Material")
    Supplier = apps.get_model("master", "Supplier")

    old_codes = ["KRT-001", "PLS-001", "ISL-001", "KBT-001"]
    old_mat_names = ["Karton", "Plastik", "Isolasi", "Kabelties"]
    old_suppliers = [
        "PT. Kedawung Setia",
        "PT. Multiaca Cahaya Plastindo",
        "PT. Nachindo",
        "PT. Surya Bhakti",
    ]

    # Only delete if there are other materials / suppliers present in the database
    other_materials = Material.objects.exclude(code__in=old_codes).exclude(name__in=old_mat_names)
    if other_materials.exists():
        demo_mats = list(Material.objects.filter(code__in=old_codes)) + list(Material.objects.filter(name__in=old_mat_names))
        for mat in demo_mats:
            try:
                mat.delete()
            except Exception:
                pass

    other_suppliers = Supplier.objects.exclude(name__in=old_suppliers)
    if other_suppliers.exists():
        for sup in Supplier.objects.filter(name__in=old_suppliers):
            try:
                sup.delete()
            except Exception:
                pass


class Migration(migrations.Migration):

    dependencies = [
        ("master", "0011_material_max_stock"),
    ]

    operations = [
        migrations.RunPython(remove_old_demo_data, reverse_code=migrations.RunPython.noop),
    ]

