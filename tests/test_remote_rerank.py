"""Exercise the optional loopback relay without opening any network sockets."""

import io
import json
import os
from types import SimpleNamespace

import pytest

from safety_report import qa_openrag as engine
from safety_report import qa_refine
from safety_report.enterprise_store import EnterpriseStore


def row(uid, doc="通风设计", revision=1, **extra):
    return {
        "id": f"record-{uid}",
        "source": f"{doc}.txt",
        "text": f"通风设备数量为{uid}台。",
        "document_id": doc,
        "document_revision": revision,
        "kind": "paragraph",
        "locator": f"body[{uid}]",
        "library": "internal",
        **extra,
    }


@pytest.fixture
def relay(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_RERANK_URL", "http://127.0.0.1:19435/v1/rerank")
    monkeypatch.delenv("ANSHE_QA_RERANK_DIR", raising=False)
    monkeypatch.delenv("ANSHE_OPEN_RAG_MODEL_DIR", raising=False)
    monkeypatch.setenv("HAYSTACK_TELEMETRY_ENABLED", "false")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid")
    state = SimpleNamespace(replies=[], calls=[], closed=0, status=200)

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 19435)
            assert 0 < timeout <= 30

        def request(self, method, path, body, headers):
            assert method == "POST" and headers == {"Content-Type": "application/json"}
            state.calls.append((path, json.loads(body)))

        def getresponse(self):
            reply = state.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            if not isinstance(reply, bytes):
                reply = json.dumps(reply).encode()
            return SimpleNamespace(status=state.status, read=io.BytesIO(reply).read)

        def close(self):
            state.closed += 1

    monkeypatch.setattr(engine.http.client, "HTTPConnection", Connection)
    yield state
    assert state.closed == len(state.calls)


def test_fusion_uses_per_request_labels_and_returns_originals(relay):
    a, b, c = row(1), row(2), row(3)
    relay.replies.append({"ids": ["c1", "c2"]})
    trace = {}
    assert engine.fusion("通风设备", trace)(None, [], [], 2) == []
    result = engine.fusion("通风设备", trace)(None, [a, b, b], [c, b], 2)
    assert relay.calls == [
        ("/v1/fuse", {"ranks": [["c0", "c1"], ["c2", "c1"]], "limit": 2})
    ]
    assert result[0] is b and result[1] is c
    assert trace["haystack"] and trace["fusion_backend"] == "relay"


def test_max_store_fanout_and_fallback_match_haystack(relay):
    pytest.importorskip("haystack")
    rows = [row(i) for i in range(240)]
    ranks = [rows[:180], rows[60:], rows[:60], rows[60:120], rows[120:180]]
    expected = engine.join_candidates(*ranks[:2], ranks[2:], 60)
    relay.replies.append(TimeoutError())
    trace = {}
    assert engine._relay_fusion(ranks, 60, trace) == expected
    assert list(map(len, relay.calls[0][1]["ranks"])) == [180, 180, 60, 60, 60]
    assert trace["fusion_backend"] == "local_rrf"


@pytest.mark.parametrize(
    "ids", [["c0", "foreign"], ["c0", "c0"], ["c0"], [1, {}], None]
)
def test_fusion_falls_back_without_importing_haystack(relay, ids, monkeypatch):
    monkeypatch.setattr(engine, "join_candidates", lambda *_: pytest.fail("local load"))
    relay.replies.append({"ids": ids})
    a, b, c = row(1), row(2), row(3)
    trace = {}
    result = engine.fusion("通风设备", trace)(None, [a, b, b], [c, b], 2)
    assert result == [b, a]
    assert not trace["haystack"] and trace["fusion_backend"] == "local_rrf"


def test_rerank_sends_bounded_passages_and_preserves_slots(relay):
    hits = [row(1, text="甲" * 2000), row(2, "审查资料"), row(3, revision=2), row(4)]
    relay.replies.append({"scores": [0.1, 3, 4, 1.0]})
    trace = {}
    result = engine.rerank_local("问" * 1500, hits, trace)
    path, body = relay.calls[0]
    assert path == "/v1/rerank" and set(body) == {"query", "passages"}
    assert body["query"] == "问" * 1024
    assert body["passages"][0] == "通风设计.txt\n" + "甲" * 1800
    assert result == [hits[3], hits[1], hits[2], hits[0]]
    assert trace["bge_backend"] == "relay" and trace["moved"] == 2


