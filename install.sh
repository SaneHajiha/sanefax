#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
trap 'echo "Installation failed at line $LINENO; inspect logs before retrying." >&2' ERR
[[ $EUID == 0 ]] || { echo "Run as root"; exit 1; }
echo "========== SaneFax 0.12.2 installation =========="
source /etc/os-release
[[ ${VERSION_ID%%.*} == 8 ]] || { echo "EL8 required"; exit 1; }
command -v asterisk >/dev/null
[[ -t 0 || -r /dev/tty ]] || { echo 'Interactive terminal required'; exit 1; }
id asterisk >/dev/null
for cmd in sendfax faxstat faxrm; do command -v "$cmd" >/dev/null; done
asterisk -rx 'fax show capabilities' | grep -qi spandsp
for p in /opt/sanefax /etc/sanefax.env /etc/asterisk/sanefax.conf /var/lib/sanefax /etc/systemd/system/sanefax-web.service /etc/systemd/system/sanefax-worker.service; do
 [[ ! -e "$p" ]] || { echo "Existing or partial installation: $p. Stop and inspect; no files overwritten."; exit 1; }
done
command -v ss >/dev/null
[[ -z "$(ss -H -ltn 'sport = :9443')" ]] || { echo "Port 9443 occupied"; exit 1; }
# Default to the user's private management network; override explicitly via environment.
cidr=${SANEFAX_CIDR:-192.168.0.0/16}
echo "Experimental build — test server only."
while true; do
 read -r -s -p "Enter admin password (Enter = 12345678, test only): " password </dev/tty; echo
 if [[ -z "$password" ]]; then
  password=12345678
  echo "WARNING: default test password selected. Change it before production use."
  break
 fi
 read -r -s -p "Confirm admin password: " confirm </dev/tty; echo
 if [[ "$password" == "$confirm" ]]; then break; fi
 echo "Passwords must match."
done
unset confirm
echo "[1/6] Installing dependencies..."
missing=()
command -v python3.11 >/dev/null || missing+=(python3.11)
if command -v python3.11 >/dev/null; then
 python3.11 -m venv --help >/dev/null 2>&1 || missing+=(python3.11)
 python3.11 -m ensurepip --version >/dev/null 2>&1 || missing+=(python3.11-pip)
else
 missing+=(python3.11-pip)
