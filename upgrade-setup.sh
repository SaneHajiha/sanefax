#!/bin/bash
set -euo pipefail
[[ $EUID == 0 ]]
src=$(cd "$(dirname "$0")" && pwd)
install -d -o root -g root -m 0755 /var/lib/sanefax-upgrade
install -d -o root -g sanefax -m 0730 /var/lib/sanefax-upgrade/request
install -d -o root -g root -m 0755 /usr/local/lib/sanefax
install -o root -g root -m 0755 "$src/upgrade-agent.py" /usr/local/lib/sanefax/upgrade-agent.py
install -o root -g root -m 0755 "$src/smart-admin.py" /usr/local/lib/sanefax/smart-admin.py
printf '%s\n' "$SANEFAX_REF" > /var/lib/sanefax-upgrade/installed.tmp
chmod 0644 /var/lib/sanefax-upgrade/installed.tmp
mv -f /var/lib/sanefax-upgrade/installed.tmp /var/lib/sanefax-upgrade/installed
cat >/etc/systemd/system/sanefax-upgrade.service <<'UNIT'
[Unit]
Description=SaneFax controlled software updater
[Service]
Type=oneshot
User=root
UMask=0077
ExecStart=/usr/bin/python3.11 /usr/local/lib/sanefax/upgrade-agent.py
TimeoutStartSec=1000
UNIT
cat >/etc/systemd/system/sanefax-upgrade.timer <<'UNIT'
[Unit]
Description=Process SaneFax administrator update requests
[Timer]
OnBootSec=15s
OnUnitInactiveSec=15s
[Install]
WantedBy=timers.target
UNIT
cat >/etc/systemd/system/sanefax-upgrade.path <<'UNIT'
[Unit]
Description=Wake controlled updater immediately on administrator request
[Path]
PathExists=/var/lib/sanefax-upgrade/request/check
PathExists=/var/lib/sanefax-upgrade/request/install
PathExists=/var/lib/sanefax-upgrade/request/smart-prepare
PathExists=/var/lib/sanefax-upgrade/request/smart-diagnose
PathExists=/var/lib/sanefax-upgrade/request/smart-disable
Unit=sanefax-upgrade.service
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now sanefax-upgrade.timer sanefax-upgrade.path
