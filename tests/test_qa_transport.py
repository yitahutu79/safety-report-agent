from copy import deepcopy

import pytest

from safety_report.qa_transport import transport_hits


def _rows(*texts):
    rows = []
    offset = 0
    for i, text in enumerate(texts):
        rows.append({
            "id": f"file:2:{i}",
            "document_id": "file",
            "document_revision": 2,
            "source": "sheet.pdf",
            "sha256": "abc",
            "locator": "page[5]",
            "offset": offset,
            "text": text,
        })
        offset += len(text)
    return rows


def _blocks():
    return _rows(
        "第14部分：运输信息\n ADR/RID\n",
        " 14.1 联合国危险货物编号（UN 号）：UN 1111\n",
        " 14.3 运输危险性分类\n 类别：A\n 标签：甲\n ADR 危险化学品编号：45\n",
        "14.4 包装类别：Ⅱ\n",
        "14.6 运输注意事项：—\nADN\n",
        "14.3 运输危险性分类\n 类别：B\n 标签：乙\n",
        "14.3 包装类别：Ⅰ\n",
        "14.6 运输注意事项：—\nIMDG\n",
        "14.3 运输危险性分类\n 类别：C\n 标签：丙\n EmS No.：F-B, S-C\n",
        "14.3 包装类别：—\n",
        "14.5 环境危险：P\n",
        "14.6 运输注意事项：—\nIATA\n",
        "14.3 运输危险性分类\n 类别：D\n 标签：丁\n",
        "14.4 包装类别：Ⅲ\n",
        "第15部分：法规信息\n",
        "类别：不属于运输栏\n",
    )


@pytest.mark.parametrize(
    ("query", "mode", "anchor", "indices"),
    [
        ("核对 IATA 栏的运输危险性类别和标签", "IATA", 11, [12]),
        ("ADN 的标签和包装类别是什么", "ADN", 4, [5, 6]),
        ("imdg 的 EmS No. 和环境危险", "IMDG", 7, [8, 10]),
        ("ADR／RID 联合国危险货物编号、ADR 危险化学品编号及包装类别", "ADR/RID", 0, [1, 2, 3]),
        ("RID 运输危险性分类", "ADR/RID", 0, [2]),
        ("IMDG 包装类别", "IMDG", 7, [9]),
        ("IMDG 运输注意事项", "IMDG", 7, [11]),
    ],
)
def test_fields_keep_original_citations(query, mode, anchor, indices):
    rows = _blocks()
    original = deepcopy(rows)
    result = transport_hits(query, rows)
    assert result == [
        dict(rows[i], qa_transport=mode, qa_transport_heading_id=rows[anchor]["id"])
        for i in indices
    ]
    assert rows == original


def test_comparison_does_not_merge_modes():
    hits = transport_hits("比较 IMDG 与 IATA 的标签", _blocks())
    assert [h["qa_transport"] for h in hits] == ["IMDG", "IATA"]
    assert [h["id"] for h in hits] == ["file:2:8", "file:2:12"]


@pytest.mark.parametrize("question", ["标签", "IMDG 文件修订日期", "BIATAN 标签", "14.3 如何分类"])
def test_no_implicit_mode_or_unknown_property(question):
    assert not transport_hits(question, _blocks())


@pytest.mark.parametrize(
    "change",
    [
        {"document_id": "other"},
        {"document_revision": 3},
        {"sha256": "other"},
        {"source": "different.pdf"},
        {"locator": "page[7]"},
        {"locator": "page[6]", "offset": 0},
        {"offset": 500},
    ],
)
def test_no_association_across_boundaries(change):
    rows = _rows("IMDG\n", "14.5 环境危险：P")
    rows[1].update(change)
    assert not transport_hits("IMDG 环境危险是什么", rows)


def test_only_a_complete_adjacent_page_transition_continues_a_mode():
    rows = _rows("ADR/RID\n", "14.5 环境危险：—\nSDS_CN -- 1111 5/9")
    following = _rows("化学品名称：示例\n", "14.6 运输注意事项：原文\nIMDG\n")
    for i, row in enumerate(following):
        row.update(id=f"file:2:{i+2}", locator="page[6]")
    hits = transport_hits("ADR 运输注意事项", rows + following)
    assert [h["id"] for h in hits] == ["file:2:3"]


def test_new_section_or_number_restart_ends_scope():
    rows = _rows("ADN\n", "14.5 环境危险：—", "14.1 联合国危险货物编号：UN 4444")
    assert not transport_hits("ADN UN号", rows)
    assert not transport_hits("IATA 类别", _rows("IATA\n", "第15部分：法规信息\n类别：错项"))


def test_adr_number_field_is_not_a_mode_heading():
    rows = _rows("ADR 危险化学品编号：90\n", "14.4 包装类别：Ⅰ")
    assert not transport_hits("ADR 包装类别", rows)


def test_multi_mode_data_in_one_unsplittable_row_is_not_relabelled():
    rows = _rows("IMDG\n类别：A\nIATA\n类别：B\n")
    assert not transport_hits("IATA 类别", rows)

def test_no_fallback_after_a_different_transport_header():
    rows = _rows("IMDG\n", "DOT\n", "14.3 运输危险性分类\n标签：其他")
    assert not transport_hits("IMDG 标签", rows)


def test_missing_offset_requires_sequential_chunk_ids_when_present():
    rows = _rows("IATA\n", "14.1 联合国危险货物编号：—\n", "14.2 联合国运输名称：—\n")
    for row in rows:
        row.pop("offset")
    assert len(transport_hits("IATA 运输名称", rows)) == 1
    assert not transport_hits("IATA 运输名称", [rows[0], rows[2]])
