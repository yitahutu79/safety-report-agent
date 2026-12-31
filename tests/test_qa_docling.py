"""Offline tests. The native parser always supplies the visible evidence."""

import sys
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest
from openpyxl import Workbook

from safety_report import qa_docling
from safety_report.enterprise_ingest import parse, qa_context
from safety_report.qa_docling import apply_docling_context, parse_with_docling


def _sheet(path):
    book = Workbook()
    tab = book.active
    tab.title = "设备台账"
    tab.append(["西区", None, None, "东区", None])
    tab.merge_cells("A1:B1")
    tab.merge_cells("D1:E1")
    tab.append(["设备", "台数", None, "设备", "台数"])
    tab.append(["样机甲", 11, None, "样机乙", 22])
    tab.append(["样机丙", 33, None, "样机丁", 44])
    book.save(path)
    book.close()
    return parse(path)


def _table(rows, left=0, top=0, sheet=1):
    grid = []
    for i, row in enumerate(rows):
        grid.append(
            [
                NS(
                    text=str(v),
                    row_span=1,
                    col_span=1,
                    start_row_offset_idx=i,
                    start_col_offset_idx=j,
                    end_row_offset_idx=i + 1,
                    end_col_offset_idx=j + 1,
                    column_header=i == 0,
                )
                for j, v in enumerate(row)
            ]
        )
    cells = [cell for row in grid for cell in row]
    box = NS(
        coord_origin=NS(value="TOPLEFT"),
        as_tuple=lambda: (left, top, left + len(rows[0]), top + len(rows)),
    )
    return NS(
        self_ref=f"#/tables/{left}",
        prov=[NS(page_no=sheet, bbox=box)],
        data=NS(
            num_rows=len(rows), num_cols=len(rows[0]), table_cells=cells, grid=grid
        ),
    )


@pytest.fixture
def sheet_rows(tmp_path, monkeypatch):
    path = tmp_path / "sheet.xlsx"
    rows = _sheet(path)
    tables = [
        _table([["设备", "台数"], ["样机甲", 11], ["样机丙", 33]], top=1),
        _table([["设备", "台数"], ["样机乙", 22], ["样机丁", 44]], left=3, top=1),
    ]
    monkeypatch.setattr(qa_docling, "_convert", lambda *_: tables)
    return path, rows, tables


def test_sparse_parallel_columns_are_not_swapped_or_relabelled(sheet_rows):
    path, rows, _ = sheet_rows
    saved = deepcopy(rows)
    chunks, stats = parse_with_docling(path, rows)
    assert stats["matched_tables"] == 2 and stats["enhanced_chunks"] == 2
    assert saved == rows
    assert [{k: v for k, v in c.items() if k != "docling"} for c in chunks] == rows
    assert "西区" not in str(chunks[2]["docling"])
    context = qa_context(chunks)
    before = deepcopy(context)
    result = apply_docling_context(context)
    assert context == before
    assert [r["locator"] for r in result] == [r["locator"] for r in rows]
    assert result[2]["raw_text"] == rows[2]["text"]
    assert "西区 / 设备=样机甲 | 西区 / 台数=11" in result[2]["text"]
    assert "东区 / 设备=样机乙 | 东区 / 台数=22" in result[2]["text"]
    assert result[2]["docling_header_locators"] == [
        rows[0]["locator"],
        rows[1]["locator"],
    ]
    assert result[2]["source_heading"] == "设备台账"


@pytest.mark.parametrize(
    "adjust",
    [
        {"document_id": "other"},
        {"document_revision": 3},
        {"library": "public"},
        {"sheet_name": "other"},
        {"sheet_index": 5},
        {"sha256": "changed"},
        {"locator": "xl/worksheets/sheet1.xml:row[900]"},
        {"text": "裁剪片段"},
    ],
)
def test_scope_and_changed_headers_never_resolve(sheet_rows, adjust):
    path, rows, _ = sheet_rows
    chunks, _ = parse_with_docling(path, rows)
    context = qa_context(chunks)
    context[0].update(adjust)
    assert apply_docling_context(context) == context
    assert apply_docling_context(context[1:]) == context[1:]


