"""Evidence selection within an already authorized, filtered enterprise Q&A pool.

Optional local pair scoring, no additional document access.  Hybrid rank is a prior;
a query-local sparse pass recovers rare identifiers and missing subquestions.
"""
import math
import re
import unicodedata
from collections import Counter
from itertools import pairwise, zip_longest
from os.path import commonprefix

# The same document genre can be spelled out in the question and abbreviated in a filename.
_GENRES = (
    ("预评价", "预评报告"),
    ("控评", "控制效果评价"),
    ("设计专篇", "设施设计报告", "安全设施设计"),
    ("环评", "环境影响报告"),
    ("综合分析", "安全生产条件和设施分析"),
    ("验收评价", "验评报告"),
    ("现状评价", "现评报告", "现状评估报告"),
    ("应急预案", "应急救援预案", "应急资源调查报告", "应急处置预案", "安全预案", "应急救援综合预案"),
)
_OMIT = re.compile(
    r"是否|分别|多少|什么|如何|哪些|哪一|怎样|还有|请问|请注明|依据|对应|其中|关于|情况|"
    r"仅凭|仅看|仅据|仅查|只看|只依据|这个|一栏|记载|这份|报告中|列出|根据|"
    r"职业病危害预评价|职业病防护设施设计专篇|职业病危害控制效果评价|控制效果评价|"
    r"预评价|设计专篇|控评报告|本项目|扩建项目|建设项目"
)
_IDENTIFIER = re.compile(r"(?=[a-z0-9]*[0-9])(?=[a-z0-9]*[a-z])[a-z0-9]{4,}|\d+#|(?:19|20)\d{2}")
_YEAR_MONTH = re.compile(r"(?<!\d)(?:19|20)\d{2}年\d{1,2}月")
_ASKS_DATE = re.compile(r"哪天|哪年|何时|哪一[天年月日]|时间|日期")
_AMOUNT = re.compile(r"多少|多高|数值|测量值|测点")
_UNITS = re.compile(r"(?i)\d+(?:\.\d+)?(?:%|[kmgμu]?g|db|m[23]?|吨|公斤|万|台|人|个|件)|db\(a\)")
_WORD = re.compile(r"[a-z0-9]+#?|[\u3400-\u9fff]+")
_PART = re.compile(r"[？?；;。]|(?:另外|此外|同时还|以及)")
_TITLE = re.compile(r"《([^》]{1,180})》")
_CODE = re.compile(r"(?<![a-z0-9])[a-z]{1,16}-\d[a-z0-9-]*(?![a-z0-9])")
_FILE_EXTENSION = r"\.(?:docx?|xlsx?|pptx?|pdf|md|txt|csv)"
_FILE = re.compile(_FILE_EXTENSION + "$")
_FILE_REQUEST = re.compile(
    rf"(?:^|[。；;?!])(?:请)?(?:仅|只)?(?:按照|根据|依据|参照|参考|查阅|查看|按|看)"
    rf"[^《》\s,。;?？]{{1,140}}?{_FILE_EXTENSION}(?![a-z0-9])"
)
_EXCLUSIVE = re.compile(r"(?:仅|只)(?:凭|参考|看|根据|据|查|依据|使用|按)")
_SDS_KIND = r"(?:化学品)?安全(?:技术)?(?:安全)?说明书|(?:物资|物料|化学品)?安全(?:数据|资料)表|(?:m)?sds(?![a-z0-9])"
_SDS = re.compile(_SDS_KIND)
_SDS_PRODUCT = re.compile(
    r"(?:(?:化学品|产品|物品)(?:中文|英文)?名(?:称)?|物品型号|中英文名称)\s*[：:]\s*"
    r"([^|\r\n]+?)(?=\s{2,}|[|\r\n]|$)"
)
_SDS_REQUEST = re.compile(
    rf"(?:^|[。；;?!])(?:请)?(?:按照|根据|依据|参照|参考|查阅|查询|对照|对比|比较|"
    rf"仅凭|只凭|只查|仅查|只看|仅看|按)"
    rf"(?:这份|该份)?[《“]?(?P<product>[\w()、-]{{2,50}}?)(?:的)?(?:这份|该份|(?:这)?[两二三四2-4]份|各自的)?(?:{_SDS_KIND})"
)
_SDS_GENERIC = {"化学品", "危险化学品", "物料", "危险物料", "本品", "该物料", "该化学品",
                "本文件", "附件", "上传的", "相关", "上述", "这份", "其中"}
