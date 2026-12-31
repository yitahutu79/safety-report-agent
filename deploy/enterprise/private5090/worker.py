"""Loopback-only 5090 inference worker, run with python -m deploy.enterprise.private5090.worker."""

import http.client
import json
import math
import os
import socket
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = 19510
ROOT = Path.home() / "safety-qa-5090"
ALIAS = "anshe-private"
MAX_INPUT = 2 * 1024 * 1024
MAX_OUTPUT = 8_000_000
DEADLINE = 600
CHAT = "/v1/chat/completions"
BACKEND_ERRORS = (OSError, KeyError, TypeError, ValueError, http.client.HTTPException)


@dataclass(frozen=True)
class Backend:
    name: str
    port: int
    folder: str
    gib: int
    digest: str


MAIN = Backend(
    "qwen2.5:32b", 19509, "company", 25,
    "9f13ba1299afea09d9a956fc6a85becc99115a6d596fae201a5487a03bdc4368",
)
LITE = Backend(
    "qwen3:8b", 19508, "company-lite", 12,
    "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
)


class BadRequest(Exception):
    pass


def require(condition):
    if not condition:
        raise BadRequest


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def model_list(backend, path):
    with closing(http.client.HTTPConnection(HOST, backend.port, timeout=3)) as conn:
        conn.request("GET", path)
        with conn.getresponse() as response:
            if response.status != 200:
                raise OSError
            rows = json.loads(response.read(65536))["models"]
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError
    for row in rows:
        if (not isinstance(row, dict) or row["name"] != backend.name or row["digest"] != backend.digest
                or row.get("remote_host") or row.get("remote_model")):
            raise ValueError
    return rows


def gpu_available():
    """Cold-start policy matches host.sh. Never start or stop a driver or daemon."""
    try:
        import pynvml

        pynvml.nvmlInit()
        try:
            dev = pynvml.nvmlDeviceGetHandleByIndex(0)
            return (pynvml.nvmlDeviceGetMemoryInfo(dev).free >= 25000 * 1024**2
                    and not pynvml.nvmlDeviceGetComputeRunningProcesses(dev))
        finally:
            pynvml.nvmlShutdown()
    except Exception:
        return False


def free_kib():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1])
    return 0


def resident_device(backend):
    rows = model_list(backend, "/api/ps")
    if rows:
        vram = rows[0]["size_vram"]
        if type(vram) is not int or vram < 0:
            raise ValueError
        return "gpu" if vram else "cpu"
    return None


def ready(backend):
    mode = (ROOT / backend.folder / "mode").read_text().strip()
    if mode not in ("gpu", "cpu") or (mode == "gpu" and backend == LITE):
        return False
    if not model_list(backend, "/api/tags"):
        return False
    if resident_device(backend):
        return True
    if mode == "gpu":
        return gpu_available()
    return free_kib() >= backend.gib * 1024**2


