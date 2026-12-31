from copy import deepcopy

import pytest

from safety_report.qa_sections import select_sections


def block(doc, i, text, **kw):
    return {
        "id": f"{doc}:1:{i}",
        "source": f"{doc}.docx",
        "document_id": doc,
        "document_revision": 1,
        "library": "internal",
        "locator": f"body[{i}]",
        "text": text,
        "kind": "table" if "|" in text else "paragraph",
        **kw,
    }


def choose(q, pool, hits, n, **kw):
    return select_sections(q, pool, hits, fits=lambda rows: len(rows) <= n, **kw)


def test_pack_whole_original_table_with_local_notes():
    rows = [
        block("A", 8, "第一章", source_heading="第一章"),
        block("A", 9, "表一", source_heading="第二章"),
        block("A", 10, "成员 | 票数\n蓝队 | 4", source_heading="第二章"),
        block("A", 11, "平票重投。", source_heading="第二章"),
        block("B", 12, "无关内容", source_heading="第二章"),
    ]
    before = deepcopy(rows)
    out = choose("蓝队票数", rows[::-1], [dict(rows[2], text="伪造")], 8)
    assert out == rows[1:4] and out[1] is rows[2]
    assert rows == before


def test_each_relevant_document_before_lower_matches():
    first = block("A", 1, "北岸装车数量为10")
    more = block("A", 2, "南岸装车数量为9")
    second = block("B", 1, "北岸到货数量为8")
    assert choose(
        "北岸装车与到货数量", [first, more, second], [first, more, second], 2
    ) == [first, second]


def test_follow_exact_line_code_before_other_identifiers():
    a = block("A", 1, "名称 | 编码\n黄船 | ZH-42\n蓝船 | AB-123")
    b = block("B", 0, "登记 AB-1234")
    c = block("C", 0, "登记 ZH-42")
    d = block("D", 0, "登记 AB-123")
    assert choose("蓝船", [a, b, c, d], [a], 2) == [a, d]
    assert choose("蓝船", [a, b, c, d], [a], 2, previous=[a]) == [a, d]
    assert choose("蓝船", [a, b, c], [a], 2, previous=[a]) == []


def test_new_gap_displaces_only_lower_hit():
    a = block("A", 1, "验货地点为西库")
    b = block("B", 0, "卸货入口为南门")
    c = block("C", 1, "交接日期见领用单")
    out = choose("验货地点", [a, b, c], [a, b], 2, previous=[a, b], gaps=["交接日期"])
    assert out == [a, c]


def test_no_new_support_no_retry_or_expansion():
    a = block("A", 1, "出库单 AB-20")
    b = block("B", 0, a["text"])
    c = block("C", 1, "无关材料")
    assert choose("货物", [a, b], [a, c], 2, previous=[dict(a, text="伪造")]) == []
    assert choose("货物", [a, b], [c], 2, previous=[c]) == []
    assert choose("货物", [a, b], [c], 2) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"table_overflow": True},
        {"offset": 1800},
        {"library": "public"},
        {"header_locator": "body[0]"},
        {"locator": "page[1]"},
        {"kind": "other"},
    ],
)
def test_unusable_rows_never_packed(bad):
    row = block("A", 1, "名称 | 分类", **bad)
    assert choose("名称", [row], [row], 3) == []


def test_split_and_duplicate_rows_rejected():
    a = block("A", 1, "名称 | 编号\n乙 | XB-12")
    tail = dict(a, id="tail", offset=1800)
    b = block("B", 1, "备注")
    assert choose("名称", [a, tail, b], [a], 8) == []
    assert choose("名称", [a, dict(b, id=a["id"])], [a], 8) == []


def test_no_trimming_to_fit():
    a = block("A", 8, "等级 | 容量\n一级 | 73")
    b = block("B", 0, "等级登记")

    def budget(rows):
        return sum(len(r["text"]) for r in rows) < 10

    assert select_sections("等级", [a, b], [a, b], fits=budget) == [b]
    assert select_sections("容量", [a, b], [a], fits=budget) == []


def test_many_repeated_rows_do_not_hide_another_document():
    rows = [block("A", i, "计划接收数量与计划出库数量") for i in range(160)]
    other = block("B", 0, "接收签章补录")
    result = choose("计划接收数量", rows + [other], [rows[0]], 2)
    assert result == [rows[0], other]


def test_no_space_for_supplement_retains_first_window():
    a = block("A", 1, "出库单 AB-20")
    b = block("B", 0, "已复核 AB-20")
    assert choose("出库单", [a, b], [a], 1, previous=[a]) == []
