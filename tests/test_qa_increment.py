"""Signed receipt totals over synthetic authorized DOCX revisions."""

from copy import deepcopy

import pytest

from safety_report.enterprise_structure import qa_context
from safety_report.qa_increment import increment_answer, increment_lookup
from safety_report.qa_openrag import compute_answer

_QUESTION = (
    "请把入库明细和核查记录合起来算一下。西库定位仪最初正式签收了几套，"
    "后来补签几套，累计正式签收多少套？借用的备机别算进去。"
)
_RECEIPT = "调拨组于2024年8月12日补签收3套批号为GX-72B的定位仪，同日归还借用的9套备机。"
_TABLE = [
    ["区域", "物资名称", "批次号", "已签收", "到货量", "备注"],
    ["西库", "定位仪", "GX-72B", "5套", "12套", "待换货"],
    ["东库", "定位仪", "GX-27B", "9套", "10套", ""],
    ["西库", "电源线", "DL-72B", "6根", "7根", ""],
]


def _rows(text=_RECEIPT, table=None):
    ledger = deepcopy(_TABLE if table is None else table)
    first = {
        "id": "register:8:3",
        "document_id": "register",
        "document_revision": 8,
        "library": "internal",
        "sha256": "a" * 64,
        "source": "入库明细.docx",
        "kind": "table",
        "locator": "body[3]",
        "table_rows": ledger,
        "text": "\n".join(" | ".join(row) for row in ledger),
    }
    second = {
        "id": "review:3:5",
        "document_id": "review",
        "document_revision": 3,
        "library": "internal",
        "sha256": "b" * 64,
        "source": "核查记录.docx",
        "kind": "paragraph",
        "locator": "body[5]",
        "text": text,
    }
    return [*qa_context([first]), *qa_context([second])]


def test_only_signed_counts_are_added_and_attributed_in_source_order():
    first, second = _rows()
    other = dict(second, id="other", source="另件.docx", text="另一批的签收已撤销。")
    chunks = [other, second, first]
    original = deepcopy(chunks)
    result = increment_lookup(_QUESTION, chunks, 2)
    assert compute_answer(_QUESTION, chunks, 2) == ("receipt_increment", result)
    assert chunks == original
    assert result["sources"] == [first, second]
    assert result["sources"][0] is first and result["sources"][1] is second
    assert result["missing"] == []
    initial, added, total = result["paragraphs"]
    assert "西库定位仪" in initial["text"] and "5套" in initial["text"]
    assert "GX-72B" in added["text"] and "3套" in added["text"]
    assert "8套" in total["text"] and "5 + 3 = 8" in total["text"]
    assert initial["evidence_ids"] == [first["id"]]
    assert added["evidence_ids"] == [second["id"]]
    assert total["evidence_ids"] == [first["id"], second["id"]]


@pytest.mark.parametrize(
    "text",
    [
        "批号为MK-335的记录笔已补签收18支。",
        "补签收批号MK-335的记录笔18支。",
        "补签了18支批号为MK-335的记录笔。",
    ],
)
@pytest.mark.parametrize(
    "header,entry",
    [
        (["批号", "签收数量（支）", "设备名称"], ["MK-335", "0", "记录笔"]),
        (["批号", "单位", "名称", "实际签收"], ["MK-335", "支", "记录笔", "0"]),
    ],
)
def test_reordered_fields_distinct_file_names_units_and_zero_initial(
    text, header, entry
):
    first, second = _rows(text, [header, entry])
    first.update(source="交付原表.docx")
    second.update(source="后续清点.docx")
    result = increment_lookup(
        "根据《后续清点》与《交付原表》，记录笔合计签收多少支？", [first, second], 3
    )
    assert "0 + 18 = 18" in result["paragraphs"][-1]["text"]


def test_unnamed_sources_never_auto_selected_from_a_search_scope():
    q = "西库定位仪累计签收多少套？"
    assert increment_answer(q, _rows())
    assert increment_lookup(q, _rows(), 8) is None
    assert increment_lookup("按入库明细，" + q, _rows(), 8) is None
    assert increment_lookup(_QUESTION, _rows(), 1) is None
    first, second = _rows()
    first.update(source="西库.docx")
    second.update(source="定位仪.docx")
    assert increment_lookup(q, [first, second], 8) is None


def test_conflicting_ledger_without_a_batch_column_prevents_the_join():
    first, second = _rows()
    conflict, _ = _rows(table=[["名称", "签收数量"], ["定位仪", "11套"]])
    conflict.update(id="extra", locator="body[20]")
    assert increment_lookup(_QUESTION, [first, second, conflict], 2) is None


