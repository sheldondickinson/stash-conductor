from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0007_print_queue"), ("sessions", "0001_initial")]
    operations = [
        migrations.CreateModel(
            name="OIDCGrant",
            fields=[
                (
                    "session",
                    models.OneToOneField(
                        on_delete=models.CASCADE,
                        primary_key=True,
                        serialize=False,
                        to="sessions.session",
                    ),
                ),
                ("token", models.BinaryField()),
                ("check_at", models.DateTimeField()),
                ("lease_until", models.DateTimeField(null=True)),
            ],
        )
    ]
