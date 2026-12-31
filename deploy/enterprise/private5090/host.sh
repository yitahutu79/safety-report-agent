#!/usr/bin/env bash
# Only for the designated Ubuntu inference account. No system-wide settings.
set -euo pipefail
umask 077
folder=$(basename "$(cd "$(dirname "$0")" && pwd -P)")
root="$HOME/safety-qa-5090/$folder"
bin=/mnt/npa5090_8tb/tmp/qwen-panel-source/runtime/verified/bin/ollama
src=/media/ubuntu/DATA3/ollama
fail() { echo "$*" >&2; exit 1; }
case "$folder" in
    company)
        unit=safety-qa-5090.service
        port=19509 model=qwen2.5:32b min_kib=26214400
        digest=9f13ba1299afea09d9a956fc6a85becc99115a6d596fae201a5487a03bdc4368 ;;
    company-lite)
        unit=safety-qa-5090-lite.service
        port=19508 model=qwen3:8b min_kib=12582912
        digest=500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41 ;;
    *) fail '请通过指定目录启动服务' ;;
esac
[[ $(id -un) == ubuntu && -d /mnt/npa5090_8tb && -d "$root" && ! -L "$root" && -O "$root" ]] || fail '主机或服务目录不匹配'
cd "$root"
managed() {
    [[ -f server.pid ]] || return 1
    local pid
    read -r pid < server.pid
    [[ "$pid" =~ ^[1-9][0-9]*$ && "$(readlink "/proc/$pid/cwd")" == "$root" &&
       "$(readlink "/proc/$pid/exe")" == "$(readlink -f "$bin")" ]]
}
probe() {
    managed || return 1
    python3 - "$port" "$model" "$digest" <<'PY'
import http.client, json, sys
port, model, digest = sys.argv[1:]
with_conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=4)
with_conn.request("GET", "/api/tags")
r = with_conn.getresponse()
if r.status != 200:
    raise SystemExit("模型服务未就绪")
items = json.load(r)["models"]
if len(items) != 1 or items[0]["name"] != model or items[0]["digest"] != digest:
    raise SystemExit("模型清单与验收版本不符")
