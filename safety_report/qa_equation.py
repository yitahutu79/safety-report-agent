"""Verify explicit arithmetic without whitelisting the resulting numbers in prose."""

import re
from collections import Counter, defaultdict
from decimal import Decimal

from .qa_math import _UNITS, Value, calculate, column_unit, parse_value

# One-to-one translation preserves character offsets in the original answer.
_WIDTH = str.maketrans(
    "０１２３４５６７８９＋－−．％／＝（）×÷＊", "0123456789+--.%/=()*/*"
)
_UNITS_RE = "|".join(map(re.escape, sorted(_UNITS - {""}, key=len, reverse=True)))
_NUM = r"[0-9]+(?:\.[0-9]+)?"
_QUANTITY = re.compile(rf"({_NUM})(?:[ \t]*({_UNITS_RE}))?")
_TOKEN = re.compile(rf"{_QUANTITY.pattern}|[-+*/=()]")
_RHS = re.compile(rf"[ \t]*(-?{_QUANTITY.pattern})")
_DAY = r"(?:[0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日|[0-9]{4}[-./][0-9]{1,2}[-./][0-9]{1,2})"
_DATE = re.compile(rf"(?<![0-9]){_DAY}(?![0-9])")
_INTERVAL = re.compile(
    rf"(?<![0-9])({_DAY})\s*(?:至|到)\s*({_DAY})[，, \t]*"
    r"(?:相隔|间隔|相差)(?:为|了)?\s*([0-9]{1,6}\s*(?:天|个?自然日))"
)
_END = re.compile(r"[ \t]*(?:$|[，。；、;！？!?\n】]|[.,](?![0-9]))")
_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2}
_IDENTIFIER = re.compile(
    r"(?:编号|编码|代码|标识|号|序列|型号|规格|日期|时间|邮编|电话|id)$", re.IGNORECASE
)
_RANGE = re.compile(rf"{_NUM}\s*(?:{_UNITS_RE})?\s*(?:至|到|[~～—–-])\s*{_NUM}")
_DURATION = re.compile(r"([1-9][0-9]{0,8})[ \t]*(分钟|小时|秒)")
_ROUND_RULE = re.compile(
    r"不足一(段|小时|分钟)(?:的尾数)?按一整?\1(?:计算|计费|收取(?:[一-龥]{0,5}费)?)"
)


def _cell_unit(header):
    marked = re.search(r"\(([^()]+)\)$", header)
    return marked[1].strip() if marked else column_unit(header)


def _numbers(passages):
    """Don't treat fragments of identifiers, dates, decimals or limits as amounts."""
    found = defaultdict(Counter)
    for body in passages:
        header = []
        for line in _DATE.sub(" ", body).splitlines():
            cells = [c.strip() for c in line.split("|")]
            if not header and len(cells) > 1:
                header = cells
            for i, cell in enumerate(cells):
                label = header[i] if len(header) == len(cells) else ""
                if _IDENTIFIER.search(label) or _RANGE.search(cell):
                    continue
                for m in _QUANTITY.finditer(cell):
                    left = cell[: m.start()].rstrip()
                    right = cell[m.end() :].lstrip()
                    if _IDENTIFIER.search(left.rstrip("为是:：= ")):
                        continue
                    if (
                        re.search(
                            r"[0-9A-Za-z_.+<>≤≥±~～负-]$|[<>]=|[0-9][:,/]$|(?:第|至少|至多|最多|最少|约|超过|低于|高于|不足)$",
                            left,
                        )
                        or re.match(
                            r"[A-Za-z0-9/%°²³年日月]|[.,:~～至-][0-9]|以上|以下", right
                        )
                        or re.fullmatch(r"0[0-9]+", m[1])
                    ):
                        continue
                    unit = m[2] or ""
                    if not unit and not right:
                        if not left and len(cells) == len(header):
                            unit = _cell_unit(header[i])
                        elif left.endswith("="):
                            unit = _cell_unit(left[:-1].strip())
                    if unit in _UNITS and len(m[1]) <= 40:
                        found[Decimal(m[1])][unit] += 1
    return found


def _ratio(v):
    """Convert percent display units to an exact scalar independent of context."""
    if v.unit != "%":
        return v
    sign, digits, exponent = v.amount.as_tuple()
    return Value(Decimal((sign, digits, exponent - 2)), "", v.evidence_ids)


