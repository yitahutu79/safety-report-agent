"""Excel records at the authorized, pre-packing boundary."""

import os
from copy import deepcopy
from hashlib import sha256

import pytest
from openpyxl import Workbook

from safety_report.enterprise_ingest import _parse_native, qa_context
from safety_report.enterprise_store import EnterpriseStore
from safety_report.qa_docling import apply_docling_context, parse_with_docling
from safety_report.qa_plan_sheet import sheet_fields


def test_real_store_keeps_sparse_addresses_and_units(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "native")
    monkeypatch.delenv("ANSHE_QA_RERANK_DIR", raising=False)
    path = tmp_path / "记录.xlsx"
    book = Workbook()
    tab = book.active
    tab.title = "制造台账"
    tab.append(["样本编号", None, "体积(m³)", "采购日期"])
    tab.append(["G-42", None, 0.5, "2026-01-01"])
    book.save(path)
    book.close()
    store = EnterpriseStore(tmp_path / "kb", "internal", os.urandom(32))
    user = store.auth(store.bootstrap()["token"])
    rows = _parse_native(path)
    assert not sheet_fields(qa_context(rows)[1])
    doc = store.ingest(user, path.name, path.read_bytes(), rows)
    store.approve(user, doc["id"])
    hits = store.search(user, "样本编号 G-42 的体积是多少？", semantic=False, qa=True)
    row = next(h for h in hits["results"] if h["locator"].endswith(":row[2]"))
    before = deepcopy(row)
    assert sheet_fields(row) == (
        ("样本编号", "G-42"),
        ("体积(m³)", "0.5"),
        ("采购日期", "2026-01-01"),
    )
    assert row == before


def _row():
    return {
        "id": "doc:3:7",
        "document_id": "doc",
        "document_revision": 3,
        "sha256": "a" * 64,
        "source": "记录.xlsx",
        "kind": "paragraph",
        "library": "internal",
        "corpus": "project",
        "sheet_name": "测量记录",
        "sheet_index": 1,
        "locator": "xl/worksheets/sheet7.xml:row[12]",
        "sheet_headers": {"C": "样本编号", "AA": "温度（℃）"},
        "raw_text": "C12=G-42 | AA12=-3.5",
        "text": "测量记录\n样本编号=G-42 | 温度（℃）=-3.5",
    }


def test_physical_sheet_filename_is_independent_of_tab_order():
    assert sheet_fields(_row()) == (("样本编号", "G-42"), ("温度（℃）", "-3.5"))
    for key in _row():
        row = _row()
        del row[key]
        assert sheet_fields(row) == (), key


@pytest.mark.parametrize(
    "changes",
    [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"classification": "public_regulation"},
        {"status": "draft"},
        {"document_id": "other"},
        {"document_revision": 4},
        {"document_revision": True},
        {"document_revision": 2**63},
        {"id": "doc:3:7:8"},
        {"id": "doc:3:-1"},
        {"source": "记录.xls"},
        {"source": "另存/记录.xlsx"},
        {"sha256": "unverified"},
        {"article_label": "第一条"},
        {"cell_address": "C12"},
        {"sheet_name": "别表"},
        {"sheet_index": False},
        {"sheet_headers": []},
        {"sheet_headers": {"C": "样本编号"}},
        {"sheet_headers": {"C": "温度（℃）", "AA": "样本编号"}},
        {"locator": "xl/worksheets/sheet7.xml:row[13]"},
        {"locator": "xl/worksheets/sheet7.xml:row[1048577]"},
        {"text": "测量记录\n样本编号=G-42"},
        {"text": "测量记录\n样本编号=G-42 | 温度（℃）=***"},
        {"text": "测量记录\n样本编号=G-42 | 温度（℃）=-3.50"},
        {"raw_text": "C12=G-42 | AA13=-3.5"},
        {"raw_text": "C12=G-42 | C12=-3.5"},
        {"raw_text": "C12=G-42 | AA012=-3.5"},
        {"raw_text": "C12=G-42 | AA12=-3.5 | AB12=隐藏"},
        {"raw_text": "C12=G-42 | AA12=-3.5\nAB13=隐藏"},
        {"formula": "=D12-E12"},
        {"docling": {}},
        {"docling_header_locators": []},
    ],
)
def test_incomplete_or_mismatched_row_declines(changes):
    assert sheet_fields(_row() | changes) == ()


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "=1+2",
        "+SUM(C3:C9)",
        "-A20",
        "＠SUM(A2)",
        "#REF!",
        "#DIV/0!",
        "NaN",
        "Infinity",
        "***",
        "…",
        "1\n2",
        "4 | B12=8",
        "4\u200b5",
        "3=4",
    ],
)
def test_ambiguous_or_erroneous_values_even_if_agreeing(value):
    row = _row()
    for key in ("text", "raw_text"):
        row[key] = row[key].replace("-3.5", value)
    assert sheet_fields(row) == ()


@pytest.mark.parametrize("header", ["样本编号", "样 本编号", " ", "数量=合计"])
def test_repeated_or_ambiguous_headers(header):
    row = _row()
    row["sheet_headers"]["AA"] = header
    row["text"] = row["text"].replace("温度（℃）", header)
    assert sheet_fields(row) == ()


def test_real_docling_title_units_and_changed_references(tmp_path):
    pytest.importorskip("docling.backend.msexcel_backend")
    path = tmp_path / "称量.xlsx"
    book = Workbook()
    tab = book.active
    tab.append(["甲厂", None])
    tab.merge_cells("A1:B1")
    tab.append(["样本编号", "质量（kg）"])
    tab.append(["G-42", 0.5])
    tab.append(["G-43", 5])
    book.save(path)
    book.close()
    rows, _ = parse_with_docling(path, _parse_native(path))
    digest = sha256(path.read_bytes()).hexdigest()
    rows = [
        dict(
            r,
            library="internal",
            corpus="project",
            document_id="d",
            document_revision=1,
            id=f"d:1:{n}",
            sha256=digest,
        )
        for n, r in enumerate(rows)
    ]
    row = apply_docling_context(qa_context(rows))[2]
    assert sheet_fields(row) == (
        ("甲厂 / 样本编号", "G-42"),
        ("甲厂 / 质量（kg）", "0.5"),
    )
    assert not sheet_fields(row | {"sha256": "a" * 64})
    assert not sheet_fields(row | {"docling_header_locators": [row["locator"]]})
    for change in (
        {"group": [2, "A"]},
        {"title": [1, "B"]},
        {"title": [True, "A"]},
        {"headers": {"A": [2, "A"], "B": [2, "A"]}},
    ):
        changed = deepcopy(row)
        changed["docling"]["regions"][0].update(change)
        assert not sheet_fields(changed)
    row["docling"]["regions"] *= 2
    assert not sheet_fields(row)
