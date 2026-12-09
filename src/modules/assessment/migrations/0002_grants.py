from django.db import migrations

# права закрывают изменение для edu_app, триггер держит версии критериев и ревизии неизменяемыми
GRANT = """
GRANT SELECT, INSERT ON assessment_criteriaversion, assessment_testset, assessment_graderevision TO edu_app;
GRANT SELECT, INSERT ON assessment_grade TO edu_app;
GRANT UPDATE (current_revision) ON assessment_grade TO edu_app;
GRANT USAGE ON SEQUENCE assessment_criteriaversion_id_seq, assessment_testset_id_seq,
    assessment_graderevision_id_seq, assessment_grade_id_seq TO edu_app;
"""
REVOKE = """
REVOKE ALL ON assessment_criteriaversion, assessment_testset, assessment_graderevision, assessment_grade FROM edu_app;
REVOKE ALL ON SEQUENCE assessment_criteriaversion_id_seq, assessment_testset_id_seq,
    assessment_graderevision_id_seq, assessment_grade_id_seq FROM edu_app;
"""
TABLES = ("criteriaversion", "testset", "graderevision")
PROTECT = """
CREATE FUNCTION assessment_reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'assessment record is immutable' USING ERRCODE = 'insufficient_privilege';
END
$$;
""" + "".join(
    f"""
CREATE TRIGGER assessment_{t}_no_change BEFORE UPDATE OR DELETE ON assessment_{t}
    FOR EACH ROW EXECUTE FUNCTION assessment_reject_change();
CREATE TRIGGER assessment_{t}_no_truncate BEFORE TRUNCATE ON assessment_{t}
    FOR EACH STATEMENT EXECUTE FUNCTION assessment_reject_change();
"""
    for t in TABLES
)
UNPROTECT = (
    "".join(
        f"DROP TRIGGER assessment_{t}_no_truncate ON assessment_{t};\n"
        f"DROP TRIGGER assessment_{t}_no_change ON assessment_{t};\n"
        for t in TABLES
    )
    + "DROP FUNCTION assessment_reject_change();\n"
)


class Migration(migrations.Migration):
    dependencies = [("assessment", "0001_criteria_and_grades")]
    operations = [migrations.RunSQL(GRANT, REVOKE), migrations.RunSQL(PROTECT, UNPROTECT)]
