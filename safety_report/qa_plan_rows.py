"""Compile a bounded set of cell references from the already authorized revisions.

Follow exact business keys, independently of the ranking cut-off. Do not hand
the full row index to the reader, to the UI or to the job store.
"""

import os
import re
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from pathlib import Path

from .qa_clock import Day, header_day, minute_question
from .qa_followup import _eligible
from .qa_intent import operations, supported
from .qa_links import _HEADER

MAX_ROWS = 8
MAX_HOPS = 3
MAX_CELLS = 48
MAX_SCAN = 16000
_CODE = re.compile(
    r"(?<![a-z0-9_-])(?=[a-z0-9_-]{3,32}(?![a-z0-9_-]))(?=[a-z0-9_-]*[0-9])(?=[a-z0-9_-]*[a-z])[a-z0-9]+(?:[-_][a-z0-9]+)*(?![a-z0-9_-])"
)
_KEY = re.compile(
    r"^(?:来源|关联的?|对应的?|所涉|所属|相关|引用的?)[一-龥]{1,12}(?:单|表|证|卡|记录)$|"
    r"(?:编号|编码|号码|单号|批号|代码|代号|档号|工号|场次|批次|序号|单据号|凭证号|流水号|标识|id|号|条码|批次码|工单|订单|合同|凭证|单据)$"
)
_LABEL = re.compile(
    r"(?:名称|简称|品名|物料|材料|品种|区域|项目|班组|部门|车间|设备|位置|地点|点位|站点)$"
)
_GROUP = re.compile(
    r"合计|总计|总共|累计|一共|分别|每[个笔批项次条张组]|各[有是为需多少自笔批项次条张组]"
)
_NOT_ENTITY = re.compile(
    r"状态|情况|说明|备注|原因|意见|结论|描述|日期|时间|电话|地址|类别|类型|标记"
)
_PROJECT = re.compile(
    r"(?:^|[\s,;|/·。])(?:项目|工程|业务|任务)(?:编号|号码|号|编码|代码|代号)\s*[:=]?\s*([a-z0-9][a-z0-9_-]{3,35})(?=$|[\s,;|/·。])"
)
_TITLE = re.compile(
    r"([一-龥a-z0-9]{2,48}(?:公司|厂|中心|集团|事务所|分部|车间|学校|医院))"
    r"[\s|·]+([一-龥a-z0-9-]{2,48}(?:项目|工程|计划|专项|合同))[\s|·]+"
    r"(?:项目编号\s*[:=]?\s*)?([a-z0-9_-]{3,32})(?:\s+20\d\d年\d{1,2}月)?"
)
_ORG = re.compile(
    r"(?:^|[\s,;|/·])(?:单位名称|所属单位|填报单位|公司名称|企业名称)(?:\s*[:=]\s*|\s+)([一-龥a-z0-9]{3,48})(?=$|[\s,;|/·])"
)
_PERIOD = re.compile(
    r"^(?:统计截止|统计截至|统计日期|制表日期|数据截至|报表日期|截至)\s*[:=]?\s*(20[0-9]{2}年[0-9]{1,2}月[0-9]{1,2}日)"
)
_UNSAFE = re.compile("已作废|已撤销|草案|旧版|模板|示例|样例|暂定|仅供参考")
_RESTRICT = re.compile(
    "《|[.](?:docx|xlsx)|只看|仅看|仅查|只查|仅按|只按|只用|仅用|仅凭|只凭|只依据|仅依据|仅根据|只根据|仅限|不参考|不涉及|不使用|不包括|不要|不含|排除|除外|忽略|禁止",
    re.IGNORECASE,
)


def enabled():
    from .qa_openrag import structured_review

    return structured_review() and os.getenv("ANSHE_QA_PLANNER", "0") == "1"


def norm(value):
    return (
        unicodedata.normalize("NFKC", value)
        .strip()
        .casefold()
        .replace("—", "-")
        .replace("–", "-")
    )


def _key_type(header):
    return re.sub(
        r"^(?:原|关联的?|对应的?|所涉|所属|相关|引用的?|来源)",
        "",
        re.sub(r"(?:编号|编码|号码|代码|号|id)$", "", norm(header)),
    )


