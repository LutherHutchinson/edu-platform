from django.db import migrations

# версии только дописываются; у загрузки меняется лишь ссылка на версию, брошенные удаляются
GRANT = """
GRANT SELECT, INSERT ON storage_fileversion TO edu_app;
GRANT SELECT, INSERT, DELETE ON storage_uploadsession TO edu_app;
GRANT UPDATE (version_id) ON storage_uploadsession TO edu_app;
"""
REVOKE = "REVOKE ALL ON storage_fileversion, storage_uploadsession FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("storage", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
