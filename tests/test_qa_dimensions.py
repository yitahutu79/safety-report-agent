"""Invented input examples for checks after normal evidence validation."""

import pytest

from safety_report.qa_dimensions import review_dimensions


def review(question, answer="", *, source=None, missing=(), **metadata):
    known = {"S": {"text": source or answer, "library": "internal", **metadata}}
    paragraphs = [{"text": answer, "evidence_ids": ["S"]}] if answer else []
    checked, gaps = review_dimensions(question, paragraphs, list(missing), known)
    return [p["text"] for p in checked], gaps


def test_rating_is_not_a_capacity_but_remains_citable():
    answer = "移动泵组额定功率为18.5千瓦。"
    replies, gaps = review("移动泵组的油箱能装多少升？", answer)
    assert replies == [answer]
    assert len(gaps) == 1 and "油箱" in gaps[0] and "容积" in gaps[0]
    assert review("移动泵组的油箱容积是多少？", answer, missing=["缺油箱容量"])[1] == ["缺油箱容量"]


def test_do_not_present_an_electrical_rating_as_volume():
    replies, gaps = review("附属水箱的容量多大？", "水箱容量为38 KW。", source="电机额定功率38KW。")
    assert not replies and "水箱" in gaps[0]


@pytest.mark.parametrize("value", ["1.6 m³", "一千升", "5立方米", "１６０Ｌ", "99 ml"])
def test_volume_and_rating_can_coexist(value):
    answer = f"水箱容积为{value}，电机功率7kW。"
    assert review("水箱容积和电机功率分别是多少？", answer) == ([answer], [])


@pytest.mark.parametrize(
    "question",
    [
        "储罐循环泵的功率有多少？",
        "水池补水流量每秒多少升？",
        "油箱每小时耗油多少升？",
        "这台泵的电池容量多大？",
        "第三十八条要求的水箱容积多大？",
        "水箱的每升水成本是多少？",
    ],
)
def test_non_volume_queries_do_not_change(question):
    assert review(question, "电机为8kW。") == (["电机为8kW。"], [])


@pytest.mark.parametrize(
    "metadata",
    [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"article_label": "第十五条"},
        {"article_item": "第三项"},
        {"library": None},
    ],
)
def test_non_enterprise_or_legal_material_is_untouched(metadata):
    assert review("水池容量多大？", "泵为3kW。", **metadata) == (["泵为3kW。"], [])


def test_missing_period_specific_actual_after_generic_validation_failure():
    generic = "部分内容未通过核对。"
    replies, gaps = review("2023年8月累计发货多少台？", missing=[generic])
    assert not replies
    assert gaps[0] == generic and "2023年8月" in gaps[1] and "实际出货数量" in gaps[1]


def test_annual_output_does_not_establish_sales_or_dispatch():
    answer = "全年产量为42万套。"
    q = "本月实际出库数量是多少？"
    replies, gaps = review(q, answer)
    assert replies == [answer] and "实际出库数量" in gaps[0]
    assert review(q, answer, missing=["本月实际出库明细"])[1] == ["本月实际出库明细"]
    assert not review(q, "实际出库数量为42万套。", source=answer)[0]


def test_check_the_claim_against_its_own_sources():
    known = {
        "A": {"library": "internal", "text": "年产量为35万台。"},
        "B": {"library": "internal", "text": "本月交付100台。"},
    }
    output = {"text": "年产量为35万台。", "evidence_ids": ["A"]}
    wrong = {"text": "本月交付35万台。", "evidence_ids": ["A"]}
    right = {"text": "本月交付100台。", "evidence_ids": ["B"]}
    q = "本月交付多少台？"
    kept, gaps = review_dimensions(q, [output, wrong], [], known)
    assert kept == [output] and len(gaps) == 1
    assert review_dimensions(q, [output, right], [], known) == ([output, right], [])


