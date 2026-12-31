"""Optional Office-only Docling structure overlay for the local QA experiment.

The original parser owns every quote and locator. Docling supplies table
boundaries, spans and column relationships. No converted document text is stored.
Resolve cell references only on a whole authorized revision, after qa_context
and before retrieval. Never apply this to a model's selected evidence.
"""

import hashlib
import re
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from .enterprise_structure import _SHEET, _cells, _compact


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _convert(blob, filename):
    # Only instantiate the declarative Office backend. This avoids PDF model
    # initialization, OCR, chart rendering and remote document loading.
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.document import InputDocument

        if filename.lower().endswith(".docx"):
            from docling.backend.msword_backend import MsWordDocumentBackend as Backend

            fmt = InputFormat.DOCX
        else:
            from docling.backend.msexcel_backend import (
                MsExcelDocumentBackend as Backend,
            )

            fmt = InputFormat.XLSX
    except ImportError as exc:
        raise RuntimeError("未安装可用的 Docling Office 后端，未进行结构增强") from exc
    doc = InputDocument(
        path_or_stream=BytesIO(blob), filename=filename, format=fmt, backend=Backend
    )
    try:
        if not doc.valid or doc._backend is None:
            raise ValueError("Docling 无法读取该 Office 文件")
        return doc._backend.convert().tables
    finally:
        doc.release()


def _key(rows):
    return tuple(tuple(" ".join(v.split()) for v in row) for row in rows)


def _label(value):
    return (
        0 < len(value) <= 76
        and not re.search(r"[|=\n]", value)
        and bool(re.search(r"[一-龥a-zA-Z]", value))
        and not re.fullmatch(r"[a-zA-Z]{1,4}\d+", value)
    )


def _stamp(row, digest):
    return row.setdefault(
        "docling",
        {
            "sha256": digest,
            "locator": row["locator"],
            "text_sha256": _hash(row["text"]),
        },
    )


def _word(blob, chunks, tables, digest, skipped):
    from .documents import read_docx

    blocks, _ = read_docx(BytesIO(blob))
    native = defaultdict(list)
    by_locator = defaultdict(list)
    for row in chunks:
        by_locator[row["locator"]].append(row)
    for block in blocks:
        if block["kind"] == "table":
            native[_key(block["rows"])].append(block)
    candidates = defaultdict(list)
    for table in tables:
        data = table.data
        if not (
            2 <= data.num_cols <= 256
            and data.num_rows >= 2
            and data.num_rows * data.num_cols <= 100000
        ):
            skipped["unsupported_grid"] += 1
            continue
        candidates[_key([[c.text for c in line] for line in data.grid])].append(table)
    accepted = 0
    for key, matches in candidates.items():
        if len(matches) != 1 or len(native[key]) != 1:
            skipped["unmatched_or_ambiguous_grid"] += len(matches)
            continue
        table = matches[0]
        block = native[key][0]
        loc = block["locator"]
        rows = block["rows"]
        if block.get("table_has_objects") or not any(
            c.column_header and c.start_row_offset_idx == 0
            for c in table.data.table_cells
        ):
            skipped["nested_or_no_header"] += 1
            continue
        header_rows = block["table_layout"]["header_rows"]
        if (
            not 0 < header_rows < len(rows)
            or sum(_label(_compact(s)) for s in set(rows[0])) < 2
        ):
            skipped["uncertain_header"] += 1
            continue
        found = False
        expected_header = [
            " / ".join(dict.fromkeys(_compact(v) for v in col if v.strip()))
            for col in zip(*rows[:header_rows])
        ]
        for chunk in by_locator[loc]:
            start = chunk.get("table_start_row", 0) - 1
            data = chunk.get("table_rows", [])
            offset = chunk.get("offset", 0)
            if (
                start < header_rows
                or len(data) < 2
                or data[0] != expected_header
                or chunk.get("table_overflow")
                or chunk["text"] != block["text"][offset : offset + len(chunk["text"])]
                or data[1:]
                != [
                    [_compact(x) for x in row]
                    for row in rows[start : start + len(data) - 1]
                ]
            ):
                continue
            meta = _stamp(chunk, digest)
            # Native Word body and tr positions are both zero-based.
            meta.update(
                table_ref=table.self_ref,
                header_sha256=_hash(repr(expected_header)),
                row_locators=[
                    f"{loc}/tr[{i}]" for i in range(start, start + len(data) - 1)
                ],
                header_locators=[f"{loc}/tr[{i}]" for i in range(header_rows)],
            )
            found = True
        if found:
            accepted += 1
        else:
            skipped["no_matching_window"] += 1
    return accepted


