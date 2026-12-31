"""Composite selectors should never join a certificate and a different device."""

from safety_report.knowledge_qa import _meeting_date
from safety_report.qa_packing import compact_evidence
from safety_report.qa_records import record_lookup


def _pack(question, rows):
    item = {
        "id": "a",
        "source": "台账.docx",
        "document_id": "d",
        "document_revision": 1,
        "text": "\n".join(" | ".join(row) for row in rows),
        "table_rows": rows,
        "locator": "body[1]",
    }
    return {c["id"]: c for c in compact_evidence(question, [item])}


def test_qualify_the_instrument_by_both_endpoints_and_unit():
    query = "压力表中量程0至2.5 MPa的检定证书编号和结论是什么？"
    rows = [
        ["名称", "规格型号", "检定证书编号", "结论"],
        ["压力表", "0-2.5MPa", "A67001", "合格"],
        ["压力表", "0-2.5kPa", "A67002", "合格"],
        ["压力表", "0-12.5MPa", "A67003", "不合格"],
    ]
    known = _pack(query, rows)
    matched, result = record_lookup(query, known)
    assert (
        matched
        and result["paragraphs"][0]["text"] == "检定证书编号为A67001，结论为合格。"
    )
    assert "67002" not in known["a"]["text"]
    assert not record_lookup(query.replace("2.5", "3.5"), known)[1]
    conflict = rows + [["压力表", "0-2.5MPa", "A67004", "不合格"]]
    assert not record_lookup(query, _pack(query, conflict))[1]


def test_report_and_agency_must_appear_together():
    q = "报告编号AB-2024/1100对应的型号是哪种，哪家机构检验？"
    rows = [
        ["名称", "规格型号", "报告编号", "检验机构"],
        ["测试设备", "FG-9", "AB-2024/11001", "乙机构"],
        ["测试设备", "FG-8", "AB-2024/1100", "甲机构"],
    ]
    known = _pack(q, rows)
    answer = record_lookup(q, known)[1]["paragraphs"][0]["text"]
    assert "甲机构" in answer and "FG-8" in answer and "乙机构" not in answer
    known["a"]["text"] = known["a"]["text"].replace("甲机构", "")
    assert not record_lookup(q, known)[1]


def test_compare_requires_two_distinct_identifiers():
    q = "报告编号AB-2024/1100与AB-2024/1101的型号一样吗，分别写明型号。"
    rows = [
        ["名称", "规格型号", "报告编号"],
        ["检测仪", "G-9", "AB-2024/1101"],
        ["检测仪", "G-8", "AB-2024/1100"],
    ]
    answer = record_lookup(q, _pack(q, rows))[1]["paragraphs"][0]["text"]
    assert "型号不同" in answer and "G-8" in answer and "G-9" in answer
    assert not record_lookup(q, _pack(q, rows[:2]))[1]


def test_source_requires_explicit_reliance_not_a_guess_from_location():
    q = "便携检测仪是依托还是自配？说明来源、规格型号和数量。"
    rows = [
        ["设备名称", "分布位置", "规格型号", "数量（个）备注"],
        ["便携检测仪", "依托东库", "P5", "3"],
    ]
    answer = record_lookup(q, _pack(q, rows))[1]["paragraphs"][0]["text"]
    assert "依托东库" in answer and "P5" in answer and "数量为3" in answer
    rows[1][1] = "东库"
    assert not record_lookup(q, _pack(q, rows))[1]


def test_do_not_move_a_meeting_date_to_a_different_event():
    q = "复审意见引用的评审会是哪天召开的？"
    t = "复审会召开日期是2024年5月1日。"
    assert (
        _meeting_date(q, t, [{"text": "依据2024年5月1日项目评审会上提出的意见。"}])
        == "评审会日期为2024年5月1日。"
    )
    for source in [
        "落款2024年5月1日。会上提到评审会。",
        "2024年5月1日复审会上提到原评审会。",
        "2024年5月2日项目评审会上提出的意见。",
    ]:
        assert _meeting_date(q, t, [{"text": source}]) == t