@pytest.mark.parametrize(
    "question,answer",
    [
        ("2023年9月预计发货多少台？", "预计发货1万台。"),
        ("本月实际交付了多少件？", "本月交付56件。"),
        ("今年按计划应出库多少件？", "年产量6万件。"),
        ("出库记录要求保留多少年？", "3年。"),
        ("近年年产量是多少件？", "年产量22件。"),
        ("当月出货多少件？", "共26件。"),
        ("现场已发出了多少次警报？", "发出3次警报。"),
    ],
)
def test_other_targets_and_valid_answers_are_kept(question, answer):
    assert review(question, answer) == ([answer], [])


def test_volume_as_background_and_real_power_rating_in_compound_question():
    answer = "电机容量为27kVA。"
    assert review("水箱容积不变，电机额定功率是多少？", answer) == ([answer], [])
    texts, missing = review("水箱容积和电机功率分别为多少？", answer)
    assert texts == [answer] and "水箱" in missing[0]


@pytest.mark.parametrize("claim", ["年产量9万件，本月发货9万件。", "共9万件。"])
def test_output_cannot_be_relabelled_as_dispatch(claim):
    texts, missing = review("本月发货多少件？", claim, source="年产量9万件。")
    assert texts == [] and "实际出货数量" in missing[0]


def test_do_not_infer_sales_from_annual_capacity():
    _, missing = review("去年实际销量是多少？", "年产能为35万件。")
    assert "去年" in missing[0] and "实际销售数量" in missing[0]


@pytest.mark.parametrize(
    "question,source,reply,gap,visible",
    [
        ("移动泵组的油箱能装多少升？", "泵组功率为18kW。", "泵组功率为18kW。", "油箱", True),
        ("上月实际出货量是多少？", "年产能为18万件。", "年产能为18万件。", "上月", True),
        ("上月实际出货量是多少？", "年产能为18万件。", "上月实际出货量为19万件。", "上月", False),
        ("上月实际出货量是多少？", "年产能为18万件。", "上月实际出货量为18万件。", "上月", False),
        ("上月实际出货量是多少？", "上月实际出货量为18万件。", "上月实际出货量为18万件。", "", True),
    ],
)
def test_after_validation(question, source, reply, gap, visible):
    from safety_report.knowledge_qa import answer_question

    def complete(system, payload, config, **kwargs):
        uid = payload["evidence"][0]["id"]
        return {"paragraphs": [{"text": reply, "evidence_ids": [uid]}], "missing": []}

    row = {
        "library": "internal",
        "text": source,
        "source": "样例.docx",
        "locator": "body[3]",
        "id": "test",
        "document_id": "a",
        "document_revision": 1,
    }
    config = {"enterprise_fact_qa": True, "qa_evidence_review": True}
    answer = answer_question(question, [row], config, complete=complete)
    assert bool(answer["sources"]) == bool(answer["paragraphs"]) == visible
    if gap:
        assert any(gap in m for m in answer["missing"])
    else:
        assert not answer["missing"]


@pytest.mark.parametrize("heading", ["材料成本概算一览表", "维修费预算", "设备投资估算"])
def test_expenditure_requires_a_record_of_actual_cost(heading):
    answer = "维修实际支出为12.6万元。"
    p, missing = review("维修实付多少？", answer, source=heading + "\n项目=维修 | 金额=12.6万元")
    assert not p and "实际支出" in missing[-1]
    assert review("维修预算多少？", "维修预算12.6万元。") == (["维修预算12.6万元。"], [])


def test_estimate_and_payment_are_not_interchangeable_on_the_same_row():
    source = "维修预算=12万元 | 实付=8万元"
    assert not review("维修实际花费多少？", "实际支出12万元。", source=source)[0]
    assert review("维修实际花费多少？", "实际支出8万元。", source=source)[0]
    assert review("预算和实付各多少？", "预算12万元。", source=source)[0]
    assert review("预算和实付各多少？", "预算12万元，实付8万元。", source=source)[0]


def test_matching_payment_can_be_the_same_as_the_budget():
    k = {"i": {"text":"预算5万元","library":"internal"},
         "j": {"text":"财务已支付5万元","library":"internal"}}
    p=[{"text":"实付5万元。","evidence_ids":["i","j"]}]
    assert review_dimensions("实际支付多少？",p,[],k)==(p,[])
