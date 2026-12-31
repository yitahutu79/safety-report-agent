"""Exercise the table reader boundary without a provider, files or retrieval."""

from unittest.mock import Mock

import pytest

from safety_report.provider import ModelDeadlineExceeded, ModelRequestTimeout
from safety_report.qa_plan_rows import PlanRows, Record, Step
from safety_report.qa_program import catalog, execute, plan_answer, schema


def rows_for(question, *records):
    sources, steps = {}, []
    for uid, parent, fields in records:
        sources[uid] = {
            "id": uid,
            "source": f"{uid}.docx",
            "locator": "body[1]",
            "text": "原始表中的其他数据",
        }
        index = 1 + sum(step.row.uid == uid for step in steps)
        record = Record(uid, index, tuple(fields.items()), ("project", "demo"))
        via = next(record.identifiers())[1]
        depth = 0 if parent is None else steps[parent].depth + 1
        steps.append(Step(record, via, parent, depth))
    return PlanRows([sources[records[0][0]]], question, steps, sources, {})


def order(question="AO-9 两批合计数量及总价是多少？"):
    return rows_for(
        question,
        ("order", None, {"订单编号": "AO-9", "关联批次号": "LT-4", "备注": "待定"}),
        (
            "lot",
            0,
            {"批次号": "LT-4", "甲数量(件)": "2", "乙数量": "8件", "价目编号": "PR-3"},
        ),
        ("price", 1, {"价目编号": "PR-3", "单价（元/件）": "4.50", "供应商号": "SN-2"}),
        ("supplier", 2, {"供应商号": "SN-2", "名称": "北区仓库"}),
    )


def operation(op, *args):
    return {"op": op, "args": list(args)}


def select(*steps, fields=()):
    return {"action": "answer", "fields": list(fields), "steps": list(steps)}


TOTAL = operation("sum", "F4", "F5")
COST = operation("multiply", "S1", "F8")


@pytest.mark.parametrize("field", ["编号牌", "条码标签", "编码格式", "号码牌"])
def test_whole_column_following_possessive_is_not_a_second_identifier(field):
    question = f"S-4 这批材料的{field}是什么？"
    rows = rows_for(question, ("row", None, {"材料编号": "S-4", field: "蓝色"}))
    answer = execute(question, rows, select(fields=["F2"]))
    assert "蓝色" in answer["paragraphs"][0]["text"]
    assert not answer["missing"]


def test_literal_label_does_not_hide_an_independent_missing_identifier():
    question = "S-4 的物料的编码格式是什么，合同编号是什么？"
    rows = rows_for(question, ("row", None, {"材料编号": "S-4", "编码格式": "三位数字"}))
    answer = execute(question, rows, select(fields=["F2"]))
    assert len(answer["missing"]) == 1 and "合同编号" in answer["missing"][0]


def test_catalog_exposes_only_addressable_cells_and_preserves_original_values():
    cells, evidence = catalog(order())
    assert list(cells) == [f"F{i}" for i in range(1, 12)]
    assert (cells["F8"].step, cells["F8"].label, cells["F8"].text) == (
        2,
        "单价（元/件）",
        "4.50",
    )
    assert evidence[0]["text"] == "F1 订单编号=AO-9 | F2 关联批次号=LT-4"
    assert [e["id"] for e in evidence] == ["order", "lot", "price", "supplier"]
    assert all("其他数据" not in e["text"] for e in evidence)


def test_schema_is_closed_and_limited_to_current_cell_and_result_handles():
    response = schema(2)["json_schema"]
    spec = response["schema"]
    assert response["strict"] and not spec["additionalProperties"]
    assert (
        set(spec["required"])
        == set(spec["properties"])
        == {"action", "fields", "steps"}
    )
    fields, steps = spec["properties"]["fields"], spec["properties"]["steps"]
    assert fields["items"]["enum"] == ["F1", "F2"]
    assert fields["maxItems"] == 12 and steps["maxItems"] == 5
    step = steps["items"]
    assert not step["additionalProperties"]
    assert set(step["required"]) == set(step["properties"]) == {"op", "args"}
    args = step["properties"]["args"]
    assert args["maxItems"] == 8
    assert args["items"]["enum"] == ["F1", "F2", "S1", "S2", "S3", "S4"]


@pytest.mark.parametrize("count", [0, -1, 49, True, "2", 1.0])
def test_schema_rejects_invalid_or_over_budget_cell_count(count):
    with pytest.raises(ValueError):
        schema(count)


