"""Exercise enterprise QA through the local reader with an in-memory provider."""

import json
import threading
from hashlib import sha256
from unittest.mock import Mock

import pytest

from safety_report import provider
from safety_report.enterprise_qa import answer_question
from safety_report.enterprise_security import Forbidden
from safety_report.enterprise_server import local_completion
from safety_report.qa_plan_rows import PlanRows, attach

QUESTION = "SN-15对应的复核人是谁？"
PLAN = {"action": "answer", "fields": ["F4"], "steps": []}
GAP = {"paragraphs": [], "missing": ["请补充对应的复核记录。"]}


def _row(doc, index, text, **extra):
    return {
        "id": f"{doc}:2:{index}",
        "document_id": doc,
        "document_revision": 2,
        "library": "internal",
        "corpus": "project",
        "kind": "paragraph",
        "source": f"{doc}.docx",
        "sha256": sha256(doc.encode()).hexdigest(),
        "locator": f"body[{index}]",
        "text": text,
        **extra,
    }


def _table(doc, *rows):
    body = "\n".join(" | ".join(row) for row in rows)
    return _row(doc, 1, body, kind="table", table_rows=list(rows), raw_text=body)


@pytest.fixture
def pool():
    title = "项目编号：CX-012 单位名称：恒星制造公司"
    return [
        _row("取样登记", 0, title),
        _table(
            "取样登记", ["样本编号", "关联批号"], ["SN-15", "PB-41"], ["SN-19", "PB-45"]
        ),
        _row("复核明细", 0, title),
        _table(
            "复核明细", ["批号", "复核人"], ["PB-41", "周工"], ["PB-45", "无关人员"]
        ),
    ]


@pytest.fixture
def access(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    monkeypatch.setenv("ANSHE_QA_PLANNER", "1")
    store = Mock()
    store.current = {"取样登记": 2, "复核明细": 2}
    store.restricted = set()
    store.document.side_effect = lambda doc: doc
    store.source_available.side_effect = lambda user, doc, revision: (
        store.current.get(doc) == revision
    )
    store.can_read_text.side_effect = lambda user, doc: doc not in store.restricted
    return store


def _response(value):
    return {
        "choices": [{"message": {"content": json.dumps(value, ensure_ascii=False)}}]
    }


@pytest.fixture
def transport(monkeypatch):
    request = Mock(return_value=_response(PLAN))
    monkeypatch.setattr(provider, "request_json", request)
    return request


def _ask(access, rows, question=QUESTION, event=None):
    return answer_question(
        question,
        rows,
        {},
        store=access,
        user={"id": "user"},
        complete=local_completion("http://127.0.0.1:11434/v1", "test", timeout=71),
        cancel_event=event,
    )


def _plan(pool):
    rows = attach(QUESTION, pool, [pool[1]], 8, {})
    assert isinstance(rows, PlanRows)
    return rows


def test_local_model_gets_only_aliased_cells_and_closed_schema(pool, access, transport):
    rows = _plan(pool)
    event = threading.Event()
    result = _ask(access, rows, event=event)
    transport.assert_called_once()
    config, endpoint, body = transport.call_args.args
    assert config["model"] == "test" and endpoint == "/chat/completions"
    assert transport.call_args.kwargs == {
        "timeout": 71,
        "cancel_event": event,
        "trust_environment": False,
    }
    assert body["stream"] and body["max_tokens"] == 640
    schema = body["response_format"]["json_schema"]
    assert schema["name"] == "table_plan" and schema["strict"]
    assert not schema["schema"]["additionalProperties"]
    properties = schema["schema"]["properties"]
    assert properties["fields"]["items"]["enum"] == ["F1", "F2", "F3", "F4"]
    assert properties["steps"] == {"const": []}
    payload = json.loads(body["messages"][1]["content"])
    assert [r["id"] for r in payload["evidence"]] == ["E1", "E2"]
    assert "无关人员" not in str(payload) and "SN-19" not in str(payload)
    assert all(r["id"] not in str(payload) for r in pool)
    assert "周工" in result["paragraphs"][-1]["text"] and not result["missing"]
    assert result["source_access"] == {"取样登记": [2, True], "复核明细": [2, True]}
    assert [s["id"] for s in result["sources"]] == [pool[1]["id"], pool[3]["id"]]
    assert all("text" not in r and "raw_text" not in r for r in result["sources"])
    assert "周工" not in str(rows.trace) and "SN-15" not in str(rows.trace)


def test_local_schema_limits_math_to_requested_operation(access, transport):
    question = "SN-15的总价是多少？"
    row = _table(
        "取样登记", ["样本编号", "件数", "单价（元/件）"], ["SN-15", "3件", "5"]
    )
    rows = attach(question, [row], [row], 8, {})
    transport.return_value = _response(
        {
            "action": "answer",
            "fields": [],
            "steps": [{"op": "multiply", "args": ["F2", "F3"]}],
        }
    )
    answer = _ask(access, rows, question)
    transport.assert_called_once()
    schema = transport.call_args.args[2]["response_format"]["json_schema"]["schema"]
    operation = schema["properties"]["steps"]["items"]["properties"]
    assert operation["op"]["enum"] == ["multiply"]
    assert operation["args"]["maxItems"] == 2
    assert "15元" in answer["paragraphs"][-1]["text"]


@pytest.mark.parametrize(
    "failure", [provider.ModelDeadlineExceeded, provider.ModelRequestTimeout]
)
def test_timeout_does_not_start_another_reader_request(
    pool, access, transport, failure
):
    transport.side_effect = failure()
    with pytest.raises(failure):
        _ask(access, _plan(pool))
    transport.assert_called_once()


@pytest.mark.parametrize("locator", ["video[3s]/subtitle", "CAD/图层/entity[AB]"])
def test_specialized_hits_never_switch_to_same_code_word_tables(pool, access, locator):
    hit = _row("其他来源", 0, "SN-15复核人为郭工", locator=locator)
    hits = [hit]
    question = ("视频画面中" if locator.startswith("video") else "图纸中") + QUESTION
    assert attach(question, [hit, *pool], hits, 8, {}) is hits


def test_direct_amount_lookup_keeps_original_field_even_if_reader_would_select_note(
    access, transport
):
    question = "SN-15的金额是多少？"
    row = _table(
        "取样登记",
        ["样本编号", "管理部门", "金额", "备注"],
        ["SN-15", "制造部", "8元", "无关备注"],
    )
    rows = attach(question, [row], [row], 8, {})
    answer = _ask(access, rows, question)
    assert "8元" in answer["paragraphs"][0]["text"] and "无关备注" not in str(answer)
    transport.assert_not_called()


def test_unsupported_question_does_not_bind_unused_file_to_saved_answer(
    pool, access, transport
):
    question = "SN-15是否有复核人？"
    transport.return_value = _response(GAP)
    rows = attach(question, pool, [pool[1]], 8, {})
    result = _ask(access, rows, question)
    assert result["source_access"] == {"取样登记": [2, True]}
    assert "复核明细" not in str(transport.call_args_list)


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        {"choices": []},
        {"choices": [None]},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {"content": "格式错误"}}]},
        _response({"action": "defer", "fields": [], "steps": []}),
    ],
)
def test_bad_or_deferred_plan_restores_original_reader_and_evidence(
    pool, access, transport, invalid
):
    transport.side_effect = [invalid, _response(GAP)]
    result = _ask(access, _plan(pool))
    requests = [call.args[2] for call in transport.call_args_list]
    assert [body["response_format"]["json_schema"]["name"] for body in requests] == [
        "table_plan",
        "grounded_answer",
    ]
    assert "复核明细" not in str(requests[1]) and "周工" not in str(requests[1])
    assert result["missing"] and not result["paragraphs"]


