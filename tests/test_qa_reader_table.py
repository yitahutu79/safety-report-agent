from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest

from safety_report.documents import NS, block_chunks, read_docx
from safety_report.enterprise_ingest import qa_context, section_chunks
from safety_report.qa_docling import _hash
from safety_report.qa_reader_table import render_table


def _word(body):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{NS["w"]}"><w:body>'
            f"<w:tbl>{body}</w:tbl></w:body></w:document>",
        )
    blocks, _ = read_docx(data)
    chunks = block_chunks(blocks, "digest", "台账.docx")
    rows = qa_context(section_chunks({"blocks": blocks, "chunks": chunks}, False))
    return [dict(row, text=row.get("raw_text", row["text"])) for row in rows]


def _tr(*cells):
    return (
        "<w:tr>"
        + "".join(
            f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in cells
        )
        + "</w:tr>"
    )


@pytest.fixture
def table():
    return _word(
        _tr("批 号", "重量（kg）", "备注")
        + _tr("B  5", "1.20", "")
        + _tr("B  5", "", "待  定")
    )[0]


def test_repeat_headers_with_exact_values_and_no_mutation(table):
    original = deepcopy(table)
    assert render_table(table) == (
        "批 号=B  5 | 重量（kg）=1.20 | 备注=\n批 号=B  5 | 重量（kg）= | 备注=待  定"
    )
    assert table == original


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "paragraph"},
        {"source": "台账.xlsx"},
        {"locator": "body[1]/tr[0]"},
        {"offset": 1},
        {"table_start_row": 3},
        {"table_overflow": True},
        {"header_locator": "body[0]"},
        {"table_group": "甲组"},
        {"table_simple": None},
        {"raw_text": "另一版本"},
        {"text": "节选"},
        {"table_rows": [["批号", "重量"], ["B  5", "1.20"]]},
        {"table_rows": [["批号", "重量"], ["B"]]},
        {"table_rows": [["批号", "重量"], ["B", None]]},
    ],
)
def test_return_unmodified_text_on_uncertain_scope_or_mismatch(table, changes):
    row = table | changes
    assert render_table(row) == row["text"]


@pytest.mark.parametrize(
    "header,values",
    [
        (("序号", "序 号"), ("1", "2")),
        (("序号", ""), ("1", "2")),
        (("ID", "Ｉｄ"), ("1", "2")),
        (("批号", "单位"), ("批 号", "单位")),
        (("批号", "单位"), ("B | 1", "kg")),
        (("批号", "单位"), ("B=1", "kg")),
        (("批号", "单位"), ("B\n1", "kg")),
    ],
)
def test_ambiguous_cell_or_header_keeps_raw(header, values):
    (row,) = _word(_tr(*header) + _tr(*values))
    assert render_table(row) == row["text"]


@pytest.mark.parametrize("tag", ["br", "cr", "tab", "drawing", "hMerge", "gridSpan"])
def test_word_markup_not_representable_as_plain_cells(tag):
    detail = _tr("A", "12")
    if tag in {"hMerge", "gridSpan"}:
        value = "restart" if tag == "hMerge" else "2"
        detail = detail.replace(
            "<w:tc>", f'<w:tc><w:tcPr><w:{tag} w:val="{value}"/></w:tcPr>', 1
        )
    else:
        detail = detail.replace("</w:r>", f"<w:{tag}/></w:r>", 1)
    (row,) = _word(_tr("仓位", "数量") + detail)
    assert "table_simple" not in row
    assert render_table(row) == row["text"]


def test_split_and_merged_word_tables_are_never_relabeled():
    head = _tr("仓位", "数量")
    split = _word(head + _tr("A", "12") * 300)
    assert len(split) > 1
    merged = _word(
        head
        + _tr("A", "12").replace(
            "<w:tc>", '<w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr>', 1
        )
        + _tr("", "14").replace("<w:tc>", "<w:tc><w:tcPr><w:vMerge/></w:tcPr>", 1)
    )
    ordinary = _word(head + _tr("A", "12") + _tr("A", "14"))
    assert merged[0]["text"] == ordinary[0]["text"]
    assert render_table(ordinary[0]) != merged[0]["text"]
    for row in split + merged:
        assert "table_simple" not in row
        assert render_table(row) == row["text"]


def test_docling_metadata_must_agree_with_original(table):
    table["docling"] = {
        "sha256": "digest",
        "text_sha256": _hash(table["text"]),
        "header_sha256": _hash(repr(table["table_rows"][0])),
        "locator": "body[0]",
        "header_locators": ["body[0]/tr[0]"],
        "row_locators": ["body[0]/tr[1]", "body[0]/tr[2]"],
    }
    assert render_table(table) != table["text"]
    for key in table["docling"]:
        changed = table | {"docling": table["docling"] | {key: "旧值"}}
        assert render_table(changed) == table["text"]