_SDS_LOCATION = re.compile(
    r"^(?:本|该)?(?:实验室|化验室|检验室|检测室|车间|仓库|"
    r"[\u3400-\u9fff]{1,10}(?:生产线|处理线|工段)|(?:污水|废水|清洗|装配|喷涂|涂装|包装)线)"
    r"(?:使用的|用的|的)?"
)
_SDS_SECTION = re.compile(r"第[0-9一二三四五六七八九十]+部分")
_SDS_COUNT = re.compile(r"[两二三四五六七八九十几0-9]+[份种]")
_QUOTED_FIELD = re.compile(r'[“「"]([^”」"\n]{2,40})[”」"]')
_MODEL = re.compile(r"[a-z]{1,16}-?\d+[a-z0-9-]*")
_TABLE_ROW_KEY = re.compile(r"(?:名称|型号|品名|车牌号|编号)(?:$|[/（(])")
_TABLE_LOOKUP = re.compile(r"台账|工作表|表内|表里|表中|清单|年度检验|定期检验|年检|定检|\.xlsx?")
_TABLE_STATED = re.compile(r"表(?:格)?(?:内|里|中|上|的)|两张表|[各每]表")
_SHEET_ID_KEY = re.compile(r"编号|代码|型号|车牌")
_SHEET_ID = re.compile(r"(?=[a-z0-9.-]*[a-z])(?=[a-z0-9.-]*\d)[a-z0-9]+(?:[-.][a-z0-9]+)*")


def contains_label(query, label):
    """Match normalized cell labels without accepting a suffix of another ID."""
    if not label or label not in query:
        return False
    left = r"(?<![a-z0-9])" if label[0].isascii() and label[0].isalnum() else ""
    right = r"(?![a-z0-9])" if label[-1].isascii() and label[-1].isalnum() else ""
    return not (left or right) or bool(re.search(left + re.escape(label) + right, query))


def _normalize(s):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or "").casefold())
    text = re.sub(r"[－–—]", "-", text)
    text = re.sub(r"(?<=\d)号(?!(?:文|令))", "#", text)
    return (text.replace("外检", "外部检验").replace("内检", "内部检验")
            .replace("小时", "h").replace("年产能", "产能"))


def _terms(text):
    """Contiguous Chinese bi/trigrams; do not break Latin identifiers into digit pairs."""
    for word in _WORD.findall(text):
        if word.isascii():
            if len(word) >= 2:
                yield word
        else:
            for n in (2, 3):
                for i in range(len(word) - n + 1):
                    yield word[i:i+n]


def _cover_aliases(pool, by_name):
    # Use short cover titles only. A later reference to another report is not a title.
    aliases = {}
    seen = Counter()
    for c in pool:
        name = by_name[c.get("source", "")]
        seen[name] += 1
        if seen[name] > 10 or name in aliases or c.get("kind") != "paragraph":
            continue
        line = _normalize(c.get("text"))
        if len(line) <= 90 and re.search(r"(?:预评价报告|环境影响报告[书表]|安全设施设计专篇|应急(?:救援)?预案|现状评价报告)$", line):
            aliases[name] = line
    return aliases


def _document_groups(query, names, aliases=None):
    """Find document groups explicitly named in a question."""
    groups = []
    for title in _TITLE.findall(query):
        matches = set()
        if _FILE.search(title):
            matches = names & {title}
            if not matches:
                return [set()]
        elif len(title) > 1:
            matches = {name for name in names if title in name}
        if matches:
            groups.append(matches)
    if _EXCLUSIVE.search(query) and any(
        not any(title in name for name in names) for title in _TITLE.findall(query)
    ):
        return [set()]
    unquoted = _TITLE.sub(" ", query)
    explicit_files = [
        name for name in names
        if _FILE.search(name) and re.search(r"(?<![a-z0-9_./-])" + re.escape(name), unquoted)
    ]
    if not explicit_files and _FILE_REQUEST.search(unquoted):
        return [set()]
    groups.extend({name} for name in sorted(explicit_files))
    if groups and _EXCLUSIVE.search(query):
        return groups
    for name in explicit_files:
        unquoted = unquoted.replace(name, " ")
    # A review carries the report's genre in its filename. It cannot stand
    # in for the underlying report when the latter has a generic filename.
    reviews = {n for n in names if re.search(r"(?:评审|审查|复审|复查)(?:意见|文件)", n)}
    revisions = {n for n in names if re.search(r"(?:修改|整改|修订)说明", n)}
    bodies = {n for n in names - reviews - revisions if re.search(r"正文|设计专篇|设施设计", n)}
    if not groups and (reviews or revisions):
        wants_review = re.search(r"(?:评审|审查|复审|复查)(?:意见|会|文件)", unquoted)
        wants_body = re.search(r"(?:设计|报告)(?:文件|正文)|设计专篇", unquoted)
        if re.search(r"(?:修改|整改|修订)说明", unquoted):
            # A page reference in a change log points into the report. The
            # log itself is the evidence unless the user asks for both files.
            logs = (reviews | revisions) if wants_review else (revisions or reviews)
            if not _EXCLUSIVE.search(query) and wants_body and bodies and re.search(
                r"对照|对比|分别|两份|是否一致|[?;].*?(?:按|根据|查阅)(?:设计|报告)", unquoted
            ):
                return [bodies, logs]
            if wants_review or re.search(r"(?:按|根据|依据|查看|查阅|查)(?:照|本次|这份)?(?:修改|整改|修订)说明", unquoted):
                return [logs]
        if reviews and bodies and (wants_body or wants_review):
            return ([bodies] if wants_body else []) + ([reviews] if wants_review else [])
    # When there is exactly one company rulebook and one project report,
    # bind each subquestion to its named source. A generic mention of
    # "制度" in the report is insufficient on its own.
    handbooks = {name for name in names if re.search("制度汇编|规章汇编|管理手册", name)}
    reports = {name for name in names - handbooks if re.search("报告|评价|设计专篇", name)}
    if not groups and len(handbooks) == len(reports) == 1:
        specified = []
        if re.search(r"制度汇编|规章汇编|管理手册|(?:公司|厂内)[一-龥]{0,10}制度[中里内]", unquoted):
            specified.append(handbooks)
        if re.search(r"(?:(?:一|二|三|四|本)期|项目|综合分析|评价)报告|综合分析[中里内]", unquoted):
            specified.append(reports)
        if specified:
            return specified
    for labels in _GENRES:
        if any(label in unquoted for label in labels):
            matches = {name for name in names if any(label in name for label in labels)}
            if aliases:
                matches.update(name for name in names
                               if any(label in aliases.get(name, "") for label in labels))
            if matches:
                groups.append(matches)
    return groups


