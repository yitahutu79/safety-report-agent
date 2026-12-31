"""One-hop lookup by an explicitly linked business key in authorized Word tables."""

import re
from collections import defaultdict
from pathlib import Path

from .qa_followup import _eligible, _scope
from .qa_ranking import _normalize, _terms

_CODE = re.compile(r"(?<![a-z0-9_-])[a-z]{1,12}-[0-9]{2,10}(?![a-z0-9_-])")
_HEADER = re.compile(
    r"([一-龥A-Za-z0-9]{2,48}(?:公司|厂|中心|集团|事务所|分部|车间|学校|医院))\s+"
    r"[^。\n]{1,70}?\s+(20\d\d年\d{1,2}月\d{1,2}日)"
)
_KEY = re.compile(r"单号|场次|编号|编码|代码|档号|批号")
_GENERIC = {
    "日期",
    "时间",
    "名称",
    "编号",
    "是否",
    "记录",
    "地点",
    "具体",
    "多少",
    "什么",
}


def _unique_row(table, key):
    rows = table.get("table_rows")
    if (
        not rows
        or len(rows) < 2
        or table.get("kind") != "table"
        or table.get("table_group")
    ):
        return None
    head = rows[0]
    if (
        not 2 <= len(head) <= 24
        or len(set(head)) != len(head)
        or not all(head)
        or not _KEY.search(head[0])
        or any(len(row) != len(head) for row in rows[1:])
    ):
        return None
    found = [row for row in rows[1:] if _normalize(row[0]) == key]
    if len(found) == 1 and sum(len(v) for v in found[0] + head) < 240:
        return dict(zip(head, found[0]))
    return None


def linked_rows(question, pool, hits, limit, trace):
    """Join on whole cell values only. No fuzzy IDs, chaining or index expansion."""
    if (
        limit < 3
        or not hits
        or len(question) > 400
        or not re.search("分别|关联|对应|相关|哪|谁|多少|几|什么", question)
        or re.search(
            "《|[.]docx|仅|只看|只查|只按|只依据|不要|除外|不参考|不涉及",
            question,
            re.IGNORECASE,
        )
        or any(
            not _eligible(h)
            or h.get("qa_followup") not in (None, "clause")
            or h.get("qa_named_source")
            for h in hits
        )
    ):
        return hits
    if sum(bool(h.get("qa_followup")) for h in hits) > 1:
        return hits
    query = _normalize(question)
    codes = set(_CODE.findall(query))
    if len(codes) != 1:
        return hits
    code = codes.pop()
    paths = []
    for row in hits:
        source = _unique_row(row, code)
        if not source:
            continue
        for field, value in list(source.items())[1:]:
            value = _normalize(value)
            if value != code and _KEY.search(field) and _CODE.fullmatch(value):
                paths.append((row, field, value))
    if len(paths) != 1:
        return hits
    anchor, field, target = paths[0]
    # An administrative reporting run must independently identify its owner
    # and release date on both documents. Never join on a reused code alone.
    identity = defaultdict(set)
    versions = defaultdict(set)
    for item in pool:
        if (
            not _eligible(item)
            or not item.get("sha256")
            or item.get("corpus") != "project"
            or not item["source"].lower().endswith(".docx")
        ):
            continue
        scope = (*_scope(item), item["sha256"])
        versions[item["document_id"]].add(scope)
        if item.get("kind") == "paragraph" and re.fullmatch(
            r"body\[[0-3]\]", item["locator"]
        ):
            m = _HEADER.fullmatch(item["text"].strip())
            if m:
                identity[scope].add(m.groups())

    def stamp(h):
        key = (*_scope(h), h.get("sha256"))
        return identity.get(key, set()) if len(versions[key[0]]) == 1 else set()

    owner = stamp(anchor)
    if len(owner) != 1 or any(stamp(h) != owner for h in hits):
        return hits
    words = set(_terms(query)) - _GENERIC
    candidates = []
    for row in pool:
        if (
            not _eligible(row)
            or row.get("corpus") != "project"
            or row["document_id"] == anchor["document_id"]
            or stamp(row) != owner
            or Path(row["source"]).stem in question
            or re.search("作废|草案|样例|示例|旧版", row["source"])
        ):
            continue
        record = _unique_row(row, target)
        if not record:
            continue
        first, *fields = record.keys()
        base = first.removeprefix("原")
        if len(base) < 2 or not (field.endswith(base) or base.endswith(field)):
            continue
        matches = {
            term
            for label in fields
            for term in _terms(_normalize(label))
            if term in words
        }
        if matches:
            candidates.append((len(matches), row))
    if not candidates or len({r["document_id"] for _, r in candidates}) != 1:
        return hits
    candidates.sort(key=lambda t: t[0], reverse=True)
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        return hits
    child = candidates[0][1]
    remaining = [h for h in hits if h["id"] not in {anchor["id"], child["id"]}]
    trace["linked_table"] = True
    child = dict(
        child,
        qa_link_code=target,
        qa_followup="linked",
        qa_link_origin=anchor["id"],
        qa_link_from=code,
        qa_link_date=next(iter(owner))[1],
    )
    if (
        re.search("人数|多少人|几人", question)
        and "补课" in question
        and not any(h.get("qa_followup") for h in remaining)
    ):
        notes = [
            h
            for h in pool
            if _scope(h) == _scope(child)
            and h.get("sha256") == child["sha256"]
            and _eligible(h)
            and h.get("kind") == "paragraph"
            and len(h["text"]) <= 240
            and _UNIQUE_ATTENDANCE.search(h["text"])
        ]
        if len(notes) == 1:
            note = notes[0]
            child["qa_count_note"] = note["id"]
            remaining = [
                dict(note, qa_followup="count"),
                *[h for h in remaining if h["id"] != note["id"]],
            ]
    return [anchor, child, *remaining][: min(limit, 8)]


