#!/bin/bash
# Two single-realm platform services on the same Linux host.
# Configure a private local socket without opening an HTTP or TCP endpoint.
set -euo pipefail
if [[ $EUID != 0 || $# != 2 ]]; then
  echo "Usage: sudo bash $0 internal-service commercial-service" >&2
  exit 1
fi
[[ $1 =~ ^[a-zA-Z0-9_-]+$ && $2 =~ ^[a-zA-Z0-9_-]+$ && $1 != "$2" ]]
owner=$(systemctl show -p User --value "$1.service")
client=$(systemctl show -p User --value "$2.service")
group=$(systemctl show -p Group --value "$2.service")
group=${group:-$(id -gn "$client")}
for name in "$owner" "$client" "$group"; do [[ $name =~ ^[a-zA-Z0-9_-]+$ ]]; done
if [[ $(id -u "$owner") == 0 || $(id -u "$client") == 0 || $(id -u "$owner") == "$(id -u "$client")" ]]; then
  echo "需要两个不同的非 root 服务账号" >&2
  exit 1
fi
folder=/run/anshe-verification-mail
config=/etc/tmpfiles.d/anshe-verification-mail.conf
staff=/etc/systemd/system/$1.service.d
customer=/etc/systemd/system/$2.service.d
file=51-anshe-verification-mail.conf
tag='# Managed by install-shared-mail.sh'
for target in "$config" "$staff/$file" "$customer/$file"; do
  if [[ -L $target || ( -e $target && $(head -n1 "$target") != "$tag" ) ]]; then
    echo "已有自定义配置，停止安装 $target" >&2
    exit 1
  fi
done
[[ ! -L $folder && ( ! -e $folder || -e $config ) ]]
mkdir -p "$staff" "$customer"
# The setgid directory gives new sockets the subscription service group.
# Only the owner can write in it. The relay also checks the connecting UID.
printf '%s\nd %s 2710 %s %s -\n' "$tag" "$folder" "$owner" "$group" > "$config"
systemd-tmpfiles --create "$config"
[[ $(stat -c '%a %U %G' "$folder") == "2710 $owner $group" ]]
cat > "$staff/$file" <<EOF
$tag
[Service]
Environment=ANSHE_MAIL_SOCKET=$folder/notify.sock
Environment=ANSHE_MAIL_CLIENT_USER=$client
ReadWritePaths=$folder
EOF
cat > "$customer/$file" <<EOF
$tag
[Service]
Environment=ANSHE_MAIL_SOCKET=$folder/notify.sock
EOF
systemctl daemon-reload
echo "通道已配置。请在没有待处理任务时先重启 $1，再重启 $2。"
