"""Recover missing subquestions in the same authorized Word revisions."""

import re
from pathlib import Path

from .qa_ranking import _normalize, _terms

_BREAK = re.compile(r"[。?,;、]")
_DATE = re.compile(r"\d{1,2}月\d{1,2}日|\d{4}[-./]\d{1,2}[-./]\d{1,2}")
_GAP = re.compile(r"缺|遗漏|漏交|未交|补交|待补|补录|补齐")
_DECISION = re.compile(r"同意|准予|暂缓|不予|驳回|批准|暂停|延期|通过|拒绝|取消")
_ZONE = re.compile(r"(?<![a-z0-9])[a-z0-9]{1,5}(?:区|组|段|线|栋|号|库|站|排|班)")
_ID = re.compile(r"(?<![a-z0-9])[a-z]+-?\d+[a-z0-9-]*")
_DOC = re.compile(r"body\[\d+\]")


def _scope(row):
    return row.get("document_id"), row.get("document_revision"), row.get("source")


def _eligible(row):
    return (
        row.get("library") == "internal"
        and all(_scope(row))
        and _DOC.fullmatch(row.get("locator", ""))
        and not any(
            row.get(k)
            for k in (
                "article_label",
                "qa_block_ids",
                "qa_datasheet",
                "qa_transport",
                "cell_address",
                "sheet_headers",
                "previous_clause_id",
                "table_overflow",
            )
        )
    )


def supplement(question, pool, hits, limit, trace):
    """Add at most two original passages for gaps left after reranking.

    Never expand the set of files or revisions. Run only on sparse results,
    keeping all existing candidates and their original order.
    """
    if not hits or len(hits) >= limit or not all(map(_eligible, hits)):
        return hits
    q = _normalize(question)
    parts = [s for s in _BREAK.split(q) if len(s) >= 4]
    if len(parts) < 2 or len(q) > 1024:
        return hits
    gap_day = _GAP.search(q) and re.search("哪一?[天日]|日期|几号", q)
    actions = set(re.findall(r"([一-龥]{2})(?:结论|结果|决定|意见)", q))
    zones = set(_ZONE.findall(q))
    # An identifier in an earlier clause is not necessarily the requested
    # identifier for a different action in a later question.
    separate = _ID.search(q) and re.search(
        r"哪(?:个|一|些)|什么|多少|几[天台套]", parts[-1] + parts[-2]
    )
    if not (gap_day or actions or separate):
        return hits
    scopes = {_scope(h) for h in hits}
    named = {
        s
        for s in scopes
        if len(Path(s[2]).stem) >= 3 and _normalize(Path(s[2]).stem) in q
    }
    if named:
        scopes = named
    used = {h["id"] for h in hits}
    words = set(_terms(q))
    known = set().union(*(set(_terms(_normalize(h["text"]))) for h in hits))
    choices = {}
    for row in pool:
        if (
            row["id"] in used
            or _scope(row) not in scopes
            or not _eligible(row)
            or row.get("table_rows")
            or row.get("kind") != "paragraph"
            or not 10 <= len(row["text"]) <= 460
        ):
            continue
        text = _normalize(row["text"])
        matched = set(_terms(text)) & words
        if not matched or (
            text.endswith(_normalize(Path(row["source"]).stem))
            and not re.search("[。;，,]", text)
        ):
            continue
        signals = []
        if gap_day and any(
            _GAP.search(s) and _DATE.search(s) for s in _BREAK.split(text)
        ):
            signals.append("date")
        if actions and any(
            _DECISION.search(s)
            and (not zones or zones.intersection(_ZONE.findall(s)))
            and any(a in s for a in actions)
            for s in re.split(r"[。;]", text)
        ):
            signals.append("decision")
        if (
            separate
            and len(matched) >= 4
            and any(
                len(w) >= 3
                and w.isalpha()
                and not w.isascii()
                and any(w in p and not _ID.search(p) for p in parts[1:])
                for w in matched - known
            )
        ):
            signals.append("clause")
        for signal in signals:
            score = (len(matched - known), len(matched))
            if signal not in choices or score > choices[signal][0]:
                choices[signal] = score, row
    extra = []
    for key in ("date", "decision", "clause"):
        if key not in choices:
            continue
        row = choices[key][1]
        if row["id"] not in used:
            extra.append(dict(row, qa_followup=key))
            used.add(row["id"])
        if len(extra) == min(2, limit - len(hits)):
            break
    if not extra:
        return hits
    trace["followup"] = [h["qa_followup"] for h in extra]
    return [*hits, *extra]