def _sheet_layout(table, rows):
    """Return the Docling table origin and cells only when native coordinates agree."""
    from openpyxl.utils import get_column_letter

    if len(table.prov) != 1:
        return None
    prov = table.prov[0]
    box = prov.bbox
    if box.coord_origin.value != "TOPLEFT":
        return None
    left, top, right, bottom = box.as_tuple()
    data = table.data
    if (
        min(left, top) < 0
        or any(int(x) != x for x in (left, top, right, bottom))
        or right - left != data.num_cols
        or bottom - top != data.num_rows
        or right > 16384
        or bottom > 1048576
        or data.num_cols > 256
        or data.num_rows < 2
    ):
        return None
    left, top = int(left) + 1, int(top) + 1
    cells = {}
    for cell in data.table_cells:
        if not cell.text.strip():
            continue
        r, c = cell.start_row_offset_idx, cell.start_col_offset_idx
        if not (
            0 <= r < cell.end_row_offset_idx <= data.num_rows
            and 0 <= c < cell.end_col_offset_idx <= data.num_cols
        ):
            return None
        col = get_column_letter(left + c)
        row = rows.get(top + r)
        value = _compact(cell.text)
        if row is None or col not in row:
            return None
        # Docling can round numbers for display. Those cells are not labels.
        # Do not use formatted or mismatched strings for any header or group.
        if row[col] != value:
            if _label(value) or _label(row[col]):
                return None
            continue
        if (r, c) in cells:
            return None
        cells[r, c] = cell
    return top, left, cells


def _excel(path, chunks, tables, digest, skipped):
    from openpyxl.utils import get_column_letter as letter

    from .enterprise_ingest import _parse_native

    originals = {h["locator"]: h for h in _parse_native(path)}
    pages = defaultdict(dict)
    by_page = defaultdict(dict)
    for row in chunks:
        loc = row["locator"]
        actual = originals.get(loc)
        match = _SHEET.fullmatch(loc)
        if (
            not match
            or not actual
            or not row.get("sheet_index")
            or any(
                actual.get(k) != row.get(k)
                for k in ("text", "sheet_name", "sheet_index")
            )
        ):
            raise ValueError("工作表原文、物理行或页签与输入分片不一致")
        page, num = row["sheet_index"], int(match[2])
        if num in pages[page]:
            raise ValueError("工作表存在重复行定位")
        pages[page][num] = _cells(row)
        by_page[page][num] = row
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("解析期间原件内容改变")
    accepted = 0
    for table in tables:
        page = table.prov[0].page_no if table.prov else None
        layout = _sheet_layout(table, pages.get(page, {}))
        if not layout:
            skipped["unsupported_or_mismatched_region"] += 1
            continue
        top, left, cells = layout
        native = pages[page]
        data = table.data
        headers = {}
        labels = [(c, cell) for (r, c), cell in cells.items() if r == 0]
        # An initial data row, especially numeric quantities, is not a header.
        if len(labels) >= 2 and all(
            x.column_header and x.row_span == 1 and x.col_span == 1 and _label(x.text)
            for _, x in labels
        ):
            for c, _ in labels:
                headers[letter(left + c)] = [top, letter(left + c)]
        elif len(labels) == 1 and labels[0][0] == 0 and _label(labels[0][1].text):
            second = [(c, x) for (r, c), x in cells.items() if r == 1]
            if len(second) == data.num_cols >= 2 and all(
                _label(x.text) and x.col_span == x.row_span == 1 for _, x in second
            ):
                for c, _ in second:
                    headers[letter(left + c)] = [top + 1, letter(left + c)]
        if len({native[n][col] for n, col in headers.values()}) != len(headers):
            headers = {}
        # A group title must be aligned with the start of this Docling
        # region. Never attach a detached singleton in a neighboring column.
        title = None
        if headers:
            above = next(iter(headers.values()))[0] - 1
            cols = [letter(i) for i in range(left, left + data.num_cols)]
            nonempty = [col for col in cols if native.get(above, {}).get(col)]
            if nonempty == [cols[0]] and _label(native[above][cols[0]]):
                title = [above, cols[0]]
        groups = {}
        for (r, c), cell in cells.items():
            if (
                c == 0
                and cell.row_span > 1
                and cell.col_span == 1
                and _label(cell.text)
            ):
                for n in range(top + r, top + r + cell.row_span):
                    groups[n] = [top + r, letter(left)]
        found = False
        start = next(iter(headers.values()))[0] + 1 if headers else top
        for num in range(start, top + data.num_rows):
            chunk = by_page[page].get(num)
            if not chunk:
                continue
            keys = list(headers)
            if not any(native[num].get(k) for k in keys) and num not in groups:
                continue
            entry = {
                "table_ref": table.self_ref,
                "headers": {k: headers[k] for k in keys},
            }
            if title and keys:
                entry["title"] = title
            if num in groups:
                entry["group"] = groups[num]
            _stamp(chunk, digest).setdefault("regions", []).append(entry)
            for r, c in [
                *entry["headers"].values(),
                *(entry[key] for key in ("group", "title") if key in entry),
            ]:
                _stamp(by_page[page][r], digest)
            found = True
        if found:
            accepted += 1
        else:
            skipped["no_unambiguous_labels"] += 1
    return accepted


