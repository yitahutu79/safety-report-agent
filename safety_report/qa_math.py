"""Exact operations on single values from already cited cells or spans."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import (
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from fractions import Fraction

# Reject rounding, including in intermediate steps, independently of caller settings.
_DIGITS = 38
_CONTEXT = Context(
    prec=_DIGITS, traps=[Inexact, InvalidOperation, Overflow, DivisionByZero]
)
_QUANTITIES = (
    {*"人张件个项份台套只辆块座批组根箱枚支部条本笔次家户处瓶桶包袋盒双岗班", "人次"}
    | {"小时", "分钟", "秒", "天", "自然日", "个月", "工时"}
    | {"克", "千克", "公斤", "吨", "mg", "g", "kg", "t"}
    | {"毫米", "厘米", "米", "千米", "mm", "cm", "m", "km"}
    | {"平方米", "立方米", "m²", "m³", "m2", "m3", "毫升", "升", "mL", "L", "kW", "kWh"}
)
_MONEY = {"元", "万元", "亿元"}
_UNITS = {"", "%", *_MONEY, *_QUANTITIES} | {
    f"{currency}/{quantity}" for currency in _MONEY for quantity in _QUANTITIES
}
# Width variants only. NFKC would silently turn superscripts into ordinary digits.
_WIDTH = str.maketrans("０１２３４５６７８９＋－．％／", "0123456789+-.%/")
_NUMBER = re.compile(
    r"([+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)[ \t　]*(\S*)"
)
_CHINESE_DATE = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日")
_DATE = re.compile(r"([0-9]{4})([-/.])([0-9]{1,2})\2([0-9]{1,2})")
_COUNT_LABEL = re.compile(r"[一-龥]{0,46}([人张件套台瓶箱辆桶袋盒份枚支双条])数")


def column_unit(label: str) -> str:
    """Only infer explicit count suffixes. Generic counts don't imply a unit."""
    match = _COUNT_LABEL.fullmatch(label.strip()) if isinstance(label, str) else None
    return match[1] if match else ""


@dataclass(frozen=True, slots=True)
class Value:
    """Percentages use display units, e.g. 12.5 for 12.5%. Dates have no unit."""

    amount: Decimal | date
    unit: str
    evidence_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.evidence_ids, tuple)
            or not self.evidence_ids
            or any(
                not isinstance(ref, str) or not ref or ref.strip() != ref
                for ref in self.evidence_ids
            )
        ):
            raise ValueError("Every value requires nonempty evidence IDs")
        if not isinstance(self.unit, str) or self.unit not in _UNITS:
            raise ValueError("Unsupported unit")
        if type(self.amount) is date:
            if self.unit:
                raise ValueError("A calendar date cannot carry a quantity unit")
        elif (
            not isinstance(self.amount, Decimal)
            or not self.amount.is_finite()
            or self.amount.adjusted() >= _DIGITS
            or self.amount.as_tuple().exponent < -_DIGITS
            or len(self.amount.as_tuple().digits) > _DIGITS
        ):
            raise ValueError("Expected a finite decimal within precision limits")


def parse_value(text: str, evidence_ids: tuple[str, ...], *, unit: str = "") -> Value:
    """Parse a whole cell. The column unit may fill a blank but cannot override text."""
    if (
        not isinstance(text, str)
        or len(text) > 128
        or not isinstance(unit, str)
        or len(unit) > 32
    ):
        raise ValueError("Expected a single short value and a unit string")
    text = text.strip(" \t　").translate(_WIDTH)
    unit = unit.strip(" \t　").translate(_WIDTH)
    if match := _CHINESE_DATE.fullmatch(text):
        return Value(date(*map(int, match.groups())), unit, evidence_ids)
    if match := _DATE.fullmatch(text):
        year, _, month, day = match.groups()
        return Value(date(int(year), int(month), int(day)), unit, evidence_ids)
    match = _NUMBER.fullmatch(text)
    if not match:
        raise ValueError("Expected a single number or full calendar date")
    number, suffix = match.groups()
    if unit and suffix and unit != suffix:
        raise ValueError("Column and cell units conflict")
    return Value(Decimal(number.replace(",", "")), suffix or unit, evidence_ids)


