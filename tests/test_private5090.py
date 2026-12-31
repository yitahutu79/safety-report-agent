"""Synthetic temporary stores only. Never launch the workstation's business library."""

import json
import os
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest
from test_enterprise_extended import endpoint

from safety_report import enterprise_server
from safety_report.enterprise_store import EnterpriseStore, Forbidden
from safety_report.private_qa_login import check_location, configure_initial_password, initial_hash, prepare_login


def configured_key(tmp_path):
    root = tmp_path / ".enterprise"
    key = root / "private5090/keys/storage.key"
    key.parent.mkdir(parents=True)
    configure_initial_password(root, "example-admin-pass")
    return key


def test_local_initial_password_must_be_provisioned(tmp_path):
    root = tmp_path / ".enterprise"
    key = root / "private5090/keys/storage.key"
    with pytest.raises(ValueError, match="设置本机初始密码"):
        initial_hash(key)
    configured_key(tmp_path)
    digest = initial_hash(key)
    assert len(digest) == 48
    with pytest.raises(FileExistsError):
        configure_initial_password(root, "second-pass")
    assert initial_hash(key) == digest
    (root / "private-admin.hash").chmod(0o644)
    with pytest.raises(ValueError, match="仅当前用户"):
        initial_hash(key)


def test_pinned_model_visible_but_immutable(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSHE_PRIVATE_QA_PINNED", "1")
    store = EnterpriseStore(tmp_path, "internal", b"t" * 32)
    token = store.bootstrap()["token"]
    url = "http://127.0.0.1:19509/v1"
    with endpoint(store, model_url=url, model="original") as request:
        with pytest.raises(urllib.error.HTTPError) as denied:
            request(
                "/api/model",
                token,
                {"url": "http://127.0.0.1:11434/v1", "model": "other"},
            )
        assert denied.value.code == 403
        assert request("/api/model", token) == {"url": url, "model": "original"}
    assert not (tmp_path / "model-config.aesgcm").exists()


@pytest.mark.parametrize("case", ["existing", "bind", "nonlocal", "port", "no_model"])
def test_pinned_boot_checks_before_initialization(tmp_path, monkeypatch, case):
    key = tmp_path / "new.key"
    data = tmp_path / "store"
    if case == "existing":
        data.mkdir()
        (data / "model-config.aesgcm").write_bytes(b"unreadable")
    monkeypatch.setenv("ANSHE_PRIVATE_QA_PINNED", "1")
    monkeypatch.setenv("ENTERPRISE_MODEL_ID", "" if case == "no_model" else "fixed")
    url = {
        "nonlocal": "http://192.168.1.42:1010/v1",
        "port": "http://127.0.0.1:70000/v1",
    }.get(case, "http://127.0.0.1:19509/v1")
    monkeypatch.setenv("ENTERPRISE_MODEL_URL", url)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "server",
            "--init",
            "--realm",
            "internal",
            "--key-file",
            str(key),
            "--data",
            str(data),
            "--bind",
            "0.0.0.0" if case == "bind" else "127.0.0.1",
        ],
    )
    with pytest.raises(SystemExit) as fail:
        enterprise_server.main()
    assert fail.value.code == 2
    assert not key.exists()


@pytest.fixture
def private_client(tmp_path):
    if os.name != "posix" or not shutil.which("bash"):
        pytest.skip("Mac Bash launcher")
    project = Path(__file__).resolve().parents[1]
    copy = tmp_path / "root with spaces"
    scripts = Path("deploy/enterprise/private5090")
    (copy / scripts).mkdir(parents=True)
    for name in ("client.sh", "env.sh"):
        shutil.copyfile(project / scripts / name, copy / scripts / name)
    (copy / "safety_report").symlink_to(
        project / "safety_report", target_is_directory=True
    )
    runtime = copy / ".venv-openrag/bin/python"
    runtime.parent.mkdir(parents=True)
    # Run the real init path. Capture the exec arguments instead of opening a port.
    runtime.write_text("""#!/bin/bash
if [[ $1 == -m && $* != *--init* ]]; then
    printf '%s\\n' "$ENTERPRISE_MODEL_URL" "$ENTERPRISE_MODEL_ID" "$ENTERPRISE_MODEL_TIMEOUT" "$@"
    exit 0
fi
exec "$TEST_PYTHON" "$@"
""")
    runtime.chmod(0o700)
    cache = copy / ".enterprise/models"
    configure_initial_password(copy / ".enterprise", "example-admin-pass")
    snapshot = cache / "embeddings/models--Qdrant--bge-small-zh-v1.5/snapshots/example"
    rerank = cache / "rerank/bge-v2-m3"
    for f in (
        snapshot / "model_optimized.onnx",
        snapshot / "tokenizer.json",
        rerank / "tokenizer.json",
        rerank / "onnx/model_int8.onnx",
    ):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()

    def run(*args):
        return subprocess.run(
            ["bash", str(copy / scripts / "client.sh"), *args],
            cwd=tmp_path,
            check=False,
            env={**os.environ, "TEST_PYTHON": sys.executable},
            capture_output=True,
            text=True,
            timeout=30,
        )

    return run, copy / ".enterprise"


