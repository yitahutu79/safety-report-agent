"""Bind uniquely identified numeric roles to typed cells, with no literal constants.

A reader may get the projection right while missing a dependent calculation.
Only resolve a price/quantity pair when column text and dimensions select one
possible binding. Avoid inferring payment, receipt or other events from prices.
"""

import re

from .qa_intent import operations
from .qa_math import column_unit

_CURRENCY = re.compile(r"(.+?)[（(]((?:万|亿)?元)(?:/([^()（）/]+))?[）)]$")
_MEASURE = re.compile(r"(.+?)[（(]([^()（）/]+)[）)]$")
_CLOCK = re.compile(r"几点|几分几秒|时分|具体时刻|精确到分")
_INSTANT = re.compile(r"(?:[01]?\d|2[0-3])[:：时点][0-5]?\d")
_TRANSACTION = re.compile(r"实际付|实付|支付|已付|付款|转账|实收|到账|收款|回款")


def precision_gap(question, cells):
    if _CLOCK.search(question) and not any(_INSTANT.search(c.text) for c in cells):
        return "本次关联的记录未能确认具体时刻，不能从日期推断时分。"
    return ""


def missing_fact(question, cells):
    # Absence here is local to the reviewed rows. Never assert an event did not occur.
    if gap := precision_gap(question, cells):
        return gap
    if (
        _TRANSACTION.search(question)
        and re.search("金额|多少元|多少钱", question)
        and not any(
            _TRANSACTION.search(c.label)
            and re.search("金额|元|款额|实付|实收", c.label + c.text)
            for c in cells
        )
    ):
        return "关联表格未能确认所问的实际收付款金额，单价和数量不能证明交易已经发生。"
    return ""


def _column(cell):
    if unit := column_unit(cell.label):
        return cell.label[:-2], unit
    if m := _MEASURE.fullmatch(cell.label):
        return m[1], m[2]
    return "", ""


def _op(name, *refs):
    return {"op": name, "args": list(refs)}


def bind_amount(question, cells, fields):
    """Compile only dimensionally and lexically unique combinations."""
    ops = set(operations(question))
    if not ops.intersection({"multiply", "divide"}) or ops - {
        "multiply",
        "divide",
        "subtract",
    }:
        return None
    if _TRANSACTION.search(question):
        return None
    fees = {ref: m for ref, c in cells.items() if (m := _CURRENCY.fullmatch(c.label))}
    prices = [ref for ref, m in fees.items() if m[3]]
    amounts = [ref for ref, m in fees.items() if not m[3] and m[1] in question]
    if len(prices) != 1:
        return None
    price = prices[0]
    currency, unit = fees[price][2], fees[price][3]
    if "subtract" in ops and (len(amounts) != 1 or fees[amounts[0]][2] != currency):
        return None
    if "divide" in ops:
        if "multiply" in ops or len(amounts) != 1:
            return None
        amount = amounts[0]
        counts = [
            ref
            for ref, cell in cells.items()
            if cell.step == cells[amount].step and _column(cell)[1] == unit
        ]
        if len(counts) != 1:
            return None
        steps = [_op("divide", amount, counts[0])]
        if "subtract" in ops:
            steps.append(_op("subtract", "S1", price))
    else:
        counts = []
        for ref, cell in cells.items():
            role, suffix = _column(cell)
            if suffix == unit and len(role) >= 2 and role in question:
                counts.append(ref)
        if len(counts) != 1 or (price not in fields and fees[price][1] not in question):
            return None
        steps = [_op("multiply", counts[0], price)]
        if "subtract" in ops:
            if not re.search("剩|余|扣|偏差|相差", question):
                return None
            steps.append(_op("subtract", amounts[0], "S1"))
    return steps


def bind_ratio(question, cells):
    """Compile explicit 'A 除以 B' over repeated, same-unit columns.

    Require both operands to name a unique measure, with the same records
    contributing to each. A third, named scalar can be a comparison target.
    """
    ops = set(operations(question))
    if not {"sum", "percent"} <= ops or ops - {"sum", "subtract", "percent"}:
        return None
    parts = re.split(r"除以|占", question)
    if len(parts) != 2:
        return None
    left = re.split(r"[，。？；,;]", parts[0])[-1]
    right = re.split(r"[，。？；,;]", parts[1])[0]
    groups = {}
    for ref, c in cells.items():
        role, unit = _column(c)
        if role in question and len(role) >= 2 and unit:
            groups.setdefault((role, unit), []).append(ref)
    matches = [[k for k in groups if k[0] in side] for side in (left, right)]
    if any(len(m) != 1 for m in matches):
        return None
    a, b = matches[0][0], matches[1][0]
    if a == b or a[1] != b[1] or len(groups[a]) < 2:
        return None
    if [cells[r].step for r in groups[a]] != [cells[r].step for r in groups[b]]:
        return None
    steps = [_op("sum", *groups[a]), _op("sum", *groups[b])]
    if "subtract" in ops:
        targets = [k for k in groups if k not in (a, b) and k[1] == a[1]]
        if len(targets) != 1 or len(groups[targets[0]]) != 1:
            return None
        target = targets[0]
        comparisons = [
            s
            for s in re.split("[，。？；,;]", question)
            if target[0] in s and "差" in s
        ]
        if len(comparisons) != 1:
            return None
        referred = [r for r, k in (("S1", a), ("S2", b)) if k[0] in comparisons[0]]
        if len(referred) != 1:
            return None
        steps.append(_op("subtract", referred[0], groups[target][0]))
    return [*steps, _op("percent", "S1", "S2")]