def test_two_calculations_cite_each_join_and_exclude_unselected_source():
    rows = order()
    answer = execute(rows.query, rows, select(TOTAL, COST))
    assert not answer["missing"]
    assert [s["id"] for s in answer["sources"]] == ["order", "lot", "price"]
    *direct, subtotal, total = answer["paragraphs"]
    assert [p["evidence_ids"] for p in direct] == [
        ["order"],
        ["order", "lot"],
        ["order", "lot", "price"],
    ]
    assert "LT-4" in direct[0]["text"] and "PR-3" in direct[1]["text"]
    assert "10件" in subtotal["text"] and subtotal["evidence_ids"] == ["order", "lot"]
    assert "45元" in total["text"] and total["evidence_ids"] == [
        "order",
        "lot",
        "price",
    ]


def test_lookup_without_math_cites_entire_three_hop_chain():
    rows = order("AO-9 的供应商名称是什么？")
    answer = execute(rows.query, rows, select(fields=["F11"]))
    last = answer["paragraphs"][-1]
    assert "北区仓库" in last["text"]
    assert last["evidence_ids"] == ["order", "lot", "price", "supplier"]


def test_two_rows_in_one_table_are_distinct_inputs_but_share_one_citation():
    rows = rows_for(
        "K-7 和 K-8 合计多少人？",
        ("t", None, {"工单号": "K-7", "人数": "3人"}),
        ("t", None, {"工单号": "K-8", "人数": "2人"}),
    )
    result = execute(rows.query, rows, select(operation("sum", "F2", "F4")))
    assert result["sources"] == [rows.sources["t"]]
    first, second, total = result["paragraphs"]
    assert "K-7" in first["text"] and "K-8" in second["text"]
    assert "5人" in total["text"] and total["evidence_ids"] == ["t"]


def test_duplicate_join_target_cannot_be_attributed_to_one_column():
    rows = rows_for(
        "K-7 的发货仓库是哪里？",
        ("a", None, {"工单号": "K-7", "发货单号": "J-1", "收货单号": "J-1"}),
        ("b", 0, {"发货单号": "J-1", "发货仓库": "一号库"}),
    )
    with pytest.raises(ValueError):
        execute(rows.query, rows, select(fields=["F5"]))


@pytest.mark.parametrize(
    "question, op, a, b, expected",
    [
        ("扣除已付后余款多少元", "subtract", "50.1元", "40.2元", "9.9元"),
        ("合格人数占比是多少", "percent", "3人", "8人", "37.5%"),
        ("两次验收相隔几天", "days", "2024-03-01", "2024年2月28日", "2 天"),
        ("两次验收相隔几天", "days", "2024-03-01", "2024年3月1日", "同一天"),
        ("哪天最早", "min", "2024-02-01", "2024-01-30", "最早的是 2024年1月30日"),
        ("最大数量是多少", "max", "9张", "11张", "最大的是 11张"),
    ],
)
def test_calculations(question, op, a, b, expected):
    rows = rows_for(f"K-7 {question}？", ("t", None, {"编号": "K-7", "甲": a, "乙": b}))
    result = execute(rows.query, rows, select(operation(op, "F2", "F3")))
    assert expected in result["paragraphs"][-1]["text"]
    assert result["paragraphs"][-1]["evidence_ids"] == ["t"]


@pytest.mark.parametrize(
    "a, b",
    [("1", "3"), ("0", "0"), ("2", "0"), ("5件", "10"), ("约2", "10"), ("4至7", "10")],
)
def test_decline_inexact_or_ambiguous_rate_even_when_direct_field_is_valid(a, b):
    rows = rows_for(
        "K-7 工段和合格人数占比是多少？",
        ("t", None, {"编号": "K-7", "合格（人）": a, "总数（人）": b, "工段": "甲"}),
    )
    plan = select(operation("percent", "F2", "F3"), fields=["F4"])
    assert plan_answer(rows.query, rows, Mock(return_value=plan), {}) is None
    assert rows.trace["status"] == "invalid_plan"


def test_limit_each_argument_list_and_unique_cells_across_the_entire_plan():
    fields = {"编号": "K-7", **{f"区域{i}": "1人" for i in range(13)}}
    rows = rows_for("K-7 全部区域合计多少人？", ("t", None, fields))
    refs = [f"F{i}" for i in range(2, 15)]
    first = operation("sum", *refs[:8])
    plan = select(first, operation("sum", "S1", *refs[8:12]))
    assert "12人" in execute(rows.query, rows, plan)["paragraphs"][-1]["text"]
    with pytest.raises(ValueError):
        execute(rows.query, rows, select(operation("sum", *refs[:9])))
    with pytest.raises(ValueError):
        execute(rows.query, rows, select(first, operation("sum", "S1", *refs[8:])))


