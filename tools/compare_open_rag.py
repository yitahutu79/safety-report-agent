"""Compare frozen local QA runs. Use python -m tools.compare_open_rag ROOT."""

import argparse
import csv
import json
import os
from collections import Counter
from pathlib import Path
from statistics import median

from .compare_blind_qa import audited_run, location_coverage

ENGINES = {"A": "native", "B": "bge", "C": "open"}


def _answer(grade, case):
    actual = case["answer"]
    return {
        "score": grade["score"],
        "text": [part["text"] for part in actual.get("paragraphs", [])],
        "missing": actual.get("missing", []),
        "reason": grade["reason"],
        "actual_citations": [
            f"{source['source']} {source['locator']}"
            for source in actual.get("sources", [])
        ],
        "seconds": case["seconds"],
        "error": actual.get("error", ""),
        "coverage": location_coverage(grade, case),
    }


def metrics(rows, baseline):
    result = {}
    for name in ("可答", "缺证", "全部"):
        subset = [(g, c) for g, c in rows.values() if name in ("全部", g["type"])]
        result[name] = {
            "total": len(subset),
            "correct": sum(g["score"] == 2 for g, _ in subset),
            "partial": sum(g["score"] == 1 for g, _ in subset),
            "errors": sum("error" in c["answer"] for _, c in subset),
        }

    def passed(data):
        return {uid for uid, (g, _) in data.items() if g["score"] == 2}

    cases = [case for _, case in rows.values()]
    traces = [case.get("retrieval_trace", {}) for case in cases]
    covered = [
        c for g, case in rows.values() if (c := location_coverage(g, case)) is not None
    ]
    located = {
        field: sum(c[field] for c in covered if c[field] is not None)
        for field in ("targets", "retrieved", "presented", "cited")
    }
    located["presented_targets"] = sum(
        c["targets"] for c in covered if c["presented"] is not None
    )
    located["scored_questions"] = len(covered)
    result.update(
        locations=located,
        gained=sorted(passed(rows) - passed(baseline)),
        lost=sorted(passed(baseline) - passed(rows)),
        median_seconds=round(median(c["seconds"] for c in cases), 3),
        median_retrieval=round(median(c["retrieval_seconds"] for c in cases), 3),
        repairs=sum(bool(a["repair"]) for c in cases for a in c.get("attempts", [])),
        calls=sum(len(c.get("attempts", [])) for c in cases),
        modes=dict(Counter(c["mode"] for c in cases)),
        docling_records=max(t.get("docling_records", 0) for t in traces),
        **{
            field: sum(t.get(field, 0) for t in traces)
            for field in (
                "bge_pairs",
                "moved",
                "haystack",
                "subqueries",
                "balanced_sources",
            )
        },
    )
    return result


def compare_stage(root, stage, groups):
    prefix = {"development": "dev", "blind": "blind"}[stage]
    runs = {g: audited_run(root / f"{prefix}-{g.lower()}") for g in groups}
    base, baseline = runs["A"]
    plans = {}
    summary = {}
    for name, (plan, rows) in runs.items():
        plans[name] = plan
        if any(
            plan[k] != base[k]
            for k in ("documents", "questions", "model", "stage_retrieval")
        ):
            raise ValueError("题目、文件、模型或测试配置不一致")
        if (
            not plan["stage_retrieval"]
            or plan.get("structured_review")
            or plan.get("engine", "native") != ENGINES[name]
            or plan["rerank_enabled"] != (name != "A")
        ):
            raise ValueError("运行配置与组别不符")
        for uid, (grade, case) in rows.items():
            if any(
                grade[k] != baseline[uid][0][k]
                for k in ("type", "kind", "expected", "gold_citations")
            ):
                raise ValueError(f"{uid} 评分标准不同")
            if (
                "error" not in case["answer"]
                and case.get("retrieval_trace", {}).get("engine", "native")
                != ENGINES[name]
            ):
                raise ValueError(f"{uid} 引擎轨迹不符")
        summary[name] = metrics(rows, baseline)
    records = []
    for uid, (grade, _) in baseline.items():
        records.append(
            {
                **{
                    k: grade[k]
                    for k in (
                        "id",
                        "question",
                        "kind",
                        "type",
                        "expected",
                        "gold_citations",
                    )
                },
                "stage": stage,
                "answers": {
                    name: _answer(*rows[uid]) for name, (_, rows) in runs.items()
                },
            }
        )
    return summary, records, plans


