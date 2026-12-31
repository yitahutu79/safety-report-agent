"""Unit and grammar boundaries for the source-bound numerical reader."""

from dataclasses import FrozenInstanceError
from decimal import Decimal, Inexact, localcontext

import pytest

from safety_report.qa_formula import Operand, evaluate


def q(value, unit="", *refs):
    return Operand(Decimal(value), unit, frozenset(refs or ("a",)))


@pytest.fixture
def fields():
    return {
        "F1": q(450, "clock", "log"),
        "F2": q(521, "clock", "log"),
        "F3": q(11, "分钟", "pause"),
        "F4": q(20, "分钟", "rules"),
        "F5": q("12.5", "元", "price", "rules"),
        "F6": q(5, "元", "rebate"),
        "F7": q(2, "", "count"),
        "F8": q(3, "", "count"),
        "F9": q(0, "", "count"),
    }


def test_compose_clock_and_pricing_in_a_single_expression(fields):
    result = evaluate("ceildiv(minutes(F1,F2)-F3, F4)*F5 - F6", fields)
    assert result == q("32.5", "元", "log", "pause", "rules", "price", "rebate")
    with pytest.raises(FrozenInstanceError):
        result.unit = "元/小时"


def test_branch_selection_still_credits_the_comparison_fields(fields):
    assert evaluate("abs(min(F5,F6) - max(F6,F5))", fields) == q(
        "7.5", "元", "rebate", "price", "rules"
    )
    assert evaluate("F6-F5", fields) == q("-7.5", "元", "rebate", "price", "rules")
    assert evaluate(" F5 \t", fields) == fields["F5"]


@pytest.mark.parametrize(
    ("text", "amount", "unit"),
    [
        ("ceildiv(minutes(F1,F2),F4)", 4, ""),
        ("floordiv(minutes(F1,F2),F4)", 3, ""),
        ("mod(minutes(F1,F2),F4)", 11, "分钟"),
        ("mod(F4,F4)", 0, "分钟"),
        ("F7+F8*F7", 8, ""),
        ("(F7+F8)*F7", 10, ""),
        ("F8-F7-F7", -1, ""),
        ("F8/F7/F7", "0.75", ""),
        ("F4/F7", 10, "分钟"),
        ("F5/F6", "2.5", ""),
        ("F7*F6", 10, "元"),
        ("minutes(F1,F1)", 0, "分钟"),
    ],
)
def test_exact_operations_and_precedence(fields, text, amount, unit):
    result = evaluate(text, fields)
    assert (result.value, result.unit) == (Decimal(amount), unit)


def test_price_by_unit():
    fields = {"F1": q("0.08", "元/件", "p"), "F2": q(12, "件", "n")}
    for formula in ("F1*F2", "F2*F1"):
        assert evaluate(formula, fields) == q("0.96", "元", "p", "n")
    fields["F2"] = q(12, "张")
    with pytest.raises(ValueError):
        evaluate("F2*F1", fields)


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "   ",
        None,
        True,
        1,
        "F1",
        "(F1)",
        "F0",
        "F07",
        "F10000",
        "F７",
        "f7",
        "F2=F1",
        "F7 ** F8",
        "F7//F8",
        "F7%F8",
        "F7 + -F8",
        "F7*-F8",
        "-F7",
        "F7  F8",
        "F7F8",
        "F7(",
        "F7+()",
        "(F7",
        "F7)",
        "F7 / ",
        "(F7,F8)",
        "F7+1",
        "True",
        "F7+\nF8",
        "F7 + F10",
        "F7.__class__",
        "eval(F7)",
        "abs",
        "abs(F7,F8)",
        "min(F7)",
        "max(F7,F8,F7)",
        "mod(,F7)",
        "abs(F7,)",
        "F7 + F3",
        "F3 - F5",
        "max(F4,F6)",
        "min(F4,F7)",
        "abs(F1)",
        "F1/F2",
        "minutes(F2,F1)",
        "minutes(F7,F8)",
        "minutes(F1,F3)",
        "min(F1,F2)",
        "F1+F2",
        "F1*F7",
        "F3*F4",
        "F4/F5",
        "F7/F3",
        "F7/F9",
        "F7/F8",
        "F7/F8*F8",
        "ceildiv(F7,F3)",
        "floordiv(F7,F9)",
        "mod(F7,F9)",
        "mod(F9,F8)",
        "ceildiv(F7-F8,F8)",
        "floordiv(F5,F6)",
        "mod(F8,F7/F7/F7)",
        "(" * 13 + "F7" + ")" * 13,
        "abs(" * 13 + "F7" + ")" * 13,
        "F7+" * 48 + "F7",
        " " * 255 + "F7",
    ],
)
def test_fail_closed_on_invalid_formula(expr, fields):
    with pytest.raises(ValueError):
        evaluate(expr, fields)


