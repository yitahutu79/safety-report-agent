"""Exercise planner attachment on synthetic, revision-scoped store results."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest

from safety_report import qa_plan_rows as planner
from safety_report.enterprise_structure import qa_context

QUESTION = "SN-15对应的复核人是谁？"
PROJECT = "项目编号：CX-012 单位名称：恒星制造公司"


@pytest.fixture(autouse=True)
def _open_planner(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    monkeypatch.setenv("ANSHE_QA_PLANNER", "1")


def _chunk(doc, index, text, **extra):
    return {
        "library": "internal",
        "corpus": "project",
        "kind": "paragraph",
        "id": f"{doc}:2:{index}",
        "document_id": doc,
        "document_revision": 2,
        "sha256": sha256(doc.encode()).hexdigest(),
        "source": f"{doc}.docx",
        "locator": f"body[{index}]",
        "text": text,
        **extra,
    }


def _table(doc, index, headers, *rows):
    matrix = [headers, *rows]
    raw = "\n".join(" | ".join(line) for line in matrix)
    return _chunk(doc, index, raw, kind="table", table_rows=matrix, raw_text=raw)


def _start(doc="取样登记"):
    return _table(
        doc, 1, ["样本编号", "关联批号"], ["SN-150", "PB-42"], ["SN-15", "PB-41"]
    )


def _end(doc="复核明细"):
    return _table(doc, 2, ["批号", "复核人"], ["PB-41", "周工"])


def _pair(left=PROJECT, right=PROJECT):
    return [_chunk("取样登记", 0, left), _start(), _chunk("复核明细", 0, right), _end()]


def _decline(pool, hits, question=QUESTION, limit=8):
    before = deepcopy((pool, hits))
    trace = {}
    result = planner.attach(question, pool, hits, limit, trace)
    assert result is hits
    assert before == (pool, hits)
    assert "周工" not in json.dumps(trace, ensure_ascii=False)
    return trace.get("planner", {}).get("status")


def test_two_hops_outside_hits_retain_addresses_and_private_fallback():
    start = _start()
    middle = _table("取样登记", 2, ["原批号", "关联复核编号"], ["PB-41", "JR-51"])
    last = _table("取样登记", 3, ["复核编号", "复核人"], ["JR-51", "周工"])
    unrelated = _table("取样登记", 4, ["客户编号", "姓名"], ["PB-41", "同号客户"])
    pool, hits = [last, unrelated, middle, start], [start]
    before = deepcopy(pool)
    trace = {"engine": "open"}
    question = QUESTION.replace("SN-15", "ＳＮ－１５")
    result = planner.attach(question, pool, hits, 3, trace)
    assert isinstance(result, planner.PlanRows)
    assert result.query == question and result == hits and pool == before
    assert json.dumps(result) == json.dumps(hits)
    assert result.sources == {h["id"]: h for h in (start, middle, last)}
    assert [
        (s.row.uid, s.row.index, s.via, s.parent, s.depth) for s in result.steps
    ] == [
        (start["id"], 2, "sn-15", None, 0),
        (middle["id"], 1, "pb-41", 0, 1),
        (last["id"], 1, "jr-51", 1, 2),
    ]
    assert result.steps[-1].row.fields[-1] == ("复核人", "周工")
    assert result.trace is trace["planner"]
    assert trace["planner"] == {"status": "prepared", "rows": 3, "hops": 2, "cells": 6}


@pytest.mark.parametrize("identity", [PROJECT, "恒星制造公司 测量台账 2026年8月3日"])
def test_independently_scoped_documents_may_link(identity):
    pool = _pair(identity, identity)
    result = planner.attach(QUESTION, pool, [pool[1]], 8, {})
    assert isinstance(result, planner.PlanRows)
    assert [s.row.uid for s in result.steps] == [pool[1]["id"], pool[3]["id"]]


@pytest.mark.parametrize(
    "left,right",
    [
        ("", ""),
        (PROJECT, ""),
        (PROJECT, PROJECT.replace("012", "013")),
        (PROJECT, PROJECT.replace("恒星", "云海")),
        (PROJECT, PROJECT + " 项目编号：CX-099"),
        (PROJECT, PROJECT + " 已作废"),
        ("恒星制造公司 测量台账 2026年8月3日", "恒星制造公司 复核台账 2026年8月4日"),
        ("恒星制造公司 测量台账 2026年8月3日", "云海制造公司 复核台账 2026年8月3日"),
    ],
)
def test_reused_business_number_does_not_prove_shared_scope(left, right):
    pool = _pair(left, right)
    _decline(pool, [pool[1]])


def test_cross_sheet_uses_physical_rows_and_rejects_hidden_cell():
    rows = []
    for sheet, (title, key, field, first, second) in enumerate(
        [
            ("取样", "样本编号", "关联批号", "SN-15", "PB-41"),
            ("复核", "批号", "复核人", "PB-41", "周工"),
        ],
        1,
    ):
        for n, (a, b) in enumerate(((key, field), (first, second)), 1):
            rows.append(
                _chunk(
                    "手册",
                    len(rows),
                    f"A{n}={a} | C{n}={b}",
                    source="手册.xlsx",
                    sheet_index=sheet,
                    sheet_name=title,
                    locator=f"xl/worksheets/sheet{sheet}.xml:row[{n}]",
                )
            )
    pool = qa_context(rows)
    result = planner.attach(QUESTION, pool, [pool[1]], 8, {})
    assert isinstance(result, planner.PlanRows)
    assert [(s.row.uid, s.row.index) for s in result.steps] == [
        (pool[1]["id"], 0),
        (pool[3]["id"], 0),
    ]
    assert result.steps[-1].row.fields == (("批号", "PB-41"), ("复核人", "周工"))
    pool[3]["text"] = "复核\n批号=PB-41"
    _decline(pool, [pool[1]])


@pytest.mark.parametrize(
    "engine,review,enabled",
    [
        ("native", "1", "1"),
        ("bge", "1", "1"),
        ("open", "0", "1"),
        ("open", "1", "0"),
    ],
)
def test_disabled_paths_retain_original_hits(monkeypatch, engine, review, enabled):
    monkeypatch.setenv("ANSHE_QA_ENGINE", engine)
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", review)
    monkeypatch.setenv("ANSHE_QA_PLANNER", enabled)
    pool = _pair()
    assert _decline(pool, [pool[1]]) is None


@pytest.mark.parametrize(
    "question",
    [
        "复核人是谁？",
        "SN-1500对应的复核人是谁？",
        "SN-15和NO-98分别由谁复核？",
        "仅查" + QUESTION,
        "根据《取样登记》" + QUESTION,
        "根据取样登记查" + QUESTION,
        "根据复核明细查" + QUESTION,
        QUESTION + "不含外部资料",
        QUESTION + "问" * 500,
    ],
)
def test_missing_anchors_and_user_scope_restrictions(question):
    pool = _pair()
    _decline(pool, [pool[1]], question)


@pytest.mark.parametrize(
    "change",
    [
        {"library": "public"},
        {"article_label": "第一条"},
        {"qa_named_source": True},
        {"qa_datasheet": True},
        {"qa_transport": True},
        {"qa_followup": "period"},
        {"qa_followup": "event"},
    ],
)
def test_routed_hits_keep_their_own_path(change):
    pool = _pair()
    _decline(pool, [pool[1] | change])


@pytest.mark.parametrize(
    "change",
    [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"article_label": "第一条"},
        {"document_revision": 1},
        {"sha256": "b" * 64},
        {"source": "旧版.docx"},
        {"table_group": "分组"},
        {"table_overflow": True},
        {"offset": 1},
        {"text": "只显示编号"},
        {"raw_text": "与表格不符"},
        {"table_rows": [["批号", "复核人"], None]},
    ],
)
def test_unavailable_or_ambiguous_word_record_cannot_extend_chain(change):
    pool = _pair()
    pool[-1].update(change)
    _decline(pool, [pool[1]])


def test_duplicate_and_conflicting_keys_never_pick_first_candidate():
    start, end = _start(), _end("取样登记")
    _decline([start, end, dict(end)], [start])
    _decline([start, end, _start("其他项目")], [start])
    duplicate = _table("取样登记", 3, ["批号", "复核人"], ["PB-41", "陈工"])
    _decline([start, end, duplicate], [start])
    reordered = _table("取样登记", 4, ["复核人", "批号"], ["陈工", "PB-41"])
    _decline([start, end, reordered], [start])


def test_all_budgets_fall_back_without_truncating_the_chain(monkeypatch):
    pool = [_start(), _end("取样登记")]
    hits = [pool[0]]
    assert _decline(pool, hits, limit=1) == "traversal_limit"
    for name, cap, reason in [
        ("MAX_HOPS", 0, "traversal_limit"),
        ("MAX_ROWS", 1, "traversal_limit"),
        ("MAX_CELLS", 3, "cell_limit"),
        ("MAX_SCAN", 2, "index_unavailable"),
    ]:
        with monkeypatch.context() as patch:
            patch.setattr(planner, name, cap)
            assert _decline(pool, hits) == reason
    wide = _table(
        "取样登记",
        2,
        ["批号", *[f"列{i}" for i in range(20)]],
        ["PB-41", *(["长" * 100] * 20)],
    )
    assert _decline([pool[0], wide], hits) == "context_limit"


def test_single_record_only_attached_for_a_calculation():
    row = _table("称量登记", 1, ["样本编号", "件数", "单价（元）"], ["SN-15", "5", "4"])
    _decline([row], [row], "SN-15对应什么？")
    result = planner.attach("SN-15的总价是多少？", [row], [row], 1, {})
    assert isinstance(result, planner.PlanRows)
    assert len(result.steps) == 1 and result.steps[0].parent is None


def test_structured_review_does_not_enable_planning_without_explicit_switch(
    monkeypatch,
):
    monkeypatch.delenv("ANSHE_QA_PLANNER", raising=False)
    pool = _pair()
    _decline(pool, [pool[1]])


def test_exact_column_pair_selects_only_one_variant_and_keeps_both_filter_values():
    from safety_report.qa_program import execute

    start = _table(
        "调度",
        1,
        ["指派单号", "站点", "服务类型"],
        ["JC-021", "蓝湾站", "晨间快车"],
        ["JC-022", "蓝湾站", "夜间快车"],
    )
    end = _table(
        "调度", 2, ["指派单号", "调度员"], ["JC-021", "秦工"], ["JC-022", "郑工"]
    )
    question = "蓝湾站夜间快车的调度员是谁？"
    fields = planner.attach(question, [start, end], [start], 8, {})
    assert isinstance(fields, planner.PlanRows)
    answer = execute(
        question, fields, {"action": "answer", "fields": ["F5"], "steps": []}
    )
    body = "".join(r["text"] for r in answer["paragraphs"])
    assert all(t in body for t in ("蓝湾站", "夜间快车", "JC-022", "郑工"))
    assert "晨间快车" not in body and "秦工" not in body


def _shop_group(query, *, second="OF-903", name="沐川书舍", amount="9"):
    records = _table(
        "销售",
        1,
        ["流水编号", "经销网点", "交货件数"],
        ["OF-501", "沐川书舍", "15"],
        [second, name, amount],
        ["OF-904", "沐川书舍东馆", "88"],
    )
    return planner.attach(query, [records], [records], 8, {})


@pytest.mark.parametrize("name", ["全部", "一个"])
def test_nonunique_business_label_needs_explicit_group(name):
    rows = _shop_group(f"沐川书舍{name}的交货件数是多少？")
    assert not isinstance(rows, planner.PlanRows)


def test_expand_omitted_peers_of_named_measure_and_calculate_sum():
    from unittest.mock import Mock

    from safety_report.qa_program import plan_answer

    rows = _shop_group("沐川书舍各笔交货件数分别是多少，合计多少件？")
    assert isinstance(rows, planner.PlanRows)
    assert [s.row.index for s in rows.steps] == [1, 2]
    incomplete = {"fields": ["F3"], "steps": [], "action": "answer"}
    result = plan_answer(rows.query, rows, Mock(return_value=incomplete), {})
    assert result and rows.trace["group_binding"]
    text = "".join(p["text"] for p in result["paragraphs"])
    assert all(v in text for v in ("OF-501", "OF-903", "24件"))
    assert "OF-904" not in text


def test_repeated_group_rejects_nonunique_business_codes():
    rows = _shop_group("沐川书舍的交货件数合计多少件？", second="OF-501")
    assert not isinstance(rows, planner.PlanRows)


@pytest.mark.parametrize("amount", ["待定", "7公斤", ""])
def test_incomplete_or_conflicting_group_units_cannot_be_totalled(amount):
    from unittest.mock import Mock

    from safety_report.qa_program import plan_answer

    rows = _shop_group("沐川书舍的交货件数合计多少件？", amount=amount)
    plan = {"fields": ["F3"], "steps": [], "action": "answer"}
    assert plan_answer(rows.query, rows, Mock(return_value=plan), {}) is None


def test_adjacent_table_note_is_cited_in_arithmetic_and_kept_in_acl_scope():
    from safety_report.qa_program import catalog, execute

    doc = _table("出库", 1, ["流水编号", "领用件数", "退回件数"], ["PL-003", "44", "6"])
    note = _chunk("出库", 2, "净领用件数需扣除退回件数。")
    extra = _chunk("出库", 3, "其他说明不计入本表。")
    q = "PL-003扣除退回件数后净领用件数是多少件？"
    rows = planner.attach(q, [doc, note, extra], [doc], 8, {})
    assert isinstance(rows, planner.PlanRows)
    assert set(rows.sources) == {doc["id"], note["id"]}
    _, evidence = catalog(rows)
    assert evidence[0]["table_note"] == {"locator": "body[2]", "text": note["text"]}
    plan = {
        "fields": [],
        "steps": [{"op": "subtract", "args": ["F2", "F3"]}],
        "action": "answer",
    }
    last = execute(q, rows, plan)["paragraphs"][-1]
    assert "38件" in last["text"]
    assert last["evidence_ids"] == [doc["id"], note["id"]]
