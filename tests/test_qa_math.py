from dataclasses import FrozenInstanceError
from datetime import date, datetime
from decimal import Decimal, Inexact, localcontext

import pytest

from safety_report.qa_math import (
    Value,
    calculate,
    column_unit,
    format_value,
    parse_value,
)


def cell(text, *refs, unit=""):
    return parse_value(text, refs or ("a",), unit=unit)


@pytest.mark.parametrize(
    "text, header, display",
    [
        (" ４２ ", "张", "42张"),
        ("+1,234.50 元", "元", "1234.5元"),
        ("1,234,567.50元", "", "1234567.5元"),
        ("-30.000", "", "-30"),
        ("-0.0", "kg", "0kg"),
        ("5.40％", "%", "5.4%"),
        ("0.00000002kg", "", "0.00000002kg"),
        ("31元／件", "元/件", "31元/件"),
        ("2024/02/29", "", "2024年2月29日"),
        ("2024.2.29", "", "2024年2月29日"),
    ],
)
def test_full_cell_and_header_roundtrip(text, header, display):
    value = cell(text, unit=header)
    assert format_value(value) == display
    assert cell(display) == value


@pytest.mark.parametrize(
    "text",
    [
        "",
        "约10人",
        "1 2人",
        "12至13",
        "12±1",
        "1，2",
        "12,34",
        "1.2.3",
        "1元/件/次",
        "3件 6元",
        "1人\n2人",
        "2+2",
        "1/2",
        "1e5",
        "1²",
        "NaN",
        "Infinity",
        "1元起",
        "1xyz",
        "2025年2月29日",
        "2024-04-31",
        "2024年2月",
        "2024/1-2",
        "2024-01-01 12:00",
        "0000年1月1日",
        "9" * 39,
        "0." + "0" * 38 + "1",
        "1" * 10000,
        None,
    ],
)
def test_reject_incomplete_ambiguous_or_unbounded_values(text):
    with pytest.raises(ValueError):
        cell(text)


@pytest.mark.parametrize("ids", [(), ("",), ("a", " "), ("a", None), ["a"], "a", None])
def test_every_input_requires_evidence(ids):
    with pytest.raises(ValueError):
        parse_value("23", ids)


@pytest.mark.parametrize(
    "amount, unit",
    [
        (1, ""),
        (True, ""),
        (1.1, "元"),
        (Decimal("NaN"), ""),
        (Decimal("Infinity"), ""),
        (Decimal("1e500"), "元"),
        (Decimal("0e-99999"), ""),
        (Decimal(3), "unknown"),
        (date(2025, 1, 1), "元"),
        (datetime(2025, 1, 1, 9), ""),
    ],
)
def test_direct_construction_cannot_bypass_validation(amount, unit):
    with pytest.raises(ValueError):
        Value(amount, unit, ("a",))


def test_frozen_value_and_conflicting_header():
    value = cell("10人")
    with pytest.raises(FrozenInstanceError):
        value.unit = "张"
    with pytest.raises(ValueError):
        cell("10人", unit="张")
    with pytest.raises(ValueError):
        cell("2025年1月1日", unit="天")


def test_multistep_exact_price_times_quantity_retains_each_source_once():
    price = cell("0.30", "p", "shared", unit="元/件")
    count = calculate("sum", [cell("3件", "c1", "shared"), cell("4件", "c2")])
    total = calculate("multiply", [price, count])
    assert total == Value(Decimal("2.1"), "元", ("p", "shared", "c1", "c2"))
    assert format_value(calculate("multiply", [count, price])) == "2.1元"
    remaining = calculate("subtract", [total, cell("2.20元", "paid")])
    assert format_value(remaining) == "-0.1元"
    assert remaining.evidence_ids == (*total.evidence_ids, "paid")


def test_scalar_and_percent_are_exact_even_under_a_low_precision_context():
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = False
        total = calculate("multiply", [cell("2"), cell("128人")])
        rate = calculate("percent", [cell("1人", "n"), total])
        assert rate == Value(Decimal("0.390625"), "%", ("n", "a"))
        assert format_value(rate) == "0.390625%"
        with pytest.raises(ValueError):
            calculate("percent", [cell("1"), cell("3")])
        assert ctx.prec == 2 and not ctx.flags[Inexact]


def test_calendar_days_are_signed_and_min_max_preserve_all_comparands():
    start, end = cell("2024年2月28日", "old"), cell("2024-3-1", "new")
    assert calculate("days", [start, end]) == Value(Decimal(2), "天", ("old", "new"))
    assert format_value(calculate("days", [end, start])) == "-2天"
    assert format_value(calculate("days", [start, start])) == "0天"
    assert calculate("min", [end, start]) == Value(
        date(2024, 2, 28), "", ("new", "old")
    )
    nums = [cell("10张", "x"), cell("2张", "y"), cell("10张", "z")]
    assert calculate("max", nums) == Value(Decimal(10), "张", ("x", "y", "z"))


