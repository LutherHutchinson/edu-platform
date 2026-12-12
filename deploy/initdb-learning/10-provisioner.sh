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

-- учётная запись runner: только отмена и завершение чужих backend, прав на данные нет
\getenv runner_password LEARNING_RUNNER_PASSWORD
SELECT 'CREATE ROLE runner_control' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'runner_control') \gexec
ALTER ROLE runner_control LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'runner_password';
GRANT pg_signal_backend TO runner_control;
GRANT CONNECT ON DATABASE postgres TO runner_control;

-- копирование в кластер проверок: только репликация, в базы вход закрыт в pg_hba
\getenv replication_password LEARNING_REPLICATION_PASSWORD
SELECT 'CREATE ROLE replicator' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'replicator') \gexec
ALTER ROLE replicator LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'replication_password';
SQL
