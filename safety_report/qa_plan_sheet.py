"""Read a complete, visible Excel record from the store's authorized QA view."""

import re
import unicodedata

from .qa_docling import _visible


def _literal(value):
    """Reject ambiguous delimiters, formula-like text and spreadsheet errors."""
    if not isinstance(value, str) or not value or not value.isprintable():
        return False
    text = unicodedata.normalize("NFKC", value)
    if text != text.strip() or "|" in text or "=" in text or text[0] in "@#":
        return False
    if text[0] in "+-":
        return bool(re.fullmatch(r"[+-][0-9]+(?:\.[0-9]+)?", text))
    return text.casefold() not in {
        "nan",
        "inf",
        "infinity",
        "n/a",
        "null",
        "***",
        "...",
    }


def _authorized_row(row):
    # EnterpriseStore.search supplies only approved revisions. Metadata alone
    # cannot grant access. The caller also rechecks the revision before use.
    if not isinstance(row, dict):
        return False
    doc, rev = row.get("document_id"), row.get("document_revision")
    source = row.get("source")
    return (
        row.get("library") == "internal"
        and row.get("corpus") == "project"
        and row.get("classification", "internal") == "internal"
        and row.get("status", "approved") == "approved"
        and row.get("kind") == "paragraph"
        and isinstance(source, str)
        and re.fullmatch(r"[^/\\\r\n]+\.xlsx", source, re.IGNORECASE)
        and isinstance(doc, str)
        and re.fullmatch(r"[\w-]+", doc)
        and type(rev) is int
        and 0 < rev < 2**63
        and isinstance(row.get("id"), str)
        and row["id"].startswith(f"{doc}:{rev}:")
        and re.fullmatch(r"0|[1-9][0-9]*", row["id"].split(":", 2)[2])
        and isinstance(row.get("sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
        and type(row.get("sheet_index")) is int
        and row["sheet_index"] > 0
        and _literal(row.get("sheet_name"))
        and not any(
            row.get(k)
            for k in (
                "article_label",
                "cell_address",
                "table_rows",
                "table_overflow",
                "offset",
                "formula",
                "formulas",
            )
        )
    )


def _aligned(row, sheet, number, headers):
    """Accept at most one Docling region, with headers on this same sheet."""
    if "docling" not in row:
        return "docling_header_locators" not in row
    meta = row["docling"]
    if not isinstance(meta, dict) or not _visible(row):
        return False
    regions = meta.get("regions")
    if not isinstance(regions, list) or len(regions) != 1:
        return False
    region = regions[0]
    if not isinstance(region, dict) or "group" in region:
        return False
    mapping = region.get("headers")
    if not isinstance(mapping, dict) or mapping.keys() != headers.keys():
        return False
    positions = set()
    for col, ref in mapping.items():
        if (
            not isinstance(ref, list)
            or len(ref) != 2
            or type(ref[0]) is not int
            or ref[1] != col
            or not 1 <= ref[0] < number
        ):
            return False
        positions.add(ref[0])
    if len(positions) != 1:
        return False
    head = positions.pop()
    locators = [f"{sheet}:row[{head}]"]
    if "title" in region:
        first = min(headers, key=lambda k: (len(k), k))
        if (
            head < 2
            or region["title"] != [head - 1, first]
            or type(region["title"][0]) is not int
        ):
            return False
        titles = {label.partition(" / ")[0] for label in headers.values()}
        if len(titles) != 1 or any(
            not _literal(h.partition(" / ")[2]) for h in headers.values()
        ):
            return False
        locators.insert(0, f"{sheet}:row[{head - 1}]")
    return row.get("docling_header_locators") == locators


def sheet_fields(chunk) -> tuple[tuple[str, str], ...]:
    """Return visible pairs only. Raw cells can veto a row but never fill a gap."""
    if not _authorized_row(chunk):
        return ()
    raw, text = chunk.get("raw_text"), chunk.get("text")
    headers, locator = chunk.get("sheet_headers"), chunk.get("locator")
    if (
        not isinstance(raw, str)
        or not isinstance(text, str)
        or not isinstance(locator, str)
        or not isinstance(headers, dict)
        or not 2 <= len(headers) <= 256
    ):
        return ()
    match = re.fullmatch(
        r"(xl/worksheets/sheet[1-9][0-9]*\.xml):row\[([1-9][0-9]{0,6})\]", locator
    )
    if not match or not 2 <= int(match[2]) <= 1048576:
        return ()
    sheet, _, body = text.partition("\n")
    if sheet != chunk["sheet_name"]:
        return ()
    visible, cells = body.split(" | ", len(headers)), raw.split(" | ", len(headers))
    if not len(visible) == len(cells) == len(headers):
        return ()

    fields = []
    labels = set()
    previous = (0, "")
    for pair, cell in zip(visible, cells, strict=True):
        label, sep, value = pair.partition("=")
        if not sep or not _literal(label) or not _literal(value):
            return ()
        canonical = "".join(unicodedata.normalize("NFKC", label).casefold().split())
        if canonical in labels or not re.search(r"[a-z一-龥]", canonical):
            return ()
        labels.add(canonical)
        address, _, original = cell.partition("=")
        col = address.removesuffix(match[2])
        position = (len(col), col)
        if (
            not re.fullmatch(r"[A-Z]{1,3}", col)
            or not previous < position <= (3, "XFD")
            or address != col + match[2]
            or headers.get(col) != label
            or original != value
        ):
            return ()
        previous = position
        fields.append((label, value))
    if not _aligned(chunk, match[1], int(match[2]), headers):
        return ()
    return tuple(fields)
