"""Conservative projections from visible Word table rows, without model inference."""

import re
from decimal import Decimal

from .qa_ranking import _normalize, contains_label

_FIELD = re.compile(r"(.{1,32}?)\((万元|吨|t|米|m|毫米|mm|小时|分钟|人|台|套|个)\)$")
_ALIASES = {"m": "米", "mm": "毫米", "t": "吨"}
_NUMBER = re.compile(r"\d{1,12}(?:\.\d{1,8})?$")


def _anchors(row, query):
    # A fire rating in parentheses is an attribute, not part of the building name.
    keys = set()
    for raw in row:
        label = _normalize(raw)
        if "间距" in query:
            label = re.sub(r"\([甲乙丙丁戊]类?[,、].{1,12}\)$", "", label)
        if (
            3 <= len(label) <= 40
            and re.search("[一-龥]", label)
            and contains_label(query, label)
        ):
            keys.add(label)
    return frozenset(k for k in keys if not any(k != s and k in s for s in keys))


def _cells(item, query):
    rows = item.get("table_rows")
    if not rows or item.get("table_overflow"):
        return
    for line in item["text"].splitlines():
        fields = [cell.strip().partition("=") for cell in line.split("|")]
        if len(fields) < 2 or not all(eq for _, eq, _ in fields):
            continue
        # Check the combination against one original row. Never join cells from
        # separate projected lines even when their column headings are equal.
        # Case folding would turn T (tesla) or M (mega) into t or m.
        if any(
            re.search(r"[（(]\s*(?:T|M|MM)\s*[）)]$", k.strip()) for k, _, _ in fields
        ):
            continue
        pairs = [(_normalize(k), _normalize(v)) for k, _, v in fields]
        if not any(
            len(row) == len(rows[0])
            and set(pairs)
            <= {(_normalize(k), _normalize(v)) for k, v in zip(rows[0], row)}
            for row in rows[1:]
        ):
            continue
        keys = _anchors([v for _, v in pairs], query)
        if keys or any(len(v) == 2 and contains_label(query, v) for _, v in pairs):
            yield keys, pairs


def _count_comparison(query, known):
    if not (
        re.search(r"两表|两份|各列|各有", query)
        and "数量" in query
        and re.search("是否一致|是否相同", query)
    ):
        return None
    if re.search("原因|哪[些种]|总计|差多少|型号|分别位于|为什么", query):
        return None
    records = {}
    for eid, item in known.items():
        for keys, pairs in _cells(item, query):
            if len(keys) < 2:
                continue
            counts = [v for k, v in pairs if k == "数量"]
            if len(counts) != 1 or not counts[0].isdigit():
                return None
            doc = item.get("document_id")
            if not doc or not item.get("document_revision"):
                return None
            label = next(
                (
                    x
                    for x in ("应急预案", "安全设施设计", "预评价", "环评", "验收评价")
                    if x in query
                    and x
                    in _normalize(item.get("source")).replace(
                        "应急救援预案", "应急预案"
                    )
                ),
                "",
            )
            if not label:
                return None
            value = (keys, counts[0], label, item["document_revision"])
            if doc in records and records[doc][0] != value:
                return None
            records[doc] = (value, eid)
    if len(records) != 2:
        return None
    (a, left), (b, right) = records.values()
    if a[0] != b[0] or a[2] == b[2]:
        return None
    same = "一致" if Decimal(a[1]) == Decimal(b[1]) else "不一致"
    return {
        "paragraphs": [
            {
                "text": f"{a[2]}记载数量为{a[1]}，{b[2]}记载数量为{b[1]}，两表数量{same}。",
                "evidence_ids": [left, right],
            }
        ],
        "missing": [],
    }


