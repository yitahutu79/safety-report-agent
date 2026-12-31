"""Exercise the loopback relay without opening sockets or loading model weights."""

import io
import json
import sys
import threading
from email.message import Message
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.enterprise.private5090 import worker
from safety_report import qa_openrag, qa_refine


class Client:
    def __init__(self, raw):
        self.rfile = io.BytesIO(raw)
        self.out = bytearray()

    def makefile(self, *args):
        return self.rfile

    def settimeout(self, timeout):
        pass

    def sendall(self, buf):
        self.out.extend(buf)


class Response(io.BytesIO):
    def __init__(self, body, status=200, content="application/json"):
        super().__init__(body if isinstance(body, bytes) else worker.encoded(body))
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content


@pytest.fixture
def server():
    return SimpleNamespace(slot=threading.Lock(), metrics=worker.Metrics())


@pytest.fixture(autouse=True)
def connection(monkeypatch):
    """Even a failed assertion must never contact a local Ollama daemon."""
    factory = Mock(side_effect=AssertionError("unexpected backend call"))
    monkeypatch.setattr(worker.http.client, "HTTPConnection", factory)
    return factory


def respond(connection, *responses):
    connection.side_effect = None
    connection.return_value.getresponse.side_effect = responses


def call(server, path, data=None, headers=None):
    raw = b"" if data is None else data if isinstance(data, bytes) else worker.encoded(data)
    method = "GET" if data is None else "POST"
    if headers is None:
        headers = f"Content-Length: {len(raw)}"
    msg = f"{method} {path} HTTP/1.0\r\nContent-Type: application/json\r\n{headers}\r\n\r\n"
    client = Client(msg.encode() + raw)
    worker.Handler(client, ("127.0.0.1", 1234), server)
    head, body = bytes(client.out).split(b"\r\n\r\n", 1)
    status = int(head.split()[1])
    return status, body if b"text/event-stream" in head else json.loads(body)


def chat(**extra):
    return {"model": worker.ALIAS, "messages": [{"role": "user", "content": "示例题"}], **extra}


def answer(model):
    return {"model": model, "choices": [{"message": {"content": "示例答案"}}]}


def test_fixed_loopback_and_restricted_api(server, monkeypatch, connection):
    init = Mock(return_value=None)
    monkeypatch.setattr(worker.ThreadingHTTPServer, "__init__", init)
    worker.Worker()
    init.assert_called_once_with(("127.0.0.1", 19510), worker.Handler)
    for path in ("/api/tags", "/api/ps", "/v1/models", "/v1/chat/completions?other"):
        assert call(server, path)[0] == 404
        assert call(server, path, {})[0] == 404
    assert call(server, worker.CHAT, chat(model="foreign"))[0] == 400
    assert call(server, worker.CHAT, chat(messages=[{"role": "tool", "content": "x"}]))[0] == 400
    fmt = {"type": "json_schema", "json_schema": {"schema": {"$ref": "file:///a"}}}
    assert call(server, worker.CHAT, chat(response_format=fmt))[0] == 400
    connection.assert_not_called()


@pytest.mark.parametrize("header,status", [
    ("", 400),
    ("Content-Length: -1", 400),
    ("Content-Length: 2\r\nContent-Length: 2", 400),
    ("Content-Length: 2\r\nTransfer-Encoding: chunked", 400),
    ("Content-Length: 3", 400),
    (f"Content-Length: {worker.MAX_INPUT + 1}", 413),
])
def test_body_limits(server, header, status):
    assert call(server, worker.CHAT, b"{}", header)[0] == status
    assert not server.slot.locked()


def test_busy_does_not_queue_and_health_stays_available(server):
    with server.slot:
        assert call(server, worker.CHAT, chat())[0] == 429
        assert call(server, "/v1/rerank", {})[0] == 429
        assert call(server, "/health")[0] == 200


