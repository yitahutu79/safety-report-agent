"""Whole linked tables are reader input, never a substitute for verification."""

from unittest.mock import Mock

import pytest

from safety_report.enterprise_qa import answer_question
from safety_report.enterprise_security import Forbidden
from safety_report.qa_linked_evidence import LinkedEvidence, linked_evidence

Q = "上周哪些场次有读者参加？"


def doc(name, field, code):
    matrix = [[field, "经办人"], [code, "小陈"]]
    title = "北风服务中心 项目编号 CX-741 春季阅读"
    texts = [
        title,
        "2025年1月8日  登记情况如下。",
        "\n".join(" | ".join(row) for row in matrix),
        "仅统计到场并且签收的人员。",
    ]
    return [
        {
            "id": f"{name}:{idx}",
            "document_id": name,
            "document_revision": 1,
            "library": "internal",
            "corpus": "project",
            "kind": "table" if idx == 2 else "paragraph",
            "source": name + ".docx",
            "sha256": "sha" + name,
            "locator": f"body[{idx}]",
            "text": t,
            "table_rows": matrix if idx == 2 else None,
        }
        for idx, t in enumerate(texts)
    ]


@pytest.fixture
def pool(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    monkeypatch.setenv("ANSHE_QA_PLANNER", "1")
    monkeypatch.setenv("ANSHE_QA_LINKED_EVIDENCE", "1")
    return doc("签到册", "场次编号", "CV-98") + doc("领用册", "场次编号", "CV-98")


def get(pool, q=Q, limit=8):
    return linked_evidence(q, pool, [pool[2]], limit)


def test_longer_context_requires_an_independent_opt_in(pool, monkeypatch):
    evidence = get(pool)
    monkeypatch.delenv("ANSHE_QA_LINKED_EVIDENCE")
    assert get(pool) is None
    with pytest.raises(ValueError, match="关联资料"):
        answer_question(Q, evidence, {}, store=Mock(), user={}, complete=Mock())


def test_preserve_rows_and_conditions(pool, monkeypatch):
    result = get(pool)
    assert isinstance(result, LinkedEvidence)
    assert result[0] == pool[2]
    assert all(r in result for r in pool)
    assert get(pool, limit=3) is None
    assert get(pool, "仅看签到册") is None
    assert get(pool, "请介绍领用册") is None
    monkeypatch.setenv("ANSHE_QA_PLANNER", "0")
    assert get(pool) is None


@pytest.mark.parametrize(
    "idx,key,value",
    [
        (0, "text", "南风服务中心 项目编号 CX-741 春季阅读"),
        (0, "text", "北风服务中心 项目编号 CX-742 春季阅读"),
        (1, "text", "2025年1月9日 登记情况如下。"),
        (2, "raw_text", "伪造"),
        (2, "table_overflow", True),
        (2, "document_revision", 2),
        (2, "sha256", "other"),
        (2, "library", "public"),
        (2, "qa_named_source", True),
        (2, "article_label", "第一条"),
        (3, "text", "限定文字" * 500),
    ],
)
def test_ambiguous_or_oversize_falls_back(pool, idx, key, value):
    pool[idx][key] = value
    assert get(pool) is None


@pytest.mark.parametrize("header,code", [("采购单号", "CV-98"), ("场次编号", "CV-987")])
def test_disconnected_table(pool, header, code):
    assert get(pool[:4] + doc("领用册", header, code)) is None


def call(rows, store, reader, q=Q):
    return answer_question(
        q, rows, {}, store=store, user={"id": "test"}, complete=reader
    )


def test_known_evidence_keeps_original_rows_but_rejects_unknown_quantity(pool):
    rows = get(pool)

    def reader(system, payload, config, **kw):
        assert {x["id"]: x["text"] for x in payload["evidence"]} == {
            r["id"]: r["text"] for r in pool
        }
        return {
            "paragraphs": [
                {"text": "到场人数为891人。", "evidence_ids": [pool[2]["id"]]}
            ],
            "missing": [],
        }

    assert call(rows, Mock(), reader)["paragraphs"] == []


def test_access_checks_before_and_after(pool):
    rows = get(pool)
    store = Mock()
    reader = Mock()
    with pytest.raises(ValueError):
        call(rows, store, reader, "另一问题")
    store.can_read_text.return_value = False
    with pytest.raises(Forbidden):
        call(rows, store, reader)
    reader.assert_not_called()
    store.can_read_text.return_value = True

    def revoke(*args, **kwargs):
        store.can_read_text.return_value = False
        return {"paragraphs": [], "missing": ["缺少读者人数"]}

    with pytest.raises(Forbidden):
        call(rows, store, revoke)