def project(question, known):
    """Require unique row and metric. Leave extra constraints to the regular pipeline."""
    query = _normalize(question)
    if re.search(
        "实际|实测|最新|合规|推断|计算|总计|合计|变化|建议|为什么|原因|后续|累计|超标",
        query,
    ):
        return None
    if "范围" in query and "是否涉及" in query and re.search("区别|差异|不同", query):
        return _compare_scope(query, known)
    if not any(c.get("table_rows") for c in known.values()):
        return None
    if (
        "尺寸" in query
        and "高度" in query
        and re.search("差异|不同|是否一致", query)
        and not re.search("面积|体积|容积|相差多少|哪个|位置", query)
    ):
        return _geometry(query, known)
    if re.search("共同|同时|交集|两者都有", query) and re.search(
        "单独|特有|独有|仅有|各自", query
    ):
        return _set_comparison(query, known)
    if "是否" in query:
        return _count_comparison(query, known)
    if (
        query.count("多少") != 1
        or query.count("?") > 1
        or re.search(
            r"各|分别|哪些|如何|什么|对照|相比|对比|同时|以及|和|还要|哪[个种]|哪[一几]|几[台套人]",
            query,
        )
    ):
        return None
    matches = set()
    for eid, item in known.items():
        for keys, pairs in _cells(item, query):
            if not keys:
                continue
            for heading, number in pairs:
                field = _FIELD.fullmatch(heading)
                if not field:
                    continue
                name, u = field.groups()
                unit = _ALIASES.get(u, u)
                if len(name) < 2 or name not in query.replace("防火间距", "间距"):
                    continue
                if "多少" + unit not in query or not _NUMBER.fullmatch(number):
                    continue
                if "间距" in name and len(keys) != 2:
                    continue
                if sum(k == heading for k, _ in pairs) != 1:
                    return None
                matches.add((eid, name, number, unit, keys))
    if len(matches) != 1:
        return None
    eid, name, value, unit, keys = matches.pop()
    if (
        len(keys) == 1
        and re.search(r"之间|与|到.{2,20}的|\d+号|\d+#", query)
        and "#" not in next(iter(keys))
    ):
        return None
    return {
        "paragraphs": [{"text": f"{name}为{value}{unit}。", "evidence_ids": [eid]}],
        "missing": [],
    }


def _set_comparison(query, known):
    """Compare two explicit lists under the same named parent, in one table."""
    choices = []
    for eid, item in known.items():
        groups = {}
        for _, pairs in _cells(item, query):
            for field, text in pairs:
                for group, members in re.findall(
                    r"([一-龥]{3,24})\(([^()]{3,150})\)", text
                ):
                    if (
                        group not in query
                        or "、" not in members
                        or re.search("等|包括|例如|或|[/;]", members)
                    ):
                        continue
                    names = members.split("、")
                    if not all(
                        re.fullmatch(r"[一-龥a-z0-9#-]{2,24}", v) for v in names
                    ):
                        continue
                    labels = [
                        (k, v)
                        for k, v in pairs
                        if k != field and 2 <= len(v) <= 24 and contains_label(query, v)
                    ]
                    if len(labels) == 1:
                        key, label = labels[0]
                        groups.setdefault((key, field, group), []).append(
                            (label, names)
                        )
        for (_, _, parent), entries in groups.items():
            if len(entries) == 2 and entries[0][0] != entries[1][0]:
                choices.append((eid, parent, entries))
    if len(choices) != 1:
        return None
    eid, parent, ((a, av), (b, bv)) = choices[0]
    shared = [v for v in av if v in bv]
    only_a = [v for v in av if v not in bv]
    only_b = [v for v in bv if v not in av]
    if not all((shared, only_a, only_b)):
        return None
    text = (
        f"{parent}中，{a}和{b}两项共同列出{'、'.join(shared)}，"
        f"仅{a}项列出{'、'.join(only_a)}，仅{b}项列出{'、'.join(only_b)}。"
    )
    return {"paragraphs": [{"text": text, "evidence_ids": [eid]}], "missing": []}


