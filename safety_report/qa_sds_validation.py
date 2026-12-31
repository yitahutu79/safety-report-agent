"""Check labelled facts in safety data sheets before general citation checks.

All changes are confined to validation copies, never the visible answer or
source. A filename can identify a document, but cannot supply a measurement.
"""

import re
import unicodedata
from datetime import date


def _nfkc(value):
    return unicodedata.normalize("NFKC", value or "")


def _document(item):
    return item.get("document_id"), item.get("document_revision"), item.get("source")


def _internal_pdf(item):
    return (
        item.get("library") == "internal"
        and item.get("corpus") != "approved_knowledge"
        and (item.get("locator") or "").startswith("page[")
        and bool(item.get("source"))
        and not item.get("article_label")
    )


_MARKER = re.compile(
    r"(?m:^[ \t]*(?:(?:材料|物质|化学品)?安全技术说明书|化学品名称[ \t]*:|M?SDS(?![A-Za-z])))",
    re.IGNORECASE,
)


def sheet_ids(known, hits):
    """A clipped subsection may have lost its heading or running footer."""
    docs = {
        _document(item)
        for item in hits
        if _internal_pdf(item)
        and (
            item.get("qa_datasheet") is True
            or re.search(r"(?i)(?<![a-z])m?sds(?![a-z])|安全技术说明书", item["source"])
            or _MARKER.search(_nfkc(item["text"]))
        )
    }
    return {
        key
        for key, row in known.items()
        if _internal_pdf(row) and _document(row) in docs
    }


# Avoid conflating section numbers with temperatures, version strings or
# decimal properties. A numbered subsection establishes its enclosing part.
_SECTION = re.compile(r"第[ \t]*(\d{1,2}(?:\.\d{1,2}){0,3})[ \t]*(部分|节)")
_HEADING = re.compile(
    r"(?m)^[ \t]*((?:1[0-6]|[1-9])(?:\.[1-9]\d?){1,3})[ \t:、]+"
    r"(?!(?:克|毫克|千克|公斤|吨|升|毫升|毫|秒|米)[/ \t])(?=[\u4e00-\u9fff])"
)
_VERSION = re.compile(
    r"(版本(?:号)?[ \t]*(?:为|是|:|=)?[ \t]*)(\d+(?:\.\d+){1,4})(?![\d.])"
)
_DATE = re.compile(
    r"((?:打印|(?:前次|上次)?修订|发布|发行|生效|编制|更新)日期)[ \t]*(?:为|是|:|=)?[ \t]*"
    r"(?:(\d{2})\.(\d{2})\.(\d{4})|(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?)(?!\d)"
)
_CODE = re.compile(
    r"(?<![A-Za-z0-9])(?:GB(?:[ \t]*/[ \t]*T)?[ \t]*\d{3,6}(?:\.\d+)?(?:-\d{4})?"
    r"|(?:EUH|H|P)[ \t]*\d{3}[a-zA-Z]{0,2}|(?i:GHS)[ \t]*\d+|UN[ \t]*\d{4}|IP[ \t]*\d{2,4}"
    r"|C\d{1,3}[-–]\d{1,3}|\d{2,7}-\d{2}-\d)(?![A-Za-z0-9])"
)
_PRODUCT = re.compile(
    r"(?<![a-zA-Z0-9])([A-Z]{1,16})[ _-]*(\d{1,6})([A-Z]{0,4})(?![a-zA-Z0-9.])"
)
_RESERVED = {
    "C",
    "GB",
    "SDS",
    "MSDS",
    "CAS",
    "UN",
    "IP",
    "EUH",
    "P",
    "H",
    "LC",
    "LD",
    "EC",
    "GHS",
    "T",
}
_MEASUREMENT = re.compile(
    r"\s*(?:°|%|℃|[a-z]|kg|m[gL]|MPa|kW|天|年|月|日|吨|克|千克|升|米|秒|小时)"
)
_RANGE = re.compile(
    r"(?<![.\d])([<>≤≥]?[ \t]*\d+(?:\.\d+)?)[ \t]*%?[ \t]*(?:[-–—~至到])[ \t]*"
    r"([<>≤≥]?[ \t]*\d+(?:\.\d+)?)[ \t]*%"
)