def _governing_report(query, names):
    """A leading ‘in the report’ names the source for the following lookups."""
    opening = re.split(r"[,。;?!:]", query, maxsplit=1)[0]
    quoted = re.search(r"《([^》]+)》(中|里|内)", opening)
    if quoted and opening.count("《", 0, quoted.end()) == 1:
        title = quoted[1]
        if _FILE.search(title):
            return names & {title}
        return {name for name in names if title in name}
    for labels in _GENRES:
        genre = "|".join(labels)
        location = re.search(rf"(?:{genre})(?:报告书?|文件)?(?:中|里|内)", opening)
        if location:
            prefix = opening[:location.end()]
            if any(other != labels and any(label in prefix for label in other) for other in _GENRES):
                return set()
            return {name for name in names if any(label in name for label in labels)}
    return set()


def _sds_groups(query, candidates, by_name):
    if not _SDS.search(query):
        return []
    aliases = {}
    for candidate in candidates:
        name = by_name[candidate.get("source", "")]
        text = candidate.get("text", "")[:400]
        # A materials list or an appendix mentioning an SDS is not itself an SDS.
        declared = _SDS_PRODUCT.findall(text) if _SDS.search(_normalize(text[:240])) else []
        if not declared and not _SDS.search(name):
            continue
        filename = _SDS.sub(" ", _FILE.sub("", name))
        filename_terms = re.findall(r"[\u3400-\u9fff]{2,}|[a-z][a-z0-9-]{2,}", filename)
        # Filenames frequently separate the product grade and name by an underscore.
        named_grades = [
            left + right for left, right in pairwise(filename_terms)
            if (_MODEL.fullmatch(left) and not right.isascii())
            or (not left.isascii() and _MODEL.fullmatch(right))
        ]
        terms = declared + filename_terms + named_grades
        for term in terms:
            alias = _normalize(term).strip("：:、_-")
            if len(alias) >= 2 and alias not in _SDS_GENERIC:
                aliases.setdefault(alias, set()).add(name)
    requests = [
        match for match in _SDS_REQUEST.finditer(query)
        if match["product"] not in _SDS_GENERIC and not _SDS_COUNT.fullmatch(match["product"])
    ]
    matches = []
    for request in requests:
        product = request["product"]
        exact = aliases.get(product) or aliases.get(_SDS_LOCATION.sub("", product))
        if exact:
            matches.append(exact)
        elif re.search(r"[、和及与]", product):
            matches.extend(
                aliases.get(part) or aliases.get(_SDS_LOCATION.sub("", part), set())
                for part in re.split(r"[、和及与]", product)
            )
    named = []
    for alias, sources in aliases.items():
        for match in re.finditer(re.escape(alias) + rf"(?:的|这份|该份)?(?:{_SDS_KIND})", query):
            if not any(request.start() <= match.start() < request.end() for request in requests):
                named.append((match.start(), match.end(), sources))
    matches.extend(
        sources for start, end, sources in named
        if not any(other_end == end and other_start < start for other_start, other_end, _ in named)
    )
    if not matches and not requests:
        plural = re.search(rf"{_SDS_COUNT.pattern}(?:{_SDS_KIND})\s*[,。:]", query)
        if plural:
            tail = query[plural.end():]
            product_mentions = [
                (match.start(), match.end(), sources) for alias, sources in aliases.items()
                for match in re.finditer(re.escape(alias) + r"(?=[“「\"、和及与的]|分别)", tail)
            ]
            matches.extend(
                sources for start, end, sources in product_mentions
                if not any(other_end == end and other_start < start
                           for other_start, other_end, _ in product_mentions)
            )
    return [group for group in matches if group] or ([set()] if requests else [])


