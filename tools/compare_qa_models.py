"""Audit fixed-evidence pairs, or independent QA runs with --end-to-end."""

import argparse
import csv
import hashlib
import json
import os
from collections import defaultdict
from math import comb
from pathlib import Path
from statistics import median

from .compare_blind_qa import audited_run
from .compare_open_rag import _answer, _cell


def canonical(items):
    """Only a temporary per-import document identifier may change."""
    return [{**r, "id": r["id"].split(":", 1)[1]} for r in items]


def check_inputs(reference, candidate):
    if canonical(reference["hits"]) != canonical(candidate["hits"]):
        raise ValueError("检索结果或顺序不符")
    for run in (reference, candidate):
        if not run.get("attempts") or run["attempts"][0]["repair"]:
            raise ValueError("缺少对照所需的首轮调用")
    left, right = [x["attempts"][0] for x in (reference, candidate)]
    if left["system_sha256"] != right["system_sha256"] or canonical(
        left["presented"]
    ) != canonical(right["presented"]):
        raise ValueError("首轮提示或证据不符")


def _route(case):
    if case.get("attempts"):
        return "模型调用"
    if "raw" in case or case.get("presented"):
        return "调用记录不完整"
    return "调用前异常" if "error" in case["answer"] else "程序直答"


def _reader_seconds(case):
    if case.get("retrieval_seconds") is not None:
        return case["seconds"] - case["retrieval_seconds"]
    return None


def _counts(rows):
    return {
        "total": len(rows),
        "correct": sum(g["score"] == 2 for g, _ in rows),
        "partial": sum(g["score"] == 1 for g, _ in rows),
        "errors": sum("error" in c["answer"] for _, c in rows),
    }


def paired_result(total, gains, losses):
    """Describe full-credit flips on the same questions; no matching by model outcome."""
    if not 0 <= gains or not 0 <= losses or gains + losses > total:
        raise ValueError("配对得失数与题数不一致")
    n = gains + losses
    # Exact two-sided McNemar test, conditioning on the discordant pairs.
    # Related questions can violate pair independence. This does not certify a
    # winner, especially after selection among several candidates.
    k = min(gains, losses)
    p = None
    if total:
        p = (
            1.0
            if 2 * k >= n - 1
            else (2 * sum(comb(n, i) for i in range(k + 1))) / (1 << n)
        )
    return {
        "total": total,
        "gains": gains,
        "losses": losses,
        "unchanged": total - n,
        "mcnemar_exact_two_sided": p,
    }


def _summary(rows, *, end_to_end=False):
    result = {}
    for label in ("可答", "缺证", "全部", "跨文件"):
        result[label] = _counts(
            [
                (g, c)
                for g, c in rows.values()
                if label in ("全部", g["type"])
                or (label == "跨文件" and g.get("cross_document"))
            ]
        )
    elapsed = [_reader_seconds(c) for _, c in rows.values()]
    result["median_reader_seconds"] = (
        round(median(elapsed), 3) if elapsed and None not in elapsed else None
    )
    calls = [a for _, c in rows.values() for a in c.get("attempts", [])]
    result["calls"] = len(calls)
    result["call_errors"] = sum("error" in a for a in calls)
    if end_to_end:
        result["median_seconds"] = (
            round(median(c["seconds"] for _, c in rows.values()), 3) if rows else None
        )
        result["routes"] = {}
        for route in ("模型调用", "程序直答", "调用前异常", "调用记录不完整"):
            ids = [uid for uid, (_, c) in rows.items() if _route(c) == route]
            result["routes"][route] = {
                "ids": ids,
                **_counts([rows[uid] for uid in ids]),
            }
    return result


def _check_plan(plan):
    if (
        plan.get("fixed_evidence")
        or plan.get("replay")
        or plan.get("reused")
        or plan.get("reference_hashes_sha256")
    ):
        raise ValueError("端到端对照需要独立执行的两份答卷")
    if (
        not all(
            plan.get(k)
            for k in ("questions", "documents", "model", "code_sha256", "engine")
        )
        or any(
            type(plan.get(k)) is not bool
            for k in ("rerank_enabled", "stage_retrieval", "structured_review")
        )
        or type(plan.get("model_timeout")) is not int
        or not 1 <= plan["model_timeout"] <= 900
    ):
        raise ValueError("端到端对照缺少可核验的计划、检索配置或调用时限")