def check_schema(value, depth=0):
    require(depth <= 32)
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("$ref", "$dynamicRef", "$recursiveRef"):
                require(isinstance(item, str) and item.startswith("#"))
            check_schema(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            check_schema(item, depth + 1)


def chat_payload(data):
    require(data.get("model") in (ALIAS, MAIN.name, LITE.name))
    messages = data.get("messages")
    require(isinstance(messages, list) and 1 <= len(messages) <= 64)
    for row in messages:
        require(isinstance(row, dict) and set(row) == {"role", "content"}
                and row["role"] in ("system", "user", "assistant")
                and isinstance(row["content"], str))
    stream = data.get("stream", False)
    tokens = data.get("max_tokens", 2500)
    temp = data.get("temperature", 0.1)
    require(isinstance(stream, bool) and type(tokens) is int and tokens > 0)
    require(type(temp) in (float, int) and 0 <= temp <= 2)
    payload = {
        "messages": messages, "stream": stream, "max_tokens": min(8192, tokens),
        "temperature": temp, "think": False, "reasoning_effort": "none",
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if "response_format" in data:
        fmt = data["response_format"]
        require(isinstance(fmt, dict) and fmt.get("type") in ("json_schema", "json_object", "text"))
        if fmt["type"] == "json_schema":
            schema = fmt.get("json_schema")
            require(isinstance(schema, dict) and isinstance(schema.get("schema"), dict))
            check_schema(schema["schema"])
            payload["response_format"] = {"type": "json_schema", "json_schema": schema}
        else:
            payload["response_format"] = {"type": fmt["type"]}
    if stream and data.get("stream_options") == {"include_usage": True}:
        payload["stream_options"] = {"include_usage": True}
    return payload


def rerank(data):
    query, passages = data.get("query"), data.get("passages")
    require(isinstance(query, str) and 0 < len(query) <= 2048)
    require(isinstance(passages, list) and 0 < len(passages) <= 64
            and all(isinstance(p, str) and len(p) <= 4096 for p in passages))
    from safety_report.qa_openrag import model_dir
    from safety_report.qa_refine import _predict

    scores = _predict(str(model_dir()), query, passages)
    if len(scores) != len(passages) or not all(map(math.isfinite, scores)):
        raise ValueError
    return {"scores": scores}


def fuse(data):
    ranks, limit = data.get("ranks"), data.get("limit")
    require(type(limit) is int and 1 <= limit <= 128)
    require(isinstance(ranks, list) and 1 <= len(ranks) <= 8)
    rows = []
    for rank in ranks:
        require(isinstance(rank, list) and len(rank) <= 256
                and all(isinstance(uid, str) and 1 <= len(uid) <= 192 for uid in rank))
        rows.append([{"id": uid} for uid in rank])
    from safety_report.qa_openrag import join_candidates

    rows.append([])
    joined = join_candidates(rows[0], rows[1], rows[2:], limit)
    return {"ids": [row["id"] for row in joined]}


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.success = {"chat": 0, "rerank": 0, "fuse": 0}
        self.by_model = {MAIN.name: 0, LITE.name: 0}
        self.by_device = {"cpu": 0, "gpu": 0, "unknown": 0}
        self.last_chat = None

    def record(self, operation, backend=None):
        if backend:
            try:
                device = resident_device(backend) or "unknown"
            except BACKEND_ERRORS:
                device = "unknown"
        with self.lock:
            self.success[operation] += 1
            if backend:
                self.by_model[backend.name] += 1
                self.by_device[device] += 1
                self.last_chat = {"model": backend.name, "device": device}

    def snapshot(self):
        with self.lock:
            return {"ok": True, "success": self.success.copy(), "by_model": self.by_model.copy(),
                    "by_device": self.by_device.copy(), "last_chat": self.last_chat}


class Handler(BaseHTTPRequestHandler):
    timeout = 15
    started = False

    def log_message(self, *args):
        pass

    def headers_for(self, status, content_type, length=None):
        self.started = True
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def reply(self, value, status=200):
        raw = encoded(value)
        self.headers_for(status, "application/json", len(raw))
        self.wfile.write(raw)

    def send_error(self, code, *args, **kwargs):
        if not self.started:
            self.reply({"error": {"code": code}}, code)

    def do_GET(self):
        if self.path == "/health":
            self.reply(self.server.metrics.snapshot())
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path not in (CHAT, "/v1/rerank", "/v1/fuse"):
            return self.send_error(404)
        if not self.server.slot.acquire(blocking=False):
            return self.send_error(429)
        try:
            lengths = self.headers.get_all("Content-Length", [])
            require(len(lengths) == 1 and not self.headers.get_all("Transfer-Encoding"))
            require(self.headers.get_content_type() == "application/json")
            require(lengths[0].isascii() and lengths[0].isdigit() and len(lengths[0]) <= 10)
            length = int(lengths[0])
            if not 0 < length <= MAX_INPUT:
                return self.send_error(413)
            body = self.rfile.read(length)
            require(len(body) == length)
            try:
                data = json.loads(body)
                require(isinstance(data, dict))
            except (ValueError, RecursionError) as exc:
                raise BadRequest from exc
            if self.path == CHAT:
                self.chat(data)
            else:
                operation = "fuse" if self.path == "/v1/fuse" else "rerank"
                self.reply(fuse(data) if operation == "fuse" else rerank(data))
                self.server.metrics.record(operation)
        except BadRequest:
            self.send_error(400)
        except TimeoutError:
            self.send_error(504)
        except Exception:
            self.send_error(502)
        finally:
            self.server.slot.release()

    def chat(self, data):
        payload = chat_payload(data)
        deadline = time.monotonic() + DEADLINE
        for backend in (MAIN, LITE):
            if data["model"] not in (ALIAS, backend.name):
                continue
            try:
                if not ready(backend):
                    continue
            except BACKEND_ERRORS:
                continue
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                with closing(http.client.HTTPConnection(HOST, backend.port, timeout=remaining)) as conn:
                    conn.request("POST", CHAT, encoded(dict(payload, model=backend.name)),
                                 headers={"Content-Type": "application/json"})
                    # Socket timeouts alone reset on every chunk.
                    timer = threading.Timer(max(0, deadline - time.monotonic()), expire, (conn.sock,))
                    timer.daemon = True
                    timer.start()
                    try:
                        with conn.getresponse() as r:
                            if r.status >= 500:
                                continue
                            if r.status != 200:
                                return self.send_error(502)
                            if payload["stream"] and r.headers.get_content_type() == "text/event-stream":
                                self.stream(r, backend, deadline)
                            else:
                                raw = r.read(MAX_OUTPUT + 1)
                                if len(raw) > MAX_OUTPUT:
                                    raise ValueError
                                if time.monotonic() >= deadline:
                                    raise TimeoutError
                                result = json.loads(raw)
                                validate_response(result, backend)
                                self.reply(result)
                    finally:
                        timer.cancel()
            except BACKEND_ERRORS as exc:
                if self.started:
                    # A second model cannot continue an open stream. Mark the
                    # partial answer as truncated for existing QA clients.
                    if payload["stream"]:
                        self.wfile.write(b'data: {"error":{"code":"incomplete"}}\n\n'
                                         b'data: {"choices":[{"finish_reason":"length","delta":{}}]}\n\n'
                                         b'data: [DONE]\n\n')
                    return
                if isinstance(exc, TimeoutError) or time.monotonic() >= deadline:
                    raise TimeoutError from exc
                continue
            self.server.metrics.record("chat", backend)
            return
        self.send_error(503)

    def stream(self, response, backend, deadline):
        total = 0
        while line := response.readline(MAX_OUTPUT - total + 1):
            total += len(line)
            if total > MAX_OUTPUT:
                raise ValueError
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not line.strip():
                continue
            if not line.startswith(b"data:"):
                raise ValueError
            raw = line[5:].strip()
            if raw == b"[DONE]" and self.started:
                self.wfile.write(b"data: [DONE]\n\n")
                return
            event = json.loads(raw)
            validate_response(event, backend, allow_usage=self.started)
            packet = encoded(event)
            if not self.started:
                self.headers_for(200, "text/event-stream")
            self.wfile.write(b"data: " + packet + b"\n\n")
        raise ValueError


def expire(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def validate_response(data, backend, *, allow_usage=False):
    if (not isinstance(data, dict) or data.get("error")
            or not isinstance(data.get("choices"), list)
            or (not data["choices"] and not (allow_usage and isinstance(data.get("usage"), dict)))
            or not all(isinstance(choice, dict) for choice in data["choices"])
            or data.get("model", backend.name) != backend.name):
        raise ValueError
    data["model"] = backend.name


class Worker(ThreadingHTTPServer):
    def __init__(self):
        self.slot = threading.Lock()
        self.metrics = Metrics()
        super().__init__((HOST, PORT), Handler)

    def handle_error(self, request, client_address):
        # Never write payloads, request paths or exceptions to the service log.
        pass


def main():
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", HAYSTACK_TELEMETRY_ENABLED="false",
                      TOKENIZERS_PARALLELISM="false")
    os.environ.pop("ANSHE_QA_RERANK_URL", None)
    try:
        import onnxruntime
    except ImportError:
        pass  # The chat and fusion endpoints can still serve requests.
    else:
        onnxruntime.disable_telemetry_events()
    with Worker() as worker:
        worker.serve_forever()


if __name__ == "__main__":
    main()
