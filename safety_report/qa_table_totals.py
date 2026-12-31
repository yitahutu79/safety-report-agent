"""Optional exact counts for complete, authorized Docling workbook revisions.

Call seal_count_scope on the complete parsed workbook at ingestion. Call
count_answer only after permissions, qa_context and apply_docling_context,
before any filtering, retrieval or truncation. A miss always delegates to QA.
"""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from .enterprise_structure import _SHEET, _cells

_UNITS = "台套件个辆架座只把组支部"
# Full-match the request. A suffix like "仅在用的" must not be discarded.
_QUESTION = re.compile(
    r"(?:请问|请说明)?(?:(?P<book>[\w-]{2,30})(?:中|里))?"
    r"(?P<owner>[\w（）()–-]{2,48}?)(?:的|(?:这边)?[，,](?P<book2>[\w-]{2,30})把)"
    r"(?P<family>[\u4e00-\u9fff]{2,16}?)(?:分为|分成|有|包括)"
    r"(?:哪几种|哪几类|哪些类型|哪些种类|哪些类别|几种|几类)[，,？?。]?"
    r"(?:各|各自|分别|每类|每种)(?:有|是)?(?:几|多少)"
    rf"(?P<unit>[{_UNITS}])[，,？?。]?(?:这几类|这几种|它们)?"
    r"(?:合起来|加起来|合计|共计|总共|一共|总计)(?:有|是)?(?:多少|几)(?P=unit)[？?。]?"
)
_NAME = {"设备名称", "物资名称", "名称", "品名", "类别", "设备类型", "类型", "种类"}
_QUANTITY = re.compile(rf"(?:数量(?:[（(]([{_UNITS}])[）)])?|([{_UNITS}])数)")
_SUMMARY = re.compile(
    r"含|其中|包括|小计|合计|总计|共计|总数|汇总|另计|备用|停用|报废|不含|其他|其它"
)


def _raw(row):
    return row.get("raw_text", row["text"])


def _manifest(rows):
    # Parser-local IDs are replaced when the store grants a revision.
    canonical = [
        (r["locator"], r["sheet_index"], r["sheet_name"], _raw(r), r.get("docling"))
        for r in sorted(rows, key=lambda item: item["locator"])
    ]
    return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()


def seal_count_scope(chunks):
    """Stamp one full workbook before storage, without modifying its source rows."""
    rows = list(chunks)
    if not rows or not all(
        _SHEET.fullmatch(r.get("locator", ""))
        and r.get("sheet_index")
        and r.get("sheet_name")
        for r in rows
    ):
        return rows
    seal = _manifest(rows)
    return [dict(r, count_scope=seal) for r in rows]


def _read(row):
    """Reject noncanonical, duplicate or misplaced cell addresses."""
    num = _SHEET.fullmatch(row["locator"])[2]
    raw = _raw(row)
    cells = _cells({"text": raw})
    if raw != " | ".join(f"{k}{num}={v}" for k, v in cells.items()):
        raise ValueError("表格列地址未能核实")
    return cells


def _owner_matches(who, title, named_book):
    company = re.sub(r"（截至到?\d{4}[/.-]\d{1,2}[/.-]\d{1,2}）$", "", title)
    if company == who:
        return True
    # A short suffix additionally requires the exact workbook name.
    return bool(named_book and len(who) >= 4 and company.endswith(who + "有限公司"))


def _region(row, sheet, cols, region, query):
    if "title" not in region or "group" in region:
        return None
    headers = region["headers"]
    if len(headers) not in (2, 3) or len({n for n, _ in headers.values()}) != 1:
        return None
    title_num, title_col = region["title"]
    header_num = next(iter(headers.values()))[0]
    title_row, header_row = sheet[title_num], sheet[header_num]
    title = _read(title_row)[title_col]
    if not _owner_matches(query["owner"], title, query["book"] or query["book2"]):
        return None
    raw_header = _read(header_row)
    expected = {title_row["locator"], header_row["locator"]}
    if not expected <= set(row.get("docling_header_locators", [])):
        return None
    fields = {}
    for key, (_, col) in headers.items():
        field = raw_header[col]
        if (
            key != col
            or field in fields
            or row["sheet_headers"][key] != f"{title} / {field}"
        ):
            return None
        fields[field] = key
    names = fields.keys() & _NAME
    counts = [m for field in fields if (m := _QUANTITY.fullmatch(field))]
    if len(names) != 1 or len(counts) != 1 or len(fields) != 2 + ("单位" in fields):
        return None
    name_col = fields[next(iter(names))]
    name = cols[name_col]
    if not name.endswith(query["family"]):
        return None
    count = counts[0]
    number = re.fullmatch(rf"(0|[1-9]\d{{0,8}})([{_UNITS}])?", cols[fields[count[0]]])
    if not number:
        return None
    units = {count[1], count[2], number[2]} - {None}
    if "单位" in fields:
        units.add(cols[fields["单位"]])
    if units != {query["unit"]}:
        return None
    identity = (
        region["table_ref"],
        title_row["id"],
        header_row["id"],
        tuple(sorted(fields.items())),
    )
    return identity, (title_row, header_row), name, int(number[1])