def _ordered_diff(a, b):
    if a is None or b is None:
        return "记录缺失"
    if any(
        not isinstance(r.get("id"), str) or ":" not in r["id"]
        for rows in (a, b)
        for r in rows
    ):
        return "记录缺失"
    left, right = canonical(a), canonical(b)
    if left == right:
        return "相同"

    def unordered(items):
        return sorted(json.dumps(item, sort_keys=True) for item in items)

    return "顺序不同" if unordered(left) == unordered(right) else "内容不同"


def _independent_inputs(left, right):
    for case in (left, right):
        if (
            case.get("mode") == "fixed_evidence"
            or case.get("retrieval_trace", {}).get("fixed_evidence")
            or case.get("reused")
            or case.get("replay")
        ):
            raise ValueError("端到端答卷包含固定证据或复用记录")
        if case.get("attempts"):
            a = case["attempts"][0]
            if (
                a.get("repair") is not False
                or not a.get("system_sha256")
                or not isinstance(a.get("presented"), list)
                or case.get("presented", a["presented"]) != a["presented"]
            ):
                raise ValueError("首次调用或首轮证据记录不一致")
    retrieval = _ordered_diff(left.get("hits"), right.get("hits"))
    if not (left.get("attempts") and right.get("attempts")):
        return retrieval, [f"{_route(left)} / {_route(right)}"]
    a, b = left["attempts"][0], right["attempts"][0]
    differences = []
    if a["system_sha256"] != b["system_sha256"]:
        differences.append("系统提示不同")
    evidence = _ordered_diff(a["presented"], b["presented"])
    if evidence != "相同":
        differences.append("首轮证据" + evidence)
    return retrieval, differences


