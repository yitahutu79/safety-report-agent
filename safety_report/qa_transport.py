"""Find original SDS transport fields inside an explicitly named transport block."""

from __future__ import annotations

import re
import unicodedata

_MODE = re.compile(r"(?<![A-Z0-9])(?:ADR(?:\s*/\s*RID)?|RID|ADN|IMDG|IATA)(?![A-Z0-9])")
_PAGE = re.compile(r"page\[(\d+)\]")
_FIELDS = {
    "un": r"联合国(?:危险货物)?编号|联合国危险货物号|UN(?:编号|号|NO\.?|NUMBER)",
    "name": r"(?:(?:联合国|正式|正确|适当)的?)?运输名称|运输专用名称|PROPERSHIPPINGNAME",
    "class": r"(?:运输)?危险性?(?:类别|分类)|运输类别|(?<!包装)类别|HAZARDCLASS",
    "label": r"标签|标贴|LABEL",
    "adr_number": r"(?:ADR)?危险化学品编号|危险(?:性|识别)编号|KEMLER",
    "tunnel": r"隧道限制(?:代码|编码)?",
    "packing": r"包装(?:类别|分类|等级|组别|组)|PACKINGGROUP",
    "environment": r"环境危险|环境危害|海洋污染物|ENVIRONMENTALHAZARD",
    "ems": r"EMS(?:NO\.?)?",
    "precautions": r"运输注意事项|运输特别注意事项",
}


def _compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).upper())


def _mode(value):
    return "ADR/RID" if value.startswith(("ADR", "RID")) else value


def _page(row):
    match = _PAGE.fullmatch(str(row.get("locator", "")))
    return int(match[1]) if match else None


def _adjacent(left, right):
    # A missing portion can include a complete short mode heading.
    if any(
        left.get(key) != right.get(key)
        for key in ("source", "document_id", "document_revision", "sha256", "library")
    ):
        return False
    previous, current = _page(left), _page(right)
    if previous is None or current is None:
        return False
    start, end = left.get("offset"), right.get("offset")
    if current == previous + 1:
        footer = re.search(r"(\d+)\s*/\s*(\d+)\s*$", left.get("text", ""))
        return end == 0 and footer is not None and int(footer[1]) == previous < int(footer[2])
    if current != previous:
        return False
    if isinstance(start, int) and isinstance(end, int):
        return end - start - len(left["text"]) in (0, 1)
    # For original ordered rows without offsets, check a revisioned chunk id
    # when available. Never bridge a hole in a ranked subset.
    if start is not None or end is not None:
        return False
    prefix, _, seq = str(left.get("id", "")).rpartition(":")
    if prefix and seq.isdecimal():
        return right.get("id") == f"{prefix}:{int(seq)+1}"
    return True


def transport_hits(question: str, rows: list[dict]) -> list[dict]:
    """Select fields from one SDS in original order, preserving source text and ids.

    A heading may be the last line of the preceding block's last chunk. The
    heading id is metadata for the caller to add the original citation separately.
    """
    query = unicodedata.normalize("NFKC", question).upper()
    modes = {_mode(m[0]) for m in _MODE.finditer(query)}
    if not modes:
        return []
    folded = _compact(query)
    wanted = {key for key, pattern in _FIELDS.items() if re.search(pattern, folded)}
    if not wanted:
        return []
    result = []
    previous = None
    heading = None
    subsection = 0
    for row in rows:
        if previous is None or not _adjacent(previous, row):
            heading = None
        previous = row
        owners = set()
        matched = set()
        for raw_line in row.get("text", "").splitlines():
            line = _compact(raw_line)
            if not line:
                continue
            title = line.rstrip(":")
            # In two-column tables the mode and its explicit non-regulated
            # status can share a line. Retain conditions below that line for
            # questions about the scope of the entry. Do not infer that a
            # following exception supplies the mode's own UN number.
            inline = re.fullmatch(r"(IATA|IMDG|ADR|RID|ADN):?(?:未作规定|未规定|不适用|不受管制|NOTREGULATED)[。.]?", title)
            if inline and re.search("另提|另列|例外|单独列项|适用条件|特殊情形", folded):
                heading = None
                if inline[1] in modes and len(modes) == 1:
                    owners.add((inline[1], row.get("id")))
                    matched.add((inline[1], row.get("id")))
                continue
            if _MODE.fullmatch(title):
                heading = (_mode(title), row.get("id"))
                subsection = 0
                continue
            if not heading:
                continue
            if re.match(r"第\d+部分|SECTION\d+|[A-Z][A-Z/-]{2,12}:?$", line):
                heading = None
                continue
            section = re.match(r"(\d+)\.(\d+)", line)
            if section:
                number = int(section[2])
                # Several templates number both the classification and the
                # packing group 14.3. Use labels, never the number as the field.
                if section[1] != "14" or number < subsection or number >= 7:
                    heading = None
                    continue
                subsection = number
                line = line[section.end():]
            keys = {k for k, pattern in _FIELDS.items() if re.match(pattern, line)}
            if keys:
                owners.add(heading)
                if keys & wanted:
                    matched.add(heading)
        # A chunk containing actual data from two modes cannot be quoted as
        # a single mode without cutting or rewriting the original evidence.
        if len(owners) == 1 and matched:
            mode, heading_id = next(iter(matched))
            if mode in modes:
                result.append(dict(row, qa_transport=mode, qa_transport_heading_id=heading_id))
    return result
