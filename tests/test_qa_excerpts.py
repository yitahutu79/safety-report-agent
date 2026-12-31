"""Short values and lists retain the scope of the source heading."""

from safety_report.knowledge_qa import _supported_facts, answer_question
from safety_report.qa_excerpts import excerpts, named_block
from safety_report.qa_packing import compact_evidence, recover_labeled_fields


def lines(*rows):
    return [
        {
            "id": str(i),
            "source": "档案.docx",
            "document_id": "a",
            "document_revision": 1,
            "locator": f"body[{i}]",
            "text": text,
        }
        for i, text in enumerate(rows)
    ]


def test_named_parameters_share_one_contiguous_section_and_revision():
    q = "核对空调机组操作手册，额定功率与设计温度分别是多少？"
    rows = lines(
        "空调机组操作手册",
        "1 技术参数",
        "额定功率：20kW",
        "设计温度：-15℃",
        "供热机组操作手册",
        "额定功率：50kW",
    )
    hits = recover_labeled_fields(q, rows, [rows[0], rows[4], rows[5]], 8)
    assert [h["id"] for h in compact_evidence(q, hits)] == ["0", "2", "3"]
    answer = answer_question(
        q, hits, {"enterprise_fact_qa": True}, complete=lambda *_a, **_kw: None
    )
    assert [p["evidence_ids"] for p in answer["paragraphs"]] == [["0", "2"], ["0", "3"]]
    assert "-15℃" in answer["paragraphs"][1]["text"]
    assert not named_block(q, rows, rows[:1], 2)
    for change in (
        {"document_revision": 2},
        {"document_id": "b"},
        {"locator": "body[30]"},
        {"text": "另一机组操作手册"},
    ):
        modified = [*rows[:2], rows[2] | change, *rows[3:]]
        assert not named_block(q, modified, rows[:1], 8)


def test_no_partial_lookup_or_prefix_substitution():
    q = "按A3风机操作手册，额定功率和工作电流分别为多少？"
    rows = lines("A3风机操作手册", "额定功率：30kW", "工作电流：10A")
    assert named_block(q, rows, rows[:1], 8)
    assert not named_block(q.replace("A3", "B3"), rows, rows[:1], 8)
    assert not named_block(
        q.replace("额定功率", "额定风量、额定功率"), rows, rows[:1], 8
    )
    conflict = lines(
        "A3风机操作手册", "额定功率：30kW", "工作电流：10A", "工作电流：40A"
    )
    assert not named_block(q, conflict, conflict[:1], 8)


def test_states_are_not_inferred_from_a_different_stage():
    q = "按显示器启动前清单，主开关、状态灯各应处于什么状态？"
    rows = lines(
        "显示器启动前检查以下状态：", "主开关关闭", "辅助灯（备用）关闭", "状态灯开启"
    )
    assert named_block(q, rows, rows[:1], 8)
    assert not named_block(q.replace("启动前", "启动后"), rows, rows[:1], 8)
    assert not named_block(q.replace("显示器", "控制器"), rows, rows[:1], 8)
    assert not named_block(q.replace("状态灯", "报警器和状态灯"), rows, rows[:1], 8)


def test_exclusion_from_an_assessment_is_not_a_zero_measurement():
    q = "方案中为什么没有考虑运输噪声？"
    text = "运输作业由外单位承担，因此本次评价不考虑运输噪声。"
    source = {"a": {"text": text}}
    assert excerpts(q, source)["paragraphs"][0]["text"] == text
    assert not excerpts(q, source | {"b": {"text": text}})
    assert not excerpts("现场能否认为没有运输噪声？", source)
    assert not _supported_facts("运输作业不产生噪声。", list(source.values()))
    assert _supported_facts(text, list(source.values()))


def test_position_of_submission_note_does_not_scope_the_requirement():
    q = "表尾对纸质版和电子版有什么要求？"
    item = {"text": "纸质版加盖印章，电子版同时提交。"}
    assert excerpts(q, {"e": item})["paragraphs"] == [
        {"text": item["text"], "evidence_ids": ["e"]}
    ]
    assert not excerpts(q, {"e": item, "other": item})
    assert not excerpts(q, {"e": {"text": "纸质版加盖印章。"}})


def test_load_classification_requires_same_subject_and_keeps_critical_subclass():
    q = "机房电源与监控照明各属于哪一级负荷？"
    row = {"text": "机房电源为一级负荷中特别重要负荷，监控照明为二级负荷。"}
    result = excerpts(q, {"one": row})
    assert [p["text"] for p in result["paragraphs"]] == [
        "机房电源为一级负荷中特别重要负荷。",
        "监控照明为二级负荷。",
    ]
    assert not excerpts(q, {"one": row, "other": {"text": "监控照明为三级负荷。"}})
    assert not excerpts(q.replace("监控照明", "普通照明"), {"one": row})


def test_temperature_cell_carries_own_unit_and_sign():
    source = [{"text": "物料=样品 | 熔点℃=-28.6 | 沸点℃=76.1 | 序号=82"}]
    assert _supported_facts("熔点为-28.6℃，沸点为76.1℃。", source)
    assert not _supported_facts("熔点为28.6℃。", source)
    assert not _supported_facts("沸点为82℃。", source)
    assert not _supported_facts("沸点为76.1℃。", [{"text": "沸点℉=76.1"}])


def test_joint_reasons_require_both_names_and_original_row_text():
    q = "为什么运输设备和储存设备都不计？请分别说明原因。"
    pair = "运输设备、储存设备"
    reasons = "运输设备由外部承担，可不计。储存设备已经移交，可不计。"
    row = {
        "text": f"对象={pair} | 说明={reasons}",
        "table_rows": [["对象", "说明"], [pair, reasons]],
    }
    assert excerpts(q, {"one": row})["paragraphs"][0]["text"] == reasons
    assert not excerpts(q + "列明标准编号。", {"one": row})
    assert not excerpts(
        q, {"one": {**row, "table_rows": [["对象", "说明"], [pair, "其他"]]}}
    )
    assert not excerpts(q.replace("运输设备", "印刷设备"), {"one": row})