@pytest.mark.parametrize(
    ("mode", "folder", "model", "endpoint_port", "port"),
    [
        ("5090", "private5090", "qwen2.5:32b", "19509", "8891"),
        ("lite", "private5090-lite", "qwen3:8b", "19508", "8890"),
        ("demo", "qa-local-preview", "gemma4:e2b-it-q4_K_M", "11434", "8892"),
    ],
)
def test_isolated_init_and_foreground(
    private_client, mode, folder, model, endpoint_port, port
):
    run, home = private_client
    base = home / folder
    login = base / "keys/storage.admin.json"
    key = base / "keys/storage.key"
    first = run(mode, "--init-only")
    assert first.returncode == 0, first.stderr
    assert "admin" in first.stdout and str(login) not in first.stdout
    assert ("5090 CPU 轻量版" in first.stdout) == (mode == "lite")
    assert not login.exists() and "example-admin-pass" not in first.stdout + first.stderr
    assert key.stat().st_mode & 0o077 == 0
    raw = key.read_bytes()
    store = EnterpriseStore(base / "data", "internal", raw)
    owner = store.auth(store.login("admin", "example-admin-pass")["token"])
    assert owner["role"] == "superadmin"
    store.set_password(
        owner, owner["id"], "admin", "changed-secret", current_password="example-admin-pass"
    )
    assert run(mode, "--init-only").returncode == 0
    assert key.read_bytes() == raw and not login.exists()
    assert store.login("admin", "changed-secret")["role"] == "superadmin"
    with pytest.raises(Forbidden):
        store.login("admin", "example-admin-pass")
    started = run(mode)
    assert started.returncode == 0, started.stderr
    args = started.stdout.splitlines()
    assert (
        f"http://127.0.0.1:{endpoint_port}/v1" in args
        and model in args
        and "600" in args
    )
    assert args[args.index("--port") + 1] == port
    assert args[args.index("--bind") + 1] == "127.0.0.1"
    saved = base / "data/model-config.aesgcm"
    saved.write_bytes(b"preserve")
    assert run(mode).returncode != 0
    assert saved.read_bytes() == b"preserve" and key.read_bytes() == raw
    assert "--private-password-login" in args and not login.exists()


def test_legacy_admin_converted_once_without_changing_documents(tmp_path):
    key = configured_key(tmp_path)
    oldfile = key.with_suffix(".admin.json")
    store = EnterpriseStore(tmp_path / "library", "internal", b"a" * 32)
    original = store.bootstrap()
    oldfile.write_text(json.dumps(original))
    oldfile.chmod(0o600)
    user = store.auth(original["token"])
    doc = store.ingest(
        user, "sample.txt", b"sample", [{"text": "sample", "locator": "body[0]"}]
    )
    assert prepare_login(store, key, create=False)
    assert not oldfile.exists()
    assert store.document(doc["id"])["name"] == "sample.txt"
    with pytest.raises(Forbidden):
        store.auth(original["token"])
    admin = store.auth(store.login("admin", "example-admin-pass")["token"])
    assert admin["id"] == original["id"]
    store.set_password(
        admin, admin["id"], "newname", "more-secure", current_password="example-admin-pass"
    )
    oldfile.write_text(json.dumps(original))
    oldfile.chmod(0o600)
    assert not prepare_login(store, key, create=False)
    assert store.login("newname", "more-secure")["role"] == "superadmin"
    with pytest.raises(Forbidden):
        store.login("admin", "example-admin-pass")


@pytest.mark.parametrize(
    "issue", ["unknown", "corrupt", "wrong", "symlink", "disabled"]
)
def test_unsuitable_legacy_file_does_not_create_default(tmp_path, issue):
    key = tmp_path / "storage.key"
    oldfile = key.with_suffix(".admin.json")
    store = EnterpriseStore(tmp_path / "library", "internal", b"a" * 32)
    original = store.bootstrap()
    content = dict(original)
    if issue == "unknown":
        content["id"] = "unrelated"
    if issue == "wrong":
        content["token"] = "unrelated"
    if issue == "disabled":
        with store.connect() as c:
            c.execute("UPDATE users SET disabled=1")
    oldfile.write_text(json.dumps(content) if issue != "corrupt" else "bad")
    oldfile.chmod(0o600)
    if issue == "symlink":
        oldfile.rename(tmp_path / "elsewhere")
        oldfile.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        prepare_login(store, key, create=False)
    assert oldfile.exists()
    with store.connect() as c:
        assert not c.execute(
            "SELECT 1 FROM users WHERE username IS NOT NULL"
        ).fetchone()


