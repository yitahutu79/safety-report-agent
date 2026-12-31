"""用合成 Word、临时内部库和回环 Ollama 服务检查企业异步问答与引用。"""

import argparse
import json
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from functools import wraps
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZipFile

from safety_report import provider
from safety_report.enterprise_ingest import parse
from safety_report.enterprise_jobs import Jobs
from safety_report.enterprise_server import handler, local_completion
from safety_report.enterprise_store import EnterpriseStore

HOST = "127.0.0.1"
FILENAME = "虚构仪器台账.docx"
QUESTION = "乙区共有多少台仪器？请用阿拉伯数字回答。"


class SmokeError(Exception):
    """Only use fixed diagnostics here. Never echo a service response or a token."""


def _check_model(port, model):
    if type(port) is not int or not 1 <= port <= 65535:
        raise SmokeError("端口必须为 1 至 65535 的整数")
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,149}", model)
        or "cloud" in model.lower()
    ):
        raise SmokeError("请指定本地 Ollama 模型名称和标签")
    base = f"http://{HOST}:{port}"
    try:
        tags = provider.request_json(
            {"base_url": base}, "/api/tags", timeout=10, trust_environment=False
        )["models"]
    except Exception as exc:
        raise SmokeError("无法读取回环 Ollama 模型列表，请检查服务和 SSH 转发") from exc
    for item in tags:
        if item.get("name") == model:
            if (
                item.get("remote_model")
                or item.get("remote_host")
                or not item.get("size")
            ):
                raise SmokeError("拒绝远程模型或无本地权重的模型")
            return base + "/v1"
    raise SmokeError("回环 Ollama 未安装指定模型，请核对完整标签")


@contextmanager
def _offline():
    settings = {
        "SAFETY_LOCAL_EMBEDDINGS_ONLY": "1",
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HAYSTACK_TELEMETRY_ENABLED": "false",
    }
    previous = {k: os.environ.get(k) for k in settings}
    os.environ.update(settings)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _seed(store, token, path, paragraphs=("甲区共有61台仪器。", "乙区共有37台仪器。")):
    with ZipFile(path, "w") as doc:
        doc.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        doc.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        doc.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            + "".join(
                f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paragraphs
            )
            + "</w:body></w:document>",
        )
    user = store.auth(token)
    did = store.ingest(
        user, path.name, path.read_bytes(), parse(path), classification="internal"
    )["id"]
    store.approve(user, did)
    return did


def _ask(port, token, did, timeout, question=QUESTION):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def request(path, body=None):
        with closing(HTTPConnection(HOST, port, timeout=15)) as conn:
            conn.request(
                "POST" if body else "GET",
                path,
                json.dumps(body) if body else None,
                headers,
            )
            response = conn.getresponse()
            if response.status != (202 if body else 200):
                raise SmokeError(f"{path.split('?')[0]} 返回 HTTP {response.status}")
            return json.load(response)

    job = request(
        "/api/ask",
        {
            "query": question,
            "async": True,
            "filters": {"ids": [did], "match": "hybrid"},
        },
    )
    deadline = time.monotonic() + timeout
    delay = 0.5
    while time.monotonic() < deadline:
        current = next((j for j in request("/api/jobs") if j["id"] == job["id"]), None)
        if not current:
            raise SmokeError("任务列表缺少本次问答")
        if current["state"] == "completed":
            return request("/api/job-result?id=" + job["id"])["documents"][0]
        if current["state"] not in {"queued", "running"}:
            raise SmokeError("异步问答未完成，请检查检索配置、模型响应及推理时限")
        # Match the web client on long model runs, below the 60/minute user limit.
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        delay = min(2.5, delay * 2)
    raise SmokeError("等待异步问答超时")


def _verify(answer, did):
    parts = answer["paragraphs"]
    if answer["missing"] or len(parts) != 1:
        raise SmokeError("答案缺项或未返回单段事实")
    text = parts[0]["text"]
    if (
        re.findall(r"\d+", text) != ["37"]
        or not re.search(r"37\s*台", text)
        or re.search(r"甲区|不|未|无|没有|可能|约|少于|多于", text)
    ):
        raise SmokeError("答案未正确给出乙区仪器数量和单位")
    refs = parts[0]["evidence_ids"]
    if len(refs) != 1 or not any(
        source["id"] == refs[0]
        and source["id"].startswith(did + ":")
        and source["source"] == FILENAME
        and source["locator"] == "body[1]"
        for source in answer["sources"]
    ):
        raise SmokeError("引文未指向临时 Word 的乙区原文段落")


def smoke(port, model, timeout=300):
    if type(timeout) is not int or not 1 <= timeout <= 900:
        raise SmokeError("时限必须为 1 至 900 的整数秒")
    url = _check_model(port, model)
    reader = local_completion(url, model, timeout=timeout)
    calls = 0
    reader_failure = ""

    @wraps(reader)
    def counted(*args, **kwargs):
        nonlocal calls, reader_failure
        try:
            answer = reader(*args, **kwargs)
        except (provider.ModelRequestTimeout, TimeoutError):
            reader_failure = "指定模型推理超时"
            raise
        except (provider.ModelOutputFormatError, provider.ModelOutputTruncated):
            reader_failure = "指定模型未返回完整有效的结构化答案"
            raise
        except (OSError, ValueError):
            reader_failure = "指定模型推理失败，请检查回环服务和模型状态"
            raise
        if "paragraphs" in answer:
            calls += 1
        return answer

    with _offline(), tempfile.TemporaryDirectory(prefix="qa-private-smoke-") as tmp:
        store = EnterpriseStore(Path(tmp) / "kb", "internal", secrets.token_bytes(32))
        token = store.bootstrap()["token"]
        did = _seed(store, token, Path(tmp) / FILENAME)
        with (
            closing(Jobs(store, counted)) as jobs,
            ThreadingHTTPServer((HOST, 0), handler(store, url, model, jobs)) as server,
        ):
            worker = threading.Thread(
                target=server.serve_forever, args=(0.05,), daemon=True
            )
            worker.start()
            try:
                answer = _ask(server.server_port, token, did, timeout)
            except SmokeError as exc:
                if reader_failure:
                    raise SmokeError(reader_failure) from exc
                raise
            finally:
                server.shutdown()
                worker.join()
        if not calls:
            raise SmokeError(reader_failure or "没有收到指定模型的问答结果")
        _verify(answer, did)
        return {
            "model": model,
            "calls": calls,
            "grounded": True,
            "verified_quantity": "37台",
            "citation": FILENAME + " body[1]",
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument(
        "--timeout", type=int, default=300, help="等待问答的最长秒数，默认 300"
    )
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        result = smoke(args.port, args.model, args.timeout)
    except SmokeError as exc:
        result = {"grounded": False, "reason": str(exc)}
    except PermissionError:
        result = {"grounded": False, "reason": "请检查临时目录权限和回环端口监听权限"}
    except Exception as exc:  # noqa: BLE001 - never echo exception data from services
        result = {
            "grounded": False,
            "reason": f"本地问答烟测异常（{type(exc).__name__}）",
        }
    result["seconds"] = round(time.monotonic() - started, 3)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["grounded"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
