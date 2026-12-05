#!/bin/bash
# Выполняется при создании тома; для существующего тома запускается вручную, повторный запуск безопасен
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv password POSTGRES_APP_PASSWORD
SELECT 'CREATE ROLE edu_app' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'edu_app') \gexec
ALTER ROLE edu_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'password';
SQL
