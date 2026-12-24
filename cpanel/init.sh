#!/usr/bin/env bash
# One-time setup: create the PostgreSQL database and ~/tabbycat/tabbycat.env.
# Secrets are generated here and are never printed.
#   init.sh tab.example.com Europe/Belgrade
set -euo pipefail
umask 077
domain="$1"; timezone="$2"
BASE="${TABBYCAT_HOME:-$HOME/tabbycat}"
env_file="$BASE/tabbycat.env"
test ! -e "$env_file" || { echo "$env_file already exists; nothing changed"; exit 1; }

database="${USER}_tab"
role="${USER}_tabuser" # cPanel requires a name different from the database's
password="$(openssl rand -hex 24)"
call() {
    out="$(uapi --output=json Postgresql "$@")"
    grep -q '"status":1' <<< "$out" || { echo "cPanel refused $1:"; grep -o '"errors":[^]]*' <<< "$out"; exit 1; }
}
# The database may be left over from a run that stopped halfway
uapi --output=json Postgresql list_databases | grep -q "\"$database\"" || call create_database "name=$database"
call create_user "name=$role" "password=$password"
call grant_all_privileges "user=$role" "database=$database"

cat > "$env_file" <<ENV
ON_CPANEL=1
ALLOWED_HOSTS=$domain
TIME_ZONE=$timezone
DATABASE_URL=postgres://$role:$password@localhost:5432/$database
REDIS_URL=unix://$BASE/run/cache.sock
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
ENV
echo "Created database $database and $env_file"