def _complete_group(scope, sheet, anchors):
    """A detached value, subtotal, blank category or second block is ambiguous."""
    table, _, _, fields = scope
    name_col = next(c for label, c in fields if label in _NAME)
    start = int(_SHEET.fullmatch(anchors[1]["locator"])[2]) + 1
    for num, row in sheet.items():
        if num < start:
            continue
        cells = _read(row)
        if not any(cells.get(col) for _, col in fields):
            continue
        if not all(cells.get(col) for _, col in fields) or _SUMMARY.search(
            cells[name_col]
        ):
            return False
        if not any(
            r["table_ref"] == table for r in row.get("docling", {}).get("regions", [])
        ):
            return False
    return True


def _count(query, rows, limit):
    from .enterprise_structure import qa_context
    from .qa_docling import _visible, apply_docling_context

    if not rows or any(
        r.get("library") != "internal"
        or r.get("corpus") == "approved_knowledge"
        or not r.get("document_id")
        or not r.get("document_revision")
        or not r.get("sha256")
        or not r.get("count_scope")
        or not _SHEET.fullmatch(r["locator"])
        for r in rows
    ):
        return None
    seal = _manifest(rows)
    if any(r["count_scope"] != seal for r in rows):
        return None
    # Verify the authorized view, including the rendered title and headers.
    native = []
    sheets = defaultdict(dict)
    for row in rows:
        match = _SHEET.fullmatch(row["locator"])
        sheet = sheets[match[1]]
        n = int(match[2])
        if n in sheet:
            return None
        sheet[n] = row
        original = dict(row, text=_raw(row))
        for key in ("raw_text", "sheet_headers", "docling_header_locators"):
            original.pop(key, None)
        native.append(original)
    context = apply_docling_context(qa_context(native))
    entries = []
    scope = None
    names = set()
    owners = set()
    for row, checked in zip(rows, context, strict=True):
        if any(
            row.get(k) != checked.get(k)
            for k in ("text", "sheet_headers", "docling_header_locators")
        ):
            return None
        current = sheets[_SHEET.fullmatch(row["locator"])[1]]
        for region in row.get("docling", {}).get("regions", []):
            if "title" in region:
                n, col = region["title"]
                title = _read(current[n])[col]
                if _owner_matches(
                    query["owner"], title, query["book"] or query["book2"]
                ):
                    owners.add((current[n]["id"], col))
        family = query["family"]
        if family not in _raw(row):
            continue
        if not _visible(row) or _raw(row).count(family) != 1:
            return None
        sheet = current
        cols = _read(row)
        hits = [
            hit
            for region in row["docling"].get("regions", [])
            if (hit := _region(row, sheet, cols, region, query))
        ]
        if len(hits) != 1:
            return None
        identity, anchors, name, value = hits[0]
        if scope is not None and identity != scope:
            return None
        if (
            name in names
            or name == family
            or _SUMMARY.search(name)
            or not re.fullmatch(r"[\w-]{3,32}", name)
        ):
            return None
        scope = identity
        names.add(name)
        entries.append((row, name, value))
    if len(owners) != 1 or len(entries) < 2 or len(entries) + 2 > limit:
        return None
    if not _complete_group(scope, sheet, anchors):
        return None
    sources = [*anchors, *(r for r, _, _ in entries)]
    ids = [s["id"] for s in sources]
    subject, unit = query["owner"], query["unit"]
    paragraphs = [
        {
            "text": f"{subject}的{name}有{value}{unit}。",
            "evidence_ids": [*ids[:2], row["id"]],
        }
        for row, name, value in entries
    ]
    total = sum(value for _, _, value in entries)
    paragraphs.append(
        {"text": f"表中以上{len(entries)}类合计{total}{unit}。", "evidence_ids": ids}
    )
    return {"paragraphs": paragraphs, "sources": sources, "missing": []}


def count_answer(question, chunks, limit):
    """Return an exact classification and total or delegate the whole question."""
    if not isinstance(limit, int) or limit < 4 or len(question) > 140:
        return None
    query = _QUESTION.fullmatch(question.strip())
    if not query or (query["book"] and query["book2"]):
        return None
    book = query["book"] or query["book2"]
    workbooks = defaultdict(dict)
    try:
        seen = {}
        for row in chunks:
            source = Path(row["source"])
            if source.suffix.lower() != ".xlsx" or (book and source.stem != book):
                continue
            uid = row["id"]
            if not uid or (uid in seen and seen[uid] != row):
                return None
            seen[uid] = row
            key = tuple(
                row.get(k)
                for k in ("document_id", "document_revision", "sha256", "source")
            )
            workbooks[key][uid] = row
        relevant = [
            list(group.values())
            for group in workbooks.values()
            if any(query["family"] in _raw(r) for r in group.values())
        ]
        return _count(query, relevant[0], limit) if len(relevant) == 1 else None
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        return None  # Incomplete or unsupported structures must fall through.
