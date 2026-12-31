"""Cross-document checks over two requested, independently cited sources.

Compare original statements only. A threshold, definition or single-row ratio
does not establish a company's classification.
"""

import re
import unicodedata
from decimal import Decimal

_GENRE = re.compile("应急预案|安全预案|现状评价|预评价|验收评价|安全设施设计|环评报告")
_METRIC = re.compile(
    r"(?:最大|最小|额定|设计|实际)?(?:储存量|存储量|贮存量|库存量|储量|载重量|重量|质量)"
)
_KEYS = {
    "名称",
    "物料名称",
    "物质名称",
    "原料名称",
    "化学品名称",
    "品名",
    "产品名称",
    "设备名称",
}
_MASS = {
    "吨": 1000000,
    "t": 1000000,
    "kg": 1000,
    "Kg": 1000,
    "KG": 1000,
    "千克": 1000,
    "公斤": 1000,
    "g": 1,
    "克": 1,
}
_NUM = r"\d{1,12}(?:\.\d{1,10})?"
_UNIT = r"(?:吨|t|kg|Kg|KG|千克|公斤|g|克)"
_SCOPE = re.compile("生产单元|储存单元|贮存单元")
_CLAIM = re.compile(
    r"(?:\d+[)、.])?(?:(?:依据|根据)《[^《》,。]{2,45}》(?:[A-Z0-9./-]+)?(?:进行)?(?:重大危险源)?辨识,)?"
    r"(?:综上所述,|经辨识,|辨识结果[:为]|结论[:为])?"
    r"(?P<statement>(?P<subject>(?:(?:本|该)(?:公司|企业|单位|工程|厂|项目))?"
    r"(?:所涉及的|涉及的|的)?(?:危险化学品|危化品)?(?:生产单元|储存单元|贮存单元)?)"
    r"(?P<negative>未|不)?构成(?:了)?(?:危险化学品)?重大危险源)"
)
_RATIO = re.compile(
    r"(预案|评价|设计|报告)(?:中|内|表中)([一-龥A-Za-z0-9-]{2,32}?)的?"
    r"(?:实存量|实际量|存有量)(?:与|和|/)临界量(?:之比|的比值|比值)?"
)


def _norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def _answer(text, *ids):
    return {"text": text, "evidence_ids": list(ids)}


def _name(value):
    # A concentration annotation isn't part of a material's stock code.
    value = re.sub(r"\((?:[一-龥A-Za-z0-9.\-]+%[,、]?)+\)+$", "", value)
    return re.sub(r"(?<=[一-龥])-(?=\d)", "", value)


def _rows(group):
    """Keep original cells together, with a separate record of visibility."""
    for eid, item in group:
        table = item.get("table_rows")
        shown = []
        for line in item["text"].splitlines():
            parts = [cell.partition("=") for cell in _norm(line).split("|")]
            if len(parts) > 1 and all(eq for _, eq, _ in parts):
                shown.append([(k, v) for k, _, v in parts])
        rows = (
            ([(_norm(k), _norm(v)) for k, v in zip(table[0], row)] for row in table[1:])
            if table
            else shown
        )
        for pairs in rows:
            fields = dict(pairs)
            names = [v for k, v in pairs if k in _KEYS and v]
            if len(names) != 1:
                continue
            visible = (
                not item.get("table_overflow")
                and len(fields) == len(pairs)
                and (not table or len(pairs) == len(table[0]))
                and any([(k, v) for k, v in pairs if v] == line for line in shown)
            )
            yield names[0], fields, eid, visible


def _quantity(fields, metric):
    """An explicit column unit governs its column, even with a general unit cell."""
    selected = [
        (key, v)
        for key, v in fields.items()
        if key == metric or key.startswith((metric + "(", metric + "/"))
    ]
    if len(selected) != 1:
        return None
    key, value = selected[0]
    column = re.fullmatch(rf"{metric}(?:\(({_UNIT})\)|/({_UNIT}))?", key)
    number = re.fullmatch(rf"({_NUM})({_UNIT})?", value)
    if not column or not number:
        return None
    explicit = column[1] or column[2]
    unit = explicit or fields.get("单位") or number[2]
    if unit not in _MASS or (number[2] and _MASS[number[2]] != _MASS[unit]):
        return None
    return Decimal(number[1]) * _MASS[unit], number[1] + ("吨" if unit == "t" else unit)


def _compare_mass(q, metric, groups):
    candidates = {}
    for label, group in groups.items():
        matches = []
        for raw, fields, eid, visible in _rows(group):
            name = _name(raw)
            if len(name) < 2 or not any(
                k == metric or k.startswith((metric + "(", metric + "/"))
                for k in fields
            ):
                continue
            if not re.search(
                rf"(?:^|[,。:、]|要把|核对|请查|关于|中的|把|对照|比较|中|的){re.escape(name)}(?=的|在|[,。:]|{metric})",
                _name(q),
            ):
                continue
            qty = _quantity(fields, metric)
            if not visible or not qty:
                return None
            matches.append((name, qty, eid))
        if len(matches) != 1:
            return None
        candidates[label] = matches[0]
    (a, x, i), (b, y, j) = candidates.values()
    if a != b:
        return None
    paragraphs = [
        _answer(f"{label}中{name}的{metric}为{qty[1]}。", eid)
        for label, (name, qty, eid) in candidates.items()
    ]
    verdict = "一致" if x[0] == y[0] else "不一致"
    paragraphs.append(_answer(f"两份资料中的{metric}{verdict}。", i, j))
    return {"paragraphs": paragraphs, "missing": []}