def compatible(a, b):
    a, b = _key_type(a), _key_type(b)
    return (
        not a
        or not b
        or a == b
        or min(len(a), len(b)) >= 2
        and (a.endswith(b) or b.endswith(a))
    )


@dataclass(frozen=True)
class Record:
    uid: str
    index: int
    fields: tuple[tuple[str, str], ...]
    group: tuple
    stamp: str = ""
    period: str = ""
    anchors: tuple[str, ...] = ()
    clock_day: Day | None = None

    def identifiers(self):
        for key, value in self.fields:
            if _KEY.search(norm(key)) and _CODE.fullmatch(norm(value)):
                yield key, norm(value)


@dataclass(frozen=True)
class Step:
    row: Record
    via: str
    parent: int | None
    depth: int


class PlanRows(list):
    """Ordinary hits remain the unchanged fallback; the extra context is process-local."""

    def __init__(self, hits, query, steps, sources, trace):
        super().__init__(hits)
        self.query = query
        self.steps = tuple(steps)
        self.sources = sources
        self.trace = trace
        self.notes = {}


def _table_notes(steps, sources):
    """Attach at most one adjacent calculation note per original table."""
    nearby = defaultdict(list)
    for source in sources.values():
        if source.get("kind") == "paragraph" and _eligible(source):
            nearby[source["document_id"], source["locator"]].append(source)
    notes = {}
    for step in steps:
        table = sources[step.row.uid]
        if (
            step.row.uid in notes
            or table.get("kind") != "table"
            or not _eligible(table)
        ):
            continue
        pos = int(table["locator"][5:-1])
        candidates = nearby[table["document_id"], f"body[{pos + 1}]"]
        if len(candidates) != 1:
            continue
        note = candidates[0]
        text = note.get("text", "").strip()
        if not 3 <= len(text) <= 160 or _UNSAFE.search(text):
            continue
        if not re.search(
            "计入|计为|不计|不含|扣除|减去|剔除|包含|免于|不参加|另计|计算|合并|以.+为准",
            text,
        ):
            continue
        if any(
            note.get(k) != table.get(k)
            for k in ("document_revision", "sha256", "source")
        ):
            continue
        notes[step.row.uid] = note["id"]
    if sum(len(sources[uid]["text"]) for uid in notes.values()) > 480:
        return {}
    return notes


def _ownership(rows):
    project, org, period, titles = set(), set(), set(), set()
    register = set()
    for row in rows:
        if row.get("kind") != "paragraph" or not re.fullmatch(
            r"body\[[0-6]\]", row.get("locator", "")
        ):
            continue
        text = norm(row["text"])
        if _UNSAFE.search(text):
            return None
        # A four-column heading can carry the project identity without a
        # field label. Require all three independent keys and the same day.
        if row["locator"] == "body[0]" and _eligible(row):
            parts = [
                norm(part)
                for part in re.split(r"(?: {2,}|[　\t]+)", row["text"].strip())
            ]
            if (
                len(parts) == 4
                and _CODE.fullmatch(parts[2])
                and len(parts[2]) >= 5
                and all(
                    re.fullmatch("[一-龥a-z0-9-]{3,48}", parts[i]) for i in (0, 1, 3)
                )
            ):
                register.add(tuple(parts[:3]))
        project.update(_PROJECT.findall(text))
        org.update(_ORG.findall(text))
        if (title := _TITLE.fullmatch(text)) and _CODE.fullmatch(title[3]):
            org.add(title[1])
            titles.add(title[2])
            project.add(title[3])
        if match := _HEADER.fullmatch(text):
            org.add(match[1])
            period.add(match[2])
    if len(titles) > 1 or len(project) > 1 or len(org) > 1 or len(period) > 1:
        return None
    if project:
        return ("project", *project, *org, *titles)
    if org and period:
        return ("dated", *org, *period)
    if len(register) == 1 and not org and not period and (day := header_day(rows)):
        heading = next(h for h in rows if h["id"] == day.source)
        if all(
            _eligible(h) and int(h["locator"][5:-1]) > int(heading["locator"][5:-1])
            for h in rows
            if h.get("kind") == "table"
        ):
            return ("register", *next(iter(register)), day.value, day.basis)
    return ("document", rows[0]["document_id"])


