"""Diversify PDF evidence within a single authorized data sheet.

Prefer rare phrases and different subquestions. A match only reserves space for
original lines. It cannot produce an answer or introduce a new source.
"""

import re
import unicodedata
from collections import Counter

from .qa_ranking import _terms


def _norm(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[\s®™]", "", text).replace("黏", "粘").replace("蒸汽", "蒸气")


_IGNORE = re.compile(
    "安全技术说明书|安全数据表|说明书|化学品安全|文件|产品|sds|msds|资料|原文|"
    "对应|多少|是什么|分别|确认一下|帮我|核实|各自|哪个|两份|什么|是否|如何"
)
# Unlike section numbers, these clues also work for unnumbered continuations.
# Both expressions must match for a line to gain additional weight.
_CLUES = tuple(
    (re.compile(request), re.compile(evidence))
    for request, evidence in (
        ("用途|品名|英文名|产品标识", "化学品名称|品名|产品名称|用途|标识"),
        ("联系|电话|邮件|邮箱|咨询|服务时间", "@|电话|联系|咨询|办公时间|服务时间"),
        (
            "水生|危害类别|危险类别|标签要素|危险性说明|h代码",
            "标签要素|危险性概述|危险性分类|危害辨识|h[234]\\d{2}",
        ),
        (
            "组成|成分|组分|含量|配方|浓度|cas",
            "组成信息|危险组分|成分信息|化学文摘|cas号|casno",
        ),
        ("规格|代表性", "典型值|代表性|产品规格|销售规格"),
        (
            "修订|发行|生效|首次编制|版本",
            "(?:修订|发行|生效|编制|发布|打印)日期|版本号",
        ),
        (
            "法规信息|目录|参考号|名录|清单",
            "法规信息|参考号|已列入|名录|均列出|列出所有",
        ),
        ("修订内容|变更|修改项|新增项", "信息已|已被|变更|改动|修改|更新内容"),
        (
            "挥发|密度|蒸气|粘度|沸点|闪点|溶解|凝点|熔点|ph值",
            "理化特性|物理与化学|理化性质",
        ),
        ("分类程序|分类方法|计算方法", "分类程序|分类方法|计算方法"),
    )
)
_CHANGE = re.compile("变更|新增|修改|改动")
_SECTION = re.compile(r"第0?(\d{1,2})(?:部分|节|章)")


def _words(question):
    query = _IGNORE.sub(" ", _norm(question))
    return {t for t in _terms(query) if not t.isdecimal()}


def _features(text, terms, clues):
    body = _norm(text)
    found = terms.intersection(_terms(body))
    found.update("$" + str(i) for i, pat in clues if pat.search(body))
    return found


def _weight(t):
    return 5 if t.startswith("$") else min(len(t) - 1, 4)


def _clues(q):
    return [(index, pat) for index, (ask, pat) in enumerate(_CLUES) if ask.search(q)]


def cover_topics(question, rows, selected):
    """Retain the original top hit, then reserve a slot per uncovered topic."""
    if len(rows) <= 2 or not selected:
        return selected
    q = _norm(question)
    terms = _words(q)
    clues = _clues(q)
    positive = []
    frequency = Counter()
    for h in rows:
        found = _features(h["text"], terms, clues)
        frequency.update(found)
        if found:
            positive.append((h, found))
    result = selected[:1]
    seen = _features(result[0]["text"], terms, clues)
    # Each added row competes with the original runner-up. Isolated bi-grams
    # cannot displace a row that the property/ingredient retriever selected.
    while len(result) < 3:
        best = next((h for h in selected if h not in result), None)
        top = 2.4
        for h, found in positive:
            if h in result:
                continue
            gain = sum(_weight(t) / frequency[t] ** 0.5 for t in sorted(found - seen))
            if gain > top:
                top, best = gain, h
        if best is None:
            break
        result.append(best)
        seen.update(_features(best["text"], terms, clues))
    return result


def topical_lines(question, text, cap):
    """Fit complete lines and continuations, marking every omitted interval."""
    q = _norm(question)
    section = _SECTION.search(q)
    lines = [
        re.sub(r"[ \t]{2,}", "  ", s.strip()) for s in text.splitlines() if s.strip()
    ]
    if section and _CHANGE.search(q):
        part = re.compile(r"^(?:部分|第)0?" + section[1] + r"(?:[:.、]|部分|节)")
        change = [s for s in lines if part.match(_norm(s))]
        if change and len("\n".join(change)) <= cap:
            return "\n".join(change)
    if len("\n".join(lines)) <= cap:
        return "\n".join(lines)
    words = _words(q)
    clues = _clues(q)
    matches = [_features(line, words, clues) for line in lines]
    frequency = Counter(k for terms in matches for k in terms)
    chosen = set()
    covered = set()

    def size(indexes):
        return sum(len(lines[i]) + 1 + 2 * (i - 1 not in indexes) for i in indexes)

    def relevance(i):
        return sum(
            _weight(t) * (0.22 if t in covered else 1) / frequency[t] ** 0.5
            for t in sorted(matches[i])
        )

    available = {i for i, found in enumerate(matches) if found and len(lines[i]) < cap}
    heads = []
    while available and len(heads) < 10:
        i = max(available, key=lambda n: (relevance(n), -n))
        available.remove(i)
        if i in chosen or size(chosen | {i}) > cap:
            continue
        chosen.add(i)
        heads.append(i)
        covered.update(matches[i])
        if size(chosen) > cap * 0.60:
            break
    if not heads:
        return None
    for delta in (1, -1, 2, 3, -2, 4, 5, 6):
        for i in heads:
            j = i + delta
            if (
                0 <= j < len(lines)
                and (j - 1 if delta > 0 else j + 1) in chosen
                and size(chosen | {j}) <= cap
            ):
                chosen.add(j)
    output = []
    for i in sorted(chosen):
        if output and i - 1 not in chosen:
            output.append("…")
        output.append(lines[i])
    return "\n".join(output)
