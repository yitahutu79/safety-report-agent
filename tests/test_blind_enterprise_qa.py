"""A blind run gets only questions and pinned documents inside its sample tree."""

import hashlib
import json

import pytest

from tools.blind_enterprise_qa import _model_url, run, validate


def test_validate_blind_inputs(tmp_path):
    sample = tmp_path / "sample"
    sample.mkdir()
    document = sample / "source.txt"
    document.write_bytes(b"file")
    docs = [{"file": document.name, "sha256": hashlib.sha256(b"file").hexdigest()}]
    q = {"id": "A01", "question": "内容是什么？"}
    assert validate(sample, docs, [q]) == [document]
    for bad in (
        [{**q, "facts": ["key"]}],
        [q, {**q, "id": "a01"}],
        [{**q, "id": "../A"}],
        [],
    ):
        with pytest.raises(ValueError):
            validate(sample, docs, bad)
    with pytest.raises(ValueError):
        validate(sample, [{**docs[0], "file": "../source.txt"}], [q])


@pytest.mark.parametrize("port", [-1, 0, 65536, 1.0, True, "1@other.example"])
def test_reject_invalid_local_port(port):
    with pytest.raises(ValueError):
        _model_url(port)


@pytest.mark.parametrize("port", [None, 19491])
def test_blind_run_records_local_port_and_failed_inference(tmp_path, monkeypatch, port):
    from safety_report import enterprise_qa, enterprise_server, enterprise_store
    from safety_report.provider import CALL_STATS

    urls = []

    def provider(url, model, *, timeout):
        urls.append((url, model, timeout))

        def fail(*args):
            CALL_STATS.get().append(
                {"prompt_tokens": 88, "total_tokens": None, "extra": "private error detail"}
            )
            raise TimeoutError("private error detail")

        return fail

    def ask(question, hits, config, *, complete, **kwargs):
        return complete("test", {"question": question, "evidence": hits}, config)

    monkeypatch.setattr(enterprise_server, "local_completion", provider)
    loaded = tmp_path / "snapshot" / "safety_report"
    loaded.mkdir(parents=True)
    code = loaded / "enterprise_qa.py"
    code.write_bytes(b"# isolated test copy")
    monkeypatch.setattr(enterprise_qa, "__file__", str(code))
    monkeypatch.setattr(enterprise_qa, "answer_question", ask)
    monkeypatch.setattr("tools.blind_enterprise_qa._ingest", lambda *args: None)
    monkeypatch.setattr(
        enterprise_store.EnterpriseStore,
        "search",
        lambda *args, **kwargs: {"mode": "hybrid", "results": []},
    )
    (tmp_path / "test.txt").write_bytes(b"test")
    output = tmp_path / "answers"
    parent = CALL_STATS.get()
    run(
        tmp_path,
        [{"file": "test.txt", "sha256": hashlib.sha256(b"test").hexdigest()}],
        [{"id": "A1", "question": "内容是什么？"}],
        output,
        "test-model",
        **({} if port is None else {"port": port, "model_timeout": 300}),
    )
    expected = port or 11434
    limit = 120 if port is None else 300
    assert urls == [(f"http://127.0.0.1:{expected}/v1", "test-model", limit)]
    assert json.loads((output / "plan.json").read_bytes())["model_timeout"] == limit
    assert json.loads((output / "plan.json").read_bytes())["local_port"] == expected
    assert json.loads((output / "plan.json").read_bytes())["code_sha256"] == {
        code.name: hashlib.sha256(code.read_bytes()).hexdigest()
    }
    data = (output / "case-0001.json").read_bytes()
    assert b"private error detail" not in data
    case = json.loads(data)
    assert case["answer"] == {"error": "TimeoutError"}
    assert case["attempts"][0]["error"] == "TimeoutError"
    assert case["attempts"][0]["usage"] == [{"prompt_tokens": 88}]
    assert CALL_STATS.get() is parent
    assert case["attempts"][0]["seconds"] >= 0
    assert json.loads((output / "hashes.json").read_bytes()) == {
        "case-0001.json": hashlib.sha256(data).hexdigest()
    }


