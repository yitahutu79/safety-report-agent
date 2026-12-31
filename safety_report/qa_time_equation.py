"""Exact civil-clock arithmetic for a paragraph's own cited text.

Only the checked expression is elided from the fact-checking copy. Do not use
this function to replace a displayed answer or to infer a missing timestamp.
"""

import re
from collections import Counter, defaultdict
from datetime import date

from .qa_math import parse_value

# Keep offsets identical to those in the original paragraph.
_WIDTH = str.maketrans("０１２３４５６７８９：＋－−＝（）", "0123456789:+--=()")
_HM = r"[0-9]{1,2}:[0-9]{2}"
_CANDIDATE = re.compile(
    r"[0-9]+:[0-9]+(?::[0-9]+)?[ \t]*[-+*/×÷](?=[0-9:.小时分钟秒个a-zA-Z+*/×÷ \t()-]*=)"
)
_FORMULA = re.compile(
    rf"(?P<start>{_HM})(?:"
    rf"(?P<steps>(?:[ \t]*[-+][ \t]*[0-9]{{1,4}}[ \t]*分钟){{1,12}})"
    rf"[ \t]*=[ \t]*(?P<end>{_HM})"
    rf"|[ \t]*-[ \t]*(?P<other>{_HM})[ \t]*=[ \t]*(?P<delta>[0-9]{{1,4}})[ \t]*分钟"
    r")(?=[ \t]*(?:$|[，。；、;！？!?\n)】]|[.,](?![0-9])))"
)
_STEP = re.compile(r"([-+])[ \t]*([0-9]+)")
_CLOCK = re.compile(rf"(?<![A-Za-z0-9._])(?<![0-9]:){_HM}(?![0-9A-Za-z_:分秒]|\.[0-9])")
_RANGE_START = re.compile(rf"{_HM}[ \t]*(?:至|到|[-~～])$")
_MINUTES = re.compile(r"(?<![0-9A-Za-z./])([0-9]{1,4})[ \t]*分钟")
_HEADER = re.compile(r"(?:\(分钟\)|(?:时长|耗时|用时|间隔|历时|时限|时差)\(分\))$")
_EXCLUDE = re.compile(
    r"隔日|次日|翌日|前一日|上一日|第二天|跨[日夜天]|通宵|次晨|时区|夏令时|UTC|GMT|当地时间|[昨明后前][日天]|今早|昨晚|明早",
    re.IGNORECASE,
)
_BOUND = re.compile(
    r"(?:[<>≤≥±~～+\-]|[<>]=|约|大约|至少|至多|最多|最少|超过|不足|低于|高于|"
    r"[0-9](?:至|到|小时|时|[:,]))$"
)
_NON_CLOCK = re.compile(r"比[例分]|配比|比值|时长|耗时|用时|历时|间隔")
_DATE = re.compile(
    r"(?<![0-9])(?:([0-9]{4})[-./年]|(?=[0-9]{1,2}月))"
    r"([0-9]{1,2})[-./月]([0-9]{1,2})日?(?![0-9])"
)


def _minutes(value):
    h, m = map(int, value.split(":"))
    if h > 23 or m > 59:
        raise ValueError
    return h * 60 + m


def _day(text):
    """One civil date per citation. A partial date cannot supply a year."""
    if re.search(r"\d{1,2}[日号]", _DATE.sub("", text)):
        raise ValueError
    days = set()
    for year, month, day in _DATE.findall(text):
        value = date(int(year or 2000), int(month), int(day))
        days.add((year, value.month, value.day))
    if len(days) > 1:
        raise ValueError
    return next(iter(days), None)


def _facts(passages):
    clocks = defaultdict(Counter)
    minutes = Counter()
    for source, body in enumerate(passages):
        day = _day(body)
        same_day = bool(re.search(r"同日|同一天|当天", body))
        header = []
        for line_no, line in enumerate(body.splitlines()):
            cells = [c.strip() for c in line.split("|")]
            if not header and (len(cells) > 1 or _HEADER.search(line)):
                header = cells
            for i, cell in enumerate(cells):
                label = header[i] if len(cells) == len(header) else ""
                if cell.count("=") == 1 and not re.search(r"[<>]=", cell):
                    label, cell = (s.strip() for s in cell.split("=", 1))
                if _HEADER.search(label) and re.fullmatch(r"[0-9]{1,4}", cell):
                    minutes[int(cell)] += 1
                for m in _MINUTES.finditer(cell):
                    if not _BOUND.search(cell[: m.start()].rstrip()) and not re.match(
                        r"\s*(?:以[上下内]|[0-9]+秒|/)", cell[m.end() :]
                    ):
                        minutes[int(m[1])] += 1
                for m in _CLOCK.finditer(cell):
                    prefix = re.split(r"[，,。;；]", cell[: m.start()])[-1].rstrip()
                    if (
                        _NON_CLOCK.search(label)
                        or _NON_CLOCK.search(prefix)
                        or (_BOUND.search(prefix) and not _RANGE_START.search(prefix))
                    ):
                        continue
                    occurrences = clocks[_minutes(m[0])]
                    occurrences[("line", source, line_no)] += 1
                    if day:
                        occurrences[("day", day)] += 1
                    if same_day:
                        occurrences[("same_day", source)] += 1
    return clocks, minutes


def _valid(formula, clocks, minutes):
    start = _minutes(formula["start"])
    if start not in clocks:
        return False
    if formula["other"]:
        other = _minutes(formula["other"])
        shared = clocks[start] & clocks.get(other, Counter())
        located = any(
            count >= (2 if start == other else 1) for count in shared.values()
        )
        return located and start - other == int(formula["delta"])
    current = start
    used = Counter()
    for sign, count in _STEP.findall(formula["steps"]):
        amount = int(count)
        used[amount] += 1
        current += amount if sign == "+" else -amount
        if not 0 <= current < 24 * 60 or used[amount] > minutes[amount]:
            return False
    return current == _minutes(formula["end"])


def checked_times(text: str, cited: list[dict], *, results=None) -> str | None:
    """Check clock offsets and same-day differences, never combining clock digits."""
    body = text.translate(_WIDTH)
    if "=" not in body or not _CANDIDATE.search(body):
        return text
    try:
        passages = [row["text"].translate(_WIDTH) for row in cited]
        if any(_EXCLUDE.search(p) for p in [body, *passages]):
            return None
        _day("\n".join([body, *passages]))
        clocks, minutes = _facts(passages)
        position = 0
        parts = []
        pending = []
        scope = frozenset(row.get("id") for row in cited)
        while candidate := _CANDIDATE.search(body, position):
            start = candidate.start()
            if re.search(r"[A-Za-z0-9._*/×÷+-]$|[0-9]:$", body[:start].rstrip()):
                return None
            formula = _FORMULA.match(body, start)
            if not formula or not _valid(formula, clocks, minutes):
                return None
            if results is not None and formula["delta"] and scope and None not in scope:
                if len(pending) >= 12:
                    return None
                delta = parse_value(formula["delta"], ("result",), unit="分钟")
                pending.append((delta, scope))
            parts.append(text[position:start])
            position = formula.end()
        if results is not None:
            results.extend(pending)
        return "".join([*parts, text[position:]])
    except (KeyError, AttributeError, TypeError, ValueError):
        return None
