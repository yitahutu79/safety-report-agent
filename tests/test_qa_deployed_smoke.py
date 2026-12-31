"""Real temporary HTTP handler and Jobs. All 5090 calls are replaced in memory."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from safety_report import provider, qa_openrag
from tools import qa_deployed_smoke as smoke


@pytest.fixture
def worker(monkeypatch, tmp_path):
    monkeypatch.setattr(smoke.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("LLM_API_KEY", "unwanted")
    monkeypatch.setenv("ENTERPRISE_MODEL_URL", "https://example.invalid")
    monkeypatch.setenv("ANSHE_QA_RERANK_DIR", "unused")
    monkeypatch.setitem(sys.modules, "qdrant_client", None)
    monkeypatch.setitem(sys.modules, "docling", None)
    monkeypatch.setitem(sys.modules, "haystack", None)
    counts = {k: dict.fromkeys(keys, 0) for k, keys in smoke.COUNTERS.items()}
    state = SimpleNamespace(counts=counts, requests=[], drop=False)

    class Health:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 19435)

        def request(self, method, path):
            assert (method, path) == ("GET", "/health")

        def getresponse(self):
            self.status = 200
            return self

        def read(self, limit):
            return json.dumps(dict(ok=True, **counts, extra="private-error")).encode()[
                :limit
            ]

        def close(self):
            pass

    def relay(path, body):
        assert os.environ["ANSHE_QA_RERANK_URL"] == "http://127.0.0.1:19435/v1/rerank"
        if state.drop and len(set(state.requests)) < 3:
            return {}
        if path == "/v1/fuse":
            counts["success"]["fuse"] += 1
            ids = dict.fromkeys(uid for rank in body["ranks"] for uid in rank)
            return {"ids": list(ids)[: body["limit"]]}
        assert path == "/v1/rerank" and len(body["passages"]) >= 2
        counts["success"]["rerank"] += 1
        return {"scores": [0] * len(body["passages"])}

    def api(config, suffix, body, **kwargs):
        assert not kwargs["trust_environment"] and kwargs["timeout"] == 600
        assert "LLM_API_KEY" not in os.environ and not config["api_key"]
        assert config["base_url"] == "http://127.0.0.1:19435/v1"
        assert suffix == "/chat/completions" and body["model"] == "anshe-private"
        assert body["stream"] and kwargs["cancel_event"] is not None
        payload = json.loads(body["messages"][1]["content"])
        question = payload["question"]
        state.requests.append(question)
        if "日期" in question:
            reply = {"paragraphs": [], "missing": ["未提供东库工具的采购日期。"]}
            if getattr(state, "cited_notice", False):
                ref = next(
                    uid for row in payload["evidence"]
                    for uid, _, text in (row["blocks"] if "blocks" in row
                                         else [(row["id"], row["locator"], row["text"])])
                    if smoke.TEXT[3] in text
                )
                reply = {
                    "paragraphs": [{
                        "text": "东库工具的采购日期未在提供的证据中出现。",
                        "evidence_ids": [ref],
                    }],
                    "missing": ["东库工具采购日期的记录"],
                }
        else:
            i = 1 if "乙区" in question else 3
            rows = [
                b
                for row in payload["evidence"]
                for b in (
                    row["blocks"]
                    if "blocks" in row
                    else [(row["id"], row["locator"], row["text"])]
                )
            ]
            ref = next(uid for uid, loc, text in rows if smoke.TEXT[i] in text)
            reply = {
                "paragraphs": [{"text": smoke.TEXT[i], "evidence_ids": [ref]}],
                "missing": [],
            }
        counts["success"]["chat"] += 1
        counts["by_model"]["qwen3:8b"] += 1
        counts["by_device"]["cpu"] += 1
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(smoke, "HTTPConnection", Health)
    monkeypatch.setattr(qa_openrag, "_relay_post", relay)
    monkeypatch.setattr(provider, "request_json", api)
    return state


def test_environment_matches_public_drop_in():
    env = smoke._environment()
    path = (
        Path(__file__).resolve().parents[1]
        / "deploy/enterprise/private5090/public.conf"
    )
    for line in path.read_text().splitlines():
        if line.startswith("Environment="):
            for setting in line.removeprefix("Environment=").split():
                k, v = setting.split("=", 1)
                assert env[k] == v


@pytest.mark.parametrize("drop", [False, True])
def test_deployed_jobs_and_optional_separate_probe(worker, capsys, tmp_path, drop):
    worker.drop = drop
    rc = smoke.main()
    output = capsys.readouterr()
    assert rc == 0, output
    assert "unwanted" not in output.out + output.err
    assert "private-error" not in output.out + output.err
    rows = [json.loads(line) for line in output.out.splitlines()]
    assert len(rows) == (6 if drop else 5)
    for row in rows[1:4]:
        assert row["ok"] and row["health_delta"]["chat"] >= 1
        assert row["device"] == {"cpu": row["health_delta"]["chat"]}
    assert [row["citations"] for row in rows[1:4]] == [["body[1]"], ["body[3]"], []]
    assert rows[3]["missing"] == "采购日期"
    # A missing answer can trigger an additional reader pass.
    assert list(dict.fromkeys(worker.requests)) == [q for q, *_ in smoke.CASES]
    assert rows[-1]["passed"] == 3
    assert rows[-1]["qa_success"]["chat"] == len(worker.requests)
    if drop:
        assert rows[-2]["probe"] and rows[-2]["candidates"] >= 2
        assert rows[-2]["health_delta"] == {"chat": 0, "fuse": 1, "rerank": 1}
        assert not rows[-1]["qa_success"]["rerank"]
    else:
        assert rows[-1]["qa_success"]["fuse"] > 0
        assert rows[-1]["qa_success"]["rerank"] > 0
    assert os.environ["LLM_API_KEY"] == "unwanted"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "text,loc",
    [
        ("乙区共有37台仪器。", "body[0]"),
        ("乙区共有61台仪器。", "body[1]"),
        ("甲区共有37台仪器。", "body[1]"),
        ("乙区没有37台仪器。", "body[1]"),
        ("乙区共有37套仪器。", "body[1]"),
        ("private-error", "body[1]"),
    ],
)
def test_bad_count_or_citation_never_passes(text, loc):
    answer = {
        "paragraphs": [{"text": text, "evidence_ids": ["doc:1"]}],
        "missing": [],
        "sources": [{"id": "doc:1", "locator": loc, "source": smoke.FILE}],
    }
    result = smoke._grade(smoke.CASES[0], answer, "doc")
    assert not result["ok"]
    assert "private-error" not in str(result)


@pytest.mark.parametrize(
    "gaps", [[], ["日期已知"], ["采购日期未明确，可能为2020年"], ["需要西库采购日期"]]
)
def test_bad_missing_never_passes(gaps):
    answer = {"paragraphs": [], "missing": gaps, "sources": []}
    assert not smoke._grade(smoke.CASES[-1], answer, "doc")["ok"]


def test_unsupported_field_is_only_displayed_as_a_gap(worker, capsys):
    worker.cited_notice = True
    assert smoke.main() == 0
    row = json.loads(capsys.readouterr().out.splitlines()[3])
    assert row["ok"] and row["citations"] == []
    assert row["missing_count"] == 1


def test_private_errors_and_health_values_not_emitted(worker, capsys):
    worker.counts["success"]["chat"] = "secret-content"
    assert smoke.main() == 1
    output = capsys.readouterr()
    assert "secret-content" not in output.out + output.err
    assert not worker.requests
