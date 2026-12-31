"""Clock differences through the planner, using only synthetic Word records."""

from unittest.mock import Mock

import pytest

from safety_report import qa_plan_rows
from safety_report.qa_program import execute, plan_answer

QUESTION = "GD-87 的实际到时与计划到时相差多少分钟？"


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setattr(qa_plan_rows, "enabled", lambda: True)


def document(name, fields, title=None):
    meta = {
        "library": "internal",
        "corpus": "project",
        "document_id": name,
        "document_revision": 1,
        "source": f"{name}.docx",
        "sha256": f"digest-{name}",
    }
    pool = []
    if title:
        pool.append(
            dict(
                meta,
                id=f"{name}-title",
                kind="paragraph",
                locator="body[0]",
                text=title,
            )
        )
    matrix = [list(fields), list(fields.values())]
    pool.append(
        dict(
            meta,
            id=name,
            kind="table",
            locator="body[1]",
            text="\n".join(" | ".join(row) for row in matrix),
            table_rows=matrix,
        )
    )
    return pool


def attach(pool, question=QUESTION):
    hits = [next(row for row in pool if row["kind"] == "table")]
    rows = qa_plan_rows.attach(question, pool, hits, 8, {})
    assert isinstance(rows, qa_plan_rows.PlanRows)
    assert rows == hits
    return rows


def answer(rows, left="F3", right="F2", op="subtract"):
    plan = {
        "action": "answer",
        "fields": [],
        "steps": [{"op": op, "args": [left, right]}],
    }
    result = plan_answer(rows.query, rows, Mock(return_value=plan), {})
    if result is None:
        assert rows.trace["status"] == "invalid_plan"
        with pytest.raises(ValueError):
            execute(rows.query, rows, plan)
    else:
        assert result == execute(rows.query, rows, plan)
        assert not result["missing"]
    return result


@pytest.mark.parametrize(
    "question, actual, minutes, later",
    [
        ("GD-87 的实际到时早于计划到时多少分钟？", "08:46", 16, "计划到时"),
        ("GD-87 的实际到时晚于计划到时多少分钟？", "09:21", 19, "实际到时"),
        ("GD-87 的计划到时和实际到时相隔几分钟？", "09:02", 0, None),
    ],
)
def test_joined_clocks_cite_each_date_and_every_row_in_the_path(
    question, actual, minutes, later
):
    pool = document(
        "schedule",
        {"工单号": "GD-87", "派车单号": "PC-21", "计划到时": "09:02"},
        "松林物流中心 调度登记表 2024年2月29日",
    ) + document(
        "arrival",
        {"派车单号": "PC-21", "实际到时": actual},
        "松林物流中心 到达登记表 2024年2月29日",
    )
    rows = attach(pool, question)
    result = answer(rows, "F5", "F3")
    *facts, difference = result["paragraphs"]
    if later:
        assert difference["text"].startswith(later)
        assert f"晚 {minutes} 分钟" in difference["text"]
    else:
        assert "相差 0 分钟" in difference["text"]
    assert "2024-02-29" in difference["text"]
    ids = {"schedule", "schedule-title", "arrival", "arrival-title"}
    assert set(difference["evidence_ids"]) == ids
    assert {s["id"] for s in result["sources"]} == ids
    assert "GD-87" in facts[0]["text"] and "PC-21" in facts[0]["text"]
    assert "PC-21" in facts[1]["text"] and actual in facts[1]["text"]
    assert {"schedule", "arrival"} <= set(facts[1]["evidence_ids"])


def test_comparison_with_cutoff_uses_clock_order_even_with_reversed_arguments():
    fields = {"工单号": "GD-87", "截止时间": "09:02", "实际到时": "08:46"}
    question = "GD-87 的实际到时比截止时间早几分钟？"
    rows = attach(document("log", fields, "业务日期 2024-02-29"), question)
    first = answer(rows, "F2", "F3")["paragraphs"][-1]
    second = answer(rows, "F3", "F2")["paragraphs"][-1]
    assert first == second
    assert "晚 16 分钟" in first["text"]
    assert set(first["evidence_ids"]) == {"log", "log-title"}


def test_same_dated_title_cannot_join_records_from_different_projects():
    pool = document(
        "schedule",
        {"工单号": "GD-87", "派车单号": "PC-21", "计划到时": "09:02"},
        "松林物流中心 项目编号 DR-101 2024年2月29日",
    ) + document(
        "arrival",
        {"派车单号": "PC-21", "实际到时": "09:18"},
        "松林物流中心 项目编号 DR-102 2024年2月29日",
    )
    rows = attach(pool)
    assert [step.row.uid for step in rows.steps] == ["schedule"]
    assert not {"arrival", "arrival-title"} & rows.sources.keys()