print("OLLAMA_5090_OK", model, open("mode").read().strip())
PY
}
capacity() {
    local free busy available
    if [[ "$folder" == company ]]; then
        free=$(nvidia-smi -i 0 --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null || true)
        busy=$(nvidia-smi -i 0 --query-compute-apps=pid --format=csv,noheader,nounits 2>/dev/null || echo busy)
        if [[ "$free" =~ ^[0-9]+$ && "$free" -ge 25000 && -z "$busy" ]]; then
            echo gpu
            return
        fi
    fi
    available=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
    if [[ "$available" -ge "$min_kib" ]]; then echo cpu; else echo waiting; fi
}
check_ready() {
    if [[ -f mode && $(cat mode) == waiting ]]; then
        echo "$model 资源不足，服务在等待可用内存或显存。稍后可重新启动问答入口。" >&2
        exit 75
    fi
}
unit_text() {
    cat <<UNIT
[Unit]
Description=Safety QA private Ollama on loopback
StartLimitIntervalSec=180
StartLimitBurst=3
[Service]
WorkingDirectory=%h/safety-qa-5090/$folder
ExecStart=/bin/bash %h/safety-qa-5090/$folder/host.sh serve
UMask=0077
Restart=on-failure
RestartSec=15
UNIT
}
check_unit() {
    local path="$HOME/.config/systemd/user/$unit"
    [[ -f "$path" && ! -L "$path" && -O "$path" &&
       "$(systemctl --user show "$unit" -p FragmentPath --value)" == "$path" ]] || fail '单元路径不符'
    cmp -s "$path" <(unit_text) || fail '已有用户服务不是本项目'
    [[ "$(systemctl --user show "$unit" -p NeedDaemonReload --value)" == no ]] || fail '用户单元待重新加载'
    local dropins
    dropins=$(systemctl --user show "$unit" -p DropInPaths --value)
    [[ -z "$dropins" ]] || fail '用户单元存在额外设置，未停止服务'
}
# Only run during a new launch, before opening its SSH tunnel. A resident
# model's own RAM/VRAM use must not be mistaken for another application's.
handoff() {
    local current desired ready pid owner outcome
    ready=$(probe)
    current=$(cat mode)
    [[ "$current" == gpu || "$current" == cpu ]] || fail '当前服务状态未知'
    desired=$(capacity)
    if [[ "$desired" == "$current" ]]; then echo "$ready"; exit 0; fi
    pid=$(cat server.pid)
    owner=$(cat manager)
    if [[ "$owner" == systemd ]]; then
        check_unit
        [[ "$(systemctl --user show "$unit" -p MainPID --value)" == "$pid" ]] || fail '用户单元主进程不符'
    elif [[ "$owner" != nohup ]]; then
        fail '无法确认用户服务归属'
    fi
    outcome=$(python3 - "$port" "$digest" "$pid" "$bin" "$desired" "$owner" <<'PY'
import http.client, json, os, select, signal, sys, time
from pathlib import Path

port, digest, pid, binary, desired, owner = sys.argv[1:]
proc = Path("/proc") / pid

def snapshot():
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=4)
    try:
        conn.request("GET", "/api/ps")
        response = conn.getresponse()
        if response.status != 200:
            raise SystemExit("无法确认模型是否已卸载")
        models = json.load(response)["models"]
    finally:
        conn.close()
    if models != []:
        if len(models) == 1 and models[0]["digest"] == digest:
            return "resident"
        raise SystemExit("已加载的模型身份不符，保持原服务")
    if desired == "waiting":
        return "waiting"
    time.sleep(0.05)  # Let the just-closed /api/ps socket leave CLOSE_WAIT.
    # The daemon binds only to IPv4 127.0.0.1. Ignore closed TIME_WAIT
    # sockets, but never hand off while an accepted/queued request exists.
    listener = None
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        ip, local = fields[1].split(":")
        if int(local, 16) != int(port) or fields[3] == "06":
            continue
        if (fields[3] != "0A" or ip != "0100007F" or listener is not None
                or int(fields[4].split(":")[1], 16) != 0):
            return "busy"
        listener = fields[9]
    for fd in (proc/"fd").iterdir():
        try:
            if listener and os.readlink(fd) == f"socket:[{listener}]":
                break
        except FileNotFoundError:
            continue
    else:
        raise SystemExit("无法确认端口属于本实例，未切换")
    if (proc/"cwd").resolve(strict=True) != Path.cwd() or (proc/"exe").resolve(strict=True) != Path(binary).resolve(strict=True):
        raise SystemExit("服务进程已变更，未切换")
    return "idle"

state = snapshot()
if state == "idle":
    # Keep-alive clients and an arriving request both defer the restart.
    time.sleep(1)
    if owner == "nohup":
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            raise SystemExit("本系统无法安全识别独立进程，未切换")
        handle = os.pidfd_open(int(pid))
    state = snapshot()
    if state == "idle" and owner == "nohup":
        # The handle cannot target a reused PID. Never escalate to SIGKILL.
        poll = select.poll()
        poll.register(handle, select.POLLIN)
        signal.pidfd_send_signal(handle, signal.SIGTERM)
        if not poll.poll(15000):
            raise SystemExit("原服务尚未正常停止，取消切换")
print(state)
PY
    )
    case "$outcome" in
        resident) echo "$ready"; echo '32B 模型尚未卸载，保留当前设备。' >&2; exit 0 ;;
        waiting) echo '32B 资源不足，暂缓加载，未停止现有服务。' >&2; exit 75 ;;
        busy) echo '32B 仍有连接，暂缓切换设备。' >&2; exit 75 ;;
        idle) ;;
        *) fail '无法确认设备切换条件' ;;
    esac
    if [[ "$owner" == systemd ]]; then
        managed && [[ "$(cat server.pid)" == "$pid" &&
            "$(systemctl --user show "$unit" -p MainPID --value)" == "$pid" ]] || fail '原主进程已变更'
        systemctl --user stop "$unit"
    fi
    echo "32B 已空闲，原设备 $current，候选设备 $desired，启动时复核资源。" >&2
}
serve() {
    [[ -x "$bin" ]] || fail '缺少服务器预装的 Ollama'
    export OLLAMA_HOST="127.0.0.1:$port" OLLAMA_MODELS="$root/runtime/models"
    export OLLAMA_NOPRUNE=1 OLLAMA_NO_CLOUD=1 OLLAMA_NOHISTORY=1 OLLAMA_NUM_PARALLEL=1
    export OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_CONTEXT_LENGTH=8192 OLLAMA_KEEP_ALIVE=5m
    export HOME="$root/runtime"
    unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy OLLAMA_ORIGINS
    mkdir -p "$OLLAMA_MODELS/blobs"
    python3 - "$src" "$OLLAMA_MODELS" "$model" "$digest" <<'PY'
import hashlib, json, os, sys
from pathlib import Path
source, target = map(Path, sys.argv[1:3])
rel = Path("manifests/registry.ollama.ai/library") / sys.argv[3].replace(":", "/")
raw = (source/rel).read_bytes()
if hashlib.sha256(raw).hexdigest() != sys.argv[4]:
    raise SystemExit("预装模型清单已变化，需先重新验收")
manifest = json.loads(raw)
for layer in [manifest["config"], *manifest["layers"]]:
    blob = Path("blobs") / layer["digest"].replace(":", "-")
    if (source/blob).stat().st_size != layer["size"]:
        raise SystemExit("本地权重不完整")
    link = target/blob
    if not link.is_symlink() and not link.exists():
        link.symlink_to(source/blob)
    if not link.is_symlink() or link.resolve() != (source/blob).resolve():
        raise SystemExit("已有权重引用与预装目录不符")
(target/rel).parent.mkdir(parents=True, exist_ok=True)
tmp = (target/rel).with_suffix(".new")
tmp.write_bytes(raw)
os.replace(tmp, target/rel)
PY
    local backend cores
    while true; do
        backend=$(capacity)
        [[ "$backend" == waiting ]] || break
        echo waiting >mode
        sleep 30
    done
    if [[ "$backend" == gpu ]]; then
        export CUDA_VISIBLE_DEVICES=0
        echo gpu >mode
        echo "$$" >server.pid
        exec nice -n 10 "$bin" serve
    fi
    export CUDA_VISIBLE_DEVICES=-1 ROCR_VISIBLE_DEVICES=-1 GGML_VK_VISIBLE_DEVICES=-1
    cores=$(python3 -c 'import os; print(",".join(map(str, sorted(os.sched_getaffinity(0))[::2][:8])))')
    echo cpu >mode
    echo "$$" >server.pid
    exec nice -n 12 taskset -c "$cores" "$bin" serve
}
if [[ "${1:-}" == serve ]]; then serve; fi
exec 9>manage.lock
flock -w 15 9 || fail '另一项管理操作正在执行'
case "${1:-}" in
    status) check_ready; probe; exit ;;
    stop)
        if [[ -f manager && $(cat manager) == systemd ]]; then
            [[ "$(systemctl --user show "$unit" -p FragmentPath --value)" == "$HOME/.config/systemd/user/$unit" ]] || fail '单元路径不符'
            grep -Fxq "ExecStart=/bin/bash %h/safety-qa-5090/$folder/host.sh serve" "$HOME/.config/systemd/user/$unit" || fail '已有用户服务不是本项目'
            systemctl --user stop "$unit"
        elif managed; then
            kill -TERM "$(cat server.pid)"
        fi
        exit ;;
    ensure) ;;
    *) fail '使用 ensure、status 或 stop' ;;
