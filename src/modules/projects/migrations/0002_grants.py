from django.db import migrations

# история, темы и этапы только дописываются; в проекте меняются лишь тема и контекст
GRANT = """
GRANT SELECT, INSERT ON projects_projecttopic, projects_projectstage, projects_projectcontextchange TO edu_app;
GRANT SELECT, INSERT ON projects_project TO edu_app;
GRANT UPDATE (topic_id, topic_confirmed, context, updated_at) ON projects_project TO edu_app;
"""
REVOKE = """
REVOKE ALL ON projects_project, projects_projecttopic, projects_projectstage, projects_projectcontextchange
FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("projects", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