@pytest.mark.parametrize("change", [{"document_revision": 2}, {"sha256": "other"}])
def test_mixed_title_and_table_revisions_keep_original_hits(change):
    pool = document(
        "log",
        {"工单号": "GD-87", "计划到时": "09:02", "实际到时": "09:18"},
        "松林物流中心 到达登记表 2024年2月29日",
    )
    pool[0].update(change)
    hits = [pool[1]]
    assert qa_plan_rows.attach(QUESTION, pool, hits, 8, {}) is hits


def test_join_does_not_supply_missing_day_for_another_records_clock():
    pool = document(
        "schedule",
        {"工单号": "GD-87", "派车单号": "PC-21", "计划到时": "23:52"},
        "松林物流中心 项目编号 DR-101 2024年2月29日",
    ) + document(
        "arrival",
        {"派车单号": "PC-21", "实际到时": "00:08"},
        "单位名称 松林物流中心 项目编号 DR-101",
    )
    rows = attach(pool)
    assert [step.row.uid for step in rows.steps] == ["schedule", "arrival"]
    assert answer(rows, "F5", "F3") is None


@pytest.mark.parametrize(
    "planned, actual, context, minutes",
    [
        ("09:52", "10:08", {"日期": "2024-02-29"}, 16),
        ("23:52", "00:08", {"日期": "2024-02-29"}, 1424),
        ("2024-02-29 23:52", "2024-03-01 00:08", {}, 16),
        ("2024-02-28 23:52", "2024-03-01 00:08", {}, 1456),
    ],
)
def test_date_column_or_complete_timestamps_determine_elapsed_minutes(
    planned, actual, context, minutes
):
    fields = {"工单号": "GD-87", "计划到时": planned, "实际到时": actual, **context}
    result = answer(attach(document("log", fields)))
    difference = result["paragraphs"][-1]
    assert f"晚 {minutes} 分钟" in difference["text"]
    assert difference["evidence_ids"] == ["log"]


@pytest.mark.parametrize(
    "context",
    [
        {},
        {"日期": "2月29日"},
        {"日期": "2023-02-29"},
        {"日期": "2024-02-29", "班次": "夜班"},
        {"开始日期": "2024-02-29", "结束日期": "2024-03-01"},
    ],
)
def test_bare_clocks_need_one_unambiguous_full_date(context):
    fields = {"工单号": "GD-87", "计划到时": "23:52", "实际到时": "00:08", **context}
    assert answer(attach(document("log", fields))) is None


def test_two_disagreeing_business_dates_cannot_anchor_clocks():
    fields = {"工单号": "GD-87", "计划到时": "08:46", "实际到时": "09:02"}
    heading, table = document("log", fields, "业务日期 2024-02-29")
    other = dict(heading, id="other", locator="body[1]", text="业务日期 2024-03-01")
    table["locator"] = "body[2]"
    assert answer(attach([heading, other, table])) is None


def test_compact_clock_digits_must_not_be_subtracted_as_decimals():
    fields = {"工单号": "GD-87", "计划到时": "0855", "实际到时": "0911"}
    assert answer(attach(document("log", fields, "业务日期 2024-02-29"))) is None


@pytest.mark.parametrize(
    "label, value",
    [
        ("实际到时", "24:00"),
        ("实际到时", "09:60"),
        ("实际到时", "09:2"),
        ("实际到时", "09:02 或 09:12"),
        ("实际到时", "09:02 UTC"),
        ("实际到时", "2024-02-29 09:02+08:00"),
        ("实际到时", "16分钟"),
        ("耗时", "09:02"),
    ],
)
def test_bad_ambiguous_zoned_or_duration_values_defer(label, value):
    fields = {
        "工单号": "GD-87",
        "计划到时": "08:46",
        label: value,
        "日期": "2024-02-29",
    }
    rows = attach(document("log", fields), QUESTION.replace("实际到时", label))
    assert answer(rows) is None


@pytest.mark.parametrize(
    "actual, context",
    [
        ("2024-02-29 09:18", {"时区": "UTC"}),
        ("2024-02-2909:18", {}),
        ("2024-02-29T T09:18", {}),
    ],
)
def test_full_dates_do_not_excuse_ambiguous_times(actual, context):
    fields = {
        "工单号": "GD-87",
        "计划到时": "2024-02-29 09:02",
        "实际到时": actual,
        **context,
    }
    assert answer(attach(document("log", fields))) is None


