"""离线核对已评分答卷中标注原文和位置的去向。可选 CSV 含业务原文，仅供本地复核。"""

import argparse
import csv
import json
import os
import re
import unicodedata
from pathlib import Path

if __package__:
    from .compare_blind_qa import audited_run
else:
    from compare_blind_qa import audited_run

_NOTE = (
    "逐条标注计数。同文件单个片段内去空白后连续匹配原文，不跨片段拼接。"
    "同块按正文块、页或工作表行统计，精确定位还要求子行地址一致。"
    "未调用模型的题不计入送模分母。字面核对仅用于排查可能丢失的证据，"
    "表格重排或等价片段可能低估覆盖，不能据此判断模型准确率或事实召回率。"
)
_CITATION = re.compile(
    r"(.+?)\s+((?:body|page|xl/worksheets/sheet\d+\.xml:row)\[\d+\](?:/\S+)?)"
)


def _block(locator):
    # Only remove subpaths after a bracket, never the worksheet directory.
    return re.sub(r"(?<=\])/.*$", "", locator)


def _compact(text):
    return "".join(text.split())


def _stages(case):
    attempts = [a["presented"] for a in case.get("attempts", [])]
    if "presented" in case:
        if attempts and attempts[0] != case["presented"]:
            raise ValueError("首次送模证据记录冲突")
        if not attempts and case["presented"]:
            attempts.append(case["presented"])
    if attempts:
        route = "模型调用"
    elif "error" in case["answer"]:
        route = "调用前异常"
    else:
        route = "程序直答"
    return route, {
        "hits": case.get("hits", []),
        "first": attempts[0] if attempts else None,
        "any": [item for rows in attempts for item in rows] if attempts else None,
        "cited": case["answer"].get("sources", []),
    }


def _match(items, source, locator, quote):
    same_file = [item for item in items if item["source"] == source]
    block = [item for item in same_file if _block(item["locator"]) == _block(locator)]
    result = {
        "block": bool(block),
        "exact": any(item["locator"] == locator for item in block),
    }
    if quote:
        needle = _compact(quote)
        result["quote"] = any(needle in _compact(r["text"]) for r in same_file)
        result["block_quote"] = any(needle in _compact(r["text"]) for r in block)
    return result


def _targets(grade):
    citations = grade.get("gold_citations", [])
    if not isinstance(citations, list):
        raise TypeError("标注位置必须为列表")
    quotes = grade.get("gold_quotes", [None] * len(citations))
    if not isinstance(quotes, list) or len(citations) != len(quotes):
        raise ValueError("标注位置与原文必须逐项对应")
    for index, (citation, quote) in enumerate(zip(citations, quotes, strict=True), 1):
        match = _CITATION.fullmatch(citation) if isinstance(citation, str) else None
        if not match or (
            "gold_quotes" in grade and (not isinstance(quote, str) or not quote.strip())
        ):
            raise ValueError(f"{grade['id']} 第 {index} 项标注位置或原文无效")
        yield index, *match.groups(), quote


def audit(run):
    _, records = audited_run(run)
    counts = {"模型调用": 0, "程序直答": 0, "调用前异常": 0}
    rows = []
    missing = 0
    for uid, (grade, case) in records.items():
        if grade["type"] != "可答":
            continue
        route, stages = _stages(case)
        counts[route] += 1
        targets = list(_targets(grade))
        missing += not targets
        for index, source, locator, quote in targets:
            row = {
                "id": uid,
                "index": index,
                "route": route,
                "source": source,
                "locator": locator,
                "gold_quote": quote,
            }
            for stage, items in stages.items():
                if items is not None:
                    values = _match(
                        items, source, locator, None if stage == "cited" else quote
                    )
                    row.update({f"{stage}_{k}": v for k, v in values.items()})
            rows.append(row)
    summary = {
        "note": _NOTE,
        "answerable": sum(counts.values()),
        "routes": counts,
        "unannotated_questions": missing,
        "targets": len(rows),
    }
    for stage in ("hits", "first", "any", "cited"):
        fields = (
            ("block", "exact")
            if stage == "cited"
            else ("block", "exact", "quote", "block_quote")
        )
        summary[stage] = {
            "targets": sum(f"{stage}_block" in row for row in rows),
            **{k: sum(row.get(f"{stage}_{k}", False) for row in rows) for k in fields},
        }
        if stage != "cited":
            summary[stage]["quote_targets"] = sum(
                f"{stage}_quote" in row for row in rows
            )
    summary["retrieved_but_not_first"] = sum(
        row.get("hits_quote") is True and row.get("first_quote") is False
        for row in rows
    )
    return summary, rows


def _safe(value):
    if isinstance(value, str):
        normalized = unicodedata.normalize("NFKC", value)
        if re.match(r"^[\s\x00-\x1f\ufeff]*[=+@-]", normalized):
            return "'" + value
    return int(value) if isinstance(value, bool) else value


def write_csv(path, rows):
    columns = {
        "id": "题号",
        "index": "标注序号",
        "route": "调用情况",
        "source": "文件",
        "locator": "定位",
        "gold_quote": "标注原文",
    }
    for stage, label in (
        ("hits", "检索"),
        ("first", "首次送模"),
        ("any", "任一轮送模"),
        ("cited", "最终引用"),
    ):
        columns[stage + "_block"] = label + "同块"
        columns[stage + "_exact"] = label + "精确定位"
        if stage != "cited":
            columns[stage + "_quote"] = label + "同文件原文"
            columns[stage + "_block_quote"] = label + "同块原文"
    with open(
        path,
        "x",
        encoding="utf-8-sig",
        newline="",
        opener=lambda name, flags: os.open(name, flags, 0o600),
    ) as stream:
        writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
        writer.writerow(columns.values())
        for row in rows:
            writer.writerow(_safe(row.get(k)) for k in columns)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument(
        "--csv",
        type=Path,
        help="新建明细，1 表示命中，0 表示未命中，空白表示不适用或无原文标注",
    )
    args = parser.parse_args()
    summary, rows = audit(args.run)
    if args.csv:
        write_csv(args.csv, rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