def _combine(op, a, b):
    if op in "+-":
        return calculate("sum" if op == "+" else "subtract", [a, b])
    if op == "*":
        return calculate("multiply", [_ratio(a), _ratio(b)])
    if a.unit == b.unit:
        return _ratio(calculate("percent", [a, b]))
    if b.unit in ("", "%"):
        divisor = _ratio(b)
        scalar = Value(a.amount, "", a.evidence_ids)
        quotient = _ratio(calculate("percent", [scalar, divisor]))
        return Value(quotient.amount, a.unit, quotient.evidence_ids)
    return calculate("divide", [a, b])


def _evaluate(tokens, numbers):
    """Bounded parser for binary operations on cited amounts only."""
    if len(tokens) > 48:
        raise ValueError
    pos = 0
    used = Counter()

    def expression(minimum):
        nonlocal pos
        token = tokens[pos]
        pos += 1
        if token == "(":
            value = expression(1)
            if tokens[pos] != ")":
                raise ValueError
            pos += 1
        else:
            value = parse_value(token, ("operand",))
            units = numbers.get(value.amount, set())
            if not value.unit and len(units) == 1:
                value = Value(value.amount, next(iter(units)), value.evidence_ids)
            elif not value.unit or value.unit not in units:
                raise ValueError
            key = (value.amount, value.unit)
            used[key] += 1
            if used[key] > units[value.unit]:
                raise ValueError
        while pos < len(tokens) and _PRECEDENCE.get(tokens[pos], 0) >= minimum:
            op = tokens[pos]
            pos += 1
            value = _combine(op, value, expression(_PRECEDENCE[op] + 1))
        return value

    answer = expression(1)
    if pos != len(tokens):
        raise ValueError
    return _ratio(answer)


def _segment_size(body, size):
    """Require a duration attached to a segment label, not an unrelated time."""
    if re.search(
        rf"(?:^|[，。；：\n])每段(?:时长)?(?:为)?{size}(?=[，。；\n]|$)", body
    ):
        return True
    lines = [line.split("|") for line in body.splitlines()]
    if not lines or len(lines[0]) < 2:
        return False
    unit = _DURATION.fullmatch(size)[2]
    return any(
        label.strip() in (f"每段{unit}数", f"每段时长({unit})", f"每段({unit})")
        and any(
            len(row) == len(lines[0]) and row[i].strip() == size for row in lines[1:]
        )
        for i, label in enumerate(lines[0])
    )


