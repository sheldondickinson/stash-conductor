"""Add the two box labels without rewriting historical names, events or identifiers."""

import re
import secrets

from django.db import migrations, models

from inventory.box_code_numbers import BOX_NUMBER_LIMIT, next_box_number
from inventory.box_name_catalogue import NAMES


def backfill(apps, schema_editor):
    db = schema_editor.connection.alias
    Container = apps.get_model("inventory", "Container")
    Event = apps.get_model("inventory", "Event")
    bases = {base.casefold() for base in NAMES}

    def given_name(value):
        value = value.strip()
        base, _, suffix = value.rpartition(" ")
        if value.casefold() in bases or (
            base.casefold() in bases and re.fullmatch(r"[2-9]|[1-9][0-9]+", suffix)
        ):
            return value
        return ""

    original = {
        entity_id: given_name(after.get("name", ""))
        for entity_id, after in Event.objects.using(db)
        .filter(entity="container", action="create")
        .values_list("entity_id", "after")
    }
    boxes = list(Container.objects.using(db).only("pk", "name").order_by("code"))
    for box in boxes:
        current = given_name(box.name)
        box.random_name = current or original.get(str(box.pk), "")
        # Keep the raw legacy text in name, including any line breaks.
        box.title = "" if current else " ".join(box.name.splitlines()).strip()

    used = {box.random_name.casefold() for box in boxes if box.random_name}
    pool = [base for base in NAMES if base.casefold() not in used]
    secrets.SystemRandom().shuffle(pool)
    for box in boxes:
        if not box.random_name:
            if pool:
                box.random_name = pool.pop()
            else:
                base = secrets.choice(NAMES)
                suffix = 2
                while f"{base} {suffix}".casefold() in used:
                    suffix += 1
                box.random_name = f"{base} {suffix}"
            used.add(box.random_name.casefold())
    Container.objects.using(db).bulk_update(
        boxes, ["random_name", "title"], batch_size=200
    )


def repair_sequence(apps, schema_editor):
    db = schema_editor.connection.alias
    Sequence = apps.get_model("inventory", "BoxSequence")
    oversized = Sequence.objects.using(db).filter(
        pk=1, next_number__gte=BOX_NUMBER_LIMIT
    )
    if oversized.exists():
        Code = apps.get_model("inventory", "BoxCode")
        Container = apps.get_model("inventory", "Container")
        codes = (
            Code.objects.using(db)
            .values_list("code", flat=True)
            .union(Container.objects.using(db).values_list("code", flat=True))
        )
        oversized.update(next_number=next_box_number(codes))


class Migration(migrations.Migration):
    dependencies = [("inventory", "0005_seed_box_allocator")]
    operations = [
        migrations.AddField(
            model_name="container",
            name="random_name",
            field=models.CharField(max_length=160, editable=False, default=""),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="container",
            name="title",
            field=models.CharField(max_length=160, blank=True),
        ),
        migrations.AddField(
            model_name="container",
            name="designation",
            field=models.CharField(
                max_length=8,
                choices=[("moving", "Moving"), ("storage", "Long-term storage")],
                default="moving",
            ),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.RunPython(repair_sequence, migrations.RunPython.noop),
    ]
