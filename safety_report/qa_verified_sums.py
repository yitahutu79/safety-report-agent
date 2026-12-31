"""Opt-in count-note binding for one explicit sum of named records.

Only augment the validation view. Both the equation checker and the ordinary
fact checker still run. No number supplied by the reader enters the evidence.
"""

import os
import re
from collections import Counter

from .qa_equation import _WIDTH, _equations
from .qa_execution_units import _COUNTS, column_units
from .qa_reader_table import render_table

_KEY = re.compile(r"[一-龥]{0,10}(?:单号|编号|编码|序号|代码|批号)")
_CODE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z]{1,8}[-_]?[0-9]{1,12}(?![A-Za-z0-9_-])")
_COUNT = re.compile(r"(?:0|[1-9][0-9]{0,11})")
_NON_COUNT = re.compile(
    r"限|不超|至少|至多|预计|估算|最多|最少|大约|日期|年月|序次|类型|级别|"
    r"每|单价|分值|百分|单位|比例|规格|合计|总计|总数|及以上|以下|[年月日]份|"
    r"耗时|用时|工时|单重|数量级|体重|时刻|期限|时差|天数|年数|月数|秒数"
)


def _matches(header, rows, prefix, amounts, unit, col):
    """Require distinct, explicit record-to-field pairs before the sum."""
    name = header[col]
    if not re.fullmatch("[一-龥]{2,18}", name) or _NON_COUNT.search(name):
        return False
    if name.endswith("数") and name[-2] in _COUNTS and name[-2] != unit:
        return False
    # A qualifier such as 其中 can be left out when restating the subtotal.
    core = name.removeprefix("其中")
    subtotal = re.split("[。；，！？\n]", prefix)[-1]
    if (
        len(core) < 2
        or not re.search(
            core + r"(?:总数|合计|总计|共计|数量|总量|总和|数)?(?:为|是|共|[:：])?$",
            subtotal,
        )
        or any(label in subtotal for label in header if label != name)
    ):
        return False
    ids = [i for i, label in enumerate(header) if _KEY.fullmatch(label)]
    if len(ids) != 1:
        return False
    records = {r[ids[0]]: r[col] for r in rows}
    if len(records) != len(rows) or not all(_CODE.fullmatch(key) for key in records):
        return False
    codes = list(_CODE.finditer(prefix))
    selected = {m[0] for m in codes}
    if (
        len(selected) != len(amounts)
        or not selected <= records.keys()
        or Counter(records[key] for key in selected) != Counter(amounts)
    ):
        return False
    seen = set()
    for i, m in enumerate(codes):
        clause = prefix[m.end() : codes[i + 1].start() if i + 1 < len(codes) else None]
        clause = re.split("[。；！？\n]", clause, maxsplit=1)[0]
        values = re.findall(
            r"(?:^|[，、\s])"
            + name
            + r"(?:为|是|[:：])?([0-9]+)"
            + unit
            + r"(?=[，、\s]|$)",
            clause,
        )
        if values:
            if values != [records[m[0]]] or m[0] in seen:
                return False
            seen.add(m[0])
    return seen == selected


def verified_sum_view(text, cited, known, view, notes):
    """Bind the exact, immediately preceding quantity declaration to one column.

    Refuse ambiguous tables, conflicting units, mixed operations and incomplete
    references. Keep the supporting declaration in the derived result's scope.
    """
    if os.getenv("ANSHE_QA_VERIFIED_SUMS") != "1":
        return view, notes
    body = text.translate(_WIDTH)
    if body.count("=") != 1 or "+" not in body:
        return view, notes
    try:
        ((tokens, _, end, result, run),) = _equations(body)
    except ValueError:
        return view, notes
    amounts = tokens[::2]
    if not (
        2 <= len(amounts) <= 12
        and tokens[1::2] == ["+"] * (len(amounts) - 1)
        and all(_COUNT.fullmatch(n) for n in amounts)
        and re.fullmatch(r"[0-9]{1,14}[一-龥]", result)
        and not body[end:].strip("。.!！ \n\t")
    ):
        return view, notes
    unit = result[-1]
    prefix = body[: run[0].start()].rstrip()
    matches = []
    for i, table in enumerate(cited):
        if table.get("kind") != "table" or render_table(table) == table["text"]:
            continue
        header, *rows = table["table_rows"]
        for col, (measure, note_id) in enumerate(column_units(table, known)):
            if (
                not note_id
                or note_id not in known
                or measure != unit
                or not _matches(header, rows, prefix, amounts, unit, col)
            ):
                continue
            note = known[note_id]
            if (
                not table.get("sha256")
                or note.get("sha256") != table["sha256"]
                or note.get("raw_text", note["text"]) != note["text"]
                or not re.search(
                    r"数量单位(?:均|都)?(?:为|是|[:：])" + unit + r"[。；]?\s*$",
                    note["text"],
                )
                or re.search(
                    "失效|取消|作废|变更|无效|更正|不再|并非|不是|假设|示例|另以|另作|另有|另行|分列|按列",
                    note["text"],
                )
            ):
                continue
            matches.append((i, col, note))
    if len(matches) != 1:
        return view, notes
    i, col, note = matches[0]
    cells = [
        [x.strip() for x in line.split("|")] for line in view[i]["text"].splitlines()
    ]
    for row in cells[1:]:
        if not _COUNT.fullmatch(row[col]):
            return view, notes
        row[col] += unit
    updated = list(view)
    updated[i] = {**view[i], "text": "\n".join(" | ".join(row) for row in cells)}
    if note["id"] not in {r["id"] for r in view}:
        # Only the unit is evidence. Other numbers in this note are not operands.
        updated.append({**note, "text": ""})
        if note["id"] not in {r["id"] for r in notes}:
            notes = [*notes, note]
    return updated, notes
