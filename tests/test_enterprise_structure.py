from copy import deepcopy
from datetime import datetime

import pytest

from safety_report.documents import block_chunks
from safety_report.enterprise_ingest import parse, qa_context, section_chunks
from safety_report.knowledge_qa import article_matches
from safety_report.rag_workbench import spreadsheet_matches


def _paragraphs(*lines):
    return [
        {"locator": f"body[{i}]", "kind": "paragraph", "text": text}
        for i, text in enumerate(lines)
    ]


def test_item_and_paragraph_retain_local_hierarchy_and_source_positions():
    rows = _paragraphs(
        "第六条  甲行业包括下列工种：",
        "（一）甲工种；",
        "（二）乙工种。",
        "后续工种另附清单。",
        "第七条  乙行业有下列工种：",
        "（一）丙工种。",
        "附件1 项目清单",
        "未分类条目。",
    )
    copy = deepcopy(rows)
    view = qa_context(rows)
    assert copy == rows
    assert [r["locator"] for r in view] == [r["locator"] for r in rows]
    assert view[2]["raw_text"] == rows[2]["text"]
    assert view[2]["text"].startswith("第六条第二项 甲行业")
    assert view[3]["text"].startswith("第六条第二款 后续工种")
    assert view[5]["text"].startswith("第七条第一项 乙行业")
    assert article_matches("第六条有什么？", view) == view[:4]
    assert "article_label" not in view[-1]


def test_context_is_scoped_by_document_and_revision():
    a, b, c, d = _paragraphs(
        "第八条  项目甲：", "（一）第一条目。", "（一）第二条目。", "（一）第三条目。"
    )
    a.update(document_id="same", document_revision=1)
    b.update(document_id="other", document_revision=1)
    c.update(document_id="same", document_revision=2)
    d.update(document_id="same", document_revision=1)
    view = qa_context([a, b, c, d])
    assert view[1:3] == [b, c]
    assert "项目甲" in view[-1]["text"]


def test_excel_legacy_context_keeps_sheet_and_sparse_addresses():
    def cell(number, text, sheet=1):
        return {
            "locator": f"xl/worksheets/sheet{sheet}.xml:row[{number}]",
            "text": text,
        }

    raw = [
        cell(1, "A1=清单 | B1= | C1= | D1= | E1= | F1=编码-1"),
        cell(2, "A2=编号 | B2=项目 | C2=备注 | D2=材料 | E2=份数 | F2=证件"),
        cell(3, "A3=3 | C3=已核对 | F3=有"),
        cell(1, "A1=厂房 | B1=场地 | F1=备注", 2),
        cell(2, "A2=1号 | F2=无", 2),
    ]
    result = qa_context(raw)
    assert result[2]["text"] == "编号=3 | 备注=已核对 | 证件=有"
    assert result[4]["text"] == "厂房=1号 | 备注=无"
    assert spreadsheet_matches("工作表1 单元格 F3", result)[0]["text"] == "F3=有"


@pytest.mark.parametrize("mac", [False, True])
def test_excel_format_aware_date_without_turning_codes_into_dates(tmp_path, mac):
    from openpyxl import Workbook
    from openpyxl.utils.datetime import MAC_EPOCH

    file = tmp_path / "台账.xlsx"
    book = Workbook()
    if mac:
        book.epoch = MAC_EPOCH
    sheet = book.active
    sheet.title = "例行核查"
    sheet.append(["设备号", "检验日期", "下次检验日期", "检验时间", "原样文本"])
    sheet.append(
        [
            45721,
            datetime(2025, 6, 15),
            datetime(2026, 6, 15),
            datetime(2025, 6, 15, 12, 45),
            "45721",
        ]
    )
    sheet["B2"].number_format = 'yyyy"年"m"月"d"日"'
    book.save(file)
    raw = parse(file)
    assert raw[1]["text"].startswith("A2=45721 | B2=2025-06-15")
    row = qa_context(raw)[1]
    assert "下次检验日期=2026-06-15" in row["text"]
    assert "检验时间=2025-06-15 12:45:00" in row["text"]
    assert "原样文本=45721" in row["text"]
    assert row["text"].startswith("例行核查\n设备号=45721")
    assert spreadsheet_matches("单元格 B2", [row])[0]["text"] == "B2=2025-06-15"


def test_docx_native_rows_preserve_header_caption_and_complete_last_row():
    rows = [["序号", "岗位", "声级\n[dB(A)]"]]
    rows.extend([[str(n), f"车间{n}\n巡检工", str(n / 10)] for n in range(220)])
    blocks = _paragraphs("表 2.1-4  测试记录")
    blocks.append(
        {
            "kind": "table",
            "locator": "body[1]",
            "rows": rows,
            "text": "\n".join(" | ".join(r) for r in rows),
        }
    )
    raw = block_chunks(blocks, "digest", "table.docx")
    original = deepcopy(raw)
    chunks = section_chunks({"blocks": blocks, "chunks": raw}, False)
    assert [c["text"] for c in chunks] == [c["text"] for c in original]
    view = qa_context(chunks)
    assert len(view) >= 3
    assert [c["id"] for c in view] == [c["id"] for c in original]
    for chunk in view[1:]:
        assert chunk["table_caption"] == "表 2.1-4  测试记录"
        assert chunk["table_rows"][0][-1] == "声级[dB(A)]"
    assert view[-1]["table_rows"][-1] == ["219", "车间219巡检工", "21.9"]
    assert sum(len(c["table_rows"]) - 1 for c in view[1:]) == len(rows) - 1


def test_only_join_serial_continuations_in_same_section_and_revision():
    cap, first, page, last = _paragraphs(
        "表 2-1 采购记录", "上页", "工程部  第 2 页 共 3 页", "次页"
    )
    first.update(
        kind="table", table_rows=[["序号", "名称", "数量"], ["4", "橡皮", "10"]]
    )
    last.update(kind="table", table_rows=[["5", "胶带", "12"], ["6", "纸板", "20"]])
    rows = [cap, first, page, last]
    original = deepcopy(rows)
    part = qa_context(rows)[-1]
    assert part["table_rows"] == [first["table_rows"][0], *last["table_rows"]]
    assert (
        part["header_locator"] == first["locator"]
        and part["table_caption"] == cap["text"]
    )
    assert original == rows
    for delta in (
        {"source_heading": "新增章节"},
        {"document_revision": 11},
        {"table_rows": [["6", "跳号", "1"], ["7", "末项", "2"]]},
        {"table_rows": [["5", "缺列"], ["6", "末项"]]},
    ):
        assert "header_locator" not in qa_context([cap, first, page, last | delta])[-1]
    assert (
        "header_locator"
        not in qa_context([cap, first, page | {"text": "另表如下。"}, last])[-1]
    )


def test_previous_clause_reference_keeps_local_parent():
    a, b, c = _paragraphs("第五条 一般要求。", "补充要求。", "违反前款的，应当改正。")
    rows = qa_context([a | {"id": "a"}, b | {"id": "b"}, c | {"id": "c"}])
    assert rows[-1]["previous_clause_id"] == "b"
    assert (
        "previous_clause_id"
        not in qa_context([rows[0], c | {"document_revision": 3}])[-1]
    )
