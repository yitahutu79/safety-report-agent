"""Synthetic workspaces only. No production accounts or live model calls."""

from email.message import Message
from io import BytesIO
import json
import sys
import threading
from types import SimpleNamespace
import urllib.request

import pytest
from test_platform_gateway import admin_token, gateway, login, request
from safety_report import deployed_qa, enterprise_server, knowledge_qa, provider, settings
from safety_report.platform_server import Platform, PlatformHTTPServer, make_handler


URL = "http://127.0.0.1:19435/v1"
MODEL = "anshe-private"


@pytest.fixture
def deployment(monkeypatch):
    monkeypatch.setenv("ANSHE_DEPLOYED_QA", "1")
    monkeypatch.delenv("ANSHE_PRIVATE_QA_PINNED", raising=False)
    for name in ("LLM_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.setenv(name, "dummy-not-for-relay")
    monkeypatch.setenv("LLM_BASE_URL", "https://other.invalid")
    monkeypatch.setenv("LLM_MODEL", "old")
    monkeypatch.setenv("ENTERPRISE_MODEL_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("ENTERPRISE_MODEL_ID", "old")
    monkeypatch.setenv("ENTERPRISE_MODEL_TIMEOUT", "20")


@pytest.fixture(params=["internal", "commercial"])
def single_realm(request, deployment, tmp_path):
    platform = Platform(home=tmp_path / "enterprise", legacy_data=tmp_path / "reports", realm=request.param)
    with PlatformHTTPServer(("127.0.0.1", 0), make_handler(platform)) as server:
        platform.base_url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield platform, server.server_port
        finally:
            server.shutdown()
            thread.join()
            platform.close()


def test_gateway_uses_managed_settings_in_both_children(single_realm, monkeypatch):
    platform, port = single_realm
    realm = platform.runtime_mode
    uid = platform.owners[realm]
    saved = platform.stores[realm].root / "model-config.aesgcm"
    saved.write_bytes(b"untouched")
    previous = platform.workspace(realm, uid) / "settings.json"
    previous.parent.mkdir(exist_ok=True, parents=True)
    previous.write_bytes(b"untouched")
    spawn = platform.spawn

    def start(cmd, env):
        assert env["LLM_BASE_URL"] == env["ENTERPRISE_MODEL_URL"] == URL
        assert env["LLM_MODEL"] == env["ENTERPRISE_MODEL_ID"] == MODEL
        assert env["ENTERPRISE_MODEL_TIMEOUT"] == "600"
        assert not {"LLM_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"}.intersection(env)
        assert "--private-password-login" not in cmd
        return spawn([sys.executable, *cmd[1:]], env)

    monkeypatch.setattr(platform, "spawn", start)
    cookie = {"Cookie": login(port, realm, admin_token(platform, realm))}
    platform.library(realm)
    platform.worker({"realm": realm, "user": {"id": uid}})
    endpoint = "/workspace/library/api/model"
    status, _, config = request(port, "GET", endpoint, **cookie)
    assert status == 200 and config == {"url": URL, "model": MODEL}
    status, _, public = request(port, "GET", "/api/settings", **cookie)
    assert status == 200 and public["default_model_id"] == "environment"
    model, = public["models"]
    assert model["private_qa"] and model["base_url"] == URL and model["model"] == MODEL
    assert "api_key" not in model and not model["key_saved"]
    for path in (endpoint, "/api/settings/model", "/api/settings/models", "/api/settings/test"):
        assert request(port, "POST", path, "{}", **cookie)[0] == 403
    assert saved.read_bytes() == previous.read_bytes() == b"untouched"


@pytest.mark.parametrize("realm", ["internal", "commercial"])
def test_other_users_do_not_require_saved_model_files(deployment, gateway, monkeypatch, realm):
    platform, _ = gateway
    env = {}
    monkeypatch.setattr(platform, "spawn", lambda cmd, child: env.update(child))
    monkeypatch.setattr(platform, "wait_ready", lambda *args: None)
    platform.worker({"realm": realm, "user": {"id": "a" * 32}})
    assert env["LLM_BASE_URL"] == URL and env["LLM_MODEL"] == MODEL
    assert "LLM_API_KEY" not in env


def test_settings_ignore_previous_environment_and_restore_when_disabled(deployment, tmp_path, monkeypatch):
    old = {"id": "environment", "base_url": "http://127.0.0.1:9999/v1", "model": "old"}
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"models": [old], "default_model_id": old["id"]}))
    assert settings.resolve_qa(tmp_path, "environment")["model"] == MODEL
    assert provider.environment_config() == deployed_qa.model_config()
    with pytest.raises(ValueError, match="统一指定"):
        settings.save_model(tmp_path, old)
    with pytest.raises(ValueError):
        settings.resolve_qa(tmp_path, "stale")
    monkeypatch.delenv("ANSHE_DEPLOYED_QA")
    assert settings.resolve_qa(tmp_path)["model"] == "old"