def _round_up(tokens, numbers, operands, passages):
    """Positive integral time slices only. Do not round generic divisions."""
    if len(tokens) != 5 or tokens[::2] != ["(", "/", ")"]:
        raise ValueError
    first, step = (_DURATION.fullmatch(t) for t in tokens[1::2])
    if not first or not step or first[2] != step[2]:
        raise ValueError
    a, b = int(first[1]), int(step[1])
    unit = first[2]
    if unit not in numbers.get(b, {}) or unit not in operands.get(a, {}):
        raise ValueError
    if a == b and numbers[b][unit] < 2:
        raise ValueError
    rules = []
    for passage in passages:
        if re.search(
            r"不允许|不得|禁止|除外|例外|不适用|取消|作废|失效|另行|四舍五入|向下取整|舍去|不进位|不计费|免收|不取整"
            r"|若|如果|仅限|但|除非|不再|不可|不应|按实际|不按|不收取|无需|另有规定",
            passage,
        ):
            raise ValueError
        for clause in re.split(r"[，。；\n]", passage):
            if "不足" in clause or "尾数" in clause:
                match = _ROUND_RULE.fullmatch(clause.strip())
                if not match:
                    raise ValueError
                rules.append(match[1])
    if len(rules) != 1:
        raise ValueError
    if rules[0] == "段":
        for passage in passages:
            for size in re.findall(
                r"每段(?:时长)?(?:为)?([0-9]+(?:分钟|小时|秒))", passage
            ):
                if size != f"{b}{unit}":
                    raise ValueError
        if not any(_segment_size(p, f"{b}{unit}") for p in passages):
            raise ValueError
    elif (rules[0], unit, b) not in {
        ("小时", "分钟", 60),
        ("小时", "秒", 3600),
        ("分钟", "秒", 60),
    }:
        raise ValueError
    return Value(Decimal((a + b - 1) // b), "", ("result",))


def _equations(body):
    run = []
    end = 0
    for m in _TOKEN.finditer(body):
        if body[end : m.start()].strip():
            run = []
        end = m.end()
        if m[0] != "=":
            run.append(m)
            continue
        if sum(bool(x[1]) for x in run) >= 2 and any(x[0] in _PRECEDENCE for x in run):
            rhs = _RHS.match(body, end)
            if not rhs or re.search(
                r"[A-Za-z0-9_./^±]$|[0-9],$", body[: run[0].start()].rstrip()
            ):
                raise ValueError
            tokens = [x[0] for x in run]
            tail = body[rhs.end() :].lstrip(" \t")
            if (
                tokens[0] == "("
                and tokens.count("(") == tokens.count(")") + 1
                and tail.startswith(")")
            ):
                tokens.pop(0)
                tail = tail[1:]
            if not _END.match(tail):
                raise ValueError
            yield tokens, m.start(), rhs.end(), rhs[1], run
        run = []


def checked_text(
    text: str, cited: list[dict], *, prior=None, results=None, bind_units=False
) -> str | None:
    """Return a copy for _supported_facts only. Preserve the original for display.

    By default only a checked RHS is elided. In a chained proof, a prior result
    can also serve as an operand when the current paragraph cites its entire
    support. It can never supply a number in unrelated prose. The caller must
    commit pending results only after all checks on this paragraph pass.
    """
    body = text.translate(_WIDTH)
    intervals = list(_INTERVAL.finditer(body))
    if not intervals and "=" not in body:
        return text
    try:
        passages = list(
            {
                row.get("id") or i: row["text"].translate(_WIDTH)
                for i, row in enumerate(cited)
            }.values()
        )
        spans = []
        units_at = {}
        if intervals:
            dates = {m[0] for passage in passages for m in _DATE.finditer(passage)}
            for match in intervals:
                if (
                    not _END.match(body, match.end())
                    or not {match[1], match[2]} <= dates
                ):
                    return None
                start, end = (parse_value(x, ("date",)) for x in match.groups()[:2])
                days = calculate("days", [start, end]).amount
                if days != int(re.match(r"[0-9]+", match[3])[0]):
                    return None
                spans.append(match.span(3))
        numbers = None
        scope = frozenset(row.get("id") for row in cited)
        chain = (
            prior is not None
            and results is not None
            and bool(scope)
            and None not in scope
        )
        pending = []
        rounds = len(re.findall(r"向上取整\s*\(", body))
        for tokens, start, end, claimed, run in _equations(body):
            if numbers is None:
                numbers = _numbers(passages)
            operands = numbers.copy()
            if chain:
                for value, sources in [*prior, *pending]:
                    if sources <= scope and value.unit not in operands.get(
                        value.amount, {}
                    ):
                        # A verified 15 pieces may coexist with a cited 15 boxes.
                        # Keep the bare number ambiguous and never increment a
                        # count for the same quantity or mutate the source view.
                        units = operands[value.amount].copy()
                        units[value.unit] = 1
                        operands[value.amount] = units
            if body[: run[0].start()].rstrip().endswith("向上取整"):
                if (
                    not chain
                    or not re.fullmatch(r"[1-9][0-9]*", claimed)
                    or re.search(
                        r"(?:不|禁止|不得|不应|不可|不允许|无需|[0-9.*/+^-])\s*向上取整\s*$",
                        body[: run[0].start()],
                    )
                ):
                    return None
                expected = _round_up(tokens, numbers, operands, passages)
                rounds -= 1
            else:
                expected = _evaluate(tokens, operands)
            shown = parse_value(claimed, ("result",))
            # An all-numeric count expression may omit the display unit when
            # every operand has already resolved to the same count unit.
            if (
                chain
                and not shown.unit
                and expected.unit in {"人", "件", "台", "次", "套", "箱", "个"}
                and all(t in ("+", "-", "(", ")") or t.isdecimal() for t in tokens)
            ):
                shown = Value(shown.amount, expected.unit, shown.evidence_ids)
            result = _ratio(shown)
            if (expected.amount, expected.unit) != (result.amount, result.unit):
                return None
            if chain:
                if len(pending) >= 12:
                    return None
                for item in run:
                    if not item[1]:
                        continue
                    amount = Decimal(item[1])
                    unit = item[2] or next(iter(operands[amount]))
                    if unit not in numbers.get(amount, {}):
                        spans.append(item.span())
                    elif not item[2] and bind_units and unit:
                        # The arithmetic parser already resolved one unique unit.
                        # Bind that unit only on the verified operand, never in prose.
                        units_at[item.end()] = unit
                        spans.append((item.end(), item.end()))
                pending.append((shown, scope))
            spans.append((start, end))
        if rounds:
            return None
        if chain:
            results.extend(pending)
    except (ValueError, IndexError, ArithmeticError):
        return None
    for start, end in sorted(spans, reverse=True):
        insert = units_at.get(start, "") if start == end else ""
        text = text[:start] + insert + text[end:]
    return text
