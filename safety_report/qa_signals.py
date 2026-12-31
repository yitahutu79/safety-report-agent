"""Question-conditioned passage ranking for measurements and explicit findings.

These signals only move evidence. They never assign a value, infer a legal
consequence, or establish whether a reported result is correct.
"""

import re

from .qa_ranking import _normalize, _terms

# Use the NFKC form of superscripts, degree signs and unit names.
_MEASURES = [
    (
        re.compile(ask),
        re.compile(r"(?:\d(?:\.\d+)?|[两一二三四五六七八九十半])(?:" + unit + ")"),
    )
    for ask, unit in (
        ("温度|气温|多少度|几度", "°c|摄氏度"),
        ("压力|压强|水压|气压", "[kmg]?pa|兆帕|千帕|巴"),
        (
            "时长|时限|多久|多少分钟|几分钟|几h|多长时间|时间.{0,6}范围",
            "分钟|秒|h(?![a-z])|天|个工作日|个?月内",
        ),
        (
            "流量|用气量|用水量|通风量|供水量|风量",
            "(?:n?m3|l|升|立方米)/(?:h|s|min|秒|分)",
        ),
        ("速度|限速|时速", "(?:km|m)/(?:h|s|min)"),
        ("功率", "(?:[km]?w|千瓦)(?![a-z])"),
        ("电压", "(?:kv|v|伏)(?![a-z])"),
        ("容积|容量|多少升|多少立方", "升|l(?![a-z/])|m3(?!/)|立方米"),
        ("浓度|含量|占比", "%|ppm|[μm]?g/(?:m3|l)"),
    )
]
_FINDING = re.compile(r"是否(构成|属于|满足|符合|涉及|达到|存在)([一-龥]{2,16})")
_REPORT_TIME = re.compile(r"上报|报告|报送|告知|通报|通知|报备")
_DURATION = re.compile(r"(?:\d|半|[一二三四五六七八九十])(?:分钟|h|个?工作日|天|日)内")


def requested_signals(query):
    fields = [value for key, value in _MEASURES if key.search(query)]
    finding = _FINDING.search(query)
    predicate = None
    if finding and re.search("结论|判断|一致|相同|两份", query):
        target = re.split("的|进行|情况|判断|是否|结论", finding[2])[0]
        if len(target) >= 3:
            predicate = re.compile(
                r"(?:本|该|经|综上|公司|项目|企业|单位|工程|设施|单元|厂区|现场)"
                r"[^。;?]{0,40}(?:不|未|没|已|均|为)?"
                + finding[1]
                + "[一-龥]{0,12}"
                + target
                + r"(?=$|[。,;])"
            )
    deadlines = bool(
        _REPORT_TIME.search(query) and re.search("多久|时限|多长时间|几分钟", query)
    )
    return fields, predicate, deadlines


def bonus(signals, body, match, row):
    fields, predicate, deadlines = signals
    if not match or row.get("article_label") or row.get("sheet_name"):
        return 0
    if (
        predicate
        and predicate.search(body)
        and not re.search("如果|是否|若|一旦|可能", body)
    ):
        return 42
    if deadlines and _REPORT_TIME.search(body) and _DURATION.search(body):
        return 26
    if len(fields) < 2 or len(body) > 480 or len(match) < 2:
        return 0
    found = sum(bool(p.search(body)) for p in fields)
    return 12 * found if found >= 2 else 0


def prioritize(question, hits, limit):
    """Retain an explicit finding for both sides ahead of definitions.

    For a pair of timing questions prefer two timed actions in the same
    section over material that only mentions the action. Do not crop evidence.
    """
    if (
        len(hits) < 2
        or limit < 2
        or any(
            h.get("article_label") or h.get("qa_block_ids") or h.get("sheet_headers")
            for h in hits
        )
    ):
        return hits
    q = _normalize(question)
    fields, predicate, deadlines = requested_signals(q)
    if not predicate and not deadlines and len(fields) < 2:
        return hits
    groups = {
        (h.get("document_id"), h.get("document_revision"), h.get("source"))
        for h in hits
    }
    if any(None in g for g in groups):
        return hits
    matches = []
    terms = set(_terms(q))
    for h in hits:
        body = _normalize(h["text"])
        if bonus(
            (fields, predicate, deadlines), body, terms.intersection(_terms(body)), h
        ):
            matches.append(h)
    if not matches:
        return hits
    if predicate and len(groups) == 2:
        chosen = [h for h in matches if predicate.search(_normalize(h["text"]))]
        if len(chosen) == len({h["document_id"] for h in chosen}) == 2:
            return list({h["id"]: h for h in [*chosen, *hits]}.values())[:limit]
    if len(groups) == 1 and not predicate:
        if deadlines:
            timed = [h for h in matches if _DURATION.search(_normalize(h["text"]))]
            if (
                len(timed) == 2
                and timed[0].get("source_heading")
                and (timed[0]["source_heading"] == timed[1].get("source_heading"))
            ):
                return timed + [h for h in hits if h not in timed]
        elif len(matches) == 1 and len(fields) >= 2:
            h = matches[0]
            if all(p.search(_normalize(h["text"])) for p in fields):
                return [h] + [other for other in hits if other != h]
    return hits


def focus_values(question, packed):
    """Limit interference between conditions in a single document.

    Never collapse an ambiguous range, a table lookup, or a multi-source
    request. Preserve the original wording, units and inclusive boundaries.
    """
    if len(packed) < 2 or any(
        h.get("article_label")
        or h.get("sheet_headers")
        or h.get("qa_block_ids")
        or h.get("library") == "public"
        or not h.get("document_revision")
        or not h.get("document_id")
        or not h.get("source")
        for h in packed
    ):
        return packed
    if (
        len({(h["document_id"], h["document_revision"], h["source"]) for h in packed})
        > 1
    ):
        return packed
    q = _normalize(question)
    if re.search("全部|所有|汇总|逐条|对照|比较|对比|分别列出|表中|相同|不同", q):
        return packed
    fields, _, deadlines = requested_signals(q)
    first = packed[:2]
    paragraphs = [_normalize(h["text"]) for h in first]
    if (
        first[0].get("source_heading")
        and first[0]["source_heading"] == first[1].get("source_heading")
        and not any(h.get("table_rows") for h in first)
    ):
        if (
            deadlines
            and len(re.findall(r"多久|时限|多长时间|几分钟", q)) >= 2
            and all(_REPORT_TIME.search(t) and _DURATION.search(t) for t in paragraphs)
            and not any(_DURATION.search(_normalize(h["text"])) for h in packed[2:])
            and not re.search("哪些|什么内容|职责|方式|流程|范围", q)
        ):
            return first
        if (
            len(fields) == 2
            and re.search("前者|后者|各自|分别", q)
            and re.search("来源|哪儿来|哪里来|哪里供|谁供", q)
            and all(re.search("由|提供|供给|来自|来源", t) for t in paragraphs)
            and all(sum(bool(p.search(t)) for t in paragraphs) == 1 for p in fields)
            and all(any(p.search(t) for p in fields) for t in paragraphs)
            and not re.search("型号|规格|理化|参数|性质|临界", q)
        ):
            return first
    return packed
