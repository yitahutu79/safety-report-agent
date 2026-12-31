"""Foreground supervisor for a loopback-only application and its private SSH channel."""

import argparse
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
HOST = "127.0.0.1"
REMOTE = "5090"  # Dedicated SSH alias, defined only on the deploying workstation.
DIGEST = "9f13ba1299afea09d9a956fc6a85becc99115a6d596fae201a5487a03bdc4368"
PINS = {
    "qwen2.5:32b": DIGEST,
    "qwen3:8b": "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
}
SSH = [
    "/usr/bin/ssh",
    "-o",
    "ForwardAgent=no",
    "-o",
    "ControlMaster=no",
    "-o",
    "ControlPath=none",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "IdentitiesOnly=yes",
    "-o",
    "IdentityAgent=none",
    "-o",
    "PreferredAuthentications=publickey",
    "-o",
    "ConnectTimeout=12",
    "-o",
    "ServerAliveInterval=20",
    "-o",
    "ServerAliveCountMax=3",
]
INSTALL = r"""
set -eu
umask 077
test "$(id -un)" = ubuntu && test -d /mnt/npa5090_8tb || exit 3
cd "$HOME"
test ! -L safety-qa-5090 && test ! -L safety-qa-5090/company || exit 4
mkdir -p safety-qa-5090/company
cd safety-qa-5090/company
test -O . && test ! -L host.sh || exit 5
tmp=$(mktemp .host.XXXXXXXX)
trap 'rm -f -- "$tmp"' EXIT
cat >"$tmp"
bash -n "$tmp"
if test -e host.sh && ! cmp -s host.sh "$tmp"; then
    grep -Fqx '# Only for the designated Ubuntu inference account. No system-wide settings.' host.sh || exit 6
    cp -p host.sh "host.sh.before-$(date +%s)-$$"
fi
chmod 700 "$tmp"
mv -f -- "$tmp" host.sh
exec /bin/bash ./host.sh ensure
"""
WAIT_READY = r"""
set -eu
cd "$HOME/safety-qa-5090/company"
test "$(cat manager)" = systemd || exit 75
while systemctl --user is-active --quiet safety-qa-5090.service; do
    sleep 30
    printf '.'
    if test "$(cat mode)" = waiting; then continue; fi
    /bin/bash ./host.sh ensure && exit 0
    status=$?
    test "$status" = 75 || exit "$status"
done
exit 1
"""


def unused(port):
    with socket.socket() as handle:
        try:
            handle.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            handle.bind((HOST, port))
        except OSError as error:
            raise SystemExit(
                f"本机端口 {port} 不可用，已停止，未接管现有服务。"
            ) from error


def request(port, path, timeout=5):
    conn = http.client.HTTPConnection(HOST, port, timeout=timeout)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("unexpected HTTP status")
        return json.load(response)
    finally:
        conn.close()


@contextmanager
def child(cmd):
    proc = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def require_tunnel(tunnel):
    if tunnel is not None and tunnel.poll() is not None:
        raise SystemExit("SSH 转发已断开，已停止本次问答。请重新启动 5090 入口。")


def wait_model(port, model, tunnel):
    for _ in range(40):
        require_tunnel(tunnel)
        try:
            models = request(port, "/api/tags")["models"]
        except (OSError, http.client.HTTPException):
            time.sleep(0.5)
            continue
        require_tunnel(tunnel)
        if any(
            item.get("name") == model
            and item.get("size", 0) > 0
            and not item.get("remote_model")
            and not item.get("remote_host")
            and (tunnel is None or item.get("digest") == PINS[model])
            for item in models
        ):
            return
        raise SystemExit("指定模型或版本不存在，未切换模型。")
    raise SystemExit("回环模型服务没有响应，请检查本机 Ollama 或 SSH 连接。")


