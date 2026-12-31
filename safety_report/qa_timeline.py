"""Grounded calendar intervals between explicitly dated document events."""

import re
import unicodedata
from collections import defaultdict
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

_DATE = re.compile(r"(?<!\d)(\d{4})年(\d{1,2})月(\d{1,2})日")
_TITLE = re.compile("《([^《》]{10,160})》")


def _body(chunks):
    return [
        (row, re.sub(r"\s+", "", row["text"]))
        for row in chunks
        if re.fullmatch(r"body\[\d+\]", row.get("locator", ""))
        and row.get("kind") == "paragraph"
    ]


def interval_answer(question, chunks, limit):
    """Use complete approved revisions, before retrieval drops project headers."""
    if "自然日" in question and limit >= 2:
        request = _FOLLOW_UP.fullmatch(_event_text(question))
        if request:
            return _follow_up_interval(request, chunks)
    # Meeting to signature still requires a shared full title and final date.
    q = re.sub(r"\s+", "", question)
    if limit < 3 or not all(
        re.search(pattern, q)
        for pattern in (
            "会议|审查会|评审会|论证会|验收会|开会",
            "落款",
            "相隔|间隔|相差|过了",
            "天|几日",
        )
    ):
        return None
    if re.search(
        "工作日|节假|包含|含首|不含|截止|延期|是否|谁|为何|原因|签署|签字|地点|多久前|最早|最晚|分别由|哪家|以及|排除|不参考|只查|仅查|[0-9]",
        q,
    ):
        return None
    documents = defaultdict(list)
    for row in chunks:
        filename = Path(row["source"])
        if (
            filename.suffix.lower() != ".docx"
            or len(filename.stem) < 3
            or filename.stem not in q
        ):
            continue
        if (
            row.get("library") != "internal"
            or row.get("corpus") == "approved_knowledge"
            or not row.get("document_id")
            or not row.get("document_revision")
            or not row.get("sha256")
        ):
            return None
        documents[
            (filename.stem, row["document_id"], row["document_revision"], row["sha256"])
        ].append(row)
    if (
        len(documents) != 2
        or len({k[0] for k in documents}) != 2
        or len({k[1] for k in documents}) != 2
    ):
        return None
    signed = [
        k
        for k in documents
        if re.search(
            re.escape(k[0]) + r"(?:的)?(?:何时|哪天|什么时候|于何日|在何时)?落款", q
        )
    ]
    if len(signed) != 1:
        return None
    follow = documents[signed[0]]
    first = _body(next(rows for key, rows in documents.items() if key != signed[0]))
    last = _body(follow)
    if len(last) < 2 or last[-1][0] is not follow[-1]:
        return None
    end = _DATE.fullmatch(last[-1][1])
    if not end or sum(len(_DATE.findall(s)) for _, s in last) != 1:
        return None
    # A repeated project token or a quoted regulation is insufficient. Require
    # the full reviewed work in both the meeting clause and the document title.
    titles = _TITLE.findall(last[0][1])
    if len(titles) != 1 or not titles[0].endswith(
        ("报告", "方案", "说明书", "专篇", "设计", "计划书")
    ):
        return None
    target = f"《{titles[0]}》"
    meetings = []
    for row, text in first:
        if not re.search("召开|举行", text):
            continue
        if re.search("拟|计划召开|预定|定于|延期|取消|未召开|将召开|另行", text):
            return None
        found = _DATE.match(text)
        if (
            not found
            or len(_DATE.findall(text)) != 1
            or not re.search(
                r"^[^。！？]{0,400}(?:召开|举行)了?"
                + re.escape(target)
                + r"[^。！？]{0,50}(?:审查会|评审会|论证会|验收会|会议)",
                text,
            )
        ):
            return None
        meetings.append((row, found))
    if len(meetings) != 1:
        return None
    event, start = meetings[0]
    try:
        days = (date(*map(int, end.groups())) - date(*map(int, start.groups()))).days
    except ValueError:
        return None
    if days < 0:
        return None
    sources = [event, last[0][0], last[-1][0]]
    ids = [s["id"] for s in sources]
    return {
        "paragraphs": [
            {"text": f"会议于{start[0]}召开。", "evidence_ids": ids[:1]},
            {"text": f"{signed[0][0]}落款为{end[0]}。", "evidence_ids": ids[1:]},
            {"text": f"按自然日计算，两日期相隔{days}天。", "evidence_ids": ids},
        ],
        "sources": sources,
        "missing": [],
    }


