import django.db.models.deletion
from django.db import migrations, models


def link_material_suppliers(apps, schema_editor):
    # Catatan: akun @superadmin dibuat di accounts/0004 (setelah kolom kebijakan password tersedia).
    Material = apps.get_model("master", "Material")
    Supplier = apps.get_model("master", "Supplier")
    Category = apps.get_model("master", "Category")
    if Material.objects.exists():
        cat = Category.objects.filter(name="Bahan Kemas").first() or Category.objects.first()
        surya, _ = Supplier.objects.get_or_create(name="PT. Surya Bhakti")
        Material.objects.get_or_create(
            code="KBT-001",
            defaults={
                "name": "Kabelties",
                "supplier": surya,
                "uom": "Pcs",
                "category": cat,
                "min_stock": 500,
                "track_batch": False,
                "use_pallet": False,
            },
        )
    hints = (
        (("krt", "karton"), ("kedawung",)),
        (("pls", "plastik"), ("multiaca", "plastindo")),
        (("isl", "sol", "isolasi", "solasi"), ("nachindo",)),
        (("kbt", "kabel"), ("surya", "bhakti")),
    )
    suppliers = list(Supplier.objects.all())
    for m in Material.objects.filter(supplier__isnull=True):
        code = (m.code or "").strip().lower()
        name = (m.name or "").strip().lower()
        for mat_keys, sup_keys in hints:
            if any(code.startswith(k) or k in name for k in mat_keys):
                for sp in suppliers:
                    sname = (sp.name or "").lower()
                    if any(sk in sname for sk in sup_keys):
                        m.supplier_id = sp.id
                        m.save(update_fields=["supplier"])
                        break
                break


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_alter_user_role"),
        ("master", "0006_material_batch_pallet_flags"),
    ]

    operations = [
        migrations.AddField(
            model_name="material",
            name="supplier",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="materials",
                to="master.supplier",
                verbose_name="Supplier",
            ),
        ),
        migrations.RunPython(link_material_suppliers, migrations.RunPython.noop),
    ]

