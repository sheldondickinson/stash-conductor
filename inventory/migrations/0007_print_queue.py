from django.db import migrations, models


def chained_default(apps, schema_editor):
    # Revision 1 is the initial setting. Keep explicit operator preferences.
    printer = apps.get_model("inventory", "Printer")
    printer.objects.filter(revision=1, finishing="single-full").update(
        finishing="batch-half"
    )


class Migration(migrations.Migration):
    dependencies = [("inventory", "0006_household_boxes")]
    operations = [
        migrations.AddField(
            model_name="printer", name="last_cleanup", field=models.DateField(null=True)
        ),
        migrations.AddField(
            model_name="printjob",
            name="archived",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AlterField(
            model_name="printer",
            name="finishing",
            field=models.CharField(default="batch-half", max_length=24),
        ),
        migrations.RunPython(chained_default, migrations.RunPython.noop),
    ]
