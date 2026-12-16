import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inbound", "0003_stock_box"),
        ("master", "0004_pallet"),
    ]

    operations = [
        migrations.AddField(
            model_name="stockbox",
            name="pallet",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="boxes", to="master.pallet",
            ),
        ),
    ]
