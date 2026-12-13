#!/bin/bash
# Кластер проверок живёт внутри этого сценария: копирует учебный кластер и подменяет им свой
set -euo pipefail

: "${LEARNING_REPLICATION_PASSWORD:?}" "${CHECK_RUNNER_PASSWORD:?}"
interval=${CHECK_COPY_MIN_INTERVAL:-300}
export data=/var/lib/postgresql/data
next=/var/lib/postgresql/next
server_opts="$*"

query() {
    psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d postgres "$@"
}

prepare() {
    # новая копия слушает только временный сокет, пока в ней не закрыт вход
    pg_ctl -D "$next" -w -t 600 -o "$server_opts -c listen_addresses= -k /tmp" start || return 1
    local status=0
    # копия приносит роли студентов с их паролями: вход остаётся только служебным
    # пароль runner_control меняется: учебный есть у студенческого runner и здесь работать не должен
    query -h /tmp -v started="$1" <<'SQL' || status=1
\getenv runner_password CHECK_RUNNER_PASSWORD
ALTER ROLE runner_control PASSWORD :'runner_password';
SELECT format('ALTER ROLE %I NOLOGIN', rolname) FROM pg_roles
WHERE rolcanlogin AND rolname NOT IN ('postgres', 'provisioner', 'runner_control') \gexec
COMMENT ON DATABASE postgres IS :'started';
SQL
    pg_ctl -D "$next" -w -t 600 stop || return 1
    return $status
}

# проверка держит эту блокировку общей, ключ тот же в modules/environments/check_cluster.py
# исключительная ждёт идущие проверки, а новые встают за ней; остановка идёт, пока сессия её держит
stop_when_idle() {
    query -v wait=600s <<'SQL' || return 1
SET lock_timeout = :'wait';
SELECT pg_advisory_lock(725001);
\! pg_ctl -D "$data" -w -m fast stop
SQL
    ! pg_ctl -D "$data" status >/dev/null 2>&1
}

copy() {
    local began
    pg_ctl -D "$next" -m immediate stop >/dev/null 2>&1 || true
    rm -rf "$next"
    # время берётся до копии: всё зафиксированное раньше в неё попадёт
    began=$(date -u +%Y-%m-%dT%H:%M:%S.%6N+00:00)
    PGPASSWORD=$LEARNING_REPLICATION_PASSWORD PGCONNECT_TIMEOUT=10 pg_basebackup \
        -h learning-db -U replicator -w -D "$next" -X stream -c fast || return 1
    prepare "$began" || return 1
    if pg_ctl -D "$data" status >/dev/null 2>&1; then
        stop_when_idle || return 1
    fi
    # copy зовут через || и until, set -e внутри не действует: mv в неудалённый каталог положил бы копию внутрь
    rm -rf "$data" || return 1
    mv "$next" "$data" || return 1
    pg_ctl -D "$data" -w -t 600 -o "$server_opts" start
}

requested() {
    [ "$(query -c "SELECT 1 FROM pg_database WHERE datname = 'copy_request'")" = 1 ]
}

shutdown() {
    pg_ctl -D "$next" -m immediate stop 2>/dev/null || true
    pg_ctl -D "$data" -m fast stop 2>/dev/null || true
    exit 0
}
trap shutdown INT TERM

# копия прошлого запуска не используется: её возраст и состояние после обрыва неизвестны
rm -rf "$data" "$next"
last=$SECONDS
until copy; do
    echo "initial copy failed, retrying" >&2
    sleep 5
    last=$SECONDS
done

while true; do
    sleep 1
    pg_ctl -D "$data" status >/dev/null || exit 1
    (( SECONDS - last >= interval )) || continue
    requested || continue
    last=$SECONDS
    copy || echo "copy failed, keeping the previous one" >&2
done
