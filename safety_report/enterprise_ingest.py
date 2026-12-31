"""Local format adapters. Unsupported formats fail explicitly, never invent content."""

import os
import posixpath
import re
import tempfile
import zipfile
from pathlib import Path

from defusedxml import ElementTree as ET

from .documents import block_chunks, parse_file
from .enterprise_structure import attach_table_rows, qa_context

__all__ = ["heading_level", "parse", "qa_context", "section_chunks"]


def heading_level(line):
    line = line.strip()
    if not line or len(line) > 80 or re.search(r"[。；，：]|\.{3}|…", line):
        return None
    match = re.match(r"^第[一二三四五六七八九十百零〇0-9]+(章|节|部分)", line)
    if match:
        return 2 if match[1] == "节" else 1
    match = re.match(r"^(\d{1,2}(?:\.\d{1,2}){1,2})\s*[\u4e00-\u9fff]", line)
    return match[1].count(".") + 1 if match else None


def section_chunks(document, pdf):
    """Keep original text, offsets and page numbers separate from index context."""
    from .project_intake import attach_section_context
    if not pdf:
        for block in document["blocks"]:
            if block.get("kind") == "paragraph" and not block.get("level"):
                block["level"] = heading_level(block["text"])
        attach_table_rows(document)
        return attach_section_context(document)["chunks"]

    # One page can span several sections, and a section can continue on later pages.
    parents, chunks = {}, []
    for block in document["blocks"]:
        text = block["text"]
        cuts = []
        offset = 0
        for line in text.splitlines(keepends=True):
            level = heading_level(line)
            if level:
                cuts.append((offset, level, line.strip()))
            offset += len(line)
        if not cuts or cuts[0][0]:
            cuts.insert(0, (0, None, ""))
        for i, (start, level, title) in enumerate(cuts):
            if level:
                parents = {k: v for k, v in parents.items() if k < level}
                parents[level] = title
            end = cuts[i+1][0] if i+1 < len(cuts) else len(text)
            section = {**block, "start": start, "text": text[start:end]}
            headings = list(parents.values())
            for chunk in block_chunks([section], document["sha256"], document["file"]):
                chunk.update(source_headings=headings, source_heading=" / ".join(headings))
                chunks.append(chunk)
    return chunks


def _worksheet_info(archive):
    """Sheet XML file numbers need not follow the tab order in Excel."""
    if not {"xl/workbook.xml", "xl/_rels/workbook.xml.rels"}.issubset(archive.namelist()):
        return {}
    relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    paths = {
        rel.get("Id"): posixpath.normpath(posixpath.join("xl", rel.get("Target", ""))).lstrip("/")
        for rel in relationships if rel.get("TargetMode") != "External"
    }
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    info = {}
    for index, sheet in enumerate(workbook.findall("{*}sheets/{*}sheet"), 1):
        link = next((v for k, v in sheet.items() if k.endswith("}id")), None)
        if link in paths:
            info[paths[link]] = {"sheet_index": index, "sheet_name": sheet.get("name", "")}
    return info


def _date_styles(archive):
    """Identify formatted Excel dates without guessing from the magnitude of numbers."""
    from openpyxl.styles.numbers import (
        BUILTIN_FORMATS,
        is_date_format,
        is_timedelta_format,
    )
    from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH

    epoch = WINDOWS_EPOCH
    if "xl/workbook.xml" in archive.namelist():
        props = ET.fromstring(archive.read("xl/workbook.xml")).find("{*}workbookPr")
        if props is not None and props.get("date1904", "").lower() in {"true", "1"}:
            epoch = MAC_EPOCH
    dates = set()
    if "xl/styles.xml" in archive.namelist():
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        formats = {int(node.get("numFmtId")): node.get("formatCode", "")
                   for node in styles.findall("{*}numFmts/{*}numFmt")}
        for i, xf in enumerate(styles.findall("{*}cellXfs/{*}xf")):
            key = int(xf.get("numFmtId", 0))
            code = formats.get(key, BUILTIN_FORMATS.get(key, ""))
            if (is_date_format(code) and not is_timedelta_format(code)
                    and re.search("[yd]", re.sub(r'"[^"]*"|\[[^]]*\]', "", code), re.IGNORECASE)):
                dates.add(str(i))
    return dates, epoch