# Related identifiers are not interchangeable. Keep the user-visible gap
# specific without copying untrusted question or document text.
_FIELDS = {
    "序列号": r"序列号|序号编码|机身号|出厂编?号|serial\s*(?:no|number)|\bs/?n\b",
    "批号": r"批号|批次号|批次编号|lot\s*(?:no|number)",
    "资产编号": r"资产(?:编[号码]|代码|号)",
    "合同编号": r"合同(?:编[号码]|号)",
}
_LATER = re.compile(r"后续|后来|下一?次|第二次|再一次")
_PLANNED = re.compile(r"暂[排定]|拟于|拟定|计划|预计|预定")
_COMPLETED = re.compile(
    r"已于|提前|按期|如期|实际|最终|改期|另行|另于|随后|重新|第二次|后续"
)

# A matching topic alone is not an answer to a request for a specific identifier.
# Suppress this reminder when the excerpt names the field, uses a common alias
# or contains an unlabelled code that needs human interpretation.
_IDENTIFIERS = {
    "车辆牌照号码": (r"车牌(?:号|号码)|牌照号", r"车牌|牌照|车号|号牌|车辆编号"),
    "交易流水号": (r"流水(?:编)?号", r"流水|交易号|参考号|回单号|凭证号|交易编号"),
    "发票号码": (r"发票号(?:码)?", r"发票(?:编)?号|票号|票据号码"),
    "运单编号": (r"运单号|物流单号|快递单号", r"运单|快递单|物流单|货单号|托运单"),
    "证书编号": (r"证书(?:编)?号", r"证书号|证书编号|证号|证件号|发证编号"),
}


def omitted_identifier(question, answer):
    """Keep verified facts, add only a scoped gap for an unanswered value."""
    if (
        answer.get("missing")
        or not answer.get("paragraphs")
        or not answer.get("sent_evidence")
        or re.search(
            "是否|如何|怎么|格式|要求|规则|含义|作用|无需|不用|不问|不需要|不要|除外|无需列|仅查|只查|仅问|只问",
            question,
        )
    ):
        return None
    body = "\n".join(p["text"] for p in answer["paragraphs"])
    excerpt = "\n".join(p["text"] for p in answer["sent_evidence"])
    if re.search("无法|未说明|不详|未载|未见|未提供|缺少|不能确认", body):
        return None
    if re.search(
        r"[a-zA-Z][- ]?[0-9a-zA-Z]{4,}|(?<!\d)\d{5,}(?!\d|(?:\.\d+)?\s*元)|[零〇一二三四五六七八九]{4,}",
        body + "\n" + excerpt,
    ):
        return None
    gaps = []
    for label, (requested, aliases) in _IDENTIFIERS.items():
        match = re.search(requested, question)
        if not match or re.search(aliases, excerpt + "\n" + body):
            continue
        if re.match(
            r"(?:码)?(?:是|为|有|具体)?(?:多少|什么|哪个|哪一个|[？?。！!]|$)",
            question[match.end() :],
        ):
            gaps.append(label)
    if not gaps:
        return None
    if (
        "交易流水号" in gaps
        and re.search(r"实际.{0,8}(?:到账|入账)|(?:到账|入账).{0,5}实际", question)
        and re.search(r"哪天|何时|日期|几号|时间", question)
        and _PLANNED.search(body)
        and not re.search("到账|入账|收讫|收款日期|收款时间", excerpt + body)
    ):
        gaps.insert(0, "实际到账日期")
    return "本次引用的片段无法确认" + "和".join(gaps) + "。"