@pytest.mark.parametrize(
    "op, texts",
    [
        ("sum", []),
        ("divide", ["1", "2"]),
        ("subtract", ["1"]),
        ("multiply", ["1", "2", "3"]),
        ("percent", ["1", "0"]),
        ("percent", ["0", "0"]),
        ("max", ["1", "2张"]),
        ("min", ["1kg", "2千克"]),
        ("sum", ["1人", "1件"]),
        ("subtract", ["2万元", "10元"]),
        ("multiply", ["2元/张", "2件"]),
        ("multiply", ["2kg", "2kg"]),
        ("multiply", ["2元", "2件"]),
        ("percent", ["1人", "4人次"]),
        ("days", ["1天", "2天"]),
        ("min", ["2024年1月1日", "1"]),
        ("sum", ["2024年1月1日", "2024年1月1日"]),
        ("multiply", ["9" * 38, "2"]),
        ("sum", ["9" * 38, "1"]),
        ("multiply", ["0." + "0" * 37 + "1", "0.1"]),
    ],
)
def test_invalid_operations_have_no_result(op, texts):
    with pytest.raises(ValueError):
        calculate(op, [cell(text) for text in texts])


def test_only_structured_operands_are_accepted():
    with pytest.raises(ValueError):
        calculate("sum", [cell("1"), Decimal(1)])
    with pytest.raises(ValueError):
        format_value("100元")


@pytest.mark.parametrize(
    "label, unit",
    [
        ("退回套数", "套"),
        ("报到人数", "人"),
        ("申请件数", "件"),
        ("瓶数", "瓶"),
        ("台数", "台"),
        (" 实收张数 ", "张"),
        ("次数", ""),
        ("登记人次数", ""),
        ("个数", ""),
        ("数量", ""),
        ("金额", ""),
        ("设备编号", ""),
        ("报到人数占比", ""),
        ("申请件数（箱）", ""),
        ("件数/台数", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_column_unit_infers_only_explicit_count_labels(label, unit):
    assert column_unit(label) == unit


@pytest.mark.parametrize(
    "money, quantity, price",
    [
        ("21.20元", "8件", "2.65元/件"),
        ("3万元", "1.5kg", "2万元/kg"),
        ("0元", "2人", "0元/人"),
    ],
)
def test_unit_price_is_exact_and_reversible(money, quantity, price):
    total = cell(money, "invoice", "shared")
    count = cell(quantity, "shared", "receipt")
    result = calculate("divide", [total, count])
    assert format_value(result) == price
    assert result.evidence_ids == ("invoice", "shared", "receipt")
    assert calculate("multiply", [result, count]).amount == total.amount


@pytest.mark.parametrize(
    "money, quantity",
    [
        ("5元", "0件"),
        ("5元", "-3件"),
        ("5元", "3件"),
        ("5元", "5元"),
        ("5元", "5%"),
        ("5元/件", "5件"),
        ("5元", "5"),
        ("5", "5件"),
        ("5件", "5元"),
        ("5元", "2024-01-01"),
        ("9" * 38 + "元", "0.1kg"),
    ],
)
def test_divide_rejects_missing_units_nonpositive_inexact_or_overflow(money, quantity):
    with pytest.raises(ValueError):
        calculate("divide", [cell(money), cell(quantity)])


@pytest.mark.parametrize(
    "part, whole, places, result",
    [
        ("1", "3", 2, "33.33%"),
        ("2", "3", 6, "66.666667%"),
        ("1", "8", 0, "13%"),
        ("-1", "8", 0, "-13%"),
        ("1", "32", 2, "3.13%"),
        ("-1", "32", 2, "-3.13%"),
        ("0.05", "0.15", 1, "33.3%"),
    ],
)
def test_explicit_percent_rounds_half_up_once(part, whole, places, result):
    values = [cell(part, "n", unit="件"), cell(whole, "d", unit="件")]
    with localcontext() as ctx:
        ctx.prec = 2
        rate = calculate("percent", values, places=places)
    assert format_value(rate) == result
    assert rate.evidence_ids == ("n", "d")


def test_ratio_just_below_half_is_not_rounded_twice():
    # The exact percent falls just short of 99.995, even though rounding
    # to 38 significant digits before rounding to cents would give 99.995.
    whole = 10**37 - 1
    part = whole * 19999 // 20000
    rate = calculate("percent", [cell(str(part)), cell(str(whole))], places=2)
    assert format_value(rate) == "99.99%"


@pytest.mark.parametrize("places", [-1, 7, True, 2.0, "2"])
def test_percent_places_must_be_a_bounded_integer(places):
    with pytest.raises(ValueError):
        calculate("percent", [cell("1"), cell("3")], places=places)


@pytest.mark.parametrize(
    "op, left, right",
    [
        ("percent", "1人", "2件"),
        ("percent", "1", "0"),
        ("percent", "9" * 38, "1"),
        ("sum", "1", "2"),
        ("divide", "3元", "2件"),
        ("days", "2024-01-01", "2024-01-02"),
    ],
)
def test_rounding_never_relaxes_constraints_or_applies_to_other_operations(
    op, left, right
):
    with pytest.raises(ValueError):
        calculate(op, [cell(left), cell(right)], places=2)
