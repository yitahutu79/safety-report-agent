"""Synthetic Word rosters. Only the named, unambiguous rows can be attributed."""

from copy import deepcopy

import pytest

from safety_report.enterprise_structure import qa_context
from safety_report.qa_roster import roster_answer

QUERY = "请核对《会议记录》的专家签字表，省工程技术协会和中南研究所各对应哪位专家？两人的职称怎么填的？"


def _roster(*extra):
    rows = [
        ["姓 名", "签字", "工作单位", "技术职称"],
        ["陈 光", "", "中南研究所", "工程师"],
        ["周平", "", "北方省工程技术协会", "高工"],
        *extra,
    ]
    common = {
        "source": "会议记录(2).docx",
        "document_id": "doc",
        "document_revision": 4,
        "library": "internal",
    }
    return qa_context(
        [
            dict(
                common, id="a", locator="body[3]", kind="paragraph", text="专家签字表"
            ),
            dict(
                common,
                id="b",
                locator="body[4]",
                kind="table",
                table_rows=rows,
                text="\n".join(" | ".join(row) for row in rows),
            ),
        ]
    )


def test_preserves_original_source_and_binds_rows_in_requested_order():
    chunks = _roster()
    original = deepcopy(chunks)
    result = roster_answer(QUERY, chunks, 1)
    assert chunks == original and result["sources"][0] is chunks[1]
    assert result["missing"] == []
    first, second = result["paragraphs"]
    assert first["evidence_ids"] == second["evidence_ids"] == ["b"]
    assert all(x in first["text"] for x in ["北方省工程技术协会", "周平", "高工"])
    assert all(x in second["text"] for x in ["中南研究所", "陈光", "工程师"])
    assert "签" not in first["text"] + second["text"]


def test_full_names_with_plain_document_name():
    r = roster_answer(
        "会议记录，中南研究所、北方省工程技术协会的姓名及职称？", _roster(), 3
    )
    assert len(r["paragraphs"]) == 2
    assert "陈光" in r["paragraphs"][0]["text"]


@pytest.mark.parametrize(
    "key,val",
    [
        ("document_revision", 5),
        ("document_id", "other"),
        ("sha256", "changed"),
        ("source", "会议记录.docx"),
        ("source", "会议记录(4).docx"),
    ],
)
def test_multiple_versions_of_same_title_rejected(key, val):
    chunks = _roster()
    assert roster_answer(QUERY, chunks + [{**c, key: val} for c in chunks], 5) is None


@pytest.mark.parametrize(
    "change,replacement",
    [
        ("签字表", "登记表"),
        ("省工程技术协会", "协会"),
        ("中南研究所", "省工程技术协会"),
        ("和中南研究所", ""),
        ("两人的", "组长的"),
        ("怎么填的", "怎么填的，签字了吗"),
        ("和中南研究所", "和中南研究所及无此机构"),
        ("会议记录", "会议"),
    ],
)
def test_unsupported_scope(change, replacement):
    assert roster_answer(QUERY.replace(change, replacement), _roster(), 3) is None


@pytest.mark.parametrize(
    "unit", ["南方省工程技术协会", "中南研究所", "北方省工程技术协会"]
)
def test_duplicate_unit_or_ambiguous_short_name(unit):
    assert roster_answer(QUERY, _roster(["方林", "", unit, "助工"]), 3) is None


def test_conflicting_table_and_incomplete_data():
    chunks = _roster()
    assert roster_answer(QUERY, chunks, 0) is None
    assert (
        roster_answer(QUERY, chunks + [{**chunks[1], "id": "b2", "offset": 200}], 3)
        is None
    )
    chunks[1]["table_rows"][2][0] = "吴芳"
    assert roster_answer(QUERY, chunks, 3) is None
    rows = _roster()
    rows[1]["table_rows"][1][3] = ""
    rows[1]["text"] = rows[1]["text"].replace("工程师", "")
    assert roster_answer(QUERY, rows, 3) is None
