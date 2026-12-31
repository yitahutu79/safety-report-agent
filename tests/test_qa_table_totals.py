"""Use fabricated records, including parallel columns and truncated inputs."""

from copy import deepcopy
from hashlib import sha256

import pytest

from safety_report.enterprise_structure import qa_context
from safety_report.qa_docling import apply_docling_context
from safety_report.qa_table_totals import count_answer, seal_count_scope

_QUESTION = "甲厂的搬运车分为哪几种，各有几辆？这几类合起来多少辆？"


def _book(values=None, header="数量（辆）", unit=None):
    if values is None:
        values = [("重型搬运车", "7"), ("手推车", "36"), ("轻型搬运车", "9")]
    contents = [
        "A1=甲厂 | D1=乙厂",
        f"A2=设备名称 | B2={header}"
        + (" | C2=单位" if unit else "")
        + " | D2=设备名称 | E2=数量（辆）",
    ]
    for n, (name, qty) in enumerate(values, start=3):
        cols = f"A{n}={name} | B{n}={qty}" + (f" | C{n}={unit}" if unit else "")
        contents.append(f"{cols} | D{n}=独轮车 | E{n}=75")
    digest = sha256(str(contents).encode()).hexdigest()
    records = []
    for n, text in enumerate(contents, start=1):
        locator = f"xl/worksheets/sheet7.xml:row[{n}]"
        meta = {
            "sha256": digest,
            "locator": locator,
            "text_sha256": sha256(text.encode()).hexdigest(),
        }
        if n >= 3:
            meta["regions"] = [
                {
                    "table_ref": "#/tables/0",
                    "title": [1, "A"],
                    "headers": {c: [2, c] for c in ("ABC" if unit else "AB")},
                },
                {
                    "table_ref": "#/tables/1",
                    "title": [1, "D"],
                    "headers": {c: [2, c] for c in "DE"},
                },
            ]
        records.append(
            {
                "id": str(n),
                "sheet_index": 1,
                "sheet_name": "清单",
                "locator": locator,
                "source": "台账.xlsx",
                "text": text,
                "docling": meta,
            }
        )
    return records


def _authorize(records, document="doc", revision=1):
    return apply_docling_context(
        qa_context(
            [
                dict(
                    row,
                    library="internal",
                    document_id=document,
                    document_revision=revision,
                    id=f"{document}:{revision}:{n}",
                    sha256=row["docling"]["sha256"],
                )
                for n, row in enumerate(seal_count_scope(records))
            ]
        )
    )


@pytest.mark.parametrize(
    "header,unit",
    [("数量（辆）", None), ("数量(辆)", None), ("辆数", None), ("数量", "辆")],
)
def test_exact_count_preserves_ids_and_binds_group_headers(header, unit):
    rows = _authorize(_book(header=header, unit=unit))
    original = deepcopy(rows)
    result = count_answer(_QUESTION, [*rows, rows[2]], 4)
    assert rows == original and not result["missing"]
    assert result["sources"] == [rows[0], rows[1], rows[2], rows[4]]
    ids = [r["id"] for r in result["sources"]]
    a, b, total = result["paragraphs"]
    assert a == {"text": "甲厂的重型搬运车有7辆。", "evidence_ids": ids[:3]}
    assert b == {"text": "甲厂的轻型搬运车有9辆。", "evidence_ids": [*ids[:2], ids[3]]}
    assert total == {"text": "表中以上2类合计16辆。", "evidence_ids": ids}
    assert count_answer(_QUESTION, rows, 3) is None


def test_unit_in_cells_and_exact_filename_scope():
    rows = _authorize(
        _book([("重型搬运车", "3辆"), ("轻型搬运车", "4辆")], header="数量")
    )
    q = "甲厂这边，台账把搬运车分成哪几类，各有几辆？一共几辆？"
    assert count_answer(q, rows, 8)["paragraphs"][-1]["text"].endswith("7辆。")
    assert count_answer(q.replace("台账", "别册"), rows, 8) is None
    assert count_answer(q.replace("甲厂", "乙厂"), rows, 8) is None


@pytest.mark.parametrize(
    "question",
    [
        _QUESTION + "只统计在用车辆。",
        _QUESTION.replace("几辆", "几台"),
        _QUESTION.replace("甲厂", "甲厂和乙厂"),
        _QUESTION.replace("搬运车", "在用的搬运车"),
        _QUESTION.replace("的搬运车", "2024年的搬运车"),
        _QUESTION.replace("几种", "几种，分别在哪里"),
        "请计算搬运车总数。",
    ],
)
def test_no_conditions_or_ambiguous_instructions(question):
    assert count_answer(question, _authorize(_book()), 10) is None