def check_model(port, model, tunnel):
    wait_model(port, model, tunnel)
    print("正在使用虚构台账核验问答和原文引用，首次加载模型需要一些时间。")
    with child(
        [
            sys.executable,
            "-B",
            "-m",
            "tools.qa_private_smoke",
            "--port",
            str(port),
            "--model",
            model,
            "--timeout",
            "600",
        ]
    ) as test:
        while test.poll() is None:
            require_tunnel(tunnel)
            time.sleep(0.3)
        if test.returncode:
            raise SystemExit("端到端自检未通过，未启动资料库。")
    require_tunnel(tunnel)
    if tunnel is not None:
        models = request(port, "/api/ps")["models"]
        require_tunnel(tunnel)
        active = next(
            (
                m
                for m in models
                if m.get("name") == model and m.get("digest") == PINS[model]
            ),
            None,
        )
        if active is None or "size_vram" not in active:
            raise SystemExit("未能核实实际运行的模型。")
        print(
            f"{model} 已加载，模型占用显存 {active['size_vram'] / 2**30:.2f} GiB。0 表示 CPU 推理。"
        )


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["demo", "5090", "lite"])
    parser.add_argument("--wait", action="store_true", help="等待 5090 主模型资源就绪")
    parser.add_argument(
        "--check", action="store_true", help="只检查模型与临时问答，随后关闭隧道"
    )
    args = parser.parse_args()
    remote = args.mode != "demo"
    port, web, model = {
        "5090": (19509, 8891, "qwen2.5:32b"),
        "lite": (19508, 8890, "qwen3:8b"),
        "demo": (11434, 8892, "gemma4:e2b-it-q4_K_M"),
    }[args.mode]
    if (
        os.environ.get("ENTERPRISE_MODEL_ID") != model
        or os.environ.get("ENTERPRISE_MODEL_URL") != f"http://{HOST}:{port}/v1"
    ):
        raise SystemExit("请通过项目启动入口运行。")
    if not args.check:
        unused(web)
    with ExitStack() as stack:
        tunnel = None
        if remote:
            unused(port)
            print("核验 5090 专用公钥并检查主机的私有模型服务。")
            install = (
                INSTALL.replace("safety-qa-5090/company", "safety-qa-5090/company-lite")
                if args.mode == "lite"
                else INSTALL
            )
            with (HERE / "host.sh").open("rb") as src:
                installed = subprocess.run(
                    [*SSH, REMOTE, install], stdin=src, timeout=130, check=False
                )
            if installed.returncode == 75 and args.mode == "5090" and args.wait:
                print(
                    "等待资源时不加载 32B。请保持本窗口运行，资源就绪后会自动核验并启动。"
                )
                installed = subprocess.run(
                    [*SSH, REMOTE, WAIT_READY], stdin=subprocess.DEVNULL, check=False
                )
                if not installed.returncode:
                    unused(port)
                    if not args.check:
                        unused(web)
            if installed.returncode == 75:
                raise SystemExit(
                    f"主机资源不足，已暂缓 {model} 推理，未切换模型或打开资料库。"
                )
            if installed.returncode:
                raise SystemExit("5090 免密连接或主机服务检查失败，请先核实终端提示。")
            tunnel = stack.enter_context(
                child(
                    [
                        *SSH,
                        "-N",
                        "-o",
                        "ExitOnForwardFailure=yes",
                        "-L",
                        f"{HOST}:{port}:{HOST}:{port}",
                        REMOTE,
                    ]
                )
            )
        check_model(port, model, tunnel)
        if not args.check:
            server = stack.enter_context(
                child(["/bin/bash", str(HERE / "client.sh"), args.mode])
            )
            while server.poll() is None:
                require_tunnel(tunnel)
                time.sleep(0.5)
            if server.returncode:
                raise SystemExit("资料库服务退出，请检查上方提示。")


def interrupted(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    for event in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(event, interrupted)
    try:
        run()
    except KeyboardInterrupt:
        print("已停止本次问答。")
    except (
        OSError,
        ValueError,
        KeyError,
        http.client.HTTPException,
        subprocess.TimeoutExpired,
    ) as exc:
        raise SystemExit(
            f"服务检查未通过，已停止启动（{type(exc).__name__}）。"
        ) from None
