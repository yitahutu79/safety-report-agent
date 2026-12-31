"""Scope a cross-document clock comparison to one synthetic cultural event."""

from unittest.mock import Mock

import pytest

from safety_report import qa_plan_rows
from safety_report.qa_program import plan_answer

QUESTION = "ZD-960 的签到时间与离场时间相差几分钟？"
IDENTITY = ("松风文化中心", "青石交流周", "QX5174")
DAY = "业务日期为2025年6月3日。各项按北京时间登记。"


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setattr(qa_plan_rows, "enabled", lambda: True)


def document(uid, title, day, fields):
    meta = {
        "library": "internal",
        "corpus": "project",
        "document_id": uid,
        "document_revision": 1,
        "source": f"{uid}.docx",
        "sha256": f"digest-{uid}",
    }
    rows = [
        dict(meta, id=f"{uid}-title", kind="paragraph", locator="body[0]", text=title)
    ]
    if day:
        rows.append(
            dict(meta, id=f"{uid}-day", kind="paragraph", locator="body[1]", text=day)
        )
    matrix = [list(fields), list(fields.values())]
    rows.append(
        dict(
            meta,
            id=uid,
            kind="table",
            locator=f"body[{len(rows)}]",
            text="\n".join(" | ".join(row) for row in matrix),
            table_rows=matrix,
        )
    )
    return rows


def attach(*, left=IDENTITY, right=IDENTITY, first=DAY, second=DAY, separator="  "):
    arrival = document(
        "arrival",
        "  ".join((*left, "签到登记簿")),
        first,
        {"报名编号": "ZD-960", "入场券号": "MP-71", "签到时间": "09:47"},
    )
    departure = document(
        "departure",
        separator.join((*right, "离场登记簿")),
        second,
        {"入场券号": "MP-71", "离场时间": "10:12"},
    )
    hits = [arrival[-1]]
    rows = qa_plan_rows.attach(QUESTION, arrival + departure, hits, 8, {})
    assert rows == hits
    return rows


@pytest.mark.parametrize("separator", ["  ", "　"])
def test_same_event_business_day_and_clock_basis_allow_two_registers(separator):
    rows = attach(separator=separator)
    assert isinstance(rows, qa_plan_rows.PlanRows)
    assert [s.row.uid for s in rows.steps] == ["arrival", "departure"]
    reader = Mock(
        return_value={
            "action": "answer",
            "fields": [],
            "steps": [{"op": "subtract", "args": ["F5", "F3"]}],
        }
    )
    result = plan_answer(QUESTION, rows, reader, {})
    assert result and not result["missing"]
    elapsed = result["paragraphs"][-1]
    assert "晚 25 分钟" in elapsed["text"]
    assert {"arrival", "arrival-day", "departure", "departure-day"} <= set(
        elapsed["evidence_ids"]
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"right": ("松溪文化中心", "青石交流周", "QX5174")},
        {"right": ("松风文化中心", "青石交流月", "QX5174")},
        {"right": ("松风文化中心", "青石交流周", "QX5175")},
        {"second": DAY.replace("6月3日", "6月4日")},
        {"second": DAY.replace("北京时间", "UTC")},
        {"second": DAY.replace("北京时间", "当地时间")},
        {"second": DAY.replace("按北京", "不按北京")},
        {"second": "业务日期为2025年6月3日。"},
        {"second": "各项按北京时间登记。"},
        {
            "first": DAY.replace("6月3日", "2月29日"),
            "second": DAY.replace("6月3日", "2月29日"),
        },
        {"first": None},
        {"first": None, "second": None},
    ],
)
def test_shared_ticket_does_not_join_incompatible_registers(changes):
    rows = attach(**changes)
    if isinstance(rows, qa_plan_rows.PlanRows):
        assert [s.row.uid for s in rows.steps] == ["arrival"]
        assert (
            not {"departure", "departure-day", "departure-title"} & rows.sources.keys()
        )


@pytest.mark.parametrize("code", ["5174", "QXABC"])
def test_shared_title_requires_a_project_code_with_letters_and_digits(code):
    title = (*IDENTITY[:2], code)
    rows = attach(left=title, right=title)
    if isinstance(rows, qa_plan_rows.PlanRows):
        assert [s.row.uid for s in rows.steps] == ["arrival"]


def test_question_with_another_business_day_is_out_of_scope(monkeypatch):
    monkeypatch.setitem(globals(), "QUESTION", "2025年6月4日，" + QUESTION)
    assert not isinstance(attach(), qa_plan_rows.PlanRows)
