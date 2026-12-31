"""离线复核已评分答卷。python -m tools.qa_loss_diagnostics RUN [RUN ...] --output DIR"""

import argparse
import csv
import io
import json
import os
from collections import Counter
from html import escape
from pathlib import Path

from . import qa_evidence_audit as evidence
from .compare_blind_qa import audited_run
from .open_rag_report import _STYLE, _digest

ORDER = (
    "调用前异常",
    "检索",
    "首轮证据",
    "程序直答",
    "模型调用",
    "作答异常",
    "输出校验",
    "最终输出",
    "最终引用",
)
NOTE = (
    "沿用原评分，仅 2 分为整题正确。首个核对点按流程排列，供人工排查，不能据此断定失分原因。"
    "只对可答题核对标注。原文按同文件单个片段去空白后连续匹配，同块指正文块、页或表格行。"
    "重排、改写或等价证据都可能造成字面不匹配，命中位置也不证明事实完整。"
    "没有模型调用时不计算送模覆盖，异常类型不证明超时。"
)


def _status(items, source, locator, quote):
    if items is None:
        return "无记录"
    if not any(s["source"] == source for s in items):
        return "未见标注文件"
    match = evidence._match(items, source, locator, quote)
    if match.get("quote"):
        return "同块原文" if match["block_quote"] else "同文件原文"
    if not match["block"]:
        return "未见标注块"
    return "同块未见完整引文" if quote else "同块"


def _shortened(hits, sent, source, quote):
    # A matched chunk ID is needed to assert shortening, even on a shared page.
    return any(
        h.get("id")
        and h["id"] == s.get("id")
        and source == h["source"] == s["source"]
        and evidence._compact(quote) in evidence._compact(h["text"])
        and len(evidence._compact(s["text"])) < len(evidence._compact(h["text"]))
        for h in hits
        for s in sent
    )


def _trace(grade, stages, events):
    if grade["type"] == "缺证":
        return "缺证题，不适用", []
    targets = list(evidence._targets(grade))
    if not targets:
        return "未标注", []
    matched = {"同块", "同块原文", "同文件原文"}
    trace = []
    for i, source, locator, quote in targets:
        hit, sent, any_call, cited = (
            _status(stages[k], source, locator, None if k == "cited" else quote)
            for k in ("hits", "first", "any", "cited")
        )
        trace.append(
            f"#{i} {source} {locator}　检索 {hit} · 首轮 {sent} · 任一轮 {any_call} · 引用 {cited}"
        )
        if hit != "无记录" and hit not in matched:
            events["检索"].append(f"#{i} {hit}")
        if hit in matched and sent != "无记录" and sent not in matched:
            detail = sent
            if quote and _shortened(stages["hits"], stages["first"], source, quote):
                detail = "同一片段缩短，未见完整引文"
            if any_call in matched:
                detail += "，后续调用已匹配"
            events["首轮证据"].append(f"#{i} {detail}")
        if cited.startswith("未见"):
            events["最终引用"].append(f"#{i} {cited}")
    return ("位置与原文" if targets[0][-1] else "仅标位置"), trace


def _text(answer):
    if not isinstance(answer, dict):
        return ""
    return "；".join(
        p["text"]
        for p in answer.get("paragraphs") or []
        if isinstance(p, dict) and isinstance(p.get("text"), str)
    )


