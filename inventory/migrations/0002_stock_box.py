import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inbound", "0003_stock_box"),
        ("inventory", "0001_initial"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="cyclecount", name="uniq_cycle_date_pallet"),
        migrations.RenameField("stockmovement", "stock_pallet", "stock_box"),
        migrations.RenameField("cyclecount", "stock_pallet", "stock_box"),
        migrations.RenameField("stockopnameitem", "stock_pallet", "stock_box"),
        migrations.AddConstraint(
            model_name="cyclecount",
            constraint=models.UniqueConstraint(fields=("count_date", "stock_box"), name="uniq_cycle_date_box"),
        ),
        migrations.AlterField(model_name="cyclecount", name="stock_box", field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="inbound.stockbox")),
        migrations.AlterField(model_name="stockmovement", name="stock_box", field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="inbound.stockbox")),
        migrations.AlterField(model_name="stockopnameitem", name="stock_box", field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="inbound.stockbox")),
    ]