def compare(reference, candidate, *, end_to_end=False):
    old, before = audited_run(reference)
    new, after = audited_run(candidate)
    if end_to_end:
        if reference.resolve() == candidate.resolve():
            raise ValueError("端到端对照需要两个不同的答卷目录")
        for plan in (old, new):
            _check_plan(plan)
        config = ("model_timeout", "retriev", "rerank", "embed", "search")
        grading = ("rubric", "scoring", "standard", "annotation")
        for key in sorted(old.keys() | new.keys()):
            if key.startswith(config + grading) and old.get(key) != new.get(key):
                raise ValueError(f"对照设置不一致 {key}")
    elif (
        not new.get("fixed_evidence")
        or old["model"] != new["reference_model"]
        or (
            new["reference_hashes_sha256"]
            != hashlib.sha256((reference / "hashes.json").read_bytes()).hexdigest()
        )
    ):
        raise ValueError("原对照组指纹或模型不匹配")
    for key in (
        "questions",
        "documents",
        "code_sha256",
        "engine",
        "rerank_enabled",
        "stage_retrieval",
        "structured_review",
    ):
        if old.get(key) != new.get(key):
            raise ValueError(f"对照设置不一致 {key}")
    summary = {
        "reference": dict(
            model=old["model"], **_summary(before, end_to_end=end_to_end)
        ),
        "candidate": dict(model=new["model"], **_summary(after, end_to_end=end_to_end)),
        "gained": [],
        "lost": [],
    }
    details = []
    matched = []
    differences = defaultdict(list)
    unpaired = defaultdict(list)
    for uid, (g, c) in before.items():
        h, d = after[uid]
        criteria = (
            "type",
            "kind",
            "expected",
            "gold_citations",
            "cross_document",
            "boundary",
        )
        if end_to_end:
            criteria += ("facts", "gold_quotes", "rubric", "standard", "annotations")
        for key in criteria:
            if g.get(key) != h.get(key) or (key in g) != (key in h):
                raise ValueError(f"{uid} 评分口径不一致 {key}")
        if not end_to_end:
            check_inputs(c, d)
        if (g["score"] == 2) != (h["score"] == 2):
            summary["gained" if h["score"] == 2 else "lost"].append(uid)
        entry = {
            key: g[key]
            for key in ("id", "question", "kind", "type", "expected", "gold_citations")
        }
        if end_to_end:
            retrieval, issues = _independent_inputs(c, d)
            if c.get("mode") != d.get("mode"):
                differences["检索模式不同"].append(uid)
                retrieval = "模式不同" if retrieval == "相同" else retrieval
            entry.update(
                retrieval_status=retrieval, input_status="、".join(issues) or "相同"
            )
            if retrieval not in ("相同", "模式不同"):
                differences["检索" + retrieval].append(uid)
            if not issues:
                matched.append(uid)
            elif not (c.get("attempts") and d.get("attempts")):
                unpaired[issues[0]].append(uid)
            else:
                for issue in issues:
                    differences[issue].append(uid)
        for name, grade, case in [("reference", g, c), ("candidate", h, d)]:
            answer = _answer(grade, case)
            reader = _reader_seconds(case)
            answer["seconds"] = round(reader, 3) if reader is not None else None
            calls = case.get("attempts", [])
            answer["calls"] = len(calls)
            if end_to_end:
                answer.update(
                    route=_route(case),
                    total_seconds=case["seconds"],
                    retrieval_seconds=case.get("retrieval_seconds"),
                    call_errors=sum("error" in a for a in calls),
                )
            entry[name] = answer
        details.append(entry)
    if end_to_end:
        subset = {"ids": matched}
        for name, run in (("reference", before), ("candidate", after)):
            subset[name] = _summary({uid: run[uid] for uid in matched})
        for key in ("gained", "lost"):
            subset[key] = [uid for uid in summary[key] if uid in matched]
        subset["paired"] = paired_result(
            len(matched), len(subset["gained"]), len(subset["lost"])
        )
        summary.update(
            mode="end_to_end",
            model_timeout=old["model_timeout"],
            note="全量计入直答、异常和部分正确，仅满分为正确。同首轮子集按记录的系统提示摘要及有序证据匹配，忽略临时文档标识，保留调用失败。成绩为重试和校验后的最终成绩。检索差异另列，输入不同的得失不能归因于模型。",
            same_first_input=subset,
            differences=dict(differences),
            unpaired=dict(unpaired),
        )
    return summary, details


def export(folder, summary, details):
    full = summary.get("mode") == "end_to_end"
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    (folder / "汇总.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (folder / "逐题对照.csv").open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        headers = [
            "题号",
            "模型",
            "题型",
            "分类",
            "问题",
            "预期",
            "依据",
            "得分（满分2）",
            "回答",
            "缺项",
            "引用",
            "复核理由",
            "调用次数",
            "生成与校验秒数",
            "错误",
        ]
        if full:
            headers.extend(
                [
                    "组别",
                    "作答路径",
                    "检索对照",
                    "首轮输入对照",
                    "整题秒数",
                    "检索秒数",
                    "调用失败次数",
                ]
            )
        writer.writerow(headers)
        for row in details:
            for key in ("reference", "candidate"):
                answer = row[key]
                values = [
                    row["id"],
                    summary[key]["model"],
                    row["kind"],
                    row["type"],
                    row["question"],
                    row["expected"],
                    row["gold_citations"],
                    answer["score"],
                    answer["text"],
                    answer["missing"],
                    answer["actual_citations"],
                    answer["reason"],
                    answer["calls"],
                    answer["seconds"],
                    answer["error"],
                ]
                if full:
                    values.extend(
                        [
                            key,
                            answer["route"],
                            row["retrieval_status"],
                            row["input_status"],
                            answer["total_seconds"],
                            answer["retrieval_seconds"],
                            answer["call_errors"],
                        ]
                    )
                writer.writerow(map(_cell, values))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--end-to-end", action="store_true", help="比较两份独立检索和作答的端到端结果"
    )
    args = parser.parse_args()
    summary, details = compare(
        args.reference, args.candidate, end_to_end=args.end_to_end
    )
    if args.output:
        export(args.output, summary, details)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    main()