def _valid_fields(fields):
    return (
        2 <= len(fields) <= 24
        and len({norm(k) for k, _ in fields}) == len(fields)
        and all(
            bool(norm(k))
            and len(k) <= 48
            and len(v) <= 110
            and not re.search(r"[|\r\n\x00]", k + v)
            and not v.lstrip().startswith("=")
            for k, v in fields
        )
    )


def _records(rows, group):
    for h in rows:
        if (
            h.get("kind") == "table"
            and _eligible(h)
            and h["source"].lower().endswith(".docx")
        ):
            matrix = h.get("table_rows")
            if (
                not isinstance(matrix, (tuple, list))
                or len(matrix) < 2
                or h.get("table_group")
                or h.get("offset")
            ):
                continue
            if not all(isinstance(r, (tuple, list)) for r in matrix):
                continue
            if any(
                len(r) != len(matrix[0]) or not all(isinstance(v, str) for v in r)
                for r in matrix
            ):
                continue
            raw = "\n".join(" | ".join(r) for r in matrix)
            if h.get("raw_text", raw) != raw or h["text"] != "\n".join(
                filter(None, (h.get("table_caption"), raw))
            ):
                continue
            for n, row in enumerate(matrix[1:], 1):
                fields = tuple(zip(matrix[0], row))
                yield Record(h["id"], n, fields, group)
        elif h.get("sheet_headers") and h["source"].lower().endswith(".xlsx"):
            from .qa_plan_sheet import sheet_fields

            fields = sheet_fields(h)
            if fields and _valid_fields(fields):
                yield Record(h["id"], 0, fields, group)


def _index(pool, label_query="", *, clocks=False):
    docs = defaultdict(list)
    by_id = {}
    for row in pool:
        if (
            row.get("library") != "internal"
            or row.get("corpus") != "project"
            or row.get("article_label")
        ):
            continue
        uid = row.get("id")
        if not uid or uid in by_id:
            return None
        by_id[uid] = row
        docs[row.get("document_id")].append(row)
    by_key = defaultdict(list)
    size = 0
    composite = defaultdict(list)
    natural = defaultdict(list)
    for did, rows in docs.items():
        identities = {
            (x.get("document_revision"), x.get("sha256"), x.get("source")) for x in rows
        }
        if not did or len(identities) != 1 or not all(next(iter(identities))):
            return None
        if _UNSAFE.search(rows[0]["source"]):
            continue
        group = _ownership(rows)
        if not group:
            continue
        stamp = ""
        period = ""
        periods = [
            (m[1], r["id"])
            for r in rows
            if r.get("kind") == "paragraph"
            and _eligible(r)
            and (m := _PERIOD.match(norm(r["text"])))
        ]
        if not periods and group[0] == "project":
            periods = [
                (m[1], r["id"])
                for r in rows
                if r.get("kind") == "paragraph"
                and _eligible(r)
                and re.fullmatch(r"body\[[0-6]\]", r["locator"])
                and _PROJECT.search(norm(r["text"]))
                and (m := re.search(r"(20[0-9]{2}年[0-9]{1,2}月)\s*$", norm(r["text"])))
            ]
        if group[0] == "dated" and all(p == group[2] for p, _ in periods):
            period = group[2]
            stamp = next(
                r["id"]
                for r in rows
                if r.get("kind") == "paragraph"
                and re.fullmatch(r"body\[[0-6]\]", r.get("locator", ""))
                and _HEADER.fullmatch(norm(r["text"]))
            )
        elif group[0] != "dated" and len({p for p, _ in periods}) == 1:
            period, stamp = periods[0]
        clock_day = header_day(rows) if clocks or group[0] == "register" else None
        for rec in _records(rows, group):
            if stamp or clock_day:
                rec = replace(rec, stamp=stamp, period=period, clock_day=clock_day)
            size += 1
            if size > MAX_SCAN:
                return None
            for header, code in rec.identifiers():
                by_key[code].append((header, rec))
            if label_query:
                names = [
                    (k, norm(v))
                    for k, v in rec.fields
                    if re.fullmatch("[一-龥]{2,20}", norm(v))
                    and norm(v) in label_query
                    and not _KEY.search(norm(k))
                ]
                if len(names) >= 2 and all(
                    sum(q in v for _, v in names) == 1 for _, q in names
                ):
                    # Keep all parts of a compound filter as proof, e.g. site AND variant.
                    header, value = names[0]
                    anchored = replace(rec, anchors=tuple(k for k, _ in names))
                    composite[value].append((header, anchored))
            for header, value in rec.fields if label_query else ():
                label = norm(value)
                if not (
                    3 <= len(label) <= 20
                    and label in label_query
                    and re.fullmatch("[一-龥]+", label)
                ):
                    continue
                if _LABEL.search(norm(header)):
                    by_key[label].append((header, rec))
                elif (
                    not _KEY.search(norm(header))
                    and not _NOT_ENTITY.search(header)
                    and label not in norm(header)
                    and any(rec.identifiers())
                ):
                    # A complete, short textual value may identify a record even
                    # when a new project uses an unfamiliar column heading.
                    natural[label].append((header, rec))
    if not composite and not any(not _CODE.fullmatch(k) for k in by_key):
        for label, records in natural.items():
            if not any(label != other and label in other for other in natural):
                by_key[label] = records
    for key, matches in composite.items():
        owners = {m.uid for _, m in matches}
        if key in by_key and any(row.uid not in owners for _, row in by_key[key]):
            return None
        by_key[key] = matches
    return by_key, by_id


