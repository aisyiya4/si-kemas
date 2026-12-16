# Generated manually to align InboundSchedule Oracle fields cleanly

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("inbound", "0014_remove_receipt_expiry_date_and_more"),
    ]

    operations = [
        migrations.RenameField(
            model_name="inboundschedule",
            old_name="erp_po_header_id",
            new_name="po_header_id",
        ),
        migrations.RenameField(
            model_name="inboundschedule",
            old_name="erp_line_number",
            new_name="line_number",
        ),
        migrations.RenameField(
            model_name="inboundschedule",
            old_name="erp_po_date",
            new_name="po_date",
        ),
        migrations.RemoveField(
            model_name="inboundschedule",
            name="erp_ordered_qty",
        ),
        migrations.RemoveField(
            model_name="inboundschedule",
            name="erp_received_qty",
        ),
        migrations.RemoveField(
            model_name="inboundschedule",
            name="erp_outstanding_qty",
        ),
    ]
