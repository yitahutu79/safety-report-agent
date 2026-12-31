"""Synthetic tests for question-conditioned ranking and table packing."""

import pytest

from safety_report.qa_packing import _table
from safety_report.qa_ranking import _normalize
from safety_report.qa_signals import bonus, focus_values, prioritize, requested_signals


def row(index, text, **kwargs):
    return {
        "id": str(index),
        "document_id": "a",
        "document_revision": 1,
        "source": "说明.docx",
        "source_heading": "工艺管理",
        "text": text,
        **kwargs,
    }


def test_footnote_is_not_an_identifier_suffix():
    rows = [
        ["名称", "台数"],
        ["风机区②", "7"],
        ["冷水区", "1"],
        ["风机区2", "8"],
        ["B9①", "6"],
    ]
    result = _table("风机区和冷水区各有几台，B9呢？", {"table_rows": rows, "text": ""})
    assert "风机区② | 台数=7" in result
    assert "冷水区 | 台数=1" in result
    assert "风机区2" not in result and "B9" not in result


def test_pressure_temperature_ranking_reward_requires_both():
    q = _normalize("挤出设备工作压力和温度范围是多少？")
    good = row(3, "挤出设备工作参数为3-6MPa，105℃。")
    near = row(1, "挤出设备工作温度不得低于40℃。")
    inputs = [near, row(2, "工作压力见图"), good]
    assert prioritize(q, inputs, 3)[0] == good
    assert (
        bonus(requested_signals(q), _normalize(near["text"]), {"挤出", "设备"}, near)
        == 0
    )
    assert not bonus(requested_signals(q), _normalize(good["text"]), set(), good)


def test_explicit_findings_before_glossary_in_comparison():
    q = "两份资料关于是否达到排放要求的结论一致吗？"
    a = row(1, "术语表解释排放要求。")
    b = row(2, "该工程未达到排放要求。")
    c = row(3, "本工程达到排放要求。", source="b.docx", document_id="b")
    assert prioritize(q, [a, b, c], 3) == [b, c, a]
    c["text"] = "如果该工程达到排放要求。"
    assert prioritize(q, [a, b, c], 3) == [a, b, c]


TIMES = "监控员多久内告知负责人？负责人对外报送时限是多少？"
PAIR = [
    row(1, "监控员发现后5分钟内告知负责人。"),
    row(2, "负责人在半小时内报送。"),
    row(3, "另有报送方式要求。"),
]


def test_keep_both_deadlines_together():
    assert focus_values(TIMES, PAIR) == PAIR[:2]
    more = [*PAIR, row(4, "也应在1小时内报送其他部门。")]
    assert focus_values(TIMES, more) == more
    extra = TIMES + "具体报送方式有哪些？"
    assert focus_values(extra, PAIR) == PAIR


@pytest.mark.parametrize(
    "change",
    [
        {"source": "另一个文件"},
        {"document_revision": 2},
        {"source_heading": "管理办法"},
        {"article_label": "第七条"},
        {"library": "public"},
        {"qa_block_ids": ["1", "2"]},
    ],
)
def test_do_not_collapse_another_scope(change):
    altered = [PAIR[0], {**PAIR[1], **change}, PAIR[2]]
    assert focus_values(TIMES, altered) == altered


def test_keep_paired_supply_parameters_separate_from_property_sheet():
    q = "热水和空气分别由哪里供应？前者压力和后者流量各为多少？"
    items = [
        row(1, "热水由锅炉提供，压力0.2MPa。"),
        row(2, "空气由风机提供，额定流量600m³/h。"),
        row(3, "设备额定电压220V。"),
    ]
    assert focus_values(q, items) == items[:2]
    assert focus_values(q + "设备型号呢？", items) == items


def test_project_report_and_policy_never_drop_one_side():
    from safety_report.qa_packing import compact_evidence
    from safety_report.qa_ranking import rerank

    report = row(
        1,
        "停产6个月以上重新启动前应履行审批。",
        source="分析报告.pdf",
        locator="page[8]",
    )
    rule = row(2, "开机审批由负责人签字。", document_id="b", source="操作制度汇编.docx")
    extra = row(
        3, "开机审批条件请按一般制度执行。", source="分析报告.pdf", locator="page[10]"
    )
    q = "机器停产七个月。按项目报告开机审批何时做？制度汇编要求由谁签字？"
    hits = rerank(q, [report, rule, extra], [])
    assert {r["id"] for r in compact_evidence(q, hits)} == {"1", "2"}


def test_full_grade_match_prevents_borrowing_related_data_sheet():
    from safety_report.qa_ranking import rerank

    first = row(
        1, "产品型号和物性资料。", source="SDS Alpha 105.pdf", locator="page[1]"
    )
    near = row(
        2,
        "颜色为黑色。",
        source="SDS Alpha 105A.pdf",
        locator="page[1]",
        document_id="b",
    )
    q = "Alpha 105 的颜色是什么？"
    assert rerank(q, [first, near], [near, first]) == [first]


def test_mass_scale_and_frequency_are_preserved():
    from safety_report.knowledge_qa import _supported_facts

    item = row(1, "名称=基料 | 年用量（万t）=12.34万吨", locator="page[2]")
    assert _supported_facts("预计一年使用基料12.34万吨。", [item])
    assert not _supported_facts("预计一年使用基料12.34吨。", [item])
    assert not _supported_facts("预计十年使用基料12.34万吨。", [item])


def test_prefer_body_over_contents_page():
    from safety_report.qa_ranking import rerank

    contents = row(
        1,
        "1.1 生产计划及调整........10\n1.2 生产计划的审批条件........15",
        source="计划.pdf",
        locator="page[2]",
    )
    body = row(2, "生产计划须由公司批准。", source="计划.pdf", locator="page[15]")
    assert rerank("生产计划的审批条件是什么？", [contents, body], [contents])[0] == body
