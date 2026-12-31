"""Project fully specified row/column requests from visible, unambiguous table rows."""

import re


# Keep case, units and superscripts intact. In particular a serial number is
# not interchangeable with a substring, another year or a case-folded name.
def _compact(s):
    return re.sub(r"\s+", "", s).translate(str.maketrans("（），：？", "(),:?"))


_KEY = re.compile(
    r"(?:名称|编号|代码|物料|设备|设施|物资|品名|岗位|场所|建筑物|车间|仓库|单元|装置|型号|项目|材料|品种|产品|对象|区域|站点)$"
)
_UNIT = re.compile(
    r"(.{2,30}?)\((万元|元|吨|台|套|个|人|件|只|辆|座|米|毫米|分钟|小时|秒|℃|°C|%|k?W|k?V|MPa|kPa|Pa|kg|mg|g|t|mm|cm|m[²³23]?|L|min|h|s)(/(?:h|s|a|年|天|日|min))?\)"
)
_JOIN = r"(?:、|,|以及|和|与|及)"
# The entire question must reduce to an enumeration of subjects followed
# by fields. Any unparsed qualifier, additional fact or judgment aborts.
_REQUEST = re.compile(
    rf"(?:请)?(?:按表|根据表格|表格中|表中|表里)?[,]?(?:请)?(?:列出|列明|给出|写明|查询|核对|问)?"
    rf"@(?:{_JOIN}@){{0,5}}(?:分别|各自)?(?:对应)?(?:的)?[,]?"
    rf"%(?:{_JOIN}%){{0,5}}(?:分别|各自|各)?(?:为|是|有)?(?:多少|什么|哪些|怎样填写)?[?。]?"
)
_SKIP = re.compile(
    r"对比|比较|是否|相同|一样|差异|不同|合计|总计|计算|版本|最新|实测|实际|原因|判断|符合|推断|建议|解释|为何"
)
_EMPTY = {"", "/", "-", "—", "待定", "未填", "未知", "不详", "暂无", "待核实"}


def _heading(raw):
    match = _UNIT.fullmatch(_compact(raw))
    if not match:
        return _compact(raw), ""
    return match[1], match[2] + (match[3] or "")


def _visible(item, header, row, indices):
    """Bind every required pair to a single rendered line and original row."""
    pairs = [(_compact(k), _compact(v)) for k, v in zip(header, row)]
    required = {pairs[i] for i in indices}
    matches = 0
    for line in item["text"].splitlines():
        cells = [_compact(c).partition("=") for c in line.split("|")]
        if not all(eq for _, eq, _ in cells):
            continue
        shown = [(k, v) for k, _, v in cells]
        if pairs[indices[0]] not in shown:
            continue
        if len({k for k, _ in shown}) != len(shown) or not required <= set(
            shown
        ) <= set(pairs):
            return False
        matches += 1
    return matches == 1


def _render(label, unit, value):
    value = value.strip()
    if value in _EMPTY or len(value) > 60 or re.search(r"[。；;|\n=]", value):
        return None
    if unit:
        m = re.fullmatch(r"(?:约|[≤≥<>±])?[+-]?\d+(?:\.\d+)?(.*)", _compact(value))
        if not m or m[1] not in ("", unit):
            return None
        if not m[1]:
            value += unit
    return label + "为" + value


def matrix_lookup(question, known):
    """Answer a complete rectangle, never just the available subset."""
    q = _compact(question)
    if not q or len(q) > 240 or _SKIP.search(q) or re.search("[@%]", q):
        return None
    records = {}
    origins = set()
    for eid, item in known.items():
        table = item.get("table_rows")
        if not table:
            continue
        header = table[0]
        if any(not isinstance(s, str) for row in table for s in row):
            return None
        labels = [_heading(k) for k in header]
        for row in table[1:]:
            for index, (key, value) in enumerate(zip(header, row)):
                name = _compact(value)
                if not (
                    _KEY.search(_compact(key))
                    and 2 <= len(name) <= 48
                    and not name.isdigit()
                    and name in q
                ):
                    continue
                if (
                    name in records
                    or item.get("table_overflow")
                    or len(row) != len(header)
                    or not item.get("document_id")
                    or not item.get("document_revision")
                    or not item.get("text")
                    or not all(header)
                    or any(_compact(k) in {"单位", "计量单位"} for k in header)
                    or re.search(r"[。；;|\n=]", value)
                    or len({field for field, _ in labels}) != len(header)
                ):
                    return None
                origins.add(
                    (
                        item["document_id"],
                        item["document_revision"],
                        item.get("table_caption", ""),
                        tuple(header),
                        index,
                    )
                )
                records[name] = (eid, index, row)
    if not records or len(origins) != 1:
        return None
    _, _, _, header, key_index = origins.pop()
    labels = [_heading(k) for k in header]
    subject_pattern = re.compile(
        "|".join(re.escape(n) for n in sorted(records, key=len, reverse=True))
    )
    subjects = subject_pattern.findall(q)
    if len(set(subjects)) != len(subjects):
        return None
    skeleton = subject_pattern.sub("@", q)
    fields = []
    for i, (field, _) in sorted(enumerate(labels), key=lambda entry: -len(entry[1][0])):
        if i != key_index and len(field) >= 2 and field in skeleton:
            if skeleton.count(field) != 1:
                return None
            fields.append(i)
            skeleton = skeleton.replace(field, "%")
    if len(fields) * len(subjects) < 2 or not _REQUEST.fullmatch(skeleton):
        return None
    fields.sort(key=lambda i: q.index(labels[i][0]))
    paragraphs = []
    for name in subjects:
        eid, index, row = records[name]
        if not _visible(known[eid], header, row, [index, *fields]):
            return None
        values = [_render(*labels[i], row[i]) for i in fields]
        if not all(values):
            return None
        paragraphs.append(
            {
                "text": row[index].strip() + "的" + "，".join(values) + "。",
                "evidence_ids": [eid],
            }
        )
    return {"paragraphs": paragraphs, "missing": []}