@pytest.mark.parametrize(
    "reply",
    [
        TimeoutError("内部调试信息"),
        ConnectionRefusedError(),
        b"invalid",
        b'{"scores":[0,1]}' + b" " * 65536,
        [],
        {"scores": [1]},
        {"scores": [True, 1]},
        {"scores": ["0", 1]},
        {"scores": [float("nan"), 1]},
        {"scores": [1, float("inf")]},
    ],
    ids=[
        "timeout",
        "offline",
        "invalid",
        "large",
        "array",
        "short",
        "bool",
        "str",
        "nan",
        "inf",
    ],
)
def test_failed_rerank_preserves_order_and_reports_skip(relay, reply):
    relay.replies.append(reply)
    hits = [row(1), row(2)]
    trace = {}
    assert engine.rerank_local("通风设备", hits, trace) is hits
    assert trace == {"skip": "relay_unavailable", "bge_backend": "skipped"}


def test_redirect_is_not_followed(relay):
    relay.status = 307
    relay.replies.append({"scores": [0, 1]})
    hits = [row(1), row(2)]
    assert engine.rerank_local("通风设备", hits, {}) is hits
    assert len(relay.calls) == 1


def test_wrong_address_never_connects(relay, monkeypatch):
    monkeypatch.setenv("ANSHE_QA_RERANK_URL", "http://127.0.0.1:19436/v1/rerank")
    hits = [row(1), row(2)]
    trace = {}
    assert engine.fusion("通风设备", trace)(None, hits, [], 2) == hits
    assert engine.rerank_local("通风设备", hits, trace) is hits
    assert (
        trace["fusion_backend"] == "local_rrf" and trace["skip"] == "relay_unavailable"
    )
    assert relay.calls == []


def test_protected_or_over_limit_hits_never_sent(relay):
    for flag in (
        {"library": "public"},
        {"article_label": "第十条"},
        {"qa_transport": True},
        {"qa_transport_heading": True},
    ):
        hits = [row(1), row(2, **flag)]
        assert engine.rerank_local("通风设备", hits, {}) is hits
    hits = [row(i) for i in range(65)]
    assert engine.rerank_local("通风设备", hits, {}) is hits
    assert relay.calls == []


def test_local_path_still_used_without_both_flags(relay, monkeypatch):
    monkeypatch.setattr(engine, "model_dir", lambda: "local")
    monkeypatch.setattr(qa_refine, "_predict", lambda *_: [0, 1])
    hits = [row(1), row(2)]
    monkeypatch.setenv("ANSHE_QA_ENGINE", "bge")
    assert engine.rerank_local("通风设备", hits, {}) == hits[::-1]
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.delenv("ANSHE_QA_RERANK_URL")
    assert engine.rerank_local("通风设备", hits, {}) == hits[::-1]
    assert relay.calls == []


def test_only_approved_and_selected_qa_evidence_reaches_relay(tmp_path, relay):
    store = EnterpriseStore(tmp_path / "kb", "internal", os.urandom(32))
    user = store.auth(store.bootstrap()["token"])
    docs = []
    for i, name in enumerate(("通风设计", "审查资料", "尚未批准")):
        rows = [row(i * 2 + j, name) for j in (1, 2)]
        did = store.ingest(user, name + ".txt", name.encode(), rows)["id"]
        if i < 2:
            store.approve(user, did)
        docs.append(did)
    kw = {"semantic": False, "filters": {"ids": [docs[0], docs[2]]}}
    query = "通风设备数量是多少？"
    store.search(user, query, **kw)
    assert not relay.calls
    relay.replies.extend([{"ids": ["c0", "c1"]}, {"scores": [1, 0]}])
    answer = store.search(user, query, qa=True, **kw)
    assert [path for path, _ in relay.calls] == ["/v1/fuse", "/v1/rerank"]
    assert relay.calls[0][1]["ranks"] == [["c0", "c1"]]
    assert all(p.startswith("通风设计.txt\n") for p in relay.calls[1][1]["passages"])
    assert {r["document_id"] for r in answer["results"]} == {docs[0]}
    assert answer["retrieval_trace"]["bge_pairs"] == 2