def _scope(query, names, aliases=None):
    groups = _document_groups(query, names, aliases)
    return set().union(*groups) if groups else names


def _row_field_bonus(query, candidate):
    """Score co-occurring subject, qualifiers and requested columns within one record."""
    table = candidate.get("table_rows")
    if not table or candidate.get("table_overflow") or len(table) < 2:
        return 0
    header = [_normalize(k).split("(")[0] for k in table[0]]
    fields = {i for i, k in enumerate(header)
              if len(k) >= 2 and not k.isdecimal() and contains_label(query, k)}
    if not fields:
        return 0
    best = 0
    for row in table[1:]:
        if len(row) != len(header):
            continue
        anchors = {value for i, raw in enumerate(row) if i not in fields
                   and 3 <= len(value := _normalize(raw)) <= 48 and not value.isdecimal()
                   and contains_label(query, value)}
        if not anchors:
            continue
        # One cell can contain another key. Count that subject only once.
        distinct = sum(not any(k != s and k in s for s in anchors) for k in anchors)
        populated = sum(bool(row[i].strip()) and row[i].strip() not in {"-", "—", "/"} for i in fields)
        if populated:
            best = max(best, min(distinct, 3) * min(populated, 3))
    return min(18, 4 * best)


def _table_row_match(query, candidate):
    """Use complete values in identifying columns, including rows on continuation pages."""
    table = candidate.get("table_rows")
    values = []
    if table:
        header, *rows = table
        columns = [i for i, title in enumerate(header) if _TABLE_ROW_KEY.search(title.strip())]
        values = [row[i] for row in rows for i in columns if i < len(row)]
    if not values and "|" in candidate.get("text", ""):
        # An older continuation chunk can omit the header. Accept the name after
        # a serial number only when the line also contains other tabular values.
        for line in candidate["text"].splitlines():
            cells = [cell.strip() for cell in line.split("|")]
            if len(cells) >= 3 and re.fullmatch(r"\d+[.、]?", cells[0]):
                values.append(cells[1])
    return max(
        (len(value) for cell in values
         if 3 <= len(value := _normalize(cell)) <= 60 and not value.isdecimal()
         and contains_label(query, value)),
        default=0,
    )


def _matching_sheet_rows(query, candidates, ranks):
    """Prefer matching spreadsheet identities and cover the explicitly requested tabs."""
    if not _TABLE_LOOKUP.search(query):
        return []
    matching = []
    for candidate in candidates:
        tab = _normalize(candidate.get("sheet_name"))
        if not tab or not candidate.get("locator", "").startswith("xl/worksheets/"):
            continue
        fields = [part.partition("=") for part in candidate.get("text", "").split("|")]
        identifiers = set()
        for key, sep, value in fields:
            if sep and _SHEET_ID_KEY.search(key.rsplit("\n", 1)[-1]):
                value = _normalize(value)
                if _SHEET_ID.fullmatch(value) and re.search(
                    r"(?<![a-z0-9.-])" + re.escape(value) + r"(?![a-z0-9.-])", query
                ):
                    identifiers.add(value)
        if identifiers:
            wanted_fields = sum(bool(value.strip() and _normalize(key) in query)
                                for key, sep, value in fields if sep)
            matching.append((candidate, tab, identifiers, wanted_fields))
    if not matching:
        return []
    prefix = commonprefix(sorted({tab for _, tab, _, _ in matching}))

    def is_requested(tab):
        suffix = tab.removeprefix(prefix)
        return tab in query or (len(suffix) >= 2 and suffix in query)

    requested = [match for match in matching if is_requested(match[1])]
    ordered = sorted(requested or matching, key=lambda row: (
        len(row[2]), row[3], -ranks.get(row[0]["id"], len(ranks))
    ), reverse=True)
    first = {}
    other = []
    for item, tab, _, _ in ordered:
        key = (item.get("source"), item.get("document_revision"), tab)
        if key in first:
            other.append(item)
        else:
            first[key] = item
    return [*first.values(), *other]


