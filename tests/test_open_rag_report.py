"""The renderer must work with synthetic data and no installed RAG services."""

import base64
import hashlib
import re
from copy import deepcopy
from html import escape
from html.parser import HTMLParser

import pytest

from tools.open_rag_report import render_report


def _metrics(correct):
    empty = {"total": 0, "correct": 0, "partial": 0, "errors": 0}
    full = dict(empty, total=1, correct=correct)
    return {
        "可答": full,
        "缺证": empty,
        "全部": full,
        "median_seconds": 1.58,
        "median_retrieval": 0.23,
        "bge_pairs": 61,
        "haystack": 1,
        "docling_records": 2,
        "repairs": 0,
        "gained": ["Q1"] if correct else [],
        "lost": [],
    }


def _answer(score):
    return {
        "score": score,
        "text": [f"模拟作答 {score}"],
        "missing": [] if score == 2 else ["需明确颜色"],
        "reason": f"模拟复核 {score}",
        "actual_citations": ["虚构资料第一段"],
        "seconds": 0.15,
        "error": "",
    }


def _example(selected="B"):
    summary = {
        "selected": selected,
        "model": "虚构模型",
        "development": {"A": _metrics(1), "B": _metrics(0), "C": _metrics(0)},
        "blind": {"A": _metrics(0), selected: _metrics(1)},
    }
    row = {
        "stage": "blind",
        "id": "Q1",
        "question": "甲样品是什么颜色？",
        "type": "可答",
        "kind": "颜色",
        "expected": ["橘色"],
        "gold_citations": ["虚构资料附表一"],
        "answers": {"A": _answer(0), selected: _answer(2)},
    }
    dev = dict(
        row,
        stage="development",
        id="Q2",
        question="乙样品是什么颜色？",
        answers={"A": _answer(2), "B": _answer(0), "C": _answer(1)},
    )
    return summary, [row, dev]


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def attrs(self, name):
        return [attrs for tag, attrs in self.elements if tag == name]


@pytest.mark.parametrize("selected", ("B", "C"))
def test_cards_and_records_include_all_evidence_without_mutating_inputs(selected):
    summary, rows = _example(selected)
    before = deepcopy((summary, rows))
    html = render_report(summary, rows)
    assert (summary, rows) == before
    parsed = _Parser()
    parsed.feed(html)
    cards = [a for a in parsed.attrs("article") if "card" in a["class"]]
    assert len(cards) == 5
    assert len(parsed.attrs("details")) == 2
    for text in (
        f"{selected} 组首次盲测整体正确率",
        "100.0%",
        "+100.0 个百分点",
        "1.58 秒",
        "0.23 秒",
        "模拟作答 0",
        "模拟作答 2",
        "需明确颜色",
        "模拟复核 2",
        "橘色",
        "虚构资料第一段",
        "虚构资料附表一",
        "同一项目",
        "新文件",
        "小样本",
        "AI 复核",
        "D 组未执行",
    ):
        assert text in html
    first, second = parsed.attrs("details")
    assert first["data-stage"] == "blind" and "gain" in first["data-flags"]
    assert second["data-stage"] == "development" and "loss" in second["data-flags"]
    assert ("wrong" in second["data-flags"]) == (selected == "B")
    assert "miss" in second["data-flags"]


def test_no_active_content_injection_and_inline_hashes_match():
    summary, rows = _example()
    poison = '</script><img src="//evil.invalid" onerror="bad()"><a href="x">&'
    summary["model"] = poison
    summary["blind"]["B"]["lost"] = [poison]
    row = rows[0]
    row.update(
        id=poison,
        type=poison,
        question=poison,
        expected=[poison],
        gold_citations=[poison],
    )
    row["answers"]["A"].update(
        text=[poison],
        missing=[poison],
        reason=poison,
        error=poison,
        actual_citations=[poison],
    )
    html = render_report(summary, rows)
    parsed = _Parser()
    parsed.feed(html)
    assert not parsed.attrs("img") and not parsed.attrs("a")
    assert parsed.attrs("details")[0]["data-category"] == poison
    assert html.count(escape(poison)) >= 12
    assert not any(
        set(attrs) & {"href", "src", "onerror"} for _, attrs in parsed.elements
    )
    policy = next(a["content"] for a in parsed.attrs("meta") if "http-equiv" in a)
    assert "default-src 'none'" in policy and "unsafe-inline" not in policy
    for tag in ("script", "style"):
        assert len(parsed.attrs(tag)) == 1
        body = re.search(rf"<{tag}>(.*?)</{tag}>", html, re.DOTALL)[1]
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"{tag}-src 'sha256-{digest}'" in policy


def test_missing_and_failed_results_do_not_claim_score_changes():
    summary, rows = _example()
    rows[0]["answers"]["B"]["error"] = "调用失败"
    del rows[1]["answers"]["B"]
    summary["blind"] = {}
    html = render_report(summary, rows)
    assert "尚无盲测结果" in html and "调用失败" in html
    parsed = _Parser()
    parsed.feed(html)
    failed, absent = parsed.attrs("details")
    assert "error" in failed["data-flags"]
    assert all("unknown" in record["data-flags"] for record in (failed, absent))
    assert "共 0 题" in render_report(summary, [])


def test_unknown_group_is_rejected():
    summary, rows = _example()
    summary["selected"] = "D"
    with pytest.raises(ValueError, match="B 或 C"):
        render_report(summary, rows)
