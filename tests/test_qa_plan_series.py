"""Linked records and calendar series from small synthetic Word tables."""

from unittest.mock import Mock

import pytest

from safety_report import qa_plan_rows
from safety_report.qa_program import catalog, plan_answer

TITLE = "山谷机械厂 仓储改造项目 SG-41"
QUESTION = "分装机的到货日期和最晚检查日期相隔几天？"


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setattr(qa_plan_rows, "enabled", lambda: True)


def document(doc, title, matrix):
    meta = {
        "library": "internal",
        "corpus": "project",
        "document_id": doc,
        "document_revision": 1,
        "source": f"{doc}.docx",
        "sha256": f"digest-{doc}",
    }
    heading = dict(
        meta, id=f"{doc}-title", kind="paragraph", locator="body[0]", text=title
    )
    table = dict(
        meta,
        id=doc,
        kind="table",
        locator="body[1]",
        text="\n".join(" | ".join(row) for row in matrix),
        table_rows=matrix,
    )
    return [heading, table]


def series(
    *,
    title=TITLE,
    second_key="CK-2",
    second_date="2024-03-05",
    third_date=None,
    extra=None,
):
    orders = [["批次号", "设备名称", "到货日期"], ["BP-12", "分装机", "2024-02-27"]]
    if extra:
        orders.append(extra)
    checks = [
        ["批次号", "检查编号", "检查日期"],
        ["BP-12", "CK-1", "2024-03-01"],
        ["BP-12", second_key, second_date],
    ]
    if third_date is not None:
        checks.append(["BP-12", "CK-3", third_date])
    return document("arrival", TITLE, orders) + document("check", title, checks)


def attach(question=QUESTION, **kwargs):
    pool = series(**kwargs)
    hits = [pool[1]]
    rows = qa_plan_rows.attach(question, pool, hits, 8, {})
    assert rows == hits
    return rows


def answer(rows, *steps, fields=()):
    plan = {"action": "answer", "fields": list(fields), "steps": list(steps)}
    return plan_answer(rows.query, rows, Mock(return_value=plan), {})


def test_nonleading_name_joins_project_titles_and_distinct_children():
    rows = attach(title="山谷机械厂 · 仓储改造项目 · sg-41")
    assert isinstance(rows, qa_plan_rows.PlanRows)
    assert [(s.row.uid, s.row.index, s.via, s.parent) for s in rows.steps] == [
        ("arrival", 1, "分装机", None),
        ("check", 1, "bp-12", 0),
        ("check", 2, "bp-12", 0),
    ]


@pytest.mark.parametrize(
    "replacement",
    [
        {"title": TITLE.replace("山谷", "星河")},
        {"title": TITLE.replace("仓储", "机房")},
        {"title": TITLE.replace("41", "42")},
        {"title": "山谷机械厂 仓储改造项目"},
        {"second_key": "CK-1"},
        {"second_key": "待定"},
        {"extra": ["BP-13", "分装机", "2024-02-26"]},
    ],
)
def test_no_link_across_projects_or_ambiguous_name_or_child_key(replacement):
    rows = attach("分装机的检查日期是什么？", **replacement)
    assert not isinstance(rows, qa_plan_rows.PlanRows)


def test_following_child_up_to_parent_never_includes_its_sibling():
    rows = attach("CK-1 的设备名称是什么？")
    assert [(s.row.uid, s.row.index) for s in rows.steps] == [
        ("check", 1),
        ("arrival", 1),
    ]
    cells, _ = catalog(rows)
    assert not {"CK-2", "2024-03-05"} & {c.text for c in cells.values()}
    result = answer(rows, fields=["F5", "F5"])
    assert sum(p["text"].count("分装机") for p in result["paragraphs"]) == 1
    assert result["paragraphs"][-1]["evidence_ids"] == ["check", "arrival"]


MAX_DATE = {"op": "max", "args": ["F6", "F9"]}
GAP = {"op": "days", "args": ["F3", "S1"]}
DIRECT_GAP = {"op": "days", "args": ["F3", "F6"]}


@pytest.mark.parametrize("steps", [(MAX_DATE, GAP), (DIRECT_GAP,)])
def test_latest_date_uses_every_child_then_computes_leap_year_interval(steps):
    rows = attach()
    result = answer(rows, *steps, fields=["F3", "F3"])
    assert not result["missing"]
    *facts, extreme, interval = result["paragraphs"]
    text = "".join(f["text"] for f in facts)
    assert text.count("到货日期") == 1
    assert "CK-1" in text and "CK-2" in text
    assert "最晚的是 2024年3月5日" in extreme["text"]
    assert "晚 7 天" in interval["text"]
    assert extreme["evidence_ids"] == interval["evidence_ids"] == ["arrival", "check"]


def test_display_deduplication_never_repairs_repeated_operands():
    rows = attach()
    repeated = {"op": "max", "args": ["F6", "F9", "F9"]}
    assert answer(rows, repeated, GAP, fields=["F3", "F3"]) is None
    assert rows.trace["status"] == "invalid_plan"


def test_incomplete_series_cannot_establish_latest_date():
    rows = attach(second_date="待定")
    assert answer(rows, DIRECT_GAP) is None
    assert rows.trace["status"] == "invalid_plan"


@pytest.mark.parametrize("date, field", [("2024-03-08", "F12"), ("待定", "F11")])
def test_displaying_third_record_does_not_make_two_date_max_complete(date, field):
    rows = attach(third_date=date)
    cells, _ = catalog(rows)
    assert cells[field].step == 3
    assert answer(rows, MAX_DATE, GAP, fields=[field]) is None
    assert rows.trace["status"] == "invalid_plan"


def test_explicit_max_of_all_three_children_uses_last_date():
    rows = attach(third_date="2024-03-08")
    maximum = {"op": "max", "args": ["F6", "F9", "F12"]}
    result = answer(rows, maximum, GAP)
    assert "晚 10 天" in result["paragraphs"][-1]["text"]


def test_calendar_date_does_not_establish_time_of_day():
    rows = attach(QUESTION + "最晚检查在几点？")
    result = answer(rows, MAX_DATE, GAP)
    assert "晚 7 天" in result["paragraphs"][-1]["text"]
    assert any("时分" in message for message in result["missing"])
