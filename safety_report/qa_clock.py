"""Minute differences between authenticated local civil times.

A bare clock never supplies a date. Obtain that date from the same record
or an unambiguous business-day heading in its approved revision. Do not
infer midnight rollover, time zones or working-time adjustments.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from .qa_followup import _eligible
from .qa_links import _HEADER as _DATED_TITLE
from .qa_math import Value, parse_value

_DATE = r"[0-9]{4}(?:年[0-9]{1,2}月[0-9]{1,2}日|[-./][0-9]{1,2}[-./][0-9]{1,2})"
_HEADER = re.compile(
    rf"^(?:(?:业务|工作|作业|值班|记录|生产|登记)?日期(?:为|是)?[：:\s]*)?({_DATE})(?=$|[\s，,。]|早班|中班|白班)"
)
_BASIS = re.compile(r"(?<![不未非禁])(?:按|使用|采用|均为|统一为)北京时间(?![+-])")
_DATE_LABEL = re.compile(r"(?:业务|工作|作业|值班|记录|生产|登记)?日期")
_AMBIGUOUS = re.compile(
    r"次日|翌日|第二天|跨日|跨夜|跨天|隔日|隔天|通宵|夜班|次晨|凌晨|时区|夏令时|UTC|GMT|当地时间|北京时间|工作时长|工作时间|扣除休息|扣除午休",
    re.IGNORECASE,
)
_TIME = re.compile(
    rf"(?:({_DATE})(?:T|[ \u3000]+|(?<=日)))?([0-9]{{1,2}})(?:[:：]([0-9]{{2}})|[时点]([0-9]{{1,2}})分)"
)
_DURATION_LABEL = re.compile(
    "工时(?!间|刻|点)|时长|持续|耗时|用时|历时|间隔|分钟数|小时数|用量|比值|比例|配比|比分|时区"
)
_CLOCK_LABEL = re.compile(
    r"时间|时刻|时点|时分|截止|开始|结束|时$|[（(]HH[:：]MM[）)]", re.IGNORECASE
)
_MINUTES = re.compile(r"分钟|相差几分|时差几分|间隔几分|多久")


def minute_question(question):
    return bool(_MINUTES.search(question)) and not _AMBIGUOUS.search(question)


@dataclass(frozen=True)
class Day:
    value: date
    source: str
    basis: str = ""

    def agrees_with(self, query):
        """Restrict registration ledgers to the requested business day."""
        try:
            return all(
                parse_value(value, (self.source,)).amount == self.value
                for value in re.findall(_DATE, query)
            )
        except ValueError:
            return False


def header_day(rows):
    """Accept standalone business dates only in early Word paragraphs."""
    candidates = []
    for row in rows:
        if row.get("kind") != "paragraph" or not _eligible(row):
            continue
        text = row["text"].strip()
        match = _HEADER.match(text)
        title = _DATED_TITLE.fullmatch(text)
        basis = "北京时间" if match and _BASIS.search(text) else ""
        if _AMBIGUOUS.search(_BASIS.sub("", text) if basis else text):
            return None
        if match or title:
            if not re.fullmatch(r"body\[[0-6]\]", row["locator"]):
                # A new date in the body may introduce a different section.
                return None
            if len(re.findall(_DATE, text)) != 1 or re.search(
                "打印|制表|导出|制发|汇总日期|统计截至|截至日期|编制日期|生成日期", text
            ):
                return None
            try:
                parsed = parse_value(
                    match[1] if match else title[2], (row["id"],)
                ).amount
            except ValueError:
                return None
            candidates.append(Day(parsed, row["id"], basis))
    if len({(d.value, d.basis) for d in candidates}) == 1:
        return candidates[0]
    return None


def looks_like_clock(cell):
    # An unpunctuated HHMM must never be passed to decimal subtraction.
    return bool(
        _TIME.fullmatch(cell.text.strip())
        or (
            _CLOCK_LABEL.search(cell.label)
            and not _DURATION_LABEL.search(cell.label)
            and re.fullmatch(r"[0-9]{3,4}", cell.text.strip())
        )
    )


def _instant(rows, cell):
    record = rows.steps[cell.step].row
    label = cell.label
    match = _TIME.fullmatch(cell.text.strip())
    if not match or _DURATION_LABEL.search(label) or not _CLOCK_LABEL.search(label):
        raise ValueError("时刻字段不明确")
    moment = time(int(match[2]), int(match[3] or match[4]))
    if any(_AMBIGUOUS.search(k + v) for k, v in record.fields):
        raise ValueError("无明确日界或时间基准的时刻")
    if match[1]:
        day = parse_value(match[1], (record.uid,)).amount
        return datetime.combine(day, moment), ()
    dates = [
        (k, v)
        for k, v in record.fields
        if "日期" in k or k.endswith(("年月日", "日子")) or re.fullmatch(_DATE, v)
    ]
    if dates:
        if (
            len(dates) != 1
            or not _DATE_LABEL.fullmatch(dates[0][0])
            or not re.fullmatch(_DATE, dates[0][1])
        ):
            raise ValueError("日期列不能唯一确定时刻所属日")
        day = parse_value(dates[0][1], (record.uid,)).amount
        if record.clock_day and day != record.clock_day.value:
            raise ValueError("日期列与抬头日期不一致")
        return datetime.combine(day, moment), ()
    stamp = record.clock_day
    if not stamp or stamp.source not in rows.sources:
        raise ValueError("时刻缺少日期依据")
    anchor = rows.sources[stamp.source]
    origin = rows.sources[record.uid]
    if not _eligible(origin) or int(anchor["locator"][5:-1]) >= int(
        origin["locator"][5:-1]
    ):
        raise ValueError("日期抬头必须位于记录之前")
    if any(
        anchor.get(k) != origin.get(k)
        for k in ("document_id", "document_revision", "sha256")
    ):
        raise ValueError("时刻依据与来源不一致")
    return datetime.combine(stamp.value, moment), (stamp.source,)


def difference(rows, cells, source_ids):
    """Render the chronological relation regardless of the reader's argument order."""
    if len(cells) != 2:
        raise ValueError("比较两个时刻需要两个字段")
    dates = [rows.steps[c.step].row.clock_day for c in cells]
    if len({day.basis if day else "" for day in dates}) != 1:
        raise ValueError("两个时刻的时间基准不一致")
    (left, lids), (right, rids) = (_instant(rows, c) for c in cells)
    minutes = (left - right) // timedelta(minutes=1)
    refs = tuple(dict.fromkeys((*source_ids, *lids, *rids)))
    result = Value(Decimal(minutes), "分钟", refs)

    def describe(cell, instant):
        return f"{cell.label}（{instant:%Y-%m-%d %H:%M}）"

    a, b = describe(cells[0], left), describe(cells[1], right)
    if minutes == 0:
        text = f"{a}与{b}相同，相差 0 分钟。"
    else:
        first, last = (b, a) if minutes > 0 else (a, b)
        text = f"{last}比{first}晚 {abs(minutes)} 分钟。"
    return result, {"text": text, "evidence_ids": list(refs)}
