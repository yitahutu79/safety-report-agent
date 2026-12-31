"""Offline checks for the one permitted review of a synthetic answer."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from safety_report import provider
from tools.qa_online_reader import build_reader

QUESTION = "甲乙两批合计多少件？"
OTHER = "甲批有多少件？"
ROW = {
    "id": "local-row",
    "source": "仿真.docx",
    "locator": "body[1]",
    "text": "F1 甲=2件 | F2 乙=3件",
}
PAYLOAD = {"question": QUESTION, "evidence": [ROW]}
ANSWER = {
    "paragraphs": [{"text": "共{{F1+F2}}件。", "evidence_ids": ["E1"]}],
    "missing": [],
}
REPAIR = {"qa_repair": True}


def reader(*, full_context=True, **kwargs):
    return build_reader(
        {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-v4-pro",
            "api_key": "dummy-for-test",
        },
        {QUESTION, OTHER},
        {ROW["source"]},
        full_context=full_context,
        **kwargs,
    )


@pytest.fixture(autouse=True)
def request_stub(monkeypatch):
    choice = {"message": {"content": json.dumps(ANSWER)}, "finish_reason": "stop"}
    call = Mock(return_value={"choices": [choice]})
    monkeypatch.setattr(provider, "request_json", call)
    return call


@pytest.fixture
def review():
    return {"draft": deepcopy(ANSWER), "checks": [{"ok": True, "values": ["5"]}]}


def test_only_existing_review_receives_extra_budget(review, request_stub):
    run = reader(review_reasoning=True)
    run("初读", PAYLOAD, {})
    run("复核", {**PAYLOAD, "review": review}, REPAIR)
    assert request_stub.call_count == 2
    assert [(a["thinking"], a["max_tokens"]) for a in run.audit] == [
        ("disabled", 2500),
        ("enabled", 8192),
    ]
    assert request_stub.call_args.args[2]["reasoning_effort"] == "high"


@pytest.mark.parametrize(
    "kw",
    [
        {"review_reasoning": "true"},
        {"review_reasoning": True, "reasoning": True},
        {"review_reasoning": True, "full_context": False},
    ],
)
def test_invalid_review_budget_rejected(kw):
    with pytest.raises(ValueError):
        reader(**kw)


def test_same_input_review_is_forwarded_once_with_local_ids_restored(
    review, request_stub
):
    run = reader()
    first = run("初读", PAYLOAD, {})
    second = run("复核", dict(deepcopy(PAYLOAD), review=review), REPAIR)
    assert first == second
    assert second["paragraphs"][0]["evidence_ids"] == [ROW["id"]]
    sent = [
        json.loads(call.args[2]["messages"][-1]["content"])
        for call in request_stub.call_args_list
    ]
    assert sent[0] == dict(PAYLOAD, evidence=[dict(ROW, id="E1")])
    assert sent[1] == dict(sent[0], review=review)

    with pytest.raises(ValueError, match="复核请求"):
        run("重放", dict(PAYLOAD, review=review), REPAIR)
    assert request_stub.call_count == len(run.audit) == 2


def test_no_review_before_a_first_answer(review, request_stub):
    with pytest.raises(ValueError, match="复核请求"):
        reader()("复核", dict(PAYLOAD, review=review), REPAIR)
    request_stub.assert_not_called()


@pytest.mark.parametrize(
    "payload,config,full_context",
    [
        (dict(PAYLOAD, question=OTHER), REPAIR, True),
        (dict(PAYLOAD, evidence=[dict(ROW, text="甲=4件")]), REPAIR, True),
        (dict(PAYLOAD, evidence=[dict(ROW, locator="body[2]")]), REPAIR, True),
        (PAYLOAD, {}, True),
        (PAYLOAD, dict(REPAIR, qa_plan_cells=2), True),
        (PAYLOAD, REPAIR, False),
    ],
)
def test_review_requires_same_input_and_repair_mode(
    payload, config, full_context, review, request_stub
):
    run = reader(full_context=full_context)
    run("初读", PAYLOAD, {})
    with pytest.raises(ValueError, match="复核请求"):
        run("复核", dict(payload, review=review), config)
    assert request_stub.call_count == len(run.audit) == 1


def test_review_draft_must_match_returned_text(review, request_stub):
    run = reader()
    run("初读", PAYLOAD, {})
    review["draft"]["paragraphs"][0]["text"] = "共{{F1-F2}}件。"
    with pytest.raises(ValueError, match="复核草稿"):
        run("复核", dict(PAYLOAD, review=review), REPAIR)
    assert request_stub.call_count == len(run.audit) == 1


@pytest.mark.parametrize(
    "checks",
    [
        [],
        [{"ok": 1, "values": ["5"]}],
        [{"ok": True, "values": ["5", "6"]}],
        [{"ok": True, "values": ["9" * 39]}],
        [{"ok": True, "values": ["额外说明"]}],
    ],
)
def test_review_checks_are_bounded_before_request(checks, review, request_stub):
    run = reader()
    run("初读", PAYLOAD, {})
    review["checks"] = checks
    with pytest.raises(ValueError, match="复核范围|复核数值"):
        run("复核", dict(PAYLOAD, review=review), REPAIR)
    assert request_stub.call_count == len(run.audit) == 1


@pytest.mark.parametrize("size", [6500, 6501])
def test_limit_includes_review_after_aliasing(size, review, request_stub):
    rows = [dict(ROW, id=f"E{i}", locator=f"body[{i}]") for i in range(1, 4)]
    payload = dict(PAYLOAD, evidence=rows)
    wire = json.dumps(
        dict(payload, review=review), ensure_ascii=False, separators=(",", ":")
    )
    for row, padding in zip(rows, (2000, 2000, size - len(wire) - 4000), strict=True):
        row["text"] += "甲" * padding
        row["id"] = "local-" + row["id"]

    run = reader()
    run("初读", payload, {})
    if size == 6500:
        run("复核", dict(payload, review=review), REPAIR)
        assert len(request_stub.call_args.args[2]["messages"][-1]["content"]) == size
        assert request_stub.call_count == len(run.audit) == 2
    else:
        with pytest.raises(ValueError, match="复核输入超限"):
            run("复核", dict(payload, review=review), REPAIR)
        assert request_stub.call_count == len(run.audit) == 1
