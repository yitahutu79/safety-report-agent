"""Guard the connection between a valid expression and its original inputs."""

import pytest

from safety_report.qa_execution import Catalog


def table(*lines):
    return {
        "source": "登记.docx",
        "locator": "body[1]",
        "kind": "table",
        "table_simple": True,
        "table_rows": list(lines),
        "table_start_row": 2,
        "text": "\n".join(" | ".join(line) for line in lines),
    }


def catalog(*bodies):
    rows = {}
    index = Catalog()
    for i, entry in enumerate(bodies):
        uid = str(i)
        if isinstance(entry, str):
            entry = {"kind": "paragraph", "text": entry}
        rows[uid] = {**entry, "id": uid}
        index.annotate(rows[uid])

    def solve(expr):
        return index.compute(expr, rows, list(rows), "用时和计费情况如何？")

    return index, solve


def test_every_clock_operand_is_bound_to_an_ordered_pair_in_one_row():
    _, solve = catalog(
        table(
            ["班组", "工作开始", "工作结束"],
            ["甲组", "09:00", "10:00"],
            ["乙组", "11:00", "11:30"],
            ["丙组", "14:00", "14:30"],
        )
    )
    assert solve("minutes(F1,F2)+minutes((F3), ((F4)))").value == 90
    for expr in (
        "minutes(F1,F2)+minutes((F3),F6)",
        "minutes(F1,F2)+minutes(F3,(F6))",
        "max(minutes(((F3)),(F6)),minutes(F1,F2))",
        "minutes((F1),(F4))",
    ):
        with pytest.raises(ValueError):
            solve(expr)


@pytest.mark.parametrize(
    "text,step",
    [
        ("每20分钟一段，不足一段按一整段收取。", 4),
        ("每15分钟一节计费。尾数不足一节按一节收取。", 5),
        ("每段30分钟。不足一段的尾数按一整段收取机时费。", 3),
        ("每 15 分钟 一节。 不足 1 节 按 1 整节 计费。", 5),
    ],
)
def test_rounding_only_for_matching_step(text, step):
    _, solve = catalog("工作75分钟。", text, "休息5分钟。")
    answer = solve("ceildiv((F1-F3), (F2))")
    assert answer.value == step and not answer.unit
    assert answer.sources == frozenset({"0", "1", "2"})
    with pytest.raises(ValueError):
        solve("ceildiv(F1,F3)")
    with pytest.raises(ValueError):
        solve("ceildiv(F1,F2+F3)")


def test_clock_and_rounding_can_be_nested_with_explicit_step():
    _, solve = catalog(
        table(["签到", "签退"], ["09:31", "10:13"]),
        table(["档位", "每段分钟数"], ["普通", "20"]),
        "不足一段按一整段收取。",
    )
    assert solve("ceildiv(minutes((F1),F2),F3)").value == 3


@pytest.mark.parametrize(
    "rule",
    [
        "不足一段按实际时间计算。",
        "不足一段按实际分钟计费。",
        "禁止向上取整。",
        "本项不得向上进位。",
        "不足一节按一整节计算。",
        "不足一段按两段收取。",
        "不适用不足一段按一整段收取。",
        "不足一段按一整段收取的规则已取消。",
        "如果筹备不足一段按一整段收取。",
    ],
)
def test_non_rounding_or_wrong_group_rule_does_not_authorize_ceildiv(rule):
    _, solve = catalog("工作75分钟，每20分钟一段。", rule)
    with pytest.raises(ValueError):
        solve("ceildiv(F1,F2)")


@pytest.mark.parametrize(
    "conflict",
    [
        "不足一段按实际时间计算。",
        "禁止向上取整。",
        "零头免收。",
        "按实收费。",
        "一律四舍五入。",
    ],
)
def test_conflicting_rule_in_separate_evidence_rejects_rounding(conflict):
    _, solve = catalog("工作75分钟，每20分钟一段，不足一段按一整段收取。", conflict)
    with pytest.raises(ValueError):
        solve("ceildiv(F1,F2)")


@pytest.mark.parametrize(
    "text",
    [
        "15件～20件",
        "15件~20件",
        "15 - 20件",
        "15件 — 20件",
        "15件至20件",
        "15 件 到 20 件",
        "15到20件",
        "15件－20件",
        "15件±2件",
        "15千克–20千克",
        "负 15件",
        "－ 15件",
        "−15件",
        "大约15件",
        "预计为 15件",
        "约合15件",
        "接近 15件",
        "15件左右",
        "15件 以上",
        "15件上下",
        "至少15件",
        "不超过15件",
        "≤ 15 件",
        "小于等于15件",
        "大约在15件",
        "低于 15件",
        "负15件",
        "至多15件",
        "15件以内",
    ],
)
def test_approximate_amounts_and_both_range_endpoints_are_not_fields(text):
    index, _ = catalog(text + "，实收12件。")
    assert [r.value for r in index.fields.values()] == [12]


def test_exact_terms_not_mistaken_for_approximation():
    index, _ = catalog("预约 60 分钟，收到22件。节约15元。")
    assert [r.value for r in index.fields.values()] == [60, 22, 15]


def test_uncertain_column_and_identifier_not_clock():
    index, _ = catalog(
        table(
            ["估计时长（分钟）", "数量上限（件）", "编号", "预约分钟"],
            ["20", "4", "08:00", "30"],
        )
    )
    assert [r.value for r in index.fields.values()] == [30]
