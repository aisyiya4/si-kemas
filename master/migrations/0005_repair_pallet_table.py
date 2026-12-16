"""Perbaiki tabel master_pallet yang kolomnya tidak sesuai model (mis. sisa tabel lama / migrasi yang pernah gagal setengah jalan).

- Tabel sudah benar          -> tidak melakukan apa-apa.
- Tabel tidak ada            -> dibuat.
- Tabel salah dan KOSONG     -> dibuang lalu dibuat ulang sesuai model (kolom pallet_id di inbound_stockbox tetap utuh).
- Tabel salah dan ada isinya -> berhenti dengan pesan jelas, tidak ada data yang diubah.
"""
from django.db import migrations


def repair(apps, schema_editor):
    conn = schema_editor.connection
    Pallet = apps.get_model("master", "Pallet")
    table = Pallet._meta.db_table
    wanted = {f.column for f in Pallet._meta.local_concrete_fields}

    with conn.cursor() as cur:
        if table not in conn.introspection.table_names(cur):
            schema_editor.create_model(Pallet)
            return
        have = {c.name for c in conn.introspection.get_table_description(cur, table)}
        if wanted <= have:
            return
        cur.execute(f"SELECT COUNT(*) FROM {conn.ops.quote_name(table)}")
        rows = cur.fetchone()[0]

    if rows:
        raise RuntimeError(
            f"Tabel {table} punya kolom {sorted(have)} (seharusnya memuat {sorted(wanted)}) dan sudah berisi {rows} baris, "
            "sehingga tidak diperbaiki otomatis. Cadangkan isinya, kosongkan/hapus tabel itu, lalu jalankan migrate lagi."
        )

    mysql = conn.vendor == "mysql"
    if mysql:
        conn.disable_constraint_checking()  # inbound_stockbox.pallet_id masih merujuk tabel ini
    try:
        schema_editor.delete_model(Pallet)
        schema_editor.create_model(Pallet)
    finally:
        if mysql:
            conn.enable_constraint_checking()


class Migration(migrations.Migration):

    # DDL (drop/create tabel) tidak boleh di dalam transaksi pada MySQL; tanpa ini Django membungkus RunPython dengan atomic().
    atomic = False

    dependencies = [
        ("master", "0004_pallet"),
    ]

    operations = [
        migrations.RunPython(repair, migrations.RunPython.noop, atomic=False),
    ]
