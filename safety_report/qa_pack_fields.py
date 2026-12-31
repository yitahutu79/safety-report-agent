"""Project exact counts from a scoped packing declaration or a single table row."""

import re

from .qa_execution_units import CLASSIFIERS

_PACK = "箱包盒袋捆筐"
_ITEM = CLASSIFIERS + "只个"
_NOTE = re.compile(
    rf"^(?:(?:[一-龥]{{0,6}}[库部组厂仓方司商站店])?按下表整([{_PACK}])(?:发货|配送|供货|交付|出库)|"
    rf"下表(?:均|全部)?(?:按)?整([{_PACK}])(?:发货|配送|供货|交付|出库))"
    rf"[，,]每([{_PACK}])装([1-9][0-9]{{0,7}})([{_ITEM}])(?=。|$)"
)
_SIZE = re.compile(
    rf"每([{_PACK}])(?:实装|装)(?:([{_ITEM}])数|数量[（(]([{_ITEM}])[）)])"
)
_EXCEPTION = re.compile(
    r"每[箱包盒袋捆筐]|另|但|除外|例外|其中|仅|不满|不足|尾[箱包盒袋捆筐]|"
    r"散装|混装|不适用|变更|改为|估计|预计|至多|至少|最多|上限|下限|容量|规格|"
    r"作废|取消|撤销|错误|不按|不再|修订|更正|无效|变为|调整为|例示|假设|示例"
)


def _declaration(table, known):
    keys = ("source", "document_id", "document_revision")
    if any(table.get(k) in (None, "") for k in keys):
        return
    previous = f"body[{int(table['locator'][5:-1]) - 1}]"
    notes = [
        r
        for r in known.values()
        if r.get("locator") == previous and all(r.get(k) == table[k] for k in keys)
    ]
    if len(notes) != 1:
        return
    note = notes[0]
    if (
        note.get("kind") != "paragraph"
        or note.get("offset")
        or note.get("raw_text", note["text"]) != note["text"]
    ):
        return
    text = note["text"]
    m = _NOTE.match(text)
    if (
        not m
        or (m[1] or m[2]) != m[3]
        or m[3] == m[5]
        or _EXCEPTION.search(text[m.end() :])
        or re.search("不|未|无|禁止|取消|改|例外|部分|仅|如果|假设|预计", m[0])
    ):
        return
    return m[3], int(m[4]), m[5], note["id"]


def projections(table, known, cells):
    """Yield (count handle, factor handle or None, total, unit, note ID).

    Never transfer a declaration to other tables or treat capacity as content.
    Require a unique count column and a positive integral, explicit factor.
    """
    header, *lines = table["table_rows"]
    sizes = [(name, _SIZE.fullmatch(name)) for name in header if "每" in name]
    scope = _declaration(table, known)
    if sizes:
        if len(sizes) != 1 or not sizes[0][1] or scope:
            return
        label, match = sizes[0]
        pack, unit = match[1], match[2] or match[3]
        if pack == unit:
            return
        note = None
    elif scope:
        pack, factor, unit, note = scope
    else:
        return
    names = [
        name
        for name in header
        if re.fullmatch(
            rf"(?:(?:计划量|发货量|交付量|出库量|数量|整{pack}数)[（(]{pack}[）)]|整{pack}数)",
            name,
        )
    ]
    if len(names) != 1 or sizes and not names[0].startswith("整"):
        return
    name = names[0]
    if any(_EXCEPTION.search(s) for s in header if not sizes or s != sizes[0][0]):
        return
    for i, line in enumerate(lines):
        if any(_EXCEPTION.search(s) for s in line):
            continue
        count = cells.get((i, name))
        if (
            not count
            or count[1].unit != pack
            or not re.fullmatch(r"0|[1-9][0-9]{0,14}", line[header.index(name)])
        ):
            continue
        rate = None
        if sizes:
            size = cells.get((i, label))
            if (
                not size
                or size[1].unit != unit
                or not re.fullmatch(r"[1-9][0-9]{0,7}", line[header.index(label)])
            ):
                continue
            rate, factor = size[0], int(size[1].value)
        yield count[0], rate, int(count[1].value) * factor, unit, note
