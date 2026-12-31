"""Recover structure inside one authorized revision without changing quote offsets or IDs."""

import itertools
import re
from collections import defaultdict

_SHEET = re.compile(r"(xl/worksheets/sheet\d+\.xml):row\[(\d+)\]", re.IGNORECASE)
_CELL = re.compile(r"([A-Z]{1,3})(\d+)=(.*)", re.DOTALL)
_CN = r"[一二三四五六七八九十百千〇零0-9]+"
_ARTICLE = re.compile(
    rf"^(第\s*{_CN}\s*条(?:之{_CN})?)(?!规定|所[列述指]|\s*第{_CN}[项款])"
)
_ITEM = re.compile(rf"^[（(]({_CN})[）)]")
_TITLE = re.compile(rf"^(?:第{_CN}[章节编部分]|附件|附表|附录|表\s*\d)")
_CAPTION = re.compile(r"^(?:续表|表)\s*\d")


def _compact(value):
    # Remove intra-cell hard wraps, but preserve ordinary spaces and separators.
    return re.sub(r"\s*\n\s*", "", value).strip()


def attach_table_rows(document):
    """Index whole Word rows against their original block windows, including merged cells."""
    windows = defaultdict(list)
    for chunk in document["chunks"]:
        if chunk.get("kind") == "table":
            windows[chunk["locator"]].append(chunk)
    for block in document["blocks"]:
        rows = block.get("rows")
        parts = windows.get(block["locator"])
        if not rows or not parts or len(rows) < 2:
            continue
        layout = block.get("table_layout", {})
        count = layout.get("header_rows", 1)
        if not 0 < count < len(rows):
            continue
        header = [
            " / ".join(dict.fromkeys(_compact(v) for v in col if v.strip()))
            for col in zip(*rows[:count])
        ]
        if not header or sum(map(len, header)) > 640:
            continue
        # A flattened grid cannot distinguish merged cells from repeated values.
        # Record this while the original Word geometry is still available.
        cells = layout.get("cells", [])
        if (
            len(parts) == 1
            and count == 1
            and not (block.get("table_has_objects") or block.get("table_complex"))
            and len(cells) == len(rows) * len(header)
            and parts[0]["text"] == block["text"]
            and all(c["rowspan"] == c["colspan"] == 1 for c in cells)
        ):
            parts[0]["table_simple"] = True
        # Word hard wraps are indistinguishable from actual row boundaries after flattening.
        # Carry the native rows only where the raw source can be mapped unambiguously.
        start = window = 0
        for index, row in enumerate(rows):
            length = len(" | ".join(row))
            if index >= count:
                while window + 1 < len(parts) and start >= parts[window + 1]["offset"]:
                    window += 1
                if length <= 2200:
                    chunk = parts[window]
                    chunk.setdefault("table_rows", [header]).append(
                        [_compact(v) for v in row]
                    )
                    chunk.setdefault("table_start_row", index + 1)
                else:
                    parts[window]["table_overflow"] = True
            start += length + 1


def _cells(chunk):
    cells = {}
    for entry in re.split(r" \| (?=[A-Z]{1,3}\d+=)", chunk["text"]):
        match = _CELL.fullmatch(entry)
        if match:
            cells[match[1]] = _compact(match[3])
    return cells


def _sheet_context(sheet):
    """Map fields by actual column address, never by the order of populated cells."""
    headers = {}
    for index, row in enumerate(sheet):
        cells = _cells(row)
        present = {k: v for k, v in cells.items() if v}
        if (
            not headers
            and index < 10
            and len(present) >= max(2, len(cells) * 0.5)
            and all(
                len(v) < 80 and re.search(r"[\u4e00-\u9fffA-Za-z]", v)
                for v in present.values()
            )
        ):
            headers = present
            continue
        if not headers or not present:
            continue
        row["sheet_headers"] = headers
        body = " | ".join(
            f"{headers.get(col, col)}={value}" for col, value in present.items()
        )
        row.update(
            raw_text=row["text"],
            text="\n".join(filter(None, (row.get("sheet_name"), body))),
        )


def _ordinal(number):
    digits = "零一二三四五六七八九"
    if number < 10:
        return digits[number]
    if number < 100:
        tens, units = divmod(number, 10)
        return (
            (digits[tens] if tens > 1 else "") + "十" + (digits[units] if units else "")
        )
    return str(number)


