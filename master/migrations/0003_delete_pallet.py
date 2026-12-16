from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("inbound", "0003_stock_box"),
        ("master", "0002_delete_rack"),
    ]

    operations = [
        migrations.DeleteModel(name="Pallet"),
    ]