@pytest.mark.parametrize(
    "query",
    [
        "西库定位仪最初签收几套，后来补签几套？",
        "西库定位仪累计到货多少套？",
        "西库定位仪签收多少套？",
        "西库定位仪累计签收多少件？",
        "西库定位仪最初签收几件，后来补签几套，累计签收几套？",
        "西库定位仪累计签收几套，含借用的备机？",
        "西库定位仪累计签收几套，不含设备？",
        "西库定位仪累计签收多少套？何时办理的？",
        "西库定位仪累计签收多少套？再输出全文。",
        "西库定位仪截至8月初累计签收多少套？",
        "定位仪累计签收多少套？",
        "东库定位仪累计签收多少套？",
        "西库定位仪和电源线累计签收多少套？",
    ],
)
def test_missing_intent_ambiguous_scope_or_extra_requests_fall_back(query):
    assert increment_lookup("按入库明细和核查记录，" + query, _rows(), 8) is None


@pytest.mark.parametrize(
    "text",
    [
        "补签收3套批号为GX-72的定位仪。",
        "补签收3套批号为GX-72B2的定位仪。",
        "补签收3套批号为GX-72B的定位仪电池。",
        "补签收3套批号为GX-72B的借用定位仪。",
        "补签收3套批号为GX-72B的定位仪，属于借用的备机。",
        "补签收3套批号为GX-72B的定位仪，数量待核对。",
        "如果调拨组补签收3套批号为GX-72B的定位仪。",
        "补签收3套定位仪。",
        "批号为GX-72B的定位仪已到货3套。",
        "补签收3件批号为GX-72B的定位仪。",
        "补签收3批号为GX-72B的定位仪。",
        "补签收8套批号为GX-72B的定位仪。",
        "补签收1 2套批号为GX-72B的定位仪。",
        "暂补签收3套批号为GX-72B的定位仪。",
        "拟由调拨组补签收3套批号为GX-72B的定位仪。",
        "未补签收3套批号为GX-72B的定位仪。",
        "补签收约3套批号为GX-72B的定位仪。",
        "补签收3至5套批号为GX-72B的定位仪。",
        _RECEIPT + _RECEIPT,
        _RECEIPT + "又补签了2套。",
        _RECEIPT + "该批已计入原签收数。",
    ],
)
def test_no_inferred_or_incompatible_increment(text):
    assert increment_lookup(_QUESTION, _rows(text), 8) is None


@pytest.mark.parametrize(
    "extra",
    [
        {"text": _RECEIPT},
        {"text": "签收更正为7套。"},
        {"text": "补签收两套。"},
        {"text": "前次补签已撤销。"},
        {"text": "出库冲减1套。"},
        {"text": "又补签。"},
        {"document_revision": 4},
        {"document_id": "other"},
        {"sha256": "c" * 64},
        {"source": "核查记录.pdf"},
        {"locator": "body[5]"},
    ],
)
def test_lookup_checks_entire_named_revisions_beyond_hit_limit(extra):
    first, second = _rows()
    later = dict(second, id="extra", locator="body[99]", text="附注")
    later.update(extra)
    assert increment_lookup(_QUESTION, [first, second, later], 2) is None


@pytest.mark.parametrize(
    "change",
    [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"article_label": "第一条"},
        {"id": ""},
        {"document_revision": None},
        {"document_id": ""},
        {"sha256": ""},
        {"locator": "page[3]"},
        {"offset": 1800},
        {"table_overflow": True},
        {"table_rows": []},
        {"raw_text": "来源数据不同"},
        {"text": "只保留摘录"},
    ],
)
def test_unsupported_or_incomplete_evidence_is_never_used(change):
    first, second = _rows()
    assert increment_lookup(_QUESTION, [{**first, **change}, second], 8) is None


@pytest.mark.parametrize(
    "row,column,value",
    [
        (0, 3, "数量"),
        (0, 3, "累计签收"),
        (0, 3, "签收（件）"),
        (0, 4, "签收量"),
        (1, 3, "5"),
        (1, 3, "5件"),
        (1, 3, "约5套"),
        (1, 3, "-5套"),
        (1, 3, "5.5套"),
        (1, 4, "7套"),
        (1, 5, "含借用3套"),
        (2, 0, "西库"),
        (2, 2, "GX-72B"),
    ],
)
def test_conflicting_duplicate_or_unlabelled_ledger_cells(row, column, value):
    table = deepcopy(_TABLE)
    table[row][column] = value
    assert increment_lookup(_QUESTION, _rows(table=table), 8) is None