@pytest.mark.parametrize(
    "value,unit",
    [
        (0, ""),
        (True, ""),
        (0.05, "元"),
        (Decimal("NaN"), ""),
        (Decimal("Infinity"), ""),
        (Decimal("1E+38"), "元"),
        (Decimal("1E-39"), "元"),
        (Decimal("0E-100"), ""),
        (Decimal(-1), "clock"),
        (Decimal("0.5"), "clock"),
        (Decimal(1440), "clock"),
        (Decimal(1), None),
        (Decimal(3), " 元"),
        (Decimal(3), "clock/次"),
        (Decimal(3), "元/件/小时"),
    ],
)
def test_field_validation(value, unit):
    with pytest.raises(ValueError):
        Operand(value, unit, frozenset({"r"}))


@pytest.mark.parametrize(
    "sources",
    [frozenset(), frozenset({""}), frozenset({"a", " "}), frozenset({1}), {"a"}, None],
)
def test_required_frozen_provenance(sources):
    with pytest.raises(ValueError):
        Operand(Decimal(1), "", sources)


def test_arithmetic_is_independent_of_caller_precision_and_traps():
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = False
        assert evaluate("F1*F2", {"F1": q("123.456"), "F2": q("0.002")}) == q(
            "0.246912"
        )
        for fields, expr in [
            ({"F1": q(1), "F2": q(3)}, "F1/F2"),
            ({"F1": q("1e37"), "F2": q(10)}, "F1*F2/F2"),
            ({"F1": q("1e-38"), "F2": q(2)}, "F1/F2"),
            ({"F1": q("1e-38"), "F2": q(1)}, "F1+F2-F2"),
        ]:
            with pytest.raises(ValueError):
                evaluate(expr, fields)


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("min(F5-F6,0)", "0"),
        ("min(0,F5-F6)", "0"),
        ("max(F5-F6,0)", "7.5"),
        ("max( 0 , (F5-F6) )", "7.5"),
        ("min(F6-F5,0)", "-7.5"),
        ("min(0,F6-F5)", "-7.5"),
        ("max(F6-F5,0)", "0"),
        ("max(0,F6-F5)", "0"),
        ("max(0,min(F6-F5,0))", "0"),
    ],
)
def test_zero_bound_inherits_dimension_and_every_source(fields, formula, expected):
    assert evaluate(formula, fields) == q(expected, "元", "price", "rules", "rebate")


def test_zero_bounds_compose_with_typed_expressions(fields):
    assert evaluate("max(0,minutes(F1,F2)-F3)", fields) == q(60, "分钟", "log", "pause")
    assert evaluate("max(F3-F4,0)+F4", fields) == q(20, "分钟", "pause", "rules")
    assert evaluate("abs(min(0,F6-F5))*F7", fields) == q(
        15, "元", "price", "rebate", "rules", "count"
    )
    assert evaluate("max(F7/F8*F8,0)", {"F7": q(3), "F8": q(2)}) == q(3)
    assert evaluate("max(0,F9)", fields) == fields["F9"]
    assert evaluate(
        "max(0,F1)*F2", {"F1": q("-1.25", "元/件", "p"), "F2": q(5, "件", "n")}
    ) == q(0, "元", "p", "n")


@pytest.mark.parametrize(
    "formula",
    [
        "0",
        "(0)",
        "-0",
        "0+F7",
        "F7+0",
        "F7*0",
        "0/F7",
        "F7-0",
        "F7/0",
        "abs(0)",
        "ceildiv(0,F7)",
        "floordiv(F7,0)",
        "mod(F7,0)",
        "minutes(0,F2)",
        "min(0,0)",
        "max(0,0)",
        "max(0,F1)",
        "min((F2),0)",
        "max(F3,00)",
        "max(00,F3)",
        "max(0.0,F3)",
        "max(０,F3)",
        "min(-0,F3)",
        "min(F3,+0)",
        "min(0e0,F3)",
        "min(F3,1)",
        "max(2,F7)",
        "max(0,(0))",
        "min((0),F3)",
        "min(F7,0+F8)",
        "max(F8-0,0)",
        "max(0*F3,F3)",
        "min(0/F3,F3)",
        "max(0,F7,0)",
        "min(0,)",
        "min(0)",
        "max(0,0,F7)",
        "max(F7,0",
        "min(0,F3",
        "max(0,abs(0))",
        "max(0,F7/F8)",
        "min(0,F7/F9)",
        "min(max(F4,0),F5)",
        "max(0,minutes(F1,0))",
        "abs(min(0,F1))",
        "max(0,F3)+F5",
        "max(0,F7)/min(0,F8)",
        "min(F3,0)0",
        "min(F3,0)*0",
        "max(0,F30)",
        "max(0," * 13 + "F3" + ")" * 13,
        "min(" * 13 + "F3" + ",0)" * 13,
    ],
)
def test_zero_cannot_escape_the_min_max_argument_or_hide_invalid_math(fields, formula):
    with pytest.raises(ValueError):
        evaluate(formula, fields)
