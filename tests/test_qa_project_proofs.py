import json
from unittest.mock import Mock

import pytest
from tools.qa_online_reader import build_reader

from safety_report import provider
from safety_report.qa_equation import checked_text
from safety_report.qa_table_units import validation_rows


def block(n, text, did="x", kind="paragraph"):
    return {
        "document_id": did,
        "document_revision": 2,
        "source": "值班表.docx",
        "text": text,
        "id": f"{did}:2:{n}",
        "kind": kind,
        "locator": f"body[{n}]",
    }


def test_chain_must_retain_sources_and_cannot_validate_unrelated_occurrences():
    rows = [block(0, "甲组12件"), block(1, "乙组4件"), block(2, "损坏3件")]
    verified = []
    assert (
        checked_text("合计12+4=16件。", rows[:2], prior=[], results=verified)
        == "合计12+4。"
    )
    assert checked_text("剩余16-3=13件。", rows[1:], prior=verified, results=[]) is None
    assert checked_text("剩余16-3=14件。", rows, prior=verified, results=[]) is None
    assert (
        checked_text("剩余16-3=13件。其他16件。", rows, prior=verified, results=[])
        == "剩余-3。其他16件。"
    )
    assert checked_text("剩余16-3=13件。", rows, prior=[], results=[]) is None
    assert (
        checked_text("合计12+4=16件，剩余16-3=13件。", rows, prior=[], results=[])
        == "合计12+4，剩余-3。"
    )
    pending = []
    assert (
        checked_text("合计12+4=16件，剩余16-3=12件。", rows, prior=[], results=pending)
        is None
    )
    assert not pending


@pytest.mark.parametrize(
    "note,unit",
    [
        ("下表按人数统计。", "人"),
        ("本表单位为件。", "件"),
        ("下表按人数统计，但另有规定。", ""),
        ("以人数统计前表。", ""),
        ("下表按人数统计，另按吨统计。", ""),
    ],
)
def test_table_note_and_header_are_bound_to_one_document(note, unit):
    rows = [
        block(1, note),
        block(2, "汇总表"),
        block(
            3, "序号 | 登记 | 处理时长（分） | 重量（吨）\n15 | 9 | 6 | 3", kind="table"
        ),
    ]
    known = {r["id"]: r for r in rows}
    view, notes = validation_rows([rows[2]], known)
    assert view[0]["text"].endswith("15 | 9" + unit + " | 6分钟 | 3吨")
    assert notes == ([rows[0]] if unit else [])
    assert rows[2]["text"].endswith("15 | 9 | 6 | 3")
    rows[0]["document_revision"] = 1
    assert not validation_rows([rows[2]], known)[1]


def test_high_reasoning_only_when_requested_and_never_log_internal_fields(monkeypatch):
    config = {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-v4-pro",
        "api_key": "dummy",
    }
    q = "谁在值班？"
    row = block(0, "值班人员未定。")
    reader = build_reader(config, {q}, {row["source"]}, reasoning=True)
    answer = {"paragraphs": [], "missing": ["值班名单"]}
    request = Mock(
        return_value={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(answer),
                        "reasoning_content": "private",
                    }
                }
            ]
        }
    )
    monkeypatch.setattr(provider, "request_json", request)
    assert reader("问题", {"question": q, "evidence": [row]}, {}) == answer
    body = request.call_args.args[2]
    assert (
        body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "high"
    )
    assert "temperature" not in body and body["max_tokens"] == 6144
    assert "private" not in str(reader.audit)


def test_numeric_only_addition_inherits_a_proven_count_unit():
    rows = [block(0, "订购26套，退回3套")]
    pending = []
    assert checked_text("实收26-3=23。", rows, prior=[], results=pending)
    assert pending[0][0].unit == "套"
    assert checked_text("实收26-3=23件。", rows, prior=[], results=[]) is None
    mixed = [block(0, "甲26套，乙3件")]
    assert checked_text("合计26+3=29。", mixed, prior=[], results=[]) is None


@pytest.mark.parametrize(
    "text,answer",
    [
        ("甲到货12件，乙到货8件。", "合计12件+12件=24件"),
        ("重量12至15吨，另有8吨。", "合计15吨+8吨=23吨"),
        ("重量12吨到15吨，另有8吨。", "合计12吨+8吨=20吨"),
        ("编号 | 到货量\n12 | 8", "合计12+8=20"),
        ("编号为12，数量8。", "合计12+8=20"),
    ],
)
def test_block_duplicate_or_non_quantity_operands(text, answer):
    row = block(0, text)
    assert checked_text(answer, [row, row]) is None


def test_same_values_in_distinct_cells_are_possible():
    row = block(0, "甲组到货12件，乙组到货12件。")
    assert checked_text("总到货12件+12件=24件", [row])


def test_rate_is_not_a_count():
    table = block(0, "名称 | 单价/元/件 | 到货件数\n零件 | 12 | 8", kind="table")
    view, notes = validation_rows([table], {table["id"]: table})
    assert not notes and "12元/件" in view[0]["text"]
    assert checked_text("到货总数12件+8件=20件", view) is None
    assert checked_text("总价12元/件×8件=96元", view)


@pytest.mark.parametrize(
    "source",
    [
        "12月9日开始时间为09:10，10日完成时间10:00。",
        "昨日开始时间为09:10，今日完成时间10:00。",
    ],
)
def test_implicit_day_change_rejected(source):
    from safety_report.qa_time_equation import checked_times

    assert checked_times("经过10:00-09:10=50分钟。", [block(0, source)]) is None
