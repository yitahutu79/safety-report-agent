"""Verify the planning data path with a real encrypted enterprise store."""

import os

import pytest

from safety_report import qa_openrag, qa_refine
from safety_report.enterprise_qa import answer_question
from safety_report.enterprise_store import EnterpriseStore
from safety_report.qa_plan_rows import PlanRows
from safety_report.qa_program import catalog, execute


@pytest.fixture
def kb(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    monkeypatch.delenv("ANSHE_QA_RERANK_DIR", raising=False)
    monkeypatch.setenv("ANSHE_QA_PLANNER", "1")
    monkeypatch.setattr(
        qa_openrag,
        "join_candidates",
        lambda lexical, semantic, extra, limit: lexical[:limit],
    )
    monkeypatch.setattr(qa_openrag, "model_dir", lambda: "local")
    monkeypatch.setattr(
        qa_refine, "_predict", lambda d, q, passages: [0] * len(passages)
    )
    store = EnterpriseStore(tmp_path / "kb", "internal", os.urandom(32))
    user = store.auth(store.bootstrap()["token"])
    return store, user


def add(kb, filename, rows, approve=True):
    store, user = kb
    raw = "\n".join(" | ".join(r) for r in rows)
    chunks = [
        {
            "kind": "paragraph",
            "locator": "body[0]",
            "text": "星环制造厂 物资台账 2026年5月31日",
        },
        {"kind": "table", "locator": "body[1]", "text": raw, "table_rows": rows},
    ]
    doc = store.ingest(user, filename + ".docx", filename.encode(), chunks)["id"]
    if approve:
        store.approve(user, doc)
    return doc


def search(kb, question, **kwargs):
    store, user = kb
    return store.search(user, question, qa=True, semantic=False, **kwargs)["results"]


def test_filtered_chain_uses_approved_rows_and_cites_short_date_basis(kb, monkeypatch):
    store, user = kb
    a = add(
        kb, "收件", [["收件单号", "批次号", "入库日期"], ["FF-91", "JB-19", "5月4日"]]
    )
    b = add(kb, "领用", [["批次号", "出库单号"], ["JB-19", "FQ-24"]])
    c = add(kb, "发放", [["出库单号", "出库日期"], ["FQ-24", "5月13日"]])
    add(kb, "未批准文件", [["出库单号", "出库日期"], ["FQ-24", "5月14日"]], False)
    q = "FF-91 从入库日期到出库日期相隔几天？"
    rows = search(kb, q)
    assert isinstance(rows, PlanRows) and rows.trace["hops"] == 2

    def reader(system, payload, config, **kw):
        assert config["qa_plan_cells"] == 7
        assert "5月14日" not in str(payload)
        return {
            "action": "answer",
            "fields": [],
            "steps": [{"op": "days", "args": ["F3", "F7"]}],
        }

    reader.qa_planning = True
    result = answer_question(q, rows, {}, store=store, user=user, complete=reader)
    assert result["missing"] == []
    last = result["paragraphs"][-1]
    assert "9 天" in last["text"]
    assert len(last["evidence_ids"]) == 5
    assert {r["source"] for r in result["sources"]} == {
        "发放.docx",
        "收件.docx",
        "领用.docx",
    }
    assert all("text" not in r for r in result["sources"])
    assert set(result["source_access"]) == {a, b, c}
    subset = search(kb, q, filters={"ids": [a, b]})
    assert isinstance(subset, PlanRows)
    assert all(row["document_id"] != c for row in subset.sources.values())
    monkeypatch.setenv("ANSHE_QA_PLANNER", "0")
    assert not isinstance(search(kb, q), PlanRows)


def test_exact_name_keys_and_missing_identifiers(kb):
    add(kb, "运输汇总", [["班组名称", "在岗（人）"], ["调度组", "6"], ["维修组", "15"]])
    q = "调度组和维修组在岗合计多少人？"
    rows = search(kb, q)
    assert isinstance(rows, PlanRows)
    assert len(catalog(rows)[0]) == 4
    proposal = {
        "action": "answer",
        "fields": [],
        "steps": [{"op": "sum", "args": ["F2", "F4"]}],
    }
    assert "21人" in execute(q, rows, proposal)["paragraphs"][-1]["text"]
    add(kb, "任务台账", [["工单号", "运单号"], ["QA-88", "TR-72"]])
    add(kb, "签收结果", [["运单号", "签收人", "备注"], ["TR-72", "周师傅", "入库"]])
    q = "QA-88的签收人和发票号码是什么？"
    rows = search(kb, q)
    assert isinstance(rows, PlanRows)
    plan = {"action": "answer", "fields": ["F4"], "steps": []}
    answer = execute(q, rows, plan)
    assert "发票号码" in answer["missing"][0]
    with pytest.raises(ValueError, match="遗漏"):
        execute(q, rows, plan | {"fields": ["F5"]})
