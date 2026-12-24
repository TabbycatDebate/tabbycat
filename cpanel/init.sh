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

name="${USER}_tab"
password="$(openssl rand -hex 24)"
call() {
    out="$(uapi --output=json Postgresql "$@")"
    grep -q '"status":1' <<< "$out" || { echo "cPanel refused $1:"; grep -o '"errors":[^]]*' <<< "$out"; exit 1; }
}
call create_database "name=$name"
call create_user "name=$name" "password=$password"
call grant_all_privileges "user=$name" "database=$name"

cat > "$env_file" <<ENV
ON_CPANEL=1
ALLOWED_HOSTS=$domain
TIME_ZONE=$timezone
DATABASE_URL=postgres://$name:$password@localhost:5432/$name
REDIS_URL=unix://$BASE/run/cache.sock
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
ENV
echo "Created database $name and $env_file"