def _date_value(text, epoch):
    from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH, from_excel

    try:
        number = float(text)
        if not 0 <= number < 3_000_000 or (epoch == WINDOWS_EPOCH and 60 <= number < 61):
            return text  # Excel's fictitious leap day has no unambiguous ISO date.
        date = from_excel(number, epoch)
        if number < 1:
            if epoch != MAC_EPOCH:
                return text
            date = epoch.combine(epoch.date(), date)
        return date.isoformat(sep=" ") if date.time() != date.min.time() else date.date().isoformat()
    except (OverflowError, ValueError, TypeError):
        return text


def parse(path, checkpoint=None):
    path = Path(path)
    chunks = _parse_native(path, checkpoint)
    if path.suffix.lower() in {".docx", ".xlsx"}:
        from .qa_openrag import profile, structured_review
        if profile() == "open":
            # A small application host can use remote ranking with native Office parsing.
            if os.getenv("ANSHE_QA_OFFICE_OVERLAY", "1") != "0":
                from .qa_docling import parse_with_docling
                chunks, _ = parse_with_docling(path, chunks)
            if path.suffix.lower() == ".xlsx" and structured_review():
                from .qa_table_totals import seal_count_scope
                chunks = seal_count_scope(chunks)
    return chunks


def _parse_native(path, checkpoint=None):
    path = Path(path)
    ext = path.suffix.lower()
    if ext in {".pdf", ".docx", ".txt", ".md", ".json", ".csv"}:
        document = parse_file(path)
        if ext in {".docx", ".pdf"}:
            return section_chunks(document, ext == ".pdf")
        return document["chunks"]
    chunks = []
    from .enterprise_media import (
        IMAGES,
        VIDEO,
        cad_text,
        convert_office,
        ocr,
        video_text,
    )

    if ext in VIDEO:
        chunks = video_text(path, checkpoint)
    elif ext in {".dwg", ".dxf"}:
        chunks = cad_text(path, checkpoint)
    elif ext in {".doc", ".xls", ".ppt"}:
        with tempfile.TemporaryDirectory(prefix="safety-office-ingest-") as tmp:
            target = convert_office(
                path, Path(tmp), {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx"}[ext]
            )
            chunks = _parse_native(target, checkpoint)
    elif ext in {".xlsx", ".pptx"}:
        with zipfile.ZipFile(path) as z:
            if sum(x.file_size for x in z.infolist()) > 150_000_000:
                raise ValueError("解包体积过大")
            if ext == ".pptx":
                slides = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
                for name in sorted(slides, key=lambda n: int(Path(n).stem[5:])):
                    xml = ET.fromstring(z.read(name))
                    text = "\n".join(
                        t.text or "" for t in xml.iter() if t.tag.endswith("}t")
                    )
                    chunks.append({"text": text, "locator": name})
            else:
                ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                sheets = _worksheet_info(z)
                date_styles, epoch = _date_styles(z)
                strings = []
                if "xl/sharedStrings.xml" in z.namelist():
                    strings = [
                        "".join(n.itertext())
                        for n in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(
                            "x:si", ns
                        )
                    ]
                for name in sorted(
                    n
                    for n in z.namelist()
                    if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
                ):
                    for row in ET.fromstring(z.read(name)).findall(".//x:row", ns):
                        cells = []
                        for c in row.findall("x:c", ns):
                            v = c.find("x:v", ns)
                            text = v.text if v is not None else "".join(
                                t.text or "" for t in c.findall(".//x:is//x:t", ns)
                            )
                            if c.get("t") == "s":
                                text = strings[int(text)]
                            elif text and c.get("t", "n") == "n" and c.get("s", "0") in date_styles:
                                text = _date_value(text, epoch)
                            cells.append(c.get("r", "") + "=" + str(text or ""))
                        chunks.append(
                            {
                                **sheets.get(name, {}),
                                "text": " | ".join(cells),
                                "locator": name + ":row[" + row.get("r", "") + "]",
                            }
                        )
    elif ext in IMAGES:
        from PIL import Image
        with Image.open(path) as im:
            for i in range(getattr(im, "n_frames", 1)):
                if checkpoint:
                    checkpoint()
                im.seek(i)
                chunks.append({"text": ocr(im.convert("RGB")), "locator": f"image[{i+1}]/ocr"})
    else:
        raise ValueError("文件类型不受支持；dwl/dwl2为CAD锁文件，应上传dwg/dxf原图")
    return [
        dict(c, id=str(i), source=path.name, kind="paragraph")
        for i, c in enumerate(chunks)
        if c.get("text", "").strip()
    ]
