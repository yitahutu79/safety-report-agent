"""Conservative layout repair for a single cited PDF page, before fact validation."""

import re
import unicodedata


def _compact(s):
    return "".join(unicodedata.normalize("NFKC", s).split())


def _project(s):
    # Only parenthesized examples can be omitted, never scope conditions.
    s = re.sub(r"\([\u4e00-\u9fff、]+等\)", "", s)
    return re.sub("个人(?:使用的)?(?:职业病)?防护用品", "个人防护用品", s)


_COST = re.compile(
    r"([\u4e00-\u9fff、]{2,45}?)的?(预算|投资|金额|费用)(?:是|为)(\d+(?:\.\d+)?)(万元|元)。?"
)
_BUDGET = re.compile(r"序号项目(?:名称)?(?:投资|预算|金额|费用)\((万元|元)\)")


def _amount(match, body):
    lines = unicodedata.normalize("NFKC", body).splitlines()
    headers = [
        (i, m[1])
        for i, line in enumerate(lines)
        if (m := _BUDGET.fullmatch(_compact(line)))
    ]
    if len(headers) != 1:
        return None
    i, unit = headers[0]
    rows = []
    for line in lines[i + 1 :]:
        if re.match(r"\s*(?:合计|总计|表\s*\d)", line):
            break
        m = re.fullmatch(r"\s*\d+[.、]\s*(.*?)\s+(\d+(?:\.\d+)?)\s*", line)
        if m:
            rows.append([_compact(m[1]), m[2]])
        elif rows and re.fullmatch(r"[\u4e00-\u9fff、]{1,12}", _compact(line)):
            rows[-1][0] += _compact(line)
        elif line.strip():
            return None
    values = [
        number for project, number in rows if _project(project) == _project(match[1])
    ]
    if unit != match[4] or values != [match[3]]:
        return None
    return match[3] + unit


_SOUND = re.compile(
    r"([\w#]{2,24}?)的?(\d{1,2})(?:小时|h)(?:噪声)?等效声级(?:是|为)(\d+(?:\.\d+)?)(dB\(A\))?。?"
)
_HEADER = re.compile(
    r"(?:车间)?(?:岗位/工种|工种|岗位)(\d+)h等效声级(\d+)h等效声级职业接触限值结果判定"
)


def _sound_rows(body, role):
    columns = None
    lines = body.splitlines()
    for index, line in enumerate(lines):
        header = _HEADER.fullmatch(_compact(line))
        if header:
            columns = header.groups()
            units = _compact(lines[index + 1]) if index + 1 < len(lines) else ""
            continue
        if re.match(r"\s*(?:表\s*\d|车间|序号)", line):
            columns = None
        fields = unicodedata.normalize("NFKC", line).split()
        if columns and any(f.replace("#", "号") == role for f in fields[:2]):
            yield columns, fields, units


def _sound(match, src, original):
    # A packed window may discard the units row. The header and entire data row
    # must coincide with a unique row in the same revision and on the same page.
    role = match[1].replace("#", "号")
    visible = list(_sound_rows(src["text"], role))
    if len(visible) != 1:
        return None
    columns, fields, units = visible[0]
    if (
        columns.count(match[2]) != 1
        or len(fields) != 5
        or fields[0].replace("#", "号") != role
        or not all(re.fullmatch(r"\d+(?:\.\d+)?", v) for v in fields[1:4])
        or fields[1 + columns.index(match[2])] != match[3]
    ):
        return None
    if original:
        rows = list(_sound_rows(original["text"], role))
        if len(rows) != 1 or rows[0][:2] != (columns, fields):
            return None
        actual = rows[0][2]
        if units.startswith("[") and units != actual:
            return None
        units = actual
    if units != "[dB(A)]" * 3:
        return None
    return match[3] + " dB(A)"


_STANDARD = re.compile(
    r"([\u4e00-\u9fff]{2,12}?)(?:检测|测量)结果(不?符合)(《[^《》。]{2,100}》\([A-Z0-9./-]+\)的限值要求)。?"
)


def _standard(question, text, match, body):
    subject, predicate, title = match.groups()
    # Match the named factor and conclusion together. A neighbouring factor
    # assessed against the same standard cannot supply the predicate.
    pattern = re.compile(
        r"(?:^|(?<=[:;。])|接触|显示)"
        + re.escape(subject)
        + r"(?:强度|浓度|(?:检测|测量)结果)?(不?符合)"
        + re.escape(title)
        + r"。"
    )
    folded = _compact(body)
    found = list(pattern.finditer(folded))
    if len(found) != 1 or found[0][1] != predicate:
        return None
    quote = re.search(r"《[^《》]+》", text)[0]

    def restore_spacing(m):
        return quote if _compact(m[0]) == _compact(quote) else m[0]

    normalized = re.sub(r"《[^《》]{2,120}》", restore_spacing, body)
    # Only quote an explicit recorded timing limitation adjoining this finding.
    if re.search(r"为什么|为何|原因", question) and "补测" in question:
        reason = re.match(
            r"(本次"
            + re.escape(subject)
            + r"(?:检测|测量)时间不属于[\u4e00-\u9fff]{2,10}季节),建议[^。]{1,60}补测",
            folded[found[0].end() :],
        )
        if reason:
            text = text.rstrip("。") + "。" + reason[1] + "。"
            normalized += "\n" + reason[1] + "。"
    return text, normalized


def bind_measures(question, text, cited, hits=()):
    """Return a validation copy and displayed text, or None for a mismatched cell."""
    if len(cited) != 1:
        return text, cited
    src = cited[0]
    if (
        src.get("library") == "public"
        or not (src.get("source") or "").lower().endswith(".pdf")
        or not re.fullmatch(r"page\[\d+\]", src.get("locator") or "")
    ):
        return text, cited
    claim = _compact(text)
    body = src["text"]
    if not any(word in claim for word in ("等效声级", "限值要求", "万元", "元")):
        return text, cited
    originals = [v for v in hits if src.get("id") and v.get("id") == src["id"]]
    if len(originals) > 1 or (
        originals
        and any(
            src.get(k) != originals[0].get(k)
            for k in ("source", "locator", "document_id", "document_revision")
        )
    ):
        return text, cited
    original = originals[0] if originals else None
    if (match := _COST.fullmatch(claim)) and _BUDGET.search(_compact(body)):
        value = _amount(match, body)
        if not value or (original and _amount(match, original["text"]) != value):
            return None
        body += "\n" + value
    elif (match := _SOUND.fullmatch(claim)) and "等效声级" in body:
        value = _sound(match, src, original)
        if not value:
            return None
        body += "\n" + value
        if not match[4]:
            text = text.rstrip("。 ") + " dB(A)。"
    elif match := _STANDARD.fullmatch(claim):
        pair = _standard(question, text, match, body)
        if not pair:
            return None
        if original:
            full = _standard(question, text, match, original["text"])
            if not full or full[0] != pair[0]:
                return None
        text, body = pair
    else:
        return text, cited
    return text, [dict(src, text=body)]
