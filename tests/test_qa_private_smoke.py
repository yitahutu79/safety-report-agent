import json
import os
import sys
from types import SimpleNamespace

import pytest

from safety_report import provider
from tools import qa_private_smoke as smoke


@pytest.fixture(autouse=True)
def private_only(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "native")
    monkeypatch.delenv("ANSHE_QA_RERANK_DIR", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "https://public.invalid")
    monkeypatch.setenv("LLM_API_KEY", "unwanted-example-key")
    monkeypatch.setenv("SAFETY_LOCAL_EMBEDDINGS_ONLY", "0")
    monkeypatch.setitem(sys.modules, "qdrant_client", None)
    monkeypatch.setattr(
        provider, "request_json", lambda *a, **k: pytest.fail("未拦截模型请求")
    )


@pytest.mark.parametrize(
    "port,model",
    [
        (0, "demo"),
        (65536, "demo"),
        (True, "demo"),
        (11434, ""),
        (11434, "demo:CLOUD"),
        (11434, "http://example.org"),
    ],
)
def test_refuse_invalid_endpoint_before_io(port, model):
    with pytest.raises(smoke.SmokeError):
        smoke.smoke(port, model)


@pytest.mark.parametrize(
    "tag",
    [
        {"name": "other", "size": 42},
        {"name": "demo", "size": 0},
        {"name": "demo", "size": 42, "remote_model": "demo"},
        {"name": "demo", "size": 42, "remote_host": "example.org"},
    ],
)
def test_require_installed_local_weights(monkeypatch, tag):
    def api(config, suffix, **kwargs):
        assert suffix == "/api/tags"
        return {"models": [tag]}

    monkeypatch.setattr(provider, "request_json", api)
    with pytest.raises(smoke.SmokeError):
        smoke.smoke(19509, "demo")


@pytest.mark.parametrize(
    "port,model",
    [(19509, "qwen2.5:32b"), (19508, "qwen3:8b"), (11434, "gemma4:e2b-it-q4_K_M")],
)
def test_temporary_word_through_real_async_handler(
    monkeypatch, capsys, tmp_path, port, model
):
    monkeypatch.setattr(smoke.tempfile, "tempdir", str(tmp_path))
    requests = []

    def api(config, suffix, body=None, **kwargs):
        requests.append(suffix)
        base = f"http://127.0.0.1:{port}"
        assert not kwargs["trust_environment"]
        assert not config.get("api_key")
        if suffix == "/api/tags":
            assert config["base_url"] == base
            return {"models": [{"name": model, "size": 42}]}
        assert config["base_url"] == base + "/v1"
        assert body["model"] == model and body["stream"]
        assert os.environ["SAFETY_LOCAL_EMBEDDINGS_ONLY"] == "1"
        payload = json.loads(body["messages"][1]["content"])
        ref = next(
            row["id"]
            for row in payload["evidence"]
            if "乙区共有37台仪器" in row["text"]
        )
        reply = {
            "paragraphs": [{"text": "乙区共有37台仪器。", "evidence_ids": [ref]}],
            "missing": [],
        }
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(provider, "request_json", api)
    status = smoke.main(["--port", str(port), "--model", model, "--timeout", "10"])
    output = json.loads(capsys.readouterr().out)
    assert status == 0, output
    assert output["grounded"] and output["calls"] == 1 and output["seconds"] > 0
    assert requests == ["/api/tags", "/chat/completions"]
    assert os.environ["SAFETY_LOCAL_EMBEDDINGS_ONLY"] == "0"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "text,locator",
    [
        ("乙区共有61台仪器。", "body[1]"),
        ("乙区共有37台仪器。", "body[0]"),
        ("甲区共有37台仪器。", "body[1]"),
        ("乙区没有37台仪器。", "body[1]"),
    ],
)
def test_mismatch_is_not_a_pass(text, locator):
    answer = {
        "paragraphs": [{"text": text, "evidence_ids": ["doc:1:1"]}],
        "sources": [{"id": "doc:1:1", "source": smoke.FILENAME, "locator": locator}],
        "missing": [],
    }
    with pytest.raises(smoke.SmokeError):
        smoke._verify(answer, "doc")


def test_slow_cold_start_stays_below_server_rate_limit(monkeypatch):
    now = 0
    calls = []

    def pause(delay):
        nonlocal now
        now += delay

    class FakeHTTP:
        def request(self, method, path, *_):
            calls.append(now)
            self.status = 202 if method == "POST" else 200
            self.path = path

        def getresponse(self):
            return self

        def read(self):
            if self.path == "/api/ask":
                return b'{"id": "1"}'
            if self.path == "/api/jobs":
                state = "running" if now < 165 else "completed"
                return json.dumps([{"id": "1", "state": state}])
            return b'{"documents": [{"result": true}]}'

        def close(self):
            pass

    monkeypatch.setattr(
        smoke, "time", SimpleNamespace(monotonic=lambda: now, sleep=pause)
    )
    monkeypatch.setattr(smoke, "HTTPConnection", lambda *a, **kw: FakeHTTP())
    assert smoke._ask(19508, "test", "doc1", 180) == {"result": True}
    assert max(sum(start <= t < start + 60 for t in calls) for start in calls) <= 30


def test_failure_does_not_echo_response(monkeypatch, capsys):
    def unavailable(*args, **kwargs):
        raise ValueError("private-error-body")

    monkeypatch.setattr(provider, "request_json", unavailable)
    assert smoke.main(["--port", "19509", "--model", "demo"]) == 1
    capture = capsys.readouterr()
    assert "private-error-body" not in capture.out + capture.err
    result = json.loads(capture.out)
    assert not result["grounded"] and "seconds" in result and "SSH" in result["reason"]


def test_reader_timeout_never_falls_back_or_prints_error(monkeypatch, capsys):
    calls = []

    def unavailable(config, suffix, *args, **kwargs):
        calls.append((config["base_url"], suffix))
        if suffix == "/api/tags":
            return {"models": [{"name": "demo", "size": 42}]}
        raise provider.ModelRequestTimeout("reader-private-error-body")

    monkeypatch.setattr(provider, "request_json", unavailable)
    assert smoke.main(["--port", "19509", "--model", "demo", "--timeout", "5"]) == 1
    capture = capsys.readouterr()
    assert "reader-private-error-body" not in capture.out + capture.err
    assert "超时" in json.loads(capture.out)["reason"]
    assert calls[0] == ("http://127.0.0.1:19509", "/api/tags")
    assert len(calls) > 1
    assert set(calls[1:]) == {("http://127.0.0.1:19509/v1", "/chat/completions")}
