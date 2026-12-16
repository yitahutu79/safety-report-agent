#!/bin/zsh
set -eu
cd "${0:A:h}"
runtime=".venv-enterprise/bin/python"
if [[ ! -x "$runtime" ]]; then
  print '请先执行：python3 -m venv .venv-enterprise'
  print '.venv-enterprise/bin/python -m pip install -r requirements-enterprise.txt'
  exit 1
fi
print '这是新企业资料库，不是旧的8765报告Demo。'
read 'realm?部署域（internal 内部 / commercial 商用，回车默认内部）：'
realm="${realm:-internal}"
case "$realm" in
 internal) port=8871 ;;
 commercial) port=8872 ;;
 *) print '部署域无效'; exit 1 ;;
esac
base="${ENTERPRISE_HOME:-$HOME/Library/Application Support/AnSheEnterprise}/$realm"
# Continue the local development instance when one already exists; do not move data.
if [[ -f ".enterprise/$realm/keys/storage.key" && -z "${ENTERPRISE_HOME:-}" ]]; then
 base="$PWD/.enterprise/$realm"
fi
mkdir -p "$base/keys"
chmod 700 "$base" "$base/keys"
if [[ ! -e "$base/keys/storage.key" ]]; then
 "$runtime" -m safety_report.enterprise_server --realm "$realm" --data "$base/data" --key-file "$base/keys/storage.key" --init
fi
print "浏览器地址：http://127.0.0.1:$port"
print "本实例凭据：$base/keys/storage.admin.json；请自行打开保管，不要发到聊天或GitHub。"
print '首次凭据登录后，在账号设置中建立登录名、密码并配置内网模型。'
if curl -fsS --max-time 1 "http://127.0.0.1:$port/" -o /dev/null 2>/dev/null; then
 print '该端口已有服务，已打开页面。更新代码后请先停止旧服务再重新启动。'
 open "http://127.0.0.1:$port"
 exit 0
fi
"$runtime" -m safety_report.enterprise_server --realm "$realm" --data "$base/data" --key-file "$base/keys/storage.key" --port "$port" &
server_pid=$!
stop_server() {
 kill -TERM "$server_pid" 2>/dev/null || true
 wait "$server_pid" 2>/dev/null || true
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap stop_server EXIT
ready=0
for attempt in {1..50}; do
 if ! kill -0 "$server_pid" 2>/dev/null; then
  print '服务未能启动，请查看终端中的具体错误。'
  exit 1
 fi
 if curl -fsS --max-time 1 "http://127.0.0.1:$port/" -o /dev/null 2>/dev/null; then
  ready=1
  open "http://127.0.0.1:$port"
  print '服务已就绪。关闭此终端或按Ctrl+C即可停止。'
  break
 fi
 sleep 0.1
done
if [[ "$ready" -ne 1 ]]; then
 print '服务启动超时，未打开空白页面；请查看终端错误。'
 exit 1
fi
wait "$server_pid"