def _geometry(query, known):
    """Bind a footprint and height to the same object on one visible line."""
    shape = re.compile(
        r"([一-龥]{2,14})尺寸(\d+(?:\.\d+)?)m[×x](\d+(?:\.\d+)?)m[,、]高(?:度)?(\d+(?:\.\d+)?)m(?=$|[|,;。])"
    )
    records = {}
    for eid, item in known.items():
        if not item.get("table_rows") or item.get("table_overflow"):
            continue
        source = _normalize(item.get("source"))
        labels = [
            name
            for name in ("预评价", "环评", "安全设施设计", "验收评价", "现状评价")
            if name in query and (name in source or item.get("qa_source_genre") == name)
        ]
        for line in item["text"].splitlines():
            values = [_normalize(part.split("=")[-1]) for part in line.split("|")]
            keys = _anchors(values, query)
            found = shape.findall("|".join(values))
            if not keys or not found:
                continue
            if len(found) != 1 or len(labels) != 1 or not item.get("document_id"):
                return None
            ((structure, length, width, height),) = found
            if structure not in query or labels[0] in records:
                return None
            records[labels[0]] = (
                eid,
                item["document_id"],
                keys,
                structure,
                length,
                width,
                height,
            )
    if len(records) != 2:
        return None
    a, b = records.values()
    if a[1] == b[1] or a[2:4] != b[2:4]:
        return None
    lines = [
        f"{label}的{c[3]}尺寸为{c[4]}m×{c[5]}m，高{c[6]}m"
        for label, c in records.items()
    ]
    changes = [
        "相同" if Decimal(x) == Decimal(y) else "不同" for x, y in zip(a[4:], b[4:])
    ]
    lines.append(f"长{changes[0]}、宽{changes[1]}、高度{changes[2]}")
    return {
        "paragraphs": [{"text": "，".join(lines) + "。", "evidence_ids": [a[0], b[0]]}],
        "missing": [],
    }


def _compare_scope(query, known):
    """Keep the subject of a negative finding when another source names exceptions."""
    noun = re.search(r"是否涉及([一-龥]{3,12})[?,。]", query)
    if (
        not noun
        or query.count(noun[1]) < 2
        or re.search("数量|多少|适用|合规|判定|原因|建议", query)
    ):
        return None
    category = noun[1]
    negatives, inventories = [], []
    for eid, item in known.items():
        if not item.get("document_id") or not item.get("document_revision"):
            continue
        for clause in re.split("[。；;，,\n]", _normalize(item["text"])):
            negative = re.fullmatch(
                r"(?:本项目|该项目|本公司|该公司)([一-龥]{2,24})不涉及" + category,
                clause,
            )
            if negative and negative[1] in query:
                negatives.append((eid, negative[1]))
            listing = re.fullmatch(
                r"(?:本公司|该公司|本项目|该项目)涉及的" + category + r"为(.{2,120})",
                clause,
            )
            if listing and not re.search("等|但|除|可能|拟", listing[1]):
                inventories.append((eid, listing[1]))
    if len(negatives) != 1 or len(inventories) != 1:
        return None
    a, subject = negatives[0]
    b, names = inventories[0]
    if known[a]["document_id"] == known[b]["document_id"]:
        return None
    entries = names.split("、")
    if not all(
        re.fullmatch(r"[一-龥]{2,12}(?:\([一-龥]{1,16}\))?", v) for v in entries
    ):
        return None
    if "形态" in query and not all("(" in v for v in entries):
        return None
    # Require an explicit use and a category for an item in the second list.
    # A company label alone is insufficient to explain the scope difference.
    for eid, item in known.items():
        if not all(
            item.get(k) == known[b].get(k)
            for k in ("document_id", "document_revision", "source_heading")
        ):
            continue
        for name in entries:
            material = name.split("(")[0]
            evidence = _normalize(item["text"])
            use = re.search(
                r"其中" + material + r"仅([一-龥]{2,12})使用[,。;]", evidence
            )
            scope = re.search(
                r"涉及的([一-龥]{2,12}(?:物料|材料))有:([^。;]{1,100})", evidence
            )
            if use and scope and material in scope[2].split(",")[0].split("、"):
                return {
                    "paragraphs": [
                        {
                            "text": f"{subject}不涉及{category}。该结论的范围限于{subject}。",
                            "evidence_ids": [a],
                        },
                        {
                            "text": f"另一份材料涉及的{category}为{names}，范围还包括{scope[1]}，其中{material}仅{use[1]}使用。",
                            "evidence_ids": [b, eid],
                        },
                    ],
                    "missing": [],
                }
    return None
