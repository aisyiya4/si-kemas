import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("inbound", "0003_stock_box"),
        ("master", "0003_delete_pallet"),
        ("outbound", "0001_initial"),
    ]

    operations = [
        migrations.RenameField("allocation", "stock_pallet", "stock_box"),
        migrations.AlterField(
            model_name="allocation", name="stock_box",
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="allocations", to="inbound.stockbox"),
        ),
        migrations.CreateModel(
            name="Handover",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True, null=True)),
                ("number", models.CharField(max_length=30, unique=True)),
                ("status", models.CharField(db_index=True, default="disiapkan", max_length=16)),
                ("expected_boxes", models.PositiveIntegerField(default=0)),
                ("expected_qty", models.PositiveIntegerField(default=0)),
                ("sender_name", models.CharField(blank=True, default="", max_length=255)),
                ("sender_shift", models.CharField(blank=True, default="", max_length=6)),
                ("sender_signature", models.TextField(blank=True, default="")),
                ("sender_signed_at", models.DateTimeField(blank=True, null=True)),
                ("sender_ip", models.GenericIPAddressField(blank=True, null=True)),
                ("sender_seal", models.CharField(blank=True, default="", max_length=64)),
                ("counted_boxes", models.PositiveIntegerField(default=0)),
                ("counted_qty", models.PositiveIntegerField(default=0)),
                ("receiver_name", models.CharField(blank=True, default="", max_length=255)),
                ("receiver_shift", models.CharField(blank=True, default="", max_length=6)),
                ("receiver_signature", models.TextField(blank=True, default="")),
                ("receiver_signed_at", models.DateTimeField(blank=True, null=True)),
                ("receiver_ip", models.GenericIPAddressField(blank=True, null=True)),
                ("receiver_note", models.CharField(blank=True, default="", max_length=500)),
                ("final_seal", models.CharField(blank=True, default="", max_length=64)),
                ("receiver", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("request", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="handover", to="outbound.productionrequest")),
                ("sender", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
        migrations.CreateModel(
            name="HandoverLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True, null=True)),
                ("barcode", models.CharField(max_length=50)),
                ("qty", models.PositiveIntegerField()),
                ("status", models.CharField(default="siap", max_length=10)),
                ("scanned_out_at", models.DateTimeField()),
                ("received_at", models.DateTimeField(blank=True, null=True)),
                ("resolution_note", models.CharField(blank=True, default="", max_length=300)),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("allocation", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="handover_line", to="outbound.allocation")),
                ("box", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="handover_lines", to="inbound.stockbox")),
                ("handover", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="lines", to="outbound.handover")),
                ("material", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="master.material")),
                ("received_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("resolved_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("scanned_out_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.CreateModel(
            name="HandoverExtraScan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True, null=True)),
                ("barcode", models.CharField(max_length=50)),
                ("scanned_at", models.DateTimeField()),
                ("handover", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="extra_scans", to="outbound.handover")),
                ("scanned_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.AddConstraint(
            model_name="handoverline",
            constraint=models.UniqueConstraint(fields=("handover", "barcode"), name="uniq_handover_barcode"),
        ),
        migrations.AddConstraint(
            model_name="handoverextrascan",
            constraint=models.UniqueConstraint(fields=("handover", "barcode"), name="uniq_handover_extra"),
        ),
    ]