def _product_unit(left: str, right: str) -> str:
    if not left or not right:
        return left or right
    for price, quantity in ((left, right), (right, left)):
        currency, _, per = price.partition("/")
        if currency in _MONEY and per == quantity:
            return currency
    raise ValueError("Expected a scalar or a price per matching quantity")


def _rounded_percent(part: Decimal, whole: Decimal, places: int) -> Decimal:
    """Round the exact rational once, with halfway cases away from zero."""
    if not whole:
        raise ValueError("Undefined percentage")
    scaled = Fraction(part) * 100 * 10**places / Fraction(whole)
    units, remainder = divmod(abs(scaled.numerator), scaled.denominator)
    if 2 * remainder >= scaled.denominator:
        units += 1
    return Decimal(-units if scaled < 0 else units).scaleb(-places)


def calculate(op: str, operands: list[Value], *, places: int | None = None) -> Value:
    """Retain all sources. Only an explicit percentage precision permits rounding."""
    if (
        not isinstance(operands, list)
        or not operands
        or not all(isinstance(v, Value) for v in operands)
        or op
        not in (
            "sum",
            "subtract",
            "multiply",
            "divide",
            "percent",
            "days",
            "min",
            "max",
        )
        or (op not in ("sum", "min", "max") and len(operands) != 2)
        or (
            places is not None
            and (op != "percent" or type(places) is not int or not 0 <= places <= 6)
        )
    ):
        raise ValueError("Invalid operation or operands")
    ids = tuple(dict.fromkeys(ref for v in operands for ref in v.evidence_ids))
    unit = operands[0].unit
    amounts = [v.amount for v in operands]
    if op not in ("multiply", "divide") and any(v.unit != unit for v in operands):
        raise ValueError("Operands must share a unit")
    if any(isinstance(n, date) for n in amounts):
        if not all(isinstance(n, date) for n in amounts):
            raise ValueError("Cannot mix dates and numbers")
        if op == "days":
            return Value(Decimal((amounts[1] - amounts[0]).days), "天", ids)
        if op not in ("min", "max"):
            raise ValueError("Unsupported calendar operation")
    if op == "days":
        raise ValueError("Expected two dates")
    if op in ("min", "max"):
        return Value(min(amounts) if op == "min" else max(amounts), unit, ids)

    try:
        with localcontext(_CONTEXT):
            if op == "sum":
                result = sum(amounts, Decimal(0))
            elif op == "subtract":
                result = amounts[0] - amounts[1]
            elif op == "multiply":
                unit = _product_unit(unit, operands[1].unit)
                result = amounts[0] * amounts[1]
            elif op == "divide":
                quantity = operands[1]
                if (
                    unit not in _MONEY
                    or quantity.unit not in _QUANTITIES
                    or quantity.amount <= 0
                ):
                    raise ValueError("Expected money divided by a positive quantity")
                unit = f"{unit}/{quantity.unit}"
                result = amounts[0] / quantity.amount
            else:  # percent
                result = (
                    amounts[0] * 100 / amounts[1]
                    if places is None
                    else _rounded_percent(amounts[0], amounts[1], places)
                )
                unit = "%"
            return Value(result.normalize(), unit, ids)
    except DecimalException as exc:
        raise ValueError("Undefined or inexact decimal operation") from exc


def format_value(value: Value) -> str:
    """Display exact decimal values without scientific notation or trailing zeros."""
    if not isinstance(value, Value):
        raise ValueError("Expected a cited value")  # noqa: TRY004 - shared error contract
    n = value.amount
    if isinstance(n, date):
        return f"{n.year:04d}年{n.month}月{n.day}日"
    text = format(n, "f") if n else "0"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text + value.unit
