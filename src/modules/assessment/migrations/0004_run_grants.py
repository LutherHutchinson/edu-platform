from django.db import migrations

# запуск меняет только статус и ссылки на исполнение; результаты по критериям только добавляются
GRANT = """
GRANT SELECT, INSERT ON assessment_assessmentrun, assessment_criterionresult TO edu_app;
GRANT UPDATE (status, execution_job, failure_kind, updated_at) ON assessment_assessmentrun TO edu_app;
GRANT USAGE ON SEQUENCE assessment_assessmentrun_id_seq, assessment_criterionresult_id_seq TO edu_app;
"""
REVOKE = """
REVOKE ALL ON assessment_assessmentrun, assessment_criterionresult FROM edu_app;
REVOKE ALL ON SEQUENCE assessment_assessmentrun_id_seq, assessment_criterionresult_id_seq FROM edu_app;
"""
PROTECT = """
CREATE TRIGGER assessment_criterionresult_no_change BEFORE UPDATE OR DELETE ON assessment_criterionresult
    FOR EACH ROW EXECUTE FUNCTION assessment_reject_change();
CREATE TRIGGER assessment_criterionresult_no_truncate BEFORE TRUNCATE ON assessment_criterionresult
    FOR EACH STATEMENT EXECUTE FUNCTION assessment_reject_change();
"""
UNPROTECT = """
DROP TRIGGER assessment_criterionresult_no_truncate ON assessment_criterionresult;
DROP TRIGGER assessment_criterionresult_no_change ON assessment_criterionresult;
"""


class Migration(migrations.Migration):
    dependencies = [("assessment", "0003_runs_and_results")]
    operations = [migrations.RunSQL(GRANT, REVOKE), migrations.RunSQL(PROTECT, UNPROTECT)]
