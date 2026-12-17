from django.db import migrations, models

KEY = ["owner", "offering_uuid", "kind", "scope_uuid"]


def refuse_lossy_rollback(apps, schema_editor):
    """Откат вернёт ключ без движка: две песочницы разных СУБД у одного студента ему уже не подойдут."""
    Workspace = apps.get_model("environments", "Workspace")
    pairs = Workspace.objects.filter(kind="sandbox").values("owner_id", "offering_uuid")
    if pairs.count() != pairs.distinct().count():
        raise RuntimeError("есть песочницы разных СУБД у одного студента: сначала удалите лишние вручную")


class Migration(migrations.Migration):
    dependencies = [("environments", "0016_environment_archived_from")]
    operations = [
        migrations.AddField("workspace", "engine", models.CharField(max_length=32, null=True)),
        # до этого среза песочницы были только на PostgreSQL
        migrations.RunSQL(
            "UPDATE environments_workspace SET engine = 'postgresql' WHERE kind = 'sandbox'",
            migrations.RunSQL.noop,
        ),
        migrations.RemoveConstraint("workspace", "workspace_key_unique"),
        migrations.AddConstraint(
            "workspace",
            models.UniqueConstraint(fields=[*KEY, "engine"], nulls_distinct=False, name="workspace_key_unique"),
        ),
        migrations.AddConstraint(
            "workspace",
            models.CheckConstraint(
                condition=models.Q(kind="sandbox", engine__isnull=False)
                | (~models.Q(kind="sandbox") & models.Q(engine__isnull=True)),
                name="workspace_engine_by_kind",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_lossy_rollback),
    ]
