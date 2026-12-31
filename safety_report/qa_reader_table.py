"""Lossless row labels for the model's view of a complete Word evidence block."""

import re
import unicodedata

from .qa_docling import _hash, _label, _visible


def _keys(line):
    return tuple(
        "".join(unicodedata.normalize("NFKC", cell).casefold().split()) for cell in line
    )


def render_table(row: dict) -> str:
    """Repeat column names without changing evidence, inferring cells or splitting IDs."""
    raw = row["text"]
    matrix = row.get("table_rows")
    loc = row.get("locator") or ""
    if (
        row.get("kind") != "table"
        or row.get("table_simple") is not True
        or not (row.get("source") or "").lower().endswith(".docx")
        or not re.fullmatch(r"body\[[0-9]+\]", loc)
        or row.get("offset", 0) != 0
        or row.get("table_start_row") != 2
        or row.get("table_overflow")
        or row.get("header_locator")
        or row.get("table_group")
        or row.get("raw_text", raw) != raw
        or not isinstance(matrix, list)
        or len(matrix) < 2
        or not isinstance(matrix[0], list)
        or len(matrix[0]) < 2
    ):
        return raw

    header, *lines = matrix
    if any(
        not isinstance(line, list)
        or len(line) != len(header)
        or any(
            not isinstance(v, str)
            or re.search(r"[|=｜＝\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", v)
            for v in line
        )
        for line in matrix
    ):
        return raw
    names = _keys(header)
    if (
        not all(map(_label, names))
        or len(set(names)) != len(names)
        or any(_keys(line) == names for line in lines)
        or "\n".join(" | ".join(line) for line in matrix) != raw
    ):
        return raw

    if "docling" in row:
        meta = row["docling"]
        if (
            not isinstance(meta, dict)
            or not _visible(row)
            or meta.get("header_sha256") != _hash(repr(header))
            or meta.get("header_locators") != [f"{loc}/tr[0]"]
            or meta.get("row_locators")
            != [f"{loc}/tr[{i}]" for i in range(1, len(matrix))]
        ):
            return raw
    return "\n".join(
        " | ".join(
            f"{label}={value}" for label, value in zip(header, line, strict=True)
        )
        for line in lines
    )
