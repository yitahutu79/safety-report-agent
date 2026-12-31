"""Pack whole Word blocks from an explicitly scoped, authorized project."""

from collections import Counter

from .qa_followup import _eligible, _scope
from .qa_plan_rows import _CODE, MAX_SCAN, norm
from .qa_ranking import _OMIT, _normalize, _terms


def _words(text):
    # Never score the prefix or the numeric part of a different identifier.
    return set(_terms(_OMIT.sub("|", _normalize(_CODE.sub("|", text)))))


def _links(row, codes, words):
    """Use matching lines, not every key from every record of a long table."""
    lines = norm(row["text"]).splitlines()
    exact = [line for line in lines if codes.intersection(_CODE.findall(line))]
    if exact:
        lines = exact
    elif len(lines) > 1 and not (row["kind"] == "table" and len(lines) == 2):
        counts = [len(words & _words(line)) for line in lines]
        best = max(counts)
        lines = [s for s, n in zip(lines, counts) if n == best and best]
    return {key for line in lines[:8] for key in _CODE.findall(line)[:8]}


def _blocks(pool):
    # The first window of a split table has offset zero too. Reject the entire
    # locator, including any window that happens to fit the remaining budget.
    positions = Counter((_scope(r), r.get("locator")) for r in pool)
    return {
        r["id"]: r
        for r in pool
        if _eligible(r)
        and r.get("kind") in ("paragraph", "table")
        and not (r.get("offset") or r.get("header_locator"))
        and positions[_scope(r), r["locator"]] == 1
        and r.get("text", "").strip()
    }


def select_sections(query, pool, hits, *, fits, previous=(), gaps=()) -> list[dict]:
    """Rank documents, then include their best blocks and local context.

    The caller owns authorization and the budget. Both hits and previous are
    hints by ID only. A second pass must add a match, not merely a neighbour.
    """
    if not pool or len(pool) > MAX_SCAN or len({r["id"] for r in pool}) != len(pool):
        return []
    rows = _blocks(pool)
    old = {r["id"] for r in previous if r["id"] in rows}
    if previous and len(old) != len(previous):
        return []
    question = norm(query)
    gap = norm(" ".join(gaps)[:1200])
    words, needed = _words(question), _words(gap)
    codes = set(_CODE.findall(question + " " + gap))
    prior = {r["id"]: 1 / i for i, r in enumerate(hits, 1) if r["id"] in rows}
    seeds = old or list(prior)[:3]
    links = set()
    for uid in seeds:
        links.update(_links(rows[uid], codes, words))

    # Query overlap and follow-up evidence are distinct. On a retry a precise
    # match to a missing field or a linked code gets a slot before lower hits.
    rank, fresh, by_position = {}, set(), {}
    seen = {norm(rows[uid]["text"]) for uid in old}
    targets = codes | links
    for uid, row in rows.items():
        by_position[_scope(row), row["locator"]] = row
        text = norm(row["text"])
        keys = set(_CODE.findall(text))
        terms = _words(text)
        score = 4 * prior.get(uid, 0) + min(4, len(words & terms))
        score += 8 * bool(keys & codes) + 5 * bool(keys & links)
        score += min(6, 2 * len(needed & terms))
        if score or uid in old:
            rank[uid] = score
        if old and text not in seen and (keys & targets or needed & terms):
            fresh.add(uid)
    if old and not fresh:
        return []

    # Limit expensive serialized budget checks even when many documents share
    # boilerplate. Never truncate individual blocks to use the final few bytes.
    ordered = sorted(rank, key=rank.get, reverse=True)
    chosen, tried = {}, set()

    def take(row):
        if row["id"] in tried:
            return False
        tried.add(row["id"])
        if fits([*chosen.values(), row]):
            chosen[row["id"]] = row
            return True
        return False

    if old:
        take(rows[next(uid for uid in ordered if uid in old)])
        matches = [uid for uid in ordered if uid in fresh][:128]
        if not any(take(rows[uid]) for uid in matches):
            return []
        for uid in ordered:
            if uid in old:
                take(rows[uid])

    # A long document may repeat the same header hundreds of times. Retain
    # a candidate for every relevant document before truncating this queue.
    docs = set(map(_scope, chosen.values()))
    leaders = {}
    for uid in ordered:
        leaders.setdefault(_scope(rows[uid]), uid)
    queue = dict.fromkeys([*leaders.values(), *ordered])
    candidates = [rows[uid] for uid in list(queue)[:128]]
    for row in candidates:
        doc = _scope(row)
        if doc not in docs and take(row):
            docs.add(doc)

    # A table often has a caption before it and a calculation rule after it.
    # Only include original neighbours in the same revision and heading.
    def neighbours(row):
        pos = int(row["locator"][5:-1])
        for step in (1, -1):
            other = by_position.get((_scope(row), f"body[{pos + step}]"))
            if other and other.get("source_heading") == row.get("source_heading"):
                take(other)

    for row in list(chosen.values()):
        if row["kind"] == "table":
            neighbours(row)
    for row in candidates:
        if take(row) and row["kind"] == "table":
            neighbours(row)
    for row in list(chosen.values()):
        if row["kind"] == "paragraph":
            neighbours(row)

    order = {
        doc: i for i, doc in enumerate(dict.fromkeys(map(_scope, chosen.values())))
    }
    return sorted(
        chosen.values(), key=lambda r: (order[_scope(r)], int(r["locator"][5:-1]))
    )