def test_private_login_only_for_isolated_instances(tmp_path):
    root = tmp_path / ".enterprise"
    for name, port in [("internal", 8890), ("commercial", 8891), ("private5090", 8890)]:
        base = root / name
        with pytest.raises(ValueError):
            check_location(base / "data", base / "keys/storage.key", port)
    with pytest.raises(ValueError):
        prepare_login(
            EnterpriseStore(root / "test", "commercial", b"f" * 32),
            root / "storage.key",
            create=True,
        )


def test_password_only_http_and_mail_change(tmp_path, monkeypatch):
    from safety_report import enterprise_recovery

    store = EnterpriseStore(tmp_path / "library", "internal", b"a" * 32)
    key = configured_key(tmp_path)
    assert prepare_login(store, key, create=True)
    sent = {}
    monkeypatch.setattr(store, "_smtp", lambda: object())

    def collect(settings, email, realm, purpose, code):
        sent[purpose] = code

    monkeypatch.setattr(enterprise_recovery, "send_recovery_email", collect)
    with endpoint(store, private_password_login=True) as call:
        assert call("/api/login-options") == {
            "registration_enabled": False,
            "private_password_login": True,
        }
        original = {"username": "admin", "password": "example-admin-pass"}
        token = call("/api/login", data=original)["token"]
        address = {"email": "fixture@example.test"}
        call(
            "/api/recovery/bind-request",
            token,
            {**address, "current_password": "example-admin-pass"},
        )
        call("/api/recovery/bind-confirm", token, {**address, "code": sent["bind"]})
        call("/api/recovery/change-request", token, address)
        call(
            "/api/recovery/change-confirm",
            token,
            {**address, "code": sent["change"], "password": "new-private-password"},
        )
        with pytest.raises(Forbidden):
            store.auth(token)
        with pytest.raises(urllib.error.HTTPError):
            call("/api/login", data=original)
        assert not prepare_login(store, key, create=False)
        result = call(
            "/api/login", data={**original, "password": "new-private-password"}
        )
        assert result["role"] == "superadmin"


def test_private_client_offline_profile(private_client):
    _, home = private_client
    env_file = home.parent / "deploy/enterprise/private5090/env.sh"
    profile = subprocess.run(
        [
            "bash",
            "-euc",
            'source "$1" demo; exec "$TEST_PYTHON" -',
            "test",
            str(env_file),
        ],
        env={
            **os.environ,
            "TEST_PYTHON": sys.executable,
            "ANSHE_QA_PACK_FIELDS": "1",
            "ANSHE_QA_LINKED_EVIDENCE": "1",
        },
        input="""import os
from pathlib import Path
flags = os.environ
assert flags["ANSHE_QA_ENGINE"] == "open"
for key in ("STRUCTURED_REVIEW", "PLANNER", "ADAPTIVE", "REWRITE", "TABLE_VIEW",
            "COMPACT_PROJECT", "VERIFIED_SUMS", "EXECUTION", "AUTO_ROUTE"):
    assert flags["ANSHE_QA_" + key] == "1"
for key in ("ANSHE_PRIVATE_QA_PINNED", "HF_HUB_OFFLINE", "SAFETY_LOCAL_EMBEDDINGS_ONLY"):
    assert flags[key] == "1"
for key in ("PACK_FIELDS", "LINKED_EVIDENCE", "RERANK_DIR"):
    assert "ANSHE_QA_" + key not in flags
print(Path(flags["ENTERPRISE_MODELS_DIR"]).resolve())
""",
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert Path(profile.stdout.rstrip()) == (home / "models").resolve()


def test_partial_library_and_unknown_mode(private_client):
    run, home = private_client
    assert run("unknown", "--init-only").returncode != 0
    assert run("5090", "--wrong").returncode != 0
    store = home / "private5090"
    assert not store.exists()
    (store / "data").mkdir(parents=True)
    db = store / "data/catalog.sqlite3"
    db.write_bytes(b"unrelated")
    assert run("5090", "--init-only").returncode != 0
    assert db.read_bytes() == b"unrelated" and not (store / "keys").exists()
