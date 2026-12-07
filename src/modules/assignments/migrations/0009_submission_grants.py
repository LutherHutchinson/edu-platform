from django.db import migrations

# права закрывают изменение для edu_app, триггер держит отправку неизменной и при ошибочно выданных правах
GRANT = """
GRANT UPDATE (submit_accepted_at, submit_content_hash, submit_operation, submit_key) ON assignments_attempt TO edu_app;
GRANT SELECT, INSERT ON assignments_submission, assignments_submissionartifact TO edu_app;
GRANT USAGE ON SEQUENCE assignments_submission_id_seq, assignments_submissionartifact_id_seq TO edu_app;
"""
REVOKE = """
REVOKE UPDATE (submit_accepted_at, submit_content_hash, submit_operation, submit_key)
    ON assignments_attempt FROM edu_app;
REVOKE ALL ON assignments_submission, assignments_submissionartifact FROM edu_app;
REVOKE ALL ON SEQUENCE assignments_submission_id_seq, assignments_submissionartifact_id_seq FROM edu_app;
"""
PROTECT = """
CREATE FUNCTION assignments_submission_reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'submission is immutable' USING ERRCODE = 'insufficient_privilege';
END
$$;
CREATE TRIGGER assignments_submission_no_change BEFORE UPDATE OR DELETE ON assignments_submission
    FOR EACH ROW EXECUTE FUNCTION assignments_submission_reject_change();
CREATE TRIGGER assignments_artifact_no_change BEFORE UPDATE OR DELETE ON assignments_submissionartifact
    FOR EACH ROW EXECUTE FUNCTION assignments_submission_reject_change();
CREATE TRIGGER assignments_submission_no_truncate BEFORE TRUNCATE ON assignments_submission
    FOR EACH STATEMENT EXECUTE FUNCTION assignments_submission_reject_change();
CREATE TRIGGER assignments_artifact_no_truncate BEFORE TRUNCATE ON assignments_submissionartifact
    FOR EACH STATEMENT EXECUTE FUNCTION assignments_submission_reject_change();
"""
UNPROTECT = """
DROP TRIGGER assignments_artifact_no_truncate ON assignments_submissionartifact;
DROP TRIGGER assignments_submission_no_truncate ON assignments_submission;
DROP TRIGGER assignments_artifact_no_change ON assignments_submissionartifact;
DROP TRIGGER assignments_submission_no_change ON assignments_submission;
DROP FUNCTION assignments_submission_reject_change();
"""


class Migration(migrations.Migration):
    dependencies = [("assignments", "0008_submission")]
    operations = [migrations.RunSQL(GRANT, REVOKE), migrations.RunSQL(PROTECT, UNPROTECT)]
