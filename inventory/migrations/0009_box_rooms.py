from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0008_oidcgrant")]

    operations = [
        migrations.AddField(
            model_name="container",
            name="current_room",
            field=models.CharField(blank=True, max_length=160),
        ),
    ]