def parse_with_docling(path, chunks):
    """Annotate copies of native chunks; a skipped table never supplies evidence."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in {".docx", ".xlsx"}:
        raise ValueError("Docling 离线结构增强只支持 DOCX 和 XLSX")
    blob = path.read_bytes()
    with ZipFile(BytesIO(blob)) as archive:
        if sum(x.file_size for x in archive.infolist()) > 150_000_000:
            raise ValueError("Office 解包体积过大")
    digest = hashlib.sha256(blob).hexdigest()
    result = [dict(row) for row in chunks]
    for row in result:
        if row.get("source") != path.name or row.get("sha256", digest) != digest:
            raise ValueError("原件与分片来源或文件指纹不匹配")
        row.pop("docling", None)
    tables = _convert(blob, path.name)
    skipped = Counter()
    if ext == ".docx":
        accepted = _word(blob, result, tables, digest, skipped)
    else:
        accepted = _excel(path, result, tables, digest, skipped)
    annotated = sum(
        bool(
            r.get("docling", {}).get("regions")
            or r.get("docling", {}).get("row_locators")
        )
        for r in result
    )
    return result, {
        "status": "skipped" if not accepted else "partial" if skipped else "ok",
        "format": ext[1:],
        "tables": len(tables),
        "matched_tables": accepted,
        "enhanced_chunks": annotated,
        "skipped": dict(skipped) if tables else {"no_tables": 1},
    }


def _scope(row):
    return tuple(
        row.get(k)
        for k in (
            "library",
            "document_id",
            "document_revision",
            "source",
            "sha256",
            "sheet_index",
            "sheet_name",
        )
    )


def _visible(row):
    meta = row.get("docling", {})
    if (
        not meta
        or row.get("locator") != meta.get("locator")
        or row.get("library") == "public"
        or row.get("corpus") == "approved_knowledge"
    ):
        return False
    if row.get("sha256") and row["sha256"] != meta.get("sha256"):
        return False
    return _hash(row.get("raw_text", row["text"])) == meta.get("text_sha256")


def apply_docling_context(chunks):
    """Resolve verified references within each original, authorized source revision."""
    result = [dict(row) for row in chunks]
    sheets = defaultdict(dict)
    for row in result:
        if not _visible(row):
            continue
        match = _SHEET.fullmatch(row["locator"])
        if match:
            sheet = sheets[_scope(row), match[1], row["docling"]["sha256"]]
            num = int(match[2])
            sheet[num] = row if num not in sheet else None
        elif row.get("table_rows") and row["docling"].get("row_locators"):
            if _hash(repr(row["table_rows"][0])) != row["docling"]["header_sha256"]:
                continue
            caption = row.get("table_caption", "")
            header = " | ".join(row["table_rows"][0])
            if not row["text"].startswith("\n".join(filter(None, (caption, header)))):
                continue
            headers = list(dict.fromkeys(x for x in row["table_rows"][0] if _label(x)))
            _heading(row, [caption, " | ".join(headers)])
    for sheet in sheets.values():
        _apply_sheet(sheet)
    return result


def _heading(row, labels):
    parts = [x for x in dict.fromkeys([row.get("source_heading", ""), *labels]) if x]
    if parts:
        row["source_heading"] = " / ".join(parts)


def _apply_sheet(sheet):
    values = {}

    def resolve(ref, refs):
        number, key = ref
        value = values.get(number, {}).get(key, "")
        if value:
            refs.append(sheet[number]["locator"])
        return value

    for n, row in sheet.items():
        if row is None:
            continue
        raw = row.get("raw_text", row["text"])
        cells = {k: v for k, v in _cells({"text": raw}).items() if v}
        headers = row.get("sheet_headers", {})
        expected = " | ".join(f"{headers.get(k, k)}={v}" for k, v in cells.items())
        if raw == row["text"] or row["text"] == "\n".join(
            filter(None, (row.get("sheet_name"), expected))
        ):
            values[n] = cells
    for n, cells in values.items():
        row = sheet[n]
        labels = {}
        titles = []
        refs = []
        valid = True

        regions = row["docling"].get("regions", [])
        for region in regions:
            title = resolve(region["title"], refs) if "title" in region else ""
            if title and len(regions) == 1:
                titles.append(title)
            if "group" in region:
                titles.append(resolve(region["group"], refs))
            for key, ref in region["headers"].items():
                field = resolve(ref, refs)
                if not field or key in labels or ("title" in region and not title):
                    valid = False
                    break
                labels[key] = " / ".join(filter(None, (title, field)))
        if not refs or not valid:
            continue
        if labels:
            # An unqualified parallel header must not inherit a neighbor's title.
            duplicates = Counter(labels.values())
            labels = {
                k: v if duplicates[v] == 1 else f"{k} / {v}" for k, v in labels.items()
            }
            body = " | ".join(f"{labels.get(k, k)}={v}" for k, v in cells.items())
            row.update(
                raw_text=row.get("raw_text", row["text"]),
                sheet_headers=labels,
                text="\n".join(filter(None, (row.get("sheet_name"), body))),
            )
        row["docling_header_locators"] = list(dict.fromkeys(refs))
        _heading(row, [row.get("sheet_name", ""), *titles])