def _explicit_claim(group):
    candidates = {}
    for eid, item in group:
        body = _norm(item["text"])
        for sentence in re.split("[。；;\n]", body):
            match = _CLAIM.fullmatch(sentence)
            if match and match["subject"] and match["subject"] != "的":
                if re.search("假设|示例|待核实|作废|撤回|尚未确认|仅供参考", body):
                    return None
                scope = re.sub(r"(?:所涉及|涉及)?的", "", match["subject"])
                scope = scope.replace("贮存", "储存").replace("危化品", "危险化学品")
                negative = bool(match["negative"])
                candidates.setdefault(
                    (scope, negative), (match["statement"], negative, eid)
                )
            elif re.search(
                "构成(?:了)?(?:危险化学品)?重大危险源", sentence
            ) and not re.search("所规定的|是指|定义", sentence):
                # Unresolved scope, wording or a competing assertion.
                return None
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _ratio(group, subject):
    matches = []
    for raw, fields, eid, visible in _rows(group):
        suffix = "" if re.search(r"\d", subject) else r"(?:-?\d+[A-Za-z]?)?"
        if not re.fullmatch(re.escape(_name(subject)) + suffix, _name(raw)):
            continue
        found = [
            (k, v)
            for k, v in fields.items()
            if re.fullmatch(
                r"(?:实存量|实际量|存有量)(?:与|和|/)临界量(?:之比|的比值|比值)?", k
            )
        ]
        if not found:
            continue
        if not visible or len(found) != 1:
            return None
        field, value = found[0]
        m = re.fullmatch(rf"({_NUM})(?:([<>])1)?", value)
        if (
            not m
            or (m[2] == "<" and Decimal(m[1]) >= 1)
            or (m[2] == ">" and Decimal(m[1]) <= 1)
        ):
            return None
        matches.append(_answer(f"{raw}的{field}为{value}。", eid))
    return matches[0] if len(matches) == 1 else None


def _compare_claims(q, groups):
    paragraphs = []
    missing = []
    claims = {}
    for label, group in groups.items():
        claim = _explicit_claim(group)
        if claim is None:
            missing.append(f"未能核实{label}关于是否构成重大危险源的明确结论。")
            continue
        statement, _, eid = claim
        claims[label] = claim
        paragraphs.append(_answer(f"{label}记载，{statement}。", eid))
    if len(claims) == 2:
        (a, left, i), (b, right, j) = claims.values()
        scopes = set(_SCOPE.findall((a + b + q).replace("贮存单元", "储存单元")))
        if len(scopes) > 1:
            missing.append("两处单元范围不同，无法直接核对判断。")
        else:
            verdict = "一致" if left == right else "不一致"
            paragraphs.append(_answer(f"两份资料对重大危险源的判断{verdict}。", i, j))
    if "临界量" in q:
        ratio = _RATIO.search(q)
        labels = [label for label in groups if ratio and label.endswith(ratio[1])]
        entry = _ratio(groups[labels[0]], ratio[2]) if len(labels) == 1 else None
        if entry:
            entry["text"] = labels[0] + "中" + entry["text"]
            paragraphs.append(entry)
        else:
            missing.append("尚无可唯一核对的所问物质与临界量的比值。")
    return {"paragraphs": paragraphs, "missing": missing}


def comparison_lookup(question, known):
    """Use two named documents only, with independent document IDs and revisions."""
    q = _norm(question)
    labels = list(dict.fromkeys(_GENRE.findall(q)))
    if len(labels) != 2 or not re.search("一致|一样|相同|相符", q):
        return None
    hazard = "重大危险源" in q and "构成" in q
    metrics = _METRIC.findall(q)
    if not hazard and (
        len(metrics) != 1
        or re.search(
            "多少吨|换算|年使用量|位置|计算|差多少|单位|实测|原因|为何|合规|变化|哪[个份]|以及|还有",
            q,
        )
    ):
        return None
    groups = {label: [] for label in labels}
    seen = set()
    for label in labels:
        ids = set()
        for eid, item in known.items():
            source = _norm(item.get("source", "")).replace("应急救援预案", "应急预案")
            if label not in source and item.get("qa_source_genre") != label:
                continue
            if not item.get("document_id") or not item.get("document_revision"):
                return None
            groups[label].append((eid, item))
            ids.add((item["document_id"], item["document_revision"]))
        if len(ids) > 1 or any(doc in seen for doc, _ in ids):
            return {
                "paragraphs": [],
                "missing": ["无法唯一确定两份文件及版本，请核对来源。"],
            }
        seen.update(doc for doc, _ in ids)
    if hazard:
        return _compare_claims(q, groups)
    return _compare_mass(q, metrics[0], groups)