def test_no_hidden_data_reintroduced_when_text_was_cropped(sheet_rows):
    path, rows, _ = sheet_rows
    chunks, _ = parse_with_docling(path, rows)
    context = qa_context(chunks)
    context[2]["text"] = "只显示样机甲"
    assert apply_docling_context(context)[2]["text"] == "只显示样机甲"


def test_wrong_sheet_and_disagreement_skip_region(sheet_rows):
    path, rows, tables = sheet_rows
    tables[0].prov[0].page_no = 4
    tables[1].data.table_cells[0].text = "不可借用的文本"
    chunks, stats = parse_with_docling(path, rows)
    assert stats["status"] == "skipped" and stats["matched_tables"] == 0
    assert rows == chunks
    assert sum(stats["skipped"].values()) == 2


def test_native_mismatch_fails_closed(sheet_rows):
    path, rows, _ = sheet_rows
    rows[2]["text"] = "A3=被改动的单元格"
    with pytest.raises(ValueError, match="不一致"):
        parse_with_docling(path, rows)


def test_format_and_missing_optional_dependency_are_explicit(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="DOCX"):
        parse_with_docling(tmp_path / "legacy.xls", [])
    path = tmp_path / "a.xlsx"
    rows = _sheet(path)
    monkeypatch.setitem(sys.modules, "docling.datamodel.base_models", None)
    with pytest.raises(RuntimeError, match="Docling"):
        parse_with_docling(path, rows)


def test_real_docling_excel_when_installed(tmp_path):
    pytest.importorskip("docling.backend.msexcel_backend")
    path = tmp_path / "test.xlsx"
    rows = _sheet(path)
    enhanced, stats = parse_with_docling(path, rows)
    assert stats["matched_tables"] >= 2
    line = apply_docling_context(qa_context(enhanced))[2]
    assert "西区 / 台数=11" in line["text"] and "东区 / 台数=22" in line["text"]


def test_real_docling_word_keeps_original_body_and_row_boundaries(tmp_path):
    pytest.importorskip("docling.backend.msword_backend")
    from docx import Document

    path = tmp_path / "equipment.docx"
    doc = Document()
    doc.add_heading("台账", level=1)
    doc.add_paragraph("表1 设备参数")
    tbl = doc.add_table(rows=3, cols=2)
    for row, entries in zip(
        tbl.rows, [["设备名称", "额定功率"], ["样机甲", "120 kW"], ["样机乙", "32 kW"]]
    ):
        for cell, value in zip(row.cells, entries):
            cell.text = value
    doc.save(path)
    native = parse(path)
    enhanced, stats = parse_with_docling(path, native)
    assert stats["matched_tables"] == 1
    result = apply_docling_context(qa_context(enhanced))[-1]
    assert result["locator"] == "body[2]"
    assert result["docling"]["row_locators"] == ["body[2]/tr[1]", "body[2]/tr[2]"]
    assert result["docling"]["header_locators"] == ["body[2]/tr[0]"]
    assert result["raw_text"] == native[-1]["text"]
    assert "额定功率" in result["source_heading"]
    cropped = qa_context(enhanced)
    cropped[-1]["text"] = "只显示样机甲"
    assert apply_docling_context(cropped) == cropped
    # Duplicate grids must not be guessed by ordinal position.
    dupe = doc.add_table(rows=3, cols=2)
    for x, y in zip(dupe._cells, tbl._cells):
        x.text = y.text
    doc.save(path)
    native = parse(path)
    enhanced, stats = parse_with_docling(path, native)
    assert stats["matched_tables"] == 0 and enhanced == native


def test_open_profile_validates_against_native_sheet_once(sheet_rows, monkeypatch):
    path, rows, tables = sheet_rows
    calls = []

    def convert(blob, filename):
        calls.append(filename)
        return tables

    monkeypatch.setattr(qa_docling, "_convert", convert)
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    enhanced = parse(path)
    assert calls == [path.name]
    assert enhanced[2]["docling"]["regions"]
    assert [{k: v for k, v in c.items() if k != "docling"} for c in enhanced] == rows
    monkeypatch.setenv("ANSHE_QA_ENGINE", "bge")
    assert parse(path) == rows
    assert calls == [path.name]
