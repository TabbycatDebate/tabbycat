#!/usr/bin/env bash
# Install or update Tabbycat on the server. Safe to run again.
#   ~/tabbycat/src/cpanel/deploy.sh          install what is checked out
#   ~/tabbycat/src/cpanel/deploy.sh --pull   fetch the newest commit of this branch first
set -euo pipefail
umask 077

BASE="${TABBYCAT_HOME:-$HOME/tabbycat}"
SRC="$BASE/src"
PYTHON=/opt/alt/python311/bin/python3
NODE_BIN=/opt/alt/alt-nodejs24/root/usr/bin
VALKEY_VERSION=8.1.13
VALKEY_COMMIT=24276984103ce0a72b004a71d921a53553adbc9d

if [ "${1:-}" = "--pull" ]; then
    git -C "$SRC" pull --ff-only
    exec "$SRC/cpanel/deploy.sh"
fi

mkdir -p "$BASE"/{run,logs,backups,valkey}
test -f "$BASE/tabbycat.env" || { echo "Missing $BASE/tabbycat.env; see cpanel/README.md"; exit 1; }

echo "-----> Python packages"
test -x "$BASE/venv/bin/python" || "$PYTHON" -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install -q --disable-pip-version-check --require-hashes -r "$SRC/cpanel/requirements.txt"

if [ ! -x "$BASE/valkey/valkey-server" ]; then
    echo "-----> Cache server"
    build="$(mktemp -d "$BASE/valkey/build.XXXXXX")"
    git clone -q --depth 1 -b "$VALKEY_VERSION" https://github.com/valkey-io/valkey "$build"
    test "$(git -C "$build" rev-parse HEAD)" = "$VALKEY_COMMIT"
    make -C "$build" -j2 MALLOC=libc BUILD_TLS=no > "$BASE/logs/valkey-build.log" 2>&1
    install -m 700 "$build/src/valkey-server" "$BASE/valkey/valkey-server"
    rm -rf -- "$build"
fi

echo "-----> Front-end assets"
export PATH="$NODE_BIN:$PATH"
cd "$SRC"
npm ci --no-audit --no-fund --loglevel=error
npm run build > "$BASE/logs/assets-build.log" 2>&1

applied="$("$SRC/cpanel/manage" showmigrations --plan | grep -c '^\[X\]' || true)"
if [ "$applied" -gt 0 ]; then
    echo "-----> Database backup"
    "$SRC/cpanel/backup.sh"
fi

echo "-----> Database and static files"
"$SRC/cpanel/manage" migrate --noinput -v 0
"$SRC/cpanel/manage" checkpreferences
"$SRC/cpanel/manage" collectstatic --noinput -v 0

echo "-----> Restart"
mkdir -p "$HOME/tabbycat-app/tmp"
touch "$HOME/tabbycat-app/tmp/restart.txt"
# The web server has to be able to see the restart file
chmod 755 "$HOME/tabbycat-app" "$HOME/tabbycat-app/tmp"
chmod 644 "$HOME/tabbycat-app/tmp/restart.txt"
# The supervisor in server.js starts these again, with the new code
"$BASE/venv/bin/python" - "$BASE" <<'PY'
import json, os, signal, sys
base = sys.argv[1] + '/'
try:
    pids = json.load(open(base + 'run/pids.json'))
except FileNotFoundError:
    pids = []
for pid in pids:
    try:
        if base in open(f'/proc/{pid}/cmdline').read():
            os.killpg(pid, signal.SIGTERM)
    except OSError:
        pass
PY
echo "Done"
