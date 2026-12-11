#!/usr/bin/env bash
# db-info — print how to reach the embedded MariaDB, PostgreSQL and Redis.
# Mirrors the defaults of multica-start-databases; prints only.
set -euo pipefail

name="${MULTICA_DB_NAME:-${DB_DATABASE:-laravel}}"
user="${MULTICA_DB_USER:-${DB_USERNAME:-laravel}}"
pass="${MULTICA_DB_PASSWORD:-${DB_PASSWORD:-secret}}"
# Only the built-in default is printed; an operator-supplied password stays out of logs.
[ "$pass" = secret ] || pass='<value of $MULTICA_DB_PASSWORD / $DB_PASSWORD>'
mysql_port="${MULTICA_MYSQL_PORT:-3306}"
pg_port="${MULTICA_POSTGRES_PORT:-5432}"
redis_port="${MULTICA_REDIS_PORT:-6379}"

cat <<INFO
# Embedded databases (per container, recreated on every start).
# Disabled when MULTICA_START_DATABASES=0.
MariaDB     127.0.0.1:${mysql_port}  db=${name} user=${user} password=${pass}
PostgreSQL  127.0.0.1:${pg_port}  db=${name} user=${user} password=${pass}
Redis       127.0.0.1:${redis_port}  no auth

# Laravel .env (MariaDB; for PostgreSQL use DB_CONNECTION=pgsql, DB_PORT=${pg_port})
DB_CONNECTION=mysql
DB_HOST=127.0.0.1
DB_PORT=${mysql_port}
DB_DATABASE=${name}
DB_USERNAME=${user}
DB_PASSWORD=${pass}
REDIS_HOST=127.0.0.1
REDIS_PORT=${redis_port}
INFO
