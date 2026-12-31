"""Strict multi-organization name/title lookup in one authorized Word table."""

import re
import unicodedata
from collections import defaultdict
from pathlib import Path

_FIELDS = (
    {"单位", "工作单位", "所在单位", "单位名称", "所属单位", "机构名称"},
    {"姓名", "专家姓名", "人员姓名", "代表姓名"},
    {"职称", "技术职称", "专业技术职称"},
)
_PREFIX = re.compile(
    r"^(?:请)?(?:帮我)?(?:查一下|查阅|查询|查看|核对|列出|问|查|根据|按照|按|看)?"
)
_HEADING = re.compile(
    r"^(?:专家组?|评审专家|参会人员|人员)?(?:签字表|签名表|名单|名册|登记表|信息表)"
)
_END = re.compile(
    r"(?:的)?(?:各自|各|分别)?(?:对应的?|来自的?)?"
    r"(?:(?:专家|代表|人员)?(?:的)?姓名(?:和|及|、|与)职称(?:分别)?(?:是什么|怎么填的|有哪些|如何填写)?"
    r"|(?:是哪位专家|哪位专家|哪些专家|是谁|哪几位专家)[?,。]?"
    r"(?:两人|他们|各自|各人|分别|各位专家)?的?职称(?:分别)?(?:是什么|怎么填的|如何填写|怎么写的|如何)?)"
    r"[?。]?$"
)
_SEP = re.compile(r"和|与|及|、|,")
_BODY = re.compile(r"body\[(\d+)\]")


def _norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def _query(q, stem):
    q = _PREFIX.sub("", q, count=1)
    for name in dict.fromkeys([stem, re.sub(r"\(\d+\)$", "", stem)]):
        if not name:
            continue
        m = re.match(
            rf"(?:《{re.escape(name)}(?:\.docx)?》|{re.escape(name)}(?:\.docx)?)(?:(?:中|里)?的|[中里](?=[,:]))?",
            q,
        )
        if m:
            rest = q[m.end() :]
            heading = _HEADING.match(rest)
            caption = heading[0] if heading else ""
            return caption, re.sub(r"^[中里]?[,:]", "", rest[len(caption) :])


def _match(body, entries):
    # Resolve only complete unit labels, or a unique geographical suffix
    # retaining the administrative designator. Never match arbitrary substrings.
    options = defaultdict(list)
    for row in entries:
        unit = row[0]
        options[unit].append(row)
        short = re.fullmatch(r"[一-龥]{2,6}?([省市县区][一-龥]{5,})", unit)
        if short:
            options[short[1]].append(row)
    matched = []
    while body:
        choices = [
            (name, rows)
            for name, rows in options.items()
            if body.startswith(name)
            and (_SEP.match(body[len(name) :]) or _END.fullmatch(body[len(name) :]))
        ]
        if len(choices) != 1 or len(choices[0][1]) != 1:
            return None
        label, (entry,) = choices[0]
        if entry in matched:
            return None
        matched.append(entry)
        body = body[len(label) :]
        if _END.fullmatch(body):
            if len(matched) >= 2 and ("两人" not in body or len(matched) == 2):
                return matched
            return None
        body = body[_SEP.match(body).end() :]


def _lookup(item, body):
    table = item["table_rows"]
    head = [_norm(cell) for cell in table[0]]
    cols = [[i for i, cell in enumerate(head) if cell in names] for names in _FIELDS]
    if any(len(col) != 1 for col in cols):
        return None
    if (
        item.get("offset")
        or item.get("table_overflow")
        or item.get("table_start_row", 2) != 2
    ):
        return None
    if not item["text"].endswith("\n".join(" | ".join(line) for line in table)):
        return None
    entries = []
    for line in table[1:]:
        if len(line) != len(head):
            return None
        row = tuple(_norm(line[col[0]]) for col in cols)
        if not re.fullmatch(r"[一-龥A-Za-z0-9()·-]{2,80}", row[0]):
            return None
        entries.append(row)
    selected = _match(body, entries)
    if not selected:
        return None
    paragraphs = []
    for unit, name, title in selected:
        if not re.fullmatch(r"[一-龥·]{2,10}", name) or not re.fullmatch(
            r"[一-龥]{2,16}", title
        ):
            return None
        if name in {"待定", "不详", "未填"} or title in {"待定", "不详", "未填"}:
            return None
        paragraphs.append(
            {
                "text": f"{unit}对应的姓名为{name}，职称为{title}。",
                "evidence_ids": [item["id"]],
            }
        )
    return {"paragraphs": paragraphs, "sources": [item], "missing": []}


def roster_answer(question, chunks, limit):
    """Only a fully bound, single-file query may bypass ordinary retrieval."""
    if (
        not isinstance(limit, int)
        or limit < 1
        or "职称" not in question
        or len(question) > 180
    ):
        return None
    try:
        q = _norm(question)
        groups = defaultdict(list)
        for item in chunks:
            if (
                item.get("library") != "internal"
                or item.get("corpus") == "approved_knowledge"
            ):
                continue
            source = Path(item["source"])
            if source.suffix.lower() not in {".docx", ".doc"}:
                continue
            key = tuple(
                item.get(k)
                for k in (
                    "library",
                    "source",
                    "document_id",
                    "document_revision",
                    "sha256",
                )
            )
            groups[key].append(item)
        candidates = [
            (rows, query)
            for key, rows in groups.items()
            if (query := _query(q, _norm(Path(key[1]).stem)))
        ]
        if len(candidates) != 1:
            return None
        rows, (caption, body) = candidates[0]
        tables = []
        for item in rows:
            loc = _BODY.fullmatch(item.get("locator", ""))
            if not loc or not item.get("table_rows") or not item.get("id"):
                continue
            if (
                caption
                and _norm(item.get("table_caption", "")) != caption
                and not any(
                    r.get("locator") == f"body[{int(loc[1]) - 1}]"
                    and _norm(r["text"]) == caption
                    for r in rows
                )
            ):
                continue
            if sum(r.get("locator") == loc[0] for r in rows) != 1:
                return None
            if all(
                any(_norm(x) in names for x in item["table_rows"][0])
                for names in _FIELDS
            ):
                tables.append(item)
        return _lookup(tables[0], body) if len(tables) == 1 else None
    except (ValueError, TypeError, IndexError, KeyError, AttributeError):
        return None
