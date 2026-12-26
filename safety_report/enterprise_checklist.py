"""Exact, name-only comparison of a requested list and tabular inventories."""

import re

from .documents import tokens


def compare_names(query, evidence):
    """Use only unambiguous, overlapping lists in *different* source documents.

    No fuzzy aliases, inference of identity or claims about a complete inventory.
    Requests for quantities, analysis and other open-ended work stay on the model path.
    """
    if not (
        re.search("清单|台账|名录|名单", query)
        and re.search("梳理|核对|比对|列出|对照|比一比", query)
    ):
        return None
    if re.search(
        "数量|用量|合计|多少|计算|判断|是否合规|分析|原因|建议|适用|有效期|条款|联系方式",
        query,
    ):
        return None
    if any(e.get("library") != "internal" for e in evidence):
        return None
    wanted, tables = [], []
    for e in evidence:
        text = e["text"].strip()
        match = re.fullmatch(r"([^|\n：:]{2,60})[：:]\s*([^|\n。]+)[。]?", text)
        if match and tokens(match[1]) & tokens(query):
            names = [v.strip() for v in re.split("[、，,；;]", match[2])]
            if 2 <= len(names) <= 30 and all(2 <= len(n) <= 48 for n in names):
                wanted.append((e, match[1], list(dict.fromkeys(names))))
        if "|" in text:
            rows = [
                [col.strip() for col in row.split("|")]
                for row in text.splitlines()
                if "|" in row
            ]
            columns = [
                i
                for i, label in enumerate(rows[0])
                if label
                in {
                    "名称",
                    "品名",
                    "物料名称",
                    "原料名称",
                    "设备名称",
                    "产品名称",
                    "物资名称",
                    "设施名称",
                }
            ]
            if len(columns) != 1:
                continue
            fields = [row[columns[0]] for row in rows[1:] if len(row) == len(rows[0])]
            names = list(
                dict.fromkeys(
                    v for v in fields if v and v not in ("合计", "小计", "序号")
                )
            )
            if 2 <= len(names) <= 60 and all(len(n) <= 48 for n in names):
                tables.append((e, names))
    if len(wanted) != 1:
        return None
    source, title, names = wanted[0]
    related = [
        (entry, values)
        for entry, values in tables
        if entry["document_id"] != source["document_id"]
        and set(values).intersection(names)
    ]
    union = {v for _, values in related for v in values}
    covered = {source["document_id"]} | {entry["document_id"] for entry, _ in related}
    if len(union.intersection(names)) < 2 or covered != {
        e["document_id"] for e in evidence
    }:
        return None
    ids = [source["id"]] + [entry["id"] for entry, _ in related]

    def paragraph(text, refs):
        return {"text": text, "evidence_ids": refs}

    scope = [paragraph(f"“{title}”项列出{'、'.join(names)}。", ids[:1])]
    facts = []
    comparison = []
    for entry, values in related:
        facts.append(paragraph(f"该表名称栏列有{'、'.join(values)}。", [entry["id"]]))
        common = [name for name in names if name in values]
        comparison.append(
            paragraph(
                f"与“{title}”项同名的有{'、'.join(common)}。",
                [source["id"], entry["id"]],
            )
        )
    unmatched = [n for n in names if n not in union]
    gaps = ["同名仅表示文字相同，涉及不同主体、型号或版本时仍需逐项核对。"]
    if unmatched:
        gaps.insert(
            0,
            "所引表格片段未命中以下全称，请核对其他资料或别名。" + "、".join(unmatched),
        )
    return [
        {"paragraphs": blocks, "missing": missing}
        for blocks, missing in [(scope, []), (facts, []), (comparison, gaps)]
    ]
