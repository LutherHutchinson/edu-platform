from django.db import migrations

# без отметки существующие среды очистка не увидела бы никогда; отсчёт начинается с выкладки
BACKFILL = "UPDATE environments_environment SET last_activity_at = now() WHERE last_activity_at IS NULL"


class Migration(migrations.Migration):
    dependencies = [("environments", "0014_template_grants")]
    operations = [migrations.RunSQL(BACKFILL, migrations.RunSQL.noop)]