def select(scores, groups="BC"):
    # Stable order gives the simpler engine priority when both scores tie.
    return max(
        groups,
        key=lambda g: (scores[g]["可答"]["correct"], scores[g]["缺证"]["correct"]),
    )


def evaluate(root, *, review=False):
    dev, old, versions = compare_stage(root, "development", "ABC")
    selected = select(dev)
    blind, new, plans = compare_stage(root, "blind", "A" + selected)
    for g, p in plans.items():
        if any(versions[g][k] != p[k] for k in ("model", "code_sha256")):
            raise ValueError("盲测模型或程序版本已改变")
    if {x["question"].strip() for x in old} & {x["question"].strip() for x in new}:
        raise ValueError("盲测题面与开发集重合")
    if {x["sha256"] for x in versions["A"]["documents"]} & {
        x["sha256"] for x in plans["A"]["documents"]
    }:
        raise ValueError("盲测原件与开发集重合")
    result = {
        "model": plans["A"]["model"],
        "selected": selected,
        "best_development": select(dev, "ABC"),
        "development": dev,
        "blind": blind,
    }
    if review:
        plan, after = audited_run(root / "review")
        chosen, before = audited_run(root / f"blind-{selected.lower()}")
        if not plan.get("structured_review") or chosen.get("structured_review"):
            raise ValueError("回归开关不符")
        for field in (
            "questions",
            "documents",
            "model",
            "stage_retrieval",
            "engine",
            "rerank_enabled",
        ):
            if plan[field] != chosen[field]:
                raise ValueError(f"回归配置不一致 {field}")
        for row in new:
            grade, case = after[row["id"]]
            if any(
                grade[k] != row[k]
                for k in ("kind", "type", "expected", "gold_citations")
            ):
                raise ValueError("回归评分标准不同")
            if (
                "error" not in case["answer"]
                and case["retrieval_trace"]["engine"] != plan["engine"]
            ):
                raise ValueError("回归轨迹与引擎不符")
            row["answers"]["R"] = _answer(grade, case)
        result["regression"] = metrics(after, before)
    return result, new + old


def _cell(value):
    if isinstance(value, list):
        value = "\n".join(value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export(output, summary, rows):
    from .open_rag_report import render_report

    html = render_report(summary, rows)
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    (output / "开源RAG对照报告.html").write_text(html, encoding="utf-8")
    (output / "汇总.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    with (output / "逐题对照.csv").open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "阶段",
                "组别",
                "题号",
                "题型",
                "证据类型",
                "问题",
                "预期",
                "参考位置",
                "评分（2为整题正确）",
                "原答",
                "缺项",
                "引用位置",
                "复核理由",
                "耗时秒",
                "异常",
                "标注位置数",
                "检索命中",
                "首次送入",
                "引用命中",
            ]
        )
        for r in rows:
            for group, a in r["answers"].items():
                loc = a["coverage"] or {}
                writer.writerow(
                    map(
                        _cell,
                        [
                            "修后回归"
                            if group == "R"
                            else ("新题" if r["stage"] == "blind" else "开发"),
                            group,
                            r["id"],
                            r["kind"],
                            r["type"],
                            r["question"],
                            r["expected"],
                            r["gold_citations"],
                            a["score"],
                            a["text"],
                            a["missing"],
                            a["actual_citations"],
                            a["reason"],
                            a["seconds"],
                            a["error"],
                            *(
                                loc.get(k)
                                for k in ("targets", "retrieved", "presented", "cited")
                            ),
                        ],
                    )
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--select-only", action="store_true")
    parser.add_argument("--review", action="store_true", help="单列揭盲后同题回归")
    args = parser.parse_args()
    if args.select_only:
        scores, _, _ = compare_stage(args.root, "development", "ABC")
        print(select(scores))
        return
    summary, rows = evaluate(args.root, review=args.review)
    if args.output:
        os.umask(0o077)
        export(args.output, summary, rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