def conflicting_obligation(paragraphs):
    """Detect a bare, opposite obligation attributed to a shared source.

    Do not infer the correct side. Separate reports or conditions may disagree.
    """
    seen = {}
    for p in paragraphs:
        text = _normalize(p["text"]).rstrip("。.")
        m = re.fullmatch(
            r"([\w-]{2,30}?)(不需要|无需|不必|必须|需要|须)([\w-]{3,70})", text
        )
        if not m or re.search(
            "若|如果|可能|除非|视情况|规定|记载|写明|表示|认为|建议|根据|按照|当时|并非|不是|是否|曾经|无需|需要|必须",
            m[1] + m[3],
        ):
            continue
        negative = m[2] in ("不需要", "无需", "不必")
        ids = set(p["evidence_ids"])
        if ids & seen.get((m[1], m[3], not negative), set()):
            return True
        seen.setdefault((m[1], m[3], negative), set()).update(ids)
    return False


def unsupported_substitution(question, answer):
    """Reject a substituted field or earlier result, not an explicit gap."""
    if not answer["paragraphs"] or answer["missing"]:
        return None
    text = "".join(p["text"] for p in answer["paragraphs"])
    if re.search(r"不详|未载|未提供|缺少|未见|未明确|未提|不能确定|无法", text):
        return None
    cited = "\n".join(r.get("text", "") for r in answer.get("sources", []))
    if not cited:
        return None
    requested = [
        k
        for k, pattern in _FIELDS.items()
        if re.search(pattern, question, re.IGNORECASE)
    ]
    if len(requested) == 1 and len(answer["paragraphs"]) == 1:
        field = requested[0]
        if (
            not re.search(_FIELDS[field], cited, re.IGNORECASE)
            and any(
                re.search(p, text, re.IGNORECASE)
                for k, p in _FIELDS.items()
                if k != field
            )
            and not re.search(r"分别|是否相同|一致|区分|等同|比较|区别", question)
        ):
            return f"所引资料只能证明其他编号，无法据此核实所问的{field}。"
    # When the only subsequent event in evidence is a plan, a dated earlier
    # result cannot by itself establish actual attendance or a later outcome.
    if not (
        _LATER.search(question)
        and re.search("实际|举行|进行|召开", question)
        and re.search("哪天|日期|何时|几号|什么时候", question)
        and re.search("通过|结果|结论|过没过|合格", question)
        and not _COMPLETED.search(text)
    ):
        return None
    evidence = answer.get("sent_evidence") or answer.get("sources", [])
    clauses = [
        s for row in evidence for s in re.split(r"[。，,;；\n]", row.get("text", ""))
    ]
    plans = [s for s in clauses if _LATER.search(s) and _PLANNED.search(s)]
    if len(plans) != 1 or any(_COMPLETED.search(s) for s in clauses if s not in plans):
        return None

    def dates(s):
        return [
            tuple(map(int, m))
            for m in re.findall(r"(\d{4})年(\d{1,2})月(\d{1,2})日", s)
        ]

    future = dates(plans[0])
    earlier = [d for s in clauses if s not in plans for d in dates(s)]
    if (
        len(future) == 1
        and earlier
        and max(earlier) < future[0]
        and any(d in earlier for d in dates(text))
    ):
        return "所引记录中后续安排为计划，无法据此核实后续事件的实际日期和结论。"
    return None


def revision_views(question, hits, chosen):
    """Attach an ordered version table and its adoption note for a shared object.

    Only promote records already retrieved for a compound request. The reader
    decides which version applies from the original note, never the sort order.
    """
    q = _normalize(question)
    if (
        not re.search("变更后|调整后|修订后|现行|最新版", q)
        or not re.search("一共|合计|累计|缺几|缺口|相差|差额|还差", q)
        or re.search("仅查|只看|只查|仅凭|仅依据|不要参考|不使用", q)
        or not all(map(_eligible, hits))
    ):
        return []
    original = {_scope(row) for row in chosen}
    anchors = {
        value
        for row in chosen
        for data in (row.get("table_rows") or [])[1:]
        for cell in data
        if 4 <= len(value := _normalize(cell)) <= 40
        and value in q
        and not value.isdecimal()
    }
    if not anchors:
        return []
    views = []
    for item in hits:
        rows = item.get("table_rows")
        if not rows or _scope(item) in original:
            continue
        editions = set(re.findall(r"[a-z0-9]+版", "|".join(map(_normalize, rows[0]))))
        if len(editions) < 2 or not any(
            anchors.intersection(map(_normalize, row)) for row in rows[1:]
        ):
            continue
        notes = [
            row
            for row in hits
            if _scope(row) == _scope(item)
            and row.get("kind") == "paragraph"
            and len(row["text"]) <= 340
            and re.search("作废|撤回|执行|采用|生效|替代", row["text"])
            and any(code in _normalize(row["text"]) for code in editions)
        ]
        if len(notes) == 1:
            views.append((item, notes[0]))
    return list(views[0]) if len(views) == 1 else []