@pytest.mark.parametrize(
    "plan",
    [
        None,
        [],
        {},
        {"action": "answer"},
        select() | {"answer": "任意答案"},
        select() | {"steps": {}},
        select() | {"fields": "F4"},
        select(None),
        select({"op": "sum"}),
        select(TOTAL | {"value": 25}),
        select(fields=["F4"]),
        select(fields=["S1"]),
        select(fields=[[]]),
        select(TOTAL, fields=["F4", "F4"]),
        select(TOTAL, fields=["F99"]),
        select(operation("eval", "F4", "F5")),
        select(operation("sum", "F4", 2)),
        select(operation("sum", "F4", "F4")),
        select(operation("sum", "F4")),
        select(operation("sum", "S1", "F5")),
        select(operation("sum", "F4", "S2"), TOTAL),
        select(operation("sum", "F4", "F8")),
        select(operation("sum", "F4", "F1")),
        select(TOTAL, operation("sum", "S1", "F4")),
        select(TOTAL, TOTAL, operation("sum", "S1", "S2")),
        select(*([TOTAL] * 6)),
        select(TOTAL, operation("multiply", "S1", "F99")),
    ],
)
def test_reject_malformed_plans_without_partial_results(plan):
    rows = order()
    with pytest.raises(ValueError):
        execute(rows.query, rows, plan)
    assert plan_answer(rows.query, rows, Mock(return_value=plan), {}) is None
    assert rows.trace["status"] == "invalid_plan"


def test_reject_wrong_question_or_omitted_named_row():
    rows = order()
    with pytest.raises(ValueError):
        execute("AO-8 的总价是多少？", rows, select(TOTAL, COST))
    rows = order("AO-9 和 ZZ-2 的总数是多少？")
    with pytest.raises(ValueError):
        execute(rows.query, rows, select(TOTAL))


def test_numeric_identifiers_are_never_scalar_multipliers():
    rows = rows_for(
        "AO-9 相乘的结果是多少？",
        ("a", None, {"编号": "AO-9", "员工编号": "123", "数量": "4件"}),
    )
    with pytest.raises(ValueError):
        execute(rows.query, rows, select(operation("multiply", "F2", "F3")))


def test_difference_is_not_an_answer_to_explicit_sum():
    rows = order("AO-9 甲乙两批合计多少件？")
    with pytest.raises(ValueError):
        execute(rows.query, rows, select(operation("subtract", "F5", "F4")))


def test_provider_gets_only_catalog_and_runtime_schema_count():
    rows = order()
    provider = Mock(return_value=select(TOTAL, COST))
    config, cancel = {"model": "local"}, object()
    result = plan_answer(rows.query, rows, provider, config, cancel)
    assert result == execute(rows.query, rows, select(TOTAL, COST))
    provider.assert_called_once()
    _, payload, options = provider.call_args.args
    assert payload == {"question": rows.query, "evidence": catalog(rows)[1]}
    assert options == {"model": "local", "qa_plan_cells": 11}
    assert config == {"model": "local"}
    assert provider.call_args.kwargs["cancel_event"] is cancel
    assert rows.trace["status"] == "executed"
    assert rows.trace["operations"] == ["sum", "multiply"]


@pytest.mark.parametrize("error", [ModelDeadlineExceeded, ModelRequestTimeout])
def test_timeout_is_propagated_without_retry_or_fallback(error):
    rows = order()
    provider = Mock(side_effect=error("timeout"))
    with pytest.raises(error):
        plan_answer(rows.query, rows, provider, {})
    provider.assert_called_once()
    assert rows.trace.get("status") != "invalid_plan"


def test_defer_invalid_response_and_unsupported_intent_preserve_fallback_hits():
    rows = order()
    before = list(rows)
    provider = Mock(return_value={"action": "defer", "fields": [], "steps": []})
    assert plan_answer(rows.query, rows, provider, {}) is None
    assert rows.trace["status"] == "deferred"
    provider.side_effect = ValueError("invalid JSON")
    assert plan_answer(rows.query, rows, provider, {}) is None
    assert rows.trace["status"] == "invalid_plan"
    assert list(rows) == before
    unsupported = order("AO-9 验收间隔几个工作日？")
    assert plan_answer(unsupported.query, unsupported, provider, {}) is None
    assert unsupported.trace["status"] == "unsupported_intent"
    assert provider.call_count == 2