@pytest.mark.parametrize(
    "question, fields, op, expected",
    [
        (
            "GD-87 的发货日期和到货日期相隔几天？",
            {"发货日期": "2024-02-28", "到货日期": "2024-03-01"},
            "days",
            "晚 2 天",
        ),
        (
            "GD-87 的发货件数比到货件数多多少？",
            {"发货件数": "31", "到货件数": "14"},
            "subtract",
            "17件",
        ),
        (
            "GD-87 的计划耗时比实际耗时多几分钟？",
            {"计划耗时": "20分钟", "实际耗时": "4分钟"},
            "subtract",
            "16分钟",
        ),
    ],
)
def test_calendar_and_quantity_differences_keep_their_units(
    question, fields, op, expected
):
    rows = attach(document("log", {"工单号": "GD-87", **fields}), question)
    result = answer(rows, "F2", "F3", op)
    assert expected in result["paragraphs"][-1]["text"]


LOAN_QUESTION = "栖霞书屋的归还时间比借出时间晚几分钟？"
LOAN_TITLE = "青石阅读中心 项目编号 BK-92 2025年11月19日"


def test_clock_fields_alone_cannot_answer_elapsed_time():
    fields = {"工单号": "GD-87", "计划到时": "09:02", "实际到时": "09:18"}
    rows = attach(
        document("log", fields, "业务日期 2024-02-29"),
        "GD-87 的实际到时早于计划到时多少分钟？",
    )
    plan = {"action": "answer", "fields": ["F2", "F3"], "steps": []}
    assert plan_answer(rows.query, rows, Mock(return_value=plan), {}) is None


def test_clock_heading_must_precede_table():
    fields = {"工单号": "GD-87", "计划到时": "09:02", "实际到时": "09:18"}
    title, table = document("log", fields, "业务日期 2024-02-29")
    title["locator"] = "body[2]"
    assert answer(attach([table, title])) is None


def test_conflicting_clock_dates_cannot_be_used():
    fields = {
        "工单号": "GD-87",
        "计划到时": "09:02",
        "实际到时": "09:18",
        "日期": "2024-03-01",
    }
    assert answer(attach(document("log", fields, "业务日期 2024-02-29"))) is None


def test_work_start_time_is_distinct_from_work_duration():
    fields = {"工单号": "GD-87", "派工时间": "09:56", "开工时间": "10:24"}
    result = answer(
        attach(
            document("dispatch", fields, "业务日期 2024-02-29"),
            "GD-87 从派工时间到开工时间过了多久？",
        )
    )
    assert "晚 28 分钟" in result["paragraphs"][-1]["text"]


def loan_records(location="地点"):
    return document(
        "return",
        {location: "栖霞书屋", "来源借阅单": "JR-435", "归还时间": "14:13"},
        LOAN_TITLE,
    ) + document("loan", {"借阅单号": "JR-435", "借出时间": "13:46"}, LOAN_TITLE)


@pytest.mark.parametrize("location", ["地点", "点位", "位置"])
def test_unique_location_follows_typed_source_slip_to_clock(location):
    rows = attach(loan_records(location), LOAN_QUESTION)
    assert [(s.row.uid, s.parent) for s in rows.steps] == [
        ("return", None),
        ("loan", 0),
    ]
    result = answer(rows, "F3", "F5")
    returned, borrowed, elapsed = result["paragraphs"]
    assert "栖霞书屋" in returned["text"] and "JR-435" in returned["text"]
    assert "JR-435" in borrowed["text"] and "13:46" in borrowed["text"]
    assert "晚 27 分钟" in elapsed["text"]
    assert set(elapsed["evidence_ids"]) == {
        "return",
        "return-title",
        "loan",
        "loan-title",
    }


def test_repeated_location_does_not_choose_one_return():
    pool = loan_records("位置")
    pool += document(
        "another-return",
        {"位置": "栖霞书屋", "来源借阅单": "JR-436", "归还时间": "15:05"},
        LOAN_TITLE,
    )
    hits = [pool[1]]
    assert qa_plan_rows.attach(LOAN_QUESTION, pool, hits, 8, {}) is hits


@pytest.mark.parametrize(
    "key, value, title",
    [
        ("采购单号", "JR-435", LOAN_TITLE),
        ("借阅单号", "JR-435", LOAN_TITLE.replace("BK-92", "BK-93")),
        ("借阅单号", "JR-4350", LOAN_TITLE),
    ],
)
def test_location_join_ignores_wrong_slip_type_project_or_inexact_key(
    key, value, title
):
    decoy = document("other", {key: value, "借出时间": "08:00"}, title)
    pool = loan_records("点位")
    rows = attach(pool[:2] + decoy + pool[2:], LOAN_QUESTION)
    assert [s.row.uid for s in rows.steps] == ["return", "loan"]
    assert not {"other", "other-title"} & rows.sources.keys()
    result = answer(rows, "F3", "F5")
    assert "晚 27 分钟" in result["paragraphs"][-1]["text"]
