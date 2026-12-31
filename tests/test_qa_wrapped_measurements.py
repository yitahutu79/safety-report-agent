"""A wrapped device measurement must survive line scoring as one source span."""

import pytest

from safety_report.qa_packing import _clip, _norm, compact_evidence


def _noise():
    return "\n".join(
        f"BA-{i} 额定功率和额定电流见附页 {i}。" for i in range(100, 130)
    )


def test_keep_numeric_continuations_with_queried_record_in_long_hit():
    facts = "BA-301\n额定功率：\n5.3 kW\n额定电流：\n23 A"
    hit = {
        "id": "a",
        "source": "机组记录.docx",
        "locator": "body[20]",
        "text": _noise() + "\n" + facts,
    }
    q = "BA-301 的台账里，额定功率和额定电流是多少？"
    text = compact_evidence(q, [hit])[0]["text"]
    assert facts in text
    assert len(text) <= 600
    assert hit["text"] == _noise() + "\n" + facts


@pytest.mark.parametrize("code", ["M-8", "M-80", "XM-8", "M-8B"])
def test_close_names_do_not_break_record_or_select_wrong_value(code):
    labels = ["M-8", "M-80", "XM-8", "M-8B"]
    records = [f"{name}\n校验偏差：\n≤ {10 + i}.1 %" for i, name in enumerate(labels)]
    clipped = _clip(_norm(f"{code} 校验偏差多少？"), "\n".join(records), 27)
    assert clipped == records[labels.index(code)]


def test_keep_all_versions_when_repeated_record_fits():
    records = ["UV-1\n波长：\n321 nm", "UV-1\n波长：\n325 nm"]
    clipped = _clip(_norm("核对 UV-1 的波长"), _noise() + "\n" + "\n".join(records), 46)
    assert all(record in clipped for record in records)


def test_keep_label_and_value_together_when_no_identifier_is_present():
    facts = "回水最低温度：\n-3.75 ℃"
    text = "回水最低温度：参见测试簿。\n" * 36 + facts
    clipped = _clip(_norm("回水最低温度是多少？"), text, 64)
    assert facts in clipped


def test_continuations_cannot_jump_over_a_header():
    text = "GM-7\n累计里程：\nGM-70\n累计里程：\n210 km\n" + _noise()
    clipped = _clip(_norm("GM-7 累计里程多少？"), text, 20)
    assert "210 km" not in clipped


def test_long_run_of_fields_keeps_asked_values_and_their_identifier():
    record = "CT-09\n批次：\n58\n最大电压：\n60 V\n探头数：\n12个\n最低温度：\n-20 ℃"
    clipped = _clip(_norm("CT-09 的最大电压和最低温度"), record, 36)
    assert clipped == "CT-09\n最大电压：\n60 V\n最低温度：\n-20 ℃"


def test_insufficient_space_for_duplicate_readings_does_not_pick_one():
    text = "M-15\n量程：\n32 km\n量程：\n27 km"
    assert not _clip(_norm("M-15 的量程"), text, 19)


def test_do_not_parse_a_sentence_as_a_number_or_merge_across_blank_lines():
    from safety_report.qa_packing import _measurement_spans

    lines = ["CT-1", "油压：", "", "200 Pa", "电流：", "示例值为 5 A"]
    assert _measurement_spans("油压和电流", lines, 50) == (lines, {})


@pytest.mark.parametrize("reading", ["21 mg/m³", "21（修正后）"])
def test_later_field_cannot_be_reassigned_to_the_first_device(reading):
    body = f"A-01\n温度：\n22℃\nA-02\n温度：\n28℃\n粉尘浓度：\n{reading}\n"
    text = _clip(_norm("A-01的粉尘浓度是多少？"), body + "其他内容" * 160, 600)
    assert "A-01" in text
    if reading in text:
        assert "A-02" in text.split("A-01")[1].split(reading)[0]


def test_other_identifiers_do_not_outrank_a_direct_fact():
    lead = "A-01的压力是0.3MPa。"
    other = "\n".join(f"B-{i:02}\n压力：\n{i}MPa" for i in range(1, 55))
    text = _clip(_norm("A-01的压力是多少？"), lead + "\n" + other, 600)
    assert lead in text


@pytest.mark.parametrize("q", ["A–01到A-03各点位的压力最大值是多少？", "除A-01外其他点位压力如何？"])
def test_near_records_are_not_removed_from_ranges_or_exclusions(q):
    records = [f"A-0{i}\n压力：\n{value} MPa" for i, value in enumerate([3, 9, 4], 1)]
    text = _clip(_norm(q), "\n".join(records) + "\n" + _noise(), 600)
    assert all(record in text for record in records)


def test_repeated_identifier_in_logs_does_not_evict_requested_dates():
    logs = "\n".join(f"第{i}天 A-01 设备运行正常，传感器已复核。" for i in range(1, 33))
    fact = "内部检验日期和下次外部检验日期分别为2024年9月和2026年9月。"
    text = "运行压力：\n23 kPa\n" + logs + "\nA-01\n" + fact
    q = "A-01的内部检验日期和下次外部检验日期分别是什么？"
    assert fact in _clip(_norm(q), text, 600)


def test_keep_bracketed_units_when_clipping_long_record():
    fact = "A-01\n设计压力（MPa）：\n1.2"
    filler = "\n".join(f"通道{i}温度：\n{i}℃" for i in range(1, 55))
    text = fact + "\n" + filler + "\nB-01\n设计压力（MPa）：\n8.7"
    assert fact in _clip(_norm("A-01的设计压力是多少？"), text, 600)