fi
command -v gs >/dev/null || missing+=(ghostscript)
command -v tiff2pdf >/dev/null || missing+=(libtiff-tools)
command -v git >/dev/null || missing+=(git)
command -v openssl >/dev/null || missing+=(openssl)
command -v setfacl >/dev/null || missing+=(acl)
# Page metadata is optional; do not block installation over pdfinfo/tiffinfo alone.
if ((${#missing[@]})); then
 printf 'Missing required packages: %s\n' "${missing[*]}"
 read -r -p 'Temporarily use Rocky BaseOS/AppStream/Extras to install required packages? [y/N]: ' approve </dev/tty
 [[ "$approve" == y || "$approve" == Y ]] || exit 1
 if ! dnf --disablerepo='*' --enablerepo=baseos,appstream,extras install -y "${missing[@]}"; then
  echo 'Required dependencies could not be installed. Existing repositories were not modified.' >&2
  echo 'Enable the correct repository for this EL8 distribution, or install matching trusted RPMs, then rerun.' >&2
  exit 1
 fi
fi
if ! command -v pdfinfo >/dev/null; then
 echo 'Warning: pdfinfo not installed; PDF page count may be unavailable until poppler-utils is installed.'
fi
python3.11 -c 'import ipaddress,sys; assert ipaddress.ip_network(sys.argv[1]).version==4' "$cidr"
command -v tiff2pdf
command -v curl
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
if [[ -f "$(dirname "$0")/app.py" && -f "$(dirname "$0")/legacy.py" && -d "$(dirname "$0")/tests" ]]; then
 src=$(cd "$(dirname "$0")" && pwd)
else
 git clone https://github.com/SaneHajiha/sanefax.git "$tmp/src"
 [[ -n "${SANEFAX_REF:-}" ]] || { echo 'Set SANEFAX_REF to reviewed commit SHA'; exit 1; }
 [[ "$SANEFAX_REF" =~ ^[0-9a-f]{40}$ ]] || exit 1
 git -C "$tmp/src" checkout --detach "$SANEFAX_REF"
 src="$tmp/src"
fi
echo "[2/6] Installing application..."
install -d -m 755 /opt/sanefax
install -m 644 "$src"/{app.py,worker.py,legacy.py,bale.py,requirements.txt} /opt/sanefax/
install -m 755 "$src/backup.sh" /opt/sanefax/backup.sh
python3.11 -m venv /opt/sanefax/venv
/opt/sanefax/venv/bin/pip install -r /opt/sanefax/requirements.txt
# The installer uses umask 077 for secrets; runtime code must remain readable by service users.
chmod -R a+rX /opt/sanefax/venv
# Text PDF requires a real Persian-capable font. Do not silently skip its regression.
if ! find /usr/share/fonts -type f -name DejaVuSans.ttf -print 2>/dev/null | grep 'DejaVuSans.ttf' >/dev/null; then
 echo 'Missing DejaVu Sans font required for Persian fax text.'
 read -r -p 'Temporarily use Rocky baseos/appstream/extras to install dejavu-sans-fonts? [y/N]: ' font_ok
 [[ "$font_ok" =~ ^[Yy]$ ]] || { echo 'Install dejavu-sans-fonts from a trusted source and rerun.'; exit 1; }
 dnf --disablerepo='*' --enablerepo=baseos,appstream,extras install -y dejavu-sans-fonts
fi
(cd "$src"; /opt/sanefax/venv/bin/python -m py_compile app.py worker.py legacy.py bale.py result.py; /opt/sanefax/venv/bin/python -m unittest discover -s tests -v)
printf "%s" "$password" | /opt/sanefax/venv/bin/python -c '
import secrets,sys
from werkzeug.security import generate_password_hash
p=sys.stdin.read()
if not p: raise SystemExit("Invalid password")
with open("/etc/sanefax.env","x") as f:
 f.write("FAX_SECRET="+secrets.token_hex(32)+"\nFAX_PASSWORD_HASH="+generate_password_hash(p)+"\nFAX_CIDR="+sys.argv[1]+"\n")
' "$cidr"
unset password
echo "[3/6] Configuring users and storage..."
getent group sanefax >/dev/null || groupadd --system sanefax
id sanefax >/dev/null 2>&1 || useradd --system -g sanefax -s /sbin/nologin sanefax
install -d -o sanefax -g sanefax -m 0700 /var/lib/sanefax /var/lib/sanefax/uploads
install -d -o asterisk -g asterisk -m 0700 /var/spool/asterisk/sanefax-stage /var/spool/asterisk/sanefax-data
# Worker and web exchange jobs through a dedicated shared group directory.
install -d -o sanefax -g sanefax -m 2770 /var/lib/sanefax/shared
chmod 0711 /var/lib/sanefax
install -d -o sanefax -g sanefax -m 2770 /var/lib/sanefax/shared/docs
install -d -o asterisk -g sanefax -m 2770 /var/lib/sanefax/shared/results
setfacl -m u:asterisk:rwx /var/lib/sanefax/shared /var/lib/sanefax/shared/results /var/lib/sanefax/shared/docs
# Default ACL ensures SQLite and documents are writable by both service accounts.
setfacl -m d:u::rwx,d:g::rwx,d:o::---,d:u:asterisk:rwx /var/lib/sanefax/shared /var/lib/sanefax/shared/docs /var/lib/sanefax/shared/results
install -d -o root -g sanefax -m 0750 /etc/sanefax-tls
server_ip=$(hostname -I | awk '{print $1}')
openssl req -x509 -newkey rsa:3072 -nodes -days 365 -subj '/CN=SaneFax' -addext "subjectAltName=DNS:SaneFax,IP:127.0.0.1,IP:$server_ip" -keyout /etc/sanefax-tls/key.pem -out /etc/sanefax-tls/cert.pem
chgrp sanefax /etc/sanefax-tls/key.pem /etc/sanefax-tls/cert.pem
chmod 0640 /etc/sanefax-tls/{key,cert}.pem
echo "[4/6] Configuring dialplan..."
install -m 0644 "$src/sanefax.conf" /etc/asterisk/sanefax.conf
install -m 0755 "$src/result.py" /var/lib/asterisk/agi-bin/sanefax-result.py
sed -i '1c#!/usr/bin/python3.11' /var/lib/asterisk/agi-bin/sanefax-result.py
cp -a /etc/asterisk/extensions_custom.conf "/etc/asterisk/extensions_custom.conf.sanefax-$(date +%s).bak"
printf '\n#include sanefax.conf\n' >> /etc/asterisk/extensions_custom.conf
for svc in web worker; do
 if [[ $svc == web ]]; then
 user=sanefax; cmd='/opt/sanefax/venv/bin/gunicorn --workers 2 --bind 0.0.0.0:9443 --certfile /etc/sanefax-tls/cert.pem --keyfile /etc/sanefax-tls/key.pem app:app'
 else
 user=asterisk; cmd='/opt/sanefax/venv/bin/python worker.py'
 fi
 cat > /etc/systemd/system/sanefax-$svc.service <<EOF
[Unit]
Description=SaneFax $svc
After=network.target asterisk.service
[Service]
User=$user
SupplementaryGroups=sanefax
WorkingDirectory=/opt/sanefax
EnvironmentFile=/etc/sanefax.env
ExecStart=$cmd
Restart=on-failure
RestartSec=3s
UMask=0007
NoNewPrivileges=true
PrivateTmp=true
[Install]
WantedBy=multi-user.target
EOF
done
asterisk -rx 'dialplan reload'
rxplan=$(asterisk -rx 'dialplan show sanefax-rx')
grep -q 'native reception disabled' <<< "$rxplan"
for user in sanefax asterisk; do
 runuser -u "$user" -- /opt/sanefax/venv/bin/python -V
done
runuser -u sanefax -- /opt/sanefax/venv/bin/python -c "import flask, gunicorn"
echo "[5/6] Starting services..."
systemctl daemon-reload
# Initialize schema once, before the worker or concurrent Gunicorn processes can create the DB.
(
 cd /opt/sanefax
 # Read environment via systemd instead of sourcing shell.
 systemd-run --quiet --wait --pipe --uid=sanefax --gid=sanefax --property=WorkingDirectory=/opt/sanefax --property=EnvironmentFile=/etc/sanefax.env --property=UMask=0007 /opt/sanefax/venv/bin/python -c 'import app'
)
chown sanefax:sanefax /var/lib/sanefax/shared/fax.db
chmod 0660 /var/lib/sanefax/shared/fax.db
setfacl -m u:asterisk:rw /var/lib/sanefax/shared/fax.db
systemctl enable --now sanefax-web
# Verify actual HTTP readiness, not simply that systemd has launched a process.
for attempt in $(seq 1 30); do
 if curl --noproxy '*' --fail --silent --cacert /etc/sanefax-tls/cert.pem https://127.0.0.1:9443/login >/dev/null; then break; fi
 sleep 1
done
curl --noproxy '*' --fail --silent --show-error --cacert /etc/sanefax-tls/cert.pem https://127.0.0.1:9443/login >/dev/null || { journalctl -u sanefax-web -n 40 --no-pager; exit 1; }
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
systemctl enable --now sanefax-worker
systemctl is-active sanefax-web sanefax-worker
echo "[6/6] Services active. Checking local HTTPS..."
curl --noproxy '*' --retry 5 --retry-connrefused --fail --silent --show-error --cacert /etc/sanefax-tls/cert.pem --resolve SaneFax:9443:127.0.0.1 https://SaneFax:9443/login >/dev/null
export SANEFAX_REF=$(git -C "$src" rev-parse HEAD)
bash "$src/upgrade-setup.sh"
echo "SaneFax experimental installed. URL: https://$(hostname -I | awk '{print $1}'):9443"
echo "Username: admin | Password: selected during install"
echo "Firewall unchanged: permit 9443 only from $cidr if required."
echo "Inbound custom destination: sanefax-rx,s,1"
echo "Backup: /opt/sanefax/backup.sh"
echo "Outbound enabled for authorized users. Configure dial prefix if required; PBX routes control reachability."
