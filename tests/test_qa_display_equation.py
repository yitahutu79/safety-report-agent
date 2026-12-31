"""Verified direct table sums may be shown only on an explicit request."""

import pytest
from test_qa_execution import block, para, table

from safety_report.qa_execution import prepare, restore
from safety_report.qa_execution_review import make_review


@pytest.fixture(autouse=True)
def execution(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_EXECUTION", "1")
    monkeypatch.setenv("ANSHE_QA_AUTO_ROUTE", "1")


def prepare_rows(q, rows):
    known = {r["id"]: r for r in rows}
    return known, prepare({"question": q, "evidence": rows}, known, False)


def counts(unit="篇", a="18", b="12"):
    return [table(0, ["类别", f"作品（{unit}）"], ["甲类", a], ["乙类", b])]


@pytest.mark.parametrize("unit", list("段篇首集"))
@pytest.mark.parametrize("inline", [True, False])
def test_direct_counts_have_one_checked_sum_and_numeric_review(unit, inline):
    q = f"两类作品合计多少{unit}？请列出加法算式。"
    rows = (
        [table(0, ["类别", "作品"], ["甲类", "18" + unit], ["乙类", "12" + unit])]
        if inline
        else counts(unit)
    )
    known, (catalog, payload, guide) = prepare_rows(q, rows)
    assert "不能只列各项" in guide
    answer = para("作品合计{{ F1 + F2 }}" + unit + "。", ("0",))
    checked, values = catalog.expand(answer, known, q)
    assert checked["evidence_ids"] == ["0"] and checked["text"].count("※") == 1
    assert restore(checked["text"], values) == "作品合计18+12=30" + unit + "。"
    review = make_review(catalog, payload, {"paragraphs": [answer], "missing": []}, {0})
    assert review["checks"] == [{"ok": True, "values": ["30"]}]
    assert prepare_rows(q, [block(0, f"甲类有18{unit}，乙类有12{unit}。")])[1] is None


@pytest.mark.parametrize(
    "suffix",
    [
        "",
        "请列出每一项。",
        "请列出加数。",
        "别给算式。",
        "无需列式。",
        "不要列出加法算式。",
        "列式不用了。",
        "请列式，但仅给出结果。",
        "列出等式，不要展开。",
    ],
)
def test_no_implicit_or_negated_equations(suffix):
    q = "合计多少篇？" + suffix
    known, (catalog, _, guide) = prepare_rows(q, counts())
    assert "不能只列各项" not in guide
    assert catalog.expand(para("合计{{F1+F2}}篇。", ("0",)), known, q)[1] == ["30"]


def test_all_original_fields_and_sources_are_kept_in_order():
    q = "各类作品合计有多少篇？请分别列出加法算式。"
    rows = [*counts(), table(1, ["类别", "作品（篇）"], ["丙类", "7"])]
    known, (catalog, *_) = prepare_rows(q, rows)
    checked, values = catalog.expand(para("作品合计{{F3+F2+F1}}。", ("0",)), known, q)
    assert set(checked["evidence_ids"]) == {"0", "1"}
    assert restore(checked["text"], values) == "作品合计7+12+18=37篇。"


def test_non_integer_or_non_table_or_non_add_is_not_expanded():
    q = "合计多少件？请给出算式。"
    known, (catalog, *_) = prepare_rows(
        q, [*counts("件", "18.0"), block(1, "仓库有5件。")]
    )
    for expr, expected in [("F1+F2", "30"), ("F2+F3", "17"), ("F1-F2", "6")]:
        assert catalog.expand(para("合计{{" + expr + "}}件。", ("0", "1")), known, q)[
            1
        ] == [expected]


def test_no_display_of_addition_using_converted_fields(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_PACK_FIELDS", "1")
    q = "合计多少件？请给出算式。"
    rows = [
        block(0, "下表整箱交付，每箱装17件。"),
        table(1, ["产品", "交付量（箱）"], ["组件", "8"]),
        block(2, "另有1件。"),
        table(3, ["产品", "交付量（件）"], ["组件", "4"]),
    ]
    known, (catalog, *_) = prepare_rows(q, rows)
    assert "F5" in catalog.derived
    assert catalog.expand(para("合计{{F5+F4}}件。", ("1", "3")), known, q)[1] == ["140"]


@pytest.mark.parametrize(
    "body", ["{{F1+F1}}篇", "{{F1+F2}}首", "{{F1+F3}}篇", "{{F1+F4}}篇"]
)
def test_repeated_wrong_unit_and_unknown_fields_still_rejected(body):
    q = "合计多少篇？列出算式。"
    known, (catalog, *_) = prepare_rows(
        q, [*counts(), table(1, ["分类", "作品（首）"], ["丙类", "5"])]
    )
    with pytest.raises(ValueError):
        catalog.expand(para("合计" + body + "。", ("0", "1")), known, q)