def diagnose_case(grade, case):
    route, stages = evidence._stages(case)
    events = {s: [] for s in ORDER}
    answer = case["answer"]
    if "hits" not in case:
        stages["hits"] = None
    if "sources" not in answer or "error" in answer:
        stages["cited"] = None
    annotation, trace = _trace(grade, stages, events)
    attempts = case.get("attempts", [])
    if not attempts and ("raw" in case or stages["first"] is not None):
        route = "模型记录不完整"
    if route == "调用前异常":
        events[route].append(str(answer["error"]))
    elif route == "程序直答":
        events[route].append("未调用模型")
    raw = []
    for i, call in enumerate(attempts, 1):
        if "error" in call:
            timing = f"，{call['seconds']} 秒" if "seconds" in call else ""
            events["模型调用"].append(f"第 {i} 次 {call['error']}{timing}")
        text = _text(call.get("raw") or {})
        if text:
            raw.append(f"第 {i} 次　{text}")
    if not raw and _text(case.get("raw") or {}):
        raw.append(_text(case["raw"]))
    final = _text(answer)
    missing = "；".join(answer.get("missing", []))
    if "error" in answer:
        if route != "调用前异常" and not events["模型调用"]:
            events["作答异常"].append(str(answer["error"]))
    elif (
        answer.get("verification_failed")
        or "与引用原文的名称、数值或文字对应，已隐藏" in missing
    ):
        events["输出校验"].append("校验未通过" if final else "校验未通过，最终无正文")
    elif "回答含受限资料原文，已拦截" in missing:
        events["输出校验"].append("记录提示受限原文被拦截")
    elif raw and not final:
        events["最终输出"].append("有原始正文，最终无正文，原因待核实")
    markers = [f"{stage} · {flag}" for stage in ORDER for flag in events[stage]]
    check = next((s for s in ORDER if events[s]), "人工复核")
    return {
        "题号": grade["id"],
        "分类": grade["type"],
        "得分": grade["score"],
        "首个核对点": "满分" if grade["score"] == 2 else check,
        "作答路径": route,
        "调用记录数": len(attempts),
        "最终异常": answer.get("error", ""),
        "证据标注": annotation,
        "问题": case["question"],
        "记录标记": "\n".join(markers),
        "证据轨迹": "\n".join(trace),
        "模型原始正文": "\n".join(raw),
        "最终正文": final,
        "缺项或提示": missing,
        "原评分依据": grade.get("reason", ""),
        "答卷 SHA-256": grade["sha256"],
    }


def diagnose(run):
    _, records = audited_run(run)
    rows = [diagnose_case(g, c) for g, c in records.values()]
    losses = Counter(r["首个核对点"] for r in rows if r["得分"] != 2)
    return {
        "题数": len(rows),
        "满分": len(rows) - losses.total(),
        "失分题首个核对点": dict(losses),
    }, rows


def _detail(r):
    score = r["得分"]
    fields = "".join(
        f"<h4>{name}</h4><p>{escape(str(value))}</p>"
        for name, value in r.items()
        if name not in ("题号", "分类", "得分", "首个核对点", "问题") and value != ""
    )
    return f"""<details{"" if score == 2 else " open"}><summary>
<b>{escape(r["题号"])}</b>　{r["分类"]}　<span class="tag {("bad", "part", "ok")[score]}">{score} 分</span>
　{r["首个核对点"]}<span class="question">{escape(r["问题"])}</span></summary>
<div class="content">{fields}</div></details>"""


def report(runs):
    summary = {}
    sections = []
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    for run in runs:
        if run.name in summary:
            raise ValueError("请使用可区分的答卷目录名")
        stats, rows = diagnose(run)
        if not summary:
            writer.writerow(["答卷", *rows[0]])
        summary[run.name] = stats
        for row in rows:
            writer.writerow(map(evidence._safe, [run.name, *row.values()]))
        counts = "　".join(f"{k} {v} 题" for k, v in stats["失分题首个核对点"].items())
        sections.append(
            f"<h2>{escape(run.name)}　满分 {stats['满分']}/{stats['题数']}</h2>"
            f"<p>{counts or '本组全部满分'}</p>" + "".join(map(_detail, rows))
        )
    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{_digest(_STYLE)}'; base-uri 'none'">
<title>问答失分复核</title><style>{_STYLE}</style></head><body><main>
<header><div><h1>问答失分复核</h1><p>失分题默认展开。含业务内容，仅供本机授权复核。</p></div></header>
<p class="notice">{NOTE}</p>{"".join(sections)}</main></body></html>"""
    return {
        "失分复核.html": page.encode(),
        "逐题诊断.csv": stream.getvalue().encode("utf-8-sig"),
        "汇总.json": json.dumps(summary, ensure_ascii=False, indent=2).encode(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify", action="store_true", help="仅核对已有文件，不写入")
    args = parser.parse_args()
    files = report(args.runs)
    if not args.verify:
        args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, content in files.items():
        path = args.output / name
        if args.verify:
            if path.read_bytes() != content:
                raise ValueError(f"{name} 与当前答卷不符")
        else:
            with open(
                path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)
            ) as stream:
                stream.write(content)
    print(files["汇总.json"].decode())


if __name__ == "__main__":
    main()