# A numbered product name must match a complete label in one filename. A
# suffix such as “NO. 2” on its own does not identify a material.
_GRADE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z][A-Za-z0-9-]{1,30}[ \t]+){1,6}"
    r"NO\.?[ \t]*\d{1,6}(?![A-Za-z0-9.])",
    re.IGNORECASE,
)
_BINARY = r"(?:无|有|是|否)"
_SHORT_RESULT = re.compile(
    rf"的?(?:结论|结果)(?:是|为|:)[ \t]*[“\"‘]?({_BINARY})[”\"’]?[。.]?"
)
_STATUS_CELL = re.compile(rf"^[^:\n]{{2,28}}:[ \t]*({_BINARY})[。.]?$", re.MULTILINE)
_METHOD = re.compile(r"(?<![A-Za-z])ASTM[ \t]*([A-Z])[ \t]*-?[ \t]*(\d{1,6})(?!\d)")
_TEMP = r"([+-]?\d+(?:\.\d+)?)"
_KINEMATIC = r"(\d+(?:\.\d+)?)\s*(?:cSt|mm2/(?:sec|s))(?![a-zA-Z])"
_TEST_POINT = re.compile(
    rf"(?<![\d.]){_KINEMATIC}(?:[ \t]*\([ \t]*{_KINEMATIC}[ \t]*\))?"
    rf"[ \t]*@[ \t]*{_TEMP}[ \t]*°?C(?![a-zA-Z0-9/])"
)
_ANSWER_POINT = re.compile(
    rf"(?<![\d.+-]){_TEMP}[ \t]*°C(?:[ \t]|时|下|的|运动|粘度|黏度|为|是|:){{0,16}}{_KINEMATIC}"
)
_PAREN_POINT = re.compile(
    rf"(?<![\d.]){_KINEMATIC}[ \t]*\([ \t]*{_TEMP}[ \t]*°C[ \t]*\)"
)
# A code appearing only in an abbreviation glossary proves no inventory status.
_INVENTORY = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z-]{2,12}(?![A-Za-z0-9])")
_LISTING = re.compile(
    r"(?P<partial>(?:并)?(?:未|没有)(?:全部|完全)列出|(?:并)?(?:未|没有)列出(?:所有|全部)成分"
    r"|(?:并非|不是)(?:所有|全部)成分(?:都|均)?列出|部分成分未列出)"
    r"|(?P<none>(?:并)?(?:未|没有)(?:在[^。;，,\n]{1,42}中?)?列出)"
    r"|(?P<all>(?:所有|全部)(?:成分|组分)?(?:都|均|已)?列出|(?:成分|组分)均列出)"
)


def _listing_supported(text, body):
    if not re.search(
        r"名录|库存|目录|列出.{0,4}(?:成分|组分)|(?:成分|组分).{0,5}列出",
        text + "\n" + body,
    ):
        return True
    statuses = set()
    for line in body.splitlines():
        status = _LISTING.search(line)
        if status:
            codes = _INVENTORY.findall(line[: status.start()])
            statuses.add((codes[-1] if codes else "", status.lastgroup))
    for sentence in re.split(r"[,;。！？\n]", text):
        for match in _LISTING.finditer(sentence):
            codes = _INVENTORY.findall(sentence[: match.end()])
            if codes:
                if (codes[-1], match.lastgroup) not in statuses:
                    return False
            elif {status for _, status in statuses} != {match.lastgroup}:
                return False
    return True


def _grade_result(text, cited, body):
    """Validate a short categorical reply only against one unambiguous field."""
    label = _GRADE.search(text)
    if not label:
        return text
    if len({_document(s) for s in cited}) != 1:
        return None
    name = re.sub(r"NO\.\s*", "NO ", label[0].upper())
    stem = re.sub(r"[_\s.]+", " ", _nfkc(cited[0]["source"]).upper())
    if not re.search(
        r"(?<![A-Z0-9])" + re.escape(" ".join(name.split())) + r"(?![A-Z0-9])", stem
    ):
        return None
    tail = text[label.end() :].lstrip()
    if _MEASUREMENT.match(tail):
        return None
    short = _SHORT_RESULT.fullmatch(tail)
    if short and label.start() == 0:
        cells = _STATUS_CELL.findall(body)
        if cells != [short[1]]:
            return None
        return ":" + short[1]
    return text[: label.start()] + tail


