#!/bin/bash
# Выполняется при создании тома учебного кластера; повторный запуск вручную безопасен
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv password LEARNING_PROVISIONER_PASSWORD
SELECT 'CREATE ROLE provisioner' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'provisioner') \gexec
ALTER ROLE provisioner LOGIN NOSUPERUSER CREATEDB CREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'password';
-- роли сред ограничивают temp_file_limit, для этого параметра нужен отдельный грант
GRANT SET ON PARAMETER temp_file_limit TO provisioner;
REVOKE ALL ON DATABASE postgres FROM PUBLIC;
REVOKE ALL ON DATABASE template1 FROM PUBLIC;
GRANT CONNECT ON DATABASE postgres TO provisioner;
SQL
