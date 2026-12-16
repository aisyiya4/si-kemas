from django.db import migrations, models


def assign_default_shift(apps, schema_editor):
    """Akun gudang/produksi yang sudah ada diberi Shift 1 agar tidak terkunci; Kepala Bagian bisa mengubahnya di menu Pengguna."""
    User = apps.get_model("accounts", "User")
    User.objects.filter(role__in=["gudang", "produksi"]).update(shift="1")


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.AddField(model_name="user", name="shift", field=models.CharField(default="semua", max_length=6, verbose_name="Shift")),
        migrations.AddField(model_name="user", name="failed_attempts", field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name="user", name="locked_until", field=models.DateTimeField(blank=True, null=True)),
        migrations.RunPython(assign_default_shift, migrations.RunPython.noop),
    ]