def _celsius(match):
    # A bare C immediately after a kinematic-viscosity test point is Celsius.
    # Keep the two measured quantities tied together, including the sign.
    return re.sub(r"[ \t]*°?C$", "°C", match[0])


def _verified_points(text, originals):
    points = _ANSWER_POINT.findall(text)
    methods = set(_METHOD.findall(text))
    if not methods <= {m for row in originals for m in _METHOD.findall(row)}:
        return False
    if not points:
        return True
    available = set()
    for original in originals:
        for row in original.splitlines():
            observed = {
                (t, value)
                for value, alternate, t in _TEST_POINT.findall(row)
                if not alternate or alternate == value
            }
            if methods <= set(_METHOD.findall(row)):
                available.update(observed)
                available.update(_ANSWER_POINT.findall(row))
                available.update((t, value) for value, t in _PAREN_POINT.findall(row))
    return set(points) <= available


def _keys(pattern, text):
    return {
        re.sub(r"[ \t]", "", m[0]).replace("–", "-")
        for m in pattern.finditer(re.sub(r"(?i)(?<![a-z0-9])ghs(?=[ \t]*\d)", "GHS", text))
    }


def _date_pair(match, dmy):
    """Leave ambiguous dotted dates literal unless the sheet establishes DMY."""
    if match[2] and not dmy:
        return match[1], match[0][-10:]
    parts = match.group(4, 3, 2) if match[2] else match.group(5, 6, 7)
    return match[1], date(*map(int, parts)).isoformat()


def _fix_date(match):
    field, value = _date_pair(match, True)
    return f"{field}:{value}"


def _range(match):
    return re.sub(r"[ \t]", "", f"{match[1]}%至{match[2]}%")


# A hyphenated short model is distinguishable from three-digit H/P codes
# only when the routed SDS catalog actually identifies the model.
_SHORT_MODEL = re.compile(r"(?<![A-Za-z0-9])([PH]-\d{1,2})(?![\d.])([ \t]*[A-Za-z]+)?")


def _short_identity(text, cited):
    tags = {
        _nfkc(source.get("qa_product")).upper()
        for source in cited
        if source.get("qa_datasheet") is True
    }
    if len(tags) != 1 or len({_document(s) for s in cited}) != 1:
        return text
    tag = tags.pop()
    if not re.fullmatch(r"[PH]-\d{1,2}[A-Z]{3,30}", tag):
        return text

    def mask(match):
        suffix = (match[2] or "").strip().upper()
        if not tag.startswith(match[1]) or (suffix and match[1] + suffix != tag):
            return match[0]
        if re.match(r"\d", tag[len(match[1]) :]) or _MEASUREMENT.match(
            text, match.end()
        ):
            return match[0]
        return match[1][0] + (match[2] or "")

    return _SHORT_MODEL.sub(mask, text)


def _identity(text, products):
    """Drop just the numeric suffix of an exact cited filename token."""

    def mask(match):
        if match.groups() not in products or _MEASUREMENT.match(text, match.end()):
            return match[0]
        return match[1]

    return _PRODUCT.sub(mask, text)


def gap_for_validation(question, message):
    """A request for the user's own SDS subsection is not a legal citation."""
    if "《" in message or "条款" in message:
        return message
    requested = {m.groups() for m in _SECTION.finditer(_nfkc(question))}
    return _SECTION.sub(
        lambda m: "" if m.groups() in requested else m[0], _nfkc(message)
    )


