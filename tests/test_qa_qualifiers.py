"""Verify qualifier restoration only on the original, unambiguous pair."""

import pytest

from safety_report.qa_qualifiers import (
    redundant_marking_request,
    redundant_order_request,
    restore,
)

Q = "海港中转站到仓库的距离和预计到场时间分别是多少？"
ANSWER = "计划资料中，海港中转站到仓库的距离为4.6km，预计到场时间为12min。"
PASSAGE = "海港中转站距离仓库约 4.6 公里，可在12 分钟内到达。"


def row(text, **kw):
    return {
        "source": "仓储方案.docx",
        "document_id": "d",
        "document_revision": 2,
        "text": text,
    } | kw


def test_restore_both_modifiers_on_a_match_and_preserve_spelling():
    result = restore(Q, ANSWER, [row(PASSAGE)])
    assert (
        result == "计划资料中，海港中转站到仓库的距离约为4.6km，预计到场时间为12min内。"
    )
    assert restore(Q, result, [row(PASSAGE)]) == result
    assert restore(Q, ANSWER.replace("12min", "12min内"), [row(PASSAGE)]) == result
    assert restore(Q, ANSWER.replace("为4.6", "约为4.6"), [row(PASSAGE)]) == result


def test_restore_only_the_qualifier_in_the_unique_matching_sentence():
    cited = [
        row("海港中转站距离仓库4.6km，交通便利；南城站距离仓库8km。"),
        row("海港中转站至仓库 4.6km，12分钟以内可以到场。"),
    ]
    assert restore(Q, ANSWER, cited) == ANSWER.replace("12min", "12min以内")


@pytest.mark.parametrize(
    "other",
    [
        row("海港中转站距离仓库4.6公里，12分钟到达。"),
        row(PASSAGE),
        row("辅助描述", document_id="other"),
        row("辅助描述", document_revision=3),
    ],
)
def test_conflict_or_ambiguous_origin_is_left_unmodified(other):
    assert restore(Q, ANSWER, [row(PASSAGE), other]) == ANSWER


@pytest.mark.parametrize(
    "source",
    [
        "海港中转站至仓库约4.6km。该站12分钟内到达。",
        "海港中转站至仓库约4.6km，途中另行交接3次，在12分钟内到达。",
        "海港中转站至仓库约4.6km，近站1km，12分钟内到达。",
        "海港中转站至仓库约4.6km，需超过12分钟到达。",
        "新港中转站至仓库约4.6km，12分钟内可到达。",
        PASSAGE.replace("4.6", "14.6"),
        PASSAGE.replace("公里", "米"),
        PASSAGE.replace("分钟", "小时"),
        PASSAGE.replace("公里", "km/h"),
    ],
)
def test_requires_same_adjacent_pair_subject_values_and_units(source):
    assert restore(Q, ANSWER, [row(source)]) == ANSWER


def test_preserve_non_comparable_and_existing_bounds():
    assert restore("海港中转站有多远？", ANSWER, [row(PASSAGE)]) == ANSWER
    for value in ["不少于12min", "超过12min", "12min后", "12min左右"]:
        actual = ANSWER.replace("12min", value)
        assert restore(Q, actual, [row(PASSAGE)]) == actual


ORDER_Q = "核对试车说明中的启动顺序，主循环泵和备用泵先开哪一个？"
ORDER_MSG = "需要确认主循环泵和备用泵的具体启动顺序是否一致"
ORDER_SRC = "3.2 首先将系统中的主循环泵打开，然后缓慢打开备用泵，观察试车指示。"
ORDER_ANSWER = "试车说明中，首先打开主循环泵，然后缓慢打开备用泵。"


def redundant(msg=ORDER_MSG, q=ORDER_Q, reply=ORDER_ANSWER, source=ORDER_SRC, **extra):
    verified = [{"text": reply, "evidence_ids": ["s"]}]
    return redundant_order_request(msg, q, verified, {"s": row(source), **extra})


def test_order_check_matches_the_actions_as_well_as_the_objects():
    assert redundant()
    assert redundant(other=row("停机时，先关闭备用泵，再关闭主循环泵。"))
    assert redundant(
        "请核对冷却系统与控制系统的关闭顺序。",
        "控制系统与冷却系统哪个先关闭？",
        "先关闭控制系统，再关闭冷却系统。",
        "应先关闭控制系统，再关闭冷却系统。",
    )


