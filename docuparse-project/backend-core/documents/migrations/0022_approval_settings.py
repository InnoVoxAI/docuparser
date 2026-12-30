from django.db import migrations, models
import uuid


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0021_erp_write_settings"),
    ]

    operations = [
        migrations.CreateModel(
            name="ApprovalSettings",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("auto_approve_documents", models.BooleanField(default=False)),
                ("auto_approve_payments", models.BooleanField(default=False)),
            ],
            options={
                "abstract": False,
            },
        ),
    ]