@pytest.mark.parametrize("backend,mode,resident,memory,gpu,expected", [
    (worker.MAIN, "cpu", None, 25, False, True),
    (worker.MAIN, "cpu", None, 24, False, False),
    (worker.MAIN, "cpu", "cpu", 2, False, True),
    (worker.MAIN, "gpu", None, 8, True, True),
    (worker.MAIN, "gpu", "gpu", 8, False, True),
    (worker.MAIN, "gpu", None, 32, False, False),
    (worker.LITE, "cpu", None, 12, False, True),
    (worker.LITE, "cpu", None, 11, False, False),
    (worker.LITE, "gpu", None, 32, True, False),
    (worker.MAIN, "waiting", None, 32, True, False),
])
def test_capacity_policy(monkeypatch, tmp_path, backend, mode, resident, memory, gpu, expected):
    (tmp_path / backend.folder).mkdir()
    (tmp_path / backend.folder / "mode").write_text(mode)
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "model_list", lambda *args: [{}])
    monkeypatch.setattr(worker, "resident_device", lambda b: resident)
    monkeypatch.setattr(worker, "gpu_available", lambda: gpu)
    monkeypatch.setattr(worker, "free_kib", lambda: memory * 1024**2)
    assert worker.ready(backend) is expected


@pytest.mark.parametrize("free, busy, available", [(25000, [], True), (24999, [], False), (30000, [1], False)])
def test_nvml_cold_start_respects_other_jobs(monkeypatch, free, busy, available):
    nvml = Mock()
    nvml.nvmlDeviceGetMemoryInfo.return_value.free = free * 1024**2
    nvml.nvmlDeviceGetComputeRunningProcesses.return_value = busy
    monkeypatch.setitem(sys.modules, "pynvml", nvml)
    assert worker.gpu_available() is available
    nvml.nvmlDeviceGetHandleByIndex.assert_called_once_with(0)
    nvml.nvmlShutdown.assert_called_once_with()


def test_low_memory_fallback_checks_versions_and_uses_local_cpu(tmp_path, server, connection, monkeypatch):
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "free_kib", lambda: 15 * 1024**2)
    rows = []
    for backend in (worker.MAIN, worker.LITE):
        (tmp_path / backend.folder).mkdir()
        (tmp_path / backend.folder / "mode").write_text("cpu")
        rows.append({"name": backend.name, "digest": backend.digest})
    respond(connection, Response({"models": rows[:1]}), Response({"models": []}),
            Response({"models": rows[1:]}), Response({"models": []}),
            Response(answer(worker.LITE.name)), Response({"models": [dict(rows[1], size_vram=0)]}))
    fmt = {"type": "json_schema", "json_schema": {"name": "qa", "schema": {"type": "object"}}}
    data = chat(response_format=fmt, max_tokens=640, base_url="ignored", tools=["ignored"])
    assert call(server, worker.CHAT, data) == (200, answer(worker.LITE.name))
    assert [c.args for c in connection.call_args_list] == [
        ("127.0.0.1", port) for port in (19509, 19509, 19508, 19508, 19508, 19508)
    ]
    calls = connection.return_value.request.call_args_list
    post, = [c for c in calls if c.args[0] == "POST"]
    assert post.args[1] == "/v1/chat/completions"
    body = json.loads(post.args[2])
    assert body["model"] == worker.LITE.name and body["max_tokens"] == 640
    assert "tools" not in body and "base_url" not in body
    assert body["response_format"] == fmt
    status, health = call(server, "/health")
    assert status == 200 and health["success"]["chat"] == 1
    assert health["last_chat"] == {"device": "cpu", "model": worker.LITE.name}
    assert health["by_model"][worker.LITE.name] == health["by_device"]["cpu"] == 1
    assert "示例" not in str(health)


@pytest.mark.parametrize("bad", [{"digest": "other"}, {"remote_model": "other"}, {"remote_host": "other"}])
def test_mismatched_model_is_rejected(connection, bad):
    row = dict({"name": worker.MAIN.name, "digest": worker.MAIN.digest}, **bad)
    respond(connection, Response({"models": [row]}))
    with pytest.raises(ValueError):
        worker.model_list(worker.MAIN, "/api/tags")


def test_explicit_id_cannot_be_substituted(server, connection, monkeypatch):
    monkeypatch.setattr(worker, "ready", lambda backend: backend == worker.LITE)
    assert call(server, worker.CHAT, chat(model=worker.MAIN.name))[0] == 503
    connection.assert_not_called()


@pytest.mark.parametrize("timeout", [False, True])
def test_alias_can_retry_before_output(server, monkeypatch, connection, timeout):
    def ready(backend):
        if backend == worker.MAIN and timeout:
            raise TimeoutError
        return True

    monkeypatch.setattr(worker, "ready", ready)
    monkeypatch.setattr(worker, "resident_device", lambda b: "cpu")
    responses = [] if timeout else [Response({"error": "internal detail"}, 500)]
    respond(connection, *responses, Response(answer(worker.LITE.name)))
    assert call(server, worker.CHAT, chat()) == (200, answer(worker.LITE.name))
    assert connection.call_args.args == ("127.0.0.1", 19508)


