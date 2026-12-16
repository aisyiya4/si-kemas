"""Palet permanen (barcode tetap, dipakai ulang). Berbeda dari Pallet lama yang dihapus di 0003."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("master", "0003_delete_pallet"),
    ]

    operations = [
        migrations.CreateModel(
            name="Pallet",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True, null=True)),
                ("barcode", models.CharField(max_length=50, unique=True)),
                ("is_active", models.BooleanField(default=True)),
                ("notes", models.CharField(blank=True, default="", max_length=255)),
            ],
            options={"ordering": ["barcode"]},
        ),
    ]
