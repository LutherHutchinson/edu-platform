from django.db import migrations

# точки только дописываются
GRANT = "GRANT SELECT, INSERT ON projects_projectcheckpoint TO edu_app;"
REVOKE = "REVOKE ALL ON projects_projectcheckpoint FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("projects", "0004_checkpoints")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
