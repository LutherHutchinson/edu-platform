from django.db import migrations

# сдачи и закрытия только дописываются
GRANT = "GRANT SELECT, INSERT ON projects_stagesubmission, projects_stageclosure TO edu_app;"
REVOKE = "REVOKE ALL ON projects_stagesubmission, projects_stageclosure FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("projects", "0006_stage_records")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
