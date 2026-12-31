"""Display selected rows of a numbered, whitespace-delimited PDF table."""

import re
import unicodedata


def _key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


# Keep the printed heading. Expand only standalone, case-sensitive tonne
# symbols, never an uppercase code, a rate denominator, or a different scale.
_AMOUNT = re.compile(
    r"[\u4e00-\u9fff]{1,12}(?:量|产能|面积|功率|容积)"
    r"\((万?[t吨]|kg|千克|万元|元|m[23]|立方米|平方米|kW|件|套|台)\)"
)
_COUNT = re.compile(r"(?:数量|台数|套数|台套数)(?:/[台套件个]|\([台套件个]\))?")
_COMPANY = re.compile(r"(?:公司|经营部|有限合伙企业|制造厂|研究院|事务所)$")
_SERIAL = re.compile(r"\d{1,5}")


def _header(line):
    columns = line.split()
    if len(columns) not in (3, 5) or columns[0] not in {"序号", "编号"}:
        return None
    if not re.fullmatch(r"[\u4e00-\u9fff]{0,6}名称", columns[1]):
        return None
    if len(columns) == 3:
        match = _AMOUNT.fullmatch(unicodedata.normalize("NFKC", columns[2]))
        if match:
            return columns, {"t": "吨", "万t": "万吨"}.get(match[1], match[1])
    elif (
        columns[2] in {"型号", "规格型号", "型号规格", "规格"}
        and _COUNT.fullmatch(unicodedata.normalize("NFKC", columns[3]))
        and columns[4] == "备注"
    ):
        return columns, ""


def _wrap_note(line, tail, note):
    """A single, aligned continuation must complete a legal entity suffix."""
    start = line.rfind(note)
    offset = len(tail) - len(tail.lstrip())
    part = tail.strip()
    if not start <= offset < start + len(note) or not re.fullmatch(
        r"[\u4e00-\u9fff]{1,10}", part
    ):
        return None
    if _COMPANY.search(note) or not _COMPANY.search(note + part):
        return None
    return note + part


def _named(name, query):
    name = _key(name)
    aliases = re.findall(r"\(([^()]+)\)", name)
    forms = [name, *aliases, re.sub(r"\([^()]+\)", "", name)]
    return any(len(term) >= 2 and term in query for term in forms)


def project_pdf_rows(question, item):
    """Return labelled complete rows, or defer to ordinary clipping on doubt."""
    if not (item.get("locator") or "").startswith("page[") or item.get("table_rows"):
        return None
    lines = (item.get("text") or "").splitlines()
    headers = [
        i for i, line in enumerate(lines) if re.match(r"^\s*(?:序号|编号)\s+", line)
    ]
    if len(headers) != 1:
        return None
    h = headers[0]
    spec = _header(lines[h])
    if not spec:
        return None
    columns, unit = spec
    first = h + 1
    if first < len(lines) and lines[first].strip().startswith("/"):
        suffix = lines[first].strip()
        if unit or not re.fullmatch(r"/[台套件个]", suffix):
            return None
        if lines[first].index(suffix) != lines[h].index(columns[3]) or columns[
            3
        ] not in {
            "数量",
            "台数",
            "套数",
            "台套数",
        }:
            return None
        columns[3] += suffix
        first += 1

    query = _key(question)
    selected = []
    names = set()
    numbers = set()
    for i in range(first, len(lines)):
        line = lines[i]
        fields = line.split()
        if len(fields) < 2 or not _SERIAL.fullmatch(fields[0]):
            if (
                len(fields) == 1
                and not unit
                and i > first
                and len(lines[i - 1].split()) == 5
                and _wrap_note(lines[i - 1], line, lines[i - 1].split()[-1])
            ):
                continue
            break
        if fields[0] in numbers:
            return None
        numbers.add(fields[0])
        if not _named(fields[1], query):
            continue
        if len(fields) != len(columns) or fields[1] in names or re.search("[|=]", line):
            return None
        names.add(fields[1])
        if unit:
            if not re.fullmatch(r"\d+(?:\.\d+)?", fields[2]):
                return None
            fields[2] += unit
        else:
            if not fields[3].isdigit():
                return None
            if i + 1 < len(lines):
                tail = lines[i + 1]
                if (
                    tail.strip()
                    and not tail.split()[0].isdigit()
                    and (
                        len(tail.split()) == 1
                        or len(tail) - len(tail.lstrip()) >= line.rfind(fields[-1])
                    )
                ):
                    note = _wrap_note(line, tail, fields[-1])
                    if not note:
                        return None
                    fields[-1] = note
            if fields[-1].endswith(("公", "有限", "经营", "有限责任")):
                return None
        selected.append(
            " | ".join(f"{key}={value}" for key, value in zip(columns, fields))
        )

    if not selected:
        return None
    # Preserve nearby captions and phase names without pulling in the next table.
    prefix = [
        line.strip()
        for line in lines[max(0, h - 3) : h]
        if len(line) <= 90
        and re.search(r"^\s*(?:表\s*\d|\d+(?:\.\d+)+)|见下表|如表\s*\d", line)
    ]
    return "\n".join([*prefix, *selected])


def equipment_fields(question, known):
    """Only answer a model/count/remarks request from one uniquely projected row."""
    q = _key(question)
    if (
        "型号" not in q
        or "备注" not in q
        or not re.search("几台|台数|多少台|数量", q)
        or re.search(
            "未|实测|实际|是否|差|为什么|原因|价格|日期|交付|到货|出厂|安装|合格|负责|比对|分别|编号|哪些",
            q,
        )
    ):
        return None
    matches = []
    for uid, row in known.items():
        if not row.get("qa_pdf_projection") or row.get("library") != "internal":
            continue
        for line in row["text"].splitlines():
            fields = [cell.strip().partition("=") for cell in line.split("|")]
            if len(fields) != 5 or not all(eq and value for _, eq, value in fields):
                continue
            serial, name, model, count, note = fields
            if (
                serial[0] not in ("序号", "编号")
                or not _named(name[2], q)
                or "型号" not in model[0]
                or model[2] in {"-", "--", "无"}
                or not count[0].startswith("台数")
                or not count[2].isdigit()
                or note[0] != "备注"
                or not _COMPANY.search(note[2])
            ):
                continue
            matches.append((uid, model[2], count[2], note[2]))
    if len(matches) != 1:
        return None
    uid, model, count, note = matches[0]
    return {
        "paragraphs": [
            {
                "text": f"型号为{model}，清单列出{count}台，备注为{note}。",
                "evidence_ids": [uid],
            }
        ],
        "missing": [],
    }