def test_project_and_library_transport(deployment, tmp_path, monkeypatch):
    called = []

    def send(req, timeout):
        assert req.full_url == URL + "/chat/completions"
        assert not req.has_header("Authorization") and timeout == 600
        body = json.loads(req.data)
        assert body["model"] == MODEL and body["stream"]
        payload = json.loads(body["messages"][1]["content"])
        ident = payload["evidence"][0]["id"]
        called.append(ident)
        answer = {"paragraphs": [{"text": "设备为储罐。", "evidence_ids": [ident]}], "missing": []}
        message = {"content": json.dumps(answer)}
        response = BytesIO(json.dumps({"choices": [{"message": message}]}).encode())
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        return response

    def opener(*handlers):
        assert any(isinstance(h, urllib.request.ProxyHandler) and h.proxies == {} for h in handlers)
        return SimpleNamespace(open=send)

    monkeypatch.setattr(urllib.request, "build_opener", opener)
    question = "有哪些设备？"
    evidence = [{"id": "sample", "source": "示例.txt", "locator": "第1段", "text": "设备为储罐。"}]
    event = threading.Event()
    model = settings.resolve_qa(tmp_path, "environment")
    project = knowledge_qa.answer_question(question, evidence, model, cancel_event=event)
    reader = enterprise_server._service_reader("http://127.0.0.1:9999/v1", "old")
    library = reader("请回答", {"question": question, "evidence": evidence}, {}, cancel_event=event)
    assert called == ["sample", "E1"]
    assert project["paragraphs"][0]["evidence_ids"] == library["paragraphs"][0]["evidence_ids"] == ["sample"]


def test_reject_unmanaged_requests_before_connecting(deployment, monkeypatch):
    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: pytest.fail("unexpected connection"))
    model = deployed_qa.model_config()
    for change in ({"base_url": "http://127.0.0.1:9999"}, {"model": "old"}, {"api_key": "dummy"}):
        with pytest.raises(ValueError, match="统一指定"):
            provider.complete_json("", {}, {**model, **change})
    with pytest.raises(ValueError, match="统一指定"):
        provider.request_json(model, "/chat/completions", {"model": "old"})


def test_stream_error_discards_even_complete_json(deployment, monkeypatch):
    def send(req, timeout):
        delta = {"content": json.dumps({"paragraphs": [], "missing": ["不应保留"]})}
        events = [{"choices": [{"delta": delta}]}, {"error": {"message": "interrupted"}}]
        response = BytesIO(("".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n").encode())
        response.headers = Message()
        response.headers["Content-Type"] = "text/event-stream"
        return response

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: SimpleNamespace(open=send))
    event = threading.Event()
    reader = enterprise_server._service_reader(URL, MODEL)
    for complete in (reader, provider.complete_json):
        with pytest.raises(ValueError, match="流式输出中返回错误"):
            complete("请回答", {"question": "设备类型？"}, deployed_qa.model_config(), cancel_event=event)


@pytest.mark.parametrize("args", [["--private-password-login"], ["--bind", "0.0.0.0"]])
def test_deployment_excludes_standalone_login_and_external_listener(deployment, tmp_path, monkeypatch, args):
    key = tmp_path / "new.key"
    monkeypatch.setattr(sys, "argv", [
        "enterprise_server", "--init", "--realm", "internal", "--key-file", str(key),
        "--data", str(tmp_path / "store"), *args,
    ])
    with pytest.raises(SystemExit) as fail:
        enterprise_server.main()
    assert fail.value.code == 2 and not key.exists()
