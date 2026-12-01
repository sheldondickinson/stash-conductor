"""Replacement for fresh upgrades where a legacy B code exceeds SQLite's integer range."""

from django.db import migrations

from inventory.box_code_numbers import next_box_number


def seed(apps, schema_editor):
    db = schema_editor.connection.alias
    Container = apps.get_model("inventory", "Container")
    Code = apps.get_model("inventory", "BoxCode")
    Sequence = apps.get_model("inventory", "BoxSequence")
    codes = Container.objects.using(db).values_list("code", flat=True)
    Code.objects.using(db).bulk_create(
        [Code(code=code) for code in codes], ignore_conflicts=True
    )
    reserved = Code.objects.using(db).values_list("code", flat=True)
    Sequence.objects.using(db).get_or_create(
        pk=1, defaults={"next_number": next_box_number(reserved)}
    )


class Migration(migrations.Migration):
    replaces = [("inventory", "0005_seed_box_allocator")]
    dependencies = [("inventory", "0004_boxcode_boxsequence_boxbatch_boxbatchmember")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