def validation_copy(answer, cited):
    """Return equivalent text and sources or None for a contradicted claim."""
    text = _nfkc(answer)
    originals = [_nfkc(s["text"]) for s in cited]
    body = "\n".join(originals)
    text = _grade_result(text, cited, body)
    if (
        text is None
        or not _listing_supported(text, body)
        or not _verified_points(text, originals)
    ):
        return None
    # Some readers omit 第 from a standalone division heading. Only align a
    # leading header with a literal matching title on a cited original line.
    title = re.match(r"^(\d{1,2}部分:[^\n]{2,40})\n", text)
    if title and any(row.strip() == "第" + title[1] for row in body.splitlines()):
        text = "第" + text
    if not _keys(_CODE, text) <= _keys(_CODE, body):
        return None
    versions = {m[2] for m in _VERSION.finditer(body)}
    if any(m[2] not in versions for m in _VERSION.finditer(text)):
        return None
    headings = {m[1] for m in _HEADING.finditer(body)}
    headings.update(m[1] for m in _SECTION.finditer(body))
    for m in _SECTION.finditer(text):
        if m[1] not in headings and not (
            m[2] == "部分" and any(n.startswith(m[1] + ".") for n in headings)
        ):
            return None
    # Only complete intervals can propagate a shared trailing percent sign.
    # Keep strict vs inclusive bounds, and never combine two separate cells.
    intervals = {_range(m) for m in _RANGE.finditer(body)}
    for m in _RANGE.finditer(text):
        if _range(m) not in intervals:
            return None
        if "<" in m[2] and re.search(
            r"上限[^。；;\n]{0,16}?(?<!不)(?:包括在内|包含在内)|(?<!不)(?:包括|包含)上限",
            text,
        ):
            return None
    # Day-first is established per cited file, not by a different attachment.
    dmy = (
        _DATE.search(text)
        and len({_document(s) for s in cited}) == 1
        and any(m[2] and int(m[2]) > 12 for m in _DATE.finditer(body))
    )
    try:
        if _DATE.search(text):
            dates = {_date_pair(m, dmy) for m in _DATE.finditer(body)}
            if any(_date_pair(m, dmy) not in dates for m in _DATE.finditer(text)):
                return None
    except ValueError:
        return None
    products = set()
    for source in cited:
        stem = _nfkc(source["source"]).rsplit(".", 1)[0]
        product = (
            _nfkc(source.get("qa_product")).upper()
            if source.get("qa_datasheet") is True
            else ""
        )
        for m in _PRODUCT.finditer(stem + "\n" + product):
            if m[1] not in _RESERVED:
                products.add(m.groups())

    def normalized(value):
        value = _TEST_POINT.sub(_celsius, value)
        if dmy:
            value = _DATE.sub(_fix_date, value)
        value = _VERSION.sub(r"\1", value)
        value = _RANGE.sub(_range, value)
        return _identity(_SECTION.sub("", value), products)

    return normalized(_short_identity(text, cited)), [
        {**s, "text": normalized(v)} for s, v in zip(cited, originals)
    ]


_PRIOR_REVISION = re.compile(
    r"(?:改版|变更|更新|修订|修改)(?:之|以)?前|上一?版(?:本)?|旧版|前(?:一)?次修订"
)


def prior_revision_gap(question, known):
    """A current reading or a notice that it changed does not identify the old value."""
    q = _nfkc(question)
    if (
        not _PRIOR_REVISION.search(q)
        or re.search("对照|分别|相比|对比|差异|变化|哪些|是否|何时|时间|日期", q)
        or len({_document(h) for h in known.values()}) != 1
        or not all(h.get("qa_datasheet") for h in known.values())
    ):
        return None
    version = re.search("版本号|版次|版本编号", q)
    if not version and not re.search("原值|旧值|读数|具体数值|多少|几度|数值为", q):
        return None
    for row in known.values():
        if _PRIOR_REVISION.search(row["source"]):
            return None
        for line in _nfkc(row["text"]).splitlines():
            content = re.sub(
                r"(?:前一次|前次|上次|最初)?(?:修订|编制|更新|打印)日期\s*:?\s*[\d./-]*",
                "",
                line,
            )
            if re.search(r"由.{0,35}(?:改为|变更为)|原值|旧值", content):
                return None
            if _PRIOR_REVISION.search(content) and re.search(r"\d", content):
                return None
    field = "旧版的版本号" if version else "修订前的原始数值及其条件"
    return f"现有引文不能核对{field}，需提供对应旧版原件或记录原值的变更表。"