# Bind each date to an actual action. In particular, a review date next to a
# report title is not the date that report was issued.
_REPORT_NAME = re.compile(r"《([^《》,;。!?]{2,120}报告)》")
_MEETING = r"(?:评审|审查|复审|验收|论证|鉴定|评估)会(?:议)?"
_TIME_WORD = r"(?:何日|何时|哪天|哪一天|什么时候|几月几日)"
_NOT_ACTUAL = re.compile(
    r"计划|预计|拟|定于|原定|暂定|预定|安排|延期|延迟|改期|改为|取消|作废|"
    r"另行|此前|之前|之后|以前|以后|不晚于|不早于|截至|截止|尚未|未曾|草案|草稿|撤销|"
    r"将于|将要|将召开|将出具|未[能按]?于|未召开|未出具|未举行|"
    r"应于|须于|要求于|预期|有望|不予|可能|待定|建议|准备|打算|若|假设|未按期|未如期"
)
_AGENCY = r"(?:由?[\w·()]{1,50}(?:单位|公司|机构|中心|部门|所|院|局|组))?"
_ACTION = r"(?:组织)?(?:召开|举行)了?"


def _event_text(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


_GAP = r"(?:相隔|相差|间隔|相距|日期差|天数差)"
_DAYS = re.compile(
    rf"(?:按日期相减(?:计算)?,?)?(?P<subject>[一-龥A-Za-z]{{0,100}}?){_GAP}"
    r"(?:为|是|了|:)?(?P<days>0|[1-9][0-9]{0,6})个?自然日[。.]?"
)
_PAIR = re.compile(
    r"(?:上述|这|以上|前后)?(?:两(?:个|次)?(?:日期|时间|事件|日|天|活动)|两者|二者)"
)
_NOT_DATE_FACT = re.compile(
    r"未|不|没有|并非|否认|暂排|撤回|应当|须|将|假如|如果|约为|大约|预告|待办|"
    r"签发期限|有效期|到期|最早|最晚|落款|预估|无此|无需|禁止|仅限"
)


def _dated_event(text, *, original=False):
    """One actual date with its event in the same clause, independent of word order."""
    if not isinstance(text, str):
        return None
    text = _event_text(text).rstrip("。.")
    found = _DATE.search(text)
    if (
        not found
        or len(re.findall(r"\d+月\d+日|\d{4}[-./]\d", text)) != 1
        or re.search("取消|作废|撤销", text)
    ):
        return None
    left, right = text[: found.start()], text[found.end() :]
    if original:
        left = re.split(r"[。;!?]", left)[-1]
        right = re.split(r"[。;!?]", right)[0]
    # A stated clock must also match, but never changes the calendar day.
    clock = re.match(r"(?:[01]?\d|2[0-3])时(?:[0-5]?\d分)?", right)
    if clock:
        right = right[clock.end() :]
    if (
        _NOT_ACTUAL.search(left + right)
        or _NOT_DATE_FACT.search(left + right)
        or re.match("前|后|起|至|到|左右|以来|内|或|约", right)
    ):
        return None
    if left:
        prefix = re.search(r"(?:于|在|是|为|(?:的)?(?:日期|时间)(?:为|是|:)?)$", left)
        if not prefix:
            return None
        left = left[: prefix.start()]
    event = left + right.removeprefix(",")
    if not re.fullmatch(r"[一-龥A-Za-z]{3,120}", event):
        return None
    try:
        return date(*map(int, found.groups())), event, clock[0] if clock else None
    except ValueError:
        return None


def _bound_event(fact, source):
    """Allow omitted qualifiers only between complete multi-character spans."""
    claimed = _dated_event(fact)
    recorded = _dated_event(source, original=True)
    if (
        not claimed
        or not recorded
        or claimed[0] != recorded[0]
        or (claimed[2] and claimed[2] != recorded[2])
    ):
        return None
    spans = SequenceMatcher(
        None, claimed[1], recorded[1], autojunk=False
    ).get_matching_blocks()
    if sum(s.size for s in spans if s.size >= 2) != len(claimed[1]):
        return None
    return claimed


def _gap_subject(subject, question, first, second):
    if not subject or _PAIR.fullmatch(subject):
        return True
    # A named comparison can shorten an organization name, but not add a claim.
    return subject in question and any(
        i >= 3
        and len(subject) - i - 1 >= 3
        and first.endswith(subject[:i])
        and second.endswith(subject[i + 1 :])
        for i, c in enumerate(subject)
        if c in "与和及"
    )


def natural_day_support(question, verified, paragraph, known):
    """Validate a single arithmetic claim after two verified facts. None defers to normal checks."""
    text = _event_text(paragraph["text"])
    q = _event_text(question)
    if not re.search("自然日|工作日", q + text) or not (
        re.search(_GAP, text)
        or (re.search(_GAP, q) and re.search("自然日|工作日", text))
    ):
        return None
    claim = _DAYS.fullmatch(text)
    if (
        not claim
        or len(verified) != 2
        or "自然日" not in q
        or not re.search(_GAP + "|日期相减|隔了|差几|差多少", q)
        or _NOT_ACTUAL.search(q)
        or re.search(
            "工作日|节假|周末|小时|含|首尾|计入|算上|排除|扣除|是否|并非|不|未|剔除|包括|连同",
            q,
        )
    ):
        return False
    refs = [p.get("evidence_ids") for p in verified]
    ids = paragraph.get("evidence_ids")
    if (
        not isinstance(ids, list)
        or len(ids) != 2
        or not all(isinstance(k, str) and k and k in known for k in ids)
        or ids[0] == ids[1]
        or refs not in ([[ids[0]], [ids[1]]], [[ids[1]], [ids[0]]])
    ):
        return False
    sources = [known[ref[0]] for ref in refs]
    for source, ref in zip(sources, refs, strict=True):
        if (
            source.get("id") != ref[0]
            or source.get("library", "internal") != "internal"
            or source.get("corpus") == "approved_knowledge"
            or source.get("article_label")
            or not source.get("source")
            or not source.get("locator")
        ):
            return False
    a, b = sources
    if (
        a.get("document_id")
        and a.get("document_id") == b.get("document_id")
        and a["source"] != b["source"]
    ):
        return False
    if a["source"] == b["source"] and (
        a["locator"] == b["locator"]
        or any(
            a.get(k) != b.get(k) for k in ("document_id", "document_revision", "sha256")
        )
    ):
        return False
    first, second = (
        _bound_event(p.get("text"), s.get("text"))
        for p, s in zip(verified, sources, strict=True)
    )
    if not first or not second or first[1] == second[1]:
        return False
    return _gap_subject(claim["subject"], q, first[1], second[1]) and abs(
        (second[0] - first[0]).days
    ) == int(claim["days"])


_ASK_DATE = (
    rf"(?:的?(?:日期|时间))?(?:(?:分别|各自|各)?(?:是|为|在)?"
    rf"(?:{_TIME_WORD}|什么时间|什么日期|哪几天))?"
)


def derived_interval(question, verified, known):
    """Fill only an omitted date difference explicitly requested for this ordered pair."""
    if len(verified) != 2 or "自然日" not in question:
        return None
    q = _event_text(question)
    events = []
    ids = []
    for paragraph in verified:
        refs = paragraph.get("evidence_ids")
        event = _dated_event(paragraph.get("text"))
        if not event or not isinstance(refs, list) or len(refs) != 1:
            return None
        label = event[1]
        if label not in q:
            # Preserve the actor and action when the question omits a company name.
            label = re.sub(
                r"^.+?(?:公司|集团|单位)(?=.{1,10}(?:部|处|组|科).{2,})",
                "",
                label,
                count=1,
            )
        if q.count(label) != 1:
            return None
        events.append((event[0], re.escape(label)))
        ids.append(refs[0])
    (start, left), (end, right) = events
    if not re.fullmatch(
        rf"(?:请问|请|帮我)?(?:列出|查一下|计算|算一下|核对)?{left}{_ASK_DATE}"
        rf"[和与及、,?。;]{right}{_ASK_DATE}[,?。;]?(?:{_PAIR.pattern})?"
        rf"{_GAP}(?:了|为|是)?(?:几|多少)个?自然日(?:,按日期相减(?:算|计算)?)?[?。]?",
        q,
    ):
        return None
    result = {
        "text": f"两个日期相隔{abs((end - start).days)}个自然日。",
        "evidence_ids": ids,
    }
    return (
        result
        if natural_day_support(question, verified, result, known) is True
        else None
    )


_FOLLOW_UP = re.compile(
    r"(?:请|帮我)?(?:(?:整理|梳理|核对)?(?:项目|工程)?(?:时间线|时间表|时间轴)"
    r"(?:时)?(?:只(?:记|用|看|列)实际\w{0,4}(?:日期|时间))?[。,:])?"
    rf"(?:请问|请)?(?P<event>\w{{3,28}}?)(?:是)?[在于]?{_TIME_WORD}"
    r"(?P<action>组织|开展|举办|举行|实施|召开)的?[,;?。]"
    rf"(?P<actor>\w{{1,22}}?(?:部|组|处|科|公司|单位|中心|局))(?:又)?(?:是)?[在于]?{_TIME_WORD}"
    r"(?P<follow>复核|复查|复验|核查|检查|核对)(?P<object>\w{2,18}?)的?[,;?。]"
    r"(?:(?:这)?两(?:个|次)?(?:事件|日期|活动)|两者|二者|中间)?"
    r"(?:相隔|间隔|相差)了?(?:几|多少)个?自然日[?。]?"
)
_PROJECT = re.compile(
    r"(?:(?P<scope>[\w()-]{2,50}(?:工程|项目))[·|,:/])?"
    r"(?P<label>项目(?:编号|代码|编码|号):?)?"
    r"(?P<code>[A-Za-z0-9][A-Za-z0-9-]{4,36})(?:[/|,;].*)?"
)


def _project_key(event, chunks):
    """A project number in the header binds two otherwise independent records."""
    fields = ("source", "document_id", "document_revision", "sha256")
    identity = tuple(event.get(k) for k in fields)
    if not all(identity) or Path(identity[0]).suffix.lower() != ".docx":
        return None
    keys = []
    title = ""
    stem = _event_text(Path(identity[0]).stem)
    for row in chunks:
        if row.get("source") != identity[0] and row.get("document_id") != identity[1]:
            continue
        if (
            tuple(row.get(k) for k in fields) != identity
            or row.get("library") != "internal"
            or row.get("article_label")
            or row.get("corpus") == "approved_knowledge"
            or not row.get("id")
        ):
            return None
        if row.get("kind") != "paragraph" or not re.fullmatch(
            r"body\[[0-2]\]", row.get("locator", "")
        ):
            continue
        text = _event_text(row["text"])
        if row["locator"] == "body[0]" and text.endswith(stem):
            title = text.removesuffix(stem)
        header = _PROJECT.fullmatch(text)
        if (
            header
            and (header["scope"] or header["label"])
            and not row.get("offset")
            and (header["label"] or re.search("[A-Za-z]", header["code"]))
            and re.search(r"\d", header["code"])
        ):
            keys.append((header["scope"] or "", header["code"]))
    return (*keys[0], title) if len(keys) == 1 else None


def _follow_up_interval(request, chunks):
    """Bind two actual actions. The follow-up must explicitly name the first event."""
    if _NOT_ACTUAL.search(request[0]) or re.search(
        "工作日|节假|含首|不含|是否", request[0]
    ):
        return None
    event, action, actor, follow, obj = request.groups()
    roles = ((action, event), (actor, follow, obj))
    matches = [[], []]
    for row in chunks:
        text = _event_text(row["text"])
        if not re.search(r"\d+月\d+日|\d{4}[./-]\d", text):
            continue
        for sentence in re.split(r"[。;!?]", text):
            for role, tokens in enumerate(roles):
                if not all(t in sentence for t in tokens):
                    continue
                found = _DATE.search(sentence)
                if (
                    not found
                    or len(_DATE.findall(text)) != 1
                    or _NOT_ACTUAL.search(text)
                    or re.search("未|没有|将|应当|须|暂排|撤回", sentence)
                    or row.get("kind") != "paragraph"
                    or row.get("offset")
                    or not re.fullmatch(r"body\[\d+\]", row.get("locator", ""))
                ):
                    return None
                matches[role].append(
                    (
                        row,
                        found,
                        sentence[: found.start()] + "#" + sentence[found.end() :],
                    )
                )
    if any(len(items) != 1 for items in matches):
        return None
    (first, start, initial), (second, end, review) = (items[0] for items in matches)
    key = _project_key(first, chunks)
    if (
        not key
        or key != _project_key(second, chunks)
        or any(
            first.get(k) == second.get(k)
            for k in ("document_id", "source", "sha256", "id")
        )
    ):
        return None
    subject = rf"(?:{re.escape(key[0])})?{event}"
    if not re.fullmatch(rf"(?:#,?{_AGENCY}|{_AGENCY}于#){action}了?{subject}", initial):
        return None
    if not re.fullmatch(
        rf"(?:#,?{actor}|{actor}于#){follow}了?{subject}(?:[及和与、]\w{{2,14}})?的?{obj}",
        review,
    ):
        return None
    try:
        days = (date(*map(int, end.groups())) - date(*map(int, start.groups()))).days
    except ValueError:
        return None
    if days < 0:
        return None
    ids = [first["id"], second["id"]]
    return {
        "paragraphs": [
            {"text": f"{event}于{start[0]}{action}。", "evidence_ids": ids[:1]},
            {"text": f"{actor}于{end[0]}{follow}{obj}。", "evidence_ids": ids[1:]},
            {"text": f"两个事件相隔{days}个自然日。", "evidence_ids": ids},
        ],
        "sources": [first, second],
        "missing": [],
    }


def _event_request(q, filename, report):
    """Allow only the three requested facts, in report-then-meeting order."""
    document = re.escape(_event_text(Path(filename).stem))
    title = re.escape(report)
    prefix = (
        rf"(?:请)?(?:(?:按|根据|依据|按照|参照|据|从)?(?:《{document}》|{document})(?:中|里|的)?)?"
        r"(?:请|帮我)?(?:排一下时间|列出|说明|核对|核实|整理时间线|查一下|计算)?[。,:]?"
    )
    issue = (
        rf"(?:《{title}》|{title})(?:的)?"
        rf"(?:(?:是)?[在于]?{_TIME_WORD}出具的?|出具(?:日期|时间|日)(?:(?:是|为)?{_TIME_WORD})?)"
    )
    meeting = (
        rf"(?P<meeting>[\w·]{{0,40}}?{_MEETING})(?:的)?"
        rf"(?:(?:是)?[在于]?{_TIME_WORD}(?:召开|举行|开)的?|"
        rf"(?:召开|举行)(?:日期|时间|日)(?:分别)?(?:(?:是|为)?{_TIME_WORD})?)"
    )
    interval = (
        r"(?P<early>前者比后者早|报告比会议早|后者比前者晚|"
        r"(?:两者|二者|两日|两日期|两个日期|中间|期间)?(?:相差|间隔|相隔))"
        r"了?(?:几|多少)个?(?:自然日|天)[?。]?"
    )
    return re.fullmatch(
        prefix + issue + r"[,、;?。和与及到至]" + meeting + r"[,;?。]?" + interval,
        q,
    )


def _meeting_name(text):
    # Some minutes interpose an English abbreviation and an explicit project
    # shorthand between the facility name and the meeting type.
    text = re.sub(r"\((?:[A-Za-z][A-Za-z0-9-]{1,20}|以下简称[^()]{1,30})\)", "", text)
    text = re.sub(r"(?:建设)?项目的?(?=(?:安全)?(?:验收)?" + _MEETING + r"$)", "", text)
    return text.removesuffix("议")


def _event_dates(rows, title, meeting):
    issued = held = None
    for row, text in rows:
        dates = list(_DATE.finditer(text))
        issue = f"《{title}》" in text and "出具" in text
        event = re.search(_MEETING, text) and re.search("召开|举行", text)
        if not (issue or event):
            continue
        if (
            (issue and event)
            or len(dates) != 1
            or len(re.findall(r"\d+月\d+日", text)) != 1
            or re.search(r"\d{4}[./-]\d{1,2}[./-]\d{1,2}", text)
            or _NOT_ACTUAL.search(text)
            or row.get("kind") != "paragraph"
            or not re.fullmatch(r"body\[\d+\]", row.get("locator") or "")
        ):
            return None
        found = dates[0]
        left, right = text[: found.start()], text[found.end() :]
        if re.match(r"(?:后|前|起|至|到|左右|以来|以后|之前|、|[-~])", right) or (
            left and not left.endswith(("于", ",", "。", ";"))
        ):
            return None
        if issue:
            label = f"《{title}》"
            if (
                issued
                or text.count("出具") != 1
                or len(_REPORT_NAME.findall(text)) != 1
            ):
                return None
            if not (
                re.match(
                    r",?" + _AGENCY + r"(?:正式)?出具了?" + re.escape(label), right
                )
                or (
                    left.endswith(label + "于")
                    and re.match(r"(?:正式)?出具[。;,)]?$", right)
                )
            ):
                return None
            issued = row, found
        else:
            if held or len(re.findall("召开|举行", text)) != 1:
                return None
            match = re.match(
                r",?"
                + _AGENCY
                + _ACTION
                + rf"([^。;,!?]{{0,130}}?{_MEETING})(?=[。;,!?]|$)",
                right,
            )
            if match:
                name = match[1]
            elif left.endswith("于") and re.match(_ACTION + r"(?=[。;,!?]|$)", right):
                name = left[:-1]
            else:
                return None
            if len(re.findall(_MEETING, name)) != 1 or not _meeting_name(name).endswith(
                _meeting_name(meeting)
            ):
                return None
            held = row, found
    if not issued or not held:
        return None
    return issued, held


def event_interval_answer(question, evidence):
    """Compute a report-to-meeting interval within one authorized DOCX revision."""
    if not evidence or "出具" not in question:
        return None
    q = _event_text(question)
    if (
        len(q) > 300
        or _NOT_ACTUAL.search(q)
        or re.search("工作日|节假|是否|含首|不含|哪家|原因|地点|谁", q)
    ):
        return None
    keys = ("source", "document_id", "document_revision", "sha256")
    identity = tuple(evidence[0].get(k) for k in keys)
    if not all(identity) or Path(identity[0]).suffix.lower() != ".docx":
        return None
    rows = []
    for row in evidence:
        if (
            row.get("library") != "internal"
            or row.get("corpus") == "approved_knowledge"
            or row.get("article_label")
            or not row.get("id")
            or tuple(row.get(k) for k in keys) != identity
        ):
            return None
        rows.append((row, _event_text(row["text"])))
    names = {
        name for _, text in rows for name in _REPORT_NAME.findall(text) if name in q
    }
    if len(names) != 1:
        return None
    title = names.pop()
    request = _event_request(q, identity[0], title)
    if not request:
        return None
    events = _event_dates(rows, title, request["meeting"])
    if not events:
        return None
    (first, start), (second, end) = events
    if first["id"] == second["id"] or first["locator"] == second["locator"]:
        return None
    try:
        days = (date(*map(int, end.groups())) - date(*map(int, start.groups()))).days
    except ValueError:
        return None
    if days < 0 or (days == 0 and request["early"].endswith(("早", "晚"))):
        return None
    ids = [first["id"], second["id"]]
    difference = (
        f"报告出具比会议召开早{days}个自然日。"
        if request["early"].endswith(("早", "晚"))
        else f"按自然日计算，两日期相隔{days}天。"
    )
    return {
        "paragraphs": [
            {"text": f"报告于{start[0]}出具。", "evidence_ids": ids[:1]},
            {"text": f"会议于{end[0]}召开。", "evidence_ids": ids[1:]},
            {"text": difference, "evidence_ids": ids},
        ],
        "sources": [first, second],
        "missing": [],
    }


def _linked_row(source, code):
    """The projected record must be the entire unique native row for this key."""
    from .qa_links import _eligible, _unique_row

    rows = source.get("table_rows")
    if (
        not _eligible(source)
        or source.get("corpus") != "project"
        or not source.get("sha256")
        or not source["source"].lower().endswith(".docx")
        or source.get("validity_status", "unknown") not in ("current", "unknown")
        or source.get("offset")
        or source.get("table_start_row") != 2
        or re.search(
            "作废|示例|样例|旧版|草案|计划|拟定|预计|模拟|暂定",
            source["source"] + source.get("source_heading", ""),
        )
        or not rows
        or not all(
            isinstance(row, list) and all(isinstance(v, str) for v in row)
            for row in rows
        )
        or source.get("raw_text") != "\n".join(" | ".join(r) for r in rows)
        or len(source["raw_text"]) >= 1800
    ):
        return None
    row = _unique_row(source, code)
    if (
        row
        and all(row.values())
        and source["text"] == " | ".join(f"{k}={v}" for k, v in row.items())
    ):
        return row


def _linked_event(row, stamp):
    fields = [k for k in row if k.endswith("日期")]
    if len(fields) != 1:
        return None
    field = fields[0]
    event = field[:-2]
    day = re.fullmatch(r"([0-9]{1,2})月([0-9]{1,2})日", row[field])
    if (
        not day
        or int(day[1]) != stamp.month
        or not re.fullmatch("[一-龥]{2,10}", event)
        or _NOT_ACTUAL.search(event)
        or _NOT_DATE_FACT.search(event)
        or re.search("应|约定|期限|限期|预|目标|要求|待|建议|预计|估算|承诺", event)
        or re.search("作废|撤销|取消|未完成|暂定|待核|更正|预估", "".join(row.values()))
    ):
        return None
    try:
        actual = stamp.replace(day=int(day[2]))
    except ValueError:
        return None
    if actual <= stamp:
        return event, row[field], actual


def linked_day_support(question, verified, paragraph, known):
    """Check subtraction only across the selected records of a stamped one-hop join."""
    from .qa_links import _CODE, _KEY, _scope

    q = _event_text(question)
    if (
        len(verified) not in (2, 3)
        or not re.search(_GAP + r"(?:多少|几)个?(?:自然日|天)", q)
        or _NOT_ACTUAL.search(q)
        or _NOT_DATE_FACT.search(q)
        or re.search(
            "工作日|休息日|节假|周末|含|计入|扣除|首尾|排除|算上|小时|分钟|期限|逾期|跨月|跨年|次月|上月|下月|去年|明年|年|季度|以内|超过|至少",
            q,
        )
    ):
        return None
    refs = [p.get("evidence_ids") for p in verified]
    if not all(
        isinstance(r, list) and len(r) == 1 and isinstance(r[0], str) and r[0] in known
        for r in refs
    ):
        return None
    ids = [r[0] for r in refs]
    sources = [known[i] for i in ids]
    origin, first, last = sources[0], *sources[-2:]
    code, target = last.get("qa_link_from", ""), last.get("qa_link_code", "")
    stamp = _DATE.fullmatch(last.get("qa_link_date") or "")
    if (
        not stamp
        or not _CODE.fullmatch(code or "")
        or not _CODE.fullmatch(target or "")
        or code == target
        or _CODE.findall(q.lower()) != [code]
        or re.search(
            r"[0-9一二三四五六七八九十]+(?:日|号|周|天)|假日|每月|月底|月末|月初|计首|算尾",
            q,
        )
        or last.get("qa_followup") != "linked"
        or last.get("qa_link_origin") != ids[0]
        or sum(bool(s.get("qa_link_code")) for s in known.values()) != 1
        or len(set(ids)) != len(ids)
        or any(s.get("id") != i for i, s in zip(ids, sources))
        or (*_scope(origin), origin.get("sha256"))
        != (*_scope(first), first.get("sha256"))
        or (len(ids) == 3 and first.get("locator") == origin.get("locator"))
        or any(first.get(k) == last.get(k) for k in ("document_id", "source", "sha256"))
    ):
        return None
    try:
        issued = date(*map(int, stamp.groups()))
    except ValueError:
        return None
    link, left, right = (
        _linked_row(s, key)
        for s, key in zip((origin, first, last), (code, code, target))
    )
    if not link or not left or not right or next(iter(link)) != next(iter(left)):
        return None
    key, dest = next(iter(left)), next(iter(right))
    fields = [k for k, v in link.items() if _KEY.search(k) and v.lower() == target]
    base = dest.removeprefix("原")
    if (
        len(fields) != 1
        or len(base) < 2
        or not (fields[0].endswith(base) or base.endswith(fields[0]))
    ):
        return None
    field = re.escape(fields[0])
    a, b = _linked_event(left, issued), _linked_event(right, issued)
    if not a or not b or a[0] == b[0] or a[0] not in q or b[0] not in q:
        return None
    month = (
        "一二三四五六七八九十"[issued.month - 1]
        if issued.month <= 10
        else ("十一" if issued.month == 11 else "十二")
    )
    if any(
        m not in (month, str(issued.month))
        for m in re.findall(r"([一二三四五六七八九十0-9]+)月", q)
    ):
        return None
    # A separate mapping row is needed when the first dated record has no foreign key.
    facts = [_event_text(p["text"]).rstrip("。") for p in verified]
    name = left.get(key.removesuffix("编号") + "名称", "")
    prefix = rf"(?:{re.escape(name)})?" if name and name in q else ""
    suffix = ""
    if len(ids) == 3:
        if fields[0] not in q or not re.fullmatch(
            rf"{code}(?:关联|对应)的?{field}[是为:]{target}", facts[0], re.IGNORECASE
        ):
            return False
    else:
        suffix = rf",{field}[为是:]{target}"
    if not all(
        re.fullmatch(pattern, fact, re.IGNORECASE)
        for pattern, fact in zip(
            (
                rf"{prefix}(?:{re.escape(key)})?{code}的?(?:{month}月|{issued.month}月)?{a[0]}日期[为是:]{a[1]}{suffix}",
                rf"(?:{re.escape(dest)})?{target}的?{b[0]}日期[为是:]{b[1]}",
            ),
            facts[-2:],
        )
    ):
        return False
    citations = paragraph.get("evidence_ids")
    if citations not in (ids[-2:], ids[-2:][::-1]):
        return False
    delta = (b[2] - a[2]).days
    claim = _event_text(paragraph["text"])
    if "日期相减" in q or "自然日" in q:
        if delta < 0 or q.index(a[0]) >= q.index(b[0]) or "还是" in q:
            return None
        expected = rf"{b[1]}(?:减去|减|-){a[1]},?{_GAP}{delta}个?自然日"
    elif "前" in q and "后" in q and delta:
        direction = "后" if delta > 0 else "前"
        expected = rf"{b[0]}在{a[0]}{direction},{_GAP}{abs(delta)}天"
    else:
        return None
    return bool(re.fullmatch(expected + r"。?", claim))
