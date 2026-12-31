"""Only final shares of cited quantities can receive question-defined rounding."""

from decimal import Decimal, Inexact, localcontext

import pytest

from safety_report.qa_formula import Operand, evaluate
from safety_report.qa_percent import percentage


def quantities(part, whole, unit="件"):
    return {
        "F1": Operand(Decimal(part), unit, frozenset({"detail"})),
        "F2": Operand(Decimal(whole), unit, frozenset({"total"})),
    }


def test_additive_arguments_allow_shared_fields_and_keep_all_sources():
    fields = {
        **quantities(2, 4, "台"),
        "F3": Operand(Decimal(1), "台", frozenset({"adjustment"})),
    }
    value = percentage(
        " percent( (F1 + F2) - F3,\tF2 + (F1 + F3) ) ", fields, "合格率保留两位小数"
    )
    assert value == Operand(
        Decimal("71.43"), "%", frozenset({"detail", "total", "adjustment"})
    )
    # The general expression grammar cannot consume a rounded result.
    with pytest.raises(ValueError):
        evaluate("percent(F1,F2)", fields)


@pytest.mark.parametrize(
    "question, part, whole, display",
    [
        ("报到人数占申请人数的比例？", 1, 8, "12.5"),
        ("3位员工中参会人员的占比？", 0, 3, "0"),
        ("通过率？", 8, 8, "100"),
        ("计算成功率。", 2, 5, "40"),
        ("人数占百分之几？", 1, 32, "3.125"),
        ("求所占比重，保留两位小数", 1, 8, "12.50"),
        ("百分数留一位小数", 1, 2, "50.0"),
        ("不合格率保留二位小数", 1, 32, "3.13"),
        ("履约率，四舍五入，保留零位小数", 1, 8, "13"),
        ("求百分比，保留 ２ 位小数", 0, 3, "0.00"),
        ("占比精确到小数点后六位", 2, 3, "66.666667"),
        ("占比，四舍五入到1位小数", "0.05", "0.15", "33.3"),
        ("通过率（小数点后保留两位）", 3, 3, "100.00"),
        ("用％表示，保留到小数点后两位", 1, 3, "33.33"),
        ("出勤率保留两位小数，百分数留2位小数。", 2, 3, "66.67"),
    ],
)
def test_explicit_precision_is_for_the_final_percentage(question, part, whole, display):
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = False
        result = percentage("percent(F1,F2)", quantities(part, whole), question)
    assert format(result.value, "f") == display
    assert result.unit == "%"
    assert result.sources == {"detail", "total"}


def test_exact_only_without_an_explicit_precision_and_no_double_rounding():
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = False
        with pytest.raises(ValueError):
            percentage("percent(F1,F2)", quantities(1, 3), "合格率？")
        # Rounding a 38-digit decimal approximation would incorrectly yield 100.00.
        whole = 10**37 - 1
        part = whole * 19999 // 20000
        result = percentage(
            "percent(F1,F2)", quantities(part, whole), "占比保留两位小数"
        )
    assert result.value == Decimal("99.99")


@pytest.mark.parametrize(
    "expr",
    [
        None,
        "F1/F2",
        "percent(F1,F2)+F1",
        "abs(percent(F1,F2))",
        "percent(percent(F1,F2),F2)",
        "percent(F1, F2, 2)",
        "percent(F1, F2, F2)",
        "percent(F1*F1,F2)",
        "percent(F1,F2/F1)",
        "percent(abs(F1),F2)",
        "percent(F1,max(F2,0))",
        "percent(F1,F2+0)",
        "percent(F1,3)",
        "percent(F1+F1,F2)",
        "percent(F1,F2+(F1-F1))",
        "percent(F1, F3)",
        "percent(F01,F2)",
        "percent((F1,F2))",
        "percent(F1,\nF2)",
        "percent(F1,F2)" + " " * 250,
    ],
)
def test_standalone_additive_grammar_only(expr):
    with pytest.raises(ValueError):
        percentage(expr, quantities(1, 4), "占比保留两位小数")


@pytest.mark.parametrize(
    "unit", ["", "%", "clock", "元/件", "千米/小时", "百分比", "费率"]
)
def test_only_quantities(unit):
    with pytest.raises(ValueError):
        percentage("percent(F1,F2)", quantities(1, 2, unit), "合格率")


def test_reject_different_units():
    fields = quantities(1, 2)
    fields["F1"] = quantities(1, 2, "人")["F1"]
    with pytest.raises(ValueError):
        percentage("percent(F1,F2)", fields, "合格率")


@pytest.mark.parametrize("part, whole", [(0, 0), (1, 0), (1, -2), (-1, 2), (3, 2)])
def test_share_range(part, whole):
    with pytest.raises(ValueError):
        percentage("percent(F1,F2)", quantities(part, whole), "合格率")


@pytest.mark.parametrize(
    "question",
    [
        None,
        "",
        "共有多少件？",
        "所占区域的面积",
        "平均功率是多少？",
        "计算频率",
        "按5%计算金额，保留两位小数",
        "占比，保留7位小数",
        "占比，留十位小数",
        "合格率保留-1位小数",
        "占比保留负二位小数",
        "百分数保留1.5位小数",
        "百分数留2位",
        "占比保留三位有效数字",
        "占比最多保留两位小数",
        "占比保留两位小数以上",
        "占比保留一位小数，百分数留两位小数",
        "占比保留一位小数或两位",
        "占比保留一位小数或三位小数",
        "占比保留二位小数，按四舍六入五成双",
        "占比保留二位小数，按五舍六入",
        "占比保留二位小数，向上取整",
        "占比截断，保留两位小数",
        "占比，舍去尾数后保留两位小数",
        "占比，禁止四舍五入，保留两位小数",
        "占比，不要进行四舍五入，保留两位小数",
        "占比，不能保留两位小数",
        "不要以百分比表示",
        "不要计算占比，实际通过多少件？",
        "完成率提高了多少个百分点？",
        "完成率以千分比给出",
        "估算完成率，保留两位小数",
        "近似占比，留两位小数",
        "合格率约为多少？保留两位小数",
        "分子先保留两位小数，再算占比",
        "算占比，金额保留两位小数",
    ],
)
def test_no_guessing_even_if_the_percentage_would_be_exact(question):
    with pytest.raises(ValueError):
        percentage("percent(F1,F2)", quantities(1, 4), question)