def rerank(question, pool, hits, limit=8, *, warnings=None, _local=False):
    """Return only original pool objects; hits supply a rank hint, never content."""
    if limit <= 0 or not question.strip() or not pool:
        return []
    ranks = {h["id"]: i for i, h in enumerate(hits)}
    query = _normalize(question)
    names = {c.get("source", "") for c in pool}
    by_name = {n: _normalize(n) for n in names}
    normalized_names = set(by_name.values())
    governing = _governing_report(query, normalized_names)
    aliases = _cover_aliases(pool, by_name) if len(names) > 1 else {}
    groups = [governing] if governing else _document_groups(query, normalized_names, aliases)
    sds_scope = []
    if (governing and not _EXCLUSIVE.search(query) and
            not _TITLE.search(query) and len(_PART.split(query)) > 1):
        requested = _document_groups(query, normalized_names, aliases)
        if len(requested) > 1:
            groups = requested
            governing = set()
    if not _local and (not groups or groups == [set()]):
        from .qa_datasheet import datasheet_hits, quoted_sheet_lookup
        if not groups or quoted_sheet_lookup(query):
            sheets = datasheet_hits(question, pool, limit)
            if sheets is not None:
                return sheets
    if not groups:
        sds_scope = _sds_groups(query, pool, by_name)
        groups = sds_scope
    allowed = set().union(*groups) if groups else normalized_names
    candidates = [c for c in pool if by_name[c.get("source", "")] in allowed]
    if not candidates:
        return []
    sheet_matches = _matching_sheet_rows(query, candidates, ranks)
    if sheet_matches:
        # An exact equipment ID may answer only the first half. A separately
        # named rules tab has no equipment IDs. Match within the same workbook.
        other_tabs = set(_QUOTED_FIELD.findall(query))
        if other_tabs and query.count("?") >= 2 and limit > 1:
            first = sheet_matches[0]
            associated = [
                row for row in candidates if _normalize(row.get("sheet_name")) in other_tabs
                and row.get("sheet_name") != first.get("sheet_name")
                and all(first.get(k) is not None and first[k] == row.get(k)
                        for k in ("document_id","document_revision"))
                and any(len(val) >= 4 and val in query for pair in row["text"].split("|")
                        if (val := _normalize(pair.partition("=")[2])))
            ]
            if len(associated) > 1:
                # Do not mix a named subtype with its parent category.
                def subject(row):
                    return _normalize(row["text"].partition("=")[2].partition("|")[0])
                associated = [row for row in associated if subject(row) in query
                              and all(subject(other) in subject(row) for other in associated)]
            if len(associated) == 1 and associated[0] not in sheet_matches:
                return (sheet_matches + associated)[:limit]
        return sheet_matches[:limit]
    # Preserve the existing exact product-code scope and project-use split.
    if _CODE.search(query) and not sds_scope:
        return sorted((c for c in candidates if c["id"] in ranks),
                      key=lambda c: ranks[c["id"]])[:limit]

    query_body = _TITLE.sub(" ", query) if not governing and allowed != normalized_names else query
    if "设计文件" in query_body and len(allowed) == 1:
        # The introductory scope is not part of the fact being requested.
        query_body = re.sub(r"^(?:[^?。;]{0,35},)?(?:按|根据)?设计文件(?:认为|的[^,?]{1,10},)?", "", query_body)
    if sds_scope:
        query_body = _SDS.sub(" ", _SDS_REQUEST.sub(" ", query_body))
    parts = [q for q in _PART.split(query_body) if q]
    topics = [set(_terms(_OMIT.sub(" ", q))) for q in parts]
    wanted = set().union(*topics)
    focus = {}
    unique_aspect = {}
    for part, topic in zip(parts, topics):
        scoped = _scope(part, allowed, aliases)
        for name in scoped:
            focus.setdefault(name, set()).update(topic)
            if scoped != allowed:
                unique_aspect.setdefault(name, set()).update(topic)
    if len(groups) > 1 and not sds_scope:
        # Source labels route the question. Do not reward boilerplate mentioning
        # the report genre over a passage containing the requested facts.
        labels = {term for group in _GENRES for label in group if label in query
                  for term in _terms(label)}
        wanted -= labels
        for words in [*focus.values(), *unique_aspect.values(), *topics]:
            words -= labels
    if len(allowed) <= 1 or all(t == wanted for t in focus.values()):
        focus.clear()
    # Document names are useful for routing (in particular for SDS files), but
    # repeated project names should not dominate the score of individual paragraphs.
    title_terms = {name: wanted.intersection(_terms(name)) for name in allowed}
    repeated = set.intersection(*title_terms.values()) if title_terms else set()
    if len(wanted - repeated) >= 2:
        wanted -= repeated

    if focus:
        # Avoid preferring a file just because the project spelling mirrors one
        # filename more closely than its counterpart in a comparison question.
        wanted -= set().union(*title_terms.values())
    if focus:
        # A follow-up addressed to only one source must not be crowded out by the
        # shared comparison topic, even when the latter has many more keywords.
        frequency = Counter(term for words in focus.values() for term in words)
        for aspect in unique_aspect.values():
            aspect.difference_update(t for t in tuple(aspect) if frequency[t] > 1)
    df = Counter()
    rows = []
    for i, c in enumerate(candidates):
        body = _normalize(c.get("text", ""))
        heading = _normalize(c.get("source_heading", ""))
        sheet = _normalize(c.get("sheet_name", ""))
        match = wanted.intersection(_terms(body))
        context = wanted.intersection(_terms(heading + " " + sheet)) - match
        prior = ranks.get(c["id"])
        if not match and not context and prior is None:
            continue
        df.update(match | context)
        rows.append((i, match, context, body, heading, prior))
    if not rows:
        return []
    idf = {t: 1 + math.log((len(candidates) + 1) / (n + 1)) for t, n in df.items()}

    for term in idf:
        if _IDENTIFIER.fullmatch(term):
            idf[term] *= 5

    def weight(tokens):
        return math.fsum(idf.get(t, 0) for t in tokens)

    scores = {}
    row_matches = {}
    dates = set(_YEAR_MONTH.findall(query)) if len(groups) > 1 else set()
    date_lookup = bool(governing and _ASKS_DATE.search(query))
    cited_titles = _TITLE.findall(query) if date_lookup else []
    sds_sections = set(_SDS_SECTION.findall(query)) if sds_scope else set()
    sds_fields = _QUOTED_FIELD.findall(query) if sds_scope else []
    sds_field_start = re.compile(r"^(?:" + "|".join(map(re.escape, sds_fields)) + r")(?=[:(/])") if sds_fields else None
    from .qa_signals import bonus, requested_signals
    signals = requested_signals(query)
    row_query = _TITLE.sub(" ", query_body)
    for i, match, context, body, heading, prior in rows:
        c = candidates[i]
        source = by_name[c.get("source", "")]
        # A tab name identifies the row's business context, unlike a generic parent heading.
        context_weight = 0.85 if c.get("sheet_name") else 0.35
        scope = focus.get(source)
        if scope:
            raw = weight(match & scope) + 0.15 * weight(match - scope) + 0.85 * weight(context & scope)
        else:
            raw = weight(match) + context_weight * weight(context)
        if dates.intersection(_YEAR_MONTH.findall(body)):
            raw *= 1.45
        if date_lookup and _YEAR_MONTH.search(body):
            raw += 4 + 6 * any(title in body for title in cited_titles)
        if sds_sections or sds_field_start:
            lines = [_normalize(line) for line in c.get("text", "").splitlines()]
            if any(section[0] in sds_sections for line in lines
                   if (section := _SDS_SECTION.match(line))):
                raw = 6 + 1.5 * raw
            # PDF values can appear in side-by-side columns on one extracted line.
            if sds_field_start and any(
                sds_field_start.match(_normalize(cell))
                for line in c.get("text", "").splitlines() for cell in re.split(r"\s{2,}", line)
            ):
                raw = 10 + 1.5 * raw
        if _AMOUNT.search(query) and _UNITS.search(body):
            raw *= 1.25
            if c.get("table_caption") and wanted.intersection(_terms(_normalize(c["table_caption"]))):
                raw *= 1.6
        if c.get("sheet_name"):
            # A date in a future inspection column is not the date of the recorded event.
            if any(("日期=" + t) in body and ("下次检验日期=" + t) not in body
                   for t in match if t.isdigit() and len(t) == 4):
                raw *= 1.3
            if "日期=" in body and "检验" in query and _normalize(c["sheet_name"])[-4:] in query:
                raw *= 1.3
            if any(_IDENTIFIER.fullmatch(t) and t[0].isalpha() for t in match):
                raw *= 3
        raw /= (1 + len(body) / 350) ** 0.22
        if "类比" not in query and ("类比" in heading or "类比项目" in body):
            raw *= 0.2
        if body == heading.split("/")[-1] or re.match(r"^(?:表|图)\d[\d.-]+[^。|]{0,55}$", body):
            raw *= 0.22
        if prior is not None:
            raw += min(5, math.log1p(len(candidates)) / 2) / (1 + prior / 8)
        if not focus:
            raw *= 1 + 0.35 * min(len(title_terms[source] - repeated), 6)
        elif unique_aspect.get(source):
            raw += min(raw * 0.75, 1.5 * weight(match & unique_aspect[source]))
        # Table-of-contents leaders repeat the exact search terms, with
        # no corresponding findings. Do not treat page numbers as values.
        if ((c.get("locator") or "").startswith("page[")
                and not re.search("目录|章节索引|哪一页|页码", query)
                and len(re.findall(r"(?:\.{5,}|…{3,})\s*\d{1,4}(?:\s|$)", c["text"])) >= 2):
            raw *= 0.04
        raw += bonus(signals, body, match, c)
        raw += _row_field_bonus(row_query, c)
        row_match = _table_row_match(row_query, c)
        if row_match:
            raw += 4 + min(row_match, 12)
            row_matches[i] = row_match
        scores[i] = (raw, match, source)

    # Greedy coverage: resolve a second aspect or source before repeating an
    # answer, but do not displace a much more relevant first passage.
    covered = set()
    sources = set()
    result = []
    selected = set()
    scores = {k: v for k, v in scores.items() if v[0] > 0}
    top = max((v[0] for v in scores.values()), default=0)

    def utility(i):
        score, match, source = scores[i]
        if covered:
            score += 0.7 * weight(match - covered)
            for j in (i + 1, i - 1):
                if j in selected and all(candidates[j].get(k) == candidates[i].get(k)
                                         for k in ("document_id", "source", "document_revision")):
                    score *= 1.15
                    break
            if source not in sources and len(allowed) < len(names):
                score *= 1.25
        return score, -i

    # Reserve a relevant passage for each separately named document group before
    # filling the remaining slots. The downstream answer window uses the first few.
    distinct_groups = {frozenset(group) for group in groups if group}
    starters = []
    if len(distinct_groups) > 1:
        table_requested = bool(_TABLE_STATED.search(query))
        for group in sorted(distinct_groups, key=lambda names: sorted(names)):
            matching = [
                i for i, (_, match, source) in scores.items()
                if source in group and match.intersection(focus.get(source) or wanted)
            ]
            if matching:
                # A long subquestion on one file can dominate even the first
                # result for another. Prefer matches on that file's own terms.
                scoped = [i for i in matching if scores[i][1] & unique_aspect.get(scores[i][2], set())]
                eligible = scoped or matching
                def within_source(i):
                    _, match, source = scores[i]
                    informative = unique_aspect.get(source, set()) - {"建议在", "建议", "议在", "要求", "规定", "提出", "写明"}
                    own = weight(match & informative)
                    if "几个月" in informative and re.search(
                        r"(?:[1-9]|1[0-2])(?:月)?[-~至—](?:[1-9]|1[0-2])月",
                        _normalize(candidates[i].get("text")),
                    ):
                        own *= 2
                    return table_requested and i in row_matches, own if "几个月" in informative else 0, utility(i)

                starters.append(max(eligible, key=within_source))
        starters = sorted(set(starters), key=utility, reverse=True)[:limit]
    all_scores = scores
    scores = {i: row for i, row in scores.items() if row[0] >= top * 0.14 or i in starters}

    shortlist = scores.copy()
    ordered = []
    for index in range(min(limit, len(scores))):
        best = starters[index] if index < len(starters) else max(scores, key=utility)
        _, match, source = scores.pop(best)
        ordered.append(best)
        selected.add(best)
        covered.update(match)
        sources.add(source)
    from .qa_refine import recover, semantic_order

    if (not _local and len(starters) == len(distinct_groups) == 2 and focus
            and limit >= 6 and all(len(g) == 1 for g in distinct_groups)):
        # A long first question can dominate the shared list. Re-evaluate
        # each side independently with its own corpus frequencies.
        positions = {c["id"]: i for i, c in enumerate(candidates)}
        sides = []
        for group in sorted(distinct_groups, key=sorted):
            local = [c for c in candidates if by_name[c.get("source", "")] in group]
            local_hits = rerank(question, local, hits, limit // 2 + 1, _local=True)
            sides.append([positions[h["id"]] for h in local_hits
                          if positions[h["id"]] in all_scores and positions[h["id"]] not in ordered[:3]])
        balanced = [i for pair in zip_longest(*sides) for i in pair if i is not None]
        ordered = list(dict.fromkeys(ordered[:3] + balanced + ordered))[:limit]
        # When both questions repeat a subject, each source should actually
        # discuss it. A generic title mentioning only the report type is weak.
        shared = {t for t in set.intersection(*focus.values()) if len(t) >= 3
                  and sum(t in topic for topic in topics) >= 2}
        if len(shared) >= 2:
            for slot, first in enumerate(starters):
                source = all_scores[first][2]
                if all_scores[first][1] & shared:
                    continue
                pairs = []
                for j in ordered:
                    if all_scores[j][2] != source or not candidates[j].get("source_heading"):
                        continue
                    for i in (j - 1, j + 1):
                        if i not in all_scores or len(all_scores[i][1] & shared) < 2:
                            continue
                        if all(candidates[j].get(k) is not None and candidates[j][k] == candidates[i].get(k)
                               for k in ("document_id", "document_revision", "source", "source_heading")):
                            pairs.append((i, j))
                if not pairs:
                    continue
                best, neighbor = max(pairs, key=lambda pair: all_scores[pair[0]][0])
                starters[slot] = best
                ordered = list(dict.fromkeys(starters + [neighbor] + ordered))[:limit]
    extra = recover(topics, all_scores, ordered, weight, limit)
    extra = extra[:limit - len(starters)]
    if extra:
        keep = max(len(starters), min(3, limit - len(extra)))
        ordered = (ordered[:keep] + extra + ordered[keep:])[:limit]
    if _local:
        return [candidates[i] for i in ordered]
    ordered, warning = semantic_order(question, candidates, shortlist, ordered,
                                      set(starters + extra))
    if warning and warnings is not None:
        warnings.append(warning)
    result = [candidates[i] for i in ordered]
    if len(starters) > 1 and "最大" in query and _AMOUNT.search(query):
        # A numeric total may sit directly before the paragraph detailing
        # the other measure. Bind both to the same file and revision.
        for i in starters:
            if not i or not all(candidates[i].get(k) is not None and
                                candidates[i][k] == candidates[i-1].get(k)
                                for k in ("document_id", "document_revision", "source")):
                continue
            prev = candidates[i-1]
            total = re.search(r"最大([\u4e00-\u9fff]{2,10}?)为[\d.]+", _normalize(prev["text"]))
            if total and total[1] in query and _UNITS.search(_normalize(prev["text"])):
                result = list({c["id"]: c for c in [*result[:2], prev, *result]}.values())[:limit]
                break
    if "落款" in query and limit >= 2:
        # Require a standalone date below the requested heading. A date
        # embedded in the narrative may describe a different event.
        for i in ordered:
            anchor = candidates[i]
            title = _normalize(anchor["text"])
            if not 4 <= len(title) <= 50 or title[-4:] not in query:
                continue
            found = False
            for row in candidates[i+1:i+7]:
                if not all(anchor.get(k) is not None and anchor[k] == row.get(k)
                           for k in ("document_id", "document_revision", "source")):
                    break
                if re.fullmatch(r"(?:19|20)\d\d年\d{1,2}月\d{1,2}日", _normalize(row["text"])):
                    found = True
                    result = list({c["id"]:c for c in [result[0],anchor,row,*result]}.values())[:limit]
                    break
            if found:
                break
    # A substep in a multi-line section may be identified only by a
    # preceding line marker. Never step across a new section or revision.
    if result and limit > 1 and re.search(r"[a-z0-9]线",query):
        anchor = result[0]
        pos = next(i for i,row in enumerate(candidates) if row is anchor)
        for lead in reversed(candidates[max(0,pos-8):pos]):
            if not all(anchor.get(k) is not None and anchor[k]==lead.get(k)
                       for k in ("document_id","document_revision","source_heading")):
                break
            mark = re.fullmatch(r"(?:\(?\d+\))?([a-z0-9#-]{2,12}线):",_normalize(lead["text"]))
            if mark:
                if mark[1] in query and lead not in result:
                    result = [dict(anchor,line_context_id=lead["id"]),lead,*result[1:]][:limit]
                break
    from .qa_packing import recover_labeled_fields
    result = recover_labeled_fields(question, candidates, result, limit)
    from .qa_signals import prioritize
    result = prioritize(question, result, limit)
    if aliases and len({c.get("source") for c in result}) > 1:
        # Only propagate a fixed genre, never the cover text. Avoid associating
        # a title with another file or revision sharing the same basename.
        labels = {}
        for name, title in aliases.items():
            docs = {(c.get("document_id"), c.get("document_revision")) for c in candidates
                    if by_name[c.get("source", "")] == name}
            genres = [group[0] for group in _GENRES if any(term in title for term in group)]
            if len(docs) == len(genres) == 1 and None not in next(iter(docs)):
                labels[name] = genres[0]
        result = [dict(c, qa_source_genre=labels[name]) if (name := by_name[c.get("source", "")]) in labels
                  else c for c in result]
    if (2 <= len(starters) == len(distinct_groups) <= 3
            and all(len(group) == 1 for group in distinct_groups)
            and not sds_scope and not row_matches):
        # Carry the authorized, separately named document selections through
        # the prompt budget. Never add an index-only or ambiguous source.
        planned = {candidates[i]["id"] for i in starters}
        scoped = [c for c in result if c["id"] in planned]
        if (len(scoped) == len(planned) and all(
                c.get("library") == "internal" and c.get("document_id") and c.get("document_revision")
                and c.get("locator", "").startswith(("page[", "body["))
                and not c.get("article_label") for c in scoped)
                and len({c["document_id"] for c in scoped}) == len(planned)
                and all(len({(r.get("document_id"), r.get("document_revision")) for r in candidates
                             if r.get("source") == c["source"]}) == 1 for c in scoped)):
            result = [dict(c, qa_named_source=True) if c["id"] in planned else c for c in result]
    return result