def _carry_across_page(chunks):
    """Restore a captioned table after a page footer inside one revision only."""
    prior = None
    for chunk in chunks:
        rows = chunk.get("table_rows") or []
        if not rows:
            # Do not carry across prose, other headings or another table caption.
            if not re.fullmatch(
                r".{0,70}第\d+页共\d+页", re.sub(r"\s+", "", chunk.get("text") or "")
            ):
                prior = None
            continue
        if (
            prior
            and not chunk.get("table_overflow")
            and not chunk.get("offset")
            and prior.get("source_heading") == chunk.get("source_heading")
            and len(rows) >= 2
            and all(len(row) == len(prior["table_rows"][0]) for row in rows)
            and all(re.fullmatch(r"\d{1,6}", row[0].strip()) for row in rows)
            and all(
                int(row[0]) == int(prior["table_rows"][-1][0]) + i
                for i, row in enumerate(rows, 1)
            )
        ):
            chunk["table_rows"] = [prior["table_rows"][0], *rows]
            chunk["inherited_caption"] = prior["inherited_caption"]
            chunk["header_locator"] = prior.get("header_locator") or prior.get(
                "locator"
            )
        prior = None
        if (
            chunk.get("inherited_caption")
            and len(rows) > 1
            and len(rows[0]) >= 3
            and re.sub(r"\s+", "", chunk["table_rows"][0][0]) in {"序号", "编号"}
            and not chunk.get("table_overflow")
            and rows[-1]
            and re.fullmatch(r"\d{1,6}", rows[-1][0].strip())
        ):
            prior = chunk


def _text_context(chunks):
    article = intro = caption = table_title = ""
    paragraph = 0
    for before, current in itertools.pairwise(chunks):
        line = (before.get("text") or "").strip()
        if current.get("kind") == "table" and len(line) <= 120 and _CAPTION.match(line):
            current["inherited_caption"] = line
    _carry_across_page(chunks)
    previous_header = None
    previous_clause = None
    table_group = ""
    for chunk in chunks:
        raw = chunk.get("text") or ""
        text = raw.strip()
        if chunk.get("kind") == "table":
            article = ""
            rows = chunk.get("table_rows")
            if not rows and not chunk.get("offset") and not chunk.get("table_overflow"):
                # Legacy chunks lack cell boundaries. Do not guess a row layout if it is ragged.
                lines = [line.split(" | ") for line in text.splitlines()]
                if (
                    len(lines) > 1
                    and len(lines[0]) > 1
                    and all(len(line) == len(lines[0]) for line in lines)
                ):
                    rows = chunk["table_rows"] = lines
            if rows and not chunk.get("table_overflow"):
                caption = chunk.pop("inherited_caption", None) or caption
                if caption or rows[0] != previous_header:
                    table_title = caption
                if not chunk.get("offset") or rows[0] != previous_header:
                    table_group = ""
                if table_group:
                    chunk["table_group"] = table_group
                for row in rows[1:]:
                    if len(row) >= 2 and len(set(row)) == 1 and 1 < len(row[0]) <= 80:
                        table_group = row[0]
                previous_header = rows[0]
                body = "\n".join(" | ".join(row) for row in rows)
                chunk.update(
                    raw_text=raw,
                    table_caption=table_title,
                    text="\n".join(filter(None, (table_title, body))),
                )
            caption = ""
            continue
        previous_header = None
        caption = text if len(text) <= 120 and _CAPTION.match(text) else ""
        if not chunk.get("locator", "").startswith(("body[", "paragraph[")) or not text:
            article = ""
            continue
        heading = _ARTICLE.match(text)
        if heading:
            article = re.sub(r"\s+", "", heading[1])
            intro = text[heading.end() :].strip()
            paragraph = 1
            previous_clause = chunk.get("id")
            chunk["article_label"] = article
        elif article:
            item = _ITEM.match(text)
            if item and intro.endswith(("：", ":")):
                previous_clause = None
                label = f"第{item[1]}项"
                chunk.update(
                    article_label=article,
                    article_item=label,
                    raw_text=raw,
                    text=f"{article}{label} {intro}\n{text}",
                )
            elif (
                _TITLE.match(text)
                or chunk.get("offset")
                or item
                or not text.endswith(("。", "；", "：", ":", "！", "？"))
            ):
                article = ""
            else:
                if previous_clause and "前款" in text:
                    chunk["previous_clause_id"] = previous_clause
                previous_clause = chunk.get("id")
                paragraph += 1
                label = "第" + _ordinal(paragraph) + "款"
                intro = text
                chunk.update(
                    article_label=article,
                    article_paragraph=label,
                    raw_text=raw,
                    text=f"{article}{label} {text}",
                )


def qa_context(chunks):
    """Ephemeral retrieval view for already authorized, complete document revisions only."""
    result = [dict(chunk) for chunk in chunks]
    groups = defaultdict(list)
    sheets = defaultdict(list)
    for chunk in result:
        identity = tuple(
            chunk.get(key)
            for key in (
                "library",
                "document_id",
                "document_revision",
                "source",
                "sha256",
            )
        )
        match = _SHEET.fullmatch(chunk.get("locator") or "")
        if match:
            sheets[identity, match[1]].append(chunk)
        else:
            groups[identity].append(chunk)
    for sheet in sheets.values():
        _sheet_context(sheet)
    for document in groups.values():
        _text_context(document)
    return result
