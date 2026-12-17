from django.db import migrations

# релиз только дописывается; меняется лишь признак активного
GRANT = """
GRANT SELECT, INSERT ON content_management_contentrelease TO edu_app;
GRANT UPDATE (active) ON content_management_contentrelease TO edu_app;
"""
REVOKE = "REVOKE ALL ON content_management_contentrelease FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("content_management", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
