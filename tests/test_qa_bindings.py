"""Bound operations on synthetic linked tables and a document-level date note."""

from unittest.mock import Mock

import pytest

from safety_report import qa_plan_rows
from safety_report.qa_bindings import bind_amount
from safety_report.qa_program import catalog, plan_answer


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setattr(qa_plan_rows, "enabled", lambda: True)


def records(question, fields, *, price=None, notes=()):
    meta = {
        "document_id": "register",
        "document_revision": 1,
        "source": "清单.docx",
        "sha256": "digest",
        "library": "internal",
        "corpus": "project",
    }

    def table(uid, i, items):
        rows = [list(items), list(items.values())]
        return dict(
            meta,
            id=uid,
            kind="table",
            locator=f"body[{i}]",
            table_rows=rows,
            text="\n".join(" | ".join(row) for row in rows),
        )

    entries = {"批号": "RF-9", **fields}
    if price:
        entries["关联价目编号"] = "PL-9"
    pool = [table("batch", 1, entries)]
    if price:
        pool.append(table("price", 2, {"价目编号": "PL-9", **price}))
    for i, note in enumerate(notes, 30):
        pool.append(
            dict(
                meta, id=f"note-{i}", kind="paragraph", locator=f"body[{i}]", text=note
            )
        )
    rows = qa_plan_rows.attach(f"RF-9 {question}", pool, pool[:1], 8, {})
    assert isinstance(rows, qa_plan_rows.PlanRows)
    return rows


def run(rows, *steps, fields=(), action="answer"):
    plan = {"action": action, "fields": list(fields), "steps": list(steps)}
    return plan_answer(rows.query, rows, Mock(return_value=plan), {})


PRICE = {"单价（元/套）": "4.25"}
QUOTE = "按单价计算退回套数的总价是多少？"


def test_rebind_wrong_quantity_by_role_and_price_dimension():
    rows = records(
        QUOTE, {"退回套数": "4", "申请套数": "20", "退回件数": "13"}, price=PRICE
    )
    result = run(rows, {"op": "multiply", "args": ["F3", "F7"]})
    assert rows.trace["typed_binding"] is True
    assert rows.trace["operations"] == ["multiply"]
    last = result["paragraphs"][-1]
    assert "4套 × 4.25元/套 = 17元" in last["text"]
    assert last["evidence_ids"] == ["batch", "price"]


def test_remaining_balance_uses_budget_minus_computed_cost():
    rows = records(
        "预算扣除按单价计算的退回套数总价后剩多少？",
        {"退回套数": "4", "预算(元)": "100"},
        price=PRICE,
    )
    result = run(rows, fields=["F2", "F3"])
    assert rows.trace["operations"] == ["multiply", "subtract"]
    assert "100元 − 17元 = 83元" in result["paragraphs"][-1]["text"]
    assert result["paragraphs"][-1]["evidence_ids"] == ["batch", "price"]


def test_apportion_amount_in_same_row_then_compare_unit_prices():
    rows = records(
        "预算分摊到每套，比单价多多少？",
        {"申请套数": "4", "预算(元)": "100"},
        price=PRICE,
    )
    result = run(rows)
    assert rows.trace["operations"] == ["divide", "subtract"]
    average, difference = result["paragraphs"][-2:]
    assert "100元 ÷ 4套 = 25元/套" in average["text"]
    assert average["evidence_ids"] == ["batch"]
    assert "25元/套 − 4.25元/套 = 20.75元/套" in difference["text"]
    assert difference["evidence_ids"] == ["batch", "price"]


@pytest.mark.parametrize(
    "question, fields, price",
    [
        (QUOTE, {"退回件数": "4"}, PRICE),
        (QUOTE, {"退回套数": "4"}, {**PRICE, "采购价(元/套)": "5"}),
        ("按单价计算退回与申请的总价", {"退回套数": "4", "申请套数": "7"}, PRICE),
        ("预算分摊到每套", {"预算(元)": "50", "申请套数": "3", "退回套数": "1"}, PRICE),
        ("预算分摊到每套", {"预算(元)": "50"}, {**PRICE, "申请套数": "3"}),
        (
            "预算扣除退回套数的总价后剩多少",
            {"预算(万元)": "50", "退回套数": "3"},
            PRICE,
        ),
    ],
)
def test_no_automatic_binding_on_mismatch_or_ambiguity(question, fields, price):
    rows = records(question, fields, price=price)
    cells, _ = catalog(rows)
    assert bind_amount(rows.query, cells, list(cells)) is None