def _group_anchor(query, records):
    """Allow a repeated name only for an explicitly plural, complete group."""
    if not _GROUP.search(query) or len(records) > MAX_ROWS:
        return False
    if len({(header, row.uid) for header, row in records}) != 1:
        return False
    # The first column must identify each record. _matches additionally
    # checks key uniqueness against the whole source, not just this group.
    codes = []
    for _, record in records:
        if not _valid_fields(record.fields):
            return False
        id_label, value = record.fields[0]
        if (id_label, norm(value)) not in set(record.identifiers()):
            return False
        codes.append(norm(value))
    return len(codes) == len(set(codes))


def _matches(items, seen, by_key):
    """An extra unique key can identify children of a one-to-many relationship.

    When traversing *up* from one child do not switch to its siblings. Require
    distinct physical rows with a second, independently unique key in the same
    table; duplicated files, repeated records and value conflicts remain unsafe.
    """
    roles = defaultdict(list)
    for i, (name, record) in enumerate(items):
        if not _valid_fields(record.fields) or any(
            not compatible(name, other) for other, _ in items[:i]
        ):
            return None
        roles[frozenset(norm(k) for k, _ in record.fields)].append((name, record))
    retained = []
    for records in roles.values():
        if len(records) > 1:
            if (
                len({row.uid for _, row in records}) != 1
                or len({name for name, _ in records}) != 1
            ):
                return None
            unique_keys = None
            for label, row in records:
                other = {
                    header
                    for header, code in row.identifiers()
                    if header != label
                    and sum(r.uid == row.uid and k == header for k, r in by_key[code])
                    == 1
                }
                unique_keys = other if unique_keys is None else other & unique_keys
            if not unique_keys:
                return None
            if any((r.uid, r.index) in seen for _, r in records):
                continue
        retained.extend(records)
    return retained


