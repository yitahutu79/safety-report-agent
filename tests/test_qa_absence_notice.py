import pytest

from safety_report.enterprise_qa import _absence_notice


def sample(*texts, gaps=()):
    return dict(paragraphs=[dict(text=x, evidence_ids=["1"]) for x in texts],
                missing=list(gaps), sources=[{"id": "1"}])


@pytest.mark.parametrize("topic,question,text", [
    ("东库工具的采购日期", "东库工具的采购日期是哪天？", "东库工具的采购日期未在提供的证据中出现。"),
    ("交接人姓名", "谁知道交接人姓名？", "所给资料中没有提及交接人姓名"),
    ("计划工期", "项目的计划工期是多长？", "计划工期尚未在检索到的材料中体现。"),
    ("额定功率", "额定功率为多少？", "当前片段未明确提供额定功率"),
])
def test_abstention_is_not_a_fact(topic, question, text):
    raw = sample(text, gaps=[topic.replace("的", "") + "的记录", "还需复核附件版本"])
    result = _absence_notice(question, raw)
    assert not result["paragraphs"] and not result["sources"]
    assert len(result["missing"]) == 2 and topic in result["missing"][0]
    assert result["missing"][1] == "还需复核附件版本"
    assert raw["sources"] and raw["paragraphs"]


@pytest.mark.parametrize("question,parts", [
    ("谁签收的？", ["签收人员未在事故现场出现。"]),
    ("设备名称是什么？", ["设备名称未在提供的证据中出现，另有其他型号。"]),
    ("设备名称是什么？", ["相关日期未在提供的证据中出现。"]),
    ("是否提及签收人？", ["所提供的证据中没有提及签收人。"]),
    ("签收人是谁？", ["未找到签收人。"]),
    ("检查日期和金额？", ["检查日期未在当前资料中出现。", "金额为八元。"]),
    ("采购日期是哪天？", ["采购日期是去年三月。"]),
    ("采购日期是哪天？", []),
])
def test_do_not_hide_negative_facts_or_partial_results(question, parts):
    assert _absence_notice(question, sample(*parts)) is None
