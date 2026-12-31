from copy import deepcopy

import pytest
from test_qa_execution import block, table

from safety_report import knowledge_qa
from safety_report.qa_adaptive import ProjectWindow
from safety_report.qa_equation import checked_text
from safety_report.qa_table_units import validation_rows
from safety_report.qa_verified_sums import verified_sum_view

TEXT = "R12备品8本，R55备品4本。备品合计8+4=12本。"


@pytest.fixture
def rows(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_VERIFIED_SUMS", "1")
    return [
        block(0, "库房每周清点库存。下表是清点后的结果，数量单位均为本。"),
        block(1, "库存记录"),
        table(
            2,
            ["编号", "备品", "封存"],
            ["R12", "8", "11"],
            ["R30", "3", "9"],
            ["R55", "4", "2"],
        ),
    ]


def augment(rows, text=TEXT, cited=None):
    known = {r["id"]: r for r in rows}
    cited = cited or [rows[-1]]
    old = validation_rows(cited, known)
    return verified_sum_view(text, cited, known, *old)


def test_scope_and_originals(rows, monkeypatch):
    original = deepcopy(rows)
    view, notes = augment(rows)
    assert notes == [rows[0]]
    assert view[-1]["text"] == ""
    assert view[0]["text"].endswith("R55 | 4本 | 2")
    pending = []
    assert checked_text(
        TEXT, view, prior=[], results=pending, bind_units=True
    ) == TEXT.replace("8+4=12本", "8本+4本")
    assert pending[0][1] == {"2", "0"}
    assert (
        checked_text(
            "12本+1本=13本。",
            [rows[-1], block(3, "增补1本")],
            prior=pending,
            results=[],
        )
        is None
    )
    assert augment(rows, cited=[rows[0], rows[2]])[1] == []
    assert rows == original
    monkeypatch.delenv("ANSHE_QA_VERIFIED_SUMS")
    assert augment(rows) == ([rows[-1]], [])


@pytest.mark.parametrize(
    "text",
    [
        "备品合计8+4=12本。",
        TEXT.replace("R55", "R12"),
        TEXT.replace("R55", "R45"),
        TEXT.replace("R55", "R30"),
        TEXT.replace("8本", "4本").replace("R55备品4本", "R55备品8本"),
        TEXT.replace("8+4=12", "8+8=16"),
        TEXT.replace("R55备品", "R55封存"),
        TEXT.replace("R55备品", "R55未计备品"),
        TEXT.replace("备品合计", "封存合计"),
        TEXT.replace("备品合计", "封存与备品合计"),
        TEXT.replace("备品合计", "备品的生产成本合计"),
        TEXT.replace("8+4=12", "8-4=4"),
        TEXT.replace("8+4=12", "8+4=12，3+2=5"),
        TEXT.replace("本", "箱"),
        TEXT.replace("4本", "4箱"),
        TEXT.replace("12本", "12箱"),
        TEXT.replace("12本", "12"),
        TEXT.replace("12本", "12本/箱"),
    ],
)
def test_fail_closed_for_unbound_terms(rows, text):
    assert augment(rows, text) == ([rows[-1]], [])


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "other"},
        {"document_id": "other"},
        {"document_revision": 2},
        {"source": "别处.docx"},
        {"offset": 4},
        {"raw_text": "下表数量单位为箱。"},
        {"text": "下表数量单位为本，但备品另计。"},
        {"text": "下表数量单位为本。数量单位为箱。"},
        {"text": "下表数量单位为本。旧版已作废。"},
        {"text": "下表数量单位为本。备品按箱统计。"},
    ],
)
def test_no_stale_or_conflicting_declaration(rows, change):
    rows[0].update(change)
    assert augment(rows) == ([rows[-1]], [])


def test_requires_one_intact_table_and_note(rows):
    assert augment(rows[1:]) == ([rows[-1]], [])
    cited = [rows[-1], dict(rows[-1], id="other")]
    assert augment(rows, cited=cited) == (cited, [])
    rows[-1]["table_overflow"] = True
    assert augment(rows) == ([rows[-1]], [])


@pytest.mark.parametrize("unit", ["辆", "份", "件", "桶"])
def test_equal_counts_from_distinct_rows(rows, unit):
    rows[0]["text"] = "下表数量单位为" + unit + "。"
    rows[2] = table(2, ["批号", "其中合格"], ["AB-33", "6"], ["AB-37", "6"])
    text = f"AB-33其中合格6{unit}；AB-37其中合格6{unit}。合格总量为6+6=12{unit}。"
    view, notes = augment(rows, text)
    assert notes == [rows[0]]
    assert checked_text(text, view, bind_units=True) is not None
    rows[2] = table(2, ["批号", "其中合格"], ["AB-33", "6"], ["AB-33", "6"])
    assert augment(rows, text) == ([rows[-1]], [])


def test_rate_cannot_enter_a_currency_sum(rows):
    rows[2] = table(2, ["编号", "单价（元/件）"], ["A1", "14"], ["A2", "9"])
    text = "A1单价14元，A2单价9元。单价合计14+9=23元。"
    view, notes = augment(rows, text)
    assert not notes
    assert checked_text(text, view, bind_units=True) is None


@pytest.mark.parametrize("label", ["备品页数", "库存重量", "备品（箱）", "估算数量"])
def test_conflicting_dimension_or_qualified_column(rows, label):
    rows[-1]["table_rows"][0][1] = label
    rows[-1]["text"] = rows[-1]["text"].replace("备品", label)
    assert augment(rows, TEXT.replace("备品", label))[1] == []


@pytest.mark.parametrize(
    ("flag", "text", "accepted"),
    [
        ("0", TEXT, False),
        ("1", TEXT, True),
        ("1", TEXT.replace("12本", "13本"), False),
        ("1", TEXT + "另有278本备品。", False),
    ],
)
def test_reader_validation(rows, monkeypatch, flag, text, accepted):
    monkeypatch.setenv("ANSHE_QA_VERIFIED_SUMS", flag)
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_EXECUTION", "0")
    for key in ("STRUCTURED_REVIEW", "PLANNER", "ADAPTIVE", "REWRITE", "TABLE_VIEW"):
        monkeypatch.setenv("ANSHE_QA_" + key, "1")
    q = "R12 和 R55 的备品合计有多少？"

    def reader(*args, **kwargs):
        return {"paragraphs": [{"text": text, "evidence_ids": ["2"]}], "missing": []}

    answer = knowledge_qa.answer_question(
        q,
        ProjectWindow(q, rows, True),
        {"enterprise_fact_qa": True, "qa_evidence_review": True},
        complete=reader,
    )
    expected = [{"text": text, "evidence_ids": ["2", "0"]}] if accepted else []
    assert answer["paragraphs"] == expected
