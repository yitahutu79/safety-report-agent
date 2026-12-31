"""Only suppress a repeated count request when both answer and source entail it."""

import pytest

from safety_report.knowledge_qa import answer_question
from safety_report.qa_fields import redundant_request


def row(uid, text):
    return dict(id=uid, document_id="sample", document_revision=1,
                source="清点单.docx", locator=f"body[{uid}]", text=text, library="internal")


def test_cited_count_keeps_the_original_answer_and_real_gaps():
    def reader(*args, **kwargs):
        return {
            "paragraphs": [{"text": "乙区共有37台仪器", "evidence_ids": ["b"]}],
            "missing": ["需要E1或其他明确来源证明乙区仪器台数", "尚未提供仪器的采购时间。"],
        }
    result = answer_question(
        "乙区共有多少台仪器？请用阿拉伯数字回答。",
        [row("a", "甲区共有61台仪器。"), row("b", "乙区共有37台仪器。")],
        {"enterprise_fact_qa": True, "qa_evidence_review": True}, complete=reader,
    )
    assert result["missing"] == ["尚未提供仪器的采购时间。"]
    assert result["paragraphs"][0]["evidence_ids"] == ["b"]
    assert result["sources"][0]["locator"] == "body[b]"


def test_other_subject_and_different_unit():
    known = {"a": row("a", "东库配有28套工具。")}
    reply = [{"text": "东库配有**28**套工具。", "evidence_ids": ["a"]}]
    assert redundant_request("需直接证据确认东库的工具数量。", "东库配有几套工具？", reply, known)


@pytest.mark.parametrize("change", [
    "unknown", "wrong_subject", "wrong_count", "wrong_unit", "contradiction", "range",
    "negated", "article", "extra_request", "other_field", "uncertain", "public", "compound",
])
def test_keep_count_caveats(change):
    known = {"a": row("a", "东库配有28套工具。")}
    reply = [{"text": "东库配有28套工具。", "evidence_ids": ["a"]}]
    message, question = "需明确来源证明东库工具数量", "东库配有几套工具？"
    if change == "unknown":
        reply = []
    elif change == "wrong_subject":
        question = "西库配有几套工具？"
    elif change == "wrong_count":
        reply[0]["text"] = "东库配有27套工具。"
    elif change == "wrong_unit":
        known["a"]["text"] = "东库配有28件工具。"
    elif change == "contradiction":
        known["b"] = row("b", "东库配有27套工具。")
    elif change == "range":
        known["a"]["text"] = "东库配有28至30套工具。"
    elif change == "negated":
        known["a"]["text"] = "未确认东库配有28套工具。"
    elif change == "article":
        known["a"]["article_label"] = "第一条"
    elif change == "extra_request":
        message += "及购买日期"
    elif change == "other_field":
        message = "需明确来源证明东库备件数量"
    elif change == "uncertain":
        reply[0]["text"] = "东库可能配有28套工具。"
    elif change == "public":
        known["a"]["library"] = "public"
    elif change == "compound":
        question += "西库呢？"
    assert not redundant_request(message, question, reply, known)
