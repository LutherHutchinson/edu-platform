from django.db import migrations

# DELETE не выдаётся нигде; обновляются только колонки состояния, текст запроса и ключ неизменяемы
GRANT = """
GRANT SELECT, INSERT ON execution_executionresult TO edu_app;
GRANT SELECT, INSERT ON execution_executionjob TO edu_app;
GRANT UPDATE (status, updated_at) ON execution_executionjob TO edu_app;
GRANT SELECT, INSERT ON execution_executionattempt TO edu_app;
GRANT UPDATE (started_at, finished_at) ON execution_executionattempt TO edu_app;
GRANT SELECT, INSERT ON execution_sqlsession TO edu_app;
GRANT UPDATE (status, expires_at, updated_at) ON execution_sqlsession TO edu_app;
"""
REVOKE = """
REVOKE ALL ON execution_executionresult, execution_executionjob, execution_executionattempt, execution_sqlsession
FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("execution", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