def attach(query, pool, hits, limit, trace, *, entity_titles=False):
    """Plan only within a unique authorization and project scope, or leave hits alone."""
    if (
        not enabled()
        or not hits
        or len(query) > 500
        or _RESTRICT.search(query.replace("《", "") if entity_titles else query)
        or not supported(query)
        or len(pool) > MAX_SCAN
        or any(
            h.get("library") != "internal"
            or h.get("article_label")
            or h.get("locator", "").startswith(("video[", "CAD/"))
            or h.get("qa_named_source")
            or h.get("qa_datasheet")
            or h.get("qa_transport")
            or h.get("qa_followup") in ("event", "period")
            for h in hits
        )
    ):
        return hits
    keys = list(dict.fromkeys(_CODE.findall(norm(query))))
    if len(keys) > 4 or not keys and not re.search("[一-龥]{3}", query):
        return hits

    def decline(reason):
        trace["planner"] = {"status": reason}
        return hits

    indexed = _index(pool, "" if keys else norm(query), clocks=minute_question(query))
    if not indexed:
        return decline("index_unavailable")
    by_key, sources = indexed
    if not keys:
        keys = [k for k in by_key if not _CODE.fullmatch(k)]
        if not 1 <= len(keys) <= 4:
            return hits
        if any(len(by_key[k]) != 1 for k in keys) and (
            len(keys) != 1 or not _group_anchor(query, by_key[keys[0]])
        ):
            return hits
    groups = {rec.group for key in keys for _, rec in by_key.get(key, ())}
    if len(groups) != 1 or any(not by_key.get(key) for key in keys):
        return decline("ambiguous_scope")
    group = groups.pop()
    if any(
        Path(h["source"]).stem in query
        for h in sources.values()
        if len(Path(h["source"]).stem) >= 3
    ):
        return decline("explicit_file")
    steps = []
    seen = set()
    queue = deque((key, "", None, 0) for key in keys)
    expanded = set()
    budget = 0
    while queue:
        key, source_label, parent, depth = queue.popleft()
        if key in expanded:
            continue
        expanded.add(key)
        matches = [
            (name, rec)
            for name, rec in by_key[key]
            if rec.group == group and compatible(name, source_label)
        ]
        if len(matches) > MAX_ROWS:
            return decline("traversal_limit")
        matches = _matches(matches, seen, by_key)
        if matches is None:
            return decline("nonunique_key")
        for _, record in matches:
            if (record.uid, record.index) in seen:
                continue
            if depth > MAX_HOPS or len(steps) >= min(MAX_ROWS, limit):
                return decline("traversal_limit")
            budget += len(record.fields)
            if budget > MAX_CELLS:
                return decline("cell_limit")
            seen.add((record.uid, record.index))
            index = len(steps)
            steps.append(Step(record, key, parent, depth))
            for label, secondary in record.identifiers():
                if secondary in by_key and secondary not in expanded:
                    queue.append((secondary, label, index, depth + 1))
    if not steps or (len(steps) == 1 and not operations(query)):
        return hits
    if len(steps) == 1 and any(
        norm(k).split("(")[0] in norm(query) and operations(k) == operations(query)
        for k, _ in steps[0].row.fields
    ):
        return hits
    if "原因" in query and not any("原因" in k for s in steps for k, _ in s.row.fields):
        return hits
    selected = {s.row.uid: sources[s.row.uid] for s in steps}
    for s in steps:
        if day := s.row.clock_day:
            selected[day.source] = sources[day.source]
        if s.row.group[0] == "register":
            if not day or not day.agrees_with(query):
                return decline("ambiguous_scope")
            source = sources[s.row.uid]
            selected.update(
                (uid, h)
                for uid, h in sources.items()
                if h["document_id"] == source["document_id"]
                and h.get("locator") == "body[0]"
            )
    if "days" in operations(query):
        selected.update(
            (s.row.stamp, sources[s.row.stamp]) for s in steps if s.row.stamp
        )
    if sum(len(k) + len(v) for s in steps for k, v in s.row.fields) > 1900:
        return decline("context_limit")
    trace["planner"] = {
        "status": "prepared",
        "rows": len(steps),
        "hops": max(s.depth for s in steps),
        "cells": budget,
    }
    result = PlanRows(hits, query, steps, selected, trace["planner"])
    if set(operations(query)).intersection(
        {"sum", "subtract", "multiply", "divide", "percent"}
    ):
        result.notes = _table_notes(steps, sources)
        selected.update((uid, sources[uid]) for uid in result.notes.values())
        if result.notes:
            result.trace["table_notes"] = len(result.notes)
    return result
