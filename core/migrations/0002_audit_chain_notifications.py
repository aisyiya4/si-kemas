import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.utils import timezone


def fill_created_at(apps, schema_editor):
    ActivityLog = apps.get_model("core", "ActivityLog")
    ActivityLog.objects.filter(created_at__isnull=True).update(created_at=timezone.now())


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0001_initial"),
    ]

    operations = [
        # --- ActivityLog menjadi rantai hash. Baris lama (seq NULL, hash kosong) tidak ikut rantai.
        migrations.RunPython(fill_created_at, migrations.RunPython.noop),
        migrations.RemoveIndex(model_name="activitylog", name="core_activi_created_5c6490_idx"),
        migrations.RemoveField(model_name="activitylog", name="updated_at"),
        migrations.AlterField(model_name="activitylog", name="created_at", field=models.DateTimeField(db_index=True)),
        migrations.AddField(model_name="activitylog", name="seq", field=models.BigIntegerField(blank=True, null=True, unique=True)),
        migrations.AddField(model_name="activitylog", name="actor", field=models.CharField(blank=True, default="", max_length=150)),
        migrations.AddField(model_name="activitylog", name="ip", field=models.GenericIPAddressField(blank=True, null=True)),
        migrations.AddField(model_name="activitylog", name="prev_hash", field=models.CharField(blank=True, default="", max_length=64)),
        migrations.AddField(model_name="activitylog", name="hash", field=models.CharField(blank=True, default="", max_length=64)),
        # --- Inbox
        migrations.CreateModel(
            name="Notification",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(default="sistem", max_length=15)),
                ("level", models.CharField(default="info", max_length=6)),
                ("title", models.CharField(max_length=120)),
                ("body", models.CharField(blank=True, default="", max_length=300)),
                ("url", models.CharField(blank=True, default="", max_length=200)),
                ("created_at", models.DateTimeField(db_index=True)),
                ("read_at", models.DateTimeField(blank=True, null=True)),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at", "-id"], "indexes": [models.Index(fields=["user", "read_at"], name="core_notif_user_read_idx")]},
        ),
    ]
