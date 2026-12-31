"""Round and label counts using the cited group size and rule."""

import pytest
from test_qa_execution import Q, block, expand, table
from test_qa_execution import rows as rows  # noqa: PLC0414 -- re-export the pytest fixture

from safety_report.qa_execution import Catalog, restore


def test_whole_segment_billing_is_not_a_floor_rule(rows):
    text = (
        "甲组实际工作{{F1-F2}}分钟，按{{ceildiv(F1-F2,F5)}}段计费，"
        "共{{ceildiv(F1-F2,F5)*F6}}元。"
    )
    assert "按整段收费" in Q
    assert expand(rows, text)[0] == "甲组实际工作53分钟，按3段计费，共39元。"
    with pytest.raises(ValueError):
        expand(rows, text.replace("ceildiv", "floordiv"))
    with pytest.raises(ValueError):
        expand(rows, text.replace("ceildiv(F1-F2,F5)*", "floordiv(F1-F2,F5)*"))


@pytest.mark.parametrize(
    "rule",
    [
        "按整段收费。",
        "调整班次。",
        "满勤有奖。",
        "最多可用三段。",
        "余量登记完整。",
        "禁止向下取整。",
        "不足一节不计。",
        "每段不足不得舍去尾数。",
        "每项向下取整。不足一段按一整段收取。",
        "向下取整。结算按实际时间计算。",
    ],
)
def test_noise_conflicts_and_wrong_group_are_not_floor_authority(rows, rule):
    rows[1]["text"] = "每20分钟一段。" + rule
    with pytest.raises(ValueError):
        expand(rows, "计费{{floordiv(F1-F2,F5)}}段。")


@pytest.mark.parametrize(
    "rule", ["不足一段不计。", "向下取整。", "舍去尾数。", "只计整段。"]
)
def test_floor_rules_and_direct_step(rows, rule):
    rows[1]["text"] = "每20分钟一段。" + rule
    assert expand(rows, "计费{{floordiv((F1-F2), ((F5)))}}段。")[0] == "计费2段。"
    assert expand(rows, "费用{{floordiv(F1-F2,F5)*F6}}元。")[0] == "费用26元。"
    for function in ("floordiv", "mod"):
        for step in ("F2", "F2+F5", "abs(F5)"):
            with pytest.raises(ValueError):
                expand(rows, "结果{{" + function + "(F1," + step + ")}}。")


def test_count_unit_cannot_be_borrowed_from_shift_number_or_team(rows):
    assert "班次编号" in rows[0]["text"]
    for unit in ("次", "组", "个", "小时"):
        with pytest.raises(ValueError):
            expand(rows, "计费{{ceildiv(F1-F2,F5)}}" + unit + "。")
    assert expand(rows, "计费{{max(ceildiv(F1-F2,F5),0)}}段。")[0] == "计费3段。"


def test_exact_ratio_and_composite_result_must_establish_their_own_group(rows):
    rows[0]["table_rows"][1][2] = "78"
    rows[0]["text"] = rows[0]["text"].replace("71", "78")
    assert expand(rows, "共{{(F1-F2)/((F5))}}段。")[0] == "共3段。"
    assert expand(rows, "比值为{{F2/F4}}。")[0] == "比值为6。"
    for result in (
        "{{(F1-F2)/F5}}次",
        "{{F2/F4}}次",
        "{{F2/F4}}段",
        "{{ceildiv(F1,F5)+F2/F4}}段",
        "{{ceildiv(F1,F5)/(F2/F4)}}段",
    ):
        with pytest.raises(ValueError):
            expand(rows, "共" + result + "。")


def grouped(question, template, *documents):
    known = {r["id"]: r for r in documents}
    index = Catalog()
    for row in documents:
        index.annotate(row)
    checked, numbers = index.expand(
        {"text": template, "evidence_ids": list(known)}, known, question
    )
    return restore(checked["text"], numbers)


@pytest.mark.parametrize(
    "label", ["每箱件数", "每箱数量（件）", "每箱（件）", "每箱数量/件"]
)
def test_explicit_packing_column_supports_whole_groups_and_remainder(label):
    source = table(0, ["总件数", label, "班次编号"], ["37", "8", "1001"])
    q = "能装满几箱？剩余多少件？"
    text = "能装{{floordiv(F1,F2)}}箱，剩{{mod(F1,F2)}}件。"
    assert grouped(q, text, source) == "能装4箱，剩5件。"
    with pytest.raises(ValueError):
        grouped(q, text.replace("箱", "次"), source)
    with pytest.raises(ValueError):
        grouped("能装满几盒？", text, source)
    with pytest.raises(ValueError):
        grouped(q, text.replace("件", "箱"), source)


def test_prose_size_and_remainder_only_request():
    source = block(0, "共37件，每8件一份。")
    text = "余下{{mod(F1,F2)}}件。"
    assert grouped("剩余多少件？", text, source) == "余下5件。"
    assert grouped("能分成多少份？", "共{{floordiv(F1,F2)}}份。", source) == "共4份。"
    with pytest.raises(ValueError):
        grouped("剩余多少件？", "共{{floordiv(F1,F2)}}份。", source)
