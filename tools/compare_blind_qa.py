"""Audit complete offline runs and compare paired first answers.

Each run is a directory written by blind_enterprise_qa.py with a sibling
<run>-grades/grades.json. Only a score of 2 counts as correct. No inference,
access to private answer keys or mutation of result files.
"""

import argparse
import hashlib
import json
import re
from pathlib import Path


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def audited_run(run):
    plan = _read(run / "plan.json")
    questions = plan["questions"]
    ids = [q["id"] for q in questions]
    checks = _read(run / "hashes.json")
    grades = _read(run.with_name(run.name + "-grades") / "grades.json")
    by_id = {g["id"]: g for g in grades}
    names = [f"case-{i:04d}.json" for i in range(1, len(ids) + 1)]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or len(grades) != len(ids)
        or set(by_id) != set(ids)
        or set(checks) != set(names)
        or {p.name for p in run.glob("case-*.json")} != set(names)
    ):
        raise ValueError("题号、答卷或评分不完整或重复")
    rows = {}
    for q, name in zip(questions, names):
        raw = (run / name).read_bytes()
        case = json.loads(raw)
        grade = by_id[q["id"]]
        digest = hashlib.sha256(raw).hexdigest()
        if digest != checks[name] or digest != grade["sha256"]:
            raise ValueError(f"{name} 答卷或评分指纹不匹配")
        if (
            case["id"] != q["id"]
            or case["question"] != q["question"]
            or grade["question"] != q["question"]
            or grade["type"] not in {"可答", "缺证"}
            or type(grade["score"]) is not int
            or grade["score"] not in (0, 1, 2)
            or ("error" in case["answer"] and grade["score"] != 0)
        ):
            raise ValueError(f"{name} 题面不一致或分数无效")
        rows[q["id"]] = (grade, case)
    return plan, rows


def location_coverage(grade, case):
    """Trace page or paragraph locations. A shared location need not imply a shared fact."""
    if grade["type"] != "可答" or not grade.get("gold_citations"):
        return None
    pattern = re.compile(
        r"(.+?)\s+((?:body|page|xl/worksheets/sheet\d+\.xml:row)\[\d+\])(?:/.*)?$"
    )
    targets = set()
    for citation in grade["gold_citations"]:
        match = pattern.fullmatch(citation)
        if not match:
            return None
        targets.add(match.groups())

    def present(hits):
        return len(
            targets
            & {
                (item["source"], re.sub(r"(?<=\])/.*$", "", item["locator"]))
                for item in hits
            }
        )

    return {
        "targets": len(targets),
        "retrieved": present(case.get("hits", [])),
        "presented": present(case["presented"]) if "presented" in case else None,
        "cited": present(case["answer"].get("sources", [])),
    }


def compare(current, baseline=None):
    plan, rows = audited_run(current)
    previous = {}
    if baseline:
        old, previous = audited_run(baseline)
        for key in ("questions", "documents", "model", "rerank_enabled"):
            if plan[key] != old[key]:
                raise ValueError(f"两版的 {key} 不一致")
        for key, (grade, _) in rows.items():
            prior = previous[key][0]
            if any(grade[k] != prior[k] for k in ("expected", "type", "kind")):
                raise ValueError(f"{key} 两版评分标准不一致")
    result = {}
    for group in ("可答", "缺证", "全部"):
        ids = [k for k, (g, _) in rows.items() if group in ("全部", g["type"])]
        full = {k for k in ids if rows[k][0]["score"] == 2}
        summary = {
            "total": len(ids),
            "correct": len(full),
            "partial": sum(rows[k][0]["score"] == 1 for k in ids),
            "errors": sum("error" in rows[k][1]["answer"] for k in ids),
        }
        if baseline:
            was = {k for k in ids if previous[k][0]["score"] == 2}
            summary.update(
                previous_correct=len(was),
                gained=sorted(full - was),
                lost=sorted(was - full),
            )
        result[group] = summary
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("current", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(compare(args.current, args.baseline), indent=2, ensure_ascii=False)
    )