@pytest.mark.parametrize("action", ["answer", "defer"])
def test_unit_price_and_count_cannot_establish_payment(action):
    rows = records("实际付款金额是多少？", {"申请套数": "4"}, price=PRICE)
    result = run(rows, fields=["F2", "F5"] if action == "answer" else [], action=action)
    assert rows.trace["status"] == "insufficient_evidence"
    assert result["sources"] == result["paragraphs"] == []
    assert "实际收付款金额" in result["missing"][0]


def test_direct_record_of_actual_payment_takes_precedence_over_price():
    rows = records(
        "实际付款金额是多少？", {"申请套数": "4", "实际付款金额(元)": "13"}, price=PRICE
    )
    result = run(rows, fields=["F3"])
    assert not result["missing"]
    assert "实际付款金额(元)为13" in result["paragraphs"][0]["text"]
    assert [s["id"] for s in result["sources"]] == ["batch"]


PERCENT = {"op": "percent", "args": ["F2", "F3"]}


@pytest.mark.parametrize(
    "total, precision, expected",
    [("3", "两", "33.33%"), ("8", "2", "12.50%"), ("8", "零", "13%")],
)
def test_user_requested_precision_controls_rounding_and_display(
    total, precision, expected
):
    rows = records(
        f"报到人数占申请人数的比例，保留{precision}位小数",
        {"报到人数": "1", "申请人数": total},
    )
    result = run(rows, PERCENT)
    assert f"≈ {expected}" in result["paragraphs"][-1]["text"]


def test_no_unrequested_rounding_or_reuse_of_rounded_operand():
    counts = {"报到人数": "1", "申请人数": "3"}
    assert run(records("报到人数占申请人数的比例", counts), PERCENT) is None
    rows = records(
        "报到人数占申请人数的比例保留二位小数，再减去基准", {**counts, "基准": "5%"}
    )
    assert run(rows, PERCENT, {"op": "subtract", "args": ["S1", "F4"]}) is None


GAP = {"op": "days", "args": ["F2", "F3"]}
DATES = {"登记日期": "2月27日", "验收日期": "2月29日"}


def test_short_dates_use_and_cite_the_same_documents_footer():
    rows = records(
        "登记日期与验收日期相隔几天？", DATES, notes=["统计截至：2024年2月29日。"]
    )
    result = run(rows, GAP)
    last = result["paragraphs"][-1]
    assert "2024年2月29日" in last["text"] and "晚 2 天" in last["text"]
    assert last["evidence_ids"] == ["batch", "note-30"]
    assert [s["id"] for s in result["sources"]] == last["evidence_ids"]


@pytest.mark.parametrize(
    "notes",
    [
        [],
        ["统计截至：2024年3月1日"],
        ["统计日期：2023年2月28日"],
        ["统计日期：2024年2月29日", "制表日期：2025年2月28日"],
    ],
)
def test_no_unsupported_year_cross_month_or_invalid_date(notes):
    rows = records("登记日期与验收日期相隔几天？", DATES, notes=notes)
    assert run(rows, GAP) is None
    assert rows.trace["status"] == "invalid_plan"


def test_payment_is_a_separate_fact_even_for_an_explicit_calculation():
    rows = records("请计算实际付款金额是多少？", {"申请套数": "4"}, price=PRICE)
    answer = run(rows, {"op": "multiply", "args": ["F2", "F5"]})
    assert answer["paragraphs"] == [] and "实际收付款" in answer["missing"][0]


def test_negative_counts_cannot_be_used_for_a_share():
    rows = records(
        "报到人数占申请人数的比例，保留两位小数", {"报到人数": "-1", "申请人数": "50"}
    )
    assert run(rows, PERCENT) is None


def test_explicit_aggregate_ratio_requires_the_same_rows_in_both_columns():
    from safety_report.qa_bindings import bind_ratio
    from safety_report.qa_program import Cell

    question = "累计交付件数与计划件数相差多少？用累计交付量除以累计生产量，求百分比。"
    cells = {
        "F1": Cell(0, "计划件数", "75"),
        "F2": Cell(1, "交付件数", "40"),
        "F3": Cell(1, "生产件数", "42"),
        "F4": Cell(2, "交付件数", "31"),
        "F5": Cell(2, "生产件数", "41"),
    }
    assert bind_ratio(question, cells) == [
        {"op": "sum", "args": ["F2", "F4"]},
        {"op": "sum", "args": ["F3", "F5"]},
        {"op": "subtract", "args": ["S1", "F1"]},
        {"op": "percent", "args": ["S1", "S2"]},
    ]
    assert bind_ratio(question, {**cells, "F5": Cell(3, "生产件数", "41")}) is None
    assert bind_ratio(question, {**cells, "F6": Cell(0, "计划件数", "90")}) is None
    assert bind_ratio(question.replace("累计生产量", "累计产量"), cells) is None
