from django.db import migrations, models


def ensure_superadmin(apps, schema_editor):
    """Pastikan akun @superadmin ada (database lama yang dibuat sebelum akun ini ditambahkan)."""
    from django.contrib.auth.hashers import make_password

    User = apps.get_model("accounts", "User")
    User.objects.filter(username="@superadmin", shift="any").update(shift="semua")
    if User.objects.exists() and not User.objects.filter(username="@superadmin").exists():
        User.objects.create(
            username="@superadmin",
            name="Superadmin",
            role="kepala",
            shift="semua",
            is_active=True,
            is_staff=True,
            is_superuser=True,
            must_change_password=False,
            password=make_password("password"),
        )


class Migration(migrations.Migration):
    dependencies = [("accounts", "0003_alter_user_role")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="must_change_password",
            field=models.BooleanField(default=False, verbose_name="Wajib ganti password"),
        ),
        migrations.AddField(
            model_name="user",
            name="last_logout",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Logout terakhir"),
        ),
        migrations.RunPython(ensure_superadmin, migrations.RunPython.noop),
    ]

