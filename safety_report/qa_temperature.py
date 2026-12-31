"""Exact differences between two explicitly labelled Celsius readings in one SDS."""

import re
import unicodedata
from decimal import Decimal

_FIELDS = (
    "初沸点|沸点|熔点|凝固点|闪点|冰点|倾点|凝点|自燃点|着火点|燃点|"
    "临界温度|引燃温度|自燃温度|分解温度"
)
_PAIR = re.compile(rf"({_FIELDS})(?:与|和|及|跟|、|,|同)({_FIELDS})")
# Restrict the intent to a named product, two properties and an absolute
# difference. Unknown subjects, conditions or other requests must survive
# these substitutions and cause a fallback.
_WORDS = re.compile(
    r"请问|请|帮我|麻烦|根据|按照|依据|按|从|参考|查一下|查|看|核对|给出|"
    r"计算|算一下|算出|比较|列出|分别|各自|两个|两项|两者|二者|它们|"
    r"安全技术说明书|安全数据表|说明书|msds|sds|理化特性|理化性质|物理和化学性质|"
    r"第[九9]部分|摄氏度|°c|温度|读数|数值|之间|这|的|在|中|里|上|"
    r"是多少|多少|几|各|为|是|度|了|有|并|再|还|[。?,、;:]"
)
_DIFFERENCE = re.compile(r"温度差|温差|相差|差值|差(?=了?(?:多少|几))")
_UNIT = r"(?:°c|摄氏度)"
_NUMBER = r"[+-]?(?:[0-9]{1,8}(?:\.[0-9]{1,9})?|\.[0-9]{1,9})"
_READING = re.compile(rf"({_FIELDS})(?:\(({_UNIT})\))?(?::|为|=)({_NUMBER})({_UNIT})?")
_HEADING = re.compile(r"(?:第[九9]部分:?)?(?:理化特性|理化性质|物理和化学性质):?")
_IDENTITY = re.compile(
    r"(?:产品|化学品|样品|物质|组分|成分)(?:(?:中文)?名(?:称)?)?:(.*)"
)
# A free-standing material name or test condition before the pair is not a
# property label. Accept a bare pair or the unambiguous start of an SDS block.
_INTRO = re.compile(r"(?:外观与性状|外观|颜色|气味|ph(?:值)?):.*")


def _compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def _requested(question, product):
    q = _compact(question)
    if (
        not product
        or re.search(r"[、;,|&+]", product)
        or len(q) > 180
        or q.count(product) != 1
    ):
        return None
    q = q.replace(product, "", 1)
    pairs = _PAIR.findall(q)
    if len(pairs) != 1 or pairs[0][0] == pairs[0][1] or not _DIFFERENCE.search(q):
        return None
    if _WORDS.sub("", _DIFFERENCE.sub("", _PAIR.sub("", q))):
        return None
    return pairs[0]


def _readings(text, fields, product):
    """Return a complete pair, () for an unrelated page, None on ambiguity."""
    lines = [line for line in text.splitlines() if line.strip()]
    readings = {}
    safe_intro = True
    last = None
    for i, raw in enumerate(lines):
        line = _compact(raw)
        name = _IDENTITY.fullmatch(line)
        if name and name[1] != product:
            return None
        if not any(key in line for key in fields):
            if _HEADING.fullmatch(line):
                safe_intro = True
            elif line not in (product, "主要成分:纯品") and not (
                name or _INTRO.fullmatch(line)
            ):
                safe_intro = False
            continue
        if (last is None and not safe_intro) or (last is not None and last + 1 != i):
            return None
        # A blank can separate a sign or a unit, but not two digits.
        if re.search(r"\d\s+\d", raw):
            return None
        match = _READING.fullmatch(line.replace("−", "-"))
        if not match or not (match[2] or match[4]) or match[1] in readings:
            return None
        value = Decimal(match[3])
        if value < Decimal("-273.15"):
            return None
        readings[match[1]] = value
        last = i
    if not readings:
        return ()
    # A wrapped pressure, range or uncertainty qualifies the preceding reading.
    if last + 1 < len(lines) and re.match(
        r"[(0-9±+~−—–\-]|至|约|在|于|条件|注[:意]|范围|误差|不确定",
        _compact(lines[last + 1]),
    ):
        return None
    if set(readings) != set(fields):
        return None
    return tuple(readings[key] for key in fields)


def temperature_answer(question, evidence):
    """Use original authorized rows only. None leaves normal validation in charge."""
    if not evidence or not _DIFFERENCE.search(_compact(question)):
        return None
    keys = ("source", "document_id", "document_revision", "sha256", "qa_product")
    identity = tuple(evidence[0].get(key) for key in keys)
    if not all(identity) or not identity[0].lower().endswith(".pdf"):
        return None
    product = _compact(identity[-1])
    fields = _requested(question, product)
    if not fields:
        return None
    selected = None
    for row in evidence:
        if (
            row.get("library") != "internal"
            or row.get("corpus") == "approved_knowledge"
            or row.get("article_label")
            or row.get("qa_datasheet") is not True
            or not row.get("id")
            or not re.fullmatch(r"page\[\d+\]", row.get("locator") or "")
            or tuple(row.get(key) for key in keys) != identity
        ):
            return None
        pair = _readings(row.get("text") or "", fields, product)
        if pair is None or (pair and selected and pair != selected[1]):
            return None
        if pair:
            selected = (row, pair)
    if not selected:
        return None
    row, (first, second) = selected
    texts = [
        f"{fields[0]}为{first:f}℃。",
        f"{fields[1]}为{second:f}℃。",
        f"两项读数相差{abs(first - second):f}℃。",
    ]
    return {
        "paragraphs": [{"text": t, "evidence_ids": [row["id"]]} for t in texts],
        "sources": [row],
        "missing": [],
    }