def test_qa_only_extra_source_never_reaches_reader(pool, access, transport):
    access.restricted.add("复核明细")
    transport.return_value = _response(GAP)
    result = _ask(access, _plan(pool))
    transport.assert_called_once()
    assert (
        transport.call_args.args[2]["response_format"]["json_schema"]["name"]
        == "grounded_answer"
    )
    assert "复核明细" not in str(transport.call_args) and "周工" not in str(result)
    assert result["source_access"] == {"取样登记": [2, True]}


@pytest.mark.parametrize("phase", ["before", "revoked", "new_revision", "downgraded"])
def test_recheck_all_linked_sources_before_releasing_answer(
    pool, access, transport, phase
):
    if phase == "before":
        del access.current["复核明细"]

    def change(*args, **kwargs):
        if phase == "revoked":
            del access.current["复核明细"]
        elif phase == "new_revision":
            access.current["复核明细"] = 3
        elif phase == "downgraded":
            access.restricted.add("复核明细")
        return _response(PLAN)

    transport.side_effect = change
    with pytest.raises(Forbidden):
        _ask(access, _plan(pool))
    assert transport.call_count == (0 if phase == "before" else 1)
    access.audit.assert_not_called()


@pytest.mark.parametrize("before", [True, False])
def test_cancellation_stops_planning_without_reader_retry(
    pool, access, transport, before
):
    event = threading.Event()
    if before:
        event.set()

    def stop(*args, **kwargs):
        event.set()
        return _response(PLAN)

    transport.side_effect = stop
    with pytest.raises(provider.GenerationCancelled):
        _ask(access, _plan(pool), event=event)
    assert transport.call_count == (0 if before else 1)
    access.audit.assert_not_called()