_UNIQUE_ATTENDANCE = re.compile(
    r"(?:^|[。，；])补课人员(?:均为|均是|全部为)(?:该场|本场)?当日缺席者[，,](?:每人只计一次|不重复计数)(?:[。；]|$)"
)


def attendance_support(question, verified, paragraph, known):
    """Return (verified, supporting note ID) for a registered attendance count."""
    ids = paragraph["evidence_ids"]
    if len(ids) != 1 or ids[0] not in known or "补课" not in question:
        return None, None
    row = known[ids[0]]
    key = row.get("qa_link_code")
    if (
        not key
        or not _CODE.fullmatch(key)
        or row.get("library") != "internal"
        or not _eligible(row)
    ):
        return None, None
    fields = _unique_row(row, key)
    if not fields or not all(k in fields for k in ("应到人数", "当日实到", "补课人数")):
        return None, None
    if row["text"] != " | ".join(f"{k}={v}" for k, v in fields.items()):
        return None, None
    vals = [fields[k] for k in ("应到人数", "当日实到", "补课人数")]
    if not all(re.fullmatch(r"(?:0|[1-9][0-9]{0,5})", v) for v in vals):
        return None, None
    expected, actual, late = map(int, vals)
    if expected <= 0 or actual + late > expected:
        return None, None
    prefix = re.escape(key) + r"的?"
    claim = _normalize(paragraph["text"])
    literal = re.fullmatch(
        prefix + r"(应到人数|当日实到|补课人数)(?:为|是|:|=)([0-9]{1,6})人?。?", claim
    )
    if literal:
        return fields[literal[1]] == literal[2], None
    note = known.get(row.get("qa_count_note"))
    if (
        not note
        or not _eligible(note)
        or _scope(note) != _scope(row)
        or note.get("kind") != "paragraph"
        or not row.get("sha256")
        or note.get("sha256") != row["sha256"]
        or not _UNIQUE_ATTENDANCE.search(note["text"])
        or re.search(
            "例外|作废|更正|并非|示例|假设|不适用|另行|除外|取消", note["text"]
        )
    ):
        return None, None
    # Both prior operands must be separately verified in this same row.
    facts = [_normalize(v["text"]) for v in verified if v["evidence_ids"] == ids]
    if len(facts) != 2 or not all(
        any(
            re.fullmatch(prefix + k + r"(?:为|是|:|=)" + v + r"人?。?", f)
            for f in facts
        )
        for k, v in zip(("应到人数", "当日实到"), vals[:2])
    ):
        return None, None
    total = re.fullmatch(
        prefix
        + r"补课人数(?:为|是|:|=)?([0-9]{1,6})人?,(?:合计|共计)(?:为|是)?([0-9]{1,6})人?,(?:人数)?(已齐|已到齐|到齐|未齐|未到齐)。?",
        claim,
    )
    if not total:
        return None, None
    return (
        int(total[1]) == late
        and int(total[2]) == actual + late
        and (total[3] in ("已齐", "已到齐", "到齐")) == (actual + late == expected)
    ), note["id"]
