from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("qc", "0002_qcsample"),
    ]

    operations = [
        migrations.RenameField("qcinspection", "chk_pallet_logo", "chk_box_logo"),
    ]
