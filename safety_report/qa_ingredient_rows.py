"""Conservative row binding for composition tables in selected safety sheets."""

import re
import unicodedata
from collections import defaultdict
from typing import NamedTuple

_CAS = re.compile(r"(?<![\d-])\d{2,7}-\d{2}-\d(?![\d-])")
_EC = re.compile(r"(?i)\bEINECS[ \t]*(?:NO\.?|号)?[ \t]*:?[ \t]*(\d{3}-\d{3}-\d)(?![\d-])")
_PERCENT = re.compile(
    r"(?<![.\d-])[<>≤≥]?[ \t]*\d+(?:\.\d+)?[ \t]*%?[ \t]*[-–—~至]"
    r"[ \t]*[<>≤≥]?[ \t]*\d+(?:\.\d+)?[ \t]*%"
)
_HEADER = re.compile(r"成分|组分|组成信息|(?:浓度|含量).*cas|cas.*(?:浓度|含量)", re.IGNORECASE)
_EXCLUDE = re.compile(
    r"实测|实绩|批次|实际|样品|检验|检测|用途|毒性|剂量|危害|危险性|分类|皮肤|眼睛|浓度限值|重量|体积|上限|下限|全名|全称|方法|什么成分|成分名称|换算|相差|哪[个种款]|是否|原因|为何"
)


class _Row(NamedTuple):
    first: int
    last: int
    name: str
    cas: str
    ec: str
    amount: str


def _norm(value):
    return unicodedata.normalize("NFKC", value)


def _target(question):
    q = re.sub(r"\s+", "", _norm(question)).lower()
    if "cas" not in q or not re.search("含量|浓度|占比|比例", q) or _EXCLUDE.search(q):
        return None
    codes = set(_CAS.findall(q))
    if len(codes) > 1:
        return None
    return q, next(iter(codes), "")


def _rows(text):
    lines = _norm(text).splitlines()
    header = None
    for i, line in enumerate(lines):
        amounts = list(_PERCENT.finditer(line))
        if not amounts:
            if _HEADER.search(line):
                header = i
            elif re.search(r"急救|毒理|生态学|接触控制|理化特性|危险性概述", line):
                header = None
            continue
        if len(amounts) != 1 or line.count("%") != amounts[0][0].count("%"):
            continue
        ids = _CAS.findall(line)
        if len(ids) > 1 or re.search(r"LD50|LC50|mg/|限值", line, re.IGNORECASE):
            continue
        explicit = re.search(r"(?i)cas(?:[ -]*no\.?|号)?[ \t]*:", line)
        if not explicit and (header is None or i - header > 20):
            continue
        end = i
        cas = ids[0] if ids else ""
        ec = _EC.search(line)
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        # Some PDFs place the registry number under the name in the same
        # column. Only accept an isolated identifier, optionally with H codes.
        if (
            not cas
            and header is not None
            and re.search(r"cas.*(?:含量|浓度)", lines[header], re.IGNORECASE)
        ):
            tail = re.fullmatch(r"\s*(" + _CAS.pattern + r")(?:\s+H\d{3})*\s*", nxt)
            if tail and len(nxt) - len(nxt.lstrip()) == len(line) - len(line.lstrip()):
                cas = tail[1]
                end = i + 1
        if not ec and explicit and cas:
            ec = _EC.fullmatch(nxt.strip())
            if ec:
                end = i + 1
        start = explicit.end() if explicit else 0
        name = _CAS.sub("", line[start : amounts[0].start()]).strip(" ·|")
        if not name:
            continue
        yield _Row(
            header if header is not None and i - header <= 5 else i,
            end,
            name,
            cas,
            ec[1] if ec else "",
            re.sub(r"\s+", "", amounts[0][0]),
        )


def _select(question, text):
    target = _target(question)
    if not target:
        return []
    q, cas = target
    choices = list(_rows(text))
    if cas:
        return [row for row in choices if row.cas == cas]
    if "einecs" in q:
        return [row for row in choices if row.ec and row.cas] if len(choices) == 1 else []
    return [row for row in choices if len(row.name) >= 2 and row.name.lower() in q]


def ingredient_bonus(q, text):
    """Prefer a requested composition record over unrelated mentions of a CAS."""
    return 100 if _select(q, text) else 0


def ingredient_excerpt(question, text):
    rows = _select(question, text)
    if not rows:
        return None
    excerpt = "\n".join(text.splitlines()[rows[0].first : rows[-1].last + 1])
    return excerpt if len(excerpt) <= 600 else None


def _label(question, source, tag):
    """Expand a routing alias only if both the question and filename agree."""

    def key(value):
        return re.sub(r"[ _-]", "", _norm(value)).upper()

    stem = key(source.rsplit(".", 1)[0])
    code = key(tag)
    candidates = re.findall(
        r"(?<![a-zA-Z0-9])(?:[a-zA-Z]{2,18}[ \t]+)?[a-zA-Z-]{1,18}[ \t]*\d{1,6}(?![a-zA-Z0-9])",
        _norm(question),
    )
    matches = [name.upper() for name in candidates if key(name).endswith(code) and key(name) in stem]
    return matches[0] if len(matches) == 1 else tag.upper()


def ingredient_lookup(question, known):
    """Answer only complete, unambiguous requests within the routed PDF set."""
    target = _target(question)
    if not target or not known:
        return None
    q, cas = target
    docs = defaultdict(list)
    for key, row in known.items():
        if (
            not row.get("qa_datasheet")
            or row.get("library") == "public"
            or not row.get("document_id")
            or row.get("document_revision") is None
        ):
            return None
        doc = (row["document_id"], row["document_revision"], row.get("source"))
        docs[doc].append((key, row))
    if len(docs) > 1 and not cas or len(docs) == 1 and re.search("两份|两个文件|各份|对照", q):
        return None

    paragraphs = []
    tags = set()
    for records in docs.values():
        tag = records[0][1].get("qa_product", "")
        if len(docs) > 1 and (not tag or tag in tags):
            return None
        tags.add(tag)
        product = _label(question, records[0][1].get("source") or "", tag) if len(docs) > 1 else ""
        found = [(key, row) for key, source in records for row in _select(question, source["text"])]
        if not found or (cas or "einecs" in q) and len(found) != 1:
            return None
        if len({row.name for _, row in found}) != len(found):
            return None
        if (
            not cas
            and "einecs" not in q
            and (
                not any(row.cas for _, row in found)
                or any(not row.cas and row.name.lower() in q.split("cas")[0] for _, row in found)
                or (
                    len(found) == 1
                    and (re.search("各|分别|以及", q) or re.search("和|与|、", q.partition("cas")[0]))
                )
            )
        ):
            return None
        for key, row in found:
            parts = []
            if row.cas:
                parts.append("CAS " + row.cas)
            if "einecs" in q:
                if not row.ec:
                    return None
                parts.append("EINECS " + row.ec)
            parts.append("含量为" + row.amount)
            label = product or ("" if cas or "einecs" in q else row.name)
            paragraphs.append(
                {
                    "text": (label + "，" if label else "") + "，".join(parts) + "。",
                    "evidence_ids": [key],
                }
            )
    if len(paragraphs) <= 8:
        return {"paragraphs": paragraphs, "missing": []}
    return None
