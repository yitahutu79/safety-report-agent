"""Entirely synthetic RAGFlow responses. No test opens a socket."""

import io
import json

import pytest

from tools import ragflow_local_compare as adapter


@pytest.fixture
def local(tmp_path, monkeypatch):
    title = "说明.pdf"
    original = b"isolated bytes"
    key = "secret-unit-test-only"
    question = {"id": "A1", "question": "哪个章节？"}
    plan = {
        "documents": [{"file": title, "sha256": adapter.digest(original)}],
        "questions": [question],
    }
    sample = dict(
        question, hits=[{"source": title, "locator": "page[3]", "text": "秘密正文"}]
    )
    raw = json.dumps(sample).encode()
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    (tmp_path / "case-0001.json").write_bytes(raw)
    (tmp_path / "hashes.json").write_text(
        json.dumps({"case-0001.json": adapter.digest(raw)})
    )
    output = tmp_path / "result.json"
    args = ["--run-local", "--baseline", str(tmp_path), "--output", str(output)]
    monkeypatch.setenv("RAGFLOW_API_KEY", key)
    monkeypatch.setenv("RAGFLOW_DATASET_ID", "dataset")
    monkeypatch.setenv("HTTP_PROXY", "http://external.invalid")
    doc = {
        "name": title,
        "id": "doc",
        "dataset_id": "dataset",
        "ingestion_status": "DONE",
        "chunk_count": 1,
    }
    hit = {
        "document_id": "doc",
        "dataset_id": "dataset",
        "document_keyword": title,
        "id": "c3",
        "content": "秘密正文",
        "positions": [[3, 8, 9, 10, 11]],
    }
    replies = [{"docs": [doc], "total": 1}, original, {"chunks": [hit]}]
    calls = []

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 9380)

        def request(self, method, path, body, headers):
            assert headers["Authorization"] == "Bearer " + key
            calls.append((method, path, json.loads(body) if body else None))

        def getresponse(self):
            reply = replies[len(calls) - 1]
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, dict):
                reply = json.dumps({"code": 0, "data": reply}).encode()
            response = io.BytesIO(reply)
            response.status = 302 if reply == b"redirect" else 200
            return response

        def close(self):
            pass

    monkeypatch.setattr(adapter.http.client, "HTTPConnection", Connection)
    return args, output, replies, calls, key


def test_default_is_offline(local, capsys):
    args, output, _, calls, key = local
    assert adapter.main(args[1:]) == 0
    stdout = capsys.readouterr().out
    assert key not in stdout and not json.loads(stdout)["connected"]
    assert not calls and not output.exists()


def test_compares_sources_only(local):
    args, output, _, calls, key = local
    assert adapter.main(args) == 0
    assert calls[:2] == [
        ("GET", "/api/v1/datasets/dataset/documents?page=1&page_size=2", None),
        ("GET", "/api/v1/datasets/dataset/documents/doc", None),
    ]
    assert calls[2] == (
        "POST",
        "/api/v1/retrieval",
        {
            "dataset_ids": ["dataset"],
            "document_ids": ["doc"],
            "question": "哪个章节？",
            "page": 1,
            "page_size": 8,
            "include_knowledge_compilation": False,
        },
    )
    raw = output.read_text()
    assert all(x not in raw for x in (key, "哪个章节", "秘密正文", "isolated bytes"))
    row = json.loads(raw)["cases"][0]
    assert row["common_sources"] == ["说明.pdf"]
    assert row["ragflow"][0]["positions"] == [[3, 8, 9, 10, 11]]
    assert row["baseline"][0]["locator"] == "page[3]"
    assert adapter.main(args) == 1 and len(calls) == 3


@pytest.mark.parametrize(
    "problem",
    [
        "unavailable",
        "redirect",
        "api_error",
        "scope",
        "pending",
        "hash",
        "baseline",
        "dataset",
    ],
)
def test_reject_before_transmitting_questions(local, problem, capsys, monkeypatch):
    args, output, replies, calls, key = local
    if problem == "unavailable":
        replies[0] = ConnectionRefusedError(key)
    elif problem == "redirect":
        replies[0] = b"redirect"
    elif problem == "api_error":
        replies[0] = json.dumps({"code": 403, "message": key}).encode()
    elif problem == "scope":
        replies[0]["total"] = 2
    elif problem == "pending":
        replies[0]["docs"][0]["ingestion_status"] = "RUNNING"
    elif problem == "hash":
        replies[1] = b"wrong original"
    elif problem == "baseline":
        (output.parent / "case-0001.json").write_bytes(b"{}")
    else:
        monkeypatch.setenv("RAGFLOW_DATASET_ID", "../other")
    assert adapter.main(args) == 1
    assert not output.exists() and all(m == "GET" for m, _, _ in calls)
    assert key not in str(capsys.readouterr())


@pytest.mark.parametrize(
    "field", ["dataset_id", "document_id", "document_keyword", "id"]
)
def test_reject_out_of_scope_or_echoed_token(local, field):
    args, output, replies, _, key = local
    replies[2]["chunks"][0][field] = key if field == "id" else "other"
    assert adapter.main(args) == 1 and not output.exists()


def test_empty_is_preserved(local):
    args, output, replies, _, _ = local
    replies[2]["chunks"] = []
    assert adapter.main(args) == 0
    data = json.loads(output.read_bytes())
    assert data["total"] == data["empty_ragflow"] == 1
    assert data["with_common_source"] == 0


def test_verify_every_original_before_first_question(local):
    args, output, replies, calls, _ = local
    plan = output.parent / "plan.json"
    body = json.loads(plan.read_bytes())
    body["documents"].append({"file": "乙.pdf", "sha256": adapter.digest(b"other")})
    plan.write_text(json.dumps(body))
    replies[0]["docs"].append(dict(replies[0]["docs"][0], id="two", name="乙.pdf"))
    replies[0]["total"] = 2
    replies.insert(2, b"changed second file")
    assert adapter.main(args) == 1
    assert len(calls) == 3 and all(m == "GET" for m, _, _ in calls)
    assert not output.exists()
