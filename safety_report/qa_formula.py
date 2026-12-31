"""Bounded, exact expressions over pre-authorized numeric cells.

The reader supplies field handles and operations only. The caller binds each
handle to its source, checks rule applicability and authorizes clock pairings.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, DecimalException, localcontext

from .qa_math import _CONTEXT, _DIGITS

_TOKEN = re.compile(
    r"F[1-9][0-9]{0,3}|ceildiv|floordiv|minutes|mod|max|min|abs|0|[-+*/(),]|[ \t]+"
)
_UNIT = r"(?:[一-龥]{1,8}|[a-zA-Z]{1,6}[²³23]?)"
_LABEL = re.compile(rf"{_UNIT}(?:/{_UNIT})?|%")
_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2}
_FUNCTIONS = {"abs", "min", "max", "minutes", "ceildiv", "floordiv", "mod"}


@dataclass(frozen=True, slots=True)
class Operand:
    value: Decimal
    unit: str
    sources: frozenset[str]

    def __post_init__(self):
        n = self.value
        if (
            not isinstance(n, Decimal)
            or not n.is_finite()
            or n.adjusted() >= _DIGITS
            or n.as_tuple().exponent < -_DIGITS
            or len(n.as_tuple().digits) > _DIGITS
        ):
            raise ValueError("Expected a bounded finite decimal")
        if (
            not isinstance(self.sources, frozenset)
            or not self.sources
            or any(
                not isinstance(s, str) or not s or s.strip() != s for s in self.sources
            )
        ):
            raise ValueError("Expected source identifiers")
        if not isinstance(self.unit, str) or (
            self.unit and not _LABEL.fullmatch(self.unit)
        ):
            raise ValueError("Invalid unit")
        if self.unit == "clock":
            if n < 0 or n >= 1440 or n != int(n):
                raise ValueError("Clock must be a whole minute in the same day")
        elif "clock" in self.unit.split("/"):
            raise ValueError("A clock is not a rate")


def _product_unit(a: str, b: str) -> str:
    if not a or not b:
        return a or b
    for rate, count in ((a, b), (b, a)):
        numerator, _, denominator = rate.partition("/")
        if denominator == count:
            return numerator
    raise ValueError("Expected a scalar or a matching rate and quantity")


def _binary(op: str, a: Operand, b: Operand) -> Operand:
    sources = a.sources | b.sources
    x, y = a.value, b.value
    if op == "minutes":
        if a.unit != "clock" or b.unit != "clock" or x > y:
            raise ValueError("Expected ordered clocks on the same day")
        return Operand(y - x, "分钟", sources)
    if "clock" in (a.unit, b.unit):
        raise ValueError("Only minutes accepts clocks")
    if op == "*":
        return Operand((x * y).normalize(), _product_unit(a.unit, b.unit), sources)
    if op == "/":
        if not y or (b.unit and a.unit != b.unit):
            raise ValueError("Invalid divisor or dimension")
        return Operand((x / y).normalize(), "" if b.unit else a.unit, sources)
    if a.unit != b.unit:
        raise ValueError("Mismatched units")
    if op == "+":
        return Operand((x + y).normalize(), a.unit, sources)
    if op == "-":
        return Operand((x - y).normalize(), a.unit, sources)
    if op in ("min", "max"):
        return Operand(min(x, y) if op == "min" else max(x, y), a.unit, sources)
    if x <= 0 or y <= 0 or x != int(x) or y != int(y):
        raise ValueError("Expected positive integers")
    quotient, remainder = divmod(int(x), int(y))
    if op == "mod":
        return Operand(Decimal(remainder), a.unit, sources)
    if op not in ("ceildiv", "floordiv"):
        raise ValueError("Unsupported operator")
    if op == "ceildiv" and remainder:
        quotient += 1
    return Operand(Decimal(quotient), "", sources)


def evaluate(expr: str, fields: dict[str, Operand], *, guard_reuse=False) -> Operand:
    """Evaluate a single expression; reject unsupported syntax or any rounding."""
    if (
        not isinstance(expr, str)
        or not 1 <= len(expr) <= 256
        or not isinstance(fields, dict)
    ):
        raise ValueError("Invalid formula or field catalog")
    tokens = []
    index = 0
    while index < len(expr):
        match = _TOKEN.match(expr, index)
        if not match:
            raise ValueError("Invalid token")
        if not match[0].isspace():
            tokens.append(match[0])
        index = match.end()
    if not 1 <= len(tokens) <= 96:
        raise ValueError("Invalid expression length")

    pos = 0

    def take(expected=None):
        nonlocal pos
        if pos >= len(tokens) or (expected is not None and tokens[pos] != expected):
            raise ValueError("Missing operand or delimiter")
        pos += 1
        return tokens[pos - 1]

    def check_reuse(op, start, split):
        # Only allow a shared source in the difference of bounded quantities,
        # e.g. available - min(available, requested). Check every subtree so
        # a surrounding min/max cannot legalize double counting in an argument.
        if not guard_reuse:
            return
        left, right = tokens[start:split], tokens[split + 1 : pos]
        common = {x for x in left if x.startswith("F")} & set(right)
        if not common:
            return
        branches = [part for part in (left, right) if part[0] in ("min", "max")]
        if (
            op != "-"
            or not branches
            or left == right
            or any(left.count(x) != 1 or right.count(x) != 1 for x in common)
        ):
            raise ValueError("Repeated source field")
        for branch in branches:
            depth = 0
            for i, item in enumerate(branch[1:], 1):
                depth += (item == "(") - (item == ")")
                if depth == 0 and i != len(branch) - 1:
                    raise ValueError("Expected a single bounded difference")

    def extremum(op, depth):
        # The literal 0 is a boundary, never an arithmetic operand. Only an
        # entire argument may be 0. The other argument supplies all provenance.
        if tokens[pos : pos + 2] == ["0", ","]:
            take("0")
            take(",")
            value = parse(depth)
        else:
            start = pos
            value = parse(depth)
            split = pos
            take(",")
            if tokens[pos : pos + 2] != ["0", ")"]:
                right = parse(depth)
                check_reuse(op, start, split)
                return _binary(op, value, right)
            take("0")
        if value.unit == "clock":
            raise ValueError("A clock cannot be bounded by zero")
        bound = Operand(Decimal(0), value.unit, value.sources)
        return _binary(op, bound, value)

    def parse(depth=0, minimum=1):
        if depth > 12:
            raise ValueError("Expression too deep")
        start = pos
        token = take()
        if token == "(":
            value = parse(depth + 1)
            take(")")
        elif token in _FUNCTIONS:
            take("(")
            if token in ("min", "max"):
                value = extremum(token, depth + 1)
            elif token == "abs":
                value = parse(depth + 1)
                if value.unit == "clock":
                    raise ValueError("Expected a quantity")
                value = Operand(value.value.copy_abs(), value.unit, value.sources)
            else:
                value = parse(depth + 1)
                split = pos
                take(",")
                value = _binary(token, value, parse(depth + 1))
                check_reuse(token, start + 2, split)
            take(")")
        elif token.startswith("F") and isinstance(fields.get(token), Operand):
            value = fields[token]
        else:
            raise ValueError("Expected a known field or function")
        while pos < len(tokens) and _PRECEDENCE.get(tokens[pos], 0) >= minimum:
            split = pos
            op = take()
            right = parse(depth, _PRECEDENCE[op] + 1)
            check_reuse(op, start, split)
            value = _binary(op, value, right)
        return value

    try:
        with localcontext(_CONTEXT):
            result = parse()
    except DecimalException as exc:
        raise ValueError("Undefined or inexact operation") from exc
    if pos != len(tokens) or result.unit == "clock":
        raise ValueError("Expected a complete numeric expression")
    return result