@pytest.mark.parametrize(
    "values,header",
    [
        ([("重型搬运车", "3"), ("轻型搬运车", "5")], "数量"),
        ([("重型搬运车", "3台"), ("轻型搬运车", "5辆")], "数量"),
        ([("重型搬运车", "3台"), ("轻型搬运车", "5")], "辆数"),
        ([("重型搬运车", "3"), ("轻型搬运车", "4"), ("特种搬运车", "若干")], "辆数"),
        ([("重型搬运车", "3"), ("轻型搬运车", "4"), ("轻型搬运车", "4")], "辆数"),
        ([("重型搬运车", "3"), ("轻型搬运车", "4"), ("搬运车合计", "7")], "辆数"),
        ([("重型搬运车", "3"), ("轻型搬运车", "4"), ("其中轻型搬运车", "3")], "辆数"),
        ([("重型搬运车", "3"), ("轻型搬运车", "4"), ("搬运车", "7")], "辆数"),
        ([("重型搬运车", "3"), ("轻型搬运车", "-5")], "辆数"),
        ([("重型搬运车", "3"), ("轻型搬运车", "2.5")], "辆数"),
    ],
)
def test_unknown_count_mapping_mixed_units_or_duplicate_categories(values, header):
    assert count_answer(_QUESTION, _authorize(_book(values, header)), 10) is None


@pytest.mark.parametrize(
    "change",
    [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"document_id": "other"},
        {"document_revision": 2},
        {"sha256": "changed"},
        {"count_scope": ""},
        {"text": "节选"},
        {"raw_text": "被替换的原文"},
        {"sheet_headers": {"A": "分类", "B": "数量"}},
        {"docling_header_locators": []},
        {"locator": "xl/worksheets/sheet1.xml:row[22]"},
    ],
)
def test_no_crossing_revisions_or_recovering_cropped_cells(change):
    rows = _authorize(_book())
    rows[2].update(change)
    assert count_answer(_QUESTION, rows, 10) is None


def test_complete_manifest_is_required_even_for_the_last_row():
    rows = _authorize(
        _book([("重型搬运车", "3"), ("轻型搬运车", "4"), ("大型搬运车", "6")])
    )
    assert count_answer(_QUESTION, rows, 10)
    for n in range(len(rows)):
        assert count_answer(_QUESTION, rows[:n] + rows[n + 1 :], 10) is None
    assert (
        count_answer(_QUESTION, rows + _authorize(_book(), document="other"), 10)
        is None
    )
    assert count_answer(_QUESTION, rows + _authorize(_book(), revision=2), 10) is None


def test_distinct_tables_cannot_be_merged_and_unaligned_rows_cannot_be_omitted():
    records = _book()
    records[-1]["docling"]["regions"][0]["table_ref"] = "#/tables/3"
    assert count_answer(_QUESTION, _authorize(records), 10) is None
    records[-1]["docling"]["regions"].pop(0)
    assert count_answer(_QUESTION, _authorize(records), 10) is None


def test_real_docling_column_mapping_when_installed(tmp_path):
    pytest.importorskip("docling.backend.msexcel_backend")
    from openpyxl import Workbook

    from safety_report.enterprise_ingest import _parse_native
    from safety_report.qa_docling import parse_with_docling

    path = tmp_path / "台账.xlsx"
    book = Workbook()
    tab = book.active
    tab.append(["甲厂", None])
    tab.merge_cells("A1:B1")
    tab.append(["设备名称", "数量（辆）"])
    tab.append(["重型搬运车", 13])
    tab.append(["轻型搬运车", 11])
    book.save(path)
    book.close()
    records, _ = parse_with_docling(path, _parse_native(path))
    result = count_answer(_QUESTION, _authorize(records), 5)
    assert result["paragraphs"][-1]["text"] == "表中以上2类合计24辆。"


def test_incomplete_name_or_an_ambiguous_owner_ends_the_shortcut():
    rows = _book([("重型搬运车", "3"), ("轻型搬运车", "4"), ("", "6")])
    assert count_answer(_QUESTION, _authorize(rows), 6) is None
    rows = _book()
    rows[0]["text"] = "A1=甲厂 | D1=甲厂"
    rows[0]["docling"]["text_sha256"] = sha256(rows[0]["text"].encode()).hexdigest()
    assert count_answer(_QUESTION, _authorize(rows), 6) is None


def test_unrelated_workbook_does_not_change_the_answer():
    original = _authorize(_book())
    other = _authorize(_book([("自行车", "5"), ("手推车", "9")]), document="second")
    assert count_answer(_QUESTION, original + other, 6) == count_answer(
        _QUESTION, original, 6
    )