esac
if managed && [[ "$folder" == company ]]; then
    handoff
elif managed; then
    probe
    if [[ $(cat mode) == cpu && $(capacity) == waiting ]]; then
        python3 - "$port" "$digest" <<'PY' || exit 75
import http.client, json, sys
c = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=4)
c.request("GET", "/api/ps")
if not any(m["digest"] == sys.argv[2] for m in json.load(c.getresponse())["models"]):
    raise SystemExit("可用内存不足，暂缓加载模型")
PY
    fi
    exit
fi
python3 - "$port" <<'PY'
import socket, sys
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", int(sys.argv[1])))
PY
if systemctl --user show-environment >/dev/null 2>&1; then
    config="$HOME/.config/systemd/user/$unit"
    mkdir -p "$(dirname "$config")"
    unit_text > unit.new
    if [[ -e "$config" || -L "$config" ]]; then
        cmp -s unit.new "$config" || fail '同名用户单元已存在且内容不同，未覆盖'
    else
        install -m 600 unit.new "$config"
    fi
    systemctl --user daemon-reload
    echo systemd >manager
    systemctl --user start "$unit"
else
    echo nohup >manager
    nohup setsid /bin/bash "$root/host.sh" serve </dev/null >>server.log 2>&1 9>&- &
fi
for i in {1..45}; do
    if probe 2>/dev/null; then exit 0; fi
    check_ready
    sleep 1
done
fail '模型服务未就绪，请在主机检查用户单元日志或 company/server.log'
