"""Offline checks of the host policy with synthetic systemd, sockets and GPU status."""

import io
import json
import os
import runpy
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "deploy/enterprise/private5090/host.sh"
).read_text()
FUNCTIONS = SCRIPT[SCRIPT.index("capacity() {") : SCRIPT.index("serve() {")]
SCRIPT_CHECK = FUNCTIONS.split("<<'PY'\n")[1].split("\nPY\n")[0]
pytestmark = pytest.mark.skipif(
    not shutil.which("bash") or os.name != "posix", reason="Ubuntu host"
)


def shell(tmp_path, command, *args):
    return subprocess.run(
        ["bash", "-euc", FUNCTIONS + command, "test", *args],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )


@pytest.mark.parametrize(
    ("free", "busy", "ram", "expected"),
    [
        ("25000", "", "0", "gpu"),
        ("24999", "", "26214400", "cpu"),
        ("32000", "1234", "26214400", "cpu"),
        ("32000", "error", "26214400", "cpu"),
        ("unknown", "", "26214399", "waiting"),
        ("500", "4321", "20237517", "waiting"),
    ],
)
def test_capacity(tmp_path, free, busy, ram, expected):
    result = shell(
        tmp_path,
        """
folder=company min_kib=26214400 free_input=$1 busy_input=$2 ram_input=$3
nvidia-smi() {
    if [[ "$*" == *memory.free* ]]; then echo "$free_input"; return; fi
    [[ "$busy_input" != error ]] || return 1
    echo "$busy_input"
}
awk() { echo "$ram_input"; }
capacity
""",
        free,
        busy,
        ram,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == expected


@pytest.mark.parametrize(
    ("current", "desired", "state", "exit_code", "switch"),
    [
        ("cpu", "gpu", "idle", 0, True),
        ("gpu", "cpu", "idle", 0, True),
        ("gpu", "gpu", "unchecked", 0, False),
        ("gpu", "cpu", "busy", 75, False),
        ("cpu", "gpu", "resident", 0, False),
        ("gpu", "waiting", "resident", 0, False),
        ("gpu", "waiting", "waiting", 75, False),
        ("gpu", "cpu", "foreign", 1, False),
        ("cpu", "gpu", "other-unit", 1, False),
    ],
)
def test_ensure_handoff(tmp_path, current, desired, state, exit_code, switch):
    answer = shell(
        tmp_path,
        """
folder=company unit=safety-qa-5090.service port=19509 digest=test bin=synthetic
echo "$1" >mode
echo systemd > manager
echo 42 > server.pid
want=$2 state=$3
mkdir -p "$HOME/.config/systemd/user"
unit_text > "$HOME/.config/systemd/user/$unit"
fail() { echo "$*" >&2; exit 1; }
managed() { return 0; }
probe() { echo ready; }
capacity() { echo "$want"; }
python3() { cat >/dev/null; echo "$state"; }
systemctl() {
    case "$*" in
        *FragmentPath*) echo "$HOME/.config/systemd/user/$unit" ;;
        *NeedDaemonReload*) echo no ;;
        *DropInPaths*) if [[ "$state" == other-unit ]]; then echo unexpected; fi ;;
        *MainPID*) if [[ "$state" == foreign ]]; then echo 43; else echo 42; fi ;;
        "--user stop safety-qa-5090.service") echo STOPPED ;;
        *) exit 90 ;;
    esac
}
handoff
echo RESELECT
""",
        current,
        desired,
        state,
    )
    assert answer.returncode == exit_code, answer.stderr
    assert ("STOPPED" in answer.stdout) == switch
    assert ("RESELECT" in answer.stdout) == switch


@pytest.fixture
def snapshots(monkeypatch, tmp_path):
    """Only emulate the ownership and queue checks in a temporary directory."""
    if not hasattr(os, "symlink"):
        pytest.skip("procfs simulation")
    monkeypatch.chdir(tmp_path)
    proc = tmp_path / "proc" / "42"
    (proc / "fd").mkdir(parents=True)
    (proc / "fd" / "7").symlink_to("socket:[123]")
    (proc / "cwd").symlink_to(tmp_path)
    (tmp_path / "runner").touch()
    (proc / "exe").symlink_to(tmp_path / "runner")
    table = tmp_path / "proc" / "net" / "tcp"
    table.parent.mkdir()
    stub = tmp_path / "check_snapshot.py"
    stub.write_text(SCRIPT_CHECK.replace('Path("/proc', 'Path("proc'))
    row = "0: 0100007F:4C35 00000000:0000 0A 00000000:00000000 00:0 0 1000 0 123\n"
    assert int("4C35", 16) == 19509

    def run(
        *,
        models=None,
        sockets=row,
        after=None,
        desired="gpu",
        owner="systemd",
        stop=None,
    ):
        table.write_text("header\n" + sockets)
        response = io.BytesIO(
            json.dumps({"models": models if models is not None else []}).encode()
        )
        response.status = 200
        conn = Mock()
        conn.getresponse.side_effect = lambda: (response.seek(0), response)[1]
        monkeypatch.setattr("http.client.HTTPConnection", Mock(return_value=conn))
        monkeypatch.setattr("os.pidfd_open", Mock(return_value=718), raising=False)
        monkeypatch.setattr(
            "signal.pidfd_send_signal",
            stop or Mock(side_effect=AssertionError),
            raising=False,
        )
        monkeypatch.setattr("select.poll", Mock(return_value=Mock()))
        monkeypatch.setattr(
            "time.sleep",
            lambda delay: (
                table.write_text("header\n" + after) if delay == 1 and after else None
            ),
        )
        monkeypatch.setattr(
            sys, "argv", ["watch", "19509", "test", "42", "runner", desired, owner]
        )
        scope = runpy.run_path(str(stub))
        return scope["state"]

    return run, row


def test_inflight_connection_or_queued_request_defers_switch(snapshots):
    run, row = snapshots
    inflight = row + row.replace(" 0A ", " 01 ")
    assert run(sockets=inflight) == "busy"
    assert run(after=inflight) == "busy"
    assert run(sockets=row.replace(":00000000 ", ":00000001 ")) == "busy"
    assert run(sockets=row + row.replace(" 0A ", " 06 ")) == "idle"
    assert run(desired="waiting") == "waiting"
    assert run(models=[{"digest": "test"}]) == "resident"


def test_unverified_service_never_handed_off(snapshots):
    run, row = snapshots
    with pytest.raises(SystemExit, match="端口"):
        run(sockets=row.replace(" 123", " 456"))
    with pytest.raises(SystemExit, match="身份"):
        run(models=[{"digest": "elsewhere"}])


def test_nohup_only_uses_owned_process_handle_when_idle(snapshots):
    run, row = snapshots
    stop = Mock()
    assert (
        run(owner="nohup", after=row + row.replace(" 0A ", " 01 "), stop=stop) == "busy"
    )
    stop.assert_not_called()
    assert run(owner="nohup", stop=stop) == "idle"
    stop.assert_called_once_with(718, signal.SIGTERM)