@pytest.mark.parametrize(
    "source",
    [
        "先打开备用泵，再缓慢打开主循环泵。",
        "先打开主循环泵。然后缓慢打开备用泵。",
        "先打开主循环泵，再缓慢关闭备用泵。",
        "先打开主循环泵，再缓慢打开备用泵控制器。",
        "先打开主循环泵，再缓慢打开备用泵和辅助泵。",
        "先打开主循环泵，再打开备用泵。",
        "主循环泵和备用泵按照规定启动。",
        "不允许先打开主循环泵，再缓慢打开备用泵。",
        "错误示例：先打开主循环泵，再缓慢打开备用泵。",
        ORDER_SRC + "此顺序仅供参考。",
        ORDER_SRC + "还需进一步确认。",
        ORDER_SRC + "该次序还需要核实。",
        "若灯亮，先打开主循环泵，再缓慢打开备用泵。",
        ORDER_SRC + "另一段说明要求先打开备用泵，再打开主循环泵。",
    ],
)
def test_invalid_order_or_incomplete_binding_keeps_request(source):
    assert not redundant(source=source)


def test_order_check_needs_an_unambiguous_citation_and_question():
    assert not redundant(reply="先打开备用泵，然后缓慢打开主循环泵。")
    assert not redundant(reply="主循环泵和备用泵都要打开。")
    assert not redundant(other=row("先打开备用泵，然后打开主循环泵。"))
    assert not redundant(other=row("先打开备用泵，之后按规定操作。"))
    assert not redundant(reply=ORDER_ANSWER + "该顺序待现场确认。")
    assert not redundant(q=ORDER_Q + "与现场操作是否一致？")
    assert not redundant(q="主循环泵和备用泵哪个先关闭？")
    assert not redundant(q="主循环泵和备用泵控制器要先开哪一个？")
    assert not redundant(q="车间主循环泵和备用泵要先开哪一个？")
    assert not redundant(q="主循环泵和主循环泵控制器要先开哪一个？")
    assert not redundant(msg=ORDER_MSG + "，还需核对温度。")
    assert not redundant(msg="需要确认主循环泵和备用泵的实际启动顺序是否一致")
    assert not redundant(msg="需要确认主循环泵和备用泵的关闭顺序是否一致")
    assert not redundant_order_request(
        ORDER_MSG,
        ORDER_Q,
        [{"text": ORDER_ANSWER, "evidence_ids": ["invalid"]}],
        {"s": row(ORDER_SRC)},
    )


MARK_Q = "仓库内检修通道的宽度是多少？两侧标线的颜色和宽度如何规定？"
MARK_MSG = "仓库内检修通道两侧标线的具体颜色和宽度要求"
MARK_SOURCE = "（2）仓库内设检修通道，宽度大于2m，两侧用为0.1m白色铅油线标明。"
MARK_REPLY = "仓库内检修通道的宽度要大于2m。两侧用0.1m白色铅油线标明。"


def marking(source=MARK_SOURCE, reply=MARK_REPLY, msg=MARK_MSG, q=MARK_Q, **extra):
    return redundant_marking_request(
        msg, q, [{"text": reply, "evidence_ids": ["s"]}], {"s": row(source), **extra}
    )


def test_marking_requires_matching_object_side_dimension_and_color():
    assert marking()
    assert marking(reply=MARK_REPLY.replace("。两侧", "，两侧"))
    assert not marking(msg=MARK_MSG + "及材质")
    assert not marking(q=MARK_Q + "现场是否合格？")
    assert not marking(q=MARK_Q.replace("两侧", "消防通道两侧"))
    assert not marking(source=MARK_SOURCE + "具体要求尚未确定。")
    assert not marking(other=row("检修通道两侧用红色标线。"))
    assert not marking(source=MARK_SOURCE + "仅供参考。")
    assert not marking(source=MARK_SOURCE.replace("，两侧", "。两侧"))
    assert not marking(source=MARK_SOURCE.replace("大于2m", "大于2m，旁侧出口"))


@pytest.mark.parametrize(
    "old,new",
    [
        ("检修通道", "作业通道"),
        ("仓库内", "仓库外"),
        ("白色", "黄色"),
        ("白色", ""),
        ("0.1m", "0.1mm"),
        ("0.1m", "0.2m"),
        ("0.1m", "约0.1m"),
        ("两侧", "右侧"),
        ("大于", "不小于"),
        ("大于", ""),
        ("铅油线", "实线"),
    ],
)
def test_incomplete_or_inconsistent_marking_is_left_for_review(old, new):
    assert not marking(source=MARK_SOURCE.replace(old, new))
    assert not marking(reply=MARK_REPLY.replace(old, new))
