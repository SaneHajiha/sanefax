#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]] || exit 1
dest=${1:-/root/sanefax-backups}
install -d -m 700 "$dest"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# SQLite online backup; document snapshot is not transactional with active calls.
python3.11 - "$tmp" <<'PY'
import sqlite3,sys
with sqlite3.connect('/var/lib/sanefax/shared/fax.db') as a,sqlite3.connect(sys.argv[1]+'/fax.db') as b:a.backup(b)
PY
tar -czf "$dest/sanefax-$(date +%Y%m%d-%H%M%S).tar.gz" -C "$tmp" fax.db -C / var/lib/sanefax/shared/docs etc/sanefax.env etc/sanefax-tls etc/asterisk/sanefax.conf
echo "Backup created; restore procedure requires validation. Keep archive private."
