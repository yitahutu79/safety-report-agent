"""Exercise the private supervisor without opening sockets, SSH or a real library."""

import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from deploy.enterprise.private5090 import launch


@pytest.fixture
def supervisor(monkeypatch):
    tunnel = Mock(returncode=None)
    smoke = Mock(returncode=0)
    client = Mock(returncode=0)
    for proc in (tunnel, smoke, client):
        proc.poll.side_effect = lambda proc=proc: proc.returncode

    def start(args, **kwargs):
        assert kwargs["cwd"] == launch.ROOT
        assert kwargs["stdin"] == subprocess.DEVNULL
        if args[0] == "/usr/bin/ssh":
            return tunnel
        if "tools.qa_private_smoke" in args:
            return smoke
        assert args[:2] == ["/bin/bash", str(launch.HERE / "client.sh")]
        return client

    processes = SimpleNamespace(
        run=Mock(return_value=SimpleNamespace(returncode=0)),
        Popen=Mock(side_effect=start),
        DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    monkeypatch.setattr(launch, "subprocess", processes)
    monkeypatch.setattr(launch, "socket", MagicMock())
    monkeypatch.setattr(launch, "time", Mock())
    model = {
        "name": "qwen2.5:32b",
        "size": 42,
        "digest": launch.DIGEST,
        "size_vram": 0,
    }
    api = Mock(return_value={"models": [model]})
    monkeypatch.setattr(launch, "request", api)

    def run(*args, mode="5090"):
        demo = mode == "demo"
        port = 11434 if demo else 19509
        model["name"] = "gemma4:e2b-it-q4_K_M" if demo else "qwen2.5:32b"
        if mode == "lite":
            port = 19508
            model.update(name="qwen3:8b", digest=launch.PINS["qwen3:8b"])
        monkeypatch.setenv("ENTERPRISE_MODEL_ID", model["name"])
        monkeypatch.setenv("ENTERPRISE_MODEL_URL", f"http://127.0.0.1:{port}/v1")
        monkeypatch.setattr(launch.sys, "argv", ["launch.py", mode, *args])
        launch.run()

    return SimpleNamespace(
        run=run,
        install=processes.run,
        start=processes.Popen,
        api=api,
        model=model,
        tunnel=tunnel,
        smoke=smoke,
        client=client,
    )


def test_5090_check_only_verifies_loaded_cpu_model_and_closes_tunnel(supervisor):
    s = supervisor
    s.run("--check")
    install = s.install.call_args.args[0]
    assert install[-2:] == [launch.REMOTE, launch.INSTALL]
    assert {"BatchMode=yes", "StrictHostKeyChecking=yes", "IdentitiesOnly=yes"} <= set(
        install
    )
    tunnel, smoke = [call.args[0] for call in s.start.call_args_list]
    assert "ExitOnForwardFailure=yes" in tunnel
    assert tunnel[tunnel.index("-L") + 1] == "127.0.0.1:19509:127.0.0.1:19509"
    assert "tools.qa_private_smoke" in smoke and "qwen2.5:32b" in smoke
    assert [call.args for call in s.api.call_args_list] == [
        (19509, "/api/tags"),
        (19509, "/api/ps"),
    ]
    s.tunnel.terminate.assert_called_once()
    s.tunnel.wait.assert_called_once()


def test_lite_dedicated_cpu_deployment(supervisor):
    s = supervisor
    s.run(mode="lite")
    assert "safety-qa-5090/company-lite" in s.install.call_args.args[0][-1]
    tunnel, smoke, client = [call.args[0] for call in s.start.call_args_list]
    assert "127.0.0.1:19508:127.0.0.1:19508" in tunnel
    assert "qwen3:8b" in smoke
    assert client[-1] == "lite"


def test_no_automatic_fallback_on_resource_shortage(supervisor):
    s = supervisor
    s.install.return_value.returncode = 75
    with pytest.raises(SystemExit, match="资源不足"):
        s.run()
    s.start.assert_not_called()
    s.api.assert_not_called()


def test_wait_for_capacity_rechecks_then_starts_only_main_service(supervisor):
    s = supervisor
    s.install.side_effect = [
        SimpleNamespace(returncode=75),
        SimpleNamespace(returncode=0),
    ]
    s.run("--wait")
    assert s.install.call_args_list[-1].args[0][-1] == launch.WAIT_READY
    tunnel, smoke, client = [call.args[0] for call in s.start.call_args_list]
    assert "127.0.0.1:19509:127.0.0.1:19509" in tunnel
    assert "qwen2.5:32b" in smoke
    assert client[-1] == "5090"


def test_wait_stops_on_operator_shutdown(supervisor):
    s = supervisor
    s.install.side_effect = [
        SimpleNamespace(returncode=75),
        SimpleNamespace(returncode=1),
    ]
    with pytest.raises(SystemExit, match="失败"):
        s.run("--wait")
    s.start.assert_not_called()


def test_demo_never_opens_ssh(supervisor):
    s = supervisor
    s.run(mode="demo")
    s.install.assert_not_called()
    smoke, client = [call.args[0] for call in s.start.call_args_list]
    assert "11434" in smoke and "gemma4:e2b-it-q4_K_M" in smoke
    assert client[-1] == "demo"
    s.api.assert_called_once_with(11434, "/api/tags")


@pytest.mark.parametrize(
    "changes",
    [
        {"digest": "unverified"},
        {"size": 0},
        {"remote_model": "remote"},
        {"remote_host": "public.invalid"},
    ],
)
def test_remote_tag_mismatch_closes_tunnel_before_smoke(supervisor, changes):
    s = supervisor
    s.model.update(changes)
    with pytest.raises(SystemExit):
        s.run()
    assert s.start.call_count == 1
    s.tunnel.terminate.assert_called_once()


def test_existing_listener_blocks_remote_install(supervisor):
    handle = launch.socket.socket.return_value.__enter__.return_value
    handle.bind.side_effect = OSError("address in use")
    with pytest.raises(SystemExit, match="19509"):
        supervisor.run("--check")
    supervisor.install.assert_not_called()
    supervisor.start.assert_not_called()


def test_failed_install_never_starts_tunnel_or_library(supervisor):
    supervisor.install.return_value.returncode = 1
    with pytest.raises(SystemExit):
        supervisor.run()
    supervisor.start.assert_not_called()
    supervisor.api.assert_not_called()


def test_failed_smoke_does_not_open_library(supervisor):
    supervisor.smoke.returncode = 1
    with pytest.raises(SystemExit):
        supervisor.run()
    assert supervisor.start.call_count == 2
    supervisor.tunnel.terminate.assert_called_once()


@pytest.mark.parametrize(
    "active", [[], [{"digest": "other", "name": "qwen2.5:32b", "size_vram": 1}]]
)
def test_loaded_model_must_match_before_launch(supervisor, active):
    s = supervisor
    s.api.side_effect = [{"models": [s.model]}, {"models": active}]
    with pytest.raises(SystemExit):
        s.run()
    assert s.start.call_count == 2
    s.tunnel.terminate.assert_called_once()


def test_disconnect_during_final_model_probe_does_not_open_library(supervisor):
    s = supervisor

    def reply(_port, path):
        if path == "/api/ps":
            s.tunnel.returncode = 255
        return {"models": [s.model]}

    s.api.side_effect = reply
    with pytest.raises(SystemExit, match="SSH"):
        s.run()
    assert s.start.call_count == 2


def test_tunnel_loss_shuts_down_running_client(supervisor):
    s = supervisor
    s.client.returncode = None

    def disconnect():
        s.tunnel.returncode = 255

    s.client.poll.side_effect = disconnect
    with pytest.raises(SystemExit, match="SSH"):
        s.run()
    s.client.terminate.assert_called_once()
    s.client.wait.assert_called_once()


def test_remote_script_parses_and_pins_same_model():
    if not shutil.which("bash"):
        pytest.skip("Bash launcher")
    host = launch.HERE / "host.sh"
    subprocess.run(
        ["bash", "-n", str(host)], check=True, timeout=5, env={"PATH": "/usr/bin:/bin"}
    )
    script = host.read_text()
    assert launch.DIGEST in script and "qwen2.5:32b" in script
    assert "OLLAMA_NO_CLOUD=1" in script and 'OLLAMA_HOST="127.0.0.1:$port"' in script
    assert "port=19509 model=qwen2.5:32b" in script
    assert "port=19508 model=qwen3:8b" in script
    assert launch.PINS["qwen3:8b"] in script


def test_shell_uses_packaged_env_and_runtime_only(tmp_path):
    if not shutil.which("bash"):
        pytest.skip("Bash launcher")
    root = tmp_path / "delivery with spaces"
    scripts = root / "deploy/enterprise/private5090"
    scripts.mkdir(parents=True)
    for name in ("launch.sh", "env.sh"):
        shutil.copyfile(launch.HERE / name, scripts / name)
    runtime = root / ".venv-openrag/bin/python"
    runtime.parent.mkdir(parents=True)
    runtime.write_text("""#!/bin/bash
set -eu
[[ "$*" == "-B deploy/enterprise/private5090/launch.py 5090 --check" ]]
[[ "$ENTERPRISE_MODEL_ID" == qwen2.5:32b && "$ENTERPRISE_MODEL_URL" == http://127.0.0.1:19509/v1 ]]
[[ "$ANSHE_PRIVATE_QA_PINNED" == 1 && "$HF_HUB_OFFLINE" == 1 ]]
[[ -z "${LLM_API_KEY:-}${OPENAI_API_KEY:-}${HTTP_PROXY:-}${https_proxy:-}${PYTHONPATH:-}" ]]
""")
    runtime.chmod(0o700)
    subprocess.run(
        ["bash", str(scripts / "launch.sh"), "5090", "--check"],
        cwd=tmp_path,
        env={
            "PATH": "/usr/bin:/bin",
            "LLM_API_KEY": "dummy",
            "OPENAI_API_KEY": "dummy",
            "HTTP_PROXY": "dummy",
            "https_proxy": "dummy",
            "PYTHONPATH": "dummy",
        },
        check=True,
        timeout=5,
    )
