"""Keep continuous PDF context for recommendations, decisions and comparisons."""

import re

from .qa_ranking import _normalize, _terms

_DECISION = re.compile("综合判定|综合判断|综合认定|最终判定|经分析判定|经评估确定")
_PAIR = re.compile("采纳|落实|执行|采用")
_MILESTONE = re.compile(r"编制完成|通过评审|通过验收|竣工|开工|投产|建成|签订")
_MONTH = re.compile(r"(?:19|20)\d\d年\d{1,2}月")
_HEADER = re.compile("对应关系|关键控制|对照表|对比表|比较表|一览表")


def _ordinary(row):
    return (
        (row.get("locator") or "").startswith("page[")
        and row.get("library") != "public"
        and not any(
            row.get(k) for k in ("article_label", "qa_datasheet", "qa_block_ids")
        )
        and all(row.get(k) for k in ("source", "document_id", "document_revision"))
    )


def _view(row, start, end):
    lines = row["text"].splitlines()
    text = "\n".join(lines[max(0, start) : end]).strip()
    return {**row, "text": text}


def _parallel(question, hits):
    docs = {(h["source"], h["document_id"], h["document_revision"]) for h in hits}
    if len(docs) != 2 or len({d[0] for d in docs}) != 2:
        return []
    if _PAIR.search(question) and re.search("这条|该条|这项|该项|上述|前述", question):
        # A request like "这条建议" refers back to the preceding subquestion.
        # Require a verbatim shared substantive phrase containing query terms.
        words = set(_terms(_normalize(question.split("？")[0])))
        candidates = []
        for a in hits:
            if _PAIR.search(a["text"][:60]):
                continue
            for b in hits:
                if a["document_id"] == b["document_id"] or not _PAIR.search(b["text"]):
                    continue
                for line in a["text"].splitlines():
                    body = _normalize(line)
                    shared = set(_terms(body)) & words
                    if len(shared) < 2 or len(body) < 12:
                        continue
                    for part in re.split("[。;:]", body):
                        if len(part) < 12:
                            continue
                        for j, raw in enumerate(b["text"].splitlines()):
                            value = _normalize(raw)
                            if not words.intersection(_terms(value)):
                                continue
                            if any(
                                part[k : k + 12] in value for k in range(len(part) - 11)
                            ):
                                related = _view(b, j - 2, j + 4)
                                if _PAIR.search(related["text"]):
                                    candidates.append((len(shared), a, related))
        if candidates:
            _, a, b = max(candidates, key=lambda v: v[0])
            return [a, b]
    if _HEADER.search(question) and re.search("对应关系|分别列|两份", question):
        result = {}
        for hit in hits:
            lines = hit["text"].splitlines()
            for i, line in enumerate(lines):
                if not re.search("关键控制|控制点|对照表|对比表|比较表", line):
                    continue
                nearby = _view(hit, i - 1, i + 10)
                rows = nearby["text"].splitlines()
                if any(
                    re.search(r"^\s*\d+\s+", s)
                    and len(s.split()) >= 3
                    and any(
                        len(field) >= 2 and field in question for field in s.split()
                    )
                    for s in rows
                ):
                    result.setdefault(hit["document_id"], nearby)
        if len(result) == 2:
            return list(result.values())
    return []


def report_views(question, hits):
    """Select only when the entire observed pool is internal PDF prose."""
    if not hits or not all(_ordinary(h) for h in hits):
        return []
    q = _normalize(question)
    if (
        _DECISION.search(q)
        and len({(h["document_id"], h["document_revision"]) for h in hits}) == 1
    ):
        decisions = []
        for row in hits:
            lines = row["text"].splitlines()
            for i, line in enumerate(lines):
                if _DECISION.search(line):
                    start = next(
                        (
                            j
                            for j in range(i, max(i - 7, -1), -1)
                            if re.search(
                                "本项目|该项目|本工程|该工程|本公司|本企业", lines[j]
                            )
                        ),
                        None,
                    )
                    if start is not None:
                        decisions.append(_view(row, start, i + 2))
        if len(decisions) == 1 and not re.search(
            "列出|所有|每个|每一|标准中|标准里", q
        ):
            return decisions
    if _MILESTONE.search(q) and re.search("年月|哪年哪月|何时|时间|几月|哪个月", q):
        dates = []
        for row in hits:
            body = _normalize(row["text"])
            if len(set(_MONTH.findall(body))) >= 2 and any(
                v in q for v in _MILESTONE.findall(body)
            ):
                dates.append(row)
        if len(dates) == 1 and any(label in q for label in ("分别", "先后", "何时")):
            item = dates[0]
            lines = item["text"].splitlines()
            first = next(
                (i for i, line in enumerate(lines) if _MONTH.search(_normalize(line))),
                0,
            )
            # Keep other named reports available for disagreement checks.
            return [
                _view(item, first - 8, first + 8),
                *[h for h in hits[:2] if h["id"] != item["id"]],
            ]
    return _parallel(question, hits)