_PROJECT_KEY = re.compile(
    r"(?:^|[\s|·,，;；])项目(?:编号|代码|号)\s*[:：=]?\s*"
    r"([A-Z0-9][A-Z0-9_-]{3,39})(?=$|[\s|·,，;；])",
    re.IGNORECASE,
)
_PERIOD = re.compile(
    r"(?:计入|列入|纳入|转入|归入|结转至|计至)(?:[本上当下次]|[0-9一二三四五六七八九十]{1,3})月"
)
_TIME_COLUMN = re.compile(
    r"(签认|签收|验收|交付|入库|审核|复核|确认)(?:日期|时间|时刻)"
)


def period_evidence(question, pool, hits, limit, trace):
    """Recover a cut-off rule that cannot share the line items' serial numbers.

    The pool is already ACL, filter and revision scoped. Join only on an
    explicit, unique project code in each document, never a similar title.
    """
    if (
        limit < 3
        or not hits
        or not re.search("月份|分月|哪[个一]?月|[0-9一二三四五六七八九十]月", question)
        or not re.search("计量|计入|应计|能计|归属|算在|结算|分期|划分", question)
        or re.search(
            "仅|只看|只用|只查|只按|只依据|不要|以外|不参考|《|[.]docx",
            question,
            re.IGNORECASE,
        )
        or any(
            not _eligible(h) or h.get("qa_named_source") or h.get("qa_followup")
            for h in hits
        )
    ):
        return hits
    clocks = [
        (h, _TIME_COLUMN.search("|".join(h["table_rows"][0])))
        for h in hits
        if h.get("table_rows")
    ]
    clocks = [(h, m[1]) for h, m in clocks if m]
    if len(clocks) != 1:
        return hits
    activity, event = clocks[0]
    if event not in question and not re.search("时间|单价|金额|结算", question):
        return hits
    from .qa_timeline import _project_key

    # The first two header fields identify a project across file types.
    # The optional title prefix may legitimately differ between revisions.
    project = _project_key(activity, pool)
    if not project or not all(project[:2]):
        return hits
    cache = {}

    def same_project(row):
        scope = (*_scope(row), row.get("sha256"))
        if scope not in cache:
            key = _project_key(row, pool)
            cache[scope] = bool(key and key[:2] == project[:2])
        return cache[scope]

    if not all(map(same_project, hits)) or any(
        c.upper() != project[1].upper() for c in _PROJECT_KEY.findall(question)
    ):
        return hits
    candidates = []
    for row in pool:
        if (
            not _eligible(row)
            or row.get("kind") != "paragraph"
            or row.get("table_rows")
        ):
            continue
        text = row["text"]
        if (
            len(text) <= 380
            and event in text
            and len(set(_PERIOD.findall(text))) >= 2
            and re.search("截至|截止|此前|此后|之前|之后|不晚于|超过", text)
            and re.search(r"\d{1,2}月\d{1,2}日", text)
            and same_project(row)
        ):
            candidates.append(row)
    if len(candidates) != 1:
        return hits
    rule = candidates[0]
    filtered = [h for h in hits if h["id"] != rule["id"]]
    count = min(8, limit)
    if activity not in filtered[: count - 1]:
        return hits
    result = [
        dict(h, qa_followup="event") if h["id"] == activity["id"] else h
        for h in filtered[: count - 1]
    ]
    # Keep the time table in its own evidence slot even when the first
    # two hits are a price and a quantity from different tables.
    result.append(dict(rule, qa_followup="period"))
    trace["period_rule"] = True
    return result
