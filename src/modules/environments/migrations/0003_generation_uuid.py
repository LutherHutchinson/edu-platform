import uuid

from django.db import migrations, models


def fill(apps, schema_editor):
    generation = apps.get_model("environments", "EnvironmentGeneration")
    for row in generation.objects.filter(uuid__isnull=True):
        row.uuid = uuid.uuid4()
        row.save(update_fields=["uuid"])


class Migration(migrations.Migration):
    dependencies = [("environments", "0002_grants")]

    operations = [
        migrations.AddField("environmentgeneration", "uuid", models.UUIDField(null=True, editable=False)),
        migrations.RunPython(fill, migrations.RunPython.noop),
        migrations.AlterField(
            "environmentgeneration", "uuid", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
        ),
        migrations.AddConstraint(
            "environmentgeneration",
            models.CheckConstraint(condition=models.Q(db_role=models.F("db_name")), name="generation_role_is_database"),
        ),
    ]
