"""Whole small Word tables for the ordinary reader after structured lookup declines."""

import os
import re
from collections import defaultdict
from itertools import combinations
from pathlib import Path

from .qa_followup import _eligible
from .qa_intent import supported
from .qa_plan_rows import (
    _PROJECT,
    _RESTRICT,
    _UNSAFE,
    MAX_SCAN,
    _key_type,
    _ownership,
    _records,
    _valid_fields,
    compatible,
    norm,
)
from .qa_plan_rows import enabled as planner_enabled

_BUDGET = 1760
_DATE = re.compile(r"^20\d\d年\d{1,2}月\d{1,2}日")
# Require the same explicit publisher AND project line across files.
_OWNER = re.compile(
    r"^[一-龥a-z0-9]{2,48}(?:公司|中心|集团|学校|医院|事务所|厂|馆|院|局)\s+"
)


def enabled():
    """A longer context can regress reader accuracy, even with higher recall."""
    return os.getenv("ANSHE_QA_LINKED_EVIDENCE", "0") == "1" and planner_enabled()


class LinkedEvidence(list):
    """Trusted in-memory input, not a flag from an indexed document."""

    def __init__(self, query, rows):
        super().__init__(rows)
        self.query = query

    def readable(self, store, user):
        return all(
            store.source_available(user, did, rev)
            and store.can_read_text(user, store.document(did))
            for did, rev in {(r["document_id"], r["document_revision"]) for r in self}
        )


def _connected(tables):
    links = defaultdict(set)
    for a, b in combinations(tables, 2):
        if any(
            compatible(x, y)
            for code in tables[a].keys() & tables[b].keys()
            for x in tables[a][code]
            for y in tables[b][code]
        ):
            links[a].add(b)
            links[b].add(a)
    seen = set()
    pending = {next(iter(tables))}
    while pending:
        item = pending.pop()
        seen.add(item)
        pending.update(links[item] - seen)
    return len(seen) == len(tables)


def linked_evidence(query, pool, hits, limit):
    """Return None on any ambiguity, budget overflow or conflicting primary route."""
    if (
        not enabled()
        or not hits
        or len(pool) > MAX_SCAN
        or len(query) > 500
        or not supported(query)
        or _RESTRICT.search(query)
        or query.startswith(("归纳以下", "解释以下", "编制以下"))
        or any(
            not _eligible(h) or h.get("qa_named_source") or h.get("qa_followup")
            for h in hits
        )
    ):
        return None
    documents = defaultdict(list)
    for r in pool:
        documents[r.get("document_id")].append(r)
    first = hits[0]["document_id"]
    target = _ownership(documents[first]) if first in documents else None
    if not target or target[0] != "project":
        return None
    groups = {k: rs for k, rs in documents.items() if _ownership(rs) == target}
    if not 2 <= len(groups) <= 4 or not all(h["document_id"] in groups for h in hits):
        return None

    tables = {}
    headings = set()
    required = []
    optional = []
    originals = {}
    question = norm(query)
    for did, rows in groups.items():
        if (
            not did
            or len(rows) > 10
            or len(
                {
                    (r.get("source"), r.get("document_revision"), r.get("sha256"))
                    for r in rows
                }
            )
            != 1
        ):
            return None
        if any(
            not _eligible(r)
            or not r.get("id")
            or not r.get("sha256")
            or r.get("corpus") != "project"
            or r.get("offset")
            or r["kind"] not in ("paragraph", "table")
            for r in rows
        ):
            return None
        source = rows[0]["source"]
        if (
            not source.lower().endswith(".docx")
            or _UNSAFE.search(source)
            or norm(Path(source).stem) in question
        ):
            return None
        if len({r["locator"] for r in rows}) != len(rows):
            return None
        rows = sorted(rows, key=lambda r: int(r["locator"][5:-1]))
        if sum(r["kind"] == "table" for r in rows) != 1:
            return None
        table = next(r for r in rows if r["kind"] == "table")
        if len(table["text"]) > _BUDGET:
            return None
        records = list(_records([table], target))
        if not records or not all(_valid_fields(rec.fields) for rec in records):
            return None
        keys = defaultdict(set)
        for rec in records:
            for name, code in rec.identifiers():
                if _key_type(name):
                    keys[code].add(name)
        tables[did] = keys
        before = rows[: rows.index(table)]
        titles = [
            norm(r["text"])
            for r in before
            if _PROJECT.search(norm(r["text"])) and _OWNER.match(norm(r["text"]))
        ]
        dates = [m[0] for r in before if (m := _DATE.match(norm(r["text"])))]
        if len(titles) != 1 or len(dates) > 1:
            return None
        headings.add((titles[0], tuple(dates)))
        for r in rows:
            if r["id"] in originals:
                return None
            originals[r["id"]] = r
            text = norm(r["text"])
            # Preserve all tables and prose. Only short, redundant document
            # headings are optional, never a matched date, condition or value.
            title = text == titles[0] or text in norm(source) or _DATE.match(text)
            if (
                r in before
                and title
                and len(text) <= 100
                and not re.search(
                    r"\d|不|仅|应当|除外|必须|不得|条件|若|如果|限制|只限",
                    _PROJECT.sub("", _DATE.sub("", text)),
                )
                and not any(text[i : i + 4] in question for i in range(len(text) - 3))
                and not any(
                    x in question
                    for x in re.findall(
                        r"\d{4}年\d{1,2}月\d{1,2}日|[a-z]+[0-9_-]+", text
                    )
                )
            ):
                optional.append(r)
            else:
                required.append(r)
    if len(headings) != 1 or not _connected(tables):
        return None
    if any(
        any(
            originals.get(h["id"], {}).get(k) != h.get(k)
            for k in (
                "document_id",
                "document_revision",
                "sha256",
                "source",
                "text",
                "locator",
            )
        )
        for h in hits
    ):
        return None
    cap = min(limit, 8)

    def cost(r):
        return len(r["text"]) + len(r["source"]) + 32

    remaining = _BUDGET - sum(map(cost, required))
    if len(required) > cap or remaining < 0:
        return None
    order = {h["id"]: i for i, h in enumerate(hits)}

    def priority(r):
        return order.get(r["id"], len(hits))

    for row in sorted(optional, key=priority):
        if len(required) < cap and cost(row) <= remaining:
            required.append(row)
            remaining -= cost(row)
    return LinkedEvidence(query, sorted(required, key=priority))
