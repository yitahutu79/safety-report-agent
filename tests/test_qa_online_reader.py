"""Offline tests of the synthetic-only runtime adapter."""

import hashlib
import json
from threading import Event
from unittest.mock import Mock

import pytest

from safety_report import provider
from tools.qa_online_reader import build_reader

CFG = {
    "provider": "deepseek",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-v4-pro",
    "api_key": "dummy-for-test",
}
Q = "甲乙两批合计多少件？"
ROW = {
    "id": "opaque-local-id",
    "source": "测试表.docx",
    "locator": "body[2]",
    "text": "F1 甲=2件 | F2 乙=3件",
    "source_url": "never-expose",
    "noise": "not-needed",
}
PAYLOAD = {"question": Q, "evidence": [ROW], "metadata": "omit"}
PLAN = {
    "action": "answer",
    "fields": ["F1", "F2"],
    "steps": [{"op": "sum", "args": ["F1", "F2"]}],
}
ANSWER = {
    "paragraphs": [{"text": "合计5件。[E1]", "evidence_ids": ["E1"]}],
    "missing": [],
}


def reader(**kw):
    return build_reader(CFG, {Q}, {ROW["source"]}, **kw)


def reply(obj):
    return {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": json.dumps(obj), "reasoning_content": "hidden"},
            }
        ]
    }


@pytest.fixture(autouse=True)
def request_stub(monkeypatch):
    call = Mock(return_value=reply(ANSWER))
    monkeypatch.setattr(provider, "request_json", call)
    return call


def test_no_context_leak_and_back_references(request_stub):
    run = reader()
    result = run("说明", PAYLOAD, {"qa_repair": True, "api_key": "attempted-override"})
    assert result["paragraphs"] == [{"text": "合计5件。", "evidence_ids": [ROW["id"]]}]
    cfg, suffix, body = request_stub.call_args.args
    assert cfg == CFG and suffix == "/chat/completions"
    assert request_stub.call_args.kwargs["trust_environment"] is False
    assert request_stub.call_args.kwargs["timeout"] == 180
    assert body["thinking"] == {"type": "disabled"}
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 2500 and "JSON" in body["messages"][0]["content"]
    sent = json.loads(body["messages"][1]["content"])
    assert sent == {
        "question": Q,
        "evidence": [
            {
                "id": "E1",
                "source": ROW["source"],
                "locator": ROW["locator"],
                "text": ROW["text"],
            }
        ],
    }
    assert (
        run.audit[0]["request_sha256"]
        == hashlib.sha256(json.dumps(body, ensure_ascii=False).encode()).hexdigest()
    )
    assert run.audit[0]["status"] == "ok"
    for item in (
        "dummy-for-test",
        "hidden",
        "attempted-override",
        "never-expose",
        ROW["id"],
    ):
        assert item not in json.dumps([run.audit, body, result["missing"]])
    assert ROW["id"] == "opaque-local-id"


def test_planning(request_stub):
    request_stub.return_value = reply(PLAN)
    run = reader()
    assert run.qa_planning is True
    assert run("规划", PAYLOAD, {"qa_plan_cells": 2}) == PLAN
    assert request_stub.call_args.args[2]["max_tokens"] == 640
    assert run.audit[0]["stage"] == "plan"


@pytest.mark.parametrize(
    "override",
    [
        {"base_url": "https://api.deepseek.com.evil.example"},
        {"base_url": "http://api.deepseek.com"},
        {"base_url": "https://api.deepseek.com/foo"},
        {"provider": "custom"},
        {"model": "other"},
        {"api_key": ""},
        {"api_key": "a\nb"},
        {"private_qa": True},
    ],
)
def test_no_alternate_endpoint(override, request_stub):
    with pytest.raises(ValueError):
        build_reader({**CFG, **override}, {Q}, {ROW["source"]})
    request_stub.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        dict(PAYLOAD, question="其他资料"),
        dict(PAYLOAD, evidence=[dict(ROW, source="未登记.docx")]),
        dict(PAYLOAD, evidence=[dict(ROW, locator="video[1]")]),
        dict(PAYLOAD, evidence=[dict(ROW, text="x" * 3000)]),
        dict(PAYLOAD, evidence=[ROW] * 13),
    ],
)
def test_undeclared_and_oversized_inputs(payload, request_stub):
    with pytest.raises(ValueError):
        reader()("说明", payload, {})
    request_stub.assert_not_called()