@pytest.mark.parametrize("value", [None, 0, -1, 901, True, "300", 20.1])
def test_reader_rejects_invalid_timeout(value):
    from safety_report.enterprise_server import local_completion

    with pytest.raises(ValueError, match="时限"):
        local_completion("http://127.0.0.1:11434/v1", "demo", timeout=value)


def test_cpu_deadline_is_scoped_to_one_reader(monkeypatch):
    from safety_report import provider
    from safety_report.enterprise_server import local_completion

    calls = []

    def request(config, path, body, *, timeout, **kwargs):
        calls.append((timeout, kwargs["trust_environment"]))
        return {"choices": [{"message": {"content": '{"paragraphs":[],"missing":[]}'}}]}

    monkeypatch.setattr(provider, "request_json", request)
    normal = local_completion("http://127.0.0.1:11434/v1", "demo")
    cpu = local_completion("http://127.0.0.1:19491/v1", "demo", timeout=300)
    for call in [normal, cpu, normal]:
        call("test", {"evidence": [], "question": "test"}, {})
    assert calls == [(120, False), (300, False), (120, False)]


@pytest.mark.parametrize("wrapped", [True, False])
def test_transport_timeout_is_distinct_from_other_connection_failures(monkeypatch, wrapped):
    import urllib.error
    import urllib.request

    from safety_report.provider import ModelRequestTimeout, request_json

    def request_with(error):
        def fail(*args, **kwargs):
            raise urllib.error.URLError(error) if wrapped else error

        monkeypatch.setattr(urllib.request.OpenerDirector, "open", fail)
        request_json({"base_url": "http://127.0.0.1:11434"}, "/models")

    with pytest.raises(ModelRequestTimeout, match="超时"):
        request_with(TimeoutError("private"))
    if wrapped:
        with pytest.raises(ValueError, match="连接失败") as failure:
            request_with(ConnectionRefusedError("private"))
        assert not isinstance(failure.value, ModelRequestTimeout)


def test_structured_output_cut_off_has_its_own_error(monkeypatch):
    from safety_report import provider
    from safety_report.enterprise_server import local_completion

    def truncated(*args, **kwargs):
        return {"choices": [{"finish_reason": "length"}]}

    monkeypatch.setattr(provider, "request_json", truncated)
    with pytest.raises(provider.ModelOutputTruncated):
        local_completion("http://127.0.0.1:11434/v1", "demo")("test", {"evidence": []}, {})


def test_cpu_service_timeout_is_opt_in_and_does_not_override_tool(monkeypatch):
    from safety_report import enterprise_server, provider

    seen = []

    def record(*args, **kwargs):
        seen.append(kwargs["timeout"])
        return {"choices": [{"message": {"content": '{"paragraphs":[],"missing":[]}'}}]}

    monkeypatch.setattr(provider, "request_json", record)
    url = "http://127.0.0.1:19491/v1"
    monkeypatch.delenv("ENTERPRISE_MODEL_TIMEOUT", raising=False)
    normal = enterprise_server._service_reader(url, "test")
    monkeypatch.setenv("ENTERPRISE_MODEL_TIMEOUT", "300")
    service = enterprise_server._service_reader(url, "test")
    tool = enterprise_server.local_completion(url, "test", timeout=180)
    for reader in [normal, service, tool]:
        reader("test", {"evidence": []}, {})
    assert seen == [120, 300, 180]
    for value in ["0", "1s", "901", "-100", "120.1"]:
        monkeypatch.setenv("ENTERPRISE_MODEL_TIMEOUT", value)
        with pytest.raises(ValueError, match="ENTERPRISE_MODEL_TIMEOUT"):
            enterprise_server._service_reader(url, "test")
