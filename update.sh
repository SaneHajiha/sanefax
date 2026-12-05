#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]] || exit 1
[[ -d /opt/sanefax/venv && -f /etc/sanefax.env && -f /var/lib/sanefax/shared/fax.db ]] || { echo "Existing installation required"; exit 1; }
[[ ${SANEFAX_REF:-} =~ ^[0-9a-f]{40}$ ]] || { echo "Set SANEFAX_REF"; exit 1; }
exec 9>/run/lock/sanefax-update.lock
flock -n 9 || { echo 'Update already running'; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git clone -q https://github.com/SaneHajiha/sanefax.git "$tmp/src"
git -C "$tmp/src" checkout -q --detach "$SANEFAX_REF"
cd "$tmp/src"
# PDF page count is optional if pdfinfo is unavailable; install only the missing package.
if ! command -v pdfinfo >/dev/null; then echo 'Warning: pdfinfo unavailable; install poppler-utils separately for page counts.'; fi
/opt/sanefax/venv/bin/pip install -r requirements.txt
# Text PDF requires a real Persian-capable font. Do not silently skip its regression.
if ! find /usr/share/fonts -type f -name DejaVuSans.ttf -print 2>/dev/null | grep 'DejaVuSans.ttf' >/dev/null; then
 echo 'Missing DejaVu Sans font required for Persian fax text.'
 [[ ${SANEFAX_NONINTERACTIVE:-0} != 1 ]] || { echo 'Font dependency requires manual installation'; exit 1; }
 read -r -p 'Temporarily use Rocky baseos/appstream/extras to install dejavu-sans-fonts? [y/N]: ' font_ok
 [[ "$font_ok" =~ ^[Yy]$ ]] || { echo 'Install dejavu-sans-fonts from a trusted source and rerun.'; exit 1; }
 dnf --disablerepo='*' --enablerepo=baseos,appstream,extras install -y dejavu-sans-fonts
fi
/opt/sanefax/venv/bin/python -m py_compile app.py worker.py legacy.py bale.py
/opt/sanefax/venv/bin/python -m unittest discover -s tests -v
backup=/root/sanefax-update-$(date +%Y%m%d-%H%M%S)
install -d -m 700 "$backup"
# Refuse to interrupt a dispatch in progress or uncertain state.
systemctl stop sanefax-worker
trap 'systemctl start sanefax-worker || true; rm -rf "$tmp"' EXIT
if find /var/spool/asterisk/outgoing -maxdepth 1 -type f -name '*.call' -exec grep -l '^Context: sanefax-tx$' {} + | grep .; then echo 'Outstanding native SaneFax callfile; quarantine before migration'; exit 1; fi
python3.11 - <<'PY'
import sqlite3
c=sqlite3.connect('/var/lib/sanefax/shared/fax.db')
if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown')").fetchone():raise SystemExit('Resolve outstanding fax before upgrade')
PY
for cmd in sendfax faxstat faxrm; do command -v "$cmd" >/dev/null; done
runuser -u asterisk -- faxstat -s
trap 'rm -rf "$tmp"' EXIT
systemctl stop sanefax-legacy.timer sanefax-legacy.service
systemctl stop sanefax-worker sanefax-web
cp -a /opt/sanefax/{app.py,worker.py,legacy.py} "$backup/"
if [[ -f /opt/sanefax/bale.py ]]; then cp -a /opt/sanefax/bale.py "$backup/"; fi
cp -a /etc/systemd/system/sanefax-legacy.service "$backup/"
cp -a /var/lib/sanefax/shared/fax.db "$backup/"
cp -a /etc/asterisk/sanefax.conf "$backup/"
cp -a /var/lib/asterisk/agi-bin/sanefax-result.py "$backup/"
# Restore code and database on failure; no Asterisk or HylaFAX config changes.
rollback(){ echo "Update failed; restoring previous code and database"; systemctl stop sanefax-web sanefax-worker sanefax-legacy.timer sanefax-legacy.service || true; cp -a "$backup/"{app.py,worker.py,legacy.py} /opt/sanefax/; if [[ -f "$backup/bale.py" ]]; then cp -a "$backup/bale.py" /opt/sanefax/; else rm -f /opt/sanefax/bale.py; fi; cp -a "$backup/sanefax-legacy.service" /etc/systemd/system/; systemctl daemon-reload; cp -a "$backup/fax.db" /var/lib/sanefax/shared/; cp -a "$backup/sanefax.conf" /etc/asterisk/sanefax.conf; cp -a "$backup/sanefax-result.py" /var/lib/asterisk/agi-bin/sanefax-result.py; asterisk -rx "dialplan reload" || true; systemctl start sanefax-web sanefax-legacy.timer || true; echo 'Previous worker remains stopped for safety'; for attempt in $(seq 1 20); do if curl --noproxy '*' -ksf https://127.0.0.1:9443/login >/dev/null; then echo 'Rollback HTTPS health check passed'; return 0; fi; sleep 1; done; journalctl -u sanefax-web -n 40 --no-pager; return 1; }
trap 'rc=$?; echo "Update failed at line $LINENO (exit $rc): $BASH_COMMAND" >&2; trap - ERR; rollback; exit "$rc"' ERR
install -m 644 app.py worker.py legacy.py bale.py /opt/sanefax/
install -o asterisk -g asterisk -m 0755 result.py /var/lib/asterisk/agi-bin/sanefax-result.py
install -o asterisk -g asterisk -m 0644 sanefax.conf /etc/asterisk/sanefax.conf
asterisk -rx 'dialplan reload'
dialplan=$(asterisk -rx 'dialplan show sanefax-tx')
printf '%s\n' "$dialplan"
grep -q 'native transmission disabled' <<< "$dialplan"
chmod -R a+rX /opt/sanefax/venv
chown sanefax:sanefax /var/lib/sanefax/shared/fax.db
chmod 0660 /var/lib/sanefax/shared/fax.db
setfacl -m u:asterisk:rw /var/lib/sanefax/shared/fax.db
echo '[Migration] Initializing database schema'
systemd-run --wait --pipe --uid=sanefax --gid=sanefax --property=WorkingDirectory=/opt/sanefax --property=EnvironmentFile=/etc/sanefax.env --property=UMask=0007 /opt/sanefax/venv/bin/python -c 'import app'
echo '[Web] Starting and checking HTTPS'
systemctl daemon-reload
systemctl reset-failed sanefax-web || true
systemctl reset-failed sanefax-worker || true
systemctl cat sanefax-worker.service >/dev/null
systemctl start sanefax-web
for i in $(seq 1 20); do
 if curl --noproxy '*' -ksf https://127.0.0.1:9443/login >/dev/null; then break; fi
 sleep 1
done
curl --noproxy '*' -ksf https://127.0.0.1:9443/login >/dev/null
 # Read-only legacy integration under existing asterisk identity, no new privileges.
cat > /etc/systemd/system/sanefax-legacy.service <<'UNIT'
[Unit]
Description=SaneFax legacy archive scan
[Service]
Type=oneshot
User=asterisk
SupplementaryGroups=sanefax
UMask=0007
NoNewPrivileges=true
PrivateTmp=true
ExecStart=/opt/sanefax/venv/bin/python /opt/sanefax/legacy.py
ExecStartPost=/opt/sanefax/venv/bin/python /opt/sanefax/bale.py
UNIT
cat > /etc/systemd/system/sanefax-legacy.timer <<'UNIT'
[Unit]
Description=Periodic SaneFax legacy scan
[Timer]
OnBootSec=2min
OnUnitActiveSec=2min
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now sanefax-legacy.timer
systemctl start sanefax-legacy.service || journalctl -u sanefax-legacy -n 15 --no-pager
systemctl start sanefax-worker
systemctl is-active sanefax-web sanefax-worker
systemctl enable sanefax-worker
bash upgrade-setup.sh
trap - ERR
echo "Update complete. Backup: $backup"
echo "Open https://$(hostname -I | awk '{print $1}'):9443"