@pytest.mark.parametrize("complete", [False, True])
def test_stream_is_never_retried_after_first_chunk(server, monkeypatch, connection, complete):
    monkeypatch.setattr(worker, "ready", lambda b: True)
    monkeypatch.setattr(worker, "resident_device", lambda b: "gpu")
    events = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
    if complete:
        events += b'data: {"choices":[],"usage":{"total_tokens":5}}\n\ndata: [DONE]\n\n'
    respond(connection, Response(events, content="text/event-stream; charset=utf-8"))
    status, raw = call(server, worker.CHAT, chat(stream=True, stream_options={"include_usage": True}))
    assert status == 200 and worker.MAIN.name.encode() in raw
    assert raw.endswith(b"data: [DONE]\n\n")
    assert (b'"error"' in raw and b'"finish_reason":"length"' in raw) is not complete
    assert connection.call_count == 1
    health = call(server, "/health")[1]
    assert health["success"]["chat"] == health["by_device"]["gpu"] == int(complete)


@pytest.mark.parametrize("complete", [False, True])
def test_qa_planner_receives_only_complete_stream(server, monkeypatch, connection, complete):
    from safety_report import enterprise_server, provider

    monkeypatch.setattr(worker, "ready", lambda b: True)
    monkeypatch.setattr(worker, "resident_device", lambda b: "gpu")
    result = {"action": "answer", "fields": ["F1"], "steps": []}
    chunk = {"choices": [{"delta": {"content": json.dumps(result)}}]}
    events = b"data: " + worker.encoded(chunk) + b"\n\n"
    if complete:
        events += b"data: [DONE]\n\n"
    respond(connection, Response(events, content="text/event-stream"))

    def relay(request, timeout):
        status, raw = call(server, worker.CHAT, request.data)
        assert status == 200
        return Response(raw, content="text/event-stream")

    opener = SimpleNamespace(open=relay)
    monkeypatch.setattr(provider.urllib.request, "build_opener", lambda *args: opener)
    reader = enterprise_server.local_completion("http://127.0.0.1:19435/v1", worker.ALIAS)
    args = ("请勾选字段", {"question": "设备数量是多少？"}, {"qa_plan_cells": 1})
    if complete:
        assert reader(*args, cancel_event=threading.Event()) == result
    else:
        with pytest.raises(ValueError, match="流式输出"):
            reader(*args, cancel_event=threading.Event())
    body = json.loads(connection.return_value.request.call_args.args[2])
    assert body["response_format"]["type"] == "json_schema"
    assert body["stream"] and body["max_tokens"] == 640


def test_cpu_rerank_and_fusion(server, monkeypatch, tmp_path):
    monkeypatch.setattr(qa_openrag, "model_dir", lambda: tmp_path)
    predict = Mock(return_value=[2.5, -1])
    monkeypatch.setattr(qa_refine, "_predict", predict)
    data = {"query": "单位", "passages": ["米", "时间"], "path": "ignored"}
    assert call(server, "/v1/rerank", data) == (200, {"scores": [2.5, -1]})
    predict.assert_called_once_with(str(tmp_path), "单位", ["米", "时间"])
    predict.return_value = [float("nan"), 1]
    assert call(server, "/v1/rerank", data)[0] == 502
    join = Mock(side_effect=lambda first, second, extra, limit: first[:limit])
    monkeypatch.setattr(qa_openrag, "join_candidates", join)
    ranks = [[f"c{i}" for i in range(180)]] * 5
    assert call(server, "/v1/fuse", {"ranks": ranks, "limit": 24}) == (200, {"ids": ranks[0][:24]})
    assert join.call_args.args[0][0] == {"id": "c0"}
    assert call(server, "/health")[1]["success"] == {"chat": 0, "rerank": 1, "fuse": 1}


def test_input_bounds(server):
    for ranks in ([["c1"]] * 9, [[1]], [["c1"] * 257]):
        assert call(server, "/v1/fuse", {"ranks": ranks, "limit": 1})[0] == 400
    for passages in ([], ["x"] * 65, ["x" * 4097]):
        assert call(server, "/v1/rerank", {"query": "x", "passages": passages})[0] == 400
