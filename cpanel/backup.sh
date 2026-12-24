#!/usr/bin/env bash
# Save the database to ~/tabbycat/backups, keeping the newest 30 files.
# Restore:  pg_restore --clean --if-exists --no-owner -d "$DATABASE_URL" FILE
set -euo pipefail
umask 077
BASE="${TABBYCAT_HOME:-$HOME/tabbycat}"
url="$(sed -n 's/^DATABASE_URL=//p' "$BASE/tabbycat.env")"
name="tabbycat-$(date +%Y%m%d-%H%M%S).dump"
# Keep the password out of the process list, which other accounts might see
rest="${url#*://}"; auth="${rest%@*}"; place="${rest##*@}"
export PGUSER="${auth%%:*}" PGDATABASE="${place#*/}" PGHOST="${place%%[:/]*}"
[[ "$auth" == *:* ]] && export PGPASSWORD="${auth#*:}"
port="${place%%/*}"; [[ "$port" == *:* ]] && export PGPORT="${port##*:}"
pg_dump -Fc -f "$BASE/backups/$name.part"
mv "$BASE/backups/$name.part" "$BASE/backups/$name"
ls -1t "$BASE"/backups/tabbycat-*.dump | tail -n +31 | while IFS= read -r old; do rm -f -- "$old"; done
