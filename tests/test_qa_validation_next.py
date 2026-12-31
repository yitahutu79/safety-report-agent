"""General evidence checks, using synthetic passages and no model."""

from safety_report.knowledge_qa import (
    _supported_facts,
    _threshold_reply,
    _unrequested_followup,
    answer_question,
)


def test_distance_header_uses_only_an_explicit_metre_column():
    fact = "楼间距离为23.5米。"
    assert _supported_facts(fact, [{"text": "楼间距离（m）=23.5 | 方位=南"}])
    assert _supported_facts(fact, [{"text": "楼间距离为23.5m"}])
    for sample in ("楼间距离（mm）=23.5", "楼间距离（m）= | 列号=23.5",
                   "楼间距离=23.5m²", "楼间距离=23.5m/s", "楼间距离=23.5min"):
        assert not _supported_facts(fact, [{"text": sample}])


def test_annual_amounts_do_not_prove_daily_or_storage_quantities():
    sources = [{"text": "类别=废油 | 产生量(t/a)=2.3 | 贮存能力(t)=0.7"}]
    assert _supported_facts("年产生量为2.3吨。", sources)
    for claim in ("日产量为2.3吨。", "贮存能力为2.3吨。", "年排放量为2.3吨。"):
        assert not _supported_facts(claim, sources)


def test_partial_inventory_does_not_prove_a_site_wide_negative():
    sources = [{"text": "本项目包装环节不使用易燃材料。"},
               {"text": "本公司在维护时使用易燃材料。"}]
    assert _supported_facts("包装环节不使用易燃材料。", sources)
    for claim in ("项目不使用易燃材料。", "公司未使用易燃材料。", "全厂均不使用易燃材料。"):
        assert not _supported_facts(claim, sources)
    assert _supported_facts("公司不使用易燃材料。", [{"text": "本公司不使用易燃材料。"}])


def test_inclusive_or_correction_needs_verbatim_dual_thresholds():
    q = "两个条件需要同时满足吗？"
    clause = "当温度高于30℃或压力低于5MPa时检查设备。"
    text = clause + "两项必须同时满足。"
    source = [{"text": clause}]
    # A different unit, connective, citation or unasked interpretation is not repaired.
    assert _threshold_reply(q, text, [{"text": clause.replace("或", "且")}]) == text
    assert _threshold_reply(q, text, [{"text": clause.replace("5MPa", "5kPa")}]) == text
    assert _threshold_reply("检查要求有哪些？", text, source) == text
    clause = "当液位高于30米或压力低于5MPa时检查设备。"
    text = clause + "两个条件要同时满足。"
    assert "不要求同时满足" in _threshold_reply(q, text, [{"text": clause}])


def test_unasked_compliance_followup_is_distinct_from_an_actual_gap():
    reply = [{"text": "通道宽度为4米。", "evidence_ids": ["a"]}]
    request = "需要提供详细设计规范，以确认其是否符合相关法规。"
    question = "通道宽度是多少米？"
    assert _unrequested_followup(request, question, reply, {})
    assert not _unrequested_followup(request, question + "是否合规？", reply, {})
    assert not _unrequested_followup("需要补充另一处通道的宽度。", question, reply, {})


def test_hypothetical_equipment_condition_is_not_an_inventory_count():
    evidence = [{"id": "a", "source": "设计说明", "text": "功率超过60kW的主机应采用方案乙。"}]
    reply = {"paragraphs": [{"text": "一台额定功率为65kW的主机应采用方案乙。",
                             "evidence_ids": ["a"]}], "missing": []}
    def run():
        return answer_question("一台额定功率为65kW的主机应采用哪种方案？", evidence,
                               {"enterprise_fact_qa": True}, complete=lambda *a, **kw: reply)
    # Removing the classifier cannot bypass validation of an unseen power rating.
    assert not run()["paragraphs"]
    evidence[0]["text"] = "额定功率为65kW的主机应采用方案乙。"
    assert run()["paragraphs"][0]["text"] == "额定功率为65kW的主机应采用方案乙。"


def test_absence_notice_keeps_missing_field_without_spurious_citation():
    evidence = [{"id": "a", "source": "设备表", "text": "衬套规格为A型。"}]
    reply = {"paragraphs": [{"text": "不能确认实际承运单位。", "evidence_ids": ["a"]}],
             "missing": ["实际承运单位的名称"]}
    result = answer_question("哪家单位负责运输衬套？", evidence, {"enterprise_fact_qa": True},
                             complete=lambda *a, **kw: reply)
    assert result["missing"] == reply["missing"]
    assert not result["sources"] and not result["paragraphs"]


def test_condition_echo_does_not_override_evidence():
    clause = "当液位高于30米或压力低于5MPa时检查设备。"
    q = "什么时候要检查？两个条件需同时满足吗？"
    reply = clause + "两个条件需同时满足吗？答案是：是的，两者需要同时满足。"
    assert "不要求同时满足" in _threshold_reply(q, reply, [{"text": clause}])
    changed = clause + "液位高于50米时要同时满足。"
    assert _threshold_reply(q, changed, [{"text": clause}]) == changed
