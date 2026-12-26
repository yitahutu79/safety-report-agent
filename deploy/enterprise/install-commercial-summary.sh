#!/bin/bash
# Install from a root-owned release on a single Linux machine with two service accounts.
set -euo pipefail
if [[ $EUID != 0 || $# != 3 ]]; then
  echo "Usage: sudo bash $0 /absolute/path/to/commercial commercial-service internal-service" >&2
  exit 1
fi
[[ $2 =~ ^[a-zA-Z0-9_-]+$ && $3 =~ ^[a-zA-Z0-9_-]+$ ]]
base=$(cd "$(dirname "$0")/../.." && pwd -P)
domain=$(realpath -e "$1")
[[ $base =~ ^/[a-zA-Z0-9/._-]+$ && $domain =~ ^/[a-zA-Z0-9/._-]+$ ]]
writer=$(systemctl show -p User --value "$2.service")
reader=$(systemctl show -p User --value "$3.service")
group=$(systemctl show -p Group --value "$3.service")
[[ $writer =~ ^[a-zA-Z0-9_-]+$ && $reader =~ ^[a-zA-Z0-9_-]+$ ]]
group=${group:-$(id -gn "$reader")}
[[ $group =~ ^[a-zA-Z0-9_-]+$ ]]
if [[ $(id -u "$writer") == 0 || $(id -u "$reader") == 0 || $(id -u "$writer") == "$(id -u "$reader")" ||
      $(stat -c %u "$domain/data/catalog.sqlite3") != "$(id -u "$writer")" ]]; then
  echo "需要独立的非 root 服务账号及正确的商用数据库所有者" >&2
  exit 1
fi
if [[ "$group" == root || "$group" == users || "$group" == nogroup ||
      " $(id -Gn "$writer") " == *" $group "* ]]; then
  echo "需要内部服务专属组，禁止使用公共组或商用服务所属组" >&2
  exit 1
fi
/usr/bin/python3 -IB -c 'import sys; sys.exit(0 if sys.version_info >= (3,9) else "需要 Python 3.9 以上")'
[[ -f $base/safety_report/security_summary.py ]]
unit=anshe-commercial-summary
# The internal service group may traverse only this output directory. No shared service group.
printf 'd /run/%s 2750 %s %s -\n' "$unit" "$writer" "$group" > "/etc/tmpfiles.d/$unit.conf"
systemd-tmpfiles --create "/etc/tmpfiles.d/$unit.conf"
cat > "/etc/systemd/system/$unit.service" <<EOF
[Unit]
Description=Publish commercial library counters
After=systemd-tmpfiles-setup.service $2.service

[Service]
Type=oneshot
User=$writer
WorkingDirectory=$base
ExecStart=/usr/bin/python3 -IB $base/safety_report/security_summary.py $domain
UMask=0027
TimeoutStartSec=30
NoNewPrivileges=yes
PrivateTmp=yes
PrivateNetwork=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/run/$unit
CapabilityBoundingSet=
EOF
cat > "/etc/systemd/system/$unit.timer" <<EOF
[Unit]
Description=Update commercial library counters every minute

[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl start "$unit.service"
runuser -u "$reader" -g "$group" -- test -r "/run/$unit/summary.json"
systemctl enable --now "$unit.timer"
echo "Commercial summary enabled"
