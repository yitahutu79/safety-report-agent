"""Derive dimensions only from an intact caption, header or same-row price basis."""

import re

from .qa_math import _MONEY, _QUANTITIES
from .qa_table_units import _ID, _header_unit

CLASSIFIERS = "把册卷板台套幅箱捆筐托盘床架间袋筒辆双副趟堂节场排本份批盆壶杯包盒箱束枝支封枚块条片颗粒根件张瓶桶页段篇首集"
_COUNTS = "".join(sorted({*CLASSIFIERS, *"次人项批组部户处岗"}))
_NOTE = re.compile(
    rf"(?:^|[。；])(?:下表|本表)(?:[^。；\n]{{1,44}}[，,])?(?:中|的|各栏)?"
    rf"(?:数量|计量)?单位(?:均|都)?(?:为|是|[:：])([{_COUNTS}])(?=[。；]|$)"
)
_CONFLICT = re.compile(
    "另计|除外|不含|但|除|例外|另按|分别|不包括|改为|不适用|仅限|部分|某列"
)
_LABEL = re.compile(rf"(?:（([{_COUNTS}])）|\(([{_COUNTS}])\)|/([{_COUNTS}]))$")
_PACKING = re.compile(
    rf"每[一-龥]{{1,3}}(?:满装|装|容纳|可装|包含)?([{_COUNTS}只个])数"
)


def count_note(table, known):
    """One preceding sentence, optionally separated by a short caption."""
    keys = ("document_id", "document_revision", "source")
    if not known or any(table.get(k) is None for k in keys):
        return None, ""
    pos = int(table["locator"][5:-1])
    for offset in (1, 2):
        matches = [
            x
            for x in known.values()
            if x.get("locator") == f"body[{pos - offset}]"
            and all(x.get(k) == table[k] for k in keys)
        ]
        if len(matches) != 1:
            break
        row = matches[0]
        if row.get("kind") != "paragraph" or row.get("offset"):
            break
        s = "".join(row["text"].split())
        if (m := _NOTE.search(s)) and s.count("单位") == 1 and not _CONFLICT.search(s):
            return row["id"], m[1]
        if not re.fullmatch("[一-龥]{2,24}", s) or "单位" in s or _CONFLICT.search(s):
            break
    return None, ""


def column_units(row, known):
    """Return (unit, note_id) per column. Never let a note override a header."""
    headers, *lines = row["table_rows"]
    note, shared = count_note(row, known)
    results = []
    for col, name in enumerate(headers):
        unit = _header_unit(name)
        if not unit and (m := _LABEL.search(name.strip())):
            unit = m[m.lastindex]
        if not unit and (m := _PACKING.fullmatch(name.strip())):
            unit = m[1]
        if (
            not unit
            and shared
            and not _ID.search(name)
            and not re.search(
                r"[（(/%％]|(?:率|价|费|年月|季度|分钟|小时|名次|排序|得分|序号|折扣|日期|金额|税额|单号|等级|标识|号码|排名)",
                name,
            )
            and all(
                re.fullmatch(r"(?:0|[1-9]\d*)", line[col].strip()) for line in lines
            )
        ):
            results.append((shared, note))
        else:
            results.append((unit, None))
    return results


def price_unit(name, unit, headers, cells):
    if unit not in _MONEY or "单价" not in name or "计价单位" not in headers:
        return unit
    basis = cells[headers.index("计价单位")].strip()
    if basis in _QUANTITIES or re.fullmatch(rf"[{_COUNTS}]", basis):
        return unit + "/" + basis
    return unit