def test_parameter_corroboration_requires_exact_units_and_matching_equipment():
    from safety_report.qa_fields import corroborate

    q = "缓冲罐的规格与规程给出的容积相符吗？"
    record = {
        "text": "名称=缓冲罐 | 规格=12m³",
        "document_id": 1,
        "table_rows": [["名称", "规格"], ["缓冲罐", "12m³"]],
    }
    manual = {
        "text": "容器容积：12m3",
        "document_id": 2,
        "qa_field_title": "缓冲罐操作规程",
    }

    def references(extra):
        paragraph = {
            "text": "缓冲罐规格为12m³，与规程的容积相符。",
            "evidence_ids": ["a"],
        }
        corroborate(q, paragraph, {"a": record, "b": manual | extra})
        return paragraph["evidence_ids"]

    assert references({}) == ["a", "b"]
    for change in (
        {"text": "容器容积：12L"},
        {"text": "容器容积：20m3"},
        {"qa_field_title": "发电机操作规程"},
        {"document_id": 1},
    ):
        assert references(change) == ["a"]


def test_meeting_and_conference_share_the_same_event_anchor():
    text = "复审会议召开日期是2025年3月4日。"
    source = [{"text": "根据2025年3月4日项目评审会上专家提出的意见。"}]
    assert (
        _meeting_date("复审意见中提到的评审会是哪天？", text, source)
        == "评审会日期为2025年3月4日。"
    )


def test_matching_plans_are_separate_from_actual_completion():
    from safety_report.qa_records import matching_phase

    q = "两份文件三期新增设计产能与计划建成时间是否一致？"
    sample = {
        "document_id": "1",
        "document_revision": 2,
        "text": "三期建设新区，新增设计产能4万吨/年，计划2028年10月建成。",
    }
    other = {**sample, "document_id": "2"}
    result = matching_phase(q, {"x": sample, "y": other})
    assert result["paragraphs"][0]["evidence_ids"] == ["x", "y"]
    assert not matching_phase(q, {"x": sample, "y": sample})
    for replaced in (
        "三期设备准备，四期新增设计产能4万吨/年，计划2028年10月建成。",
        "三期新增设计产能4万吨/年，计划2028年11月建成。",
    ):
        assert not matching_phase(q, {"x": sample, "y": {**other, "text": replaced}})


def test_conditions_are_not_completed_measurements():
    from safety_report.qa_fields import event_gap

    q = "竣工时实测的电阻是多少？"
    c = {"text": "电阻要求不大于2欧。实测不满足要求时，应处理。"}
    assert event_gap(q, [c])["missing"]
    assert event_gap(q, [c, {"text": "记录显示实测值为1.7欧"}]) is None
    assert not event_gap("要求实测电阻最大是多少？", [c])


def test_bare_tonne_suffix_requires_a_named_mass_field():
    from safety_report.knowledge_qa import _supported_facts

    for label, valid in [
        ("最大库存量t", True),
        ("最大库存量T", False),
        ("最大库存量t/a", False),
        ("最大库存量kt", False),
    ]:
        assert (
            _supported_facts("最大库存量为25吨。", [{"text": label + "=25"}]) is valid
        )


def test_redundant_arrival_limit_requires_same_quoted_bound():
    from safety_report.knowledge_qa import _unrequested_followup

    q = "现场人员最迟多长时间内到达安全点？"
    reply = [{"text": "需在30秒内到达。", "evidence_ids": ["x"]}]
    for source, valid in [
        ("可在30秒内到达。", True),
        ("30秒后到达。", False),
        ("在90秒内到达。", False),
    ]:
        assert (
            _unrequested_followup(
                "具体到达时间的上限", q, reply, {"x": {"text": source}}
            )
            is valid
        )


def test_range_and_identifier_must_identify_the_same_row():
    from safety_report.qa_fields import table_lookup

    rows = [
        ["名称", "规格型号", "检定证书编号", "检定结论"],
        ["压力表", "0-1kPa", "TX-0001", "合格"],
        ["压力表", "0-1MPa", "TX-0002", "不合格"],
    ]
    query = "压力表检定证书编号TX-0001，量程0至1MPa的检定结论是什么？"
    for sample in (rows, rows[:2], [rows[0], rows[-1]]):
        assert not table_lookup(query, _pack(query, sample))
    valid = query.replace("TX-0001", "TX-0002")
    assert "不合格" in table_lookup(valid, _pack(valid, rows))["paragraphs"][0]["text"]
