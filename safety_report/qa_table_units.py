"""Build validation-only table views from explicit headings and local unit notes."""

import re
import unicodedata

from .qa_math import _UNITS, column_unit

_LABEL = re.compile(r"(?:\((?:单位[: ]*)?([^()]+)\)|/([^()]+))$")
_ID = re.compile(
    r"号|编码|代码|日期|时间|序列|序数|索引|等级|次序|批次|地址|电话|比例|百分|率|价格|金额|费用|单价|时长|温度|面积|体积|重量|质量|规格|尺寸|长度"
)
_NOTE = re.compile(
    r"(?:^|[。，；])\s*(?:下表|本表)(?:各项|各栏|均)?(?:按([人件台次套箱个])数统计|(?:的)?(?:计量)?单位(?:均)?(?:为|[:：])([人件台次套箱个]))(?=\s*[，。；]|$)"
)


def _header_unit(raw):
    name = unicodedata.normalize("NFKC", raw.strip())
    if m := _LABEL.search(name):
        unit = m[1] or m[2]
        if unit == "分" and re.search("时长|耗时|用时|间隔|历时|时限|时差", name):
            return "分钟"
        return unit if unit in _UNITS else ""
    if match := re.fullmatch(r"(?:每[一-龥]{1,4})?(分钟|小时|秒)数", name):
        return match[1]
    # A terminal duration unit can be part of a short heading. Exclude
    # rates, limits and clock components ("时间分钟", "每分钟", etc.).
    if (match := re.fullmatch(r"([一-龥]{2,8})(分钟|小时)", name)) and not re.search(
        r"每|单价|费|率|元|价格|时间|时刻|钟点|上限|下限|超过|不少于|不满|至少|至多|最多|最少|约为|第|前|后|编号|代码|序号",
        match[1],
    ):
        return match[2]
    return column_unit(name)


def _note(table, known):
    # Only an immediately preceding note, optionally separated by a short
    # caption. A new table, heading, or revision ends the search.
    pos = int(table["locator"][5:-1])
    previous = {
        row["locator"]: row
        for row in known.values()
        if all(
            row[k] == table[k] for k in ("document_id", "document_revision", "source")
        )
    }
    for i in range(pos - 1, pos - 3, -1):
        row = previous.get(f"body[{i}]")
        if not row or row.get("kind") != "paragraph" or row.get("offset"):
            break
        s = row["text"].strip()
        matches = _NOTE.findall(s)
        if len(matches) == 1 and not re.search(
            r"但|除外|另计|另按|不含|例外|另有|分别按|其中|另以", s
        ):
            return row, matches[0][0] or matches[0][1]
        if len(s) > 28 or re.search(r"[，。；！？：\d]", s) or row.get("level"):
            break
    return None, ""


def validation_rows(cited, known):
    """Return only temporary views, with any note used returned for citation."""
    result, notes = [], []
    for r in cited:
        if r.get("kind") != "table":
            result.append(r)
            continue
        rows = [
            [cell.strip() for cell in line.split("|")]
            for line in r["text"].splitlines()
        ]
        if (
            len(rows) < 2
            or len(rows[0]) < 2
            or any(len(row) != len(rows[0]) for row in rows)
        ):
            result.append(r)
            continue
        note, shared = _note(r, known)
        units = [_header_unit(cell) for cell in rows[0]]
        use_note = False
        for i, name in enumerate(rows[0]):
            if not name or not all(
                re.fullmatch(r"(?:0|[1-9]\d*)(?:\.\d+)?", v[i]) for v in rows[1:]
            ):
                continue
            unit = units[i]
            if not unit and shared and not (_ID.search(name) or _LABEL.search(name)):
                unit = shared
                use_note = True
            if unit:
                for row in rows[1:]:
                    row[i] += unit
        if use_note and note["id"] not in {s["id"] for s in cited + notes}:
            notes.append(note)
        result.append({**r, "text": "\n".join(" | ".join(row) for row in rows)})
    return result, notes