@pytest.mark.parametrize("status", [401, 402, 403])
def test_permanent_error_halts_reader_without_echo(status, request_stub):
    request_stub.side_effect = ValueError(f"模型服务 HTTP {status}：hidden")
    run = reader()
    for _ in range(3):
        with pytest.raises(ValueError) as e:
            run("说明", PAYLOAD, {})
        assert "hidden" not in str(e.value)
    assert request_stub.call_count == 1
    assert run.audit[0]["status"] == f"http_{status}" and "hidden" not in str(run.audit)


@pytest.mark.parametrize(
    "obj,cfg",
    [
        (dict(ANSWER, paragraphs=[{"text": "说明", "evidence_ids": ["E8"]}]), {}),
        (dict(ANSWER, reasoning="hidden"), {}),
        (dict(PLAN, fields=["F3"]), {"qa_plan_cells": 2}),
        (dict(PLAN, steps=[{"op": "sum", "args": ["S1", "F2"]}]), {"qa_plan_cells": 2}),
        (dict(PLAN, steps=[{"op": "sum", "args": ["1", "2"]}]), {"qa_plan_cells": 2}),
        ([], {}),
    ],
)
def test_reject_invalid_output(obj, cfg, request_stub):
    request_stub.return_value = reply(obj)
    with pytest.raises(ValueError):
        reader()("说明", PAYLOAD, cfg)


def test_budget_and_cancellation(request_stub):
    run = reader(max_calls=1)
    stop = Event()
    stop.set()
    with pytest.raises(provider.GenerationCancelled):
        run("说明", PAYLOAD, {}, cancel_event=stop)
    request_stub.assert_not_called()
    run("说明", PAYLOAD, {})
    with pytest.raises(ValueError):
        run("说明", PAYLOAD, {})
    assert request_stub.call_count == 1


def test_following_note_is_bounded_and_does_not_expose_unrelated_fields(request_stub):
    request_stub.return_value = reply(PLAN)
    note = {"locator": "body[3]", "text": "合计不含在途数量", "other": "not-for-api"}
    reader()(
        "说明",
        dict(PAYLOAD, evidence=[dict(ROW, table_note=note)]),
        {"qa_plan_cells": 2},
    )
    body = request_stub.call_args.args[2]
    sent = json.loads(body["messages"][-1]["content"])["evidence"][0]["table_note"]
    assert sent == {"locator": "body[3]", "text": "合计不含在途数量"}
    with pytest.raises(ValueError):
        reader()(
            "说明",
            dict(
                PAYLOAD, evidence=[dict(ROW, table_note=dict(note, locator="body[4]"))]
            ),
            {},
        )
    assert request_stub.call_count == 1


def test_diagnostic_admits_more_rows_only_with_explicit_opt_in(request_stub):
    request_stub.return_value = reply(ANSWER)
    data = dict(
        PAYLOAD,
        evidence=[dict(ROW, id=str(i), locator=f"body[{i}]") for i in range(18)],
    )
    result = reader(full_context=True)("说明", data, {})
    assert result["paragraphs"][0]["evidence_ids"] == ["0"]
    with pytest.raises(ValueError):
        reader(full_context=True)("说明", dict(PAYLOAD, evidence=[ROW] * 49), {})
    assert request_stub.call_count == 1


@pytest.mark.parametrize(
    "refs,status", [([], "missing_citation"), (["E2"], "invalid_citation")]
)
def test_invalid_citation_diagnostics_do_not_save_content(refs, status, request_stub):
    request_stub.return_value = reply(
        dict(ANSWER, paragraphs=[{"text": "private-content", "evidence_ids": refs}])
    )
    call = reader()
    with pytest.raises(ValueError):
        call("说明", PAYLOAD, {})
    assert call.audit[-1]["status"] == status
    assert "private-content" not in str(call.audit)
