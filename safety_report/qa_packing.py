"""Budgeted views of authorized hits for the small local QA model.

Do not truncate table rows or cut measurements in half. Scores are used only
to choose verbatim source spans. They never establish that a claim is true.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from .documents import tokens
from .qa_ranking import _OMIT, _TITLE, _document_groups, _normalize, contains_label

_ROW_ID = r"\d+[a-z#]?"
_SHARED_SUFFIX = re.compile(
    rf"(?<![a-z0-9])(?P<ids>{_ROW_ID}(?:(?:、|,|和|与|及|以及){_ROW_ID})+)"
    r"(?P<suffix>[\u3400-\u9fff]{2,18})"
)
_NUMBERED_CELL = re.compile(rf"(?P<id>{_ROW_ID})(?P<suffix>[\u3400-\u9fff]{{2,18}})")
_FRONT_FIELD = re.compile(r'(?:首页|封面|第[一1]页)(?:的)?[“「"]([^”」"]{2,30})[”」"]')
_TABLE_NUMBER = re.compile(r"表\d+(?:[.-]\d+)*")
_BARE_HEADING = re.compile(
    r"(?:\([一二三四五六七八九十\d]+\)|\d+(?:\.\d+)+|\d+、)"
    r"[\u3400-\u9fff]{2,28}(?:评价|分析|结果|概况|情况|说明|要求|措施)"
)
_ROLE_ASK = re.compile(
    r"由谁|谁(?:承担|支付|负担|负责)|(?:哪家|哪个)(?:公司|单位|部门|机构)(?:来)?(?:承担|支付|负责)"
)
_ROLE_FACT = re.compile(
    r"由[^。；，、\n|]{2,30}(?:承担|支付|负担|负责)|(?:承担|支付|负担|负责)[^。；，\n|]{2,30}"
)


def _norm(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold()).replace(
        "小时", "h"
    )


def _score(q, text):
    line = _norm(text)
    if not line:
        return 0
    common = len(tokens(line) & tokens(q))
    longest = SequenceMatcher(None, q, line, autojunk=False).find_longest_match().size
    return common + min(longest, 14) ** 2 / 3 if common else 0


def _named_cell(q, value):
    # Footnote marks are annotations, not suffix digits of the identifier.
    # Strip only after Chinese names, before NFKC converts e.g. ① into 1.
    name = re.sub(r"(?<=[一-龥])[①-⑳]+$", "", value.strip())
    return contains_label(q, _normalize(value)) or (
        len(name) >= 2 and name != value and contains_label(q, _normalize(name))
    )


def _explicit_numbered_cells(q, rows):
    groups = []
    for match in _SHARED_SUFFIX.finditer(q):
        identifiers = re.findall(_ROW_ID, match["ids"])
        unit = re.search(r"[a-z#]$", identifiers[-1])
        ids = {v + unit[0] if unit and v.isdecimal() else v for v in identifiers}
        groups.append((ids, match["suffix"]))
    if not groups:
        return set()
    matched = set()
    for row in rows:
        for value in row:
            cell = _NUMBERED_CELL.fullmatch(_norm(value))
            if cell and any(
                cell["id"] in ids and suffix.startswith(cell["suffix"])
                for ids, suffix in groups
            ):
                matched.add(value)
    return matched


def _table(q, item, targeted=False):
    q = _normalize(q)
    header, *rows = item["table_rows"]
    if not rows or not header:
        return item["text"]
    numbered_cells = _explicit_numbered_cells(q, item["table_rows"])
    wants_all = bool(re.search(r"全部|逐行|所有|完整清单", q))
    if not all(header) or re.fullmatch(r"\d+[.、．]?", header[0].strip()):
        # A continuation can start directly with a numbered record. Never invent
        # field names from this record, and never lose it by treating it as a header.
        numbered = [header, *rows]
        matches = [
            row
            for row in numbered
            if len(row) >= 2
            and (
                any(v in numbered_cells for v in row)
                if numbered_cells
                else any(
                    3 <= len(_norm(v)) <= 50
                    and not _norm(v).isdigit()
                    and _named_cell(q, v)
                    for v in row
                )
            )
        ]
        if matches and not wants_all:
            return "\n".join(" | ".join(row) for row in matches)
        return item["text"]
    # Merged group rows (for example a survey month) qualify the following
    # records. Never score the group header as if it contained measurements.
    group = item.get("table_group", "")
    scored = []
    for i, row in enumerate(rows):
        if len(row) < 2 or len(row) != len(header) or not all(header):
            return item["text"]
        if len(set(row)) == 1 and 1 < len(row[0]) <= 80:
            group = row[0]
            continue
        labels = [
            v
            for v in row
            if v in numbered_cells
            or 2 <= len(_norm(v)) <= 60
            and not _norm(v).isdigit()
            and _named_cell(q, v)
        ]
        weight = _score(q, " ".join(row))
        for value in row:
            date = re.fullmatch(
                r"((?:19|20)\d{2})[./-](\d{1,2})[./-](\d{1,2})", value.strip()
            )
            if date and f"{date[1]}年{int(date[2])}月{int(date[3])}日" in q:
                labels.append(value)
                weight += 100
        if group:
            weight += _score(q, group) * 3
        scored.append((i, row, group, labels, weight))
    if not scored:
        return item["text"]
    # A range or serial number is a row constraint. The common product
    # name cannot broaden an exact measurement range to all instruments.
    if not wants_all:
        from .qa_records import matching_rows
        exact_rows = matching_rows(q, header, rows)
        if exact_rows:
            scored = [v for v in scored if v[0] in exact_rows] or scored
    # Prefer entire named cells over the same term inside another row's remarks.
    exact = [v for v in scored if any(len(_norm(label)) >= 3 for label in v[-2])]
    if numbered_cells and not wants_all:
        scored = [v for v in scored if numbered_cells.intersection(v[3])] or scored
    elif targeted and not wants_all:
        most = max(len({_norm(label) for label in v[3]}) for v in scored)
        if most:
            scored = [
                v for v in scored if len({_norm(label) for label in v[3]}) == most
            ]
    elif exact and not wants_all:
        most = max(len(v[3]) for v in exact)
        # Narrow composite keys (e.g. workshop + measurement point) just as
        # a relational lookup would, unless several distinct objects are named.
        if most >= 2 and not re.search("分别|各自|对比|以及|和.{2,8}的", q):
            scored = [v for v in exact if len(v[3]) == most]
        else:
            scored = exact
    high = max(v[-1] for v in scored)
    keep = [v for v in scored if v[-1] >= high * 0.5 or v[-2]]
    if wants_all:
        keep = scored
    elif high:
        keep = sorted(sorted(keep, key=lambda v: (not v[-2], -v[-1]))[:6])
    lines = []
    if item.get("table_caption"):
        lines.append(item["table_caption"])
    for i, row, group, labels, weight in keep:
        fields = []
        for key, val in zip(header, row):
            if not val:
                continue
            # Keep the key and whole value of short cells. Avoid multi-page
            # narratives crowding out the remaining columns in measurement queries.
            if (
                len(val) > 90
                and val not in labels
                and _norm(key) not in q
                and re.search(r"多少|几人|人数|金额|单价|数值", q)
                and _score(q, val) < 10
            ):
                continue
            fields.append(f"{key}={val}")
        if fields:
            lines.append(" | ".join(([group] if group else []) + fields))
    return "\n".join(lines)


_RECORD_KEY = re.compile(r"(?<![a-z0-9-])[a-z]{1,12}-?\d[a-z0-9]*(?:-[a-z0-9]+)*(?![a-z0-9-])")
_WRAPPED_LABEL = re.compile(r"[\u3400-\u9fff][\u3400-\u9fffa-z0-9()/%°]{1,24}:")
_READING = re.compile(
    r"(?:[<>≤≥]=?|约|不超过|不少于)?[+-]?\d+(?:\.\d+)?"
    r"(?:[a-zμω°%·/]+[23]?(?:/[a-z]+)?|[\u3400-\u9fff]{1,6})?[。;]?"
)


def _measurement_spans(q, lines, cap):
    """Keep adjacent label/value lines and their own record ID in one scoring unit."""
    pieces, priority = [], {}
    if not any(line.endswith(("：", ":")) for line in lines):
        return lines, priority
    q = _normalize(q)
    requested = {m[0] for m in _RECORD_KEY.finditer(q)}
    i = 0
    while i < len(lines):
        start = i
        key = _normalize(lines[i])
        has_key = _RECORD_KEY.fullmatch(key)
        if has_key:
            i += 1
        labels = []
        while i + 1 < len(lines):
            label = _normalize(lines[i])
            if not _WRAPPED_LABEL.fullmatch(label):
                break
            value = _normalize(lines[i + 1])
            if not _READING.fullmatch(value):
                if labels and not _RECORD_KEY.fullmatch(value):
                    # The end of this record is unclear. Do not detach a trailing field.
                    return lines, {}
                break
            # Match without a unit suffix, retaining every unit in the source.
            labels.append(re.sub(r"\([a-zμω°%0-9·/]+\)$", "", label[:-1]))
            i += 2
        if not labels:
            if key in requested:
                priority[len(pieces)] = 1
            pieces.append(lines[start])
            i = start + 1
            continue
        block = "\n".join(lines[start:i])
        matches = [j for j, label in enumerate(labels) if label in q]
        if len(block) >= cap:
            if not matches:
                return lines, {}
            # Keep every requested reading, including duplicates, or omit the group.
            first = i - 2 * len(labels)
            parts = lines[start:first]
            for j in matches:
                parts.extend(lines[first + 2 * j:first + 2 * j + 2])
            block = "\n".join(parts)
        if len(block) < cap:
            if matches and (not requested or key in requested):
                priority[len(pieces)] = 2 if key in requested else 1
            pieces.append(block)
    return (pieces, priority) if len(pieces) != len(lines) else (lines, {})


def _clip(q, text, cap):
    """Choose complete lines and clauses; preserve nearby section titles."""
    if len(text) <= cap:
        return text
    pieces = []
    for line in text.splitlines():
        if len(line) <= cap:
            pieces.append(line.strip())
        else:
            pieces.extend(re.split(r"(?<=[。！？；])", line))
    original_count = len(pieces)
    pieces, priority = _measurement_spans(q, pieces, cap)
    scores = [_score(q, p) for p in pieces]
    best = sorted(range(len(pieces)), key=lambda i: (-priority.get(i, 0), -scores[i]))
    chosen = set()
    for idx in best:
        if not pieces[idx] or not scores[idx]:
            continue
        block = {idx}
        for j in range(idx - 1, -1, -1):
            if re.match(
                r"^(?:第[一二三四五六七八九十\d]+(?:部分|条)|[一二三四五六七八九十]+、)",
                pieces[j],
            ):
                block.add(j)
                break
        if sum(len(pieces[i]) + 1 for i in chosen | block) <= cap:
            chosen.update(block)
    if not chosen:
        return text if len(pieces) == original_count and len(text) <= cap * 1.4 else ""
    # Keep continuations, e.g. a label on one line followed by a wrapped value.
    for i in sorted(chosen):
        j = i + 1
        if j < len(pieces) and sum(len(pieces[t]) + 1 for t in chosen | {j}) <= cap:
            chosen.add(j)
    return "\n".join(pieces[i] for i in sorted(chosen))


def _section(item):
    # Only use an actual Word heading, never an arbitrary dotted string in the body.
    if item.get("locator", "").startswith("body["):
        title = (item.get("source_heading") or "").split(" / ")[-1].strip()
        match = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){1,3})\s*([^\d.\s].{0,65})", title)
        if match:
            return match.groups()
    return None


def _parallel_aspects(question, hits):
    """Keep separate evidence for independently requested sources and fields."""
    parts = re.findall(r"([^。！？?；;]+)[?？]", question)
    if not 2 <= len(parts) <= 4:
        return []
    names = {_normalize(item.get("source")) for item in hits}
    tables = {
        item["id"]: match[0]
        for item in hits
        if item.get("table_rows")
        and (match := _TABLE_NUMBER.match(_normalize(item.get("table_caption"))))
    }
    selected = []
    needs_table = matched_table = False

    def relevance(item, q, words, cited):
        table = item.get("table_rows") or []
        # A standalone section heading can repeat the question almost verbatim.
        if not table and _BARE_HEADING.fullmatch(_norm(item["text"])):
            return 0, 0, 0
        keys = {
            re.split(r"[(（\[]", _norm(value), maxsplit=1)[0]
            for value in (table[0] if table else [])
        }
        fields = sum(len(key) >= 2 and key in q for key in keys)
        # A column match should not suffice without a matching record or text.
        overlap = _score(words, item["text"])
        value = overlap + 12 * fields
        if fields and tables.get(item["id"]) in cited:
            value += 80
        if any(
            term in q and any(term in key for key in keys)
            for term in ("年用量", "年产量", "存放地点", "储存位置", "储存地点")
        ):
            value += 80
            fields += 1
        if re.search("频次|频率|每年|多久|几年一次", q) and re.search(
            r"每[一二三四五0-9]*(?:年|月|季度)[^。；\n]{0,32}次", item["text"]
        ):
            value += 80
        if re.search("噪声|声级", q) and re.search(r"(?i)db\s*[(（]?a", item["text"]):
            value += 80
        return value, overlap, fields

    intro = re.match(r"^([^？?。；;]{4,72})。", question)
    for part_index, part in enumerate(parts):
        q = _norm(part)
        scopes = _document_groups(q, names)
        if len(scopes) > 1:
            # One subquestion already needs two independent sources.
            return []
        allowed = set().union(*scopes) if scopes else names
        words = _norm(_OMIT.sub(" ", q))
        cited = _TABLE_NUMBER.findall(_normalize(part))
        ranks = [
            (relevance(item, q, words, cited), -i, item)
            for i, item in enumerate(hits)
            if _normalize(item.get("source")) in allowed
        ]
        if not ranks:
            return []
        lead_match = False
        if part_index == 0 and intro and scopes and len(names) > 1:
            # The short sentence before the first question can contain the
            # entire operating condition. Prefer it over a generic title.
            from .qa_ranking import _terms
            terms = set(_terms(_normalize(intro[1])))
            contextual = [
                rank for rank in ranks if rank[0][1] > 0
                and len(terms.intersection(_terms(_normalize(rank[2]["text"])))) >= 2
            ]
            if len(contextual) == 1:
                ranks = contextual
                lead_match = True
        (_, overlap, fields), _, winner = max(ranks)
        if overlap < 5 and not lead_match and not (scopes and len(ranks) == 1 and overlap > 0 and len(names) > 1):
            return []
        if not (fields or scopes):
            needs_table = True
        if fields and tables.get(winner["id"]) in cited:
            matched_table = True
            # A caption number such as 3.1 can otherwise match row label 3.
            q = _TABLE_NUMBER.sub(" ", _normalize(part))
        selected.append((winner, q, bool(fields)))
    # In one report a narrative subquestion can accompany an explicit table
    # lookup without repeating the report name in both clauses.
    if needs_table and not (len(names) == 1 and matched_table):
        return []
    if len({item["id"] for item, _, _ in selected}) != len(selected):
        return []
    if "最大" in question:
        for extra in hits[:4]:
            if extra.get("id") in {s[0]["id"] for s in selected}:
                continue
            total = re.search(r"最大([\u4e00-\u9fff]{2,10}?)为[\d.]+", _normalize(extra["text"]))
            if total and total[1] in question and any(
                all(extra.get(k) is not None and extra[k] == h.get(k)
                    for k in ("document_id", "document_revision")) for h, _, _ in selected
            ):
                selected.append((extra, question, False))
    return selected


def _responsibility_hits(question, hits):
    """Keep the clause stating who acts or pays, ahead of budgets and topic mentions."""
    if not _ROLE_ASK.search(question) or question.count("?") > 1:
        return []
    matches = []
    for item in hits:
        if item.get("table_rows"):
            continue
        clauses = re.split(r"[。；！？\n]", item.get("text", ""))
        weight = max(
            (
                _score(question, clause)
                for clause in clauses
                if _ROLE_FACT.search(clause)
            ),
            default=0,
        )
        if weight >= 9:
            matches.append((weight, item))
    high = max((weight for weight, _ in matches), default=0)
    return [item for weight, item in matches if weight >= high * 0.7][:3]


def _matching_tables(q, hits):
    """Locate whole row keys in both documents, including headerless continuations."""
    groups = {}
    for hit in hits:
        doc = hit.get("document_id")
        rows = hit.get("table_rows")
        if not doc or not rows or hit.get("table_overflow"):
            continue
        for row in rows:
            keys = frozenset(
                v for cell in row
                if 4 <= len(v := _normalize(cell)) <= 60 and not v.isdecimal() and v in q
            )
            if not keys or (len(keys) == 1 and len(next(iter(keys))) < 6):
                continue
            groups.setdefault(keys, {}).setdefault(doc, []).append(hit)
    # A matching facility alone should not defeat a facility + item pair.
    shared = [keys for keys, group in groups.items() if len(group) == 2]
    pairs = [groups[keys] for keys in shared if not any(keys < other for other in shared)]
    if len(pairs) != 1:
        return []
    result = []
    for group in pairs[0].values():
        # Identical tables may be repeated in the appendix. Prefer the first
        # original location, except where the question specifies a location.
        first = group[0]
        caption = _TABLE_NUMBER.sub("", _normalize(first.get("table_caption")))
        explicit = _TABLE_NUMBER.search(q) or re.search(
            r"附[件表](?:的)?(?:《)?" + re.escape(caption), q
        )
        if not explicit and all(
            c.get("document_revision") == first.get("document_revision")
            and c["table_rows"] == first["table_rows"]
            and _TABLE_NUMBER.sub("", _normalize(c.get("table_caption"))) == caption
            and re.fullmatch(r"body\[\d+\]", c.get("locator", "")) for c in group
        ):
            first = min(group, key=lambda c: int(c["locator"][5:-1]))
        result.append(first)
    return result


def _symbol_field(q, hits):
    """Require an explicit symbol header and a row label in the same table."""
    symbols = set(re.findall(r"(?<![a-z0-9])[a-z](?![a-z0-9])", q))
    if not symbols or q.count("?") > 1 or len({h.get("document_id") for h in hits}) > 1:
        return []
    matches = []
    for hit in hits:
        rows = hit.get("table_rows")
        if not rows or hit.get("table_overflow"):
            continue
        header = [_normalize(key) for key in rows[0]]
        if not symbols.issubset(header):
            continue
        if any(
            len(row) == len(header)
            and all(row[header.index(s)] for s in symbols)
            and any(3 <= len(v := _normalize(cell)) <= 50 and not v.isdecimal() and v in q for cell in row)
            for row in rows[1:]
        ):
            matches.append(hit)
    return matches if len(matches) == 1 else []


def _comparison_passages(q, hits):
    """Retain each lead, then cover follow-up clauses with complete statements."""
    parts = [tokens(_OMIT.sub("", p)) for p in q.split("?") if len(p) >= 4]
    selected = hits[:4]
    if not parts or len(hits) <= 4:
        return selected
    # A report may repeat material in several chapters. Prefer the complete
    # paragraph within the leading evidence's chapter, within one revision.
    chapters = {}
    for i, hit in enumerate(selected):
        doc = hit.get("document_id"), hit.get("document_revision")
        chapter = chapters.setdefault(doc, (hit.get("source_heading") or "").split(" / ")[0])
        prefix = _norm(hit["text"])
        if None in doc or hit.get("table_rows") or not 50 <= len(prefix) <= 250:
            continue

        def quality(row, prefix=prefix, chapter=chapter):
            text = _norm(row["text"])
            heading = (row.get("source_heading") or "").split(" / ")[0]
            return text.endswith("。") or prefix.endswith("。"), bool(chapter and heading == chapter)

        alternatives = [
            row for row in hits if not row.get("table_rows") and len(row["text"]) <= 300
            and (row.get("document_id"), row.get("document_revision")) == doc
            and _norm(row["text"]).startswith(prefix)
        ]
        selected[i] = max([hit, *alternatives], key=quality)
    if len(parts) < 2:
        return selected
    # Rank short factual statements by the number of distinct subquestions
    # addressed. Repeated report names in headings are poor indicators.
    def support(hit):
        if hit.get("table_rows") or not 20 <= len(hit["text"]) <= 400:
            return (0, 0)
        words = tokens(_normalize(hit["text"]))
        coverage = [len(part & words) for part in parts]
        return (sum(n >= 3 for n in coverage), sum(coverage))

    docs = {(h.get("document_id"), h.get("document_revision")) for h in selected[:2]}
    candidates = [
        h for h in hits if h not in selected and h.get("document_id")
        and (h.get("document_id"), h.get("document_revision")) in docs
    ]
    if candidates:
        best = max(candidates, key=support)
        if support(best)[0] >= 2 and support(best) > support(selected[-1]):
            selected[-1] = best
    return selected


def recover_labeled_fields(question, candidates, hits, limit):
    """Replace a matched title with its nearby, requested numeric field."""
    from .qa_excerpts import named_block
    block = named_block(question, candidates, hits, limit)
    if block:
        return block
    if not hits or limit < 2 or not any(h.get("table_rows") for h in hits):
        return hits
    q = _normalize(question)
    if not re.search("相符|一致|核对|对比|对照|分别", q):
        return hits
    positions = {c["id"]: i for i, c in enumerate(candidates)}
    for anchor in hits[:3]:
        title = _normalize(anchor["text"])
        loc = re.fullmatch(r"body\[(\d+)\]", anchor.get("locator", ""))
        if (not loc or anchor.get("table_rows") or anchor["id"] not in positions
                or not re.fullmatch(r"[a-z0-9\u3400-\u9fff]{3,30}(?:规程|说明书|手册|指标|参数)", title)
                or not tokens(title) & tokens(q)):
            continue
        pos = positions[anchor["id"]]
        matches = []
        for step, item in enumerate(candidates[pos+1:pos+6], 1):
            if (item.get("locator") != f"body[{int(loc[1])+step}]" or item.get("table_rows")
                    or not all(anchor.get(k) is not None and anchor[k] == item.get(k)
                               for k in ("document_id", "document_revision", "source"))):
                break
            line = _normalize(item["text"])
            if re.search(r"(规程|说明书|手册)$", line):
                break
            field = re.fullmatch(r"([\u3400-\u9fff]{2,12})[:=][-+]?\d[\w.%°/²³-]{0,24}", line)
            if field and field[1][-2:] in q:
                matches.append(item)
        if len(matches) == 1:
            item = dict(matches[0], qa_field_title=title)
            return [item, *(h for h in hits if h["id"] not in (item["id"], anchor["id"]))][:limit]
    return hits


def _named_table(q, hits):
    """Prefer a named Word table to a second list containing the same people."""
    if "表" not in q or re.search("分别|对照|对比|两表|一致|差异", q):
        return []
    choices = []
    for title in hits:
        label = _normalize(title["text"])
        loc = re.fullmatch(r"body\[(\d+)\]", title.get("locator", ""))
        if not loc or not re.fullmatch(r"[一-龥]{3,35}表", label) or label[-4:] not in q:
            continue
        for hit in hits:
            rows = hit.get("table_rows")
            pos = re.fullmatch(r"body\[(\d+)\]", hit.get("locator", ""))
            if not rows or not pos or int(pos[1]) - int(loc[1]) not in (1, 2):
                continue
            if not all(hit.get(k) is not None and hit[k] == title.get(k)
                       for k in ("document_id", "document_revision", "source")):
                continue
            if any(len(v := _normalize(cell)) >= 3 and not v.isdecimal()
                   and contains_label(q, v) for row in rows[1:] for cell in row):
                choices.append(hit)
    return choices if len(choices) == 1 else []


def _paired_metrics(q, hits):
    """Two column labels can share a metric suffix stated only once."""
    if "分别" not in q or not re.search("与|和|、", q):
        return []
    groups = {}
    for hit in hits:
        rows = hit.get("table_rows")
        if not rows or hit.get("table_overflow") or not hit.get("document_id"):
            continue
        for row in rows[1:]:
            if len(row) != len(rows[0]):
                continue
            subject = _normalize(row[0])
            if len(subject) < 3 or subject.isdecimal() or not contains_label(q, subject):
                continue
            for key, val in zip(rows[0][1:], row[1:]):
                name = _normalize(key).split("(")[0]
                if not val.strip():
                    continue
                for i in range(2, len(name)-1):
                    prefix, metric = name[:i], name[i:]
                    if prefix in q and metric in q:
                        doc = hit["document_id"], hit.get("document_revision")
                        group = groups.setdefault((doc, subject, metric), {})
                        group.setdefault(prefix, {}).setdefault((key, val), hit)
    choices = []
    for (_, _, metric), group in groups.items():
        if len(group) != 2 or any(len(v) != 1 for v in group.values()):
            continue
        a, b = sorted(group, key=q.index)
        if re.search(re.escape(a) + "[与和、]" + re.escape(b) + "的?" + re.escape(metric), q):
            choices.append([next(iter(group[k].values())) for k in (a, b)])
    return choices[0] if len(choices) == 1 else []


def focused_hits(question, hits):
    """Use a smaller answer window than retrieval. Preserve requested comparisons."""
    if len(hits) < 2:
        return hits
    q = _normalize(question)
    # A dangling list heading in a different section can suppress the first
    # item of an explicit inline list. Prefer a single unambiguous enumeration.
    action = re.search(r"(观察|查看|检查|核查|记录|监测)的?(?:哪些|什么|哪几)", q)
    if (action and q.count("?") <= 1 and not any(h.get("table_rows") for h in hits)
            and len({(h.get("document_id"), h.get("document_revision")) for h in hits}) == 1
            and any(_norm(h["text"]).endswith(":") for h in hits[:3])):
        complete = [h for h in hits if re.search(
            action[1] + r"[^。；:]{1,30}、[^。；:]{1,30}、[^。；:]{1,30}[。；]", _norm(h["text"])
        ) and len(tokens(_norm(h["text"])) & tokens(q)) >= 3]
        if len(complete) == 1 and complete[0] in hits[:3]:
            return complete
    front = _FRONT_FIELD.search(q)
    if front:
        field = re.compile(r"(?m)^\s*" + re.escape(front[1]) + r"\s*[:：]")
        pages = [
            (match.start(), idx)
            for idx, item in enumerate(hits)
            if item.get("locator") == "page[1]"
            if (match := field.search(unicodedata.normalize("NFKC", item["text"])))
        ]
        if pages:
            _, first = min(pages)
            hits = [hits[first], *hits[:first], *hits[first + 1 :]]
    tables = _named_table(q, hits) or _paired_metrics(q, hits)
    if tables:
        return tables
    explicit = re.findall(r"第?(\d+(?:\.\d+)+)节", q)
    if 2 <= len(set(explicit)) <= 4:
        sections = list(dict.fromkeys(explicit))
        groups = {key: [h for h in hits if (s := _section(h)) and s[0] == key]
                  for key in sections}
        docs = {(h.get("document_id"), h.get("document_revision"))
                for group in groups.values() for h in group}
        if len(docs) == 1 and None not in next(iter(docs)) and all(groups.values()):
            if re.search("类型|种类|形式|方式", q):
                details = [[h for h in group if re.search("采用|选用|属于|类型为", h["text"])]
                           for group in groups.values()]
                if all(len(rows) == 1 for rows in details):
                    return [rows[0] for rows in details]
            return [group[0] for group in groups.values()] + [
                group[1] for group in groups.values() if len(group) > 1]
    sections = set(re.findall(r"(?<![\d.])\d+(?:\.\d+){2,}(?![\d.])", q))
    if sections:
        groups = {section: [] for section in sections}
        for item in hits:
            section = _section(item)
            if section and section[0] in groups:
                groups[section[0]].append(item)
        if all(groups.values()):
            return [
                item
                for item in hits
                if any(item in group[:2] for group in groups.values())
            ]
    if hits[0].get("sheet_headers"):
        anchors = []
        for h in hits:
            exact = [
                v
                for pair in h["text"].split(" | ")
                if (v := _norm(pair.partition("=")[2]))
                and len(v) >= 4
                and v in q
                and re.search(r"[a-z]", v)
                and re.search(r"\d", v)
            ]
            if exact:
                anchors.append(h)
        return anchors + [h for h in hits if h not in anchors]
    if re.search("列出所有|全部|汇总|逐条|逐项|所有.*(?:行业|单位)", q):
        return hits
    if hits[0].get("article_label"):
        if re.search(r"第?\([一二三四五六七八九十百零0-9]+\)项", q):
            return hits
        q = _OMIT.sub(" ", _TITLE.sub(" ", q))
        q = re.sub(r"第[一二三四五六七八九十百零0-9]+条", " ", q)
        weights = [_score(q, h.get("raw_text", h["text"])) for h in hits]
        if any(h.get("article_item") for h in hits):
            explicit = [
                h
                for h in hits
                if h.get("article_item")
                and (m := re.search(r"([\u4e00-\u9fff]{2,8}企业)有下列", h["text"]))
                and m[1] in q
            ]
            if explicit:
                relevant = [_score(q, h.get("raw_text", h["text"])) for h in explicit]
                # A shared legal introduction should not displace the operative items.
                if (
                    len({h["article_label"] for h in explicit}) > 1
                    and re.search("区别|不同|差异|表述|分别", q)
                    and all(relevant)
                ):
                    return explicit
                if max(relevant) > 0:
                    return [
                        h
                        for h, w in zip(explicit, relevant)
                        if w >= max(relevant) * 0.65
                    ]
        if max(weights) >= 8:
            return [h for h, w in zip(hits, weights) if w >= 0.42 * max(weights)][:4]
        return hits
    # In cross-report inventory comparisons, duplicate table headers often precede
    # the requested continuation by several pages. Send the matching records only
    # when both reports contain the same fully named, numbered inventory item.
    if (
        re.search(r"存放|放置|配备", q)
        and re.search("多少|数量|几台|几个", q)
        and len({h.get("document_id") for h in hits}) == 2
    ):
        matching = {}
        for hit in hits:
            for row in hit.get("table_rows", []):
                if (
                    len(row) >= 5
                    and re.fullmatch(r"\d+[.、]?", row[0].strip())
                    and 3 <= len(_norm(row[1])) <= 40
                    and _norm(row[1]) in q
                    and row[2].strip().isdigit()
                    and row[4].strip()
                ):
                    matching.setdefault(_norm(row[1]), []).append(hit)
        if len(matching) == 1:
            items = next(iter(matching.values()))
            if len(items) == 2 and items[0]["document_id"] != items[1]["document_id"]:
                return items
    if q.count("?") >= 2 and re.search("哪一侧|哪侧|哪座|方位", q):
        # Resolve the omitted subject using a repeated entity in the location clause.
        for item in hits[1:]:
            for clause in re.split(r"[。；\n]", item["text"]):
                if not re.search(r"[东南西北]{1,2}侧", clause):
                    continue
                if any(
                    name in hits[0]["text"]
                    for name in re.findall(
                        r"[\u4e00-\u9fff]{2,5}(?:实验室|车间|工段|库房|仓库|机房)",
                        clause,
                    )
                ):
                    return [hits[0], item]
    if re.search("对照|分别|一致|差异|各自|以及", q) or q.count("?") >= 2:
        if "表" in q:
            matches = _matching_tables(q, hits)
            if matches:
                return matches
        return _comparison_passages(q, hits)
    columns = _symbol_field(q, hits)
    if columns:
        return columns
    roles = _responsibility_hits(q, hits)
    if roles:
        return roles
    # Prefer an unambiguous long station or process label in a continuation.
    # A table title repeated verbatim is not a match for the row.
    match_rows = []
    for hit in hits:
        for line in hit["text"].splitlines():
            if "|" not in line:
                continue
            named = [
                _norm(v)
                for v in line.split("|")
                if len(_norm(v)) >= 4 and _norm(v) in q and not _norm(v).isdecimal()
            ]
            if len(set(named)) >= 2 and not re.search("字段|表头", q):
                match_rows.append(hit)
                break
    if match_rows and not re.search("对照|对比|分别|各自|各有|差异|以及", q):
        return match_rows[:4]
    if hits[0].get("table_rows"):
        first = hits[0]
        fields = first["table_rows"][0]
        if any(len(_norm(f)) >= 3 and _norm(f) in q for f in fields) and any(
            len(_norm(v)) >= 4 and _norm(v) in q
            for row in first["table_rows"][1:]
            for v in row
        ):
            return [h for h in hits[:3] if h.get("table_rows")]
    # One passage may explicitly compare both subjects. Downstream procedure
    # steps are not automatically part of that comparison.
    if re.search("区别|不同", q) and re.search("区别|不同", hits[0]["text"]):
        pairs = re.findall(r"([一-龥a-z]{2,12})[和与]([一-龥a-z]{2,12})的", q)
        body = _norm(hits[0]["text"])
        if any(left[-2:] in body and right in body for left, right in pairs):
            return hits[:1]
    # An interrogative may name a required object with only one character.
    # Preserve a joint subject/object statement even when the heading outranks it.
    tail = re.search(
        r"(?:哪一种|哪种|什么)([\u4e00-\u9fff]{1,6})[?。]?$", _norm(question)
    )
    if tail and not any(h.get("table_rows") for h in hits[:3]):
        noun = tail[1]
        for item in hits[3:]:
            if item.get("document_id") != hits[0].get("document_id"):
                continue
            for fragment in re.split(r"[，。；\n]", item["text"]):
                pair = re.search(
                    r"([\u4e00-\u9fff]{3,12})(?:采用|选用|安装|使用|设置|配备)[^，。；]{0,18}"
                    + noun,
                    fragment,
                )
                if pair and pair[1][-3:] in q and pair[1][-3:] in hits[0]["text"]:
                    return [hits[0], item, hits[1]]
    # Procedural questions often put the equipment in the opening clause
    # and the required actions in separate comma-delimited clauses.
    clauses = [set(tokens(part)) for part in re.split(r"[,;?]", q) if len(part) >= 4 and not part.startswith(("按", "根据", "依据"))]
    if len(clauses) >= 3 and len(hits) > 3 and hits[0].get("document_id"):
        def coverage(hit):
            body = tokens(_normalize(hit["text"]))
            return sum(bool(body & terms) for terms in clauses)
        peers = [h for h in hits if h.get("document_id") == hits[0]["document_id"]
                 and h.get("document_revision") == hits[0].get("document_revision")
                 and not h.get("table_rows")]
        if peers:
            best = max(peers, key=coverage)
            if coverage(best) >= 3 and coverage(best) > max(map(coverage, hits[:3])):
                return [hits[0], best, hits[1]]
    return hits[:3]


def compact_evidence(question, evidence):
    """Bound aggregate prompt cost, including short pieces that individually fit."""
    q = _norm(question)
    packed = []
    budget = 1300
    hits = evidence[:8]
    if hits and all(h.get("qa_datasheet") for h in hits):
        from .qa_datasheet import pack_datasheets
        return pack_datasheets(question, hits)
    # Distinct numbered discharge streams, even in the same process, are not interchangeable.
    if re.search("废水|废气|排口|产污|排放口", q):
        codes = set(
            re.findall(r"(?<![a-z0-9])[a-z]{1,3}\d{1,3}-\d{1,3}(?![a-z0-9-])", q)
        )
        if len(codes) == 1:
            pattern = r"(?<![a-z0-9])" + re.escape(next(iter(codes))) + r"(?![a-z0-9-])"
            exact = [row for row in hits if re.search(pattern, _norm(row["text"]))]
            if exact:
                hits = exact
    block = hits[0].get("qa_block_ids") if hits else None
    selected = [(h, q, False) for h in hits if block and h.get("qa_block_ids") == block]
    if not selected:
        from .qa_pdf_window import report_views
        selected = [(row, q, False) for row in report_views(question, hits)]
    selected = selected or _parallel_aspects(question, hits) or [
        (source, q, False) for source in focused_hits(question, hits)
    ]
    if "违法所得" in q and re.search("违反|禁止|不得", q) and re.search("罚款|罚则", q):
        # Reserve a place for a prohibition even if most lexical matches
        # are the penalty schedules of other offences.
        bans = [
            h
            for h in hits
            if h.get("article_item")
            and "不得" in h["text"].split("\n")[0]
            and "罚款" not in h["text"]
        ]
        if len(bans) == 1:
            selected.insert(1, (bans[0], q, False))
    # Include the provision defining the condition of a reference to 前款.
    linked = []
    for source, terms, targeted in selected:
        linked.append((source, terms, targeted))
        ref = source.get("previous_clause_id")
        if ref:
            linked.extend(
                (h, terms, False)
                for h in hits
                if h.get("id") == ref
                and all(
                    source.get(k) == h.get(k)
                    for k in ("document_id", "document_revision", "article_label")
                )
            )
    selected = list({row[0]["id"]: row for row in linked}.values())
    anchors = [row for row in hits if row.get("qa_named_source")]
    if len(anchors) in {2, 3} and all(
        row.get("library") == "internal" and not row.get("article_label")
        and not row.get("previous_clause_id") for row in hits
    ):
        # Use the normal projection/validation path for every retained hit.
        # Keep each file's first targeted selection ahead of duplicate pages.
        by_doc = {}
        for entry in selected:
            row = entry[0]
            by_doc.setdefault((row.get("document_id"), row.get("document_revision")), entry)
        first = [
            by_doc.get((row["document_id"], row["document_revision"]), (row, q, False))
            for row in anchors
        ]
        priority = {item[0]["id"] for item in first}
        selected = first + [item for item in selected if item[0]["id"] not in priority]
        budget = max(budget, 660 * len(first))
    # A recovered subquestion must reach the reader even if the primary
    # selector chose three different, more literal hits.
    fallback = [h for h in hits if h.get("qa_followup")]
    if not fallback and any(h.get("table_rows") for h in hits):
        from .qa_openrag import structured_review
        if structured_review():
            from .qa_followup import revision_views
            fallback = revision_views(question, hits, [h for h, _, _ in selected])
    if fallback:
        keep = {h["id"] for h in fallback}
        selected = [item for item in selected if item[0]["id"] not in keep]
        start = min(len(selected), max(2, len(anchors)))
        selected[start:start] = [(h, q, False) for h in fallback[:2]]
        budget = max(budget, 1760)
    for rank, (source, terms, targeted) in enumerate(selected):
        text = source.get("text", "").strip()
        # Exclude a dangling cross-reference whose target was not selected.
        text = re.sub(r"(?<=。)具体[^。；，,\n]{0,15}如下[：:]?$", "", text)
        if source.get("table_rows") and not source.get("table_overflow"):
            text = _table(source.get("qa_link_code") or terms, source, targeted=targeted)
        if not text:
            continue
        if (source.get("locator") or "").startswith("page[") and not source.get("article_label"):
            from .qa_pdf_rows import project_pdf_rows
            projected = project_pdf_rows(question, source)
            if projected:
                text = projected
                source = {**source, "qa_pdf_projection": True}
        if source.get("sheet_headers") and not source.get("cell_address"):
            # Prefer requested columns and identifying values over unrelated personal data.
            sheet, _, fields = text.partition("\n")
            if fields:
                selected = []
                for pair in fields.split(" | "):
                    column, _, value = pair.partition("=")
                    if (
                        len(_norm(column)) > 1
                        and _norm(column) in q
                        or value
                        and _norm(value) in q
                        or re.search(
                            r"名称|日期|地点|位置|型号|规格|厂家|存放|内部编号|车牌|检验时间",
                            column,
                        )
                        or len(tokens(_norm(column)) & tokens(q)) >= 2
                    ):
                        selected.append(pair)
                if selected and any(
                    "=" in p and _norm(p.split("=")[0]) in q for p in selected
                ):
                    text = sheet + "\n" + " | ".join(selected)
        cap = min(budget, 600 if rank < 2 else 350)
        if cap < 20:
            break
        if len(text) > cap:
            text = _clip(terms, text, cap)
        section = _section(source)
        if (
            section
            and text
            and re.search(
                r"(?<![\d.])" + re.escape(section[0]) + r"(?![\d.])", question
            )
            and not text.startswith(section[0])
        ):
            text = " ".join(section) + "\n" + text
        if not text or len(text) > budget:
            continue
        packed.append({**source, "text": text})
        budget -= len(text) + min(100, len(source.get("source", ""))) + 32
    return packed
